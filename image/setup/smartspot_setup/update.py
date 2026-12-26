# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The software update: another version of the SmartSPOT program, its web files and its unit file on a unit that is running, without a new SD card.
Nothing of the operating system is touched (that is packages.py), and nothing begins by itself: somebody who is signed in asks for each step on the
dashboard's Update tab (portal.py, daemon.py), or root in a shell (cli.py).

    check     which release is the newest, and does it have an update for this unit? Only its list of sums is read
    fetch     the update is downloaded and looked through (blob.py). It lies in STORE, where nothing runs it
    apply     it is put in place. The hotspot program goes on as it was until the unit is restarted
    recover   an apply that did not get to its end is undone
    back      the same by hand, for the last apply that did

An update is taken when every file in it has the sum its list says, when it has no file that belongs anywhere but in this program's own places, and
when it is newer than the version that runs and the one that is installed. Those two are asked of the programs themselves (smartspotd -C).

How apply goes, and why the previous files are the ones that run when it is interrupted. HERE is a directory beside the program, on its file system:

    1. every file goes into HERE/new, looked through once more on its way there. The new program has to run on this unit from there, to be the
       version it is said to be, and to start with this unit's configuration when the old one does
    2. the files that are in use get a second name in HERE/old
    3. HERE/journal.json says which files those are, and is on the disk before anything else is done
    4. each new file is moved over the one in use, which is one step for each: a file is the old one or the new one, never half of one
    5. HERE/journal.json becomes HERE/done.json, which is one step too

Up to 3 nothing that runs has changed. From 5 on the new files are the ones that count. Whatever ends it between the two, what is left is the journal,
and as long as that is there the update did not take place: recover() moves the files of HERE/old back. It is done by the apply itself when a step
fails, by systemd when the apply was killed (ExecStopPost, below), and for whatever else it was, such as the power that went, before the hotspot
program is started the next time (smartspot-update-recover.service). It can be interrupted as well: what is back already stays, and the rest follows.

