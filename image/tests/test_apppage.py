#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""/app/ on port 80 of the unit's normal network: the hotspot from a phone or a
computer, with the microphone and the speaker of that in the place of a radio.

The real pages over HTTP and their real WebSocket relay, as in test_dash.py
(whose unit this uses), with stand-ins for the hotspot program's control port and
for its radio socket (test_radio.py). They key nothing; there is no radio here.
Who gets the key, and who does not, is the hotspot program's: tests/radio/test_remote.c.

What is asked: that the page and its files are there for anybody, and nothing
else is by that way; that nobody hears or talks, or changes anything, without the
setup code; what the sign-in of the page answers, how often it may be tried and
from where; that a session's sound ends with the session, also while it flows;
the HTTPS frontend; the setup network without any of it. And of the page's own
files: that the unit, the service worker and the directory have the same ones.

This opens sockets, so it only runs in the tests container without a network
(support.sandbox()). Every code, callsign and password here is made up.
"""
import json
import os
import re
import socket
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
import test_radio                                                  # noqa: E402  pylint: disable=wrong-import-position
from support import sandbox                                        # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apppage, dash, portal                  # noqa: E402  pylint: disable=wrong-import-position

APP = "/app/"
SIGN = "/app/signin"
RADIO = "/dashboard/radio"
OWN = {name: ("stand-in for %s\n" % path).encode() for name, (path, _) in apppage.FILES.items()}
SOURCE_APP = os.path.join(test_dash.SOURCE_WEB, "app")
HERE = (("Origin", "http://smartspot.local"), ("Sec-Fetch-Site", "same-origin"))


class Fixture(test_dash.Fixture):
    """A unit that has the page's files, and a stand-in for its radio."""

    def app_unit(self, **kw):
        b = self.unit(**kw)
        self.files(b)
        test_radio.card(self, b)
        if kw.get("ready", True):
            self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        return b

    def files(self, b):
        os.makedirs(b.env.p(dash.WEB_ROOT + "/app"))
        for name, data in OWN.items():
            with open(b.env.p(dash.WEB_ROOT + "/" + apppage.FILES[name][0]), "wb") as f:
                f.write(data)

    def read(self):
        with open(self.b.env.node_conf, encoding="utf-8") as f:
            return f.read()

    def enter(self, code=None, headers=HERE, **kw):
        """The sign-in of the page: (status, what it answered, the cookie or '', the whole Set-Cookie)."""
        status, got, text = self.http("POST", SIGN, {"code": self.b.c.net.claim if code is None else code}, headers=headers, **kw)
        whole = got.get("set-cookie", "")
        return status, (json.loads(text) if text else None), whole.split(";")[0], whole

    def do(self, op, cookie, token, data=None, headers=HERE, **kw):
        status, _, text = self.http("POST", RADIO, {"token": token, "op": op, "data": json.dumps(data or {})}, cookie=cookie, headers=headers, **kw)
        return status, (json.loads(text) if text.startswith("{") else None)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Page(Fixture):
    # ---- the page itself ----------------------------------------------------------------------------

    def test_the_page_and_its_files_are_there_for_anybody(self):
        self.app_unit()
        status, headers, text = self.http("GET", "/app")
        self.assertEqual((status, headers["location"], text), (308, APP, ""))
        for name, (_, ctype) in apppage.FILES.items():
            status, headers, text = self.http("GET", APP + name)
            self.assertEqual((status, text.encode(), headers["content-type"]), (200, OWN[name], ctype), name)
            self.assertNotIn("set-cookie", headers)
            self.assertEqual((headers["cache-control"], headers["x-content-type-options"], headers["referrer-policy"]), ("no-store", "nosniff", "same-origin"))
            csp = headers["content-security-policy"]        # with every file: the service worker goes by the one its own file came with
            for part in ("default-src 'none'", "script-src 'self';", "worker-src 'self';", "manifest-src 'self';", "style-src 'self';", "form-action 'self'",
                         "connect-src 'self' ws://smartspot.local wss://smartspot.local;", "base-uri 'none'", "frame-ancestors 'none'"):
                self.assertIn(part, csp, name)
            for bad in ("unsafe", "https:", "http:", "*", "blob:"):
                self.assertNotIn(bad, csp, "the page may run or ask something that is not this unit's")
        self.assertEqual((self.hot.lines, self.backend.passed_on()), ([], []), "looking at the page asked the hotspot program something")

    def test_nothing_else_is_there(self):
        b = self.app_unit()
        os.symlink(b.env.node_conf, b.env.p(dash.WEB_ROOT + "/app/secret.js"))
        with open(b.env.p(dash.WEB_ROOT + "/app/notes.js"), "w", encoding="ascii") as f:
            f.write("not one of the page's files\n")
        for path in ("index.html", "notes.js", "secret.js", "../index.html", "../../../../etc/smartspotd/smartspotd.conf", "%2e%2e/app.js", "app.js/", "/app.js",
                     "signin", "ws", "radio", "session", "x"):
            self.assertEqual(self.http("GET", APP + path)[::2], (404, ""), path)
        os.remove(b.env.p(dash.WEB_ROOT + "/app/app.js"))
        os.symlink(b.env.node_conf, b.env.p(dash.WEB_ROOT + "/app/app.js"))
        self.assertEqual(self.http("GET", APP + "app.js")[::2], (404, ""), "a link in the place of a file was followed")
        self.assertEqual(self.http("GET", APP + "app.js", host="evil.example")[0], 421)

    def test_the_page_is_there_while_the_hotspot_program_is_not(self):
        self.app_unit(ready=False)
        self.assertEqual(self.entry(), (302, "/setup/"))
        self.assertEqual(self.http("GET", APP)[::2], (200, OWN[""].decode()), "it was on the home screen, and says itself what is missing")
        status, a, cookie, _ = self.enter()
        self.assertEqual((status, a["ok"]), (200, True))
        self.assertEqual(self.ws(cookie)[0], 503)

    # ---- who may do something ------------------------------------------------------------------------

    def test_who_is_not_signed_in_neither_hears_nor_talks(self):
        self.app_unit()
        for cookie in (None, "smartspot_setup=" + "A" * 32):
            self.assertEqual(self.ws(cookie)[0], 403, "the way to the hotspot program")
            self.assertEqual(self.http("GET", RADIO, cookie=cookie)[0], 401)
            self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 401)
            for op, data in (("remote", {}), ("listen", {}), ("channel", {"rx": "433.4500", "tx": "433.4500", "wide": False, "tone": "88.5"})):
                for token in ("", "x" * 24, self.token()):
                    self.assertEqual(self.do(op, cookie, token, data)[0], 403, op)
        self.assertEqual((self.hot.lines, self.backend.passed_on(), self.read()), ([], [], self.conf))

    def test_signing_in_on_the_page(self):
        b = self.app_unit()
        status, a, cookie, whole = self.enter()
        self.assertEqual((status, sorted(a), a["ok"]), (200, ["ok", "token"], True))
        self.assertRegex(whole, r"^smartspot_setup=[A-Za-z0-9_-]{20,}; Path=/; HttpOnly; SameSite=Strict$")
        self.assertNotIn(cookie.split("=")[1], json.dumps(a), "the page's script is told what is kept from it")
        # it is the dashboard's session: its token, its WebSocket, its radio, and signing out
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 204)
        self.assertEqual(json.loads(self.http("GET", RADIO, cookie=cookie)[2])["token"], a["token"])
        status, s, _ = self.ws(cookie)
        self.assertEqual(status, 101)
        self.assertEqual(self.do("channel", cookie, a["token"], {"rx": "433.4500", "tx": "433.4500", "wide": False, "tone": "88.5"})[0], 200)
        self.assertEqual(self.hot.asked(), ["channel 433450000 433450000 0 8"])
        self.assertRegex(self.read(), r"\nfreq_rx +=  ?433\.4500")
        self.assertEqual(self.http("POST", "/logout", {"token": a["token"]}, cookie=cookie, headers=HERE)[0], 303)
        self.assertTrue(self.closed(s))
        self.assertEqual(self.do("remote", cookie, a["token"])[0], 403)
        # a program that is no browser says nothing about where it comes from
        self.assertEqual(self.enter(headers=())[0], 200)
        # looking at that address is no sign-in, and the code is never in an address
        self.assertEqual(self.http("GET", SIGN + "?code=" + b.c.net.claim)[0], 404)
        self.assertEqual(self.http("POST", SIGN + "?code=" + b.c.net.claim, {}, headers=HERE)[0], 403)

    def test_a_code_that_is_not_right_and_too_many_of_them(self):
        b = self.app_unit()
        for bad in ("abcd-efgh-jkmn", "", "x" * 4000):
            status, a, cookie, _ = self.enter(bad)
            self.assertEqual((status, a["ok"], cookie), (403, False, ""), bad[:20])
            self.assertIn("setup code", a["error"])
            self.assertNotIn(b.c.net.claim, a["error"])
        n = 3
        while self.enter("abcd-efgh-jkmn")[0] == 403 and n < 40:
            n += 1
        self.assertEqual(n, portal.TRIES[0], "a handful, and then not")
        status, a, cookie, _ = self.enter()             # also with the right one, and by the other door
        self.assertEqual((status, a, cookie), (429, {"ok": False, "error": portal.TOO_MANY}, ""))
        self.assertEqual(self.sign_in(), "", "the tries here and those of the sign-in page are counted apart")
        self.skew += portal.TRIES[1] + 1
        self.assertEqual(self.enter()[0], 200, "a minute later")

    def test_another_site_cannot_sign_a_browser_in(self):
        b = self.app_unit()
        for headers in ((("Origin", "http://evil.example"),), (("Origin", "null"),), (("Origin", "https://smartspot.local"),), (("Sec-Fetch-Site", "cross-site"),)):
            status, _, text = self.http("POST", SIGN, {"code": b.c.net.claim}, headers=headers)
            self.assertEqual((status, text), (403, ""), headers)
        self.assertEqual(self.http("POST", SIGN, {"code": b.c.net.claim}, host="evil.example")[0], 403)
        self.assertEqual(self.enter()[0], 200, "and it cost none of the tries")

    # ---- a session to hear and to talk ----------------------------------------------------------------

    def test_a_number_for_each_session(self):
        self.app_unit()
        _, a, cookie, _ = self.enter()
        status, got = self.do("remote", cookie, a["token"])
        self.assertEqual((status, sorted(got)), (200, ["id", "ok"]))
        self.assertRegex(got["id"], "^[0-9a-f]{32}$")
        self.assertEqual(self.hot.asked(), ["remote " + got["id"]], "the hotspot program has to know it too, and what it is for")
        again = self.do("remote", cookie, a["token"])[1]["id"]
        self.assertNotEqual(again, got["id"])
        self.assertEqual((self.hot.keyed, self.read(), self.backend.cmds), (0, self.conf, []), "this keys and changes nothing")

    def test_signed_out_while_the_number_was_asked_for(self):
        self.app_unit()
        _, a, cookie, _ = self.enter()
        with mock.patch.object(portal.Shared, "alive", return_value=False):
            status, got = self.do("remote", cookie, a["token"])
        self.assertEqual((status, got["ok"]), (400, False))
        self.assertNotIn(self.hot.asked()[-1].split()[1], json.dumps(got), "a number for somebody who is signed out")

    def test_a_hotspot_program_that_has_no_radio_or_is_an_older_one(self):
        self.app_unit()
        _, a, cookie, _ = self.enter()
        self.hot.say["remote"] = {"ok": False, "error": "There is nothing to listen to"}
        self.assertEqual(self.do("remote", cookie, a["token"]), (400, {"ok": False, "error": "There is nothing to listen to"}))
        self.hot.say["remote"] = {"ok": False, "error": "Bad request"}
        status, got = self.do("remote", cookie, a["token"])
        self.assertEqual((status, got["ok"], "has to be started again" in got["error"]), (400, False, True))

    def test_the_sound_ends_with_the_session_also_while_it_flows(self):
        self.app_unit()
        self.backend.close()
        flow = Flow()
        self.addCleanup(flow.close)
        self.control(bind="127.0.0.1:%d" % flow.port)
        _, a, cookie, _ = self.enter()
        status, s, _ = self.ws(cookie)
        self.assertEqual(status, 101)
        said, stop = b"\x82\xb8\x01\x02\x03\x04" + bytes(range(56)), threading.Event()      # a WebSocket frame of 56 bytes, as they come

        def talk():
            while not stop.is_set():
                try:
                    s.sendall(said)
                except OSError:
                    return
                time.sleep(0.005)
        t = threading.Thread(target=talk, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(stop.set)
        got, end = b"", time.monotonic() + 1.5
        while time.monotonic() < end:
            got += s.recv(4096)
        self.assertEqual(got[:len(got) // len(Flow.FRAME) * len(Flow.FRAME)], Flow.FRAME * (len(got) // len(Flow.FRAME)), "the sound came through as something else")
        self.assertGreater(len(got), 50 * len(Flow.FRAME))
        self.assertGreater(len(flow.came), 50 * len(said))
        self.assertEqual(flow.came[:50 * len(said)], said * 50)
        self.http("POST", "/logout", {"token": a["token"]}, cookie=cookie, headers=HERE)
        self.assertTrue(self.over(s, 3.0), "signed out, and the sound goes on")
        self.assertTrue(test_dash.wait(flow.over.is_set, 3.0), "... and what is said goes on to the hotspot program")

    @staticmethod
    def over(s, seconds):
        """closed(), for a connection on which something comes all the time."""
        end = time.monotonic() + seconds
        s.settimeout(seconds)
        try:
            while time.monotonic() < end:
                if not s.recv(4096):
                    return True
        except socket.timeout:
            return False
        except OSError:
            return True
        return False

    # ---- the ways in ----------------------------------------------------------------------------------

    def test_through_the_https_frontend(self):
        # the only way in on which a browser gives its microphone: so a session to talk in is given there too (unlike the output test
        # and the internal parrot, test_radio.py), and only to who is signed in
        port, name = test_dash.Dash.front_port(self), "unit.tail0000.ts.net"
        self.app_unit(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (name, port))
        self.unit.sync()
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        kw, there = {"address": "front", "host": name}, (("Origin", "https://" + name), ("Sec-Fetch-Site", "same-origin"))
        status, headers, text = self.http("GET", APP, **kw)
        self.assertEqual((status, text.encode()), (200, OWN[""]))
        self.assertIn("connect-src 'self' ws://%s wss://%s;" % (name, name), headers["content-security-policy"])
        self.assertEqual(self.enter(headers=HERE, **kw)[0:2], (403, None), "a page of the plain network signs in at the frontend")
        for said in ((), (("Tailscale-User-Login", "owner@example.com"),), (("X-Forwarded-For", "192.168.1.9"),)):
            self.assertEqual(self.do("remote", None, "x" * 24, headers=there + said, **kw)[0], 403, said)
        self.assertEqual(self.hot.asked(), [])
        status, a, cookie, whole = self.enter(headers=there, **kw)
        self.assertEqual((status, a["ok"]), (200, True))
        self.assertRegex(whole, r"; HttpOnly; SameSite=Strict; Secure$")
        status, got = self.do("remote", cookie, a["token"], headers=there, **kw)
        self.assertEqual((status, self.hot.asked()), (200, ["remote " + got["id"]]))
        self.assertEqual(self.ws(cookie, origin="https://" + name, host=name, port=port)[0], 101)
        self.assertEqual(self.enter(headers=there + (("Tailscale-Funnel-Request", "?1"),), **kw)[0], 403, "from the internet")

    def test_the_setup_network_has_none_of_it(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        self.files(b)
        test_radio.card(self, b)
        for path in ("/app", APP, APP + "app.js", APP + "sw.js", SIGN):
            status, headers, text = self.http("GET", path, address="ap")
            self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""), path)
        token = self.token(address="ap")
        status, headers, _ = self.http("POST", SIGN, {"token": token, "code": b.c.net.claim}, address="ap")
        self.assertEqual((status, "set-cookie" in headers), (404, False))
        self.assertIn(self.http("POST", RADIO, {"token": token, "op": "remote", "data": "{}"}, address="ap")[0], (403, 404))
        self.assertEqual(self.hot.lines, [], "something on the setup network reached the hotspot program")


class Flow:
    """A stand-in for the control port that never stops sending sound, and takes whatever comes."""

    FRAME = b"\x82\x30" + bytes(range(48))      # a WebSocket frame of 48 bytes

    def __init__(self):
        self.came, self.over = b"", threading.Event()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        self.sock.close()

    def _run(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        with c:
            head = b""
            while b"\r\n\r\n" not in head:
                more = c.recv(4096)
                if not more:
                    return              # the unit's own look at the port
                head += more
            key = re.search(rb"(?i)sec-websocket-key: *(\S+)", head).group(1).decode()
            c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % dash.accept_of(key)).encode())
            if test_dash.KEY not in head.decode("latin-1"):
                return
            threading.Thread(target=self._send, args=(c,), daemon=True).start()
            try:
                while True:
                    more = c.recv(4096)
                    if not more:
                        break
                    self.came += more
            except OSError:
                pass
            self.over.set()

    def _send(self, c):
        try:
            while not self.over.is_set():
                c.sendall(self.FRAME)
                time.sleep(0.005)
        except OSError:
            pass


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class Files(unittest.TestCase):
    """The page's own files, as they are in the source."""

    def text(self, name):
        with open(os.path.join(SOURCE_APP, name), encoding="utf-8") as f:
            return f.read()

    def test_the_unit_the_worker_and_the_directory_have_the_same_files(self):
        given = {path.split("/", 1)[1] for path, _ in apppage.FILES.values()}
        self.assertEqual(given, set(os.listdir(SOURCE_APP)))
        self.assertEqual({path.split("/", 1)[0] for path, _ in apppage.FILES.values()}, {"app"})
        for name, (path, _) in apppage.FILES.items():
            self.assertEqual(name, "" if path == "app/index.html" else path.split("/", 1)[1])
            self.assertLessEqual(os.path.getsize(os.path.join(test_dash.SOURCE_WEB, path)), dash.MAX_FILE)
        kept = re.findall(r"'([^']+)'", self.text("sw.js").split("const FILES = [", 1)[1].split("]", 1)[0])
        self.assertEqual(set(kept), (set(apppage.FILES) - {"", "sw.js"}) | {"./"}, "the page itself and its files, and not the worker")

    def test_nothing_of_another_machine_and_nothing_the_policy_forbids(self):
        page = self.text("index.html")
        for name in sorted(os.listdir(SOURCE_APP)):
            if not name.endswith(".png"):
                text = self.text(name).replace("http://www.w3.org/2000/svg", "")        # the name of a format: nothing is fetched for it
                for word in ("http://", "https://", "//cdn", "@import", "eval(", "new Function", "importScripts"):
                    self.assertNotIn(word, text, name)
        self.assertNotRegex(page, r"<script(?! src=\"[a-z]+\.js\"></script>)")
        self.assertNotRegex(page, r"<style|\sstyle=|\son[a-z]+=", "the policy takes neither a style nor a script in the page")

    def test_it_is_installable(self):
        m = json.loads(self.text("manifest.webmanifest"))
        self.assertEqual((m["display"], m["start_url"], m["scope"], m["id"]), ("standalone", APP, APP, APP))
        self.assertTrue({"192x192", "512x512"} <= {i["sizes"] for i in m["icons"]})
        for i in m["icons"]:
            self.assertEqual(apppage.FILES[i["src"]][1], i["type"])
        self.assertIn('<link rel="manifest" href="manifest.webmanifest">', self.text("index.html"))


if __name__ == "__main__":
    unittest.main()
