#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Port 80 on the unit's normal network: the setup pages for somebody on the
same cable or Wi-Fi network, behind this unit's own setup code. The real
pages over HTTP, as a browser would ask them: the services the controller has
started, on what it wrote for them (Unit), with the real controller behind
its real socket, on a World (sim.py) that stands for the box.

This opens sockets, so it only runs in the tests container without a network
(support.sandbox()). There the container's loopback stands for the unit's
interfaces; test_system.py checks the interfaces themselves, with real ones,
and test_lanctl.py the controller's part. Every code, key and passphrase
here is made up.
"""
import contextlib
import http.client
import io
import os
import re
import socket
import sys
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_units import ed25519                                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import nodeconf, portal, radio                        # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.daemon import Server                          # noqa: E402  pylint: disable=wrong-import-position

LAN_UNIT = "smartspot-setup-lan.service"
AP_UNIT = "smartspot-setup-portal.service"
ETH, WIFI = "192.168.1.50", "192.168.7.23"                         # what the World's LAN and Wi-Fi network give the unit
HOME = {"psk": "correct horse 42", "signal": 70}
ACCESS = "/boot/firmware/SMARTSPOT-ACCESS.txt"


class Unit:
    """What listens on the unit's port 80, as systemd would have it: the services the controller has
    started, each on what the controller wrote for it. A service that was not started does not listen."""

    def __init__(self, bench):
        self.b, self.lan, self.ap, self.logs = bench, None, None, []

    def sync(self):
        units = self.b.world.units
        make = getattr(portal, "Lan", None)
        if units.get(LAN_UNIT) == "active" and make is not None:
            if self.lan is None:
                self.lan = make(self.b.env, port=0, loopback=True, log=self.logs.append)
                self.lan.shared.clock = lambda: self.b.world.now
            self.lan.sync()
        elif self.lan is not None:
            self.lan.close()
            self.lan = None
        if units.get(AP_UNIT) == "active":
            if self.ap is None:
                self.ap = portal.Portal(self.b.env, "127.0.0.1", "lo", port=0)
                self.ap.shared.clock = lambda: self.b.world.now
                threading.Thread(target=self.ap.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        elif self.ap is not None:
            self.ap.shutdown()
            self.ap.server_close()
            self.ap = None

    def port(self, address):
        """The port that stands for port 80 of this address of the unit; None when nothing listens there."""
        if address == "ap":
            return self.ap.server_address[1] if self.ap else None
        for (_iface, addr), srv in (self.lan.listeners.items() if self.lan else ()):
            if addr.split("/")[0] == address:
                return srv.server_address[1]
        return None

    def close(self):
        if self.lan is not None:
            self.lan.close()
        if self.ap is not None:
            self.ap.shutdown()
            self.ap.server_close()


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(unittest.TestCase):
    """A simulated unit with its real pages, and what the tests ask of them (test_dash.py uses it too)."""

    def start(self, cable=True, wifi=None, callsign="N0CALL", conf=""):
        b = self.b = Bench(self, ethernet=True, callsign=callsign, conf=conf)
        b.world.air["Home"] = dict(HOME)
        b.world.cable = cable
        if wifi:
            b.preset_wifi(wifi, b.world.air[wifi]["psk"])
        b.boot()
        self.responses = []
        self.changed = False
        self.unit = Unit(b)
        self.stop = threading.Event()
        self._controller()
        self.addCleanup(self._close)
        return b

    def _controller(self):
        self.server = Server(self.b.env, self.b.c)
        self.stop.clear()
        self.pump = threading.Thread(target=self._pump, daemon=True)
        self.pump.start()

    def _pump(self):
        while not self.stop.is_set():
            if self.server.serve(0.02):
                self.changed = True

    def _stop_controller(self):
        if not self.stop.is_set():
            self.stop.set()
            self.pump.join(5)
            self.server.close()

    def _close(self):
        self.unit.close()
        self._stop_controller()

    def run_for(self, seconds):
        for _ in range(int(seconds)):
            self.b.run(1)
            self.unit.sync()

    def until(self, cond, limit, what):
        n = 0
        self.unit.sync()
        while not cond():
            self.assertLess(n, limit, "%s: not within %d s (state %s: %s)" % (what, limit, self.b.state, self.b.c.fsm.why))
            self.run_for(1)
            n += 1
        return n

    def reachable(self, address):
        self.unit.sync()
        return self.unit.port(address) is not None

    def http(self, method, path, form=None, host="smartspot.local", address=ETH, cookie=None, headers=(), raw=None):
        self.unit.sync()
        port = self.unit.port(address)
        self.assertIsNotNone(port, "nothing listens on port 80 of %s (state %s: %s)" % (address, self.b.state, self.b.c.fsm.why))
        if address == "ap" and host == "smartspot.local":
            host = "127.0.0.1"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            body = raw if raw is not None else (urllib.parse.urlencode(form).encode() if form is not None else None)
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host is not None:
                conn.putheader("Host", host)
            if cookie:
                conn.putheader("Cookie", cookie)
            for k, v in headers:
                conn.putheader(k, v)
            if body is not None:
                conn.putheader("Content-Type", "application/x-www-form-urlencoded")
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            r = conn.getresponse()
            text = r.read().decode("utf-8", "replace")
            got = {k.lower(): v for k, v in r.getheaders()}
        finally:
            conn.close()
        self.responses.append(repr(got) + text)
        if self.changed:
            self.changed = False
            self.b._tick()                          # pylint: disable=protected-access
        self.unit.sync()
        return r.status, got, text

    def token(self, **kw):
        status, _, text = self.http("GET", "/" if kw.get("address") == "ap" else "/setup/", **kw)
        self.assertEqual(status, 200)
        return re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)

    def sign_in(self, code=None, **kw):
        """The cookie of somebody who gave the setup code; '' when they were not let in."""
        _, headers, _ = self.http("POST", "/login", {"token": self.token(**kw), "code": code or self.b.c.net.claim}, **kw)
        return headers.get("set-cookie", "").split(";")[0]

    def flash(self, **kw):
        _, _, text = self.http("GET", "/" if kw.get("address") == "ap" else "/setup/", **kw)
        m = re.search(r"<div class='msg( err)?'>(.*?)</div>", text)
        return (bool(m.group(1)), m.group(2)) if m else None

    def online_on_the_cable(self, **kw):
        b = self.start(**kw)
        self.until(lambda: b.state == "online" and self.reachable(ETH), 30, "the pages on the cable")
        return b


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Web(Pages):
    # ---- a fresh card on a cable ---------------------------------------------------------------------

    def test_a_fresh_card_on_a_cable_answers_on_port_80(self):
        b = self.start()
        took = self.until(lambda: self.reachable(ETH), 30, "port 80 on the cable")
        self.assertLessEqual(took, 15)
        self.assertEqual(nodeconf.callsign(b.env), "", "this card has not been set up")
        self.assertNotIn("smartspotd.service", b.world.units, "the hotspot program runs")
        status, headers, text = self.http("GET", "/setup/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(headers["content-security-policy"], portal.CSP)            # no script before signing in
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "same-origin", "a browser would send the forms of this page with Origin: null")
        self.assertNotIn("<script", text.lower())
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertIn("action=/login>", text)
        self.assertIn("SMARTSPOT-ACCESS.txt", text)
        self.assertIn("plain HTTP", text)
        # by its address too, as the router shows it; and no setup network was needed for any of it
        self.assertEqual(self.http("GET", "/setup/", host=ETH)[0], 200)
        self.assertEqual(self.http("GET", "/setup/", host=ETH + ":80")[0], 200)
        self.assertEqual(self.http("GET", "/setup/", host="SmartSPOT.local.")[0], 200)
        self.assertEqual(self.http("HEAD", "/setup/")[::2], (200, ""))
        self.assertEqual(b.events("ap-up"), [])

    def test_the_page_before_signing_in_tells_nothing_about_the_unit(self):
        b = self.online_on_the_cable(callsign="ON0OWN-HS")
        b.ask({"op": "ssh-add", "key": ed25519(3)})
        _, _, text = self.http("GET", "/setup/")
        for secret in (b.c.net.claim, b.c.net.ident["psk"], b.c.net.ident["ssid"], "ON0OWN", "Home", "SHA256:", "sysop",
                       ETH, "action=/wifi", "action=/callsign", "action=/ssh-add", "C3D4"):
            self.assertNotIn(secret, text)
        for path in ("/status", "/wifi", "/callsign", "/login", "/setup-code", "/index.html", "/..%2f", "/generate_204"):
            status, _, text = self.http("GET", path)
            self.assertEqual((status, text), (404, ""), path)

    def test_only_the_units_own_names_are_answered(self):
        self.online_on_the_cable()
        for host in ("evil.example", "smartspot.local.evil.example", "192.168.1.51", "127.0.0.1", "localhost", "", None,
                     ETH + ":8080", "smartspot", "[::1]", "smartspot.local:99999", "a b"):
            if host == "smartspot":
                continue                # its bare name is its own
            status, headers, text = self.http("GET", "/setup/", host=host)
            self.assertEqual(status, 421, host)
            self.assertNotIn("location", headers)
            self.assertNotIn("Sign in", text)
            self.assertEqual(self.http("POST", "/login", {"token": "x", "code": "x"}, host=host)[0], 403, host)
        self.assertEqual(self.http("GET", "/setup/", host="smartspot")[0], 200)
        # the name mDNS gives a unit when another machine already has its name
        self.assertEqual(self.http("GET", "/setup/", host="smartspot-2.local")[0], 200)
        for host in ("smartspot-2.local.evil.example", "smartspot-.local", "smartspot-2x.local", "xsmartspot-2.local"):
            self.assertEqual(self.http("GET", "/setup/", host=host)[0], 421, host)

    # ---- signing in ------------------------------------------------------------------------------------

    def test_the_setup_code_opens_the_settings(self):
        b = self.online_on_the_cable()
        token = self.token()
        status, headers, _ = self.http("POST", "/login", {"token": token, "code": "abcd-efgh-jkmn"})
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.flash(), (True, "That is not the setup code of this unit"))
        status, headers, _ = self.http("POST", "/login", {"token": token, "code": b.c.net.claim})
        self.assertEqual(status, 303)
        cookie = headers["set-cookie"]
        self.assertRegex(cookie, r"\Asmartspot_setup=[A-Za-z0-9_-]{30,}; Path=/; HttpOnly; SameSite=Strict\Z")
        self.assertNotIn(b.c.net.claim, cookie)
        status, headers, text = self.http("GET", "/setup/", cookie=cookie.split(";")[0])
        self.assertEqual(status, 200)
        for form in ("/wifi", "/callsign", "/ssh-add", "/setup-passphrase", "/setup-code", "/logout"):
            self.assertIn("action=%s>" % form, text)
        self.assertIn("<code>smartspot.local</code> (<code>192.168.1.50</code>", text)
        self.assertIn("The hotspot program starts once it has a callsign", text)
        self.assertIn("off until the first key is added", text)
        self.assertIn("<option value='Home'>Home (70%)</option>", text)
        self.assertEqual(re.findall(r"(?is)<script.*?</script>", text), ["<script>%s</script>" % portal.PICK_JS])
        self.assertEqual(headers["content-security-policy"], portal.PICK_CSP)       # what that is: test_portal.py
        for r in self.responses:
            self.assertNotIn(b.c.net.claim, r, "the setup code in what the pages sent")
            self.assertNotIn(b.c.net.ident["psk"], r)
        # typed in capitals, with spaces: the same code
        self.assertTrue(self.sign_in(b.c.net.claim.upper().replace("-", " ")))

    def test_without_signing_in_nothing_is_changed(self):
        b = self.online_on_the_cable()
        token = self.token()
        forms = {"/callsign": {"callsign": "ON0OWN-HS"}, "/ssh-add": {"key": ed25519(1)},
                 "/wifi": {"ssid": "Home", "psk": HOME["psk"]}, "/setup-passphrase": {"passphrase": "a secret of my own"},
                 "/setup-code": {"code": "a code of my own 1"}, "/forget": {"uuid": "x"}, "/retry": {}, "/logout": {}}
        before = (b.c.net.claim, b.c.net.ident["psk"], b.status()["saved"])
        for path, form in forms.items():
            for cookie in (None, "smartspot_setup=", "smartspot_setup=" + "A" * 32, "other=1; smartspot_setup=x"):
                status, headers, _ = self.http("POST", path, dict(form, token=token), cookie=cookie)
                self.assertEqual(status, 403, (path, cookie))
                self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.http("POST", "/login", {"code": b.c.net.claim})[0], 403, "signing in without the page's token")
        self.assertEqual(nodeconf.callsign(b.env), "")
        self.assertEqual(b.status()["ssh"]["keys"], [])
        self.assertEqual((b.c.net.claim, b.c.net.ident["psk"], b.status()["saved"]), before)
        self.assertNotIn("ssh.service", b.world.enabled)

    def test_a_form_another_site_made_the_browser_send_is_not_taken(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        good = {"token": token, "callsign": "ON0OWN-HS"}
        cases = [
            (dict(good, token=""), ()),                                             # the cookie alone
            ({"callsign": "ON0OWN-HS"}, ()),
            (dict(good, token=self.unit.lan.shared.token), ()),                     # the token of the sign-in page
            (good, (("Origin", "http://evil.example"),)),
            (good, (("Origin", "null"),)),
            (good, (("Origin", "http://192.168.1.50"),)),                           # another name than the one asked
            (good, (("Origin", "https://smartspot.local"),)),
            (good, (("Sec-Fetch-Site", "cross-site"),)),
            (good, (("Sec-Fetch-Site", "same-site"),)),
        ]
        for form, headers in cases:
            self.assertEqual(self.http("POST", "/callsign", form, cookie=cookie, headers=headers)[0], 403, (form, headers))
        self.assertEqual(self.http("POST", "/callsign?token=" + token, {"callsign": "ON0OWN-HS"}, cookie=cookie)[0], 403)
        self.assertEqual(nodeconf.callsign(b.env), "")
        ok = (("Origin", "http://smartspot.local"), ("Sec-Fetch-Site", "same-origin"))
        self.assertEqual(self.http("POST", "/callsign", good, cookie=cookie, headers=ok)[0], 303)
        self.assertEqual(nodeconf.callsign(b.env), "ON0OWN-HS")

    def test_too_many_wrong_codes_from_one_address(self):
        b = self.online_on_the_cable()
        token = self.token()
        said = []
        for i in range(8):
            self.http("POST", "/login", {"token": token, "code": "wrong-code-%04d" % i})
            said.append(self.flash()[1])
        self.assertEqual(said[:5], ["That is not the setup code of this unit"] * 5)
        self.assertEqual(said[5:], ["Too many tries from this address: wait a minute."] * 3)
        self.assertEqual(self.sign_in(), "", "let in while the tries are used up")
        b.world.now += 15
        self.assertTrue(self.sign_in())

    def test_signing_out_and_a_session_that_ends(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        status, headers, _ = self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", cookie=cookie)[2])
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0OWN-HS"}, cookie=cookie)[0], 403)
        # nobody at the page for half an hour: signed out
        cookie = self.sign_in()
        b.world.now += portal.SESSION_IDLE - 5
        self.assertIn("action=/callsign>", self.http("GET", "/setup/", cookie=cookie)[2])
        b.world.now += portal.SESSION_IDLE + 5
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", cookie=cookie)[2])
        # a session is one address's: the same cookie from another machine is nobody
        cookie = self.sign_in()
        sid = cookie.split("=", 1)[1]
        self.assertIsNotNone(self.unit.lan.shared.session(sid, "127.0.0.1"))
        self.assertIsNone(self.unit.lan.shared.session(sid, "192.168.1.99"))
        self.assertIsNone(self.unit.lan.shared.session(sid[:-1], "127.0.0.1"))
        # no more than a handful signed in at once
        for _ in range(portal.MAX_SESSIONS + 3):
            self.unit.lan.shared.sign_in("127.0.0.1")
        self.assertEqual(len(self.unit.lan.shared.sessions), portal.MAX_SESSIONS)

    # ---- the settings, and that they stay ------------------------------------------------------------

    def test_bench_factory_reset_beside_save(self):
        b = self.online_on_the_cable(wifi="Home")
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        self.assertNotIn("Factory reset", self.http("GET", "/setup/", cookie=cookie)[2])
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0OWN-HS"}, cookie=cookie)[0], 303)
        fresh = "[audio]\nalsa_device = plughw:CARD=audiosensepi\nti_output_max = 139\n[radio.main]\nband = auto\nsquelch = 8\n[ctcss]\nannounce = on\n"
        folder = os.path.dirname(b.env.p(radio.FACTORY_RADIO))
        os.makedirs(folder)
        with open(b.env.p(radio.FACTORY_RADIO), "w", encoding="utf-8") as f:
            f.write(radio.radio_sections("[node]\ncallsign = N0CALL\n" + fresh))
        with open(os.path.join(folder, "provisioned"), "w", encoding="utf-8") as f:
            f.write("first")
        with open(b.env.node_conf, "a", encoding="utf-8") as f:
            f.write("[audio]\nti_input = 53\nti_lo_gain = 9\nti_output = 126\n[radio.main]\nband = vhf\n"
                    "freq_rx = 145.0000\nsquelch = 3\n[ctcss]\nannounce = off\n")
        saved = b.tree("/etc/NetworkManager/system-connections")
        identity = (b.read(ACCESS), b.read("/etc/hostname"), b.c.net.claim)
        form = {"token": token}
        start, confirm = "/factory-reset", "/factory-reset-confirm"
        self.assertNotIn("Factory reset", self.http("GET", "/setup/")[2])
        text = self.http("GET", "/setup/", cookie=cookie)[2]
        card = text.split("<h2>Callsign</h2>")[1].split("</section>")[0]
        self.assertIn("Saving starts the hotspot program again.", card)
        self.assertRegex(card, r">Save</button> <button [^>]*formaction=/factory-reset [^>]*>Factory reset</button>")
        self.assertNotIn(b"Factory reset", portal.render(b.status(), token, lan=False))
        for path in (start, confirm):
            self.assertEqual(self.http("POST", path, form)[0], 403)
            self.assertEqual(self.http("POST", path, {"token": "wrong"}, cookie=cookie)[0], 403)
        self.assertEqual(self.http("POST", confirm, form, cookie=cookie)[0], 403)
        status, _, text = self.http("POST", start, form, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Confirm factory reset", text)
        self.assertEqual(nodeconf.callsign(b.env), "ON0OWN-HS")
        self.assertFalse(radio.first_due(b.env))
        form["confirm"] = re.search(r"name=confirm value='([A-Za-z0-9_-]+)'", text).group(1)
        self.assertEqual(self.http("POST", confirm, form, cookie=cookie)[0], 303)
        self.assertEqual(self.http("POST", confirm, form, cookie=cookie)[0], 403)
        self.assertFalse(self.flash(cookie=cookie)[0])
        after = b.read("/etc/smartspotd/smartspotd.conf")
        self.assertEqual(nodeconf.get_key(after, "node", "callsign"), "N0CALL")
        self.assertEqual(nodeconf.get_key(after, "node", "sysop"), "N0CALL")
        self.assertEqual(nodeconf.get_key(after, "reflector", "domain"), "be.svx.link")
        self.assertEqual(radio.radio_sections(after), fresh)
        self.assertTrue(radio.first_due(b.env))
        self.assertEqual(b.read("/usr/local/lib/smartspot-bench/provisioned"), "first")
        self.assertEqual(b.tree("/etc/NetworkManager/system-connections"), saved)
        self.assertEqual((b.read(ACCESS), b.read("/etc/hostname"), b.c.net.claim), identity)

    def test_callsign_ssh_key_and_wifi_from_the_cable_and_they_stay(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        status, headers, _ = self.http("POST", "/callsign", {"token": token, "callsign": " on0own-hs "}, cookie=cookie)
        self.assertEqual((status, headers["location"]), (303, "/setup/"))
        self.assertEqual(self.flash(cookie=cookie), (False, "Callsign saved."))
        self.assertIsNone(self.flash(cookie=cookie), "the message is shown once")
        self.assertIn(["systemctl", "restart", "--no-block", "smartspotd.service"], [c for c, _ in b.world.calls])
        self.assertEqual(self.http("POST", "/ssh-add", {"token": token, "key": ed25519(1)}, cookie=cookie)[0], 303)
        self.assertEqual(self.flash(cookie=cookie), (False, "Key added. The SSH server is on."))
        self.http("POST", "/ssh-add", {"token": token, "key": "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n"}, cookie=cookie)
        self.assertTrue(self.flash(cookie=cookie)[0])
        status, _, text = self.http("POST", "/wifi", {"token": token, "pick": "", "ssid": "Home", "psk": HOME["psk"],
                                                      "country": "be"}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Trying to join Home", text)
        self.assertIn("keeps the network it is on", text)
        self.until(lambda: b.status()["uplink"]["wifi"], 90, "on the Wi-Fi network from the form")
        self.assertTrue(self.reachable(ETH), "the cable page went away for the Wi-Fi try")
        self.assertEqual(b.events("ap-up"), [], "a setup network although the cable works")
        self.until(lambda: self.reachable(WIFI), 10, "the pages on the Wi-Fi address too")
        # read back on the page ...
        text = self.http("GET", "/setup/", cookie=cookie)[2]
        self.assertIn("value='ON0OWN-HS'", text)
        self.assertIn("value='BE'", text)
        self.assertIn("The SSH server is on.", text)
        self.assertRegex(text, r"name=fingerprint value='SHA256:[A-Za-z0-9+/]+'")
        self.assertIn("<span>Home</span>", text)
        # ... and on the card
        self.assertEqual(nodeconf.callsign(b.env), "ON0OWN-HS")
        self.assertEqual(b.world.country, "BE")
        self.assertIn("ssh.service", b.world.enabled)
        files = ["/etc/NetworkManager/system-connections/" + n
                 for n in os.listdir(b.dir + "/etc/NetworkManager/system-connections") if n.startswith("smartspot-wifi-")]
        self.assertEqual(len(files), 1)
        b.assert_secret_only_in(HOME["psk"], files)
        for r in self.responses:
            self.assertNotIn(HOME["psk"], r, "the passphrase in what the pages sent back")
        # switched off and on again: the same code lets in again, and everything is as it was left
        code = b.c.net.claim
        self._close()
        b.c.stop()
        b.world.reboot()
        b.boot()
        self.unit = Unit(b)
        self._controller()
        self.until(lambda: self.reachable(ETH), 30, "the pages after the reboot")
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", cookie=cookie)[2], "signed in across a reboot")
        self.assertEqual(b.c.net.claim, code)
        cookie = self.sign_in()
        text = self.http("GET", "/setup/", cookie=cookie)[2]
        self.assertIn("value='ON0OWN-HS'", text)
        self.assertIn("<span>Home</span>", text)
        self.assertRegex(text, r"name=fingerprint value='SHA256:[A-Za-z0-9+/]+'")
        # and changed again later
        self.http("POST", "/callsign", {"token": self.token(cookie=cookie), "callsign": "OR0Z-HS2"}, cookie=cookie)
        self.assertEqual(nodeconf.callsign(b.env), "OR0Z-HS2")

    def test_a_wrong_wifi_passphrase_from_the_cable_is_said_and_the_page_stays(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        self.assertEqual(self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "not the right one"},
                                   cookie=cookie)[0], 200)
        for _ in range(150):
            self.run_for(1)
            self.assertTrue(self.reachable(ETH), "the cable page went away during a Wi-Fi try")
        self.assertEqual(b.state, "online")
        text = self.http("GET", "/setup/", cookie=cookie)[2]
        self.assertIn("Could not join the Wi-Fi network <b>Home</b>: the passphrase was not accepted.", text)
        self.assertEqual(b.events("ap-up"), [])
        self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "short"}, cookie=cookie)
        self.assertTrue(self.flash(cookie=cookie)[0])
        for r in self.responses:
            self.assertNotIn("not the right one", r)

    def test_a_setup_code_of_ones_own_from_the_page(self):
        b = self.online_on_the_cable()
        old = b.c.net.claim
        cookie, other = self.sign_in(), self.sign_in()
        token = self.token(cookie=cookie)
        self.http("POST", "/setup-code", {"token": token, "code": "tooshort"}, cookie=cookie)
        self.assertTrue(self.flash(cookie=cookie)[0])
        self.assertEqual(self.http("POST", "/setup-code", {"token": token, "code": "A Code Of My Own 77"}, cookie=cookie)[0], 303)
        self.assertEqual(self.flash(cookie=cookie), (False, "The setup code was changed."))
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", cookie=other)[2], "the others were not signed out")
        self.assertEqual(self.sign_in(old), "")
        self.assertTrue(self.sign_in("A Code Of My Own 77"))
        self.assertIn("A Code Of My Own 77", b.read(ACCESS))
        # the page cannot have one made and shown
        self.http("POST", "/setup-code", {"token": token, "code": "", "new": "1", "show": "1"}, cookie=cookie)
        self.assertTrue(self.flash(cookie=cookie)[0])
        for r in self.responses:
            self.assertNotIn("A Code Of My Own 77", r)
            self.assertNotIn(old, r)

    # ---- Wi-Fi, no network at all, and the way between -------------------------------------------------

    def test_a_unit_on_a_wifi_network_it_knows_answers_there(self):
        b = self.start(cable=False, wifi="Home")
        self.until(lambda: b.state == "online" and self.reachable(WIFI), 90, "the pages on the Wi-Fi network")
        self.assertEqual(b.events("ap-up"), [])
        self.assertFalse(self.reachable(ETH))
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", address=WIFI)[2])
        self.assertEqual(self.http("GET", "/setup/", address=WIFI, host=WIFI)[0], 200)
        self.assertEqual(self.http("GET", "/setup/", address=WIFI, host=ETH)[0], 421)
        cookie = self.sign_in(address=WIFI)
        token = self.token(cookie=cookie, address=WIFI)
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0OWN-HS"}, cookie=cookie,
                                   address=WIFI)[0], 303)
        self.assertEqual(nodeconf.callsign(b.env), "ON0OWN-HS")

    def test_without_any_network_the_setup_network_and_its_open_pages_as_before(self):
        b = self.start(cable=False)
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        self.assertFalse(self.reachable(ETH) or self.reachable(WIFI))
        self.assertEqual(self.unit.lan.listeners, {}, "something listens on a normal network that is not there")
        self.assertIn("inet smartspot_setup", b.world.nft)
        # who is on the setup network has its passphrase: no code is asked, as before
        status, _, text = self.http("GET", "/", address="ap")
        self.assertEqual(status, 200)
        self.assertIn("You are on <b>SmartSPOT-Setup-C3D4</b>", text)
        self.assertNotIn("action=/login", text)
        self.assertNotIn("action=/setup-code", text)
        # a phone's own check leads to the page, as before
        status, headers, _ = self.http("GET", "/generate_204", address="ap", host="connectivitycheck.gstatic.com")
        self.assertEqual((status, headers["location"]), (302, "http://127.0.0.1/"))
        token = self.token(address="ap")
        # a browser says where a form comes from when the page lets it, and that is asked for here too
        self.assertEqual(self.http("GET", "/", address="ap")[1]["referrer-policy"], "same-origin")
        for origin in ("null", "http://evil.example", "http://192.168.249.1", "https://127.0.0.1"):
            self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0OWN-HS"}, address="ap",
                                       headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(nodeconf.callsign(b.env), "")
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0OWN-HS"}, address="ap",
                                   headers=(("Origin", "http://127.0.0.1"), ("Sec-Fetch-Site", "same-origin")))[0], 303)
        self.assertEqual(self.http("POST", "/login", {"token": token, "code": b.c.net.claim}, address="ap")[0], 404)
        self.assertEqual(self.http("POST", "/setup-code", {"token": token, "code": "a code of my own 1"}, address="ap")[0], 404)
        # a wrong passphrase: the setup network comes back and says why
        self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "not the right one"}, address="ap")
        self.until(lambda: not b.ap_up(), 10, "the setup network to go away for the try")
        self.until(lambda: b.ap_up() and self.reachable("ap"), 120, "the setup network again")
        self.assertIn("the passphrase was not accepted", self.http("GET", "/", address="ap")[2])
        # the right one: on the Wi-Fi network, where the pages ask for the code
        token = self.token(address="ap")
        text = self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": HOME["psk"]}, address="ap")[2]
        self.assertIn("<code>smartspot.local</code>", text)
        self.assertIn("setup code", text)
        self.until(lambda: b.state == "online" and self.reachable(WIFI), 90, "the pages on the Wi-Fi network")
        self.assertFalse(b.ap_up() or self.reachable("ap"))
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", address=WIFI)[2])
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "OR0Z-HS2"}, address=WIFI)[0], 403)
        self.assertEqual(nodeconf.callsign(b.env), "ON0OWN-HS")

    def test_there_is_always_a_way_in_while_links_come_and_go(self):
        b = self.start(wifi="Home")
        self.until(lambda: self.reachable(ETH) and self.reachable(WIFI), 90, "both")
        longest = {"gap": 0, "now": 0}

        def step(seconds, expect=None):
            for _ in range(int(seconds)):
                self.run_for(1)
                # a usable network without its pages, or the setup network without its pages
                lost = (b.usable() and not self.unit.lan.listeners) or (b.ap_up() and not self.reachable("ap"))
                longest["now"] = longest["now"] + 1 if lost else 0
                longest["gap"] = max(longest["gap"], longest["now"])
            if expect:
                self.assertEqual((self.reachable(ETH), self.reachable(WIFI), self.reachable("ap")), expect,
                                 "cable, Wi-Fi, setup network (state %s)" % b.state)

        b.world.cable = False
        step(20, (False, True, False))                      # the cable pulled: still there on Wi-Fi
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/", address=WIFI)[2])
        del b.world.air["Home"]                             # and the Wi-Fi network goes too
        self.until(lambda: self.reachable("ap"), 400, "the setup network once nothing is left")
        self.assertEqual(self.http("GET", "/", address="ap")[0], 200)
        self.assertEqual(self.unit.lan.listeners, {})
        b.world.cable = True                                # a cable again
        self.until(lambda: self.reachable(ETH), 30, "the pages on the cable")
        step(30, (True, False, False))
        self.assertIn("<h2>Sign in</h2>", self.http("GET", "/setup/")[2])
        b.world.eth_address = "192.168.1.77/24"             # the router gives another address
        step(10)
        self.assertFalse(self.reachable(ETH))
        self.assertEqual(self.http("GET", "/setup/", address="192.168.1.77", host="192.168.1.77")[0], 200)
        self.assertEqual(self.http("GET", "/setup/", address="192.168.1.77", host=ETH)[0], 421)
        step(600)
        self.assertLessEqual(longest["gap"], 2 * b.c.cfg["tick"], "a network without its pages for too long")
        self.assertTrue(self.reachable("192.168.1.77"))

    # ---- without the hotspot program -------------------------------------------------------------------

    def test_the_pages_do_not_need_the_hotspot_program(self):
        b = self.online_on_the_cable(callsign="ON0OWN-HS")
        cookie = self.sign_in()
        self.assertIn("The hotspot program does not run.", self.http("GET", "/setup/", cookie=cookie)[2])
        b.world.units["smartspotd.service"] = "failed"      # no radio board: it gave up
        status, _, text = self.http("GET", "/setup/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("The hotspot program did not start, or stopped with an error. These pages work without it", text)
        token = self.token(cookie=cookie)
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "OR0Z-HS2"}, cookie=cookie)[0], 303)
        self.assertEqual(nodeconf.callsign(b.env), "OR0Z-HS2")
        b.world.units["smartspotd.service"] = "active"
        self.assertIn("The hotspot program runs.", self.http("GET", "/setup/", cookie=cookie)[2])
        self.assertEqual(b.status()["hotspot"], "active")

    def test_the_controller_does_not_answer(self):
        self.online_on_the_cable()
        cookie = self.sign_in()
        self._stop_controller()
        status, _, text = self.http("GET", "/setup/")
        self.assertEqual(status, 200)                       # how to sign in is still said
        self.assertIn("<h2>Sign in</h2>", text)
        status, _, text = self.http("GET", "/setup/", cookie=cookie)
        self.assertEqual(status, 503)
        self.assertIn("busy", text)
        self.http("POST", "/login", {"token": self.token(), "code": "abcd-efgh-jkmn"})
        self.assertEqual(self.flash(), (True, "The unit did not answer. Try again in a moment."))

    def test_nothing_a_client_sends_is_written_down(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        token = self.token(cookie=cookie)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            self.http("POST", "/login", {"token": self.token(), "code": "typed-or-not-12345"})
            self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "short-12345"}, cookie=cookie)
            self.http("POST", "/setup-code", {"token": token, "code": "a new code 12345"}, cookie=cookie)
            self.http("GET", "/secret-in-a-path-12345")
            self.http("GET", "/setup/", host="name-12345.example")
            self.http("POST", "/callsign", raw=b"\xff\xfe", cookie=cookie)
            with socket.create_connection(("127.0.0.1", self.unit.port(ETH)), timeout=5) as s:
                s.sendall(b"NOT HTTP AT ALL logged-or-not-12345\r\n\r\n")
                s.recv(4096)
        self.assertEqual(err.getvalue(), "")
        for line in b.logs + self.unit.logs:
            self.assertNotIn("12345", line)
            self.assertNotIn(b.c.net.claim, line)

    def test_switched_off_in_the_settings_nothing_listens(self):
        b = self.start(conf="lan_portal = no\n")
        self.until(lambda: b.state == "online", 30, "online on the cable")
        self.run_for(60)
        self.assertFalse(self.reachable(ETH))
        self.assertIsNone(self.unit.lan)


if __name__ == "__main__":
    unittest.main()
