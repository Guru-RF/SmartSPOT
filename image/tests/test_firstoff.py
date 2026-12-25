#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Shut down… before anybody has signed in: on the sign-in page of the unit's own network and on the page of the setup
network, so that a unit that is being set up is never switched off by taking its power away.

It is behind this unit's setup code, as everything else that changes something; then comes the question of the System
page (powerpage.py), with its minute, its double click and its no; and it is Shut down alone. Reboot and Halt, and the
Power section of who is signed in, are what they were (test_power.py). Not through the owner's HTTPS frontend: that is
not the unit's own network.

  Grant    the controller: the setup code gives a grant for one Shut down, once and for a while, and the setup network's
           pages get it too; nothing else does.
  Lan      the sign-in page over HTTP, as a browser asks it; and what the HTTPS frontend does not have.
  Setup    the page of the setup network.

A card as the image made it, that nobody has set up yet (factory.py): its setup code is only on the SD card, which is not to come
out of a unit that runs. There Shut down… asks for no code: the question, its yes and its no, and nothing else.

  FirstGrant     the controller: a grant without a code, for one Shut down, as long as nobody has set the unit up and nothing
                 was changed since; never for anything else, never on a card that is not as the image made it, and closed for good.
  FreshLan       the sign-in page on a cable, and the setup network's page (FreshSetup), as a browser follows them; what a
  FreshSetup     request that was passed on gets, and what happens when the unit is set up while the question is open.
  FreshFront     the HTTPS frontend never has it, whatever the controller says.
  FreshSystem    signed in on such a card: the Power section is what it was.
  AccessFile     SMARTSPOT-ACCESS.txt: written at the first start, and the unit goes on running; writing it switches nothing
                 off, on a cable, on the setup network or after the unit was set up; and it says how the unit is shut down first.

These cards are written here as customize.sh writes them (FACTORY, FACTORY_TEXT): the tests do not read that from the code.

NOTHING HERE CAN SWITCH ANYTHING OFF: what would be systemctl poweroff goes to the stand-in of test_power.py, which writes the
words down. Every code and address is made up.
"""
import contextlib
import io
import os
import re
import socket
import sys
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import support                                                     # noqa: E402  pylint: disable=wrong-import-position
import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
import test_power                                                  # noqa: E402  pylint: disable=wrong-import-position
from support import sandbox                                        # noqa: E402  pylint: disable=wrong-import-position
from test_power import ARGV, FRONT, number                         # noqa: E402  pylint: disable=wrong-import-position
from test_units import ed25519                                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import daemon, factory, portal, power, powerpage, provision      # noqa: E402  pylint: disable=wrong-import-position

HEX = re.compile(r"[0-9a-f]{32}")
OFF = "/setup/off"

# A card as the image made it (image/customize.sh writes this note, and nothing else does): written out here, not read from the code.
FACTORY = "/etc/smartspot-setup/factory-new"
FACTORY_TEXT = ("As the image made it: nobody has set up this unit yet, so Shut down... before signing in needs no setup code. "
                "The setup service takes this note away for good once it is set up.\n")


def factory_new(root):
    """The note of a card that nobody has set up yet, root's (here: the test's own user's), 0644, as customize.sh writes it."""
    with open(root + FACTORY, "w", encoding="ascii") as f:
        f.write(FACTORY_TEXT)
    os.chmod(root + FACTORY, 0o644)


