# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The keyboard of the screen on HDMI (hdmi.py): what a Linux console gives a
program that reads it, made into the few keys that screen knows.

The console is read as it is (no raw scancodes: the unit's own keyboard layout
counts, as for a login prompt). So a key is the characters the console sends
for it, and three things have to be told apart here that a browser tells a
page by itself:

  a key and a key with something held    Alt and a key come as ESC and that
      key; Ctrl and a letter as a control character; a cursor key with
      something held, where a keyboard layout sends that at all, as a longer
      sequence. None of them is a key of this screen: they do nothing. Shift
      and Caps Lock give the same capital letter; the console can be asked
      which keys are held right now (held(), TIOCLINUX), and a capital that
      came with Shift held does nothing either, while one from Caps Lock is
      the key. Where that cannot be asked (not a console: the tests) a
      capital letter is the key.

  a key and the same key held down       the console repeats a held key by
      itself, and nothing says that it is a repeat. A key that does something
      (Once) counts when it was not seen for HOLD seconds: a key that is held
      does its thing once, however long, and so does one pressed twice in a
      hurry. Cursor keys repeat.

  Esc and the start of a sequence        a lone ESC is the Esc key when
      nothing follows it within ESC_WAIT.

And one thing a keyboard cannot do but a fault can: the console gives a key's
characters in one piece, so what comes in a burst (the rest of a sequence that
was cut in two, a stuck buffer) is not somebody pressing a key. hdmi.py lets a
key do something only when it came alone (alone()), and not right after an ESC
that did not turn out to be a whole key of its own (quiet(), ESC_QUIET: the Esc
key, a sequence that stopped halfway): when in doubt, nothing is done.

Nothing here knows what a key does.
"""
import codecs

ESC_WAIT = 0.06         # s after an ESC in which the rest of a sequence comes; kept short: Esc is a key too
HOLD = 1.2              # s a key that does something must not have been seen, to count again (the console's own
                        # repeat starts after 0.25 s by default and can be set to 1 s at most: kbdrate)
HOLD_VIEW = 0.5         # the same for a key that only changes what is shown
ESC_QUIET = 0.3         # s after an ESC that was no whole key in which no key does anything: what follows may be its rest
MAX_SEQ = 16            # bytes of one escape sequence; a longer one is dropped whole

# What the console says is held (TIOCL_GETSHIFTSTATE): bit numbers of linux/keyboard.h.
SHIFT, ALTGR, CTRL, ALT, SHIFTL, SHIFTR, CTRLL, CTRLR = (1 << n for n in range(8))
WITH_SHIFT = SHIFT | SHIFTL | SHIFTR
WITH_OTHER = ALTGR | CTRL | ALT | CTRLL | CTRLR


class Keys:
    """feed() what was read, and get keys: ("char", "p"), ("left",), ("right",), ("enter",), ("esc",),
    ("backspace",), and ("ignored", why) for everything that is no key of this screen (told, so that a test can
    see that it was understood and dropped, not lost). poll() when nothing came for a while."""

    def __init__(self):
        self.buf = b""
        self.at = 0.0                   # when the ESC that buf starts with came
        self.quiet_at = None            # when an ESC was last given up as the start of something
        self.text = codecs.getincrementaldecoder("utf-8")("ignore")

    def waiting(self):
        """Is there the start of a sequence that the next bytes, or ESC_WAIT, will decide?"""
        return bool(self.buf)

    def quiet(self, now):
        """Was an ESC given up so shortly before that what is read now may belong to it?"""
        return self.quiet_at is not None and 0 <= now - self.quiet_at < ESC_QUIET

    def feed(self, data, now):
        out = []
        if self.buf and now - self.at > ESC_WAIT:
            out += self._settle(now)
        for b in data:
            out += self._byte(b, now)
        return out

    def poll(self, now):
        return self._settle(now) if self.buf and now - self.at > ESC_WAIT else []

    def _settle(self, now):
        """What was waited for did not come."""
        buf, self.buf, self.quiet_at = self.buf, b"", now
        return [("esc",)] if buf == b"\x1b" else [("ignored", "sequence")]

    def _byte(self, b, now):
        if self.buf:
            self.buf += bytes([b])
            return self._sequence(now)
        if b == 0x1b:
            self.buf, self.at = b"\x1b", now
            self.text.reset()
            return []
        if b in (0x0d, 0x0a):
            return [("enter",)]
        if b in (0x7f, 0x08):
            return [("backspace",)]
        if b < 0x20:
            return [("ignored", "control")]         # Ctrl and a letter, Tab, and the like
        ch = self.text.decode(bytes([b]))
        if not ch:
            return []                               # the middle of a character
        return [("char", c) if c.isprintable() else ("ignored", "character") for c in ch]

    def _sequence(self, now):
        """self.buf starts with ESC and has more: [] while it is not whole, else what it was."""
        buf = self.buf
        if len(buf) > MAX_SEQ:
            self.buf, self.quiet_at = b"", now
            return [("ignored", "sequence")]
        kind = buf[1]
        if kind == 0x1b:                # ESC ESC: Alt and Esc, or Esc held down; the second one starts anew
            self.buf = b"\x1b"
            return [("ignored", "alt")]
        if kind == 0x5b:                # ESC [ ...: a cursor or function key
            if len(buf) == 2:
                return []
            if buf[2] == 0x5b:          # ESC [ [ A: F1 to F5 of the Linux console
                if len(buf) < 4:
                    return []
                self.buf = b""
                return [("ignored", "function")]
            last = buf[-1]
            if 0x40 <= last <= 0x7e:
                self.buf = b""
                if len(buf) == 3 and last == 0x44:
                    return [("left",)]
                if len(buf) == 3 and last == 0x43:
                    return [("right",)]
                return [("ignored", "modified" if b";" in buf else "function")]
            if not 0x20 <= last <= 0x3f:
                self.buf, self.quiet_at = b"", now
                return [("ignored", "sequence")]
            return []
        if kind == 0x4f:                # ESC O x: cursor keys in the other mode, F1 to F4 of other terminals
            if len(buf) < 3:
                return []
            self.buf = b""
            return [("left",)] if buf[2] == 0x44 else [("right",)] if buf[2] == 0x43 else [("ignored", "function")]
        self.buf = b""                  # ESC and a key: Alt was held
        return [("ignored", "alt")]


class Once:
    """A key that does something counts when it was not seen for a while: see the top of this file."""

    def __init__(self):
        self.seen = {}

    def fresh(self, key, now, hold=HOLD):
        """True for a press that counts. Every sight of the key, counted or not, starts the wait anew."""
        last = self.seen.get(key)
        self.seen[key] = now
        return last is None or now - last >= hold or now < last

    def forget(self):
        self.seen.clear()


def alone(keys):
    """Did this one read give one key and nothing else?"""
    return len(keys) == 1


def plain(held):
    """Was a key pressed with nothing held that changes it? held: what the console says is held right now
    (bits as above), None where that cannot be asked."""
    if held is None:
        return True
    if held & WITH_OTHER:
        return False
    return not held & WITH_SHIFT
