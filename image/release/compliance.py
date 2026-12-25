#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""SmartSPOT image: what is in an image, where the source of each part of it is, under which terms, and
whether all of that is really there. image/release/README.md says how the steps fit together.

  compliance.py inventory --root DIR --out FILE          every installed package: version, source package and
                                                          its version (binNMUs included), the archive it came
                                                          from; apt's sources; the programs no package installed
  compliance.py sources   --inventory FILE --keyrings DIR --out DIR [--cache DIR] [--tries N] [--jobs N]
                                                          the source package of each, fetched and checked from
                                                          the archive's signed index (or snapshot.debian.org)
  compliance.py goinfo    --root DIR --out FILE           the Go modules built into the image's Go programs
  compliance.py gomods    --goinfo FILE --out DIR [--cache DIR] [--tries N]
                                                          their source (proxy.golang.org, checked against the
                                                          digests in the programs) and their licence files
  compliance.py notices   --root DIR --firmware DIR --inventory FILE [--gomods FILE] --out DIR
                                                          the copyright file of every package, the firmware's
                                                          licence, those of the parts built here
  compliance.py sbom      --bundle DIR --name NAME --out FILE        an SPDX 2.3 document of it all
  compliance.py sums      --bundle DIR                    SHA256SUMS of every file of the bundle
  compliance.py check     --bundle DIR [--allow-weaker]   is everything there? exit status 1 if anything is not
  compliance.py pack      --bundle DIR --out DIR [--volume-mb N]     the bundle as tar volumes (e.g. for a release)

Nothing here decides whether anything may be handed out (image/release/eligible). Nothing is ever mapped
to a "latest" version: a source that cannot be found at exactly its version is reported missing, with the
addresses that were tried.

Network: only the public archives the image itself names (its apt sources), snapshot.debian.org,
proxy.golang.org and github.com (the Go licence); a few tries each, then it is reported. Signatures are
checked with sqv (Sequoia) against the keyrings the image's apt uses.
"""
import base64
import bz2
import concurrent.futures
import fnmatch
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

TOOL = "smartspot-image-compliance 1"
AGENT = "smartspot-image-compliance/1 (+https://github.com/Guru-RF/SmartSPOT)"

# ---- Debian control files --------------------------------------------------------------------------------


def paragraphs(text):
    """The paragraphs of a deb822 file (dpkg status, Packages, Sources, a .dsc): [{field: value}]. A value
    that goes on over lines keeps them, joined with newlines. Of a clearsigned one (a .dsc, an InRelease), the
    text only: not the armor's header (Hash: ...) nor the signature."""
    out, para, key, armor = [], {}, None, False
    for line in text.split("\n"):
        if line.startswith("-----BEGIN PGP SIGNED MESSAGE"):
            armor = True
            continue
        if armor:
            armor = bool(line.strip())
            continue
        if line.startswith("-----BEGIN PGP SIGNATURE"):
            break
        if not line.strip():
            if para:
                out.append(para)
            para, key = {}, None
            continue
        if line[0] in " \t":
            if key is not None:
                para[key] += "\n" + line.strip()
            continue
        k, sep, v = line.partition(":")
        if not sep:
            continue
        key = k.strip()
        para[key] = v.strip()
    if para:
        out.append(para)
    return out


def checksums(value):
    """A Checksums-Sha256 / SHA256 / Files field: [(hash, size, name)]."""
    out = []
    for line in (value or "").split("\n"):
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit():
            out.append((parts[0].lower(), int(parts[1]), parts[2]))
    return out


def source_of(field, package, version):
    """(source package, source version) of a binary package from its Source field: "name", "name (version)"
    (as a binNMU has it) or nothing (the same name and version)."""
    field = (field or "").strip()
    if not field:
        return package, version
    m = re.fullmatch(r"(\S+)\s*\((\S+)\)", field)
    if m:
        return m.group(1), m.group(2)
    return field.split()[0], version


def noepoch(version):
    return version.split(":", 1)[1] if ":" in version else version


def pool_prefix(name):
    return name[:4] if name.startswith("lib") and len(name) > 3 else name[0]


# ---- reading an image's root ------------------------------------------------------------------------------


def inside(root, path):
    """The path of `path` (absolute, as the image sees it) under `root`, its symlinks followed inside the
    image (an absolute link means the image's root, never the machine's). None when it leads out or loops."""
    parts = [p for p in path.split("/") if p]
    real, hops = [], 0
    while parts:
        part = parts.pop(0)
        if part == ".":
            continue
        if part == "..":
            if real:
                real.pop()
            continue
        here = os.path.join(root, *real, part)
        if os.path.islink(here):
            hops += 1
            if hops > 40:
                return None
            target = os.readlink(here)
            if target.startswith("/"):
                real = []
            parts = [p for p in target.split("/") if p] + parts
            continue
        real.append(part)
    return os.path.join(root, *real)


def read_in(root, path, binary=False):
    full = inside(root, path)
    if full is None or not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        data = f.read()
    return data if binary else data.decode("utf-8", "replace")


def apt_sources(root):
    """The archives the image's apt uses: [{"uris", "suites", "components", "signed_by", "file"}]."""
    out = []
    d = inside(root, "/etc/apt/sources.list.d")
    for name in sorted(os.listdir(d)) if d and os.path.isdir(d) else []:
        text = read_in(root, "/etc/apt/sources.list.d/" + name) or ""
        if name.endswith(".sources"):
            for p in paragraphs(text):
                if "deb-src" in p.get("Types", "").split() and "deb" not in p.get("Types", "").split():
                    continue
                if p.get("Enabled", "yes").lower() == "no":
                    continue
                out.append({"file": "/etc/apt/sources.list.d/" + name, "uris": p.get("URIs", "").split(),
                            "suites": p.get("Suites", "").split(), "components": p.get("Components", "").split(),
                            "signed_by": p.get("Signed-By", "").strip()})
        elif name.endswith(".list"):
            out += _one_line(text, "/etc/apt/sources.list.d/" + name)
    out += _one_line(read_in(root, "/etc/apt/sources.list") or "", "/etc/apt/sources.list")
    return out


def _one_line(text, fname):
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.fullmatch(r"deb\s+(?:\[([^\]]*)\]\s+)?(\S+)\s+(\S+)\s*(.*)", line)
        if not m:
            continue
        opts = dict(o.split("=", 1) for o in (m.group(1) or "").split() if "=" in o)
        out.append({"file": fname, "uris": [m.group(2)], "suites": [m.group(3)], "components": m.group(4).split(),
                    "signed_by": opts.get("signed-by", "")})
    return out


def list_url(name):
    """The address of an apt list file, from its name (apt writes "host_path_dists_suite_comp_binary-arch_Packages")."""
    m = re.fullmatch(r"(.+?)_dists_(.+)_(binary-[a-z0-9]+|source)_(Packages|Sources)(\.(gz|xz|lz4|bz2))?", name)
    if not m:
        return None
    return {"base": "http://" + m.group(1).replace("_", "/"), "dist": m.group(2).replace("_", "/"), "kind": m.group(3)}


def decompress(name, data):
    if name.endswith(".xz"):
        return lzma.decompress(data)
    if name.endswith(".gz"):
        return gzip.decompress(data)
    if name.endswith(".bz2"):
        return bz2.decompress(data)
    if name.endswith(".lz4"):
        raise ValueError("lz4 is not readable here")
    return data


