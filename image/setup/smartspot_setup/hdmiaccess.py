# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-hdmi-access: writes the setup access into its place on the screen
on HDMI, and tells nobody what it wrote.

The screen on HDMI (hdmi.py) runs as a user that owns nothing and must never
have this unit's setup code. While there is no dashboard it shows who and where
the unit is, and leaves four lines empty. This program fills them. It is root,
it is started for one request and ends (smartspot-hdmi-access.socket), and all
it can do is this:

  it writes to one console, the one named when it is started (the unit file
      says /dev/tty7): a device of the kernel's own consoles and nothing
      else, checked again here. Not to a file, a pipe, a socket or a network:
      what it writes can be read on the display and nowhere.
  it shows the setup code, and the passphrase of the setup network, only
      when two things hold. The setup service has put them on the unit's own
      screen: its notes in /run/issue.d, which a login prompt shows above
      itself (netctl.py). And the setup service says, asked right now, that
      nobody has set this unit up yet (daemon.py, "first-off-get", its word
      "as_made": a card as the image made it, factory.py; whether it has a
      network does not count): such a unit has no callsign and is not
      on the air, and its owner cannot know the code yet. In every other
      case, and whenever one of the two cannot be told for sure (no answer, a
      note that is not as the setup service writes it), the lines say where
      the code is, and not the code: on a unit that has been set up it is
      never shown here.
  whoever asks tells it nothing: where the lines are follows from the size
      of the console (band_place(), the one rule hdmiview.py draws around),
      and what they say from the unit alone. The answer is one of two words:
      "access" (the code is on the display) or "safe" (it is not).

