#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""image/release/compliance.py and image/release/eligible, without a network: what an image holds, the source
of every package at exactly its version through a chain of signed indexes, the Go modules by their h1: digests,
the notices, the SBOM, and the check that fails on anything missing. The archives, snapshot.debian.org and the
Go proxy are stand-ins in memory; a "signature" is a line the stand-in for sqv checks."""
import base64
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import lzma
import os
import shutil
import struct
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.realpath(__file__))
RELEASE = os.path.join(os.path.dirname(HERE), "release")
sys.path.insert(0, RELEASE)
import compliance  # noqa: E402  pylint: disable=wrong-import-position

_spec = importlib.util.spec_from_loader("eligible", importlib.machinery.SourceFileLoader("eligible", os.path.join(RELEASE, "eligible")))
eligible = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eligible)
payload = eligible.payload      # image/checks/payload.py, as eligible imports it

DEBIAN = "http://deb.debian.org/debian"
SECURITY = "http://deb.debian.org/debian-security"
RPI = "http://archive.raspberrypi.com/debian"
SNAP = "https://snapshot.debian.org"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tmpdir(test):
    d = tempfile.mkdtemp(prefix="compliance-")
    test.addCleanup(shutil.rmtree, d, True)
    return d


def write(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class FakeNet:
    """Addresses and what they give; anything else is a 404."""

    def __init__(self):
        self.files, self.asked = {}, []

    def get(self, url, limit=1 << 30):
        self.asked.append(url)
        if url not in self.files:
            raise compliance.FetchError(url, "HTTP 404")
        return self.files[url]

    def get_file(self, url, dest):
        data = self.get(url)
        write(dest, data)
        return sha256(data), hashlib.sha1(data).hexdigest(), len(data)


def signed(text, keyring):
    return ("SIGNED-WITH %s\n" % keyring).encode() + text.encode()


def fake_sqv(data, keyring):
    """The stand-in for sqv: the text when the first line names this keyring, ValueError otherwise."""
    first, _, rest = data.partition(b"\n")
    if first != ("SIGNED-WITH %s" % os.path.basename(keyring)).encode():
        raise ValueError("signature does not hold with %s" % os.path.basename(keyring))
    return rest.decode()


def publish(net, base, suite, packages, keyring="debian-archive-keyring.pgp", comp="main", serve_files=True):
    """An archive's signed source index for these (name, version, {file: data}), and the files in its pool."""
    text = ""
    for name, ver, files in packages:
        d = "pool/%s/%s/%s" % (comp, compliance.pool_prefix(name), name)
        text += "Package: %s\nVersion: %s\nDirectory: %s\nChecksums-Sha256:\n" % (name, ver, d)
        for fname, data in files.items():
            text += " %s %d %s\n" % (sha256(data), len(data), fname)
            if serve_files:
                net.files["%s/%s/%s" % (base, d, fname)] = data
        text += "\n"
    xz = lzma.compress(text.encode())
    rel = "Origin: Test\nSuite: %s\nDate: Sat, 12 Dec 2026 09:00:00 UTC\nSHA256:\n %s %d %s/source/Sources.xz\n" % (suite, sha256(xz), len(xz), comp)
    net.files["%s/dists/%s/InRelease" % (base, suite)] = signed(rel, keyring)
    net.files["%s/dists/%s/%s/source/Sources.xz" % (base, suite, comp)] = xz


def dsc(name, ver, files, clearsigned=False):
    text = "Format: 3.0 (quilt)\nSource: %s\nVersion: %s\nChecksums-Sha256:\n" % (name, ver)
    for fname, data in files.items():
        text += " %s %d %s\n" % (sha256(data), len(data), fname)
    if clearsigned:     # as the archives' .dsc files are: the armor's header first, the signature last
        text = ("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA512\n\n" + text +
                "\n-----BEGIN PGP SIGNATURE-----\n\niQIzBAEBCgAdFiEE\n=abcd\n-----END PGP SIGNATURE-----\n")
    return text.encode()


def package(name, version, source=None, source_version=None, base=DEBIAN, section="misc"):
    return {"package": name, "version": version, "architecture": "arm64", "source": source or name,
            "source_version": source_version or version, "section": section,
            "origin": [{"list": "x", "base": base, "dist": "trixie", "filename": "pool/main/%s.deb" % name, "sha256": "ab" * 32, "size": 1}]}


def inventory(packages, rpi=False, security=False):
    srcs = [{"file": "/etc/apt/sources.list.d/debian.sources", "uris": [DEBIAN], "suites": ["trixie"], "components": ["main"],
             "signed_by": "/usr/share/keyrings/debian-archive-keyring.pgp"}]
    if security:
        srcs.append({"file": "/etc/apt/sources.list.d/debian.sources", "uris": [SECURITY], "suites": ["trixie-security"],
                     "components": ["main"], "signed_by": "/usr/share/keyrings/debian-archive-keyring.pgp"})
    if rpi:
        srcs.append({"file": "/etc/apt/sources.list.d/raspi.sources", "uris": [RPI], "suites": ["trixie"], "components": ["main"],
                     "signed_by": "/usr/share/keyrings/raspberrypi-archive-keyring.pgp"})
    return {"tool": compliance.TOOL, "created": "2026-12-20T00:00:00Z", "dpkg_status_sha256": "0" * 64, "apt_sources": srcs,
            "lists": {}, "problems": [], "packages": packages, "not_from_packages": {"counts": {}, "unknown_programs": []}}


class ControlFiles(unittest.TestCase):
    def test_a_clearsigned_dsc_is_its_text_without_the_armors_header(self):
        p = compliance.paragraphs(dsc("bluez", "5.82-1.1+rpt2", {"bluez_5.82.orig.tar.gz": b"x"}, clearsigned=True).decode())
        self.assertEqual(len(p), 1, p)
        self.assertEqual((p[0]["Source"], p[0]["Version"]), ("bluez", "5.82-1.1+rpt2"))
        self.assertEqual(compliance.checksums(p[0]["Checksums-Sha256"])[0][2], "bluez_5.82.orig.tar.gz")

    def test_paragraphs_keep_lines_that_go_on_and_leave_the_signature_out(self):
        text = ("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA512\n\nPackage: a\nChecksums-Sha256:\n aa 1 a.dsc\n bb 2 a.tar.xz\n\n"
                "Package: b\nVersion: 1\n-----BEGIN PGP SIGNATURE-----\nnot: this\n")
        p = compliance.paragraphs(text)
        self.assertEqual([q.get("Package") for q in p], ["a", "b"], "the armor's header (Hash: ...) is no paragraph")
        self.assertEqual(compliance.checksums(p[0]["Checksums-Sha256"]), [("aa", 1, "a.dsc"), ("bb", 2, "a.tar.xz")])
        self.assertNotIn("not", p[1])

    def test_the_source_of_a_binary_package(self):
        self.assertEqual(compliance.source_of("", "a", "1.0-1"), ("a", "1.0-1"))
        self.assertEqual(compliance.source_of("b", "libb1", "2.0-1"), ("b", "2.0-1"))
        self.assertEqual(compliance.source_of("b (2.0-1)", "libb1", "2.0-1+b1"), ("b", "2.0-1"), "a binNMU's source is not its version")
        self.assertEqual(compliance.source_of("linux (6.18.65-1+rpt1)", "linux-image-6.18.65+rpt-rpi-v8", "1:6.18.65-1+rpt1"),
                         ("linux", "6.18.65-1+rpt1"))
        self.assertEqual(compliance.noepoch("1:20260519-1~bpo13+1+rpt4"), "20260519-1~bpo13+1+rpt4")
        self.assertEqual((compliance.pool_prefix("libgsm"), compliance.pool_prefix("linux"), compliance.pool_prefix("lib")), ("libg", "l", "l"))


