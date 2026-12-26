#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""One entry on port 80 of the unit's normal network: the dashboard when it
can be shown, the setup page otherwise, both behind this unit's setup code.

The real pages over HTTP and their real WebSocket relay, as in test_lan.py
(whose simulated unit this uses), with a stand-in for the hotspot program's
control port: it answers the WebSocket handshake as src/control.c does and
writes down what reaches it. It keys nothing; there is no radio here.

What is asked: who gets the dashboard and who does not; that nothing of a
browser's request reaches the control port but the bytes of its WebSocket;
that signing out, a new setup code and the end of a session cut it; that the
setup network gets none of it.

This opens sockets, so it only runs in the tests container without a network
(support.sandbox()). Every code, callsign and password here is made up.
"""
import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_lan import ETH                                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import config, dash, nodeconf, portal         # noqa: E402  pylint: disable=wrong-import-position

WEB = "/usr/local/share/smartspotd/web"
FILES = {"index.html": b"<!doctype html><title>stand-in dashboard</title><div id=linkGrid></div><script src=app.js></script>\n",
         "app.js": b"'use strict'; /* stand-in */\n", "style.css": b"body{margin:0}\n"}
HELLO = {"type": "hello", "fw": "stand-in", "proto": 1, "node": {"callsign": "ON0TST-HS", "operator": "ON0TST"}}
ADMIN = ("hotspot", "made-up-admin-pass-7")
KEY = "dGhlIHNhbXBsZSBub25jZQ=="
SOURCE_WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "web")


def frame(obj, mask=False):
    data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
    n = len(data)
    bit = 0x80 if mask else 0
    head = bytes([0x81, bit | n]) if n < 126 else bytes([0x81, bit | 126]) + struct.pack(">H", n)
    if not mask:
        return head + data
    key = b"\x11\x22\x33\x44"
    return head + key + bytes(c ^ key[i & 3] for i, c in enumerate(data))


class Backend:
    """A stand-in for smartspotd's control port, on the test container's loopback."""

    def __init__(self, answer=True):
        self.answer, self.heads, self.cmds, self.clients, self.lock = answer, [], [], [], threading.Lock()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
        with self.lock:
            for c in self.clients:
                with contextlib.suppress(OSError):
                    c.shutdown(socket.SHUT_RDWR)

    def open_now(self):
        with self.lock:
            return len(self.clients)

    def passed_on(self):
        """The requests that came for a browser (its key in them); the unit's own looks at the port are not those."""
        with self.lock:
            return [h for h in self.heads if KEY in h]

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        buf = b""
        try:
            c.settimeout(10)
            while b"\r\n\r\n" not in buf:
                chunk = c.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head, _, buf = buf.partition(b"\r\n\r\n")
            with self.lock:
                self.heads.append(head.decode("latin-1"))
            if not self.answer:
                c.sendall(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return
            key = [line.split(b":", 1)[1].strip().decode() for line in head.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key:")][0]
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode() + frame(HELLO))
            with self.lock:
                self.clients.append(c)
            c.settimeout(None)
            authed = False
            while True:
                while len(buf) < 6 or len(buf) < 6 + (buf[1] & 0x7F):
                    chunk = c.recv(4096)
                    if not chunk:
                        return
                    buf += chunk
                n, mask = buf[1] & 0x7F, buf[2:6]
                data, buf = bytes(b ^ mask[i & 3] for i, b in enumerate(buf[6:6 + n])), buf[6 + n:]
                try:
                    m = json.loads(data)
                except ValueError:
                    continue
                if m.get("type") == "auth":
                    authed = (m.get("user"), m.get("pass")) == ADMIN
                    c.sendall(frame({"id": m.get("id"), "ok": authed}))
                    continue
                with self.lock:
                    self.cmds.append(m.get("cmd"))
                if m.get("cmd") == "get_config" and not authed:
                    c.sendall(frame({"id": m.get("id"), "ok": False, "error": "auth required"}))
                else:
                    c.sendall(frame({"id": m.get("id"), "ok": True, "result": {}}))
        except (OSError, IndexError):
            pass
        finally:
            with self.lock:
                if c in self.clients:
                    self.clients.remove(c)
            with contextlib.suppress(OSError):
                c.close()


def wait(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return bool(cond())


class Fixture(test_lan.Pages):
    """A unit with a stand-in for its hotspot program, and what the tests ask of it."""

    def setUp(self):
        self.age = portal.READY_AGE
        portal.READY_AGE = 0.0                         # every request looks again: the tests change things between two
        self.addCleanup(setattr, portal, "READY_AGE", self.age)
        self.socks = []
        self.addCleanup(lambda: [s.close() for s in self.socks])
        self.skew = 0.0

    def unit(self, ready=True, callsign="ON0TST-HS", conf="", files=True):
        """A unit on a cable. ready: its hotspot program runs and its control port answers."""
        b = self.online_on_the_cable(callsign=callsign, conf=conf)
        self.unit.lan.shared.clock = lambda: b.world.now + self.skew
        if files:
            os.makedirs(b.env.p(WEB))
            for name, data in FILES.items():
                with open(b.env.p(WEB + "/" + name), "wb") as f:
                    f.write(data)
        self.backend = Backend()
        self.addCleanup(self.backend.close)
        if ready:
            b.world.units["smartspotd.service"] = "active"
            self.control("on", "127.0.0.1:%d" % self.backend.port)
        return b

    def control(self, enabled=None, bind=None):
        path = self.b.env.node_conf
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if enabled is not None:
            text = nodeconf.set_key(text, "control", "enabled", enabled)
        if bind is not None:
            text = nodeconf.set_key(text, "control", "bind", bind)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def entry(self, **kw):
        status, headers, _ = self.http("GET", "/", **kw)
        return status, headers.get("location")

    def ws(self, cookie=None, origin="http://smartspot.local", host="smartspot.local", key=KEY, version="13", extra=(), tail=b"",
           path="/dashboard/ws", address=ETH, port=None, upgrade=True):
        """A WebSocket handshake as a browser sends it. (status, the socket, what came behind the answer)."""
        self.unit.sync()
        s = socket.create_connection(("127.0.0.1", port or self.unit.port(address)), 5)
        self.socks.append(s)
        s.settimeout(5)
        lines = ["GET %s HTTP/1.1" % path, "Host: " + host]
        if upgrade:
            lines += ["Upgrade: websocket", "Connection: keep-alive, Upgrade"]
        if key is not None:
            lines.append("Sec-WebSocket-Key: " + key)
        if version is not None:
            lines.append("Sec-WebSocket-Version: " + version)
        if origin is not None:
            lines.append("Origin: " + origin)
        if cookie:
            lines.append("Cookie: " + cookie)
        lines += ["%s: %s" % x for x in extra]
        s.sendall("\r\n".join(lines).encode() + b"\r\n\r\n" + tail)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        self.responses.append(repr(data))
        return int(head.split(b" ")[1]) if head else 0, s, (head, rest)

    def closed(self, s, seconds=4.0):
        """Does the other side end this connection within that time?"""
        s.settimeout(seconds)
        try:
            while True:
                if not s.recv(4096):
                    return True
        except socket.timeout:
            return False
        except OSError:
            return True


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Dash(Fixture):
    # ---- the entry -----------------------------------------------------------------------------------

    def test_the_entry_leads_to_the_dashboard_only_when_it_can_be_shown(self):
        b = self.unit(ready=False, callsign="N0CALL")
        self.assertEqual(self.entry(), (302, "/setup/"), "a unit without a callsign")
        b.ask({"op": "callsign", "callsign": "ON0TST-HS"})
        self.assertEqual(self.entry(), (302, "/setup/"), "a callsign alone is not a dashboard")
        b.world.units["smartspotd.service"] = "active"
        self.assertEqual(self.entry(), (302, "/setup/"), "the hotspot program runs, its control port is off")
        self.control("on", "127.0.0.1:1")
        self.assertEqual(self.entry(), (302, "/setup/"), "the control port is on, nothing answers there")
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.assertEqual(self.entry(), (302, "/dashboard/"))
        self.assertEqual(self.entry(host=ETH), (302, "/dashboard/"))
        for unit_state in ("activating", "failed", "inactive"):
            b.world.units["smartspotd.service"] = unit_state
            self.assertEqual(self.entry(), (302, "/setup/"), unit_state)
        b.world.units["smartspotd.service"] = "active"
        self.backend.answer = False
        self.assertEqual(self.entry(), (302, "/setup/"), "something else answers on that port: not the control port")
        self.backend.answer = True
        self.assertEqual(self.entry(), (302, "/dashboard/"))
        self.assertEqual(self.http("GET", "/", host="evil.example")[0], 421)
        for path in ("/setup", "/dashboard"):
            status, headers, _ = self.http("GET", path)
            self.assertEqual((status, headers["location"]), (308, path + "/"))

    def test_a_control_port_that_is_not_on_the_units_own_loopback_is_never_used(self):
        self.unit()
        cookie = self.sign_in()
        for bind in ("0.0.0.0:%d" % self.backend.port, "%d" % self.backend.port, "192.168.1.50:%d" % self.backend.port,
                     "localhost:%d" % self.backend.port, "[::1]:%d" % self.backend.port, "127.0.0.1:0", "127.0.0.1:99999", ""):
            self.control("on", bind)
            self.backend.heads.clear()
            self.assertEqual(self.entry(), (302, "/setup/"), bind)
            self.assertEqual(self.http("GET", "/dashboard/", cookie=cookie)[0], 503, bind)
            self.assertEqual(self.ws(cookie)[0], 503, bind)
            self.assertEqual(self.backend.heads, [], "the pages connected to %r" % bind)

    def test_the_cache_of_one_look(self):
        self.unit()
        portal.READY_AGE = 30.0
        self.assertEqual(self.entry(), (302, "/dashboard/"))
        seen = len(self.backend.heads)
        for _ in range(20):
            self.assertEqual(self.entry(), (302, "/dashboard/"))
        self.assertEqual(len(self.backend.heads), seen, "every request of anybody on the network asked the hotspot program")

    # ---- /dashboard/ ---------------------------------------------------------------------------------

    def test_signing_in_for_the_controls_leads_back_to_the_dashboard(self):
        b = self.unit()
        status, headers, text = self.http("GET", "/dashboard/signin")
        self.assertEqual(status, 200)
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertIn("name=next value='dashboard'", text)
        self.assertEqual(headers["content-security-policy"], portal.CSP)
        for secret in (b.c.net.claim, "ON0TST", "linkGrid", "stand-in", str(self.backend.port)):
            self.assertNotIn(secret, text)
        for path, want in (("/dashboard/index.html", 404), ("/dashboard/session", 401), ("/dashboard/ws", 403)):
            status, _, text = self.http("GET", path)
            self.assertEqual((status, text), (want, ""), path)
        self.assertEqual(self.backend.passed_on(), [], "somebody who is not signed in reached the hotspot program")
        token = self.token()
        status, headers, _ = self.http("POST", "/login", {"token": token, "code": "abcd-efgh-jkmn", "next": "dashboard"})
        self.assertEqual((status, headers["location"], "set-cookie" in headers), (303, "/dashboard/signin", False))
        self.assertIn("not the setup code", self.http("GET", "/dashboard/signin")[2])
        status, headers, _ = self.http("POST", "/login", {"token": token, "code": b.c.net.claim, "next": "dashboard"})
        self.assertEqual((status, headers["location"]), (303, "/dashboard/"))
        cookie = headers["set-cookie"].split(";")[0]
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 204)
        status, headers, _ = self.http("GET", "/dashboard/signin", cookie=cookie)
        self.assertEqual((status, headers.get("location")), (303, "/dashboard/"), "signed in already: no second sign-in page")
        # where the sign-in leads is one of two places of this unit, whatever is sent
        for nxt in ("//evil.example/", "http://evil.example/", "/dashboard/../x", "setup", ""):
            status, headers, _ = self.http("POST", "/login", {"token": token, "code": b.c.net.claim, "next": nxt})
            self.assertEqual((status, headers["location"]), (303, "/setup/"), nxt)

    def test_signed_in_the_dashboard_and_its_three_files(self):
        self.unit()
        cookie = self.sign_in()
        status, headers, text = self.http("GET", "/dashboard/", cookie=cookie)
        self.assertEqual((status, text.encode(), headers["content-type"]), (200, FILES["index.html"], "text/html; charset=utf-8"))
        csp = headers["content-security-policy"]
        for part in ("default-src 'none'", "script-src 'self'", "connect-src 'self' ws://smartspot.local wss://smartspot.local;",
                     "frame-ancestors 'none'", "base-uri 'none'", "form-action 'self'"):
            self.assertIn(part, csp)
        self.assertNotIn("unsafe-inline'; img", csp.split("script-src")[1].split(";")[0])
        self.assertNotIn("https:", csp, "the page may ask somebody other than this unit")
        self.assertEqual((headers["cache-control"], headers["x-content-type-options"], headers["referrer-policy"]),
                         ("no-store", "nosniff", "same-origin"))
        for name, ctype in (("app.js", "text/javascript; charset=utf-8"), ("style.css", "text/css; charset=utf-8")):
            status, headers, text = self.http("GET", "/dashboard/" + name, cookie=cookie)
            self.assertEqual((status, text.encode(), headers["content-type"]), (200, FILES[name], ctype))
        os.symlink(self.b.env.node_conf, self.b.env.p(WEB + "/secret.css"))
        for path in ("/dashboard/index.html", "/dashboard/secret.css", "/dashboard/../../../../etc/smartspotd/smartspotd.conf",
                     "/dashboard/%2e%2e/setup/", "/dashboard/app.js/", "/dashboard//app.js", "/dashboard/x"):
            self.assertEqual(self.http("GET", path, cookie=cookie)[::2], (404, ""), path)
        os.remove(self.b.env.p(WEB + "/style.css"))
        os.symlink(self.b.env.node_conf, self.b.env.p(WEB + "/style.css"))
        self.assertEqual(self.http("GET", "/dashboard/style.css", cookie=cookie)[::2], (404, ""), "a link in the place of a file was followed")
        # the setup page says so, and leads there
        text = self.http("GET", "/setup/", cookie=cookie)[2]
        self.assertIn("<span class='pill ok'>dashboard: ready</span>", text)
        self.assertIn("<a href='/dashboard/'", text)

    def test_signed_in_while_the_dashboard_cannot_be_shown(self):
        b = self.unit(ready=False, callsign="N0CALL")
        cookie = self.sign_in()

        def page(want):
            status, headers, text = self.http("GET", "/dashboard/", cookie=cookie)
            self.assertEqual(status, 503)
            self.assertNotIn("location", headers, "a redirect from the page that says the dashboard is away")
            self.assertIn("<a href='/setup/'", text)
            self.assertIn("not available", text)
            self.assertIn(want, text)
            self.assertNotIn("linkGrid", text)
            self.assertIn(want, self.http("GET", "/setup/", cookie=cookie)[2], "the setup page does not say why")

        page("has no callsign yet")
        b.ask({"op": "callsign", "callsign": "ON0TST-HS"})
        b.world.units["smartspotd.service"] = "failed"
        page("did not start, or stopped with an error")
        b.world.units["smartspotd.service"] = "activating"
        page("is starting")
        b.world.units["smartspotd.service"] = "inactive"
        page("does not run")
        b.world.units["smartspotd.service"] = "active"
        page("control port is switched off")
        self.control("on", "127.0.0.1:1")
        page("does not answer")
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.assertEqual(self.http("GET", "/dashboard/", cookie=cookie)[0], 200)
        os.remove(b.env.p(WEB + "/index.html"))
        status, _, text = self.http("GET", "/dashboard/", cookie=cookie)
        self.assertEqual(status, 503)
        self.assertIn("files are not on this unit", text)
        # the setup page works all the while
        self.assertEqual(self.http("POST", "/callsign", {"token": self.token(cookie=cookie), "callsign": "ON0TST-HS"}, cookie=cookie)[0], 303)

    # ---- the WebSocket -------------------------------------------------------------------------------

    def test_the_websocket_is_passed_on_for_who_is_signed_in(self):
        self.unit()
        cookie = self.sign_in()
        self.backend.heads.clear()
        status, s, (head, rest) = self.ws(cookie, extra=(("X-Forwarded-For", "10.9.8.7"), ("Authorization", "Basic aG90c3BvdDpob3RzcG90"),
                                                         ("Sec-WebSocket-Protocol", "x"), ("User-Agent", "a-browser")))
        self.assertEqual(status, 101)
        self.assertIn(b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", head)       # RFC 6455's own example
        while len(rest) < len(frame(HELLO)):
            rest += s.recv(4096)
        self.assertEqual(rest, frame(HELLO), "the hotspot's first message did not come through as it was")
        s.sendall(frame({"id": "c1", "cmd": "park"}, mask=True))
        self.assertEqual(json.loads(s.recv(4096)[2:]), {"id": "c1", "ok": True, "result": {}})
        self.assertEqual(self.backend.cmds, ["park"])
        # what reached the control port: a request of the unit's own, and nothing the browser sent but the key
        self.assertEqual(self.backend.heads[-1].split("\r\n"),
                         ["GET / HTTP/1.1", "Host: 127.0.0.1:%d" % self.backend.port, "Upgrade: websocket", "Connection: Upgrade",
                          "Sec-WebSocket-Key: " + KEY, "Sec-WebSocket-Version: 13"])
        # no login of the pages' own: what needs the hotspot program's login still needs it
        s.sendall(frame({"id": "c2", "cmd": "get_config"}, mask=True))
        self.assertEqual(json.loads(s.recv(4096)[2:]), {"id": "c2", "ok": False, "error": "auth required"})
        self.assertNotIn(ADMIN[1], repr(self.responses))
        # while it is open, it is none of the few requests at once
        self.assertEqual(self.unit.lan.shared.slots._value, 12)                           # pylint: disable=protected-access
        self.assertEqual(self.http("GET", "/setup/", cookie=cookie)[0], 200)
        s.close()
        self.assertTrue(wait(lambda: self.backend.open_now() == 0), "the browser went away and the connection to the hotspot program stayed")
        self.assertTrue(wait(lambda: self.unit.lan.shared.tunnels == {}))

    def test_what_a_browser_sent_behind_its_handshake_is_not_lost(self):
        self.unit()
        cookie = self.sign_in()
        status, _s, _ = self.ws(cookie, tail=frame({"id": "c1", "cmd": "park"}, mask=True))
        self.assertEqual(status, 101)
        self.assertTrue(wait(lambda: self.backend.cmds == ["park"]), self.backend.cmds)

    def test_who_gets_no_websocket(self):
        b = self.unit()
        cookie = self.sign_in()
        self.backend.heads.clear()
        ok = "http://smartspot.local"
        self.assertEqual(self.ws(None)[0], 403, "no session")
        self.assertEqual(self.ws("smartspot_setup=" + "A" * 32)[0], 403, "a made-up session")
        self.assertEqual(self.ws(cookie.replace("smartspot_setup", "other"))[0], 403)
        for origin in (None, "null", "http://evil.example", "https://smartspot.local", "http://smartspot.local:8080", "http://" + ETH,
                       "http://smartspot.local.evil.example"):
            self.assertEqual(self.ws(cookie, origin=origin)[0], 403, "Origin: %s" % origin)
        self.assertEqual(self.ws(cookie, extra=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.ws(cookie, extra=(("Sec-Fetch-Site", "same-site"),))[0], 403)
        self.assertEqual(self.ws(cookie, host="evil.example", origin="http://evil.example")[0], 421)
        self.assertEqual(self.ws(cookie, host="127.0.0.1", origin="http://127.0.0.1")[0], 421)
        for kw in ({"key": None}, {"key": "short"}, {"key": KEY + "\tx"}, {"version": "8"}, {"version": None}, {"upgrade": False}):
            self.assertEqual(self.ws(cookie, **kw)[0], 400, kw)
        for path in ("/dashboard/ws/", "/dashboard/ws2", "/ws", "/dashboard/WS"):
            self.assertIn(self.ws(cookie, path=path)[0], (403, 404), path)
        self.assertEqual(self.http("POST", "/dashboard/ws", {"token": self.token(cookie=cookie)}, cookie=cookie)[0], 404)
        self.assertEqual(self.backend.passed_on(), [], "one of these was passed on to the hotspot program")
        self.assertEqual(self.ws(cookie, origin=ok)[0], 101, "and the right one is not let in either")
        # the hotspot program goes away: nothing to pass on to
        b.world.units["smartspotd.service"] = "failed"
        self.assertEqual(self.ws(cookie)[0], 503)

    def test_signing_out_a_new_setup_code_and_time_end_the_websocket(self):
        b = self.unit()
        mine, other = self.sign_in(), self.sign_in()
        status, s, _ = self.ws(mine)
        self.assertEqual(status, 101)
        self.assertFalse(self.closed(s, 2.5), "cut off for nothing")
        self.http("POST", "/logout", {"token": self.token(cookie=mine)}, cookie=mine)
        self.assertTrue(self.closed(s), "signed out, and the dashboard's WebSocket stayed open")
        self.assertTrue(wait(lambda: self.backend.open_now() == 0), "... and its connection to the hotspot program")
        self.assertEqual(self.ws(mine)[0], 403)
        # a new setup code: everybody else is signed out, and cut off
        mine = self.sign_in()
        _, s_mine, _ = self.ws(mine)
        _, s_other, _ = self.ws(other)
        self.http("POST", "/setup-code", {"token": self.token(cookie=mine), "code": "a code of my own 1"}, cookie=mine)
        self.assertTrue(self.closed(s_other), "the others kept their dashboard after the setup code changed")
        self.assertFalse(self.closed(s_mine, 2.0), "who changed the setup code lost the dashboard")
        # an open dashboard is not signed out for being quiet ...
        for _ in range(3):
            self.skew += portal.SESSION_IDLE - 60
            time.sleep(dash.LOOK + 0.5)
        self.assertFalse(self.closed(s_mine, 1.5), "an open dashboard was cut off for being quiet")
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=mine)[0], 204)
        # ... but no session is for ever
        self.skew += portal.SESSION_MAX
        self.assertTrue(self.closed(s_mine), "a session past its longest time kept its WebSocket")
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=mine)[0], 401)
        self.assertEqual(b.c.net.claim, "a code of my own 1")

    def test_a_dashboard_that_was_closed_is_signed_out_when_it_is_quiet(self):
        self.unit()
        cookie = self.sign_in()
        _, s, _ = self.ws(cookie)
        s.close()
        self.assertTrue(wait(lambda: self.unit.lan.shared.tunnels == {}))
        self.skew += portal.SESSION_IDLE + 1
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 401)

    def test_no_more_websockets_than_a_few(self):
        self.unit()
        a, b2, c = self.sign_in(), self.sign_in(), self.sign_in()
        mine = [self.ws(a) for _ in range(portal.MAX_TUNNELS[1])]
        self.assertEqual([m[0] for m in mine], [101] * portal.MAX_TUNNELS[1])
        self.assertEqual(self.ws(a)[0], 503, "one session took more than its share")
        for _ in range(portal.MAX_TUNNELS[0] - portal.MAX_TUNNELS[1]):
            self.assertEqual(self.ws(b2)[0], 101)
        self.assertEqual(self.ws(c)[0], 503, "more at once than the unit passes on")
        self.assertEqual(self.backend.open_now(), portal.MAX_TUNNELS[0])
        self.assertEqual(self.http("GET", "/setup/", cookie=c)[0], 200, "the pages themselves are busy with the WebSockets")
        mine[0][1].close()
        self.assertTrue(wait(lambda: self.backend.open_now() == portal.MAX_TUNNELS[0] - 1))
        self.assertTrue(wait(lambda: self.ws(c)[0] == 101), "a place that was given back is not given out again")

    def test_an_address_that_goes_away_takes_its_websockets_along(self):
        b = self.unit()
        cookie = self.sign_in()
        _, s, _ = self.ws(cookie)
        b.world.cable = False
        self.until(lambda: not self.reachable(ETH), 300, "the cable's address gone")
        self.assertTrue(self.closed(s), "the address is gone and its WebSocket stayed")
        self.assertTrue(wait(lambda: self.backend.open_now() == 0))

    # ---- the setup network gets none of it --------------------------------------------------------------

    def test_the_setup_network_has_the_setup_page_and_no_dashboard(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        os.makedirs(b.env.p(WEB))
        for name, data in FILES.items():
            with open(b.env.p(WEB + "/" + name), "wb") as f:
                f.write(data)
        self.backend = Backend()
        self.addCleanup(self.backend.close)
        b.world.units["smartspotd.service"] = "active"
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        status, headers, text = self.http("GET", "/", address="ap")
        self.assertEqual(status, 200)
        self.assertIn("action=/callsign>", text)
        for word in ("/dashboard/", "<nav", "Dashboard", "dashboard:"):
            self.assertNotIn(word, text)
        for path in ("/dashboard/", "/dashboard/app.js", "/dashboard/session", "/setup/", "/dashboard"):
            status, headers, text = self.http("GET", path, address="ap")
            self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""), path)
        status, _s, (head, _) = self.ws(None, origin="http://127.0.0.1", host="127.0.0.1", address="ap")
        self.assertEqual(status, 302)
        self.assertIn(b"Location: http://127.0.0.1/", head)
        self.assertEqual(self.http("POST", "/login", {"token": self.token(address="ap"), "code": b.c.net.claim, "next": "dashboard"},
                                   address="ap")[0], 404)
        self.assertEqual(self.backend.heads, [], "something on the setup network reached the hotspot program")

    # ---- an HTTPS frontend of the owner's --------------------------------------------------------------

    def front_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def test_no_frontend_port_unless_the_owner_names_one(self):
        self.unit()
        self.assertIsNone(self.unit.lan.front)
        self.assertNotIn("front=", self.b.read("/run/smartspot-setup/lan.conf"))

    def test_behind_an_https_frontend_the_owner_set_up(self):
        port, name = self.front_port(), "unit.tail0000.ts.net"
        b = self.unit(conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (name, port))
        self.assertIn("front=%d %s\n" % (port, name), b.read("/run/smartspot-setup/lan.conf"))
        self.unit.sync()
        self.assertEqual(self.unit.lan.front[1].server_address, ("127.0.0.1", port))
        self.assertIn("this unit only", " ".join(self.unit.logs))
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        kw = {"address": "front", "host": name}
        self.assertEqual(self.entry(**kw), (302, "/dashboard/"))
        self.assertEqual(self.entry(address="front", host=name + ":443"), (302, "/dashboard/"))
        self.assertEqual(self.entry(address="front", host="127.0.0.1:%d" % port), (302, "/dashboard/"))
        for host in ("smartspot.local", ETH, "evil.example", name + ":80", name + ".evil.example", "127.0.0.1", "localhost:%d" % port):
            self.assertEqual(self.http("GET", "/", address="front", host=host)[0], 421, host)
        # the frontend's name is not one of the unit's names on the local network
        self.assertEqual(self.http("GET", "/", host=name)[0], 421)
        # the sign-in page says how it came: there over HTTPS, through the frontend; on the local network plain HTTP
        for path in ("/setup/", "/dashboard/signin"):
            body = self.http("GET", path, **kw)[2]
            self.assertIn("This page came over HTTPS, through the HTTPS frontend on the unit itself", body, path)
            self.assertNotIn("plain HTTP", body, path)
            self.assertIn("This page is plain HTTP, without encryption", self.http("GET", path)[2], path)
        token = self.token(**kw)
        for origin in ("http://" + name, "https://evil.example", "null", "https://smartspot.local", "http://127.0.0.1:%d" % port):
            self.assertEqual(self.http("POST", "/login", {"token": token, "code": b.c.net.claim}, headers=(("Origin", origin),), **kw)[0],
                             403, origin)
        # whatever a frontend says about who is asking is not believed
        _, headers, _ = self.http("POST", "/login", {"token": token, "code": "abcd-efgh-jkmn"}, headers=(
            ("Origin", "https://" + name), ("Tailscale-User-Login", "owner@example.com"), ("X-Forwarded-For", "192.168.1.9"),
            ("X-Forwarded-Proto", "https"), ("X-Forwarded-Host", "smartspot.local")), **kw)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.http("GET", "/setup/", headers=(("Tailscale-User-Login", "owner@example.com"),), **kw)[2].count("action=/callsign"), 0)
        status, headers, _ = self.http("POST", "/login", {"token": token, "code": b.c.net.claim, "next": "dashboard"},
                                       headers=(("Origin", "https://" + name), ("Sec-Fetch-Site", "same-origin")), **kw)
        self.assertEqual((status, headers["location"]), (303, "/dashboard/"))
        self.assertRegex(headers["set-cookie"], r"^smartspot_setup=[A-Za-z0-9_-]{20,}; Path=/; HttpOnly; SameSite=Strict; Secure$")
        cookie = headers["set-cookie"].split(";")[0]
        status, headers, _ = self.http("GET", "/dashboard/", cookie=cookie, **kw)
        self.assertEqual(status, 200)
        self.assertIn("connect-src 'self' ws://%s wss://%s;" % (name, name), headers["content-security-policy"])
        self.backend.heads.clear()
        for origin in ("http://" + name, None, "https://evil.example", "http://127.0.0.1:%d" % port):
            self.assertEqual(self.ws(cookie, origin=origin, host=name, port=port)[0], 403, origin)
        self.assertEqual(self.backend.passed_on(), [])
        status, s, _ = self.ws(cookie, origin="https://" + name, host=name, port=port)
        self.assertEqual(status, 101)
        # signing out there takes the cookie back as it was given, and cuts the WebSocket
        _, headers, _ = self.http("POST", "/logout", {"token": self.token(cookie=cookie, **kw)}, cookie=cookie,
                                  headers=(("Origin", "https://" + name),), **kw)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertIn("; Secure", headers["set-cookie"])
        self.assertTrue(self.closed(s))
        # a session of the local network is no session there: it is tied to where it came from... the same machine here,
        # so what is asked is the cookie's flag: one given over plain HTTP is not marked Secure
        self.assertNotIn("Secure", self.http("POST", "/login", {"token": self.token(), "code": b.c.net.claim})[1]["set-cookie"])


