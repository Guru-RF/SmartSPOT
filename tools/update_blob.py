#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
"""The software update of a unit, as `make update-blob` makes it: one archive with what `make install` puts on a unit, and its list of sums.
docs/UPDATE.md says what is in them; image/setup/smartspot_setup/blob.py is what the unit goes by, and what this goes by as well.

    update_blob.py --version 1.2.0 --root DIR --out DIR
    update_blob.py --version 1.2.0 --check-release --out DIR

--root  what `make install DESTDIR=DIR` has put there
--out   where the two files go: smartspot-<version>-update-<arch>.tar.xz and the same name with .sha256 behind it
--check-release   verify the existing arm64 pair in --out, including the required vocoder plugin

They are made for the machine the program was built for (its ELF header says which). What is written is read once more the way a unit reads it, and only
then does it get its name. The same files give the same archive.
"""
import argparse
import hashlib
import io
import os
import sys
import tarfile

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "image", "setup"))

from smartspot_setup import blob                        # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused            # noqa: E402  pylint: disable=wrong-import-position

MACHINES = {183: "aarch64", 62: "x86_64"}               # e_machine
PLUGIN = "lib/smartspotd/smartspot-vocoder-mbelib-neo.so"
LEFT_OUT = ("/etc/smartspotd/smartspotd.conf.example",)     # `make install` puts it there; no update touches /etc/smartspotd
STAMP = 315532800                                       # 1980-01-01, unless SOURCE_DATE_EPOCH says another time


def arch_of(data, name):
    """Debian's name for the machine these bytes are a program (or a library) for."""
    machine = MACHINES.get(int.from_bytes(data[18:20], "little")) if data[:6] == b"\x7fELF\x02\x01" else None
    if machine is None:
        raise Refused("%s is not a program for a 64-bit Raspberry Pi or PC." % name)
    return blob.ARCHES[machine]


def installed(root):
    """{name in the archive: bytes} of what `make install DESTDIR=root` has put there. Refused for a file that no update can bring."""
    files = {}
    for top, _, names in os.walk(root):
        for n in names:
            path = os.path.join(top, n)
            place = "/" + os.path.relpath(path, root)
            if place in LEFT_OUT:
                continue
            name = blob.UNIT if place == blob.UNIT_HOME else place[len(blob.PREFIX) + 1:] if place.startswith(blob.PREFIX + "/") else place
            if blob.place(name) != place or os.path.islink(path):
                raise Refused("%s cannot be part of an update." % place)
            with open(path, "rb") as f:
                files[name] = f.read()
    return files


def check_files(files, version):
    """Keep the build narrower than the directories owned by smartspotd on the unit."""
    arch = arch_of(files[blob.PROGRAM], blob.PROGRAM)
    for name, data in files.items():
        if name not in (blob.PROGRAM, PLUGIN, blob.UNIT) and not name.startswith("share/smartspotd/web/"):
            raise Refused("%s cannot be part of an update." % name)
        if name.endswith(".so") and arch_of(data, name) != arch:
            raise Refused("%s is for another machine than the program." % name)
    if version.encode("ascii") + b"\0" not in files[blob.PROGRAM]:
        raise Refused("The program was built as another version than %s. Build it anew: make clean, and then this with the same VERSION." % version)
    return arch


def check_release(out, version):
    """Check both files from the images run before publishing either."""
    name = blob.name_of(version, "arm64")
    archive = os.path.join(out, name)
    with open(archive + ".sha256", "rb") as f:
        want = blob.read(f.read(blob.MAX_LIST + 1))
    if want.archive != name:
        raise Refused("Expected %s, got %s." % (name, want.archive))
    files = {}
    blob.look(archive, want, files.__setitem__)
    if check_files(files, version) != "arm64" or PLUGIN not in files:
        raise Refused("A release needs an arm64 program and its vocoder plugin.")
    return archive


def make(root, version, out):
    """The two files, in out. Returns the path of the archive."""
    if blob.order(version) is None or not blob.WORD.fullmatch(version):
        raise Refused("'%s' has no place among the versions, so no unit could tell that it is newer. Give one: make update-blob VERSION=1.2.0" % version)
    files = installed(root)
    for name in blob.MUST:
        if name not in files:
            raise Refused("%s is not in %s. Was it installed there with PREFIX=%s?" % (name, root, blob.PREFIX))
    arch = check_files(files, version)
    version = blob.plain(version)

    archive = os.path.join(out, blob.name_of(version, arch))
    os.makedirs(out, exist_ok=True)
    with tarfile.open(archive + ".new", "w:xz", format=tarfile.USTAR_FORMAT, preset=6) as tar:
        for name in sorted(files):
            m = tarfile.TarInfo(name)
            m.size, m.mode, m.mtime = len(files[name]), 0o755 if name == blob.PROGRAM else 0o644, int(os.environ.get("SOURCE_DATE_EPOCH") or STAMP)
            m.uname = m.gname = "root"
            tar.addfile(m, io.BytesIO(files[name]))
    with open(archive + ".new", "rb") as f:
        total = hashlib.file_digest(f, "sha256").hexdigest()
    sums = "".join(["# SmartSPOT software update, format %d\n# version %s\n# arch %s\n" % (blob.FORMAT, version, arch), "%s  %s\n" % (total, os.path.basename(archive))]
                   + ["%s  %s\n" % (hashlib.sha256(files[name]).hexdigest(), name) for name in sorted(files)])
    blob.look(archive + ".new", blob.read(sums.encode("ascii")))
    with open(archive + ".sha256.new", "w", encoding="ascii") as f:
        f.write(sums)
    os.replace(archive + ".new", archive)
    os.replace(archive + ".sha256.new", archive + ".sha256")
    return archive


def main():
    p = argparse.ArgumentParser(description="the software update of a unit: docs/UPDATE.md")
    for name in ("version", "out"):
        p.add_argument("--" + name, required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--root")
    mode.add_argument("--check-release", action="store_true")
    a = p.parse_args()
    try:
        archive = check_release(a.out, a.version) if a.check_release else make(a.root, a.version, a.out)
    except (Refused, OSError) as e:
        sys.stderr.write("update-blob: %s\n" % e)
        return 1
    with open(archive + ".sha256", encoding="ascii") as f:
        sys.stdout.write(f.read())
    sys.stdout.write("update-blob: %s (%d bytes)\n             %s.sha256\n" % (archive, os.path.getsize(archive), archive))
    return 0


if __name__ == "__main__":
    sys.exit(main())
