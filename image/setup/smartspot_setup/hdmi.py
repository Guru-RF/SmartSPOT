# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-hdmi: the screen on HDMI. A monitor and a keyboard at the unit
itself show what the unit's pages show to somebody on its network, and work
the hotspot with a few keys.

It is one small program on a console of its own (smartspot-hdmi.service gives
it /dev/tty7 and nothing else), drawing with characters on the kernel's console
(hdmiscreen.py). No browser, no graphics stack, nothing to install for it. The
kernel finds the display, so a monitor that is plugged in or wakes up after the
unit has started is simply there: this program looks at what the kernel says
(/sys/class/drm, /sys/class/graphics, read only) and draws when there is a
picture to draw.

  no picture     no display is connected, or another console is in front:
                 nothing is drawn and nobody is asked anything (the unit runs
                 as if this program were not there), and keys do nothing.

  no dashboard   the hotspot program is not ready (dash.state(), the rule of
                 the pages: a callsign, the program running, its control port
                 answering): who and where this unit is and why there is no
                 dashboard (hdmiview.fallback()). The setup access, with the
                 unit's setup code where that may be shown, is written into its
                 place by hdmiaccess.py: this program never has it.

  the dashboard  as soon as the hotspot program answers, by itself: the Monitor's
                 read model (dash.Feed), which is what anybody on the unit's
                 network gets without signing in, and no more. When it stops
                 answering (it is started again for a change of the links) the
                 picture stays for GRACE seconds, marked as not of now, before
                 the other one comes back.

When a picture becomes possible (the start, a monitor that wakes up, this
console coming to the front) the setup service is asked first, and the
dashboard is given SETTLE seconds to come before the other picture is drawn:
a unit that runs shows its dashboard at once, not a page that says "busy"
first. At the start of the unit the console with the logo stays in front
until this screen has something to show that will not pass by itself within
moments (START_HOLD at most), and without a display it does not wait at all.

Keys: R and Enter change what is shown. The keys that work the hotspot (the
cursor keys and Space for a Button, P, L, E, I, V, M) need no setup code: the
keyboard at the unit's own screen is the owner's hand on the unit. They are on
only while that is what it is (_keys_why()): this program runs on one of the
kernel's consoles, that console is in front, a monitor is there, and the
dashboard is shown, of now. Off, a key does nothing, and nothing is kept to be
done later; nothing is ever done by itself. What a key can ask is written down
in hdmigate.py, and it is all a key can ask. A key counts when it came alone,
with nothing held, and not again while it is held down (hdmikeys.py). This
program never asks for the setup code and is never given it; a browser signs
in as before.

Nothing is written but to the console and to STATUS, a small file that says
what this program is doing (never a key, a code or what is on the screen).

    smartspot-hdmi            run on the terminal it was started on
    smartspot-hdmi --probe    say what the kernel knows of displays, consoles and keyboards, and go
"""
import collections
import errno
import fcntl
import json
import os
import queue
import re
import select
import signal
import socket
import stat
import struct
import sys
import termios
import threading
import time

from . import VERSION, dash, hdmiaccess, hdmigate, hdmikeys
from . import hdmiscreen as hs
from . import hdmiview as hv
from .env import Env, test_root

TICK = {"live": 0.5, "fallback": 1.0, "dark": 2.0}      # s between two looks
TICK_METER = 0.25           # and while the audio meter runs
METER_TAIL = 3.0            # s the audio meter is asked for after the last carrier or over: it is not asked for day and night,
                            # as that would make the hotspot program measure day and night for a display nobody may look at
SEE_EVERY = 1.0             # s between two looks at what the kernel says of the display
DARK_AFTER = 3.0            # s the display must be away before it counts (a monitor that changes its mode is away for a moment)
START_HOLD = 15.0           # s at most that the logo of the start stays in front while this screen has nothing to say yet
SETTLE = 1.5                # s the dashboard has to come, when a picture becomes possible, before the other one is drawn
PASSES = ("busy", "activating", "stopped", "silent", "away")   # why there is no dashboard, where that passes by itself while a unit starts
LOGO_WATCH = 120.0          # s after the start in which the program that showed the logo can still end (see _logo())
LOGO_PID = "/run/plymouth/pid"
STATUS_EVERY = {"live": 10.0, "fallback": 2.0}          # s between two questions to the setup service
ASK_WAIT = 5.0              # s the setup service has for an answer
READY_AGE = 2.0             # s one look at the control port counts for (portal.READY_AGE)
GRACE = 8.0                 # s the dashboard stays when the hotspot program stops answering
HEAL = 30.0                 # s after which everything is written again, whatever is thought to be there
BAND_EVERY = 60.0           # s after which the setup access is written again (and at once when the unit says it was set up)
BAND_LATE = 16.0            # s after it was asked for, hdmiaccess.py cannot write any more (its unit ends it after 15)
BUTTONS_EVERY = 20.0        # s after which the Buttons are read again, while the keys are on
NOTE_FOR = 8.0              # s the line that says what came of a key stays
TOLD_EVERY = 2.0            # s between two writings of STATUS
ACCESS_WAIT = 5.0           # s hdmiaccess.py has
STATUS = "/run/smartspot-hdmi/status.json"
ACCESS_SOCKET = "/run/smartspot-hdmi-access.sock"
VT_GETSTATE, VT_ACTIVATE = 0x5603, 0x5606
VT_MAJOR = 4                # the kernel's virtual consoles are the character devices (4, 1) to (4, 63)
TIOCL_GETSHIFTSTATE = 6
ACTION_KEYS = {"p": "park", "l": "lock", "e": "exclusive", "i": "speak_ip", "v": "version", "m": "monitors"}
# Why there is no dashboard: the words of the pages, but for the one that tells somebody at a page to try again.
SAY = dict(dash.NOT_READY, busy="The unit is busy, or the hotspot program has only just started.")
# Why the keys that work the hotspot are off (_keys_why()), as the screen says it.
KEYS_OFF = {"stopping": "the screen is being stopped", "console": "this is not the unit's own console", "front": "another console is in front",
            "display": "no monitor has told the unit what it is", "dashboard": "there is no dashboard", "stale": "the hotspot program does not answer just now"}


def log(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def read_text(path, limit=4096):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def read_size(path, limit=4096):
    """How many bytes there are to read in it, up to limit; 0 when it cannot be read. Read and not asked for: the
    kernel says 0 for the length of files in /sys that have something in them, a monitor's EDID among them."""
    try:
        with open(path, "rb") as f:
            return len(f.read(limit))
    except OSError:
        return 0


