"""Settings files that survive a crash, a full disk and a slip of the editor.

Three rules:

* A file is written completely, flushed to the disk and only then put in
  place. The same content then goes into ``<file>.bak``.
* A damaged file is never overwritten. It is moved to
  ``<file>.damaged-<time>`` and the backup copy is used.
* Reading never fails. Whatever is wrong comes back as a sentence that the
  program can show, next to the best content that could be found.

`core.json` belongs to the core (root only). `web.json` belongs to the web
process, which may read it but not write it; it is changed on the server with
the ``corsair-fanctl`` command.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import tempfile
import time

from . import config

LOG = logging.getLogger("fanctl.settings")

DEFAULT_DIR = "/etc/corsair-fanctl"
WEB_STATE = "/var/lib/corsair-fanctl-web"   # of the web process: devices, certificate
CORE_FILE, WEB_FILE, OLD_FILE = "core.json", "web.json", "config.json"
KEEP_DAMAGED = 5
LOWEST_PORT = 1024                      # the web process does not run as root


def write_atomic(path: str, data: bytes, mode: int = 0o600, group: int | None = None,
                 sync: bool = True) -> None:
    """Replace `path` in one step. On any failure the old file is untouched.

    Owner and mode are set on the open file before it gets its name, never by
    path, so there is no moment in which a link could redirect the change.
    """
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, mode=0o755, exist_ok=True)
    refuse_shared(folder)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=f".{os.path.basename(path)}-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            if group is not None and os.geteuid() == 0:     # nobody else may give files away
                os.fchown(handle.fileno(), -1, group)
            os.fchmod(handle.fileno(), mode)
            if sync:
                os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    if sync:
        try:
            folder_descriptor = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(folder_descriptor)
            finally:
                os.close(folder_descriptor)
        except OSError:                    # not every file system offers this
            pass


def shared(folder: str) -> bool:
    """Whether another, unprivileged user could exchange files in this folder."""
    info = os.stat(folder)
    return info.st_uid not in (0, os.geteuid()) or bool(info.st_mode & 0o022)


def refuse_shared(folder: str) -> None:
    """Root writes only where nobody else can put a link in the way."""
    if os.geteuid() == 0 and shared(folder):
        raise PermissionError(errno.EPERM, "other users can write to the folder", folder)


def no_links(path: str, flags: int) -> int:
    """For `open(..., opener=no_links)`: a symbolic link is an error.

    The core runs as root. It works only in folders that belong to root, and
    even there it neither reads nor writes through a link that somebody put in
    the place of a file.
    """
    return os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _parse(path: str) -> dict:
    """ValueError when the content is damaged, OSError when it is unreadable."""
    with open(path, "rb", opener=no_links) as handle:
        content = json.loads(handle.read().decode("utf-8"))
    if not isinstance(content, dict) or not content:
        raise ValueError("it does not contain settings")
    return content


class SettingsFile:
    """One JSON document with a backup copy."""

    def __init__(self, path: str, mode: int = 0o600, group: int | None = None,
                 repair: bool = True):
        """`repair=False` for a process that may read the file but not write it."""
        self.path, self.mode, self.group, self.repair = path, mode, group, repair

    @property
    def backup(self) -> str:
        return self.path + ".bak"

    def exists(self) -> bool:
        return os.path.exists(self.path) or os.path.exists(self.backup)

    def saved_at(self) -> float | None:
        """When the settings were last stored, for people to read."""
        try:
            return round(os.stat(self.path, follow_symlinks=False).st_mtime, 1)
        except OSError:
            return None

    def load(self) -> tuple[dict | None, str | None]:
        """(content or None, what was wrong or None)."""
        name = os.path.basename(self.path)
        try:
            return _parse(self.path), None
        except FileNotFoundError:
            if not os.path.exists(self.backup):
                return None, None          # a new installation
            problem = f"The settings file {name} was missing."
        except (ValueError, RecursionError):
            problem = f"The settings file {name} was damaged."
            if self.repair:
                self._set_aside()
        except OSError as exc:
            problem = f"The settings file {name} could not be read ({exc.strerror or exc})."

        try:
            content = _parse(self.backup)
        except (OSError, ValueError, RecursionError):
            LOG.error("%s There is no usable backup copy, so safe default values are used.",
                      problem)
            return None, f"{problem} There was no usable copy, so safe default values are used."
        LOG.error("%s The last good copy is used.", problem)
        if self.repair and not os.path.exists(self.path):
            try:
                write_atomic(self.path, self._encode(content), self.mode, self.group)
            except OSError as exc:         # a full disk: the copy still serves
                LOG.warning("%s could not be restored on the disk: %s", name, exc)
        return content, f"{problem} The last good copy is used."

    def save(self, content: dict) -> None:
        """OSError means that nothing was changed."""
        data = self._encode(content)
        write_atomic(self.path, data, self.mode, self.group)
        try:
            write_atomic(self.backup, data, self.mode, self.group)
        except OSError as exc:
            LOG.warning("the backup copy of %s could not be written: %s", self.path, exc)

    @staticmethod
    def _encode(content: dict) -> bytes:
        return (json.dumps(content, indent=2) + "\n").encode("utf-8")

    def _set_aside(self) -> None:
        target = f"{self.path}.damaged-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            os.replace(self.path, target)
        except OSError as exc:
            LOG.warning("the damaged file %s could not be moved aside: %s", self.path, exc)
            return
        LOG.error("the damaged settings file is kept as %s", target)
        folder, prefix = os.path.split(f"{self.path}.damaged-")
        try:
            kept = sorted(item for item in os.listdir(folder or ".") if item.startswith(prefix))
            for item in kept[:-KEEP_DAMAGED]:
                os.unlink(os.path.join(folder, item))
        except OSError:
            pass


def load_core(path: str) -> tuple[dict, str | None]:
    """The settings of the core. Never raises.

    Without any version 2 file, the settings of version 1 in the same folder
    are taken over. That file is only read: a return to version 1 finds it
    exactly as it was.
    """
    content, problem = SettingsFile(path).load()
    if content is not None:
        return config.normalize(content), problem
    if problem is None:
        old = os.path.join(os.path.dirname(os.path.abspath(path)), OLD_FILE)
        try:
            return config.from_version_1(_parse(old)), None
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError) as exc:
            LOG.error("the settings of version 1 could not be read: %s", exc)
            problem = ("The settings of version 1 could not be read. "
                       "Safe default values are used.")
    return config.default_config(), problem


# --------------------------------------------------------------------------
# web.json
# --------------------------------------------------------------------------

def default_web() -> dict:
    return {"version": 2, "bind": "0.0.0.0", "port": 8899,
            "tls_port": 8900,              # the encrypted address, where changes are made
            "allowed_names": [],           # further names under which the page is opened
            "frame_ancestors": [],         # sites that may show the page in a frame; empty = any
            "key_hash": None}


def normalize_web(raw) -> dict:
    web = default_web()
    if not isinstance(raw, dict):
        return web
    bind = raw.get("bind")
    if isinstance(bind, str) and bind.strip():
        web["bind"] = bind.strip()
    port = raw.get("port")
    if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535:
        web["port"] = port
    port = raw.get("tls_port")
    if (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
            and port != web["port"]):
        web["tls_port"] = port
    else:
        web["tls_port"] = web["port"] + 1 if web["port"] < 65535 else web["port"] - 1
    for name in ("allowed_names", "frame_ancestors"):
        if isinstance(raw.get(name), list):
            web[name] = [item.strip() for item in raw[name]
                         if isinstance(item, str) and item.strip()][:32]
    if isinstance(raw.get("key_hash"), str) and raw["key_hash"].startswith("scrypt$"):
        web["key_hash"] = raw["key_hash"]
    return web


def web_from_version_1(raw: dict) -> tuple[dict, str | None]:
    """Address and port of version 1, and its token if there was one.

    The caller stores a hash of the token as the key, so clients that already
    send it keep working.
    """
    http = raw.get("http") if isinstance(raw.get("http"), dict) else {}
    token = http.get("auth_token")
    return normalize_web(http), token if isinstance(token, str) and token.strip() else None


class WebSettings:
    """web.json as the web process sees it: read again when it has changed."""

    def __init__(self, path: str):
        self._file = SettingsFile(path, repair=False)
        self._stamp: object = ()
        self._value, self.problem = default_web(), None
        self.current()

    def current(self) -> dict:
        try:
            info = os.stat(self._file.path)
            stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
        except OSError:
            stamp = None
        if stamp != self._stamp:
            content, self.problem = self._file.load()
            self._value, self._stamp = normalize_web(content), stamp
        return self._value


_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.:-]{0,252})")


def valid_name(text: str) -> bool:
    return bool(_NAME.fullmatch(text))
