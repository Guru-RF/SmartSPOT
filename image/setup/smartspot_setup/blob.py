# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""A software update as two files: what is in them, and which of them a unit takes.

`make update-blob` writes them (tools/update_blob.py), the unit reads them (update.py), and both go by this file. It changes nothing on the
unit: it reads, and says yes or why not.

    smartspot-<version>-update-<arch>.tar.xz          the files, each by its path under the install prefix (/usr/local)
    smartspot-<version>-update-<arch>.tar.xz.sha256   which version it is, and the SHA-256 of the archive and of every file in it

The second one is a list as sha256sum writes and checks it, behind three lines of its own:

    # SmartSPOT software update, format 1
    # version 1.2.0
    # arch arm64
    <sha256>  smartspot-1.2.0-update-arm64.tar.xz
    <sha256>  lib/systemd/system/smartspotd.service
    <sha256>  sbin/smartspotd
    <sha256>  share/smartspotd/web/index.html
    ...

In the archive is what `make install` puts on a unit, as plain files and nothing else: the program, its vocoder plugin when it was built with one,
the web files, and the unit file. systemd reads that last one from /etc and not from under the prefix. The archive has it under the
prefix all the same, so that no name in an archive leads out of there; where it goes on the unit is said here (place()) and not in the archive.

The sums say that these are the files the list was made for. They do not say who made the list: for that there is the address it came from
(update.py: GitHub, over HTTPS). There is no signature.

A later update that this unit's setup service could not put in place says so with another format number: it is refused, and that unit needs a new
SD card for it.
"""
import collections
import hashlib
import lzma
import os
import re
import tarfile

from .validate import Refused, clean

FORMAT = 1
PREFIX = "/usr/local"
PROGRAM, INDEX = "sbin/smartspotd", "share/smartspotd/web/index.html"
UNIT, UNIT_HOME = "lib/systemd/system/smartspotd.service", "/etc/systemd/system/smartspotd.service"     # in the archive; on the unit
MUST = (PROGRAM, UNIT, INDEX)                       # an update without one of these is none
OURS = ("lib/smartspotd/", "share/smartspotd/")     # the directories under the prefix that are this program's alone
ARCHES = {"aarch64": "arm64", "x86_64": "amd64"}    # a machine's name for itself, and Debian's for it
MAX_LIST = 64 * 1024                                # bytes of the list
MAX_FILES = 200
MAX_ARCHIVE = 64 << 20                              # bytes of the archive
MAX_TOTAL = 128 << 20                               # bytes of everything that is in it

PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]{0,63}")
WORD = re.compile(r"[A-Za-z0-9._-]{1,40}")          # a version, as image/build.sh has them too
VERSION = re.compile(r"v?([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-([0-9]{1,5})-g[0-9a-f]{4,40})?(?:-(?:dirty|local))*(-[A-Za-z0-9._-]+)?")

List = collections.namedtuple("List", "version arch archive sum files")     # files: name in the archive -> sha256


def order(version):
    """Where a version stands among the others, to compare two; None for one that does not say ("dev", a commit by itself).
    1.2.0-test1 < 1.2.0 = v1.2.0 = v1.2.0-local < v1.2.0-5-gabcdef0 (five commits later: git describe) < 1.2.1"""
    m = VERSION.fullmatch(version)
    if m is None:
        return None
    x, y, z, commits, before = m.groups()
    return int(x), int(y), int(z), int(commits) if commits else -1 if before else 0


def plain(version):
    """A version without the v that a tag has before it (git describe): that of v1.2.0 is 1.2.0."""
    return version[1:] if re.match(r"v[0-9]", version) else version


def arch_here():
    machine = os.uname().machine
    return ARCHES.get(machine, machine)


def name_of(version, arch):
    """What the archive is called; its list is called that and ".sha256"."""
    return "smartspot-%s-update-%s.tar.xz" % (version, arch)


def place(name):
    """Where on the unit a file of the archive goes. Refused for a name that leads out of the install prefix, and for any that is not this program's."""
    parts, shown = name.split("/"), clean(name, 80)
    if name.startswith("/") or ".." in parts:
        raise Refused("'%s' leads out of %s, where the update has to stay." % (shown, PREFIX))
    if len(name) > 200 or not all(PART.fullmatch(p) for p in parts):
        raise Refused("'%s' is not a name that a file of an update has." % shown)
    if name == UNIT:
        return UNIT_HOME
    if name != PROGRAM and not name.startswith(OURS):
        raise Refused("'%s' is not a file of the SmartSPOT program." % shown)
    return PREFIX + "/" + name


