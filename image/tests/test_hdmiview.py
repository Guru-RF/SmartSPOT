#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The screen on HDMI, the parts that only work things out: its keys
(hdmikeys.py), its grid of characters and what gets onto a console
(hdmiscreen.py), and its three pictures (hdmiview.py).

Nothing is started and nothing is opened here: this runs anywhere, on the
bench unit too. test_hdmi.py has the rest (when the keys are on, the commands,
the program as a whole).

What is asked:
  keys      what a console sends is the key that was pressed, and what is no
            key of this screen is nothing: a key with Ctrl or Alt, a function
            key, the rest of a sequence that was cut in two.
  console   what is drawn is what is on the console afterwards, written in
            one piece and only where it differs; a cell that is another
            program's is never written; the font fits the display.
  pictures  the rules of the dashboard page (tests/web/hdmi_rules.json, made
            from web/app.js by tests/web/hdmi_test.js) hold here word for
            word; every size of console can be drawn on; while the keys
            are off no Button is shown, and why they are off is said; the
            setup code is asked for nowhere.
  units     the three unit files give the program one console and nothing
            that root can do, and no login prompt is touched.
"""
import base64
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)                                            # python3 -I: say where the tests are
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))

import hdmifix                                                      # noqa: E402  pylint: disable=wrong-import-position
from hdmifix import Vt                                              # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import hdmiaccess, hdmigate, hdmikeys          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import hdmiscreen as hs                        # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import hdmiview as hv                          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.hdmikeys import ALT, ALTGR, CTRL, SHIFT, SHIFTL, Keys, Once   # noqa: E402  pylint: disable=wrong-import-position

SRC = os.path.dirname(os.path.dirname(HERE))
RULES = os.path.join(SRC, "tests", "web", "hdmi_rules.json")
UNITS = os.path.join(os.path.dirname(HERE), "systemd")
PKG = os.path.join(os.path.dirname(HERE), "setup", "smartspot_setup")


def source(name):
    with open(os.path.join(PKG, name), encoding="utf-8") as f:
        return f.read()


class TheKeys(unittest.TestCase):
    def keys(self, *chunks, gap=0.001, end=1.0):
        """What comes of these reads, one after the other, and of waiting afterwards."""
        k, t, out = Keys(), 100.0, []
        for chunk in chunks:
            out += k.feed(chunk, t)
            t += gap
        return out + k.poll(t + end)

    def test_the_keys_of_the_screen(self):
        self.assertEqual(self.keys(b"p"), [("char", "p")])
        self.assertEqual(self.keys(b"P"), [("char", "P")])
        self.assertEqual(self.keys(b" "), [("char", " ")])
        self.assertEqual(self.keys(b"\x1b[D"), [("left",)])
        self.assertEqual(self.keys(b"\x1b[C"), [("right",)])
        self.assertEqual(self.keys(b"\x1bOD"), [("left",)])
        self.assertEqual(self.keys(b"\x1bOC"), [("right",)])
        self.assertEqual(self.keys(b"\r"), [("enter",)])
        self.assertEqual(self.keys(b"\n"), [("enter",)])
        self.assertEqual(self.keys(b"\x7f"), [("backspace",)])
        self.assertEqual(self.keys("é€".encode()), [("char", "é"), ("char", "€")])
        self.assertEqual(self.keys(b"\xc3", b"\xa9"), [("char", "é")], "a character in two reads")

    def test_esc_is_a_key_when_nothing_follows(self):
        k = Keys()
        self.assertEqual(k.feed(b"\x1b", 10.0), [])
        self.assertTrue(k.waiting())
        self.assertEqual(k.poll(10.0 + hdmikeys.ESC_WAIT / 2), [])
        self.assertEqual(k.poll(10.0 + hdmikeys.ESC_WAIT * 2), [("esc",)])
        self.assertFalse(k.waiting())

    def test_what_is_no_key_of_this_screen(self):
        for data, why in ((b"\x1bp", "alt"), (b"\x1bP", "alt"), (b"\x1b ", "alt"), (b"\x1b\r", "alt"),       # Alt and a key
                          (b"\x10", "control"), (b"\x0c", "control"), (b"\t", "control"), (b"\x00", "control"),  # Ctrl and a letter, Tab
                          (b"\x1b[A", "function"), (b"\x1b[B", "function"), (b"\x1b[3~", "function"), (b"\x1b[[A", "function"),
                          (b"\x1b[15~", "function"), (b"\x1bOP", "function"),
                          (b"\x1b[1;5D", "modified"), (b"\x1b[1;2C", "modified"), (b"\x1b[1;3D", "modified")):
            with self.subTest(data=data):
                got = self.keys(data)
                self.assertEqual(got, [("ignored", why)])
        self.assertEqual(self.keys(b"\x1b\x1b"), [("ignored", "alt"), ("esc",)], "Alt and Esc: the second one is a key of its own")
        got = self.keys(b"\x1b[" + b"1;" * 12 + b"D")
        self.assertEqual(got[0], ("ignored", "sequence"), "a sequence longer than any key's is dropped")
        self.assertNotIn(("left",), got)
        self.assertGreater(len(got), 1, "and what came with it is not one key alone: hdmi.py does nothing with it")
        self.assertEqual(self.keys(b"\x1b[\x01D")[0], ("ignored", "sequence"), "a sequence with something in it that cannot be there")

    def test_a_sequence_in_two_reads_is_one_key(self):
        self.assertEqual(self.keys(b"\x1b", b"[D"), [("left",)])
        self.assertEqual(self.keys(b"\x1b[", b"C"), [("right",)])
        self.assertEqual(self.keys(b"\x1b[1;", b"5D"), [("ignored", "modified")])

    def test_what_follows_an_esc_that_was_given_up_counts_for_nothing(self):
        """The rest of a sequence that comes late would be read as keys: P, of ESC [ 1 ; 5 P."""
        k = Keys()
        self.assertEqual(k.feed(b"\x1b[1;5", 10.0), [])
        self.assertEqual(k.poll(10.2), [("ignored", "sequence")])
        self.assertTrue(k.quiet(10.25))
        self.assertEqual(k.feed(b"P", 10.25), [("char", "P")])     # it is told, and hdmi.py does nothing with it (quiet())
        self.assertFalse(k.quiet(10.2 + hdmikeys.ESC_QUIET + 0.01))
        k = Keys()
        k.feed(b"\x1b", 20.0)
        self.assertEqual(k.poll(20.1), [("esc",)])
        self.assertTrue(k.quiet(20.15), "after the Esc key too")
        k = Keys()
        self.assertEqual(k.feed(b"\x1b[D", 30.0), [("left",)])
        self.assertFalse(k.quiet(30.01), "a cursor key is a whole key: Space right after it counts")
        k = Keys()
        k.feed(b"\x1b[1;5", 40.0)
        self.assertEqual(k.feed(b"P", 40.5), [("ignored", "sequence"), ("char", "P")], "given up when the next read comes late, too")
        self.assertTrue(k.quiet(40.5))

    def test_a_key_that_is_held_counts_once(self):
        o, t = Once(), 50.0
        self.assertTrue(o.fresh("p", t))
        for _ in range(100):                        # the console repeats it, 25 times a second, for four seconds
            t += 0.04
            self.assertFalse(o.fresh("p", t))
        self.assertFalse(o.fresh("p", t + hdmikeys.HOLD - 0.01), "and once more right after letting go: not yet")
        self.assertTrue(o.fresh("p", t + 2 * hdmikeys.HOLD))
        self.assertTrue(o.fresh("l", t + 2 * hdmikeys.HOLD), "another key is another key")
        self.assertTrue(o.fresh("p", t - 1000), "a clock that went back does not lock a key for ever")
        o.forget()
        self.assertTrue(o.fresh("l", t + 2 * hdmikeys.HOLD + 0.01))

    def test_with_something_held_it_is_another_key(self):
        self.assertTrue(hdmikeys.plain(0))
        self.assertTrue(hdmikeys.plain(None), "where the console cannot be asked")
        for held in (SHIFT, SHIFTL, CTRL, ALT, ALTGR, SHIFT | CTRL, 0x40, 0x80):
            self.assertFalse(hdmikeys.plain(held), held)
        self.assertFalse(hasattr(hdmikeys, "typed"), "nothing is typed at this screen: a key is a key, or it is nothing")
        self.assertTrue(hdmikeys.alone([("char", "p")]))
        self.assertFalse(hdmikeys.alone([("char", "p"), ("char", "p")]))
        self.assertFalse(hdmikeys.alone([]))


class TheConsole(unittest.TestCase):
    def test_what_is_drawn_is_what_is_on_the_console(self):
        scr, vt, p = hs.Screen(10, 40), Vt(10, 40), hs.Painter()
        scr.box(0, 0, 10, 40, "Now")
        scr.put(2, 2, "TG 9990", hs.AMBER, hs.BG)
        scr.put(3, 2, " RX ", hs.MINT, hs.GREENBG)
        vt.feed(p.paint(scr))
        self.assertEqual(vt.text(), scr.text())
        self.assertEqual(vt.unknown, [])
        self.assertEqual(vt.spilled, 0)
        self.assertEqual(vt.cells[2][2], ("T", hs.AMBER, hs.BG))
        self.assertEqual(vt.cells[3][3], ("R", hs.MINT, hs.GREENBG), "the eight light colours are a background too")
        self.assertEqual(vt.palette, dict(enumerate(hs.PALETTE)), "the sixteen colours of the dashboard")
        self.assertTrue(vt.utf8)
        self.assertFalse(vt.cursor)
        self.assertFalse(vt.wrap)

    def test_only_what_differs_is_written(self):
        scr, vt, p = hs.Screen(20, 80), Vt(20, 80), hs.Painter()
        scr.put(5, 5, "12:00:00")
        vt.feed(p.paint(scr))
        self.assertEqual(p.paint(scr), b"", "nothing differs: nothing is written")
        scr2 = hs.Screen(20, 80)
        scr2.put(5, 5, "12:00:01")
        data = p.paint(scr2)
        self.assertLess(len(data), 40, data)
        before = vt.written
        vt.feed(data)
        self.assertEqual(vt.written - before, 1)
        self.assertEqual(vt.text(), scr2.text())
        self.assertEqual(vt.cleared, 1, "and the console was emptied once, at the start")

    def test_the_bottom_right_cell_is_written_without_moving_the_picture(self):
        scr, vt, p = hs.Screen(6, 20), Vt(6, 20), hs.Painter()
        scr.fill(0, 0, 6, 20, "x", hs.TEXT, hs.PANEL)
        vt.feed(p.paint(scr))
        self.assertEqual(vt.text(), scr.text())
        self.assertEqual(vt.spilled, 0)

    def test_another_programs_cells_are_never_written(self):
        scr, vt, p = hs.Screen(12, 60), Vt(12, 60), hs.Painter()
        scr.fill(0, 0, 12, 60, ".", hs.MUTED, hs.BG)
        scr.leave(4, 10, 3, 30)
        vt.feed(p.paint(scr))
        vt.feed(b"\x1b7\x1b[5;11H\x1b[0;33;40mwritten by somebody else\x1b8")
        for heal in (False, True, True):
            scr = hs.Screen(12, 60)
            scr.fill(0, 0, 12, 60, ":", hs.MUTED, hs.BG)
            scr.leave(4, 10, 3, 30)
            vt.feed(p.paint(scr, heal))
            self.assertEqual(vt.line(4)[10:34], "written by somebody else")
            self.assertEqual(vt.line(3), ":" * 60)
            self.assertEqual(vt.line(4)[:10] + vt.line(4)[40:], ":" * 30)
        self.assertEqual(vt.cleared, 1)
        p.forget()                                  # another picture: the console is emptied, and what was there with it
        vt.feed(p.paint(hs.Screen(12, 60)))
        self.assertEqual(vt.text().strip(), "")
        self.assertEqual(vt.cleared, 2)

    def test_healing_writes_everything_again_and_empties_nothing(self):
        scr, vt, p = hs.Screen(8, 30), Vt(8, 30), hs.Painter()
        scr.put(1, 1, "SmartSPOT", hs.WHITE)
        vt.feed(p.paint(scr))
        vt.feed(b"\x1b[2;3Hkernel: something happened\x1b]R\x1b[?25h")       # somebody wrote on the console, and reset it
        self.assertNotEqual(vt.text(), scr.text())
        self.assertEqual(p.paint(scr), b"", "nothing differs from what was written, as far as is known")
        vt.feed(p.paint(scr, True))
        self.assertEqual(vt.text(), scr.text())
        self.assertEqual(vt.cleared, 1)
        self.assertEqual(vt.palette, dict(enumerate(hs.PALETTE)))
        self.assertFalse(vt.cursor)

    def test_another_size_is_another_console(self):
        vt, p = Vt(30, 100), hs.Painter()
        a = hs.Screen(25, 80)
        a.put(0, 0, "old")
        p.paint(a)
        b = hs.Screen(30, 100)
        b.put(29, 97, "new")
        vt.feed(p.paint(b))
        self.assertEqual(vt.text(), b.text())
        self.assertEqual(vt.cleared, 1)

    def test_what_does_not_fit_is_cut(self):
        scr = hs.Screen(3, 10)
        self.assertEqual(scr.put(1, 7, "abcdef"), 10)
        scr.put(5, 0, "nowhere")
        scr.put(-1, 0, "nowhere")
        scr.put(0, -2, "abcd")
        scr.put(2, 0, "abc\x1b[2Jdef\n")
        self.assertEqual(scr.text(), "cd\n       abc\nabc?[2Jdef", "and nothing that the console would take as a command gets into a cell")
        scr.put(0, 0, "x", width=5)
        self.assertEqual(scr.text().split("\n")[0], "x")
        self.assertEqual(hs.wrap("one two three", 7), ["one two", "three"])
        self.assertEqual(hs.wrap("abcdefghij kl", 4), ["abcd", "efgh", "ij", "kl"])
        self.assertEqual(hs.wrap("a\nb", 10), ["a", "b"])

    def test_the_font_for_a_display(self):
        for (x, y), name, cells in (((1920, 1080), "Lat15-TerminusBold32x16", (120, 33)), ((1280, 720), "Lat15-TerminusBold24x12", (106, 30)),
                                    ((3840, 2160), "Lat15-DejaVuBold59x32", (120, 36)), ((2560, 1440), "Lat15-DejaVuBold43x24", (106, 33)),
                                    ((1024, 768), "Lat15-TerminusBold20x10", (102, 38)), ((1366, 768), "Lat15-TerminusBold24x12", (113, 32)),
                                    ((800, 480), "Lat15-TerminusBold16", (100, 30)), ((640, 480), "Lat15-TerminusBold16", (80, 30)),
                                    ((720, 576), "Lat15-TerminusBold16", (90, 36)), ((320, 240), "Lat15-Terminus12x6", (53, 20))):
            with self.subTest(display=(x, y)):
                font = hs.pick_font(x, y)
                self.assertEqual((font[0], (x // font[1], y // font[2])), (name, cells))
        for x in range(320, 4200, 37):
            for y in range(200, 2400, 41):
                font = hs.pick_font(x, y)
                self.assertIn(font, hs.FONTS)
                if x // 8 >= 100 and y // 16 >= 30:
                    self.assertGreaterEqual((x // font[1], y // font[2]), (100, 30), (x, y, font))
        self.assertEqual(len({f[0] for f in hs.FONTS}), len(hs.FONTS))

    def test_what_a_font_file_says_it_has(self):
        d = tempfile.mkdtemp(prefix="smartspot-hdmi-font-")
        self.addCleanup(shutil.rmtree, d, True)
        chars = "".join(chr(c) for c in range(32, 127)) + "─│█░·"
        for name, data in (("two.psf.gz", hdmifix.psf2(chars)), ("one.psf.gz", hdmifix.psf1(chars)), ("none.psf.gz", gzip.compress(b"not a font")),
                           ("plain.psf.gz", b"not gzip")):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        want = {ord(c) for c in chars}
        self.assertEqual(hs.font_has(d + "/two.psf.gz"), want)
        self.assertEqual(hs.font_has(d + "/one.psf.gz"), want)
        self.assertIsNone(hs.font_has(d + "/none.psf.gz"))
        self.assertIsNone(hs.font_has(d + "/plain.psf.gz"))
        self.assertIsNone(hs.font_has(d + "/missing.psf.gz"))
        g = hs.Glyphs(want)
        self.assertEqual((g.h, g.v, g.full, g.light, g.mid), ("─", "│", "█", "░", "·"))
        self.assertEqual((g.tl, g.dot, g.half, g.left, g.up), ("+", "*", ":", "<", "^"), "what the font does not have is a plain character")
        scr = hs.Screen(1, 20, g)
        scr.put(0, 0, "a · b • c → d ž")
        self.assertEqual(scr.text(), "a · b * c > d ?", "wherever in a text it stands")
        plain = hs.Glyphs(plain=True)
        self.assertTrue(all(getattr(plain, name).isascii() for name in hs.GLYPHS))
        unknown = hs.Glyphs()
        self.assertTrue(all(getattr(unknown, name) == (ch if ord(ch) in hs.SAFE else other) for name, (ch, other) in hs.GLYPHS.items()))
        for name in os.listdir(d):
            os.unlink(os.path.join(d, name))
        os.rmdir(d)


class ThePagesRules(unittest.TestCase):
    """tests/web/hdmi_rules.json is what web/app.js says (tests/web/hdmi_test.js holds that)."""

    @classmethod
    def setUpClass(cls):
        with open(RULES, encoding="utf-8") as f:
            cls.rules = json.load(f)

    def test_the_s_meter(self):
        self.assertGreater(len(self.rules["smeter"]), 100)
        for radio, rssi, level, label in self.rules["smeter"]:
            with self.subTest(radio=radio, rssi=rssi):
                self.assertEqual(hv.sm_level(radio, rssi), level)
                self.assertEqual(hv.sm_label(rssi, level), label)
        self.assertEqual(hv.sm_level({}, None), -1)

    def test_where_an_over_is_and_who_talks(self):
        for links, m, text in self.rules["air"]:
            with self.subTest(m=m, links=len(links)):
                self.assertEqual(hv.air_where({"links": links}, m), text)
        for m, text in self.rules["talker"]:
            with self.subTest(m=m):
                self.assertEqual(hv.talker_who(m), text)

    def test_a_frequency_and_a_level(self):
        for hz, text in self.rules["freq"]:
            self.assertEqual(hv.fmt_freq(hz), text)
        for v, text in self.rules["db"]:
            self.assertEqual(hv.aud_db(v), text, v)

    def test_what_a_link_and_a_button_are_called(self):
        for section, text in self.rules["title"]:
            self.assertEqual(hv.link_title(section), text, section)
        for kind, b, text in self.rules["target"]:
            self.assertEqual(hv.target_called(kind, b), text, (kind, b))
        for b, links, text in self.rules["called"]:
            self.assertEqual(hv.button_called(b, links), text, b)

    def test_whether_a_button_can_be_pressed(self):
        self.assertGreater(len(self.rules["now"]), 30)
        for b, links, want in self.rules["now"]:
            with self.subTest(b=b["section"], links=links):
                slot, why = hv.button_now(b, links)
                self.assertEqual({"slot": slot} if not why else {"why": why}, want)

    def test_what_happened_is_worded_as_on_the_page(self):
        """web/app.js onMsg(): the lines of the Activity list, kind by kind."""
        st = {"links": [{"slot": 4, "network": "dstar", "modules": [{"letter": "C", "code": 3}]}]}
        for e, want in (
                ({"type": "select", "slot": 1, "network": "svxlink", "target": 9990, "source": "dtmf"}, ("select", "svxlink TG 9990 (dtmf)")),
                ({"type": "select", "slot": 1, "network": "svxlink", "target": 9990, "source": ""}, ("select", "svxlink TG 9990")),
                ({"type": "select", "slot": 4, "network": "dstar", "target": 3, "source": "web"}, ("select", "dstar module C (web)")),
                ({"type": "follow", "slot": 2, "network": "brandmeister", "target": 206, "callsign": "ON0TST"}, ("follow", "brandmeister TG 206 ON0TST")),
                ({"type": "follow", "slot": 2, "network": "brandmeister", "target": 206, "callsign": ""}, ("follow", "brandmeister TG 206")),
                ({"type": "revert", "slot": 1, "network": "svxlink", "target": 8}, ("revert", "home TG 8")),
                ({"type": "talker", "active": True, "slot": 1, "network": "svxlink", "target": 9990, "callsign": "ON0TST", "name": "Jan"},
                 ("talker", "svxlink TG 9990 ON0TST (Jan)")),
                ({"type": "talker", "active": True, "slot": 1, "network": "svxlink", "callsign": "", "name": ""}, ("talker", "svxlink")),
                ({"type": "talker", "active": False, "slot": 1, "network": "svxlink", "callsign": "", "name": ""}, ("talker", "stop")),
                ({"type": "over", "dir": "rx", "slot": 1, "network": "svxlink", "target": 9990, "seconds": 3.0}, ("over", "rx 3s · svxlink TG 9990")),
                ({"type": "over", "dir": "tx", "slot": 1, "network": "svxlink", "seconds": 12.5}, ("over", "tx 12.5s · svxlink")),
                ({"type": "link", "slot": 2, "network": "brandmeister", "connected": True}, ("link", "brandmeister up")),
                ({"type": "link", "slot": 2, "network": "brandmeister", "connected": False}, ("link", "brandmeister down")),
                ({"type": "lock", "kind": "soft", "on": True, "slot": 1, "target": 8}, ("lock", "soft on TG 8")),
                ({"type": "lock", "kind": "hard", "on": False, "slot": 1, "target": 0}, ("lock", "hard off")),
                ({"type": "call", "event": "ringing", "network": "echolink", "caller": "ON0TST-L"}, ("call", "ringing from ON0TST-L")),
                ({"type": "call", "event": "ended", "network": "echolink", "caller": ""}, ("call", "ended"))):
            with self.subTest(e=e):
                self.assertEqual(hv.event_text(st, e), want)
        for e in ({"type": "config"}, {"type": "announce", "text": "192.0.2.10"}, {"type": "log"}, {"type": "meter"}, {}):
            self.assertIsNone(hv.event_text(st, e), e)

    def test_the_audio_meter(self):
        """web/app.js audTake(), audWord(): which side, which word, the peak that is held, clipping, a reading that is old."""
        a = hv.Audio()
        self.assertEqual(a.view(0.0)["word"], "")
        a.take(hdmifix.meter(1, rms=-23, peak=-9), 10.0)
        v = a.view(10.1)
        self.assertEqual((v["side"], v["word"], v["live"], v["rms"], v["peak"], v["clip"]), ("Input", "receiving", True, -23, -9, False))
        self.assertEqual(len(v["bands"]), 32)
        self.assertEqual(v["first"], 1, "what comes in is shown from 250 Hz up: not the first of 32 bands to 8 kHz")
        self.assertAlmostEqual(v["bands"][1], 1 - (-83) / -90)
        a.take(hdmifix.meter(1, rms=-3, peak=0), 10.2)
        self.assertEqual(a.view(10.2)["rms"], -23, "the same reading once more is not a new one")
        a.take(hdmifix.meter(2, rms=-30, peak=-20, clip=True), 10.3)
        v = a.view(10.4)
        self.assertEqual((v["rms"], v["peak"], v["clip"]), (-30, -9, True), "the highest peak of the last second and a half stays")
        a.take(hdmifix.meter(3, rms=-30, peak=-20), 11.0)
        self.assertEqual(a.view(11.6)["peak"], -20, "and goes after that")
        self.assertTrue(a.view(12.2)["clip"])
        a.take(hdmifix.meter(4, rms=-30, peak=-20), 12.25)
        self.assertFalse(a.view(12.4)["clip"], "clipping stays for two seconds")
        a.take(hdmifix.meter(5, carrier=False), 12.5)
        self.assertEqual(a.view(12.5)["word"], "no carrier")
        a.take(hdmifix.meter(6, side="out", rms=-12, peak=-3), 12.7)
        v = a.view(12.7)
        self.assertEqual((v["side"], v["word"], v["first"]), ("Output", "transmitting", 0))
        self.assertEqual(a.view(12.7 + hv.AUD_LATE + 0.1)["word"], "no data", "a reading that is old is not shown as if it were of now")
        self.assertFalse(a.view(20.0)["live"])
        for bad in (None, [], {"seq": 9}, dict(hdmifix.meter(9), rate=0), dict(hdmifix.meter(10), age=5000),
                    dict(hdmifix.meter(11), **{"in": {"state": "ok", "peak": 3, "rms": -200}})):
            a.take(bad, 30.0)
            self.assertFalse(a.view(30.0)["live"], bad)
        m = hdmifix.meter(12)
        m["in"] = {"state": "none"}
        a.take(m, 31.0)
        self.assertEqual(a.view(31.0)["word"], "no samples")
        a.rest()
        self.assertEqual((a.view(40.0)["word"], a.view(40.0)["live"]), ("no carrier", False))
        a.lost()
        self.assertEqual(a.view(41.0)["word"], "no data")


class ThePictures(unittest.TestCase):
    def model(self, **ui):
        full = hdmifix.state()
        st = json.loads(json.dumps(full))
        for link in st["links"]:                    # what a guest gets: not which link it is, nor where it goes
            for k in ("link", "dest", "name", "priority"):
                link.pop(k, None)
        a = hv.Audio()
        a.take(hdmifix.meter(1), 100.0)
        b = hdmifix.buttons()
        view = hv.buttons_view(b["buttons"], b["links"], hdmigate.links_of(full), st["engine"]["selected"])
        base = {"keys": "on", "keys_why": "", "buttons": view, "buttons_say": "", "focus": 1, "expanded": True, "note": None, "clock": "12:35:01"}
        base.update(ui)
        return {"state": st, "hello": hdmifix.HELLO, "talker": None, "away": False, "aud": a.view(100.1),
                "activity": [["12:34:56", "talker", "svxlink TG 9990 ON0TST (Jan)"], ["12:34:50", "select", "svxlink TG 9990 (dtmf)"]], "ui": base}

    def draw(self, rows, cols, m):
        scr = hs.Screen(rows, cols)
        hv.live(scr, m)
        return scr

    def test_the_dashboard_split_in_two(self):
        scr = self.draw(33, 120, self.model())
        text = scr.text()
        for word in ("SmartSPOT", "ON0TST-HS", "connected", "keys on", "12:35:01", "Now", "IDLE", "TG 8", "svxlink · Test reflector",
                     "434.9250 MHz · Narrow · TX tone 88.5 Hz", "RX S", "dBFS", "Input receiving", "Buttons", "[Parrot]", "[Belgium]", "[Old one]",
                     "Links · all 3", "brandmeister", "• up", "· down", "home Module C · 3", "monitor", "x2061", "Activity",
                     "12:34:56 talker  svxlink TG 9990 ON0TST (Jan)", "P Park", "L Lock", "E Exclusive", "I Speak IP", "V Version", "M Monitor list",
                     "R Refresh", "Enter Links", "Space Select"):
            self.assertIn(word, text)
        for word in ("Esc", "Sign", "signed", "etup code", "read-only", "keys off"):
            self.assertNotIn(word, text)
        lines = text.split("\n")
        now, links = lines[1].find("Now"), lines[1].find("Links")
        self.assertTrue(0 < now < 10 and links > 40, "left the meters, right the links")
        row = next(i for i, line in enumerate(lines) if "Buttons" in line)
        act = next(i for i, line in enumerate(lines) if "Activity" in line)
        self.assertLess(lines[row].find("Buttons"), 10, "the Buttons are under the meters, on the left")
        self.assertGreater(lines[act].find("Activity"), 40, "and what happened is under the links, on the right")
        self.assertNotIn("Manual ID", text)
        self.assertNotIn("svx.test.example", text, "where a link goes is not on this screen")

    def test_the_units_name_is_right_beside_smartspot(self):
        """The owner, 2026-12-21: directly next to SmartSPOT, on the same line. What was in the head stays there."""
        def head(cols, name, **more):
            m = dict(self.model(), **more)
            if name is not None:
                m["name"] = name
            return self.draw(33, cols, m).text().split("\n")[0]

        for cols in (100, 120, 160, 240):
            line = head(cols, "smartspot-a1b2")
            self.assertTrue(line.startswith(" SmartSPOT  smartspot-a1b2  ON0TST-HS"), line)
            for word in ("connected", "keys on", "12:35:01"):
                self.assertIn(word, line)
            self.assertNotIn(".local", line)
        self.assertTrue(head(80, "smartspot-a1b2").startswith(" SmartSPOT  smartspot-a1b2  ON0TST-HS"), "the operator gives way first")
        for name in ("", None):                                     # not known: nothing stands for it
            self.assertTrue(head(120, name).startswith(" SmartSPOT  ON0TST-HS"), "no name")
        long = "a-name-as-long-as-a-hostname-may-be-0123456789-0123456789-01234"
        self.assertEqual(len(long), 63)
        for cols in (80, 100, 120, 132, 160, 240):
            for more in ({}, {"away": True}):
                line = head(cols, long, **more)
                self.assertTrue(line.startswith(" SmartSPOT  "), line)
                shown = line[12:].split(" ")[0]
                self.assertTrue(shown == long or shown == "ON0TST-HS" and cols == 80 or shown.endswith("..") and long.startswith(shown[:-2]) and len(shown) >= 6, line)
                for word in ("ON0TST-HS", "not available" if more else "connected", "keys on", "12:35:01"):
                    self.assertIn(word, line, (cols, more))
        self.assertIn(long, head(240, long))
        self.assertNotIn("\x1b", head(120, "bad\x1b[2Jname"))
        for rows, cols in ((33, 120), (25, 80)):                    # and below the head nothing is different
            a, b = (self.draw(rows, cols, dict(self.model(), name=n)).text().split("\n")[1:] for n in ("", "smartspot-a1b2"))
            self.assertEqual(a, b)

    def test_the_button_the_cursor_keys_are_on(self):
        scr = self.draw(33, 120, self.model(focus=1))
        row, col = next((r, line.find("[Belgium]")) for r, line in enumerate(scr.text().split("\n")) if "[Belgium]" in line)
        self.assertEqual(scr.cells[row][col][1:], (hs.BG, hs.AMBER), "it is the one in other colours")
        self.assertEqual(scr.cells[row][col - 1][0], "→")
        self.assertIn("Belgium → BrandMeister · TG 206", scr.text())
        self.assertIn("Space selects it", scr.text())
        scr = self.draw(33, 120, self.model(focus=2))
        self.assertIn("Fusion 1 is switched off under Links.", scr.text(), "and why one does nothing")
        scr = self.draw(33, 120, self.model(focus=99))
        self.assertIn("Old one →", scr.text(), "a place that is not there any more is the last one")
        m = self.model(focus=0)
        m["state"]["engine"]["selected"].update(slot=1, target=9990)
        m["ui"]["buttons"] = hv.buttons_view(hdmifix.buttons()["buttons"], hdmifix.buttons()["links"], hdmigate.links_of(hdmifix.state()),
                                             m["state"]["engine"]["selected"])
        self.assertIn("selected now", self.draw(33, 120, m).text())

    def test_while_the_keys_are_off_no_button_is_shown_and_why_is_said(self):
        whys = ("the screen is being stopped", "this is not the unit's own console", "another console is in front", "no monitor has told the unit what it is",
                "there is no dashboard", "the hotspot program does not answer just now")
        from smartspot_setup import hdmi                # pylint: disable=import-outside-toplevel
        self.assertEqual(sorted(hdmi.KEYS_OFF.values()), sorted(whys), "every reason the program has, and no other")
        for why in whys:
            with self.subTest(why=why):
                scr = self.draw(33, 120, self.model(keys="off", keys_why=why, buttons=None))
                text = scr.text()
                self.assertIn("keys off", text)
                flat = " ".join(text.replace("│", " ").split())     # the words of the panel, whatever line they are on
                self.assertIn("The keys are off: %s. The Buttons and the keys below work at this unit's own screen, while it shows the dashboard "
                              "on a monitor." % why, flat)
                for word in ("Parrot", "Belgium", "Old one", "BrandMeister · TG 206", "keys on", "Sign", "etup code", "read-only", "Esc"):
                    self.assertNotIn(word, text)
                lines = text.split("\n")
                row = next(r for r, line in enumerate(lines) if "P Park" in line)
                for key in ("←/→ Button", "Space Select", "P Park", "L Lock", "E Exclusive", "I Speak IP", "V Version", "M Monitor list"):
                    self.assertEqual(scr.cells[row][lines[row].find(key)][1], hs.BRONZE, "%s: a key that works the hotspot is dim" % key)
                for key in ("R Refresh", "Enter Links"):
                    self.assertEqual(scr.cells[row][lines[row].find(key)][1], hs.AMBER, "%s: what only changes the picture is not" % key)
        scr = self.draw(33, 120, self.model(keys="wait", buttons=None))    # on, and their connection is not there yet
        text = scr.text()
        self.assertIn("keys: connecting", text)
        self.assertNotIn("The keys are off", text)
        lines = text.split("\n")
        row = next(r for r, line in enumerate(lines) if "P Park" in line)
        self.assertEqual(scr.cells[row][lines[row].find("P Park")][1], hs.BRONZE, "dim until a key can be asked")
        scr = self.draw(33, 120, self.model())
        lines = scr.text().split("\n")
        row = next(r for r, line in enumerate(lines) if "P Park" in line)
        self.assertEqual(scr.cells[row][lines[row].find("P Park")][1], hs.AMBER, "and when they are on, they are not dim")

    def test_no_buttons_and_buttons_not_read_yet(self):
        self.assertIn("No buttons yet", self.draw(33, 120, self.model(buttons=[])).text())
        self.assertIn("Reading the buttons", self.draw(33, 120, self.model(buttons=None)).text())
        self.assertIn("could not be read", self.draw(33, 120, self.model(buttons=None, buttons_say="The buttons could not be read. R reads them again.")).text())

    def test_many_buttons_scroll_to_the_one_in_use(self):
        many = [{"id": "b%d" % i, "title": "Button %d" % i, "to": "SvxLink 1 · TG %d" % i, "why": "", "slot": 1, "current": False, "suppressed": False, "b": {}}
                for i in range(24)]
        for focus in (0, 11, 23):
            text = self.draw(33, 120, self.model(buttons=many, focus=focus)).text()
            self.assertIn("→[Button %d]" % focus, text)
            self.assertIn("Button %d → SvxLink 1 · TG %d" % (focus, focus), text)

    def test_the_links_all_or_the_active_one(self):
        text = self.draw(33, 120, self.model(expanded=False)).text()
        self.assertIn("Links · the active one of 3", text)
        self.assertIn("svxlink · Test reflector", text)
        self.assertNotIn("brandmeister", text.split("Activity")[0].split("Links")[1])
        m = self.model()
        m["state"]["engine"]["selected"].update(locked=True)
        scr = self.draw(33, 120, m)
        row, col = next((r, line.find("brandmeister")) for r, line in enumerate(scr.text().split("\n")) if "brandmeister" in line)
        self.assertEqual(scr.cells[row][col][1], hs.DIM, "the other links are dim while one is locked")
        self.assertEqual(scr.cells[1 + 5][2][1:], (hs.AMBER, hs.AMBERBG), "and LOCK is lit")

    def test_what_is_received_and_who_talks(self):
        m = self.model()
        m["state"]["engine"]["state"] = "rx"
        m["state"]["radio"].update(cos_open=True, rssi=92)
        m["talker"] = {"active": True, "slot": 1, "network": "svxlink", "target": 8, "callsign": "ON0TST", "name": "Jan"}
        scr = self.draw(33, 120, m)
        text = scr.text()
        self.assertIn(" RX ", text)
        self.assertIn("→ ON0TST · Jan", text)
        self.assertIn("S8 · 92", text)
        row, col = next((r, line.find("RX S ")) for r, line in enumerate(text.split("\n")) if "RX S " in line)
        lit = [scr.cells[row][col + 5 + i] for i in range(30)]
        self.assertEqual([c[0] for c in lit], ["█"] * 16 + ["░"] * 14, "eight of fifteen segments, two cells each")
        self.assertEqual({c[1] for c in lit[:8]}, {hs.GREEN})
        self.assertEqual({c[1] for c in lit[8:16]}, {hs.AMBER})
        m["talker"]["target"] = 9990
        self.assertIn("→ ON0TST · Jan · svxlink TG 9990", self.draw(33, 120, m).text(), "an over that is not on what is selected says where it is")
        m["away"] = True
        text = self.draw(33, 120, m).text()
        self.assertIn("not available", text)
        self.assertNotIn("S8 · 92", text, "nothing is shown as received when the hotspot program does not answer")

    def test_every_size_of_console_can_be_drawn_on(self):
        m, guest = self.model(), self.model(keys="off", keys_why="no monitor has told the unit what it is", buttons=None)
        fall = {"name": hdmifix.NAME, "addresses": ["192.0.2.10"], "lan": True, "network": ("online", "on the network"),
                "setup": {"up": True, "ssid": "SmartSPOT-TEST", "address": "192.0.2.1"}, "why": "callsign", "say": "x " * 80, "clock": "12:00:00"}
        for rows in list(range(4, 40)) + [50, 67, 90]:
            for cols in list(range(20, 60, 3)) + [80, 100, 120, 132, 160, 240]:
                for model in (m, guest):
                    scr = self.draw(rows, cols, model)
                    self.assertEqual(len(scr.cells), rows)
                    self.assertTrue(all(len(line) == cols for line in scr.cells))
                scr = hs.Screen(rows, cols)
                hv.fallback(scr, fall)
                hv.standby(hs.Screen(rows, cols), hdmifix.NAME)
        for rows, cols in ((25, 80), (30, 100), (33, 120), (36, 120)):
            text = self.draw(rows, cols, m).text()
            for word in ("Now", "Buttons", "Links", "Activity", "P Park", "Enter Links", "[Belgium]", "brandmeister"):
                self.assertIn(word, text, (rows, cols))

    def test_while_there_is_no_dashboard(self):
        scr = hs.Screen(33, 120)
        band = hv.fallback(scr, {"name": hdmifix.NAME, "addresses": ["192.0.2.10", "192.0.2.11"], "lan": True, "network": ("online", "on the network"),
                                 "setup": {"up": False, "ssid": "SmartSPOT-TEST", "address": "192.0.2.1"}, "why": "callsign",
                                 "say": "This hotspot has no callsign yet. Give it one on the setup page: the hotspot program starts then.", "clock": "12:00:00"})
        text = scr.text()
        for word in ("SmartSPOT setup information", hdmifix.NAME, "http://%s.local/" % hdmifix.NAME, "http://192.0.2.10/, http://192.0.2.11/", "on the network",
                     "This hotspot has no callsign yet", "Setup access", "The dashboard appears here by itself"):
            self.assertIn(word, text)
        self.assertNotIn("Setup network", text, "the setup network is not up")
        self.assertTrue(band)
        top, left, height, width = hdmiaccess.band_place(33, 120)
        self.assertEqual(height, hdmiaccess.BAND_ROWS)
        for r in range(scr.rows):
            for c in range(scr.cols):
                inside = top <= r < top + height and left <= c < left + width
                self.assertEqual(scr.cells[r][c] is None, inside, "the place of the setup access, and that alone, is left to hdmiaccess.py")

    def test_the_setup_network_and_a_unit_that_does_not_answer(self):
        scr = hs.Screen(33, 120)
        hv.fallback(scr, {"name": hdmifix.NAME, "addresses": [], "lan": True, "network": ("setup", "no network"), "why": "callsign", "say": "", "clock": "",
                          "setup": {"up": True, "ssid": "SmartSPOT-TEST", "address": "192.0.2.1"}})
        self.assertIn("Wi-Fi SmartSPOT-TEST, then open http://192.0.2.1/", scr.text())
        self.assertIn("none yet", scr.text())
        scr = hs.Screen(33, 120)
        band = hv.fallback(scr, {"name": "", "addresses": [], "lan": False, "network": ("", ""), "setup": None, "why": "away", "say": "", "clock": "", "away": True})
        self.assertIn("It does not answer (yet)", scr.text())
        self.assertFalse(band, "nobody is asked for the setup access then")
        self.assertTrue(all(c is not None for line in scr.cells for c in line))
        scr = hs.Screen(33, 120)
        band = hv.fallback(scr, {"name": hdmifix.NAME, "addresses": ["192.0.2.10"], "lan": False, "network": ("online", ""), "setup": None, "why": "stopped",
                                 "say": "The hotspot program does not run.", "clock": "", "band": False})
        self.assertTrue(band)
        self.assertTrue(all(c is not None for line in scr.cells for c in line), "hdmiaccess.py cannot be asked: the place is this program's")
        self.assertIn("SMARTSPOT-ACCESS.txt", scr.text())
        self.assertIn("192.0.2.10", scr.text())
        self.assertNotIn("http://192.0.2.10/", scr.text(), "the pages on the network are switched off: an address, no link")

    WIFI = (    # what the setup service says; what is on the screen; and what is not
        ({"state": "joined", "ssid": "Test-Net", "addresses": ["fe80::1", "192.0.2.77"]}, "joined Test-Net, http://192.0.2.77/", "not connected"),
        ({"state": "joined", "ssid": "Test-Net", "addresses": []}, "joined Test-Net", "http:///"),
        ({"state": "joined", "ssid": "", "addresses": []}, "joined a network (its name is not known yet)", "None"),
        ({"state": "joining", "ssid": "Test-Net"}, "joining Test-Net", "joined"),
        ({"state": "joining", "ssid": ""}, "joining a network it knows", "joined"),
        ({"state": "no-address", "ssid": "Test-Net"}, "on Test-Net, which has not given an address yet", "joined"),
        ({"state": "idle", "cable": True, "own": True}, "not connected: the unit is on its network cable. Its own setup network", "joined"),
        ({"state": "idle", "cable": True, "own": False}, "not connected: the unit is on its network cable", "setup network"),
        ({"state": "idle", "cable": False, "own": True}, "not connected", "cable"),
        ({"state": "starting"}, "the unit's own setup network is being started", "SmartSPOT-TEST"),
        ({"state": "failed"}, "did not start; it is tried again", "SmartSPOT-TEST"),
        ({"state": "none"}, "no Wi-Fi radio that can be used", "joined"),
        ({"state": "unknown"}, "not known yet", "joined"),
        ({"state": "something new"}, "not known yet", "something new"),
    )

    def setup_page(self, rows, cols, wifi, **more):
        f = {"name": hdmifix.NAME, "addresses": ["192.0.2.10"], "lan": True, "network": ("online", "on the network"), "clock": "12:00:00", "why": "callsign",
             "say": "This hotspot has no callsign yet. Give it one on the setup page: the hotspot program starts then.",
             "setup": {"up": False, "ssid": "SmartSPOT-TEST", "address": "192.0.2.1"}, "wifi": wifi}
        scr = hs.Screen(rows, cols)
        band = hv.fallback(scr, dict(f, **more))
        return scr, band

    def test_what_the_wifi_does_while_there_is_no_dashboard(self):
        for wifi, word, never in self.WIFI:
            with self.subTest(wifi=wifi):
                scr, band = self.setup_page(33, 140, wifi)
                line = [x for x in scr.text().split("\n") if x.startswith("   Wi-Fi ")]
                self.assertEqual(len(line), 1, scr.text())
                self.assertIn(word, line[0])
                self.assertNotIn(never, line[0])
                self.assertTrue(band)
        # its own setup network: that is a line of its own, and nothing says that a network was joined
        scr, _band = self.setup_page(33, 140, {"state": "setup"}, setup={"up": True, "ssid": "SmartSPOT-TEST", "address": "192.0.2.1"})
        self.assertIn("Setup network     Wi-Fi SmartSPOT-TEST, then open http://192.0.2.1/", scr.text())
        self.assertNotIn("\n   Wi-Fi ", scr.text())
        self.assertIn("joined Test-Net, 192.0.2.77", self.setup_page(33, 140, self.WIFI[0][0], lan=False)[0].text(), "no pages there: no link")

    def test_the_setup_access_keeps_its_place_on_a_small_console(self):
        """Longer texts must not push the setup code off the screen; a network's name and where the pages are stay whole."""
        name = "N" * 32
        for up in (True, False):
            scr, band = self.setup_page(25, 80, {"state": "joined", "ssid": name, "addresses": ["198.51.100.177"]}, say="x " * 200,
                                        network=("setup", "y " * 60), addresses=["198.51.100.177"] + ["2001:db8:1111:2222:3333:4444:5555:666%d" % i for i in range(3)],
                                        setup={"up": up, "ssid": name, "address": "198.51.100.1"})
            text = scr.text()
            self.assertTrue(band, text)
            self.assertIn(name, text)
            self.assertIn("http://198.51.100.1/" if up else "http://198.51.100.177/", text)
            self.assertIn("Dashboard", text)

    def test_the_place_of_the_setup_access(self):
        for rows in range(16, 80):
            for cols in range(40, 250, 7):
                top, left, height, width = hdmiaccess.band_place(rows, cols)
                self.assertTrue(top >= 3 and left >= 0 and top + height <= rows - 3 or rows < 16 + 4, (rows, cols))
                self.assertLessEqual(left + width, cols)
                self.assertGreaterEqual(width, 20)

    def test_the_setup_code_is_asked_for_nowhere(self):
        """There is no question for it to draw, and nothing that could hold what somebody types."""
        for name in ("prompt", "PROMPT_MAX"):
            self.assertFalse(hasattr(hv, name), name)
        self.assertEqual(hv.help_rows.__code__.co_argcount, 1, "the keys of the last line do not depend on who somebody is")
        for model in (self.model(), self.model(keys="wait", buttons=None), self.model(keys="off", keys_why="another console is in front", buttons=None)):
            text = self.draw(33, 120, model).text()
            for word in ("Setup code", "setup code", "Sign in", "Sign out", "Password", "password"):
                self.assertNotIn(word, text)

    def test_text_from_elsewhere_cannot_command_the_console(self):
        m = self.model()
        m["state"]["node"]["callsign"] = "ON0\x1b[2JTST"
        m["state"]["links"][0]["label"] = "Test\x1b]P0ffffff\x07"
        m["activity"] = [["12:00:00", "talker", "svxlink \x1b[31mON0TST\x9b2J"]]
        scr = self.draw(33, 120, m)
        vt = Vt(33, 120)
        vt.feed(hs.Painter().paint(scr))
        self.assertEqual(vt.unknown, [])
        self.assertEqual(vt.cleared, 1)
        self.assertEqual(vt.palette, dict(enumerate(hs.PALETTE)))
        self.assertEqual(vt.text(), scr.text())


class TheUnits(unittest.TestCase):
    def unit(self, name):
        with open(os.path.join(UNITS, name), encoding="utf-8") as f:
            text = f.read()
        keys = {}
        for line in text.splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                keys.setdefault(k, []).append(v)
        return text, keys

    def test_the_screen_has_one_console_and_nothing_that_root_can_do(self):
        text, k = self.unit("smartspot-hdmi.service")
        self.assertEqual(k["User"], ["smartspot-setup"])
        self.assertEqual(k["TTYPath"], ["/dev/tty7"])
        self.assertEqual(k["StandardInput"], ["tty"])
        self.assertEqual(k["DevicePolicy"], ["closed"])
        self.assertEqual(k["DeviceAllow"], ["/dev/tty7 rw"])
        self.assertEqual(k["CapabilityBoundingSet"], [""])
        self.assertEqual(k["AmbientCapabilities"], [""])
        self.assertEqual(k["NoNewPrivileges"], ["yes"])
        self.assertEqual(k["RestrictAddressFamilies"], ["AF_INET AF_UNIX"])
        self.assertEqual((k["IPAddressDeny"], k["IPAddressAllow"]), (["any"], ["localhost"]))
        self.assertEqual(k["ProtectSystem"], ["strict"])
        self.assertIn("/run/issue.d", k["InaccessiblePaths"][0])
        self.assertIn("/boot", k["InaccessiblePaths"][0])
        self.assertEqual(k["Type"], ["notify"])
        self.assertEqual(k["Restart"], ["always"])
        self.assertGreaterEqual(int(k["RestartSec"][0]), 5, "started again, and not in a storm")
        self.assertTrue(k["StartLimitBurst"] and k["StartLimitIntervalSec"])
        self.assertLess(int(k["TimeoutStartSec"][0]), 60, "the start of the unit never waits long for it")
        self.assertIn("plymouth-quit.service", k["Before"][0])
        for word in ("ExecStartPre", "ExecStartPost", "ExecStopPost", "PermissionsStartOnly", "+/", "!/", "getty", "SupplementaryGroups", "PAMName"):
            self.assertNotIn(word, re.sub(r"(?m)^#.*$", "", text), "nothing of it runs as another user, and no login prompt is touched")

    def test_the_setup_access_is_written_to_that_console_and_nowhere_else(self):
        text, k = self.unit("smartspot-hdmi-access@.service")
        _text, screen = self.unit("smartspot-hdmi.service")
        self.assertEqual(k["ExecStart"], ["/usr/local/lib/smartspot-setup/bin/smartspot-hdmi-access " + screen["TTYPath"][0]])
        self.assertEqual(k["DeviceAllow"], [screen["TTYPath"][0] + " w"], "written to, never read")
        self.assertEqual(k["DevicePolicy"], ["closed"])
        self.assertEqual(k["CapabilityBoundingSet"], [""])
        self.assertEqual(k["PrivateNetwork"], ["yes"])
        self.assertEqual(k["RestrictAddressFamilies"], ["AF_UNIX"])
        self.assertEqual(k["StandardInput"], ["socket"])
        self.assertNotIn("socket", k["StandardOutput"][0])
        self.assertEqual(k["NoNewPrivileges"], ["yes"])
        self.assertEqual(k["ProtectSystem"], ["strict"])
        self.assertLessEqual(int(k["RuntimeMaxSec"][0]), 30)
        # Root with no capability is under the permission bits of a file like anybody: it writes to the console
        # because it is in the console's group and the screen's program lets that group write (hdmi.Console.share).
        self.assertEqual((k["User"], k["SupplementaryGroups"], k["AmbientCapabilities"]), (["root"], ["tty"], [""]))
        self.assertNotIn("Group", k)
        # Why it ended without writing is one line on its standard error, marked as a warning: that has to arrive.
        self.assertEqual(k["StandardError"], ["journal"], "and never the connection of who asked")
        self.assertIn(k["LogLevelMax"][0], ("warning", "notice", "info", "debug"))
        self.assertNotIn("SyslogLevelPrefix", k, "the mark in front of the line is read as its level")
        self.assertIn('sys.stderr.write("<4>smartspot-hdmi-access: ', source("hdmiaccess.py"))
        _text, s = self.unit("smartspot-hdmi-access.socket")
        self.assertEqual(s["ListenStream"], ["/run/smartspot-hdmi-access.sock"])
        self.assertEqual((s["SocketUser"], s["SocketMode"], s["Accept"]), (["smartspot-setup"], ["0600"], ["yes"]))
        self.assertNotIn("ListenDatagram", s)
        self.assertEqual(len(s["ListenStream"]), 1, "one way in, and it is not on a network")

    def test_the_two_programs_agree_on_the_socket_and_the_console(self):
        from smartspot_setup import hdmi                # pylint: disable=import-outside-toplevel
        _text, s = self.unit("smartspot-hdmi-access.socket")
        self.assertEqual(s["ListenStream"], [hdmi.ACCESS_SOCKET])
        _text, k = self.unit("smartspot-hdmi.service")
        self.assertEqual("/run/" + k["RuntimeDirectory"][0] + "/status.json", hdmi.STATUS)
        self.assertTrue(hdmiaccess.CONSOLE.fullmatch(k["TTYPath"][0]))
        self.assertGreater(int(k["TimeoutStartSec"][0]), hdmi.START_HOLD)
        self.assertGreater(int(k["WatchdogSec"][0]), 10 * hdmi.TOLD_EVERY)


class TheSameAsThePages(unittest.TestCase):
    def test_ready_is_what_the_pages_take_for_ready(self):
        portal = source("portal.py")
        from smartspot_setup import hdmi                # pylint: disable=import-outside-toplevel
        self.assertEqual(float(re.search(r"(?m)^READY_AGE = ([0-9.]+)", portal).group(1)), hdmi.READY_AGE)

    def test_the_network_a_unit_has_joined_is_on_no_page(self):
        """What the setup service says of the Wi-Fi for this screen: the pages (guests ask the same service through them) do not read it."""
        for name in ("portal.py", "dash.py", "powerpage.py"):
            with open(os.path.join(SRC, "image", "setup", "smartspot_setup", name), encoding="utf-8") as f:
                text = f.read()
            for word in ('st.get("wifi")', 'st["wifi"]', 'status"]["wifi"]', "_wifi_now"):
                self.assertNotIn(word, text, name)

    def test_a_browser_signs_in_as_it_did_and_the_screen_is_no_way_around_it(self):
        """The keys at the unit's own screen need no setup code. That is said in the screen's own program, and in
        nothing a browser reaches: the pages keep their sign-in, their session and their count of tries, the setup
        service still compares a code for them, and neither side knows the other."""
        portal, daemon = source("portal.py"), source("daemon.py")
        for name in ("SESSION_IDLE", "SESSION_MAX", "TRIES"):
            self.assertTrue(re.search(r"(?m)^%s = \S" % name, portal), "%s: the pages' own rule is still there" % name)
        self.assertIn("<input type=password id=code", portal, "the sign-in page asks for the setup code")
        self.assertIn('"claim-check"', portal, "and has it compared by the setup service")
        self.assertIn('"claim-check"', daemon)
        for name in ("portal.py", "daemon.py", "dash.py"):
            for word in ("hdmi", "tty7", "keys are on", "KEYS_OFF"):
                self.assertNotIn(word, source(name), "%s knows nothing of the screen: %s" % (name, word))
        for name in ("hdmi.py", "hdmigate.py", "hdmiview.py", "hdmikeys.py", "hdmiscreen.py"):
            text = source(name)
            for word in ("claim-check", "claim_check", "SESSION", "cookie", "Cookie", "getpass", "token"):
                self.assertNotIn(word, text, "%s: %s" % (name, word))
            self.assertIsNone(re.search(r"(?m)^\s*(from|import)\b[^\n]*\b(portal|daemon)\b", text), "%s uses nothing of the pages" % name)
            for word in (".listen(", ".bind(", ".accept(", "subprocess", "os.system", "os.exec", "os.spawn", "posix_spawn", "os.fork", "/bin/sh", "socketserver",
                         "http.server", "pkexec", "systemctl", "poweroff", "shutdown", "halt"):
                self.assertNotIn(word, text, "%s: %s" % (name, word))
        self.assertEqual(sorted(re.findall(r'"op": "([a-z-]+)"', "".join(source(n) for n in ("hdmi.py", "hdmigate.py", "hdmiview.py", "hdmikeys.py", "hdmiscreen.py")))),
                         ["buttons-get", "status"], "what the screen asks the setup service: two things to read, and nothing to write")
        self.assertEqual(re.findall(r"env\.run\(\[([^,\]]+)", source("hdmi.py")), ['"setfont"'], "and the one program it starts sets the font of its own console")

    def test_what_a_key_can_ask_is_what_the_page_asks(self):
        with open(os.path.join(SRC, "web", "app.js"), encoding="utf-8") as f:
            js = f.read()
        for name, want in (("park", "$('btnPark').onclick = () => cmd('park');"), ("lock", "$('btnLock').onclick = () => cmd('lock', {});"),
                           ("exclusive", "$('btnExclusive').onclick = () => cmd('lock', { kind: 'hard' });"),
                           ("speak_ip", "$('btnSpeakIp').onclick = () => cmd('feature', { action: 'speak_ip' });"),
                           ("version", "$('btnVersion').onclick = () => cmd('feature', { action: 'announce_version' });"),
                           ("monitors", "$('btnMonitors').onclick = () => cmd('feature', { action: 'announce_monitor_list' });")):
            self.assertIn(want, js, name)
            self.assertIn(name, hdmigate.ACTIONS)
        self.assertEqual(hdmigate.ACTIONS["park"][1], {"cmd": "park"})
        self.assertEqual(hdmigate.ACTIONS["lock"][1], {"cmd": "lock"})
        self.assertEqual(hdmigate.ACTIONS["exclusive"][1], {"cmd": "lock", "kind": "hard"})
        self.assertEqual([v[1] for k, v in hdmigate.ACTIONS.items() if v[1]["cmd"] == "feature"],
                         [{"cmd": "feature", "action": a} for a in ("speak_ip", "announce_version", "announce_monitor_list")])
        self.assertEqual(sorted(v[1]["cmd"] for v in hdmigate.ACTIONS.values()), ["feature", "feature", "feature", "get_state", "lock", "lock", "park"],
                         "and nothing else: no transmitter keyed, no tone, no setting, no Manual ID")
        self.assertIn("const to = { slot: n.slot, link: b.link, dest: b.dest };", js, "and a Button is selected as the page selects it")

    def test_manual_id_is_on_no_page_and_no_screen(self):
        with open(os.path.join(SRC, "web", "app.js"), encoding="utf-8") as f:
            js = f.read()
        with open(os.path.join(SRC, "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("btnId", html)
        self.assertNotIn("Manual ID", html)
        self.assertNotIn("btnId", js)
        self.assertNotIn("action: 'manual_id'", js)
        self.assertIn("manual_id: 'Manual station ID'", js, "the DTMF reference still names what #-codes do: the radio's own way to it stays")
        for name in ("hdmi.py", "hdmigate.py", "hdmiview.py", "hdmikeys.py", "hdmiaccess.py", "hdmiscreen.py"):
            self.assertNotIn("manual_id", source(name), name)
        self.assertNotIn("Manual ID", " ".join(k + " " + w for k, w, _ in hv.KEYS))

    def test_the_keys_the_owner_asked_for(self):
        from smartspot_setup import hdmi                # pylint: disable=import-outside-toplevel
        self.assertEqual(hdmi.ACTION_KEYS, {"p": "park", "l": "lock", "e": "exclusive", "i": "speak_ip", "v": "version", "m": "monitors"})
        self.assertEqual([(k, w) for k, w, _ in hv.KEYS],
                         [("←/→", "Button"), ("Space", "Select"), ("P", "Park"), ("L", "Lock"), ("E", "Exclusive"), ("I", "Speak IP"), ("V", "Version"),
                          ("M", "Monitor list"), ("R", "Refresh"), ("Enter", "Links")])
        self.assertEqual([k for k, _w, works in hv.KEYS if not works], ["R", "Enter"], "these two only change the picture: every other one works the hotspot")

    def test_the_setup_code_is_handled_in_one_place(self):
        """The screen's own program never opens what has the code, and the helper that does writes to a console alone."""
        for name in ("hdmi.py", "hdmigate.py", "hdmiview.py", "hdmikeys.py", "hdmiscreen.py"):
            text = source(name)
            for word in ("issue.d", "state.json", "ensure_claim", "claim_matches", ".claim", "setup-code --", "/var/lib/smartspot-setup"):
                self.assertNotIn(word, text, "%s: %s" % (name, word))
            self.assertIsNone(re.search(r"open\([^)]*ACCESS", text), name)
        helper = source("hdmiaccess.py")
        self.assertNotIn("argv[2", helper)
        self.assertNotIn("environ", helper)
        self.assertEqual(len(re.findall(r"\bos\.write\(", helper)), 1, "it writes in one place: to the console it opened")
        self.assertIsNone(re.search(r"open\([^)]*ACCESS_FILE", helper), "SMARTSPOT-ACCESS.txt is looked at, never opened")
        self.assertNotIn("log(", helper)
        code = helper.split('"""', 2)[2]
        self.assertEqual(sorted(set(re.findall(r"(?<!def )\bgone\((.)", code))), ['"'],
                         "why it ended without writing is said in words that are written down in it: never something it read")
        self.assertEqual(len(re.findall(r"sys\.stderr\.write\(", code)), 2, "how it is started, and that one line: nothing else is ever said")


def rgba_rows(data):
    """(width, height, rows) of an 8-bit RGBA PNG without interlace, each row as bytes: what a decoder makes of it
    (zlib and the five filters of the PNG standard), with nothing but the standard library."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, head = 8, b"", None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, colour, _, _, interlace = head
    if (depth, colour, interlace) != (8, 6, 0):
        raise ValueError("not 8-bit RGBA without interlace: %r" % (head,))
    raw, stride, rows, prev = zlib.decompress(idat), 4 * w, [], bytearray(4 * w)
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a, b, c = line[i - 4] if i >= 4 else 0, prev[i], prev[i - 4] if i >= 4 else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
            elif f != 0:
                raise ValueError("filter %d" % f)
        rows.append(bytes(line))
        prev = line
    return w, h, rows


class TheLogoOfTheStart(unittest.TestCase):
    """image/plymouth: the picture a unit shows while it starts is the SmartSPOT badge of the dashboard page above the
    RF.Guru wordmark, and nothing else. The badge is drawn by make-logo.py from web/index.html, the wordmark is the
    owner's (rfguru-wordmark.png), and compose-lockup.py (Pillow, on a workstation) puts the two together into
    smartspot/logo.png; image/PROVENANCE.md says where each comes from."""
    DIR = os.path.join(os.path.dirname(HERE), "plymouth")
    PAGE = os.path.join(os.path.dirname(os.path.dirname(HERE)), "web", "index.html")
    BADGE = "f05dc45cf8b7389ad8f0e8bba23151731e317d394c429eba4260199b4002579c"        # what make-logo.py draws: the lockup was made of it
    WORDMARK = "7671d0b911e9013e235de16d9ab9e291e55a7c5cfcae038ddad53d6e709d0282"     # rfguru-wordmark.png, as the owner gave it
    LOCKUP = "110d27090079adb45124c14fc743d878201a81fd0155e04ee39ab4547c51483a"       # smartspot/logo.png, composed with Pillow 13.0.0

    def tool(self, name="make-logo.py"):
        spec = importlib.util.spec_from_file_location(name[:-3].replace("-", "_"), os.path.join(self.DIR, name))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def read(self, *path):
        with open(os.path.join(self.DIR, *path), "rb") as f:
            return f.read()

    def test_the_lockup_is_the_badge_above_the_wordmark(self):
        data = self.read("smartspot", "logo.png")
        self.assertEqual(hashlib.sha256(data).hexdigest(), self.LOCKUP, "logo.png is not the lockup compose-lockup.py made: make it again, and say so here")
        self.assertEqual(struct.unpack(">IIBBBBB", data[16:29]), (512, 512, 8, 6, 0, 0, 0), "512 pixels each way, 8 bits, with transparency")
        w, h, rows = rgba_rows(data)
        px = lambda x, y: tuple(rows[y][4 * x:4 * x + 4])              # noqa: E731
        used = [y for y in range(h) if any(rows[y][3::4])]
        marks = [[used[0], used[0] + 1]]
        for y in used[1:]:
            if y == marks[-1][1]:
                marks[-1][1] = y + 1
            else:
                marks.append([y, y + 1])
        self.assertEqual(len(marks), 2, "two marks, one above the other: %s" % marks)
        (top, end), (under, bottom) = marks
        self.assertEqual(under - end, 22, "with 22 transparent rows between them")
        self.assertLessEqual(abs(top - (h - bottom)), 1, "in the middle, from top to bottom")
        for y0, y1 in marks:
            xs = [x for y in range(y0, y1) for x in range(w) if rows[y][4 * x + 3]]
            self.assertEqual((min(xs), max(xs) + 1), (51, 461), "each 410 pixels wide, in the middle")
        self.assertEqual(end - top, 410, "the badge is square")
        opaque = lambda y0, y1: {tuple(rows[y][4 * x:4 * x + 3]) for y in range(y0, y1) for x in range(w) if rows[y][4 * x + 3] == 255}   # noqa: E731
        badge, words = opaque(top, end), opaque(under, bottom)
        self.assertLessEqual({(0xF9, 0xB9, 0x34), (0x6B, 0x53, 0x27)}, badge, "the badge's glyph and outline, in the page's colours")
        self.assertLessEqual({(241, 241, 241), (239, 193, 37)}, words, "the wordmark's letters and its sign")
        self.assertNotIn((241, 241, 241), badge)
        self.assertNotIn((0x12, 0x15, 0x1A), badge, "the badge's dark tile is not drawn: the screen's own dark is behind it")
        self.assertEqual(px(256, (top + end) // 2), (0xF9, 0xB9, 0x34, 255), "the spot in the middle of the badge")
        self.assertEqual(px(51 + 410 * 36 // 96, top + 410 * 36 // 96), (0, 0, 0, 0), "between the spot and the link: transparent")
        self.assertEqual(px(256, top), (0x6B, 0x53, 0x27, 255), "the outline at the top")
        self.assertEqual(px(51, top), (0, 0, 0, 0), "outside of its round corners there is nothing")

    def test_the_wordmark_is_the_owners_as_given(self):
        data = self.read("rfguru-wordmark.png")
        self.assertEqual(hashlib.sha256(data).hexdigest(), self.WORDMARK)
        self.assertEqual(struct.unpack(">IIBB", data[16:26]), (1431, 283, 8, 6))

    def test_the_lockup_comes_out_of_compose_lockup_byte_for_byte(self):
        """Only with the Pillow it was made with: another one may resample or compress otherwise (the hash above holds
        the picture in any case)."""
        try:
            import PIL                                                  # pylint: disable=import-outside-toplevel
            from PIL import Image                                       # pylint: disable=import-outside-toplevel
        except ImportError:
            self.skipTest("no Pillow here: compose-lockup.py is run on a workstation")
        if PIL.__version__ != "13.0.0":
            self.skipTest("Pillow %s, not the 13.0.0 the lockup was made with" % PIL.__version__)
        import io                                                       # pylint: disable=import-outside-toplevel
        tool = self.tool()
        with open(self.PAGE, encoding="utf-8") as f:
            badge = tool.png(tool.draw(tool.shapes(f.read())))
        out = io.BytesIO()
        self.tool("compose-lockup.py").compose(Image.open(io.BytesIO(badge)), Image.open(io.BytesIO(self.read("rfguru-wordmark.png")))).save(
            out, format="PNG", optimize=True)
        self.assertEqual(hashlib.sha256(out.getvalue()).hexdigest(), self.LOCKUP)

    def test_the_badge_is_the_logo_of_the_page_byte_for_byte(self):
        tool = self.tool()
        with open(self.PAGE, encoding="utf-8") as f:
            shapes = tool.shapes(f.read())
        data = tool.png(tool.draw(shapes))
        self.assertEqual(hashlib.sha256(data).hexdigest(), self.BADGE,
                         "the page's logo is another one now: draw it, make the lockup again with compose-lockup.py, and say so here")
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">IIBBBBB", data[16:29]), (tool.SIZE, tool.SIZE, 8, 6, 0, 0, 0), "8 bits, with transparency")
        rows = tool.draw(shapes, 96)
        px = lambda x, y: tuple(rows[y][4 * x:4 * x + 4])              # noqa: E731
        self.assertEqual(px(0, 0), (0, 0, 0, 0), "outside of its round corners there is nothing")
        self.assertEqual(px(95, 95), (0, 0, 0, 0))
        self.assertEqual(px(48, 0), (0x6B, 0x53, 0x27, 255), "the outline")
        self.assertEqual(px(48, 8), (0x12, 0x15, 0x1A, 255), "the tile")
        self.assertEqual(px(48, 48), (0xF9, 0xB9, 0x34, 255), "the spot")
        self.assertEqual(px(73, 22), (0xF9, 0xB9, 0x34, 255), "the upper half of the link goes through the upper right")
        self.assertEqual(px(22, 73), (0xF9, 0xB9, 0x34, 255), "and the lower half through the lower left")
        self.assertEqual(px(22, 22), (0x12, 0x15, 0x1A, 255))
        self.assertEqual(px(73, 73), (0x12, 0x15, 0x1A, 255))
        self.assertEqual(px(36, 36), (0x12, 0x15, 0x1A, 255), "between the spot and the link")

    def test_another_drawing_is_not_drawn_as_if_it_were_this_one(self):
        tool = self.tool()
        with open(self.PAGE, encoding="utf-8") as f:
            page = f.read()
        m = tool.MARKUP.search(page)
        svg = base64.b64decode(m.group(1)).decode("utf-8")
        for what, other in (("another shape", svg.replace("<circle", "<ellipse")), ("one more shape", svg.replace("</svg>", "<rect/></svg>")),
                            ("another kind of arc", svg.replace(" 0 0 1 ", " 0 1 1 ")), ("an arc that is no half circle", svg.replace("A20.506 20.506", "A30 30")),
                            ("a colour by name", svg.replace("#F9B934", "orange")), ("nothing", "")):
            with self.subTest(what=what), self.assertRaises(ValueError):
                tool.shapes(page.replace(m.group(1), base64.b64encode(other.encode()).decode()))
        with self.assertRaises(ValueError):
            tool.shapes(page.replace("smartspotLogoPreview", "anotherLogo"))
        with self.assertRaises(ValueError):
            tool.shapes(page.replace(m.group(1), "not base64 !!"))

    def test_the_theme_shows_that_picture_and_nothing_else(self):
        with open(os.path.join(self.DIR, "smartspot", "smartspot.plymouth"), encoding="ascii") as f:
            theme = f.read()
        with open(os.path.join(self.DIR, "smartspot", "smartspot.script"), encoding="ascii") as f:
            script = f.read()
        self.assertEqual(sorted(os.listdir(os.path.join(self.DIR, "smartspot"))), ["logo.png", "smartspot.plymouth", "smartspot.script"])
        for line in ("[Plymouth Theme]", "Name=SmartSPOT", "ModuleName=script", "[script]", "ImageDir=/usr/share/plymouth/themes/smartspot",
                     "ScriptFile=/usr/share/plymouth/themes/smartspot/smartspot.script"):
            self.assertIn(line, theme.splitlines())
        code = "\n".join(line for line in script.splitlines() if not line.startswith("#"))
        self.assertEqual(re.findall(r'Image\("([^"]+)"\)', code), ["logo.png"], "one picture")
        self.assertEqual(code.count("{"), code.count("}"))
        self.assertEqual(code.count("("), code.count(")"))
        for word in ("SetRefreshFunction", "SetDisplayPasswordFunction", "SetMessageFunction", "SetBootProgressFunction", "Text("):
            self.assertNotIn(word, code, "nothing moves and nothing is written")
        self.assertIn("Window.SetBackgroundTopColor(0.043, 0.051, 0.063);", code, "the dark of the pages: #0b0d10")
        self.assertEqual(hs.PALETTE[hs.BG], "0b0d10")
        self.assertEqual([round(int(hs.PALETTE[hs.BG][i:i + 2], 16) / 255, 3) for i in (0, 2, 4)], [0.043, 0.051, 0.063])
        with open(os.path.join(self.DIR, "smartspot-kms"), encoding="ascii") as f:
            hook = f.read()
        self.assertEqual(sorted(os.listdir(self.DIR)), ["compose-lockup.py", "make-logo.py", "rfguru-wordmark.png", "smartspot", "smartspot-kms"])
        self.assertTrue(hook.startswith("#!/bin/sh\n"))
        self.assertTrue(os.stat(os.path.join(self.DIR, "smartspot-kms")).st_mode & 0o111, "initramfs-tools runs a hook only when it may be run")
        does = [line.strip() for line in hook.splitlines() if line.strip() and not line.startswith("#")]
        self.assertEqual(does, ['PREREQ=""', 'prereqs() { echo "$PREREQ"; }', 'case "$1" in', "prereqs)", "prereqs", "exit 0", ";;", "esac",
                                ". /usr/share/initramfs-tools/hook-functions", "manual_add_modules vc4 i2c-brcmstb", "exit 0"],
                         "the display driver and the bus it waits for, and nothing for sound")
        for text in (theme, script, hook):
            self.assertNotIn("chrono", text.lower(), "its own theme, not another project's")
            self.assertNotIn("clock", text.lower())
            self.assertNotIn("snd", text.lower(), "sound never goes to HDMI")


if __name__ == "__main__":
    unittest.main()
