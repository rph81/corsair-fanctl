"""Temperature sources.

Sensors come from several places and share one flat id namespace so a fan curve
can bind to any of them:

``cpro:tempN``            one of the four Commander Pro probes
``hwmon:<driver>:tempN``  any Linux hwmon temperature (coretemp, k10temp, nvme,
                          drivetemp, acpitz, ...)
``arcconf:...``           drives and sensors of an Adaptec/Microsemi controller

Ids are built from the *driver name* rather than the ``hwmonN`` index, because
the kernel does not guarantee stable hwmon numbering across reboots.  When a
driver appears more than once (two NVMe drives, say) the later ones get a
``#2``, ``#3`` suffix.  Which device has which suffix is remembered by its
serial number: when the first of two drives fails, the second one keeps its
own name instead of moving up.
"""

from __future__ import annotations

import glob
import logging
import os
import re
import time
from dataclasses import dataclass, field

from . import limits

LOG = logging.getLogger("fanctl.sensors")

HWMON_ROOT = "/sys/class/hwmon"
# The kernel driver calls its device `corsaircpro`; `corsair-cpro` is the name
# of the module and is accepted as well.
CPRO_NAMES = ("corsaircpro", "corsair-cpro")
EXCLUDED_DRIVERS = set(CPRO_NAMES)
RESCAN_INTERVAL = 30.0
MAX_REMEMBERED = 64

PRETTY_NAMES = {
    "coretemp": "CPU (Intel)",
    "k10temp": "CPU (AMD)",
    "zenpower": "CPU (AMD)",
    "nvme": "NVMe",
    "drivetemp": "Drive",
    "acpitz": "ACPI",
    "pch_cannonlake": "PCH",
    "pch_skylake": "PCH",
    "iwlwifi_1": "Wi-Fi",
}

DRIVER_KINDS = {"coretemp": "processor", "k10temp": "processor", "zenpower": "processor",
                "nvme": "nvme", "drivetemp": "drive"}


@dataclass
class Sensor:
    """One temperature in one turn of the control loop."""

    id: str
    label: str
    source: str                    # device | host | storage
    kind: str = "other"
    value: float | None = None
    reported: float | None = None  # the limit that the device itself reports
    # Sensors of one device share a group: a fan that follows the processor
    # package also cools the single cores.
    group: str | None = None
    judged: bool = True            # whether the thresholds apply to it
    members: list = field(default_factory=list)  # ids, for "the hottest of ..."


def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return None


def _read_temperature(path: str) -> float | None:
    raw = _read(path)
    try:
        return int(raw) / 1000.0 if raw is not None else None
    except ValueError:
        return None


def identity(hwmon_dir: str) -> tuple[str, bool]:
    """(something that belongs to this device only, whether it survives a boot)."""
    device = os.path.join(hwmon_dir, "device")
    for name in ("serial", "wwid"):
        value = _read(os.path.join(device, name))
        if value:
            return f"{name}:{value}", True
    # Without a serial number the place where the device is connected has to
    # do: a PCI address, `coretemp.0`, a SCSI address.
    for link in (os.path.join(device, "device"), device):
        if os.path.exists(link):
            return f"path:{os.path.basename(os.path.realpath(link))}", True
    return f"dir:{os.path.basename(hwmon_dir)}", False


