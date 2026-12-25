# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""An initramfs for the tests, shaped as the ones of Raspberry Pi OS: the modules in a plain cpio archive, then the
rest in a compressed one, with bin and lib as links to usr. What is in the files is made up."""
import gzip


def cpio(files):
    """A "newc" archive of {path: bytes, or (mode, bytes)}."""
    out = b""
    for i, (name, what) in enumerate(list(files.items()) + [("TRAILER!!!", b"")]):
        mode, data = what if isinstance(what, tuple) else (0o100644, what)
        head = [i + 1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0]
        one = b"070701" + b"".join(b"%08x" % n for n in head) + name.encode() + b"\0"
        one += b"\0" * (-len(one) % 4) + data
        out += one + b"\0" * (-len(one) % 4)
    return out + b"\0" * (-len(out) % 512)


def link(to):
    return 0o120777, to.encode()


def make(modules, rest, pack=lambda b: gzip.compress(b, 1)):
    """The initramfs: modules plain, rest packed (gzip here: every Python reads it; the units' is zstd)."""
    return cpio(modules) + pack(cpio(dict(rest, bin=link("usr/bin"), sbin=link("usr/sbin"), lib=link("usr/lib"))))
