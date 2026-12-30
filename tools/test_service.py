"""The two processes together: socket, HTTP interface, key, watchdog."""

from __future__ import annotations

import http.client
import json
import logging
import os
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from testkit import ROOT, check, wait_until  # noqa: E402
from machine import Machine, drive_report, fake_arcconf  # noqa: E402

from fanctl import backends, config, controller as control, guard, ipc, sensors, settings  # noqa: E402
from fanctl.web import build_server  # noqa: E402

logging.disable(logging.CRITICAL)
KEY = "TEST-TEST-TEST-TEST-TEST"


class Both:
    """The core and the web server, in this process, on a simulated computer."""

    def __init__(self, key: str | None = KEY, change=None):
        self.folder = tempfile.mkdtemp(prefix="ft-")
        self.machine = Machine(self.folder)
        backends.HWMON_ROOT = sensors.HWMON_ROOT = self.machine.root
        self.path = os.path.join(self.folder, "core.json")
        cfg = config.default_config()
        cfg["storage"].update(command=fake_arcconf(self.folder))
        cfg["control"]["interval"] = 0.5
        for fan in cfg["fans"]:
            fan["sensors"] = ["cpro:temp1"]
        if change:
            change(cfg)
        with open(os.path.join(self.folder, "drives.txt"), "w", encoding="utf-8") as handle:
            handle.write(drive_report({1: 40, 2: 41}))
        settings.SettingsFile(self.path).save(cfg)
        self.web_path = os.path.join(self.folder, "web.json")
        settings.SettingsFile(self.web_path).save(dict(
            settings.default_web(), key_hash=guard.hash_key(key) if key else None))
        self.socket = os.path.join(self.folder, "s")
        self.start_core()
        self.web = build_server(ipc.CoreClient(self.socket), settings.WebSettings(self.web_path),
                                "127.0.0.1", 0, self.folder)
        self.port = self.web.server_port
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    def start_core(self) -> None:
        self.core = control.Controller(self.path, self.folder, self.folder, quiet=0)
        self.core.start()
        wait_until(lambda: self.core.loop_age() is not None
                   and self.core.snapshot()["storage"]["drives"])
        self.listener = ipc.CoreServer(self.socket, ipc.Operations(self.core),
                                       allowed={os.getuid()}, deadline=1.0)
        self.listener.open()

    def stop_core(self) -> None:
        self.listener.close()
        self.core.stop()

    tls = None                             # set to use https

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.web.shutdown()
        self.web.server_close()
        self.stop_core()

    def ask(self, method: str, path: str, body=None, headers=None, key: str | None = None):
        """(status, decoded answer, headers)"""
        connection = (http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=self.tls)
                      if self.tls else http.client.HTTPConnection("127.0.0.1", self.port, timeout=10))
        headers = dict(headers or {})
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
        if method != "GET":
            headers.setdefault("Content-Type", "application/json")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        connection.request(method, path, body, headers)
        answer = connection.getresponse()
        data = answer.read()
        connection.close()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return answer.status, data, answer.headers

    def raw(self, text: str) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as link:
            link.sendall(text.encode())
            data = b""
            while chunk := link.recv(65536):
                data += chunk
        return data

    def modes(self) -> list:
        return [fan["mode"] for fan in self.core.config["fans"]]


