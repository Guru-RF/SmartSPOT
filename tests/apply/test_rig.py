#!/usr/bin/python3 -I
"""A change of the links that is saved on the dashboard, and the hotspot that is running.

In real time, with the real programs under real systemd (unit.py): saved over HTTP by
somebody who is signed in, seen from the far side by a reflector on the loopback.
"""
import array
import glob
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unit                                                            # noqa: E402
from reflector import REQUEST_QSY, Reflector                           # noqa: E402
from unit import CONF, configure, keyed, now_ms, pid, sh, show, wait   # noqa: E402

HOTSPOT = unit.HOTSPOT
B = {"reflector__username": "Q0BBB", "reflector__auth_key": "rig-key-b"}
C = {"reflector__username": "Q0CCC", "reflector__auth_key": "rig-key-c"}
D = {"reflector__username": "Q0DDD", "reflector__auth_key": "rig-key-d"}
DROPINS = "/etc/systemd/system/" + HOTSPOT + ".d"


def setUpModule():
    unit.need()
    unit.install()
    configure()
    Rig.reflector = Reflector(5300, unit.KEYS)
    Rig.house = unit.House()
    unit.start(Rig.house)


class Rig(unittest.TestCase):
    house = reflector = None

    def setUp(self):
        """Each test starts with the hotspot running on CONFIG, connected, and silent."""
        unit.squelch(False)
        sh("systemctl", "stop", HOTSPOT, "smartspot-setup.service")
        configure()
        unit.forget()
        sh("systemctl", "start", "smartspot-setup.service")
        sh("systemctl", "reset-failed", HOTSPOT, check=False)
        t = now_ms()
        sh("systemctl", "start", HOTSPOT)
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0AAA"], 30), "the hotspot did not connect:\n" + unit.journal()[-3000:])
        self.page = wait(self.signed_in, 60, 0.5)
        self.assertTrue(self.page, "nobody can sign in")
        self.silent(since=t)
        self.logins = len(self.reflector.logins)
        self.pid = pid()
        self.t0 = now_ms()

    def signed_in(self, where=unit.Page):
        try:
            return where(self.house).sign_in()
        except (OSError, AttributeError, AssertionError):
            return None

    def silent(self, since, seconds=4, limit=60):
        """Until the transmitter was keyed (since then) and has been off for some time: the hotspot has said what it had to."""
        def quiet():
            b = [(t, w) for t, w in unit.board() if w.startswith("ptt")]
            return keyed(since) and b[-1][1] == "ptt 0" and now_ms() - b[-1][0] > seconds * 1000
        self.assertTrue(wait(quiet, limit), "the transmitter was not keyed, or stays on")

    def new_logins(self):
        return self.reflector.calls()[self.logins:]

    def starts(self):
        """When the hotspot program started since the test began."""
        return [t for t, what in unit.board(self.t0) if what.startswith("start ")]

    def saved(self, sets):
        """Save that; the word of it."""
        status, ans = self.page.save(**sets)
        self.assertEqual((status, ans.get("ok"), ans.get("saved")), (200, True, len(sets)), ans)
        return ans["apply"]["id"]

    def becomes(self, want, seconds, word=None):
        """Until the page is told (state, why); what it was told on the way there, about that save and no other."""
        seen, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            a = self.page.links()["apply"]
            if word is not None:
                self.assertEqual(a["id"], word)
            at = (a["state"], a["why"])
            if not seen or seen[-1] != at:
                seen.append(at)
            if at == want:
                return seen
            time.sleep(0.2)
        raise AssertionError("not %s within %d s: %s\n%s" % (want, seconds, seen, unit.journal()[-2500:]))

    def drop_in(self, name, text):
        unit.put(DROPINS + "/" + name, text)
        self.addCleanup(sh, "systemctl", "daemon-reload")
        self.addCleanup(os.remove, DROPINS + "/" + name)
        sh("systemctl", "daemon-reload")

    def strike(self, word, after=0.3):
        """From now on the hotspot program dies a moment after every start with that word in its configuration."""
        over = threading.Event()

        def run():
            seen = pid()
            while not over.wait(0.05):
                p = pid()
                if p and p != seen:
                    seen = p
                    if word in unit.get(CONF):
                        over.wait(after)
                        os.kill(p, signal.SIGKILL)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(over.set)


class Once(Rig):
    """What was really saved is applied, and once; anything else is not."""

    def test_a_saved_login_is_the_one_the_reflector_sees(self):
        status, ans = self.page.save(**B)
        self.assertEqual((status, ans["ok"], ans["saved"]), (200, True, 2), ans)
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0BBB"], 75),
                        "saved, and 75 s later the reflector still sees %s (process %s, then %s)" % (self.reflector.who(), self.pid, pid()))
        time.sleep(15)
        self.assertEqual(self.new_logins(), ["Q0BBB"], "not exactly one new sign-in")
        self.assertEqual(show("ActiveState", "NRestarts"), ["active", "1"])
        self.assertNotEqual(pid(), self.pid)
        self.assertEqual(keyed(self.t0), [], "the transmitter was keyed for it")

    def test_the_page_is_told_how_far_it_is_about_this_very_save(self):
        word = self.saved(B)
        seen = self.becomes(("active", ""), 60, word)       # ("still" is not seen: nobody has talked for longer than that)
        self.assertEqual([x for x in seen if x != ("waiting", "still")], [("waiting", "settling"), ("starting", ""), ("active", "")])
        self.assertEqual(unit.get(unit.MARK), word + "\n")
        self.assertIn("\nactive=%s\n" % word, unit.get(unit.STATUS))
        self.assertEqual(self.reflector.who(), ["Q0BBB"])
        self.assertTrue(wait(lambda: not os.path.exists(unit.KEPT), 10), "the configuration from before is still kept")

    def test_what_is_no_saved_change_applies_nothing(self):
        page, guest, want = self.page, unit.Page(self.house), {"sets": [{"section": "reflector", "key": "username", "value": "Q0BBB"}]}
        page.links()
        self.assertEqual(guest.http("GET", "/dashboard/links")[0], 401)
        self.assertEqual(guest.post("set", want, token="x" * 32)[0], 403, "nobody signed in")
        self.assertEqual(page.post("set", want, token="x" * 32)[0], 403, "the token of another page")
        self.assertEqual(page.save(reflector__username="Q0AAA", reflector__auth_key="rig-key-a")[1]["saved"], 0, "as it is")
        self.assertEqual(page.aliases("reflector", (91, "Ninety One"))[0], 400, "the aliases of the links are retired")
        self.assertEqual(page.save(reflector__username="Q0BBB", reflector__port="0")[0], 400, "not right in all of it")
        os.mkdir(CONF + ".new")                             # there it would be written first
        try:
            status, ans = page.save(**B)
            self.assertEqual((status, ans["ok"]), (400, False), "a write that fails")
        finally:
            os.rmdir(CONF + ".new")
        self.assertIsNone(page.at())
        configure(unit.CONFIG.replace("Q0AAA", "Q0BBB"))    # somebody edits the file
        time.sleep(45)
        self.assertEqual((pid(), show("NRestarts"), self.new_logins()), (self.pid, "0", []))
        self.assertFalse(os.path.exists(unit.MARK))

    def test_saves_that_follow_each_other_are_one_start_with_the_last(self):
        words = []
        for sets in (B, C, D):
            words.append(self.saved(sets))
            time.sleep(2)
        self.assertEqual(len(set(words)), 3)
        self.becomes(("active", ""), 90, words[-1])
        self.assertEqual((self.new_logins(), len(self.starts()), show("NRestarts")), (["Q0DDD"], 1, "1"))

    def test_the_setup_service_starts_again_in_the_middle(self):
        unit.squelch(True)
        word = self.saved(B)
        self.becomes(("waiting", "receiving"), 15, word)
        sh("systemctl", "restart", "smartspot-setup.service")
        self.page = wait(self.signed_in, 60, 0.5)
        self.assertTrue(self.page, "nobody can sign in")
        self.assertEqual(self.page.links()["apply"], {"id": word, "state": "waiting", "why": "receiving"})
        unit.squelch(False)
        self.becomes(("active", ""), 90, word)
        self.assertEqual((self.new_logins(), len(self.starts())), (["Q0BBB"], 1))