One thing at a time: while a piece of work of this update or of the system update goes on, job() lets no other one begin, of either kind.
"""
import contextlib
import fcntl
import http.client
import json
import os
import re
import shutil
import ssl
import time
import urllib.parse

from . import blob
from .store import read_text, write_file
from .validate import Refused, clean

REPO = "https://github.com/Guru-RF/SmartSPOT"
HOSTS = re.compile(r"github\.com|([a-z0-9-]+\.)+githubusercontent\.com")       # GitHub, and where it keeps the files of a release
AGENT = "smartspot-setup"                               # who asks; whose unit it is and where is nobody's business
TIME, LONGEST, HOPS = 30, 900, 5                        # s without a word from there; s for one file; addresses one leads to, at most

HELPER = "/usr/local/sbin/smartspot-helper"
JOB = "smartspot-update-%s.service"                     # the unit of its own a piece of work runs in: one of JOBS
PROGRAM_UNIT = "smartspotd.service"
ITS_USER = ("setpriv", "--reuid=smartspot", "--regid=smartspot", "--init-groups", "--no-new-privs", "--")       # as the hotspot program runs

HERE = blob.PREFIX + "/lib/smartspotd-update"
NEW, OLD, JOURNAL, DONE = HERE + "/new", HERE + "/old", HERE + "/journal.json", HERE + "/done.json"
STORE = "/var/lib/smartspot-setup/update"               # what was downloaded: for root only
ARCHIVE, LIST = STORE + "/update.tar.xz", STORE + "/update.sha256"

RUN = "/run/smartspot-helper"                           # for root only, and gone with the next start of the unit
LOCK, NOTE = RUN + "/update.lock", RUN + "/update-%s.json"
KINDS = ("software", "system")
DOING = ("checking", "fetching", "applying")            # the states of a note while its job goes on
GRACE = 15                                              # s a job that was asked for may take to begin
MOMENT = 2.0                                            # s the lock is waited for: who only looks has it for no time at all, and who is done lets it go
# What the page may ask for: whose work it is, the state meanwhile, the state it can follow on only, and what of that the page has to name
JOBS = {"check": ("software", "checking", None, None), "fetch": ("software", "fetching", "available", "version"),
        "apply": ("software", "applying", "ready", "version"),
        "system-check": ("system", "checking", None, None), "system-apply": ("system", "applying", "listed", "id")}
BUSY = {"software": "A software update is under way on this unit. Wait until it has ended.",
        "system": "A system update is under way on this unit. Wait until it has ended."}
STOPPED = {"software": "That was stopped before its end. The files that run are the ones from before.",
           "system": "That was stopped before its end. The next system update finishes what this one began."}
APPLIED = "Version %s is in place. Restart this unit to run it."
RUNS = "Version %s is in place, and it is the one that runs."
SAYS = re.compile(r"smartspotd ([A-Za-z0-9._-]{1,40}): this program (starts|does NOT start) with ")


# ---- one thing at a time, and how it goes ------------------------------------------------------------------------------------------

def note(env, kind, **what):
    """How it goes with one of KINDS, for the page and the shell: state, version, said (a sentence for a person), ..."""
    os.makedirs(env.p(RUN), mode=0o700, exist_ok=True)
    write_file(env.p(NOTE % kind), json.dumps(dict(what, at=time.monotonic())), 0o600)
    return what


def noted(env, kind):
    try:
        got = json.loads(read_text(env.p(NOTE % kind), 1 << 20) or "{}")
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def _lock(env):
    """The lock, open; it is held by whoever has flock()ed it, and let go when that program ends, however it ends."""
    os.makedirs(env.p(RUN), mode=0o700, exist_ok=True)
    return os.open(env.p(LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def under_way(env):
    """Whose work goes on now, or was asked for just now: one of KINDS, or ""."""
    fd = _lock(env)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        who = os.pread(fd, 16, 0).decode("ascii", "replace")
        return who if who in KINDS else KINDS[0]
    finally:
        os.close(fd)
    for kind in KINDS:
        n = noted(env, kind)
        if n.get("state") in DOING and not n.get("begun") and 0 <= time.monotonic() - n.get("at", 0) < GRACE:
            return kind
    return ""


@contextlib.contextmanager
def alone(env, kind):
    """Nothing else of the two updates goes on meanwhile. Refused when something does."""
    fd, end = _lock(env), time.monotonic() + MOMENT
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    who = os.pread(fd, 16, 0).decode("ascii", "replace")
                    raise Refused(BUSY.get(who, BUSY[KINDS[0]])) from None
                time.sleep(0.05)
        os.ftruncate(fd, 0)
        os.pwrite(fd, kind.encode("ascii"), 0)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def job(env, kind, doing, **more):
    """One piece of work: alone, and in the note of its kind while it goes on. When it comes to nothing, that says why."""
    with alone(env, kind):
        note(env, kind, state=doing, begun=True, **more)
        try:
            if kind == "software" and os.path.lexists(env.p(JOURNAL)):      # of an apply that was killed: it is undone before anything else
                _undo(env)
            yield
        except (Refused, OSError) as e:
            said = str(e) if isinstance(e, Refused) else "That did not work on this unit (%s%s)." % (
                clean(e.strerror or e, 120), ": " + clean(e.filename, 120) if e.filename else "")
            note(env, kind, state="failed", said=said, **more)
            raise Refused(said) from None


def ask(env, do, of, helper=HELPER):
    """The page's buttons: begin one of JOBS, in a unit of its own, and do not wait for it. of: the version (or the list of packages) that the page
    showed; when that is not what is there now, nothing begins."""
    if do not in JOBS:
        raise Refused("Bad request")
    kind, doing, after, named = JOBS[do]
    busy = under_way(env)
    if busy:
        raise Refused(BUSY[busy])
    was = noted(env, kind)
    if after and (was.get("state") != after or not of or of != was.get(named)):
        raise Refused("This unit has something else to update by now than what the page showed. Check again first.")
    note(env, kind, state=doing, version=was.get("version", ""))
    # KillMode, TimeoutStopSec: when the unit goes down meanwhile, the helper is told and nobody else, and dpkg gets the time to end (packages.py)
    how = ["-p", "KillMode=mixed", "-p", "TimeoutStopSec=900"] if do == "system-apply" else ["-p", "ExecStopPost=%s update-recover" % helper] if do == "apply" else []
    rc, _, err = env.run(["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + JOB % do, *how, "--", helper,
                          do if kind == "system" else "update-" + do, *([of] if after else [])], 20)
    if rc != 0:
        note(env, kind, **{k: v for k, v in was.items() if k != "at"})
        raise Refused("It could not be started: " + clean(err.strip(), 200))


# ---- the versions ------------------------------------------------------------------------------------------------------------------

def says(env, path, conf="/dev/null", before=()):
    """What a program says of itself (smartspotd -C: it reads that configuration and ends, and touches nothing else): (its version, does it start with
    that configuration); ("", False) when it does not run here."""
    m = SAYS.match(env.run([*before, path, "-C", "-c", conf], 20)[1])
    return (m.group(1), m.group(2) == "starts") if m else ("", False)


class Versions:
    """The version of the program that runs and of the one that is installed: the same until an update was applied, and again after the restart."""

    def __init__(self, env):
        self.env, self.known = env, {}

    def _of(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return ""
        file = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        if file not in self.known:                      # a program is asked once, and not at every look at the page
            version = says(self.env, path)[0]
            if not version:
                return ""
            self.known = {**dict([*self.known.items()][-3:]), file: version}
        return self.known[file]

    def now(self):
        """(the one that runs, "" when none does; the one that is installed, "" when it does not say)"""
        pid = re.search(r"(?m)^MainPID=([1-9][0-9]*)$", self.env.systemctl("show", PROGRAM_UNIT, "-pMainPID", timeout=10)[1])
        return (self._of(self.env.p("/proc/%s/exe" % pid.group(1))) if pid else "",      # that program itself, also when its file is another one by now
                self._of(self.env.p(blob.PREFIX + "/" + blob.PROGRAM)))


def look(env, versions):
    """Everything the page shows. Changes nothing."""
    running, installed = versions.now()
    busy = under_way(env)
    torn = os.path.lexists(env.p(JOURNAL))              # an apply is on its way, or did not get to its end: nothing new is in place yet
    out = {"running": running, "installed": installed, "restart": bool(running and installed and running != installed and not torn), "busy": busy}
    for kind in KINDS:
        n = noted(env, kind)
        if n.get("state") in DOING and busy != kind:    # its job has ended without a word: before its end, or right behind it
            there = n["state"] == "applying" and not torn and n.get("version") and blob.plain(installed) == n["version"]
            n = {"state": "applied", "version": n["version"], "said": APPLIED % n["version"]} if there else {"state": "failed", "said": STOPPED[kind]}
        if n.get("state") in ("applied", "back") and running and running == installed and blob.plain(running) == blob.plain(n.get("version", "")):
            n = dict(n, said=RUNS % n["version"])       # the program was started anew since, by a restart or by a setting that was changed
        out[kind] = {k: n.get(k, "") for k in ("state", "version", "said")}
    n = noted(env, "system")
    out["system"].update({k: n.get(k) or v for k, v in (("packages", []), ("kept", []), ("id", ""))})
    return out


def _have(env):
    """(the newer one of the version that runs and the one that is installed, the one that is installed). Refused when that cannot be told."""
    running, installed = Versions(env).now()
    if not installed:
        raise Refused("The SmartSPOT program on this unit does not say which version it is. Nothing can be said to be newer.")
    for have in (installed, running or installed):
        if blob.order(have) is None:
            raise Refused("This unit has '%s', which is no numbered version. Nothing can be said to be newer." % clean(have, 40))
    return max(installed, running or installed, key=blob.order), installed


def _is_newer(env, version):
    """The version that is installed. Refused unless this one is newer than that, and than the one that runs."""
    have, installed = _have(env)
    if blob.order(version) is None:
        raise Refused("'%s' is no numbered version. It cannot be said to be newer than %s." % (clean(version, 40), have))
    if blob.order(version) <= blob.order(have):
        raise Refused("Version %s is not newer than %s, which this unit has. Nothing was changed." % (version, have))
    return installed


def _fits(env, want):
    """The version that is installed. Refused unless what this list is for can be put on this unit."""
    if want.arch != blob.arch_here():
        raise Refused("This update is for another kind of unit (%s; this one is %s)." % (want.arch, blob.arch_here()))
    return _is_newer(env, want.version)


# ---- where updates come from -------------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def _on_the_way():
    """What goes wrong between here and GitHub, in words for who asked."""
    try:
        yield
    except ssl.SSLCertVerificationError:
        raise Refused("GitHub's certificate is not one this unit trusts. Is the unit's clock right?") from None
    except TimeoutError:
        raise Refused("GitHub did not answer in time. Try again in a moment.") from None
    except (http.client.HTTPException, UnicodeError):
        raise Refused("The answer of GitHub was not understood.") from None
    except OSError:
        raise Refused("GitHub could not be reached. Is the unit on the internet?") from None


class Web:
    """The project's releases. What is asked for is all that is said: no name, no number and no version of this unit."""

    def __init__(self, repo=REPO):
        self.repo = repo

    @staticmethod
    def _open(url):
        """(the connection, the answer, the address it came from in the end)"""
        for _ in range(HOPS):
            u = urllib.parse.urlsplit(url)
            if u.scheme != "https" or not HOSTS.fullmatch(u.netloc):
                raise Refused("The release leads to an address that is not GitHub's. Nothing was fetched from there.")
            conn = http.client.HTTPSConnection(u.netloc, timeout=TIME, context=ssl.create_default_context())
            try:
                conn.request("GET", u.path + ("?" + u.query if u.query else ""), headers={"User-Agent": AGENT, "Accept": "*/*"})
                r = conn.getresponse()
                if r.status not in (301, 302, 303, 307, 308):
                    return conn, r, url
            except BaseException:
                conn.close()
                raise
            conn.close()
            url = urllib.parse.urljoin(url, r.getheader("Location") or "")
        raise Refused("The release leads from one address to the next. Nothing was fetched.")

    def newest(self):
        """The version of the newest release, from its tag (v1.2.0: 1.2.0); "" when there is none."""
        with _on_the_way():
            conn, r, url = self._open(self.repo + "/releases/latest")
        conn.close()
        if r.status != 200:
            raise Refused("The releases of SmartSPOT cannot be read (GitHub says %d)." % r.status)
        m = re.fullmatch(r"https://github\.com/[^/]+/[^/]+/releases/tag/v([0-9]+\.[0-9]+\.[0-9]+)", url)
        return m.group(1) if m else ""

    def _file(self, version, name, most):
        """The bytes of a file of a release, piece by piece; none when the release does not have it."""
        with _on_the_way():
            conn, r, _ = self._open("%s/releases/download/v%s/%s" % (self.repo, version, name))
        try:
            if r.status == 404:
                return
            if r.status != 200:
                raise Refused("The update cannot be fetched (GitHub says %d)." % r.status)
            end = time.monotonic() + LONGEST
            while True:
                with _on_the_way():
                    piece = r.read1(65536)              # (what there is by now, so that the time is looked at however slowly it comes)
                if not piece:
                    return
                most -= len(piece)
                if most < 0:
                    raise Refused("The update is larger than one can be.")
                if time.monotonic() > end:
                    raise Refused("The update came too slowly. Try again later.")
                yield piece
        finally:
            conn.close()

    def sums(self, version, arch):
        """The list of sums of a release's update for this kind of unit; b"" when the release has none."""
        return b"".join(self._file(version, blob.name_of(version, arch) + ".sha256", blob.MAX_LIST))

    def archive(self, want):
        return self._file(want.version, want.archive, blob.MAX_ARCHIVE)


