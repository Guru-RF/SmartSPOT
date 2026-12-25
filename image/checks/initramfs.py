# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What is in an initramfs, read without unpacking it anywhere and without starting anything of it.

An initramfs is one or more cpio archives ("newc"), one after the other; the last one can be compressed.
Raspberry Pi OS writes the kernel modules plainly first and the rest with zstd after them."""
import gzip
import lzma
import stat
import subprocess

FIELDS = 13


def _unpack(data):
    """The bytes of a compressed part; ValueError when it is not one that is known here."""
    try:
        if data[:4] == b"\x28\xb5\x2f\xfd":
            p = subprocess.run(["zstd", "-dcq"], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
            if p.returncode:
                raise ValueError("its zstd part is damaged")
            return p.stdout
        if data[:2] == b"\x1f\x8b":
            return gzip.decompress(data)
        if data[:6] == b"\xfd7zXZ\0":
            return lzma.decompress(data)
    except FileNotFoundError:
        raise ValueError("there is no zstd here to read it with") from None
    except (OSError, EOFError, lzma.LZMAError):
        raise ValueError("its compressed part is damaged") from None
    raise ValueError("neither cpio nor a compression known here (%r)" % data[:6])


def read(data):
    """{path: (mode, bytes)}, a later archive over an earlier one, as the kernel takes them. ValueError when it cannot be read whole."""
    out, at, archives = {}, 0, 0
    while at < len(data):
        if data[at:at + 4] == b"\0\0\0\0":
            at += 4                                     # what an archive is filled up with
            continue
        if data[at:at + 6] not in (b"070701", b"070702"):
            if not data[at:].strip(b"\0"):
                break
            data, at = _unpack(data[at:]), 0            # nothing comes after the compressed part
            continue
        while True:
            head = data[at:at + 110]
            if len(head) != 110 or head[:6] not in (b"070701", b"070702"):
                raise ValueError("a cpio archive in it breaks off")
            try:
                f = [int(head[6 + 8 * i:14 + 8 * i], 16) for i in range(FIELDS)]
            except ValueError:
                raise ValueError("a cpio archive in it is damaged") from None
            mode, size, length = f[1], f[6], f[11]
            name = data[at + 110:at + 110 + length - 1].decode("utf-8", "replace")
            start = (at + 110 + length + 3) & ~3
            if start + size > len(data):
                raise ValueError("a cpio archive in it breaks off")
            at = (start + size + 3) & ~3
            if name == "TRAILER!!!":
                archives += 1
                break
            out[name[2:] if name.startswith("./") else name] = (mode, data[start:start + size])
    if not archives:
        raise ValueError("it holds no archive")
    return out


def real(files, path):
    """The path a name leads to, with the links of directories (bin -> usr/bin) and of files followed."""
    for _ in range(20):
        parts = path.strip("/").split("/")
        for i in range(1, len(parts) + 1):
            at = "/".join(parts[:i])
            mode, data = files.get(at, (0, b""))
            if stat.S_ISLNK(mode):
                to = data.decode("utf-8", "replace")
                base = [] if to.startswith("/") else parts[:i - 1]
                new = base[:]
                for p in to.strip("/").split("/") + parts[i:]:
                    if p == "..":
                        new = new[:-1]
                    elif p not in ("", "."):
                        new.append(p)
                path = "/".join(new)
                break
        else:
            return "/".join(parts)
    return path


def get(files, path):
    """The bytes of a plain file in it, by a path that can lead over links; None when it is not there."""
    mode, data = files.get(real(files, path), (0, b""))
    return data if stat.S_ISREG(mode) else None
