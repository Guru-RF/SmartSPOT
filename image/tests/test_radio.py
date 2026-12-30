#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The dashboard's Radio tab behind the setup pages: the channel, the two
levels, the calibration of one of them, the output test and the internal
parrot, for who has signed in with this unit's setup code and for nobody else.

  Model   radio.py's changes of the configuration, as text in, text out.
  Asked   the controller's requests (radio-get, -channel, -level, -squelch, -cal, -test, -parrot) with
          a stand-in for the hotspot program's socket: it answers as
          src/radioctl.c does (tests/radio/test_radio.c tests that one).
  Pages   the real pages over HTTP, as in test_links.py.

No radio, no sound card, nothing is keyed. The last two classes open sockets,
so they only run in the tests container without a network.
"""
import json
import os
import re
import socket
import stat
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apply, portal, radio                          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

TONES = ["67.0", "71.9", "74.4", "77.0", "79.7", "82.5", "85.4", "88.5", "91.5"]
LIMITS = {"uhf": [430000000, 440000000], "vhf": [144000000, 146000000]}
CONF = """# SmartSPOT: a card in use (every value here is made up)
[node]
callsign      = ON0TST-HS

[audio]
card          = hw:0
; capture_pct = 99
roger_beep    = on

[radio.main]                     # the one radio
serial_port   = /dev/ttyAMA0
freq_rx       = 434.925          # simplex
freq_tx       = 434.9250
bandwidth     = narrow
ctcss_tx      = 8                # 88.5
ctcss_rx      = 88.5
squelch       = 8
some_new_key  = kept as it is

[radio.second]
freq_rx       = 145.500