# ---- check, fetch, take ------------------------------------------------------------------------------------------------------------

def check(env, web=None):
    """Is there a newer release, with an update for this unit?"""
    web = web or Web()
    with job(env, "software", "checking"):
        have, version = _have(env)[0], web.newest()
        if not version or blob.order(version) <= blob.order(have):
            return note(env, "software", state="current", version=version,
                        said="The newest release is %s. There is nothing newer for this unit." % version if version else "There is no release yet.")
        sums = web.sums(version, blob.arch_here())
        if not sums:
            return note(env, "software", state="without", version=version,
                        said="Release %s is newer, but it has no update for this unit (%s). It needs a new SD card." % (version, blob.arch_here()))
        _asked_for(blob.read(sums), version)
        return note(env, "software", state="available", version=version, said="Version %s is available. It is not on this unit yet." % version)


def _asked_for(want, version):
    if want.version != version:
        raise Refused("That is an update to %s, and not to %s." % (want.version, clean(version, 40)))
    return want


def _keep(env, sums, pieces):
    """An update into STORE, looked through; what was there before is gone first. From here on it can be applied."""
    want = blob.read(sums)
    _fits(env, want)
    shutil.rmtree(env.p(STORE), ignore_errors=True)
    os.makedirs(env.p(STORE), mode=0o700)
    with open(env.p(ARCHIVE), "wb") as f:
        for piece in pieces(want):
            f.write(piece)
    try:
        blob.look(env.p(ARCHIVE), want)
    except Refused:
        os.remove(env.p(ARCHIVE))
        raise
    write_file(env.p(LIST), sums, 0o600)
    return note(env, "software", state="ready", version=want.version,
                said="Version %s is on this unit and was checked. Nothing that runs has changed yet." % want.version)