@contextlib.contextmanager
def fresh_cards():
    """Every card made while this is on is as the image made it: the note is there before the controller first starts."""
    real = support.make_root

    def card(root, *a, **kw):
        real(root, *a, **kw)
        factory_new(root)
    with mock.patch.object(support, "make_root", card):
        yield


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Grant(unittest.TestCase):
    """The controller's half."""

    def setUp(self):
        self.b = test_power.unit(self)

    def on_the_setup_network(self, hotspot=True):
        b = self.b = test_power.unit(self, hotspot=hotspot)
        b.world.cable = False
        b.until(b.ap_up, 400, "the setup network")
        self.assertEqual(b.c.net.lan, [])
        self.assertEqual(b.c.net.front()["host"], "")
        b.world.calls.clear()
        return b

    def grant(self, code=None, **more):
        ans = self.b.ask(dict({"op": "off-grant", "code": self.b.c.net.claim if code is None else code}, **more))
        return ans

    def off(self, grant, do="shutdown", num=None, **more):
        self.n = getattr(self, "n", 0) + 1
        return self.b.ask(dict({"op": "power", "do": do, "id": num or number(1000 + self.n), "grant": grant}, **more))

    def nothing(self):
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])
        self.assertFalse(self.hot.closed(), "the channel stays closed")

    # ---- the code

    def test_the_setup_code_gives_a_grant_and_nothing_else_does(self):
        for code in ("", "x", "0" * 20, self.b.c.net.claim + "x", self.b.c.net.claim[:-1]):
            with self.subTest(code=code):
                ans = self.grant(code)
                self.assertEqual(ans, {"ok": False, "error": "That is not the setup code of this unit"})
        ans = self.grant()
        self.assertEqual(sorted(ans), ["grant", "ok"])
        self.assertIs(ans["ok"], True)
        self.assertRegex(ans["grant"], HEX)
        self.assertNotEqual(ans["grant"], self.grant()["grant"], "the same grant twice")
        for bad in ({"code": 5}, {"code": None}, {"code": "x" * 129}, {"code": self.b.c.net.claim, "do": "shutdown"},
                    {"code": self.b.c.net.claim, "grant": "0" * 32}):
            with self.subTest(bad=bad):
                ans = self.b.ask(dict({"op": "off-grant"}, **bad))
                self.assertIs(ans["ok"], False)
                self.assertNotIn("grant", ans)
        self.nothing()
        self.assertEqual(self.hot.seen, [], "a grant closes no channel")

    def test_codes_are_compared_no_more_often_than_for_signing_in(self):
        for _ in range(daemon.CHECKS[0]):
            self.grant("not the code at all")
        ans = self.grant()
        self.assertEqual((ans["ok"], ans.get("wait")), (False, True))
        self.assertNotIn("grant", ans)
        self.b.run(int(daemon.CHECKS[1]) + 1)
        self.assertIs(self.grant()["ok"], True)

    # ---- the grant

    def test_on_the_setup_network_shut_down_with_a_grant(self):
        b = self.on_the_setup_network()
        self.assertEqual(self.b.ask({"op": "power", "do": "shutdown", "id": number(1)})["error"], "Bad request", "as before: no grant, no power")
        ans = self.off(self.grant()["grant"])
        self.assertEqual(ans, {"ok": True})
        self.assertEqual(self.systemd.calls, [], "before anybody was told")
        self.assertTrue(self.hot.closed(), "the channel is closed first")
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        last = test_power.said(b)
        self.assertEqual((last["do"], last["state"]), ("shutdown", "asked"))
        self.assertTrue([x for x in b.logs if "shutdown, confirmed with the setup code" in x], b.logs)

    def test_on_the_units_own_network_too(self):
        self.assertEqual(self.off(self.grant()["grant"]), {"ok": True})
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_only_shut_down(self):
        self.on_the_setup_network()
        g = self.grant()["grant"]
        for do in ("reboot", "halt", "poweroff", "SHUTDOWN", 5, None):
            with self.subTest(do=do):
                self.assertEqual(self.off(g, do=do), {"ok": False, "error": "Bad request"})
        for more in ({"also": 1}, {"code": self.b.c.net.claim}):
            self.assertEqual(self.off(g, **more), {"ok": False, "error": "Bad request"})
        self.assertEqual(self.off(5), {"ok": False, "error": "Bad request"})
        self.nothing()
        self.assertEqual(self.off(g), {"ok": True}, "none of that used the grant up")
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_grant_counts_once(self):
        self.on_the_setup_network()
        g = self.grant()["grant"]
        self.assertEqual(self.off(g), {"ok": True})
        self.b.c.power.done(False)                      # who asked could not tell the browser: nothing is done
        self.assertEqual(self.systemd.calls, [])
        ans = self.off(g)
        self.assertEqual(ans, {"ok": False, "error": power.AGAIN})
        self.nothing()

    def test_a_grant_that_is_made_up_or_old(self):
        self.on_the_setup_network()
        self.assertEqual(self.off("0" * 32), {"ok": False, "error": power.AGAIN})
        self.assertEqual(self.off("not hex at all"), {"ok": False, "error": "Bad request"})
        g = self.grant()["grant"]
        self.b.world.now += power.GRANT + 1
        self.assertEqual(self.off(g), {"ok": False, "error": power.AGAIN})
        self.nothing()

    def test_only_the_last_few_count(self):
        self.on_the_setup_network()
        first = [self.grant()["grant"] for _ in range(power.GRANTS + 2)]
        self.assertEqual(self.off(first[0]), {"ok": False, "error": power.AGAIN}, "the oldest made room")
        self.assertEqual(self.off(first[-1]), {"ok": True})
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_while_somebody_talks_nothing_is_done(self):
        self.on_the_setup_network()
        self.hot.busy = "receiving"
        ans = self.off(self.grant()["grant"])
        self.assertEqual(ans, {"ok": False, "error": power.NOT_DONE % power.IN_USE["receiving"]})
        self.nothing()

    def test_a_unit_whose_hotspot_program_never_started(self):
        """A fresh unit: no callsign, so the hotspot program was never started (ExecCondition). There is nobody to cut off."""
        b = self.on_the_setup_network(hotspot=False)
        self.assertEqual(self.off(self.grant()["grant"]), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_command_that_fails_is_said(self):
        b = self.on_the_setup_network()
        self.systemd.says = (1, "", "Failed to power off: access denied")
        self.assertEqual(self.off(self.grant()["grant"]), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        last = test_power.said(b)
        self.assertEqual(last["state"], "failed")
        self.assertIn("access denied", last["why"])
        self.assertFalse(self.hot.closed(), "the hotspot goes on")

    def test_nothing_of_it_in_the_log(self):
        self.on_the_setup_network()
        g = self.grant()["grant"]
        self.grant("a wrong code of somebody's")
        self.off(g)
        self.b.c.power.done(True)
        for line in self.b.logs:
            for secret in (g, self.b.c.net.claim, "a wrong code"):
                self.assertNotIn(secret, line)


class Browse:
    """What a browser does on the pages before signing in, on either network: the helpers, and no test."""
    AT = test_lan.ETH

    def home(self):
        return "/" if self.AT == "ap" else "/setup/"

    def later(self, seconds):
        self.b.world.now += seconds

    def get(self, path=OFF, **kw):
        kw.setdefault("address", self.AT)
        return self.http("GET", path, **kw)

    def post(self, path, form, **kw):
        kw.setdefault("address", self.AT)
        return self.http("POST", path, form, **kw)

    def landing_token(self, **kw):
        status, _, text = self.get(**kw)
        self.assertEqual(status, 200, text)
        return re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)

    def give(self, code=None, **kw):
        token = self.landing_token()
        return self.post("/off", {"code": self.b.c.net.claim if code is None else code, "token": token}, **kw)

    def entered(self, **kw):
        """The setup code given for Shut down: the cookie that goes with it."""
        status, headers, _ = self.give(**kw)
        self.assertEqual((status, headers.get("location")), (303, OFF))
        cookie = headers.get("set-cookie", "")
        self.assertRegex(cookie, r"^smartspot_off=[A-Za-z0-9_-]{30,}; Path=/; HttpOnly; SameSite=Strict$")
        return cookie.split(";")[0]

    def question(self, cookie, **kw):
        status, headers, text = self.get(cookie=cookie, **kw)
        self.assertEqual(status, 200, text)
        self.assertEqual(headers["content-security-policy"], test_power.STRICT)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", text).group(1)
        token = re.search(r"action=/off-confirm><input type=hidden name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)
        return text, ticket, token

    def confirm(self, cookie, ticket, token, wait=2, **kw):
        self.later(wait)
        return self.post("/off-confirm", {"do": "shutdown", "ticket": ticket, "token": token}, cookie=cookie, **kw)

    def told(self, **kw):
        _, _, text = self.get(**kw)
        m = re.search(r"<div class='msg( err)?'>(.*?)</div>", text)
        return (bool(m.group(1)), m.group(2)) if m else None

    def wait_for(self, n, seconds=5):
        end = time.monotonic() + seconds
        while len(self.systemd.calls) < n and time.monotonic() < end:
            time.sleep(0.02)
        return self.systemd.calls

    def nothing(self, why=""):
        time.sleep(powerpage.ARRIVE + 0.3)
        self.assertEqual(self.systemd.calls, [], why)
        self.assertFalse(self.hot.closed(), why)


class Off(Browse):
    """What a browser does with Shut down… before signing in, on either network."""

    # ---- the tests both networks have

    def test_to_look_does_nothing(self):
        for _ in range(3):
            status, headers, text = self.get()
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-security-policy"], test_power.STRICT)
            forms = re.findall(r"<form method=post action=(/[a-z-]+)>(.*?)</form>", text, re.S)
            self.assertEqual([p for p, _ in forms], ["/off"])
            self.assertIn("<input type=password id=code name=code", forms[0][1])
            self.assertNotIn("ticket", text)
            self.assertNotIn("set-cookie", headers)
            self.assertNotIn("<script", text.lower())
            plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
            self.assertIn("setup code", plain)
        for path in ("/off", "/off-confirm", "/off-cancel", OFF + "?code=" + self.b.c.net.claim):
            self.get(path)
        self.nothing()
        self.assertEqual(self.hot.seen, [])

    def test_a_wrong_code_is_said_and_nothing_else(self):
        status, headers, _ = self.give("not the code of this unit")
        self.assertEqual((status, headers.get("location")), (303, OFF))
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.told(), (True, "That is not the setup code of this unit"))
        self.nothing()

    def test_too_many_codes_from_one_address(self):
        for _ in range(portal.TRIES[0]):
            self.give("not it")
        status, headers, _ = self.give()
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertIn("Too many tries", self.told()[1])
        self.nothing()

    def test_the_code_leads_to_the_question_and_to_nothing_else(self):
        cookie = self.entered()
        text, ticket, token = self.question(cookie)
        self.assertIn("<h2>Shut down this unit?</h2>", text)
        forms = re.findall(r"<form method=post action=(/[a-z-]+)>(.*?)</form>", text, re.S)
        self.assertEqual([p for p, _ in forms], ["/off-confirm", "/off-cancel"])
        self.assertIn("name=do value=shutdown>", forms[0][1])
        self.assertIn("http-equiv=refresh", text)
        self.assertNotIn("autofocus", text)
        self.assertEqual(self.question(cookie)[1], ticket, "reading it again makes another question of it")
        # it is no session of somebody who signed in
        if self.AT != "ap":
            self.assertIn("<h2>Sign in</h2>", self.get("/setup/", cookie=cookie)[2])
            for path, form in (("/callsign", {"callsign": "ON0TST"}), ("/power", {"do": "shutdown"}), ("/setup-code", {"code": "x" * 12}),
                               ("/power-confirm", {"do": "shutdown", "ticket": ticket})):
                self.assertEqual(self.post(path, dict(form, token=token), cookie=cookie)[0], 403, path)
            self.assertNotEqual(self.get("/dashboard/links", cookie=cookie)[0], 200)
        self.nothing()

    def test_yes_shuts_it_down_once(self):
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        status, headers, text = self.confirm(cookie, ticket, token)
        self.assertEqual(status, 200, text)
        self.assertNotIn("location", headers)
        self.assertIn("<h2>The unit shuts down</h2>", text)
        self.assertNotIn("<form", text)
        self.assertNotIn("http-equiv=refresh", text)
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
        self.assertIn("half a minute", plain)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])
        self.assertTrue(self.hot.closed())
        for _ in range(3):                              # reload, back and send, a second tab: the same answer, and nothing more
            status, _, again = self.post("/off-confirm", {"do": "shutdown", "ticket": ticket, "token": token}, cookie=cookie)
            self.assertEqual((status, again), (200, text))
        self.run_for(10)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        self.assertEqual((test_power.said(self.b)["do"], test_power.said(self.b)["state"]), ("shutdown", "asked"))

    def test_a_yes_that_comes_too_fast_is_asked_again(self):
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        status, headers, _ = self.confirm(cookie, ticket, token, wait=0)
        self.assertEqual((status, headers.get("location")), (303, OFF))
        text = self.question(cookie)[0]
        self.assertIn("asked once more", text)
        self.nothing()
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_the_question_runs_out(self):
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        self.later(powerpage.OPEN + 1)
        status, headers, _ = self.post("/off-confirm", {"do": "shutdown", "ticket": ticket, "token": token}, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIn("not open any more", self.told(cookie=cookie)[1])
        self.assertNotIn("ticket", self.get(cookie=cookie)[2], "the question is gone")
        self.nothing()

    def test_no(self):
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        self.later(2)
        status, headers, _ = self.post("/off-cancel", {"ticket": ticket, "token": token}, cookie=cookie)
        self.assertEqual((status, headers.get("location")), (303, self.home()))
        self.assertEqual(self.told(cookie=cookie), (False, powerpage.CALLED_OFF))
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 403, "that grant is gone")
        self.nothing()

    def test_while_somebody_talks(self):
        self.hot.busy = "receiving"
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        status, _, _ = self.confirm(cookie, ticket, token)
        self.assertEqual(status, 303)
        self.assertEqual(self.told(cookie=cookie), (True, power.NOT_DONE % power.IN_USE["receiving"]))
        self.nothing()

    def test_forms_that_are_not_exactly_these(self):
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        self.later(2)
        good = {"do": "shutdown", "ticket": ticket, "token": token}
        for form in (dict(good, do="reboot"), dict(good, do="halt"), dict(good, extra="1"), {"do": "shutdown", "ticket": ticket},
                     dict(good, ticket="x" * 32)):
            with self.subTest(form=sorted(form)):
                self.assertEqual(self.post("/off-confirm", form, cookie=cookie)[0], 400)
        self.assertEqual(self.post("/off-confirm", dict(good, token="t" * 24), cookie=cookie)[0], 403)
        self.assertEqual(self.post("/off-confirm", dict(good, ticket="0" * 32), cookie=cookie)[0], 303)
        self.assertEqual(self.post("/off-confirm", good)[0], 403, "without the cookie")
        self.assertEqual(self.post("/off-confirm", good, cookie="smartspot_off=" + "A" * 32)[0], 403, "another cookie")
        self.assertEqual(self.post("/off-confirm", good, cookie=cookie, headers=(("Origin", "http://evil.example"),))[0], 403)
        self.assertEqual(self.post("/off-confirm", good, cookie=cookie, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.post("/off", {"code": self.b.c.net.claim, "token": "t" * 24})[0], 403)
        self.assertEqual(self.post("/off", {"code": self.b.c.net.claim, "token": self.landing_token(), "do": "shutdown"})[0], 400)
        self.nothing()
        self.assertEqual(self.post("/off-confirm", good, cookie=cookie)[0], 200, "this test is about a question that was open all the time")
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_the_controller_does_not_answer(self):
        self._stop_controller()
        status, headers, _ = self.give()
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertIn("did not answer", self.told()[1])
        self.assertEqual(self.systemd.calls, [])

    def test_nothing_of_it_is_written_down(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            self.give("a wrong code of mine")
            cookie = self.entered()
            _, ticket, token = self.question(cookie)
            self.confirm(cookie, ticket, token)
            self.wait_for(1)
        self.assertEqual(err.getvalue(), "")
        for line in self.b.logs + self.unit.logs:
            for secret in (ticket, token, cookie.split("=")[1], self.b.c.net.claim, "a wrong code"):
                self.assertNotIn(secret, line)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Lan(Off, test_lan.Pages):
    """The sign-in page on the unit's own network."""

    def start(self, cable=True, wifi=None, callsign="N0CALL", conf="", hotspot=True):
        b = super().start(cable, wifi, callsign, conf)
        test_power.boot(b, 1)
        test_power.ready(self, b, hotspot)
        return b

    def setUp(self):
        self.online_on_the_cable()
        self.run_for(30)

    def test_the_sign_in_page_has_it(self):
        status, _, text = self.get("/setup/")
        self.assertEqual(status, 200)
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertEqual(text.count("href='%s'" % OFF), 1)
        at = text.index("href='%s'" % OFF)
        self.assertLess(text.index("<h2>Sign in</h2>"), at)
        self.assertIn("Shut down…", text[at:at + 200])
        self.assertNotIn("action=/power", text)
        self.assertNotIn("action=/off", text, "the way there is a link: nothing is sent from this page")
        for word in ("Reboot", "Halt"):
            self.assertNotIn(word, text)
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
        self.assertNotIn("switch the unit off, put the card", plain, "never: take the power away")
        self.assertIn("never while it runs", plain)
        self.nothing()

    def test_the_hotspot_program_need_not_be_there(self):
        self._close()
        self.responses = []
        b = self.start(callsign="N0CALL", hotspot=False)
        self.until(lambda: b.state == "online" and self.reachable(test_lan.ETH), 30, "the pages on the cable")
        self.run_for(30)
        self.assertNotEqual(self.b.c.hotspot(), "active")
        cookie = self.entered()
        _, ticket, token = self.question(cookie)
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_other_names_get_nothing(self):
        for host in ("evil.example", "smartspot.example", "127.0.0.1"):
            self.assertEqual(self.get(host=host)[0], 421, host)
            self.assertEqual(self.post("/off", {"code": self.b.c.net.claim, "token": "t" * 24}, host=host)[0], 403, host)
        self.nothing()


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Frontend(test_lan.Pages):
    """The owner's HTTPS frontend: no Shut down… before signing in there. (Signed in, Power is what it was: test_power.py.)"""

    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        b = self.start(callsign="ON0TST-HS", conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (FRONT, port))
        test_power.boot(b, 1)
        test_power.ready(self, b)
        real = self.unit.port
        self.unit.port = lambda address: port if address == "front" else real(address)
        self.until(lambda: b.state == "online" and self.reachable(test_lan.ETH), 30, "the pages on the cable")
        self.run_for(30)

    def test_none_of_it(self):
        status, _, text = self.http("GET", "/setup/", host=FRONT, address="front")
        self.assertEqual(status, 200)
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertNotIn(OFF, text)
        self.assertNotIn("Shut down", text)
        self.assertEqual(self.http("GET", OFF, host=FRONT, address="front")[0], 404)
        token = re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)
        self.assertEqual(self.http("POST", "/off", {"code": self.b.c.net.claim, "token": token}, host=FRONT, address="front")[0], 404)
        time.sleep(powerpage.ARRIVE)
        self.assertEqual(self.systemd.calls, [])


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Setup(Off, test_lan.Pages):
    """The page of the setup network."""
    AT = "ap"

    def setUp(self):
        b = self.start(cable=False)
        test_power.boot(b, 1)
        test_power.ready(self, b)
        self.until(lambda: self.reachable("ap"), 400, "the pages on the setup network")
        self.assertEqual(b.c.net.lan, [])

    def test_the_page_has_it_before_the_callsign(self):
        status, _, text = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(text.count("href='%s'" % OFF), 1)
        at = text.index("href='%s'" % OFF)
        self.assertLess(at, text.index("<h2>Callsign</h2>"))
        self.assertLess(at, text.index("<h2>Wi-Fi network</h2>"))
        self.assertIn("Shut down…", text[at:at + 200])
        for word in ("Reboot", "Halt", "action=/power", "<h2>Power</h2>", "action=/off"):
            self.assertNotIn(word, text)
        self.nothing()

    def test_every_other_page_still_leads_home(self):
        for path in ("/setup/", "/setup/power", "/setup/off/", "/setup/offx", "/off", "/power"):
            self.assertEqual(self.get(path)[0], 302, path)
        token = self.landing_token()
        for path, form in (("/power", {"do": "shutdown"}), ("/power-confirm", {"do": "shutdown", "ticket": "0" * 32})):
            self.assertEqual(self.post(path, dict(form, token=token))[0], 404, path)
        self.nothing()


# ==== A card as the image made it: nobody has set it up, nobody can know its setup code yet =================================

def plain(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))


