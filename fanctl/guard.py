"""The shared front door of corsair-fanctl and proxmox-rackdash.

The same file is used in both repositories. It uses only the standard library
and imports nothing from either program, so everything specific to a program
(names, paths, routes) is passed in.

What it is responsible for:

* **Parsing.** One request per connection, read strictly. Bytes that follow a
  request are discarded and never treated as a second request. Anything that
  two programs could read differently (two lengths, a transfer encoding, a
  malformed header line) is refused and the connection is closed.
* **Addressing.** A request is answered only when its ``Host`` names this
  machine: the address the connection arrived on, ``localhost``, the host name,
  or a name the operator has allowed. This is what defeats DNS rebinding.
* **Origin.** A request that changes something must be JSON and must not come
  from another web site.
* **Access.** Changes need a key. Only an scrypt hash of it is stored. A
  browser exchanges the key once for a session cookie. Wrong attempts are
  limited per address and overall.
* **Encryption.** With `private_only`, a key or a session counts only when it
  came over an encrypted connection or from this machine. On every other
  connection the program can be viewed, and nothing else.
* **Limits.** A deadline for receiving a request, a cap on its size, and a
  maximum number of connections in total and per address.

Usage::

    guard = Guard(product="my-program",
                  hosts=HostRules(allowed=["fans.example.org"]),
                  access=Access(lambda: stored_hash, cookie="my_session"))

    class Handler(GuardedHandler):
        def respond(self, request):
            if request.method == "GET" and request.path == "/api/state":
                return self.send_json({"ok": True})
            if request.changes:
                self.require_access(request)
            ...

    server = make_server("0.0.0.0", 8080, Handler, guard)

``require_access`` raises `Refused`; a handler never has to build an error
answer itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterable
from urllib.parse import parse_qs, unquote, urlsplit

GUARD_VERSION = "1.3"

LOG = logging.getLogger("guard")

READING = ("GET", "HEAD")
CHANGING = ("POST", "PUT", "PATCH", "DELETE")

LOCAL_SUFFIXES = (".local", ".lan", ".home.arpa")

REMEMBER_SECONDS = 180 * 86400
SESSION_SECONDS = 86400


class Refused(Exception):
    """A request that is answered with an error and nothing else."""

    def __init__(self, status: int, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status = int(status)
        self.message = message
        self.headers = headers or {}


# --------------------------------------------------------------------------
# keys
# --------------------------------------------------------------------------

# Crockford base 32: no i, l, o or u, so a key can be read from a terminal and
# typed on a telephone without mistakes.
_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
_KEY_GROUPS, _GROUP_LENGTH = 5, 5
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
_MAX_KEY = 256


def new_key() -> str:
    """A random key of 125 bits, written in five groups."""
    groups = ("".join(secrets.choice(_ALPHABET) for _ in range(_GROUP_LENGTH))
              for _ in range(_KEY_GROUPS))
    return "-".join(groups)


def _canonical(key: str) -> bytes:
    """Ignore case, spaces and hyphens, and the usual reading mistakes."""
    text = re.sub(r"[\s-]+", "", key).lower()
    return text.replace("o", "0").replace("i", "1").replace("l", "1").encode("utf-8")


def hash_key(key: str) -> str:
    """``scrypt$n$r$p$salt$hash`` -- the only form of the key that is stored."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(_canonical(key), salt=salt, dklen=32,
                            maxmem=64 * 1024 * 1024, **_SCRYPT)
    encode = lambda raw: base64.b64encode(raw).decode("ascii")  # noqa: E731
    return "$".join(("scrypt", str(_SCRYPT["n"]), str(_SCRYPT["r"]), str(_SCRYPT["p"]),
                     encode(salt), encode(digest)))


