"""Small helpers shared by every test module.

The tests print one line per check. `FAILURES` is per process: `selftest.py`
runs each test function in a process of its own, so tests cannot disturb each
other and can run at the same time.
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "tools", "fixtures")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FAILURES: list[str] = []


def check(name: str, actual=True, expected=True) -> None:
    if actual == expected:
        print(f"  ok   {name}")
    else:
        FAILURES.append(f"{name}: expected {expected!r}, got {actual!r}")
        print(f"  FAIL {name}: expected {expected!r}, got {actual!r}")


def close(name: str, actual: float, expected: float, tol: float = 1e-6) -> None:
    if actual is not None and abs(actual - expected) <= tol:
        print(f"  ok   {name}")
    else:
        FAILURES.append(f"{name}: expected ~{expected}, got {actual}")
        print(f"  FAIL {name}: expected ~{expected}, got {actual}")


def wait_until(condition, seconds: float = 10.0, step: float = 0.02) -> bool:
    """True as soon as `condition()` holds, False after `seconds`."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(step)
    return bool(condition())


class Clock:
    """A clock that only moves when it is told to."""

    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
