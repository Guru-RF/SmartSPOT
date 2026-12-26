#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
"""The software update and the system update from the dashboard's page to the files, with the real hotspot program, setup service and pages under a real
systemd: does it do what docs/UPDATE.md says when it goes well, when it is killed, and when the power goes?

Everything is as in tests/apply: its unit.py (the unit), reflector.py (who it is connected to), fakehw.c (its board). Made up here are

  - the releases (GitHub): a server on this container's loopback that has GitHub's names in /etc/hosts and a certificate that this container trusts.
    What is on them are updates made by tools/update_blob.py of what this unit has, with another version written into the program;
  - the packages (Packages): a repository on the loopback, for the real apt-get and dpkg;
  - a helper that kills itself, or takes its time, before the file that it is told (HELPER). The unit has it instead of the link to smartspot-helper.
    In everything else it is smartspot-helper, and what starts it is the setup service, by systemd-run, as on a card.

Not here: the start of the whole unit, a real release and a real power cut. Only ever in the container that tests/update/run starts.
"""
import glob
import hashlib
import http.server
import json
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(os.path.dirname(HERE), "apply"), os.path.join(os.path.dirname(os.path.dirname(HERE)), "image", "setup")]
import unit                                                            # noqa: E402
from reflector import Reflector                                        # noqa: E402
from smartspot_setup import blob, update                               # noqa: E402
from unit import HOTSPOT, get, pid, put, sh, show, wait                # noqa: E402

HAS, NEXT, THEN = "7.7.701", "7.7.702", "7.7.703"       # what the unit has (tests/update/run), and two newer ones
PROGRAM, WEB, UNIT_FILE = "/usr/local/sbin/smartspotd", "/usr/local/share/smartspotd/web", blob.UNIT_HOME
RECOVER, TOLD = "smartspot-update-recover.service", "/run/rig-update/told"
HELPER = '''#!/usr/bin/python3 -I
"""smartspot-helper, made up by tests/update/test_on_a_unit.py: when it is told so, it kills itself or waits before that file is moved into place."""
import os
import signal
import sys
import time
sys.dont_write_bytecode = True
sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup.cli import main
if sys.argv[1] == "update-apply" and os.path.exists("%(told)s"):
    with open("%(told)s", encoding="ascii") as f:
        do, before = f.read().split()
    os.remove("%(told)s")
    real = os.replace

    def replace(src, dst):
        if dst == before and do == "kill":
            os.kill(os.getpid(), signal.SIGKILL)
        if dst == before and do == "wait":
            time.sleep(6)
        return real(src, dst)
    os.replace = replace
sys.exit(main())
''' % {"told": TOLD}


class GitHub:
    """The project's releases, as GitHub has them: what is asked for, and where it sends who asks."""
    NAMES = ("github.com", "release-assets.githubusercontent.com")
    RELEASES = "/" + update.REPO.split("/", 3)[3] + "/releases/"

    def __init__(self):
        self.newest, self.files, self.asked = HAS, {}, []       # files: {"<version>/<name>": bytes}; asked: [(the name it was asked by, path, headers)]
        d = tempfile.mkdtemp()
        sh("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2", "-subj", "/CN=made up for a test",
           "-addext", "subjectAltName=" + ",".join("DNS:" + n for n in self.NAMES), "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
           "-keyout", d + "/key", "-out", "/usr/local/share/ca-certificates/rig.crt")
        sh("update-ca-certificates")
        with open("/etc/hosts", "a", encoding="ascii") as f:
            f.write("\n127.0.0.1 %s\n" % " ".join(self.NAMES))
        github = self

        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):                                          # pylint: disable=invalid-name
                github.asked.append((self.headers["Host"], self.path, dict(self.headers)))
                to, body = github.answer(self.headers["Host"], self.path)
                self.send_response(302 if to else 404 if body is None else 200)
                if to:
                    self.send_header("Location", to)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, format, *args):                      # pylint: disable=redefined-builtin
                pass

        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain("/usr/local/share/ca-certificates/rig.crt", d + "/key")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 443), Answer)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def answer(self, host, path):
        """(where to, the body); (None, None): there is no such thing."""
        if host == self.NAMES[1]:
            return None, self.files.get(urllib.parse.unquote(path[len("/made-up?"):]))
        if path == self.RELEASES + "latest":
            return "https://github.com%stag/v%s" % (self.RELEASES, self.newest), b""
        if path == self.RELEASES + "tag/v" + self.newest:
            return None, b"<html>a page for people</html>"
        name = path[len(self.RELEASES + "download/v"):]
        if path.startswith(self.RELEASES + "download/v") and name in self.files:
            return "https://%s/made-up?%s" % (self.NAMES[1], urllib.parse.quote(name, safe="")), b""
        return None, None

    def release(self, version):
        """A release with an update: what the unit has, and each file of it another one."""
        root, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        for place, data in the_first().items():
            os.makedirs(os.path.dirname(root + place), exist_ok=True)
            with open(root + place, "wb") as f:
                f.write(data.replace(HAS.encode() + b"\0", version.encode() + b"\0") if place == PROGRAM else
                        data.replace(b"[Service]\n", b"[Service]\nEnvironment=RIG_IS=%s\n" % version.encode()) if place == UNIT_FILE else
                        data + (b"\n<!-- %s -->\n" if place.endswith(".html") else b"\n/* %s */\n") % version.encode())
        sh("python3", "-I", "-B", unit.SRC + "/tools/update_blob.py", "--version", version, "--root", root, "--out", out)
        for path in glob.glob(out + "/*"):
            with open(path, "rb") as f:
                self.files[version + "/" + os.path.basename(path)] = f.read()