def read(data):
    """The List in these bytes. Refused when it is none, when it is one for another kind of unit, and when it names a file that is no part of an update."""
    try:
        lines = data.decode("ascii").split("\n") if len(data) <= MAX_LIST else []
    except UnicodeDecodeError:
        lines = []
    head = re.fullmatch(r"# SmartSPOT software update, format ([0-9]{1,4})", lines[0]) if lines else None
    if head is None or lines.pop() != "":           # (its last line has an end as well: all of it is there)
        raise Refused("That is not the list of sums of a SmartSPOT software update.")
    if int(head.group(1)) != FORMAT:
        raise Refused("This update is made for a newer image than the one on this unit: it needs a new SD card.")
    version, arch = (re.fullmatch(r"# %s (%s)" % (key, WORD.pattern), line) for key, line in zip(("version", "arch"), lines[1:3] + ["", ""]))
    sums = [re.fullmatch(r"([0-9a-f]{64})  (\S{1,200})", line) for line in lines[3:]]
    if version is None or arch is None or not sums or None in sums or len(sums) > MAX_FILES:
        raise Refused("The list of sums of the update cannot be read.")
    version, arch, (first, *rest) = version.group(1), arch.group(1), [(m.group(2), m.group(1)) for m in sums]
    if version != plain(version) or first[0] != name_of(version, arch):
        raise Refused("The list of sums of the update is for another archive than its version says.")
    for name, _ in rest:
        place(name)
    files = dict(rest)
    if len(files) != len(rest):
        raise Refused("The list of sums of the update has a file twice.")
    for name in MUST:
        if name not in files:
            raise Refused("The update does not have %s." % name)
    return List(version, arch, first[0], first[1], files)


def look(path, want, take=None):
    """Is the archive at this path exactly what the list says: its own sum, and then every file in it with its sum, none missing and nothing more? Refused at
    the first thing that is not right. take(name, data): called for each file that is right, in the order of the archive."""
    left, room = dict(want.files), MAX_TOTAL
    with open(path, "rb") as f:
        if os.fstat(f.fileno()).st_size > MAX_ARCHIVE:
            raise Refused("The update is larger than one can be.")
        if hashlib.file_digest(f, "sha256").hexdigest() != want.sum:
            raise Refused("The update is not the one its list of sums was made for: it was damaged on the way, or changed.")
        f.seek(0)
        try:
            with tarfile.open(fileobj=f, mode="r:xz") as tar:
                for m in tar:
                    place(m.name)
                    shown = clean(m.name, 80)
                    if m.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                        raise Refused("'%s' in the update is not a plain file." % shown)
                    if m.name not in left:
                        raise Refused("'%s' is in the update, and not on its list of sums or there already." % shown)
                    room -= m.size
                    if room < 0:
                        raise Refused("The update is larger than one can be.")
                    data = tar.extractfile(m).read()
                    if hashlib.sha256(data).hexdigest() != left.pop(m.name):
                        raise Refused("'%s' in the update is not the file its list of sums was made for." % shown)
                    if take is not None:
                        take(m.name, data)
        except (tarfile.TarError, lzma.LZMAError, EOFError, ValueError) as e:
            raise Refused("The update cannot be read: %s." % clean(e, 120)) from None
    if left:
        raise Refused("'%s' is on the list of sums and not in the update." % clean(min(left), 80))