def fresh_unit(tc, ap=False, hotspot=False, card=None):
    """A simulated unit as the image made it (the note, no callsign), on a cable or (ap) with its setup network alone; its controller,
    and the stand-ins of test_power.py. card(root): what is different about this card, before it starts for the first time."""
    b = support.Bench(tc, ethernet=True, callsign="N0CALL")
    factory_new(b.dir)
    if card:
        card(b.dir)
    b.world.cable = not ap
    test_power.boot(b, 1)
    b.boot()
    test_power.ready(tc, b, hotspot)
    if ap:
        b.until(b.ap_up, 400, "the setup network")
    else:
        b.until(lambda: b.state == "online" and b.c.net.lan, 30, "online on the cable")
    b.run(30)
    b.world.calls.clear()
    b.logs.clear()
    return b


def put_note(text, mode=0o644):
    def card(root):
        path = root + FACTORY
        if os.path.lexists(path):
            os.remove(path)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, mode)
    return card


def put_conf(raw):
    def card(root):
        with open(root + "/etc/smartspotd/smartspotd.conf", "wb") as f:
            f.write(raw)
    return card


def with_callsign(root, call="ON0TST-HS"):
    path = root + "/etc/smartspotd/smartspotd.conf"
    with open(path, encoding="utf-8") as f:
        text = f.read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(re.sub(r"(?m)^callsign(\s*)= *\S+", r"callsign\1= " + call, text))
    return text


def put_file(rel, text=""):
    def card(root):
        with open(root + rel, "w", encoding="utf-8") as f:
            f.write(text)
    return card


def linked_note(root):
    os.rename(root + FACTORY, root + "/etc/smartspot-setup/real-note")     # as the image wrote it, under another name
    os.symlink("real-note", root + FACTORY)


def two_names(root):
    os.link(root + FACTORY, root + "/etc/smartspot-setup/also")


def a_directory(root):
    os.remove(root + FACTORY)
    os.mkdir(root + FACTORY)


def a_fifo(root):
    os.remove(root + FACTORY)
    os.mkfifo(root + FACTORY, 0o644)


def open_directory(root):
    os.chmod(root + "/etc/smartspot-setup", 0o777)


def gone(rel):
    def card(root):
        os.remove(root + rel)
    return card


def unreadable(rel):
    def card(root):
        os.chmod(root + rel, 0)
    return card


def broken_state(root):
    os.makedirs(root + "/var/lib/smartspot-setup", exist_ok=True)
    with open(root + "/var/lib/smartspot-setup/state.json", "w", encoding="utf-8") as f:
        f.write("{ not json")


