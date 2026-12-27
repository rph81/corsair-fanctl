"""Tests of the shared `certificate.py`. Collected by `selftest.py`."""

from __future__ import annotations

import logging
import os
import socket
import ssl
import stat
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from testkit import check, wait_until

try:
    from fanctl import certificate as c
except ImportError:
    from rackdash import certificate as c


def _shown(port: int) -> str:
    """The fingerprint that a client sees."""
    context = ssl._create_unverified_context()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, \
            context.wrap_socket(raw) as client:
        return c.hashlib.sha256(client.getpeercert(True)).hexdigest()


def _server(context, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    server.handle_error = lambda *_: None
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def test_certificate():
    print("certificate: made, kept, renewed")
    with tempfile.TemporaryDirectory() as folder:
        own = c.Certificate(folder, lambda: ["Server", "server.example.org", "192.0.2.7", "[2001:db8::7]",
                                             "server", "x\n[what]\nbasicConstraints = CA:TRUE", ""])
        check("none yet", c.fingerprint(folder), "")
        own.refresh()
        first = c.fingerprint(folder)
        check("made", len(first), 64)
        check("only the owner can read the key", stat.S_IMODE(os.stat(own.path).st_mode), 0o600)
        check("nothing else is left", os.listdir(folder), [c.FILE])
        text = c._run("x509", "-noout", "-text", "-in", own.path)
        check("all names", [name for name in ("DNS:server,", "DNS:server.example.org", "192.0.2.7", "2001:")
                            if name not in text], [])
        check("a strange name changes nothing", ("CA:FALSE" in text, "CA:TRUE" in text), (True, False))
        days = (own._ends() - time.time()) / 86400
        check("Apple devices accept its duration", 700 < days <= 825)
        own.refresh()
        check("kept", c.fingerprint(folder), first)

        encrypted = c.Encrypted(own, _server)
        check("not reachable yet", encrypted.port, None)
        encrypted.start()
        try:
            check("reachable", wait_until(lambda: encrypted.port))
            check("shows this certificate", _shown(encrypted.port), first)
            own._ends = lambda: time.time() + 86400
            own.refresh()
            second = c.fingerprint(folder)
            check("renewed before it ends", second not in ("", first))
            check("used without a restart", _shown(encrypted.port), second)
            real, c._run = c._run, lambda *_: (_ for _ in ()).throw(OSError("no openssl"))
            try:
                own.refresh()
                check("a failed renewal keeps the old one", c.fingerprint(folder), second)
            finally:
                c._run = real
        finally:
            encrypted.stop()


def test_certificate_faults():
    print("certificate: faults")
    keep = c.RETRY_SECONDS
    c.RETRY_SECONDS = 0.1
    lines: list = []
    note = logging.Handler()
    note.emit = lambda record: lines.append(record.getMessage())
    c.LOG.addHandler(note)
    disabled = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    c.LOG.propagate = False
    try:
        with tempfile.TemporaryDirectory() as folder, socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            port = other.getsockname()[1]
            with open(os.path.join(folder, c.FILE), "w") as handle:
                handle.write("damaged")
            encrypted = c.Encrypted(c.Certificate(folder, lambda: []),
                                    lambda tls: _server(tls, port))
            encrypted.start()
            time.sleep(1.0)
            check("a used port: not reachable, one line in the log",
                  (encrypted.port, len([x for x in lines if "does not work" in x])), (None, 1))
            check("a damaged file was replaced", len(c.fingerprint(folder)), 64)
            other.close()
            check("reachable as soon as the port is free", wait_until(lambda: encrypted.port), True)
            encrypted.stop()
            target = os.path.join(folder, "elsewhere")
            os.rename(os.path.join(folder, c.FILE), target)
            os.symlink(target, os.path.join(folder, c.FILE))
            check("no link is followed", c.fingerprint(folder), "")
    finally:
        c.RETRY_SECONDS = keep
        c.LOG.removeHandler(note)
        c.LOG.propagate = True
        logging.disable(disabled)
    table = os.path.join(tempfile.gettempdir(), f"fib-{os.getpid()}")
    with open(table, "w") as handle:
        handle.write("  |-- 127.0.0.1\n   /32 host LOCAL\n  |-- 192.0.2.7\n   /32 host LOCAL\n"
                     "  |-- 192.0.2.255\n   /32 link BROADCAST\n  |-- 192.0.2.7\n   /32 host LOCAL\n")
    check("own addresses", c.local_addresses(table), ["192.0.2.7"])
    os.unlink(table)
    check("none known", c.local_addresses(table), [])
