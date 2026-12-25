#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""bootline.py: the words SmartSPOT adds to the kernel's command line, and
everything it leaves alone.

What is held here: every image gets vc4.force_hotplug=1 once, at the end, by one
call in customize.sh that every image passes whatever its sound card; a line
that says something on the matter already (another socket, both, none, the
other spelling) is not touched; nothing else in the line changes, not a byte and
not the order; a second run changes nothing and does not even write; what the
first start of Raspberry Pi OS does to the line afterwards leaves the word
where it is; a line this program cannot be sure of is refused and stays as it
was; no mode is ever set; and the program starts nothing (no restart, no power).

And for the logo of the start (splash, nosplash): the four words are added once,
each only when it is not there, at the end; the word for HDMI, the root
partition's words, a console and a mode somebody set stay byte for byte; a line
that is set for another kind of start is refused; and the way back takes those
four out and nothing else, so that a line is as it was.

It starts nothing itself either: the program's own functions on files in a
directory of the test. The lines of customize.sh that call it were run with a
shell when this was written, by a check that is not in this repository.
"""
import contextlib
import io
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
IMAGE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(IMAGE, "setup"))

from smartspot_setup import bootline                                # noqa: E402  pylint: disable=wrong-import-position

DISK = "0b2f08c5"
# cmdline.txt of the pinned base image once customize.sh has taken the serial console out (build.sh: root=PARTUUID=<disk>-02, resize)
BASE = "console=tty1 root=PARTUUID=%s-02 rootfstype=ext4 fsck.repair=yes rootwait resize" % DISK
STOCK = "console=serial0,115200 " + BASE
# ... and of a unit that has started: as the bench unit said it was started (/proc/cmdline), the identifier made up
UNIT = "console=tty1 root=PARTUUID=5e1d9a07-02 rootfstype=ext4 fsck.repair=yes rootwait"
WORD = "vc4.force_hotplug=1"


def first_start(line, disk="5e1d9a07"):
    """What the first start of Raspberry Pi OS does to the line: the expressions of its own scripts, word for word
    (initramfs-tools/scripts/local-bottom/set_partuuid and imager_fixup, raspi-config's init_resize.sh), as they are
    on the bench unit (raspberrypi-sys-mods, raspi-config of Debian 13)."""
    line = line.replace(DISK, disk, 1)                              # sed -i "s/$OLD_DISKID/$DISKID/"
    line = line.replace(" resize", "")                              # sed -i 's| resize||g'
    line = re.sub(r" systemd\.[^ ]*", "", line)                     # sed -i 's| systemd\.[^ ]*||g'
    line = line.replace(" init=/usr/lib/raspi-config/init_resize.sh", "", 1)
    line = line.replace(" sdhci.debug_quirks2=4", "", 1)
    if "splash" not in line:                                        # if ! grep -q splash; then sed -i "s/ quiet//g"
        line = line.replace(" quiet", "")
    return line


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="smartspot-bootline-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "cmdline.txt")

    def put(self, text):
        with open(self.path, "w", encoding="ascii", newline="") as f:
            f.write(text)
        return os.stat(self.path)

    def get(self):
        with open(self.path, "rb") as f:
            return f.read().decode("ascii")

    def run_it(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bootline.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def names(self):
        return sorted(os.listdir(self.dir))


def at_least_once(lines, *words):
    """The number of the first line with all of these words."""
    return next(i for i, line in enumerate(lines) if all(w in line for w in words))


class TheImage(Case):
    """customize.sh: one call for the display and one for the logo, for every image."""

    def lines(self):
        with open(os.path.join(IMAGE, "customize.sh"), encoding="utf-8") as f:
            return f.read().splitlines()

    def test_every_image_passes_both_calls_whatever_its_sound_card(self):
        lines = self.lines()
        calls = [i for i, line in enumerate(lines) if "smartspot-bootline" in line and not line.lstrip().startswith("#")]
        self.assertEqual([lines[i].split(" >")[0].split(" |")[0] for i in calls],
                         ['"$LIB/bin/smartspot-bootline" hotplug "$CMDLINE"', 'info "HDMI: $("$LIB/bin/smartspot-bootline" show "$CMDLINE"',
                          '"$LIB/bin/smartspot-bootline" splash "$CMDLINE"', 'info "the start: $("$LIB/bin/smartspot-bootline" show "$CMDLINE"'])
        self.assertFalse(lines[calls[2]].startswith((" ", "\t")), "nor the logo's words")
        made = next(i for i, line in enumerate(lines) if line.startswith("update-initramfs -u -k all"))
        self.assertTrue(at_least_once(lines, "apt-get install", "plymouth=$PLYMOUTH_VERSION") < made < calls[2],
                        "the words for the logo come after there is one: with them and without it a start would be a dark screen")
        at = calls[0]
        self.assertFalse(lines[at].startswith((" ", "\t")), "not inside a condition: every image passes it")
        serial = next(i for i, line in enumerate(lines) if "console=serial0,[0-9]+" in line)
        tools = next(i for i, line in enumerate(lines) if 'image/setup/bin/* "$LIB/bin/"' in line)
        self.assertTrue(tools < serial < at, "after the program is in the image, and after the serial console was taken out")
        before = next(line for line in reversed(lines[:at]) if line.strip() and not line.lstrip().startswith("#"))
        self.assertEqual(before, 'info "serial port free for the SA818, the Pi\'s own audio off, sound overlay $T_OVERLAY on${T_BOARD:+ for [$T_BOARD] only}"',
                         "it follows a whole step of the script that every image passes: nothing is open there")
        # one script makes every image: the board with the TLV320AIC3204 differs by a setting of the program, read much earlier
        text = "\n".join(lines)
        self.assertEqual(text.count('CMDLINE=/boot/firmware/cmdline.txt'), 1)
        for other in ("build.sh", "verify"):
            with open(os.path.join(IMAGE, other), encoding="utf-8") as f:
                self.assertNotIn("force_hotplug", f.read(), "%s has no way of its own to the command line" % other)
        with open(os.path.join(IMAGE, "build.sh"), encoding="utf-8") as f:
            self.assertEqual(f.read().count("bash /opt/smartspot/image/customize.sh"), 1, "build.sh runs customize.sh, once, for whatever it builds")

    def test_the_image_gets_the_word_once_and_keeps_every_other(self):
        for name, stock in (("the base image", STOCK), ("with quiet and a first-start program", STOCK + " quiet init=/usr/lib/raspi-config/init_resize.sh")):
            with self.subTest(name):
                line = re.sub(r"^\s+", "", re.sub(r"\s*console=serial0,[0-9]+", "", stock))        # customize.sh, the line before the call
                self.put(line + "\n")
                self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
                self.assertEqual(self.get(), line + " " + WORD + "\n", "the word at the end, and nothing else is different")
                self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
                self.assertEqual(self.get(), line + " " + WORD + "\n", "a second build step changes nothing")
                self.assertEqual(self.get().split().count(WORD), 1)
                self.assertRegex(self.get(), r"root=PARTUUID=%s-02 " % DISK)
                self.assertIn(" resize ", self.get())
                self.assertNotIn("video=", self.get())
                self.assertNotIn("console=serial0", self.get())

    def test_the_first_start_leaves_the_word_where_it_is(self):
        for stock in (BASE, BASE + " quiet init=/usr/lib/raspi-config/init_resize.sh sdhci.debug_quirks2=4", BASE + " systemd.run=/boot/firstrun.sh systemd.unit=kernel-command-line.target"):
            with self.subTest(stock=stock):
                new, did, _word = bootline.hotplug(stock + "\n")
                self.assertEqual(did, "added")
                after = first_start(new)
                self.assertEqual(after, UNIT + " " + WORD + "\n")
                self.assertEqual(bootline.hotplug(after), (after, "kept", WORD), "and on a unit that has started, a run changes nothing")


class AUnit(Case):
    """By hand on a unit that was made before the image had the word."""

    def test_it_is_added_once_and_a_second_run_does_not_write(self):
        self.put(UNIT + "\n")
        rc, out, err = self.run_it("hotplug", "--dry-run", self.path)
        self.assertEqual((rc, err, self.get()), (0, "", UNIT + "\n"))
        self.assertIn("would be added", out)
        rc, out, err = self.run_it("hotplug", self.path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn(WORD + " added at the end", out)
        self.assertEqual(self.get(), UNIT + " " + WORD + "\n")
        self.assertEqual(self.names(), ["cmdline.txt"], "nothing is left beside it")
        before = os.stat(self.path)
        rc, out, err = self.run_it("hotplug", self.path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("was set before, and is left as it is", out)
        after = os.stat(self.path)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns), "the file was not written again")

    def test_what_the_line_says_already_is_left_alone(self):
        for said in ("vc4.force_hotplug=2", "vc4.force_hotplug=3", "vc4.force_hotplug=0", "vc4.force-hotplug=2", "vc4.force_hotplug=1", "vc4.force_hotplug"):
            for line in (UNIT + " " + said, said + " " + UNIT, UNIT.replace(" rootwait", " %s rootwait" % said) + " quiet"):
                with self.subTest(line=line):
                    st = self.put(line + "\n")
                    rc, out, err = self.run_it("hotplug", self.path)
                    self.assertEqual((rc, err), (0, ""))
                    self.assertIn(said + " was set before", out)
                    self.assertEqual(self.get(), line + "\n")
                    self.assertEqual(os.stat(self.path).st_ino, st.st_ino, "not even written")

    def test_nothing_else_changes_not_a_byte_and_not_the_order(self):
        for line, end in ((UNIT, "\n"), (UNIT, ""), (UNIT, "\r\n"), (UNIT + " ", "\n"), (UNIT + "\t", "\n"), ("  " + UNIT, "\n"),
                          (UNIT.replace(" ", "  "), "\n"), (UNIT + ' dyndbg="file drivers/gpu/* +p" quiet', "\n"),
                          (UNIT + " video=HDMI-A-1:1920x1080@60D", "\n"), (UNIT + " console=serial0,115200 init=/bin/sh resize", "\n"),
                          (UNIT + " vc4.force_hotplugs=1 xvc4.force_hotplug=1 vc4.force_hotplug.x=1", "\n")):
            with self.subTest(line=line, end=end):
                self.put(line + end)
                self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
                got = self.get()
                self.assertEqual(got, line + ("" if line[-1] in " \t" else " ") + WORD + end)
                self.assertEqual(bootline.split(got.rstrip("\r\n"))[:-1], bootline.split(line), "every word that was there, in its place")
                self.assertEqual(got.count("video="), line.count("video="), "no mode is set, and one that was set by hand is not taken out")

    def test_a_line_it_cannot_be_sure_of_is_refused_and_stays(self):
        cases = ((UNIT + " vc4.force_hotplug=1 vc4.force_hotplug=1\n", "more than once"), (UNIT + " vc4.force_hotplug=1 vc4.force-hotplug=2\n", "more than once"),
                 (UNIT + "\n" + UNIT + "\n", "not one line"), (UNIT + "\n\n", "not one line"), ("\n", "is empty"), ("", "is empty"), ("   \n", "is empty"),
                 (UNIT + " café\n", "ASCII"), (UNIT + ' a="b\n', "double quote"), (UNIT + " a\x00b\n", "character"), (UNIT + "\x1b[2J\n", "character"),
                 ("x" * 5000 + "\n", "not a file of a command line"))
        for text, why in cases:
            with self.subTest(why=why, text=text[:40]):
                with open(self.path, "wb") as f:
                    f.write(text.encode("utf-8"))
                rc, out, err = self.run_it("hotplug", self.path)
                self.assertEqual((rc, out), (1, ""))
                self.assertIn(why, err)
                self.assertIn("Nothing was changed.", err)
                with open(self.path, "rb") as f:
                    self.assertEqual(f.read(), text.encode("utf-8"))
                self.assertEqual(self.names(), ["cmdline.txt"])

    def test_it_is_a_plain_file_or_nothing(self):
        real = os.path.join(self.dir, "real.txt")
        with open(real, "w", encoding="ascii") as f:
            f.write(UNIT + "\n")
        os.symlink(real, self.path)
        rc, _out, err = self.run_it("hotplug", self.path)
        self.assertEqual(rc, 1)
        self.assertIn("cannot be read", err)
        with open(real, encoding="ascii") as f:
            self.assertEqual(f.read(), UNIT + "\n", "what a link leads to is not written")
        os.unlink(self.path)
        os.mkdir(self.path)
        self.assertEqual(self.run_it("hotplug", self.path)[0], 1)
        os.rmdir(self.path)
        self.assertEqual(self.run_it("hotplug", self.path)[0], 1, "no file: nothing is made")
        self.assertEqual(self.names(), ["real.txt"])

    def test_what_an_interrupted_run_left_is_not_in_the_way(self):
        self.put(UNIT + "\n")
        with open(self.path + bootline.NEW, "w", encoding="ascii") as f:
            f.write("half a li")
        self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
        self.assertEqual(self.get(), UNIT + " " + WORD + "\n")
        self.assertEqual(self.names(), ["cmdline.txt"])

    def test_a_file_that_cannot_be_written_stays_and_says_so(self):
        if os.geteuid() == 0:
            self.skipTest("root writes anywhere")
        self.put(UNIT + "\n")
        os.chmod(self.dir, 0o555)
        self.addCleanup(os.chmod, self.dir, 0o755)
        rc, _out, err = self.run_it("hotplug", self.path)
        self.assertEqual(rc, 1)
        self.assertIn("could not be written", err)
        self.assertEqual(self.get(), UNIT + "\n")

    def test_what_it_says_of_a_line(self):
        for more, said in (("", "no vc4.force_hotplug: the kernel goes by what the monitor says"), (" vc4.force_hotplug=1", "the first HDMI socket (HDMI-A-1) counts as connected"),
                           (" vc4.force_hotplug=2", "the second HDMI socket (HDMI-A-2)"), (" vc4.force_hotplug=3", "both HDMI sockets"),
                           (" vc4.force_hotplug=0", "no HDMI socket counts as connected by itself"), (" vc4.force_hotplug=9", "not a value this program knows"),
                           (" vc4.force_hotplug=1 vc4.force_hotplug=2", "more than once")):
            with self.subTest(more=more):
                st = self.put(UNIT + more + "\n")
                rc, out, err = self.run_it("show", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertIn(said, out)
                self.assertIn("no mode is set: the monitor's own", out)
                self.assertEqual((self.get(), os.stat(self.path).st_ino), (UNIT + more + "\n", st.st_ino))
        self.put(UNIT + " video=HDMI-A-1:1280x720@60\n")
        self.assertIn("a mode is set by hand (video=HDMI-A-1:1280x720@60): not by SmartSPOT", self.run_it("show", self.path)[1])

    def test_how_it_is_asked(self):
        self.put(UNIT + "\n")
        for args in ((), ("hotplug",), ("show",), ("hotplug", self.path, "extra"), ("remove", self.path), ("show", "--dry-run", self.path), ("hotplug", "--force"),
                     ("video", self.path), ("hotplug", "2", self.path)):
            with self.subTest(args=args):
                rc, out, err = self.run_it(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("smartspot-bootline hotplug FILE", err)
                self.assertEqual(self.get(), UNIT + "\n")

    def test_it_starts_nothing_and_sets_no_mode(self):
        """No restart, no power, no other program: it reads a file and writes one. And there is no way to make it write
        a mode for the display, or another value than the default."""
        with open(bootline.__file__, encoding="utf-8") as f:
            source = f.read()
        code = "\n".join(line for line in source.split('"""', 2)[2].splitlines() if not line.strip().startswith("#"))
        for word in (r"\bsubprocess\b", r"os\.system", r"os\.exec", r"os\.spawn", r"os\.popen", r"os\.fork", r"\bimport socket\b", r"\breboot\b", r"\bpoweroff\b",
                     r"\bsystemctl\b", r"\bshutdown\b", r"os\.kill"):
            self.assertIsNone(re.search(word, code), word)
        self.assertNotIn("video=", code)
        self.assertEqual(re.findall(r"^import (\w+)|^from (\S+) import", code, re.M), [("os", ""), ("stat", ""), ("sys", "")])
        self.assertEqual((bootline.HOTPLUG, bootline.HOTPLUG_DEFAULT), ("vc4.force_hotplug", "1"))


class TheLogoOfTheStart(Case):
    """splash and nosplash: the words for Plymouth's logo and a quiet start, and the way back."""
    FOUR = "quiet splash plymouth.ignore-serial-consoles logo.nologo"
    SAVED = UNIT + " " + WORD                       # the bench unit's line as it is saved now: the word for HDMI is there

    def test_the_four_words_are_added_once_and_a_second_run_does_not_write(self):
        self.assertEqual(" ".join(bootline.SPLASH), self.FOUR)
        self.put(self.SAVED + "\n")
        rc, out, err = self.run_it("splash", "--dry-run", self.path)
        self.assertEqual((rc, err, self.get()), (0, "", self.SAVED + "\n"))
        self.assertIn(self.FOUR + " would be added at the end", out)
        self.assertIn("nothing was changed", out)
        rc, out, err = self.run_it("splash", self.path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn(self.FOUR + " added at the end", out)
        self.assertEqual(self.get(), self.SAVED + " " + self.FOUR + "\n")
        self.assertEqual(self.names(), ["cmdline.txt"], "nothing is left beside it")
        before = os.stat(self.path)
        rc, out, err = self.run_it("splash", self.path)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("there before, and the line is left as it is", out)
        after = os.stat(self.path)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns), "the file was not written again")
        self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
        self.assertEqual(self.get(), self.SAVED + " " + self.FOUR + "\n", "and the word for HDMI is neither there twice nor gone")

    def test_every_other_word_stays_byte_for_byte_and_no_mode_is_set(self):
        for line, end in ((self.SAVED, "\n"), (UNIT, "\n"), (BASE + " " + WORD, "\n"), (STOCK, "\n"), (self.SAVED, ""), (self.SAVED, "\r\n"), (self.SAVED + " ", "\n"),
                          (self.SAVED + "\t", "\n"), ("  " + self.SAVED.replace(" ", "  "), "\n"), (UNIT + " vc4.force_hotplug=2", "\n"),
                          (UNIT + " vc4.force_hotplug=0 video=HDMI-A-1:1920x1080@60D", "\n"), (UNIT + ' dyndbg="file drivers/gpu/* +p" ' + WORD, "\n"),
                          (UNIT + " init=/usr/lib/raspi-config/init_resize.sh resize systemd.run=/boot/firstrun.sh", "\n"),
                          (UNIT + " quietly xsplash splash.x nologo plymouth.ignore-serial-console", "\n")):
            with self.subTest(line=line, end=end):
                self.put(line + end)
                self.assertEqual(self.run_it("splash", self.path)[0], 0)
                got = self.get()
                self.assertEqual(got, line + ("" if line[-1] in " \t" else " ") + self.FOUR + end)
                self.assertEqual(bootline.split(got.rstrip("\r\n"))[:-4], bootline.split(line), "every word that was there, in its place")
                for word in ("video=", "root=", "rootfstype=", "rootwait", "resize", "init=", "console=", "vc4.force_hotplug"):
                    self.assertEqual(got.count(word), line.count(word), word)

    def test_a_word_that_is_there_is_not_there_twice(self):
        for line, add in ((UNIT + " quiet", "splash plymouth.ignore-serial-consoles logo.nologo"), ("quiet " + UNIT, "splash plymouth.ignore-serial-consoles logo.nologo"),
                          (UNIT.replace(" rootwait", " splash rootwait"), "quiet plymouth.ignore-serial-consoles logo.nologo"),
                          (UNIT + " logo.nologo plymouth.ignore-serial-consoles", "quiet splash"), (UNIT + " logo.nologo=0", "quiet splash plymouth.ignore-serial-consoles"),
                          (UNIT + " quiet splash logo.nologo", "plymouth.ignore-serial-consoles")):
            with self.subTest(line=line):
                self.put(line + "\n")
                rc, out, err = self.run_it("splash", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertEqual(self.get(), line + " " + add + "\n")
                self.assertIn(add + " added at the end; there before: ", out)
                words = bootline.split(self.get().rstrip("\n"))
                for word in ("quiet", "splash", "plymouth.ignore-serial-consoles"):
                    self.assertEqual(words.count(word), 1, word)
                self.assertEqual(len([w for w in words if w.startswith("logo.nologo")]), 1)

    def test_a_line_set_for_another_kind_of_start_is_refused_and_stays(self):
        for more, why in ((" nosplash", "another kind of start (nosplash)"), (" plymouth.enable=0", "another kind of start (plymouth.enable=0)"),
                          (" loglevel=7", "another kind of start (loglevel=7)"), (" debug", "another kind of start (debug)"),
                          (" ignore_loglevel", "another kind of start (ignore_loglevel)"), (" splash nosplash", "another kind of start (nosplash)"),
                          (" quiet quiet", "has quiet more than once"), (" splash quiet splash", "has splash more than once"),
                          (" logo.nologo logo.nologo=1", "has logo.nologo more than once"), (" a=\"b", "double quote")):
            for what in ("splash", "splash --dry-run"):
                with self.subTest(more=more, what=what):
                    st = self.put(self.SAVED + more + "\n")
                    rc, out, err = self.run_it(*(what.split() + [self.path]))
                    self.assertEqual((rc, out), (1, ""))
                    self.assertIn(why, err)
                    self.assertIn("Nothing was changed.", err)
                    self.assertEqual((self.get(), os.stat(self.path).st_ino), (self.SAVED + more + "\n", st.st_ino))
                    self.assertEqual(self.names(), ["cmdline.txt"])
        self.put(self.SAVED + " plymouth.enable=1 loglevels=3 debugfs=on\n")       # these say nothing against it
        self.assertEqual(self.run_it("splash", self.path)[0], 0)

    def test_the_way_back_takes_those_four_out_and_the_line_is_as_it_was(self):
        for line, end in ((self.SAVED, "\n"), (UNIT, "\n"), (BASE + " " + WORD, "\n"), (STOCK, ""), (self.SAVED, "\r\n"), ("  " + self.SAVED.replace(" ", "  "), "\n"),
                          (UNIT + " vc4.force_hotplug=3 video=HDMI-A-1:1280x720@60", "\n"), (UNIT + ' dyndbg="file drivers/gpu/* +p" ' + WORD, "\n")):
            with self.subTest(line=line, end=end):
                self.put(line + end)
                self.assertEqual(self.run_it("splash", self.path)[0], 0)
                self.assertNotEqual(self.get(), line + end)
                rc, out, err = self.run_it("nosplash", "--dry-run", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertIn(self.FOUR + " would be taken out", out)
                self.assertNotEqual(self.get(), line + end, "asked what it would do: nothing was changed")
                rc, out, err = self.run_it("nosplash", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertIn(self.FOUR + " taken out", out)
                self.assertEqual(self.get(), line + end, "byte for byte the line of before")
                self.assertEqual(self.names(), ["cmdline.txt"])
                st = os.stat(self.path)
                rc, out, err = self.run_it("nosplash", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertIn("nothing to take out", out)
                self.assertEqual(os.stat(self.path).st_ino, st.st_ino, "not even written")

    def test_the_way_back_wherever_the_words_are_and_whoever_put_them_there(self):
        for line, want in (("quiet " + UNIT + " splash", UNIT), (UNIT.replace(" rootwait", " quiet splash rootwait") + " " + WORD, self.SAVED),
                           ("splash\t" + UNIT + "\tlogo.nologo", UNIT), (UNIT + " plymouth.ignore-serial-consoles " + WORD + " quiet", self.SAVED),
                           (UNIT + "  quiet  splash", UNIT + "  "), (UNIT + " splash=1 quietly logo.nologo=1 nosplashx", UNIT + " splash=1 quietly logo.nologo=1 nosplashx"),
                           (UNIT + ' a="quiet splash" splash', UNIT + ' a="quiet splash"')):
            with self.subTest(line=line):
                self.put(line + "\n")
                rc, _out, err = self.run_it("nosplash", self.path)
                self.assertEqual((rc, err), (0, ""))
                got = self.get()
                self.assertEqual(got, want + "\n")
                self.assertEqual(bootline.split(got.rstrip("\n")), [w for w in bootline.split(line) if w not in bootline.SPLASH], "the others, in their order")
        for text in ("quiet splash\n", "splash\n", " quiet  logo.nologo \n"):
            with self.subTest(text=text):
                self.put(text)
                rc, out, err = self.run_it("nosplash", self.path)
                self.assertEqual((rc, out), (1, ""))
                self.assertIn("would be left without a word", err)
                self.assertEqual(self.get(), text)

    def test_what_the_first_start_of_raspberry_pi_os_does_leaves_them(self):
        """Not put there by an image today (the logo is not part of one). Should it be one day: the first start takes
        " quiet" out of a line that has no "splash", and leaves it in one that has."""
        self.put(BASE + "\n")
        self.assertEqual(self.run_it("hotplug", self.path)[0], 0)
        self.assertEqual(self.run_it("splash", self.path)[0], 0)
        after = first_start(self.get())
        self.assertEqual(after, "console=tty1 root=PARTUUID=5e1d9a07-02 rootfstype=ext4 fsck.repair=yes rootwait " + WORD + " " + self.FOUR + "\n")

    def test_what_it_says_of_the_logo(self):
        for more, said in ((" " + self.FOUR, self.FOUR + ": the logo while the unit starts, and a start without its messages on the screen"),
                           ("", "none of the words for the logo (" + self.FOUR + "): the start shows its messages"),
                           (" quiet splash", "of the words for the logo, there: quiet splash; not there: plymouth.ignore-serial-consoles logo.nologo"),
                           (" loglevel=7 nosplash", "set by hand for another kind of start: loglevel=7 nosplash")):
            with self.subTest(more=more):
                st = self.put(self.SAVED + more + "\n")
                rc, out, err = self.run_it("show", self.path)
                self.assertEqual((rc, err), (0, ""))
                self.assertIn(said, out)
                self.assertIn("vc4.force_hotplug=1: the first HDMI socket (HDMI-A-1) counts as connected", out)
                self.assertIn("no mode is set: the monitor's own", out)
                self.assertEqual((self.get(), os.stat(self.path).st_ino), (self.SAVED + more + "\n", st.st_ino))

    def test_how_the_logo_is_asked_for(self):
        self.put(self.SAVED + "\n")
        for args in (("splash",), ("nosplash",), ("splash", self.path, "extra"), ("nosplash", "--force", self.path), ("splash", "quiet", self.path), ("quiet", self.path),
                     ("splash", "--dry-run"), ("unsplash", self.path)):
            with self.subTest(args=args):
                rc, out, err = self.run_it(*args)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("smartspot-bootline splash FILE", err)
                self.assertIn("smartspot-bootline nosplash FILE", err)
                self.assertEqual(self.get(), self.SAVED + "\n")
        with open(bootline.__file__, encoding="utf-8") as f:
            code = f.read().split('"""', 2)[2]
        self.assertEqual((bootline.SPLASH, bootline.AGAINST_WORDS, bootline.AGAINST_NAMES),
                         (("quiet", "splash", "plymouth.ignore-serial-consoles", "logo.nologo"), ("nosplash", "plymouth.enable=0"), ("loglevel", "debug", "ignore_loglevel")))
        for word in ("video", "root=", "resize", "console=", "init="):
            self.assertEqual(code.count(word), 1 if word == "video" else 0, "%s: no word of the display's mode, the root partition or a console is one this program writes" % word)


if __name__ == "__main__":
    unittest.main(verbosity=1)
