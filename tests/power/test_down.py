#!/usr/bin/python3 -I
"""Reboot, Halt and Shut down on the System page, with the real hotspot program, setup service and pages under a real
systemd: is the command run, once, and is nobody cut off?

NOTHING IS EVER REBOOTED, HALTED OR SWITCHED OFF, and no command that does so is run, in this container either:

  - before any service of the unit starts, systemctl is replaced by a stand-in (SYSTEMCTL). What works a unit it passes
    on to the real one; what would take a machine down it writes into a notebook, and that is all it does with it;
  - the targets and services that such a command would start are masked besides;
  - setUpModule() looks whether all that is there (it reads, it does not try), and no test runs without it.

Everything else is as in tests/apply: its unit.py (the unit), reflector.py (who it is connected to), fakehw.c (its board).
Only ever in the container that tests/power/run starts.
"""
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "apply"))
import test_rig as base                                                # noqa: E402
import unit                                                            # noqa: E402
from unit import FRONT, HOTSPOT, SETTINGS, Through, board, get, keyed, now_ms, pid, put, sh, show, wait   # noqa: E402

BOOK, REAL = "/run/rig-power", "/opt/rig-power/systemctl"
REQUEST, ANSWER = "/run/smartspot-setup/standby", "/run/smartspotd/standby"
OLD = unit.RIG + "/old-smartspotd"          # the program from before this, when there is one: tests/power/run
ARGV = {"reboot": "reboot", "halt": "halt", "shutdown": "poweroff"}
MASKED = ["reboot.target", "halt.target", "poweroff.target", "kexec.target", "soft-reboot.target", "shutdown.target.wants", "rescue.target", "emergency.target",
          "systemd-reboot.service", "systemd-halt.service", "systemd-poweroff.service", "systemd-kexec.service", "systemd-soft-reboot.service"]
SYSTEMCTL = """#!/bin/sh
# STAND-IN of tests/power/test_down.py: never takes anything down
book=%s
note=
for a in "$@"; do case $a in
*reboot*|*halt*|*poweroff*|*shutdown*|*kexec*|*.target|-f*|--force) note=1 ;;
start|stop|restart|try-restart|kill|show|is-active|is-enabled|is-system-running|reset-failed|daemon-reload|status|list-*|cat|enable|disable|mask|unmask) ;;
--no-block|--now|--quiet|--value|--version|-p*|-s|[A-Z]*|*.service|*.timer|*.socket) ;;
*) note=1 ;;
esac; done
if [ -n "$note" ]; then
    up=$(python3 -I -S -c 'import time; print("%%.3f" %% time.clock_gettime(time.CLOCK_MONOTONIC))')
    printf '%%s uid=%%s by=%%s argv=%%s\\n' "$up" "$(id -u)" "$(tr '\\0' ' ' </proc/$PPID/cmdline | sed 's/ /_/g')" "$*" >>$book/notes
    [ ! -e $book/takes ] || sleep "$(cat $book/takes)"
    [ ! -e $book/says ] || { echo "made up: no" >&2; exit "$(cat $book/says)"; }
    exit 0
fi
exec %s "$@"
""" % (BOOK, REAL)
SLOWLY = """import os, sys, time, wave
if os.path.exists("%s/speaks"): time.sleep(4)
w = wave.open(sys.argv[1], "wb")
w.setparams((1, 2, 16000, 0, "NONE", ""))
w.writeframes(b"\\x00\\x10" * 8000)
""" % BOOK
STUB = "#!/bin/sh\necho \"direct: $0 $*\" >>%s/notes\nexit 1\n" % BOOK