CANARY = "made-up-canary-7f3a"                     # in every field of the stand-in's data that no guest may get
STATE = {
    "type": "state", "ts": 1797033523000, "token": CANARY, "password": CANARY,
    "node": {"callsign": "ON0TST-HS", "operator": "ON0TST", "cert_email": CANARY + "@example.invalid"},
    "radio": {"freq_hz": 433000000, "freq_tx_hz": 433000000, "bandwidth": "wide", "ctcss_rx": "88.5", "ctcss_tx": "88.5",
              "cos_open": False, "rssi": -1, "smeter_notenna2": True, "smeter_rssi_lo": 79, "smeter_rssi_hi": 100,
              "serial": CANARY},
    "engine": {"state": "idle", "rx_link": -1,
               "selected": {"slot": 1, "network": "svxlink", "target": 9990, "label": "Synthetic", "priority": 0,
                            "locked": False, "hard_locked": False, "auth_key": CANARY},
               "follow": {"active": False}, "call": {"ringing": False, "in_call": False}, "parrot": True, "debug": CANARY},
    "links": [{"slot": 1, "link": "svxlink", "dest": "reflector-" + CANARY + ".invalid", "network": "svxlink",
               "name": "reflector-" + CANARY + ".invalid", "label": "Synthetic",
               "connected": True, "priority": 0, "default_tg": 9990, "active_tg": 9990, "monitor": [9990, 9991],
               "aliases": [{"key": 9991, "call": "", "name": "Second", "note": CANARY}], "passphrase": CANARY},
              {"slot": 4, "link": "dstar", "dest": CANARY, "network": "dstar", "name": "", "label": "", "connected": False, "priority": 0, "default_tg": 2,
               "active_tg": 0, "monitor": [], "modules": [{"letter": "A", "code": 1}, {"letter": "B", "code": 2}]}],
    "muted": [{"slot": 1, "target": 9991}], "talker": None,
    "dtmf": [{"code": "9", "action": "tune_input"}, {"code": CANARY, "action": CANARY}],
    "audio": {"auto_duck": True, "auto_duck_pct": 5, "roger_beep": True, "roger_beep_min_sec": 3, "output_delay_ms": 100,
              "trim_end_ms": 50, "device": CANARY},
    "config": {"control": {"username": "hotspot", "password": CANARY}},
}


