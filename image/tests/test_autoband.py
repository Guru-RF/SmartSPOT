#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The channel of a new card: none on an image for the TI codec (revision 6, where the board says its band and the
hotspot program takes that band's channel), 434.9250 MHz on every other one. What the program makes of it at a start:
tests/radio/test_band.c and the class AutoBand of tests/apply/test_rig.py."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(SRC, "image", "setup"), os.path.join(SRC, "image", "checks")]
from factoryconf import factory, targets                               # noqa: E402  pylint: disable=wrong-import-position
import payload                                                         # noqa: E402  pylint: disable=wrong-import-position


class NewCard(unittest.TestCase):
    def of(self, target):
        with tempfile.TemporaryDirectory() as d:
            text = factory(target, d, "139" if targets()[target][0] == "ti" else "")
        return text, {k: payload.conf_all(text, "radio.main", k) for k in ("freq_rx", "freq_tx", "band")}

    def test_a_ti_image_leaves_the_channel_to_the_board(self):
        self.assertEqual({t for t, (codec, _) in targets().items() if codec == "ti"}, {"pi4-ti", "pi5-ti"})
        for target in ("pi4-ti", "pi5-ti"):
            with self.subTest(target):
                text, radio = self.of(target)
                self.assertEqual(radio, {"freq_rx": [], "freq_tx": [], "band": ["auto"]})
                self.assertEqual(text.count("\n#freq_rx "), 1, "how to write one's own is still there")
                self.assertEqual(text.count("\n#freq_tx "), 1)

    def test_an_image_for_the_older_boards_has_the_uhf_channel(self):
        for target in ("pi4-wm8960", "pi5-wm8960", "zero2w-wm8960", "legacy"):
            with self.subTest(target):
                self.assertEqual(self.of(target)[1], {"freq_rx": ["434.9250"], "freq_tx": ["434.9250"], "band": ["auto"]})

    def test_the_voice_changes_nothing_of_the_radio(self):
        """A TEST image with the voice (SMARTSPOT_VOICE=kristin): the same new card, but speaking with Piper; no channel of its own."""
        with tempfile.TemporaryDirectory() as d:
            text = factory("pi4-ti", d, "139", payload.TTS_KRISTIN)
        self.assertEqual(payload.conf_all(text, "audio", "tts_cmd"), [payload.TTS_KRISTIN])
        self.assertEqual(payload.conf_all(text, "audio", "announce_mode"), ["voice"])
        self.assertEqual(payload.conf_all(text, "audio", "ti_output_max"), ["139"])
        plain = self.of("pi4-ti")[0]
        self.assertEqual(payload.conf_all(plain, "audio", "tts_cmd"), [""])
        self.assertEqual([x for x in text.splitlines() if x not in plain.splitlines()],
                         [x for x in text.splitlines() if x.startswith("tts_cmd")])
        self.assertEqual({k: payload.conf_all(text, "radio.main", k) for k in ("freq_rx", "freq_tx", "band")},
                         {"freq_rx": [], "freq_tx": [], "band": ["auto"]})

    def test_pico2wave_changes_nothing_at_all(self):
        """An image with pico2wave (SMARTSPOT_PICO=1, as every image of a release): the configuration of the plain one, [audio] tts_cmd empty and spoken."""
        with tempfile.TemporaryDirectory() as d:
            text = factory("pi4-ti", d, "139", "", "1")
        with tempfile.TemporaryDirectory() as d:
            plain = factory("pi4-ti", d, "139")
        self.assertEqual(text, plain)
        self.assertEqual(payload.conf_all(text, "audio", "tts_cmd"), [""])
        self.assertEqual(payload.conf_all(text, "audio", "announce_mode"), ["voice"])
        self.assertEqual({k: payload.conf_all(text, "radio.main", k) for k in ("freq_rx", "freq_tx", "band")},
                         {"freq_rx": [], "freq_tx": [], "band": ["auto"]})

    def test_nothing_else_of_the_radio_is_another(self):
        """Between the images nothing in [radio.main] or [gpio] differs but the two lines."""
        def lines(target):
            text = self.of(target)[0]
            return [x for x in text[text.index("[gpio]"):text.index("[dtmf]")].splitlines() if x.strip() and not x.startswith("#")]
        ti, wm = lines("pi4-ti"), lines("pi4-wm8960")
        self.assertEqual([x for x in wm if x not in ti], [x for x in wm if x.startswith("freq_")])
        self.assertEqual([x for x in ti if x not in wm], [])


if __name__ == "__main__":
    unittest.main()