FIRST = {}


def the_first():
    """{path: bytes} of the program, its web files and its unit file, as the unit has them at the beginning."""
    if not FIRST:
        for path in [PROGRAM, UNIT_FILE, *glob.glob(WEB + "/*")]:
            with open(path, "rb") as f:
                FIRST[path] = f.read()
    return FIRST


def files():
    """{path: (mode, sum)} of them as they are now, and of whatever else lies there."""
    out = {}
    for path in [PROGRAM, UNIT_FILE, *glob.glob(WEB + "/**", recursive=True), *glob.glob("/usr/local/lib/smartspotd/**", recursive=True)]:
        if os.path.isfile(path):
            with open(path, "rb") as f:
                out[path] = (os.stat(path).st_mode, hashlib.sha256(f.read()).hexdigest())
    return out


class Somebody(unit.Page):
    """Somebody at the dashboard's Update tab."""

    def update(self):
        status, _, text = self.http("GET", "/dashboard/update")
        assert status == 200, (status, text)
        got = json.loads(text)
        self.token = got.get("token", "")
        return got

    def press(self, op, of="", token=None):
        status, _, text = self.http("POST", "/dashboard/update", {"token": self.token if token is None else token, "op": op, "of": of})
        return status, (json.loads(text) if text.startswith("{") else text)


def setUpModule():
    unit.need()
    unit.install()
    put("/usr/local/sbin/smartspot-helper", HELPER, 0o755)
    sh("systemctl", "enable", RECOVER)                                  # as image/customize.sh does
    unit.configure()
    the_first()
    Unit.reflector = Reflector(5300, unit.KEYS)
    Unit.github = GitHub()
    Unit.github.release(NEXT)
    Unit.github.release(THEN)
    Unit.house = unit.House()
    unit.start(Unit.house)
    Unit.page = Somebody(Unit.house).sign_in()                          # once: who tries a setup code too often has to wait