def verify_key(key: str, stored: str) -> bool:
    """Constant-time comparison. A damaged hash matches nothing."""
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt" or not key or len(key) > _MAX_KEY:
            return False
        n, r, p = int(n), int(r), int(p)
        if not (2 <= n <= 2 ** 17 and 1 <= r <= 16 and 1 <= p <= 4):
            return False
        expected = base64.b64decode(digest, validate=True)
        if len(expected) < 16:
            return False
        actual = hashlib.scrypt(_canonical(key), salt=base64.b64decode(salt, validate=True),
                                n=n, r=r, p=p, dklen=len(expected),
                                maxmem=256 * 1024 * 1024)
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return False
    return hmac.compare_digest(actual, expected)


# --------------------------------------------------------------------------
# addresses
# --------------------------------------------------------------------------

def _ip(text: str):
    """The address in `text`, or None. ``::ffff:192.0.2.1`` counts as IPv4."""
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped or address


def _network(address: str) -> str:
    """The unit that attempts are counted by: one IPv4 address, one IPv6 /64."""
    parsed = _ip(address)
    if parsed is None:
        return address
    if parsed.version == 6:
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


_NAME = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,62})(\.[a-z0-9_]([a-z0-9_-]{0,62}))*")


def split_host(value: str) -> tuple[str, int | None]:
    """``name:port`` or ``[address]:port`` in lower case. ValueError if malformed."""
    text = value.strip().lower()
    if text.startswith("["):
        host, bracket, rest = text[1:].partition("]")
        if not bracket or _ip(host) is None:
            raise ValueError("malformed host")
    else:
        host, colon, port = text.partition(":")
        rest = colon + port
        if _ip(host) is None and not _NAME.fullmatch(host.rstrip(".")):
            raise ValueError("malformed host")
        host = host.rstrip(".")
    if not rest:
        return host, None
    if not re.fullmatch(r":[0-9]{1,5}", rest) or not 0 < int(rest[1:]) < 65536:
        raise ValueError("malformed port")
    return host, int(rest[1:])


class HostRules:
    """Which values of the ``Host`` header mean this machine."""

    def __init__(self, allowed: Iterable[str] | Callable[[], Iterable[str]] = (),
                 hostname: str | None = None):
        self._allowed = allowed if callable(allowed) else (lambda fixed=tuple(allowed): fixed)
        name = (hostname if hostname is not None else socket.gethostname()).lower().rstrip(".")
        short = name.split(".", 1)[0]
        self.own = {"localhost"}
        if short:
            self.own |= {name, short, *(short + suffix for suffix in LOCAL_SUFFIXES)}

    def permits(self, header: str | None, local_address: str) -> bool:
        """`local_address` is the address the connection arrived on."""
        if not header:
            return False
        try:
            host, _port = split_host(header)
        except ValueError:
            return False
        allowed = {str(item).strip().lower().strip("[]").rstrip(".") for item in self._allowed()}
        address = _ip(host)
        if address is not None:
            local = _ip(local_address)
            return address == local or any(_ip(item) == address for item in allowed)
        return host in self.own or host in allowed


# --------------------------------------------------------------------------
# access
# --------------------------------------------------------------------------

