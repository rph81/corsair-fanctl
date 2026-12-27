#!/bin/sh
#
# Installs or updates corsair-fanctl on Proxmox VE 8/9 (Debian 12/13).
#
#   ./install.sh                     install, or update and keep the settings
#   ./install.sh --port 9000         another port for the page
#   ./install.sh --two-wire 5        fan 5 has no speed signal (also 5,6)
#   ./install.sh --with-liquidctl    add the way without the kernel driver
#   ./install.sh --rollback          return to the version before
#   ./install.sh --version-1         return to version 1, also after several updates
#
# The work is done by fanctl/install.py.
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
python=${PYTHON:-/usr/bin/python3}

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

# DESTDIR: a test in another folder, without root.
[ -n "${DESTDIR:-}" ] || [ "$(id -u)" -eq 0 ] || fail "Please run it as root."
[ -x "$python" ] || fail "Python is missing: apt install python3"
"$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
  fail "Python 3.11 or newer is needed. This is $("$python" --version)."
command -v systemctl >/dev/null || fail "systemd is needed."

# -I: no module from the present folder or the environment may run as root.
exec "$python" -I "$here/bin/run" install "$@"
