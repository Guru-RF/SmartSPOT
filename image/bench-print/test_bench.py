# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the one-shot on a temporary filesystem with no printer, radio or system manager."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "setup"))
import bench

WIFI = """GENERAL.DEVICE:wlan0
GENERAL.TYPE:wifi
GENERAL.STATE:100 (connected)
IP4.ADDRESS[1]:192.168.4.1/24
"""
LAN = """GENERAL.DEVICE:end0
GENERAL.TYPE:ethernet
GENERAL.STATE:100 (connected)
WIRED-PROPERTIES.CARRIER:on
IP4.ADDRESS[1]:172.16.31.22/24
"""
ACCESS = """    Wi-Fi network : SmartSPOT-Setup-1234
    Passphrase    : abcd-efgh-jkmn
    Setup code    : pqrs-tuvw-xyz2
"""


class Bench(unittest.TestCase):
    def test_gate(self):
        env = Mock()
        for show in (WIFI, LAN.replace("on\nIP4", "off\nIP4"), LAN.replace("172.16", "169.254")):
            env.run.return_value = (0, show, "")
            self.assertIsNone(bench.ethernet(env))
        env.run.return_value = (0, WIFI + "\n" + LAN, "")
        self.assertEqual(bench.ethernet(env), ("end0", "172.16.31.22"))

    def test_release(self):
        result = subprocess.run([HERE.parent / "build.sh", "--plan"], capture_output=True, text=True,
                                env={"SMARTSPOT_RELEASE": "1", "SMARTSPOT_TARGET": "pi4-ti",
                                     "SMARTSPOT_VOCODER": "mbelib-neo", "SMARTSPOT_BENCH_PRINT": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refuses SMARTSPOT_BENCH_PRINT", result.stderr)

    def test_first_boot(self):
        for result in ("ok", "timeout", "refused"):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as tmp:
                self.run_card(Path(tmp), result)

    def run_card(self, root, result):
        env = Mock(node_conf=str(root / "stock"))
        env.run.side_effect = [(0, WIFI, ""), (0, LAN, "")]
        Path(env.node_conf).write_text("[node]\ncallsign = N0CALL\n")
        (root / "SMARTSPOT-ACCESS.txt").write_text(ACCESS)
        paths = {k: root / k for k in ("LIB", "UNIT", "WANTS", "DROPIN", "CONFIG")}
        paths["LIB"].mkdir()
        for path in (paths["UNIT"], paths["WANTS"], paths["LIB"] / "radio", paths["LIB"] / "bench.py"):
            path.touch()
        actions = []

        def run(args, **kw):
            if args[0] == "curl":
                self.assertFalse(paths["WANTS"].exists())
                actions.append("print")
                self.assertIn("if!end0", args)
                self.assertNotIn("abcd-efgh", str(args))
                data = kw["input"]
                for word in ("SmartSPOT-Setup-1234", "abcd-efgh-jkmn", "pqrs-tuvw-xyz2", "172.16.31.22"):
                    self.assertIn(word.encode().hex().encode(), data)
                self.assertEqual(data.count(b"showpage"), 1)
                self.assertIn(b"iso_a4_210x297mm", data)
                if result == "timeout":
                    raise subprocess.TimeoutExpired("curl", 25)
                code = 0 if result == "ok" else 0x0400
                return Mock(stdout=bench.struct.pack(">HHIB", 257, code, 1, 3))
            if "start" in args:
                self.assertIn("ON6URE", paths["CONFIG"].read_text())
                self.assertIn("PrivateNetwork=yes", paths["DROPIN"].read_text())
            if "poweroff" in args:
                self.assertFalse(any(p.exists() for p in paths.values()))
                actions.append("poweroff")

        def tell(env, cmd):
            actions.append(cmd)
            return {"quiet": True, "armed": cmd == "parrot on"}

        with (patch.multiple(bench, BOOT=root, Env=lambda: env, **paths),
              patch.object(bench.subprocess, "run", run), patch.object(bench.os, "sync"),
              patch.object(bench.radio, "_tell", tell), patch.object(bench.time, "sleep", actions.append)):
            bench.main()
        failure = [] if result == "ok" else ["bench printer", "get"]
        self.assertEqual(actions, [2, "print", "get", *failure, "parrot on", "bench parrot", "get",
                                   60, "parrot off", "poweroff"])
        self.assertIn("N0CALL", Path(env.node_conf).read_text())
        note = root / "SMARTSPOT-PRINT-ERROR.txt"
        self.assertEqual(note.exists(), result != "ok")
        if note.exists():
            self.assertEqual(len(note.read_text().splitlines()), 1)
            self.assertNotIn("abcd", note.read_text())


if __name__ == "__main__":
    unittest.main()
