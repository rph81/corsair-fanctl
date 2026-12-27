"""The core: controls the fans. Runs as root and has no network.

    python3 -m fanctl.core                 the service
    python3 -m fanctl.core --release       leave the fans at a safe speed and end
    python3 -m fanctl.core --check         can this version run here?
    python3 -m fanctl.core --list-sensors  every sensor that a fan can follow
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading

from . import __version__, arcconf, backends, ipc, sensors, service, settings
from .controller import Controller, device_names, leave_safe

LOG = logging.getLogger("fanctl.core")

DEFAULT_CONFIG = os.path.join(settings.DEFAULT_DIR, settings.CORE_FILE)
DEFAULT_STATE = "/var/lib/corsair-fanctl"
DEFAULT_RUNTIME = "/run/corsair-fanctl"
WEB_USER = "fanctl-web"
RETRY_SECONDS = 5.0


def account(name: str) -> tuple[int | None, int | None]:
    """(user id, group id) of a system account, None where it does not exist."""
    import grp
    import pwd
    user = group = None
    try:
        user = pwd.getpwnam(name).pw_uid
    except KeyError:
        pass
    try:
        group = grp.getgrnam(name).gr_gid
    except KeyError:
        pass
    return user, group


def serve(args) -> int:
    done = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: done.set())

    LOG.info("starting version %s", __version__)
    controller = Controller(args.config, args.state_dir, args.runtime_dir, service.Notifier(),
                            quiet=args.quiet_seconds)
    controller.start()                     # the fans first, everything else later

    user, group = account(args.web_user) if args.web_user else (None, None)
    allowed = set(args.allow_uid) | ({user} if user is not None else set())
    server, problem = None, None
    while not done.is_set():
        if server is None:
            candidate = ipc.CoreServer(args.socket, ipc.Operations(controller), group, allowed)
            try:
                candidate.open()
                server = candidate
                LOG.info("the web page can connect")
            except OSError as exc:
                if str(exc) != problem:
                    problem = str(exc)
                    LOG.error("the web page cannot connect, the fans are controlled: %s", exc)
        done.wait(None if server else RETRY_SECONDS)

    LOG.info("stopping")
    if server is not None:
        server.close()
    controller.stop()
    return 0


def check(args) -> int:
    """0: ready. 2: ready, but the fan controller is not reachable at present.

    Reads only. It may run while another version controls the fans, therefore
    it does not open the USB device.
    """
    cfg, problem = settings.load_core(args.config)
    print(f"version: {__version__}, Python {sys.version.split()[0]}")
    print(f"settings: {problem or 'read'}")
    print(f"controlled fans: {', '.join(str(f['index']) for f in cfg['fans'] if f['enabled'])}")
    host = sensors.HostSensors()
    host.scan()
    print(f"temperatures of this computer: {len(host.read_all())}")
    if cfg["storage"]["enabled"]:
        path, detail = arcconf.resolve_command(cfg["storage"]["command"])
        print(f"drive controller: {path or detail}")
    device = backends.HwmonBackend()
    try:
        device.open()
    except backends.BackendError as exc:
        print(f"fan controller: not reachable through the kernel driver ({exc})")
        return 2
    connected = [str(f["index"]) for f in device.describe()["fans"] if f["connected"]]
    print(f"fan controller: found, fans on {', '.join(connected)}")
    return 0


def list_sensors(args) -> int:
    cfg, _problem = settings.load_core(args.config)
    found = []
    device = backends.HwmonBackend()
    try:
        device.open()
        found += sensors.device_sensors(device.describe(), device.read()["temps"])
    except backends.BackendError as exc:
        print(f"fan controller: {exc}")
    found += sensors.HostSensors(device_names(args.state_dir)).read()
    if cfg["storage"]["enabled"]:
        storage = arcconf.ArcconfSensors(cfg["storage"])
        storage.poll()
        found += storage.read()
        if storage.status()["error"]:
            print(f"drives: {storage.status()['error']}")
    for item in found:
        value = f"{item.value:.1f} °C" if item.value is not None else "no value"
        label = cfg["sensor_names"].get(item.id, item.label)
        print(f"{item.id:<34} {value:>9}  {item.kind:<10} {label}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fanctl.core", description="Fan control, core service.")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--state-dir", default=DEFAULT_STATE)
    parser.add_argument("--runtime-dir", default=DEFAULT_RUNTIME)
    parser.add_argument("--socket", default=ipc.DEFAULT_SOCKET)
    parser.add_argument("--web-user", default=WEB_USER,
                        help="account of the web process; its group gets access to the socket")
    parser.add_argument("--allow-uid", type=int, action="append", default=[],
                        help="a further user id that may use the socket (for development)")
    parser.add_argument("--hwmon-root", help="another folder than /sys/class/hwmon")
    parser.add_argument("--quiet-seconds", type=float, default=180.0,
                        help="no messages for this long after the start")
    parser.add_argument("--log-level", default="info",
                        choices=("debug", "info", "warning", "error"))
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--release", action="store_true",
                      help="leave the fans at a safe speed and end")
    task.add_argument("--check", action="store_true", help="check whether this version can run")
    task.add_argument("--list-sensors", action="store_true", help="print all sensors")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    if args.hwmon_root:
        backends.HWMON_ROOT = sensors.HWMON_ROOT = args.hwmon_root
    service.setup_logging("warning" if args.check or args.list_sensors else args.log_level)
    if args.release:
        return 1 if leave_safe(args.runtime_dir, args.config) else 0
    if args.check:
        return check(args)
    if args.list_sensors:
        return list_sensors(args)
    return serve(args)


if __name__ == "__main__":
    sys.exit(main())
