# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What the screen on HDMI shows (hdmi.py): its three pictures, drawn on a
Screen (hdmiscreen.py) from what the unit knows. Nothing here asks anybody
anything, reads a key or sends a thing: given the same, it draws the same.

  standby()     the display is away (no monitor, one that sleeps, another
                console in front): one line, so that nothing old is shown as if
                it were so now when the picture comes back.

  fallback()    the dashboard cannot be shown: who and where this unit is, why
                there is no dashboard, and a place for the setup access. That
                place is left alone here (Screen.leave): its lines are written
                by hdmiaccess.py, and nothing of them is known to this program.

  live()        the dashboard, split in two: left the meters (state, S-meter,
                audio level, spectrum) and the owner's Buttons; right all links
                and what happened. It is the dashboard's Control tab
                (web/app.js) in characters: the same things, worded and counted
                by the same rules, which are written here once more in Python
                and held to the page's by tests/web/hdmi_fixture.js and
                image/tests/test_hdmi.py: smLevel/smLabel, airWhere, talkerWho,
                the audio meter's words and scale, the Activity lines, the
                Buttons (buttonNow, buttonCalled).

Nothing here asks for the setup code, and nothing here is ever given it.
"""
import math
import time

from . import hdmiscreen as hs
from .hdmiaccess import band_place
from .hdmiscreen import (AMBER, AMBERBG, BG, BRONZE, CYAN, DIM, FRAME, GREEN, GREENBG, MINT, MUTED, PANEL, RED, REDBG, TEXT, WHITE)

# ---- the rules of web/app.js, once more -----------------------------------------------------------

SM_SEGS = 15                    # S1..S9 and S9+10..S9+60
SM_EXT = (79, 100)              # External antenna: S1 and S9+60
AUD_LOW = -90                   # dBFS at the foot of the spectrum
AUD_FROM = 250                  # Hz: what comes in is shown from here up
AUD_HOLD = 1.5                  # s a peak is kept
AUD_CLIP = 2.0                  # s "clipping" stays
AUD_LATE = 1.5                  # s after which a reading is not of now any more (a guest's: the read model is what this screen has)
AIR_GUEST = 3.0                 # s without a word of the unit: it is not there
AUD_SIDE = {"in": "Input", "out": "Output"}
DTMF_TARGET = {"svxlink": "tg", "brandmeister": "tg", "allstar": "node", "dstar": "module", "echolink": "node", "fusion": "DG-ID"}
LINK_NAMES = {"reflector": "SvxLink", "svxlink": "SvxLink", "dstar": "D-STAR", "fusion": "Fusion"}
LINK_NAMES_ONE = {"brandmeister": "BrandMeister", "allstar": "AllStar", "echolink": "EchoLink"}
MONITORED = ("svxlink", "brandmeister", "allstar")


def js_round(x):
    """Math.round(): a half goes up."""
    return math.floor(x + 0.5)


def fmt_freq(hz):
    return "%.4f MHz" % (hz / 1e6)


def sm_level(radio, rssi):
    """The number of lit segments of the S-meter, -1 for none: smLevel()."""
    if rssi is None or rssi < 0:
        return -1
    if radio.get("smeter_notenna2") is False:
        lo, hi = SM_EXT
        return max(1, min(SM_SEGS, js_round(1 + (rssi - lo) / (hi - lo) * (SM_SEGS - 1))))
    lo, hi = radio.get("smeter_rssi_lo", 79), radio.get("smeter_rssi_hi", 100)
    if hi <= lo:
        return 0
    return max(0, min(SM_SEGS, js_round(1 + (rssi - lo) / (hi - lo) * 12)))


def sm_label(rssi, lvl, dash="—", mid="·"):
    if lvl < 0:
        return dash
    return ("S%d" % lvl if lvl <= 9 else "S9+%d" % ((lvl - 9) * 10)) + " %s %d" % (mid, rssi)


def dstar_letter(code, mods=None):
    for letter, c in mods or [(chr(65 + i), i + 1) for i in range(26)]:
        if c == code:
            return letter
    return "B"


def air_where(state, m):
    """Where an over is: "svxlink TG 9990", or the network alone when it did not say for which. airWhere()."""
    if not m.get("target"):
        return m.get("network", "")
    kind = DTMF_TARGET.get(m.get("network"))
    link = next((x for x in (state or {}).get("links", []) if x.get("slot") == m.get("slot")), None)
    mods = [(x["letter"], x["code"]) for x in link["modules"]] if link and link.get("modules") else [(chr(65 + i), i + 1) for i in range(26)]
    mod = next((letter for letter, code in mods if code == m["target"]), None) if kind == "module" else None
    return "%s %s %s" % (m.get("network", ""), kind if kind and kind != "tg" else "TG", mod if mod else m["target"])


def talker_who(m):
    """Who talks, as well as it is known: talkerWho()."""
    if m.get("alias"):
        return m["alias"]
    if m.get("callsign"):
        return m["callsign"] + (" (%s)" % m["name"] if m.get("name") else "")
    return "DMR ID %d" % m["dmr_id"] if m.get("dmr_id") else ""


def event_text(state, e):
    """(kind, text) of one thing that happened, as the Activity list of the page words it (onMsg()); None for
    what is not shown there."""
    kind = e.get("type")
    if kind == "select":
        return kind, air_where(state, e) + (" (%s)" % e["source"] if e.get("source") else "")
    if kind == "follow":
        return kind, air_where(state, e) + (" %s" % e["callsign"] if e.get("callsign") else "")
    if kind == "revert":
        return kind, "home TG %s" % e.get("target", 0)
    if kind == "talker":
        if not e.get("active"):
            return kind, "stop"
        who = talker_who(e)
        return kind, air_where(state, e) + (" " + who if who else "")
    if kind == "over":
        return kind, "%s %ss %s %s" % (e.get("dir", ""), _num_text(e.get("seconds", 0)), hs.GLYPHS["mid"][0], air_where(state, e))
    if kind == "link":
        return kind, "%s %s" % (e.get("network", ""), "up" if e.get("connected") else "down")
    if kind == "lock":
        return kind, "%s %s" % (e.get("kind", ""), "on" if e.get("on") else "off") + (" TG %s" % e["target"] if e.get("target") else "")
    if kind == "call":
        return kind, "%s" % e.get("event", "") + (" from %s" % e["caller"] if e.get("caller") else "")
    return None


def _num_text(v):
    """A number as JavaScript writes it in a string: 3 and not 3.0."""
    return str(int(v)) if isinstance(v, (int, float)) and float(v).is_integer() else str(v)


def clock_text(ts_ms=None, now=None):
    """HH:MM:SS, the unit's own time: of when something happened (ms), or of now."""
    t = time.localtime(ts_ms / 1000.0 if ts_ms else now)
    return "%02d:%02d:%02d" % (t.tm_hour, t.tm_min, t.tm_sec)


