#!/bin/sh
#
# Removes corsair-fanctl.
#
#   ./uninstall.sh            removes the program and its history
#   ./uninstall.sh --purge    removes the settings and the account as well
#
set -eu

root=${DESTDIR:-}
settings=$root/etc/corsair-fanctl
purge=0

say() { printf '==> %s\n' "$*"; }

case "${1:-}" in
  '') ;;
  --purge) purge=1 ;;
  *) sed -n '3,6p' "$0"; exit 2 ;;
esac
[ -n "$root" ] || [ "$(id -u)" -eq 0 ] || { echo "Please run it as root." >&2; exit 1; }

# When the service ends, it leaves every fan at the failsafe speed or above.
say "stopping the services"
for unit in corsair-fanctl-alert.path corsair-fanctl-web.service \
            corsair-fanctl-core.service corsair-fanctl.service; do
  [ ! -e "$root/etc/systemd/system/$unit" ] || systemctl disable --now "$unit"
done

say "removing the program"
for unit in corsair-fanctl-alert.path corsair-fanctl-alert.service corsair-fanctl-web.service \
            corsair-fanctl-core.service corsair-fanctl.service; do
  rm -f "$root/etc/systemd/system/$unit"
done
systemctl daemon-reload
rm -f "$root/usr/local/sbin/corsair-fanctl" "$root/etc/modules-load.d/corsair-cpro.conf"
rm -rf "$root/opt/corsair-fanctl" "$root/var/lib/corsair-fanctl" "$root/var/lib/corsair-fanctl-web"

if [ "$purge" -eq 1 ]; then
  say "removing the settings and the account"
  rm -rf "$settings"
  ! getent passwd fanctl-web >/dev/null || userdel fanctl-web
else
  say "the settings stay in $settings (--purge removes them)"
fi

echo
echo "Done. The fans stay at their present speed: the mainboard does not"
echo "control them. Check that this is enough for your computer."
