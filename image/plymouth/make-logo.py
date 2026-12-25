#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""make-logo.py: the SmartSPOT badge of the boot logo, drawn from the logo the
dashboard page shows. compose-lockup.py puts it above the RF.Guru wordmark, and
that is the picture of the boot logo (image/plymouth/smartspot/logo.png).

The logo is in one place in this tree: the small drawing in web/index.html
(the image "smartspotLogoPreview", an SVG written into the page). This reads it
from there, takes its six shapes apart (the outline, the tile, the two halves of
the link, the spot) and draws them at SIZE pixels. Nothing is fetched, nothing
is installed for it, and no other artwork is used: only Python.

    make-logo.py PAGE OUT      draw the logo of PAGE (web/index.html) into OUT
    make-logo.py PAGE --check FILE
                               draw it, and say whether FILE is that picture,
                               byte for byte (exit 0) or not (exit 1)

The same bytes come out on every machine: the edges are worked out (how far a
pixel is from each shape), not sampled, with nothing but +, -, *, / and the
square root, and the file is written without a compressor that could differ
from one machine to the next. So the badge can be made on any machine, the unit
itself included, and compared with the one logo.png was composed from
(image/tests/test_hdmiview.py holds the two together).
"""
import base64
import math
import re
import struct
import sys
import zlib

SIZE = 512                      # pixels, each way
MARKUP = re.compile(r'<img id="smartspotLogoPreview" src="data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)"')
NUM = r"(-?[0-9]+(?:\.[0-9]+)?)"
SHAPES = re.compile(
    r'<svg xmlns="http://www\.w3\.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">\s*'
    r'<rect id="smartspot-outline" width="96" height="96" rx="' + NUM + r'" fill="#([0-9A-Fa-f]{6})"/>\s*'
    r'<rect id="smartspot-tile" x="' + NUM + r'" y="' + NUM + r'" width="' + NUM + r'" height="' + NUM + r'" rx="' + NUM + r'" fill="#([0-9A-Fa-f]{6})"/>\s*'
    r'<g id="smartspot-link" fill="none" stroke="#([0-9A-Fa-f]{6})" stroke-width="' + NUM + r'" stroke-linecap="round" stroke-linejoin="round">\s*'
    r'<path d="M' + NUM + " " + NUM + "L" + NUM + " " + NUM + "A" + NUM + " " + NUM + " 0 0 1 " + NUM + " " + NUM + "L" + NUM + " " + NUM + r'"/>\s*'
    r'<path d="M' + NUM + " " + NUM + "L" + NUM + " " + NUM + "A" + NUM + " " + NUM + " 0 0 1 " + NUM + " " + NUM + "L" + NUM + " " + NUM + r'"/>\s*'
    r'</g>\s*'
    r'<circle id="smartspot-spot" cx="' + NUM + r'" cy="' + NUM + r'" r="' + NUM + r'" fill="#([0-9A-Fa-f]{6})"/>\s*'
    r'</svg>\s*')


def colour(text):
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def shapes(page):
    """The logo's shapes, as the page has them. ValueError when the page's logo is not the drawing this knows how to draw."""
    m = MARKUP.search(page)
    if m is None:
        raise ValueError("the page has no logo (the image smartspotLogoPreview)")
    try:
        svg = base64.b64decode(m.group(1), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("the page's logo cannot be read") from None
    s = SHAPES.fullmatch(svg)
    if s is None:
        raise ValueError("the page's logo is not the drawing this program knows: it has to be taught the new one")
    g = s.groups()
    f = lambda i: float(g[i])                           # noqa: E731
    halves = []
    for at in (10, 20):
        sx, sy, ax, ay, r1, r2, bx, by, ex, ey = (f(at + i) for i in range(10))
        cx, cy = (ax + bx) / 2, (ay + by) / 2           # the arc is half a circle: its ends are a diameter apart
        if r1 != r2 or abs(math.sqrt((bx - ax) ** 2 + (by - ay) ** 2) - 2 * r1) > 0.01:
            raise ValueError("the page's logo is not the drawing this program knows: its link is no half circle")
        # which half: an arc drawn clockwise on a screen (y grows downwards) from a to b lies to the left of a -> b
        nx, ny = (by - ay), -(bx - ax)
        halves.append({"lines": ((sx, sy, ax, ay), (bx, by, ex, ey)), "arc": (cx, cy, r1, nx, ny, ax, ay, bx, by)})
    return {"outline": (0.0, 0.0, 96.0, 96.0, f(0), colour(g[1])),
            "tile": (f(2), f(3), f(4), f(5), f(6), colour(g[7])),
            "link": (halves, f(9) / 2, colour(g[8])),
            "spot": (f(30), f(31), f(32), colour(g[33]))}


def box(px, py, x, y, w, h, r):
    """How far (px, py) is from a rectangle with round corners: below 0 inside it."""
    dx, dy = abs(px - (x + w / 2)) - (w / 2 - r), abs(py - (y + h / 2)) - (h / 2 - r)
    ox, oy = (dx if dx > 0 else 0.0), (dy if dy > 0 else 0.0)
    inner = dx if dx > dy else dy
    return math.sqrt(ox * ox + oy * oy) + (inner if inner < 0 else 0.0) - r


def line(px, py, x1, y1, x2, y2):
    """How far (px, py) is from the line from (x1, y1) to (x2, y2)."""
    vx, vy, wx, wy = x2 - x1, y2 - y1, px - x1, py - y1
    t = (wx * vx + wy * vy) / (vx * vx + vy * vy)
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    dx, dy = wx - t * vx, wy - t * vy
    return math.sqrt(dx * dx + dy * dy)


def arc(px, py, cx, cy, r, nx, ny, ax, ay, bx, by):
    """How far (px, py) is from the half circle around (cx, cy) on the side (nx, ny), which ends in a and b."""
    vx, vy = px - cx, py - cy
    if vx * nx + vy * ny >= 0:
        d = math.sqrt(vx * vx + vy * vy) - r
        return d if d >= 0 else -d
    da, db = math.sqrt((px - ax) ** 2 + (py - ay) ** 2), math.sqrt((px - bx) ** 2 + (py - by) ** 2)
    return da if da < db else db


def cover(d, scale):
    """How much of a pixel a shape covers whose edge is d away (in the drawing's units; below 0: inside)."""
    a = 0.5 - d * scale
    return 0.0 if a <= 0 else 1.0 if a >= 1 else a


def draw(sh, size=SIZE):
    """The logo at size x size pixels: rows of (r, g, b, a) bytes. Outside of the outline nothing is drawn (a = 0)."""
    scale = size / 96.0
    ox, oy, ow, oh, orad, ocol = sh["outline"]
    tx, ty, tw, th, trad, tcol = sh["tile"]
    halves, half, lcol = sh["link"]
    sx, sy, sr, scol = sh["spot"]
    rows = []
    for j in range(size):
        py, row = (j + 0.5) / scale, bytearray()
        for i in range(size):
            px = (i + 0.5) / scale
            alpha = cover(box(px, py, ox, oy, ow, oh, orad), scale)
            if alpha == 0.0:
                row += b"\0\0\0\0"
                continue
            r, g, b = ocol
            a = cover(box(px, py, tx, ty, tw, th, trad), scale)
            if a > 0.0:
                r, g, b = r + (tcol[0] - r) * a, g + (tcol[1] - g) * a, b + (tcol[2] - b) * a
                d = min(min(line(px, py, *seg) for h in halves for seg in h["lines"]), min(arc(px, py, *h["arc"]) for h in halves)) - half
                a = cover(d, scale)
                if a > 0.0:
                    r, g, b = r + (lcol[0] - r) * a, g + (lcol[1] - g) * a, b + (lcol[2] - b) * a
                a = cover(math.sqrt((px - sx) ** 2 + (py - sy) ** 2) - sr, scale)
                if a > 0.0:
                    r, g, b = r + (scol[0] - r) * a, g + (scol[1] - g) * a, b + (scol[2] - b) * a
            row += bytes((int(r + 0.5), int(g + 0.5), int(b + 0.5), int(alpha * 255 + 0.5)))
        rows.append(bytes(row))
    return rows


def png(rows):
    """The rows as a PNG file (8 bits, with transparency). Its data is stored as it is: the same bytes everywhere."""
    size = len(rows)
    raw = b"".join(b"\0" + row for row in rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    stored = [b"\x78\x01"]
    for at in range(0, len(raw), 65535):
        part = raw[at:at + 65535]
        stored.append(bytes([1 if at + 65535 >= len(raw) else 0]) + struct.pack("<HH", len(part), len(part) ^ 0xFFFF) + part)
    stored.append(struct.pack(">I", zlib.adler32(raw) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", b"".join(stored)) + chunk(b"IEND", b""))


def main():
    args = sys.argv[1:]
    if len(args) not in (2, 3) or (len(args) == 3 and args[1] != "--check"):
        sys.stderr.write(__doc__.split("\n\n")[2] + "\n")
        return 2
    try:
        with open(args[0], encoding="utf-8") as f:
            sh = shapes(f.read())
    except (OSError, ValueError) as e:
        sys.stderr.write("make-logo: %s\n" % e)
        return 1
    data = png(draw(sh))
    if len(args) == 3:
        try:
            with open(args[2], "rb") as f:
                same = f.read() == data
        except OSError as e:
            sys.stderr.write("make-logo: %s\n" % e)
            return 1
        sys.stdout.write("%s: %s\n" % (args[2], "is the logo of %s, byte for byte" % args[0] if same else "is NOT what this draws from %s" % args[0]))
        return 0 if same else 1
    with open(args[1], "wb") as f:
        f.write(data)
    sys.stdout.write("%s: %dx%d, %d bytes\n" % (args[1], SIZE, SIZE, len(data)))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
