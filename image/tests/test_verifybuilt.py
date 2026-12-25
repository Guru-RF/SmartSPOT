#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""image/release/verify-built: image/verify for an image of the release matrix with exactly what its manifest says
it was built as, and nothing for a manifest that does not say it, says it twice, or is another image's. Runs the
script in a copy of image/ whose verify is a stand-in that prints what it was given; starts no container. It starts
a program, so it runs in the sandbox only (test_harness.PROGRAM_TESTS)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are
from support import sandbox                                         # noqa: E402  pylint: disable=wrong-import-position

HERE = os.path.dirname(os.path.realpath(__file__))
IMAGE = os.path.dirname(HERE)
PLUGIN = "b88f63f85210208cc99d3d8f5a14c72c95b137ab404d8328e71df9f0d3af6e13"
# the "speech:" line as image/build.sh writes it: with pico2wave (SMARTSPOT_PICO=1), with nothing, with the Piper voice
PICO = "pico2wave (libttspico-utils, Debian non-free) with its en-US data; [audio] tts_cmd empty, so"
MORSE = "pico2wave no, Piper never (no voice model)"
KRISTIN = "Piper 2023.11.14-2 with the voice en_US-kristin-medium (public domain, its model card), no pico2wave;"


def manifest(name, target="pi4-ti", plugin=PLUGIN, tomax="139", profile="public", extra="", speech=PICO):
    board, codec = target.split("-")
    return ("SmartSPOT SD card image\n\nname:            %s\nbuild:           TEST build, not a release\n"
            "target:          %s (board %s, codec %s, sound card x, overlay y under [%s], made for: z)\n"
            "profile:         %s\n"
            "speech:          %s\n"
            "vocoder:         software plugin (AMBE+2, AMBE), built in the image\n"
            "settings:        hostname=per-unit ti-output-max=%s grow=1024MB cloud-init=1 keep-source=1 xz=-6\n%s"
            "inside:\n  kernels: 6.18.65+rpt-rpi-2712\n  vocoder plugin: %s\n"
            % (name, target, board, codec, board, profile, speech, tomax, extra, plugin if plugin == "none" else plugin + "  /usr/local/lib/smartspotd/x.so"))


@unittest.skipIf(sandbox(), "it starts programs, and this is " + sandbox())
class VerifyBuilt(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="verify-built-")
        self.addCleanup(shutil.rmtree, self.d, True)
        os.makedirs(self.d + "/image/release")
        shutil.copy(IMAGE + "/release/verify-built", self.d + "/image/release/")
        shutil.copy(IMAGE + "/targets.conf", self.d + "/image/")
        with open(self.d + "/image/verify", "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "verify $*"\n')
        os.chmod(self.d + "/image/verify", 0o755)
        os.makedirs(self.d + "/out")

    def run_it(self, name, text):
        img = "%s/out/%s.img.xz" % (self.d, name)
        with open(img, "wb") as f:
            f.write(b"xz")
        with open("%s/out/%s.manifest.txt" % (self.d, name), "w", encoding="utf-8") as f:
            f.write(text)
        return subprocess.run([self.d + "/image/release/verify-built", img], capture_output=True, text=True, check=False)

    def test_a_ti_image_with_the_plugin(self):
        n = "smartspot-TEST-x-pi4-ti-ambe"
        r = self.run_it(n, manifest(n))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "verify %s/out/%s.img.xz --target pi4-ti --vocoder mbelib-neo --plugin-sha256 %s --ti-output-max 139"
                         " --voice pico" % (self.d, n, PLUGIN))

    def test_an_image_of_the_release(self):
        """As every image of the release: the plugin, and pico2wave."""
        n = "smartspot-1.0.0-pi5-wm8960-ambe"
        r = self.run_it(n, manifest(n, target="pi5-wm8960", tomax="default").replace("TEST build, not a release", "release 1.0.0 (x)"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "verify %s/out/%s.img.xz --target pi5-wm8960 --vocoder mbelib-neo --plugin-sha256 %s --voice pico"
                         % (self.d, n, PLUGIN))

    def test_a_test_build_that_speaks_with_nothing(self):
        n = "smartspot-TEST-x-pi4-ti-ambe"
        r = self.run_it(n, manifest(n, speech=MORSE))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "verify %s/out/%s.img.xz --target pi4-ti --vocoder mbelib-neo --plugin-sha256 %s --ti-output-max 139"
                         % (self.d, n, PLUGIN))

    def test_no_release_image_without_pico2wave(self):
        """Every image of the release speaks with pico2wave: a release image whose manifest says it does not is not verified at all."""
        n = "smartspot-1.0.0-pi4-ti-ambe"
        r = self.run_it(n, manifest(n, speech=MORSE))
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertIn("a release image without pico2wave", r.stderr)

    def test_a_wm8960_test_build_without_it(self):
        """A test build without the plugin, made when asked for, is still verified as what it is."""
        n = "smartspot-TEST-x-pi5-wm8960-nocodec"
        r = self.run_it(n, manifest(n, target="pi5-wm8960", plugin="none", tomax="default", speech=MORSE))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "verify %s/out/%s.img.xz --target pi5-wm8960 --vocoder none" % (self.d, n))

    def test_no_release_image_without_the_plugin(self):
        """Every image of the release has the plugin: a release image whose manifest says none is not verified at all."""
        for n, target in (("smartspot-1.0.0-pi5-wm8960-nocodec", "pi5-wm8960"), ("smartspot-1.0.0-pi4-ti-ambe", "pi4-ti")):
            with self.subTest(name=n):
                r = self.run_it(n, manifest(n, target=target, plugin="none", tomax="default"))
                self.assertEqual((r.returncode, r.stdout), (2, ""))
                self.assertIn("a release image without the vocoder plugin", r.stderr)

    def test_what_it_does_not_take(self):
        n = "smartspot-TEST-x-pi4-ti-ambe"
        for why, text in (
                ("another image's manifest", manifest("smartspot-TEST-x-pi5-ti-ambe")),
                ("not a public image", manifest(n, profile="dev")),
                ("a target that is not in targets.conf", manifest(n, target="pi3-ti")),
                ("the target twice", manifest(n, extra="target:          pi5-ti (board pi5)\n")),
                ("no plugin line", manifest(n).replace("  vocoder plugin: ", "  plugin: ")),
                ("a plugin digest that is not one", manifest(n, plugin="b88f63f8")),
                ("no output ceiling", manifest(n).replace(" ti-output-max=139", "")),
                ("an image with the Piper voice", manifest(n, speech=KRISTIN)),
                ("no speech line", manifest(n).replace("speech:          ", "spoken:          ")),
                ("the speech line twice", manifest(n, extra="speech:          %s\n" % MORSE))):
            r = self.run_it(n, text)
            self.assertEqual((r.returncode, r.stdout), (2, ""), why)
            self.assertIn("verify-built:", r.stderr, why)

    def test_no_manifest(self):
        img = self.d + "/out/smartspot-TEST-x-pi4-ti-ambe.img.xz"
        with open(img, "wb") as f:
            f.write(b"xz")
        r = subprocess.run([self.d + "/image/release/verify-built", img], capture_output=True, text=True, check=False)
        self.assertEqual((r.returncode, r.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
