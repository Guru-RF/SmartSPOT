#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The Update tab behind the setup pages: the software update and the system
update of a unit that is running.

  Versions     which one is newer than which
  Blob         what is taken for an update and what is refused (blob.py), on
               archives of this tree's own files made by tools/update_blob.py
  Builder      what that program refuses to make one of
  Applying     putting one in place (update.py): what is refused leaves every
               file as it was; and cut off at every step there is, with the
               power gone, the files are all the old ones or all the new ones
  Fetching     the releases, with a stand-in for the connection to GitHub
  OneAtATime   a system update while a software update goes on, and the other
               way around: refused
  System       the packages (packages.py), with a stand-in for apt and dpkg
  Asked        the controller's two requests, and the helper's commands
  Pages        the real pages over HTTP: who gets /dashboard/update, who may
               begin anything there, and that a guest cannot
  Page         the tab in the files of the dashboard (what it does:
               tests/web/update_test.js), and the unit that undoes at a start

The make target itself, with the archive it writes put on a unit in a
directory: tests/update/update_test.py. All versions and packages here are made
up. Pages opens sockets, so it only runs in the tests container without a network.
"""
import contextlib
import errno
import hashlib
import io
import json
import os
import re
import shutil
import signal
import stat
import sys
import tarfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
from sim import SimEnv, World, make_root                           # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox, tmpdir                         # noqa: E402  pylint: disable=wrong-import-position
from test_links import portal_idle                                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import blob, cli, dash, factory, packages, portal, update     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
sys.path.insert(0, os.path.join(SRC, "tools"))
import update_blob                                                 # noqa: E402  pylint: disable=wrong-import-position

HAS, NEW = "1.1.0", "1.2.0"                                        # what the unit runs; what the update is
PLUGIN = "lib/smartspotd/smartspot-vocoder-mbelib-neo.so"
EXTRA = "share/smartspotd/web/more.js"                             # a file that a later version has and this one has not
HERE = "/usr/local/lib/smartspotd-update"


# ---- an update, and a unit -------------------------------------------------------------------------------------------------------

def tree_files(version, **program):
    """What `make install` puts on a unit out of this tree, by its name in an update; a stand-in for the program."""
    files = {blob.PROGRAM: World.program(version, **program)}
    with open(os.path.join(SRC, "systemd/smartspotd.service"), "rb") as f:
        files[blob.UNIT] = f.read()
    for name in sorted(os.listdir(os.path.join(SRC, "web"))):
        if name.endswith((".html", ".js", ".css")):
            with open(os.path.join(SRC, "web", name), "rb") as f:
                files["share/smartspotd/web/" + name] = f.read()
    return files


def build(tc, version=NEW, more=(), **program):
    """(the archive of that version, as tools/update_blob.py makes it; the files that are in it)."""
    top, files = tmpdir(tc), dict(tree_files(version, **program), **dict(more))
    for name, data in files.items():
        path = top + blob.place(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    return update_blob.make(top, version, os.path.join(top, "out")), files


def sums(archive):
    with open(archive + ".sha256", "rb") as f:
        return f.read()


def member(name, data=b"x\n", **kw):
    m = tarfile.TarInfo(name)
    m.size = len(data)
    for k, v in kw.items():
        setattr(m, k, v)
    if m.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
        m.size = 0
    return m, data


def forge(tc, files, version=NEW, listed=None, add=(), arch=None, form=blob.FORMAT):
    """An update that nobody's builder would make, with all its sums right: files and then the members of add in the archive, and listed (or all) on the list."""
    arch = arch or blob.arch_here()
    path = os.path.join(tmpdir(tc), blob.name_of(version, arch))
    with tarfile.open(path, "w:xz", preset=0) as tar:
        for m, data in [member(n, d) for n, d in sorted(files.items())] + list(add):
            tar.addfile(m, io.BytesIO(data) if m.isreg() else None)
    if listed is None:
        listed = dict(files, **{m.name: data for m, data in add})
    with open(path, "rb") as f:
        lines = ["# SmartSPOT software update, format %d" % form, "# version " + version, "# arch " + arch,
                 "%s  %s" % (hashlib.sha256(f.read()).hexdigest(), os.path.basename(path))]
    with open(path + ".sha256", "w", encoding="ascii") as f:
        f.write("\n".join(lines + ["%s  %s" % (hashlib.sha256(d).hexdigest(), n) for n, d in sorted(listed.items())]) + "\n")
    return path


def card(env, world, version=HAS, running=True, **program):
    """The program of that version on a unit, as the image has it there; running: and it runs."""
    for name, data in tree_files(version, **program).items():
        path = env.p(blob.place(name))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if name == blob.PROGRAM else data + b"\n/* as the image has it */\n")
        os.chmod(path, 0o755 if name == blob.PROGRAM else 0o644)
    if running:
        world.units["smartspotd.service"] = "active"
        os.makedirs(env.p("/proc/4242"))
        shutil.copy2(env.p("/usr/local/sbin/smartspotd"), env.p("/proc/4242/exe"))


def started_anew(env):
    """The program that is installed now is the one that runs."""
    os.remove(env.p("/proc/4242/exe"))
    shutil.copy2(env.p("/usr/local/sbin/smartspotd"), env.p("/proc/4242/exe"))


def files_of(env, *without):
    """Every file of a unit: its path -> (mode, what is in it), but for what is under those places."""
    out = {}
    for top, dirs, names in os.walk(env.root):
        dirs.sort()
        for n in names:
            path = os.path.join(top, n)
            place = path[len(env.root):]
            if not place.startswith(tuple(without) or ("//",)):
                with open(path, "rb") as f:
                    out[place] = (stat.S_IMODE(os.stat(path).st_mode), f.read())
    return out


OWN = (HERE, "/run/", "/var/lib/smartspot-setup/update")           # where an update keeps its own things


class OnAUnit(unittest.TestCase):
    """What the tests of a unit in a directory have in common."""

    def unit(self, version=HAS, **kw):
        d = tmpdir(self)
        make_root(d, "ON0TST-HS")
        self.world = World(d)
        self.env = SimEnv(d, self.world)
        card(self.env, self.world, version, **kw)
        return self.env

    def refused(self, words, do, *args, **kw):
        with self.assertRaises(Refused) as r:
            do(*args, **kw)
        self.assertIn(words, str(r.exception))
        self.assertTrue(str(r.exception).isprintable(), "more than a line for a person")
        return str(r.exception)

    def state(self, kind="software"):
        return update.look(self.env, update.Versions(self.env))[kind]["state"]


# ---- which one is newer ------------------------------------------------------------------------------------------------------------

class Versions(unittest.TestCase):
    def test_in_order(self):
        line = ("1.1.0-test1", "1.1.0", "1.1.0-1-gabcdef0", "1.1.0-12-gabcdef0", "1.1.1", "1.2.0-rc1", "1.2.0", "1.10.0", "2.0.0-test1", "2.0.0", "10.0.0")
        for i, a in enumerate(line):
            for j, b in enumerate(line):
                self.assertEqual(blob.order(a) < blob.order(b), i < j, "%s, %s" % (a, b))

    def test_the_same(self):
        for a, b in (("v1.1.0", "1.1.0"), ("1.1.0-local", "1.1.0"), ("v1.1.0-3-gabcdef0-dirty", "1.1.0-3-g0123456"), ("1.1.0-dirty-local", "1.1.0"), ("1.2.0-rc1", "1.2.0-rc2")):
            self.assertEqual(blob.order(a), blob.order(b), a)
        self.assertEqual([blob.plain(v) for v in ("v1.1.0", "1.1.0", "v1.1.0-3-gabcdef0", "vista")], ["1.1.0", "1.1.0", "1.1.0-3-gabcdef0", "vista"])

    def test_none_at_all(self):
        for v in ("dev", "", "abcdef0", "abcdef0-dirty", "1.1", "1", "1.1.0.1", "vv1.1.0", "1.1.0 ", " 1.1.0", "1.1.0\n", "1.1.0+x", "x1.1.0", "1.1.0/2", "123456.0.0", "1.1.0x"):
            self.assertIsNone(blob.order(v), repr(v))


# ---- what an update is ---------------------------------------------------------------------------------------------------------------

