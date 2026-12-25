# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; the test-root idea is adapted from TailChaser tools/tailchaser-helper, see image/PROVENANCE.md
# TailChaser d18734d (GPL-3.0-or-later, its authors: image/LICENSES/TailChaser-AUTHORS); changed for SmartSPOT, December 2026.
"""Where things are on the box, and how other programs are run.

Everything that touches the system goes through an Env: the paths, and run().
Nothing is ever given to a shell.

For the tests an Env can be rooted in a directory: every path is under it and
the commands (nmcli, systemctl, tailscale, ...) are whatever DIR/bin holds,
AND NOTHING ELSE: a program that has no stand-in there is "not installed".
The machine's own programs are never reached from a test directory. (They
were once, while this was being written: the search path ended in /usr/bin,
a stand-in had no executable bit, and the real `tailscale up` ran on the
build machine. image/tests/test_harness.py is there so that it stays fixed.)

From a command line a test directory only happens for somebody who is not
root, with SMARTSPOT_SETUP_TEST_ROOT=DIR, and only when DIR says that it is
one (TEST_MARK). Root never looks at that variable.
"""
import os
import subprocess
import sys

SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
TEST_MARK = ".smartspot-test-root"      # a file of this name is in every test directory


class Job:
    """A command that takes its time: started now, asked about later."""

    def __init__(self, proc):
        self.proc = proc

    def done(self):
        """None while it runs, then (exit status, stdout, stderr)."""
        if self.proc.poll() is None:
            return None
        try:
            out, err = self.proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            out, err = b"", b""
        return self.proc.returncode, out.decode("utf-8", "replace")[:8192], err.decode("utf-8", "replace")[:8192]

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for f in (self.proc.stdout, self.proc.stderr):
            if f:
                f.close()


class NoJob:
    """A command that could not even be started."""

    def __init__(self, status, why):
        self.result = (status, "", why)

    def done(self):
        return self.result

    def stop(self):
        pass


class Env:
    def __init__(self, root=""):
        self.root = root.rstrip("/") if root else ""
        self.test = bool(root)
        if self.test and (not os.path.isabs(self.root) or ":" in self.root or os.path.realpath(self.root) == "/"):
            raise ValueError("not a directory for tests: %r" % (root,))
        # In a test directory: the stand-ins, and no way on from there to the real ones.
        self.path = self.root + "/bin" if self.test else SAFE_PATH

    # ---- paths -------------------------------------------------------------------------------

    def p(self, path):
        return self.root + path

    @property
    def conf_dir(self):         # setup.conf, system.conf: read here, written by the image build
        return self.p("/etc/smartspot-setup")

    @property
    def state_dir(self):        # root only: the unit's own setup secret lives here
        return self.p("/var/lib/smartspot-setup")

    @property
    def run_dir(self):
        return self.p("/run/smartspot-setup")

    @property
    def nm_conn_dir(self):
        return self.p("/etc/NetworkManager/system-connections")

    @property
    def nm_dnsmasq_dir(self):
        return self.p("/etc/NetworkManager/dnsmasq-shared.d")

    @property
    def node_conf(self):        # the daemon's configuration
        return self.p("/etc/smartspotd/smartspotd.conf")

    @property
    def fw_dir(self):
        """The firmware (FAT) partition: what a card reader shows on any computer."""
        for d in ("/boot/firmware", "/boot"):
            if os.path.isfile(self.p(d + "/config.txt")):
                return self.p(d)
        return ""

    # ---- commands ----------------------------------------------------------------------------

    def run(self, cmd, timeout=30, data=None, **kw):
        """(exit status, stdout, stderr); 127 when the program is not there, 124 when it took too long."""
        env = {"PATH": self.path, "LC_ALL": "C"}
        try:
            r = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=None if data is not None else subprocess.DEVNULL,
                               timeout=timeout, env=env, check=False, **kw)
            return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
        except FileNotFoundError:
            return 127, "", cmd[0] + ": not installed"
        except subprocess.TimeoutExpired:
            return 124, "", cmd[0] + ": no answer in %d s" % timeout
        except OSError as e:
            return 126, "", "%s: %s" % (cmd[0], e)

    def spawn(self, cmd):
        """Start a command and come back at once: a Job to ask how it went."""
        try:
            return Job(subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env={"PATH": self.path, "LC_ALL": "C"}))
        except FileNotFoundError:
            return NoJob(127, cmd[0] + ": not installed")
        except OSError as e:
            return NoJob(126, "%s: %s" % (cmd[0], e))

    def systemctl(self, *args, timeout=60):
        return self.run(["systemctl", *args], timeout)


def test_root(prog):
    """The test directory somebody who is not root has asked for; "" when none was asked for.
    A directory that does not say it is one (TEST_MARK) is refused: exit status 1."""
    if os.geteuid() == 0:
        return ""
    root = os.environ.get("SMARTSPOT_SETUP_TEST_ROOT", "")
    if not root:
        return ""
    if not os.path.isabs(root) or ":" in root or not os.path.isfile(os.path.join(root, TEST_MARK)):
        sys.stderr.write("%s: SMARTSPOT_SETUP_TEST_ROOT is not a directory made for the tests (no %s in it)\n"
                         % (prog, TEST_MARK))
        sys.exit(1)
    return root


def from_process(prog):
    """The Env of a program started from a command line or by systemd."""
    if os.geteuid() == 0:
        for name in list(os.environ):
            if name not in ("NOTIFY_SOCKET", "INVOCATION_ID", "JOURNAL_STREAM", "LISTEN_FDS", "LISTEN_PID"):
                del os.environ[name]
        os.environ["PATH"] = SAFE_PATH
        os.environ["LC_ALL"] = "C"
        return Env()
    root = test_root(prog)
    if not root:
        sys.stderr.write("%s: this is run as root\n" % prog)
        sys.exit(1)
    return Env(root)