def fetch(env, version, web=None):
    """The update of that release, downloaded and looked through."""
    web = web or Web()
    with job(env, "software", "fetching", version=version):
        _is_newer(env, version)
        sums = web.sums(version, blob.arch_here())
        if not sums:
            raise Refused("Release %s has no update for this unit (%s)." % (version, blob.arch_here()))
        _asked_for(blob.read(sums), version)
        return _keep(env, sums, web.archive)


def take(env, path):
    """... or one that somebody has copied to the unit: the archive at this path, with its list of sums beside it."""
    with job(env, "software", "fetching"):
        with open(path + ".sha256", "rb") as f:
            sums = f.read(blob.MAX_LIST + 1)

        def pieces(_want):
            with open(path, "rb") as g:
                while piece := g.read(1 << 20):
                    yield piece
        return _keep(env, sums, pieces)


# ---- apply, and undo ---------------------------------------------------------------------------------------------------------------

def _sync(*dirs):
    """The names in these directories are on the disk as they are now."""
    for d in dirs:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _put(path, data, mode):
    """A new file, all of it, and on the disk; or an error."""
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(fd, mode)
        f.write(data)
        f.flush()
        os.fsync(fd)


def _in_use(env, want):
    """[[name in the archive, is there such a file on the unit now], ...]. Refused when something is not as `make install` leaves it: what somebody has
    changed by hand is not moved about."""
    root, dev, files = os.path.realpath(env.p("/")), os.stat(env.p(HERE)).st_dev, []
    for name in sorted(want.files):
        place = blob.place(name)
        parent, away = env.p(os.path.dirname(place)), "%s is not where the image has it (a link, or another file system). Nothing was changed." % os.path.dirname(place)
        if os.path.realpath(parent) != os.path.join(root, os.path.dirname(place).lstrip("/")):      # looked at first: no directory is made through a link
            raise Refused(away)
        os.makedirs(parent, mode=0o755, exist_ok=True)
        if os.stat(parent).st_dev != dev:
            raise Refused(away)
        there = os.path.lexists(env.p(place))
        if there and (os.path.islink(env.p(place)) or not os.path.isfile(env.p(place))):
            raise Refused("%s is not a plain file on this unit. Nothing was changed." % place)
        files.append([name, there])
    return files