# Cards that are no card as the image made it, or whose setup cannot be read: what each is, and how it is made.
NOT_NEW = {
    "brought up to date in place: no note": gone(FACTORY),
    "another text": put_note(FACTORY_TEXT.replace("nobody", "somebody")),
    "one letter otherwise": put_note(FACTORY_TEXT.replace("As the", "as the")),
    "a byte more": put_note(FACTORY_TEXT + "\n"),
    "a byte less": put_note(FACTORY_TEXT[:-1]),
    "empty": put_note(""),
    "writable by others": put_note(FACTORY_TEXT, 0o666),
    "0664": put_note(FACTORY_TEXT, 0o664),
    "0600": put_note(FACTORY_TEXT, 0o600),
    "0755": put_note(FACTORY_TEXT, 0o755),
    "the note cannot be read": put_note(FACTORY_TEXT, 0),
    "a link to a note as the image wrote it": linked_note,
    "a second name for the note": two_names,
    "a directory": a_directory,
    "a pipe": a_fifo,
    "its directory writable by others": open_directory,
    "a callsign": with_callsign,
    "a callsign in lower case": lambda root: with_callsign(root, "on0tst"),
    "an empty callsign": lambda root: with_callsign(root, "#"),
    "no callsign line": lambda root: put_conf(b"[node]\nsysop = N0CALL\n")(root),
    "no configuration": gone("/etc/smartspotd/smartspotd.conf"),
    "a configuration that is not text": put_conf(b"[node]\ncallsign = N0CALL\n\xff\xfe\n"),
    "a configuration larger than any": put_conf(b"[node]\ncallsign = N0CALL\n" + b"#" * (factory.CONF_MAX + 1)),
    "a configuration that cannot be read": unreadable("/etc/smartspotd/smartspotd.conf"),
    "set up from the boot partition before": put_file("/boot/firmware/smartspot-setup.done.txt", "done\n"),
    "a file on the boot partition not read yet": put_file("/boot/firmware/smartspot-setup.txt", "wifi_country = BE\n"),
    "no boot partition to look at": gone("/boot/firmware/config.txt"),
    "its state broken once": broken_state,
    "an HTTPS frontend named by hand": put_file("/etc/smartspot-setup/setup.conf", "https_frontend_host = %s\n" % FRONT),
}


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class FirstGrant(unittest.TestCase):
    """The controller's half, on a card as the image made it: a grant without a code, for one Shut down, as long as nobody has set the
    unit up and nothing was changed since; never for anything else."""

    def setUp(self):
        self.b = fresh_unit(self)

    def first(self, **more):
        return self.b.ask(dict({"op": "first-off"}, **more))

    def grant(self):
        ans = self.first()
        self.assertEqual(sorted(ans), ["grant", "ok"], ans)
        self.assertIs(ans["ok"], True)
        self.assertRegex(ans["grant"], HEX)
        return ans["grant"]

    def off(self, grant, do="shutdown", num=None, **more):
        self.n = getattr(self, "n", 0) + 1
        return self.b.ask(dict({"op": "power", "do": do, "id": num or number(2000 + self.n), "grant": grant, "first": True}, **more))

    def nothing(self):
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])

    def is_new(self, yes=True):
        self.assertIs(self.b.status()["first_off"], yes)

    def restart(self):
        """The controller again (systemd starts it again, or the unit starts): what it knows is what is on the card."""
        self.b.boot()
        test_power.waits(self, self.b)

    def closed_for_good(self, why):
        b = self.b
        self.is_new(False)
        self.assertEqual(self.first(), {"ok": False, "error": daemon.FIRST_SHUT})
        self.assertFalse(os.path.lexists(b.dir + FACTORY), "the note is gone")
        rec = b.c.state.get(factory.RECORD)
        self.assertEqual(sorted(rec), ["closed", "why"])
        self.assertIn(why, rec["why"])
        self.assertTrue([x for x in b.logs if "asks for the setup code from now on: " + why in x], b.logs)
        # Nothing opens it again: not a restart, not the note as the image wrote it put back, not the callsign taken away.
        factory_new(b.dir)
        with_callsign(b.dir, "N0CALL")
        self.restart()
        b.run(30)
        self.is_new(False)
        self.assertEqual(self.first(), {"ok": False, "error": daemon.FIRST_SHUT})
        self.assertFalse(os.path.lexists(b.dir + FACTORY), "taken away once more")
        self.assertEqual(self.off(b.c.power.grant("first", b.c.epoch)), {"ok": False, "error": power.FIRST_AGAIN},
                         "not even with a grant made up here")
        self.nothing()

    # ---- the grant

    def test_a_card_as_the_image_made_it_gives_a_grant_without_a_code(self):
        b = self.b
        self.is_new()
        g = self.grant()
        self.assertNotEqual(g, self.grant(), "the same grant twice")
        self.assertEqual(self.off(g), {"ok": True})
        self.assertEqual(self.systemd.calls, [], "before anybody was told")
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        last = test_power.said(b)
        self.assertEqual((last["do"], last["state"]), ("shutdown", "asked"))
        self.assertTrue([x for x in b.logs if "shutdown, confirmed before signing in, on a unit that nobody has set up yet" in x], b.logs)
        self.assertTrue(factory.intact(b.env), "to shut it down sets nothing up: the card is still as the image made it")

    def test_on_the_setup_network_as_well(self):
        b = self.b = fresh_unit(self, ap=True)
        self.assertEqual((b.c.net.lan, b.state), ([], "setup"))
        self.is_new()
        self.assertEqual(self.off(self.grant()), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_whether_it_is_offered_looks_at_files_and_starts_nothing(self):
        """What the sign-in page asks before it shows itself, for anybody on the network: an answer, and no program started for it."""
        b = self.b
        calls = len(b.world.calls)
        self.assertEqual(b.ask({"op": "first-off-get"}), {"ok": True, "open": True, "as_made": True})
        self.assertEqual(b.world.calls[calls:], [])
        self.assertEqual(b.ask({"op": "first-off-get", "x": 1}), {"ok": False, "error": "Bad request"})
        self.assertEqual(b.c.power.grants, {}, "and no grant for it")
        self.assertIs(b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        calls = len(b.world.calls)
        self.assertEqual(b.ask({"op": "first-off-get"}), {"ok": True, "open": False, "as_made": False})
        self.assertEqual(b.world.calls[calls:], [])

    def test_without_a_network_it_is_not_offered_and_the_card_is_still_as_made(self):
        """No cable, no Wi-Fi, no setup network: no page is there to offer it on. That does not make it a unit somebody
        has set up, and the screen at the unit, which asks this, must not say so (it did, on a fresh card)."""
        b = self.b
        b.c.net.lan, b.c.obs = [], None
        b.c._first_here = lambda: False
        self.assertEqual(b.ask({"op": "first-off-get"}), {"ok": True, "open": False, "as_made": True})
        st = b.status()
        self.assertEqual((st["first_off"], st["as_made"]), (False, True))
        self.assertIs(b.ask({"op": "first-off"})["ok"], False, "and no grant is given for that")
        self.assertIs(b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        self.assertEqual(b.ask({"op": "first-off-get"}), {"ok": True, "open": False, "as_made": False})

    def test_exactly_this_and_nothing_else(self):
        for more in ({"code": "x"}, {"grant": "0" * 32}, {"do": "shutdown"}, {"first": True}):
            with self.subTest(more=more):
                self.assertEqual(self.first(**more), {"ok": False, "error": "Bad request"})
        g = self.grant()
        for first in (1, "true", "yes", None, False, 0, [], {}):
            with self.subTest(first=first):
                self.assertEqual(self.off(g, first=first), {"ok": False, "error": "Bad request"})
        for do in ("reboot", "halt", "poweroff", "SHUTDOWN", 5, None):
            with self.subTest(do=do):
                self.assertEqual(self.off(g, do=do), {"ok": False, "error": "Bad request"})
        for more in ({"also": 1}, {"code": self.b.c.net.claim}, {"session": "x"}):
            with self.subTest(more=more):
                self.assertEqual(self.off(g, **more), {"ok": False, "error": "Bad request"})
        for bad in (5, None, "not hex at all", g.upper()):
            with self.subTest(grant=bad):
                self.assertEqual(self.off(bad)["ok"], False)
        self.nothing()
        self.assertEqual(self.off(g), {"ok": True}, "none of that used the grant up")
        self.b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_grant_of_one_kind_never_counts_for_the_other(self):
        b = self.b
        g = self.grant()
        ans = b.ask({"op": "power", "do": "shutdown", "id": number(1), "grant": g})
        self.assertEqual(ans, {"ok": False, "error": power.AGAIN}, "brought as one for the setup code: no")
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN}, "and it is gone")
        code = b.c.power.grant("code", b.c.epoch)       # one for the setup code, now, on a card that is still new
        self.assertEqual(self.off(code), {"ok": False, "error": power.FIRST_AGAIN}, "brought as one without a code: no")
        self.assertEqual(b.ask({"op": "power", "do": "shutdown", "id": number(2), "grant": code}), {"ok": False, "error": power.AGAIN})
        self.nothing()
        self.is_new()

    def test_once_and_for_a_while(self):
        b = self.b
        g = self.grant()
        self.assertEqual(self.off(g), {"ok": True})
        b.c.power.done(False)                           # who asked could not tell the browser: nothing is done
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN}, "it counted once")
        self.assertEqual(self.off("0" * 32), {"ok": False, "error": power.FIRST_AGAIN}, "made up")
        g = self.grant()
        b.world.now += power.GRANT + 1
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN}, "too old")
        some = [self.grant() for _ in range(power.GRANTS + 2)]
        self.assertEqual(self.off(some[0]), {"ok": False, "error": power.FIRST_AGAIN}, "the oldest made room")
        self.nothing()
        self.assertEqual(self.off(some[-1]), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_what_changes_nothing_leaves_a_grant_as_it_is(self):
        b = self.b
        g = self.grant()
        for req in ({"op": "status"}, {"op": "ping"}, {"op": "netinfo"}, {"op": "links-get"}, {"op": "buttons-get"},
                    {"op": "radio-get"}, {"op": "tailscale-get"}, {"op": "first-off-get"}, {"op": "first-off"}):
            b.ask(req)
        b.run(30)                                       # and the controller looking at the network, and at the card
        self.assertEqual(self.off(g), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_change_meanwhile_makes_it_worth_nothing(self):
        """Whatever is asked that could change something, done or not: a grant from before it counts no more. The card stays new when
        nothing was set up by it, and a new grant counts."""
        b = self.b
        for req in ({"op": "retry"}, {"op": "country", "country": "ZZ"}, {"op": "ssh-add", "key": "not a key"},
                    {"op": "setup-passphrase", "passphrase": "short"}, {"op": "wifi-forget", "uuid": "nope"},
                    {"op": "claim-check", "code": "not the code"}, {"op": "off-grant", "code": "not the code"},
                    {"op": "callsign", "callsign": "not a callsign!"}, {"op": "hostname-set", "name": "-"}, {"op": "no-such-thing"}):
            with self.subTest(op=req["op"]):
                g = self.grant()
                b.ask(req)
                self.assertEqual([v for v in b.c.power.grants.values() if v[1] == "first"], [], "dropped at once")
                self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN})
                self.is_new()
        self.nothing()
        self.assertEqual(self.off(self.grant()), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_a_grant_of_another_epoch(self):
        """Given before a change that is over now (power.py keeps the epoch with it): it counts no more, even if it were still kept."""
        b = self.b
        old = b.c.power.grant("first", b.c.epoch - 1)
        self.assertEqual(self.off(old), {"ok": False, "error": power.FIRST_AGAIN})
        self.nothing()
        self.assertEqual(self.off(b.c.power.grant("first", b.c.epoch)), {"ok": True}, "one of this epoch does")
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_the_boot_partition_waits_for_the_controller_s_lock(self):
        """The controller holds the lock from its last look at the note until the command is given: provision.py waits for it before it
        takes the note away (and takes it away all the same when it never comes)."""
        b = self.b
        with open(b.env.fw_dir + "/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("wifi_country = BE\n")
        with mock.patch.object(provision, "LOCK_WAIT", 1.0), factory.held(b.env) as got:
            self.assertTrue(got)
            t0 = time.monotonic()
            self.assertTrue(provision.run(b.env))
            took = time.monotonic() - t0
        self.assertGreaterEqual(took, 0.9, "it waited")
        self.assertFalse(os.path.lexists(b.dir + FACTORY))

    def test_the_setup_network_s_own_business_leaves_the_card_new(self):
        """What the page of the setup network does without the setup code (its passphrase, the country, a Wi-Fi network to join): the
        owner still cannot know the code afterwards, and the unit is not on the air. It stays a card nobody has set up; on the unit's
        own network too, once it has joined one."""
        b = self.b = fresh_unit(self, ap=True)
        b.world.air["Home"] = dict(test_lan.HOME)
        for req in ({"op": "setup-passphrase", "passphrase": "a passphrase of my own"}, {"op": "country", "country": "BE"},
                    {"op": "wifi", "ssid": "Home", "psk": test_lan.HOME["psk"]}):
            with self.subTest(op=req["op"]):
                ans = b.ask(req)
                self.assertIs(ans["ok"], True, ans)
                self.is_new()
        b.until(lambda: b.state == "online" and b.c.net.lan, 120, "online on the Wi-Fi network")
        self.is_new()
        self.assertTrue(factory.intact(b.env))
        self.assertEqual(self.off(self.grant()), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    # ---- closed for good

    def test_the_setup_code_closes_it_for_good(self):
        b = self.b
        g = self.grant()
        self.assertIs(b.ask({"op": "claim-check", "code": b.c.net.claim})["ok"], True)
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN}, "a grant from before")
        self.closed_for_good("the setup code was given")

    def test_the_setup_code_for_shut_down_closes_it_too_and_works_as_before(self):
        b = self.b
        code = b.ask({"op": "off-grant", "code": b.c.net.claim})["grant"]
        self.assertEqual(b.ask({"op": "power", "do": "shutdown", "id": number(3), "grant": code}), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])
        self.assertTrue([x for x in b.logs if "shutdown, confirmed with the setup code, before signing in" in x], b.logs)
        self.systemd.calls.clear()
        b.c.power.watch = None                          # (the unit did not go: the stand-in only wrote the command down)
        self.closed_for_good("the setup code was given")

    def test_a_callsign_closes_it_for_good(self):
        self.assertIs(self.b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        self.closed_for_good("callsign was done")

    def test_a_callsign_by_hand_closes_it_and_taking_it_away_opens_nothing(self):
        b = self.b
        g = self.grant()
        with_callsign(b.dir)                            # by hand, or by the helper: not through the controller
        b.run(b.c.cfg["tick"] + 1)                      # its next look
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN})
        self.closed_for_good("the hotspot program has a callsign")

    def test_other_changes_close_it_for_good(self):
        for req, root, why in (({"op": "setup-ap", "on": "no"}, False, "setup-ap was done"),
                               ({"op": "claim-code", "show": True}, True, "claim-code was done"),
                               ({"op": "claim-code", "code": "my own code of twelve"}, False, "claim-code was done"),
                               ({"op": "tailscale-front", "host": ""}, True, "tailscale-front was done"),
                               ({"op": "ssh-add", "key": ed25519()}, False, "ssh-add was done")):
            with self.subTest(op=req["op"]):
                b = self.b = fresh_unit(self)
                ans = b.ask(req, root)
                self.assertIs(ans["ok"], True, ans)
                self.closed_for_good(why)

    def test_the_boot_partition_closes_it(self):
        b = self.b
        g = self.grant()
        with open(b.env.fw_dir + "/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("wifi_country = BE\n")
        said = []
        self.assertTrue(provision.run(b.env, said.append))
        self.assertFalse(os.path.lexists(b.dir + FACTORY), "first of all")
        self.assertTrue([x for x in said if "asks for the setup code" in x], said)
        self.assertEqual(self.off(g), {"ok": False, "error": power.FIRST_AGAIN})
        self.nothing()
        self.is_new(False)
        factory_new(b.dir)                              # and should it come back: the boot partition says it was set up
        self.restart()
        self.is_new(False)
        self.assertEqual(b.c.state.get(factory.RECORD)["why"], "the boot partition has smartspot-setup.done.txt")

    def test_set_up_from_the_boot_partition_between_the_yes_and_the_command(self):
        """The grant still counted when it was brought; then the card is set up from the boot partition (provision.py, a program of its
        own), before the controller gives the command: it is not given, and the channel opens again."""
        b = self.b = fresh_unit(self, hotspot=True)
        self.assertEqual(self.off(self.grant()), {"ok": True})
        self.assertTrue(self.hot.closed())
        with open(b.env.fw_dir + "/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("wifi_country = BE\n")
        provision.run(b.env)
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])
        last = test_power.said(b)
        self.assertEqual((last["do"], last["state"]), ("shutdown", "not"))
        self.assertTrue(last["why"].startswith("Nothing was done: this unit was being set up meanwhile"), last)
        self.assertFalse(self.hot.closed(), "the hotspot goes on")

    def test_a_callsign_between_the_yes_and_the_command(self):
        b = self.b
        self.assertEqual(self.off(self.grant()), {"ok": True})
        with_callsign(b.dir)
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(test_power.said(b)["state"], "not")
        self.is_new(False)

    def test_while_the_boot_partition_is_being_read_nothing_is_given(self):
        """provision.py holds the lock (factory.held) while it takes the note away: the command waits for it, and when it does not get it
        in time, it is not given. The card is still new: nothing was set up."""
        b = self.b
        self.assertEqual(self.off(self.grant()), {"ok": True})
        with factory.held(b.env) as got:
            self.assertTrue(got)
            t0 = time.monotonic()
            b.c.power.done(True)
            self.assertGreaterEqual(time.monotonic() - t0, factory.WAIT - 0.2)
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(test_power.said(b)["state"], "not")
        self.is_new()

    def test_cards_that_are_not_as_the_image_made_them(self):
        """Brought up to date in place (no note), a note that is not as the image wrote it, a setup that says it was set up or cannot be
        read: never a card as the image made it. What was there to close is closed for good, with why."""
        for what, card in NOT_NEW.items():
            with self.subTest(card=what):
                b = self.b = fresh_unit(self, card=card)
                self.is_new(False)
                self.assertEqual(self.first(), {"ok": False, "error": daemon.FIRST_SHUT})
                self.assertEqual(self.off(b.c.power.grant("first", b.c.epoch)), {"ok": False, "error": power.FIRST_AGAIN},
                                 "not even with a grant made up here")
                self.nothing()
                if what.startswith("brought up to date"):
                    self.assertIsNone(b.c.state.get(factory.RECORD), "nothing to close, nothing written")
                else:
                    self.assertIsInstance(b.c.state.get(factory.RECORD), dict, "closed, and written down")
                    if what != "a directory":
                        self.assertFalse(os.path.lexists(b.dir + FACTORY), "and the note is gone")

    def test_the_hotspot_program_closes_the_channel_first(self):
        """As for every Shut down: while somebody talks nothing is done, and nothing is kept for later."""
        b = self.b = fresh_unit(self, hotspot=True)
        self.hot.busy = "receiving"
        self.assertEqual(self.off(self.grant()), {"ok": False, "error": power.NOT_DONE % power.IN_USE["receiving"]})
        self.nothing()
        self.assertFalse(self.hot.closed())
        self.hot.busy = ""
        self.assertEqual(self.off(self.grant()), {"ok": True})
        self.assertTrue(self.hot.closed(), "the channel is closed first")
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]])

    def test_signed_in_power_is_what_it_was(self):
        """Signing in on such a card closes it; the Power section of who is signed in works as before, and a grant without a code is
        good for none of its three."""
        b = self.b
        g = self.grant()
        for do in ("reboot", "halt"):
            self.assertEqual(self.off(g, do=do), {"ok": False, "error": "Bad request"})
        self.assertIs(b.ask({"op": "claim-check", "code": b.c.net.claim})["ok"], True)
        self.assertEqual(b.ask({"op": "power", "do": "reboot", "id": number(77)}), {"ok": True})
        b.c.power.done(True)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])
        self.assertTrue([x for x in b.logs if "reboot, confirmed on the System page" in x], b.logs)

    def test_nothing_of_it_in_the_log(self):
        g = self.grant()
        self.off(g)
        self.b.c.power.done(True)
        for line in self.b.logs:
            self.assertNotIn(g, line)