def aud_db(v, minus="−"):
    t = js_round(abs(v))
    return (minus if t else "") + "%d dBFS" % t


class Audio:
    """The audio meter of the page (audTake(), audWord(), audShow()), for the read model's readings: which of the two
    sides is shown, the peaks of the last AUD_HOLD, how long "clipping" stays, and when a reading is not of now."""

    def __init__(self):
        self.src, self.got, self.at, self.top = "in", None, None, 8000.0
        self.peaks, self.clip_at, self.bands = [], None, None
        self.seq = None

    def _forget(self, got):
        self.got, self.peaks, self.clip_at, self.bands = got, [], None, None

    def take(self, m, now):
        """A reading of the read model (dash.Feed.meter(), as a dict). Returns what it says of the carrier
        right now ({"state", "cos_open", "rssi"}) or None."""
        if not isinstance(m, dict):
            return None
        if m.get("in") is None or m.get("out") is None or m.get("seq") == self.seq:
            return m.get("now")
        self.seq = m.get("seq")
        age = m.get("age", 0) / 1000.0
        src = "out" if isinstance(m["out"], dict) and m["out"].get("state") == "ok" else "in"
        r = self._side(m.get(src))
        if r is None or not m.get("rate", 0) >= 1000 or not age < AUD_LATE:
            return m.get("now")
        if src != self.src:
            self.src = src
            self._forget(None)
        if r["state"] != "ok":
            self._forget(r)
        else:
            self.got, self.top = r, m["rate"] / 2.0
            self.peaks = [p for p in self.peaks if now - p[0] < AUD_HOLD] + [(now, r["peak"])]
            if r["clip"]:
                self.clip_at = now
            if r["bands"]:
                self.bands = [max(0.0, 1 - db / AUD_LOW) for db in r["bands"]]
        self.at = now - max(0.0, age)
        return m.get("now")

    @staticmethod
    def _side(s):
        def level(v):
            return isinstance(v, (int, float)) and not isinstance(v, bool) and -120 <= v <= 0
        if not isinstance(s, dict) or not isinstance(s.get("state"), str):
            return None
        if s["state"] != "ok":
            return {"state": "idle" if s["state"] == "idle" else "none"}
        if not level(s.get("peak")) or not level(s.get("rms")):
            return None
        bands = s.get("bands")
        return {"state": "ok", "peak": s["peak"], "rms": s["rms"], "clip": bool(s.get("clip")), "carrier": s.get("carrier") is True,
                "bands": bands if isinstance(bands, list) and 0 < len(bands) <= 256 and all(level(b) for b in bands) else None}

    def lost(self):
        """Nobody tells any more: nothing stays as if it were so now."""
        self.src = "in"
        self._forget(None)
        self.at = None

    def rest(self):
        """Nothing is received or sent, and the meter is not asked for: there is no carrier, and that is all there is to say."""
        self.src = "in"
        self._forget({"state": "idle"})
        self.at = None

    def view(self, now):
        """What is drawn: side, word, whether it is live, average and highest peak (dBFS), clipping, the bands (0..1)
        and from which one they are shown, and the frequency at the right edge (Hz)."""
        if self.got is not None and self.at is not None and not 0 <= now - self.at <= AUD_LATE:
            self.src = "in"
            self._forget(None)
        live = self.got is not None and self.got["state"] == "ok"
        if self.got is None:
            word = "no data" if self.at is not None or self.seq is not None else ""
        elif not live:
            word = "no samples" if self.got["state"] == "none" else "no carrier"
        else:
            word = "transmitting" if self.src == "out" else "receiving" if self.got["carrier"] else "no carrier"
        self.peaks = [p for p in self.peaks if now - p[0] < AUD_HOLD]
        bands = self.bands if live and self.bands else None
        return {"side": AUD_SIDE[self.src], "word": word, "live": live, "rms": self.got["rms"] if live else None,
                "peak": max((p[1] for p in self.peaks), default=-60.0) if live else None,
                "clip": live and self.clip_at is not None and now - self.clip_at < AUD_CLIP, "bands": bands,
                "first": js_round(AUD_FROM / self.top * len(bands)) if bands and self.src == "in" else 0, "top": self.top}


