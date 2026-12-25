#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The screen on HDMI as a whole: the real programs (hdmi.py, hdmigate.py,
hdmiaccess.py and their launchers) on a terminal that can be looked at, with
stand-ins for everything they talk to.

    the terminal            a pty, and hdmifix.Vt for what is on it
    the setup service       Controller: a socket in the test's own directory
                            that answers the three requests the screen makes
    the hotspot program     Hotspot: a WebSocket on the loopback, on a port
                            the kernel picks, that answers the handshake as
                            src/control.c does, says a made-up state, writes
                            down every message that reaches it and keys nothing
    the kernel              files in the test's directory that say what
                            /sys says of displays and consoles
    setfont                 a stand-in in the test directory's bin

What is asked: the keys at the unit's own screen work the hotspot without the
setup code, which is asked for nowhere and compared nowhere; they are on only
on the unit's console, in front, with a monitor that says what it is and a
dashboard of now, and off at once otherwise, with their connection closed and
nothing kept to be done later; a key can ask only what is written down in
hdmigate.py, once, and only when it is that key; nothing is done by itself;
the picture is what anybody gets, on a connection of its own; the setup code
gets from the setup service's notes to the display and nowhere else, and only
on a unit nobody has set up; without a display nobody is asked anything; the
dashboard comes and goes by itself.

Where this runs. It opens sockets and starts the package's own programs, so
like every such suite it runs in the tests container without a network
(image/tests/run) and is skipped anywhere else. One exception, for the bench:

    SMARTSPOT_HDMI_BENCH=fixtures-only python3 -I -B image/tests/test_hdmi.py

runs it on the machine itself, on purpose and by name: on the unit whose
screen this is. It still reaches nothing of that unit: the programs run on a
test directory (env.test_root(): their search path is that directory's bin,
their files are under it), and every connection made in this process is
checked against the stand-ins' own addresses (Tripwire): the hotspot program's
real control port and the setup service's real socket are refused, and that
would fail the test. Every code, callsign and address here is made up.
"""
import base64
import fcntl
import hashlib
import json
import os
import pty
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)                                            # python3 -I: say where the tests are
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))

import hdmifix                                                      # noqa: E402  pylint: disable=wrong-import-position
from hdmifix import CODE, PASSPHRASE, Vt                            # noqa: E402  pylint: disable=wrong-import-position
from support import Bench                                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import dash, factory, hdmi, hdmiaccess, hdmigate, hdmikeys   # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.env import TEST_MARK, Env                      # noqa: E402  pylint: disable=wrong-import-position

BIN = os.path.join(os.path.dirname(HERE), "setup", "bin")
BENCH = "SMARTSPOT_HDMI_BENCH"
PROBE_KEY = "c21hcnRzcG90LXNldHVwLQ=="      # dash.answers(): is the control port there?
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def where():
    """"" when this may run here, otherwise why not (support.sandbox(), and the one exception above)."""
    if os.environ.get(BENCH) == "fixtures-only":
        return ""
    if not (os.path.exists("/run/.containerenv") or os.path.exists("/.dockerenv")):
        return "not in a container (image/tests/run starts one; on the bench: %s=fixtures-only)" % BENCH
    try:
        nets = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return "cannot see which networks this container has"
    return "" if nets == ["lo"] else "this container has a network (it is to be started with --network none)"


WHY = where()


class Tripwire:
    """Every connection this process makes goes to a stand-in, or it is not made."""
    ports, roots, broken, real = set(), [], [], None

    @classmethod
    def install(cls):
        if cls.real is not None:
            return
        cls.real = socket.socket.connect

        def connect(sock, address):
            if isinstance(address, tuple):
                good = address[0] == "127.0.0.1" and address[1] in cls.ports
            else:
                path = os.fsdecode(address)
                good = any(path.startswith(root + "/") for root in cls.roots)
            if not good:
                cls.broken.append(repr(address))
                raise ConnectionRefusedError("the tests connect to their stand-ins only, not to %r" % (address,))
            return cls.real(sock, address)

        socket.socket.connect = connect


def slurp(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def put(path, data=b""):
    with open(path, "wb") as f:
        f.write(data)


def make_root(tc):
    """A directory that stands for a unit: marked as one, with what the kernel and the setup service would have there."""
    root = tempfile.mkdtemp(prefix="smartspot-hdmi-test-")
    tc.addCleanup(shutil.rmtree, root, True)
    for d in ("/bin", "/boot/firmware", "/run/smartspot-setup", "/run/smartspot-hdmi", "/run/issue.d", "/etc", "/proc/bus/input",
              "/sys/class/drm/card0-HDMI-A-1", "/sys/class/drm/card0-HDMI-A-2", "/sys/class/drm/card0-Writeback-1", "/sys/class/drm/version",
              "/sys/class/graphics/fb0", "/sys/class/tty/tty0", "/sys/class/vtconsole/vtcon0", "/sys/module/kernel/parameters",
              hdmi.hs.FONT_DIR):
        os.makedirs(root + d)
    files = {"/" + TEST_MARK: "a directory that stands for a SmartSPOT in the tests\n", "/boot/firmware/config.txt": "[all]\n",
             "/boot/firmware/SMARTSPOT-ACCESS.txt": "SmartSPOT setup\r\n(a stand-in: the tests never read this file)\r\n",
             "/etc/smartspot-hdmi-test-tty": "tty7\n", "/sys/class/tty/tty0/active": "tty7\n",
             "/sys/class/drm/card0-HDMI-A-2/status": "disconnected\n", "/sys/class/drm/card0-HDMI-A-2/enabled": "disabled\n",
             "/sys/class/drm/card0-Writeback-1/status": "unknown\n", "/sys/class/vtconsole/vtcon0/name": "(S) dummy device\n",
             "/sys/class/vtconsole/vtcon0/bind": "1\n", "/sys/module/kernel/parameters/consoleblank": "0\n",
             "/proc/bus/input/devices": ('I: Bus=0003 Vendor=0000 Product=0000 Version=0111\nN: Name="Made-up Keyboard"\nH: Handlers=sysrq kbd leds event2 \n'
                                         "B: EV=120013\nB: KEY=1000000000007 ff9f207ac14057ff febeffdfffefffff fffffffffffffffe\n\n"
                                         'I: Bus=0019 Vendor=0000 Product=0000 Version=0000\nN: Name="vc4-hdmi-0"\nH: Handlers=kbd event0 \n'
                                         "B: EV=100003\nB: KEY=10000000000000 0\n\n"),
             "/bin/setfont": "#!/bin/sh\necho \"$@\" >> \"$0.calls\"\nexit 0\n"}
    for path, text in files.items():
        with open(root + path, "w", encoding="utf-8") as f:
            f.write(text)
    os.chmod(root + "/bin/setfont", 0o755)
    chars = "".join(chr(c) for c in range(32, 127)) + "".join(ch for ch, _other in hdmi.hs.GLYPHS.values())
    for name, _w, _h in hdmi.hs.FONTS:
        with open("%s%s/%s.psf.gz" % (root, hdmi.hs.FONT_DIR, name), "wb") as f:
            f.write(hdmifix.psf2(sorted(set(chars))))
    display(root, True)
    return root


def display(root, there, fb="1920,1080"):
    """What the kernel says: a display on the first HDMI connector, or none; and what the console is drawn on."""
    d = root + "/sys/class/drm/card0-HDMI-A-1"
    for name, text in (("status", "connected\n" if there else "disconnected\n"), ("enabled", "enabled\n" if there else "disabled\n"),
                       ("modes", "1920x1080\n1280x720\n" if there else "")):
        with open(d + "/" + name, "w", encoding="ascii") as f:
            f.write(text)
    with open(d + "/edid", "wb") as f:
        f.write(b"\0\xff\xff\xff\xff\xff\xff\0" + b"\0" * 120 if there else b"")
    path = root + "/sys/class/graphics/fb0/virtual_size"
    if fb:
        with open(path, "w", encoding="ascii") as f:
            f.write(fb + "\n")
    elif os.path.exists(path):
        os.unlink(path)


def note(root, name, text, mode=0o600):
    path = root + "/run/issue.d/" + name
    if os.path.lexists(path):
        os.unlink(path)
    if text is not None:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, mode)


class Controller:
    """A stand-in for the setup service's socket: the three requests the screen makes, and what was asked. To compare
    a setup code ("claim-check") is not one of them: asked that, it writes it down as something the screen has no
    business asking, and every test fails on it."""

    def __init__(self, root):
        self.path = root + "/run/smartspot-setup/control.sock"
        self.status, self.buttons, self.first_open = hdmifix.status(), hdmifix.buttons(), False
        self.pages_there = True                         # a page of the unit can be reached: Shut down… is offered on it
        self.asked, self.unknown, self.silent, self.lock = [], [], False, threading.Lock()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(2)
                data = b""
                while b"\n" not in data and len(data) < 65536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                req = json.loads(data.decode("utf-8"))
                with self.lock:
                    self.asked.append(req)
                    ans = None if self.silent else self._answer(req)
                if ans is not None:
                    conn.sendall(json.dumps(ans).encode() + b"\n")
            except (OSError, ValueError):
                pass
            finally:
                conn.close()

    def _answer(self, req):
        op = req.get("op")
        if op == "status" and sorted(req) == ["op"]:
            return {"ok": True, "status": json.loads(json.dumps(self.status))}
        if op == "buttons-get" and sorted(req) == ["op"]:
            return json.loads(json.dumps(self.buttons))
        if op == "first-off-get" and sorted(req) == ["op"]:
            return {"ok": True, "open": self.first_open is True and self.pages_there, "as_made": self.first_open}
        self.unknown.append(req)
        return {"ok": False, "error": "Bad request"}

    def ops(self):
        with self.lock:
            return [r.get("op") for r in self.asked]

    def close(self):
        self.sock.close()


def sframe(obj):
    data = json.dumps(obj).encode()
    n = len(data)
    return (bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + struct.pack(">H", n)) + data


class Hotspot:
    """A stand-in for smartspotd's control port, on the loopback. It keys nothing; there is no radio here."""

    def __init__(self):
        self.state, self.lock = hdmifix.state(), threading.Lock()
        self.frames, self.conns, self.faults, self.pongs = [], [], [], 0
        self.errors, self.mute, self.metering, self.up, self.stall = {}, set(), False, True, set()
        self.state_of = {}                              # handshake key -> the state it says to connections made with that key
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        key = ""
        try:
            conn.settimeout(5)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 4096:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"sec-websocket-key:"):
                    key = line.split(b":", 1)[1].strip().decode()
            if not self.up or key in self.stall:
                return
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            with self.lock:                             # written down here before the other side knows that it is connected
                self.conns.append((key, conn))
                conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % accept).encode()
                             + sframe(hdmifix.HELLO) + sframe(self.state_of.get(key, self.state)))
            conn.settimeout(None)
            buf = head.split(b"\r\n\r\n", 1)[1]
            while True:
                while len(buf) >= 2:
                    n, off = buf[1] & 0x7F, 2
                    if n == 126:
                        if len(buf) < 4:
                            break
                        n, off = struct.unpack(">H", buf[2:4])[0], 4
                    if not buf[1] & 0x80:
                        self.faults.append("a message that is not masked, as one of a client must be")
                        return
                    if len(buf) < off + 4 + n:
                        break
                    mask, data = buf[off:off + 4], buf[off + 4:off + 4 + n]
                    data, op, buf = bytes(c ^ mask[i & 3] for i, c in enumerate(data)), buf[0] & 0x0F, buf[off + 4 + n:]
                    if op == 0x8:
                        return
                    if op == 0xA:
                        with self.lock:
                            self.pongs += 1
                    elif op == 0x1:
                        self._said(key, conn, json.loads(data.decode("utf-8")))
                    else:
                        self.faults.append("a message of kind %d" % op)
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.conns = [c for c in self.conns if c[1] is not conn]
            conn.close()

    def _said(self, key, conn, m):
        with self.lock:
            self.frames.append((key, m))
            cmd = m.get("cmd")
            if cmd == "meter":
                if self.metering:
                    conn.sendall(sframe({"type": "meter", "rate": 16000, "out": {"state": "idle"},
                                         "in": {"state": "ok", "peak_db": -9.0, "rms_db": -23.0, "clipped": 0, "carrier": True, "bands": [-60.0] * dash.METER_IN}}))
                return
            if cmd is None or cmd in self.mute:
                return
            if cmd in self.errors:
                conn.sendall(sframe({"id": m.get("id"), "ok": False, "error": self.errors[cmd]}))
            else:
                conn.sendall(sframe({"id": m.get("id"), "ok": True, "result": self.state_of.get(key, self.state) if cmd == "get_state" else {}}))

    def said(self, key=None):
        """The messages that reached it, of all connections or of those made with this handshake key."""
        with self.lock:
            return [m for k, m in self.frames if key is None or k == key]

    def keys(self):
        with self.lock:
            return sorted(k for k, _c in self.conns)

    def push(self, obj, raw=None):
        with self.lock:
            for _k, conn in self.conns:
                try:
                    conn.sendall(raw if raw is not None else sframe(obj))
                except OSError:
                    pass

    def drop(self):
        """It goes away: every connection is closed, as when the program is started again."""
        with self.lock:
            for _k, conn in self.conns:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        self.sock.close()
        self.drop()


class Term:
    """A terminal: a pty, and what is on it."""

    def __init__(self, rows=33, cols=120):
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        os.set_blocking(self.master, False)
        self.path, self.vt, self.raw = os.ttyname(self.slave), Vt(rows, cols), b""

    def pump(self):
        while True:
            try:
                data = os.read(self.master, 65536)
            except (BlockingIOError, OSError):
                return
            if not data:
                return
            self.raw += data
            self.vt.feed(data)

    def type(self, data):
        os.write(self.master, data)

    def close(self):
        fds, self.master, self.slave = (self.master, self.slave), -1, -1       # once: the numbers are somebody else's afterwards
        for fd in fds:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass


