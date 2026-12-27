"""The administration command on the server: `corsair-fanctl`.

    corsair-fanctl key --new              create the key for changes
    corsair-fanctl web --port 8899        port, address and names of the page
    corsair-fanctl check                  can the installed version run?
    corsair-fanctl sensors                all sensors that a fan can follow
    corsair-fanctl rollback               return to the version before
    corsair-fanctl rollback --version-1   return to version 1

These settings cannot be changed through the web page. They decide who can
reach the program, so they need access to the server itself.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import __version__, certificate, config, core, guard, settings

WEB_SERVICE = "corsair-fanctl-web.service"


class Problem(Exception):
    """Ends the command with a message."""


def web_file(folder: str) -> settings.SettingsFile:
    """web.json: written by root, readable for the web process, for nobody else."""
    _user, group = core.account(core.WEB_USER)
    return settings.SettingsFile(os.path.join(folder, settings.WEB_FILE), 0o640, group)


def load_web(folder: str) -> dict:
    """The present settings. Never replaces unreadable ones by standard values:
    the key and the allowed names would be gone."""
    content, problem = web_file(folder).load()
    if problem and content is None:
        raise Problem(problem)
    if problem:
        print(problem, file=sys.stderr)
    return settings.normalize_web(content)


def save_web(folder: str, web: dict) -> None:
    try:
        web_file(folder).save(web)
    except OSError as exc:
        raise Problem(f"The settings could not be saved, nothing was changed: {exc}") from exc


def key(args) -> None:
    web = load_web(args.config_dir)
    if not args.new:
        print("A key is set." if web["key_hash"] else
              "No key is set. Create one with: corsair-fanctl key --new")
        return
    fresh = guard.new_key()
    save_web(args.config_dir, dict(web, key_hash=guard.hash_key(fresh)))
    print("The new key for changes:\n\n    " + fresh + "\n\n"
          "It is shown only this once. Keep it in your password manager.\n"
          + ("The old key and all remembered devices are no longer valid."
             if web["key_hash"] else "Enter it on the page at the first change."))


def web(args) -> None:
    present = load_web(args.config_dir)
    changed = dict(present, allowed_names=list(present["allowed_names"]),
                   frame_ancestors=list(present["frame_ancestors"]))
    for name, port in (("port", args.port), ("tls_port", args.tls_port)):
        if port is not None:
            if not settings.LOWEST_PORT <= port <= 65535:
                raise Problem(f"The port must be between {settings.LOWEST_PORT} and 65535. "
                              "Lower ones are reserved for root.")
            changed[name] = port
    if changed["port"] == changed["tls_port"]:
        raise Problem("The page and its encrypted address need two different ports.")
    if args.bind is not None:
        changed["bind"] = args.bind
    for name in args.allow_name:
        if not settings.valid_name(name):
            raise Problem(f"This is not a host name: {name}")
        if name not in changed["allowed_names"]:
            changed["allowed_names"].append(name)
    changed["allowed_names"] = [name for name in changed["allowed_names"]
                                if name not in args.remove_name]
    if args.frame_ancestor is not None:
        changed["frame_ancestors"] = [item for item in args.frame_ancestor if item]
    if changed != present:
        save_web(args.config_dir, changed)
        if any(changed[name] != present[name] for name in ("port", "tls_port", "bind")):
            restart(args)
    if args.quiet:
        return
    shown = dict(changed, key_hash="set" if changed["key_hash"] else "not set")
    print(json.dumps(shown, indent=2))
    digits = certificate.fingerprint(args.state_dir)
    print("\nCertificate of the encrypted address (SHA-256):\n    "
          + (certificate.show(digits) if digits else "none yet; the service makes it at its start"))


def restart(args) -> None:
    if args.no_restart:
        return
    try:
        subprocess.run(["systemctl", "try-restart", WEB_SERVICE], check=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Problem(f"Saved, but the page could not be restarted: {exc}") from exc


def setup(args) -> None:
    """Used by the installer: create the files of version 2 that do not exist yet.

    The settings of version 1 are taken over and its file is left as it is.
    """
    folder = args.config_dir
    old = settings.SettingsFile(os.path.join(folder, settings.OLD_FILE), repair=False)
    content = None
    if os.path.lexists(old.path):
        content, problem = old.load()
        if content is None:
            raise Problem(problem or "The settings of version 1 could not be read.")

    core_file = settings.SettingsFile(os.path.join(folder, settings.CORE_FILE))
    target = web_file(folder)
    try:
        if not core_file.exists():
            core_file.save(config.from_version_1(content) if content else config.default_config())
            print("settings of version 1 taken over" if content else "standard settings created")
        if not target.exists():
            fresh, token = settings.web_from_version_1(content or {})
            if token:
                fresh["key_hash"] = guard.hash_key(token)
                print("the password of version 1 is now the key for changes")
            target.save(fresh)
    except OSError as exc:
        raise Problem(f"The settings could not be created: {exc}") from exc

    if args.two_wire:
        present, problem = settings.load_core(core_file.path)
        if problem:
            raise Problem(problem)
        for fan in present["fans"]:
            fan["two_wire"] = fan["two_wire"] or fan["index"] in args.two_wire
        core_file.save(config.normalize(present))
        print("marked as fans with two wires: " + ", ".join(map(str, args.two_wire)))


def fan_numbers(text: str) -> list[int]:
    try:
        numbers = sorted({int(part) for part in text.split(",")})
    except ValueError:
        numbers = []
    if not numbers or not all(1 <= number <= config.FAN_COUNT for number in numbers):
        raise argparse.ArgumentTypeError("fan numbers from 1 to 6, separated by commas")
    return numbers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="corsair-fanctl", formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config-dir", default=settings.DEFAULT_DIR, help=argparse.SUPPRESS)
    parser.add_argument("--state-dir", default=settings.WEB_STATE, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    item = commands.add_parser("key", help="the key for changes")
    item.add_argument("--new", action="store_true", help="create a new key and show it once")
    item.set_defaults(run=key)

    item = commands.add_parser("web", help="address, port and names of the page")
    item.add_argument("--port", type=int, help="for viewing")
    item.add_argument("--tls-port", type=int, help="encrypted, for changes")
    item.add_argument("--bind", help="listen on this address only; 0.0.0.0 for all")
    item.add_argument("--allow-name", action="append", default=[], metavar="NAME",
                      help="a further name under which the page may be opened")
    item.add_argument("--remove-name", action="append", default=[], metavar="NAME")
    item.add_argument("--frame-ancestor", action="append", metavar="URL",
                      help="only these sites may show the page in a frame; '' for no rule")
    item.add_argument("--no-restart", action="store_true")
    item.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    item.set_defaults(run=web)

    item = commands.add_parser("setup", help="used by the installer")
    item.add_argument("--two-wire", type=fan_numbers, default=[], metavar="N[,N]")
    item.set_defaults(run=setup)

    for name, option, text in (("check", "--check", "can the installed version run here?"),
                               ("sensors", "--list-sensors", "all sensors a fan can follow")):
        item = commands.add_parser(name, help=text)
        item.set_defaults(run=None, option=option)
    item = commands.add_parser("rollback", help="return to the version before")
    item.add_argument("--version-1", action="store_true",
                      help="return to version 1, also after several updates")
    item.set_defaults(run=None, option=None)

    args = parser.parse_args(argv)
    try:
        if args.run:
            args.run(args)
            return 0
        if args.option:
            return core.main([args.option, "--config",
                              os.path.join(args.config_dir, settings.CORE_FILE)])
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "install.sh")
        return subprocess.run([script, "--version-1" if args.version_1 else "--rollback"],
                              check=False).returncode
    except Problem as problem:
        print(problem, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
