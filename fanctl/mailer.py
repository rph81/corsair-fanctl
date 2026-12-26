"""Sends the queued alarm messages with `sendmail` to the local root account.

A separate, short-lived service, because the core runs with NoNewPrivileges:
Postfix hands a message over with a set-group-id helper, which that setting
blocks. `corsair-fanctl-alert.path` starts it when a message is waiting.

    python3 -m fanctl.mailer [--outbox DIR] [--sendmail PATH] [--to root]

The exit status is 1 while a message could not be sent. The service is then
started again after a few minutes.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from email.message import EmailMessage
from email.utils import formatdate

from . import service, settings
from .alarms import Outbox

LOG = logging.getLogger("fanctl.mail")
DEFAULT_OUTBOX = "/var/lib/corsair-fanctl/outbox"


def _one_line(text) -> str:
    """Fan names end up in the subject, so nothing may start a new header."""
    return re.sub(r"[\x00-\x1f\x7f\s]+", " ", str(text)).strip()[:200]


def build(raw: dict, recipient: str) -> bytes:
    message = EmailMessage()
    host = _one_line(raw.get("host", "server")) or "server"
    message["From"] = f"Fan control <{recipient}>"
    message["To"] = recipient
    message["Subject"] = f"[{host}] Fan control: {_one_line(raw.get('subject', 'Message'))}"
    message["Date"] = formatdate(float(raw.get("time") or 0) or None, localtime=True)
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(str(raw.get("text", ""))[:5000] + "\n")
    return message.as_bytes()


def send(data: bytes, sendmail: str, recipient: str) -> str | None:
    """None when the message was accepted, otherwise the reason."""
    try:
        done = subprocess.run([sendmail, "-i", "-f", recipient, "--", recipient], input=data,
                              capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if done.returncode == 0:
        return None
    detail = done.stderr.decode("utf-8", "replace").strip().splitlines()
    return detail[0][:200] if detail else f"exit status {done.returncode}"


def run(outbox: Outbox, sendmail: str, recipient: str) -> int:
    failed = False
    os.makedirs(outbox.retry, mode=0o700, exist_ok=True)
    settings.refuse_shared(outbox.retry)
    for folder in (outbox.retry, outbox.folder):
        for name in outbox.names(folder):
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8", opener=settings.no_links) as handle:
                    data = build(json.load(handle), recipient)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                LOG.warning("an unreadable message was removed: %s", exc)
                os.unlink(path)
                continue
            problem = send(data, sendmail, recipient)
            if problem is None:
                os.unlink(path)
                continue
            failed = True
            LOG.warning("a message could not be sent and will be tried again: %s", problem)
            if folder == outbox.folder:
                outbox.limit(outbox.retry)
                os.replace(path, os.path.join(outbox.retry, name))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fanctl.mailer", description=__doc__.splitlines()[0])
    parser.add_argument("--outbox", default=DEFAULT_OUTBOX)
    parser.add_argument("--sendmail", default="/usr/sbin/sendmail")
    parser.add_argument("--to", default="root")
    args = parser.parse_args(argv)
    service.setup_logging("info")
    return run(Outbox(args.outbox), args.sendmail, args.to)


if __name__ == "__main__":
    sys.exit(main())
