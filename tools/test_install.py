"""The installer, the units and the pinned files. No root and no systemd needed.

`fakesystem.py` takes the place of systemd and really starts the services with
the command lines of the unit files.
"""

from __future__ import annotations

import glob
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager

from testkit import FIXTURES, ROOT, check, wait_until  # noqa: E402
import fakesystem  # noqa: E402
from machine import Machine  # noqa: E402

from fanctl import __version__, install  # noqa: E402

OLD_SETTINGS = {"http": {"bind": "127.0.0.1", "port": 0}, "sensor_names": {"cpro:temp1": "Intake"},
                "fans": [{"index": 1, "name": "Front", "sensors": ["cpro:temp1"],
                          "curve": [[25, 31], [66, 100]]}]}


def put(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def get(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def free_port() -> int:
    """A free port whose neighbour is free too: the encrypted address uses the next one.

    The system hands out ports in a row, so two tests at the same time would meet. These
    are even, by chance, and below the range from which the system takes its own.
    """
    while True:
        port = random.randrange(20000, 32000, 2)
        try:
            with socket.socket() as one, socket.socket() as two:
                one.bind(("127.0.0.1", port))
                two.bind(("127.0.0.1", port + 1))
            return port
        except OSError:
            continue


class Server:
    """A server below a folder of its own."""

    def __init__(self, device: bool = True):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="fi-", dir=os.environ.get("TMPDIR")))
        self.port = free_port()
        self.machine = Machine(self.path("/sys/class"), name="corsaircpro" if device else "other")
        self.source = self.path("/download")
        os.makedirs(self.source)
        for item in install.CONTENT:
            place = os.path.join(ROOT, item)
            if os.path.isdir(place):
                shutil.copytree(place, os.path.join(self.source, item),
                                ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy(place, self.source)
        self.socket = tempfile.mkdtemp(prefix="fs-", dir="/tmp") + "/s"
        commands = fakesystem.make_commands(self.path("/fake-commands"))
        place = self.path("")
        core = ["--config", f"{place}/etc/corsair-fanctl/core.json", "--state-dir",
                f"{place}/var/lib/corsair-fanctl", "--runtime-dir", f"{place}/run/corsair-fanctl",
                "--hwmon-root", self.machine.root, "--socket", self.socket]
        self.environment = {
            **os.environ, "DESTDIR": place, "PYTHON": sys.executable, "FANCTL_INSTALL_WAIT": "12",
            "PATH": commands + os.pathsep + os.environ["PATH"], "FAKE_EXTRA": json.dumps({
                install.CORE: core + ["--web-user", "", "--allow-uid", str(os.getuid())],
                install.WEB: ["--config", f"{place}/etc/corsair-fanctl/web.json", "--state-dir",
                              f"{place}/var/lib/corsair-fanctl-web", "--socket", self.socket]})}
        # systemd makes these from StateDirectory and RuntimeDirectory.
        for folder in ("/var/lib/corsair-fanctl", "/var/lib/corsair-fanctl-web",
                       "/run/corsair-fanctl", "/etc/systemd/system"):
            os.makedirs(self.path(folder), exist_ok=True)

    def path(self, name: str) -> str:
        return self.root + name

    def run(self, *options: str, script: str | None = None) -> tuple[int, str]:
        done = subprocess.run([script or self.source + "/install.sh", *options], text=True,
                              env=self.environment, capture_output=True, timeout=90, check=False)
        return done.returncode, done.stdout + done.stderr

    def version(self, text: str) -> None:
        """The download contains another version."""
        path = self.source + "/fanctl/__init__.py"
        put(path, re.sub(r'__version__ = "[^"]+"', f'__version__ = "{text}"', get(path)))

    def add_version_1(self) -> None:
        put(self.path("/etc/corsair-fanctl/config.json"),
            json.dumps({**OLD_SETTINGS, "http": {"bind": "127.0.0.1", "port": self.port}}))
        put(self.path("/opt/corsair-fanctl/fanctl/__init__.py"), "")
        shutil.copy(os.path.join(FIXTURES, "version-1.py"),
                    self.path("/opt/corsair-fanctl/fanctl/__main__.py"))
        put(self.path("/etc/systemd/system/corsair-fanctl.service"), get(
            os.path.join(FIXTURES, "version-1.service")).replace("__PYTHON__", sys.executable))
        subprocess.run([self.path("/fake-commands/systemctl"), "enable", "--now",
                        install.OLD_SERVICE], env=self.environment, check=True)
        wait_until(lambda: self.answer() == "1.7.1")

    def answer(self) -> str | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=3) as page:
                return json.load(page)["version"]
        except (OSError, ValueError):
            return None

    def link(self, name: str) -> str | None:
        path = self.path(f"/opt/corsair-fanctl/{name}")
        return os.readlink(path) if os.path.islink(path) else None

    def releases(self) -> list[str]:
        return sorted(os.listdir(self.path("/opt/corsair-fanctl/releases")))

    def units(self) -> list[str]:
        return sorted(os.path.basename(path)
                      for path in glob.glob(self.path("/etc/systemd/system/corsair*")))

    def close(self) -> None:
        subprocess.run([self.path("/fake-commands/systemctl"), "stop", *[
            name for name in self.units() if name.endswith(".service")]],
            env=self.environment, check=False)
        shutil.rmtree(os.path.dirname(self.socket), ignore_errors=True)
        shutil.rmtree(self.root, ignore_errors=True)


