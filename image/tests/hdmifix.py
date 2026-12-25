# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What the tests of the screen on HDMI share (test_hdmiview.py, test_hdmi.py):
a console to write to that can be looked at, and a made-up unit.

Vt is as much of a Linux console as hdmiscreen.Painter and hdmiaccess.render()
use: fed what a program wrote, it says what is on the screen, cell by cell, in
which of the sixteen colours. A sequence it does not know is written down
(unknown), so that a test notices when the programs begin to send one.

Everything here is made up: the callsigns, the names, the addresses (the ones
kept for documentation), the setup code. Nothing opens a socket or starts a
program (test_harness.py holds that).
"""
import codecs
import gzip
import re
import struct

SEQ = re.compile(r"\x1b(?:%G|\]P[0-9a-fA-F]{7}|\]R|\[\?(?:25|7)[lh]|\[[0-9;]*[HmJ]|7|8)")
CODE = "made-up-code-7"                 # a setup code of the tests: no unit has it
PASSPHRASE = "made-up-wifi-pass"        # and the passphrase of a setup network that does not exist
NAME = "smartspot-test"
CODE_NOTE = "\nSmartSPOT setup on your network: http://%s.local/ (or the address the router gave)\n  setup code %s\n\n" % (NAME, CODE)
SETUP_NOTE = "\nSmartSPOT setup: join the Wi-Fi network SmartSPOT-TEST\n  passphrase %s\n  then open http://192.0.2.1/\n\n" % PASSPHRASE


class Vt:
    def __init__(self, rows, cols):
        self.rows, self.cols = rows, cols
        self.cells = [[(" ", 7, 0)] * cols for _ in range(rows)]
        self.row = self.col = 0
        self.fg, self.bg, self.bold, self.blink = 7, 0, False, False
        self.saved = None
        self.palette, self.cursor, self.wrap, self.utf8 = {}, True, True, False
        self.cleared, self.reset, self.unknown, self.spilled, self.written = 0, 0, [], 0, 0
        self.dec, self.buf = codecs.getincrementaldecoder("utf-8")("replace"), ""

    def feed(self, data):
        text, i = self.buf + self.dec.decode(data), 0
        self.buf = ""
        while i < len(text):
            if text[i] != "\x1b":
                self._put(text[i])
                i += 1
                continue
            m = SEQ.match(text, i)
            if m:
                self._seq(m.group(0))
                i = m.end()
            elif len(text) - i < 12 and not re.search(r"[A-Za-z]", text[i + 2:]):
                self.buf = text[i:]                 # not all of it yet
                return
            else:
                self.unknown.append(text[i:i + 10])
                i += 1

    def _put(self, ch):
        if ch < " ":
            self.unknown.append(repr(ch))
            return
        if self.col >= self.cols:                   # no wrapping at the right edge: the last cell is written over
            self.col = self.cols - 1
            self.spilled += 1
        if 0 <= self.row < self.rows:
            self.cells[self.row][self.col] = (ch, self.fg | (8 if self.bold else 0), self.bg | (8 if self.blink else 0))
            self.written += 1
        self.col += 1

    def _seq(self, s):
        if s == "\x1b%G":
            self.utf8 = True
        elif s.startswith("\x1b]P"):
            self.palette[int(s[3], 16)] = s[4:].lower()
        elif s == "\x1b]R":
            self.palette, self.reset = {}, self.reset + 1
        elif s.startswith("\x1b[?"):
            on = s.endswith("h")
            if s[3:-1] == "25":
                self.cursor = on
            else:
                self.wrap = on
        elif s == "\x1b7":
            self.saved = (self.row, self.col, self.fg, self.bg, self.bold, self.blink)
        elif s == "\x1b8":
            if self.saved:
                self.row, self.col, self.fg, self.bg, self.bold, self.blink = self.saved
        elif s.endswith("H"):
            parts = [int(p) for p in s[2:-1].split(";") if p] + [1, 1]
            self.row, self.col = parts[0] - 1, parts[1] - 1
        elif s.endswith("J"):
            if s != "\x1b[2J":
                self.unknown.append(s)
            self.cells = [[(" ", self.fg | (8 if self.bold else 0), self.bg | (8 if self.blink else 0))] * self.cols for _ in range(self.rows)]
            self.cleared += 1
        elif s.endswith("m"):
            for p in [int(p) for p in s[2:-1].split(";") if p] or [0]:
                if p == 0:
                    self.fg, self.bg, self.bold, self.blink = 7, 0, False, False
                elif p == 1:
                    self.bold = True
                elif p == 5:
                    self.blink = True
                elif 30 <= p <= 37:
                    self.fg = p - 30
                elif 40 <= p <= 47:
                    self.bg = p - 40
                else:
                    self.unknown.append(s)

    def text(self):
        return "\n".join("".join(c[0] for c in line).rstrip() for line in self.cells)

    def line(self, row):
        return "".join(c[0] for c in self.cells[row])

    def find(self, word):
        """(row, col) of the first place the word is, None when it is nowhere."""
        for r in range(self.rows):
            c = self.line(r).find(word)
            if c >= 0:
                return r, c
        return None


def psf2(chars, width=8, height=16):
    """A console font file (PSF2, gzip) of empty glyphs that says it has these characters."""
    size = (width + 7) // 8 * height
    head = b"\x72\xb5\x4a\x86" + struct.pack("<7I", 0, 32, 1, len(chars), size, height, width)
    return gzip.compress(head + b"\0" * size * len(chars) + b"".join(c.encode("utf-8") + b"\xff" for c in chars))


def psf1(chars, height=16):
    """The same in the older form (PSF1, 256 glyphs)."""
    table = b"".join(struct.pack("<H", ord(c)) + b"\xff\xff" for c in chars) + b"\xff\xff" * (256 - len(chars))
    return gzip.compress(b"\x36\x04\x02" + bytes([height]) + b"\0" * 256 * height + table)


def state(**over):
    """The state of a hotspot that does not exist, as its program says it (docs/API.md §6)."""
    st = {"type": "state", "ts": 1766150000000,
          "node": {"callsign": "ON0TST-HS", "operator": "ON0TST"},
          "radio": {"freq_hz": 434925000, "freq_tx_hz": 434925000, "bandwidth": "narrow", "ctcss_rx": "88.5", "ctcss_tx": "88.5",
                    "cos_open": False, "rssi": -1, "smeter_notenna2": True, "smeter_rssi_lo": 79, "smeter_rssi_hi": 100},
          "engine": {"state": "idle", "rx_link": -1,
                     "selected": {"slot": 1, "network": "svxlink", "target": 8, "label": "Test reflector", "priority": 0,
                                  "locked": False, "hard_locked": False},
                     "follow": {"active": False}, "call": {"ringing": False, "in_call": False}, "parrot": False},
          "links": [{"slot": 1, "link": "svxlink", "dest": "svx.test.example", "network": "svxlink", "name": "svx.test.example",
                     "label": "Test reflector", "connected": True, "priority": 0, "default_tg": 8, "monitor": [8, 9, 9990]},
                    {"slot": 2, "link": "brandmeister", "dest": "BrandMeister", "network": "brandmeister", "label": "",
                     "connected": True, "default_tg": 0, "monitor": [206, 2061]},
                    {"slot": 4, "link": "dstar", "dest": "REF001 ref.test.example port 20001", "network": "dstar", "label": "REF001",
                     "connected": False, "default_tg": 3, "monitor": [], "modules": [{"letter": "A", "code": 1}, {"letter": "C", "code": 3}]}],
          "muted": [{"slot": 2, "target": 2061}], "talker": None,
          "audio": {"auto_duck": True, "auto_duck_pct": 5, "roger_beep": True}}
    st.update(over)
    return st


HELLO = {"type": "hello", "fw": "stand-in", "proto": 1, "node": {"callsign": "ON0TST-HS", "operator": "ON0TST"}}


def buttons():
    """The owner's Buttons as the controller gives them (buttons.view())."""
    return {"ok": True, "most": 24,
            "links": [{"section": "reflector", "link": "svxlink", "kind": "svxlink", "name": "Test", "dest": "svx.test.example", "slot": 1, "why": "", "low": 1, "high": 99999},
                      {"section": "brandmeister", "link": "brandmeister", "kind": "brandmeister", "name": "", "dest": "BrandMeister", "slot": 2, "why": "", "low": 1, "high": 16777215}],
            "buttons": [
                {"id": "b-parrot", "title": "Parrot", "section": "reflector", "link": "svxlink", "kind": "svxlink", "dest": "svx.test.example",
                 "by": "number", "target": 9990, "call": "", "name": "", "why": ""},
                {"id": "b-belgium", "title": "Belgium", "section": "brandmeister", "link": "brandmeister", "kind": "brandmeister", "dest": "BrandMeister",
                 "by": "number", "target": 206, "call": "", "name": "", "why": ""},
                {"id": "b-gone", "title": "Old one", "section": "fusion", "link": "fusion", "kind": "fusion", "dest": "ysf.test.example port 42000",
                 "by": "number", "target": 5, "call": "", "name": "", "why": "Fusion 1 is switched off under Links"}]}


def status(**over):
    """What the controller says of a unit that does not exist (daemon.Controller.status(), the fields the screen uses)."""
    st = {"version": "test", "state": "online", "why": "on the network", "callsign": "ON0TST-HS", "hostname": NAME,
          "setup": {"ssid": "SmartSPOT-TEST", "address": "192.0.2.1", "up": False, "allowed": True, "clients": 0, "error": ""},
          "lan": {"on": True, "addresses": ["192.0.2.10"]}, "hotspot": "active", "dashboard": "", "first_off": False, "as_made": False}
    st.update(over)
    return st


def meter(seq=1, rms=-23, peak=-9, clip=False, side="in", carrier=True):
    """One reading of the audio meter as dash.Feed.meter() gives it."""
    ok = {"state": "ok", "peak": peak, "rms": rms, "clip": clip, "bands": [-90 + (i * 7) % 60 for i in range(32)]}
    idle = {"state": "idle"}
    got = {"v": 1, "seq": seq, "rate": 16000, "age": 10, "next": 250, "in": dict(ok, carrier=carrier) if side == "in" else idle,
           "out": ok if side == "out" else idle}
    return got
