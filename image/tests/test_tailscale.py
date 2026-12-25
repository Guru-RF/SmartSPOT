#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Tailscale on the System page (tailpage.py), and what is behind it (tailscale.py): who sees it, what
may be asked, exactly what is run for it, and that Tailscale is as it was whenever nothing was joined.

  Join     the helper's part, tailscale.join(), disconnect() and down(), on a World (sim.py): a unit that was
           never on a tailnet, one that was, an older Tailscale; joined, waiting for an admin, refused, run
           out, called off; and that it is switched on for every start of the unit, or said not to be
  Called   the helper as the program it is (fakes/fakebin), stopped the way systemd stops it: a SIGTERM
           while `tailscale up` waits
  Asked    the controller's requests on a World: what is said in each state, what is refused, the
           commands, the log
  Https    the helper's other part, tailhttps.on() and off(), on a World with the real controller: the one
           route it sets and takes off, what it refuses, and that everything is as it was when it does not
           come to that
  Pages    the real pages over HTTP: signed in or not, the forms and nothing but them, the link, Cancel,
           the question before Disconnect, the owner's HTTPS frontend, the setup network
  Private  private HTTPS from its button to the page that comes through it, with the real pages, the real
           controller and the helper's part between them: who gets in there, what is refused, what stays
           as it is on the unit's own network