def test_http_refuses_cross_site() -> None:
    """The test of version 1, now through both processes and with the key."""
    print("http cross-site protection")
    with Both() as both:
        base = f"127.0.0.1:{both.port}"

        def request(method, path, body=None, headers=None):
            return both.ask(method, path, body, dict(headers or {}), key=KEY)[0]
        check("GET state allowed", request("GET", "/api/state"), 200)
        check("text/plain POST refused (no CORS preflight for it)",
              request("POST", "/api/fan/1", b'{"mode":"off"}', {"Content-Type": "text/plain"}), 403)
        check("form-encoded POST refused",
              request("POST", "/api/fan/1", b'{"mode":"off"}',
                      {"Content-Type": "application/x-www-form-urlencoded"}), 403)
        check("foreign Origin refused even with JSON",
              request("POST", "/api/fan/1", b'{"mode":"off"}', {"Origin": "http://evil.example"}),
              403)
        check("cross-site Sec-Fetch-Site refused",
              request("POST", "/api/fan/1", b'{"mode":"off"}', {"Sec-Fetch-Site": "cross-site"}),
              403)
        check("nothing was applied", both.modes()[0], "curve")
        check("same-origin JSON POST allowed",
              request("POST", "/api/fan/1", b'{"mode":"off"}', {"Origin": f"http://{base}"}), 200)
        check("JSON POST without Origin allowed (curl)",
              request("POST", "/api/fan/1", b'{"mode":"fixed"}'), 200)
        # V2: a request without a body needs the JSON content type as well,
        # because it is what makes a browser ask first.
        check("bodiless same-origin POST allowed",
              request("POST", "/api/identify/1", None, {"Sec-Fetch-Site": "same-origin"}), 200)
        check("bodiless POST of another type refused",
              request("POST", "/api/identify/1", b"", {"Content-Type": "text/plain"}), 403)
        check("allowed requests reached the controller", both.modes()[0], "fixed")


def test_hidden_request_changes_nothing() -> None:
    print("a second request inside a refused one, foreign names (F7)")
    with Both(key=None) as both:
        # As in version 1 without a password; the key would stop it anyway.
        settings.SettingsFile(both.web_path).save(dict(settings.default_web(),
                                                       key_hash=guard.hash_key(KEY)))
        inner_body = '{"mode": "off"}'
        inner = (f"POST /api/fan/1 HTTP/1.1\r\nHost: 127.0.0.1:{both.port}\r\n"
                 f"Authorization: Bearer {KEY}\r\nContent-Type: application/json\r\n"
                 f"Content-Length: {len(inner_body)}\r\n\r\n{inner_body}")
        answer = both.raw(f"POST /api/fan/1 HTTP/1.1\r\nHost: 127.0.0.1:{both.port}\r\n"
                          "Origin: http://evil.example\r\nContent-Type: text/plain\r\n"
                          f"Content-Length: {len(inner)}\r\n\r\n{inner}")
        check("one answer, a refusal", (answer.count(b"HTTP/1.1 "), answer[:12]),
              (1, b"HTTP/1.1 403"))
        status, _, _ = both.ask("POST", "/api/fan/2", {"mode": "off"}, {
            "Host": f"evil.example:{both.port}", "Origin": f"http://evil.example:{both.port}",
            "Sec-Fetch-Site": "same-origin"}, key=KEY)
        check("a foreign name is not answered", status, 421)
        time.sleep(0.2)
        check("no fan was changed", both.modes(), ["curve"] * 6)
        settings.SettingsFile(both.web_path).save(dict(
            settings.default_web(), key_hash=None, allowed_names=["fans.example.org"]))
        check("an allowed name is, without a restart",
              both.ask("GET", "/healthz", headers={"Host": "fans.example.org"})[0], 200)


