# Contributing

Bug reports and patches are welcome. This is a small project with a narrow
scope — fan control for the Corsair Commander Pro — so please read the scope
notes below before starting significant work.

## Reporting a problem

Open an issue and include:

- the output of `corsair-fanctl check`
- the output of `curl -s localhost:8899/api/state | python3 -m json.tool | head -60`
- `journalctl -u corsair-fanctl-core -u corsair-fanctl-web -n 50 --no-pager`
- your Proxmox / kernel version (`pveversion`, `uname -r`)

Redact drive serial numbers if you paste `arcconf` output.

## Running the tests

No hardware required. The simulator builds a fake sysfs tree and a stand-in for
`arcconf`, with a thermal model where temperatures respond to the duties the
control loop writes:

```bash
python3 tools/selftest.py               # everything, in parallel, under a minute
python3 tools/selftest.py stopped links # only tests with these words in their name
python3 tools/devsim.py --port 8894     # both processes; prints the page and a key
```

The page tests need Node 22 or newer and Chrome or Chromium. Without them they are
skipped, and the run says so. On the build server they are required.

The simulator can also break things, at the start or later from a second
terminal. `DIR` is printed at the start:

```bash
python3 tools/devsim.py --at DIR --stop-fan 2 --drop-sensor cpro:temp1
python3 tools/devsim.py --at DIR --heat-drive 1=68 --damage-arcconf damaged
python3 tools/devsim.py --at DIR --turn-fan 2 --restore-sensor cpro:temp1
```

Please add a test for every change of behaviour. A change to the cooling rules
needs one that fails without it: these rules are what protects the hardware.
`tools/fixtures/` holds output of real controllers. Output from other
Adaptec/Microsemi models is genuinely useful, with serial numbers replaced.

What the tests cannot show, because it needs a real Linux host: the restrictions
in the unit files, the watchdog of systemd, the check of the account at the
socket, and mail through Postfix. Try a change to these on a real host before you
propose it.

## Scope

In scope: fan control, temperature sources, the web UI, and packaging.

Out of scope: **RGB and lighting.** The Commander Pro drives LED channels and
liquidctl supports them, but this project deliberately does not. Keeping lighting
out is what keeps the program free of dependencies and the page focused.

Support for other storage controllers (`storcli`, `perccli`, plain `smartctl`)
would be welcome — each needs its own parser alongside `fanctl/arcconf.py`,
following the same shape.

## Style

- Standard library only in `fanctl/`. `liquidctl` is an optional backend and
  must stay optional.
- `fanctl/guard.py` and `tools/browser.mjs` are shared with
  [proxmox-rackdash](https://github.com/rph81/proxmox-rackdash). Both copies must
  stay identical.
- The core runs as root. It never changes owner, mode or content by path in a
  folder that another account can write to, and it follows no links. Use the
  functions in `fanctl/settings.py`.
- Everything that root starts with Python gets `-I`, and starts through `bin/`.
  Otherwise modules could come from the folder in which somebody happens to be.
- GitHub actions are pinned to commits and packages to checksums.
- No build step for the page: plain HTML, CSS and JavaScript. No styles in the
  markup and no `innerHTML`; the content policy of the page forbids the first.
- Comment the *why*, not the *what*, and especially the hardware quirks — the
  non-obvious constraints are the valuable part of this codebase.
