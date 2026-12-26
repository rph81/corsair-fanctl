"""Drive temperatures from Microsemi/Adaptec controllers via `arcconf`.

Disks behind a SAS HBA are invisible to Linux hwmon, so the only way to read
their temperature is to ask the controller. `arcconf getconfig <n> PD` prints a
long human-readable report; this module runs it on its own slow schedule and
scrapes the per-drive temperatures out of it.

The result is merged into the same sensor namespace as everything else, so a
drive temperature can drive a fan curve exactly like a CPU or Commander Pro
probe can.

Sensor ids are keyed on the **physical slot**, not the kernel's `/dev/sdX` name:
`sdX` letters are assigned in discovery order and can move between boots, while
"slot 3" stays the drive cage bay you actually pointed a fan at.

A second report, `arcconf getconfig <n> AD`, carries the controller's *own*
temperature sensors -- the HBA can easily be the hottest thing in the case, and
it is not visible to hwmon either. That call is best-effort: if it fails or the
firmware does not report sensors, the drive temperatures still work.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time

from . import limits
from .sensors import Sensor

LOG = logging.getLogger("fanctl.arcconf")

# Only these keys are pulled out of each device block. Everything else -- the
# Phy and Error Counter sub-sections in particular -- is ignored, and the first
# occurrence of a key within a block wins, so a nested section cannot overwrite
# a drive attribute.
_FIELDS = {
    "Disk Name": "disk_name",
    "Vendor": "vendor",
    "Model": "model",
    "Serial number": "serial",
    "Total Size": "size",
    "State": "state",
    "SSD": "ssd",
    "S.M.A.R.T. warnings": "smart_warnings",
    "Current Temperature": "temperature",
    "Maximum Temperature": "temperature_max",
    "Threshold Temperature": "temperature_threshold",
    "Reported Location": "location",
    "Power On Hours": "power_on_hours",
    "Usage Remaining": "usage_remaining",
    "Last Failure Reason": "last_failure",
}

# systemd gives a service a minimal PATH, nothing like an interactive root
# shell, and the Adaptec/Microsemi CLI frequently installs outside it. These are
# the usual locations, searched only when the configured command is a bare name.
_SEARCH_PATHS = (
    "/usr/sbin", "/usr/bin", "/usr/local/sbin", "/usr/local/bin", "/sbin", "/bin",
    "/usr/Arcconf", "/usr/StorMan", "/opt/arcconf", "/opt/Arcconf",
    "/usr/local/Arcconf", "/usr/adaptec", "/usr/Adaptec_Event_Monitor",
)


def resolve_command(command: str) -> tuple[str | None, str]:
    """Find the arcconf binary. Returns (path or None, description of the hunt).

    An absolute path is used as given. A bare name is looked up on PATH first,
    then in the well-known install directories above.
    """
    if os.path.sep in command:
        if os.path.isfile(command) and os.access(command, os.X_OK):
            return command, command
        return None, f"{command} is not an executable file"

    found = shutil.which(command)
    if found:
        return found, found

    for directory in _SEARCH_PATHS:
        candidate = os.path.join(directory, command)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate, candidate

    LOG.debug("searched PATH=%s and %s", os.environ.get("PATH", ""), _SEARCH_PATHS)
    return None, (f"{command} not found on the service PATH or in the usual "
                  f"Adaptec install directories. Set an absolute path in "
                  f"storage.command in the config file, then restart.")


_CHANNEL_RE = re.compile(r"^Channel #(\d+)\s*:")
_DEVICE_RE = re.compile(r"^Device #(\d+)\s*$")
_SLOT_RE = re.compile(r"\bSlot\s+(\d+)")
_NUMBER_RE = re.compile(r"-?\d+")


def _number(value: str | None) -> float | None:
    """Pull the leading number out of values like '40 deg C' or '63 percent'."""
    if not value:
        return None
    match = _NUMBER_RE.search(value)
    return float(match.group()) if match else None


def parse(text: str, controller: int = 1) -> list[dict]:
    """Turn `arcconf getconfig <n> PD` output into a list of drive records."""
    devices: list[dict] = []
    channel: int | None = None
    current: dict | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()

        match = _CHANNEL_RE.match(line)
        if match:
            channel = int(match.group(1))
            current = None
            continue

        match = _DEVICE_RE.match(line)
        if match:
            current = {"channel": channel, "device": int(match.group(1)),
                       "kind": None, "fields": {}}
            devices.append(current)
            continue

        if current is None:
            continue

        if line.startswith("Device is "):
            current["kind"] = line[len("Device is "):].strip()
            continue

        key, sep, value = line.partition(":")
        if not sep:
            continue
        field = _FIELDS.get(key.strip())
        if field and field not in current["fields"]:
            current["fields"][field] = value.strip()

    drives = []
    for entry in devices:
        fields = entry["fields"]
        kind = entry["kind"] or ""
        temperature = _number(fields.get("temperature"))

        # Enclosure/SES devices share the "Device #n" shape but are not drives.
        if "Hard drive" not in kind and temperature is None:
            continue

        location = fields.get("location", "")
        slot_match = _SLOT_RE.search(location)
        slot = int(slot_match.group(1)) if slot_match else None

        if slot is not None:
            sensor_id = f"arcconf:{controller}:slot{slot}"
        else:
            sensor_id = f"arcconf:{controller}:c{entry['channel']}d{entry['device']}"

        disk_name = fields.get("disk_name", "")
        # "/dev/sda (Disk0) (Bus: 0, ...)" -> "/dev/sda"
        device_path = disk_name.split()[0] if disk_name else None

        drives.append({
            "id": sensor_id,
            "slot": slot,
            "channel": entry["channel"],
            "device": entry["device"],
            "path": device_path,
            "vendor": fields.get("vendor"),
            "model": fields.get("model"),
            "serial": fields.get("serial"),
            "size": fields.get("size"),
            "state": fields.get("state"),
            "ssd": fields.get("ssd") == "Yes",
            "smart_warning": fields.get("smart_warnings") not in (None, "No"),
            "last_failure": fields.get("last_failure"),
            "temperature": temperature,
            "temperature_max": _number(fields.get("temperature_max")),
            "temperature_threshold": _number(fields.get("temperature_threshold")),
            "power_on_hours": _number(fields.get("power_on_hours")),
            "usage_remaining": _number(fields.get("usage_remaining")),
        })

    drives.sort(key=lambda d: (d["slot"] is None, d["slot"], d["channel"], d["device"]))
    return drives


def _slug(text: str) -> str:
    """"Inlet Ambient" -> "inlet-ambient". Used to build stable sensor ids."""
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")


def parse_controller(text: str, controller: int = 1) -> dict:
    """Turn `arcconf getconfig <n> AD` output into controller info + sensors.

    Two firmware shapes exist. Older builds report a single headline
    `Temperature : 48 C/ 118 F (Normal)` in the controller block; newer ones add
    a `Temperature Sensors Information` section with several named sensors
    (inlet ambient, ASIC, board top/bottom). When both are present the named
    sensors win, because the headline just duplicates one of them -- usually the
    ASIC -- and exposing it twice would be confusing.

    The controller serial number, world-wide name and SAS addresses are
    deliberately *not* parsed. They would otherwise reach /api/state, which is
    exactly the output people paste into bug reports.
    """
    model: str | None = None
    firmware: str | None = None
    headline: float | None = None
    sensors: list[dict] = []
    current: dict | None = None

    for raw_line in text.splitlines():
        key, sep, value = raw_line.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()

        if key == "Sensor ID":
            current = {"sensor_id": _number(value), "temperature": None,
                       "temperature_max": None, "location": None}
            sensors.append(current)
            continue

        # First occurrence within a block wins, so a later stray key -- the
        # Connector section further down, say -- cannot overwrite a sensor.
        if current is not None:
            if key == "Current Value" and current["temperature"] is None:
                current["temperature"] = _number(value)
                continue
            if key == "Max Value Since Powered On" and current["temperature_max"] is None:
                current["temperature_max"] = _number(value)
                continue
            if key == "Location" and current["location"] is None:
                current["location"] = value
                continue

        if key == "Controller Model" and model is None:
            model = value
        elif key == "Firmware" and firmware is None:
            firmware = value
        elif key == "Temperature" and headline is None:
            headline = _number(value)

    usable = [s for s in sensors if s["temperature"] is not None]

    if usable:
        seen: set[str] = set()
        for sensor in usable:
            base = _slug(sensor["location"] or "")
            if not base:
                base = f"sensor{int(sensor['sensor_id'] or 0)}"
            slug = base
            if slug in seen:                       # two sensors, same location
                slug = f"{base}-{int(sensor['sensor_id'] or 0)}"
            seen.add(slug)
            sensor["id"] = f"arcconf:{controller}:ctrl:{slug}"
            sensor["label"] = sensor["location"] or f"Sensor {sensor['sensor_id']}"
    elif headline is not None:
        usable = [{
            "id": f"arcconf:{controller}:ctrl",
            "label": "Controller",
            "location": "Controller",
            "sensor_id": None,
            "temperature": headline,
            "temperature_max": None,
        }]

    return {"model": model, "firmware": firmware, "sensors": usable}


class ArcconfSensors:
    """Polls `arcconf` on a slow interval in its own thread.

    The command takes a second or more and talks to the controller, so it must
    not run on the fan control tick. Values are cached and served to the control
    loop. After three intervals without a new answer they count as missing.

    One bad answer costs one reading, never the thread: whatever goes wrong in
    a poll is reported and the next poll takes place. The control loop also
    checks on every turn that the thread is alive, see `supervise`.
    """

    MISSED_POLLS = 3

    def __init__(self, config: dict, clock=time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self._config = dict(config)
        self._drives: list[dict] = []
        self._controller: dict = {"model": None, "firmware": None, "sensors": []}
        self._controller_error: str | None = None
        self._updated: float = 0.0             # wall clock, for display
        self._updated_at: float | None = None  # monotonic, for the age
        self._error: str | None = None
        self._resolved: str | None = None
        self._ids: dict[str, str] = {}         # serial number -> sensor id
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.restarts = 0

    # -- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="arcconf", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def supervise(self) -> None:
        """Start the thread again if it has ended. Called by the control loop."""
        if self._thread is None or self._stop.is_set() or self._thread.is_alive():
            return
        self.restarts += 1
        self._fail("the drive readings had stopped and were started again")
        self.start()

    def configure(self, config: dict) -> None:
        with self._lock:
            changed = {key for key in ("enabled", "controller", "interval")
                       if self._config.get(key) != config.get(key)}
            if "controller" in changed:        # the old readings are another card's
                self._drives, self._updated_at, self._updated = [], None, 0.0
                self._controller = {"model": None, "firmware": None, "sensors": []}
                self._ids = {}
            self._config = dict(config)
        if changed:
            self._wake.set()

    # -- polling ----------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                enabled = bool(self._config.get("enabled"))
                interval = float(self._config.get("interval", 30.0))
            if enabled:
                try:
                    self.poll()
                except Exception as exc:
                    LOG.exception("unexpected error while reading the drives")
                    self._fail(f"unexpected error: {exc}")
            self._wake.wait(timeout=interval if enabled else 10.0)
            self._wake.clear()

    def poll(self) -> None:
        with self._lock:
            command = self._config.get("command") or "arcconf"
            controller = int(self._config.get("controller", 1))
            timeout = float(self._config.get("timeout", 20.0))

        resolved, detail = resolve_command(command)
        if resolved is None:
            self._resolved = None
            self._fail(detail)
            return
        if resolved != self._resolved:
            LOG.info("using arcconf at %s", resolved)
            self._resolved = resolved

        stdout, error = self._run_report(resolved, command, controller, "PD", timeout)
        if error is not None:
            self._fail(error)
            return

        try:
            drives = parse(stdout, controller)
        except Exception as exc:  # a format we do not understand
            self._fail(f"cannot parse {command} output: {exc}")
            return

        if not drives:
            self._fail("no drives reported by the controller")
            return

        # The controller's own sensors come from a second report. It is
        # best-effort on purpose: firmware that does not provide it, or an
        # arcconf build that rejects the argument, must not cost us the drive
        # temperatures that already parsed successfully.
        controller_info = {"model": None, "firmware": None, "sensors": []}
        ad_stdout, ad_error = self._run_report(
            resolved, command, controller, "AD", timeout)
        if ad_error is None:
            try:
                controller_info = parse_controller(ad_stdout, controller)
                if not controller_info["sensors"]:
                    ad_error = "this firmware reports no controller temperature sensors"
            except Exception as exc:
                ad_error = f"cannot parse controller report: {exc}"

        if ad_error is not None and ad_error != self._controller_error:
            LOG.warning("arcconf controller temperatures unavailable: %s", ad_error)

        with self._lock:
            if controller != int(self._config.get("controller", 1)):
                return                         # changed while the report was running
            self._name_by_serial(drives)
            self._drives = drives
            self._controller = controller_info
            self._controller_error = ad_error
            self._updated, self._updated_at = time.time(), self._clock()
            if self._error is not None:
                LOG.info("arcconf recovered: %d drives, %d controller sensors",
                         len(drives), len(controller_info["sensors"]))
            self._error = None

    def _name_by_serial(self, drives: list[dict]) -> None:
        """Keep the ids of drives without a slot. Call with the lock held.

        Their ids come from the device number, and the controller numbers the
        remaining drives again when one fails. As long as the program runs, a
        serial number keeps the id it had first. Ids with a slot need no help:
        a slot is a place in the case and stays what it is.
        """
        for drive in drives:
            serial = drive["serial"]
            if drive["slot"] is not None or not serial:
                continue
            if serial not in self._ids:
                base, number, taken = drive["id"], 2, set(self._ids.values())
                while drive["id"] in taken:
                    drive["id"] = f"{base}-{number}"
                    number += 1
                self._ids[serial] = drive["id"]
            drive["id"] = self._ids[serial]

    def _run_report(self, resolved: str, command: str, controller: int,
                    report: str, timeout: float) -> tuple[str, str | None]:
        """Run one `arcconf getconfig <n> <report>`. Returns (stdout, error)."""
        # argv form, never a shell string: nothing here is interpolated into a
        # shell, so a hostile config value cannot become a command injection.
        argv = [resolved, "getconfig", str(controller), report]
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                # The report is not always valid UTF-8 (a degree sign in another
                # encoding, a damaged model name). One such byte must not cost
                # the whole reading.
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                cwd="/tmp",           # arcconf drops log files in the cwd
                env={**os.environ, "LC_ALL": "C"},
                check=False,
            )
        except FileNotFoundError:
            return "", f"{command} not found"
        except subprocess.TimeoutExpired:
            return "", f"{command} {report} timed out after {timeout:g}s"
        except (OSError, ValueError) as exc:
            return "", f"cannot run {command}: {exc}"

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()
            return "", (f"{command} {report} exited {completed.returncode}"
                        + (f": {detail[0][:200]}" if detail else ""))
        return completed.stdout, None

    def _fail(self, message: str) -> None:
        with self._lock:
            first = self._error != message
            self._error = message
        if first:
            LOG.warning("arcconf: %s", message)

    # -- readers ----------------------------------------------------------

    def _stale(self) -> bool:
        """True when the last answer is too old. Call with the lock held."""
        if self._updated_at is None:
            return False
        dead = self._thread is not None and not self._thread.is_alive()
        interval = float(self._config.get("interval", 30.0))
        return dead or self._clock() - self._updated_at > self.MISSED_POLLS * interval

    def read(self) -> list[Sensor]:
        """Every known sensor. `value` is None when the last answer is too old."""
        with self._lock:
            if not self._config.get("enabled"):
                return []
            stale = self._stale()
            drives, card = list(self._drives), list(self._controller["sensors"])
            controller = int(self._config.get("controller", 1))

        result: list[Sensor] = []
        for drive in drives:
            where = f"Slot {drive['slot']}" if drive["slot"] is not None \
                else f"Ch{drive['channel']} Dev{drive['device']}"
            path = f" ({drive['path']})" if drive["path"] else ""
            result.append(self._sensor(
                drive["id"], f"Disk · {where}{path}", "drive",
                None if stale else drive["temperature"],
                limits.plausible_limit("drive", drive["temperature_threshold"])))
        if result:
            result.append(self._hottest(f"arcconf:{controller}:max", "Disk · Hottest drive",
                                        "drive", result))
        chips = [self._sensor(item["id"], f"Controller · {item['label']}", "controller",
                              None if stale else item["temperature"], None,
                              f"arcconf:{controller}:ctrl") for item in card]
        result += chips
        if len(chips) > 1:
            result.append(self._hottest(f"arcconf:{controller}:ctrl:max",
                                        "Controller · Hottest sensor", "controller", chips))
        return result

    @staticmethod
    def _sensor(name: str, label: str, kind: str, value: float | None,
                reported: float | None, group: str | None = None) -> Sensor:
        if value is not None and not limits.plausible_reading(kind, value):
            value = None
        return Sensor(name, label, "storage", kind, value, reported, group)

    @staticmethod
    def _hottest(name: str, label: str, kind: str, sensors: list[Sensor]) -> Sensor:
        values = [sensor.value for sensor in sensors if sensor.value is not None]
        return Sensor(name, label, "storage", kind, max(values) if values else None,
                      judged=False, members=[sensor.id for sensor in sensors])

    def read_all(self) -> dict[str, float]:
        """{sensor_id: degrees C} for fresh readings only."""
        return {s.id: s.value for s in self.read() if s.value is not None}

    def status(self) -> dict:
        with self._lock:
            age = self._clock() - self._updated_at if self._updated_at is not None else None
            return {
                "enabled": bool(self._config.get("enabled")),
                "error": self._error,
                "command": self._resolved,
                "updated": self._updated or None,
                "age": round(age, 1) if age is not None else None,
                "stale": self._stale(),
                "drives": list(self._drives),
                "controller": dict(self._controller),
                "controller_error": self._controller_error,
            }
