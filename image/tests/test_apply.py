#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""A change of the links that was saved, on its way into the hotspot program that is
running (setup/smartspot_setup/apply.py).

  Saved   the controller, on a simulated unit whose hotspot program does what
          src/apply.c does (sim.Hotspot): taken over once, and only for what was
          really saved; when the channel is free; the last of several saves; what
          was there before is back when the program does not stay up with it; cut
          off anywhere: all of it or nothing; and what the pages hear meanwhile.
  Pages   the same over HTTP: for who is signed in, and for nobody else.
  Same    the words, paths and numbers that the program, its unit, the controller
          and the page share are the same in all four.

The program's own half is tested in tests/apply: src/apply.c by itself, and all of
it together under a real systemd with a pretended radio.

Every callsign, key and password here is made up.
"""
import json
import os
import re
import stat
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
from sim import Hotspot                                            # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_links import CONF as LINKS                               # noqa: E402  pylint: disable=wrong-import-position
from test_links import SECRETS, card, changed_lines, sets          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apply, links, retire                   # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
# a unit whose links still have aliases and a linger_sec, and one from which those were taken out already (retire.py does that at
# the first start; how that goes together with a save on its way: test_a_unit_that_still_has_aliases_when_the_power_goes)
ALIASED = LINKS.replace("[brandmeister]\n", "[brandmeister]\nlinger_sec    = 30                        # of its own,\n"
                        "                                          #   on two lines\n").replace("[echolink]\n", "[echolink]\nlinger_sec = 0\n")
CONF = retire.strip(ALIASED)[0]
GONE = ("alias", "linger_sec", "                                          #")       # how those lines begin
NEW = ("reflector", "username", "ON0NEW-T")
OTHER = ("reflector", "username", "ON0OTH-T")


def text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


class Cut(BaseException):
    """The power goes."""


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Saved(unittest.TestCase):
    def setUp(self, knows=True, conf=CONF):
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.b.boot()
        self.path = card(self, self.b, conf)
        self.mark = self.b.env.p(apply.MARK)
        self.kept = self.b.env.state_dir + "/links-before.conf"
        self.h = Hotspot(self.b.world, knows)
        self.h.start()
        self.b.run(30)
        self.b.world.calls.clear()
        self.b.logs.clear()

    def save(self, *triples):
        return self.b.ask({"op": "links-set", "sets": sets(*triples)})

    def at(self):
        return self.b.ask({"op": "links-get"})["apply"]

    def now(self):
        a = self.at()
        return a["state"], a["why"]

    def follow(self, seconds, word=None):
        """What the pages hear, whenever it is something else; about this save."""
        seen = []
        for _ in range(seconds):
            a = self.at()
            if word is not None:
                self.assertEqual(a["id"], word, "another save than the one that was asked about")
            if not seen or seen[-1] != (a["state"], a["why"]):
                seen.append((a["state"], a["why"]))
            self.b.run(1)
        return seen

    def told(self):
        """What systemd was told (not: asked) about the hotspot program."""
        return [c for c, _ in self.b.world.calls if c[0] == "systemctl" and "smartspotd.service" in c and c[1] not in ("show", "is-active", "is-enabled")]

    def untouched(self, starts=1):
        self.assertEqual(text(self.path), CONF)
        self.assertIsNone(text(self.mark))
        self.assertFalse(os.path.exists(self.kept))
        self.assertIsNone(self.at())
        self.b.run(300)
        self.assertEqual(len(self.h.starts), starts, "the hotspot program was started again")
        self.assertEqual(self.told(), [])

    # ---- one save ------------------------------------------------------------------------------

    def test_a_saved_change_runs_a_little_later_and_once(self):
        ans = self.save(NEW, ("reflector", "auth_key", "made-up-new-key-9"))
        self.assertEqual((ans["ok"], ans["saved"]), (True, 2))
        self.assertEqual((ans["apply"]["state"], ans["apply"]["why"]), ("waiting", "settling"))
        word = ans["apply"]["id"]
        self.assertRegex(word, r"\A[A-Za-z0-9_-]{8,64}\Z")
        self.assertEqual(text(self.mark), word + "\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.mark).st_mode), 0o644, "the hotspot program reads it as its own user")
        new = text(self.path)
        self.assertEqual([x[1] for x in changed_lines(CONF, new)], ["auth_key      = made-up-new-key-9", "username      = ON0NEW-T"])
        self.assertEqual(self.follow(60, word), [("waiting", "settling"), ("waiting", "still"), ("starting", ""), ("active", "")])
        self.assertEqual([(t, quiet) for _, t, quiet in self.h.starts], [(CONF, False), (new, True)])
        self.b.run(3600)
        self.assertEqual(len(self.h.starts), 2, "and that was it")
        self.assertEqual(self.told(), [], "systemd was told to do something: the hotspot program ends by itself, when nobody is talking")
        self.assertTrue(any("the hotspot program runs" in x for x in self.b.logs), self.b.logs)

    def test_what_was_there_is_kept_until_the_program_runs_on_the_new_one(self):
        self.h.busy = "receiving"
        self.save(NEW)
        self.assertEqual(text(self.kept), CONF)
        self.assertEqual(stat.S_IMODE(os.stat(self.kept).st_mode), 0o600)
        self.b.run(600)
        self.assertEqual(text(self.kept), CONF)
        self.h.busy = ""
        self.b.run(15)
        self.assertEqual(self.now()[0], "starting")
        self.assertEqual(text(self.kept), CONF, "it only just started")
        self.b.run(30)
        self.assertEqual(self.now(), ("active", ""))
        self.assertFalse(os.path.exists(self.kept))

    def test_aliases_are_no_change_any_more(self):
        """The aliases of the links are retired (retire.py): there is no request to save them, and nothing is applied."""
        ans = self.b.ask({"op": "links-aliases", "section": "echolink", "aliases": [{"key": 70, "call": "ON0CCC-L", "name": "Gent"}]})
        self.assertEqual((ans.get("ok"), ans.get("apply")), (False, None))
        self.assertEqual(len(self.h.starts), 1)
        self.assertFalse(os.path.exists(self.kept))
        self.untouched()

    def test_nothing_that_is_not_a_change_is_applied(self):
        for req, ok in (({"op": "links-get"}, True), ({"op": "status"}, True), ({"op": "links-set", "sets": []}, False),
                        ({"op": "links-set", "sets": sets(("reflector", "username", "ON0TST-T"))}, True),       # as it is
                        ({"op": "links-set", "sets": sets(("reflector", "auth_key", "***"))}, False),           # as it is shown
                        ({"op": "links-aliases", "section": "reflector", "aliases": []}, False),             # retired
                        ({"op": "links-set", "sets": sets(NEW, ("reflector", "port", "0"))}, False),            # one of two is not right
                        ({"op": "links-set", "sets": sets(("control", "password", "x"))}, False),
                        ({"op": "links-set", "sets": sets(("node", "callsign", "ON0XXX"))}, False),
                        ({"op": "links-aliases", "section": "reflector", "aliases": "x"}, False),
                        ({"op": "links-apply"}, False), ({"op": "links-restart"}, False)):
            ans = self.b.ask(req)
            self.assertEqual(ans.get("ok"), ok, (req, ans))
            self.assertIsNone(ans.get("apply"), req)
            self.assertIn(ans.get("saved", 0), (0,), req)
        self.assertEqual([x for x in self.b.logs if x.startswith("links:")], [], "the log tells of a change that was none")
        self.untouched()

    def test_after_a_save_that_changed_nothing_the_one_before_is_still_what_is_told(self):
        word = self.save(NEW)["apply"]["id"]
        ans = self.save(NEW)
        self.assertEqual((ans["saved"], ans["apply"]["id"]), (0, word))
        self.b.run(60)
        self.assertEqual(self.save(NEW)["apply"], {"id": word, "state": "active", "why": ""})
        self.assertEqual(len(self.h.starts), 2)

    # ---- when ----------------------------------------------------------------------------------

    def test_it_waits_as_long_as_the_channel_is_in_use_and_says_for_what(self):
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(10)
        for busy in apply.BUSY:
            self.h.busy = busy
            self.b.run(60)
            self.assertEqual(self.at(), {"id": word, "state": "waiting", "why": busy})
        self.h.busy = "another"                 # a word this does not know is not passed on
        self.b.run(5)
        self.assertEqual(self.now(), ("waiting", "busy"))
        self.assertEqual(len(self.h.starts), 1)
        self.h.busy = ""
        self.assertEqual(self.follow(60, word), [("waiting", "busy"), ("waiting", "still"), ("starting", ""), ("active", "")])
        self.assertEqual(len(self.h.starts), 2, "once")

    def test_saves_that_follow_each_other_are_applied_together_the_last_one(self):
        words = []
        for i in range(6):
            words.append(self.save(("reflector", "username", "ON0TS%d-T" % i))["apply"]["id"])
            self.b.run(3)
        self.assertEqual(len(set(words)), 6, "every save has a word of its own")
        self.assertEqual(self.follow(60, words[-1])[-1], ("active", ""))
        self.assertEqual(len(self.h.starts), 2, "one start for all of them")
        self.assertIn("username      = ON0TS5-T", self.h.starts[-1][1])

    def test_a_save_while_another_is_still_waiting(self):
        self.h.busy = "receiving"
        first = self.save(NEW)["apply"]["id"]
        self.b.run(60)
        self.assertEqual(self.at(), {"id": first, "state": "waiting", "why": "receiving"})
        second = self.save(OTHER)["apply"]["id"]
        self.assertNotEqual(first, second)
        self.b.run(60)
        self.assertEqual(self.at(), {"id": second, "state": "waiting", "why": "receiving"})
        self.assertEqual(text(self.kept), CONF, "what it would go back to is what the program runs on, not the first save")
        self.h.busy = ""
        self.follow(60, second)
        self.assertEqual([t.count("ON0OTH-T") for _, t, _ in self.h.starts], [0, 1])

    def test_a_save_while_the_program_is_starting_with_another(self):
        self.save(NEW)
        self.b.run(15)
        self.assertEqual(self.now()[0], "starting")
        first = text(self.path)
        self.h.lasts, self.h.bad = 0, lambda t: False
        second = self.save(OTHER)["apply"]["id"]
        self.assertNotEqual(self.now()[0], "active", "the program is not started on this one")
        self.assertEqual(text(self.kept), CONF, "the program is up with the first one, but has not proven itself with it")
        self.assertIn(("active", ""), self.follow(90, second))
        self.assertEqual([x for _, x, _ in self.h.starts], [CONF, first, text(self.path)])

    def test_a_program_that_was_stopped_stays_stopped(self):
        self.h.stop()
        word = self.save(NEW)["apply"]["id"]
        self.assertEqual(self.follow(600, word), [("stopped", "off")])
        self.assertEqual((len(self.h.starts), self.told()), (1, []))
        self.h.start()                          # somebody starts it
        self.assertEqual(self.follow(60, word), [("starting", ""), ("active", "")])
        self.assertEqual(len(self.h.starts), 2)

    def test_stopped_while_it_waits(self):
        self.h.busy = "receiving"
        self.save(NEW)
        self.b.run(60)
        self.h.stop()
        self.h.busy = ""
        self.b.run(600)
        self.assertEqual(self.now(), ("stopped", "off"))
        self.assertEqual((len(self.h.starts), self.told()), (1, []))
        self.assertEqual(text(self.kept), CONF)
        self.assertIn("ON0NEW-T", text(self.path))

    def test_a_start_condition_that_says_no_is_no_failure(self):
        self.save(NEW)
        self.h.gate = False                     # no callsign any more, or the bench's own gate is shut
        self.assertEqual(self.follow(600)[-1], ("stopped", "gate"))
        self.assertEqual((len(self.h.starts), self.told()), (1, []))
        self.assertIn("ON0NEW-T", text(self.path), "what was saved stays saved")
        self.h.gate = True
        self.h.start()
        self.assertEqual(self.follow(60)[-1], ("active", ""))

    def test_a_program_that_does_not_take_over_saved_links_by_itself(self):
        self.setUp(knows=False)
        word = self.save(NEW)["apply"]["id"]
        self.assertEqual(self.follow(600, word), [("manual", "old")])
        self.assertEqual((len(self.h.starts), self.told()), (1, []))
        self.h.knows = True                     # the new one, started by hand
        self.h.stop()
        self.h.start()
        self.assertEqual(self.follow(60, word), [("starting", ""), ("active", "")])

    def test_a_program_that_has_only_just_started(self):
        self.setUp(knows=False)
        self.h.stop()
        self.h.start()
        self.assertEqual(self.save(NEW)["apply"]["state"], "starting", "its file may still come")
        self.b.run(15)
        self.assertEqual(self.now(), ("manual", "old"))

    def test_other_settings_were_changed_too(self):
        self.h.takes = lambda old, new: "manual"
        word = self.save(NEW)["apply"]["id"]
        self.assertEqual(self.follow(600, word), [("waiting", "settling"), ("manual", "other")])
        self.assertEqual((len(self.h.starts), self.told()), (1, []))
        self.h.stop()
        self.h.start()
        self.assertEqual(self.follow(60, word), [("starting", ""), ("active", "")])

    # ---- when it goes wrong --------------------------------------------------------------------

    def test_the_program_does_not_come_up_with_it(self):
        os.chmod(self.path, 0o660)
        self.h.bad = lambda t: "ON0NEW-T" in t
        word = self.save(NEW)["apply"]["id"]
        seen = self.follow(120, word)
        self.assertEqual(seen[:3], [("waiting", "settling"), ("waiting", "still"), ("starting", "")])
        self.assertEqual(seen[-1], ("restored", "up"), seen)
        self.assertNotIn(("active", ""), seen)
        self.assertEqual(text(self.path), CONF, "what was there before is not back as it was")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o660)
        self.assertFalse(os.path.exists(self.kept))
        tries = [("ON0NEW-T" in t, quiet) for _, t, quiet in self.h.starts]
        self.assertEqual(tries, [(False, False)] + [(True, True)] * apply.TRIES + [(False, True)], "how often it was tried, and every one of them quietly")
        self.assertEqual(self.told(), [], "systemd starts it again by itself")
        self.assertTrue(any("does not stay up" in x and "back" in x for x in self.b.logs), self.b.logs)
        self.b.run(3600)
        self.assertEqual(len(self.h.starts), len(tries), "no loop")
        self.assertEqual(self.at(), {"id": word, "state": "restored", "why": "up"}, "and it is still told")
        word = self.save(OTHER)["apply"]["id"]              # the next one is a new one
        self.assertEqual(self.follow(60, word)[-1], ("active", ""))

    def test_the_next_save_comes_before_the_controller_has_looked(self):
        """The page says "in use" as soon as the program does; the controller looks every few seconds."""
        with mock.patch.object(apply.Apply, "tick", lambda _: None):
            self.save(NEW)
            self.b.until(lambda: self.now() == ("active", ""), 90, "the first one is in use")
            first = text(self.path)
            self.save(OTHER)
        self.assertEqual(text(self.kept), first, "the program has proven itself with the first one: that is what there is to go back to")
        self.h.bad = lambda t: "ON0OTH-T" in t
        self.assertEqual(self.follow(120)[-1], ("restored", "up"))
        self.assertEqual(text(self.path), first, "a change that was in use is gone with the one after it")

    def test_it_comes_up_and_goes_down_again(self):
        self.h.bad, self.h.lasts = lambda t: "ON0NEW-T" in t, 12
        self.save(NEW)
        seen = self.follow(200)
        self.assertEqual(seen[-1], ("restored", "up"), seen)
        self.assertNotIn(("active", ""), seen, "up for a moment is not in use")

    def test_the_one_before_does_not_come_up_either(self):
        self.save(NEW)
        self.h.bad = lambda t: True                         # it was not the change: the sound card is gone
        seen = self.follow(200)
        self.assertEqual(seen[-1], ("failed", "both"), seen)
        self.assertEqual(text(self.path), CONF)
        mark = text(self.mark)
        told = len(self.b.logs)
        self.b.run(3600)
        self.assertEqual((text(self.path), text(self.mark), self.told()), (CONF, mark, []), "nothing more is tried")
        self.assertEqual(len(self.b.logs), told, "said once")
        self.h.bad = lambda t: False                        # it is there again
        self.b.run(60)
        self.assertEqual(self.now(), ("restored", "up"))

    def test_a_copy_that_cannot_be_removed_is_put_back_once(self):
        self.save(NEW)
        self.h.bad = lambda t: True
        with mock.patch.object(apply, "_remove", lambda path: None):
            self.assertEqual(self.follow(300)[-1], ("failed", "both"))
        self.assertEqual(len([x for x in self.b.logs if "from before it is back" in x]), 1, self.b.logs)

    def test_systemd_gave_up_on_it(self):
        self.h.limit, self.h.bad = 3, lambda t: "ON0NEW-T" in t
        word = self.save(NEW)["apply"]["id"]
        self.assertEqual(self.follow(120, word)[-1], ("restored", "up"))
        self.assertEqual(text(self.path), CONF)
        self.assertEqual(self.told(), [["systemctl", "reset-failed", "smartspotd.service"], ["systemctl", "start", "--no-block", "smartspotd.service"]])
        self.assertTrue(self.h.starts[-1][2], "a start nobody asked for keys the transmitter")
        self.b.run(3600)
        self.assertEqual(len(self.told()), 2, "once")

    def test_systemd_gives_up_on_the_one_before_too(self):
        self.h.limit, self.h.bad = 3, lambda t: True
        self.save(NEW)
        self.assertEqual(self.follow(300)[-1], ("failed", "both"))
        self.b.run(3600)
        self.assertEqual(len(self.told()), 2, "once")

    def test_it_had_failed_before_the_save(self):
        self.h.limit, self.h.bad = 2, lambda t: "ON0TST-T" in t     # what is saved puts it right
        self.h.crash()
        self.b.run(30)
        self.assertEqual(self.h.state, "failed")
        before = len(self.h.starts)
        word = self.save(NEW)["apply"]["id"]
        self.assertEqual(self.follow(60, word)[-1], ("active", ""))
        self.assertEqual(len(self.h.starts), before + 1)
        self.assertEqual(self.told(), [["systemctl", "reset-failed", "smartspotd.service"], ["systemctl", "start", "--no-block", "smartspotd.service"]])
        self.assertFalse(os.path.exists(self.kept))

    def test_it_never_came_up_so_there_is_nothing_to_go_back_to(self):
        self.h.bad = lambda t: True
        self.h.crash()
        self.b.run(30)
        word = self.save(NEW)["apply"]["id"]
        self.assertFalse(os.path.exists(self.kept), "a configuration the program does not run on was kept as a good one")
        self.assertEqual(self.follow(60, word)[-1], ("failed", ""))
        self.assertIn("ON0NEW-T", text(self.path), "what was saved stays saved")
        self.h.bad = lambda t: False
        self.b.run(60)
        self.assertEqual(self.at(), {"id": word, "state": "active", "why": ""})

    def test_a_file_that_somebody_else_changed_meanwhile_is_not_put_back(self):
        self.h.bad = lambda t: "ON0NEW-T" in t
        self.save(NEW)
        mine = text(self.path).replace("Oostende", "Gent")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(mine)
        self.assertEqual(self.follow(120)[-1], ("failed", ""))
        self.assertEqual(text(self.path), mine)

    def test_the_program_says_it_cannot_start_with_it(self):
        self.h.takes = lambda old, new: "refused"
        word = self.save(NEW)["apply"]["id"]
        seen = self.follow(60, word)
        self.assertEqual(seen[-1], ("restored", "up"), seen)
        self.assertEqual(text(self.path), CONF)
        self.assertEqual(len(self.h.starts), 1, "it never stopped")

    def test_a_write_that_fails_saves_nothing_and_applies_nothing(self):
        for what in ("smartspotd.conf", "links-before.conf"):
            real = os.replace

            def broken(a, b, what=what, real=real):
                if os.path.basename(b) == what:
                    raise OSError(28, "No space left on device")
                return real(a, b)

            with self.subTest(what), mock.patch("os.replace", broken):
                ans = self.save(NEW)
                self.assertEqual(ans.get("ok"), False, ans)
                self.assertIsNone(ans.get("apply"))
            self.untouched()
        self.save(NEW)                                      # and the next one is like any other
        self.assertEqual(self.follow(60)[-1], ("active", ""))

    def test_a_failed_write_leaves_the_save_before_it_as_it_was(self):
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(30)
        one, real = text(self.path), os.replace

        def broken(a, b):
            if b == self.path:
                raise OSError(28, "No space left on device")
            return real(a, b)

        with mock.patch("os.replace", broken):
            self.assertEqual(self.save(OTHER).get("ok"), False)
        self.assertEqual((text(self.path), text(self.mark), text(self.kept)), (one, word + "\n", CONF))
        self.h.busy = ""
        self.assertEqual(self.follow(60, word)[-1], ("active", ""))

    def test_the_program_could_not_be_told(self):
        os.mkdir(self.mark)
        ans = self.save(NEW)
        self.assertEqual((ans["ok"], ans["saved"], ans["apply"]["state"]), (True, 1, "waiting"), "it IS saved")
        self.b.run(60)
        self.assertEqual((self.now(), len(self.h.starts)), (("waiting", "settling"), 1))
        self.assertEqual(len([x for x in self.b.logs if "links.saved" in x]), 1, "said once")
        os.rmdir(self.mark)
        self.assertEqual(self.follow(60, ans["apply"]["id"])[-1], ("active", ""))
        self.assertEqual(len(self.h.starts), 2)

    def test_the_word_for_the_program_is_lost(self):
        """Somebody tidies up in /etc/smartspotd: the save is not left hanging for ever."""
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(10)
        os.remove(self.mark)
        self.b.run(10)
        self.assertEqual((text(self.mark), self.now()), (word + "\n", ("waiting", "receiving")))
        self.h.busy = ""
        while self.h.state == "active":
            self.b.run(1)
        os.remove(self.mark)                                        # and when the program is about to read it
        seen = self.follow(90, word)
        self.assertEqual(seen[-1], ("active", ""), seen)
        self.assertEqual((len(self.h.starts), text(self.mark)), (2, word + "\n"))
        os.remove(self.mark)                                        # when all is done nobody needs it
        self.b.run(60)
        self.assertEqual((self.now(), text(self.mark), len(self.h.starts)), (("active", ""), None, 2))

    def test_the_power_goes_at_any_moment(self):
        """Before and after every single file that a save puts in its place."""
        done = []
        for after in (False, True):
            for n in range(1, 20):
                self.setUp()
                left = [n]
                real = os.replace

                def cut(a, b, left=left, real=real, after=after):
                    left[0] -= 1
                    if left[0] == 0 and after:
                        real(a, b)
                    if left[0] <= 0:
                        raise Cut()
                    return real(a, b)

                with mock.patch("os.replace", cut):
                    try:
                        self.save(NEW)
                    except Cut:
                        pass
                whole = left[0] > 0
                self.h.stop()                               # everything starts again
                self.b.boot()
                self.h.start()
                self.b.run(90)
                a, now = self.at(), text(self.path)
                with self.subTest(n=n, after=after):
                    self.assertFalse(os.path.exists(self.kept))
                    self.assertEqual(self.told(), [])
                    if now == CONF:
                        self.assertIsNone(a, "nothing was saved, and something is told")
                        self.assertIsNone(text(self.mark))
                    else:
                        self.assertIn("ON0NEW-T", now)
                        self.assertEqual((a["state"], a["id"] + "\n"), ("active", text(self.mark)))
                        self.assertEqual(self.h.text, now)
                done.append((after, n, now != CONF))
                if whole:
                    break
            self.assertTrue(whole, "more files than this test knows")
        self.assertIn(False, [x[2] for x in done])
        self.assertIn(True, [x[2] for x in done])

    def test_a_unit_that_still_has_aliases_when_the_power_goes(self):
        """The first start after the update, which takes the aliases and the lingers of the links out, comes after the power
        went in the middle of a save: the save goes on, or is gone, as it would have been; no such line is left, nothing of
        the save is lost or told twice, and the copy that comes back when the program does not stay up has none either."""
        self.assertEqual((len(ALIASED.split("\n")) - len(CONF.split("\n")), [x for x in CONF.split("\n") if x.startswith(GONE)]), (7, []))
        done = []
        for after in (False, True):
            for n in range(1, 20):
                self.setUp(conf=ALIASED)
                self.assertIn("alias         = 9990 Parrot", text(self.path))
                left = [n]
                real = os.replace

                def cut(a, b, left=left, real=real, after=after):
                    left[0] -= 1
                    if left[0] == 0 and after:
                        real(a, b)
                    if left[0] <= 0:
                        raise Cut()
                    return real(a, b)

                with mock.patch("os.replace", cut):
                    try:
                        self.save(NEW)
                    except Cut:
                        pass
                whole = left[0] > 0
                kept = text(self.kept)
                self.h.stop()                               # everything starts again, and the aliases are retired
                self.b.boot()
                self.assertTrue(any("4 alias line(s), 2 linger_sec line(s)" in line for line in self.b.logs), (after, n))
                if kept is not None and os.path.exists(self.kept):
                    self.assertEqual(text(self.kept), retire.strip(kept)[0], "the copy from before the save keeps those lines")
                self.h.start()
                self.b.run(90)
                a, now = self.at(), text(self.path)
                with self.subTest(n=n, after=after):
                    self.assertFalse([x for x in now.split("\n") if x.startswith(GONE)], "such a line is left")
                    self.assertFalse(os.path.exists(self.kept))
                    self.assertEqual(self.told(), [])
                    if now == CONF:
                        self.assertIsNone(a, "nothing was saved, and something is told")
                        self.assertIsNone(text(self.mark))
                    else:
                        self.assertEqual(now, retire.strip(links.change(ALIASED, sets(NEW))[0])[0], "more or less than the save, or the aliases")
                        self.assertEqual((a["state"], a["id"] + "\n"), ("active", text(self.mark)))
                        self.assertEqual(self.h.text, now)
                done.append((after, n, now != CONF))
                if whole:
                    break
            self.assertTrue(whole, "more files than this test knows")
        self.assertIn(False, [x[2] for x in done])
        self.assertIn(True, [x[2] for x in done])

    def test_a_save_that_does_not_last_on_a_unit_that_had_aliases(self):
        """The aliases and lingers are taken out while a save waits; the program does not stay up with that save: what comes
        back is the configuration from before the save, without those lines."""
        self.setUp(conf=ALIASED)
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(20)
        self.assertIn("alias", text(self.kept))
        self.b.boot()
        self.assertEqual(text(self.kept), CONF)
        self.assertEqual(self.at()["id"], word, "the save that was on its way is still the one")
        self.h.busy, self.h.bad = "", lambda t: "ON0NEW-T" in t
        self.b.run(13)
        self.assertEqual(self.follow(90, word)[-1], ("restored", "up"))
        self.assertEqual(text(self.path), CONF)

    def test_the_setup_service_starts_again_while_a_save_is_on_its_way(self):
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(20)
        self.b.boot()
        self.assertEqual(self.at(), {"id": word, "state": "waiting", "why": "receiving"})
        self.h.busy, self.h.bad = "", lambda t: "ON0NEW-T" in t
        self.b.run(13)
        self.b.boot()                                       # and while the program does not come up
        self.assertEqual(self.follow(90, word)[-1], ("restored", "up"))
        self.assertEqual(text(self.path), CONF)

    def test_whatever_is_where_the_program_says_what_it_does(self):
        """That directory is the hotspot program's own: what is in it is read with care, and believed as little."""
        self.h.busy = "receiving"
        word = self.save(NEW)["apply"]["id"]
        self.b.run(20)
        self.h.step = lambda: None                          # it writes nothing any more
        path = self.b.env.p(apply.STATUS)
        good = text(path)
        self.assertEqual(self.at()["why"], "receiving")
        secret = self.b.env.state_dir + "/state.json"
        for put in (lambda: os.mkfifo(path), lambda: os.mkdir(path), lambda: os.symlink(secret, path),
                    *[lambda data=data: self._put(path, data) for data in (
                        b"", b"\0" * 100, b"\xff\xfe\xfd", b"pid", b"pid=x\n", good.encode() + b"x" * 5000, b"pid=1\n" + good.encode(),
                        good.encode().replace(b"pid=", b"pid=9"), good.encode().replace(b"why=receiving", b"why=<b>hello</b>"),
                        good.encode().replace(b"state=waiting", b"state=<b>hello</b>"), good.encode().replace(b"wanted=", b"wanted=x"))]):
            self._gone(path)
            put()
            a = self.at()
            self.assertEqual(a["id"], word)
            self.assertNotEqual(a["state"], "active")
            self.assertIn(a["state"], apply.STATES)
            self.assertIn(a["why"], apply.WHY)
            self.b.run(6)
        self._gone(path)
        self._put(path, good.replace("active=", "active=" + word).replace("state=waiting", "state=running").replace("pid=", "pid=9").encode())
        self.b.run(6)
        self.assertNotEqual(self.now()[0], "active", "another program than the one systemd runs")
        self._gone(path)
        fits = good.replace("active=", "active=" + word).replace("state=waiting", "state=running").encode()
        self._put(path + ".elsewhere", fits)
        os.symlink(path + ".elsewhere", path)
        self.b.run(6)
        self.assertNotEqual(self.now()[0], "active", "a link leads to files the hotspot program may not read itself")
        self.assertEqual(text(self.kept), CONF)
        self.assertEqual(self.told(), [])

    @staticmethod
    def _put(path, data):
        with open(path, "wb") as f:
            f.write(data)

    @staticmethod
    def _gone(path):
        if os.path.isdir(path) and not os.path.islink(path):
            os.rmdir(path)
        elif os.path.lexists(path):
            os.remove(path)

    def test_systemd_does_not_answer(self):
        self.save(NEW)
        real = self.b.world.run
        self.b.world.run = lambda cmd, data=None: (124, "", "systemctl: no answer in 10 s") if cmd[0] == "systemctl" else real(cmd, data)
        self.b.run(60)
        a = self.at()
        self.assertEqual((a["state"], a["why"]), ("unknown", ""))
        self.assertEqual(text(self.kept), CONF)
        self.b.world.run = real
        self.b.run(30)
        self.assertEqual(self.now(), ("active", ""))

    def test_a_record_that_is_none(self):
        for bad in (None, [], "x", {}, {"id": 5}, {"id": "a b", "sum": "x", "phase": "saved"}, {"id": "abcdefgh", "phase": "what"},
                    {"id": "abcdefgh", "sum": "0" * 64, "phase": "saved", "starts": "x"}):
            self.b.c.state.set("links", bad)
            with open(self.kept, "w", encoding="utf-8") as f:
                f.write("[reflector]\nhost = long.ago.example\n")
            self.b.boot()
            self.assertIsNone(self.at(), bad)
            self.assertFalse(os.path.exists(self.kept), "a copy that belongs to no save would come back with the next one")
            self.b.run(6)
        self.untouched()

    def test_no_secret_is_told_or_left_behind(self):
        self.h.bad = lambda t: "ON0NEW-T" in t
        self.save(NEW, ("reflector", "auth_key", "made-up-new-key-9"))
        self.b.run(10)
        self.b.assert_secret_only_in("made-up-new-key-9", ["/etc/smartspotd/smartspotd.conf"])
        self.b.assert_secret_only_in(SECRETS["refl"], ["/var/lib/smartspot-setup/links-before.conf"])
        self.b.run(120)
        self.assertEqual(self.now(), ("restored", "up"))
        self.b.assert_secret_only_in("made-up-new-key-9", [])
        self.b.assert_secret_only_in(SECRETS["refl"], ["/etc/smartspotd/smartspotd.conf"])


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    LINKS = "/dashboard/links"

    def card_unit(self):
        b = self.unit()
        card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.h = Hotspot(b.world)
        self.h.start()
        self.run_for(30)
        return b

    def get(self, cookie=None, **kw):
        status, _, body = self.http("GET", self.LINKS, cookie=cookie, **kw)
        return status, (json.loads(body) if body.startswith("{") else body)

    def post(self, cookie, token, data=None, op="set", **kw):
        status, _, body = self.http("POST", self.LINKS, {"token": token, "op": op, "data": json.dumps(data or {"sets": sets(NEW)})}, cookie=cookie, **kw)
        return status, (json.loads(body) if body.startswith("{") else body)

    def test_saved_and_followed_until_it_is_in_use(self):
        self.card_unit()
        cookie = self.sign_in()
        got = self.get(cookie)[1]
        self.assertEqual(sorted(got), ["apply", "config", "lookup", "lookup_by", "ok", "token"])     # who chose the lookup (test_lookup.py)
        self.assertIsNone(got["apply"], "nothing was saved yet")
        status, ans = self.post(cookie, got["token"])
        self.assertEqual(status, 200)
        self.assertEqual(sorted(ans), ["apply", "ok", "saved"])
        self.assertEqual((ans["apply"]["state"], ans["apply"]["why"]), ("waiting", "settling"))
        seen = []
        for _ in range(60):
            a = self.get(cookie)[1]["apply"]
            self.assertEqual((sorted(a), a["id"]), (["id", "state", "why"], ans["apply"]["id"]))
            if a["state"] not in seen:
                seen.append(a["state"])
            self.run_for(1)
        self.assertEqual(seen, ["waiting", "starting", "active"])
        self.assertEqual(len(self.h.starts), 2)
        self.assertEqual(self.backend.passed_on(), [], "nothing of it goes to the hotspot program's control port")
        self.assertEqual(self.post(cookie, got["token"])[1], {"ok": True, "saved": 0, "apply": a}, "the same again: nothing new")

    def test_who_may_not_save_applies_nothing_and_hears_nothing(self):
        b = self.card_unit()
        data = {"sets": sets(NEW)}
        self.assertEqual(self.get()[0], 401)
        self.assertEqual(self.post(None, self.token())[0], 403, "not signed in")
        self.assertEqual(self.post("smartspot_setup=" + "A" * 32, self.token())[0], 403)
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.post(cookie, bad)[0], 403, "the token of another page")
        self.assertEqual(self.post(cookie, token, headers=(("Origin", "http://evil.example"),))[0], 403)
        self.assertEqual(self.post(cookie, token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        for op, bad in (("apply", data), ("restart", {}), ("set", {"sets": sets(NEW), "apply": 1}), ("set", {"sets": sets(("reflector", "port", "0"))})):
            self.assertEqual(self.post(cookie, token, bad, op)[0], 400, op)
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.post(cookie, token)[0], 403, "signed out")
        self.assertIsNone(text(b.env.p(apply.MARK)))
        self.assertEqual(text(b.env.node_conf).count("ON0NEW-T"), 0)
        self.run_for(60)
        self.assertEqual(len(self.h.starts), 1)
        cookie = self.sign_in()                             # and what is told is told to who is signed in only
        self.post(cookie, self.get(cookie)[1]["token"])
        for path in ("/", "/setup/", "/dashboard/", "/dashboard/monitor", "/dashboard/session", self.LINKS, self.LINKS + "/", self.LINKS + "/apply"):
            status, _, body = self.http("GET", path)
            self.assertNotIn(text(b.env.p(apply.MARK)).strip(), body, path)
            self.assertNotIn("settling", body if path != "/dashboard/" else "", path)
        self.run_for(60)
        self.assertEqual(len(self.h.starts), 2)

    def test_a_program_that_is_away_for_a_moment_costs_nobody_the_session(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.post(cookie, token)
        self.until(lambda: self.h.state == "activating", 30, "the hotspot program starts again")
        status, got = self.get(cookie)
        self.assertEqual((status, got["token"], got["apply"]["state"]), (200, token, "starting"))
        self.run_for(40)
        status, got = self.get(cookie)
        self.assertEqual((status, got["token"], got["apply"]["state"]), (200, token, "active"))


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class Same(unittest.TestCase):
    """What four programs have to agree on."""

    def read(self, name):
        with open(os.path.join(SRC, name), encoding="utf-8") as f:
            return f.read()

    def test_every_setting_of_the_links_tab_is_known_to_the_program_s_test(self):
        table = re.search(r"KEYS\[\] = \{(.*?)\n\};", self.read("tests/apply/test_apply.c"), re.S).group(1)
        there = re.findall(r'\{ "(\w+)", "(\w+)", "', table)
        here = [(kind, key[0]) for kind, keys in links.KINDS.items() for key in keys] + [("node", key[0]) for key in links.NODE if key[0] != "callsign"]
        self.assertEqual(sorted(there), sorted(here))

    def test_the_unit_starts_the_program_again_when_it_asks_for_it(self):
        head, unit = self.read("src/apply.h"), self.read("image/systemd/smartspotd.service.d/15-links.conf")
        settings = dict(x.split("=", 1) for x in unit.splitlines() if x and x[0] not in "#[")
        status = re.search(r"#define APPLY_EXIT +(\d+)", head).group(1)
        name = re.search(r'#define APPLY_ENV +"(\w+)"', head).group(1)
        self.assertEqual(settings, {"Environment": "%s=%s" % (name, apply.MARK), "RestartForceExitStatus": status,
                                    "SuccessExitStatus": status, "RuntimeDirectoryPreserve": "restart"})
        main = self.read("systemd/smartspotd.service")
        self.assertEqual(apply.STATUS, "/run/%s/links" % re.search(r"(?m)^RuntimeDirectory=(\w+)$", main).group(1))
        self.assertIn("\nReadWritePaths=%s\n" % os.path.dirname(apply.MARK), main)
        self.assertRegex(self.read("src/apply.c"), r'"%s/links", run_dir')
        self.assertNotIn(name, main, "the unit as it comes with the source is as it was")

    def test_the_words_for_what_is_going_on(self):
        busy = re.search(r"\nconst char \*engine_busy\(.*?\n\}", self.read("src/engine.c"), re.S).group(0)
        program = self.read("src/apply.c")
        there = re.findall(r'return +"([a-z]+)"', busy)
        self.assertGreater(len(there), 5)
        self.assertEqual(sorted(set(there)), sorted(apply.BUSY))
        said = set(re.findall(r'say\(a, "\w+", +(?:busy \? busy : )?"([a-z]+)"\)', program))
        self.assertLessEqual(said, set(apply.WHY), "a word of the program that the setup service does not know")
        self.assertLessEqual({"settling", "still", "config", "other"}, said)

    def test_the_page_has_a_text_for_everything_it_can_be_told(self):
        js = self.read("web/app.js")
        table = re.search(r"\nconst LINKS_APPLY = \{(.*?)\n\};", js, re.S).group(1)
        for state in apply.STATES:
            self.assertRegex(table, r"(?m)^  %s: " % state, "no text for " + state)
        why = re.search(r"\nconst LINKS_BUSY = \{(.*?)\n\};", js, re.S).group(1)
        # "tuning" is #09#: somebody talks, and the input level is set by that. No tone goes out; it has one name on the page
        self.assertIn("tune_input: 'Auto-tune input level'", js)
        self.assertIn("auto-tune of the input level", re.search(r"\n  tuning: '(.*?)',\n", why).group(1))
        for word in apply.BUSY + ("busy", "settling", "still"):
            self.assertRegex(why, r"(?m)\b%s: '" % word, "no text for " + word)


if __name__ == "__main__":
    unittest.main(verbosity=2)