class Blob(OnAUnit):
    def no(self, words, path, sums_=None):
        """Refused as an update, by the list or by the archive."""
        def look():
            blob.look(path, blob.read(sums(path) if sums_ is None else sums_))
        return self.refused(words, look)

    def test_one_of_this_tree(self):
        plugin = World.program("x")
        path, files = build(self, more={PLUGIN: plugin})
        arch = blob.arch_here()
        self.assertEqual(os.path.basename(path), "smartspot-1.2.0-update-%s.tar.xz" % arch)
        want = blob.read(sums(path))
        self.assertEqual((want.version, want.arch, want.archive), (NEW, arch, os.path.basename(path)))
        self.assertEqual(want.files, {n: hashlib.sha256(d).hexdigest() for n, d in files.items()})
        got = {}
        blob.look(path, want, got.__setitem__)
        self.assertEqual(got, files)
        for name in ("sbin/smartspotd", "lib/systemd/system/smartspotd.service", PLUGIN) + tuple(
                "share/smartspotd/web/" + n for n in ("index.html", "app.js", "style.css", "update.js", "update.css")):
            self.assertIn(name, got)
        with tarfile.open(path) as tar:
            members = tar.getmembers()
        self.assertEqual([m.name for m in members], sorted(files))
        self.assertEqual({(m.type, m.uid, m.gid, m.mtime) for m in members}, {(tarfile.REGTYPE, 0, 0, 315532800)})
        self.assertEqual({m.name for m in members if m.mode != 0o644}, {"sbin/smartspotd"})
        lines = sums(path).decode("ascii").split("\n")
        self.assertEqual(lines[:3], ["# SmartSPOT software update, format 1", "# version 1.2.0", "# arch " + arch])
        for line in lines[3:-1]:
            self.assertRegex(line, r"^[0-9a-f]{64}  [A-Za-z0-9._/-]+$", "sha256sum could not check it")
        again, _ = build(self, more={PLUGIN: plugin})
        with open(path, "rb") as a, open(again, "rb") as b:
            self.assertEqual(a.read(), b.read(), "the same files give another archive")

    def test_a_byte_that_was_flipped_anywhere(self):
        path, files = build(self)
        with open(path, "rb") as f:
            data = f.read()
        for at in list(range(0, len(data), max(1, len(data) // 40))) + [len(data) - 1]:
            with open(path, "wb") as f:
                f.write(data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
            self.no("not the one its list of sums was made for", path)
        for broken in (data[:-1], data + b"\0", b""):
            with open(path, "wb") as f:
                f.write(broken)
            self.no("not the one its list of sums was made for", path)
        with open(path, "wb") as f:
            f.write(data)
        blob.look(path, blob.read(sums(path)))
        # the archive's own sum is right, and one file in it is another one than the list was made for: each of them, in turn
        for name, was in files.items():
            changed = dict(files, **{name: was[:-1] + bytes([was[-1] ^ 1])})
            self.no("'%s' in the update is not the file its list of sums was made for" % name, forge(self, changed, listed=files))
        # ... and a sum on the list that is another one
        good = sums(path)
        for m in re.finditer(rb"(?m)^[0-9a-f]", good):
            at = m.start()
            self.no("list of sums was made for", path, good[:at] + (b"0" if good[at:at + 1] != b"0" else b"1") + good[at + 1:])

    def test_nothing_that_leads_out_of_the_prefix(self):
        files = tree_files(NEW)
        for name in ("/etc/passwd", "../etc/passwd", "../../etc/cron.d/x", "share/smartspotd/../../../etc/x", "sbin/../../../root/.ssh/authorized_keys", "..", "share/smartspotd/web/..",
                     "/usr/local/sbin/smartspotd", "//usr/local/sbin/x", "share/smartspotd/web/../../../../../../tmp/x"):
            for path in (forge(self, files, add=[member(name)]), forge(self, files, add=[member(name)], listed=files)):     # on the list too, and in the archive only
                self.no("leads out of /usr/local", path)
        # what is in the prefix and is not this program's
        for name in ("bin/x", "sbin/smartspot-helper", "sbin/smartspotd2", "lib/smartspot-setup/smartspot_setup/portal.py", "lib/smartspotd", "lib/smartspotd-update/journal.json",
                     "lib/systemd/system/ssh.service", "lib/systemd/system/smartspotd.service.d/x.conf", "etc/x", "share/doc/x", "share/smartspotdx/y"):
            for listed in (None, files):
                self.no("is not a file of the SmartSPOT program", forge(self, files, add=[member(name)], listed=listed))
        for name in ("share/smartspotd/web/.hidden", "share/smartspotd//web/x", "./sbin/smartspotd", "share/smartspotd/web/a b", "share/smartspotd/web/x\n", "share/smartspotd/web/\u00e9", "",
                     "share/smartspotd/web/" + "x" * 65, "share/smartspotd/-rf", "sbin/smartspotd/"):
            with self.assertRaises(Refused, msg=repr(name)):
                blob.place(name)
        self.assertEqual({n: blob.place(n) for n in files}[blob.UNIT], "/etc/systemd/system/smartspotd.service")
        for n in files:
            if n != blob.UNIT:
                self.assertEqual(blob.place(n), "/usr/local/" + n)

    def test_plain_files_only(self):
        files = tree_files(NEW)
        name = "share/smartspotd/web/x.js"
        for kind, target in ((tarfile.SYMTYPE, "/etc/passwd"), (tarfile.LNKTYPE, "sbin/smartspotd"), (tarfile.DIRTYPE, ""), (tarfile.CHRTYPE, ""), (tarfile.BLKTYPE, ""),
                             (tarfile.FIFOTYPE, ""), (tarfile.CONTTYPE, "")):
            self.no("is not a plain file", forge(self, files, add=[member(name, type=kind, linkname=target)]))
        # the program itself as a link to somewhere
        rest = {n: d for n, d in files.items() if n != blob.PROGRAM}
        self.no("is not a plain file", forge(self, rest, add=[member(blob.PROGRAM, type=tarfile.SYMTYPE, linkname="/bin/sh")], listed=files))

    def test_exactly_what_is_on_the_list(self):
        files = tree_files(NEW)
        self.no("'%s' is on the list of sums and not in the update" % EXTRA, forge(self, files, listed=dict(files, **{EXTRA: b"x"})))
        self.no("'%s' is in the update, and not on its list of sums" % EXTRA, forge(self, dict(files, **{EXTRA: b"x"}), listed=files))
        self.no("or there already", forge(self, files, add=[member(EXTRA), member(EXTRA)], listed=dict(files, **{EXTRA: b"x\n"})))
        for name in blob.MUST:
            self.no("The update does not have " + name, forge(self, {n: d for n, d in files.items() if n != name}))

    def test_a_list_that_is_none(self):
        path, _ = build(self)
        good = sums(path)
        for bad in (b"", b"\n", b"<!doctype html>\n", b"Not Found", good[1:], good[:-1], good[:-30], b"\xff" + good, good + b" " * blob.MAX_LIST):
            self.no("not the list of sums of a SmartSPOT software update", path, bad)
        lines = good.split(b"\n")
        for bad in (lines[:1] + lines[2:], lines[:2] + lines[3:], lines[:3] + [b""], lines[:4] + [b""] + lines[4:], lines[:-1] + [b"x", b""],
                    lines[:1] + [b"# version 1.2.0; rm -rf /"] + lines[2:], lines[:1] + [b"# version ../1.2.0"] + lines[2:],
                    lines[:-1] + [b"0" * 63 + b"  " + EXTRA.encode(), b""], lines[:-1] + [b"0" * 64 + b" *" + EXTRA.encode(), b""],
                    lines[:-1] + [b"0" * 64 + b"  share/smartspotd/%d" % i for i in range(blob.MAX_FILES)] + [b""]):
            self.no("cannot be read", path, b"\n".join(bad))
        self.no("has a file twice", path, good + good.split(b"\n")[-2] + b"\n")
        for bad in (good.replace(b"# version 1.2.0", b"# version 1.3.0"), good.replace(b"# version 1.2.0", b"# version v1.2.0"), b"\n".join(lines[:3] + lines[4:])):
            self.no("another archive than its version says", path, bad)
        for number in (b"2", b"17"):
            self.no("it needs a new SD card", path, good.replace(b"format 1", b"format " + number))

    def test_no_larger_than_one_can_be(self):
        path, _ = build(self)
        with mock.patch.object(blob, "MAX_ARCHIVE", os.path.getsize(path) - 1):
            self.no("larger than one can be", path)
        with mock.patch.object(blob, "MAX_TOTAL", sum(map(len, tree_files(NEW).values())) - 1):
            self.no("larger than one can be", path)
        # an archive that is none, with its sum right
        for data in (b"", b"not an archive at all", b"\xfd7zXZ\x00" + bytes(40)):
            with open(path, "wb") as f:
                f.write(data)
            lines = sums(path).split(b"\n")
            lines[3] = hashlib.sha256(data).hexdigest().encode() + lines[3][64:]
            self.no("The update cannot be read", path, b"\n".join(lines))


class Builder(OnAUnit):
    """tools/update_blob.py: it goes by what `make install` has left in a directory."""

    def top(self, files):
        top = tmpdir(self)
        for name, data in files.items():
            os.makedirs(os.path.dirname(top + name), exist_ok=True)
            with open(top + name, "wb") as f:
                f.write(data)
        return top

    def installed(self, version=NEW, **more):
        return dict({blob.place(n): d for n, d in tree_files(version).items()}, **more)

    def test_what_no_update_can_bring(self):
        out = tmpdir(self)
        for more, words in (({"/etc/smartspotd/smartspotd.conf": b"x"}, "/etc/smartspotd/smartspotd.conf"), ({"/usr/local/bin/x": b"x"}, "bin/x"), ({"/usr/bin/x": b"x"}, "/usr/bin/x"),
                            ({"/usr/local/share/smartspotd/other": b"x"}, "cannot be part of an update"),
                            ({"/usr/local/lib/smartspotd/other.so": b"x"}, "cannot be part of an update"),
                            ({"/usr/local/lib/systemd/system/smartspotd.service": b"x"}, "cannot be part of an update"), ({"/usr/local/share/smartspotd/web/a b.js": b"x"}, "a b.js")):
            with self.assertRaises(Refused) as r:
                update_blob.make(self.top(self.installed(**more)), NEW, out)
            self.assertIn(words, str(r.exception))
        # the example configuration that make install puts there stays out of it, without a word
        path = update_blob.make(self.top(self.installed(**{"/etc/smartspotd/smartspotd.conf.example": b"x"})), NEW, out)
        self.assertEqual(sorted(blob.read(sums(path)).files), sorted(tree_files(NEW)))
        top = self.top(self.installed())
        os.symlink("/etc/passwd", top + "/usr/local/share/smartspotd/web/x.js")
        self.refused("cannot be part of an update", update_blob.make, top, NEW, out)

    def test_release_requires_both_files_for_this_version_and_the_arm64_plugin(self):
        out = tmpdir(self)
        arm = b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00" + NEW.encode("ascii") + b"\x00"
        files = self.installed(**{blob.place(blob.PROGRAM): arm})
        update_blob.make(self.top(files), NEW, out)
        self.refused("vocoder plugin", update_blob.check_release, out, NEW)
        files[blob.place(PLUGIN)] = arm
        path = update_blob.make(self.top(files), NEW, out)
        self.assertEqual(update_blob.check_release(out, NEW), path)
        sums_before = sums(path)
        with open(path + ".sha256", "wb") as f:
            f.write(sums_before.replace(NEW.encode("ascii"), b"1.2.1"))
        self.refused("Expected", update_blob.check_release, out, NEW)
        update_blob.make(self.top(files), NEW, out)
        with open(path, "ab") as f:
            f.write(b"x")
        self.refused("damaged", update_blob.check_release, out, NEW)
        for missing in (path, path + ".sha256"):
            os.rename(missing, missing + ".missing")
            with self.assertRaises(FileNotFoundError):
                update_blob.check_release(out, NEW)
            os.rename(missing + ".missing", missing)

    def test_a_version_that_no_unit_could_compare_or_that_the_program_is_not(self):
        out = tmpdir(self)
        for version in ("dev", "abcdef0", "1.2", "1.2.0+x", ""):
            self.refused("no place among the versions", update_blob.make, self.top(self.installed("1.2.0")), version, out)
        self.refused("make clean", update_blob.make, self.top(self.installed("1.2.0")), "1.2.1", out)
        self.refused("make clean", update_blob.make, self.top(self.installed("1.2.01")), "1.2.0", out)
        self.assertEqual(os.listdir(out), [], "something was written")
        # what git says of a tag is the same version, and the file is called as a unit looks for it
        self.assertEqual(os.path.basename(update_blob.make(self.top(self.installed("v1.2.0")), "v1.2.0", out)), blob.name_of("1.2.0", blob.arch_here()))

    def test_for_one_machine(self):
        out, elf = tmpdir(self), b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00%s\x00" + bytes(44) + b"1.2.0\0starts\0runs\0"
        for machine, arch in ((b"\xb7", "arm64"), (b"\x3e", "amd64")):
            path = update_blob.make(self.top(self.installed(**{"/usr/local/sbin/smartspotd": elf % machine})), NEW, out)
            self.assertEqual((os.path.basename(path), blob.read(sums(path)).arch), ("smartspot-1.2.0-update-%s.tar.xz" % arch, arch))
        for other in (elf % b"\x28", b"#!/bin/sh\n1.2.0\0", b""):
            self.refused("not a program for a 64-bit Raspberry Pi or PC", update_blob.make, self.top(self.installed(**{"/usr/local/sbin/smartspotd": other})), NEW, out)
        self.refused("for another machine than the program", update_blob.make,
                     self.top(self.installed(**{"/usr/local/sbin/smartspotd": elf % b"\xb7", "/usr/local/" + PLUGIN: elf % b"\x3e"})), NEW, out)


# ---- putting it in place ---------------------------------------------------------------------------------------------------------------

class Gone(BaseException):
    """The power is gone: from here on nothing is changed any more, by nobody."""


@contextlib.contextmanager
def steps(env, end=None, error=None):
    """Every step that changes something on the disk, and every command, is counted. end: the number of the one that does not take place, nor any after it.
    error: the number of one that fails, and those after it do not."""
    n = [0]

    def wrap(real, counts=lambda *a, **kw: True):
        def step(*a, **kw):
            if counts(*a, **kw):
                if end is not None and n[0] >= end:
                    raise Gone()
                n[0] += 1
                if error is not None and n[0] == error + 1:
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real(*a, **kw)
        return step

    names = ("replace", "rename", "link", "remove", "unlink", "mkdir", "rmdir", "fsync", "ftruncate", "pwrite", "fchmod")
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(mock.patch.object(os, name, wrap(getattr(os, name))))
        stack.enter_context(mock.patch.object(os, "open", wrap(os.open, lambda path, flags=0, *a, **kw: bool(flags & os.O_CREAT))))
        stack.enter_context(mock.patch.object(env, "run", wrap(env.run)))
        yield n


class Applying(OnAUnit):
    def ready(self, version=NEW, more=None, path=None, **program):
        """An update on the unit, checked; its files."""
        files = None
        if path is None:
            path, files = build(self, version, {EXTRA: b"/* new */\n"} if more is None else more, **program)
        update.take(self.env, path)
        return files

    def in_place(self, files):
        """Are exactly these files the ones on the unit, as root's and as `make install` has them?"""
        for name, data in files.items():
            path = self.env.p(blob.place(name))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), data, name)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o755 if name == blob.PROGRAM else 0o644, name)

    def test_a_good_one(self):
        env = self.unit()
        before = files_of(env, *OWN)
        files = self.ready()
        self.assertEqual(files_of(env, *OWN), before, "something changed before anybody said so")
        self.assertEqual((self.state(), update.Versions(env).now()), ("ready", (HAS, HAS)))
        reloads = self.world.reloads
        got = update.apply(env, NEW)
        self.assertEqual((got["state"], got["version"]), ("applied", NEW))
        self.in_place(files)
        look = update.look(env, update.Versions(env))
        self.assertEqual((look["running"], look["installed"], look["restart"], look["busy"], look["software"]["state"]), (HAS, NEW, True, "", "applied"))
        self.assertIn("Restart", look["software"]["said"])
        self.assertEqual(self.world.reloads, reloads + 1, "systemd still has the unit file from before")
        # nothing but the program's own files is another one, and none of them is gone
        after = files_of(env, *OWN)
        self.assertEqual({p for p in set(after) | set(before) if after.get(p) != before.get(p)} - {blob.place(n) for n in files}, set())
        # the hotspot program was not touched: what runs is what ran
        self.assertEqual([c for c, _ in self.world.calls if c[0] == "systemctl" and c[1] not in ("show", "daemon-reload")], [])
        self.assertFalse(os.path.exists(env.p(HERE + "/new")))
        self.assertFalse(os.path.exists(env.p("/var/lib/smartspot-setup/update")))
        started_anew(env)                                                    # and then nobody is told to restart what was restarted
        look = update.look(env, update.Versions(env))
        self.assertEqual((look["running"], look["restart"]), (NEW, False))
        self.assertEqual(look["software"], {"state": "applied", "version": NEW, "said": "Version %s is in place, and it is the one that runs." % NEW})
        self.refused("There is no update on this unit", update.apply, env, NEW)

    def test_what_the_update_does_not_bring_stays(self):
        env = self.unit()
        with open(env.p("/usr/local/share/smartspotd/web/old.js"), "wb") as f:
            f.write(b"/* of the image */\n")
        os.makedirs(env.p("/usr/local/lib/smartspotd"))
        with open(env.p("/usr/local/" + PLUGIN), "wb") as f:
            f.write(b"the plugin of the image")
        self.ready()
        update.apply(env, NEW)
        for path in ("/usr/local/share/smartspotd/web/old.js", "/usr/local/" + PLUGIN):
            self.assertTrue(os.path.isfile(env.p(path)), path)

    def test_the_new_program_is_tried_first_as_the_user_it_will_run_as(self):
        env = self.unit()
        self.ready()
        del self.world.calls[:]
        update.apply(env, NEW)
        tried = [c for c, _ in self.world.calls if c[0] == "setpriv"]
        new = env.p(HERE + "/new/sbin/smartspotd")
        self.assertEqual(tried, [["setpriv", "--reuid=smartspot", "--regid=smartspot", "--init-groups", "--no-new-privs", "--", new, "-C", "-c", conf]
                                 for conf in ("/dev/null", env.node_conf)])

    def test_a_refused_one_leaves_everything_as_it_was(self):
        old, _ = build(self, "1.0.9")
        same, _ = build(self, HAS)
        before_it, _ = build(self, "1.1.0-test9")
        nothing, _ = build(self, "1.1.0-local")
        files = tree_files(NEW)
        flipped, _ = build(self)
        with open(flipped, "r+b") as f:
            f.seek(1000)
            byte = f.read(1)
            f.seek(1000)
            f.write(bytes([byte[0] ^ 1]))
        cases = (
            (old, "Version 1.0.9 is not newer than 1.1.0"), (same, "Version 1.1.0 is not newer than 1.1.0"), (before_it, "is not newer than 1.1.0"), (nothing, "is not newer than 1.1.0"),
            (flipped, "it was damaged on the way, or changed"),
            (forge(self, dict(files, **{EXTRA: b"y"}), listed=dict(files, **{EXTRA: b"x"})), "is not the file its list of sums was made for"),
            (forge(self, files, add=[member("../../etc/passwd")]), "leads out of /usr/local"),
            (forge(self, files, add=[member("/etc/passwd")], listed=files), "leads out of /usr/local"),
            (forge(self, files, add=[member(EXTRA, type=tarfile.SYMTYPE, linkname="/etc")]), "is not a plain file"),
            (forge(self, files, arch="arm64" if blob.arch_here() == "amd64" else "amd64"), "for another kind of unit"),
            (forge(self, files, form=2), "it needs a new SD card"),
            (forge(self, files, version="dev"), "no numbered version"),
            (os.path.join(tmpdir(self), "nothing.tar.xz"), "No such file"))
        env = self.unit()
        before = files_of(env, *OWN)
        for path, words in cases:
            with self.subTest(words):
                self.refused(words, update.take, env, path)
                self.assertEqual((self.state(), files_of(env, *OWN)), ("failed", before))
                self.refused("", update.apply, env, NEW)                        # ... and there is nothing to apply either
                self.assertEqual(files_of(env, *OWN), before)
        self.ready()                                                          # after all that a good one is taken
        update.apply(env, NEW)

    def test_what_was_changed_on_the_unit_after_it_was_checked(self):
        env = self.unit()
        self.ready()
        before = files_of(env, *OWN)
        archive = env.p(update.ARCHIVE)
        with open(archive, "rb") as f:
            data = f.read()
        with open(archive, "wb") as f:
            f.write(data[:500] + bytes([data[500] ^ 4]) + data[501:])
        self.refused("damaged on the way, or changed", update.apply, env, NEW)
        self.assertEqual(files_of(env, *OWN), before)
        with open(archive, "wb") as f:
            f.write(data)
        self.refused("That is an update to 1.2.0, and not to 1.3.0", update.apply, env, "1.3.0")
        card(env, self.world, "1.3.0", running=False)                          # somebody has installed another one meanwhile
        self.refused("Version 1.2.0 is not newer than 1.3.0", update.apply, env, NEW)
        card(env, self.world, HAS, running=False)
        shutil.copy2(env.p("/usr/local/sbin/smartspotd"), env.p("/x"))
        with open(env.p("/proc/4242/exe"), "wb") as f:                         # ... or it is what runs that is newer
            f.write(World.program("1.2.0-3-gabcdef0"))
        self.refused("Version 1.2.0 is not newer than 1.2.0-3-gabcdef0", update.apply, env, NEW)

    def test_a_program_that_would_not_run_here(self):
        for program, words in (({"runs": False}, "does not run on this unit"), ({"starts": False}, "does not start with this unit's configuration")):
            env = self.unit()
            self.ready(**program)
            before = files_of(env, *OWN)
            self.refused(words, update.apply, env, NEW)
            self.assertEqual(files_of(env, *OWN), before)
        # it says it is another version than its list
        env = self.unit()
        self.ready(path=forge(self, dict(tree_files(NEW), **{blob.PROGRAM: World.program("1.2.1")})))
        self.refused("is not the version it is said to be", update.apply, env, NEW)
        # with a configuration that the present one does not start with either, the update is not what is wrong
        env = self.unit(starts=False)
        files = self.ready(starts=False)
        update.apply(env, NEW)
        self.in_place(files)

    def test_a_unit_that_does_not_say_what_it_runs(self):
        path, _ = build(self)
        for version, words in (("dev", "This unit has 'dev', which is no numbered version"), ("abcdef0-dirty", "which is no numbered version")):
            env = self.unit(version)
            self.refused(words, update.take, env, path)
        env = self.unit(runs=False)
        self.refused("does not say which version it is", update.take, env, path)
        env = self.unit(running=False)                                       # nothing runs (no callsign yet): what is installed counts
        files = self.ready()
        update.apply(env, NEW)
        self.in_place(files)
        look = update.look(env, update.Versions(env))
        self.assertEqual((look["running"], look["installed"], look["restart"]), ("", NEW, False))

    def test_a_unit_that_is_not_as_the_image_has_it(self):
        for place, make, words in (("/usr/local/sbin/smartspotd", lambda p, to: os.symlink(to + "/x", p), "/usr/local/sbin/smartspotd is not a plain file on this unit"),
                                   ("/usr/local/share/smartspotd/web/app.js", lambda p, to: os.mkdir(p), "/web/app.js is not a plain file on this unit"),
                                   ("/usr/local/share/smartspotd/web", lambda p, to: os.symlink(to, p), "/usr/local/share/smartspotd/web is not where the image has it"),
                                   ("/usr/local/share", lambda p, to: os.symlink(to, p), "/usr/local/share/smartspotd/web is not where the image has it")):
            env, elsewhere = self.unit(), tmpdir(self)
            self.ready()
            shutil.move(env.p(place), env.p("/moved"))
            make(env.p(place), elsewhere)
            with mock.patch.object(update.Versions, "now", lambda self: (HAS, HAS)):
                self.refused(words, update.apply, env, NEW)
            self.assertFalse(os.path.exists(env.p(HERE + "/journal.json")))
            self.assertEqual(os.listdir(elsewhere), [], "something was made where the link leads")

    def test_a_unit_file_that_systemd_does_not_take(self):
        env = self.unit()
        self.ready()
        before = files_of(env, *OWN)
        self.world.unit_file = "bad-setting"
        self.refused("systemd does not take the unit file of this update. The previous files are back.", update.apply, env, NEW)
        self.assertEqual((files_of(env, *OWN), self.state()), (before, "failed"))
        self.assertEqual(self.world.reloads, 2, "systemd was not told that the old one is back")
        self.world.unit_file = "loaded"
        update.apply(env, NEW)

    # ---- interrupted

    def outcome(self, env, old, new):
        """"old" or "new", when every file of the program is the one of that version; else "mixed"."""
        now = files_of(env, *OWN)
        return "old" if now == old else "new" if now == new else "mixed"

    def prepared(self):
        """A unit with an update that was checked, to be copied for every try; what its files are before and after it."""
        env = self.unit()
        self.ready(more={EXTRA: b"/* new */\n", PLUGIN: World.program("x")})
        copy = self.copy(env)
        old = files_of(copy, *OWN)
        with steps(copy) as n:
            update.apply(copy, NEW)
        return env, old, files_of(copy, *OWN), n[0]

    def copy(self, env):
        d = os.path.join(tmpdir(self), "unit")
        shutil.copytree(env.root, d, symlinks=True)
        self.world = World(d)
        self.world.units["smartspotd.service"] = "active"
        return SimEnv(d, self.world)

    def test_the_power_goes_at_any_step(self):
        first, old, new, count = self.prepared()
        self.assertGreater(count, 60)
        seen = {"old": 0, "new": 0, "mixed": 0}
        for end in range(count + 1):
            env = self.copy(first)
            gone = False
            try:
                with steps(env, end):
                    update.apply(env, NEW)
            except Gone:
                gone = True
            self.assertEqual(gone, end < count, end)
            was = self.outcome(env, old, new)
            seen[was] += 1
            journal = os.path.exists(env.p(HERE + "/journal.json"))
            if was == "mixed":
                self.assertTrue(journal, "step %d: some files are new and some old, and nothing says so" % end)
            self.world.reboot()                             # the unit starts again: smartspot-update-recover.service, when there is a journal
            got = update.recover(env)
            self.assertEqual((got is not None), journal)
            self.assertEqual(self.outcome(env, old, new), "old" if journal else was, "step %d" % end)
            self.assertFalse(os.path.exists(env.p(HERE + "/journal.json")))
            self.assertIsNone(update.recover(env), "once more")
            if self.outcome(env, old, new) == "old" and end % 7 == 0:           # ... and then it can be applied after all
                update.apply(env, NEW)
                self.assertEqual(self.outcome(env, old, new), "new")
        self.assertGreater(seen["mixed"], len(new) // 4, "this never cut it off between two files")
        self.assertGreater(min(seen.values()), 2)

    def test_the_power_goes_again_while_it_is_undone(self):
        torn, old, new = self.torn()
        for again in range(200):
            env = self.copy(torn)
            self.world.reboot()
            try:
                with steps(env, again):
                    update.recover(env)
                break
            except Gone:
                self.world.reboot()
            update.recover(env)
            self.assertEqual(self.outcome(env, old, new), "old", "undoing was cut off at step %d" % again)
        self.assertGreater(again, 20)
        self.assertEqual(self.outcome(env, old, new), "old")

    def test_a_step_that_fails(self):
        first, old, new, count = self.prepared()
        failed = 0
        for error in range(count):
            env = self.copy(first)
            try:
                with steps(env, error=error):
                    update.apply(env, NEW)
                want = "new"
            except (Refused, OSError):
                want, failed = "old", failed + 1
            self.assertEqual(self.outcome(env, old, new), want, "step %d" % error)
            self.assertFalse(os.path.exists(env.p(HERE + "/journal.json")), "step %d" % error)
            self.assertEqual(update.under_way(env), "")
        self.assertGreater(failed, count // 2)

    def test_a_helper_that_was_killed_says_nothing_and_the_page_does(self):
        first, old, new, count = self.prepared()
        for end in (count - 30, count - 1):
            env = self.copy(first)
            with contextlib.suppress(Gone), steps(env, end):
                update.apply(env, NEW)
            update.recover(env)                              # ExecStopPost= of its unit
            look = update.look(env, update.Versions(env))
            self.assertEqual((look["software"]["state"], look["restart"], look["busy"]),
                             ("undone", False, "") if self.outcome(env, old, new) == "old" else ("applied", True, ""), end)

    # ---- and back

    def test_back_to_the_version_before(self):
        env = self.unit()
        before = files_of(env, *OWN)
        self.refused("There is no version to go back to", update.back, env)
        self.ready()
        update.apply(env, NEW)
        got = update.back(env)
        self.assertEqual((got["state"], got["version"], files_of(env, *OWN)), ("back", HAS, before))
        self.assertIn("Restart", got["said"])
        self.assertEqual(update.look(env, update.Versions(env))["software"]["said"], "Version %s is in place, and it is the one that runs." % HAS)      # (it never was another one)
        self.refused("There is no version to go back to", update.back, env)
        self.ready()                                          # and the same update once more
        update.apply(env, NEW)
        self.assertEqual(update.Versions(env).now()[1], NEW)

    def torn(self):
        """A unit whose apply was cut off as late as it can be with a journal, and its files before and after that update."""
        first, old, new, count = self.prepared()
        for end in range(count - 1, 0, -1):
            env = self.copy(first)
            with contextlib.suppress(Gone), steps(env, end):
                update.apply(env, NEW)
            if os.path.exists(env.p(HERE + "/journal.json")):
                break
        self.assertNotEqual(files_of(env, *OWN), old)
        return env, old, new

    def test_a_journal_that_was_left_is_undone_before_anything_else(self):
        """An apply in a shell that was killed, and the unit was not started again since."""
        path, _ = build(self)
        for do, args, words in ((update.apply, (NEW,), "There is no update on this unit"), (update.take, ("/x",), "No such file"), (update.fetch, ("1.0.0",), "Version 1.0.0 is not newer than 1.1.0")):
            env, old, new = self.torn()
            look = update.look(env, update.Versions(env))
            self.assertEqual((look["installed"], look["restart"], look["software"]["state"]), (NEW, False, "failed"), "a restart would run it, says the page")
            os.remove(env.p(update.LIST))                    # and there is nothing to apply any more
            self.refused(words, do, env, *args)
            self.assertEqual(self.outcome(env, old, new), "old")
        update.take(env, path)
        update.apply(env, NEW)

    def test_who_waited_for_an_apply_undoes_nothing_when_it_has_ended_well(self):
        """The hotspot program is started again (its settings were changed) in the moment in which there is a journal, and with it the unit that undoes."""
        env = self.unit()
        files = self.ready()
        lock, held = update._lock(env), []                     # pylint: disable=protected-access

        def the_apply_ends(_s):                                  # what the other one is waiting for
            os.replace(env.p(HERE + "/journal.json"), env.p(HERE + "/done.json"))
            held.append(os.close(lock))
        update.apply(env, NEW)
        os.replace(env.p(HERE + "/done.json"), env.p(HERE + "/journal.json"))      # that apply, a moment before its end
        update.fcntl.flock(lock, update.fcntl.LOCK_EX)
        with mock.patch.object(update.time, "sleep", the_apply_ends):
            self.assertIsNone(update.recover(env))
        self.assertEqual((len(held), update.Versions(env).now()[1]), (1, NEW))
        self.in_place(files)

    @contextlib.contextmanager
    def log(self, env):
        """[(what was done, to which path of the unit), ...]: names moved and removed, and what was synced."""
        done = []

        def wrap(name, which):
            real = getattr(os, name)

            def step(*a, **kw):
                path = os.readlink("/proc/self/fd/%d" % a[which]) if isinstance(a[which], int) else a[which]
                if kw.get("dir_fd") is not None:                 # (shutil.rmtree)
                    path = os.path.join(os.readlink("/proc/self/fd/%d" % kw["dir_fd"]), path)
                done.append((name, path[len(env.root):]))
                return real(*a, **kw)
            return mock.patch.object(os, name, step)
        with wrap("fsync", 0), wrap("replace", 1), wrap("remove", 0), wrap("unlink", 0):
            yield done

    def test_what_is_on_the_disk_before_the_next_thing_is_done(self):
        """A name that was made, moved or removed is only sure to have been so after the power went when its directory was synced. These have to be, before
        the step that counts on it."""
        env = self.unit()
        self.ready()
        update.apply(env, NEW)
        self.ready("1.3.0")                                    # the next one: with it go the files that the first one could be gone back to with
        with self.log(env) as done:
            update.apply(env, "1.3.0")
        ours, journal, finished = lambda p: p.startswith(HERE), HERE + "/journal.json", HERE + "/done.json"
        live = ("/usr/local/sbin", "/usr/local/share/smartspotd/web", "/etc/systemd/system")

        def at(name, test, start=0):
            return next(i for i in range(start, len(done)) if done[i][0] == name and test(done[i][1]))

        def synced(paths, start, end, why):
            for p in paths:
                self.assertIn(("fsync", p), done[start:end], why)

        old = at("unlink", lambda p: p.startswith(HERE + "/old/"))
        synced([HERE], at("remove", finished.__eq__), old, "done.json can still be there when the files it speaks of are gone")
        begun = at("replace", journal.__eq__)
        synced([HERE + side + d for side in ("/new/", "/old/") for d in ("sbin", "share/smartspotd/web", "lib/systemd/system")] + [journal + ".new"], old, begun,
               "there is a journal, and what it speaks of may not be")
        moved = [i for i, (n, p) in enumerate(done) if n == "replace" and not ours(p) and p.startswith(("/usr/", "/etc/"))]
        synced([HERE], begun, moved[0], "a file is another one, and the journal may not be there")
        end = at("replace", finished.__eq__, begun)
        self.assertLess(moved[-1], end)
        synced(live, moved[-1], end, "it says that it is done, and a file may be the old one")
        synced([HERE], end, len(done), "")
        # and back
        with self.log(env) as done:
            update.back(env)
        begun, end = at("replace", journal.__eq__), at("remove", journal.__eq__)
        moved = [i for i, (n, p) in enumerate(done) if n == "replace" and not ours(p) and p.startswith(("/usr/", "/etc/"))]
        synced([HERE], begun, moved[0], "a file is the old one, and nothing says so")
        synced(live, moved[-1], end, "nothing says any more that it has to be undone, and a file may be the new one")
        synced([HERE], end, end + 2, "the old files go, and the journal may still be there")


# ---- where it comes from ---------------------------------------------------------------------------------------------------------------

class GitHub:
    """Stands for http.client.HTTPSConnection: what is asked of whom, and an answer for it."""

    def __init__(self, answers):
        self.answers, self.asked, self.contexts = answers, [], []

    def __call__(self, host, timeout=None, context=None):
        hub = self
        hub.contexts.append((timeout, context))

        class Answer(io.BytesIO):
            status, where = 0, None

            def getheader(self, name):
                return self.where if name == "Location" else None

        class Connection:
            def request(self, method, path, headers=()):
                url = "https://" + host + path
                hub.asked.append((method, url, dict(headers)))
                got = hub.answers.get(url, (404, b"Not Found"))
                if isinstance(got, Exception):
                    raise got
                self.answer = Answer(got[1] if isinstance(got[1], bytes) else b"")
                self.answer.status, self.answer.where = got[0], got[1] if isinstance(got[1], str) else None

            def getresponse(self):
                return self.answer

            def close(self):
                pass
        return Connection()


class Fetching(OnAUnit):
    LATEST = "https://github.com/Guru-RF/SmartSPOT/releases/latest"
    TAG = "https://github.com/Guru-RF/SmartSPOT/releases/tag/v"
    FILES = "https://github.com/Guru-RF/SmartSPOT/releases/download/v"
    STORE = "https://release-assets.githubusercontent.com/github-production-release-asset/1/"

    def release(self, version=NEW, path=None):
        """GitHub with that release on it, as it was seen to answer in December 2026; path: and with this update."""
        self.hub = GitHub({self.LATEST: (302, self.TAG + version), self.TAG + version: (200, b"<!doctype html>")})
        if path:
            for name in (os.path.basename(path), os.path.basename(path) + ".sha256"):
                with open(os.path.join(os.path.dirname(path), name), "rb") as f:
                    self.hub.answers[self.STORE + name + "?sig=x&y=z"] = (200, f.read())
                self.hub.answers["%s%s/%s" % (self.FILES, version, name)] = (302, self.STORE + name + "?sig=x&y=z")
        patch = mock.patch.object(update.http.client, "HTTPSConnection", self.hub)
        patch.start()
        self.addCleanup(patch.stop)
        return self.hub

    def test_check_then_fetch_then_apply(self):
        env = self.unit()
        before = files_of(env, *OWN)
        path, files = build(self)
        hub = self.release(path=path)
        got = update.check(env)
        self.assertEqual((got["state"], got["version"]), ("available", NEW))
        self.assertFalse(any(url.endswith(".tar.xz") for _, url, _ in hub.asked), "it was downloaded before anybody said so")
        got = update.fetch(env, NEW)
        self.assertEqual((got["state"], files_of(env, *OWN)), ("ready", before))
        self.assertEqual(stat.S_IMODE(os.stat(env.p(update.STORE)).st_mode), 0o700)
        update.apply(env, NEW)
        for name, data in files.items():
            with open(env.p(blob.place(name)), "rb") as f:
                self.assertEqual(f.read(), data)
        # what GitHub was told: which file, and a name that every unit has
        self.assertEqual({(m, tuple(sorted(h.items()))) for m, _, h in hub.asked}, {("GET", (("Accept", "*/*"), ("User-Agent", "smartspot-setup")))})
        said = json.dumps(hub.asked)
        for word in ("ON0TST", "1.1.0", "0123456789abcdef"):
            self.assertNotIn(word, said)
        for timeout, context in hub.contexts:
            self.assertEqual((timeout, context.check_hostname, context.verify_mode), (30, True, update.ssl.CERT_REQUIRED))

    def test_nothing_newer_nothing_for_this_unit_or_nothing_at_all(self):
        env = self.unit()
        for version in ("1.1.0", "1.0.9"):
            self.release(version)
            got = update.check(env)
            self.assertEqual((got["state"], got["said"]), ("current", "The newest release is %s. There is nothing newer for this unit." % version))
        hub = self.release()                                    # newer, and without an update file: as 1.0.0 and 1.1.0 are
        got = update.check(env)
        self.assertEqual(got["state"], "without")
        self.assertIn("It needs a new SD card", got["said"])
        self.refused("has no update for this unit", update.fetch, env, NEW)
        hub.answers = {self.LATEST: (302, "https://github.com/Guru-RF/SmartSPOT/releases"), "https://github.com/Guru-RF/SmartSPOT/releases": (200, b"")}
        self.assertEqual(update.check(env)["said"], "There is no release yet.")

    def test_an_answer_that_leads_somewhere_else(self):
        env = self.unit()
        hub = self.release()
        for where in ("http://github.com/x", "https://evil.example/x", "https://github.com.evil.example/x", "https://evilgithub.com/", "https://github.com:8443/x", "https://user@github.com/x",
                      "file:///etc/passwd", "https://githubusercontent.com/x", "https://127.0.0.1/x", "ftp://github.com/x", "https://GITHUB.com@evil.example/"):
            hub.answers[self.LATEST] = (302, where)
            del hub.asked[:]
            self.refused("an address that is not GitHub's", update.check, env)
            self.assertEqual([url for _, url, _ in hub.asked], [self.LATEST], where)
        hub.answers[self.LATEST] = (302, self.LATEST)
        self.refused("from one address to the next", update.check, env)
        hub.answers[self.LATEST] = (302, None)
        self.refused("from one address to the next", update.check, env)
        for tag in ("https://github.com/Guru-RF/SmartSPOT/releases/tag/v1.2.0-rc1", "https://github.com/Guru-RF/SmartSPOT/releases/tag/nightly", "https://github.com/Guru-RF/SmartSPOT/releases/tag/v1.2.0%2F..%2Fx"):
            hub.answers.update({self.LATEST: (302, tag), tag: (200, b"")})
            self.assertEqual(update.check(env)["state"], "current", tag)

    def test_what_goes_wrong_on_the_way(self):
        env = self.unit()
        path, _ = build(self)
        hub = self.release(path=path)
        before, good = files_of(env, *OWN), dict(hub.answers)
        for what, words in ((OSError(errno.ENETUNREACH, "x"), "Is the unit on the internet?"), (TimeoutError(), "did not answer in time"),
                            (update.ssl.SSLCertVerificationError("x"), "Is the unit's clock right?"), (update.http.client.BadStatusLine("x"), "was not understood"),
                            ((500, b"x"), "GitHub says 500"), ((429, b"x"), "GitHub says 429")):
            hub.answers[self.LATEST] = what
            self.refused(words, update.check, env)
        hub.answers = dict(good)
        archive, listing = self.STORE + os.path.basename(path) + "?sig=x&y=z", self.STORE + os.path.basename(path) + ".sha256?sig=x&y=z"
        data = good[archive][1]
        for url, what, words in ((archive, (200, data[:-7]), "damaged on the way, or changed"), (archive, (200, data[:99] + b"!" + data[100:]), "damaged on the way, or changed"),
                                 (archive, (404, b"Not Found"), "damaged on the way, or changed"), (archive, (503, b""), "GitHub says 503"), (archive, TimeoutError(), "did not answer in time"),
                                 (listing, (200, b"<html>"), "not the list of sums"), (listing, (200, good[listing][1][:-9]), "list of sums"),
                                 (listing, (200, b"#" * (blob.MAX_LIST + 1)), "larger than one can be")):
            hub.answers = dict(good, **{url: what})
            self.refused(words, update.fetch, env, NEW)
            self.assertEqual((self.state(), files_of(env, *OWN)), ("failed", before))
            self.refused("There is no update on this unit", update.apply, env, NEW)
        hub.answers = dict(good)
        with mock.patch.object(blob, "MAX_ARCHIVE", len(data) - 1):
            self.refused("larger than one can be", update.fetch, env, NEW)
        with mock.patch.object(update, "LONGEST", -1):
            self.refused("too slowly", update.fetch, env, NEW)
        other, _ = build(self, "1.3.0")                          # a release that has the files of another one
        hub.answers.update({listing: (200, sums(other))})
        self.refused("That is an update to 1.3.0, and not to 1.2.0", update.fetch, env, NEW)
        self.refused("Version 1.0.0 is not newer", update.fetch, env, "1.0.0")
        for version in ("../../x", "1.2.0/../../x", "dev", ""):
            self.refused("no numbered version", update.fetch, env, version)
        hub.answers = dict(good)
        update.fetch(env, NEW)


# ---- one at a time ------------------------------------------------------------------------------------------------------------------------

def openssl(world):
    """A package of the system that has a newer version."""
    world.packages.update({"libssl3t64": ["3.5.1-1", "3.5.1-1+deb13u1", ""], "openssl": ["3.5.1-1", "3.5.1-1+deb13u1", ""], "zlib1g": ["1:1.3-1", "", ""],
                           "linux-image-rpi-v8": ["1:6.12.34-1+rpt1", "1:6.12.47-1+rpt1", "kept"]})


class OneAtATime(Applying):
    """(Applying's own tests are not run a second time: load_tests, below.)"""

    def setUp(self):
        patch = mock.patch.object(update, "MOMENT", 0.02)
        patch.start()
        self.addCleanup(patch.stop)

    def listed(self):
        openssl(self.world)
        return packages.check(self.env)["id"]

    def test_no_system_update_while_a_software_update_goes_on(self):
        env = self.unit()
        this = self.listed()
        self.ready()
        tried = []
        run = env.run

        def meanwhile(cmd, *a, **kw):                           # at every command that the apply runs: the shell's way in, and the page's
            if cmd[:1] == ["setpriv"] or cmd[:2] == ["systemctl", "daemon-reload"]:
                with mock.patch.object(env, "run", run):
                    did = list(self.world.apt_did)
                    for do, args in ((packages.check, ()), (packages.apply, (this,)), (update.ask, ("system-check", "")), (update.ask, ("system-apply", this)), (update.take, ("/x",)),
                                     (update.back, ())):
                        tried.append(self.refused("A software update is under way on this unit.", do, env, *args))
                    self.assertEqual(update.look(env, update.Versions(env))["busy"], "software")
                    self.assertEqual((self.world.apt_did, self.world.jobs_of), (did, {}), "the package tool was run")
            return run(cmd, *a, **kw)
        with mock.patch.object(env, "run", meanwhile):
            update.apply(env, NEW)
        self.assertEqual(len(tried), 3 * 6)
        self.assertEqual((self.state(), self.state("system"), update.under_way(env)), ("applied", "listed", ""))
        packages.apply(env, this)                                # and after it, it is done

    def test_no_software_update_while_a_system_update_goes_on(self):
        env = self.unit()
        this = self.listed()
        self.ready()
        before, tried = files_of(env, *OWN), []

        def meanwhile(step):
            for do, args in ((update.apply, (NEW,)), (update.check, ()), (update.fetch, (NEW,)), (update.take, ("/x",)), (update.back, ()), (update.ask, ("apply", NEW)), (update.ask, ("check", ""))):
                tried.append(self.refused("A system update is under way on this unit.", do, env, *args))
            self.assertEqual((files_of(env, *OWN), update.look(env, update.Versions(env))["busy"], self.world.jobs_of), (before, "system", {}), step)
        self.world.apt_then = meanwhile
        packages.apply(env, this)
        self.assertEqual(len(tried), 6 * 7)                      # configure, simulate, download, simulate, upgrade, clean
        self.world.apt_then = None
        self.assertEqual((self.state("system"), self.state(), update.under_way(env)), ("done", "ready", ""))
        update.apply(env, NEW)

    def test_what_a_journal_is_left_of_is_undone_by_nobody_while_something_goes_on(self):
        env = self.unit()
        with update.alone(env, "system"):
            os.makedirs(env.p(HERE))
            with open(env.p(HERE + "/journal.json"), "w", encoding="ascii") as f:
                f.write('{"from": "1.1.0", "to": "1.2.0", "files": []}')
            self.refused("A system update is under way", update.recover, env)
        self.assertEqual(update.recover(env)["state"], "undone")

    def test_from_the_page_the_second_one_is_refused_before_the_first_has_begun(self):
        env = self.unit()
        this = self.listed()
        self.ready()
        for first, of, second, of2, words in (("apply", NEW, "system-apply", this, "A software update"), ("system-apply", this, "apply", NEW, "A system update"),
                                              ("system-check", "", "apply", NEW, "A system update"), ("check", "", "system-check", "", "A software update")):
            notes = {k: update.noted(env, k) for k in update.KINDS}
            self.world.jobs_of.clear()
            self.world.units = {"smartspotd.service": "active"}
            update.ask(env, first, of)
            self.refused(words, update.ask, env, second, of2)
            self.refused(words, update.ask, env, first, of)
            self.assertEqual(list(self.world.jobs_of), ["smartspot-update-%s.service" % first])
            for k, n in notes.items():
                update.note(env, k, **{x: y for x, y in n.items() if x != "at"})

    def test_what_the_page_starts(self):
        env = self.unit()
        this = self.listed()
        self.ready()
        update.note(env, "software", state="available", version=NEW)
        seen = {}
        for do, of in (("check", ""), ("fetch", NEW), ("apply", NEW), ("system-check", ""), ("system-apply", this)):
            update.note(env, "software", state={"fetch": "available", "apply": "ready"}.get(do, "current"), version=NEW)
            update.note(env, "system", state="listed", id=this)
            update.ask(env, do, of)
            seen[do] = [c for c, _ in self.world.calls if c[0] == "systemd-run"][-1]
        helper = "/usr/local/sbin/smartspot-helper"
        self.assertEqual({do: c[c.index("--") + 1:] for do, c in seen.items()},
                         {"check": [helper, "update-check"], "fetch": [helper, "update-fetch", NEW], "apply": [helper, "update-apply", NEW],
                          "system-check": [helper, "system-check"], "system-apply": [helper, "system-apply", this]})
        self.assertEqual({do for do, c in seen.items() if "ExecStopPost=%s update-recover" % helper in c}, {"apply"}, "an apply that is killed is not undone")
        self.assertEqual({do for do, c in seen.items() if "KillMode=mixed" in c and "TimeoutStopSec=900" in c}, {"system-apply"}, "dpkg is killed when the unit goes down")
        for c in seen.values():
            self.assertEqual(c[:5][:4], ["systemd-run", "--quiet", "--collect", "--no-block"])

    def test_only_what_the_page_has_shown(self):
        env = self.unit()
        this = self.listed()
        for do, of in (("fetch", NEW), ("apply", NEW), ("apply", ""), ("fetch", ""), ("system-apply", ""), ("system-apply", "0" * 16)):
            self.refused("Check again first", update.ask, env, do, of)
        self.ready()
        for do, of in (("fetch", NEW), ("apply", "1.3.0"), ("apply", ""), ("apply", this)):
            self.refused("Check again first", update.ask, env, do, of)
        for do in ("", "back", "update-back", "recover", "take", "update-apply", "system-apply ", "x" * 16):
            with self.assertRaises(Refused):
                update.ask(env, do, NEW)
        self.assertEqual(self.world.jobs_of, {})
        self.world.units["smartspot-update-apply.service"] = "deactivating"      # it cannot be started: all is as before, and the page can try again
        self.refused("It could not be started: Failed to start transient service unit", update.ask, env, "apply", NEW)
        self.assertEqual((self.state(), update.under_way(env)), ("ready", ""))
        del self.world.units["smartspot-update-apply.service"]
        update.ask(env, "apply", NEW)

    def test_one_that_never_began_or_ended_without_a_word(self):
        env = self.unit()
        self.ready()
        update.ask(env, "apply", NEW)
        self.assertEqual((update.under_way(env), self.state()), ("software", "applying"))
        with mock.patch.object(update, "GRACE", 0):
            self.assertEqual((update.under_way(env), self.state()), ("", "failed"))
        update.note(env, "system", state="applying", begun=True)
        look = update.look(env, update.Versions(env))["system"]
        self.assertEqual(look["state"], "failed")
        self.assertIn("The next system update finishes what this one began", look["said"])

    def test_who_only_looks_is_in_nobodys_way(self):
        env = self.unit()
        fd = update._lock(env)                                    # pylint: disable=protected-access
        update.fcntl.flock(fd, update.fcntl.LOCK_EX)              # somebody has a look at it, for a moment
        with mock.patch.object(update, "MOMENT", 1.0), mock.patch.object(update.time, "sleep", lambda s: os.close(fd)):
            with update.alone(env, "system"):
                self.assertEqual(update.under_way(env), "system")


# ---- the packages of the system -----------------------------------------------------------------------------------------------------------

class System(OnAUnit):
    LIST = [["libssl3t64", "3.5.1-1", "3.5.1-1+deb13u1"], ["openssl", "3.5.1-1", "3.5.1-1+deb13u1"]]

    def unit(self, version=HAS, **kw):
        env = super().unit(version, **kw)
        openssl(self.world)
        return env

    def test_it_shows_what_would_change_and_changes_nothing(self):
        env = self.unit()
        was = json.dumps(self.world.packages)
        got = packages.check(env)
        self.assertEqual((got["state"], got["packages"], got["kept"]), ("listed", self.LIST, ["linux-image-rpi-v8"]))
        self.assertIn("2 packages can be updated. Nothing has changed yet.", got["said"])
        self.assertEqual((json.dumps(self.world.packages), self.world.apt_did), (was, ["update", "simulate"]))
        look = update.look(env, update.Versions(env))["system"]
        self.assertEqual((look["packages"], look["kept"], look["id"]), (self.LIST, ["linux-image-rpi-v8"], got["id"]))

    def test_what_was_shown_is_what_is_installed(self):
        env = self.unit()
        files = files_of(env, *OWN)
        got = packages.apply(env, packages.check(env)["id"])
        self.assertEqual((got["state"], got["packages"]), ("done", self.LIST))
        self.assertIn("Restart", got["said"])
        self.assertEqual(self.world.apt_did, ["update", "simulate", "configure", "simulate", "download", "simulate", "upgrade", "clean"])
        self.assertEqual({n: p[0] for n, p in self.world.packages.items()}, {"libssl3t64": "3.5.1-1+deb13u1", "openssl": "3.5.1-1+deb13u1", "zlib1g": "1:1.3-1", "linux-image-rpi-v8": "1:6.12.34-1+rpt1"})
        self.assertEqual(files_of(env, *OWN), files, "the SmartSPOT program was touched")
        self.assertEqual(packages.check(env)["state"], "current")

    def test_another_list_by_now_is_shown_and_not_installed(self):
        env = self.unit()
        this = packages.check(env)["id"]
        self.world.packages["zlib1g"][1] = "1:1.3-2"
        was = json.dumps(self.world.packages)
        got = packages.apply(env, this)
        self.assertEqual((got["state"], len(got["packages"]), json.dumps(self.world.packages)), ("listed", 3, was))
        self.assertIn("nothing was installed", got["said"])
        self.assertNotIn("upgrade", self.world.apt_did)
        self.assertNotEqual(got["id"], this)
        self.assertEqual(packages.apply(env, got["id"])["state"], "done")
        for bad in ("", "x", "0" * 16):                         # no yes to anything
            self.world.packages["openssl"][1] = "9"
            self.assertEqual(packages.apply(env, bad)["state"], "listed")

    def test_and_so_is_one_that_changes_while_the_packages_are_fetched(self):
        env = self.unit()
        this = packages.check(env)["id"]

        def then(step):                                         # the system's own timer fetches newer lists
            if step == "download":
                self.world.packages["openssl"][1] = "3.5.1-1+deb13u2"
        self.world.apt_then = then
        got = packages.apply(env, this)
        self.assertEqual((got["state"], [p[2] for p in got["packages"]]), ("listed", ["3.5.1-1+deb13u1", "3.5.1-1+deb13u2"]))
        self.assertIn("nothing was installed", got["said"])
        self.assertNotIn("upgrade", self.world.apt_did)
        self.assertEqual(packages.apply(env, got["id"])["state"], "done")

    def test_nothing_comes_or_goes(self):
        for how in ("adds", "removes"):
            env = self.unit()
            self.world.packages["openssl"][2] = how
            was = json.dumps(self.world.packages)
            self.refused("would add or remove packages", packages.check, env)
            self.refused("would add or remove packages", packages.apply, env, packages.ident(self.LIST))
            self.assertEqual((json.dumps(self.world.packages), self.state("system")), (was, "failed"))

    def test_the_words_the_package_tool_is_given(self):
        env = self.unit()
        packages.apply(env, packages.check(env)["id"])
        calls = [c for c, _ in self.world.calls if c[0] == "env"]
        self.assertEqual(len(calls), 8)
        for c in calls:
            self.assertEqual(c[:2], ["env", "DEBIAN_FRONTEND=noninteractive"], "a package could ask a question that nobody sees")
            for word in ("full-upgrade", "dist-upgrade", "autoremove", "--purge", "--force-yes", "--allow-unauthenticated", "--allow-downgrades", "--allow-remove-essential", "install"):
                self.assertNotIn(word, c)
            if "apt-get" in c:
                self.assertIn("--no-remove", c)
                self.assertIn("Dpkg::Options::=--force-confold", c)
                self.assertIn("Dpkg::Options::=--force-confdef", c)
            else:
                self.assertEqual(c[2:], ["dpkg", "--force-confdef", "--force-confold", "--configure", "-a"])
        self.assertEqual([c[-1] for c in calls], ["--error-on=any", "upgrade", "-a", "upgrade", "upgrade", "upgrade", "upgrade", "clean"])
        for n in (1, 3, 5):
            self.assertIn("-s", calls[n])
        self.assertIn("--download-only", calls[4])
        self.assertIn("--no-download", calls[6])

    def test_what_an_earlier_one_left_half_done(self):
        env = self.unit()
        self.world.half = ["openssh-server"]
        got = packages.check(env)
        self.assertEqual((got["state"], got["packages"]), ("listed", self.LIST))
        self.assertIn("An earlier update was not finished (openssh-server). That is done first.", got["said"])
        self.assertEqual((packages.apply(env, got["id"])["state"], self.world.half), ("done", []))
        self.world.half = ["openssh-server"]                    # and when there is nothing else to do
        got = packages.check(env)
        self.assertEqual((got["state"], got["packages"]), ("listed", []))
        self.assertEqual(got["said"], "An earlier update was not finished (openssh-server). That is done first, and there is nothing else to update.")
        self.assertTrue(got["id"])
        update.ask(env, "system-apply", got["id"])
        got = packages.apply(env, got["id"])
        self.assertEqual((got["state"], self.world.half), ("done", []))
        self.assertIn("What an earlier update left half done is finished", got["said"])

    def test_what_fails(self):
        for step, words, after in (("update", "The lists of packages could not be fetched: Failed to fetch http://deb.debian.org", []),
                                   ("simulate", "The packages could not be looked at: ", ["update"]), ("configure", "left half done could not be finished: ", None),
                                   ("download", "The packages could not be fetched: ", None), ("upgrade", "Do the system update once more", None)):
            env = self.unit()
            this = packages.ident(self.LIST)
            self.world.apt_fails[step] = (100, "W: something\nE: Failed to fetch http://deb.debian.org/debian/x  404  Not Found\nE: Some index files failed\n")
            text = self.refused(words, *((packages.check, env) if after is not None else (packages.apply, env, this)))
            self.assertIn("404", text)
            self.assertNotIn("\n", text)
            self.assertEqual((self.state("system"), "openssl" in self.world.packages and self.world.packages["openssl"][0]), ("failed", "3.5.1-1"))
            if after is not None:
                self.assertEqual(self.world.apt_did, after)
            self.world.apt_fails.clear()
            self.assertEqual(packages.apply(env, packages.check(env)["id"])["state"], "done", "and then it works")

    def test_a_unit_that_goes_down_meanwhile_waits_for_dpkg(self):
        killed = []

        def was(_sig, _frame):                                    # in place of the end of this program
            killed.append(1)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, was))
        for step in ("configure", "upgrade"):
            env = self.unit()
            this = packages.check(env)["id"]
            ended = []

            def told(now, step=step, ended=ended):
                if now == step:
                    os.kill(os.getpid(), signal.SIGTERM)          # systemd stops the unit this runs in: only this program is told
                    ended.append(now)                             # dpkg goes on
            self.world.apt_then = told
            self.refused("stopped before its end", packages.apply, env, this)
            self.assertEqual((ended, self.world.apt_did[-1], signal.getsignal(signal.SIGTERM), killed), ([step], step, was, []))

    def test_a_long_list(self):
        env = self.unit()
        for i in range(400):
            self.world.packages["lib%03d" % i] = ["1", "2", "kept" if i % 3 == 0 else ""]
        got = packages.check(env)
        self.assertEqual((len(got["packages"]), len(got["kept"])), (266 + 2, 134 + 1))
        self.assertEqual(update.look(env, update.Versions(env))["system"]["packages"], got["packages"])


# ---- asked by the pages, and in a shell ------------------------------------------------------------------------------------------------------

class Asked(OnAUnit):
    def bench(self, new=False):
        """A unit with its controller; new: a card that nobody has set up."""
        b = Bench(self, callsign="N0CALL" if new else "ON0TST-HS")
        card(b.env, b.world, running=not new)
        if new:
            with open(b.env.p(factory.MARKER), "w", encoding="ascii") as f:
                f.write(factory.TEXT)
            os.chmod(b.env.p(factory.MARKER), 0o644)
        self.env, self.world = b.env, b.world
        return b.boot()

    def test_the_two_requests(self):
        b = self.bench()
        got = b.ask({"op": "update-get"})
        self.assertEqual(sorted(got), ["busy", "installed", "ok", "restart", "running", "software", "system"])
        self.assertEqual((got["running"], got["installed"], got["restart"], got["busy"]), (HAS, HAS, False, ""))
        self.assertEqual((got["software"], got["system"]), ({"state": "", "version": "", "said": ""}, {"state": "", "version": "", "said": "", "packages": [], "kept": [], "id": ""}))
        self.assertEqual(b.ask({"op": "update-do", "do": "check", "of": ""}), {"ok": True})
        self.assertEqual(b.world.jobs_of, {"smartspot-update-check.service": ["/usr/local/sbin/smartspot-helper", "update-check"]})
        got = b.ask({"op": "update-do", "do": "system-check", "of": ""})
        self.assertEqual((got["ok"], got["error"]), (False, "A software update is under way on this unit. Wait until it has ended."))
        for bad in ({}, {"do": "check"}, {"of": ""}, {"do": "check", "of": 1}, {"do": ["check"], "of": ""}, {"do": "x" * 17, "of": ""}, {"do": "check", "of": "x" * 41}, {"do": "back", "of": ""}):
            self.assertFalse(b.ask(dict({"op": "update-do"}, **bad))["ok"], bad)
        self.assertEqual(len(b.world.jobs_of), 1)

    def test_the_program_is_not_asked_at_every_look(self):
        b = self.bench()
        for _ in range(5):
            b.ask({"op": "update-get"})
        asked = [c for c, _ in b.world.calls if c[0].endswith(("/exe", "/smartspotd"))]
        self.assertEqual(len(asked), 2)

    def test_to_look_leaves_a_new_card_a_new_card_and_to_begin_does_not(self):
        b = self.bench(new=True)
        b.ask({"op": "update-get"})
        self.assertTrue(os.path.exists(b.env.p(factory.MARKER)))
        b.ask({"op": "update-do", "do": "x", "of": ""})
        self.assertTrue(os.path.exists(b.env.p(factory.MARKER)), "a request that was refused did something")
        b.ask({"op": "update-do", "do": "check", "of": ""})
        self.assertFalse(os.path.exists(b.env.p(factory.MARKER)))

    def shell(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.inner(self.env, args[0], list(args[1:]), None)
        return out.getvalue()

    def test_in_a_shell(self):
        env = self.unit()
        openssl(self.world)
        path, files = build(self)
        umask = os.umask(0o077)
        self.addCleanup(os.umask, umask)
        self.assertEqual(self.shell("update-take", path), "Version 1.2.0 is on this unit and was checked. Nothing that runs has changed yet.\n")
        self.assertEqual(self.shell("update-apply", NEW), "Version 1.2.0 is in place. Restart this unit to run it.\n")
        for name in files:
            self.assertEqual(stat.S_IMODE(os.stat(env.p(blob.place(name))).st_mode) & 0o444, 0o444, "nobody but root can read " + name)
        self.assertEqual(self.shell("update-back"), "Version 1.1.0 is in place again. Restart this unit to run it.\n")
        self.assertEqual(self.shell("update-recover"), "")
        text = self.shell("system-check")
        this = packages.ident(System.LIST)
        self.assertEqual(text, "2 packages can be updated. Nothing has changed yet.\n  libssl3t64  3.5.1-1 -> 3.5.1-1+deb13u1\n  openssl  3.5.1-1 -> 3.5.1-1+deb13u1\n"
                               "These stay as they are: linux-image-rpi-v8\nTo update them: smartspot-helper system-apply %s\n" % this)
        self.assertIn("2 packages are updated.", self.shell("system-apply", this))
        for args in (("update-check", "x"), ("update-fetch",), ("update-apply",), ("update-apply", "1", "2"), ("update-take",), ("system-apply",), ("update-back", "x")):
            with self.assertRaises(Refused) as r:
                cli.inner(env, args[0], list(args[1:]), None)
            self.assertIn("usage: " + args[0], str(r.exception))
        for cmd in ("update-check", "update-fetch", "update-take", "update-apply", "update-back", "system-check", "system-apply"):
            self.assertIn(cmd, cli.COMMANDS)
            self.assertNotIn(cmd, cli.UNLISTED)
            self.assertIn("    " + cmd, cli.__doc__)
        self.assertIn("update-recover", cli.UNLISTED)


# ---- the pages ----------------------------------------------------------------------------------------------------------------------------------

@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    UPDATE = "/dashboard/update"
    guest_unit = test_dash.Guest.guest_unit             # its hotspot program says hello, as the real one does

    def card_unit(self, b=None):
        b = b or self.unit()
        shutil.rmtree(b.env.p(test_dash.WEB))
        card(b.env, b.world)
        openssl(b.world)
        self.before = files_of(b.env, *OWN)
        return b

    def get(self, cookie=None, **kw):
        status, headers, text = self.http("GET", self.UPDATE, cookie=cookie, **kw)
        return status, headers, (json.loads(text) if text.startswith("{") else text)

    def post(self, cookie, op, of="", token=None, **kw):
        if token is None:
            token = self.get(cookie)[2]["token"]
        status, _, text = self.http("POST", self.UPDATE, {"token": token, "op": op, "of": of}, cookie=cookie, **kw)
        return status, (json.loads(text) if text.startswith("{") else text)

    def begun(self):
        """What was started in a unit of its own, and is under way there: the test does it, and it has ended."""
        jobs = {u: a for u, a in self.b.world.jobs_of.items() if u.startswith("smartspot-update-")}
        self.b.world.jobs_of.clear()
        for unit, argv in jobs.items():
            with contextlib.suppress(Refused), contextlib.redirect_stdout(io.StringIO()):
                cli.inner(self.b.env, argv[1], argv[2:], None)
            del self.b.world.units[unit]
        return [a[1:] for a in jobs.values()]

    def untouched(self, why=""):
        self.assertEqual(files_of(self.b.env, *OWN), self.before, why)
        self.assertEqual([c for c, _ in self.b.world.calls if c[0] in ("systemd-run", "env", "setpriv")], [], why)
        self.assertEqual((self.b.world.jobs_of, self.b.world.apt_did), ({}, []), why)

    def test_a_guest_sees_the_version_and_cannot_apply(self):
        self.card_unit(self.guest_unit())
        self.assertTrue(test_dash.wait(lambda: self.get()[2].get("running")), "a guest is not told which version runs")
        status, headers, got = self.get()
        self.assertEqual((status, headers["content-type"], headers.get("cache-control")), (200, "application/json", "no-store"))
        self.assertEqual(got, {"ok": True, "running": "stand-in"}, "a guest is told more than which version runs")
        # an update lies there, checked, and a list of packages was shown to somebody: all it takes is somebody who is signed in
        path, _ = build(self)
        update.take(self.b.env, path)
        this = packages.check(self.b.env)["id"]
        del self.b.world.calls[:], self.b.world.apt_did[:]
        self.assertEqual(self.get()[2], {"ok": True, "running": "stand-in"})
        steps_ = (("check", ""), ("fetch", NEW), ("apply", NEW), ("system-check", ""), ("system-apply", this))
        for token in ("", "x" * 32, self.token()):
            for cookie in (None, "smartspot_setup=" + "A" * 32):
                for op, of in steps_:
                    self.assertEqual(self.post(cookie, op, of, token)[0], 403, "%s by nobody" % op)
                    self.assertEqual(self.get(cookie)[2], {"ok": True, "running": "stand-in"})
        self.untouched("a guest has done something")
        self.assertEqual(update.look(self.b.env, update.Versions(self.b.env))["software"]["state"], "ready")
        # and that somebody does it
        cookie = self.sign_in()
        self.assertEqual(self.post(cookie, "apply", NEW), (200, {"ok": True}))
        self.assertEqual(self.begun(), [["update-apply", NEW]])
        self.assertEqual(self.get()[2], {"ok": True, "running": "stand-in"})

    def test_signed_in_checked_downloaded_and_applied(self):
        b = self.card_unit()
        path, files = build(self)
        with open(path, "rb") as f:
            archive = f.read()
        web = mock.Mock(newest=lambda: NEW, sums=lambda version, arch: sums(path), archive=lambda want: [archive])
        cookie = self.sign_in()
        with mock.patch.object(update, "Web", lambda: web):
            status, headers, got = self.get(cookie)
            self.assertEqual((status, headers["content-type"], headers.get("cache-control")), (200, "application/json", "no-store"))
            self.assertEqual(sorted(got), ["busy", "installed", "ok", "restart", "running", "software", "system", "token"])
            self.assertEqual((got["running"], got["installed"], got["restart"], got["software"]["state"]), (HAS, HAS, False, ""))
            for op, of, doing, then, argv in (("check", "", "checking", "available", ["update-check"]), ("fetch", NEW, "fetching", "ready", ["update-fetch", NEW]),
                                              ("apply", NEW, "applying", "applied", ["update-apply", NEW])):
                self.assertEqual(files_of(b.env, *OWN), self.before)
                self.assertEqual(self.post(cookie, op, of), (200, {"ok": True}))
                got = self.get(cookie)[2]
                self.assertEqual((got["busy"], got["software"]["state"]), ("software", doing))
                status, ans = self.post(cookie, "system-check")
                self.assertEqual((status, ans), (400, {"ok": False, "error": "A software update is under way on this unit. Wait until it has ended."}))
                self.assertEqual(self.begun(), [argv])
                got = self.get(cookie)[2]
                self.assertEqual((got["busy"], got["software"]["state"], got["software"]["version"]), ("", then, NEW))
        self.assertEqual((got["running"], got["installed"], got["restart"]), (HAS, NEW, True))
        for name, data in files.items():
            with open(b.env.p(blob.place(name)), "rb") as f:
                self.assertEqual(f.read(), data)
        # the pages give out the new files, those that they have no list of as well; and nothing was said to the hotspot program or done to it
        for name in ("", "app.js", "style.css", "update.js", "update.css"):
            status, headers, text = self.http("GET", "/dashboard/" + name)
            self.assertEqual((status, text.encode()), (200, files["share/smartspotd/web/" + (name or "index.html")]), name)
            self.assertEqual(headers["content-type"], {"": "text/html", "js": "text/javascript", "ss": "text/css"}[name[-2:]] + "; charset=utf-8")
        self.assertEqual((self.backend.passed_on(), b.events("start smartspotd.service")), ([], []))

    def test_signed_in_the_packages_are_shown_and_then_updated(self):
        self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.post(cookie, "system-check"), (200, {"ok": True}))
        self.assertEqual(self.begun(), [["system-check"]])
        got = self.get(cookie)[2]["system"]
        self.assertEqual((got["state"], got["packages"], got["kept"]), ("listed", System.LIST, ["linux-image-rpi-v8"]))
        self.assertNotIn("upgrade", self.b.world.apt_did)
        self.assertEqual(self.post(cookie, "system-apply", "0" * 16)[0], 400)
        self.assertEqual(self.post(cookie, "system-apply", got["id"]), (200, {"ok": True}))
        status, ans = self.post(cookie, "check")
        self.assertEqual((status, ans), (400, {"ok": False, "error": "A system update is under way on this unit. Wait until it has ended."}))
        self.assertEqual(self.begun(), [["system-apply", got["id"]]])
        self.assertEqual((self.get(cookie)[2]["system"]["state"], files_of(self.b.env, *OWN)), ("done", self.before))

    def test_a_form_of_another_site_an_old_page_or_a_session_that_is_over(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.post(cookie, "check", "", token, headers=(("Origin", origin),))[0], 403, origin)
            self.assertEqual(self.get(cookie, headers=(("Origin", origin),))[0], 403, origin)
            self.assertEqual(self.get(headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.post(cookie, "check", "", token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.get(cookie, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.post(cookie, "check", "", token, host="evil.example")[0], 403)
        self.assertEqual(self.get(cookie, host="evil.example")[0], 421)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.post(cookie, "check", "", bad)[0], 403, "token %r" % bad[:6])
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual((sorted(self.get(cookie)[2]), self.post(cookie, "check", "", token)[0]), (["ok", "running"], 403))
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self.skew = portal_idle() + 5
        self.assertEqual((sorted(self.get(cookie)[2]), self.post(cookie, "check", "", token)[0]), (["ok", "running"], 403), "a session nobody used for that long")
        self.untouched()

    def test_only_these_steps_and_only_well_formed(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        asked, ask = [], portal.ask
        patch = mock.patch.object(portal, "ask", lambda env, req, *a, **kw: asked.append(req) or ask(env, req, *a, **kw))
        patch.start()
        self.addCleanup(patch.stop)
        for op, of in (("", ""), ("back", ""), ("recover", ""), ("take", "/etc/passwd"), ("update-check", ""), ("apply", "x" * 41), ("apply", NEW), ("apply", ""), ("fetch", NEW), ("fetch", "../x"),
                       ("system-apply", ""), ("system-apply", "0" * 16), ("CHECK", ""), ("check ", "")):
            status, ans = self.post(cookie, op, of, token)
            self.assertEqual((status, ans.get("ok")), (400, False), "%s %r" % (op, of))
            self.assertIsInstance(ans.get("error"), str)
        self.assertEqual([(r["do"], r["of"]) for r in asked if r["op"] == "update-do"],
                         [("apply", NEW), ("apply", ""), ("fetch", NEW), ("fetch", "../x"), ("system-apply", ""), ("system-apply", "0" * 16)], "what is no step at all is passed on")
        for path in ("/dashboard/update/", "/dashboard/updates", "/dashboard/update.json", "/dashboard/update/x"):
            self.assertIn(self.http("GET", path, cookie=cookie)[0], (403, 404), path)
            self.assertIn(self.http("POST", path, {"token": token, "op": "check", "of": ""}, cookie=cookie)[0], (403, 404), path)
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertNotEqual(self.http(method, self.UPDATE, cookie=cookie)[0], 200, method)
        self.untouched()

    def test_the_setup_network_has_no_updates(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        card(b.env, b.world, running=False)
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        token = self.token(address="ap")
        status, headers, text = self.http("GET", self.UPDATE, address="ap")
        self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""))
        self.assertIn(self.http("POST", self.UPDATE, {"token": token, "op": "check", "of": ""}, address="ap")[0], (403, 404))
        self.assertEqual({u for u in b.world.jobs_of if "update" in u}, set())

    def test_when_the_controller_does_not_answer(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self._stop_controller()
        self.assertEqual(self.get(cookie)[0], 503)
        status, ans = self.post(cookie, "check", "", token)
        self.assertEqual((status, ans["ok"]), (503, False))
        self.assertEqual(sorted(self.get()[2]), ["ok", "running"], "a guest is answered without it")

    def test_the_other_files_beside_the_page(self):
        b = self.card_unit()
        web = b.env.p(test_dash.WEB)
        for name in ("secret.txt", "x.js.bak", ".hidden.js", "UPPER.js", "x.html"):
            with open(os.path.join(web, name), "w", encoding="ascii") as f:
                f.write("made-up")
        os.symlink("/etc/hostname", web + "/link.js")
        os.mkdir(web + "/dir.js")
        with open(web + "/large.js", "wb") as f:
            f.truncate(dash.MAX_FILE + 1)
        for name in ("secret.txt", "x.js.bak", ".hidden.js", "UPPER.js", "x.html", "link.js", "dir.js", "large.js", "index.html", "none.js", "..%2Fapp.js", "web/app.js", "a" * 60 + ".js"):
            self.assertIn(self.http("GET", "/dashboard/" + name)[0], (400, 404), name)
        self.assertEqual(self.http("GET", "/dashboard/update.js")[0], 200)


# ---- the files of the dashboard, and the unit that undoes ---------------------------------------------------------------------------------------

class Page(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(SRC, name), encoding="utf-8") as f:
            return f.read()

    def test_one_marked_block_in_the_page(self):
        page = self.read("web/index.html")
        self.assertEqual((page.count("<!-- software-update -->"), page.count("<!-- /software-update -->")), (1, 1))
        block = page.split("<!-- software-update -->")[1].split("<!-- /software-update -->")[0]
        self.assertEqual([line.strip() for line in block.strip().splitlines()],
                         ['<button class="tab" data-page="update">Update</button>', '<link rel="stylesheet" href="update.css">', '<script src="update.js" defer></script>'])
        rest = page.replace(block, "")
        self.assertNotIn("update.js", rest)
        self.assertNotIn('data-page="update"', rest)
        nav = page.split('<nav class="tabs" aria-label="Dashboard">')[1].split("</nav>")[0]
        self.assertIn(block, nav)

    def test_the_script_of_the_tab(self):
        js, css = self.read("web/update.js"), self.read("web/update.css")
        for word in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "eval(", "localStorage", "sessionStorage", "http://", "https://", "WebSocket"):
            self.assertNotIn(word, js)
        for word in ("http://", "https://", "url(", "@import"):
            self.assertNotIn(word, css)
        self.assertEqual(js.count("fetch("), 2, "one place that asks, and one that sends")
        self.assertIn("sudo smartspot-helper update-back", js, "the help does not say how to go back")
        self.assertIn("/dashboard/signin", js)
        for op in update.JOBS:
            self.assertEqual(js.count("'%s'" % op), 1, op)

    def test_the_unit_that_undoes_at_a_start(self):
        lines = self.read("image/systemd/smartspot-update-recover.service").splitlines()
        for want in ("ConditionPathExists=" + update.JOURNAL, "Before=smartspotd.service smartspot-setup.service", "Type=oneshot",
                     "ExecStart=/usr/local/lib/smartspot-setup/bin/smartspot-helper update-recover", "WantedBy=multi-user.target smartspotd.service"):
            self.assertIn(want, lines)
        self.assertIn("enable smartspot-update-recover.service", self.read("image/etc/smartspot.preset").splitlines())
        build_ = self.read("image/customize.sh")
        self.assertEqual(build_.count("smartspot-update-recover.service"), 3, "installed, switched on, and looked at")
        with open(os.path.join(SRC, "image/setup/bin/smartspot-helper"), encoding="utf-8") as f:
            self.assertTrue(f.readline().startswith("#!/usr/bin/python3"))

    def test_the_place_of_the_files_is_the_one_of_make_install(self):
        make = self.read("Makefile")
        self.assertIn("PREFIX  ?= " + blob.PREFIX, re.sub(r"PREFIX\s+\?=", "PREFIX  ?=", make))
        self.assertIn("$(DESTDIR)" + blob.UNIT_HOME, make)
        self.assertIn("$(DESTDIR)$(PREFIX)/" + blob.PROGRAM, make)
        self.assertIn("$(DESTDIR)$(PREFIX)/share/smartspotd/web/", make)
        self.assertEqual(dash.WEB_ROOT, os.path.dirname(blob.PREFIX + "/" + blob.INDEX))

    def test_release_requires_the_update_from_the_images_run(self):
        images = self.read(".github/workflows/images.yml")
        self.assertIn("program-tests release-update", images)
        self.assertIn("name: update-${{ env.VERSION }}-arm64", images)
        release = self.read(".github/workflows/release.yml").split("  publish:")[1].split("gh release create")[0]
        download = release.split("name: update-${{ inputs.version }}-arm64")[1].split("- name:")[0]
        self.assertIn("run-id: ${{ inputs.run_id }}", download)
        self.assertIn("digest-mismatch: error", download)
        self.assertIn("tools/update_blob.py --check-release", release)
        self.assertIn('cp "$update/$name" "$update/$name.sha256" "$SMARTSPOT_SCRATCH/assets/"', release)


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in (Versions, Blob, Builder, Applying, Fetching, System, Asked, Pages, Page):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(OneAtATime(name) for name in loader.getTestCaseNames(OneAtATime) if name not in loader.getTestCaseNames(Applying))
    return suite


if __name__ == "__main__":
    unittest.main(verbosity=2)
