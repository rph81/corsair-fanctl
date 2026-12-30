"""The control loop: the only place that decides how fast a fan turns.

One thread owns the device. On every turn it reads all temperatures, works out
a duty for each fan and writes it. Everything else (the socket, the storage
readings, files) runs beside it and cannot stop it.

The rules, strongest first. Each fan gets the *highest* duty that any of the
first three asks for:

1. A sensor at its `full` threshold: every fan that follows it runs at 100 %.
   If no working fan follows it, all of them do.
2. A fan that stands still although it is powered: this fan is driven at 100 %
   to start it again, all others at 80 % or more.
3. A missing sensor: the fans that follow it never go below their last duty,
   and after 30 seconds not below the failsafe duty.
4. The fan test ("Identify"), which always has an end, and a manual speed, which has
   one unless it was set without a time limit.
5. The mode of the fan: curve, fixed or off.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time

from . import API, __version__, arcconf, backends, config as config_module, limits, sensors, settings
from .alarms import QUIET_SECONDS, Alarms, Outbox
from .curves import FanController
from .history import History
from .service import Notifier

LOG = logging.getLogger("fanctl.controller")

RECONNECT_DELAY = 5.0
MAX_TICK_DT = 10.0          # ignore huge gaps (suspend/resume) when slew limiting

MISSING_FAILSAFE_SECONDS = 30.0   # a missing sensor: from then on the failsafe duty
MISSING_ALARM_SECONDS = 10.0      # one failed reading is not worth a message
FIRST_READING_SECONDS = 90.0      # a sensor that has not answered since the start
STALL_DUTY = 20.0                 # below this a fan may stand still
STALL_OTHERS_DUTY = 80.0
STALL_CLEAR_SECONDS = 10.0
MAX_OVERRIDE_SECONDS = 4 * 3600.0
MAX_IDENTIFY_SECONDS = 60.0
FAILURES_BEFORE_HOLD = 3

KIND_NAMES = {"drive": "Drives", "processor": "Processor", "nvme": "NVMe drives",
              "controller": "Controller card", "other": "Other sensors"}


class Refusal(Exception):
    """A request that is valid but not possible at the moment."""


class Conflict(Exception):
    """The settings were changed by somebody else in the meantime."""


class NotSaved(Exception):
    """The settings could not be written, so nothing was changed."""


def manual_speeds(state_dir: str | None) -> dict[int, float]:
    """The manual speeds without a time limit, as they were before the restart."""
    if not state_dir:
        return {}
    try:
        with open(os.path.join(state_dir, "manual.json"), encoding="utf-8") as handle:
            kept = json.load(handle)
        speeds = {int(index): float(duty) for index, duty in kept.items()}
        if not all(0 <= duty <= 100 for duty in speeds.values()):
            raise ValueError("a speed is not between 0 and 100")
        return speeds
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        LOG.warning("the manual speeds could not be read, the curves are used: %s", exc)
        return {}


def device_names(state_dir: str | None) -> dict:
    """Which device has which number, as an earlier run has stored it."""
    if not state_dir:
        return {}
    try:
        with open(os.path.join(state_dir, "devices.json"), encoding="utf-8",
                  opener=settings.no_links) as handle:
            stored = json.load(handle)
        return stored if isinstance(stored, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        LOG.warning("the names of the devices could not be read: %s", exc)
        return {}


class Controller:
    def __init__(self, config_path: str, state_dir: str | None = None,
                 runtime_dir: str | None = None, notifier: Notifier | None = None,
                 clock=time.monotonic, wall=time.time, quiet: float = QUIET_SECONDS):
        """`state_dir` keeps history, unsent mail and device names; `runtime_dir`
        the last duties for the case that the process dies. Without them the
        controller works the same and keeps nothing."""
        self._clock, self._wall = clock, wall
        self._file = settings.SettingsFile(config_path)
        # Unreadable settings must not stop fan control. Whatever is wrong comes
        # back as a sentence for the page, next to the best settings available.
        self.config, self.config_warning = settings.load_core(config_path)
        self.revision = config_module.revision(self.config)
        self._saved = self._file.saved_at()

        self._lock = threading.RLock()         # the state shared with the socket
        self._change_lock = threading.Lock()   # one change of the settings at a time
        self._mail_lock = threading.Lock()     # never taken together with another one inside
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._keeper: threading.Thread | None = None
        self._notifier = notifier or Notifier("")

        self._backend = None
        self._description: dict = {}
        self._error: str | None = None
        self._next_connect = 0.0
        self._reconnect: str | None = None     # a reason, set by other threads
        self._was_connected = False

        self._state_dir, self._runtime_dir = state_dir, runtime_dir
        self._host = sensors.HostSensors(device_names(state_dir))
        self._storage = arcconf.ArcconfSensors(self.config["storage"], clock)
        self._fans = {i: FanController(i) for i in range(1, backends.FAN_COUNT + 1)}
        self._written: dict[int, float] = {}
        self._last_write = clock()
        self._reported: dict | None = None     # what the runtime file contains

        # duty, end, end on the clock, chosen seconds. Without a time limit the end is
        # infinite and the last two are None; only such a speed outlives a restart.
        self._manual: dict[int, tuple[float, float, float | None, float | None]] = {}
        self._identify: dict[int, tuple[float, float, float]] = {}
        self._kept = manual_speeds(state_dir)
        for fan in self.config["fans"]:
            if fan["enabled"] and fan["index"] in self._kept:
                self._manual[fan["index"]] = (self._kept[fan["index"]], math.inf, None, None)

        self._started, self._started_wall = clock(), wall()
        self._table: dict[str, sensors.Sensor] = {}
        self._seen: dict[str, dict] = {}       # last good value of every sensor
        self._missing: dict[str, dict] = {}    # followed sensors without a value
        self._members: dict[str, set] = {}     # "the hottest of ..." -> all it ever had
        self._heat = limits.Heat()
        self._still: dict[int, dict] = {}      # fans that do not turn

        history_cfg = self.config["history"]
        folder = os.path.join(state_dir, "history") if state_dir and history_cfg["persist"] else None
        self._history = History(folder, history_cfg["days"], wall)
        self._outbox = Outbox(os.path.join(state_dir, "outbox")) if state_dir else None
        self._mail_queue: list[tuple[str, str]] = []
        self._mail_waiting = 0
        self._last_test = float("-inf")
        self._alarms = Alarms(self._queue_mail, clock, wall, quiet)

        self._latest: dict = {"rpm": {}, "volts": {}, "t": 0.0}
        self._beat: float | None = None        # end of the last complete turn
        self._loop_error: str | None = None
        self._failures = 0

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._storage.start()
        self._thread = threading.Thread(target=self._run, name="fan-control", daemon=True)
        self._thread.start()
        self._keeper = threading.Thread(target=self._keep, name="files", daemon=True)
        self._keeper.start()

    def stop(self) -> None:
        self._notifier.stopping()
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10.0)
        # The fans come first; the storage command may take a while to end.
        self._release_device()
        self._storage.stop()
        if self._keeper is not None:
            self._keeper.join(timeout=5.0)
        self._history.save()

    def _release_device(self) -> None:
        """Leave every controlled fan at max(last duty, failsafe duty)."""
        with self._lock:
            backend, self._backend = self._backend, None
            failsafe = self.config["control"]["failsafe_duty"]
            duties = {f["index"]: max(self._fans[f["index"]].duty, failsafe)
                      for f in self.config["fans"] if f["enabled"]}
        if backend is None:
            return
        LOG.info("leaving the fans at %s", ", ".join(f"{i}: {d:.0f} %" for i, d in duties.items()))
        for index, duty in duties.items():
            try:
                backend.set_duty(index, duty)
            except Exception as exc:
                LOG.error("fan %d could not be left at a safe speed: %s", index, exc)
        try:
            backend.close()
        except Exception:
            LOG.exception("error while closing the device")

    # ------------------------------------------------------------------
    # files, beside the loop: a slow or full disk must not delay a fan
    # ------------------------------------------------------------------

    def _keep(self) -> None:
        try:
            self._history.load()
        except Exception:
            LOG.exception("the history could not be read")
        while True:
            stopping = self._stop.wait(1.0)
            try:
                self._housekeeping()
            except Exception:
                LOG.exception("error while saving")
            if stopping:
                return

    def _housekeeping(self) -> None:
        with self._mail_lock:
            mails, self._mail_queue = self._mail_queue, []
        with self._lock:
            save_every = self.config["history"]["save_interval"]
            changed, self._host.changed = self._host.changed, False
            names = self._host.numbers() if changed else None
            kept = {i: speed[0] for i, speed in self._manual.items() if speed[1] == math.inf}
        if self._outbox:
            for subject, text in mails:
                try:
                    self._outbox.put(subject, text)
                except OSError as exc:
                    LOG.warning("an alarm message could not be stored for sending: %s", exc)
            self._mail_waiting = self._outbox.waiting()
        if names is not None and self._state_dir:
            try:
                settings.write_atomic(os.path.join(self._state_dir, "devices.json"),
                                      json.dumps(names, indent=1).encode("utf-8"))
            except OSError as exc:
                LOG.warning("the names of the devices could not be saved: %s", exc)
        if kept != self._kept and self._state_dir:
            try:
                settings.write_atomic(os.path.join(self._state_dir, "manual.json"),
                                      json.dumps(kept).encode("utf-8"))
                self._kept = kept
            except OSError as exc:
                LOG.warning("the manual speeds could not be saved: %s", exc)
        self._history.maybe_save(save_every)

    def _queue_mail(self, subject: str, text: str) -> bool:
        if not self._outbox or not self.config["alarms"]["email"]:
            return False
        with self._mail_lock:
            self._mail_queue = [*self._mail_queue, (subject, text)][-Outbox.LIMIT:]
        return True

    def _report_duties(self, duties: dict[int, float]) -> None:
        """Tell the process that cleans up after a crash what the fans ran at.

        The folder is in memory, so this cannot be delayed by a disk.
        """
        if not self._runtime_dir:
            return
        control = self.config["control"]
        report = {"failsafe": control["failsafe_duty"], "backend": control["backend"],
                  "forced": {str(f["index"]): f["force_mode"]
                             for f in self.config["fans"] if f["force_mode"]},
                  "duties": {str(i): round(d, 1) for i, d in duties.items()}}
        if report == self._reported:
            return
        try:
            settings.write_atomic(os.path.join(self._runtime_dir, "duties.json"),
                                  json.dumps(report).encode("utf-8"), sync=False)
            self._reported = report
        except OSError as exc:
            LOG.warning("the present fan speeds could not be noted: %s", exc)

    # ------------------------------------------------------------------
    # connection
    # ------------------------------------------------------------------

    def _ensure_backend(self) -> bool:
        reason, self._reconnect = self._reconnect, None
        if reason is not None:
            LOG.info("connecting to the fan controller again: %s", reason)
            self._drop_backend(reason, lost=False)
        if self._backend is not None:
            return True
        if self._clock() < self._next_connect:
            return False
        forced = {f["index"]: f["force_mode"] for f in self.config["fans"] if f["force_mode"]}
        try:
            backend = backends.create(self.config["control"]["backend"], forced=forced)
        except Exception as exc:
            # Logged once per cause, not every five seconds.
            if str(exc) != self._error:
                LOG.error("the fan controller cannot be reached, the fans are not controlled: %s",
                          exc)
            self._error = str(exc)
            self._next_connect = self._clock() + RECONNECT_DELAY
            return False

        description = backend.describe()
        with self._lock:
            self._backend = backend
            self._description = description
            self._error = None
            self._written.clear()
            controlled = {f["index"] for f in self.config["fans"] if f["enabled"]}
            for index, fan in self._fans.items():
                fan.reset()
                if not self._was_connected:
                    # Continue from what the fan does now. If the device does
                    # not tell, start from the failsafe duty and come down.
                    duty = backend.current_duty(index)
                    if duty is None and index in controlled:
                        duty = float(self.config["control"]["failsafe_duty"])
                    fan.duty = duty or 0.0
            self._was_connected = True
        LOG.info("connected via %s backend", backend.name)
        return True

    def _drop_backend(self, reason: str, lost: bool = True) -> None:
        with self._lock:
            backend, self._backend = self._backend, None
            self._error = reason
            self._next_connect = self._clock() + RECONNECT_DELAY if lost else 0.0
        if backend is not None:
            if lost:
                LOG.error("the connection to the fan controller was lost: %s", reason)
            try:
                backend.close()
            except Exception:
                LOG.exception("error while closing the device")

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------

    def _run(self) -> None:
        last_tick = self._clock()
        while not self._stop.is_set():
            now = self._clock()
            dt = min(max(now - last_tick, 0.01), MAX_TICK_DT)
            last_tick = now
            self._turn(dt)
            self._wake.wait(timeout=self.config["control"]["interval"])
            self._wake.clear()

    def _turn(self, dt: float) -> None:
        """One tick, and what follows from its success or failure.

        Only a complete turn counts as a sign of life. If every turn fails, the
        health check turns red and systemd starts the program again.
        """
        try:
            self._tick(dt)
        except Exception as exc:               # the loop itself must never end
            self._failures += 1
            self._loop_error = f"{type(exc).__name__}: {exc}"
            if self._failures == 1 or self._failures % 30 == 0:
                LOG.exception("fan control step failed (%d in a row)", self._failures)
            try:
                if self._failures >= FAILURES_BEFORE_HOLD:
                    self._hold_safe()
                self._alarms.update({"loop": {"level": "bad", "text": (
                    "Fan control does not work: an internal error occurs in every step. "
                    "The fans are held at a safe speed.")}}, complete=False)
            except Exception:
                LOG.exception("the fans could not be held at a safe speed")
            return
        if self._failures:
            LOG.info("fan control works again after %d failed step(s)", self._failures)
        self._failures, self._loop_error = 0, None
        self._beat = self._clock()
        self._notifier.alive()

    def _hold_safe(self) -> None:
        """The loop cannot decide any more: the safe duty, straight to the device."""
        backend = self._backend
        if backend is None:
            return
        failsafe = self.config["control"]["failsafe_duty"]
        for fan in self.config["fans"]:
            if fan["enabled"]:
                try:
                    backend.set_duty(fan["index"], max(self._fans[fan["index"]].duty, failsafe))
                except Exception as exc:
                    LOG.error("fan %d could not be held at a safe speed: %s", fan["index"], exc)
        self._written.clear()

    def _tick(self, dt: float) -> None:
        self._storage.supervise()
        self._host.maybe_rescan()

        backend, reading = None, {"rpm": {}, "temps": {}, "volts": {}}
        if self._ensure_backend():
            backend = self._backend
            try:
                reading = backend.read()
            except backends.BackendError as exc:
                self._drop_backend(str(exc))
                backend = None

        found = sensors.device_sensors(self._description, reading["temps"])
        found += self._host.read()
        found += self._storage.read()

        with self._lock:
            now = self._clock()
            cfg, control = self.config, self.config["control"]
            self._note_sensors(found, now)
            self._judge_temperatures()
            connected = self._connected()
            if backend is not None:
                self._watch_fans(reading["rpm"], connected, now)
            hot = self._hot_fans(connected)
            standing = self._standing()
            self._end_overrides(now, hot, bool(self._heat.sensors("warn")))

            duties: dict[int, float] = {}
            for fan_cfg in cfg["fans"]:
                index, fan = fan_cfg["index"], self._fans[fan_cfg["index"]]
                if not fan_cfg["enabled"]:
                    fan.reason = "disabled"
                    continue
                values = [self._table[s].value for s in fan_cfg["sensors"]
                          if s in self._table and self._table[s].value is not None]
                temp = sensors.mix(values, fan_cfg["mix"]) if values else None
                missing = self._missing_for(fan_cfg)

                floor = 0.0
                if missing:
                    floor = fan.duty
                    if any(item["never"] or now - item["at"] >= MISSING_FAILSAFE_SECONDS
                           for item in missing):
                        floor = max(floor, float(control["failsafe_duty"]))
                if standing - {index}:
                    floor = max(floor, STALL_OTHERS_DUTY)
                if index in standing:
                    floor = 100.0

                special = self._identify.get(index) or self._manual.get(index)
                duties[index] = fan.step(fan_cfg, temp, dt, control["failsafe_duty"],
                                         emergency=index in hot, floor=floor,
                                         manual=special[0] if special else None, now=now)
                fan.reason = self._reason(fan_cfg, temp, index, hot, standing, bool(missing),
                                          floor)
            self._latest = {"t": self._wall(), "rpm": reading["rpm"], "volts": reading["volts"]}

        if backend is not None:
            self._write(backend, duties, now)
        self._report_duties(duties)
        self._alarms.update(self._faults(now))
        self._history.append({
            "t": round(self._latest["t"], 2),
            "temps": {s.id: round(s.value, 1) for s in self._table.values() if s.value is not None},
            "rpm": dict(reading["rpm"]),
            "duty": {i: round(d, 1) for i, d in duties.items()},
        })

    def _write(self, backend, duties: dict[int, float], now: float) -> None:
        reassert = self.config["control"]["reassert_seconds"]
        force = reassert > 0 and now - self._last_write >= reassert
        problems = []
        for index, duty in duties.items():
            previous = self._written.get(index)
            # 0.4% is just under one PWM step, so this skips writes the device
            # could not distinguish anyway.
            if previous is not None and abs(previous - duty) < 0.4 and not force:
                continue
            try:
                backend.set_duty(index, duty)
                self._written[index] = duty
            except backends.BackendError as exc:
                problems.append(str(exc))      # the other fans still get theirs
        if problems:
            self._drop_backend("; ".join(problems))
        elif force:
            self._last_write = now

    # ------------------------------------------------------------------
    # the rules, one by one
    # ------------------------------------------------------------------

    def _connected(self) -> set[int]:
        return {f["index"] for f in self._description.get("fans", []) if f["connected"]}

    def _standing(self) -> set[int]:
        return {index for index, state in self._still.items() if state["stopped"]}

    def _follows(self, fan_cfg: dict) -> set[str]:
        """What a fan follows. "The hottest of ..." includes all it is made of."""
        names = set(fan_cfg["sensors"])
        for sensor in fan_cfg["sensors"]:
            names |= self._members.get(sensor, set())
        return names

    def _followed(self) -> set[str]:
        return {name for fan in self.config["fans"] if fan["enabled"]
                for name in self._follows(fan)}

    def _note_sensors(self, found: list, now: float) -> None:
        """Remember what was read, and notice what a fan follows and is not there."""
        self._table = {sensor.id: sensor for sensor in found}
        for sensor in found:
            if sensor.value is not None:
                self._seen[sensor.id] = {"last": sensor.value, "label": sensor.label,
                                         "kind": sensor.kind, "source": sensor.source,
                                         "reported": sensor.reported, "group": sensor.group}
        for sensor in found:
            if sensor.members:
                # A drive that disappears must not simply drop out of "the
                # hottest drive": it may have been the hottest.
                self._members.setdefault(sensor.id, set()).update(
                    m for m in sensor.members if m in self._seen)

        followed = self._followed()
        for name in followed:
            sensor = self._table.get(name)
            if sensor is not None and sensor.value is not None:
                self._missing.pop(name, None)
            elif name not in self._missing:
                never = name not in self._seen
                self._missing[name] = {"id": name, "at": self._started if never else now,
                                       "since": self._started_wall if never else self._wall(),
                                       "never": never}
        for name in set(self._missing) - followed:
            del self._missing[name]

    def _missing_for(self, fan_cfg: dict) -> list[dict]:
        return [self._missing[name] for name in sorted(self._follows(fan_cfg) & set(self._missing))]

    def _judge_temperatures(self) -> None:
        followed = self._followed()
        ignored = set(self.config["limits_ignore"]) - followed
        for name, seen in self._seen.items():
            sensor = self._table.get(name)
            judged = sensor.judged if sensor else True
            if name in ignored or name in self._members or not (judged or name in followed):
                self._heat.forget(name)
                continue
            # A sensor without a limit of its own that a fan follows by choice
            # is measured like any other sensor.
            kind, reported = (seen["kind"], seen["reported"]) if judged else ("other", None)
            self._heat.update(name, sensor.value if sensor else None,
                              *limits.thresholds(kind, reported, self.config["limits"][kind]))

    def _hot_fans(self, connected: set[int]) -> set[int]:
        """Fans that have to run at 100 % because of a temperature."""
        controlled = {f["index"] for f in self.config["fans"] if f["enabled"]}
        # A fan that is not there or stands still does not cool anything.
        working = (controlled & connected) - self._standing()
        follows = {}
        for fan in self.config["fans"]:
            if fan["index"] in controlled:
                names = self._follows(fan)
                groups = {self._seen[n]["group"] for n in names if n in self._seen}
                follows[fan["index"]] = (names, groups - {None})
        hot: set[int] = set()
        for name in self._heat.sensors("full"):
            group = self._seen[name]["group"]
            followers = {index for index, (names, groups) in follows.items()
                         if name in names or (group and group in groups)}
            hot |= followers if followers & working else controlled
        return hot

    def _watch_fans(self, rpm: dict, connected: set[int], now: float) -> None:
        """Find fans that stand still although they are powered."""
        limit = self.config["control"]["stall_seconds"]
        for fan_cfg in self.config["fans"]:
            index = fan_cfg["index"]
            # Switched off on purpose, and no temperature asks for it anyway.
            off = (fan_cfg["mode"] == "off" and index not in self._manual
                   and not self._heat.sensors("full"))
            on_purpose = (not fan_cfg["enabled"] or fan_cfg["two_wire"] or off
                          or index not in connected)
            if on_purpose:
                self._still.pop(index, None)
                continue
            state = self._still.setdefault(index, {"since": None, "turning": None,
                                                   "stopped": False})
            if rpm.get(index):
                state["since"] = None
                if state["stopped"]:
                    if state["turning"] is None:
                        state["turning"] = now
                    if now - state["turning"] >= STALL_CLEAR_SECONDS:
                        state.update(stopped=False, turning=None)
                continue
            state["turning"] = None
            # `duty` is still what the last turn asked for.
            if state["stopped"] or self._fans[index].duty < STALL_DUTY:
                state["since"] = None
                continue
            if state["since"] is None:
                state["since"] = now
            state["stopped"] = now - state["since"] >= limit

    def _end_overrides(self, now: float, hot: set[int], warm: bool) -> None:
        for index, (duty, end, _wall, _chosen) in list(self._manual.items()):
            if index in hot and duty >= 100 and end == math.inf:
                continue                       # nothing could cool better than this
            if index in hot:
                LOG.warning("the manual speed of %s ended because a temperature is too high",
                            self._fan_name(index))
            if now >= end or index in hot:
                del self._manual[index]
        for index, (_duty, end, _wall) in list(self._identify.items()):
            if now >= end or warm:
                del self._identify[index]

    def _reason(self, fan_cfg: dict, temp: float | None, index: int, hot: set[int],
                standing: set[int], missing: bool, floor: float) -> str:
        """Why a channel is at the duty it is."""
        if index in hot:
            return "emergency"
        if index in standing:
            return "stalled"
        if missing:
            return "sensors-unavailable"
        if floor and floor >= self._fans[index].duty:
            return "raised"                    # because another fan stands still
        if index in self._identify:
            return "test"
        if index in self._manual:
            return "manual"
        if fan_cfg["mode"] in ("off", "fixed"):
            return fan_cfg["mode"]
        if not fan_cfg["sensors"]:
            return "no-sensors"
        if temp is None:
            return "sensors-unavailable"
        if self._fans[index].target <= 0 and fan_cfg.get("stop_below") is not None:
            return "stopped"
        return "curve"

    # ------------------------------------------------------------------
    # what is wrong
    # ------------------------------------------------------------------

    def _label(self, sensor: str) -> str:
        return (self.config["sensor_names"].get(sensor)
                or self._seen.get(sensor, {}).get("label") or sensor)

    def _fan_name(self, index: int) -> str:
        name = next(f["name"] for f in self.config["fans"] if f["index"] == index)
        return name if name == f"Fan {index}" else f"{name} (fan {index})"

    def _fan_names(self, fans: list[int]) -> str:
        names = [self._fan_name(index) for index in fans]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

    def _faults(self, now: float) -> dict[str, dict]:
        with self._lock:
            faults: dict[str, dict] = {}
            if self.config_warning:
                faults["settings"] = {"level": "warn", "text": self.config_warning}
            if self._backend is None and self._error:
                faults["device"] = {"level": "bad", "text": (
                    "The fan controller cannot be reached, so the fans are not controlled. "
                    "They keep their last speed.")}
            if self._backend is not None:
                connected = self._connected()
                for fan in self.config["fans"]:
                    # Only somebody who knows that a fan is there sets these.
                    if (fan["enabled"] and (fan["two_wire"] or fan["force_mode"])
                            and fan["index"] not in connected):
                        faults[f"fan:{fan['index']}:absent"] = {
                            "level": "bad", "fan": fan["index"], "text": (
                                f"{self._fan_name(fan['index'])} is not found by the fan "
                                "controller, so its speed is not controlled.")}
            for index in sorted(self._standing()):
                faults[f"fan:{index}:stopped"] = {"level": "bad", "fan": index, "text": (
                    f"{self._fan_name(index)} has stopped. The other fans run faster.")}
            self._temperature_faults(faults)
            self._missing_faults(faults, now)
            return faults

    def _temperature_faults(self, faults: dict) -> None:
        """One alarm per kind of device, named after the worst sensor."""
        by_kind: dict[str, list[str]] = {}
        for name in self._heat.sensors("warn"):
            by_kind.setdefault(self._seen[name]["kind"], []).append(name)
        for kind, names in by_kind.items():
            worst = max(names, key=lambda n: (self._heat.level(n) == "full", self._seen[n]["last"]))
            full, last = self._heat.level(worst) == "full", self._seen[worst]["last"]
            text = (f"{self._label(worst)} is too hot: {last:.0f}°. The fans run at full speed."
                    if full else f"{self._label(worst)} is getting hot: {last:.0f}°.")
            sensor = self._table.get(worst)
            if sensor is None or sensor.value is None:
                text += " It no longer answers, so the fans do not slow down."
            faults[f"temperature:{kind}"] = {"level": "bad" if full else "warn", "text": text}

    def _missing_faults(self, faults: dict, now: float) -> None:
        status = self._storage.status()
        storage_down = status["enabled"] and (status["stale"] or status["updated"] is None)
        storage_fans: set[int] = set()
        for name, item in self._missing.items():
            patience = FIRST_READING_SECONDS if item["never"] else MISSING_ALARM_SECONDS
            if now - item["at"] < patience:
                continue
            fans = [f["index"] for f in self.config["fans"]
                    if f["enabled"] and name in self._follows(f)]
            if storage_down and name.startswith("arcconf:"):
                storage_fans.update(fans)      # one cause, one message
                continue
            if self._members.get(name, set()) & set(self._missing):
                continue                       # its parts are reported
            faults[f"sensor:{name}"] = {
                "level": "bad", "fan": fans[0] if len(fans) == 1 else None,
                "text": f"{self._label(name)} no longer reports a temperature. "
                        f"{self._fan_names(fans)} will not slow down until it does."}
        if storage_fans or (storage_down and status["updated"] is not None):
            text = "The drive temperatures cannot be read."
            if storage_fans:
                text += (f" {self._fan_names(sorted(storage_fans))} will not slow down "
                         "until they can.")
            faults["storage"] = {
                "level": "bad" if storage_fans else "warn", "text": text,
                "fan": next(iter(storage_fans)) if len(storage_fans) == 1 else None}

    # ------------------------------------------------------------------
    # requests
    # ------------------------------------------------------------------

    def loop_age(self) -> float | None:
        """Seconds since the last complete turn, None before the first one."""
        beat = self._beat
        return None if beat is None else max(0.0, self._clock() - beat)

    def snapshot(self) -> dict:
        with self._lock:
            age = self.loop_age()
            return {
                "api": API,
                "version": __version__,
                "revision": self.revision,
                "saved": self._saved,
                "connected": self._backend is not None,
                "error": self._error or self._loop_error,
                "warning": self.config_warning,
                "device": dict(self._description) if self._description else None,
                "time": self._latest["t"],
                "loop_age": round(age, 1) if age is not None else None,
                "temps": {s.id: round(s.value, 1) for s in self._table.values()
                          if s.value is not None},
                "volts": {k: round(v, 2) for k, v in self._latest["volts"].items()},
                "fans": [self._fan_state(fan_cfg) for fan_cfg in self.config["fans"]],
                "sensors": self._catalog(),
                "limits": self._limits_state(),
                "alarms": self._alarms.listing(),
                "mail": {"enabled": self.config["alarms"]["email"], "waiting": self._mail_waiting},
                "storage": self._storage.status(),
                "config": self.config,
            }

    def _fan_state(self, fan_cfg: dict) -> dict:
        index = fan_cfg["index"]
        fan = self._fans[index]
        by_hand = self._manual.get(index)
        special = self._identify.get(index) or by_hand
        missing = self._missing_for(fan_cfg) if fan_cfg["enabled"] else []
        return {
            "index": index,
            "duty": round(fan.duty, 1),
            "target": round(fan.target, 1),
            "rpm": self._latest["rpm"].get(index),
            "control_temp": round(fan.control_temp, 1) if fan.control_temp is not None else None,
            "override": special is not None,
            "until": round(special[2], 1) if special and special[2] is not None else None,
            # The manual speed as it was chosen: for how long, or without a time limit.
            "manual_seconds": by_hand[3] if by_hand else None,
            "permanent": bool(by_hand and by_hand[1] == math.inf),
            "reason": fan.reason,
            "connected": index in self._connected(),
            "two_wire": fan_cfg["two_wire"],
            "stopped": index in self._standing(),
            "missing": [{"id": item["id"], "label": self._label(item["id"]),
                         "since": round(item["since"], 1),
                         "last": (round(self._seen[item["id"]]["last"], 1)
                                  if item["id"] in self._seen else None)} for item in missing],
        }

    def _catalog(self) -> list[dict]:
        """Every sensor by its name.

        Names are applied here, so that every viewer agrees on them.
        `default_label` is what the name would return to. A sensor that a fan
        follows stays in the list while it is missing: otherwise it could not
        be seen, and not be removed from the fan either.
        """
        entries = [{"id": s.id, "label": s.label, "source": s.source, "kind": s.kind}
                   for s in self._table.values() if s.value is not None]
        sources = {"arcconf": "storage", "cpro": "device"}
        for name in sorted(self._missing):
            seen = self._seen.get(name, {})
            entries.append({"id": name, "label": seen.get("label", name),
                            "source": sources.get(name.split(":")[0], "host"),
                            "kind": seen.get("kind", "other"), "missing": True})
        for entry in entries:
            custom = self.config["sensor_names"].get(entry["id"])
            if custom:
                entry["default_label"] = entry["label"]
                entry["label"] = custom
        return entries

    def _limits_state(self) -> dict:
        """Per kind: the thresholds in use, what the devices report, what is measured."""
        ignored = set(self.config["limits_ignore"]) - self._followed()
        result = {}
        for kind in config_module.KINDS:
            chosen = self.config["limits"][kind]
            found = [s for s in self._table.values() if s.kind == kind and s.judged
                     and not s.members and s.id not in ignored]
            reported = min((s.reported for s in found if s.reported is not None), default=None)
            values = [s.value for s in found if s.value is not None]
            warn, full = limits.thresholds(kind, reported, chosen)
            if kind == "other":
                # Unlike devices: shown is the one that is nearest to its own limit.
                near = min((s for s in found if s.value is not None), default=None, key=lambda s:
                           limits.thresholds(kind, s.reported, chosen)[1] - s.value)
                if near:
                    reported, values = near.reported, [near.value]
                    warn, full = limits.thresholds(kind, reported, chosen)
            result[kind] = {"name": KIND_NAMES[kind], "warn": warn, "full": full,
                            "reported": reported, "now": max(values) if values else None,
                            "count": len(found),
                            "custom": chosen["warn"] is not None or chosen["full"] is not None}
        return result

    def history(self, since: float = 0.0, max_points: int = 600,
                until: float | None = None) -> list[dict]:
        return self._history.series(since, max_points, until)

    def history_overview(self, name: str, points: int = 360) -> dict:
        return self._history.overview(name, points)

    def update_config(self, raw: dict, revision: str | None = None) -> dict:
        """Merge, store, and only then use the new settings.

        `revision` names the settings the caller has seen. None means that the
        caller does not depend on it (used inside the program only).
        """
        if not isinstance(raw, dict):
            raise ValueError("settings must be an object")
        with self._change_lock:
            if revision is not None and revision != self.revision:
                raise Conflict("The settings were changed on another device in the meantime.")
            new_config = config_module.merge(self.config, raw)
            # storage.command names a program that is executed as root.
            # Accepting it from outside would hand over the machine, so the
            # running value always wins: it can only be changed in the file.
            new_config["storage"]["command"] = self.config["storage"]["command"]
            if new_config == self.config and self.config_warning is None:
                return self.config
            if isinstance(raw.get("limits"), dict):
                self._check_limits(new_config)
            try:
                self._file.save(new_config)
            except OSError as exc:
                LOG.error("the settings could not be saved: %s", exc)
                raise NotSaved(f"The settings could not be saved ({exc.strerror or exc}). "
                               "Nothing was changed.") from exc

            with self._lock:
                old, self.config = self.config, new_config
                self.revision = config_module.revision(new_config)
                self._saved = self._file.saved_at()
                self.config_warning = None
                self._history.keep_days(new_config["history"]["days"])
                self._written.clear()          # write every duty again
                for fan in new_config["fans"]:
                    if not fan["enabled"]:
                        self._manual.pop(fan["index"], None)
                        self._identify.pop(fan["index"], None)
                if new_config["storage"]["controller"] != old["storage"]["controller"]:
                    self._members.clear()
                # Fan types are programmed when the device is opened, so a
                # change takes effect on a new connection.
                if new_config["control"]["backend"] != old["control"]["backend"]:
                    self._reconnect = "another way to reach the device was chosen"
                elif ([f["force_mode"] for f in new_config["fans"]]
                      != [f["force_mode"] for f in old["fans"]]):
                    self._reconnect = "the type of a fan was changed"
            self._storage.configure(new_config["storage"])
        self._wake.set()
        return new_config

    def _check_limits(self, new_config: dict) -> None:
        with self._lock:
            for kind, chosen in new_config["limits"].items():
                reported = [s.reported for s in self._table.values()
                            if s.kind == kind and s.reported is not None]
                if reported and chosen["full"] is not None and chosen["full"] > max(reported):
                    raise ValueError(f"{KIND_NAMES[kind]}: the devices themselves report a limit "
                                     f"of {max(reported):.0f}°. Choose a value that is not higher.")

    def _check_controlled(self, index: int) -> None:
        fan = next((f for f in self.config["fans"] if f["index"] == index), None)
        if fan is None:
            raise ValueError(f"there is no fan {index}")
        if not fan["enabled"]:
            raise Refusal(f"{self._fan_name(index)} is not controlled by this program.")

    def override(self, index: int, duty: float, seconds: float | None = None,
                 permanent: bool = False, keep: bool = False) -> dict:
        """A manual speed, for one of: `seconds`, `permanent` (no time limit), or `keep`
        (another speed, while the end stays what it is).

        It gives way when it gets too hot. A restart ends it unless it is permanent.
        """
        if not 0 <= duty <= 100:
            raise ValueError("the speed must be between 0 and 100")
        if (seconds is not None) + permanent + keep != 1:
            raise ValueError("say how long: seconds, permanent or keep")
        if seconds is not None and not 1 <= seconds <= MAX_OVERRIDE_SECONDS:
            raise ValueError("the time must be between 1 second and 4 hours")
        with self._lock:
            self._check_controlled(index)
            if index in self._hot_fans(self._connected()):
                raise Refusal("Not possible now: a temperature is too high and the fans run at "
                              "full speed.")
            if keep:
                if index not in self._manual:
                    raise Refusal("The manual speed has ended.")
                end, until, chosen = self._manual[index][1:]
            elif permanent:
                end, until, chosen = math.inf, None, None
            else:
                end, until, chosen = self._clock() + seconds, self._wall() + seconds, seconds
            self._manual[index] = (float(duty), end, until, chosen)
        self._wake.set()
        return {"until": round(until, 1) if until is not None else None}

    def clear_override(self, index: int) -> None:
        with self._lock:
            if index not in self._fans:
                raise ValueError(f"there is no fan {index}")
            self._manual.pop(index, None)
            self._identify.pop(index, None)
        self._wake.set()

    def identify(self, index: int, duty: float = 100.0, seconds: float = 5.0) -> dict:
        """Briefly force a channel to a duty so it can be located by ear."""
        if not 0 <= duty <= 100:
            raise ValueError("the speed must be between 0 and 100")
        if not 0 < seconds <= MAX_IDENTIFY_SECONDS:
            raise ValueError("the time must be at most 60 seconds")
        with self._lock:
            self._check_controlled(index)
            if self._heat.sensors("warn"):
                raise Refusal("Not possible now: a temperature is high. "
                              "The fan test is available again when it has fallen.")
            until = self._wall() + seconds
            self._identify[index] = (float(duty), self._clock() + seconds, until)
        self._wake.set()
        return {"until": round(until, 1)}

    def test_alarm(self) -> None:
        with self._mail_lock:
            if not self.config["alarms"]["email"]:
                raise Refusal("E-mail is switched off.")
            if self._clock() - self._last_test < 10.0:
                raise Refusal("A test has just been sent. Please wait a moment.")
            self._last_test = self._clock()
        if not self._queue_mail("Test", "This is a test. Alarms of the fan control arrive here."):
            raise Refusal("E-mail is not available.")


# --------------------------------------------------------------------------
# after the end of the process
# --------------------------------------------------------------------------

def leave_safe(runtime_dir: str, config_path: str) -> int:
    """Set every controlled fan to max(last duty, failsafe duty).

    Runs as a process of its own after the service has ended, however it ended.
    Returns the number of fans that could not be set.
    """
    try:
        with open(os.path.join(runtime_dir, "duties.json"), encoding="utf-8",
                  opener=settings.no_links) as handle:
            report = json.load(handle)
        failsafe = max(float(config_module.MIN_FAILSAFE_DUTY), min(100.0, float(report["failsafe"])))
        duties = {int(index): float(duty) for index, duty in report["duties"].items()}
        preference = report["backend"]
        forced = {int(index): mode for index, mode in report["forced"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # The service ended before its first turn. The settings still tell
        # which fans are controlled.
        LOG.warning("the last fan speeds are not known (%s)", exc)
        cfg, _problem = settings.load_core(config_path)
        failsafe = float(cfg["control"]["failsafe_duty"])
        duties = {f["index"]: failsafe for f in cfg["fans"] if f["enabled"]}
        preference = cfg["control"]["backend"]
        forced = {f["index"]: f["force_mode"] for f in cfg["fans"] if f["force_mode"]}
    try:
        backend = backends.create(preference, forced=forced)
    except Exception as exc:
        LOG.error("the fans could not be left at a safe speed: %s", exc)
        return len(duties)
    failed = 0
    for index, duty in duties.items():
        try:
            backend.set_duty(index, max(duty, failsafe))
        except Exception as exc:
            LOG.error("fan %d could not be left at a safe speed: %s", index, exc)
            failed += 1
    backend.close()
    return failed
