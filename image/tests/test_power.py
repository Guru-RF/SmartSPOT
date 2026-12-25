#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Reboot, Halt and Shut down on the System page: for who is signed in on the unit's own network or through the owner's HTTPS
frontend, once for every time it was chosen and confirmed, with the channel closed first, and for nobody and nothing else.

  Asked   the controller (setup/smartspot_setup/power.py) on a simulated unit: which command each word is, and that
          there is no other; when it says no; what it does when the hotspot program or systemd does not do its part;
          what is written down.
  Go      the same over its socket: nothing happens before who asked has said that the browser was told.
  Pages   the pages over HTTP: the three choices, the question, yes and no, and everything that must not count as a yes.
  Frontend  all of that once more the way it comes through an HTTPS frontend of the owner's, and what is special about one.
  Same    the words, paths and times that the hotspot program, the controller and the pages share are the same.

NOTHING HERE CAN SWITCH ANYTHING OFF. The controller runs on a simulated unit (sim.py), which starts no program at
all; what would be systemctl reboot, halt and poweroff goes to Systemd below, which writes the words down. Systemd also
fails the test for any other command that could take a machine down.

The hotspot program's own half (src/standby.c) is tested in tests/power, by itself and as the whole program under a real
systemd, where those commands are a stand-in too.

Every callsign, code and address is made up.
"""
import contextlib
import hashlib
import io
import json
import os
import re
import socket
import stat
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
from sim import Hotspot                                            # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import daemon, portal, power, powerpage       # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
ARGV = {"reboot": ["systemctl", "reboot"], "halt": ["systemctl", "halt"], "shutdown": ["systemctl", "poweroff"]}       # written out: not read from the code
BUSY = ("receiving", "call", "sending", "power", "tuning", "echo", "radio", "announcing", "connecting")     # engine_busy(): somebody would be cut off
IDLE = ("", "selection", "quiet")                           # ... and here nobody is: it only was in use a moment ago
DOWN = re.compile(r"reboot|halt|poweroff|shutdown|kexec|suspend|hibernate|hybrid|sleep|rescue|emergency|isolate|exit|switch-root|telinit|init\b", re.I)
BOOT = "/proc/sys/kernel/random/boot_id"
ID = "0123456789abcdef0123456789abcdef"
FRONT = "unit.tail0000.ts.net"                              # the one name of an HTTPS frontend


def number(i):
    return hashlib.sha256(b"made up %d" % i).hexdigest()[:32]


class Systemd:
    """What stands for systemd where the unit would go down: it writes down how it was called, and does nothing."""

    def __init__(self, tc, world):
        self.calls, self.says, self.then = [], (0, "", ""), None    # then: what else happens at that moment
        real = world.run

        def run(cmd, data=None):
            if cmd in ARGV.values():
                self.calls.append(list(cmd))
                world.calls.append((list(cmd), data is not None))
                if self.then:
                    self.then()
                return self.says
            tc.assertFalse([w for w in cmd if DOWN.search(str(w))], "a command that could take a machine down: %s" % cmd)
            return real(cmd, data)

        world.run = run


class Board(Hotspot):
    """The hotspot program (sim.py), and what it does with a request to close the channel: as src/standby.c does, which
    looks ten times a second. Here it looks whenever the controller waits, and when somebody asks what it has done."""

    ASK, SAY = "/run/smartspot-setup/standby", "/run/smartspotd/standby"

    def __init__(self, world, knows=True, stands=True):
        super().__init__(world, knows)
        self.stands = stands                        # False: a program from before it could close the channel
        self.deaf = False                           # it looks at nothing (it hangs)
        self.word, self.until, self.job = "", 0, ""
        self.seen = []                              # every request that counted, and the answer: (word, "held" or why not)

    def say_standby(self, state, why=""):
        with open(self.world.p(self.SAY + ".new"), "w", encoding="utf-8") as f:
            f.write("pid=%d\nword=%s\nstate=%s\nwhy=%s\n" % (self.pid, self.word, state, why))
        os.replace(self.world.p(self.SAY + ".new"), self.world.p(self.SAY))

    def _say(self, state, why=""):
        super()._say(state, why)
        if state == "starting" and self.stands:     # the first thing it does, also when it is to end right after
            self.word, self.until = "", 0
            word, until = self.asked()
            if word:                                # started while the unit is going down: closed from its first moment
                self.word, self.until = word, until
                self.seen.append((word, "held"))
            self.say_standby("held" if word else "open")

    def asked(self):
        m = re.fullmatch(r"([A-Za-z0-9_-]{8,64}) ([0-9]{1,19})\n", self._read(self.ASK))
        now = self.world.now * 1000
        return (m.group(1), int(m.group(2))) if m and now < int(m.group(2)) <= now + 120000 else ("", 0)

    def closed(self):
        self.look()
        return self.until > self.world.now * 1000

    def look(self):
        if self.state != "active" or not self.stands or self.deaf:
            return
        now, held = self.world.now * 1000, self.until
        if held and (now >= held or self._read(self.ASK) == self.word + " 0\n"):
            self.until = held = 0
            self.say_standby("open")
        word, until = self.asked()
        if not word or word == self.word:
            return
        self.word = word
        if held or self.busy in IDLE:
            self.until = until
            self.seen.append((word, "held"))
            self.say_standby("held")
        else:
            self.seen.append((word, self.busy))
            self.say_standby("busy", self.busy)

    def show(self):
        return dict(super().show(), Job=self.job, ExecMainPID=str(0 if self.state in ("inactive", "failed") else self.pid))


def unit(tc, hotspot=True, conf="", **kw):
    """A simulated unit on a cable, its controller, and the two stand-ins; the hotspot program runs and nobody talks."""
    b = Bench(tc, ethernet=True, callsign="ON0TST-HS", conf=conf)
    b.world.cable = True
    boot(b, 1)
    b.boot()
    ready(tc, b, hotspot, **kw)
    b.until(lambda: b.state == "online" and b.c.net.lan, 30, "online on the cable")
    b.run(30)
    b.world.calls.clear()
    b.logs.clear()
    return b


def boot(b, n):
    """The kernel's number for this start of the unit."""
    os.makedirs(os.path.dirname(b.env.p(BOOT)), exist_ok=True)
    with open(b.env.p(BOOT), "w", encoding="ascii") as f:
        f.write("00000000-0000-4000-8000-%012d\n" % n)


def ready(tc, b, hotspot=True, **kw):
    """The stand-ins for a controller that was just started."""
    tc.systemd = Systemd(tc, b.world)
    tc.hot = Board(b.world, **kw)
    if hotspot:
        tc.hot.start()
    waits(tc, b)


def waits(tc, b):
    def sleep(seconds):                             # the controller waits: that is when others get to do something
        tc.slept += seconds
        b.world.now += seconds
        tc.hot.look()
        if tc.meanwhile:
            tc.meanwhile()

    tc.slept, tc.meanwhile = 0, None
    b.c.power.sleep = sleep


