#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""This unit's name on its local network (setup/smartspot_setup/unitname.py): smartspot-xxxx of its own from its first start,
and the owner's on the System page.

  Names       what a name is, and what is made of /etc/hosts.
  FirstStart  the image's note and the first start: two cards of one image get names of their own, from random numbers and
              nothing of the card; a start later changes nothing; a start that ended half way is finished; a name that was
              given on purpose is kept; what cannot be written is tried again at the next start.
  Unit        the unit that runs it: before everything that uses the name.
  Rename      System -> Hostname, the controller: every place that has the name, mDNS, what is put back when a step does not
              take, and what is not touched (Tailscale, the callsign, the setup code, the networks).
  Pages       the System page over HTTP: the section, the form, the new address, the old name answered no longer, and the owner's
              HTTPS frontend not touched.

Nothing here changes the name of the machine it runs on: the kernel's name is a file of the test's own directory (sim.py), and
hostnamectl and busctl are the simulated unit's.
"""
import json
import os
import random
import re
import secrets
import socket
import stat
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import portal, provision, tailscale, unitname  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.daemon import Server                          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
MADE = re.compile(r"smartspot-[a-z0-9]{4}")
FRONT = "unit.tail0000.ts.net"


def drawn(seed):
    """A choice() whose letters come from a generator of the test's own: the same seed, the same name."""
    return random.Random(seed).choice


def never(_alphabet):
    raise AssertionError("a name was made where none was to be made")


