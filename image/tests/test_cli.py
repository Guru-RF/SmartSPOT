# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-helper as the program it is: started with arguments and standard
input, in a directory that stands for the box (SMARTSPOT_SETUP_TEST_ROOT),
with stand-ins for the programs it runs (fakes/fakebin). What is checked here
is what only shows from outside: who may run it, exit statuses, and that a
secret is never an argument of anything.

This starts programs, so it only runs where that can do no harm: in the tests
container without a network (support.sandbox()), as somebody who is not root
(for root the helper works on the real system). Anywhere else it is skipped.
"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import mode, sandbox, tmpdir                          # noqa: E402  pylint: disable=wrong-import-position
from sim import make_root                                          # noqa: E402  pylint: disable=wrong-import-position
from test_units import ed25519                                     # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "setup", "bin")
HELPER = os.path.join(BIN, "smartspot-helper")
FAKE = os.path.join(HERE, "fakes", "fakebin")
STAND_INS = ("systemctl", "tailscale", "systemd-run", "nmcli", "ssh-keygen", "hostnamectl", "hostname", "raspi-config",
             "iw", "nft", "sync")
KEY = "tskey-auth-" + "kSYNTHETIC0CNTRL-0123456789abcdefSYNTHETIC"          # made up for this test


@unittest.skipIf(sandbox(), "starts programs, and this is " + sandbox())
@unittest.skipIf(os.geteuid() == 0, "starts the helper, and for root the helper works on the real system")
class Cli(unittest.TestCase):
    def setUp(self):
        self.root = tmpdir(self)
        make_root(self.root)
        os.makedirs(self.root + "/bin")
        for name in STAND_INS:
            os.symlink(FAKE, self.root + "/bin/" + name)
            # a stand-in that cannot be executed is one that is not there: say so before anything is started
            self.assertTrue(os.access(self.root + "/bin/" + name, os.X_OK), "the stand-in for %s cannot be executed" % name)

    def helper(self, *args, stdin="", env=None):
        e = {"SMARTSPOT_SETUP_TEST_ROOT": self.root, "PATH": self.root + "/bin"} if env is None else env
        return subprocess.run([sys.executable, "-I", HELPER, *args], input=stdin.encode(), capture_output=True,
                              env=e, check=False, timeout=60)

    def calls(self):
        try:
            with open(self.root + "/calls.log", encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def units(self):
        try:
            with open(self.root + "/units.json", encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            return {"active": [], "enabled": []}

    def never_an_argument(self, secret):
        for argv in self.calls():
            self.assertNotIn(secret, " ".join(argv), "a secret as an argument of %s" % argv[0])

    # ---- who, and how ---------------------------------------------------------------------------

    @unittest.skipIf(os.geteuid() == 0, "this is about somebody who is not root")
    def test_not_root_and_no_test_directory(self):
        r = self.helper("status", env={"PATH": self.root + "/bin"})
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"this is run as root", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_usage(self):
        for args in ([], ["no-such-command"], ["status", "a", "b", "c", "d"], ["callsign", "x" * 200], ["callsign", "a\x1bb"]):
            r = self.helper(*args)
            self.assertEqual(r.returncode, 2, args)
        self.assertEqual(self.calls(), [])
        for unlisted in (b"tailscale-wait", b"tailscale-join", b"tailscale-disconnect"):     # the ones that are not for people
            self.assertNotIn(unlisted, self.helper().stderr)

    def test_refusals_are_exit_status_1_and_say_why(self):
        for args, stdin in ((["callsign", "N0CALL"], ""), (["wifi-country", "Belgium"], ""), (["ssh-remove", "nope"], ""),
                            (["ssh-add"], "not a key"), (["wifi-add", "Home"], "short"), (["setup-ap", "perhaps"], ""),
                            (["hostname", "bad name"], ""), (["tailscale-up"], "not-a-key"), (["wifi-forget", "../x"], ""),
                            (["setup-passphrase"], "tooshort"), (["wifi-retry"], ""), (["status", "--yaml"], "")):
            r = self.helper(*args, stdin=stdin)
            self.assertEqual(r.returncode, 1, args)
            self.assertTrue(r.stderr.strip(), args)
            self.assertEqual(r.stdout, b"", args)

    def test_too_much_on_standard_input(self):
        r = self.helper("tailscale-up", stdin="x" * 600)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls(), [])

    # ---- SSH ------------------------------------------------------------------------------------

    def test_ssh_key(self):
        r = self.helper("ssh-add", stdin=ed25519(1) + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b"SHA256:", r.stdout)
        path = self.root + "/home/sysop/.ssh/authorized_keys"
        self.assertEqual(mode(path), 0o600)
        u = self.units()
        self.assertEqual((u["enabled"], u["active"]), (["ssh.service"], ["ssh.service"]))
        self.assertIn(["ssh-keygen", "-A"], self.calls())
        self.assertIn(["systemctl", "start", "--no-block", "ssh.service"], self.calls())
        fp = r.stdout.decode().split()[2].rstrip(";")
        self.assertTrue(fp.startswith("SHA256:"))
        self.assertEqual(self.helper("ssh-add", stdin=ed25519(1)).returncode, 1)
        self.assertEqual(self.helper("ssh-remove", fp).returncode, 0)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "")
        self.assertEqual(self.units()["enabled"], ["ssh.service"], "taking a key away does not switch the server off")

    # ---- Tailscale ------------------------------------------------------------------------------

    def test_tailscale_up(self):
        r = self.helper("tailscale-up", "--ssh", "spot-7", stdin=KEY + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b"on the tailnet as smartspot.tail0000.ts.net (100.64.0.7)", r.stdout)
        with open(self.root + "/authkey.seen", encoding="utf-8") as f:
            seen = json.load(f)
        self.assertEqual((seen["key"], seen["mode"]), (KEY, "0o600"))
        self.assertFalse(os.path.exists(seen["path"]), "the key was left behind")
        self.never_an_argument(KEY)
        self.assertNotIn(KEY.encode(), r.stdout + r.stderr)
        self.assertEqual(self.units()["enabled"], ["tailscaled.service"])

    def test_tailscale_up_on_a_card_that_cannot_be_written_to(self):
        open(self.root + "/enable.fail", "w", encoding="utf-8").close()
        r = self.helper("tailscale-up", stdin=KEY)
        self.assertEqual(r.returncode, 1, "it is not as asked")
        self.assertIn(b"on the tailnet as smartspot.tail0000.ts.net", r.stdout, "and it is on the tailnet")
        self.assertIn(b"it will not come back by itself after a restart", r.stderr)
        self.assertEqual(self.units(), {"active": ["tailscaled.service"], "enabled": []})
        self.assertIn(b"not switched on for every start", self.helper("status").stdout)
        os.remove(self.root + "/enable.fail")
        self.assertEqual(self.helper("tailscale-up", stdin=KEY).returncode, 0)
        self.assertNotIn(b"not switched on for every start", self.helper("status").stdout)

    def test_leaving_while_the_tailnet_cannot_be_told(self):
        self.assertEqual(self.helper("tailscale-up", stdin=KEY).returncode, 0)
        open(self.root + "/tailscale.away", "w", encoding="utf-8").close()
        r = self.helper("tailscale-down")
        self.assertEqual((r.returncode, r.stdout), (1, b""), "not said to have left")
        self.assertIn(b"the tailnet could not be told", r.stderr)
        self.assertEqual(self.units(), {"active": [], "enabled": []}, "off all the same")

    def test_leaving_when_it_is_off(self):
        """Disconnected on the System page before: its place is still on the card. To leave is to give that up too."""
        self.assertEqual(self.helper("tailscale-up", stdin=KEY).returncode, 0)
        self.assertEqual(self.helper("tailscale-disconnect").returncode, 0)
        with open(self.root + "/tailscale.json", encoding="utf-8") as f:
            self.assertTrue(json.load(f)["HaveNodeKey"])
        r = self.helper("tailscale-down")
        self.assertEqual((r.returncode, r.stdout), (0, b"left the tailnet; Tailscale is off\n"), r.stderr)
        with open(self.root + "/tailscale.json", encoding="utf-8") as f:
            self.assertNotIn("HaveNodeKey", json.load(f))
        self.assertEqual(self.units(), {"active": [], "enabled": []})

    def test_tailscale_up_refused_by_tailscale(self):
        open(self.root + "/tailscale.fail", "w", encoding="utf-8").close()
        r = self.helper("tailscale-up", stdin=KEY)
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"Tailscale did not join", r.stderr)
        self.assertNotIn(KEY.encode(), r.stdout + r.stderr, "the key in what the helper says")
        self.never_an_argument(KEY)
        self.assertEqual(self.units(), {"active": [], "enabled": []}, "it did not join, and Tailscale stayed on")

    def test_tailscale_login_and_down(self):
        r = self.helper("tailscale-login", "spot-7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b"https://login.tailscale.example/a/0123456789abcdef", r.stdout)
        run = [c for c in self.calls() if c[0] == "systemd-run"][0]
        self.assertIn("--unit=smartspot-tailscale-login.service", run)
        self.assertEqual(run[-2:], ["tailscale-wait", "spot-7"])
        st = json.loads(self.helper("status", "--json").stdout)
        self.assertEqual(st["tailscale"]["state"], "waiting for your login")
        self.assertEqual(self.helper("tailscale-down").returncode, 0)
        self.assertEqual(self.units(), {"active": [], "enabled": []})

    def test_tailscale_login_without_a_link(self):
        open(self.root + "/tailscale.nolink", "w", encoding="utf-8").close()
        r = self.helper("tailscale-login")
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"no login link", r.stderr)
        self.assertEqual(self.units()["enabled"], [])

    # ---- the rest, with no controller running ----------------------------------------------------

    def test_callsign_and_hostname(self):
        r = self.helper("callsign", "on0own-hs")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.root + "/etc/smartspotd/smartspotd.conf", encoding="utf-8") as f:
            self.assertIn("callsign      = ON0OWN-HS\n", f.read())
        self.assertIn(["systemctl", "restart", "--no-block", "smartspotd.service"], self.calls())
        self.assertEqual(self.helper("hostname", "Spot-7").returncode, 0)
        with open(self.root + "/etc/hostname", encoding="utf-8") as f:
            self.assertEqual(f.read(), "spot-7\n")

    def test_wifi_add_passphrase_on_standard_input(self):
        r = self.helper("wifi-add", "Home net", stdin="correct horse 42\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.root + "/etc/NetworkManager/system-connections"
        (name,) = [n for n in os.listdir(d) if n.startswith("smartspot-wifi-")]
        self.assertEqual(mode(d + "/" + name), 0o600)
        with open(d + "/" + name, encoding="utf-8") as f:
            self.assertIn("psk=correct horse 42\n", f.read())
        self.never_an_argument("correct horse 42")
        self.assertNotIn(b"correct horse", r.stdout + r.stderr)
        lst = self.helper("wifi-list").stdout.decode()
        self.assertIn("Home net", lst)
        self.assertEqual(self.helper("wifi-forget", lst.split()[0]).returncode, 0)
        self.assertEqual([n for n in os.listdir(d) if n.startswith("smartspot-wifi-")], [])

    def test_the_setup_network(self):
        r = self.helper("setup-show")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode()
        self.assertRegex(out, r"Wi-Fi network : SmartSPOT-Setup-C3D4\nPassphrase    : [a-z2-9-]{14}\nThen open     : http://192\.168\.249\.1/\n")
        first = out.splitlines()[1]
        self.assertEqual(self.helper("setup-show").stdout.decode().splitlines()[1], first, "another passphrase every time")
        r = self.helper("setup-passphrase", stdin="my own setup secret\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(b"my own setup secret", r.stdout)
        self.assertIn("Passphrase    : my own setup secret", self.helper("setup-show").stdout.decode())
        r = self.helper("setup-passphrase", "--new")
        new = r.stdout.decode().strip().split(": ")[-1]
        self.assertRegex(new, r"^[a-z2-9-]{14}$")
        self.assertIn("Passphrase    : " + new, self.helper("setup-show").stdout.decode())
        self.assertEqual(mode(self.root + "/var/lib/smartspot-setup/state.json"), 0o600)
        self.assertEqual(self.helper("setup-ap", "off").returncode, 0)
        with open(self.root + "/boot/firmware/SMARTSPOT-ACCESS.txt", encoding="utf-8") as f:
            text = f.read()
        self.assertIn("switched off", text)
        self.assertNotIn(new, text)

    def test_the_setup_code(self):
        r = self.helper("setup-code")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode()
        code = out.splitlines()[0].split(": ", 1)[1]
        self.assertRegex(code, r"\A[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}\Z")
        self.assertIn("http://smartspot.local/", out)
        self.assertIn("Setup code    : " + code, self.helper("setup-code").stdout.decode(), "another code every time")
        new = self.helper("setup-code", "--new").stdout.decode().splitlines()[0].split(": ", 1)[1]
        self.assertNotEqual(new, code)
        self.assertIn(new, self.helper("setup-code").stdout.decode())
        r = self.helper("setup-code", "--set", stdin="my own setup code 9\n")
        self.assertEqual((r.returncode, b"my own" in r.stdout + r.stderr), (0, False), r.stderr)
        self.assertIn("Setup code    : my own setup code 9", self.helper("setup-code").stdout.decode())
        with open(self.root + "/boot/firmware/SMARTSPOT-ACCESS.txt", encoding="utf-8") as f:
            self.assertIn("    Setup code    : my own setup code 9", f.read())
        for args, data in ((("setup-code", "--set"), "short"), (("setup-code", "--set"), ""), (("setup-code", "--show"), ""),
                           (("setup-code", "x", "y"), "")):
            self.assertEqual(self.helper(*args, stdin=data).returncode, 1, args)
        self.assertIn("Setup code    : my own setup code 9", self.helper("setup-code").stdout.decode())

    def test_status_without_a_controller(self):
        r = self.helper("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode()
        self.assertIn("the controller does not run", out)
        self.assertIn("callsign    not set", out)
        self.assertIn("SSH         off, 0 key(s) for sysop", out)
        self.assertIn("Tailscale   off", out)

    def test_provision_by_hand(self):
        with open(self.root + "/boot/firmware/smartspot-setup.txt", "w", encoding="utf-8") as f:
            f.write("callsign = ON0OWN-HS\nwifi_ssid = Home\nwifi_passphrase = correct horse 42\n")
        r = self.helper("provision")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.root + "/boot/firmware/smartspot-setup.txt"))
        self.assertNotIn(b"correct horse", r.stdout + r.stderr)
        self.never_an_argument("correct horse 42")
        self.assertIn(b"no smartspot-setup.txt", self.helper("provision").stdout)


if __name__ == "__main__":
    unittest.main()