class Fresh(Browse):
    """A unit as the image made it, before anybody set it up: its setup code is only on the SD card that is not to be taken out
    of a unit that runs. Shut down… on its first page leads to the question with its yes and its no, and asks for no code."""

    def first_page(self):
        return self.get(self.home())

    def follow(self, text, cookie=None):
        """What a browser does with Shut down… on this page: the link, or the button with the form it is in; and every 303 after it,
        with the cookie it was given. (status, headers, page, cookie)"""
        link = re.search(r"<a class=btn href='(/[^']*)'>Shut down…</a>", text)
        if link:
            status, headers, page = self.get(link.group(1), cookie=cookie)
        else:
            forms = [m for m in re.finditer(r"<form method=post action=(/[a-z-]+)>((?:(?!</form>).)*)</form>", text, re.S)
                     if re.search(r"<button[^>]*>Shut down…</button>", m.group(2))]
            self.assertEqual(len(forms), 1, "one way to Shut down… on the page:\n" + plain(text))
            fields = dict(re.findall(r"<input type=hidden name=([a-z]+) value='([^']*)'>", forms[0].group(2)))
            status, headers, page = self.post(forms[0].group(1), fields, cookie=cookie)
        while status == 303:
            got = headers.get("set-cookie", "")
            if got:
                self.assertRegex(got, r"^smartspot_off=[A-Za-z0-9_-]{30,}; Path=/; HttpOnly; SameSite=Strict$")
                cookie = got.split(";")[0]
            status, headers, page = self.get(urllib.parse.urlsplit(headers["location"]).path, cookie=cookie)
        return status, headers, page, cookie

    def test_shut_down_asks_no_setup_code_on_a_fresh_card(self):
        """The owner's case: a card just flashed, a unit that has not been set up. Shut down… is a yes or a no, and nothing more."""
        status, _, text = self.first_page()
        self.assertEqual(status, 200, text)
        status, headers, page, cookie = self.follow(text)
        self.assertEqual(status, 200, page)
        self.assertNotIn("name=code", page, "the setup code is asked for, which nobody can know on a card that was just flashed:\n"
                         + plain(page))
        self.assertNotIn("<input type=password", page)
        self.assertIn("<h2>Shut down this unit?</h2>", page)
        forms = re.findall(r"<form method=post action=(/[a-z-]+)>(.*?)</form>", page, re.S)
        self.assertEqual([p for p, _ in forms], ["/off-confirm", "/off-cancel"])
        self.assertIn("Yes, shut down the unit", forms[0][1])
        self.assertIn("No, leave it as it is", forms[1][1])
        self.assertEqual(headers["content-security-policy"], test_power.STRICT)
        self.assertEqual(self.systemd.calls, [], "nothing before the yes")
        self.assertFalse(self.hot.closed(), "nothing before the yes")
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", forms[0][1]).group(1)
        token = re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", forms[0][1]).group(1)
        status, _, done = self.confirm(cookie, ticket, token)
        self.assertEqual(status, 200, done)
        self.assertIn("<h2>The unit shuts down</h2>", done)
        self.assertIn("half a minute", plain(done))
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])
        self.run_for(10)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]], "once")

    # ---- the rest of it, on both networks

    def arm(self, **kw):
        """Shut down… on the first page, as a browser follows it: (the question, its cookie, its ticket, its token)."""
        status, _, text = self.first_page(**kw)
        self.assertEqual(status, 200, text)
        status, _, page, cookie = self.follow(text)
        self.assertEqual(status, 200, page)
        self.assertIn("<h2>Shut down this unit?</h2>", page)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", page).group(1)
        token = re.search(r"action=/off-confirm><input type=hidden name=token value='([A-Za-z0-9_-]{20,})'", page).group(1)
        return page, cookie, ticket, token

    def first_page(self, **kw):                         # (the one above, with what a test adds to the request)
        return self.get(self.home(), **kw)

    def one_way(self, text):
        """The one way to Shut down… on a page: ("first", its token) for the button without a code, ("code", "") for the link."""
        buttons = re.findall(r"<form method=post action=/off-first><input type=hidden name=token value='([A-Za-z0-9_-]{20,})'>"
                             r"<button type=submit[^>]*>Shut down…</button></form>", text)
        links = text.count("href='%s'" % OFF)
        self.assertEqual(len(buttons) + links, 1, plain(text))
        return ("first", buttons[0]) if buttons else ("code", "")

    def test_the_first_page_says_why_and_what_to_wait_for(self):
        _, _, text = self.first_page()
        how, token = self.one_way(text)
        self.assertEqual(how, "first")
        self.assertEqual(token, self.landing_token(path=self.home()))
        words = plain(text)
        for must in ("Nobody has set up this unit yet", "needs no setup code", "asks whether you are sure", "nothing is done before you say yes",
                     "Do not take its power away while it runs", "wait until it has shut down (about half a minute) before you unplug it"):
            self.assertIn(must, words)
        for never in ("Reboot", "Halt", "action=/power", "<h2>Power</h2>", "name=ticket", "action=/off>", "action=/off-confirm"):
            self.assertNotIn(never, text)
        section = text[text.index("Switching the unit off"):]
        self.assertNotIn("<script", section[:section.index("</section>")].lower())
        self.nothing()

    def test_to_look_does_nothing(self):
        for _ in range(3):
            self.first_page()
            status, headers, text = self.get()
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-security-policy"], test_power.STRICT)
            self.assertNotIn("set-cookie", headers)
            forms = re.findall(r"<form method=post action=(/[a-z-]+)>(.*?)</form>", text, re.S)
            self.assertEqual([p for p, _ in forms], ["/off-first"])
            self.assertNotIn("name=code", text)
            self.assertNotIn("ticket", text)
            self.assertNotIn("<script", text.lower())
            self.assertIn("needs no setup code", plain(text))
            self.assertIn("SMARTSPOT-ACCESS.txt", plain(text))
        for path in ("/off-first", "/off-confirm", "/off-cancel", "/off"):
            self.get(path)
        self.nothing()
        self.assertEqual(self.b.c.power.grants, {}, "no grant for looking")
        self.assertEqual(self.hot.seen, [])

    def test_no_leaves_it_as_it_is(self):
        _, cookie, ticket, token = self.arm()
        self.later(2)
        status, headers, _ = self.post("/off-cancel", {"ticket": ticket, "token": token}, cookie=cookie)
        self.assertEqual((status, headers.get("location")), (303, self.home()))
        self.assertEqual(self.told(cookie=cookie), (False, powerpage.CALLED_OFF))
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 403, "that grant is gone")
        self.nothing()

    def test_one_yes_one_shutdown(self):
        _, cookie, ticket, token = self.arm()
        status, _, text = self.confirm(cookie, ticket, token)
        self.assertEqual(status, 200, text)
        words = plain(text)
        self.assertIn("Wait until it has shut down: give it half a minute", words)
        self.assertIn("SMARTSPOT-ACCESS.txt", words)
        self.assertIn("choose Shut down… once more", words)
        self.assertNotIn("sign in", words.lower(), "nobody can, yet")
        self.assertNotIn("<form", text)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])
        for _ in range(3):                              # reload, back and send, a second tab: the same answer, and nothing more
            status, _, again = self.post("/off-confirm", {"do": "shutdown", "ticket": ticket, "token": token}, cookie=cookie)
            self.assertEqual((status, again), (200, text))
        self.run_for(10)
        self.assertEqual(self.systemd.calls, [ARGV["shutdown"]], "once")

    def test_a_yes_that_comes_too_fast_is_asked_again(self):
        _, cookie, ticket, token = self.arm()
        status, headers, _ = self.confirm(cookie, ticket, token, wait=0)
        self.assertEqual((status, headers.get("location")), (303, OFF))
        self.assertIn("asked once more", self.question(cookie)[0])
        self.nothing()
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_the_question_runs_out(self):
        _, cookie, ticket, token = self.arm()
        self.later(powerpage.OPEN + 1)
        status, _, _ = self.post("/off-confirm", {"do": "shutdown", "ticket": ticket, "token": token}, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIn("not open any more", self.told(cookie=cookie)[1])
        self.later(power.GRANT)
        self.assertNotIn("ticket", self.get(cookie=cookie)[2], "the question is gone")
        self.nothing()

    def test_forms_that_are_not_exactly_these(self):
        token = self.one_way(self.first_page()[2])[1]
        for form in ({}, {"token": token, "code": ""}, {"token": token, "do": "shutdown"}, {"token": token, "extra": "1"}):
            with self.subTest(form=sorted(form)):
                self.assertEqual(self.post("/off-first", form)[0], 400)
        self.assertEqual(self.post("/off-first", {}, raw=("token=%s&token=%s" % (token, token)).encode())[0], 400)
        self.assertEqual(self.post("/off-first", {"token": "t" * 24})[0], 403)
        self.assertEqual(self.post("/off-first", {"token": token}, headers=(("Origin", "http://evil.example"),))[0], 403)
        self.assertEqual(self.post("/off-first", {"token": token}, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.post("/off-first", {"token": token}, headers=(("Origin", "null"),))[0], 403)
        self.nothing()
        self.assertEqual(self.b.c.power.grants, {}, "none of that got a grant")
        _, cookie, ticket, token2 = self.arm()
        good = {"do": "shutdown", "ticket": ticket, "token": token2}
        self.later(2)
        for form in (dict(good, do="reboot"), dict(good, do="halt"), dict(good, extra="1"), {"do": "shutdown", "ticket": ticket}):
            with self.subTest(form=sorted(form)):
                self.assertEqual(self.post("/off-confirm", form, cookie=cookie)[0], 400)
        self.assertEqual(self.post("/off-confirm", dict(good, token=token), cookie=cookie)[0], 403, "the page's token is not the question's")
        self.assertEqual(self.post("/off-confirm", good)[0], 403, "without the cookie")
        self.assertEqual(self.post("/off-confirm", good, cookie=cookie, headers=(("Origin", "http://evil.example"),))[0], 403)
        self.nothing()
        self.assertEqual(self.post("/off-confirm", good, cookie=cookie)[0], 200, "this test is about a question that was open all the time")
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_a_request_that_was_passed_on_gets_the_code(self):
        """Something between the browser and the unit (a proxy, a VPN's serve): it says so in a header, and then there is no Shut down…
        without the setup code, whatever else the request says. A header only takes away."""
        for header in (("X-Forwarded-For", "192.168.1.77"), ("Forwarded", "for=192.168.1.77"), ("Via", "1.1 proxy"),
                       ("X-Real-IP", "192.168.1.77"), ("Tailscale-User-Login", "someone@example.com"), ("X-Forwarded-Proto", "https")):
            with self.subTest(header=header[0]):
                text = self.first_page(headers=(header,))[2]
                self.assertEqual(self.one_way(text)[0], "code")
                page = self.get(headers=(header,))[2]
                self.assertIn("name=code", page)
                self.assertNotIn("action=/off-first", page)
                token = self.one_way(self.first_page()[2])[1]
                status, headers, _ = self.post("/off-first", {"token": token}, headers=(header,))
                self.assertEqual((status, headers.get("location")), (303, OFF))
                self.assertNotIn("set-cookie", headers)
                self.assertEqual(self.told(), (True, powerpage.NOT_FIRST))
        self.nothing()
        self.assertEqual(self.b.c.power.grants, {})

    def test_set_up_while_the_question_is_open(self):
        """Somebody gives the unit a callsign (another page, the helper) while the question is open: the yes does nothing, and from
        then on Shut down… asks for the setup code, as on any unit that was set up."""
        _, cookie, ticket, token = self.arm()
        self.assertIs(self.b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        status, headers, _ = self.confirm(cookie, ticket, token)
        self.assertEqual((status, headers.get("location")), (303, OFF))
        self.assertEqual(self.told(), (True, power.FIRST_AGAIN))
        self.nothing()
        self.assertEqual(self.one_way(self.first_page()[2])[0], "code")
        page = self.get()[2]
        self.assertIn("name=code", page)
        token = self.landing_token()
        status, headers, _ = self.post("/off-first", {"token": token})
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.told(), (True, daemon.FIRST_SHUT))
        self.nothing()

    def test_set_up_from_the_boot_partition_while_the_question_is_open(self):
        _, cookie, ticket, token = self.arm()
        with open(self.b.env.fw_dir + "/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("wifi_country = BE\n")
        provision.run(self.b.env)
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 303)
        self.assertEqual(self.told(), (True, power.FIRST_AGAIN))
        self.nothing()
        self.assertEqual(self.one_way(self.first_page()[2])[0], "code")

    def test_a_change_while_the_question_is_open_and_still_nobody_set_it_up(self):
        _, cookie, ticket, token = self.arm()
        self.b.ask({"op": "retry"})                     # (what the setup network's page may do: the card stays new)
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 303)
        self.assertEqual(self.told(), (True, power.FIRST_AGAIN))
        self.nothing()
        _, cookie, ticket, token = self.arm()
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_the_controller_does_not_answer(self):
        token = self.one_way(self.first_page()[2])[1]
        self._stop_controller()
        status, headers, _ = self.post("/off-first", {"token": token})
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertIn("did not answer", self.told()[1])
        self.assertIn("name=code", self.get()[2], "nothing to say it is new: what a set-up unit has")
        self.assertEqual(self.systemd.calls, [])

    def test_nothing_of_it_is_written_down(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            _, cookie, ticket, token = self.arm()
            self.confirm(cookie, ticket, token)
            self.wait_for(1)
        self.assertEqual(err.getvalue(), "")
        for line in self.b.logs + self.unit.logs:
            for secret in (ticket, token, cookie.split("=")[1]):
                self.assertNotIn(secret, line)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class FreshLan(Fresh, test_lan.Pages):
    """Its sign-in page on the unit's own network (a cable), as the owner finds it after the first start."""

    def start(self, cable=True, wifi=None, callsign="N0CALL", conf="", hotspot=True):
        b = super().start(cable, wifi, callsign, conf)
        test_power.boot(b, 1)
        test_power.ready(self, b, hotspot)
        return b

    def setUp(self):
        with fresh_cards():
            self.online_on_the_cable(hotspot=False)     # no callsign: the hotspot program was never started (ExecCondition)
        self.run_for(30)

    def test_to_show_the_sign_in_page_starts_nothing_on_the_unit(self):
        """Anybody on the network may load it, as often as they like: the controller is asked, and looks at files; nothing is run."""
        self.first_page()                               # (what the harness still had to do for what came before: test_lan.Pages.http)
        calls = len(self.b.world.calls)
        for _ in range(3):
            self.assertIn("action=/off-first", self.first_page()[2])
        self.assertIn("action=/off-first", self.get()[2])
        self.assertEqual(self.b.world.calls[calls:], [])
        self.assertIs(self.b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        calls = len(self.b.world.calls)
        self.assertEqual(self.one_way(self.first_page()[2])[0], "code")
        self.assertEqual(self.b.world.calls[calls:], [])

    def test_the_sign_in_page_is_the_same_but_for_that(self):
        _, _, text = self.first_page()
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertIn("action=/login", text)
        self.assertLess(text.index("<h2>Sign in</h2>"), text.index("Switching the unit off"))
        self.assertIn("<h2>Where the setup code is</h2>", text)
        self.assertIn("never while it runs", plain(text))
        # the owner asked whether writing the file switches the unit off; the page says it does not, and how it is shut down
        for must in ("The unit writes it at its first start and goes on running: writing it switches nothing off.",
                     "asks a unit that nobody has set up yet only whether you are sure, Yes or No, and once it has been set up the setup code first",
                     "give it half a minute after the Yes"):
            self.assertIn(must, plain(text))

    def test_it_is_no_session(self):
        _, cookie, ticket, token = self.arm()
        self.assertIn("<h2>Sign in</h2>", self.get("/setup/", cookie=cookie)[2])
        for path, form in (("/callsign", {"callsign": "ON0TST"}), ("/power", {"do": "shutdown"}), ("/setup-code", {"code": "x" * 12}),
                           ("/power-confirm", {"do": "shutdown", "ticket": ticket}), ("/wifi", {"ssid": "x"})):
            self.assertEqual(self.post(path, dict(form, token=token), cookie=cookie)[0], 403, path)
        self.assertNotEqual(self.get("/dashboard/links", cookie=cookie)[0], 200)
        self.assertNotEqual(self.get("/setup/power", cookie=cookie)[0], 200)
        self.nothing()
        self.assertIs(self.b.status()["first_off"], True, "and it set up nothing")

    def test_after_signing_in_once_the_setup_code_as_on_any_unit(self):
        """Signing in is having the code: from then on it is asked for, also after signing out."""
        cookie = self.sign_in()
        self.assertTrue(cookie)
        self.assertEqual(self.post("/logout", {"token": self.token(cookie=cookie)}, cookie=cookie)[0], 303)
        _, _, text = self.first_page()
        self.assertEqual(self.one_way(text)[0], "code")
        self.assertIn("it asks for this unit's setup code", plain(text))
        self.assertIn("name=code", self.get()[2])
        status, headers, _ = self.post("/off-first", {"token": self.landing_token()})
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.told(), (True, daemon.FIRST_SHUT))
        cookie = self.entered()                         # the earlier way, as it was
        _, ticket, token = self.question(cookie)
        self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
        self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])

    def test_other_names_get_nothing(self):
        token = self.landing_token()
        for host in ("evil.example", "smartspot.example", "127.0.0.1"):
            self.assertEqual(self.get(self.home(), host=host)[0], 421, host)
            self.assertEqual(self.post("/off-first", {"token": token}, host=host)[0], 403, host)
        self.nothing()
        self.assertEqual(self.b.c.power.grants, {})

    def test_the_dashboard_s_sign_in_page_leads_there_as_well(self):
        status, _, text = self.get("/dashboard/signin")
        self.assertEqual(status, 200)
        self.assertEqual(self.one_way(text)[0], "code")             # a link; where it leads asks for no code
        status, _, page, _ = self.follow(text)
        self.assertEqual(self.one_way(page)[0], "first")
        _, _, question, cookie = self.follow(page)
        self.assertIn("<h2>Shut down this unit?</h2>", question)
        self.assertNotIn("name=code", question)
        self.nothing()


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class FreshSetup(Fresh, test_lan.Pages):
    """The page of its setup network, where a unit without a network is found."""
    AT = "ap"

    def setUp(self):
        with fresh_cards():
            b = self.start(cable=False)
        test_power.boot(b, 1)
        test_power.ready(self, b, hotspot=False)
        self.until(lambda: self.reachable("ap"), 400, "the pages on the setup network")
        self.assertEqual(b.c.net.lan, [])

    def test_the_page_has_it_before_anything_else(self):
        _, _, text = self.first_page()
        at = text.index("action=/off-first")
        self.assertLess(at, text.index("<h2>Callsign</h2>"))
        self.assertLess(at, text.index("<h2>Wi-Fi network</h2>"))
        self.nothing()

    def test_every_other_page_still_leads_home(self):
        for path in ("/setup/", "/setup/power", "/setup/off/", "/off-first", "/off"):
            self.assertEqual(self.get(path)[0], 302, path)
        token = self.landing_token()
        for path, form in (("/power", {"do": "shutdown"}), ("/power-confirm", {"do": "shutdown", "ticket": "0" * 32})):
            self.assertEqual(self.post(path, dict(form, token=token))[0], 404, path)
        self.nothing()

    def test_joined_a_network_and_still_nobody_knows_the_code(self):
        """The owner's other way: the setup network's page, a Wi-Fi network joined, the unit on it. The setup code is still only on the
        card: on the sign-in page there, Shut down… asks for none."""
        self.b.world.air["Home"] = dict(test_lan.HOME)
        status, _, text = self.post("/wifi", {"token": self.landing_token(), "ssid": "Home", "psk": test_lan.HOME["psk"],
                                              "country": "BE"})
        self.assertEqual(status, 200, text)
        self.until(lambda: self.b.state == "online" and self.reachable(test_lan.WIFI), 120, "the pages on the Wi-Fi network")
        self.AT = test_lan.WIFI
        try:
            _, cookie, ticket, token = self.arm()
            self.assertEqual(self.confirm(cookie, ticket, token)[0], 200)
            self.assertEqual(self.wait_for(1), [ARGV["shutdown"]])
        finally:
            del self.AT


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class FreshFront(test_lan.Pages):
    """The owner's HTTPS frontend never has Shut down… without the setup code. Naming one closes it for good on the unit (FirstGrant);
    here the controller is made to say the card is new all the same, and the frontend's pages still have none of it."""

    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        patch = mock.patch.object(daemon.Controller, "_first_open", lambda self: True)
        patch.start()
        self.addCleanup(patch.stop)
        with fresh_cards():
            b = self.start(callsign="N0CALL", conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (FRONT, port))
        test_power.boot(b, 1)
        test_power.ready(self, b, False)
        real = self.unit.port
        self.unit.port = lambda address: port if address == "front" else real(address)
        self.until(lambda: b.state == "online" and self.reachable(test_lan.ETH), 30, "the pages on the cable")
        self.run_for(30)

    def test_none_of_it(self):
        self.assertIs(self.b.status()["first_off"], True, "what the controller is made to say")
        self.assertIn("action=/off-first", self.http("GET", "/setup/")[2], "on the unit's own network: there")
        status, _, text = self.http("GET", "/setup/", host=FRONT, address="front")
        self.assertEqual(status, 200)
        self.assertIn("<h2>Sign in</h2>", text)
        for never in (OFF, "off-first", "Shut down"):
            self.assertNotIn(never, text)
        token = re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)
        self.assertEqual(self.http("GET", OFF, host=FRONT, address="front")[0], 404)
        for path in ("/off-first", "/off"):
            self.assertEqual(self.http("POST", path, {"token": token}, host=FRONT, address="front",
                                       headers=(("Origin", "https://" + FRONT),))[0], 404, path)
        status, _, text = self.http("GET", "/dashboard/signin", host=FRONT, address="front")
        self.assertNotIn("Shut down", text)
        time.sleep(powerpage.ARRIVE)
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(self.b.c.power.grants, {})


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class FreshSystem(test_lan.Pages):
    """Signed in on a card that was new a moment ago: signing in closed it, and the Power section is what it was (test_power.py has all
    of it, on a unit that was set up long ago)."""

    def start(self, cable=True, wifi=None, callsign="N0CALL", conf=""):
        b = super().start(cable, wifi, callsign, conf)
        test_power.boot(b, 1)
        test_power.ready(self, b, False)
        return b

    def setUp(self):
        with fresh_cards():
            self.online_on_the_cable()
        self.run_for(30)

    def test_the_power_section_as_it_was(self):
        self.assertIs(self.b.status()["first_off"], True)
        cookie = self.sign_in()
        self.assertTrue(cookie)
        self.assertIs(self.b.status()["first_off"], False, "signing in closed it")
        self.assertEqual(self.b.c.state.get(factory.RECORD)["why"], "the setup code was given")
        csrf = self.token(cookie=cookie)
        status, _, text = self.http("GET", "/setup/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(re.findall(r"<form method=post action=/power\b", text)), 3)
        self.assertNotIn("off-first", text)
        status, headers, _ = self.http("POST", "/power", {"token": csrf, "do": "reboot"}, cookie=cookie)
        self.assertEqual((status, headers.get("location")), (303, "/setup/power"))
        _, _, question = self.http("GET", "/setup/power", cookie=cookie)
        ticket = re.search(r"name=ticket value='([0-9a-f]{32})'", question).group(1)
        self.b.world.now += 2
        status, _, text = self.http("POST", "/power-confirm", {"token": csrf, "do": "reboot", "ticket": ticket}, cookie=cookie)
        self.assertEqual(status, 200, text)
        self.assertIn("<h2>The unit reboots</h2>", text)
        end = time.monotonic() + 5
        while not self.systemd.calls and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.systemd.calls, [ARGV["reboot"]])


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class AccessFile(unittest.TestCase):
    """The owner's question: does the unit switch itself off when it has written SMARTSPOT-ACCESS.txt at its first start? It
    does not: it goes on running, and the file says how it is shut down before the card comes out. The stand-in of systemctl is there
    before the controller first starts, so that whatever it runs to write the file is seen."""

    ACCESS = "/boot/firmware/SMARTSPOT-ACCESS.txt"

    def first_start(self, ap=False):
        b = self.b = support.Bench(self, ethernet=True, callsign="N0CALL")
        factory_new(b.dir)
        b.world.cable = not ap
        test_power.boot(b, 1)
        self.first = test_power.Systemd(self, b.world)         # it fails the test for any command that could take a machine down
        self.assertFalse(os.path.lexists(b.dir + self.ACCESS), "a card as the image made it has no such file")
        b.boot()
        test_power.ready(self, b, False)
        return b

    def nothing_off(self):
        b = self.b
        self.assertEqual((self.first.calls, self.systemd.calls), ([], []))
        self.assertEqual([c for c, _ in b.world.calls if any(test_power.DOWN.search(str(w)) for w in c)], [])

    def written(self):
        text = self.b.read(self.ACCESS)
        self.assertTrue(text.startswith("SmartSPOT setup\r\n"), "the file is there")
        return text

    def test_the_first_start_writes_it_and_switches_nothing_off(self):
        b = self.first_start()
        self.written()
        b.until(lambda: b.state == "online" and b.c.net.lan, 30, "online on the cable")
        b.run(600)
        self.written()
        self.nothing_off()
        self.assertEqual(b.state, "online", "it goes on running")
        self.assertIs(b.status()["first_off"], True, "writing the file sets nothing up: Shut down… still needs no code")

    def test_on_the_setup_network_too(self):
        b = self.first_start(ap=True)
        b.until(b.ap_up, 400, "the setup network")
        b.run(600)
        text = self.written()
        self.assertTrue(b.c.net.ident["ssid"] in text and b.c.net.ident["psk"] in text, "what the setup network is")
        self.nothing_off()
        self.assertTrue(b.ap_up(), "it goes on running, with its setup network")

    def test_what_it_says(self):
        b = self.first_start()
        text = self.written()
        self.assertTrue(b.c.net.claim in text, "the setup code is in it")
        words = " ".join(text.split())
        for must in ("Writing this file does not switch the unit off: it goes on running.",
                     "Take its power away, or the card out, only after it was shut down, never while it runs",
                     "Shut down... on the setup page, on your own network or on the setup network.",
                     "As long as nobody has set the unit up, it asks for no setup code: only whether you are sure, Yes or No, "
                     "and nothing is done before the Yes.",
                     "Once the unit has been set up, it asks for the setup code first.",
                     "After the Yes, wait half a minute before you take the power away."):
            self.assertTrue(must in words, "not said: " + must)          # (not the file: the setup code is in it)
        self.assertFalse("(it asks for the setup code)" in words, "the earlier text, wrong for a card that nobody has set up")
        self.assertTrue(text.isascii())
        part = text[text.index("Writing this file"):text.index("Without the setup network")]
        for line in part.split("\r\n"):
            self.assertLessEqual(len(line), 80, "a line of the shut-down part is too long")
            self.assertFalse("\n" in line, "a bare line feed")
        self.nothing_off()

    def test_the_sign_in_page_says_it_by_the_way_it_came(self):
        """The sign-in page says the same of the file, and of switching off what is so on the way it came: on the unit's own network and
        on the setup network Shut down… is on that page; through the HTTPS frontend it is not (Frontend, FreshFront), only under Power
        once signed in, and the page does not name Shut down there at all."""
        said = "The unit writes it at its first start and goes on running: writing it switches nothing off."
        for first in (False, True):
            words = plain(portal.landing("t" * 24, first=first).decode())
            self.assertIn(said, words)
            self.assertIn("Take the card out only after the unit has been shut down, never while it runs: Shut down… on these pages, "
                          "on your own network or on the setup network, asks a unit that nobody has set up yet only whether you are sure, "
                          "Yes or No, and once it has been set up the setup code first; give it half a minute after the Yes.", words)
        for nxt in ("setup", "dashboard"):
            text = portal.landing("t" * 24, nxt=nxt, front=True).decode()
            words = plain(text)
            self.assertIn(said, words)
            self.assertIn("Take the card out only after the unit has been switched off, never while it runs: through this HTTPS frontend "
                          "that is under Power on the System page, once you have signed in; give it half a minute after the Yes.", words)
            for never in (OFF, "off-first", "Shut down", "on these pages", "nobody has set up"):
                self.assertNotIn(never, text)

    def test_written_again_and_after_the_unit_was_set_up(self):
        b = self.first_start()
        b.until(lambda: b.state == "online" and b.c.net.lan, 30, "online on the cable")
        text = self.written()
        os.remove(b.dir + self.ACCESS)
        b.c.net.write_discovery()
        self.assertEqual(self.written(), text, "the same file again")
        self.nothing_off()
        self.assertIs(b.ask({"op": "callsign", "callsign": "ON0TST-HS"})["ok"], True)
        b.run(120)
        self.assertIs(b.status()["first_off"], False, "set up: from now on Shut down… asks for the setup code")
        os.remove(b.dir + self.ACCESS)
        b.c.net.write_discovery()
        self.assertEqual(self.written(), text, "it says both cases, whichever this unit is in")
        self.nothing_off()


if __name__ == "__main__":
    unittest.main()