class Card:
    """One card of the per-unit image, as it is flashed: the template name, and the note."""

    def __init__(self, tc, serial=None):
        self.b = Bench(tc)
        if serial is not None:
            with open(self.b.dir + "/sys/firmware/devicetree/base/serial-number", "w", encoding="ascii") as f:
                f.write(serial + "\0")
        with open(self.b.dir + unitname.PENDING, "w", encoding="utf-8") as f:
            f.write("this unit gets a name of its own at its first start\n")
        self.env, self.world = self.b.env, self.b.world

    def read(self, path):
        return self.b.read(path)

    def name(self):
        return self.read("/etc/hostname").strip()


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Names(unittest.TestCase):
    def test_a_made_name(self):
        letters = iter("ab12")
        self.assertEqual(unitname.make(lambda alphabet: next(letters)), "smartspot-ab12")
        seen = set()
        for _ in range(3000):
            n = unitname.make()
            self.assertRegex(n, MADE)
            seen.add(n)
        self.assertGreater(len(seen), 2990, "four characters of 36 each: hardly ever the same")
        self.assertEqual(unitname.make(drawn(7)), unitname.make(drawn(7)))
        self.assertNotEqual(unitname.make(drawn(7)), unitname.make(drawn(8)))

    def test_hosts(self):
        T = "127.0.0.1\tlocalhost\n::1\t\tlocalhost ip6-localhost ip6-loopback\nff02::1\t\tip6-allnodes\n\n127.0.1.1\t\tsmartspot\n"
        self.assertEqual(unitname.hosts_with(T, "smartspot", "smartspot-ab12"), T.replace("\tsmartspot\n", "\tsmartspot-ab12\n"))
        for text, old, new, want in (
                ("127.0.1.1\tsmartspot smartspot.lan mybox # mine\n", "smartspot", "shack", "127.0.1.1\tshack shack.lan mybox # mine\n"),
                ("127.0.0.1 localhost\n", "smartspot", "shack", "127.0.0.1 localhost\n127.0.1.1\t\tshack\n"),
                ("127.0.0.1 localhost", "smartspot", "shack", "127.0.0.1 localhost\n127.0.1.1\t\tshack\n"),
                ("127.0.1.1 mybox\n", "smartspot", "shack", "127.0.1.1 shack mybox\n"),
                ("127.0.1.1 shack smartspot\n", "smartspot", "shack", "127.0.1.1 shack\n"),
                ("# 127.0.1.1 smartspot\n127.0.1.1 smartspot\n", "smartspot", "shack", "# 127.0.1.1 smartspot\n127.0.1.1 shack\n"),
                ("127.0.1.1 smartspotx smartspot\n", "smartspot", "shack", "127.0.1.1 smartspotx shack\n"),
                ("", "smartspot", "shack", "127.0.1.1\t\tshack\n")):
            with self.subTest(text=text, old=old):
                got = unitname.hosts_with(text, old, new)
                self.assertEqual(got, want)
                self.assertIn(new, unitname.names_in_hosts(got))
                self.assertNotIn(old, unitname.names_in_hosts(got))

    def test_what_the_owner_may_type(self):
        for text, want in (("shack", "shack"), ("Shack-1", "shack-1"), ("  shack  ", "shack"), ("shack.local", "shack"),
                           ("a", "a"), ("x" * 63, "x" * 63), ("smartspot", "smartspot"), ("on0abc-hs", "on0abc-hs")):
            self.assertEqual(unitname.check(text), want, text)
        for text in ("", "  ", ".local", "-a", "a-", "a_b", "a.b", "shack.lan", "x" * 64, "localhost", "LocalHost", "123", "naïve", "a b",
                     "a\nb", "<b>", 5, None, ["shack"]):
            with self.subTest(text=text):
                with self.assertRaises(Refused):
                    unitname.check(text)


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class FirstStart(unittest.TestCase):
    def test_two_cards_of_one_image_get_names_of_their_own(self):
        one, two = Card(self), Card(self)
        self.assertEqual((one.name(), two.name()), ("smartspot", "smartspot"), "the same image")
        a = unitname.first_start(one.env, drawn(1))
        b = unitname.first_start(two.env, drawn(2))
        self.assertEqual((a[1], b[1]), (True, True))
        self.assertNotEqual(a[0], b[0])
        for card, (name, _) in ((one, a), (two, b)):
            self.assertRegex(name, MADE)
            self.assertEqual(card.read("/etc/hostname"), name + "\n")
            self.assertEqual(unitname.names_in_hosts(card.read("/etc/hosts")), [name])
            self.assertIn("127.0.0.1\tlocalhost\n", card.read("/etc/hosts"))
            self.assertEqual(card.world.kernel_name(), name)
            self.assertFalse(os.path.exists(card.b.dir + unitname.PENDING))
            self.assertEqual(stat.S_IMODE(os.stat(card.b.dir + "/etc/hostname").st_mode), 0o644)
        # and with the kernel's own random numbers, as on a unit
        three, four = Card(self), Card(self)
        names = [unitname.first_start(c.env)[0] for c in (three, four)]
        self.assertEqual([bool(MADE.fullmatch(n)) for n in names], [True, True])
        self.assertNotEqual(names[0], names[1])

    def test_nothing_of_the_card_goes_into_it(self):
        """The same random numbers on two cards with another serial number, network address and machine: the same name.
        Other random numbers on two cards that are alike in everything else: other names."""
        one, two = Card(self, serial="10000000aaaaaaaa"), Card(self, serial="10000000bbbbbbbb")
        with open(two.b.dir + "/etc/machine-id", "w", encoding="ascii") as f:
            f.write("fedcba9876543210fedcba9876543210\n")
        two.world.eth_address = "10.9.8.7/24"
        self.assertEqual(unitname.first_start(one.env, drawn(5))[0], unitname.first_start(two.env, drawn(5))[0])
        three, four = Card(self), Card(self)
        self.assertNotEqual(unitname.first_start(three.env, drawn(5))[0], unitname.first_start(four.env, drawn(6))[0])

    def test_every_start_after_that_changes_nothing(self):
        card = Card(self)
        name = unitname.first_start(card.env, drawn(3))[0]
        before = {p: card.read(p) for p in ("/etc/hostname", "/etc/hosts")}
        times = {p: os.stat(card.b.dir + p).st_mtime_ns for p in before}
        for _ in range(3):                              # the next starts of the unit; the service does not even run then
            self.assertIsNone(unitname.first_start(card.env, never))
        self.assertEqual({p: card.read(p) for p in before}, before)
        self.assertEqual({p: os.stat(card.b.dir + p).st_mtime_ns for p in before}, times)
        self.assertEqual(card.world.kernel_name(), name)

    def test_a_start_that_ended_half_way_is_finished(self):
        card = Card(self)
        with open(card.b.dir + "/etc/hostname", "w", encoding="ascii") as f:   # the name was written, then the power went
            f.write("smartspot-zz99\n")
        self.assertEqual(unitname.first_start(card.env, never), ("smartspot-zz99", False))
        self.assertEqual(unitname.names_in_hosts(card.read("/etc/hosts")), ["smartspot-zz99"])
        self.assertEqual(card.world.kernel_name(), "smartspot-zz99")
        self.assertFalse(os.path.exists(card.b.dir + unitname.PENDING))

    def test_a_name_given_on_purpose_is_kept(self):
        card = Card(self)
        with open(card.b.dir + "/etc/hostname", "w", encoding="ascii") as f:
            f.write("mybox\n")
        self.assertEqual(unitname.first_start(card.env, never), ("mybox", False))
        self.assertEqual(card.name(), "mybox")
        self.assertEqual(unitname.names_in_hosts(card.read("/etc/hosts")), ["mybox"])

    def test_without_the_note_nothing_is_done(self):
        """An image built with SMARTSPOT_HOSTNAME: that name, on every card."""
        card = Card(self)
        os.remove(card.b.dir + unitname.PENDING)
        self.assertIsNone(unitname.first_start(card.env, never))
        self.assertEqual(card.name(), "smartspot")

    def test_what_cannot_be_written_is_tried_again(self):
        card = Card(self)
        etc = card.b.dir + "/etc"
        os.chmod(etc, 0o555)
        try:
            with self.assertRaises(OSError):
                unitname.first_start(card.env, drawn(4))
        finally:
            os.chmod(etc, 0o755)
        self.assertEqual(card.name(), "smartspot", "it keeps the image's name, and is reached as before")
        self.assertTrue(os.path.exists(card.b.dir + unitname.PENDING), "and tries again at the next start")
        name = unitname.first_start(card.env, drawn(4))[0]
        self.assertRegex(name, MADE)
        self.assertFalse(os.path.exists(card.b.dir + unitname.PENDING))

    def test_a_kernel_that_does_not_take_it_now(self):
        card = Card(self)
        os.chmod(card.b.dir + unitname.KERNEL, 0o444)
        said = []
        name = unitname.first_start(card.env, drawn(9), said.append)[0]
        self.assertEqual(card.name(), name)
        self.assertEqual(card.world.kernel_name(), "smartspot")
        self.assertFalse(os.path.exists(card.b.dir + unitname.PENDING), "the files have it: the kernel has it from the next start")
        self.assertTrue([x for x in said if "from the next start" in x], said)

    def test_a_name_from_smartspot_setup_txt_comes_after_it(self):
        card = Card(self)
        made = unitname.first_start(card.env, drawn(11))[0]
        with open(card.b.dir + "/etc/hosts", "a", encoding="ascii") as f:
            f.write("127.0.1.1\t%s.lan\n" % made)
        report = provision.apply(card.env, "hostname = Shack\n")
        self.assertIn("hostname: set to shack", report)
        self.assertEqual(card.name(), "shack")
        self.assertEqual(card.world.kernel_name(), "shack")
        names = unitname.names_in_hosts(card.read("/etc/hosts"))
        self.assertIn("shack", names)
        self.assertIn("shack.lan", names, "what else the line had stays")
        self.assertNotIn(made, names)


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Unit(unittest.TestCase):
    """smartspot-hostname.service: once, early, before everything that uses the name."""

    def setUp(self):
        with open(os.path.join(SRC, "image/systemd/smartspot-hostname.service"), encoding="utf-8") as f:
            self.lines = [x.strip() for x in f if x.strip() and not x.startswith("#")]

    def values(self, key):
        return [v for x in self.lines if x.startswith(key + "=") for v in x.split("=", 1)[1].split()]

    def test_it_runs_once_before_the_rest(self):
        self.assertIn("DefaultDependencies=no", self.lines)
        self.assertEqual(self.values("ConditionPathExists"), [unitname.PENDING])
        self.assertEqual(self.values("ExecStart"), ["/usr/local/lib/smartspot-setup/bin/smartspot-hostname"])
        self.assertEqual(self.values("Type"), ["oneshot"])
        self.assertEqual(self.values("WantedBy"), ["sysinit.target"])
        for u in ("sysinit.target", "NetworkManager.service", "avahi-daemon.service", "avahi-daemon.socket", "cloud-init-local.service",
                  "cloud-init-main.service", "cloud-init-network.service", "systemd-hostnamed.service", "smartspot-provision.service",
                  "smartspot-setup.service", "smartspot-hostkeys.service", "ssh.service", "sshd-keygen.service"):
            self.assertIn(u, self.values("Before"), u)
        self.assertEqual(self.values("After"), ["systemd-remount-fs.service"])
        with open(os.path.join(SRC, "image/etc/smartspot.preset"), encoding="utf-8") as f:
            self.assertIn("enable smartspot-hostname.service", f.read().splitlines())

    def test_the_program(self):
        path = os.path.join(SRC, "image/setup/bin/smartspot-hostname")
        self.assertTrue(os.access(path, os.X_OK))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("unitname.first_start(", text)
        self.assertIn("sys.exit(0)", text, "whatever goes wrong, the unit starts: with the name it has")


