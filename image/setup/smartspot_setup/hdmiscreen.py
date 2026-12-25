# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The screen on HDMI as a grid of characters: what hdmi.py draws on, and how
that gets onto a Linux console.

The picture is text on the kernel's own console (fbcon), not graphics of this
program's own: the kernel finds the display, sets its mode, follows a monitor
that is plugged in or wakes up later, and keeps the other consoles as they are.
All this program does to the console it was given is write characters to it,
with three things of the console's own that the rest of the system never sees:

  sixteen colours    the palette of this one console (ESC ] P), set to the
      colours of the dashboard (web/style.css) and put back at the end.
  a font             one of the console fonts the system has
      (console-setup, /usr/share/consolefonts), chosen for the display's size so
      that the screen is about a hundred characters wide whatever the display
      (pick_font()), set for this console alone (setfont). Only fonts of 256
      characters: with them the console has all sixteen colours.
  characters         only those that every one of these fonts and the
      kernel's own font have (GLYPHS); where a font says it has no such
      character, a plain one is written instead (Glyphs).

A Painter knows what it wrote last and writes only what differs, in one write.
A cell that is None is not this program's: it is never written (the lines of the
setup access, which another program writes there: hdmiaccess.py).
"""
import gzip
import struct

# The colours of the dashboard, as the sixteen of the console. The first eight can be a background as they
# are; of the others the console makes a foreground with "bold" and a background with "blink" (fbcon shows
# neither as such: they are the fourth bit of the colour).
BG, RED, GREEN, AMBER, FRAME, BRONZE, CYAN, TEXT, MUTED, REDBG, GREENBG, AMBERBG, PANEL, DIM, MINT, WHITE = range(16)
PALETTE = ("0b0d10", "ef5350", "2fbf71", "f9b934", "3a4150", "6b5327", "d9dde3", "f5f3ee",
           "9aa0ab", "3b1c1a", "14301f", "3a2c0e", "12151a", "5b6270", "6ad19b", "ffffff")

# name: (the character, what is written where a font does not have it)
GLYPHS = {
    "h": ("─", "-"), "v": ("│", "|"), "tl": ("┌", "+"), "tr": ("┐", "+"), "bl": ("└", "+"), "br": ("┘", "+"),
    "lt": ("├", "+"), "rt": ("┤", "+"), "tt": ("┬", "+"), "bt": ("┴", "+"), "x": ("┼", "+"),
    "full": ("█", "#"), "light": ("░", "."), "half": ("▒", ":"), "sq": ("■", "#"),
    "dot": ("•", "*"), "mid": ("·", "."), "left": ("←", "<"), "right": ("→", ">"), "play": ("→", ">"),
    "up": ("▲", "^"), "down": ("▼", "v"), "minus": ("−", "-"), "dash": ("—", "-"),
}
# What the kernel's own font and every font in FONTS have, as looked up on a unit (Debian 13, console-setup 1.242).
SAFE = frozenset(ord(c) for c in "─│┌┐└┘├┤┬┴┼█░▒■•·←→▲▼")

FONT_DIR = "/usr/share/consolefonts"
# (file, width, height) of a character, in pixels. 256 characters each.
FONTS = (
    ("Lat15-Terminus12x6", 6, 12), ("Lat15-TerminusBold14", 8, 14), ("Lat15-TerminusBold16", 8, 16),
    ("Lat15-TerminusBold18x10", 10, 18), ("Lat15-TerminusBold20x10", 10, 20), ("Lat15-TerminusBold22x11", 11, 22),
    ("Lat15-TerminusBold24x12", 12, 24), ("Lat15-TerminusBold28x14", 14, 28), ("Lat15-TerminusBold32x16", 16, 32),
    ("Lat15-DejaVuBold36x20", 20, 36), ("Lat15-DejaVuBold43x24", 24, 43), ("Lat15-DejaVuBold51x28", 28, 51),
    ("Lat15-DejaVuBold59x32", 32, 59),
)
WANT, LEAST = (100, 30), (80, 24)       # characters across and down: what the screen is laid out for, and what it needs


def pick_font(xres, yres):
    """The font for a display of that many pixels: the largest with which the screen has WANT characters, else
    LEAST (a small display: larger letters count for more than room), else the smallest there is."""
    for cols, rows, least in ((WANT[0], WANT[1], 16), (LEAST[0], LEAST[1], 14), (LEAST[0], LEAST[1], 0)):
        fits = [f for f in FONTS if f[2] >= least and xres // f[1] >= cols and yres // f[2] >= rows]
        if fits:
            return max(fits, key=lambda f: f[2])
    return FONTS[0]


def font_has(path, limit=4 << 20):
    """The characters a console font file says it has (its Unicode table), as a set of code points; None
    when the file cannot be read as one, or has no table."""
    try:
        with gzip.open(path, "rb") as f:
            d = f.read(limit)
    except (OSError, EOFError, ValueError):
        return None
    got = set()
    if d[:2] == b"\x36\x04" and len(d) > 4:                         # PSF1
        mode, height = d[2], d[3]
        if not mode & 6:
            return None
        table, n, glyph = d[4 + (512 if mode & 1 else 256) * height:], 512 if mode & 1 else 256, 0
        for i in range(0, len(table) - 1, 2):
            v = struct.unpack_from("<H", table, i)[0]
            if v == 0xFFFF:
                glyph += 1
                if glyph >= n:
                    break
            elif v != 0xFFFE:
                got.add(v)
        return got
    if d[:4] == b"\x72\xb5\x4a\x86" and len(d) >= 32:               # PSF2
        _ver, head, flags, n, size, _h, _w = struct.unpack_from("<7I", d, 4)
        if not flags & 1:
            return None
        for seq in d[head + n * size:].split(b"\xff")[:n]:
            try:
                got.update(ord(c) for c in seq.split(b"\xfe")[0].decode("utf-8"))
            except UnicodeDecodeError:
                pass
        return got
    return None


class Glyphs:
    """The characters to draw with, by name: g.h, g.full, ... has: what the console's font is known to
    have (font_has()), None when that is not known: then only SAFE is taken as there. swap: what Screen.put()
    writes instead of a character the font does not have, wherever in a text it stands."""

    def __init__(self, has=None, plain=False):
        self.has, self.swap = None if plain else has, {}
        for name, (ch, other) in GLYPHS.items():
            there = not plain and (ord(ch) in has if has is not None else ord(ch) in SAFE)
            setattr(self, name, ch if there else other)
            if not there:
                self.swap[ord(ch)] = other
        self.plain = plain

    def fit(self, text):
        """Text as this console can show it: the swaps above, and a "?" for what cannot be printed or, where the
        font is known, is not in it."""
        text = text.translate(self.swap)
        if text.isascii() and text.isprintable():
            return text
        has = self.has
        return "".join(c if c.isprintable() and (ord(c) < 127 or (not self.plain and (has is None or ord(c) in has))) else "?" for c in text)

    def clean(self, text):
        """Text from elsewhere, fit for the console: what cannot be printed is a "?"."""
        return "".join(c if c.isprintable() else "?" for c in text)


class Screen:
    """rows x cols cells, each (character, foreground, background) or None (not this program's)."""

    def __init__(self, rows, cols, glyphs=None):
        self.rows, self.cols = max(1, rows), max(1, cols)
        self.g = glyphs or Glyphs()
        blank = (" ", TEXT, BG)
        self.cells = [[blank] * self.cols for _ in range(self.rows)]

    def put(self, row, col, text, fg=TEXT, bg=BG, width=None):
        """Write text from (row, col) on; what does not fit is cut. width: write exactly so many cells (cut or
        filled with spaces). Returns the column after the last cell written."""
        if not 0 <= row < self.rows:
            return col
        if width is not None:
            text = text[:max(0, width)].ljust(max(0, width))
        line = self.cells[row]
        for ch in self.g.fit(text):
            if col >= self.cols:
                break
            if col >= 0:
                line[col] = (ch, fg, bg)
            col += 1
        return col

    def fill(self, top, left, height, width, ch=" ", fg=TEXT, bg=BG):
        for row in range(max(0, top), min(self.rows, top + height)):
            line = self.cells[row]
            for col in range(max(0, left), min(self.cols, left + width)):
                line[col] = (ch, fg, bg)

    def leave(self, top, left, height, width):
        """These cells are somebody else's: never written from here."""
        for row in range(max(0, top), min(self.rows, top + height)):
            line = self.cells[row]
            for col in range(max(0, left), min(self.cols, left + width)):
                line[col] = None

    def box(self, top, left, height, width, title="", fg=FRAME, title_fg=MUTED, bg=BG):
        """A frame with its title in the top line. Returns (top, left, height, width) of what is inside."""
        g = self.g
        if height < 2 or width < 2:
            return top, left, 0, 0
        self.put(top, left, g.tl + g.h * (width - 2) + g.tr, fg, bg)
        for row in range(top + 1, top + height - 1):
            self.put(row, left, g.v, fg, bg)
            self.put(row, left + width - 1, g.v, fg, bg)
        self.put(top + height - 1, left, g.bl + g.h * (width - 2) + g.br, fg, bg)
        if title and width > 6:
            self.put(top, left + 2, " " + title[:width - 6] + " ", title_fg, bg)
        return top + 1, left + 1, height - 2, width - 2

    def text(self):
        """The screen as lines of text (what a test, or a capture for the handoff, looks at)."""
        return "\n".join("".join(c[0] if c else "░" for c in line).rstrip() for line in self.cells)


def wrap(text, width):
    """Lines of at most width characters, broken at spaces where there are any."""
    out = []
    for part in text.split("\n"):
        line = ""
        for word in part.split(" "):
            while len(word) > width > 0:
                if line:
                    out.append(line)
                    line = ""
                out.append(word[:width])
                word = word[width:]
            if not line:
                line = word
            elif len(line) + 1 + len(word) <= width:
                line += " " + word
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


def _sgr(fg, bg):
    return "\x1b[0;%s%s3%d;4%dm" % ("1;" if fg & 8 else "", "5;" if bg & 8 else "", fg & 7, bg & 7)


class Painter:
    """What this program wrote on the console last, and the bytes that make it what a Screen says."""
    JOIN = 4            # cells that are the same and lie between two that differ are written again, rather than moving

    def __init__(self):
        self.shown = None           # the cells as they were written; None: nothing is known of the console

    @staticmethod
    def setup():
        """The console as this program wants it: UTF-8, the palette, no cursor, no wrap at the right edge."""
        return "\x1b%G" + "".join("\x1b]P%x%s" % (n, c) for n, c in enumerate(PALETTE)) + "\x1b[?25l\x1b[?7l"

    @staticmethod
    def end():
        """And as it was: the console's own palette, its cursor, empty."""
        return b"\x1b]R\x1b[0m\x1b[?7h\x1b[?25h\x1b[2J\x1b[H"

    def forget(self):
        """The console may hold anything (it was resized, another program wrote on it): write all of it next time."""
        self.shown = None

    def paint(self, screen, heal=False):
        """The bytes that turn what is shown into screen. b"" when nothing differs. heal: every cell is written again
        where it is, and the console set up again, whatever is thought to be there (something else can have written on
        it); nothing is emptied for that, so nothing flickers."""
        old = self.shown
        if old is not None and (len(old) != screen.rows or len(old[0]) != screen.cols):
            old = None
        out, attr = [], None
        if old is None:
            out.append(self.setup() + _sgr(TEXT, BG) + "\x1b[2J")
            blank = (" ", TEXT, BG)
            old = [[blank] * screen.cols for _ in range(screen.rows)]
        elif heal:
            out.append(self.setup())
            old = [[None] * screen.cols for _ in range(screen.rows)]
        for row, line in enumerate(screen.cells):
            was, col, cols = old[row], 0, screen.cols
            while col < cols:
                if line[col] is None or line[col] == was[col]:
                    col += 1
                    continue
                end = stop = col + 1                # [col, end) is written; stop: one after the last cell that differs
                while end < cols and end - stop < self.JOIN and line[end] is not None:
                    end += 1
                    if line[end - 1] != was[end - 1]:
                        stop = end
                out.append("\x1b[%d;%dH" % (row + 1, col + 1))
                for ch, fg, bg in line[col:stop]:
                    if (fg, bg) != attr:
                        attr = (fg, bg)
                        out.append(_sgr(fg, bg))
                    out.append(ch)
                col = stop
        self.shown = [list(line) for line in screen.cells]
        return "".join(out).encode("utf-8") if out else b""
