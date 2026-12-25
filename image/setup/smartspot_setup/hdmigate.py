# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""When the keyboard at the unit may work the hotspot from the screen on HDMI
(hdmi.py), and the one way a key there becomes something the hotspot program
is asked.

The keyboard at the unit's own screen is the owner's hand on the unit, as the
buttons of a radio are: its keys work without the setup code. That is all it
changes. A browser signs in as it did (portal.py); the picture is what anybody
on the unit's network gets without signing in (dash.Feed, the Monitor's read
model); and this program neither asks for the setup code nor is ever told it,
by anybody.

  hdmi.py says when the keys are on (Gate.open()) and when they are off
      (Gate.close()), and why it may say so (hdmi.Hdmi._keys_why()): on
      only while this program runs on one of the kernel's own consoles, that
      console is the one in front, a monitor is there, and what is shown is
      the dashboard, of now. Off at once when one of those ends: another
      console comes to the front, the monitor goes, the hotspot program stops
      answering, the program ends. The kernel gives what is typed to the
      console in front and to no other, and this program reads its own
      console and nothing else: a key that arrives was pressed at the unit.
  only while the keys are on, there is a connection to the hotspot program's
      control port for what they ask: the same connection the pages open for
      a signed-in browser (dash.connect(), to the unit's own loopback, a
      WebSocket with a handshake written here). Off, it does not exist, so a
      key cannot ask anything then. Nothing is asked when it is made, and
      when it goes, what was asked and not answered is forgotten: nothing is
      kept to be asked later.
  what can be sent on it is written down here and nowhere else: ACTIONS, one
      selection as a saved Button says it (select()), the answer to the
      hotspot program's heartbeat. A browser may send whatever its page
      does; this cannot: no transmitter keying, no test tone, no setting, no
      mute, no reconnect, no listening, no reboot or switching off, and
      nothing a key or a message could put together.