def _parents(env, files):
    return sorted({os.path.dirname(env.p(blob.place(name))) for name, _ in files})


def _undo(env):
    """What the journal says did not take place: the files of OLD are the ones in use again. As often as it is needed; what is back already stays."""
    try:
        j = json.loads(read_text(env.p(JOURNAL)))
        files, version = [(str(name), bool(there)) for name, there in j["files"]], str(j["to"])
        places = [(env.p(blob.place(name)), env.p(OLD + "/" + name), there) for name, there in files]
    except (ValueError, KeyError, TypeError):
        raise Refused("%s cannot be read, so it is not known what to put back." % JOURNAL) from None
    for live, old, there in places:
        if not there:
            with contextlib.suppress(FileNotFoundError):
                os.remove(live)
        elif os.path.lexists(old):
            os.replace(old, live)
    _sync(*_parents(env, files))
    env.systemctl("daemon-reload")
    os.remove(env.p(JOURNAL))
    _sync(env.p(HERE))
    shutil.rmtree(env.p(OLD), ignore_errors=True)
    shutil.rmtree(env.p(NEW), ignore_errors=True)
    return version


def _stage(env, want):
    """Step 1: the files into NEW, as they come out of an archive that is right, and the new program tried there."""
    shutil.rmtree(env.p(NEW), ignore_errors=True)
    os.makedirs(env.p(NEW), mode=0o755)
    blob.look(env.p(ARCHIVE), want, lambda name, data: _put(env.p(NEW + "/" + name), data, 0o755 if name == blob.PROGRAM else 0o644))
    program, live = env.p(NEW + "/" + blob.PROGRAM), env.p(blob.PREFIX + "/" + blob.PROGRAM)
    if blob.plain(says(env, program, before=ITS_USER)[0]) != want.version:
        raise Refused("The program in this update does not run on this unit, or is not the version it is said to be. Nothing was changed.")
    if not says(env, program, env.node_conf, ITS_USER)[1] and says(env, live, env.node_conf, ITS_USER)[1]:
        raise Refused("The program in this update does not start with this unit's configuration. Nothing was changed.")