# The parts of an image that no package installed, and where each comes from. Anything else that is a program
# (ELF) and was installed by no package makes the inventory incomplete.
COMPONENTS = (
    ("smartspot", ("/opt/smartspot/*", "/usr/local/sbin/smartspotd", "/usr/local/sbin/ah-test", "/usr/local/sbin/smartspot-*",
                   "/usr/local/lib/smartspot-setup/*", "/usr/local/lib/smartspot-audio/*", "/usr/share/doc/smartspot/*")),
    ("vocoder-plugin", ("/usr/local/lib/smartspotd/*",)),
    ("wm8960-driver", ("/usr/src/wm8960-soundcard-1.0/*", "/usr/lib/modules/*/updates/*", "/lib/modules/*/updates/*",
                       "/var/lib/dkms/*", "/usr/bin/wm8960-soundcard", "/etc/wm8960-soundcard/*")),
)
SKIP_TOP = ("proc", "sys", "dev", "run", "tmp", "var/tmp", "var/cache", "var/log", "var/lib/apt/lists", "boot/firmware", "home", "root",
            "mnt", "media", "lost+found", "srv")


def owned_paths(root):
    """Every path a package installed (dpkg's lists), as the image sees it with /bin, /lib, /sbin merged into /usr."""
    owned = set()
    info = inside(root, "/var/lib/dpkg/info")
    for name in os.listdir(info) if info and os.path.isdir(info) else []:
        if name.endswith(".list"):
            with open(os.path.join(info, name), encoding="utf-8", errors="replace") as f:
                for line in f:
                    p = line.rstrip("\n")
                    if p:
                        owned.add(merged(p))
    diversions = read_in(root, "/var/lib/dpkg/diversions") or ""
    lines = diversions.splitlines()
    for i in range(0, len(lines) - 2, 3):       # diverted from, to, by whom: the new place is the package's too
        owned.add(merged(lines[i + 1]))
    return owned


def merged(path):
    for top in ("/bin/", "/sbin/", "/lib/", "/lib64/"):
        if path.startswith(top):
            return "/usr" + path
    return path


def is_elf(full):
    try:
        with open(full, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def unowned(root, owned):
    """{component: count} of the files no package installed, and [path] of the programs (ELF) among them that
    belong to no known part of the image."""
    counts, strays = {}, []
    root = root.rstrip("/")
    for dirpath, dirs, files in os.walk(root):
        rel = dirpath[len(root):].lstrip("/")
        dirs[:] = [d for d in dirs if (rel + "/" + d).lstrip("/") not in SKIP_TOP and not os.path.islink(os.path.join(dirpath, d))]
        for n in files:
            full = os.path.join(dirpath, n)
            path = "/" + (rel + "/" + n).lstrip("/")
            if merged(path) in owned or path in owned:
                continue
            st = os.lstat(full)
            if not stat.S_ISREG(st.st_mode):
                continue
            part = next((c for c, globs in COMPONENTS if any(fnmatch.fnmatch(path, g) for g in globs)), None)
            if part is None:
                part = "etc" if path.startswith("/etc/") else "generated"
                if is_elf(full):
                    strays.append(path)
                    part = "unknown program"
            counts[part] = counts.get(part, 0) + 1
    return counts, sorted(strays)


def inventory(root):
    status = read_in(root, "/var/lib/dpkg/status")
    if status is None:
        raise SystemExit("compliance: %s has no /var/lib/dpkg/status" % root)
    packages, problems = [], []
    for p in paragraphs(status):
        st = p.get("Status", "").split()
        if len(st) == 3 and st[2] in ("not-installed", "config-files"):
            continue
        if len(st) != 3 or st[2] != "installed" or st[1] != "ok":
            problems.append("%s: %s" % (p.get("Package"), p.get("Status")))
            continue
        src, srcver = source_of(p.get("Source"), p["Package"], p["Version"])
        packages.append({"package": p["Package"], "version": p["Version"], "architecture": p.get("Architecture", ""),
                         "source": src, "source_version": srcver, "section": p.get("Section", ""),
                         "origin": []})
    # where each one came from: apt's lists of this build (none are left in a finished image)
    lists, where = {}, {}
    ldir = inside(root, "/var/lib/apt/lists")
    for name in sorted(os.listdir(ldir)) if ldir and os.path.isdir(ldir) else []:
        full = os.path.join(ldir, name)
        if name.endswith("InRelease") or name.endswith("_Release"):
            with open(full, "rb") as f:
                data = f.read()
            date = re.search(rb"^Date: (.+)$", data, re.M)
            lists[name] = {"sha256": hashlib.sha256(data).hexdigest(), "date": date.group(1).decode().strip() if date else ""}
            continue
        u = list_url(name)
        if not u or u["kind"] == "source":
            continue
        with open(full, "rb") as f:
            raw = f.read()
        lists[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "url": "%s/dists/%s" % (u["base"], u["dist"])}
        for q in paragraphs(decompress(name, raw).decode("utf-8", "replace")):
            key = (q.get("Package"), q.get("Version"), q.get("Architecture"))
            where.setdefault(key, []).append({"list": name, "base": u["base"], "dist": u["dist"], "filename": q.get("Filename", ""),
                                              "sha256": q.get("SHA256", ""), "size": int(q.get("Size", "0") or 0)})
    for pkg in packages:
        pkg["origin"] = where.get((pkg["package"], pkg["version"], pkg["architecture"]), [])
    owned = owned_paths(root)
    counts, strays = unowned(root, owned)
    return {"tool": TOOL, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(os.environ.get("SOURCE_DATE_EPOCH") or time.time()))),
            "dpkg_status_sha256": hashlib.sha256(status.encode()).hexdigest(),
            "apt_sources": apt_sources(root), "lists": lists, "problems": problems,
            "packages": sorted(packages, key=lambda p: (p["package"], p["architecture"])),
            "not_from_packages": {"counts": counts, "unknown_programs": strays}}


# ---- fetching -------------------------------------------------------------------------------------------


class FetchError(Exception):
    def __init__(self, url, why):
        super().__init__("%s: %s" % (url, why))
        self.url, self.why = url, why


class Net:
    """A few tries for each address, then an error that says what happened."""

    def __init__(self, tries=3, timeout=120, sleep=time.sleep):
        self.tries, self.timeout, self.sleep = tries, timeout, sleep

    def open(self, url):
        return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=self.timeout)

    def _try(self, url, fn):
        last = None
        for n in range(self.tries):
            try:
                with self.open(url) as r:
                    return fn(r)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                if e.code in (400, 401, 403, 404, 410):
                    break
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
                last = str(getattr(e, "reason", e))[:200]
            if n + 1 < self.tries:
                self.sleep(2 ** (n + 1))
        raise FetchError(url, last or "no answer")

    def get(self, url, limit=512 << 20):
        return self._try(url, lambda r: r.read(limit + 1)[:limit + 1])

    def get_file(self, url, dest):
        """Into dest (written whole or not at all): (sha256, sha1, size)."""
        def save(r):
            h256, h1, size = hashlib.sha256(), hashlib.sha1(), 0
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                while True:
                    block = r.read(1 << 20)
                    if not block:
                        break
                    h256.update(block)
                    h1.update(block)
                    size += len(block)
                    f.write(block)
            os.replace(tmp, dest)
            return h256.hexdigest(), h1.hexdigest(), size
        return self._try(url, save)


