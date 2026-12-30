# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulate successive boots without a printer, radio or system manager."""
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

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
BUILD = {"SMARTSPOT_TARGET": "pi4-ti", "SMARTSPOT_VOCODER": "mbelib-neo", "SMARTSPOT_BENCH_PRINT": "1"}


ARM = "bench parrot levels 47 6 57 7"


class Bench(unittest.TestCase):
    def test_gate(self):
        env = Mock()
        for show in (WIFI, LAN.replace("on\nIP4", "off\nIP4"), LAN.replace("172.16", "169.254")):
            env.run.return_value = (0, show, "")
            self.assertIsNone(bench.ethernet(env))
        env.run.return_value = (0, WIFI + "\n" + LAN, "")
        self.assertEqual(bench.ethernet(env), "end0")

    def test_release(self):
        # Exercise the guard in isolation, keeping SMARTSPOT_RELEASE unset.
        result = subprocess.run(["bash", "-c", 'source "$0" --plan >/dev/null; RELEASE=1; check_settings',
                                 HERE.parent / "build.sh"], capture_output=True, text=True,
                                env={**BUILD, "SMARTSPOT_PICO": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refuses SMARTSPOT_BENCH_PRINT", result.stderr)

    def test_pico_required(self):
        result = subprocess.run([HERE.parent / "build.sh", "--plan"], capture_output=True, text=True,
                                env=BUILD)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SMARTSPOT_PICO=1", result.stderr)
        result = subprocess.run([HERE.parent / "build.sh", "--plan"], capture_output=True, text=True,
                                env={**BUILD, "SMARTSPOT_PICO": "1"}, check=True)
        self.assertIn("pico=1", result.stdout)
        self.assertIn("bench-brother-pcm", result.stdout)

    def test_local_suffix(self):
        env = Mock()
        env.run.return_value = (0, LAN, "")
        with patch.object(bench.nodeconf, "ready", return_value=False), patch.object(bench.store, "read_text", return_value=ACCESS):
            for name in ("smartspot-h123", "smartspot-h123.local", "smartspot-h123.local."):
                with self.subTest(name=name), patch.object(bench.unitname, "kernel", return_value=name):
                    self.assertEqual(bench.ready(env)[2], ("smartspot-h123.local", "pqrs-tuvw-xyz2"))

    def test_same_boot_same_request_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = Path(tmp) / "auth"
            auth.write_text(secrets.token_hex())
            ids = []
            with (patch.object(bench, "TOKEN", auth),
                  patch.object(bench.subprocess, "run", return_value=Mock(stdout=b'{"status":"printed"}')) as run):
                first = bench.store.new_uuid()
                for boot_id in (first, first, bench.store.new_uuid()):
                    self.assertTrue(bench.print_labels("end0", ("Wi-Fi", "name", "pass"), ("host.local", "code"), boot_id))
                    ids.append([json.loads(c.kwargs["input"])["request_id"] for c in run.call_args_list])
                    run.reset_mock()
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(len(set(ids[0] + ids[2])), 4)

    def test_service_runs_every_boot(self):
        service = (HERE / "smartspot-bench-print.service").read_text()
        self.assertNotIn("ConditionFirstBoot", service)
        self.assertIn("WantedBy=multi-user.target", service)
        private = (HERE / "radio.conf").read_text()
        self.assertIn("Conflicts=smartspotd.service", private)
        self.assertIn("PrivateNetwork=yes", private)
        self.assertIn(f"BindReadOnlyPaths={bench.CONFIG}:/etc/smartspotd/smartspotd.conf", private)
        self.assertIn(f"ExecStart={bench.LIB}/radio -c /etc/smartspotd/smartspotd.conf", private)
        self.assertNotIn("RuntimeMaxSec", private)

    def test_wait_for_replay_even_when_armed(self):
        # The daemon writes the profile and checks it once inside the arm
        # command. No separate query of setup or of the Radio page is needed.
        for failure in (bench.Refused("unavailable"), TimeoutError()):
            with (self.subTest(failure=failure), patch.object(bench.nodeconf, "ready", return_value=False),
                  patch.object(bench.radio, "first_due", return_value=True),
                  patch.object(bench.radio, "get", side_effect=failure) as get,
                  patch.object(bench.radio, "_tell", side_effect=[{"armed": True}, {"armed": True, "replayed": True}]) as tell):
                env = Mock()
                self.assertFalse(bench.replay_complete(env))
                self.assertTrue(bench.replay_complete(env))
                get.assert_not_called()
                self.assertEqual(tell.call_args_list, [call(env, ARM)] * 2)

    def test_later_boot(self):
        for callsign in ("N0CALL", "", "n0call", "ON0TST", "ON6URE"):
            with self.subTest(callsign=callsign), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                env = Mock(node_conf=root / "real")
                env.p.return_value = root / "first"
                stored = f"[node]\ncallsign = {callsign}  # stored\n[audio]\nti_input = 23\n[echolink]\ncallsign = OTHER\n"
                env.node_conf.write_text(stored)
                paths = {k: root / k for k in ("PROVISIONED", "TOKEN", "BOOT_ID", "CONFIG")}
                paths["PROVISIONED"].write_text("first\n")
                paths["TOKEN"].touch()
                with (patch.multiple(bench, Env=lambda: env, **paths),
                      patch.object(bench.subprocess, "run") as run,
                      patch.object(bench.radio, "_tell") as tell,
                      patch.object(bench.time, "sleep") as sleep):
                    for boot in ("second", "third"):
                        paths["BOOT_ID"].write_text(boot)
                        run.reset_mock()
                        tell.reset_mock()
                        tell.side_effect = [bench.Refused("starting"), bench.Refused("busy"), {"armed": False},
                                            {"armed": True}, {"armed": True, "replayed": True}]
                        sleep.side_effect = [None] * 200 + [InterruptedError]
                        if callsign.upper() in ("", "N0CALL"):
                            with self.assertRaises(InterruptedError):
                                bench.main()
                            run.assert_called_once_with(["systemctl", "start", "smartspot-bench-radio.service"], check=True)
                            self.assertEqual(tell.call_args_list, [call(env, ARM)] * 5)
                            text = paths["CONFIG"].read_text()
                            for section, key, value in (("node", "callsign", "ON6URE"), ("subaudio", "enable", "false"),
                                                        ("reflector", "state_dir", "/run/smartspotd/pki"),
                                                        ("audio", "announce_mode", "cw"), ("ctcss", "announce", "on"),
                                                        ("dtmf", "enabled", "false"), ("audio", "voice_gate", "off"),
                                                        ("log", "level", "info")):
                                self.assertEqual(bench.nodeconf.get_key(text, section, key), value)
                        else:
                            bench.main()
                            run.assert_not_called()
                            tell.assert_not_called()
                            self.assertFalse(paths["CONFIG"].exists())
                        self.assertEqual(env.node_conf.read_text(), stored)
                        self.assertTrue(paths["TOKEN"].is_file())
                        self.assertEqual(paths["PROVISIONED"].read_text(), "first\n")
                        env.run.assert_not_called()
                        env.systemctl.assert_not_called()

    def test_new_stored_callsign_stops_only_bench_radio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = Mock(node_conf=root / "real")
            env.node_conf.write_text("[node]\ncallsign = N0CALL\n")
            env.p.return_value = root / "first"
            marker, boot = root / "provisioned", root / "boot"
            marker.write_text("first")
            boot.write_text("later")

            def save(_seconds):
                env.node_conf.write_text("[node]\ncallsign = ON6URE\n")

            with (patch.multiple(bench, Env=lambda: env, BOOT_ID=boot, PROVISIONED=marker, CONFIG=root / "config"),
                  patch.object(bench.subprocess, "run") as run,
                  patch.object(bench.radio, "_tell", return_value={"armed": True}) as tell,
                  patch.object(bench.time, "sleep", save)):
                bench.main()
                bench.main()
                self.assertEqual(tell.call_args_list, [call(env, ARM)])
                self.assertEqual(run.call_args_list, [call(["systemctl", op, bench.RADIO], check=True) for op in ("start", "stop")])
                env.systemctl.assert_not_called()

    def test_first_boot(self):
        for replies in (("printed", "printed"), ("printed", "timeout"), ("printed", "failed"),
                        ("failed", "printed"), ("http-error", "malformed"), ("queued", "printed"),
                        ("printed", "expired"), ("cancelled", "printed"), ("timeout", "printed"),
                        ("printed", "malformed"), ("http-error", "printed")):
            with self.subTest(replies=replies), tempfile.TemporaryDirectory() as tmp:
                self.run_card(Path(tmp), replies)

    def run_card(self, root, replies):
        env = Mock(node_conf=root / "stock")
        env.node_conf.write_text("[node]\ncallsign = N0CALL\n")
        env.run.side_effect = [(0, WIFI, ""), (0, LAN, ""), (0, LAN, "")]
        env.p.return_value = root / "hostname"
        (root / "hostname").write_text("smartspot-h123\n")
        access = root / "SMARTSPOT-ACCESS.txt"
        access.write_text(ACCESS.split("Setup code")[0])
        paths = {k: root / k for k in ("LIB", "PROVISIONED", "BOOT_ID", "CONFIG")}
        paths["LIB"].mkdir()
        paths["TOKEN"] = paths["LIB"] / ".rf-guru-print-token"
        secret = secrets.token_hex()
        paths["TOKEN"].write_text(secret + "\n")
        paths["BOOT_ID"].write_text(bench.store.new_uuid() + "\n")
        installed = [paths["TOKEN"], paths["LIB"] / "radio", paths["LIB"] / "bench.py"]
        for path in installed[1:]:
            path.touch()
        actions = []
        ids = set()
        labels = ["Wi-Fi\nSmartSPOT-Setup-1234\nabcd-efgh-jkmn", "smartspot-h123.local\npqrs-tuvw-xyz2"]

        marker = root / "radio-levels-new"
        marker.touch()

        def sleep(seconds):
            if "start" in actions:
                self.assertEqual(seconds, 2)
                raise InterruptedError
            self.assertEqual(seconds, 2)
            actions.append(seconds)
            if len(actions) == 2:
                access.write_text(ACCESS)

        def run(args, **kw):
            self.assertEqual(paths["PROVISIONED"].read_text(), paths["BOOT_ID"].read_text())
            self.assertIn("sync", actions)
            if args[0] == "systemctl":
                self.assertEqual(args, ["systemctl", "start", bench.RADIO])
                env.p.return_value = marker
                actions.append("start")
                return
            self.assertEqual(args[0:2], ["curl", "-q"])
            self.assertEqual(args[args.index("--interface") + 1], "if!end0")
            self.assertEqual(args[args.index("--data-binary") + 1], "@-")
            self.assertEqual(args[-1], "https://rf-guru-labels-cli-607123754720.europe-west1.run.app/v1/print/text")
            self.assertIn("Content-Type: application/json", args)
            self.assertEqual(args[args.index("--noproxy") + 1], "*")
            self.assertNotIn("--retry", args)
            self.assertNotIn("--location", args)
            self.assertNotIn("--insecure", args)
            self.assertEqual(kw["stderr"], subprocess.DEVNULL)
            self.assertEqual(kw["stdout"], subprocess.PIPE)
            for value in (secret, *labels[0].splitlines(), *labels[1].splitlines()):
                self.assertNotIn(value, str(args))
            fd, = kw["pass_fds"]
            header = Path(f"/proc/self/fd/{fd}")
            self.assertEqual(args[args.index("--header") + 1], "@" + str(header))
            self.assertEqual(header.read_text(), f"Authorization: Bearer {secret}\n")
            self.assertNotIn(secret.encode(), kw["input"])
            index = actions.count("print")
            body = json.loads(kw["input"])
            request_id = body.pop("request_id")
            self.assertRegex(request_id, r"^[A-Za-z0-9-]{8,64}$")
            self.assertNotIn(request_id, ids)
            ids.add(request_id)
            self.assertEqual(body, {"text": labels[index], "printer": "brother-bleukenweg-large",
                                    "copies": 1, "wait": True})
            self.assertIs(body["wait"], True)
            actions.append("print")
            reply = replies[index]
            if reply == "timeout":
                raise subprocess.TimeoutExpired("curl", 40)
            if reply == "http-error":
                raise subprocess.CalledProcessError(22, "curl")
            if reply == "malformed":
                return Mock(stdout=b"?")
            return Mock(stdout=json.dumps({"status": reply}).encode())

        def tell(_env, line):
            self.assertTrue(marker.exists())
            actions.append(line)
            return {"armed": True, "replayed": True}

        with (patch.multiple(bench, BOOT=root, Env=lambda: env, **paths),
              patch.object(bench.subprocess, "run", run), patch.object(bench.os, "sync", lambda: actions.append("sync")),
              patch.object(bench.radio, "_tell", tell), patch.object(bench.time, "sleep", sleep)):
            with self.assertRaises(InterruptedError):
                bench.main()
            bench.main()   # Restarting in the provisioning boot stays silent.
        self.assertEqual(actions, [2, 2, "sync", "print", "print", "start", ARM])
        env.systemctl.assert_not_called()
        self.assertTrue(paths["CONFIG"].exists())
        self.assertTrue(all(path.is_file() for path in installed))
        self.assertEqual(env.node_conf.read_text(), "[node]\ncallsign = N0CALL\n")
        note = root / "SMARTSPOT-PRINT-ERROR.txt"
        self.assertEqual(note.exists(), replies != ("printed", "printed"))
        if note.exists():
            self.assertEqual(len(note.read_text().splitlines()), 1)
            for value in (secret, *labels[0].splitlines(), *labels[1].splitlines()):
                self.assertNotIn(value, note.read_text())


if __name__ == "__main__":
    unittest.main()
