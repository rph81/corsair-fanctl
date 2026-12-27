"""Time series for the charts.

Two resolutions are kept:

* every sample of the last 24 hours (at most one per two seconds), and
* one point per minute for up to 7 days, with the *highest* temperature of
  that minute, so that a short peak stays visible, and the average fan speed.

On disk both are files to which lines are only ever added. A file is closed
after an hour (or a day) and deleted when it is too old, so nothing is written
twice and the space is limited. A damaged line costs that line.

In memory a sample is kept as the encoded line. That is a tenth of the size of
the Python objects, and only the samples that are asked for are decoded.

Saving is best-effort. A missing directory or a full disk is logged once and
otherwise ignored; fan control never depends on it.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import threading
import time
from bisect import bisect_left, bisect_right

from . import settings

LOG = logging.getLogger("fanctl.history")

# A sample stamped further in the future than this is a clock problem, not data.
FUTURE_SLACK = 60.0
RANGES = {"15m": 900, "1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400}
OLD_FILE = "history.json"                 # the single file of version 1
MAX_PENDING = 50000                       # lines waiting for a disk that is full


class _Level:
    """One resolution: the lines in memory and their files."""

    def __init__(self, name: str, seconds: float, per_file: float, step: float, max_bytes: int):
        self.name, self.seconds, self.per_file = name, float(seconds), per_file
        self.step, self.max_bytes = step, max_bytes
        self.times: list[float] = []
        self.lines: list[bytes] = []
        self.pending: list[bytes] = []
        self.file: str | None = None
        self.file_started = 0.0

    def add(self, sample: dict) -> None:
        stamp = sample["t"]
        while self.times and self.times[-1] >= stamp:   # the clock was set back
            self.times.pop()
            self.lines.pop()
        line = json.dumps(sample, separators=(",", ":")).encode("utf-8")
        self.times.append(stamp)
        self.lines.append(line)
        self.pending.append(line)
        if len(self.pending) > MAX_PENDING:
            del self.pending[:-MAX_PENDING]
        first = bisect_left(self.times, stamp - self.seconds)
        if first > 500:                    # in portions: removing from the front is slow
            del self.times[:first], self.lines[:first]

    def window(self, since: float, until: float | None) -> range:
        """Positions of the samples in [since, until]. Call with the lock held."""
        if self.times:
            since = max(since, self.times[-1] - self.seconds)
        end = len(self.times) if until is None else bisect_right(self.times, until)
        return range(bisect_left(self.times, since), end)


class History:
    def __init__(self, folder: str | None = None, days: int = 7, wall=time.time):
        self._lock = threading.Lock()
        self._wall = wall
        self._folder = folder
        self._fine = _Level("fine", 86400, 3600, 2.0, 64 * 1024 * 1024)
        self._coarse = _Level("minutes", days * 86400, 86400, 60.0, 32 * 1024 * 1024)
        self._minute: dict | None = None   # the minute that is being collected
        self._last_save = time.monotonic()
        self._warned = False
        self._answers: dict = {}

    @property
    def folder(self) -> str | None:
        return self._folder

    def keep_days(self, days: int) -> None:
        with self._lock:
            self._coarse.seconds = days * 86400.0
            self._answers.clear()

    # -- collecting -------------------------------------------------------

    def append(self, sample: dict) -> None:
        """{"t", "temps": {id: C}, "rpm": {fan: n}, "duty": {fan: %}}"""
        with self._lock:
            self._add(sample)

    def _add(self, sample: dict) -> None:
        times = self._fine.times
        if not times or not 0 <= sample["t"] - times[-1] < self._fine.step * 0.75:
            self._fine.add(sample)

        minute = int(sample["t"] // 60)
        if self._minute is not None and self._minute["minute"] != minute:
            self._coarse.add(self._finish(self._minute))
            self._minute = None
        if self._minute is None:
            self._minute = {"minute": minute, "temps": {}, "rpm": {}, "duty": {}}
        _collect(self._minute, sample)

    @staticmethod
    def _finish(minute: dict) -> dict:
        return {"t": minute["minute"] * 60.0, "temps": dict(minute["temps"]),
                "rpm": {k: round(total / count) for k, (total, count) in minute["rpm"].items()},
                "duty": {k: round(total / count, 1)
                         for k, (total, count) in minute["duty"].items()}}

    # -- answers ----------------------------------------------------------

    def series(self, since: float = 0.0, max_points: int = 600,
               until: float | None = None) -> list[dict]:
        """Samples in [since, until], decimated to at most `max_points`.

        The answer of version 1: the samples as they were taken, out of the
        last 24 hours. `until` is what makes zooming useful, because the points
        are then spent on that window.
        """
        with self._lock:
            window = self._fine.window(since, until)
            if len(window) > max_points:
                stride = len(window) / max_points
                positions = [window[int(i * stride)] for i in range(max_points)]
                positions[-1] = window[-1]
            else:
                positions = list(window)
            lines = [self._fine.lines[i] for i in positions]
        return [json.loads(line) for line in lines]

    def overview(self, name: str, points: int = 360) -> dict:
        """One of `RANGES` in at most `points` steps, temperatures and duties apart.

        Each step holds the highest temperature and the average duty and speed
        of its time. A step without data is left out; a sensor without data in
        a step has None there.
        """
        if name not in RANGES:
            raise ValueError("range must be one of " + ", ".join(RANGES))
        seconds, points = RANGES[name], max(10, min(1000, points))
        level = self._fine if seconds <= 3600 else self._coarse
        step = level.step
        while seconds / step > points - 1:     # one more because the edges are aligned
            step += level.step

        now = self._wall()
        key = (name, step)
        with self._lock:
            known = self._answers.get(key)
            if known and 0 <= now - known[0] < min(30.0, step / 2):
                return known[1]
            lines = [level.lines[i] for i in level.window(now - seconds, None)]
            current = self._finish(self._minute) if self._minute and level is self._coarse else None

        buckets: dict[int, dict] = {}
        for line in lines:
            sample = json.loads(line)
            _collect(buckets.setdefault(int(sample["t"] // step), _empty()), sample)
        if current is not None and current["t"] >= now - seconds:
            _collect(buckets.setdefault(int(current["t"] // step), _empty()), current)

        order = sorted(buckets)
        answer = {"range": name, "seconds": seconds, "step": step,
                  "from": now - seconds, "to": now, "t": [index * step for index in order]}
        for group in ("temps", "duty", "rpm"):
            names = sorted({key for index in order for key in buckets[index][group]})
            answer[group] = {}
            for item in names:
                values = [buckets[index][group].get(item) for index in order]
                if group != "temps":
                    digits = 1 if group == "duty" else None
                    values = [None if v is None else round(v[0] / v[1], digits) for v in values]
                answer[group][item] = values
        with self._lock:
            self._answers[key] = (now, answer)
        return answer

    # -- files ------------------------------------------------------------

    def load(self) -> int:
        """Read what earlier runs have saved. Returns the number of samples.

        This may take a second and runs beside the control loop, which adds new
        samples in the meantime; the old ones are placed in front of them.
        """
        if not self._folder:
            return 0
        found = 0
        old = [] if self._files(self._fine) or self._files(self._coarse) else self._read_old()
        if old:
            imported = History(None, wall=self._wall)
            for sample in old:
                imported._add(sample)
            if imported._minute:
                imported._coarse.add(imported._finish(imported._minute))
        for level in (self._fine, self._coarse):
            if old:
                source = imported._fine if level is self._fine else imported._coarse
                samples = dict(zip(source.times, source.lines))
            else:
                samples = self._read_files(level)
            with self._lock:
                limit = level.times[0] if level.times else float("inf")
                times = sorted(stamp for stamp in samples if stamp < limit)
                level.lines[:0] = [samples[stamp] for stamp in times]
                level.times[:0] = times
                if old:                    # take them over into the new files
                    level.pending[:0] = [samples[stamp] for stamp in times]
                self._answers.clear()
            found += len(times)
        if found:
            LOG.info("restored %d history samples", found)
        return found

    def _valid(self, sample, oldest: float, newest: float) -> bool:
        return (isinstance(sample, dict) and isinstance(sample.get("t"), (int, float))
                and oldest <= sample["t"] <= newest
                and all(isinstance(sample.get(group), dict)
                        and all(isinstance(value, (int, float)) for value in sample[group].values())
                        for group in ("temps", "rpm", "duty")))

    def _read_files(self, level: _Level) -> dict[float, bytes]:
        now, damaged = self._wall(), 0
        oldest, newest = now - level.seconds, now + FUTURE_SLACK
        result: dict[float, bytes] = {}
        for path in self._files(level):
            try:
                with open(path, "rb", opener=settings.no_links) as handle:
                    for line in handle:
                        try:
                            sample = json.loads(line)
                        except (ValueError, RecursionError):
                            damaged += 1
                            continue
                        if self._valid(sample, oldest, newest):
                            result[float(sample["t"])] = line.strip()
            except OSError as exc:
                LOG.warning("cannot read history file %s: %s", path, exc)
        if damaged:
            LOG.warning("%d damaged history line(s) were skipped", damaged)
        return result

    def _read_old(self) -> list[dict]:
        """The history of version 1. The file is only read, never changed."""
        path = os.path.join(self._folder, OLD_FILE)
        if not os.path.exists(path):
            path = os.path.join(os.path.dirname(os.path.abspath(self._folder)), OLD_FILE)
        try:
            with open(path, "r", encoding="utf-8", opener=settings.no_links) as handle:
                samples = json.load(handle)["samples"]
            now = self._wall()
            kept = [s for s in samples if self._valid(s, now - 7 * 86400, now + FUTURE_SLACK)]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            LOG.warning("the history of version 1 was not taken over: %s", exc)
            return []
        return sorted(kept, key=lambda s: s["t"])

    def _files(self, level: _Level) -> list[str]:
        return sorted(glob.glob(os.path.join(glob.escape(self._folder), f"{level.name}-*.jsonl")))

    def maybe_save(self, every: float) -> None:
        if self._folder and time.monotonic() - self._last_save >= every:
            self.save()

    def save(self) -> bool:
        """Add what is new to the files. False if it could not be written."""
        self._last_save = time.monotonic()
        if not self._folder:
            return False
        good = all([self._save_level(level) for level in (self._fine, self._coarse)])
        if good:
            self._warned = False
        return good

    def _name(self, level: _Level, stamp: int) -> str:
        return os.path.join(self._folder, f"{level.name}-{stamp:014d}.jsonl")

    def _save_level(self, level: _Level) -> bool:
        with self._lock:
            lines, level.pending = level.pending, []
        if not lines:
            return True
        now = self._wall()
        try:
            os.makedirs(self._folder, mode=0o700, exist_ok=True)
            settings.refuse_shared(self._folder)
            if level.file is None or not 0 <= now - level.file_started < level.per_file:
                level.file_started = now
                stamp = int(now * 1000)
                while os.path.lexists(self._name(level, stamp)):
                    stamp += 1             # two attempts within one millisecond
                level.file = self._name(level, stamp)
            with open(level.file, "ab", opener=settings.no_links) as handle:
                handle.write(b"\n".join(lines) + b"\n")
            self._tidy(level, now)
            return True
        except OSError as exc:
            # A line may be incomplete now, so the next attempt uses a new file.
            level.file = None
            with self._lock:
                level.pending[:0] = lines
                del level.pending[:-MAX_PENDING]
            if not self._warned:
                LOG.warning("the history cannot be saved in %s: %s (the charts will not "
                            "survive a restart)", self._folder, exc)
                self._warned = True
            return False

    def _tidy(self, level: _Level, now: float) -> None:
        """Delete files that are too old, and the oldest ones over the size limit."""
        total = 0
        for path in reversed(self._files(level)):
            total += os.lstat(path).st_size
            # The name holds the time of the first line, in milliseconds.
            digits = "".join(filter(str.isdigit, os.path.basename(path))) or "0"
            old = now - int(digits) / 1000 > level.seconds + level.per_file
            if path != level.file and (old or total > level.max_bytes):
                os.unlink(path)


def _empty() -> dict:
    return {"temps": {}, "rpm": {}, "duty": {}}


def _collect(target: dict, sample: dict) -> None:
    """Add a sample to a longer step: highest temperature, sum and count of the rest."""
    for name, value in sample["temps"].items():
        if value > target["temps"].get(name, float("-inf")):
            target["temps"][name] = value
    for group in ("rpm", "duty"):
        for name, value in sample[group].items():
            total, count = target[group].get(str(name), (0.0, 0))
            target[group][str(name)] = (total + value, count + 1)
