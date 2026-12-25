# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""A Bench: a World (sim.py), the real controller on top of it, and a clock
the test moves. After every simulated second the things that must hold at
any moment are checked (invariants()), whatever the test itself is about.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))

from sim import SimEnv, World, make_root                       # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import config                             # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.daemon import Controller                  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.netctl import DNS_UNIT, NFT_TABLE, PORTAL_UNIT, Net  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.store import State                        # noqa: E402  pylint: disable=wrong-import-position

NFT = "inet " + NFT_TABLE


def tmpdir(tc, prefix="smartspot-test-"):
    d = tempfile.mkdtemp(prefix=prefix)
    tc.addCleanup(shutil.rmtree, d, True)
    return d


def sandbox(root=""):
    """"" when programs may be started here, otherwise why not.

    Most tests start nothing: the controller runs on a World (sim.py) inside the test's own
    process. The few that do start programs (the helper with its stand-ins, NetworkManager,
    nft, dnsmasq, the portal on a socket) only run in a container whose only network is its own
    loopback (podman run --network none; image/tests/run starts it): whatever such a test does to
    "the network" or "the services", it does to nothing. On the machine itself they are skipped,
    always. test_harness.py says why, and keeps it so."""
    if not (os.path.exists(root + "/run/.containerenv") or os.path.exists(root + "/.dockerenv")):
        return "not in a container (image/tests/run starts one)"
    try:
        nets = sorted(os.listdir(root + "/sys/class/net"))
    except OSError:
        return "cannot see which networks this container has"
    if nets != ["lo"]:
        return "this container has a network (it is to be started with --network none)"
    return ""


class Bench:
    def __init__(self, tc, ethernet=True, wifi=True, callsign="N0CALL", conf="", strict_up=False):
        self.tc = tc
        self.dir = tmpdir(tc)
        make_root(self.dir, callsign)
        if conf:
            with open(self.dir + "/etc/smartspot-setup/setup.conf", "w", encoding="utf-8") as f:
                f.write(conf)
        self.world = World(self.dir, ethernet, wifi)
        self.world.strict_up = strict_up
        self.env = SimEnv(self.dir, self.world)
        self.logs = []
        self.answers = []
        self.c = None
        self.t = 0                      # seconds since this controller started
        self.usable_since = None
        self.states = []                # (time, state) whenever it changed

    # ---- the controller ------------------------------------------------------------------------

    def boot(self):
        self.c = Controller(self.env, clock=lambda: self.world.now, logger=self.logs.append)
        self.c.start()
        self.t = 0
        self.usable_since = None
        self._tick()
        return self

    def _tick(self):
        d = self.c.tick()
        if not self.states or self.states[-1][1] != d.state:
            self.states.append((self.world.now, d.state))
        return d

    def run(self, seconds, check=True):
        tick = self.c.cfg["tick"]
        for _ in range(int(seconds)):
            self.world.advance(1)
            self.t += 1
            if self.t % tick == 0:
                self._tick()
            if check:
                self.invariants()

    def until(self, cond, limit, what):
        """Run until cond() holds; the seconds it took. Fails when it takes longer than limit."""
        n = 0
        while not cond():
            if n >= limit:
                self.tc.fail("%s: not within %d s (state %s: %s)\n%s" % (what, limit, self.state, self.c.fsm.why,
                                                                          "\n".join(self.logs[-12:])))
            self.run(1)
            n += 1
        return n

    def ask(self, req, root=False):
        """What the setup pages (or, root=True, the helper) would ask through the socket."""
        answer, changed = self.c.request(req, root)
        self.answers.append(json.dumps(answer))
        if changed:
            self._tick()                # the controller looks again at once, as its main loop does
        return answer

    def status(self):
        st = self.c.status()
        self.answers.append(json.dumps(st))
        return st

    @property
    def state(self):
        return self.c.fsm.state

    # ---- what was seen -------------------------------------------------------------------------

    def events(self, what, since=0.0):
        return [t for t, e in self.world.events if e == what and t >= since]

    def ap_up(self):
        return self.world.ap_active()

    def usable(self):
        w = self.world
        p = w.profiles.get(w.wifi_conn)
        return (w.eth_state == 100 and not w.eth_no_v4) or (w.wifi_state == 100 and p is not None and p["mode"] != "ap")

    def preset_wifi(self, ssid, psk, verified=True, keep=True):
        """A Wi-Fi network this unit knows from before: its key file and what the state says about it."""
        state = State(self.env)
        net = Net(self.env, state, config.load(self.env))
        net.start()
        uuid, _ = net.wifi_add(ssid, psk, keep=keep)
        profiles = state.get("profiles")
        profiles[uuid]["verified"] = verified
        state.save()
        self.world.calls.clear()
        return uuid

    # ---- what must hold at any moment ----------------------------------------------------------

    def invariants(self):
        w, tc, cfg = self.world, self.tc, self.c.cfg
        aux = [u for u in (DNS_UNIT, PORTAL_UNIT) if w.units.get(u) == "active"]
        if w.ap_active():
            tc.assertIn(NFT, w.nft, "the setup network is up without its packet filter (t=%d)" % self.t)
        else:
            tc.assertEqual(aux, [], "the setup pages or dnsmasq run without the setup network (t=%d)" % self.t)
        if self.usable():
            if self.usable_since is None:
                self.usable_since = w.now
            if w.ap_active():
                tc.assertLessEqual(w.now - self.usable_since, cfg["settle"] + 2 * cfg["tick"] + 1,
                                   "a usable network and the setup network at the same time for too long (t=%d)" % self.t)
        else:
            self.usable_since = None

    # ---- secrets -------------------------------------------------------------------------------

    def read(self, path):
        try:
            with open(self.dir + path, encoding="utf-8", errors="replace", newline="") as f:
                return f.read()
        except OSError:
            return ""

    def tree(self, top):
        """{path: text} of every file under top."""
        out = {}
        for dirpath, _dirs, files in os.walk(self.dir + top):
            for name in files:
                path = os.path.join(dirpath, name)
                try:
                    with open(path, encoding="utf-8", errors="replace", newline="") as f:
                        out[path[len(self.dir):]] = f.read()
                except OSError:
                    pass
        return out

    def assert_secret_only_in(self, secret, allowed):
        """secret appears in no log line, no argument, no answer, and in no file but the allowed ones."""
        tc = self.tc
        for line in self.logs:
            tc.assertNotIn(secret, line, "a secret in the log")
        for argv, _ in self.world.calls:
            for a in argv:
                tc.assertNotIn(secret, a, "a secret in the arguments of %s" % argv[0])
        for a in self.answers:
            tc.assertNotIn(secret, a, "a secret in an answer of the controller")
        for data in self.world.stdin:
            tc.assertNotIn(secret.encode(), data, "a secret on a command's standard input")
        found = sorted(p for p, text in self.tree("").items() if secret in text)
        tc.assertEqual(found, sorted(allowed), "where the secret is on the card")


def mode(path):
    return os.stat(path).st_mode & 0o7777
