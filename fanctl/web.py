"""The web process: the page, the HTTP interface and the key.

    python3 -m fanctl.web

It runs as its own user without any special right. Everything about fans is
asked from the core through a socket; when the core is away, the page says so.
How requests are checked is the subject of `guard.py`.

Reading is open, changing needs the key. It is accepted only at the encrypted
address (https, a port of its own) and from this computer itself:

    GET  /api/state               everything the page shows
    GET  /api/history             ?range=15m|1h|6h|24h|7d or ?since=&until=&points=
    GET  /api/config              the settings with their revision
    GET  /healthz                 200 while the fans are being controlled
    PUT  /api/config              {"revision", ...what changes}
    POST /api/fan/N               some settings of one fan
    POST /api/fan/N/override      {"duty"} with "seconds", "permanent": true or
                                  "keep": true; or {"clear": true}
    POST /api/fan/N/identify      {"duty", "seconds"}; also /api/identify/N
    POST /api/alarms/test
    POST /api/unlock              {"key", "remember"}
    POST /api/lock
"""

from __future__ import annotations

import argparse
import logging
import os
import posixpath
import re
import signal
import socket
import sys
import threading
import time

from . import __version__, ipc, nics, service, settings
from .certificate import Certificate, Encrypted, local_addresses
from .guard import (Access, Guard, GuardedHandler, HostRules, Refused, Request, Sessions,
                    content_security_policy, make_server)

LOG = logging.getLogger("fanctl.web")

DEFAULT_CONFIG = os.path.join(settings.DEFAULT_DIR, settings.WEB_FILE)
WEB_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
STATE_SECONDS = 0.5         # several viewers share one answer of the core
FRESH_SECONDS = 10.0        # the control loop is alive if its last turn is not older
RETRY_SECONDS = 5.0
NO_KEY = ("No key has been set. Create one on the server with: corsair-fanctl key --new")
AWAY = "The fan control service does not answer. This page cannot show or change anything now."

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".ttf": "font/ttf",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}
STATUS = {"invalid": 400, "conflict": 409, "refused": 422, "not_saved": 507}


class Program:
    """What all requests share."""

    def __init__(self, core: ipc.CoreClient, web: settings.WebSettings,
                 web_root: str = WEB_ROOT, net_root: str = nics.SYS_NET):
        self.core, self.web = core, web
        self.web_root = os.path.abspath(web_root)
        self._nics = nics.Nics(net_root)
        self._lock = threading.Lock()
        self._state: dict | None = None
        self._state_at = 0.0
        self.encrypted: Encrypted | None = None

    @property
    def secure_port(self) -> int | None:
        return self.encrypted.port if self.encrypted else None

    def ask(self, operation: str, **values) -> dict:
        try:
            return self.core.ask(operation, **values)
        except ipc.CoreAway as exc:
            LOG.debug("the core does not answer: %s", exc)
            raise Refused(503, AWAY, {"Retry-After": "5"}) from None
        except ipc.CoreRefused as exc:
            raise Refused(STATUS.get(exc.code, 500), str(exc)) from None

    def state(self) -> dict:
        with self._lock:
            if self._state is None or time.monotonic() - self._state_at >= STATE_SECONDS:
                self._state = None
                self._state = self.ask("state")
                self._state_at = time.monotonic()
            return self._state

    def forget_state(self) -> None:
        """A change was made; the next answer has to show it."""
        with self._lock:
            self._state = None

    def http_settings(self) -> dict:
        """Shown by version 1 as a part of the settings. Without the key hash."""
        web = self.web.current()
        return {"bind": web["bind"], "port": web["port"], "tls_port": web["tls_port"]}

    def nics(self) -> list[dict]:
        return self._nics.status()