def test_key() -> None:
    print("the key (F8)")
    with Both() as both:
        page = {path: both.ask("GET", path)[0] for path in ("/", "/style.css", "/app.js")}
        check("the page loads completely without the key", set(page.values()), {200})
        status, state, _ = both.ask("GET", "/api/state")
        check("reading is open", (status, state["auth"]),
              (200, {"key_set": True, "unlocked": False, "until": None,
                    "private": True, "secure_port": None}))
        text = json.dumps(state)
        check("neither key nor hash nor serial numbers in the answer",
              [word for word in (KEY, "scrypt", "key_hash", "EXAMPLE0001") if word in text], [])
        for method, path, body in (("POST", "/api/fan/1", {"mode": "off"}),
                                   ("PUT", "/api/config", {}),
                                   ("POST", "/api/fan/1/override", {"duty": 0, "seconds": 60}),
                                   ("POST", "/api/identify/1", {"duty": 0}),
                                   ("POST", "/api/alarms/test", {})):
            check(f"{method} {path} needs it", both.ask(method, path, body)[0], 401)
        check("nothing happened", (both.modes()[0], both.core.snapshot()["fans"][0]["override"]),
              ("curve", False))
        check("with the key", both.ask("POST", "/api/fan/1", {"mode": "fixed"}, key=KEY)[0], 200)
        check("the header of version 1 clients",
              both.ask("POST", "/api/fan/1", {"mode": "curve"}, {"X-Auth-Token": KEY})[0], 200)
        check("not in the address", both.ask("POST", f"/api/fan/1?token={KEY}", {})[0], 401)
        check("with the key: serial numbers",
              "EXAMPLE0001" in json.dumps(both.ask("GET", "/api/state", key=KEY)[1]))

        status, _, headers = both.ask("POST", "/api/unlock", {"key": KEY, "remember": True})
        cookie = headers["Set-Cookie"]
        check("unlock", (status, "HttpOnly" in cookie and "SameSite=Strict" in cookie), (200, True))
        session = {"Cookie": cookie.split(";")[0]}
        check("the session is enough",
              both.ask("POST", "/api/fan/2", {"mode": "fixed"}, session)[0], 200)
        shown = both.ask("GET", "/api/state", headers=session)[1]["auth"]
        check("and shown", shown["unlocked"])
        check("with its end", shown["until"] > time.time())
        both.ask("POST", "/api/lock", {}, session)
        check("lock ends it", both.ask("POST", "/api/fan/2", {"mode": "off"}, session)[0], 401)
        codes = [both.ask("POST", "/api/unlock", {"key": "wrong"})[0] for _ in range(7)]
        check("few attempts", (codes[0], codes[-1]), (401, 429))
        check("reading still works", both.ask("GET", "/api/state")[0], 200)

    with Both(key=None) as both:
        status, answer, _ = both.ask("POST", "/api/fan/1", {"mode": "off"})
        check("without a key set nothing can be changed",
              (status, "corsair-fanctl key --new" in answer["error"]), (403, True))


def test_encrypted_address() -> None:
    print("the encrypted address (13A)")
    with Both() as both, tempfile.TemporaryDirectory() as state:
        plain = build_server(ipc.CoreClient(both.socket), settings.WebSettings(both.web_path),
                             "127.0.0.1", 0, state, tls_port=0)
        plain.RequestHandlerClass._client = lambda _self: "192.0.2.50"      # another device
        threading.Thread(target=plain.serve_forever, daemon=True).start()
        plain.encrypted.start()
        try:
            check("it starts", wait_until(lambda: plain.encrypted.port))
            both.port = plain.server_port
            auth = both.ask("GET", "/api/state")[1]["auth"]
            check("the page is told where", (auth["private"], auth["secure_port"]),
                  (False, plain.encrypted.port))
            check("and Home Assistant still reads", both.ask("GET", "/api/state")[0], 200)
            check("so does a monitor", both.ask("GET", "/healthz")[1]["secure_port"],
                  plain.encrypted.port)
            status, answer, _ = both.ask("POST", "/api/fan/1", {"mode": "fixed"}, key=KEY)
            check("no change over the plain address", (status, "encrypted" in answer["error"]),
                  (403, True))
            check("not even the serial numbers",
                  "EXAMPLE0001" in json.dumps(both.ask("GET", "/api/state", key=KEY)[1]), False)
            both.port, both.tls = plain.encrypted.port, ssl._create_unverified_context()
            check("a change over the encrypted one",
                  both.ask("POST", "/api/fan/1", {"mode": "fixed"}, key=KEY)[0], 200)
            check("it is there", both.core.config["fans"][0]["mode"], "fixed")
            check("the page is there too", both.ask("GET", "/")[0], 200)
        finally:
            plain.encrypted.stop()
            plain.shutdown()
            plain.server_close()
            both.tls = None