def bench(tc, **kw):
    b = Bench(tc, ethernet=True, callsign="ON0TST-HS", **kw)
    b.world.cable = True
    b.boot()
    b.until(lambda: b.state == "online" and b.c.net.lan, 30, "online on the cable")
    b.run(5)
    return b


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Rename(unittest.TestCase):
    def setUp(self):
        self.b = bench(self)
        self.b.world.calls.clear()

    def name(self, text):
        return self.b.ask({"op": "hostname-set", "name": text})

    def places(self):
        """What every place that has the unit's name says now."""
        b = self.b
        b.run(3)
        lan = dict(x.split("=", 1) for x in b.read("/run/smartspot-setup/lan.conf").splitlines() if x.startswith("hostname="))
        return {"hostname": b.read("/etc/hostname").strip(), "hosts": unitname.names_in_hosts(b.read("/etc/hosts")),
                "kernel": b.world.kernel_name(), "mdns": b.world.avahi_name, "lan.conf": lan.get("hostname"),
                "status": b.status()["hostname"],
                "access": re.findall(r"http://([a-z0-9-]+)\.local/", b.read("/boot/firmware/SMARTSPOT-ACCESS.txt")),
                "screen": re.findall(r"http://([a-z0-9-]+)\.local/", b.read("/run/issue.d/smartspot-code.issue"))}

    def test_the_new_name_everywhere(self):
        self.assertEqual(self.places()["lan.conf"], "smartspot")
        ans = self.name("Shack")
        self.assertEqual({k: ans[k] for k in ("ok", "changed", "name", "was", "mdns", "as")},
                         {"ok": True, "changed": True, "name": "shack", "was": "smartspot", "mdns": "announced", "as": ""})
        self.assertEqual(ans["addresses"][0], "192.168.1.50")
        self.assertEqual(self.places(), {"hostname": "shack", "hosts": ["shack"], "kernel": "shack", "mdns": "shack", "lan.conf": "shack",
                                         "status": "shack", "access": ["shack"], "screen": ["shack"]})
        self.assertIn("127.0.0.1\tlocalhost\n", self.b.read("/etc/hosts"))
        self.assertTrue([x for x in self.b.logs if "this unit's name: shack.local (was smartspot.local)" in x], self.b.logs)

    def test_what_is_not_touched(self):
        b = self.b
        before = {"callsign": b.status()["callsign"], "claim": b.c.net.claim, "front": b.c.state.get("https_front"),
                  "conf": b.read("/etc/smartspotd/smartspotd.conf"), "profiles": sorted(b.world.profiles),
                  "setup": b.read("/etc/smartspot-setup/setup.conf")}
        self.assertIs(self.name("shack")["ok"], True)
        b.run(5)
        self.assertEqual(before, {"callsign": b.status()["callsign"], "claim": b.c.net.claim, "front": b.c.state.get("https_front"),
                                  "conf": b.read("/etc/smartspotd/smartspotd.conf"), "profiles": sorted(b.world.profiles),
                                  "setup": b.read("/etc/smartspot-setup/setup.conf")})
        ran = [argv for argv, _ in b.world.calls]
        self.assertEqual([a for a in ran if a[0] in ("tailscale", "nmcli") and a[1:2] not in (["-t"], ["--terse"]) and "modify" in a], [])
        self.assertEqual([a for a in ran if a[0] == "tailscale"], [["tailscale", "version"]], "never on a tailnet: only looked whether it is there")
        self.assertEqual([a for a in ran if a[0] in ("hostnamectl", "busctl")],
                         [["hostnamectl", "set-hostname", "shack"], list(unitname.AVAHI) + ["SetHostName", "s", "shack"],
                          list(unitname.AVAHI) + ["GetHostName"]])
        self.assertEqual([a for a in ran if a[0] == "systemctl" and a[1:2] in (["reboot"], ["restart"], ["poweroff"])], [], "no restart")

    def test_not_a_name(self):
        before = self.places()
        for text in ("", "-x", "shack.lan", "x" * 64, "localhost", "a b", 5, None):
            with self.subTest(text=text):
                ans = self.b.ask({"op": "hostname-set", "name": text})
                self.assertIs(ans["ok"], False)
        for bad in ({"op": "hostname-set"}, {"op": "hostname-set", "name": "shack", "also": 1}):
            self.assertEqual(self.b.ask(bad), {"ok": False, "error": "Bad request"})
        self.assertEqual(self.places(), before)
        self.assertEqual([a for a, _ in self.b.world.calls if a[0] in ("hostnamectl", "busctl", "hostname")], [])

    def test_the_name_it_has(self):
        ans = self.name("smartspot.local")
        self.assertEqual((ans["ok"], ans["changed"], ans["name"]), (True, False, "smartspot"))
        self.assertEqual([a for a, _ in self.b.world.calls if a[0] in ("hostnamectl", "busctl", "hostname")], [])

    def test_the_same_twice(self):
        """A form sent twice (a double click): the second finds the name there, and nothing is done again."""
        first, second = self.name("shack"), self.name("shack")
        self.assertEqual((first["changed"], second["changed"], second["name"]), (True, False, "shack"))
        self.assertEqual(len([a for a, _ in self.b.world.calls if a[:2] == ["hostnamectl", "set-hostname"]]), 1)

    def test_another_device_has_that_name(self):
        self.b.world.avahi_taken = {"shack"}
        ans = self.name("shack")
        self.assertEqual((ans["ok"], ans["name"], ans["mdns"], ans["as"]), (True, "shack", "announced", "shack-2"))
        self.assertEqual(self.places()["hostname"], "shack")

    def test_without_systemd_hostnamed(self):
        self.b.world.hostnamed = False
        self.assertIs(self.name("shack")["ok"], True)
        self.assertEqual(self.places()["kernel"], "shack")

    def test_without_avahi(self):
        self.b.world.avahi = False
        ans = self.name("shack")
        self.assertEqual((ans["ok"], ans["mdns"]), (True, "later"))
        self.assertEqual(self.places()["hostname"], "shack")

    def test_a_step_that_does_not_take_puts_everything_back(self):
        before, hosts = self.places(), self.b.read("/etc/hosts")
        os.mkdir(self.b.dir + "/etc/hostname.new")         # where /etc/hostname is written first: it cannot be
        ans = self.name("shack")
        self.assertIs(ans["ok"], False)
        self.assertIn("The name was not changed", ans["error"])
        os.rmdir(self.b.dir + "/etc/hostname.new")
        self.assertEqual(self.b.read("/etc/hosts"), hosts, "written before: put back")
        self.assertEqual(self.places(), before)

    def test_what_does_not_read_back_is_put_back(self):
        w = self.b.world
        real = w._cmd_hostnamectl                                                   # pylint: disable=protected-access

        def wrong(a, data):
            status = real(a, data)
            if a[:1] == ["set-hostname"] and a[1] == "shack":
                w.kernel_name("something-else")
            return status

        w._cmd_hostnamectl = wrong                                                  # pylint: disable=protected-access
        before = self.places()
        ans = self.name("shack")
        self.assertIs(ans["ok"], False)
        self.assertIn("does not read back", ans["error"])
        self.assertEqual(self.places(), before)

    def test_one_after_the_other_and_at_once(self):
        for n in ("one", "two", "smartspot-ab12"):
            self.assertIs(self.name(n)["ok"], True)
        p = self.places()
        self.assertEqual((p["hostname"], p["hosts"], p["kernel"], p["lan.conf"]), ("smartspot-ab12", ["smartspot-ab12"], "smartspot-ab12",
                                                                                  "smartspot-ab12"))
        # two pages at the same moment: the controller takes one after the other, and the files agree with each other afterwards
        server = Server(self.b.env, self.b.c)
        self.addCleanup(server.close)
        got = []

        def client(name):
            s = socket.socket(socket.AF_UNIX)
            with s:
                s.settimeout(20)
                s.connect(self.b.env.run_dir + "/control.sock")
                s.sendall(json.dumps({"op": "hostname-set", "name": name}).encode() + b"\n")
                got.append(json.loads(s.makefile("rb").readline()))

        ts = [threading.Thread(target=client, args=(n,)) for n in ("alpha", "bravo")]
        for t in ts:
            t.start()
        for _ in range(2):
            server.serve(10)
        for t in ts:
            t.join(20)
        self.assertEqual(sorted(a["name"] for a in got), ["alpha", "bravo"])
        p = self.places()
        self.assertIn(p["hostname"], ("alpha", "bravo"))
        self.assertEqual((p["hosts"], p["kernel"], p["mdns"], p["lan.conf"], p["access"]), ([p["hostname"]], p["hostname"], p["hostname"],
                                                                                          p["hostname"], [p["hostname"]]))

    def test_a_name_changed_another_way_is_noticed(self):
        """By hand, or by smartspot-setup.txt: the pages, the screen and the file on the card follow."""
        with open(self.b.dir + "/etc/hostname", "w", encoding="ascii") as f:
            f.write("byhand\n")
        p = self.places()
        self.assertEqual((p["lan.conf"], p["status"], p["access"], p["screen"]), ("byhand", "byhand", ["byhand"], ["byhand"]))