class Handler(GuardedHandler):
    program: Program                       # set by build_server()

    def respond(self, request: Request) -> None:
        path = posixpath.normpath(request.path)
        if request.changes:
            return self._change(request, path)
        if path == "/healthz":
            return self._health()
        if path == "/api/state":
            return self._state(request)
        if path == "/api/history":
            return self._history(request)
        if path == "/api/config":
            return self.send_json(self._settings(self.program.ask("config.get")))
        if path.startswith("/api/"):
            raise Refused(404, "Not found.")
        return self._file(path)

    # -- reading ----------------------------------------------------------

    def _has_access(self, request: Request) -> bool:
        """For reading, a wrong key is the same as none."""
        access = self.guard.access
        try:
            return access is not None and access.permits(request.headers, request.address)
        except Refused:
            return False

    def _state(self, request: Request) -> None:
        unlocked = self._has_access(request)
        state = dict(self.program.state())
        if not unlocked:
            storage = dict(state["storage"])
            storage["drives"] = [dict(drive, serial=None) for drive in storage["drives"]]
            state["storage"] = storage
        state["config"] = dict(state["config"], http=self.program.http_settings())
        state["nics"] = self.program.nics()
        state["auth"] = {"key_set": self.guard.access.has_key(), "unlocked": unlocked,
                         "until": self.guard.access.until(request.headers) if unlocked else None,
                         "private": request.private, "secure_port": self.program.secure_port}
        if self.program.web.problem and not state["warning"]:
            state["warning"] = self.program.web.problem
        self.send_json(state)

    def _history(self, request: Request) -> None:
        def number(name: str, fallback: float | None) -> float | None:
            text = request.argument(name).strip()
            try:
                value = float(text) if text else fallback
            except ValueError:
                value = float("nan")
            if value is not None and not abs(value) < 1e15:
                raise Refused(400, f"{name} must be a number.")
            return value

        if request.argument("range"):
            return self.send_json(self.program.ask(
                "history", range=request.argument("range"), points=number("points", 360)))
        return self.send_json(self.program.ask(
            "history", since=number("since", 0.0), until=number("until", None),
            points=number("points", 600)))

    def _settings(self, answer: dict) -> dict:
        return dict(answer["config"], http=self.program.http_settings(),
                    revision=answer["revision"])

    def _health(self) -> None:
        """For a monitor: is somebody looking after the fans?"""
        try:
            state = self.program.state()
        except Refused as refusal:
            return self.send_json({"ok": False, "reason": refusal.message}, 503)
        age, reason = state["loop_age"], None
        if age is None:
            reason = "The fan control has not completed a step yet."
        elif age > FRESH_SECONDS:
            reason = f"The fan control has not completed a step for {age:.0f} seconds."
        return self.send_json({"ok": reason is None, "reason": reason, "loop_age": age,
                               "connected": state["connected"], "version": state["version"],
                               "secure_port": self.program.secure_port},
                              503 if reason else 200)

    def _file(self, path: str) -> None:
        relative = "index.html" if path == "/" else path.lstrip("/")
        parts = relative.split("/")
        kind = CONTENT_TYPES.get(os.path.splitext(relative)[1])
        if kind is None or any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part)
                               for part in parts):
            raise Refused(404, "Not found.")
        try:
            with open(os.path.join(self.program.web_root, *parts), "rb",
                      opener=settings.no_links) as handle:
                body = handle.read()
        except OSError:
            raise Refused(404, "Not found.") from None
        self.send_bytes(body, kind)

    # -- changing ---------------------------------------------------------

    def _change(self, request: Request, path: str) -> None:
        body, access = request.body or {}, self.guard.access
        if request.method == "POST" and path == "/api/unlock":
            headers = access.unlock(body.get("key"), request.address,
                                    body.get("remember") is True, request.secure)
            return self.send_json({"ok": True}, headers=headers)
        if request.method == "POST" and path == "/api/lock":
            return self.send_json({"ok": True}, headers=access.lock(request.headers))

        self.require_access(request)
        try:
            answer = self._changed(request.method, path, body)
        finally:
            self.program.forget_state()
        return self.send_json(answer)

    def _changed(self, method: str, path: str, body: dict) -> dict:
        ask = self.program.ask
        if method == "PUT" and path == "/api/config":
            revision = body.pop("revision", None)
            return self._settings(ask("config.set", changes=body, revision=revision))
        if method == "POST" and path == "/api/alarms/test":
            ask("alarm.test")
            return {"ok": True}

        match = re.fullmatch(r"/api/fan/([1-6])(?:/(override|identify))?", path)
        old = re.fullmatch(r"/api/identify/([1-6])", path)       # the path of version 1
        if method != "POST" or not (match or old):
            raise Refused(404, "Not found.")
        fan, action = (int(match[1]), match[2]) if match else (int(old[1]), "identify")
        if action == "identify":
            return dict(ask("identify", fan=fan, duty=body.get("duty", 100),
                            seconds=body.get("seconds", 5)), ok=True)
        if action == "override":
            if body.get("clear") is True:
                ask("override.clear", fan=fan)
                return {"ok": True}
            return dict(ask("override", fan=fan, duty=body.get("duty"),
                            seconds=body.get("seconds"), permanent=body.get("permanent"),
                            keep=body.get("keep")), ok=True)
        revision = body.pop("revision", None)
        changes = {"fans": [dict(body, index=fan)]}
        return self._settings(ask("config.set", changes=changes, revision=revision))


