#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""update_test.py: the software update from one end to the other (docs/UPDATE.md). `make update-blob` makes one out of this tree, it is looked through,
refused when anything is wrong with it, and put on a unit that is a directory.

    python3 -I -B tests/update/update_test.py             (make test-update) with a stand-in for the program, compiled here: any machine with make,
                                                          a C compiler and Python 3.11 can run it
    python3 -I -B tests/update/update_test.py ARCHIVE     the same with one that `make update-blob` has made with the program itself, for this machine

All of it happens in a directory of its own. The unit is one in there: its /usr/local, its /etc, its /run; its systemctl and its setpriv are stand-ins
that lie in it as well. What this program itself opens to write, makes, moves or removes anywhere else ends it at once (Outside, below), and this
machine's own /usr/local and /etc/systemd/system are looked at before and after.

Who may ask a unit for any of it, and that a guest may not: image/tests/test_update.py (Pages) and tests/web/update_test.js.
"""
import hashlib
import io
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import traceback
import unittest
from unittest import mock

TREE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
sys.path.insert(0, os.path.join(TREE, "image", "setup"))
from smartspot_setup import blob, update                # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.env import Env                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused            # noqa: E402  pylint: disable=wrong-import-position

GIVEN = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and sys.argv[1].endswith(".tar.xz") else ""
HAS, OLDER, NEW = "1.1.0", "1.0.9", "1.2.0"             # what the unit has, and two updates
CONF = "/etc/smartspotd/smartspotd.conf"
STAND_IN = r"""
/* Says of itself what the hotspot program says (src/main.c, -C), and does nothing else. */
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    const char *conf = "";
    for (int i = 1; i + 1 < argc; i++) if (!strcmp(argv[i], "-c")) conf = argv[i + 1];
    printf("smartspotd %s: this program starts with %s\n", VERSION, conf);
    return 0;
}
"""
SETPRIV = '#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'
SYSTEMCTL = '#!/bin/sh\necho "$*" >>"${0%/bin/systemctl}/systemctl.log"\n[ "$1" != show ] || printf "LoadState=loaded\\nMainPID=4242\\n"\n'

WORK = os.path.realpath(tempfile.mkdtemp(prefix="smartspot-update-test-"))


# ---- nothing outside of WORK ------------------------------------------------------------------------------------------------------------

class Outside(BaseException):
    """This program was about to change something that is not its own."""


def _guard(event, args):
    if event == "open":
        path, flags = args[0], args[2]
        paths = [path] if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND) else []
    elif event in ("os.rename", "os.link", "os.symlink"):
        paths = args[:2] if event != "os.symlink" else args[1:2]
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod", "os.chown", "os.utime"):
        paths = args[:1]
    else:
        return
    dirs = [a for a in args[1:] if isinstance(a, int) and a > 2] if event in ("os.remove", "os.rmdir") else []       # (shutil.rmtree: a name in an open directory)
    for path in paths:
        if isinstance(path, int) or path is None:                # a file that is open already
            continue
        path = os.fsdecode(path)
        if dirs and not os.path.isabs(path):
            path = os.path.join(os.readlink("/proc/self/fd/%d" % dirs[0]), path)
        whole = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))), os.path.basename(path))
        if not whole.startswith(WORK + "/") and whole not in (WORK, "/dev/null"):
            raise Outside("%s %s" % (event, whole))


def this_machine():
    """Every name under this machine's own places of the program and its unit file, with what a change of it would change."""
    out = {}
    for top in ("/usr/local", "/etc/systemd/system"):
        for d, dirs, files in os.walk(top):
            for n in dirs + files + ["."]:
                st = os.lstat(os.path.join(d, n))
                out[os.path.join(d, n)] = (st.st_mode, st.st_uid, st.st_size, st.st_mtime_ns, st.st_ino)
    return out


# ---- the updates, made once -----------------------------------------------------------------------------------------------------------------