class Limiter:
    """Counts wrong attempts in a sliding window, per network and overall.

    The overall cap must not become a way to lock the owner out, so a network
    from which the right key has come before is subject only to its own limit.
    """

    def __init__(self, per_address: int = 5, overall: int = 60, window: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        self.per_address, self.overall, self.window = per_address, overall, window
        self._clock = clock
        self._lock = threading.Lock()
        self._wrong: dict[str, deque] = {}
        self._all: deque = deque()
        self._known: dict[str, float] = {}

    def _trim(self, now: float) -> None:
        for entries in (self._all, *self._wrong.values()):
            while entries and now - entries[0] >= self.window:
                entries.popleft()
        self._wrong = {key: entries for key, entries in self._wrong.items() if entries}

    def begin(self, address: str) -> float:
        """Reserve one attempt. Returns 0, or the seconds to wait.

        The attempt counts as wrong until `right` is called, so that parallel
        attempts cannot slip past the limit while the first is being checked.
        """
        network, now = _network(address), self._clock()
        with self._lock:
            self._trim(now)
            mine = self._wrong.get(network, ())
            if len(mine) >= self.per_address:
                return max(1.0, self.window - (now - mine[0]))
            if len(self._all) >= self.overall and network not in self._known:
                return max(1.0, self.window - (now - self._all[0]))
            self._wrong.setdefault(network, deque()).append(now)
            self._all.append(now)
            return 0.0

    def right(self, address: str) -> None:
        network, now = _network(address), self._clock()
        with self._lock:
            entries = self._wrong.get(network)
            if entries:
                stamp = entries.pop()
                try:
                    self._all.remove(stamp)
                except ValueError:
                    pass
            self._known[network] = now
            while len(self._known) > 256:
                self._known.pop(min(self._known, key=self._known.get))


class Sessions:
    """Unlocked browsers. Only a digest of each cookie is kept.

    With a `path` the sessions survive a restart. The file is a convenience:
    if it cannot be read or written, the browsers have to unlock again.
    """

    def __init__(self, path: str | None = None, limit: int = 64,
                 clock: Callable[[], float] = time.time):
        self._path, self._limit, self._clock = path, limit, clock
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        self._warned = False
        if path:
            self._load()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()

    def _load(self) -> None:
        try:
            with open(self._path, encoding="utf-8") as handle:
                raw = json.load(handle)
            for digest, item in raw.items():
                if re.fullmatch(r"[0-9a-f]{64}", digest):
                    self._items[digest] = {"until": float(item["until"]), "key": str(item["key"])}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            LOG.warning("the list of unlocked devices could not be read: %s", exc)
            self._items = {}

    def _save(self) -> None:
        if not self._path:
            return
        temporary = None
        try:
            folder = os.path.dirname(os.path.abspath(self._path))
            descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=".sessions-")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(self._items, handle)
            os.replace(temporary, self._path)
            self._warned = False
        except OSError as exc:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            if not self._warned:
                LOG.warning("unlocked devices cannot be remembered: %s", exc)
                self._warned = True

    def open(self, key_id: str, seconds: float, listed: Iterable[str] = ()) -> str:
        """`listed` names all keys that are accepted now; other sessions end."""
        token, now = secrets.token_urlsafe(32), self._clock()
        keys = {key_id, *listed}
        with self._lock:
            self._items = {d: i for d, i in self._items.items()
                           if i["until"] > now and i["key"] in keys}
            while len(self._items) >= self._limit:
                self._items.pop(min(self._items, key=lambda d: self._items[d]["until"]))
            self._items[self._digest(token)] = {"until": now + seconds, "key": key_id}
            self._save()
        return token

    def until(self, token: str, listed: Iterable[str]) -> float | None:
        """When the session ends, or None if it is not (or no longer) valid.

        It is valid only while the key it was opened with is still accepted.
        """
        # The lookup is by digest, so its timing says nothing about a token.
        with self._lock:
            item = self._items.get(self._digest(token))
        if item and item["until"] > self._clock() and item["key"] in set(listed):
            return item["until"]
        return None

    def valid(self, token: str, listed: Iterable[str]) -> bool:
        return self.until(token, listed) is not None

    def close(self, token: str) -> None:
        with self._lock:
            if self._items.pop(self._digest(token), None):
                self._save()


