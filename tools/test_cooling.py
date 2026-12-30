"""The rules that keep the hardware cool. Each test names the fault it closes."""

from __future__ import annotations

import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from testkit import Clock, check  # noqa: E402
from machine import Machine, drive_report, fake_arcconf  # noqa: E402

from fanctl import backends, config, controller as control, sensors, settings  # noqa: E402

logging.disable(logging.CRITICAL)
FAST = {"ramp_up": 100, "ramp_down": 100, "hysteresis": 0, "spin_up_ms": 0}


class Bench:
    """A controller on a simulated computer, with a clock that moves by hand."""

    def __init__(self, change=None, fans=(1, 2, 3), **machine):
        self.folder = tempfile.mkdtemp(prefix="fanctl-test-")
        self.machine = Machine(self.folder, fans=fans, **machine)
        backends.HWMON_ROOT = sensors.HWMON_ROOT = self.machine.root
        self.path = os.path.join(self.folder, "core.json")
        cfg = config.default_config()
        cfg["storage"]["enabled"] = False
        for fan in cfg["fans"]:
            fan.update(FAST, sensors=["cpro:temp2"])
        if change:
            change(cfg)
        settings.SettingsFile(self.path).save(cfg)
        self.clock = Clock()
        self.start()

    def start(self) -> None:
        self.controller = control.Controller(self.path, self.folder, self.folder,
                                             clock=self.clock, wall=self.clock, quiet=0)

    def turn(self, seconds: float = 2.0) -> None:
        """Let time pass, one turn every two seconds."""
        for _ in range(max(1, round(seconds / 2))):
            self.clock.advance(2)
            self.controller._turn(2)

    def fan(self, index: int = 1) -> dict:
        return self.controller.snapshot()["fans"][index - 1]

    def alarms(self) -> list:
        return [alarm["id"] for alarm in self.controller.snapshot()["alarms"]]


def fan1(**values):
    return lambda cfg: cfg["fans"][0].update(values)


def test_real_driver_name() -> None:
    print("the name of the real driver (F+1)")
    for name in ("corsaircpro", "corsair-cpro"):
        bench = Bench(name=name)
        bench.turn()
        state = bench.controller.snapshot()
        check(f"{name}: connected", (state["connected"], state["device"]["backend"]),
              (True, "hwmon"))
        check(f"{name}: six fans reported, three connected",
              [f["connected"] for f in state["fans"]], [True] * 3 + [False] * 3)
        check(f"{name}: its probes are not listed twice",
              [s["id"] for s in state["sensors"] if s["id"].startswith("hwmon:cors")], [])


def test_two_wire_fan_after_a_power_cut() -> None:
    print("a 2-wire fan that the kernel driver does not find")
    original, opened = backends.LiquidctlBackend, []

    class Usb:
        name = "liquidctl"
        works = True

        def __init__(self, forced=None):
            self.forced, self.set = forced or {}, {}
            opened.append(self)

        def open(self):
            if not self.works:
                raise backends.BackendError("the liquidctl package is not installed")

        def describe(self):
            return {"backend": self.name, "probes": [{"index": 2, "connected": True}],
                    "fans": [{"index": i, "connected": i < 3 or i in self.forced, "type": "PWM",
                              "note": None} for i in range(1, 7)]}

        def read(self):
            return {"rpm": {1: 900, 2: 900}, "temps": {2: 40.0}, "volts": {}}

        def current_duty(self, index):
            return None

        def set_duty(self, index, duty):
            self.set[index] = duty

        def close(self):
            pass

    def two_wires(cfg):
        cfg["fans"][2].update(two_wire=True, force_mode="dc")

    backends.LiquidctlBackend = Usb
    try:
        bench = Bench(two_wires)
        bench.turn()
        check("found by the kernel driver: that one is used",
              (bench.controller.snapshot()["device"]["backend"], opened), ("hwmon", []))
        bench = Bench(two_wires, fans=(1, 2))
        bench.turn(4)
        check("not found: the other way is used, with the type set by hand",
              (bench.controller.snapshot()["device"]["backend"], opened[-1].forced),
              ("liquidctl", {3: "dc"}))
        check("and all three fans get a speed", {1, 2, 3} <= set(opened[-1].set))
        check("no alarm", bench.alarms(), [])
        Usb.works = False
        bench = Bench(two_wires, fans=(1, 2))
        bench.turn(4)
        check("without the other way: the kernel driver keeps the rest",
              (bench.controller.snapshot()["device"]["backend"], bench.fan(1)["connected"]),
              ("hwmon", True))
        check("and an alarm names the fan", bench.alarms(), ["fan:3:absent"])
        bench = Bench(lambda cfg: None, fans=(1, 2))
        bench.turn(4)
        check("an empty channel that nobody marked is no alarm", bench.alarms(), [])
    finally:
        backends.LiquidctlBackend = original


