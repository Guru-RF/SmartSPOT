#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-audio-gate (smartspot_setup/audiogate.py): the hotspot program of an image made for one board and
one sound card starts on that board with that card, and on nothing else. On directory trees made here: the
board's device tree, the sound cards, the TI set-up's status and the daemon's configuration are files. The
program itself is run in this process (runpy), on such a tree. Nothing is started, nothing outside the
temporary directory is read."""
import contextlib
import io
import os
import runpy
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SETUP = os.path.join(os.path.dirname(HERE), "setup")
sys.path.insert(0, SETUP)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "checks"))
from smartspot_setup import audiogate  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.env import TEST_MARK, Env  # noqa: E402  pylint: disable=wrong-import-position
import payload  # noqa: E402  pylint: disable=wrong-import-position

BOARD = {"pi4": ("raspberrypi,4-model-b", "brcm,bcm2711"), "pi5": ("raspberrypi,5-model-b", "brcm,bcm2712"),
         "pi5d0": ("raspberrypi,5-model-b-d0", "brcm,bcm2712"), "pi400": ("raspberrypi,400", "brcm,bcm2711"),
         "pi3": ("raspberrypi,3-model-b", "brcm,bcm2837"),
         "cm4": ("raspberrypi,4-compute-module", "brcm,bcm2711"), "pi02": ("raspberrypi,model-zero-2-w", "brcm,bcm2837")}


class Gate(unittest.TestCase):
    target = "pi4-ti"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="smartspot-gate-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.row = payload.TARGETS[self.target]
        self.put("/" + TEST_MARK, "")
        self.put(audiogate.HARDWARE, "".join("%s=%s\n" % kv for kv in (
            ("target", self.target), ("board", self.row["board"]), ("codec", self.row["codec"]), ("card", self.row["card"]),
            ("overlay", self.row["overlay"]), ("kernel", self.row["kernel"]), ("compatible", "|".join(self.row["compatible"])))))
        self.on(self.row["board"])
        self.cards("vc4hdmi0", self.row["card"])                       # the card is card 1
        self.ti("ok", self.row["card"], "1")
        self.conf("plughw:CARD=%s   # this image's sound card, by its ALSA id (image/targets.conf)" % self.row["card"])

    def put(self, path, text):
        full = self.root + path
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)

    def on(self, board, model=None):
        self.put(audiogate.COMPATIBLE, "".join(c + "\0" for c in BOARD[board]))
        self.put(audiogate.MODEL, (model or "Raspberry Pi (%s)" % board) + "\0")

    def cards(self, *ids):
        shutil.rmtree(self.root + audiogate.ASOUND, True)
        for i, card in enumerate(ids):
            self.put("%s/card%d/id" % (audiogate.ASOUND, i), card + "\n")

    def ti(self, result, card, index, reason=""):
        if self.row["codec"] == "ti":
            self.put(audiogate.STATUS, "result=%s\ncard_id=%s\ncard_index=%s\ntarget=%s\n%s" % (
                result, card, index, self.target, "reason=%s\n" % reason if reason else ""))

    def conf(self, *devices, section="audio"):
        self.put("/etc/smartspotd/smartspotd.conf", "[node]\ncallsign = N0CALL\n[%s]\n%s" % (
            section, "".join("alsa_device = %s\n" % d for d in devices)))

    def decide(self, **kw):
        return audiogate.decide(Env(self.root), **kw)

    def starts(self, word=""):
        ok, why = self.decide()
        self.assertTrue(ok, why)
        self.assertIn(word, why)

    def refuses(self, word):
        ok, why = self.decide()
        self.assertFalse(ok, why)
        self.assertIn(word, why)

    # ---- as it should be -----------------------------------------------------------------------------

    def test_it_starts_on_its_board_with_its_card(self):
        self.starts("%s on Raspberry Pi (%s): sound card %s is card 1, opened as plughw:CARD=%s"
                    % (self.target, self.row["board"], self.row["card"], self.row["card"]))

    def test_the_card_as_hw_or_by_its_number_now(self):
        for dev in ("hw:CARD=" + self.row["card"], "plughw:1", "hw:1"):
            with self.subTest(dev):
                self.conf(dev)
                self.starts("opened as " + dev)

    def test_the_last_line_counts_and_comments_do_not(self):
        self.conf("plughw:0", "plughw:CARD=%s ; the card" % self.row["card"])
        self.starts()
        self.conf("plughw:CARD=%s" % self.row["card"], "plughw:0")
        self.refuses("alsa_device = plughw:0 does not open")

    # ---- the board ---------------------------------------------------------------------------------

    def test_another_board(self):
        for board in ("pi400", "cm4", "pi3", "pi4", "pi5", "pi02"):
            if board == self.row["board"]:
                continue
            with self.subTest(board):
                self.on(board, "Raspberry Pi " + board)
                self.refuses("this unit is Raspberry Pi %s. Write the image made for this board and sound card" % board)

    def test_a_board_that_says_nothing(self):
        os.remove(self.root + audiogate.COMPATIBLE)
        os.remove(self.root + audiogate.MODEL)
        self.refuses("this unit is a board that does not say what it is")

    # ---- what the image says it is for --------------------------------------------------------------

    def test_no_hardware_file_or_an_incomplete_one(self):
        os.remove(self.root + audiogate.HARDWARE)
        self.refuses("does not say what it was made for")
        for text in ("target=%s\n" % self.target, "target=x\nboard=pi4\ncodec=ac97\ncard=c\noverlay=o\ncompatible=c\n",
                     "target=x\nboard=pi3\ncodec=ti\ncard=c\noverlay=o\ncompatible=c\n",
                     "target=x\nboard=pi4\ncodec=ti\ncard=a b\noverlay=o\ncompatible=raspberrypi,4-model-b\n"):
            with self.subTest(text):
                self.put(audiogate.HARDWARE, text)
                self.refuses("does not say what it was made for")

    # ---- the sound card ---------------------------------------------------------------------------

    def test_no_card(self):
        self.cards("vc4hdmi0", "vc4hdmi1")
        self.refuses("there is no sound card %s" % self.row["card"])

    def test_a_card_that_comes_up_while_it_waits(self):
        self.cards("vc4hdmi0")
        naps = []

        def sleep(seconds):
            naps.append(seconds)
            if len(naps) == 3:
                self.cards("vc4hdmi0", self.row["card"])

        ok, why = self.decide(wait=15, sleep=sleep)
        self.assertTrue(ok, why)
        self.assertEqual(naps, [0.5, 0.5, 0.5])

    def test_it_waits_no_longer_than_it_was_told(self):
        self.cards("vc4hdmi0")
        naps = []
        ok, why = self.decide(wait=2, sleep=naps.append)
        self.assertFalse(ok)
        self.assertEqual(len(naps), 4)

    def test_a_device_that_does_not_open_the_card_or_gives_no_controls(self):
        for dev in ("plughw:0", "default", "plughw:CARD=%s,DEV=0" % self.row["card"], "plughw:1,0", "hw:CARD=vc4hdmi0",
                    "plughw:CARD=%sx" % self.row["card"]):
            with self.subTest(dev):
                self.conf(dev)
                self.refuses("alsa_device = %s does not open the sound card %s (card 1)" % (dev, self.row["card"]))

    def test_no_device_is_plughw_0(self):
        self.conf()
        self.refuses("alsa_device = plughw:0")
        self.cards(self.row["card"])
        self.ti("ok", self.row["card"], "0")
        self.starts("opened as plughw:0")

    def test_a_device_in_another_section_does_not_count(self):
        self.conf("plughw:CARD=" + self.row["card"], section="control")
        self.refuses("alsa_device = plughw:0")

    # ---- the program ------------------------------------------------------------------------------

    def run_gate(self):
        out, err = io.StringIO(), io.StringIO()
        env = dict(os.environ)
        os.environ["SMARTSPOT_SETUP_TEST_ROOT"] = self.root
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
                runpy.run_path(os.path.join(SETUP, "bin", "smartspot-audio-gate"), run_name="__main__")
        finally:
            os.environ.clear()
            os.environ.update(env)
        return e.exception.code, out.getvalue(), err.getvalue()

    @unittest.skipIf(os.geteuid() == 0, "root never takes a test directory")
    def test_the_program_says_why_once(self):
        self.assertEqual(self.run_gate(), (0, "smartspot-audio-gate: %s on Raspberry Pi (%s): sound card %s is card 1, opened as "
                                           "plughw:CARD=%s\n" % (self.target, self.row["board"], self.row["card"], self.row["card"]), ""))
        self.cards("vc4hdmi0")
        code, out, err = self.run_gate()
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err.count("\n"), 1)
        self.assertTrue(err.startswith("smartspot-audio-gate: the hotspot program is not started: there is no sound card"), err)


class TiGate(Gate):
    def test_the_ti_set_up_has_not_run(self):
        os.remove(self.root + audiogate.STATUS)
        self.refuses("the TI set-up has not run in this boot")

    def test_the_ti_set_up_failed(self):
        self.ti("failed", self.row["card"], "1", reason="capture gave 0 bytes")
        self.refuses("the TI set-up of this boot did not pass: capture gave 0 bytes")
        self.ti("failed", self.row["card"], "1")
        self.refuses("did not pass: it says nothing")

    def test_the_ti_set_up_was_on_another_card(self):
        for card, index in (("vc4hdmi0", "1"), (self.row["card"], "0")):
            with self.subTest(card=card, index=index):
                self.ti("ok", card, index)
                self.refuses("the TI set-up was done on another card")


class Pi5TiGate(TiGate):
    target = "pi5-ti"

    def test_the_d0_board(self):
        self.on("pi5d0", "Raspberry Pi 5 d0")
        self.starts("on Raspberry Pi 5 d0")


class Pi4WmGate(Gate):
    target = "pi4-wm8960"

    def test_no_ti_status_is_needed(self):
        self.assertFalse(os.path.exists(self.root + audiogate.STATUS))
        self.starts()


class Pi5WmGate(Pi4WmGate):
    target = "pi5-wm8960"


class Zero2wWmGate(Pi4WmGate):
    target = "zero2w-wm8960"


del Gate                    # only its five kinds are run


if __name__ == "__main__":
    unittest.main(verbosity=1)