class Unit(unittest.TestCase):
    house = reflector = github = page = None
    maxDiff = 3000

    def setUp(self):
        """Each test starts with the first version, in use and connected, and with nothing left of an update."""
        sh("systemctl", "stop", HOTSPOT)
        sh("rm", "-rf", update.HERE, update.STORE, update.RUN, TOLD)
        for path in glob.glob(WEB + "/*"):
            os.remove(path)
        for path, data in the_first().items():
            with open(path + ".rig", "wb") as f:
                f.write(data)
            os.chmod(path + ".rig", 0o755 if path == PROGRAM else 0o644)
            os.replace(path + ".rig", path)
        sh("systemctl", "daemon-reload")
        sh("systemctl", "reset-failed", check=False)
        sh("systemctl", "start", HOTSPOT)
        self.connected()
        self.was, self.pid, self.since = files(), pid(), time.time()
        self.github.newest = NEXT
        self.assertEqual({k: self.page.update()[k] for k in ("running", "installed", "restart", "busy")}, {"running": HAS, "installed": HAS, "restart": False, "busy": ""})

    def connected(self):
        self.assertTrue(wait(lambda: self.reflector.who() == ["Q0AAA"], 30), "the hotspot is not connected:\n" + unit.journal()[-3000:])

    def becomes(self, kind, state, seconds=40):
        """What the page is told when it has come to that, or has come to something else and stays there. (Between the end of a helper that was killed
        and the moment when systemd has undone its work, it is told that it was stopped.)"""
        got, other = {}, []

        def there():
            got.update(self.page.update())
            if got["busy"] or got[kind]["state"] in ("", state, *update.DOING):
                del other[:]
                return not got["busy"] and got[kind]["state"] == state
            other.append(time.monotonic())
            return other[-1] - other[0] > 3
        wait(there, seconds)
        self.assertEqual(got[kind]["state"], state, "%s\n%s" % (got[kind]["said"], sh("journalctl", "-b", "--no-pager", "-o", "cat", "-n", "40")))
        return got

    def step(self, op, of, state, seconds=40):
        """Somebody presses that, and it comes to that."""
        self.assertEqual(self.page.press(op, of), (200, {"ok": True}))
        return self.becomes("system" if op.startswith("system") else "software", state, seconds)

    def downloaded(self, version=NEXT):
        got = self.step("check", "", "available")["software"]
        self.assertEqual((got["version"], got["said"]), (version, "Version %s is available. It is not on this unit yet." % version))
        got = self.step("fetch", version, "ready")["software"]
        self.assertEqual(got["said"], "Version %s is on this unit and was checked. Nothing that runs has changed yet." % version)

    def restarted(self):
        """The hotspot program is started anew, which is what a restart of the unit does to it."""
        sh("systemctl", "restart", HOTSPOT)
        self.connected()

    def runs(self, version, installed=None):
        """Until the page says that this version runs."""
        wait(lambda: self.page.update()["running"] == version, 10)
        got = self.page.update()
        self.assertEqual((got["running"], got["installed"], got["restart"]), (version, installed or version, bool(installed)))

    def guest_sees(self):
        """What somebody who has not signed in gets, as soon as it is more than that nothing is known yet: the unit asks the program once a guest is there."""
        return wait(lambda: Somebody(self.house).update()["running"], 10) and Somebody(self.house).update()

    def helper(self, *args):
        return subprocess.run(["/usr/local/sbin/smartspot-helper", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60, check=False)


class Software(Unit):

    def test_a_guest_sees_the_version_and_begins_nothing(self):
        self.downloaded()
        self.assertEqual(self.guest_sees(), {"ok": True, "running": HAS})
        guest = Somebody(self.house)
        for token in ("", self.page.token):
            for op, of in (("check", ""), ("fetch", NEXT), ("apply", NEXT), ("system-check", ""), ("system-apply", "0" * 16)):
                self.assertEqual(guest.press(op, of, token)[0], 403, op)
        self.assertEqual(self.page.update()["software"]["state"], "ready")
        self.assertEqual(files(), self.was)

    def test_checked_downloaded_put_in_place_and_run(self):
        del self.github.asked[:]
        self.downloaded()
        self.assertEqual(files(), self.was, "something that runs was changed by downloading")
        got = self.step("apply", NEXT, "applied")
        self.assertEqual(got["software"]["said"], "Version %s is in place. Restart this unit to run it." % NEXT)
        self.assertEqual((got["running"], got["installed"], got["restart"]), (HAS, NEXT, True))
        now = files()
        self.assertEqual({p: m for p, (m, _) in now.items()}, {p: m for p, (m, _) in self.was.items()}, "not the same files, or not their modes")
        self.assertFalse([p for p in now if now[p] == self.was[p]], "these are still the ones from before")
        self.assertEqual((pid(), self.reflector.who()), (self.pid, ["Q0AAA"]), "the hotspot did not go on meanwhile")
        self.assertEqual(show("NeedDaemonReload"), "no")
        self.assertIn(NEXT, self.page.http("GET", "/dashboard/")[2][-60:], "the page is not the new one")
        self.assertEqual(self.guest_sees(), {"ok": True, "running": HAS}, "a guest is told that the new one runs")
        self.restarted()
        self.runs(NEXT)
        with open("/proc/%d/environ" % pid(), "rb") as f:
            self.assertIn(b"RIG_IS=" + NEXT.encode(), f.read().split(b"\0"), "it was not started by the new unit file")
        self.assertEqual(self.page.update()["software"], {"state": "applied", "version": NEXT, "said": update.RUNS % NEXT})
        # and there: every request for what it is, by nobody
        for host, path, headers in self.github.asked:
            self.assertEqual((set(headers) - {"Accept-Encoding"}, headers["User-Agent"]), ({"Host", "User-Agent", "Accept"}, "smartspot-setup"))
            self.assertNotIn(HAS, host + path)
        self.assertEqual(len(self.github.asked), 2 + 2 + 2 + 2, self.github.asked)        # the newest, its list; the list again and the archive: each by way of another address
        # there is nothing newer now, and the same one is not put there again
        self.assertEqual(self.step("check", "", "current")["software"]["version"], NEXT)
        r = self.helper("update-fetch", NEXT)
        self.assertEqual((r.returncode, "is not newer than" in r.stdout), (1, True), r.stdout)

    def test_a_byte_that_is_another_one(self):
        name = "%s/%s" % (NEXT, blob.name_of(NEXT, blob.arch_here()))
        data = bytearray(self.github.files[name])
        self.addCleanup(self.github.files.__setitem__, name, bytes(data))
        data[len(data) // 2] ^= 1
        self.github.files[name] = bytes(data)
        self.step("check", "", "available")
        got = self.step("fetch", NEXT, "failed")
        self.assertFalse(os.path.exists(update.ARCHIVE), got["software"]["said"])
        self.assertEqual(self.page.press("apply", NEXT)[0], 400)
        self.assertEqual(files(), self.was)

    def test_the_version_from_before(self):
        self.downloaded()
        self.step("apply", NEXT, "applied")
        self.restarted()
        self.runs(NEXT)
        r = self.helper("update-back")
        self.assertEqual((r.returncode, r.stdout), (0, "Version %s is in place again. Restart this unit to run it.\n" % HAS))
        self.assertEqual(files(), self.was)
        self.runs(NEXT, installed=HAS)
        self.assertEqual(self.page.update()["software"]["said"], "Version %s is in place again. Restart this unit to run it." % HAS)
        self.restarted()
        self.runs(HAS)
        self.assertEqual(self.page.update()["software"]["said"], update.RUNS % HAS)
        # and on again, two versions at once
        self.github.newest = THEN
        self.downloaded(THEN)
        self.step("apply", THEN, "applied")
        self.restarted()
        self.runs(THEN)

    def test_nothing_else_begins_meanwhile(self):
        self.downloaded()
        put(TOLD, "wait " + UNIT_FILE)
        self.assertEqual(self.page.press("apply", NEXT), (200, {"ok": True}))
        self.assertTrue(wait(lambda: os.path.exists(update.JOURNAL), 10), "it did not get that far")
        for op, of in (("system-check", ""), ("system-apply", "0" * 16), ("check", ""), ("fetch", NEXT), ("apply", NEXT)):
            self.assertEqual(self.page.press(op, of), (400, {"ok": False, "error": update.BUSY["software"]}), op)
        r = self.helper("system-check")
        self.assertEqual((r.returncode, update.BUSY["software"] in r.stdout), (1, True), r.stdout)
        self.assertEqual((self.page.update()["busy"], self.page.update()["software"]["state"]), ("software", "applying"))
        self.assertEqual(self.becomes("software", "applied")["installed"], NEXT)


class Interrupted(Unit):

    def test_a_helper_that_is_killed_is_undone_by_systemd(self):
        for before in (PROGRAM, WEB + "/app.js", UNIT_FILE, update.DONE):
            with self.subTest(before=before):
                self.downloaded()
                put(TOLD, "kill " + before)
                got = self.step("apply", NEXT, "undone")
                self.assertFalse(os.path.exists(TOLD), "it was not killed")
                self.assertEqual(got["software"]["said"], "The update to %s was interrupted and is undone. The previous files are back." % NEXT)
                self.assertEqual((got["running"], got["installed"], got["restart"]), (HAS, HAS, False))
                self.assertEqual(files(), self.was)
                self.assertFalse(os.path.exists(update.JOURNAL))
                self.assertEqual((pid(), show("NeedDaemonReload")), (self.pid, "no"))
        self.restarted()
        self.runs(HAS)

    def cut_off(self):
        """The power goes in the middle of it: nobody undoes it, as nobody is there."""
        self.downloaded()
        put(TOLD, "kill " + WEB + "/index.html")
        self.assertEqual(self.helper("update-apply", NEXT).returncode, -signal.SIGKILL)
        self.assertTrue(os.path.exists(update.JOURNAL))
        self.assertNotEqual(files(), self.was, "it was killed before anything was moved")
        got = self.page.update()
        self.assertEqual((got["software"]["state"], got["software"]["said"], got["restart"]), ("failed", update.STOPPED["software"], False))

    def undone_first(self):
        """The previous files were put back, and only then the program was started."""
        self.assertEqual(files(), self.was)
        self.assertFalse(os.path.exists(update.JOURNAL))
        done = dict(x.split("=", 1) for x in sh("systemctl", "show", RECOVER, "-pExecMainExitTimestampMonotonic", "-pResult", "-pExecMainStatus").splitlines())
        self.assertEqual((done["Result"], done["ExecMainStatus"]), ("success", "0"))
        self.assertLess(0, int(done["ExecMainExitTimestampMonotonic"]))
        self.assertLessEqual(int(done["ExecMainExitTimestampMonotonic"]), int(show("ExecMainStartTimestampMonotonic")), "the program was started before the files were back")
        self.assertNotEqual(pid(), self.pid)
        self.runs(HAS)
        self.assertEqual(self.page.update()["software"]["state"], "undone")

    def test_what_nobody_undid_is_undone_before_the_next_start(self):
        self.cut_off()
        self.restarted()
        self.undone_first()

    def test_and_when_systemd_starts_the_program_again_by_itself(self):
        self.cut_off()
        os.kill(self.pid, signal.SIGKILL)
        self.assertTrue(wait(lambda: pid() not in (0, self.pid), 20), "systemd did not start it again")
        self.connected()
        self.undone_first()

    def test_and_by_the_next_step_that_somebody_takes(self):
        self.cut_off()
        got = self.step("check", "", "available")
        self.assertEqual((got["running"], got["installed"], got["software"]["version"]), (HAS, HAS, NEXT))
        self.assertEqual((files(), pid()), (self.was, self.pid))
        self.assertFalse(os.path.exists(update.JOURNAL))


class Packages:
    """A repository on the loopback, and the packages of it that the unit has. The one that is slow takes some seconds when it is put in place."""
    TOP = "/opt/rig-packages"

    def __init__(self):
        for name in ("rig-plain", "rig-slow"):
            sh("dpkg", "-i", self.package("/opt/rig-old", name, "1.0"))
        put("/etc/apt/sources.list", "deb [trusted=yes] http://127.0.0.1:8000 ./\n")
        for path in [*glob.glob("/etc/apt/sources.list.d/*"), *glob.glob("/etc/apt/apt.conf.d/docker-clean")]:
            os.remove(path)                                            # (the last one is of the container's base: it clears what was fetched, which no unit does)
        os.makedirs(self.TOP, exist_ok=True)

        class Files(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kw):
                super().__init__(*args, directory=Packages.TOP, **kw)

            def send_head(self):
                del self.headers["If-Modified-Since"]                  # in whole seconds, and lists are made faster than that here
                return super().send_head()

            def log_message(self, format, *args):                      # pylint: disable=redefined-builtin
                pass

        threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", 8000), Files).serve_forever, daemon=True).start()

    @staticmethod
    def package(top, name, version):
        d = tempfile.mkdtemp()
        os.chmod(d, 0o755)
        put(d + "/DEBIAN/control", "Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: rig <rig@example.invalid>\nDescription: made up\n" % (name, version))
        put(d + "/usr/share/%s/version" % name, version + "\n")
        if name == "rig-slow":
            put(d + "/DEBIAN/postinst", "#!/bin/sh\n[ \"$2\" = \"\" ] || sleep 5\necho %s >>/opt/rig-slow.done\n" % version, 0o755)
        os.makedirs(top, exist_ok=True)
        sh("dpkg-deb", "--root-owner-group", "-b", d, top)
        return "%s/%s_%s_all.deb" % (top, name, version)

    def offer(self, version):
        """The repository has this version of both, and no other."""
        sh("sh", "-c", "rm -f %s/*" % self.TOP)
        text = ""
        for name in ("rig-plain", "rig-slow"):
            path = self.package(self.TOP, name, version)
            with open(path, "rb") as f:
                data = f.read()
            text += sh("dpkg-deb", "-f", path) + "Filename: ./%s\nSize: %d\nSHA256: %s\n\n" % (os.path.basename(path), len(data), hashlib.sha256(data).hexdigest())
        put(self.TOP + "/Packages", text)

    @staticmethod
    def there():
        return sh("dpkg-query", "-W", "-f=${db:Status-Abbrev}${Version} ", "rig-plain", "rig-slow").split()[1::2]


class System(Unit):
    packages = None

    @classmethod
    def setUpClass(cls):
        cls.packages = Packages()

    def listed(self, was, then):
        self.packages.offer(then)
        got = self.step("system-check", "", "listed")["system"]
        self.assertEqual(got["packages"], [["rig-plain", was, then], ["rig-slow", was, then]])
        self.assertEqual(self.packages.there(), [was, was], "something was installed by looking")
        return got["id"]

    def test_1_shown_first_and_then_updated(self):
        of = self.listed("1.0", "1.1")
        self.assertEqual(self.page.press("system-apply", "0" * 16)[0], 400)
        got = self.step("system-apply", of, "done")
        self.assertEqual(got["system"]["said"], "2 packages are updated. Restart this unit, so that everything runs with them.")
        self.assertEqual(self.packages.there(), ["1.1", "1.1"])
        self.assertEqual(glob.glob("/var/cache/apt/archives/*.deb"), [], "what was fetched stays on the card")
        self.assertEqual((files(), pid(), got["restart"]), (self.was, self.pid, False), "the hotspot program has nothing to do with it")
        self.assertEqual(self.step("system-check", "", "current")["system"]["packages"], [])

    def test_2_no_software_update_meanwhile(self):
        self.downloaded()
        of = self.listed("1.1", "1.2")
        self.assertEqual(self.page.press("system-apply", of), (200, {"ok": True}))
        self.assertTrue(wait(lambda: sh("pgrep", "-x", "sleep", "-P", *(sh("pgrep", "-f", "rig-slow.postinst", check=False).split()[:1] or ["1"]), check=False), 20), "dpkg did not get to it")
        for op, of_ in (("apply", NEXT), ("fetch", NEXT), ("check", ""), ("system-check", ""), ("system-apply", of)):
            self.assertEqual(self.page.press(op, of_), (400, {"ok": False, "error": update.BUSY["system"]}), op)
        r = self.helper("update-apply", NEXT)
        self.assertEqual((r.returncode, update.BUSY["system"] in r.stdout), (1, True), r.stdout)
        self.assertEqual(files(), self.was)
        self.becomes("system", "done")
        self.step("apply", NEXT, "applied")

    def test_3_the_unit_goes_down_meanwhile(self):
        of = self.listed("1.2", "1.3")
        self.assertEqual(self.page.press("system-apply", of), (200, {"ok": True}))
        self.assertTrue(wait(lambda: sh("pgrep", "-f", "rig-slow.postinst", check=False), 20), "dpkg did not get to it")
        t = time.monotonic()
        sh("systemctl", "stop", update.JOB % "system-apply")            # what a restart or a shutdown of the unit does to it
        took = time.monotonic() - t
        self.assertEqual((self.packages.there(), get("/opt/rig-slow.done").split()[-1]), (["1.3", "1.3"], "1.3"), "dpkg was cut off")
        self.assertGreater(took, 1, "it was not waited for")
        self.assertEqual(sh("dpkg", "--audit"), "")
        self.assertEqual(self.becomes("system", "failed")["system"]["said"], update.STOPPED["system"])
        self.assertEqual(self.step("system-check", "", "current")["system"]["packages"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