def say(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_lan.Pages):
    def setUp(self):
        self.online_on_the_cable(callsign="ON0TST-HS")
        self.run_for(5)
        self.cookie = self.sign_in()
        self.csrf = self.token(cookie=self.cookie)

    def system(self, **kw):
        kw.setdefault("cookie", self.cookie)
        return self.http("GET", "/setup/", **kw)

    def rename(self, name, **kw):
        kw.setdefault("cookie", self.cookie)
        return self.http("POST", "/hostname", {"token": self.csrf, "name": name}, **kw)

    def test_the_section(self):
        status, _, text = self.system()
        self.assertEqual(status, 200)
        self.assertEqual(text.count("<h2>Hostname</h2>"), 1)
        part = text.split("<h2>Hostname</h2>")[1].split("</section>")[0]
        forms = re.findall(r"<form method=post action=(/[a-z-]+)>(.*?)</form>", part, re.S)
        self.assertEqual([p for p, _ in forms], ["/hostname"])
        self.assertIn("name=token value='%s'" % self.csrf, forms[0][1])
        self.assertIn("name=name maxlength=63 value='smartspot'", forms[0][1])
        plain = say(part)
        self.assertIn("Local network (mDNS) smartspot.local", plain)
        self.assertIn("Tailnet (Tailscale)", plain)
        self.assertIn("The tailnet name is Tailscale's own, and a change here leaves it as it is", plain)
        self.assertIn("no restart", plain)
        self.assertNotIn("<script", part.lower())
        self.assertNotIn("Hostname", self.http("GET", "/setup/")[2], "who is not signed in does not see it")

    def test_a_new_name_from_the_page(self):
        status, headers, text = self.rename("Shack")
        self.assertEqual(status, 200, text)
        self.assertNotIn("location", headers)
        plain = say(text)
        self.assertIn("<a href='http://shack.local/setup/'>http://shack.local/</a>", text)
        self.assertIn("<a href='http://192.168.1.50/setup/'>http://192.168.1.50/</a>", text)
        self.assertNotIn("fe80", text, "a link-local address is no address to open")
        self.assertIn("sign in once more", plain)
        self.assertIn("No restart", plain)
        self.run_for(3)
        self.assertEqual(self.http("GET", "/setup/", host="smartspot.local")[0], 421, "the old name is no longer this unit's")
        self.assertEqual(self.http("POST", "/hostname", {"token": self.csrf, "name": "x"}, host="smartspot.local", cookie=self.cookie)[0], 403)
        for host in ("shack.local", "shack", "shack-2.local", "192.168.1.50"):
            self.assertEqual(self.http("GET", "/setup/", host=host)[0], 200, host)
        status, _, text = self.system(host="shack.local")
        self.assertIn("Local network (mDNS) shack.local", say(text.split("<h2>Hostname</h2>")[1]))

    def test_what_is_refused(self):
        for name, part in (("-x", "Not a name"), ("localhost", "not to be given"), ("smartspot", "its name already")):
            with self.subTest(name=name):
                status, headers, _ = self.rename(name)
                self.assertEqual((status, headers.get("location")), (303, "/setup/"))
                self.assertIn(part, self.flash(cookie=self.cookie)[1])
        self.assertEqual(self.http("POST", "/hostname", {"token": "t" * 24, "name": "shack"}, cookie=self.cookie)[0], 403)
        self.assertEqual(self.http("POST", "/hostname", {"name": "shack"}, cookie=self.cookie)[0], 403)
        self.assertEqual(self.http("POST", "/hostname", {"token": self.csrf, "name": "shack"})[0], 403, "not signed in")
        self.assertEqual(self.rename("shack", headers=(("Origin", "http://evil.example"),))[0], 403)
        self.assertEqual(self.rename("shack", host="evil.example")[0], 403)
        self.assertEqual(self.http("GET", "/hostname?name=shack", cookie=self.cookie)[0], 404)
        self.run_for(3)
        self.assertEqual(self.b.read("/etc/hostname"), "smartspot\n")


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class FirstBoot(test_lan.Pages):
    """A card of the per-unit image at its first start: the unit makes its name before the controller and the pages start, and they
    answer to it; a restart later keeps it."""

    def start(self, cable=True, wifi=None, callsign="N0CALL", conf=""):
        b = self.b = Bench(self, ethernet=True, callsign=callsign, conf=conf)
        with open(b.dir + unitname.PENDING, "w", encoding="utf-8") as f:
            f.write("this unit gets a name of its own at its first start\n")
        self.made = unitname.first_start(b.env, drawn(31))[0]       # smartspot-hostname.service, before everything else
        b.world.air["Home"] = dict(test_lan.HOME)
        b.world.cable = cable
        b.boot()
        self.responses, self.changed = [], False
        self.unit = test_lan.Unit(b)
        self.stop = threading.Event()
        self._controller()
        self.addCleanup(self._close)
        return b

    def test_found_by_its_own_name_and_after_a_restart(self):
        self.online_on_the_cable()
        name = self.made
        self.assertRegex(name, MADE)
        for _ in range(2):
            self.run_for(3)
            status, _, text = self.http("GET", "/setup/", host=name + ".local")
            self.assertEqual(status, 200)
            self.assertIn("Sign in", text)
            self.assertEqual(self.http("GET", "/setup/", host="smartspot.local")[0], 421, "the image's name is nobody's")
            self.assertEqual(self.http("GET", "/setup/", host="192.168.1.50")[0], 200, "by its address as well")
            self.assertEqual(re.findall(r"http://([a-z0-9-]+)\.local/", self.b.read("/boot/firmware/SMARTSPOT-ACCESS.txt")), [name])
            self.assertEqual(re.findall(r"http://([a-z0-9-]+)\.local/", self.b.read("/run/issue.d/smartspot-code.issue")), [name])
            self.assertEqual(self.b.status()["hostname"], name)
            # the unit starts again: smartspot-hostname.service does not run (its note is gone), and nothing is renamed
            self.unit.close()
            self._stop_controller()
            self.assertIsNone(unitname.first_start(self.b.env, never))
            self.b.boot()
            self.unit = test_lan.Unit(self.b)
            self._controller()
            self.until(lambda: self.b.state == "online" and self.reachable(test_lan.ETH), 30, "the pages after the restart")
        self.assertEqual(self.b.read("/etc/hostname"), name + "\n")
        self.assertEqual(self.b.world.kernel_name(), name)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class TailnetName(unittest.TestCase):
    """The unit's name on a tailnet stays as it is. tailscaled tells the tailnet the hostname it read at its start, unless Tailscale was
    given a name of its own; the tailnet names the unit after it when that is new, unless an admin named it there (1.106.4 with the
    stand-in control server, not part of this repository; the test world does the same). So before a new local name, Tailscale is
    given the name it has now as its own, when it has none; and when that cannot be done or told, nothing is changed at all."""

    STATE = "/var/lib/tailscale/tailscaled.state"

    def setUp(self):
        self.b = bench(self)
        self.ts = self.b.world.tailscale

    def joined(self, own="", running=True, tailnet="smartspot"):
        """On a tailnet as tailnet.tail0000.ts.net, which it was named after its hostname then; own: Tailscale's own name for it."""
        w, ts = self.b.world, self.ts
        ts.update(identity=True, logged_out=False, state="Running" if running else "Stopped", url="", name=tailnet + ".tail0000.ts.net",
                  heard=own or "smartspot", started_as="smartspot")
        ts["prefs"]["Hostname"] = own
        if running:
            w.units["tailscaled.service"] = "active"
            w.enabled.add("tailscaled.service")
        else:
            w.units.pop("tailscaled.service", None)
            w.enabled.discard("tailscaled.service")
        self.card_has_tailscale()
        w.calls.clear()

    def card_has_tailscale(self):
        os.makedirs(self.b.world.p("/var/lib/tailscale"), mode=0o700, exist_ok=True)
        with open(self.b.world.p(self.STATE), "w", encoding="ascii") as f:
            f.write('{"_machinekey": "c3ludGhldGlj"}')

    def name(self, text):
        return self.b.ask({"op": "hostname-set", "name": text})

    def restart(self):
        """tailscaled starts again, as at the next start of the unit (systemd)."""
        w = self.b.world
        w.run(["systemctl", "restart", "tailscaled.service"], None)

    def tailscale_calls(self):
        return [a for a, _ in self.b.world.calls if a[0] == "tailscale"]

    def unchanged(self):
        self.assertEqual((self.b.read("/etc/hostname"), self.b.world.kernel_name()), ("smartspot\n", "smartspot"), "nothing was changed")
        self.assertEqual(unitname.names_in_hosts(self.b.read("/etc/hosts")), ["smartspot"])

    def test_what_the_world_does_without_it(self):
        """The trouble itself, in the test world as with 1.106.4: a new hostname, and at tailscaled's next start the tailnet name follows."""
        self.joined()
        self.b.world.kernel_name("shack")
        self.restart()
        self.assertEqual(self.ts["name"], "shack.tail0000.ts.net")

    def test_it_keeps_its_name(self):
        self.joined()
        ans = self.name("shack")
        self.assertIs(ans["ok"], True, ans)
        self.assertEqual(ans["tailnet"], "smartspot")
        self.assertEqual(self.ts["set_args"], ["--hostname=smartspot"])
        self.assertEqual(self.ts["prefs"]["Hostname"], "smartspot")
        calls = [a for a, _ in self.b.world.calls]
        self.assertLess(calls.index(["tailscale", "set", "--hostname=smartspot"]), calls.index(["hostnamectl", "set-hostname", "shack"]),
                        "Tailscale first: the unit's own name only once that is done")
        self.assertEqual((self.b.read("/etc/hostname"), self.b.world.kernel_name()), ("shack\n", "shack"))
        for _ in range(2):
            self.restart()
            self.assertEqual(self.ts["name"], "smartspot.tail0000.ts.net", "the tailnet name stays, also after tailscaled starts again")
        self.assertEqual(tailscale.status(self.b.c.env)["hostname"], "smartspot")
        self.assertEqual([a for a in self.tailscale_calls() if a[1:2] not in (["version"], ["status"]) and a[1:3] != ["debug", "prefs"]],
                         [["tailscale", "set", "--hostname=smartspot"]], "nothing else of Tailscale is changed: no up, no down, no serve")
        self.assertTrue([x for x in self.b.logs if "smartspot" in x and "tailnet" in x], self.b.logs)
        again = self.name("attic")
        self.assertIs(again["ok"], True)
        self.assertEqual(again["tailnet"], "", "it has a name of its own now: nothing more to do")
        self.restart()
        self.assertEqual(self.ts["name"], "smartspot.tail0000.ts.net")

    def test_the_name_tailscale_has(self):
        """Not the unit's hostname as such: what Tailscale tells the tailnet now (it read the hostname at its start)."""
        self.joined(tailnet="smartspot")
        self.ts["started_as"] = "older"
        self.ts["heard"] = "older"
        self.assertIs(self.name("shack")["ok"], True)
        self.assertEqual(self.ts["prefs"]["Hostname"], "older")
        self.restart()
        self.assertEqual(self.ts["name"], "smartspot.tail0000.ts.net")

    def test_a_name_of_its_own(self):
        self.joined(own="bench-name", tailnet="bench-name")
        ans = self.name("shack")
        self.assertEqual((ans["ok"], ans["tailnet"]), (True, ""))
        self.assertIsNone(self.ts["set_args"])
        self.restart()
        self.assertEqual(self.ts["name"], "bench-name.tail0000.ts.net")

    def test_disconnected(self):
        """Off the tailnet for now (Disconnect), its place there kept: tailscaled runs for the moment it takes, as for a leave, and is off again."""
        self.joined(running=False)
        ans = self.name("shack")
        self.assertEqual((ans["ok"], ans["tailnet"]), (True, "smartspot"), ans)
        self.assertEqual(self.ts["prefs"]["Hostname"], "smartspot")
        w = self.b.world
        self.assertNotEqual(w.units.get("tailscaled.service"), "active", "off again")
        self.assertNotIn("tailscaled.service", w.enabled)
        self.assertEqual(self.ts["state"], "Stopped")
        w.run(["systemctl", "start", "tailscaled.service"], None)
        self.ts["state"] = "Running"                    # connected again from the System page
        w._tailscale_says()                             # pylint: disable=protected-access
        self.assertEqual(self.ts["name"], "smartspot.tail0000.ts.net")

    def test_left_or_never_joined(self):
        for case in ("never", "left"):
            with self.subTest(case=case):
                self.setUp()
                if case == "left":
                    self.card_has_tailscale()           # a logout keeps the machine key, nothing else
                self.b.world.calls.clear()
                ans = self.name("shack")
                self.assertEqual((ans["ok"], ans["tailnet"]), (True, ""))
                self.assertIsNone(self.ts["set_args"])
                self.assertNotEqual(self.b.world.units.get("tailscaled.service"), "active")
                started = [a for a, _ in self.b.world.calls if a[:2] == ["systemctl", "start"] and "tailscaled.service" in a]
                self.assertEqual(bool(started), case == "left", "a card that never had Tailscale on a tailnet: not even started")

    def test_not_installed(self):
        self.ts["missing"] = True
        self.card_has_tailscale()
        ans = self.name("shack")
        self.assertEqual((ans["ok"], ans["tailnet"]), (True, ""))
        self.assertEqual(self.tailscale_calls(), [["tailscale", "version"]])

    def test_refused_and_nothing_changed(self):
        cases = {
            "join": lambda w, ts: w.units.update({tailscale.LOGIN_UNIT: "active"}),
            "leave": lambda w, ts: w.units.update({tailscale.LEAVE_UNIT + ".timer": "active"}),
            "failed": lambda w, ts: w.units.update({"tailscaled.service": "failed"}),
            "set fails": lambda w, ts: ts.update(set_fails="error: something\n"),
            "no answer": lambda w, ts: ts.update(status_raw="not json"),
            "settings unreadable": lambda w, ts: ts.update(prefs_raw="not json"),
        }
        for what, make in cases.items():
            for running in (True, False):
                with self.subTest(what=what, running=running):
                    self.setUp()
                    self.joined(running=running)
                    make(self.b.world, self.ts)
                    ans = self.name("shack")
                    self.assertIs(ans["ok"], False, ans)
                    self.assertIn("nothing was changed", ans["error"].lower())
                    self.unchanged()
                    self.assertEqual(self.ts["name"], "smartspot.tail0000.ts.net")
                    if not running and what != "failed":
                        self.assertNotEqual(self.b.world.units.get("tailscaled.service"), "active", "off again, as it was")
                    if what != "set fails":
                        self.assertIsNone(self.ts["set_args"])

    def test_on_the_page(self):
        """What the owner reads: the local name, and the tailnet's apart; after the change, that the tailnet keeps its name."""
        self.joined()
        st = self.b.status()
        html = portal.hostname_section(st, {"ts": tailscale.card(self.b.c.env)}, "x")
        self.assertIn("smartspot.tail0000.ts.net", html)
        ans = self.name("shack")
        page = portal.renamed(ans, False)
        self.assertIn("smartspot.tail0000.ts.net", page)
        self.assertIn("stays", page)


