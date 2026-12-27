"""The settings: defaults, safe ranges, merging and the move from version 1.

The settings are plain JSON documents so that no third-party parser is needed
on the Proxmox host.  Everything that arrives from outside goes through
`normalize()`, which fills in defaults and clamps values into safe ranges; the
control loop can therefore trust the settings without checking them again.

How they are stored safely is the subject of `settings.py`.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

FAN_COUNT = 6
MAX_FAVORITES = 10
MAX_CHART_SENSORS = 32
MAX_SENSOR_NAMES = 128
MAX_SENSOR_NAME = 40
MAX_SENSOR_ID = 128
MIN_FAILSAFE_DUTY = 20      # the duty used when a sensor is lost or on exit
MAX_INTERVAL = 5.0          # the health check and the watchdog expect a turn at least this often
STALL_SECONDS = (10, 30, 60)
KINDS = ("drive", "processor", "nvme", "controller", "other")
LIMIT_RANGE = (35.0, 120.0)

DEFAULT_CURVE = [[30, 20], [40, 30], [50, 50], [60, 75], [70, 100]]


def _default_fan(index: int) -> dict:
    return {
        "index": index,
        "name": f"Fan {index}",
        "enabled": True,
        "mode": "curve",            # curve | fixed | off
        "fixed_duty": 50,
        "sensors": [],              # sensor ids; empty => failsafe duty
        "mix": "max",               # max | avg | min
        "curve": [list(p) for p in DEFAULT_CURVE],
        "min_duty": 20,
        "max_duty": 100,
        "hysteresis": 1.5,          # degC of dead-band on the control temperature
        "ramp_up": 25.0,            # max duty increase per second
        "ramp_down": 3.0,           # max duty decrease per second
        "stop_below": None,         # degC below which the fan is stopped entirely
        "spin_up_duty": 60,         # kick duty used when starting from 0
        "spin_up_ms": 800,
        # None = trust the controller's auto-detection. "dc"/"pwm" force the
        # channel, which is what a 2-wire fan (no tach wire) needs: with nothing
        # to sense, the Commander Pro often reports the channel as empty.
        "force_mode": None,
        # A fan with two wires has no speed signal. It never raises the alarm
        # for a stopped fan; the temperatures it follows are watched instead.
        "two_wire": False,
    }


def default_config() -> dict:
    return {
        "version": 2,
        "control": {
            "backend": "auto",              # auto | hwmon | liquidctl
            "interval": 2.0,
            "failsafe_duty": 80,
            "stall_seconds": 30,            # how long a fan may stand still
            "reassert_seconds": 30.0,
        },
        # Per kind of device: from `warn` an alarm, from `full` every fan that
        # follows the sensor runs at 100 %. None = derived from the limit that
        # the device itself reports, see limits.py.
        "limits": {kind: {"warn": None, "full": None} for kind in KINDS},
        # Sensors without any meaning for cooling, for example an input of the
        # mainboard to which nothing is connected. NOT for a sensor that a fan
        # follows: such an entry has no effect.
        "limits_ignore": [],
        "alarms": {"email": True},
        "history": {
            "days": 7,                  # full detail for 24 hours, then one point per minute
            "persist": True,
            # Seconds between additions to the files. A graceful stop saves the
            # rest, so a slow pace only costs minutes of the chart in a crash.
            "save_interval": 60.0,
        },
        "ui": {
            "theme": "dark",        # dark | light | system
            "accent": "#0a84ff",
            "dials": "value",       # value | accent: what colours dials and bars
            "favorites": [],        # saved accent colours, newest first, max 10
            "chart_sensors": [],    # extra sensors to plot beyond those a fan uses
        },
        # Friendly names for sensors, keyed by sensor id. "Commander Pro Probe 2"
        # means nothing; "Drive cage intake" does.
        "sensor_names": {},
        "storage": {
            "enabled": True,
            "provider": "arcconf",
            # `command` can only be changed in the file: it names a program
            # that is run as root. See Controller.update_config.
            "command": "arcconf",
            "controller": 1,
            "interval": 30.0,
            "timeout": 20.0,
        },
        "fans": [_default_fan(i) for i in range(1, FAN_COUNT + 1)],
    }


# --------------------------------------------------------------------------
# coercion helpers
# --------------------------------------------------------------------------

def _num(value: Any, lo: float, hi: float, fallback: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if n != n:  # NaN
        return fallback
    return max(lo, min(hi, n))


def _int(value: Any, lo: int, hi: int, fallback: int) -> int:
    return int(round(_num(value, lo, hi, fallback)))


def _one_of(value: Any, allowed: tuple, fallback: str) -> str:
    return value if value in allowed else fallback


def _hex_colour(value: Any, fallback: str) -> str:
    """Accept only #rrggbb. The value ends up in a CSS custom property, so it is
    validated strictly here rather than trusted from the browser."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if re.fullmatch(r"#[0-9a-f]{6}", candidate):
            return candidate
    return fallback


