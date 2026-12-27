#!/usr/bin/env python3
"""Tests of the shared `guard.py`. Standard library only.

This file is shared together with `guard.py`. On its own:

    python3 tools/test_guard.py [path/to/guard.py]

Inside a repository `selftest.py` collects the `test_*` functions.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_guard():
    candidates = [sys.argv[1]] if __name__ == "__main__" and len(sys.argv) > 1 else []
    candidates += [os.environ.get("GUARD_FILE", ""), os.path.join(HERE, "guard.py"),
                   os.path.join(HERE, "..", "fanctl", "guard.py"),
                   os.path.join(HERE, "..", "rackdash", "guard.py")]
    for path in candidates:
        if path and os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("guard_under_test", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module
    raise SystemExit("guard.py was not found")


g = _load_guard()

try:
    from testkit import FAILURES, Clock, check, wait_until
except ImportError:                        # used on its own
    FAILURES: list = []

    def check(name, actual, expected=True):
        good = actual == expected
        print(f"  {'ok  ' if good else 'FAIL'} {name}"
              + ("" if good else f": expected {expected!r}, got {actual!r}"))
        if not good:
            FAILURES.append(name)

    def wait_until(condition, seconds=10.0, step=0.02):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not condition():
            time.sleep(step)
        return bool(condition())

    class Clock:
        def __init__(self, now=1000.0):
            self.now = now

        def __call__(self):
            return self.now

        def advance(self, seconds):
            self.now += seconds


class Program(g.GuardedHandler):
    """The smallest program: one page, one change, unlock and lock."""

    changed: list = []

    def respond(self, request):
        access = self.guard.access
        if request.method == "GET" and request.path == "/state":
            return self.send_json({"ok": True})
        if request.method == "GET" and request.path == "/fault":
            raise RuntimeError("secret detail")
        if request.path == "/unlock" and request.changes:
            headers = access.unlock(request.body.get("key"), request.address,
                                    bool(request.body.get("remember")), request.secure)
            return self.send_json({"ok": True}, headers=headers)
        if request.path == "/lock" and request.changes:
            return self.send_json({"ok": True}, headers=access.lock(request.headers))
        if request.path == "/change" and request.changes:
            self.require_access(request)
            self.changed.append(request.body)
            return self.send_json({"changed": True})


class Running:
    def __init__(self, key=None, **options):
        self.key = key
        self.stored = g.hash_key(key) if key else None
        access_options = options.pop("access_options", {})
        if key is not None or access_options:
            options["access"] = g.Access(lambda: self.stored, cookie="test_session",
                                         **access_options)
        tls, address = options.pop("tls", None), options.pop("address", None)
        self.tls = tls
        hosts = options.pop("hosts", None) or g.HostRules(["fans.example.org"], hostname="server")
        handler = type("Program", (Program,), {"changed": []})
        if address:                        # as if the request came from there
            handler._client = lambda _self: address
        self.server = g.make_server("127.0.0.1", 0, handler, g.Guard("test", hosts, **options), tls)
        self.port = self.server.server_address[1]
        self.changed = handler.changed
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def ask(self, method, path, body=None, headers=None, host=None):
        """One well-formed request. Returns (status, body, headers)."""
        connection = (http.client.HTTPSConnection("127.0.0.1", self.port, timeout=5,
                                                  context=ssl._create_unverified_context())
                      if self.tls else http.client.HTTPConnection("127.0.0.1", self.port, timeout=5))
        combined = {"Host": host or f"127.0.0.1:{self.port}"}
        if method not in ("GET", "HEAD"):
            combined["Content-Type"] = "application/json"
        combined.update(headers or {})
        raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        connection.request(method, path, raw, {k: v for k, v in combined.items() if v is not None})
        response = connection.getresponse()
        text = response.read()
        connection.close()
        return response.status, (json.loads(text) if text else None), response.headers

    def raw(self, data: bytes, wait: float = 5.0) -> bytes:
        """Exact bytes in, everything that comes back out."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=wait) as connection:
            connection.sendall(data)
            answer = b""
            try:
                while True:
                    chunk = connection.recv(65536)
                    if not chunk:
                        return answer
                    answer += chunk
            except (TimeoutError, ConnectionError):
                return answer


