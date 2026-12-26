"""Settings, history, alarms, mail and the drive readings: everything on disk."""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from testkit import Clock, check, wait_until  # noqa: E402
from machine import drive_report, fake_arcconf  # noqa: E402

from fanctl import (__main__ as command, alarms, arcconf, config, controller as control,  # noqa: E402
                    guard, history, mailer, service, settings)

logging.disable(logging.CRITICAL)


def folder() -> str:
    return tempfile.mkdtemp(prefix="fanctl-test-")


def put(path: str, text: str | bytes) -> str:
    with open(path, "wb") as handle:
        handle.write(text.encode() if isinstance(text, str) else text)
    return path


def get(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def full_disk(*_args, **_options):
    raise OSError(28, "No space left on device")


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------

def test_settings_survive_damage_and_full_disk() -> None:
    print("damaged settings, full disk (F6)")
    path = os.path.join(folder(), "core.json")
    good = config.default_config()
    good["fans"][0]["name"] = "Front"
    settings.SettingsFile(path).save(good)
    check("nobody else can read them", os.stat(path).st_mode & 0o777, 0o600)
    for name, damage in (("cut off", '{"fans": [{"na'), ("not text", b"\xff\xfe\x00"),
                         ("empty", ""), ("a list", "[]"), ("nested", "[" * 100000)):
        put(path, damage)
        made = control.Controller(path)
        check(f"{name}: the last good copy is used", made.config["fans"][0]["name"], "Front")
        check(f"{name}: said on the page", "last good copy" in (made.config_warning or ""))
        check(f"{name}: in place again", json.loads(get(path))["fans"][0]["name"], "Front")
    kept = glob.glob(path + ".damaged-*")
    check("the damaged file is kept", len(kept) >= 1)

    put(path, "{")
    put(path + ".bak", "{")
    made = control.Controller(path)
    check("no copy either: safe standard values", made.config, config.default_config())

    path = os.path.join(folder(), "core.json")
    settings.SettingsFile(path).save(good)
    before = os.stat(path).st_mtime_ns
    real, settings.tempfile.mkstemp = settings.tempfile.mkstemp, full_disk
    try:
        made = control.Controller(path)
        check("a full disk does not prevent the start", made.config["fans"][0]["name"], "Front")
        put(path, "{")
        made = control.Controller(path)
        check("not even with a damaged file", made.config["fans"][0]["name"], "Front")
    finally:
        settings.tempfile.mkstemp = real
    settings.SettingsFile(path).save(good)
    before = os.stat(path).st_mtime_ns
    control.Controller(path)
    check("a start does not write the settings", os.stat(path).st_mtime_ns, before)


def test_settings_are_saved_before_they_are_used() -> None:
    print("saving first (F12), old revisions (F11)")
    path = os.path.join(folder(), "core.json")
    made = control.Controller(path)
    made.update_config({"fans": [{"index": 1, "name": "Front"}]}, made.revision)
    first = made.revision
    real, settings.tempfile.mkstemp = settings.tempfile.mkstemp, full_disk
    try:
        made.update_config({"fans": [{"index": 1, "mode": "off"}]})
        check("a failed save is an error", False)
    except control.NotSaved as exc:
        check("a failed save is an error", "Nothing was changed" in str(exc))
    finally:
        settings.tempfile.mkstemp = real
    check("and the old settings stay in use", (made.config["fans"][0]["mode"], made.revision),
          ("curve", first))
    check("the file is complete", settings.load_core(path)[0], made.config)

    made.update_config({"fans": [{"index": 1, "mode": "fixed", "fixed_duty": 70}]}, first)
    old_tab = config.default_config()
    try:
        made.update_config(old_tab, first)
        check("an old tab cannot overwrite newer settings", False)
    except control.Conflict:
        check("an old tab cannot overwrite newer settings", made.config["fans"][0]["mode"], "fixed")
    check("the revision survives a restart", control.Controller(path).revision, made.revision)
    check("the copy is as new as the file", get(path), get(path + ".bak"))


def test_settings_and_links() -> None:
    print("links in the place of files")
    place = folder()
    secret = put(os.path.join(place, "other"), json.dumps({"fans": [], "x": 1}))
    path = os.path.join(place, "core.json")
    os.symlink(secret, path)
    content, problem = settings.SettingsFile(path, repair=False).load()
    check("the file is not read through a link", (content, bool(problem)), (None, True))
    os.unlink(path)
    os.symlink(secret, path + ".bak")
    content, problem = settings.SettingsFile(path, repair=False).load()
    check("nor is the copy", (content, bool(problem)), (None, True))

    settings.write_atomic(path + ".bak", b"{}\n", 0o640)
    check("writing replaces the link", (os.path.islink(path + ".bak"), get(secret)[:5]),
          (False, '{"fan'))
    check("the mode of the target did not change", os.stat(secret).st_mode & 0o777 != 0o640)

    # What root may do depends on who can write to the folder.
    open_place = folder()
    check("a private folder", settings.shared(open_place), False)
    os.chmod(open_place, 0o777)
    check("a folder that others can write to", settings.shared(open_place), True)
    real, settings.os.geteuid = os.geteuid, lambda: 0
    try:
        for name, call in (
                ("settings", lambda: settings.write_atomic(os.path.join(open_place, "x"), b"x")),
                ("a message", lambda: alarms.Outbox(os.path.join(open_place, "out")).put("a", "b"))):
            try:
                call()
                check(f"root does not write {name} there", False)
            except PermissionError:
                check(f"root does not write {name} there", os.listdir(open_place) in ([], ["out"]))
        past = history.History(open_place)
        past.append({"t": time.time(), "temps": {}, "rpm": {}, "duty": {}})
        check("nor the history", (past.save(), glob.glob(open_place + "/*.jsonl")), (False, []))
    finally:
        settings.os.geteuid = real

    # The history appends to a file, so there a link would matter most.
    place = folder()
    past = history.History(place)
    past.append({"t": time.time(), "temps": {}, "rpm": {}, "duty": {}})
    past.save()
    path, victim = past._fine.file, put(os.path.join(folder(), "victim"), "untouched")
    os.unlink(path)
    os.symlink(victim, path)
    past.append({"t": time.time() + 5, "temps": {}, "rpm": {}, "duty": {}})
    check("the history is not added to through a link", (past.save(), get(victim)),
          (False, "untouched"))
    check("the next attempt uses a new file", past.save())
    os.symlink(put(os.path.join(place, "old"), '{"samples": []}'), place + "/history.json")
    check("version 1 history is not read through a link", history.History(place)._read_old(), [])


VERSION_1 = {
    "version": 1,
    "control": {"interval": 3.0, "failsafe_duty": 70, "emergency_temp": 85.0,
                "emergency_duty": 100, "apply_failsafe_on_exit": True},
    "http": {"bind": "192.0.2.7", "port": 9001, "auth_token": "version-1-demo"},
    "history": {"seconds": 25200, "file": "/var/lib/corsair-fanctl/history.json"},
    "ui": {"theme": "light", "accent": "#112233", "favorites": ["#112233"],
           "chart_sensors": ["cpro:temp1"]},
    "sensor_names": {"cpro:temp1": "Intake"},
    "storage": {"command": "/opt/arcconf", "controller": 2, "interval": 45.0, "stale_after": 300},
    "fans": [{"index": 1, "name": "Front", "mode": "fixed", "fixed_duty": 33,
              "sensors": ["cpro:temp1"], "curve": [[30, 20], [60, 90]], "force_mode": "dc"}],
}


def test_settings_of_version_1() -> None:
    print("the settings of version 1")
    place = folder()
    old = put(os.path.join(place, "config.json"), json.dumps(VERSION_1))
    check("setup", command.main(["--config-dir", place, "setup", "--two-wire", "1,4"]), 0)
    check("its file is untouched", json.loads(get(old)), VERSION_1)
    cfg, problem = settings.load_core(os.path.join(place, "core.json"))
    fan = cfg["fans"][0]
    check("no problem", problem, None)
    check("the fan", [fan[k] for k in ("name", "mode", "fixed_duty", "sensors", "curve",
                                       "force_mode")],
          ["Front", "fixed", 33, ["cpro:temp1"], [[30.0, 20.0], [60.0, 90.0]], "dc"])
    check("appearance and names", (cfg["ui"], cfg["sensor_names"]),
          (dict(VERSION_1["ui"], dials="value"), VERSION_1["sensor_names"]))
    check("control and storage", (cfg["control"]["interval"], cfg["control"]["failsafe_duty"],
                                  cfg["storage"]["command"], cfg["storage"]["controller"]),
          (3.0, 70, "/opt/arcconf", 2))
    check("the fans with two wires", [f["index"] for f in cfg["fans"] if f["two_wire"]], [1, 4])
    web = settings.WebSettings(os.path.join(place, "web.json")).current()
    check("address and port", (web["bind"], web["port"]), ("192.0.2.7", 9001))
    check("the password became the key", guard.verify_key("version-1-demo", web["key_hash"]))
    check("and is stored nowhere else", "version-1-demo" in get(place + "/web.json")
          + get(place + "/core.json"), False)
    check("mode of the web settings", os.stat(place + "/web.json").st_mode & 0o777, 0o640)

    settings.SettingsFile(place + "/core.json").save(dict(cfg, sensor_names={"a": "b"}))
    command.main(["--config-dir", place, "setup"])
    check("a second setup changes nothing", settings.load_core(place + "/core.json")[0]
          ["sensor_names"], {"a": "b"})

    colours = [config.from_version_1({"ui": {"accent": colour}})["ui"]["accent"]
               for colour in ("#4aa3ff", "#112233")]
    check("the old default colour becomes the new one, a chosen one stays",
          colours, ["#0a84ff", "#112233"])
    low = config.from_version_1({"control": {"emergency_temp": 60}})["limits"]
    check("an emergency temperature set lower on purpose is kept",
          (low["drive"]["full"], low["processor"]["full"]), (60.0, 60.0))
    normal = config.from_version_1(VERSION_1)["limits"]["processor"]
    check("the old standard value is not", normal, {"warn": None, "full": None})


def test_key_command() -> None:
    print("the key and the network settings on the server (F+5)")
    place = folder()
    import contextlib
    import io

    def run(*arguments) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = command.main(["--config-dir", place, *arguments])
        return status, out.getvalue()
    run("web", "--port", "9100", "--allow-name", "fans.example.org", "--no-restart")
    status, text = run("key", "--new")
    key = re.search(r"\n\n    (\S+)\n", text)[1]
    web = settings.WebSettings(place + "/web.json").current()
    check("the key works", (status, guard.verify_key(key, web["key_hash"])), (0, True))
    check("the other settings are kept", (web["port"], web["allowed_names"]),
          (9100, ["fans.example.org"]))
    check("the key itself is not stored", key in get(place + "/web.json"), False)
    check("a bad name is refused", run("web", "--allow-name", "x y")[0], 1)
    check("the hash is not shown", "scrypt" in run("web")[1], False)
    put(place + "/web.json", "{")
    put(place + "/web.json.bak", "{")
    status, _ = run("key", "--new")
    check("unreadable settings are not replaced by standard ones", status, 1)


# --------------------------------------------------------------------------
# history
# --------------------------------------------------------------------------

def sample(t: float, temp: float = 40.0, duty: float = 50.0) -> dict:
    return {"t": t, "temps": {"cpro:temp1": temp}, "rpm": {1: 900}, "duty": {1: duty}}


def test_history_grows_instead_of_being_rewritten() -> None:
    print("the history on the disk (F+2)")
    place, clock = folder(), Clock(1_800_000_000.0)
    past = history.History(place, wall=clock)
    names = [f"hwmon:demo:temp{i}" for i in range(24)]

    def big(t):
        return {"t": t, "temps": dict.fromkeys(names, 41.5),
                "rpm": dict.fromkeys(range(1, 7), 1200), "duty": dict.fromkeys(range(1, 7), 41.5)}
    written = 0
    for minute in range(180):
        for _ in range(30):
            clock.advance(2)
            past.append(big(clock.now))
        before = sum(os.path.getsize(p) for p in glob.glob(place + "/*"))
        past.save()
        written += sum(os.path.getsize(p) for p in glob.glob(place + "/*")) - before
    size = sum(os.path.getsize(p) for p in glob.glob(place + "/*"))
    check("every byte is written once", written, size)
    check("at most 50 MB a day with 24 sensors", size * 8 < 50e6, True)
    check("one file per hour", len(glob.glob(place + "/fine-*")), 3)

    path = sorted(glob.glob(place + "/fine-*"))[1]
    with open(path, "r+b") as handle:
        handle.seek(5000)
        handle.write(b"\xff\x00garbage\n")
    again = history.History(place, wall=clock)
    check("a damaged line costs that line", again.load() >= 180 * 30 + 179 - 3)
    check("nothing is written by reading", again.save(), True)

    again._fine.max_bytes = 3_000_000
    clock.advance(3700)
    again.append(big(clock.now))
    again.save()
    left = sum(os.path.getsize(p) for p in glob.glob(place + "/fine-*"))
    check("the space is limited", left <= 3_000_000)
    clock.advance(9 * 86400)
    again.append(big(clock.now))
    again.save()
    check("old files are deleted", len(glob.glob(place + "/*")), 2)


def test_history_of_seven_days() -> None:
    print("seven days")
    place, clock = folder(), Clock(1_800_000_000.0)
    past = history.History(place, wall=clock)
    for step in range(7 * 24 * 60 * 2 + 100):            # one sample in 30 seconds
        clock.advance(30)
        past.append(sample(clock.now, 90.0 if step == 5001 else 40.0, 50 + step % 2))
    check("full detail for one day", 2880 <= len(past._fine.times) <= 2880 + 502)
    week = past.overview("7d")
    check("limited number of points", 100 < len(week["t"]) <= 360)
    check("temperatures and duties apart", (list(week["temps"]), list(week["duty"])),
          (["cpro:temp1"], ["1"]))
    check("as many values as points", {len(v) for g in ("temps", "duty", "rpm")
                                       for v in week[g].values()}, {len(week["t"])})
    check("a short peak stays visible", max(week["temps"]["cpro:temp1"]), 90.0)
    check("duties are averaged", all(50.3 < v < 50.8 for v in week["duty"]["1"]))
    check("it covers the week", week["t"][-1] - week["t"][0] > 6.9 * 86400)
    for name in history.RANGES:
        check(f"{name}: limited", 0 < len(past.overview(name)["t"]) <= 360)
    try:
        past.overview("1y")
        check("other ranges are refused", False)
    except ValueError:
        check("other ranges are refused")
    past.save()
    again = history.History(place, wall=clock)
    again.load()
    check("the same after a restart", max(again.overview("7d")["temps"]["cpro:temp1"]), 90.0)

    place = folder()
    old = put(os.path.join(place, "history.json"), json.dumps(
        {"version": 1, "samples": [sample(clock.now - 600 + i * 2, 50) for i in range(300)]}))
    before = get(old)
    taken = history.History(os.path.join(place, "history"), wall=clock)
    taken.append(sample(clock.now + 2))
    check("the history of version 1 is taken over", taken.load() > 300)
    check("in front of the new samples", [s["t"] for s in taken.series()]
          == sorted(s["t"] for s in taken.series()))
    taken.save()
    check("once, and its file stays", (history.History(place + "/history", wall=clock).load() > 300,
                                       get(old) == before), (True, True))


# --------------------------------------------------------------------------
# alarms and mail
# --------------------------------------------------------------------------

def test_alarms_are_told_once() -> None:
    print("one message at the start, one at the end")
    clock, sent = Clock(), []
    made = alarms.Alarms(lambda subject, text: sent.append(subject), clock, clock)
    hot = {"temperature:drive": {"level": "warn", "text": "Slot 1 is getting hot: 61°."}}
    made.update(hot)
    check("quiet after the start, but shown", (sent, len(made.listing())), ([], 1))
    clock.advance(181)
    for _ in range(50):
        made.update(hot)
        clock.advance(2)
    check("one message", sent, ["Slot 1 is getting hot: 61°"])
    worse = {"temperature:drive": {"level": "bad", "text": "Slot 1 is too hot: 67°. The fans ..."}}
    made.update(worse)
    made.update(hot)
    made.update(worse)
    check("one more when it becomes serious", sent[1:], ["Slot 1 is too hot: 67°"])
    made.update({})
    check("one at the end", sent[2:], ["Ended: Slot 1 is too hot: 67°"])
    check("nothing left", made.listing(), [])

    clock.advance(4000)
    sent.clear()
    for _ in range(30):                                   # comes and goes every minute
        made.update(hot)
        clock.advance(30)
        made.update({})
        clock.advance(30)
    check("a fault that comes and goes: one message", len(sent), 1)
    clock.advance(300)
    made.update({})
    check("it is still shown", len(made.listing()), 1)
    clock.advance(301)
    made.update({})
    check("and ends after ten good minutes", (made.listing(), sent[-1][:5]), ([], "Ended"))

    made = alarms.Alarms(lambda *_: sent.append("x"), clock, clock)
    sent.clear()
    made.update(hot)
    made.update({})
    clock.advance(200)
    made.update({})
    check("over before the quiet time ended: no message", sent, [])


def test_short_peaks_are_no_message() -> None:
    print("a warning has to last a minute, a serious fault does not")
    clock, sent = Clock(), []
    made = alarms.Alarms(lambda subject, text: sent.append(subject), clock, clock, quiet=0)
    warm = {"temperature:processor": {"level": "warn", "text": "It is getting hot: 86°."}}
    for _ in range(3):
        made.update(warm)
        clock.advance(20)
        made.update({})
        clock.advance(900)
    check("a peak of 20 seconds: no message", sent, [])
    made.update(warm)
    check("but it is shown at once", len(made.listing()), 1)
    clock.advance(61)
    made.update(warm)
    check("after a minute: one message", sent, ["It is getting hot: 86°"])
    made.update({})
    sent.clear()
    made.update({"device": {"level": "bad", "text": "Not reached."}})
    check("a serious fault: at once", sent, ["Not reached"])


def test_severity_in_the_journal() -> None:
    print("severity in the journal (F+3)")
    formatter = service.JournalFormatter("%(message)s")

    def line(level, text):
        return formatter.format(logging.LogRecord("fanctl", level, "", 0, text, (), None))
    check("error", line(logging.ERROR, "a"), "<3>fanctl: a")
    check("warning", line(logging.WARNING, "a"), "<4>fanctl: a")
    check("information", line(logging.INFO, "a"), "<6>fanctl: a")
    check("every line of a longer text", line(logging.ERROR, "a\nb"), "<3>fanctl: a\n<3>b")

    logging.disable(logging.NOTSET)
    seen = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(record.levelname)
    alarms.LOG.addHandler(Keep())
    alarms.LOG.propagate = False
    alarms.LOG.setLevel(logging.DEBUG)
    clock = Clock()
    made = alarms.Alarms(None, clock, clock, quiet=0)
    faults = {"a": {"level": "warn", "text": "a"}, "b": {"level": "bad", "text": "b"}}
    made.update(faults)
    clock.advance(61)
    made.update(faults)
    made.update({})
    check("alarms carry theirs", sorted(seen), ["ERROR", "INFO", "INFO", "WARNING"])


def test_mail() -> None:
    print("mail")
    place = folder()
    box = alarms.Outbox(os.path.join(place, "outbox"))
    fake = put(os.path.join(place, "sendmail"), f"""#!/bin/sh
[ -e '{place}/broken' ] && {{ echo 'postdrop: warning' >&2; exit 75; }}
echo "$@" >> '{place}/arguments'; cat >> '{place}/sent'; echo '=====' >> '{place}/sent'
""")
    os.chmod(fake, 0o755)
    box.put("Fan\nBcc: someone@example.org\r\nX: y", "Text with ° and\n.\nmore")
    check("sent", mailer.run(box, fake, "root"), 0)
    sent = get(place + "/sent")
    header = sent.split("\n\n")[0]
    check("no second header from a name", re.findall(r"(?im)^(bcc|x):", header), [])
    check("to root", re.findall(r"(?m)^To: (.*)$", header), ["root"])
    check("arguments", get(place + "/arguments"), "-i -f root -- root\n")
    check("nothing left", box.waiting(), 0)

    put(place + "/broken", "")
    box.put("One", "1")
    check("a failure is reported", mailer.run(box, fake, "root"), 1)
    check("and the message stays, outside the watched folder",
          (len(box.names(box.folder)), len(box.names(box.retry))), (0, 1))
    os.unlink(place + "/broken")
    put(box.folder + "/0-bad.json", "{")
    check("sent later, an unreadable one is dropped", (mailer.run(box, fake, "root"), box.waiting()),
          (0, 0))
    for number in range(60):
        box.put(str(number), "")
    names = box.names(box.folder)
    check("limited, the oldest are dropped", len(names), 50)
    check("the newest is there", '"59"' in get(os.path.join(box.folder, names[-1])))
    check("only root reads them", os.stat(box.folder).st_mode & 0o777, 0o700)

    made = control.Controller(os.path.join(place, "core.json"), state_dir=place, quiet=0)
    for name in names:
        os.unlink(os.path.join(box.folder, name))
    made.test_alarm()
    made._housekeeping()
    check("the test message", box.waiting(), 1)
    try:
        made.test_alarm()
        check("not twice at once", False)
    except control.Refusal:
        check("not twice at once")
    made.update_config({"alarms": {"email": False}})
    check("switched off: nothing is queued", made._queue_mail("a", "b"), False)
    made.update_config({"alarms": {"email": True}})
    real, settings.tempfile.mkstemp = settings.tempfile.mkstemp, full_disk
    try:
        made._queue_mail("a", "b")
        made._housekeeping()
        check("a full disk does not disturb the core")
    finally:
        settings.tempfile.mkstemp = real


# --------------------------------------------------------------------------
# drive readings
# --------------------------------------------------------------------------

def test_storage_thread_survives() -> None:
    print("bad answers of the drive controller (F4)")
    place = folder()
    program = fake_arcconf(place)
    put(place + "/drives.txt", drive_report({1: 41, 2: 43}))
    clock = Clock()
    made = arcconf.ArcconfSensors(
        dict(config.default_config()["storage"], command=program, interval=0.05, timeout=1), clock)
    problems = []
    threading.excepthook = lambda args: problems.append(args.exc_type.__name__)
    made.start()
    check("two drives", wait_until(lambda: made.read_all().get("arcconf:1:slot2") == 43.0))
    put(place + "/arcconf-mode", "damaged")
    put(place + "/drives.txt", drive_report({1: 44, 2: 43}))
    check("a byte that is not text does not matter",
          wait_until(lambda: made.read_all().get("arcconf:1:slot1") == 44.0))
    for mode in ("error", "empty", "slow"):
        put(place + "/arcconf-mode", mode)
        check(f"{mode}: reported", wait_until(lambda: made.status()["error"] is not None))
        check(f"{mode}: the last values for now", made.read_all().get("arcconf:1:slot1"), 44.0)
        put(place + "/arcconf-mode", "")
        check(f"{mode}: over by itself", wait_until(lambda: made.status()["error"] is None))
    check("the thread never died", (problems, made._thread.is_alive()), ([], True))

    made._config["interval"] = 30.0
    put(place + "/arcconf-mode", "error")
    clock.advance(89)
    check("not yet too old", made.status()["stale"], False)
    clock.advance(2)
    check("older than three intervals: missing", (made.status()["stale"], made.read_all()),
          (True, {}))
    check("but still listed", [s.value for s in made.read()][:2], [None, None])
    put(place + "/arcconf-mode", "")
    made.stop()

    made = arcconf.ArcconfSensors(
        dict(config.default_config()["storage"], command=program, interval=30))
    made.poll()
    real, made.poll = made.poll, lambda: sys.exit(1)         # ends the thread
    made.start()
    made._thread.join(5)
    check("a dead thread counts as missing values", made.read_all(), {})
    made.poll = real
    made.supervise()
    check("and is started again", (made._thread.is_alive(), made.restarts), (True, 1))
    check("with values", wait_until(lambda: made.read_all() != {}))
    made.stop()


def test_drives_without_a_slot_keep_their_names() -> None:
    print("drives without a slot")
    place = folder()
    program = fake_arcconf(place)
    made = arcconf.ArcconfSensors(dict(config.default_config()["storage"], command=program))
    put(place + "/drives.txt", drive_report({1: 41, 2: 55}, slots=False))
    made.poll()
    check("two", made.read_all(), {"arcconf:1:c0d0": 41.0, "arcconf:1:c0d1": 55.0,
                                   "arcconf:1:max": 55.0})
    put(place + "/drives.txt", drive_report({2: 55}, slots=False))
    made.poll()
    check("the second keeps its name", made.read_all(),
          {"arcconf:1:c0d1": 55.0, "arcconf:1:max": 55.0})


if __name__ == "__main__":
    import selftest
    sys.exit(selftest.main(["test_files"]))