class Inetd:
    """What smartspot-hdmi-access.socket does: for every connection the real program, with the connection as its input."""

    def __init__(self, root, tty):
        self.root, self.tty, self.runs, self.said, self.path = root, tty, 0, [], root + hdmi.ACCESS_SOCKET
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            r = access(self.root, self.tty, conn)
            self.runs += 1
            self.said.append(r.stderr)
            conn.close()

    def close(self):
        if self.path:
            self.sock.close()
            if os.path.lexists(self.path):
                os.unlink(self.path)
            self.path = ""


def access(root, tty, conn, *more):
    return subprocess.run([sys.executable, "-I", "-B", os.path.join(BIN, "smartspot-hdmi-access"), tty, *more], stdin=conn.fileno(),
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False, timeout=30, text=True,
                          env={"SMARTSPOT_SETUP_TEST_ROOT": root, "PATH": root + "/bin"})


@unittest.skipIf(WHY, WHY)
class Fixture(unittest.TestCase):
    def setUp(self):
        Tripwire.install()
        self.root = make_root(self)
        self.ctl, self.hot = Controller(self.root), Hotspot()
        self.addCleanup(self.ctl.close)
        self.addCleanup(self.hot.close)
        self.assertNotEqual(self.hot.port, 9999)
        self.ctl.status["dashboard"] = "127.0.0.1:%d" % self.hot.port
        Tripwire.ports.add(self.hot.port)
        Tripwire.roots.append(self.root)
        self.env = Env(self.root)
        self.logs = []
        for target, name, value in ((hdmi, "log", self.logs.append), (hdmi, "SEE_EVERY", 0.05), (hdmi, "READY_AGE", 0.2), (hdmi, "DARK_AFTER", 0.3),
                                    (hdmi, "GRACE", 0.8), (hdmi, "STATUS_EVERY", {"live": 0.3, "fallback": 0.2}), (dash, "FEED_RETRY", 0.1)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.nothing_else_was_reached)

    def nothing_else_was_reached(self):
        self.assertEqual(Tripwire.broken, [], "something was reached that is no stand-in")
        self.assertEqual(self.ctl.unknown, [], "the setup service was asked something the screen has no business asking")
        self.assertEqual(self.hot.faults, [])
        self.assertTrue(set(self.ctl.ops()) <= {"status", "buttons-get", "first-off-get"}, "and never for the setup code to be compared")
        for m in self.hot.said():
            self.assertNotIn(CODE, json.dumps(m))
        self.assertTrue(all(k in (dash.FEED_KEY, hdmigate.KEY, PROBE_KEY) for k, _m in self.hot.frames))

    def wait(self, cond, what, limit=10.0, step=None):
        end = time.monotonic() + limit
        while not cond():
            if time.monotonic() > end:
                self.fail("not within %g s: %s" % (limit, what))
            if step:
                step()
            else:
                time.sleep(0.01)


@unittest.skipIf(WHY, WHY)
class TheKeysAndTheCommands(Fixture):
    """hdmigate.py with the two stand-ins: no terminal."""

    def look(self):
        return ("127.0.0.1", self.hot.port), ""

    def on(self):
        """A Gate whose keys are on, with its connection."""
        g, now = hdmigate.Gate(), time.monotonic()
        g.open(now)
        serial = g.wants(now)
        g.connected(serial, hdmigate.connect(self.look), now)
        self.assertIsNotNone(g.sock)
        self.addCleanup(g.close)
        return g

    def answers(self, g, n=1, limit=5.0):
        """Wait for n answers of the hotspot program, and give them."""
        out, end = [], time.monotonic() + limit
        while len(out) < n and time.monotonic() < end:
            g.readable(time.monotonic())
            g.tick(time.monotonic())
            out += g.take()
            time.sleep(0.01)
        return out

    def test_while_the_keys_are_off_nothing_can_be_asked(self):
        g, now = hdmigate.Gate(), time.monotonic()
        self.assertIsNone(g.on, "off, until hdmi.py says otherwise")
        self.assertIsNone(g.wants(now), "off: no connection is made")
        for name in hdmigate.ACTIONS:
            self.assertEqual(g.act(name, now), (False, "the keys are off"))
        b = hdmifix.buttons()["buttons"][0]
        self.assertEqual(g.select(b, 1, now), (False, "the keys are off"))
        g.connected(1, None, now)
        self.assertIsNone(g.sock)
        time.sleep(0.2)
        self.assertEqual(self.hot.keys(), [], "nothing was connected")
        self.assertEqual(self.hot.said(), [])
        self.assertEqual(g.sent, 0)
        self.assertFalse(g.close(), "and off again is nothing")

    def test_on_asks_nothing_by_itself(self):
        g = self.on()
        self.wait(lambda: g.readable(time.monotonic()) or g.full is not None, "the state that comes when the connection opens")
        for _ in range(20):
            g.readable(time.monotonic())
            g.tick(time.monotonic())
            time.sleep(0.01)
        self.assertEqual(self.hot.said(hdmigate.KEY), [], "connected, and not a word: the hotspot program is asked something by a key and by nothing else")
        self.assertEqual((g.sent, g.take(), g.pending), (0, [], {}))
        self.assertEqual(self.ctl.ops(), [], "and the setup service is no part of it at all")

    def test_a_connection_that_was_made_for_another_time_is_closed(self):
        g, now = hdmigate.Gate(), time.monotonic()
        n = g.open(now)
        self.assertEqual(g.open(now), n, "on, and on again, is the same time")
        got = hdmigate.connect(self.look)
        self.assertTrue(g.close())                      # ... before the connection was there
        g.connected(n, got, now)
        self.assertIsNone(g.sock)
        self.wait(lambda: self.hot.keys() == [], "the connection is closed")
        self.assertEqual(g.act("park", now), (False, "the keys are off"))
        n2 = g.open(now)                                # on again: another time, and what was made for the first one is not its connection
        self.assertNotEqual(n2, n)
        g.connected(n, hdmigate.connect(self.look), now)
        self.assertIsNone(g.sock)
        self.wait(lambda: self.hot.keys() == [], "that one is closed too")
        self.assertEqual(g.act("park", now), (False, "the hotspot program does not answer right now"))
        self.assertEqual(self.hot.said(), [])

    def test_the_setup_code_is_no_part_of_it(self):
        """Nothing here can compare a setup code, sign anybody in, or keep a session: there is nothing of the kind."""
        for name in ("check", "SESSION_IDLE", "SESSION_MAX", "TRIES"):
            self.assertFalse(hasattr(hdmigate, name), name)
        for name in ("sign_in", "sign_out", "session", "may_try", "alive", "touch", "left", "tries"):
            self.assertFalse(hasattr(hdmigate.Gate(), name), name)
        for name in ("hdmigate.py", "hdmi.py", "hdmiview.py", "hdmikeys.py", "hdmiscreen.py"):
            text = slurp(os.path.join(os.path.dirname(HERE), "setup", "smartspot_setup", name))
            for word in ("claim-check", "claim_check", "getpass", "PROMPT", "sign_in", "session"):
                self.assertNotIn(word, text, "%s: %s" % (name, word))
        g = self.on()
        self.assertEqual(g.act("park", time.monotonic()), (True, ""))
        self.assertEqual(len(self.answers(g)), 1)
        self.assertEqual(self.ctl.ops(), [], "the setup service was asked nothing")

    def test_what_a_key_sends_is_what_is_written_down(self):
        g = self.on()
        want = []
        for n, (name, cmd) in enumerate((("park", {"cmd": "park"}), ("lock", {"cmd": "lock"}), ("exclusive", {"cmd": "lock", "kind": "hard"}),
                                         ("speak_ip", {"cmd": "feature", "action": "speak_ip"}), ("version", {"cmd": "feature", "action": "announce_version"}),
                                         ("monitors", {"cmd": "feature", "action": "announce_monitor_list"}), ("refresh", {"cmd": "get_state"})), 1):
            self.assertEqual(g.act(name, time.monotonic()), (True, ""))
            want.append(dict(cmd, id="h%d" % n))
            self.assertEqual(len(self.answers(g)), 1, name)
        self.assertEqual(self.hot.said(hdmigate.KEY), want, "these messages, word for word, and no other")
        self.assertEqual(set(hdmigate.ACTIONS), {"park", "lock", "exclusive", "speak_ip", "version", "monitors", "refresh"})
        for name in ("manual_id", "tune", "ptt", "tx", "key", "test_tone", "tone", "parrot", "mute", "unmute", "reconnect", "listen", "monitor", "set",
                     "config", "save", "settings", "reboot", "halt", "poweroff", "shutdown", "restart", "raw", "cmd", "select", "get_state", "", None):
            with self.subTest(name=name), self.assertRaises(KeyError):
                g.act(name, time.monotonic())
        self.assertEqual(len(self.hot.said(hdmigate.KEY)), 7)
        self.assertEqual(g.sent, 7)
        # what is written down: these commands of the hotspot program, and of "feature" these three things to say
        said = sorted(json.dumps(c, sort_keys=True) for _label, c in hdmigate.ACTIONS.values())
        self.assertEqual(said, sorted(json.dumps(c, sort_keys=True) for c in (
            {"cmd": "park"}, {"cmd": "lock"}, {"cmd": "lock", "kind": "hard"}, {"cmd": "get_state"}, {"cmd": "feature", "action": "speak_ip"},
            {"cmd": "feature", "action": "announce_version"}, {"cmd": "feature", "action": "announce_monitor_list"})))

    def test_a_button_is_selected_as_the_page_selects_it(self):
        g, b = self.on(), hdmifix.buttons()["buttons"]
        self.assertEqual(g.select(b[0], 1, time.monotonic()), (True, ""))
        self.assertEqual(self.answers(g), [("Parrot", True, "")])
        self.assertEqual(self.hot.said(hdmigate.KEY)[-1], {"cmd": "select", "slot": 1, "link": "svxlink", "dest": "svx.test.example", "target": 9990, "id": "h1"})
        call = dict(b[0], title="Club", link="echolink", dest="EchoLink", target=0, call="ON0TST-L")
        self.assertEqual(g.select(call, 6, time.monotonic()), (True, ""))
        self.answers(g)
        self.assertEqual(self.hot.said(hdmigate.KEY)[-1], {"cmd": "select", "slot": 6, "link": "echolink", "dest": "EchoLink", "call": "ON0TST-L", "id": "h2"})
        for bad, slot in ((dict(b[0], by="alias"), 1), (b[0], None), (b[0], -1), (b[0], 10), (b[0], True), (dict(b[0], target="9990"), 1),
                          (dict(b[0], target=-1), 1), (dict(b[0], target=True), 1), (dict(b[0], target=1 << 40), 1)):
            self.assertEqual(g.select(bad, slot, time.monotonic()), (False, "this button cannot be used"))
        self.assertEqual(len(self.hot.said(hdmigate.KEY)), 2, "what is no button as the unit saves them is not sent")

    def test_one_thing_at_a_time_and_what_came_of_it(self):
        g = self.on()
        self.hot.mute.add("park")
        self.assertEqual(g.act("park", time.monotonic()), (True, ""))
        self.assertEqual(g.act("park", time.monotonic()), (False, "it was asked a moment ago and has not answered yet"))
        self.assertEqual(len(self.hot.said(hdmigate.KEY)) or self.wait(lambda: self.hot.said(hdmigate.KEY), "it arrives") or 1, 1)
        self.assertEqual(g.act("lock", time.monotonic()), (True, ""), "another thing is another thing")
        self.assertEqual(self.answers(g), [("Lock", True, "")])
        g.tick(time.monotonic() + hdmigate.REPLY_WAIT + 0.1)
        self.assertEqual(g.take(), [("Park", False, "the hotspot program did not answer")])
        self.hot.mute.clear()
        self.hot.errors["park"] = "selection is locked \x1b[2J"
        self.assertEqual(g.act("park", time.monotonic()), (True, ""))
        self.assertEqual(self.answers(g), [("Park", False, "selection is locked [2J")], "what it says is text, not a command to the console")
        self.assertEqual([m["cmd"] for m in self.hot.said(hdmigate.KEY)], ["park", "lock", "park"])
        self.hot.push({"id": "h999", "ok": True})
        self.hot.push({"id": 7, "ok": True})
        self.hot.push({"type": "talker", "active": True})
        self.assertEqual(self.answers(g, 1, 0.3), [], "an answer to nothing is nothing")

    def test_the_whole_state_tells_where_a_button_leads(self):
        g = self.on()
        self.wait(lambda: g.readable(time.monotonic()) or g.full is not None, "the state that comes when the connection opens")
        self.assertEqual(g.full, [{"slot": 1, "link": "svxlink", "dest": "svx.test.example"}, {"slot": 2, "link": "brandmeister", "dest": "BrandMeister"},
                                  {"slot": 4, "link": "dstar", "dest": "REF001 ref.test.example port 20001"}])
        self.hot.state = hdmifix.state(links=[{"slot": 3, "link": "svxlink", "dest": "svx.test.example"}, {"slot": 2}])
        g.act("refresh", time.monotonic())
        self.answers(g)
        self.assertEqual(g.full, [{"slot": 3, "link": "svxlink", "dest": "svx.test.example"}, {"slot": 2}])
        self.assertIsNone(hdmigate.links_of(None))
        self.assertIsNone(hdmigate.links_of({"links": "x"}))
        self.assertEqual(hdmigate.links_of({"links": [7, {"slot": "x", "link": 5}]}), [{"slot": -1}])

    def test_off_closes_the_connection_and_forgets_what_was_asked(self):
        g = self.on()
        self.hot.mute.update(("park", "lock"))
        self.assertEqual(g.act("park", time.monotonic()), (True, ""))
        self.assertEqual(g.act("lock", time.monotonic()), (True, ""))
        self.wait(lambda: len(self.hot.said(hdmigate.KEY)) == 2, "they arrive")
        self.assertEqual(len(g.pending), 2)
        self.assertTrue(g.close())
        self.assertEqual((g.sock, g.pending, g.said, g.full, g.on), (None, {}, [], None, None))
        self.wait(lambda: hdmigate.KEY not in self.hot.keys(), "the connection is closed")
        self.assertEqual(g.act("park", time.monotonic()), (False, "the keys are off"))
        g.tick(time.monotonic() + hdmigate.REPLY_WAIT + 1)
        self.assertEqual(g.take(), [], "what was asked before is not said later: not that it failed, not that it was done")
        self.hot.mute.clear()
        now = time.monotonic()                          # on again: a new connection, and not a word on it
        g.open(now)
        g.connected(g.wants(now), hdmigate.connect(self.look), now)
        self.assertIsNotNone(g.sock)
        self.assertEqual(self.answers(g, 1, 0.5), [])
        self.assertEqual([m["cmd"] for m in self.hot.said(hdmigate.KEY)], ["park", "lock"], "nothing is asked again when the keys come back")
        self.assertEqual(g.act("lock", time.monotonic()), (True, ""), "and a key that is pressed then is asked then")
        self.assertEqual(self.answers(g), [("Lock", True, "")])

    def test_the_hotspot_program_goes_away_and_comes_back(self):
        g = self.on()
        self.hot.mute.add("park")
        g.act("park", time.monotonic())
        self.wait(lambda: self.hot.said(hdmigate.KEY), "it arrives")
        self.hot.drop()
        self.assertEqual(self.answers(g), [("Park", False, "the hotspot program went away before it answered")])
        self.assertIsNone(g.sock)
        self.assertIsNone(g.full)
        now = time.monotonic()
        self.assertEqual(g.act("lock", now), (False, "the hotspot program does not answer right now"))
        self.assertIsNone(g.wants(now), "not at once")
        serial = g.wants(now + hdmigate.RETRY[0] + 0.1)
        self.assertIsNotNone(serial)
        self.assertIsNone(g.wants(now + 60), "one try at a time")
        g.connected(serial, hdmigate.connect(self.look), time.monotonic())
        self.assertIsNotNone(g.sock)
        self.assertEqual(g.act("lock", time.monotonic()), (True, ""))
        self.assertEqual(self.answers(g), [("Lock", True, "")])
        self.hot.up = False
        self.hot.drop()
        self.answers(g, 1, 0.3)
        now = time.monotonic() + 2
        waits = []
        for _ in range(6):
            serial = g.wants(now)
            self.assertIsNotNone(serial)
            g.connected(serial, hdmigate.connect(self.look), now)
            waits.append(g.retry_at - now)
            now = g.retry_at + 0.01
        self.assertEqual(waits, sorted(waits), "it is tried again, ever more seldom")
        self.assertLessEqual(max(waits), hdmigate.RETRY[1])

    def test_a_heartbeat_is_answered_and_nothing_else_is_said(self):
        g = self.on()
        self.hot.push({"type": "ping"})
        self.hot.push(None, raw=b"\x89\x00")
        self.wait(lambda: g.readable(time.monotonic()) or (self.hot.pongs == 1 and self.hot.said(hdmigate.KEY)), "the two answers")
        self.assertEqual(self.hot.said(hdmigate.KEY), [{"type": "pong"}])
        self.hot.push(None, raw=b"\x81\x05not {")           # not JSON
        self.hot.push(None, raw=b"\x01\x02{}")              # a message in pieces: the control port never sends one
        self.wait(lambda: g.readable(time.monotonic()) or g.sock is None, "it is given up")
        self.assertEqual(len(self.hot.said(hdmigate.KEY)), 1)

    def test_a_message_is_small_and_masked(self):
        self.assertEqual(hdmigate.frame({"cmd": "park", "id": "h1"}), b'\x81\x98\x00\x00\x00\x00{"cmd":"park","id":"h1"}')
        self.assertEqual(hdmigate.frame({"x": "y" * 200})[:4], b"\x81\xfe\x00\xd0")
        with self.assertRaises(ValueError):
            hdmigate.frame({"x": "y" * 3000})