def said(b):
    return (b.c.state.get("power") or [{}])[-1]


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Asked(unittest.TestCase):
    def setUp(self):
        self.b = unit(self)

    def ask(self, do="reboot", num=None, **more):
        """A request, and nothing after it: what the controller answers, with the channel closed if that was a yes."""
        self.n = getattr(self, "n", 0) + 1
        return self.b.ask(dict({"op": "power", "do": do, "id": num or number(self.n)}, **more))

    def yes(self, do="reboot", **kw):
        ans = self.ask(do, **kw)
        self.assertEqual(ans, {"ok": True})
        self.assertEqual(self.systemd.calls, [], "before anybody was told")
        self.b.c.power.done(True)

    def no(self, part, do="reboot", **kw):
        """It was refused with that in its reason, nothing was run, and the channel is open."""
        ans = self.ask(do, **kw)
        self.assertIs(ans["ok"], False, ans)
        self.assertIn(part, ans["error"])
        self.b.c.power.done(True)                   # whatever the other side says then
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed(), "the channel stays closed after a refusal")
        return ans["error"]

    # ---- what is done

    def test_each_word_is_one_command_and_that_is_all_that_is_run(self):
        for do, argv in ARGV.items():
            with self.subTest(do=do):
                self.b = unit(self)
                self.yes(do)
                self.assertEqual(self.systemd.calls, [argv])
                told = [c for c, _ in self.b.world.calls if c[0] == "systemctl" and c[1] not in ("show", "is-active")]
                self.assertEqual(told, [argv], "something else was told to systemd")
                self.b.run(600)
                self.b.c.power.done(True)
                self.assertEqual(self.systemd.calls, [argv], "a second time")
        self.assertEqual({k: list(v) for k, v in power.COMMANDS.items()}, ARGV)

    def test_nothing_else_can_be_asked(self):
        bad = ["", "Reboot", "REBOOT", "reboot ", " reboot", "reboot\n", "poweroff", "power-off", "restart", "kexec", "soft-reboot", "suspend", "exit", "reboot --force",
               "reboot;halt", "$(reboot)", "systemctl reboot", "halt\x00", "reboot,halt", "0", "x" * 5000, None, True, 1, 0, ["reboot"], {"do": "reboot"}]
        for do in bad:
            with self.subTest(do=str(do)[:40]):
                self.assertEqual(self.no("Bad request", do), "Bad request")
        for req in ({"op": "power"}, {"op": "power", "do": "reboot"}, {"op": "power", "id": ID}, {"op": "power", "do": "reboot", "id": ID, "force": True},
                    {"op": "power", "do": "reboot", "id": ID, "args": ["--force"]}, {"op": "power", "do": "reboot", "id": ID, "go": True},
                    {"op": "power-go", "do": "reboot", "id": ID}, {"op": "reboot"}, {"op": "halt"}, {"op": "poweroff"}, {"op": "shutdown"}, {"op": "systemctl", "args": ["reboot"]},
                    {"op": "Power", "do": "reboot", "id": ID}):
            with self.subTest(req=str(req)):
                ans = self.b.ask(req)
                self.assertEqual((ans["ok"], ans["error"]), (False, "Bad request"))
        for num in ("", "x", "0" * 15, "0" * 65, "../../etc/passwd", "0123456789abcde\n", "0123456789abcdef 0123456789abcdef", None, 5, ["a" * 32], True):
            with self.subTest(id=str(num)):
                ans = self.b.ask({"op": "power", "do": "reboot", "id": num})
                self.assertEqual((ans["ok"], ans["error"]), (False, "Bad request"))
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(self.hot.seen, [], "the hotspot program was asked for something that is no request")
        self.assertIsNone(self.b.c.state.get("power"), "and it was written down as one")

    def test_no_other_request_takes_the_unit_down(self):
        for req in ({"op": "status"}, {"op": "ping"}, {"op": "retry"}, {"op": "links-get"}, {"op": "radio-get"}, {"op": "buttons-get"}, {"op": "callsign", "callsign": "ON0TST-HS"},
                    {"op": "claim-check", "code": "no such code here"}, {"op": "setup-ap", "on": "yes"}):
            self.b.ask(req)
            self.b.c.power.done(True)               # as if its sender had gone on with the one word that a power action waits for
        self.b.run(120)
        self.assertEqual(self.systemd.calls, [])

    def test_the_channel_is_closed_before_and_stays_so(self):
        at = {}

        def then():
            at.update(closed=self.hot.closed(), until=self.hot.until / 1000 - self.b.world.now, record=json.loads(self.b.read("/var/lib/smartspot-setup/state.json"))["power"][-1])

        self.systemd.then = then
        self.assertEqual(self.ask("shutdown"), {"ok": True})
        self.assertTrue(self.hot.closed(), "it said yes with the channel open")
        self.hot.busy = "receiving"                 # somebody transmits from here on: it stays here, and is nothing that could be cut
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        self.assertIs(at["closed"], True)
        self.assertGreater(at["until"], 60, "not for as long as it may take to go down")
        self.assertEqual((at["record"]["do"], at["record"]["state"]), ("shutdown", "asked"), "written down before: there may be no time after it")
        self.assertTrue(self.hot.closed())

    def test_nothing_happens_when_who_asked_is_gone(self):
        self.assertTrue(self.ask()["ok"])
        self.assertTrue(self.hot.closed())
        self.b.c.power.done(False)
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed(), "the hotspot stays silent for nothing")
        self.b.c.power.done(True)
        self.b.run(300)
        self.assertEqual(self.systemd.calls, [], "it was kept for later")
        self.assertEqual((said(self.b)["do"], said(self.b)["state"]), ("reboot", "not"), "whoever confirmed it may have been told that it happens: the page has to say that it did not")
        self.assertIn("gone", self.b.c.status()["power"]["why"])
        self.yes("halt")
        self.assertEqual(self.systemd.calls, [ARGV["halt"]])

    def test_a_number_counts_once(self):
        self.systemd.says = (1, "", "Failed to reboot: made up")
        self.yes(num=ID)
        self.systemd.calls.clear()
        self.systemd.says = (0, "", "")
        self.no("done already", num=ID)
        self.no("done already", "halt", num=ID)
        self.yes()

    def test_one_that_was_not_carried_out_can_be_asked_again(self):
        """The second click of a double one brings the same number, when the browser has given up the first."""
        self.assertTrue(self.ask(num=ID)["ok"])
        self.b.c.power.done(False)
        self.assertTrue(self.ask(num=ID)["ok"])
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])
        self.assertEqual(len({w for w, _ in self.hot.seen}), 2, "the hotspot program judges a word once: every try needs one of its own")

    # ---- when it says no

    def test_not_while_the_channel_is_in_use(self):
        told = set()
        for busy in BUSY:
            with self.subTest(busy=busy):
                self.hot.busy = busy
                told.add(self.no("Nothing was done"))
                self.assertEqual(self.hot.seen[-1][1], busy)
                self.hot.busy = ""                  # a moment later it is free: that was a no all the same
                self.b.run(120)
                self.assertEqual(self.systemd.calls, [])
        self.assertGreaterEqual(len(told), 7, told)
        for text in told:
            self.assertRegex(text, r"\ANothing was done: [a-z][^<>&]+\. Try again when [a-z ]+\.\Z")
        self.hot.busy = "a word of tomorrow"
        self.no("Nothing was done: the hotspot is in use")
        self.assertIsNone(self.b.c.state.get("power"))

    def test_a_moment_after_an_over_it_can_be_done(self):
        for quiet in IDLE:
            with self.subTest(quiet=quiet):
                self.b = unit(self)
                self.hot.busy = quiet
                self.yes()
                self.assertEqual(self.systemd.calls, [ARGV["reboot"]])

    def test_a_hotspot_program_from_before_is_not_taken_for_a_quiet_one(self):
        for name, kw in (("it cannot close the channel", {"stands": False}), ("nor take over links", {"stands": False, "knows": False})):
            with self.subTest(name):
                self.b = unit(self, **kw)
                self.no("does not know this yet")
                self.assertLess(self.slept, 10)

    def test_a_hotspot_program_that_does_not_answer(self):
        self.hot.deaf = True
        self.no("does not answer")
        self.assertLess(self.slept, 10, "the pages wait for this")
        self.hot.deaf = False                       # and when it comes round later, the request is no longer one
        self.b.run(5)
        self.assertFalse(self.hot.closed())
        self.assertEqual(self.hot.seen, [])

    def test_what_another_program_left_behind_is_no_answer(self):
        self.hot.deaf = True

        def forged():
            word = self.hot._read(self.hot.ASK).split(" ")[0]           # pylint: disable=protected-access
            with open(self.b.env.p(self.hot.SAY), "w", encoding="utf-8") as f:
                f.write(text.replace("PID", str(self.hot.pid)).replace("WORD", word))

        self.meanwhile = forged
        for text in ("pid=1\nword=WORD\nstate=held\nwhy=\n", "pid=PID\nword=anotherword0\nstate=held\nwhy=\n", "pid=PID\nword=WORD\nstate=open\nwhy=\n", "pid=PID\nword=WORD\n",
                     "word=WORD\nstate=held\n", "pid=PID\nword=WORD\nstate=HELD\nwhy=\n", "x" * 5000):
            with self.subTest(text=text[:60]):
                self.no("The hotspot program")

    def test_without_the_hotspot_program_there_is_nobody_to_cut_off(self):
        def stopped():
            self.hot.stop()

        def gave_up():
            self.hot.stop()
            self.hot.state, self.hot.sub, self.hot.result = "failed", "failed", "exit-code"

        def no_callsign():
            self.hot.stop()
            self.hot.result = "exec-condition"

        for how in (stopped, gave_up, no_callsign):
            for do, argv in ARGV.items():
                with self.subTest(how=how.__name__, do=do):
                    self.b = unit(self)
                    how()
                    self.yes(do)
                    self.assertEqual(self.systemd.calls, [argv])

    def test_one_that_is_started_meanwhile_begins_with_the_channel_closed(self):
        self.hot.stop()
        self.assertTrue(self.ask()["ok"])
        self.hot.start()
        self.assertTrue(self.hot.closed(), "a program that somebody starts in that moment could begin an over")
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])

    def test_when_it_is_not_known_whether_it_runs(self):
        show = self.hot.show
        for state, sub, pid, job in (("activating", "start-pre", 0, ""), ("activating", "condition", 0, "77"), ("activating", "start", 4711, ""), ("deactivating", "stop-sigterm", 4711, "78"),
                                     ("deactivating", "stop-sigkill", 4711, ""), ("reloading", "reload", 4711, ""), ("maintenance", "cleaning", 0, ""), ("inactive", "dead", 0, "368"),
                                     ("failed", "failed", 0, "12"), ("inactive", "dead", 4711, ""), ("failed", "failed-before-auto-restart", 0, ""), ("inactive", "dead-before-auto-restart", 0, ""),
                                     ("", "", 0, ""), ("active", "running", 0, ""), ("active", "exited", 0, "")):
            with self.subTest(state=state, sub=sub, pid=pid, job=job):
                self.slept = 0
                self.hot.show = lambda s=(state, sub, pid, job): dict(show(), ActiveState=s[0], SubState=s[1], MainPID=str(s[2]), Job=s[3])
                self.assertIn("Nothing was done", self.no("The hotspot program"))
                self.assertLess(self.slept, 10)
        self.hot.show = show
        self.yes()

    def test_when_systemd_says_nothing(self):
        real = self.b.world.run
        for says in ((1, "", "Failed to connect to bus"), (124, "", "no answer"), (127, "", "not installed"), (0, "", ""), (0, "nonsense\n", ""), (0, "ActiveState=inactive\n", "")):
            with self.subTest(says=says):
                self.b.world.run = lambda cmd, data=None, s=says: s if cmd[:2] == ["systemctl", "show"] else real(cmd, data)
                self.no("Nothing was done")
        self.b.world.run = real

    def test_a_program_that_does_not_stay_up_is_not_in_the_way(self):
        """Without its radio board it ends at once and is started again two seconds later, for ever: that is when somebody needs these buttons."""
        self.hot.bad = lambda text: True
        self.hot.crash()
        self.assertEqual((self.hot.state, self.hot.sub), ("activating", "auto-restart"))
        self.assertTrue(self.ask("shutdown")["ok"])
        self.b.run(3)
        self.assertGreater(len(self.hot.starts), 1, "it was started again while the unit waited")
        self.assertEqual(self.hot.seen[-1][1], "held", "and began with the channel open")
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_the_same_with_a_program_from_before(self):
        self.b = unit(self, stands=False)
        self.hot.bad = lambda text: True
        self.hot.crash()
        self.no("The hotspot program")

    def test_when_the_request_cannot_be_written(self):
        with mock.patch.object(power, "write_file", side_effect=OSError(28, "No space left on device")):
            self.no("did not work on this unit")
        self.yes()

    def test_only_where_the_pages_that_offer_it_are(self):
        """The pages on the setup network ask through the same socket, as the same user."""
        b = self.b = unit(self)
        b.world.cable = False
        b.until(b.ap_up, 400, "the setup network")
        self.assertEqual(b.c.net.lan, [])
        self.no("Bad request")
        self.assertEqual(self.hot.seen, [])

    def test_where_only_the_owners_frontend_leads_to_them(self):
        """A unit on a modem has no address that its own pages may listen on: they are there through the frontend alone."""
        for front, cable in ((True, True), (False, True), (True, False)):
            with self.subTest(front=front, online=cable):
                b = self.b = Bench(self, ethernet=True, callsign="ON0TST-HS", conf="https_frontend_host = %s\n" % FRONT if front else "")
                devices = b.world._devices                                              # pylint: disable=protected-access

                def modem(devices=devices):
                    it, others = devices().split("\n\n", 1)
                    it = re.sub(r"\nIP6\..*", "", it).replace("GENERAL.TYPE:ethernet", "GENERAL.TYPE:gsm").replace("192.168.1.50/24", "100.64.0.1/30")
                    return it + "\n\n" + others

                b.world._devices = modem                                                # pylint: disable=protected-access
                b.world.cable = cable
                boot(b, 1)
                b.boot()
                ready(self, b)
                b.until((lambda b=b: b.state == "online") if cable else b.ap_up, 400, "online on the modem" if cable else "the setup network")
                b.run(30)
                b.world.calls.clear()
                self.assertEqual(b.c.net.lan, [])
                if front and cable:
                    self.yes()
                else:
                    self.no("Bad request")
                    self.assertEqual(self.hot.seen, [])

    # ---- between the yes and the command

    def test_what_changes_before_the_command(self):
        def another():
            self.hot.crash()
            self.b.run(3)
            self.hot.say_standby("open")

        def stops():
            self.hot.show = lambda: {"ActiveState": "deactivating", "SubState": "stop-sigterm", "MainPID": "4001", "Job": "5"}

        def opened():
            self.hot.say_standby("open")

        for how in (another, stops, opened):
            with self.subTest(how=how.__name__):
                self.b = unit(self)
                self.assertTrue(self.ask()["ok"])
                how()
                self.b.c.power.done(True)
                self.assertEqual(self.systemd.calls, [])
                self.assertEqual(said(self.b)["state"], "not")
                self.assertEqual(self.b.read(self.hot.ASK).split(" ")[1], "0\n", "the channel stays closed for nothing")
                self.assertEqual(self.b.c.status()["power"]["state"], "not", "the page says nothing of it")

    def test_a_moment_between_two_states_is_waited_for(self):
        """systemd is just starting the program again, or that has not come to write its answer yet."""
        show = self.hot.show
        self.assertTrue(self.ask()["ok"])
        self.hot.show = lambda: dict(show(), ActiveState="activating", SubState="auto-restart-queued", MainPID="0", Job="99")

        def meanwhile():
            if self.slept >= 1:
                self.hot.show = show

        self.slept, self.meanwhile = 0, meanwhile
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])
        self.assertLess(self.slept, 4)

    # ---- when the command does not do it

    def test_a_command_that_fails_is_said_and_not_tried_again(self):
        for status, err in ((1, "Failed to reboot system via logind: made up"), (4, ""), (126, "systemctl: Permission denied"), (127, "systemctl: not installed")):
            with self.subTest(status=status):
                self.b = unit(self)
                self.systemd.says = (status, "", err)
                self.yes()
                self.assertFalse(self.hot.closed(), "the hotspot stays silent although the unit stays")
                self.b.run(900)
                self.assertEqual(self.systemd.calls, [ARGV["reboot"]], "tried again")
                self.assertEqual(self.b.c.status()["power"]["state"], "failed")
                self.assertTrue(any("exit status %d" % status in x for x in self.b.logs), self.b.logs)
                self.systemd.says = (0, "", "")
                self.yes_again("halt")

    def yes_again(self, do):
        self.systemd.calls.clear()
        self.yes(do)
        self.assertEqual(self.systemd.calls, [ARGV[do]])

    def test_when_it_is_not_known_how_the_command_went(self):
        """It was ended by a signal (that is what a unit that goes down does) or gave no answer in time."""
        for status in (124, -15, -9):
            with self.subTest(status=status):
                self.b = unit(self)
                self.systemd.says = (status, "", "")
                self.yes()
                self.assertEqual(self.b.c.status()["power"]["state"], "unknown")
                self.assertTrue(self.hot.closed(), "it may well be going down")
                self.assertEqual(self.ask("halt")["ok"], False)
                self.b.run(900)
                self.assertEqual(self.systemd.calls, [ARGV["reboot"]], "tried again")

    def test_one_at_a_time(self):
        self.yes("reboot")
        self.b.run(10)
        for do in ARGV:
            error = self.ask(do)["error"]
            self.assertIn("already", error)
            self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])

    def test_a_unit_that_is_still_here_later_says_so_and_can_be_asked_again(self):
        self.yes("reboot")
        self.b.run(30)
        self.assertEqual(self.b.c.status()["power"]["state"], "asked")
        self.b.run(300)
        self.assertEqual(self.b.c.status()["power"]["state"], "still")
        self.assertEqual(len([x for x in self.b.logs if "still" in x]), 1, self.b.logs)
        self.assertFalse(self.hot.closed(), "the hotspot stays silent for ever")
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])
        self.yes_again("shutdown")

    # ---- what is kept

    def test_it_is_written_down(self):
        b = self.b
        self.yes("reboot")
        rec = said(b)
        self.assertEqual(sorted(rec), ["at", "boot", "do", "state", "why"])
        self.assertEqual((rec["do"], rec["state"], rec["why"]), ("reboot", "asked", ""))
        self.assertLess(abs(rec["at"] - time.time()), 60)
        self.assertEqual(stat.S_IMODE(os.stat(b.env.state_dir + "/state.json").st_mode), 0o600)
        self.assertEqual(b.c.status()["power"], {"do": "reboot", "state": "asked", "at": rec["at"], "why": "", "again": False})
        lines = [x for x in b.logs if x.startswith("power: ")]
        self.assertTrue(any("systemctl reboot" in x for x in lines), b.logs)
        self.assertLess(len(lines), 5)
        for secret in (b.c.net.claim, b.c.net.ident["psk"], number(self.n), self.hot.seen[-1][0]):
            for x in b.logs:
                self.assertNotIn(secret, x)
            self.assertNotIn(secret, json.dumps(b.c.state.get("power")) + json.dumps(b.c.status()["power"]))
        # the unit goes down, and comes back
        b.c.stop()
        b.world.reboot()
        boot(b, 2)
        b.world.hotspot = None
        b.boot()
        ready(self, b)
        self.assertEqual(b.c.status()["power"], {"do": "reboot", "state": "asked", "at": rec["at"], "why": "", "again": True})
        self.assertTrue(any("started again" in x and "reboot" in x for x in b.logs), b.logs)
        b.until(lambda: b.state == "online" and b.c.net.lan, 60, "online again")
        b.run(300)
        self.assertEqual(self.systemd.calls, [], "a unit that has come up does again what was asked of it before")
        self.assertEqual(b.c.status()["power"]["state"], "asked")

    def test_only_the_last_few_are_kept(self):
        self.systemd.says = (1, "", "made up")
        for _ in range(power.KEEP + 5):
            self.systemd.calls.clear()
            self.yes("halt")
        self.assertEqual(len(self.b.c.state.get("power")), power.KEEP)

    def test_when_it_cannot_be_written_down_it_is_done_all_the_same(self):
        """A card that is full or has gone read-only is a reason to want these buttons."""
        self.assertTrue(self.ask()["ok"])
        with mock.patch.object(self.b.c.state, "save", side_effect=OSError(30, "Read-only file system")):
            self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])
        self.assertTrue(any("written down" in x for x in self.b.logs), self.b.logs)

    def test_a_controller_that_starts_does_nothing_of_itself(self):
        b = self.b
        for left in ([{"do": "shutdown", "state": "asked", "at": 5, "boot": "00000000-0000-4000-8000-000000000001", "why": ""}], "nonsense", [1, 2], [{"do": "format"}], {"do": "reboot"}, [[]], []):
            with self.subTest(left=str(left)):
                b.c.state.set("power", left)
                with open(b.env.p(self.hot.ASK), "w", encoding="ascii") as f:
                    f.write("leftover0000 %d\n" % (b.world.now * 1000 + 50000))
                b.boot()
                waits(self, b)
                b.run(200)
                b.c.status()
                b.c.power.done(True)
                self.assertEqual(self.systemd.calls, [])

    def test_a_controller_that_is_started_again_on_the_way_down(self):
        """It knows from the record that the unit was told to go, and takes nothing else until that has come to nothing."""
        b = self.b
        self.yes("shutdown")
        self.systemd.calls.clear()
        b.boot()
        waits(self, b)
        self.assertIn("already", self.ask("reboot")["error"])
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])
        self.assertTrue(self.hot.closed(), "a no to the second one opened the channel of a unit that goes down")
        b.run(power.WATCH + 5)
        self.assertEqual((said(b)["do"], said(b)["state"]), ("shutdown", "still"))
        self.yes("reboot")
        self.systemd.calls.clear()
        boot(b, 2)                                  # and this time the unit did start again
        b.boot()
        waits(self, b)
        self.assertEqual(b.c.status()["power"]["again"], True)
        self.yes("halt")

    def test_a_controller_that_ended_in_the_middle_leaves_nothing_behind(self):
        self.assertTrue(self.ask()["ok"])
        self.b.boot()                               # it crashed and was started again by systemd, before anybody said go
        waits(self, self.b)
        self.b.c.power.done(True)
        self.b.run(200)
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed(), "the channel opens again by itself")


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Go(unittest.TestCase):
    """The controller's socket: the yes goes out first, and only the one word after it makes it happen."""

    def setUp(self):
        self.b = unit(self)
        self.server = daemon.Server(self.b.env, self.b.c)
        self.addCleanup(self.server.close)

    def talk(self, then, req=None, wait=True):
        """Ask; then(socket, answer). What the controller had run when its answer came, and the answer."""
        got = {}

        def client():
            s = socket.socket(socket.AF_UNIX)
            with s:
                s.settimeout(20)
                s.connect(self.b.env.run_dir + "/control.sock")
                s.sendall(json.dumps(req or {"op": "power", "do": "halt", "id": number(os.urandom(2)[0] + 1000)}).encode() + b"\n")
                if wait:
                    got["answer"] = json.loads(s.makefile("rb").readline())
                    time.sleep(0.1)
                    got["before"] = list(self.systemd.calls)
                then(s)

        t = threading.Thread(target=client)
        t.start()
        self.server.serve(10)
        t.join(20)
        return got

    def test_go(self):
        got = self.talk(lambda s: s.sendall(b"go\n"))
        self.assertEqual(got, {"answer": {"ok": True}, "before": []})
        self.assertEqual(self.systemd.calls, [ARGV["halt"]])
        self.server.serve(0.1)
        self.assertEqual(self.systemd.calls, [ARGV["halt"]])

    def test_anything_else_is_a_no(self):
        for name, then in (("hung up", lambda s: None), ("another word", lambda s: s.sendall(b"ok\n")), ("not all of it", lambda s: s.sendall(b"go")), ("more than it", lambda s: s.sendall(b"go\ngo\n")),
                           ("in capitals", lambda s: s.sendall(b"GO\n")), ("another request", lambda s: s.sendall(b'{"op": "power"}\n')), ("only half closed", lambda s: s.shutdown(socket.SHUT_WR))):
            with self.subTest(name):
                self.assertEqual(self.talk(then)["answer"], {"ok": True})
                self.assertEqual(self.systemd.calls, [])
                self.assertFalse(self.hot.closed())

    def test_who_says_nothing_is_not_waited_for_long(self):
        t = time.monotonic()
        self.assertEqual(self.talk(lambda s: s.recv(1))["answer"], {"ok": True})        # until the controller hangs up
        self.assertLess(time.monotonic() - t, 8)
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed())

    def test_who_does_not_wait_for_the_answer(self):
        self.talk(lambda s: None, wait=False)
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed())

    def test_go_after_a_no_or_after_something_else(self):
        self.hot.busy = "receiving"
        self.assertIs(self.talk(lambda s: s.sendall(b"go\n"))["answer"]["ok"], False)
        self.hot.busy = ""
        self.assertIs(self.talk(lambda s: s.sendall(b"go\n"), {"op": "status"})["answer"]["ok"], True)
        self.assertIs(self.talk(lambda s: s.sendall(b"go\n"), {"op": "ping"})["answer"]["ok"], True)
        self.assertEqual(self.systemd.calls, [])

    def test_the_pages_side_of_it(self):
        """daemon.ask(): the word goes out only after a yes, and only when what was to be done first was done."""
        for name, req, then, calls in (("done", {"op": "power", "do": "shutdown", "id": number(1)}, lambda: True, [ARGV["shutdown"]]),
                                       ("not done", {"op": "power", "do": "reboot", "id": number(2)}, lambda: False, []),
                                       ("broken off", {"op": "power", "do": "reboot", "id": number(3)}, mock.Mock(side_effect=BrokenPipeError), []),
                                       ("no", {"op": "power", "do": "nothing", "id": number(4)}, mock.Mock(side_effect=AssertionError("told of a yes that was a no")), [])):
            with self.subTest(name):
                self.b = unit(self)
                self.server.close()
                self.server = daemon.Server(self.b.env, self.b.c)
                ans = []
                t = threading.Thread(target=lambda: ans.append(daemon.ask(self.b.env, req, 10, then)))        # pylint: disable=cell-var-from-loop
                t.start()
                self.server.serve(10)
                t.join(20)
                self.assertEqual(self.systemd.calls, calls)
                self.assertEqual(ans[0], {"done": {"ok": True}, "not done": {"ok": True}, "broken off": None, "no": {"ok": False, "error": "Bad request"}}[name])


