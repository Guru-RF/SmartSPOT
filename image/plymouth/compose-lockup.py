#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""compose-lockup.py: the picture of the boot logo (image/plymouth/smartspot/logo.png),
the SmartSPOT badge above the RF.Guru wordmark.

    compose-lockup.py BADGE WORDMARK OUT [PREVIEW]

BADGE is what make-logo.py draws from web/index.html (the dashboard's own badge);
WORDMARK is image/plymouth/rfguru-wordmark.png, the RF.Guru wordmark as the owner
supplied it. Each is cut free of its own dark background (the badge keeps its
outline and its glyph, its dark tile becomes transparent), both are scaled to the
same width, and they are put one above the other in the middle of a transparent
square of 512 pixels, with a transparent gap between them. OUT gets that square;
PREVIEW, when given, the square on the dark of the unit's pages (#0b0d10) at
960x540, to look at.

This needs Pillow, which the image and the units do not have: it is run on a
workstation, and its result is kept in the tree. With Pillow 13.0.0 it gives
logo.png byte for byte (sha256 110d2709…, image/tests/test_hdmiview.py); another
Pillow may resample or compress differently.
"""
import sys
from pathlib import Path

from PIL import Image

SIDE = 512                      # pixels, each way: the size of the theme's picture (smartspot.script)
WIDTH = 410                     # both marks at this width
GAP = 22                        # transparent rows between them
PAGES = "#0b0d10"               # the dark of the unit's pages, for PREVIEW only


def knock_out(image, matte, inks):
    """image without its background colour matte: every pixel becomes one of inks, with the alpha that mixes it
    over matte into what it was; pixels within 10 of matte become transparent. Cut to what is left."""
    rgb = image.convert('RGBA')
    pixels = []
    for r, g, b, sa in rgb.get_flattened_data():
        if not sa:
            pixels.append((0, 0, 0, 0))
            continue
        delta = (r - matte[0], g - matte[1], b - matte[2])
        if max(map(abs, delta)) <= 10:
            pixels.append((0, 0, 0, 0))
            continue

        def fit(ink, delta=delta):
            direction = [f - m for f, m in zip(ink, matte)]
            a = min(1., max(0., sum(d * v for d, v in zip(delta, direction)) / sum(v * v for v in direction)))
            return sum((d - a * v) ** 2 for d, v in zip(delta, direction)), a, ink
        _, alpha, ink = min(fit(c) for c in inks)
        pixels.append((*ink, round(alpha * sa)))
    rgb.putdata(pixels)
    return rgb.crop(rgb.getbbox())


def at_width(im, width):
    return im.resize((width, round(im.height * width / im.width)), Image.Resampling.LANCZOS)


def compose(badge, wordmark):
    # The badge: keep its outline (#6B5327) and its glyph (#F9B934), clear its dark tile (#12151A).
    a = knock_out(badge, (18, 21, 26), [(249, 185, 52), (107, 83, 39)])
    # The wordmark: its light letters and its yellow sign, without its dark ground.
    b = knock_out(wordmark, (35, 31, 32), [(241, 241, 241), (239, 193, 37)])
    a, b = [at_width(im, WIDTH) for im in (a, b)]
    canvas = Image.new('RGBA', (SIDE, SIDE))
    y = (SIDE - a.height - GAP - b.height) // 2
    assert y >= 0
    x = (SIDE - a.width) // 2
    canvas.alpha_composite(a, (x, y))
    canvas.alpha_composite(b, (x, y + a.height + GAP))
    alpha = canvas.getchannel('A')
    assert alpha.crop((0, y + a.height, SIDE, y + a.height + GAP)).getbbox() is None
    assert alpha.crop((0, 0, SIDE, y + a.height)).getbbox()[::2] == (x, x + a.width)
    assert alpha.crop((0, y + a.height + GAP, SIDE, SIDE)).getbbox()[::2] == (x, x + b.width)
    return canvas


def main():
    args = sys.argv[1:]
    if len(args) not in (3, 4):
        sys.stderr.write(__doc__)
        return 2
    canvas = compose(Image.open(args[0]), Image.open(args[1]))
    canvas.save(Path(args[2]), format='PNG', optimize=True)
    if len(args) == 4:
        preview = Image.new('RGBA', (960, 540), PAGES)
        preview.alpha_composite(canvas, ((960 - SIDE) // 2, (540 - SIDE) // 2))
        preview.convert('RGB').save(Path(args[3]), format='PNG', optimize=True)
    print("both marks %d px wide, %d px apart, on %dx%d" % (WIDTH, GAP, SIDE, SIDE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