def link_title(section):
    """What the page calls a link: linkTitle()."""
    for base in ("reflector", "svxlink", "dstar", "fusion"):
        rest = section[len(base):]
        if section.startswith(base) and (rest == "" or rest in ("2", "3", "4", "5", "6", "7", "8", "9", "10")):
            return "%s %s" % (LINK_NAMES[base], rest or "1")
    return LINK_NAMES_ONE.get(section, section)


def target_called(kind, b):
    """What a button goes to, in words: targetCalled()."""
    if kind == "echolink" and b.get("call"):
        return "%s (%s)" % (b["name"], b["call"]) if b.get("name") else b["call"]
    t = b.get("target", 0)
    if kind == "dstar":
        n = "module %s" % (dstar_letter(t) if 1 <= t <= 26 else t)
    elif kind in ("allstar", "echolink"):
        n = "node %s" % t
    elif kind == "fusion":
        n = "DG-ID %s" % t
    else:
        n = "TG %s" % t
    return "%s (%s)" % (b["name"], n) if b.get("name") else n


def button_called(b, links, mid="·"):
    """buttonCalled(): "SvxLink 2 · BE · TG 9990"."""
    name = next((x.get("name", "") for x in links or [] if x.get("section") == b.get("section")), "")
    return link_title(b.get("section", "")) + (" %s %s" % (mid, name) if name else "") + " %s " % mid + target_called(b.get("kind"), b)


def button_now(b, full):
    """(the digit that leads to the button's link now, "") or (None, why nothing can be selected): buttonNow().
    full: the links as the hotspot program that runs says them (its state on the connection of the keys, hdmigate.py),
    None when it has not said."""
    if b.get("why"):
        return None, b["why"]
    if full is None:
        return None, "The hotspot program has not answered yet"
    if any("link" not in x for x in full):
        return None, "The hotspot program that runs does not know buttons yet: it has to be started again"
    if not any(x["link"] == b.get("link") for x in full):
        return None, "The hotspot program does not run this link: what was saved is not taken over yet, or the link could not be started"
    for x in full:
        if x["link"] == b.get("link") and x.get("dest") == b.get("dest") and x.get("slot", -1) >= 0:
            return x["slot"], ""
    return None, "The hotspot program has not taken over what was saved under Links yet"


def buttons_view(buttons, links, full, selected, mid="·"):
    """The owner's buttons as Control shows them (shortcuts()): for each its title, what it goes to, why it does nothing
    ("" when it can be pressed), whether it is what is selected now, and whether another link is locked."""
    locked = bool(selected.get("locked") or selected.get("hard_locked"))
    out = []
    for b in buttons:
        slot, why = button_now(b, full)
        out.append({"id": b.get("id", ""), "title": b.get("title", ""), "to": button_called(b, links, mid), "why": why, "slot": slot,
                    "current": not why and slot == selected.get("slot") and b.get("target") == selected.get("target") and not b.get("call"),
                    "suppressed": not why and locked and slot != selected.get("slot"), "b": b})
    return out


# ---- drawing --------------------------------------------------------------------------------------

EVENT_FG = {"talker": MINT, "select": AMBER, "follow": AMBER, "revert": MUTED, "over": CYAN, "link": CYAN, "lock": AMBER,
            "call": MINT, "error": RED, "said": MINT}
STATE_BADGE = {"rx": (MINT, GREENBG), "tx": (RED, REDBG), "test": (RED, REDBG), "announce": (AMBER, AMBERBG), "parrot": (AMBER, AMBERBG)}
NETWORK_WORD = {"boot": "starting", "online": "on the network", "holding": "waiting for the network", "setup": "setup network",
                "joining": "joining a Wi-Fi network", "retrying": "trying again", "offline": "no network"}
# The keys, in the order of the line at the foot: (what is written for the key, what it does, does it work the hotspot:
# those work while the keys are on (hdmigate.py); the other two change what is shown, and work whenever there is a dashboard)
KEYS = (("←/→", "Button", True), ("Space", "Select", True), ("P", "Park", True), ("L", "Lock", True), ("E", "Exclusive", True),
        ("I", "Speak IP", True), ("V", "Version", True), ("M", "Monitor list", True), ("R", "Refresh", False), ("Enter", "Links", False))


def wordmark(scr, row, col):
    col = scr.put(row, col, "Smart", WHITE, BG)
    return scr.put(row, col, "SPOT", AMBER, BG)


def _right(scr, row, text, fg=MUTED, bg=BG, margin=1):
    scr.put(row, scr.cols - margin - len(text), text, fg, bg)