@contextmanager
def server(**options):
    computer = Server(**options)
    try:
        yield computer
    finally:
        computer.close()


def test_install_and_update() -> None:
    print("a new installation, an update and the way back (F+6)")
    with server() as computer:
        status, text = computer.run("--port", str(computer.port), "--two-wire", "3")
        check("installed", status, 0)
        if status:
            print(text)
        check("the page answers with this version", computer.answer(), __version__)
        check("the page was told how to get a key", "key --new" in text)
        check("the two-wire fan is marked", [fan["index"] for fan in json.loads(get(
            computer.path("/etc/corsair-fanctl/core.json")))["fans"] if fan["two_wire"]], [3])
        check("four units", len(computer.units()), 4)
        check("an account without a shell was made",
              "--system" in get(computer.path("/fake-accounts")))
        check("the driver is loaded at every start", get(
            computer.path("/etc/modules-load.d/corsair-cpro.conf")), "corsair-cpro\n")
        check("the command is a link into the release", os.readlink(
            computer.path("/usr/local/sbin/corsair-fanctl")),
            "/opt/corsair-fanctl/current/bin/corsair-fanctl")

        computer.version("2.0.9")
        before = get(computer.path("/etc/corsair-fanctl/web.json"))
        status, text = computer.run()
        check("updated", (status, computer.answer()), (0, "2.0.9"))
        check("port and settings are kept",
              get(computer.path("/etc/corsair-fanctl/web.json")), before)
        check("the version before is kept", computer.releases(), sorted([__version__, "2.0.9"]))

        computer.version("99.0.0")
        put(computer.source + "/fanctl/core.py", "raise SystemExit('broken')\n")
        status, text = computer.run()
        check("a version that does not even start is refused", status, 1)
        check("and nothing was touched", (computer.answer(), computer.link("current"),
              computer.releases()), ("2.0.9", "releases/2.0.9", sorted([__version__, "2.0.9"])))

        shutil.copy(ROOT + "/fanctl/core.py", computer.source + "/fanctl/core.py")
        put(computer.source + "/fanctl/web.py", "raise SystemExit('broken')\n")
        status, text = computer.run()
        check("a version without a page is taken back", (status, computer.answer()), (1, "2.0.9"))
        check("the message says so", "is at work again" in text)
        check("the links are right", (computer.link("current"), computer.link("previous")),
              ("releases/2.0.9", f"releases/{__version__}"))

        status, text = computer.run("--rollback", script=computer.path(
            "/opt/corsair-fanctl/current/install.sh"))
        check("back with one command", (status, computer.answer()), (0, __version__))
        shutil.copy(ROOT + "/fanctl/web.py", computer.source + "/fanctl/web.py")
        status, text = computer.run()
        check("a third version replaces the oldest", (status, computer.answer(),
              computer.releases()), (0, "99.0.0", sorted([__version__, "99.0.0"])))
        status, text = computer.run()
        check("the same version can be installed again", (status, computer.link("current"),
              computer.link("previous")), (0, "releases/99.0.0-2", "releases/99.0.0"))


