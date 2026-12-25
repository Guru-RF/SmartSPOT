# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The matrix: what the unit does about its network, case by case.

Each test is a unit on the bench of support.py: the real controller
(daemon.py, fsm.py, netctl.py) on a simulated world (sim.py), with a clock
the test moves. No test touches the network of the machine it runs on, and
none needs hardware.

    usable Ethernet            UsableEthernet
    no Ethernet                NoEthernet
    link without an address    LinkWithoutAddress
    saved Wi-Fi                SavedWifi
    failed credentials         FailedCredentials
    Ethernet recovery          EthernetRecovery
    reboot persistence         RebootPersistence
    and what goes with them    NoFlapping, Teardown, Isolation, Refused, OtherProfiles
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import NFT, Bench, mode                               # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.netctl import DISCOVERY, DNS_UNIT, PORTAL_UNIT  # noqa: E402  pylint: disable=wrong-import-position

HOME = {"psk": "correct horse 42", "signal": 71}
CONN_DIR = "/etc/NetworkManager/system-connections"


def wifi_files(b):
    return sorted(n for n in os.listdir(b.dir + CONN_DIR) if n.startswith("smartspot-wifi-"))


class UsableEthernet(unittest.TestCase):
    def test_cable_with_an_address_and_never_a_setup_network(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        took = b.until(lambda: b.state == "online", 30, "online on the cable")
        self.assertLessEqual(took, 15)
        b.run(3600)
        self.assertEqual(b.state, "online")
        self.assertEqual(b.events("ap-up"), [], "a setup network although the cable works")
        self.assertEqual(b.world.nft, {})
        # nothing of the setup network was ever started; the pages on the normal network are (test_lan.py)
        self.assertEqual([e for _, e in b.world.events if e.startswith("start ")], ["start smartspot-setup-lan.service"])
        self.assertEqual([s for _, s in b.states], ["boot", "online"])

    def test_cable_and_a_known_wifi_both_stay(self):
        b = Bench(self)
        b.world.cable = True
        b.world.air["Home"] = dict(HOME)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.run(600)
        self.assertEqual(b.state, "online")
        self.assertEqual(b.world.eth_state, 100)
        self.assertEqual(b.world.wifi_state, 100, "the Wi-Fi it knows is joined as well")
        self.assertEqual(b.events("ap-up"), [])


class NoEthernet(unittest.TestCase):
    def test_fresh_unit_without_a_socket_starts_its_setup_network(self):
        b = Bench(self, ethernet=False)             # a Zero 2 W
        b.boot()
        took = b.until(b.ap_up, 60, "the setup network")
        self.assertGreaterEqual(took, 15 - 3, "before the boot grace was over")
        self.assertLessEqual(took, 15 + 6, "long after there was nothing left to wait for")
        self.assertEqual(b.state, "setup")
        self.assertIn("no network cable", b.c.fsm.why)
        self.assertEqual(b.world.units.get(DNS_UNIT), "active")
        self.assertEqual(b.world.units.get(PORTAL_UNIT), "active")
        b.run(3600)
        self.assertEqual(len(b.events("ap-up")), 1, "the setup network went up and down with nothing to try")
        self.assertEqual(b.events("ap-down"), [])
        self.assertEqual(b.state, "setup")

    def test_cable_socket_but_no_cable(self):
        b = Bench(self, ethernet=True)
        b.boot()
        took = b.until(b.ap_up, 60, "the setup network")
        self.assertLessEqual(took, 21)
        self.assertIn("no network cable", b.c.fsm.why)

    def test_the_setup_network_is_this_units_own(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        ap = b.world.profiles[b.c.net.ident["uuid"]]
        self.assertEqual(ap["mode"], "ap")
        self.assertEqual(ap["ssid"], "SmartSPOT-Setup-C3D4")        # the end of the serial number
        self.assertRegex(ap["psk"], r"^[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}$")
        self.assertEqual(ap["keymgmt"], "wpa-psk")
        self.assertFalse(ap["auto"], "NetworkManager would start the setup network by itself")
        self.assertEqual((ap["ipv4"], ap["address"], ap["ipv6"]), ("manual", "192.168.249.1/24", "disabled"))
        # another unit: another name, another passphrase
        other = Bench(self, ethernet=False)
        with open(other.dir + "/sys/firmware/devicetree/base/serial-number", "w", encoding="ascii") as f:
            f.write("10000000deadbeef\0")
        other.boot()
        self.assertEqual(other.c.net.ident["ssid"], "SmartSPOT-Setup-BEEF")
        self.assertNotEqual(other.c.net.ident["psk"], ap["psk"])

    def test_how_somebody_without_a_screen_finds_it(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        text = b.read("/boot/firmware/" + DISCOVERY)
        ident = b.c.net.ident
        self.assertIn(ident["ssid"], text)
        self.assertIn(ident["psk"], text)
        self.assertIn("http://192.168.249.1/", text)
        self.assertIn("\r\n", text, "a Windows editor shows it on one line")
        banner = b.dir + "/run/issue.d/smartspot-setup.issue"
        self.assertEqual(mode(banner), 0o600)
        with open(banner, encoding="utf-8") as f:
            self.assertIn(ident["psk"], f.read())

    def test_no_radio_and_no_cable_is_just_offline(self):
        b = Bench(self, ethernet=True, wifi=False).boot()
        b.run(600)
        self.assertEqual(b.state, "offline")
        self.assertEqual(b.events("ap-up"), [])
        self.assertIn("no Wi-Fi radio", b.c.fsm.why)
        b.world.cable = True
        b.until(lambda: b.state == "online", 30, "online once there is a cable")

    def test_setup_network_switched_off_in_the_configuration(self):
        b = Bench(self, ethernet=False, conf="setup_ap = no\n").boot()
        b.run(900)
        self.assertEqual(b.state, "offline")
        self.assertEqual(b.events("ap-up"), [])
        self.assertIn("switched off", b.c.fsm.why)
        self.assertNotIn(b.c.net.ident["psk"], b.read("/boot/firmware/" + DISCOVERY))


class LinkWithoutAddress(unittest.TestCase):
    def test_a_link_that_gives_no_address_is_not_a_network(self):
        b = Bench(self)
        b.world.cable, b.world.lan_dhcp = True, False
        b.boot()
        took = b.until(b.ap_up, 120, "the setup network")
        self.assertGreaterEqual(took, 45 - 3, "the cable did not get its time")
        self.assertLessEqual(took, 90 + 6, "the boot grace has a bound")
        self.assertIn("link but no address", b.c.fsm.why)
        st = b.status()
        self.assertEqual((st["uplink"]["link"], st["uplink"]["ethernet"]), (True, False))
        b.run(900)
        self.assertEqual(b.state, "setup")
        self.assertEqual(len(b.events("ap-up")), 1)

    def test_connected_with_only_a_link_local_address_is_not_a_network(self):
        # NetworkManager calls a cable "connected" when IPv6 came up by itself (fe80::) and
        # nothing gave an IPv4 address (ipv4.may-fail): nobody can reach the unit that way.
        b = Bench(self)
        b.world.cable, b.world.lan_dhcp, b.world.eth_no_v4 = True, True, True
        b.boot()
        b.until(lambda: b.world.eth_state == 100, 60, "the cable connected")
        b.until(b.ap_up, 120, "the setup network")
        st = b.status()
        self.assertEqual((st["uplink"]["link"], st["uplink"]["ethernet"]), (True, False))
        b.world.eth_no_v4 = False
        b.until(lambda: not b.ap_up(), 30, "the setup network down once there is an address")
        self.assertEqual(b.state, "online")

    def test_and_when_the_address_comes_the_setup_network_goes(self):
        b = Bench(self)
        b.world.cable, b.world.lan_dhcp = True, False
        b.boot()
        b.until(b.ap_up, 120, "the setup network")
        b.run(100)
        b.world.lan_dhcp = True
        b.until(lambda: b.world.eth_state == 100, 400, "an address on the cable")
        took = b.until(lambda: not b.ap_up(), 30, "the setup network down")
        self.assertGreaterEqual(took, 10 - 3, "down before the network had shown that it stays")
        self.assertLessEqual(took, 10 + 6)
        self.assertEqual(b.state, "online")


class SavedWifi(unittest.TestCase):
    def test_a_known_network_is_joined_and_there_is_no_setup_network(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        took = b.until(lambda: b.state == "online", 60, "online on the known Wi-Fi")
        self.assertLessEqual(took, 30)
        b.run(1800)
        self.assertEqual(b.events("ap-up"), [])
        self.assertEqual(b.state, "online")

    def test_the_router_is_late_and_the_unit_finds_it_by_itself(self):
        b = Bench(self, ethernet=False)
        uuid = b.preset_wifi("Home", HOME["psk"])
        b.boot()
        took = b.until(b.ap_up, 120, "the setup network")
        self.assertGreaterEqual(took, 45 - 3, "a known network did not get the boot grace")
        setup_at = b.world.now
        b.run(60)
        b.world.air["Home"] = dict(HOME)           # the router is up now; nobody is at the unit
        b.until(lambda: b.state == "online", 200, "back on the known Wi-Fi")
        self.assertGreaterEqual(b.world.now - setup_at, 120, "retried before its turn")
        self.assertLessEqual(b.world.now - setup_at, 120 + 12 + 30)
        self.assertEqual(b.world.wifi_conn, uuid)
        self.assertEqual(len(b.events("ap-up")), 1)
        b.run(600)
        self.assertEqual(len(b.events("ap-up")), 1)
        self.assertFalse(b.ap_up())

    def test_a_network_that_is_gone_for_good(self):
        b = Bench(self, ethernet=False)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.run(7200)
        ups, downs = b.events("ap-up"), b.events("ap-down")
        self.assertEqual(b.state, "setup")
        self.assertLessEqual(len(ups), 8, "two hours, and the setup network went up %d times" % len(ups))
        self.assertGreaterEqual(len(ups), 5, "it stopped trying")
        # a retry that finds nothing is over in seconds
        for down in downs:
            back = min(u for u in ups if u > down)
            self.assertLessEqual(back - down, 12 + 6 + 1)
        # further and further apart
        gaps = [b2 - a for a, b2 in zip(downs, downs[1:])]
        self.assertEqual(gaps, sorted(gaps))
        self.assertGreaterEqual(gaps[0], 120)
        self.assertLessEqual(max(gaps), 1800 + 30)

    def test_somebody_on_the_setup_pages_is_not_thrown_off_by_a_retry(self):
        b = Bench(self, ethernet=False)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.until(b.ap_up, 120, "the setup network")
        start = b.world.now
        b.world.stations = 1                        # a phone joins and stays
        b.run(120 + 900 - 6)
        self.assertEqual(b.events("ap-down"), [], "the setup network went away under somebody using it")
        b.until(lambda: b.events("ap-down"), 30, "the retry that was put off long enough")
        self.assertGreaterEqual(b.world.now - start, 120 + 900)

    def test_a_retry_waits_for_the_pages_to_be_quiet(self):
        b = Bench(self, ethernet=False)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.until(b.ap_up, 120, "the setup network")
        for _ in range(10):                         # somebody reads the page for five minutes
            b.ask({"op": "ping"})
            b.run(30)
        self.assertEqual(b.events("ap-down"), [])
        quiet_from = b.world.now - 30
        b.until(lambda: b.events("ap-down"), 200, "the retry once the pages are quiet")
        self.assertGreaterEqual(b.world.now - quiet_from, 120)

    def test_asked_to_retry_now(self):
        b = Bench(self, ethernet=False)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.until(b.ap_up, 120, "the setup network")
        b.world.air["Home"] = dict(HOME)
        self.assertTrue(b.ask({"op": "retry"})["ok"])
        took = b.until(lambda: b.state == "online", 60, "online after the retry that was asked for")
        self.assertLessEqual(took, 30)


class FailedCredentials(unittest.TestCase):
    STRICT = False

    def setup_unit(self):
        b = Bench(self, ethernet=False, strict_up=self.STRICT)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        return b

    def test_wrong_passphrase_comes_back_and_says_why(self):
        b = self.setup_unit()
        self.assertEqual(b.ask({"op": "wifi", "ssid": "Home", "psk": "wrong-passphrase"}), {"ok": True, "ssid": "Home"})
        b.until(lambda: not b.ap_up(), 10, "the setup network down for the try")
        took = b.until(b.ap_up, 60 + 12 + 10, "the setup network back")
        self.assertLessEqual(took, 40)
        st = b.status()
        self.assertEqual(st["state"], "setup")
        self.assertEqual(st["last_error"], {"ssid": "Home", "why": "the passphrase was not accepted"})
        self.assertIn("the passphrase was not accepted", st["why"])
        # what was wrong is not kept
        self.assertEqual(wifi_files(b), [])
        self.assertEqual([p for p in b.world.profiles.values() if p["mode"] != "ap"], [])
        self.assertEqual(st["saved"], [])
        b.assert_secret_only_in("wrong-passphrase", [])
        # and it does not keep trying a network it does not have
        b.run(1800)
        self.assertEqual(len(b.events("ap-up")), 2)

    def test_then_the_right_one(self):
        b = self.setup_unit()
        b.ask({"op": "wifi", "ssid": "Home", "psk": "wrong-passphrase"})
        b.until(lambda: not b.ap_up(), 10, "down")
        b.until(b.ap_up, 82, "back")
        b.ask({"op": "wifi", "ssid": "Home", "psk": HOME["psk"]})
        took = b.until(lambda: b.state == "online", 60, "online")
        self.assertLessEqual(took, 30)
        self.assertFalse(b.ap_up())
        self.assertEqual(b.world.nft, {})
        st = b.status()
        self.assertIsNone(st["last_error"])
        self.assertEqual([(p["ssid"], p["verified"]) for p in st["saved"]], [("Home", True)])
        files = wifi_files(b)
        self.assertEqual(len(files), 1)
        self.assertEqual(mode(b.dir + CONN_DIR + "/" + files[0]), 0o600)
        b.assert_secret_only_in(HOME["psk"], [CONN_DIR + "/" + files[0]])
        b.run(1800)
        self.assertEqual(b.state, "online")
        self.assertEqual(len(b.events("ap-up")), 2)

    def test_a_network_that_is_not_there(self):
        b = self.setup_unit()
        b.ask({"op": "wifi", "ssid": "Typo", "psk": "whatever-it-is"})
        b.until(lambda: not b.ap_up(), 10, "down")
        took = b.until(b.ap_up, 40, "back")
        self.assertLessEqual(took, 12 + 6 + 1, "it waited longer than a scan takes")
        self.assertEqual(b.status()["last_error"], {"ssid": "Typo", "why": "the network is not in range"})
        self.assertEqual(wifi_files(b), [])

    def test_not_there_but_asked_to_keep(self):
        b = self.setup_unit()
        b.ask({"op": "wifi", "ssid": "Field site", "psk": "for-later-use", "keep": True})
        b.until(lambda: not b.ap_up(), 10, "down")
        b.until(b.ap_up, 40, "back")
        st = b.status()
        self.assertEqual([(p["ssid"], p["verified"]) for p in st["saved"]], [("Field site", False)])
        self.assertEqual(len(wifi_files(b)), 1)
        # at the field site
        b.world.air["Field site"] = {"psk": "for-later-use", "signal": 55}
        b.until(lambda: b.state == "online", 200, "online at the field site")

    def test_right_passphrase_but_no_address(self):
        b = self.setup_unit()
        b.world.air["Home"]["dhcp"] = False
        b.ask({"op": "wifi", "ssid": "Home", "psk": HOME["psk"]})
        b.until(lambda: not b.ap_up(), 10, "down")
        took = b.until(b.ap_up, 60 + 12 + 10, "back")
        self.assertGreaterEqual(took, 40)
        self.assertEqual(b.status()["last_error"]["why"], "joined, but got no address from the network")
        self.assertEqual(wifi_files(b), [])

    def test_passphrases_with_awkward_characters_join(self):
        for psk in ("  two leading spaces", "trailing space ", "back\\slash and ;semi=colon#", "ünï©ödé päß €",
                    "a" * 63, "0123456789abcdef" * 4):
            with self.subTest(psk=psk):
                b = Bench(self, ethernet=False, strict_up=self.STRICT)
                b.world.air["Café: 5G"] = {"psk": psk, "signal": 60}
                b.boot()
                b.until(b.ap_up, 60, "the setup network")
                self.assertTrue(b.ask({"op": "wifi", "ssid": "Café: 5G", "psk": psk})["ok"])
                b.until(lambda: b.state == "online", 60, "online with %r" % psk)

    def test_an_open_network(self):
        b = Bench(self, ethernet=False, strict_up=self.STRICT)
        b.world.air["Guest"] = {"psk": "", "signal": 40}
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.run(1)
        self.assertFalse(b.ask({"op": "wifi", "ssid": "Guest", "psk": "some-passphrase"})["ok"])
        self.assertTrue(b.ask({"op": "wifi", "ssid": "Guest", "psk": ""})["ok"])
        b.until(lambda: b.state == "online", 60, "online on the open network")


class FailedCredentialsStrict(FailedCredentials):
    """The same, with a NetworkManager that refuses at once what is not in its list (sim.py: strict_up)."""
    STRICT = True


class EthernetRecovery(unittest.TestCase):
    def test_a_cable_ends_the_setup_network(self):
        b = Bench(self).boot()
        b.until(b.ap_up, 60, "the setup network")
        b.run(100)
        b.world.cable = True
        b.until(lambda: b.world.eth_state == 100, 20, "an address on the cable")
        took = b.until(lambda: b.state == "online", 30, "online")
        self.assertGreaterEqual(took, 10 - 3)
        self.assertLessEqual(took, 10 + 6)
        # all of it is gone
        self.assertFalse(b.ap_up())
        self.assertEqual(b.world.nft, {})
        self.assertNotIn(DNS_UNIT, b.world.units)
        self.assertNotIn(PORTAL_UNIT, b.world.units)
        self.assertFalse(os.path.exists(b.dir + "/run/issue.d/smartspot-setup.issue"))
        self.assertEqual(os.listdir(b.dir + "/run/smartspot-setup"), ["lan.conf"])     # of the setup network: nothing
        b.run(3600)
        self.assertEqual(len(b.events("ap-up")), 1)

    def test_the_cable_is_pulled_later(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online")
        b.run(300)
        b.world.cable = False
        pulled = b.world.now
        b.until(lambda: b.state == "holding", 10, "noticed")
        took = b.until(b.ap_up, 200, "the setup network")
        self.assertGreaterEqual(b.world.now - pulled, 120, "the network did not get its time to come back")
        self.assertLessEqual(took, 120 + 6)
        b.world.cable = True
        b.until(lambda: b.state == "online", 40, "online again")
        self.assertFalse(b.ap_up())

    def test_a_cable_while_a_wifi_try_is_under_way(self):
        b = Bench(self)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.ask({"op": "wifi", "ssid": "Home", "psk": "wrong-passphrase"})
        b.world.cable = True
        b.until(lambda: b.state == "online", 60, "online on the cable")
        b.run(600)
        self.assertEqual(len(b.events("ap-up")), 1, "the setup network came back although the cable works")
        self.assertEqual(b.status()["last_error"]["ssid"], "Home")


class RebootPersistence(unittest.TestCase):
    def test_what_was_set_up_is_there_after_a_reboot(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        ident = dict(b.c.net.ident)
        b.ask({"op": "wifi", "ssid": "Home", "psk": HOME["psk"], "country": "be"})
        b.ask({"op": "callsign", "callsign": "on0own-hs"})
        b.until(lambda: b.state == "online", 60, "online")
        b.c.stop()
        b.world.reboot()
        b.boot()
        rebooted = b.world.now
        took = b.until(lambda: b.state == "online", 60, "online after the reboot")
        self.assertLessEqual(took, 30)
        b.run(900)
        self.assertEqual(b.events("ap-up", rebooted), [], "set up, rebooted, and the setup network came up again")
        st = b.status()
        self.assertEqual((st["country"], st["callsign"]), ("BE", "ON0OWN-HS"))
        self.assertEqual([(p["ssid"], p["verified"]) for p in st["saved"]], [("Home", True)])
        self.assertEqual(b.c.net.ident, ident, "the setup network is another one after a reboot")

    def test_reboot_with_nothing_set_up_gives_the_same_setup_network(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        ident = dict(b.c.net.ident)
        text = b.read("/boot/firmware/" + DISCOVERY)
        b.world.reboot()                            # the plug is pulled: nothing was stopped
        b.boot()
        b.until(b.ap_up, 60, "the setup network after the reboot")
        self.assertEqual(b.c.net.ident, ident)
        self.assertEqual(b.read("/boot/firmware/" + DISCOVERY), text)

    def test_power_cut_in_the_middle_of_a_try(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.ask({"op": "wifi", "ssid": "Home", "psk": "wrong-passphrase"})
        b.run(4)                                    # the setup network is down, the try has begun
        self.assertEqual(len(wifi_files(b)), 1)
        b.world.reboot()
        b.boot()
        b.until(b.ap_up, 200, "the setup network after the power cut")
        self.assertEqual(wifi_files(b), [], "a passphrase that never worked was kept")
        self.assertEqual(b.status()["saved"], [])

    def test_the_operators_own_setup_passphrase_stays(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertFalse(b.ask({"op": "setup-passphrase", "passphrase": "short"})["ok"])
        self.assertTrue(b.ask({"op": "setup-passphrase", "passphrase": "my own setup secret"})["ok"])
        b.c.stop()
        b.world.reboot()
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertEqual(b.world.profiles[b.c.net.ident["uuid"]]["psk"], "my own setup secret")
        self.assertIn("my own setup secret", b.read("/boot/firmware/" + DISCOVERY))
        b.assert_secret_only_in("my own setup secret", [
            "/boot/firmware/" + DISCOVERY, CONN_DIR + "/smartspot-setup.nmconnection",
            "/run/issue.d/smartspot-setup.issue", "/var/lib/smartspot-setup/state.json"])


class NoFlapping(unittest.TestCase):
    def test_a_short_break_is_not_the_end_of_the_network(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online")
        for _ in range(20):                         # a switch that restarts, again and again
            b.world.cable = False
            b.run(60)
            b.world.cable = True
            b.run(60)
        self.assertEqual(b.events("ap-up"), [])
        self.assertEqual(b.state, "online")

    def test_a_cable_that_comes_and_goes_cannot_make_it_go_faster_than_its_timers(self):
        b = Bench(self).boot()
        start = b.world.now
        for _ in range(12):
            b.world.cable = False
            b.run(140)
            b.world.cable = True
            b.run(25)
        ups = b.events("ap-up")
        self.assertLessEqual(len(ups), (b.world.now - start) / (120 + 10) + 1)
        for a, c in zip(ups, ups[1:]):
            self.assertGreaterEqual(c - a, 120 + 10)

    def test_wifi_that_drops_for_a_moment(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.preset_wifi("Home", HOME["psk"])
        b.boot()
        b.until(lambda: b.state == "online", 60, "online")
        for _ in range(5):
            del b.world.air["Home"]
            b.run(40)
            b.world.air["Home"] = dict(HOME)
            b.run(200)
        self.assertEqual(b.events("ap-up"), [])
        self.assertEqual(b.state, "online")

    def test_the_setup_network_that_will_not_start_is_not_tried_every_second(self):
        b = Bench(self, ethernet=False)
        b.world.ap_refuses = True
        b.boot()
        b.run(1200)
        tries = [argv for argv, _ in b.world.calls if argv[:1] == ["nmcli"] and "up" in argv and "ifname" in argv]
        self.assertGreaterEqual(len(tries), 3)
        self.assertLessEqual(len(tries), 10, "%d tries in twenty minutes" % len(tries))
        self.assertIn("NetworkManager", b.status()["setup"]["error"])
        self.assertEqual(b.world.nft, {}, "the packet filter was left behind by a setup network that did not start")
        b.world.ap_refuses = False
        b.until(b.ap_up, 320, "the setup network once the radio does it")
        self.assertEqual(b.status()["setup"]["error"], "")


class Teardown(unittest.TestCase):
    def test_no_controller_no_setup_network(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        b.c.stop()
        self.assertFalse(b.ap_up())
        self.assertEqual(b.world.nft, {})
        self.assertEqual(b.world.units, {})

    def test_a_controller_that_died_is_cleaned_up_after(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertTrue(b.ap_up())
        b.boot()                                    # killed; systemd starts a new one
        self.assertFalse(b.ap_up(), "the new controller took over a setup network it knows nothing about")
        self.assertEqual(b.world.nft, {})
        b.until(b.ap_up, 60, "the setup network of the new controller")

    def test_switched_off_while_it_is_up(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertTrue(b.ask({"op": "setup-ap", "on": "no"}, root=True)["ok"])
        b.run(6)
        self.assertFalse(b.ap_up())
        self.assertEqual(b.state, "offline")
        b.c.stop()
        b.world.reboot()
        b.boot()
        b.run(600)
        self.assertEqual(b.events("ap-up")[1:], [], "switched off, and back after a reboot")


class Isolation(unittest.TestCase):
    def test_no_packet_filter_no_setup_network(self):
        b = Bench(self, ethernet=False)
        b.world.nft_broken = True
        b.boot()
        b.run(900)
        self.assertEqual(b.events("ap-up"), [], "the setup network came up without its packet filter")
        self.assertIn("packet filter", b.status()["setup"]["error"])
        b.world.nft_broken = False
        b.until(b.ap_up, 320, "the setup network once the filter can be set")

    def test_the_filter_goes_and_so_does_the_setup_network(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        b.world.nft.clear()                         # somebody flushed the rule set
        b.run(3, check=False)
        self.assertFalse(b.ap_up())
        b.until(b.ap_up, 60, "the setup network, with its filter")
        self.assertIn(NFT, b.world.nft)

    def test_what_the_filter_and_dnsmasq_are_told(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        rules = b.world.nft[NFT]
        self.assertIn('iifname "wlan0" drop', rules)        # nothing is forwarded from the setup network
        self.assertIn('oifname "wlan0" drop', rules)        # and nothing to it
        self.assertIn("hook forward", rules)
        self.assertIn('iifname "wlan0" jump from_setup', rules)
        self.assertIn("tcp dport { 53, 80, 22 } accept", rules)
        self.assertRegex(rules, r"(?s)chain from_setup \{.*\n\s*reject\n\s*\}")
        dns = b.read("/run/smartspot-setup/dnsmasq.conf")
        self.assertIn("interface=wlan0\nbind-interfaces\nlisten-address=192.168.249.1\n", dns)
        self.assertIn("address=/#/192.168.249.1\n", dns)    # every name is this unit
        self.assertIn("no-resolv\n", dns)                   # and nobody else is asked
        self.assertEqual(b.read("/run/smartspot-setup/portal.conf"), "address=192.168.249.1\niface=wlan0\n")
        self.assertNotIn(b.c.net.ident["psk"], dns)
        # NetworkManager is not asked to share anything: no forwarding, no address translation
        self.assertNotIn("shared", b.read(CONN_DIR + "/smartspot-setup.nmconnection"))

    def test_ssh_on_the_setup_network_can_be_closed(self):
        b = Bench(self, ethernet=False, conf="ap_ssh = no\n").boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertIn("tcp dport { 53, 80 } accept", b.world.nft[NFT])

    def test_files_and_who_may_read_them(self):
        b = Bench(self, ethernet=False).boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertEqual(mode(b.dir + "/var/lib/smartspot-setup"), 0o700)
        self.assertEqual(mode(b.dir + "/var/lib/smartspot-setup/state.json"), 0o600)
        self.assertEqual(mode(b.dir + CONN_DIR + "/smartspot-setup.nmconnection"), 0o600)
        self.assertEqual(mode(b.dir + "/run/smartspot-setup"), 0o755)
        self.assertEqual(mode(b.dir + "/run/smartspot-setup/dnsmasq.conf"), 0o644)
        psk = b.c.net.ident["psk"]
        b.status()
        b.assert_secret_only_in(psk, ["/boot/firmware/" + DISCOVERY, CONN_DIR + "/smartspot-setup.nmconnection",
                                      "/run/issue.d/smartspot-setup.issue", "/var/lib/smartspot-setup/state.json"])


class Refused(unittest.TestCase):
    def test_what_is_not_a_setting_changes_nothing(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        before = (b.tree("/etc"), b.tree("/var/lib"), b.tree("/home"))
        bad = [
            {"op": "wifi", "ssid": "", "psk": "long-enough-1"},
            {"op": "wifi", "ssid": "x" * 33, "psk": "long-enough-1"},
            {"op": "wifi", "ssid": "tab\there", "psk": "long-enough-1"},
            {"op": "wifi", "ssid": "Home", "psk": "short"},
            {"op": "wifi", "ssid": "Home", "psk": "x" * 64},
            {"op": "wifi", "ssid": "Home", "psk": "new\nline-in-it"},
            {"op": "wifi", "ssid": "Home", "psk": HOME["psk"], "country": "Belgium"},
            {"op": "wifi", "ssid": "Home", "psk": HOME["psk"], "country": "XX"},
            {"op": "wifi", "ssid": ["Home"], "psk": HOME["psk"]},
            {"op": "wifi", "ssid": "Home", "psk": 12345678},
            {"op": "wifi", "psk": HOME["psk"]},
            {"op": "wifi-forget", "uuid": "../../etc/passwd"},
            {"op": "wifi-forget", "uuid": b.c.net.ident["uuid"]},
            {"op": "country", "country": "B3"},
            {"op": "callsign", "callsign": "N0CALL"},
            {"op": "callsign", "callsign": "ON0OWN; rm -rf /"},
            {"op": "callsign", "callsign": "ON0OWN\n[control]\nenabled = on"},
            {"op": "ssh-add", "key": "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----"},
            {"op": "ssh-add", "key": "ssh-ed25519 AAAA not-a-key"},
            {"op": "ssh-add", "key": 'command="/bin/sh" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJhz1Uz3BSm1sdC0MKPRNPh3lZhxhrDq1sWPb2B3jT5w x'},
            {"op": "ssh-remove", "fingerprint": "SHA256:../../x"},
            {"op": "setup-passphrase", "passphrase": "eleven-char"},
            {"op": "setup-passphrase", "new": True},            # only root may have one made, and be told
            {"op": "setup-ap", "on": "maybe"},
            {"op": "no-such-thing"},
            {"op": None}, [], "wifi", None, 7,
        ]
        for req in bad:
            with self.subTest(req=req):
                ans = b.ask(req)
                self.assertIs(ans["ok"], False)
                self.assertTrue(ans["error"])
        self.assertEqual((b.tree("/etc"), b.tree("/var/lib"), b.tree("/home")), before)
        self.assertEqual(b.state, "setup")
        self.assertEqual(b.world.enabled, set(), "the SSH server was switched on by a key that was refused")
        self.assertEqual(b.world.country, "")

    def test_too_many_networks(self):
        b = Bench(self)
        b.world.cable = True
        b.boot()
        b.until(lambda: b.state == "online", 30, "online")
        for i in range(16):
            self.assertTrue(b.ask({"op": "wifi", "ssid": "net-%d" % i, "psk": "passphrase-%d" % i, "keep": True})["ok"])
            b.run(20)
        ans = b.ask({"op": "wifi", "ssid": "one-more", "psk": "passphrase-x", "keep": True})
        self.assertFalse(ans["ok"])
        self.assertIn("16", ans["error"])
        self.assertEqual(len(wifi_files(b)), 16)
        # the same network again takes the place of what was there
        self.assertTrue(b.ask({"op": "wifi", "ssid": "net-3", "psk": "another-passphrase", "keep": True})["ok"])
        self.assertEqual(len(wifi_files(b)), 16)
        b.run(30)
        self.assertEqual(b.state, "online")
        self.assertEqual(b.events("ap-up"), [], "on the cable all along, and the setup network came up")


class OtherProfiles(unittest.TestCase):
    """Wi-Fi profiles this program did not make: Raspberry Pi Imager, cloud-init, nmcli by hand."""

    IMAGER = ("[connection]\nid=preconfigured\nuuid=9f4e2d10-7c2b-4a8e-9d3f-5a6b7c8d9e0f\ntype=wifi\n"
              "[wifi]\nmode=infrastructure\nssid=Home\nhidden=false\n[ipv4]\nmethod=auto\n[ipv6]\naddr-gen-mode=default\n"
              "method=auto\n[proxy]\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=%s\n")

    def imager(self, b, psk):
        path = b.dir + CONN_DIR + "/preconfigured.nmconnection"
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.IMAGER % psk)
        os.chmod(path, 0o600)
        b.world.reload_profiles()
        return path

    def test_it_is_used(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        self.imager(b, HOME["psk"])
        b.boot()
        b.until(lambda: b.state == "online", 60, "online on the Imager's network")
        self.assertEqual(b.events("ap-up"), [])
        self.assertEqual([(p["ssid"], p["verified"], p["ours"]) for p in b.status()["saved"]], [("Home", True, False)])

    def test_it_is_never_removed_when_it_does_not_work(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        path = self.imager(b, "typed-it-wrong")
        b.boot()
        b.until(b.ap_up, 90 + 60 + 20, "the setup network")
        self.assertEqual(b.status()["last_error"], {"ssid": "Home", "why": "the passphrase was not accepted"})
        b.run(3600)
        self.assertTrue(os.path.exists(path), "a profile somebody else made was removed")
        # the person at the setup pages gives the right one
        b.ask({"op": "wifi", "ssid": "Home", "psk": HOME["psk"]})
        b.until(lambda: b.state == "online", 60, "online")

    def test_somebodys_own_access_point_profile_is_not_a_network_to_join(self):
        b = Bench(self, ethernet=False)
        path = b.dir + CONN_DIR + "/hotspot.nmconnection"
        with open(path, "w", encoding="utf-8") as f:
            f.write("[connection]\nid=Hotspot\nuuid=11111111-2222-4333-8444-666666666666\ntype=wifi\nautoconnect=false\n"
                    "[wifi]\nmode=ap\nssid=MyHotspot\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=hotspot-secret\n"
                    "[ipv4]\nmethod=shared\n")
        os.chmod(path, 0o600)
        b.world.reload_profiles()
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        self.assertEqual(b.status()["saved"], [])
        self.assertEqual(b.world.wifi_conn, b.c.net.ident["uuid"])
        b.run(1800)
        self.assertEqual(len(b.events("ap-up")), 1)


class ForgottenByHand(unittest.TestCase):
    def elsewhere(self, b, ssid):
        """Tell the unit about a network that is somewhere else (kept); its uuid, once the try is over."""
        self.assertTrue(b.ask({"op": "wifi", "ssid": ssid, "psk": "a place far away", "keep": True})["ok"])
        b.until(lambda: not b.ap_up(), 10, "the setup network to go away for the try")
        b.until(b.ap_up, 180, "the setup network again")
        st = b.status()
        self.assertEqual(st["last_error"], {"ssid": ssid, "why": "the network is not in range"})
        return [p["uuid"] for p in st["saved"] if p["ssid"] == ssid][0]

    def cabin(self):
        """A unit that could not join 'Cabin' and says so."""
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        return b, self.elsewhere(b, "Cabin")

    def test_what_went_wrong_with_it_goes_with_it(self):
        b, uuid = self.cabin()
        self.assertTrue(b.ask({"op": "wifi-forget", "uuid": uuid})["ok"])
        st = b.status()
        self.assertIsNone(st["last_error"], "the page still says why a network that is gone could not be joined")
        self.assertEqual(st["saved"], [])

    def test_what_went_wrong_with_another_one_stays(self):
        b, cabin = self.cabin()
        self.elsewhere(b, "Office")
        self.assertTrue(b.ask({"op": "wifi-forget", "uuid": cabin})["ok"])
        st = b.status()
        self.assertEqual(st["last_error"]["ssid"], "Office")
        self.assertEqual([p["ssid"] for p in st["saved"]], ["Office"])

    def test_a_network_the_unit_dropped_itself_keeps_its_reason(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = dict(HOME)
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.ask({"op": "wifi", "ssid": "Home", "psk": "not the right one"})
        b.until(lambda: not b.ap_up(), 10, "the setup network to go away for the try")
        b.until(b.ap_up, 120, "the setup network again")
        st = b.status()
        self.assertEqual(st["saved"], [], "a network that never worked and was not to be kept is still there")
        self.assertEqual(st["last_error"], {"ssid": "Home", "why": "the passphrase was not accepted"})


if __name__ == "__main__":
    unittest.main()
