# Corsair Fan Control for Proxmox

[![tests](https://github.com/rph81/corsair-fanctl/actions/workflows/test.yml/badge.svg)](https://github.com/rph81/corsair-fanctl/actions/workflows/test.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python: 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

*Package and service name: `corsair-fanctl`*

Fan control for the **Corsair Commander Pro**, with temperature curves and a web
page, built to run on a Proxmox VE host. It does what iCUE does for fans, and
only for fans. There is no lighting support and none is planned.

It can drive fans from **drive temperatures behind an Adaptec / Microsemi
SmartHBA or SmartRAID controller** (read with `arcconf`). Linux does not see
these drives as temperature sensors, so other fan tools cannot follow them.
Developed with an HP Microsemi/Adaptec SmartHBA 2100-4i4e.

![the main page: every fan with its dial and curve, below them the drives, the other temperatures and the history](docs/screenshot.png)

- Six channels, each following a **curve**, at a **fixed** speed or **off**.
- A curve can follow any temperature of the host: the probes of the Commander
  Pro, processor, NVMe drives, drives behind the controller, the controller
  itself, and everything else below `/sys/class/hwmon`. Several at once, too.
- Hysteresis, separate ramps up and down and a start-up push, so that fans
  settle instead of hunting.
- **Built to fail safely**: a missing sensor never slows a fan down, a stopped
  fan is noticed and the others help out, every kind of device has its own
  temperature limit, and a hang restarts the program.
- Alarms on the page, in the journal, by e-mail and for Home Assistant.
- Everybody at home can look; changing something needs a key.
- One page for the computer and the phone, in black or white. Dials and bars show
  their value by colour; the accent colour is your choice.
- No Python packages, no agent inside your VMs, no cloud account.

**Coming from version 1?** Read [Update](#update) first. Version 1 is
[archived](#version-1).

## Requirements

- Proxmox VE 8 or 9, or another Debian 12/13 with systemd. The kernel driver
  `corsair-cpro` is part of both.
- Python 3.11 or newer, from the distribution. Nothing else.
- The Commander Pro connected by USB.

## Install

On the host itself, as root:

```bash
git clone https://github.com/rph81/corsair-fanctl && cd corsair-fanctl
./install.sh
corsair-fanctl key --new
```

The last command creates the **key for changes** and shows it once. Keep it in
your password manager. Then open `http://<address of the host>:8899/`. Changes are
made on the encrypted page, `https://<address of the host>:8900/`, see
[below](#the-key-and-the-network).

Options:

| Option | Meaning |
|---|---|
| `--port 9000` | another port for the page, from 1024 |
| `--two-wire 5` or `5,6` | these fans have no speed signal |
| `--with-liquidctl` | add the way without the kernel driver, see [below](#the-two-ways-to-the-device) |
| `--rollback` | return to the version before |
| `--version-1` | return to version 1, also after several updates |

Instead of `git clone` you can use the archive of a
[release](https://github.com/rph81/corsair-fanctl/releases). Its checksum is
published beside it: `sha256sum -c corsair-fanctl-<version>.tar.gz.sha256`.

### First steps

**At first every fan runs at 80 %**, because none has a temperature to follow
yet. For each fan that you use:

1. Press **Find this fan** on its card to see which one it is. It runs at full speed for five seconds. The page asks for the key once.
2. Give it a name under **More settings**, and choose what it follows with
   **+ Sensor**.
3. Shape the curve and press **Save**, which appears after a change.

Then mark every 2-wire fan under **Settings**, and press **Send a test**
there to see whether e-mail arrives.

### The page

| | |
|---|---|
| **Main page** | everything at a glance. Each fan has a card: drag the points of its curve, or select one and use the arrow keys. **Manual** lets you turn the dial for 30 minutes, 1 or 4 hours, or without a limit; each fan has its own time. Below are the drives (press one for model, serial number, slot, limit, hours and state), the other temperatures, and the history from 15 minutes to 7 days. Point at a graph to read all values, drag across it to enlarge a part, press a name to hide its line. |
| **Settings** | limits and alerts, black or white, colours, access, 2-wire fans, the safe speed, outputs without a fan, and a name for each sensor |

On a large monitor everything is enlarged and fits side by side. On a phone the
cards are one below the other.

## Update

```bash
cd corsair-fanctl && git pull && ./install.sh
```

Settings, port and key are kept. The new version is put beside the present one
and checked while the present one still controls the fans. Then the services
change over. If the new version does not control the fans within a minute, or no
longer reaches a fan controller that the present one does reach, **the installer
returns to the present version by itself** and says why. During the change, which
takes a few seconds, the fans run at the failsafe speed or above.

To go back later:

```bash
corsair-fanctl rollback
```

The version in use and the one before are kept in `/opt/corsair-fanctl/releases`.
Version 1 is kept as well, however many updates follow:
`corsair-fanctl rollback --version-1` returns to it.

### From version 1

The same `./install.sh`. Curves, names, sensors and colours are taken over.
`config.json` and the program of version 1 are not touched, so that
`corsair-fanctl rollback` also returns to version 1, with the settings from
before the update. What is different:

- **Changes need a key.** If version 1 had a token, it is the key now. Otherwise
  create one with `corsair-fanctl key --new`. Reading stays open.
- Scripts that change something must send the key, see [HTTP API](#http-api).
- The page answers only under the address of the host and its own name. For
  another name, for example of a reverse proxy, use
  `corsair-fanctl web --allow-name fans.example.org`.
- One emergency temperature for everything is replaced by a limit for each kind
  of device.
- A fan without a speed signal must be marked, or it is reported as stopped.
- The service has a new name: `corsair-fanctl-core`, with `corsair-fanctl-web`
  for the page. A port below 1024 is no longer possible.

### Version 1

Version 1 is no longer developed, and nothing of it is deleted. Its last state is the
[release 1.7.1](https://github.com/rph81/corsair-fanctl/releases/tag/v1.7.1) and the
branch [`v1`](https://github.com/rph81/corsair-fanctl/tree/v1). All earlier releases
stay available too. This was its page: [picture](docs/version-1.png).

### Remove

`./uninstall.sh` removes the program and its history, `./uninstall.sh --purge` the
settings as well.

## How the fans are controlled

Every two seconds, for each fan:

1. Combine the chosen sensors: the **hottest**, the average or the coolest.
2. **Hysteresis**: ignore changes smaller than this (1.5 °C).
3. Read the duty from the curve. It is flat before the first and after the last
   point.
4. Stay between **min** and **max duty**. With **stop below**, stop the fan when it
   is cool enough.
5. **Ramp**: by default 25 % per second up and 3 % down.
6. A fan that starts gets the **spin-up duty** first.

### When something is wrong

These rules are above every curve, every fixed speed, every manual speed and the
fan test.

| What happens | What the program does |
|---|---|
| A sensor reaches the **message** limit of its kind | Alarm. The fan test is refused. |
| A sensor reaches the **full speed** limit | The fans that follow it run at 100 %. If none follows it, all do. It ends 3 °C below the limit. |
| A sensor that a fan follows is missing | The fan does not get slower. After 30 seconds it runs at the failsafe duty (80 %) or faster. Alarm. |
| A fan does not turn although it should | Alarm after 30 seconds. This fan gets 100 % to start it again, all others at least 80 %. |
| Drive temperatures are too old | They count as missing. |
| The fan controller does not answer | Alarm, a new attempt every five seconds. The controller holds the last speeds. |
| The control loop hangs or the program ends | systemd starts it again. In between the fans run at their last speed or the failsafe duty, whichever is higher. |
| The settings file is damaged or the disk is full | The last good copy is used, else safe values. The damaged file is kept. Alarm. |
| The page or the network fails | The fans do not notice. The page is a separate process. |

The limits, unless you change them under **Settings**:

| Kind | Message | Full speed |
|---|---|---|
| Drives | 14 °C below the limit that the drive reports | 8 °C below it |
| Processor | 15 °C below | 12 °C below |
| NVMe drives | 15 °C below | 8 °C below |
| Controller card, others | 75 °C | 85 °C |

A limit cannot be set above what the device itself reports. The page shows a warning
at once. The journal and the e-mail get it when it lasts a minute, because a
processor is hot for a moment many times a day. Serious faults are told at once.

These channels are driven by the Commander Pro and not by your mainboard. While
the program does not run, nothing adjusts them. That is why it leaves the fans at
a safe speed whenever it ends.

### Manual speed

Each fan has its own time: 30 minutes, 1 or 4 hours, or **No limit**.

- **With a time**, the curve is used again when it is over, and after a restart.
- **No limit** lasts until you press **Curve**, also across restarts and updates.
- **Too hot**: the fan runs at full speed, and a manual speed below 100 % ends for
  good, because it was not enough. The fan then follows its curve.

## Alarms

There is one message when something starts and one when it is over, and none in
the first three minutes after a start.

- **Page**: a line at the top, for as long as it lasts.
- **Journal**: with the right severity, so
  `journalctl -u corsair-fanctl-core -p warning` finds them.
- **E-mail**: to the local `root`, with the `sendmail` of the host. Proxmox VE
  forwards such messages to the address of the user `root@pam`. What cannot be
  sent waits and is tried again. **Settings** has a switch and a test.
- **Home Assistant**: see below.

### Home Assistant

`GET /api/state` needs no key. All fields of version 1 have kept their names and
meanings. New are, among others, `alarms`, `limits` and, for each fan,
`connected`, `stopped`, `two_wire`, `missing`, `until` and `permanent`.

```yaml
rest:
  - resource: http://192.0.2.10:8899/api/state
    scan_interval: 30
    binary_sensor:
      - name: "Fan control problem"
        device_class: problem
        value_template: "{{ value_json.alarms | count > 0 or not value_json.connected }}"
    sensor:
      - name: "Fan control message"
        value_template: >-
          {{ (value_json.alarms | map(attribute='text') | join(' '))[:250] or 'none' }}
      - name: "Front fan"
        unit_of_measurement: "rpm"
        value_template: "{{ value_json.fans[0].rpm }}"
      - name: "Front fan duty"
        unit_of_measurement: "%"
        value_template: "{{ value_json.fans[0].duty }}"
      - name: "Hottest drive"
        device_class: temperature
        unit_of_measurement: "°C"
        value_template: "{{ value_json.temps['arcconf:1:max'] }}"
```

An alarm looks like this. The `id` stays the same for as long as it lasts, `level`
is `warn` or `bad`:

```json
{"id": "fan:2:stopped", "level": "bad", "fan": 2, "since": 1798300000.0,
 "text": "Processor (fan 2) has stopped. The other fans run faster."}
```

For a monitor, `/healthz` answers 200 only while the control loop has completed a
turn within the last ten seconds, and otherwise 503 with the reason.

## The key and the network

```bash
corsair-fanctl key --new                      # a new key; the old one ends
corsair-fanctl web                            # address, ports, names, certificate
corsair-fanctl web --port 9000                # for viewing
corsair-fanctl web --tls-port 9001            # encrypted, for changes
corsair-fanctl web --bind 192.0.2.10          # listen on this address only
corsair-fanctl web --allow-name fans.example.org
corsair-fanctl web --frame-ancestor http://192.0.2.20:8123   # who may embed it
```

These settings can be changed only on the server and not through the page. Only a
hash of the key is stored. A new key ends all remembered devices as well.

There are two addresses:

| Address | What it is for |
|---|---|
| `http://<host>:8899/` | viewing, also for Home Assistant and other programs. A key is not accepted here. |
| `https://<host>:8900/` | viewing and changing. What you enter is encrypted. |

*Locked* on the first page leads to the second one. The server makes its
certificate itself and renews it before it ends. No public authority can vouch for
a server at home, so each browser warns once. To be sure that it is your server,
compare the SHA-256 fingerprint in the browser with the one that
`corsair-fanctl web` shows, then go on. On the server itself, the key is accepted at
both addresses, for example through an SSH tunnel to `127.0.0.1`.

A reverse proxy on another computer must use the encrypted address, or its visitors
can only view. The page is meant for a home network and must not be reachable from
the internet. For access from outside, use a VPN.

## How it is built

| Service | Account | Task |
|---|---|---|
| `corsair-fanctl-core` | root, without network | sensors, fans, alarms, settings, history |
| `corsair-fanctl-web` | `fanctl-web`, without rights | page and API |
| `corsair-fanctl-alert` | root, only when needed | sends e-mail |

The page talks to the core through a socket with a short, fixed list of requests.
The core checks each of them itself. Every restriction is explained in the
[unit files](systemd/).

```bash
systemctl status corsair-fanctl-core corsair-fanctl-web
journalctl -u corsair-fanctl-core -u corsair-fanctl-web -f
corsair-fanctl check            # can it run here? changes nothing
corsair-fanctl sensors          # every sensor with its id and value
```

### The two ways to the device

**The kernel driver** `corsair-cpro` is the normal one. The installer loads it. It
offers only the channels on which the Commander Pro has found a fan.

**liquidctl** talks to the USB device directly. It is needed only without the
driver, or to force the type of a fan (see below). It is not part of the normal
installation:

```bash
apt install python3-venv python3-crcmod python3-docopt python3-smbus
./install.sh --with-liquidctl
```

This loads exactly the files listed in `requirements-liquidctl.txt` from PyPI and
compares their checksums.

## Settings file

The page is enough for daily use. `/etc/corsair-fanctl/core.json` holds
everything, and some things only there. After a change by hand:
`systemctl restart corsair-fanctl-core`.

```jsonc
{
  "control": {
    "backend": "auto",           // auto | hwmon | liquidctl
    "interval": 2.0,             // seconds between two turns, up to 5
    "failsafe_duty": 80,
    "stall_seconds": 30,         // 10 | 30 | 60: when a fan counts as stopped
    "reassert_seconds": 30.0     // send the speeds again after this time
  },
  "limits": {                    // null: from what the device reports
    "drive": {"warn": null, "full": null}
    // processor, nvme, controller, other likewise
  },
  "limits_ignore": [],           // sensors that report nonsense; not while a fan follows them
  "alarms": {"email": true},
  "history": {"days": 7, "persist": true, "save_interval": 60.0},
  "storage": {
    "enabled": true, "provider": "arcconf",
    "command": "arcconf",        // only here, never through the page
    "controller": 1, "interval": 30.0, "timeout": 20.0
  },
  "sensor_names": {"cpro:temp1": "Drive cage intake"},
  "ui": {"theme": "dark",         // dark | light | system
         "accent": "#0a84ff", "favorites": [],
         "dials": "value",        // value | accent: the colour of dials and bars
         "chart_sensors": []},
  "fans": [{
    "index": 1, "name": "Front intake", "enabled": true,
    "mode": "curve",             // curve | fixed | off
    "fixed_duty": 50,
    "sensors": ["cpro:temp1"], "mix": "max",       // max | avg | min
    "curve": [[30, 20], [40, 30], [50, 50], [60, 75], [70, 100]],
    "min_duty": 20, "max_duty": 100, "hysteresis": 1.5,
    "ramp_up": 25.0, "ramp_down": 3.0,             // percent per second
    "stop_below": null, "spin_up_duty": 60, "spin_up_ms": 800,
    "two_wire": false, "force_mode": null          // null | dc | pwm
  }]
}
```

Values out of range are corrected. The program writes the file in one step and
keeps the last good version as `core.json.bak`. A damaged file is renamed to
`core.json.damaged-<time>` and never overwritten.

The history is kept in `/var/lib/corsair-fanctl`: every value for 24 hours, then
one point a minute up to seven days, with the highest temperature of that minute.
New values are added to the end of small files, and the total size is limited.

### Sensor ids

| Form | Meaning |
|---|---|
| `cpro:temp1` … `cpro:temp4` | The Commander Pro's own probes |
| `hwmon:coretemp:temp1` | Intel CPU package |
| `hwmon:k10temp:temp1` | AMD CPU |
| `hwmon:nvme:temp1`, `hwmon:nvme#2:temp1` | NVMe drives; the number stays with the drive, by its serial number |
| `hwmon:drivetemp:temp1` | SATA drive (needs the `drivetemp` module) |
| `arcconf:1:slot3` | Drive in slot 3 of Adaptec controller 1 |
| `arcconf:1:max` | The hottest drive on that controller |
| `arcconf:1:ctrl:asic` | A named sensor on the HBA itself (also `inlet-ambient`, `top`, `bottom`) |
| `arcconf:1:ctrl:max` | The hottest sensor on the HBA |
| `arcconf:1:ctrl` | The HBA's single temperature, on firmware that reports only one |

Ids are built from the *driver name*, not the `hwmonN` number, because the
kernel does not guarantee stable hwmon numbering across reboots.

## Fan types: PWM, 3-pin DC, and 2-wire

The Commander Pro drives each channel either by PWM (4-pin fans) or by varying
the supply voltage (DC). It auto-detects which on connect, and the type is shown
as a tag on each fan card. Nothing needs configuring for the common cases:

| Fan | Detection | Speed control | RPM readout |
|---|---|---|---|
| 4-pin PWM | automatic | yes | yes |
| 3-pin DC | automatic | yes (voltage) | yes |
| **2-wire DC** (red/black only) | **often reads as empty** | yes, once forced | **never** - no tach wire |

A 2-wire fan has power and ground and nothing else. With no tachometer wire
there is no signal for the controller to sense, so the channel frequently
reports as unpopulated and no software - this or iCUE - will drive it until the
mode is set by hand. And it will *never* report RPM; a blank speed readout on
such a channel is physically expected, not a fault.

To force a channel, open its **Advanced** section and set **Fan type** to
`DC - 3-pin or 2-wire`. The program reconnects and sets the channel.

**A forced fan that auto-detection rejects is driven through liquidctl.** The
`corsair-cpro` kernel driver only exposes `pwmN` for channels it believes are
populated, and it cannot override the fan mode. With `control.backend` set to
`auto`, the program notices that such a channel is missing and uses liquidctl for
all fans instead. This matters after a power cut: a 2-wire fan that was found
before may then be missing. liquidctl has to be there for it, either as the
package of the distribution (`apt install liquidctl`) or with:

```bash
./install.sh --with-liquidctl
```

Without it the other fans are still controlled, and an alarm names the one that
is not. liquidctl uses direct USB access whenever a channel is forced, because it
would otherwise *silently discard* the fan mode. Where the two
fight over the device, blacklist the module:

```bash
echo "blacklist corsair-cpro" > /etc/modprobe.d/corsair-cpro-blacklist.conf
rmmod corsair_cpro && systemctl restart corsair-fanctl-core
```

**Mark a 2-wire fan as such**, with the box in its **Advanced** section or with
`./install.sh --two-wire 5`. A fan that turns without a signal looks exactly like
one that has stopped, so an unmarked one raises an alarm.

Because a 2-wire fan reports no RPM, give it a generous **min duty** and
**spin-up**: DC fans typically need 30-40% to start, and you have no tachometer
to tell you it stalled. Set the curve so it never drops below a duty you have
confirmed by ear.

## SAS/SATA drives behind an Adaptec HBA

Drives on a SAS HBA are invisible to Linux hwmon — the kernel sees SCSI devices,
not thermal sensors — so the only way to get their temperature is to ask the
controller. If `arcconf` is installed, the program runs

```
arcconf getconfig <controller> PD
```

on a slow schedule (30 s by default), scrapes out each drive's temperature, and
publishes them as ordinary sensors. They appear on the pages
**Fans** and **Sensors** and can be chosen for every fan, so a drive-cage fan can
follow the drives it is actually cooling:

```json
{"name": "Drive cage", "sensors": ["arcconf:1:max"],
 "curve": [[35,20], [40,35], [45,60], [50,85], [55,100]]}
```

### The controller's own temperature

The HBA is often the hottest thing in the case, and it is no more visible to
hwmon than the drives are. A second report, `arcconf getconfig <n> AD`, carries
the card's own sensors, and they appear both as chips above the drive table and
as ordinary fan curve sources.

Recent SmartHBA/SmartRAID firmware reports several named sensors:

```
arcconf:1:ctrl:inlet-ambient   41 C    air entering the card
arcconf:1:ctrl:asic            48 C    the controller chip, normally the hottest
arcconf:1:ctrl:top             43 C
arcconf:1:ctrl:bottom          45 C
arcconf:1:ctrl:max             48 C    whichever is hottest
```

Older firmware reports a single headline temperature instead, which becomes
`arcconf:1:ctrl`. Where both are present the named sensors win, since the
headline just repeats one of them.

Point a fan at `arcconf:1:ctrl:max` and it tracks the card rather than the
drives.

This second call is **best-effort**. If your firmware does not report sensors,
or your `arcconf` build rejects the argument, the controller chips are simply
absent and a note appears in the Storage panel — the drive temperatures, and any
fan curve following them, keep working untouched.

The serial number, world-wide name and SAS addresses of the controller are not
read at all. The serial numbers of the drives are shown only to a browser that
has entered the key.

**Sensor ids are keyed on the physical slot** (`arcconf:1:slot3`), not on
`/dev/sdX`. Kernel device letters are assigned in discovery order and can move
between boots; "slot 3" stays the bay you actually pointed a fan at. Drives
without a reported slot fall back to `arcconf:1:c<channel>d<device>`.

The Storage panel also shows the highest temperature so far, the limit that the
drive reports, remaining life, hours and the S.M.A.R.T. state.

`arcconf` runs in a thread of its own, so a slow controller never delays the
fans. An answer that cannot be read is skipped and reported, and the reading goes
on. If there is no good answer for three intervals, the values count as missing:
the fans that follow them do not slow down, and there is an alarm.

`storage.command`, the program that is run, can be changed only in the settings
file on the server. It runs as root.

Only `arcconf` is supported today. Other controllers (`storcli`, `perccli`,
`smartctl` for plain SATA) would each need their own parser.

## HTTP API

Reading is open. Everything that changes something needs the key, JSON as the
content type, and no page of another site as its origin. It is accepted at the
encrypted address, and from the server itself.

```bash
curl --cacert fan.pem -X POST https://192.0.2.10:8900/api/fan/3 \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"mode": "fixed", "fixed_duty": 35}'
```

`fan.pem` is the certificate without its private key. Make it on the server and copy
it: `openssl x509 -in /var/lib/corsair-fanctl-web/certificate.pem -out fan.pem`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/state` | everything the page shows |
| `GET` | `/api/history?range=24h` | `15m`, `1h`, `6h`, `24h` or `7d`; temperatures and duties as separate groups |
| `GET` | `/api/history?since=&until=&points=` | samples between two times, as in version 1 |
| `GET` | `/api/config` | the settings with their `revision` |
| `GET` | `/healthz` | is the control loop at work? |
| `PUT` | `/api/config` | change what is named, leave the rest; needs the `revision` |
| `POST` | `/api/fan/<1-6>` | change settings of one fan |
| `POST` | `/api/fan/<1-6>/override` | manual speed: `{"duty": 60, "seconds": 1800}`, up to 14400; `"permanent": true` instead of a time for no limit, `"keep": true` to change only the speed; `{"clear": true}` ends it |
| `POST` | `/api/fan/<1-6>/identify` | fan test: `{"duty": 100, "seconds": 5}` |
| `POST` | `/api/alarms/test` | send a test message |
| `POST` | `/api/unlock`, `/api/lock` | session of a browser |

| Status | Meaning |
|---|---|
| 400 | the request is not valid; `error` says what |
| 401 | the key is missing or wrong |
| 403 | the address is not encrypted, the request comes from another site, or no key has been created yet |
| 409 | the settings were changed since this `revision`; read them again |
| 421 | the page was opened under a name that it does not know |
| 422 | not possible now, for example a fan test while something is hot |
| 429 | too many wrong keys; wait a minute |
| 503 | the fan control does not answer |
| 507 | the settings could not be written, so nothing was changed |

`nics` in `/api/state` lists the network ports of the host with their link speed.
The fans do not need it: the Proxmox API has no link speeds, and
[proxmox-rackdash](https://github.com/rph81/proxmox-rackdash) scales its dials
with it.

## Running it on the host, not in a container

Install this on the **PVE host itself**. Fan control needs to write to
`/sys/class/hwmon/*/pwm*` (or open `/dev/hidraw*`), and neither works cleanly
from an unprivileged LXC: sysfs is mounted read-only inside the container, and
passing the raw HID device through means giving the container hardware access
you probably do not want.

If you want the UI reachable from a container or reverse proxy anyway, proxy to
the host's encrypted port, and allow its name with `corsair-fanctl web --allow-name`.

## Troubleshooting

**"Device not connected".** Is it visible, and is the driver loaded?

```bash
lsusb | grep 1b1c                              # 1b1c:0c10 is the Commander Pro
modprobe corsair-cpro
grep -l corsaircpro /sys/class/hwmon/*/name    # the driver writes it without a hyphen
corsair-fanctl check
```

**A fan stays at 80 %.** It has no sensor to follow, a sensor is missing, or
another fan has stopped. The label on its card says which.

**A fan is reported as stopped but turns.** It has no speed signal. Mark it as a
2-wire fan. A 3-pin fan reports its speed only in DC mode, which is detected at
the start: unplug it, plug it in again and restart the core.

**A fan does not start at a low duty.** Raise **spin-up duty**, **spin-up time** or
**min duty**. DC fans often need 30 to 40 % to start.

**No drives.** Does `arcconf` answer as root? If it lies in an unusual place, set
`storage.command` in the settings file. `storage.enabled: false` hides the panel.

```bash
arcconf getconfig 1 PD | grep -c "Current Temperature"
```

**"This address is not known to the program".** The page was opened under a name
that has to be allowed first: `corsair-fanctl web --allow-name <name>`.

**The key is lost.** `corsair-fanctl key --new`.

## Development

No hardware is needed. See [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
python3 tools/devsim.py --port 8894     # both processes on a simulated computer
python3 tools/selftest.py               # all tests
```

```
fanctl/
  core.py        the core service        web.py       the web service
  controller.py  the control loop        guard.py     requests, key, sessions
  certificate.py the encrypted address and its certificate
  curves.py      from temperature to duty  ipc.py     the socket between the two
  limits.py      limits for each kind    settings.py  files that survive a crash
  sensors.py     temperatures of the host  config.py  defaults and valid ranges
  arcconf.py     drives behind Adaptec   history.py   the last seven days
  backends.py    kernel driver, liquidctl  alarms.py, mailer.py  messages
  install.py     installation, update, way back
web/             the page: no framework, no build step. neu.js and neu.css are the
                 controls and the look, shared with proxmox-rackdash
systemd/         the services, with every restriction explained
bin/             how the services and the command are started
tools/           tests and simulator
```

[CHANGELOG.md](CHANGELOG.md) lists what has changed.

## Licence

MIT.

The typeface Figtree in `web/` is under the SIL Open Font License, see
`web/OFL.txt`.
