"""A whole SmartSPOT in a container: systemd, the hotspot program, the setup service
and its pages, NetworkManager and a network cable, with the board from fakehw.c and
the reflector from reflector.py.

Everything is what a unit has and is installed as image/customize.sh does it: the
units of systemd/ and image/systemd/ as they are, the controller as root, the pages
as their own user in their sandbox. Added for the test are a drop-in that lets the
daemon write the stand-in board's log, and a start gate that can be shut (what the
TLV320AIC3204 image can have).

Only ever inside the container that tests/apply/run starts (no network but its own
loopback, real systemd as process 1): need() refuses anywhere else.
"""
import glob
import http.client
import json
import os
import pwd
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

RIG, SRC = "/rig", os.environ.get("RIG_SRC", "/src")
CONF, MARK, STATUS = "/etc/smartspotd/smartspotd.conf", "/etc/smartspotd/links.saved", "/run/smartspotd/links"
STATE, KEPT = "/var/lib/smartspot-setup/state.json", "/var/lib/smartspot-setup/links-before.conf"
BUTTONS = "/var/lib/smartspot-setup/buttons.json"
LIB, BOARD = "/usr/local/lib/smartspot-setup", "/run/fakehw"
UNIT, HOUSE = "10.55.0.50", "10.55.0.1"
FRONT, SETTINGS = "unit.tail0000.ts.net", "/etc/smartspot-setup/setup.conf"     # the name of an HTTPS frontend, and where the owner writes it down
KEYS = {"Q0AAA": "rig-key-a", "Q0BBB": "rig-key-b", "Q0CCC": "rig-key-c", "Q0DDD": "rig-key-d"}
HOTSPOT = "smartspotd.service"

CONFIG = """\
# a configuration for the test rig; every name and key in it is made up
[reflector]
domain        =
host          = 127.0.0.1:5300            # reflector.py
port          = 5300
auth_mode     = authkey
auth_key      = rig-key-a
username      = Q0AAA                     # who signs in
name          = Rig
default_tg    = 91
monitor_tgs   = 92, 93

[reflector2]
domain        =
host          =

[node]
callsign      = Q0XYZ
sysop         = Q0XYZ
location      = Testville
cert_email    = rig@example.invalid
linger_sec    = 30

[audio]
alsa_device   = plughw:0
announce_mode = cw

[gpio]
chip          = /dev/gpiochip0

[radio.main]
serial_port   = /run/fakehw/serial
audio_channel = mono
ptt_line      = 16
cos_line      = 12
band          = uhf
freq_rx       = 434.9250
freq_tx       = 434.9250
bandwidth     = 0
squelch       = 5
volume        = 4

[slots]
1 = svxlink
2 = none
3 = none
4 = svxlink2

[control]
enabled       = on
bind          = 127.0.0.1:9999
username      = hotspot
password      =

[log]
level         = debug
"""


def need():
    if not os.path.exists("/run/.containerenv") or sorted(os.listdir("/sys/class/net")) not in (["lo"], ["eth0", "lo"]):
        sys.exit("only in the container that tests/apply/run starts")
    with open("/proc/1/comm", encoding="ascii") as f:
        if f.read().strip() != "systemd":
            sys.exit("systemd is not process 1 here")


def sh(*cmd, check=True):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90, check=False)
    if check and r.returncode:
        raise AssertionError("%s: %s" % (" ".join(cmd), r.stdout.decode()))
    return r.stdout.decode()


