# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The tests must not be able to reach the machine they run on.

Why this file exists: on 2026-12-11 a first version of test_cli.py was run on
the build machine. Its stand-in for the system programs had no executable bit
and the helper's search path in a test directory went on to /usr/bin, so the
real `tailscale up --reset --ssh --hostname=...` ran, and the machine's own
Tailscale daemon obeyed. Three things now stand in the way, each on its own,
and each is held here:

    1. In a test directory the search path is DIR/bin and nothing else.
       What has no stand-in is "not installed"; a stand-in that cannot be
       executed is an error. Neither is a reason to look further.
    2. A test directory is one that says so (TEST_MARK). The helper refuses
       any other, whatever SMARTSPOT_SETUP_TEST_ROOT says.
    3. Tests that start programs only run in a container without a network,
       and the stand-in can be executed.

The probes here are `true` and the package's own programs: where one of the
three is broken, this file fails by running /usr/bin/true, not anything that
matters.
"""
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import sandbox, tmpdir                                # noqa: E402  pylint: disable=wrong-import-position
from sim import SimEnv, World, make_root                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.env import SAFE_PATH, TEST_MARK, Env          # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "setup", "bin")
FAKE = os.path.join(HERE, "fakes", "fakebin")
PROGRAM_TESTS = ("test_cli", "test_portal", "test_lan", "test_dash", "test_links", "test_lookup", "test_apply", "test_radio", "test_power", "test_system",
                 "test_netinfo", "test_tailscale", "test_firstoff", "test_unitname", "test_defaults", "test_hdmi",
                 "test_verifybuilt", "test_apppage", "test_backup")     # the ones that start programs or open sockets


class SearchPath(unittest.TestCase):
    def test_a_test_directory_has_the_stand_ins_and_nothing_else(self):
        d = tmpdir(self)
        os.makedirs(d + "/bin")
        env = Env(d)
        self.assertEqual(env.path, d + "/bin")
        for part in SAFE_PATH.split(":"):
            self.assertNotIn(part, env.path.split(":"))
        self.assertEqual(env.run(["true"])[0], 127, "a program of the machine was run from a test directory")
        self.assertEqual(env.spawn(["true"]).done()[0], 127, "a program of the machine was started from a test directory")
        self.assertEqual(env.systemctl("--version")[0], 127)

    def test_a_stand_in_without_the_executable_bit_is_an_error_not_a_reason_to_look_further(self):
        d = tmpdir(self)
        os.makedirs(d + "/bin")
        with open(d + "/bin/true", "w", encoding="ascii") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(d + "/bin/true", 0o644)
        env = Env(d)
        self.assertEqual(env.run(["true"])[0], 126)
        self.assertEqual(env.spawn(["true"]).done()[0], 126)

    def test_a_stand_in_is_what_runs(self):
        d = tmpdir(self)
        os.makedirs(d + "/bin")
        with open(d + "/bin/true", "w", encoding="ascii") as f:
            f.write("#!/bin/sh\necho stand-in\nexit 7\n")
        os.chmod(d + "/bin/true", 0o755)
        self.assertEqual(Env(d).run(["true"])[:2], (7, "stand-in\n"))

    def test_what_is_not_a_test_directory(self):
        for bad in ("relative/dir", "/", "//", "/tmp/a:b", "/proc/self/root"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Env(bad)
        self.assertEqual(Env().path, SAFE_PATH)
        self.assertFalse(Env().test)

    def test_the_simulation_starts_nothing_at_all(self):
        d = tmpdir(self)
        make_root(d)
        w = World(d)
        env = SimEnv(d, w)
        self.assertEqual(env.run(["true"])[0], 127)                 # the World does not know it: not installed
        self.assertEqual(w.calls[-1][0], ["true"])                  # ... and it was the World that was asked
        self.assertTrue(os.path.isfile(d + "/" + TEST_MARK))


class MarkedDirectory(unittest.TestCase):
    def run_program(self, name, root, *args):
        return subprocess.run([sys.executable, "-I", os.path.join(BIN, name), *args], capture_output=True, check=False,
                              env={"SMARTSPOT_SETUP_TEST_ROOT": root, "PATH": root + "/bin"}, timeout=60, text=True)

    @unittest.skipIf(os.geteuid() == 0, "root never looks at SMARTSPOT_SETUP_TEST_ROOT")
    def test_a_directory_that_does_not_say_it_is_one_is_refused(self):
        d = tmpdir(self)                                            # empty: no mark, no stand-ins
        for name, args in (("smartspot-ready", ()), ("smartspot-helper", ("setup-show",)), ("smartspot-provision", ())):
            with self.subTest(program=name):
                r = self.run_program(name, d, *args)
                self.assertEqual(r.returncode, 1)
                self.assertIn("not a directory made for the tests", r.stderr)
        self.assertEqual(os.listdir(d), [], "something was written into a directory that was refused")
        for bad in ("relative", "/", "/usr"):
            r = self.run_program("smartspot-ready", bad)
            self.assertEqual(r.returncode, 1)
            self.assertIn("not a directory made for the tests", r.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root never looks at SMARTSPOT_SETUP_TEST_ROOT")
    def test_a_marked_directory_is_accepted(self):
        d = tmpdir(self)
        make_root(d)
        r = self.run_program("smartspot-ready", d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no callsign yet", r.stderr)


class Sandbox(unittest.TestCase):
    def fake(self, container, nets):
        d = tmpdir(self)
        os.makedirs(d + "/run")
        os.makedirs(d + "/sys/class/net")
        if container:
            open(d + "/run/.containerenv", "w", encoding="ascii").close()
        for n in nets:
            os.mkdir(d + "/sys/class/net/" + n)
        return sandbox(d)

    def test_only_a_container_without_a_network_is_one(self):
        self.assertEqual(self.fake(True, ["lo"]), "")
        self.assertIn("not in a container", self.fake(False, ["lo"]))
        self.assertIn("has a network", self.fake(True, ["lo", "eth0"]))
        self.assertIn("has a network", self.fake(True, ["lo", "tap0"]))
        self.assertIn("has a network", self.fake(True, []))

    def test_the_stand_in_can_be_executed(self):
        self.assertTrue(os.access(FAKE, os.X_OK), "image/tests/fakes/fakebin has lost its executable bit")
        self.assertEqual(os.stat(FAKE).st_mode & 0o111, 0o111)
        with open(FAKE, encoding="utf-8") as f:
            self.assertEqual(f.readline(), "#!/usr/bin/python3 -I\n")

    def test_the_tests_that_start_programs_are_skipped_outside_of_it(self):
        """Looked at, not run: whether they would be skipped here."""
        why = sandbox()
        found = 0
        for name in PROGRAM_TESTS:
            if not os.path.exists(os.path.join(HERE, name + ".py")):
                continue
            module = __import__(name)
            cases = [c for c in vars(module).values()
                     if isinstance(c, type) and issubclass(c, unittest.TestCase) and c.__module__ == name]
            self.assertTrue(cases, name)
            for case in cases:
                found += 1
                skipped = getattr(case, "__unittest_skip__", False)
                if why:
                    self.assertTrue(skipped, "%s.%s would start programs here (%s)" % (name, case.__name__, why))
                elif os.geteuid() != 0 and name == "test_cli":
                    self.assertFalse(skipped, "%s.%s is skipped in the sandbox" % (name, case.__name__))
        self.assertGreaterEqual(found, 1)

    def test_the_one_suite_that_can_be_run_on_a_unit_is_run_there_on_purpose(self):
        """test_hdmi.py is about a screen and a keyboard at the unit, and can be run on the unit itself:
        SMARTSPOT_HDMI_BENCH=fixtures-only, said by whoever runs it there, for that one file. Nothing sets it, no other
        test file has such a way out, without it that suite is held to the sandbox like every other, and with it every
        connection that is not to one of its own stand-ins is refused before it is made."""
        with open(os.path.join(HERE, "run"), encoding="utf-8") as f:
            self.assertNotIn("SMARTSPOT_HDMI_BENCH", f.read(), "image/tests/run never runs it outside of the container")
        for name in sorted(os.listdir(HERE)):
            if name.endswith(".py") and name[:-3] in PROGRAM_TESTS and name != "test_hdmi.py":
                with open(os.path.join(HERE, name), encoding="utf-8") as f:
                    self.assertIsNone(re.search(r"os\.environ\S*\s*\(?[^\n]*\b(skip|sandbox|BENCH)", f.read()), "%s asks the environment where it may run" % name)
        import test_hdmi                                            # pylint: disable=import-outside-toplevel
        old = os.environ.pop(test_hdmi.BENCH, None)
        try:
            self.assertEqual(bool(test_hdmi.where()), bool(sandbox()), "without the word, it is the sandbox or nothing")
            for word in ("", "1", "yes", "fixtures", "FIXTURES-ONLY"):
                os.environ[test_hdmi.BENCH] = word
                self.assertEqual(bool(test_hdmi.where()), bool(sandbox()), word)
            os.environ[test_hdmi.BENCH] = "fixtures-only"
            self.assertEqual(test_hdmi.where(), "")
        finally:
            os.environ.pop(test_hdmi.BENCH, None)
            if old is not None:
                os.environ[test_hdmi.BENCH] = old
        import socket as sockets                                    # pylint: disable=import-outside-toplevel
        wire, real = test_hdmi.Tripwire, sockets.socket.connect
        wire.install()
        try:
            for family, address in ((sockets.AF_INET, ("127.0.0.1", 9999)), (sockets.AF_INET, ("127.0.0.1", 80)), (sockets.AF_INET, ("192.0.2.1", 9999)),
                                    (sockets.AF_UNIX, "/run/smartspot-setup/control.sock"), (sockets.AF_UNIX, "/run/smartspot-hdmi-access.sock")):
                s = sockets.socket(family, sockets.SOCK_STREAM)
                try:
                    with self.assertRaises(ConnectionRefusedError, msg=address):
                        s.connect(address)
                finally:
                    s.close()
            self.assertEqual(len(wire.broken), 5, "and it is written down, for the test to fail on")
        finally:
            sockets.socket.connect, wire.real = real, None
            del wire.broken[:]

    def test_every_test_file_that_starts_a_program_is_on_the_list(self):
        """A new test file that starts programs or opens sockets has to be one of PROGRAM_TESTS
        (and so be held to the sandbox), or be one of the two that only start the package's own
        read-only programs."""
        allowed = set(PROGRAM_TESTS) | {"test_harness", "test_units"}
        for name in sorted(os.listdir(HERE)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                text = f.read()
            starts = (re.search(r"^\s*(import|from)\s+(subprocess|socket|socketserver|asyncio|http\.client|urllib|multiprocessing)\b",
                                text, re.M)
                      or re.search(r"\bos\.(system|popen|fork|forkpty|exec\w*|spawn\w*|posix_spawn\w*)\s*\(", text))
            if starts:
                self.assertIn(name[:-3], allowed, "%s starts programs or opens sockets" % name)


if __name__ == "__main__":
    unittest.main()
