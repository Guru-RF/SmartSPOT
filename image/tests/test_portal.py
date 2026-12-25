# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The setup pages, asked over HTTP as a phone would: the real portal on a
socket, the real controller behind its real control socket, on a World
(sim.py) that stands for the box.

This opens sockets, so it only runs in the tests container without a network
(support.sandbox()); there the portal listens on that container's loopback.
On a real unit it listens on the setup network's address, tied to its
interface; test_system.py checks that part with real interfaces.
"""
import base64
import contextlib
import hashlib
import http.client
import io
import os
import re
import socket
import sys
import threading
import time
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_units import ed25519                                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import nodeconf, portal                       # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.daemon import Server                          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.portal import MAX_BODY, Portal                # noqa: E402  pylint: disable=wrong-import-position

HOME = {"psk": "correct horse 42", "signal": 70}
NASTY = "<b>x</b> & 'q' \"z\""


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(unittest.TestCase):
    def setUp(self):
        b = self.b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.world.air[NASTY] = {"psk": "whatever-1234", "signal": 40}
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        self.responses = []
        self.changed = False
        self.server = Server(b.env, b.c)
        self.stop = threading.Event()
        self.pump = threading.Thread(target=self._pump, daemon=True)
        self.pump.start()
        self.portal = Portal(b.env, "127.0.0.1", "lo", port=0)
        self.port = self.portal.server_address[1]
        threading.Thread(target=self.portal.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self._close)

    def _pump(self):
        while not self.stop.is_set():
            if self.server.serve(0.02):
                self.changed = True

    def _close(self):
        self.portal.shutdown()
        self.portal.server_close()
        self._stop_controller()

    def _stop_controller(self):
        if not self.stop.is_set():
            self.stop.set()
            self.pump.join(5)
            self.server.close()

    def settle(self):
        """What the controller's main loop does after a request that changed something: look again at once."""
        if self.changed:
            self.changed = False
            self.b._tick()                          # pylint: disable=protected-access

    def http(self, method, path, form=None, host="127.0.0.1", raw=None, length=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = raw if raw is not None else (urllib.parse.urlencode(form).encode() if form is not None else None)
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host is not None:
                conn.putheader("Host", host)
            if body is not None:
                conn.putheader("Content-Type", "application/x-www-form-urlencoded")
                conn.putheader("Content-Length", str(len(body)) if length is None else length)
            conn.endheaders(body)
            r = conn.getresponse()
            text = r.read().decode("utf-8", "replace")
            headers = {k.lower(): v for k, v in r.getheaders()}
        finally:
            conn.close()
        self.responses.append(repr(headers) + text)
        self.settle()
        return r.status, headers, text

    def token(self):
        status, _, text = self.http("GET", "/")
        self.assertEqual(status, 200)
        return re.search(r"name=token value='([A-Za-z0-9_-]{20,})'", text).group(1)

    def flash(self):
        """The message on the page after a form was sent."""
        _, _, text = self.http("GET", "/")
        m = re.search(r"<div class='msg( err)?'>(.*?)</div>", text)
        return (bool(m.group(1)), m.group(2)) if m else None

    # ---- the page --------------------------------------------------------------------------------

    def test_system_is_as_wide_as_the_dashboard_and_the_small_pages_are_not(self):
        with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "../../web/style.css"), encoding="utf-8") as f:
            css = f.read()
        body = css.split("\nbody {", 1)[1].split("}", 1)[0]
        self.assertIn("max-width: 1100px;", body)
        self.assertIn("padding: 16px;", body)
        self.assertIn("@media (max-width: 560px) {\n  body { padding: 10px; }", css)
        self.assertIn("main.wide{max-width:1100px;padding:16px}", portal.CSS)
        self.assertIn("html { scrollbar-gutter: stable; }", css)        # one of them scrolls, the other may not
        self.assertIn("html{scrollbar-gutter:stable}", portal.CSS)
        self.assertIn("@media (max-width:560px){main.wide{padding:10px}}", portal.CSS)
        st = self.b.c.status()
        self.assertIn(b"<main class=wide>", portal.render(st, "t", lan=True, why=""))
        for small in (portal.render(st, "t"), portal.landing("t"), portal.landing("t", nxt="dashboard"), portal.unavailable("off"), portal.page("x", "")):
            self.assertIn(b"<main><header>", small)

    def test_the_page(self):
        status, headers, text = self.http("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        # one script, next to the list of networks, and a policy under which the browser runs what is there and nothing else
        scripts = re.findall(r"(?is)<script.*?</script>", text)
        self.assertEqual(scripts, ["<script>%s</script>" % portal.PICK_JS])
        digest = base64.b64encode(hashlib.sha256(scripts[0][len("<script>"):-len("</script>")].encode()).digest()).decode()
        self.assertEqual(headers["content-security-policy"], portal.CSP + "; script-src 'sha256-%s'" % digest)
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "same-origin")
        self.assertEqual(headers["server"].strip(), "smartspot-setup")
        self.assertIn("You are on <b>SmartSPOT-Setup-C3D4</b>", text)
        self.assertIn("<option value='Home'>Home (70%)</option>", text)
        self.assertIn("The hotspot program starts once it has a callsign", text)
        self.assertIn("off until the first key is added", text)
        for form in ("/wifi", "/callsign", "/ssh-add", "/setup-passphrase"):
            self.assertIn("action=%s>" % form, text)
        # the passphrase of the setup network itself is not on the pages: who is here, has it
        self.assertNotIn(self.b.c.net.ident["psk"], text)

    def test_what_comes_from_outside_is_shown_as_text(self):
        _, _, text = self.http("GET", "/")
        self.assertNotIn("<b>x</b>", text)
        self.assertIn("&lt;b&gt;x&lt;/b&gt; &amp; &#x27;q&#x27; &quot;z&quot;", text)
        token = self.token()
        self.http("POST", "/callsign", {"token": token, "callsign": "<i>ON6</i>"})
        err, text = self.flash()
        self.assertTrue(err)
        self.assertNotIn("<i>", text)

    def test_a_script_only_where_the_list_of_networks_is(self):
        token = self.token()
        self.b.c.net.scan = {}                      # nothing seen in the air
        status, headers, text = self.http("GET", "/")
        self.assertEqual((status, "id=pick" in text, "id=ssid name=ssid" in text), (200, False, True))
        pages = [(headers, text), self.http("GET", "/generate_204")[1:], self.http("POST", "/callsign", {"token": "x"})[1:],
                 self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": HOME["psk"]})[1:]]
        self.assertIn("Trying to join Home", pages[-1][1])
        for headers, text in pages:
            self.assertNotIn("<script", text.lower())
            self.assertEqual(headers["content-security-policy"],
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")

    def test_head(self):
        status, headers, text = self.http("HEAD", "/")
        self.assertEqual((status, text), (200, ""))
        self.assertGreater(int(headers["content-length"]), 1000)

    # ---- a phone that looks whether it is on the internet -----------------------------------------

    def test_every_other_name_and_page_leads_to_the_setup_page(self):
        probes = (("connectivitycheck.gstatic.com", "/generate_204"), ("captive.apple.com", "/hotspot-detect.html"),
                  ("www.msftconnecttest.com", "/connecttest.txt"), ("detectportal.firefox.com", "/canonical.html"),
                  ("example.org", "/"), ("127.0.0.1", "/anything?x=1"), ("127.0.0.1", "/wifi"), ("", "/"), (None, "/"),
                  ("127.0.0.1:8080", "/"), ("evil.example", "/?token=x"))
        for host, path in probes:
            with self.subTest(host=host, path=path):
                status, headers, text = self.http("GET", path, host=host)
                self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""))
        self.assertEqual(self.http("GET", "/", host="127.0.0.1:80")[0], 200)

    # ---- forms -----------------------------------------------------------------------------------

    def test_a_form_needs_the_token_of_the_page_and_this_units_address(self):
        token = self.token()
        good = {"token": token, "callsign": "ON0OWN-HS"}
        self.assertEqual(self.http("POST", "/callsign", {"callsign": "ON0OWN-HS"})[0], 403)
        self.assertEqual(self.http("POST", "/callsign", dict(good, token="x" * len(token)))[0], 403)
        self.assertEqual(self.http("POST", "/callsign", dict(good, token=""))[0], 403)
        self.assertEqual(self.http("POST", "/callsign?token=" + token, {"callsign": "ON0OWN-HS"})[0], 403)
        for host in ("evil.example", "smartspot.local", "", None, "127.0.0.1:8080"):
            self.assertEqual(self.http("POST", "/callsign", good, host=host)[0], 403, host)
        self.assertEqual(nodeconf.callsign(self.b.env), "", "a form without token or from elsewhere was taken")
        self.assertEqual(self.http("POST", "/no-such-form", {"token": token})[0], 404)
        self.assertEqual(self.http("POST", "/callsign", good)[0], 303)
        self.assertEqual(nodeconf.callsign(self.b.env), "ON0OWN-HS")

    def test_what_is_too_much_or_not_a_form(self):
        token = self.token()
        self.assertEqual(self.http("POST", "/callsign", raw=b"x" * 10, length=str(MAX_BODY + 1))[0], 413)
        self.assertEqual(self.http("POST", "/callsign", raw=b"x", length="-5")[0], 413)
        self.assertEqual(self.http("POST", "/callsign", raw=b"x", length="many")[0], 413)
        self.assertEqual(self.http("POST", "/callsign", raw=b"token=\xff\xfe&callsign=X")[0], 400)
        many = "&".join("f%d=1" % i for i in range(40)) + "&token=" + token
        self.assertEqual(self.http("POST", "/callsign", raw=many.encode())[0], 400)
        big = urllib.parse.urlencode({"token": token, "key": "k" * (MAX_BODY - 200)}).encode()
        self.assertEqual(self.http("POST", "/ssh-add", raw=big)[0], 303)        # as large as it may be: refused as a key
        self.assertTrue(self.flash()[0])
        self.assertEqual(nodeconf.callsign(self.b.env), "")

    def test_callsign(self):
        token = self.token()
        status, headers, _ = self.http("POST", "/callsign", {"token": token, "callsign": " on0own-hs "})
        self.assertEqual((status, headers["location"]), (303, "http://127.0.0.1/"))
        self.assertEqual(self.flash(), (False, "Callsign saved."))
        self.assertIsNone(self.flash(), "the message is shown once")
        self.assertEqual(nodeconf.callsign(self.b.env), "ON0OWN-HS")
        self.assertIn(["systemctl", "restart", "--no-block", "smartspotd.service"], [c for c, _ in self.b.world.calls])
        self.assertIn("value='ON0OWN-HS'", self.http("GET", "/")[2])
        self.http("POST", "/callsign", {"token": token, "callsign": "N0CALL"})
        err, text = self.flash()
        self.assertTrue(err)
        self.assertIn("callsign", text.lower())
        self.assertEqual(nodeconf.callsign(self.b.env), "ON0OWN-HS")

    def test_ssh_key(self):
        token = self.token()
        self.assertEqual(self.http("POST", "/ssh-add", {"token": token, "key": ed25519(1) + "\r\n"})[0], 303)
        self.assertEqual(self.flash(), (False, "Key added. The SSH server is on."))
        text = self.http("GET", "/")[2]
        fp = re.search(r"name=fingerprint value='(SHA256:[A-Za-z0-9+/]+)'", text).group(1)
        self.assertIn("The SSH server is on.", text)
        self.assertIn("ssh.service", self.b.world.enabled)
        self.http("POST", "/ssh-add", {"token": token, "key": "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n"})
        self.assertTrue(self.flash()[0])
        self.assertEqual(self.http("POST", "/ssh-remove", {"token": token, "fingerprint": fp})[0], 303)
        self.assertEqual(self.flash(), (False, "Key removed."))
        self.assertNotIn(fp, self.http("GET", "/")[2])

    def test_joining_a_network(self):
        b = self.b
        token = self.token()
        status, _, text = self.http("POST", "/wifi", {"token": token, "pick": "Home", "ssid": "", "psk": HOME["psk"],
                                                    "country": "be"})
        self.assertEqual(status, 200)
        self.assertIn("Trying to join Home", text)
        self.assertIn("smartspot.local", text)
        b.until(lambda: b.state == "online", 60, "online on the network from the form")
        self.assertFalse(b.ap_up())
        self.assertEqual(b.world.country, "BE")
        files = ["/etc/NetworkManager/system-connections/" + n
                 for n in os.listdir(b.dir + "/etc/NetworkManager/system-connections") if n.startswith("smartspot-wifi-")]
        self.assertEqual(len(files), 1)
        b.assert_secret_only_in(HOME["psk"], files)
        for r in self.responses:
            self.assertNotIn(HOME["psk"], r, "the passphrase in what the pages sent back")

    def test_which_name_counts_the_typed_or_the_picked_one(self):
        token = self.token()
        for form, name in (({"pick": " Edge ", "ssid": ""}, " Edge "),              # picked, in a browser that runs no script
                           ({"pick": " Edge "}, " Edge "),                          # picked, with PICK_JS
                           ({"pick": "Home", "ssid": " Typed "}, "Typed"), ({"pick": "", "ssid": "Typed"}, "Typed")):
            status, _, text = self.http("POST", "/wifi", dict(form, token=token, psk=HOME["psk"]))
            self.assertEqual(status, 200)
            self.assertIn("<h2>Trying to join %s</h2>" % name, text, form)
        self.assertEqual(self.http("POST", "/wifi", {"token": token, "pick": "", "psk": HOME["psk"]})[0], 303)
        self.assertEqual(self.flash(), (True, "Give the name of the Wi-Fi network (the SSID)"))

    def test_a_wrong_passphrase_comes_back_with_the_reason(self):
        b = self.b
        token = self.token()
        self.assertEqual(self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "not the right one"})[0], 200)
        b.until(lambda: b.state == "joining", 5, "joining")
        b.until(b.ap_up, 120, "the setup network again")
        text = self.http("GET", "/")[2]
        self.assertIn("Could not join the Wi-Fi network <b>Home</b>: the passphrase was not accepted.", text)
        for r in self.responses:
            self.assertNotIn("not the right one", r)
        # a passphrase that cannot be one is refused at once, and the setup network stays
        self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "short"})
        err, text = self.flash()
        self.assertTrue(err)
        self.assertNotIn("short", text.replace("too short", ""))
        self.assertTrue(b.ap_up())

    def test_known_networks_forget_and_retry(self):
        b = self.b
        token = self.token()
        self.http("POST", "/wifi", {"token": token, "ssid": "Cabin", "psk": "a place far away", "keep": "1"})
        b.until(lambda: not b.ap_up(), 10, "the setup network to go away for the try")
        b.until(b.ap_up, 120, "the setup network again")
        text = self.http("GET", "/")[2]
        self.assertIn("Could not join the Wi-Fi network <b>Cabin</b>: the network is not in range.", text)
        self.assertIn("<span>Cabin <span class=note>(never joined yet)</span></span>", text)
        self.assertIn("tries the Wi-Fi networks it knows again by itself", text)
        uuid = re.search(r"name=uuid value='([0-9a-f-]{36})'", text).group(1)
        self.assertEqual(self.http("POST", "/retry", {"token": token})[0], 303)
        b.until(lambda: not b.ap_up(), 10, "the setup network to go away for the try")
        b.until(b.ap_up, 120, "the setup network again")
        self.assertFalse(self.flash()[0])
        self.assertEqual(self.http("POST", "/forget", {"token": token, "uuid": uuid})[0], 303)
        self.assertEqual(self.flash(), (False, "Forgotten."))
        self.assertNotIn("Cabin", self.http("GET", "/")[2])
        self.http("POST", "/forget", {"token": token, "uuid": "../../etc/passwd"})
        self.assertTrue(self.flash()[0])

    def test_the_setup_networks_own_passphrase(self):
        b = self.b
        token = self.token()
        old = b.c.net.ident["psk"]
        self.assertEqual(self.http("POST", "/setup-passphrase", {"token": token, "passphrase": "a secret of my own"})[0], 303)
        self.assertFalse(self.flash()[0])
        self.assertEqual(b.c.state.get("ap")["psk"], "a secret of my own")
        self.http("POST", "/setup-passphrase", {"token": token, "passphrase": "tooshort"})
        self.assertTrue(self.flash()[0])
        # the pages cannot have a new one made and sent back: only root, through the helper, can
        self.http("POST", "/setup-passphrase", {"token": token, "passphrase": "", "new": "1"})
        self.assertTrue(self.flash()[0])
        self.assertEqual(b.c.state.get("ap")["psk"], "a secret of my own")
        for r in self.responses:
            self.assertNotIn("a secret of my own", r)
            self.assertNotIn(old, r)

    # ---- the portal as a service -------------------------------------------------------------------

    def test_being_here_keeps_the_setup_network_up(self):
        b = self.b
        b.preset_wifi("Elsewhere", "somewhere-else-1")     # a known network: the unit would go and look for it
        b.run(30)
        self.assertIsNone(b.c.net.portal_seen, "nobody has been on the pages yet")
        self.http("GET", "/")
        self.assertEqual(b.c.net.portal_seen, b.world.now)
        self.http("GET", "/generate_204", host="connectivitycheck.gstatic.com")     # a phone's own check is nobody
        b.run(9)
        self.assertEqual(b.c.net.portal_seen, b.world.now - 9)

    def test_the_controller_does_not_answer(self):
        self._stop_controller()
        status, _, text = self.http("GET", "/")
        self.assertEqual(status, 503)
        self.assertIn("busy", text)

    def test_nothing_a_client_sends_is_written_down(self):
        token = self.token()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            self.http("POST", "/wifi", {"token": token, "ssid": "Home", "psk": "short"})
            self.http("POST", "/wifi", {"token": "wrong", "ssid": "Home", "psk": "logged-or-not-12345"})
            self.http("GET", "/secret-in-a-path-12345")
            self.http("POST", "/callsign", raw=b"\xff\xfe")
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                s.sendall(b"NOT HTTP AT ALL logged-or-not-12345\r\n\r\n")
                s.recv(4096)
        self.assertEqual(err.getvalue(), "")
        for line in self.b.logs:
            self.assertNotIn("12345", line)

    def test_no_more_than_a_dozen_at_once(self):
        idle = [socket.create_connection(("127.0.0.1", self.port), timeout=5) for _ in range(12)]
        try:
            deadline = time.monotonic() + 5
            got = None
            while time.monotonic() < deadline:
                with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                    try:
                        s.sendall(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                        got = s.recv(4096)
                    except OSError:
                        got = b""
                if got == b"":
                    break
                time.sleep(0.05)
            self.assertEqual(got, b"", "a thirteenth visitor was served while twelve wait")
        finally:
            for s in idle:
                s.close()
        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline and status != 200:
            try:
                status = self.http("GET", "/")[0]
            except (OSError, http.client.HTTPException):
                time.sleep(0.05)
        self.assertEqual(status, 200, "the pages did not come back after the twelve left")


if __name__ == "__main__":
    unittest.main()
