#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""System → This unit: what the unit's interfaces are on (netinfo.py), for who may see it
and for nobody else.

  Words   what is made of NetworkManager's words: the kinds of addresses, the default routes
  Asked   the controller's "netinfo" on a World (sim.py): the cable, Wi-Fi, both, the setup
          network, NetworkManager away; what it asks (no scan), what it keeps, what it logs
  Pages   the real pages over HTTP: the System page of who is signed in, on the normal network
          and through the owner's HTTPS frontend, the page of the setup network; and where it is
          not (before signing in, the dashboard's Monitor)

Every network name, address and code here is made up. Pages opens sockets, so this file only
runs in the tests container without a network (test_harness.py: PROGRAM_TESTS).
"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import netinfo, portal                        # noqa: E402  pylint: disable=wrong-import-position

HOME = {"psk": "correct horse 42", "signal": 70}
ODD = "<b>Caf\u00e9</b> \"&amp;'x:\\"              # a name somebody could give a network: 23 bytes of the 32 there may be
SHOW = "nmcli -t -f " + netinfo.FIELDS + " device show"


@unittest.skipIf(sandbox(), "a file whose pages open sockets, and this is " + sandbox())
class Words(unittest.TestCase):
    def test_what_kind_of_address(self):
        for a, want in (("192.168.1.50/24", "lan"), ("10.1.2.3/8", "lan"), ("172.16.0.1/12", "lan"), ("169.254.3.4/16", "link-local"),
                        ("100.64.0.7/10", "shared"), ("100.101.102.103/32", "shared"), ("198.51.100.7/24", "public"),
                        ("fe80::ba27:ebff:fe12:3456/64", "link-local"), ("fd00::1/64", "unique-local"), ("fd7a:115c:a1e0::1234/128", "unique-local"),
                        ("2001:db8::7/64", "global"), ("3fff::1/64", "global"), ("::ffff:192.168.1.5/128", "other"),
                        ("127.0.0.1/8", None), ("::1/128", None), ("0.0.0.0/0", None), ("::/0", None), ("ff02::1/128", None), ("224.0.0.1/32", None),
                        ("", None), ("x", None), ("192.168.1.300/24", None), (None, None), (5, None)):
            self.assertEqual(netinfo.scope(a), want, a)

    def test_the_default_route_and_its_metric(self):
        m = netinfo.default_metric
        self.assertEqual(m(["dst = 192.168.1.0/24, nh = 0.0.0.0, mt = 100", "dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 100"], 4), 100)
        self.assertEqual(m(["dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 100, table=254"], 4), 100)
        self.assertEqual(m(["dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 600", "dst = 0.0.0.0/0, nh = 192.168.1.2, mt = 20"], 4), 20)
        self.assertEqual(m(["dst = 0.0.0.0/0, nh = 192.168.1.1"], 4), netinfo.NO_METRIC)
        self.assertEqual(m(["dst = ::/0, nh = fe80::1, mt = 1024"], 6), 1024)
        self.assertIsNone(m(["dst = ::/0, nh = fe80::1, mt = 1024"], 4))
        self.assertIsNone(m(["dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 100"], 6))
        for bad in ("dst = 192.168.1.0/24, nh = 0.0.0.0, mt = 100", "0.0.0.0/0 via 192.168.1.1 metric 100", "dst = 0.0.0.0/0 nh = 192.168.1.1",
                    "dst = default, nh = 192.168.1.1, mt = 100", "dst = 0.0.0.0/0, nh = 192.168.1.1, mt = -1", "dst = 0.0.0.0/0, nh = , mt = 1", "",
                    "dst = 0.0.0.0/0", "dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 100, mt = 5", "dst = 0.0.0.0/0, nh = 192.168.1.1, table=254, mt = 5",
                    "dst = 0.0.0.0/0, nh = gateway, mt = 100", "dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 12345678901", None, 7):
            self.assertIsNone(m([bad], 4), bad)
        self.assertIsNone(m(None, 4))
        self.assertEqual(m(["dst = 0.0.0.0/0, nh = 192.168.1.1, mt = 5, table=254, onlink"], 4), 5)

    def test_the_network_the_radio_is_on_from_the_list_it_has(self):
        class Env:                      # NetworkManager's words, as nmcli -t writes them (a ':' in a name as '\\:')
            def __init__(self, rc, out):
                self.rc, self.out, self.asked = rc, out, []

            def run(self, argv, timeout):
                self.asked.append((argv, timeout))
                return self.rc, self.out, ""
        for out, want in (("no:Other:40\nyes:Home:57\n", ("Home", 57)), ("yes:a\x07b\\:c\x1bd:57\n", ("a?b:c?d", 57)),
                          ("yes::0\n", ("", 0)), ("yes:--:100\n", ("--", 100)), ("yes:Home:101\n", ("Home", None)),
                          ("yes:Home:\n", ("Home", None)), ("yes:Home:-5\n", ("Home", None)), ("no:Home:57\n", (None, None)),
                          ("", (None, None)), ("yes:Home\n", (None, None)), ("yes:%s:50\n" % ("x" * 100), ("x" * 64, 50)),
                          ("yes:Caf\u00e9 \U0001F4E1:12\n", ("Caf\u00e9 \U0001F4E1", 12))):
            env = Env(0, out)
            self.assertEqual(netinfo._wifi(env, "wlan0"), want, out)        # pylint: disable=protected-access
            self.assertEqual(env.asked, [(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no"], 10)])
        self.assertEqual(netinfo._wifi(Env(8, "yes:Home:57\n"), "wlan0"), (None, None))       # pylint: disable=protected-access


@unittest.skipIf(sandbox(), "a file whose pages open sockets, and this is " + sandbox())
class Asked(unittest.TestCase):
    def unit(self, cable=True, wifi=None, ethernet=True, hidden=False):
        b = self.b = Bench(self, ethernet=ethernet)
        b.world.air["Home"] = dict(HOME, hidden=hidden)
        b.world.air[ODD] = dict(HOME, signal=42)
        b.world.cable = cable
        if wifi:
            b.preset_wifi(wifi, b.world.air[wifi]["psk"])
        b.boot()
        return b

    def look(self):
        self.b.world.now += netinfo_fresh()            # what was asked before counts no more
        a = self.b.ask({"op": "netinfo"})
        self.assertEqual(a["ok"], True)
        return a["net"]

    def one(self, net, dev):
        got = [i for i in net["ifaces"] if i["dev"] == dev]
        self.assertEqual(len(got), 1, net)
        return got[0]

    def test_on_the_cable(self):
        b = self.unit()
        b.until(lambda: b.state == "online", 60, "online")
        os.makedirs(b.env.p("/sys/class/net/eth0"))
        for name, text in (("speed", "1000\n"), ("duplex", "full\n")):
            with open(b.env.p("/sys/class/net/eth0/" + name), "w", encoding="ascii") as f:
                f.write(text)
        net = self.look()
        self.assertEqual(net["uplink"], "eth0")
        eth = self.one(net, "eth0")
        self.assertEqual({k: eth[k] for k in ("kind", "state", "carrier", "speed", "duplex", "uplink", "setup")},
                         {"kind": "ethernet", "state": "connected", "carrier": True, "speed": 1000, "duplex": "full", "uplink": True, "setup": False})
        self.assertEqual(eth["ipv4"], [{"address": "192.168.1.50/24", "scope": "lan"}])
        self.assertEqual(eth["ipv6"], [{"address": "fe80::94dd:3cff:fe39:8b1d/64", "scope": "link-local"}])
        wlan = self.one(net, "wlan0")
        self.assertNotEqual(wlan["state"], "connected")
        self.assertEqual((wlan["ssid"], wlan["signal"], wlan["ipv4"], wlan["uplink"]), (None, None, [], False))
        self.assertEqual(sorted(i["dev"] for i in net["ifaces"]), ["eth0", "wlan0"], "nothing else: no loopback, tunnel, bridge or p2p")

    def test_what_the_driver_says_of_the_cable_and_what_it_does_not(self):
        b = self.unit()
        b.until(lambda: b.state == "online", 60, "online")
        os.makedirs(b.env.p("/sys/class/net/eth0"))
        for speed, duplex, want in (("100\n", "half\n", (100, "half")), ("-1\n", "unknown\n", (None, None)), ("", "", (None, None)),
                                    ("1000 Mb/s", "Full", (None, None)), ("99999999\n", "full\n", (None, "full")), ("0\n", "full\n", (None, "full")),
                                    ("10000\n", "half duplex\n", (10000, None))):
            for name, text in (("speed", speed), ("duplex", duplex)):
                with open(b.env.p("/sys/class/net/eth0/" + name), "w", encoding="ascii") as f:
                    f.write(text)
            eth = self.one(self.look(), "eth0")
            self.assertEqual((eth["speed"], eth["duplex"]), want, (speed, duplex))
        for name in ("speed", "duplex"):
            os.remove(b.env.p("/sys/class/net/eth0/" + name))
        eth = self.one(self.look(), "eth0")
        self.assertEqual((eth["speed"], eth["duplex"]), (None, None), "a driver that has no such files")

    def test_a_cable_without_a_link_is_said_and_its_speed_not_asked(self):
        b = self.unit(cable=False, wifi="Home")
        b.until(lambda: b.state == "online", 90, "online on Wi-Fi")
        os.makedirs(b.env.p("/sys/class/net/eth0"))
        with open(b.env.p("/sys/class/net/eth0/speed"), "w", encoding="ascii") as f:
            f.write("1000\n")
        eth = self.one(self.look(), "eth0")
        self.assertEqual((eth["carrier"], eth["speed"], eth["duplex"], eth["state"], eth["ipv4"]), (False, None, None, "unavailable", []))

    def test_on_wifi_the_name_of_the_network_it_is_on(self):
        b = self.unit(cable=False, wifi="Home", ethernet=False)
        b.until(lambda: b.state == "online", 90, "online on Wi-Fi")
        net = self.look()
        self.assertEqual(net["uplink"], "wlan0")
        self.assertEqual([i["kind"] for i in net["ifaces"]], ["wifi"], "a Zero 2 W: no cable socket")
        wlan = self.one(net, "wlan0")
        self.assertEqual({k: wlan[k] for k in ("state", "ssid", "signal", "uplink", "setup")},
                         {"state": "connected", "ssid": "Home", "signal": 70, "uplink": True, "setup": False})
        self.assertEqual(wlan["ipv4"], [{"address": "192.168.7.23/24", "scope": "lan"}])
        asked = [c for c, _ in b.world.calls if c[:4] == ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL"]]
        self.assertEqual(asked[-1], ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no"])

    def test_the_name_in_the_air_not_that_of_the_profile(self):
        b = self.unit(cable=False, ethernet=False)
        uuid = b.preset_wifi("Home", HOME["psk"])
        b.world.profiles.clear()
        b.world.reload_profiles()
        b.boot()
        b.until(lambda: b.state == "online", 90, "online on Wi-Fi")
        self.assertIn(uuid, b.world.profiles)
        b.world.air["Home"]["signal"] = 33                 # what the radio has now, not what the list said before
        self.assertEqual((self.one(self.look(), "wlan0")["ssid"], self.one(self.look(), "wlan0")["signal"]), ("Home", 33))

    def test_a_network_that_does_not_show_its_name(self):
        b = self.unit(cable=False, ethernet=False, hidden=True)
        self.assertEqual(b.ask({"op": "wifi", "ssid": "Home", "psk": HOME["psk"], "hidden": True})["ok"], True)
        b.until(lambda: b.state == "online", 120, "online on a hidden network")
        self.assertEqual(self.one(self.look(), "wlan0")["ssid"], "", "not the name of the profile")

    def test_an_odd_name_comes_as_it_is_and_goes_nowhere_else(self):
        b = self.unit(cable=False, ethernet=False)
        b.until(b.ap_up, 60, "the setup network")
        self.assertEqual(b.ask({"op": "wifi", "ssid": ODD, "psk": HOME["psk"]}), {"ok": True, "ssid": ODD})
        b.until(lambda: b.state == "online", 120, "online")
        n = len(b.logs)
        self.assertEqual(self.one(self.look(), "wlan0")["ssid"], ODD)
        self.assertEqual(b.logs[n:], [], "nothing of it is logged")

    def test_both_and_which_one_is_the_way_out(self):
        b = self.unit(wifi="Home")
        b.until(lambda: b.state == "online" and b.world.active_ssid() == "Home", 120, "on both")
        self.assertEqual(self.look()["uplink"], "eth0", "100 is less than 600")
        w = b.world
        for eth, wifi, words, want in ((100, 50, None, "wlan0"), (100, 100, None, ""), (None, 600, None, "wlan0"), (100, None, None, "eth0"),
                                       (None, None, None, ""), (100, 600, lambda d, nh, mt: "%s via %s metric %s" % (d, nh, mt), ""),
                                       (100, 600, lambda d, nh, mt: "dst = %s, nh = %s" % (d, nh), ""),
                                       (100, 600, lambda d, nh, mt: "dst = %s, nh = %s, mt = %d, table=254" % (d, nh, mt), "eth0")):
            w.eth_metric, w.wifi_metric, w.route_words = eth, wifi, words
            net = self.look()
            self.assertEqual(net["uplink"], want, (eth, wifi))
            self.assertEqual([i["dev"] for i in net["ifaces"] if i["uplink"]], [want] if want else [])
            self.assertEqual(self.one(net, "wlan0")["ssid"], "Home")

    def test_the_setup_network_is_no_way_out(self):
        b = self.unit(cable=False)
        b.until(b.ap_up, 60, "the setup network")
        net = self.look()
        wlan = self.one(net, "wlan0")
        self.assertEqual((wlan["setup"], wlan["ssid"], wlan["uplink"], net["uplink"]), (True, None, False, ""))
        self.assertEqual(wlan["ipv4"], [{"address": "192.168.249.1/24", "scope": "lan"}])
        self.assertFalse([c for c, _ in b.world.calls if c[:4] == ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL"]], "nor is its own name asked")

    def test_a_tunnel_and_a_bridge_are_not_ways_onto_the_network_here(self):
        b = self.unit()
        b.world.vpn = True
        b.until(lambda: b.state == "online", 60, "online")
        net = self.look()
        self.assertEqual(sorted(i["dev"] for i in net["ifaces"]), ["eth0", "wlan0"])
        self.assertNotIn("100.101.102.103", json.dumps(net))

    def test_networkmanager_away(self):
        b = self.unit()
        b.until(lambda: b.state == "online", 60, "online")
        b.world.nm_running = False
        self.assertEqual(self.look(), {"ok": False, "uplink": "", "ifaces": []})

    def test_asked_no_more_than_that_and_changes_nothing(self):
        b = self.unit(wifi="Home")
        b.until(lambda: b.state == "online" and b.world.active_ssid() == "Home", 120, "on both")
        before = len(b.world.calls)
        profiles, units = json.dumps(b.world.profiles, sort_keys=True), dict(b.world.units)
        for _ in range(5):
            self.assertEqual(b.ask({"op": "netinfo"})["ok"], True)
        calls = [" ".join(c) for c, _ in b.world.calls[before:]]
        self.assertEqual(calls, [SHOW, "nmcli -t -f ACTIVE,SSID,SIGNAL device wifi list ifname wlan0 --rescan no"], "kept for a moment")
        b.world.now += netinfo_fresh()
        b.ask({"op": "netinfo"})
        self.assertEqual(len(b.world.calls) - before, 4, "and asked again after it")
        self.assertEqual((json.dumps(b.world.profiles, sort_keys=True), b.world.units, b.world.scan_asked), (profiles, units, None))
        self.assertFalse([c for c in calls if "rescan" in c and "--rescan no" not in c])


def netinfo_fresh():
    from smartspot_setup import daemon                 # pylint: disable=import-outside-toplevel
    return daemon.NETINFO_FRESH + 0.5


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_lan.Pages):
    NAME = "unit.tail0000.ts.net"                      # made up

    def system(self, **kw):
        status, headers, text = self.http("GET", "/setup/", **kw)
        self.assertEqual(status, 200)
        return headers, text

    def section(self, text):
        return text.split("<h2>This unit</h2>", 1)[1].split("</section>", 1)[0]

    def test_the_system_page_says_what_each_interface_is_on(self):
        self.online_on_the_cable()
        self.until(lambda: self.b.state == "online", 30, "online")
        cookie = self.sign_in()
        headers, text = self.system(cookie=cookie)
        part = self.section(text)
        for must in ("Way out to the internet (uplink): Cable (Ethernet), <code>eth0</code>.", "<b>Cable (Ethernet)</b> <code>eth0</code>",
                     "<span class='pill ok'>connected</span>", "<span class='pill ok'>uplink</span>", "<dt>Link</dt><dd>cable in, speed not reported, duplex not reported</dd>",
                     "<code>192.168.1.50/24</code> local network", "<code>fe80::94dd:3cff:fe39:8b1d/64</code> link-local: this cable or Wi-Fi only",
                     "<b>Wi-Fi</b> <code>wlan0</code>"):
            self.assertIn(must, part)
        self.assertIn("On your network as <code>smartspot.local</code>", part, "the line that was there stays")
        self.assertTrue(headers["content-security-policy"].startswith(portal.CSP))
        self.assertNotIn("<script", part)
        self.assertEqual(text.count("<dl"), text.count("</dl>"))

    def test_who_is_not_signed_in_is_told_none_of_it(self):
        b = self.start(cable=True, wifi="Home")
        self.until(lambda: b.state == "online" and b.world.active_ssid() == "Home" and self.reachable(test_lan.ETH), 120, "on both")
        before = len(b.world.calls)
        _, text = self.system()
        for word in ("Home", "eth0", "wlan0", "192.168.1.50", "uplink", "Cable (Ethernet)", "fe80::"):
            self.assertNotIn(word, text)
        self.assertFalse([c for c, _ in b.world.calls[before:] if "ACTIVE,SSID,SIGNAL" in c or netinfo.FIELDS in c], "not even asked")
        cookie = self.sign_in()
        _, text = self.system(cookie=cookie)
        self.assertIn("<dt>Network</dt><dd><code>Home</code></dd><dt>Signal</dt><dd>70 %</dd>", text)

    def test_a_network_name_is_text_on_the_page(self):
        b = self.start(cable=False)
        b.world.air[ODD] = dict(HOME)
        self.until(lambda: b.ap_up() and self.reachable("ap"), 60, "the setup network")
        self.http("POST", "/wifi", {"token": self.token(address="ap"), "ssid": ODD, "psk": HOME["psk"]}, address="ap")
        self.until(lambda: b.state == "online" and self.reachable(test_lan.WIFI), 120, "online on Wi-Fi")
        n = len(self.unit.logs)
        cookie = self.sign_in(address=test_lan.WIFI)
        _, text = self.system(cookie=cookie, address=test_lan.WIFI)
        part = self.section(text)
        self.assertIn("<dt>Network</dt><dd><code>%s</code></dd>" % portal.esc(ODD), part)
        self.assertIn("&lt;b&gt;Caf\u00e9&lt;/b&gt; &quot;&amp;amp;&#x27;x:\\", part)
        self.assertNotIn("<b>Caf", part)
        self.assertEqual(self.unit.logs[n:], [], "the pages logged something")

    def test_the_page_of_the_setup_network_says_it(self):
        b = self.start(cable=False)
        self.until(lambda: b.ap_up() and self.reachable("ap"), 60, "the setup network")
        status, _, text = self.http("GET", "/", address="ap")
        self.assertEqual(status, 200)
        part = self.section(text)
        for must in ("Way out to the internet (uplink): none.", "<dt>Network</dt><dd>the unit's own setup network</dd>",
                     "<dt>Link</dt><dd>no cable, or nothing at its other end</dd>", "<code>192.168.249.1/24</code> local network"):
            self.assertIn(must, part)

    def test_through_the_owners_https_frontend_for_who_is_signed_in(self):
        port = test_dash.Dash.front_port(self)
        b = self.start(cable=True, conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (self.NAME, port))
        self.until(lambda: b.state == "online" and self.reachable(test_lan.ETH), 60, "online")
        self.unit.port = lambda address, real=self.unit.port: port if address == "front" else real(address)
        there = {"address": "front", "host": self.NAME}
        _, text = self.system(**there)
        self.assertNotIn("eth0", text)
        _, headers, _ = self.http("POST", "/login", {"token": self.token(**there), "code": b.c.net.claim}, headers=(("Origin", "https://" + self.NAME),), **there)
        _, text = self.system(cookie=headers["set-cookie"].split(";")[0], **there)
        self.assertIn("<b>Cable (Ethernet)</b> <code>eth0</code>", self.section(text))
        self.assertNotIn("100.", self.section(text), "the tailnet has its own place")

    def test_networkmanager_away_is_said(self):
        b = self.online_on_the_cable()
        cookie = self.sign_in()
        b.world.nm_running = False
        b.world.now += netinfo_fresh()
        _, text = self.system(cookie=cookie)
        self.assertIn("What the interfaces are on is not known now: NetworkManager did not answer.", self.section(text))

    def test_the_dashboards_monitor_has_none_of_it(self):
        with open(os.path.join(os.path.dirname(portal.__file__), "dash.py"), encoding="utf-8") as f:
            self.assertFalse(re.search(r"netinfo|ssid", f.read(), re.I), "the Monitor's read model names it")


if __name__ == "__main__":
    unittest.main(verbosity=2)