[control]
enabled       = on
"""


class Hotspot:
    """The socket of src/radioctl.c: a line in, a line of JSON out."""

    def __init__(self, path):
        self.lines, self.say, self.lock = [], {}, threading.Lock()
        self.ch = [434925000, 434925000, 0, 8]
        self.levels = {"input": 20, "output": 77}
        self.testing, self.mode, self.keyed = "", "", 0
        self.single = False                         # the program from before there were two test tones
        self.slow = {}                              # s: how long it takes to answer this
        self.cal, self.phase, self.to, self.why, self.was, self.stuck = "", "over", 31, "", None, False
        self.smeter = {"profile": "dummy", "lo": 79, "hi": 100}
        self.band, self.before = "auto", False      # before: the program from before there was a word about the band
        self.policy = "default"                     # [audio] output_test: left out; "on", "off" written; None: the program from before that word
        self.allowed = True                         # ...which said only this: whether there may be one
        self.fw, self.whole, self.board, self.codec = "SA818PRO_V1.1", True, "none", "WM8960"     # whole None: from before that word
        self.parrot, self.no_parrot = False, False  # armed; no_parrot: the program from before the Radio tab could arm it
        self.sq, self.no_squelch = 8, False         # the module's squelch level; no_squelch: the program from before it was set here
        # the tones in software (src/radioctl.c: ctcss, ctcss-set); no_ctcss: the program from before there were any
        self.ct, self.no_ctcss = {"software": True, "map": True, "announce": True, "announce_follow": False, "announce_tone": "radio", "entries": []}, False
        self.ct_links = [{"link": "svxlink", "name": "be.svx.link"}, {"link": "brandmeister", "name": "brandmeister", "note": "made-up-extra"}]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.s = socket.socket(socket.AF_UNIX)
        self.s.bind(path)
        self.s.listen(8)
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()

    def _run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            with c:
                line = c.makefile("rb").readline().decode().rstrip("\n")
                with self.lock:
                    wait = self.slow.get(line.split(" ")[0], 0)
                time.sleep(wait)
                with self.lock:
                    self.lines.append(line)
                    ans = self.answer(line.split())
                try:
                    c.sendall((ans if isinstance(ans, str) else json.dumps(ans)).encode() + b"\n")
                except OSError:
                    pass

    def radio(self):
        r = {"rx_hz": self.ch[0], "tx_hz": self.ch[1], "wide": bool(self.ch[2]),
             "tx_tone": (["off"] + TONES)[self.ch[3]], "rx_tone_set": True, "squelch": self.sq, "min_hz": 430000000,
             "max_hz": 440000000, "own_limits": False, "tones": TONES, "serial": "made-up-extra"}
        if self.before:
            return dict(r, module="SA818_V5.0", band="uhf")
        band, said = (self.band, "manual") if self.band != "auto" else ("vhf", "channel") if self.ch[0] < 300000000 else ("uhf", "default")
        r["min_hz"], r["max_hz"] = LIMITS[band]
        r = dict(r, firmware=self.fw, band=band, band_set=self.band, band_from=said, board_band=self.board, limits=LIMITS)
        return r if self.whole is None else dict(r, firmware_whole=self.whole)

    def may(self):
        return self.allowed if self.policy is None else self.policy != "off"

    def answer(self, w):
        if w[0] in self.say:
            a = self.say[w[0]]
            a = a.pop(0) if isinstance(a, list) else a
            if a is not None:
                return a
        if w[0] == "get":
            lv = [dict(value=self.levels[k], min=0, max=m, unit="percent", key=key, db=None, db_step=None)
                  for k, m, key in (("input", 100, "capture_pct"), ("output", 81, "headphone_pct"))]
            return {"ok": True, "radio": self.radio(),
                    "audio": {"codec": self.codec, "input": lv[0], "output": lv[1], "voice_gate": True},
                    "smeter": dict(self.smeter, note="made-up-extra"),
                    "test": dict({"allowed": self.may(), "max_ms": 5000, "left_ms": 0 if not self.testing else 3000 if self.single else 290000, "ended": ""},
                                 **({} if self.single else {"most_ms": 300000, "mode": self.mode}), **({} if self.policy is None else {"policy": self.policy})),
                    "cal": {"on": self.phase != "over" or self.stuck, "stuck": self.stuck}, "quiet": not self.testing,
                    **({} if self.no_parrot else {"parrot": {"armed": self.parrot, "playing": False, "note": "made-up-extra"}})}
        if w[0] == "channel":
            if self.before and len(w) > 5:
                return {"ok": False, "error": "Bad request"}
            new, band = [int(x) for x in w[1:5]], w[5] if len(w) > 5 else self.band
            lo, hi = LIMITS["vhf" if band == "vhf" or band == "auto" and self.ch[0] < 300000000 and new[0] < 300000000 else "uhf"]
            if not all(lo <= x <= hi for x in new[:2]):
                return {"ok": False, "error": "This radio may be set from %.4f to %.4f MHz" % (lo / 1e6, hi / 1e6)}
            moved, changed, self.ch, self.band = new != self.ch, new != self.ch or band != self.band, new, band
            return {"ok": True, "changed": True, "read_back": True, "output_followed": True} if moved else \
                   {"ok": True, "changed": True, "retuned": False} if changed else {"ok": True, "changed": False}
        if w[0] == "squelch" and not self.no_squelch:
            if len(w) != 2 or not re.fullmatch(r"[0-8]", w[1]):
                return {"ok": False, "error": "Bad request"}
            changed, self.sq = int(w[1]) != self.sq, int(w[1])
            return {"ok": True, "changed": True, "read_back": True, "output_followed": True, "squelch": self.sq} if changed else \
                   {"ok": True, "changed": False, "squelch": self.sq}
        if w[0] == "ctcss" and len(w) == 1 and not self.no_ctcss:
            return {"ok": True, "ctcss": dict(self.ct, radio_tone=(["off"] + TONES)[self.ch[3]], level_db=-16.0, links=self.ct_links, note="made-up-extra")}
        if w[0] == "ctcss-set" and not self.no_ctcss:
            if len(w) < 4 or w[1] not in ("0", "1") or w[2] not in ("0", "1") or not re.fullmatch(r"radio|[0-9]{1,2}", w[3]):
                return {"ok": False, "error": "Bad request"}
            if w[3] != "radio" and int(w[3]) > len(TONES):
                return {"ok": False, "error": "That is no tone of the list"}
            follow = w[4:5] == ["follow"]
            entries = []
            for x in w[5:] if follow else w[4:]:
                m = re.fullmatch(r"([0-9]{1,2}):([a-z0-9]{1,31}):([0-9]{1,10})", x)
                if not m:
                    return {"ok": False, "error": "Bad request"}
                if not 1 <= int(m.group(1)) <= len(TONES):
                    return {"ok": False, "error": "That is no tone of the list"}
                entries.append({"tone": TONES[int(m.group(1)) - 1], "link": m.group(2), "tg": int(m.group(3))})
            new = dict(self.ct, map=w[1] == "1", announce=w[2] == "1", announce_follow=follow,
                       announce_tone="radio" if w[3] == "radio" else (["off"] + TONES)[int(w[3])], entries=entries)
            changed, self.ct = new != self.ct, new
            return {"ok": True, "changed": changed}
        if w[0] == "level":
            self.levels[w[1]] = int(w[2])
            return {"ok": True, "changed": True, "key": "x", "value": int(w[2])}
        if w[0] == "smeter":
            changed, self.smeter["profile"] = w[1] != self.smeter["profile"], w[1]
            return {"ok": True, "changed": changed, "key": "smeter_notenna2", "value": "true" if w[1] == "dummy" else "false"}
        if w[0] in ("listen", "remote"):
            return {"ok": True}
        if w[0] == "parrot" and not self.no_parrot and w[1:] in (["on"], ["off"]):
            if w[1] == "on" and not self.parrot and self.testing:
                return {"ok": False, "error": "The output test is on: stop it first"}
            changed, self.parrot = self.parrot != (w[1] == "on"), w[1] == "on"
            return {"ok": True, "changed": changed, "armed": self.parrot}
        if w[0] == "test-start":
            if self.single and len(w) > 2:
                return {"ok": False, "error": "Bad request"}
            if not self.may():
                return {"ok": False, "error": "The output test is switched off on this unit ([audio] output_test)"}
            if self.testing:
                return {"ok": False, "error": "The output test is on: stop it first"}
            self.testing, self.mode, self.keyed = w[1], w[2] if len(w) > 2 else "one", self.keyed + 1
            return {"ok": True, "mode": self.mode, "left_ms": 300000} if len(w) > 2 else {"ok": True, "left_ms": 5000}
        if w[0] == "test-keep":
            return {"ok": True, "mode": self.mode, "left_ms": 287500} if w[1] == self.testing else {"ok": True, "left_ms": 0, "ended": "it was stopped"}
        if w[0] == "test-stop":
            self.testing = self.mode = ""
            return {"ok": True, "left_ms": 0}
        if w[0] == "cal-start":
            self.cal, self.phase, self.why, self.was = w[1], "wait", "", self.levels["input"]
            return {"ok": True, "phase": "wait", "left_ms": 30000, "measure_ms": 20000}
        if w[0].startswith("cal-") and w[1] != self.cal:
            return {"ok": False, "error": "There is no such calibration (any more)"}
        if w[0] == "cal-keep":
            if self.phase in ("wait", "measure"):
                return {"ok": True, "phase": self.phase, "left_ms": 12345, "voice_ms": 900, "need_ms": 1500, "downs": 2, "gain": 56}
            if self.why:
                return {"ok": True, "phase": "over", "why": self.why, "stuck": self.stuck}
            return {"ok": True, "phase": self.phase, "why": "", "from": self.was, "to": self.to, "loud_db": -20.3}
        if w[0] == "cal-apply":
            self.levels["input"], self.phase = self.to, "set"
            return {"ok": True, "key": "capture_pct", "value": self.to}
        if w[0] == "cal-done":
            self.phase = "over"
            return {"ok": True}
        if w[0] == "cal-stop":
            if self.phase != "over":
                self.levels["input"], self.phase, self.why = self.was, "over", "Cancelled"
            return {"ok": True}
        return {"ok": False, "error": "Bad request" if w[0] in ("parrot", "squelch", "ctcss", "ctcss-set") else "not known"}

    def asked(self):
        """Everything but looking."""
        with self.lock:
            return [x for x in self.lines if x not in ("get", "ctcss")]


def card(tc, b, text=CONF):
    path = b.env.node_conf
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o640)
    tc.hot = Hotspot(b.env.p(radio.SOCKET))
    tc.addCleanup(tc.hot.close)
    return path


def lines_changed(old, new):
    a, b = old.split("\n"), new.split("\n")
    return [x for x in a if x not in b], [x for x in b if x not in a]


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Model(unittest.TestCase):
    def put(self, text, rx="434.9250", tx="434.9250", bw="0", tone="88.5"):
        return radio._put(text, "radio.main", (("freq_rx", rx), ("freq_tx", tx), ("bandwidth", bw), ("ctcss_tx", tone)),      # pylint: disable=protected-access
                          radio._same_channel(TONES))                                                                        # pylint: disable=protected-access

    def test_what_is_so_already_is_not_written(self):
        self.assertEqual(self.put(CONF), CONF, "434.925, narrow and tone 8 are 434.9250, 0 and 88.5")

    def test_a_change_is_that_line_and_no_other(self):
        new = self.put(CONF, rx="433.4500", bw="1")
        old_lines, new_lines = lines_changed(CONF, new)
        self.assertEqual(len(old_lines), 2)
        self.assertTrue(new_lines[0].startswith("freq_rx       = 433.4500") and new_lines[0].endswith("# simplex"), new_lines)
        self.assertEqual(new_lines[1], "bandwidth     = 1")
        for kept in ("ctcss_rx      = 88.5", "squelch       = 8", "some_new_key  = kept as it is", "freq_rx       = 145.500"):
            self.assertIn(kept, new)

    def test_a_key_that_is_not_there_is_put_in_its_section(self):
        text = CONF.replace("ctcss_tx      = 8                # 88.5\n", "")
        new = self.put(text, tone="71.9")
        self.assertEqual(lines_changed(text, new), ([], ["ctcss_tx = 71.9"]))
        sect = new[new.index("[radio.main]"):new.index("[radio.second]")]
        self.assertIn("ctcss_tx = 71.9", sect)

    def test_the_last_line_of_a_key_counts(self):
        text = CONF.replace("squelch       = 8", "freq_rx = 433.0000\nsquelch       = 8")
        self.assertEqual(lines_changed(text, self.put(text)), (["freq_rx = 433.0000"], ["freq_rx = 434.9250"]), "the last line is the one that is changed")

    def test_which_radio(self):
        self.assertEqual(radio._section(CONF), "radio.main")                # pylint: disable=protected-access
        self.assertEqual(radio._section("[radio.empty]\n" + CONF), "radio.main")   # pylint: disable=protected-access
        with self.assertRaises(Refused):
            radio._section("[radio]\nfreq_rx = 434.0\n; [radio.x]\n")       # pylint: disable=protected-access

    def test_the_page(self):
        web = {}
        for name in ("index.html", "app.js", "style.css"):
            with open(os.path.join(test_dash.SOURCE_WEB, name), encoding="utf-8") as f:
                web[name] = f.read()
        js, page = web["app.js"], web["index.html"]
        tabs = [x.split('"')[1] for x in page.split("data-page=")[1:]]
        self.assertEqual(tabs, ["control", "links", "buttons", "dtmf", "ctcss", "radio", "system", "update"])
        self.assertIn('aria-current="page">Dashboard</a><a href="/setup/">System</a>', page)
        self.assertNotIn("ctcss_rx", js, "an RX tone is shown or set somewhere")
        # the squelch level, in its own panel and nowhere else on the page: a slider of whole steps from 1 to 8, and its button
        panel = page.split('<section class="panel" id="sqPanel">', 1)[1].split("</section>", 1)[0]
        self.assertEqual(page.lower().count("squelch"), panel.lower().count("squelch"))
        self.assertIn('<input type="range" id="sqLevel" min="1" max="8" step="1" value="8">', panel)
        self.assertIn('<button class="go" id="btnSquelch">Apply squelch</button>', panel)
        self.assertEqual(js.count("radioSave('squelch'"), 1)
        guest = js.split("function guestStart()", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("$('page-radio').remove();", guest)
        self.assertIn("document.querySelector('.tab[data-page=radio]').remove();", guest)
        self.assertIn("body.guest .tab[data-page=radio], body.guest #page-radio { display: none !important; }", web["style.css"])
        # the transmitter: one place, behind a real click on one of two buttons and the box that was ticked for it (what they do: tests/web/tone_test.js)
        self.assertEqual((js.count("'test-start'"), js.count("testClick(")), (1, 3))
        click = js.split("function testClick(mode, e) {", 1)[1].split("\n}\n", 1)[0]
        self.assertLess(click.index("if (!e.isTrusted || testOn() || radioBusy || calId || calAsked || !RAD || RAD.cal || !RAD.test.allowed || RAD.test.mode !== '' || !$('testReady').checked) return;"),
                        click.index("'test-start'"))
        self.assertIn("window.addEventListener('pagehide', () => testStop(true));", js)
        self.assertNotIn("checked", page.split('id="testReady"')[1].split(">")[0])
        self.assertEqual((page.count(">Send tone</button>"), page.count(">Send 2 tone</button>")), (1, 1))
        for gone in ("It sets how strongly the transmitter is modulated", "The test tone is switched off on this unit", "output_test"):
            self.assertNotIn(gone, page + js)
        modes = js.split("const TONES = {", 1)[1].split("};", 1)[0]
        self.assertEqual([x.split("'")[-2] for x in modes.split("]")[:2]], [x.replace("and", "+") for x in radio.TONES.values()], "the page and the unit mean the same tones")

    def test_the_page_calibrates_when_somebody_clicks(self):
        with open(os.path.join(test_dash.SOURCE_WEB, "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertEqual(js.count("'cal-start'"), 1)
        click = js.split("$('btnCal').onclick", 1)[1].split("\n};\n", 1)[0]
        self.assertLess(click.index("if (!e.isTrusted ||"), click.index("'cal-start'"))
        self.assertIn("window.addEventListener('pagehide', () => calStop(true));", js)
        part = js.split("/* the calibration of the input gain.", 1)[1].split("/* the output test:", 1)[0]
        for word in ("'level'", "btnInput", "'test-", "getUserMedia", "MediaRecorder"):
            self.assertNotIn(word, part, "the page sets, sends or records something itself")

    def test_the_page_has_one_audio_meter_and_plays_when_somebody_clicks(self):
        web = {}
        for name in ("index.html", "app.js"):
            with open(os.path.join(test_dash.SOURCE_WEB, name), encoding="utf-8") as f:
                web[name] = f.read()
        js, page = web["app.js"], web["index.html"]
        self.assertEqual((page.count('class="aud"'), page.count('id="audPlot"'), page.count('class="smeter"')), (1, 1, 1))
        control = page.split('<div id="page-control"', 1)[1].split('<div id="page-', 1)[0]
        self.assertRegex(control, r'id="smeterVal">[^<]*</span>\s*</div>\s*<div class="aud" ', "not right under the S-meter")
        # what it says is of what comes in or of what is transmitted, whichever there is: nobody has to choose; silent; nothing there switches the picture off
        self.assertIn('<b id="audSide">Input</b>', control)
        self.assertNotRegex(control.split('<div class="aud" ', 1)[1].split("</section>", 1)[0], r"<input|<select|<label")
        self.assertIn('id="audState" role="status">muted</span><button id="btnListen">Listen</button>', control)
        # the one way to sound: a real click; and no way at all from the browser's microphone
        self.assertEqual((js.count("audListen("), js.count("radioPost('listen'")), (2, 1))          # what it is, and the click
        click = js.split("$('btnListen').onclick", 1)[1].split("\n};\n", 1)[0]
        self.assertLess(click.index("if (!e.isTrusted) return;"), click.index("new AudioContext("))
        self.assertEqual(js.count("new AudioContext("), click.count("new AudioContext("))
        for word in ("getUserMedia", "mediaDevices", "MediaRecorder", "createMediaStream", "<audio", "autoplay"):
            self.assertNotIn(word, js + page)
        guest = js.split("function guestStart()", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("$('btnListen').remove(); $('audSign').hidden = false;", guest)
        self.assertIn("fetch('/dashboard/meter', { cache: 'no-store', credentials: 'omit' })", js)

    def test_the_page_says_what_the_s_meter_is_read_for(self):
        with open(os.path.join(test_dash.SOURCE_WEB, "index.html"), encoding="utf-8") as f:
            page = f.read()
        tab = page.split('<div id="page-radio"', 1)[1]
        choice = tab.split('id="smProfile"', 1)[1].split("</select>", 1)[0]
        self.assertRegex(choice, r'(?s)^[^>]*>\s*<option value="dummy"[^>]*>Dummy load[^<]*</option>\s*<option value="external"[^>]*>External antenna[^<]*</option>\s*$')
        self.assertEqual(page.count('id="smProfile"'), 1)

    def test_the_page_calls_a_firmware_a_firmware_and_offers_the_band(self):
        web = {}
        for name in ("index.html", "app.js"):
            with open(os.path.join(test_dash.SOURCE_WEB, name), encoding="utf-8") as f:
                web[name] = f.read()
        js, page = web["app.js"], web["index.html"]
        tab = page.split('<div id="page-radio"', 1)[1]
        self.assertRegex(tab, r"<dt>Firmware, as the module reports it</dt>\s*<dd id=\"radioFw\">")
        self.assertRegex(tab, r"<dt>Hardware model</dt>\s*<dd id=\"radioModel\">Unknown")
        self.assertIn("$('radioModel').textContent = r.model || MODEL_UNKNOWN;", js)
        self.assertNotIn("RF.Guru Hotspot", js + page, "the page names no hardware of itself: the unit does (radio.py)")
        self.assertNotRegex(js, r"r\.module\b", "the name of a firmware shown as the module")
        choice = tab.split('id="chBand"', 1)[1].split("</select>", 1)[0]
        self.assertRegex(choice, r'(?s)^[^>]*>\s*<option value="auto">Auto</option>\s*<option value="uhf">UHF[^<]*</option>\s*<option value="vhf">VHF[^<]*</option>\s*$')
        self.assertEqual(page.count('id="chBand"'), 1)
        for text in (page, js):                         # no pin says it, so nothing here may say so
            self.assertNotIn("strap", text.lower())

    def test_taking_a_line_out_again(self):
        text = CONF + "[audio]\ncapture_pct = 5\n"
        self.assertEqual(radio._without(text, "audio", "capture_pct"), CONF + "[audio]\n")       # pylint: disable=protected-access
        self.assertEqual(radio._without(CONF, "audio", "capture_pct"), CONF)                    # pylint: disable=protected-access

    def test_frequencies(self):
        for text, hz in (("434.925", 434925000), ("434", 434000000), ("434.00625", 434006250), ("145.5", 145500000)):
            self.assertEqual(radio._hz(text), hz)                           # pylint: disable=protected-access
            self.assertEqual(radio._hz(radio._mhz(hz)), hz)                 # pylint: disable=protected-access
        for bad in ("", "x", "434,925", "4349250000", "434.", ".5", "-434.9", "434.9250000", "4e2", " 434.9", "434.9\n", "٤٣٤.9", None, 434.9, True):
            self.assertIsNone(radio._hz(bad), repr(bad))                    # pylint: disable=protected-access


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Asked(unittest.TestCase):
    def setUp(self):
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.b.boot()
        self.path = card(self, self.b)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def channel(self, rx="434.9250", tx="434.9250", wide=False, tone="88.5", **band):
        return self.b.ask(dict({"op": "radio-channel", "rx": rx, "tx": tx, "wide": wide, "tone": tone}, **band))

    def level(self, which, value):
        return self.b.ask({"op": "radio-level", "which": which, "value": value})

    def test_looking_changes_nothing_and_tells_only_what_it_should(self):
        a = self.b.ask({"op": "radio-get"})
        self.assertEqual(sorted(a), ["audio", "cal", "cal_stuck", "ctcss", "defaults", "ok", "parrot", "quiet", "radio", "smeter", "test"])
        self.assertEqual(a["ctcss"], {"software": True, "map": True, "announce": True, "announce_follow": False, "announce_tone": "radio", "radio_tone": "88.5", "tones": TONES,
                                      "links": [{"link": "svxlink", "name": "be.svx.link"}, {"link": "brandmeister", "name": "brandmeister"}], "entries": []})
        self.assertEqual((a["defaults"]["id"], a["defaults"]["why"]), ("", radio.NO_MODEL), "none for this hardware (test_defaults.py)")
        self.assertEqual(a["parrot"], {"armed": False, "playing": False})
        self.assertEqual(a["smeter"], {"profile": "dummy", "lo": 79, "hi": 100})
        self.assertEqual(sorted(a["radio"]), ["band", "band_from", "band_set", "board_band", "firmware", "limits", "max_hz", "min_hz", "model", "own_limits",
                                              "rx_hz", "rx_tone_set", "squelch", "tones", "tx_hz", "tx_tone", "wide"])
        self.assertEqual(a["radio"]["squelch"], 8)
        self.assertEqual((a["radio"]["model"], a["test"]["policy"], a["test"]["allowed"]), ("", "default", True))
        self.assertEqual((a["radio"]["tx_tone"], a["radio"]["rx_hz"], a["audio"]["input"]["value"]), ("88.5", 434925000, 20))
        self.assertEqual((self.read(), self.hot.asked()), (CONF, []))

    def test_a_channel_is_set_then_kept(self):
        before = len(self.b.world.calls)
        a = self.channel("433.4500", "434.0500", True, "off")
        self.assertEqual(a, {"ok": True, "changed": True, "read_back": True, "output_followed": True})
        self.assertEqual(self.hot.asked(), ["channel 433450000 434050000 1 0"])
        new = self.read()
        self.assertEqual([x.split("#")[0].split("=")[1].strip() for x in lines_changed(CONF, new)[1]], ["433.4500", "434.0500", "1", "off"])
        self.assertIn("ctcss_rx      = 88.5\nsquelch       = 8\n", new, "the owner's RX tone and squelch stay")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual([c for c, _ in self.b.world.calls[before:]], [], "a program was run for it")
        self.assertTrue(any(x.startswith("radio: 433.4500 / 434.0500 MHz, wide, tone off") for x in self.b.logs))

    def test_the_same_again_writes_nothing(self):
        self.assertEqual(self.channel()["changed"], False)
        self.assertEqual((self.read(), self.hot.ch), (CONF, [434925000, 434925000, 0, 8]))
        self.assertEqual(self.level("input", 20), {"ok": True, "changed": False, "value": 20})
        self.assertEqual(self.read(), CONF, "a level that is so is not pinned down in the file")
        self.assertNotIn("level input 20", self.hot.asked())

    def test_what_the_hotspot_program_refuses_is_not_written(self):
        for kw in ({"rx": "145.5000", "tx": "145.5000"}, {"tx": "446.0000"}):
            a = self.channel(**kw)
            self.assertEqual((a["ok"], "430.0000 to 440.0000" in a["error"]), (False, True))
        self.hot.say["level"] = {"ok": False, "error": "The sound card did not take it"}
        self.assertEqual(self.level("output", 50), {"ok": False, "error": "The sound card did not take it"})
        self.assertEqual(self.read(), CONF)

    def test_bad_requests_are_not_passed_on(self):
        for kw in ({"rx": "434.9250\nlevel output 9"}, {"rx": 434.9}, {"tx": ""}, {"wide": 1}, {"wide": "true"}, {"tone": "88.6"}, {"tone": 8},
                   {"tone": "off\n"}, {"tone": None}, {"tone": ["off"]}):
            self.assertEqual(self.channel(**kw)["ok"], False, kw)
        for which, value in (("input", 101), ("input", -1), ("output", 82), ("input", "20"), ("input", 20.5), ("input", True), ("alc", 1), (None, 1),
                             ("input 5\ntest-start", 1)):
            self.assertEqual(self.level(which, value)["ok"], False, (which, value))
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))

    def test_levels(self):
        self.assertEqual(self.level("input", 25), {"ok": True, "changed": True, "value": 25})
        self.assertEqual(self.level("output", 70)["ok"], True)
        self.assertEqual(self.hot.asked(), ["level input 25", "level output 70"])
        self.assertEqual(lines_changed(CONF, self.read()), ([], ["headphone_pct = 70", "capture_pct = 25"]))
        self.assertIn("; capture_pct = 99", self.read())
        self.level("input", 26)
        self.assertEqual(self.read().count("\ncapture_pct = "), 1)

    def ti(self, **output):
        """The next looks find a TLV320AIC3204: its output level as the program says it, the line-out driver at 0 dB unless output says more."""
        good = self.hot.answer(["get"])
        self.hot.say["get"] = dict(good, audio=dict(good["audio"], codec="tlv320aic3204", output=dict(
            {"value": 6, "min": 0, "max": 18, "unit": "steps", "key": "ti_lo_gain", "db": 0.0, "db_step": 1.0}, **output)))

    def test_the_transmit_level_of_the_ti_codec_is_its_line_out_driver(self):
        """ti_lo_gain, 0 to 18: -6 to +12 dB. The digital volume of the converter (ti_output) is not asked for, and what the file says of it,
        or of the ceiling it once had, neither counts nor changes."""
        self.ti()
        for had in ("", "ti_output = 125\nti_output_max = 139\n", "ti_output = 104\n", "ti_output_max = 0\n"):
            text = CONF.replace("[audio]\n", "[audio]\n" + had)
            for value in (0, 5, 7, 18):
                with self.subTest(had=had, value=value):
                    with open(self.path, "w", encoding="utf-8") as f:
                        f.write(text)
                    self.hot.lines.clear()
                    self.assertEqual(self.level("output", value), {"ok": True, "changed": True, "value": value})
                    self.assertEqual((self.hot.asked(), lines_changed(text, self.read())), (["level output %d" % value], ([], ["ti_lo_gain = %d" % value])))
        kept = self.read()
        self.hot.lines.clear()
        for value in (-1, 19, 35, 125, 127, 139):           # past +12 dB, the end of the control, and what were steps of the converter
            self.assertEqual(self.level("output", value), {"ok": False, "error": "The level goes from 0 to 18"}, value)
        self.assertEqual((self.hot.asked(), self.read()), ([], kept))

    def test_a_program_from_before_is_not_given_a_step_it_takes_for_another(self):
        """Brought up to date and not started again yet: what it has as the output level is the digital volume of the converter, where 6 is
        -60.5 dB and 18 is -54.5 dB. It is not asked, the page has no slider for it, and the file stays."""
        self.ti(value=125, max=139, key="ti_output", db=-1.0, db_step=0.5)
        self.assertIsNone(self.b.ask({"op": "radio-get"})["audio"]["output"])
        for value in (6, 18, 124, 125):
            self.assertEqual(self.level("output", value), {"ok": False, "error": radio.OLD}, value)
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))
        self.assertEqual(self.level("input", 25)["ok"], True, "the other level is what it was")

    def test_the_numbers_that_the_program_has_as_well(self):
        src = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "src")
        for name, what, here in (("engine.h", r"#define ENGINE_TEST_MS +([0-9]+)", radio.TEST_MAX),
                                 ("config.h", r"#define TI_OUTPUT_STEP +([0-9]+)", radio.UNSAID["ti_output"]),
                                 ("config.h", r"#define TI_LO_GAIN_0DB +([0-9]+)", radio.UNSAID["ti_lo_gain"])):
            with open(os.path.join(src, name), encoding="utf-8") as f:
                self.assertEqual([int(x) for x in re.findall(what, f.read())], [here], name)
        with open(os.path.join(src, "config.c"), encoding="utf-8") as f:
            text = f.read()
        for key, word in (("ti_output", "TI_OUTPUT_STEP"), ("ti_lo_gain", "TI_LO_GAIN_0DB")):       # what no line means
            self.assertEqual(re.findall(r"cfg->audio\.%s += ([^;]+);" % key, text), [word])

    def test_a_level_key_that_is_none_is_no_level(self):
        a = {"ok": True, "radio": {"rx_hz": 1, "tx_hz": 1, "min_hz": 1, "max_hz": 1}, "test": {"max_ms": 1, "left_ms": 0},
             "audio": {"output": {"value": 1, "min": 0, "max": 9, "unit": "percent", "key": "enabled"}}}
        self.hot.say["get"] = a
        self.assertIsNone(self.b.ask({"op": "radio-get"})["audio"]["output"])
        self.assertEqual(self.level("output", 2)["ok"], False)
        self.assertEqual(self.read(), CONF)

    def test_when_it_cannot_be_written_the_radio_gets_back_what_it_had(self):
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.channel("433.4500")
            self.assertEqual(a["ok"], False)
            self.assertIn("No space left on device", a["error"])
            self.assertIn("again what it had", a["error"])
            self.assertEqual(self.hot.ch, [434925000, 434925000, 0, 8])
            self.assertIn("again what it had", self.level("input", 40)["error"])
            self.assertEqual(self.hot.levels["input"], 20)
            self.hot.say["level"] = [None, {"ok": False, "error": "busy"}]
            self.assertIn("until the next start", self.level("input", 40)["error"])
        self.assertEqual(self.read(), CONF)

    # ---- the CTCSS tab: the map of tones to talkgroups, the announcements and their tone; all of it at once

    MAP = [{"tone": "88.5", "link": "svxlink", "tg": 26, "name": "Local"}, {"tone": "77.0", "link": "brandmeister", "tg": 206, "name": "Net"}]

    def ctcss(self, on=True, announce=True, tone="radio", entries=None, **more):
        return self.b.ask(dict({"op": "radio-ctcss", "map": on, "announce": announce, "announce_tone": tone,
                                "entries": self.MAP if entries is None else entries}, **more))

    def test_the_map_of_tones_is_set_then_kept(self):
        a = self.ctcss(tone="91.5")
        self.assertEqual(a, {"ok": True, "changed": True})
        self.assertEqual(self.hot.asked(), ["ctcss-set 1 1 9 4:brandmeister:206 8:svxlink:26"], "by their place in the table, in its order")
        gone, came = lines_changed(CONF, self.read())
        self.assertEqual(gone, [], "a line of somebody else")
        self.assertEqual(sorted(came), sorted(["[ctcss]", "announce_tone = 91.5", "tone.77.0 = brandmeister 206", "tone.88.5 = svxlink 26",
                                              "# memory-name 77.0 brandmeister 206 Net", "# memory-name 88.5 svxlink 26 Local"]),
                         "on and on is what a file that says nothing means: not pinned down")
        self.assertTrue(self.read().startswith(CONF.rstrip("\n")), "what was there is where it was")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertTrue(any(x.startswith("ctcss: the map is on with 2 tones, announcements are on (their tone: 91.5)") for x in self.b.logs), self.b.logs[-3:])
        got = self.b.ask({"op": "radio-get"})["ctcss"]
        self.assertEqual((got["map"], got["announce"], got["announce_tone"]), (True, True, "91.5"))
        self.assertEqual(got["entries"], self.MAP[::-1])
        self.assertIn("ctcss_tx      = 8 ", self.read(), "the radio's own tone is not this tab's")

    def test_renaming_and_removing_a_memory(self):
        self.ctcss()
        renamed = dict(self.MAP[0], name='Café, "A" #1')
        self.assertEqual(self.ctcss(entries=[renamed, self.MAP[1]]), {"ok": True, "changed": True})
        self.assertEqual(self.b.ask({"op": "radio-get"})["ctcss"]["entries"], [self.MAP[1], renamed])
        self.assertNotIn("Local", self.read())
        self.ctcss(entries=[])
        self.assertNotIn("memory-name", self.read())

    def test_the_same_map_again_writes_nothing(self):
        self.ctcss()
        kept, n = self.read(), len(self.b.logs)
        self.assertEqual(self.ctcss(), {"ok": True, "changed": False})
        self.assertEqual(self.read(), kept)
        self.assertFalse(any(x.startswith("ctcss:") for x in self.b.logs[n:]))

    def test_as_it_comes_is_not_pinned_down_in_the_file(self):
        self.assertEqual(self.ctcss(entries=[]), {"ok": True, "changed": False})
        self.assertEqual(self.read(), CONF, "on, on and the radio's tone is what a file without the section means")

    def test_following_the_talkgroup_keeps_the_fixed_announcement_tone(self):
        self.assertEqual(self.ctcss(tone="91.5", announce_follow=True), {"ok": True, "changed": True})
        self.assertEqual(self.hot.asked(), ["ctcss-set 1 1 9 follow 4:brandmeister:206 8:svxlink:26"])
        self.assertIn("announce_follow = on", self.read())
        self.assertIn("announce_tone = 91.5", self.read())
        got = self.b.ask({"op": "radio-get"})["ctcss"]
        self.assertEqual((got["announce_follow"], got["announce_tone"]), (True, "91.5"))
        self.assertEqual(self.ctcss(tone="91.5", announce_follow=True), {"ok": True, "changed": False})
        self.assertEqual(self.ctcss(tone="91.5", announce_follow=False), {"ok": True, "changed": True})
        self.assertEqual(self.hot.asked()[-1], "ctcss-set 1 1 9 4:brandmeister:206 8:svxlink:26")
        self.assertIn("announce_follow = off", self.read())
        self.assertIn("announce_tone = 91.5", self.read())

    def test_the_map_off_and_announcements_off_keep_the_list(self):
        self.ctcss()
        self.assertEqual(self.ctcss(on=False, announce=False, tone="off"), {"ok": True, "changed": True})
        self.assertEqual(self.hot.asked()[-1], "ctcss-set 0 0 0 4:brandmeister:206 8:svxlink:26")
        text = self.read()
        for line in ("map = off", "announce = off", "announce_tone = none", "tone.77.0 = brandmeister 206", "tone.88.5 = svxlink 26"):
            self.assertIn("\n" + line + "\n", text + "\n")
        self.assertEqual(text.count("[ctcss]"), 1)
        self.assertEqual((self.hot.ct["map"], self.hot.ct["announce"], self.hot.ct["announce_tone"], len(self.hot.ct["entries"])), (False, False, "off", 2))

    def test_a_tone_that_stands_for_nothing_any_more_loses_its_line_and_no_other(self):
        self.write(CONF + "\n[ctcss]\n# the owner's own words\ntone.88.50 = svxlink 5   ; spelled otherwise\ntone.77.0 = bm 206\ntone.67.0 = svxlink 9\ntone.67.0 = svxlink 8\nlevel_db = -18\n")
        self.hot.ct["entries"] = [{"tone": "67.0", "link": "svxlink", "tg": 8}, {"tone": "77.0", "link": "brandmeister", "tg": 206}, {"tone": "88.5", "link": "svxlink", "tg": 5}]
        self.assertEqual([e["name"] for e in self.b.ask({"op": "radio-get"})["ctcss"]["entries"]], ["", "", ""])
        a = self.ctcss(entries=[{"tone": "67.0", "link": "svxlink", "tg": 8, "name": "Test"}, self.MAP[0]])
        self.assertEqual(a, {"ok": True, "changed": True})
        text = self.read()
        self.assertNotIn("tone.77.0", text)
        self.assertNotIn("tone.88.50", text, "the same tone under another spelling would count beside the new line")
        self.assertNotIn("svxlink 9", text, "a line that is said again further down")
        self.assertIn("tone.67.0 = svxlink 8\n", text)
        self.assertIn("tone.88.5 = svxlink 26", text)
        self.assertIn("# the owner's own words\n", text)
        self.assertIn("level_db = -18\n", text, "what this tab does not set")
        self.assertEqual(text.count("tone."), 2)

    def test_a_map_the_unit_cannot_have_is_not_passed_on(self):
        one = self.MAP[0]
        bad = [[dict(one, name=v)] for v in ("", "  ", None, 42, "a" * 41, "a\nmap = off", "\x00")]
        bad += [[{"tone": "88.5", "link": "svxlink", "tg": 26}], [dict(one, tone="88.6")], [dict(one, tone="off")], [dict(one, tone=8)], [dict(one, link="dstar")], [dict(one, link="svxlink 1\nctcss-set")],
               [dict(one, tg=0)], [dict(one, tg="26")], [dict(one, tg=True)], [dict(one, tg=1 << 32)], [dict(one, tg=26.0)], [dict(one, more=1)],
               [{"tone": "88.5", "link": "svxlink"}], ["88.5 svxlink 26"], [one, dict(one, tg=27)], [one, dict(one, tone="77.0")], "88.5", None, {}]
        for entries in bad:
            a = self.b.ask({"op": "radio-ctcss", "map": True, "announce": True, "announce_tone": "radio", "entries": entries})
            self.assertEqual(a["ok"], False, entries)
        for kw in ({"on": 1}, {"on": "on"}, {"announce": None}, {"announce_follow": 1}, {"announce_follow": "off"},
                   {"tone": "88.6"}, {"tone": 9}, {"tone": "none"}, {"tone": None}):
            self.assertEqual(self.ctcss(**kw)["ok"], False, kw)
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))
        self.assertIn("twice", self.ctcss(entries=[one, dict(one, tg=27)])["error"])
        self.assertIn("twice", self.ctcss(entries=[one, dict(one, tone="77.0")])["error"])

    def test_a_map_the_hotspot_program_refuses_is_not_written(self):
        self.hot.say["ctcss-set"] = {"ok": False, "error": "A talkgroup has one tone: that talkgroup is there twice"}
        self.assertEqual(self.ctcss(), {"ok": False, "error": "A talkgroup has one tone: that talkgroup is there twice"})
        self.assertEqual(self.read(), CONF)

    def test_a_map_that_cannot_be_written_is_taken_back(self):
        self.ctcss(entries=[{"tone": "67.0", "link": "svxlink", "tg": 9, "name": "Test"}], tone="off", announce_follow=True)
        kept, was = self.read(), dict(self.hot.ct)
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.ctcss(on=False)
            self.assertEqual(a["ok"], False)
            self.assertIn("No space left on device", a["error"])
            self.assertIn("again what it had", a["error"])
        self.assertEqual(self.hot.asked()[-2:], ["ctcss-set 0 1 radio 4:brandmeister:206 8:svxlink:26", "ctcss-set 1 1 0 follow 1:svxlink:9"])
        self.assertEqual((self.hot.ct, self.read()), (was, kept))

    def test_a_hotspot_program_from_before_the_tones_in_software(self):
        self.hot.no_ctcss = True
        a = self.b.ask({"op": "radio-get"})
        self.assertEqual((a["ok"], a["ctcss"], a["radio"]["tx_tone"]), (True, None, "88.5"), "the Radio tab goes on as it was")
        self.assertEqual(self.ctcss(), {"ok": False, "error": radio.OLD})
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))

    def test_what_the_hotspot_program_tells_of_its_tones_is_looked_at(self):
        self.hot.ct = {"software": "yes", "map": 1, "announce": True, "announce_tone": "90.0",
                       "entries": [{"tone": "88.5", "link": "svxlink", "tg": 26, "extra": 1}, {"tone": "90.0", "link": "svxlink", "tg": 1},
                                   {"tone": "77.0", "link": "sv link", "tg": 1}, {"tone": "77.0", "link": "dstar", "tg": 3}, {"tone": "67.0", "link": "svxlink", "tg": "9"}, "x"]}
        self.hot.ct_links = [{"link": "svxlink", "name": "<b>be</b>\n"}, {"link": "BAD LINK", "name": "x"}, "y"]
        got = self.b.ask({"op": "radio-get"})["ctcss"]
        self.assertEqual((got["software"], got["map"], got["announce"], got["announce_tone"]), (False, False, True, "radio"))
        self.assertIs(got["announce_follow"], False, "older programs omit this field")
        self.assertEqual([x["link"] for x in got["links"]], ["svxlink"])
        self.assertNotIn("\n", got["links"][0]["name"])
        self.assertEqual(got["entries"], [{"tone": "88.5", "link": "svxlink", "tg": 26, "name": ""}, {"tone": "77.0", "link": "dstar", "tg": 3, "name": ""}],
                         "one of a link the unit has no more is shown, last, so that it can be taken out")

    # ---- the squelch level: 1 to 8, set as a channel is, then written; a page that shows another one sets nothing

    def squelch(self, level, was=8):
        return self.b.ask({"op": "radio-squelch", "level": level, "was": was})

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_the_squelch_is_set_then_kept(self):
        before = len(self.b.world.calls)
        self.assertEqual(self.squelch(5), {"ok": True, "changed": True, "squelch": 5, "read_back": True})
        self.assertEqual(self.hot.asked(), ["squelch 5"])
        old, new = lines_changed(CONF, self.read())
        self.assertEqual((old, [re.sub(" +", " ", x) for x in new]), (["squelch       = 8"], ["squelch = 5"]), "that line and no other")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertEqual([c for c, _ in self.b.world.calls[before:]], [], "a program was run for it")
        self.assertIn("radio: squelch 5 (it was 8)", self.b.logs)
        self.assertEqual(self.b.ask({"op": "radio-get"})["radio"]["squelch"], 5)
        self.assertEqual(self.squelch(1, was=5)["squelch"], 1)
        self.assertEqual(self.read().count("\nsquelch "), 1)
        self.assertIn("ctcss_rx      = 88.5\n", self.read(), "the RX tone stays")
        self.assertEqual(self.hot.ch, [434925000, 434925000, 0, 8], "the channel stays")

    def test_each_level_from_one_to_eight_and_no_other(self):
        for v in range(1, 9):
            a = self.squelch(v, was=self.hot.sq)
            self.assertEqual((a["ok"], a["squelch"]), (True, v), v)
            self.assertRegex(self.read(), r"\nsquelch += %d\n" % v)
        self.hot.lines.clear()
        text = self.read()
        for bad in (0, 9, -1, 1.5, 8.0, True, False, "5", "8", None, [5], {"v": 5}, 1 << 40):
            a = self.squelch(bad, was=8)
            self.assertEqual(a["ok"], False, bad)
            self.assertIn("The squelch is a whole number from 1 to 8", a["error"], bad)
        for was in (None, -1, 9, "8", True, 8.0, [8]):
            self.assertEqual(self.squelch(5, was=was), {"ok": False, "error": "Bad request"}, was)
        self.assertEqual(self.b.ask({"op": "radio-squelch", "level": 5}), {"ok": False, "error": "Bad request"})
        self.assertEqual((self.hot.asked(), self.read()), ([], text), "nothing was asked, nothing written")

    def test_a_page_that_shows_another_level_than_the_program_has_sets_nothing(self):
        a = self.squelch(5, was=3)
        self.assertEqual(a["ok"], False)
        self.assertIn("The squelch level is 8 now, not 3", a["error"])
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))

    def test_the_same_level_again_writes_nothing(self):
        self.assertEqual(self.squelch(8), {"ok": True, "changed": False, "squelch": 8})
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))

    def test_what_the_module_does_not_take_is_not_written(self):
        self.hot.say["squelch"] = {"ok": False, "error": "The radio module did not take that; it is on the channel it was on"}
        self.assertEqual(self.squelch(3), {"ok": False, "error": "The radio module did not take that; it is on the channel it was on"})
        self.hot.say["squelch"] = {"ok": False, "error": "The hotspot is transmitting: try again when it has stopped"}
        self.assertEqual(self.squelch(3)["error"], "The hotspot is transmitting: try again when it has stopped")
        self.assertEqual(self.read(), CONF)

    def test_when_the_squelch_cannot_be_written_the_module_gets_back_what_it_had(self):
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.squelch(3)
        self.assertEqual(a["ok"], False)
        self.assertIn("No space left on device", a["error"])
        self.assertIn("again what it had", a["error"])
        self.assertEqual((self.hot.asked(), self.hot.sq, self.read()), (["squelch 3", "squelch 8"], 8, CONF))

    def test_a_level_of_0_set_by_hand_is_shown_as_it_is_and_stays_until_one_is_chosen(self):
        text = CONF.replace("squelch       = 8", "squelch       = 0      # by hand")
        self.write(text)
        self.hot.sq = 0
        self.assertEqual(self.b.ask({"op": "radio-get"})["radio"]["squelch"], 0)
        self.assertEqual(self.channel("433.4500")["ok"], True)
        self.assertIn("squelch       = 0      # by hand", self.read(), "a channel does not write the squelch")
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            self.assertIn("again what it had", self.squelch(4, was=0)["error"])
        self.assertEqual((self.hot.asked()[-2:], self.hot.sq), (["squelch 4", "squelch 0"], 0))
        self.assertEqual(self.squelch(1, was=0), {"ok": True, "changed": True, "squelch": 1, "read_back": True})
        self.assertIn("squelch       = 1      # by hand", self.read())

    def test_a_file_without_a_squelch_line_has_8_and_gets_a_line_only_for_another(self):
        text = CONF.replace("squelch       = 8\n", "")
        self.write(text)
        self.assertEqual(self.squelch(8), {"ok": True, "changed": False, "squelch": 8})
        self.assertEqual(self.read(), text, "8 is not pinned down in the file")
        self.assertEqual(self.squelch(6)["ok"], True)
        self.assertEqual(lines_changed(text, self.read()), ([], ["squelch = 6"]))
        sect = self.read()[self.read().index("[radio.main]"):self.read().index("[radio.second]")]
        self.assertIn("squelch = 6", sect)

    def test_a_hotspot_program_from_before_the_squelch_could_be_set(self):
        self.hot.no_squelch = True
        a = self.squelch(5)
        self.assertEqual(a, {"ok": False, "error": radio.OLD})
        good = self.hot.answer(["get"])
        self.hot.say["get"] = dict(good, radio={k: v for k, v in good["radio"].items() if k != "squelch"})
        self.assertIsNone(self.b.ask({"op": "radio-get"})["radio"]["squelch"])
        self.assertEqual(self.squelch(5), {"ok": False, "error": radio.OLD})
        self.assertEqual(self.read(), CONF)

    def test_the_default_that_the_program_has_as_well(self):
        src = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..")
        with open(os.path.join(src, "src", "config.c"), encoding="utf-8") as f:
            self.assertEqual(re.findall(r"r->squelch += ([0-9]+);", f.read()), [str(radio.SQUELCH[1])])
        with open(os.path.join(src, "config", "smartspotd.conf.example"), encoding="utf-8") as f:
            self.assertEqual(re.findall(r"(?m)^squelch += *([0-9]+)", f.read()), [str(radio.SQUELCH[1])])

    # ---- the band: who says it, and the other one only with a channel that is in it

    def test_what_is_told_of_the_module_and_of_the_band(self):
        r = self.b.ask({"op": "radio-get"})["radio"]
        self.assertEqual((r["firmware"], r["band"], r["band_set"], r["band_from"], r["board_band"], r["limits"]),
                         ("SA818PRO_V1.1", "uhf", "auto", "default", "none", LIMITS))
        good = self.hot.answer(["get"])
        for key, said in (("band_set", "both"), ("band_set", None), ("band_set", ["auto"]), ("band_from", "pin"), ("board_band", "auto"), ("board_band", 1), ("limits", None),
                          ("limits", []), ("limits", {"uhf": [1, 2]}), ("limits", {"uhf": [1], "vhf": None}), ("limits", {"uhf": ["1", 2], "vhf": None}), ("limits", {"uhf": [1, True], "vhf": None})):
            self.hot.say["get"] = dict(good, radio=dict(good["radio"], **{key: said}))
            r = self.b.ask({"op": "radio-get"})["radio"]
            self.assertEqual([r[k] for k in ("band_set", "band_from", "board_band", "limits")], [None] * 4, (key, said))
        self.hot.say["get"] = dict(good, radio=dict(good["radio"], limits={"uhf": [433000000, 435000000], "vhf": None}))
        self.assertEqual(self.b.ask({"op": "radio-get"})["radio"]["limits"], {"uhf": [433000000, 435000000], "vhf": None}, "the owner's own limits leave nothing there")

    def test_the_other_band_is_kept_with_a_channel_that_is_in_it(self):
        self.assertEqual(self.channel("145.5000", "145.6000", band="vhf"), {"ok": True, "changed": True, "read_back": True, "output_followed": True})
        self.assertEqual(self.hot.asked(), ["channel 145500000 145600000 0 8 vhf"])
        old, new = lines_changed(CONF, self.read())
        self.assertEqual((len(old), [x.split("#")[0].split("=")[1].strip() for x in new]), (2, ["vhf", "145.5000", "145.6000"]))
        sect = self.read()[self.read().index("[radio.main]"):self.read().index("[radio.second]")]
        self.assertIn("\nband = vhf\n", sect)
        self.assertIn("ctcss_rx      = 88.5\nsquelch       = 8\n", self.read())
        self.assertIn("radio: 145.5000 / 145.6000 MHz, narrow, tone 88.5, band vhf", self.b.logs)
        kept = self.read()
        self.assertTrue(self.channel("145.5000", "145.6000", band="auto")["ok"])        # a VHF channel stays one
        self.assertEqual(lines_changed(kept, self.read()), (["band = vhf"], ["band = auto"]))
        self.assertEqual(self.hot.radio()["band_from"], "channel")

    def test_the_choice_alone_is_one_line_and_leaves_the_channel(self):
        self.assertEqual(self.channel(band="uhf"), {"ok": True, "changed": True, "retuned": False, "read_back": True, "output_followed": True})
        self.assertEqual((lines_changed(CONF, self.read()), self.hot.ch), (([], ["band = uhf"]), [434925000, 434925000, 0, 8]))
        kept = self.read()
        self.assertEqual(self.channel(band="uhf")["changed"], False)
        self.assertEqual(self.channel()["changed"], False, "a page from before says nothing about the band")
        self.assertEqual((self.read(), self.hot.band), (kept, "uhf"))
        self.assertEqual(self.hot.asked(), ["channel 434925000 434925000 0 8 uhf"] * 2 + ["channel 434925000 434925000 0 8"])

    def test_auto_that_is_so_already_is_not_written(self):
        self.assertEqual(self.channel(band="auto")["changed"], False)
        self.assertEqual(self.read(), CONF)
        for line in ("band = AUTO", "band = auto      # as it came"):
            text = CONF.replace("squelch       = 8\n", "squelch       = 8\n%s\n" % line)
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(self.channel(band="auto")["changed"], False)
            self.assertEqual(self.read(), text)
        self.assertEqual(self.channel(band="uhf")["changed"], True)
        self.assertRegex(self.read(), r"\nband = uhf +# as it came\n")

    def test_a_band_without_a_channel_in_it_is_not_written(self):
        for kw in ({"band": "vhf"}, {"band": "vhf", "rx": "145.5000"}, {"band": "vhf", "tx": "145.5000"}, {"rx": "145.5000", "tx": "145.5000"},
                   {"band": "auto", "rx": "145.5000", "tx": "145.5000"}, {"band": "uhf", "rx": "145.5000", "tx": "145.5000"}):
            a = self.channel(**kw)
            self.assertEqual((a["ok"], "may be set from" in a["error"]), (False, True), kw)
        for band in ("VHF", "", None, 1, ["vhf"], "vhf\nlevel input 1", "both", True):
            self.hot.lines.clear()
            self.assertEqual(self.channel(band=band), {"ok": False, "error": "Bad request"}, band)
            self.assertEqual(self.hot.asked(), [], band)
        self.assertEqual((self.read(), self.hot.ch, self.hot.band), (CONF, [434925000, 434925000, 0, 8], "auto"))

    def test_a_band_that_cannot_be_written_goes_back_with_the_channel(self):
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.channel("145.5000", "145.5000", band="vhf")
            self.assertEqual((a["ok"], "again what it had" in a["error"]), (False, True), a)
            self.assertEqual((self.hot.ch, self.hot.band), ([434925000, 434925000, 0, 8], "auto"))
            self.assertIn("again what it had", self.channel(band="uhf")["error"])
            self.assertEqual(self.hot.band, "auto")
        self.assertEqual(self.read(), CONF)

    def test_the_hotspot_program_from_before_knows_no_band_to_set(self):
        self.hot.before = True
        r = self.b.ask({"op": "radio-get"})["radio"]
        self.assertEqual((r["firmware"], r["band"], r["band_set"], r["limits"]), ("SA818_V5.0", "uhf", None, None))
        self.assertIn("has to be started again", self.channel("433.4500", "433.4500", band="uhf")["error"])
        self.assertEqual((self.hot.asked(), self.read()), ([], CONF))
        self.assertTrue(self.channel("433.4500", "433.4500")["ok"], "everything else works")
        self.assertEqual(self.hot.asked(), ["channel 433450000 433450000 0 8"])
        self.assertNotIn("band ", self.read().replace("bandwidth", ""))

    # ---- what the S-meter is read for: a way to show a number

    def smeter(self, profile):
        return self.b.ask({"op": "radio-smeter", "profile": profile})

    def test_the_reading_of_the_s_meter_is_kept_and_the_dummy_loads_own_ends_stay(self):
        text = CONF.replace("ctcss_rx      = 88.5\n", "ctcss_rx      = 88.5\nsmeter_rssi_lo = 63              # measured here\nsmeter_rssi_hi = 117\n")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        self.hot.smeter.update(lo=63, hi=117)
        before = len(self.b.world.calls)
        self.assertEqual(self.smeter("external"), {"ok": True, "changed": True, "profile": "external"})
        self.assertEqual(lines_changed(text, self.read()), ([], ["smeter_notenna2 = false"]))
        sect = self.read()[self.read().index("[radio.main]"):self.read().index("[radio.second]")]
        self.assertIn("smeter_notenna2 = false", sect)
        self.assertEqual(self.b.ask({"op": "radio-get"})["smeter"], {"profile": "external", "lo": 63, "hi": 117})
        self.assertEqual(self.smeter("external"), {"ok": True, "changed": False, "profile": "external"})
        kept = self.read()
        self.assertEqual(self.smeter("dummy"), {"ok": True, "changed": True, "profile": "dummy"})
        self.assertEqual(lines_changed(kept, self.read()), (["smeter_notenna2 = false"], ["smeter_notenna2 = true"]))
        self.assertEqual(self.hot.asked(), ["smeter external", "smeter dummy"], "what is so already is not set again")
        self.assertEqual((self.hot.ch, self.hot.levels, self.hot.keyed), ([434925000, 434925000, 0, 8], {"input": 20, "output": 77}, 0))
        self.assertEqual([c for c, _ in self.b.world.calls[before:]], [], "a program was run for it")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)
        self.assertTrue(any(x == "radio: S-meter read for an external antenna" for x in self.b.logs), self.b.logs[-3:])
        self.assertTrue(any(x == "radio: S-meter read for a dummy load" for x in self.b.logs), self.b.logs[-3:])

    def test_the_reading_the_unit_has_already_is_not_pinned_down_in_the_file(self):
        self.assertEqual(self.smeter("dummy"), {"ok": True, "changed": False, "profile": "dummy"})
        self.assertEqual((self.read(), self.hot.asked()), (CONF, []))

    def test_a_unit_that_was_switched_to_external_by_hand_keeps_its_words(self):
        for word in ("off", "no", "0", "false"):
            text = CONF.replace("squelch       = 8\n", "squelch       = 8\nsmeter_notenna2 = %s   # no NoTenna here\n" % word)
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(text)
            self.hot.smeter["profile"] = "external"
            self.assertEqual(self.smeter("external")["changed"], False)
            self.assertEqual(self.read(), text)
            self.hot.smeter["profile"] = "dummy"            # the file says so, the program does not (yet)
            self.assertEqual(self.smeter("external")["changed"], True)
            self.assertEqual(self.read(), text, "%s is false already" % word)
            self.assertTrue(self.smeter("dummy")["changed"])
            gone, new = lines_changed(text, self.read())
            self.assertEqual((gone, [x.split() for x in new]), (["smeter_notenna2 = %s   # no NoTenna here" % word],
                                                                 [["smeter_notenna2", "=", "true", "#", "no", "NoTenna", "here"]]), "the owner's remark stays")

    def test_only_the_two_readings(self):
        for bad in (None, "", "dummyload", "Dummy", "external\n", "external\ntest-start " + "1" * 32, 1, True, ["dummy"], {"profile": "dummy"}):
            self.assertEqual(self.smeter(bad)["ok"], False, bad)
        self.assertEqual((self.read(), self.hot.asked()), (CONF, []))

    def test_a_reading_that_cannot_be_kept_is_taken_back(self):
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
            a = self.smeter("external")
        self.assertIn("No space left on device", a["error"])
        self.assertIn("again what it had", a["error"])
        self.assertEqual((self.read(), self.hot.smeter["profile"]), (CONF, "dummy"))
        self.hot.say["smeter"] = {"ok": False, "error": "Bad request"}
        self.assertEqual(self.smeter("external"), {"ok": False, "error": "Bad request"})
        self.assertEqual(self.read(), CONF, "what the hotspot program does not take is not written")

    def test_a_file_that_says_otherwise_than_the_program_is_put_right(self):
        text = CONF.replace("squelch       = 8\n", "squelch       = 8\nsmeter_notenna2 = no\n")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)                                   # by hand, and not started again: the program has the dummy load
        self.assertEqual(self.smeter("dummy"), {"ok": True, "changed": True, "profile": "dummy"})
        self.assertEqual(lines_changed(text, self.read()), (["smeter_notenna2 = no"], ["smeter_notenna2 = true"]))
        self.assertEqual(self.hot.asked(), [], "it has that already")
        with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")), open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            self.assertIn("Nothing was changed", self.smeter("dummy")["error"])
        self.assertEqual(self.hot.asked(), [])

    def test_the_hotspot_program_from_before_tells_of_no_reading(self):
        get = self.hot.answer(["get"])
        for said in ("gone", None, 5, {"profile": "both", "lo": 79, "hi": 100}, {"profile": ["dummy"], "lo": 79, "hi": 100},
                     {"profile": "dummy", "lo": "79", "hi": 100}, {"profile": "dummy", "lo": 79, "hi": True}, {"profile": "dummy", "lo": 79}):
            get["smeter"] = said
            if said == "gone":
                del get["smeter"]
            self.hot.say["get"] = get
            a = self.b.ask({"op": "radio-get"})
            self.assertEqual((a["ok"], a["smeter"]), (True, None), said)
            self.assertIn("has to be started again", self.smeter("external")["error"])
        self.assertEqual((self.read(), self.hot.asked()), (CONF, []))

    # ---- and a save of the links that is on its way (apply.py)

    def waiting(self):
        """A save of the links of which the hotspot program has not said yet that it runs on it; the file before it is kept."""
        ap = self.b.c.links
        old = self.read()
        new = old.replace("callsign      = ON0TST-HS", "callsign      = ON0TST-HS\nsysop         = Another")
        rec = {"id": "word-of-that-save", "sum": apply._sum(new), "phase": "saved", "starts": 0}
        radio.links.put(self.b.env, self.path, new)
        apply.write_file(ap.kept, old, 0o600)
        ap._mark(rec["id"])
        self.b.c.state.set("links", rec)
        return ap, old, new

    def kept(self, ap):
        with open(ap.kept, encoding="utf-8") as f:
            return f.read()

    def test_a_save_of_the_links_on_its_way_can_still_be_taken_back_and_the_radio_stays(self):
        for ask, line in ((lambda: self.channel(rx="433.5000", tx="433.5000"), "freq_rx       = 433.5000"),
                          (lambda: self.channel("433.5000", "433.5000", band="uhf"), "band = uhf"),
                          (lambda: self.level("input", 33), "capture_pct = 33"),
                          (lambda: self.smeter("external"), "smeter_notenna2 = false")):
            with self.subTest(line):
                ap, _, _ = self.waiting()
                self.assertTrue(ask()["ok"])
                rec = self.b.c.state.get("links")
                self.assertEqual((rec["id"], rec["phase"], rec["sum"]), ("word-of-that-save", "saved", apply._sum(self.read())))
                self.assertIn(line, self.read())
                self.assertIn("Another", self.read())
                self.assertIn(line, self.kept(ap))
                self.assertNotIn("Another", self.kept(ap))
                self.assertEqual(stat.S_IMODE(os.stat(ap.kept).st_mode), 0o600)
                before = self.kept(ap)
                ap._back(rec, {"ActiveState": "active", "NRestarts": "4"})
                self.assertEqual(self.read(), before, "the links from before, and the radio as it was set")
                self.assertEqual(self.b.c.state.get("links")["phase"], "restored")

    def test_a_change_of_the_radio_says_nothing_to_the_hotspot_program_about_links(self):
        self.assertTrue(self.channel(rx="433.5000", tx="433.5000")["ok"])
        self.assertIsNone(self.b.c.state.get("links"))
        self.assertFalse(os.path.exists(self.b.env.p(apply.MARK)))
        self.assertFalse(os.path.exists(self.b.c.links.kept))

    def test_somebody_elses_change_of_the_file_is_not_taken_for_the_save(self):
        ap, _, new = self.waiting()
        radio.links.put(self.b.env, self.path, new + "# by hand\n")
        self.assertTrue(self.level("input", 34)["ok"])
        self.assertNotEqual(self.b.c.state.get("links")["sum"], apply._sum(self.read()), "a save that is not known to be the file is not taken back")
        self.assertIn("capture_pct = 34", self.kept(ap))

    def test_when_it_cannot_be_written_the_kept_copy_is_as_it_was(self):
        ap, old, new = self.waiting()
        with mock.patch.object(apply.links, "put", side_effect=OSError(28, "No space left on device")):
            self.assertFalse(self.channel(rx="433.5000", tx="433.5000")["ok"])
        self.assertEqual((self.read(), self.kept(ap), self.b.c.state.get("links")["sum"]), (new, old, apply._sum(new)))
        self.assertEqual(self.hot.ch[0], 434925000, "and the radio has again what it had")

    def test_a_file_that_cannot_be_changed_is_found_out_before_the_radio_is(self):
        for text in (CONF.replace("some_new_key", "some\rkey"), "[node]\ncallsign = ON0TST\n"):
            with open(self.path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            self.assertEqual(self.channel("433.4500")["ok"], False)
        self.assertEqual(self.hot.asked(), [])

    def test_when_the_hotspot_program_is_not_there_or_talks_nonsense(self):
        for say in ("", "not json", "[1]", '{"ok":1}', '{"ok":true}', "x" * 40000):
            self.hot.say["get"] = say
            a = self.b.ask({"op": "radio-get"})
            self.assertEqual((a["ok"], a["error"]), (False, radio.AWAY), say[:20])
        self.hot.close()
        os.unlink(self.b.env.p(radio.SOCKET))
        for a in (self.b.ask({"op": "radio-get"}), self.channel("433.4500"), self.level("input", 30), self.tone("one")):
            self.assertEqual((a["ok"], a["error"]), (False, radio.AWAY))
        self.assertEqual(self.read(), CONF)

    def test_a_hotspot_program_that_goes_away_in_the_middle_has_set_nothing(self):
        self.hot.say.update({"channel": "", "level": "", "test-stop": ""})
        for a in (self.channel("433.4500"), self.level("input", 30), self.b.ask({"op": "radio-test", "do": "stop"})):
            self.assertEqual((a["ok"], a.get("error")), (False, radio.AWAY))
        self.assertEqual(self.read(), CONF)

    def keep(self, num, **kw):
        return self.b.ask(dict({"op": "radio-test", "do": "keep", "id": num, "where": "lan"}, **kw))

    def tone(self, mode, **kw):
        return self.b.ask(dict({"op": "radio-test", "do": "start", "mode": mode, "ready": True, "by": time.monotonic() + 2, "where": "lan"}, **kw))

    def test_the_output_test_is_asked_for_by_somebody_each_time(self):
        for ready in (None, False, 1, "true"):
            self.assertEqual(self.tone("one", ready=ready)["ok"], False)
        self.assertEqual(self.hot.asked(), [])
        a = self.tone("one", id="f" * 32)
        self.assertRegex(a["id"], "^[0-9a-f]{32}$")
        self.assertNotEqual(a["id"], "f" * 32, "the number is the unit's own")
        self.assertEqual(a, {"ok": True, "id": a["id"], "mode": "one", "left_ms": 300000})
        self.assertEqual(self.keep(a["id"]), {"ok": True, "mode": "one", "left_ms": 287500, "ended": ""})
        self.assertEqual(self.keep("0" * 32), {"ok": True, "mode": "", "left_ms": 0, "ended": "it was stopped"})
        for bad in ("", "0" * 31, "0" * 32 + "\n", "0" * 31 + "\ntest-start " + "1" * 32, 5, None):
            self.assertEqual(self.keep(bad)["ok"], False, bad)
        n = len(self.hot.lines)
        for where in (None, "", "LAN", "ap", 1, ["lan"]):
            self.assertEqual(self.keep(a["id"], where=where), {"ok": False, "error": "Bad request"}, where)
        self.assertEqual(self.b.ask({"op": "radio-test", "do": "keep", "id": a["id"]}), {"ok": False, "error": "Bad request"}, "said nowhere")
        self.assertEqual(self.hot.lines[n:], [])
        self.assertEqual(self.b.ask({"op": "radio-test", "do": "stop"})["ok"], True)
        self.assertEqual(self.b.ask({"op": "radio-test", "do": "again"})["ok"], False)
        self.assertEqual((self.hot.keyed, self.hot.testing, self.read()), (1, "", CONF))
        self.assertTrue(any("output test" in x for x in self.b.logs))
        self.assertFalse(any(a["id"] in x for x in self.b.logs))

    def test_the_two_tones_and_no_other(self):
        for bad in (None, "", "three", "ONE", "one ", "one two", "one\ntest-start " + "1" * 32 + " two", "1", 1, True, ["one"], {"one": 1}):
            self.assertEqual(self.tone(bad)["ok"], False, bad)
        self.assertEqual((self.hot.asked(), self.hot.keyed), ([], 0))
        for mode in ("one", "two"):
            a = self.tone(mode)
            self.assertEqual((a["ok"], a["mode"], self.hot.asked()[-1]), (True, mode, "test-start %s %s" % (a["id"], mode)))
            got = self.b.ask({"op": "radio-get"})
            self.assertEqual((got["test"], got["quiet"]), ({"allowed": True, "policy": "default", "max_ms": 300000, "mode": mode, "left_ms": 290000, "ended": ""}, False))
            n = len(self.hot.asked())
            other = self.tone("two" if mode == "one" else "one")
            self.assertEqual((other["ok"], "output test is on" in other["error"], self.hot.mode), (False, True, mode), "the one that is on stays on")
            self.assertEqual(len(self.hot.asked()), n + 1, "and nothing is asked for again later")
            self.b.ask({"op": "radio-test", "do": "stop"})
            self.assertEqual(self.b.ask({"op": "radio-get"})["test"], {"allowed": True, "policy": "default", "max_ms": 300000, "mode": "", "left_ms": 0, "ended": ""})
        self.assertEqual((self.hot.keyed, self.read()), (2, CONF))

    def test_a_start_that_had_to_wait_is_none(self):
        now = time.monotonic()
        for by in (None, "", "5", True, now - 0.001, now - 3600, 0, -1, now + 60, now + 1e9, float("nan"), float("inf"), [now + 1]):
            a = self.tone("two", by=by)
            self.assertEqual((a["ok"], self.hot.keyed), (False, 0), by)
        self.assertIn("nothing was transmitted", self.tone("one", by=now - 1)["error"])
        self.assertEqual(self.hot.asked(), [])
        self.assertTrue(self.tone("one")["ok"])

    def test_no_more_than_five_minutes_whatever_the_hotspot_program_says(self):
        for left in (300001, 1 << 40, -1, "5", True, None):
            self.hot.say["test-start"] = {"ok": True, "mode": "one", "left_ms": left}
            self.assertEqual(self.tone("one")["ok"], False, left)
            self.hot.say["test-keep"] = {"ok": True, "mode": "one", "left_ms": left}
            self.assertEqual(self.keep("0" * 32)["ok"], False, left)

    def test_a_hotspot_program_from_before_there_were_two(self):
        self.hot.single, self.hot.policy = True, None
        self.assertEqual(self.b.ask({"op": "radio-get"})["test"], {"allowed": True, "policy": "on", "max_ms": 5000, "mode": None, "left_ms": 0, "ended": ""})
        for mode in ("one", "two"):
            a = self.tone(mode)
            self.assertEqual((a["ok"], a["error"], self.hot.keyed), (False, radio.OLD, 0))

    # ---- where a start comes from, and by whose word ([audio] output_test)

    def test_left_out_it_is_on_for_the_units_own_network_and_only_there(self):
        a = self.tone("one")
        self.assertEqual((a["ok"], self.hot.keyed), (True, 1))
        self.assertTrue(any("output test started (1 kHz, on the unit's own network)" in x for x in self.b.logs), self.b.logs)
        self.b.ask({"op": "radio-test", "do": "stop"})
        n = len(self.hot.lines)
        for mode in ("one", "two"):
            a = self.tone(mode, where="front")
            self.assertEqual((a["ok"], a["error"]), (False, radio.LOCAL_ONLY))
        self.assertEqual((self.hot.lines[n:], self.hot.keyed), (["get", "get"], 1), "a look at the unit's word, and nothing else")
        self.assertNotIn("output_test", radio.LOCAL_ONLY)
        a = self.tone("one")                    # one of the unit's own network is not kept on from further away either
        n = len(self.hot.lines)
        self.assertEqual(self.keep(a["id"], where="front"), {"ok": False, "error": radio.LOCAL_ONLY})
        self.assertEqual(self.hot.lines[n:], ["get"], "it ends by itself, as when nobody looks")
        self.assertEqual(self.keep(a["id"])["mode"], "one")

    def test_through_the_frontend_only_by_the_owners_word(self):
        self.hot.policy = "on"
        a = self.tone("two", where="front")
        self.assertEqual((a["ok"], a["mode"], self.hot.keyed), (True, "two", 1))
        self.assertTrue(any("output test started (700 and 1900 Hz, through the HTTPS frontend)" in x for x in self.b.logs), self.b.logs)
        self.b.ask({"op": "radio-test", "do": "stop"})
        self.assertTrue(self.tone("one")["ok"], "and on the unit's own network as well")
        self.assertEqual(self.b.ask({"op": "radio-get"})["test"]["policy"], "on")

    def test_switched_off_by_the_owner_it_is_off_from_everywhere(self):
        self.hot.policy = "off"
        self.assertEqual(self.b.ask({"op": "radio-get"})["test"]["allowed"], False)
        self.assertIn("switched off", self.tone("one")["error"])
        self.assertEqual(self.tone("one", where="front")["error"], radio.LOCAL_ONLY)
        self.assertEqual(self.hot.keyed, 0)

    def test_where_it_comes_from_is_one_of_two_words_and_must_be_said(self):
        for where in (None, "", "LAN", "lan ", "local", "ap", "front\nlan", 1, True, ["lan"], {"lan": 1}):
            self.assertEqual(self.tone("one", where=where), {"ok": False, "error": "Bad request"}, where)
        req = {"op": "radio-test", "do": "start", "mode": "one", "ready": True, "by": time.monotonic() + 2}
        self.assertEqual(self.b.ask(req), {"ok": False, "error": "Bad request"}, "said nothing")
        self.assertEqual((self.hot.lines, self.hot.keyed), ([], 0))

    def test_a_hotspot_program_from_before_the_word_had_it_only_when_it_was_written_on(self):
        self.hot.policy = None
        for allowed, want in ((True, "on"), (False, "off")):
            self.hot.allowed = allowed
            t = self.b.ask({"op": "radio-get"})["test"]
            self.assertEqual((t["allowed"], t["policy"]), (allowed, want))
        self.hot.allowed = True                 # as features2 has it: written on, and through the frontend too
        self.assertTrue(self.tone("one", where="front")["ok"])
        self.b.ask({"op": "radio-test", "do": "stop"})
        self.hot.allowed = False                # as it has it without a word: off, from everywhere
        self.assertEqual(self.tone("one", where="front")["error"], radio.LOCAL_ONLY)
        self.assertIn("switched off", self.tone("one")["error"])
        self.assertEqual(self.hot.keyed, 1)

    def test_a_word_it_does_not_know_counts_for_the_units_own_network_at_most(self):
        good = self.hot.answer(["get"])
        for said in ("ON", "", "Default", "on ", 1, True, None, ["on"], {"on": 1}):
            for allowed in (True, False):
                self.hot.say["get"] = dict(good, test=dict(good["test"], policy=said, allowed=allowed))
                t = self.b.ask({"op": "radio-get"})["test"]
                self.assertEqual((t["allowed"], t["policy"]), (allowed, "default" if allowed else "off"), (said, allowed))
                self.assertEqual(self.tone("one", where="front")["error"], radio.LOCAL_ONLY, (said, allowed))
        self.hot.say["get"] = dict(good, test=dict(good["test"], policy="off", allowed=True))
        self.assertEqual(self.b.ask({"op": "radio-get"})["test"]["allowed"], False, "off is off, whatever else it says")
        self.assertEqual(self.hot.keyed, 0)

    # ---- the owner's name for the hardware

    def model(self, **kw):
        for k, v in kw.items():
            setattr(self.hot, k, v)
        return self.b.ask({"op": "radio-get"})["radio"]

    RIGHT = {"fw": "SA818S_V1.2", "whole": True, "board": "uhf", "codec": "tlv320aic3204"}

    def test_the_owners_name_for_the_hardware_by_all_three_and_by_nothing_less(self):
        self.assertEqual(radio.MODEL, "RF.Guru Hotspot UHF 5th gen")
        r = self.model(**self.RIGHT)
        self.assertEqual((r["model"], r["firmware"], r["board_band"]), (radio.MODEL, "SA818S_V1.2", "uhf"), "the firmware's row stays as it is")
        wrong = {"fw": ["SA818S_V1.2X", "SA818S_V1.20", "SA818S_V1.", "sa818s_v1.2", "SA818S_v1.2", "SA818S_V1.2 ", " SA818S_V1.2", "SA818S_V1", "SA818_V1.2",
                        "SA818PRO_V1.2", "SA818S_V1.3", "SA818S-V1.2", "XSA818S_V1.2", "SA818S_V1.2.1", "", 12, None],
                 "whole": [False, None, "true", 1],
                 "board": ["none", "UHF", "auto", "", None],
                 "codec": ["WM8960", "wm8960", "unknown", "", "TLV320AIC3204", "tlv320aic3204 ", "tlv320aic3104", "tlv320aic32x4", None]}
        for key, values in wrong.items():
            for v in values:
                with self.subTest(key=key, value=v):
                    self.assertEqual(self.model(**dict(self.RIGHT, **{key: v}))["model"], "")
        self.assertEqual(self.model(**self.RIGHT)["model"], radio.MODEL, "and back")
        self.hot.before = True                  # a hotspot program from before the band: no board, no word whether the firmware came whole
        self.assertEqual(self.model()["model"], "")

    def test_the_band_that_is_set_does_not_make_the_hardware(self):
        r = self.model(**self.RIGHT)
        self.assertEqual((r["band"], r["band_from"], r["model"]), ("uhf", "default", radio.MODEL))
        self.assertEqual(self.channel("145.5000", "145.5000", band="vhf")["ok"], True)          # the owner sets VHF by hand: the board still says UHF
        r = self.model()
        self.assertEqual((r["band"], r["band_set"], r["board_band"], r["model"]), ("vhf", "vhf", "uhf", radio.MODEL))
        r = self.model(board="none")            # a board that says nothing, with UHF set by hand, and the rest right: not known
        self.assertEqual(self.channel("434.9250", "434.9250", band="uhf")["ok"], True)
        r = self.model()
        self.assertEqual((r["band"], r["band_set"], r["band_from"], r["board_band"], r["model"]), ("uhf", "uhf", "manual", "none", ""))
        self.hot.band = "auto"                  # nor Auto, which is UHF when nothing says otherwise
        r = self.model()
        self.assertEqual((r["band"], r["band_from"], r["model"]), ("uhf", "default", ""))
        r = self.model(board="vhf")             # the board says VHF and UHF is set by hand
        self.hot.band = "uhf"
        self.assertEqual(self.model()["model"], radio.VHF_MODEL)
        good = self.hot.answer(["get"])         # what the board says has to be one of its three words, or there is no board at all
        for band_set in ("both", None, ["uhf"]):
            self.hot.say["get"] = dict(good, radio=dict(good["radio"], board_band="uhf", band_set=band_set))
            self.assertEqual(self.b.ask({"op": "radio-get"})["radio"]["model"], "", band_set)

    # ---- the calibration

    def cal(self, do, num=None):
        return self.b.ask(dict({"op": "radio-cal", "do": do}, **({} if num is None else {"id": num})))

    # ---- the internal parrot: the same as #2# on the radio, nothing is written ----

    def test_the_internal_parrot_is_armed_and_disarmed_and_nothing_is_written(self):
        conf = self.read()
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": True}), {"ok": True, "changed": True, "armed": True})
        self.assertEqual(self.b.ask({"op": "radio-get"})["parrot"], {"armed": True, "playing": False})
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": True}), {"ok": True, "changed": False, "armed": True})
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": False}), {"ok": True, "changed": True, "armed": False})
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": False}), {"ok": True, "changed": False, "armed": False})
        self.assertEqual(self.hot.asked(), ["parrot on", "parrot on", "parrot off", "parrot off"])
        self.assertEqual((self.read(), self.hot.keyed), (conf, 0))
        said = [x for x in self.b.logs if "parrot" in x]
        self.assertEqual(said, ["radio: the internal parrot was armed", "radio: the internal parrot was disarmed"])

    def test_the_internal_parrot_is_on_or_off_and_nothing_else(self):
        for bad in ({}, {"on": "yes"}, {"on": 1}, {"on": 0}, {"on": None}, {"on": [True]}, {"on": "on"}):
            self.assertEqual(self.b.ask(dict({"op": "radio-parrot"}, **bad))["ok"], False, bad)
        self.assertEqual(self.hot.asked(), [])

    def test_the_internal_parrot_is_not_armed_while_the_output_test_is_on_and_always_disarmed(self):
        self.hot.testing = "x" * 32
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": True}), {"ok": False, "error": "The output test is on: stop it first"})
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": False}), {"ok": True, "changed": False, "armed": False})

    def test_a_hotspot_program_from_before_the_internal_parrot(self):
        self.hot.no_parrot = True
        self.assertIsNone(self.b.ask({"op": "radio-get"})["parrot"])
        self.assertEqual(self.b.ask({"op": "radio-parrot", "on": True}), {"ok": False, "error": radio.OLD})

    def test_a_calibration_is_measured_then_set_then_kept(self):
        a = self.cal("start")
        self.assertEqual((a["ok"], a["phase"], a["left_ms"], a["measure_ms"]), (True, "wait", 30000, 20000))
        self.assertRegex(a["id"], "^[0-9a-f]{32}$")
        self.assertTrue(self.b.ask({"op": "radio-get"})["cal"])
        for phase in ("wait", "measure"):
            self.hot.phase = phase
            self.assertEqual(self.cal("keep", a["id"]), {"ok": True, "phase": phase, "left_ms": 12345, "voice_ms": 900, "need_ms": 1500, "downs": 2})
        self.assertEqual((self.read(), self.hot.levels["input"]), (CONF, 20), "nothing is set before it is over")
        self.hot.phase = "ready"
        done = {"ok": True, "phase": "over", "why": "", "changed": True, "from": 20, "to": 31, "unit": "percent", "loud_db": -20.3}
        self.assertEqual(self.cal("keep", a["id"]), done)
        self.assertEqual(self.hot.asked()[-3:], ["cal-keep " + a["id"], "cal-apply " + a["id"], "cal-done " + a["id"]])
        self.assertEqual(lines_changed(CONF, self.read()), ([], ["capture_pct = 31"]))
        self.assertEqual((self.hot.levels, self.hot.keyed), ({"input": 31, "output": 77}, 0))
        self.assertIn("radio: calibrated: input level 20 -> 31 (capture_pct)", self.b.logs)
        self.assertFalse(any(a["id"] in x for x in self.b.logs))
        kept = self.read()
        a = self.cal("start")                           # again: as it was
        self.hot.phase = "over"
        self.assertEqual(self.cal("keep", a["id"]), dict(done, changed=False, **{"from": 31}))
        self.assertEqual((self.read(), self.hot.asked()[-1]), (kept, "cal-keep " + a["id"]))

    def test_the_hotspot_program_from_before_calibrates_with_these_pages(self):
        a = self.cal("start")                           # it says nothing of a gain that goes down
        self.hot.say["cal-keep"] = {"ok": True, "phase": "measure", "left_ms": 12345, "voice_ms": 900, "need_ms": 1500}
        self.assertEqual(self.cal("keep", a["id"]), {"ok": True, "phase": "measure", "left_ms": 12345, "voice_ms": 900, "need_ms": 1500, "downs": 0})
        self.hot.say["cal-keep"] = {"ok": True, "phase": "over", "why": "No voice"}
        self.assertEqual(self.cal("keep", a["id"]), {"ok": True, "phase": "over", "why": "No voice", "stuck": False})

    def test_decibels_where_the_codec_has_them(self):
        a = self.cal("start")
        get = self.hot.answer(["get"])
        get["audio"]["input"] = {"value": 20, "min": 0, "max": 80, "unit": "steps", "key": "ti_input", "db": 10.0, "db_step": 0.5}
        self.hot.say.update({"get": get, "cal-apply": {"ok": True, "key": "ti_input", "value": 31}})
        self.hot.phase = "ready"
        out = self.cal("keep", a["id"])
        self.assertEqual((out["from_db"], out["to_db"]), (10.0, 15.5))
        self.assertEqual(lines_changed(CONF, self.read()), ([], ["ti_input = 31"]))

    def test_a_calibration_that_comes_to_nothing_changes_nothing(self):
        a = self.cal("start")
        self.hot.phase, self.hot.why = "over", "Something was received, but no voice was heard in it"
        self.assertEqual(self.cal("keep", a["id"]), {"ok": True, "phase": "over", "why": self.hot.why, "stuck": False})
        self.hot.why, self.hot.stuck = "The codec did not take back the input gain it had", True
        self.assertEqual(self.cal("keep", a["id"]), {"ok": True, "phase": "over", "why": self.hot.why, "stuck": True})
        got = self.b.ask({"op": "radio-get"})
        self.assertEqual((got["cal"], got["cal_stuck"]), (True, True))
        self.hot.why, self.hot.stuck = "", False
        self.hot.phase = "measure"                  # the program from before this has no gain to turn down
        self.hot.say["cal-keep"] = {"ok": True, "phase": "measure", "left_ms": 5, "voice_ms": 0, "need_ms": 1500}
        self.assertEqual(self.cal("keep", a["id"])["downs"], 0)
        del self.hot.say["cal-keep"]
        self.hot.phase = "over"
        self.hot.say["cal-start"] = {"ok": False, "error": "The hotspot is transmitting: try again when it has stopped"}
        self.assertEqual(self.cal("start"), {"ok": False, "error": "The hotspot is transmitting: try again when it has stopped"})
        self.hot.say["cal-start"] = {"ok": False, "error": "Bad request"}       # a program from before this
        self.assertIn("has to be started again", self.cal("start")["error"])
        del self.hot.say["cal-start"]
        a = self.cal("start")
        self.assertEqual(self.cal("stop", a["id"]), {"ok": True})
        self.assertEqual((self.read(), self.hot.levels["input"]), (CONF, 20))
        n = len(self.hot.asked())
        for do, num in (("keep", None), ("keep", "x"), ("keep", "0" * 31 + "\n"), ("stop", None), ("stop", 5), ("apply", a["id"]), ("done", a["id"]),
                        ("keep", "0" * 32 + "\ncal-apply " + "0" * 32), (None, a["id"])):
            self.assertEqual(self.cal(do, num)["ok"], False, (do, num))
        self.assertEqual(len(self.hot.asked()), n)

    def test_a_result_that_cannot_be_kept_is_taken_back(self):
        for text in (CONF, CONF.replace("; capture_pct = 99", "capture_pct = 20   # mine")):
            def ready():
                with open(self.path, "w", encoding="utf-8") as f:
                    f.write(text)                       # pylint: disable=cell-var-from-loop
                self.hot.say.clear()
                num = self.cal("start")["id"]
                self.hot.phase = "ready"
                return num

            def as_it_was(error):
                self.assertEqual((self.read(), self.hot.levels["input"], self.hot.phase), (text, 20, "over"), error)    # pylint: disable=cell-var-from-loop
            num = ready()                               # the codec
            self.hot.say["cal-apply"] = {"ok": False, "error": "The codec did not take that level; it has the one it had"}
            a = self.cal("keep", num)
            self.assertIn("did not take", a["error"])
            as_it_was(a)
            num = ready()                               # it took another one
            self.hot.say["cal-apply"] = {"ok": True, "key": "ti_input", "value": 31}
            as_it_was(self.cal("keep", num))
            num = ready()                               # the card
            with mock.patch.object(radio.links, "put", side_effect=OSError(28, "No space left on device")):
                a = self.cal("keep", num)
            self.assertIn("No space left on device", a["error"])
            self.assertIn("again the input gain it had", a["error"])
            as_it_was(a)
            for last in ({"ok": False, "error": "It took too long: the input gain is what it was"}, ""):      # the last word of it
                num = ready()
                self.hot.say["cal-done"] = last
                self.assertFalse(self.cal("keep", num)["ok"])
                as_it_was(last)
            num = ready()                               # that, and then the card
            self.hot.say["cal-done"] = {"ok": False, "error": "It took too long"}
            put, puts = radio.links.put, []

            def once(*x):
                puts.append(x)                          # pylint: disable=cell-var-from-loop
                if len(puts) > 1:                       # pylint: disable=cell-var-from-loop
                    raise OSError(5, "Input/output error")
                put(*x)                                 # pylint: disable=cell-var-from-loop
            with mock.patch.object(radio.links, "put", side_effect=once):
                self.assertIn("could not be changed back", self.cal("keep", num)["error"])
            num = ready()                               # somebody else set it meanwhile
            self.hot.levels["input"] = 25
            self.assertIn("changed meanwhile", self.cal("keep", num)["error"])
            self.assertEqual(self.read(), text)
            num = ready()                               # nobody finished it: set, and not written
            self.hot.levels["input"], self.hot.phase = 31, "set"
            self.hot.was = 20
            self.assertIn("could not be finished", self.cal("keep", num)["error"])
            as_it_was("set")

    def test_a_calibration_while_a_save_of_the_links_is_on_its_way(self):
        ap, old, new = self.waiting()
        num = self.cal("start")["id"]
        self.hot.phase = "ready"
        self.hot.say["cal-done"] = {"ok": False, "error": "It took too long"}
        self.assertFalse(self.cal("keep", num)["ok"])
        self.assertEqual((self.read(), self.kept(ap), self.b.c.state.get("links")["sum"]), (new, old, apply._sum(new)), "taken back in both")
        self.hot.say.clear()
        num = self.cal("start")["id"]
        self.hot.phase = "ready"
        self.assertTrue(self.cal("keep", num)["changed"])
        for text in (self.read(), self.kept(ap)):
            self.assertIn("capture_pct = 31", text)
        rec = self.b.c.state.get("links")
        self.assertEqual((rec["phase"], rec["sum"]), ("saved", apply._sum(self.read())))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    RADIO = "/dashboard/radio"
    CHANNEL = {"rx": "433.4500", "tx": "433.4500", "wide": False, "tone": "88.5"}
    TONE = {"ready": True, "mode": "one"}
    TONES_OFF = {"map": False, "announce": False, "announce_tone": "off", "entries": []}       # the CTCSS tab's one request

    def card_unit(self):
        b = self.unit()
        card(self, b)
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
        self.assertEqual((status, sorted(got)), (200, ["audio", "cal", "cal_stuck", "ctcss", "defaults", "front", "ok", "parrot", "quiet", "radio", "smeter", "test", "token"]))
        self.assertEqual((got["front"], got["parrot"]), (False, {"armed": False, "playing": False}))
        self.assertEqual(self.hot.asked(), [], "opening it sets or keys nothing")
        self.assertEqual(self.post(cookie, "channel", self.CHANNEL), (200, {"ok": True, "changed": True, "read_back": True, "output_followed": True}))
        self.assertEqual(self.post(cookie, "level", {"which": "input", "value": 30}), (200, {"ok": True, "changed": True, "value": 30}))
        self.assertEqual(self.get(cookie)[1]["radio"]["rx_hz"], 433450000)
        self.assertIn("capture_pct = 30", self.read())
        self.assertEqual(self.post(cookie, "channel", dict(self.CHANNEL, band="uhf")),
                         (200, {"ok": True, "changed": True, "retuned": False, "read_back": True, "output_followed": True}))
        self.assertEqual([self.get(cookie)[1]["radio"][k] for k in ("band", "band_set", "band_from")], ["uhf", "uhf", "manual"])
        self.assertIn("\nband = uhf\n", self.read())
        status, a = self.post(cookie, "channel", dict(self.CHANNEL, band="vhf"))
        self.assertEqual((status, a["ok"], "may be set from 144.0000 to 146.0000" in a["error"]), (400, False, True))
        self.assertEqual(self.post(cookie, "smeter", {"profile": "external"}), (200, {"ok": True, "changed": True, "profile": "external"}))
        self.assertEqual(self.get(cookie)[1]["smeter"], {"profile": "external", "lo": 79, "hi": 100})
        self.assertIn("smeter_notenna2 = false", self.read())
        for mode in ("one", "two"):
            status, a = self.post(cookie, "test-start", {"ready": True, "mode": mode})
            self.assertEqual((status, sorted(a), a["mode"], a["left_ms"]), (200, ["id", "left_ms", "mode", "ok"], mode, 300000))
            self.assertEqual(self.post(cookie, "test-keep", {"id": a["id"]}), (200, {"ok": True, "mode": mode, "left_ms": 287500, "ended": ""}))
            self.assertEqual(self.get(cookie)[1]["test"], {"allowed": True, "policy": "default", "max_ms": 300000, "mode": mode, "left_ms": 290000, "ended": ""})
            self.assertEqual(self.post(cookie, "test-stop", {})[0], 200)
            self.assertEqual(self.hot.testing, "")
        self.assertEqual((self.hot.testing, self.backend.cmds, self.backend.passed_on()), ("", [], []), "nothing of it goes to the control port")
        self.assertEqual(self.b.events("start smartspotd.service"), [])

    def test_the_ctcss_tab_signed_in(self):
        self.card_unit()
        cookie = self.sign_in()
        data = {"map": True, "announce": False, "announce_tone": "77.0", "entries": [{"tone": "88.5", "link": "svxlink", "tg": 26, "name": 'Café, "A" #1'}]}
        self.assertEqual(self.get(cookie)[1]["ctcss"]["entries"], [])
        self.assertEqual(self.hot.asked(), [], "opening it sets nothing")
        self.assertEqual(self.post(cookie, "ctcss", data), (200, {"ok": True, "changed": True}))
        self.assertEqual(self.hot.asked(), ["ctcss-set 1 0 4 8:svxlink:26"])
        got = self.get(cookie)[1]["ctcss"]
        self.assertEqual((got["map"], got["announce"], got["announce_tone"], got["entries"]), (True, False, "77.0", data["entries"]))
        for line in ("[ctcss]", "announce = off", "announce_tone = 77.0", "tone.88.5 = svxlink 26"):
            self.assertIn(line + "\n", self.read() + "\n")
        self.assertEqual(self.post(cookie, "ctcss", data), (200, {"ok": True, "changed": False}))
        self.assertEqual(self.post(cookie, "ctcss", dict(data, announce_follow=True)), (200, {"ok": True, "changed": True}))
        self.assertEqual(self.hot.asked()[-1], "ctcss-set 1 0 4 follow 8:svxlink:26")
        self.assertIs(self.get(cookie)[1]["ctcss"]["announce_follow"], True)
        status, a = self.post(cookie, "ctcss", dict(data, entries=[{"tone": "88.5", "link": "dstar", "tg": 2, "name": "Test"}]))
        self.assertEqual((status, a["ok"], "link this unit has" in a["error"]), (400, False, True))
        kept, n = self.read(), len(self.hot.asked())
        for bad in ({}, {"map": True}, dict(data, more=1), dict(data, announce_follow=None), {k: v for k, v in data.items() if k != "entries"}, [data], "x"):
            self.assertEqual(self.post(cookie, "ctcss", bad)[0], 400, bad)
        self.assertEqual((self.read(), len(self.hot.asked())), (kept, n))

    def test_the_squelch_signed_in(self):
        self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.get(cookie)[1]["radio"]["squelch"], 8)
        self.assertEqual(self.post(cookie, "squelch", {"level": 4, "was": 8}), (200, {"ok": True, "changed": True, "squelch": 4, "read_back": True}))
        self.assertEqual(self.get(cookie)[1]["radio"]["squelch"], 4)
        self.assertRegex(self.read(), r"\nsquelch += 4\n")
        status, a = self.post(cookie, "squelch", {"level": 6, "was": 8})          # a page from before the change
        self.assertEqual((status, a["ok"], "is 4 now, not 8" in a["error"]), (400, False, True))
        self.assertEqual(self.post(cookie, "squelch", {"level": 4, "was": 4}), (200, {"ok": True, "changed": False, "squelch": 4}))
        self.assertEqual(self.post(cookie, "channel", self.CHANNEL)[1]["ok"], True, "a page from before the squelch slider sends no squelch with a channel")
        self.assertRegex(self.read(), r"\nsquelch += 4\n")
        self.assertEqual(self.hot.asked(), ["squelch 4", "channel 433450000 433450000 0 8"])
        self.assertEqual((self.backend.cmds, self.backend.passed_on()), ([], []), "nothing of it goes to the control port")

    def test_who_is_not_signed_in_gets_none_of_it(self):
        self.card_unit()
        for cookie in (None, "smartspot_setup=" + "A" * 32):
            self.assertEqual(self.get(cookie), (401, ""))
            for token in ("x" * 32, self.token()):
                for op, d in (("channel", self.CHANNEL), ("channel", dict(self.CHANNEL, band="uhf")), ("level", {"which": "output", "value": 1}), ("test-start", self.TONE),
                              ("test-start", dict(self.TONE, mode="two")), ("test-keep", {"id": "0" * 32}), ("test-stop", {}),
                              ("smeter", {"profile": "external"}), ("listen", {}), ("remote", {}), ("parrot", {"on": True}), ("parrot", {"on": False}),
                              ("squelch", {"level": 1, "was": 8}), ("ctcss", self.TONES_OFF)):
                    self.assertEqual(self.post(cookie, op, d, token)[0], 403, op)
        self.assertEqual((self.hot.lines, self.read()), ([], self.conf))
        monitor = self.http("GET", "/dashboard/monitor")[2]
        for word in ("ctcss_rx", "capture_pct", "squelch", "tones", "max_hz", "firmware", "band_set", "board_band", "announce_tone", "entries"):
            self.assertNotIn(word, monitor)

    def test_another_site_an_old_token_or_another_name(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        n = len(self.hot.lines)
        for kw in ({"headers": (("Origin", "http://evil.example"),)}, {"headers": (("Origin", "null"),)}, {"headers": (("Sec-Fetch-Site", "cross-site"),)}):
            for mode in ("one", "two"):
                self.assertEqual(self.post(cookie, "test-start", dict(self.TONE, mode=mode), token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "smeter", {"profile": "external"}, token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "listen", {}, token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "remote", {}, token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "parrot", {"on": True}, token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "squelch", {"level": 1, "was": 8}, token, **kw)[0], 403, kw)
            self.assertEqual(self.post(cookie, "ctcss", self.TONES_OFF, token, **kw)[0], 403, kw)
            self.assertEqual(self.get(cookie, **kw)[0], 403, kw)
        self.assertEqual(self.post(cookie, "test-start", self.TONE, token, host="evil.example")[0], 403)
        for bad in ("", "x" * 32, token[:-1]):
            self.assertEqual(self.post(cookie, "channel", self.CHANNEL, bad)[0], 403)
            self.assertEqual(self.post(cookie, "test-start", self.TONE, bad)[0], 403)
            self.assertEqual(self.post(cookie, "parrot", {"on": True}, bad)[0], 403)
            self.assertEqual(self.post(cookie, "squelch", {"level": 1, "was": 8}, bad)[0], 403)
            self.assertEqual(self.post(cookie, "ctcss", self.TONES_OFF, bad)[0], 403)
        self.assertEqual((self.hot.lines[n:], self.read()), ([], self.conf))

    def test_only_these_requests_and_only_well_formed(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        for op, d in (("get", {}), ("test", {"do": "start", "ready": True}), ("", {}), ("test-start", {}), ("test-start", {"ready": True}), ("test-start", {"mode": "one"}),
                      ("test-start", dict(self.TONE, ready=False)), ("test-start", dict(self.TONE, mode="three")), ("test-start", dict(self.TONE, mode=["one"])),
                      ("test-start", dict(self.TONE, do="stop")), ("test-start", dict(self.TONE, by=1e9)), ("test-start", dict(self.TONE, id="0" * 32)), ("test-start", dict(self.TONE, max_ms=900000)),
                      ("test-keep", {}), ("test-keep", {"id": "x"}), ("test-stop", {"op": "callsign"}),
                      ("channel", {}), ("channel", dict(self.CHANNEL, op="callsign")), ("channel", dict(self.CHANNEL, squelch=0)), ("level", []), ("level", "x"),
                      ("channel", {"band": "uhf"}), ("channel", dict(self.CHANNEL, band="uhf", squelch=0)), ("channel", dict(self.CHANNEL, band="2m")), ("level", {"which": "input", "value": 30, "band": "uhf"}),
                      ("level", {"which": "input", "value": 30, "key": "enabled"}), ("level", {"which": "input", "value": 300}),
                      ("smeter", {}), ("smeter", {"profile": "both"}), ("smeter", {"profile": "external", "lo": 0}), ("smeter", {"profile": "dummy", "key": "squelch"}),
                      ("listen", {"id": "0" * 32}), ("listen", {"src": "in"}), ("listen", []), ("listen", "x"),
                      ("remote", {"id": "0" * 32}), ("remote", {"on": True}), ("remote", []), ("remote", "x"),
                      ("parrot", {}), ("parrot", {"on": "true"}), ("parrot", {"on": 1}), ("parrot", {"on": None}), ("parrot", {"on": True, "by": 1}),
                      ("parrot", {"armed": True}), ("parrot", [True]), ("parrot-on", {}), ("parrot", "on"),
                      ("squelch", {}), ("squelch", {"level": 5}), ("squelch", {"was": 8}), ("squelch", {"level": 5, "was": 8, "op": "callsign"}),
                      ("squelch", {"level": 0, "was": 8}), ("squelch", {"level": 9, "was": 8}), ("squelch", {"level": 2.5, "was": 8}),
                      ("squelch", {"level": "5", "was": 8}), ("squelch", {"level": True, "was": 8}), ("squelch", {"level": 5, "was": "8"}),
                      ("squelch", [5, 8]), ("squelch", "5"), ("squelch", {"value": 5, "which": "squelch"}), ("level", {"which": "squelch", "value": 5})):
            status, a = self.post(cookie, op, d, token)
            self.assertEqual((status, a["ok"]), (400, False), (op, d))
        self.assertEqual(self.http("POST", self.RADIO, {"token": token, "op": "test-start", "data": "{"}, cookie=cookie)[0], 400)
        for path in ("/dashboard/radio/", "/dashboard/radio/test", "/dashboard/test"):
            self.assertIn(self.http("POST", path, {"token": token, "op": "test-start", "data": json.dumps(self.TONE)}, cookie=cookie)[0], (403, 404))
        for path in (self.RADIO + "?op=test-start", self.RADIO):            # looking at it, or a link to it, starts nothing
            self.http("GET", path, cookie=cookie)
        self.assertEqual((self.hot.asked(), self.hot.keyed, self.read()), ([], 0, self.conf))

    def test_the_internal_parrot_from_the_local_network(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.assertEqual(self.hot.asked(), [], "opening the tab arms nothing")
        self.assertEqual(self.post(cookie, "parrot", {"on": True}, token), (200, {"ok": True, "changed": True, "armed": True}))
        self.assertEqual(self.get(cookie)[1]["parrot"], {"armed": True, "playing": False})
        self.assertEqual(self.post(cookie, "parrot", {"on": True}, token), (200, {"ok": True, "changed": False, "armed": True}))
        self.assertEqual(self.post(cookie, "parrot", {"on": False}, token), (200, {"ok": True, "changed": True, "armed": False}))
        self.hot.testing = "x" * 32                     # the output test is on: the hotspot program says so, and that is shown
        status, a = self.post(cookie, "parrot", {"on": True}, token)
        self.assertEqual((status, a), (400, {"ok": False, "error": "The output test is on: stop it first"}))
        self.assertEqual((self.hot.asked(), self.hot.keyed, self.read()), (["parrot on", "parrot on", "parrot off", "parrot on"], 0, self.conf))
        self.assertEqual((self.backend.cmds, self.backend.passed_on()), ([], []), "nothing of it goes to the control port")

    def test_the_internal_parrot_is_not_armed_through_an_https_frontend_whatever_a_request_says(self):
        port, name = test_dash.Dash.front_port(self), "unit.tail0000.ts.net"
        b = self.unit(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (name, port))
        card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        self.unit.sync()
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        here = (("Origin", "https://" + name), ("Sec-Fetch-Site", "same-origin"))
        kw = {"address": "front", "host": name, "headers": here}
        status, headers, _ = self.http("POST", "/login", {"token": self.token(address="front", host=name), "code": b.c.net.claim, "next": "dashboard"}, **kw)
        self.assertEqual(status, 303)
        cookie = headers["set-cookie"].split(";")[0]
        status, got = self.get(cookie, **kw)
        self.assertEqual((status, got["front"], got["parrot"]), (200, True, {"armed": False, "playing": False}))
        for said in ((), (("X-Forwarded-For", "192.168.1.9"),), (("Tailscale-User-Login", "owner@example.com"), ("X-Real-IP", "192.168.1.9")),
                     (("Forwarded", "for=192.168.1.9;proto=http;host=smartspot.local"), ("X-Forwarded-Host", "smartspot.local"))):
            status, a = self.post(cookie, "parrot", {"on": True}, got["token"], address="front", host=name, headers=here + said)
            self.assertEqual((status, a["ok"], "local network" in a["error"]), (403, False, True), said)
        self.assertEqual(self.hot.asked(), [], "the hotspot program was not even asked")
        self.hot.parrot = True                          # armed on the radio with #2#: disarming it from afar takes something away only
        self.assertEqual(self.post(cookie, "parrot", {"on": False}, got["token"], **kw), (200, {"ok": True, "changed": True, "armed": False}))
        self.assertEqual(self.hot.asked(), ["parrot off"])
        local = self.sign_in()                          # on the local network the same unit arms it
        self.assertEqual(self.get(local)[1]["front"], False)
        self.assertEqual(self.post(local, "parrot", {"on": True}), (200, {"ok": True, "changed": True, "armed": True}))
        self.assertEqual((self.hot.keyed, self.read()), (0, self.conf))

    def test_the_setup_network_has_no_internal_parrot(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card(self, b)
        token = self.token(address="ap")
        for d in ({"on": True}, {"on": False}):
            status, _, _ = self.http("POST", self.RADIO, {"token": token, "op": "parrot", "data": json.dumps(d)}, address="ap")
            self.assertIn(status, (403, 404), d)
            self.assertIn(self.http("GET", self.RADIO, address="ap")[0], (302, 403, 404), d)
        self.assertEqual(self.hot.lines, [], "something on the setup network reached the hotspot program")

    def test_who_is_signed_in_gets_a_ticket_to_listen(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        status, a = self.post(cookie, "listen", {}, token)
        self.assertEqual((status, sorted(a)), (200, ["id", "ok"]))
        self.assertRegex(a["id"], "^[0-9a-f]{32}$")
        self.assertEqual(self.hot.asked(), ["listen " + a["id"]], "the hotspot program has to know it too")
        again = self.post(cookie, "listen", {}, token)[1]["id"]
        self.assertNotEqual(again, a["id"], "a ticket for every time")
        self.assertEqual((self.hot.asked()[1:], self.read(), self.hot.keyed), (["listen " + again], self.conf, 0))
        self.assertEqual((self.backend.cmds, self.backend.passed_on()), ([], []), "nothing of it goes to the control port from here")

    def test_signed_out_while_the_ticket_was_asked_for(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        with mock.patch.object(portal.Shared, "alive", return_value=False):
            status, a = self.post(cookie, "listen", {}, token)
        self.assertEqual((status, a["ok"]), (400, False))
        self.assertNotIn("id", a, "a ticket for somebody who is signed out")
        num = self.hot.asked()[-1].split()[1]
        self.assertNotIn(num, json.dumps(a))
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        n = len(self.hot.lines)
        self.assertEqual(self.post(cookie, "listen", {}, token)[0], 403)
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        n = len(self.hot.lines)
        self.skew = portal.SESSION_IDLE + 5
        self.assertEqual(self.post(cookie, "listen", {}, token)[0], 403)
        self.assertEqual(self.hot.lines[n:], [])

    def test_there_is_nothing_to_listen_to(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.hot.say["listen"] = {"ok": False, "error": "There is nothing to listen to"}
        self.assertEqual(self.post(cookie, "listen", {}, token), (400, {"ok": False, "error": "There is nothing to listen to"}))
        self.hot.say["listen"] = {"ok": False, "error": "Bad request"}              # a program from before this
        status, a = self.post(cookie, "listen", {}, token)
        self.assertEqual((status, a["ok"]), (400, False))
        self.assertIn("has to be started again", a["error"])
        self.hot.close()
        self.assertEqual(self.post(cookie, "listen", {}, token)[0], 400)

    def test_a_calibration_belongs_to_who_started_it(self):
        self.card_unit()
        one, two = self.sign_in(), self.sign_in()
        t1, t2 = self.get(one)[1]["token"], self.get(two)[1]["token"]
        status, a = self.post(one, "cal-start", {}, t1)
        self.assertEqual((status, sorted(a)), (200, ["id", "left_ms", "measure_ms", "ok", "phase"]))
        self.assertTrue(self.get(two)[1]["cal"], "another page is told")
        n = len(self.hot.asked())
        for op in ("cal-keep", "cal-stop"):
            self.assertEqual(self.post(two, op, {"id": a["id"]}, t2)[0], 400)
            self.assertEqual(self.post(one, op, {"id": "0" * 32}, t1)[0], 400)
            self.assertEqual(self.post(one, op, {}, t1)[0], 400)
            self.assertEqual(self.post(None, op, {"id": a["id"]}, t1)[0], 403)
            self.assertEqual(self.post(one, op, {"id": a["id"]}, t2)[0], 403)
            self.assertEqual(self.post(one, op, {"id": a["id"]}, t1, headers=(("Origin", "http://evil.example"),))[0], 403)
        for op, d in (("cal-start", {"id": "0" * 32}), ("cal-start", {"to": 99}), ("cal-apply", {"id": a["id"]}), ("cal-done", {"id": a["id"]}), ("cal", {})):
            self.assertEqual(self.post(one, op, d, t1)[0], 400, op)
        for cookie, token in ((None, t1), (two, "x" * 32), ("smartspot_setup=" + "A" * 32, t2)):
            self.assertEqual(self.post(cookie, "cal-start", {}, token)[0], 403)
        self.assertEqual(len(self.hot.asked()), n, "the hotspot program hears of none of these")
        self.assertEqual(self.post(one, "cal-keep", {"id": a["id"]}, t1), (200, {"ok": True, "phase": "wait", "left_ms": 12345, "voice_ms": 900, "need_ms": 1500, "downs": 2}))
        self.hot.phase = "ready"
        self.assertEqual(self.post(one, "cal-keep", {"id": a["id"]}, t1),
                         (200, {"ok": True, "phase": "over", "why": "", "changed": True, "from": 20, "to": 31, "unit": "percent", "loud_db": -20.3}))
        self.assertIn("capture_pct = 31", self.read())
        self.assertEqual((self.hot.keyed, self.backend.cmds), (0, []))

    def test_a_session_that_ends_ends_its_calibration_with_nothing_changed(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        num = self.post(cookie, "cal-start", {}, token)[1]["id"]
        self.hot.phase = "ready"
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual((self.hot.asked()[-1], self.hot.phase), ("cal-stop " + num, "over"))
        self.assertEqual(self.post(cookie, "cal-keep", {"id": num}, token)[0], 403)
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        num = self.post(cookie, "cal-start", {}, token)[1]["id"]
        self.hot.phase = "ready"
        n = len(self.hot.lines)
        self.skew = portal.SESSION_IDLE + 5
        self.assertEqual(self.post(cookie, "cal-keep", {"id": num}, token)[0], 403)
        self.assertEqual((self.hot.lines[n:], self.read()), ([], self.conf), "then nobody asks, and the hotspot program ends it itself")
        self.skew = 0
        self.hot.phase = "over"
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        with mock.patch.object(portal.Shared, "alive", return_value=False):     # signed out while it was asked for
            num = self.post(cookie, "cal-start", {}, token)[1]["id"]
        self.assertEqual(self.hot.asked()[-1], "cal-stop " + num)

    def test_signing_out_ends_a_test(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        num = self.post(cookie, "test-start", self.TONE, token)[1]["id"]
        self.assertEqual(self.hot.testing, num)
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.hot.testing, "", "still on after signing out")
        n = len(self.hot.lines)
        self.assertEqual(self.post(cookie, "test-keep", {"id": num}, token)[0], 403)
        self.assertEqual(self.hot.lines[n:], [])
        other = self.sign_in()
        token = self.get(other)[1]["token"]
        self.http("POST", "/logout", {"token": token}, cookie=other)
        self.assertEqual(self.hot.lines.count("test-stop"), 1, "who tested nothing stops nothing")

    def test_a_session_that_ended_cannot_keep_a_test_on(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        num = self.post(cookie, "test-start", self.TONE, token)[1]["id"]
        n = len(self.hot.lines)
        self.skew = portal.SESSION_IDLE + 5
        self.assertEqual(self.post(cookie, "test-keep", {"id": num}, token)[0], 403)
        self.assertEqual(self.post(cookie, "test-start", self.TONE, token)[0], 403)
        self.assertEqual(self.hot.lines[n:], [], "then the hotspot program hears nothing more and ends it itself")
        self.skew, self.hot.testing = 0, ""
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        num = self.post(cookie, "test-start", self.TONE, token)[1]["id"]
        self.assertEqual(self.post(cookie, "test-keep", {"id": num}, token)[0], 200)
        self.unit.lan.shared.drop_all()                             # the unit has a new setup code: nobody is signed in any more
        n = len(self.hot.lines)
        self.assertEqual([self.post(cookie, op, d, token)[0] for op, d in (("test-keep", {"id": num}), ("test-start", self.TONE))], [403, 403])
        self.assertEqual(self.hot.lines[n:], [])

    def test_another_page_can_stop_a_test_but_not_keep_it_on(self):
        self.card_unit()
        one, two = self.sign_in(), self.sign_in()
        t1, t2 = self.get(one)[1]["token"], self.get(two)[1]["token"]
        num = self.post(one, "test-start", dict(self.TONE, mode="two"), t1)[1]["id"]
        shown = self.http("GET", self.RADIO, cookie=two)[2]
        self.assertEqual((json.loads(shown)["test"]["mode"], num in shown), ("two", False), "it is told that there is one, and not its number")
        status, a = self.post(two, "test-start", self.TONE, t2)
        self.assertEqual((status, "output test is on" in a["error"], self.hot.testing), (400, True, num))
        self.assertEqual(self.post(two, "test-stop", {}, t2)[0], 200)
        self.assertEqual(self.post(one, "test-keep", {"id": num}, t1), (200, {"ok": True, "mode": "", "left_ms": 0, "ended": "it was stopped"}))
        self.assertEqual((self.hot.testing, self.hot.keyed), ("", 1), "and the page that had it starts nothing again")

    def test_a_start_that_waited_behind_something_else_keys_nothing(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.hot.slow["smeter"] = radio.START_WITHIN + 0.4
        other = threading.Thread(target=self.post, args=(cookie, "smeter", {"profile": "external"}, token))
        other.start()
        time.sleep(0.3)                                             # the controller is at that now
        status, a = self.post(cookie, "test-start", self.TONE, token)
        other.join(20)
        self.assertEqual((status, "nothing was transmitted" in a["error"]), (400, True), a)
        self.assertEqual((self.hot.keyed, self.hot.asked()), (0, ["smeter external"]))
        self.assertEqual(self.post(cookie, "test-start", self.TONE, token)[0], 200, "asked again, it does")

    def test_a_stop_that_overtakes_its_start_stops_it(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        real, asked, stopped = portal.ask, threading.Event(), threading.Event()

        def ask(env, req, timeout=30):
            if req.get("do") == "start":
                asked.set()
                stopped.wait(10)
            ans = real(env, req, timeout)
            if req.get("do") == "stop":
                stopped.set()
            return ans
        with mock.patch.object(portal, "ask", ask):
            start = threading.Thread(target=self.post, args=(cookie, "test-start", self.TONE, token))
            start.start()
            self.assertTrue(asked.wait(10))
            self.assertEqual(self.post(cookie, "test-stop", {}, token)[0], 200)
            start.join(20)
        self.assertEqual([x.split()[0] for x in self.hot.asked()], ["test-stop", "test-start", "test-stop"])
        self.assertEqual((self.hot.testing, self.hot.keyed), ("", 1))

    def test_signed_out_while_the_test_was_being_asked_for(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        with mock.patch.object(portal.Shared, "alive", return_value=False):
            self.post(cookie, "test-start", self.TONE, token)
        self.assertEqual(self.hot.asked()[-1], "test-stop")

    def test_the_setup_network_has_none_of_it(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card(self, b)
        token = self.token(address="ap")
        self.assertEqual(self.http("GET", self.RADIO, address="ap")[0], 302)
        status = self.http("POST", self.RADIO, {"token": token, "op": "test-start", "data": json.dumps(self.TONE)}, address="ap")[0]
        self.assertIn(status, (403, 404))
        self.assertEqual(self.hot.lines, [])

    # ---- which way in: the unit's own network, the owner's HTTPS frontend, the setup network ([audio] output_test)

    NAME = "unit.tail0000.ts.net"           # made up
    LIES = (("X-Forwarded-For", "192.168.1.9"), ("X-Real-IP", "192.168.1.9"), ("Forwarded", "for=192.168.1.9;host=smartspot.local;proto=http"),
            ("Tailscale-User-Login", "owner@example.com"), ("X-Forwarded-Host", "smartspot.local"), ("X-Forwarded-Proto", "http"), ("Via", "1.1 smartspot.local"))

    def front_unit(self, policy="default"):
        """A unit that has the owner's HTTPS frontend as well, and somebody signed in through it: their cookie."""
        port = test_dash.Dash.front_port(self)
        b = self.unit(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (self.NAME, port))
        card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.hot.policy = policy
        self.unit.sync()
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        self.there = {"address": "front", "host": self.NAME}
        self.form = dict(self.there, headers=(("Origin", "https://" + self.NAME),))
        status, headers, _ = self.http("POST", "/login", {"token": self.token(**self.there), "code": b.c.net.claim, "next": "dashboard"}, **self.form)
        self.assertEqual(status, 303)
        return headers["set-cookie"].split(";")[0]

    def front_post(self, cookie, op, data, token, more=()):
        return self.post(cookie, op, data, token, **dict(self.there, headers=(("Origin", "https://" + self.NAME),) + tuple(more)))

    def started(self):
        return [x for x in self.hot.asked() if x.startswith("test-start")]

    def test_on_the_units_own_network_when_the_owner_said_nothing(self):
        self.card_unit()                    # the stand-in has no word from the owner: output_test is left out
        cookie = self.sign_in()
        status, got = self.get(cookie)
        self.assertEqual((status, got["test"]["allowed"], got["test"]["policy"]), (200, True, "default"))
        self.assertEqual(self.hot.asked(), [], "to look keys nothing")
        for mode in ("one", "two"):
            status, a = self.post(cookie, "test-start", dict(self.TONE, mode=mode), got["token"])
            self.assertEqual((status, a["ok"], a["mode"]), (200, True, mode))
            self.assertEqual(self.post(cookie, "test-stop", {}, got["token"])[0], 200)
        self.assertEqual(len(self.started()), 2)

    def test_through_the_frontend_not_when_the_owner_said_nothing(self):
        cookie = self.front_unit()
        status, got = self.get(cookie, **self.there)
        self.assertEqual((status, got["test"]["allowed"], got["test"]["policy"]), (200, False, "default"))
        mine = got["token"]
        for mode in ("one", "two"):
            self.assertEqual(self.front_post(cookie, "test-start", dict(self.TONE, mode=mode), mine), (400, {"ok": False, "error": radio.LOCAL_ONLY}))
        for lie in self.LIES:               # nothing a client or a frontend says makes it the unit's own network
            self.assertEqual(self.front_post(cookie, "test-start", self.TONE, mine, (lie,))[0], 400, lie)
            self.assertEqual(self.get(cookie, **dict(self.there, headers=(lie,)))[1]["test"]["allowed"], False, lie)
        status, a = self.front_post(cookie, "test-start", dict(self.TONE, where="lan"), mine)
        self.assertEqual((status, a["error"]), (400, "Bad request"), "nor what the request says")
        self.assertEqual((self.started(), self.hot.keyed), ([], 0))
        self.assertEqual(self.front_post(cookie, "test-stop", {}, mine)[0], 200, "a stop is always taken")
        # the rest of the tab there is as before
        self.assertEqual(self.front_post(cookie, "smeter", {"profile": "external"}, mine), (200, {"ok": True, "changed": True, "profile": "external"}))

    def test_through_the_frontend_by_the_owners_own_word_as_before(self):
        cookie = self.front_unit(policy="on")
        got = self.get(cookie, **self.there)[1]
        self.assertEqual((got["test"]["allowed"], got["test"]["policy"]), (True, "on"))
        for mode in ("one", "two"):
            status, a = self.front_post(cookie, "test-start", dict(self.TONE, mode=mode), got["token"])
            self.assertEqual((status, a["ok"], a["mode"], a["left_ms"]), (200, True, mode, 300000))
            self.assertEqual(self.front_post(cookie, "test-keep", {"id": a["id"]}, got["token"]), (200, {"ok": True, "mode": mode, "left_ms": 287500, "ended": ""}))
            self.assertEqual(self.front_post(cookie, "test-stop", {}, got["token"])[0], 200)
        self.assertEqual((len(self.started()), self.hot.testing), (2, ""))

    def test_switched_off_by_the_owner_from_neither(self):
        cookie = self.front_unit(policy="off")
        got = self.get(cookie, **self.there)[1]
        self.assertEqual((got["test"]["allowed"], got["test"]["policy"]), (False, "off"))
        self.assertEqual(self.front_post(cookie, "test-start", self.TONE, got["token"])[0], 400)
        lan = self.sign_in()
        self.assertEqual(self.get(lan)[1]["test"]["allowed"], False)
        status, a = self.post(lan, "test-start", self.TONE)
        self.assertEqual((status, "switched off" in a["error"]), (400, True))
        self.assertEqual(self.hot.keyed, 0)

    def test_a_hotspot_program_from_before_the_word_through_the_frontend(self):
        cookie = self.front_unit(policy=None)                      # as features2's program says it: allowed, or not
        for allowed in (True, False):
            self.hot.allowed = allowed
            got = self.get(cookie, **self.there)[1]
            self.assertEqual((got["test"]["allowed"], got["test"]["policy"]), (allowed, "on" if allowed else "off"))
            status = self.front_post(cookie, "test-start", self.TONE, got["token"])[0]
            self.assertEqual(status, 200 if allowed else 400)
            self.front_post(cookie, "test-stop", {}, got["token"])
        self.assertEqual(self.hot.keyed, 1)

    def test_one_way_in_does_not_open_the_other(self):
        cookie = self.front_unit()
        lan = self.sign_in()
        token = self.get(lan)[1]["token"]
        status, a = self.post(lan, "test-start", self.TONE, token)
        self.assertEqual(status, 200)
        shown = self.get(cookie, **self.there)[1]
        self.assertEqual((shown["test"]["mode"], shown["test"]["allowed"], a["id"] in json.dumps(shown)), ("one", False, False))
        n = len(self.hot.lines)
        self.assertEqual(self.front_post(cookie, "test-keep", {"id": a["id"]}, shown["token"]), (400, {"ok": False, "error": radio.LOCAL_ONLY}),
                         "not kept on from there, not even with its number")
        self.assertEqual(self.hot.lines[n:], ["get"])
        self.assertEqual(self.post(lan, "test-keep", {"id": a["id"]}, token)[0], 200, "from where it was started, as before")
        self.assertEqual(self.front_post(cookie, "test-stop", {}, shown["token"])[0], 200, "a stop is taken from there")
        self.assertEqual((self.hot.testing, len(self.started())), ("", 1))
        self.assertEqual(self.front_post(cookie, "test-start", self.TONE, shown["token"])[0], 400, "but not start one itself")

    def test_the_setup_network_has_none_of_it_whatever_the_word(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card(self, b)
        for policy in ("default", "on", "off", None):
            self.hot.policy = policy
            token = self.token(address="ap")
            self.assertEqual(self.http("GET", self.RADIO, address="ap")[0], 302)
            for op, d in (("test-start", self.TONE), ("test-start", dict(self.TONE, where="lan"))):
                self.assertIn(self.http("POST", self.RADIO, {"token": token, "op": op, "data": json.dumps(d)}, address="ap")[0], (403, 404))
        self.assertEqual(self.hot.lines, [])

    def test_when_it_cannot_be_asked(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[1]["token"]
        self.hot.say["get"] = ""
        status, a = self.get(cookie)
        self.assertEqual((status, a["error"]), (503, radio.AWAY))
        self._stop_controller()
        self.assertEqual(self.get(cookie)[0], 503)
        self.assertEqual(self.post(cookie, "channel", self.CHANNEL, token)[0], 503)
        self.assertEqual(self.read(), self.conf)


if __name__ == "__main__":
    unittest.main(verbosity=2)