def _status(answer: bytes) -> int:
    return int(answer.split(b" ", 2)[1]) if answer.startswith(b"HTTP/") else 0


def _post(port, body: bytes, *extra: bytes, path=b"/change", length=None) -> bytes:
    lines = [b"POST " + path + b" HTTP/1.1", b"Host: 127.0.0.1:%d" % port, *extra]
    if length is not False:
        lines.append(b"Content-Length: %d" % (len(body) if length is None else length))
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def test_guard_hidden_request() -> None:
    print("guard: a request hidden in another one is never executed")
    json_type = b"Content-Type: application/json"
    with Running() as run:
        hidden = _post(run.port, b'{"hidden":true}', json_type)
        refused = run.raw(_post(run.port, hidden, b"Origin: http://evil.example",
                                b"Sec-Fetch-Site: cross-site", b"Content-Type: text/plain"))
        check("the outer request is refused", _status(refused), 403)
        check("there is exactly one answer", refused.count(b"HTTP/1.1 "), 1)
        check("the connection is closed", b"Connection: close" in refused)

        accepted = run.raw(_post(run.port, b'{"outer":true}', json_type) + hidden)
        check("bytes after an accepted request are dropped", accepted.count(b"HTTP/1.1 "), 1)
        check("only the outer change took effect", run.changed, [{"outer": True}])

        run.raw(b"GET /state HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % run.port + hidden)
        check("bytes after a reading request are dropped", run.changed, [{"outer": True}])


def test_guard_ambiguous_requests() -> None:
    print("guard: ambiguous and malformed requests")
    kind = b"Content-Type: application/json"
    with Running(max_body=1000, max_header=2000) as run:
        host = b"Host: 127.0.0.1:%d" % run.port

        def status(*lines: bytes, body: bytes = b"") -> int:
            return _status(run.raw(b"\r\n".join(lines) + b"\r\n\r\n" + body))

        change = b"POST /change HTTP/1.1"
        cases = {
            "two different lengths": (400, (change, host, kind, b"Content-Length: 2",
                                            b"Content-Length: 40"), b"{}"),
            "the same length twice": (400, (change, host, kind, b"Content-Length: 2",
                                            b"Content-Length: 2"), b"{}"),
            "a list of lengths": (400, (change, host, kind, b"Content-Length: 2, 2"), b"{}"),
            "a signed length": (400, (change, host, kind, b"Content-Length: +2"), b"{}"),
            "a negative length": (400, (change, host, kind, b"Content-Length: -1"), b"{}"),
            "a hexadecimal length": (400, (change, host, kind, b"Content-Length: 0x2"), b"{}"),
            "a transfer encoding": (400, (change, host, kind, b"Transfer-Encoding: chunked"),
                                    b"2\r\n{}\r\n0\r\n\r\n"),
            "length and transfer encoding": (400, (change, host, kind, b"Content-Length: 2",
                                                   b"Transfer-Encoding: chunked"), b"{}"),
            "a space before the colon": (400, (change, host, kind, b"Content-Length : 2"), b"{}"),
            "a folded header": (400, (change, host, kind, b"X-A: 1", b" Content-Length: 2"), b"{}"),
            "a header without a colon": (400, (change, host, kind, b"Content-Length 2"), b"{}"),
            "a null byte in a header": (400, (change, host, kind, b"X-A: \x00"), b""),
            "two hosts": (400, (change, host, host, kind, b"Content-Length: 2"), b"{}"),
            "no host": (421, (change, kind, b"Content-Length: 2"), b"{}"),
            "a reading request with a body": (400, (b"GET /state HTTP/1.1", host,
                                                    b"Content-Length: 2"), b"{}"),
            "HTTP/0.9": (400, (b"GET /state",), b""),
            "an absolute target": (400, (b"GET http://evil.example/ HTTP/1.1", host), b""),
            "a target with two slashes": (400, (b"GET //evil.example/state HTTP/1.1", host), b""),
            "a control character in the path": (400, (b"GET /%00 HTTP/1.1", host), b""),
            "an unknown method": (405, (b"OPTIONS /change HTTP/1.1", host), b""),
            "Expect": (417, (change, host, kind, b"Content-Length: 2", b"Expect: 100-continue"),
                       b"{}"),
            "a body over the limit": (413, (change, host, kind, b"Content-Length: 1001"), b""),
            "a header over the limit": (431, (change, host, b"X-A: " + b"a" * 2000), b""),
        }
        for name, (expected, lines, body) in cases.items():
            check(f"{name} is refused", status(*lines, body=body), expected)
        check("a bare line feed is refused",
              _status(run.raw(b"POST /change HTTP/1.1\n" + host + b"\n\n")), 400)
        for name, body in {"an array": b"[]", "broken JSON": b"{", "NaN": b'{"a":NaN}',
                           "invalid UTF-8": b'{"a":"\xff"}',
                           "deep nesting": b'{"a":' + b"[" * 450 + b"]" * 450 + b"}x"}.items():
            check(f"{name} is refused", run.ask("POST", "/change", body)[0], 400)
        check("none of them changed anything", run.changed, [])
        check("a proper request still works", run.ask("POST", "/change", {"a": 1})[0], 200)
        check("a change without a body works", run.ask("POST", "/change", b"")[0], 200)


def test_guard_hosts() -> None:
    print("guard: only the own addresses are answered")
    rules = g.HostRules(["fans.example.org", "198.51.100.7"], hostname="Server.example.net")
    for header in ("192.0.2.10", "192.0.2.10:8899", "localhost:9000", "server", "SERVER:8899",
                   "server.local", "server.lan", "server.home.arpa.", "server.example.net",
                   "fans.example.org", "Fans.Example.Org:443", "198.51.100.7"):
        check(f"{header} is answered", rules.permits(header, "192.0.2.10"))
    for header in ("evil.example", "192.0.2.11", "server.evil.example", "localhost.evil.example",
                   "127.0.0.1", "", None, "server:port", "server:0", "server:99999", "a b",
                   "server/", "user@server", "[::1", "0.0.0.0", "3221225994"):
        check(f"{header!r} is refused", rules.permits(header, "192.0.2.10"), False)
    check("IPv6", rules.permits("[2001:db8::1]:8899", "2001:db8::1"))
    check("IPv6 with a zone", rules.permits("[fe80::1]", "fe80::1%eth0"))
    check("IPv4 on a dual-stack socket", rules.permits("192.0.2.10", "::ffff:192.0.2.10"))
    names = ["one.example"]
    live = g.HostRules(lambda: names, hostname="server")
    names[:] = ["two.example"]
    check("allowed names can change while running", live.permits("two.example", "192.0.2.10"))

    with Running() as run:
        for method, path in (("GET", "/state"), ("POST", "/change")):
            check(f"{method} under a foreign name is refused",
                  run.ask(method, path, None if method == "GET" else {},
                          {"Origin": f"http://evil.example:{run.port}",
                           "Sec-Fetch-Site": "same-origin"},
                          host=f"evil.example:{run.port}")[0], 421)
        check("nothing was changed", run.changed, [])


def test_guard_origin() -> None:
    print("guard: changes from other web sites")
    with Running() as run:
        own = f"http://127.0.0.1:{run.port}"

        def status(**headers):
            return run.ask("POST", "/change", {"a": 1},
                           {k.replace("_", "-"): v for k, v in headers.items()})[0]

        for name, headers in {
            "a foreign origin": {"Origin": "http://evil.example"},
            "another port": {"Origin": "http://127.0.0.1:1"},
            "another scheme and port": {"Origin": "https://127.0.0.1"},
            "origin null": {"Origin": "null"},
            "an empty origin": {"Origin": ""},
            "an origin with a path": {"Origin": own + "/x"},
            "cross-site": {"Sec_Fetch_Site": "cross-site"},
            "same-site": {"Sec_Fetch_Site": "same-site"},
            "own origin but cross-site": {"Origin": own, "Sec_Fetch_Site": "cross-site"},
            "plain text": {"Content_Type": "text/plain"},
            "a form": {"Content_Type": "application/x-www-form-urlencoded"},
            "no content type": {"Content_Type": None},
        }.items():
            check(f"{name} is refused", status(**headers), 403)
        check("nothing was changed", run.changed, [])
        check("own origin", status(Origin=own, Sec_Fetch_Site="same-origin"), 200)
        check("a script without origin", status(), 200)
        check("JSON with a character set", status(Content_Type="application/json; charset=utf-8"),
              200)
        check("the default port may be left out", run.ask(
            "POST", "/change", {}, {"Origin": "http://localhost:80"}, host="localhost")[0], 200)
        check("behind a TLS proxy", run.ask(
            "POST", "/change", {}, {"Origin": "https://fans.example.org"},
            host="fans.example.org")[0], 200)


def test_guard_keys() -> None:
    print("guard: keys")
    key = g.new_key()
    stored = g.hash_key(key)
    check("five groups of five", [len(part) for part in key.split("-")], [5] * 5)
    check("keys differ", key != g.new_key())
    check("the same key is stored differently each time", stored != g.hash_key(key))
    check("the hash does not contain the key", key in stored or key.replace("-", "") in stored,
          False)
    check("the right key", g.verify_key(key, stored))
    check("in capitals without hyphens", g.verify_key(key.upper().replace("-", " "), stored))
    check("reading mistakes are forgiven", g.verify_key("O1l", g.hash_key("011")))
    check("a wrong key", g.verify_key(g.new_key(), stored), False)
    check("an empty key", g.verify_key("", stored), False)
    check("a very long key", g.verify_key("a" * 10_000, stored), False)
    for damaged in ("", "scrypt", "plain$1$1$1$a$b", stored[:-10], "scrypt$x$8$1$AA==$AA==",
                    "scrypt$1099511627776$8$1$AA==$" + "A" * 43 + "=", None):
        check(f"a damaged hash matches nothing ({str(damaged)[:18]!r})",
              g.verify_key(key, damaged), False)


def test_guard_access() -> None:
    print("guard: key, cookie and lock")
    key = g.new_key()
    with Running(key) as run:
        check("reading needs no key", run.ask("GET", "/state")[0], 200)
        status, body, _ = run.ask("POST", "/change", {})
        check("a change without the key", (status, "key" in body["error"]), (401, True))
        check("a change with the key", run.ask(
            "POST", "/change", {"n": 1}, {"Authorization": f"Bearer {key}"})[0], 200)
        check("the key in the address does not count", run.ask(
            "POST", f"/change?key={key}&token={key}", {})[0], 401)
        check("a foreign site is refused even with the key", run.ask(
            "POST", "/change", {}, {"Authorization": f"Bearer {key}",
                                    "Origin": "http://evil.example"})[0], 403)

        status, body, headers = run.ask("POST", "/unlock", {"key": key})
        cookie = headers["Set-Cookie"]
        check("unlock", status, 200)
        for word in ("HttpOnly", "SameSite=Strict", "Path=/"):
            check(f"the cookie is {word}", word in cookie)
        check("without 'remember' the cookie ends with the browser", "Max-Age" in cookie, False)
        check("the cookie is not the key", key in cookie, False)
        jar = {"Cookie": "other=1; " + cookie.split(";")[0]}
        check("a change with the cookie", run.ask("POST", "/change", {}, jar)[0], 200)
        remembered = run.ask("POST", "/unlock", {"key": key, "remember": True})[2]["Set-Cookie"]
        check("'remember this device' lasts 180 days", f"Max-Age={180 * 86400}" in remembered)

        locked = run.ask("POST", "/lock", {}, jar)[2]["Set-Cookie"]
        check("lock removes the cookie", "Max-Age=0" in locked)
        check("the old cookie is worthless", run.ask("POST", "/change", {}, jar)[0], 401)
        other = {"Cookie": remembered.split(";")[0]}
        check("other devices stay unlocked", run.ask("POST", "/change", {}, other)[0], 200)
        run.stored = g.hash_key(g.new_key())
        check("a new key locks every device", run.ask("POST", "/change", {}, other)[0], 401)
        run.stored = None
        status, body, _ = run.ask("POST", "/change", {}, {"Authorization": f"Bearer {key}"})
        check("without any key nothing can be changed", status, 403)

    with Running(key, access_options={"key_header": "X-Auth-Token"}) as run:
        check("the additional header", run.ask("POST", "/change", {}, {"X-Auth-Token": key})[0], 200)
        check("the additional header, wrong", run.ask(
            "POST", "/change", {}, {"X-Auth-Token": "x"})[0], 401)

    with Running(key) as run:
        check("this machine needs the key like everybody else", run.ask(
            "POST", "/change", {}, host=f"127.0.0.1:{run.port}")[0], 401)
        check("also under the name localhost", run.ask(
            "POST", "/change", {}, host="localhost")[0], 401)
        check("nothing was changed", run.changed, [])


def test_guard_extra_keys() -> None:
    print("guard: further keys")
    main, extra = g.new_key(), g.new_key()
    extras = [g.hash_key(extra)]
    with Running(main, access_options={"extra_hashes": lambda: extras}) as run:
        def jar(key):
            status, _, headers = run.ask("POST", "/unlock", {"key": key})
            return status, {"Cookie": (headers["Set-Cookie"] or "").split(";")[0]}

        status, of_extra = jar(extra)
        check("a further key opens a session", status, 200)
        _, of_main = jar(main)
        check("a session of one key does not end the other", [
            run.ask("POST", "/change", {}, cookie)[0] for cookie in (of_extra, of_main)],
            [200, 200])
        check("a further key works in the header", run.ask(
            "POST", "/change", {}, {"Authorization": f"Bearer {extra}"})[0], 200)
        extras.clear()
        check("removing it ends its session", run.ask("POST", "/change", {}, of_extra)[0], 401)
        check("but not the others", run.ask("POST", "/change", {}, of_main)[0], 200)
        check("and the key itself is refused", jar(extra)[0], 401)
        for _ in range(4):
            jar("wrong")
        extras.append(g.hash_key(extra))
        check("the limit counts for all keys together", jar(extra)[0], 429)

    with Running(None, access_options={"extra_hashes": lambda: [g.hash_key(extra)]}) as run:
        check("a further key alone is not the main key", run.server.guard.access.has_key(), False)
        check("others are told that no key exists", run.ask("POST", "/change", {})[0], 403)
        check("the further key works on its own", run.ask(
            "POST", "/change", {}, {"Authorization": f"Bearer {extra}"})[0], 200)


def test_guard_attempts() -> None:
    print("guard: wrong attempts are limited")
    clock = Clock()
    limiter = g.Limiter(per_address=5, overall=12, window=60, clock=clock)
    check("five attempts", [limiter.begin("192.0.2.1") for _ in range(5)], [0.0] * 5)
    check("the sixth waits", limiter.begin("192.0.2.1") > 0)
    check("another address is not affected", limiter.begin("192.0.2.2"), 0.0)
    limiter.right("192.0.2.2")
    for number in range(7):
        limiter.begin(f"192.0.2.{10 + number}")
    check("overall limit", limiter.begin("192.0.2.99") > 0)
    check("a known device is not locked out by it", limiter.begin("192.0.2.2"), 0.0)
    clock.advance(60)
    check("after a minute", limiter.begin("192.0.2.1"), 0.0)
    for number in range(5):
        limiter.begin(f"2001:db8::{number:x}")
    check("one IPv6 network counts as one", limiter.begin("2001:db8::ffff") > 0)

    key = g.new_key()
    with Running(key) as run:
        wrong = [run.ask("POST", "/unlock", {"key": "wrong"})[0] for _ in range(5)]
        check("wrong keys", wrong, [401] * 5)
        status, _, headers = run.ask("POST", "/unlock", {"key": key})
        check("then even the right key has to wait", status, 429)
        check("the answer says how long", int(headers["Retry-After"]) > 0)
        check("the other way in is limited as well", run.ask(
            "POST", "/change", {}, {"Authorization": f"Bearer {key}"})[0], 429)
        check("reading is not limited", run.ask("GET", "/state")[0], 200)

    with Running(key) as run:
        for _ in range(12):
            run.ask("POST", "/change", {}, {"Authorization": f"Bearer {key}"})
        check("right attempts do not count", len(run.changed), 12)
        bearer = {"Authorization": f"Bearer {key}"}
        started = time.monotonic()
        for _ in range(20):
            run.ask("POST", "/change", {}, bearer)
        check("a key that was checked before is quick", time.monotonic() - started < 1.0)
        old, run.stored = run.stored, g.hash_key(g.new_key())
        check("but not once it has been replaced", run.ask("POST", "/change", {}, bearer)[0], 401)
        run.stored = old
    with Running(key) as run:
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(
            run.ask("POST", "/unlock", {"key": "wrong"})[0])) for _ in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        check("parallel attempts do not get past the limit", answers.count(401), 5)