class Daemon(Backend):
    """A stand-in that speaks as the hotspot program does after the handshake (hello, the state, then
    events when the test says so), and keeps every byte each connection sent it."""

    def __init__(self):
        self.sent, self.conns = {}, {}                  # connection number -> bytes it sent after its handshake; its socket
        self.state = json.loads(json.dumps(STATE))
        super().__init__()

    def feeds(self):
        """The connections of the pages' own that are open now (not a browser's, not a look at the port)."""
        with self.lock:
            return [n for n, c in self.conns.items() if c in self.clients and dash.FEED_KEY in self.heads[n]]

    def push(self, obj):
        data = obj if isinstance(obj, bytes) else frame(obj)
        with self.lock:
            clients = list(self.clients)
        for c in clients:
            with contextlib.suppress(OSError):
                c.sendall(data)

    def _client(self, c):
        buf = b""
        n = None
        try:
            c.settimeout(10)
            while b"\r\n\r\n" not in buf:
                chunk = c.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head, _, buf = buf.partition(b"\r\n\r\n")
            with self.lock:
                n = len(self.heads)
                self.heads.append(head.decode("latin-1"))
                self.sent[n] = buf
            if not self.answer:
                c.sendall(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return
            key = [line.split(b":", 1)[1].strip().decode() for line in head.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key:")][0]
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            state = frame(self.state)
            c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode() + frame(dict(HELLO, token=CANARY)) + state)
            with self.lock:
                self.clients.append(c)
                self.conns[n] = c
            c.settimeout(None)
            while True:
                chunk = c.recv(4096)
                if not chunk:
                    return
                with self.lock:
                    self.sent[n] += chunk
                    self.cmds.append("bytes from connection %d" % n)
        except (OSError, IndexError):
            pass
        finally:
            with self.lock:
                if c in self.clients:
                    self.clients.remove(c)
            with contextlib.suppress(OSError):
                c.close()


def reading(in_=None, out=None, **kw):
    """What the hotspot program says of the audio twenty times a second (src/control.c), with a word in it that no guest may get."""
    def side(**s):
        s = dict({"state": "ok", "peak_db": -12.0, "rms_db": -15.0, "clipped": 0, "bands": {}, "pcm": [CANARY, 1, 2, 3]}, **s)
        if isinstance(s["bands"], dict):
            s["bands"] = [s["bands"].get(i, -120) for i in range(64)]
        return s
    in_ = in_ or {}
    in_ = in_ if "state" in in_ else side(**dict({"carrier": False, "bands": {8: -15}}, **in_))
    out = side(**out) if out and "state" not in out else out or {"state": "idle"}
    return dict({"type": "meter", "t": 0, "dt": 10, "rate": 16000, "band_hz": 125, "in": in_, "out": out, "token": CANARY}, **kw)


def big_frame(obj):
    data = json.dumps(obj).encode()
    n = len(data)
    if n < 126:
        return bytes([0x81, n]) + data
    if n < 65536:
        return bytes([0x81, 126]) + struct.pack(">H", n) + data
    return bytes([0x81, 127]) + struct.pack(">Q", n) + data


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Guest(Fixture):
    """Somebody on the local network who has not signed in: the Monitor to look at, and nothing to work."""

    def guest_unit(self, **kw):
        b = self.unit(ready=False, **kw)
        self.backend.close()
        self.backend = Daemon()
        self.addCleanup(self.backend.close)
        global frame                                    # the stand-in's state is larger than the small frames of the other tests
        self.addCleanup(globals().__setitem__, "frame", frame)
        frame = lambda obj, mask=False, small=frame: small(obj, mask) if mask or isinstance(obj, bytes) else big_frame(obj)  # noqa: E731
        b.world.units["smartspotd.service"] = "active"
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.addCleanup(lambda: self.unit.lan and self.unit.lan.shared.feed.stop())
        return b

    def monitor(self, **kw):
        status, headers, text = self.http("GET", "/dashboard/monitor", **kw)
        try:
            return status, headers, json.loads(text)
        except ValueError:
            return status, headers, text

    def live(self, **kw):
        """The read model once the pages have it from the hotspot program."""
        got = []
        self.assertTrue(wait(lambda: got.append(self.monitor(**kw)) or (got[-1][0] == 200 and got[-1][2].get("state")), 8), got[-1:])
        return got[-1][2]

    def test_a_guest_gets_the_monitor_and_its_files_without_any_sign_in(self):
        b = self.guest_unit()
        self.assertEqual(self.entry(), (302, "/dashboard/"))
        status, headers, text = self.http("GET", "/dashboard/")
        self.assertEqual((status, text.encode(), headers["content-type"]), (200, FILES["index.html"], "text/html; charset=utf-8"))
        self.assertNotIn("set-cookie", headers)
        self.assertNotIn("location", headers)
        self.assertIn("script-src 'self'", headers["content-security-policy"])
        for name, ctype in (("app.js", "text/javascript; charset=utf-8"), ("style.css", "text/css; charset=utf-8")):
            status, headers, text = self.http("GET", "/dashboard/" + name)
            self.assertEqual((status, text.encode(), headers["content-type"]), (200, FILES[name], ctype))
            self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.http("GET", "/dashboard/session")[0], 401)
        self.assertEqual(self.http("HEAD", "/dashboard/")[::2], (200, ""))
        for path in ("/dashboard/index.html", "/dashboard/x", "/dashboard/monitor/", "/dashboard/monitor.json", "/dashboard/monitor/x",
                     "/dashboard/Monitor", "/dashboard/monitor%2f..%2fws", "/dashboard/signin/"):
            self.assertEqual(self.http("GET", path)[::2], (404, ""), path)
        # the settings are where they were: behind the setup code
        text = self.http("GET", "/setup/")[2]
        self.assertIn("<h2>Sign in</h2>", text)
        self.assertNotIn("action=/callsign", text)
        self.assertNotIn(b.c.net.claim, text)

    def test_the_read_model_is_a_chosen_few_fields(self):
        self.guest_unit()
        got = self.live()
        status, headers, _ = self.monitor()
        self.assertEqual((status, headers["content-type"], headers["cache-control"], headers["x-content-type-options"]),
                         (200, "application/json", "no-store", "nosniff"))
        self.assertNotIn("set-cookie", headers)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(sorted(got), ["events", "hello", "ok", "seq", "state", "v"])
        self.assertEqual((got["ok"], got["v"], got["events"]), (True, 1, []))
        self.assertEqual(got["hello"], {"fw": "stand-in", "proto": 1, "node": {"callsign": "ON0TST-HS", "operator": "ON0TST"}})
        st = got["state"]
        self.assertEqual(sorted(st), ["engine", "links", "muted", "node", "radio", "talker", "ts"])
        self.assertEqual(st["node"], {"callsign": "ON0TST-HS", "operator": "ON0TST"})
        self.assertEqual(st["radio"], {"freq_hz": 433000000, "freq_tx_hz": 433000000, "bandwidth": "wide",
                                       "ctcss_tx": "88.5", "cos_open": False, "rssi": -1, "smeter_notenna2": True,
                                       "smeter_rssi_lo": 79, "smeter_rssi_hi": 100})
        self.assertEqual(st["engine"], {"state": "idle", "rx_link": -1, "selected": {
            "slot": 1, "network": "svxlink", "target": 9990, "label": "Synthetic", "locked": False, "hard_locked": False},
            "follow": {"active": False}, "call": {"ringing": False, "in_call": False}})
        self.assertEqual(st["links"], [
            {"slot": 1, "network": "svxlink", "label": "Synthetic", "connected": True, "default_tg": 9990, "active_tg": 9990,
             "monitor": [9990, 9991]},
            {"slot": 4, "network": "dstar", "label": "", "connected": False, "default_tg": 2, "active_tg": 0, "monitor": [],
             "modules": [{"letter": "A", "code": 1}, {"letter": "B", "code": 2}]}])
        self.assertEqual((st["muted"], st["talker"]), ([{"slot": 1, "target": 9991}], None))
        raw = self.http("GET", "/dashboard/monitor")[2]
        for word in (CANARY, "password", "token", "auth", "audio", "dtmf", "config", "reflector-", "priority", "127.0.0.1",
                     str(self.backend.port), "smartspot_setup", self.b.c.net.claim):
            self.assertNotIn(word, raw, "the guest's read model holds %r" % word)

    def test_events_update_the_read_model_and_only_the_known_ones_are_kept(self):
        self.guest_unit()
        self.live()
        push = self.backend.push
        push({"type": "tx", "ts": 1, "state": "rx", "cos_open": True, "rx_link": 0, "extra": CANARY})
        push({"type": "rssi", "ts": 2, "radio": 0, "rssi": 91, "cos_open": True})
        push({"type": "talker", "ts": 3, "slot": 1, "network": "svxlink", "target": 9990, "callsign": "ON0AAA", "name": "", "active": True,
              "ip": CANARY})
        push({"type": "config", "ts": 4, "section": "control", "key": "password", "value": CANARY})
        push({"type": "log", "ts": 5, "level": "info", "msg": CANARY})
        push({"type": "announce", "ts": 6, "text": "the address is " + CANARY})
        push({"type": "parrot", "ts": 6, "armed": True, "note": CANARY})        # the internal parrot: for who is signed in
        push({"type": CANARY, "ts": 7})
        push({"id": "c1", "ok": True, "result": {"control": {"password": CANARY}}})
        push(b"\x81\x05oops!")
        push({"type": "select", "ts": 8, "slot": 1, "network": "svxlink", "target": 9991, "label": "Second", "locked": False, "source": "dtmf"})
        push({"type": "link", "ts": 9, "slot": 4, "network": "dstar", "label": "", "connected": True})
        push({"type": "over", "ts": 10, "dir": "in", "slot": 1, "network": "svxlink", "target": 9990, "seconds": 4.5})
        push({"type": "call", "ts": 11, "event": "ringing", "network": "allstar", "caller": "ON0BBB", "cause": 0})
        got = []
        self.assertTrue(wait(lambda: got.append(self.monitor()[2]) or len(got[-1].get("events", [])) == 5, 6), got[-1:])
        m = got[-1]
        self.assertEqual([e["type"] for e in m["events"]], ["talker", "select", "link", "over", "call"])
        self.assertEqual([e["seq"] for e in m["events"]], [1, 2, 3, 4, 5])
        self.assertEqual(m["seq"], 5)
        self.assertEqual(m["events"][0], {"seq": 1, "type": "talker", "ts": 3, "slot": 1, "network": "svxlink", "target": 9990,
                                          "callsign": "ON0AAA", "name": "", "active": True})
        self.assertEqual(m["events"][3], {"seq": 4, "type": "over", "ts": 10, "dir": "in", "slot": 1, "network": "svxlink", "target": 9990, "seconds": 4.5})
        st = m["state"]
        self.assertEqual((st["engine"]["state"], st["radio"]["cos_open"], st["radio"]["rssi"], st["engine"]["rx_link"]), ("rx", True, 91, 0))
        self.assertEqual((st["engine"]["selected"]["target"], st["engine"]["selected"]["label"]), (9991, "Second"))
        self.assertEqual(st["talker"]["callsign"], "ON0AAA")
        self.assertTrue(st["links"][1]["connected"])
        self.assertTrue(st["engine"]["call"]["ringing"])
        self.assertNotIn(CANARY, json.dumps(m))
        self.assertNotIn("armed", json.dumps(m))
        # no more than a few are kept
        for i in range(dash.FEED_EVENTS + 30):
            push({"type": "over", "ts": 100 + i, "dir": "out", "network": "svxlink", "seconds": 1.0})
        self.assertTrue(wait(lambda: self.monitor()[2].get("seq") == 5 + dash.FEED_EVENTS + 30, 6))
        m = self.monitor()[2]
        self.assertEqual(len(m["events"]), dash.FEED_EVENTS)
        self.assertEqual(m["events"][-1]["seq"], m["seq"])

    def test_the_s_meter_of_a_guest_goes_out_with_the_carrier(self):
        self.guest_unit()
        self.live()
        push = self.backend.push
        n = [0]

        def seen():
            """(carrier, level, state) in the read model and beside the meter, once all that was pushed is in them."""
            n[0] += 1
            push({"type": "link", "ts": n[0], "slot": 4, "network": "dstar", "label": "", "connected": True})
            got = []
            self.assertTrue(wait(lambda: got.append(self.monitor()[2]) or got[-1]["seq"] == n[0], 6), got[-1:])
            st, now = got[-1]["state"], self.meter()[2].get("now")
            self.assertEqual(now, {"state": st["engine"]["state"], "cos_open": st["radio"]["cos_open"], "rssi": st["radio"]["rssi"]})
            return st["radio"]["cos_open"], st["radio"]["rssi"], st["engine"]["state"]

        def tx(state, cos):
            push({"type": "tx", "ts": 1, "state": state, "cos_open": cos, "rx_link": -1})

        def rssi(v, cos):
            push({"type": "rssi", "ts": 1, "radio": 0, "rssi": v, "cos_open": cos})
        self.assertEqual(seen(), (False, -1, "idle"))
        rssi(120, True)
        self.assertEqual(seen(), (False, -1, "idle"), "a level without a carrier")
        tx("rx", True)
        self.assertEqual(seen(), (True, -1, "rx"), "a carrier, and no reading yet")
        rssi(91, True)
        self.assertEqual(seen(), (True, 91, "rx"))
        tx("rx", True)
        self.assertEqual(seen(), (True, 91, "rx"), "said twice")
        tx("idle", False)
        self.assertEqual(seen(), (False, -1, "idle"))
        rssi(120, True)
        self.assertEqual(seen(), (False, -1, "idle"), "an answer that was under way when the squelch closed")
        tx("rx", True)
        self.assertEqual(seen(), (True, -1, "rx"), "the level of the carrier before")
        rssi(85, True)
        rssi(-1, False)
        self.assertEqual(seen(), (True, -1, "rx"), "no reading: the carrier is there all the same, that is not what says so")
        for v in (None, "91", 300, -7, True, 1.5):
            rssi(85, True)
            rssi(v, True)
            self.assertEqual(seen(), (True, -1, "rx"), v)
        tx("tx", False)
        rssi(95, True)
        self.assertEqual(seen(), (False, -1, "tx"), "this unit transmits")
        self.backend.state["radio"].update(cos_open=False, rssi=120)        # what the unit of the owner said once: a level, and no carrier
        push(self.backend.state)
        self.assertEqual(seen(), (False, -1, "idle"))
        self.backend.state["radio"].update(cos_open=True, rssi=120)
        push(self.backend.state)
        self.assertEqual(seen(), (True, 120, "idle"), "with one it counts")
        self.assertNotIn(CANARY, json.dumps(self.meter()[2]))

    def test_an_over_of_which_the_talkgroup_is_not_known_has_none(self):
        self.guest_unit()
        self.live()
        push = self.backend.push
        push({"type": "talker", "ts": 3, "slot": 1, "network": "svxlink", "callsign": "ON0AAA", "name": "", "active": True})
        push({"type": "over", "ts": 4, "dir": "in", "slot": 1, "network": "svxlink", "seconds": 4.5})
        got = []
        self.assertTrue(wait(lambda: got.append(self.monitor()[2]) or got[-1]["seq"] == 2, 6), got[-1:])
        talker = {"slot": 1, "network": "svxlink", "callsign": "ON0AAA", "name": "", "active": True}
        self.assertEqual(got[-1]["events"], [dict(talker, seq=1, type="talker", ts=3),
                                             {"seq": 2, "type": "over", "ts": 4, "dir": "in", "slot": 1, "network": "svxlink", "seconds": 4.5}])
        self.assertEqual(got[-1]["state"]["talker"], talker)
        self.assertEqual(got[-1]["state"]["engine"]["selected"]["target"], 9990, "this was about a TG that is selected here, and not told as that of the over")

    def test_nothing_a_guest_does_reaches_the_hotspot_program(self):
        b = self.guest_unit()
        self.live()
        token = self.token()
        asked = [("GET", "/dashboard/monitor?cmd=park&slot=1&" + CANARY, None, ()),
                 ("GET", "/dashboard/monitor", None, (("X-Cmd", '{"cmd":"park"}'), ("Cookie", "smartspot_setup=" + "A" * 32),
                                                      ("Sec-WebSocket-Protocol", CANARY), ("X-Forwarded-For", "127.0.0.1"))),
                 ("GET", "/dashboard/monitor", b'{"id":"c1","cmd":"park"}', ()),
                 ("POST", "/dashboard/monitor", b'{"id":"c1","cmd":"park"}', ()),
                 ("POST", "/dashboard/monitor", ("token=%s&cmd=park" % token).encode(), ()),
                 ("POST", "/dashboard/ws", ("token=%s&cmd=park" % token).encode(), ()),
                 ("PUT", "/dashboard/monitor", b'{"cmd":"park"}', ()), ("DELETE", "/dashboard/monitor", None, ()),
                 ("PATCH", "/dashboard/monitor", b"{}", ()), ("OPTIONS", "/dashboard/monitor", None, ()),
                 ("GET", "/dashboard/monitor", None, (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Key", KEY),
                                                      ("Sec-WebSocket-Version", "13"), ("Origin", "http://smartspot.local")))]
        for method, path, raw, headers in asked:
            status = self.http(method, path, raw=raw, headers=headers)[0]
            self.assertEqual(status == 200, method == "GET", "%s %s -> %d" % (method, path, status))
        self.assertEqual(self.ws(None)[0], 403, "a guest got the control WebSocket")
        self.assertEqual(self.ws("smartspot_setup=" + "A" * 32)[0], 403)
        self.assertEqual(self.ws(None, path="/dashboard/monitor")[0], 200, "the read model is an answer, never a WebSocket")
        for _ in range(20):
            self.assertEqual(self.monitor()[0], 200)
        feeds = self.backend.feeds()
        self.assertEqual(len(feeds), 1, "not one connection of the pages' own for all the guests")
        n = feeds[0]
        self.assertEqual(self.backend.heads[n], "GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13" % (self.backend.port, dash.FEED_KEY),
                         "the pages' own connection is not the fixed request")
        self.assertEqual(self.backend.sent[n], b"", "something was sent to the hotspot program for a guest")
        self.assertEqual(self.backend.cmds, [])
        self.assertEqual(self.backend.passed_on(), [], "a browser's WebSocket was passed on for a guest")
        for head in self.backend.heads:
            for word in (CANARY, "park", "Cookie", "smartspot_setup", "X-Cmd", "Forwarded", "192.168.", "smartspot.local"):
                self.assertNotIn(word, head)
        # the hotspot program's heartbeat is answered with six fixed bytes, and with nothing else
        self.backend.push(b"\x89\x00")
        self.backend.push(b"\x89\x05hello")
        self.assertTrue(wait(lambda: len(self.backend.sent[n]) >= 12, 4), self.backend.sent[n])
        time.sleep(0.3)
        self.assertEqual(self.backend.sent[n], b"\x8a\x80\x00\x00\x00\x00" * 2)
        self.assertEqual(self.monitor()[0], 200)
        self.assertEqual(b.c.net.claim in repr(self.backend.heads), False)

    def test_another_site_cannot_read_it_through_a_guests_browser(self):
        self.guest_unit()
        self.live()
        self.assertEqual(self.monitor(host="evil.example")[0], 421)
        self.assertEqual(self.monitor(host="127.0.0.1")[0], 421)
        for headers in ((("Origin", "http://evil.example"),), (("Sec-Fetch-Site", "cross-site"),), (("Sec-Fetch-Site", "same-site"),),
                        (("Origin", "null"),)):
            self.assertEqual(self.http("GET", "/dashboard/monitor", headers=headers)[::2], (403, ""), headers)
        self.assertEqual(self.monitor(headers=(("Origin", "http://smartspot.local"), ("Sec-Fetch-Site", "same-origin")))[0], 200)
        self.assertEqual(self.monitor(host=ETH)[0], 200)

    def test_many_guests_one_connection_and_none_when_nobody_looks(self):
        self.guest_unit()
        self.live()
        self.addCleanup(setattr, dash, "FEED_IDLE", dash.FEED_IDLE)
        port = self.unit.port(ETH)
        codes = []

        def one():
            try:
                c = socket.create_connection(("127.0.0.1", port), 5)
                c.settimeout(5)
                c.sendall(b"GET /dashboard/monitor HTTP/1.1\r\nHost: smartspot.local\r\n\r\n")
                data = b""
                while True:
                    chunk = c.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                c.close()
                codes.append(data[9:12])
            except OSError:
                codes.append(b"---")

        for _ in range(4):
            threads = [threading.Thread(target=one) for _ in range(40)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        self.assertEqual(len(codes), 160)
        self.assertGreaterEqual(codes.count(b"200"), 40, codes)
        self.assertEqual(set(codes) - {b"200", b"---", b""}, set(), "an answer that is neither the read model nor a closed door")
        self.assertEqual(len(self.backend.feeds()), 1)
        self.assertLessEqual(self.backend.open_now(), 2, "guests opened connections to the hotspot program")
        self.assertEqual(self.http("GET", "/setup/")[0], 200, "the pages themselves are busy with the guests")
        cookie = self.sign_in()
        self.assertEqual(self.ws(cookie)[0], 101, "guests took the places of who is signed in")
        dash.FEED_IDLE = 1.0
        self.assertTrue(wait(lambda: self.backend.feeds() == [], 6), "nobody looks any more and the pages' connection stayed")
        made = len(self.backend.sent)
        self.assertFalse(wait(lambda: self.backend.feeds() != [] or len(self.backend.sent) != made, 5),
                         "nobody looks, and the pages connected to the hotspot program again")
        self.assertEqual(self.live()["ok"], True, "and it does not come back when somebody looks again")
        self.assertEqual(len(self.backend.feeds()), 1)

    def test_a_hotspot_program_that_is_away_and_comes_back(self):
        b = self.guest_unit()
        self.live()
        b.world.units["smartspotd.service"] = "failed"
        self.backend.close()
        got = []
        self.assertTrue(wait(lambda: got.append(self.monitor()) or got[-1][0] == 503, 8), got[-1:])
        status, headers, m = got[-1]
        self.assertEqual((headers["content-type"], sorted(m), m["ok"], m["v"]), ("application/json", ["ok", "v", "why"], False, 1))
        self.assertNotIn("/etc/", m["why"])
        status, headers, text = self.http("GET", "/dashboard/")
        self.assertEqual(status, 503)
        self.assertNotIn("location", headers)
        self.assertIn("not available", text)
        self.assertIn("<meta http-equiv=refresh content=5>", text)
        self.assertIn("<a href='/dashboard/signin'", text)
        for word in ("/etc/", "smartspotd.conf", "control port", "linkGrid", "ON0TST"):
            self.assertNotIn(word, text, "the page for a guest says %r" % word)
        self.assertEqual(self.entry(), (302, "/setup/"), "the entry does not fall back to the setup page")
        # ... and comes back, on another port of the unit's own
        self.backend = Daemon()
        self.addCleanup(self.backend.close)
        self.backend.state["node"]["callsign"] = "ON0NEW-HS"
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        b.world.units["smartspotd.service"] = "active"
        self.assertTrue(wait(lambda: self.monitor()[0] == 200 and self.monitor()[2]["state"]["node"]["callsign"] == "ON0NEW-HS", 10))
        self.assertEqual(self.http("GET", "/dashboard/")[0], 200)
        self.assertEqual(self.backend.cmds, [])
        # a control port that is not on the unit's own loopback is not read either
        for bind in ("0.0.0.0:%d" % self.backend.port, "192.168.1.50:%d" % self.backend.port, "localhost:%d" % self.backend.port):
            self.control("on", bind)
            self.assertTrue(wait(lambda: self.monitor()[0] == 503, 8), bind)

    def test_what_the_hotspot_program_sends_is_bounded(self):
        self.guest_unit()
        self.live()
        self.backend.push(bytes([0x81, 127]) + struct.pack(">Q", dash.FEED_FRAME + 1) + b"x" * 4096)
        self.assertTrue(wait(lambda: len(self.backend.feeds()) == 1 and len(self.backend.heads) >= 3, 8),
                        "a frame larger than the pages take did not end that connection")
        self.assertEqual(self.live()["ok"], True)
        big = json.loads(json.dumps(STATE))
        big["links"] = [dict(big["links"][0], slot=i % 10, label="L" * 500, monitor=list(range(200)),
                             aliases=[{"key": k, "call": "C" * 40, "name": "N" * 40} for k in range(40)]) for i in range(30)]
        big["muted"] = [{"slot": 1, "target": i} for i in range(500)]
        self.assertLess(len(json.dumps(big)), dash.FEED_FRAME)
        self.assertGreater(len(json.dumps(big)), dash.FEED_BYTES)
        self.backend.push(big_frame(big))
        self.assertTrue(wait(lambda: len(self.monitor()[2].get("state", {}).get("links", [])) > 2, 6))
        text = self.http("GET", "/dashboard/monitor")[2]
        self.assertLess(len(text), dash.FEED_BYTES, "the read model grows with what the hotspot program sends")
        m = json.loads(text)
        self.assertEqual((len(m["state"]["links"]), len(m["state"]["muted"])), (16, 64))
        self.assertFalse([x for x in m["state"]["links"] if "aliases" in x], "the aliases of a link are retired: a program of before may send them, a guest gets none")
        self.assertLessEqual(max(len(x["monitor"]) for x in m["state"]["links"]), 64)
        self.assertLessEqual(max(len(x["label"]) for x in m["state"]["links"]), 64)

    def test_signed_in_the_controls_work_and_signed_out_they_stop_while_the_monitor_stays(self):
        b = self.guest_unit()
        self.live()
        token = self.token()
        self.assertNotIn("set-cookie", self.http("POST", "/login", {"token": token, "code": "abcd-efgh-jkmn", "next": "dashboard"})[1])
        _, headers, _ = self.http("POST", "/login", {"token": token, "code": b.c.net.claim, "next": "dashboard"})
        cookie = headers["set-cookie"].split(";")[0]
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 204)
        self.assertIn("action=/callsign", self.http("GET", "/setup/", cookie=cookie)[2], "the same sign-in is not the one of the settings")
        status, s, _ = self.ws(cookie)
        self.assertEqual(status, 101)
        s.sendall(frame({"id": "c1", "cmd": "park"}, mask=True))
        browsers = [n for n, h in enumerate(self.backend.heads) if KEY in h]
        self.assertTrue(wait(lambda: self.backend.sent[browsers[-1]] == frame({"id": "c1", "cmd": "park"}, mask=True)),
                        "what who is signed in sends is not passed on as it is")
        status, headers, _ = self.http("POST", "/logout", {"token": self.token(cookie=cookie)}, cookie=cookie)
        self.assertEqual((status, headers["location"]), (303, "/"), "signing out does not lead back to the entry")
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertTrue(self.closed(s), "signed out, and the control WebSocket stayed open")
        self.assertEqual(self.ws(cookie)[0], 403)
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 401)
        self.assertEqual(self.http("GET", "/dashboard/", cookie=cookie)[0], 200, "signed out: no Monitor any more")
        self.assertEqual(self.monitor(cookie=cookie)[0], 200)
        self.assertEqual(self.http("POST", "/callsign", {"token": token, "callsign": "ON0XXX-HS"}, cookie=cookie)[0], 403)
        # a session that ran out: the same
        cookie = self.sign_in()
        status, s, _ = self.ws(cookie)
        self.assertEqual(status, 101)
        self.skew += portal.SESSION_MAX + 1
        self.assertTrue(self.closed(s), "a session past its time kept its control WebSocket")
        self.assertEqual(self.http("GET", "/dashboard/session", cookie=cookie)[0], 401)
        self.assertEqual(self.http("GET", "/dashboard/", cookie=cookie)[0], 200)
        self.assertEqual(self.monitor(cookie=cookie)[0], 200)
        self.assertEqual(nodeconf.callsign(b.env), "ON0TST-HS")

    # ---- the audio meter ----

    def meter(self, **kw):
        status, headers, text = self.http("GET", "/dashboard/meter", **kw)
        try:
            return status, headers, json.loads(text)
        except ValueError:
            return status, headers, text

    def feed_bytes(self):
        """What the pages' own connection sent the hotspot program after its handshake."""
        with self.backend.lock:
            return b"".join(self.backend.sent[n] for n in sorted(self.backend.sent) if dash.FEED_KEY in self.backend.heads[n])

    def told(self, *readings, seconds=1.0, until=None):
        """The hotspot program says these twenty times a second, over and over, while a guest looks; every answer the guest got."""
        got, end, i = [], time.monotonic() + seconds, 0
        while time.monotonic() < end and not (until and got and until(got[-1])):
            self.backend.push(readings[i % len(readings)])
            i += 1
            got.append(self.meter()[2])
            time.sleep(0.05)
        return got

    def test_the_meter_a_guest_gets_is_rough_and_holds_no_sound(self):
        self.guest_unit()
        self.live()
        status, headers, got = self.meter()
        self.assertEqual((status, got), (200, {"v": 1, "seq": 0, "in": None, "out": None, "next": 350, "now": {"state": "idle", "cos_open": False, "rssi": -1}}),
                         "nothing is known of the sound yet, and that is what it says")
        self.assertEqual((headers["content-type"], headers["cache-control"], headers["x-content-type-options"]), ("application/json", "no-store", "nosniff"))
        self.assertNotIn("set-cookie", headers)
        self.assertNotIn("access-control-allow-origin", headers)
        got = self.told(reading(in_={"carrier": True}), seconds=5, until=lambda m: m["in"])[-1]
        self.assertEqual(sorted(got), ["age", "in", "next", "now", "out", "rate", "seq", "v"])
        self.assertEqual(got["in"], {"state": "ok", "carrier": True, "peak": -12, "rms": -15, "clip": False, "bands": [-120] * 4 + [-15] + [-120] * 27})
        self.assertEqual((got["out"], got["rate"], got["v"]), ({"state": "idle"}, 16000, 1))
        self.assertTrue(0 <= got["age"] < 1000, got["age"])
        self.assertTrue(wait(lambda: self.backend.push(reading()) or self.meter()[2]["in"], 4))
        raw = self.http("GET", "/dashboard/meter")[2]
        self.assertLess(len(raw), 800)
        for word in (CANARY, "pcm", "token", "type", "dt", "127.0.0.1"):
            self.assertNotIn(word, raw, "the guest's meter holds %r" % word)
        self.assertEqual(self.monitor()[2]["seq"], 0, "a reading is no event")

    def test_a_guest_who_looks_at_the_meter_sends_one_fixed_word(self):
        self.guest_unit()
        self.live()
        for _ in range(15):
            self.assertEqual(self.monitor()[0], 200)
            time.sleep(0.1)
        self.assertEqual(self.feed_bytes(), b"", "something is asked although nobody looks at the meter")
        token = self.token()
        self.addCleanup(setattr, dash, "METER_LOOK", dash.METER_LOOK)
        dash.METER_LOOK = 1.0
        asked = [("GET", "/dashboard/meter", None, ()), ("GET", "/dashboard/meter?cmd=listen&t=5&" + CANARY, None, ()),
                 ("GET", "/dashboard/meter", b'{"cmd":"listen","on":true}', (("X-Cmd", CANARY), ("Cookie", "smartspot_setup=" + "A" * 32))),
                 ("POST", "/dashboard/meter", b'{"cmd":"park"}', ()), ("POST", "/dashboard/meter", ("token=%s&cmd=listen" % token).encode(), ()),
                 ("PUT", "/dashboard/meter", b"{}", ()), ("DELETE", "/dashboard/meter", None, ()),
                 ("GET", "/dashboard/meter", None, (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Key", KEY),
                                                    ("Sec-WebSocket-Version", "13"), ("Origin", "http://smartspot.local")))]
        began = time.monotonic()
        while time.monotonic() - began < 4.5:
            for method, path, raw, headers in asked:
                self.assertEqual(self.http(method, path, raw=raw, headers=headers)[0] == 200, method == "GET", (method, path))
            time.sleep(0.05)
        sent = self.feed_bytes()
        n, rest = divmod(len(sent), len(dash.FEED_METER))
        self.assertEqual((sent, rest), (dash.FEED_METER * n, 0), "something else than the fixed word")
        self.assertTrue(2 <= n <= 3, "asked %d times in 4.5 seconds" % n)
        time.sleep(dash.METER_LOOK + 0.5)
        n = len(self.feed_bytes())
        for _ in range(25):
            self.monitor()
            time.sleep(0.1)
        self.assertEqual(len(self.feed_bytes()), n, "asked for although nobody looks any more")
        self.assertEqual(len(self.backend.feeds()), 1, "the meter has no connection of its own")
        self.assertEqual(self.backend.passed_on(), [])
        for path in ("/dashboard/meter/", "/dashboard/meter/x", "/dashboard/Meter", "/dashboard/listen"):
            self.assertEqual(self.http("GET", path)[::2], (404, ""), path)

    def test_a_guest_gets_no_more_than_a_few_readings_a_second(self):
        self.guest_unit()
        self.live()
        self.meter()
        got = []
        end = time.monotonic() + 3
        i = 0
        while time.monotonic() < end:                       # as fast as it goes, while the hotspot program says twenty a second
            if time.monotonic() > end - 3 + i * 0.05:
                self.backend.push(reading(in_={"peak_db": -3.0 if i % 4 == 1 else -40.0, "clipped": 7 if i % 4 == 2 else 0}))
                i += 1
            got.append(self.meter()[2])
        seen = {m["seq"]: m for m in got if m["in"]}
        self.assertTrue(9 <= len(seen) <= 13, "%d readings in three seconds: four a second" % len(seen))
        self.assertEqual(sorted(seen), list(range(min(seen), max(seen) + 1)))
        for m in list(seen.values())[1:]:
            self.assertEqual((m["in"]["peak"], m["in"]["clip"]), (-3, True), "what was short got lost between two readings")

    def test_a_guest_is_told_when_the_next_reading_is_there(self):
        self.guest_unit()
        self.live()
        self.meter()
        stop = threading.Event()
        self.addCleanup(stop.set)

        def says():
            while not stop.wait(0.05):
                self.backend.push(reading())
        threading.Thread(target=says, daemon=True).start()
        self.assertTrue(wait(lambda: self.meter()[2]["in"], 4))
        got, end = [], time.monotonic() + 5
        while time.monotonic() < end:                       # as the page does it
            got.append(self.meter()[2])
            self.assertTrue(0 < got[-1]["next"] <= 350, got[-1])
            time.sleep(got[-1]["next"] / 1000)
        seqs = [m["seq"] for m in got]
        made = seqs[-1] - seqs[0] + 1
        self.assertTrue(15 <= made <= 22, "%d readings in five seconds" % made)
        self.assertGreaterEqual(len(set(seqs)), made - 2, "not every reading was seen")
        self.assertLessEqual(len(got), made + 4, "%d questions for %d readings" % (len(got), made))
        ages = sorted(m["age"] for m in got)
        self.assertLess(ages[len(ages) // 2], 90, "half of them are older than that when they are given out: %r" % ages)
        stop.set()                                          # nothing comes any more: no hurry either
        time.sleep(0.6)
        self.assertEqual(self.meter()[2]["next"], 350)

    def test_an_old_reading_is_not_given_out(self):
        self.guest_unit()
        self.live()
        got = self.told(reading(), seconds=5, until=lambda m: m["in"] and m["seq"] > 1)[-1]
        self.assertTrue(got["in"])
        first = time.monotonic()                            # the hotspot program says nothing any more
        ages = []
        while time.monotonic() - first < dash.METER_OLD + 1:
            m = self.meter()[2]
            if m["in"] is None:
                break
            ages.append(m["age"])
            time.sleep(0.1)
        self.assertIsNone(m["in"], "still there after %.1f s" % (time.monotonic() - first))
        self.assertIsNone(m["out"])
        self.assertLessEqual(max(ages), dash.METER_OLD * 1000)
        self.assertGreater(ages[-1], ages[0] + 500, "its age stands still")
        # the hotspot program goes away: nothing of before is there when it is back
        self.told(reading(), seconds=1)
        self.backend.close()
        self.assertTrue(wait(lambda: self.meter()[2]["in"] is None, 1.0), "a reading of a hotspot program that is gone")

    def test_another_site_cannot_read_the_meter(self):
        self.guest_unit()
        self.live()
        self.assertEqual(self.meter(host="evil.example")[0], 421)
        for headers in ((("Origin", "http://evil.example"),), (("Sec-Fetch-Site", "cross-site"),), (("Sec-Fetch-Site", "same-site"),), (("Origin", "null"),)):
            self.assertEqual(self.http("GET", "/dashboard/meter", headers=headers)[::2], (403, ""), headers)
        self.assertEqual(self.meter(headers=(("Origin", "http://smartspot.local"), ("Sec-Fetch-Site", "same-origin")))[0], 200)

    def test_the_setup_network_gets_no_monitor(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        os.makedirs(b.env.p(WEB))
        for name, data in FILES.items():
            with open(b.env.p(WEB + "/" + name), "wb") as f:
                f.write(data)
        self.backend = Daemon()
        self.addCleanup(self.backend.close)
        b.world.units["smartspotd.service"] = "active"
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        for path in ("/dashboard/monitor", "/dashboard/meter", "/dashboard/signin", "/dashboard/", "/dashboard/app.js"):
            status, headers, text = self.http("GET", path, address="ap")
            self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""), path)
        time.sleep(1.5)
        self.assertEqual(self.backend.heads, [], "something on the setup network reached the hotspot program")


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class ReadModel(unittest.TestCase):
    """What is chosen from the hotspot program's own words (no socket of its own; held to the sandbox as the rest of
    this file, test_harness.py)."""

    def test_only_what_is_named_and_of_the_right_kind(self):
        self.assertIsNone(dash.project_state(None))
        self.assertIsNone(dash.project_state([1, 2]))
        self.assertIsNone(dash.project_state("state"))
        st = dash.project_state({"type": "state", "node": "x", "radio": [1], "engine": None, "links": "many", "muted": 5, "talker": 7})
        self.assertEqual(st["node"], {"callsign": "", "operator": ""})
        self.assertEqual((st["links"], st["muted"], st["talker"]), ([], [], None))
        self.assertEqual(st["engine"]["state"], "idle")
        st = dash.project_state({"node": {"callsign": "A" * 500 + "\x00<script>", "operator": 5},
                                 "radio": {"freq_hz": "433", "rssi": True, "cos_open": "yes", "bandwidth": {"a": 1}, "ctcss_tx": 88.5},
                                 "engine": {"state": "transmit-now", "rx_link": 1e99, "selected": {"slot": -5, "target": 2 ** 70, "network": "x" * 99}}})
        self.assertEqual(len(st["node"]["callsign"]), 32)
        self.assertEqual(st["node"]["operator"], "")
        self.assertEqual((st["radio"]["freq_hz"], st["radio"]["rssi"], st["radio"]["cos_open"], st["radio"]["bandwidth"], st["radio"]["ctcss_tx"]),
                         (0, -1, False, "", ""))
        self.assertEqual((st["engine"]["state"], st["engine"]["rx_link"], st["engine"]["selected"]["target"]), ("idle", -1, 0))
        self.assertLessEqual(len(st["engine"]["selected"]["network"]), 16)

    def test_no_level_without_a_carrier(self):
        for radio, want in (({"cos_open": False, "rssi": 120}, (False, -1)), ({"rssi": 120}, (False, -1)), ({"cos_open": 1, "rssi": 120}, (False, -1)),
                            ({"cos_open": True, "rssi": 120}, (True, 120)), ({"cos_open": True, "rssi": 0}, (True, 0)), ({"cos_open": True}, (True, -1))):
            got = dash.project_state({"radio": radio})["radio"]
            self.assertEqual((got["cos_open"], got["rssi"]), want, radio)

    def test_a_target_that_is_not_known_is_left_out(self):
        for kind in ("talker", "over"):
            for m in ({}, {"target": 0}, {"target": None}, {"target": "9990"}, {"target": True}, {"target": -5}, {"target": 2 ** 40}):
                self.assertNotIn("target", dash.project_event(dict(m, type=kind, active=True)), (kind, m))
            self.assertEqual(dash.project_event({"type": kind, "target": 9990})["target"], 9990)
        st = dash.project_state({"talker": {"active": True, "slot": 2, "network": "brandmeister", "callsign": "ON0AAA"}})
        self.assertEqual(st["talker"], {"active": True, "slot": 2, "network": "brandmeister", "callsign": "ON0AAA", "name": ""})
        self.assertEqual(dash.project_state({"talker": {"active": True, "target": 2061}})["talker"]["target"], 2061)
        self.assertEqual(dash.project_event({"type": "select"})["target"], 0, "a selection of nothing is one of nothing")

    def test_who_talks_on_brandmeister(self):
        """Its DMR id and what it said it is (its DMR Talker Alias): who is on the air, as its callsign and name are; text,
        and cut short. Left out when there is none, as the hotspot program leaves them out."""
        m = {"type": "talker", "ts": 3, "slot": 2, "network": "brandmeister", "target": 206, "dmr_id": 2060001,
             "alias": "N0BBB Bob in Gent", "callsign": "N0BBB", "name": "Bob", "update": True, "active": True, "x": 1}
        self.assertEqual(dash.project_event(m), {"type": "talker", "ts": 3, "slot": 2, "network": "brandmeister", "target": 206,
                                                 "callsign": "N0BBB", "name": "Bob", "dmr_id": 2060001,
                                                 "alias": "N0BBB Bob in Gent", "update": True, "active": True})
        plain = dash.project_event({"type": "talker", "ts": 3, "slot": 1, "network": "svxlink", "callsign": "N0AAA", "name": "",
                                    "active": True})
        self.assertEqual(sorted(plain), ["active", "callsign", "name", "network", "slot", "ts", "type"])
        for bad in ({"dmr_id": 0}, {"dmr_id": "2060001"}, {"dmr_id": True}, {"dmr_id": -1}, {"dmr_id": 2 ** 40}, {"dmr_id": 1.5},
                    {"alias": ""}, {"alias": 5}, {"alias": None}, {"alias": "\u202e\u2028\x00\x1b"}, {"update": 1},
                    {"update": "yes"}, {"update": False}, {"update": None}):
            got = dash.project_event(dict(bad, type="talker", active=True))
            self.assertEqual([k for k in ("dmr_id", "alias", "update") if k in got], [], bad)
        got = dash.project_event({"type": "talker", "alias": "<b>\u202eB\u00e9\x07</b>" + "x" * 40, "active": True})
        self.assertEqual(got["alias"], ("<b>B\u00e9</b>" + "x" * 40)[:32])
        st = dash.project_state({"talker": {"active": True, "slot": 2, "network": "brandmeister", "target": 206,
                                            "dmr_id": 2060001, "alias": "N0BBB Bob", "callsign": "N0BBB", "name": "Bob",
                                            "update": True}})
        self.assertEqual(st["talker"], {"active": True, "slot": 2, "network": "brandmeister", "target": 206,
                                        "callsign": "N0BBB", "name": "Bob", "dmr_id": 2060001, "alias": "N0BBB Bob"})
        st = dash.project_state({"talker": {"active": True, "network": "brandmeister", "dmr_id": "7", "alias": 7}})
        self.assertEqual(sorted(st["talker"]), ["active", "callsign", "name", "network", "slot"])

    def test_the_station_that_is_heard(self):
        """What it says of itself under its voice, as the hotspot program says it (docs/API.md); of the right kind, in range,
        and with a place only when it is one."""
        said = {"decode": True, "call": "ON4XXX", "radio": "PortaRF", "type": 1, "firmware": "1.2.3", "power_w": 5, "frames": 2, "level_db": -30.1,
                "total_frames": 17, "position": {"lat": 51.21944, "lon": 2.89721, "ambiguity": 0, "heard": 1773490014}}
        self.assertEqual(dash.project_state({"station": said})["station"], said)
        more = dict(said, extra="x", position=dict(said["position"], extra="x"))
        self.assertEqual(dash.project_state({"station": more})["station"], said)
        nobody = {"decode": False, "call": "", "radio": "", "type": 0, "firmware": "", "power_w": 0, "frames": 0, "level_db": 0, "total_frames": 0}
        self.assertEqual(dash.project_state({"station": {}})["station"], nobody)
        for older in ({}, {"station": None}, {"station": [said]}, {"station": "ON4XXX"}):
            self.assertNotIn("station", dash.project_state(older), older)
        for bad in ({"decode": 1}, {"call": 5}, {"call": None}, {"radio": ["x"]}, {"type": 256}, {"type": True}, {"type": 1.5}, {"firmware": 1.2}, {"power_w": "5"},
                    {"power_w": -1}, {"power_w": 1e9}, {"power_w": float("nan")}, {"power_w": True}, {"frames": -1}, {"level_db": 3}, {"level_db": float("-inf")},
                    {"total_frames": 2 ** 40}):
            self.assertEqual(dash.project_state({"station": bad})["station"], nobody, bad)
        got = dash.project_state({"station": {"call": "<b>\u202e\x00" + "x" * 40, "radio": "y" * 99, "firmware": "1" * 99}})["station"]
        self.assertEqual((got["call"], got["radio"], got["firmware"]), ("<b>xxxxxx", "y" * 32, "1" * 8))
        for at in (None, [51, 3], {}, {"lat": 51.2}, {"lon": 2.9}, {"lat": 90.1, "lon": 0}, {"lat": 0, "lon": -180.1}, {"lat": "51", "lon": 3},
                   {"lat": True, "lon": 3}, {"lat": float("nan"), "lon": 3}, {"lat": 51, "lon": float("inf")}):
            self.assertNotIn("position", dash.project_state({"station": dict(said, position=at)})["station"], at)
        for amb, want in ((4, 4), (5, 0), (-1, 0), ("2", 0), (2.0, 0)):
            self.assertEqual(dash.project_state({"station": dict(said, position={"lat": -90, "lon": 180, "ambiguity": amb})})["station"]["position"],
                             {"lat": -90, "lon": 180, "ambiguity": want, "heard": 0}, amb)

    def test_events(self):
        self.assertIsNone(dash.project_event({"type": "config", "section": "control", "key": "password", "value": "x"}))
        for kind in ("log", "announce", "state", "hello", "ping", "pong", "auth", "", None, 5):
            self.assertIsNone(dash.project_event({"type": kind, "text": "x", "msg": "x"}), kind)
        self.assertIsNone(dash.project_event({"id": "c1", "ok": True, "result": {}}))
        self.assertIsNone(dash.project_event([{"type": "over"}]))
        self.assertEqual(dash.project_event({"type": "over", "ts": 5, "dir": "in", "slot": 1, "network": "svxlink", "target": 8, "seconds": 2.25, "x": 1}),
                         {"type": "over", "ts": 5, "dir": "in", "slot": 1, "network": "svxlink", "target": 8, "seconds": 2.2})
        self.assertEqual(dash.project_event({"type": "lock", "kind": "hard", "on": True, "slot": 1, "target": 9, "by": "x"}),
                         {"type": "lock", "ts": 0, "kind": "hard", "on": True, "slot": 1, "target": 9})
        self.assertEqual(sorted(dash.EVENTS), ["call", "follow", "link", "lock", "over", "revert", "select", "talker"])

    def test_the_meter(self):
        def of(*parts):
            return dash.project_meter(list(parts))
        m = of(reading())
        self.assertEqual(sorted(m), ["in", "out", "rate"])
        self.assertEqual((m["rate"], m["out"]), (16000, {"state": "idle"}))
        self.assertEqual(m["in"], {"state": "ok", "carrier": False, "peak": -12, "rms": -15, "clip": False, "bands": [-120] * 4 + [-15] + [-120] * 27})
        # its bands: two and two together, in steps of three
        for bands, want in (({0: -20}, (0, -21)), ({1: -19}, (0, -18)), ({62: -16}, (31, -15)), ({63: -17}, (31, -18)), ({10: -15, 11: -15}, (5, -12)),
                            ({10: -118}, (5, -117)), ({10: -119}, (5, -120)), ({10: 0}, (5, 0)), ({10: 0, 11: 0}, (5, 0))):
            b = of(reading(in_={"bands": bands}))["in"]["bands"]
            self.assertEqual((b[want[0]], [x for i, x in enumerate(b) if i != want[0]]), (want[1], [-120] * 31), bands)
        # several make one: the loudest peak, the average of the rest, and whether anything clipped
        m = of(reading(in_={"peak_db": -30.0, "rms_db": -10.0, "bands": {10: -10}}), reading(in_={"peak_db": -2.6, "rms_db": -120, "clipped": 1, "bands": {}}),
               reading(in_={"peak_db": -40.0, "rms_db": -120, "bands": {}, "carrier": True}))["in"]
        self.assertEqual((m["peak"], m["rms"], m["clip"], m["carrier"], m["bands"][5]), (-3, -15, True, True, -15))
        # the warning is what the hotspot program counted, on the side it counted it: one sample is enough, a high peak is not
        whole, cut = {"peak_db": 0.0, "rms_db": -0.4, "clipped": 0}, {"peak_db": 0.0, "rms_db": -9.0, "clipped": 1}
        for first, then, want in ((whole, whole, False), (cut, whole, True), (whole, cut, True)):
            m = of(reading(out=first), reading(out=then))
            self.assertEqual((m["out"]["clip"], m["out"]["peak"], m["in"]["clip"]), (want, 0, False))
            m = of(reading(in_=first, out=whole), reading(in_=then, out=whole))
            self.assertEqual((m["in"]["clip"], m["out"]["clip"]), (want, False))
        self.assertNotIn("clip", of(reading(out=cut), reading())["out"], "it is over with the transmission")
        # each side for itself, and what is so now counts: nothing that is over is shown
        m = of(reading(out={"bands": {20: -9}}), reading())
        self.assertEqual((m["out"], m["in"]["state"]), ({"state": "idle"}, "ok"))
        m = of(reading(), reading(out={"bands": {20: -9}, "carrier": True}))
        self.assertEqual((m["out"]["bands"][10], m["in"]["bands"][10], "carrier" in m["out"]), (-9, -120, False))
        self.assertEqual(of(reading(), reading(in_={"state": "none"}, out={"state": "none"})), {"rate": 16000, "in": {"state": "none"}, "out": {"state": "none"}})
        self.assertIsNone(of(reading(in_={"bands": None}))["in"]["bands"], "too short for a spectrum")
        self.assertEqual(of(reading(in_={"bands": None}), reading())["in"]["bands"][4], -15)
        self.assertEqual(of(reading(rate=48000))["rate"], 48000)

    def test_a_meter_that_says_something_else(self):
        none = {"rate": 16000, "in": {"state": "none"}, "out": {"state": "none"}}
        self.assertEqual(dash.project_meter([]), none)
        for bad in (None, 5, "meter", [1], {}, {"in": 5, "out": "x"}, {"in": {"state": "loud"}, "out": {"state": CANARY}}, {"in": {"state": ["ok"]}}):
            self.assertEqual(dash.project_meter([bad]), none, bad)
        for k, vs in (("peak_db", (None, "-12", True, 1, -121, float("nan"), float("-inf"), 1e99, [])), ("rms_db", ("x", 0.5, float("inf"))),
                      ("bands", ([], [-15] * 63, [-15] * 65, [-15] * 63 + ["x"], [-15] * 63 + [None], [-15] * 63 + [float("nan")], [-15] * 63 + [3], "x" * 64, {"a": 1})),
                      ("clipped", ("many", -1, None, 1.5))):
            for v in vs:
                m = dash.project_meter([dict(reading(), **{"in": dict(reading()["in"], **{k: v})})])
                self.assertEqual(m["in"], {"state": "none"}, (k, v))
                self.assertEqual(dash.project_meter([dict(reading(), **{"in": dict(reading()["in"], **{k: v})}), reading()])["in"]["peak"], -12, "a good one counts all the same")
        for rate in (0, -1, "16000", None, 1e9, True):
            self.assertEqual(dash.project_meter([reading(rate=rate)]), none, rate)

    def test_the_fixed_words_to_the_hotspot_program(self):
        self.assertEqual(dash.FEED_METER, b'\x81\x8f\x00\x00\x00\x00{"cmd":"meter"}')
        self.assertEqual(dash.FEED_PONG, b"\x8a\x80\x00\x00\x00\x00")
        self.assertTrue(dash.KEY.fullmatch(dash.FEED_KEY))
        self.assertEqual(base64.b64decode(dash.FEED_KEY), b"smartspot-guest-")


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class Settings(unittest.TestCase):
    """What needs no socket (kept with the rest, and so to the same place)."""

    def test_the_frontend_settings(self):
        def load(text):
            b = Bench(self, conf=text)
            log = []
            cfg = config.load(b.env, log.append)
            return cfg["https_frontend_host"], cfg["https_frontend_port"], log

        self.assertEqual(load("")[:2], ("", 8443))
        self.assertEqual(load("https_frontend_host = unit.tail0000.ts.net\nhttps_frontend_port = 9443\n")[:2], ("unit.tail0000.ts.net", 9443))
        for bad in ("Unit.ts.net", "unit", "192.168.1.50", "unit.ts.net:443", "https://unit.ts.net", "*.ts.net", "unit..ts.net",
                    "-unit.ts.net", "unit.ts.net/x", "a" * 250 + ".net"):
            host, _, log = load("https_frontend_host = %s\n" % bad)
            self.assertEqual((host, len(log)), ("", 1), bad)
        for bad in ("80", "443", "1023", "65536", "x"):
            self.assertEqual(load("https_frontend_port = %s\n" % bad)[1], 8443, bad)

    def test_what_the_controller_says_about_the_control_port(self):
        b = Bench(self, callsign="ON0TST-HS")
        b.boot()
        self.assertEqual(b.status()["dashboard"], "", "the control port is off in this configuration")

        def conf(enabled, bind=None):
            with open(b.env.node_conf, encoding="utf-8") as f:
                text = nodeconf.set_key(f.read(), "control", "enabled", enabled)
            if bind is not None:
                text = nodeconf.set_key(text, "control", "bind", bind)
            with open(b.env.node_conf, "w", encoding="utf-8") as f:
                f.write(text)
            return b.status()["dashboard"]

        self.assertEqual(conf("on"), "127.0.0.1:9999", "the daemon's own default")
        for word in ("true", "yes", "1", "ON"):
            self.assertEqual(conf(word), "127.0.0.1:9999", word)
        for word in ("off", "false", "no", "0", "maybe", ""):
            self.assertEqual(conf(word), "", word)
        self.assertEqual(conf("on", "0.0.0.0:9999"), "0.0.0.0:9999")
        # the password of the hotspot program's own login is none of the pages' business
        with open(b.env.node_conf, encoding="utf-8") as f:
            text = nodeconf.set_key(f.read(), "control", "password", ADMIN[1])
        with open(b.env.node_conf, "w", encoding="utf-8") as f:
            f.write(text)
        self.assertNotIn(ADMIN[1], json.dumps(b.status()))

    def test_only_the_units_own_loopback_is_a_control_port(self):
        self.assertEqual(dash.backend_of("127.0.0.1:9999"), ("127.0.0.1", 9999))
        self.assertEqual(dash.backend_of("127.0.0.2:80"), ("127.0.0.2", 80))
        for bad in ("", None, "9999", "0.0.0.0:9999", "192.168.1.50:9999", "localhost:9999", "[::1]:9999", "127.0.0.1", "127.0.0.1:0",
                    "127.0.0.1:65536", "127.0.0.1:9999 ", "127.0.0.1:9999/x", "127.0.0.256:9999", "100.64.0.1:9999", "128.0.0.1:9999"):
            self.assertIsNone(dash.backend_of(bad), bad)

    def test_ready_is_more_than_a_callsign_or_a_network(self):
        self.assertEqual(dash.state(None), (None, "busy"))
        self.assertEqual(dash.state({"callsign": "", "hotspot": "active", "dashboard": "127.0.0.1:9"}), (None, "callsign"))
        for hot, why in (("inactive", "stopped"), ("failed", "failed"), ("activating", "activating"), ("unknown", "stopped"), (None, "stopped")):
            self.assertEqual(dash.state({"callsign": "ON0TST", "hotspot": hot, "dashboard": "127.0.0.1:9"}), (None, why))
        self.assertEqual(dash.state({"callsign": "ON0TST", "hotspot": "active", "dashboard": ""}), (None, "off"))
        self.assertEqual(dash.state({"callsign": "ON0TST", "hotspot": "active"}), (None, "off"))
        for why in ("busy", "callsign", "stopped", "failed", "activating", "off", "silent", "files"):
            self.assertIn(why, dash.NOT_READY)

    def test_the_pages_fetch_nothing_from_elsewhere(self):
        for why in dash.NOT_READY:
            guest = portal.unavailable(why, guest=True).decode()
            for word in ("/etc/", ".conf", "control port", "[control]", "loopback", "files"):
                self.assertNotIn(word, guest, "what a guest is told when the dashboard is away (%s)" % why)
            self.assertIn("<a href='/dashboard/signin'>sign in</a>", guest)
        for body in (portal.landing("t" * 24), portal.landing("t" * 24, None, "dashboard"), portal.unavailable("callsign"),
                     portal.unavailable("silent", guest=True),
                     portal.page("x", "<section></section>", nav=portal.SETUP)):
            text = body.decode().replace('xmlns="http://www.w3.org/2000/svg"', "")      # the name of the drawn logo's format: nothing is fetched for it
            for word in ("http://", "https://", "//fonts", "@import", "url(", "<script", "<img", "<link", "<iframe", "TailChaser"):
                self.assertNotIn(word, text)
            self.assertIn("Smart<b>SPOT</b>", text)
        self.assertEqual(portal.CSP, "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.assertIn("<meta http-equiv=refresh content=5>", portal.unavailable("silent").decode())
        self.assertNotIn("http-equiv", portal.landing("t" * 24).decode())

    @unittest.skipUnless(os.path.isfile(os.path.join(SOURCE_WEB, "app.js")), "the dashboard's own files are not next to image/ here")
    def test_the_dashboards_own_files(self):
        with open(os.path.join(SOURCE_WEB, "app.js"), encoding="utf-8") as f:
            js = f.read()
        with open(os.path.join(SOURCE_WEB, "index.html"), encoding="utf-8") as f:
            page = f.read()
        with open(os.path.join(SOURCE_WEB, "style.css"), encoding="utf-8") as f:
            css = f.read()
        self.assertIn("(PROXIED ? '/dashboard/ws' : '/')", js, "the dashboard does not open its WebSocket where the pages pass it on")
        self.assertIn("location.protocol === 'https:' ? 'wss://' : 'ws://'", js)
        self.assertIn("fetch('/dashboard/session'", js)
        # behind the setup pages: a guest's read model; and nothing of the hotspot's own login
        self.assertIn("fetch('/dashboard/monitor', { cache: 'no-store', credentials: 'omit' })", js)
        self.assertIn("if (GUEST) return Promise.resolve({ ok: false, error: 'read-only' });", js)
        self.assertIn("$('login').remove();", js)
        self.assertIn("if (PROXIED) return;                                 /* the setup code is the one sign-in there */", js)
        self.assertIn("if (!PROXIED) { try { creds = JSON.parse(sessionStorage.getItem('ah_auth')", js)
        self.assertEqual(js.count("sessionStorage.setItem("), 1, "something more is kept in the browser")
        self.assertIn("if (PROXIED) return Promise.resolve({ ok: false, error: 'not here' });\n  return login(user, pass)", js)
        self.assertIn('<a href="/dashboard/signin" id="navSign" hidden>Sign in</a>', page)
        self.assertIn('id="guestNote" hidden>', page)
        self.assertIn("body.portal .tab[data-page=system], body.portal #page-system, body.portal #btnLogin { display: none !important; }", css)
        self.assertIn("body.guest .tab[data-page=links], body.guest #page-links { display: none !important; }", css)
        # the Links tab there: asked of the setup pages for who is signed in, never of the hotspot program; gone for a guest
        self.assertIn("fetch('/dashboard/links', { cache: 'no-store', credentials: 'same-origin' })", js)
        self.assertIn("if (PROXIED) { if (!GUEST) linksLoad(); return; }", js)
        self.assertIn("if (linksBusy) return Promise.resolve(null);", js)
        self.assertEqual(js.count("fetch('/dashboard/links'"), 2, "the links are asked for or changed somewhere else too")
        self.assertIn("linksPost('lookup', on ? { on: true, agree: true } : { on: false })", js, "the address lookup is switched as the links are changed")
        # ... with what somebody typed and did not save: not thrown away when the session is over
        self.assertIn("if (!linksUnsaved() && !ctUnsaved()) { location.reload(); return; }", js)
        # its address lookup: one question to the unit for a press of the button or Enter, and never the older one, which
        # asks OpenStreetMap's public service from the browser (that is the hotspot program's own page's). When the owner has chosen
        # that public service for the unit, the unit asks it, and the page says whose the data is, with a link (tests/web/lookup_test.js)
        self.assertEqual(js.count("fetch('/dashboard/lookup'"), 1)
        self.assertEqual((js.count("geoGo"), js.count("onclick = geoGo;"), js.count("ev.preventDefault(); geoGo();")), (3, 1, 1), "something else asks too")
        card = js.split("function nodeCard(node)", 1)[1].split("\n}\n", 1)[0]
        here, _, alone = card.partition("    return card;\n  }\n")
        self.assertIn("if (PROXIED) {", here)
        self.assertIn("geoBox()", here)
        self.assertNotIn("geoLookup", here)
        self.assertIn("geoLookup(card)", alone)
        guest = js.split("function guestStart()", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("['page-links'].forEach(id => $(id).remove());", guest, "a guest's page keeps the Links editor")
        self.assertIn("document.querySelectorAll('.tab[data-page=links]').forEach(t => t.remove());", guest)
        self.assertIn("['page-system'].forEach(id => $(id).remove()),", js)
        self.assertIn('<a href="/setup/">System</a>', page)
        self.assertIn('id="surfNav" aria-label="Sections" hidden', page, "the link to the setup page shows where there is none")
        for text, name in ((page, "index.html"), (css, "style.css")):
            for word in ("http://", "https://", "@import", "fonts.g", "url("):
                self.assertNotIn(word, text.split("*/", 1)[1] if name == "style.css" else text, "%s fetches from elsewhere (%s)" % (name, word))
        self.assertEqual([line.strip() for line in page.splitlines() if "<script" in line],
                         ['<script src="update.js" defer></script>', '<script src="app.js"></script>'])
        self.assertEqual(sorted(set(re.split("['\"`]", u)[0] for u in js.split("https://")[1:])),
                         ["nominatim.openstreetmap.org/search", "nominatim.openstreetmap.org/search?format=json&limit=1&addressdetails=1&q=",
                          "operations.osmfoundation.org/policies/nominatim/",
                          "www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=${zoom}/${lat}/${lon}", "www.openstreetmap.org/copyright"])
        # the endpoint is named to whoever is asked to switch it on, and never fetched by the page; its usage policy is a link
        self.assertEqual(js.count("GEO_OSM_SEARCH"), 3)
        self.assertEqual(re.findall(r"\$\{GEO_OSM_SEARCH\}", js), ["${GEO_OSM_SEARCH}"] * 2)
        self.assertEqual(js.count("GEO_POLICY"), 2)
        self.assertIn('<a href="${GEO_POLICY}" target="_blank" rel="noopener noreferrer">', js)
        self.assertEqual(js.count('<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">'), js.count("www.openstreetmap.org/copyright"))
        # where a station that is heard says it is: the address of one link that opens in a new tab, and nothing the page asks for
        self.assertEqual(js.count("www.openstreetmap.org/?"), js.count("link.href = `https://www.openstreetmap.org/?mlat="))
        self.assertIn('<a id="stationWhere" target="_blank" rel="noopener noreferrer" hidden></a>', page)
        for name in dash.FILES.values():
            self.assertTrue(os.path.isfile(os.path.join(SOURCE_WEB, name[0])))

    @unittest.skipUnless(os.path.isfile(os.path.join(SOURCE_WEB, "app.js")), "the dashboard's own files are not next to image/ here")
    def test_one_name_for_every_link_everywhere(self):
        # SvxLink, D-STAR and Fusion are there up to ten times: the first is number 1 wherever a person reads it, and
        # still has no number in the configuration ([reflector]) and in the slot map (svxlink)
        with open(os.path.join(SOURCE_WEB, "app.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertEqual(js.count("function linkTitle("), 1)
        self.assertNotIn("NET_TITLE", js, "a second list of names")
        for name in ("'SvxLink'", "'D-STAR'", "'Fusion'", "'BrandMeister'", "'AllStar'", "'EchoLink'"):
            at = [line for line in js.splitlines() if name in line]
            self.assertTrue(at and all("LINK_NAMES" in line for line in at), "%s is written down somewhere else too: %s" % (name, at))
        # where a link is named: "+ Add node", the cards, the slot map, the question about a certificate (the aliases are retired)
        for use in ('<option value="${s}">${esc(linkTitle(s))}</option>', '>${esc(linkTitle(t))}</option>', '${esc(linkTitle(sec))}</h3>',
                    'obj.name || linkTitle(sec)'):
            self.assertIn(use, js)
        # ... and what is sent and kept: the tokens and the sections as ever, the first one without a number
        self.assertIn("const _instTokens = (base) => Array.from({ length: CFG_MAX_INSTANCES }, (_, i) => i === 0 ? base : base + (i + 1));", js)
        self.assertIn("const val = sel.value + '+'.repeat(priority);", js)


if __name__ == "__main__":
    unittest.main()