class Inventory(unittest.TestCase):
    def setUp(self):
        self.root = r = tmpdir(self)
        write(r + "/var/lib/dpkg/status",
              "Package: a\nStatus: install ok installed\nVersion: 1.0-1\nArchitecture: arm64\nSection: utils\n\n"
              "Package: libb1\nStatus: install ok installed\nVersion: 2.0-1+b1\nSource: b (2.0-1)\nArchitecture: arm64\n\n"
              "Package: gone\nStatus: deinstall ok config-files\nVersion: 3\n\n"
              "Package: half\nStatus: install reinstreq half-installed\nVersion: 4\n")
        write(r + "/var/lib/dpkg/info/a.list", "/.\n/bin\n/bin/a\n")
        write(r + "/var/lib/dpkg/info/libb1:arm64.list", "/usr/lib/libb.so.1\n")
        os.makedirs(r + "/usr/bin")
        os.symlink("usr/bin", r + "/bin")
        write(r + "/usr/bin/a", b"\x7fELF owned")
        write(r + "/usr/lib/libb.so.1", b"\x7fELF owned too")
        write(r + "/usr/local/bin/stray", b"\x7fELF from nobody")
        write(r + "/usr/local/sbin/smartspotd", b"\x7fELF ours")
        write(r + "/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so", b"\x7fELF the plugin")
        write(r + "/etc/hostname", "x\n")
        write(r + "/etc/apt/sources.list.d/debian.sources",
              "Types: deb deb-src\nURIs: http://deb.debian.org/debian/\nSuites: trixie trixie-updates\nComponents: main non-free-firmware\n"
              "Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp\n\nTypes: deb-src\nURIs: http://src.only/\nSuites: x\nComponents: main\n\n"
              "Types: deb\nURIs: http://off/\nSuites: x\nComponents: main\nEnabled: no\n")
        write(r + "/etc/apt/sources.list.d/tailscale.list",
              "# Tailscale\ndeb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian trixie main\n")
        lists = r + "/var/lib/apt/lists/"
        write(lists + "deb.debian.org_debian_dists_trixie_InRelease", "Date: Sat, 12 Dec 2026 09:00:00 UTC\n")
        write(lists + "deb.debian.org_debian_dists_trixie_main_binary-arm64_Packages.xz", lzma.compress(
            b"Package: a\nVersion: 1.0-1\nArchitecture: arm64\nFilename: pool/main/a/a/a_1.0-1_arm64.deb\nSHA256: " + b"1" * 64 + b"\nSize: 10\n\n"
            b"Package: libb1\nVersion: 2.0-1+b1\nArchitecture: arm64\nFilename: pool/main/b/b/libb1_2.0-1+b1_arm64.deb\nSHA256: " + b"2" * 64 + b"\nSize: 20\n"))

    def test_what_the_image_holds_and_where_it_came_from(self):
        inv = compliance.inventory(self.root)
        got = {p["package"]: p for p in inv["packages"]}
        self.assertEqual(sorted(got), ["a", "libb1"], "config-files only is not installed; half-installed is a problem")
        self.assertEqual((got["libb1"]["source"], got["libb1"]["source_version"]), ("b", "2.0-1"))
        self.assertEqual(got["a"]["origin"][0]["filename"], "pool/main/a/a/a_1.0-1_arm64.deb")
        self.assertEqual(got["a"]["origin"][0]["base"], "http://deb.debian.org/debian")
        self.assertEqual(inv["problems"], ["half: install reinstreq half-installed"])
        self.assertEqual(inv["not_from_packages"]["unknown_programs"], ["/usr/local/bin/stray"])
        self.assertEqual(inv["not_from_packages"]["counts"].get("vocoder-plugin"), 1)
        self.assertEqual(inv["not_from_packages"]["counts"].get("smartspot"), 1)
        self.assertEqual(inv["not_from_packages"]["counts"].get("etc"), 3, "hostname and the two apt source files")

    def test_the_archives_its_apt_uses(self):
        got = compliance.apt_sources(self.root)
        self.assertEqual([(s["uris"], s["suites"], s["signed_by"]) for s in got], [
            (["http://deb.debian.org/debian/"], ["trixie", "trixie-updates"], "/usr/share/keyrings/debian-archive-keyring.pgp"),
            (["https://pkgs.tailscale.com/stable/debian"], ["trixie"], "/usr/share/keyrings/tailscale-archive-keyring.gpg")])

    def test_an_absolute_link_means_the_images_root(self):
        os.symlink("/etc/hostname", self.root + "/usr/bin/h")
        self.assertEqual(compliance.read_in(self.root, "/usr/bin/h"), "x\n")
        os.symlink("../../../../../../../../etc/passwd", self.root + "/usr/bin/out")
        self.assertIsNone(compliance.read_in(self.root, "/usr/bin/out"), "never the machine's /etc/passwd")


