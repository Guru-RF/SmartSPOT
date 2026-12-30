#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Restore radio defaults, in the Radio module card of the Radio tab: the receive and the transmit level that were
calibrated for one hardware model, and nothing else, set on that hardware alone, read back, and kept.

  Profile  radio.py's table, and what a look at a unit makes of it (no socket): which hardware has defaults, and why
           they cannot be restored when they cannot.
  Asked    the controller's radio-defaults with a stand-in for the hotspot program's socket that answers as
           src/radioctl.c does (tests/radio/test_defaults.c tests that one): set, read back and kept; refused, and
           taken back when the configuration cannot have it.
  Pages    the real pages over HTTP: who may, from where, and one at a time.

No radio, no sound card, nothing is keyed. Asked and Pages open sockets, so they run only in the tests container
without a network. Every value here is made up.
"""
import http.client
import json
import os
import re
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
import test_radio                                                  # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_lan import ETH                                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apply, radio                           # noqa: E402  pylint: disable=wrong-import-position

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "src")
CONF5 = test_radio.CONF.replace("[audio]\n", "[audio]\nti_output_max = 139    # as in the TI images: nothing goes by it any more\n")
ID = "rf-guru-hotspot-uhf-5th-gen:ti_input=47,ti_output=125,ti_lo_gain=6"
VHF_ID = "rf-guru-hotspot-vhf-5th-gen:ti_input=57,ti_output=125,ti_lo_gain=7"
VHF_LINES = ["ti_input = 57", "ti_lo_gain = 7", "ti_output = 125"]
OUT = {"key": "ti_lo_gain", "value": 6, "db": 0.0}  # the transmit level of the defaults
WAS = {"input": 20, "output": 9}                    # what somebody chose: +10.0 dB in, the line-out driver at +3.0 dB
LEVELS = "levels 47 6 tlv320aic3204"
BACK = "levels 20 9 tlv320aic3204"
LINES = ["ti_input = 47", "ti_lo_gain = 6", "ti_output = 125"]      # what the configuration gets: the two, and the volume of the converter


class Gen5(test_radio.Hotspot):
    """The socket of src/radioctl.c on an RF.Guru Hotspot UHF 5th gen: an SA818S_V1.2 that said all of its name, a
    board that says UHF by its pins, the TI codec with its two levels in its own steps, and the word `levels`."""

    def __init__(self, path):
        super().__init__(path)
        self.fw, self.whole, self.board, self.codec = "SA818S_V1.2", True, "uhf", "tlv320aic3204"
        self.levels = dict(WAS)
        self.top = 18                   # +12 dB; 6 (0 dB) on a card that does not say what the steps of its line-out driver are
        self.digital = False            # the program from before ti_lo_gain: its output level is the digital volume of the converter
        self.both = True                # the program knows `levels` and says so
        self.refuse = ""                # why it does not set the two now, in its words
        self.fail = ""                  # "input" or "output": the codec does not take that one; both stay as they were
        self.proof = True               # the answer says what the codec reads back
        self.on_levels = None           # called when `levels` comes, before it is answered

    def level_of(self, which):
        v = self.levels[which]
        if which == "input":
            return {"value": v, "min": 0, "max": 80, "unit": "steps", "key": "ti_input", "db": v * 0.5, "db_step": 0.5}
        if self.digital:
            return {"value": v, "min": 0, "max": 139, "unit": "steps", "key": "ti_output", "db": (v - 127) * 0.5, "db_step": 0.5}
        return {"value": v, "min": 0, "max": self.top, "unit": "steps", "key": "ti_lo_gain", "db": v - 6.0, "db_step": 1.0}

    def answer(self, w):
        if w[0] in self.say:                # as test_radio.Hotspot: a list is said one by one; None is the stand-in's own answer
            a = self.say[w[0]]
            a = a.pop(0) if isinstance(a, list) else a
            if a is not None:
                return a
        if w[0] != "levels":
            say, self.say = self.say, {}    # taken here already
            try:
                a = super().answer(w)
            finally:
                self.say = say
            if w[0] == "get" and isinstance(a, dict) and a.get("ok"):
                a["audio"] = dict({"codec": self.codec, "input": self.level_of("input"), "output": self.level_of("output"), "voice_gate": True},
                                  **({"both": True} if self.both else {}))
            return a
        if not self.both or len(w) != 4 or not all(re.fullmatch(r"[0-9]{1,3}", x) for x in w[1:3]):
            return {"ok": False, "error": "Bad request"}
        if self.on_levels:
            self.on_levels(w)
        if w[3] != self.codec:
            return {"ok": False, "error": "The codec of this unit is another one"}
        if self.refuse:
            return {"ok": False, "error": self.refuse}
        i, o = int(w[1]), int(w[2])
        if not (0 <= i <= 80 and 0 <= o <= self.top):
            return {"ok": False, "error": "That level is outside what may be set"}
        if self.fail:
            return {"ok": False, "error": "The codec did not take the %s; both levels are what they were" %
                    ("input gain" if self.fail == "input" else "output level")}
        changed = (i, o) != (self.levels["input"], self.levels["output"])
        self.levels["input"], self.levels["output"] = i, o
        if not self.proof:
            return {"ok": True, "changed": changed}
        return {"ok": True, "changed": changed, "input": {"key": "ti_input", "value": i}, "output": {"key": "ti_lo_gain", "value": o}}


def card5(tc, b, text=CONF5):
    path = b.env.node_conf
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o640)
    tc.hot = Gen5(b.env.p(radio.SOCKET))
    tc.addCleanup(tc.hot.close)
    return path


def without(text, *lines):
    """text without these whole lines, once each."""
    out = text.split("\n")
    for line in lines:
        out.remove(line)
    return "\n".join(out)


def get_answer(**kw):
    """What src/radioctl.c says to `get` on the hardware of the defaults, with other levels than those; kw changes a part."""
    lv = Gen5.level_of
    stand = type("S", (), {"levels": dict(WAS), "top": 18, "digital": False})()
    r = {"firmware": "SA818S_V1.2", "firmware_whole": True, "band": "uhf", "band_set": "auto", "band_from": "board", "board_band": "uhf",
         "rx_hz": 434925000, "tx_hz": 434925000, "wide": False, "tx_tone": "off", "rx_tone_set": False, "squelch": 8,
         "min_hz": 430000000, "max_hz": 440000000, "own_limits": False, "limits": test_radio.LIMITS, "tones": test_radio.TONES}
    au = {"codec": "tlv320aic3204", "input": lv(stand, "input"), "output": lv(stand, "output"), "voice_gate": True, "both": True}
    a = {"ok": True, "radio": r, "audio": au, "test": {"allowed": True, "policy": "default", "max_ms": 5000, "most_ms": 300000, "mode": "",
                                                       "left_ms": 0, "ended": ""},
         "cal": {"on": False, "stuck": False}, "quiet": True, "smeter": {"profile": "dummy", "lo": 79, "hi": 100},
         "parrot": {"armed": False, "playing": False}}
    for k, v in kw.items():
        part, _, key = k.partition("__")
        if key:
            a[part] = dict(a[part], **{key: v})
            if v is None:
                del a[part][key]
        else:
            a[part] = v
    return a


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Profile(unittest.TestCase):
    """The table, and what the look at a unit makes of it. No socket: radio._defaults() on what a hotspot program says."""

    def look(self, text=CONF5, **kw):
        return radio._defaults(get_answer(**kw), text)                      # pylint: disable=protected-access

    def test_hardware_profiles_and_uhf_levels(self):
        self.assertEqual(sorted(radio.DEFAULTS), [radio.MODEL, radio.VHF_MODEL])
        p = radio.DEFAULTS[radio.MODEL]
        self.assertEqual(sorted(p), ["converter", "input", "name", "output"], "the receive and the transmit level, what comes before that, and nothing else")
        self.assertEqual((p["input"], p["converter"], p["output"]), (("ti_input", 47, 23.5), ("ti_output", 125, -1.0), ("ti_lo_gain", 6, 0.0)))
        self.assertEqual(radio._profile_id(p), ID)                          # pylint: disable=protected-access
        for w, lv in (("input", True), ("converter", False), ("output", True)):
            key, value, db = p[w]
            self.assertEqual(key in radio.LEVEL_KEYS, lv, "the volume of the converter is no level that can be asked for")
            self.assertEqual(db, {"ti_input": 0.5 * value, "ti_output": 0.5 * (value - 127), "ti_lo_gain": value - 6}[key], "the dB of that step")
        with open(os.path.join(SRC, "config.h"), encoding="utf-8") as f:
            text = f.read()
        for name, step in (("TI_OUTPUT_0DB", 127), ("TI_OUTPUT_STEP", p["converter"][1]), ("TI_LO_GAIN_0DB", p["output"][1])):
            self.assertEqual(re.findall(r"#define %s +([0-9]+)" % name, text), [str(step)], "as the program has it")

    def test_offered_on_that_hardware(self):
        d = self.look()
        self.assertEqual(d, {"id": ID, "model": radio.MODEL, "input": {"key": "ti_input", "value": 47, "db": 23.5},
                             "output": OUT, "applied": False, "why": ""})

    def test_not_on_any_other(self):
        wrong = [dict(radio__firmware=fw) for fw in ("SA818S_V1.2X", "SA818S_V1.", "sa818s_v1.2", "SA818S_V1.3", "SA818PRO_V1.2", "SA818_V1.2", "", None)]
        wrong += [dict(radio__firmware_whole=v) for v in (False, None, "true", 1)]              # cut off, or a program from before that word
        wrong += [dict(radio__board_band=v) for v in ("none", "VHF", "UHF", None)]
        wrong += [dict(radio__board_band="none", radio__band_set="uhf", radio__band_from="manual"),     # UHF chosen by hand: no proof
                  dict(radio__board_band="none", radio__band_from="default"),                          # Auto, which is UHF when nothing says
                  dict(radio__board_band="none", radio__band_set="vhf", radio__band_from="manual", radio__band="vhf")]
        wrong += [dict(audio__codec=v) for v in ("wm8960", "WM8960", "TLV320AIC3204", "tlv320aic3104", "unknown", "", None)]
        for kw in wrong:
            with self.subTest(**{k: repr(v) for k, v in kw.items()}):
                d = self.look(**kw)
                self.assertEqual((d["id"], d["model"], d["input"], d["output"], d["applied"]), ("", "", None, None, False))
                self.assertEqual(d["why"], radio.NO_MODEL)
        self.assertEqual(self.look()["why"], "", "and back")

    def test_not_with_a_hotspot_program_that_cannot_set_both_at_once(self):
        for kw in (dict(audio__both=None), dict(audio__both=False), dict(audio__both="true"), dict(audio__both=1)):
            d = self.look(**kw)
            self.assertEqual((d["id"], d["why"]), (ID, radio.OLD), kw)

    def test_not_with_a_hotspot_program_from_before_the_line_out_driver(self):
        """It can set two levels at once, and says so; but the second is the digital volume of the converter, and 6 is -60.5 dB there."""
        for v in (6, 104, 125, 139):
            d = self.look(audio__output={"value": v, "min": 0, "max": 139, "unit": "steps", "key": "ti_output", "db": (v - 127) * 0.5, "db_step": 0.5},
                          audio__input=dict(get_answer()["audio"]["input"], value=47, db=23.5))
            self.assertEqual((d["id"], d["applied"], d["why"]), (ID, False, radio.OLD), v)

    def test_not_where_the_levels_are_not_these(self):
        a = get_answer()
        ti_in, ti_out = a["audio"]["input"], a["audio"]["output"]
        for kw in (dict(audio__input=None), dict(audio__output=None),
                   dict(audio__input=dict(ti_in, unit="percent", key="capture_pct", db=None, db_step=None)),
                   dict(audio__output=dict(ti_out, unit="percent", key="headphone_pct")),
                   dict(audio__output=dict(ti_out, db_step=0.5)), dict(audio__output=dict(ti_out, max=5, value=5, db=-1.0)),
                   dict(audio__input=dict(ti_in, db_step=0.75)), dict(audio__output=dict(ti_out, db=ti_out["db"] + 0.5)),
                   dict(audio__input=dict(ti_in, max=46)), dict(audio__input=dict(ti_in, min=48, value=50, db=25.0))):
            with self.subTest(kw=str(kw)[:80]):
                d = self.look(**kw)
                self.assertEqual((d["id"], d["applied"]), (ID, False))
                self.assertEqual(d["why"], radio.NO_LEVELS)

    def test_the_ceiling_of_before_is_no_reason(self):
        """[audio] ti_output_max said how far the converter's digital volume went. Nothing goes by it now, whatever it says; and a
        card that does not say what its steps are has the line-out driver up to 0 dB (6), which is where the defaults have it."""
        out = get_answer()["audio"]["output"]
        for text in (test_radio.CONF, *(CONF5.replace("ti_output_max = 139", x) for x in (
                "# ti_output_max = 139", "ti_output_max = 0", "ti_output_max = 104", "ti_output_max = 124", "ti_output_max = 139", "ti_output_max = 145"))):
            for top in (6, 18):
                with self.subTest(top=top, text=[x for x in text.split("\n") if "ti_output_max" in x]):
                    d = self.look(text, audio__output=dict(out, value=2, db=-4.0, max=top))
                    self.assertEqual((d["id"], d["output"], d["applied"], d["why"]), (ID, dict(OUT), False, ""))

    def test_applied_is_both_in_the_codec_and_in_the_file(self):
        a = get_answer()
        at = dict(audio__input=dict(a["audio"]["input"], value=47, db=23.5), audio__output=dict(a["audio"]["output"], value=6, db=0.0))
        kept = CONF5.replace("[audio]\n", "[audio]\nti_input = 47\nti_output = 125\nti_lo_gain = 6\n")
        self.assertEqual(self.look(kept, **at)["applied"], True)
        self.assertEqual(self.look(kept, **at)["why"], "")
        self.assertEqual(self.look(CONF5, **at)["applied"], False, "the codec has them, the next start would not")
        self.assertEqual(self.look(kept)["applied"], False, "the file has them, the codec not")
        self.assertEqual(self.look(kept, **dict(at, audio__output=dict(a["audio"]["output"], value=7, db=1.0)))["applied"], False, "one step above")
        self.assertEqual(self.look(kept.replace("ti_input = 47\n", "ti_input = 47\nti_input = 40\n"), **at)["applied"], False, "the last line counts")
        self.assertEqual(self.look(kept.replace("ti_input = 47", "ti_input = 047"), **at)["applied"], True, "as the program reads it")
        self.assertEqual(self.look(kept.replace("ti_input = 47", "ti_input = 47x"), **at)["applied"], False, "what the program would not start with")
        self.assertEqual(self.look(None, **at)["why"], radio.NO_FILE, "a configuration that cannot be read")

    def test_a_line_that_is_not_there_is_what_the_program_starts_with(self):
        """A unit that had its defaults before there was ti_lo_gain has them still: 0 dB is what no line means (src/config.h)."""
        a = get_answer()
        at = dict(audio__input=dict(a["audio"]["input"], value=47, db=23.5), audio__output=dict(a["audio"]["output"], value=6, db=0.0))
        for lines, so in (("ti_input = 47\nti_output = 125\n", True), ("ti_input = 47\n", True), ("ti_input = 47\nti_lo_gain = 6\n", True),
                          ("ti_output = 125\nti_lo_gain = 6\n", False), ("ti_input = 47\nti_output = 125\nti_lo_gain = 9\n", False),
                          ("ti_input = 47\nti_lo_gain =\n", False), ("ti_input = 47\nti_output =\n", False),
                          ("ti_input = 47\nti_output = 139\n", False), ("ti_input = 47\nti_output = 104\nti_lo_gain = 6\n", False)):
            with self.subTest(lines=lines):
                d = self.look(CONF5.replace("[audio]\n", "[audio]\n" + lines), **at)
                self.assertEqual((d["applied"], d["why"]), (so, ""))

    def test_what_the_page_is_told_and_nothing_more(self):
        for d in (self.look(), self.look(radio__firmware="x"), self.look(audio__both=None), self.look(audio__input=None), self.look(None)):
            self.assertEqual(sorted(d), ["applied", "id", "input", "model", "output", "why"])
            self.assertIsInstance(d["why"], str)


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Asked(unittest.TestCase):
    def setUp(self):
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.b.boot()
        self.path = card5(self, self.b)

    def read(self):
        with open(self.path, encoding="utf-8", newline="") as f:
            return f.read()

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def restore(self, profile=ID, was=None, **kw):
        return self.b.ask(dict({"op": "radio-defaults", "profile": profile, "was": dict(WAS) if was is None else was}, **kw))

    def look(self):
        return self.b.ask({"op": "radio-get"})["defaults"]

    def nothing_done(self, text=CONF5):
        self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([], text, WAS))

    # ---- what it does

    def test_looking_offers_them_and_changes_nothing(self):
        a = self.b.ask({"op": "radio-get"})
        self.assertEqual(a["radio"]["model"], radio.MODEL)
        self.assertEqual(a["defaults"], {"id": ID, "model": radio.MODEL, "input": {"key": "ti_input", "value": 47, "db": 23.5},
                                         "output": OUT, "applied": False, "why": ""})
        self.assertEqual({k: a["audio"]["output"][k] for k in ("key", "value", "min", "max", "db", "db_step")},
                         {"key": "ti_lo_gain", "value": 9, "min": 0, "max": 18, "db": 3.0, "db_step": 1.0}, "the slider: the line-out driver")
        self.nothing_done()

    def test_restore_requires_matching_board_profile(self):
        self.hot.board = "vhf"
        d = self.look()
        self.assertEqual((d["model"], d["id"]), ("RF.Guru Hotspot VHF 5th gen", VHF_ID))
        self.assertEqual(d["input"], {"key": "ti_input", "value": 57, "db": 28.5})
        self.assertEqual(d["output"], {"key": "ti_lo_gain", "value": 7, "db": 1.0})
        self.assertEqual(self.restore(ID)["error"], radio.STALE)
        self.hot.board = "uhf"
        self.assertEqual(self.restore(d["id"])["error"], radio.STALE)
        self.nothing_done()
        self.hot.board = "vhf"
        self.assertTrue(self.restore(d["id"])["changed"])
        self.assertEqual(self.hot.asked(), ["levels 57 7 tlv320aic3204"])
        self.assertEqual(without(self.read(), *VHF_LINES), CONF5)
        self.assertTrue(self.look()["applied"])

    def test_restored_read_back_and_kept(self):
        a = self.restore()
        self.assertEqual(a, {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47, "db": 23.5}, "output": OUT})
        self.assertEqual(self.hot.asked(), [LEVELS], "both at once, in one word to the program")
        self.assertEqual(self.hot.levels, {"input": 47, "output": 6})
        new = self.read()
        old_lines, new_lines = test_radio.lines_changed(CONF5, new)
        self.assertEqual((old_lines, sorted(new_lines)), ([], LINES))
        self.assertEqual(without(new, *LINES), CONF5, "every other byte as it was")
        sect = new[new.index("[audio]"):new.index("[radio.main]")]
        for line in LINES:
            self.assertIn(line, sect)
        self.assertIn("radio: the radio defaults of %s were restored: receive +23.5 dB (ti_input 20 -> 47), transmit 0.0 dB (ti_lo_gain 9 -> 6), "
                      "the converter at -1.0 dB (ti_output = 125)" % radio.MODEL, self.b.logs)
        d = self.look()
        self.assertEqual((d["applied"], d["why"]), (True, ""))
        self.assertEqual(self.b.events("start smartspotd.service") + self.b.events("restart smartspotd.service"), [], "no start, no restart")

    def test_the_same_again_sets_nothing_and_writes_nothing(self):
        self.assertTrue(self.restore()["changed"])
        before, when = self.read(), os.stat(self.path).st_mtime_ns
        n = len(self.hot.asked())
        for was in (None, {"input": 47, "output": 6}):              # a second click, a page from before the first, a page from after
            a = self.restore(was=was)
            self.assertEqual(a, {"ok": True, "changed": False, "input": {"key": "ti_input", "value": 47, "db": 23.5}, "output": OUT})
        self.assertEqual((len(self.hot.asked()), self.read(), os.stat(self.path).st_mtime_ns), (n, before, when))

    def test_what_the_codec_has_already_is_only_written_down(self):
        """The codec has the two (somebody set them by hand) but the file does not: the next start would not have them."""
        self.hot.levels = {"input": 47, "output": 6}
        a = self.restore(was={"input": 47, "output": 6})
        self.assertEqual((a["ok"], a["changed"]), (True, True))
        self.assertEqual(self.hot.asked(), [LEVELS], "the program is told, so that what it runs on is what the file says")
        self.assertEqual(sorted(test_radio.lines_changed(CONF5, self.read())[1]), LINES)

    def test_only_these_lines_whatever_the_file_has(self):
        text = CONF5.replace("[audio]\n", "[audio]\nti_input = 20      # by hand\n; ti_output = 90\nti_output = 104\n# ti_lo_gain = 2\nti_lo_gain = 9    # louder\n")
        self.write(text)
        self.assertTrue(self.restore()["ok"])
        self.assertEqual(test_radio.lines_changed(text, self.read()), (["ti_input = 20      # by hand", "ti_output = 104", "ti_lo_gain = 9    # louder"],
                                                                       ["ti_input = 47      # by hand", "ti_output = 125", "ti_lo_gain = 6    # louder"]))
        self.assertIn("; ti_output = 90", self.read())
        self.assertIn("# ti_lo_gain = 2", self.read())

    def test_nothing_else_of_the_radio(self):
        self.assertTrue(self.restore()["ok"])
        self.assertEqual((self.hot.ch, self.hot.sq, self.hot.band, self.hot.smeter["profile"], self.hot.parrot, self.hot.testing, self.hot.keyed),
                         ([434925000, 434925000, 0, 8], 8, "auto", "dummy", False, "", 0))
        for word in ("channel", "squelch", "level ", "smeter", "parrot", "test-", "cal-", "listen"):
            self.assertFalse([x for x in self.hot.asked() if x.startswith(word)], word)

    def test_the_other_controls_are_as_they_were(self):
        self.assertEqual(self.b.ask({"op": "radio-level", "which": "input", "value": 30}), {"ok": True, "changed": True, "value": 30})
        self.assertEqual(self.b.ask({"op": "radio-level", "which": "output", "value": 11}), {"ok": True, "changed": True, "value": 11})
        self.assertEqual(self.hot.asked(), ["level input 30", "level output 11"])
        self.assertEqual(sorted(test_radio.lines_changed(CONF5, self.read())[1]), ["ti_input = 30", "ti_lo_gain = 11"])
        for value in (19, 125, 139):                    # a step of the converter, or past +12 dB
            self.assertEqual(self.b.ask({"op": "radio-level", "which": "output", "value": value}), {"ok": False, "error": "The level goes from 0 to 18"})
        self.assertEqual(self.hot.asked(), ["level input 30", "level output 11"])
        self.assertEqual(self.b.ask({"op": "radio-squelch", "level": 5, "was": 8})["squelch"], 5)

    # ---- what it does not do

    def test_a_page_that_shows_other_levels_or_another_profile_sets_nothing(self):
        for was, profile in (({"input": 21, "output": 9}, ID), ({"input": 20, "output": 10}, ID),
                             (WAS, "rf-guru-hotspot-uhf-5th-gen:ti_input=47,ti_output=125"),       # before the line-out driver was the transmit level
                             (WAS, "rf-guru-hotspot-uhf-5th-gen:ti_input=33,ti_output=125"),       # before software emphasis
                             (WAS, "rf-guru-hotspot-uhf-5th-gen:ti_input=33,ti_output=126"),       # the -0.5 dB of before 2026-12-20
                             (WAS, "rf-guru-hotspot-uhf-5th-gen:ti_input=47,ti_output=125,ti_lo_gain=18"), (WAS, "rf-guru-hotspot-uhf-5th-gen"), (WAS, "")):
            a = self.restore(profile=profile, was=was)
            self.assertEqual(a["ok"], False, (was, profile))
            self.assertIn("the page shows them again", a["error"])
        self.nothing_done()

    def test_bad_requests_are_not_passed_on(self):
        for req in ({"profile": 1}, {"profile": None}, {"profile": [ID]}, {"was": None}, {"was": [20, 9]}, {"was": {"input": 20}},
                    {"was": {"input": 20, "output": 9, "squelch": 8}}, {"was": {"input": "20", "output": 9}}, {"was": {"input": True, "output": 9}},
                    {"was": {"input": 20.0, "output": 9}}, {"was": {"input": -1, "output": 9}}, {"was": {"input": 20, "output": 256}},
                    {"profile": ID + "\nlevels 80 18 tlv320aic3204"}):
            a = self.b.ask(dict({"op": "radio-defaults", "profile": ID, "was": dict(WAS)}, **req))
            self.assertEqual(a, {"ok": False, "error": "Bad request"}, req)
        for req in ({"op": "radio-defaults"}, {"op": "radio-defaults", "profile": ID}, {"op": "radio-defaults", "was": WAS}):
            self.assertEqual(self.b.ask(req)["ok"], False, req)
        self.nothing_done()

    def test_the_client_says_no_level_of_its_own(self):
        """Whatever a request says of levels or hardware beside what the page showed, the unit's own look decides."""
        for extra in ({"input": 80}, {"output": 18}, {"levels": [80, 18]}, {"model": radio.MODEL}, {"codec": "tlv320aic3204"}, {"firmware": "SA818S_V1.2"}):
            self.assertEqual(self.restore(**extra), {"ok": False, "error": "Bad request"}, extra)
        self.nothing_done()
        self.hot.fw = "SA818PRO_V1.1"
        a = self.b.ask({"op": "radio-defaults", "profile": ID, "was": dict(WAS)})
        self.assertEqual((a["ok"], a["error"]), (False, radio.NO_MODEL))
        self.nothing_done()

    def test_not_on_other_hardware(self):
        for kw in ({"fw": "SA818S_V1.3"}, {"fw": "SA818S_V1.2X"}, {"whole": False}, {"whole": None}, {"board": "none"}, {"board": "vhf", "whole": False},
                   {"codec": "wm8960"}, {"before": True}):
            with self.subTest(**kw):
                saved = {k: getattr(self.hot, k) for k in kw}
                for k, v in kw.items():
                    setattr(self.hot, k, v)
                self.assertEqual(self.look()["why"], radio.NO_MODEL)
                a = self.restore()
                self.assertEqual((a["ok"], a["error"]), (False, radio.NO_MODEL))
                self.nothing_done()
                for k, v in saved.items():
                    setattr(self.hot, k, v)

    def test_not_by_a_band_chosen_by_hand(self):
        self.hot.board = "none"
        self.assertTrue(self.b.ask({"op": "radio-channel", "rx": "434.9250", "tx": "434.9250", "wide": False, "tone": "88.5", "band": "uhf"})["ok"])
        r = self.b.ask({"op": "radio-get"})
        self.assertEqual((r["radio"]["band"], r["radio"]["band_from"], r["radio"]["model"], r["defaults"]["why"]), ("uhf", "manual", "", radio.NO_MODEL))
        conf = self.read()
        self.hot.lines.clear()
        a = self.restore()
        self.assertEqual((a["ok"], a["error"]), (False, radio.NO_MODEL))
        self.nothing_done(conf)

    def test_a_hotspot_program_that_does_not_say_it_can_fails_closed(self):
        self.hot.both = False
        self.assertEqual(self.look()["why"], radio.OLD)
        a = self.restore()
        self.assertEqual((a["ok"], a["error"]), (False, radio.OLD))
        self.nothing_done()

    def test_a_hotspot_program_from_before_is_never_given_a_step_of_the_line_out_driver(self):
        """The unit was brought up to date and the hotspot program that runs is the old one still: what it calls the output level is the
        digital volume of the converter. 6 would be -60.5 dB there: it is told nothing, neither by the button nor by the slider."""
        self.hot.digital, self.hot.levels = True, {"input": 20, "output": 125}
        a = self.b.ask({"op": "radio-get"})
        self.assertEqual((a["defaults"]["why"], a["defaults"]["applied"], a["audio"]["output"]), (radio.OLD, False, None))
        self.assertEqual(self.restore(was={"input": 20, "output": 125}), {"ok": False, "error": radio.OLD})
        for value in (6, 18, 125, 126):
            self.assertEqual(self.b.ask({"op": "radio-level", "which": "output", "value": value}), {"ok": False, "error": radio.OLD}, value)
        self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([], CONF5, {"input": 20, "output": 125}))

    def test_a_hotspot_program_that_says_it_can_and_does_not_know_the_word(self):
        self.hot.say["levels"] = {"ok": False, "error": "Bad request"}
        a = self.restore()
        self.assertEqual((a["ok"], a["error"]), (False, radio.OLD))
        self.assertEqual((self.hot.asked(), self.read()), ([LEVELS], CONF5))

    def test_an_answer_without_what_the_codec_read_back_is_none(self):
        for proof in ({"ok": True, "changed": True}, {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47}},
                      {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47}, "output": {"key": "ti_lo_gain", "value": 5}},
                      {"ok": True, "changed": True, "input": {"key": "ti_lo_gain", "value": 47}, "output": {"key": "ti_input", "value": 6}},
                      {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47}, "output": {"key": "ti_output", "value": 6}},
                      {"ok": True, "changed": True, "input": {"key": "ti_input", "value": "47"}, "output": {"key": "ti_lo_gain", "value": 6}}):
            with self.subTest(proof=proof):
                self.hot.lines.clear()
                self.hot.say["levels"] = [proof, None]          # the first is that answer; the second, to give back, the stand-in's own
                a = self.restore()
                self.assertEqual(a["ok"], False)
                self.assertIn("did not say what the codec has", a["error"])
                self.assertIn("The radio has again what it had", a["error"])
                self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([LEVELS, BACK], CONF5, WAS))
        self.hot.say.pop("levels")

    def test_the_ceiling_of_before_keeps_nothing_from_being_restored(self):
        """[audio] ti_output_max, whatever it says, and a card that does not say what its steps are: its line-out driver goes up to 0 dB."""
        was = {"input": 20, "output": 3}
        for text, top in ((test_radio.CONF, 18), (CONF5.replace("ti_output_max = 139", "ti_output_max = 104"), 18), (CONF5, 6)):
            with self.subTest(top=top):
                self.write(text)
                self.hot.top, self.hot.levels = top, dict(was)
                self.hot.lines.clear()
                self.assertEqual(self.look()["why"], "")
                a = self.restore(was=was)
                self.assertEqual((a["ok"], a["changed"], a["output"]), (True, True, OUT))
                self.assertEqual((self.hot.asked(), self.hot.levels), ([LEVELS], {"input": 47, "output": 6}))
                self.assertEqual(without(self.read(), *LINES), text, "that line is as it was, and so is the rest")

    def test_a_volume_of_the_converter_that_nobody_follows_is_put_right_in_the_file(self):
        """The +6 dB that somebody once chose on the page of before: the program runs at 125 all the same, and the file says so again."""
        for had in ("139", "104", "126"):
            with self.subTest(had=had):
                text = CONF5.replace("[audio]\n", "[audio]\nti_input = 47\nti_output = %s\n" % had)
                self.write(text)
                self.hot.levels = {"input": 47, "output": 6}
                self.hot.lines.clear()
                self.assertEqual((self.look()["applied"], self.look()["why"]), (False, ""))
                self.assertTrue(self.restore(was={"input": 47, "output": 6})["changed"])
                self.assertEqual(test_radio.lines_changed(text, self.read()), (["ti_output = " + had], ["ti_lo_gain = 6", "ti_output = 125"]))
                self.assertEqual((self.hot.asked(), self.look()["applied"]), ([LEVELS], True))

    def test_refused_by_the_program_that_has_the_radio(self):
        for why in ("The hotspot is transmitting: try again when it has stopped", "The output test is on: stop it first",
                    "The receive level is being calibrated: wait until that is done, or cancel it",
                    "The input level is being tuned (#09#): try again when that is done",
                    "The radio module is being set to another channel: try again in a moment"):
            self.hot.refuse = why
            a = self.restore()
            self.assertEqual((a["ok"], a["error"]), (False, why))
            self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([LEVELS], CONF5, WAS))
            self.hot.lines.clear()
        self.hot.refuse = ""
        self.assertTrue(self.restore()["ok"])

    def test_not_while_a_calibration_or_a_test_tone_is_on(self):
        good = self.hot.answer(["get"])
        for get in (dict(good, cal={"on": True, "stuck": False}), dict(good, cal={"on": True, "stuck": True}),
                    dict(good, test=dict(good["test"], mode="one", left_ms=290000)), dict(good, test=dict(good["test"], mode="two", left_ms=1000))):
            self.hot.say["get"] = get
            a = self.restore()
            self.assertEqual(a["ok"], False)
            self.assertRegex(a["error"], "calibrat|output test")
            self.nothing_done()
        self.hot.say.pop("get")

    def test_a_codec_that_does_not_take_one_of_the_two(self):
        for fail in ("input", "output"):
            self.hot.fail = fail
            a = self.restore()
            self.assertEqual(a["ok"], False)
            self.assertIn("both levels are what they were", a["error"])
            self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([LEVELS], CONF5, WAS))
            self.hot.lines.clear()

    def test_when_it_cannot_be_written_the_radio_gets_back_what_it_had(self):
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn("No space left on device", a["error"])
        self.assertIn("The radio has again what it had", a["error"])
        self.assertEqual((self.hot.asked(), self.hot.levels), ([LEVELS, BACK], WAS))
        self.assertEqual(self.read(), CONF5, "every byte as it was")

    def test_when_neither_can_be_written_nor_given_back_it_says_so(self):
        for back in ({"ok": False, "error": "The hotspot is transmitting: try again when it has stopped"}, "", {"ok": True, "changed": True},
                     {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47}, "output": {"key": "ti_lo_gain", "value": 6}}):
            with self.subTest(back=back):
                self.hot.levels = dict(WAS)
                self.hot.lines.clear()
                self.hot.say["levels"] = [None, back]
                with mock.patch.object(radio.links, "put", side_effect=OSError(5, "Input/output error")):
                    a = self.restore()
                self.assertEqual(a["ok"], False)
                self.assertIn("Input/output error", a["error"])
                self.assertIn("could not be given back", a["error"])
                self.assertIn("until the next start", a["error"])
                self.assertEqual(self.read(), CONF5)
        self.hot.say.pop("levels")

    def test_a_file_that_somebody_changed_meanwhile_is_not_written_over(self):
        hand = CONF5.replace("roger_beep    = on", "roger_beep    = off")

        def meanwhile(_w):
            self.write(hand)
        self.hot.on_levels = meanwhile
        a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn("changed meanwhile", a["error"])
        self.assertIn("The radio has again what it had", a["error"])
        self.assertEqual((self.read(), self.hot.levels), (hand, WAS))

    WRONG = CONF5.replace("[audio]\n", "[audio]\nti_input = 34\nti_output = 125\nti_lo_gain = 6\n")     # not what was written

    def test_a_file_that_does_not_read_back_as_written_is_no_success(self):
        """What the hotspot program would start with is not what was written: the radio goes back, and so do the lines."""
        real, wrote = radio.links.put, []

        def first_wrong(env, path, new):
            wrote.append(new)
            real(env, path, self.WRONG if len(wrote) == 1 else new)
        with mock.patch.object(radio.links, "put", side_effect=first_wrong):
            a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn("does not read back", a["error"])
        self.assertIn("The radio has again what it had", a["error"])
        self.assertIn("as they were", a["error"])
        self.assertEqual((self.hot.asked(), self.hot.levels), ([LEVELS, BACK], WAS))
        self.assertEqual((len(wrote), self.read()), (2, CONF5), "the lines as they were, and every other byte")

    def test_a_file_that_cannot_be_given_back_either_says_so(self):
        real = radio.links.put
        with mock.patch.object(radio.links, "put", side_effect=lambda env, path, _new: real(env, path, self.WRONG)):
            a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn("does not read back", a["error"])
        self.assertIn("could not be given back: look at ti_input, ti_output and ti_lo_gain there", a["error"])
        self.assertEqual(self.hot.levels, WAS, "the radio has again what it had")

    def test_an_answer_that_does_not_come_is_taken_back(self):
        """The program may have set the two and its answer was lost: they are given back, as with every other failure."""
        self.hot.say["levels"] = ["", None]             # no answer that can be read; then, to give back, the stand-in's own
        a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn(radio.AWAY, a["error"])
        self.assertIn("The radio has again what it had", a["error"])
        self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([LEVELS, BACK], CONF5, WAS))
        self.hot.say["levels"] = ["", ""]               # nor one to the giving back: whether it took them is not known
        self.hot.lines.clear()
        a = self.restore()
        self.assertEqual(a["ok"], False)
        self.assertIn("Whether it took the two levels is not known", a["error"])
        self.assertIn("the configuration was not changed", a["error"])
        self.assertEqual((self.hot.asked(), self.read()), ([LEVELS, BACK], CONF5))
        self.hot.say.pop("levels")

    def test_a_save_of_the_links_on_its_way_can_still_be_taken_back_and_the_defaults_stay(self):
        ap = self.b.c.links
        old = self.read()
        new = old.replace("callsign      = ON0TST-HS", "callsign      = ON0TST-HS\nsysop         = Another")
        rec = {"id": "word-of-that-save", "sum": apply._sum(new), "phase": "saved", "starts": 0}    # pylint: disable=protected-access
        radio.links.put(self.b.env, self.path, new)
        apply.write_file(ap.kept, old, 0o600)
        ap._mark(rec["id"])                                                                         # pylint: disable=protected-access
        self.b.c.state.set("links", rec)
        self.assertTrue(self.restore()["ok"])
        rec = self.b.c.state.get("links")
        self.assertEqual((rec["id"], rec["phase"], rec["sum"]), ("word-of-that-save", "saved", apply._sum(self.read())))   # pylint: disable=protected-access
        with open(ap.kept, encoding="utf-8") as f:
            kept = f.read()
        for text in (self.read(), kept):
            for line in LINES:
                self.assertIn("\n%s\n" % line, text)
        self.assertNotIn("Another", kept)