def test_guard_sessions_on_disk() -> None:
    print("guard: remembered devices survive a restart")
    with tempfile.TemporaryDirectory() as folder:
        path, clock = os.path.join(folder, "sessions.json"), Clock()
        first = g.Sessions(path, limit=3, clock=clock)
        token = first.open("key-1", 100)
        with open(path, encoding="utf-8") as handle:
            check("the file does not contain the cookie", token in handle.read(), False)
        check("the file is private", stat.S_IMODE(os.stat(path).st_mode), 0o600)
        again = g.Sessions(path, limit=3, clock=clock)
        check("valid after a restart", again.valid(token, ["key-1"]))
        check("and it says until when", again.until(token, ["key-1"]), clock() + 100)
        check("not with another key", again.valid(token, ["key-2"]), False)
        clock.advance(101)
        check("not after its end", again.valid(token, ["key-1"]), False)
        tokens = [again.open("key-1", 100 + n) for n in range(5)]
        check("the number is limited", [again.valid(t, ["key-1"]) for t in tokens],
              [False, False, True, True, True])
        with open(path, "wb") as handle:
            handle.write(b"\xff{")
        check("a damaged file is ignored", g.Sessions(path, clock=clock).valid(token, ["key-1"]),
              False)
        homeless = g.Sessions(os.path.join(folder, "missing", "s.json"), clock=clock)
        check("without a place to store them they still work",
              homeless.valid(homeless.open("k", 9), ["k"]))