def test_lost_sensor_never_slows_a_fan() -> None:
    print("a lost sensor (F1, F10)")
    bench = Bench(fan1(sensors=["cpro:temp1", "cpro:temp2"]))
    bench.machine.probe(1, 68)
    bench.turn(6)
    before = bench.machine.duty(1)
    check("the fan follows the hot sensor", before, 95)
    bench.machine.probe(1, None)
    bench.turn()
    check("not slower without it", bench.machine.duty(1), before)
    check("the page says so", bench.fan()["reason"], "sensors-unavailable")
    bench.turn(20)
    check("an alarm names it", "sensor:cpro:temp1" in bench.alarms())
    bench.turn(60)
    check("still not slower after a minute", bench.machine.duty(1), before)
    missing = bench.fan()["missing"][0]
    check("since when, and the last value", (missing["id"], missing["last"], missing["since"]),
          ("cpro:temp1", 68.0, 1008.0))
    entry = next(s for s in bench.controller.snapshot()["sensors"] if s["id"] == "cpro:temp1")
    check("it stays in the list, marked", entry.get("missing"), True)
    bench.machine.probe(2, 72)
    bench.turn(4)
    check("the other sensor can still raise it", bench.machine.duty(1), 100)
    bench.machine.probe(1, 40)
    bench.machine.probe(2, 40)
    bench.turn(20)
    check("normal again when it is back", (bench.machine.duty(1), bench.alarms()), (30, []))

    bench = Bench(fan1(sensors=["cpro:temp1"]))
    bench.machine.probe(1, 70)
    bench.turn(6)
    bench.machine.probe(1, None)
    bench.turn(120)
    check("a fan at 100 % stays there without its only sensor", bench.machine.duty(1), 100)

    bench = Bench(fan1(sensors=["cpro:temp1"]))
    bench.turn(6)
    bench.machine.probe(1, None)
    bench.turn(4)
    check("a curve without any temperature: failsafe at once", bench.machine.duty(1), 80)

    bench = Bench(fan1(sensors=["cpro:temp1", "cpro:temp2"]))
    bench.turn(6)
    slow = bench.machine.duty(1)
    bench.machine.probe(1, None)
    bench.turn(28)
    check("a slow fan with a second sensor first keeps its speed",
          (slow, bench.machine.duty(1)), (30, 30))
    bench.turn(6)
    check("and has the failsafe speed after 30 seconds", bench.machine.duty(1), 80)

    for mode in ("fixed", "off"):
        bench = Bench(fan1(sensors=["cpro:temp1"], mode=mode, fixed_duty=30))
        bench.turn(6)
        bench.machine.probe(1, None)
        bench.turn(40)
        check(f"the same in mode {mode}", bench.machine.duty(1), 80)

    bench = Bench(fan1(sensors=["hwmon:gone:temp1"]))
    bench.turn()
    check("a sensor that was never there: failsafe at once", bench.machine.duty(1), 80)
    bench.turn(100)
    check("and an alarm", "sensor:hwmon:gone:temp1" in bench.alarms())