def test_settings_over_http() -> None:
    print("settings over HTTP (F11, F12, F+5)")
    with Both() as both:
        _, first, _ = both.ask("GET", "/api/config")
        status, second, _ = both.ask("PUT", "/api/config", {
            "revision": first["revision"], "fans": [{"index": 1, "name": "Front"}]}, key=KEY)
        check("saved with a new revision", (status, second["revision"] != first["revision"]),
              (200, True))
        status, answer, _ = both.ask("PUT", "/api/config", dict(first), key=KEY)
        check("an old revision", (status, "another device" in answer["error"]), (409, True))
        check("nothing was undone", both.core.config["fans"][0]["name"], "Front")
        check("no revision at all", both.ask("PUT", "/api/config", {"ui": {"theme": "light"}},
                                             key=KEY)[0], 400)
        check("the state has the same revision",
              both.ask("GET", "/api/state")[1]["revision"], second["revision"])

        with open(both.web_path, encoding="utf-8") as handle:
            before = handle.read()
        both.ask("PUT", "/api/config", {
            "revision": second["revision"], "http": {"port": 1, "bind": "x", "auth_token": "a"},
            "storage": {"command": "/tmp/evil"}, "key_hash": None}, key=KEY)
        with open(both.web_path, encoding="utf-8") as handle:
            check("address, port and key cannot be changed", handle.read(), before)
        check("nor the program that is started",
              both.core.config["storage"]["command"].endswith("fake-arcconf"))
        check("the address is still shown", both.ask("GET", "/api/config")[1]["http"],
              {"bind": "0.0.0.0", "port": 8899, "tls_port": 8900})

        real = settings.tempfile.mkstemp

        def full(*_args, **_options):
            raise OSError(28, "No space left on device")
        settings.tempfile.mkstemp = full
        try:
            status, answer, _ = both.ask("POST", "/api/fan/1", {"mode": "off"}, key=KEY)
        finally:
            settings.tempfile.mkstemp = real
        check("a full disk is an error, not a success",
              (status, "Nothing was changed" in answer["error"], both.modes()[0]),
              (507, True, "curve"))