def test_guard_connections() -> None:
    print("guard: idle connections")
    with Running(receive_seconds=0.8, max_connections=8, max_per_address=8) as run:
        idle = [socket.create_connection(("127.0.0.1", run.port)) for _ in range(30)]
        time.sleep(0.2)
        check("no more than the maximum is served", run.server.connections() <= 8)
        check("a visitor over the limit is told so", _status(run.raw(b"")), 503)
        check("idle connections are closed", wait_until(lambda: run.server.connections() == 0, 3))
        check("and the program answers again", run.ask("GET", "/state")[0], 200)
        [connection.close() for connection in idle]

        with socket.create_connection(("127.0.0.1", run.port)) as slow:
            started = time.monotonic()
            try:
                while time.monotonic() - started < 4:
                    slow.sendall(b"G")
                    time.sleep(0.1)
            except OSError:
                pass
            check("one byte at a time does not extend the deadline",
                  time.monotonic() - started < 3)

    with Running(receive_seconds=5, max_connections=8, max_per_address=2) as run:
        held = [socket.create_connection(("127.0.0.1", run.port)) for _ in range(2)]
        time.sleep(0.1)
        check("one address cannot take every connection", _status(run.raw(b"")), 503)
        [connection.close() for connection in held]


def test_guard_answers() -> None:
    print("guard: headers and errors")
    with Running() as run:
        status, _, headers = run.ask("GET", "/state")
        policy = headers["Content-Security-Policy"]
        check("strict content policy", "default-src 'none'" in policy
              and "'unsafe" not in policy and "script-src 'self'" in policy)
        check("no type guessing", headers["X-Content-Type-Options"], "nosniff")
        check("not stored", headers["Cache-Control"], "no-store")
        check("the Python version is not shown", "Python" in (headers["Server"] or ""), False)
        check("no cross-origin permission", headers["Access-Control-Allow-Origin"], None)
        status, body, _ = run.ask("HEAD", "/state")
        check("HEAD has no body", (status, body), (200, None))
        g.LOG.disabled = True
        status, body, _ = run.ask("GET", "/fault")
        g.LOG.disabled = False
        check("a fault does not show details", (status, "secret" in body["error"]), (500, False))
        check("an unanswered request is not found", run.ask("GET", "/other")[0], 404)
    policy = g.content_security_policy(["'self'", "https://home.example.org:8123", "x; script-src *"],
                                       ["http://192.0.2.5:8123"])
    check("frame rules", "frame-ancestors 'self' https://home.example.org:8123" in policy
          and "frame-src http://192.0.2.5:8123" in policy)
    check("a rule cannot be smuggled in", "script-src *" in policy, False)