def test_unbelievable_readings() -> None:
    print("readings that cannot be true")
    bench = Bench(fan1(sensors=["hwmon:coretemp:temp1"]))
    bench.machine.cpu(66)
    bench.turn(6)
    before = bench.machine.duty(1)
    for value in (0, -128, 255):
        bench.machine.cpu(value)
        bench.turn(4)
        check(f"{value} degrees count as missing", (bench.machine.duty(1), bench.fan()["reason"]),
              (before, "sensors-unavailable"))


def test_stopped_fan() -> None:
    print("a stopped fan (F2)")
    bench = Bench(fan1(mode="fixed", fixed_duty=60))
    bench.turn(4)
    bench.machine.rpm(1, 0)
    bench.turn(28)
    check("not yet", bench.alarms(), [])
    bench.turn(6)
    check("an alarm after 30 seconds", bench.alarms(), ["fan:1:stopped"])
    bench.turn(2)
    check("a new attempt to start it, the others faster",
          [bench.machine.duty(i) for i in (1, 2, 3)], [100, 80, 80])
    check("the state names it", (bench.fan(1)["stopped"], bench.fan(1)["reason"],
                                 bench.fan(2)["stopped"], bench.fan(2)["reason"]),
          (True, "stalled", False, "raised"))
    bench.machine.rpm(1, 900)
    bench.turn(6)
    check("one good reading is not the end", bench.alarms(), ["fan:1:stopped"])
    bench.turn(12)
    check("over after 10 seconds of turning",
          (bench.alarms(), [bench.machine.duty(i) for i in (1, 2, 3)]), ([], [60, 30, 30]))

    bench = Bench(fan1(mode="fixed", fixed_duty=60))
    bench.turn(4)
    bench.machine.rpm(1, None)
    bench.turn(40)
    check("no speed signal at all counts as well", bench.alarms(), ["fan:1:stopped"])
    bench.controller.update_config({"fans": [{"index": 1, "two_wire": True}]})
    bench.turn(4)
    check("a fan with two wires never raises it", (bench.alarms(), bench.fan()["two_wire"]),
          ([], True))

    for name, values in (("switched off", {"mode": "off"}), ("not controlled", {"enabled": False}),
                         ("below its stop temperature", {"stop_below": 50}),
                         ("at 10 %", {"mode": "fixed", "fixed_duty": 10})):
        bench = Bench(fan1(**values))
        bench.machine.rpm(1, 0)
        bench.turn(120)
        check(f"no alarm for a fan that is {name}", bench.alarms(), [])
    bench = Bench()
    bench.turn(120)
    check("no alarm for channels without a fan", bench.alarms(), [])

    bench = Bench(lambda cfg: cfg["control"].update(stall_seconds=10))
    bench.turn(4)
    bench.machine.rpm(2, 0)
    bench.turn(14)
    check("the time can be chosen", bench.alarms(), ["fan:2:stopped"])

    bench = Bench(lambda cfg: (fan1(sensors=["cpro:temp1"])(cfg)))
    bench.turn(4)
    bench.machine.rpm(1, 0)
    bench.turn(40)
    bench.machine.probe(1, 95)
    bench.turn(4)
    check("a hot sensor whose only fan stands still: all fans at full speed",
          [bench.machine.duty(i) for i in (1, 2, 3)], [100, 100, 100])

    bench = Bench(fan1(mode="off", sensors=["cpro:temp1"]))
    bench.turn(4)
    bench.machine.rpm(1, 0)
    bench.machine.probe(1, 95)
    bench.turn(50)
    check("a fan that is off is watched while a temperature needs it",
          "fan:1:stopped" in bench.alarms())


