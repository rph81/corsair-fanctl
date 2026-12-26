#!/usr/bin/env python3
"""Runs both processes on a simulated computer. No hardware and no root needed.

    python3 tools/devsim.py --port 8394

The temperatures react to the speeds that the program sets. Faults can be
caused at the start or while it runs, with a second command:

    python3 tools/devsim.py --port 8394 --stop-fan 2 --drop-sensor cpro:temp1
    python3 tools/devsim.py --at DIR --heat-drive 1=68 --damage-arcconf damaged
    python3 tools/devsim.py --at DIR --turn-fan 2 --restore-sensor cpro:temp1

DIR is printed at the start. The key for changes is printed as well; it is made
for this simulation only.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT]

from fanctl import config, guard, settings  # noqa: E402
from machine import Machine, drive_report, fake_arcconf  # noqa: E402

FANS = (1, 2, 3, 4, 5)
TWO_WIRE = 5                            # has a pwm file and no speed signal
ZONES = {1: (1, 2), 2: (3,), 3: (4,)}   # which fans cool which probe
DRIVES = (1, 2, 6, 7)
MODES = ("", "damaged", "error", "empty", "slow")


# --------------------------------------------------------------------------
# faults, in a file that the running simulation reads
# --------------------------------------------------------------------------

def add_switches(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("faults")
    group.add_argument("--stop-fan", type=int, action="append", default=[], metavar="N")
    group.add_argument("--turn-fan", type=int, action="append", default=[], metavar="N")
    group.add_argument("--drop-sensor", action="append", default=[], metavar="ID",
                       help="cpro:tempN or hwmon:coretemp:tempN")
    group.add_argument("--restore-sensor", action="append", default=[], metavar="ID")
    group.add_argument("--heat-sensor", action="append", default=[], metavar="ID=C",
                       help="a fixed temperature; ID= for the normal one again")
    group.add_argument("--heat-drive", action="append", default=[], metavar="SLOT=C")
    group.add_argument("--damage-arcconf", choices=MODES, default=None,
                       help="how the drive controller answers; '' for normal")
    group.add_argument("--remove-device", action="store_true", default=None,
                       help="take the fan controller away")
    group.add_argument("--return-device", action="store_false", dest="remove_device")


def change_faults(folder: str, args) -> dict:
    path = os.path.join(folder, "faults.json")
    try:
        with open(path, encoding="utf-8") as handle:
            faults = json.load(handle)
    except FileNotFoundError:
        faults = {"stopped": [], "dropped": [], "heat": {}, "drives": {}, "device": True}
    faults["stopped"] = sorted((set(faults["stopped"]) | set(args.stop_fan))
                               - set(args.turn_fan))
    faults["dropped"] = sorted((set(faults["dropped"]) | set(args.drop_sensor))
                               - set(args.restore_sensor))
    for name, items in (("heat", args.heat_sensor), ("drives", args.heat_drive)):
        for item in items:
            key, _, value = item.partition("=")
            if value:
                faults[name][key] = float(value)
            else:
                faults[name].pop(key, None)
    if args.remove_device is not None:
        faults["device"] = not args.remove_device
    settings.write_atomic(path, json.dumps(faults).encode(), sync=False)
    if args.damage_arcconf is not None:
        settings.write_atomic(os.path.join(folder, "arcconf-mode"),
                              args.damage_arcconf.encode(), sync=False)
    return faults


# --------------------------------------------------------------------------
# the computer
# --------------------------------------------------------------------------

class Simulation:
    """More airflow pulls every zone towards the temperature of the room."""

    def __init__(self, folder: str, random_load: bool = True):
        self.folder = folder
        self.machine = Machine(folder, fans=FANS, probes=ZONES)
        self.machine.rpm(TWO_WIRE, None)
        self.machine.remove(self.machine.device, f"fan{TWO_WIRE}_label")
        self.machine.nvme("hwmon2", "EXAMPLE-NVME-1", 48)
        self.rpm = {index: 900.0 for index in FANS}
        self.temps = {probe: 36.0 for probe in ZONES}
        self.drives = {slot: 38.0 + slot % 3 for slot in DRIVES}
        self.cpu, self.load, self.random_load = 48.0, 0.3, random_load
        shutil.copy(os.path.join(HERE, "fixtures", "arcconf-ad.txt"),
                    os.path.join(folder, "controller.txt"))
        self.away = os.path.join(folder, "device-away")
        self.report()

    def report(self) -> None:
        settings.write_atomic(os.path.join(self.folder, "drives.txt"), drive_report(
            {slot: round(value) for slot, value in self.drives.items()}).encode(), sync=False)

    def step(self, faults: dict) -> None:
        machine = self.machine
        if faults["device"] != os.path.exists(machine.device):
            os.rename(*((self.away, machine.device) if faults["device"]
                        else (machine.device, self.away)))
        if self.random_load:
            self.load = min(1.0, max(0.05, self.load + random.uniform(-0.05, 0.05)))
        duties = {index: machine.duty(index) if faults["device"] else 60 for index in FANS}
        for index in FANS:
            target = 0 if duties[index] < 5 or index in faults["stopped"] else \
                300 + duties[index] * 16 + random.uniform(-15, 15)
            self.rpm[index] += (target - self.rpm[index]) * 0.5
            if index != TWO_WIRE and faults["device"]:
                machine.rpm(index, 0 if self.rpm[index] < 60 else round(self.rpm[index]))
        for probe, fans in ZONES.items():
            airflow = sum(min(1.0, self.rpm[fan] / 1900) for fan in fans) / len(fans)
            self.temps[probe] += (26 + 34 * self.load - 16 * airflow - self.temps[probe]) * 0.1
            name = f"cpro:temp{probe}"
            if faults["device"]:
                machine.probe(probe, None if name in faults["dropped"]
                              else faults["heat"].get(name, self.temps[probe]))
        self.cpu += (40 + 35 * self.load - self.cpu) * 0.2
        for number in (1, 2, 3):
            name = f"hwmon:coretemp:temp{number}"
            machine.cpu(None if name in faults["dropped"] else
                        faults["heat"].get(name, self.cpu - number + 1), number)
        for slot in self.drives:
            self.drives[slot] = faults["drives"].get(str(slot), 38.0 + slot % 3 + 6 * self.load)
        self.report()


def prepare(folder: str, config_path: str | None, port: int, bind: str, name: str | None,
            interval: float) -> tuple[str, str, str]:
    """The settings files. Returns (core.json, web.json, the key)."""
    core_path = config_path or os.path.join(folder, "core.json")
    cfg, _problem = settings.load_core(core_path)
    if not settings.SettingsFile(core_path).exists():
        for index, sensors in {1: ["cpro:temp1"], 2: ["cpro:temp1", "hwmon:coretemp:temp1"],
                               3: ["arcconf:1:max"], 4: ["cpro:temp3"],
                               5: ["hwmon:coretemp:temp1"]}.items():
            cfg["fans"][index - 1]["sensors"] = sensors
        for index, title in enumerate(("Front", "Processor", "Drive cage", "Rear", "Top"), 1):
            cfg["fans"][index - 1]["name"] = title
        cfg["fans"][TWO_WIRE - 1]["two_wire"] = True
        cfg["fans"][5]["enabled"] = False
        cfg["sensor_names"] = {"cpro:temp1": "Intake", "cpro:temp3": "Exhaust"}
        cfg["control"]["interval"] = min(1.0, interval)
    cfg["storage"].update(command=fake_arcconf(folder), interval=5.0, timeout=5.0)
    settings.SettingsFile(core_path).save(cfg)

    key, web_path = guard.new_key(), os.path.join(folder, "web.json")
    web = settings.default_web()
    web.update(bind=bind, port=port, tls_port=port + 100, key_hash=guard.hash_key(key),
               allowed_names=[name] if name else [])
    settings.SettingsFile(web_path, 0o640).save(web)
    return core_path, web_path, key


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--at", metavar="DIR", help="change the faults of a running simulation")
    parser.add_argument("--port", type=int, default=8394)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--allow-name", help="a further name under which the page is opened")
    parser.add_argument("--config", help="use this core.json and keep it")
    parser.add_argument("--dir", help="work in this folder and keep it")
    parser.add_argument("--step", type=float, default=1.0, help="seconds between two steps")
    parser.add_argument("--quiet-seconds", type=float, default=5.0,
                        help="no alarm messages for this long after the start")
    parser.add_argument("--steady", action="store_true", help="a constant load, for page tests")
    parser.add_argument("--log-level", default="info")
    add_switches(parser)
    args = parser.parse_args()
    if args.at:
        print(json.dumps(change_faults(args.at, args)))
        return 0

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    folder = os.path.abspath(args.dir) if args.dir else tempfile.mkdtemp(prefix="fanctl-sim-")
    os.makedirs(folder, exist_ok=True)
    simulation = Simulation(folder, not args.steady)
    change_faults(folder, args)
    core_path, web_path, key = prepare(folder, args.config, args.port, args.bind,
                                       args.allow_name, args.step)
    socket_path = os.path.join(folder, "core.sock")
    if len(socket_path) > 100:             # the limit of the operating system
        socket_path = os.path.join(tempfile.mkdtemp(prefix="fs-", dir="/tmp"), "core.sock")

    environment = {**os.environ, "PYTHONPATH": ROOT, "PYTHONDONTWRITEBYTECODE": "1"}
    commands = {
        "core": ["fanctl.core", "--config", core_path, "--state-dir", folder, "--runtime-dir",
                 os.path.join(folder, "run"), "--socket", socket_path, "--web-user", "",
                 "--allow-uid", str(os.getuid()), "--hwmon-root", simulation.machine.root,
                 "--quiet-seconds", str(args.quiet_seconds), "--log-level", args.log_level],
        "web": ["fanctl.web", "--config", web_path, "--state-dir", folder, "--socket",
                socket_path, "--log-level", args.log_level],
    }
    children = {}
    try:
        for name, words in commands.items():
            children[name] = subprocess.Popen([sys.executable, "-m", *words], env=environment)
        print(f"folder: {folder}\nkey:    {key}\n"
              f"page:   http://{args.bind}:{args.port}/\n"
              f"encrypted: https://{args.bind}:{args.port + 100}/\n"
              f"processes: core {children['core'].pid}, web {children['web'].pid}", flush=True)
        while True:
            with open(os.path.join(folder, "faults.json"), encoding="utf-8") as handle:
                simulation.step(json.load(handle))
            for name, child in children.items():
                if child.poll() is not None:
                    # As systemd would do it.
                    print(f"{name} ended ({child.returncode}) and is started again", flush=True)
                    children[name] = subprocess.Popen(
                        [sys.executable, "-m", *commands[name]], env=environment)
            time.sleep(args.step)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in children.values():
            child.terminate()
        for child in children.values():
            try:
                child.wait(15)
            except subprocess.TimeoutExpired:
                child.kill()
        if not args.dir:
            shutil.rmtree(folder, ignore_errors=True)
        if not socket_path.startswith(folder):
            shutil.rmtree(os.path.dirname(socket_path), ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
