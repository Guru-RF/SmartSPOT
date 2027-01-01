# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The parts, one by one: what a setting may be, how it is written down, who
may read it, and that a secret stays where it belongs.

    Validate        validate.py
    KeyFiles        netctl.py: NetworkManager key files, and reading nmcli
    Configuration   config.py: setup.conf
    SshKeys         sshkeys.py
    NodeConf        nodeconf.py: the daemon's own configuration, and smartspot-ready
    Provision       provision.py: smartspot-setup.txt on the boot partition
    Tailscale       tailscale.py
    Identity        store.py: the unit's own setup secret
"""
import base64
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import Bench, mode, tmpdir                            # noqa: E402  pylint: disable=wrong-import-position
from sim import SimEnv, World, kf_unescape, make_root, read_keyfile, ssid_of  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import config, fsm, netctl, nodeconf, provision, sshkeys, store, tailscale, validate  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "setup", "bin")
CONN_DIR = "/etc/NetworkManager/system-connections"


def ssh_string(b):
    return len(b).to_bytes(4, "big") + b


def ed25519(seed=1, comment="me@laptop"):
    """A public key that is one by its form (nothing here ever needs its other half)."""
    blob = ssh_string(b"ssh-ed25519") + ssh_string(bytes((seed * 7 + i) % 256 for i in range(32)))
    return "ssh-ed25519 " + base64.b64encode(blob).decode() + (" " + comment if comment else "")


def rsa(bits):
    n = (1 << (bits - 1)) | 12345
    raw = n.to_bytes((bits + 8) // 8, "big")
    blob = ssh_string(b"ssh-rsa") + ssh_string(b"\x01\x00\x01") + ssh_string(raw)
    return "ssh-rsa " + base64.b64encode(blob).decode() + " rsa%d" % bits


def unit(tc, **kw):
    """(env, world) on a fresh card."""
    d = tmpdir(tc)
    make_root(d, **kw)
    w = World(d)
    return SimEnv(d, w), w


class Validate(unittest.TestCase):
    def refused(self, fn, *values):
        for v in values:
            with self.subTest(value=v), self.assertRaises(Refused):
                fn(v)

    def test_ssid(self):
        self.assertEqual(validate.ssid("Home"), b"Home")
        self.assertEqual(validate.ssid("Café ☕"), "Café ☕".encode())
        self.assertEqual(len(validate.ssid("x" * 32)), 32)
        self.refused(validate.ssid, "", "x" * 33, "é" * 17, "a\nb", "a\x00b", "tab\t", None, 5, b"bytes")

    def test_passphrase(self):
        for ok in ("12345678", "x" * 63, "with spaces in it", " leading", "a" * 64, "0123456789ABCDEF" * 4, "ünïcödé €1"):
            self.assertEqual(validate.passphrase(ok), ok)
        self.refused(validate.passphrase, "1234567", "x" * 64, "x" * 65, "g" * 64, "line\nbreak", "nul\x00byte", None, 12345678)

    def test_setup_passphrase_is_long(self):
        self.assertEqual(validate.setup_passphrase("twelve chars"), "twelve chars")
        self.refused(validate.setup_passphrase, "eleven char", "", "x" * 64)

    def test_country(self):
        self.assertEqual(validate.country(" be "), "BE")
        self.assertEqual(validate.country(""), "")
        self.refused(validate.country, "B", "BEL", "B3", "B E", "../")

    def test_callsign(self):
        for text, want in (("on0own", "ON0OWN"), ("OR0Z-HS2", "OR0Z-HS2"), (" k1abc-10 ", "K1ABC-10"), ("9A1AA", "9A1AA")):
            self.assertEqual(validate.callsign(text), want)
        self.refused(validate.callsign, "", "N0CALL", "n0call-hs", "ABCDEF", "123456", "ON0OWN-", "ON0 OWN", "ON0OWN;x",
                     "ON0OWN\nx", "A" * 40, "ON0OWN-123456789", "ON0OWN # x")

    def test_hostname(self):
        self.assertEqual(validate.hostname("SmartSpot-2"), "smartspot-2")
        self.refused(validate.hostname, "", "-x", "x-", "a.b", "a b", "x" * 64, "ü")

    def test_a_refusal_never_repeats_the_secret(self):
        for fn, secret in ((validate.passphrase, "short7!"), (validate.setup_passphrase, "tooshort!1"),
                           (validate.passphrase, "S3cret\nwith-a-line-break")):
            with self.assertRaises(Refused) as r:
                fn(secret)
            self.assertNotIn(secret.split("\n")[0], str(r.exception))

    def test_clean(self):
        self.assertEqual(validate.clean("a\x1b[31mb\nc", 20), "a?[31mb?c")
        self.assertEqual(len(validate.clean("x" * 500)), 255)


class KeyFiles(unittest.TestCase):
    NASTY = ["plain-passphrase", "  two leading", "trailing  ", " ", "back\\slash", "\\s is not a space", "semi;colon=equals#hash",
             "[section]", "ünïcödé päß €", "tab-free but 'quoted' \"twice\"", "a" * 63, "0123456789abcdef" * 4]

    def test_a_passphrase_survives_the_key_file(self):
        for psk in self.NASTY:
            with self.subTest(psk=psk):
                kf = read_keyfile(netctl.station_keyfile("11111111-2222-4333-8444-555555555555", b"Home", psk))
                self.assertEqual(kf_unescape(kf["wifi-security"]["psk"]), psk)
                self.assertEqual(kf["wifi-security"]["key-mgmt"], "wpa-psk")

    def test_a_network_name_is_written_as_bytes(self):
        for name in ("Home", "12345", "Café ☕", "semi;colon", "a=b", "[x]", " lead and trail ", "#hash", "x" * 32):
            with self.subTest(name=name):
                text = netctl.station_keyfile("11111111-2222-4333-8444-555555555555", name.encode(), "passphrase-1")
                kf = read_keyfile(text)
                self.assertRegex(kf["wifi"]["ssid"], r"^(\d+;)+$")
                self.assertEqual(ssid_of(kf["wifi"]["ssid"]), name)
                self.assertNotIn("\n" + name, text)

    def test_station_profile(self):
        kf = read_keyfile(netctl.station_keyfile("11111111-2222-4333-8444-555555555555", b"Home", "passphrase-1", hidden=True))
        self.assertEqual(kf["connection"]["type"], "wifi")
        self.assertEqual(kf["connection"]["autoconnect"], "true")
        self.assertEqual(kf["wifi"]["mode"], "infrastructure")
        self.assertEqual(kf["wifi"]["hidden"], "true")
        self.assertEqual((kf["ipv4"]["method"], kf["ipv6"]["method"]), ("auto", "auto"))
        open_net = read_keyfile(netctl.station_keyfile("11111111-2222-4333-8444-555555555555", b"Guest", ""))
        self.assertNotIn("wifi-security", open_net)
        sae = read_keyfile(netctl.station_keyfile("11111111-2222-4333-8444-555555555555", b"W3", "passphrase-1", sae=True))
        self.assertEqual(sae["wifi-security"]["key-mgmt"], "sae")

    def test_access_point_profile_shares_nothing(self):
        ident = {"uuid": "11111111-2222-4333-8444-555555555555", "ssid": "SmartSPOT-Setup-C3D4", "psk": "abcd-efgh-jkmn"}
        kf = read_keyfile(netctl.ap_keyfile(ident, config.load(unit(self)[0])))
        self.assertEqual(kf["connection"]["autoconnect"], "false")
        self.assertEqual((kf["wifi"]["mode"], kf["wifi"]["band"], kf["wifi"]["channel"]), ("ap", "bg", "6"))
        self.assertEqual((kf["wifi-security"]["key-mgmt"], kf["wifi-security"]["proto"], kf["wifi-security"]["pairwise"]),
                         ("wpa-psk", "rsn;", "ccmp;"))
        self.assertEqual(kf["wifi-security"]["pmf"], "1")   # off: see netctl.ap_keyfile() for why
        self.assertEqual(kf["ipv4"], {"method": "manual", "address1": "192.168.249.1/24", "never-default": "true"})
        self.assertEqual(kf["ipv6"], {"method": "disabled"})

    def test_reading_nmcli(self):
        self.assertEqual(netctl.split_terse(r"My\:Net\\work:67:WPA2"), ["My:Net\\work", "67", "WPA2"])
        self.assertEqual(netctl.split_terse(":55:"), ["", "55", ""])
        blocks = netctl.parse_show("GENERAL.DEVICE:eth0\nGENERAL.STATE:100 (connected)\nIP4.ADDRESS[1]:192.168.1.5/24\n"
                                   "IP6.ADDRESS[1]:fe80::1/64\nIP6.ADDRESS[2]:2001:db8::5/64\n\nGENERAL.DEVICE:lo\n"
                                   "IP6.ADDRESS[1]:::1/128\n")
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["IP6.ADDRESS"], ["fe80::1/64", "2001:db8::5/64"])
        self.assertEqual(blocks[1]["IP6.ADDRESS"], ["::1/128"])
        self.assertEqual(netctl.state_number("70 (connecting (getting IP configuration))"), 70)
        self.assertEqual(netctl.state_number(""), 0)

    def test_what_counts_as_an_address(self):
        yes = (["192.168.1.5/24"], ["10.0.0.9/8"], ["fe80::1/64", "2001:db8::5/64"], ["fd00::5/64"], ["100.64.0.3/32"])
        no = ([], ["169.254.7.9/16"], ["fe80::1/64"], ["127.0.0.1/8"], ["::1/128"], ["nonsense"], ["0.0.0.0/0"], ["224.0.0.1/4"])
        for a in yes:
            self.assertTrue(netctl.usable_address(a), a)
        for a in no:
            self.assertFalse(netctl.usable_address(a), a)

    def test_why_it_did_not_join(self):
        j = netctl.join_reason
        self.assertEqual(j(4, "Error: Connection activation failed: (7) Secrets were required, but not provided."),
                         "the passphrase was not accepted")
        self.assertEqual(j(4, "Error: Connection activation failed: Secrets were required, but not provided"),
                         "the passphrase was not accepted")
        self.assertEqual(j(4, "Error: Connection activation failed: (53) The Wi-Fi network could not be found."),
                         "the network is not in range")
        self.assertEqual(j(4, "Error: Connection activation failed: (5) IP configuration could not be reserved (no available address, timeout, etc.)."),
                         "joined, but got no address from the network")
        self.assertIn("did not let this unit in", j(4, "Error: Connection activation failed: (11) 802.1X supplicant took too long to authenticate."))
        self.assertEqual(j(3, "Error: Timeout expired (60 seconds)"), "no answer in time")
        odd = j(4, "Error: something\x1b[0m new\nHint: use 'journalctl -xe' to get more details.")
        self.assertEqual(odd, "NetworkManager: Error: something?[0m new")
        self.assertEqual(j(9, ""), "NetworkManager: exit status 9")


class Configuration(unittest.TestCase):
    def load(self, text):
        env, _ = unit(self)
        with open(env.conf_dir + "/setup.conf", "w", encoding="utf-8") as f:
            f.write(text)
        said = []
        return config.load(env, said.append), said

    def test_defaults(self):
        cfg, said = self.load("")
        self.assertEqual(said, [])
        for name, value in fsm.DEFAULTS.items():
            self.assertEqual(cfg[name], value, name)
        self.assertEqual((cfg["setup_ap"], cfg["ap_address"], cfg["ap_channel"], cfg["tick"]), (True, "192.168.249.1/24", 6, 3))
        self.assertEqual(config.ap_network(cfg), ("192.168.249.1", 24, "255.255.255.0", "192.168.249.10", "192.168.249.253"))

    def test_values(self):
        cfg, said = self.load("boot_grace = 60   # a slow switch\nsetup_ap=no\nap_channel = 11\nap_address = 10.11.12.1/24\n"
                              "retry_delays = 60, 120 240\nap_ssid_prefix = My Spot\n")
        self.assertEqual(said, [])
        self.assertEqual((cfg["boot_grace"], cfg["setup_ap"], cfg["ap_channel"], cfg["ap_address"], cfg["retry_delays"],
                          cfg["ap_ssid_prefix"]), (60, False, 11, "10.11.12.1/24", (60, 120, 240), "My Spot"))

    def test_a_mistake_keeps_the_default_and_is_said(self):
        cfg, said = self.load("boot_grace = 2\nloss_hold = soon\nap_channel = 13\nap_address = 8.8.8.1/24\nap_address = 192.168.5.7/24\n"
                              "ap_ssid_prefix = bad;name\nretry_delays = 5 6\nno_such_key = 1\nthis is not a line\nsetup_ap = perhaps\n")
        self.assertEqual(len(said), 10)
        for name in ("boot_grace", "loss_hold", "ap_channel", "ap_address", "ap_ssid_prefix", "retry_delays", "setup_ap"):
            self.assertEqual(cfg[name], dict(fsm.DEFAULTS, **config.DEFAULTS, boot_grace=45, loss_hold=120)[name], name)

    def test_the_boot_times_keep_their_order(self):
        cfg, _ = self.load("boot_grace = 200\n")
        self.assertLessEqual(cfg["boot_grace_min"], cfg["boot_grace"])
        self.assertGreaterEqual(cfg["boot_grace_max"], cfg["boot_grace"])


class SshKeys(unittest.TestCase):
    def test_first_key_writes_the_file_and_switches_the_server_on(self):
        env, w = unit(self)
        key = sshkeys.add(env, ed25519(1) + "\n")
        self.assertEqual(key["type"], "ssh-ed25519")
        path = env.p("/home/sysop/.ssh/authorized_keys")
        self.assertEqual(mode(path), 0o600)
        self.assertEqual(mode(os.path.dirname(path)), 0o700)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), ed25519(1) + "\n")
        self.assertIn("ssh.service", w.enabled)
        self.assertEqual(w.units.get("ssh.service"), "active")
        self.assertIn(["ssh-keygen", "-A"], [c for c, _ in w.calls])     # this unit's own host keys
        st = sshkeys.status(env)
        self.assertEqual((st["user"], st["running"], [k["fingerprint"] for k in st["keys"]]), ("sysop", True, [key["fingerprint"]]))

    def test_more_keys_the_same_key_and_removing(self):
        env, _ = unit(self)
        a = sshkeys.add(env, ed25519(1))
        b = sshkeys.add(env, ed25519(2, "other@desk"))
        with self.assertRaises(Refused):
            sshkeys.add(env, ed25519(1, "the same key under another name"))
        sshkeys.remove(env, a["fingerprint"])
        self.assertEqual([k["fingerprint"] for k in sshkeys.status(env)["keys"]], [b["fingerprint"]])
        with self.assertRaises(Refused):
            sshkeys.remove(env, a["fingerprint"])
        with self.assertRaises(Refused):
            sshkeys.remove(env, "SHA256:nope")

    def test_what_is_not_a_public_key(self):
        env, w = unit(self)
        bad = ["", "   ", "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----\n",
               "ssh-ed25519", "ssh-ed25519 AAAA", "ssh-ed25519 " + base64.b64encode(b"junk").decode(),
               ed25519(1) + "\n" + ed25519(2), 'command="/bin/sh" ' + ed25519(1), "no-pty " + ed25519(1),
               "ssh-dss AAAAB3NzaC1kc3MAAACBAP", rsa(2048), ed25519(1, "tab\there"), ed25519(1, "c" * 201),
               "ssh-ed25519 " + base64.b64encode(ssh_string(b"ssh-rsa") + ssh_string(b"x" * 32)).decode(), "x" * 9000]
        for text in bad:
            with self.subTest(text=text[:40]), self.assertRaises(Refused):
                sshkeys.add(env, text)
        self.assertFalse(os.path.exists(env.p("/home/sysop/.ssh/authorized_keys")))
        self.assertEqual(w.enabled, set())
        self.assertEqual(sshkeys.add(env, rsa(3072))["bits"], 3072)

    def test_a_private_key_is_refused_without_being_kept_or_repeated(self):
        env, w = unit(self)
        secret = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"
        with self.assertRaises(Refused) as r:
            sshkeys.add(env, "-----BEGIN OPENSSH PRIVATE KEY-----\n%s\n-----END OPENSSH PRIVATE KEY-----\n" % secret)
        self.assertNotIn(secret, str(r.exception))
        for dirpath, _dirs, files in os.walk(env.root):
            for name in files:
                with open(os.path.join(dirpath, name), errors="replace", encoding="utf-8") as f:
                    self.assertNotIn(secret, f.read(), os.path.join(dirpath, name))
        self.assertEqual(w.calls, [])

    def test_at_most_32(self):
        env, _ = unit(self)
        for i in range(32):
            sshkeys.add(env, ed25519(i + 1, "k%d" % i))
        with self.assertRaises(Refused):
            sshkeys.add(env, ed25519(99))

    def test_lines_somebody_else_wrote_stay(self):
        env, _ = unit(self)
        os.makedirs(env.p("/home/sysop/.ssh"), mode=0o700)
        other = "# my keys\n" + 'from="10.0.0.0/8" ' + ed25519(5, "restricted") + "\n"
        with open(env.p("/home/sysop/.ssh/authorized_keys"), "w", encoding="utf-8") as f:
            f.write(other)
        sshkeys.add(env, ed25519(1))
        with open(env.p("/home/sysop/.ssh/authorized_keys"), encoding="utf-8") as f:
            self.assertEqual(f.read(), other + ed25519(1) + "\n")
        self.assertEqual(len(sshkeys.status(env)["keys"]), 2)

    def test_no_login_user_no_keys(self):
        for conf in ("", "SSH_USER=root\n", "SSH_USER=smartspot\n", "SSH_USER=../x\n"):
            env, w = unit(self)
            with open(env.conf_dir + "/system.conf", "w", encoding="utf-8") as f:
                f.write(conf)
            with self.subTest(conf=conf), self.assertRaises(Refused):
                sshkeys.add(env, ed25519(1))
            self.assertEqual(sshkeys.status(env)["user"], "")
            self.assertEqual(w.enabled, set())

    def test_a_link_in_place_of_the_file_is_not_followed(self):
        env, _ = unit(self)
        os.makedirs(env.p("/home/sysop/.ssh"), mode=0o700)
        target = env.p("/etc/shadow-like")
        with open(target, "w", encoding="utf-8") as f:
            f.write("untouched\n")
        os.symlink(target, env.p("/home/sysop/.ssh/authorized_keys"))
        with self.assertRaises((Refused, OSError)):
            sshkeys.add(env, ed25519(1))
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "untouched\n")


class NodeConf(unittest.TestCase):
    EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))),
                           "config", "smartspotd.conf.example")

    def test_get_reads_like_the_daemon(self):
        text = ("[node]\ncallsign      = ON0OWN-HS   # mine\nsysop=ON0OWN\n; callsign = OLD\nlocation = a#b ;not a comment\n"
                "[control]\npassword      = hot#spot\nusername =\n")
        self.assertEqual(nodeconf.get_key(text, "node", "callsign"), "ON0OWN-HS")
        self.assertEqual(nodeconf.get_key(text, "node", "sysop"), "ON0OWN")
        self.assertEqual(nodeconf.get_key(text, "node", "location"), "a#b")
        self.assertEqual(nodeconf.get_key(text, "control", "password"), "hot#spot")
        self.assertEqual(nodeconf.get_key(text, "control", "username"), "")
        self.assertIsNone(nodeconf.get_key(text, "node", "password"))
        self.assertIsNone(nodeconf.get_key(text, "nosuch", "callsign"))

    def test_set_changes_one_line(self):
        text = "# top\n[reflector]\ncallsign = X1X\n\n[node]\n# REQUIRED\ncallsign      = N0CALL                   # your call\nsysop = N0CALL\n"
        new = nodeconf.set_key(text, "node", "callsign", "ON0OWN-HS")
        self.assertEqual(nodeconf.get_key(new, "node", "callsign"), "ON0OWN-HS")
        self.assertEqual(nodeconf.get_key(new, "reflector", "callsign"), "X1X")
        old_lines, new_lines = text.splitlines(), new.splitlines()
        self.assertEqual(len(old_lines), len(new_lines))
        self.assertEqual([i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b], [6])
        self.assertTrue(new_lines[6].startswith("callsign      = ON0OWN-HS"))
        self.assertTrue(new_lines[6].endswith("# your call"))

    def test_set_adds_what_is_not_there(self):
        self.assertEqual(nodeconf.set_key("[node]\nsysop = A1A\n", "node", "callsign", "ON0OWN"), "[node]\ncallsign = ON0OWN\nsysop = A1A\n")
        self.assertEqual(nodeconf.get_key(nodeconf.set_key("[audio]\nx = 1\n", "node", "callsign", "ON0OWN"), "node", "callsign"), "ON0OWN")
        for bad in ("two\nlines", "x # comment", "; x", "a ;b"):
            with self.assertRaises(Refused):
                nodeconf.set_key("[node]\n", "node", "callsign", bad)

    def test_on_the_real_example_configuration(self):
        with open(self.EXAMPLE, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(nodeconf.get_key(text, "node", "callsign"), "N0CALL")
        self.assertEqual(nodeconf.get_key(text, "control", "enabled"), "off")
        self.assertEqual(nodeconf.get_key(text, "control", "bind"), "127.0.0.1:9999")
        new = nodeconf.set_key(nodeconf.set_key(text, "node", "callsign", "ON0OWN-HS"), "control", "password", "")
        self.assertEqual(nodeconf.get_key(new, "node", "callsign"), "ON0OWN-HS")
        self.assertEqual(nodeconf.get_key(new, "control", "password"), "")
        self.assertEqual(nodeconf.get_key(new, "brandmeister", "callsign"), "")
        changed = [(a, b) for a, b in zip(text.splitlines(), new.splitlines()) if a != b]
        self.assertEqual(len(changed), 2)
        self.assertEqual(len(text.splitlines()), len(new.splitlines()))

    def test_callsign_keeps_the_files_mode_and_fills_in_the_sysop(self):
        env, _ = unit(self)
        self.assertFalse(nodeconf.ready(env))
        self.assertEqual(nodeconf.set_callsign(env, "on0own-hs"), "ON0OWN-HS")
        self.assertTrue(nodeconf.ready(env))
        self.assertEqual(mode(env.node_conf), 0o660)
        with open(env.node_conf, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(nodeconf.get_key(text, "node", "sysop"), "ON0OWN")
        self.assertEqual(nodeconf.get_key(text, "node", "location"), "Oostende")
        with self.assertRaises(Refused):
            nodeconf.set_callsign(env, "N0CALL")
        self.assertEqual(nodeconf.callsign(env), "ON0OWN-HS")

    def test_smartspot_ready_is_the_gate_of_the_daemon(self):
        d = tmpdir(self)
        make_root(d)
        run = lambda: subprocess.run([sys.executable, "-I", os.path.join(BIN, "smartspot-ready")], capture_output=True,  # noqa: E731
                                     env={"SMARTSPOT_SETUP_TEST_ROOT": d, "PATH": "/usr/bin:/bin"}, check=False, text=True)
        r = run()
        self.assertEqual(r.returncode, 1, "N0CALL, and the daemon may start")
        self.assertIn("no callsign yet", r.stderr)
        nodeconf.set_callsign(SimEnv(d, World(d)), "ON0OWN-HS")
        self.assertEqual(run().returncode, 0)
        os.remove(d + "/etc/smartspotd/smartspotd.conf")
        self.assertEqual(run().returncode, 1, "no configuration at all, and the daemon may start")


class Provision(unittest.TestCase):
    FILE = "/boot/firmware/smartspot-setup.txt"
    DONE = "/boot/firmware/smartspot-setup.done.txt"

    def card(self, text, **kw):
        env, w = unit(self, **kw)
        with open(env.p(self.FILE), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        w.nm_running = False                        # it runs before NetworkManager is up
        said = []
        had = provision.run(env, said.append)
        return env, w, said, had

    def done(self, env):
        with open(env.p(self.DONE), encoding="utf-8", newline="") as f:
            return f.read()

    def test_everything_at_once(self):
        text = ("﻿# my unit\r\nwifi_ssid = Home net\r\nwifi_passphrase=\"  spaced secret \"\r\nwifi_country = be\r\n"
                "ssh_key = %s\r\nssh_key = %s\r\ncallsign = on0own-hs\r\nhostname = Spot-7\r\n"
                "setup_passphrase = my-own-setup-secret\r\n" % (ed25519(1), ed25519(2, "second")))
        env, w, said, had = self.card(text)
        self.assertTrue(had)
        # Wi-Fi: a key file NetworkManager finds when it starts, kept whatever happens
        files = [n for n in os.listdir(env.nm_conn_dir) if n.startswith("smartspot-wifi-")]
        self.assertEqual(len(files), 1)
        self.assertEqual(mode(env.nm_conn_dir + "/" + files[0]), 0o600)
        with open(env.nm_conn_dir + "/" + files[0], encoding="utf-8") as f:
            kf = read_keyfile(f.read())
        self.assertEqual((ssid_of(kf["wifi"]["ssid"]), kf_unescape(kf["wifi-security"]["psk"])), ("Home net", "  spaced secret "))
        state = store.State(env)
        (profile,) = state.get("profiles").values()
        self.assertEqual((profile["ssid"], profile["keep"], profile["verified"]), ("Home net", True, False))
        self.assertEqual((state.get("country"), w.country), ("BE", "BE"))
        self.assertEqual(state.get("ap")["psk"], "my-own-setup-secret")
        # SSH, callsign, host name
        self.assertEqual(len(sshkeys.status(env)["keys"]), 2)
        self.assertIn("ssh.service", w.enabled)
        self.assertEqual(nodeconf.callsign(env), "ON0OWN-HS")
        with open(env.p("/etc/hostname"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "spot-7\n")
        with open(env.p("/etc/hosts"), encoding="utf-8") as f:
            self.assertIn("127.0.1.1\t\tspot-7\n", f.read())
        # the file is gone, and what is left says what was done without the secrets
        self.assertFalse(os.path.exists(env.p(self.FILE)))
        report = self.done(env)
        self.assertIn("wifi_ssid: the network 'Home net' is kept", report)
        self.assertIn("callsign: set to ON0OWN-HS", report)
        self.assertEqual(report.count("ssh_key (line"), 2)
        self.assertNotIn("NOT done", report)
        for secret in ("spaced secret", "my-own-setup-secret"):
            self.assertNotIn(secret, report)
            self.assertNotIn(secret, "\n".join(said))
            for argv, _ in w.calls:
                self.assertNotIn(secret, " ".join(argv))

    def test_the_secret_is_overwritten_where_it_lay(self):
        env, _ = unit(self)
        path = env.p(self.FILE)
        with open(path, "w", encoding="utf-8") as f:
            f.write("wifi_ssid = Home\nwifi_passphrase = overwrite-me-please\n")
        fd = os.open(path, os.O_RDONLY)             # what a card reader would find in the old blocks
        try:
            size = os.fstat(fd).st_size
            provision.scrub(path)
            self.assertFalse(os.path.exists(path))
            self.assertEqual(os.pread(fd, size, 0), b"#" * size)
        finally:
            os.close(fd)

    def test_mistakes_are_said_and_the_rest_is_done(self):
        text = ("wifi_ssid = Home\nwifi_passphrase = short\ncallsign = N0CALL\nhostname = bad name\nssh_key = not a key\n"
                "ssh_key = %s\nfoo = bar\njust words\nwifi_country = ZZ\nsetup_passphrase = tiny\nsetup_ap = perhaps\n" % ed25519(3))
        env, w, said, _ = self.card(text)
        report = self.done(env)
        for line in ("wifi_ssid (line 1): NOT done.", "callsign (line 3): NOT done.", "hostname (line 4): NOT done.",
                     "ssh_key (line 5): NOT done.", "line 7: 'foo' is not a setting", "line 8: not 'key = value'",
                     "wifi_country (line 9): NOT done.", "setup_passphrase (line 10): NOT done.", "setup_ap (line 11): NOT done."):
            self.assertIn(line, report)
        self.assertIn("ssh_key (line 6): added", report)
        self.assertNotIn("short", report.replace("too short", ""))
        self.assertNotIn("tiny", report)
        self.assertEqual([n for n in os.listdir(env.nm_conn_dir) if n.startswith("smartspot-wifi-")], [])
        self.assertEqual(nodeconf.callsign(env), "")
        self.assertRegex(store.State(env).get("ap")["psk"], r"^[a-z2-9-]{14}$")      # the unit's own stays
        self.assertEqual(len(sshkeys.status(env)["keys"]), 1)
        self.assertFalse(os.path.exists(env.p(self.FILE)))

    def test_no_file_nothing_happens(self):
        env, w = unit(self)
        self.assertFalse(provision.run(env))
        self.assertEqual(w.calls, [])
        self.assertFalse(os.path.exists(env.p(self.DONE)))
        self.assertFalse(os.path.exists(env.state_dir))

    def test_a_link_or_a_huge_file_is_not_read(self):
        env, _ = unit(self)
        with open(env.p("/etc/secret"), "w", encoding="utf-8") as f:
            f.write("callsign = ON0OWN\n")
        os.symlink(env.p("/etc/secret"), env.p(self.FILE))
        self.assertFalse(provision.run(env))
        self.assertTrue(os.path.exists(env.p("/etc/secret")))
        os.remove(env.p(self.FILE))
        with open(env.p(self.FILE), "w", encoding="utf-8") as f:
            f.write("callsign = ON0OWN\n" + "# padding\n" * 8000)
        self.assertTrue(provision.run(env))
        self.assertEqual(nodeconf.callsign(env), "")
        self.assertIn("too large", self.done(env))

    def test_setup_network_switched_off_from_the_card(self):
        env, _, _, _ = self.card("setup_ap = no\n")
        self.assertIs(store.State(env).get("setup_ap"), False)
        with open(env.p("/boot/firmware/SMARTSPOT-ACCESS.txt"), encoding="utf-8") as f:
            self.assertIn("switched off", f.read())

    def test_the_network_given_on_the_card_is_joined_at_this_very_boot(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = {"psk": "correct horse 42", "signal": 70}
        with open(b.dir + self.FILE, "w", encoding="utf-8") as f:
            f.write("wifi_ssid = Home\nwifi_passphrase = correct horse 42\ncallsign = ON0OWN-HS\n")
        b.world.nm_running = False
        provision.run(b.env)
        b.world.nm_running = True
        b.world.reload_profiles()                   # NetworkManager starts, and reads its key files
        b.boot()
        took = b.until(lambda: b.state == "online", 60, "online on the network from the card")
        self.assertLessEqual(took, 30)
        b.run(600)
        self.assertEqual(b.events("ap-up"), [])
        b.assert_secret_only_in("correct horse 42", [CONN_DIR + "/" + n for n in os.listdir(b.dir + CONN_DIR)
                                                     if n.startswith("smartspot-wifi-")])

    def test_a_wrong_passphrase_on_the_card_is_kept_and_explained(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = {"psk": "correct horse 42", "signal": 70}
        with open(b.dir + self.FILE, "w", encoding="utf-8") as f:
            f.write("wifi_ssid = Home\nwifi_passphrase = typed it wrong\n")
        b.world.nm_running = False
        provision.run(b.env)
        b.world.nm_running = True
        b.world.reload_profiles()
        b.boot()
        b.until(b.ap_up, 90 + 60 + 20, "the setup network")
        st = b.status()
        self.assertEqual(st["last_error"], {"ssid": "Home", "why": "the passphrase was not accepted"})
        self.assertEqual([(p["ssid"], p["verified"]) for p in st["saved"]], [("Home", False)])
        b.ask({"op": "wifi", "ssid": "Home", "psk": "correct horse 42"})
        b.until(lambda: b.state == "online", 60, "online with the right one")
        self.assertEqual(len([n for n in os.listdir(b.dir + CONN_DIR) if n.startswith("smartspot-wifi-")]), 1)


class Tailscale(unittest.TestCase):
    KEY = "tskey-auth-" + "kSYNTHETIC0CNTRL-0123456789abcdefSYNTHETIC"      # made up for this test

    def test_up_with_a_key_that_is_never_an_argument(self):
        env, w = unit(self)
        tailscale.up(env, ["--ssh", "spot-7"], (self.KEY + "\n").encode(), sleep=lambda s: None)
        ts = w.tailscale
        self.assertEqual(ts["authkey_seen"], self.KEY)
        self.assertEqual(ts["authkey_mode"], 0o600)
        self.assertEqual([a for a in ts["up_args"] if not a.startswith("--auth-key=")], ["--reset", "--ssh", "--hostname=spot-7", "--timeout=45s"])
        for argv, _ in w.calls:
            self.assertNotIn(self.KEY, " ".join(argv))
        self.assertEqual(os.listdir(env.p("/run/smartspot-helper")), [], "the key was left behind")
        self.assertEqual(mode(env.p("/run/smartspot-helper")), 0o700)
        self.assertIn("tailscaled.service", w.enabled)
        st = tailscale.status(env)
        self.assertEqual((st["state"], st["ip"], st["ssh"], st["tailnet"]), ("connected", "100.64.0.7", True, "example.org"))

    def test_a_key_that_is_refused_leaves_tailscale_off_and_is_not_repeated(self):
        env, w = unit(self)
        w.tailscale["fail"] = "backend error: invalid key: %s not valid\n" % self.KEY
        with self.assertRaises(Refused) as r:
            tailscale.up(env, [], self.KEY.encode(), sleep=lambda s: None)
        self.assertNotIn(self.KEY, str(r.exception))
        self.assertIn("(the key)", str(r.exception))
        self.assertNotIn("tailscaled.service", w.enabled)
        self.assertNotIn("tailscaled.service", w.units)
        self.assertEqual(os.listdir(env.p("/run/smartspot-helper")), [])

    def test_what_is_not_an_auth_key(self):
        env, w = unit(self)
        for bad in (b"", b"short", b"has spaces in it and is long", b"x" * 300, "ünïcödé-key-0123456789".encode(), b"key;rm -rf /12345678"):
            with self.subTest(bad=bad[:20]), self.assertRaises(Refused):
                tailscale.up(env, [], bad, sleep=lambda s: None)
        self.assertEqual(w.calls, [], "something was run for a key that is none")
        for args in (["--ssh", "--ssh"], ["a", "b"], ["-bad-"], ["UPPER_under"]):
            with self.subTest(args=args), self.assertRaises(Refused):
                tailscale.up(env, args, self.KEY.encode(), sleep=lambda s: None)

    def test_login_gives_the_link_and_waits_in_a_unit_of_its_own(self):
        env, w = unit(self)
        st = tailscale.login(env, ["spot-7"], helper="/usr/local/sbin/smartspot-helper", sleep=lambda s: None)
        self.assertEqual(st["login_url"], "https://login.tailscale.example/a/0123456789abcdef")
        self.assertEqual(st["state"], "waiting for your login")
        run = [argv for argv, _ in w.calls if argv[0] == "systemd-run"][0]
        self.assertIn("--unit=smartspot-tailscale-login.service", run)
        self.assertEqual(run[-3:], ["/usr/local/sbin/smartspot-helper", "tailscale-wait", "spot-7"])
        # the waiting itself, when somebody logs in
        tailscale.wait(env, ["spot-7"])
        self.assertEqual(w.tailscale["up_args"], ["--reset", "--hostname=spot-7", "--timeout=15m"])
        self.assertEqual(tailscale.status(env)["state"], "connected")

    def test_no_link_or_nobody_came_and_it_is_off_again(self):
        env, w = unit(self)
        w.tailscale["fail"] = "timeout\n"
        with self.assertRaises(Refused):
            tailscale.login(env, [], sleep=lambda s: None)
        self.assertNotIn("tailscaled.service", w.enabled)
        w.units["tailscaled.service"] = "active"
        w.enabled.add("tailscaled.service")
        tailscale.wait(env, [])
        self.assertNotIn("tailscaled.service", w.enabled, "nobody logged in, and Tailscale stayed on")

    def test_down(self):
        env, w = unit(self)
        tailscale.up(env, [], self.KEY.encode(), sleep=lambda s: None)
        tailscale.down(env, [])
        self.assertNotIn("tailscaled.service", w.enabled)
        self.assertNotIn("tailscaled.service", w.units)
        self.assertIn(["tailscale", "logout"], [argv for argv, _ in w.calls])
        self.assertEqual(tailscale.status(env)["state"], "off")

    def test_a_link_that_is_not_one_is_not_shown(self):
        env, w = unit(self)
        w.units["tailscaled.service"] = "active"
        for url in ("javascript:alert(1)", "http://login.tailscale.example/a/1", "https://x/<script>", "https://ok.example/a b"):
            w.tailscale.update(state="NeedsLogin", url=url)
            self.assertEqual(tailscale.status(env)["login_url"], "", url)

    def test_not_installed(self):
        env, w = unit(self)
        w._cmd_tailscale = None                     # pylint: disable=protected-access
        self.assertEqual(tailscale.status(env), dict(tailscale.status(env), installed=False, state="not installed"))
        with self.assertRaises(Refused):
            tailscale.up(env, [], self.KEY.encode(), sleep=lambda s: None)


class Identity(unittest.TestCase):
    def test_made_once_and_kept(self):
        env, _ = unit(self)
        a = store.ensure_identity(env, store.State(env))
        b = store.ensure_identity(env, store.State(env))
        self.assertEqual(a, b)
        self.assertEqual(a["ssid"], "SmartSPOT-Setup-C3D4")
        self.assertRegex(a["uuid"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        self.assertEqual(mode(env.state_dir), 0o700)
        self.assertEqual(mode(env.state_dir + "/state.json"), 0o600)

    def test_no_two_alike(self):
        secrets = {store.new_secret() for _ in range(2000)}
        self.assertEqual(len(secrets), 2000)
        for s in list(secrets)[:50]:
            self.assertRegex(s, r"^[a-hj-km-np-z2-9]{4}-[a-hj-km-np-z2-9]{4}-[a-hj-km-np-z2-9]{4}$")
            self.assertEqual(validate.setup_passphrase(s), s)
        # every character of the alphabet turns up: it is not a short list of words
        self.assertEqual(set("".join(secrets)) - {"-"}, set(store.ALPHABET))

    def test_without_a_serial_number(self):
        env, _ = unit(self)
        os.remove(env.p("/sys/firmware/devicetree/base/serial-number"))
        self.assertEqual(store.unit_suffix(env), "CDEF")           # the end of the machine-id
        with open(env.p("/etc/machine-id"), "w", encoding="ascii") as f:
            f.write("uninitialized\n")
        self.assertRegex(store.unit_suffix(env), r"^[0-9A-F]{4}$")

    def test_a_state_file_that_cannot_be_read_does_not_stop_the_unit(self):
        env, _ = unit(self)
        os.makedirs(env.state_dir, mode=0o700)
        with open(env.state_dir + "/state.json", "w", encoding="utf-8") as f:
            f.write("{ this is not json")
        state = store.State(env)
        self.assertEqual(state.data, {})
        self.assertTrue(os.path.exists(env.state_dir + "/state.json.unreadable"))
        self.assertTrue(store.ensure_identity(env, state)["psk"])

    def test_state_is_json_without_a_wifi_passphrase_in_it(self):
        b = Bench(self, ethernet=False)
        b.world.air["Home"] = {"psk": "correct horse 42", "signal": 70}
        b.boot()
        b.until(b.ap_up, 60, "the setup network")
        b.ask({"op": "wifi", "ssid": "Home", "psk": "correct horse 42"})
        b.until(lambda: b.state == "online", 60, "online")
        with open(b.dir + "/var/lib/smartspot-setup/state.json", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(sorted(data), ["ap", "claim", "profiles"])
        self.assertNotIn("correct horse 42", json.dumps(data))


class BootPartitionNames(unittest.TestCase):
    """The boot partition is FAT: it does not tell capitals from small letters.
    The file the unit writes its access to was once SMARTSPOT-SETUP.txt, which
    there is the same name as the settings file smartspot-setup.txt: the unit
    would have read its own note as settings at the next start, and removed it."""

    def test_no_two_files_are_the_same_name_on_fat(self):
        from smartspot_setup import netctl, provision
        names = [netctl.DISCOVERY, provision.FILE, provision.DONE, "smartspot-setup.example.txt"]
        self.assertEqual(len({n.lower() for n in names}), len(names), names)
        self.assertEqual(netctl.DISCOVERY, "SMARTSPOT-ACCESS.txt")

    def test_the_names_fit_what_the_texts_say(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ("README.md", "etc/smartspot-setup.example.txt", "setup/smartspot_setup/portal.py"):
            with open(os.path.join(here, rel), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("SMARTSPOT-ACCESS.txt", text, rel)
            self.assertNotIn("SMARTSPOT-SETUP.txt", text, rel)


if __name__ == "__main__":
    unittest.main()