def standby(scr, name=""):
    """Nothing is of now: one line in the middle."""
    row = scr.rows // 2
    text = "SmartSPOT" + (" %s " % scr.g.mid + name if name else "")
    col = max(0, (scr.cols - len(text)) // 2)
    col = wordmark(scr, row, col)
    scr.put(row, col, text[9:], MUTED, BG)


BAND_OWN = ("The setup code of this unit is in SMARTSPOT-ACCESS.txt on its SD card: the small partition that every computer can "
            "read. Logged in on the unit: sudo smartspot-helper setup-code")


def wifi_line(w, lan=True):
    """What the Wi-Fi radio is doing (daemon.py, _wifi_now()), in words, and whether that is a network somebody can use: (text,
    joined). None while the unit's own setup network is up: that has a line of its own. w has no passphrase, of any network."""
    state, name = w.get("state"), w.get("ssid") or ""
    if state == "setup":
        return None
    if state == "joined":
        at = next((a for a in w.get("addresses") or [] if ":" not in a), "")
        return "joined %s%s" % (name or "a network (its name is not known yet)", "" if not at else ", http://%s/" % at if lan else ", " + at), True
    if state == "idle":
        return "not connected" + ("" if not w.get("cable") else ": the unit is on its network cable" +
                                  (". Its own setup network starts by itself when that gives no network" if w.get("own") else "")), False
    return {"joining": "joining %s" % (name or "a network it knows"),
            "no-address": "on %s, which has not given an address yet" % (name or "a network"),
            "starting": "the unit's own setup network is being started",
            "failed": "the unit's own setup network did not start; it is tried again",
            "none": "no Wi-Fi radio that can be used"}.get(state, "not known yet"), False


def fallback(scr, f):
    """f: {"name", "addresses", "lan", "network": (state, why), "setup": {"up", "ssid", "address"} or None,
    "wifi": what wifi_line() reads, or None, "why": the word of dash.NOT_READY or "", "say": what that means, "clock", "away": the setup service does not answer,
    "band": False when hdmiaccess.py cannot be asked: then the place says where the setup code is, and no more}.
    True when the place of the setup access is in the picture (band_place()): only then is hdmiaccess.py asked to write there."""
    g, cols = scr.g, scr.cols
    wordmark(scr, 1, 3)
    scr.put(1, 13, "setup information", MUTED, BG)
    _right(scr, 1, f.get("clock", ""), MUTED, BG, 3)
    scr.put(2, 3, g.h * max(0, cols - 6), BRONZE, BG)
    row, lab, val = 4, 3, 21
    width = max(10, cols - val - 3)

    said = []                                                       # (label, its lines, colour, the lines it keeps when there is little room)

    def line(label, text, fg=TEXT, least=1):
        said.append((label, hs.wrap(g.clean(text), width)[:3], fg, least))

    name = f.get("name") or ""
    if f.get("away"):
        line("This unit", name or "SmartSPOT")
        line("Setup service", "It does not answer (yet). This screen looks again every few seconds.", AMBER)
    else:
        line("This unit", name or "(no name yet)")
        if name and f.get("lan"):
            line("On your network", "http://%s.local/" % name, AMBER)
        adds = f.get("addresses") or []
        line("Addresses", ", ".join("http://%s/" % a for a in adds[:4]) if adds and f.get("lan") else ", ".join(adds[:4]) if adds
             else "none yet: no cable that gives an address, no Wi-Fi network joined", TEXT if adds else MUTED)
        state, why = f.get("network") or ("", "")
        word = NETWORK_WORD.get(state, state)
        line("Network", (word + (": %s" % why if why and why != word else "")) if state else "not known yet", TEXT)
        setup = f.get("setup")
        if setup and setup.get("up"):
            line("Setup network", "Wi-Fi %s, then open http://%s/" % (setup.get("ssid", ""), setup.get("address", "")), AMBER, 2)
        wifi = wifi_line(f["wifi"], f.get("lan")) if f.get("wifi") else None
        if wifi and not (setup and setup.get("up")):
            line("Wi-Fi", wifi[0], AMBER if wifi[1] else TEXT, 2)
        said.append(None)
        line("Dashboard", f.get("say") or "It is not available yet.", RED if f.get("why") in ("failed", "off", "files") else TEXT)
    top, left, height, width = band_place(scr.rows, scr.cols)
    most = 3                                                        # on a small console long texts give way to the place of the setup access
    while most > 1 and row + sum(min(len(x[1]), max(most, x[3])) if x else 1 for x in said) >= top - 1:
        most -= 1
    for x in said:
        if x is None:
            row += 1
            continue
        for i, part in enumerate(x[1][:max(most, x[3])]):
            if row < scr.rows:
                if i == 0:
                    scr.put(row, lab, x[0], MUTED, BG)
                scr.put(row, val, part, x[2], BG)
                row += 1
    band = top - 1 > row and not f.get("away")
    if band:
        scr.put(top - 1, left, "Setup access", MUTED, BG)
        scr.put(top - 1, left + 13, g.h * max(0, width - 13), FRAME, BG)
        if f.get("band", True):
            scr.leave(top, left, height, width)
        else:
            for i, part in enumerate(hs.wrap(BAND_OWN, width)[:height]):
                scr.put(top + i, left, part, TEXT, BG)
    foot = scr.rows - 2
    scr.put(foot - 1, 3, g.h * max(0, cols - 6), FRAME, BG)
    scr.put(foot, 3, "The dashboard appears here by itself when the hotspot program is ready. Nothing has to be pressed."[:cols - 6], MUTED, BG)
    return band


def _badge(scr, row, col, word, fg, bg):
    return scr.put(row, col, " %s " % word, fg, bg)


def _chip(scr, row, col, word, on, fg, bg):
    return scr.put(row, col, " %s " % word, fg if on else DIM, bg if on else PANEL) + 1


def _now(scr, top, left, height, width, st, talker, aud, away):
    """The Now panel with its meters: state, what is selected, who talks, the channel, the locks, the S-meter, the audio
    meter and its spectrum."""
    g, e, radio = scr.g, st["engine"], st["radio"]
    sel, state = e["selected"], e.get("state") or "idle"
    if away:
        state = g.dash
    row = top
    fg, bg = STATE_BADGE.get(state, (TEXT, PANEL))
    col = _badge(scr, row, left, state.upper(), fg, bg)
    scr.put(row, col + 1, ("TG %s" % sel["target"]) if sel.get("target") else ("PARKED" if state == "idle" else g.dash), AMBER, BG, width - (col + 1 - left))
    row += 1
    scr.put(row, left, (sel["network"] + (" %s %s" % (g.mid, sel["label"]) if sel.get("label") else "")) if sel.get("network") else "", MUTED, BG, width)
    row += 1
    if talker:
        here = bool(talker.get("target")) and talker.get("slot") == sel.get("slot") and talker.get("target") == sel.get("target")
        who = talker.get("alias") or ((talker["callsign"] + (" %s %s" % (g.mid, talker["name"]) if talker.get("name") else "")) if talker.get("callsign")
                                      else "DMR ID %d" % talker["dmr_id"] if talker.get("dmr_id") else "")
        where = air_where(st, talker)
        scr.put(row, left, g.play + " " + ((who + ("" if here else " %s %s" % (g.mid, where))) if who else where), MINT, BG, width)
    else:
        scr.put(row, left, "", TEXT, BG, width)
    row += 1
    freq = ""
    if radio.get("freq_hz"):
        freq = fmt_freq(radio["freq_hz"])
        if radio.get("freq_tx_hz") and radio["freq_tx_hz"] != radio["freq_hz"]:
            freq += " RX / %s TX" % fmt_freq(radio["freq_tx_hz"])
        freq += " %s %s" % (g.mid, (radio.get("bandwidth") or "").capitalize())
        if radio.get("ctcss_tx") and radio["ctcss_tx"] != "off":
            freq += " %s TX tone %s Hz" % (g.mid, radio["ctcss_tx"])
    scr.put(row, left, freq, CYAN, BG, width)
    row += 1
    col = _chip(scr, row, left, "LOCK", sel.get("locked"), AMBER, AMBERBG)
    col = _chip(scr, row, col, "EXCL", sel.get("hard_locked"), RED, REDBG)
    col = _chip(scr, row, col, "FOLLOW", e.get("follow", {}).get("active"), MINT, GREENBG)
    _chip(scr, row, col, "CALL", e.get("call", {}).get("ringing") or e.get("call", {}).get("in_call"), MINT, GREENBG)
    row += 2
    # the S-meter: fifteen segments, S1-S4 green, S5-S9 yellow, over S9 red
    rssi = radio.get("rssi", -1) if radio.get("cos_open") and not away else -1
    lvl = sm_level(radio, rssi)
    seg = 2 if width >= 5 + SM_SEGS * 2 + 12 else 1
    col = scr.put(row, left, "RX S ", MUTED, BG)
    for i in range(SM_SEGS):
        on = lvl > i
        col = scr.put(row, col, (g.full if on else g.light) * seg, (GREEN if i < 4 else AMBER if i < 9 else RED) if on else DIM, BG)
    scr.put(row, col + 1, sm_label(rssi, lvl, g.dash, g.mid), TEXT if lvl >= 0 else MUTED, BG, width - (col + 1 - left))
    row += 1
    # the audio meter: the average on a scale from -60 to 0 dBFS, the highest peak as a white mark
    read = aud_db(aud["rms"], g.minus) if aud["live"] else g.dash
    bar = max(8, width - 5 - 1 - 9)
    col = scr.put(row, left, "dBFS ", MUTED, BG)
    lit = js_round(max(0.0, min(1.0, (aud["rms"] + 60) / 60.0)) * bar) if aud["live"] else 0
    peak = min(bar - 1, int(max(0.0, (aud["peak"] + 60) / 60.0) * bar)) if aud["live"] else -1
    for i in range(bar):
        if i == peak:
            scr.put(row, col + i, g.full, WHITE, BG)
        else:
            scr.put(row, col + i, g.full if i < lit else g.light, (RED if aud["clip"] else AMBER) if i < lit else DIM, BG)
    scr.put(row, col + bar + 1, read, TEXT if aud["live"] else MUTED, BG, 9)
    row += 1
    col = scr.put(row, left, aud["side"] + " ", TEXT, BG)
    col = scr.put(row, col, aud["word"], MUTED, BG)
    if aud["clip"]:
        scr.put(row, col + 1, " clipping ", RED, REDBG)
    row += 1
    # the spectrum: 0 to half the sample rate, each column the strongest of the bands that fall on it
    plot = top + height - row - 1
    if plot >= 2:
        _spectrum(scr, row, left, plot, width, aud)
        _axis(scr, row + plot, left, width, aud["top"])


def _spectrum(scr, top, left, height, width, aud):
    g, bands = scr.g, aud["bands"]
    scr.fill(top, left, height, width, " ", TEXT, BG)
    for db in (-30, -60):                                           # the two lines of the page's plot
        row = top + min(height - 1, int(db / AUD_LOW * height))
        scr.put(row, left, g.mid * (width - 4), DIM, BG)
        scr.put(row, left + width - 3, "%s%d" % (g.minus, -db), DIM, BG)
    if not bands:
        word = aud["word"] or "no data"
        scr.put(top + height // 2, left + max(0, (width - len(word)) // 2), word, MUTED, BG)
        return
    n, plot = len(bands), width - 4
    for x in range(plot):
        lo, hi = x * n // plot, max(x * n // plot + 1, (x + 1) * n // plot)
        v = max(bands[i] if i >= aud["first"] else 0.0 for i in range(lo, min(n, hi)))
        cells = v * height                                          # so many cells high; the top one in three steps
        whole, part = int(cells), cells - int(cells)
        for k in range(whole):
            scr.put(top + height - 1 - k, left + x, g.full, AMBER, BG)
        if whole < height and part >= 1 / 3:
            scr.put(top + height - 1 - whole, left + x, g.half if part >= 2 / 3 else g.light, AMBER, BG)


def _axis(scr, row, left, width, top_hz):
    khz, plot = top_hz / 1000.0, width - 4
    step = next((s for s in (1, 2, 5, 10, 20) if khz / s <= 10), 50)
    scr.put(row, left, "", DIM, BG, width)
    marks, f = [(0.3, "300")], step
    while f < khz:
        marks.append((f, "%dk" % f))
        f += step
    last = -1
    for at, text in marks:
        col = int(at / khz * plot)
        if col > last and col + len(text) <= plot:
            scr.put(row, left + col, text, DIM, BG)
            last = col + len(text)
    scr.put(row, left + width - 3, "kHz", DIM, BG)


def _buttons(scr, top, left, height, width, ui):
    """The owner's Buttons with the one the cursor keys are on, and under them what that one goes to."""
    g, view = scr.g, ui.get("buttons")
    scr.fill(top, left, height, width, " ", TEXT, BG)
    if ui.get("keys") == "off":
        why = "The keys are off: %s." % ui["keys_why"] if ui.get("keys_why") else "The keys are off."
        for i, part in enumerate(hs.wrap(why + " The Buttons and the keys below work at this unit's own screen, while it shows the "
                                         "dashboard on a monitor.", width)[:height]):
            scr.put(top + i, left, part, MUTED, BG)
        return
    if view is None:
        scr.put(top, left, ui.get("buttons_say") or "Reading the buttons...", MUTED, BG, width)
        return
    if not view:
        for i, part in enumerate(hs.wrap("No buttons yet. They are made in the Buttons tab of the dashboard.", width)[:height]):
            scr.put(top + i, left, part, MUTED, BG)
        return
    focus = max(0, min(len(view) - 1, ui.get("focus", 0)))
    detail = 2 if height >= 4 else 1 if height >= 2 else 0
    rows, line, used = [], [], 0
    for i, b in enumerate(view):                                    # flowed into lines, in their own order
        chip = "[%s]" % g.clean(b["title"])[:max(4, width - 4)]
        need = len(chip) + (1 if line else 0)
        if line and used + need > width - 2:
            rows.append(line)
            line, used, need = [], 0, len(chip)
        line.append((i, chip))
        used += need
    rows.append(line)
    room = max(1, height - detail)
    at = next(n for n, r in enumerate(rows) if any(i == focus for i, _ in r))
    first = max(0, min(at - room // 2, len(rows) - room))
    for n, r in enumerate(rows[first:first + room]):
        col = left + 1
        for i, chip in r:
            b = view[i]
            if i == focus:
                fg, bg = (BG, AMBER) if not b["why"] else (BG, MUTED)
                scr.put(top + n, col - 1, g.right, AMBER, BG)
            elif b["why"] or b["suppressed"]:
                fg, bg = DIM, BG
            else:
                fg, bg = (AMBER, BG) if b["current"] else (TEXT, PANEL)
            col = scr.put(top + n, col, chip, fg, bg) + 1
    if first > 0:
        scr.put(top, left + width - 1, g.up, MUTED, BG)
    if first + room < len(rows):
        scr.put(top + room - 1, left + width - 1, g.down, MUTED, BG)
    b = view[focus]
    if detail:
        scr.put(top + height - detail, left, g.clean("%s %s %s" % (b["title"], g.right, b["to"])), CYAN, BG, width)
    if detail > 1:
        say, fg = ("selected now", AMBER) if b["current"] else ("Space selects it", MUTED)
        if b["why"]:
            say, fg = b["why"] + ".", RED
        elif b["suppressed"]:
            say, fg = "another link is locked: Space asks all the same", MUTED
        scr.put(top + height - 1, left, g.clean(say), fg, BG, width)


def link_lines(st, link, g, width, muted):
    """One link of the Links panel as lines of (text, foreground) pieces: slot, network and label, up or down, home; and
    for a network that monitors, its talkgroups (home, selected, muted)."""
    sel = st["engine"]["selected"]
    cur = sel.get("target") if link["slot"] == sel.get("slot") else None
    locked = bool(sel.get("locked") or sel.get("hard_locked"))
    quiet = locked and link["slot"] != sel.get("slot")
    active = link["slot"] == sel.get("slot")
    is_dstar = link.get("network") == "dstar"
    mods = [(m["letter"], m["code"]) for m in link.get("modules", [])] or None
    home = "Module %s %s %s" % (dstar_letter(link.get("default_tg"), mods), g.mid, link.get("default_tg")) if is_dstar else "%s" % link.get("default_tg", 0)
    slot = "%2s" % (link["slot"] if link["slot"] >= 0 else "-")
    first = [(slot + " ", (BG, AMBER) if active else (DIM if quiet else MUTED, BG)), (" ", (TEXT, BG)),
             (g.clean(link.get("network", "")), (DIM if quiet else TEXT, BG))]
    if link.get("label"):
        first.append((" %s %s" % (g.mid, g.clean(link["label"])), (DIM if quiet else CYAN, BG)))
    up = link.get("connected")
    tail = [("%s %s" % (g.dot if up else g.mid, "up" if up else "down"), (DIM if quiet else MINT if up else RED, BG)),
            ("  home %s" % home, (DIM if quiet else MUTED, BG))]
    lines = [(first, tail)]
    if link.get("network") in MONITORED:
        tgs = []
        if link.get("default_tg"):
            tgs.append(link["default_tg"])
        for t in link.get("monitor", []):
            if t not in tgs:
                tgs.append(t)
        chips = [("    monitor ", (DIM if quiet else MUTED, BG))]
        used = 12
        for n, t in enumerate(tgs):
            text = ("[%s]" if t == cur else "%s") % t
            is_muted = (link["slot"], t) in muted
            if used + len(text) + 1 > width - 6 and n < len(tgs) - 1:
                chips.append(("+%d" % (len(tgs) - n), (MUTED, BG)))
                break
            fg = DIM if quiet else RED if is_muted else AMBER if t == cur else MINT if t == link.get("default_tg") else TEXT
            chips.append((("x" if is_muted else "") + text + " ", (fg, REDBG if is_muted and not quiet else BG)))
            used += len(text) + 1 + (1 if is_muted else 0)
        if not tgs:
            chips.append((g.dash, (MUTED, BG)))
        if link.get("network") == "allstar":
            chips.append((" single node", (MUTED, BG)))
        lines.append((chips, []))
    return lines


def _links(scr, top, left, height, width, st, expanded):
    scr.fill(top, left, height, width, " ", TEXT, BG)
    links, cur = st.get("links", []), st["engine"]["selected"].get("slot")
    shown = links if expanded else [x for x in links if x["slot"] == cur]
    if not shown:
        shown = links                                               # nothing active: all of them
    muted = {(x.get("slot"), x.get("target")) for x in st.get("muted", [])}
    row, n = top, 0
    for n, link in enumerate(shown):
        lines = link_lines(st, link, scr.g, width, muted)
        if row + len(lines) > top + height - (1 if n < len(shown) - 1 else 0) and n > 0:
            scr.put(top + height - 1, left, "+%d more: Enter shows the active link only" % (len(shown) - n), MUTED, BG, width)
            return
        for head, tail in lines:
            if row >= top + height:
                return
            if tail and sum(len(t) for t, _ in tail) + 16 > width:     # narrow: up or down counts for more than home
                tail = tail[:1]
            size = sum(len(t) for t, _ in tail)
            room, col = width - (size + 1 if tail else 0), left     # the name is cut, not what says whether the link is up
            for text, (fg, bg) in head:
                col = scr.put(row, col, text[:max(0, left + room - col)], fg, bg)
            col = left + width - size
            for text, (fg, bg) in tail:
                col = scr.put(row, col, text, fg, bg)
            row += 1
    if not links:
        scr.put(top, left, "No links.", MUTED, BG)


def links_need(st, expanded, width, g):
    """The lines the Links panel would like."""
    links, cur = st.get("links", []), st["engine"]["selected"].get("slot")
    shown = links if expanded else [x for x in links if x["slot"] == cur] or links
    return max(1, sum(2 if x.get("network") in MONITORED else 1 for x in shown))


def _activity(scr, top, left, height, width, lines):
    scr.fill(top, left, height, width, " ", TEXT, BG)
    if not lines:
        scr.put(top, left, "Nothing happened yet.", MUTED, BG)
    for n, (when, kind, text) in enumerate(lines[:height]):
        col = scr.put(top + n, left, when + " ", MUTED, BG)
        col = scr.put(top + n, col, "%-7s " % kind[:7], EVENT_FG.get(kind, MUTED), BG)
        scr.put(top + n, col, scr.g.clean(text), TEXT, BG, max(0, left + width - col))


def _help(scr, row, rows, ui):
    """The keys, at the foot. While the keys are off, the ones that work the hotspot are dim: they do nothing then."""
    on, col, line = ui.get("keys") == "on", 1, 0
    for key, word, works in KEYS:
        key = key.replace("←", scr.g.left).replace("→", scr.g.right)
        need = len(key) + 1 + len(word) + 2
        if col + need > scr.cols - 1 and col > 1:
            line += 1
            col = 1
            if line >= rows:
                return
        lit = on or not works
        col = scr.put(row + line, col, key, AMBER if lit else BRONZE, BG)
        col = scr.put(row + line, col + 1, word, TEXT if lit else MUTED, BG) + 2


def help_rows(cols):
    need = sum(len(k) + 1 + len(w) + 2 for k, w, _ in KEYS)
    return 1 if need <= cols - 2 else 2


HEAD_NAME = 14                  # cells the unit's name has in the head before the operator gives way ("smartspot-a1b2")


def _head_name(name, room):
    """The unit's name in so many cells: whole, or cut with two dots at the end; "" when there is hardly any room."""
    return name if len(name) <= room else name[:room - 2] + ".." if room >= 6 else ""


def live(scr, m):
    """m: {"name": the unit's own name (its hostname; "" when it is not known), "state": the read model's state, "hello", "talker", "away": it does not answer just now, "aud": Audio.view(),
    "activity": [(when, kind, text)] newest first, "ui": {"keys": "on" (the keys work the hotspot), "wait" (they are
    on, and the hotspot program is being connected to) or "off", "keys_why": why they are off, "buttons", "buttons_say",
    "focus", "expanded", "note": (text, kind) or None, "clock"}}."""
    g, st, ui, rows, cols = scr.g, m["state"], m["ui"], scr.rows, scr.cols
    hello = m.get("hello") or {}
    node = st.get("node") or hello.get("node") or {}
    # the head: which unit, whose hotspot, whether it answers, the time, and whether the keys are on. The name has what the rest leaves
    col = wordmark(scr, 0, 1)
    name, call = g.clean(m.get("name") or ""), g.clean(node.get("callsign") or g.dash)
    oper = " %s %s" % (g.mid, g.clean(node["operator"])) if node.get("operator") else ""
    word = " not available %s retrying " % g.dash if m.get("away") else g.dot + " connected"
    say, fg = {"on": ("keys on", MINT), "wait": ("keys: connecting", MUTED)}.get(ui.get("keys"), ("keys off", MUTED))
    tail = "%s   %s" % (say, ui.get("clock", ""))
    room = cols - 1 - col - 2 - 2 - len(call) - 3 - len(word) - 3 - max(len(tail), len("keys off   00:00:00"))
    if name and room - len(oper) < min(len(name), HEAD_NAME):
        oper = ""
    name = _head_name(name, room - len(oper))
    if name:
        col = scr.put(0, col + 2, name, AMBER, BG)
    col = scr.put(0, col + 2, call, TEXT, BG)
    col = scr.put(0, col, oper, MUTED, BG)
    col = scr.put(0, col + 3, word, RED if m.get("away") else MINT, REDBG if m.get("away") else BG)
    if col + 2 + len(tail) < cols:
        scr.put(0, cols - 1 - len(tail), say, fg, BG)
        scr.put(0, cols - 1 - len(ui.get("clock", "")), ui.get("clock", ""), MUTED, BG)
    foot = help_rows(cols)
    body, top = rows - 1 - foot - 1, 1
    left_w = max(38, min(64, cols * 46 // 100)) if cols >= 80 else cols // 2
    right_w = cols - left_w
    # left: the meters, and the Buttons under them
    spec = max(2, min(8, body - 12 - 6))                            # lines of the spectrum; nine lines above it, its scale under it
    now_h = min(body, 12 + spec)
    btn_h = body - now_h
    if btn_h < 4:                                                   # a small screen: the meters give way
        now_h, btn_h = max(9, body - 4), min(4, body - max(9, body - 4))
    a, b, h, w = scr.box(top, 0, now_h, left_w, "Now")
    _now(scr, a, b + 1, h, w - 2, st, m.get("talker"), m["aud"], m.get("away"))
    if btn_h >= 3:
        a, b, h, w = scr.box(top + now_h, 0, btn_h, left_w, "Buttons")
        _buttons(scr, a, b + 1, h, w - 2, ui)
    # right: all links, and what happened
    expanded = ui.get("expanded", True)
    n = len(st.get("links", []))
    want = links_need(st, expanded, right_w - 4, g)
    link_h = max(3, min(want, body - 2 - 5)) + 2
    act_h = body - link_h
    if act_h < 4:
        link_h, act_h = body, 0
    a, b, h, w = scr.box(top, left_w, link_h, right_w, "Links %s %s" % (g.mid, "all %d" % n if expanded else "the active one of %d" % n))
    _links(scr, a, b + 1, h, w - 2, st, expanded)
    if act_h:
        a, b, h, w = scr.box(top + link_h, left_w, act_h, right_w, "Activity")
        _activity(scr, a, b + 1, h, w - 2, m.get("activity") or [])
    _help(scr, rows - 1 - foot, foot, ui)
    note = ui.get("note")
    if note:
        scr.put(rows - 1, 1, g.clean(note[0]), {"ok": MINT, "err": RED}.get(note[1], MUTED), BG, cols - 2)