No tailnet, no Tailscale and no systemd are touched: the World and the stand-in play them. Every name,
link and code here is made up. This file starts programs and opens sockets, so it only runs in the tests
container without a network (test_harness.py: PROGRAM_TESTS).
"""
import http.server
import json
import os
import re
import signal
import ssl
import stat
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
import test_lookup                                                 # noqa: E402  pylint: disable=wrong-import-position
from sim import make_root                                          # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox, tmpdir                         # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import portal, tailhttps, tailpage, tailscale  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

LINK = "https://login.tailscale.com/a/0123456789ab"                # of the form Tailscale's own have; made up
LOGIN = tailscale.LOGIN_UNIT
NAME = "smartspot.tail0000.ts.net"                                 # what the World's Tailscale calls the unit
JOIN = ["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + LOGIN, "--property=TimeoutStopSec=40", "--",
        tailscale.HELPER, "tailscale-join"]
UP = "--timeout=%ds" % tailscale.JOIN_WAIT
OURS = {"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}}}}
SERVE_ON = ["tailscale", "serve", "--bg", "--https=443", "http://127.0.0.1:8443"]
SERVE_OFF = ["tailscale", "serve", "--https=443", "--set-path=/", "off"]
LAN_CONF = "/run/smartspot-setup/lan.conf"
SKIP = "starts programs and opens sockets, and this is "


def changes(argv):
    """Does this command change anything (rather than only look)?"""
    if argv[0] == "systemd-run":
        return True
    if argv[0] == "systemctl":
        return [a for a in argv[1:] if not a.startswith("-")][0] not in ("is-active", "is-enabled", "show", "status")
    if argv[0] == "tailscale":
        return argv[1:2] not in (["status"], ["version"]) and argv[1:3] not in (["debug", "prefs"], ["serve", "status"])
    if argv[0] == "nmcli":
        return not (argv[-2:] == ["device", "show"] or "show" in argv or argv[-2:] == ["--rescan", "no"])
    return argv[0] not in ("iw",)


def result(env):
    with open(env.p(tailscale.RESULT), encoding="ascii") as f:
        return json.load(f)


@unittest.skipIf(sandbox(), SKIP + sandbox())
class Join(unittest.TestCase):
    def setUp(self):
        self.b = Bench(self)
        self.env, self.w, self.ts = self.b.env, self.b.world, self.b.world.tailscale

    def calls(self):
        return [c for c, _ in self.w.calls]

    def ups(self):
        return [c for c in self.calls() if c[:2] == ["tailscale", "up"]]

    def test_a_unit_that_never_was_on_a_tailnet_joins_with_what_was_asked(self):
        # (Tailscale leaves HaveNodeKey out of what it says when there is no node key: that is what a new unit looks like)
        tailscale.join(self.env, ["--ssh", "Spot-7"])
        self.assertEqual(self.ups(), [["tailscale", "up", "--reset", "--ssh", "--hostname=spot-7", UP]])
        c = self.calls()
        self.assertEqual(c[c.index(["systemctl", "enable", "tailscaled.service"]) + 1], ["systemctl", "is-enabled", "tailscaled.service"],
                         "and so back after a reboot, which systemd is asked to confirm")
        self.assertIn("tailscaled.service", self.w.enabled)
        self.assertEqual(self.w.units.get("tailscaled.service"), "active")
        self.assertEqual(sorted(result(self.env)), ["at", "result"])
        self.assertEqual(result(self.env)["result"], "joined")
        self.assertEqual(stat.S_IMODE(os.stat(self.env.p(tailscale.RESULT)).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.env.p(tailscale.RESULT))).st_mode), 0o700)
        self.assertNotIn(["systemctl", "start", tailscale.LOGIN_UNIT], self.calls(), "it does not stop or start itself")

    def test_who_has_a_place_on_a_tailnet_and_who_has_not(self):
        fresh, was = ["--reset", "--hostname=spot-7"], ["--hostname=bench-1"]
        for what, how, opts in (("new", {}, fresh), ("new, an older Tailscale", {"old": True}, fresh),
                                ("a join that nobody finished, still in tailscaled's memory", {"logged_out": False, "url": LINK}, fresh),
                                ("left, and the tailnet could not be told", {"identity": True, "logged_out": True}, fresh),
                                ("disconnected", {"identity": True, "logged_out": False, "state": "Stopped"}, was),
                                ("its login ran out", {"identity": True, "logged_out": False, "state": "NeedsLogin"}, was),
                                ("disconnected, an older Tailscale", {"identity": True, "logged_out": False, "state": "Stopped", "old": True}, was)):
            with self.subTest(what=what):
                self.setUp()
                self.ts.update(how)
                if opts is was:
                    self.ts["prefs"]["Hostname"] = "bench-1"
                tailscale.join(self.env, ["spot-7"])
                self.assertEqual(self.ups(), [["tailscale", "up", *opts, UP]])
                self.assertEqual(result(self.env)["result"], "joined")

    def test_switched_on_for_every_start_or_said_not_to_be(self):
        for how in ("fails", "silent", "runtime"):      # systemctl says no; it says yes and it is not so; until the next start only
            with self.subTest(how=how):
                self.setUp()
                self.w.enabling = how
                with self.assertRaises(Refused) as e:
                    tailscale.join(self.env, [])
                self.assertIn("on the tailnet now, but it will not come back by itself after a restart", str(e.exception))
                self.assertEqual("File system is read-only" in str(e.exception), how == "fails", "systemd's own reason, when it gives one")
                self.assertEqual(result(self.env)["result"], "joined", "it is on the tailnet: that is not taken back")
                self.assertEqual((self.ts["state"], self.w.units.get("tailscaled.service")), ("Running", "active"))
                self.assertNotIn(["tailscale", "logout"], self.calls())
                self.assertFalse(tailscale.boots(self.env))
        self.setUp()
        tailscale.join(self.env, [])
        self.assertTrue(tailscale.boots(self.env))

    def test_one_that_an_admin_still_has_to_approve_stays_on(self):
        # somebody has logged in, so the unit has its place; approving it can take longer than the quarter of an hour
        self.ts["ends"] = "NeedsMachineAuth"
        clock = iter([0.0, float(tailscale.JOIN_WAIT)])
        tailscale.join(self.env, ["spot-7"], clock=lambda: next(clock))
        self.assertEqual(result(self.env)["result"], "approval")
        self.assertNotIn(["tailscale", "logout"], self.calls())
        self.assertIn("tailscaled.service", self.w.enabled, "it connects by itself once it is approved, after a restart too")
        self.assertEqual((self.ts["state"], self.ts["identity"], self.w.units.get("tailscaled.service")), ("NeedsMachineAuth", True, "active"))

    def test_called_off_while_an_admin_has_to_approve_gives_the_place_back(self):
        def approval():                     # as it is when the SIGTERM comes: logged in, not approved
            self.ts.update(state="NeedsMachineAuth", identity=True, url="")
            return tailscale.Called()
        self.ts["raise"] = approval
        with self.assertRaises(Refused):
            tailscale.join(self.env, [])
        self.assertEqual((self.ts["identity"], self.ts["logged_out"]), (False, True))
        self.assertNotIn("tailscaled.service", self.w.enabled)
        self.assertNotIn("tailscaled.service", self.w.units)

    def test_the_link_of_a_join_that_came_to_nothing_joins_nothing_later(self):
        # Seen with Tailscale 1.106.4: a logout on a unit without a node key does nothing, and the link it gave stays good for as long
        # as tailscaled runs. One that was running goes on running (its own business), and starts again for that
        for how in ("cancelled", "timeout"):
            for was in (False, True):
                with self.subTest(how=how, was=was):
                    self.setUp()
                    if was:
                        self.w.units["tailscaled.service"] = "active"
                    if how == "cancelled":
                        self.ts["raise"] = tailscale.Called()
                    else:
                        self.ts["fail"] = "timeout waiting for Tailscale service to enter a Running state"
                    with self.assertRaises(Refused):
                        tailscale.join(self.env, ["--ssh", "spot-7"])
                    self.assertEqual(self.ts["url"], "", "the link is still good")
                    self.assertEqual(self.calls()[-1], ["systemctl", "restart" if was else "stop", "tailscaled.service"])
                    self.assertEqual(self.w.units.get("tailscaled.service"), "active" if was else None)
                    self.assertEqual(self.ts["prefs"], {"RunSSH": False, "Hostname": "", "RouteAll": False}, "nothing of it is left")
                    self.assertNotIn("tailscaled.service", self.w.enabled)

    def test_a_new_login_that_nobody_did_leaves_the_unit_as_it_was(self):
        self.ts.update(state="NeedsLogin", identity=True, logged_out=False, fail="timeout waiting for Tailscale service to enter a Running state")
        self.ts["prefs"].update(RunSSH=True, Hostname="bench-1")
        self.w.units["tailscaled.service"] = "active"
        self.w.enabled.add("tailscaled.service")
        with self.assertRaises(Refused):
            tailscale.join(self.env, [])
        self.assertEqual(self.ups(), [["tailscale", "up", "--ssh", "--hostname=bench-1", UP]])
        self.assertNotIn(["tailscale", "logout"], self.calls(), "its place on the tailnet is not given up")
        self.assertIn("tailscaled.service", self.w.enabled, "it was switched on for good before: it is now")
        self.assertEqual((self.ts["identity"], self.ts["url"], self.w.units.get("tailscaled.service")), (True, "", "active"))

    def test_a_unit_that_was_joins_as_it_was(self):
        # Tailscale's own `up` without --reset refuses while a setting of the unit's own is not told again (the World's stand-in does
        # as Tailscale 1.106.4 does): its name and Tailscale SSH are told again exactly as they are, and nothing of what the page said
        for old in (False, True):               # True: an older Tailscale, which does not say (HaveNodeKey): nothing is reset either
            for state in ("Stopped", "NeedsLogin"):     # disconnected (its place kept); or its key has run out, and it logs in again
                for ssh, name, opts in ((False, "", []), (True, "", ["--ssh"]), (False, "Spot-7", ["--hostname=Spot-7"]),
                                        (True, "bench-1", ["--ssh", "--hostname=bench-1"])):
                    with self.subTest(old=old, state=state, ssh=ssh, name=name):
                        self.setUp()
                        self.ts.update(state=state, identity=True, logged_out=False, old=old)
                        self.ts["prefs"].update(RunSSH=ssh, Hostname=name)
                        tailscale.join(self.env, [] if ssh else ["--ssh", "other-name"])
                        self.assertEqual(self.ups(), [["tailscale", "up", *opts, UP]], "no --reset, and nothing of what the page said")
                        self.assertEqual(result(self.env)["result"], "joined")
                        self.assertEqual(self.ts["prefs"], {"RunSSH": ssh, "Hostname": name, "RouteAll": False}, "as it was")

    def test_settings_of_its_own_that_the_page_does_not_know_are_left_as_they_are(self):
        self.ts.update(state="Stopped", identity=True, logged_out=False)
        self.ts["prefs"].update(RunSSH=True, Hostname="bench-1", RouteAll=True)     # one made on the unit itself (--accept-routes)
        with self.assertRaises(Refused) as e:
            tailscale.join(self.env, [])
        self.assertIn("settings of its own", str(e.exception))
        self.assertEqual(self.ups(), [["tailscale", "up", "--ssh", "--hostname=bench-1", UP]], "asked once, and Tailscale itself said no")
        self.assertEqual(result(self.env)["result"], "settings")
        self.assertEqual(self.ts["prefs"], {"RunSSH": True, "Hostname": "bench-1", "RouteAll": True}, "nothing of them changed")
        c = self.calls()
        self.assertNotIn(["tailscale", "logout"], c, "its place on the tailnet is not given up")
        self.assertEqual(self.ts["state"], "Stopped")
        self.assertNotIn(["systemctl", "enable", "tailscaled.service"], c)
        self.assertEqual(c[-1:], [["systemctl", "stop", "tailscaled.service"]], "it was not running before")

    def test_settings_that_cannot_be_read_or_given_back_are_not_guessed(self):
        for raw, prefs in (("{", None), ("[]", None), (None, {"RunSSH": "yes"}), (None, {"Hostname": "bench 1"}), (None, {"Hostname": "--reset"}),
                           (None, {"Hostname": "x" * 64}), (None, {"Hostname": 7})):
            with self.subTest(raw=raw, prefs=prefs):
                self.setUp()
                self.ts.update(state="Stopped", identity=True, logged_out=False, prefs_raw=raw)
                self.ts["prefs"].update(prefs or {})
                with self.assertRaises(Refused):
                    tailscale.join(self.env, ["--ssh", "spot-7"])
                self.assertEqual(self.ups(), [], "no `tailscale up` with settings that were guessed")
                self.assertEqual(result(self.env)["result"], "settings")
                self.assertNotIn(["tailscale", "logout"], self.calls())

    def test_one_that_is_on_the_tailnet_already(self):
        self.ts.update(state="Running", identity=True, logged_out=False)
        tailscale.join(self.env, [])
        self.assertEqual(self.ups(), [])
        self.assertEqual(result(self.env)["result"], "joined")
        self.assertIn("tailscaled.service", self.w.enabled, "brought up by hand, perhaps: for every start from now on")

    def test_refused_is_put_back_and_the_half_made_key_goes(self):
        self.ts.update(fail="backend error: something")
        with self.assertRaises(Refused):
            tailscale.join(self.env, [])
        c = self.calls()
        self.assertIn(["tailscale", "logout"], c)
        self.assertEqual(c[-1:], [["systemctl", "stop", "tailscaled.service"]], "it was not running before")
        self.assertNotIn(["systemctl", "enable", "tailscaled.service"], c)
        self.assertEqual(result(self.env)["result"], "refused")
        self.assertNotIn("tailscaled.service", self.w.units)

    def test_nobody_used_the_link_in_time(self):
        self.ts.update(fail="timeout waiting for Tailscale service to enter a Running state")
        clock = iter([0.0, float(tailscale.JOIN_WAIT)])
        with self.assertRaises(Refused) as e:
            tailscale.join(self.env, [], clock=lambda: next(clock))
        self.assertIn("in time", str(e.exception))
        self.assertEqual(result(self.env)["result"], "timeout")
        self.assertIn(["tailscale", "logout"], self.calls())

    def test_called_off_while_it_waits(self):
        self.ts["raise"] = tailscale.Called()
        with self.assertRaises(Refused):
            tailscale.join(self.env, [])
        c = self.calls()
        self.assertEqual(c[c.index(["tailscale", "up", "--reset", UP]) + 1:], [["tailscale", "logout"], ["systemctl", "stop", "tailscaled.service"]])
        self.assertEqual(result(self.env)["result"], "cancelled")

    def test_a_unit_that_was_down_is_down_again_and_its_place_is_kept(self):
        self.w.units["tailscaled.service"] = "active"
        self.ts.update(state="Stopped", identity=True, logged_out=False, fail="backend error: something")
        with self.assertRaises(Refused):
            tailscale.join(self.env, [])
        c = self.calls()
        self.assertNotIn(["tailscale", "logout"], c, "its place on the tailnet is not given up")
        self.assertEqual(c[-2:], [["tailscale", "down"], ["systemctl", "restart", "tailscaled.service"]], "it was running before")
        self.assertEqual((self.ts["state"], self.ts["identity"]), ("Stopped", True))

    def test_not_installed(self):
        self.ts["missing"] = True
        with self.assertRaises(Refused) as e:
            tailscale.join(self.env, [])
        self.assertIn("not installed", str(e.exception))
        self.assertFalse([c for c in self.calls() if c[:2] in (["systemctl", "start"], ["systemctl", "enable"])])
        self.assertEqual(result(self.env)["result"], "failed")

    def test_what_may_be_asked(self):
        for args in (["--ssh", "--ssh"], ["a", "b"], ["bad name"], ["-x"], ["x" * 64], ["--reset"], ["--auth-key=file:/x"]):
            with self.assertRaises(Refused, msg=args):
                tailscale.join(self.env, args)
        self.assertEqual(self.ups(), [])

    def test_disconnect_keeps_its_place(self):
        self.w.units["tailscaled.service"] = "active"
        self.w.enabled.add("tailscaled.service")
        self.ts.update(state="Running", identity=True, logged_out=False)
        tailscale.disconnect(self.env, [])
        c = self.calls()
        self.assertEqual(c[0], ["systemctl", "stop", LOGIN, tailscale.HTTPS_ON], "a join, or private HTTPS that is being switched on, is ended first")
        self.assertEqual(c[1:], [["tailscale", "down"], ["systemctl", "disable", "--now", "tailscaled.service"]])
        self.assertEqual((self.ts["state"], self.ts["identity"]), ("Stopped", True))
        with self.assertRaises(Refused):
            tailscale.disconnect(self.env, ["now"])
        # and a join brings it back as it was, for every start again
        tailscale.join(self.env, [])
        self.assertEqual((self.ts["state"], "tailscaled.service" in self.w.enabled), ("Running", True))

    def test_leaving_gives_the_place_up_or_says_that_the_tailnet_was_not_told(self):
        for running in (True, False):           # on the tailnet; or disconnected before, with its place still on the card
            for away in (False, True):
                with self.subTest(running=running, away=away):
                    self.setUp()
                    self.ts.update(state="Running" if running else "Stopped", identity=True, logged_out=False, away=away)
                    if running:
                        self.w.units["tailscaled.service"] = "active"
                        self.w.enabled.add("tailscaled.service")
                    self.assertEqual(tailscale.down(self.env, [], sleep=lambda s: None), not away)
                    self.assertIn(["tailscale", "logout"], self.calls())
                    self.assertEqual(("tailscaled.service" in self.w.units, "tailscaled.service" in self.w.enabled), (False, False), "off, either way")
                    self.assertEqual(self.ts["identity"], away)
                    if away:
                        self.assertEqual(result(self.env)["result"], "unsaid")
                    else:
                        self.assertFalse(os.path.exists(self.env.p(tailscale.RESULT)))


@unittest.skipIf(sandbox(), SKIP + sandbox())
@unittest.skipIf(os.geteuid() == 0, "starts the helper, and for root the helper works on the real system")
class Called(unittest.TestCase):
    """smartspot-helper tailscale-join, stopped as systemd stops a unit: SIGTERM."""
    HERE = os.path.dirname(os.path.realpath(__file__))
    HELPER = os.path.join(os.path.dirname(HERE), "setup", "bin", "smartspot-helper")
    FAKE = os.path.join(HERE, "fakes", "fakebin")

    def setUp(self):
        self.root = tmpdir(self)
        make_root(self.root)
        os.makedirs(self.root + "/bin")
        for name in ("systemctl", "tailscale", "systemd-run"):
            os.symlink(self.FAKE, self.root + "/bin/" + name)

    def save(self, name, data):
        with open(self.root + "/" + name, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def calls(self):
        try:
            with open(self.root + "/calls.log", encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def start(self, *args):
        return subprocess.Popen([sys.executable, "-I", self.HELPER, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={"SMARTSPOT_SETUP_TEST_ROOT": self.root, "PATH": self.root + "/bin"})

    def test_sigterm_while_it_waits_puts_tailscale_back(self):
        self.save("tailscale.json", {"BackendState": "NeedsLogin", "AuthURL": ""})
        open(self.root + "/tailscale.block", "w", encoding="ascii").close()
        p = self.start("tailscale-join", "--ssh", "spot-7")
        try:
            for _ in range(300):
                if any(c[:2] == ["tailscale", "up"] for c in self.calls()):
                    break
                time.sleep(0.05)
            else:
                self.fail("it never got to `tailscale up`: %s" % self.calls())
            time.sleep(0.2)
            p.send_signal(signal.SIGTERM)
            out, err = p.communicate(timeout=60)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        self.assertEqual(p.returncode, 1, err)
        self.assertIn(b"called off", err)
        c = self.calls()
        up = c.index(["tailscale", "up", "--reset", "--ssh", "--hostname=spot-7", UP])
        self.assertEqual(c[up + 1:], [["tailscale", "logout"], ["systemctl", "stop", "tailscaled.service"]])
        with open(self.root + "/units.json", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"active": [], "enabled": []})
        with open(self.root + tailscale.RESULT, encoding="ascii") as f:
            self.assertEqual(json.load(f)["result"], "cancelled")
        self.assertEqual(out, b"")

    def test_a_join_that_comes_through(self):
        self.save("tailscale.json", {"BackendState": "NeedsLogin", "AuthURL": ""})
        p = self.start("tailscale-join")
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        with open(self.root + "/units.json", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"active": ["tailscaled.service"], "enabled": ["tailscaled.service"]})
        self.assertEqual((out, err), (b"", b""))

    def test_a_join_that_would_not_outlive_a_restart_says_so(self):
        open(self.root + "/enable.fail", "w", encoding="ascii").close()
        p = self.start("tailscale-join")
        _, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"it will not come back by itself after a restart", err)
        self.assertIn(b"File system is read-only", err)
        with open(self.root + "/units.json", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"active": ["tailscaled.service"], "enabled": []})


@unittest.skipIf(sandbox(), SKIP + sandbox())
class Asked(unittest.TestCase):
    def unit(self, conf=""):
        self.b = Bench(self, conf=conf).boot()
        self.w, self.ts = self.b.world, self.b.world.tailscale
        return self.b

    def get(self):
        self.w.now += 3                         # what was asked before counts no more (daemon.NETINFO_FRESH)
        a = self.b.ask({"op": "tailscale-get"})
        self.assertTrue(a["ok"], a)
        return a["ts"]

    def runs(self, since=0):
        return [c for c, _ in self.w.calls[since:] if changes(c)]

    def joined(self):
        """What the helper's join does once somebody has logged in: on the tailnet, and its unit gone."""
        self.ts.update(state="Running", url="", identity=True, logged_out=False)
        self.w.enabled.add("tailscaled.service")
        self.w.units.pop(LOGIN, None)

    def test_whether_it_comes_back_after_a_restart(self):
        self.unit()
        self.assertEqual(self.get()["boot"], False, "off, and not for every start")
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.assertEqual((self.get()["state"], self.get()["boot"]), ("connected", True))
        self.w.enabled.discard("tailscaled.service")        # switched off by hand, or it could never be switched on
        self.assertEqual((self.get()["state"], self.get()["boot"]), ("connected", False))
        for how, error in (("fails", "Failed to enable unit: File system is read-only"), ("silent", ""), ("runtime", "")):
            self.w.enabling = how
            a = self.b.ask({"op": "tailscale-boot"})
            self.assertFalse(a["ok"], how)
            self.assertIn("could not be switched on for every start of the unit", a["error"])
            self.assertIn(error, a["error"])
            self.assertEqual(self.get()["boot"], False, how)
        self.w.enabling = ""
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-boot"}), {"ok": True})
        self.assertEqual(self.runs(n), [["systemctl", "enable", "tailscaled.service"]])
        self.assertEqual(self.get()["boot"], True)
        self.assertTrue(any("tailscale: switched on for every start of the unit" in x for x in self.b.logs))
        real, self.w._cmd_systemctl = self.w._cmd_systemctl, lambda a, d: (1, "", "Failed to connect to bus") if a[0] == "is-enabled" else real(a, d)  # pylint: disable=protected-access
        self.assertIsNone(self.get()["boot"], "systemd does not say: not known, and not a yes")

    def test_to_be_switched_on_for_every_start_it_has_to_be_on_a_tailnet(self):
        self.unit()
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-boot"}), {"ok": False, "error": "This unit is not on a tailnet: there is nothing to come back to"})
        self.w.units["tailscaled.service"] = "active"       # running, and never joined
        self.w.now += 3
        self.assertFalse(self.b.ask({"op": "tailscale-boot"})["ok"])
        self.assertEqual(self.runs(n), [])

    def test_no_contact_is_not_off_and_not_a_new_login(self):
        self.unit()
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.ts["online"] = False                           # the internet is away: Tailscale goes on trying, by itself
        ts = self.get()
        self.assertEqual((ts["state"], ts["name"], ts["boot"]), ("away", NAME, True))
        for state in ("NoState", "Starting"):               # started without a network
            self.ts["state"] = state
            self.assertEqual(self.get()["state"], "away", state)
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}),
                         {"ok": False, "error": "The unit is on a tailnet already, and has no contact with it now: it connects again by itself"})
        self.assertEqual(self.runs(n), [])
        self.ts.update(state="Running", online=True)
        self.assertEqual(self.get()["state"], "connected")
        self.ts["status_extra"] = {"Self": {"DNSName": NAME + "."}}     # an older one that does not say: as before
        self.assertEqual(self.get()["state"], "connected")

    def test_a_login_that_ran_out(self):
        self.unit()
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.assertEqual(self.get()["expires"], 1813060800, "2027-06-15T12:00:00Z")
        self.ts["expiry"] = ""
        self.assertEqual(self.get()["expires"], 0, "key expiry is off for this device")
        self.ts.update(state="NeedsLogin", expiry="2026-12-01T00:00:00Z", url="https://login.tailscale.com/a/ofitself0000")
        ts = self.get()
        self.assertEqual((ts["state"], ts["identity"], ts["expires"], ts["link"]), ("reauth", True, 1796083200, ""), "a link is shown for a join only")
        for text in ("soon", 7, None, "2027-13-45T00:00:00Z", "0001-01-01T00:00:00Z"):
            self.ts["status_extra"] = {"Self": {"DNSName": NAME + ".", "KeyExpiry": text}, "BackendState": "Running"}
            self.assertEqual(self.get()["expires"], None, text)
        self.ts["status_extra"] = None
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}), {"ok": True}, "the new login is a join")
        self.assertEqual(self.runs(n), [JOIN])
        self.assertEqual(self.get()["state"], "login")

    def test_an_admin_has_to_approve_and_the_join_is_over(self):
        self.unit()
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.ts["state"] = "NeedsMachineAuth"
        ts = self.get()
        self.assertEqual((ts["state"], ts["joining"], ts["name"], ts["boot"]), ("approval", False, NAME, True))
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}),
                         {"ok": False, "error": "The login is done: an admin of the tailnet still has to approve this unit"})
        self.assertEqual(self.runs(n), [])

    def test_the_name_has_to_be_the_tailnets_own(self):
        self.unit()
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        for name, suffix, want in (("unit.tail0000.ts.net.", "tail0000.ts.net", "unit.tail0000.ts.net"), ("Unit.Tail0000.ts.net.", "tail0000.ts.net", "unit.tail0000.ts.net"),
                                   ("unit.evil.example.", "tail0000.ts.net", ""), ("a.b.tail0000.ts.net.", "tail0000.ts.net", ""),
                                   ("tail0000.ts.net.", "tail0000.ts.net", ""), ("unittail0000.ts.net.", "tail0000.ts.net", ""),
                                   ("unit.tail0000.ts.net.", "", "unit.tail0000.ts.net"), ("unit;x.tail0000.ts.net.", "tail0000.ts.net", "")):
            self.ts["status_extra"] = {"Self": {"DNSName": name, "Online": True}, "MagicDNSSuffix": suffix, "CurrentTailnet": {"Name": "x", "MagicDNSSuffix": suffix}}
            self.assertEqual(self.get()["name"], want, name)

    def test_off_and_what_it_offers(self):
        self.unit()
        n = len(self.w.calls)
        ts = self.get()
        self.assertEqual({k: ts[k] for k in ("state", "link", "joining", "identity", "serve", "last")},
                         {"state": "off", "link": "", "joining": False, "identity": None, "serve": None, "last": None})
        self.assertEqual(self.runs(n), [], "to look changes nothing")
        self.assertEqual(self.b.ask({"op": "tailscale-get"})["front"], {"host": "", "port": 8443, "by": ""})

    def test_not_installed(self):
        self.unit()
        self.ts["missing"] = True
        n = len(self.w.calls)
        self.assertEqual(self.get()["state"], "missing")
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}), {"ok": False, "error": "Tailscale is not installed on this unit"})
        self.assertEqual(self.runs(n), [])

    def test_a_join_and_what_is_run_for_it(self):
        self.unit()
        self.ts["link"] = LINK
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}), {"ok": True})
        self.assertEqual(self.runs(n), [JOIN])
        ts = self.get()
        self.assertEqual((ts["state"], ts["link"], ts["joining"]), ("login", LINK, True))
        self.assertTrue(any("a join with a login link was asked" in x for x in self.b.logs))
        self.assertFalse([x for x in self.b.logs if "login.tailscale" in x or "/a/" in x], "the link is in no log")
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}), {"ok": False, "error": "A join is under way already"})
        self.ts.update(state="NeedsMachineAuth", identity=True, logged_out=False, url="")
        self.assertEqual(self.get()["state"], "approval")
        self.joined()
        ts = self.get()
        self.assertEqual({k: ts[k] for k in ("state", "name", "addresses", "tailnet", "ssh", "link", "joining")},
                         {"state": "connected", "name": NAME, "addresses": ["100.64.0.7", "fd7a:115c:a1e0::7"], "tailnet": "example.org",
                          "ssh": False, "link": "", "joining": False})
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""}), {"ok": False, "error": "The unit is on the tailnet already"})

    def test_what_a_join_may_say(self):
        self.unit()
        n = len(self.w.calls)
        for req, error in (({"ssh": "1", "hostname": ""}, "Bad request: ssh"), ({"ssh": 1, "hostname": ""}, "Bad request: ssh"),
                           ({"ssh": False, "hostname": "x" * 64}, "Bad request: hostname"), ({"ssh": False, "hostname": 7}, "Bad request: hostname"),
                           ({"ssh": False, "hostname": "bad name"}, "The name on the tailnet: letters, digits and '-', 63 at most"),
                           ({"ssh": False, "hostname": "-x"}, "The name on the tailnet: letters, digits and '-', 63 at most"),
                           ({"ssh": False, "hostname": "--ssh"}, "The name on the tailnet: letters, digits and '-', 63 at most")):
            self.assertEqual(self.b.ask(dict(req, op="tailscale-join")), {"ok": False, "error": error}, req)
        self.assertEqual(self.runs(n), [])
        self.assertEqual(self.b.ask({"op": "tailscale-join", "ssh": True, "hostname": "Spot-7"}), {"ok": True})
        self.assertEqual(self.runs(n), [JOIN + ["--ssh", "spot-7"]])
        self.assertEqual(self.b.ask({"op": "tailscale-join"}), {"ok": False, "error": "A join is under way already"}, "SSH is off unless asked")

    def test_the_link_is_shown_only_when_it_is_tailscales_own(self):
        self.unit()
        self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""})
        for url in ("https://login.tailscale.example/a/0123456789abcdef", "http://login.tailscale.com/a/0123456789ab",
                    "https://login.tailscale.com.evil.example/a/0123456789ab", "https://evil.example/?login.tailscale.com/a/0123456789ab",
                    "https://login.tailscale.com@evil.example/a/0123456789ab", "https://login.tailscale.com/a/0123456789ab#x",
                    "https://login.tailscale.com/a/../../x", "javascript:alert(1)//https://login.tailscale.com/a/0123456789ab",
                    "https://login.tailscale.com/a/0123456789ab\n", "https://LOGIN.tailscale.com/a/0123456789ab", "https://login.tailscale.com/a/x"):
            self.ts["url"] = url
            ts = self.get()
            self.assertEqual((ts["state"], ts["link"], ts["elsewhere"]), ("login", "", True), url)
        self.ts["url"] = LINK
        self.assertEqual(self.get()["link"], LINK)

    def test_cancel(self):
        self.unit()
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-cancel"}), {"ok": True, "called_off": False})
        self.assertEqual(self.runs(n), [], "nothing under way: nothing done")
        self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""})
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-cancel"}), {"ok": True, "called_off": True})
        self.assertEqual(self.runs(n), [["systemctl", "stop", "--no-block", LOGIN]])
        self.assertTrue(any(x == "tailscale: the join was called off" for x in self.b.logs))
        self.w.units[LOGIN] = "deactivating"            # while the helper puts it back
        self.assertEqual(self.get()["state"], "calling-off")
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-cancel"}), {"ok": True, "called_off": False}, "once is enough")
        self.assertEqual(self.runs(n), [])

    def test_leave_comes_a_moment_later_and_only_once(self):
        self.unit()
        self.b.ask({"op": "tailscale-join", "ssh": False, "hostname": ""})
        self.joined()
        for how, cmd in (("down", "tailscale-disconnect"), ("logout", "tailscale-down")):
            with self.subTest(how=how):
                n = len(self.w.calls)
                self.assertEqual(self.b.ask({"op": "tailscale-leave", "how": how}), {"ok": True, "after": 3})
                self.assertEqual(self.runs(n), [["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + tailscale.LEAVE_UNIT,
                                                 "--on-active=3", "--timer-property=AccuracySec=1s", "--", tailscale.HELPER, cmd]])
                self.assertEqual(self.get()["state"], "leaving")
                self.assertEqual(self.b.ask({"op": "tailscale-leave", "how": how}), {"ok": False, "error": "The unit is leaving the tailnet already"})
                self.b.run(3)
                ts = self.get()
                self.assertEqual(ts["state"], "off")
                self.assertNotIn("tailscaled.service", self.w.enabled)
                self.joined()                                       # on it again, for the other one
                self.w.units["tailscaled.service"] = "active"
        for how in ("", "off", "reset", "funnel", None, 1, ["down"]):
            self.assertFalse(self.b.ask({"op": "tailscale-leave", "how": how})["ok"], how)

    def test_each_state_in_our_words(self):
        self.unit()
        w, ts = self.w, self.ts
        w.units["tailscaled.service"] = "failed"
        self.assertEqual(self.get()["state"], "failed")
        w.units["tailscaled.service"] = "active"
        for state, identity, joining, want in (("Stopped", True, False, "stopped"), ("NeedsLogin", True, False, "reauth"),
                                               ("NeedsLogin", False, False, "signed-out"), ("NoState", False, False, "starting"),
                                               ("Starting", False, False, "starting"), ("NeedsLogin", False, True, "starting"),
                                               ("Starting", True, False, "away"), ("Starting", True, True, "starting"), ("NoState", True, True, "starting"),
                                               ("Stopped", True, True, "starting"), ("NeedsMachineAuth", True, True, "approval"),
                                               ("Running", True, True, "connected"), ("SomethingNew", False, False, "no-answer")):
            ts.update(state=state, identity=identity, logged_out=not identity, url="")
            if joining:
                w.units[LOGIN] = "active"
            else:
                w.units.pop(LOGIN, None)
            got = self.get()
            self.assertEqual((got["state"], got["identity"]), (want, identity), (state, identity, joining))
        w.units.pop(LOGIN, None)
        ts.update(state="NeedsLogin", identity=True, logged_out=True)       # it left, and the tailnet could not be told: no place to come back to
        self.assertEqual((self.get()["state"], self.get()["identity"]), ("signed-out", False))
        ts.update(state="NeedsLogin", logged_out=False, prefs_raw="{", old=True)
        self.assertEqual(self.get()["identity"], None, "it cannot be told")
        ts["status_raw"] = "not what it says"
        self.assertEqual(self.get()["state"], "no-answer")

    def test_what_tailscale_says_is_checked(self):
        self.unit()
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.ts.update(status_extra={"Self": {"DNSName": "evil<b>.ts.net."}, "TailscaleIPs": ["192.168.1.50", "100.64.0.7", "8.8.8.8", "fd00::1"],
                                     "CurrentTailnet": {"Name": "ex\x1bample<b>"}})
        ts = self.get()
        self.assertEqual((ts["name"], ts["addresses"], ts["tailnet"]), ("", ["100.64.0.7"], "ex?ample<b>"))
        self.ts["status_extra"] = {"Self": "nonsense", "TailscaleIPs": "100.64.0.7", "CurrentTailnet": 5, "BackendState": 7}
        self.assertEqual(self.get()["state"], "no-answer")

    def test_what_serve_does_is_said_and_not_changed(self):
        self.unit(conf="https_frontend_host = %s\n" % NAME)
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        # taken: https://NAME/ itself (port 443, at /) passes something else on, so that these pages would take its place
        for serve, want in ((None, {"route": "off", "funnel": False, "other": 0, "taken": False}),
                            (OURS, {"route": "ours", "funnel": False, "other": 0, "taken": False}),
                            (dict(OURS, AllowFunnel={NAME + ":443": True}), {"route": "ours", "funnel": True, "other": 0, "taken": False}),
                            ({"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": True}),
                            ({"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/grafana": {"Proxy": "http://127.0.0.1:3000"}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": False}),
                            ({"TCP": {"8080": {"HTTPS": True}}, "Web": {NAME + ":8080": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": False}),
                            ({"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}, {"route": "other", "funnel": False, "other": 1, "taken": True}),
                            ({"TCP": {"443": {"TCPForward": "127.0.0.1:8443", "TerminateTLS": NAME}}}, {"route": "other", "funnel": False, "other": 1, "taken": True}),
                            (dict(OURS, TCP={"443": {"HTTPS": True}, "22": {"TCPForward": "127.0.0.1:22"}}),
                             {"route": "ours", "funnel": False, "other": 1, "taken": False}),
                            # these pages under a name the unit had before (seen: it stays there): not here, and nobody else's
                            ({"Web": {"other.tail0000.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}}}},
                             {"route": "off", "funnel": False, "other": 0, "taken": False}),
                            (dict(OURS, Web=dict(OURS["Web"], **{"other.tail0000.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}}})),
                             {"route": "ours", "funnel": False, "other": 0, "taken": False}),
                            ({"TCP": {"8080": {"HTTPS": True}}, "Web": {NAME + ":8080": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": False}),
                            ({"Web": {"other.tail0000.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": False}),
                            # after a rename, and back: the place is ours and port 443 is not served (seen), so it is not on
                            ({"Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}}}},
                             {"route": "off", "funnel": False, "other": 0, "taken": False}),
                            # `tailscale serve` without --bg, somebody's shell on the unit: there while that runs
                            ({"Foreground": {"1648d75797780c8b": {"TCP": {"443": {"HTTPS": True}},
                                                                  "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}}},
                             {"route": "other", "funnel": False, "other": 1, "taken": True}),
                            ({"Foreground": {"1648d75797780c8b": {"TCP": {"8080": {"HTTPS": True}}, "AllowFunnel": {NAME + ":8080": True},
                                                                  "Web": {NAME + ":8080": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}}},
                             {"route": "other", "funnel": True, "other": 1, "taken": False}),
                            (dict(OURS, Foreground={"1": "x", "2": {"TCP": 5}}), {"route": "ours", "funnel": False, "other": 0, "taken": False}),
                            ("not json", {"route": "unknown", "funnel": False, "other": 0, "taken": False}),
                            ([], {"route": "unknown", "funnel": False, "other": 0, "taken": False}),
                            ({"Web": "x", "TCP": ["443"], "AllowFunnel": "yes"}, {"route": "off", "funnel": False, "other": 0, "taken": False})):
            self.ts["serve"] = serve if not isinstance(serve, list) else "[]"
            n = len(self.w.calls)
            self.assertEqual(self.get()["serve"], want, serve)
            self.assertEqual(self.runs(n), [])
        self.assertFalse([c for c, _ in self.w.calls if c[:2] == ["tailscale", "funnel"] or c[:2] == ["tailscale", "serve"] and c[2:3] != ["status"]])

    def test_how_the_last_join_went(self):
        self.unit()
        os.makedirs(self.b.env.p(os.path.dirname(tailscale.RESULT)), mode=0o700)
        for text, want in (('{"result": "timeout", "at": 1700000000}', {"result": "timeout", "at": 1700000000}),
                           ('{"result": "settings", "at": 1700000000}', {"result": "settings", "at": 1700000000}),
                           ('{"result": "pwned", "at": 1}', None), ('{"result": "timeout", "at": "x"}', None), ("[]", None), ("{", None),
                           ('{"result": "timeout", "at": true}', None)):
            with open(self.b.env.p(tailscale.RESULT), "w", encoding="ascii") as f:
                f.write(text)
            self.assertEqual(self.get()["last"], want, text)


    # ---- private HTTPS: the controller's part ----------------------------------------------------------------

    def on_tailnet(self, conf=""):
        self.unit(conf)
        self.w.units["tailscaled.service"] = "active"
        self.joined()
        self.w.now += 3

    def test_the_name_the_pages_answer_for_is_set_by_root_alone(self):
        self.on_tailnet()
        for host in (NAME, "", "evil.example"):
            self.assertEqual(self.b.ask({"op": "tailscale-front", "host": host}), {"ok": False, "error": "Bad request"}, "the pages ask for no name")
        self.assertNotIn("front=", self.b.read(LAN_CONF))
        for host in ("Unit.ts.net", "unit", "192.168.1.50", "unit.ts.net:443", "https://unit.ts.net", "unit..ts.net", "unit.ts.net/x", "unit.ts.net\nlisten=eth0 8.8.8.8/8", " ", 7, None):
            self.assertFalse(self.b.ask({"op": "tailscale-front", "host": host}, root=True)["ok"], host)
        self.assertNotIn("front=", self.b.read(LAN_CONF))
        before = self.b.read(LAN_CONF)
        self.assertEqual(self.b.ask({"op": "tailscale-front", "host": NAME}, root=True), {"ok": True, "was": ""})
        self.assertEqual(self.b.read(LAN_CONF), before + "front=8443 %s\n" % NAME, "at once, and the rest as it was")
        self.assertEqual(self.b.ask({"op": "tailscale-get"})["front"], {"host": NAME, "port": 8443, "by": "page"})
        self.assertEqual(self.b.ask({"op": "tailscale-front", "host": "other.tail0000.ts.net"}, root=True), {"ok": True, "was": NAME})
        self.b.boot()                                       # the unit starts again: it is still so
        self.assertIn("front=8443 other.tail0000.ts.net\n", self.b.read(LAN_CONF))
        self.assertEqual(self.b.ask({"op": "tailscale-front", "host": ""}, root=True), {"ok": True, "was": "other.tail0000.ts.net"})
        self.assertEqual(self.b.read(LAN_CONF), before)
        self.b.boot()
        self.assertNotIn("front=", self.b.read(LAN_CONF))

    def test_a_name_that_is_not_one_in_the_state_is_none(self):
        self.on_tailnet()
        for bad in ("evil\nlisten=eth0 8.8.8.8/8", 7, ["x"], "x" * 300, "unit"):
            self.b.c.state.set("https_front", bad)
            self.b.boot()
            self.assertNotIn("front=", self.b.read(LAN_CONF), bad)

    def test_the_name_by_hand_in_setup_conf_comes_first(self):
        self.on_tailnet(conf="https_frontend_host = by-hand.tail0000.ts.net\nhttps_frontend_port = 9443\n")
        self.assertEqual(self.b.ask({"op": "tailscale-front", "host": NAME}, root=True), {"ok": False, "error": "setup.conf names one by hand (https_frontend_host)"})
        self.assertIn("front=9443 by-hand.tail0000.ts.net\n", self.b.read(LAN_CONF))
        self.assertEqual(self.b.ask({"op": "tailscale-get"})["front"], {"host": "by-hand.tail0000.ts.net", "port": 9443, "by": "conf"})
        self.unit(conf="lan_portal = no\n")
        self.assertFalse(self.b.ask({"op": "tailscale-front", "host": NAME}, root=True)["ok"], "there are no such pages")

    def test_what_is_run_to_switch_it_on_and_off(self):
        self.on_tailnet()
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-https", "on": True, "name": NAME}), {"ok": True, "after": 0})
        self.assertEqual(self.runs(n), [["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + tailscale.HTTPS_ON, "--", tailscale.HELPER,
                                         "tailscale-https", "on"]])
        self.assertEqual(self.get()["https"]["busy"], "on")
        self.assertEqual(self.b.ask({"op": "tailscale-https", "on": False, "name": NAME})["error"], "Private HTTPS is being switched on already: a moment")
        self.w.units.pop(tailscale.HTTPS_ON)
        self.ts["serve"] = OURS
        self.b.ask({"op": "tailscale-front", "host": NAME}, root=True)
        n = len(self.w.calls)
        self.assertEqual(self.b.ask({"op": "tailscale-https", "on": False, "name": NAME}), {"ok": True, "after": tailhttps.OFF_AFTER})
        self.assertEqual(self.runs(n), [["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + tailscale.HTTPS_OFF, "--on-active=3",
                                         "--timer-property=AccuracySec=1s", "--", tailscale.HELPER, "tailscale-https", "off"]],
                         "a few seconds later: somebody may be on the page through it")
        self.assertEqual(self.get()["https"]["busy"], "off")
        self.assertFalse(self.b.ask({"op": "tailscale-https", "on": True, "name": NAME})["ok"])
        self.assertTrue(any("tailscale: private HTTPS for these pages at https://%s/ was asked" % NAME in x for x in self.b.logs))

    def test_what_may_be_asked_of_it(self):
        self.on_tailnet()
        n = len(self.w.calls)
        for req in ({}, {"on": True}, {"name": NAME}, {"on": "yes", "name": NAME}, {"on": 1, "name": NAME}, {"on": True, "name": 7}, {"on": True, "name": "x" * 300}):
            self.assertFalse(self.b.ask(dict(req, op="tailscale-https"))["ok"], req)
        for name in ("", "other.tail0000.ts.net", NAME + ".", "evil.example"):
            self.assertEqual(self.b.ask({"op": "tailscale-https", "on": True, "name": name}),
                             {"ok": False, "error": "This unit has another name on the tailnet than that page said: look at it again"}, name)
        self.w.units[LOGIN] = "active"
        self.w.now += 3
        self.assertFalse(self.b.ask({"op": "tailscale-https", "on": True, "name": NAME})["ok"])
        self.w.units.pop(LOGIN)
        self.ts["state"] = "Stopped"
        self.w.now += 3
        self.assertFalse(self.b.ask({"op": "tailscale-https", "on": True, "name": NAME})["ok"], "not on the tailnet now")
        self.assertEqual(self.runs(n), [])

    def test_what_stands_in_the_way_is_said_and_nothing_is_run(self):
        web = lambda port, path="/": {"TCP": {str(port): {"HTTPS": True}}, "Web": {"%s:%d" % (NAME, port): {"Handlers": {path: {"Proxy": "http://127.0.0.1:3000"}}}}}
        for why, how, conf in (("certs", {"certs": False}, ""), ("taken", {"serve": web(443)}, ""), ("taken", {"serve": {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}}, ""),
                               ("taken", {"serve": {"Foreground": {"1": web(443)}}}, ""), ("funnel", {"serve": dict(web(443, "/pub"), AllowFunnel={NAME + ":443": True})}, ""),
                               ("funnel", {"serve": dict(web(8443), AllowFunnel={NAME + ":8443": True})}, ""), ("unknown", {"serve": "not json"}, ""),
                               ("conf", {}, "https_frontend_host = by-hand.tail0000.ts.net\n"),
                               ("name", {"status_extra": {"Self": {"DNSName": "evil<b>.ts.net.", "Online": True}}}, ""), ("away", {"online": False}, "")):
            with self.subTest(why=why, how=how):
                self.on_tailnet(conf)
                self.ts.update(how)
                ts = self.get()
                self.assertEqual((ts["https"]["why"], ts["https"]["on"]), (why, False))
                n = len(self.w.calls)
                a = self.b.ask({"op": "tailscale-https", "on": True, "name": ts["name"] or NAME})
                self.assertFalse(a["ok"])
                if ts["name"] and why != "away":
                    self.assertEqual(a["error"], tailhttps.SAID[why])
                self.assertEqual(self.runs(n), [])
        for how in ({}, {"serve": web(8080)}, {"serve": web(443, "/grafana")}, {"serve": {"Foreground": {"1": web(8080)}}}):
            self.on_tailnet()
            self.ts.update(how)
            self.assertEqual(self.get()["https"]["why"], "", how)

    def test_on_is_said_only_when_all_of_it_is(self):
        self.on_tailnet()
        self.ts["serve"] = OURS
        self.assertEqual({k: self.get()["https"][k] for k in ("on", "why", "renamed")}, {"on": False, "why": "", "renamed": ""}, "Serve passes it on to nobody")
        self.b.ask({"op": "tailscale-front", "host": NAME}, root=True)
        self.assertTrue(self.get()["https"]["on"])
        for key, off, on in (("certs", False, True), ("serve", None, OURS), ("serve", dict(OURS, AllowFunnel={NAME + ":443": True}), OURS), ("online", False, True)):
            self.ts[key] = off
            self.assertFalse(self.get()["https"]["on"], (key, off))
            self.ts[key] = on
            self.assertTrue(self.get()["https"]["on"])
        self.ts["name"] = "renamed.tail0000.ts.net"         # in the admin console: the pages answer for the old name, and Serve has only that
        ts = self.get()["https"]
        self.assertEqual((ts["on"], ts["why"], ts["renamed"]), (False, "", NAME))

    def test_how_it_went_the_last_time(self):
        self.on_tailnet()
        os.makedirs(self.b.env.p(os.path.dirname(tailhttps.RESULT)), mode=0o700)
        for text, want in (('{"result": "pages", "at": 1700000000, "cert": null}', {"result": "pages", "at": 1700000000, "cert": None}),
                           ('{"result": "on", "at": 1700000000, "cert": false}', {"result": "on", "at": 1700000000, "cert": False}),
                           ('{"result": "pwned", "at": 1}', None), ('{"result": "on", "at": "x"}', None), ('{"result": "on", "at": 5, "cert": "yes"}', None), ("[]", None), ("{", None)):
            with open(self.b.env.p(tailhttps.RESULT), "w", encoding="ascii") as f:
                f.write(text)
            self.assertEqual(self.get()["https"]["last"], want, text)


@unittest.skipIf(sandbox(), SKIP + sandbox())
class Https(unittest.TestCase):
    """What `smartspot-helper tailscale-https on|off` does. The pages themselves and the certificate are played here (Private has the
    real pages): they answer when the controller has written the name down for them, as the real ones do."""

    def unit(self, conf="", **how):
        self.b = Bench(self, conf=conf).boot()
        self.w, self.ts, self.env = self.b.world, self.b.world.tailscale, self.b.env
        self.w.units["tailscaled.service"] = "active"
        self.w.enabled.add("tailscaled.service")
        self.ts.update(dict({"state": "Running", "identity": True, "logged_out": False}, **how))
        self.asked, self.looked, self.cert = [], [], True
        self.ready = lambda port, name: "front=%d %s\n" % (port, name) in self.front()
        self.n = len(self.w.calls)
        return self.b

    def front(self):
        return self.b.read(LAN_CONF)

    def ask(self, req):
        self.asked.append(req)
        return self.b.ask(req, root=True)

    def on(self):
        tick = iter(range(0, 10000))
        tailhttps.on(self.env, self.ask, answers=lambda port, name: self.ready(port, name),
                     arrives=lambda name, address: self.looked.append((name, address)) or self.cert, sleep=lambda s: None, clock=lambda: next(tick))

    def off(self):
        tailhttps.off(self.env, self.ask)

    def runs(self):
        return [c for c, _ in self.w.calls[self.n:] if changes(c)]

    def said(self):
        with open(self.env.p(tailhttps.RESULT), encoding="ascii") as f:
            j = json.load(f)
        self.assertEqual(sorted(j), ["at", "cert", "result"])
        self.assertEqual(stat.S_IMODE(os.stat(self.env.p(tailhttps.RESULT)).st_mode), 0o600)
        return j["result"], j["cert"]

    OTHERS = {"TCP": {"443": {"HTTPS": True}, "80": {"HTTP": True}, "8443": {"HTTPS": True}, "22": {"TCPForward": "127.0.0.1:22"}},
              "Web": {NAME + ":443": {"Handlers": {"/other": {"Proxy": "http://127.0.0.1:3000"}}}, NAME + ":80": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3002"}}},
                      NAME + ":8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3001"}}}}}

    def test_on_and_off_again(self):
        self.unit()
        before = self.front()
        self.on()
        self.assertEqual(self.runs(), [SERVE_ON], "this one command, and no other")
        self.assertEqual(self.ts["serve"], OURS)
        self.assertEqual(self.front(), before + "front=8443 %s\n" % NAME)
        self.assertEqual(self.asked, [{"op": "tailscale-front", "host": NAME}])
        self.assertEqual(self.said(), ("on", True))
        self.assertEqual(self.looked, [(NAME, "100.64.0.7")], "its certificate, at the unit's own address on the tailnet")
        self.n, self.asked = len(self.w.calls), []
        self.off()
        self.assertEqual(self.runs(), [SERVE_OFF])
        self.assertEqual(self.ts["serve"], None)
        self.assertEqual(self.front(), before)
        self.assertEqual(self.asked, [{"op": "tailscale-front", "host": ""}])
        self.assertEqual(self.said(), ("off", None))

    def test_what_serve_does_besides_stays_as_it_is(self):
        self.unit(serve=json.loads(json.dumps(self.OTHERS)))
        self.on()
        both = json.loads(json.dumps(self.OTHERS))
        both["Web"][NAME + ":443"]["Handlers"]["/"] = {"Proxy": "http://127.0.0.1:8443"}
        self.assertEqual(self.ts["serve"], both)
        self.off()
        self.assertEqual(self.ts["serve"], self.OTHERS)
        self.assertEqual(self.runs(), [SERVE_ON, SERVE_OFF])

    def test_what_stands_in_the_way_is_left_as_it_is(self):
        place = {"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        for why, conf, how in (("taken", "", {"serve": place}), ("taken", "", {"serve": {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}}),
                               ("taken", "", {"serve": {"Foreground": {"1": place}}}), ("funnel", "", {"serve": dict(self.OTHERS, AllowFunnel={NAME + ":443": True})}),
                               ("certs", "", {"certs": False}), ("unknown", "", {"serve": "{"}), ("away", "", {"state": "Stopped"}), ("away", "", {"online": False}),
                               ("away", "", {"state": "NeedsLogin"}), ("conf", "https_frontend_host = by-hand.tail0000.ts.net\n", {}),
                               ("pages", "lan_portal = no\n", {})):
            with self.subTest(why=why, how=how):
                self.unit(conf, **json.loads(json.dumps(how)))
                front = self.front()
                with self.assertRaises(Refused) as e:
                    self.on()
                self.assertEqual(str(e.exception), "Private HTTPS was not switched on: " + tailhttps.SAID[why])
                self.assertEqual((self.runs(), self.asked), ([], []), "nothing was done at all")
                self.assertEqual(self.ts["serve"], how.get("serve"))
                self.assertEqual(self.front(), front)
                self.assertEqual(self.said(), (why, None))

    def test_the_pages_have_to_answer_first(self):
        self.unit()
        before, self.ready = self.front(), lambda port, name: False         # they do not, or it is something else that does (Private)
        with self.assertRaises(Refused):
            self.on()
        self.assertEqual(self.runs(), [], "Serve was not told of a place where they are not")
        self.assertEqual(self.said(), ("pages", None))
        self.assertEqual(self.front(), before)
        self.assertEqual([a["host"] for a in self.asked], [NAME, ""])
        # and no controller to ask
        self.unit()
        self.b.ask = lambda req, root=False: None
        with self.assertRaises(Refused):
            self.on()
        self.assertEqual((self.runs(), self.said()), ([], ("pages", None)))

    def test_tailscale_does_not_take_it(self):
        for rc, text in ((1, "sending serve config: updating config: foreground listener already exists for port 443\n"), (124, "tailscale: no answer in 20 s"), (0, "")):
            with self.subTest(rc=rc):
                self.unit(serve=json.loads(json.dumps(self.OTHERS)), serve_fails=(rc, "", text))
                before = self.front()
                with self.assertRaises(Refused):
                    self.on()
                self.assertEqual(self.runs(), [SERVE_ON], "nothing of ours is there to take off")
                self.assertEqual(self.ts["serve"], self.OTHERS)
                self.assertEqual(self.front(), before)
                self.assertEqual(self.said(), ("refused", None))

    def test_somebody_else_changes_it_at_the_same_moment(self):
        def funnel(ts):
            ts["serve"]["AllowFunnel"] = {NAME + ":443": True}

        def route(ts):
            ts["serve"].setdefault("TCP", {})["9000"] = {"TCPForward": "127.0.0.1:9000"}

        for then, left in ((funnel, {}), (route, {"TCP": {"9000": {"TCPForward": "127.0.0.1:9000"}}})):
            with self.subTest(then=then.__name__):
                def once(ts, then=then):
                    ts["serve_then"] = None
                    then(ts)
                self.unit(serve_then=once)
                before = self.front()
                with self.assertRaises(Refused):
                    self.on()
                self.assertEqual(self.runs(), [SERVE_ON, SERVE_OFF], "ours is taken back, with the command for ours alone")
                self.assertEqual(self.ts["serve"] or {}, left, "what is somebody else's stays")
                self.assertEqual(self.front(), before)
                self.assertEqual(self.said(), ("changed", None))

    def test_it_is_on_already(self):
        self.unit()
        self.on()
        self.n = len(self.w.calls)
        self.on()
        self.assertEqual(self.runs(), [])
        self.assertEqual((self.ts["serve"], self.said()), (OURS, ("on", True)))
        self.assertIn("front=8443 %s\n" % NAME, self.front())

    def test_a_unit_that_was_renamed(self):
        self.unit()
        self.on()
        self.ts["name"] = "renamed.tail0000.ts.net"
        self.on()
        self.assertIn("front=8443 renamed.tail0000.ts.net\n", self.front())
        self.assertNotIn(NAME, self.front())
        self.assertEqual(sorted(self.ts["serve"]["Web"]), ["renamed.tail0000.ts.net:443", NAME + ":443"],
                         "what is left of the old name leads to nobody; only a reset of all of Serve would take it out")
        self.assertEqual(self.said(), ("on", True))
        # when it does not come to it, they go on answering for the name they had
        self.ts["name"], self.ready = "again.tail0000.ts.net", lambda port, name: False
        with self.assertRaises(Refused):
            self.on()
        self.assertIn("front=8443 renamed.tail0000.ts.net\n", self.front())

    def test_a_certificate_that_is_not_there_yet(self):
        self.unit()
        self.cert = False
        self.on()
        self.assertEqual(self.said(), ("on", False), "it is on: the first visit gets it")
        self.assertGreater(len(self.looked), 1, "it was tried more than once")
        self.assertEqual(self.ts["serve"], OURS)

    def test_with_the_name_by_hand_in_setup_conf(self):
        self.unit(conf="https_frontend_host = %s\nhttps_frontend_port = 9443\n" % NAME)
        before = self.front()
        self.assertIn("front=9443 %s\n" % NAME, before)
        self.on()
        self.assertEqual((self.runs(), self.asked), ([SERVE_ON[:-1] + ["http://127.0.0.1:9443"]], []), "the name is there: only Serve is told")
        self.off()
        self.assertEqual((self.runs()[1:], self.asked), ([SERVE_OFF], []), "and what is set by hand stays set")
        self.assertEqual(self.front(), before)

    def test_off_takes_off_what_is_ours_and_nothing_else(self):
        place = {"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        for serve in (None, place, {"TCP": {"443": {"TCPForward": "127.0.0.1:8443"}}}):
            self.unit(serve=json.loads(json.dumps(serve)))
            self.b.ask({"op": "tailscale-front", "host": NAME}, root=True)
            self.off()
            self.assertEqual((self.runs(), self.ts["serve"]), ([], serve), "not ours")
            self.assertNotIn("front=", self.front())
            self.assertEqual(self.said(), ("off", None))

    def test_off_while_tailscale_cannot_be_told(self):
        """The pages stop answering there whatever Serve does: what is left leads to nobody, and that is said."""
        for how in ({"state": "Stopped"}, {"serve_fails": (124, "", "tailscale: no answer in 20 s")}, {"serve": "{"}):
            with self.subTest(how=how):
                self.unit()
                self.on()
                self.ts.update(how)
                with self.assertRaises(Refused):
                    self.off()
                self.assertNotIn("front=", self.front())
                self.assertEqual(self.said(), ("stuck", None))

    def test_a_leave_forgets_it_and_a_disconnect_does_not(self):
        self.unit()
        self.on()
        tailscale.disconnect(self.env, [])
        self.assertIn("front=8443 %s\n" % NAME, self.front(), "it comes back with the tailnet")
        self.assertEqual(self.ts["serve"], OURS)
        self.ts["state"] = "Running"
        tailscale.down(self.env, [], sleep=lambda s: None)
        tailhttps.forget(self.env, self.ask)
        self.assertNotIn("front=", self.front())


class Signed(test_lan.Pages):
    """Somebody signed in to the real pages of a simulated unit, and what they see and press."""

    def signed(self, **kw):
        b = self.online_on_the_cable(**kw)
        self.w, self.ts = b.world, b.world.tailscale
        self.ts["link"] = LINK
        return b, self.sign_in()

    def system(self, cookie, **kw):
        status, _, text = self.http("GET", "/setup/", cookie=cookie, **kw)
        self.assertEqual(status, 200)
        return text

    def follow(self, cookie, **kw):
        status, headers, text = self.http("GET", tailpage.PAGE, cookie=cookie, **kw)
        self.assertEqual(status, 200, text)
        return headers, text

    def post(self, path, form, cookie, **kw):
        return self.http("POST", path, form, cookie=cookie, **kw)

    def runs(self, since=0):
        return [c for c, _ in self.b.world.calls[since:] if changes(c)]

    def card(self, text):
        m = re.search(r"<section><h2>Tailscale .*?</section>", text, re.S)
        return m.group(0) if m else ""

    def joined(self):
        self.ts.update(state="Running", url="", identity=True, logged_out=False)
        self.w.units.pop(LOGIN, None)
        self.w.enabled.add("tailscaled.service")
        self.w.now += 3

    def connected(self, **kw):
        b, cookie = self.signed(**kw)
        b.world.units["tailscaled.service"] = "active"
        self.joined()
        return b, cookie


@unittest.skipIf(sandbox(), SKIP + sandbox())
class Pages(Signed):
    FRONT = "unit.tail0000.ts.net"                                  # the frontend's name in setup.conf (made up)

    def test_only_who_is_signed_in_sees_it_or_can_ask(self):
        b = self.online_on_the_cable()
        status, _, text = self.http("GET", "/setup/")
        self.assertNotIn("Tailscale", text)
        status, headers, _ = self.http("GET", tailpage.PAGE)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        token = self.token()
        n = len(b.world.calls)
        for path, form in (("/tailscale-join", {"hostname": ""}), ("/tailscale-cancel", {}), ("/tailscale-leave", {}), ("/tailscale-boot", {}),
                           ("/tailscale-https", {"do": "on", "name": NAME}), ("/tailscale-leave-confirm", {"how": "down", "ticket": "0" * 32})):
            self.assertEqual(self.http("POST", path, dict(form, token=token))[0], 403, path)
        self.assertEqual(self.runs(n), [])
        cookie = self.sign_in()
        card = self.card(self.system(cookie))
        self.assertIn("<span class='pill '>off</span>", card)
        self.assertIn("<button type=submit>Join with a login link</button>", card)
        self.assertIn("<input type=checkbox name=ssh value=1><span>Tailscale SSH", card, "unticked: SSH is off unless asked")
        self.assertNotIn("checked", card)
        self.assertNotIn("auth-key", card)
        self.assertIn("sudo smartspot-helper tailscale-up", card)

    def test_a_join_shown_as_it_goes(self):
        b, cookie = self.signed()
        n = len(b.world.calls)
        status, headers, _ = self.post("/tailscale-join", {"token": self.token(cookie=cookie), "hostname": " Spot-7 ", "ssh": "1"}, cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        self.assertEqual(self.runs(n), [JOIN + ["--ssh", "spot-7"]])
        headers, text = self.follow(cookie)
        self.assertIn("<meta http-equiv=refresh content=3>", text)
        self.assertIn("<a href='%s' target=_blank rel='noopener noreferrer'>Log in to Tailscale</a>" % LINK, text)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(headers["referrer-policy"], "same-origin")
        self.assertIn("<button type=submit class=quiet>Cancel</button>", text)
        card = self.card(self.system(cookie))
        self.assertIn("waiting for your login", card)
        self.assertIn("<a href='%s'>Follow it here</a>" % tailpage.PAGE, card)
        self.ts.update(state="NeedsMachineAuth", identity=True, logged_out=False, url="")
        self.w.now += 3
        self.assertIn("An admin of the tailnet still has to approve this device", self.follow(cookie)[1])
        self.joined()
        _, text = self.follow(cookie)
        self.assertNotIn("http-equiv=refresh", text)
        for must in ("<span class='pill ok'>connected</span>", "<dt>Name</dt><dd><code>%s</code></dd>" % NAME,
                     "<code>100.64.0.7</code> <code>fd7a:115c:a1e0::7</code> (on the tailnet only)", "<dt>Tailnet</dt><dd>example.org</dd>",
                     "<dt>Tailscale SSH</dt><dd>off</dd>", "Back to the System page", "Disconnect…"):
            self.assertIn(must, text)
        for r in self.responses:
            self.assertNotIn("location': '" + LINK, r, "nothing ever redirects to the link")
        self.assertFalse([x for x in self.unit.logs + b.logs if "login.tailscale" in x], "the link is in no log")

    def test_connected_now_is_not_said_to_be_for_good_when_it_is_not(self):
        b, cookie = self.connected()
        card = self.card(self.system(cookie))
        self.assertIn("<dt>After a restart</dt><dd>connects again by itself</dd>", card)
        self.assertNotIn("/tailscale-boot", card)
        self.w.enabled.discard("tailscaled.service")
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertIn("<dt>After a restart</dt><dd>stays off the tailnet</dd>", card)
        self.assertIn("<p class='msg err'>Connected now, but not after the next start of this unit", card)
        self.assertNotIn("connects again by itself", card)
        self.assertIn("<form method=post action=/tailscale-boot>", card)
        token, n = self.token(cookie=cookie), len(b.world.calls)
        self.w.enabling = "fails"
        status, headers, _ = self.post("/tailscale-boot", {"token": token}, cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        _, text = self.follow(cookie)
        self.assertIn("<div class='msg err'>Tailscale could not be switched on for every start of the unit: Failed to enable unit: File system is read-only", text)
        self.assertIn("Connected now, but not after the next start of this unit", text)
        self.w.enabling = ""
        self.post("/tailscale-boot", {"token": token}, cookie)
        _, text = self.follow(cookie)
        self.assertIn("<div class='msg'>Switched on: this unit connects to the tailnet by itself after every start.</div>", text)
        self.assertNotIn("not after the next start", text)
        self.assertEqual(self.runs(n), [["systemctl", "enable", "tailscaled.service"]] * 2)
        for form in ({"token": token, "x": "1"}, {"token": token, "on": "no"}):
            self.assertEqual(self.post("/tailscale-boot", form, cookie)[0], 400)

    def test_no_contact_now(self):
        _, cookie = self.connected()
        self.ts["online"] = False
        self.w.now += 3
        card = self.card(self.system(cookie))
        for must in ("<span class='pill warn'>no contact now</span>", "It connects again by itself", "no new login", "<code>%s</code>" % NAME,
                     "<dt>After a restart</dt><dd>connects again by itself</dd>", "Disconnect…"):
            self.assertIn(must, card)
        for no in ("/tailscale-cancel", "/tailscale-join"):
            self.assertNotIn(no, card, "there is nothing to call off and nothing to join")
        _, text = self.follow(cookie)
        self.assertIn("<meta http-equiv=refresh content=", text, "it is looked at again by itself")
        self.assertIn("Back to the System page", text)
        self.w.enabled.discard("tailscaled.service")
        self.w.now += 3
        self.assertIn("On the tailnet now, but not after the next start of this unit", self.card(self.system(cookie)))

    def test_a_new_login_is_wanted(self):
        b, cookie = self.connected()
        self.ts.update(state="NeedsLogin", expiry="2026-12-01T00:00:00Z", url="https://login.tailscale.com/a/ofitself0000")
        self.w.now += 3
        card = self.card(self.system(cookie))
        for must in ("<span class='pill warn'>needs a new login</span>", "Its login ran out on 1 December 2026", "<button type=submit>Log in again</button>",
                     "with its own name and settings", "Disconnect…"):
            self.assertIn(must, card)
        for no in ("/tailscale-cancel", "not on a tailnet", "ofitself0000", "name=ssh"):
            self.assertNotIn(no, card)
        self.ts["expiry"] = ""
        self.w.now += 3
        self.assertIn("Its login has ended: it ran out, or this unit was removed from the tailnet", self.card(self.system(cookie)))
        n = len(b.world.calls)
        self.post("/tailscale-join", {"token": self.token(cookie=cookie), "hostname": ""}, cookie)
        self.assertEqual(self.runs(n), [JOIN])
        self.assertIn("Log in to Tailscale</a>", self.follow(cookie)[1])

    def test_an_admin_has_to_approve(self):
        _, cookie = self.signed()
        self.post("/tailscale-join", {"token": self.token(cookie=cookie), "hostname": ""}, cookie)
        self.ts.update(state="NeedsMachineAuth", identity=True, logged_out=False, url="")
        self.w.now += 3
        _, text = self.follow(cookie)
        self.assertIn("An admin of the tailnet still has to approve this device", text)
        self.assertIn("/tailscale-cancel", text, "the join is still under way")
        self.w.units.pop(LOGIN)                             # it did not wait for longer than a quarter of an hour
        self.w.enabled.add("tailscaled.service")
        tailscale._said(self.b.env, "approval")             # pylint: disable=protected-access
        self.w.now += 3
        _, text = self.follow(cookie)
        for must in ("<span class='pill warn'>waiting for approval</span>", "<code>%s</code>" % NAME, "it connects by itself", "Disconnect…"):
            self.assertIn(must, text)
        self.assertNotIn("/tailscale-cancel", text, "there is nothing to call off any more")
        self.assertNotIn("/tailscale-join", text)

    def test_how_long_the_login_is_good_for(self):
        _, cookie = self.connected()
        now = time.time()
        self.ts["expiry"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 100 * 86400))
        card = self.card(self.system(cookie))
        day = time.gmtime(now + 100 * 86400)
        when = "%d %s" % (day.tm_mday, time.strftime("%B %Y", day))
        self.assertIn("<dt>Login</dt><dd>good until %s</dd>" % when, card)
        self.assertIn("Disable key expiry", card, "what the owner can do about it, at Tailscale")
        self.assertIn("whoever has this unit or a copy of its card", card, "and what that costs")
        self.assertNotIn("msg err", card)
        self.ts["expiry"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 5 * 86400))
        self.w.now += 3
        self.assertIn("<p class='msg err'>The login of this unit runs out in 5 days", self.card(self.system(cookie)))
        self.ts["expiry"] = ""
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertIn("<dt>Login</dt><dd>does not run out</dd>", card)
        self.assertNotIn("Disable key expiry", card)

    def test_what_it_says_before_a_join(self):
        _, cookie = self.signed()
        card = self.card(self.system(cookie))
        self.assertIn("connects by itself after every start", card)
        self.assertIn("a step of its own, once it is joined", card, "to join alone does not open these pages to the tailnet")
        self.ts["missing"] = True
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertIn("comes with the SmartSPOT image", card)
        self.assertIn("Nothing is installed from this page", card)
        self.assertNotIn("<form", card)

    def test_a_leave_that_the_tailnet_was_not_told_of(self):
        _, cookie = self.signed()
        tailscale._said(self.b.env, "unsaid")               # pylint: disable=protected-access
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertIn("<p class='msg err'>This unit left the tailnet, but the tailnet could not be told", card)
        self.assertIn("admin console", card)
        self.assertNotIn("The last join from this page", card)

    def test_a_link_that_is_not_tailscales_own_is_not_a_link(self):
        _, cookie = self.signed()
        self.ts["link"] = "https://login.tailscale.example/a/0123456789abcdef"
        self.post("/tailscale-join", {"token": self.token(cookie=cookie), "hostname": ""}, cookie)
        _, text = self.follow(cookie)
        self.assertNotIn("login.tailscale.example", text)
        self.assertNotIn("<a href='https", text)
        self.assertIn("a login server of its own", text)

    def test_forms_that_are_not_exactly_those_do_nothing(self):
        b, cookie = self.signed()
        token = self.token(cookie=cookie)
        n = len(b.world.calls)
        for path, form in (("/tailscale-join", {}), ("/tailscale-join", {"hostname": "", "x": "1"}), ("/tailscale-join", {"hostname": "", "ssh": "on"}),
                           ("/tailscale-join", {"hostname": "", "ssh": "true"}), ("/tailscale-join", {"hostname": "a b"}),
                           ("/tailscale-join", {"hostname": "x" * 64}), ("/tailscale-join", {"hostname": "a;b"}),
                           ("/tailscale-join", {"hostname": "", "authkey": "tskey-auth-SYNTHETIC0"}),
                           ("/tailscale-cancel", {"x": ""}), ("/tailscale-leave", {"how": "down"}),
                           ("/tailscale-https", {"do": "on"}), ("/tailscale-https", {"do": "funnel", "name": NAME}), ("/tailscale-https", {"name": NAME}),
                           ("/tailscale-https", {"do": "on", "name": "a b"}), ("/tailscale-https", {"do": "on", "name": "x" * 254}),
                           ("/tailscale-https", {"do": "on", "name": NAME, "port": "80"}), ("/tailscale-https", {"do": "off", "name": NAME, "sure": "yes"}),
                           ("/tailscale-leave-confirm", {"how": "down"}), ("/tailscale-leave-confirm", {"how": "funnel", "ticket": "0" * 32}),
                           ("/tailscale-leave-confirm", {"how": "down", "ticket": "XYZ"}), ("/tailscale-leave-cancel", {})):
            status, _, text = self.post(path, dict(form, token=token), cookie)
            self.assertEqual(status, 400, (path, form))
            self.assertIn("That was not a form of these pages", text)
        status, _, _ = self.post("/tailscale-join", None, cookie, raw=("token=%s&hostname=&ssh=1&ssh=1" % token).encode())
        self.assertEqual(status, 400, "twice the same")
        self.assertEqual(self.runs(n), [])

    def test_an_old_page_another_site_or_a_session_that_ended(self):
        b, cookie = self.signed()
        token = self.token(cookie=cookie)
        n = len(b.world.calls)
        self.assertEqual(self.post("/tailscale-join", {"token": "x" * 22, "hostname": ""}, cookie)[0], 403)
        for origin in ("http://evil.example", "null", "https://smartspot.local"):
            self.assertEqual(self.post("/tailscale-join", {"token": token, "hostname": ""}, cookie, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.post("/tailscale-join", {"token": token, "hostname": ""}, cookie, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        b.world.now += portal.SESSION_IDLE + 1
        status, _, text = self.post("/tailscale-join", {"token": token, "hostname": ""}, cookie)
        self.assertEqual(status, 403)
        self.assertIn("You are not signed in", text)
        self.assertEqual(self.runs(n), [])
        status, headers, _ = self.http("GET", tailpage.PAGE, cookie=cookie)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))

    def test_cancel_and_what_it_says(self):
        b, cookie = self.signed()
        token = self.token(cookie=cookie)
        n = len(b.world.calls)
        status, headers, _ = self.post("/tailscale-cancel", {"token": token}, cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        self.assertIn("There was no join under way to call off.", self.follow(cookie)[1])
        self.assertEqual(self.runs(n), [])
        self.post("/tailscale-join", {"token": token, "hostname": ""}, cookie)
        n = len(b.world.calls)
        self.post("/tailscale-cancel", {"token": token}, cookie)
        self.assertEqual(self.runs(n), [["systemctl", "stop", "--no-block", LOGIN]])
        self.assertIn("Called off: nothing is joined, and Tailscale is put back as it was.", self.follow(cookie)[1])

    def test_how_the_last_join_went_is_said(self):
        b, cookie = self.signed()
        self.assertEqual(set(tailpage.LAST), set(tailscale.RESULTS) - {"joined", "unsaid"}, "each way a join can end but joined has its words")
        for how in sorted(tailpage.LAST):
            with self.subTest(how=how):
                tailscale._said(b.env, how)                 # pylint: disable=protected-access
                self.w.now += 3
                card = self.card(self.system(cookie))
                self.assertIn("The last join from this page: " + tailpage.LAST[how], card)
        self.assertIn("settings of its own that a join from this page does not carry over (made on the unit itself, besides its name and "
                      "Tailscale SSH), or they could not be read", tailpage.LAST["settings"])
        self.assertIn("<code>sudo tailscale up</code>", tailpage.LAST["settings"])
        b.world.units["tailscaled.service"] = "active"
        for state, identity in (("NeedsLogin", False), ("Stopped", True)):      # the join, and Join again: neither promises a unit with such a setting that it comes back
            self.ts.update(state=state, identity=identity, logged_out=not identity)
            self.w.now += 3
            card = self.card(self.system(cookie))
            self.assertEqual("<button type=submit>Join again</button>" in card, identity)
            self.assertIn("With " + tailpage.OWN + ", Tailscale wants that told again, and nothing is joined", card.replace("(with ", "With "))

    def test_disconnect_asks_first_and_counts_once(self):
        b, cookie = self.connected()
        token = self.token(cookie=cookie)
        n = len(b.world.calls)
        status, headers, _ = self.post("/tailscale-leave", {"token": token}, cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        _, text = self.follow(cookie)
        self.assertIn("<h2>Disconnect this unit from the tailnet?</h2>", text)
        self.assertIn("The unit stays on its own network, and these pages there, as now.", text)
        self.assertIn("brings it back as it was, private HTTPS too, without a new login, as long as the tailnet keeps it and it has no " + tailpage.OWN, text)
        self.assertEqual(self.runs(n), [], "to ask does nothing")
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", text).group(1)
        yes = {"token": token, "how": "down", "ticket": ticket}
        status, headers, _ = self.post("/tailscale-leave-confirm", yes, cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE), "right behind the click before it: asked once more")
        self.assertIn("that click came right behind the one before it", self.follow(cookie)[1])
        self.assertEqual(self.runs(n), [])
        b.world.now += 2
        status, _, text = self.post("/tailscale-leave-confirm", yes, cookie)
        self.assertEqual(status, 200)
        self.assertIn("<h2>The unit disconnects from the tailnet</h2><p>In 3 seconds.", text)
        self.assertEqual(self.post("/tailscale-leave-confirm", yes, cookie)[2], text, "the same yes again: the same answer")
        leave = [c for c in self.runs(n) if c[0] == "systemd-run"]
        self.assertEqual(len(leave), 1)
        self.assertEqual(leave[0][-1], "tailscale-disconnect")
        self.assertEqual(self.post("/tailscale-leave-cancel", {"token": token, "ticket": ticket}, cookie)[0], 303)
        self.assertIn("leaving", self.follow(cookie)[1])
        self.run_for(4)
        b.world.now += 3
        self.assertIn("<span class='pill '>off</span>", self.follow(cookie)[1])

    def test_the_question_runs_out_and_no_is_no(self):
        b, cookie = self.connected()
        token = self.token(cookie=cookie)
        n = len(b.world.calls)
        self.post("/tailscale-leave", {"token": token}, cookie)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", self.follow(cookie)[1]).group(1)
        b.world.now += tailpage.OPEN + 1
        status, headers, _ = self.http("GET", tailpage.PAGE, cookie=cookie)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertIn(tailpage.RAN_OUT, self.system(cookie))
        self.post("/tailscale-leave-confirm", {"token": token, "how": "logout", "ticket": ticket}, cookie)
        self.assertIn(tailpage.CLOSED, self.system(cookie))
        self.post("/tailscale-leave", {"token": token}, cookie)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", self.follow(cookie)[1]).group(1)
        self.post("/tailscale-leave-cancel", {"token": token, "ticket": ticket}, cookie)
        self.assertIn(tailpage.CALLED_OFF, self.system(cookie))
        b.world.now += 2
        self.post("/tailscale-leave-confirm", {"token": token, "how": "logout", "ticket": ticket}, cookie)
        self.assertEqual(self.runs(n), [], "no yes counted")

    def test_a_question_is_of_the_session_that_asked(self):
        b, cookie = self.connected()
        other = self.sign_in()
        self.post("/tailscale-leave", {"token": self.token(cookie=cookie)}, cookie)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", self.follow(cookie)[1]).group(1)
        b.world.now += 2
        n = len(b.world.calls)
        self.post("/tailscale-leave-confirm", {"token": self.token(cookie=other), "how": "down", "ticket": ticket}, other)
        self.assertIn(tailpage.CLOSED, self.system(other))
        self.assertEqual(self.runs(n), [])

    def test_through_the_owners_https_frontend(self):
        port = test_dash.Dash.front_port(self)
        b, _ = self.connected(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (self.FRONT, port))
        self.ts["serve"] = {"TCP": {"443": {"HTTPS": True}}, "Web": {self.FRONT + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:%d" % port}}}}}
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        there = {"address": "front", "host": self.FRONT}
        form = dict(there, headers=(("Origin", "https://" + self.FRONT),))
        _, headers, _ = self.http("POST", "/login", {"token": self.token(**there), "code": b.c.net.claim}, **form)
        cookie = headers["set-cookie"].split(";")[0]
        card = self.card(self.system(cookie, **there))
        for must in ("You are on this page through the tailnet: after that it is gone here.",
                     "setup.conf on this unit names an HTTPS frontend by hand, with another name (https_frontend_host). That is left as it is."):
            self.assertIn(must, card)
        self.assertNotIn("/tailscale-https", card, "it is not touched from here")
        token = self.token(cookie=cookie, **there)
        self.post("/tailscale-leave", {"token": token}, cookie, **form)
        _, text = self.follow(cookie, **there)
        self.assertIn("You are on this page through the tailnet: it stops answering here a few seconds after a yes.", text)
        self.assertIn("<code>http://smartspot.local/</code>", text)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", text).group(1)
        b.world.now += 2
        status, _, text = self.post("/tailscale-leave-confirm", {"token": token, "how": "logout", "ticket": ticket}, cookie, **form)
        self.assertEqual(status, 200)
        self.assertIn("<h2>The unit leaves the tailnet</h2>", text)
        self.assertIn("This page stops answering here then.", text)

    def test_funnel_and_text_from_tailscale(self):
        _, cookie = self.connected()
        self.ts["serve"] = dict(OURS, AllowFunnel={NAME + ":443": True})
        self.ts["status_extra"] = {"CurrentTailnet": {"Name": "<script>x</script>"}}
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertIn("<p class='msg err'>Tailscale Funnel is on on this unit: what it passes on is on the internet", card)
        self.assertNotIn("name=do value='on'", card)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", card)
        self.assertNotIn("<script>x", card)
        self.ts["serve"] = {"TCP": {"8080": {"HTTPS": True}}, "Web": {NAME + ":8080": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        self.w.now += 3
        card = self.card(self.system(cookie))
        self.assertNotIn("Funnel is on", card)
        self.assertIn("name=do value='on'", card)
        self.assertIn("Tailscale Serve passes something else on elsewhere, which stays as it is.", card)
        for taken in ({"Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}, {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}):
            self.ts["serve"] = taken
            self.w.now += 3
            card = self.card(self.system(cookie))
            self.assertIn("Cannot be switched on now: Tailscale Serve passes something else on at that place, which somebody has set up on the unit. "
                          "That is left as it is.", card)
            self.assertNotIn("/tailscale-https", card, "the place is somebody else's: no button that would take it, or take it off")

    def test_nobody_is_sent_to_a_shell(self):
        """Everything of it can be done from here: no file to edit and no command to type on the unit, in any state."""
        _, cookie = self.connected()
        for how in ({}, {"certs": False}, {"serve": OURS}, {"serve": "{"}, {"online": False}, {"state": "Stopped"}, {"state": "NeedsLogin"},
                    {"state": "NeedsLogin", "identity": False, "logged_out": True}, {"state": "NeedsMachineAuth"}):
            self.joined()
            self.ts.update(dict({"certs": True, "serve": None, "online": True}, **how))
            self.w.now += 3
            card = self.card(self.system(cookie))
            for no in ("setup.conf", "systemctl", "tailscale serve --", "sudo tailscale serve", "tailscale funnel"):
                self.assertNotIn(no, card, how)

    def test_a_place_that_serve_uses_for_something_else_is_left_alone(self):
        port = test_dash.Dash.front_port(self)
        _, cookie = self.connected(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (NAME, port))      # by hand, and the tailnet's own
        for serve, said, on, off in (
                ({"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}},
                 "Cannot be switched on now: Tailscale Serve passes something else on at that place", False, False),
                ({"TCP": {"22": {"TCPForward": "127.0.0.1:22"}}}, "Tailscale Serve passes something else on elsewhere, which stays as it is.", True, False),
                ({"TCP": {"443": {"HTTPS": True}}, "Web": {NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:%d" % port}}}}},
                 "<b>Private HTTPS</b> <span class='pill ok'>on</span>", False, True)):
            self.ts["serve"] = serve
            self.w.now += 3
            n = len(self.w.calls)
            card = self.card(self.system(cookie))
            self.assertIn(said, card)
            self.assertEqual(("name=do value='on'" in card, "name=do value='off'" in card), (on, off), serve)
            self.assertEqual(self.runs(n), [])

    def test_the_setup_network_has_none_of_it(self):
        b = self.start(cable=False)
        self.until(lambda: b.ap_up() and self.reachable("ap"), 60, "the setup network")
        status, _, text = self.http("GET", "/", address="ap")
        self.assertEqual(status, 200)
        self.assertNotIn("Tailscale", text)
        token = self.token(address="ap")
        n = len(b.world.calls)
        for path in ("/tailscale-join", "/tailscale-cancel", "/tailscale-leave", "/tailscale-boot", "/tailscale-https"):
            self.assertEqual(self.http("POST", path, {"token": token, "hostname": ""} if path == "/tailscale-join" else {"token": token},
                                       address="ap")[0], 404, path)
        self.assertEqual(self.runs(n), [])

    def test_to_look_changes_nothing_in_any_state(self):
        b, cookie = self.signed()
        for state in ("off", "login", "connected"):
            if state == "login":
                self.post("/tailscale-join", {"token": self.token(cookie=cookie), "hostname": ""}, cookie)
            if state == "connected":
                self.joined()
            n = len(b.world.calls)
            for _ in range(2):
                self.system(cookie)
                self.follow(cookie)
                self.http("HEAD", tailpage.PAGE, cookie=cookie)
            self.assertEqual(self.runs(n), [], state)

    def test_the_dashboard_says_nothing_of_it(self):
        with open(os.path.join(os.path.dirname(portal.__file__), "dash.py"), encoding="utf-8") as f:
            self.assertNotRegex(f.read(), re.compile("tailscale|tailnet", re.I))


@unittest.skipIf(sandbox(), SKIP + sandbox())
class Private(Signed):
    def ready(self, conf="", **how):
        """A unit on its tailnet, joined and nothing more, and the port of its loopback that private HTTPS uses."""
        self.port = test_dash.Dash.front_port(self)
        b, cookie = self.connected(conf="https_frontend_port = %d\n%s" % (self.port, conf))
        self.ts.update(how)
        self.unit.port = lambda address, real=self.unit.port: self.port if address == "front" else real(address)
        self.there = {"address": "front", "host": NAME}
        self.cert = True
        return b, cookie

    def look(self, cookie, **kw):
        self.w.now += 3
        return self.card(self.follow(cookie, **kw)[1])

    def press(self, do, cookie, **kw):
        """One of the two buttons, on the page as it is now."""
        form = {"token": self.token(cookie=cookie), "do": do, "name": NAME}
        form.update(kw)
        return self.post("/tailscale-https", form, cookie)

    def helper(self, do):
        """What the controller had started, with the real pages and the real controller; only the certificate is played. What it ended with."""
        self.assertEqual(self.w.units.pop(tailscale.HTTPS_ON if do == "on" else tailscale.HTTPS_OFF + ".timer"), "active")
        self.w.timers = [t for t in self.w.timers if t[1] != tailscale.HTTPS_OFF]
        tick, env = iter(range(100000)), self.b.env
        try:
            if do == "on":
                tailhttps.on(env, lambda req: portal.ask(env, req, 10), arrives=lambda name, address: self.cert,
                             sleep=lambda s: self.unit.sync(), clock=lambda: next(tick))
            else:
                tailhttps.off(env, lambda req: portal.ask(env, req, 10))
        except Refused as e:
            return str(e)
        finally:
            self.w.now += 3
            self.unit.sync()
        return ""

    def on(self, cookie):
        self.press("on", cookie)
        self.assertEqual(self.helper("on"), "")

    def sign_in_there(self):
        form = dict(self.there, headers=(("Origin", "https://" + NAME),))
        _, headers, _ = self.http("POST", "/login", {"token": self.token(**self.there), "code": self.b.c.net.claim}, **form)
        self.assertIn("; Secure", headers["set-cookie"])
        return headers["set-cookie"].split(";")[0], form

    def test_from_the_button_to_the_page(self):
        b, cookie = self.ready()
        before = b.read(LAN_CONF)
        card = self.look(cookie)
        for must in ("<b>Private HTTPS</b> <span class='pill '>off</span>", "<code>https://%s/</code>" % NAME, "The setup code is asked there as it is here",
                     "the Monitor is shown without it", "access rules", "puts this name in a public list", "never on the internet",
                     "<input type=hidden name=name value='%s'>" % NAME, "<button type=submit>Switch private HTTPS on</button>"):
            self.assertIn(must, card)
        self.assertNotIn("name=do value='off'", card)
        self.assertFalse(self.reachable("front") and self.unit.lan.front, "to join did not open them to the tailnet")
        n = len(self.w.calls)
        status, headers, _ = self.press("on", cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        self.assertEqual([c[-2:] for c in self.runs(n)], [["tailscale-https", "on"]])
        headers, text = self.follow(cookie)
        self.assertIn("<span class='pill warn'>being switched on</span>", text)
        self.assertIn("<meta http-equiv=refresh content=3>", text)
        self.assertNotIn("/tailscale-https", text, "once is enough")
        self.assertIn("<a href='%s'>Follow it here</a>" % tailpage.PAGE, self.card(self.system(cookie)))
        n = len(self.w.calls)
        self.assertEqual(self.helper("on"), "")
        self.assertEqual(self.runs(n), [SERVE_ON[:-1] + ["http://127.0.0.1:%d" % self.port]])
        self.assertEqual(b.read(LAN_CONF), before + "front=%d %s\n" % (self.port, NAME))
        card = self.look(cookie)
        for must in ("<b>Private HTTPS</b> <span class='pill ok'>on</span>", "<a href='https://%s/' target=_blank rel='noopener noreferrer'>https://%s/</a>" % (NAME, NAME),
                     "<button type=submit class=quiet>Switch private HTTPS off</button>"):
            self.assertIn(must, card)
        for no in ("name=do value='on'", "certificate had not come", "name=sure"):
            self.assertNotIn(no, card)
        # and there they are, for that name and for no other, with the setup code
        self.assertEqual(self.http("GET", "/", **self.there)[0], 302)
        for host in ("smartspot.local", "other.tail0000.ts.net", "evil.example", NAME + ":8443"):
            self.assertEqual(self.http("GET", "/setup/", address="front", host=host)[0], 421, host)
        status, _, text = self.http("GET", "/setup/", **self.there)
        self.assertEqual((status, "Tailscale" in text, "name=code" in text), (200, False, True), "only the question for the setup code")
        there, form = self.sign_in_there()
        card = self.card(self.system(there, **self.there))
        self.assertIn("that is how you are on this page now", card)
        status, _, text = self.http("POST", "/dashboard/radio", {"token": self.token(cookie=there, **self.there), "op": "parrot", "data": '{"on": true}'},
                                    cookie=there, **form)
        self.assertEqual((status, json.loads(text)["error"]), (403, portal.PARROT_HERE), "what keys the transmitter stays with the local network")
        self.assertEqual(self.http("GET", "/setup/", cookie=cookie)[0], 200, "and the unit's own network has its pages as before")

    def test_the_certificate_comes_later(self):
        _, cookie = self.ready()
        self.cert = False
        self.on(cookie)
        card = self.look(cookie)
        self.assertIn("<span class='pill ok'>on</span>", card)
        self.assertIn("Its certificate had not come when it was switched on", card)
        self.cert = True
        self.press("off", cookie)
        self.helper("off")
        self.on(cookie)
        self.assertNotIn("certificate had not come", self.look(cookie))
        # while it is being made: on, and still under way
        self.w.units[tailscale.HTTPS_ON] = "active"
        card = self.look(cookie)
        self.assertIn("<span class='pill warn'>being switched on</span>", card)
        self.assertIn("Its certificate is being made", card)

    def test_another_program_has_that_port(self):
        b, cookie = self.ready()
        before = b.read(LAN_CONF)

        class Anything(http.server.BaseHTTPRequestHandler):
            server_version, sys_version = "smartspot-setup", ""         # it even says that it is ours; but it answers for every name

            def do_GET(self):                                           # pylint: disable=invalid-name
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):                                  # pylint: disable=arguments-differ
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Anything)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        n = len(self.w.calls)
        self.press("on", cookie)
        self.assertEqual(self.helper("on"), tailhttps.NOT_ON + tailhttps.SAID["pages"])
        self.assertEqual([c for c in self.runs(n) if c[0] != "systemd-run"], [], "Tailscale was told nothing")
        self.assertEqual(b.read(LAN_CONF), before)
        card = self.look(cookie)
        self.assertIn("<p class='msg err'>It was not switched on the last time: the pages of this unit did not answer for that name.", card)
        self.assertIn("name=do value='on'", card, "it can be tried again")

    def test_off_on_the_units_own_network(self):
        b, cookie = self.ready()
        before = b.read(LAN_CONF)
        self.on(cookie)
        there, _ = self.sign_in_there()
        n = len(self.w.calls)
        status, headers, _ = self.press("off", cookie)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        self.assertEqual([c[-2:] for c in self.runs(n)], [["tailscale-https", "off"]])
        self.assertIn("<span class='pill warn'>being switched off</span>", self.follow(cookie)[1])
        self.assertEqual(self.http("GET", "/setup/", cookie=there, **self.there)[0], 200, "not yet")
        self.assertEqual(self.helper("off"), "")
        self.assertEqual(b.read(LAN_CONF), before)
        self.assertIsNone(self.unit.lan.front, "nothing listens there any more")
        card = self.look(cookie)
        self.assertIn("<span class='pill '>off</span>", card)
        self.assertIn("name=do value='on'", card)

    def test_off_through_itself_says_so_first(self):
        """Who is on the page through it would lock themselves out with one click."""
        _, cookie = self.ready()
        self.on(cookie)
        there, form = self.sign_in_there()
        card = self.card(self.system(there, **self.there))
        self.assertIn("<input type=checkbox name=sure value=1 required>", card)
        token, n = self.token(cookie=there, **self.there), len(self.w.calls)
        status, headers, _ = self.post("/tailscale-https", {"token": token, "do": "off", "name": NAME}, there, **form)
        self.assertEqual((status, headers["location"]), (303, tailpage.PAGE))
        self.assertIn(tailpage.SURE, self.follow(there, **self.there)[1])
        self.assertEqual(self.runs(n), [])
        status, _, text = self.post("/tailscale-https", {"token": token, "do": "off", "name": NAME, "sure": "1"}, there, **form)
        self.assertEqual(status, 200, "no page to go on to: that would not be there any more")
        for must in ("<h2>Private HTTPS goes off</h2><p>In 3 seconds.", "This page stops answering here then.", "<code>http://smartspot.local/setup/</code>"):
            self.assertIn(must, text)
        self.assertEqual([c[-2:] for c in self.runs(n)], [["tailscale-https", "off"]])
        self.assertEqual(self.helper("off"), "")

    def test_what_comes_through_a_funnel_is_refused(self):
        """Nothing here switches Funnel on. Somebody may, on the unit; then Tailscale says of each request that it came that way."""
        _, cookie = self.ready()
        self.on(cookie)
        there, form = self.sign_in_there()
        from_outside = (("Tailscale-Funnel-Request", "?1"),)
        for path in ("/", "/setup/", tailpage.PAGE, "/dashboard/", "/dashboard/ws"):
            for who in (None, there):
                self.assertEqual(self.http("GET", path, cookie=who, headers=from_outside, **self.there)[0], 421, path)
        token = self.token(cookie=there, **self.there)
        for path in ("/login", "/tailscale-https", "/logout"):
            self.assertEqual(self.http("POST", path, {"token": token, "code": self.b.c.net.claim}, cookie=there, address="front", host=NAME,
                                       headers=form["headers"] + from_outside)[0], 403, path)

    def test_why_it_cannot_be_switched_on(self):
        _, cookie = self.ready()
        for why, how, words in (("certs", {"certs": False}, "gives out no HTTPS certificates"), ("unknown", {"serve": "{"}, "does not say now what its Serve passes on"),
                                ("name", {"status_extra": {"Self": {"DNSName": "", "Online": True}}}, "gives no full name")):
            self.ts.update(dict({"certs": True, "serve": None, "status_extra": None}, **how))
            card = self.look(cookie)
            self.assertIn(words, card)
            self.assertIn("Cannot be switched on", card)
            self.assertNotIn("/tailscale-https", card)
            n = len(self.w.calls)
            self.press("on", cookie)
            self.assertEqual(self.runs(n), [], why)
            if why != "name":
                self.assertIn("<div class='msg err'>%s</div>" % portal.esc(tailhttps.SAID[why][0].upper() + tailhttps.SAID[why][1:]), self.follow(cookie)[1])
        # on, and then the admin takes the certificates away: not said to be on, and it can be switched off
        self.ts.update(certs=True, serve=None, status_extra=None)
        self.w.now += 3
        self.on(cookie)
        self.ts["certs"] = False
        card = self.look(cookie)
        self.assertNotIn("<span class='pill ok'>on</span>", card)
        self.assertIn("gives out no HTTPS certificates", card)
        self.assertIn("name=do value='off'", card)

    def test_the_unit_has_another_name_by_now(self):
        _, cookie = self.ready()
        self.on(cookie)
        self.ts["name"] = "renamed.tail0000.ts.net"
        card = self.look(cookie)
        self.assertIn("This unit was <code>%s</code> on the tailnet when it was switched on, and is <code>renamed.tail0000.ts.net</code> now" % NAME, card)
        self.assertIn("<button type=submit>Switch it on for the new name</button>", card)
        n = len(self.w.calls)
        self.press("on", cookie)                                # on a page from before the change
        self.assertIn("This unit has another name on the tailnet than that page said", self.follow(cookie)[1])
        self.assertEqual(self.runs(n), [])
        self.press("on", cookie, name="renamed.tail0000.ts.net")
        self.assertEqual(self.helper("on"), "")
        self.assertIn("<a href='https://renamed.tail0000.ts.net/'", self.look(cookie))
        self.assertEqual(self.http("GET", "/setup/", address="front", host="renamed.tail0000.ts.net")[0], 200)
        self.assertEqual(self.http("GET", "/setup/", address="front", host=NAME)[0], 421, "the old name is nobody's")

    def test_serve_was_changed_on_the_unit(self):
        _, cookie = self.ready()
        self.on(cookie)
        self.ts["serve"] = None                                 # `tailscale serve reset`, by somebody on the unit
        card = self.look(cookie)
        self.assertIn("Switched on, but Tailscale Serve does not pass these pages on", card)
        self.assertNotIn("<span class='pill ok'>on</span>", card)
        self.assertEqual(("name=do value='on'" in card, "name=do value='off'" in card), (True, True))

    def test_off_when_tailscale_could_not_be_told(self):
        _, cookie = self.ready()
        self.on(cookie)
        self.press("off", cookie)
        self.ts["serve_fails"] = (124, "", "tailscale: no answer in 20 s")
        self.assertIn(tailhttps.SAID["stuck"], self.helper("off"))
        self.assertIsNone(self.unit.lan.front, "they do not answer there any more, whatever Serve does")
        card = self.look(cookie)
        self.assertIn("These pages do not answer there. Tailscale Serve still has the way to them, which leads to nobody.", card)
        self.assertIn("<button type=submit class=quiet>Take it off Tailscale Serve</button>", card)
        self.ts["serve_fails"] = None
        self.press("off", cookie)
        self.assertEqual(self.helper("off"), "")
        self.assertIsNone(self.ts["serve"])

    def test_no_contact_and_off_the_tailnet(self):
        _, cookie = self.ready()
        self.on(cookie)
        self.ts["online"] = False
        card = self.look(cookie)
        self.assertIn("At <code>https://%s/</code> again as soon as the unit has contact with its tailnet." % NAME, card)
        self.assertNotIn("<span class='pill ok'>on</span>", card)
        self.ts.update(online=True, state="Stopped")
        self.assertIn("Private HTTPS stays switched on: these pages are at <code>https://%s/</code> again once the unit is back on its tailnet." % NAME,
                      self.look(cookie))
        self.ts["state"] = "Running"
        self.assertIn("<span class='pill ok'>on</span>", self.look(cookie))

    def test_to_leave_forgets_it(self):
        b, cookie = self.ready()
        self.on(cookie)
        from smartspot_setup import cli                         # pylint: disable=import-outside-toplevel
        with open(os.devnull, "w", encoding="utf-8") as quiet:
            real, sys.stdout = sys.stdout, quiet
            try:
                cli.inner(b.env, "tailscale-down", [], b"")     # what LEAVE_UNIT runs, with the real controller to ask
            finally:
                sys.stdout = real
        self.unit.sync()
        self.assertNotIn("front=", b.read(LAN_CONF))
        self.assertIsNone(self.unit.lan.front)
        self.assertFalse(os.path.exists(b.env.p(tailhttps.RESULT)))

    def test_the_certificate_has_to_be_trusted_and_for_that_name(self):
        """arrives(): what the first visit is for. A real TLS server here, with certificates made for this run."""
        def server(names, says="smartspot-setup", status=200):
            class One(http.server.BaseHTTPRequestHandler):
                server_version, sys_version = says, ""

                def do_GET(self):                                       # pylint: disable=invalid-name
                    asked.append((self.path, self.headers["Host"]))
                    self.send_response(status)
                    self.end_headers()

                def log_message(self, *a):                              # pylint: disable=arguments-differ
                    pass
            cert = test_lookup.certificate(tmpdir(self), names)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), One)
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            return srv.server_address[1], ssl.create_default_context(cafile=cert[0])

        asked = []
        port, trust = server("DNS:" + NAME)
        self.assertTrue(tailhttps.arrives(NAME, "127.0.0.1", port, 5, trust))
        self.assertEqual(asked, [("/setup/", NAME)])
        self.assertFalse(tailhttps.arrives(NAME, "127.0.0.1", port, 5), "nobody this unit trusts has made that one")
        self.assertFalse(tailhttps.arrives("other.tail0000.ts.net", "127.0.0.1", port, 5, trust), "another name")
        self.assertEqual(len(asked), 1)
        for how in ({"says": "somebody-else"}, {"status": 502}):
            port, trust = server("DNS:" + NAME, **how)
            self.assertFalse(tailhttps.arrives(NAME, "127.0.0.1", port, 5, trust), how)
        self.assertFalse(tailhttps.arrives(NAME, "127.0.0.1", test_dash.Dash.front_port(self), 5, trust), "nobody is there")


if __name__ == "__main__":
    unittest.main(verbosity=2)