def test_http_interface() -> None:
    print("the HTTP interface")
    with Both() as both:
        state = both.ask("GET", "/api/state")[1]
        old = {"version", "connected", "error", "warning", "device", "time", "temps", "volts",
               "fans", "sensors", "storage", "nics", "config"}
        check("every field of version 1", old - set(state), set())
        check("in every fan", {"index", "duty", "target", "rpm", "control_temp", "override",
                               "reason"} - set(state["fans"][0]), set())
        check("in the storage", {"enabled", "error", "command", "updated", "age", "stale",
                                 "drives", "controller", "controller_error"}
              - set(state["storage"]), set())
        check("in the settings", {"control", "http", "ui", "sensor_names", "storage", "fans"}
              - set(state["config"]), set())
        check("the new ones", {"api", "alarms", "limits", "loop_age", "revision", "saved"}
              - set(state), set())
        check("and in every fan", {"two_wire", "connected", "stopped", "missing", "until"}
              - set(state["fans"][0]), set())
        check("the number of the format", state["api"], 2)

        status, answer, _ = both.ask("GET", "/api/history?since=0&points=50")
        check("history as in version 1", (status, list(answer), set(answer["samples"][0])),
              (200, ["samples"], {"t", "temps", "rpm", "duty"}))
        status, answer, _ = both.ask("GET", "/api/history?range=7d")
        check("history with a range", (status, answer["range"], len(answer["t"]) >= 1),
              (200, "7d", True))
        for path in ("/api/history?range=9y", "/api/history?since=nan", "/api/history?points=x"):
            check(f"{path} is refused", both.ask("GET", path)[0], 400)

        status, answer, _ = both.ask("POST", "/api/fan/1/override", {"duty": 65, "seconds": 60},
                                     key=KEY)
        check("a manual speed", (status, answer["until"] > time.time() + 50), (200, True))
        check("applied", wait_until(lambda: both.machine.duty(1) == 65))
        check("in the next answer", both.ask("GET", "/api/state")[1]["fans"][0]["reason"], "manual")
        check("ended", both.ask("POST", "/api/fan/1/override", {"clear": True}, key=KEY)[0], 200)
        for body in ({"duty": 50}, {"duty": 50, "seconds": 20000}, {"duty": "x", "seconds": 60},
                     {"duty": True, "seconds": 60}, {"duty": 50, "permanent": "yes"},
                     {"duty": 50, "seconds": 60, "permanent": True}):
            check(f"{body} is refused", both.ask("POST", "/api/fan/1/override", body, key=KEY)[0],
                  400)
        check("without a time limit", both.ask("POST", "/api/fan/1/override",
              {"duty": 55, "permanent": True}, key=KEY)[:2], (200, {"ok": True, "until": None}))
        check("another speed", both.ask("POST", "/api/fan/1/override",
              {"duty": 60, "keep": True}, key=KEY)[0], 200)
        check("applied as well", wait_until(lambda: both.machine.duty(1) == 60))
        check("and shown", both.ask("GET", "/api/state")[1]["fans"][0]["permanent"], True)
        both.machine.probe(1, 95)
        wait_until(lambda: both.machine.duty(1) == 100)
        status, answer, _ = both.ask("POST", "/api/fan/1/identify", {"duty": 0}, key=KEY)
        check("the fan test while it is hot (F3)", (status, both.machine.duty(1)), (422, 100))
        both.machine.probe(1, 40)

        check("the test message", both.ask("POST", "/api/alarms/test", {}, key=KEY)[0], 200)
        def subjects():
            box = both.core._outbox
            for name in box.names(box.folder):
                with open(os.path.join(box.folder, name), encoding="utf-8") as handle:
                    yield json.load(handle)["subject"]
        check("queued for the mail service", wait_until(lambda: "Test" in subjects()))
        for path in ("/api/reconnect", "/api/storage/refresh", "/api/fan/7", "/api/nothing"):
            check(f"{path} does not exist", both.ask("POST", path, {}, key=KEY)[0], 404)
        for path in ("/../fanctl/web.py", "/%2e%2e/fanctl/web.py", "/app.js/", "/.git", "/x.html"):
            check(f"{path} is not a file of the page",
                  both.ask("GET", path)[0] in ((200, 404) if path == "/app.js/" else (404,)))


def test_health_follows_the_loop() -> None:
    print("the health check follows the control loop (F5)")
    with Both() as both:
        check("fresh", both.ask("GET", "/healthz")[0], 200)
        both.core._clock = lambda: time.monotonic() + 11      # no turn for 11 seconds
        both.core._tick = lambda dt: time.sleep(60)           # and none will follow
        time.sleep(1.2)
        both.core._clock = lambda: time.monotonic() + 23
        time.sleep(0.6)
        status, answer, _ = both.ask("GET", "/healthz")
        check("a loop that hangs", (status, "has not completed" in answer["reason"]), (503, True))
        check("the state still answers", both.ask("GET", "/api/state")[1]["loop_age"] > 10)
        both.core._thread = None                              # do not wait for it
    with Both() as both:
        both.core._tick = lambda dt: 1 / 0
        wait_until(lambda: both.core._failures >= 3)
        check("the page names an error in the loop",
              "ZeroDivisionError" in both.ask("GET", "/api/state")[1]["error"])


def test_web_and_core_are_independent() -> None:
    print("one process without the other")
    with Both() as both:
        both.stop_core()
        time.sleep(0.6)
        for path in ("/api/state", "/healthz", "/api/config"):
            status, answer, _ = both.ask("GET", path)
            check(f"{path} says that the core is away",
                  (status, "does not answer" in str(answer)), (503, True))
        check("the page itself still loads", both.ask("GET", "/")[0], 200)
        both.start_core()
        check("all is well when it is back", both.ask("GET", "/healthz")[0], 200)