def test_emergency_beats_everything() -> None:
    print("a high temperature beats every mode (F3)")
    for name, values in (("fixed", {"mode": "fixed", "fixed_duty": 30}), ("off", {"mode": "off"}),
                         ("stop below", {"stop_below": 120}), ("the mix", {"mix": "min"}),
                         ("the highest speed", {"max_duty": 40})):
        bench = Bench(fan1(sensors=["cpro:temp1", "cpro:temp2"], **values))
        bench.machine.probe(1, 95)
        bench.turn()
        check(f"95 degrees beats {name}", (bench.machine.duty(1), bench.fan()["reason"]),
              (100, "emergency"))
        check("a fan that does not follow it is left alone", bench.machine.duty(2), 30)

    bench = Bench(fan1(sensors=["cpro:temp1"]))
    bench.turn(4)
    bench.controller.override(1, 25, 3600)
    bench.controller.identify(1, 0, 60)
    bench.turn()
    check("the fan test runs", (bench.machine.duty(1), bench.fan()["reason"]), (0, "test"))
    bench.machine.probe(1, 95)
    bench.turn()
    check("it ends at once when it gets hot", bench.machine.duty(1), 100)
    for name, call in (("the fan test", lambda: bench.controller.identify(1, 0, 60)),
                       ("a manual speed", lambda: bench.controller.override(1, 20, 60))):
        try:
            call()
        except control.Refusal:
            check(f"{name} is refused while it is hot")
        else:
            check(f"{name} is refused while it is hot", False)
    bench.machine.probe(1, 40)
    bench.turn(6)
    check("the manual speed does not come back", (bench.machine.duty(1), bench.fan()["override"]),
          (30, False))

    bench = Bench(fan1(sensors=["cpro:temp1"]))
    bench.turn(4)
    bench.controller.identify(1, 0, 60)
    bench.machine.probe(1, 76)
    bench.turn()
    check("the fan test ends already at the warning", bench.fan()["reason"], "curve")

    bench = Bench()
    bench.machine.probe(1, 95)
    bench.turn()
    check("nobody follows the hot sensor: all fans",
          [bench.machine.duty(i) for i in (1, 2, 3)], [100, 100, 100])
    check("one alarm", bench.alarms(), ["temperature:other"])
    bench.machine.probe(1, 83)
    bench.turn(4)
    check("2 degrees lower is not enough", bench.machine.duty(1), 100)
    bench.machine.probe(1, 81.9)
    bench.turn(4)
    check("3 degrees lower is", bench.machine.duty(1), 30)
    bench.machine.probe(1, 95)
    bench.turn()
    bench.machine.probe(1, None)
    bench.turn(60)
    check("a hot sensor that disappears does not end it", bench.machine.duty(3), 100)

    bench = Bench(fan1(sensors=["cpro:temp1"], enabled=False))
    bench.machine.probe(1, 95)
    bench.turn()
    check("its fan is not controlled: the others help", bench.machine.duty(2), 100)


def test_limits_per_kind() -> None:
    print("limits per kind of device (F9)")
    folder = tempfile.mkdtemp()
    command = fake_arcconf(folder)

    def change(cfg):
        cfg["storage"].update(enabled=True, command=command)
        cfg["fans"][0]["sensors"] = ["arcconf:1:max"]
        cfg["fans"][1]["sensors"] = ["hwmon:coretemp:temp1"]
    bench = Bench(change)

    def drives(**temps):
        with open(os.path.join(folder, "drives.txt"), "w", encoding="utf-8") as handle:
            handle.write(drive_report({int(k[1:]): v for k, v in temps.items()}))
        bench.controller._storage.poll()
        bench.turn(4)

    drives(s1=40, s2=41)
    limits = bench.controller.snapshot()["limits"]
    check("drives: from their limit of 74", [limits["drive"][k] for k in
                                            ("reported", "warn", "full", "now", "count")],
          [74.0, 60.0, 66.0, 41.0, 2])
    check("processor: from its limit of 100",
          [limits["processor"][k] for k in ("reported", "warn", "full")], [100.0, 85.0, 88.0])
    check("others: fixed", [limits["other"][k] for k in ("warn", "full")], [75.0, 85.0])
    drives(s1=40, s2=67)
    check("67 degrees are too much for a drive", bench.machine.duty(1), 100)
    bench.machine.cpu(67)
    drives(s1=40, s2=41)
    check("and normal for a processor", (bench.machine.duty(2) < 100, bench.alarms()), (True, []))
    drives(s1=40, s2=61)
    check("a warning first", bench.controller.snapshot()["alarms"][0]["level"], "warn")

    bench.controller.update_config({"limits": {"drive": {"warn": 50, "full": 58}}})
    drives(s1=40, s2=59)
    check("the limit can be moved", bench.machine.duty(1), 100)
    try:
        bench.controller.update_config({"limits": {"drive": {"full": 80}}})
        check("not above what the drives report", False)
    except ValueError as exc:
        check("not above what the drives report", "74" in str(exc))
    bench.controller.update_config({"limits": {"drive": {"full": None, "warn": None}}})
    check("and be automatic again", bench.controller.snapshot()["limits"]["drive"]["full"], 66.0)

    # A drive that drops out must not simply vanish from "the hottest drive".
    drives(s1=40, s2=64)
    before = bench.machine.duty(1)
    drives(s1=40)
    bench.turn(20)
    check("a drive that disappears is missed", bench.machine.duty(1) >= before
          and "sensor:arcconf:1:slot2" in bench.alarms())