class HostSensors:
    """Discovers and reads Linux hwmon temperature inputs."""

    def __init__(self, remembered: dict | None = None) -> None:
        self._entries: list[dict] = []
        self._last_scan = 0.0
        # driver -> {identity: occurrence number}
        self._numbers: dict[str, dict[str, int]] = {}
        self._lasting: set[tuple[str, str]] = set()
        self.changed = False       # the numbers should be stored
        for driver, numbers in (remembered or {}).items():
            if not isinstance(numbers, dict):
                continue
            for name, number in numbers.items():
                if isinstance(number, int) and 0 < number <= MAX_REMEMBERED:
                    self._numbers.setdefault(str(driver), {})[str(name)] = number
                    self._lasting.add((str(driver), str(name)))

    def numbers(self) -> dict:
        """What has to be stored so that names survive a restart."""
        return {driver: kept for driver, numbers in self._numbers.items()
                if (kept := {name: number for name, number in numbers.items()
                             if (driver, name) in self._lasting})}

    def _number(self, driver: str, hwmon_dir: str) -> int:
        name, lasting = identity(hwmon_dir)
        numbers = self._numbers.setdefault(driver, {})
        if name not in numbers:
            used = set(numbers.values())
            numbers[name] = next(n for n in range(1, len(used) + 2) if n not in used)
            if lasting and len(self._lasting) < MAX_REMEMBERED:
                self._lasting.add((driver, name))
                self.changed = True
        return numbers[name]

    def scan(self) -> list[dict]:
        """(Re)enumerate hwmon temperature inputs. Cheap enough to call often."""
        entries: list[dict] = []
        folders = sorted(glob.glob(os.path.join(HWMON_ROOT, "hwmon*")),
                         key=lambda path: int("0" + re.sub(r"\D", "", os.path.basename(path))))
        for hwmon_dir in folders:
            driver = _read(os.path.join(hwmon_dir, "name"))
            if not driver or driver in EXCLUDED_DRIVERS:
                continue
            numbers = sorted(int(match[1]) for name in self._list(hwmon_dir)
                             if (match := re.fullmatch(r"temp(\d+)_input", name)))
            if not numbers:
                continue

            occurrence = self._number(driver, hwmon_dir)
            key = driver if occurrence == 1 else f"{driver}#{occurrence}"
            pretty = PRETTY_NAMES.get(driver, driver)
            if occurrence > 1:
                pretty = f"{pretty} {occurrence}"
            kind = DRIVER_KINDS.get(driver, "other")

            reported = {}
            for number in numbers:
                candidates = (_read_temperature(os.path.join(hwmon_dir, f"temp{number}_{name}"))
                              for name in ("crit", "max"))
                reported[number] = next(
                    (value for value in candidates
                     if limits.plausible_limit(kind, value) is not None), None)
            shared = min((value for value in reported.values() if value is not None), default=None)

            for number in numbers:
                label = _read(os.path.join(hwmon_dir, f"temp{number}_label"))
                own = reported[number]
                entries.append({
                    "id": f"hwmon:{key}:temp{number}",
                    "label": f"{pretty} · {label or f'temp{number}'}",
                    "path": os.path.join(hwmon_dir, f"temp{number}_input"),
                    "kind": kind,
                    "group": f"hwmon:{key}" if kind in ("processor", "nvme") else None,
                    "reported": own if own is not None or kind != "processor" else shared,
                    # The further sensors of an NVMe drive sit on its chips and
                    # are far hotter than the drive itself. The limit that the
                    # drive reports is defined for the first one only.
                    "judged": not (kind == "nvme" and own is None and shared is not None),
                })

        self._entries = entries
        self._last_scan = time.monotonic()
        return entries

    @staticmethod
    def _list(folder: str) -> list[str]:
        try:
            return os.listdir(folder)
        except OSError:
            return []

    def maybe_rescan(self) -> None:
        if time.monotonic() - self._last_scan >= RESCAN_INTERVAL:
            self.scan()

    def read(self) -> list[Sensor]:
        """Every known sensor. `value` is None when it cannot be read now."""
        if not self._entries:
            self.scan()
        result, failed = [], False
        for entry in self._entries:
            value = _read_temperature(entry["path"])
            failed = failed or value is None
            if value is not None and not limits.plausible_reading(entry["kind"], value):
                value = None
            result.append(Sensor(entry["id"], entry["label"], "host", entry["kind"], value,
                                 entry["reported"], entry["group"], entry["judged"]))
        if failed:
            self._last_scan = min(self._last_scan, time.monotonic() - RESCAN_INTERVAL + 5.0)
        return result

    def read_all(self) -> dict[str, float]:
        """Return {sensor_id: degrees C} for every host sensor readable now."""
        return {s.id: s.value for s in self.read() if s.value is not None}

    def catalog(self) -> list[dict]:
        return [{"id": e["id"], "label": e["label"], "source": "host"} for e in self._entries]


def device_sensors(description: dict, readings: dict) -> list[Sensor]:
    """The probes of the Commander Pro itself."""
    result = []
    for probe in description.get("probes", []):
        if probe.get("connected"):
            value = readings.get(probe["index"])
            if value is not None and not limits.plausible_reading("other", value):
                value = None
            result.append(Sensor(f"cpro:temp{probe['index']}",
                                 f"Commander Pro · Probe {probe['index']}", "device", "other",
                                 value))
    return result


def mix(values: list[float], how: str) -> float:
    if how == "avg":
        return sum(values) / len(values)
    if how == "min":
        return min(values)
    return max(values)