FIRST = "/etc/smartspot-setup/radio-levels-new"
NEW = {"input": 33, "output": 6}                    # a start with no level in the file: ti-audio's +16.5 dB in, the line-out driver at 0 dB


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class NewCard(unittest.TestCase):
    """A card fresh from the image: the first start on the hardware of the defaults has them without anybody pressing a
    button, and nothing else ever does that. What the hotspot program was told and what the file has is looked at."""

    def setUp(self):
        self.card()

    def card(self, text=CONF5, note=True, up=True, **hot):
        """A unit with that configuration, started; up: the hotspot program and its radio answer already."""
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.path = card5(self, self.b, text)
        self.hot.levels = dict(NEW)
        for k, v in hot.items():
            self.assertTrue(hasattr(self.hot, k), k)
            setattr(self.hot, k, v)
        self.note = self.b.dir + FIRST
        if note:
            with open(self.note, "w", encoding="ascii") as f:
                f.write("As the image made it\n")
        self.sock = self.b.env.p(radio.SOCKET)
        if not up:
            os.rename(self.sock, self.sock + ".later")
        self.b.boot()

    def answers(self):
        os.rename(self.sock + ".later", self.sock)

    def read(self):
        with open(self.path, encoding="utf-8", newline="") as f:
            return f.read()

    def has_them(self, text=CONF5):
        self.assertEqual(self.hot.levels, {"input": 47, "output": 6}, "the codec")
        self.assertEqual(sorted(test_radio.lines_changed(text, self.read())[1]), LINES, "the next start")
        self.assertEqual(test_radio.lines_changed(text, self.read())[0], [], "nothing else of the file")
        self.assertFalse(os.path.exists(self.note), "it was the first and the only time")

    def left_alone(self, text=CONF5, levels=None, note=True):
        self.assertEqual((self.hot.asked(), self.read(), self.hot.levels), ([], text, levels or NEW))
        self.assertEqual(os.path.exists(self.note), note)

    def test_the_first_start_sets_and_keeps_them(self):
        self.b.run(15)
        self.has_them()
        self.assertEqual(self.hot.asked(), [LEVELS], "both in one word, once")
        self.assertIn("radio: the radio defaults of %s were set on this new card: receive +23.5 dB (ti_input 33 -> 47), transmit 0.0 dB "
                      "(ti_lo_gain 6 -> 6), the converter at -1.0 dB (ti_output = 125)" % radio.MODEL, self.b.logs)
        a = self.b.ask({"op": "radio-get"})
        self.assertEqual((a["defaults"]["applied"], a["defaults"]["why"]), (True, ""), "the Radio tab says so")
        self.assertEqual((a["audio"]["input"]["value"], a["audio"]["output"]["value"]), (47, 6))
        self.assertEqual(self.b.events("start smartspotd.service") + self.b.events("restart smartspotd.service"), [])

    def test_vhf_board_fresh_and_saved(self):
        self.card(board="vhf")
        self.b.run(15)
        self.assertEqual(self.hot.asked(), ["levels 57 7 tlv320aic3204"])
        self.assertEqual(without(self.read(), *VHF_LINES), CONF5)
        self.assertFalse(os.path.exists(self.note))
        for line in ("ti_input = 20", "ti_output = 125", "ti_lo_gain = 6"):
            text = CONF5.replace("[audio]", "[audio]\n" + line)
            self.card(text, board="vhf")
            self.b.run(120)
            self.left_alone(text, note=False)

    def test_after_that_it_is_the_owners(self):
        self.b.run(15)
        self.assertTrue(self.b.ask({"op": "radio-level", "which": "output", "value": 4})["ok"])
        kept, n = self.read(), len(self.hot.asked())
        self.b.boot()                                               # the unit starts again
        self.b.run(200)
        self.assertEqual((self.read(), len(self.hot.asked()), self.hot.levels["output"]), (kept, n, 4))
        with open(self.path, "w", encoding="utf-8") as f:           # even when somebody takes the lines out by hand
            f.write(CONF5)
        self.b.boot()
        self.b.run(200)
        self.assertEqual((self.read(), len(self.hot.asked())), (CONF5, n))

    def test_a_level_in_the_file_is_left_alone_and_so_is_the_other(self):
        for lines in ("ti_input = 20\n", "ti_output = 104\n", "ti_input = 33\nti_output = 104\n", "ti_output =\n",
                      "ti_input = 40\nti_output = 125\n", "ti_input = 33\nti_output = 125\n", "ti_lo_gain = 6\n", "ti_lo_gain = 9\n", "ti_lo_gain =\n"):
            with self.subTest(lines=lines):
                text = CONF5.replace("[audio]\n", "[audio]\n" + lines)
                self.card(text)
                self.b.run(120)
                self.left_alone(text, note=False)
        text = CONF5.replace("[audio]\n", "[audio]\n# ti_output = 104\n#ti_lo_gain = 9\n").replace("[node]\n", "[node]\nti_output = 104\nti_lo_gain = 9\n")
        self.card(text)
        self.b.run(15)
        self.has_them(text)

    def test_a_card_that_does_not_say_it_is_new(self):
        """A unit brought up to date in place has run on what it has: its levels are not touched."""
        self.card(note=False)
        self.b.run(200)
        self.left_alone(note=False)
        os.symlink("/etc/hostname", self.note)
        self.b.boot()
        self.b.run(200)
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF5), "nor is that a note")

    def test_no_other_hardware_and_nothing_that_is_not_known_for_sure(self):
        wrong = [{"fw": "SA818S_V1.3"}, {"fw": "SA818_V1.2"}, {"fw": ""}, {"whole": False}, {"board": "none"}, {"board": "vhf", "whole": False},
                 {"codec": "wm8960"}, {"codec": "unknown"}, {"both": False}, {"digital": True}, {"top": 5}]
        for kw in wrong:
            with self.subTest(**kw):
                self.card(**kw)
                self.b.run(300)
                self.left_alone()
                self.assertEqual(len([x for x in self.b.logs if "are not set (yet)" in x]), 1, "said once, not at every try")
        low = CONF5.replace("ti_output_max = 139", "ti_output_max = 104")
        self.card(low)
        self.b.run(15)
        self.has_them(low)                                      # the ceiling of before keeps nothing from it

    def test_what_is_found_out_later_counts_then(self):
        """The hotspot program and its module take their time, and say what they are only then."""
        self.card(up=False, fw="", whole=False)
        self.b.run(60)
        self.left_alone()
        self.answers()
        self.b.run(60)
        self.left_alone()
        self.hot.fw, self.hot.whole = "SA818S_V1.2", True
        self.b.run(15)
        self.has_them()

    def test_after_many_tries_it_asks_less_often_and_still_does_it(self):
        self.card(refuse="The hotspot transmits: wait until it is done")
        self.b.run(900)
        self.assertLessEqual(len(self.hot.asked()), 45)
        self.hot.refuse = ""
        self.b.run(65)
        self.has_them()

    def test_a_try_that_fails_changes_nothing_and_is_made_again(self):
        for kw in ({"refuse": "The hotspot transmits"}, {"fail": "output"}, {"fail": "input"}):
            with self.subTest(**kw):
                self.card(**kw)
                self.b.run(25)
                self.assertEqual((self.read(), self.hot.levels, os.path.exists(self.note)), (CONF5, NEW, True))
                for k in kw:
                    setattr(self.hot, k, "")
                self.b.boot()                                       # also when the unit was started again in between
                self.b.run(15)
                self.has_them()

    def test_a_file_that_cannot_be_written(self):
        self.card(up=False)
        self.answers()
        with mock.patch.object(apply.Apply, "keep", side_effect=OSError(28, "No space left on device")):
            self.b.run(25)
            self.assertIn(LEVELS, self.hot.asked())
            self.assertEqual((self.read(), self.hot.levels, os.path.exists(self.note)), (CONF5, NEW, True), "the codec has again what it had")
        self.b.run(15)
        self.has_them()

    def test_the_power_goes_between_the_file_and_the_note(self):
        self.card(up=False)
        self.answers()
        with mock.patch.object(radio, "first_over", side_effect=OSError(5, "Input/output error")):
            self.b.run(15)
        self.assertTrue(os.path.exists(self.note))
        kept, n = self.read(), len(self.hot.asked())
        self.b.boot()
        self.b.run(30)
        self.assertEqual((self.read(), len(self.hot.asked()), os.path.exists(self.note)), (kept, n, False))

    def test_somebody_who_was_first_has_the_word(self):
        """A level chosen on the Radio tab before, also the one the codec had: nothing is set over it."""
        for value, kept in ((9, True), (6, False)):
            with self.subTest(value=value):
                self.card(up=False)
                self.b.run(20)
                self.answers()
                self.assertTrue(self.b.ask({"op": "radio-level", "which": "output", "value": value})["ok"])
                self.b.run(120)
                self.assertEqual((self.hot.levels, os.path.exists(self.note)), ({"input": 33, "output": value}, False))
                self.assertEqual("ti_lo_gain = 9" in self.read(), kept)

    def test_a_line_that_comes_at_the_last_moment(self):
        """Between the look and the setting somebody writes a level by hand: that one stays."""
        real = radio._defaults                                                                  # pylint: disable=protected-access
        for line in ("ti_output = 80\n", "ti_lo_gain = 2\n"):
            with self.subTest(line=line):
                text = CONF5.replace("[audio]\n", "[audio]\n" + line)
                self.card(up=False)

                def look(a, t, text=text):
                    with open(self.path, "w", encoding="utf-8") as f:
                        f.write(text)
                    return real(a, t)
                self.answers()
                with mock.patch.object(radio, "_defaults", look):
                    self.b.run(15)
                self.b.run(60)
                self.assertEqual((self.read(), self.hot.levels, os.path.exists(self.note)), (text, NEW, False))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    RADIO = "/dashboard/radio"

    def card_unit(self):
        b = self.unit()
        card5(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        return b

    def read(self):
        with open(self.b.env.node_conf, encoding="utf-8") as f:
            return f.read()

    def get(self, cookie=None, **kw):
        status, _, text = self.http("GET", self.RADIO, cookie=cookie, **kw)
        return status, (json.loads(text) if text.startswith("{") else text)

    def post(self, cookie, op, data, token=None, **kw):
        if token is None:
            token = self.get(cookie)[1]["token"]
        status, _, text = self.http("POST", self.RADIO, {"token": token, "op": op, "data": json.dumps(data)}, cookie=cookie, **kw)
        return status, (json.loads(text) if text.startswith("{") else text)

    def test_signed_in(self):
        self.card_unit()
        cookie = self.sign_in()
        status, got = self.get(cookie)
        self.assertEqual((status, got["defaults"]), (200, {"id": ID, "model": radio.MODEL, "input": {"key": "ti_input", "value": 47, "db": 23.5},
                                                           "output": OUT, "applied": False, "why": ""}))
        self.assertEqual(self.hot.asked(), [], "looking sets nothing")
        self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": WAS}),
                         (200, {"ok": True, "changed": True, "input": {"key": "ti_input", "value": 47, "db": 23.5}, "output": OUT}))
        self.assertEqual(sorted(test_radio.lines_changed(self.conf, self.read())[1]), LINES)
        self.assertEqual(self.get(cookie)[1]["defaults"]["applied"], True)
        self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": {"input": 47, "output": 6}})[1]["changed"], False)
        self.assertEqual(self.hot.asked(), [LEVELS])
        self.assertEqual((self.backend.cmds, self.backend.passed_on()), ([], []), "nothing of it goes to the control port")

    def test_the_slider_sets_and_keeps_the_line_out_driver(self):
        """The one way from the page to the transmit level of the TI codec: what is posted is a step of the line-out driver, and it is that
        key which is kept. There is no way to the volume of the converter, by its number, its name or its key."""
        self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.post(cookie, "level", {"which": "output", "value": 7}), (200, {"ok": True, "changed": True, "value": 7}))
        self.assertEqual((self.hot.asked(), test_radio.lines_changed(self.conf, self.read())), (["level output 7"], ([], ["ti_lo_gain = 7"])))
        out = self.get(cookie)[1]["audio"]["output"]
        self.assertEqual((out["key"], out["value"], out["min"], out["max"], out["db"], out["db_step"]), ("ti_lo_gain", 7, 0, 18, 1.0, 1.0), "read back from the program")
        kept = self.read()
        for d in ({"which": "output", "value": 19}, {"which": "output", "value": 127}, {"which": "output", "value": 139}, {"which": "converter", "value": 125},
                  {"which": "ti_output", "value": 18}, {"which": "output", "value": 7, "key": "ti_output"}, {"which": "output", "value": 18, "ti_output": 139}):
            status, a = self.post(cookie, "level", d)
            self.assertEqual((status, a["ok"]), (400, False), d)
        self.assertEqual((self.hot.asked(), self.read()), (["level output 7"], kept))

    def test_who_is_not_signed_in_gets_none_of_it(self):
        self.card_unit()
        for cookie in (None, "smartspot_setup=" + "A" * 32):
            self.assertEqual(self.get(cookie), (401, ""))
            for token in ("x" * 32, self.token()):
                self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": WAS}, token)[0], 403)
        self.assertEqual((self.hot.lines, self.read()), ([], self.conf))
        self.assertNotIn("defaults", self.http("GET", "/dashboard/monitor")[2])

    def test_another_site_an_old_token_or_another_name(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        n = len(self.hot.lines)
        for kw in ({"headers": (("Origin", "http://evil.example"),)}, {"headers": (("Origin", "null"),)}, {"headers": (("Sec-Fetch-Site", "cross-site"),)},
                   {"headers": (("Sec-Fetch-Site", "same-site"),)}, {"host": "evil.example"}):
            self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": WAS}, token, **kw)[0], 403, kw)
        for bad in ("", "x" * 32, token[:-1]):
            self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": WAS}, bad)[0], 403)
        self.assertEqual((self.hot.lines[n:], self.read()), ([], self.conf))

    def test_only_what_the_tab_sends(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        for op, d in (("defaults", {}), ("defaults", {"profile": ID}), ("defaults", {"was": WAS}), ("defaults", {"profile": ID, "was": WAS, "input": 47}),
                      ("defaults", {"profile": ID, "was": WAS, "output": 6}), ("defaults", {"profile": ID, "was": WAS, "op": "callsign"}),
                      ("defaults", [ID, WAS]), ("defaults", "x"), ("default", {"profile": ID, "was": WAS}), ("restore", {"profile": ID, "was": WAS}),
                      ("defaults", {"profile": ID, "was": {"input": 20}}), ("defaults", {"profile": 7, "was": WAS})):
            status, a = self.post(cookie, op, d, token)
            self.assertEqual((status, a["ok"]), (400, False), (op, d))
        self.assertEqual((self.hot.asked(), self.read()), ([], self.conf))

    def test_one_at_a_time(self):
        """Two clicks at once, from two pages or one: the first restores, the second is told that it is under way."""
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.hot.slow["levels"] = 1.5
        port = self.unit.port(ETH)
        got = []

        def click():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            body = urllib.parse.urlencode({"token": token, "op": "defaults", "data": json.dumps({"profile": ID, "was": WAS})}).encode()
            conn.request("POST", self.RADIO, body, {"Host": "smartspot.local", "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
            r = conn.getresponse()
            got.append((r.status, json.loads(r.read().decode())))
            conn.close()
        first = threading.Thread(target=click)
        first.start()
        time.sleep(0.4)
        click()
        first.join(10)
        self.assertEqual(sorted(s for s, _ in got), [200, 409])
        late = [a for s, a in got if s == 409][0]
        self.assertEqual(late["ok"], False)
        self.assertIn("under way", late["error"])
        self.assertEqual(self.hot.asked(), [LEVELS], "one of them reached the radio")
        self.hot.slow.pop("levels")
        self.assertEqual(self.post(cookie, "defaults", {"profile": ID, "was": {"input": 47, "output": 6}})[1]["changed"], False, "and the next one may")

    def test_the_setup_network_has_none_of_it(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card5(self, b)
        token = self.token(address="ap")
        self.assertEqual(self.http("GET", self.RADIO, address="ap")[0], 302)
        status = self.http("POST", self.RADIO, {"token": token, "op": "defaults", "data": json.dumps({"profile": ID, "was": WAS})}, address="ap")[0]
        self.assertIn(status, (403, 404))
        self.assertEqual(self.hot.lines, [])


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Page(unittest.TestCase):
    """The page itself, as it is in the repository (what it does: tests/web/defaults_test.js, and the browser)."""

    def setUp(self):
        web = {}
        for name in ("index.html", "app.js", "style.css"):
            with open(os.path.join(test_dash.SOURCE_WEB, name), encoding="utf-8") as f:
                web[name] = f.read()
        self.js, self.page, self.css = web["app.js"], web["index.html"], web["style.css"]
        self.card = self.page.split("<h2>Radio module</h2>", 1)[1].split("</section>", 1)[0]

    def test_in_the_radio_module_card_and_nowhere_else(self):
        self.assertRegex(self.card, r'<button class="go" id="btnDefaults" disabled[^>]*>Restore radio defaults</button>')
        self.assertEqual(self.page.count('id="btnDefaults"'), 1)
        self.assertEqual(self.page.count("Restore radio defaults"), self.card.count("Restore radio defaults"))
        ask = self.card.split('id="defAsk"', 1)[1]
        self.assertRegex(self.card, r'<div class="def-ask" id="defAsk" role="group" aria-labelledby="defAskHead" hidden>')
        self.assertIn('<button class="go" id="btnDefYes">Restore</button>', ask)
        self.assertIn('<button id="btnDefNo" type="button">Cancel</button>', ask)
        self.assertIn('id="defResult" role="status"', self.card)
        self.assertRegex(self.card, r"<dt>Hardware model</dt>\s*<dd id=\"radioModel\">Unknown")
        self.assertNotIn("RF.Guru Hotspot", self.js + self.page, "the page names no hardware of itself: the unit does (radio.py)")
        self.assertNotIn("squelch", self.card.lower())

    def test_one_way_to_it_behind_a_real_click_with_nothing_of_its_own(self):
        self.assertEqual(self.js.count("'defaults'"), 1)
        yes = self.js.split("$('btnDefYes').onclick", 1)[1].split("\n};\n", 1)[0]
        self.assertLess(yes.index("if (!e.isTrusted ||"), yes.index("'defaults'"))
        self.assertRegex(yes, r"radioPost\('defaults', \{ profile: [a-zA-Z.]+\.id, was: \{ input: [^,]+\.value, output: [^}]+\.value \} \}\)")
        for word in ("ti_input", "ti_output", "ti_lo_gain", "33", "47", "125", "126", "16.5", "23.5", "0.0 dB", "1.0 dB", "0.5 dB"):
            self.assertNotIn(word, yes, "the page sends a level or a profile of its own")
        guest = self.js.split("function guestStart()", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("$('page-radio').remove();", guest)
        self.assertNotIn("confirm(", self.js.split("/* ---- RADIO:", 1)[1].split("function loadConfig()", 1)[0], "a dialog of the browser")


if __name__ == "__main__":
    unittest.main(verbosity=2)