def test_idle_connections() -> None:
    print("idle visitors (F14)")
    with Both() as both:
        links = [socket.create_connection(("127.0.0.1", both.port)) for _ in range(50)]
        time.sleep(0.3)
        check("at most 16 from one address", both.web.connections() <= 16)
        both.web.guard.receive_seconds = 0.5
        for link in links:
            link.close()
        check("free again", wait_until(lambda: both.web.connections() == 0))
        link = socket.create_connection(("127.0.0.1", both.port))
        link.settimeout(5)
        check("an idle one is closed", link.recv(100), b"")
        check("answers continue", both.ask("GET", "/healthz")[0], 200)
    check("the time limit in use", guard.Guard("x").receive_seconds, 15.0)


def test_socket() -> None:
    print("the socket of the core")
    with Both() as both:
        check("mode", os.stat(both.socket).st_mode & 0o777, 0o660)
        check("the other side is known by the kernel", _peer_of_pair(), os.getuid())

        def say(data: bytes, wait: float = 3.0) -> bytes:
            link = socket.socket(socket.AF_UNIX)
            link.settimeout(wait)
            with link:
                link.connect(both.socket)
                try:
                    link.sendall(data)
                    return link.recv(65536)
                except OSError:
                    return b""
        for name, data in (("not JSON", b"hello\n"), ("a list", b"[]\n"), ("no operation", b"{}\n"),
                           ("unknown", b'{"op": "shell"}\n'), ("a private name", b'{"op": "_state"}\n'),
                           ("nested", b"[" * 50000 + b"\n"), ("not text", b"\xff\xfe\n")):
            check(f"{name}: refused", json.loads(say(data))["code"], "invalid")
        check("too long: closed", say(b"x" * 70000), b"")
        started = time.monotonic()
        check("incomplete: closed after the time limit", say(b'{"op":'), b"")
        check("which is short", time.monotonic() - started < 2.5)
        client = ipc.CoreClient(both.socket)
        for values in ({"fan": "1"}, {"fan": True}, {"fan": 9}, {"fan": 1, "duty": None}):
            try:
                client.ask("override", **{"duty": 50, "seconds": 60, **values})
                check(f"{values} is refused", False)
            except ipc.CoreRefused as exc:
                check(f"{values} is refused", exc.code, "invalid")
        try:
            client.ask("config.set", changes={"ui": {"theme": "light"}}, revision=None)
            check("other settings need a revision", False)
        except ipc.CoreRefused as exc:
            check("other settings need a revision", exc.code, "invalid")

        both.listener._peer = lambda _connection: 12345
        check("another user gets no answer", say(b'{"op": "state"}\n'), b"")
        both.listener._peer = lambda _connection: None
        check("an unknown user neither", say(b'{"op": "state"}\n'), b"")

    place = tempfile.mkdtemp(prefix="ft-")
    os.chmod(place, 0o777)
    real, settings.os.geteuid = os.geteuid, lambda: 0
    try:
        ipc.CoreServer(os.path.join(place, "s"), None).open()
        check("root makes no socket where others can write", False)
    except PermissionError:
        check("root makes no socket where others can write")
    finally:
        settings.os.geteuid = real

    # A link in the place of the socket: the group must not reach its target.
    place = tempfile.mkdtemp(prefix="ft-")
    victim = os.path.join(place, "victim")
    with open(victim, "w", encoding="utf-8") as handle:
        handle.write("x")
    os.chmod(victim, 0o600)
    before = os.stat(victim)
    os.symlink(victim, os.path.join(place, "s"))
    server = ipc.CoreServer(os.path.join(place, "s"), None, group=os.getgid())
    server.open()
    after = os.stat(victim)
    check("a link there is replaced, its target untouched",
          (os.path.islink(place + "/s"), after.st_mode, after.st_gid, after.st_size),
          (False, before.st_mode, before.st_gid, 1))
    server.close()


