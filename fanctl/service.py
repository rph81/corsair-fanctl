"""The two things a service has to tell systemd: log severities and liveness.

Both are small enough to need no library, and both do nothing when the program
does not run under systemd, which is what the simulator and the tests rely on.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import threading


class JournalFormatter(logging.Formatter):
    """``<3>name: message``. The journal turns the prefix into a priority.

    Every line of a traceback needs the prefix, because the journal stores each
    line as an entry of its own.
    """

    LEVELS = ((logging.CRITICAL, 2), (logging.ERROR, 3), (logging.WARNING, 4),
              (logging.INFO, 6), (0, 7))

    def format(self, record: logging.LogRecord) -> str:
        priority = next(number for level, number in self.LEVELS if record.levelno >= level)
        text = f"{record.name}: {super().format(record)}"
        return "\n".join(f"<{priority}>{line}" for line in text.splitlines() or [""])


def setup_logging(level: str, journal: bool | None = None) -> None:
    if journal is None:
        journal = bool(os.environ.get("JOURNAL_STREAM"))
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JournalFormatter("%(message)s") if journal else logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        handlers=[handler], force=True)


class Notifier:
    """The sd_notify protocol: one datagram to the socket systemd names."""

    def __init__(self, address: str | None = None):
        self._address = address if address is not None else os.environ.get("NOTIFY_SOCKET", "")
        if self._address.startswith("@"):          # Linux abstract namespace
            self._address = "\0" + self._address[1:]
        self._ready = self._ending = False
        self._order = threading.Lock()

    def _send(self, text: str) -> bool:
        if not self._address:
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
                channel.settimeout(1.0)
                channel.connect(self._address)
                channel.sendall(text.encode("utf-8"))
            return True
        except OSError:
            return False

    def alive(self) -> None:
        """One more turn of the control loop is complete."""
        with self._order:
            if self._ending:
                return
            if self._ready:
                self._send("WATCHDOG=1")
            elif self._send("READY=1\nWATCHDOG=1"):
                self._ready = True

    def stopping(self) -> None:
        """The last message, although the control loop may still finish its turn."""
        with self._order:
            self._ending = True
            self._send("STOPPING=1")
