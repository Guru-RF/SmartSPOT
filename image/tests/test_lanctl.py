#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Port 80 on the unit's normal network, the controller's part: where the
setup pages may listen (which interfaces, which addresses, following them as
they change), this unit's own setup code, and who may ask what about it.

Starts nothing and opens nothing: the real controller on a World (sim.py),
as test_matrix.py. The pages themselves, over HTTP, are test_lan.py; real
interfaces are test_system.py. Every code and passphrase here is made up.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import Bench                                          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import netctl                                 # noqa: E402  pylint: disable=wrong-import-position

LAN_UNIT = "smartspot-setup-lan.service"
AP_UNIT = "smartspot-setup-portal.service"
ETH = "192.168.1.50"                                               # what the World's LAN gives the unit
ACCESS = "/boot/firmware/SMARTSPOT-ACCESS.txt"
CODE_PLACES = [ACCESS, "/run/issue.d/smartspot-code.issue", "/var/lib/smartspot-setup/state.json"]


def lan_conf(b):
    return b.read("/run/smartspot-setup/lan.conf")


class Listening(unittest.TestCase):
    def test_the_owners_address_service_is_handed_on_as_it_is_written(self):
        # the controller only passes it on, to who asks it (lookup.py); it is in effect from the next start of the controller
        b = Bench(self, conf="geocoder_url = https://geocoder.example.net:8443/nominatim\nhttps_frontend_host = unit.tail0000.ts.net\n")
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertEqual(lan_conf(b).splitlines()[-3:], ["front=8443 unit.tail0000.ts.net", "geocoder=https://geocoder.example.net:8443/nominatim",
                                                         "geocoder_by=conf"])        # and who chose it (the Links tab cannot change it)
        self.assertFalse([c for c, _ in b.world.calls if "geocoder" in " ".join(c)], "a program was run for it")
        for bad in ("https://nominatim.openstreetmap.org", "http://geocoder.example.net", "https://geocoder.example.net/ extra"):
            b = Bench(self, conf="geocoder_url = %s\n" % bad)
            b.world.cable = True
            b.boot()
            b.until(lambda: b.state == "online", 30, "online on the cable, whatever is in that line")    # pylint: disable=cell-var-from-loop
            self.assertNotIn("geocoder", lan_conf(b), bad)
        # OpenStreetMap's public service, by the word that chooses it: who reads it knows what that is
        b = Bench(self, conf="geocoder_url = openstreetmap-public\n")
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertEqual(lan_conf(b).splitlines()[-2:], ["geocoder=openstreetmap-public", "geocoder_by=conf"])

    # ---- OpenStreetMap's public service switched on on the Links tab; setup.conf comes first, and "off" there is no lookup

    def online(self, conf=""):
        b = Bench(self, conf=conf, callsign="ON0TST-HS")
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        return b

    def test_switched_on_with_a_yes_and_off_again(self):
        b = self.online()
        self.assertNotIn("geocoder", lan_conf(b), "nobody chose one")
        for bad in ({"on": True}, {"on": True, "agree": False}, {"on": True, "agree": 1}, {"on": "yes", "agree": True}, {"on": 1, "agree": True},
                    {"on": None}, {}, {"on": False, "agree": True}, {"on": True, "agree": True, "url": "https://geocoder.example.net/"},
                    {"on": True, "agree": True, "geocoder_url": "https://geocoder.example.net/"}):
            self.assertEqual(b.ask(dict(bad, op="lookup-set")), {"ok": False, "error": "Bad request"}, bad)
        self.assertNotIn("geocoder", lan_conf(b))
        calls = len(b.world.calls)
        ans = b.ask({"op": "lookup-set", "on": True, "agree": True})
        self.assertEqual((ans.pop("apply", "none"), ans), (b.ask({"op": "links-get"})["apply"], {"ok": True, "changed": True, "lookup": "openstreetmap-public"}))
        self.assertEqual(lan_conf(b).splitlines()[-2:], ["geocoder=openstreetmap-public", "geocoder_by=page"])
        self.assertEqual(b.world.calls[calls:], [], "a program was run for it")
        self.assertIs(json.loads(b.read("/var/lib/smartspot-setup/state.json"))["osm_lookup"], True)
        self.assertEqual(b.ask({"op": "lookup-set", "on": True, "agree": True})["changed"], False)
        b.boot()                                        # a restart: still on, and nothing is asked by that
        b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertEqual(lan_conf(b).splitlines()[-2:], ["geocoder=openstreetmap-public", "geocoder_by=page"])
        ans = b.ask({"op": "lookup-set", "on": False})
        self.assertEqual((ans["ok"], ans["changed"], ans["lookup"]), (True, True, ""))
        self.assertNotIn("geocoder", lan_conf(b))
        self.assertTrue(any("switched off on the Links tab" in x for x in b.logs))

    def test_what_setup_conf_says_comes_first(self):
        for conf, line, by in (("geocoder_url = https://geocoder.example.net/\n", "geocoder=https://geocoder.example.net/", "conf"),
                               ("geocoder_url = openstreetmap-public\n", "geocoder=openstreetmap-public", "conf"),
                               ("geocoder_url = off\n", None, "conf"),
                               ("geocoder_url = openstreetmap-public\ngeocoder_url = off\n", None, "conf"),
                               ("geocoder_url = off\ngeocoder_url = openstreetmap-public\n", None, "conf")):
            b = self.online(conf)
            want = ([line] if line else []) + ["geocoder_by=" + by]
            self.assertEqual([x for x in lan_conf(b).splitlines() if x.startswith("geocoder")], want, conf)
            for req in ({"on": True, "agree": True}, {"on": False}):
                ans = b.ask(dict(req, op="lookup-set"))
                self.assertEqual(ans["ok"], False, (conf, req))
                self.assertIn("setup.conf", ans["error"])
            self.assertEqual([x for x in lan_conf(b).splitlines() if x.startswith("geocoder")], want, conf)
        # switched on here, and then a line in setup.conf: that line counts, and the switch waits behind it
        b = self.online()
        b.ask({"op": "lookup-set", "on": True, "agree": True})
        with open(b.dir + "/etc/smartspot-setup/setup.conf", "a", encoding="utf-8") as f:
            f.write("geocoder_url = off\n")
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertEqual([x for x in lan_conf(b).splitlines() if x.startswith("geocoder")], ["geocoder_by=conf"])

    def test_which_addresses_the_pages_may_listen_on(self):
        ok = ["192.168.1.20/24", "10.0.0.7/8", "172.16.5.1/16", "fe80::1/64", "fd00:1::5/64"]
        self.assertEqual(netctl.lan_addresses(ok), ok)
        for no in ("8.8.8.8/24", "100.101.102.103/32", "169.254.7.7/16", "127.0.0.1/8", "2a02:1810::5/64", "::1/128",
                   "0.0.0.0/0", "192.168.1.300/24", "nonsense", "", "224.0.0.1/4", "172.32.0.1/16"):
            self.assertEqual(netctl.lan_addresses([no]), [], no)

    def test_on_a_cable_the_pages_are_started_on_its_private_addresses(self):
        b = Bench(self)
        b.world.cable = True
        b.world.vpn = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertEqual(b.world.units.get(LAN_UNIT), "active")
        self.assertEqual(lan_conf(b), "hostname=smartspot\nlisten=eth0 192.168.1.50/24\n"
                                      "listen=eth0 fe80::94dd:3cff:fe39:8b1d/64\n")
        self.assertEqual(os.stat(b.dir + "/run/smartspot-setup/lan.conf").st_mode & 0o777, 0o644)
        self.assertNotIn("geocoder", lan_conf(b), "an address service nobody named")
        # not the VPN, not the container bridge, not the loopback
        for no in ("tailscale0", "100.101", "fd7a", "docker0", "172.17", "127.0.0.1", " lo "):
            self.assertNotIn(no, lan_conf(b))
        self.assertNotIn(AP_UNIT, b.world.units)
        self.assertEqual(b.status()["lan"], {"on": True, "addresses": [ETH, "fe80::94dd:3cff:fe39:8b1d"]})
        # a VPN that NetworkManager itself has connected, with a private address of its own: not that one either
        before = lan_conf(b)
        b.world.vpn = "managed"
        b.run(3 * b.c.cfg["tick"])
        self.assertEqual(lan_conf(b), before)

    def test_a_new_address_is_followed_and_a_pulled_cable_leaves_none(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        b.until(lambda: "listen=eth0 192.168.1.50/24" in lan_conf(b), 30, "the first address")
        b.world.eth_address = "192.168.1.77/24"             # the router gave another one
        b.run(2 * b.c.cfg["tick"])
        self.assertIn("listen=eth0 192.168.1.77/24", lan_conf(b))
        self.assertNotIn("192.168.1.50", lan_conf(b))
        b.world.eth_address = "8.8.4.4/24"                  # a cable that is the internet itself
        b.run(2 * b.c.cfg["tick"])
        self.assertNotIn("8.8.4.4", lan_conf(b))
        b.world.cable = False
        b.run(2 * b.c.cfg["tick"])
        self.assertEqual(lan_conf(b), "hostname=smartspot\n")
        self.assertEqual(b.world.units.get(LAN_UNIT), "active", "it stays, with nothing to listen on")

    def test_the_setup_network_is_not_the_normal_network(self):
        b = Bench(self, ethernet=False)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.run(60)                                           # ... and it has been up for a while
        self.assertTrue(b.ap_up())
        self.assertEqual(lan_conf(b), "hostname=smartspot\n", "the setup network's address is given to the pages that ask for the code")
        self.assertEqual(b.status()["lan"]["addresses"], [])
        self.assertEqual(b.world.units.get(AP_UNIT), "active")

    def test_the_pages_are_looked_after(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        b.until(lambda: b.world.units.get(LAN_UNIT) == "active", 10, "the pages")
        del b.world.units[LAN_UNIT]                         # it died and systemd gave up on it
        b.run(netctl.LAN_CHECK + b.c.cfg["tick"])
        self.assertEqual(b.world.units.get(LAN_UNIT), "active")
        b.world.nm_running = False                          # NetworkManager is away: what was there stays
        b.run(3 * b.c.cfg["tick"])
        self.assertIn("listen=eth0 192.168.1.50/24", lan_conf(b))
        b.c.stop()
        self.assertNotIn(LAN_UNIT, b.world.units)
        self.assertFalse(os.path.exists(b.dir + "/run/smartspot-setup/lan.conf"))

    def test_switched_off_in_the_settings(self):
        b = Bench(self, conf="lan_portal = no\n")
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online on the cable")
        b.run(60)
        self.assertNotIn(LAN_UNIT, b.world.units)
        self.assertFalse(os.path.exists(b.dir + "/run/smartspot-setup/lan.conf"))
        self.assertFalse(os.path.exists(b.dir + "/run/issue.d/smartspot-code.issue"))
        self.assertNotIn("Setup code", b.read(ACCESS))
        self.assertEqual(b.status()["lan"]["on"], False)

    # ---- the setup code ----------------------------------------------------------------------------

    def test_every_unit_makes_its_own_code_and_keeps_it(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        code = b.c.net.claim
        self.assertRegex(code, r"\A[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}\Z")
        self.assertNotEqual(code, b.c.net.ident["psk"], "the setup code is the passphrase of the setup network")
        self.assertNotEqual(code, Bench(self).boot().c.net.claim, "two units with the same setup code")
        self.assertIn("    Setup code    : " + code + "\r\n", b.read(ACCESS))
        self.assertIn("http://smartspot.local/", b.read(ACCESS))
        self.assertIn("setup code " + code, b.read("/run/issue.d/smartspot-code.issue"))
        self.assertEqual(os.stat(b.dir + "/run/issue.d/smartspot-code.issue").st_mode & 0o777, 0o600)
        b.until(lambda: b.state == "online", 30, "online")
        b.run(120)
        b.status()
        b.ask({"op": "claim-check", "code": "abcd-efgh-jkmn"})
        b.assert_secret_only_in(code, CODE_PLACES)
        b.c.stop()
        b.world.reboot()
        b.boot()
        self.assertEqual(b.c.net.claim, code, "another setup code after a reboot")

    def test_the_code_is_compared_by_the_controller(self):
        b = Bench(self).boot()
        code = b.c.net.claim
        self.assertEqual(b.ask({"op": "claim-check", "code": code}), {"ok": True})
        self.assertEqual(b.ask({"op": "claim-check", "code": "  " + code.upper().replace("-", " ") + " "}), {"ok": True})
        for wrong in ("", "x", code[:-1], code + "x", code[:-1] + ("a" if code[-1] != "a" else "b"), "-" * 12):
            self.assertFalse(b.ask({"op": "claim-check", "code": wrong})["ok"], wrong)
        self.assertFalse(b.ask({"op": "claim-check"})["ok"])
        self.assertFalse(b.ask({"op": "claim-check", "code": ["x"]})["ok"])
        self.assertFalse(b.ask({"op": "claim-check", "code": "x" * 500})["ok"])
        self.assertEqual(len([line for line in b.logs if "setup code" in line]), 1, "one line for the first wrong one")
        for line in b.logs:
            self.assertNotIn(code, line)

    def test_no_more_tries_than_a_person_makes(self):
        b = Bench(self).boot()
        code = b.c.net.claim
        answers = [b.ask({"op": "claim-check", "code": "wrong-wrong-%04d" % i}) for i in range(60)]
        self.assertTrue(all(not a["ok"] for a in answers))
        self.assertGreaterEqual(sum(1 for a in answers if a.get("wait")), 25, "any number of codes can be tried")
        # ... and then even the right one waits
        self.assertTrue(b.ask({"op": "claim-check", "code": code}).get("wait"))
        b.world.now += 30
        self.assertEqual(b.ask({"op": "claim-check", "code": code}), {"ok": True})

    def test_only_root_is_told_the_code_or_gets_a_new_one(self):
        b = Bench(self).boot()
        code = b.c.net.claim
        for req in ({"op": "claim-code", "show": True}, {"op": "claim-code", "new": True},
                    {"op": "claim-code", "new": True, "code": "a code of my own 1"}):
            self.assertFalse(b.ask(req)["ok"], req)
        self.assertEqual(b.c.net.claim, code)
        self.assertNotIn(code, json.dumps(b.status()))
        self.assertEqual(b.ask({"op": "claim-code", "show": True}, root=True), {"ok": True, "code": code})
        new = b.ask({"op": "claim-code", "new": True}, root=True)["code"]
        self.assertNotEqual(new, code)
        self.assertFalse(b.ask({"op": "claim-check", "code": code})["ok"])
        self.assertTrue(b.ask({"op": "claim-check", "code": new})["ok"])
        self.assertIn(new, b.read(ACCESS))
        self.assertNotIn(code, b.read(ACCESS))

    def test_a_code_of_ones_own(self):
        b = Bench(self).boot()
        for bad in ("short", "x" * 64, "has a\ttab in it 123", ""):
            self.assertFalse(b.ask({"op": "claim-code", "code": bad})["ok"], bad)
        self.assertEqual(b.ask({"op": "claim-code", "code": "My Own Code 2026"}), {"ok": True})
        self.assertTrue(b.ask({"op": "claim-check", "code": "My Own Code 2026"})["ok"])
        self.assertFalse(b.ask({"op": "claim-check", "code": "my own code 2026"})["ok"], "one's own code is taken as typed")
        b.assert_secret_only_in("My Own Code 2026", CODE_PLACES)

    def test_a_code_given_on_the_boot_partition(self):
        from smartspot_setup import provision                   # pylint: disable=import-outside-toplevel
        b = Bench(self)
        with open(b.dir + "/boot/firmware/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("setup_code = chosen before the first start\n")
        self.assertTrue(provision.run(b.env))
        done = b.read("/boot/firmware/smartspot-setup.done.txt")
        self.assertIn("setup_code: the pages on your network ask for your setup code", done)
        self.assertNotIn("chosen before", done)
        b.boot()
        self.assertEqual(b.c.net.claim, "chosen before the first start")


if __name__ == "__main__":
    unittest.main()