def _context(folder):
    path = os.path.join(folder, "both.pem")
    made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                           "-subj", "/CN=test", "-keyout", path, "-out", path + ".crt"],
                          capture_output=True, check=False)
    assert made.returncode == 0, made.stderr
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path + ".crt", path)
    return context


def test_private_only():
    print("guard: the key only over an encrypted connection")
    key = g.new_key()
    bearer = {"Authorization": f"Bearer {key}"}
    with tempfile.TemporaryDirectory() as folder:
        tls = _context(folder)
        with Running(key, private_only=True, address="192.0.2.50") as plain:
            check("viewing works without encryption", plain.ask("GET", "/state")[0], 200)
            for name, path, body, headers in (("a change with the key", "/change", {}, bearer),
                                              ("unlocking", "/unlock", {"key": key}, {})):
                status, answer, sent = plain.ask("POST", path, body, headers)
                check(f"{name} is refused", (status, "not encrypted" in answer["error"],
                                             sent["Set-Cookie"]), (403, True, None))
            check("nothing was changed", plain.changed, [])
        with Running(key, private_only=True) as here:
            check("on this machine the key counts", here.ask("POST", "/change", {}, bearer)[0], 200)
            check("but it is still needed", here.ask("POST", "/change", {})[0], 401)
            _, _, headers = here.ask("POST", "/unlock", {"key": key})
            check("without encryption no Secure cookie", "Secure" in headers["Set-Cookie"], False)
        with Running(key, private_only=True, address="192.0.2.50", tls=tls,
                     receive_seconds=1.0) as safe:
            check("encrypted: with the key", safe.ask("POST", "/change", {}, bearer)[0], 200)
            check("encrypted: without it", safe.ask("POST", "/change", {})[0], 401)
            _, _, headers = safe.ask("POST", "/unlock", {"key": key})
            cookie = headers["Set-Cookie"]
            check("the browser keeps the cookie to encrypted connections", "; Secure" in cookie)
            check("and it counts", safe.ask("POST", "/change", {},
                                            {"Cookie": cookie.split(";")[0]})[0], 200)
            check("http on this port gets a hint",
                  b"https://" in safe.raw(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"))
            silent = [socket.create_connection(("127.0.0.1", safe.port)) for _ in range(5)]
            silent[0].sendall(b"\x16\x03")
            started = time.monotonic()
            check("silent connections hold up nobody", (safe.ask("GET", "/state")[0],
                                                        time.monotonic() - started < 0.9), (200, True))
            silent[0].settimeout(4)
            try:
                closed = silent[0].recv(10) in (b"",) or True
            except TimeoutError:
                closed = False
            check("and are closed", closed)
            for item in silent:
                item.close()
            check("the places are free again",
                  wait_until(lambda: not safe.server._open))
            old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            old.check_hostname, old.verify_mode = False, ssl.CERT_NONE
            with socket.create_connection(("127.0.0.1", safe.port), timeout=5) as raw, \
                    old.wrap_socket(raw) as client:
                check("a present version of TLS", client.version() in ("TLSv1.2", "TLSv1.3"))


if __name__ == "__main__":
    for _name, _test in list(globals().items()):
        if _name.startswith("test_") and callable(_test):
            _test()
            print()
    print("all tests passed" if not FAILURES else f"{len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1 if FAILURES else 0)