class Radio(Rig):
    """What the Radio tab does to the same program, the same file and the same transmitter."""
    CH = {"rx": "433.5000", "tx": "433.5000", "wide": True, "tone": "88.5"}

    def again(self, text, chip="ti"):
        """The hotspot started by hand with another configuration and sound chip, silent again, its page open."""
        unit.put(unit.BOARD + "/codec", chip, 0o666)
        configure(text)
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        time.sleep(1)
        self.assertTrue(wait(lambda: self.page.radio()["quiet"], 20))
        self.pid, self.t0, self.logins = pid(), now_ms(), len(self.reflector.logins)

    def groups(self, since=None):
        return [w[21:] for _, w in unit.board(self.t0 if since is None else since) if w.startswith("sa818 AT+DMOSETGROUP")]

    def levels(self, since=None):
        return [w[6:] for _, w in unit.board(self.t0 if since is None else since) if w.startswith("level ")]

    def test_a_start_bypasses_the_filters_of_the_module_while_a_tone_of_the_program_is_in_use(self):
        """What the module is told with SETFILTER as the program starts: 1,1,1 while software CTCSS is in use, whatever the file has
        for the filters and the emphasis; without a tone, or with the tones in the module, the three of the file. They stay in it."""
        for own, tones, want in (((0, 0, 0), "tone.88.5 = svxlink 91\n", "1,1,1"),
                                 ((0, 1, 0), "", "0,1,0"),
                                 ((1, 0, 0), "software = off\ntone.88.5 = svxlink 91\n", "1,0,0")):
            with self.subTest(own=own, tones=tones):
                text = unit.CONFIG.replace("volume        = 4\n", "volume        = 4\nfilter_emphasis = %d\nfilter_highpass = %d\nfilter_lowpass = %d\n" % own)
                text = text.replace("announce_mode = cw\n", "announce_mode = cw\nemphasis_domain = chip\n") + "\n[ctcss]\n" + tones
                self.assertEqual((text.count("filter_"), text.count("emphasis_domain")), (3, 1))
                t = now_ms()
                self.again(text)
                self.assertEqual([w.split("SETFILTER")[1][1:] for _, w in unit.board(t) if "SETFILTER" in w], [want])
                log = unit.journal()
                log = log[log.rindex("sa818: filters "):].splitlines()[0]
                self.assertEqual(log, "sa818: filters emphasis=%s highpass=%s lowpass=%s" % tuple("off" if f == "1" else "on" for f in want.split(",")))
                self.assertEqual(unit.get(CONF), text, "a start writes nothing")

    def test_the_links_still_come_into_use_by_themselves_after_the_radio_was_set(self):
        self.again(unit.CONFIG)
        self.assertEqual(self.page.radio()["audio"]["codec"], "tlv320aic3204")
        self.assertEqual(self.page.set_radio("channel", self.CH)[1]["read_back"], True)
        self.assertTrue(self.page.set_radio("level", {"which": "output", "value": 9})[1]["ok"])
        self.assertTrue(self.page.set_radio("level", {"which": "input", "value": 40})[1]["ok"])
        self.assertEqual(self.levels(), ["LO Driver Gain Volume 9", "PGA Level Volume 40"])
        time.sleep(8)
        self.assertEqual((pid(), self.page.at()), (self.pid, None), "setting the radio is no save of the links")
        text = unit.get(CONF)
        word, t = self.saved(B), now_ms()
        self.becomes(("active", ""), 90, word)
        self.assertEqual((self.new_logins(), len(self.starts()), keyed(self.t0)), (["Q0BBB"], 1, []))
        self.assertEqual(self.groups(t), ["1,433.5000,433.5000,0008,5,0000"], "the start has the channel that was set")
        self.assertEqual(sorted(self.levels(t)), ["LO Driver Gain Volume 9", "PCM Playback Volume 125", "PGA Level Volume 40"])
        self.assertEqual(unit.get(CONF), text.replace("Q0AAA ", "Q0BBB ").replace("rig-key-a", "rig-key-b"))

    def test_the_radio_is_set_while_a_save_waits(self):
        self.again(unit.CONFIG)
        unit.squelch(True)
        word = self.saved(B)
        self.becomes(("waiting", "receiving"), 15, word)
        status, ans = self.page.set_radio("channel", self.CH)
        self.assertEqual((status, ans["ok"], ans.get("read_back")), (200, True, True),
                         "also while somebody is received (by design): that over ends there for the links")
        self.assertEqual(self.groups()[-1], "1,433.5000,433.5000,0008,5,0000")
        self.assertFalse(self.page.radio()["quiet"])
        time.sleep(15)
        self.becomes(("waiting", "receiving"), 5, word)     # the save goes on waiting: the squelch is still open
        unit.squelch(False)
        t = now_ms()
        self.assertTrue(wait(lambda: self.page.radio()["quiet"], 10))
        self.becomes(("waiting", "quiet"), 5, word)
        self.becomes(("active", ""), 90, word)
        self.assertGreater(self.starts()[0] - t, 30000, "half a minute after the over that went on, which counts as one")
        self.assertEqual((self.new_logins(), len(self.starts()), self.groups()[-1], keyed(self.t0)),
                         (["Q0BBB"], 1, "1,433.5000,433.5000,0008,5,0000", []))

    def test_a_save_that_is_taken_back_leaves_the_radio_as_it_was_set(self):
        self.again(unit.CONFIG)
        self.strike("Q0BBB")
        word = self.saved(B)
        self.assertTrue(self.page.set_radio("channel", self.CH)[1]["ok"])
        self.becomes(("restored", "up"), 150, word)
        self.assertEqual(self.reflector.who(), ["Q0AAA"])
        self.assertEqual(self.groups()[-1], "1,433.5000,433.5000,0008,5,0000")
        self.assertIn("freq_rx       = 433.5000", unit.get(CONF))
        self.assertNotIn("Q0BBB", unit.get(CONF))
        self.assertEqual(keyed(self.t0), [])

    def test_the_output_test_and_a_save_that_waits(self):
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = on\n"))
        word = self.saved(B)
        t = now_ms()
        self.assertEqual(self.page.set_radio("test-start", {"mode": "one"})[1]["ok"], False, "somebody has to say that the transmitter may be keyed")
        self.assertEqual(keyed(t), [])
        status, ans = self.page.set_radio("test-start", {"ready": True, "mode": "one"})
        self.assertEqual((status, ans["ok"]), (200, True), ans)
        num = ans["id"]
        for _ in range(70):                                 # for longer than a save waits for silence
            self.page.set_radio("test-keep", {"id": num})
            time.sleep(0.5)
            if _ >= 12:                                     # (the program has seen the save by now)
                self.assertEqual(self.page.at()[0], "waiting")
        self.assertEqual((pid(), [w for _, w in unit.board(t) if w.startswith("ptt")]), (self.pid, ["ptt 1"]))
        self.page.set_radio("test-stop", {})
        time.sleep(1)
        ptt = [(x, w) for x, w in unit.board(t) if w.startswith("ptt")]
        self.assertEqual([w for _, w in ptt], ["ptt 1", "ptt 0"])
        self.assertEqual(self.reflector.who(), ["Q0AAA"])
        self.becomes(("active", ""), 90, word)
        self.assertGreater(self.starts()[0] - ptt[1][0], 28000)
        self.assertEqual((len(self.starts()), len(keyed(t))), (1, 1), "the start keys nothing, also where the test is allowed")

    def test_the_output_test_ends_when_the_page_is_gone_and_when_the_program_is_stopped(self):
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = on\n"))
        t = now_ms()
        self.assertTrue(self.page.set_radio("test-start", {"ready": True, "mode": "two"})[1]["ok"])
        self.assertTrue(wait(lambda: [w for _, w in unit.board(t) if w.startswith("ptt")] == ["ptt 1", "ptt 0"], 4), unit.board(t))
        a, b = [x for x, w in unit.board(t) if w.startswith("ptt")]
        self.assertLess(b - a, 2700)
        time.sleep(4)
        t = now_ms()
        self.assertTrue(self.page.set_radio("test-start", {"ready": True, "mode": "one"})[1]["ok"])
        asked = now_ms()
        sh("systemctl", "stop", HOTSPOT)
        self.off_after(t, asked, 300)

    def off_after(self, t, asked, ms):
        """The transmitter that was keyed since t went off within ms of that moment, and stayed off."""
        ptt = [(x, w) for x, w in unit.board(t) if w.startswith("ptt")]
        self.assertEqual([w for _, w in ptt][:2], ["ptt 1", "ptt 0"], ptt)
        self.assertNotIn("ptt 1", [w for _, w in ptt][1:])
        self.assertLess(ptt[1][0] - asked, ms, ptt)

    def test_the_transmitter_goes_off_when_the_program_ends_in_the_middle_of_an_over(self):
        for how, ms in (("stop", 300), ("kill", 8000)):     # killed, it cannot: the start that systemd makes then does it
            with self.subTest(how):
                self.again(unit.CONFIG)
                t = now_ms()
                talk = threading.Thread(target=self.reflector.talk, args=(91, 6))
                talk.start()
                self.assertTrue(wait(lambda: keyed(t), 5))
                time.sleep(1)
                asked = now_ms()
                if how == "stop":
                    sh("systemctl", "stop", HOTSPOT)
                else:
                    os.kill(pid(), signal.SIGKILL)
                    self.assertTrue(wait(lambda: self.starts(), 10))
                    time.sleep(1)
                talk.join()
                ptt = [(x, w) for x, w in unit.board(t) if w.startswith("ptt")]
                self.assertEqual([w for _, w in ptt][:2], ["ptt 1", "ptt 0"], ptt)
                self.assertLess(ptt[1][0] - asked, ms, ptt)
                print("      transmitter off %d ms after %s" % (ptt[1][0] - asked, how), flush=True)

    # ---- the calibration of the input gain

    def voice(self, db=-15):
        """From now on it is speech that comes in when somebody transmits, this much softer than the recording."""
        with wave.open(unit.SRC + "/tests/radio/speech/cmu_us_clb_arctic_a0003.wav", "rb") as f:
            self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (16000, 1, 2))
            pcm = array.array("h", f.readframes(f.getnframes()))
        with open(unit.BOARD + "/voice", "wb") as f:
            f.write(array.array("h", (max(-32768, min(32767, int(x * 10 ** (db / 20)))) for x in pcm)).tobytes())
        self.addCleanup(lambda: os.path.exists(unit.BOARD + "/voice") and os.remove(unit.BOARD + "/voice"))

    def went(self, was, to, chip="PGA Level Volume", top=80):
        """What the input gain was set to on the way: the highest, less and less, what it was, and what came of it."""
        said = self.levels()
        self.assertTrue(all(x.startswith(chip + " ") for x in said), said)
        steps = [int(x.rsplit(" ", 1)[1]) for x in said]
        end = [was] + ([to] if to is not None else [])
        self.assertEqual((steps[0], steps[-len(end):]), (top, end), said)
        down = steps[:-len(end)]
        self.assertEqual(down, sorted(set(down), reverse=True), said)

    def calibrated(self, seconds=45, at=None, told=None):
        """Started, spoken for as long as it takes; what the page is told at the end, and how long it measured."""
        status, ans = self.page.set_radio("cal-start", {})
        self.assertEqual((status, ans["ok"], ans["phase"]), (200, True, "wait"), ans)
        num, begun = ans["id"], None
        unit.squelch(True)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            status, ans = self.page.set_radio("cal-keep", {"id": num})
            if not ans["ok"] or ans["phase"] == "over":
                return ans, time.monotonic() - (begun or time.monotonic())
            if ans["phase"] == "measure" and begun is None:
                begun = time.monotonic()
                if at:
                    at()
            if told is not None:                            # what the Links tab is told meanwhile
                told.append(self.page.at())
            time.sleep(0.4)
        raise AssertionError("it does not end: %s" % ans)

    def test_a_calibration_and_a_save_that_waits(self):
        self.again(unit.CONFIG)
        self.voice()
        text, seen = unit.get(CONF), {}

        def meanwhile():
            seen["word"] = self.saved(B)
            for op, data in (("channel", self.CH), ("level", {"which": "input", "value": 40}), ("test-start", {"ready": True, "mode": "one"}), ("cal-start", {})):
                status, ans = self.page.set_radio(op, data)
                self.assertEqual((status, ans["ok"]), (400, False), op)
        told = []
        ans, took = self.calibrated(at=meanwhile, told=told)
        self.assertEqual((ans["ok"], ans["why"], ans["changed"], ans["from"]), (True, "", True, 33), ans)
        self.assertTrue(18.5 < took < 26, took)
        self.assertEqual(told[-1], ("waiting", "receiving"), told)
        self.assertTrue(50 <= ans["to"] <= 60, ans)
        self.went(33, ans["to"])
        unit.squelch(False)
        over = now_ms()
        self.assertEqual((pid(), self.reflector.who(), keyed(self.t0)), (self.pid, ["Q0AAA"], []))
        self.becomes(("active", ""), 90, seen["word"])
        self.assertGreater(self.starts()[0] - over, 28000, "the save waits for half a minute of quiet after it")
        self.assertIn("PGA Level Volume %d" % ans["to"], self.levels(self.starts()[0]), "the next start has the gain that was measured")
        self.assertEqual((len(self.starts()), self.new_logins(), keyed(self.t0)), (1, ["Q0BBB"], []))
        want = text.replace("Q0AAA ", "Q0BBB ").replace("rig-key-a", "rig-key-b").replace("announce_mode = cw\n", "announce_mode = cw\nti_input = %d\n" % ans["to"])
        self.assertEqual(sorted(unit.get(CONF).split("\n")), sorted(want.split("\n")))

    def test_the_wm_codec_and_once_more(self):
        self.again(unit.CONFIG, "wm")
        self.voice()
        ans, _ = self.calibrated()
        unit.squelch(False)
        self.assertEqual((ans["ok"], ans["why"], ans["changed"], ans["unit"]), (True, "", True, "percent"), ans)
        self.assertIn("capture_pct = %d" % ans["to"], unit.get(CONF))
        kept, raw = unit.get(CONF), 63 * ans["to"] // 100
        self.went(12, raw, "Capture Volume", 59)
        self.assertTrue(wait(lambda: self.page.radio()["quiet"], 20))
        again, _ = self.calibrated()
        unit.squelch(False)
        self.assertEqual((again["why"], again["changed"], again["to"]), ("", False, ans["to"]), again)
        self.assertEqual(unit.get(CONF), kept)
        self.assertEqual((self.levels()[-1], keyed(self.t0), pid()), ("Capture Volume %d" % raw, [], self.pid))

    def test_a_calibration_that_is_not_finished_leaves_nothing(self):
        self.again(unit.CONFIG)
        self.voice()
        text, heard = unit.get(CONF), self.reflector.heard
        for how in ("cancel", "gone", "signed out", "stopped"):
            with self.subTest(how):
                self.assertTrue(wait(lambda: self.page.radio()["quiet"], 20))
                num = self.page.set_radio("cal-start", {})[1]["id"]
                unit.squelch(True)
                time.sleep(4)
                self.assertEqual(self.page.set_radio("cal-keep", {"id": num})[1]["phase"], "measure")
                got = self.page.radio()
                self.assertEqual((got["cal"], got["cal_stuck"], got["audio"]["input"]["value"]), (True, False, 33))
                self.assertNotEqual(self.levels()[-1], "PGA Level Volume 33")
                if how == "cancel":
                    self.assertTrue(self.page.set_radio("cal-stop", {"id": num})[1]["ok"])
                elif how == "gone":
                    time.sleep(7.5)
                elif how == "signed out":
                    self.page.http("POST", "/logout", {"token": self.page.token})
                    self.page = self.signed_in()
                else:
                    sh("systemctl", "stop", HOTSPOT)
                    unit.squelch(False)
                    break
                self.assertFalse(self.page.radio()["cal"])
                self.assertEqual(self.page.set_radio("cal-keep", {"id": num})[1].get("changed"), None)
                unit.squelch(False)
                time.sleep(1)
                self.assertEqual(self.levels()[-1], "PGA Level Volume 33", how)
        self.assertEqual((unit.get(CONF), self.levels()[-1], keyed(self.t0)), (text, "PGA Level Volume 33", []))
        self.assertFalse(os.path.exists(self.NOTE))
        self.assertEqual(self.reflector.heard, heard, "nothing of it went out")

    NOTE = "/var/lib/smartspotd/cal_input"

    def gain(self):
        return int(unit.get(unit.BOARD + "/gain"))

    def test_a_soft_voice_is_heard_at_the_highest_gain(self):
        self.again(unit.CONFIG)
        self.assertTrue(self.page.set_radio("level", {"which": "input", "value": 0})[1]["ok"])
        time.sleep(0.1)
        self.t0 = now_ms()
        self.voice(-30)
        ans, _ = self.calibrated()
        unit.squelch(False)
        self.assertEqual((ans["ok"], ans["why"], ans["changed"], ans["from"]), (True, "", True, 0), ans)
        self.assertTrue(76 <= ans["to"] <= 80, ans)
        self.assertIn("ti_input = %d\n" % ans["to"], unit.get(CONF))
        self.assertEqual((self.levels()[0], self.levels()[-2:]), ("PGA Level Volume 80", ["PGA Level Volume 0", "PGA Level Volume %d" % ans["to"]]))

    def test_killed_in_a_calibration(self):
        unit.put(unit.BOARD + "/gain", "33\n", 0o666)
        self.again(unit.CONFIG)
        self.voice()
        text = unit.get(CONF)
        self.assertNotIn("ti_input", text)
        for jam in (False, True):
            with self.subTest(jam):
                self.assertTrue(wait(lambda: self.page.radio()["quiet"], 90))
                self.assertTrue(self.page.set_radio("cal-start", {})[1]["ok"])
                self.assertEqual((self.gain(), unit.get(self.NOTE)), (80, "tlv320aic3204 33\n"))
                t = now_ms()
                self.assertEqual(keyed(self.t0 if not jam else t), [])
                if jam:
                    unit.put(unit.BOARD + "/jam", "", 0o666)
                sh("systemctl", "kill", "-s", "KILL", HOTSPOT)
                self.assertTrue(wait(lambda: self.starts() and self.starts()[-1] > t, 40), "systemd starts it again")
                self.assertTrue(wait(lambda: os.path.exists("/run/smartspotd/radio.sock") and self.page.http("GET", "/dashboard/radio")[0] == 200, 20))
                if jam:                             # the codec does not take it: nothing goes through
                    heard = self.reflector.heard
                    got = self.page.radio()
                    self.assertEqual((got["cal"], got["cal_stuck"], got["quiet"], self.gain()), (True, True, False, 80), got)
                    unit.squelch(True)
                    time.sleep(3)
                    unit.squelch(False)
                    self.assertIn("did not take back", self.page.set_radio("cal-start", {})[1]["error"])
                    self.assertEqual((os.path.exists(self.NOTE), self.reflector.heard), (True, heard), "nothing of it went out")
                    self.assertEqual(keyed(t), [], "nor is it announced that it is there")
                    os.remove(unit.BOARD + "/jam")
                self.assertTrue(wait(lambda: self.gain() == 33, 5))
                self.assertTrue(wait(lambda: self.page.radio()["quiet"], 90))       # it says who it is, as after any start
                got = self.page.radio()
                self.assertEqual((got["cal"], got["cal_stuck"], got["audio"]["input"]["value"], os.path.exists(self.NOTE)), (False, False, 33, False))
        self.assertEqual(unit.get(CONF), text)
        heard = self.reflector.heard
        unit.squelch(True)
        time.sleep(4)
        unit.squelch(False)
        self.assertTrue(wait(lambda: self.reflector.heard > heard + 50, 5), "and then it is a hotspot again")

    def test_a_result_that_the_card_does_not_take(self):
        self.again(unit.CONFIG)
        self.voice()
        text, where = unit.get(CONF), os.path.dirname(CONF)
        sh("systemctl", "stop", "smartspot-setup.service")
        sh("cp", "-a", where, "/tmp/kept-config")
        sh("mount", "-t", "tmpfs", "-o", "mode=755", "card", where)     # a card of its own, that can fail
        self.addCleanup(sh, "systemctl", "start", "smartspot-setup.service")
        self.addCleanup(sh, "umount", "-l", where)
        self.addCleanup(sh, "systemctl", "stop", "smartspot-setup.service")
        sh("cp", "-a", "/tmp/kept-config/.", where)
        sh("systemctl", "start", "smartspot-setup.service")
        self.page = wait(self.signed_in, 60, 0.5)
        ans, _ = self.calibrated(at=lambda: sh("mount", "-o", "remount,ro", where))
        unit.squelch(False)
        self.assertFalse(ans["ok"], ans)
        self.assertIn("again the input gain it had", ans["error"])
        said = self.levels()
        self.assertTrue(len(said) > 4 and said[-1] == said[-3] == "PGA Level Volume 33" != said[-2], "set, and taken back: %s" % said)
        self.assertEqual((unit.get(CONF), self.page.radio()["audio"]["input"]["value"], self.page.radio()["cal"], keyed(self.t0)), (text, 33, False, []))

    # ---- one level for the links

    def test_a_weak_and_a_strong_station_are_brought_to_one_level_unless_the_configuration_says_no(self):
        """The journal has, after each over a link got, how loud it came in and what was done to it. Both are averages, and what is brought
        to the level is the loud parts of the speech: the two together are some 4 dB below it. They are 6 or 7 below while the hotspot listens
        for a station's own data frame, as it does unless the configuration says no: that takes the low end off, and this voice has a lot of it."""
        def told():
            return [(int(a), int(b)) for a, b in re.findall(r"rx: speech at (-\d+) dBFS, normalised by ([+-]\d+) dB", unit.journal())]

        def listens():
            return unit.journal().count("listening for a station's own data frame")

        def over(db):
            self.voice(db)
            time.sleep(0.5)                         # what the sound card heard until now is louder than the weak one: not a piece of it in the over
            before, heard = len(told()), self.reflector.heard
            unit.squelch(True)
            time.sleep(6)
            unit.squelch(False)
            time.sleep(2)
            os.remove(unit.BOARD + "/voice")        # the board looks for another one when this one is gone
            time.sleep(0.5)
            self.assertGreater(self.reflector.heard - heard, 200, "the link got next to nothing")
            return told()[before:]

        softer = unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\nnormalize_target_db = -30\n")
        for text, aim, listening in ((unit.CONFIG, -20, 1), (softer + "\n[subaudio]\ninput = false\n", -30, 0)):
            starts = listens()
            self.again(text)
            self.assertEqual(listens() - starts, listening)
            weak, strong = over(-22), over(5)
            self.assertEqual((len(weak), len(strong)), (1, 1), (weak, strong))
            self.assertTrue(20 <= strong[0][0] - weak[0][0] <= 30, (weak, strong))
            self.assertLessEqual(abs(sum(weak[0]) - sum(strong[0])), 3, (weak, strong))
            for came_in, gain in weak + strong:
                self.assertTrue(-9 <= came_in + gain - aim <= 0, (weak, strong))
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\nnormalize = off\n"))
        self.assertEqual((over(-22), over(5)), ([], []))

    def test_who_may_not_changes_nothing(self):
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = on\n"))
        text, guest, page, t = unit.get(CONF), unit.Page(self.house), self.page, now_ms()
        self.assertEqual(guest.http("GET", "/dashboard/radio")[0], 401)
        for op, data in (("channel", self.CH), ("level", {"which": "output", "value": 9}), ("test-start", {"ready": True, "mode": "two"}), ("cal-start", {}), ("cal-stop", {"id": "0" * 32})):
            self.assertEqual(guest.set_radio(op, data, token="x" * 32)[0], 403, op)
            self.assertEqual(page.set_radio(op, data, token="x" * 32)[0], 403, op)
        self.assertEqual(sh("stat", "-c", "%a %U", "/run/smartspotd/radio.sock").strip(), "600 smartspot")
        self.assertNotEqual(subprocess.run(["setpriv", "--reuid", "smartspot-setup", "--regid", "smartspot-setup", "--clear-groups", "--", "python3", "-I", "-c",
                                            "import socket; socket.socket(socket.AF_UNIX).connect('/run/smartspotd/radio.sock')"],
                                           stderr=subprocess.DEVNULL, check=False).returncode, 0, "the pages' own user is not to reach it")
        self.assertEqual((unit.get(CONF), self.groups(), self.levels(), keyed(t)), (text, [], [], []))

    def test_a_start_sets_no_level_that_nobody_saved(self):
        """But for the digital volume of the TI codec's converter, which is nobody's to save: at -1.0 dB after every start. The input gain
        is the set-up's, and the line-out driver is at the 0 dB that no line means already."""
        t = now_ms()
        self.again(unit.CONFIG, "wm")
        self.assertEqual([x for x in self.levels(t) if "PCM" in x or "LO Driver" in x], [], "a WM8960 has neither")
        t = now_ms()
        self.again(unit.CONFIG)
        self.assertEqual(self.levels(t), ["PCM Playback Volume 125"])
        self.assertEqual(self.groups(t), ["0,434.9250,434.9250,0000,5,0000"])
        self.assertEqual((self.page.radio()["test"]["allowed"], self.page.radio()["test"]["policy"]), (True, "default"),
                         "left out, the output test is there on the unit's own network; a start keys nothing by itself")
        self.assertEqual(keyed(self.t0), [])
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = off\n"))
        self.assertEqual((self.page.radio()["test"]["allowed"], self.page.radio()["test"]["policy"]), (False, "off"))
        for mode in ("one", "two"):
            self.assertEqual(self.page.set_radio("test-start", {"ready": True, "mode": mode})[1]["ok"], False, "the owner switched it off")
        self.assertEqual(keyed(self.t0), [])