def program(version):
    """A stand-in for the program, for this machine."""
    path = os.path.join(WORK, "smartspotd-" + version)
    if not os.path.exists(path):
        with open(path + ".c", "w", encoding="ascii") as f:
            f.write(STAND_IN)
        subprocess.run([os.environ.get("CC", "cc"), "-DVERSION=\"%s\"" % version, "-o", path, path + ".c"], check=True, stdin=subprocess.DEVNULL)
    return path


def make_update(version, **more):
    """`make update-blob` on this tree, with the stand-in instead of the program and without its libraries. (its exit status, what it says, the directory)"""
    out = os.path.join(WORK, "out-" + version)
    args = dict({"SRC": "", "BIN": program(version), "CC": "true", "PKG_CONFIG": "true", "VOCODER_BACKEND": "none", "VERSION": version, "UPDATE_OUT": out}, **more)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "MFLAGS", "SOURCE_DATE_EPOCH"))}
    r = subprocess.run(["make", "-C", TREE, "update-blob"] + ["%s=%s" % x for x in args.items()], env=dict(env, TMPDIR=WORK, LC_ALL="C"),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    return r.returncode, r.stdout, out


def made(version):
    """The archive of that version."""
    path = os.path.join(WORK, "out-" + version, blob.name_of(version, blob.arch_here()))
    if not os.path.exists(path):
        rc, said, _ = make_update(version)
        if rc != 0:
            raise RuntimeError("make update-blob: %d\n%s" % (rc, said))
    return path


def good():
    return GIVEN or made(NEW)


def sums(path):
    with open(path + ".sha256", "rb") as f:
        return f.read()


def contents(path):
    """{name: bytes} of an archive."""
    out = {}
    blob.look(path, blob.read(sums(path)), out.__setitem__)
    return out


def forged(files, version, more, listed=True):
    """An update with more members than files, with every sum right: nothing but their names is wrong."""
    top = tempfile.mkdtemp(dir=WORK)
    path = os.path.join(top, blob.name_of(version, blob.arch_here()))
    with tarfile.open(path, "w:xz", preset=0) as tar:
        for name, data in [*files.items(), *more.items()]:
            m = tarfile.TarInfo(name)
            m.size = len(data)
            tar.addfile(m, io.BytesIO(data))
    with open(path, "rb") as f:
        lines = ["# SmartSPOT software update, format 1", "# version " + version, "# arch " + blob.arch_here(), "%s  %s" % (hashlib.sha256(f.read()).hexdigest(), os.path.basename(path))]
    lines += ["%s  %s" % (hashlib.sha256(d).hexdigest(), n) for n, d in dict(files, **(more if listed else {})).items()]
    with open(path + ".sha256", "w", encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
    return path


# ---- a unit ---------------------------------------------------------------------------------------------------------------------------------------

def a_unit(version=HAS):
    """A directory with that version of the program where `make install` has it, and running."""
    root = tempfile.mkdtemp(dir=WORK, prefix="unit-")
    files = contents(made(OLDER))
    with open(program(version), "rb") as f:
        files[blob.PROGRAM] = f.read()
    for name, data in files.items():
        path = root + blob.place(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if name == blob.PROGRAM else data + b"\n/* the one from before */\n")
        os.chmod(path, 0o755 if name == blob.PROGRAM else 0o644)
    for d in ("bin", "proc/4242", "run", "var/lib/smartspot-setup", "etc/smartspotd"):
        os.makedirs(os.path.join(root, d))
    for name, text in (("setpriv", SETPRIV), ("systemctl", SYSTEMCTL)):
        with open(os.path.join(root, "bin", name), "w", encoding="ascii") as f:
            f.write(text)
        os.chmod(os.path.join(root, "bin", name), 0o755)
    with open(os.path.join(TREE, "config/smartspotd.conf.example"), encoding="utf-8") as f:
        conf, n = re.subn(r"(?m)^(callsign\s*=\s*)\S+", r"\1ON0TST-HS", f.read(), count=1)      # set up: without a callsign the program does not start
    if n != 1:
        raise RuntimeError("config/smartspotd.conf.example has no callsign to set")
    with open(root + CONF, "w", encoding="utf-8") as f:
        f.write(conf)
    shutil.copy(program(version), root + "/proc/4242/exe")
    return Env(root)


def on(env):
    """{path: (mode, bytes)} of everything on that unit, but for what the updater keeps for itself."""
    out = {}
    for top, _, names in os.walk(env.root):
        for n in names:
            place = os.path.join(top, n)[len(env.root):]
            if not place.startswith((update.HERE, "/run/", update.STORE, "/systemctl.log")):
                with open(env.p(place), "rb") as f:
                    out[place] = (stat.S_IMODE(os.stat(env.p(place)).st_mode), f.read())
    return out


class Release:
    """Stands for GitHub with that update on its newest release (update.Web)."""

    def __init__(self, path):
        self.path = path

    def newest(self):
        return blob.read(sums(self.path)).version

    def sums(self, version, arch):
        return sums(self.path) if blob.name_of(version, arch) == os.path.basename(self.path) else b""

    def archive(self, want):
        with open(os.path.join(os.path.dirname(self.path), want.archive), "rb") as f:
            while piece := f.read(65536):
                yield piece


# ---- the tests ------------------------------------------------------------------------------------------------------------------------------------

class Update(unittest.TestCase):
    maxDiff = 2000

    def refused(self, env, words, do, *args):
        """It is refused in those words, and every file of the unit is the one it was."""
        was = on(env)
        with self.assertRaises(Refused) as r:
            do(env, *args)
        self.assertIn(words, str(r.exception))
        self.assertEqual(on(env), was, "it was refused, and something is another one now")
        self.assertFalse(os.path.exists(env.p(update.JOURNAL)))

    def in_place(self, env, files, was):
        """On that unit are exactly these files of an update, and nothing else is another one than it was."""
        now = on(env)
        for name, data in files.items():
            self.assertEqual(now[blob.place(name)], (0o755 if name == blob.PROGRAM else 0o644, data), name)
        self.assertEqual({p for p in now.keys() | was.keys() if now.get(p) != was.get(p)} - {blob.place(n) for n in files}, set())

    def test_1_it_is_made_of_this_tree(self):
        path = good()
        want, files = blob.read(sums(path)), contents(path)
        self.assertEqual(os.path.basename(path), "smartspot-%s-update-%s.tar.xz" % (want.version, blob.arch_here()))
        web = {n for n in os.listdir(TREE + "/web") if n.endswith((".html", ".js", ".css"))}
        self.assertLessEqual({"index.html", "app.js", "style.css", "update.js", "update.css"}, web)
        app = {n for n in os.listdir(TREE + "/web/app") if n.endswith((".html", ".js", ".css", ".png", ".svg", ".webmanifest"))}
        self.assertLessEqual({"index.html", "app.js", "style.css", "manifest.webmanifest", "sw.js"}, app)
        web.update("app/" + n for n in app)
        plugin = {"lib/smartspotd/smartspot-vocoder-mbelib-neo.so"} & set(files) if GIVEN else set()      # (only when the program was built with it)
        self.assertEqual(set(files), {"sbin/smartspotd", "lib/systemd/system/smartspotd.service"} | {"share/smartspotd/web/" + n for n in web} | plugin)
        for name, source in [("lib/systemd/system/smartspotd.service", "systemd/smartspotd.service")] + [("share/smartspotd/web/" + n, "web/" + n) for n in web]:
            with open(os.path.join(TREE, source), "rb") as f:
                self.assertEqual(files[name], f.read(), name)
        self.assertEqual(files["sbin/smartspotd"][:4], b"\x7fELF")

    def test_1_the_usual_tools_read_it_too(self):
        """As docs/UPDATE.md has it, for who wants to look at one by hand."""
        if not all(map(shutil.which, ("tar", "xz", "sha256sum"))):
            self.skipTest("tar, xz or sha256sum is not here")
        top, path = tempfile.mkdtemp(dir=WORK), good()
        for name in (path, path + ".sha256"):
            shutil.copy(name, top)
        name = os.path.basename(path)
        subprocess.run(["tar", "-xJf", name], cwd=top, check=True)
        r = subprocess.run(["sha256sum", "--check", "--strict", name + ".sha256"], cwd=top, stdout=subprocess.PIPE, text=True, check=True)
        self.assertEqual(r.stdout.count(": OK\n"), len(contents(path)) + 1)

    def test_1_the_target_refuses_a_version_that_has_no_place_among_the_others(self):
        rc, said, out = make_update("dev")
        self.assertNotEqual(rc, 0)
        self.assertIn("make update-blob VERSION=1.2.0", said)
        self.assertFalse(os.path.exists(out) and os.listdir(out))
        rc, said, out = make_update("1.9.0", BIN=program(NEW))      # and a program that was built as another one
        self.assertNotEqual(rc, 0)
        self.assertIn("make clean", said)
        self.assertFalse(os.path.exists(out) and os.listdir(out))

    def test_2_a_byte_that_was_flipped(self):
        env, path = a_unit(), good()
        with open(path, "rb") as f:
            data = f.read()
        bad = os.path.join(tempfile.mkdtemp(dir=WORK), os.path.basename(path))
        shutil.copy(path + ".sha256", bad + ".sha256")
        for at in (0, 7, len(data) // 3, len(data) // 2, len(data) - 40, len(data) - 1):
            with open(bad, "wb") as f:
                f.write(data[:at] + bytes([data[at] ^ 0x10]) + data[at + 1:])
            self.refused(env, "it was damaged on the way, or changed", update.take, bad)
        # in a file in it, and somebody has put the archive's own sum right
        files, name = contents(path), "share/smartspotd/web/app.js"
        version = blob.read(sums(path)).version
        bad = forged(dict(files, **{name: files[name][:-2] + b"!" + files[name][-1:]}), version, {})
        with open(bad, "rb") as f:
            total = hashlib.sha256(f.read()).hexdigest().encode()
        lines = sums(path).split(b"\n")
        with open(bad + ".sha256", "wb") as f:
            f.write(b"\n".join(lines[:3] + [total + lines[3][64:]] + lines[4:]))
        self.refused(env, "'%s' in the update is not the file its list of sums was made for" % name, update.take, bad)
        self.refused(env, "There is no update on this unit", update.apply, version)

    def test_2_a_path_that_leaves_the_prefix(self):
        env, files, version = a_unit(), contents(good()), blob.read(sums(good())).version
        for name in ("../../etc/cron.d/x", "/etc/cron.d/x", "share/smartspotd/web/../../../../../etc/cron.d/x", "../outside", "/usr/local/sbin/smartspotd"):
            for listed in (True, False):
                self.refused(env, "leads out of /usr/local, where the update has to stay", update.take, forged(files, version, {name: b"x\n"}, listed))
        for name in ("sbin/smartspot-helper", "lib/smartspot-setup/smartspot_setup/portal.py", "lib/systemd/system/ssh.service"):      # in the prefix, and another program's
            self.refused(env, "is not a file of the SmartSPOT program", update.take, forged(files, version, {name: b"x\n"}))
        for d in ("/etc/cron.d", "/usr/outside", "/outside"):
            self.assertFalse(os.path.lexists(env.p(d)))
        self.refused(env, "There is no update on this unit", update.apply, version)

    def test_2_an_older_version_and_the_same(self):
        env = a_unit()
        self.refused(env, "Version 1.0.9 is not newer than 1.1.0, which this unit has. Nothing was changed.", update.take, made(OLDER))
        self.refused(env, "Version 1.1.0 is not newer than 1.1.0", update.take, made(HAS))
        self.assertEqual(update.check(env, Release(made(OLDER)))["state"], "current")
        self.refused(env, "Version 1.0.9 is not newer than 1.1.0", update.fetch, OLDER, Release(made(OLDER)))

    def test_3_a_good_one_is_applied(self):
        env, release = a_unit(), Release(good())
        version, files, was = release.newest(), contents(good()), on(env)
        self.assertEqual(update.check(env, release)["state"], "available")
        self.assertEqual(update.fetch(env, version, release)["state"], "ready")
        self.assertEqual(on(env), was, "something changed before anybody said so")
        self.assertEqual(update.apply(env, version)["said"], "Version %s is in place. Restart this unit to run it." % version)
        self.in_place(env, files, was)
        look = update.look(env, update.Versions(env))
        self.assertEqual((look["running"], blob.plain(look["installed"]), look["restart"]), (HAS, version, True))
        with open(env.p("/systemctl.log"), encoding="ascii") as f:
            did = set(line.split()[0] for line in f)
        self.assertEqual(did, {"show", "daemon-reload"}, "something was started or stopped")
        # and as the help says, back to the one from before
        self.assertEqual(update.back(env)["version"], HAS)
        self.assertEqual(on(env), was)
        self.assertEqual(update.Versions(env).now(), (HAS, HAS))

    @staticmethod
    def killed_at(n, env, version):
        """An apply that kills itself before the n-th file is moved."""
        real, left = os.replace, [n]

        def replace(src, dst):
            if dst.startswith((env.p("/usr/"), env.p("/etc/"))):
                left[0] -= 1
                if left[0] == 0:
                    os.kill(os.getpid(), signal.SIGKILL)
            return real(src, dst)
        with mock.patch.object(os, "replace", replace):
            update.apply(env, version)

    def test_4_a_helper_that_is_killed(self):
        """With a real kill -9, before the first file is moved, before each one after it, and behind the last."""
        files, version = contents(good()), blob.read(sums(good())).version
        torn = whole = 0
        for n in range(1, len(files) + 5):
            env = a_unit()
            was = on(env)
            update.take(env, good())
            pid = os.fork()
            if pid == 0:                                             # the helper: it ends here, whatever happens
                ended = 1
                try:
                    self.killed_at(n, env, version)
                    ended = 0
                except BaseException:                                # pylint: disable=broad-exception-caught
                    traceback.print_exc()
                finally:
                    os._exit(ended)                                  # pylint: disable=protected-access
            _, status = os.waitpid(pid, 0)
            if os.WIFEXITED(status):                                 # it was done before that
                self.assertEqual(os.WEXITSTATUS(status), 0)
                self.in_place(env, files, was)
                whole += 1
                continue
            self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
            torn += on(env) != was
            self.assertEqual(update.under_way(env), "", "nobody else can begin any more")
            update.recover(env)                                      # ExecStopPost, or the next start
            self.assertEqual(on(env), was, "killed before move %d: not the files from before" % n)
            update.take(env, good())
            update.apply(env, version)
            self.in_place(env, files, was)
        self.assertGreaterEqual(torn, len(files) - 1)
        self.assertGreaterEqual(whole, 1)


def main():
    before = this_machine()
    sys.addaudithook(_guard)
    try:
        with open(WORK + "/../smartspot-update-test-outside", "w", encoding="ascii"):
            sys.exit("update_test: what keeps this in its own directory does not work")
    except Outside:
        pass
    print("update_test: with %s, in %s" % ("the program in " + GIVEN if GIVEN else "a stand-in for the program", WORK), flush=True)
    result = unittest.main(argv=sys.argv, exit=False, verbosity=2).result
    same = this_machine() == before
    shutil.rmtree(WORK)
    print("update_test: %d tests; this machine's /usr/local and /etc/systemd/system (%d names) are %s" % (result.testsRun, len(before), "as they were" if same else "NOT as they were"))
    return 0 if result.wasSuccessful() and result.testsRun and same else 1


if __name__ == "__main__":
    sys.exit(main())
