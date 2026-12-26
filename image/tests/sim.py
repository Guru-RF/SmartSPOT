# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""A unit on a table that does not exist: the world the onboarding is tested in.

World plays what the real programs would say (nmcli, systemctl, nft, iw, ...)
from a model of the things that matter: a network cable that has a link or
not, a LAN that hands out addresses or not, Wi-Fi networks in the air with
their passphrases, a NetworkManager that joins what it knows by itself, tries
a few times and gives up for a while, and one radio that is either an access
point or a station. Time is a number that the test moves; nothing sleeps and
nothing touches the machine the tests run on.

The formats are the ones NetworkManager 1.52 prints (tests/container checks
that against the real one, on virtual Ethernet). The key files are the ones
netctl.py writes: World reads them back from the test's directory with a
reader of its own, so a passphrase that was written wrong is a passphrase
that does not join.

SimEnv is an env.Env whose run() and spawn() go to the World.
"""
import ipaddress
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))

from smartspot_setup.env import TEST_MARK, Env  # noqa: E402  pylint: disable=wrong-import-position

AP_ADDRESS = "192.168.249.1/24"
SERIAL = "10000000a1b2c3d4"


def kf_unescape(value):
    """A GKeyFile string value, read the way glib does (written here anew, not shared with netctl)."""
    out, i = [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            n = value[i + 1]
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(n, "\\" + n))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def read_keyfile(text):
    """{section: {key: value}} of a NetworkManager key file."""
    out, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            cur = out.setdefault(s[1:-1], {})
        elif cur is not None and "=" in line:
            k, v = line.split("=", 1)
            cur[k.strip()] = v.lstrip(" \t")
    return out


def ssid_of(value):
    if re.fullmatch(r"(\d+;)+", value):
        return bytes(int(x) for x in value.split(";") if x).decode("utf-8", "replace")
    return kf_unescape(value)


class Job:
    """What env.spawn() gives back: a `nmcli --wait N connection up` under way."""

    def __init__(self, world, uuid):
        self.world, self.uuid, self.result, self.stopped = world, uuid, None, False

    def done(self):
        return self.result

    def stop(self):
        self.stopped = True


class Hotspot:
    """smartspotd on this unit, as others see it: what systemd says of it, and the file in which it says what
    it runs on (src/apply.c). What is going on on the channel, which configurations it comes up with and what
    a change takes is what the test says. The real program under the real systemd: tests/apply."""

    UNIT, MARK, RUN = "smartspotd.service", "/etc/smartspotd/links.saved", "/run/smartspotd"

    def __init__(self, world, knows=True):
        self.world, self.knows = world, knows       # knows=False: from before it took over saved links
        self.busy = ""                              # what is going on on the channel ("": nothing)
        self.bad = lambda text: False               # a configuration it does not stay up with
        self.takes = lambda old, new: "restart"     # what a change takes: "live", "restart", "manual" or "refused"
        self.gate = True                            # what the start conditions of the unit say
        self.limit = 0                              # systemd gives up after so many failures in a row (0: it goes on)
        self.lasts = 0                              # seconds until a bad configuration brings it down
        self.starts = []                            # (time, the configuration it read, quietly)
        self.state, self.sub, self.result = "inactive", "dead", "success"
        self.pid, self.restarts, self.failures = 0, 0, 0
        self.again = None                           # when systemd starts it again
        self.since = 0.0
        self.active = self.wanted = self.text = ""
        self.said, self.why, self.still = "", "", None
        self.changed, self.checked, self.quiet = 0.0, False, False
        world.hotspot = self

    def _read(self, path):
        try:
            with open(self.world.p(path), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def _say(self, state, why=""):
        self.said, self.why = state, why
        if not self.knows:
            return
        more = "quiet=1\nlink=svxlink\nname=rig.example\ntg=home\ncall=\nlocked=0\n" if state == "leaving" or (state == "starting" and self.quiet) else ""
        with open(self.world.p(self.RUN + "/links.new"), "w", encoding="utf-8") as f:
            f.write("pid=%d\nactive=%s\nwanted=%s\nstate=%s\nwhy=%s\n%s" % (self.pid, self.active, self.wanted, state, why, more))
        os.replace(self.world.p(self.RUN + "/links.new"), self.world.p(self.RUN + "/links"))

    def _down(self, state, result):
        self.state, self.sub, self.result, self.again = state, "dead" if state == "inactive" else "failed", result, None
        shutil.rmtree(self.world.p(self.RUN), ignore_errors=True)       # RuntimeDirectoryPreserve=restart: a stop removes it

    def _run(self):
        """One start, by whoever."""
        self.again = None
        if not self.gate:
            return self._down("inactive", "exec-condition")
        os.makedirs(self.world.p(self.RUN), exist_ok=True)
        note = self._read(self.RUN + "/links").splitlines()
        self.quiet = "quiet=1" in note and ("state=leaving" in note or "state=starting" in note)
        self.pid = 4000 + len(self.starts)
        self.since, self.still = self.world.now, None
        self.active = self.wanted = self._read(self.MARK).strip() if self.knows else ""
        self.text = self._read("/etc/smartspotd/smartspotd.conf")
        self.state, self.sub, self.result = "active", "running", "success"
        self.starts.append((self.world.now, self.text, self.quiet))
        self._say("starting")
        if self.bad(self.text) and not self.lasts:
            self.crash()
        return None

    def crash(self, status="exit-code"):
        self.failures += 1
        if self.limit and self.failures >= self.limit:
            return self._down("failed", "start-limit-hit")
        self.state, self.sub, self.result, self.again = "activating", "auto-restart", status, self.world.now + 2
        return None

    def start(self):
        if self.state in ("inactive", "failed"):
            self.restarts = 0
            if self.state == "failed" and self.failures:
                return 1, "", "Job for smartspotd.service failed: start request repeated too quickly."
            self._run()
        return 0, "", ""

    def stop(self):
        self._down("inactive", "success")

    def step(self):
        """A second later."""
        now = self.world.now
        if self.again is not None and now >= self.again:
            self.restarts += 1
            self._run()
            return
        if self.state != "active":
            return
        if self.bad(self.text) and now - self.since >= self.lasts:
            self.crash()
            return
        if not self.knows:
            return
        there = os.path.exists(self.world.p(self.MARK))
        word = self._read(self.MARK).strip() if there else self.active          # taken away: so is the save
        if (word or not there) and word != self.wanted:
            self.wanted, self.changed, self.checked = word, now, False
        if now - self.since < 20:
            return
        self.failures, self.quiet = 0, False
        self.still = None if self.busy else now if self.still is None else self.still
        if self.wanted == self.active:
            self._say("running")
        elif now - self.changed < 5:
            self._say("waiting", "settling")
        elif not self.checked or (self.said == "waiting" and self.still is not None and now - self.still >= 2):
            text = self._read("/etc/smartspotd/smartspotd.conf")
            how = self.takes(self.text, text) if text != self.text else "live"
            if how == "live":
                self.text, self.active = text, self.wanted
                self._say("running")
            elif how == "restart" and self.checked:
                self._say("leaving")
                self.state, self.sub, self.again = "activating", "auto-restart", now + 2
            elif how == "restart":
                self._say("waiting", self.busy or "still")
            else:
                self._say(how, {"manual": "other", "refused": "config"}[how])
            self.checked = True
        elif self.said == "waiting":
            self._say("waiting", self.busy or "still")

    def show(self):
        return {"ActiveState": self.state, "SubState": self.sub, "Result": self.result, "NRestarts": str(self.restarts),
                "MainPID": str(self.pid if self.state == "active" else 0), "ActiveEnterTimestampMonotonic": str(int(self.since * 1e6))}


class World:
    def __init__(self, root, ethernet=True, wifi=True):
        self.root = root
        self.now = 1000.0
        self.calls = []                 # (argv, was something given on standard input)
        self.stdin = []                 # everything that was ever given on standard input
        self.events = []                # (time, what) for the tests to count
        # --- the cable
        self.eth_present = ethernet     # a Zero 2 W has no socket for one
        self.cable = False              # a link
        self.eth_no_v4 = False          # "connected" on IPv6 link-local alone: nothing gave an IPv4 address
        self.lan_dhcp = True            # the LAN hands out addresses
        self.eth_state, self.eth_t = 20, self.now
        self.eth_address = "192.168.1.50/24"    # what the LAN's DHCP server gives the unit
        self.vpn = False                # a VPN interface is up: True as Tailscale's (not NetworkManager's),
                                        # "managed" as one NetworkManager itself has connected
        self.eth_metric, self.wifi_metric = 100, 600    # of each one's default route, as NetworkManager has them (None: none)
        self.route_words = None         # a function that writes a route as some other NetworkManager would (netinfo.py)
        self.fields = ""                # the fields of the last `nmcli -f ... device show` (routes only when they were asked for)
        self.eth_tries = 0
        self.eth_blocked_until = 0.0
        # --- the radio
        self.wifi_present = wifi
        self.wifi_blocked = True        # Raspberry Pi OS: blocked until somebody says so
        self.wifi_state, self.wifi_t = 20, self.now
        self.wifi_conn = ""             # the profile it is on, or going to
        self.wifi_phase = ""            # "assoc" | "ip" while going there
        self.wifi_free_since = self.now
        self.air = {}                   # ssid -> {"psk", "signal", "dhcp", "security"}
        self.stations = 0               # devices on the setup network
        self.jobs = []
        self.tries = {}                 # uuid -> times it failed by itself
        self.blocked_until = {}         # uuid -> NetworkManager leaves it alone until then
        self.scan_asked = None
        # --- NetworkManager and systemd
        self.nm_running = True
        self.profiles = {}              # uuid -> {"type", "mode", "ssid", "psk", "hidden", "auto", "path"}
        self.units = {}                 # name -> "active"
        self.hotspot = None             # the hotspot program, for the tests that are about it (Hotspot)
        self.enabled = set()
        self.nft = {}                   # "inet name" -> the rules it was given
        self.nft_broken = False
        self.country = ""
        self.ap_refuses = False         # the radio will not do an access point
        # Asked to join a network that is not in its list right now, NetworkManager 1.52 tries anyway
        # (an explicit request counts as "it may be hidden") and gives up after a while. strict_up: it
        # refuses at once instead. The controller has to cope with both.
        self.strict_up = False
        self.enabling = ""              # `systemctl enable`: "": as it should; "fails": exit 1, and nothing is enabled; "silent":
                                        # exit 0, and nothing is enabled; "runtime": until the next start of the unit only
        # Tailscale, as the card's 1.106.4 was seen to answer (by itself, and with a stand-in control server; no tailnet)
        self.tailscale = {"state": "NeedsLogin", "url": "", "authkey_seen": None, "up_args": None, "fail": "",
                          "identity": False,            # a node key. HaveNodeKey is true then, and left out when there is none
                          "old": False,                 # an older Tailscale, which never says HaveNodeKey
                          "logged_out": True,           # LoggedOut: so on a new unit, and after a logout
                          "ends": "Running",            # what `up` comes to; NeedsMachineAuth: an admin has to approve, and `up` runs out
                          "link": "https://login.tailscale.example/a/0123456789abcdef",    # the AuthURL a login gives
                          "online": True,               # Self.Online: in contact with the tailnet now
                          "expiry": "2027-06-15T12:00:00Z",     # Self.KeyExpiry: when the login runs out; "": it does not
                          "name": "smartspot.tail0000.ts.net",  # Self.DNSName
                          "certs": True,                # the tailnet has HTTPS certificates: CertDomains
                          "away": False,                # nobody can be reached: `logout` fails, and the key stays
                          "serve": None,                # what `tailscale serve status --json` says (None: {}; a str: as it is)
                          "serve_waits": True,          # without certificates `serve --bg` waits for ever; False: exit 0, and nothing done
                          "serve_then": None,           # a function of this dict, after a `serve` that changed something: somebody else at it
                          "serve_fails": None,          # what a `serve` that would change something comes to instead: (status, "", text)
                          "status_extra": None,         # more of `tailscale status --json`, or other values for it
                          "status_raw": None,           # what it says instead (a str): one that does not answer properly
                          # its settings, as `tailscale debug prefs` gives them: what `up` keeps, and what it wants told again
                          # (RouteAll: one made on the unit itself, which no page sets); prefs_raw: what it says instead
                          "prefs": {"RunSSH": False, "Hostname": "", "RouteAll": False}, "prefs_raw": None,
                          # Its hostname, as 1.106.4 was seen to do it (with a stand-in control server, not part of this
                          # repository): tailscaled reads the unit's hostname when it starts (started_as), not again while it runs, and tells
                          # the tailnet that, or its own name (prefs Hostname) when it was given one. The tailnet names the unit after
                          # what it hears when that is new (heard: what it heard last; None: what named it, as the test says), unless
                          # an admin named it there (admin_named).
                          "started_as": None, "heard": None, "admin_named": False,
                          "set_args": None, "set_fails": "",    # the last `tailscale set`; what it fails with instead
                          "missing": False}             # not installed at all
        self.timers = []                # (when, unit, argv) of systemd-run --on-active
        # What the two updates ask (update.py, packages.py). A program that is asked by its path is the hotspot program (_program).
        self.reloads = 0                # `systemctl daemon-reload`
        self.unit_file = "loaded"       # LoadState of the hotspot program's unit
        self.jobs_of = {}               # unit -> argv, of systemd-run without a time: what runs in it
        self.packages = {}              # name -> [its version, the newer one there is ("": none), "": by itself, or why not: "kept" | "adds" | "removes"]
        self.half = []                  # packages that were put in place and not set up: dpkg was cut off
        self.apt_fails = {}             # "update" | "simulate" | "download" | "upgrade" | "configure" -> (status, what is on standard error)
        self.apt_did = []               # those that were done, in their order
        self.apt_then = None            # called with the name of each one before it is done: somebody else at it, the power gone
        # The unit's name (unitname.py): what the kernel has is the file /proc/sys/kernel/hostname under root.
        self.hostnamed = True           # systemd-hostnamed answers (False: hostnamectl cannot reach it)
        self.avahi = True               # Avahi runs and answers on D-Bus
        self.avahi_name = "smartspot"   # what it announces
        self.avahi_taken = set()        # names another device on the network has: Avahi then takes name-2
        self.reload_profiles()

    # ---- files ----------------------------------------------------------------------------------

    def p(self, path):
        return self.root + path

    def reload_profiles(self):
        d = self.p("/etc/NetworkManager/system-connections")
        self.profiles = {}
        if not os.path.isdir(d):
            return
        for name in sorted(os.listdir(d)):
            if name.endswith(".nmconnection"):
                self.load_profile(os.path.join(d, name))

    def load_profile(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                kf = read_keyfile(f.read())
        except OSError:
            return False
        if os.stat(path).st_mode & 0o077:
            return False                # NetworkManager does not read a key file others can read
        c = kf.get("connection", {})
        if "uuid" not in c or c.get("type") != "wifi":
            return False
        w, sec = kf.get("wifi", {}), kf.get("wifi-security", {})
        self.profiles[c["uuid"]] = {
            "type": "802-11-wireless", "mode": w.get("mode", "infrastructure"), "ssid": ssid_of(w.get("ssid", "")),
            "psk": kf_unescape(sec.get("psk", "")), "keymgmt": sec.get("key-mgmt", ""),
            "hidden": w.get("hidden", "false") == "true", "auto": c.get("autoconnect", "true") != "false",
            "path": path, "address": kf.get("ipv4", {}).get("address1", ""), "ipv4": kf.get("ipv4", {}).get("method", ""),
            "ipv6": kf.get("ipv6", {}).get("method", "")}
        return True

    # ---- time -----------------------------------------------------------------------------------

    def advance(self, dt=1.0):
        self.now += dt
        self._ethernet()
        self._wifi()
        self._timers()
        if self.hotspot:
            self.hotspot.step()

    def _set_eth(self, state):
        if state != self.eth_state:
            self.eth_state, self.eth_t = state, self.now

    def _ethernet(self):
        if not self.eth_present or not self.nm_running:
            return
        if not self.cable:
            self._set_eth(20)
            self.eth_tries = 0
            return
        st, t = self.eth_state, self.now - self.eth_t
        if st == 20:
            self._set_eth(30)
        elif st == 30 and t >= 1 and self.now >= self.eth_blocked_until:
            self._set_eth(70)
        elif st == 70:
            if self.lan_dhcp and t >= 3:
                self._set_eth(100)
                self.eth_tries = 0
            elif t >= 45:                           # no answer to DHCP
                self.eth_tries += 1
                if self.eth_tries >= 4:             # NetworkManager gives up for five minutes
                    self.eth_tries, self.eth_blocked_until = 0, self.now + 300
                self._set_eth(30)
        elif st == 100 and not self.lan_dhcp and t >= 600:
            self._set_eth(30)                       # the lease ran out and nobody renews it

    def _set_wifi(self, state, conn=None, phase=""):
        if state != self.wifi_state or (conn is not None and conn != self.wifi_conn):
            self.wifi_t = self.now
        if state == 30 and self.wifi_state != 30:
            self.wifi_free_since = self.now
        self.wifi_state = state
        if conn is not None:
            self.wifi_conn = conn
        self.wifi_phase = phase

    def scan_results(self):
        """What the radio sees. As an access point it does not look; after it was one, a look takes a moment."""
        if not self.wifi_present or self.wifi_blocked or self.ap_active():
            return {}
        if self.now - self.wifi_free_since < 3:
            return {}
        return {ssid: n for ssid, n in self.air.items() if not n.get("hidden")}

    def ap_active(self):
        p = self.profiles.get(self.wifi_conn)
        return bool(p and p["mode"] == "ap" and self.wifi_state == 100)

    def _fail(self, uuid, code, text):
        for j in self.jobs:
            if j.uuid == uuid and j.result is None and not j.stopped:
                j.result = (4, "", "Error: Connection activation failed: (%d) %s\n"
                            "Hint: use 'journalctl -xe NM_CONNECTION=%s + NM_DEVICE=wlan0' to get more details.\n"
                            % (code, text, uuid))
        explicit = any(j.uuid == uuid for j in self.jobs)
        self.jobs = [j for j in self.jobs if j.uuid != uuid]
        if not explicit:
            self.tries[uuid] = self.tries.get(uuid, 0) + 1
            if self.tries[uuid] >= 4:
                self.tries[uuid], self.blocked_until[uuid] = 0, self.now + 300
        self.events.append((self.now, "wifi-failed %s (%d)" % (uuid[:8], code)))
        self._set_wifi(30, "")

    def _wifi(self):
        if not self.wifi_present or not self.nm_running:
            return
        if self.wifi_blocked:
            self._set_wifi(20, "")
            return
        if self.wifi_state == 20:
            self._set_wifi(30, "")
        st, t = self.wifi_state, self.now - self.wifi_t
        p = self.profiles.get(self.wifi_conn)
        if 40 <= st <= 90:
            if p is None:                           # the profile was deleted under it
                self._set_wifi(30, "")
                return
            net = self.air.get(p["ssid"])
            if self.wifi_phase == "assoc":
                if net is None:
                    if t >= 6:
                        self._fail(self.wifi_conn, 53, "The Wi-Fi network could not be found.")
                elif (net.get("psk") or "") != p["psk"]:
                    if t >= 8:                      # the handshake does not complete
                        self._fail(self.wifi_conn, 7, "Secrets were required, but not provided.")
                elif t >= 4:
                    self._set_wifi(70, phase="ip")
            elif self.wifi_phase == "ip":
                if net is None:
                    self._fail(self.wifi_conn, 53, "The Wi-Fi network could not be found.")
                elif net.get("dhcp", True) and t >= 3:
                    self._set_wifi(100)
                    self.tries.pop(self.wifi_conn, None)
                    self.events.append((self.now, "wifi-joined " + p["ssid"]))
                    for j in self.jobs:
                        if j.uuid == self.wifi_conn and j.result is None:
                            j.result = (0, "Connection successfully activated\n", "")
                    self.jobs = [j for j in self.jobs if j.uuid != self.wifi_conn]
                elif t >= 45:
                    self._fail(self.wifi_conn, 5, "IP configuration could not be reserved (no available address, timeout, etc.).")
        elif st == 100 and p is not None and p["mode"] != "ap":
            if p["ssid"] not in self.air:           # the network went away
                self.events.append((self.now, "wifi-lost " + p["ssid"]))
                self._set_wifi(30, "")
        elif st == 30 and t >= 2:
            # NetworkManager by itself: a network it knows, that is in the air, and that it has not given up on.
            seen = self.scan_results()
            for uuid in sorted(self.profiles):
                q = self.profiles[uuid]
                if (q["mode"] == "infrastructure" and q["auto"] and (q["ssid"] in seen or q["hidden"])
                        and self.now >= self.blocked_until.get(uuid, 0)):
                    self._set_wifi(40, uuid, "assoc")
                    break
        # A `nmcli --wait` that has waited long enough says so and goes away.
        for j in list(self.jobs):
            if j.result is None and self.now - j.t >= j.wait:
                j.result = (3, "", "Error: Timeout expired (%d seconds)\n" % j.wait)
                self.jobs.remove(j)

    # ---- the box is switched off and on again ----------------------------------------------------

    def reboot(self):
        """What is in /run is gone, what is on the card stays."""
        self.units, self.nft, self.jobs = {}, {}, []
        for dirpath, _dirs, files in os.walk(self.p("/run")):
            for name in files:
                os.remove(os.path.join(dirpath, name))
        self.reload_profiles()
        self.tries, self.blocked_until = {}, {}
        self.eth_state, self.eth_t, self.eth_tries, self.eth_blocked_until = 20, self.now, 0, 0.0
        self.wifi_state, self.wifi_conn, self.wifi_phase, self.wifi_t = 20, "", "", self.now
        self.wifi_free_since = self.now
        self.stations = 0
        self.events.append((self.now, "reboot"))

    # ---- the programs ---------------------------------------------------------------------------

    def run(self, cmd, data=None):
        self.calls.append((list(cmd), data is not None))
        if data is not None:
            self.stdin.append(bytes(data))
        return self._do(cmd, data)

    def _do(self, cmd, data):
        if "/" in cmd[0]:
            return self._program(cmd[0], cmd[1:])
        fn = getattr(self, "_cmd_" + cmd[0].replace("-", "_"), None)
        if fn is None:
            return 127, "", cmd[0] + ": not installed"
        return fn(cmd[1:], data)

    # programs that start another one ---------------------------------------------------------------

    def _cmd_env(self, a, data):
        n = next(i for i, x in enumerate(a) if "=" not in x)
        return self._do(a[n:], data)

    def _cmd_setpriv(self, a, data):
        return self._do(a[a.index("--") + 1:], data)

    # the hotspot program, asked what it is ----------------------------------------------------------

    @staticmethod
    def program(version, starts=True, runs=True):
        """A file that stands for the hotspot program: the header of a program for this machine, and what _program() goes by."""
        machine = {"x86_64": 62, "aarch64": 183}.get(os.uname().machine, 0)
        return (b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00" + machine.to_bytes(2, "little") + bytes(44) + version.encode("ascii") + b"\0"
                + (b"starts" if starts else b"does NOT start") + (b"\0runs\0" if runs else b"\0not here\0"))

    def _program(self, path, a):
        """smartspotd -C -c CONFIG: says its version and whether it starts with that, as src/main.c does, and ends."""
        try:
            with open(path, "rb") as f:
                version, starts, runs = f.read()[64:].split(b"\0")[:3]
        except (OSError, ValueError):
            return 127, "", path + ": not installed"
        if runs != b"runs":
            return 127, "", path + ": error while loading shared libraries: libopus.so.9: cannot open shared object file: No such file or directory\n"
        if a[:2] != ["-C", "-c"] or len(a) != 3:
            raise AssertionError("the hotspot program was started with %r" % (a,))
        return (0 if starts == b"starts" else 1), "smartspotd %s: this program %s with %s\n" % (version.decode(), starts.decode(), a[2]), ""

    # the package tool, as apt 3.0.4 was seen to speak with a repository made for that ----------------

    def _apt(self, step):
        if self.apt_then:
            self.apt_then(step)
        if step in self.apt_fails:
            status, text = self.apt_fails[step]
            return status, "", text
        self.apt_did.append(step)
        return None

    def _cmd_apt_get(self, a, _data):
        words, i = [], 0
        while i < len(a):
            if a[i] == "-o":
                i += 1
            else:
                words.append(a[i])
            i += 1
        if "update" in words:
            return self._apt("update") or (0, "Hit:1 http://deb.debian.org/debian trixie InRelease\nReading package lists...\n", "")
        if "clean" in words:
            return self._apt("clean") or (0, "", "")
        if "upgrade" not in words or "--no-remove" not in words:
            return 100, "", "E: Invalid operation %s\n" % " ".join(words)
        new = {n: p for n, p in sorted(self.packages.items()) if p[1] and p[2] != "kept"}
        kept = [n for n, p in sorted(self.packages.items()) if p[2] == "kept"]
        if "-s" in words:
            bad = self._apt("simulate")
            if bad:
                return bad
            out = ["Reading package lists...", "Building dependency tree...", "Reading state information...", "Calculating upgrade..."]
            for title, names in (("The following packages have been kept back:", kept), ("The following packages will be upgraded:", list(new))):
                out += [title] + ["  " + " ".join(names[i:i + 3]) for i in range(0, len(names), 3)] if names else []
            out.append("%d upgraded, 0 newly installed, 0 to remove and %d not upgraded." % (len(new), len(kept)))
            out += ["%d not fully installed or removed." % len(self.half)] if self.half else []
            for n, p in new.items():
                out.append("Remv old-%s [1.0]" % n if p[2] == "removes" else "Inst new-%s (1.0 Debian:13.2/stable [arm64])" % n if p[2] == "adds" else "")
                out.append("Inst %s [%s] (%s Debian:13.2/stable [arm64])" % (n, p[0], p[1]))
            out += ["Conf %s (%s Debian:13.2/stable [arm64])" % (n, p[1]) for n, p in new.items()] + ["Conf %s (1.0 Debian:13.2/stable [arm64])" % n for n in self.half]
            return 0, "\n".join(line for line in out if line) + "\n", ""
        if "--download-only" in words:
            return self._apt("download") or (0, "", "")
        if self.half:
            return 100, "", "E: dpkg was interrupted, you must manually run 'dpkg --configure -a' to correct the problem. \n"
        bad = self._apt("upgrade")
        if bad:
            return bad
        for p in new.values():
            p[:2] = [p[1], ""]
        return 0, "", ""

    def _cmd_dpkg(self, a, _data):
        if a[-2:] != ["--configure", "-a"]:
            return 2, "", "dpkg: error: sim\n"
        bad = self._apt("configure")
        if not bad:
            self.half = []
        return bad or (0, "", "")

    # nmcli ---------------------------------------------------------------------------------------

    def _route(self, dst, nh, mt):
        if self.route_words:
            return self.route_words(dst, nh, mt)
        return "dst = %s, nh = %s%s" % (dst, nh, "" if mt is None else ", mt = %d" % mt)

    def _routes(self, v4, metric):
        """The routes NetworkManager says a connected device has: its own networks, and the default route when it has
        one (metric None: none, as on the setup network)."""
        r4 = [self._route(str(ipaddress.ip_interface(v4).network), "0.0.0.0", metric if metric is not None else 600)] if v4 else []
        r6 = [self._route("fe80::/64", "::", 1024)]
        if metric is not None and v4:
            gw = str(ipaddress.ip_interface(v4).network[1])
            r4.append(self._route("0.0.0.0/0", gw, metric))
            r6.append(self._route("::/0", "fe80::1", metric))
        return ["IP4.ROUTE[%d]:%s" % (n + 1, r) for n, r in enumerate(r4)] + ["IP6.ROUTE[%d]:%s" % (n + 1, r) for n, r in enumerate(r6)]

    def active_ssid(self):
        """The network the radio is associated with now: its name as it is in the air ("" for one that does not show it), or None."""
        p = self.profiles.get(self.wifi_conn)
        if self.wifi_state != 100 or not p or p["mode"] == "ap":
            return None
        return "" if p["hidden"] else p["ssid"]

    def _devices(self):
        routes = "IP4.ROUTE" in self.fields.split(",")
        out = []
        if self.eth_present:
            d = ["GENERAL.DEVICE:eth0", "GENERAL.TYPE:ethernet",
                 "GENERAL.STATE:%d (%s)" % (self.eth_state, {20: "unavailable", 30: "disconnected",
                                                            70: "connecting (getting IP configuration)",
                                                            100: "connected"}[self.eth_state]),
                 "GENERAL.CON-UUID:" + ("aaaaaaaa-0000-4000-8000-000000000001" if self.eth_state >= 40 else ""),
                 "WIRED-PROPERTIES.CARRIER:" + ("on" if self.cable else "off")]
            if self.eth_state == 100 and not self.eth_no_v4:
                d.append("IP4.ADDRESS[1]:" + self.eth_address)
            if self.eth_state >= 40:
                d.append("IP6.ADDRESS[1]:fe80::94dd:3cff:fe39:8b1d/64")
            if routes and self.eth_state == 100:
                d += self._routes(None if self.eth_no_v4 else self.eth_address, self.eth_metric)
            out.append(d)
        if self.wifi_present:
            names = {20: "unavailable", 30: "disconnected", 40: "connecting (prepare)", 70: "connecting (getting IP configuration)",
                     100: "connected"}
            d = ["GENERAL.DEVICE:wlan0", "GENERAL.TYPE:wifi", "GENERAL.STATE:%d (%s)" % (self.wifi_state, names[self.wifi_state]),
                 "GENERAL.CON-UUID:" + (self.wifi_conn if self.wifi_state >= 40 else "")]
            p = self.profiles.get(self.wifi_conn)
            if self.wifi_state == 100 and p:
                d.append("IP4.ADDRESS[1]:" + (p["address"] if p["mode"] == "ap" else "192.168.7.23/24"))
                if p["mode"] != "ap":
                    d.append("IP6.ADDRESS[1]:fe80::ba27:ebff:fe12:3456/64")
                if routes:
                    d += self._routes(p["address"] if p["mode"] == "ap" else "192.168.7.23/24", None if p["mode"] == "ap" else self.wifi_metric)
            out.append(d)
            out.append(["GENERAL.DEVICE:p2p-dev-wlan0", "GENERAL.TYPE:wifi-p2p", "GENERAL.STATE:30 (disconnected)",
                        "GENERAL.CON-UUID:"])
        # What is there on every box and is nobody's way out: loopback, and a tunnel somebody else looks after.
        out.append(["GENERAL.DEVICE:lo", "GENERAL.TYPE:loopback", "GENERAL.STATE:100 (connected (externally))",
                    "GENERAL.CON-UUID:bbbbbbbb-0000-4000-8000-000000000002", "IP4.ADDRESS[1]:127.0.0.1/8",
                    "IP6.ADDRESS[1]:::1/128"])
        if self.vpn:
            out.append(["GENERAL.DEVICE:tailscale0", "GENERAL.TYPE:tun",
                        "GENERAL.STATE:100 (connected%s)" % ("" if self.vpn == "managed" else " (externally)"),
                        "GENERAL.CON-UUID:dddddddd-0000-4000-8000-000000000004", "IP4.ADDRESS[1]:100.101.102.103/32",
                        "IP6.ADDRESS[1]:fd7a:115c:a1e0::1234/128"])
        out.append(["GENERAL.DEVICE:docker0", "GENERAL.TYPE:bridge", "GENERAL.STATE:100 (connected (externally))",
                    "GENERAL.CON-UUID:cccccccc-0000-4000-8000-000000000003", "IP4.ADDRESS[1]:172.17.0.1/16"])
        return "\n\n".join("\n".join(d) for d in out) + "\n"

    def _cmd_nmcli(self, a, _data):
        if not self.nm_running:
            return 8, "", "Error: NetworkManager is not running.\n"
        wait = fields = None
        a = list(a)
        while a and a[0].startswith("-"):
            if a[0] == "--wait":
                wait = int(a[1])
                a = a[2:]
            elif a[0] == "-f":
                fields = a[1]
                a = a[2:]
            else:
                a = a[1:]
        if a[:2] == ["device", "show"]:
            self.fields = fields or ""
            return 0, self._devices(), ""
        if a[:2] == ["radio", "wifi"]:
            self.wifi_blocked = a[2] != "on"
            return 0, "", ""
        if a[:3] == ["device", "wifi", "list"] and fields == "ACTIVE,SSID,SIGNAL":    # what it has, and which one it is on (netinfo.py)
            on, seen = self.active_ssid(), dict(self.scan_results())
            p = self.profiles.get(self.wifi_conn)
            if on is not None and p and p["ssid"] in self.air:
                seen[on] = dict(self.air[p["ssid"]], on=True)
            lines = ["%s:%s:%d" % ("yes" if n.get("on") else "no", ssid.replace("\\", "\\\\").replace(":", "\\:"), n.get("signal", 60))
                     for ssid, n in sorted(seen.items())]
            return 0, "".join(line + "\n" for line in lines), ""
        if a[:3] == ["device", "wifi", "list"]:
            lines = ["%s:%d:%s" % (ssid.replace("\\", "\\\\").replace(":", "\\:"), n.get("signal", 60),
                                   n.get("security", "WPA2" if n.get("psk") else ""))
                     for ssid, n in sorted(self.scan_results().items())]
            return 0, "".join(line + "\n" for line in lines), ""
        if a[:3] == ["device", "wifi", "rescan"]:
            if self.ap_active():
                return 1, "", "Error: Scanning not allowed while in AP mode.\n"
            self.scan_asked = self.now
            return 0, "", ""
        if a[:2] == ["connection", "show"]:
            rest = a[2:]
            if rest == ["--active"]:
                act = [self.wifi_conn] if self.wifi_state >= 40 and self.wifi_conn else []
                return 0, "".join(u + "\n" for u in act), ""
            if rest[:1] == ["uuid"]:
                p = self.profiles.get(rest[1])
                if p is None:
                    return 10, "", "Error: %s - no such connection profile.\n" % rest[1]
                return 0, ("802-11-wireless.ssid:%s\n802-11-wireless.mode:%s\n802-11-wireless.hidden:%s\n"
                           % (p["ssid"].replace(":", "\\:"), p["mode"], "yes" if p["hidden"] else "no")), ""
            lines = ["%s:%s" % (u, p["type"]) for u, p in sorted(self.profiles.items())]
            lines.append("aaaaaaaa-0000-4000-8000-000000000001:802-3-ethernet")
            return 0, "".join(line + "\n" for line in lines), ""
        if a[:2] == ["connection", "load"]:
            ok = self.load_profile(a[2])
            return (0, "", "") if ok else (1, "", "Error: failed to load connection: %s\n" % a[2])
        if a[:2] == ["connection", "reload"]:
            self.reload_profiles()
            return 0, "", ""
        if a[:3] == ["connection", "delete", "uuid"]:
            p = self.profiles.pop(a[3], None)
            if p is None:
                return 10, "", "Error: unknown connection '%s'.\n" % a[3]
            if os.path.exists(p["path"]):
                os.remove(p["path"])
            if self.wifi_conn == a[3]:
                self._set_wifi(30 if not self.wifi_blocked else 20, "")
            return 0, "Connection deleted\n", ""
        if a[:3] == ["connection", "down", "uuid"]:
            if self.wifi_conn != a[3] or self.wifi_state < 40:
                return 10, "", "Error: '%s' is not an active connection.\n" % a[3]
            was_ap = self.ap_active()
            self._set_wifi(30, "")
            if was_ap:
                self.events.append((self.now, "ap-down"))
                self.stations = 0
            return 0, "Connection successfully deactivated\n", ""
        if a[:3] == ["connection", "up", "uuid"]:
            return self._up(a[3], wait, blocking=True)
        return 2, "", "Error: sim: nmcli %s\n" % " ".join(a)

    def _up(self, uuid, wait, blocking):
        p = self.profiles.get(uuid)
        if p is None:
            return 10, "", "Error: unknown connection '%s'.\n" % uuid
        if not self.wifi_present or self.wifi_blocked:
            return 4, "", "Error: Connection activation failed: No suitable device found for this connection (device wlan0 not available because device is not available).\n"
        if p["mode"] == "ap":
            if self.ap_refuses:
                return 4, "", "Error: Connection activation failed: (10) 802.1X supplicant failed.\n"
            if p["ipv4"] != "manual" or not p["address"]:
                return 4, "", "Error: sim: the access point profile has no fixed address\n"
            for j in self.jobs:                     # whatever was being joined is over
                if j.result is None:
                    j.result = (4, "", "Error: Connection activation failed: (42) A new connection activation was enqueued.\n")
            self.jobs = []
            self._set_wifi(100, uuid)
            self.events.append((self.now, "ap-up"))
            return 0, "Connection successfully activated\n", ""
        if wait == 0 or not blocking:
            if self.strict_up and not p["hidden"] and p["ssid"] not in self.scan_results():
                return 4, "", "Error: Connection activation failed: (53) The Wi-Fi network could not be found.\n"
            self._set_wifi(40, uuid, "assoc")
            return 0, "", ""
        return 2, "", "Error: sim: a blocking `connection up` of a station profile is not what the controller does\n"

    def spawn(self, cmd):
        """`nmcli --wait N connection up uuid X`, not waited for."""
        self.calls.append((list(cmd), False))
        assert cmd[0] == "nmcli" and cmd[1] == "--wait" and cmd[3:6] == ["connection", "up", "uuid"], cmd
        job = Job(self, cmd[6])
        job.t, job.wait = self.now, int(cmd[2])
        rc, out, err = self._up(cmd[6], None, blocking=False)
        if rc != 0:
            job.result = (rc, out, err)
        else:
            self.jobs.append(job)
        return job

    # systemd -------------------------------------------------------------------------------------

    def _cmd_systemctl(self, a, _data):
        a = [x for x in a if x not in ("--quiet", "--no-block", "--now")] + (["--now"] if "--now" in a else [])
        verb, units = a[0], [x for x in a[1:] if not x.startswith("-")]
        now = "--now" in a
        if verb == "show":
            return self._show(a[1:])
        if verb == "daemon-reload":
            self.reloads += 1
            return 0, "", ""
        if self.hotspot and self.hotspot.UNIT in units:
            return self._hotspot(verb, units)
        if verb in ("start", "restart"):
            for u in units:
                cond = {"smartspot-setup-dns.service": "dnsmasq.conf", "smartspot-setup-portal.service": "portal.conf",
                        "smartspot-setup-lan.service": "lan.conf"}.get(u)
                if cond and not os.path.exists(self.p("/run/smartspot-setup/" + cond)):
                    continue                        # ConditionPathExists: skipped, and no error
                if verb == "restart" and u == "tailscaled.service":
                    self._tailscaled_ends()
                starts = u == "tailscaled.service" and (verb == "restart" or self.units.get(u) != "active")
                self.units[u] = "active"
                self.events.append((self.now, "start " + u))
                if starts:
                    self._tailscaled_starts()
            return 0, "", ""
        if verb == "stop":
            for u in units:
                if self.units.pop(u, None):
                    self.events.append((self.now, "stop " + u))
                    if u == "tailscaled.service":
                        self._tailscaled_ends()
            return 0, "", ""
        if verb == "enable":
            if self.enabling == "fails":
                return 1, "", "Failed to enable unit: File system is read-only\n"
            if not self.enabling:
                self.enabled.update(units)
            if now:
                for u in units:
                    starts = u == "tailscaled.service" and self.units.get(u) != "active"
                    self.units[u] = "active"
                    if starts:
                        self._tailscaled_starts()
            return 0, "", ""
        if verb == "disable":
            self.enabled.difference_update(units)
            if now:
                for u in units:
                    if self.units.pop(u, None) and u == "tailscaled.service":
                        self._tailscaled_ends()
            return 0, "", ""
        if verb == "is-active":
            states = [self.units.get(u, "inactive") for u in units]
            return (0 if all(s == "active" for s in states) else 3), "".join(s + "\n" for s in states), ""
        if verb == "is-enabled":
            words = ["enabled" if u in self.enabled else "enabled-runtime" if self.enabling == "runtime" else "disabled" for u in units]
            return (0 if "disabled" not in words else 1), "".join(w + "\n" for w in words), ""
        return 1, "", "sim: systemctl " + verb

    def _show(self, a):
        """systemctl show UNIT -pNAME...: of one unit, the properties in an order of systemd's own."""
        units, names = [x for x in a if not x.startswith("-")], [x[2:] for x in a if x.startswith("-p")]
        if len(units) != 1 or len(units) + len(names) != len(a):
            return 1, "", "sim: systemctl show " + " ".join(a)
        if self.hotspot and units == [self.hotspot.UNIT]:
            have = self.hotspot.show()
        else:
            on = self.units.get(units[0]) == "active"
            have = {"ActiveState": "active" if on else "inactive", "SubState": "running" if on else "dead", "Result": "success",
                    "NRestarts": "0", "MainPID": "4242" if on else "0", "ActiveEnterTimestampMonotonic": "1000000" if on else "0",
                    "LoadState": self.unit_file if units == ["smartspotd.service"] else "loaded"}
        return 0, "".join("%s=%s\n" % (k, v) for k, v in have.items() if k in names), ""

    def _hotspot(self, verb, units):
        h = self.hotspot
        if units != [h.UNIT]:
            return 1, "", "sim: one at a time"
        if verb == "is-active":
            return (0 if h.state == "active" else 3), h.state + "\n", ""
        if verb == "reset-failed":
            h.failures = 0
            if h.state == "failed":
                h.stop()                            # systemd clears the runtime directory here too (seen: tests/apply)
            return 0, "", ""
        if verb in ("stop", "restart"):
            h.stop()
            self.events.append((self.now, "stop " + h.UNIT))
        if verb in ("start", "restart"):
            self.events.append((self.now, "start " + h.UNIT))
            return h.start()
        return (0, "", "") if verb == "stop" else (1, "", "sim: systemctl " + verb)

    def _timers(self):
        """systemd-run --on-active: the command, when its time has come; here only what the helper's commands would do."""
        for t in [t for t in self.timers if self.now >= t[0]]:
            self.timers.remove(t)
            self.units.pop(t[1] + ".timer", None)
            self.events.append((self.now, "timer " + " ".join(t[2])))
            ts = self.tailscale
            if t[2][-1:] == ["tailscale-disconnect"]:
                ts["state"], ts["url"] = "Stopped", ""
            elif t[2][-1:] == ["tailscale-down"]:
                self._tailscale_left()
            else:
                continue
            self.units.pop("smartspot-tailscale-login.service", None)
            self.units.pop("tailscaled.service", None)
            self.enabled.discard("tailscaled.service")

    def _cmd_systemd_run(self, a, _data):
        unit = next((x.split("=", 1)[1] for x in a if x.startswith("--unit=")), "run-sim.service")
        after = next((int(x.split("=", 1)[1]) for x in a if x.startswith("--on-active=")), None)
        if after is not None:
            if self.units.get(unit + ".timer") == "active":
                return 1, "", "Failed to start transient timer unit: Unit %s.timer was already loaded or has a fragment file.\n" % unit
            self.units[unit + ".timer"] = "active"
            self.timers.append((self.now + after, unit, a[a.index("--") + 1:]))
            return 0, "", ""
        if self.units.get(unit) in ("active", "activating", "deactivating"):
            return 1, "", "Failed to start transient service unit: Unit %s was already loaded or has a fragment file.\n" % unit
        self.units[unit] = "active"
        self.jobs_of[unit] = a[a.index("--") + 1:]
        if "tailscale-join" in a:                   # what the helper does there (tailscale.join), as far as the tests need it
            ts = self.tailscale
            ts["join_args"] = a[a.index("tailscale-join") + 1:]
            starts = self.units.get("tailscaled.service") != "active"
            self.units["tailscaled.service"] = "active"
            if starts:
                ts["started_as"] = self.kernel_name()
            if ts["fail"]:
                return 0, "", ""
            if ts["identity"] and ts["state"] == "Stopped":
                ts["state"] = "Running"                     # a unit that was on the tailnet: back as it was, without a login
                self._tailscale_says()
            elif ts["state"] != "Running":
                ts["state"], ts["url"] = "NeedsLogin", ts["link"]
            return 0, "", ""
        if "tailscale-wait" in a:
            self.tailscale["wait_args"] = a[a.index("tailscale-wait") + 1:]
            if not self.tailscale["fail"]:
                self.tailscale["state"] = "NeedsLogin"
                self.tailscale["url"] = "https://login.tailscale.example/a/0123456789abcdef"
        return 0, "", ""

    # the packet filter ---------------------------------------------------------------------------

    def _cmd_nft(self, a, data):
        if self.nft_broken:
            return 1, "", "Error: Could not process rule: Operation not supported\n"
        if a[:2] == ["-f", "-"]:
            text = data.decode()
            m = re.search(r"(?m)^table (\w+ \w+) \{", text)
            if not m:
                return 1, "", "Error: syntax error\n"
            self.nft[m.group(1)] = text
            return 0, "", ""
        if a[:2] == ["delete", "table"]:
            return (0, "", "") if self.nft.pop(" ".join(a[2:4]), None) else (1, "", "Error: No such file or directory\n")
        if a[:2] == ["list", "table"]:
            name = " ".join(a[2:4])
            return (0, self.nft[name], "") if name in self.nft else (1, "", "Error: No such file or directory\n")
        return 1, "", "sim: nft"

    # the rest ------------------------------------------------------------------------------------

    def _cmd_iw(self, a, _data):
        if a[:1] == ["dev"] and a[2:] == ["station", "dump"]:
            return 0, "".join("Station 02:00:00:00:00:%02x (on %s)\n\tinactive time:\t10 ms\n" % (i, a[1])
                              for i in range(self.stations if self.ap_active() else 0)), ""
        if a[:2] == ["reg", "set"]:
            self.country = a[2]
            return 0, "", ""
        return 1, "", "sim: iw"

    def _cmd_raspi_config(self, a, _data):
        if a[:2] == ["nonint", "do_wifi_country"]:
            self.country = a[2]
            self.wifi_blocked = False
            return 0, "", ""
        return 1, "", "sim: raspi-config"

    def _cmd_ssh_keygen(self, a, _data):
        return 0, "", ""

    def kernel_name(self, name=None):
        """What the kernel calls the unit (sethostname): /proc/sys/kernel/hostname under root."""
        path = self.p("/proc/sys/kernel/hostname")
        if name is not None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="ascii") as f:
                f.write(name + "\n")
        try:
            with open(path, encoding="ascii") as f:
                return f.read().strip()
        except OSError:
            return ""

    def _cmd_hostnamectl(self, a, _data):
        if len(a) == 2 and a[0] == "set-hostname":
            if not self.hostnamed:
                return 1, "", "Failed to connect to bus: No such file or directory"
            with open(self.p("/etc/hostname"), "w", encoding="ascii") as f:      # as systemd-hostnamed does: the static name, and the kernel's
                f.write(a[1] + "\n")
            self.kernel_name(a[1])
            self.events.append((self.now, "hostname " + a[1]))
        return 0, "", ""

    def _cmd_hostname(self, a, _data):
        if len(a) == 1:
            self.kernel_name(a[0])
        return 0, "", ""

    def _cmd_busctl(self, a, _data):
        """Avahi's interface on D-Bus, the two calls unitname.py makes and nothing else."""
        if a[:5] != ["--timeout=5", "call", "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server"]:
            return 1, "", "sim: busctl " + " ".join(a)
        if not self.avahi:
            return 1, "", "Call failed: The name org.freedesktop.Avahi was not provided by any .service files"
        if a[5:7] == ["SetHostName", "s"] and len(a) == 8:
            name = a[7]
            self.avahi_name = name + "-2" if name in self.avahi_taken else name
            self.events.append((self.now, "avahi " + self.avahi_name))
            return 0, "", ""
        if a[5:] == ["GetHostName"]:
            return 0, 's "%s"\n' % self.avahi_name, ""
        return 1, "", "sim: busctl " + " ".join(a)

    def _cmd_sync(self, a, _data):
        return 0, "", ""

    def _tailscaled_ends(self):
        """tailscaled has ended: what it only had in its memory is gone. The link it gave joins nothing any more, and of a join that
        nobody finished nothing is left, its settings neither. (While it runs, the link lives on: a logout on a unit without a node
        key does nothing at all, and somebody who uses the link after it has joined the unit.)"""
        ts = self.tailscale
        ts["url"] = ""
        if isinstance(ts["serve"], dict):
            ts["serve"].pop("Foreground", None)
        if not ts["identity"]:
            ts.update(state="NeedsLogin", logged_out=True, prefs={"RunSSH": False, "Hostname": "", "RouteAll": False})

    def _tailscaled_starts(self):
        self.tailscale["started_as"] = self.kernel_name()
        self._tailscale_says()

    def _tailscale_says(self):
        """What it tells the tailnet as its hostname, while it is in contact with it (see self.tailscale)."""
        ts = self.tailscale
        if not ts["identity"] or ts["state"] != "Running":
            return
        said = ts["prefs"]["Hostname"] or ts["started_as"] or self.kernel_name()
        if ts["heard"] is not None and said != ts["heard"] and not ts["admin_named"]:
            ts["name"] = said + "." + ts["name"].split(".", 1)[1]
        ts["heard"] = said

    def _tailscale_left(self):
        """A logout that the tailnet was told: nothing of the unit's place there is left, what Serve did neither."""
        self.tailscale.update(state="NeedsLogin", url="", identity=False, logged_out=True, serve=None,
                              prefs={"RunSSH": False, "Hostname": "", "RouteAll": False})

    def _tailscale_status(self):
        ts = self.tailscale
        there = ts["identity"] and ts["state"] in ("Running", "Stopped", "NeedsMachineAuth", "NeedsLogin")      # (it knows its tailnet)
        ips, suffix = ["100.64.0.7", "fd7a:115c:a1e0::7"] if there else None, ts["name"].split(".", 1)[-1]
        me = {"HostName": ts["prefs"]["Hostname"] or ts["started_as"] or self.kernel_name(), "DNSName": ts["name"] + "." if there else "", "OS": "linux", "TailscaleIPs": ips,
              "Online": bool(there and ts["online"] and ts["state"] != "Stopped")}
        if there and ts["expiry"]:
            me["KeyExpiry"] = ts["expiry"]
        j = {"Version": "1.106.4", "TUN": True, "BackendState": ts["state"], "AuthURL": ts["url"], "TailscaleIPs": ips, "Self": me, "Health": [],
             "MagicDNSSuffix": suffix if there else "",
             "CurrentTailnet": {"Name": "example.org", "MagicDNSSuffix": suffix, "MagicDNSEnabled": True} if there else None,
             "CertDomains": [ts["name"]] if there and ts["certs"] and ts["state"] != "NeedsMachineAuth" else None}
        if ts["identity"] and not ts["old"]:
            j["HaveNodeKey"] = True
        j.update(ts["status_extra"] or {})
        return j

    def _tailscale_serve(self, a):
        """`tailscale serve` for the one thing it is asked here: https, port 443, at /. As 1.106.4 does it: what is at that place is
        replaced without a word, and a Funnel there is ended; only TCP forwarding there, and a foreground one, make it refuse."""
        import copy
        ts, name = self.tailscale, self.tailscale["name"] + ":443"
        conf = copy.deepcopy(ts["serve"]) if isinstance(ts["serve"], dict) else {}
        tcp, web, t443 = conf.setdefault("TCP", {}), conf.setdefault("Web", {}), {"HTTPS": True}
        if ts["state"] != "Running":
            return 1, "", "Tailscale is stopped.\n"
        if ts["serve_fails"] is not None:
            return ts["serve_fails"]
        if a == ["--https=443", "--set-path=/", "off"]:
            if "/" not in (web.get(name) or {}).get("Handlers", {}):
                return 1, "", "error: failed to remove web serve: handler does not exist\n\ntry `tailscale serve --help` for usage info\n"
            del web[name]["Handlers"]["/"]
            if not web[name]["Handlers"]:
                del web[name]
                tcp.pop("443", None)
                conf.get("AllowFunnel", {}).pop(name, None)
        elif len(a) == 3 and a[:2] == ["--bg", "--https=443"] and re.fullmatch(r"http://127\.0\.0\.1:[0-9]{4,5}", a[2]):
            if not ts["certs"]:
                text = "\nServe is not enabled on your tailnet.\nTo enable, visit:\n\n         https://login.tailscale.example/f/serve?node=nSYNTHETIC\n\n"
                return (124, "", "tailscale: no answer in 20 s") if ts["serve_waits"] else (0, text, "")
            if any("443" in (f.get("TCP") or {}) for f in (conf.get("Foreground") or {}).values()):
                return 1, "", "sending serve config: updating config: foreground listener already exists for port 443\n"
            if tcp.get("443", t443) != t443:
                return 1, "", "error: failed apply web serve: cannot serve web; already serving TCP\n\ntry `tailscale serve --help` for usage info\n"
            tcp["443"] = t443
            web.setdefault(name, {}).setdefault("Handlers", {})["/"] = {"Proxy": a[2]}
            conf.get("AllowFunnel", {}).pop(name, None)
        else:
            return 1, "", "sim: tailscale serve " + " ".join(a)
        ts["serve"] = {k: v for k, v in conf.items() if v} or None
        if ts["serve_then"] is not None:
            ts["serve_then"](ts)
        return 0, "", ""

    def _cmd_tailscale(self, a, _data):
        import json
        ts = self.tailscale
        if ts["missing"]:
            return 127, "", "tailscale: not installed"
        if a[:1] == ["version"]:
            return 0, "1.106.4\n", ""
        if self.units.get("tailscaled.service") != "active":
            return 1, "", "failed to connect to local tailscaled; it doesn't appear to be running\n"
        if a[:1] == ["status"]:
            return 0, ts["status_raw"] if ts["status_raw"] is not None else json.dumps(self._tailscale_status()), ""
        if a[:3] == ["serve", "status", "--json"]:
            return 0, ts["serve"] if isinstance(ts["serve"], str) else json.dumps(ts["serve"] or {}), ""
        if a[:1] == ["serve"]:
            return self._tailscale_serve(a[1:])
        if a[:1] == ["down"]:
            if ts["identity"]:
                ts["state"] = "Stopped"
            return 0, "", ""
        if a[:1] == ["set"]:
            ts["set_args"] = a[1:]
            if ts["set_fails"]:
                return 1, "", ts["set_fails"]
            if not a[1:] or any(not x.startswith("--hostname=") for x in a[1:]):
                return 1, "", "sim: tailscale " + " ".join(a)
            ts["prefs"]["Hostname"] = a[-1].split("=", 1)[1]
            self._tailscale_says()
            return 0, "", ""
        if a[:2] == ["debug", "prefs"]:
            prefs = dict({"Config": {"NodeID": "nSYNTHETIC"} if ts["identity"] else None, "LoggedOut": ts["logged_out"]}, **ts["prefs"])
            return 0, ts["prefs_raw"] if ts["prefs_raw"] is not None else json.dumps(prefs), ""
        if a[:1] == ["up"]:
            ts["up_args"] = a[1:]
            # As Tailscale's own (1.106.4, the card's; the system-network lane's tools/tsup): without --reset, `up`, also a bare
            # one, refuses at once, changing nothing, while a setting of the unit's own is not told again; what it is told is set.
            named = {x.split("=", 1)[0] for x in a[1:]}
            p = ts["prefs"]
            if "--reset" not in named:
                missing = ((["--hostname=" + p["Hostname"]] if p["Hostname"] and "--hostname" not in named else [])
                           + (["--ssh"] if p["RunSSH"] and "--ssh" not in named else [])
                           + (["--accept-routes"] if p["RouteAll"] and "--accept-routes" not in named else []))
                if missing:
                    return 1, "", ("Error: changing settings via 'tailscale up' requires mentioning all\nnon-default flags. To proceed, either "
                                   "re-run your command with --reset or\nuse the command below to explicitly mention the current value of\n"
                                   "all non-default settings:\n\n\ttailscale up %s\n\n" % " ".join(a[1:] + missing))
            ts["prefs"] = {"RunSSH": "--ssh" in named, "RouteAll": "--accept-routes" in named,
                           "Hostname": next((x.split("=", 1)[1] for x in a[1:] if x.startswith("--hostname=")), "")}
            ts["logged_out"] = False
            if ts["state"] == "NeedsLogin":
                ts["url"] = ts["link"]                  # and there it stays, whatever becomes of this `up`, until tailscaled ends
            if ts.get("raise") is not None:             # what a signal would do while it waits (cli.py: tailscale-join); or a function that gives it
                e, ts["raise"] = ts["raise"], None
                raise e if isinstance(e, BaseException) else e()
            keyarg = next((x for x in a if x.startswith("--auth-key=file:")), None)
            if keyarg:
                path = keyarg.split(":", 1)[1]
                with open(path, encoding="ascii") as f:
                    ts["authkey_seen"] = f.read()
                ts["authkey_mode"] = os.stat(path).st_mode & 0o777
            if ts["fail"]:
                return 1, "", ts["fail"]
            ts["state"], ts["url"], ts["identity"] = ts["ends"], "", True
            self._tailscale_says()
            if ts["ends"] != "Running":
                return 1, "", "timeout waiting for Tailscale service to enter a Running state; check health with \"tailscale status\"\n"
            return 0, "", ""
        if a[:1] == ["logout"]:
            if ts["identity"] and ts["away"]:
                ts["state"], ts["url"], ts["logged_out"] = "NeedsLogin", "", True
                return 1, "", "failed to log out: controlhttp.Dial: all connection attempts failed\n"
            if ts["identity"]:
                self._tailscale_left()
            return 0, "", ""                            # (no node key: exit 0 too, and nothing done)
        return 1, "", "sim: tailscale"