def _peer_of_pair() -> int | None:
    one, two = socket.socketpair(socket.AF_UNIX)
    with one, two:
        return ipc.peer_uid(one)


def test_core_as_a_service() -> None:
    print("the core as systemd sees it (F+4)")
    folder = tempfile.mkdtemp(prefix="ft-")
    machine = Machine(folder)
    cfg = config.default_config()
    cfg["storage"]["enabled"] = False
    cfg["control"]["interval"] = 0.5
    for fan in cfg["fans"]:
        fan.update(sensors=["cpro:temp1"], mode="fixed", fixed_duty=30, ramp_down=100)
    cfg["fans"][1]["fixed_duty"] = 95
    settings.SettingsFile(os.path.join(folder, "core.json")).save(cfg)
    systemd = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    systemd.bind(os.path.join(folder, "notify"))
    systemd.settimeout(10)
    words = [sys.executable, "-m", "fanctl.core", "--config", folder + "/core.json",
             "--state-dir", folder, "--runtime-dir", folder + "/run", "--socket", folder + "/s",
             "--web-user", "", "--hwmon-root", machine.root]
    environment = {**os.environ, "PYTHONPATH": ROOT, "NOTIFY_SOCKET": folder + "/notify",
                   "JOURNAL_STREAM": "1:1"}

    def start():
        return subprocess.Popen(words, env=environment, stderr=subprocess.PIPE)
    core = start()
    check("ready after the first complete turn", systemd.recv(200), b"READY=1\nWATCHDOG=1")
    check("then a sign of life in every turn", [systemd.recv(200) for _ in range(3)],
          [b"WATCHDOG=1"] * 3)
    check("the fans", wait_until(lambda: [machine.duty(i) for i in (1, 2)] == [30, 95]))
    core.send_signal(signal.SIGTERM)
    _, log = core.communicate(timeout=20)
    check("it ends well", core.returncode, 0)
    check("the fans at the end: max of last and failsafe",
          [machine.duty(i) for i in (1, 2, 3)], [80, 95, 80])
    check("lines carry their severity", all(line.startswith(b"<") for line in log.splitlines()))
    received = []
    systemd.settimeout(0.2)
    try:
        while True:
            received.append(systemd.recv(200))
    except TimeoutError:
        pass
    check("the end is announced", received[-1], b"STOPPING=1")

    core = start()
    check("again", wait_until(lambda: machine.duty(1) == 30))
    core.kill()
    core.communicate(timeout=10)
    check("killed: the fans stay as they were", machine.duty(1), 30)
    release = subprocess.run([*words, "--release"], env=environment, capture_output=True,
                             timeout=20, check=False)
    check("the next process leaves them safe",
          (release.returncode, [machine.duty(i) for i in (1, 2, 3)]), (0, [80, 95, 80]))

    os.rename(machine.device, folder + "/gone")
    checked = subprocess.run([*words, "--check"], env=environment, capture_output=True, text=True,
                             timeout=20, check=False)
    check("--check without the device", (checked.returncode, "not reachable" in checked.stdout),
          (2, True))
    os.rename(folder + "/gone", machine.device)
    checked = subprocess.run([*words, "--check"], env=environment, capture_output=True, text=True,
                             timeout=20, check=False)
    check("--check with it", (checked.returncode, "fans on 1, 2, 3" in checked.stdout), (0, True))
    listed = subprocess.run([*words, "--list-sensors"], env=environment, capture_output=True,
                            text=True, timeout=20, check=False)
    check("--list-sensors", "cpro:temp1" in listed.stdout and "hwmon:coretemp:temp1"
          in listed.stdout)


if __name__ == "__main__":
    import selftest
    sys.exit(selftest.main(["test_service"]))