def _normalize_curve(raw: Any) -> list[list[float]]:
    points: list[list[float]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                temp, duty = item.get("temp"), item.get("duty")
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                temp, duty = item[0], item[1]
            else:
                continue
            try:
                points.append([round(float(temp), 1), float(_int(duty, 0, 100, 0))])
            except (TypeError, ValueError, OverflowError):
                continue

    points = [p for p in points if -50.0 <= p[0] <= 150.0]
    if not points:
        points = [list(p) for p in DEFAULT_CURVE]

    # Sort by temperature and drop duplicate x values, keeping the last one so
    # that a point dragged onto its neighbour in the UI wins.
    points.sort(key=lambda p: p[0])
    deduped: list[list[float]] = []
    for point in points:
        if deduped and abs(deduped[-1][0] - point[0]) < 0.05:
            deduped[-1] = point
        else:
            deduped.append(point)
    return deduped[:24]


def _normalize_fan(raw: Any, index: int) -> dict:
    fan = _default_fan(index)
    if not isinstance(raw, dict):
        return fan

    name = raw.get("name", fan["name"])
    fan["name"] = str(name)[:40] if isinstance(name, (str, int, float)) else fan["name"]
    fan["enabled"] = bool(raw.get("enabled", fan["enabled"]))
    fan["mode"] = _one_of(raw.get("mode"), ("curve", "fixed", "off"), fan["mode"])
    fan["fixed_duty"] = _int(raw.get("fixed_duty"), 0, 100, fan["fixed_duty"])
    fan["mix"] = _one_of(raw.get("mix"), ("max", "avg", "min"), fan["mix"])
    fan["curve"] = _normalize_curve(raw.get("curve"))

    sensors = raw.get("sensors")
    if isinstance(sensors, str):
        sensors = [sensors]
    if isinstance(sensors, list):
        fan["sensors"] = [str(s) for s in sensors if isinstance(s, str) and s][:8]

    fan["min_duty"] = _int(raw.get("min_duty"), 0, 100, fan["min_duty"])
    fan["max_duty"] = _int(raw.get("max_duty"), 0, 100, fan["max_duty"])
    if fan["max_duty"] < fan["min_duty"]:
        fan["max_duty"] = fan["min_duty"]

    fan["hysteresis"] = round(_num(raw.get("hysteresis"), 0.0, 20.0, fan["hysteresis"]), 2)
    fan["ramp_up"] = round(_num(raw.get("ramp_up"), 0.5, 100.0, fan["ramp_up"]), 2)
    fan["ramp_down"] = round(_num(raw.get("ramp_down"), 0.5, 100.0, fan["ramp_down"]), 2)

    stop_below = raw.get("stop_below", fan["stop_below"])
    fan["stop_below"] = None if stop_below is None else round(_num(stop_below, -50.0, 150.0, 0.0), 1)

    fan["spin_up_duty"] = _int(raw.get("spin_up_duty"), 0, 100, fan["spin_up_duty"])
    fan["spin_up_ms"] = _int(raw.get("spin_up_ms"), 0, 5000, fan["spin_up_ms"])

    force_mode = raw.get("force_mode", fan["force_mode"])
    fan["force_mode"] = force_mode if force_mode in ("dc", "pwm") else None
    fan["two_wire"] = raw.get("two_wire", fan["two_wire"]) is True
    return fan


def _normalize_limit(raw: Any) -> dict:
    """{"warn", "full"}, each a temperature or None for the automatic value."""
    result: dict = {"warn": None, "full": None}
    if isinstance(raw, dict):
        for key in result:
            if isinstance(raw.get(key), (int, float)) and not isinstance(raw.get(key), bool):
                value = _num(raw[key], *LIMIT_RANGE, float("nan"))
                result[key] = round(value, 1) if value == value else None
    if None not in (result["warn"], result["full"]):
        result["warn"] = min(result["warn"], result["full"] - 1.0)
    return result


def normalize(raw: Any) -> dict:
    """Return a fully-populated, range-checked config from arbitrary input."""
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg

    ctl_raw = raw.get("control") if isinstance(raw.get("control"), dict) else {}
    ctl = cfg["control"]
    ctl["backend"] = _one_of(ctl_raw.get("backend"), ("auto", "hwmon", "liquidctl"), ctl["backend"])
    ctl["interval"] = round(_num(ctl_raw.get("interval"), 0.5, MAX_INTERVAL, ctl["interval"]), 2)
    # The failsafe duty is used precisely when something has gone wrong, so it
    # may not be low enough to leave hardware without cooling.
    ctl["failsafe_duty"] = _int(ctl_raw.get("failsafe_duty"),
                                MIN_FAILSAFE_DUTY, 100, ctl["failsafe_duty"])
    stall = _int(ctl_raw.get("stall_seconds"), 0, 3600, ctl["stall_seconds"])
    ctl["stall_seconds"] = stall if stall in STALL_SECONDS else 30
    ctl["reassert_seconds"] = round(_num(ctl_raw.get("reassert_seconds"), 0.0, 3600.0, ctl["reassert_seconds"]), 1)

    hist_raw = raw.get("history") if isinstance(raw.get("history"), dict) else {}
    hist = cfg["history"]
    hist["days"] = _int(hist_raw.get("days"), 1, 7, hist["days"])
    hist["persist"] = bool(hist_raw.get("persist", hist["persist"]))
    hist["save_interval"] = round(_num(hist_raw.get("save_interval"), 10.0, 3600.0,
                                       hist["save_interval"]), 1)

    limits_raw = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
    for kind in KINDS:
        cfg["limits"][kind] = _normalize_limit(limits_raw.get(kind))
    ignore = raw.get("limits_ignore")
    if isinstance(ignore, list):
        cfg["limits_ignore"] = [item[:MAX_SENSOR_ID] for item in ignore
                                if isinstance(item, str) and item][:32]
    alarms_raw = raw.get("alarms") if isinstance(raw.get("alarms"), dict) else {}
    cfg["alarms"]["email"] = bool(alarms_raw.get("email", cfg["alarms"]["email"]))

    ui_raw = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    cfg["ui"]["theme"] = _one_of(ui_raw.get("theme"), ("dark", "light", "system"),
                                 cfg["ui"]["theme"])
    cfg["ui"]["accent"] = _hex_colour(ui_raw.get("accent"), cfg["ui"]["accent"])
    cfg["ui"]["dials"] = _one_of(ui_raw.get("dials"), ("value", "accent"), cfg["ui"]["dials"])

    favorites: list[str] = []
    raw_favorites = ui_raw.get("favorites")
    if isinstance(raw_favorites, list):
        for item in raw_favorites:
            colour = _hex_colour(item, "")
            if colour and colour not in favorites:   # validated, de-duplicated
                favorites.append(colour)
    cfg["ui"]["favorites"] = favorites[:MAX_FAVORITES]

    chart_sensors: list[str] = []
    raw_chart = ui_raw.get("chart_sensors")
    if isinstance(raw_chart, list):
        for item in raw_chart:
            if isinstance(item, str) and item and item not in chart_sensors:
                chart_sensors.append(item[:MAX_SENSOR_ID])
    cfg["ui"]["chart_sensors"] = chart_sensors[:MAX_CHART_SENSORS]

    names: dict[str, str] = {}
    raw_names = raw.get("sensor_names")
    if isinstance(raw_names, dict):
        for key, value in raw_names.items():
            if not isinstance(key, str) or not key or not isinstance(value, str):
                continue
            label = value.strip()[:MAX_SENSOR_NAME]
            if label:
                names[key[:MAX_SENSOR_ID]] = label
            if len(names) >= MAX_SENSOR_NAMES:
                break
    cfg["sensor_names"] = names

    store_raw = raw.get("storage") if isinstance(raw.get("storage"), dict) else {}
    store = cfg["storage"]
    store["enabled"] = bool(store_raw.get("enabled", store["enabled"]))
    store["provider"] = _one_of(store_raw.get("provider"), ("arcconf",), store["provider"])
    command = store_raw.get("command")
    if isinstance(command, str) and command.strip():
        store["command"] = command.strip()
    store["controller"] = _int(store_raw.get("controller"), 1, 16, store["controller"])
    # Readings count as missing after three intervals, so a slow schedule would
    # let the fans follow old temperatures for too long.
    store["interval"] = round(_num(store_raw.get("interval"), 5.0, 300.0, store["interval"]), 1)
    store["timeout"] = round(_num(store_raw.get("timeout"), 2.0, 120.0, store["timeout"]), 1)
    fans_raw = raw.get("fans") if isinstance(raw.get("fans"), list) else []
    cfg["fans"] = [
        _normalize_fan(fans_raw[i] if i < len(fans_raw) else None, i + 1)
        for i in range(FAN_COUNT)
    ]
    return cfg


# --------------------------------------------------------------------------
# merging
# --------------------------------------------------------------------------

def _deep_merge(base: dict, patch: dict) -> dict:
    """Recursively overlay `patch` on `base`. Lists and scalars replace."""
    result = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def merge(current: dict, patch: Any) -> dict:
    """Overlay a partial config on the running one, then normalise.

    `PUT /api/config` would otherwise be destructive: `normalize()` fills every
    absent key with its *default*, so a request naming only one section would
    silently reset all six fan curves. Merging first means a partial request
    changes exactly what it mentions and nothing else, while the web UI -- which
    always sends the whole document -- still behaves like a plain replacement.

    Fans are merged per channel rather than as a flat list, so patching one fan
    cannot disturb the other five. Lists inside a fan (`sensors`, `curve`) are
    still replaced outright, so they can be emptied or reshaped.

    `sensor_names` replaces rather than merges. It is a map of user entries, not
    a section of independent settings: under a recursive merge there would be no
    way to *remove* a name, because an absent key is indistinguishable from one
    left alone, and clearing the lot with `{}` would be a no-op. Clients send the
    whole map.
    """
    if not isinstance(patch, dict):
        return normalize(current)

    replaced = {"fans", "sensor_names"}
    scalar_patch = {k: v for k, v in patch.items() if k not in replaced}
    merged = _deep_merge(current, scalar_patch)

    if isinstance(patch.get("sensor_names"), dict):
        merged["sensor_names"] = patch["sensor_names"]

    incoming = patch.get("fans")
    if isinstance(incoming, list):
        fans = [dict(f) for f in current.get("fans", [])]
        positions = {f.get("index"): i for i, f in enumerate(fans)}
        for offset, item in enumerate(incoming):
            if not isinstance(item, dict):
                continue
            position = positions.get(item.get("index"))
            if position is None:
                position = offset if offset < len(fans) else None
            if position is None:
                continue
            fans[position] = _deep_merge(fans[position], item)
        merged["fans"] = fans

    return normalize(merged)


# --------------------------------------------------------------------------
# revision and version 1
# --------------------------------------------------------------------------

def revision(cfg: dict) -> str:
    """Identifies this exact content.

    Derived from the content instead of counted, so it is right after a
    restart, after a return to the backup copy and after an edit by hand.
    """
    text = json.dumps(cfg, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def from_version_1(raw: dict) -> dict:
    """The settings of version 1 in the form of version 2.

    Curves, names, sensors, modes and the appearance are taken over unchanged.
    The single emergency temperature becomes a limit per kind of device. Its
    old default is replaced by the new defaults; a value that somebody had set
    lower on purpose is kept wherever it protects more than the new default.
    The old default accent colour becomes the new one; a chosen one stays.
    """
    cfg = normalize(raw)
    if cfg["ui"]["accent"] == "#4aa3ff":        # its default, so nobody had chosen it
        cfg["ui"]["accent"] = default_config()["ui"]["accent"]
    control = raw.get("control") if isinstance(raw.get("control"), dict) else {}
    chosen = _num(control.get("emergency_temp"), 30.0, 120.0, 85.0)
    if chosen < 85.0:
        defaults = {"drive": 66.0, "processor": 88.0, "nvme": 77.0,
                    "controller": 85.0, "other": 85.0}
        for kind, default in defaults.items():
            if chosen < default:
                cfg["limits"][kind] = _normalize_limit({"warn": chosen - 6, "full": chosen})
    return cfg