class SimEnv(Env):
    """An Env on a test directory whose commands are the World's."""

    def __init__(self, root, world):
        super().__init__(root)
        self.world = world

    def run(self, cmd, timeout=30, data=None, **kw):
        return self.world.run(cmd, data)

    def spawn(self, cmd):
        return self.world.spawn(cmd)


def make_root(root, callsign="N0CALL", serial=SERIAL):
    """The directories and files of a freshly flashed card, under root."""
    for d in ("/etc/NetworkManager/system-connections", "/etc/smartspot-setup", "/etc/smartspotd", "/boot/firmware",
              "/run", "/var/lib", "/home/sysop", "/sys/firmware/devicetree/base", "/usr/share/zoneinfo", "/etc/ssh",
              "/proc/sys/kernel"):
        os.makedirs(root + d, exist_ok=True)
    os.chmod(root + "/etc/NetworkManager/system-connections", 0o700)
    files = {
        "/" + TEST_MARK: "a directory that stands for a SmartSPOT in the tests\n",
        "/boot/firmware/config.txt": "[all]\nenable_uart=1\n",
        "/boot/firmware/cmdline.txt": "console=tty1 root=PARTUUID=0b2f08c5-02 rootfstype=ext4 fsck.repair=yes rootwait\n",
        "/etc/smartspot-setup/system.conf": "SSH_USER=sysop\n",
        "/etc/hostname": "smartspot\n",
        "/etc/hosts": "127.0.0.1\tlocalhost\n127.0.1.1\t\tsmartspot\n",
        "/proc/sys/kernel/hostname": "smartspot\n",
        "/etc/machine-id": "0123456789abcdef0123456789abcdef\n",
        "/sys/firmware/devicetree/base/serial-number": serial + "\0",
        "/usr/share/zoneinfo/iso3166.tab": "# codes\nBE\tBelgium\nNL\tNetherlands\nDE\tGermany\nUS\tUnited States\nGB\tBritain (UK)\n",
        "/etc/smartspotd/smartspotd.conf": ("# SmartSPOT\n[reflector]\ndomain        = be.svx.link\n\n[node]\n"
                                            "# REQUIRED. Set to your callsign.\ncallsign      = %s\nsysop         = N0CALL\n"
                                            "location      = Oostende\n\n[control]\nenabled       = off                       # master switch\n"
                                            "username      = hotspot                    # login\npassword      =\n" % callsign),
    }
    for path, text in files.items():
        if not os.path.exists(root + path):
            with open(root + path, "w", encoding="utf-8") as f:
                f.write(text)
    os.chmod(root + "/etc/smartspotd/smartspotd.conf", 0o660)
