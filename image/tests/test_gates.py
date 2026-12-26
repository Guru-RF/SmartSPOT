#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""image/release/gates: what .github/workflows/release.yml asks before it does anything. Starts nothing."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
IMAGE = os.path.dirname(HERE)
RELEASE = os.path.join(IMAGE, "release")
_spec = importlib.util.spec_from_loader("gates", importlib.machinery.SourceFileLoader("gates", os.path.join(RELEASE, "gates")))
gates = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gates)

TARGETS = ["pi4-ti", "pi5-ti", "pi4-wm8960", "pi5-wm8960", "zero2w-wm8960"]
C = "cleared:2027-01-02:somewhere"
CONF = """# gate state for applies what
source      %(a)s  artifact  all         the source
vocoder     %(v)s  artifact  ambe        the plugin
bare        open   artifact  nocodec     an image no release has
hw-pi4-ti   %(h)s  release   pi4-ti      the board
hw-pi5-ti   %(r)s  release   pi5-ti      the board
hw-pi4-wm   %(r)s  release   pi4-wm8960  the board
hw-pi5-wm   %(r)s  release   pi5-wm8960  the board
hw-zero2w   %(z)s  release   zero2w-wm8960  the board
decision    %(r)s  release   all         the owner
"""


def conf(a=C, v=C, h=C, r=C, z=C):
    return CONF % {"a": a, "v": v, "h": h, "r": r, "z": z}


class Gates(unittest.TestCase):
    def judge(self, stage, text, targets=None):
        return gates.judge(stage, gates.eligible.read_gates(text), TARGETS if targets is None else targets)

    def run_main(self, stage, text=None, targets=None):
        with tempfile.TemporaryDirectory() as d:
            argv = ["--for", stage]
            if text is not None:
                with open(d + "/g", "w", encoding="utf-8") as f:
                    f.write(text)
                argv += ["--gates", d + "/g"]
            if targets is not None:
                with open(d + "/t", "w", encoding="utf-8") as f:
                    f.write(targets)
                argv += ["--targets", d + "/t"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                rc = gates.main(argv)
            return rc, out.getvalue()

    def test_this_tree_is_cleared_for_the_release(self):
        """Every gate points at DECISIONS.md. Board testing follows publication; it does not stop it."""
        for stage, words in (("artifact", "upload as an artifact"), ("release", "a release")):
            with self.subTest(stage):
                rc, out = self.run_main(stage)
                self.assertEqual(rc, 0, out)
                self.assertNotIn("OPEN  gate ", out)
                self.assertIn("every gate for %s is cleared" % words, out)
        _, out = self.run_main("release")
        for name in ("source-cleared", "firmware-terms", "trademark", "source-hosting", "vocoder-distribution",
                     "hardware-pi4-ti", "hardware-pi5-ti", "hardware-pi4-wm8960", "hardware-pi5-wm8960",
                     "hardware-zero2w-wm8960", "release-decision"):
            self.assertIn("yes   gate %s " % name, out)

    def test_the_targets_are_those_of_targets_conf(self):
        with open(os.path.join(IMAGE, "targets.conf"), encoding="utf-8") as f:
            self.assertEqual(gates.read_targets(f.read()), TARGETS)

    def test_everything_cleared(self):
        result, wrong = self.judge("release", conf())
        self.assertEqual((len(result), wrong), (8, []))
        self.assertTrue(all(ok for ok, _ in result))
        self.assertEqual(self.run_main("release", conf())[0], 0)
        self.assertEqual(self.run_main("artifact", conf())[0], 0)

    def test_one_gate_open_is_enough(self):
        for kw in ({"a": "open"}, {"v": "open"}, {"h": "open"}, {"r": "open"}, {"z": "open"}):
            with self.subTest(kw):
                rc, out = self.run_main("release", conf(**kw))
                self.assertEqual(rc, 1)
                self.assertIn("OPEN  gate ", out)

    def test_a_release_gate_does_not_stop_an_artifact(self):
        self.assertEqual(self.run_main("artifact", conf(h="open", r="open", z="open"))[0], 0)
        self.assertEqual(self.run_main("artifact", conf(a="open"))[0], 1)

    def test_a_gate_for_an_image_without_the_plugin_is_not_asked(self):
        result, _ = self.judge("release", conf())
        self.assertFalse([line for _, line in result if "bare" in line])

    def test_a_file_that_cannot_be_relied_on(self):
        self.assertEqual(self.run_main("release", "")[0], 1)
        self.assertEqual(self.run_main("release", "# nothing\n")[0], 1)
        self.assertEqual(self.run_main("release", "a cleared artifact all what\n")[0], 1)
        self.assertEqual(self.run_main("release", conf(), targets="")[0], 1)
        # only the gates before an upload, all cleared: no release without a gate of its own stage
        only_artifact = "source %s artifact all the source\n" % C
        self.assertEqual(self.run_main("artifact", only_artifact)[0], 0)
        rc, out = self.run_main("release", only_artifact)
        self.assertEqual(rc, 1)
        for target in TARGETS:
            self.assertIn("no gate of the release stage stands before %s-ambe" % target, out)
        # a gate for a target that is none
        rc, out = self.run_main("release", conf() + "hw-pi3 %s release pi3-ti the board\n" % C)
        self.assertEqual(rc, 1)
        self.assertIn("no target of targets.conf", out)

    def test_wrong_use(self):
        self.assertEqual(self.run_main("sometime")[0], 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(gates.main([]), 2)
            self.assertEqual(gates.main(["--for"]), 2)


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