Nothing is kept, and SMARTSPOT-ACCESS.txt is never opened: only whether it is
there is looked at. Nothing is logged but this: when it ends without having
written, one line says why (gone()), and never what is, was or would have been
on the display. Without that line a unit says "status=1" and no more.
"""
import errno
import fcntl
import json
import os
import pwd
import re
import signal
import socket
import stat
import struct
import sys
import termios

from .env import from_process

BAND_ROWS = 4
BAND_FITS = 74                  # cells of a line on a console of 80: what is said here is no longer than that
WAIT = 4                        # s for all of it; then it ends, whatever it was doing (hdmi.py waits ACCESS_WAIT, which is longer)
ASK_WAIT = 2.5                  # s the setup service has for its answer
NOTE_MAX = 1024                 # bytes one of the setup service's notes has at most
CODE_NOTE = "/run/issue.d/smartspot-code.issue"
SETUP_NOTE = "/run/issue.d/smartspot-setup.issue"
# The two notes, word for word as netctl.py writes them (_code_banner(), _banner()).
CODE_FORM = re.compile(r"\nSmartSPOT setup on your network: http://[^\n]{1,80}\n  setup code ([^\n]{1,80})\n\n")
SETUP_FORM = re.compile(r"\nSmartSPOT setup: join the Wi-Fi network ([^\n]{1,40})\n  passphrase ([^\n]{1,80})\n  then open http://[^\n]{1,60}/\n\n")
CONSOLE = re.compile(r"/dev/tty([1-9]|[1-5][0-9]|6[0-3])")
ACCESS_FILE = "SMARTSPOT-ACCESS.txt"
PAGES_USER = "smartspot-setup"
# Colours of the screen's own palette (hdmiscreen.py), as the console is told them: plain, a label, what counts.
PLAIN, LABEL, VALUE = "\x1b[0;37;40m", "\x1b[0;1;30;40m", "\x1b[0;33;40m"
CODE_LABEL, PASS_LABEL = "  Setup code        ", "  Wi-Fi passphrase  "


def band_place(rows, cols):
    """(top, left, height, width) of the setup access on a console of that size: the cells this program writes, and
    hdmiview.fallback() leaves alone. One rule for both programs: the one that writes there is told nothing by the other."""
    width = max(20, min(cols - 6, 92))
    return max(3, rows - 4 - BAND_ROWS), max(0, (cols - width) // 2), BAND_ROWS, width


def ask(env, req, timeout=ASK_WAIT):
    """One request to the controller (as daemon.ask): its answer, None when there is none."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(env.run_dir + "/control.sock")
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while b"\n" not in data and len(data) < 1 << 20:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        ans = json.loads(data.decode("utf-8"))
        return ans if isinstance(ans, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        s.close()


def nobody_yet(env):
    """True: the setup service says nobody has set this unit up. False: somebody has. None: it does not say."""
    ans = ask(env, {"op": "first-off-get"})
    if ans is None or ans.get("ok") is not True or not isinstance(ans.get("as_made"), bool):
        return None
    return ans["as_made"]


def note(env, path, form):
    """What one of the setup service's notes for a screen says, as form takes it apart; None when it is not there,
    is not the setup service's own (a file of root's that nobody else can read), or is not as it writes it."""
    try:
        fd = os.open(env.p(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != (os.getuid() if env.test else 0) or st.st_mode & 0o077 or st.st_size > NOTE_MAX:
            return None
        m = form.fullmatch(os.read(fd, NOTE_MAX + 1).decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    if m is None or any(not c.isprintable() for g in m.groups() for c in g):
        return None
    return m.groups()


def on_card(env):
    """Is SMARTSPOT-ACCESS.txt on the SD card? Looked at, never opened. None when the card's partition is not there."""
    fw = env.fw_dir
    if not fw:
        return None
    try:
        return stat.S_ISREG(os.lstat(fw + "/" + ACCESS_FILE).st_mode)
    except OSError:
        return False


def lines(env, width=BAND_FITS):
    """("access" or "safe", the four lines as [(colour, text), ...] each), for a place that many cells wide. What is
    said is no longer than BAND_FITS; a code or a passphrase that does not fit whole is not shown in part: then it is as
    if it were not there, and the lines say where it is."""
    where = {True: "It is in %s on the SD card, which any computer can read." % ACCESS_FILE,
             False: "%s is not on the SD card yet: the unit writes it." % ACCESS_FILE,
             None: "The SD card's small partition cannot be looked at right now."}[on_card(env)]
    logged = [(PLAIN, "Logged in on the unit: "), (VALUE, "sudo smartspot-helper setup-code")]
    new = nobody_yet(env)
    if new is None:
        return "safe", [[(PLAIN, "The setup service does not answer (yet): no setup code is shown here.")],
                        [(PLAIN, where)], logged, []]
    if not new:
        return "safe", [[(PLAIN, "This unit has been set up: its setup code is not shown on this screen.")],
                        [(PLAIN, where)], logged, []]
    code, setup = note(env, CODE_NOTE, CODE_FORM), note(env, SETUP_NOTE, SETUP_FORM)
    if code is not None and len(CODE_LABEL) + len(code[0]) > width:
        code = None
    if setup is not None and len(PASS_LABEL) + len(setup[1]) > width:
        setup = None
    if code is None and setup is None:
        return "safe", [[(PLAIN, "Nobody has set this unit up yet. Its setup code is not on this screen.")],
                        [(PLAIN, where)], logged, []]
    out = [[(PLAIN, "Nobody has set this unit up yet, so its setup access is shown here:")]]
    if code is not None:
        out.append([(LABEL, CODE_LABEL), (VALUE, code[0])])
    if setup is not None:
        of = "  (Wi-Fi %s)" % setup[0]
        out.append([(LABEL, PASS_LABEL), (VALUE, setup[1])] + ([(LABEL, of)] if len(PASS_LABEL) + len(setup[1]) + len(of) <= width else []))
    out.append([(PLAIN, "Shown until the unit is set up. It stays in %s." % ACCESS_FILE)])
    return "access", out[:BAND_ROWS] + [[]] * (BAND_ROWS - len(out))


def console(env, path):
    """The console to write to, opened: a file descriptor. OSError when it is not one of the kernel's consoles."""
    if not env.test and not CONSOLE.fullmatch(path):
        raise OSError("not a console: %r" % (path,))
    fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISCHR(st.st_mode) or not os.isatty(fd):
            raise OSError("not a terminal: %r" % (path,))
        if not env.test and (os.major(st.st_rdev), os.minor(st.st_rdev)) != (4, int(CONSOLE.fullmatch(path).group(1))):
            raise OSError("not a console: %r" % (path,))
    except OSError:
        os.close(fd)
        raise
    return fd


def render(place, rows):
    """The bytes that put rows into place: every cell of it, and the cursor and colours back as they were."""
    top, left, height, width = place
    out = ["\x1b7"]
    for i in range(height):
        out.append("\x1b[%d;%dH" % (top + i + 1, left + 1))
        room = width
        for colour, text in rows[i] if i < len(rows) else []:
            text = "".join(c if c.isprintable() else "?" for c in text)[:room]
            if text:
                out.append(colour + text)
                room -= len(text)
        out.append(PLAIN + " " * room)
    out.append("\x1b8")
    return "".join(out).encode("utf-8")


def may_ask(env, conn):
    """Is it the pages' user (or root) at the other end?"""
    try:
        _pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    except OSError:
        return False
    if env.test:
        return uid == os.getuid()
    try:
        return uid in (0, pwd.getpwnam(PAGES_USER).pw_uid)
    except KeyError:
        return uid == 0


def gone(why, e=None):
    """It ends without having written: one line that says why, for the journal of the unit. Its unit drops what is
    less than a notice (LogLevelMax=notice), and a line with no mark in front is less: the mark (<4>, a warning as
    systemd reads it) is what lets this one through. Why, and where it stopped, in words that are written down
    here: never anything of what is, was or would have been written, and nothing that was read. The exit status
    is 1."""
    if e is not None:
        why += " (%s)" % (errno.errorcode.get(e.errno, "error %s" % e.errno) if e.errno else type(e).__name__)
    sys.stderr.write("<4>smartspot-hdmi-access: %s\n" % why)
    return 1


def main():
    """run(), and when that ends by something nobody foresaw, it is said in the same one line: what kind of fault it
    is and at which line of which file, and nothing else, for what a fault says of itself can hold what it worked
    on. Without this a unit shows "status=1" and no more: what Python writes of a fault has no mark in front, and
    the helper's unit drops it."""
    try:
        return run()
    except Exception as e:                              # pylint: disable=broad-exception-caught
        tb = e.__traceback__
        while tb.tb_next is not None:
            tb = tb.tb_next
        return gone("ended by a fault nobody foresaw: %s at line %d of %s" % (type(e).__name__, tb.tb_lineno, os.path.basename(tb.tb_frame.f_code.co_filename)))


def run():
    signal.alarm(WAIT)
    env = from_process("smartspot-hdmi-access")
    if len(sys.argv) != 2:
        sys.stderr.write("usage: smartspot-hdmi-access /dev/ttyN   (started by smartspot-hdmi-access.socket, one request on its standard input)\n")
        return 2
    try:
        conn = socket.socket(fileno=os.dup(0))
        if conn.family != socket.AF_UNIX or not may_ask(env, conn):
            return gone("not asked by the screen's user on its socket: nothing is written")
    except OSError as e:
        return gone("its standard input is not the connection of somebody who asks", e)
    try:
        conn.settimeout(ASK_WAIT)
        if not conn.recv(256).endswith(b"\n"):          # one line: it says nothing that counts here
            return gone("what was asked is not one line: nothing is written")
    except OSError as e:
        return gone("nothing was asked in time: nothing is written", e)
    try:
        fd = console(env, sys.argv[1])
    except OSError as e:
        return gone("the console cannot be opened to write to: nothing is written", e)
    shown, why = None, None
    try:
        rows, cols = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))[:2]
        if rows >= 16 and cols >= 40:
            place = band_place(rows, cols)
            what, text = lines(env, place[3])
            data = render(place, text)
            if os.write(fd, data) == len(data):
                shown = what
            else:
                why = gone("the console took only a part of the lines")
        else:
            why = gone("the console is too small for the lines: nothing is written")
    except OSError as e:
        why = gone("the console could not be written to", e)
    finally:
        os.close(fd)
    try:
        conn.sendall((json.dumps({"ok": shown is not None, "shown": shown}) + "\n").encode())
    except OSError as e:
        return gone("the answer could not be given to who asked", e)
    return 0 if shown else why or 1