def test_update_from_version_1() -> None:
    print("from version 1 to version 2 and back (F+6)")
    with server() as computer:
        computer.add_version_1()
        old = get(computer.path("/etc/corsair-fanctl/config.json"))
        unit = get(computer.path("/etc/systemd/system/corsair-fanctl.service"))
        check("version 1 runs", computer.answer(), "1.7.1")

        put(computer.source + "/fanctl/web.py", "raise SystemExit('broken')\n")
        status, _text = computer.run()
        check("a failed update returns to version 1", (status, computer.answer()), (1, "1.7.1"))
        check("with its unit only", (computer.units(), get(computer.path(
            "/etc/systemd/system/corsair-fanctl.service"))), (["corsair-fanctl.service"], unit))

        shutil.copy(ROOT + "/fanctl/web.py", computer.source + "/fanctl/web.py")
        status, text = computer.run()
        check("updated on the same port", (status, computer.answer()), (0, __version__))
        if status:
            print(text)
        fan = json.loads(get(computer.path("/etc/corsair-fanctl/core.json")))["fans"][0]
        check("curve and name are taken over", (fan["name"], fan["curve"]),
              ("Front", [[25.0, 31.0], [66.0, 100.0]]))
        check("the settings of version 1 are untouched",
              get(computer.path("/etc/corsair-fanctl/config.json")), old)
        check("version 1 no longer starts by itself", os.path.exists(
            computer.path("/fake-systemd/corsair-fanctl.service.enabled")), False)

        inside = computer.path("/opt/corsair-fanctl/current/install.sh")
        status, text = computer.run("--rollback", script=inside)
        check("back to version 1", (status, computer.answer(), computer.units()),
              (0, "1.7.1", ["corsair-fanctl.service"]))
        check("it starts by itself again", os.path.exists(
            computer.path("/fake-systemd/corsair-fanctl.service.enabled")))
        status, text = computer.run("--rollback", script=computer.path(
            f"/opt/corsair-fanctl/releases/{__version__}/install.sh"))
        check("and forward again", (status, computer.answer()), (0, __version__))

        # The way back to version 1 does not end with the next update.
        check("a second update", computer.run()[0], 0)
        status, text = computer.run("--version-1", script=inside)
        check("version 1 is still there", (status, computer.answer(), computer.units()),
              (0, "1.7.1", ["corsair-fanctl.service"]))
        check("its settings too", get(computer.path("/etc/corsair-fanctl/config.json")), old)
        check("updated again", (computer.run()[0], computer.answer()), (0, __version__))

        done = subprocess.run([ROOT + "/uninstall.sh"], env=computer.environment,
                              capture_output=True, text=True, check=False)
        check("uninstalled", (done.returncode, computer.units(), computer.answer()), (0, [], None))
        check("the settings stay", os.path.exists(computer.path("/etc/corsair-fanctl/core.json")))
        subprocess.run([ROOT + "/uninstall.sh", "--purge"], env=computer.environment,
                       capture_output=True, check=False)
        check("until they are purged", os.path.exists(computer.path("/etc/corsair-fanctl")), False)
        check("the fans were left at a safe speed",
              min(computer.machine.duty(number) for number in (1, 2, 3)) >= 79)


def test_update_must_not_lose_the_device() -> None:
    print("an update that no longer reaches the fan controller is taken back (F+6)")
    with server() as computer:
        computer.add_version_1()                     # reaches it, in a way of its own
        shutil.rmtree(computer.machine.device)
        status, text = computer.run()
        check("version 1 is back", (status, computer.answer()), (1, "1.7.1"))
        check("the reason is named", "fan controller is not reachable" in text)


def test_update_must_be_able_to_set_the_speed() -> None:
    print("an update that finds the device but cannot set a speed is taken back (F+6)")
    if os.geteuid() == 0:
        print("  skip root can write to every file, so this cannot be simulated")
        return
    with server() as computer:
        computer.add_version_1()
        for path in glob.glob(computer.machine.device + "/pwm*"):
            os.chmod(path, 0o444)
        status, text = computer.run()
        check("version 1 is back", (status, computer.answer()), (1, "1.7.1"))
        check("the reason is named", "fan controller is not reachable" in text)


