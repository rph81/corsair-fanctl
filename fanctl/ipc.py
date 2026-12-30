"""The connection between the core and the web process.

A Unix socket, one request per connection, one JSON object per line. The list
of operations is fixed, and the core checks every value itself: the web process
faces the network and is not trusted.

    -> {"op": "override", "fan": 1, "duty": 60, "seconds": 1800}
    <- {"ok": true, "result": {"until": 1760000000.0}}
    <- {"ok": false, "code": "refused", "error": "Not possible now: ..."}

Codes: `invalid` (the request is wrong), `refused` (not possible at present),
`conflict` (the settings have changed), `not_saved` (the disk refused),
`internal`.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import sys
import threading
import time

from . import settings
from .controller import Conflict, Controller, NotSaved, Refusal

LOG = logging.getLogger("fanctl.ipc")

DEFAULT_SOCKET = "/run/corsair-fanctl/core.sock"
MAX_REQUEST = 64 * 1024
MAX_ANSWER = 64 * 1024 * 1024
DEADLINE = 5.0
MAX_CONNECTIONS = 8


def peer_uid(connection: socket.socket) -> int | None:
    """The user at the other end, as the kernel knows it. None = not known."""
    try:
        if sys.platform.startswith("linux"):
            data = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            return struct.unpack("3i", data)[1]
        if sys.platform == "darwin":       # LOCAL_PEERCRED, for development
            return struct.unpack_from("I", connection.getsockopt(0, 1, 76), 4)[0]
    except (OSError, struct.error):
        pass
    return None


def _read_line(connection: socket.socket, limit: int, seconds: float) -> bytes:
    """One line, within one deadline for all of it."""
    deadline, data = time.monotonic() + seconds, bytearray()
    while not data.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("no complete line in time")
        connection.settimeout(left)
        chunk = connection.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            raise ValueError("the request is too large")
    return bytes(data)


# --------------------------------------------------------------------------
# core side
# --------------------------------------------------------------------------

def _number(request: dict, name: str, fallback: float | None = None) -> float:
    value = request.get(name, fallback)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise ValueError(f"{name} must be a number")
    return value


def _fan(request: dict) -> int:
    value = request.get("fan")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("fan must be a number")
    return value


class Operations:
    """What the web process may ask for. Nothing else exists."""

    def __init__(self, controller: Controller):
        self._controller = controller
        self._known = {
            "state": self._state, "history": self._history,
            "config.get": self._config_get, "config.set": self._config_set,
            "override": self._override, "override.clear": self._override_clear,
            "identify": self._identify, "alarm.test": self._alarm_test,
        }

    def answer(self, line: bytes) -> dict:
        try:
            request = json.loads(line.decode("utf-8"))
            operation = request.get("op") if isinstance(request, dict) else None
            if not isinstance(operation, str) or operation not in self._known:
                raise ValueError("unknown operation")
            return {"ok": True, "result": self._known[operation](request)}
        except Conflict as exc:
            return {"ok": False, "code": "conflict", "error": str(exc)}
        except Refusal as exc:
            return {"ok": False, "code": "refused", "error": str(exc)}
        except NotSaved as exc:
            return {"ok": False, "code": "not_saved", "error": str(exc)}
        except (ValueError, RecursionError) as exc:
            return {"ok": False, "code": "invalid", "error": str(exc) or "invalid request"}
        except Exception:                  # a fault here must stay in this request
            LOG.exception("error while answering a request")
            return {"ok": False, "code": "internal",
                    "error": "Internal error. The log has the details."}

    def _state(self, _request: dict) -> dict:
        return self._controller.snapshot()

    def _history(self, request: dict) -> dict:
        points = int(max(10, min(2000, _number(request, "points", 600))))
        if request.get("range") is not None:
            return self._controller.history_overview(str(request["range"]), points)
        until = _number(request, "until") if request.get("until") is not None else None
        return {"samples": self._controller.history(_number(request, "since", 0.0), points, until)}

    def _config_get(self, _request: dict) -> dict:
        return {"config": self._controller.config, "revision": self._controller.revision}

    def _config_set(self, request: dict) -> dict:
        changes, revision = request.get("changes"), request.get("revision")
        if not isinstance(changes, dict):
            raise ValueError("changes must be an object")
        if revision is None:
            # Without a revision only one fan can be changed: such a request
            # names exactly what it changes, so it cannot undo anything else.
            fans = changes.get("fans")
            if set(changes) != {"fans"} or not isinstance(fans, list) or len(fans) != 1:
                raise ValueError("revision is missing: read the settings first and send the "
                                 "revision that came with them")
        elif not isinstance(revision, str):
            raise ValueError("revision must be a text")
        config = self._controller.update_config(changes, revision)
        return {"config": config, "revision": self._controller.revision}

    def _override(self, request: dict) -> dict:
        # Said in so many words: a forgotten time never means "without a time limit".
        seconds = _number(request, "seconds") if request.get("seconds") is not None else None
        return self._controller.override(_fan(request), _number(request, "duty"), seconds,
                                         permanent=request.get("permanent") is True,
                                         keep=request.get("keep") is True)

    def _override_clear(self, request: dict) -> dict:
        self._controller.clear_override(_fan(request))
        return {}

    def _identify(self, request: dict) -> dict:
        return self._controller.identify(_fan(request), _number(request, "duty", 100.0),
                                         _number(request, "seconds", 5.0))

    def _alarm_test(self, _request: dict) -> dict:
        self._controller.test_alarm()
        return {}


class CoreServer:
    """Listens on the socket. Runs beside the control loop and never before it."""

    def __init__(self, path: str, operations: Operations, group: int | None = None,
                 allowed: set[int] | None = None, deadline: float = DEADLINE, peer=peer_uid):
        """`allowed`: user ids that may ask, besides root."""
        self._path, self._operations, self._group = path, operations, group
        self._allowed = {0} | (allowed or set())
        self._deadline, self._peer = deadline, peer
        self._places = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._listener: socket.socket | None = None
        self._closed = False

    def open(self) -> None:
        """OSError if the socket cannot be made."""
        folder = os.path.dirname(os.path.abspath(self._path))
        os.makedirs(folder, mode=0o755, exist_ok=True)
        settings.refuse_shared(folder)
        try:
            os.unlink(self._path)          # left over from a crash
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # 0660 from the first moment. A socket has no open file whose group
        # could be set, so this is the one change by path. It is safe because
        # only root can write to the folder, and it does not follow a link.
        previous = os.umask(0o117)
        try:
            listener.bind(self._path)
        except OSError:
            listener.close()
            raise
        finally:
            os.umask(previous)
        if self._group is not None and os.geteuid() == 0:
            os.chown(self._path, -1, self._group, follow_symlinks=False)
        listener.listen(16)
        self._listener = listener
        threading.Thread(target=self._accept, args=(listener,), name="socket",
                         daemon=True).start()

    def close(self) -> None:
        self._closed = True
        if self._listener is not None:
            self._listener.close()
            try:
                os.unlink(self._path)
            except OSError:
                pass

    def _accept(self, listener: socket.socket) -> None:
        while not self._closed:
            try:
                connection, _ = listener.accept()
            except OSError as exc:
                if self._closed:
                    return
                LOG.warning("a connection could not be accepted: %s", exc)
                time.sleep(0.5)
                continue
            if not self._places.acquire(blocking=False):
                connection.close()
                continue
            try:
                threading.Thread(target=self._serve, args=(connection,), name="request",
                                 daemon=True).start()
            except RuntimeError:           # no more threads
                self._places.release()
                connection.close()

    def _serve(self, connection: socket.socket) -> None:
        try:
            with connection:
                user = self._peer(connection)
                if user not in self._allowed:
                    LOG.warning("a request from user %s was refused", user)
                    return
                line = _read_line(connection, MAX_REQUEST, self._deadline)
                if not line:
                    return
                answer = json.dumps(self._operations.answer(line), separators=(",", ":"))
                connection.settimeout(self._deadline)
                connection.sendall(answer.encode("utf-8") + b"\n")
        except ValueError as exc:
            LOG.warning("a request was refused: %s", exc)
        except OSError:                    # gone, or too slow
            pass
        finally:
            self._places.release()


# --------------------------------------------------------------------------
# web side
# --------------------------------------------------------------------------

class CoreAway(Exception):
    """The core does not answer."""


class CoreRefused(Exception):
    """The core answered with an error. `code` is one of those listed above."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CoreClient:
    def __init__(self, path: str, seconds: float = 8.0):
        self._path, self._seconds = path, seconds

    def ask(self, operation: str, **values) -> dict:
        request = json.dumps(dict(values, op=operation), separators=(",", ":")).encode() + b"\n"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self._seconds)
                connection.connect(self._path)
                connection.sendall(request)
                answer = json.loads(_read_line(connection, MAX_ANSWER, self._seconds))
            if answer["ok"]:
                return answer["result"]
            code, message = str(answer["code"]), str(answer["error"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CoreAway(str(exc) or type(exc).__name__) from exc
        raise CoreRefused(code, message)