# ---- what the kernel says ---------------------------------------------------------------------

def connectors(env):
    """[(name, status, enabled, bytes of EDID, modes)] of every display connector the kernel has."""
    base, out = env.p("/sys/class/drm"), []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        m = re.fullmatch(r"card[0-9]+-([A-Za-z0-9-]+)", name)
        status = read_text("%s/%s/status" % (base, name), 64)
        if not m or status is None or m.group(1).startswith("Writeback"):
            continue
        modes = read_text("%s/%s/modes" % (base, name), 8192) or ""
        out.append((name, status.strip(), (read_text("%s/%s/enabled" % (base, name), 64) or "").strip(),
                    read_size("%s/%s/edid" % (base, name)), len(modes.split())))
    return out


def framebuffer(env):
    """(width, height) in pixels of what the console is drawn on; None when it has no framebuffer."""
    m = re.fullmatch(r"([0-9]{2,5}),([0-9]{2,5})\s*", read_text(env.p("/sys/class/graphics/fb0/virtual_size"), 64) or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def visible(conns, fb):
    """Can somebody see the console? With connectors: one of them has a display, or cannot tell. Without any (a
    display that is no DRM device): when there is a framebuffer."""
    if conns:
        return any(c[1] != "disconnected" for c in conns)
    return fb is not None


def monitor(conns):
    """Is a monitor there, for sure? A connector says "connected", and an HDMI one has also said what it is (its EDID).
    With vc4.force_hotplug an HDMI connector says "connected" with nothing plugged in, and what a monitor says of
    itself is then the one thing that tells. visible() is for drawing, and gives the benefit of the doubt; this is for
    the keys that work the hotspot, and gives none: without a connector that says so, there is no monitor."""
    return any(c[1] == "connected" and (c[3] > 0 or "HDMI" not in c[0]) for c in conns)


def keyboards(env):
    """The names of what the kernel has as a keyboard (/proc/bus/input/devices: handlers with "kbd" and keys of
    the letter row). Not asked while running: for --probe."""
    out, name, kbd, ev = [], "", False, ""
    for line in (read_text(env.p("/proc/bus/input/devices"), 1 << 16) or "").splitlines() + [""]:
        if line.startswith("N: Name="):
            name = line[8:].strip().strip('"')
        elif line.startswith("H: Handlers="):
            kbd = "kbd" in line[12:].split()
        elif line.startswith("B: EV="):
            ev = line[6:].strip()
        elif line.startswith("B: KEY="):
            words = line[7:].split()
            # bit 16..25 (Q..P) of the lowest word: a keyboard with letters, not a power button or a remote control
            letters = bool(words) and int(words[-1], 16) & 0x03FF0000 == 0x03FF0000
            if kbd and letters and ev:
                out.append(name)
        elif not line.strip():
            name, kbd, ev = "", False, ""
    return out


# ---- the console ------------------------------------------------------------------------------

class Console:
    """The terminal this program was started on: read from fd_in, written to fd_out."""

    def __init__(self, env, fd_in=0, fd_out=1):
        self.env, self.fd_in, self.fd_out = env, fd_in, fd_out
        self.saved, self.flags = None, {}
        try:
            name, dev = os.path.basename(os.ttyname(fd_in)), os.fstat(fd_in).st_rdev
        except OSError:
            name, dev = "", 0
        # one of the kernel's consoles: by its name, and by what the kernel says the device is (4, n: virtual console n)
        m = re.fullmatch(r"tty([1-9][0-9]?)", name)
        self.real = bool(m) and (os.major(dev), os.minor(dev)) == (VT_MAJOR, int(m.group(1)))
        self.name = name if self.real else (read_text(env.p("/etc/smartspot-hdmi-test-tty"), 16) or "").strip() if env.test else ""
        self.path = "/dev/" + name if self.real else ""

    def begin(self):
        """Keys as they are pressed, nothing echoed, no key that is a signal, and no waiting: neither for a key nor
        for a console that somebody stopped."""
        self.saved = termios.tcgetattr(self.fd_in)
        raw = termios.tcgetattr(self.fd_in)
        raw[0] &= ~(termios.BRKINT | termios.ICRNL | termios.INLCR | termios.IGNCR | termios.INPCK | termios.ISTRIP | termios.IXON | termios.IXOFF)
        raw[1] &= ~termios.OPOST
        raw[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        raw[6][termios.VMIN], raw[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd_in, termios.TCSAFLUSH, raw)
        for fd in {self.fd_in, self.fd_out}:
            self.flags[fd] = fcntl.fcntl(fd, fcntl.F_GETFL)
            fcntl.fcntl(fd, fcntl.F_SETFL, self.flags[fd] | os.O_NONBLOCK)

    def end(self):
        for fd, flags in self.flags.items():
            try:
                fcntl.fcntl(fd, fcntl.F_SETFL, flags)
            except OSError:
                pass
        if self.saved is not None:
            try:
                termios.tcsetattr(self.fd_in, termios.TCSAFLUSH, self.saved)
            except (OSError, termios.error):
                pass

    def size(self):
        try:
            rows, cols = struct.unpack("HHHH", fcntl.ioctl(self.fd_out, termios.TIOCGWINSZ, b"\0" * 8))[:2]
        except OSError:
            return 25, 80
        return (rows, cols) if rows >= 4 and cols >= 20 else (25, 80)

    def share(self):
        """The setup access is written to this console by hdmiaccess.py, which is root with no capability at all: the
        kernel lets it write here like anybody, by what the console's owner, group and mode say. Its unit puts it in
        the group of the consoles (tty), and a console that systemd hands to this program's user is that user's alone
        (0600, the group has nothing). So the group is given what it needs: to write, and no more. This program can,
        as the console is its own. Done at the start and before every time the setup access is asked for (whatever set
        the mode back in between). True when the group can write."""
        try:
            mode = stat.S_IMODE(os.fstat(self.fd_out).st_mode)
            if not mode & stat.S_IWGRP:
                os.fchmod(self.fd_out, mode | stat.S_IWGRP)
            return True
        except OSError:
            return False

    def held(self):
        """What the console says is held right now (hdmikeys: SHIFT, CTRL, ...); None where that cannot be asked."""
        if not self.real:
            return None
        buf = bytearray([TIOCL_GETSHIFTSTATE])
        try:
            fcntl.ioctl(self.fd_in, termios.TIOCLINUX, buf)
        except OSError:
            return None
        return buf[0]

    def active(self):
        """The console that is in front: "tty1", ... ; "" when that is not known."""
        return (read_text(self.env.p("/sys/class/tty/tty0/active"), 32) or "").strip()

    def activate(self, n):
        """Bring console n to the front. Only a program whose own terminal is a console may."""
        try:
            fcntl.ioctl(self.fd_in, VT_ACTIVATE, n)
            return True
        except OSError:
            return False

    def read(self):
        """What was typed; b"" for nothing; None when the terminal is gone."""
        try:
            data = os.read(self.fd_in, 256)
        except (BlockingIOError, InterruptedError):
            return b""
        except OSError:
            return None
        return data if data else None

    def drop(self):
        """Whatever was typed and not read yet is nothing."""
        try:
            termios.tcflush(self.fd_in, termios.TCIFLUSH)
        except (OSError, termios.error):
            pass

    def write(self, data):
        """All of it, or False: then nothing is known of what the console shows."""
        while data:
            try:
                n = os.write(self.fd_out, data)
            except InterruptedError:
                continue
            except BlockingIOError:
                try:                    # somebody stopped the console (Scroll Lock): this screen is not one to stop
                    termios.tcflow(self.fd_out, termios.TCOON)
                except (OSError, termios.error):
                    pass
                return False
            except OSError:
                return False
            data = data[n:]
        return True

    def font(self, name):
        """Set this console's font, for this console alone. False when that did not work."""
        if not self.real and not self.env.test:
            return False
        rc, _out, err = self.env.run(["setfont", "-C", self.path or "/dev/" + self.name, "%s/%s.psf.gz" % (hs.FONT_DIR, name)], 10)
        if rc != 0:
            log("the console font %s could not be set (%d): %s" % (name, rc, err.strip()[:200]))
        return rc == 0


# ---- the unit ---------------------------------------------------------------------------------

class Unit:
    """What the setup service says of this unit, and from it whether there is a dashboard to show."""

    def __init__(self, env):
        self.env, self.lock, self.looking = env, threading.Lock(), threading.Lock()
        self.status = None
        self.ready, self.ready_at, self.ready_key = (None, "busy"), None, None
        self.feed = None

    def ask(self, req, timeout=ASK_WAIT):
        """One request to the controller: its answer, None when there is none."""
        return hdmiaccess.ask(self.env, req, timeout)

    def fetch(self):
        """In a thread of its own: what the setup service says of this unit, and from it whether there is a dashboard."""
        ans = self.ask({"op": "status"})
        status = ans.get("status") if ans and ans.get("ok") else None
        with self.lock:
            self.status = status if isinstance(status, dict) else None
        self.look()
        return True

    def look(self):
        """For dash.Feed: (the control port, "") or (None, why not). dash.state() decides. It also knocks at the control
        port, which makes the hotspot program say its whole state: not done again while the feed hears it on that port,
        and by one at a time (whoever comes second gets what the first one found)."""
        with self.looking:
            with self.lock:
                st, feed = self.status, self.feed
                key = (bool(st.get("callsign")), st.get("hotspot"), st.get("dashboard")) if isinstance(st, dict) else None
                now = time.monotonic()
                if self.ready_at is not None and key == self.ready_key:
                    if 0 <= now - self.ready_at < READY_AGE:
                        return self.ready
                    hears = False
                    if self.ready[0] is not None and feed is not None:
                        with feed.lock:
                            hears = feed.state is not None
                    if hears:
                        return self.ready
            got = dash.state(st)
            with self.lock:
                self.ready, self.ready_at, self.ready_key = got, time.monotonic(), key
            return got


class Jobs:
    """What may take its time (the setup service, the control port, hdmiaccess.py) is done in a thread of its own,
    one of a kind at a time; what came of it is handed to the loop, which is woken for it."""

    def __init__(self):
        self.done, self.busy = queue.Queue(), set()
        self.rd, self.wr = os.pipe()
        for fd in (self.rd, self.wr):
            os.set_blocking(fd, False)

    def run(self, kind, fn, *args):
        if kind in self.busy:
            return False
        self.busy.add(kind)
        threading.Thread(target=self._do, args=(kind, fn, args), daemon=True).start()
        return True

    def _do(self, kind, fn, args):
        try:
            got = fn(*args)
        except Exception as e:      # pylint: disable=broad-except
            got = None
            log("%s: %s" % (kind, type(e).__name__))
        self.done.put((kind, got))
        self.wake()

    def wake(self):
        try:
            os.write(self.wr, b"x")
        except OSError:
            pass

    def take(self):
        try:
            os.read(self.rd, 4096)
        except OSError:
            pass
        out = []
        while True:
            try:
                kind, got = self.done.get_nowait()
            except queue.Empty:
                return out
            self.busy.discard(kind)
            out.append((kind, got))


def access(env):
    """Ask hdmiaccess.py to write the setup access into its place (hdmiview.band_place(), which it works out for itself:
    it is told nothing but that it is time). What it says it wrote ("access", "safe"), or None when it did not: nothing
    else comes back from there."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(ACCESS_WAIT)
        s.connect(env.p(ACCESS_SOCKET))
        s.sendall(b'{"v":1}\n')
        data = b""
        while b"\n" not in data and len(data) < 4096:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        ans = json.loads(data.decode("utf-8"))
        return ans.get("shown") if isinstance(ans, dict) and ans.get("ok") is True and ans.get("shown") in ("access", "safe") else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        s.close()


def notify(text):
    """Tell systemd (sd_notify), when it asked to be told."""
    path = os.environ.get("NOTIFY_SOCKET", "")
    if not path or path[0] not in "/@":
        return
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        s.sendto(text.encode(), "\0" + path[1:] if path[0] == "@" else path)
    except OSError:
        pass
    finally:
        s.close()


# ---- the screen -------------------------------------------------------------------------------

class Hdmi:
    def __init__(self, env, console):
        self.env, self.con = env, console
        self.unit, self.jobs = Unit(env), Jobs()
        self.gate, self.keys, self.once = hdmigate.Gate(), hdmikeys.Keys(), hdmikeys.Once()
        self.painter, self.glyphs = hs.Painter(), hs.Glyphs()
        self.audio = hv.Audio()
        self.mode, self.why = None, ""
        self.shows, self.away_at = False, None          # is there a picture to draw; since when there is none
        self.seen_at, self.conns, self.fb, self.front = None, [], None, ""
        self.size, self.font, self.font_for = (25, 80), "", None
        self.status_at, self.fetched = None, False      # has the setup service been asked since a picture became possible
        self.settling, self.lit_at = False, None        # the dashboard is given a moment to come; since when
        self.logo, self.logo_until = False, None        # the program that showed the logo of the start runs; watched till when
        self.model, self.blob, self.good_at, self.stale = None, None, None, False
        self.activity, self.last_seq, self.talker_row = collections.deque(maxlen=200), 0, None
        self.note = None
        self.keys_why = "dashboard"                     # why the keys that work the hotspot are off; "" while they are on
        self.buttons, self.buttons_at, self.buttons_say = None, None, ""
        self.focus, self.focus_id, self.expanded = 0, None, True
        self.band_first, self.band_at, self.band_place, self.band_shown, self.band_failed = None, None, None, None, False
        self.band_late = None                           # till when hdmiaccess.py, asked a while ago, can still write
        self.meter_at, self.soon = None, False
        self.drawn, self.healed_at, self.told_at = None, None, None
        self.counts = collections.Counter()
        self.stop, self.winch = False, True
        self.taking = False                             # the console of the start is still in front, and this one is to come there
        self.began, self.started = time.monotonic(), False

    # ---- the display -----------------------------------------------------------------------------

    def see(self, now):
        """What the kernel says: is there a picture, how large, and is this console in front?"""
        if not self.winch and self.seen_at is not None and 0 <= now - self.seen_at < SEE_EVERY:
            return
        self.seen_at, self.winch, was = now, False, self.front
        self.conns, self.fb, self.front = connectors(self.env), framebuffer(self.env), self.con.active()
        if self.fb is not None and self.fb != self.font_for:
            self.font_for = self.fb                     # once for a size, whatever came of it
            self._font(self.fb)
        size = self.con.size()
        if size != self.size:
            self.size = size
            self.painter.forget()
        self._logo(now)
        if self.front and self.front == self.con.name != was:
            # It has just come to the front: the kernel gives the display this console's colours only now, and what was
            # drawn before can stand there in others. All of it is written again, the setup access as well.
            self.healed_at, self.band_at = None, None
        ours = self.taking or not self.con.name or not self.front or self.front == self.con.name
        if visible(self.conns, self.fb) and ours:
            self.shows, self.away_at = True, None
        elif self.away_at is None:
            self.away_at = now
        if self.away_at is not None and (now - self.away_at >= DARK_AFTER or now < self.away_at or self.mode is None):
            self.shows = False

    def _logo(self, now):
        """The program that shows the logo of the start is ended when this screen has come to the front, and can put
        the console of the start back there as it goes. Then this one is asked to the front once more: once, and only
        in the first minutes. After that a console in front is one somebody went to, and is left alone."""
        if self.logo_until is None or self.taking:
            return
        if not 0 <= self.logo_until - now <= LOGO_WATCH:
            self.logo_until = None
            return
        there = os.path.exists(self.env.p(LOGO_PID))
        if self.logo and not there:
            self.logo_until = None
            if self.front == "tty1" and re.fullmatch(r"tty([2-9]|[1-9][0-9])", self.con.name):
                ok = self.con.activate(int(self.con.name[3:]))
                self.counts["front_asked"] += 1
                log("the screen: the logo's program put tty1 in front; %s %s" % (self.con.name, "comes to the front" if ok else "could not be brought there"))
                self.front = self.con.active()
        self.logo = there

    def _font(self, fb):
        want = hs.pick_font(*fb)
        if not self.con.font(want[0]):
            self.font, self.glyphs = "", hs.Glyphs()
            return
        rows, cols = self.con.size()
        if (cols, rows) != (fb[0] // want[1], fb[1] // want[2]):    # the console is not what the framebuffer said: go by it
            again = hs.pick_font(cols * want[1], rows * want[2])
            if again != want and self.con.font(again[0]):
                want = again
        self.font = want[0]
        self.glyphs = hs.Glyphs(hs.font_has(self.env.p("%s/%s.psf.gz" % (hs.FONT_DIR, want[0]))))
        self.painter.forget()

    # ---- what is to be shown ---------------------------------------------------------------------

    def enter(self, mode, now, why=""):
        if mode == self.mode:
            self.why = why
            return
        log("the screen: %s%s" % ({"dark": "no picture", "fallback": "no dashboard", "live": "the dashboard"}[mode], " (%s)" % why if why else ""))
        was, self.mode, self.why = self.mode, mode, why
        self.painter.forget()                           # what another picture (or hdmiaccess.py) wrote does not stay
        self.band_first, self.band_at, self.band_shown, self.band_failed, self.drawn = None, None, None, False, None
        self.counts["mode_changes"] += 1
        self.soon = True
        if mode == "dark":
            self._keys(now)                             # off, now: there is nothing to see
            self.note, self.settling = None, False
            if self.unit.feed is not None:
                self.unit.feed.stop()
            with self.unit.lock:
                self.unit.feed = None
            self.model, self.blob, self.good_at = None, None, None
            self.audio.lost()
            self._standby()
        elif was in (None, "dark"):
            self.con.drop()                             # what was typed while nothing could be seen is nothing
            self.keys, self.once = hdmikeys.Keys(), hdmikeys.Once()
            self.status_at, self.fetched = None, False
            self.settling, self.lit_at = True, now
            if was is None:
                self._standby()                         # the console as this program found it: emptied, but for one line

    def _standby(self):
        """Nothing is of now: the console is emptied, but for one line."""
        scr = hs.Screen(self.size[0], self.size[1], self.glyphs)
        hv.standby(scr, dash._text((self.unit.status or {}).get("hostname"), 63))
        self.painter.forget()
        self.con.write(self.painter.paint(scr))
        self.painter.forget()

    def _written_over(self):
        """hdmiaccess.py wrote (or can have written) where the picture is another one by now: that does not stay."""
        if self.mode == "dark":
            self._standby()
        else:
            self.healed_at = None

    def pull(self, now):
        """Take what the threads brought, ask what is due, and read the Monitor's read model."""
        for kind, got in self.jobs.take():
            if kind == "status":
                self.fetched = True
            elif kind == "connect":
                if got is None:
                    self.gate.connecting = False
                else:
                    self.gate.connected(got[0], got[1], now)
            elif kind == "buttons":
                self._buttons(got, now)
            elif kind == "band":
                self.band_shown, self.band_failed = got, got is None
                self.counts["band_" + (got or "failed")] += 1
                self._written_over()
        if self.mode in ("fallback", "live") and (self.status_at is None or not 0 <= now - self.status_at < STATUS_EVERY[self.mode]):
            if self.jobs.run("status", self.unit.fetch):
                self.status_at = now
        feed = self.unit.feed
        if feed is None and self.fetched and self.mode in ("fallback", "live"):
            feed = dash.Feed(self.unit.look)            # not before the setup service was asked: its first look is one that counts
            with self.unit.lock:
                self.unit.feed = feed
        if feed is None:
            return
        code, blob = feed.read()
        if code != 200:
            self.stale = True
            self.audio.lost()
            return
        if blob is not self.blob:
            try:
                model = json.loads(blob.decode("utf-8"))
            except ValueError:
                return
            self.blob, self.model = blob, model
            self._events(model)
        self.good_at, self.stale = now, False
        st = self.model["state"]
        if st["engine"]["state"] != "idle" or st["radio"]["cos_open"]:
            self.meter_at = now
        if self.meter_at is not None and 0 <= now - self.meter_at < METER_TAIL:
            try:
                self.audio.take(json.loads(feed.meter().decode("utf-8")), now)
            except ValueError:
                pass
        else:
            self.audio.rest()

    def _events(self, model):
        """What happened since the last look, into the Activity list as the page's (onMsg(), logLine())."""
        if model.get("seq", 0) < self.last_seq:
            self.last_seq = 0
        for e in model.get("events", []):
            if e.get("seq", 0) <= self.last_seq:
                continue
            self.last_seq = e["seq"]
            got = hv.event_text(model["state"], e)
            if got is None:
                continue
            kind, text = got
            row = self.talker_row
            if kind == "talker" and e.get("active") and e.get("update") and row and row[0] == e.get("slot") and row[1] == e.get("target"):
                row[2][2] = text                        # more of who the same over is: no new line
                continue
            line = [hv.clock_text(e.get("ts"), time.time()), kind, text]
            self.activity.appendleft(line)
            if kind == "talker":
                self.talker_row = (e.get("slot"), e.get("target"), line) if e.get("active") else None

    def decide(self, now):
        if not self.shows:
            return self.enter("dark", now, "another console is in front" if visible(self.conns, self.fb) else "no display")
        if self.mode in (None, "dark"):
            self.enter("fallback", now, "busy")
        if self.model is not None and self.good_at is not None and (not self.stale or 0 <= now - self.good_at < GRACE):
            self.settling = False
            return self.enter("live", now)
        self.model, self.blob = None, None
        with self.unit.lock:
            ready, known = self.unit.ready, self.unit.status is not None
        if self.settling and (self.fetched and ready[0] is None or not 0 <= now - self.lit_at < SETTLE):
            self.settling = False                       # no dashboard is about to come: the other picture, now
        self.enter("fallback", now, ("busy" if not self.fetched else "away" if not known else ready[1]) or "busy")

    # ---- keys ------------------------------------------------------------------------------------

    def typed(self, data, now):
        keys = self.keys.feed(data, now)
        if self.mode not in ("fallback", "live"):
            return
        held = self.con.held()
        alone = hdmikeys.alone(keys) and not self.keys.quiet(now)
        for key in keys:
            self._key(key, now, held, alone)

    def _say(self, text, kind="", now=None):
        self.note = (text, kind, (now if now is not None else time.monotonic()) + NOTE_FOR)

    def _keys_why(self):
        """"" when the keyboard at this console may work the hotspot right now, otherwise why not (one of KEYS_OFF).
        All of it has to hold, by what this program knows for sure: it runs on one of the kernel's own consoles (not a
        terminal of somebody who is logged in from elsewhere); that console is the one in front, which is where the
        kernel sends what is typed; a monitor is there; and what it shows is the dashboard, with what the hotspot
        program says now and not what it said a while ago. Where one of them cannot be told, the keys are off."""
        if self.stop:
            return "stopping"
        if not (self.con.real or self.env.test and self.con.name):
            return "console"
        if self.taking or not self.front or self.front != self.con.name:
            return "front"
        if not monitor(self.conns):
            return "display"
        if self.mode != "live" or self.settling or self.model is None:
            return "dashboard"
        if self.stale:
            return "stale"
        return ""

    def _keys(self, now):
        """The keys that work the hotspot, on or off, by _keys_why(). On: a connection is made for them and the
        Buttons are read; nothing is asked of the hotspot, and what was typed before counts for nothing. Off: the
        connection is closed at once, and what belonged to it goes with it. True when they are on."""
        why = self._keys_why()
        if why:
            if self.gate.close():
                self.counts["keys_off"] += 1
                log("the screen: the keys are off (%s)" % KEYS_OFF[why])
            self.keys_why = why
            self.buttons, self.buttons_at, self.buttons_say = None, None, ""
            self.focus, self.focus_id = 0, None
            return False
        if self.gate.on is None:
            self.con.drop()                             # what was typed while they were off is nothing
            self.keys, self.once = hdmikeys.Keys(), hdmikeys.Once()
            self.gate.open(now)
            self.keys_why = ""
            self.counts["keys_on"] += 1
            log("the screen: the keys are on")
        return True

    def _keys_now(self, now):
        """For a key that asks the hotspot something: were the keys on before it came, and are they still, by a look
        at this moment at which console is in front and what the display says (not the look of up to a second ago)?"""
        was = self.gate.on is not None
        self.front, self.conns = self.con.active(), connectors(self.env)
        return self._keys(now) and was

    def _refused(self, now):
        """A key that works the hotspot, while the keys are off: it does nothing, the foot says why, and it is not
        done later either."""
        self.counts["keys_refused"] += 1
        why = self._keys_why()
        self._say("The keys are off: %s." % KEYS_OFF[why] if why else "The keys came on only now: press it again.", "err", now)

    def _key(self, key, now, held, alone):
        kind = key[0]
        if kind == "ignored":
            self.counts["keys_ignored"] += 1
            return
        self.counts["keys"] += 1
        if kind == "char":
            ch = key[1]
            if not hdmikeys.plain(held):
                self.counts["keys_ignored"] += 1
                return
            name = ch.lower() if len(ch) == 1 and ch.isascii() and ch.isalpha() else ch
        else:
            if held is not None and held & (hdmikeys.WITH_OTHER | hdmikeys.WITH_SHIFT):
                self.counts["keys_ignored"] += 1
                return
            name = kind
        if self.mode != "live":
            return                                      # no dashboard: there is nothing a key could do
        if name == "enter":
            if alone and self.once.fresh("enter", now, hdmikeys.HOLD_VIEW):
                self.expanded = not self.expanded
            return
        if name == "r":
            if alone and self.once.fresh("r", now, hdmikeys.HOLD_VIEW):
                self._refresh(now)
            return
        if name in ("left", "right"):                   # the cursor on the Buttons: it asks nothing, and there are Buttons only while the keys are on
            if self.gate.on is None:
                return self._refused(now)
            view = self._view()
            if view:
                self.focus = max(0, min(len(view) - 1, self.focus + (1 if name == "right" else -1)))
                self.focus_id = view[self.focus]["id"]
            return
        if name == " " or name in ACTION_KEYS:
            if not alone:
                self.counts["keys_ignored"] += 1
                return
            if not self._keys_now(now):
                return self._refused(now)
            if not self.once.fresh(name, now):
                self.counts["keys_held"] += 1
                return
            return self._press(name, now)

    def _press(self, name, now):
        if name == " ":
            view = self._view()
            if not view:
                return self._say("There is no button to select.", "", now)
            b = view[max(0, min(len(view) - 1, self.focus))]
            if b["why"]:
                return self._say("%s: %s." % (b["title"], b["why"]), "err", now)
            sent, why = self.gate.select(b["b"], b["slot"], now)
            label = b["title"]
        else:
            sent, why = self.gate.act(ACTION_KEYS[name], now)
            label = hdmigate.ACTIONS[ACTION_KEYS[name]][0]
        self.counts["asked" if sent else "not_asked"] += 1
        self._say("%s: asked." % label if sent else "%s: %s." % (label, why), "" if sent else "err", now)

    def _refresh(self, now):
        self.painter.forget()
        self.status_at, self.band_at = None, None
        self.counts["refreshed"] += 1
        if self._keys_now(now):                         # the state is asked for on the keys' connection: only while they are on
            self.buttons_at = None
            self.gate.act("refresh", now)
        self._say("Read again.", "", now)

    # ---- the Buttons -----------------------------------------------------------------------------

    def _buttons(self, got, _now):
        if self.gate.on is None:
            return                                      # the keys went off meanwhile: there are no Buttons then
        if not isinstance(got, dict) or got.get("ok") is not True or not isinstance(got.get("buttons"), list):
            if self.buttons is None:
                self.buttons_say = "The buttons could not be read. R reads them again."
            return
        self.buttons, self.buttons_say = got, ""

    def _view(self):
        """The Buttons as they are drawn and pressed, with the one the cursor keys are on kept by what it is."""
        if self.buttons is None or self.model is None:
            return None
        g = self.glyphs
        view = hv.buttons_view([b for b in self.buttons["buttons"] if isinstance(b, dict)],
                               [x for x in self.buttons.get("links", []) if isinstance(x, dict)],
                               self.gate.full, self.model["state"]["engine"]["selected"], g.mid)
        if view:
            at = next((i for i, b in enumerate(view) if b["id"] == self.focus_id), None) if self.focus_id is not None else None
            self.focus = at if at is not None else max(0, min(len(view) - 1, self.focus))
            self.focus_id = view[self.focus]["id"]
        return view

    # ---- one round -------------------------------------------------------------------------------

    def work(self, now):
        """What is due without a key: whether the keys are on, their connection, the Buttons, the notes."""
        on = self._keys(now)
        if self.band_late is not None and not 0 <= self.band_late - now <= BAND_LATE:
            self.band_late = None
            self._written_over()
        if on:
            serial = self.gate.wants(now)
            if serial is not None and not self.jobs.run("connect", lambda n=serial: (n, hdmigate.connect(self.unit.look))):
                self.gate.connecting = False
            if (self.buttons_at is None or not 0 <= now - self.buttons_at < BUTTONS_EVERY) and self.jobs.run("buttons", self.unit.ask, {"op": "buttons-get"}):
                self.buttons_at = now
            self.gate.tick(now)
            for label, ok, text in self.gate.take():
                if label == "Refresh":
                    continue
                self.counts["answered_ok" if ok else "answered_no"] += 1
                self._say("%s: %s" % (label, "done." if ok else text + "."), "ok" if ok else "err", now)
        if self.note is not None and not 0 <= self.note[2] - now <= NOTE_FOR + 1.0:
            self.note = None

    def draw(self, now):
        if self.mode == "dark" or self.settling:
            return
        rows, cols = self.size
        scr, clock = hs.Screen(rows, cols, self.glyphs), hv.clock_text(None, time.time())
        band = False
        if self.mode == "live":
            on = self.gate.on is not None
            ui = {"keys": "on" if on and self.gate.sock is not None else "wait" if on else "off",
                  "keys_why": KEYS_OFF.get(self.keys_why, ""), "buttons": self._view() if on else None,
                  "buttons_say": self.buttons_say, "focus": self.focus, "expanded": self.expanded,
                  "note": self.note[:2] if self.note else None, "clock": clock}
            hv.live(scr, {"name": dash._text((self.unit.status or {}).get("hostname"), 63), "state": self.model["state"], "hello": self.model.get("hello"), "talker": self.model["state"].get("talker"),
                          "away": self.stale, "aud": self.audio.view(now), "activity": list(self.activity), "ui": ui})
        else:
            st = self.unit.status or {}
            setup = st.get("setup") if isinstance(st.get("setup"), dict) else None
            lan = st.get("lan") if isinstance(st.get("lan"), dict) else {}
            wifi = st.get("wifi") if isinstance(st.get("wifi"), dict) else None
            up = st.get("uplink") if isinstance(st.get("uplink"), dict) else {}
            band = hv.fallback(scr, {
                "name": dash._text(st.get("hostname"), 63), "lan": lan.get("on") is True,
                "addresses": [dash._text(a, 45) for a in lan.get("addresses", []) if isinstance(a, str)][:4] if isinstance(lan.get("addresses"), list) else [],
                "network": (dash._text(st.get("state"), 16), dash._text(st.get("why"), 120)),
                "setup": {"up": setup.get("up") is True, "ssid": dash._text(setup.get("ssid"), 32), "address": dash._text(setup.get("address"), 45)} if setup else None,
                "wifi": {"state": dash._text(wifi.get("state"), 16), "ssid": dash._text(wifi.get("ssid"), 32), "cable": up.get("ethernet") is True,
                         "addresses": [dash._text(a, 45) for a in wifi.get("addresses", []) if isinstance(a, str)][:4] if isinstance(wifi.get("addresses"), list) else [],
                         "own": bool(setup) and setup.get("allowed") is True} if wifi else None,
                "why": self.why, "say": SAY.get(self.why, ""), "clock": clock, "away": self.why == "away" or not self.fetched,
                "band": not self.band_failed})
        heal = self.healed_at is None or not 0 <= now - self.healed_at < HEAL
        data = self.painter.paint(scr, heal)
        if heal:
            self.healed_at = now
        if data:
            if self.con.write(data):
                self.counts["frames"] += 1
            else:
                self.painter.forget()
                self.counts["frames_lost"] += 1
        self.drawn = scr
        # the setup access: written into its place by hdmiaccess.py, when the place is there, moved, or was not written for a while
        place = hdmiaccess.band_place(rows, cols) if band else None
        st = self.unit.status or {}                     # what it depends on: is this still a card as made, and is its setup network up
        setup = st.get("setup") if isinstance(st.get("setup"), dict) else {}
        first = (st.get("as_made") is True, st.get("first_off") is True, st.get("state"), setup.get("up") is True)
        if place is not None and (place != self.band_place or self.band_at is None or first != self.band_first
                                  or not 0 <= now - self.band_at < BAND_EVERY):
            if not self.con.share():
                self.counts["console_not_shared"] += 1
            if self.jobs.run("band", access, self.env):
                self.band_at, self.band_first, self.band_late = now, first, now + BAND_LATE
        self.band_place = place

    def tell(self, now, force=False):
        """STATUS: what this program is doing, for who looks from elsewhere. Never a key, or what is on the screen."""
        if not force and self.told_at is not None and 0 <= now - self.told_at < TOLD_EVERY:
            return
        self.told_at = now
        notify("WATCHDOG=1\nSTATUS=%s, %dx%d%s" % ({"dark": "no picture", "fallback": "no dashboard", "live": "the dashboard"}.get(self.mode, "starting"),
                                                    self.size[1], self.size[0], ", " + self.font if self.font else ""))
        said = {"v": 2, "version": VERSION, "pid": os.getpid(), "time": int(time.time()), "mode": self.mode, "why": self.why,
                "drawing": self.mode in ("fallback", "live") and not self.settling,
                "display": {"connectors": [{"name": c[0], "status": c[1], "enabled": c[2], "edid_bytes": c[3], "modes": c[4]} for c in self.conns],
                            "framebuffer": "%dx%d" % self.fb if self.fb else "", "visible": visible(self.conns, self.fb), "monitor": monitor(self.conns)},
                "console": {"tty": self.con.name, "kernel_console": self.con.real, "in_front": self.front, "rows": self.size[0], "cols": self.size[1],
                            "font": self.font},
                "dashboard": {"stale": self.stale, "links": len(self.model["state"].get("links", [])) if self.model else 0, "activity": len(self.activity)},
                "keys": {"on": self.gate.on is not None, "why": KEYS_OFF.get(self.keys_why, "") if self.gate.on is None else ""},
                "control_connection": self.gate.sock is not None, "sent": self.gate.sent,
                "setup_access": {"asked": self.band_at is not None, "shown": self.band_shown},
                "counts": dict(self.counts)}
        path = self.env.p(STATUS)
        try:
            with open(path + ".new", "w", encoding="utf-8") as f:
                json.dump(said, f, separators=(",", ":"))
                f.write("\n")
            os.chmod(path + ".new", 0o644)
            os.replace(path + ".new", path)
        except OSError:
            pass

    def _front(self, now, began):
        """The console of the start (its logo, its messages) is in front, and this one is to come there: when there is
        something to show that does not pass by itself within moments (the dashboard; that there will be none, as on a
        unit without a callsign), at once when nobody can see either, and after START_HOLD whatever there is."""
        said = self.mode == "live" or (self.mode == "fallback" and not self.settling and self.why not in PASSES)
        if not (said or self.mode == "dark" or not 0 <= now - began < START_HOLD):
            return
        self.taking = False
        ok = self.con.activate(int(self.con.name[3:])) if re.fullmatch(r"tty[1-9][0-9]?", self.con.name) else False
        self.counts["front_asked"] += 1
        log("the screen: %s %s" % (self.con.name, "comes to the front" if ok else "could not be brought to the front"))
        self.seen_at = None

    def start(self):
        self.began, self.started = time.monotonic(), False
        self.con.begin()
        self.con.share()
        self.taking = bool(self.con.name) and self.con.active() == "tty1"
        if self.taking:
            self.logo, self.logo_until = os.path.exists(self.env.p(LOGO_PID)), self.began + LOGO_WATCH

    def turn(self, limit=None):
        """One round: look, draw, tell, and wait for a key, an answer or the time. False when the terminal is gone."""
        con, now = self.con, time.monotonic()
        self.see(now)
        self.pull(now)
        self.decide(now)
        self.work(now)
        self.draw(now)
        if self.taking:
            self._front(now, self.began)
        self.tell(now, not self.started and not self.taking)
        if not self.started and not self.taking:
            self.started = True
            notify("READY=1")
        wait = TICK[self.mode]
        if self.mode == "live" and self.audio.got is not None and self.audio.got["state"] == "ok":
            wait = TICK_METER
        if self.settling:
            wait = min(wait, 0.1)                       # the dashboard is about to come: looked for often, for a moment
        if self.soon:
            wait, self.soon = 0.05, False
        if self.keys.waiting():
            wait = min(wait, hdmikeys.ESC_WAIT)
        if limit is not None:
            wait = min(wait, limit)
        fds = [con.fd_in, self.jobs.rd] + ([self.gate.fileno()] if self.gate.fileno() is not None else [])
        try:
            ready = select.select(fds, [], [], wait)[0]
        except InterruptedError:
            return True
        except (OSError, ValueError):
            ready = []
        now = time.monotonic()
        if con.fd_in in ready:
            data = con.read()
            if data is None:
                log("the screen: the terminal is gone")
                return False
            if data:
                self.typed(data, now)
        for key in self.keys.poll(now):
            if self.mode in ("fallback", "live"):
                self._key(key, now, self.con.held(), True)
        if self.gate.fileno() is not None and self.gate.fileno() in ready:
            self.gate.readable(now)
        return True

    def finish(self):
        con = self.con
        self.stop = True
        self.gate.close()                               # the keys are off, and their connection is closed, before anything else
        if self.unit.feed is not None:
            self.unit.feed.stop()
        con.write(self.painter.end())
        if con.real and con.active() == con.name:
            con.activate(1)                             # the console of the start is in front again, as before this ran
        con.end()
        self.mode, self.why = "stopped", ""
        self.tell(time.monotonic(), True)

    def run(self):
        self.start()
        try:
            while not self.stop:
                if not self.turn():
                    return 1
            return 0
        finally:
            self.finish()


def probe(env):
    """What the kernel knows of displays, consoles and keyboards: each for itself. Reads only."""
    conns, fb = connectors(env), framebuffer(env)
    active = (read_text(env.p("/sys/class/tty/tty0/active"), 32) or "").strip()
    out = {"v": 1,
           "connectors": [{"name": c[0], "status": c[1], "enabled": c[2], "edid_bytes": c[3], "modes": c[4]} for c in conns],
           "framebuffer": "%dx%d" % fb if fb else "", "picture_possible": visible(conns, fb),
           "console_in_front": active,
           "console_driver": [(read_text("%s/%s/name" % (env.p("/sys/class/vtconsole"), n), 64) or "").strip() + ":" +
                              (read_text("%s/%s/bind" % (env.p("/sys/class/vtconsole"), n), 8) or "").strip()
                              for n in sorted(os.listdir(env.p("/sys/class/vtconsole"))) if n.startswith("vtcon")] if os.path.isdir(env.p("/sys/class/vtconsole")) else [],
           "font_for_it": hs.pick_font(*fb)[0] if fb else "",
           "keyboards": keyboards(env),
           "blank_after_s": (read_text(env.p("/sys/module/kernel/parameters/consoleblank"), 16) or "").strip()}
    sys.stdout.write(json.dumps(out, indent=1) + "\n")
    return 0


def main():
    env = Env(test_root("smartspot-hdmi"))
    if sys.argv[1:] == ["--probe"]:
        return probe(env)
    if sys.argv[1:]:
        sys.stderr.write(__doc__.split("\n\n")[-1] + "\n")
        return 2
    if not os.isatty(0) or not os.isatty(1):
        sys.stderr.write("smartspot-hdmi: this runs on a terminal (smartspot-hdmi.service gives it one)\n")
        return 1
    screen = Hdmi(env, Console(env))

    def on_stop(_n, _f):
        screen.stop = True

    def on_winch(_n, _f):
        screen.winch = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    signal.signal(signal.SIGHUP, on_stop)
    signal.signal(signal.SIGWINCH, on_winch)
    signal.set_wakeup_fd(screen.jobs.wr, warn_on_full_buffer=False)
    try:
        return screen.run()
    except Exception as e:          # pylint: disable=broad-except
        log("smartspot-hdmi: %s: %s" % (type(e).__name__, str(e)[:200]))
        return 1
