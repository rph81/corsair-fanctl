"""Alarms: what is wrong now, and one message at its start and at its end.

The control loop says on every turn what is wrong (`update`). This module
works out what is new and what is over, writes both to the journal with the
right severity, and hands them to the outbox for the e-mail.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import socket
import tempfile
import threading
import time
from collections import deque

from . import settings

LOG = logging.getLogger("fanctl.alarm")

QUIET_SECONDS = 180.0      # no messages right after the start
WARN_SECONDS = 60.0        # a warning is told only when it lasts; a serious fault at once
OFTEN = 3                  # an alarm that starts this often ...
OFTEN_SECONDS = 3600.0     # ... within this time ...
SETTLE_SECONDS = 600.0     # ... ends only after this long without the fault
LEVELS = {"warn": logging.WARNING, "bad": logging.ERROR}


class Alarms:
    def __init__(self, send=None, clock=time.monotonic, wall=time.time,
                 quiet: float = QUIET_SECONDS):
        """`send(subject, text)` queues an e-mail and must not block."""
        self._send = send
        self._clock, self._wall = clock, wall
        self._quiet_until = clock() + quiet
        self._lock = threading.Lock()
        self._active: dict[str, dict] = {}
        self._starts: dict[str, deque] = {}

    def update(self, faults: dict[str, dict], complete: bool = True) -> None:
        """`faults`: id -> {"level": "warn"|"bad", "text", "fan"?}

        With `complete=False` nothing is known about other faults, so an alarm
        that is not mentioned does not end.
        """
        now = self._clock()
        with self._lock:
            for name, fault in faults.items():
                alarm = self._active.get(name)
                if alarm is None:
                    starts = self._starts.setdefault(name, deque(maxlen=OFTEN))
                    starts.append(now)
                    alarm = self._active[name] = {
                        "since": self._wall(), "from": now, "told": None, "mailed": False, "worst": "warn",
                        "often": len(starts) == OFTEN and now - starts[0] < OFTEN_SECONDS}
                alarm.update(level=fault["level"], text=fault["text"], fan=fault.get("fan"),
                             gone_at=None)
                if fault["level"] == "bad":
                    alarm["worst"] = "bad"

            for name in [name for name in self._active if complete and name not in faults]:
                alarm = self._active[name]
                if alarm["often"]:
                    alarm["gone_at"] = alarm["gone_at"] or now
                    if now - alarm["gone_at"] < SETTLE_SECONDS:
                        continue
                del self._active[name]
                if alarm["told"]:
                    self._tell(alarm, ended=True)

            if now >= self._quiet_until:
                for alarm in self._active.values():
                    if alarm["worst"] == "warn" and now - alarm["from"] < WARN_SECONDS:
                        continue           # a short peak
                    # A warning that becomes serious is news; nothing else is.
                    if alarm["told"] is None or (alarm["told"], alarm["worst"]) == ("warn", "bad"):
                        self._tell(alarm)
                        alarm["told"] = alarm["worst"]

    def _tell(self, alarm: dict, ended: bool = False) -> None:
        if ended:
            LOG.info("ended: %s", alarm["text"])
        else:
            LOG.log(LEVELS[alarm["level"]], "%s", alarm["text"])
        if self._send and (alarm["mailed"] or not ended):
            since = time.strftime("%d.%m.%Y %H:%M", time.localtime(alarm["since"]))
            state = f"Ended. It began on {since}." if ended else f"Since {since}."
            subject = ("Ended: " if ended else "") + alarm["text"].split(". ")[0].rstrip(".")
            alarm["mailed"] = self._send(subject, f"{alarm['text']}\n\n{state}") is not False

    def listing(self) -> list[dict]:
        with self._lock:
            result = []
            for name, alarm in self._active.items():
                entry = {"id": name, "level": alarm["level"], "text": alarm["text"],
                         "since": round(alarm["since"], 1)}
                if alarm["fan"] is not None:
                    entry["fan"] = alarm["fan"]
                if alarm["gone_at"]:
                    entry["text"] += (" It came back several times, so this message stays until "
                                      "all has been well for ten minutes.")
                result.append(entry)
        return sorted(result, key=lambda a: (a["level"] != "bad", a["since"], a["id"]))


class Outbox:
    """A folder with one file per message for the separate mail service.

    The service moves what it could not send to `retry`. Both are limited: when
    mail does not work for a long time, the oldest messages are dropped.
    """

    LIMIT = 50

    def __init__(self, folder: str):
        self.folder = folder
        self.retry = folder.rstrip("/") + "-retry"

    def put(self, subject: str, text: str) -> None:
        """OSError if it cannot be stored."""
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        settings.refuse_shared(self.folder)
        settings.refuse_shared(os.path.dirname(self.folder))
        self.limit(self.folder)
        # The start and the end of an alarm can follow within a millisecond, and
        # the names decide the order in which they are sent.
        name = f"{time.time_ns():020d}-{secrets.token_hex(4)}.json"
        body = {"subject": subject, "text": text, "time": time.time(),
                "host": socket.gethostname()}
        # Prepared next to the folder: the mail service starts as soon as the
        # folder is not empty, and must not find half a message.
        descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(self.folder) or ".",
                                                 prefix=".mail-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
            os.replace(temporary, os.path.join(self.folder, name))
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    @staticmethod
    def names(folder: str) -> list[str]:
        try:
            return sorted(name for name in os.listdir(folder) if name.endswith(".json"))
        except OSError:
            return []

    def limit(self, folder: str) -> None:
        for name in self.names(folder)[:-(self.LIMIT - 1)]:
            try:
                os.unlink(os.path.join(folder, name))
                LOG.warning("an unsent message was dropped because too many are waiting")
            except OSError:
                pass

    def waiting(self) -> int:
        return len(self.names(self.folder)) + len(self.names(self.retry))