@unittest.skipIf(WHY, WHY)
class TheSetupAccess(Fixture):
    """hdmiaccess.py, the real program, started as its socket unit starts it: for one connection."""

    def setUp(self):
        super().setUp()
        self.term = Term()
        self.addCleanup(self.term.close)
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)

    def ask(self, tty=None, said=b'{"v":1}\n', *more):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            a.sendall(said)
            r = access(self.root, tty or self.term.path, b, *more)
            b.close()
            a.settimeout(5)
            try:
                data = a.recv(4096)
            except ConnectionResetError:                # it ended without reading what was said to it
                data = b""
        finally:
            a.close()
        self.term.pump()
        self.assertNotIn(CODE, data.decode(), "the answer never has the code")
        self.assertNotIn(PASSPHRASE, data.decode())
        self.assertNotIn(CODE, r.stderr)
        return r.returncode, json.loads(data.decode()) if data else None, r.stderr

    def shown(self):
        return self.term.vt.text()

    def test_the_code_is_shown_on_a_unit_nobody_has_set_up_and_on_no_other(self):
        cases = (
            # the setup service says; the note with the code; the note of the setup network; what is on the display
            (True, hdmifix.CODE_NOTE, None, "access", True, False),
            (True, hdmifix.CODE_NOTE, hdmifix.SETUP_NOTE, "access", True, True),
            (True, None, hdmifix.SETUP_NOTE, "access", False, True),
            (True, None, None, "safe", False, False),
            (False, hdmifix.CODE_NOTE, hdmifix.SETUP_NOTE, "safe", False, False),       # it has been set up
            (None, hdmifix.CODE_NOTE, hdmifix.SETUP_NOTE, "safe", False, False),        # the setup service does not say
            ("no", hdmifix.CODE_NOTE, hdmifix.SETUP_NOTE, "safe", False, False),        # ... or says something else
        )
        for n, (first, code, setup, want, has_code, has_pass) in enumerate(cases):
            with self.subTest(n=n, first=first):
                self.ctl.silent = first is None
                self.ctl.first_open = first
                note(self.root, "smartspot-code.issue", code)
                note(self.root, "smartspot-setup.issue", setup)
                self.term.vt = Vt(33, 120)
                rc, ans, _err = self.ask()
                self.assertEqual((rc, ans), (0, {"ok": True, "shown": want}))
                self.assertEqual(CODE in self.shown(), has_code)
                self.assertEqual(PASSPHRASE in self.shown(), has_pass)
                self.assertEqual(self.term.vt.unknown, [])
                if want == "safe":
                    self.assertIn("SMARTSPOT-ACCESS.txt", self.shown(), "where the code is, and not the code")
        self.assertEqual(set(self.ctl.ops()), {"first-off-get"}, "the setup service is asked that, and nothing else")

    def test_a_note_that_is_not_the_setup_services_own_is_not_shown(self):
        self.ctl.first_open = True
        path = self.root + "/run/issue.d/smartspot-code.issue"
        for what, make in (
                ("others can read it", lambda: note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE, 0o644)),
                ("it is a link", lambda: (note(self.root, "smartspot-code.issue", None), note(self.root, "elsewhere", hdmifix.CODE_NOTE),
                                          os.symlink(self.root + "/run/issue.d/elsewhere", path))),
                ("it is a directory", lambda: (note(self.root, "smartspot-code.issue", None), os.mkdir(path))),
                ("it says something else", lambda: (os.rmdir(path), note(self.root, "smartspot-code.issue", "\nsetup code %s\n" % CODE))),
                ("it says more", lambda: note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE + "and more\n")),
                ("it has what cannot be printed", lambda: note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE.replace(CODE, CODE + "\x1b[2J"))),
                ("it is far too long", lambda: note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE.replace(CODE, CODE * 100))),
                ("it is not text", lambda: put(path, b"\xff\xfe\n  setup code x\n\n"))):
            with self.subTest(what=what):
                make()
                self.term.vt = Vt(33, 120)
                rc, ans, _err = self.ask()
                self.assertEqual((rc, ans), (0, {"ok": True, "shown": "safe"}), what)
                self.assertNotIn(CODE, self.shown())
                self.assertEqual(self.term.vt.unknown, [])
                self.assertEqual(self.term.vt.cleared, 0)

    def test_it_writes_into_its_place_and_nowhere_else(self):
        self.ctl.first_open = True
        note(self.root, "smartspot-setup.issue", hdmifix.SETUP_NOTE)
        for rows, cols in ((33, 120), (25, 80), (36, 120), (67, 240), (16, 40)):
            with self.subTest(size=(rows, cols)):
                term = Term(rows, cols)
                self.addCleanup(term.close)
                for r in range(rows):
                    term.vt.cells[r] = [("#", 6, 0)] * cols
                term.vt.row, term.vt.col, term.vt.fg = 2, 3, 6
                a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
                a.sendall(b'{"v":1}\n')
                r = access(self.root, term.path, b)
                b.close()
                a.close()
                term.pump()
                self.assertEqual(r.returncode, 0, r.stderr)
                top, left, height, width = hdmiaccess.band_place(rows, cols)
                for row in range(rows):
                    for col in range(cols):
                        inside = top <= row < top + height and left <= col < left + width
                        self.assertEqual(term.vt.cells[row][col] != ("#", 6, 0), inside, "every cell of its place, and no other (%d, %d)" % (row, col))
                self.assertIn(CODE, term.vt.text())
                self.assertEqual(PASSPHRASE in term.vt.text(), 20 + len(PASSPHRASE) <= width, "whole, or not at all")
                self.assertEqual("(Wi-Fi SmartSPOT-TEST)" in term.vt.text(), 20 + len(PASSPHRASE) + 24 <= width)
                self.assertEqual((term.vt.row, term.vt.col, term.vt.fg), (2, 3, 6), "the cursor and the colours are as they were")
                self.assertEqual((term.vt.unknown, term.vt.cleared, term.vt.spilled), ([], 0, 0))
        term = Term(12, 60)
        self.addCleanup(term.close)
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        a.sendall(b'{"v":1}\n')
        r = access(self.root, term.path, b)
        b.close()
        self.assertEqual(json.loads(a.recv(4096).decode()), {"ok": False, "shown": None}, "a console too small for it: nothing is written")
        a.close()
        term.pump()
        self.assertEqual(term.raw, b"")

    def test_a_code_that_does_not_fit_is_not_shown_in_part(self):
        self.ctl.first_open = True
        long_code = "made-up-" + "x7" * 27 + "-end"                    # 66 characters: more than a code has, and than the place
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE.replace(CODE, long_code))
        term = Term(30, 80)
        self.addCleanup(term.close)
        rc, ans, _err = self.ask(term.path)
        term.pump()
        self.assertEqual((rc, ans), (0, {"ok": True, "shown": "safe"}))
        self.assertNotIn("made-up-x7", term.vt.text())
        self.assertIn("Its setup code is not on this screen.", term.vt.text())
        fits = "made-up-" + "x7" * 21 + "-end"                          # 54: just what the place has
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE.replace(CODE, fits))
        term.vt = Vt(30, 80)
        rc, ans, _err = self.ask(term.path)
        term.pump()
        self.assertEqual((rc, ans), (0, {"ok": True, "shown": "access"}))
        self.assertIn("Setup code        " + fits, term.vt.text())
        self.assertEqual(term.vt.spilled, 0)

    def test_whoever_asks_decides_nothing(self):
        self.ctl.first_open = False
        for said in (b'{"v":1,"top":0,"left":0,"height":33,"width":120,"tty":"/dev/tty1","show":"access","first":true}\n', b"anything\n", b"\n"):
            self.term.vt = Vt(33, 120)
            rc, ans, _err = self.ask(said=said)
            self.assertEqual((rc, ans), (0, {"ok": True, "shown": "safe"}))
            self.assertNotIn(CODE, self.shown())
            self.assertEqual(self.shown().split("\n")[0], "", "it is written where it belongs, whatever was said")
        rc, ans, _err = self.ask(said=b"no end of line")
        self.assertEqual((rc, ans), (1, None))
        rc, ans, err = self.ask(None, b'{"v":1}\n', "/dev/tty1")
        self.assertEqual((rc, ans), (2, None))
        self.assertIn("usage", err)

    def test_it_writes_to_a_console_and_to_nothing_else(self):
        self.ctl.first_open = True
        plain = self.root + "/run/a-file"
        put(plain)
        os.mkfifo(self.root + "/run/a-pipe")
        os.symlink(self.term.path, self.root + "/run/a-link")
        for path in (plain, self.root + "/run/a-pipe", self.root + "/run/a-link", self.root + "/run/nothing", "/dev/null", self.root):
            with self.subTest(path=path):
                rc, ans, _err = self.ask(path)
                self.assertEqual((rc, ans), (1, None))
        self.assertEqual(os.path.getsize(plain), 0)
        self.term.pump()
        self.assertEqual(self.term.raw, b"")
        real = Env()                                    # and as it runs on a unit: one of the kernel's consoles, by name and by what it is
        for path in ("/dev/null", "/dev/tty", "/dev/tty0", "/dev/tty64", "/dev/ttyS0", "/dev/pts/0", "/dev/tty7x", "/dev/../dev/tty7", "tty7", "/dev/console",
                     self.term.path, plain, "/dev/vcs7", "/dev/tty07"):
            with self.subTest(path=path), self.assertRaises(OSError):
                os.close(hdmiaccess.console(real, path))

    def test_when_it_ends_without_writing_it_says_why_and_never_what(self):
        """A unit's journal said "status=1" twelve times and nothing else. One line now says why and where it stopped;
        it has nothing of what is on the display, and the answer to who asked is as before: none."""
        self.ctl.first_open = True
        plain = self.root + "/run/a-file"
        put(plain)
        closed = Term()
        closed.close()
        for tty, said, why in ((plain, b'{"v":1}\n', "the console cannot be opened to write to: nothing is written (OSError)"),
                               (self.root + "/run/nothing", b'{"v":1}\n', "the console cannot be opened to write to: nothing is written (ENOENT)"),
                               (None, b"no end of line", "what was asked is not one line: nothing is written"),
                               (None, b"", "nothing was asked in time: nothing is written (TimeoutError)")):
            with self.subTest(why=why):
                rc, ans, err = self.ask(tty, said)
                self.assertEqual((rc, ans), (1, None))
                self.assertEqual(err, "<4>smartspot-hdmi-access: %s\n" % why)      # <4>: a warning, as systemd reads it
        os.chmod(self.term.path, 0)                     # a console that is not this user's to write: what a unit had
        self.addCleanup(os.chmod, self.term.path, 0o620)
        rc, ans, err = self.ask()
        self.assertEqual((rc, ans, err), (1, None, "<4>smartspot-hdmi-access: the console cannot be opened to write to: nothing is written (EACCES)\n"))
        os.chmod(self.term.path, 0o620)
        small = Term(10, 30)
        self.addCleanup(small.close)
        rc, ans, err = self.ask(small.path)
        self.assertEqual((rc, ans), (1, {"ok": False, "shown": None}))
        self.assertEqual(err, "<4>smartspot-hdmi-access: the console is too small for the lines: nothing is written\n")
        self.term.pump()
        self.assertEqual(self.term.raw, b"", "and nothing was written anywhere")
        rc, ans, err = self.ask()                       # and when it writes, it says nothing at all
        self.assertEqual((rc, ans, err), (0, {"ok": True, "shown": "access"}, ""))

    def test_a_fault_nobody_foresaw_is_said_by_its_kind_and_its_line_and_no_more(self):
        """What Python itself writes of a fault has no mark for the journal, and the helper's unit drops it: a unit would
        say "status=1" and nothing else. So that too is one marked line: the kind and the line, never what the fault says."""
        def fault():
            raise ValueError("what a fault says can hold what it worked on: %s" % CODE)
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        with open(w, "w", encoding="utf-8") as said, mock.patch.object(hdmiaccess, "run", fault), mock.patch.object(sys, "stderr", said):
            self.assertEqual(hdmiaccess.main(), 1)
        err = os.read(r, 4096).decode()
        self.assertRegex(err, r"\A<4>smartspot-hdmi-access: ended by a fault nobody foresaw: ValueError at line \d+ of test_hdmi\.py\n\Z")
        self.assertNotIn(CODE, err)
        with mock.patch.object(hdmiaccess, "run", lambda: 0):       # and what run() gives is what it gives
            self.assertEqual(hdmiaccess.main(), 0)

    def test_where_the_code_is_when_it_is_not_shown(self):
        self.ctl.first_open = False
        self.ask()
        self.assertIn("This unit has been set up: its setup code is not shown on this screen.", self.shown())
        self.assertIn("It is in SMARTSPOT-ACCESS.txt on the SD card", self.shown())
        self.assertIn("sudo smartspot-helper setup-code", self.shown())
        os.unlink(self.root + "/boot/firmware/SMARTSPOT-ACCESS.txt")
        self.term.vt = Vt(33, 120)
        self.ask()
        self.assertIn("SMARTSPOT-ACCESS.txt is not on the SD card yet", self.shown())
        os.unlink(self.root + "/boot/firmware/config.txt")
        self.term.vt = Vt(33, 120)
        self.ask()
        self.assertIn("cannot be looked at right now", self.shown())
        self.ctl.silent = True
        self.term.vt = Vt(33, 120)
        self.ask()
        self.assertIn("The setup service does not answer (yet)", self.shown())