def test_one_core_belongs_to_the_processor() -> None:
    print("sensors of one device")
    bench = Bench(fan1(sensors=["hwmon:coretemp:temp1"]))
    bench.machine.cpu(90, number=2)
    bench.turn()
    check("a hot core: the fan of the processor is enough",
          [bench.machine.duty(i) for i in (1, 2, 3)], [100, 30, 30])
    bench = Bench(lambda cfg: cfg.update(limits_ignore=["cpro:temp1"]))
    bench.machine.probe(1, 95)
    bench.turn()
    check("a sensor can be declared meaningless", bench.machine.duty(1), 30)
    bench = Bench(lambda cfg: (cfg.update(limits_ignore=["cpro:temp1"]),
                               fan1(sensors=["cpro:temp1"])(cfg)))
    bench.machine.probe(1, 95)
    bench.turn()
    check("but not one that a fan follows", bench.machine.duty(1), 100)


def test_manual_speed_ends() -> None:
    print("a manual speed ends")
    bench = Bench()
    bench.turn(4)
    until = bench.controller.override(1, 65, 60)["until"]
    bench.turn()
    fan = bench.fan()
    check("it applies", (bench.machine.duty(1), fan["reason"], fan["override"], fan["until"]),
          (65, "manual", True, until))
    bench.turn(56)
    check("until its end", bench.machine.duty(1), 65)
    bench.turn(4)
    check("then the curve again", (bench.machine.duty(1), bench.fan()["until"]), (30, None))
    bench.controller.override(1, 65, 14400)
    bench.controller.clear_override(1)
    bench.turn(4)
    check("it can be ended", bench.machine.duty(1), 30)
    for duty, seconds in ((101, 60), (-1, 60), (50, 14401), (50, 0), (50, float("inf"))):
        try:
            bench.controller.override(1, duty, seconds)
            check(f"{duty} % for {seconds} s is refused", False)
        except ValueError:
            check(f"{duty} % for {seconds} s is refused")
    bench.controller.override(1, 65, 14400)
    bench.turn()
    bench.start()
    bench.turn(4)
    check("a restart ends it", (bench.fan()["override"], bench.fan()["reason"]), (False, "curve"))