class Access:
    """Decides whether a request may change something."""

    def __init__(self, stored_hash: Callable[[], str | None], cookie: str,
                 sessions: Sessions | None = None, limiter: Limiter | None = None,
                 key_header: str | None = None,
                 no_key_hint: str = "No key has been set up yet.",
                 extra_hashes: Callable[[], Iterable[str]] | None = None):
        """
        `stored_hash`     returns the current hash, or None when no key exists.
                          It is asked every time, so a new key works at once.
        `cookie`          cookies are shared between the ports of a host, so
                          each program needs its own name.
        `key_header`      a further header that may carry the key.
        `extra_hashes`    returns the hashes of further keys that are accepted
                          like the main one, for example the key of a built-in
                          screen. Removing one ends the sessions opened with it.

        There is no exception for requests from this machine: a reverse proxy
        on it looks exactly the same as a local browser.
        """
        self._stored_hash = stored_hash
        self.cookie = cookie
        self.sessions = sessions or Sessions()
        self.limiter = limiter or Limiter()
        self.key_header = key_header
        self.no_key_hint = no_key_hint
        self._extra_hashes = extra_hashes or (lambda: ())
        self._recent: dict[bytes, tuple[str, float]] = {}
        self._checking = threading.BoundedSemaphore(4)

    @staticmethod
    def _key_id(stored: str) -> str:
        return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:16]

    def has_key(self) -> bool:
        """Whether the main key exists. Further keys do not count."""
        return bool(self._stored_hash())

    def _hashes(self) -> list[str]:
        """Every accepted hash, the main one first."""
        return [item for item in (self._stored_hash(), *self._extra_hashes()) if item]

    def _cookie_value(self, headers) -> str | None:
        for header in headers.get_all("Cookie") or ():
            for part in header.split(";"):
                name, _, value = part.strip().partition("=")
                if name == self.cookie and value:
                    return value
        return None

    def _check(self, key: str, address: str) -> str:
        """The stored hash that `key` belongs to, otherwise `Refused`."""
        hashes = self._hashes()
        if not hashes:
            raise Refused(403, self.no_key_hint)
        wait = self.limiter.begin(address)
        if wait:
            seconds = str(int(wait) + 1)
            raise Refused(429, f"Too many wrong attempts. Try again in {seconds} seconds.",
                          {"Retry-After": seconds})
        with self._checking:               # each check needs 16 MB for a moment
            matching = self._matching(key, hashes)
        if not matching:
            LOG.warning("a wrong key was entered from %s", address)
            raise Refused(401, "The key is not correct.")
        self.limiter.right(address)
        return matching[0]

    def _matching(self, key: str, hashes: list[str]) -> list[str]:
        """The accepted hashes that belong to `key`.

        A program that sends its key with every request would cost an scrypt
        calculation each time, so a right key is recognised by its digest for
        ten minutes. Only right keys are remembered, and only after the
        limiter has allowed the attempt.
        """
        digest, now = hashlib.sha256(key.encode("utf-8", "replace")).digest(), time.monotonic()
        known = self._recent.get(digest)
        if known and known[1] > now and known[0] in hashes:
            return [known[0]]
        matching = [stored for stored in hashes if verify_key(key, stored)]
        if matching:
            if len(self._recent) >= 32:
                self._recent.clear()
            self._recent[digest] = (matching[0], now + 600.0)
        return matching

    def permits(self, headers, address: str) -> bool:
        """True, False when nothing was presented, `Refused` when it was wrong."""
        key = None
        authorization = headers.get("Authorization") or ""
        if authorization[:7].lower() == "bearer ":
            key = authorization[7:].strip()
        elif self.key_header:
            key = (headers.get(self.key_header) or "").strip()
        if key:
            self._check(key, address)
            return True
        token = self._cookie_value(headers)
        return bool(token) and self.sessions.valid(token, map(self._key_id, self._hashes()))

    def until(self, headers) -> float | None:
        """When this browser has to unlock again; None without a session."""
        token = self._cookie_value(headers)
        return self.sessions.until(token, map(self._key_id, self._hashes())) if token else None

    def unlock(self, key, address: str, remember: bool, secure: bool = False) -> dict:
        """Exchange the key for a cookie. Returns the headers to send.

        `secure`: the browser sends the cookie over encrypted connections only.
        Without it, the unencrypted port of the same host would receive it too.
        """
        if not isinstance(key, str) or not key.strip():
            raise Refused(400, "Enter the key.")
        stored = self._check(key, address)
        seconds = REMEMBER_SECONDS if remember else SESSION_SECONDS
        token = self.sessions.open(self._key_id(stored), seconds,
                                   map(self._key_id, self._hashes()))
        cookie = f"{self.cookie}={token}; Path=/; HttpOnly; SameSite=Strict"
        if secure:
            cookie += "; Secure"
        if remember:
            cookie += f"; Max-Age={REMEMBER_SECONDS}"
        return {"Set-Cookie": cookie}

    def lock(self, headers) -> dict:
        token = self._cookie_value(headers)
        if token:
            self.sessions.close(token)
        return {"Set-Cookie": f"{self.cookie}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"}