class Rig:
    """The screen's own program in this process, on a pty, with the stand-ins."""

    def __init__(self, tc, rows=33, cols=120, mode=None):
        self.tc, self.term = tc, Term(rows, cols)
        if mode is not None:
            os.fchmod(self.term.slave, mode)            # the console as systemd hands it to the screen's user
        self.inetd = Inetd(tc.root, self.term.path)
        self.con = hdmi.Console(tc.env, self.term.slave, self.term.slave)
        self.h = hdmi.Hdmi(tc.env, self.con)
        self.h.start()
        self.closed = False
        tc.addCleanup(self.close)

    def close(self):
        if not self.closed:
            self.closed = True
            self.h.finish()
            self.inetd.close()
            self.term.close()

    def turn(self, n=1):
        for _ in range(n):
            self.tc.assertTrue(self.h.turn(0.02))
            self.term.pump()

    def until(self, cond, what, limit=10.0):
        self.tc.wait(cond, what + " (mode %s: %s)\n%s" % (self.h.mode, self.h.why, self.text()), limit, self.turn)

    def text(self):
        self.term.pump()
        return self.term.vt.text()

    def key(self, data, turns=3):
        """Press a key: what a console sends for it, in one piece."""
        self.term.type(data)
        time.sleep(0.02)
        self.turn(turns)

    def live(self):
        self.until(lambda: self.h.mode == "live", "the dashboard")
        self.turn()

    def keys_on(self):
        """The keys that work the hotspot are on, by themselves: with their connection, and the Buttons read."""
        self.until(lambda: self.h.gate.on is not None and self.h.gate.sock is not None and self.h.gate.full is not None and self.h.buttons is not None,
                   "the keys, their connection and the Buttons")
        self.turn()

    def front(self, name):
        """The console that is in front, as the kernel says it."""
        with open(self.tc.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write(name + "\n")

    def later(self, seconds=5.0):
        """As if that much time had passed since the keys that were pressed."""
        for k in self.h.once.seen:
            self.h.once.seen[k] -= seconds
        self.h.keys.quiet_at = None


@unittest.skipIf(WHY, WHY)
class TheWifiOfAUnit(Fixture):
    """From what NetworkManager says to what is on the display: the real controller on a simulated unit, the real screen."""
    NET, PSK = "Synthetic-Net", "synthetic-pass-1"

    def unit(self, **kw):
        b = Bench(self, **dict({"ethernet": True}, **kw))
        os.makedirs(b.dir + "/etc/smartspot-setup", exist_ok=True)
        with open(b.dir + factory.MARKER, "w", encoding="ascii") as f:
            f.write(factory.TEXT)
        os.chmod(b.dir + factory.MARKER, 0o644)
        return b

    def air(self, b, **kw):
        b.world.air[self.NET] = dict({"psk": self.PSK, "signal": 70, "dhcp": True, "security": "WPA2"}, **kw)

    def shown(self, b, rows=33, cols=120):
        """What the display has of that unit now; its notes for the screen are the ones the controller wrote."""
        st = b.status()
        self.assertNotIn(self.PSK, json.dumps(st), "the passphrase of a network the unit joined is in no answer")
        self.assertNotIn(b.c.net.ident["psk"], json.dumps(st))
        self.assertNotIn(b.c.net.claim, json.dumps(st))
        st.update(dashboard=self.ctl.status["dashboard"], hotspot="inactive")
        self.ctl.status, self.ctl.first_open = st, st["as_made"]
        for name in ("smartspot-code.issue", "smartspot-setup.issue"):
            note(self.root, name, slurp(b.dir + "/run/issue.d/" + name) if os.path.exists(b.dir + "/run/issue.d/" + name) else None)
        rig = Rig(self, rows, cols)
        rig.until(lambda: rig.h.fetched and rig.h.band_shown is not None, "the setup information")
        rig.turn(15)
        text = rig.text()
        held = "\n".join(self.logs) + repr(vars(rig.h)) + repr(vars(rig.h.unit)) + repr(rig.h.drawn.cells)
        rig.close()
        self.assertNotIn(self.PSK, text)
        for secret in (self.PSK, b.c.net.ident["psk"], b.c.net.claim):
            self.assertNotIn(secret, held, "the program that draws the screen never has it")
        return text

    def line(self, text, label):
        got = [x[21:] for x in text.split("\n") if x.startswith("   %-18s" % label)]
        return got[0].rstrip() if got else None

    def test_on_a_cable_with_no_wifi_joined(self):
        b = self.unit()
        b.world.cable = True
        b.boot()
        b.run(60)
        text = self.shown(b)
        self.assertIn("not connected: the unit is on its network cable", self.line(text, "Wi-Fi"))
        self.assertNotIn(b.c.net.ident["ssid"], text, "its setup network is not up: nobody is told to join it")
        self.assertNotIn(b.c.net.ident["psk"], text)
        self.assertIn(b.c.net.claim, text)

    def test_on_a_wifi_network(self):
        for cable in (False, True):
            with self.subTest(cable=cable):
                b = self.unit()
                self.air(b)
                b.world.cable = cable
                b.preset_wifi(self.NET, self.PSK)
                b.boot()
                b.run(90)
                st = b.status()
                self.assertEqual((st["wifi"]["state"], st["wifi"]["ssid"]), ("joined", self.NET))
                at = next(a for a in st["wifi"]["addresses"] if ":" not in a)
                text = self.shown(b)
                self.assertEqual(self.line(text, "Wi-Fi"), "joined %s, http://%s/" % (self.NET, at))
                self.assertNotIn(b.c.net.ident["psk"], text)
                self.ctl.asked.clear()

    def test_its_own_setup_network_and_then_a_network_that_is_given(self):
        b = self.unit()
        b.boot()
        self.assertEqual(b.status()["wifi"]["ssid"], "")
        b.until(b.ap_up, 60, "the setup network")
        b.run(5)
        text = self.shown(b)
        self.assertEqual(self.line(text, "Setup network"), "Wi-Fi %s, then open http://192.168.249.1/" % b.c.net.ident["ssid"])
        self.assertIsNone(self.line(text, "Wi-Fi"))
        self.assertIn("Wi-Fi passphrase  " + b.c.net.ident["psk"], text)
        self.assertIn(b.c.net.claim, text)
        # a network is given on its page: while it is tried, and when it is joined
        self.air(b)
        self.assertTrue(b.ask({"op": "wifi", "ssid": self.NET, "psk": self.PSK})["ok"])
        b.until(lambda: b.status()["wifi"]["state"] == "joining", 30, "on its way")
        text = self.shown(b)
        self.assertEqual(self.line(text, "Wi-Fi"), "joining " + self.NET)
        self.assertNotIn(b.c.net.ident["psk"], text, "the setup network is down: its passphrase is of no use")
        b.until(lambda: b.state == "online", 90, "joined")
        b.run(3)
        self.assertIn("joined " + self.NET, self.line(self.shown(b), "Wi-Fi"))
        # the network goes away: nothing says it is still on it
        del b.world.air[self.NET]
        b.until(lambda: b.status()["wifi"]["state"] != "joined", 60, "gone")
        self.assertNotIn("joined " + self.NET, self.shown(b))

    def test_a_unit_that_has_been_set_up_shows_no_secret(self):
        b = self.unit(callsign="ON0TST-HS")
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.run(5)
        text = self.shown(b)
        self.assertIn(b.c.net.ident["ssid"], self.line(text, "Setup network"))
        self.assertNotIn(b.c.net.ident["psk"], text)
        self.assertNotIn(b.c.net.claim, text)

    def test_no_radio_and_no_networkmanager(self):
        b = self.unit(wifi=False)
        b.boot()
        self.assertEqual(b.status()["wifi"], {"state": "unknown", "ssid": "", "addresses": []}, "it has only just started")
        b.run(120)
        self.assertIn("no Wi-Fi radio", self.line(self.shown(b), "Wi-Fi"))
        b = self.unit()
        self.air(b)
        b.preset_wifi(self.NET, self.PSK)
        b.boot()
        b.run(90)
        b.world.nm_running = False
        b.run(6)
        self.assertEqual(b.status()["wifi"], {"state": "unknown", "ssid": "", "addresses": []}, "what it said before counts for nothing")

    def test_a_network_that_gives_no_address(self):
        b = self.unit()
        self.air(b, dhcp=False)
        b.preset_wifi(self.NET, self.PSK)
        b.boot()
        seen = set()
        for _ in range(60):
            b.run(1)
            seen.add((b.status()["wifi"]["state"], b.status()["wifi"]["ssid"]))
        self.assertNotIn("joined", {s for s, _n in seen})
        self.assertIn(("joining", self.NET), seen)

    def test_a_setup_network_that_does_not_start(self):
        b = self.unit()
        b.world.ap_refuses = True
        b.boot()
        b.until(lambda: b.state == "setup", 60, "it is to have one")
        b.run(8)
        text = self.shown(b)
        self.assertIn("did not start", self.line(text, "Wi-Fi"))
        self.assertNotIn(b.c.net.ident["ssid"], text)
        self.assertNotIn(b.c.net.ident["psk"], text)

    def test_a_name_that_would_command_the_console(self):
        self.ctl.status.update(callsign="", hotspot="inactive", wifi={"state": "joined", "ssid": "a\x1b[2Jb\x9b\u202e", "addresses": ["192.0.2.77", 5, "x\x1b"]})
        rig = Rig(self)
        rig.until(lambda: "joined a[2Jb, http://192.0.2.77/" in rig.text(), "without what is no character to show")
        self.assertEqual(rig.term.vt.unknown, [])
        for bad in ([], "x", {"state": 5, "ssid": {}, "addresses": "192.0.2.1"}):
            self.ctl.status["wifi"] = bad
            rig.turn(20)


@unittest.skipIf(WHY, WHY)
class TheScreen(Fixture):
    def commands(self):
        return [m for m in self.hot.said(hdmigate.KEY) if m.get("cmd")]

    def test_without_a_display_nobody_is_asked_anything(self):
        display(self.root, False, fb="")
        rig = Rig(self)
        rig.turn(20)
        self.assertEqual(rig.h.mode, "dark")
        self.assertEqual(self.ctl.ops(), [])
        self.assertEqual(self.hot.keys(), [])
        self.assertEqual(self.hot.frames, [])
        self.assertEqual(rig.inetd.runs, 0)
        self.assertIsNone(rig.h.unit.feed)
        for data in (b"p", b" ", b"\r", b"i", b"v", b"m", b"l", b"e", b"\x1b[C"):
            rig.key(data, 1)
        rig.turn(10)
        self.assertIsNone(rig.h.gate.on, "keys do nothing when nothing can be seen")
        self.assertEqual(rig.h.counts["keys_on"], 0)
        self.assertEqual(self.ctl.ops(), [])
        self.assertEqual(self.hot.frames, [])
        self.assertIn("SmartSPOT", rig.text())
        self.assertEqual(len(rig.text().strip().split("\n")), 1, "one line, and nothing that could be taken for the state of now")
        self.assertFalse(os.path.exists(self.root + "/bin/setfont.calls"), "no font is set for a display that is not there")
        st = json.loads(slurp(self.root + hdmi.STATUS))
        self.assertEqual((st["mode"], st["why"], st["display"]["visible"], st["display"]["monitor"]), ("dark", "no display", False, False))
        self.assertEqual((st["keys"], st["control_connection"], st["sent"]), ({"on": False, "why": "no monitor has told the unit what it is"}, False, 0))
        self.assertEqual([c["status"] for c in st["display"]["connectors"]], ["disconnected", "disconnected"])

    def test_a_display_that_comes_long_after_the_start_is_simply_there(self):
        display(self.root, False, fb="")
        rig = Rig(self)
        rig.turn(10)
        self.assertEqual(rig.h.mode, "dark")
        display(self.root, True)                        # the monitor wakes up, or is plugged in
        rig.live()
        self.assertIn("ON0TST-HS", rig.text())
        self.assertIn("Links · all 3", rig.text())
        calls = slurp(self.root + "/bin/setfont.calls").split("\n")
        self.assertEqual(calls[0], "-C /dev/tty7 %s/Lat15-TerminusBold32x16.psf.gz" % hdmi.hs.FONT_DIR, "the font for that display, on this console alone")
        rig.turn(20)
        self.assertEqual(len(slurp(self.root + "/bin/setfont.calls").strip().split("\n")), len([c for c in calls if c]),
                         "set once for a size, not again and again")
        self.assertEqual(rig.h.font, "Lat15-TerminusBold32x16")
        rig.keys_on()
        display(self.root, False)                       # ... and goes to sleep again
        rig.until(lambda: rig.h.gate.on is None, "the keys are off as soon as the monitor is away")
        self.assertIsNone(rig.h.gate.sock)
        rig.until(lambda: rig.h.mode == "dark", "no picture")
        self.wait(lambda: self.hot.keys() == [], "every connection to the hotspot program is closed", 12)
        self.assertNotIn("ON0TST-HS", rig.text(), "and nothing of before stays on the console")
        asked, said = len(self.ctl.ops()), len(self.hot.frames)
        rig.key(b"p")
        rig.key(b"i")
        rig.turn(20)
        self.assertEqual((len(self.ctl.ops()), len(self.hot.frames)), (asked, said), "nobody is asked anything meanwhile")
        self.assertEqual(self.commands(), [])
        display(self.root, True)
        rig.live()
        rig.keys_on()
        rig.turn(10)
        self.assertIn("keys on", rig.text())
        self.assertEqual(self.commands(), [], "and what was pressed while nothing could be seen is not done now")

    def test_a_unit_that_runs_shows_its_dashboard_and_not_another_page_first(self):
        display(self.root, False, fb="")
        rig = Rig(self)
        rig.turn(10)
        self.assertEqual(rig.h.mode, "dark")
        display(self.root, True)                        # the monitor wakes up
        seen, began = [], time.monotonic()

        def step():
            rig.turn()
            seen.append(rig.text())

        self.wait(lambda: rig.h.mode == "live" and "ON0TST-HS" in rig.text(), "the dashboard", 10, step)
        self.assertLess(time.monotonic() - began, hdmi.DARK_AFTER + hdmi.SETTLE + 1.0)
        self.assertEqual([t for t in seen if "setup information" in t], [], "the page that says there is none was never drawn")
        self.assertEqual(rig.inetd.runs, 0, "and nobody was asked for the setup access")
        rig.h.tell(time.monotonic(), True)
        st = json.loads(slurp(self.root + hdmi.STATUS))
        self.assertEqual((st["mode"], st["drawing"]), ("live", True))

    def test_a_unit_without_a_dashboard_says_so_without_waiting_for_one(self):
        self.ctl.status.update(callsign="", hotspot="inactive")
        with mock.patch.object(hdmi, "SETTLE", 60.0):
            rig = Rig(self)
            rig.until(lambda: "no callsign yet" in rig.text(), "the setup information", 5)
            self.assertFalse(rig.h.settling)
        self.assertEqual(self.hot.frames, [])

    def test_a_dashboard_that_does_not_come_in_time_is_waited_for_on_the_other_page(self):
        self.hot.stall.add(dash.FEED_KEY)               # the control port is there, and says nothing to who listens
        with mock.patch.object(hdmi, "SETTLE", 0.5):
            rig = Rig(self)
            rig.turn(5)
            self.assertTrue(rig.h.settling)
            self.assertNotIn("setup information", rig.text(), "not yet: it may be about to come")
            self.assertIn("SmartSPOT", rig.text())
            rig.until(lambda: "The unit is busy, or the hotspot program has only just started." in rig.text(), "the other page", 5)
            self.hot.stall.clear()
            rig.live()
        self.assertIn("ON0TST-HS", rig.text())

    def start_with_the_logo(self, logo=False, **status):
        """As when a unit starts: the console of the start is in front, with its logo (and the program that shows it)."""
        with open(self.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write("tty1\n")
        if logo:
            os.makedirs(self.root + "/run/plymouth")
            put(self.root + hdmi.LOGO_PID)
        self.ctl.status.update(status)
        return Rig(self)

    def test_the_logo_of_the_start_stays_until_there_is_something_to_show(self):
        rig = self.start_with_the_logo(hotspot="activating")
        rig.until(lambda: "The hotspot program is starting." in rig.text(), "drawn on its own console, which is not in front")
        rig.turn(20)
        self.assertTrue(rig.h.taking)
        self.assertEqual(rig.h.counts["front_asked"], 0, "the hotspot program is starting: the logo stays")
        self.assertFalse(rig.h.started, "and the start of the unit is not told that this is up")
        self.ctl.status.update(hotspot="active")
        rig.until(lambda: rig.h.counts["front_asked"] == 1, "asked to the front")
        self.assertEqual(rig.h.mode, "live", "with the dashboard")
        rig.turn()
        self.assertTrue(rig.h.started)
        self.assertIn("ON0TST-HS", rig.text())

    def test_the_logo_gives_way_at_once_to_what_will_not_pass_by_itself(self):
        rig = self.start_with_the_logo(callsign="", hotspot="inactive")
        with mock.patch.object(hdmi, "START_HOLD", 60.0):
            rig.until(lambda: rig.h.counts["front_asked"] == 1, "asked to the front", 5)
        self.assertEqual((rig.h.mode, rig.h.why), ("fallback", "callsign"))
        self.assertIn("no callsign yet", rig.text())

    def test_the_logo_does_not_stay_for_ever(self):
        with mock.patch.object(hdmi, "START_HOLD", 0.6):
            rig = self.start_with_the_logo(hotspot="activating")
            began = time.monotonic()
            rig.until(lambda: rig.h.counts["front_asked"] == 1, "asked to the front", 5)
        self.assertGreaterEqual(time.monotonic() - began, 0.4)
        self.assertEqual((rig.h.mode, rig.h.why), ("fallback", "activating"))

    def test_the_program_of_the_logo_ends_and_puts_its_console_back(self):
        rig = self.start_with_the_logo(logo=True)
        rig.until(lambda: rig.h.counts["front_asked"] == 1, "asked to the front")
        rig.turn(10)                                    # (a pty is no console: nothing comes to the front here, tty1 stays there)
        self.assertEqual(rig.h.counts["front_asked"], 1, "while the logo's program runs, nothing more is done")
        os.unlink(self.root + hdmi.LOGO_PID)            # it has ended
        rig.until(lambda: rig.h.counts["front_asked"] == 2, "asked to the front once more")
        self.assertIsNone(rig.h.logo_until)
        rig.turn(40)
        self.assertEqual(rig.h.counts["front_asked"], 2, "once: after that, a console in front is one somebody went to")
        self.assertEqual((rig.h.mode, rig.h.why), ("dark", "another console is in front"))

    def test_a_console_somebody_went_to_is_left_alone_from_the_start(self):
        with open(self.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write("tty2\n")
        os.makedirs(self.root + "/run/plymouth")
        put(self.root + hdmi.LOGO_PID)
        rig = Rig(self)
        rig.turn(10)
        os.unlink(self.root + hdmi.LOGO_PID)
        rig.turn(30)
        self.assertEqual(rig.h.counts["front_asked"], 0)
        self.assertEqual((rig.h.mode, rig.h.why), ("dark", "another console is in front"))
        self.assertEqual(self.ctl.ops(), [])

    def test_another_console_in_front_is_no_picture(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        rig.front("tty2")                               # somebody pressed Alt+F2
        rig.until(lambda: rig.h.gate.on is None, "the keys are off as soon as that is seen")
        self.wait(lambda: hdmigate.KEY not in self.hot.keys(), "and their connection is closed")
        rig.until(lambda: rig.h.mode == "dark", "no picture")
        self.assertEqual(rig.h.why, "another console is in front")
        for data in (b"p", b"i", b" ", b"l"):           # the kernel gives them to the console in front; and if one came here, it would be nothing
            rig.key(data)
        rig.front("tty7")
        rig.live()
        rig.keys_on()
        rig.turn(10)
        self.assertEqual(self.commands(), [], "nothing is asked when the keys come back, and nothing that was pressed meanwhile")
        self.assertEqual(rig.h.counts["keys_on"], 2)
        self.assertEqual(rig.h.counts["front_asked"], 0, "it never puts itself in front of a console somebody went to")

    def test_while_there_is_no_dashboard_it_says_where_the_unit_is(self):
        self.ctl.status.update(callsign="", hotspot="inactive", first_off=False)
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)
        rig = Rig(self)
        rig.until(lambda: rig.h.mode == "fallback" and rig.h.band_shown == "safe" and "no callsign yet" in rig.text(), "the setup information")
        text = rig.text()
        for word in ("SmartSPOT setup information", "http://%s.local/" % hdmifix.NAME, "http://192.0.2.10/", "This hotspot has no callsign yet",
                     "Setup access", "This unit has been set up: its setup code is not shown on this screen.", "SMARTSPOT-ACCESS.txt"):
            self.assertIn(word, text)
        self.assertNotIn(CODE, text, "a unit that has been set up never shows its code")
        self.assertNotIn(CODE.encode(), rig.term.raw)
        self.assertEqual(self.hot.frames, [], "the hotspot program is not asked: it does not run")
        for data in (b"p", b" ", b"i", b"\r", b"r"):
            rig.key(data)
        self.assertIsNone(rig.h.gate.on, "there is nothing a key could do")
        self.assertEqual((rig.h.keys_why, rig.h.counts["keys_on"]), ("dashboard", 0))
        self.assertEqual(self.hot.frames, [])

    def test_the_console_is_its_groups_to_write_for_the_setup_access(self):
        """On a unit hdmiaccess.py is root without a capability: the kernel lets it write to the console as one of the
        console's group, by the mode, like anybody (a check with two users on a unit showed that). systemd hands
        the console to this program's user alone, 0600. This program gives the group its bit: at the start, and again
        before it asks, whatever set it back in between. Nobody else gets anything, and the group gets no more."""
        self.ctl.status.update(callsign="", hotspot="inactive", first_off=False)
        rig = Rig(self, mode=0o600)

        def mode():
            return stat.S_IMODE(os.fstat(rig.term.slave).st_mode)

        self.assertEqual(mode(), 0o620, "at the start")
        os.fchmod(rig.term.slave, 0o600)                # udev does that for a change of the device
        rig.until(lambda: rig.h.band_shown == "safe", "the setup access")
        self.assertEqual(mode(), 0o620, "again before the setup access was asked for")
        self.assertEqual(rig.h.counts["console_not_shared"], 0)
        os.fchmod(rig.term.slave, 0o640)                # what is there already is not taken away, and nothing is added to it
        rig.h._refresh(time.monotonic())
        asked = self.inetd_runs(rig)
        rig.until(lambda: self.inetd_runs(rig) > asked, "asked for again")
        self.assertEqual(mode(), 0o660)

    def inetd_runs(self, rig):
        return rig.inetd.runs

    def test_a_fresh_unit_without_any_network_shows_its_code_and_does_not_say_it_was_set_up(self):
        """No page can be reached yet, so Shut down… is offered nowhere ("open": no). Nobody has set it up all the same."""
        self.ctl.status.update(callsign="", hotspot="inactive", first_off=False, as_made=True, state="offline", why="no network")
        self.ctl.first_open, self.ctl.pages_there = True, False
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)
        rig = Rig(self)
        rig.until(lambda: rig.h.band_shown == "access" and CODE in rig.text(), "the setup access")
        self.assertNotIn("has been set up", rig.text())
        # its setup network comes up: the passphrase is there within moments, not at the next minute
        note(self.root, "smartspot-setup.issue", hdmifix.SETUP_NOTE)
        self.ctl.status.update(state="setup")
        rig.until(lambda: PASSPHRASE in rig.text(), "the passphrase")
        # and somebody sets it up, by a way that no page took part in: the code goes at once
        self.ctl.first_open = False
        self.ctl.status.update(as_made=False)
        rig.until(lambda: rig.h.band_shown == "safe" and CODE not in rig.text(), "the code is gone")

    def test_a_setup_network_that_comes_up_late_shows_its_passphrase_at_once(self):
        """The first try failed and a later one did not: the state is "setup" all the while."""
        self.ctl.status.update(callsign="", hotspot="inactive", first_off=True, as_made=True, state="setup", why="no network")
        self.ctl.first_open = True
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)
        rig = Rig(self)
        rig.until(lambda: rig.h.band_shown == "access" and CODE in rig.text(), "the setup access")
        rig.turn(20)
        note(self.root, "smartspot-setup.issue", hdmifix.SETUP_NOTE)
        self.ctl.status["setup"]["up"] = True
        rig.until(lambda: PASSPHRASE in rig.text() and "Wi-Fi SmartSPOT-TEST" in rig.text(), "the passphrase, long before the next minute", 8)

    def test_the_dashboard_has_the_units_name_beside_smartspot(self):
        rig = Rig(self)
        rig.live()
        rig.until(lambda: rig.text().startswith(" SmartSPOT  %s  ON0TST-HS" % hdmifix.NAME), "the name")
        self.ctl.status["hostname"] = "another\x1b[2Jname"
        rig.until(lambda: rig.text().startswith(" SmartSPOT  another[2Jname  "), "the new name, and nothing in it that commands the console")
        self.assertEqual(rig.term.vt.unknown, [])
        self.ctl.status["hostname"] = ""
        rig.until(lambda: rig.text().startswith(" SmartSPOT  ON0TST-HS"), "no name")

    def test_what_was_drawn_before_it_came_to_the_front_is_drawn_again(self):
        """The kernel gives the display a console's colours when it comes to the front: what stood there is written again, the
        setup access too (a DRM display showed that place in the colours of the console before)."""
        self.ctl.status.update(callsign="", hotspot="inactive")
        rig = Rig(self)
        rig.until(lambda: rig.h.band_shown is not None, "the setup access")
        h, now = rig.h, time.monotonic()
        with mock.patch.object(h.con, "active", lambda: h.con.name):
            for was, again in (("tty1", True), (h.con.name, False)):
                h.front, h.healed_at, h.band_at, h.winch = was, now, now, True
                h.see(now)
                self.assertEqual((h.healed_at is None, h.band_at is None), (again, again))

    def test_a_unit_nobody_has_set_up_shows_its_code_on_the_display_and_only_there(self):
        self.ctl.status.update(callsign="", hotspot="inactive", first_off=True, state="setup", why="no network")
        self.ctl.status["setup"]["up"] = True
        self.ctl.first_open = True
        self.ctl.status.update(as_made=True)
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)
        note(self.root, "smartspot-setup.issue", hdmifix.SETUP_NOTE)
        rig = Rig(self)
        rig.until(lambda: rig.h.band_shown == "access" and CODE in rig.text() and "Setup network" in rig.text(), "the setup access")
        text = rig.text()
        self.assertIn("Setup code        " + CODE, text)
        self.assertIn("Wi-Fi passphrase  " + PASSPHRASE, text)
        self.assertIn("Wi-Fi SmartSPOT-TEST, then open http://192.0.2.1/", text)
        top, left, height, width = hdmiaccess.band_place(33, 120)
        rows = text.split("\n")
        self.assertTrue(all(CODE not in row for i, row in enumerate(rows) if not top <= i < top + height), "in its place and nowhere else")
        # the program that draws the screen never had it: not in what it knows, not in what it wrote down
        rig.h.tell(time.monotonic(), True)
        st = slurp(self.root + hdmi.STATUS)
        self.assertEqual(json.loads(st)["setup_access"], {"asked": True, "shown": "access"})
        for where_, what in (("the status file", st), ("the log", "\n".join(self.logs)), ("what the setup service was asked", json.dumps(self.ctl.asked)),
                             ("what the screen's program holds", repr(vars(rig.h)) + repr(vars(rig.h.unit)) + repr(rig.h.drawn.cells))):
            self.assertNotIn(CODE, what, where_)
            self.assertNotIn(PASSPHRASE, what, where_)
        self.assertTrue(all(c is None for row in rig.h.drawn.cells[top:top + height] for c in row[left:left + width]))
        # somebody sets the unit up from elsewhere: the code goes from the display
        self.ctl.first_open = False
        self.ctl.status.update(first_off=False, as_made=False)
        rig.until(lambda: rig.h.band_shown == "safe" and CODE not in rig.text(), "the code is gone")
        self.assertNotIn(PASSPHRASE, rig.text())
        self.assertIn("This unit has been set up", rig.text())
        # ... and whatever is there goes when the picture changes
        self.ctl.first_open = True
        self.ctl.status.update(first_off=True)
        rig.until(lambda: CODE in rig.text(), "shown again (the stand-in says nobody has)")
        display(self.root, False)
        rig.until(lambda: rig.h.mode == "dark", "no picture")
        self.assertNotIn(CODE, rig.text(), "a console that nobody looks at does not keep it")
        self.assertNotIn(PASSPHRASE, rig.text())
        # hdmiaccess.py, asked before that, gets to write only now: that does not stay either
        self.late(rig)
        self.assertIn(CODE, rig.text())
        rig.h.band_late = time.monotonic() + 0.2        # as if it had been asked a quarter of a minute ago
        rig.until(lambda: CODE not in rig.text(), "emptied again")
        self.assertEqual(rig.h.mode, "dark")

    def late(self, rig):
        """hdmiaccess.py writes, and nobody asked it just now (it was asked before, and was slow)."""
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        a.sendall(b'{"v":1}\n')
        r = access(self.root, rig.term.path, b)
        b.close()
        a.close()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_setup_access_that_is_written_into_the_dashboard_is_written_over(self):
        self.ctl.first_open = True
        note(self.root, "smartspot-code.issue", hdmifix.CODE_NOTE)
        rig = Rig(self)
        rig.live()
        self.late(rig)
        self.assertIn(CODE, rig.text())
        rig.h.band_late = time.monotonic() + 0.2
        rig.until(lambda: CODE not in rig.text() and "Setup code" not in rig.text(), "the dashboard is whole again")
        self.assertEqual(rig.h.mode, "live")
        self.assertEqual(rig.inetd.runs, 0, "the dashboard never asks for it")

    def test_when_the_setup_access_cannot_be_asked_for_the_place_says_where_the_code_is(self):
        self.ctl.status.update(callsign="", hotspot="inactive")
        rig = Rig(self)
        rig.inetd.close()
        rig.until(lambda: rig.h.band_failed and "sudo smartspot-helper setup-code" in rig.text(), "its own words")
        self.assertIn("SMARTSPOT-ACCESS.txt on its SD card", rig.text())
        self.assertEqual(json.loads(slurp(self.root + hdmi.STATUS))["setup_access"]["shown"], None)

    def test_the_setup_service_does_not_answer_yet(self):
        self.ctl.silent = True
        rig = Rig(self)
        rig.until(lambda: "It does not answer (yet)" in rig.text(), "said so")
        self.assertEqual(rig.h.mode, "fallback")
        self.assertNotIn("Setup access", rig.text(), "and there is nothing to say of the setup access then")
        self.assertNotIn(CODE, rig.text())
        self.assertEqual(rig.inetd.runs, 0)
        self.ctl.silent = False                         # the unit has started
        rig.live()
        self.assertIn("ON0TST-HS", rig.text())

    def test_the_dashboard_comes_and_goes_by_itself(self):
        self.ctl.status.update(hotspot="activating")
        rig = Rig(self)
        rig.until(lambda: "The hotspot program is starting." in rig.text(), "why there is none")
        self.ctl.status.update(hotspot="active")
        rig.live()
        self.assertNotIn("setup information", rig.text())
        rig.keys_on()
        self.hot.up = False                             # it is started again (a change of the links)
        self.hot.drop()
        rig.until(lambda: "not available" in rig.text(), "marked as not of now")
        self.assertEqual(rig.h.mode, "live", "the picture stays for a moment")
        self.assertIsNone(rig.h.gate.on, "and its keys are off for as long as it is not of now")
        self.hot.up = True
        rig.until(lambda: "connected" in rig.text() and "not available" not in rig.text(), "there again", 15)
        self.assertEqual(rig.h.mode, "live")
        rig.until(lambda: rig.h.gate.on is not None and rig.h.gate.sock is not None and rig.h.gate.full is not None, "and the keys are on again, by themselves", 15)
        self.assertEqual(self.commands(), [])
        self.hot.up = False
        self.hot.drop()
        self.ctl.status.update(hotspot="failed")
        rig.until(lambda: rig.h.mode == "fallback" and "did not start, or stopped with an error" in rig.text(), "the other picture", 15)
        self.assertNotIn("TG 8", rig.text(), "nothing of the dashboard stays")
        self.hot.up = True
        self.ctl.status.update(hotspot="active")
        rig.live()
        self.assertGreaterEqual(rig.h.counts["mode_changes"], 4)
        self.assertEqual(self.commands(), [], "and none of it asked the hotspot program to do anything")

    def test_what_happens_is_shown_as_it_happens(self):
        rig = Rig(self)
        rig.live()
        self.assertIn("IDLE", rig.text())
        self.assertIn("no carrier", rig.text())
        self.assertEqual([m for m in self.hot.said(dash.FEED_KEY)], [], "an idle hotspot is not asked how loud it is")
        self.hot.metering = True
        self.hot.push({"type": "tx", "state": "rx", "cos_open": True, "rx_link": -1})
        self.hot.push({"type": "rssi", "rssi": 92, "cos_open": True})
        self.hot.push({"type": "talker", "ts": 1766150001000, "active": True, "slot": 1, "network": "svxlink", "target": 8, "callsign": "ON0TST", "name": "Jan"})
        rig.until(lambda: "S8 · 92" in rig.text() and "ON0TST · Jan" in rig.text() and "receiving" in rig.text(), "the carrier, its level, who talks, and the meter")
        text = rig.text()
        self.assertIn(" RX ", text)
        self.assertIn("talker  svxlink TG 8 ON0TST (Jan)", text)
        self.assertIn("23 dBFS", text)
        self.assertEqual({json.dumps(m) for m in self.hot.said(dash.FEED_KEY)}, {'{"cmd": "meter"}'}, "now it is, and that is all that connection ever says")
        self.hot.push({"type": "talker", "ts": 1766150002000, "active": True, "update": True, "slot": 1, "network": "svxlink", "target": 8, "callsign": "ON0TST",
                       "name": "Jan", "alias": "ON0TST Jan Test"})
        self.hot.push({"type": "over", "ts": 1766150003000, "dir": "rx", "slot": 1, "network": "svxlink", "target": 8, "seconds": 3.0})
        self.hot.push({"type": "announce", "text": "one nine two"})
        self.hot.push({"type": "config", "section": "control", "key": "password", "value": "made-up"})
        rig.until(lambda: "over    rx 3s · svxlink TG 8" in rig.text(), "the over")
        text = rig.text()
        self.assertIn("talker  svxlink TG 8 ON0TST Jan Test", text, "more of who the same over is: the same line")
        self.assertEqual(text.count("talker "), 1)
        self.assertNotIn("one nine two", text, "what was spoken is not on this screen (it can be the unit's address)")
        self.assertNotIn("made-up", text)
        self.hot.metering = False
        self.hot.push({"type": "tx", "state": "idle", "cos_open": False, "rx_link": -1})
        rig.until(lambda: "IDLE" in rig.text() and "no carrier" in rig.text(), "idle again", 15)

    def test_the_keys_work_without_the_setup_code_and_nobody_is_asked_for_it(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        text = rig.text()
        for word in ("keys on", "→[Parrot]", "[Belgium]", "P Park", "Space Select", "Links · all 3"):
            self.assertIn(word, text)
        for word in ("Sign in", "sign in", "signed", "etup code", "read-only", "Esc"):
            self.assertNotIn(word, text)
        self.assertIn("buttons-get", self.ctl.ops())
        self.assertEqual(self.commands(), [], "the keys are on, and nothing was asked by that")
        self.assertEqual(self.hot.keys().count(hdmigate.KEY), 1, "one connection for them")
        rig.key(b"p")
        rig.until(lambda: "Park: done." in rig.text(), "P parks")
        self.assertEqual(self.commands(), [{"cmd": "park", "id": "h1"}])
        rig.key(b"\r")
        self.assertIn("Links · the active one of 3", rig.text(), "Enter folds the links")
        rig.later()
        rig.key(b"\r")
        self.assertIn("Links · all 3", rig.text())
        self.assertEqual((rig.h.counts["keys_on"], rig.h.counts["keys_off"], rig.h.counts["keys_refused"]), (1, 0, 0))
        self.assertIn("the screen: the keys are on", self.logs)
        self.assertNotIn("claim-check", self.ctl.ops(), "the setup code was never asked for, and never compared")

    def test_the_picture_is_what_anybody_gets_and_the_keys_connection_adds_only_where_a_button_leads(self):
        """Two connections to the hotspot program, and they stay two: the picture is the Monitor's read model (what a
        browser gets without signing in); of what the keys' connection hears, only which digit leads to which link is
        used, for the Buttons. Here that connection is told another unit altogether, and none of it is shown."""
        self.hot.state_of[hdmigate.KEY] = hdmifix.state(node={"callsign": "XX0XXX-HS", "operator": "XX0XXX"},
                                                        links=[{"slot": 7, "link": "svxlink", "dest": "svx.test.example", "network": "svxlink",
                                                                "label": "Another label", "connected": True, "default_tg": 4321, "monitor": [4321]}])
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        rig.turn(10)
        text = rig.text()
        for word in ("ON0TST-HS", "Links · all 3", "Test reflector", "REF001"):
            self.assertIn(word, text)
        for word in ("XX0XXX", "Another label", "4321"):
            self.assertNotIn(word, text)
        self.assertEqual(rig.h.gate.full, [{"slot": 7, "link": "svxlink", "dest": "svx.test.example"}], "this, and nothing else of it")
        self.assertEqual(self.hot.said(dash.FEED_KEY), [], "the read model's connection says nothing")
        self.assertEqual(self.hot.said(hdmigate.KEY), [], "and neither does the keys' connection, until a key")
        rig.key(b" ")                                   # the Button under the cursor goes to the digit the keys' connection says
        rig.until(lambda: len(self.commands()) == 1, "selected")
        self.assertEqual(self.commands()[0], {"cmd": "select", "slot": 7, "link": "svxlink", "dest": "svx.test.example", "target": 9990, "id": "h1"})
        self.assertEqual(self.hot.said(dash.FEED_KEY), [], "a key is never asked on the read model's connection")

    def test_a_key_counts_by_a_look_at_that_moment(self):
        """The loop looks at the console in front and at the display once a second. A key that works the hotspot does
        not go by that look: it looks again, then. Here the loop does not look at all any more, and the keys still
        go off with the first key that comes after another console came to the front, or the monitor went."""
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        with mock.patch.object(hdmi, "SEE_EVERY", 3600.0):
            rig.turn(3)
            rig.front("tty2")
            rig.turn(5)
            self.assertIsNotNone(rig.h.gate.on, "(not seen by the loop: that is what this is about)")
            rig.key(b"p")
            self.assertIsNone(rig.h.gate.on, "the key made it look")
            self.assertEqual((self.commands(), rig.h.counts["keys_refused"], rig.h.keys_why), ([], 1, "front"))
            self.assertIn("The keys are off: another console is in front.", rig.text())
            self.wait(lambda: hdmigate.KEY not in self.hot.keys(), "and their connection is closed")
            rig.front("tty7")
            rig.later()
            rig.key(b"i")                               # this console is in front again, and the key is the first to find that out
            self.assertIsNotNone(rig.h.gate.on)
            self.assertEqual((self.commands(), rig.h.counts["keys_refused"]), ([], 2), "a key that came while the keys were off is not done, whatever it found")
            self.assertIn("The keys came on only now: press it again.", rig.text())
            rig.keys_on()
            rig.later()
            rig.key(b"i")
            rig.until(lambda: len(self.commands()) == 1, "pressed again: asked")
            self.assertEqual(self.commands()[0]["action"], "speak_ip")
            display(self.root, False)                   # the monitor is unplugged, and the loop has not seen it
            rig.turn(5)
            self.assertIsNotNone(rig.h.gate.on)
            rig.later()
            rig.key(b"l")
            self.assertIsNone(rig.h.gate.on)
            self.assertEqual((len(self.commands()), rig.h.counts["keys_refused"], rig.h.keys_why), (1, 3, "display"))
            display(self.root, True)
            put(self.root + "/sys/class/drm/card0-HDMI-A-1/edid")       # "connected", and no monitor that says what it is
            rig.later()
            rig.key(b" ")
            self.assertEqual((len(self.commands()), rig.h.counts["keys_refused"], rig.h.keys_why), (1, 4, "display"))
            rig.later()
            rig.key(b"r")                               # R reads again and draws again; it asks the hotspot program only while the keys are on
            self.assertIn("Read again.", rig.text())
            self.assertEqual(len(self.commands()), 1)

    def test_a_socket_that_only_says_connected_gives_a_picture_and_no_keys(self):
        """vc4.force_hotplug=1, the default of every image, with nothing plugged in: the socket says "connected", so
        there is a console to draw on; no monitor says what it is, so the keys are off."""
        put(self.root + "/sys/class/drm/card0-HDMI-A-1/edid")
        rig = Rig(self)
        rig.live()
        rig.turn(20)
        text = rig.text()
        self.assertIn("keys off", text)
        self.assertIn("The keys are off: no monitor has told the unit", text)
        self.assertEqual((rig.h.keys_why, rig.h.gate.on, rig.h.counts["keys_on"]), ("display", None, 0))
        self.assertNotIn("buttons-get", self.ctl.ops(), "the Buttons are not even read")
        self.assertNotIn("Parrot", text)
        for n, data in enumerate((b"p", b"l", b"e", b"i", b"v", b"m", b" ", b"\x1b[C", b"\x1b[D"), 1):
            rig.key(data)
            rig.later()
            self.assertEqual(rig.h.counts["keys_refused"], n, data)
        self.assertEqual(self.hot.keys().count(hdmigate.KEY), 0, "there is no connection a key could ask on")
        self.assertEqual(self.commands(), [])
        rig.key(b"\r")
        self.assertIn("Links · the active one of 3", rig.text(), "what only changes the picture works")
        st = json.loads(slurp(self.root + hdmi.STATUS))
        self.assertEqual((st["display"]["visible"], st["display"]["monitor"]), (True, False))
        display(self.root, True)                        # a monitor is plugged in, and says what it is
        rig.keys_on()
        rig.turn(10)
        self.assertIn("keys on", rig.text())
        self.assertEqual(self.commands(), [], "and nothing of what was pressed before is done now")
        self.assertTrue(hdmi.monitor([("card1-DSI-1", "connected", "enabled", 0, 1)]), "a panel that is not HDMI says nothing of itself, and cannot be forced")
        for conns in ([], [("card1-HDMI-A-1", "unknown", "", 128, 2)], [("card1-HDMI-A-1", "disconnected", "", 128, 2)],
                      [("card1-HDMI-A-1", "connected", "enabled", 0, 0), ("card1-HDMI-A-2", "disconnected", "", 0, 0)], [("card1-Composite-1", "unknown", "", 0, 1)]):
            self.assertFalse(hdmi.monitor(conns), conns)

    def test_a_terminal_that_is_not_one_of_the_units_consoles_has_no_keys(self):
        """The program runs on the terminal it is started on. Started by hand (over the network, say) it shows the
        picture there, and its keys work nothing: such a terminal is not the keyboard at the unit."""
        with open(self.root + "/etc/smartspot-hdmi-test-tty", "w", encoding="ascii") as f:
            f.write("\n")
        rig = Rig(self)
        self.assertEqual((rig.con.real, rig.con.name), (False, ""), "a pty, which is what somebody who is logged in has")
        rig.live()
        rig.turn(20)
        self.assertEqual((rig.h.keys_why, rig.h.gate.on), ("console", None))
        self.assertIn("The keys are off: this is not the unit's own", rig.text())
        for data in (b"p", b"l", b"e", b"i", b"v", b"m", b" ", b"\x1b[C"):
            rig.key(data)
            rig.later()
        self.assertEqual(self.commands(), [])
        self.assertEqual(self.hot.keys().count(hdmigate.KEY), 0)
        self.assertNotIn("buttons-get", self.ctl.ops())
        self.assertEqual(rig.h.counts["keys_refused"], 8)
        with mock.patch.object(hdmi.os, "ttyname", return_value="/dev/tty7"):
            named = hdmi.Console(self.env, rig.term.slave, rig.term.slave)
        self.assertFalse(named.real, "the name of a console is not enough: the kernel says what the device is, and this one is no console")
        self.assertEqual((hdmi.VT_MAJOR, os.major(os.fstat(rig.term.slave).st_rdev) == hdmi.VT_MAJOR), (4, False))
        real = hdmi.Hdmi(self.env, rig.con)             # and what counts on a unit: the kernel's word for what this terminal is
        real.env = Env()
        real.front, real.conns, real.mode, real.model = "", [("card1-HDMI-A-1", "connected", "enabled", 128, 2)], "live", {"state": {}}
        self.assertEqual(real._keys_why(), "console")
        rig.con.real, rig.con.name = True, "tty7"
        self.assertEqual(real._keys_why(), "front", "which console is in front cannot be told: off")
        real.front = "tty7"
        self.assertEqual(real._keys_why(), "")
        for change, why in ((("front", "tty1"), "front"), (("taking", True), "front"), (("conns", []), "display"), (("mode", "fallback"), "dashboard"),
                            (("settling", True), "dashboard"), (("model", None), "dashboard"), (("stale", True), "stale"), (("stop", True), "stopping")):
            with self.subTest(change=change):
                was = getattr(real, change[0])
                setattr(real, change[0], change[1])
                self.assertEqual(real._keys_why(), why)
                setattr(real, change[0], was)
                self.assertEqual(real._keys_why(), "")

    def test_a_dashboard_that_is_not_of_now_has_no_keys_and_nothing_is_done_afterwards(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        self.hot.mute.add("park")
        rig.key(b"p")                                   # asked, and not answered
        self.wait(lambda: len(self.commands()) == 1, "it arrives")
        self.hot.up = False
        self.hot.drop()
        rig.until(lambda: rig.h.stale and rig.h.gate.on is None, "the keys are off as soon as it does not answer")
        self.assertEqual((rig.h.gate.pending, rig.h.gate.said), ({}, []))
        for data in (b"i", b" ", b"l", b"m"):
            rig.later()
            rig.key(data)
        self.assertEqual(len(self.commands()), 1)
        self.hot.mute.clear()
        self.hot.up = True
        rig.live()
        rig.keys_on()
        rig.turn(20)
        self.assertEqual([m["cmd"] for m in self.commands()], ["park"],
                         "what was pressed while it did not answer is not done when it answers again, and what was asked before is not asked again")
        self.assertNotIn("Park: done.", rig.text())
        self.assertNotIn("the hotspot program did not answer", rig.text(), "nor is anything said later of what was asked before")

    def test_stopping_takes_the_keys_first(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        self.assertEqual(self.hot.keys().count(hdmigate.KEY), 1)
        rig.close()
        self.assertEqual((rig.h.gate.on, rig.h.gate.sock, rig.h.stop), (None, None, True))
        self.wait(lambda: self.hot.keys() == [], "every connection is closed")
        st = json.loads(slurp(self.root + hdmi.STATUS))
        self.assertEqual((st["mode"], st["keys"]["on"], st["control_connection"]), ("stopped", False, False))
        self.assertEqual(self.commands(), [])

    def test_esc_and_a_setup_code_typed_at_the_screen_are_nothing(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        rig.key(b"\x1b", 8)
        self.assertIsNotNone(rig.h.gate.on, "there is nothing to sign out of")
        self.assertIn("keys on", rig.text())
        rig.key(CODE.encode() + b"\r")                  # in one piece, as nothing a person presses comes
        rig.turn(5)
        self.assertEqual(self.commands(), [])
        self.assertTrue(rig.h.expanded)
        for word in ("Sign", "etup code", CODE):
            self.assertNotIn(word, rig.text())
        rig.h.tell(time.monotonic(), True)
        for where_, what in (("the log", "\n".join(self.logs)), ("the status file", slurp(self.root + hdmi.STATUS))):
            self.assertNotIn(CODE, what, where_)

    def test_the_keys_do_what_the_owner_asked_for_once_each(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        want = []
        for key, cmd, said in ((b"p", {"cmd": "park"}, "Park: done."), (b"l", {"cmd": "lock"}, "Lock: done."), (b"e", {"cmd": "lock", "kind": "hard"}, "Exclusive: done."),
                               (b"i", {"cmd": "feature", "action": "speak_ip"}, "Speak IP: done."), (b"v", {"cmd": "feature", "action": "announce_version"}, "Version: done."),
                               (b"m", {"cmd": "feature", "action": "announce_monitor_list"}, "Monitor list: done.")):
            rig.key(key)
            want.append(cmd)
            rig.until(lambda: said in rig.text(), said)
            self.assertEqual([{k: v for k, v in m.items() if k != "id"} for m in self.commands()], want)
        for _ in range(30):                             # P is held down: the console repeats it
            rig.key(b"p", 1)
        rig.turn(5)
        self.assertEqual(len(self.commands()), 6, "a key that was pressed a moment ago, and is held, is not done again")
        rig.later()
        for _ in range(30):
            rig.key(b"l", 1)
        rig.until(lambda: len(self.commands()) == 7, "pressed anew, and held: once")
        rig.turn(10)
        self.assertEqual(len(self.commands()), 7)
        rig.later()
        rig.key(b"P")                                   # Caps Lock: the same key
        rig.until(lambda: len(self.commands()) == 8, "a capital from Caps Lock is the key")
        self.assertEqual(self.commands()[-1]["cmd"], "park")
        rig.later()
        rig.key(b"r")
        rig.until(lambda: len(self.commands()) == 9 and self.commands()[-1]["cmd"] == "get_state", "R reads the state again")
        self.assertEqual(rig.h.counts["asked"], 8)

    def test_what_is_no_key_does_nothing(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        rig.later()
        for ch in "abcdfghjknoqstuwxyz0123456789":      # every other letter and every digit, each alone, as a key comes
            rig.key(ch.encode(), 1)
        rig.turn(3)
        self.assertEqual(self.commands(), [], "a key that is not one of the screen's does nothing")
        self.assertEqual(self.hot.said(hdmigate.KEY), [])
        for what, data in (("Alt and P", b"\x1bp"), ("Alt and Space", b"\x1b "), ("Ctrl and P", b"\x10"), ("Ctrl and I (Tab)", b"\x09"),
                           ("Ctrl and L", b"\x0c"), ("Ctrl and E", b"\x05"), ("Ctrl and V", b"\x16"), ("F1", b"\x1b[[A"), ("Delete", b"\x1b[3~"),
                           ("Ctrl and Right", b"\x1b[1;5C"), ("two keys at once", b"pl"), ("a key held with another", b"pppp"), ("a burst", b"i" * 40),
                           ("the rest of a sequence", b"1;5P"), ("other letters", b"x"), ("a digit", b"1"), ("a character of another alphabet", "п".encode()),
                           ("Up", b"\x1b[A"), ("Backspace", b"\x7f"), ("Ctrl and C", b"\x03"), ("Ctrl and Z", b"\x1a"), ("Ctrl and D", b"\x04"),
                           ("Ctrl and backslash", b"\x1c"), ("Esc", b"\x1b"), ("F12", b"\x1b[24~"), ("Print", b"\x1c"), ("Tab", b"\t")):
            with self.subTest(what=what):
                rig.key(data)
                rig.later()
        self.assertEqual(self.commands(), [], "none of them asked the hotspot program anything")
        self.assertTrue(rig.h.expanded)
        self.assertGreater(rig.h.counts["keys_ignored"], 10)
        # with Shift, Ctrl or Alt held (what the console says is held right now)
        for held in (hdmikeys.SHIFT, hdmikeys.SHIFTL, hdmikeys.CTRL, hdmikeys.ALT, hdmikeys.ALTGR, hdmikeys.SHIFT | hdmikeys.CTRL):
            rig.con.held = lambda held=held: held
            for data in (b"P", b"p", b" ", b"I", b"\r", b"\x1b[C"):
                rig.key(data)
                rig.later()
        self.assertEqual(self.commands(), [])
        self.assertTrue(rig.h.expanded)
        self.assertEqual(rig.h.focus, 0)
        rig.con.held = lambda: 0
        # right after an Esc that turned out to be no key, a key counts for nothing
        ignored = rig.h.counts["keys_ignored"]
        rig.term.type(b"\x1b[1;5")
        rig.until(lambda: rig.h.keys.waiting(), "the start of a sequence")
        rig.until(lambda: not rig.h.keys.waiting(), "given up")
        self.assertTrue(rig.h.keys.quiet(time.monotonic()))
        rig.key(b"p", 1)
        self.assertEqual(self.commands(), [])
        self.assertEqual(rig.h.counts["keys_ignored"], ignored + 2, "the sequence, and the key after it")
        rig.later()
        rig.key(b"p")
        rig.until(lambda: len(self.commands()) == 1, "and P alone is P")

    def test_the_cursor_keys_and_space_work_the_buttons(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        self.assertIn("buttons-get", self.ctl.ops())
        text = rig.text()
        for word in ("→[Parrot]", "[Belgium]", "[Old one]", "Parrot → SvxLink 1 · Test · TG 9990"):
            self.assertIn(word, text)
        self.assertEqual(self.commands(), [], "nothing is selected by itself")
        rig.key(b"\x1b[C")
        self.assertIn("→[Belgium]", rig.text())
        self.assertIn("Belgium → BrandMeister · TG 206", rig.text())
        rig.key(b" ")
        rig.until(lambda: "Belgium: done." in rig.text(), "selected")
        self.assertEqual(self.commands(), [{"cmd": "select", "slot": 2, "link": "brandmeister", "dest": "BrandMeister", "target": 206, "id": "h1"}])
        for _ in range(20):
            rig.key(b" ", 1)                            # Space held down
        rig.turn(5)
        self.assertEqual(len(self.commands()), 1)
        # the Buttons are read again, in another order: the cursor stays on the same button
        b = hdmifix.buttons()
        b["buttons"] = [b["buttons"][2], b["buttons"][1], b["buttons"][0]]
        self.ctl.buttons = b
        rig.later()
        rig.key(b"r")
        rig.until(lambda: rig.h.buttons["buttons"][0]["id"] == "b-gone", "read again")
        rig.turn(2)
        self.assertIn("→[Belgium]", rig.text())
        rig.key(b"\x1b[D")
        self.assertIn("→[Old one]", rig.text())
        rig.later()
        rig.key(b" ")
        self.assertIn("Old one: Fusion 1 is switched off under Links.", rig.text(), "a button that leads nowhere says why")
        self.assertEqual(len([m for m in self.commands() if m["cmd"] == "select"]), 1, "and nothing is sent")
        for _ in range(5):
            rig.key(b"\x1b[D")
        self.assertIn("→[Old one]", rig.text(), "the first one is the first one")
        for _ in range(5):
            rig.key(b"\x1b[C")
        self.assertIn("→[Parrot]", rig.text(), "and the last one the last")
        # the hotspot program runs that link on another digit now
        self.hot.state = hdmifix.state(links=[{"slot": 5, "link": "svxlink", "dest": "svx.test.example", "network": "svxlink", "label": "", "connected": True,
                                               "default_tg": 8, "monitor": []}])
        rig.later()
        rig.key(b"r")
        rig.until(lambda: rig.h.gate.full == [{"slot": 5, "link": "svxlink", "dest": "svx.test.example"}], "the state anew")
        rig.later()
        rig.key(b" ")
        rig.until(lambda: len([m for m in self.commands() if m["cmd"] == "select"]) == 2, "selected")
        self.assertEqual({k: v for k, v in self.commands()[-1].items() if k != "id"},
                         {"cmd": "select", "slot": 5, "link": "svxlink", "dest": "svx.test.example", "target": 9990}, "to the digit that leads there now")
        # no buttons at all
        self.ctl.buttons = dict(hdmifix.buttons(), buttons=[])
        rig.later()
        rig.key(b"r")
        rig.until(lambda: rig.h.buttons["buttons"] == [], "read again")
        rig.turn(2)
        self.assertIn("No buttons yet", rig.text())
        n = len(self.commands())
        rig.later()
        rig.key(b" ")
        rig.key(b"\x1b[C")
        self.assertIn("There is no button to select.", rig.text())
        self.assertEqual(len([m for m in self.commands() if m["cmd"] == "select"]), 2)
        self.assertEqual(len(self.commands()), n)

    def test_a_console_that_was_written_on_is_put_right(self):
        rig = Rig(self)
        rig.live()
        good = rig.text()
        rig.term.vt.feed(b"\x1b[5;10Hkernel: something happened\x1b]R")
        self.assertNotEqual(rig.term.vt.text(), good)
        with mock.patch.object(hdmi, "HEAL", 0.2):
            rig.until(lambda: "something happened" not in rig.text(), "written over")
        self.assertEqual(rig.term.vt.palette, dict(enumerate(hdmi.hs.PALETTE)))
        self.assertEqual(rig.term.vt.unknown, [])
        self.assertEqual(rig.term.vt.spilled, 0)

    def test_another_size_of_console(self):
        rig = Rig(self, 25, 80)
        rig.live()
        self.assertIn("Links", rig.text())
        fcntl.ioctl(rig.term.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 120, 0, 0))
        rig.term.vt = Vt(36, 120)
        rig.h.winch = True
        rig.until(lambda: rig.h.size == (36, 120) and "Activity" in rig.text(), "drawn anew for it")
        self.assertEqual(len(rig.term.vt.line(35)), 120)
        self.assertEqual((rig.term.vt.unknown, rig.term.vt.spilled), ([], 0))

    def test_what_the_status_file_says(self):
        rig = Rig(self)
        rig.live()
        rig.keys_on()
        rig.key(b"p")
        rig.h.tell(time.monotonic(), True)
        st = json.loads(slurp(self.root + hdmi.STATUS))
        self.assertEqual((st["v"], st["mode"], st["keys"], st["control_connection"], st["sent"]), (2, "live", {"on": True, "why": ""}, True, 1))
        self.assertNotIn("session", st, "there is none")
        self.assertEqual(st["console"], {"tty": "tty7", "kernel_console": False, "in_front": "tty7", "rows": 33, "cols": 120, "font": "Lat15-TerminusBold32x16"})
        self.assertEqual(st["display"]["framebuffer"], "1920x1080")
        self.assertTrue(st["display"]["visible"])
        self.assertTrue(st["display"]["monitor"])
        self.assertEqual(st["display"]["connectors"][0], {"name": "card0-HDMI-A-1", "status": "connected", "enabled": "enabled", "edid_bytes": 128, "modes": 2})
        self.assertEqual(st["dashboard"]["links"], 3)
        self.assertEqual(os.stat(self.root + hdmi.STATUS).st_mode & 0o777, 0o644)
        self.assertNotIn(CODE, json.dumps(st))
        self.assertEqual((st["counts"]["keys_on"], st["counts"]["keys"], st["counts"]["asked"]), (1, 1, 1), "keys are counted, never which")
        self.assertEqual([k for k in st["counts"] if "sign" in k or "prompt" in k], [])


@unittest.skipIf(WHY, WHY)
class TheProgram(Fixture):
    """bin/smartspot-hdmi itself, started on a pty as its unit starts it on a console."""

    def setUp(self):
        super().setUp()
        self.term = Term()
        self.addCleanup(self.term.close)

    def start(self, **status):
        self.ctl.status.update(status)
        self.inetd = Inetd(self.root, self.term.path)
        self.addCleanup(self.inetd.close)
        self.notes = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.notes.bind(self.root + "/run/notify")
        self.notes.setblocking(False)
        self.addCleanup(self.notes.close)
        self.told = []
        self.proc = subprocess.Popen([sys.executable, "-I", "-B", os.path.join(BIN, "smartspot-hdmi")], stdin=self.term.slave, stdout=self.term.slave,
                                     stderr=subprocess.PIPE, env={"SMARTSPOT_SETUP_TEST_ROOT": self.root, "PATH": self.root + "/bin",
                                                                  "NOTIFY_SOCKET": self.root + "/run/notify"})
        self.addCleanup(self.stop)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)
        if self.proc.stderr:
            self.proc.stderr.close()

    def status(self):
        self.term.pump()
        while True:
            try:
                self.told += self.notes.recv(4096).decode().split("\n")
            except (BlockingIOError, OSError):
                break
        try:
            with open(self.root + hdmi.STATUS, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def test_it_starts_says_so_shows_the_dashboard_and_stops_cleanly(self):
        with open(self.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write("tty1\n")                           # as when a unit starts: the console of the start is in front
        before = termios.tcgetattr(self.term.slave)
        self.start()
        self.wait(lambda: self.status().get("mode") == "live" and "READY=1" in self.told, "the dashboard, and systemd told", 20)
        st = self.status()
        self.assertEqual(st["counts"]["front_asked"], 1, "this console is asked to the front, once")
        self.assertEqual(self.told.count("READY=1"), 1)
        self.assertIn("ON0TST-HS", self.term.vt.text())
        self.assertEqual((st["v"], st["keys"]), (2, {"on": False, "why": "another console is in front"}), "the console of the start is in front: no keys")
        self.term.type(b"p")                            # (the kernel would give it to that console; here it arrives, and is nothing)
        time.sleep(0.5)
        self.assertEqual(self.hot.keys().count(hdmigate.KEY), 0)
        with open(self.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write("tty7\n")
        self.wait(lambda: self.status().get("keys", {}).get("on") and self.status().get("control_connection"), "the keys are on, by themselves")
        self.assertEqual(self.hot.said(hdmigate.KEY), [], "and nothing was asked: not by that, and not the P of before")
        self.term.type(b"p")
        self.wait(lambda: [m.get("cmd") for m in self.hot.said(hdmigate.KEY)] == ["park"], "P parks, once")
        self.wait(lambda: "WATCHDOG=1" in self.told and any(t.startswith("STATUS=the dashboard, 120x33") for t in self.told), "systemd is told it is alive")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(15), 0)
        self.term.pump()
        self.assertTrue(self.term.raw.rstrip(b"\x1b[H").endswith(b"\x1b[2J") and b"\x1b]R" in self.term.raw[-40:], "the console is given back as it was")
        self.assertEqual(self.term.vt.text().strip(), "")
        self.assertTrue(self.term.vt.cursor)
        self.assertEqual(termios.tcgetattr(self.term.slave), before)
        self.assertEqual(self.status()["mode"], "stopped")
        self.wait(lambda: self.hot.keys() == [], "every connection is closed")
        err = self.proc.stderr.read().decode()
        self.assertIn("the screen: the keys are on", err)
        self.assertNotIn("signed in", err)
        self.assertNotIn("claim-check", self.ctl.ops())
        for where_, what in (("its log", err), ("its status file", json.dumps(self.status())), ("what it told systemd", "\n".join(self.told))):
            self.assertNotIn(CODE, what, where_)
        self.assertNotIn(CODE.encode(), self.term.raw, "and it was never on the screen")
        self.assertEqual(self.hot.said(hdmigate.KEY), [{"cmd": "park", "id": "h1"}])

    def test_without_a_display_it_says_ready_at_once_and_waits(self):
        display(self.root, False, fb="")
        with open(self.root + "/sys/class/tty/tty0/active", "w", encoding="ascii") as f:
            f.write("tty1\n")
        began = time.monotonic()
        self.start()
        self.wait(lambda: self.status().get("mode") == "dark" and "READY=1" in self.told, "ready", 15)
        self.assertLess(time.monotonic() - began, 6, "the start of the unit does not wait for a display")
        time.sleep(1.5)
        self.assertEqual(self.ctl.ops(), [])
        self.assertEqual(self.hot.frames, [])
        self.assertEqual(self.status()["counts"]["front_asked"], 1, "its console is in front for when a display comes")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(15), 0)

    def test_when_the_terminal_goes_away_it_ends_for_systemd_to_start_it_again(self):
        self.start()
        self.wait(lambda: self.status().get("mode") == "live", "running", 20)
        self.term.close()
        self.assertEqual(self.proc.wait(15), 1)
        self.assertIn("the terminal is gone", self.proc.stderr.read().decode())

    def test_it_runs_on_a_terminal_and_says_what_it_takes(self):
        env = {"SMARTSPOT_SETUP_TEST_ROOT": self.root, "PATH": self.root + "/bin"}
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(BIN, "smartspot-hdmi")], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
                           check=False, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("this runs on a terminal", r.stderr)
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(BIN, "smartspot-hdmi"), "--force"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           env=env, check=False, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--probe", r.stderr)
        self.assertEqual(self.ctl.ops(), [])

    def test_what_a_monitor_says_of_itself_is_counted_by_reading_it(self):
        with mock.patch.object(os.path, "getsize", return_value=0):     # what the kernel says of every such file in /sys, full or not
            got = hdmi.connectors(self.env)
        self.assertEqual([(c[0], c[1], c[3]) for c in got], [("card0-HDMI-A-1", "connected", 128), ("card0-HDMI-A-2", "disconnected", 0)])
        display(self.root, False, fb="")
        self.assertEqual([(c[1], c[3]) for c in hdmi.connectors(self.env)], [("disconnected", 0), ("disconnected", 0)])
        os.chmod(self.root + "/sys/class/drm/card0-HDMI-A-1/edid", 0)
        self.assertEqual([c[3] for c in hdmi.connectors(self.env)], [0, 0], "one that cannot be read counts as none")

    def test_the_probe_tells_the_display_and_the_keyboard_apart(self):
        env = {"SMARTSPOT_SETUP_TEST_ROOT": self.root, "PATH": self.root + "/bin"}
        for there, fb in ((True, "1920,1080"), (False, "")):
            display(self.root, there, fb)
            r = subprocess.run([sys.executable, "-I", "-B", os.path.join(BIN, "smartspot-hdmi"), "--probe"], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, env=env, check=False, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            got = json.loads(r.stdout)
            self.assertEqual(got["keyboards"], ["Made-up Keyboard"], "a keyboard is there whether a display is or not, and a remote control is no keyboard")
            self.assertEqual(got["picture_possible"], there)
            self.assertEqual(got["connectors"][0]["status"], "connected" if there else "disconnected")
            self.assertEqual(got["connectors"][0]["edid_bytes"], 128 if there else 0)
            self.assertEqual(got["framebuffer"], "1920x1080" if there else "")
            self.assertEqual(got["font_for_it"], "Lat15-TerminusBold32x16" if there else "")
            self.assertEqual((got["console_in_front"], got["console_driver"], got["blank_after_s"]), ("tty7", ["(S) dummy device:1"], "0"))
        self.assertEqual(self.ctl.ops(), [], "it reads what the kernel says, and asks nobody")
        self.assertEqual(self.hot.frames, [])


if __name__ == "__main__":
    if WHY:
        sys.stderr.write("test_hdmi: skipped: %s\n" % WHY)
    unittest.main()
