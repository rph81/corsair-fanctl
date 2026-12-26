"""When a temperature calls for a warning, and when for full fan speed.

Every sensor belongs to a kind of device. Most devices report the temperature
they are built for; the two thresholds lie below it. The operator can move
them per kind, but never above what the device reports.
"""

from __future__ import annotations

RELEASE = 3.0               # a threshold is left again this far below it

# Distance of (warn, full) below the limit that the device reports.
_BELOW = {"drive": (14.0, 8.0), "processor": (15.0, 12.0), "nvme": (15.0, 8.0)}
# Fixed thresholds for kinds without a usable limit of their own.
_FIXED = {"controller": (75.0, 85.0), "other": (75.0, 85.0)}
# What is assumed when a device of these kinds reports no limit.
_ASSUMED = {"drive": 70.0, "processor": 95.0, "nvme": 80.0}

# Drivers report nonsense for "no limit", from 0 to 65261 degrees.
_PLAUSIBLE = {"other": (60.0, 130.0)}


def plausible_limit(kind: str, value: float | None) -> float | None:
    low, high = _PLAUSIBLE.get(kind, (40.0, 130.0))
    return value if value is not None and low <= value <= high else None


def plausible_reading(kind: str, value: float) -> bool:
    """A failing sensor often answers 0 or a very large number.

    Neither may be believed: 0 would slow the fan down. An input to which
    nothing is connected typically reads 127, which must not start an alarm.
    """
    if kind in ("drive", "processor", "nvme", "controller"):
        return 1.0 <= value <= 150.0
    return -40.0 <= value < 125.0


def thresholds(kind: str, reported: float | None, chosen: dict | None = None
               ) -> tuple[float, float]:
    """(warn, full) for one sensor. `warn` is always below `full`."""
    if kind in _BELOW:
        base = reported if reported is not None else _ASSUMED[kind]
        warn, full = base - _BELOW[kind][0], base - _BELOW[kind][1]
    else:
        warn, full = _FIXED.get(kind, _FIXED["other"])
    chosen = chosen or {}
    if chosen.get("full") is not None:
        full = float(chosen["full"])
    if chosen.get("warn") is not None:
        warn = float(chosen["warn"])
    if reported is not None:
        full = min(full, reported)
    return min(warn, full - 1.0), full


class Heat:
    """Remembers which sensors are above a threshold.

    The state is left 3 degrees below the threshold. It is also kept when the
    sensor stops answering: a sensor that was too hot when it disappeared is
    the last one for which the cooling may be reduced.
    """

    def __init__(self) -> None:
        self._state: dict[str, dict] = {}

    def update(self, sensor: str, value: float | None, warn: float, full: float) -> None:
        state = self._state.get(sensor, {"warn": False, "full": False})
        if value is not None:
            for name, limit in (("warn", warn), ("full", full)):
                state[name] = value >= limit or (state[name] and value > limit - RELEASE)
        if state["warn"] or state["full"]:
            self._state[sensor] = state
        else:
            self._state.pop(sensor, None)

    def forget(self, sensor: str) -> None:
        self._state.pop(sensor, None)

    def level(self, sensor: str) -> str | None:
        state = self._state.get(sensor)
        if not state:
            return None
        return "full" if state["full"] else "warn"

    def sensors(self, level: str) -> list[str]:
        """Sensors at `level` or above it."""
        return [name for name, state in self._state.items()
                if state["full"] or (level == "warn" and state["warn"])]