class Store:
    """Files by their sha256, once for every bundle that needs them (--cache)."""

    def __init__(self, path):
        self.path = path
        os.makedirs(path, exist_ok=True)

    def where(self, sha256):
        return os.path.join(self.path, sha256[:2], sha256)

    def has(self, sha256):
        return os.path.isfile(self.where(sha256))

    def fetch(self, net, url, sha256=None, size=None, sha1=None):
        """The file at url, which must have this digest (or, from snapshot.debian.org, this sha1). Its path in the store."""
        if sha256 and self.has(sha256):
            return self.where(sha256), sha256
        os.makedirs(os.path.join(self.path, "tmp"), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.join(self.path, "tmp"))
        os.close(fd)
        try:
            got256, got1, got_size = net.get_file(url, tmp)
            if sha256 and got256 != sha256:
                raise FetchError(url, "sha256 %s, not %s" % (got256, sha256))
            if sha1 and got1 != sha1:
                raise FetchError(url, "sha1 %s, not %s" % (got1, sha1))
            if size is not None and got_size != size:
                raise FetchError(url, "%d bytes, not %d" % (got_size, size))
            os.makedirs(os.path.dirname(self.where(got256)), exist_ok=True)
            os.replace(tmp, self.where(got256))
            return self.where(got256), got256
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def place(src, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):
        os.remove(dest)
    try:
        os.link(src, dest)
    except OSError:
        shutil.copyfile(src, dest)


# ---- signed indexes -------------------------------------------------------------------------------------


