# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The dashboard behind the setup pages: /dashboard/ on the unit's normal network.

smartspotd has a control port ([control] in its configuration, docs/API.md in
the SmartSPOT source): one TCP port that serves a WebSocket with the hotspot's
status and its controls. That port has no sign-in of its own for looking and
for the everyday controls, so in the image it listens on the unit's own
loopback address only, and nothing passes it on as it is.

What is here are the two ways to it from a browser (portal.py):

  to look, for anybody on the unit's normal network (no sign-in): class Feed.
      ONE connection of this unit's own to the control port, however many
      people look, open only while somebody does. On it the unit sends the
      WebSocket handshake written here and two fixed words: an answer to the
      hotspot program's heartbeat (FEED_PONG) and, every METER_ASK seconds
      while somebody looks at the audio meter, that it should say how loud it
      is (FEED_METER); nothing else, ever, and nothing a browser sent. What
      the hotspot program says there is not passed on: a few named fields of
      it are copied into a small read model (project_state, project_event,
      project_meter; every other field, every other kind of message is
      dropped), and that is what /dashboard/monitor and /dashboard/meter
      give out, as an answer to a GET. There is no way from that answer back
      to the port, and no sound on this way: who wants to listen signs in.

  to work it, for somebody who has signed in with this unit's setup code:

  the dashboard's files   its page, scripts and style sheets, read from where
      the image (or a software update: update.py) has put them and given out
      as they are (to a guest too: they are the Monitor's page); no request
      for them goes to the hotspot program.
  its WebSocket (/dashboard/ws) checked like a form of the setup pages (this
      unit's name, the browser's Origin, the session), and then: a connection
      of this unit's own to the control port, with a handshake written here
      (nothing the browser sent goes into it but the key the WebSocket
      protocol needs), and the bytes of the two connections passed on to one
      another for as long as the session lasts.

Nothing is logged in to the hotspot program here: what needs its own login
(its configuration, restart, reboot) still needs it, typed in the dashboard.

This is not a general proxy and passes on no other request.
"""
import base64
import collections
import hashlib
import ipaddress
import json
import math
import os
import re
import select
import socket
import threading
import time

from . import nodeconf
from .store import read_text

WEB_ROOT = "/usr/local/share/smartspotd/web"
FILES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
}
# Other scripts and style sheets beside them: a software update (update.py) can bring a page that has more of them than this list
MORE = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}(\.js|\.css)")
MAX_FILE = 1 << 20
KEY = re.compile(r"[A-Za-z0-9+/]{22}==")       # a Sec-WebSocket-Key: 16 bytes, base64
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONNECT_WAIT = 3.0      # s for the control port to take the connection and answer the handshake
SEND_WAIT = 10.0        # s one side may take to accept what the other sent, before both are closed
LOOK = 1.0              # s between two looks at whether the session still counts

NOT_READY = {
    "busy": "The unit is busy. Try again in a moment.",
    "callsign": "This hotspot has no callsign yet. Give it one on the setup page: the hotspot program starts then.",
    "activating": "The hotspot program is starting.",
    "failed": "The hotspot program did not start, or stopped with an error. The setup page works without it; its "
              "configuration is in /etc/smartspotd/smartspotd.conf on the unit.",
    "stopped": "The hotspot program does not run.",
    "off": "The hotspot program runs, but its control port is switched off, or not on the unit's own loopback address "
           "([control] enabled and bind in /etc/smartspotd/smartspotd.conf). The dashboard needs it.",
    "silent": "The hotspot program runs, but its control port does not answer (yet).",
    "files": "The dashboard's files are not on this unit.",
}


def backend_of(text):
    """("127.0.0.1", port) from what the controller says the control port is; None when that is no
    address of the unit's own loopback."""
    m = re.fullmatch(r"([0-9]{1,3}(?:\.[0-9]{1,3}){3}):([0-9]{1,5})", text or "")
    if not m:
        return None
    try:
        host = ipaddress.ip_address(m.group(1))
    except ValueError:
        return None
    port = int(m.group(2))
    return (str(host), port) if host.is_loopback and 0 < port < 65536 else None


def accept_of(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def at_once(sock):
    """What is passed on is small and goes when it is there: TCP is not to wait for more of it."""
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def connect(backend, key):
    """A WebSocket of this unit's own to the control port. Returns (the socket, what came after
    the handshake's answer already). OSError when it does not answer as the control port does."""
    up = socket.create_connection(backend, CONNECT_WAIT)
    try:
        at_once(up)
        up.settimeout(CONNECT_WAIT)
        up.sendall(("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (backend[0], backend[1], key)).encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            if len(head) > 2048:
                raise OSError("the control port's answer is not a handshake")
            chunk = up.recv(2048)
            if not chunk:
                raise OSError("the control port closed the connection")
            head += chunk
        head, _, early = head.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        got = ""
        for line in lines[1:]:
            k, _, v = line.partition(b":")
            if k.strip().lower() == b"sec-websocket-accept":
                got = v.strip().decode("latin-1")
        if not lines[0].startswith(b"HTTP/1.1 101") or got != accept_of(key):
            raise OSError("the control port did not accept the WebSocket")
        return up, early
    except OSError:
        up.close()
        raise


def answers(backend):
    """Does the control port answer a WebSocket handshake right now?"""
    try:
        up, _ = connect(backend, "c21hcnRzcG90LXNldHVwLQ==")
    except OSError:
        return False
    up.close()
    return True


def state(status):
    """(the control port to use or None, the word in NOT_READY that says why not) from the
    controller's status and a look at the port itself. A callsign or a network alone is not "ready"."""
    if not isinstance(status, dict):
        return None, "busy"
    if not status.get("callsign"):
        return None, "callsign"
    hot = status.get("hotspot")
    if hot != "active":
        return None, hot if hot in ("activating", "failed") else "stopped"
    backend = backend_of(status.get("dashboard"))
    if backend is None:
        return None, "off"
    if not answers(backend):
        return None, "silent"
    return backend, ""


def asset(env, name, files=FILES):      # pylint: disable=dangerous-default-value
    """(bytes, content type) of one of the dashboard's files, or of another page's (apppage.FILES); None when it is not there or
    not one of them. Beside the dashboard's own list, a script or a style sheet whose name matches MORE is one of them too: a
    software update can bring a page that has more of them than this list."""
    if files is FILES:
        more = MORE.fullmatch(name)
        if name not in FILES and not more:
            return None
        file, kind = FILES.get(name) or (name, FILES["app.js" if more.group(1) == ".js" else "style.css"][1])
        path = env.p(WEB_ROOT + "/" + file)
    else:
        if name not in files:
            return None
        path = env.p(WEB_ROOT + "/" + files[name][0])
        kind = files[name][1]
    try:
        if os.path.islink(path) or os.path.getsize(path) > MAX_FILE:
            return None
        with open(path, "rb") as f:
            return f.read(MAX_FILE), kind
    except OSError:
        return None


def csp(authority):
    """The dashboard page's policy: its own script and style sheet, its own WebSocket, and nothing of any
    other machine (its address lookup goes through the unit: lookup.py)."""
    return ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self' ws://%s wss://%s; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'" % (authority, authority))


def relay(down, up, alive):
    """Pass the bytes of the two connections on to one another until one side ends, something
    does not get through within SEND_WAIT, or alive() says the session does not count any more."""
    for s in (down, up):
        s.settimeout(SEND_WAIT)
    while True:
        try:
            ready, _, _ = select.select([down, up], [], [], LOOK)
        except (OSError, ValueError):
            return
        if not alive():
            return
        for s in ready:
            try:
                data = s.recv(16384)
                if not data:
                    return
                (up if s is down else down).sendall(data)
            except OSError:
                return


# ---- the Monitor for who is not signed in: a read model, not a connection ---------------------------

FEED_KEY = base64.b64encode(b"smartspot-guest-").decode("ascii")   # the handshake's key: fixed, the unit's own
FEED_PONG = b"\x8a\x80\x00\x00\x00\x00"     # the answer to the hotspot program's heartbeat: an empty WebSocket pong
FEED_FRAME = 256 * 1024     # the largest message taken from the hotspot program (its state is 40 KiB at most)
FEED_EVENTS = 50            # the last so many things that happened are kept for who looks
FEED_IDLE = 30.0            # s without anybody looking: the connection is closed
FEED_QUIET = 100.0          # s without a byte from the hotspot program (its heartbeat is every 30 s): connect again
FEED_RETRY = 1.0            # s between two tries
FEED_CHECK = 3.0            # s between two looks at whether the dashboard may still be shown, while connected
FEED_BYTES = 128 * 1024     # more than the read model can be
FEED_METER = b'\x81\x8f\x00\x00\x00\x00{"cmd":"meter"}'    # src/control.c: say how loud it is, twenty times a second for five seconds
METER_LOOK = 4.0            # s one look at the audio meter counts for
METER_ASK = 2.0             # s between two FEED_METER
METER_EVERY = 0.23          # s at least between two readings for guests: of what the hotspot program says meanwhile (every 0.05) one is made, so every 0.25
METER_NEXT = 0.27           # s after a reading the next one is there; a page that asks then shows it at once, and asks once for each
METER_SOON, METER_IDLE = 0.06, 0.35     # s till a page asks again: when the next one is late; when there is none
METER_OLD = 1.5             # s after which a reading is not given out any more
METER_IN, METER_BANDS = 64, 32      # bands in what the hotspot program says, and for guests
METER_STEP, METER_FLOOR = 3, -120   # dB
STATES = ("idle", "rx", "tx", "announce", "parrot", "test")
GUEST_WHY = {"activating": "The hotspot program is starting.", "callsign": "This hotspot is not set up yet.",
             "busy": "The unit is busy. Try again in a moment."}
GUEST_AWAY = "The hotspot program does not run, or is not ready yet."


def guest_why(why):
    """What somebody who is not signed in is told when there is nothing to show: no path, no setting."""
    return GUEST_WHY.get(why, GUEST_AWAY)


def _text(v, n):
    return "".join(c for c in v if c.isprintable())[:n] if isinstance(v, str) else ""


def _num(v, lo=0, hi=1 << 32, default=0):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default


def _real(v, lo, hi, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else default


def _dict(v):
    return v if isinstance(v, dict) else {}


def _list(v, n):
    return [x for x in v[:n] if isinstance(x, dict)] if isinstance(v, list) else []


def _talker(t):
    if not isinstance(t, dict) or t.get("active") is not True:
        return None
    out = {"active": True, "slot": _num(t.get("slot"), -1, 9, -1), "network": _text(t.get("network"), 16),
           "callsign": _text(t.get("callsign"), 32), "name": _text(t.get("name"), 32)}
    if _num(t.get("target")):       # what the over is for; the hotspot program leaves it out when it does not know
        out["target"] = t["target"]
    if _num(t.get("dmr_id")):       # BrandMeister: who it is by number, and what it said it is (a DMR Talker Alias)
        out["dmr_id"] = t["dmr_id"]
    if _text(t.get("alias"), 32):
        out["alias"] = _text(t["alias"], 32)
    return out


def _carrier(is_open, rssi):
    """The two that say what the receiver has: no level without a carrier, whatever was said."""
    return {"cos_open": is_open is True, "rssi": _num(rssi, -1, 255, -1) if is_open is True else -1}


def _link(x):
    out = {"slot": _num(x.get("slot"), -1, 9, -1), "network": _text(x.get("network"), 16), "label": _text(x.get("label"), 64),
           "connected": x.get("connected") is True, "default_tg": _num(x.get("default_tg")), "active_tg": _num(x.get("active_tg")),
           "monitor": [t for t in x["monitor"][:64] if _num(t, 1, 1 << 32, 0)] if isinstance(x.get("monitor"), list) else []}
    modules = [{"letter": _text(m.get("letter"), 1), "code": _num(m.get("code"), 0, 99)} for m in _list(x.get("modules"), 26)]
    if modules:
        out["modules"] = modules
    return out


def _station(s):
    """What a station that is heard here says of itself under its voice ([subaudio] input): with a place only when it is one."""
    out = {"decode": s.get("decode") is True, "call": _text(s.get("call"), 9), "radio": _text(s.get("radio"), 32),
           "type": _num(s.get("type"), 0, 255), "firmware": _text(s.get("firmware"), 8), "power_w": _real(s.get("power_w"), 0, 630),
           "frames": _num(s.get("frames")), "level_db": _real(s.get("level_db"), -120, 0), "total_frames": _num(s.get("total_frames"))}
    at = _dict(s.get("position"))
    lat, lon = _real(at.get("lat"), -90, 90, None), _real(at.get("lon"), -180, 180, None)
    if lat is not None and lon is not None:
        out["position"] = {"lat": lat, "lon": lon, "ambiguity": _num(at.get("ambiguity"), 0, 4), "heard": _num(at.get("heard"), 0, 1 << 53)}
    return out


def project_state(m):
    """The hotspot program's state as a guest gets it: these fields, of these kinds, and no other.
    None when it is no state. (Not in it: the audio and DTMF settings, the RX tone, a link's host name and
    priority, and whatever else the hotspot program may say there one day.)"""
    if not isinstance(m, dict):
        return None
    node, radio, eng = _dict(m.get("node")), _dict(m.get("radio")), _dict(m.get("engine"))
    sel, follow, call = _dict(eng.get("selected")), _dict(eng.get("follow")), _dict(eng.get("call"))
    out = {
        "ts": _num(m.get("ts"), 0, 1 << 53),
        "node": {"callsign": _text(node.get("callsign"), 32), "operator": _text(node.get("operator"), 32)},
        "radio": {"freq_hz": _num(radio.get("freq_hz")), "freq_tx_hz": _num(radio.get("freq_tx_hz")),
                  "bandwidth": _text(radio.get("bandwidth"), 8),
                  "ctcss_tx": _text(radio.get("ctcss_tx"), 8), **_carrier(radio.get("cos_open"), radio.get("rssi")),
                  "smeter_notenna2": radio.get("smeter_notenna2") is not False,
                  "smeter_rssi_lo": _num(radio.get("smeter_rssi_lo"), 0, 255, 79),
                  "smeter_rssi_hi": _num(radio.get("smeter_rssi_hi"), 0, 255, 100)},
        "engine": {"state": eng.get("state") if eng.get("state") in STATES else "idle", "rx_link": _num(eng.get("rx_link"), -1, 99, -1),
                   "selected": {"slot": _num(sel.get("slot"), -1, 9, -1), "network": _text(sel.get("network"), 16),
                                "target": _num(sel.get("target")), "label": _text(sel.get("label"), 64),
                                "locked": sel.get("locked") is True, "hard_locked": sel.get("hard_locked") is True},
                   "follow": {"active": follow.get("active") is True},
                   "call": {"ringing": call.get("ringing") is True, "in_call": call.get("in_call") is True}},
        "links": [_link(x) for x in _list(m.get("links"), 16)],
        "muted": [{"slot": _num(x.get("slot"), -1, 9, -1), "target": _num(x.get("target"))} for x in _list(m.get("muted"), 64)],
        "talker": _talker(m.get("talker")),
    }
    if isinstance(m.get("station"), dict):      # an older hotspot program has none
        out["station"] = _station(m["station"])
    return out


def project_hello(m):
    node = _dict(m.get("node"))
    return {"fw": _text(m.get("fw"), 32), "proto": _num(m.get("proto"), 0, 999),
            "node": {"callsign": _text(node.get("callsign"), 32), "operator": _text(node.get("operator"), 32)}}


# What happened, as the Monitor's activity list shows it: the kinds that are kept, and of each the fields.
# Not kept: "config" (a setting and its value), "log", "announce" (what was spoken: it can be the unit's
# address), answers to commands, and any kind that is not named here.
_SLOT, _NET, _TG = ("slot", "slot"), ("network", 16), ("target", "num")
_FOR = ("target", "known")      # of an over: left out when the hotspot program does not know it
EVENTS = {
    # dmr_id, alias: who talks on BrandMeister (its DMR id, its DMR Talker Alias); update: more of who the same over is
    "talker": (_SLOT, _NET, _FOR, ("callsign", 32), ("name", 32), ("dmr_id", "known"), ("alias", "known_text"),
               ("update", "known_flag"), ("active", "flag")),
    "select": (_SLOT, _NET, _TG, ("label", 64), ("locked", "flag"), ("source", 16)),
    "follow": (_SLOT, _NET, _TG, ("callsign", 32)),
    "revert": (_SLOT, _NET, _TG),
    "over": (("dir", 8), _SLOT, _NET, _FOR, ("seconds", "time")),
    "link": (_SLOT, _NET, ("label", 64), ("connected", "flag")),
    "lock": (("kind", 8), ("on", "flag"), _SLOT, _TG),
    "call": (("event", 16), _NET, ("caller", 32)),
}


def project_event(m):
    """One thing that happened, as a guest gets it; None for every message that is not one of EVENTS."""
    if not isinstance(m, dict) or not isinstance(m.get("type"), str) or m["type"] not in EVENTS:
        return None
    out = {"type": m["type"], "ts": _num(m.get("ts"), 0, 1 << 53)}
    for name, kind in EVENTS[m["type"]]:
        v = m.get(name)
        if kind == "slot":
            out[name] = _num(v, -1, 9, -1)
        elif kind == "num":
            out[name] = _num(v)
        elif kind == "known":
            if _num(v):
                out[name] = v
        elif kind == "flag":
            out[name] = v is True
        elif kind == "known_flag":      # left out when it is not so
            if v is True:
                out[name] = True
        elif kind == "known_text":      # left out when there is none
            if _text(v, 32):
                out[name] = _text(v, 32)
        elif kind == "time":
            out[name] = round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 86400 else 0.0
        else:
            out[name] = _text(v, kind)
    return out


def _frame(buf):
    """(opcode, is it whole, payload, the rest) of the first WebSocket frame in buf as a server sends
    it; None when it is not all there yet. ValueError for one that is masked or larger than FEED_FRAME."""
    if len(buf) < 2:
        return None
    n, off = buf[1] & 0x7F, 2
    if buf[1] & 0x80:
        raise ValueError("a masked frame from the control port")
    if n == 126:
        if len(buf) < 4:
            return None
        n, off = int.from_bytes(buf[2:4], "big"), 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n, off = int.from_bytes(buf[2:10], "big"), 10
    if n > FEED_FRAME:
        raise ValueError("a frame larger than is taken")
    if len(buf) < off + n:
        return None
    return buf[0] & 0x0F, bool(buf[0] & 0x80), buf[off:off + n], buf[off + n:]


def _level(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and METER_FLOOR <= v <= 0        # not a number: no


def _power(levels, n):
    """The powers that these levels (dB) stand for, all of them together over n, in dB."""
    p = sum(10 ** (x / 10) for x in levels if x > METER_FLOOR) / n
    return 10 * math.log10(p) if p > 0 else METER_FLOOR


def _meter_side(parts):
    """One side (what comes in, or what goes out) of readings that follow on one another, as one."""
    now = parts[-1].get("state") if parts else None
    if now != "ok":                 # what is over is not shown any more
        return {"state": "idle" if now == "idle" else "none"}
    good = [p for p in parts if p.get("state") == "ok" and _level(p.get("peak_db")) and _level(p.get("rms_db")) and _num(p.get("clipped"), default=-1) >= 0
            and (p.get("bands") is None or isinstance(p["bands"], list) and len(p["bands"]) == METER_IN and all(map(_level, p["bands"])))]
    if not good:
        return {"state": "none"}
    bands, wide = [p["bands"] for p in good if p["bands"] is not None], METER_IN // METER_BANDS
    out = {"state": "ok", "peak": round(max(p["peak_db"] for p in good)), "rms": round(_power([p["rms_db"] for p in good], len(good))),
           "clip": any(p["clipped"] for p in good), "bands": None}
    if bands:                       # the power of two that lie side by side together, in steps
        out["bands"] = [max(METER_FLOOR, min(0, METER_STEP * round(_power([x for b in bands for x in b[i:i + wide]], len(bands)) / METER_STEP)))
                        for i in range(0, METER_IN, wide)]
    return out


def project_meter(said):
    """What guests see of the audio meter, made of one or more "meter" messages of the hotspot program that follow on
    one another: for what comes in and what goes out how loud it is, and a rough spectrum (METER_BANDS bands of the same
    width from 0 to half the sample rate, in steps of METER_STEP dB). No sample of the sound is in those messages, and no more of them than this comes out of here."""
    said = [m for m in said if isinstance(m, dict) and _num(m.get("rate"), 8000, 192000)]
    parts = {k: [_dict(m.get(k)) for m in said] for k in ("in", "out")}
    got = {"rate": said[-1]["rate"] if said else 16000, "in": _meter_side(parts["in"]), "out": _meter_side(parts["out"])}
    if got["in"]["state"] == "ok":
        got["in"]["carrier"] = parts["in"][-1].get("carrier") is True
    return got


class Feed:
    """The Monitor's read model, kept up to date from the control port for as long as somebody looks.

    look() is portal.Shared.look: (the control port on the unit's own loopback, "") or (None, why not).
    read() and meter() are all a request gets. Nothing a request holds comes in here."""

    def __init__(self, look):
        self.look, self.lock = look, threading.Lock()
        self.thread, self.asked, self.stopped = None, 0.0, False
        self.hello, self.state, self.why, self.blob = None, None, "busy", None
        self.events, self.seq, self.resync = collections.deque(maxlen=FEED_EVENTS), 0, False
        self.meter_asked, self.said = -METER_LOOK, []           # when a guest looked at the meter last; what was said since the last reading
        self.reading, self.reading_at, self.reading_no = None, 0.0, 0

    def _begin(self):
        self.asked = time.monotonic()
        if self.thread is None and not self.stopped:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def meter(self):
        """The last reading of the audio meter and how old it is (ms), as JSON; no reading when there is none of just now.
        Beside it what the read model says of this moment (it is asked for less often): the state, the carrier, its level."""
        with self.lock:
            self._begin()
            self.meter_asked = now = time.monotonic()
            old, got = now - self.reading_at, {"v": 1, "seq": self.reading_no, "in": None, "out": None}
            if self.reading is not None and old <= METER_OLD:
                got.update(self.reading, age=int(old * 1000))
            got["next"] = int(1000 * (max(METER_NEXT - old, METER_SOON) if old < 2 * METER_NEXT else METER_IDLE))
            if self.state is not None:
                radio = self.state["radio"]
                got["now"] = {"state": self.state["engine"]["state"], "cos_open": radio["cos_open"], "rssi": radio["rssi"]}
            return json.dumps(got, separators=(",", ":")).encode("utf-8")

    def read(self):
        """(200, the read model) or (503, why there is none), as JSON."""
        with self.lock:
            self._begin()
            if self.state is not None and self.blob is None:
                blob = json.dumps({"v": 1, "ok": True, "seq": self.seq, "hello": self.hello or project_hello({}),
                                   "state": self.state, "events": list(self.events)}, separators=(",", ":")).encode("utf-8")
                self.blob = blob if len(blob) <= FEED_BYTES else b""
            if self.state is None or not self.blob:
                return 503, json.dumps({"v": 1, "ok": False, "why": guest_why(self.why)}, separators=(",", ":")).encode("utf-8")
            return 200, self.blob

    def version(self):
        """Which version of the hotspot program runs, as it says itself; "" while there is no word of it."""
        with self.lock:
            self._begin()
            return self.hello["fw"] if self.hello and self.state is not None else ""

    def stop(self):
        with self.lock:
            self.stopped = True

    def _over(self):
        with self.lock:
            return self.stopped or time.monotonic() - self.asked > FEED_IDLE

    def _away(self, why):
        with self.lock:
            self.state, self.blob, self.why = None, None, why
            self.reading, self.said = None, []

    def _run(self):
        while True:
            with self.lock:
                if self.stopped or time.monotonic() - self.asked > FEED_IDLE:
                    self.thread, self.state, self.blob, self.why = None, None, None, "busy"
                    self.reading, self.said = None, []
                    return
            backend, why = self.look()
            if backend is None:
                self._away(why)
                time.sleep(FEED_RETRY)
                continue
            began = time.monotonic()
            try:
                up, early = connect(backend, FEED_KEY)
            except OSError:
                self._away("silent")
                time.sleep(FEED_RETRY)
                continue
            try:
                again = self._follow(up, early, backend)
            finally:
                up.close()
            if not again:
                self._away("silent")
            time.sleep(max(FEED_RETRY if not again else 0.0, 2.0 - (time.monotonic() - began)) if not self._over() else 0.0)

    def _follow(self, up, buf, backend):
        """Read what the control port says until it ends, or until the dashboard is not to be shown
        any more (no callsign, the hotspot program stopped, another control port). True when the
        state is to be read anew (the connection is made again for that: nothing is asked on it but
        how loud it is, FEED_METER)."""
        up.settimeout(0.25)
        last = checked = time.monotonic()
        told = last - METER_ASK
        while True:
            while True:
                try:
                    got = _frame(buf)
                except ValueError:
                    return False
                if got is None:
                    break
                op, whole, data, buf = got
                if op == 0x9:
                    try:
                        up.sendall(FEED_PONG)
                    except OSError:
                        return False
                elif op == 0x8 or (op in (0x0, 0x1) and not whole) or op == 0x0:
                    return False                # closed; or in pieces, which the control port never sends
                elif op == 0x1:
                    try:
                        m = json.loads(data.decode("utf-8"))
                    except ValueError:
                        continue
                    if self._apply(m):
                        return True
            now = time.monotonic()
            if self._over() or now - last > FEED_QUIET:
                return False
            if now - checked > FEED_CHECK:
                checked = now
                if self.look()[0] != backend:
                    return False
            if now - told >= METER_ASK and now - self.meter_asked < METER_LOOK:
                told = now
                try:
                    up.sendall(FEED_METER)
                except OSError:
                    return False
            try:
                chunk = up.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return False
            if not chunk:
                return False
            buf += chunk
            last = time.monotonic()

    def _apply(self, m):
        """Take one message into the read model. True when it says the locks or mutes changed: those
        are in the state only, which the control port sends when a connection opens."""
        if not isinstance(m, dict):
            return False
        kind = m.get("type")
        with self.lock:
            if kind == "hello":
                self.hello, self.blob = project_hello(m), None
                return False
            if kind == "state":
                self.state, self.blob, self.why = project_state(m), None, ""
                return False
            if kind == "meter":
                now = time.monotonic()
                self.said = self.said[-9:] + [m]
                if now - self.reading_at >= METER_EVERY:
                    self.reading, self.reading_at, self.reading_no, self.said = project_meter(self.said), now, self.reading_no + 1, []
                return False
            st = self.state
            if st is None:
                return False
            if kind == "tx":                # this one (and the state) says whether there is a carrier
                st["radio"].update(_carrier(m.get("cos_open"), st["radio"]["rssi"]))
                st["engine"]["state"] = m.get("state") if m.get("state") in STATES else "idle"
                st["engine"]["rx_link"] = _num(m.get("rx_link"), -1, 99, -1)
                self.blob = None
                return False
            if kind == "rssi":              # an answer of the radio module: it may be about one that is gone meanwhile
                st["radio"].update(_carrier(st["radio"]["cos_open"], m.get("rssi") if m.get("cos_open") is True else -1))
                self.blob = None
                return False
            e = project_event(m)
            if e is None:
                return False
            sel = st["engine"]["selected"]
            if kind in ("select", "follow", "revert"):
                sel.update(slot=e["slot"], network=e["network"], target=e["target"])
                if kind == "select":
                    sel.update(label=e["label"], locked=e["locked"])
                else:
                    st["engine"]["follow"]["active"] = kind == "follow"
            elif kind == "talker":
                st["talker"] = _talker(e)
            elif kind == "link":
                for link in st["links"]:
                    if link["slot"] == e["slot"]:
                        link["connected"] = e["connected"]
            elif kind == "call":
                st["engine"]["call"] = {"ringing": e["event"] == "ringing", "in_call": e["event"] == "answered"}
            self.seq += 1
            self.events.append(dict(e, seq=self.seq))
            self.blob = None
            return kind == "lock"


def control_setting(env):
    """"address:port" of smartspotd's control port when it is switched on, as its configuration has
    it (src/config.c: off by default, 127.0.0.1:9999 by default); "" when it is off. For the
    controller, which may read that file; the pages only get this word."""
    text = read_text(env.node_conf, 1 << 20)
    if (nodeconf.get_key(text, "control", "enabled") or "off").lower() not in ("on", "true", "yes", "1"):
        return ""
    bind = nodeconf.get_key(text, "control", "bind")
    return "127.0.0.1:9999" if bind is None else bind[:64]