class Tones(Rig):
    """The output test of the Radio tab, one tone and two at once, with the real programs and in real time; and how far the output
    level goes. What is heard is what the daemon wrote for its transmitter (fakehw.c: ear)."""
    again, levels, off_after = Radio.again, Radio.levels, Radio.off_after
    ONE, TWO = {"ready": True, "mode": "one"}, {"ready": True, "mode": "two"}

    def allowed(self, more=""):
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\noutput_test   = on\n" + more))
        unit.put(unit.BOARD + "/ear", "", 0o666)
        self.addCleanup(lambda: os.path.exists(unit.BOARD + "/ear") and os.remove(unit.BOARD + "/ear"))

    def begin(self, page, what):
        status, ans = page.set_radio("test-start", what)
        self.assertEqual((status, ans["ok"], ans["mode"], 299000 < ans["left_ms"] <= 300000), (200, True, what["mode"], True), ans)
        return ans["id"]

    def keep(self, page, num, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            status, ans = page.set_radio("test-keep", {"id": num})
            self.assertEqual(status, 200, ans)
            if not ans["left_ms"]:
                break
            time.sleep(0.5)
        return ans

    def ptt(self, since):
        return [(t, w) for t, w in unit.board(since) if w.startswith("ptt")]

    def gone(self, since, asked, ms):
        """The transmitter goes off within ms of that moment (its usual tail included), and stays off."""
        wait(lambda: len(self.ptt(since)) > 1, 10, 0.05)
        self.off_after(since, asked, ms)

    def heard(self, since):
        """[(ms, samples, peak, 700 Hz, 1000 Hz, 1900 Hz)]"""
        return [(t, *map(int, w.split()[1:])) for t, w in unit.board(since) if w.startswith("heard")]

    def test_two_tones_for_five_minutes_and_not_a_moment_more(self):
        self.allowed()
        text, other, t = unit.get(CONF), self.signed_in(), now_ms()
        self.assertEqual(self.page.radio()["test"], {"allowed": True, "policy": "on", "max_ms": 300000, "mode": "", "left_ms": 0, "ended": ""})
        coded = self.reflector.heard
        num, begun, looked = self.begin(self.page, self.TWO), time.monotonic(), 0
        while True:
            ans = self.keep(self.page, num, 10)
            on = time.monotonic() - begun
            if not ans["left_ms"]:
                break
            self.assertLess(on, 302, "it goes on")
            self.assertTrue(abs(300 - on - ans["left_ms"] / 1000) < 1.5, (on, ans))
            there = other.radio()["test"]                   # another page: the same, and it keeps nothing on
            self.assertTrue(there["mode"] == "two" and abs(there["left_ms"] - ans["left_ms"]) < 1500, (there, ans))
            looked += 1
        self.assertTrue(looked >= 28 and ans["mode"] == "" and ans["ended"] == "time is up", (looked, ans))
        self.assertTrue(wait(lambda: len(self.ptt(t)) == 2 and self.heard(t), 5), unit.board(t)[-5:])
        (on, a), (off, b) = self.ptt(t)
        (_, n, peak, low, mid, high), = self.heard(t)
        print("      keyed for %d ms; %d samples, %.3f s, peak %d, 700 Hz %d, 1000 Hz %d, 1900 Hz %d" % (off - on, n, n / 16000, peak, low, mid, high), flush=True)
        self.assertTrue((a, b) == ("ptt 1", "ptt 0") and 299500 < off - on <= 300000, (on, off))
        self.assertTrue(298 * 16000 < n <= 300 * 16000, n)
        self.assertTrue(8100 < peak <= 8192 and abs(low - 4096) < 10 and abs(high - 4096) < 10 and mid < 10, self.heard(t))
        self.assertEqual(self.keep(self.page, num, 8)["mode"], "", "the page that did not hear of it")
        time.sleep(15)
        self.assertEqual((len(self.ptt(t)), len(self.heard(t))), (2, 1), "something is transmitted after it")
        self.assertEqual((self.reflector.heard, self.new_logins(), pid(), self.levels(), unit.get(CONF)), (coded, [], self.pid, [], text))

    def test_stop_from_either_page_and_who_may_not(self):
        self.allowed()
        other, guest, d, t = self.signed_in(), unit.Page(self.house), unit.Dash(self.page), now_ms()
        self.addCleanup(d.s.close)
        num = self.begin(self.page, self.ONE)
        self.keep(self.page, num, 1.5)
        for page, data in ((other, self.TWO), (self.page, self.TWO), (self.page, self.ONE)):
            status, ans = page.set_radio("test-start", data)
            self.assertEqual((status, ans["ok"]), (400, False), "a second one")
        for op, data in (("test-stop", {}), ("test-start", self.TWO), ("test-keep", {"id": num})):
            self.assertEqual(guest.set_radio(op, data, token="x" * 32)[0], 403, op)
        self.assertEqual(other.set_radio("test-keep", {"id": "0" * 32})[1]["mode"], "", "a number that is not its own")
        with_it = []
        for _ in range(3):
            self.page.set_radio("test-keep", {"id": num})
            with_it += [m["out"] for m in d.meter(1)[4:]]
        self.assertTrue(len(with_it) > 30 and all(o["state"] == "ok" and abs(o["peak_db"] + 12.0) < 0.2 and abs(o["rms_db"] + 15.1) < 0.2 and
                                                  max(range(64), key=o["bands"].__getitem__) in (7, 8) for o in with_it), with_it[:3])
        self.assertEqual(self.page.radio()["test"]["mode"], "one")
        asked = now_ms()
        status, ans = other.set_radio("test-stop", {})
        self.assertEqual((status, ans["ok"]), (200, True), ans)
        self.assertTrue(wait(lambda: self.heard(t), 3))
        self.gone(t, asked, 700)
        (at, n, peak, low, mid, high), = self.heard(t)
        self.assertTrue(8100 < peak <= 8192 and abs(mid - 8192) < 40 and low < 10 and high < 10, self.heard(t))
        self.assertLess(at - 100 - asked, 300, "the tone goes on after the stop")
        self.assertEqual(self.keep(self.page, num, 1), {"ok": True, "mode": "", "left_ms": 0, "ended": "stopped"})
        self.assertEqual(d.meter(1)[-1]["out"], {"state": "idle"})
        status, ans = self.page.set_radio("test-start", {"ready": True, "mode": "both"})
        self.assertEqual((status, ans["ok"]), (400, False))
        time.sleep(3)
        t = now_ms()
        num = self.begin(other, self.TWO)
        self.keep(other, num, 1.5)
        asked = now_ms()
        self.assertEqual(self.page.set_radio("test-stop", {})[0], 200)
        self.gone(t, asked, 700)
        time.sleep(3)
        t = now_ms()
        num = self.begin(self.page, self.ONE)               # and who signs out takes it along
        self.keep(self.page, num, 1.5)
        asked = now_ms()
        self.assertEqual(self.page.http("POST", "/logout", {"token": self.page.token})[0], 303)
        self.gone(t, asked, 700)
        self.assertEqual(self.page.set_radio("test-keep", {"id": num}, token=self.page.token)[0], 403)

    def test_what_is_killed_half_way_does_not_come_back(self):
        self.allowed()
        t = now_ms()
        num = self.begin(self.page, self.TWO)
        self.keep(self.page, num, 2)
        asked = now_ms()
        os.kill(pid(), signal.SIGKILL)                      # the hotspot program: it cannot let go, its next start does
        for _ in range(40):                                 # and the page goes on asking for it
            self.page.set_radio("test-keep", {"id": num})
            time.sleep(0.5)
        (_, on), (gone, off) = self.ptt(t)[:2]
        print("      transmitter off %d ms after the kill" % (gone - asked), flush=True)
        self.assertEqual((on, off), ("ptt 1", "ptt 0"))
        self.assertLess(gone - asked, 8000)
        self.assertEqual((len(self.starts()), self.page.radio()["test"]["mode"]), (1, ""))
        self.assertEqual([x for x in self.heard(gone) if x[5] > 500], [], "the two tones: what it says at every start, in Morse, has no 1900 Hz in it")
        self.assertTrue(wait(lambda: self.page.radio()["quiet"], 30))
        t = now_ms()
        self.begin(self.page, self.ONE)
        asked = now_ms()
        sh("systemctl", "kill", "-s", "KILL", "smartspot-setup.service")        # the setup service: nobody can ask for it any more
        self.assertTrue(wait(lambda: self.heard(t), 6), unit.board(t))
        self.gone(t, asked, 2700)
        self.page = wait(self.signed_in, 60, 0.5)
        self.assertTrue(self.page, "nobody can sign in")
        self.assertEqual(self.page.radio()["test"]["mode"], "")
        time.sleep(10)
        self.assertEqual(len(self.ptt(t)), 2, "it came back")

    def test_the_output_level_is_the_line_out_driver_and_the_converter_stays_where_it_is(self):
        """Whatever the file says of the converter's digital volume, a start puts it at 125 (-1.0 dB) and the line-out driver at
        what was saved, 6 (0 dB) when nothing was. The Radio tab reads and writes the driver alone, from -6 to +12 dB."""
        out = lambda: {k: self.page.radio()["audio"]["output"][k] for k in ("value", "min", "max", "db", "db_step", "key")}
        at = lambda step: {"value": step, "min": 0, "max": 18, "db": step - 6, "db_step": 1, "key": "ti_lo_gain"}
        fixed = "PCM Playback Volume 125"                   # the chip of the rig begins at 104 and 6, as after image/audio/ti-audio
        for more, step, wrote in (("", 6, [fixed]), ("ti_output_max = 139\nti_output = 125\n", 6, [fixed]), ("ti_output_max = 139\nti_output = 139\n", 6, [fixed]),
                                  ("ti_output = 104\nti_lo_gain = 3\n", 3, [fixed, "LO Driver Gain Volume 3"])):
            t = now_ms()
            self.allowed(more)
            text = unit.get(CONF)
            self.assertEqual((out(), self.levels(t)), (at(step), wrote), more)
            for value in (19, 35, 104, 125, 139):           # the last three: steps of the converter, as a page from before would send them
                status, ans = self.page.set_radio("level", {"which": "output", "value": value})
                self.assertEqual((status, ans["ok"]), (400, False), (more, value))
            self.assertEqual((self.levels(), unit.get(CONF)), ([], text), more)
        self.allowed("ti_output_max = 139\nti_output = 125\n")
        for value, db in ((7, 1.0), (0, -6.0), (18, 12.0)):
            t = now_ms()
            status, ans = self.page.set_radio("level", {"which": "output", "value": value})
            self.assertEqual((status, ans["ok"], self.levels(t), out()["value"], out()["db"]), (200, True, ["LO Driver Gain Volume %d" % value], value, db), ans)
        self.assertEqual(sorted(re.findall(r"(?m)^ti_.*$", unit.get(CONF))), ["ti_lo_gain = 18", "ti_output = 125", "ti_output_max = 139"])
        t = now_ms()
        num = self.begin(self.page, self.TWO)               # at the top, too, what is written for the codec is the same
        self.keep(self.page, num, 1.5)
        self.page.set_radio("test-stop", {})
        self.assertTrue(wait(lambda: self.heard(t), 3))
        self.assertTrue(8100 < self.heard(t)[0][2] <= 8192, self.heard(t))
        t = now_ms()                                        # the start of the next program has it from the file
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.assertEqual((self.levels(t), out()["value"]), ([fixed, "LO Driver Gain Volume 18"], 18))
        for more, why in (("ti_lo_gain = 19\n", "ti_lo_gain is 0..18"), ("ti_lo_gain = -1\n", "ti_lo_gain is 0..18"), ("ti_lo_gain = 6dB\n", "ti_lo_gain"), ("ti_output = 146\n", "ti_output")):
            unit.put("/tmp/ask.conf", unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = cw\n" + more))
            r = subprocess.run(["/usr/local/sbin/smartspotd", "-C", "-c", "/tmp/ask.conf"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20, check=False,
                               env={"LD_LIBRARY_PATH": "/opt/rig", "PATH": "/usr/bin:/bin"})
            self.assertTrue(r.returncode != 0 and why in r.stdout, (more, r))


class When(Rig):
    """Nobody is cut off, and nobody hears of it."""
    again = Radio.again

    def test_it_waits_while_the_channel_is_in_use(self):
        unit.squelch(True)
        time.sleep(1)
        word = self.saved(B)
        self.becomes(("waiting", "receiving"), 15, word)
        time.sleep(10)
        self.assertEqual((self.page.at(), pid()), (("waiting", "receiving"), self.pid))
        talk = threading.Thread(target=self.reflector.talk, args=(91, 12))
        unit.squelch(False)
        time.sleep(1)
        talk.start()
        self.becomes(("waiting", "sending"), 10, word)
        talk.join()
        ended = now_ms()
        self.becomes(("waiting", "quiet"), 10, word)
        self.assertEqual(pid(), self.pid)
        self.becomes(("active", ""), 90, word)
        starts = self.starts()
        self.assertEqual((len(starts), self.new_logins()), (1, ["Q0BBB"]), "once")
        self.assertGreater(starts[0] - ended, 30000, "half a minute of silence first")
        self.assertEqual(len(keyed(self.t0)), 1, "that over, and nothing else on the air")
        before = [(t, what) for t, what in unit.board(self.t0) if what.startswith("ptt") and t < starts[0] - 5000]
        self.assertEqual([what for _, what in before], ["ptt 1", "ptt 0"])
        self.assertLess(before[-1][0], starts[0] - 25000)

    def test_it_waits_for_somebody_who_is_on_another_talkgroup(self):
        hot = unit.Control()
        t = now_ms()
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        self.silent(since=t)
        word = self.saved(B)
        self.becomes(("waiting", "selection"), 15, word)
        self.assertEqual(hot.selected()["target"], 23)
        self.assertTrue(wait(lambda: hot.selected()["target"] == 91, 150), "it does not go back to its own talkgroup")
        self.assertEqual((pid(), self.starts()), (self.pid, []), "not before it went back to its own talkgroup by itself")
        self.becomes(("active", ""), 90, word)
        self.assertEqual((len(self.starts()), [p.tg for p in self.reflector.peers]), (1, [91]))

    def test_what_was_selected_is_selected_again_and_nothing_is_announced(self):
        hot = unit.Control()
        t = now_ms()
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        self.silent(since=t)
        t = now_ms()
        self.assertTrue(hot.ask("lock", kind="soft")["ok"])
        self.silent(since=t)
        self.assertEqual([p.tg for p in self.reflector.peers], [23])
        t = now_ms()
        self.becomes(("active", ""), 90, self.saved(B))
        self.assertEqual([(p.call, p.tg) for p in self.reflector.peers], [("Q0BBB", 23)])
        now = unit.Control().selected()
        self.assertEqual((now["target"], now["locked"]), (23, True))
        self.assertEqual(keyed(t), [], "the transmitter was keyed for it")
        t = now_ms()                                        # and a start that somebody asked for is one as always
        sh("systemctl", "restart", HOTSPOT)
        self.assertTrue(wait(lambda: keyed(t), 30), "an ordinary start says the hotspot's name")
        self.assertTrue(wait(lambda: [p.tg for p in self.reflector.peers] == [91], 10))

    def test_a_hard_lock_is_on_again_where_it_was_although_a_start_goes_to_the_default_call(self):
        configure(unit.CONFIG.replace("[node]\n", "[node]\ndefault_call  = 1 92\n"))
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=self.t0)
        hot, t = unit.Control(), now_ms()
        self.assertEqual(hot.selected()["target"], 92)
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        self.silent(since=t)
        t = now_ms()
        self.assertTrue(hot.ask("lock", kind="hard", on=True)["ok"])
        self.silent(since=t)
        t = now_ms()
        self.becomes(("active", ""), 90, self.saved(B))
        now = unit.Control().selected()
        self.assertEqual((now["target"], now["locked"], now["hard_locked"]), (23, True, True))
        self.assertEqual([(p.call, p.tg) for p in self.reflector.peers], [("Q0BBB", 23)])
        self.assertEqual(keyed(t), [], "the transmitter was keyed for it")

    def test_slots_are_taken_over_as_it_runs(self):
        hot, t = unit.Control(), now_ms()
        hot.ask("select", slot=6, target=23)
        self.silent(since=t)                                # it says that there is nothing on slot 6
        self.assertEqual(hot.selected()["target"], 91)
        self.assertEqual(self.page.aliases("reflector", (91, "Ninety One"), (23, "Twenty Three"))[0], 400)
        word = self.saved({"slots__6": "svxlink"})
        seen = self.becomes(("active", ""), 30, word)
        self.assertNotIn(("starting", ""), seen)
        self.assertEqual((pid(), show("NRestarts"), self.new_logins()), (self.pid, "0", []))
        hot.ask("select", slot=6, target=23)
        self.assertTrue(wait(lambda: [p.tg for p in self.reflector.peers] == [23], 10), "slot 6 does not work")
        self.assertNotIn("aliases", hot.ask("get_state")["result"]["links"][0], "the aliases of the links are retired")

    def back_after(self, hot):
        """Seconds between a talkgroup that is selected and the reflector being told the one of its own again."""
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        t = time.monotonic()
        self.assertTrue(wait(lambda: [p.tg for p in self.reflector.peers] == [23], 5, 0.05), "it was not selected")
        self.assertTrue(hot.ask("get_state")["result"]["engine"]["follow"]["active"])
        self.assertTrue(wait(lambda: [p.tg for p in self.reflector.peers] == [91], 40, 0.05), "it did not go back")
        took = time.monotonic() - t
        self.assertFalse(hot.ask("get_state")["result"]["engine"]["follow"]["active"])
        return took

    def test_the_time_in_focus_is_taken_over_as_it_runs(self):
        self.again(unit.CONFIG.replace("linger_sec    = 30\n", ""))        # (the others have it written down: half a minute)
        hot = unit.Control()
        self.assertNotIn("linger_sec", unit.get(unit.CONF))
        self.assertEqual(self.page.links()["config"]["node"]["linger_sec"], 10)
        t = now_ms()
        self.assertTrue(9.5 < self.back_after(hot) < 13, "not the ten seconds of the program")
        self.silent(since=t)                                    # it says where it is now
        word = self.saved({"node__linger_sec": "4"})
        seen = self.becomes(("active", ""), 30, word)
        self.assertNotIn(("starting", ""), seen)
        self.assertIn("\nlinger_sec = 4\n", unit.get(unit.CONF))
        self.assertTrue(3.5 < self.back_after(hot) < 7, "not the four seconds that were saved")
        status, ans = self.page.save(node__linger_sec="4")      # the same again is no save
        self.assertEqual((status, ans["saved"], self.page.links()["apply"]["id"]), (200, 0, word))
        status, ans = self.page.save(node__linger_sec="4s")
        self.assertEqual((status, ans["ok"], self.page.links()["apply"]["id"]), (400, False, word))
        self.assertTrue(hot.ask("select", slot=1, target=23)["ok"])
        self.assertTrue(hot.ask("lock", kind="hard")["ok"])
        time.sleep(12)
        self.assertEqual([p.tg for p in self.reflector.peers], [23], "a lock did not hold it")
        self.assertTrue(hot.ask("lock", kind="hard")["ok"])
        self.assertTrue(wait(lambda: [p.tg for p in self.reflector.peers] == [91], 20), "it did not go back when the lock was off")
        self.assertEqual((pid(), show("NRestarts"), self.new_logins()), (self.pid, "0", []), "something was started for it")


class Asked(Rig):
    """Somebody at the dashboard counts like somebody at the radio."""

    def test_it_waits_for_an_echo_test_and_for_an_auto_tune(self):
        # both go on while nobody transmits: the half minute of silence says nothing about them
        hot = unit.Control()
        self.assertTrue(self.page.set_radio("parrot", {"on": True})[1]["armed"])
        word = self.saved(B)
        self.becomes(("waiting", "echo"), 15, word)
        time.sleep(40)
        self.assertEqual((self.page.at(), pid()), (("waiting", "echo"), self.pid))
        self.assertTrue(hot.ask("feature", action="tune")["ok"])
        self.becomes(("waiting", "tuning"), 10, word)
        self.assertTrue(wait(lambda: "tune: armed" in unit.journal(), 30), "the hotspot does not listen for a voice")
        unit.squelch(True)
        time.sleep(4)
        unit.squelch(False)
        self.assertTrue(wait(lambda: "tune: peak=" in unit.journal(), 30), "no level was measured")
        self.becomes(("waiting", "echo"), 10, word)
        self.assertFalse(self.page.set_radio("parrot", {"on": False})[1]["armed"])
        self.assertEqual((pid(), self.starts()), (self.pid, []), "not before all of that was over")
        self.becomes(("active", ""), 120, word)                             # with the level that was found, which is in the file now
        self.assertEqual((self.new_logins(), len(self.starts()), show("NRestarts")), (["Q0BBB"], 1, "1"))

    def test_half_a_minute_after_the_last_command(self):
        second = "[reflector2]\ndomain        =\nhost          ="
        self.assertIn(second, unit.CONFIG)
        configure(unit.CONFIG.replace("password      =", "password      = rig")      # nobody answers there
                  .replace(second, second + " 127.0.0.1:5399\nauth_mode     = cert\nstate_dir     = /var/lib/smartspotd/pki2"))
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.pid, self.t0, hot = pid(), now_ms(), unit.Control()
        self.assertTrue(hot.ask(None, type="auth", user="hotspot", **{"pass": "rig"})["ok"])
        word = self.saved(B)
        for cmd, more in (("feature", {"action": "manual_id"}), ("mute", {"slot": 1, "target": 92, "on": True}), ("reconnect", {"slot": 1}), ("reset_cert", {"slot": 4})):
            with self.subTest(cmd):
                t = now_ms()
                self.assertTrue(hot.ask(cmd, **more)["ok"])
                if cmd == "feature":
                    self.becomes(("waiting", "announcing"), 10, word)
                time.sleep(max(0, t + 26000 - now_ms()) / 1000)             # what was said about it is long over
                self.assertEqual((self.page.at(), pid()), (("waiting", "quiet"), self.pid))
        t = now_ms()
        self.assertTrue(hot.ask("service", action="restart")["ok"])         # to be confirmed on the radio, and nobody does
        self.becomes(("waiting", "power"), 10, word)
        self.becomes(("waiting", "announcing"), 40, word)                   # it says that this is off
        self.assertEqual((pid(), self.starts()), (self.pid, []))
        self.becomes(("active", ""), 90, word)
        self.assertEqual(len(self.starts()), 1)
        self.assertGreater(self.starts()[0] - t, 30000)


class Not(Rig):
    """What it does not do by itself."""

    def test_a_hotspot_that_was_stopped_stays_stopped(self):
        sh("systemctl", "stop", HOTSPOT)
        word = self.saved(B)
        time.sleep(30)
        self.assertEqual((show("ActiveState"), self.page.at(), self.new_logins()), ("inactive", ("stopped", "off"), []))
        sh("systemctl", "start", HOTSPOT)
        self.becomes(("active", ""), 60, word)
        self.assertEqual(self.reflector.who(), ["Q0BBB"])
        self.silent(since=self.t0)
        word = self.saved(C)                                # stopped in the very moment systemd is about to start it again
        self.assertTrue(wait(lambda: show("ActiveState") == "activating", 90, 0.02))
        sh("systemctl", "stop", HOTSPOT)
        time.sleep(15)
        self.assertEqual((show("ActiveState"), self.page.at(), self.reflector.who()), ("inactive", ("stopped", "off"), []))

    def test_a_start_condition_that_says_no_counts_for_it_too(self):
        word = self.saved(B)
        gates = unit.get(unit.BOARD + "/gates").count("gate")
        unit.put(unit.BOARD + "/shut", "")
        self.becomes(("stopped", "gate"), 60, word)
        self.assertEqual(unit.get(unit.BOARD + "/gates").count("gate"), gates + 1, "asked once")
        time.sleep(15)
        self.assertEqual((show("ActiveState", "Result"), self.reflector.who()), (["inactive", "exec-condition"], []))
        self.assertIn("Q0BBB", unit.get(CONF), "what was saved stays saved")
        os.remove(unit.BOARD + "/shut")
        sh("systemctl", "start", HOTSPOT)
        self.becomes(("active", ""), 60, word)
        self.assertEqual(self.reflector.who(), ["Q0BBB"])

    def test_other_settings_wait_for_somebody(self):
        configure(unit.CONFIG.replace("squelch       = 5", "squelch       = 6"))
        word = self.saved(B)
        self.becomes(("manual", "other"), 20, word)
        time.sleep(40)
        self.assertEqual((self.page.at(), pid(), self.new_logins()), (("manual", "other"), self.pid, []))
        self.assertFalse([w for _, w in unit.board(self.t0) if w.startswith("sa818")], "the radio was set")
        sh("systemctl", "restart", HOTSPOT)
        self.becomes(("active", ""), 60, word)
        self.assertEqual(self.reflector.who(), ["Q0BBB"])
        self.assertTrue([w for _, w in unit.board(self.t0) if w.startswith("sa818 AT+DMOSETGROUP") and ",6," in w])

    def test_asked_whether_it_would_start_with_a_configuration_it_only_looks(self):
        """smartspotd -C: what somebody asks before a restart by hand, while the hotspot runs."""
        def ask(text):
            unit.put("/tmp/ask.conf", text)
            r = subprocess.run(["/usr/local/sbin/smartspotd", "-C", "-c", "/tmp/ask.conf"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=20, check=False, env={"FAKEHW_DIR": "/nonexistent", "SMARTSPOT_LINKS_SAVED": unit.MARK, "RUNTIME_DIRECTORY": "/run/smartspotd"})
            self.assertNotIn(b"rig-key", r.stdout)
            return r.returncode, r.stdout.decode()

        was = [unit.get(f) for f in (unit.STATUS, unit.MARK, CONF)]
        code, said = ask(unit.CONFIG)
        self.assertEqual((code, "this program starts with /tmp/ask.conf" in said), (0, True), said)
        for good, bad, word in (("callsign      = Q0XYZ", "callsign      = N0CALL", "callsign"), ("auth_key      = rig-key-a", "auth_key      =", "auth_key"),
                                ("freq_rx       = 434.9250", "freq_rx       = 27.5", "freq"), ("squelch       = 5", "squelch       = 9", "squelch")):
            self.assertEqual(unit.CONFIG.count(good), 1)
            code, said = ask(unit.CONFIG.replace(good, bad))
            self.assertEqual((code, word in said, "does NOT start with /tmp/ask.conf" in said), (1, True, True), said)
        os.remove("/tmp/ask.conf")
        self.assertEqual(subprocess.run(["/usr/local/sbin/smartspotd", "-C", "-c", "/tmp/ask.conf"], capture_output=True, timeout=20, check=False,
                                        env={"FAKEHW_DIR": "/nonexistent"}).returncode, 1)
        self.assertEqual(([unit.get(f) for f in (unit.STATUS, unit.MARK, CONF)], pid(), self.new_logins(), self.starts()), (was, self.pid, [], []))

    def test_a_unit_without_the_drop_in_is_as_it_always_was(self):
        name = DROPINS + "/15-links.conf"
        text = unit.get(name)
        os.remove(name)
        self.addCleanup(sh, "systemctl", "daemon-reload")
        self.addCleanup(unit.put, name, text)
        sh("systemctl", "daemon-reload")
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        p = pid()
        word = self.saved(B)
        self.becomes(("manual", "old"), 20, word)
        time.sleep(40)
        self.assertEqual((pid(), self.reflector.who(), os.path.exists(unit.STATUS)), (p, ["Q0AAA"], False))


class Back(Rig):
    """The hotspot program does not stay up with what was saved."""

    def back(self, word, before, seconds):
        seen = self.becomes(("restored", "up"), seconds, word)
        self.assertNotIn(("active", ""), seen)
        self.assertEqual(unit.get(CONF), before, "the configuration from before, as it was")
        st = os.stat(CONF)
        self.assertEqual((oct(st.st_mode & 0o7777), st.st_uid, st.st_gid), self.file)
        self.assertEqual(self.reflector.who(), ["Q0AAA"])
        self.assertFalse(os.path.exists(unit.KEPT))
        self.assertEqual(keyed(self.t0), [], "the transmitter was keyed for it")
        n = len(self.starts())
        time.sleep(45)
        self.assertEqual((len(self.starts()), self.page.at()), (n, ("restored", "up")), "and that was it")
        return n

    def setUp(self):
        super().setUp()
        st = os.stat(CONF)
        self.file = (oct(st.st_mode & 0o7777), st.st_uid, st.st_gid)

    def test_the_configuration_from_before_comes_back_and_once(self):
        before = unit.get(CONF)
        self.strike("Q0CCC")
        word = self.saved(C)
        # four with what was saved, and then one; or one less (systemd counts a start a moment before it makes it, and the
        # setup service may look in just that moment) or one more (it looks every few seconds)
        self.assertIn(self.back(word, before, 120), (4, 5, 6))
        log = unit.journal(unit="smartspot-setup.service")
        self.assertIn("does not stay up with what was saved; the configuration from before it is back", log)
        self.assertNotIn("rig-key", log)
        self.becomes(("active", ""), 60, self.saved(B))     # and the next one is a new one
        self.assertEqual(self.reflector.who(), ["Q0BBB"])

    def test_it_is_up_for_a_moment_each_time(self):
        before = unit.get(CONF)
        self.strike("Q0CCC", 8)
        self.back(self.saved(C), before, 150)

    def test_systemd_gives_up_on_it(self):
        self.drop_in("99-limit.conf", "[Unit]\nStartLimitIntervalSec=300\nStartLimitBurst=3\n")
        sh("systemctl", "reset-failed", HOTSPOT, check=False)
        before = unit.get(CONF)
        self.strike("Q0CCC")
        self.back(self.saved(C), before, 120)
        self.assertEqual(show("NRestarts"), "0", "started once more, by the setup service")

    def test_nor_with_the_one_before(self):
        self.strike("Q0")                                   # it is not the change that brings it down
        word = self.saved(C)
        self.becomes(("failed", "both"), 150, word)
        before, mark = unit.get(CONF), unit.get(unit.MARK)
        self.assertIn("Q0AAA", before)
        time.sleep(30)
        self.assertEqual((unit.get(CONF), unit.get(unit.MARK), self.page.at()), (before, mark, ("failed", "both")))
        self.assertEqual(keyed(self.t0), [])


class Band(Rig):
    """Which band the radio is for, and what the radio module says of itself: what a start makes of the configuration and of the board's
    lines, and of what was chosen on the Radio tab."""
    again, groups = Radio.again, Radio.groups
    CHANNEL = "band          = uhf\nfreq_rx       = 434.9250\nfreq_tx       = 434.9250\n"

    def board(self, **files):
        for name, text in files.items():
            unit.put(unit.BOARD + "/" + name, text, 0o666)
            self.addCleanup(lambda p=unit.BOARD + "/" + name: os.path.exists(p) and os.remove(p))

    def on(self, lines, chip="wm"):
        """Started with this in place of the band and the channel: what the radio module was set to, the Radio tab, and the log."""
        self.assertEqual(unit.CONFIG.count(self.CHANNEL), 1)
        t = now_ms()
        self.again(unit.CONFIG.replace(self.CHANNEL, lines), chip=chip)
        text = unit.journal()
        r = self.page.radio()["radio"]
        return [g.split(",")[1:3] for g in self.groups(t)], (r["band"], r["band_set"], r["band_from"], r["board_band"]), text[text.rindex("straps: "):]

    def test_the_board_says_its_band_and_the_configuration_stays(self):
        """The same lines mean something else on another board, and nothing on one from before them: src/detect.h."""
        V, U = "145.9250", "434.9250"
        NONE, STAYS = ("uhf", "auto", "default", "none"), "It stays as it is in the configuration"
        for files, lines, channel, want, said in (
                # the 4th generation has GPIO 5 and 22, and is UHF when both are low
                ({"low": "6 13 22"}, "", V, ("vhf", "auto", "board", "vhf"), "4th generation board (GPIO 13 low, GPIO 6 low), low power (0.5 W); GPIO 5 high, GPIO 22 low: VHF"),
                ({"low": "5 6 13 22 27"}, "", U, ("uhf", "auto", "board", "uhf"), "high power (1-2 W); GPIO 5 low, GPIO 22 low: UHF"),
                # the ones before it 5 and 7, and they are VHF when both are low
                ({"low": "7 13"}, "", V, ("vhf", "auto", "board", "vhf"), "1st to 3rd generation board (GPIO 13 low, GPIO 6 high); GPIO 5 high, GPIO 7 low: VHF"),
                ({"low": "5 6 7"}, "band = auto\n", V, ("vhf", "auto", "board", "vhf"), "GPIO 5 low, GPIO 7 low: VHF"),
                ({"low": "6 22"}, "", U, NONE, "GPIO 5 high, GPIO 7 high: no band"),
                # an older one has none of them: the owner says it
                ({"low": "5 7 22"}, "", U, NONE, "a board from before the straps (GPIO 13 high, GPIO 6 high): it says no band"),
                ({"low": "22"}, "band = vhf\n", V, ("vhf", "vhf", "manual", "none"), "a board from before the straps"),
                # a line that cannot be had, or gives nothing, is no answer
                ({"low": "5 6", "busy": "7"}, "", U, NONE, "GPIO 5 low, GPIO 7 not read: no band"),
                ({"low": "6 13 22", "dead": "13"}, "", U, NONE, "GPIO 13 not read, GPIO 6 low: which board it is cannot be told, nor its band"),
                # what somebody has put in the configuration stays, whatever the board says
                ({"low": "6 13 22"}, "freq_rx = 433.4500\nfreq_tx = 433.4500\n", "433.4500", ("vhf", "auto", "board", "vhf"), "that channel is not in VHF. " + STAYS),
                ({"low": "5 6 13"}, "freq_rx = 145.5000\nfreq_tx = 145.5000\n", "145.5000", ("uhf", "auto", "board", "uhf"), "that channel is not in UHF. " + STAYS),
                ({"low": "5 6 13"}, "band = vhf\nfreq_rx = 145.5000\nfreq_tx = 145.5000\n", "145.5000", ("vhf", "vhf", "manual", "uhf"), "the board says UHF"),
                ({}, "freq_rx = 145.5000\nfreq_tx = 145.5000\n", "145.5000", ("vhf", "auto", "channel", "none"), "its channel is")):
            with self.subTest(files=files, lines=lines):
                self.board(**dict(dict.fromkeys(("low", "busy", "dead"), ""), **files))
                t = now_ms()
                groups, says, log = self.on(lines)
                self.assertEqual((groups, says), ([[channel] * 2], want), log[:400])
                self.assertIn(said, log)
                self.assertEqual((STAYS in log), (STAYS in said))
                self.assertEqual((unit.get(CONF), re.findall(r'announce: "([^"]*)"', log), len(keyed(t))),
                                 (unit.CONFIG.replace(self.CHANNEL, lines), ["Q0XYZ RUNNING", "SVX Rig CONNECTED"], 2),
                                 "a start writes nothing, and transmits only what any start says")

    def test_a_band_that_was_chosen_comes_with_its_channel_and_is_there_after_a_start(self):
        self.board(only="U")
        self.on("freq_rx       = 434.9250\nfreq_tx       = 434.9250\n")
        text, pages, t = unit.get(CONF), self.page, now_ms()
        ch = {"rx": "434.9250", "tx": "434.9250", "wide": False, "tone": "off"}
        status, ans = pages.set_radio("channel", dict(ch, band="uhf"))
        self.assertEqual((status, ans["ok"], ans["changed"], ans.get("retuned")), (200, True, True, False), ans)
        self.assertEqual(unit.get(CONF), text.replace("[radio.main]\n", "[radio.main]\nband = uhf\n"))
        text = unit.get(CONF)
        for d, why in ((dict(ch, band="vhf"), "VHF needs a receive and a transmit frequency from 144.0000 to 146.0000 MHz"),
                       (dict(ch, rx="145.5000", tx="145.5000"), "from 430.0000 to 440.0000"),
                       (dict(ch, rx="145.5000", tx="145.5000", band="vhf"), "it is on the channel it was on")):      # (this module is for UHF)
            status, ans = pages.set_radio("channel", d)
            self.assertEqual((status, ans["ok"], why in ans["error"]), (400, False, True), ans)
        self.assertEqual((unit.get(CONF), pages.radio()["radio"]["band_set"], pages.radio()["radio"]["rx_hz"]), (text, "uhf", 434925000))
        self.board(only="V")
        status, ans = pages.set_radio("channel", dict(ch, rx="145.5000", tx="145.6000", band="vhf"))
        self.assertEqual((status, ans["ok"], ans["changed"], ans["read_back"]), (200, True, True, True), ans)
        self.assertEqual((keyed(t), pid()), ([], self.pid), "nothing was keyed or started for any of this")
        for lines in ("band = vhf", "freq_rx       = 145.5000", "freq_tx       = 145.6000"):
            self.assertIn("\n%s\n" % lines, unit.get(CONF))
        was, t = self.groups()[-1], now_ms()
        self.assertEqual(was.split(",")[1:3], ["145.6000", "145.5000"])
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.assertEqual(self.groups(t), [was], "the start has the channel that was set")
        r = pages.radio()["radio"]
        self.assertEqual((r["band"], r["band_set"], r["band_from"], r["rx_hz"], r["tx_hz"]), ("vhf", "vhf", "manual", 145500000, 145600000))

    def test_a_name_of_a_firmware_is_shown_written_and_spoken_as_one(self):
        self.board(firmware="SA818PRO_V1.1")
        unit.put("/opt/rig/say.py", Monitors.SAY, 0o755)
        unit.put(unit.BOARD + "/spoken", "", 0o666)
        self.again(unit.CONFIG.replace("announce_mode = cw\n", "announce_mode = voice\ntts_cmd = /usr/bin/python3 -I /opt/rig/say.py {wav} {text}\n"))
        r = self.page.radio()["radio"]
        self.assertEqual((r["firmware"], r["model"], [k for k in r if "model" in k or "module" in k]), ("SA818PRO_V1.1", "", ["model"]))
        log = unit.journal()
        self.assertIn("sa818: the module reports firmware 'SA818PRO_V1.1'; its hardware model is not known", log)
        self.assertNotIn("(SA818Pro)", log)
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        unit.put(unit.BOARD + "/spoken", "", 0o666)
        t = now_ms()
        self.assertTrue(d.ask("feature", action="announce_version")["ok"])
        self.silent(since=t)
        said = unit.get(unit.BOARD + "/spoken")
        self.assertTrue(said.startswith("firmware version"), said)
        self.assertEqual(len(keyed(t)), 1)

    def test_the_hardware_has_its_name_when_the_module_the_board_and_the_codec_say_so(self):
        """The owner's name for it, by the rule of radio.py: from what the program reads at its start to the Radio tab. One of the three not so: no name."""
        mine = {"firmware": "SA818S_V1.2", "low": "5 6 13 22 27"}
        for files, chip, want in ((mine, "ti", ("RF.Guru Hotspot UHF 5th gen", "uhf", "SA818S_V1.2")),
                                  (dict(mine, firmware="SA818S_V1.3"), "ti", ("", "uhf", "SA818S_V1.3")),
                                  (dict(mine, low="6 13 22"), "ti", ("", "vhf", "SA818S_V1.2")),       # set to UHF by hand, on a board that says VHF
                                  (mine, "wm", ("", "uhf", "SA818S_V1.2"))):
            with self.subTest(files=files, chip=chip):
                self.board(**files)
                self.again(unit.CONFIG, chip=chip)
                r = self.page.radio()["radio"]
                self.assertEqual((r["model"], r["board_band"], r["firmware"]), want, r)


class AutoBand(Rig):
    """The first start of a new card, with the configuration that the image has for its target (image/customize.sh): what the
    radio module is set to, and what the pages say. Revision 6 (the TI codec) says its band with GPIO 5; an older board is on
    434.9250 MHz until somebody says otherwise."""
    again, groups, board = Radio.again, Radio.groups, Band.board
    V, U = "145.9250", "434.9250"

    def card(self, target):
        """That configuration, with what the rig needs: who it is, the pretended module, morse in place of a voice."""
        sys.path.insert(0, "/src/image/tests")
        from factoryconf import factory                 # pylint: disable=import-outside-toplevel,import-error
        sys.path.insert(1, unit.LIB)
        from smartspot_setup import nodeconf            # pylint: disable=import-outside-toplevel,import-error
        with tempfile.TemporaryDirectory() as d:
            text = factory(target, d)
        for section, key, value in (("node", "callsign", "Q0XYZ"), ("node", "sysop", "Q0XYZ"), ("radio.main", "serial_port", unit.BOARD + "/serial"),
                                    ("gpio", "chip", "/dev/gpiochip0"), ("audio", "announce_mode", "cw"), ("reflector", "domain", ""),
                                    ("reflector", "host", "127.0.0.1:5300"), ("reflector", "auth_mode", "authkey"),
                                    ("reflector", "auth_key", "rig-key-a"), ("reflector", "username", "Q0AAA"), ("reflector", "default_tg", "91")):
            text = nodeconf.set_key(text, section, key, value)
        return text

    def first(self, text, chip, **files):
        """Started with it on that board: (the channels the module was set to, what the Radio tab says, what the dashboard says, the log)."""
        self.board(**dict(dict.fromkeys(("low", "busy", "dead"), ""), **files))
        t = now_ms()
        self.again(text, chip=chip)
        log = unit.journal()
        r = self.page.radio()["radio"]
        d = unit.Dash(self.page)
        said = [m["radio"] for m in d.frames(3) if isinstance(m, dict) and isinstance(m.get("radio"), dict) and "freq_hz" in m["radio"]]
        d.s.close()
        self.assertTrue(said, "the dashboard says no channel")
        self.assertEqual([(m["freq_hz"], m["freq_tx_hz"]) for m in said[-1:]], [(r["rx_hz"], r["tx_hz"])])
        return ([g.split(",")[1:3] for g in self.groups(t)], (r["band"], r["band_set"], r["band_from"], r["board_band"]),
                (r["rx_hz"], r["tx_hz"]), log[log.rindex("straps: "):])

    def revision_6(self, target, *cases):
        text = self.card(target)
        for files, channel, want, said in cases:
            with self.subTest(target=target, files=files):
                groups, says, hz, log = self.first(text, "ti", **files)
                line = log[:log.index("\n")]
                self.assertEqual((groups, says, hz), ([[channel] * 2], want, (round(float(channel) * 1e6),) * 2), line)
                self.assertIn(said, line)
                self.assertNotIn("GPIO 22", line)
                self.assertNotIn("line 22 failed", unit.journal())
                self.assertEqual(unit.get(CONF), text, "a start writes nothing")

    VHF, UHF, NONE = ("vhf", "auto", "board", "vhf"), ("uhf", "auto", "board", "uhf"), ("uhf", "auto", "default", "none")
    HIGH, LOW = ({"low": "6 13"}, V, VHF, "GPIO 5 high: VHF"), ({"low": "5 6 13"}, U, UHF, "GPIO 5 low: UHF")

    def test_revision_6_on_a_pi_4_starts_on_the_channel_of_its_band(self):
        self.revision_6("pi4-ti", self.HIGH, self.LOW)

    def test_revision_6_on_a_pi_5_starts_on_the_channel_of_its_band(self):
        self.revision_6("pi5-ti", self.HIGH, self.LOW)

    def test_the_external_ptt_of_revision_6_says_nothing_and_is_not_asked_for(self):
        """Held or not, or in use by something else."""
        self.revision_6("pi4-ti", ({"low": "6 13 22"},) + self.HIGH[1:], ({"low": "5 6 13 22"},) + self.LOW[1:], ({"low": "6 13", "busy": "22"},) + self.HIGH[1:])

    def test_a_line_of_revision_6_that_cannot_be_read_is_not_a_high_one(self):
        """Somebody else has it, or it gives nothing."""
        self.revision_6("pi4-ti", ({"low": "6 13 22", "busy": "5"}, self.U, self.NONE, "GPIO 5 not read: no band"),
                        ({"low": "6 13", "dead": "5"}, self.U, self.NONE, "GPIO 5 not read: no band"))

    def test_a_ti_board_that_is_not_known_by_its_straps_starts_on_uhf(self):
        self.revision_6("pi4-ti", ({"low": "6 13", "dead": "6"}, self.U, self.NONE, "which board it is cannot be told"),
                        ({"low": ""}, self.U, self.NONE, "it says no band"))

    def older(self, *cases):
        for target, files, want in cases:
            with self.subTest(target=target, files=files):
                groups, says, _, log = self.first(self.card(target), "wm", **files)
                self.assertEqual((groups, says), ([[self.U] * 2], want), log[:300])

    def test_an_older_board_starts_on_uhf(self):
        self.older(("pi4-wm8960", {"low": "5 6 13"}, self.UHF), ("pi5-wm8960", {"low": ""}, self.NONE), ("legacy", {"low": "6 13"}, self.NONE))

    def test_an_older_board_that_says_vhf_is_shown_so_and_starts_on_uhf(self):
        """Its straps are read as before; the channel in the file stays."""
        self.older(("pi4-wm8960", {"low": "6 13 22"}, self.VHF), ("legacy", {"low": "7 13"}, self.VHF))

    def test_a_channel_somebody_chose_stays_on_revision_6(self):
        self.chosen(("145.5000", "145.6000", "auto"), ("145.9250", "145.9250", "auto"))

    def test_a_band_somebody_chose_stays_on_revision_6(self):
        """UHF on a VHF board, with the very channel that a UHF board starts with."""
        self.chosen(("434.9250", "434.9250", "uhf"), ("145.9250", "145.9250", "vhf"))

    def chosen(self, *channels):
        self.first(self.card("pi4-ti"), "ti", low="6 13")
        ch = {"wide": False, "tone": "off"}
        for rx, tx, band in channels:
            with self.subTest(rx=rx, band=band):
                status, ans = self.page.set_radio("channel", dict(ch, rx=rx, tx=tx, band=band))
                self.assertEqual((status, ans["ok"]), (200, True), ans)
                text = unit.get(CONF)
                self.assertEqual([re.search(r"(?m)^%s\s*=\s*(\S+)" % k, text).group(1) for k in ("freq_rx", "freq_tx", "band")], [rx, tx, band])
                groups, says, _, _ = self.first(text, "ti", low="6 13")
                self.assertEqual((groups, says[1], says[3]), ([[tx, rx]], band, "vhf"))
                self.assertEqual(unit.get(CONF), text)

    def test_434_9250_in_a_file_from_before_is_a_channel_somebody_chose(self):
        text = self.card("pi4-ti")
        text = text.replace("[radio.main]\n", "[radio.main]\nfreq_rx = 434.9250\nfreq_tx = 434.9250\n") if not re.search(r"(?m)^freq_rx", text) else text
        groups, says, _, log = self.first(text, "ti", low="6 13")
        self.assertEqual((groups, says), ([[self.U] * 2], ("vhf", "auto", "board", "vhf")))
        self.assertIn("that channel is not in VHF. It stays as it is in the configuration", log)


class Monitors(Rig):
    """The monitor list: from the button of somebody who is signed in to what the voice program is given to say."""
    again = Radio.again
    SAY = ("import sys, wave\n"
           "open('%s/spoken', 'a', encoding='utf-8').write(sys.argv[2] + '\\n')\n"
           "w = wave.open(sys.argv[1], 'wb')\n"
           "w.setparams((1, 2, 16000, 0, 'NONE', ''))\n"
           "w.writeframes(b'\\x00\\x10' * 8000)\n" % unit.BOARD)

    def test_every_link_is_in_it_and_only_the_transmitter_gets_it(self):
        other = Reflector(5301, unit.KEYS)
        self.addCleanup(other.close)
        unit.put("/opt/rig/say.py", self.SAY, 0o755)
        second = "[reflector2]\ndomain        =\nhost          ="
        text = unit.CONFIG
        for old, new in ((second, second + " 127.0.0.1:5301\nport = 5301\nauth_mode = authkey\nauth_key = rig-key-c\nusername = Q0CCC\nname = Rag\n"
                          "default_tg = 7\nmonitor_tgs = 92, 7\nalias = 5 Not This"),
                         ("announce_mode = cw\n", "announce_mode = voice\ntts_cmd = /usr/bin/python3 -I /opt/rig/say.py {wav} {text}\n"),
                         ("[slots]\n", "[brandmeister]\nenabled = off\nradio_id = 1234567\ndefault_tg = 206\nmonitor_tgs = 206, 2061\n\n[slots]\n")):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.again(text)
        self.assertEqual(other.who(), ["Q0CCC"])
        want = "monitoring, svxlink, Rig, talk group, 92, 93, svxlink, Rag, talk group, 92, 7"
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        for slot, target, kept in ((1, 91, False), (4, 92, True)):      # (4: the other reflector)
            with self.subTest(slot):
                t = now_ms()
                self.assertTrue(d.ask("select", slot=slot, target=target)["ok"])
                self.silent(since=t)
                unit.put(unit.BOARD + "/spoken", "", 0o666)
                t, heard = now_ms(), (self.reflector.heard, other.heard)
                was = unit.Control().selected()
                told, told_tg = [], [[(p.tg, p.monitor) for p in r.peers] for r in (self.reflector, other)]
                d.say(id="list", cmd="feature", action="announce_monitor_list")
                for m in d.frames(3):
                    if isinstance(m, dict) and m.get("type") in ("announce", "select"):
                        told.append((m["type"], m.get("text")))
                self.assertEqual(told, [("announce", "MON SVX Rig TG 92 93 SVX Rag TG 92 7")])
                self.silent(since=t)
                if kept:                                    # the program has that sentence from the time before
                    self.assertIn('announce: speak "%s" (cached)' % want, unit.journal())
                else:
                    self.assertEqual(unit.get(unit.BOARD + "/spoken"), want + "\n")
                self.assertEqual(len(keyed(t)), 1)
                self.assertEqual({k: v for k, v in unit.Control().selected().items() if k != "follow"}, {k: v for k, v in was.items() if k != "follow"})
                self.assertEqual([[(p.tg, p.monitor) for p in r.peers] for r in (self.reflector, other)], told_tg, "a network was told something")
                self.assertEqual((self.reflector.heard, other.heard), heard, "a network heard it")


class Buttons(Rig):
    """The owner's buttons: made on the page, kept by the setup service, and pressed as the page does it (web/app.js: buttonPress())."""
    again = Radio.again
    SECOND = "[reflector2]\ndomain        =\nhost          ="
    TWO = SECOND + " 127.0.0.1:5301\nport = 5301\nauth_mode = authkey\nauth_key = rig-key-c\nusername = Q0CCC\nname = Rag\ndefault_tg = 7\nalias = 23 Twenty Three"
    MORE = ("[brandmeister]\nenabled = on\nradio_id = 1234567\npassphrase = made-up\ndefault_tg = 206\nmaster_host = 127.0.0.1\nmaster_port = 62099\n\n"
            "[allstar]\nenabled = on\nnode = 1999\npassword = made-up\nregister_host = 127.0.0.1\ndefault_node = 2000\n\n"
            "[echolink]\nenabled = on\ncallsign = Q0XYZ-L\npassword = made-up\ndirectory_host = 127.0.0.1\nalias = 61 Q0AAA-R Station\n\n[slots]\n")

    def two(self, more=False):
        """Two reflectors, the second on slot 4; more: BrandMeister, AllStar and EchoLink as well, which reach nobody here."""
        self.other = Reflector(5301, unit.KEYS)
        self.addCleanup(self.other.close)
        text = unit.CONFIG.replace(self.SECOND, self.TWO)
        if more:
            text = text.replace("[slots]\n", self.MORE).replace("2 = none\n3 = none\n", "2 = bm\n3 = asl\n7 = el\n")
        self.again(text)
        self.assertEqual(self.other.who(), ["Q0CCC"])
        self.dash = unit.Dash(self.page)
        self.addCleanup(self.dash.s.close)

    def running(self):
        return {x["link"]: x for x in self.dash.ask("get_state")["result"]["links"]}

    def made(self, **data):
        status, ans = self.page.set_button(**data)
        self.assertEqual((status, ans.get("ok"), ans.get("saved")), (200, True, 1), ans)
        return [b for b in self.page.buttons()["buttons"] if b["id"] == ans["id"]][0]

    def press(self, b, slot=None):
        """What the page sends for a click on it, with what the program says of its links now (slot: what it said before)."""
        x = self.running().get(b["link"], {"slot": slot})
        return self.dash.ask("select", slot=x["slot"] if slot is None else slot, link=b["link"], dest=b["dest"], target=b["target"])

    def tgs(self):
        return [[p.tg for p in r.peers] for r in (self.reflector, self.other)]

    def test_a_unit_from_before_has_its_aliases_retired_when_the_setup_service_starts(self):
        """A unit set up before the aliases and the lingers of the links were retired: such lines in its file, and buttons
        made from aliases. The setup service takes the lines out when it starts and keeps both files as they were; a button whose
        alias is there goes where it went, by its number, one whose alias is not says how to put it right. The hotspot is
        not started again for it, nothing goes on the air, and the next start of the setup service does nothing."""
        self.two()                                          # alias = 23 Twenty Three in [reflector2]: read by nothing
        dest = {x["section"]: x["dest"] for x in self.page.buttons()["links"]}
        sh("systemctl", "stop", "smartspot-setup.service")
        before = set(glob.glob("/var/lib/smartspot-setup/retired-settings/*/"))   # of the alias lines of other tests' units
        text = unit.get(CONF).replace("monitor_tgs   = 92, 93\n", "monitor_tgs   = 92, 93\nalias         = 91 Ninety One\nalias = 92 Two\n", 1)
        without = "".join(l for l in text.splitlines(True) if not l.startswith("alias"))
        text += "\n[fusion]\nenabled       = off\nlinger_sec    = 30         # of a link's own,\n                           #   on two lines\ntx_level      = 100\n"
        without += "\n[fusion]\nenabled       = off\ntx_level      = 100\n"
        self.assertEqual((text.count("alias"), text.count("linger_sec"), without.count("linger_sec")), (3, 2, 1), text)
        configure(text)
        st = os.stat(CONF)
        old = {"v": 1, "buttons": [
            {"id": "0000a001", "title": "Repeaters", "section": "reflector2", "dest": dest["reflector2"], "by": "alias", "target": 23,
             "call": "", "name": "Twenty Three"},
            {"id": "0000a002", "title": "Gone", "section": "reflector", "dest": dest["reflector"], "by": "alias", "target": 5, "call": "",
             "name": "Five"},
            {"id": "0000a003", "title": "Ninety-three", "section": "reflector", "dest": dest["reflector"], "by": "number", "target": 93,
             "call": "", "name": ""}]}
        raw = json.dumps(old, indent=1, sort_keys=True) + "\n"
        unit.put(unit.BUTTONS, raw, 0o600)
        was, t = pid(), now_ms()
        sh("systemctl", "start", "smartspot-setup.service")
        self.assertTrue(wait(lambda: "alias" not in unit.get(CONF), 30), unit.journal(unit="smartspot-setup.service")[-2500:])
        self.assertEqual(unit.get(CONF), without)
        self.assertEqual([(oct(s.st_mode & 0o777), s.st_uid, s.st_gid) for s in (os.stat(CONF),)], [(oct(st.st_mode & 0o777), st.st_uid, st.st_gid)],
                         "the hotspot's own file is another one's now")
        kept = sorted(set(glob.glob("/var/lib/smartspot-setup/retired-settings/*/")) - before)
        self.assertEqual(len(kept), 1, kept)
        self.assertEqual((unit.get(kept[0] + "smartspotd.conf"), unit.get(kept[0] + "buttons.json")), (text, raw), "the files as they were")
        self.assertEqual([oct(os.stat(p).st_mode & 0o777) for p in (os.path.dirname(kept[0][:-1]), kept[0][:-1], kept[0] + "smartspotd.conf",
                          kept[0] + "buttons.json", kept[0] + "what.json")], ["0o700", "0o700", "0o600", "0o600", "0o600"])
        self.assertIn("3 alias line(s), 1 linger_sec line(s); 1 button(s) made from an alias put right, 1 left to be changed by hand",
                      unit.journal(unit="smartspot-setup.service"))
        self.page = wait(self.signed_in, 60, 0.5)
        self.dash = unit.Dash(self.page)                    # the one of before went through the setup service that was stopped
        self.addCleanup(self.dash.s.close)
        got = {b["id"]: b for b in self.page.buttons()["buttons"]}
        self.assertEqual({k: (b["by"], b["target"], b["name"], b["why"]) for k, b in got.items() if k != "0000a002"},
                         {"0000a001": ("number", 23, "", ""), "0000a003": ("number", 93, "", "")})
        self.assertEqual((got["0000a002"]["by"], got["0000a002"]["title"]), ("alias", "Gone"))
        self.assertIn("the aliases are no more", got["0000a002"]["why"])
        self.assertEqual((pid(), self.starts(), keyed(t), self.page.links()["apply"]), (was, [], [], None),
                         "the hotspot was started again, went on the air, or a save waits")
        self.assertEqual(self.press(got["0000a001"])["ok"], True)
        self.assertTrue(wait(lambda: self.tgs()[1] == [23], 5), self.tgs())
        now = unit.get(CONF), unit.get(unit.BUTTONS)
        sh("systemctl", "restart", "smartspot-setup.service")
        self.page = wait(self.signed_in, 60, 0.5)
        self.assertEqual((unit.get(CONF), unit.get(unit.BUTTONS), len(glob.glob("/var/lib/smartspot-setup/retired-settings/*/"))),
                         now + (len(before) + 1,), "the second start did something")

    def test_a_button_goes_to_its_link_and_its_talkgroup(self):
        self.two()
        was, t0 = unit.get(CONF), now_ms()
        b = self.made(title="SVX Repeaters", section="reflector2", target="23")
        self.assertEqual((b["link"], b["by"], b["target"], b["name"], b["why"]), ("svxlink2", "number", 23, "", ""))
        self.assertEqual(self.page.set_button(title="By alias", section="reflector2", by="alias", target="23")[0], 400,
                         "a button is made from an alias of the file: they are retired")
        here = self.made(title="At home", section="reflector", target="23")
        time.sleep(12)
        self.assertEqual((unit.get(CONF), self.page.links()["apply"], self.starts(), keyed(t0), self.tgs()), (was, None, [], [], [[91], [7]]),
                         "making a button changed the configuration, started something, or went on the air")
        self.assertEqual(oct(os.stat(unit.BUTTONS).st_mode & 0o777), "0o600")
        t = now_ms()
        self.assertEqual(self.press(b)["ok"], True)
        self.assertTrue(wait(lambda: self.tgs()[1] == [23], 5), self.tgs())
        now = unit.Control().selected()
        self.assertEqual((now["slot"], now["target"], self.tgs()[0]), (4, 23, [91]), "the second reflector, and nothing of the first")
        self.silent(since=t)
        self.assertEqual(self.other.heard + self.reflector.heard, 0, "something was sent to a network")
        self.assertEqual(self.press(here)["ok"], True)
        self.assertTrue(wait(lambda: self.tgs()[0] == [23], 5), self.tgs())
        self.assertEqual(unit.Control().selected()["slot"], 1, "the same number on the other one")
        # the setup service starts again, and so does the hotspot: they are still there
        sh("systemctl", "restart", "smartspot-setup.service")
        self.assertTrue(wait(self.signed_in, 60, 0.5))
        self.page = self.signed_in()
        self.assertEqual([(x["title"], x["why"]) for x in self.page.buttons()["buttons"]], [("SVX Repeaters", ""), ("At home", "")])
        self.assertEqual(self.page.set_button("remove", id=b["id"])[0], 200)
        self.assertEqual([x["title"] for x in self.page.buttons()["buttons"]], ["At home"])

    def test_the_pages_and_the_program_call_every_link_the_same(self):
        """What needs a vocoder is not started here: BrandMeister, D-STAR and Fusion (their words: tests/radio/goes.txt)."""
        self.two(more=True)
        page = {x["link"]: (x["dest"], x["slot"]) for x in self.page.buttons()["links"]}
        self.assertEqual(page.pop("brandmeister"), ("127.0.0.1 port 62099", 2))
        there = {k: (x["dest"], x["slot"]) for k, x in self.running().items()}
        self.assertEqual(there, page)
        self.assertEqual(sorted(there), ["allstar", "echolink", "svxlink", "svxlink2"])
        ans = self.dash.ask("select", slot=2, link="brandmeister", dest="127.0.0.1 port 62099", target=8)
        self.assertEqual(ans["ok"], False, "a link that does not run was selected")

    def test_a_change_under_links_never_sends_a_button_elsewhere(self):
        self.two()
        third = Reflector(5302, unit.KEYS)
        self.addCleanup(third.close)
        b, t = self.made(title="SVX Repeaters", section="reflector2", target="23"), now_ms()
        self.assertTrue(self.dash.ask("select", slot=1, target=23)["ok"])
        self.assertTrue(self.dash.ask("lock", kind="soft")["ok"])          # the change has to wait for that
        self.silent(since=t)
        word = self.saved({"reflector2__host": "127.0.0.1:5302"})
        why = self.page.buttons()["buttons"][0]["why"]
        self.assertIn("127.0.0.1:5302 port 5301", why)
        self.assertEqual(pid(), self.pid)
        # the program has not taken it over: what was saved goes to the link it was saved for
        self.assertTrue(self.press(b)["ok"])
        self.assertTrue(wait(lambda: self.tgs()[1] == [23], 5), self.tgs())
        self.becomes(("active", ""), 120, word)
        self.assertTrue(wait(lambda: third.who() == ["Q0CCC"], 20), "not on the new one")
        self.dash = unit.Dash(self.page)
        self.addCleanup(self.dash.s.close)
        was = unit.Control().selected()
        told = [[p.tg for p in r.peers] for r in (self.reflector, third)]
        ans = self.press(b)
        self.assertEqual(ans["ok"], False)
        self.assertIn("another link than the one this button is for", ans["error"])
        time.sleep(1)
        self.assertEqual(([[p.tg for p in r.peers] for r in (self.reflector, third)], unit.Control().selected()["target"]), (told, was["target"]), "it went there all the same")
        # somebody looks at it and saves it again: the new one
        self.assertEqual(self.page.set_button(id=b["id"], title=b["title"], section="reflector2", target="23")[1]["ok"], True)
        b = self.page.buttons()["buttons"][0]
        self.assertEqual((b["why"], self.press(b)["ok"]), ("", True))
        self.assertTrue(wait(lambda: [p.tg for p in third.peers] == [23], 5))
        # its digit is given to the other link as it runs
        self.assertFalse(unit.Control().selected()["locked"], "the lock is gone with the program that had it")
        self.assertTrue(wait(lambda: unit.Control().selected()["target"] == 7, 40), "it does not go back to that link's own talkgroup")
        self.becomes(("active", ""), 60, self.saved({"slots__4": "svxlink"}))
        self.assertIn("digit", self.page.buttons()["buttons"][0]["why"])
        ans = self.press(b, slot=4)
        self.assertEqual((ans["ok"], [p.tg for p in third.peers]), (False, [7]), ans)

    def test_who_may_not_gets_none_of_it(self):
        self.two()
        self.made(title="SVX Repeaters", section="reflector2", target="23")
        was = unit.get(unit.BUTTONS)
        guest = unit.Page(self.house)
        self.assertEqual(guest.http("GET", "/dashboard/buttons")[0], 401)
        data = json.dumps({"id": "", "title": "x", "section": "reflector", "dest": "x", "by": "number", "target": "1", "call": ""})
        self.assertEqual(guest.http("POST", "/dashboard/buttons", {"token": self.page.token, "op": "put", "data": data})[0], 403)
        self.assertEqual(self.page.http("POST", "/dashboard/buttons", {"token": "x" * 32, "op": "put", "data": data})[0], 403)
        seen = wait(lambda: (lambda m: m if m["ok"] else None)(json.loads(guest.http("GET", "/dashboard/monitor")[2])), 20, 0.5)
        self.assertTrue(seen, "the Monitor of a guest has nothing")
        for word in ("SVX Repeaters", '"dest"', "svxlink2", "127.0.0.1"):
            self.assertNotIn(word, json.dumps(seen))
        self.assertEqual(unit.get(unit.BUTTONS), was)


class Meters(Rig):
    """The two meters of the Control tab and listening there, with the real program. What its sound card hears all the time is a
    square wave, 400 Hz and 3000 up and down: -20.8 dBFS. The meter has what comes in from 200 Hz up: the average stays as it is,
    and what was flat at the top is not any more, so that its peaks are at -13. What its radio module says of every signal is
    RSSI 90 (fakehw.c)."""
    again = Radio.again

    def dash(self):
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        return d

    @staticmethod
    def seen_by(guest):
        """What the page of somebody who is not signed in has; the first time it takes a moment, and only while somebody looks is it kept up."""
        def look():
            status, _, body = guest.http("GET", "/dashboard/monitor")
            return json.loads(body) if status == 200 else None
        return wait(look, 10, 0.1)

    def test_the_audio_meter_tells_what_comes_in_and_what_goes_out(self):
        d, guest = self.dash(), unit.Page(self.house)
        got = d.meter(3)
        self.assertTrue(44 <= len(got) <= 62, len(got))          # every 50 ms, and the program turns every 20 ms at the latest
        for m in got[1:]:
            self.assertEqual((m["rate"], m["band_hz"], m["in"]["state"], m["in"]["carrier"], m["out"]), (16000, 125, "ok", False, {"state": "idle"}))
            self.assertEqual((round(m["in"]["peak_db"]), m["in"]["rms_db"], m["in"]["clipped"]), (-13, -20.8, 0))
            self.assertEqual(max(range(64), key=m["in"]["bands"].__getitem__), 3)
        # who is not signed in: the same, roughly
        rough = wait(lambda: (lambda g: g if g["in"] else None)(json.loads(guest.http("GET", "/dashboard/meter")[2])), 5, 0.2)
        self.assertEqual({k: rough["in"][k] for k in ("state", "carrier", "peak", "rms", "clip")}, {"state": "ok", "carrier": False, "peak": -13, "rms": -21, "clip": False})
        self.assertEqual((len(rough["in"]["bands"]), {x % 3 for x in rough["in"]["bands"]}, max(range(32), key=rough["in"]["bands"].__getitem__), rough["out"]), (32, {0}, 1, {"state": "idle"}))
        # somebody on the network talks: that goes out, without a sound in it, and nothing of what comes in
        t = now_ms()
        talk = threading.Thread(target=self.reflector.talk, args=(91, 5))
        talk.start()
        self.assertTrue(wait(lambda: keyed(t), 5))
        out = [m["out"] for m in d.meter(3)[8:]]
        talk.join()
        self.assertTrue(len(out) > 30 and all(o["state"] == "ok" and o["peak_db"] < -60 for o in out), out)
        self.silent(since=t)
        self.assertEqual(d.meter(1)[-1]["out"], {"state": "idle"})
        # a guest can hear nothing, and nobody was keyed or started for any of this
        self.assertEqual(guest.set_radio("listen", {}, token="x" * 32)[0], 403)
        self.assertEqual((pid(), len(keyed(self.t0))), (self.pid, 1), "the one over of the network")

    def test_listening_needs_leave_every_time_and_ends_with_the_session(self):
        d = self.dash()
        ans = d.ask("listen", on=True, src="in")
        self.assertEqual((ans["ok"], ans["error"]), (False, "not allowed: sign in"))
        status, leave = self.page.set_radio("listen", {})
        self.assertEqual((status, leave["ok"], len(leave["id"])), (200, True, 32), leave)
        ans = d.ask("listen", on=True, src="in", ticket=leave["id"])
        self.assertEqual((ans["ok"], ans["result"]["src"], ans["result"]["rate"]), (True, "in", 16000), ans)
        blocks = d.sound(3, ans["result"]["stream"])
        self.assertEqual([n for n, _ in blocks], list(range(1, len(blocks) + 1)), "a block is missing")
        heard = [x for _, pcm in blocks for x in pcm]
        self.assertTrue(2.7 < len(heard) / 16000 < 3.2, len(heard))
        turns = [i for i in range(1, len(heard)) if heard[i] != heard[i - 1]]
        self.assertEqual((set(heard), {b - a for a, b in zip(turns, turns[1:])}), ({3000, -3000}, {20}), "not what came in, sample for sample")
        ans = d.ask("listen", on=True, src="in", ticket=leave["id"])
        self.assertEqual((ans["ok"], ans["error"]), (False, "not allowed: sign in"), "the same leave once more")
        self.assertEqual([m for m in d.frames(1) if isinstance(m, bytes)], [], "refused, and the sound goes on")
        # nothing is transmitted: nothing to hear of it
        num = self.page.set_radio("listen", {})[1]["id"]
        stream = d.ask("listen", on=True, src="out", ticket=num)["result"]["stream"]
        self.assertEqual(d.sound(2, stream), [])
        num = self.page.set_radio("listen", {})[1]["id"]
        stream = d.ask("listen", on=True, src="in", ticket=num)["result"]["stream"]
        self.assertTrue(d.sound(1, stream))
        self.assertEqual(self.page.http("POST", "/logout", {"token": self.page.token})[0], 303)
        for _ in d.frames(4):
            pass
        self.assertTrue(d.over, "signed out, and the connection is still there")
        self.assertEqual(self.page.set_radio("listen", {})[0], 403)
        self.assertEqual((pid(), keyed(self.t0)), (self.pid, []))

    def test_who_listens_hears_the_side_that_is_on(self):
        d = self.dash()
        ans = d.ask("listen", on=True, src="auto", ticket=self.page.set_radio("listen", {})[1]["id"])
        self.assertEqual((ans["ok"], ans["result"]["src"]), (True, "auto"), ans)
        t = now_ms()
        talk = threading.Timer(1.5, self.reflector.talk, (91, 2))         # shorter than what gets a beep behind it
        talk.start()
        blocks = d.sound(6, ans["result"]["stream"])
        talk.join()
        self.assertEqual([n for n, _ in blocks], list(range(1, len(blocks) + 1)), "a block is missing")
        turns = [a for a, b in zip([""] + d.sides, d.sides) if a != b][1:] + d.sides[-1:]
        self.assertEqual((turns, len(keyed(t))), (["in", "out", "in"], 1), "what comes in, what is transmitted, what comes in")
        for side, (n, pcm) in zip(d.sides, blocks):         # what comes in is 3000 up and down, all the time; what is transmitted here has no sound in it
            loud = sorted({abs(x) for x in pcm})
            self.assertTrue(loud == [3000] if side == "in" else loud[-1] < 100, "block %d (%s) has some of the other side in it: %s" % (n, side, loud[-5:]))
        said = sum(len(pcm) for side, (_, pcm) in zip(d.sides, blocks) if side == "out") / 16000
        self.assertTrue(1.8 < said < 3.5, said)
        self.assertEqual(pid(), self.pid)

    def test_no_level_without_a_carrier_whenever_the_radio_module_answers(self):
        d, guest = self.dash(), unit.Page(self.house)
        unit.put(unit.BOARD + "/rssi_ms", "250\n", 0o666)        # it is asked every 300 ms while there is a carrier: most of the time one answer is on its way

        def now():
            s, g = unit.Control().ask("get_state")["result"]["radio"], self.seen_by(guest)["state"]["radio"]
            return (s["cos_open"], s["rssi"]), (g["cos_open"], g["rssi"])
        for n in range(8):
            list(d.frames(0.01))
            unit.squelch(True)
            self.assertTrue(wait(lambda: now() == ((True, 90), (True, 90)), 5), now())
            time.sleep(0.04 * n)
            unit.squelch(False)
            last = None
            for m in d.frames(0.8):         # the bars of who is signed in are lit and put out by these
                last = m if isinstance(m, dict) and m.get("type") == "rssi" else last
            self.assertEqual((last["rssi"], last["cos_open"], now()), (-1, False, ((False, -1), (False, -1))), "time %d" % n)
        self.assertEqual((pid(), keyed(self.t0)), (self.pid, []))

    def test_an_over_is_told_with_the_talk_group_it_is_on(self):
        d, guest = self.dash(), unit.Page(self.house)
        for late in (0, 3):                 # the word of who talks comes first, or 60 ms after the first audio
            self.seen_by(guest)
            list(d.frames(0.01))
            talk = threading.Thread(target=self.reflector.talk, args=(91, 2), kwargs={"late": late})
            talk.start()
            got = [m for m in d.frames(4) if isinstance(m, dict) and m.get("type") in ("talker", "over")]
            talk.join()
            self.assertEqual({(m.get("slot"), m["network"], m.get("target")) for m in got}, {(1, "svxlink", 91)}, got)
            self.assertEqual([(m["type"], m.get("callsign")) for m in got], ([("talker", "")] if late else []) + [("talker", "Q9ZZZ"), ("over", None), ("talker", "")], got)
            mon = self.seen_by(guest)
            self.assertEqual((mon["state"]["talker"], [e.get("target") for e in mon["events"] if e["type"] in ("talker", "over")][-3:]), (None, [91] * 3), mon)

    def test_what_the_s_meter_is_read_for_outlasts_every_start(self):
        own = unit.CONFIG.replace("volume        = 4\n", "volume        = 4\nsmeter_rssi_lo = 63\nsmeter_rssi_hi = 117\n")
        self.again(own)

        def seen():
            r = unit.Control().ask("get_state")["result"]["radio"]
            return (r["smeter_notenna2"], r["smeter_rssi_lo"], r["smeter_rssi_hi"]), self.page.radio()["smeter"]
        dummy, external = ((True, 63, 117), {"profile": "dummy", "lo": 63, "hi": 117}), ((False, 63, 117), {"profile": "external", "lo": 63, "hi": 117})
        self.assertEqual(seen(), dummy)
        t = now_ms()
        status, ans = self.page.set_radio("smeter", {"profile": "external"})
        self.assertEqual((status, ans), (200, {"ok": True, "changed": True, "profile": "external"}))
        self.assertEqual(seen(), external)
        kept = unit.get(CONF)
        self.assertEqual([x for x in kept.splitlines() if x not in own.splitlines()], ["smeter_notenna2 = false"])
        self.assertEqual([x for x in own.splitlines() if x not in kept.splitlines()], [])
        time.sleep(3)
        self.assertEqual((pid(), [w for _, w in unit.board(t)]), (self.pid, []), "something was set, keyed or started for it")
        # a start by hand, one that a change of the links asks for, and one after the program died
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.assertEqual(seen(), external)
        self.becomes(("active", ""), 90, self.saved(B))
        self.assertEqual(seen(), external)
        was = pid()
        os.kill(was, signal.SIGKILL)
        self.assertTrue(wait(lambda: pid() not in (0, was), 30))
        self.assertEqual(wait(lambda: self.seen_again(seen), 30), external)
        self.assertEqual(unit.get(CONF), kept.replace("Q0AAA ", "Q0BBB ").replace("rig-key-a", "rig-key-b"))
        # and back
        self.assertEqual(self.page.set_radio("smeter", {"profile": "dummy"})[1], {"ok": True, "changed": True, "profile": "dummy"})
        self.assertEqual(seen(), dummy)
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.assertEqual(seen(), dummy)

    @staticmethod
    def seen_again(seen):
        try:
            return seen()
        except (OSError, AssertionError, KeyError, TypeError):      # it is not up yet
            return None


class Together(Rig):
    """Where several things meet, in the whole program and on the unit's own pages: the feature codes of a unit that was set up with an older
    template, by tones into the receiver; and a button, the time in focus, an answer over the radio, and whose over it is and where it goes."""
    again, voice = Radio.again, Radio.voice
    OLDER = """[dtmf]
enabled        = true
tone_length_ms = 200
inter_digit_ms = 1500
command_guard_ms = 500                    # hold start-of-over this long before relaying;
flush_on_noncmd= false                    # strict: drop buffered audio on non-command
code.0         = manual_id               # #0#  speak callsign + current TG
code.1         = tune_input              # #1#  input level auto-tune (key up, talk)
code.2         = parrot                  # #2#  toggle local echo (record over, replay it)
code.3         = announce_version        # #3#  speak chip model + firmware
code.4         = speak_ip                # #4#  speak local IP
code.5         = lock_hard               # #5#  HARD lock current/last TG (exclusive:
                                         #      ignore all other traffic until unlocked)
code.6         = mute                    # #6#  mute current/last TG (auto-follow won't
                                         #      switch to it until unmuted)
code.00        = announce_monitor_list   # #00# speak the monitored-TG list

"""

    def short(self, text):
        """Started with that, and with a voice program that needs half a second for whatever it says."""
        unit.put("/opt/rig/say.py", Monitors.SAY, 0o755)
        unit.put(unit.BOARD + "/spoken", "", 0o666)
        self.again(text.replace("announce_mode = cw\n", "announce_mode = voice\ntts_cmd = /usr/bin/python3 -I /opt/rig/say.py {wav} {text}\n"))
        self.hot = unit.Control()

    def dial(self, keys):
        """Somebody transmits to the hotspot and presses keys; the first one half a second after the squelch opens, 100 ms each."""
        low, high, pcm = (697, 770, 852, 941), (1209, 1336, 1477, 1633), array.array("h", bytes(2 * 8000))
        for c in keys:
            row, col = divmod("123A456B789C*0#D".index(c), 4)
            pcm.extend(int(7000 * (math.sin(2 * math.pi * low[row] * i / 16000) + math.sin(2 * math.pi * high[col] * i / 16000))) for i in range(1600))
            pcm.extend([0] * 1600)
        pcm.extend([0] * (16000 * 8 - len(pcm)))
        at, t = unit.BOARD + "/voice", now_ms()
        with open(at + ".new", "wb") as f:
            f.write(pcm.tobytes())
        os.replace(at + ".new", at)
        unit.squelch(True)
        time.sleep(1.5 + 0.2 * len(keys))
        unit.squelch(False)
        time.sleep(0.3)
        os.remove(at)
        return t

    def comes_through(self, tg=91):
        """Somebody on the network talks for two seconds: is it transmitted?"""
        t = now_ms()
        self.reflector.talk(tg, 2)
        time.sleep(1.5)
        return len(keyed(t))

    def state(self):
        return self.hot.ask("get_state")["result"]

    def test_the_codes_of_an_older_configuration_by_tones_through_the_receiver(self):
        self.assertEqual(unit.CONFIG.count("[slots]\n"), 1)
        self.short(unit.CONFIG.replace("[slots]\n", self.OLDER + "[slots]\n"))
        text, log = unit.get(CONF), unit.journal()
        for line in ("code.1 = tune_input is of an older template: #1# mutes the current TG", "code.6 = mute is of an older template: #6# is not used, #1# mutes"):
            self.assertEqual(log.count(line), 1, line)
        self.assertEqual([(x["code"], x["action"]) for x in self.state()["dtmf"]],
                         [("0", "manual_id"), ("1", "mute"), ("2", "parrot"), ("3", "announce_version"), ("4", "speak_ip"), ("5", "lock_hard"), ("00", "announce_monitor_list")])
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        was = self.state()
        self.assertEqual((was["muted"], self.comes_through()), ([], 1), "(it is heard before)")
        heard, t = self.reflector.heard, self.dial("#1#")
        self.silent(since=t, seconds=1.5)
        self.assertRegex(unit.journal(), r"dtmf: mute \S+ 91\n")
        told = [m for m in d.frames(0.5) if isinstance(m, dict) and m.get("type") == "lock"]
        self.assertEqual([(m["kind"], m["on"], m["slot"], m["target"]) for m in told], [("mute", True, 1, 91)], told)
        self.assertEqual((self.state()["muted"], self.comes_through()), ([{"slot": 1, "target": 91}], 0), "muted, and heard all the same")
        # #6# is nobody's: an answer on the air, and nothing else
        before, t = self.state(), self.dial("#6#")
        self.silent(since=t, seconds=1.5)
        now = self.state()
        self.assertEqual((now["muted"], now["dtmf"], now["engine"]["selected"]), (before["muted"], before["dtmf"], before["engine"]["selected"]))
        self.assertEqual((len(keyed(t)), [w for _, w in unit.board(t) if not w.startswith("ptt")], self.comes_through()), (1, [], 0), "#6# did something")
        # a start keeps it, and a second #1# takes it back
        t = now_ms()
        sh("systemctl", "restart", HOTSPOT)
        self.silent(since=t)
        self.hot = unit.Control()
        self.assertEqual((self.state()["muted"], self.comes_through()), ([{"slot": 1, "target": 91}], 0), "after a start")
        t = self.dial("#1#")
        self.silent(since=t, seconds=1.5)
        self.assertEqual((self.state()["muted"], self.comes_through()), ([], 1), "it is not heard again")
        self.assertEqual((self.reflector.heard, unit.get(CONF)), (heard, text), "a code went to the network, or into the configuration")
        self.assertEqual([p.tg for p in self.reflector.peers], [91])

    def test_reflector_qsy_selects_and_announces_a_silent_talkgroup(self):
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        peer, = self.reflector.peers
        self.assertEqual((peer.tg, d.ask("get_state")["result"]["engine"]["selected"]["target"]), (91, 91))
        # MsgRequestQsy carries one big-endian uint32. No talker or audio follows it.
        peer.send(REQUEST_QSY, b"\x00\x01\x02")
        peer.send(REQUEST_QSY, b"\x00\x00\x00\x5c\x00")
        peer.send(REQUEST_QSY, b"\x00\x00\x00\x00")
        peer.send(REQUEST_QSY, b"\x00\x01\x02\x03")
        peer.send(REQUEST_QSY, b"\x00\x01\x02\x03")     # already there
        self.assertTrue(wait(lambda: peer.tg == 66051, 5), peer.tg)
        self.assertEqual(unit.Control().selected()["target"], 66051)
        events = [m for m in d.frames(1) if isinstance(m, dict)]
        self.assertEqual([(m["slot"], m["target"]) for m in events if m.get("type") == "follow"], [(1, 66051)])
        self.assertEqual([m["text"] for m in events if m.get("type") == "announce"], ["SVX Rig TG 66051"])
        self.assertFalse(any(m.get("type") == "talker" for m in events))

    def test_a_button_ten_seconds_and_an_answer_that_is_longer(self):
        other = Reflector(5301, unit.KEYS)
        self.addCleanup(other.close)
        self.short(unit.CONFIG.replace(Buttons.SECOND, Buttons.TWO).replace("linger_sec    = 30\n", ""))
        self.assertEqual((other.who(), self.page.links()["config"]["node"]["linger_sec"]), (["Q0CCC"], 10))

        def tgs():
            return [[p.tg for p in r.peers] for r in (self.reflector, other)]
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        self.assertEqual(self.page.set_button(title="Repeaters", section="reflector2", target="23")[0], 200)
        b = self.page.buttons()["buttons"][0]
        t = now_ms()
        self.assertTrue(d.ask("select", slot=4, link=b["link"], dest=b["dest"], target=b["target"])["ok"])
        self.silent(since=t, seconds=1)
        self.assertEqual(tgs(), [[91], [23]])
        # somebody is heard there before the word of it comes: it is told as what it is
        talk = threading.Thread(target=other.talk, args=(23, 2), kwargs={"late": 3})
        talk.start()
        got = [m for m in d.frames(3) if isinstance(m, dict) and m.get("type") in ("talker", "over")]
        talk.join()
        self.assertEqual({(m["slot"], m["network"], m.get("target")) for m in got}, {(4, "svxlink", 23)}, got)
        # the answer takes longer than the ten seconds: all of it goes there, and nothing to the other one
        self.voice(-12)
        one, two, t = self.reflector.heard, other.heard, now_ms()
        unit.squelch(True)
        time.sleep(13)
        self.assertEqual((tgs(), unit.Control().selected()["target"]), ([[91], [23]], 23), "the time in focus ran out while somebody transmitted")
        unit.squelch(False)
        shut = time.monotonic()
        self.assertEqual((self.reflector.heard - one, keyed(t)), (0, []))
        self.assertGreater(other.heard - two, 550, "some of the answer is missing")        # 13 s are 650 packets; the first half second is the gate's
        self.assertTrue(wait(lambda: tgs() == [[91], [7]], 20, 0.05), tgs())
        self.assertTrue(9 < time.monotonic() - shut < 13, "%.1f s after the answer" % (time.monotonic() - shut))
        self.silent(since=now_ms() - 3000, seconds=1)
        # the other reflector is heard, the word of it late: the hotspot follows, and the next answer goes there
        one, two = self.reflector.heard, other.heard
        self.reflector.talk(91, 2, late=3)
        unit.squelch(True)
        time.sleep(4)
        unit.squelch(False)
        time.sleep(0.5)
        self.assertEqual((unit.Control().selected()["slot"], other.heard - two), (1, 0), "the answer went where the button led")
        self.assertGreater(self.reflector.heard - one, 120)
        self.assertEqual((pid(), self.page.buttons()["buttons"][0]["why"]), (self.pid, ""))


class Parrot(Rig):
    """The internal parrot plays the next over back on the air. Who arms it, in the whole program: somebody at the radio, and somebody
    who is signed in on the unit's own network. The control port of the hotspot program, which every open dashboard is connected to
    from wherever it is, neither arms nor disarms it."""
    again, voice, dial = Radio.again, Radio.voice, Together.dial

    def setUp(self):
        super().setUp()
        self.assertEqual(unit.CONFIG.count("[slots]\n"), 1)
        self.again(unit.CONFIG.replace("[slots]\n", "[dtmf]\ncode.2 = parrot\ncode.7 = parrot\n\n[slots]\n"))
        self.hot = unit.Control()

    def armed(self):
        """Is it? The Radio tab and every dashboard say the same."""
        here = self.page.radio()["parrot"]["armed"]
        self.assertEqual(self.hot.ask("get_state")["result"]["engine"]["parrot"], here)
        return here

    def over(self):
        """Somebody at the radio says something: does the network hear it, and how often is the transmitter keyed for it?"""
        self.voice(-12)
        heard, t = self.reflector.heard, now_ms()
        unit.squelch(True)
        time.sleep(3)
        unit.squelch(False)
        time.sleep(0.3)
        os.remove(unit.BOARD + "/voice")        # or the board says it once more instead of what comes next
        time.sleep(6)
        return self.reflector.heard - heard > 50, len(keyed(t))

    def told(self, d):
        return [m["armed"] for m in d.frames(0.5) if isinstance(m, dict) and m.get("type") == "parrot"]

    def test_signed_in_in_the_house_and_nobody_else_there(self):
        guest, d = unit.Page(self.house), unit.Dash(self.page)
        self.addCleanup(d.s.close)
        t = now_ms()
        for on in (False, True):
            with self.subTest("armed" if on else "off"):
                if on:
                    self.assertEqual(self.page.set_radio("parrot", {"on": True}), (200, {"ok": True, "changed": True, "armed": True}))
                    self.assertEqual(self.told(d), [True])
                for page in (guest, self.page):             # not signed in; signed in, without the token of that
                    self.assertEqual(page.set_radio("parrot", {"on": not on}, token="x" * 32)[0], 403)
                self.assertEqual({k: v for k, v in self.hot.ask("feature", action="parrot").items() if k != "id"}, {"ok": False, "error": "unknown action"})
                self.assertEqual((self.armed(), self.told(d), keyed(t)), (on, [], []))
                self.assertEqual(self.over(), (not on, int(on)))
                self.assertEqual(self.armed(), on)
        self.assertEqual(self.page.set_radio("parrot", {"on": False}), (200, {"ok": True, "changed": True, "armed": False}))
        self.assertEqual((self.told(d), self.over()), ([False], (True, 0)))
        for action in ("manual_id", "speak_ip", "announce_version", "announce_monitor_list"):       # what there is on that port, there still is
            t = now_ms()
            self.assertTrue(self.hot.ask("feature", action=action)["ok"], action)
            self.silent(since=t, seconds=1.5)
            self.assertEqual((len(keyed(t)), self.armed()), (1, False), action)

    def test_through_the_owners_https_frontend_it_is_disarmed_only(self):
        was = unit.get(unit.SETTINGS)
        self.addCleanup(unit.put, unit.SETTINGS, was)
        unit.put(unit.SETTINGS, was + "\nhttps_frontend_host = %s\n" % unit.FRONT)
        sh("systemctl", "restart", "smartspot-setup.service")
        self.page = wait(self.signed_in, 60, 0.5)
        far = wait(lambda: self.signed_in(unit.Through), 60, 0.5)
        self.assertTrue(self.page and far, "nobody can sign in")
        t, got = now_ms(), far.radio()
        self.assertEqual((got["front"], got["parrot"]), (True, {"armed": False, "playing": False}))
        status, ans = far.set_radio("parrot", {"on": True})
        self.assertEqual((status, ans["ok"], "from the local network only" in ans["error"], self.armed()), (403, False, True, False), ans)
        self.assertEqual(self.over(), (True, 0))
        self.assertEqual(self.page.set_radio("parrot", {"on": True}), (200, {"ok": True, "changed": True, "armed": True}))
        self.assertEqual((far.radio()["parrot"]["armed"], far.set_radio("parrot", {"on": True})[0], self.armed()), (True, 403, True))
        self.assertEqual(far.set_radio("parrot", {"on": False}), (200, {"ok": True, "changed": True, "armed": False}))
        self.assertEqual((self.armed(), self.over(), keyed(t)), (False, (True, 0), []))
        # what else somebody does on the dashboard there goes on as it did
        d = unit.Dash(far)
        self.addCleanup(d.s.close)
        self.assertEqual(d.ask("get_state")["result"]["engine"]["parrot"], False)
        self.assertTrue(len(d.meter(1)) > 5, "no meter")
        t = now_ms()
        self.assertTrue(d.ask("select", slot=1, target=92)["ok"])
        self.silent(since=t, seconds=1.5)
        self.assertEqual([p.tg for p in self.reflector.peers], [92])
        for cmd, more, kind in (("lock", {"on": True}, "soft"), ("lock", {"on": False}, "soft"), ("lock", {"kind": "hard", "on": True}, "hard"), ("lock", {"kind": "hard", "on": False}, "hard"),
                                ("mute", {"slot": 1, "target": 93, "on": True}, "mute"), ("mute", {"slot": 1, "target": 93, "on": False}, "mute")):
            d.say(id=cmd, cmd=cmd, **more)
            got = [m for m in d.frames(1) if isinstance(m, dict)]
            self.assertEqual([m["ok"] for m in got if m.get("id") == cmd], [True], (cmd, more))
            self.assertEqual([(m["kind"], m["on"]) for m in got if m.get("type") == "lock"], [(kind, more["on"])], (cmd, more, got))
        t = now_ms()
        self.assertTrue(d.ask("feature", action="manual_id")["ok"])
        self.silent(since=t, seconds=1.5)
        self.assertFalse(self.armed())

    def test_at_the_radio_with_either_code(self):
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        for keys, on in (("#2#", True), ("#2#", False), ("#7#", True)):
            with self.subTest(keys, on=on):
                t = self.dial(keys)
                self.silent(since=t, seconds=1.5)           # it says so
                self.assertEqual((self.told(d), self.armed(), self.over()), ([on], on, (not on, int(on))))
        self.assertEqual(self.page.set_radio("parrot", {"on": False}), (200, {"ok": True, "changed": True, "armed": False}))       # one switch
        self.assertEqual((self.told(d), self.over()), ([False], (True, 0)))


if __name__ == "__main__":
    unittest.main(verbosity=2, failfast=os.environ.get("RIG_FAILFAST") == "1")
