# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""SmartSPOT image (targets pi4-ti, pi5-ti): count and measure raw audio on standard input (ti-audio).

Input: 16-bit little-endian, two channels (left, right). Nothing is kept or written but
these lines on standard output:

    capture_bytes=N
    capture_left_peak=N      largest sample of the left channel, 0..32768
    capture_right_peak=N
    capture_left_rms=N       root mean square of the left channel
    capture_right_rms=N
"""
import array
import math
import sys


def main():
    data = sys.stdin.buffer.read(4 * 48000 * 4)         # never more than four seconds
    n = len(data)
    print("capture_bytes=%d" % n)
    frames = n // 4
    if not frames:
        return
    a = array.array("h")
    a.frombytes(data[:frames * 4])
    if sys.byteorder != "little":
        a.byteswap()
    for name, ch in (("left", a[0::2]), ("right", a[1::2])):
        print("capture_%s_peak=%d" % (name, max(abs(x) for x in ch)))
        print("capture_%s_rms=%d" % (name, int(math.sqrt(sum(x * x for x in ch) / len(ch)))))


main()