def test_manual_speed_per_fan() -> None:
    print("every fan has its own time, or none")
    bench = Bench(fan1(sensors=["cpro:temp1"]))
    bench.turn(4)
    call = bench.controller.override
    call(1, 60, 1800)
    call(2, 65, 14400)
    check("no limit has no end", call(3, 70, permanent=True), {"until": None})
    bench.turn()

    def times():
        return [(f["duty"], f["manual_seconds"], f["permanent"]) for f in (bench.fan(i) for i in (1, 2, 3))]
    check("three fans, three times", times(), [(60, 1800, False), (65, 14400, False), (70, None, True)])
    before = bench.fan(1)["until"]
    call(1, 80, keep=True)
    call(3, 100, keep=True)
    bench.turn()
    check("another speed leaves the times alone", times(),
          [(80, 1800, False), (65, 14400, False), (100, None, True)])
    check("and the end", bench.fan(1)["until"], before)
    bench.turn(14500)
    check("the timed ones have ended, each by itself",
          [bench.fan(i)["reason"] for i in (1, 2, 3)], ["curve", "curve", "manual"])
    try:
        call(1, 50, keep=True)
        check("a speed that has ended cannot be changed", False)
    except control.Refusal:
        check("a speed that has ended cannot be changed")
    for how in ({}, {"seconds": 60, "permanent": True}, {"permanent": True, "keep": True}):
        try:
            call(1, 50, **how)
            check(f"{how} is refused", False)
        except ValueError:
            check(f"{how} is refused")

    call(1, 25, permanent=True)
    call(2, 65, 14400)
    bench.turn()
    bench.controller._housekeeping()
    bench.start()
    bench.turn()
    check("a restart keeps only what has no limit", [bench.fan(i)["permanent"] for i in (1, 2, 3)],
          [True, False, True])
    check("at the same speed", (bench.machine.duty(1), bench.machine.duty(3)), (25, 100))
    bench.controller.clear_override(3)
    bench.turn(4)
    check("it can be ended", bench.fan(3)["reason"], "curve")
    bench.machine.probe(1, 95)
    bench.turn()
    check("heat beats it", (bench.machine.duty(1), bench.fan()["reason"]), (100, "emergency"))
    bench.machine.probe(1, 40)
    bench.turn(6)
    check("and ends it", (bench.fan()["override"], bench.fan()["permanent"]), (False, False))
    bench.controller._housekeeping()
    bench.start()
    bench.turn()
    check("for good", [bench.fan(i)["override"] for i in (1, 2, 3)], [False] * 3)

    call = bench.controller.override
    call(1, 100, permanent=True)
    bench.turn()
    bench.machine.probe(1, 95)
    bench.turn()
    bench.machine.probe(1, 40)
    bench.turn(6)
    check("full speed stays full speed: nothing cools better",
          (bench.machine.duty(1), bench.fan()["permanent"]), (100, True))
    bench.controller.update_config({"fans": [{"index": 1, "enabled": False}]}, None)
    bench.turn()
    check("a fan that is no longer controlled has none", bench.fan()["permanent"], False)
    for damaged in ("{", "[]", '{"1": 500}', '{"1": NaN}', '{"x": 5}', '{"1": null}'):
        with open(os.path.join(bench.folder, "manual.json"), "w", encoding="utf-8") as handle:
            handle.write(damaged)
        bench.start()
        bench.turn()
        check(f"a damaged file is ignored: {damaged}", bench.fan()["override"], False)


def test_start_and_end() -> None:
    print("the first and the last speed")
    bench = Bench(fan1(ramp_down=3))
    bench.machine.set_duty(1, 90)
    bench.turn()
    check("it continues from the present speed", bench.machine.duty(1), 84)
    bench.controller._release_device()
    check("at the end: at least the failsafe speed",
          [bench.machine.duty(i) for i in (1, 2, 3)], [84, 80, 80])

    bench = Bench(fan1(mode="fixed", fixed_duty=95))
    bench.turn(4)
    bench.controller = None                 # as after a crash: nothing was released
    check("before", [bench.machine.duty(i) for i in (1, 2)], [95, 30])
    check("the process after the crash succeeds", control.leave_safe(bench.folder, bench.path), 0)
    check("max of last and failsafe", [bench.machine.duty(i) for i in (1, 2, 3)], [95, 80, 80])
    for i in (1, 2, 3):
        bench.machine.set_duty(i, 20)
    control.leave_safe(os.path.join(bench.folder, "nothing-here"), bench.path)
    check("also when the last speeds are not known",
          [bench.machine.duty(i) for i in (1, 2, 3)], [80, 80, 80])
    target = os.path.join(bench.folder, "elsewhere.json")
    os.replace(os.path.join(bench.folder, "duties.json"), target)
    os.symlink(target, os.path.join(bench.folder, "duties.json"))
    control.leave_safe(bench.folder, bench.path)
    check("a link in the place of the note is not followed", bench.machine.duty(1), 80)