def build_server(core: ipc.CoreClient, web: settings.WebSettings, bind: str, port: int,
                 state_dir: str | None = None, tls_port: int | None = None, **places):
    """The server for viewing. Its `encrypted` starts and stops the one for changes."""
    program = Program(core, web, **places)
    sessions = Sessions(os.path.join(state_dir, "sessions.json") if state_dir else None)
    access = Access(lambda: web.current()["key_hash"], cookie="fanctl_session",
                    sessions=sessions, key_header="X-Auth-Token", no_key_hint=NO_KEY)
    guard = Guard(product="corsair-fanctl",
                  hosts=HostRules(allowed=lambda: web.current()["allowed_names"]), access=access,
                  private_only=True,
                  content_policy=lambda: content_security_policy(
                      frame_ancestors=web.current()["frame_ancestors"]))
    handler = type("BoundHandler", (Handler,), {"program": program})
    server = make_server(bind, port, handler, guard)
    if state_dir:
        program.encrypted = Encrypted(
            Certificate(state_dir, lambda: [socket.gethostname(), *sorted(guard.hosts.own),
                                            *web.current()["allowed_names"], *local_addresses()]),
            lambda tls: make_server(bind, tls_port if tls_port is not None
                                    else web.current()["tls_port"], handler, guard, tls))
    server.encrypted = program.encrypted
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fanctl.web", description="Fan control, web page.")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--state-dir", default=settings.WEB_STATE)
    parser.add_argument("--socket", default=ipc.DEFAULT_SOCKET)
    parser.add_argument("--bind", help="instead of the address in the settings")
    parser.add_argument("--port", type=int, help="instead of the port in the settings")
    parser.add_argument("--tls-port", type=int, help="the same for the encrypted address")
    parser.add_argument("--log-level", default="info",
                        choices=("debug", "info", "warning", "error"))
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    service.setup_logging(args.log_level)

    done = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: done.set())

    web = settings.WebSettings(args.config)
    bind = args.bind or web.current()["bind"]
    port = web.current()["port"] if args.port is None else args.port
    server = None
    while server is None and not done.is_set():
        try:
            server = build_server(ipc.CoreClient(args.socket), web, bind, port, args.state_dir,
                                  args.tls_port)
        except OSError as exc:
            LOG.error("cannot listen on %s port %s: %s", bind, port, exc)
            done.wait(RETRY_SECONDS)
    if server is not None:
        threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
        LOG.info("version %s listens on %s port %s, %s", __version__, bind, server.server_port,
                 "changes need the key" if web.current()["key_hash"] else "no key is set yet")
        if server.encrypted:
            server.encrypted.start()
        done.wait()
        if server.encrypted:
            server.encrypted.stop()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
