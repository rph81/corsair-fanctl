"""Installs, updates and returns to an earlier version. Started by install.sh.

    /opt/corsair-fanctl/releases/2.0.0   one folder for each version
    /opt/corsair-fanctl/current          link to the version in use
    /opt/corsair-fanctl/previous         link to the one before; `version-1`
                                         stands for an installation of version 1

A new version is put beside the present one and checked before anything is
stopped. Then the services change over. If the new version does not control the
fans within a minute, the previous one is put back without a question.

Everything is written as root, and only in folders where nobody else can write:
otherwise another account could put a link in the place of a file.
"""

from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager

from . import __main__ as command
from . import __version__, sensors, settings

PREFIX = "/opt/corsair-fanctl"
UNITS = "/etc/systemd/system"
MODULE = "/etc/modules-load.d/corsair-cpro.conf"
COMMAND = "/usr/local/sbin/corsair-fanctl"
WEB_USER = "fanctl-web"
CORE, WEB, MAIL = ("corsair-fanctl-core.service", "corsair-fanctl-web.service",
                   "corsair-fanctl-alert.path")
SERVICES = (CORE, WEB, MAIL)
ALL_UNITS = SERVICES + ("corsair-fanctl-alert.service",)
OLD_SERVICE = "corsair-fanctl.service"
OLD_NAME = "version-1"
CONTENT = ("bin", "fanctl", "web", "systemd", "install.sh", "uninstall.sh", "README.md",
           "CHANGELOG.md", "LICENSE", "requirements-liquidctl.txt")
OLD_STATE_SECONDS = 5.0


class Failed(Exception):
    """Ends the installation with a message."""


def say(text: str) -> None:
    print(f"==> {text}", flush=True)


def warn(text: str) -> None:
    print(f"  ! {text}", flush=True)