WORDS = {"reboot": "Reboot", "halt": "Halt", "shutdown": "Shut down"}
STRICT = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_lan.Pages):
    """Somebody at the System page."""
    AT, HOST, ORIGIN = test_lan.ETH, "smartspot.local", "http://smartspot.local"        # the way there, and what a browser says such a page comes from

    def start(self, cable=True, wifi=None, callsign="ON0TST-HS", conf=""):
        b = super().start(cable, wifi, callsign, conf)
        boot(b, 1)
        ready(self, b)
        return b

    def setUp(self):
        self.online_on_the_cable()
        self.run_for(30)
        self.cookie = self.sign_in()
        self.csrf = self.token(cookie=self.cookie)

    def later(self, seconds):
        self.b.world.now += seconds

    def post(self, path, form=None, csrf=None, **kw):
        kw.setdefault("cookie", self.cookie)
        return self.http("POST", path, dict({"token": self.csrf if csrf is None else csrf}, **(form or {})), **kw)

    def choose(self, do="reboot", **kw):
        """One of the three buttons, and the question that comes of it: (its page, its number)."""
        status, headers, _ = self.post("/power", {"do": do}, **kw)
        self.assertEqual((status, headers.get("location")), (303, "/setup/power"))
        return self.question(**kw)

    def question(self, **kw):
        kw.setdefault("cookie", self.cookie)
        status, _, text = self.http("GET", "/setup/power", **kw)
        self.assertEqual(status, 200, text)
        return text, re.search(r"name=ticket value='([0-9a-f]{32})'", text).group(1)

    def confirm(self, do="reboot", ticket=None, wait=2, **kw):
        if ticket is None:
            ticket = self.choose(do)[1]
        self.later(wait)
        return self.post("/power-confirm", {"do": do, "ticket": ticket}, **kw)

    def told(self):
        return self.flash(cookie=self.cookie)

    def nothing(self, why=""):
        self.assertEqual(self.systemd.calls, [], why)
        self.assertFalse(self.hot.closed(), why)

    # ---- the three choices

    def system(self, **kw):
        kw.setdefault("cookie", self.cookie)
        return self.http("GET", "/setup/", **kw)

    def test_the_section(self):
        status, headers, text = self.system()
        self.assertEqual(status, 200)
        policy = headers["content-security-policy"]
        self.assertTrue(policy.startswith(STRICT), policy)              # (what is behind it is for the list of networks)
        self.assertNotIn("unsafe", policy[len(STRICT):])
        self.assertEqual(text.count("<h2>Power</h2>"), 1)
        at = text.index("<h2>Power</h2>")
        before, after = text[:at], text[at:]
        self.assertGreater(at, text.index("<h2>Setup code</h2>"), "not at the bottom")
        self.assertEqual(before.count("<form"), before.count("</form>"), "inside another form")
        self.assertEqual(before.count("<section"), before.count("</section>") + 1, "inside another section")
        self.assertNotIn("action=/power", before)
        self.assertEqual(text.count("<form"), text.count("</form>"))
        forms = re.findall(r"<form method=post action=/power\b[^>]*>(.*?)</form>", after, re.S)
        self.assertEqual(len(forms), 3)
        self.assertEqual([re.findall(r"name=do value=(\w+)", f) for f in forms], [["reboot"], ["halt"], ["shutdown"]])
        for f, word in zip(forms, WORDS.values()):
            self.assertEqual(f.count("<button"), 1)
            self.assertEqual(f.count("<input"), 2)
            self.assertIn("name=token value='%s'" % self.csrf, f)
            self.assertRegex(re.search(r"<button[^>]*>(.*?)</button>", f, re.S).group(1), re.escape(word))
        looks = [re.search(r"<button([^>]*)>", f).group(1) for f in forms]
        self.assertEqual(len(set(looks)), 3, "they look alike")
        self.assertNotIn("<script", after.lower())
        self.assertNotIn(" onclick", after.lower())
        self.assertNotIn("autofocus", after)
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", after))
        for must in ("the whole unit", "hotspot program", "by itself", "depends on the board", "somebody has to be at the unit"):
            self.assertIn(must, plain)
        self.nothing()

    def test_choosing_is_a_question_and_nothing_else(self):
        for do, word in WORDS.items():
            with self.subTest(do=do):
                text, ticket = self.choose(do)
                self.assertIn("<h2>%s this unit?</h2>" % word, text)
                for other in WORDS.values():
                    if other != word:
                        self.assertNotIn("<h2>%s" % other, text)
                forms = re.findall(r"<form method=post action=(/[a-z-]+)[^>]*>(.*?)</form>", text, re.S)
                self.assertEqual([p for p, _ in forms], ["/power-confirm", "/power-cancel"])
                self.assertIn("name=do value=%s>" % do, forms[0][1])
                self.assertRegex(forms[0][1], r"<button[^>]*>Yes, [^<]*%s[^<]*</button>" % word.lower())
                self.assertRegex(forms[1][1], r"<button[^>]*>No, [^<]+</button>")
                self.assertNotIn("autofocus", text)
                self.assertNotIn("<script", text.lower())
                self.assertEqual(self.http("GET", "/setup/power", cookie=self.cookie)[1]["content-security-policy"], STRICT)
                self.assertIn("http-equiv=refresh", text, "the question stays on the screen when it has run out")
                plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
                if do == "reboot":
                    self.assertIn("by itself", plain)
                else:
                    self.assertIn("does not come back by itself", plain)
                    self.assertIn("somebody has to be at the unit", plain)
                    self.assertIn("depends on the board", plain)
                self.assertIn("nobody can talk through it", plain)
                self.later(50)
                self.assertEqual(self.question()[1], ticket, "reading it again makes another question of it")
                self.run_for(30)
                self.nothing()
        self.assertEqual(self.hot.seen, [], "the channel was closed for a question")

    def test_halt_and_shut_down_are_told_apart(self):
        halt, down = self.choose("halt")[0], self.choose("shutdown")[0]
        self.assertIn("not asked to switch its power off", halt)
        self.assertNotIn("not asked to switch its power off", down)
        self.assertIn("asks the board to switch its power off", down)
        self.assertNotIn("asks the board", halt)

    # ---- yes

    def test_yes_does_that_one_and_once(self):
        for do, word in WORDS.items():
            with self.subTest(do=do):
                self.setUp_again()
                ticket = self.choose(do)[1]
                status, headers, text = self.confirm(do, ticket)
                self.assertEqual(headers["content-security-policy"], STRICT)
                self.assertEqual(status, 200)
                self.assertNotIn("location", headers)
                self.assertEqual(self.wait_for(1), [ARGV[do]])
                self.assertTrue(self.hot.closed())
                self.assertIn("<h2>%s</h2>" % {"reboot": "The unit reboots", "halt": "The unit halts", "shutdown": "The unit shuts down"}[do], text)
                self.assertIn("by itself", text)
                self.assertNotIn("<form", text)
                self.assertNotIn("http-equiv=refresh", text, "a page that is loaded again by itself would send the form again")
                # the same form once more: reload, back and send, a second tab
                for _ in range(3):
                    status, _, again = self.post("/power-confirm", {"do": do, "ticket": ticket})
                    self.assertEqual((status, again), (200, text))
                self.assertEqual(self.http("GET", "/power-confirm", cookie=self.cookie)[0], 404)
                self.run_for(20)
                self.assertEqual(self.systemd.calls, [ARGV[do]])
                _, _, page = self.system()
                self.assertIn(word, page.split("<h2>Power</h2>")[1])
                self.assertIn("UTC", page)

    def setUp_again(self):
        self._close()
        self.responses = []
        self.setUp()

    def wait_for(self, n, seconds=5):
        end = time.monotonic() + seconds
        while len(self.systemd.calls) < n and time.monotonic() < end:
            time.sleep(0.02)
        return self.systemd.calls

    @staticmethod
    def a_while():
        """Long enough for one that is under way to be carried out: the answer, the time it gets to arrive (ARRIVE), the command."""
        time.sleep(powerpage.ARRIVE + 0.3)

    def test_the_browser_is_told_before_the_unit_goes(self):
        order = []
        real = portal.Handler._send                                                      # pylint: disable=protected-access

        def send(handler, code, body, *a, **kw):
            if b"The unit reboots" in body:
                order.append("the page")
            return real(handler, code, body, *a, **kw)

        self.systemd.then = lambda: order.append("the command")
        ticket = self.choose()[1]
        with mock.patch.object(portal.Handler, "_send", send):
            self.assertEqual(self.confirm(ticket=ticket)[0], 200)
            self.wait_for(1)
        self.assertEqual(order, ["the page", "the command"])

    def test_the_browser_has_the_whole_answer_before_the_unit_goes(self):
        """It hangs up when it has all of it. One that does not is not waited for long."""
        for hangs_up in (True, False):
            with self.subTest(hangs_up=hangs_up):
                self.setUp_again()
                ticket = self.choose("halt")[1]
                self.later(2)

                def look(s, hangs_up=hangs_up):
                    got = b""
                    while b"</html>" not in got:
                        more = s.recv(65536)
                        self.assertTrue(more, "it got no answer")
                        got += more
                    time.sleep(0.3)
                    self.assertEqual(self.systemd.calls, [], "it had the answer, and not a moment to show it")
                    if not hangs_up:
                        self.assertEqual(self.wait_for(1, 3), [ARGV["halt"]])

                failed = []
                self.both({"do": "halt", "ticket": ticket}, first=lambda s: self.keep(failed, look, s))
                self.assertEqual(failed, [])
                self.assertEqual(self.wait_for(1, 3), [ARGV["halt"]])

    @staticmethod
    def keep(failed, what, *a):
        """For a check in another thread: what it says is not lost."""
        try:
            what(*a)
        except AssertionError as e:
            failed.append(str(e))

    # ---- no, and everything that is no yes

    def test_no(self):
        for do in WORDS:
            with self.subTest(do=do):
                ticket = self.choose(do)[1]
                self.later(2)
                status, headers, _ = self.post("/power-cancel", {"ticket": ticket})
                self.assertEqual((status, headers["location"]), (303, "/setup/"))
                self.assertEqual(self.told(), (False, "Nothing was done: the unit stays as it is."))
                status, headers, _ = self.http("GET", "/setup/power", cookie=self.cookie)
                self.assertEqual((status, headers["location"]), (303, "/setup/"), "the question is still there")
                self.assertEqual(self.confirm(do, ticket)[0], 303)
                self.assertIn("not open any more", self.told()[1])
        self.nothing()
        self.assertEqual(self.hot.seen, [])

    def test_to_look_never_does_anything(self):
        ticket = self.choose()[1]
        self.later(2)
        for method in ("GET", "HEAD"):
            for path in ("/power", "/power-confirm", "/power-cancel", "/power?do=reboot", "/power-confirm?do=reboot&ticket=%s&token=%s" % (ticket, self.csrf), "/setup/power?do=halt",
                         "/setup/power/", "/setup/power/reboot", "/setup/reboot", "/setup/?power=reboot", "/reboot", "/halt", "/shutdown", "/poweroff", "/dashboard/power", "/setup/", "/"):
                with self.subTest(method=method, path=path.split("&")[0]):
                    status = self.http(method, path, cookie=self.cookie)[0]
                    self.assertIn(status, (200, 302, 404) if path in ("/setup/", "/", "/setup/power?do=halt", "/setup/?power=reboot") else (404,))
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.http(method, "/power-confirm", {"token": self.csrf, "do": "reboot", "ticket": ticket}, cookie=self.cookie)[0], 501)
        self.run_for(5)
        self.nothing()
        self.assertEqual(self.hot.seen, [])
        self.assertEqual(self.post("/power-confirm", {"do": "reboot", "ticket": ticket})[0], 200, "this test is about a question that was open all the time")
        self.assertEqual(self.wait_for(1), [ARGV["reboot"]])

    def test_a_yes_without_the_question(self):
        self.assertEqual(self.confirm(ticket="0" * 32)[0], 303)
        self.assertIn("not open any more", self.told()[1])
        status, _, _ = self.post("/power", {"do": "reboot"})                            # chosen, and the question never looked at
        self.assertEqual(status, 303)
        ticket = next(iter(self.unit.lan.shared.sessions.values()))["power"].id
        self.assertEqual(self.confirm(ticket=ticket)[1]["location"], "/setup/power")
        self.nothing()
        self.later(2)
        self.question()
        self.assertEqual(self.confirm(ticket=ticket)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["reboot"]])

    def test_a_yes_that_comes_too_fast_is_asked_again(self):
        """The second click of a double one on "Reboot" comes down on whatever the next page has in that place."""
        ticket = self.choose()[1]
        status, headers, _ = self.confirm(ticket=ticket, wait=0.3)
        self.assertEqual((status, headers["location"]), (303, "/setup/power"))
        text, same = self.question()
        self.assertIn("Nothing has been done yet", text)
        self.assertEqual(same, ticket)
        self.nothing()
        self.assertEqual(self.confirm(ticket=ticket, wait=0.3)[0], 303, "and again")
        self.nothing()
        self.question()
        self.assertEqual(self.confirm(ticket=ticket, wait=1.5)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["reboot"]])

    def test_a_question_runs_out(self):
        ticket = self.choose("shutdown")[1]
        status, headers, _ = self.confirm("shutdown", ticket, wait=61)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertIn("not open any more", self.told()[1])
        self.choose("halt")
        self.later(61)
        status, headers, _ = self.http("GET", "/setup/power", cookie=self.cookie)       # the page looks again by itself
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertIn("Nothing was done", self.told()[1])
        self.nothing()
        self.assertEqual(self.hot.seen, [])

    def test_a_yes_to_something_else_than_was_asked(self):
        ticket = self.choose("reboot")[1]
        self.assertEqual(self.confirm("shutdown", ticket)[0], 303)
        self.assertEqual(self.confirm("reboot", ticket)[0], 303, "and the question is over")
        first = self.choose("reboot")[1]
        second = self.choose("halt")[1]                                                 # another tab, or a change of mind
        self.assertEqual(self.confirm("reboot", first)[0], 303)
        self.assertIn("not open any more", self.told()[1])
        self.nothing()
        self.assertEqual(self.confirm("halt", second)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["halt"]])

    def test_a_form_that_is_not_exactly_that_form(self):
        ticket = self.choose()[1]
        self.later(2)
        t, k = "token=" + urllib.parse.quote(self.csrf), "ticket=" + ticket
        for path, body in (("/power-confirm", "%s&do=reboot&do=reboot&%s" % (t, k)), ("/power-confirm", "%s&do=reboot&do=halt&%s" % (t, k)), ("/power-confirm", "%s&do=reboot&%s&%s" % (t, k, k)),
                           ("/power-confirm", "%s&%s&do=reboot&%s" % (t, t, k)), ("/power-confirm", "%s&do=reboot&%s&x=1" % (t, k)), ("/power-confirm", "%s&do=reboot" % t),
                           ("/power-confirm", "%s&%s" % (t, k)), ("/power-confirm", "%s&do=&%s" % (t, k)), ("/power-confirm", "%s&do=restart&%s" % (t, k)), ("/power-confirm", "%s&do=poweroff&%s" % (t, k)),
                           ("/power-confirm", "%s&do=Reboot&%s" % (t, k)), ("/power-confirm", "%s&do=reboot%%20--force&%s" % (t, k)), ("/power-confirm", "%s&do=reboot%%00&%s" % (t, k)),
                           ("/power-confirm", "%s&do=reboot&ticket=" % t), ("/power-confirm", "%s&do=reboot&ticket=%s" % (t, ticket[:-1])), ("/power-confirm", "%s&do=reboot&ticket=%s" % (t, ticket.upper() + "G")),
                           ("/power-confirm?x=1", "%s&do=reboot&%s" % (t, k)), ("/power-confirm?", "%s&do=reboot&%s" % (t, k)), ("/power?do=halt", "%s&do=reboot" % t),
                           ("/power", "%s&do=reboot&do=halt" % t), ("/power", "%s&do=halt&do=halt" % t), ("/power", "%s&do=kexec" % t), ("/power", "%s" % t), ("/power", "%s&do=reboot&now=1" % t),
                           ("/power", "%s&do=reboot&%s" % (t, k)), ("/power-cancel", "%s&%s&%s" % (t, k, k)), ("/power-cancel", "%s" % t), ("/power-cancel", "%s&%s&do=reboot" % (t, k))):
            with self.subTest(path=path, body=body.replace(self.csrf, "TOKEN").replace(ticket, "TICKET")):
                self.assertEqual(self.http("POST", path, raw=body.encode(), cookie=self.cookie)[0], 400)
        for path in ("/power/", "/power/reboot", "/Power", "/power-go", "/setup/power", "/setup/power-confirm", "/reboot", "/dashboard/power"):
            with self.subTest(path=path):
                self.assertEqual(self.post(path, {"do": "reboot", "ticket": ticket})[0], 404)
        self.nothing()
        self.assertEqual(self.hot.seen, [])
        self.assertEqual(self.confirm(ticket=ticket)[0], 200, "what was no form at all has closed the question")

    def test_who_may(self):
        ticket = self.choose()[1]
        self.later(2)
        good = {"do": "reboot", "ticket": ticket}
        for path, form in (("/power", {"do": "reboot"}), ("/power-confirm", good), ("/power-cancel", {"ticket": ticket})):
            for cookie in (None, "smartspot_setup=", "smartspot_setup=" + "A" * 32, "other=1"):
                with self.subTest(path=path, cookie=cookie):
                    self.assertEqual(self.post(path, form, cookie=cookie)[0], 403)
            for csrf in ("", "x" * len(self.csrf), self.unit.lan.shared.token, self.csrf[:-1]):
                self.assertEqual(self.post(path, form, csrf=csrf)[0], 403)
            self.assertEqual(self.http("POST", path, form, cookie=self.cookie)[0], 403, "without a token")
            for headers in ((("Origin", "http://evil.example"),), (("Origin", "null"),), (("Origin", "http://192.168.1.50"),), (("Origin", "https://smartspot.local"),),
                            (("Origin", "http://" + FRONT),), (("Origin", self.ORIGIN + ".evil.example"),), (("Origin", self.ORIGIN + ":8443"),),
                            (("Sec-Fetch-Site", "cross-site"),), (("Sec-Fetch-Site", "same-site"),)):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.post(path, form, headers=headers)[0], 403)
            self.assertEqual(self.post(path, form, host="evil.example")[0], 403)
        self.assertEqual(self.http("GET", "/setup/power")[1]["location"], "/setup/", "the question for somebody who is not signed in")
        # somebody else who is signed in: not with this one's question
        other = self.sign_in()
        csrf = self.token(cookie=other)
        self.assertEqual(self.post("/power-confirm", good, csrf=csrf, cookie=other)[0], 303)
        self.assertEqual(self.post("/power-confirm", good, csrf=self.csrf, cookie=other)[0], 403)
        self.assertEqual(self.http("GET", "/setup/power", cookie=other)[1]["location"], "/setup/")
        self.nothing()
        self.assertEqual(self.hot.seen, [])
        ok = (("Origin", self.ORIGIN), ("Sec-Fetch-Site", "same-origin"))
        self.assertEqual(self.post("/power-confirm", good, headers=ok)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["reboot"]])

    def test_who_is_no_longer_signed_in(self):
        ticket = self.choose()[1]
        self.assertEqual(self.post("/logout")[0], 303)
        self.assertEqual(self.confirm(ticket=ticket)[0], 403)
        self.cookie = self.sign_in()
        self.csrf = self.token(cookie=self.cookie)
        self.assertEqual(self.confirm(ticket=ticket)[0], 303, "with a question from before")
        ticket = self.choose()[1]
        self.assertEqual(self.confirm(ticket=ticket, wait=portal.SESSION_IDLE + 5)[0], 403)
        self.nothing()
        self.assertEqual(self.hot.seen, [])

    def test_signed_out_or_another_choice_while_the_channel_is_being_closed(self):
        sh = self.unit.lan.shared

        def out():
            sh.drop_all()

        def no():
            for s in sh.sessions.values():
                s["power"] = None

        for how in (out, no):
            with self.subTest(how=how.__name__):
                ticket = self.choose("halt")[1]
                self.meanwhile = how
                status = self.confirm("halt", ticket)[0]
                self.meanwhile = None
                self.assertIn(status, (303, 403))
                self.a_while()
                self.nothing()
                self.assertEqual(self.hot.seen[-1][1], "held", "this test is about a yes that came in between")
                self.cookie = self.sign_in()
                self.csrf = self.token(cookie=self.cookie)

    def test_a_no_to_a_yes_that_is_under_way(self):
        """From another tab. In time it counts; when it is too late, nobody is told that nothing was done."""
        real = portal.Handler._send                                                      # pylint: disable=protected-access
        for late in (False, True):
            with self.subTest(late=late):
                ticket, said = self.choose()[1], []
                other = threading.Thread(target=lambda t=ticket, s=said: s.append(self.post("/power-cancel", {"ticket": t})))

                def now(other=other):
                    if other.ident is None:
                        other.start()
                        time.sleep(0.5)

                def send(handler, code, body, *a, **kw):
                    if b"The unit reboots" in body:
                        now()                                                           # pylint: disable=cell-var-from-loop
                    return real(handler, code, body, *a, **kw)

                self.meanwhile = None if late else now
                with mock.patch.object(portal.Handler, "_send", send if late else real):
                    status, _, text = self.confirm(ticket=ticket)
                    other.join(10)
                self.meanwhile = None
                self.assertEqual(self.hot.seen[-1][1], "held", "this test is about a yes that was about to be carried out")
                if late:
                    self.assertEqual((status, self.wait_for(1)), (200, [ARGV["reboot"]]))
                    self.assertEqual((said[0][0], said[0][2]), (200, text), "the unit goes down, and who said no is told something else")
                    self.assertIsNone(self.told())
                else:
                    self.assertEqual((status, said[0][0]), (303, 303))
                    self.assertEqual(self.told(), (False, "Nothing was done: the unit stays as it is."))
                    self.a_while()
                    self.nothing()

    def test_a_yes_in_time_is_not_stopped_by_who_looks_at_the_question(self):
        """The question loads itself again when its minute is over, and by then the yes to it may be under way."""
        ticket, seen = self.choose()[1], []
        other = threading.Thread(target=lambda: seen.append(self.http("GET", "/setup/power", cookie=self.cookie)))

        def over():
            if other.ident is None:
                self.later(2)
                other.start()
                time.sleep(0.5)

        self.meanwhile = over
        status, _, text = self.confirm(ticket=ticket, wait=powerpage.OPEN - 1)
        self.meanwhile = None
        other.join(10)
        self.assertEqual((status, self.wait_for(1)), (200, [ARGV["reboot"]]), text)
        self.assertEqual((seen[0][0], seen[0][1]["location"]), (303, "/setup/"))
        self.assertIsNone(self.told(), "nobody said yes, it says")

    def test_an_old_yes_is_never_told_that_nothing_was_done(self):
        """It may have been, by the first click on the same form."""
        ticket = self.choose()[1]
        self.assertEqual(self.confirm(ticket=ticket)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["reboot"]])
        self.choose("halt")                                                             # in another tab
        self.assertEqual(self.confirm(ticket=ticket)[0], 303)
        err, text = self.told()
        self.assertTrue(err)
        self.assertIn("not open any more", text)
        self.assertNotIn("Nothing was done", text)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])

    def test_why_not(self):
        self.hot.busy = "receiving"
        ticket = self.choose("halt")[1]
        status, headers, _ = self.confirm("halt", ticket)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        err, text = self.told()
        self.assertTrue(err)
        self.assertEqual(text, "Nothing was done: somebody is talking. Try again when the channel is free.")
        self.hot.busy = ""
        self.assertEqual(self.confirm("halt", ticket)[0], 303, "a no is the end of the question")
        self.run_for(60)
        self.nothing("it was kept for later")
        self.assertEqual(self.confirm("halt")[0], 200)

    def test_only_who_said_it_is_told_what_became_of_it(self):
        """Through a frontend everybody comes from the same address, and so do two browsers of one computer."""
        mine, other = self.cookie, self.sign_in()

        def refused():
            self.hot.busy = "receiving"
            self.confirm("halt")
            self.hot.busy = ""

        def called_off():
            self.post("/power-cancel", {"ticket": self.choose("halt")[1]})

        def ran_out():
            self.choose("halt")
            self.later(61)
            self.http("GET", "/setup/power", cookie=self.cookie)

        for what, part in ((refused, "somebody is talking"), (called_off, "stays as it is"), (ran_out, "nobody said yes")):
            with self.subTest(what=what.__name__):
                what()
                self.assertIsNone(self.flash(), "it is told to somebody who is not signed in")
                self.assertIsNone(self.flash(cookie=other), "it is told to somebody else")
                self.assertIn(part, self.flash(cookie=mine)[1])
                self.assertIsNone(self.flash(cookie=mine), "it is told twice")

    def test_the_controller_does_not_answer(self):
        ticket = self.choose()[1]
        self._stop_controller()
        self.later(2)
        status, headers, _ = self.post("/power-confirm", {"do": "reboot", "ticket": ticket})
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertEqual(self.told(), None)                                             # (the page itself needs the controller too)
        self._controller()
        self.run_for(30)
        self.nothing()

    # ---- two at once

    def both(self, *forms, first=None):
        """Those requests at the same time, each in a thread; their answers. first: called when the first one is under way."""
        out = [None] * len(forms)
        port = self.unit.port(self.AT)

        def one(i, form):
            body = urllib.parse.urlencode(dict(form, token=self.csrf)).encode()
            with socket.create_connection(("127.0.0.1", port), 20) as s:
                s.sendall(b"POST /power-confirm HTTP/1.0\r\nHost: %s\r\nCookie: %s\r\nContent-Length: %d\r\n\r\n%s" % (self.HOST.encode(), self.cookie.encode(), len(body), body))
                if i == 0 and first:
                    first(s)
                    return
                with contextlib.suppress(OSError):
                    out[i] = s.makefile("rb").read().decode()

        threads = [threading.Thread(target=one, args=x) for x in enumerate(forms)]
        for t in threads:
            t.start()
            time.sleep(0.15 if first else 0)
        for t in threads:
            t.join(30)
        return out

    def test_a_double_click_on_yes_is_one(self):
        ticket = self.choose("shutdown")[1]
        self.later(2)
        self.slow(0.1)
        out = self.both(*[{"do": "shutdown", "ticket": ticket}] * 5)
        self.assertEqual([x.split("\r\n")[0].split()[1] for x in out], ["200"] * 5)
        self.assertEqual(len({x.split("\r\n\r\n", 1)[1] for x in out}), 1, "they are told different things")
        self.a_while()
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_double_click_that_is_refused_is_told_why_both_times(self):
        """The browser shows what the last one was answered with."""
        ticket = self.choose("shutdown")[1]
        self.later(2)
        self.slow(0.1)
        self.hot.busy = "receiving"
        out = self.both(*[{"do": "shutdown", "ticket": ticket}] * 3)
        self.assertEqual([x.split("\r\n")[0].split()[1] for x in out], ["303"] * 3)
        self.assertIn("somebody is talking", self.told()[1])
        self.assertEqual(len(self.hot.seen), 1, "asked more than once")
        self.hot.busy = ""
        self.assertEqual(self.confirm("shutdown", ticket)[0], 303)
        self.assertIn("somebody is talking", self.told()[1])
        self.assertEqual(self.http("GET", "/setup/power", cookie=self.cookie)[1]["location"], "/setup/")
        self.nothing()

    def slow(self, seconds):
        real = self.b.c.power.sleep

        def sleep(x):
            time.sleep(seconds)
            real(x)

        self.b.c.power.sleep = sleep

    def test_two_different_ones_at_once(self):
        """Two people, or two tabs of two browsers: the first goes, and the other is told."""
        a, csrf, mine = self.choose("reboot")[1], self.csrf, self.cookie
        self.cookie = self.sign_in()
        self.csrf = self.token(cookie=self.cookie)
        b = self.choose("halt")[1]
        self.later(2)
        self.assertEqual(self.post("/power-confirm", {"do": "reboot", "ticket": a}, csrf=csrf, cookie=mine)[0], 200)
        self.wait_for(1)
        self.assertEqual(self.post("/power-confirm", {"do": "halt", "ticket": b})[0], 303)
        self.assertIn("already", self.told()[1])
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])

    def test_a_browser_that_is_gone_before_it_was_told(self):
        """Stop, or the page was closed."""
        ticket = self.choose("halt")[1]
        self.later(2)
        self.slow(0.4)
        self.both({"do": "halt", "ticket": ticket}, first=lambda s: time.sleep(0.1))
        self.a_while()
        self.assertEqual(self.hot.seen[-1][1], "held", "this test is about one that was about to happen")
        self.nothing("nobody was told")

    def test_whether_the_browser_is_gone_is_looked_at(self):
        """Not left to a write that fails: over a real network that one still seems to go well."""
        ours, theirs = socket.socketpair()
        with ours, theirs:
            self.assertFalse(powerpage.hung_up(ours))
            theirs.sendall(b"more of something")
            self.assertFalse(powerpage.hung_up(ours))
            self.assertEqual(ours.recv(100), b"more of something", "it was taken away by looking")
            theirs.close()
            self.assertTrue(powerpage.hung_up(ours))
        self.assertTrue(powerpage.hung_up(ours))
        ticket = self.choose("halt")[1]
        with mock.patch.object(powerpage, "hung_up", return_value=True):
            self.assertEqual(self.confirm("halt", ticket)[0], 303)
        self.a_while()
        self.assertEqual(self.hot.seen[-1][1], "held", "this test is about one that was about to happen")
        self.nothing("nobody was told")
        self.assertEqual(self.confirm("halt", ticket)[0], 200, "and the next one counts")
        self.assertEqual(self.wait_for(1), [ARGV["halt"]])

    def test_the_second_click_when_the_browser_has_given_up_the_first(self):
        ticket = self.choose("halt")[1]
        self.later(2)
        self.slow(0.4)
        out = self.both({"do": "halt", "ticket": ticket}, {"do": "halt", "ticket": ticket}, first=lambda s: time.sleep(0.1))
        self.assertIn("The unit halts", out[1])
        self.a_while()
        self.assertEqual(self.systemd.calls, [ARGV["halt"]])
        self.assertEqual([how for _, how in self.hot.seen], ["held", "held"])

    # ---- who gets none of this

    def test_the_setup_network_has_none_of_it(self):
        """None of this: only Shut down…, which asks for the setup code first (test_firstoff.py)."""
        b = self.b
        b.world.cable = False
        self.until(lambda: self.reachable("ap"), 400, "the pages on the setup network")
        status, _, text = self.http("GET", "/", address="ap")
        self.assertEqual(status, 200)
        for word in ("Power", "Reboot", "Halt", "/power"):
            self.assertNotIn(word, text)
        self.assertEqual(re.findall(r"<a [^>]*href='([^']*)'>Shut down…</a>", text), [powerpage.OFF])
        self.assertEqual(text.count("Shut down"), 1, "the link, and nothing else")
        token = self.token(address="ap")
        for path, form in (("/power", {"do": "reboot"}), ("/power-confirm", {"do": "reboot", "ticket": "0" * 32}), ("/power-cancel", {"ticket": "0" * 32})):
            self.assertEqual(self.http("POST", path, dict(form, token=token), address="ap")[0], 404)
        self.assertEqual(self.http("GET", "/setup/power", address="ap")[0], 302)
        self.nothing()
        self.assertEqual(self.hot.seen, [])

    def test_who_is_not_signed_in_sees_none_of_it(self):
        """None of this: on the sign-in page only Shut down…, which asks for the setup code first (test_firstoff.py)."""
        for path in ("/setup/", "/dashboard/signin", "/dashboard/"):
            text = self.http("GET", path)[2]
            for word in ("Reboot", "Halt", "action=/power"):
                self.assertNotIn(word, text, path)
            here = path in ("/setup/", "/dashboard/signin") and self.AT != "front"     # the two sign-in pages, on the unit's own network
            self.assertEqual(re.findall(r"<a [^>]*href='([^']*)'>Shut down…</a>", text), [powerpage.OFF] if here else [], path)
        for path in ("/dashboard/monitor", "/dashboard/meter"):
            self.assertNotIn("power", self.http("GET", path)[2])

    def test_what_the_page_says_afterwards(self):
        c = self.b.c
        for state, again, part in (("asked", False, "on its way"), ("asked", True, "started again since"), ("failed", False, "did not take it"), ("not", False, "was not done"),
                                   ("unknown", False, "not known"), ("unknown", True, "started again since"), ("still", False, "still running")):
            with self.subTest(state=state, again=again):
                c.state.set("power", [{"do": "shutdown", "state": state, "at": 1797500000, "boot": "x" if again else c.power.boot, "why": "<b>made up</b>"}])
                after = self.system()[2].split("<h2>Power</h2>")[1]
                self.assertIn(part, after)
                self.assertIn("Shut down, 2026-12-17", after)
                self.assertNotIn("<b>made up", after)
                self.assertEqual("&lt;b&gt;made up" in after, state in ("failed", "not"), "the reason")
        for odd in ("x", [5], [{}], [{"do": "<i>", "state": "asked", "at": "x"}], [{"do": "reboot", "state": "odd", "at": 5}], {}):
            c.state.set("power", odd)
            self.assertEqual(self.system()[0], 200)

    def test_nothing_of_it_is_written_where_it_does_not_belong(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            ticket = self.choose()[1]
            self.confirm(ticket=ticket)
            self.wait_for(1)
        self.assertEqual(err.getvalue(), "")
        for line in self.b.logs + self.unit.logs:
            for secret in (ticket, self.csrf, self.cookie.split("=")[1], self.b.c.net.claim):
                self.assertNotIn(secret, line)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Frontend(Pages):
    """All of that through an HTTPS frontend that the owner has set up: a program on the unit that passes the pages on under
    one name of its own. What it adds to a request is what Tailscale Serve adds; nothing of that counts for anything."""
    AT, HOST, ORIGIN = "front", FRONT, "https://" + FRONT
    ADDS = (("X-Forwarded-Host", FRONT), ("X-Forwarded-Proto", "https"), ("X-Forwarded-For", "100.64.0.7"),
            ("Tailscale-User-Login", "somebody@example.com"), ("Tailscale-User-Name", "Somebody"))

    def start(self, cable=True, wifi=None, callsign="ON0TST-HS", conf=""):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        b = super().start(cable, wifi, callsign, conf + "https_frontend_host = %s\nhttps_frontend_port = %d\n" % (FRONT, port))
        real = self.unit.port
        self.unit.port = lambda address: port if address == "front" else real(address)
        return b

    def http(self, method, path, form=None, host=None, address="front", cookie=None, headers=(), raw=None):     # pylint: disable=too-many-arguments
        if address == "front":
            headers = tuple(headers) + self.ADDS
        return super().http(method, path, form, host or (FRONT if address == "front" else "smartspot.local"), address, cookie, headers, raw)

    def test_it_is_what_the_units_own_network_has(self):
        here, there = [(re.sub(r"name=token value='[^']+'", "", text.split("<h2>Power</h2>")[1]), headers["content-security-policy"]) for _, headers, text in (
            self.system(), self.system(cookie=self.sign_in(address=test_lan.ETH), address=test_lan.ETH))]
        self.assertEqual(here, there)

    def test_where_it_is_not_this_frontend(self):
        """Its port is the unit's own, and only this one name is let in there; on the unit's network that name is nobody's."""
        ticket = self.choose("halt")[1]
        self.later(2)
        good = {"do": "halt", "ticket": ticket}
        for host, address in (("smartspot.local", "front"), (test_lan.ETH, "front"), ("evil.example", "front"), (FRONT + ":8443", "front"), (FRONT, test_lan.ETH)):
            with self.subTest(host=host, address=address):
                self.assertEqual(self.http("GET", "/setup/power", host=host, address=address, cookie=self.cookie)[0], 421)
                for path, form in (("/power", {"do": "halt"}), ("/power-confirm", good), ("/power-cancel", {"ticket": ticket})):
                    self.assertEqual(self.post(path, form, host=host, address=address)[0], 403)
        self.nothing()
        self.assertEqual(self.post("/power-confirm", good)[0], 200, "this test is about a question that was open all the time")

    def test_the_answer_is_through_before_the_frontend_goes(self):
        """It is stopped with the unit, and what it has not passed on by then never comes."""
        gone = threading.Event()
        self.systemd.then = gone.set
        ticket = self.choose("shutdown")[1]
        self.later(2)
        got = []
        with socket.create_server(("127.0.0.1", 0)) as door:

            def frontend():
                browser = door.accept()[0]
                with browser, socket.create_connection(("127.0.0.1", self.unit.port("front"))) as pages:
                    pages.sendall(browser.recv(65536))
                    said = b"".join(iter(lambda: pages.recv(65536), b""))               # all of it, and the pages have hung up ...
                    if not gone.wait(0.5):                                              # ... and then it is a while on its way
                        browser.sendall(said)

            t = threading.Thread(target=frontend)
            t.start()
            body = urllib.parse.urlencode({"token": self.csrf, "do": "shutdown", "ticket": ticket}).encode()
            with socket.create_connection(door.getsockname()) as s:
                s.sendall(b"POST /power-confirm HTTP/1.0\r\nHost: %s\r\nCookie: %s\r\nContent-Length: %d\r\n\r\n%s" % (FRONT.encode(), self.cookie.encode(), len(body), body))
                got = s.makefile("rb").read()
            t.join(10)
        self.assertIn(b"The unit shuts down", got, "the unit went, and who said yes does not know")
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_without_one_there_is_none(self):
        """The owner takes the name out of the configuration: that was the way there, also for a question that is open."""
        ticket = self.choose("halt")[1]
        self.later(2)
        self.b.c.cfg["https_frontend_host"] = ""
        self.run_for(10)
        self.assertIsNone(self.unit.lan.front)
        with self.assertRaises(OSError):
            self.post("/power-confirm", {"do": "halt", "ticket": ticket})
        self.nothing()


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Same(unittest.TestCase):
    """What is written in more than one place."""

    @staticmethod
    def text(path):
        with open(os.path.join(SRC, path), encoding="utf-8") as f:
            return f.read()

    def test_the_hotspot_program_and_the_controller(self):
        h, c, main = self.text("src/standby.h"), self.text("src/standby.c"), self.text("src/main.c")
        env = unit(self).env
        self.assertEqual(re.search(r'#define STANDBY_REQUEST\s+"([^"]+)"', h).group(1), env.run_dir[len(env.root):] + "/" + power.REQUEST)
        self.assertEqual((Board.ASK, Board.SAY), ("/run/smartspot-setup/" + power.REQUEST, power.ANSWER))
        self.assertIn('"%s/' + os.path.basename(power.ANSWER) + '"', c)
        self.assertIn("RuntimeDirectory=" + os.path.basename(os.path.dirname(power.ANSWER)) + "\n", self.text("systemd/smartspotd.service"))
        most = int(re.search(r"#define STANDBY_MAX_MS\s+(\d+)", h).group(1))
        self.assertLess(power.HOLD * 1000, most)
        self.assertEqual(most, 120000)
        self.assertGreaterEqual(power.HOLD, power.RUN + 30, "the channel could open again while the unit goes down")
        self.assertGreaterEqual(power.WATCH, power.HOLD, "a second one could be asked for while the first still has the channel")
        self.assertIn("standby_new(STANDBY_REQUEST", main)
        for word in ("held", "busy", "open"):
            self.assertIn('"%s"' % word, c)

    def test_the_controller_waits_longer_than_the_answer_gets(self):
        """Between its yes and the word "go" is the time in which the answer gets to the browser."""
        waits_for = int(re.search(r"\n                conn\.settimeout\((\d+)\)\n", self.text("image/setup/smartspot_setup/daemon.py")).group(1))
        self.assertLessEqual(2 * powerpage.ARRIVE, waits_for)

    def test_every_word_for_what_is_going_on_has_a_sentence(self):
        busy = self.text("src/engine.c").split("const char *engine_busy(", 1)[1].split("\n}\n", 1)[0]
        words = set(re.findall(r'return "(\w+)";', busy))
        self.assertEqual(words, set(BUSY) | set(IDLE) - {""})
        self.assertEqual(set(power.IN_USE), set(BUSY))
        c = self.text("src/standby.c")
        for word in set(IDLE) - {""}:
            self.assertIn('"%s"' % word, c)

    def test_the_pages_offer_what_the_controller_does(self):
        self.assertEqual(sorted(powerpage.ACTIONS), sorted(ARGV))
        self.assertEqual(sorted(power.COMMANDS), sorted(ARGV))

    def test_what_the_services_may_do_is_as_it_was(self):
        for name, digest in (("image/systemd/smartspot-setup.service", "SETUP"), ("image/systemd/smartspot-setup-lan.service", "LAN"), ("image/systemd/smartspot-setup-portal.service", "PORTAL"),
                             ("systemd/smartspotd.service", "DAEMON")):
            with self.subTest(name):
                self.assertIn("NoNewPrivileges=yes\n", self.text(name), digest)
        for name in ("image/systemd/smartspot-setup-lan.service", "image/systemd/smartspot-setup-portal.service"):
            self.assertIn("\nUser=smartspot-setup\n", self.text(name))
            self.assertIn("\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE\n", self.text(name))
        code = self.text("image/setup/smartspot_setup/power.py") + self.text("image/setup/smartspot_setup/powerpage.py")
        for word in ("sudo", "shell", "--force", "os.system", "popen", "Popen", "subprocess", "sysrq", "/sbin/"):
            self.assertNotIn(word, code)


if __name__ == "__main__":
    unittest.main()