def stand_in():
    """Before anything of the unit is started."""
    if not os.path.exists(REAL):
        os.makedirs(os.path.dirname(REAL))
        shutil.copy2("/usr/bin/systemctl", REAL)
    put("/usr/bin/systemctl", SYSTEMCTL, 0o755)
    for name in ("reboot", "halt", "poweroff", "shutdown", "telinit", "init", "runlevel"):
        for d in ("/usr/sbin/", "/usr/bin/"):
            if os.path.lexists(d + name):
                os.remove(d + name)
                put(d + name, STUB, 0o755)
    for u in MASKED:
        if not u.endswith(".wants") and not os.path.lexists("/etc/systemd/system/" + u):
            os.symlink("/dev/null", "/etc/systemd/system/" + u)
    sh(REAL, "daemon-reload")
    safe()
    os.makedirs(BOOK, exist_ok=True)


def setUpModule():
    unit.need()
    stand_in()
    forget, unit.forget = unit.forget, lambda: (forget(), forget_power())
    base.setUpModule()


def safe():
    """Looks; does not try."""
    for path in ("/usr/bin/systemctl", "/bin/systemctl"):
        if get(path) != SYSTEMCTL:
            sys.exit("no stand-in at " + path)
    for d in ("/usr/sbin/", "/sbin/"):
        if os.path.lexists(d + "systemctl"):
            sys.exit("another systemctl in " + d)
    for u in MASKED:
        if not u.endswith(".wants") and sh(REAL, "show", "-pLoadState", "--value", u).strip() != "masked":
            sys.exit(u + " is not masked")


def forget_power():
    for f in ("notes", "takes", "says", "speaks"):
        if os.path.exists(BOOK + "/" + f):
            os.remove(BOOK + "/" + f)
    if os.path.exists(unit.STATE):
        state = json.loads(get(unit.STATE))
        if state.pop("power", None) is not None:
            put(unit.STATE, json.dumps(state), 0o600)


def notes():
    """[(ms, uid, by whom, what)] of everything that would have taken the unit down."""
    out = []
    for line in get(BOOK + "/notes").splitlines():
        m = re.fullmatch(r"([0-9.]+) uid=(\d+) by=(\S*) argv=(.*)", line)
        out.append((int(float(m.group(1)) * 1000), int(m.group(2)), m.group(3), m.group(4)) if m else (0, -1, "", line))
    return out


def answer():
    return dict(x.split("=", 1) for x in get(ANSWER).splitlines() if "=" in x)


class Power(base.Rig):
    def setUp(self):
        super().setUp()
        self.assertEqual(notes(), [])
        self.assertEqual((answer().get("state"), answer().get("pid")), ("open", str(pid())))
        self.page.links()                   # its token
        base.Radio.voice(self, -12)         # who transmits here says something: a tone would not be passed on

    def book(self, **more):
        for k, v in more.items():
            put(BOOK + "/" + k, "%s\n" % v)

    def choose(self, do):
        status, head, text = self.page.http("POST", "/power", {"token": self.page.token, "do": do})
        self.assertEqual((status, head.get("location")), (303, "/setup/power"), text)
        status, _, text = self.page.http("GET", "/setup/power")
        self.assertEqual(status, 200)
        return re.search(r"name=ticket value='([0-9a-f]{32})'", text).group(1)

    def yes(self, do, ticket=None):
        ticket = ticket or self.choose(do)
        time.sleep(1.2)
        self.asked = now_ms()
        return self.page.http("POST", "/power-confirm", {"token": self.page.token, "do": do, "ticket": ticket})

    def done(self, do, **more):
        self.book(**more)
        before = len(notes())
        status, _, text = self.yes(do)
        self.assertEqual(status, 200, text)
        self.assertTrue(wait(lambda: len(notes()) > before, 5, 0.02), "it was not run")
        return text

    def flash(self):
        m = re.search(r"<div class='msg( err)?'>(.*?)</div>", self.page.http("GET", "/setup/")[2])
        return m.group(2) if m else None

    def refused(self, do, part):
        status, head, text = self.yes(do)
        self.assertEqual((status, head.get("location")), (303, "/setup/"), text)
        said = self.flash()
        self.assertIn(part, said)
        time.sleep(0.5)
        self.assertEqual(notes(), [])
        return said

    def said_there(self):
        """What Power on the System page says about the last time."""
        return re.sub(r"<[^>]+>", "", self.page.http("GET", "/setup/")[2].split("<h2>Power</h2>")[1])

    def somebody(self, seconds=2):
        """Somebody talks on the network, and then somebody here: (how often the transmitter was keyed, audio packets that went out)."""
        t = now_ms()
        self.reflector.talk(91, seconds)
        time.sleep(1.2)
        heard = self.reflector.heard
        unit.squelch(True)
        time.sleep(seconds)
        unit.squelch(False)
        time.sleep(1)
        return len(keyed(t)), self.reflector.heard - heard

    def closed(self):
        self.assertEqual(answer()["state"], "held")
        self.assertEqual(self.somebody(), (0, 0), "somebody began an over in a unit that goes down")

    def is_open(self, seconds=3):
        self.assertTrue(wait(lambda: answer().get("state") in ("open", "busy"), seconds), "the hotspot stays silent: %s" % answer())
        ptt, out = self.somebody()
        self.assertEqual(ptt, 1)
        self.assertGreater(out, 20)