def _swap(env, want, was):
    """Steps 2 to 5."""
    files, journal = _in_use(env, want), env.p(JOURNAL)
    for path in (env.p(DONE), journal + ".new"):        # the files that the first one speaks of go now; the other is of an apply that got no further
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
    _sync(env.p(HERE))
    shutil.rmtree(env.p(OLD), ignore_errors=True)
    os.makedirs(env.p(OLD), mode=0o755)
    for name, there in files:
        if there:
            os.makedirs(os.path.dirname(env.p(OLD + "/" + name)), mode=0o755, exist_ok=True)
            os.link(env.p(blob.place(name)), env.p(OLD + "/" + name))
    for top in (NEW, OLD):
        _sync(*(d for d, _, _ in os.walk(env.p(top))))
    _put(journal + ".new", json.dumps({"from": was, "to": want.version, "files": files}).encode("ascii"), 0o600)
    os.replace(journal + ".new", journal)
    try:
        _sync(env.p(HERE))
        for name, _ in files:
            os.replace(env.p(NEW + "/" + name), env.p(blob.place(name)))
        _sync(*_parents(env, files))
        env.systemctl("daemon-reload")
        if "LoadState=loaded" not in env.systemctl("show", PROGRAM_UNIT, "-pLoadState")[1].split():
            raise Refused("systemd does not take the unit file of this update. The previous files are back.")
        os.replace(journal, env.p(DONE))
    except BaseException:
        _undo(env)
        raise
    with contextlib.suppress(OSError):                  # (when this one does not get to the disk, the next start finds the journal, and undoes it)
        _sync(env.p(HERE))


def apply(env, version):
    """The update in STORE put in place (module docstring)."""
    with job(env, "software", "applying", version=version):
        os.makedirs(env.p(HERE), mode=0o755, exist_ok=True)
        try:
            with open(env.p(LIST), "rb") as f:
                want = blob.read(f.read(blob.MAX_LIST + 1))
        except FileNotFoundError:
            raise Refused("There is no update on this unit. Download it first.") from None
        was = _fits(env, _asked_for(want, version))
        _stage(env, want)
        _swap(env, want, was)
        got = {"state": "applied", "version": version, "said": APPLIED % version}
        with contextlib.suppress(OSError):              # it is in place, whether that can be written down or not (look() sees it all the same)
            note(env, "software", **got)
        shutil.rmtree(env.p(NEW), ignore_errors=True)
        shutil.rmtree(env.p(STORE), ignore_errors=True)
        return got


def recover(env):
    """When an apply was interrupted, the files from before it are put back. None when there was nothing to do."""
    if not os.path.lexists(env.p(JOURNAL)):
        return None
    with alone(env, "software"):
        if not os.path.lexists(env.p(JOURNAL)):         # it was on its way still, and has got to its end meanwhile
            return None
        version = _undo(env)
        return note(env, "software", state="undone", version=version,
                    said="The update to %s was interrupted and is undone. The previous files are back." % version)


def back(env):
    """The files from before the last apply again: from here on that is one that did not get to its end."""
    with alone(env, "software"):
        try:
            was = str(json.loads(read_text(env.p(DONE)))["from"])
        except (ValueError, KeyError, TypeError):
            raise Refused("There is no version to go back to on this unit.") from None
        os.replace(env.p(DONE), env.p(JOURNAL))
        _sync(env.p(HERE))
        _undo(env)
        return note(env, "software", state="back", version=was, said="Version %s is in place again. Restart this unit to run it." % was)