Gate is used from one thread (hdmi.py's loop). The one thing that can take
its time is a function that touches nothing of it: connect(), which that loop
runs in a thread of its own and hands the outcome back.
"""
import base64
import json
import socket

from . import dash

REPLY_WAIT = 4.0                # s the hotspot program has for its answer (the page's cmd(): 4000 ms)
RETRY = (1.0, 10.0)             # s till the connection is tried again: at first, at most
MAX_PENDING = 8
KEY = base64.b64encode(b"smartspot-hdmi--").decode("ascii")       # the handshake's key: fixed, the unit's own

# What a key can ask: name -> (what the foot of the screen calls it, the command, word for word).
ACTIONS = {
    "park": ("Park", {"cmd": "park"}),
    "lock": ("Lock", {"cmd": "lock"}),
    "exclusive": ("Exclusive", {"cmd": "lock", "kind": "hard"}),
    "speak_ip": ("Speak IP", {"cmd": "feature", "action": "speak_ip"}),
    "version": ("Version", {"cmd": "feature", "action": "announce_version"}),
    "monitors": ("Monitor list", {"cmd": "feature", "action": "announce_monitor_list"}),
    "refresh": ("Refresh", {"cmd": "get_state"}),
}
PONG_TEXT = {"type": "pong"}


def frame(obj):
    """One message as a WebSocket text frame of a client (masked, as the protocol wants it of one; with a key of
    zeros, as dash.FEED_METER: what is sent can be read as it is)."""
    data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    n = len(data)
    if n > 2048:
        raise ValueError("too long for one message of this screen")
    head = bytes([0x81, 0x80 | n]) if n < 126 else bytes([0x81, 0xFE]) + n.to_bytes(2, "big")
    return head + b"\x00\x00\x00\x00" + data


def connect(look):
    """A connection to the control port, for the keys at the unit: (socket, what came already) or None."""
    backend = look()[0]
    if backend is None:
        return None
    try:
        return dash.connect(backend, KEY)
    except OSError:
        return None


def links_of(state):
    """Of the hotspot program's state, what the Buttons need (view.button_now()): for every link its digit, which
    link it is and where it goes. None when it is no state."""
    if not isinstance(state, dict) or not isinstance(state.get("links"), list):
        return None
    out = []
    for x in state["links"][:32]:
        if not isinstance(x, dict):
            continue
        one = {"slot": dash._num(x.get("slot"), -1, 9, -1)}
        if isinstance(x.get("link"), str):                  # a hotspot program from before the Buttons says none
            one["link"], one["dest"] = x["link"][:64], x["dest"][:255] if isinstance(x.get("dest"), str) else ""
        out.append(one)
    return out


class Gate:
    def __init__(self):
        self.on = None                  # {"n", "since"} while hdmi.py says the keys are on
        self.serial = 0
        self.sock, self.buf = None, b""
        self.connecting = False
        self.retry_at, self.wait = None, RETRY[0]
        self.pending = {}               # id -> {"what": name or "select", "label", "at"}
        self.ids = 0
        self.full = None                # links_of() the state that came on this connection
        self.said = []                  # (label, ok, text): what came of what was asked, for the screen
        self.sent = 0                   # messages sent on this connection and all before it (a test counts them)

    # ---- on and off ------------------------------------------------------------------------------

    def open(self, now):
        """The keys are on from now: hdmi.py says so. Nothing is asked by this: a connection is made (wants()) and
        waits for a key. The number of this time, which comes back with the connection that was made for it."""
        if self.on is None:
            self.serial += 1
            self.on = {"n": self.serial, "since": now}
            self.retry_at, self.wait = None, RETRY[0]
        return self.on["n"]

    def close(self):
        """The keys are off, now: the connection is closed, and what was asked on it and has no answer yet is
        forgotten, with what there was to say of it. Nothing of that is asked again, said later or kept. True when
        they were on."""
        was = self.on is not None
        self.on = None
        self._close()
        self.pending.clear()
        self.said = []
        self.full, self.connecting, self.retry_at = None, False, None
        return was

    # ---- the connection --------------------------------------------------------------------------

    def wants(self, now):
        """Is a connection to be made now? The number of this time the keys are on (to hand back with it), else None."""
        if self.on is None or self.sock is not None or self.connecting:
            return None
        if self.retry_at is not None and now < self.retry_at:
            return None
        self.connecting = True
        return self.on["n"]

    def connected(self, serial, got, now):
        """What connect() gave for the time with that number: taken when the keys are still on since then, closed
        when they went off meanwhile (or came on anew: that is another time, with a connection of its own)."""
        if self.on is None or self.on["n"] != serial:
            if got:
                got[0].close()
            return
        self.connecting = False
        if not got:
            self.retry_at, self.wait = now + self.wait, min(RETRY[1], self.wait * 2)
            return
        self.sock, self.buf = got
        self.sock.setblocking(False)
        self.retry_at, self.wait = None, RETRY[0]
        self._read(now)                         # what came with the handshake's answer

    def fileno(self):
        return self.sock.fileno() if self.sock is not None else None

    def readable(self, now):
        """The connection has something (or ended)."""
        if self.sock is None:
            return
        try:
            chunk = self.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            return self._lost(now)
        if not chunk:
            return self._lost(now)
        self.buf += chunk
        self._read(now)

    def _read(self, now):
        while self.sock is not None:
            try:
                got = dash._frame(self.buf)
            except ValueError:
                return self._lost(now)
            if got is None:
                return
            op, whole, data, self.buf = got
            if op == 0x9:
                if not self._send(dash.FEED_PONG):
                    return self._lost(now)
            elif op == 0x8 or not whole or op == 0x0:
                return self._lost(now)
            elif op == 0x1:
                try:
                    m = json.loads(data.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(m, dict):
                    self._message(m, now)

    def _message(self, m, now):
        if m.get("type") == "ping":
            if not self._send(frame(PONG_TEXT)):
                self._lost(now)
            return
        if m.get("type") == "state":
            self.full = links_of(m)
            return
        asked = self.pending.pop(m.get("id"), None) if isinstance(m.get("id"), str) else None
        if asked is None:
            return
        if m.get("ok") is True:
            if asked["what"] == "refresh" and links_of(m.get("result")) is not None:
                self.full = links_of(m["result"])
            self.said.append((asked["label"], True, ""))
        else:
            self.said.append((asked["label"], False, dash._text(str(m.get("error") or "rejected"), 120)))

    def _send(self, data):
        try:
            self.sock.settimeout(2.0)
            self.sock.sendall(data)
            self.sock.setblocking(False)
            self.sent += 1
            return True
        except OSError:
            return False

    def _close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock, self.buf = None, b""

    def _lost(self, now):
        """The hotspot program went away (it is started again for a change of the links, too): what was asked got no
        answer, and the connection is made again while the keys are on."""
        self._close()
        for asked in self.pending.values():
            self.said.append((asked["label"], False, "the hotspot program went away before it answered"))
        self.pending.clear()
        self.full = None
        self.retry_at, self.wait = now + self.wait, min(RETRY[1], self.wait * 2)

    # ---- what a key asks -------------------------------------------------------------------------

    def _ask(self, what, label, command, now):
        """(was it sent, why not)."""
        if self.on is None:
            return False, "the keys are off"
        if self.sock is None:
            return False, "the hotspot program does not answer right now"
        if any(p["what"] == what for p in self.pending.values()):
            return False, "it was asked a moment ago and has not answered yet"
        if len(self.pending) >= MAX_PENDING:
            return False, "the hotspot program has not answered what was asked before"
        self.ids += 1
        num = "h%d" % self.ids
        if not self._send(frame(dict(command, id=num))):
            self._lost(now)
            return False, "the hotspot program does not answer right now"
        self.pending[num] = {"what": what, "label": label, "at": now}
        return True, ""

    def act(self, name, now):
        """One of ACTIONS, and no other."""
        label, command = ACTIONS[name]
        return self._ask(name, label, command, now)

    def select(self, b, slot, now):
        """One saved Button (buttons.view()), to the digit its link has now: the page's buttonPress(). The link is said
        with it, so that the hotspot program selects nothing when that digit leads elsewhere meanwhile."""
        if b.get("by") != "number" or not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot <= 9:
            return False, "this button cannot be used"
        to = {"cmd": "select", "slot": slot, "link": str(b.get("link", ""))[:64], "dest": str(b.get("dest", ""))[:255]}
        if b.get("call"):
            to["call"] = str(b["call"])[:32]
        elif isinstance(b.get("target"), int) and not isinstance(b["target"], bool) and 0 <= b["target"] <= 0xFFFFFFFF:
            to["target"] = b["target"]
        else:
            return False, "this button cannot be used"
        return self._ask("select", dash._text(str(b.get("title", "")), 32) or "Button", to, now)

    def tick(self, now):
        """What was asked and got no answer in time."""
        for num in [k for k, p in self.pending.items() if now - p["at"] > REPLY_WAIT or now < p["at"]]:
            self.said.append((self.pending.pop(num)["label"], False, "the hotspot program did not answer"))

    def take(self):
        """What came of what was asked, since the last time: [(label, ok, text)]."""
        said, self.said = self.said, []
        return said


def sock_pair_closed(sock):
    """For the tests: is this socket closed by the other side?"""
    try:
        sock.settimeout(0.5)
        return sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True