def test_installer_and_links() -> None:
    print("the installer does not follow links and refuses open folders")
    with server() as computer:
        installation = install.Installation(install.Computer(computer.root, sys.executable),
                                            computer.source)
        release = installation.add_release()
        folder = os.path.join(installation.prefix, release)
        check("the download's rights do not matter", {oct(os.stat(path).st_mode & 0o777)
              for path in (folder, folder + "/fanctl", folder + "/install.sh")}, {"0o755"})
        victim = computer.path("/victim")
        put(victim, "untouched")
        os.chmod(victim, 0o600)
        for name in ("/etc/systemd/system/corsair-fanctl-core.service",
                     "/usr/local/sbin/corsair-fanctl", "/etc/modules-load.d/corsair-cpro.conf"):
            os.makedirs(os.path.dirname(computer.path(name)), exist_ok=True)
            os.symlink(victim, computer.path(name))
        installation.driver()
        installation.computer.run = lambda *_words, **_options: True
        installation.start(release)
        check("a link in the place of a file is replaced, not followed",
              (get(victim), oct(os.stat(victim).st_mode & 0o777)), ("untouched", "0o600"))
        check("the unit is a file", os.path.islink(
            computer.path("/etc/systemd/system/corsair-fanctl-core.service")), False)

        os.unlink(computer.source + "/README.md")
        os.symlink(victim, computer.source + "/README.md")
        try:
            installation._copy(computer.source, computer.path("/copy"))
            check("a link in the download is refused", False)
        except OSError:
            check("a link in the download is refused")

        # As root, a folder that others can write to is refused.
        open_folder = computer.path("/open")
        os.makedirs(open_folder)
        os.chmod(open_folder, 0o777)
        real = os.geteuid
        os.geteuid = lambda: 0
        try:
            installation.make_folder(open_folder)
            check("an open folder is refused", False)
        except install.Failed:
            check("an open folder is refused")
        finally:
            os.geteuid = real


def test_no_module_from_the_present_folder() -> None:
    print("nothing from the folder of the caller runs as root")
    with server() as computer:
        planted, marker = computer.path("/planted"), computer.path("/marker")
        for name in ("liquidctl", "pip", "venv", "json", "ensurepip", "runpy", "importlib",
                     "argparse", "crcmod", "docopt", "smbus", "fanctl", "sitecustomize"):
            put(f"{planted}/{name}.py", f"open({marker!r}, 'a').write({name!r} + ' ')\n")
        # The caller is in this folder, and the environment names it as well.
        # Without an index, pip cannot load anything from the network.
        computer.environment.update(PYTHONPATH=planted, PIP_NO_INDEX="1")
        os.environ.update(PYTHONPATH=planted, PIP_NO_INDEX="1")
        os.chdir(planted)

        subprocess.run([sys.executable, "-c", "import json"], check=False, capture_output=True)
        check("the trap works", os.path.exists(marker))
        os.unlink(marker)

        class Recorder(install.Computer):
            calls: list = []

            def run(self, *words, quiet=False):
                self.calls.append(words)
                done = super().run(*words, quiet=True)
                # The packages of the distribution may be missing here.
                return done or words[1:3] == ("-I", "-c")

        installation = install.Installation(Recorder(computer.root, sys.executable),
                                            computer.source)
        release = installation.add_release()
        # Debian delivers it separately, in python3-venv.
        if subprocess.run([sys.executable, "-I", "-c", "import ensurepip"], check=False,
                          capture_output=True).returncode:
            print("  skip the part with pip: python3-venv is not installed here")
            return
        try:
            installation.add_liquidctl(release)
            check("pip had nothing to install from", False)
        except install.Failed as problem:
            check("it came as far as pip", ("could not be installed" in str(problem), any(
                "pip" in words for words in Recorder.calls)), (True, True))
        inside = os.path.join(installation.prefix, release, "venv", "bin", "python")
        Recorder.calls.clear()
        installation.computer.run(inside, "-I", "-c", "import liquidctl.driver")
        check("liquidctl, pip and venv", os.path.exists(marker), False)

        # -I must not hide the packages of the distribution from the environment.
        paths = [json.loads(subprocess.run(
            [python, "-I", "-c", "import json, sys; print(json.dumps(sys.path))"], text=True,
            capture_output=True, check=True).stdout) for python in (sys.executable, inside)]
        packages = [path for path in paths[0] if path.endswith("-packages")]
        check("the packages of the distribution are found",
              bool(packages) and set(packages) <= set(paths[1]))

        status, _text = computer.run("--port", str(computer.port))
        check("installed from there", (status, computer.answer()), (0, __version__))
        done = subprocess.run([sys.executable, "-I", computer.path(
            "/opt/corsair-fanctl/current/bin/corsair-fanctl"), "--version"], text=True,
            env=computer.environment, capture_output=True, check=False)
        check("the command", done.stdout.strip(), __version__)
        check("nothing was loaded from that folder", os.path.exists(marker), False)
        os.chdir("/")