class Frontend(test_lan.Pages):
    """The owner's HTTPS frontend has a name of its own: a new local name changes nothing of it, and nobody there is signed out."""

    def setUp(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.online_on_the_cable(callsign="ON0TST-HS", conf="https_frontend_host = %s\nhttps_frontend_port = %d\n" % (FRONT, self.port))
        real = self.unit.port
        self.unit.port = lambda address: self.port if address == "front" else real(address)
        self.run_for(5)

    def test_signed_in_there_stays_so(self):
        there = self.sign_in(host=FRONT, address="front")
        here = self.sign_in()
        csrf = self.token(cookie=here)
        status, _, text = self.http("POST", "/hostname", {"token": csrf, "name": "shack"}, cookie=here)
        self.assertEqual(status, 200, text)
        self.run_for(3)
        status, _, text = self.http("GET", "/setup/", host=FRONT, address="front", cookie=there)
        self.assertEqual(status, 200)
        self.assertIn("<h2>Hostname</h2>", text, "still signed in through the frontend")
        self.assertEqual(self.b.c.net.front()["host"], FRONT)
        self.assertEqual([a for a, _ in self.b.world.calls if a[0] == "tailscale" and a[1:2] not in (["version"], ["status"])
                          and a[1:3] not in (["debug", "prefs"], ["serve", "status"])], [], "Tailscale is looked at, never changed")

    def test_from_the_frontend(self):
        there = self.sign_in(host=FRONT, address="front")
        csrf = self.token(cookie=there, host=FRONT, address="front")
        status, _, text = self.http("POST", "/hostname", {"token": csrf, "name": "shack"}, host=FRONT, address="front", cookie=there)
        self.assertEqual(status, 200, text)
        self.assertIn("<a href='/setup/'>", text, "this page's own name stays: back to the System page there")
        self.run_for(3)
        self.assertEqual(self.http("GET", "/setup/", host=FRONT, address="front", cookie=there)[0], 200)
        self.assertEqual(self.b.read("/etc/hostname"), "shack\n")


if __name__ == "__main__":
    unittest.main()
