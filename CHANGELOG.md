# Changelog

All notable changes to this project are documented here.
This project follows [semantic versioning](https://semver.org/).

## [2.1.0]

### Added
- A manual speed can have **no limit**: it lasts until you press Curve, also across
  restarts and updates. A sensor that is too hot still has priority.

### Fixed
- Each fan has its own time for a manual speed. Before, choosing one changed the
  display on every card, and the choice was lost when the page was loaded again.

## [2.0.1]

### Fixed
- A long value such as 100 % no longer runs over the edge of the round middle of a
  dial.
- With a manual speed, the time of the return to the curve is on one line, so that a
  large monitor still shows the whole page.

## [2.0.0]

Version 2 keeps everything that version 1 could do and makes it fail safely. It
takes over all settings of version 1, and `corsair-fanctl rollback
--version-1` returns to version 1, also after later updates.

### Before you update
- **Changes need a key.** Create it with `corsair-fanctl key --new`. A token of
  version 1 becomes the key. Reading stays open for everybody at home. Scripts
  that change something must send the key.
- **Changes use a second, encrypted address**, `https://<host>:8900/`. The key is not
  accepted at the plain one, so nobody can read it on the network. The plain
  address stays for viewing and for Home Assistant. Each browser warns once about
  the certificate, because the server makes it itself.
- **Mark fans without a speed signal**, on the page or with `--two-wire 5` during
  the installation. Otherwise they are reported as stopped.
- The page answers only under the address and the name of the host. Allow further
  names with `corsair-fanctl web --allow-name`.
- The service is now `corsair-fanctl-core`, with `corsair-fanctl-web` for the
  page. Ports below 1024 are no longer possible.
- Removed: `POST /api/reconnect` and `POST /api/storage/refresh`, because both now
  happen by themselves. The key can no longer be part of an address (`?token=`).

### Cooling
- A missing sensor never slows a fan down. After 30 seconds the fan runs at the
  failsafe duty or faster, and there is an alarm.
- A 2-wire fan with its type set by hand stays under control when the kernel
  driver no longer finds it, for example after a power cut: liquidctl takes over.
  If that is not possible, an alarm names the fan.
- A stopped fan is noticed after 30 seconds (10 or 60, if you prefer). It gets
  full power to start again, and the other fans run faster.
- Limits for each kind of device, derived from what the device itself reports,
  instead of one temperature for everything.
- A sensor at its limit beats everything else: fixed speeds, fans that are off,
  manual speeds and the fan test, which is refused while something is hot.
- A fan at full speed stays there when its sensor fails.
- Fans that are controlled are never left slower than the failsafe duty, however
  the program ends.
- An unreadable answer of the drive controller is skipped and reported. The drive
  temperatures no longer end with it.
- Drives keep their names when another one fails or is added.
- The kernel driver is found under its real name.

### Reliability
- Two processes: the core without a network, and the page without rights. If the
  page fails, the fans do not notice.
- systemd starts the core again if the control loop hangs. `/healthz` answers
  "ok" only while the loop is really at work.
- A damaged settings file or a full disk no longer prevents the start: the last
  good copy is used, and the damaged file is kept.
- "Saved" appears only once the settings are on the disk.
- Updates are checked before and after the change, and return to the previous
  version by themselves.

### Alarms
- On the page, in the journal with the right severity, by e-mail, and in
  `/api/state` for Home Assistant. One message at the start and one at the end.
- A warning is sent when it lasts a minute, a serious fault at once.

### Page and API
- A page that has been open for a long time no longer overwrites newer settings.
  It asks when two devices have changed the same one.
- **A new page** with everything on it: every fan with its curve, the drives, the
  other temperatures and the history. Limits and alerts, colours and sensor names
  are in the settings. Black or white, dials and bars coloured by their value,
  one accent colour of your choice.
- It fits on a phone and fills a large monitor. Everything can be reached with
  the keyboard. Curve points can be added and removed with buttons.
- The history shows temperatures and fan power in two graphs on one time line, with
  twelve distinct colours for the lines.
- **Save** and **Discard** appear only while a lasting change is waiting.
- Manual speed on the page: turn the dial, for 30 minutes, 1 or 4 hours.
- The old default accent colour becomes the new blue. A colour you chose stays.
- The page no longer offers the device backend, the interval and the repetition of
  the speeds. They are still in the settings file.
- Requests are checked more strictly, idle connections are closed, and their
  number is limited. Address, port and key can be changed only on the server.
- New in `/api/state`: `api`, `alarms`, `limits`, `revision`, `saved`, `loop_age`, and for
  each fan `connected`, `stopped`, `two_wire`, `missing` and `until`. All fields
  of version 1 are still there. Serial numbers of drives need the key.
- Manual speed with an end, through `POST /api/fan/<n>/override`.
- History of seven days instead of seven hours. It is written in small additions,
  which spares the disk.

### Project
- The optional package liquidctl is pinned with checksums, and the tools of the
  build are pinned to commits.
- Tests for the page in a real browser and for the installer.

## [1.7.1]

### Changed
- **Python 3.11 is the minimum.** Proxmox VE 8 ships 3.11 and VE 9 ships
  3.13, and 3.9 is end-of-life: GitHub's current runners no longer provide
  it, which failed the test run before any test ran. The installer now checks
  for 3.11, and the test matrix is 3.11, 3.12 and 3.13 with fail-fast off, so
  one version cannot cancel the others.

## [1.7.0]

### Added
- `/api/state` now includes `nics`: each physical network interface on the
  host with its link speed and whether it is up, read from `/sys/class/net`.
  The Proxmox API has no link speeds, so this lets proxmox-rackdash scale its
  network dials to the host's real capacity, counting only connected NICs.

## [1.6.0]

### Added
- **Hover readout on the history chart.** A crosshair snaps to the nearest
  sample, every visible line gets a dot, and a readout lists each value at
  that moment, highest first. The line nearest the pointer is emphasised.
- **Drag to zoom.** Drag across the chart to zoom into that window, and again
  to go deeper. **Zoom out** steps back a level; double-click, **Reset zoom**
  or Esc return to the live view. The automatic refresh leaves a zoomed view
  alone, since it is a fixed stretch of the past.
- `/api/history` accepts `until`, so a zoomed chart fetches just its window
  and spends the point budget there, revealing recorded detail rather than
  stretching the points already on screen.

### Changed
- The chart canvas is only reallocated when its size changes, and hover
  repaints the canvas without rebuilding the legend, so tracking the pointer
  stays smooth and clicks on the legend are never swallowed mid-hover.

## [1.5.0]

### Added
- **Renameable sensors.** A new **Sensors** dialog lists every detected sensor
  with its live reading and lets you give it a name you will recognise. Names
  are applied server-side, so cards, pickers and the chart legend agree across
  browsers.
- **Any sensor can be graphed**, not just those a fan curve uses. Sensors in use
  by a fan are always plotted; anything else is opt-in from the same dialog.
  History already records every sensor, so a newly added one shows its full
  back-history immediately.

### Fixed
- A channel switched to **fixed** mode stopped updating its control temperature
  and vanished from the history chart, even with a sensor still selected. The
  sensor selection is a readout as well as a curve input; both now track in
  every mode.
- `sensor_names` is replaced rather than deep-merged by `PUT /api/config`.
  Merging made it impossible to remove a name, since an absent key was
  indistinguishable from one left alone.

### Added
- **Controller temperatures.** The SAS HBA's own sensors are now read from
  `arcconf getconfig <n> AD` and exposed as fan curve sources: `…:ctrl:asic`,
  `…:ctrl:inlet-ambient`, `…:ctrl:top`, `…:ctrl:bottom` and `…:ctrl:max`, with a
  fallback to a single `…:ctrl` on firmware that reports one headline value.
  They also show as chips above the drive table, with peak-since-power-on.

  The extra call is best-effort: firmware without sensor support, or an arcconf
  build that rejects the argument, leaves drive temperatures entirely unaffected.

  The controller serial number, world-wide name and SAS addresses are not
  parsed, so they cannot reach `/api/state`.

## [1.4.2]

### Changed
- Chart history is now saved every 5 minutes by default instead of every
  minute (`history.save_interval`). The whole file is rewritten on each save,
  which added up to several GB of SSD writes a day at 7 hours of retention;
  a graceful restart always saves the full buffer anyway. Existing configs
  keep their own value.

## [1.4.1]

### Added
- Chart history now survives a service restart. It is saved to
  `/var/lib/corsair-fanctl/history.json` once a minute and on shutdown, and
  restored at startup. `history.persist`, `history.file` (config file only)
  and `history.save_interval` control it.

### Changed
- Default history retention is now 7 hours (was 1 hour), so the chart's
  6-hour range is actually usable. Existing configs keep their own value;
  raise it under **Settings → History retained**.

## [1.4.0]

### Added
- The History chart legend is now a set of toggles: click a series to hide or
  show it, shift-click to see it on its own, and **Show all** to bring
  everything back. The selection is remembered per browser.

## [1.3.0]

### Fixed
- The hwmon backend refused to open when nothing was on fan channel 1: it
  checked only `pwm1`, which the kernel driver does not create for an empty
  channel, so the device never connected and every fan sat at the failsafe
  duty. It now checks whichever `pwmN` attributes exist.
- Emergency detection used the channel's mixed temperature, so with
  `mix: "min"` or `"avg"` one hot drive next to a cool one never tripped it.
  Any single sensor over the emergency temperature now triggers it.
- A config file that could not be parsed made the daemon crash-loop under
  systemd with the fans unmanaged. It is now moved aside as
  `config.json.corrupt-<time>`, the daemon starts on defaults, and the UI
  shows a banner explaining what happened.
- The daemon exited when the web UI port could not be bound. Fan control now
  starts first and the bind is retried every 5 s; on Linux the socket uses
  `IP_FREEBIND` so an address that is not configured yet binds anyway.

### Changed
- `failsafe_duty` is now clamped to 20-100 and `emergency_duty` to 50-100,
  and emergency can never be lower than failsafe. Both are the duties used
  when something has already gone wrong, so 0 was never a safe value.
- `POST` and `PUT` requests must carry `Content-Type: application/json`, and
  requests with an `Origin` from another site are refused with 403. Without
  this, any web page open in a browser on the same LAN could turn the fans
  off through the unauthenticated API. `curl` examples in the README now
  include the header.

## [1.2.0]

### Added
- Dark, light and system themes, selectable in **Settings**.
- Accent colour: eight presets plus a full colour picker, and up to ten saved
  favourites. Changes apply instantly and persist server-side.
- Support for **2-wire DC fans** through a per-channel **Fan type** override.
  These fans have no tachometer wire, so the controller often reports the
  channel as empty and never reports RPM.
- `install.sh --port` now applies to an existing config, not just a new one.

### Changed
- Default port is now **8899** (was 8377). Existing installations keep their
  configured port; an upgrade never moves it.

### Fixed
- Forcing a fan mode was silently discarded when the `corsair-cpro` kernel
  driver was bound: liquidctl only logs a warning in that case. The daemon now
  switches to direct USB access whenever a channel is forced.

## [1.1.0]

### Added
- **Storage panel**: drive temperatures from Adaptec/Microsemi controllers via
  `arcconf`, usable as fan curve sources and keyed on physical slot rather than
  `/dev/sdX`, which is not stable across reboots.
- `arcconf` binary auto-discovery across the usual install directories, since
  systemd gives services a minimal `PATH`.
- Running version reported in `/api/state` and shown in the web UI header.

### Changed
- `PUT /api/config` now **merges** rather than replacing wholesale. A partial
  request previously reset every fan curve to defaults.

### Fixed
- `install.sh` used `systemctl enable --now`, which does not restart an already
  running service — upgrades copied new files but kept running the old code.
- The systemd unit no longer waits on `network-online.target`. Fan control
  should not be gated on networking.

## [1.0.0]

Initial release: six-channel fan curve control for the Corsair Commander Pro,
hwmon and liquidctl backends, software-evaluated curves against any host
temperature sensor, failsafe and emergency handling, and a web UI.