def test_failing_device() -> None:
    print("a device that fails")
    bench = Bench()
    bench.turn(4)
    written = []
    real = bench.controller._backend.set_duty

    def broken(index, duty):
        written.append(index)
        if index == 1:
            raise backends.BackendError("cannot set fan1 duty")
        real(index, duty)
    bench.controller._backend.set_duty = broken
    bench.machine.probe(2, 60)
    bench.turn()
    check("one fan that cannot be set does not stop the others", written, [1, 2, 3, 4, 5, 6])
    check("the others got their speed", bench.machine.duty(2), 75)
    check("the page says so", bench.controller.snapshot()["connected"], False)
    check("and an alarm", bench.alarms(), ["device"])
    bench.turn(10)
    check("it connects again by itself", (bench.controller.snapshot()["connected"],
                                          bench.machine.duty(1), bench.alarms()), (True, 75, []))


def test_missing_device_is_logged() -> None:
    print("a missing fan controller at the start (F16)")
    logging.disable(logging.NOTSET)
    records = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append((record.levelname, record.getMessage()))
    logging.getLogger("fanctl").addHandler(Keep())
    logging.getLogger("fanctl").propagate = False
    bench = Bench()
    backends.HWMON_ROOT = os.path.join(bench.folder, "none")
    bench.turn(30)
    lines = [text for level, text in records if level == "ERROR" and "cannot be reached" in text]
    check("logged as an error, once by the connection and once by the alarm", len(lines), 2)
    check("the temperatures are still read", bool(bench.controller.snapshot()["temps"]))


def test_failing_loop() -> None:
    print("control steps that fail (F5)")
    told = []

    class Systemd:
        def alive(self):
            told.append("alive")

        def stopping(self):
            pass
    bench = Bench()
    bench.controller._notifier = Systemd()
    bench.turn(4)
    check("every complete turn is a sign of life", told, ["alive"] * 2)
    real = bench.controller._judge_temperatures

    def fail():
        raise RuntimeError("a fault in the program")
    bench.controller._judge_temperatures = fail
    bench.turn(20)
    check("a failed one is not", told, ["alive"] * 2)
    state = bench.controller.snapshot()
    check("the age of the last turn grows", state["loop_age"], 20.0)
    check("the page shows the error", "a fault in the program" in state["error"])
    check("an alarm", bench.alarms(), ["loop"])
    check("the fans are held at the failsafe speed",
          [bench.machine.duty(i) for i in (1, 2, 3)], [80, 80, 80])
    bench.controller._judge_temperatures = real
    bench.turn(20)
    check("all normal afterwards", (bench.controller.snapshot()["error"], bench.alarms(),
                                    bench.machine.duty(1)), (None, [], 30))


def test_nvme_names_follow_the_drive() -> None:
    print("names of fast drives (F15)")
    bench = Bench()
    bench.machine.nvme("hwmon2", "DEMO-A", 45)
    bench.machine.nvme("hwmon3", "DEMO-B", 60)
    host = bench.controller._host
    host.scan()
    bench.turn()
    temps = bench.controller.snapshot()["temps"]
    check("two drives", (temps["hwmon:nvme:temp1"], temps["hwmon:nvme#2:temp1"]), (45.0, 60.0))
    bench.controller._housekeeping()
    bench.machine.unplug("hwmon2")
    host.scan()
    bench.turn()
    temps = bench.controller.snapshot()["temps"]
    check("the second keeps its name", (temps.get("hwmon:nvme:temp1"), temps["hwmon:nvme#2:temp1"]),
          (None, 60.0))
    bench.start()
    bench.turn()
    temps = bench.controller.snapshot()["temps"]
    check("after a restart as well", (temps.get("hwmon:nvme:temp1"), temps.get("hwmon:nvme#2:temp1")),
          (None, 60.0))
    check("no serial number in the answer", "DEMO-B" in str(bench.controller.snapshot()), False)


if __name__ == "__main__":
    import selftest
    sys.exit(selftest.main(["test_cooling"]))
