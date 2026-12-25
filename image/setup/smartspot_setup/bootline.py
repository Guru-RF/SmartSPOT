# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-bootline: the words SmartSPOT puts on the kernel's command line.

The kernel is started with one line of words, cmdline.txt on the firmware
partition. Raspberry Pi OS writes it, its first start rewrites it (the root
partition's own identifier, "resize" taken out), and what is in it decides
whether a unit starts at all. So this program does little to that line, the
same wherever it is used (image/customize.sh for every image, and by hand on a
unit that was made before): it adds words of SmartSPOT's own at the end when
the line does not say anything on that matter yet, and it can take its words
for the logo out again. Every other word stays as it is, byte for byte and in
its place: nothing else is taken out, moved or put in another order, and no
word is ever there twice because of this program. It never sets a mode for the
display, and it never touches the words for the root partition (root=,
rootfstype=, rootwait, resize, init=) or for a console.

    hotplug   vc4.force_hotplug=1: the first HDMI socket (HDMI-A-1, the one
              next to the power socket on a Pi 4 or 5, the only one of a Pi
              Zero 2 W or 3) counts as connected, whatever the monitor says.
              A monitor that is asleep, or one behind a switch, tells the
              kernel nothing when the unit starts; the kernel then has no
              display, and the screen at the unit (hdmi.py) stays dark until
              somebody pulls the plug and puts it back. With the word the
              kernel asks that socket's monitor what it can do, as for any
              other, and takes what it answers: no mode is set here, and none
              is forced. It is a number of bits: 1 the first socket, 2 the
              second, 3 both, 0 none.
              A line that says something on this already is left alone,
              whatever it says: =2 or =3 for a monitor on the second socket
              of a Pi 4 or 5, =0 for a unit that is to go by the monitor
              alone. (The kernel reads vc4.force-hotplug as the same word;
              so does this.) A line that has it more than once is refused:
              which one is meant is not for this program to say.

    splash    quiet splash plymouth.ignore-serial-consoles logo.nologo: the
              SmartSPOT logo while the unit starts (Plymouth, with the theme
              image/plymouth/smartspot; it has to be installed, which is not
              this program's business), and a start without its messages on
              the screen. "splash" has Plymouth show the logo; "quiet" has the
              kernel write only errors to the console and systemd only what
              fails or takes long; "plymouth.ignore-serial-consoles" has
              Plymouth draw on the display also when a serial console is
              named; "logo.nologo" takes the kernel's own raspberries away.
              Nothing is lost by it: the kernel's messages and those of every
              service are in the journal as before (journalctl -b, dmesg).
              Each word is added only when it is not there. A line that is set
              for another kind of start (nosplash, plymouth.enable=0,
              loglevel=, debug, ignore_loglevel) is refused: somebody wrote
              that by hand, and these words are not put beside it.

    nosplash  those four words out again, each wherever it is and whoever put
              it there: the start as it was, with its messages and without a
              logo, whatever is installed. It is the way back when a start
              with the logo shows nothing. (With the card in another computer:
              take the word splash out of cmdline.txt on its small partition.)

    smartspot-bootline show FILE                   what the line says on these matters; changes nothing
    smartspot-bootline hotplug FILE                the default above, when the line says nothing yet
    smartspot-bootline splash FILE                 the four words, each when it is not there
    smartspot-bootline nosplash FILE               the four words out again
    smartspot-bootline hotplug|splash|nosplash --dry-run FILE   what that would do; changes nothing

FILE is replaced in one step (a new file beside it, then its name), and only
when something is to change: a second run changes nothing. Exit status: 0 done,
or nothing to do; 1 refused, and the file is as it was; 2 not asked properly.
"""
import os
import stat
import sys

HOTPLUG = "vc4.force_hotplug"
HOTPLUG_DEFAULT = "1"                       # HDMI-A-1
HOTPLUG_SAYS = {"0": "no HDMI socket counts as connected by itself: the kernel goes by what the monitor says",
                "1": "the first HDMI socket (HDMI-A-1) counts as connected",
                "2": "the second HDMI socket (HDMI-A-2) counts as connected",
                "3": "both HDMI sockets count as connected"}
SPLASH = ("quiet", "splash", "plymouth.ignore-serial-consoles", "logo.nologo")
SPLASH_SAYS = "the logo while the unit starts, and a start without its messages on the screen"
# A line with one of these is set for another kind of start, by hand: the words of SPLASH are not put beside it.
AGAINST_WORDS = ("nosplash", "plymouth.enable=0")
AGAINST_NAMES = ("loglevel", "debug", "ignore_loglevel")
MAX = 4096                                  # bytes: more than the firmware takes of this file
NEW = ".smartspot-new"


class Refused(Exception):
    """The line is not one this program changes."""


def spans(body):
    """[(word, where it starts, where it ends)]: the words of the line as the kernel takes them, apart at blanks, but
    for what is between double quotes."""
    out, start, quoted = [], None, False
    for i, c in enumerate(body):
        if c == '"':
            quoted = not quoted
        if c in " \t" and not quoted:
            if start is not None:
                out.append((body[start:i], start, i))
            start = None
        elif start is None:
            start = i
    if quoted:
        raise Refused("has a double quote that is not closed")
    if start is not None:
        out.append((body[start:], start, len(body)))
    return out


def split(body):
    """The words of the line."""
    return [word for word, _a, _b in spans(body)]


def parse(text):
    """(the line, how it ends, its words). Refused when it is not one line of plain characters."""
    if not isinstance(text, str) or not text.isascii():
        raise Refused("is not plain ASCII")
    body = text.rstrip("\r\n")
    end = text[len(body):]
    if "\n" in body or "\r" in body or end not in ("", "\n", "\r\n"):
        raise Refused("is not one line")
    if any(ord(c) < 32 and c != "\t" or ord(c) == 127 for c in body):
        raise Refused("has a character that is none of a command line")
    words = split(body)
    if not words:
        raise Refused("is empty")
    return body, end, words


def name(word):
    """What a word is about: what is before its "=", with - and _ the same, as the kernel takes it."""
    return word.split("=", 1)[0].replace("-", "_")


def about(words, what):
    return [w for w in words if name(w) == what]


def hotplug(text):
    """The default for HDMI: (the line as it is to be, "added" or "kept", the word it has on this now)."""
    body, end, words = parse(text)
    have = about(words, HOTPLUG)
    if len(have) > 1:
        raise Refused("has %s more than once (%s)" % (HOTPLUG, " ".join(have)))
    if have:
        return text, "kept", have[0]
    word = "%s=%s" % (HOTPLUG, HOTPLUG_DEFAULT)
    return body + ("" if body[-1] in " \t" else " ") + word + end, "added", word


def against(words):
    """The words that set the line for another kind of start than the one with the logo."""
    return [w for w in words if w in AGAINST_WORDS or name(w) in AGAINST_NAMES]


def there(words):
    """Which of the words of SPLASH the line has. logo.nologo counts with whatever value it was given."""
    return [w for w in SPLASH if w in words or w == "logo.nologo" and about(words, "logo.nologo")]


def splash(text):
    """The logo and a quiet start: (the line as it is to be, the words added, the words that were there)."""
    body, end, words = parse(text)
    other = against(words)
    if other:
        raise Refused("is set for another kind of start (%s): the words for the logo are not put beside that" % " ".join(other))
    twice = [w for w in SPLASH if len([x for x in words if x == w or w == "logo.nologo" and name(x) == "logo.nologo"]) > 1]
    if twice:
        raise Refused("has %s more than once" % " ".join(twice))
    have = there(words)
    add = [w for w in SPLASH if w not in have]
    if not add:
        return text, [], have
    return body + ("" if body[-1] in " \t" else " ") + " ".join(add) + end, add, have


def nosplash(text):
    """Without the words of SPLASH: (the line as it is to be, the words taken out). Each goes with one blank beside
    it (the one before it; for the first word of the line the one after it), and nothing else changes."""
    body, end, _words = parse(text)
    cut, gone = [], []
    for word, a, b in spans(body):
        if word not in SPLASH:
            continue
        gone.append(word)
        if a > 0 and body[a - 1] in " \t" and not (cut and cut[-1][1] == a):
            cut.append((a - 1, b))
        elif b < len(body) and body[b] in " \t":
            cut.append((a, b + 1))
        else:
            cut.append((a, b))
    if not gone:
        return text, []
    new, at = "", 0
    for a, b in cut:
        new, at = new + body[at:a], b
    new += body[at:]
    if not split(new):
        raise Refused("would be left without a word")
    return new + end, gone


def says(text):
    """What the line says on the matters of this program, for somebody to read."""
    _body, _end, words = parse(text)
    have = about(words, HOTPLUG)
    if not have:
        out = ["no %s: the kernel goes by what the monitor says" % HOTPLUG]
    elif len(have) > 1:
        out = ["%s is there more than once (%s): the kernel takes the last" % (HOTPLUG, " ".join(have))]
    else:
        value = have[0].split("=", 1)[1] if "=" in have[0] else ""
        out = ["%s: %s" % (have[0], HOTPLUG_SAYS.get(value, "not a value this program knows"))]
    modes = about(words, "video")
    out.append("a mode is set by hand (%s): not by SmartSPOT" % " ".join(modes) if modes else "no mode is set: the monitor's own")
    have, other = there(words), against(words)
    if len(have) == len(SPLASH):
        out.append("%s: %s" % (" ".join(SPLASH), SPLASH_SAYS))
    elif have:
        out.append("of the words for the logo, there: %s; not there: %s" % (" ".join(have), " ".join(w for w in SPLASH if w not in have)))
    else:
        out.append("none of the words for the logo (%s): the start shows its messages" % " ".join(SPLASH))
    if other:
        out.append("set by hand for another kind of start: %s" % " ".join(other))
    return out


def read(path):
    """The file's text. Refused when it is not a plain file of a size a command line has."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise Refused("cannot be read (%s)" % e.strerror) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX:
            raise Refused("is not a file of a command line")
        data = os.read(fd, MAX + 1)
    except OSError as e:
        raise Refused("cannot be read (%s)" % e.strerror) from None
    finally:
        os.close(fd)
    try:
        return data.decode("ascii"), stat.S_IMODE(st.st_mode)
    except UnicodeDecodeError:
        raise Refused("is not plain ASCII") from None


def write(path, text, mode):
    """Put text in the file's place, in one step: whoever reads the file has the old line or the new one."""
    new = path + NEW
    try:
        os.unlink(new)                      # what a run that was interrupted left: its own name, nobody else's
    except FileNotFoundError:
        pass
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        data = text.encode("ascii")
        if os.write(fd, data) != len(data):
            raise OSError("short write")
        os.fsync(fd)
    except OSError:
        os.close(fd)
        os.unlink(new)
        raise
    os.close(fd)
    os.replace(new, path)
    try:
        d = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(d)
    except OSError:
        pass
    finally:
        os.close(d)


def change(what, text):
    """(the line as it is to be, what is said when nothing changes, what is said of the change, with "%s" for
    "would be" or nothing)."""
    if what == "hotplug":
        new, did, word = hotplug(text)
        return new, "%s was set before, and is left as it is" % word, "%s %sadded at the end (%s)" % (word, "%s", HOTPLUG_SAYS[HOTPLUG_DEFAULT])
    if what == "splash":
        new, add, have = splash(text)
        return (new, "%s: there before, and the line is left as it is" % " ".join(have),
                "%s %sadded at the end%s (%s)" % (" ".join(add), "%s", "; there before: " + " ".join(have) if have else "", SPLASH_SAYS))
    new, gone = nosplash(text)
    return (new, "none of %s is there: nothing to take out" % " ".join(SPLASH),
            "%s %staken out (the start as it was, with its messages and without a logo)" % (" ".join(gone), "%s"))


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if len(args) != 2 or args[0] not in ("show", "hotplug", "splash", "nosplash") or args[1].startswith("-") or (dry and args[0] == "show"):
        sys.stderr.write(__doc__.split("\n\n")[-2] + "\n")
        return 2
    what, path = args
    label = os.path.basename(path)
    try:
        text, mode = read(path)
        if what == "show":
            for line in says(text):
                sys.stdout.write("%s: %s\n" % (label, line))
            return 0
        new, same, did = change(what, text)
        if new == text:
            sys.stdout.write("%s: %s\n" % (label, same))
            return 0
        if dry:
            sys.stdout.write("%s: %s; nothing was changed\n" % (label, did % "would be "))
            return 0
        write(path, new, mode)
        if read(path)[0] != new:
            sys.stderr.write("smartspot-bootline: %s was written and does not read back as written: look at it before the unit is started again\n" % label)
            return 1
        sys.stdout.write("%s: %s\n" % (label, did % ""))
        return 0
    except Refused as e:
        sys.stderr.write("smartspot-bootline: %s %s. Nothing was changed.\n" % (label, e))
        return 1
    except OSError as e:
        sys.stderr.write("smartspot-bootline: %s could not be written (%s)\n" % (label, e.strerror or e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
