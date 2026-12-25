# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""A card as the image made it: nobody has set this unit up yet, and nobody can know its setup code.

The unit makes its setup code at its first start, and writes it to SMARTSPOT-ACCESS.txt on its SD card (and on a
screen, when one is connected). Who has just flashed a card and has no screen can only read it from the card, and a
card is not to be taken out of a unit that runs. So until somebody has set the unit up, Shut down… on its first page
(the sign-in page of its own network, the page of the setup network) is the question with its yes and its no, and asks
for no code (portal.py, powerpage.py, power.py). Nothing else is opened by it: the settings stay behind the setup code,
Reboot and Halt behind signing in, and the HTTPS frontend has no Shut down… before signing in at all.

Which card that is, one note says (MARKER): image/customize.sh writes it into every image, and nothing else ever does.
It is root's, 0644, and holds exactly TEXT; anything else there (another text, another owner or mode, a link, a second
name for the same file, a directory that others may write to) counts as no note, and so does a note that cannot be
read. A unit that was brought up to date in place never had it: it is never taken for a new one.

The note is taken away for good, and the controller writes down why (state.json, RECORD), as soon as
  - smartspot-setup.txt is found on the boot partition (provision.py takes the note away before it does anything of
    it), or that partition has smartspot-setup.done.txt (it was set up from there before);
  - somebody gives this unit's setup code (signing in, or for Shut down…), or a setup code is set, made or shown for
    root: who has the code needs no exception; an SSH key is added (on the page of the setup network too): who holds
    it may use sudo, and so read the code;
  - the hotspot program's configuration has a callsign, given on a page, by the helper or by hand: a unit with a
    callsign is a hotspot on the air. A configuration that cannot be read as the image's can (it is not there, not a
    file, not text, too large, without its callsign line) counts as one that has;
  - anything is changed through the controller that the page of the setup network does not do without the setup code
    (the radio, the links, the buttons, the name, Tailscale, the setup network switched off or on, ...), or an HTTPS
    frontend is named for the pages;
  - the boot partition cannot be looked at, or state.json was found broken once (state.json.unreadable is kept).
What the page of the setup network does without the setup code and that gives nobody the code (a Wi-Fi network to
join or to forget, its own passphrase, the country) leaves it as it was: the owner still cannot know the code, and the
unit is not on the air.
But that, and every other request that changes something, makes a question about Shut down… that is open at that
moment worth nothing (daemon.py: the epoch), and so does the note going away: what was confirmed then is not this unit
any more.

Nothing ever opens it again: not signing out, not a callsign taken away, not a configuration gone missing, not a lost
network, not a restart of the controller or of the unit.
"""
import contextlib
import fcntl
import os
import stat
import time

from . import nodeconf

MARKER = "/etc/smartspot-setup/factory-new"
TEXT = ("As the image made it: nobody has set up this unit yet, so Shut down... before signing in needs no setup code. "
        "The setup service takes this note away for good once it is set up.\n")
RECORD = "factory"              # in state.json: that, why and when it was closed; it stays there
WAIT = 3.0                      # seconds the controller waits for provision.py to let go of the lock (held); then it is a no
CONF_MAX = 256 * 1024           # the hotspot program's configuration is far smaller


def _ids(env):
    """Whose the note and its directory are: root's (in the tests: the test's own user)."""
    return (os.getuid(), os.getgid()) if env.test else (0, 0)


def present(env):
    """Is there anything at all where the note is (one that does not count included)?"""
    return os.path.lexists(env.p(MARKER))


def intact(env):
    """Is the note there as the image wrote it? Any doubt, any error: no."""
    path, (uid, gid) = env.p(MARKER), _ids(env)
    try:
        d = os.lstat(os.path.dirname(path))
        if not stat.S_ISDIR(d.st_mode) or d.st_uid != uid or d.st_mode & 0o022:
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or (st.st_uid, st.st_gid) != (uid, gid) or stat.S_IMODE(st.st_mode) != 0o644
                or st.st_nlink != 1 or st.st_size != len(TEXT)):
            return False
        return os.read(fd, len(TEXT) + 1) == TEXT.encode("ascii")
    except OSError:
        return False
    finally:
        os.close(fd)


def evidence(env):
    """Why this unit counts as set up, by what it has on itself; "" when nothing says so. What cannot be looked at says so too."""
    from .provision import DONE, FILE          # (provision.py imports this module)
    fw = env.fw_dir
    try:
        if not fw or not stat.S_ISDIR(os.stat(fw).st_mode):
            return "the boot partition cannot be looked at"
    except OSError:
        return "the boot partition cannot be looked at"
    for name in (FILE, DONE):
        if os.path.lexists(fw + "/" + name):
            return "the boot partition has " + name
    if os.path.lexists(env.state_dir + "/state.json.unreadable"):
        return "the state of the setup service could not be read once"
    return configured(env)


def configured(env):
    """Does the hotspot program's configuration say this unit is set up: a callsign, or no file as the image's? "" when not."""
    try:
        fd = os.open(env.node_conf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return "the configuration of the hotspot program cannot be read"
    with os.fdopen(fd, "rb") as f:
        try:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return "the configuration of the hotspot program is not a file"
            raw = f.read(CONF_MAX + 1)
        except OSError:
            return "the configuration of the hotspot program cannot be read"
    if len(raw) > CONF_MAX:
        return "the configuration of the hotspot program is larger than any the image has"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "the configuration of the hotspot program is not text"
    call = nodeconf.get_key(text, "node", "callsign")
    if call is None:
        return "the configuration of the hotspot program has no callsign line"
    return "" if call.upper() == nodeconf.PLACEHOLDER else "the hotspot program has a callsign"


@contextlib.contextmanager
def held(env, wait=WAIT):
    """The note's directory, locked (flock). provision.py takes it to take the note away, and the controller from its last look at
    the note until the command has been given: a setup from the boot partition never begins in between. Yields whether it
    was had within wait seconds; when it was not, nothing that needs it is to be done."""
    try:
        fd = os.open(env.p(os.path.dirname(MARKER)), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        fd = None
    got, end = False, time.monotonic() + wait
    try:
        while fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.05)
            except OSError:
                break
        yield got
    finally:
        if fd is not None:
            os.close(fd)                        # and with it the lock


def close(env, log=lambda text: None):
    """Takes the note away, for good: no program makes it again. True when it is gone (or was not there)."""
    path = env.p(MARKER)
    try:
        os.unlink(path)
    except FileNotFoundError:
        return True
    except OSError as e:
        log("the note of a card as the image made it could not be taken away: %s" % (e.strerror or e))
        return False
    try:
        fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
    return True
