"""A small stand-in for systemd and the account tools, for the installer tests.

`make_commands(folder)` writes `systemctl`, `getent`, `useradd`, `userdel` and
`modprobe` into a folder for the search path. Services are really started: the
command comes from the unit file, with every path moved below DESTDIR.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time

COMMANDS = ("systemctl", "getent", "useradd", "userdel", "modprobe")
PLACES = ("/opt/", "/etc/", "/var/lib/", "/run/")


def make_commands(folder: str) -> str:
    os.makedirs(folder, exist_ok=True)
    for name in COMMANDS:
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f'#!/bin/sh\nexec "{sys.executable}" "{os.path.abspath(__file__)}" '
                         f'{name} "$@"\n')
            os.fchmod(handle.fileno(), stat.S_IRWXU)
    return folder


class Systemd:
    def __init__(self):
        self.root = os.environ["DESTDIR"]
        self.units = os.path.join(self.root, "etc/systemd/system")
        self.place = os.path.join(self.root, "fake-systemd")
        os.makedirs(self.place, exist_ok=True)
        self.extra = json.loads(os.environ.get("FAKE_EXTRA", "{}"))

    def file(self, unit: str, kind: str) -> str:
        return os.path.join(self.place, f"{unit}.{kind}")

    def read(self, unit: str) -> dict[str, str]:
        found = {}
        with open(os.path.join(self.units, unit), encoding="utf-8") as handle:
            for line in handle:
                key, mark, value = line.strip().partition("=")
                if mark and not key.startswith("#"):
                    found[key] = value
        return found

    def moved(self, text: str) -> str:
        for place in PLACES:
            text = text.replace(place, self.root + place)
        return text

    def words(self, unit: str, line: str) -> list[str]:
        return self.moved(line).split() + self.extra.get(unit, [])

    def pid(self, unit: str) -> int | None:
        try:
            with open(self.file(unit, "pid"), encoding="utf-8") as handle:
                number = int(handle.read())
            os.kill(number, 0)
            return number
        except (OSError, ValueError):
            return None

    def start(self, unit: str) -> bool:
        settings = self.read(unit)
        if not unit.endswith(".service"):
            return True
        environment = {**os.environ, **dict(
            pair.split("=", 1) for pair in self.moved(settings.get("Environment", "")).split())}
        directory = settings.get("WorkingDirectory", "/")
        with open(self.file(unit, "log"), "ab") as log:
            child = subprocess.Popen(self.words(unit, settings["ExecStart"]), env=environment,
                                     cwd=directory if directory == "/" else self.moved(directory),
                                     stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                     start_new_session=True)
        with open(self.file(unit, "pid"), "w", encoding="utf-8") as handle:
            handle.write(str(child.pid))
        return True

    def stop(self, unit: str) -> None:
        number = self.pid(unit)
        if number:
            os.kill(number, signal.SIGTERM)
            end = time.monotonic() + 10
            while self.pid(unit) and time.monotonic() < end:
                time.sleep(0.02)
            if self.pid(unit):
                os.kill(number, signal.SIGKILL)
        if os.path.exists(self.file(unit, "pid")):
            os.unlink(self.file(unit, "pid"))
            settings = self.read(unit)
            if "ExecStopPost" in settings:
                environment = {**os.environ, **dict(
                    pair.split("=", 1) for pair in self.moved(settings["Environment"]).split())}
                subprocess.run(self.words(unit, settings["ExecStopPost"]), env=environment,
                               cwd="/", check=False, capture_output=True, timeout=30)

    def run(self, words: list[str]) -> int:
        with open(os.path.join(self.place, "calls"), "a", encoding="utf-8") as handle:
            handle.write(" ".join(words) + "\n")
        now = "--now" in words
        verb, *units = [word for word in words if not word.startswith("--")]
        if verb == "daemon-reload":
            return 0
        if verb == "is-active":
            return 0 if all(self.pid(unit) for unit in units) else 3
        for unit in units:
            enabled = self.file(unit, "enabled")
            if verb == "enable":
                with open(enabled, "w", encoding="utf-8"):
                    pass
            if verb == "disable" and os.path.exists(enabled):
                os.unlink(enabled)
            if verb in ("stop", "restart", "try-restart") or (verb == "disable" and now):
                running = self.pid(unit)
                self.stop(unit)
                if verb == "try-restart" and not running:
                    continue
            if verb in ("start", "restart", "try-restart") or (verb == "enable" and now):
                self.start(unit)
        return 0


def main() -> int:
    name, *words = sys.argv[1:]
    if name == "systemctl":
        return Systemd().run(words)
    accounts = os.path.join(os.environ["DESTDIR"], "fake-accounts")
    if name == "getent":
        return 0 if os.path.exists(accounts) else 2
    if name == "useradd":
        with open(accounts, "w", encoding="utf-8") as handle:
            handle.write(" ".join(words))
    if name == "userdel":
        os.unlink(accounts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