class Once(Power):
    def test_each_of_the_three_is_its_command_run_once_by_the_setup_service(self):
        """The stand-in says no each time, so that the next one can be asked for."""
        for n, (do, verb) in enumerate(ARGV.items()):
            with self.subTest(do):
                text = self.done(do, says=1)
                self.assertIn({"reboot": "The unit reboots", "halt": "The unit halts", "shutdown": "The unit shuts down"}[do], text)
                book = notes()
                self.assertEqual([x[3] for x in book], list(ARGV.values())[:n + 1])
                self.assertEqual(book[-1][1], 0)
                self.assertIn("smartspot-setupd", book[-1][2])
                print("      %s: %d ms from the yes to the command" % (verb, book[-1][0] - self.asked), flush=True)
                self.assertTrue(wait(lambda: "did not take it" in self.said_there() and answer()["state"] == "open", 5))
                self.is_open()
        self.assertEqual((pid(), show("NRestarts"), self.new_logins()), (self.pid, "0", []), "the hotspot program was touched")
        rec = json.loads(get(unit.STATE))["power"]
        self.assertEqual([(x["do"], x["state"]) for x in rec], [(d, "failed") for d in ARGV])
        log = unit.journal(unit="smartspot-setup.service")
        for verb in ARGV.values():
            self.assertIn("systemctl " + verb, log)
        for secret in (json.loads(get(unit.STATE))["claim"], self.page.token, self.page.cookie.split("=")[1]):
            self.assertNotIn(secret, log)

    def test_the_same_yes_again_does_nothing(self):
        ticket = self.choose("shutdown")
        out = []
        time.sleep(1.2)
        form = {"token": self.page.token, "do": "shutdown", "ticket": ticket}
        threads = [threading.Thread(target=lambda: out.append(self.page.http("POST", "/power-confirm", form)[::2])) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({s for s, _ in out}, {200})
        self.assertEqual(len({x for _, x in out}), 1)
        for _ in range(3):
            self.assertEqual(self.page.http("POST", "/power-confirm", form)[0], 200)
        self.assertEqual(self.page.http("GET", "/power-confirm")[0], 404)
        self.assertIn("already", self.refused_again("reboot"))
        self.assertEqual([x[3] for x in notes()], ["poweroff"])

    def refused_again(self, do):
        status, head, _ = self.yes(do)
        self.assertEqual((status, head.get("location")), (303, "/setup/"))
        return self.flash()

    def test_through_the_owners_https_frontend(self):
        """Its door is on the unit alone; what comes in there is what comes in from the house, and the answer gets its second."""
        was = get(SETTINGS)
        self.addCleanup(put, SETTINGS, was)
        put(SETTINGS, was + "\nhttps_frontend_host = %s\n" % FRONT)
        sh("systemctl", "restart", "smartspot-setup.service")

        def in_there():
            try:
                return Through(self.house).sign_in()
            except (OSError, AttributeError, AssertionError):
                return None

        self.page = wait(in_there, 60, 0.5)
        self.assertTrue(self.page, "nobody can sign in through the frontend")
        self.page.links()
        for n, (do, verb) in enumerate(ARGV.items()):
            with self.subTest(do):
                self.done(do, says=1)
                self.assertEqual([x[3] for x in notes()], list(ARGV.values())[:n + 1])
                self.assertGreater(notes()[-1][0] - self.asked, 1000, "it was not given the time to arrive")
                print("      %s: %d ms from the yes to the command" % (verb, notes()[-1][0] - self.asked), flush=True)
                self.assertTrue(wait(lambda: "did not take it" in self.said_there() and answer()["state"] == "open", 5))
        self.is_open()
        self.assertRaises(OSError, self.house.connect, 8443)
        self.assertEqual((pid(), show("NRestarts")), (self.pid, "0"), "the hotspot program was touched")

    def test_no_and_to_look_do_nothing(self):
        for do in ARGV:
            ticket = self.choose(do)
            for path in ("/power", "/power-confirm", "/power-cancel", "/reboot", "/setup/power", "/setup/"):
                self.page.http("GET", path + "?do=%s&ticket=%s&token=%s" % (do, ticket, self.page.token))
            time.sleep(1.2)
            status, head, _ = self.page.http("POST", "/power-cancel", {"token": self.page.token, "ticket": ticket})
            self.assertEqual((status, head.get("location")), (303, "/setup/"))
            self.assertEqual(self.flash(), "Nothing was done: the unit stays as it is.")
            self.assertEqual(self.page.http("POST", "/power-confirm", {"token": self.page.token, "do": do, "ticket": ticket})[0], 303)
        self.assertEqual(unit.Page(self.house).http("POST", "/power-confirm", {"token": self.page.token, "do": do, "ticket": ticket})[0], 403)
        self.assertEqual((notes(), os.path.exists(REQUEST), answer()["word"]), ([], False, ""), "the hotspot program was asked for that")
        self.is_open()


class NobodyIsCutOff(Power):
    def test_not_while_somebody_talks_on_the_network(self):
        t = now_ms()
        talk = threading.Thread(target=self.reflector.talk, args=(91, 7))
        talk.start()
        self.assertTrue(wait(lambda: keyed(t), 5))
        print("      %s" % self.refused("shutdown", "Nothing was done: the hotspot is transmitting."), flush=True)
        self.assertEqual([w for _, w in board(t) if w.startswith("ptt")], ["ptt 1"], "the over was cut off")
        talk.join()
        self.assertTrue(wait(lambda: [w for _, w in board(t) if w.startswith("ptt")] == ["ptt 1", "ptt 0"], 5))
        on, off = [x for x, w in board(t) if w.startswith("ptt")]
        self.assertGreater(off - on, 6500)
        time.sleep(3)
        self.assertEqual(notes(), [], "it was kept for later")
        self.is_open()

    def test_not_while_somebody_talks_here(self):
        heard = self.reflector.heard
        unit.squelch(True)
        self.assertTrue(wait(lambda: self.reflector.heard > heard + 10, 5))
        print("      %s" % self.refused("reboot", "Nothing was done: somebody is talking."), flush=True)
        heard = self.reflector.heard
        time.sleep(1)
        self.assertGreater(self.reflector.heard, heard + 20, "the over was cut off")
        unit.squelch(False)
        time.sleep(3)
        self.assertEqual(notes(), [])
        self.is_open()

    def test_an_over_that_wants_to_begin_in_between_does_not(self):
        """From the answer of the hotspot program until it is stopped, however long the unit takes."""
        self.book(takes=4)
        t0 = now_ms()
        began = []

        def begin():
            if wait(lambda: answer().get("state") == "held", 15, 0.002):
                began.append(now_ms())
                unit.squelch(True)
                self.reflector.talk(91, 8)

        other = threading.Thread(target=begin)
        ticket = self.choose("reboot")
        other.start()
        heard = self.reflector.heard
        self.assertEqual(self.yes("reboot", ticket)[0], 200)
        self.assertTrue(wait(notes, 5, 0.02))
        self.assertLess(began[0], notes()[0][0] + 20, "this test is about an over that begins before the command")
        time.sleep(5)
        sh("systemctl", "stop", HOTSPOT)                            # as the unit does that goes down
        other.join()
        unit.squelch(False)
        self.assertEqual(keyed(t0), [], "the transmitter was keyed, and cut off")
        self.assertEqual(self.reflector.heard, heard, "an over from here went out, and was cut off")
        self.assertEqual(len(notes()), 1)
        print("      the channel was closed %d ms before the command" % (notes()[0][0] - began[0]), flush=True)

    def test_what_it_is_about_to_say_is_said_first(self):
        """Speech is made before it goes on the air, and that takes a moment: nothing is heard, and nothing stands in a queue."""
        put("/opt/rig-power/slowly.py", SLOWLY, 0o755)
        base.Radio.again(self, unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = voice\ntts_cmd = /usr/bin/python3 -I /opt/rig-power/slowly.py {wav} {text}\n"))
        self.book(speaks=1)
        hot, ticket = unit.Control(), self.choose("halt")
        time.sleep(1.2)
        t = now_ms()
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        time.sleep(0.5)
        status, head, _ = self.page.http("POST", "/power-confirm", {"token": self.page.token, "do": "halt", "ticket": ticket})
        self.assertEqual((keyed(t), notes()), ([], []), "this test is about what is not on the air yet")
        self.assertEqual((status, head.get("location")), (303, "/setup/"))
        self.assertIn("the hotspot is saying something", self.flash())
        self.assertTrue(wait(lambda: keyed(t), 10), "it was not said")

    def test_a_message_that_waits_is_nobody_who_talks(self):
        """A talkgroup is selected, and the link is lost: that is said when the talkgroup is not in use any more, however long it
        takes until then. Until then nothing is on the air, and nobody would be cut off."""
        hot, ticket = unit.Control(), self.choose("halt")
        time.sleep(1.2)
        t = now_ms()
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        self.assertTrue(wait(lambda: keyed(t), 5, 0.02))            # it says what was selected: that is one that does not wait
        status, head, _ = self.page.http("POST", "/power-confirm", {"token": self.page.token, "do": "halt", "ticket": ticket})
        self.assertEqual((status, head.get("location")), (303, "/setup/"))
        self.assertIn("the hotspot is saying something", self.flash())
        self.silent(since=t)
        self.assertEqual(notes(), [])
        key, t = self.reflector.keys.pop("Q0AAA"), now_ms()
        self.addCleanup(self.reflector.keys.__setitem__, "Q0AAA", key)
        self.reflector.drop()
        self.assertTrue(wait(lambda: not hot.ask("get_state")["result"]["links"][0]["connected"], 5))
        time.sleep(0.5)
        self.done("reboot", says=1)
        self.assertEqual((keyed(t), hot.selected()["target"]), ([], 23), "this test is about a message that still waits")
        self.assertTrue(wait(lambda: keyed(t), 60), "it was not said later either")

    def test_a_tone_goes_on_and_none_begins_while_the_channel_is_closed(self):
        """Somebody sets the output level by one, for five minutes at most: a yes to Halt on another page is a no, and does not end it."""
        base.Radio.again(self, unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = on\n"))
        other = self.signed_in()

        def ptt(since):
            return [w for _, w in board(since) if w.startswith("ptt")]

        for mode in ("one", "two"):
            with self.subTest(mode):
                t = now_ms()
                num = other.set_radio("test-start", {"ready": True, "mode": mode})[1]["id"]
                over = threading.Event()

                def watch(num=num, over=over):
                    while not over.wait(0.5):
                        other.set_radio("test-keep", {"id": num})

                watching = threading.Thread(target=watch)
                watching.start()
                try:
                    self.refused("halt", "the radio is being set, tested or calibrated")
                    time.sleep(2)
                    self.assertEqual((ptt(t), self.page.radio()["test"]["mode"]), (["ptt 1"], mode), "the tone was cut off")
                finally:
                    over.set()
                    watching.join()
                self.assertTrue(self.page.set_radio("test-stop", {})[1]["ok"])
                self.assertTrue(wait(lambda t=t: ptt(t) == ["ptt 1", "ptt 0"], 5), ptt(t))
                time.sleep(3)
                self.assertEqual(notes(), [], "it was kept for later")
        self.done("halt")
        t = now_ms()
        self.assertEqual(self.page.set_radio("channel", base.Radio.CH)[1]["ok"], False)
        for mode in ("one", "two"):
            self.assertEqual(other.set_radio("test-start", {"ready": True, "mode": mode})[1]["ok"], False)
        self.closed()
        self.assertEqual(ptt(t), [])


class Meanwhile(Power):
    """The command was run, and the unit takes its time, or does not go down at all."""

    def test_the_channel_stays_closed_and_opens_by_itself_when_the_unit_stays(self):
        self.done("reboot")
        t = notes()[0][0]
        self.closed()
        sh("systemctl", "restart", "smartspot-setup.service")       # its directory goes away, as in a unit that goes down
        self.assertFalse(os.path.exists(REQUEST))
        self.closed()
        os.kill(pid(), signal.SIGKILL)                              # systemd starts it again: the directory is there again, the request is not
        self.assertTrue(wait(lambda: answer().get("pid") == str(pid()) and pid() != self.pid, 15))
        self.page = wait(self.signed_in, 60, 0.5)
        self.page.links()
        self.assertIn("already", Once.refused_again(self, "halt"), "the setup service has forgotten that the unit is on its way")
        self.assertTrue(wait(lambda: "still running" in self.said_there(), 120, 1))
        print("      %.0f s after the command the page says that the unit is still there" % ((now_ms() - t) / 1000), flush=True)
        self.is_open()
        self.assertEqual([x[3] for x in notes()], ["reboot"], "tried again")

    def test_a_program_that_is_started_in_a_unit_that_goes_down_begins_closed(self):
        self.done("shutdown")
        t = now_ms()
        os.kill(pid(), signal.SIGKILL)
        self.assertTrue(wait(lambda: self.starts() and answer().get("pid") == str(pid()), 15))
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0AAA"], 30))
        self.closed()
        self.assertEqual(keyed(t), [], "it announced itself")
        until = int(get(REQUEST).split()[1])
        self.assertTrue(wait(lambda: answer()["state"] == "open", (until - now_ms()) / 1000 + 2))
        self.assertLess(abs(now_ms() - until), 1500)
        print("      closed for %.0f s after its start" % ((now_ms() - t) / 1000), flush=True)
        self.is_open()

    def test_a_browser_that_is_gone_before_it_was_told(self):
        ticket = self.choose("halt")
        time.sleep(1.2)
        body = "token=%s&do=halt&ticket=%s" % (self.page.token, ticket)
        s = self.house.connect()
        s.sendall(("POST /power-confirm HTTP/1.0\r\nHost: %s\r\nOrigin: http://%s\r\nCookie: %s\r\nContent-Length: %d\r\n\r\n%s" % (
            unit.UNIT, unit.UNIT, self.page.cookie, len(body), body)).encode())
        s.close()
        self.assertTrue(wait(lambda: answer()["word"], 5, 0.01), "this test is about one that was about to happen")
        time.sleep(2)
        self.assertEqual(notes(), [])
        self.is_open()
        self.assertIn("it was not done", self.said_there())


class Without(Power):
    """The hotspot program does not run, or not as it should."""

    def test_when_it_was_stopped(self):
        sh("systemctl", "stop", HOTSPOT)
        for do in ARGV:
            self.done(do, says=1)
            self.assertTrue(wait(lambda: "did not take it" in self.said_there(), 5))
        self.assertEqual([x[3] for x in notes()], list(ARGV.values()))
        self.assertEqual(show("ActiveState"), "inactive", "it was started")

    def test_when_it_does_not_stay_up(self):
        good = get(unit.CONF)
        unit.configure(good.replace("serial_port   = /run/fakehw/serial", "serial_port   = /dev/nothing-there"))
        sh("systemctl", "restart", HOTSPOT)
        self.assertTrue(wait(lambda: int(show("NRestarts")) >= 2, 20), "this test is about one that is started again and again")
        self.done("reboot")
        t = now_ms()
        unit.configure(good)                                        # and now it would stay up
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0AAA"], 30))
        self.closed()
        self.assertEqual(keyed(t), [])

    def test_what_a_calibration_has_left_closed_stays_closed_when_the_unit_stays_up(self):
        """The hold ends by itself; that the codec still has the gain of a calibration does not."""
        jam = unit.BOARD + "/jam"
        put(unit.BOARD + "/gain", "33\n", 0o666)
        base.Radio.again(self, unit.CONFIG)
        self.assertTrue(self.page.set_radio("cal-start", {})[1]["ok"])
        self.addCleanup(lambda: os.path.exists(jam) and os.remove(jam))
        put(jam, "", 0o666)
        sh("systemctl", "stop", HOTSPOT)                            # in the middle of it, and the codec does not take its gain back
        put(REQUEST, "0123456789abcdef %d\n" % (now_ms() + 8000))
        sh("systemctl", "start", HOTSPOT)
        self.assertTrue(wait(lambda: answer().get("state") == "held", 5, 0.02), "this test is about a program that is started meanwhile")
        self.assertTrue(wait(lambda: answer()["state"] == "open", 12))
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0AAA"], 30))
        self.assertEqual((base.Radio.gain(self), self.somebody()), (80, (0, 0)), "somebody went through at the gain of a calibration")
        os.remove(jam)
        self.assertTrue(wait(lambda: base.Radio.gain(self) == 33 and self.page.radio()["quiet"], 30))
        self.is_open()

    @unittest.skipUnless(os.path.exists(OLD), "no older program here")
    def test_one_from_before_is_not_taken_for_a_quiet_one(self):
        """The pages are new already and the program that runs is not: in the middle of an update, or with half of it taken back."""
        new = unit.RIG + "/smartspotd"
        self.addCleanup(self.program, new)
        self.program(OLD)
        self.again("stop", "start")
        self.assertFalse(os.path.exists(ANSWER))
        print("      %s" % self.refused("shutdown", "does not know this yet"), flush=True)
        ptt, out = self.somebody()
        self.assertTrue(ptt == 1 and out > 20, (ptt, out))
        self.program(new)
        self.refused("shutdown", "does not know this yet")          # installed is not started
        self.again("restart")
        self.done("shutdown", says=1)
        self.is_open()
        self.forget_book()
        self.program(OLD)                                           # taken back: started again by hand, what the new one wrote is still there
        self.again("restart")
        self.assertEqual(answer()["state"], "open")
        self.assertNotEqual(answer()["pid"], str(pid()))
        self.refused("shutdown", "does not know this yet")

    @staticmethod
    def program(path):
        shutil.copy2(path, "/usr/local/sbin/smartspotd.rig")
        os.replace("/usr/local/sbin/smartspotd.rig", "/usr/local/sbin/smartspotd")

    @staticmethod
    def forget_book():
        for f in ("notes", "says"):
            os.remove(BOOK + "/" + f)

    def again(self, *verbs):
        t = now_ms()
        for verb in verbs:
            sh("systemctl", verb, HOTSPOT)
        self.silent(since=t)
        time.sleep(1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