# --------------------------------------------------------------------------
# requests
# --------------------------------------------------------------------------

class Guard:
    """The settings one server runs with."""

    def __init__(self, product: str, hosts: HostRules | None = None,
                 access: Access | None = None, max_body: int = 64 * 1024,
                 max_header: int = 16 * 1024, receive_seconds: float = 15.0,
                 send_seconds: float = 30.0, max_connections: int = 32,
                 max_per_address: int = 16,
                 content_policy: str | Callable[[], str] | None = None,
                 private_only: bool = False):
        self.product = product
        self.hosts = hosts or HostRules()
        self.access = access
        self.max_body, self.max_header = max_body, max_header
        self.receive_seconds, self.send_seconds = receive_seconds, send_seconds
        self.max_connections, self.max_per_address = max_connections, max_per_address
        self._policy = content_policy or content_security_policy()
        self.private_only = private_only

    def security_headers(self) -> dict:
        policy = self._policy() if callable(self._policy) else self._policy
        return {
            "Cache-Control": "no-store",
            "Content-Security-Policy": policy,
            "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }


def content_security_policy(frame_ancestors: Iterable[str] = (), frame_src: Iterable[str] = (),
                            inline_styles: bool = False) -> str:
    """Everything from this server, nothing from elsewhere.

    An empty `frame_ancestors` sets no rule about who may show the page in a
    frame. That is safe for changes: the session cookie is SameSite=Strict, so
    a page framed by another site is always locked.
    """
    rules = [
        "default-src 'none'", "script-src 'self'",
        "style-src 'self'" + (" 'unsafe-inline'" if inline_styles else ""),
        "img-src 'self' data:", "font-src 'self'", "connect-src 'self'",
        "manifest-src 'self'", "base-uri 'none'", "form-action 'none'",
    ]
    frames = [item for item in frame_src if _safe_source(item)]
    if frames:
        rules.append("frame-src " + " ".join(frames))
    ancestors = [item for item in frame_ancestors if _safe_source(item)]
    if ancestors:
        rules.append("frame-ancestors " + " ".join(ancestors))
    return "; ".join(rules)


def _safe_source(text: str) -> bool:
    return bool(re.fullmatch(r"'self'|'none'|https?://[A-Za-z0-9.\-\[\]:*]+", str(text)))


class Request:
    """One accepted request. `body` is a dict for changes and None otherwise."""

    def __init__(self, method: str, target: str, headers, address: str, secure: bool = False):
        # HEAD is answered like GET; the handler leaves the body out.
        self.method = "GET" if method == "HEAD" else method
        self.headers, self.address = headers, address
        # `secure`: encrypted. `private`: nobody on the network can read along.
        source = _ip(address)
        self.secure, self.private = secure, secure or bool(source and source.is_loopback)
        parts = urlsplit(target)
        self.path = unquote(parts.path, errors="strict")
        if target.startswith("//") or any(ord(char) < 32 for char in self.path):
            raise ValueError("malformed path")
        self.query = parse_qs(parts.query, max_num_fields=32)
        self.body: dict | None = None

    @property
    def changes(self) -> bool:
        return self.method in CHANGING

    def argument(self, name: str, fallback: str = "") -> str:
        return self.query.get(name, [fallback])[0]


class _TimedReader(io.RawIOBase):
    """Reads from a socket until one deadline for the whole request.

    A plain socket timeout starts again with every byte, so a client that sends
    one byte every few seconds could hold a connection for ever.
    """

    def __init__(self, connection: socket.socket, seconds: float):
        self._connection = connection
        self._deadline = time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("the request took too long")
        self._connection.settimeout(remaining)
        return self._connection.recv_into(buffer)


_REQUEST_LINE = re.compile(rb"([A-Z]{1,16}) (/[\x21-\x7e]{0,4095}) HTTP/1\.[01]\r\n")
_HEADER_LINE = re.compile(rb"[!#$%&'*+\-.^_`|~0-9A-Za-z]+:[\t\x20-\x7e\x80-\xff]*\r\n")
_SINGLE_HEADERS = ("Host", "Origin", "Content-Type", "Content-Length", "Authorization",
                   "Sec-Fetch-Site")


class GuardedHandler(BaseHTTPRequestHandler):
    """Serves one request per connection. A program implements `respond`."""

    protocol_version = "HTTP/1.1"
    guard: Guard = None                    # set by make_server()

    # -- to be implemented -------------------------------------------------

    def respond(self, request: Request) -> None:
        raise NotImplementedError

    # -- answers -----------------------------------------------------------

    def send_bytes(self, body: bytes, content_type: str, status: int = 200,
                   headers: dict | None = None) -> None:
        self._answered = True
        self.connection.settimeout(self.guard.send_seconds)
        self.send_response(status)
        combined = dict(self.guard.security_headers())
        combined.update({"Content-Type": content_type, "Content-Length": str(len(body)),
                         "Connection": "close"})
        combined.update(headers or {})
        for name, value in combined.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, payload, status: int = 200, headers: dict | None = None) -> None:
        self.send_bytes(json.dumps(payload).encode("utf-8"),
                        "application/json; charset=utf-8", status, headers)

    def require_access(self, request: Request) -> None:
        """Raise `Refused` unless this request may change something."""
        access = self.guard.access
        if access is None:
            return
        if not access.permits(request.headers, request.address):
            if not access.has_key():
                raise Refused(403, access.no_key_hint)
            raise Refused(401, "This change needs the key.")

    # -- one request -------------------------------------------------------

    def version_string(self) -> str:       # do not advertise the Python version
        return self.guard.product

    def log_message(self, fmt, *args) -> None:  # noqa: A003 - standard library name
        LOG.debug("%s %s", self.address_string(), fmt % args)

    def log_request(self, code="-", size="-") -> None:
        # Without the query: people put secrets there, whatever a guide says.
        LOG.debug("%s %s %s -> %s", self.client_address[0], self.command,
                  (self.path or "").split("?", 1)[0], code)

    def setup(self) -> None:
        super().setup()
        self.rfile = io.BufferedReader(_TimedReader(self.connection, self.guard.receive_seconds))
        self.command, self.path, self.request_version = "", "", "HTTP/1.1"
        self.requestline = ""
        self._answered = False

    def handle(self) -> None:
        self.close_connection = True       # one request per connection, always
        try:
            request = self._receive()
            if request is not None:
                self.respond(request)
                if not self._answered:
                    raise Refused(404, "Not found.")
        except Refused as refusal:
            self._refuse(refusal)
        except (TimeoutError, ConnectionError, ssl.SSLError):
            pass                           # the client went away or was too slow
        except Exception:                  # a fault here must stay in this request
            LOG.exception("error while answering %s %s", self.command,
                          (self.path or "").split("?", 1)[0])
            self._refuse(Refused(500, "Internal error. The log has the details."))
        self._discard_rest()

    def _refuse(self, refusal: Refused) -> None:
        if self._answered:
            return
        try:
            self.send_json({"error": refusal.message}, refusal.status, refusal.headers)
        except (OSError, ValueError):
            pass

    def _discard_rest(self) -> None:
        """Read and drop what the client still sends, for a moment.

        Closing a socket with unread bytes resets the connection, and the
        client could lose the answer. The bytes are never interpreted.
        """
        try:
            self.wfile.flush()
            if isinstance(self.connection, ssl.SSLSocket):
                # Says that the answer is complete, and waits for the same.
                self.connection.settimeout(1.0)
                self.connection = self.connection.unwrap()
            self.connection.shutdown(socket.SHUT_WR)
            deadline, left = time.monotonic() + 1.0, 4 * self.guard.max_body
            while left > 0 and time.monotonic() < deadline:
                self.connection.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = self.connection.recv(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except (OSError, ValueError):
            pass

    def _receive(self) -> Request | None:
        guard = self.guard
        first = self.rfile.readline(guard.max_header + 1)
        if not first:
            return None                    # opened and closed without a request
        match = _REQUEST_LINE.fullmatch(first)
        if not match:
            raise Refused(400, "Malformed request.")

        size, block = len(first), []
        while True:
            line = self.rfile.readline(guard.max_header + 1)
            size += len(line)
            if size > guard.max_header:
                raise Refused(431, "The request header is too large.")
            if line == b"\r\n":
                break
            if not _HEADER_LINE.fullmatch(line):
                raise Refused(400, "Malformed request header.")
            block.append(line)

        # The lines are known to be well-formed; the standard parser only has
        # to split them.
        try:
            self.headers = http.client.parse_headers(io.BytesIO(b"".join(block) + b"\r\n"))
        except http.client.HTTPException:
            raise Refused(431, "The request has too many headers.") from None
        self.command = match[1].decode("ascii")
        self.path = match[2].decode("ascii")
        self.requestline = first.decode("ascii", "replace").rstrip()

        for name in _SINGLE_HEADERS:
            if len(self.headers.get_all(name) or ()) > 1:
                raise Refused(400, f"The {name} header was sent more than once.")
        length = self._length()

        if not guard.hosts.permits(self.headers.get("Host"), self.connection.getsockname()[0]):
            raise Refused(421, "This address is not known to the program. Use the IP address, "
                               "or add the name to the allowed names on the server.")
        if self.command not in READING + CHANGING:
            raise Refused(405, "Method not allowed.")
        try:
            request = Request(self.command, self.path, self.headers, self._client(),
                              isinstance(self.connection, ssl.SSLSocket))
        except (ValueError, UnicodeError):
            raise Refused(400, "Malformed address.") from None
        if guard.private_only and not request.private:
            if request.changes:
                raise Refused(403, "This address is not encrypted, so it is only for viewing. "
                                   "Changes are made at the encrypted address (https).")
            # A key that came this way may have been read by others.
            for name in ("Authorization", "Cookie", guard.access and guard.access.key_header):
                if name:
                    del self.headers[name]
        if request.changes:
            self._check_origin()
            request.body = self._body(length)
        elif length:
            raise Refused(400, "A reading request must not have a body.")
        return request

    def _client(self) -> str:
        address = _ip(self.client_address[0])
        return str(address) if address else str(self.client_address[0])

    def _length(self) -> int:
        """The length of the body, or `Refused` if there is any doubt about it."""
        if self.headers.get("Transfer-Encoding") is not None:
            raise Refused(400, "Transfer encodings are not supported.")
        if self.headers.get("Expect") is not None:
            raise Refused(417, "Expect is not supported.")
        text = self.headers.get("Content-Length")
        if text is None:
            return 0
        if not re.fullmatch(r"[0-9]{1,10}", text.strip(" \t")):
            raise Refused(400, "Malformed Content-Length.")
        length = int(text)
        if length > self.guard.max_body:
            raise Refused(413, "The request is too large.")
        return length

    def _check_origin(self) -> None:
        """Refuse a change that another web site caused.

        Browsers attach ``Origin`` to such requests, current ones also
        ``Sec-Fetch-Site``, and the JSON content type forces a preliminary
        question that this server never answers with yes.
        """
        origin = self.headers.get("Origin")
        if origin is not None:
            parts = urlsplit(origin.strip())
            default = {"http": 80, "https": 443}.get(parts.scheme)
            try:
                asked, asked_port = split_host(self.headers.get("Host") or "")
                source, source_port = split_host(parts.netloc)
                same = (default is not None and not parts.path and source == asked
                        and (source_port or default) == (asked_port or default))
            except ValueError:
                same = False
            if not same:
                raise Refused(403, "Requests from another web site are refused.")
        site = self.headers.get("Sec-Fetch-Site")
        if site is not None and site.strip().lower() not in ("same-origin", "none"):
            raise Refused(403, "Requests from another web site are refused.")
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise Refused(403, "Changes must be sent with Content-Type: application/json.")

    def _body(self, length: int) -> dict:
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            raise Refused(400, "The request was cut off.")
        if not raw:
            return {}

        def no_constant(name):
            raise ValueError(f"{name} is not allowed")

        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=no_constant)
        except (ValueError, RecursionError):
            raise Refused(400, "The request is not valid JSON.") from None
        if not isinstance(body, dict):
            raise Refused(400, "The request must be a JSON object.")
        return body


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------