def sqv_verify(data, keyring):
    """The text of a signed InRelease when its signature holds with this keyring; ValueError otherwise."""
    with tempfile.TemporaryDirectory() as d:
        signed, out = os.path.join(d, "InRelease"), os.path.join(d, "out")
        with open(signed, "wb") as f:
            f.write(data)
        r = subprocess.run(["sqv", "--keyring", keyring, "--cleartext", "--output", out, signed],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if r.returncode != 0 or not os.path.isfile(out):
            raise ValueError("signature does not hold with %s: %s" % (os.path.basename(keyring), r.stderr.decode()[-300:].strip()))
        with open(out, "rb") as f:
            return f.read().decode("utf-8", "replace")


class Index:
    """The source packages of the archives the image uses, from their signed indexes."""

    def __init__(self, net, store, keyrings, verify=sqv_verify, log=print):
        self.net, self.store, self.keyrings, self.verify, self.log = net, store, keyrings, verify, log
        self.entries = {}           # (source, version) -> [entry]
        self.read = []              # what was read: InRelease addresses, their digests, the keyring
        self.failed = []

    def keyring(self, signed_by):
        k = os.path.join(self.keyrings, os.path.basename(signed_by)) if signed_by else ""
        if not k or not os.path.isfile(k):
            raise ValueError("no keyring %r for this archive" % signed_by)
        return k

    def release(self, base, suite, keyring):
        url = "%s/dists/%s/InRelease" % (base.rstrip("/"), suite)
        data = self.net.get(url, 64 << 20)
        text = self.verify(data, keyring)
        rel = paragraphs(text)[0] if paragraphs(text) else {}
        files = {name: (h, size) for h, size, name in checksums(rel.get("SHA256"))}
        self.read.append({"url": url, "sha256": hashlib.sha256(data).hexdigest(), "keyring": os.path.basename(keyring),
                          "date": rel.get("Date", "")})
        return files

    def add_archive(self, base, suite, components, signed_by, label):
        try:
            keyring = self.keyring(signed_by)
            files = self.release(base, suite, keyring)
        except (FetchError, ValueError) as e:
            self.failed.append("%s %s: %s" % (base, suite, e))
            return
        for comp in components:
            for ext in (".xz", ".gz", ""):
                path = "%s/source/Sources%s" % (comp, ext)
                if path not in files:
                    continue
                h, size = files[path]
                url = "%s/dists/%s/%s" % (base.rstrip("/"), suite, path)
                try:
                    where, _ = self.store.fetch(self.net, url, sha256=h, size=size)
                except FetchError as e:
                    self.failed.append(str(e))
                    break
                with open(where, "rb") as f:
                    text = decompress(path, f.read()).decode("utf-8", "replace")
                n = 0
                for p in paragraphs(text):
                    if "Package" not in p or "Version" not in p:
                        continue
                    self.entries.setdefault((p["Package"], p["Version"]), []).append({
                        "archive": label, "base": base.rstrip("/"), "suite": suite, "component": comp,
                        "directory": p.get("Directory", ""), "files": checksums(p.get("Checksums-Sha256")),
                        "trust": "index of %s %s, signed (%s)" % (base.rstrip("/"), suite, os.path.basename(signed_by))})
                    n += 1
                self.log("  %s %s %s: %d source packages" % (base, suite, comp, n))
                break
            else:
                self.log("  %s %s %s: no source index (the archive publishes no source here)" % (base, suite, comp))


def archive_label(base):
    host = urllib.parse.urlparse(base).hostname or ""
    if host.endswith("debian.org"):
        return "debian"
    if host.endswith("raspberrypi.com") or host.endswith("raspberrypi.org"):
        return "raspberrypi"
    return host or "unknown"


# ---- sources --------------------------------------------------------------------------------------------

# Packages that are no Debian source package, and what stands in for their source.
UPSTREAM = {
    "tailscale": {"licence": "BSD-3-Clause", "where": "https://github.com/tailscale/tailscale/tree/v{version}",
                  "module": "tailscale.com",
                  "note": "built by Tailscale from github.com/tailscale/tailscale; BSD-3-Clause asks for no source. Its "
                          "own module and the modules it was built with, their source and licences, each by the digest "
                          "the program records: goinfo.json, sources/go/, notices/go/"},
}


def snapshot_srcfiles(src, ver):
    """snapshot.debian.org's list of the files of a source package at exactly this version."""
    return "https://snapshot.debian.org/mr/package/%s/%s/srcfiles?fileinfo=1" % (urllib.parse.quote(src), urllib.parse.quote(ver))


def snapshot_source(net, store, index, src, ver, keyrings_for, log):
    """A Debian source package that the archive's index no longer has, from snapshot.debian.org: its files
    by their sha1, and its .dsc checked against the archive's signed index of the day it came in."""
    tried = []
    url = snapshot_srcfiles(src, ver)
    tried.append(url)
    try:
        info = json.loads(net.get(url, 16 << 20).decode())
    except (FetchError, ValueError) as e:
        return None, tried, str(e)
    files = []
    for item in info.get("result", []):
        h = item.get("hash")
        fi = (info.get("fileinfo") or {}).get(h) or []
        if not h or not fi:
            continue
        files.append((h, fi))
    if not files:
        return None, tried, "snapshot.debian.org knows no files of %s %s" % (src, ver)
    got, dsc = [], None
    for h, fis in files:
        fi = fis[0]
        furl = "https://snapshot.debian.org/file/" + h
        tried.append(furl)
        try:
            where, sha256 = store.fetch(net, furl, sha1=h, size=int(fi.get("size", -1)) if str(fi.get("size", "")).isdigit() else None)
        except FetchError as e:
            return None, tried, str(e)
        got.append({"name": fi["name"], "sha256": sha256, "size": os.path.getsize(where), "store": where})
        if fi["name"] == "%s_%s.dsc" % (src, noepoch(ver)):
            dsc = (where, sha256, fis)
    if dsc is None:
        return None, tried, "no .dsc among the files snapshot.debian.org has for %s %s" % (src, ver)
    # every file the .dsc names, with its digest
    with open(dsc[0], encoding="utf-8", errors="replace") as f:
        d = paragraphs(f.read())
    named = checksums(d[0].get("Checksums-Sha256")) if d else []
    have = {g["name"]: g["sha256"] for g in got}
    for h, _size, name in named:
        if have.get(name) != h:
            return None, tried, "%s: the .dsc names %s with sha256 %s, snapshot.debian.org gave %s" % (src, name, h, have.get(name))
    # the signed index of the day the .dsc came into an archive of the image's kind: snapshot.debian.org names
    # every archive it saw it in (debian-security, debian, and their -debug twins, which have no source index)
    trust = "snapshot.debian.org, by sha1; the .dsc's own signature not checked"
    dsc_name = dsc[2][0]["name"]
    seen = sorted({(x.get("archive_name", ""), x.get("first_seen", "")) for x in dsc[2]
                   if x.get("archive_name") in ("debian-security", "debian") and x.get("first_seen")}, reverse=True)

    def in_index(archive, first, suite, keyring):
        base = "https://snapshot.debian.org/archive/%s/%s" % (archive, first)
        try:
            files_ = index.release(base, suite, keyring)
            for comp in ("main", "contrib", "non-free", "non-free-firmware"):
                for ext in (".xz", ".gz"):
                    p = "%s/source/Sources%s" % (comp, ext)
                    if p not in files_:
                        continue
                    where, _ = store.fetch(net, "%s/dists/%s/%s" % (base, suite, p), sha256=files_[p][0])
                    with open(where, "rb") as f:
                        for q in paragraphs(decompress(p, f.read()).decode("utf-8", "replace")):
                            if q.get("Package") == src and q.get("Version") == ver:
                                return dict((n, h) for h, _s, n in checksums(q.get("Checksums-Sha256"))).get(dsc_name) == dsc[1]
                    break
        except (FetchError, ValueError) as e:
            tried.append("%s %s: %s" % (base, suite, e))
        return False

    for archive, first in seen:
        hit = next((suite for suite, keyring in keyrings_for(archive) if in_index(archive, first, suite, keyring)), None)
        if hit:
            trust = "snapshot.debian.org; the .dsc as in the signed index of %s %s at %s" % (archive, hit, first)
            break
    log("    %s %s: snapshot.debian.org (%s)" % (src, ver, trust))
    return {"archive": "debian-snapshot", "files": got, "trust": trust,
            "verified": trust.startswith("snapshot.debian.org; the .dsc as in the signed index")}, tried, ""


def pool_source(net, store, base, src, ver, log):
    """A source package of an archive whose signed index no longer lists it, from its pool, by the .dsc's digests."""
    tried = []
    d = "pool/main/%s/%s" % (pool_prefix(src), src)
    url = "%s/%s/%s_%s.dsc" % (base.rstrip("/"), d, src, noepoch(ver))
    tried.append(url)
    try:
        where, sha256 = store.fetch(net, url)
    except FetchError as e:
        return None, tried, str(e)
    with open(where, encoding="utf-8", errors="replace") as f:
        p = paragraphs(f.read())
    if not p or p[0].get("Source") != src or p[0].get("Version") != ver:
        return None, tried, "%s is not the .dsc of %s %s" % (url, src, ver)
    got = [{"name": "%s_%s.dsc" % (src, noepoch(ver)), "sha256": sha256, "size": os.path.getsize(where), "store": where}]
    for h, size, name in checksums(p[0].get("Checksums-Sha256")):
        furl = "%s/%s/%s" % (base.rstrip("/"), d, name)
        tried.append(furl)
        try:
            w, _ = store.fetch(net, furl, sha256=h, size=size)
        except FetchError as e:
            return None, tried, str(e)
        got.append({"name": name, "sha256": h, "size": size, "store": w})
    log("    %s %s: the archive's pool (not in its signed index any more)" % (src, ver))
    return {"archive": archive_label(base) + "-pool", "files": got, "verified": False,
            "trust": "%s pool, by the digests of a .dsc that the signed index no longer lists; its own signature not checked" % base}, tried, ""


def sources(inv, keyrings, out, cache, tries=3, jobs=8, verify=sqv_verify, net=None, log=print):
    net = net or Net(tries)
    store = Store(cache)
    index = Index(net, store, keyrings, verify, log)
    log("the archives' signed indexes:")
    seen = set()
    for repo in inv["apt_sources"]:
        for uri in repo["uris"]:
            for suite in repo["suites"]:
                if (uri, suite) in seen:
                    continue
                seen.add((uri, suite))
                index.add_archive(uri, suite, repo["components"], repo["signed_by"], archive_label(uri))
    debian_rings = [(r["suites"], r["signed_by"]) for r in inv["apt_sources"] if any(archive_label(u) == "debian" for u in r["uris"])]

    def keyrings_for(archive):
        """The suites (and the keyring) of a Debian archive on snapshot.debian.org that the image's own suites
        stand for; with <codename>-proposed-updates, where a stable update comes in before a point release."""
        out_ = []
        for suites, signed_by in debian_rings:
            for s in suites:
                if (archive == "debian-security") != s.endswith("-security"):
                    continue
                try:
                    ring = index.keyring(signed_by)
                except ValueError:
                    continue
                for suite in [s] + ([s + "-proposed-updates"] if archive == "debian" and "-" not in s else []):
                    if (suite, ring) not in out_:
                        out_.append((suite, ring))
        return out_

    wanted = {}
    for p in inv["packages"]:
        wanted.setdefault((p["source"], p["source_version"]), []).append(p["package"])
    origin_of = {}
    for p in inv["packages"]:
        for o in p["origin"]:
            origin_of.setdefault((p["source"], p["source_version"]), set()).add(archive_label(o["base"]))
    result = {}

    def one(key):
        src, ver = key
        binaries = sorted(wanted[key])
        if src in UPSTREAM and not index.entries.get(key):
            u = UPSTREAM[src]
            return key, {"status": "upstream", "binaries": binaries, "licence": u["licence"],
                         "where": u["where"].format(version=noepoch(ver).split("-")[0]), "note": u["note"]}
        entries = index.entries.get(key, [])
        prefer = origin_of.get(key, set())
        entries = sorted(entries, key=lambda e: (e["archive"] not in prefer, e["archive"], e["suite"]))
        tried, errors = [], []
        for e in entries:
            got, ok = [], True
            for h, size, name in e["files"]:
                url = "%s/%s/%s" % (e["base"], e["directory"], name)
                tried.append(url)
                try:
                    where, _ = store.fetch(net, url, sha256=h, size=size)
                except FetchError as err:
                    errors.append(str(err))
                    ok = False
                    break
                got.append({"name": name, "sha256": h, "size": size, "store": where})
            if ok:
                return key, {"status": "complete", "binaries": binaries, "archive": e["archive"], "suite": e["suite"],
                             "trust": e["trust"], "verified": True, "files": got}
        # not (any more) in a signed index: Debian's snapshot, or the archive's pool
        if not entries:
            errors.append("not in the signed source index of any archive the image uses")
        everywhere = ["debian"] + sorted({archive_label(u) for r in inv["apt_sources"] for u in r["uris"]} - {"debian"})
        for label in (sorted(prefer) if prefer else everywhere):
            if label == "debian":
                got, t, why = snapshot_source(net, store, index, src, ver, keyrings_for, log)
            else:
                base = next((u for r in inv["apt_sources"] for u in r["uris"] if archive_label(u) == label), None)
                if base is None:
                    continue
                got, t, why = pool_source(net, store, base, src, ver, log)
            tried += t
            if got:
                got.update({"status": "complete", "binaries": binaries})
                return key, got
            errors.append(why)
        return key, {"status": "missing", "binaries": binaries, "tried": tried, "errors": errors}

    log("the source packages (%d):" % len(wanted))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for key, r in pool.map(one, sorted(wanted)):
            result["%s %s" % key] = r
            if r["status"] == "missing":
                log("    MISSING %s %s: %s" % (key[0], key[1], "; ".join(r["errors"])[:300]))
    # into the bundle: debian/<source>/<file>, raspberrypi/<source>/<file>, ...
    for key, r in result.items():
        for f in r.get("files", []):
            rel = "%s/%s/%s" % (r["archive"].split("-")[0], key.split()[0], f["name"])
            place(f.pop("store"), os.path.join(out, rel))
            f["path"] = rel
    manifest = {"tool": TOOL, "indexes": index.read, "index_failures": index.failed, "sources": result}
    with open(os.path.join(out, "sources.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    return manifest


# ---- Go programs ----------------------------------------------------------------------------------------

GO_MAGIC = b"\xff Go buildinf:"


def elf_section(data, name):
    """The bytes of an ELF64 little-endian section, or None."""
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    if not shoff or shstrndx >= shnum:
        return None

    def sh(i):
        return struct.unpack_from("<IIQQQQ", data, shoff + i * shentsize)

    strtab = sh(shstrndx)
    names = data[strtab[4]:strtab[4] + strtab[5]]
    for i in range(shnum):
        nm, _t, _fl, _addr, off, size = sh(i)
        end = names.find(b"\0", nm)
        if names[nm:end].decode("ascii", "replace") == name:
            return data[off:off + size]
    return None


def uvarint(data, pos):
    value, shift = 0, 0
    while True:
        b = data[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, pos
        shift += 7


def go_buildinfo(data):
    """(Go version, module lines) of a Go program built with Go 1.18 or later; None if it is not one."""
    sec = elf_section(data, ".go.buildinfo")
    if sec is None or not sec.startswith(GO_MAGIC) or len(sec) < 32 or not sec[15] & 2:
        return None
    n, pos = uvarint(sec, 32)
    version = sec[pos:pos + n].decode("utf-8", "replace")
    pos += n
    n, pos = uvarint(sec, pos)
    mod = sec[pos:pos + n]
    if len(mod) >= 33 and mod[-17:-16] == b"\n":
        mod = mod[16:-16]
    else:
        mod = b""
    return version, mod.decode("utf-8", "replace")


def go_modules(modinfo):
    """{"path", "main": {path, version, sum}, "deps": [{path, version, sum, replaced_by?}]}."""
    out = {"path": "", "main": None, "deps": [], "build": []}
    last = None
    for line in modinfo.splitlines():
        f = line.split("\t")
        if f[0] == "path" and len(f) > 1:
            out["path"] = f[1]
        elif f[0] in ("mod", "dep") and len(f) >= 3:
            m = {"path": f[1], "version": f[2], "sum": f[3] if len(f) > 3 else ""}
            if f[0] == "mod":
                out["main"] = m
            else:
                out["deps"].append(m)
            last = m
        elif f[0] == "=>" and last is not None and len(f) >= 3:
            last["replaced_by"] = {"path": f[1], "version": f[2], "sum": f[3] if len(f) > 3 else ""}
        elif f[0] == "build" and len(f) > 1:
            out["build"].append(f[1])
    return out


def goinfo(root):
    progs = []
    rootlen = len(root.rstrip("/"))
    for top in ("usr", "opt"):
        base = inside(root, "/" + top)
        for dirpath, dirs, files in os.walk(base) if base else []:
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(dirpath, d))]
            for n in files:
                full = os.path.join(dirpath, n)
                try:
                    st = os.lstat(full)
                    if not stat.S_ISREG(st.st_mode) or st.st_size < 4096 or not is_elf(full):
                        continue
                    with open(full, "rb") as f:
                        data = f.read()
                except OSError:
                    continue
                bi = go_buildinfo(data)
                if bi:
                    progs.append({"file": full[rootlen:], "sha256": hashlib.sha256(data).hexdigest(), "go": bi[0],
                                  "modules": go_modules(bi[1])})
    return {"tool": TOOL, "programs": sorted(progs, key=lambda p: p["file"])}


def go_escape(s):
    return "".join("!" + c.lower() if "A" <= c <= "Z" else c for c in s)


def dirhash_h1(zdata):
    """The h1: digest of a module zip (golang.org/x/mod/sumdb/dirhash.Hash1)."""
    lines = []
    with zipfile.ZipFile(io.BytesIO(zdata)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if "\n" in info.filename:
                raise ValueError("a file name with a newline")
            lines.append((info.filename, hashlib.sha256(z.read(info)).hexdigest()))
    summary = "".join("%s  %s\n" % (h, n) for n, h in sorted(lines))
    return "h1:" + base64.b64encode(hashlib.sha256(summary.encode()).digest()).decode()


LICENCE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|PATENTS|UNLICENSE|AUTHORS|COPYRIGHT)([._-].*)?$", re.I)


def gomods(info, out, cache, tries=3, net=None, log=print):
    net = net or Net(tries)
    store = Store(cache)
    want, result, own = {}, {}, {}
    for prog in info["programs"]:
        mods = prog["modules"]
        for m in mods["deps"]:
            use = m.get("replaced_by") or m
            if use["version"] in ("", "(devel)"):
                continue
            want.setdefault((use["path"], use["version"]), use.get("sum", ""))
        # the program's own module: fetched and checked like the others where the program records its digest (a
        # program built as a module, as Tailscale's are); else its terms are its package's (notices/copyright/)
        main = mods.get("main") or {}
        rev = next((b.split("=", 1)[1] for b in mods.get("build", []) if b.startswith("vcs.revision=")), "")
        if main and main.get("sum", "").startswith("h1:") and main["version"] not in ("", "(devel)"):
            want.setdefault((main["path"], main["version"]), main["sum"])
            own.setdefault("%s@%s" % (main["path"], main["version"]), []).append(prog["file"])
        elif main:
            entry = result.setdefault("%s %s (the program's own module)" % (main["path"], main["version"]),
                                      {"status": "main", "revision": rev, "programs": []})
            entry["programs"].append(prog["file"])
    for (path, version), h1 in sorted(want.items()):
        key = "%s@%s" % (path, version)
        url = "https://proxy.golang.org/%s/@v/%s.zip" % (go_escape(path), go_escape(version))
        try:
            where, sha256 = store.fetch(net, url)
            with open(where, "rb") as f:
                zdata = f.read()
            have = dirhash_h1(zdata)
        except (FetchError, ValueError, zipfile.BadZipFile) as e:
            result[key] = {"status": "missing", "url": url, "error": str(e)}
            log("    MISSING %s: %s" % (key, e))
            continue
        if h1 and have != h1:
            result[key] = {"status": "missing", "url": url, "error": "h1 %s, the program says %s" % (have, h1)}
            log("    MISSING %s: the zip is not the module the program was built with" % key)
            continue
        rel = "go/%s.zip" % key.replace("/", "!")
        place(where, os.path.join(out, "sources", rel))
        licences = []
        with zipfile.ZipFile(io.BytesIO(zdata)) as z:
            prefix = "%s@%s/" % (path, version)
            for name in z.namelist():
                inner = name[len(prefix):] if name.startswith(prefix) else name
                if "/" not in inner and LICENCE_FILE.match(inner):
                    dest = os.path.join(out, "notices", "go", key.replace("/", "!"), inner)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with open(dest, "wb") as f:
                        f.write(z.read(name))
                    licences.append(inner)
        result[key] = {"status": "complete" if licences else "no-licence-file", "sha256": sha256, "h1": have,
                       "checked": bool(h1), "path": "sources/" + rel, "licences": licences}
        if key in own:
            result[key]["own_module_of"] = own[key]
    # the Go standard library and runtime: one licence for the Go version each program was built with
    for go in sorted({p["go"] for p in info["programs"]}):
        url = "https://raw.githubusercontent.com/golang/go/%s/LICENSE" % go
        key = "%s (standard library)" % go
        try:
            data = net.get(url, 1 << 20)
        except FetchError as e:
            result[key] = {"status": "missing", "url": url, "error": str(e)}
            continue
        dest = os.path.join(out, "notices", "go", go, "LICENSE")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        result[key] = {"status": "complete", "url": url, "licences": ["LICENSE"], "sha256": hashlib.sha256(data).hexdigest()}
    with open(os.path.join(out, "gomods.json"), "w", encoding="utf-8") as f:
        json.dump({"tool": TOOL, "modules": result}, f, indent=1, sort_keys=True)
    return result


# ---- notices --------------------------------------------------------------------------------------------

NONFREE = re.compile(r"^(non-free|non-free-firmware|contrib)/")


def module_notice(p, mods, out):
    """For a package that brings no copyright file of its own (UPSTREAM): the licence files of its program's own
    module, fetched and checked against the digest the program records (gomods), as its notice; or None."""
    u = UPSTREAM.get(p["source"]) or {}
    key = "%s@v%s" % (u.get("module", ""), noepoch(p["version"]).split("-")[0])
    m = (mods or {}).get(key) or {}
    if not u.get("module") or m.get("status") != "complete" or not m.get("checked") or not m.get("own_module_of"):
        return None
    parts = []
    for n in m["licences"]:
        with open(os.path.join(out, "go", key.replace("/", "!"), n), "rb") as f:
            parts.append(b"==> " + n.encode() + b" <==\n" + f.read())
    head = ("%s %s brings no copyright file of its own. Its terms, from the source of the program's own module %s\n"
            "(proxy.golang.org, %s, the digest the programs %s record):\n\n"
            % (p["package"], p["version"], key, m["h1"], ", ".join(m["own_module_of"]))).encode()
    return head + b"\n".join(parts)


def notices(root, firmware, inv, out, mods=None):
    copy_dir = os.path.join(out, "copyright")
    os.makedirs(copy_dir, exist_ok=True)
    missing, rows = [], []
    for p in inv["packages"]:
        data = read_in(root, "/usr/share/doc/%s/copyright" % p["package"], binary=True)
        flag = "non-free" if NONFREE.match(p.get("section", "")) else ""
        if data is None:
            data = module_notice(p, mods, out)
            if data is not None:
                with open(os.path.join(copy_dir, p["package"]), "wb") as f:
                    f.write(data)
                rows.append((p["package"], p["version"], "copyright/%s (its module's licence; the package has none)" % p["package"], flag))
                continue
            missing.append(p["package"])
            rows.append((p["package"], p["version"], "MISSING", flag))
            continue
        with open(os.path.join(copy_dir, p["package"]), "wb") as f:
            f.write(data)
        rows.append((p["package"], p["version"], "copyright/" + p["package"], flag))
    fw_files = []
    for name in sorted(os.listdir(firmware)):
        if re.match(r"(?i)^(licen[cs]e|copying)", name) and os.path.isfile(os.path.join(firmware, name)):
            os.makedirs(os.path.join(out, "firmware"), exist_ok=True)
            shutil.copyfile(os.path.join(firmware, name), os.path.join(out, "firmware", name))
            fw_files.append(name)
    extra = []
    for label, path in (("SmartSPOT", "/opt/smartspot/LICENSE"), ("SmartSPOT (TailChaser authors)", "/usr/share/doc/smartspot/LICENSES/TailChaser-AUTHORS"),
                        ("WM8960 driver", "/usr/src/wm8960-soundcard-1.0/LICENSE")):
        data = read_in(root, path, binary=True)
        if data is not None:
            dest = os.path.join(out, "parts", label.split()[0].lower(), os.path.basename(path))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            extra.append((label, os.path.relpath(dest, out)))
    voc = inside(root, "/usr/share/doc/smartspot/vocoder-LICENSES")
    if voc and os.path.isdir(voc):
        shutil.copytree(voc, os.path.join(out, "parts", "vocoder"), dirs_exist_ok=True)
        for n in ("VOCODER-NOTICE.md",):
            data = read_in(root, "/usr/share/doc/smartspot/" + n, binary=True)
            if data is not None:
                with open(os.path.join(out, "parts", "vocoder", n), "wb") as f:
                    f.write(data)
        extra.append(("vocoder plugin (mbelib-neo, pffft-neo)", "parts/vocoder/"))
    with open(os.path.join(out, "NOTICES.md"), "w", encoding="utf-8") as f:
        f.write("# Notices of the image\n\nGenerated by image/release/compliance.py. Every package installed in the image, "
                "its copyright file as the package installed it, and the terms of what no package installed.\n\n")
        f.write("## Raspberry Pi firmware (boot partition)\n\n")
        if fw_files:
            f.write("Binary only, under its own terms, which the files below give in full. They allow redistribution in binary "
                    "form without modification, for developing for, running or using a Raspberry Pi device (or an authorised "
                    "derivative device), and ask for the notice to go with every copy: %s.\n\n" % ", ".join("firmware/" + n for n in fw_files))
        else:
            f.write("**No licence file was found on the boot partition.**\n\n")
        f.write("## Parts built for this image\n\n")
        for label, rel in extra:
            f.write("- %s: `%s`\n" % (label, rel))
        f.write("\nThe Go modules of the image's Go programs (Tailscale): `go/` here, and `gomods.json`.\n\n")
        f.write("## Packages (%d; %d marked non-free or contrib by their section)\n\n| package | version | copyright | |\n|---|---|---|---|\n"
                % (len(rows), sum(1 for r in rows if r[3])))
        for r in rows:
            f.write("| %s | %s | %s | %s |\n" % r)
    return {"missing": missing, "firmware": fw_files, "parts": extra, "packages": len(rows)}


# ---- SBOM -----------------------------------------------------------------------------------------------


def spdx_id(*parts):
    return "SPDXRef-" + re.sub(r"[^A-Za-z0-9.-]", "-", "-".join(parts))


def sbom(bundle, name):
    with open(os.path.join(bundle, "inventory.json"), encoding="utf-8") as f:
        inv = json.load(f)
    srcs = _load(bundle, "sources/sources.json", {"sources": {}})["sources"]
    mods = _load(bundle, "gomods.json", {"modules": {}})["modules"]
    image_id = spdx_id("image", name)
    stamp = inv.get("created") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(os.environ.get("SOURCE_DATE_EPOCH", time.time()))))
    doc = {"spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT", "name": name,
           "documentNamespace": "https://github.com/Guru-RF/SmartSPOT/spdx/%s-%s" % (name, inv["dpkg_status_sha256"][:16]),
           "creationInfo": {"created": stamp, "creators": ["Tool: " + TOOL]},
           "packages": [{"SPDXID": image_id, "name": name, "versionInfo": name, "downloadLocation": "NOASSERTION",
                         "filesAnalyzed": False, "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION",
                         "copyrightText": "NOASSERTION", "primaryPackagePurpose": "OPERATING-SYSTEM"}],
           "relationships": [{"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES", "relatedSpdxElement": image_id}]}
    for p in inv["packages"]:
        o = p["origin"][0] if p["origin"] else None
        pid = spdx_id("deb", p["package"], p["architecture"])
        entry = {"SPDXID": pid, "name": p["package"], "versionInfo": p["version"],
                 "downloadLocation": "%s/%s" % (o["base"], o["filename"]) if o and o["filename"] else "NOASSERTION",
                 "filesAnalyzed": False, "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION", "copyrightText": "NOASSERTION",
                 "supplier": "NOASSERTION", "sourceInfo": "built from the source package %s %s (%s)" % (
                     p["source"], p["source_version"], srcs.get("%s %s" % (p["source"], p["source_version"]), {}).get("status", "not looked for")),
                 "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                   "referenceLocator": "pkg:deb/%s/%s@%s?arch=%s" % (
                                       "raspberrypi" if o and archive_label(o["base"]) == "raspberrypi" else "debian", p["package"],
                                       urllib.parse.quote(p["version"], safe=""), p["architecture"])}]}
        if o and o["sha256"]:
            entry["checksums"] = [{"algorithm": "SHA256", "checksumValue": o["sha256"]}]
        doc["packages"].append(entry)
        doc["relationships"].append({"spdxElementId": image_id, "relationshipType": "CONTAINS", "relatedSpdxElement": pid})
    for key, m in sorted(mods.items()):
        if "@" not in key:
            continue
        path, version = key.rsplit("@", 1)
        pid = spdx_id("go", path, version)
        doc["packages"].append({"SPDXID": pid, "name": path, "versionInfo": version, "downloadLocation":
                                "https://proxy.golang.org/%s/@v/%s.zip" % (go_escape(path), go_escape(version)),
                                "filesAnalyzed": False, "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION",
                                "copyrightText": "NOASSERTION", "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                                                                  "referenceLocator": "pkg:golang/%s@%s" % (path, version)}]})
        doc["relationships"].append({"spdxElementId": image_id, "relationshipType": "CONTAINS", "relatedSpdxElement": pid})
    for f in sorted(os.listdir(os.path.join(bundle, "build-sources"))) if os.path.isdir(os.path.join(bundle, "build-sources")) else []:
        if f.endswith(".tar"):
            pid = spdx_id("built", f[:-4])
            doc["packages"].append({"SPDXID": pid, "name": f[:-4], "versionInfo": f[:-4], "downloadLocation": "NOASSERTION",
                                    "filesAnalyzed": False, "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION",
                                    "copyrightText": "NOASSERTION", "comment": "source of a part built for the image: build-sources/" + f})
            doc["relationships"].append({"spdxElementId": image_id, "relationshipType": "CONTAINS", "relatedSpdxElement": pid})
    return doc


def _load(bundle, rel, default):
    try:
        with open(os.path.join(bundle, rel), encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return default


# ---- sums, check, pack ------------------------------------------------------------------------------------


def all_files(bundle):
    for dirpath, _dirs, files in os.walk(bundle):
        for n in files:
            rel = os.path.relpath(os.path.join(dirpath, n), bundle)
            if rel != "SHA256SUMS":
                yield rel


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sums(bundle):
    with open(os.path.join(bundle, "SHA256SUMS"), "w", encoding="utf-8") as f:
        for rel in sorted(all_files(bundle)):
            f.write("%s  %s\n" % (sha256_of(os.path.join(bundle, rel)), rel))


def check(bundle, allow_weaker=False):
    """Everything a bundle has to hold, or what it does not: [line], and whether it all holds."""
    bad, lines = [], []

    def need(cond, ok, fail):
        (lines.append("ok    " + ok) if cond else (bad.append(fail), lines.append("FAIL  " + fail)))

    sumsfile = os.path.join(bundle, "SHA256SUMS")
    listed = {}
    if os.path.isfile(sumsfile):
        with open(sumsfile, encoding="utf-8") as f:
            for line in f:
                h, _, rel = line.rstrip("\n").partition("  ")
                listed[rel] = h
    files = set(all_files(bundle)) - {"check.txt"}      # written while this runs; listed afterwards (bundle)
    judged = files | ({"check.txt"} & set(listed) & set(all_files(bundle)))
    wrong = [r for r in sorted(judged) if listed.get(r) != sha256_of(os.path.join(bundle, r))] if listed else ["SHA256SUMS"]
    need(listed and not wrong and set(listed) - {"check.txt"} == files,
         "SHA256SUMS: all %d files, each as listed" % len(files),
         "SHA256SUMS does not list every file with its digest: %s" % ", ".join(wrong[:10] + sorted((set(listed) - files) - {"check.txt"})[:10]))
    inv = _load(bundle, "inventory.json", None)
    need(inv is not None and inv.get("packages"), "inventory.json: %d packages" % len((inv or {}).get("packages", [])), "inventory.json is not there")
    if not inv:
        return lines, False
    need(not inv.get("problems"), "every package is installed whole", "packages not installed whole: %s" % inv.get("problems"))
    strays = inv.get("not_from_packages", {}).get("unknown_programs", [])
    need(not strays, "every program in the image comes from a package or a part built here",
         "programs from neither a package nor a part built here: %s" % ", ".join(strays[:20]))
    now = _load(bundle, "inventory-of-the-image.json", None)
    if now is not None:
        a = {(p["package"], p["version"], p["architecture"]) for p in inv["packages"]}
        b = {(p["package"], p["version"], p["architecture"]) for p in now["packages"]}
        need(a == b, "the image holds exactly the packages of the build's inventory (%d)" % len(a),
             "the image and the build's inventory differ: %s" % sorted(a ^ b)[:10])
    else:
        bad.append("inventory-of-the-image.json is not there")
        lines.append("FAIL  inventory-of-the-image.json is not there (the image was not read back)")
    srcs = _load(bundle, "sources/sources.json", {"sources": {}})["sources"]
    keys = sorted({"%s %s" % (p["source"], p["source_version"]) for p in inv["packages"]})
    missing = [k for k in keys if srcs.get(k, {}).get("status") not in ("complete", "upstream")]
    need(not missing, "the source of all %d source packages is here" % len(keys),
         "%d source packages are missing: %s" % (len(missing), ", ".join(missing[:30])))
    files_bad = []
    for k in keys:
        for f in srcs.get(k, {}).get("files", []):
            p = os.path.join(bundle, "sources", f["path"])
            if not os.path.isfile(p) or os.path.getsize(p) != f["size"]:
                files_bad.append(f["path"])
    need(not files_bad, "every file of every source package is here, of its size", "source files missing: %s" % files_bad[:20])
    weaker = sorted(k for k in keys if srcs.get(k, {}).get("status") == "complete" and not srcs[k].get("verified"))
    if allow_weaker:
        lines.append("note  %d source packages were not checked against a signed index: %s" % (len(weaker), ", ".join(weaker)))
    else:
        need(not weaker, "every source package was checked against an archive's signed index",
             "%d source packages were not checked against a signed index: %s" % (len(weaker), ", ".join(weaker[:30])))
    mods = _load(bundle, "gomods.json", None)
    info = _load(bundle, "goinfo.json", None)
    if info is not None and info.get("programs"):
        need(mods is not None, "the Go modules were looked for", "gomods.json is not there")
        lost = sorted(k for k, m in (mods or {}).get("modules", {}).items() if m["status"] not in ("complete", "main"))
        need(not lost, "every Go module, with its licence file (%d)" % len((mods or {}).get("modules", {})),
             "Go modules without source or licence file: %s" % ", ".join(lost[:20]))
    nots = os.path.join(bundle, "notices")
    absent = [p["package"] for p in inv["packages"] if not os.path.isfile(os.path.join(nots, "copyright", p["package"]))]
    need(not absent, "the copyright file of every package", "no copyright file for: %s" % ", ".join(absent[:30]))
    need(os.path.isfile(os.path.join(nots, "firmware", "LICENCE.broadcom")), "the firmware's licence (LICENCE.broadcom)",
         "the firmware's licence (LICENCE.broadcom) is not there")
    bs = os.path.join(bundle, "build-sources")
    have = set(os.listdir(bs)) if os.path.isdir(bs) else set()
    need(any(n.startswith("smartspot-") and n.endswith("-source.tar") for n in have) and "RECIPE.txt" in have,
         "the source of SmartSPOT as built, and the recipe", "build-sources/ lacks the SmartSPOT source or RECIPE.txt")
    manifest = ""
    for n in os.listdir(bundle):
        if n.endswith(".manifest.txt"):
            with open(os.path.join(bundle, n), encoding="utf-8") as f:
                manifest = f.read()
    need(manifest, "the image's manifest", "the image's manifest is not there")
    if "vocoder plugin: " in manifest and "vocoder plugin: none" not in manifest:
        need(any(n.startswith("mbelib-neo-") for n in have) and any(n.startswith("pffft-neo-") for n in have),
             "the source of the vocoder plugin (mbelib-neo, pffft-neo)", "build-sources/ lacks the codec source of the vocoder plugin")
        need(os.path.isdir(os.path.join(nots, "parts", "vocoder")), "the vocoder's notice and licences", "notices/parts/vocoder is not there")
    if "wm8960 modules: /" in manifest:
        need(any(n.startswith("WM8960-Audio-HAT-") for n in have) and "wm8960-soundcard-1.0-as-built.tar" in have,
             "the source of the WM8960 driver, as fetched and as built", "build-sources/ lacks the WM8960 driver's source")
    doc = _load(bundle, "sbom.spdx.json", None)
    need(doc is not None and len([p for p in doc.get("packages", []) if p["SPDXID"].startswith("SPDXRef-deb-")]) == len(inv["packages"]),
         "the SBOM names every package", "sbom.spdx.json is not there or does not name every package")
    return lines, not bad


def pack(bundle, out, volume_mb=1900):
    """The bundle as tar volumes of at most volume_mb MiB, no file split; and their SHA256SUMS."""
    os.makedirs(out, exist_ok=True)
    limit = volume_mb << 20
    files = sorted(all_files(bundle)) + ["SHA256SUMS"]
    vols, cur, size = [], [], 0
    for rel in files:
        s = os.path.getsize(os.path.join(bundle, rel)) + 1024
        if s > limit:
            raise SystemExit("compliance: %s alone is larger than a volume" % rel)
        if cur and size + s > limit - 10240:
            vols.append(cur)
            cur, size = [], 0
        cur.append(rel)
        size += s
    if cur:
        vols.append(cur)
    name = os.path.basename(bundle.rstrip("/"))
    written = []
    for i, vol in enumerate(vols, 1):
        path = os.path.join(out, "%s.part%02d-of-%02d.tar" % (name, i, len(vols)))
        with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as t:
            for rel in vol:
                info = t.gettarinfo(os.path.join(bundle, rel), arcname="%s/%s" % (name, rel))
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = 0
                with open(os.path.join(bundle, rel), "rb") as f:
                    t.addfile(info, f)
        written.append(path)
    with open(os.path.join(out, "%s.SHA256SUMS" % name), "w", encoding="utf-8") as f:
        for p in written:
            f.write("%s  %s\n" % (sha256_of(p), os.path.basename(p)))
    return written


# ---- the command line --------------------------------------------------------------------------------------


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write(__doc__)
        return 0 if argv else 2
    cmd, args = argv[0], argv[1:]
    opts, many = {}, {}
    i = 0
    while i < len(args):
        if not args[i].startswith("--"):
            sys.stderr.write("compliance: what is %r?\n" % args[i])
            return 2
        k = args[i]
        if k == "--allow-weaker":
            opts[k] = True
            i += 1
            continue
        if i + 1 >= len(args):
            sys.stderr.write("compliance: %s needs a value\n" % k)
            return 2
        opts[k] = args[i + 1]
        many.setdefault(k, []).append(args[i + 1])
        i += 2

    def need(*keys):
        for k in keys:
            if k not in opts:
                raise SystemExit("compliance %s: %s is needed" % (cmd, k))

    def write_json(path, data):
        with open(path + ".new", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(path + ".new", path)

    if cmd == "inventory":
        need("--root", "--out")
        inv = inventory(opts["--root"])
        write_json(opts["--out"], inv)
        print("compliance inventory: %d packages from %d source packages; %d with no archive of this build; unknown programs: %d"
              % (len(inv["packages"]), len({(p["source"], p["source_version"]) for p in inv["packages"]}),
                 sum(1 for p in inv["packages"] if not p["origin"]), len(inv["not_from_packages"]["unknown_programs"])))
        return 0
    if cmd == "sources":
        need("--inventory", "--keyrings", "--out")
        with open(opts["--inventory"], encoding="utf-8") as f:
            inv = json.load(f)
        os.makedirs(opts["--out"], exist_ok=True)
        m = sources(inv, opts["--keyrings"], opts["--out"], opts.get("--cache", os.path.join(opts["--out"], ".cache")),
                    int(opts.get("--tries", "3")), int(opts.get("--jobs", "8")))
        lost = [k for k, r in m["sources"].items() if r["status"] == "missing"]
        print("compliance sources: %d source packages, %d missing%s" % (len(m["sources"]), len(lost), (": " + ", ".join(lost)) if lost else ""))
        return 1 if lost or m["index_failures"] else 0
    if cmd == "goinfo":
        need("--root", "--out")
        info = goinfo(opts["--root"])
        write_json(opts["--out"], info)
        print("compliance goinfo: %d Go programs (%s)" % (len(info["programs"]), ", ".join(p["file"] for p in info["programs"])))
        return 0
    if cmd == "gomods":
        need("--goinfo", "--out")
        with open(opts["--goinfo"], encoding="utf-8") as f:
            info = json.load(f)
        r = gomods(info, opts["--out"], opts.get("--cache", os.path.join(opts["--out"], ".cache")), int(opts.get("--tries", "3")))
        lost = [k for k, m in r.items() if m["status"] not in ("complete", "main")]
        print("compliance gomods: %d modules, %d without source or licence file%s" % (len(r), len(lost), (": " + ", ".join(lost)) if lost else ""))
        return 1 if lost else 0
    if cmd == "notices":
        need("--root", "--firmware", "--inventory", "--out")
        with open(opts["--inventory"], encoding="utf-8") as f:
            inv = json.load(f)
        mods = None
        if "--gomods" in opts:
            with open(opts["--gomods"], encoding="utf-8") as f:
                mods = json.load(f)["modules"]
        r = notices(opts["--root"], opts["--firmware"], inv, opts["--out"], mods)
        print("compliance notices: %d packages, %d without a copyright file%s; firmware: %s" % (
            r["packages"], len(r["missing"]), (" (" + ", ".join(r["missing"]) + ")") if r["missing"] else "", ", ".join(r["firmware"]) or "NONE"))
        return 1 if r["missing"] or not r["firmware"] else 0
    if cmd == "sbom":
        need("--bundle", "--name", "--out")
        write_json(opts["--out"], sbom(opts["--bundle"], opts["--name"]))
        return 0
    if cmd == "sums":
        need("--bundle")
        sums(opts["--bundle"])
        return 0
    if cmd == "check":
        need("--bundle")
        lines, ok = check(opts["--bundle"], bool(opts.get("--allow-weaker")))
        text = "\n".join(lines) + "\n\ncompliance check: %s\n" % ("everything is there" if ok else "NOT COMPLETE")
        sys.stdout.write(text)
        return 0 if ok else 1
    if cmd == "pack":
        need("--bundle", "--out")
        for p in pack(opts["--bundle"], opts["--out"], int(opts.get("--volume-mb", "1900"))):
            print(p)
        return 0
    sys.stderr.write("compliance: no command %r\n" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