class Sources(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir(self)
        self.rings = self.d + "/keyrings"
        for k in ("debian-archive-keyring.pgp", "raspberrypi-archive-keyring.pgp"):
            write(os.path.join(self.rings, k), "a keyring")
        self.net = FakeNet()
        self.a = {"a_1.0-1.dsc": b"dsc of a", "a_1.0.orig.tar.xz": b"source of a" * 100}
        self.b = {"b_2.0-1.dsc": b"dsc of b", "b_2.0.orig.tar.xz": b"source of b"}

    def run_sources(self, inv):
        logged = []
        out = self.d + "/bundle/sources"
        os.makedirs(out, exist_ok=True)
        m = compliance.sources(inv, self.rings, out, self.d + "/cache", net=self.net, verify=fake_sqv, log=logged.append, jobs=2)
        return m, out, logged

    def test_every_source_at_exactly_its_version_through_the_signed_index(self):
        publish(self.net, DEBIAN, "trixie", [("a", "1.0-1", self.a), ("b", "2.0-1", self.b)])
        m, out, _ = self.run_sources(inventory([package("a", "1.0-1"), package("libb1", "2.0-1+b1", "b", "2.0-1")]))
        for key, files in (("a 1.0-1", self.a), ("b 2.0-1", self.b)):
            r = m["sources"][key]
            self.assertEqual((r["status"], r["verified"]), ("complete", True), key)
            for f in r["files"]:
                with open(os.path.join(out, f["path"]), "rb") as fh:
                    self.assertEqual(fh.read(), files[f["name"]])
        self.assertEqual(m["sources"]["b 2.0-1"]["binaries"], ["libb1"])
        self.assertEqual(m["index_failures"], [])

    def test_another_version_is_never_taken_for_the_one_in_the_image(self):
        publish(self.net, DEBIAN, "trixie", [("a", "1.0-2", {"a_1.0-2.dsc": b"newer"})])
        m, _, logged = self.run_sources(inventory([package("a", "1.0-1")]))
        r = m["sources"]["a 1.0-1"]
        self.assertEqual(r["status"], "missing")
        self.assertNotIn("files", r)
        self.assertIn(SNAP + "/mr/package/a/1.0-1/srcfiles?fileinfo=1", r["tried"], "it says where it looked")
        self.assertTrue(any("MISSING a 1.0-1" in l for l in logged))

    def test_a_file_that_is_not_the_one_the_index_names(self):
        publish(self.net, DEBIAN, "trixie", [("a", "1.0-1", self.a)])
        self.net.files[DEBIAN + "/pool/main/a/a/a_1.0.orig.tar.xz"] = b"something else"
        m, out, _ = self.run_sources(inventory([package("a", "1.0-1")]))
        self.assertEqual(m["sources"]["a 1.0-1"]["status"], "missing")
        self.assertFalse(os.path.exists(os.path.join(out, "debian", "a", "a_1.0.orig.tar.xz")))

    def test_an_index_whose_signature_does_not_hold_is_not_used(self):
        publish(self.net, DEBIAN, "trixie", [("a", "1.0-1", self.a)], keyring="someone-else.pgp")
        m, _, _ = self.run_sources(inventory([package("a", "1.0-1")]))
        self.assertEqual(m["sources"]["a 1.0-1"]["status"], "missing")
        self.assertTrue(m["index_failures"] and "signature does not hold" in m["index_failures"][0])

    def snapshot(self, name, ver, files, first="20261201T000000Z", listed=True, seen=(("debian", None),), listed_in=("debian", "trixie")):
        """snapshot.debian.org with this source package, as having come into the archives of seen (archive, day or
        None for first), in that order; and the signed index listed_in (archive, suite) of its day."""
        info = {"result": [], "fileinfo": {}}
        for fname, data in files.items():
            h = hashlib.sha1(data).hexdigest()
            info["result"].append({"hash": h})
            info["fileinfo"][h] = [{"name": fname, "size": len(data), "first_seen": when or first, "archive_name": a} for a, when in seen]
            self.net.files[SNAP + "/file/" + h] = data
        self.net.files[compliance.snapshot_srcfiles(name, ver)] = json.dumps(info).encode()
        if listed:
            d = [k for k in files if k.endswith(".dsc")][0]
            archive, suite = listed_in
            when = dict(seen).get(archive) or first
            publish(self.net, "%s/archive/%s/%s" % (SNAP, archive, when), suite, [(name, ver, {d: files[d]})], serve_files=False)

    def test_a_version_the_archive_has_left_from_snapshot_checked_against_the_index_of_its_day(self):
        publish(self.net, DEBIAN, "trixie", [])
        tar = b"old source"
        files = {"c_0.9-1.dsc": dsc("c", "0.9-1", {"c_0.9.orig.tar.gz": tar}), "c_0.9.orig.tar.gz": tar}
        self.snapshot("c", "0.9-1", files)
        m, out, _ = self.run_sources(inventory([package("c", "0.9-1")]))
        r = m["sources"]["c 0.9-1"]
        self.assertEqual((r["status"], r["archive"], r["verified"]), ("complete", "debian-snapshot", True), r.get("trust"))
        self.assertTrue(os.path.isfile(os.path.join(out, "debian", "c", "c_0.9.orig.tar.gz")))

    def test_a_security_update_that_snapshot_names_first_in_a_debug_archive(self):
        # snapshot.debian.org lists the archives a .dsc came into; the -debug twins have no source index, and the one
        # that counts here (debian-security) is not the first named
        publish(self.net, DEBIAN, "trixie", [])
        publish(self.net, SECURITY, "trixie-security", [])
        tar = b"patched source"
        files = {"s_4.17-2+deb13u1.dsc": dsc("s", "1:4.17-2+deb13u1", {"s_4.17.orig.tar.xz": tar}), "s_4.17.orig.tar.xz": tar}
        self.snapshot("s", "1:4.17-2+deb13u1", files,
                      seen=(("debian-security-debug", "20261125T163318Z"), ("debian-security", "20261125T163320Z"),
                            ("debian-debug", "20261127T203721Z"), ("debian", "20261127T203736Z")),
                      listed_in=("debian-security", "trixie-security"))
        m, _, _ = self.run_sources(inventory([package("s", "1:4.17-2+deb13u1", base=SECURITY)], security=True))
        r = m["sources"]["s 1:4.17-2+deb13u1"]
        self.assertEqual((r["status"], r["verified"]), ("complete", True), r.get("trust"))
        self.assertIn("debian-security trixie-security at 20261125T163320Z", r["trust"])

    def test_a_stable_update_checked_against_proposed_updates_of_its_day(self):
        publish(self.net, DEBIAN, "trixie", [])
        tar = b"updated source"
        files = {"u_2.0-1+deb13u1.dsc": dsc("u", "2.0-1+deb13u1", {"u_2.0.orig.tar.xz": tar}), "u_2.0.orig.tar.xz": tar}
        self.snapshot("u", "2.0-1+deb13u1", files, listed_in=("debian", "trixie-proposed-updates"))
        m, _, _ = self.run_sources(inventory([package("u", "2.0-1+deb13u1")]))
        r = m["sources"]["u 2.0-1+deb13u1"]
        self.assertEqual((r["status"], r["verified"]), ("complete", True), r.get("trust"))
        self.assertIn("trixie-proposed-updates", r["trust"])

    def test_from_snapshot_in_the_index_of_another_archive_than_it_came_into_does_not_count(self):
        publish(self.net, DEBIAN, "trixie", [])
        tar = b"source"
        files = {"w_1.0-1.dsc": dsc("w", "1.0-1", {"w_1.0.orig.tar.xz": tar}), "w_1.0.orig.tar.xz": tar}
        self.snapshot("w", "1.0-1", files, seen=(("debian-debug", None),), listed_in=("debian-debug", "trixie"))
        m, _, _ = self.run_sources(inventory([package("w", "1.0-1")]))
        self.assertEqual((m["sources"]["w 1.0-1"]["status"], m["sources"]["w 1.0-1"]["verified"]), ("complete", False))

    def test_from_snapshot_but_in_no_signed_index_is_complete_and_not_verified(self):
        publish(self.net, DEBIAN, "trixie", [])
        tar = b"old source"
        self.snapshot("c", "0.9-1", {"c_0.9-1.dsc": dsc("c", "0.9-1", {"c_0.9.orig.tar.gz": tar}), "c_0.9.orig.tar.gz": tar}, listed=False)
        m, _, _ = self.run_sources(inventory([package("c", "0.9-1")]))
        self.assertEqual((m["sources"]["c 0.9-1"]["status"], m["sources"]["c 0.9-1"]["verified"]), ("complete", False))

    def test_from_snapshot_a_file_the_dsc_does_not_name_so(self):
        for signed in (False, True):
            self.net = FakeNet()
            publish(self.net, DEBIAN, "trixie", [])
            self.snapshot("c", "0.9-1", {"c_0.9-1.dsc": dsc("c", "0.9-1", {"c_0.9.orig.tar.gz": b"what it should be"}, clearsigned=signed),
                                         "c_0.9.orig.tar.gz": b"what it is"})
            m, _, _ = self.run_sources(inventory([package("c", "0.9-1")]))
            self.assertEqual(m["sources"]["c 0.9-1"]["status"], "missing", "clearsigned" if signed else "plain")

    def test_the_raspberry_pi_archives_pool_by_the_dscs_digests(self):
        publish(self.net, DEBIAN, "trixie", [])
        publish(self.net, RPI, "trixie", [], keyring="raspberrypi-archive-keyring.pgp")
        tar = b"kernel source"
        self.net.files[RPI + "/pool/main/l/linux/linux_6.18.65-1+rpt1.dsc"] = b"Source: linux\nVersion: 1:6.18.65-1+rpt1\n" + \
            ("Checksums-Sha256:\n %s %d linux_6.18.65.orig.tar.xz\n" % (sha256(tar), len(tar))).encode()
        self.net.files[RPI + "/pool/main/l/linux/linux_6.18.65.orig.tar.xz"] = tar
        m, _, _ = self.run_sources(inventory([package("linux-image-6.18.65+rpt-rpi-v8", "1:6.18.65-1+rpt1", "linux", "1:6.18.65-1+rpt1", base=RPI)], rpi=True))
        r = m["sources"]["linux 1:6.18.65-1+rpt1"]
        self.assertEqual((r["status"], r["archive"], r["verified"]), ("complete", "raspberrypi-pool", False))

    def test_a_raspberry_pi_version_that_no_index_lists_any_more_from_its_pool(self):
        # the image keeps a version of the base image that the archive has since replaced: no origin in any index
        publish(self.net, DEBIAN, "trixie", [])
        publish(self.net, RPI, "trixie", [("bluez", "5.82-1.1+rpt3", {"bluez_5.82-1.1+rpt3.dsc": b"newer"})], keyring="raspberrypi-archive-keyring.pgp")
        tar = b"bluez source"
        self.net.files[RPI + "/pool/main/b/bluez/bluez_5.82-1.1+rpt2.dsc"] = dsc("bluez", "5.82-1.1+rpt2", {"bluez_5.82.orig.tar.gz": tar}, clearsigned=True)
        self.net.files[RPI + "/pool/main/b/bluez/bluez_5.82.orig.tar.gz"] = tar
        pkg = package("bluez", "5.82-1.1+rpt2")
        pkg["origin"] = []
        m, out, _ = self.run_sources(inventory([pkg], rpi=True))
        r = m["sources"]["bluez 5.82-1.1+rpt2"]
        self.assertEqual((r["status"], r["archive"], r["verified"]), ("complete", "raspberrypi-pool", False))
        self.assertTrue(os.path.isfile(os.path.join(out, "raspberrypi", "bluez", "bluez_5.82.orig.tar.gz")))
        self.assertIn(SNAP + "/mr/package/bluez/5.82-1.1%2Brpt2/srcfiles?fileinfo=1", self.net.asked, "Debian's snapshot first")

    def test_tailscale_is_upstream(self):
        publish(self.net, DEBIAN, "trixie", [])
        m, _, _ = self.run_sources(inventory([package("tailscale", "1.106.4")]))
        r = m["sources"]["tailscale 1.106.4"]
        self.assertEqual((r["status"], r["licence"]), ("upstream", "BSD-3-Clause"))
        self.assertIn("v1.106.4", r["where"])


def elf(sections, pad=5000):
    """A little-endian ELF64 file with these sections (name -> bytes)."""
    names = b"\0"
    offs = {}
    for n in list(sections) + [".shstrtab"]:
        offs[n] = len(names)
        names += n.encode() + b"\0"
    blob = bytearray(64)
    placed = []
    for n, data in sections.items():
        placed.append((n, len(blob), len(data)))
        blob += data
    placed.append((".shstrtab", len(blob), len(names)))
    blob += names
    while len(blob) % 8:
        blob += b"\0"
    shoff = len(blob)
    blob += bytes(64)
    for n, off, size in placed:
        blob += struct.pack("<IIQQQQIIQQ", offs[n], 1, 0, 0, off, size, 0, 0, 1, 0)
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    head += struct.pack("<HHIQQQIHHHHHH", 2, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, len(placed) + 1, len(placed))
    blob[:64] = head
    return bytes(blob) + bytes(pad)


def buildinfo(version, modinfo):
    sentinel = bytes(range(16))
    mod = sentinel + modinfo.encode() + sentinel

    def uv(n):
        out = b""
        while n >= 0x80:
            out += bytes([n & 0x7F | 0x80])
            n >>= 7
        return out + bytes([n])
    return compliance.GO_MAGIC + bytes([8, 2]) + bytes(16) + uv(len(version)) + version.encode() + uv(len(mod)) + mod


def module_zip(path, version, files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, data in files.items():
            z.writestr("%s@%s/%s" % (path, version, n), data)
    return buf.getvalue()


def h1(zdata):
    """dirhash.Hash1, written again here: sha256 of the lines "<sha256 hex>  <name>\\n", sorted by name."""
    with zipfile.ZipFile(io.BytesIO(zdata)) as z:
        lines = sorted((i.filename, hashlib.sha256(z.read(i)).hexdigest()) for i in z.infolist())
    return "h1:" + base64.b64encode(hashlib.sha256("".join("%s  %s\n" % (h, n) for n, h in lines).encode()).digest()).decode()


class Go(unittest.TestCase):
    MODINFO = ("path\ttailscale.com/cmd/tailscaled\nmod\ttailscale.com\t(devel)\t\n"
               "dep\tgithub.com/Good/mod\tv1.2.3\t%s\ndep\tgolang.org/x/bad\tv0.1.0\th1:AAAA\n"
               "dep\texample.com/old\tv1.0.0\th1:old\n=>\texample.com/new\tv1.1.0\t%s\n"
               "build\t-trimpath=true\nbuild\tvcs.revision=" + "c" * 40 + "\n")

    def test_the_modules_a_go_program_was_built_with(self):
        prog = elf({".text": b"code", ".go.buildinfo": buildinfo("go1.27.4", "path\tx\nmod\tx\t(devel)\t\ndep\ty\tv1\th1:z\n")})
        version, mod = compliance.go_buildinfo(prog)
        self.assertEqual(version, "go1.27.4")
        m = compliance.go_modules(mod)
        self.assertEqual((m["path"], m["main"]["path"], m["deps"][0]["sum"]), ("x", "x", "h1:z"))
        self.assertIsNone(compliance.go_buildinfo(elf({".text": b"code"})), "a program that is not Go's")

    def test_goinfo_finds_them_in_the_image(self):
        root = tmpdir(self)
        write(root + "/usr/sbin/tailscaled", elf({".go.buildinfo": buildinfo("go1.27.4", "path\tx\nmod\tx\t(devel)\t\n")}))
        write(root + "/usr/bin/c-program", elf({".text": b"x"}))
        info = compliance.goinfo(root)
        self.assertEqual([p["file"] for p in info["programs"]], ["/usr/sbin/tailscaled"])

    def test_h1_is_dirhash(self):
        z = module_zip("github.com/a/b", "v1.0.0", {"LICENSE": b"MIT", "go.mod": b"module github.com/a/b\n", "x/y.go": b"package y\n"})
        self.assertEqual(compliance.dirhash_h1(z), h1(z))
        self.assertEqual(compliance.go_escape("github.com/Good/Mod"), "github.com/!good/!mod")

    def test_every_module_by_its_digest_with_its_licence(self):
        good = module_zip("github.com/Good/mod", "v1.2.3", {"LICENSE": b"BSD", "a.go": b"package a"})
        new = module_zip("example.com/new", "v1.1.0", {"COPYING": b"GPL", "a.go": b"package a"})
        bad = module_zip("golang.org/x/bad", "v0.1.0", {"LICENSE": b"BSD"})
        net = FakeNet()
        net.files["https://proxy.golang.org/github.com/!good/mod/@v/v1.2.3.zip"] = good
        net.files["https://proxy.golang.org/example.com/new/@v/v1.1.0.zip"] = new
        net.files["https://proxy.golang.org/golang.org/x/bad/@v/v0.1.0.zip"] = bad
        net.files["https://raw.githubusercontent.com/golang/go/go1.27.4/LICENSE"] = b"Go's licence"
        info = {"programs": [{"file": "/usr/sbin/tailscaled", "go": "go1.27.4",
                              "modules": compliance.go_modules(self.MODINFO % (h1(good), h1(new)))}]}
        d = tmpdir(self)
        r = compliance.gomods(info, d, d + "/cache", net=net, log=lambda *_: None)
        self.assertEqual(r["github.com/Good/mod@v1.2.3"]["status"], "complete")
        self.assertEqual(r["example.com/new@v1.1.0"]["licences"], ["COPYING"], "the module that replaced the one named")
        self.assertNotIn("example.com/old@v1.0.0", r)
        self.assertEqual(r["golang.org/x/bad@v0.1.0"]["status"], "missing", "a zip that is not what the program was built with")
        main = r["tailscale.com (devel) (the program's own module)"]
        self.assertEqual((main["status"], main["revision"]), ("main", "c" * 40), "no digest of it: its package's terms")
        self.assertEqual(r["go1.27.4 (standard library)"]["status"], "complete")
        with open(os.path.join(d, "notices", "go", "github.com!Good!mod@v1.2.3", "LICENSE"), "rb") as f:
            self.assertEqual(f.read(), b"BSD")


    def own(self, zdata, said):
        net = FakeNet()
        net.files["https://proxy.golang.org/tailscale.com/@v/v1.106.4.zip"] = zdata
        net.files["https://raw.githubusercontent.com/golang/go/go1.27.4/LICENSE"] = b"Go's licence"
        mod = compliance.go_modules("path\ttailscale.com/cmd/tailscaled\nmod\ttailscale.com\tv1.106.4\t%s\n" % said)
        info = {"programs": [{"file": f, "go": "go1.27.4", "modules": mod} for f in ("/usr/bin/tailscale", "/usr/sbin/tailscaled")]}
        d = tmpdir(self)
        return compliance.gomods(info, d, d + "/cache", net=net, log=lambda *_: None), d

    def test_a_programs_own_module_by_the_digest_it_records(self):
        z = module_zip("tailscale.com", "v1.106.4", {"LICENSE": b"BSD-3-Clause, The Tailscale Authors", "a.go": b"package a"})
        r, d = self.own(z, h1(z))
        m = r["tailscale.com@v1.106.4"]
        self.assertEqual((m["status"], m["checked"], m["own_module_of"]), ("complete", True, ["/usr/bin/tailscale", "/usr/sbin/tailscaled"]))
        self.assertTrue(os.path.isfile(os.path.join(d, "sources", "go", "tailscale.com@v1.106.4.zip")))
        self.assertFalse(any("own module" in k for k in r), "fetched, so no stand-in entry")

    def test_a_programs_own_module_that_is_not_what_it_records(self):
        z = module_zip("tailscale.com", "v1.106.4", {"LICENSE": b"BSD", "a.go": b"package a, changed"})
        r, _ = self.own(z, "h1:" + base64.b64encode(b"\0" * 32).decode())
        self.assertEqual(r["tailscale.com@v1.106.4"]["status"], "missing")


class Notices(unittest.TestCase):
    def setUp(self):
        self.root, self.out = tmpdir(self), tmpdir(self)
        write(self.root + "/usr/share/doc/a/copyright", "terms of a")
        write(self.root + "/fw/LICENCE.broadcom", "Broadcom's terms")
        write(self.out + "/go/tailscale.com@v1.106.4/LICENSE", "BSD-3-Clause, The Tailscale Authors")
        self.inv = inventory([package("a", "1.0-1"), package("tailscale", "1.106.4", base="https://pkgs.tailscale.com/stable/debian")])

    def mods(self, **kw):
        m = {"status": "complete", "checked": True, "own_module_of": ["/usr/sbin/tailscaled"], "h1": "h1:x", "licences": ["LICENSE"]}
        m.update(kw)
        return {"tailscale.com@v1.106.4": m}

    def test_a_package_with_no_copyright_file_has_its_modules_licence(self):
        r = compliance.notices(self.root, self.root + "/fw", self.inv, self.out, self.mods())
        self.assertEqual(r["missing"], [])
        with open(self.out + "/copyright/tailscale", encoding="utf-8") as f:
            text = f.read()
        self.assertIn("brings no copyright file of its own", text)
        self.assertIn("BSD-3-Clause, The Tailscale Authors", text)

    def test_only_a_module_checked_against_the_programs_digest_stands_in(self):
        for kw in ({"checked": False}, {"status": "no-licence-file"}, {"own_module_of": []}):
            shutil.rmtree(self.out + "/copyright", ignore_errors=True)
            r = compliance.notices(self.root, self.root + "/fw", self.inv, self.out, self.mods(**kw))
            self.assertEqual(r["missing"], ["tailscale"], kw)
        r = compliance.notices(self.root, self.root + "/fw", self.inv, self.out)
        self.assertEqual(r["missing"], ["tailscale"], "and none without gomods")


class Bundle(unittest.TestCase):
    """A bundle that holds everything, and what check says when one part of it is not as it should be."""

    def make(self, manifest="name: x\nvocoder plugin: none\nwm8960 modules: \n", weaker=False):
        b = tmpdir(self) + "/smartspot-TEST-x-pi4-ti-nocodec.bundle"
        inv = inventory([package("a", "1.0-1"), package("libb1", "2.0-1+b1", "b", "2.0-1")])
        write(b + "/inventory.json", json.dumps(inv))
        write(b + "/inventory-of-the-image.json", json.dumps(inv))
        write(b + "/x.manifest.txt", manifest)
        write(b + "/sources/debian/a/a_1.0-1.dsc", b"a")
        write(b + "/sources/debian/b/b_2.0-1.dsc", b"bb")
        write(b + "/sources/sources.json", json.dumps({"sources": {
            "a 1.0-1": {"status": "complete", "verified": True, "files": [{"name": "a_1.0-1.dsc", "path": "debian/a/a_1.0-1.dsc", "size": 1}]},
            "b 2.0-1": {"status": "complete", "verified": not weaker, "files": [{"name": "b_2.0-1.dsc", "path": "debian/b/b_2.0-1.dsc", "size": 2}]}}}))
        for p in ("a", "libb1"):
            write(b + "/notices/copyright/" + p, "terms of " + p)
        write(b + "/notices/firmware/LICENCE.broadcom", "Broadcom's terms")
        write(b + "/build-sources/smartspot-x-source.tar", b"tar")
        write(b + "/build-sources/RECIPE.txt", "how")
        write(b + "/sbom.spdx.json", json.dumps(compliance.sbom(b, "x")))
        compliance.sums(b)
        return b

    def fails(self, b, words, **kw):
        lines, ok = compliance.check(b, **kw)
        self.assertFalse(ok, "\n".join(lines))
        self.assertTrue(any(l.startswith("FAIL") and words in l for l in lines), "\n".join(lines))

    def test_a_whole_bundle(self):
        lines, ok = compliance.check(self.make())
        self.assertTrue(ok, "\n".join(lines))

    def test_a_file_changed_after_the_sums(self):
        b = self.make()
        write(b + "/notices/copyright/a", "other terms")
        self.fails(b, "SHA256SUMS does not list every file")

    def test_a_file_no_sum_lists(self):
        b = self.make()
        write(b + "/extra", "x")
        self.fails(b, "SHA256SUMS does not list every file")

    def test_a_package_without_its_copyright(self):
        b = self.make()
        os.remove(b + "/notices/copyright/libb1")
        compliance.sums(b)
        self.fails(b, "no copyright file for: libb1")

    def test_without_the_firmwares_licence(self):
        b = self.make()
        os.remove(b + "/notices/firmware/LICENCE.broadcom")
        compliance.sums(b)
        self.fails(b, "LICENCE.broadcom")

    def test_a_source_that_is_missing(self):
        b = self.make()
        with open(b + "/sources/sources.json", encoding="utf-8") as f:
            s = json.load(f)
        s["sources"]["b 2.0-1"] = {"status": "missing", "errors": ["nowhere"]}
        write(b + "/sources/sources.json", json.dumps(s))
        compliance.sums(b)
        self.fails(b, "1 source packages are missing: b 2.0-1")

    def test_a_source_file_that_is_not_there(self):
        b = self.make()
        os.remove(b + "/sources/debian/a/a_1.0-1.dsc")
        compliance.sums(b)
        self.fails(b, "source files missing")

    def test_a_source_not_checked_against_a_signed_index(self):
        b = self.make(weaker=True)
        self.fails(b, "not checked against a signed index: b 2.0-1")
        lines, ok = compliance.check(b, allow_weaker=True)
        self.assertTrue(ok, "\n".join(lines))
        self.assertTrue(any(l.startswith("note") and "b 2.0-1" in l for l in lines), "said, not hidden")

    def test_an_image_that_does_not_hold_what_the_build_said(self):
        b = self.make()
        with open(b + "/inventory-of-the-image.json", encoding="utf-8") as f:
            inv = json.load(f)
        inv["packages"].append(package("c", "1"))
        write(b + "/inventory-of-the-image.json", json.dumps(inv))
        compliance.sums(b)
        self.fails(b, "the image and the build's inventory differ")

    def test_a_program_from_nowhere(self):
        b = self.make()
        with open(b + "/inventory.json", encoding="utf-8") as f:
            inv = json.load(f)
        inv["not_from_packages"]["unknown_programs"] = ["/usr/local/bin/stray"]
        write(b + "/inventory.json", json.dumps(inv))
        compliance.sums(b)
        self.fails(b, "programs from neither a package nor a part built here: /usr/local/bin/stray")

    def test_an_ambe_image_without_the_codecs_source_and_notices(self):
        b = self.make(manifest="name: x\nvocoder plugin: " + "f" * 64 + "  /usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so\n")
        self.fails(b, "lacks the codec source of the vocoder plugin")
        self.fails(b, "notices/parts/vocoder is not there")

    def test_wm8960_modules_without_the_drivers_source(self):
        b = self.make(manifest="name: x\nvocoder plugin: none\nwm8960 modules: /lib/modules/6.18/updates/dkms/snd-soc-wm8960.ko.xz\n")
        self.fails(b, "lacks the WM8960 driver's source")

    def test_go_programs_without_their_modules(self):
        b = self.make()
        write(b + "/goinfo.json", json.dumps({"programs": [{"file": "/usr/sbin/tailscaled"}]}))
        write(b + "/gomods.json", json.dumps({"modules": {"golang.org/x/bad@v0.1.0": {"status": "missing"}, "x (main)": {"status": "main"}}}))
        compliance.sums(b)
        self.fails(b, "Go modules without source or licence file: golang.org/x/bad@v0.1.0")

    def test_the_sbom_names_every_package_with_its_purl(self):
        doc = compliance.sbom(self.make(), "x")
        refs = [r["referenceLocator"] for p in doc["packages"] for r in p.get("externalRefs", [])]
        self.assertIn("pkg:deb/debian/libb1@2.0-1%2Bb1?arch=arm64", refs)
        self.assertEqual(doc["spdxVersion"], "SPDX-2.3")

    def test_volumes(self):
        b = tmpdir(self) + "/v.bundle"
        for n in ("a", "b", "c"):
            write(b + "/" + n, os.urandom(600 << 10))
        compliance.sums(b)
        out = tmpdir(self)
        vols = compliance.pack(b, out, volume_mb=1)
        self.assertEqual([os.path.basename(v) for v in vols], ["v.bundle.part%02d-of-03.tar" % i for i in (1, 2, 3)])
        seen = []
        for v in vols:
            with tarfile.open(v) as t:
                seen += t.getnames()
        self.assertEqual(sorted(seen), ["v.bundle/SHA256SUMS", "v.bundle/a", "v.bundle/b", "v.bundle/c"])
        with open(os.path.join(out, "v.bundle.SHA256SUMS"), encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 3)
        write(b + "/big", os.urandom(2 << 20))
        with self.assertRaises(SystemExit):
            compliance.pack(b, tmpdir(self), volume_mb=1)


class Eligible(unittest.TestCase):
    NAME = "smartspot-1.1.0-pi4-ti-ambe"
    MANIFEST = ("name:            %s\nbuild:           release 1.1.0 (image/release/VERSION; the commit of the tag v1.1.0)\n"
                "target:          pi4-ti (board pi4, codec ti, sound card audiosensepi, overlay smartspot-ti-aic3204 under [pi4])\n"
                "speech:          pico2wave (libttspico-utils, Debian non-free) with its en-US data; [audio] tts_cmd empty, so\n"
                "vocoder:         software plugin (AMBE+2, AMBE), built in the image from source fetched from its repositories by commit:\n"
                % NAME)
    # as image/verify (and payload.py in it) writes it: the first line, the last two of a real run
    VERIFY = ("image: %s.img.xz\n\nok    a check\n\n21 checks, 0 failed (profile: public, target: pi4-ti, vocoder: the plugin, voice: pico)\n\n"
              "verify: everything holds\n" % NAME)
    GATES = "# gate state for applies what\nsource-cleared  cleared:2027-01-01:abc123  artifact  all  the source\n" \
            "vocoder  open  artifact  ambe  the vocoder\nhardware-pi4-ti  open  release  pi4-ti  on its board\n"

    def judge(self, stage="artifact", manifest=MANIFEST, verify=VERIFY, bundle=None, gates=GATES):
        return eligible.judge(stage, manifest, verify, bundle, eligible.read_gates(gates), "1.1.0")

    def test_nothing_is_eligible_with_a_gate_open(self):
        r = self.judge()
        self.assertFalse(all(ok for ok, _ in r))
        said = {line: ok for ok, line in r}
        self.assertIn(False, [ok for line, ok in said.items() if line.startswith("gate vocoder")])
        self.assertTrue([ok for line, ok in said.items() if line.startswith("gate source-cleared")][0])
        self.assertFalse(any(line.startswith("gate hardware") for line in said), "a release gate is not asked of an artifact")
        self.assertTrue(any(line.startswith("gate hardware") for _, line in self.judge(stage="release")))

    def test_without_a_bundle_or_with_one_that_is_not_whole(self):
        self.assertIn((False, "no bundle"), self.judge())
        b = tmpdir(self)
        write(b + "/x.manifest.txt", self.MANIFEST)
        r = self.judge(bundle=b)
        self.assertFalse([ok for ok, line in r if line.startswith("the bundle is complete")][0])
        self.assertTrue([ok for ok, line in r if line == "the bundle is the one of this manifest"][0])

    def test_the_verify_log_of_another_image_or_target_does_not_count(self):
        def verified(v):
            return [ok for ok, line in self.judge(verify=v) if line.startswith("image/verify")][0]
        self.assertTrue(verified(self.VERIFY))
        self.assertFalse(verified(self.VERIFY.replace("image: " + self.NAME, "image: smartspot-1.1.0-pi5-ti-ambe")))
        self.assertFalse(verified(self.VERIFY.replace("target: pi4-ti", "target: legacy")))
        self.assertFalse(verified(self.VERIFY.replace("vocoder: the plugin", "vocoder: none")))
        self.assertFalse(verified(self.VERIFY.replace("0 failed", "1 failed")))
        self.assertFalse(verified(self.VERIFY.replace("profile: public", "profile: dev")))
        self.assertFalse(verified(self.VERIFY.replace("everything holds", "NOT as it should be (1)")))
        self.assertFalse(verified(""))

    def test_a_test_build_or_another_version_is_no_release(self):
        def named(m):
            return [ok for ok, line in self.judge(manifest=m) if line.startswith("a release build")][0]
        self.assertTrue(named(self.MANIFEST))
        self.assertFalse(named(self.MANIFEST.replace("release 1.1.0", "TEST build, not a release")))
        self.assertFalse(named(self.MANIFEST.replace(self.NAME, "smartspot-TEST-1.1.0-pi4-ti-ambe")))
        self.assertFalse(named(self.MANIFEST.replace("1.1.0", "1.0.1")))
        self.assertFalse(named(self.MANIFEST.replace("pi4-ti", "pi3-ti")) and
                         [ok for ok, line in self.judge(manifest=self.MANIFEST.replace("pi4-ti", "pi3-ti")) if line.startswith("made for")][0])

    def test_the_words_asked_of_verify_are_those_payload_writes(self):
        self.assertEqual(payload.scope("public", "pi4-ti", True), "(profile: public, target: pi4-ti, vocoder: the plugin)")
        self.assertEqual(payload.scope("public", "pi5-wm8960", False), "(profile: public, target: pi5-wm8960, vocoder: none)")
        name = "smartspot-1.1.0-pi5-wm8960-nocodec"
        m = self.MANIFEST.replace(self.NAME, name).replace("pi4-ti (board pi4, codec ti", "pi5-wm8960 (board pi5, codec wm8960")
        v = "image: %s.img.xz\n\n21 checks, 0 failed %s\n\nverify: everything holds\n" % (name, payload.scope("public", "pi5-wm8960", False, "pico"))
        self.assertTrue([ok for ok, line in self.judge(manifest=m, verify=v) if line.startswith("image/verify")][0])
        self.assertFalse([ok for ok, line in self.judge(manifest=m, verify=v.replace("vocoder: none", "vocoder: the plugin"))
                          if line.startswith("image/verify")][0], "a -nocodec image verified as one with the plugin")
        # an image of the release speaks with pico2wave (SMARTSPOT_PICO=1) and is verified as such. A TEST image with the Piper
        # voice (SMARTSPOT_VOICE=kristin), or one that speaks with nothing, ends in other words: never those of an image of the release
        self.assertEqual(payload.scope("public", "pi4-ti", True, "pico"), "(profile: public, target: pi4-ti, vocoder: the plugin, voice: pico)")
        self.assertIn("0 failed " + payload.scope("public", "pi4-ti", True, "pico"), self.VERIFY)
        self.assertTrue([ok for ok, line in self.judge() if line.startswith("image/verify")][0])
        for voice in ("kristin", "none"):
            other = self.VERIFY.replace("21 checks, 0 failed " + payload.scope("public", "pi4-ti", True, "pico"),
                                        "24 checks, 0 failed " + payload.scope("public", "pi4-ti", True, voice))
            self.assertNotEqual(other, self.VERIFY)
            self.assertFalse([ok for ok, line in self.judge(verify=other) if line.startswith("image/verify")][0],
                             "an image verified with --voice %s taken for one of the release" % voice)

    def test_no_release_image_without_pico2wave(self):
        """Every image of version 1.1.0 speaks with pico2wave (en-US): one whose manifest says anything else is never eligible."""
        def speaks(m):
            return [ok for ok, line in self.judge(manifest=m) if line.startswith("it speaks with pico2wave")][0]
        self.assertTrue(speaks(self.MANIFEST))
        line = [l for l in self.MANIFEST.splitlines() if l.startswith("speech:")][0]
        self.assertFalse(speaks(self.MANIFEST.replace(line, "speech:          pico2wave no, Piper never (no voice model)")))
        self.assertFalse(speaks(self.MANIFEST.replace(line, "speech:          Piper 2023.11.14-2 with the voice en_US-kristin-medium "
                                                            "(public domain, its model card), no pico2wave;")))
        self.assertFalse(speaks(self.MANIFEST.replace(line + "\n", "")))

    def test_no_release_image_without_the_plugin(self):
        """Version 1.1.0 is the five -ambe images: one without the plugin is never eligible, whatever else holds."""
        def plugin(m):
            return [ok for ok, line in self.judge(manifest=m) if line.startswith("the vocoder plugin is in it")][0]
        self.assertTrue(plugin(self.MANIFEST))
        nocodec = self.MANIFEST.replace(self.NAME, "smartspot-1.1.0-pi4-ti-nocodec")
        self.assertFalse(plugin(nocodec))
        self.assertFalse([ok for ok, line in self.judge(manifest=nocodec) if line.startswith("a release build")][0])
        self.assertFalse(plugin(self.MANIFEST.replace("software plugin (AMBE+2, AMBE), built in the image from source fetched from its "
                                                      "repositories by commit:", "none (no speech codec; the digital modes need a plugin or a DV stick)")))
        self.assertFalse(plugin("\n".join(l for l in self.MANIFEST.splitlines() if not l.startswith("vocoder:"))))

    def test_the_target_of_the_name_is_the_one_of_the_manifest(self):
        def made_for(m):
            return [ok for ok, line in self.judge(manifest=m) if line.startswith("made for")][0]
        self.assertTrue(made_for(self.MANIFEST))
        self.assertFalse(made_for(self.MANIFEST.replace("target:          pi4-ti", "target:          pi5-ti")))
        self.assertFalse(made_for(self.MANIFEST.replace("target:          pi4-ti", "target:          legacy")))
        self.assertFalse(made_for("\n".join(l for l in self.MANIFEST.splitlines() if not l.startswith("target:"))))

    def test_a_test_build_is_shown_what_it_would_be_asked_and_is_never_eligible(self):
        name = "smartspot-TEST-41fc4e0-x-pi4-ti-ambe"
        m = self.MANIFEST.replace(self.NAME, name).replace("release 1.1.0 (image/release/VERSION; the commit of the tag v1.1.0)",
                                                           "TEST build, not a release")
        cleared = "\n".join(l.replace(" open ", " cleared:2027-01-01:abc123 ") for l in self.GATES.splitlines()) + "\n"
        r = self.judge(stage="release", manifest=m, verify=self.VERIFY.replace(self.NAME, name), gates=cleared)
        said = {line.split(":")[0]: ok for ok, line in r}
        self.assertFalse(said["a release build of 1.1.0 named as one"])
        self.assertTrue(said["made for a target of image/targets.conf"])
        self.assertTrue([ok for ok, line in r if line.startswith("image/verify of this image, as profile: public, target: pi4-ti")][0])
        self.assertTrue(any(line.startswith("gate vocoder ") for _, line in r), "the -ambe gate is asked of an -ambe test build")
        self.assertTrue(any(line.startswith("gate hardware-pi4-ti ") for _, line in r))
        self.assertFalse(all(ok for ok, _ in r))

    def test_gates_conf_is_read_strictly(self):
        with self.assertRaises(ValueError):
            eligible.read_gates("a cleared artifact all what\n")
        with self.assertRaises(ValueError):
            eligible.read_gates("a open sometime all what\n")
        with open(os.path.join(RELEASE, "gates.conf"), encoding="utf-8") as f:
            gates = eligible.read_gates(f.read())
        self.assertTrue(gates)
        self.assertEqual(
            {g[0] for g in gates},
            {"source-cleared", "firmware-terms", "trademark", "source-hosting", "vocoder-distribution",
             "hardware-pi4-ti", "hardware-pi5-ti", "hardware-pi4-wm8960", "hardware-pi5-wm8960",
             "hardware-zero2w-wm8960", "release-decision"})
        for gate, state, when, applies, _what in gates:
            date = "2026-12-26" if gate in ("hardware-zero2w-wm8960", "release-decision") else "2026-12-25"
            self.assertEqual(state, "cleared:%s:image/release/DECISIONS.md" % date, gate)
            if gate.startswith("hardware-"):
                self.assertEqual((when, applies), ("release", gate.removeprefix("hardware-")))

    def test_the_command_says_no_and_exits_1(self):
        d = tmpdir(self)
        write(d + "/m", self.MANIFEST)
        write(d + "/v", self.VERIFY)
        out = io.StringIO()
        old = sys.stdout
        sys.stdout = out
        try:
            rc = eligible.main(["--for", "artifact", "--manifest", d + "/m", "--verify", d + "/v", "--bundle", d + "/none"])
        finally:
            sys.stdout = old
        self.assertEqual(rc, 1)
        self.assertIn("eligible for upload as an artifact: NO", out.getvalue())
        write(d + "/g", "")
        sys.stdout = io.StringIO()
        try:
            self.assertEqual(eligible.main(["--for", "release", "--manifest", d + "/m", "--verify", d + "/v", "--bundle", d, "--gates", d + "/g"]), 1)
        finally:
            sys.stdout = old


if __name__ == "__main__":
    unittest.main()