def put(path, text, mode=0o644, owner=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".rig", "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path + ".rig", mode)
    if owner:
        shutil.chown(path + ".rig", *owner)
    os.replace(path + ".rig", path)


def get(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def wait(what, seconds, step=0.1):
    """What what() gives as soon as it is something, else the last of it."""
    end = time.monotonic() + seconds
    while True:
        v = what()
        if v or time.monotonic() >= end:
            return v
        time.sleep(step)


def show(*props):
    out = dict(x.split("=", 1) for x in sh("systemctl", "show", HOTSPOT, *["-p" + p for p in props]).splitlines())
    return out[props[0]] if len(props) == 1 else [out[p] for p in props]


def pid():
    return int(show("MainPID"))


# ---- the unit -------------------------------------------------------------------------------------------

def install():
    """What image/customize.sh does, as far as these services go."""
    for g in ("audio", "gpio", "dialout"):
        sh("groupadd", "-rf", g)
    for user, groups in (("smartspot", "audio,gpio,dialout"), ("smartspot-setup", "")):
        try:
            pwd.getpwnam(user)
        except KeyError:
            sh("useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", *(["-G", groups] if groups else []), user)
    shutil.copytree(SRC + "/image/setup/smartspot_setup", LIB + "/smartspot_setup", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SRC + "/image/setup/bin", LIB + "/bin", dirs_exist_ok=True)
    for f in os.listdir(LIB + "/bin"):
        os.chmod(LIB + "/bin/" + f, 0o755)
    os.makedirs("/usr/local/sbin", exist_ok=True)
    shutil.copy(RIG + "/" + os.environ.get("RIG_DAEMON", "smartspotd"), "/usr/local/sbin/smartspotd")
    shutil.copytree(SRC + "/web", "/usr/local/share/smartspotd/web", dirs_exist_ok=True)
    put("/etc/smartspot-setup/setup.conf", get(SRC + "/image/etc/setup.conf"))
    put("/etc/smartspot-setup/system.conf", "SSH_USER=sysop\n")
    os.makedirs("/etc/smartspotd", exist_ok=True)
    shutil.chown("/etc/smartspotd", "root", "smartspot")
    os.chmod("/etc/smartspotd", 0o770)
    etc = "/etc/systemd/system/"
    shutil.copy(SRC + "/systemd/" + HOTSPOT, etc + HOTSPOT)
    for f in os.listdir(SRC + "/image/systemd"):
        if f.endswith(".service"):
            shutil.copy(SRC + "/image/systemd/" + f, etc + f)
    os.makedirs(etc + HOTSPOT + ".d", exist_ok=True)
    for f in ("10-image.conf", "15-links.conf"):        # the ones of every image; the others ask for the board and the card of a target
        shutil.copy(SRC + "/image/systemd/" + HOTSPOT + ".d/" + f, etc + HOTSPOT + ".d/" + f)
    put(etc + HOTSPOT + ".d/90-rig.conf", "[Service]\nReadWritePaths=%s\nExecCondition=/opt/rig/gate\n" % BOARD)
    put("/opt/rig/gate", "#!/bin/sh\necho gate >>%s/gates\n[ ! -e %s/shut ]\n" % (BOARD, BOARD), 0o755)
    shutil.copy(RIG + "/libfakehw.so", "/opt/rig/libfakehw.so")
    os.makedirs(BOARD, exist_ok=True)
    os.chmod(BOARD, 0o777)
    put(BOARD + "/cos", "0\n", 0o666)
    put("/etc/NetworkManager/conf.d/rig.conf", "[main]\nplugins=keyfile\nno-auto-default=*\n[keyfile]\n"
        "unmanaged-devices=except:interface-name:eth0\n[logging]\nlevel=WARN\n")
    put("/etc/NetworkManager/system-connections/cable.nmconnection", "[connection]\nid=cable\ntype=ethernet\n"
        "uuid=0b9a3c62-5f5e-4d0e-9c39-1f6f2a7d3b11\ninterface-name=eth0\n[ipv4]\nmethod=manual\naddress1=%s/24\n"
        "[ipv6]\nmethod=disabled\n" % UNIT, 0o600)


def configure(text=CONFIG):
    put(CONF, text, 0o660, ("root", "smartspot"))


def forget():
    """As if nothing had ever been saved, locked or muted on this unit (neither service runs)."""
    for f in [MARK, KEPT, BUTTONS, BOARD + "/shut", BOARD + "/codec", BOARD + "/gain", BOARD + "/jam", BOARD + "/rssi_ms", BOARD + "/ear", "/var/lib/smartspotd/cal_input"] + glob.glob("/var/lib/smartspotd/**/mutelock", recursive=True):
        if os.path.exists(f):
            os.remove(f)
    if os.path.exists(STATE):
        state = json.loads(get(STATE))
        if state.pop("links", None):
            put(STATE, json.dumps(state), 0o600)


class House:
    """The other end of the unit's network cable, in a network namespace of its own."""

    def __init__(self):
        self.proc = subprocess.Popen(["unshare", "-n", "sleep", "infinity"])
        wait(lambda: os.readlink("/proc/%d/ns/net" % self.proc.pid) != os.readlink("/proc/self/ns/net"), 5)
        here = ["nsenter", "-t", str(self.proc.pid), "-n"]
        sh("ip", "link", "add", "eth0", "type", "veth", "peer", "name", "up0")
        sh("ip", "link", "set", "up0", "netns", str(self.proc.pid))
        sh(*here, "ip", "addr", "add", HOUSE + "/24", "dev", "up0")
        sh(*here, "ip", "link", "set", "up0", "up")
        sh("ip", "link", "set", "eth0", "up")

    def connect(self, port=80, timeout=20):
        out = []

        def there():                    # a thread of its own goes there; the socket it makes stays there
            fd = os.open("/proc/%d/ns/net" % self.proc.pid, os.O_RDONLY)
            try:
                os.setns(fd, os.CLONE_NEWNET)
                out.append(socket.create_connection((UNIT, port), timeout))
            except OSError as e:
                out.append(e)
            finally:
                os.close(fd)

        t = threading.Thread(target=there)
        t.start()
        t.join()
        if isinstance(out[0], OSError):
            raise out[0]
        return out[0]


class Page:
    """Somebody at the dashboard, on another machine in the house: what a browser there sends."""
    HOST, ORIGIN, ADDS = UNIT, "http://" + UNIT, {}

    def __init__(self, house):
        self.house, self.cookie, self.token = house, "", ""

    def connect(self):
        return self.house.connect()

    def http(self, method, path, form=None):
        conn = http.client.HTTPConnection(self.HOST)
        conn.sock = self.connect()
        head = dict(self.ADDS, Host=self.HOST, Origin=self.ORIGIN)
        if self.cookie:
            head["Cookie"] = self.cookie
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form)
            head["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            conn.request(method, path, body, head)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read().decode("utf-8", "replace")
        finally:
            conn.close()

    def sign_in(self):
        token = re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", self.http("GET", "/setup/")[2]).group(1)
        code = json.loads(get(STATE))["claim"]
        self.cookie = self.http("POST", "/login", {"token": token, "code": code})[1].get("set-cookie", "").split(";")[0]
        assert self.cookie, "the setup code did not sign in"
        return self

    def links(self):
        status, _, text = self.http("GET", "/dashboard/links")
        assert status == 200, (status, text)
        got = json.loads(text)
        self.token = got["token"]
        return got

    def post(self, op, data, token=None):
        if token is None and not self.token:
            self.links()
        status, _, text = self.http("POST", "/dashboard/links", {"token": self.token if token is None else token, "op": op, "data": json.dumps(data)})
        return status, (json.loads(text) if text.startswith("{") else text)

    def save(self, **sets):
        """save(reflector__username="Q0BBB"): the status and the answer of a change of settings."""
        return self.post("set", {"sets": [dict(zip(("section", "key"), k.split("__")), value=v) for k, v in sets.items()]})

    def aliases(self, section, *entries):
        """What the page of before sent for the aliases of a link: they are retired, and it is refused."""
        return self.post("aliases", {"section": section, "aliases": [{"key": k, "name": n} for k, n in entries]})

    def radio(self):
        status, _, text = self.http("GET", "/dashboard/radio")
        assert status == 200, (status, text)
        got = json.loads(text)
        self.token = got["token"]
        return got

    def set_radio(self, op, data, token=None):
        """A request of the Radio tab ("channel", "level", "test-start", ...)."""
        if token is None and not self.token:
            self.links()
        status, _, text = self.http("POST", "/dashboard/radio", {"token": self.token if token is None else token, "op": op, "data": json.dumps(data)})
        return status, (json.loads(text) if text.startswith("{") else text)

    def buttons(self):
        status, _, text = self.http("GET", "/dashboard/buttons")
        assert status == 200, (status, text)
        got = json.loads(text)
        self.token = got["token"]
        return got

    def set_button(self, op="put", **data):
        """A request of the Buttons tab. put: set_button(title="x", section="reflector2", target="8"), the rest as that link has it."""
        got = self.buttons()
        if op == "put":
            there = [l["dest"] for l in got["links"] if l["section"] == data["section"]]
            data = dict({"id": "", "dest": there[0] if there else "", "by": "number", "call": ""}, **data)
        status, _, text = self.http("POST", "/dashboard/buttons", {"token": self.token, "op": op, "data": json.dumps(data)})
        return status, (json.loads(text) if text.startswith("{") else text)

    def at(self):
        """(state, why) of the last save, as the page is told."""
        a = self.links()["apply"]
        return (a["state"], a["why"]) if a else None


class Through(Page):
    """Somebody who comes through an HTTPS frontend of the owner's: what a program on the unit itself asks, which passes the pages on
    under a name of its own, and what it adds."""
    HOST, ORIGIN = FRONT, "https://" + FRONT
    ADDS = {"X-Forwarded-Host": FRONT, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.7", "Tailscale-User-Login": "somebody@example.com"}

    def connect(self):
        return socket.create_connection(("127.0.0.1", 8443), 20)


class Dash:
    """The WebSocket of the dashboard that this page has open, as a browser's: what is said there, and what is heard."""

    def __init__(self, page):
        self.s, self.buf, self.over, self.n = page.connect(), b"", False, 0
        head = dict(page.ADDS, Host=page.HOST, Origin=page.ORIGIN, Cookie=page.cookie, Upgrade="websocket", Connection="Upgrade")
        head.update({"Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": "c21hcnRzcG90LXJpZy0xMg=="})
        self.s.sendall(("GET /dashboard/ws HTTP/1.1\r\n" + "".join("%s: %s\r\n" % h for h in head.items()) + "\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            chunk = self.s.recv(4096)
            assert chunk, "the connection was closed"
            self.buf += chunk
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        assert b" 101 " in head.split(b"\r\n")[0], head

    def say(self, **m):
        data = json.dumps(m).encode()
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))
        self.s.sendall(b"\x81" + size + b"\0\0\0\0" + data)

    def frames(self, seconds):
        """What comes within that time: messages as they are read, sound as bytes. self.over: the other side has closed it."""
        end = time.monotonic() + seconds
        while True:
            while len(self.buf) >= 4:
                n, at = self.buf[1] & 0x7F, 2
                if n == 126:
                    n, at = struct.unpack(">H", self.buf[2:4])[0], 4
                if len(self.buf) < at + n:
                    break
                op, data, self.buf = self.buf[0] & 15, self.buf[at:at + n], self.buf[at + n:]
                if op in (1, 2):
                    yield json.loads(data) if op == 1 else data
            left = end - time.monotonic()
            if left <= 0 or self.over:
                return
            self.s.settimeout(left)
            try:
                chunk = self.s.recv(65536)
            except socket.timeout:
                return
            except OSError:
                chunk = b""
            self.over = not chunk
            self.buf += chunk

    def ask(self, cmd, **more):
        self.n += 1
        self.say(id="d%d" % self.n, cmd=cmd, **more)
        for m in self.frames(5):
            if isinstance(m, dict) and m.get("id") == "d%d" % self.n:
                return m
        raise AssertionError("no answer to %s" % cmd)

    def meter(self, seconds):
        """The readings of that time."""
        out, end = [], time.monotonic() + seconds
        while time.monotonic() < end and not self.over:
            self.say(cmd="meter", t=1)
            out += [m for m in self.frames(min(2, end - time.monotonic())) if isinstance(m, dict) and m.get("type") == "meter"]
        return out

    def sound(self, seconds, stream):
        """[(number, samples)] of the blocks of that stream, each acknowledged as the page does it. self.sides: which side each is of."""
        out, self.sides = [], []
        for m in self.frames(seconds):
            if isinstance(m, bytes) and struct.unpack("<H", m[2:4])[0] == stream:
                n = struct.unpack("<I", m[4:8])[0]
                out.append((n, struct.unpack("<%dh" % ((len(m) - 8) // 2), m[8:])))
                self.sides.append({0: "in", 1: "out"}[m[1]])
                self.say(cmd="heard", stream=stream, n=n)
        return out


class Control:
    """The hotspot program's own control port on this machine's loopback, as its dashboard uses it (docs/API.md)."""

    def __init__(self):
        self.s = self.f = None
        self.s = socket.create_connection(("127.0.0.1", 9999), 5)
        self.f = self.s.makefile("rwb")
        self.n = 0

    def ask(self, cmd, **more):
        self.n += 1
        self.f.write(json.dumps(dict(more, id="r%d" % self.n, cmd=cmd)).encode() + b"\n")
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                raise AssertionError("the control port closed the connection")
            got = json.loads(line)
            if got.get("id") == "r%d" % self.n:
                return got

    def __del__(self):
        for x in (self.f, self.s):
            if x:
                x.close()

    def selected(self):
        return self.ask("get_state")["result"]["engine"]["selected"]


def start(house):
    """Switch the unit on and wait until somebody in the house reaches its pages."""
    sh("systemctl", "daemon-reload")
    sh("systemctl", "restart", "NetworkManager.service")       # it was up before the cable and its profile were there
    sh("systemctl", "start", "smartspot-setup.service")
    sh("systemctl", "start", HOTSPOT)

    def up():
        try:
            return Page(house).http("GET", "/setup/")[0] == 200
        except OSError:
            return False

    if not wait(up, 60, 0.5):
        raise AssertionError("the setup pages did not come up:\n" + sh("journalctl", "-b", "--no-pager", "-n", "60", check=False))


def board(since=0):
    """[(ms, what)] from the board's log, from that time (ms, CLOCK_MONOTONIC) on."""
    out = []
    for line in get(BOARD + "/log").splitlines():
        t, what = line.split(" ", 1)
        if int(t) >= since:
            out.append((int(t), what))
    return out


def keyed(since=0):
    """How often the transmitter was keyed."""
    return [t for t, what in board(since) if what == "ptt 1"]


def now_ms():
    return int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1000)


def squelch(is_open):
    with open(BOARD + "/cos", "r+", encoding="ascii") as f:
        f.write("1" if is_open else "0")


def journal(since=None, unit=HOTSPOT):
    return sh("journalctl", "-b", "--no-pager", "-o", "cat", "-u", unit, *(["--since", "@%d" % since] if since else []), check=False)
