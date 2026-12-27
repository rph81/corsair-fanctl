"""The encrypted address of corsair-fanctl and proxmox-rackdash.

The same file is used in both repositories. Python cannot make a certificate
by itself, so `openssl` of the system does it. No authority knows a server in a
home network; the certificate therefore vouches only for itself, a browser asks
once whether to go on, and a program compares the fingerprint.

`Certificate` makes the file, renews it before it ends and hands it to the
server without a restart. `Encrypted` keeps the server for it running.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import ssl
import subprocess
import tempfile
import threading
import time
from typing import Callable, Iterable

LOG = logging.getLogger("certificate")

FILE = "certificate.pem"
DAYS = 800                  # Apple devices accept no more than 825
RENEW_SECONDS = 30 * 86400
CHECK_SECONDS = 3600.0      # often: a small computer may start with a wrong clock
RETRY_SECONDS = 60.0

_CERTIFICATE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")


def fingerprint(folder: str) -> str:
    """SHA-256 of the certificate in `folder` as 64 hex digits, "" without one."""
    try:
        with open(os.path.join(folder, FILE), encoding="ascii",
                  opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW)) as handle:
            found = _CERTIFICATE.search(handle.read(65536))
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(found[0])).hexdigest() if found else ""
    except (OSError, ValueError):
        return ""


def show(digits: str) -> str:
    """The notation that browsers and Proxmox use."""
    return ":".join(digits.upper()[i:i + 2] for i in range(0, len(digits), 2))


def local_addresses(table: str = "/proc/self/net/fib_trie") -> list[str]:
    """The IPv4 addresses of this computer, as far as the system lists them."""
    try:
        with open(table, encoding="ascii") as handle:
            found = re.findall(r"-- ([0-9.]+)\n\s+/32 host LOCAL", handle.read())
    except (OSError, ValueError):
        return []
    return [item for item in dict.fromkeys(found) if not item.startswith("127.")][:32]


def _run(*words: str) -> str:
    try:
        done = subprocess.run(["openssl", *words], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"openssl does not run: {exc}") from exc
    if done.returncode:
        raise OSError(f"openssl: {' '.join(done.stderr.split())[-200:] or done.returncode}")
    return done.stdout


class Certificate:
    """The file with the private key and the certificate, readable by its owner only."""

    def __init__(self, folder: str, names: Callable[[], Iterable[str]]):
        self.folder, self.path = folder, os.path.join(folder, FILE)
        self._names, self._loaded = names, ""
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2

    def refresh(self) -> None:
        """Make or renew the file if necessary, and use it. OSError if that fails.

        A certificate that cannot be renewed stays in use.
        """
        try:
            if self._ends() - time.time() < RENEW_SECONDS:
                self._make()
        except OSError as exc:
            if not fingerprint(self.folder):
                raise
            LOG.warning("the certificate could not be renewed: %s", exc)
        present = fingerprint(self.folder)
        if present != self._loaded:
            self.context.load_cert_chain(self.path)       # ssl.SSLError is an OSError
            self._loaded = present
            LOG.info("certificate SHA-256 %s", show(present))

    def _ends(self) -> float:
        """When it ends; 0 when there is none that can be used."""
        if not fingerprint(self.folder):
            return 0.0
        text = _run("x509", "-noout", "-enddate", "-in", self.path)
        try:
            return float(ssl.cert_time_to_seconds(text.strip().partition("=")[2]))
        except ValueError:
            return 0.0

    def _make(self) -> None:
        names, addresses = [], []
        for item in self._names():
            text = str(item).strip().lower().strip("[]")
            try:
                addresses.append(str(ipaddress.ip_address(text)))
            except ValueError:
                # Anything else could change the meaning of the file below.
                if _NAME.fullmatch(text):
                    names.append(text)
        listed = ([f"DNS:{item}" for item in dict.fromkeys(names)]
                  + [f"IP:{item}" for item in dict.fromkeys(addresses)])
        title = next((item for item in names if item != "localhost" and len(item) <= 64), "localhost")
        with tempfile.TemporaryDirectory(dir=self.folder, prefix=".certificate-") as place:
            request, key = os.path.join(place, "request"), os.path.join(place, "key")
            both = os.path.join(place, "both")
            with open(request, "w", encoding="ascii") as handle:
                handle.write("[req]\nprompt = no\ndistinguished_name = who\nx509_extensions = what\n"
                             f"[who]\nCN = {title}\n[what]\nbasicConstraints = critical,CA:FALSE\n"
                             "keyUsage = critical,digitalSignature\nextendedKeyUsage = serverAuth\n"
                             f"subjectAltName = {','.join(listed or ['DNS:localhost'])}\n")
            with open(key, "w", encoding="ascii",
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
                handle.write(_run("ecparam", "-name", "prime256v1", "-genkey", "-noout"))
            made = _run("req", "-new", "-x509", "-sha256", "-days", str(DAYS), "-key", key,
                        "-config", request)
            with open(both, "w", encoding="ascii",
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
                with open(key, encoding="ascii") as reader:
                    handle.write(reader.read() + made)
                handle.flush()
                os.fsync(handle.fileno())
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(both)     # does it work?
            os.replace(both, self.path)


class Encrypted:
    """Keeps the server for the encrypted address running.

    `build(context)` returns the listening server. The program works without
    it, for viewing; `port` says whether and where it can be reached now.
    """

    def __init__(self, certificate: Certificate, build: Callable):
        self._certificate, self._build = certificate, build
        self._server, self._done, self._problem = None, threading.Event(), ""
        self._thread = threading.Thread(target=self._keep, name="encrypted", daemon=True)

    @property
    def port(self) -> int | None:
        server = self._server
        return server.server_port if server else None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._done.set()
        self._thread.join(timeout=70)
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def _keep(self) -> None:
        while not self._done.is_set():
            try:
                self._certificate.refresh()
                if self._server is None:
                    server = self._build(self._certificate.context)
                    threading.Thread(target=server.serve_forever, name="https",
                                     daemon=True).start()
                    self._server = server
                    LOG.info("the encrypted address uses port %s", server.server_port)
                self._problem = ""
            except (OSError, OverflowError) as exc:
                if str(exc) != self._problem:              # once per cause
                    LOG.error("the encrypted address does not work: %s", exc)
                self._problem = str(exc)
            self._done.wait(CHECK_SECONDS if self._server else RETRY_SECONDS)