class Computer:
    """What the installation needs from the system around it."""

    def __init__(self, root: str = "", python: str = "/usr/bin/python3", wait: float = 60.0):
        self.root = os.path.abspath(root) if root else ""
        self.python, self.wait = python, wait

    def path(self, name: str) -> str:
        return self.root + name

    def run(self, *words: str, quiet: bool = False) -> bool:
        """In the root folder, never in the one in which the installer was started:
        a program that looks for files beside itself must not find any there."""
        try:
            done = subprocess.run(words, check=False, timeout=600, text=True, cwd="/",
                                  capture_output=quiet, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            warn(f"{words[0]}: {exc}")
            return False
        return done.returncode == 0

    def ask(self, url: str) -> tuple[int, dict]:
        """(status, answer) of the page on this computer; (0, {}) for none."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=OLD_STATE_SECONDS) as answer:
                status, body = answer.status, answer.read()
        except urllib.error.HTTPError as exc:
            with exc:
                status, body = exc.code, exc.read()
        except OSError:
            return 0, {}
        try:
            content = json.loads(body)
        except ValueError:
            content = None
        return status, content if isinstance(content, dict) else {}


class Installation:
    def __init__(self, computer: Computer, source: str):
        self.computer, self.source = computer, source
        self.prefix = computer.path(PREFIX)
        self.units = computer.path(UNITS)
        self.config_dir = computer.path(settings.DEFAULT_DIR)

    # -- files ------------------------------------------------------------

    def make_folder(self, path: str) -> None:
        """A folder that only root can write to. An existing one is not changed."""
        os.makedirs(path, mode=0o755, exist_ok=True)
        try:
            settings.refuse_shared(path)
        except PermissionError as exc:
            raise Failed(f"Another account can write to {path}. Nothing was changed. "
                         f"Make it writable for root only and start again. ({exc})") from exc

    @staticmethod
    def write(path: str, text: str, mode: int = 0o644) -> None:
        settings.write_atomic(path, text.encode(), mode)

    def link(self, name: str, target: str | None) -> None:
        """Sets, replaces or removes `current` and `previous` in one step."""
        path = os.path.join(self.prefix, name)
        if target is None:
            if os.path.lexists(path):
                os.unlink(path)
            return
        fresh = f"{path}.new"
        if os.path.lexists(fresh):
            os.unlink(fresh)
        os.symlink(target, fresh)
        os.replace(fresh, path)

    def linked(self, name: str) -> str | None:
        """The target of a link, None when it is missing or leads nowhere."""
        path = os.path.join(self.prefix, name)
        try:
            target = os.readlink(path)
        except OSError:
            return None
        return target if os.path.isdir(os.path.join(self.prefix, target)) else None

    def present(self) -> str | None:
        """What is installed: "releases/...", "version-1" or None."""
        current = self.linked("current")
        if current:
            return current
        return OLD_NAME if os.path.isfile(os.path.join(self.units, OLD_SERVICE)) else None

    # -- a new release ----------------------------------------------------

    def add_release(self) -> str:
        """Copies this version beside the others. Returns its name."""
        folder = os.path.join(self.prefix, "releases")
        self.make_folder(self.prefix)
        self.make_folder(folder)
        name, number = __version__, 1
        while os.path.lexists(os.path.join(folder, name)):
            if f"releases/{name}" not in (self.linked("current"), self.linked("previous")):
                shutil.rmtree(os.path.join(folder, name))    # left from an earlier attempt
                break
            number += 1                                      # the same version once more
            name = f"{__version__}-{number}"
        target = os.path.join(folder, name)
        os.mkdir(target, 0o755)
        for item in CONTENT:
            self._copy(os.path.join(self.source, item), os.path.join(target, item))
        return f"releases/{name}"

    def _copy(self, source: str, target: str) -> None:
        """The content only: owner and mode of the download do not matter."""
        if os.path.isdir(source):
            os.mkdir(target, 0o755)
            for name in sorted(os.listdir(source)):
                if not name.startswith(".") and name != "__pycache__":
                    self._copy(os.path.join(source, name), os.path.join(target, name))
            return
        with open(source, "rb", opener=settings.no_links) as reader:
            executable = os.fstat(reader.fileno()).st_mode & 0o100
            with open(target, "xb") as writer:
                shutil.copyfileobj(reader, writer)
                os.fchmod(writer.fileno(), 0o755 if executable else 0o644)

    def add_liquidctl(self, release: str) -> None:
        """An environment of its own with exactly the files listed for it.

        Python runs with -I in every call: modules come only from its own folders
        and those of the distribution, not from the present folder, PYTHONPATH or
        the home folder of root.
        """
        say("adding liquidctl, the way without the kernel driver")
        folder = os.path.join(self.prefix, release)
        python = self.computer.python
        for module, package in (("ensurepip", "python3-venv"), ("crcmod", "python3-crcmod"),
                                ("docopt", "python3-docopt"), ("smbus", "python3-smbus")):
            if not self.computer.run(python, "-I", "-c", f"import {module}", quiet=True):
                raise Failed(f"{package} is missing. Install all that is needed with: apt install "
                             "python3-venv python3-crcmod python3-docopt python3-smbus")
        venv = os.path.join(folder, "venv")
        # --no-deps: nothing may come in that is not in the list.
        inside = os.path.join(venv, "bin", "python")
        if not (self.computer.run(python, "-I", "-m", "venv", "--system-site-packages", venv)
                and self.computer.run(inside, "-I", "-m", "pip", "install", "--quiet",
                                      "--disable-pip-version-check", "--no-deps",
                                      "--only-binary", ":all:", "--require-hashes", "-r",
                                      os.path.join(folder, "requirements-liquidctl.txt"))
                and self.computer.run(inside, "-I", "-c", "import liquidctl.driver")):
            raise Failed("liquidctl could not be installed.")

    def python_of(self, release: str) -> str:
        """The interpreter for the services, as the system will see its path."""
        inside = os.path.join(PREFIX, release, "venv", "bin", "python")
        return inside if os.path.lexists(self.computer.path(inside)) else self.computer.python

    def check_forced(self, release: str) -> None:
        """A fan type set by hand can need the way without the kernel driver."""
        cfg, _problem = settings.load_core(os.path.join(self.config_dir, settings.CORE_FILE))
        forced = [str(f["index"]) for f in cfg["fans"] if f["enabled"] and f["force_mode"]]
        if forced and not self.computer.run(self.python_of(release), "-I", "-c",
                                            "import liquidctl.driver", quiet=True):
            warn(f"The type of fan {', '.join(forced)} is set by hand. After a power cut the kernel "
                 "driver may not find such a fan. Add the way that does: --with-liquidctl.")

    def check(self, release: str) -> int:
        """Runs `--check` of the new version while the old one is still at work."""
        say("checking the new version")
        words = [self.computer.path(self.python_of(release))
                 if self.python_of(release) != self.computer.python else self.computer.python,
                 "-I", os.path.join(self.prefix, release, "bin", "run"), "core", "--check", "--config",
                 os.path.join(self.config_dir, settings.CORE_FILE)]
        if self.computer.root:
            words += ["--hwmon-root", self.computer.path(sensors.HWMON_ROOT)]
        try:
            code = subprocess.run(words, cwd="/", check=False,
                                  timeout=120).returncode
        except (OSError, subprocess.SubprocessError) as exc:
            raise Failed(f"The new version does not start: {exc}") from exc
        if code not in (0, 2):
            raise Failed("The new version does not run on this computer.")
        return code

    # -- changing over ----------------------------------------------------

    def stop(self, version: str | None) -> None:
        systemctl = self.computer.run
        if version == OLD_NAME:
            systemctl("systemctl", "disable", "--now", OLD_SERVICE, quiet=True)
        elif version:
            # The page first, so that nobody sees an error of the core.
            systemctl("systemctl", "disable", "--now", MAIL, WEB, CORE, quiet=True)

    def start(self, version: str) -> None:
        """Puts the units of a version in place and starts it."""
        folder = os.path.join(self.prefix, version)
        if version == OLD_NAME:
            for name in ALL_UNITS:
                self._remove(os.path.join(self.units, name))
            self._remove(self.computer.path(COMMAND))
            with open(os.path.join(folder, OLD_SERVICE), encoding="utf-8",
                      opener=settings.no_links) as handle:
                self.write(os.path.join(self.units, OLD_SERVICE), handle.read())
            self.link("current", None)
            wanted = (OLD_SERVICE,)
        else:
            self._remove(os.path.join(self.units, OLD_SERVICE))
            python = self.python_of(version)
            for name in ALL_UNITS:
                with open(os.path.join(folder, "systemd", name), encoding="utf-8",
                          opener=settings.no_links) as handle:
                    self.write(os.path.join(self.units, name),
                               handle.read().replace("__PYTHON__", python))
            self.link("current", version)
            self.offer_command()
            wanted = SERVICES
        ready = self.computer.run("systemctl", "daemon-reload")
        ready = self.computer.run("systemctl", "enable", *wanted, quiet=True) and ready
        if not (self.computer.run("systemctl", "restart", *wanted) and ready):
            raise Failed("The system could not start the services.")

    def offer_command(self) -> None:
        """A link in the search path. The script itself stays in the release: on
        some systems a group may write to /usr/local."""
        path, target = self.computer.path(COMMAND), f"{PREFIX}/current/bin/corsair-fanctl"
        try:
            if os.path.islink(path) and os.readlink(path) == target:
                return
            os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
            self._remove(path)
            os.symlink(target, path)
        except OSError as exc:
            warn(f"The command is available only as {target} ({exc}).")

    @staticmethod
    def _remove(path: str) -> None:
        if os.path.lexists(path):
            os.unlink(path)

    def address(self, version: str) -> str:
        """Where the page of a version answers on this computer."""
        name = settings.OLD_FILE if version == OLD_NAME else settings.WEB_FILE
        content, _problem = settings.SettingsFile(os.path.join(self.config_dir, name),
                                                  repair=False).load()
        content = content or {}
        web = content.get("http") or {} if version == OLD_NAME else content
        bind = str(web.get("bind") or "0.0.0.0")
        bind = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bind, bind)
        return f"http://{f'[{bind}]' if ':' in bind else bind}:{int(web.get('port') or 8899)}"

    def reaches_device(self, version: str | None) -> bool:
        """Whether the running version has the fan controller in hand."""
        if version is None:
            return False
        path = "/api/state" if version == OLD_NAME else "/healthz"
        return self.computer.ask(self.address(version) + path)[1].get("connected") is True

    def prove(self, version: str, device: bool) -> str | None:
        """Waits until a version controls the fans. Returns what is wrong."""
        services = (OLD_SERVICE,) if version == OLD_NAME else SERVICES
        address = self.address(version) + "/healthz"
        end, good, problem = time.monotonic() + self.computer.wait, 0, "it does not answer"
        while time.monotonic() < end:
            status, answer = self.computer.ask(address)
            if status == 0:
                problem = "the page does not answer"
            elif status != 200:
                problem = answer.get("reason") or f"the page answers with the status {status}"
            elif version != OLD_NAME and answer.get("version") != self.version_of(version):
                problem = f"version {answer.get('version')} answers"
            elif version != OLD_NAME and device and not answer.get("connected"):
                problem = "the fan controller is not reachable"
            elif not self.computer.run("systemctl", "is-active", "--quiet", *services[:2]):
                problem = "a service has ended"
            else:
                good += 1
                if good == 3:                  # not only for a moment
                    return None
                time.sleep(min(1.0, self.computer.wait / 20))
                continue
            good = 0
            time.sleep(min(0.5, self.computer.wait / 40))
        return problem

    def version_of(self, release: str) -> str:
        """The folder of a repeated installation has a number at its end."""
        with open(os.path.join(self.prefix, release, "fanctl", "__init__.py"),
                  encoding="utf-8") as handle:
            found = re.search(r'^__version__ = "([^"]+)"', handle.read(), re.M)
        return found.group(1) if found else ""

    def keep_version_1(self) -> None:
        """Its program stays where it is; only the unit has to be kept aside."""
        folder = os.path.join(self.prefix, OLD_NAME)
        self.make_folder(folder)
        with open(os.path.join(self.units, OLD_SERVICE), encoding="utf-8",
                  opener=settings.no_links) as handle:
            self.write(os.path.join(folder, OLD_SERVICE), handle.read())

    def change(self, before: str | None, target: str, device: bool) -> None:
        """From one version to another, and back again if that fails."""
        say(f"changing over from {self.title(before)} to {self.title(target)}")
        with undisturbed():
            problem = None
            try:
                self.stop(before)
                self.start(target)
                problem = self.prove(target, device)
            except (Failed, OSError) as exc:
                problem = str(exc)
            if problem is None:
                self.link("previous", before)
                return
            if before is None:
                raise Failed(f"{self.title(target)} is installed but does not work yet: {problem.rstrip('.')}. "
                             f"See: journalctl -u {CORE} -u {WEB} -n 50")
            warn(f"{self.title(target)} does not work: {problem}")
            say(f"returning to {self.title(before)}")
            try:
                self.stop(target)
                self.start(before)
                again = self.prove(before, False)
            except (Failed, OSError) as exc:
                again = str(exc)
        if again:
            raise Failed(f"{self.title(before)} was put back but does not work either: {again.rstrip('.')}. "
                         "The fans stay at a safe speed. See: journalctl -n 100")
        raise Failed(f"{self.title(before)} is at work again. The reason: {problem.rstrip('.')}. "
                     f"See: journalctl -u {CORE} -u {WEB} -n 100")

    def title(self, version: str | None) -> str:
        if version is None:
            return "nothing"
        return "version 1" if version == OLD_NAME else f"version {version.split('/')[-1]}"

    def tidy(self) -> None:
        """Keeps the version in use, the one before, and always version 1."""
        kept = {self.linked("current"), self.linked("previous")}
        for path in glob.glob(os.path.join(self.prefix, "releases", "*")):
            if f"releases/{os.path.basename(path)}" not in kept:
                shutil.rmtree(path)

    # -- the tasks --------------------------------------------------------

    def driver(self) -> bool:
        """Loads the kernel driver, now and after every start of the computer."""
        self.computer.run("modprobe", "corsair-cpro", quiet=True)
        names = set()
        for path in glob.glob(self.computer.path(sensors.HWMON_ROOT) + "/hwmon*/name"):
            try:
                with open(path, encoding="utf-8") as handle:
                    names.add(handle.read().strip())
            except OSError:
                continue
        if not names & set(sensors.CPRO_NAMES):
            return False
        os.makedirs(os.path.dirname(self.computer.path(MODULE)), mode=0o755, exist_ok=True)
        self.write(self.computer.path(MODULE), "corsair-cpro\n")
        return True

    def settle(self, args) -> None:
        """Account, settings and port."""
        if not self.computer.run("getent", "passwd", WEB_USER, quiet=True):
            say(f"creating the account {WEB_USER} for the page")
            if not self.computer.run("useradd", "--system", "--user-group", "--no-create-home",
                                     "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin",
                                     WEB_USER):
                raise Failed(f"The account {WEB_USER} could not be created.")
        self.make_folder(self.config_dir)
        words = ["--config-dir", self.config_dir]
        setup = [*words, "setup"]
        if args.two_wire:
            setup += ["--two-wire", args.two_wire]
        if command.main(setup):
            raise Failed("The settings could not be prepared.")
        if args.port is not None and command.main(
                [*words, "web", "--no-restart", "--quiet", "--port", str(args.port)]):
            raise Failed("The port could not be changed.")
        content, _problem = settings.SettingsFile(
            os.path.join(self.config_dir, settings.WEB_FILE), repair=False).load()
        port = settings.normalize_web(content)["port"]
        if port < settings.LOWEST_PORT:
            raise Failed(f"The page cannot use the port {port} any more, because it no longer runs "
                         f"as root. Start again with --port and a number from "
                         f"{settings.LOWEST_PORT}, for example --port 8899.")

    def install(self, args) -> None:
        before = self.present()
        say(f"installing version {__version__}; present: {self.title(before)}")
        if not self.computer.run("openssl", "version", quiet=True):
            raise Failed("openssl is missing. It makes the certificate of the encrypted address. "
                         "Install it with: apt install openssl")
        found = self.driver()
        # Asked before anything changes. A new version must not lose what the
        # present one has.
        device = self.reaches_device(before)
        had_liquidctl = before is not None and os.path.isdir(os.path.join(
            self.prefix, "" if before == OLD_NAME else before, "venv"))
        with_liquidctl = args.with_liquidctl or (had_liquidctl and not found)
        if not found:
            warn("The kernel driver has not found a Commander Pro."
                 + ("" if with_liquidctl else " The service keeps looking for it. The way without "
                    "the driver is added with --with-liquidctl."))
        release = self.add_release()
        try:
            if with_liquidctl:
                self.add_liquidctl(release)
            self.settle(args)
            self.check_forced(release)
            ready = self.check(release) == 0
            if before == OLD_NAME:
                self.keep_version_1()
        except BaseException:
            shutil.rmtree(os.path.join(self.prefix, release), ignore_errors=True)
            raise
        self.change(before, release, device or ready)
        self.tidy()
        self.report(before)

    def report(self, before: str | None) -> None:
        _status, answer = self.computer.ask(self.address(self.present()) + "/healthz")
        if answer.get("connected"):
            say(f"version {__version__} controls the fans")
        else:
            say(f"version {__version__} is at work")
            warn("The fan controller cannot be reached yet, so no fan is controlled.")
        content, _problem = settings.SettingsFile(
            os.path.join(self.config_dir, settings.WEB_FILE), repair=False).load()
        web = settings.normalize_web(content)
        print(f"\n  Page:      http://THIS-SERVER:{web['port']}/\n"
              f"  Log:       journalctl -u {CORE} -u {WEB} -f\n"
              "  Commands:  corsair-fanctl --help")
        end = time.monotonic() + min(15.0, self.computer.wait)
        while not answer.get("secure_port") and time.monotonic() < end:
            time.sleep(0.5)
            _status, answer = self.computer.ask(self.address(self.present()) + "/healthz")
        if answer.get("secure_port"):
            print(f"  Changes:   https://THIS-SERVER:{answer['secure_port']}/    encrypted; the "
                  "browser warns once")
        else:
            warn(f"The encrypted address does not work, so nothing can be changed on the page. "
                 f"See: journalctl -u {WEB}")
        if not web["key_hash"]:
            print("  Next:      corsair-fanctl key --new    creates the key for changes")
        if before:
            print("  Go back:   corsair-fanctl rollback")
        if before != OLD_NAME and self.has_version_1():
            print("  Version 1: corsair-fanctl rollback --version-1")

    def has_version_1(self) -> bool:
        return os.path.isfile(os.path.join(self.prefix, OLD_NAME, OLD_SERVICE))

    def rollback(self, version_1: bool = False) -> None:
        before, target = self.present(), self.linked("previous")
        if version_1:
            if before == OLD_NAME:
                raise Failed("Version 1 is already in use.")
            target = OLD_NAME if self.has_version_1() else None
        if before is None or target is None:
            raise Failed("There is no earlier version to return to.")
        # The settings of version 2 are used by every version 2; version 1 has
        # its own file, which was never changed.
        self.change(before, target, self.reaches_device(before))
        say(f"{self.title(target)} is at work")
        if target == OLD_NAME:
            print("  Its settings are those from before the update.\n  To version 2 again: "
                  f"{PREFIX}/{before}/install.sh --rollback")


@contextmanager
def undisturbed():
    """A lost connection or Ctrl-C must not end it halfway: the fans depend on it."""
    numbers = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    former = [signal.signal(number, signal.SIG_IGN) for number in numbers]
    try:
        yield
    finally:
        for number, handler in zip(numbers, former):
            signal.signal(number, handler)


@contextmanager
def alone(folder: str):
    """Only one installation at a time."""
    with open(os.path.join(folder, ".lock"), "a", encoding="utf-8",
              opener=settings.no_links) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Failed("Another installation is running.") from exc
        yield


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="install.sh", description="Installs or updates the "
                                     "fan control. The settings are kept.")
    parser.add_argument("--port", type=int, help="port of the page (8899, or the present one)")
    parser.add_argument("--two-wire", metavar="N[,N]",
                        help="these fans have no speed signal, so never report them as stopped")
    parser.add_argument("--with-liquidctl", action="store_true",
                        help="add the way without the kernel driver; loads packages from PyPI")
    parser.add_argument("--rollback", action="store_true", help="return to the version before")
    parser.add_argument("--version-1", action="store_true",
                        help="return to version 1, also after several updates")
    args = parser.parse_args(argv)

    os.umask(0o022)
    computer = Computer(os.environ.get("DESTDIR", ""), sys.executable,
                        float(os.environ.get("FANCTL_INSTALL_WAIT", "60")))
    source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    installation = Installation(computer, source)
    try:
        installation.make_folder(installation.prefix)
        with alone(installation.prefix):
            if args.rollback or args.version_1:
                installation.rollback(args.version_1)
            else:
                installation.install(args)
        return 0
    except (Failed, OSError) as problem:
        print(f"\nNot done. {problem}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