class GuardedServer(ThreadingHTTPServer):
    """A threading server with an upper limit on what clients can occupy."""

    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address: tuple, handler, guard: Guard, tls: ssl.SSLContext | None = None):
        self.guard, self.tls = guard, tls
        self._count_lock = threading.Lock()
        self._open: dict[str, int] = {}
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)

    def server_bind(self) -> None:
        # IP_FREEBIND allows an address that is not configured yet, so a pinned
        # address works at boot before the network is up. Linux only.
        if sys.platform.startswith("linux"):
            level, option = ((socket.IPPROTO_IPV6, getattr(socket, "IPV6_FREEBIND", 78))
                             if self.address_family == socket.AF_INET6
                             else (socket.IPPROTO_IP, getattr(socket, "IP_FREEBIND", 15)))
            try:
                self.socket.setsockopt(level, option, 1)
            except OSError:
                pass
        # The name lookup in HTTPServer.server_bind can take many seconds
        # without a name server, and its result is not used.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def connections(self) -> int:
        with self._count_lock:
            return sum(self._open.values())

    def _enter(self, network: str) -> bool:
        with self._count_lock:
            mine = self._open.get(network, 0)
            if (mine >= self.guard.max_per_address
                    or sum(self._open.values()) >= self.guard.max_connections):
                return False
            self._open[network] = mine + 1
            return True

    def _leave(self, network: str) -> None:
        with self._count_lock:
            left = self._open.get(network, 1) - 1
            if left > 0:
                self._open[network] = left
            else:
                self._open.pop(network, None)

    def process_request(self, request, client_address) -> None:
        network = _network(client_address[0])
        if not self._enter(network):
            # Answered here without waiting: this is the thread that accepts.
            try:
                request.setblocking(False)
                request.send(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 5\r\n"
                             b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            threading.Thread(target=self._serve, args=(request, client_address, network),
                             name="http-request", daemon=True).start()
        except RuntimeError:               # no more threads
            self._leave(network)
            self.shutdown_request(request)

    def _serve(self, request, client_address, network: str) -> None:
        try:
            if self.tls is not None:
                request = self._encrypt(request)
            if request is not None:
                self.process_request_thread(request, client_address)
        finally:
            self._leave(network)

    def _encrypt(self, request) -> ssl.SSLSocket | None:
        """In the thread of the connection: a slow client delays nobody else."""
        try:
            request.settimeout(self.guard.receive_seconds)
            if request.recv(1, socket.MSG_PEEK) not in (b"\x16", b""):
                text = b"This address is encrypted. Begin it with https://\n"
                request.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain\r\n"
                                b"Content-Length: %d\r\nConnection: close\r\n\r\n%s"
                                % (len(text), text))
                self.shutdown_request(request)
                return None
            wrapped = self.tls.wrap_socket(request, server_side=True,
                                           do_handshake_on_connect=False)
        except (OSError, ValueError):      # it went away, or was too slow
            self.shutdown_request(request)
            return None
        try:
            wrapped.do_handshake()         # the time limit is for all of it
            return wrapped
        except (OSError, ValueError):      # also a browser that rejects the certificate
            self.shutdown_request(wrapped)
            return None

    def handle_error(self, request, client_address) -> None:
        LOG.debug("connection from %s ended early", client_address[0], exc_info=True)


def make_server(bind: str, port: int, handler: type, guard: Guard,
                tls: ssl.SSLContext | None = None) -> GuardedServer:
    """`handler` is a subclass of `GuardedHandler`; it is bound to `guard`.

    With `tls` the server speaks only https.
    """
    return GuardedServer((bind, port), type("Bound" + handler.__name__, (handler,),
                                            {"guard": guard}), guard, tls)