def test_every_python_is_isolated() -> None:
    print("every call of Python by root has -I")
    source = get(ROOT + "/fanctl/install.py")
    calls = re.findall(r"run\((?:python|inside), ([^,]+),", source)
    check("in the installer", (len(calls), set(calls)), (4, {'"-I"'}))
    lines = [line for line in get(ROOT + "/install.sh").splitlines()
             if re.search(r'"\$python" -(?!-version)', line)]
    check("in install.sh", bool(lines) and all('"$python" -I ' in line for line in lines))
    for path in sorted(glob.glob(ROOT + "/systemd/*.service")):
        commands = re.findall(r"^Exec\w+=(.*)", get(path), re.M)
        check(os.path.basename(path), bool(commands) and all(re.fullmatch(
            r"__PYTHON__ -I /opt/corsair-fanctl/current/bin/run \w+( --release)?", line)
            for line in commands))
    for path in sorted(glob.glob(ROOT + "/bin/*")):
        check("bin/" + os.path.basename(path), get(path).splitlines()[0], "#!/usr/bin/python3 -I")


def test_low_port_is_explained() -> None:
    print("the page no longer runs as root, so it needs a port from 1024")
    with server() as computer:
        put(computer.path("/etc/corsair-fanctl/config.json"),
            json.dumps({"http": {"bind": "0.0.0.0", "port": 80}}))
        status, text = computer.run()
        check("refused before anything is stopped", (status, "--port 8899" in text,
              computer.units()), (1, True, []))


def test_without_a_device() -> None:
    print("without a fan controller it is installed and keeps looking")
    with server(device=False) as computer:
        status, text = computer.run("--port", str(computer.port))
        check("installed", (status, computer.answer()), (0, __version__))
        check("with a clear word about it", "has not found a Commander Pro" in text)


def unit(name: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in get(os.path.join(ROOT, "systemd", name)).splitlines():
        key, mark, value = line.partition("=")
        if mark and not line.startswith("#"):
            found.setdefault(key, []).append(value)
    return found


def test_units() -> None:
    print("the services have the rights that they need, and no others")
    core, web, mail = unit(install.CORE), unit(install.WEB), unit("corsair-fanctl-alert.service")
    check("the core has no network", core["PrivateNetwork"], ["yes"])
    check("the core is watched and never given up",
          (core["Type"], core["WatchdogSec"], core["Restart"], core["StartLimitIntervalSec"]),
          (["notify"], ["30"], ["always"], ["0"]))
    check("the fans are left safely, however it ends", "--release" in core["ExecStopPost"][0])
    for name in ("ProtectKernelTunables", "PrivateDevices", "ProtectClock"):
        check(f"{name} would stop the fan control", name in core, False)
    check("the page has its own account and no rights",
          (web["User"], web["CapabilityBoundingSet"], web["ProtectSystem"]),
          (["fanctl-web"], [""], ["strict"]))
    check("the page can write only its own folder", (web["StateDirectory"],
          "ReadWritePaths" in web), (["corsair-fanctl-web"], False))
    check("mail can be handed over", "NoNewPrivileges" in mail, False)
    check("the mail service watches the right folder", unit(install.MAIL)["DirectoryNotEmpty"],
          ["/var/lib/corsair-fanctl/outbox"])


def test_everything_is_pinned() -> None:
    print("tools from elsewhere are pinned (F+7, F+8)")
    lines = [line for line in get(ROOT + "/requirements-liquidctl.txt").replace(
        "\\\n", " ").splitlines() if line and not line.startswith("#")]
    check("every package has a version and a checksum", all(re.fullmatch(
        r"[a-z]+==[\d.]+(\s+--hash=sha256:[0-9a-f]{64})+", line) for line in lines))
    check("liquidctl is one of them", any(line.startswith("liquidctl==") for line in lines))
    source = get(ROOT + "/fanctl/install.py")
    check("and only these files are accepted",
          all(word in source for word in ("--require-hashes", "--no-deps", "--only-binary")))
    actions = re.findall(r"uses:\s*(\S+)", "".join(
        get(path) for path in glob.glob(ROOT + "/.github/workflows/*.yml")))
    check("every build step is pinned to a commit", bool(actions) and all(
        re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action) for action in actions))
