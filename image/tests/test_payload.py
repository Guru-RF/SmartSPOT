#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The checks of image/verify (image/checks/payload.py), on directory trees made
here: one that is as an image should be, and then the same with one thing
wrong at a time. Every check has to pass on the good tree and to notice what
it is there for. Files only: nothing is started, nothing outside the
temporary directory is touched.
"""
import hashlib
import io
import os
import re
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "checks"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))
sys.path.insert(0, HERE)
import dtfix  # noqa: E402
import initramfs  # noqa: E402
import initrdfix  # noqa: E402
import payload  # noqa: E402
from smartspot_setup import factory, radio  # noqa: E402  (their words, to compare)

SRC = os.path.dirname(os.path.dirname(HERE))
DISK = "0b2f08c5"


def pin(key):
    """A value of image/pins.conf."""
    with open(os.path.join(os.path.dirname(HERE), "pins.conf"), encoding="utf-8") as f:
        return dict(line.strip().split("=", 1) for line in f if "=" in line and not line.startswith("#"))[key]
PASSWD = """root:x:0:0:root:/root:/bin/bash
daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin
pi:x:1000:1000::/home/pi:/usr/sbin/nologin
smartspot:x:999:990::/var/lib/smartspotd:/usr/sbin/nologin
sysop:x:1001:1001::/home/sysop:/bin/bash
smartspot-setup:x:998:989::/nonexistent:/usr/sbin/nologin
"""
GROUP = """root:x:0:
daemon:x:1:
sudo:x:27:sysop
audio:x:29:smartspot
dialout:x:20:smartspot
gpio:x:993:smartspot
pi:x:1000:
smartspot:x:990:
sysop:x:1001:
smartspot-setup:x:989:
"""
SHADOW = "root:*:20000:0:99999:7:::\ndaemon:*:20000:0:99999:7:::\npi:!:20000:0:99999:7:::\nsmartspot:!:20000::::::\nsysop:!:20000:0:99999:7:::\nsmartspot-setup:!:20000::::::\n"
CONF = """[node]
callsign = N0CALL     # yours
[audio]
tts_cmd =
[tx]
normalize = true      # every link at one level
normalize_max_gain_db = 15
limit_db = 0
[ctcss]
software = on         # the tones made and found here
map = on
announce = on
announce_tone = radio
[radio.main]
band = auto
freq_rx = 434.9250
freq_tx = 434.9250
[control]
enabled = on
bind = 127.0.0.1:9999
token =
web_root =
username = hotspot
password =
[brandmeister]
password =
user_db_url =
"""
PRESET = """disable ssh.service
disable ssh.socket
disable userconfig.service
disable tailscaled.service
enable smartspot-setup.service
enable smartspot-provision.service
enable smartspot-hostkeys.service
enable smartspot-hostname.service
enable smartspot-update-recover.service
enable smartspotd.service
enable smartspot-hdmi.service
enable smartspot-hdmi-access.socket
enable wm8960-soundcard.service
"""
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMadeUpForTheTestsOnlyNotAKeyOfAnybody000000000 test@example"
ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 + b"\x03\x00\xb7\x00" + b"\x00" * 44
# What stands for the vocoder plugin of a private bench image: made up, no codec in it.
PLUGIN_BYTES = ELF + b"origin " + payload.PLUGIN_PIN + b" + pffft-neo fd97fd63 (files match the reviewed revisions), TETRA not built\0"
PLUGIN_SUM = hashlib.sha256(PLUGIN_BYTES).hexdigest()
VOC_DOCS = ("PRIVATE-BENCH.md",) + payload.VOCODER_LICENCES             # next to the plugin of the private bench image
AMBE_DOCS = ("VOCODER-NOTICE.md",) + payload.VOCODER_LICENCES           # next to the plugin of an image that asked for it
# The sound overlays: shaped as the real ones (dtfix.py), and pinned as such for the tests.
TI_DTBO, WM_DTBO = dtfix.ti_overlay(), dtfix.wm_overlay()
OVERLAY_PINS = {"PIN_TI_AIC3204_DTBO_SHA256": hashlib.sha256(TI_DTBO).hexdigest(),
                "PIN_WM8960_DTBO_SHA256": hashlib.sha256(WM_DTBO).hexdigest()}
# Tailscale's repository key as a file: a stand-in, pinned as such for the tests (the real one is fetched by build.sh)
TAILSCALE_KEY = b"\x99\x01\x0dTailscale's repository key (a stand-in)"
TAILSCALE_STANZA = "Package: tailscale\nStatus: install ok installed\nArchitecture: arm64\nVersion: %s\n\n" % pin("PIN_TAILSCALE_VERSION")


def other_packages(bluez=None, libbluetooth3=None):
    """The packages beside Tailscale that the checks ask for: iptables and iproute2 (Tailscale needs them), and every
    package of the source bluez at PIN_BLUEZ_VERSION (or at the versions given)."""
    want = pin("PIN_BLUEZ_VERSION")
    return ("Package: iptables\nStatus: install ok installed\nArchitecture: arm64\nVersion: 1.8.11-2\n\n"
            "Package: iproute2\nStatus: install ok installed\nArchitecture: arm64\nVersion: 6.15.0-1\n\n"
            "Package: bluez\nStatus: install ok installed\nArchitecture: arm64\nVersion: %s\n\n"
            "Package: libbluetooth3\nStatus: install ok installed\nArchitecture: arm64\nSource: bluez\nVersion: %s\n\n"
            % (bluez or want, libbluetooth3 or want)) + PLYMOUTH_STANZAS


# The voice of a TEST image that asked for it (SMARTSPOT_VOICE=kristin): stand-ins for Piper's files and for the voice, pinned as
# such for the tests. The real pins (pins.conf) and the real list of Piper's files are looked at by themselves (Pi4TiAmbeKristin).
PIPER_STANDIN = {"opt/piper/piper": (ELF + b"piper (a stand-in)", 0o755), "opt/piper/piper_phonemize": (ELF + b"phonemize", 0o755),
                 "opt/piper/libonnxruntime.so.1.14.1": (b"onnxruntime (a stand-in)", 0o644),
                 "opt/piper/espeak-ng-data/en_dict": (b"dictionary (a stand-in)", 0o644)}
PIPER_LINKS = {"opt/piper/libonnxruntime.so": "libonnxruntime.so.1.14.1"}
VOICE_STANDIN = {"opt/piper/voice.onnx": b"en_US-kristin-medium (a stand-in)", "opt/piper/voice.onnx.json": b'{"dataset": "kristin"}\n',
                 "usr/share/doc/smartspot/voice/MODEL_CARD": b"# Model card for kristin (medium)\n"}
VOICE_TEST_PINS = {key: hashlib.sha256(VOICE_STANDIN[path]).hexdigest() for path, key in payload.VOICE_PINS}
PIPER_TEST_FILES = dict({p: ("file", hashlib.sha256(d).hexdigest()) for p, (d, _) in PIPER_STANDIN.items()},
                        **{p: ("link", t) for p, t in PIPER_LINKS.items()})
# pico2wave in an image built with it (SMARTSPOT_PICO=1: every image of a release, or a TEST image that asked for it): its packages as Debian trixie has them (non-free, source svox),
# stand-ins for what the checks look at, the data of the other languages beside en-US as in libttspico-data, and the daemon
# with its own command for an empty [audio] tts_cmd (src/announce.c).
PICO_STANZAS = "".join("Package: %s\nStatus: install ok installed\nArchitecture: %s\nSource: svox\nVersion: 1.0+git20130326-14.1\n\n"
                       % n for n in (("libttspico-utils", "arm64"), ("libttspico0t64", "arm64"), ("libttspico-data", "all")))
PICO_STANDIN = dict({"usr/bin/pico2wave": (ELF + b"pico2wave (a stand-in)", 0o755)},
                    **{"usr/share/pico/lang/%s_%s.bin" % (lang, part): (b"%s %s (a stand-in)" % (lang.encode(), part.encode()), 0o644)
                       for lang, part in (("en-US", "ta"), ("en-US", "lh0_sg"), ("en-GB", "ta"), ("en-GB", "kh0_sg"))})
DAEMON_PICO = ELF + b"smartspotd (a stand-in)\0" + b"pico2wave -l en-US -w {wav} {text}\0"


PLYMOUTH_STANZAS = "".join("Package: %s\nStatus: install ok installed\nArchitecture: arm64\n%sVersion: %s\n\n" % (n, more, pin("PIN_PLYMOUTH_VERSION"))
                           for n, more in (("plymouth", ""), ("libplymouth5", "Source: plymouth\n")))
KERNELS = {"6.18.65+rpt-rpi-v8": "initramfs8", "6.18.65+rpt-rpi-2712": "initramfs_2712"}
VC4 = "kernel/drivers/gpu/drm/vc4/vc4.ko.xz"
CEC, BRCMSTB = "kernel/drivers/media/cec/core/cec.ko.xz", "kernel/drivers/i2c/busses/i2c-brcmstb.ko.xz"
SPLASH = " quiet splash plymouth.ignore-serial-consoles logo.nologo"


LAN_UNIT = ("[Unit]\nBindsTo=smartspot-setup.service\nConditionPathExists=/run/smartspot-setup/lan.conf\n[Service]\n"
            "User=smartspot-setup\nExecStart=/usr/local/lib/smartspot-setup/bin/smartspot-portal --lan\n"
            "CapabilityBoundingSet=CAP_NET_BIND_SERVICE\nNoNewPrivileges=yes\n")


class FakeTree(payload.Tree):
    """Somebody who is not root cannot make root's files: who owns what is said here."""

    def __init__(self, root, fw):
        super().__init__(root, fw)
        self.owners, self.caps = {}, {}

    def owner(self, path):
        st = os.lstat(self.p(path))
        uid, gid = self.owners.get(path.lstrip("/"), (0, 0))
        return uid, gid, stat.S_IMODE(st.st_mode)

    def capability(self, full):
        return self.caps.get(full[len(self.root) + 1:])

    def walk(self):
        for path, full, st in super().walk():
            uid, gid = self.owners.get(path, (0, 0))
            yield path, full, os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, gid, st.st_size, 0, 0, 0))


class Image(unittest.TestCase):
    profile = "public"
    target = "legacy"           # image/targets.conf, or the WM8960 for every board
    vocoder = "none"            # or mbelib-neo: the plugin, asked for (SMARTSPOT_VOCODER)
    voice = "none"              # or kristin: Piper and en_US-kristin-medium (SMARTSPOT_VOICE); or pico: pico2wave (SMARTSPOT_PICO=1)

    def setUp(self):
        pins = payload.PINS
        payload.PINS = dict(pins, **OVERLAY_PINS, PIN_TAILSCALE_KEY_SHA256=hashlib.sha256(TAILSCALE_KEY).hexdigest())
        self.addCleanup(setattr, payload, "PINS", pins)
        self.row = payload.TARGETS.get(self.target)
        self.codec = self.row["codec"] if self.row else "wm8960"
        self.dir = tempfile.mkdtemp(prefix="smartspot-payload-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root, self.fw = self.dir + "/root", self.dir + "/fw"
        os.makedirs(self.root)
        os.makedirs(self.fw)
        self.tree = FakeTree(self.root, self.fw)
        self.good()

    # ---- making the tree -----------------------------------------------------------------------

    def put(self, path, text="", mode=0o644, fw=False):
        full = os.path.join(self.fw if fw else self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if os.path.lexists(full):
            os.remove(full)
        with open(full, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
        os.chmod(full, mode)

    def link(self, path, target):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if os.path.lexists(full):
            os.remove(full)
        os.symlink(target, full)

    def rm(self, path, fw=False):
        full = os.path.join(self.fw if fw else self.root, path)
        shutil.rmtree(full) if os.path.isdir(full) and not os.path.islink(full) else os.remove(full)

    def enable(self, unit):
        self.link("etc/systemd/system/multi-user.target.wants/" + unit, "/etc/systemd/system/" + unit)

    def speak(self, command, mode="voice"):
        """[audio] of smartspotd.conf as customize.sh leaves it: tts_cmd and announce_mode (None: not there)."""
        conf = re.sub(r"(?m)^(announce_mode|tts_cmd) .*\n", "", self.tree.read("etc/smartspotd/smartspotd.conf"))
        conf = conf.replace("[audio]\n", "[audio]\n" + ("" if mode is None else "announce_mode  = %s   # voice = spoken\n" % mode)
                            + ("" if command is None else "tts_cmd        = %s\n" % command), 1)
        self.put("etc/smartspotd/smartspotd.conf", conf, 0o660)

    def good(self):
        p = self.put
        p("etc/passwd", PASSWD)
        p("etc/group", GROUP)
        p("etc/shadow", SHADOW, 0o640)
        p("etc/sudoers", "Defaults env_reset\nroot ALL=(ALL:ALL) ALL\n%sudo ALL=(ALL:ALL) ALL\n@includedir /etc/sudoers.d\n", 0o440)
        p("etc/sudoers.d/010-smartspot-sysop", "sysop ALL=(ALL) NOPASSWD: ALL\n", 0o440)
        p("etc/ssh/sshd_config", "Include /etc/ssh/sshd_config.d/*.conf\nUsePAM yes\n")
        p("etc/ssh/sshd_config.d/10-smartspot.conf", "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n")
        p("usr/sbin/tailscaled", ELF, 0o755)
        p("usr/bin/tailscale", ELF, 0o755)
        p("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages())
        os.makedirs(self.root + "/var/lib/tailscale")
        p("etc/apt/sources.list.d/tailscale.list", "# Tailscale packages for debian trixie\n"
          "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian trixie main\n")
        p(payload.TAILSCALE_KEY, TAILSCALE_KEY)
        os.makedirs(self.root + "/etc/NetworkManager/system-connections")
        p("etc/NetworkManager/NetworkManager.conf", "[main]\nplugins=keyfile\n")
        p("etc/smartspot-setup/setup.conf", "# setup_ap = yes\n")
        p("etc/smartspot-setup/system.conf", "SSH_USER=sysop\n")
        p("etc/smartspot-setup/profile", self.profile + "\n")
        p("etc/machine-id", "uninitialized\n")
        p("etc/hostname", "smartspot\n")
        p("etc/hosts", "127.0.0.1\tlocalhost\n127.0.1.1\tsmartspot\n")
        # every card a name of its own at its first start (unitname.py): the note, and the unit that reads it, early
        p(payload.PENDING, "This unit makes a name of its own at its first start (smartspot-hostname.service).\n")
        if self.codec == "ti":
            p(payload.LEVELS_NEW, "note\n")
        # a card that nobody has set up: Shut down… on its first page asks for no setup code (factory.py)
        p(payload.FACTORY, payload.FACTORY_TEXT)
        with open(os.path.join(SRC, "image/systemd", payload.NAME_UNIT), "rb") as f:
            p("etc/systemd/system/" + payload.NAME_UNIT, f.read())
        self.link("etc/systemd/system/sysinit.target.wants/" + payload.NAME_UNIT, "/etc/systemd/system/" + payload.NAME_UNIT)
        p("etc/resolv.conf", "nameserver 8.8.8.8\n")
        p("etc/issue", "SmartSPOT\n" + ("*** DEVELOPER IMAGE ***\n" if self.profile == "dev" else "")
          + ("PRIVATE BENCH IMAGE (test): not for handing out\n" if self.profile == "bench" else ""))
        # every image carries the source tree, and with it the adapter (no codec in it)
        for path in payload.ADAPTER_SOURCE:
            with open(os.path.join(SRC, path[len("opt/smartspot/"):]), "rb") as f:
                p(path, f.read())
        if self.profile == "bench" or self.vocoder == "mbelib-neo":
            p(payload.PLUGIN, PLUGIN_BYTES)
            for n in (VOC_DOCS if self.profile == "bench" else AMBE_DOCS):
                if n == "VOCODER-NOTICE.md":
                    with open(os.path.join(SRC, "image", n), "rb") as f:
                        p("usr/share/doc/smartspot/" + n, f.read())
                else:
                    p("usr/share/doc/smartspot/" + n, "text\n")
        for d in ("var/lib/apt/lists", "var/cache/apt/archives", "tmp", "var/tmp", "var/log"):
            os.makedirs(self.root + "/" + d)
        p("var/log/dpkg.log", "")
        for u in ("smartspot-setup.service", "smartspot-setup-dns.service", "smartspot-provision.service",
                  "smartspot-hostkeys.service", "smartspot-update-recover.service", "smartspotd.service"):
            p("etc/systemd/system/" + u, "[Service]\nExecStart=/bin/true\n")
        self.link("etc/systemd/system/smartspotd.service.wants/smartspot-update-recover.service", "/etc/systemd/system/smartspot-update-recover.service")
        p("etc/systemd/system/smartspot-setup-portal.service", "[Service]\nUser=smartspot-setup\nNoNewPrivileges=yes\n")
        p("etc/systemd/system/smartspot-setup-lan.service", LAN_UNIT)
        for u in payload.ENABLED_PUBLIC:
            if u != "wm8960-soundcard.service":
                self.enable(u)
        self.link("etc/systemd/system/userconfig.service", "/dev/null")
        preset = PRESET.replace("disable ssh.service", "enable ssh.service") if self.profile == "dev" else PRESET
        if self.codec == "ti":
            preset = preset.replace("enable wm8960-soundcard.service\n", "") + "enable smartspot-ti-audio.service\n"
        p("etc/systemd/system-preset/00-smartspot.preset", preset)
        p("etc/systemd/system/smartspotd.service.d/10-image.conf",
          "[Service]\nExecCondition=/usr/local/lib/smartspot-setup/bin/smartspot-ready\n")
        with open(os.path.join(SRC, "image/systemd/smartspotd.service.d/15-links.conf"), "rb") as f:
            p("etc/systemd/system/smartspotd.service.d/15-links.conf", f.read())
        conf = CONF.replace("\nfreq_", "\n#freq_") if self.codec == "ti" else CONF
        p("etc/smartspotd/smartspotd.conf", conf if self.row is None else conf.replace(
            "[audio]\n", "[audio]\nalsa_device   = plughw:CARD=%s   # this image's sound card, by its ALSA id (image/targets.conf)\n"
            % self.row["card"]), 0o660)
        os.chmod(self.root + "/etc/smartspotd", 0o770)
        self.tree.owners["etc/smartspotd"] = self.tree.owners["etc/smartspotd/smartspotd.conf"] = (0, 990)
        p("usr/local/sbin/smartspotd", ELF, 0o755)
        p("usr/local/sbin/ah-test", ELF, 0o755)
        lib = "usr/local/lib/smartspot-setup/"
        for kind, mode in (("bin", 0o755), ("smartspot_setup", 0o644)):
            for n in sorted(os.listdir(os.path.join(SRC, "image/setup", kind))):
                if kind == "bin" or n.endswith(".py"):
                    with open(os.path.join(SRC, "image/setup", kind, n), "rb") as f:
                        p(lib + kind + "/" + n, f.read(), mode)
        self.link("usr/local/sbin/smartspot-helper", "/" + lib + "bin/smartspot-helper")
        for n in ("README.md", "PROVENANCE.md", "IMAGE-NOTICE.md", "packages.txt", "LICENSES/GPL-3.0.txt", "LICENSES/TailChaser-AUTHORS"):
            p("usr/share/doc/smartspot/" + n, "text\n")
        for k in ("6.18.65+rpt-rpi-v8", "6.18.65+rpt-rpi-2712"):
            os.makedirs(self.root + "/lib/modules/" + k + "/kernel")
            for m in payload.TI_MODULES:            # the kernel's own drivers: in every kernel of the base image
                p("lib/modules/%s/kernel/sound/soc/codecs/%s.xz" % (k, m), "m")
            if self.codec == "wm8960":
                p("lib/modules/%s/updates/dkms/snd-soc-wm8960.ko.xz" % k, "m")
                p("lib/modules/%s/updates/dkms/snd-soc-wm8960-soundcard.ko.xz" % k, "m")
        self.sound_card()
        self.screen()
        p("etc/fstab", "proc /proc proc defaults 0 0\nPARTUUID=%s-01  /boot/firmware  vfat    defaults,umask=0077          0       2\n"
          "PARTUUID=%s-02  /               ext4    defaults,noatime  0       1\n" % (DISK, DISK))
        p("cmdline.txt", "console=tty1 root=PARTUUID=%s-02 rootfstype=ext4 fsck.repair=yes rootwait resize vc4.force_hotplug=1%s\n" % (DISK, SPLASH), fw=True)
        p("config.txt", self.config_txt(), fw=True)
        p("overlays/wm8960-soundcard.dtbo", WM_DTBO, fw=True)
        for name, data in dtfix.BOARDS.items():
            p(name + ".dtb", data, fw=True)
        p("user-data", "#cloud-config\n# nothing\n", fw=True)
        p("network-config", "# nothing\n", fw=True)
        p("smartspot-setup.example.txt", "# wifi_ssid = My network\n", fw=True)
        p("LICENCE.broadcom", "licence\n", fw=True)
        if self.profile == "dev":
            p("home/sysop/.ssh/authorized_keys", KEY + "\n", 0o600)
            self.tree.owners["home/sysop/.ssh/authorized_keys"] = (1001, 1001)
            self.enable("ssh.service")

    BASE_CONFIG = "dtparam=audio=off\narm_64bit=1\nauto_initramfs=1\ndtoverlay=vc4-kms-v3d,noaudio\n[all]\nenable_uart=1\ndtparam=i2c_arm=on\ndtparam=i2s=on\n"

    def config_txt(self):
        """config.txt as customize.sh leaves it: the WM8960 for every board, or the image's overlay under its board's filter."""
        if self.row is None:
            return self.BASE_CONFIG + "dtoverlay=wm8960-soundcard\n"
        filters = "[%s]\n" % self.row["board"]
        if self.row["board"] == "pi02":
            filters += "[board-type=0x12]\n"
        return self.BASE_CONFIG + filters + "dtoverlay=%s\n[all]\n" % self.row["overlay"]

    def screen(self):
        """What a screen at the unit needs: the console's units switched on, Plymouth with the theme, and the two initramfses."""
        for unit, wants in payload.SCREEN_UNITS.items():
            with open(os.path.join(SRC, "image/systemd", unit), "rb") as f:
                self.put("etc/systemd/system/" + unit, f.read())
            if wants:
                self.link("etc/systemd/system/%s/%s" % (wants, unit), "/etc/systemd/system/" + unit)
        self.link("etc/systemd/system/getty.target.wants/getty@tty1.service", "/usr/lib/systemd/system/getty@.service")
        for n in payload.THEME_FILES:
            with open(os.path.join(SRC, "image/plymouth/smartspot", n), "rb") as f:
                self.put(payload.THEME + "/" + n, f.read())
        self.put("etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=smartspot\n")
        with open(os.path.join(SRC, "image/plymouth/smartspot-kms"), "rb") as f:
            self.put(payload.KMS_HOOK, f.read(), 0o755)
        for k in KERNELS:
            self.put("lib/modules/%s/modules.dep" % k, "%s: %s\n%s:\n%s:\n" % (VC4, CEC, CEC, BRCMSTB))
            self.initrd(k)

    def initrd(self, kernel, drop=(), put=None, boot=None, **kw):
        """The initramfs of a kernel, on the boot partition and in /boot: without drop, with put."""
        at = "usr/lib/modules/%s/" % kernel
        modules = {at + m: b"module" for m in (VC4, CEC, BRCMSTB)}
        rest = dict({n: b"stock" for n in payload.INITRAMFS_STOCK}, **{
            "conf/initramfs.conf": b"# made for every board\nMODULES=most\nCOMPRESS=zstd\n",
            at + "modules.alias": b"alias of:N*T*Cbrcm,bcm2711-vc5 vc4\n",
            "usr/sbin/plymouthd": ELF, "usr/bin/plymouth": ELF, "scripts/init-premount/plymouth": b"#!/bin/sh\n",
            "scripts/init-bottom/plymouth": b"#!/bin/sh\n", payload.PLYMOUTH_LIB + "script.so": ELF, payload.PLYMOUTH_LIB + "renderers/drm.so": ELF})
        for n in [payload.THEME + "/" + x for x in payload.THEME_FILES] + ["etc/plymouth/plymouthd.conf"]:
            with open(self.root + "/" + n, "rb") as f:
                rest[n] = f.read()
        rest.update(put or {})
        for d in (modules, rest):
            for n in [n for n in d if n in drop or n[len(at):] in drop]:
                del d[n]
        data = initrdfix.make(modules, rest, **kw)
        self.put(KERNELS[kernel], data, fw=True)
        self.put("boot/initrd.img-" + kernel, data if boot is None else boot)

    def sound_card(self):
        """The sound card's driver and set-up: the WM8960 driver (DKMS), or the TI's set-up; for a target, the gate."""
        p = self.put
        if self.codec == "wm8960":
            for n in ("wm8960.c", "wm8960-soundcard.c", "dkms.conf", "wm8960-soundcard.dts", "LICENSE"):
                p("usr/src/wm8960-soundcard-1.0/" + n, "source\n")
            p("etc/modules", "i2c-dev\nsnd-soc-wm8960\nsnd-soc-wm8960-soundcard\n")
            p("usr/bin/wm8960-soundcard", "#!/bin/bash\n", 0o755)
            p("lib/systemd/system/wm8960-soundcard.service", "[Service]\nExecStart=/usr/bin/wm8960-soundcard\n")
            self.link("etc/systemd/system/sysinit.target.wants/wm8960-soundcard.service", "/lib/systemd/system/wm8960-soundcard.service")
        else:
            p("etc/modules", "i2c-dev\n")
            p("overlays/%s.dtbo" % self.row["overlay"], TI_DTBO, fw=True)
            for n, mode in (("ti-audio", 0o755), ("ti-level.py", 0o644)):
                with open(os.path.join(SRC, "image/audio", n), "rb") as f:
                    p(payload.TI_LIB + "/" + n, f.read(), mode)
            with open(os.path.join(SRC, "image/systemd", payload.TI_UNIT), "rb") as f:
                p("etc/systemd/system/" + payload.TI_UNIT, f.read())
            self.enable(payload.TI_UNIT)
        if self.row is None:
            return
        r = self.row
        p(payload.HARDWARE, "".join("%s=%s\n" % kv for kv in (("target", self.target), ("board", r["board"]), ("codec", r["codec"]),
                                                               ("card", r["card"]), ("overlay", r["overlay"]), ("kernel", r["kernel"]),
                                                               ("compatible", "|".join(r["compatible"])))))
        for n in ("20-audio.conf", "25-ti-audio.conf" if self.codec == "ti" else "25-wm8960.conf"):
            with open(os.path.join(SRC, "image/systemd/smartspotd.service.d", n), "rb") as f:
                p(payload.DROPIN + n, f.read())
        p("etc/issue", self.tree.read("etc/issue") + "This image (%s) is for one board and one sound card.\n" % self.target)

    # ---- asking -------------------------------------------------------------------------------------

    def checks(self, **kw):
        kw.setdefault("profile", self.profile)
        kw.setdefault("source", SRC)
        kw.setdefault("target", self.target)
        kw.setdefault("vocoder", self.vocoder)
        kw.setdefault("voice", self.voice)
        return payload.Checks(self.tree, diskid=DISK, **kw)

    def fails(self, check, word="", **kw):
        """Exactly this check fails (and says the word); every other one still holds."""
        c = self.checks(**kw)
        found = {n: getattr(c, "check_" + n)() for n in c.names()}
        wrong = sorted(n for n, bad in found.items() if bad)
        self.assertEqual(wrong, [check], found)
        self.assertIn(word, "\n".join(found[check]))


class Screen(Image):
    """The screen at the unit. The images a1 had every program of it, and nothing that started one: each of these says so by itself."""

    def test_an_image_with_the_programs_and_nothing_that_starts_them(self):
        """What the four images of ed841c6-r100ambe-a1 were."""
        for unit, wants in payload.SCREEN_UNITS.items():
            self.rm("etc/systemd/system/" + unit)
            if wants:
                self.rm("etc/systemd/system/%s/%s" % (wants, unit))
        self.rm("etc/systemd/system/getty.target.wants")
        self.put("var/lib/dpkg/status", self.tree.read("var/lib/dpkg/status").replace(PLYMOUTH_STANZAS, ""))
        self.rm("usr/share/plymouth")
        self.rm("etc/plymouth")
        self.put("cmdline.txt", self.tree.read("cmdline.txt", firmware=True).replace(SPLASH, ""), fw=True)
        for k in KERNELS:
            data = initrdfix.make({}, {n: b"stock" for n in payload.INITRAMFS_STOCK + ("conf/initramfs.conf",)})
            self.put(KERNELS[k], data, fw=True)
            self.put("boot/initrd.img-" + k, data)
        self.fails("screen")
        said = "\n".join(self.checks().check_screen())
        for w in ("smartspot-hdmi.service is not there", "smartspot-hdmi.service is not enabled", "smartspot-hdmi-access.socket is not enabled",
                  "getty@tty1.service is not enabled", "plymouth is not installed", "'quiet' nowhere", "'splash' nowhere",
                  "initramfs8: has no Plymouth", "initramfs_2712: has no Plymouth"):
            self.assertIn(w, said)

    def test_a_unit_not_there_not_enabled_changed_or_not_in_the_preset(self):
        for unit, wants in payload.SCREEN_UNITS.items():
            with self.subTest(unit):
                path = "etc/systemd/system/" + unit
                text = self.tree.read(path)
                self.put(path, text.replace("DevicePolicy=closed", "DevicePolicy=auto").replace("SocketMode=0600", "SocketMode=0666"))
                self.fails("screen", "is not the one of this source tree")
                self.put(path, text)
                self.put(path + ".d/x.conf", "[Service]\nUser=root\n")
                self.fails("screen", ".d changes it")
                self.rm(path + ".d")
                if wants:
                    at = "etc/systemd/system/%s/%s" % (wants, unit)
                    self.rm(at)
                    self.fails("screen", unit + " is not enabled")
                    self.link(at, "/" + path)
                self.assertEqual(self.checks().check_screen(), [])
        preset = "etc/systemd/system-preset/00-smartspot.preset"
        self.put(preset, self.tree.read(preset).replace("enable smartspot-hdmi.service\n", ""))
        self.fails("screen", "the preset lacks 'enable smartspot-hdmi.service'")

    def test_the_login_prompt_that_is_the_way_back(self):
        self.link("etc/systemd/system/getty@tty1.service", "/dev/null")
        self.fails("screen", "getty@tty1.service is not enabled")

    def test_plymouth_the_pinned_version_with_the_theme_chosen(self):
        status = self.tree.read("var/lib/dpkg/status")
        self.put("var/lib/dpkg/status", status.replace("Source: plymouth\nVersion: " + pin("PIN_PLYMOUTH_VERSION"), "Source: plymouth\nVersion: 24.004.60-6"))
        self.fails("screen", "libplymouth5 24.004.60-6 is not the pinned Plymouth")
        self.put("var/lib/dpkg/status", status)
        self.put(payload.KMS_HOOK, "#!/bin/sh\n", 0o755)
        self.fails("screen", payload.KMS_HOOK)

    def test_another_theme(self):
        self.put("etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=text\n")
        self.fails("screen", "does not choose the theme")

    def test_the_words_each_once_and_none_against_them(self):
        line = self.tree.read("cmdline.txt", firmware=True).strip()
        for w in payload.SPLASH_WORDS:
            for new in (" ".join(x for x in line.split() if x != w), line + " " + w):
                self.put("cmdline.txt", new + "\n", fw=True)
                self.fails("screen", "cmdline.txt has '%s'" % w)
        for w in ("nosplash", "plymouth.enable=0", "loglevel=7", "debug", "systemd.show_status=1", "console=tty3"):
            self.put("cmdline.txt", line + " " + w + "\n", fw=True)
            self.fails("screen", "'%s', which is against" % w)

    def test_the_firmware_takes_the_initramfs_and_the_displays_driver(self):
        good = self.tree.read("config.txt", firmware=True)
        for old, new, word in (("auto_initramfs=1\n", "", "does not take auto_initramfs=1"), ("auto_initramfs=1\n", "[pi4]\nauto_initramfs=1\n[all]\n", "a pi5 board"),
                               ("dtoverlay=vc4-kms-v3d,noaudio\n", "", "the display's driver"), ("arm_64bit=1\n", "arm_64bit=1\ninitramfs old.gz followkernel\n", "another file")):
            self.put("config.txt", good.replace(old, new), fw=True)
            self.fails("screen", word)

    def test_each_initramfs_by_itself(self):
        """The Pi 4 takes one, the Pi 5 the other: a fault in one is said of that one."""
        for k, name in KERNELS.items():
            for kw, word in (({"drop": ("usr/sbin/plymouthd",)}, "has no Plymouth"), ({"drop": (VC4,)}, "driver vc4 is not whole"),
                             ({"drop": (CEC,)}, "no cec.ko.xz"), ({"drop": (BRCMSTB,)}, "driver i2c-brcmstb is not whole"),
                             ({"drop": ("modules.alias",)}, "for which device vc4 is"),
                             ({"drop": (payload.PLYMOUTH_LIB + "renderers/drm.so",)}, "renderers/drm.so is not in it"),
                             ({"drop": ("scripts/local-bottom/set_partuuid",)}, "set_partuuid of Raspberry Pi OS is not in it"),
                             ({"put": {"conf/initramfs.conf": b"MODULES=dep\n"}}, "MODULES=most"),
                             ({"put": {payload.THEME + "/logo.png": b"another"}}, "logo.png in it is not the image's"),
                             ({"boot": b"older"}, "is not /boot/initrd.img-" + k), ({"pack": lambda b: b"BZh9" + b}, "cannot be read")):
                with self.subTest(name, word=word):
                    self.initrd(k, **kw)
                    self.fails("screen", word)
                    said = self.checks().check_screen()
                    self.assertTrue(all(name + ":" in s for s in said), said)
            self.initrd(k)
            self.assertEqual(self.checks().check_screen(), [])
            self.rm(name, fw=True)
            self.fails("screen", name + ": is not there")
            self.initrd(k)

    def test_reading_an_initramfs(self):
        """Plain, gzip, xz and (where there is a zstd) zstd; links followed; one that breaks off is refused and not half read."""
        import lzma
        packs = [lambda b: b, lzma.compress]
        if shutil.which("zstd"):                # a frame of one block that is stored as it is: made here, read by the real zstd
            packs.append(lambda b: b"\x28\xb5\x2f\xfd\xa0" + len(b).to_bytes(4, "little") + (len(b) << 3 | 1).to_bytes(3, "little") + b)
        for pack in packs:
            files = initramfs.read(initrdfix.make({"usr/lib/a": b"1"}, {"usr/bin/b": b"22"}, pack=pack))
            self.assertEqual((initramfs.get(files, "lib/a"), initramfs.get(files, "bin/b"), initramfs.get(files, "bin/c")), (b"1", b"22", None))
        whole = initrdfix.cpio({"a": b"x" * 100})
        for data in (b"", b"\0" * 64, whole[:150], b"garbage", initrdfix.make({}, {"a": b"x"})[:-30]):
            with self.assertRaises(ValueError):
                initramfs.read(data)


class Public(Image):
    def test_the_good_tree_passes_every_check(self):
        out = io.StringIO()
        self.assertEqual(self.checks().run(out), 0, out.getvalue())
        self.assertEqual(out.getvalue().count("\nok "), len(self.checks().names()) - 1)
        self.assertIn("%d checks, 0 failed" % len(self.checks().names()), out.getvalue())

    def test_run_counts_and_names_what_fails(self):
        self.put("etc/ssh/ssh_host_ed25519_key.pub", "ssh-ed25519 AAAA host\n")
        out = io.StringIO()
        self.assertEqual(self.checks().run(out), 1)
        self.assertIn("FAIL  no SSH host keys", out.getvalue())
        self.assertIn("etc/ssh/ssh_host_ed25519_key.pub", out.getvalue())

    # nothing that lets somebody in
    def test_a_host_key(self):
        self.put("etc/ssh/ssh_host_rsa_key.pub", "ssh-rsa AAAA\n")
        self.fails("host_keys", "ssh_host_rsa_key.pub")

    def test_an_authorized_key(self):
        self.put("home/sysop/.ssh/authorized_keys", KEY + "\n", 0o600)
        self.fails("authorized_keys", "home/sysop/.ssh/authorized_keys")

    def test_an_authorized_key_for_root_or_under_another_name(self):
        self.put("root/.ssh/authorized_keys2", KEY + "\n")
        self.fails("authorized_keys", "root/.ssh/authorized_keys2")

    def test_an_empty_authorized_keys_is_nobody(self):
        self.put("home/sysop/.ssh/authorized_keys", "# none\n\n", 0o600)
        self.assertEqual(self.checks().check_authorized_keys(), [])

    def test_keys_from_somewhere_else(self):
        self.put("etc/ssh/sshd_config.d/20-x.conf", "AuthorizedKeysFile /etc/keys/%u\n")
        self.fails("authorized_keys", "AuthorizedKeysFile")

    def test_a_private_key_anywhere(self):
        self.put("opt/smartspot/id", "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3Blbn" * 11 + "\n-----END OPENSSH PRIVATE KEY-----\n")
        self.fails("private_keys", "opt/smartspot/id: a private key")

    PEM = "-----BEGIN PRIVATE KEY-----\n" + "MIIEvQ" * 11 + "\n"

    def packaged(self, path, text, listed=None):
        import hashlib
        self.put(path, text)
        self.put("var/lib/dpkg/info/libpython3.13-testsuite.md5sums",
                 "%s  %s\n" % (hashlib.md5((text if listed is None else listed).encode()).hexdigest(), path))

    def test_a_test_key_of_a_package_is_known(self):
        self.packaged("usr/lib/python3.13/test/certdata/key.pem", self.PEM)
        self.assertEqual(self.checks().check_private_keys(), [])

    def test_and_so_is_what_python_compiled_of_it(self):
        self.packaged("usr/lib/python3/dist-packages/Cryptodome/SelfTest/PublicKey/test_import_RSA.py", "k =  + self.PEM + \n")
        self.put("usr/lib/python3/dist-packages/Cryptodome/SelfTest/PublicKey/__pycache__/test_import_RSA.cpython-313.pyc", self.PEM)
        self.assertEqual(self.checks().check_private_keys(), [])

    def test_a_key_put_into_a_file_of_a_package(self):
        self.packaged("usr/lib/python3.13/test/certdata/key.pem", self.PEM, listed="what the package installed\n")
        self.fails("private_keys", "of a package that was changed")

    def test_a_key_hidden_where_test_keys_are(self):
        self.put("usr/lib/python3.13/test/certdata/mine.pem", self.PEM)
        self.fails("private_keys", "mine.pem: a private key (in no package)")

    def test_the_words_alone_are_no_key(self):
        self.put("usr/bin/ssh", ELF + b"-----BEGIN OPENSSH PRIVATE KEY-----\n\0-----END OPENSSH PRIVATE KEY-----\n\0", 0o755)
        self.put("opt/smartspot/src/x.py", 'refuse("-----BEGIN OPENSSH PRIVATE KEY-----\\nAAAA\\n")\n')
        self.assertEqual(self.checks().check_private_keys(), [])

    def test_a_key_with_a_header_before_its_body(self):
        self.put("home/sysop/k", "-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00\n\n" + "MIIEvQ" * 11 + "\n")
        self.fails("private_keys", "home/sysop/k: a private key")

    def test_a_tailscale_auth_key(self):
        self.put("etc/smartspot-setup/note", "key = tskey-auth-" + "k" * 24 + "\n")
        self.fails("private_keys", "a Tailscale key")

    def test_the_word_for_an_auth_key_alone_is_no_key(self):
        self.put("usr/share/doc/x/README", "give it as tskey-auth-... on standard input, thirty characters\n")
        self.assertEqual(self.checks().check_private_keys(), [])

    def test_a_key_made_at_build_time(self):
        self.put("var/lib/dkms/mok.key", "0" * 40)
        self.fails("private_keys", "var/lib/dkms/mok.key")

    def test_a_password(self):
        self.put("etc/shadow", SHADOW.replace("sysop:!:", "sysop:$y$j9T$abc$def:"), 0o640)
        self.fails("passwords", "sysop: has a password")

    def test_an_empty_password(self):
        self.put("etc/shadow", SHADOW.replace("pi:!:", "pi::"), 0o640)
        self.fails("passwords", "pi: EMPTY password")

    def test_a_second_root(self):
        self.put("etc/passwd", PASSWD + "toor:x:0:0::/root:/usr/sbin/nologin\n")
        self.put("etc/shadow", SHADOW + "toor:!:20000::::::\n", 0o640)
        self.fails("passwords", "toor: a second root")

    def test_sudo_for_somebody_else(self):
        self.put("etc/sudoers.d/010_pi-nopasswd", "pi ALL=(ALL) NOPASSWD: ALL\n", 0o440)
        self.fails("sudo", "010_pi-nopasswd")

    def test_ssh_switched_on(self):
        self.enable("ssh.service")
        self.fails("ssh_server", "enabled: ssh.service")

    def test_ssh_with_passwords(self):
        self.put("etc/ssh/sshd_config.d/10-smartspot.conf", "PasswordAuthentication yes\nKbdInteractiveAuthentication no\nPermitRootLogin no\n")
        self.fails("ssh_server", "lacks 'PasswordAuthentication no'")

    def test_ssh_with_passwords_said_first(self):
        self.put("etc/ssh/sshd_config.d/01-first.conf", "PasswordAuthentication yes\n")
        self.fails("ssh_server", "01-first.conf")

    def test_tailscale_switched_on(self):
        self.enable("tailscaled.service")
        c = self.checks()
        self.assertIn("tailscaled.service is enabled", c.check_tailscale())
        self.assertIn("enabled: tailscaled.service", c.check_units())

    def test_tailscale_of_another_version(self):
        """The one that the image ships is the one it was tested with (pins.conf), whatever the repository has by then."""
        for status, said in (("Package: tailscale\nStatus: install ok installed\nVersion: 1.108.0\n\n", "tailscale 1.108.0 is not the pinned "),
                             ("Package: tailscale\nStatus: deinstall ok config-files\nVersion: %s\n\n" % pin("PIN_TAILSCALE_VERSION"), "not installed as a package"),
                             ("Package: tailscale-archive-keyring\nStatus: install ok installed\nVersion: %s\n\n" % pin("PIN_TAILSCALE_VERSION"),
                              "not installed as a package"), ("", "not installed as a package")):
            with self.subTest(status=status):
                self.put("var/lib/dpkg/status", "Package: sudo\nStatus: install ok installed\nVersion: 1.9.16p2-3\n\n" + other_packages() + status)
                self.fails("tailscale", said)
        self.assertRegex(pin("PIN_TAILSCALE_VERSION"), r"^1\.[0-9]+\.[0-9]+$")

    def test_tailscale_without_its_key_package_and_with_what_it_needs(self):
        """Installed without its Recommends: the key is the pinned file and not tailscale-archive-keyring; iptables
        and iproute2 are there (customize.sh, pins.conf)."""
        self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages()
                 + "Package: tailscale-archive-keyring\nStatus: install ok installed\nArchitecture: all\nVersion: 1.35.181\n\n")
        self.fails("tailscale", "tailscale-archive-keyring is installed")
        for need in ("iptables", "iproute2"):
            with self.subTest(need=need):
                self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages().replace(
                    "Package: %s\nStatus: install ok installed" % need, "Package: %s\nStatus: deinstall ok config-files" % need))
                self.fails("tailscale", need + " is not installed")

    def test_tailscale_key_is_the_pinned_file(self):
        self.put(payload.TAILSCALE_KEY, TAILSCALE_KEY + b"another")
        self.fails("tailscale", "is not the pinned key")
        self.rm(payload.TAILSCALE_KEY)
        self.fails("tailscale", payload.TAILSCALE_KEY + " is not there")

    def test_tailscale_source_is_on(self):
        """apt keeps Tailscale up to date only with its source on: one deb line, its repository, with its key."""
        line = "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian trixie main\n"
        for text in ("# " + line, line + line, line.replace("https://pkgs.tailscale.com/stable/debian", "https://example.org/debian"),
                     line.replace(" main", " unstable"), ""):
            with self.subTest(text=text):
                self.put("etc/apt/sources.list.d/tailscale.list", text)
                self.fails("tailscale", "the package source")

    def test_no_raspberry_pi_connect(self):
        """Raspberry Pi publishes no source for it, so it is not in the image (customize.sh purges it)."""
        for name in ("rpi-connect-lite", "rpi-connect"):
            with self.subTest(name=name):
                self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages()
                         + "Package: %s\nStatus: install ok installed\nArchitecture: arm64\nVersion: 2.16.0\n\n" % name)
                self.fails("packages", name + " 2.16.0 is installed")
        self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages())
        self.put("usr/bin/rpi-connect", ELF, 0o755)
        self.fails("packages", "usr/bin/rpi-connect is there")

    def test_bluez_the_pinned_version(self):
        """Every package of the source bluez at PIN_BLUEZ_VERSION, and bluez there: one left at the base image's
        version (no longer in Raspberry Pi's signed index) is caught."""
        self.assertRegex(pin("PIN_BLUEZ_VERSION"), r"^5\.[0-9]+-[0-9.]+\+rpt[0-9]+$")
        for kw in ({"bluez": "5.82-1.1+rpt2"}, {"libbluetooth3": "5.82-1.1+rpt2"}):
            with self.subTest(**kw):
                self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages(**kw))
                self.fails("packages", "5.82-1.1+rpt2 is not the pinned BlueZ")
        self.put("var/lib/dpkg/status", TAILSCALE_STANZA + other_packages().replace(
            "Package: bluez\nStatus: install ok installed", "Package: bluez\nStatus: deinstall ok config-files"))
        self.fails("packages", "bluez is not installed")

    def test_tailscale_state(self):
        self.put("var/lib/tailscale/tailscaled.state", "{}" + " " * 40)
        c = self.checks()
        self.assertIn("var/lib/tailscale holds state: tailscaled.state", c.check_tailscale())
        self.assertTrue(c.check_private_keys())

    def test_a_saved_network(self):
        self.put("etc/NetworkManager/system-connections/home.nmconnection", "[wifi-security]\npsk=secret passphrase\n", 0o600)
        self.fails("networks", "home.nmconnection")

    def test_a_network_given_to_every_card(self):
        self.put("network-config", "network:\n  wifis:\n    wlan0:\n      access-points: {x: {password: y}}\n", fw=True)
        self.fails("networks", "network-config holds settings")

    def test_a_setup_secret(self):
        self.put("var/lib/smartspot-setup/identity.json", "{}")
        self.fails("setup_secret", "var/lib/smartspot-setup is in the image")

    def test_a_setup_secret_on_the_boot_partition(self):
        self.put("SMARTSPOT-ACCESS.txt", "Passphrase : abcd-efgh-ijkl\n", fw=True)
        self.fails("setup_secret", "SMARTSPOT-ACCESS.txt")

    def test_settings_for_every_card(self):
        self.put("smartspot-setup.txt", "wifi_ssid = x\n", fw=True)
        self.fails("setup_secret", "smartspot-setup.txt")

    def test_a_setup_passphrase_in_the_configuration(self):
        self.put("etc/smartspot-setup/setup.conf", "ap_ssid_prefix = Mine\n")
        self.fails("setup_secret", "not all defaults")

    def test_openstreetmaps_public_service_on_every_unit(self):
        # for one private unit, by its owner (lookup.py); its usage policy counts everybody who has the image together
        self.put("etc/smartspot-setup/setup.conf", "# setup_ap = yes\ngeocoder_url = openstreetmap-public\n")
        self.fails("setup_secret", "geocoder_url = openstreetmap-public")

    # every card its own machine
    def test_a_machine_id(self):
        self.put("etc/machine-id", "0123456789abcdef0123456789abcdef\n")
        self.fails("identity", "machine-id")

    def test_a_host_name_with_the_end_of_the_old_one(self):
        # What the first images had: "smartspot" written over "raspberrypi" through a
        # mount that did not truncate the file (fuse2fs 1.47.2 and O_TRUNC).
        self.put("etc/hostname", "smartspot\ni\n")
        self.fails("identity", "'smartspot\\ni\\n'")

    def test_every_card_a_name_of_its_own(self):
        """Built without SMARTSPOT_HOSTNAME: the template smartspot, the note, the unit early, the preset. Nothing else counts."""
        for name in ("smartspot-bench", "smartspot-ab12", "raspberrypi"):
            with self.subTest(name=name):
                self.put("etc/hostname", name + "\n")
                self.put("etc/hosts", "127.0.0.1\tlocalhost\n127.0.1.1\t%s\n" % name)
                self.fails("identity", "etc/hostname is not 'smartspot'")
        self.put("etc/hostname", "smartspot\n")
        self.put("etc/hosts", "127.0.0.1\tlocalhost\n127.0.1.1\tsmartspot\n")
        self.assertEqual(self.checks().check_identity(), [])
        self.rm(payload.PENDING)
        self.fails("identity", "the cards would all be called smartspot")
        self.put(payload.PENDING, "x\n", 0o666)
        self.fails("identity", "the cards would all be called smartspot")
        self.put(payload.PENDING, "x\n")
        self.tree.owners[payload.PENDING] = (1000, 1000)
        self.fails("identity", "the cards would all be called smartspot")
        del self.tree.owners[payload.PENDING]
        self.rm("etc/systemd/system/sysinit.target.wants/" + payload.NAME_UNIT)
        self.enable(payload.NAME_UNIT)                  # too late: after the network and mDNS have the name
        self.fails("identity", "not enabled before everything else")
        self.link("etc/systemd/system/sysinit.target.wants/" + payload.NAME_UNIT, "/etc/systemd/system/" + payload.NAME_UNIT)
        self.put("etc/systemd/system/" + payload.NAME_UNIT, "[Unit]\nConditionPathExists=/" + payload.PENDING + "\n")
        self.fails("identity", "is not the one of the source")
        self.assertEqual(self.checks(source="").check_identity(), [], "without the source to compare with: what it reads")
        self.put("etc/systemd/system/" + payload.NAME_UNIT, "[Unit]\n")
        self.fails("identity", "does not look for", source="")

    def test_a_card_as_the_image_made_it(self):
        """The note of a card that nobody has set up: there, root's, 0644, its one line and nothing else; the same text as the setup
        service's (factory.py) and as the one customize.sh writes. Missing, or anything else: the image is not taken."""
        self.assertEqual(payload.FACTORY_TEXT, factory.TEXT)
        self.assertEqual("/" + payload.FACTORY, factory.MARKER)
        with open(os.path.join(SRC, "image", "customize.sh"), encoding="utf-8") as f:
            script = f.read()
        written = re.findall(r"(?m)^printf '([^']*)\\n' >\"\$FACTORY\"$", script)
        self.assertEqual([w + "\n" for w in written], [factory.TEXT], "customize.sh writes it, once, with that text")
        self.assertIn("FACTORY=" + factory.MARKER + "\n", script)
        self.assertIn('chmod 644 "$FACTORY"\n', script)
        self.assertEqual(self.checks().check_identity(), [])
        for text, mode in ((payload.FACTORY_TEXT + "x", 0o644), (payload.FACTORY_TEXT[:-1], 0o644), ("", 0o644),
                           (payload.FACTORY_TEXT, 0o666), (payload.FACTORY_TEXT, 0o600), (payload.FACTORY_TEXT, 0o755)):
            with self.subTest(text=text[-12:], mode=oct(mode)):
                self.put(payload.FACTORY, text, mode)
                self.fails("identity", "would ask for a setup code nobody can know yet")
        self.put(payload.FACTORY, payload.FACTORY_TEXT)
        self.tree.owners[payload.FACTORY] = (1000, 1000)
        self.fails("identity", "factory-new is not there as root's (0644)")
        del self.tree.owners[payload.FACTORY]
        self.rm(payload.FACTORY)
        self.link(payload.FACTORY, "/etc/smartspot-setup/setup.conf")
        self.fails("identity", "factory-new is not there")
        self.rm(payload.FACTORY)
        self.fails("identity", "factory-new is not there")
        self.put(payload.FACTORY, payload.FACTORY_TEXT)
        self.assertEqual(self.checks().check_identity(), [])

    def test_one_name_for_every_card(self):
        """Built with SMARTSPOT_HOSTNAME=shack: that name, and no note."""
        self.put("etc/hostname", "shack\n")
        self.put("etc/hosts", "127.0.0.1\tlocalhost\n127.0.1.1\tshack\n")
        self.fails("identity", "every card would make a name of its own", hostname="shack")
        self.rm(payload.PENDING)
        self.assertEqual(self.checks(hostname="shack").check_identity(), [])
        self.fails("identity", "etc/hostname is not 'smartspot'")

    def test_the_resolver_of_the_build_machine(self):
        self.put("etc/resolv.conf", "search lan\nnameserver 192.168.1.1\n")
        self.fails("identity", "resolv.conf")

    def test_leftovers(self):
        for path in ("usr/sbin/policy-rc.d", "var/lib/apt/lists/deb.debian.org_dists_trixie_InRelease", "tmp/inputs", "usr/bin/qemu-aarch64-static"):
            with self.subTest(path):
                self.put(path, "x")
                self.fails("leftovers", path)
                self.rm(path)

    def test_a_log_of_the_build(self):
        self.put("var/log/apt/history.log", "Start-Date: today\n")
        self.fails("leftovers", "var/log/apt/history.log")

    def test_a_file_of_nobody(self):
        self.put("opt/x", "x")
        self.tree.owners["opt/x"] = (100000, 0)
        self.fails("ownership", "opt/x: owner 100000:0")

    def test_a_capability_that_only_works_in_the_build(self):
        self.put("usr/bin/ping", ELF, 0o755)
        self.tree.caps["usr/bin/ping"] = b"\x00\x00\x00\x03" + b"\x00" * 20
        self.fails("ownership", "revision 3")
        self.tree.caps["usr/bin/ping"] = b"\x01\x00\x00\x02" + b"\x00" * 16
        self.assertEqual(self.checks().check_ownership(), [])

    # what is switched on
    def test_the_controller_not_enabled(self):
        self.rm("etc/systemd/system/multi-user.target.wants/smartspot-setup.service")
        self.fails("units", "not enabled: smartspot-setup.service")

    def test_nobody_undoes_an_update_that_was_interrupted(self):
        self.rm("etc/systemd/system/smartspotd.service.wants/smartspot-update-recover.service")
        self.fails("units", "not undone at every start of smartspotd")
        self.rm("etc/systemd/system/multi-user.target.wants/smartspot-update-recover.service")
        self.fails("units", "not enabled: smartspot-update-recover.service")
        self.rm("etc/systemd/system/smartspot-update-recover.service")
        self.fails("units", "smartspot-update-recover.service is not there")

    def test_the_setup_pages_always_on(self):
        self.enable("smartspot-setup-portal.service")
        self.fails("units", "enabled: smartspot-setup-portal.service")

    def test_the_pages_on_the_normal_network(self):
        path = "etc/systemd/system/smartspot-setup-lan.service"
        self.rm(path)
        self.fails("units", "smartspot-setup-lan.service is not there")
        for line in LAN_UNIT.splitlines():
            if "=" in line:
                self.put(path, LAN_UNIT.replace(line + "\n", ""))
                self.fails("units", "no '%s' in smartspot-setup-lan.service" % line)
        self.put(path, LAN_UNIT.replace("smartspot-portal --lan", "smartspot-portal"))
        self.fails("units", "smartspot-portal --lan")
        self.put(path, LAN_UNIT + "[Install]\nWantedBy=multi-user.target\n")
        self.fails("units", "can be enabled by itself")
        self.put(path, LAN_UNIT)
        self.enable("smartspot-setup-lan.service")
        self.fails("units", "enabled: smartspot-setup-lan.service")

    def test_the_wizard_not_masked(self):
        self.rm("etc/systemd/system/userconfig.service")
        self.fails("units", "userconfig.service")

    def test_the_setup_pages_as_root(self):
        self.put("etc/systemd/system/smartspot-setup-portal.service", "[Service]\nNoNewPrivileges=yes\n")
        self.fails("units", "own user")

    def test_a_callsign_for_every_card(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("N0CALL", "ON0TST"), 0o660)
        self.fails("daemon", "callsign")

    def test_the_known_dashboard_password(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("password =\n[brandmeister]", "password = hotspot\n[brandmeister]"), 0o660)
        self.fails("daemon", "[control] password")

    def test_no_dashboard_password_line_means_the_built_in_one(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("username = hotspot\npassword =\n", "username = hotspot\n"), 0o660)
        self.fails("daemon", "[control] password")

    def test_the_control_port_off(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("enabled = on", "enabled = off"), 0o660)
        self.fails("daemon", "[control] enabled")

    def test_the_control_port_on_the_network(self):
        for bind in ("0.0.0.0:9999", "9999", "192.168.1.50:9999", "127.0.0.1:9998", ""):
            self.put("etc/smartspotd/smartspotd.conf", CONF.replace("bind = 127.0.0.1:9999", "bind = " + bind), 0o660)
            self.fails("daemon", "[control] bind")

    def test_pages_or_a_token_of_the_daemons_own(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("web_root =", "web_root = /usr/local/share/smartspotd/web"), 0o660)
        self.fails("daemon", "[control] web_root")
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("token =", "token = made-up"), 0o660)
        self.fails("daemon", "[control] token")

    def test_the_ceiling_of_the_output_level(self):
        """[audio] ti_output_max: not there unless the image was built with SMARTSPOT_TI_OUTPUT_MAX, and then exactly that, once; the
        image sets no level itself (ti_input, ti_lo_gain), nor the volume of the converter (ti_output)."""
        conf = "etc/smartspotd/smartspotd.conf"
        self.assertEqual(self.checks().check_daemon(), [])
        self.fails("daemon", "ti_output_max", ti_output_max="139")
        six = CONF.replace("[audio]\n", "[audio]\nti_output_max = 139\n")
        self.put(conf, six, 0o660)
        self.fails("daemon", "[audio] ti_output_max is 139, not the program's own")
        self.assertEqual(self.checks(ti_output_max="139").check_daemon(), [])
        for text, word in ((CONF.replace("[audio]\n", "[audio]\nti_output_max = 145\n"), "[audio] ti_output_max is 145, not 139"),
                           (CONF.replace("[audio]\n", "[audio]\nti_output_max = 139\nti_output_max = 145\n"), "more than once"),
                           (six.replace("[audio]\n", "[audio]\nti_output = 139\n"), "[audio] ti_output is set"),
                           (six.replace("[audio]\n", "[audio]\nti_input = 40\n"), "[audio] ti_input is set"),
                           (six.replace("[audio]\n", "[audio]\nti_lo_gain = 6\n"), "[audio] ti_lo_gain is set"),
                           (CONF.replace("[node]\n", "[node]\nti_output_max = 139\n"), "[audio] ti_output_max is the program's own, not 139")):
            with self.subTest(text=text):
                self.put(conf, text, 0o660)
                self.fails("daemon", word, ti_output_max="139")
        with self.assertRaises(ValueError):
            self.checks(ti_output_max="146")
        with self.assertRaises(ValueError):
            self.checks(ti_output_max="+6")

    def test_what_goes_to_the_transmitter(self):
        """[tx]: every link at one level, turned up by 15 dB at the most, and no ceiling, TailChaser's defaults; each key once."""
        conf = "etc/smartspotd/smartspotd.conf"
        self.assertEqual(self.checks().check_daemon(), [])
        for text, word in ((CONF.replace("normalize = true", "normalize = false"), "[tx] normalize is false, not true"),
                           (CONF.replace("normalize_max_gain_db = 15", "normalize_max_gain_db = 30"), "[tx] normalize_max_gain_db is 30, not 15"),
                           (CONF.replace("limit_db = 0", "limit_db = -6"), "[tx] limit_db is -6, not 0"),
                           (CONF.replace("limit_db = 0\n", ""), "[tx] limit_db is not there, not 0"),
                           (CONF.replace("limit_db = 0", "limit_db = 0\nlimit_db = -3"), "[tx] limit_db is 0 / -3, not 0"),
                           (CONF.replace("[tx]\n", "[audio]\n"), "[tx] normalize is not there, not true")):
            with self.subTest(text=text):
                self.put(conf, text, 0o660)
                self.fails("daemon", word)

    def test_the_tones_in_software(self):
        """[ctcss]: the sub-audible tones made and found by the hotspot program, and announcements on; each key once."""
        conf = "etc/smartspotd/smartspotd.conf"
        self.assertEqual(self.checks().check_daemon(), [])
        for text, word in ((CONF.replace("software = on", "software = off"), "[ctcss] software is off, not on"),
                           (CONF.replace("software = on         # the tones made and found here\n", ""), "[ctcss] software is not there, not on"),
                           (CONF.replace("software = on", "software = on\nsoftware = off"), "[ctcss] software is on / off, not on"),
                           (CONF.replace("announce = on", "announce = off"), "[ctcss] announce is off, not on"),
                           (CONF.replace("announce = on\n", ""), "[ctcss] announce is not there, not on"),
                           (CONF.replace("[ctcss]\n", "[dtmf]\n"), "[ctcss] software is not there, not on")):
            with self.subTest(text=text):
                self.put(conf, text, 0o660)
                self.fails("daemon", word)

    def test_the_words_of_the_screen(self):
        """What this image is to show on HDMI: the unit's name beside SmartSPOT, and what the Wi-Fi does."""
        lib = "usr/local/lib/smartspot-setup/smartspot_setup/"
        self.assertEqual([x for x in self.checks().check_screen() if ".py: " in x], [])
        for name, word, what in payload.SCREEN_WORDS:
            with self.subTest(name=name, what=what):
                with open(self.root + "/" + lib + name, encoding="utf-8") as f:
                    text = f.read()
                self.put(lib + name, text.replace(word, ""))
                self.assertIn("%s: %s" % (name, what), self.checks().check_screen())
                self.put(lib + name, text)

    def test_a_network_password(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("[brandmeister]\npassword =", "[brandmeister]\npassword = made-up"), 0o660)
        self.fails("daemon", "[brandmeister] password")

    def test_the_user_list_fetched_without_asking(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("user_db_url =", "user_db_url = https://radioid.net/static/user.csv"), 0o660)
        self.fails("daemon", "user_db_url")

    def test_a_speech_program_that_is_not_there(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF.replace("tts_cmd =", "tts_cmd = /opt/piper/piper --model x"), 0o660)
        self.fails("daemon", "tts_cmd")

    def test_the_configuration_for_everybody_to_read(self):
        os.chmod(self.root + "/etc/smartspotd/smartspotd.conf", 0o664)
        self.fails("daemon", "mode 664")

    def test_the_daemon_not_held_back(self):
        self.rm("etc/systemd/system/smartspotd.service.d/10-image.conf")
        self.fails("daemon", "held back")

    def test_a_unit_that_names_another_repository(self):
        for other in ("https://github.com/Guru-RF/SmartSPOT-Old", "https://github.com/somebody/SmartSPOT",
                      "http://github.com/Guru-RF/SmartSPOT"):
            with self.subTest(other):
                self.put("etc/systemd/system/smartspotd.service", "[Unit]\nDocumentation=%s\n" % other)
                self.fails("daemon", "etc/systemd/system/smartspotd.service names another repository than %s: %s"
                           % (payload.PUBLIC_REPO, other))
        self.put("lib/systemd/system/smartspot-x.service", "[Unit]\n# see https://github.com/Guru-RF/SmartSPOTx.\n")
        self.fails("daemon", "lib/systemd/system/smartspot-x.service names another repository")

    def test_a_unit_that_names_the_public_repository(self):
        for doc in ("https://github.com/Guru-RF/SmartSPOT", "https://github.com/Guru-RF/SmartSPOT/blob/main/README.md#building",
                    "https://github.com/Guru-RF/SmartSPOT."):
            with self.subTest(doc):
                self.put("etc/systemd/system/smartspot-x.service", "[Unit]\nDocumentation=%s\n" % doc)
                self.assertFalse([b for b in self.checks().check_daemon() if "names another repository" in b])

    def test_saved_links_that_nothing_would_take_over(self):
        path = "etc/systemd/system/smartspotd.service.d/15-links.conf"
        with open(self.root + "/" + path, encoding="utf-8") as f:
            text = f.read()
        for line in ("Environment=SMARTSPOT_LINKS_SAVED=/etc/smartspotd/links.saved\n", "RestartForceExitStatus=75\n", "SuccessExitStatus=75\n", "RuntimeDirectoryPreserve=restart\n"):
            self.assertEqual(text.count(line), 1, line)
            self.put(path, text.replace(line, "#" + line))
            self.fails("daemon", line.strip())
        self.rm(path)
        self.fails("daemon", "saved links")

    def test_a_daemon_for_another_machine(self):
        self.put("usr/local/sbin/smartspotd", ELF[:18] + b"\x3e\x00" + ELF[20:], 0o755)
        self.fails("daemon", "not an arm64 program")

    def test_a_user_who_can_log_in(self):
        self.put("etc/passwd", PASSWD.replace("pi:x:1000:1000::/home/pi:/usr/sbin/nologin", "pi:x:1000:1000::/home/pi:/bin/bash"))
        self.fails("users", "pi can log in")

    def test_the_setup_pages_user_in_a_group(self):
        self.put("etc/group", GROUP.replace("sudo:x:27:sysop", "sudo:x:27:sysop,smartspot-setup"))
        self.fails("users", "smartspot-setup is in the group sudo")

    def test_a_changed_onboarding_program(self):
        with open(self.root + "/usr/local/lib/smartspot-setup/smartspot_setup/validate.py", "a") as f:
            f.write("# changed\n")
        self.fails("setup_package", "validate.py differs")

    def test_an_onboarding_program_anybody_can_write(self):
        os.chmod(self.root + "/usr/local/lib/smartspot-setup/bin/smartspot-helper", 0o777)
        self.fails("setup_package", "mode 777")

    def test_no_notices(self):
        self.rm("usr/share/doc/smartspot/LICENSES/TailChaser-AUTHORS")
        self.fails("setup_package", "TailChaser-AUTHORS")

    def test_a_developer_image_is_not_a_public_one(self):
        self.put("etc/smartspot-setup/profile", "dev\n")
        self.fails("setup_package", "profile says 'dev'")

    def test_the_driver_for_one_kernel_only(self):
        self.rm("lib/modules/6.18.65+rpt-rpi-2712/updates")
        self.fails("driver", "6.18.65+rpt-rpi-2712")

    def test_the_driver_without_its_source(self):
        self.rm("usr/src/wm8960-soundcard-1.0/wm8960.c")
        self.fails("driver", "wm8960.c")

    # what is not for handing out
    def test_piper(self):
        self.put("opt/piper/piper", ELF, 0o755)
        self.fails("not_for_handing_out", "opt/piper")

    def test_the_voice_anywhere(self):
        self.put("usr/share/voices/en_US-lessac-low.onnx", "model")
        self.fails("not_for_handing_out", "en_US-lessac-low.onnx: a voice model")

    def test_other_voices_by_their_names(self):
        """Lessac, Amy (a fine-tune of Lessac) and Ryan (CC BY-NC-SA) are in no image, whatever the file is."""
        for path, word in (("usr/local/share/en_US-amy-low.tar.gz", "a voice no image may have"),
                           ("opt/voices/en_GB-ryan_medium.zip", "a voice no image may have"),
                           ("srv/voices/Lessac-README", "a voice model or Piper")):
            with self.subTest(path):
                self.put(path, "x")
                self.fails("not_for_handing_out", path + ": " + word)
                self.rm(path)

    def test_the_source_tree_it_carries_is_taken_for_nothing(self):
        """Every image carries this source tree in /opt/smartspot (SMARTSPOT_KEEP_SOURCE=1, the default), as copy_source in
        build.sh takes it: none of its files may be taken for a voice model, Piper, codec source or a list of users. (The list
        of Piper's files was once named piper-…: every image built from that tree failed verify.)"""
        skip_dirs = {".git", ".claude", ".worktrees", "build", "image/work", "image/out", "contrib/vocoder-plugins/mbelib"}
        skip_files = {"smartspotd", "ah-test", "config/smartspotd.conf", "user.csv", "tests/ysf/ysf_golden_test", "tests/vocoder/test_mbelib.c"}
        n = 0
        for dirpath, dirs, files in os.walk(SRC):
            rel = os.path.relpath(dirpath, SRC).replace(os.sep, "/")
            rel = "" if rel == "." else rel + "/"
            dirs[:] = [d for d in dirs if rel + d not in skip_dirs and d != "__pycache__"]
            for name in files:
                if rel + name not in skip_files and not name.endswith((".o", ".so", ".pyc", ".d")):
                    with open(os.path.join(dirpath, name), "rb") as f:
                        self.put("opt/smartspot/" + rel + name, f.read())
                    n += 1
        self.assertGreater(n, 300)
        self.assertEqual([x for x in self.checks().check_not_for_handing_out() if x.startswith("opt/smartspot/")], [])

    def test_the_card_of_a_voice_in_an_image_without_one(self):
        self.put("usr/share/doc/smartspot/voice/MODEL_CARD", "# Model card for kristin (medium)\n")
        self.fails("voice", "usr/share/doc/smartspot/voice is in the image: the card of a voice, in an image that did not ask for one")

    def test_pico2wave_in_an_image_that_did_not_ask_for_it(self):
        """pico2wave only in an image built with SMARTSPOT_PICO=1 and verified as such (--voice pico): by its package, or by none."""
        self.put("usr/bin/pico2wave", ELF, 0o755)
        self.fails("voice", "pico2wave is in the image (usr/bin/pico2wave), which did not ask for it: SMARTSPOT_PICO=1 is --voice pico")
        self.rm("usr/bin/pico2wave")
        self.put("var/lib/dpkg/status", self.tree.read("var/lib/dpkg/status") + PICO_STANZAS)
        self.fails("voice", "pico2wave is in the image (libttspico-utils), which did not ask for it")

    def test_any_voice_model(self):
        self.put("var/lib/x/voice.onnx.json", "{}")
        self.fails("not_for_handing_out", "voice.onnx.json")

    def test_a_speech_codec(self):
        for path in ("usr/lib/aarch64-linux-gnu/libmbe.so.1", "usr/local/lib/md380_vocoder.a", "opt/x/imbe_vocoder", "usr/local/sbin/AMBEserver"):
            with self.subTest(path):
                self.put(path, "x")
                self.fails("not_for_handing_out", "a speech codec")
                self.rm(path)

    def test_the_user_list(self):
        self.put("var/lib/smartspotd/user.csv", "RADIO_ID,CALLSIGN\n")
        self.fails("not_for_handing_out", "user.csv")

    def test_no_image_notice_or_package_list(self):
        for n in ("IMAGE-NOTICE.md", "packages.txt"):
            with self.subTest(n):
                self.rm("usr/share/doc/smartspot/" + n)
                self.fails("not_for_handing_out", n)
                self.put("usr/share/doc/smartspot/" + n, "text\n")

    def test_the_firmware_licence_gone(self):
        self.rm("LICENCE.broadcom", fw=True)
        self.fails("not_for_handing_out", "LICENCE.broadcom")

    # the boot partition
    def test_the_first_boot_would_not_grow_the_card(self):
        self.put("cmdline.txt", "console=tty1 root=PARTUUID=%s-02 rootwait vc4.force_hotplug=1%s\n" % (DISK, SPLASH), fw=True)
        self.fails("firmware", "resize")

    def test_another_disk(self):
        self.put("cmdline.txt", "console=tty1 root=PARTUUID=deadbeef-02 rootwait resize vc4.force_hotplug=1" + SPLASH + "\n", fw=True)
        self.fails("firmware", "root partition of this image")

    def test_a_console_on_the_radios_serial_port(self):
        self.put("cmdline.txt", "console=serial0,115200 console=tty1 root=PARTUUID=%s-02 rootwait resize vc4.force_hotplug=1%s\n" % (DISK, SPLASH), fw=True)
        self.fails("firmware", "serial port")

    def test_the_first_hdmi_socket_counts_as_connected_said_once(self):
        """The screen at the unit: every image has vc4.force_hotplug=1, once (customize.sh, bootline.py)."""
        line = "console=tty1 root=PARTUUID=%s-02 rootfstype=ext4 fsck.repair=yes rootwait resize" % DISK
        for more in ("", " vc4.force_hotplug=1 vc4.force_hotplug=1", " vc4.force_hotplug=2", " vc4.force_hotplug=0", " vc4.force_hotplug=1 vc4.force-hotplug=3",
                     " vc4.force_hotplug", " vc4.force_hotplug=1x"):
            with self.subTest(more=more):
                self.put("cmdline.txt", line + more + SPLASH + "\n", fw=True)
                self.fails("firmware", "vc4.force_hotplug=1 is not there exactly once")
        self.put("cmdline.txt", line.replace(" rootwait", " vc4.force_hotplug=1 rootwait") + SPLASH + "\n", fw=True)
        self.assertEqual(self.checks().check_firmware(), [], "where in the line it is does not matter")
        self.put("cmdline.txt", line + " vc4.force_hotplug=1" + SPLASH + "\n", fw=True)
        for top in ("", "139"):                         # the image for either board (--ti-output-max): the same rule, the same line
            self.assertEqual(self.checks(ti_output_max=top).check_firmware(), [])

    def test_the_image_sets_no_mode_for_the_display(self):
        self.put("cmdline.txt", "console=tty1 root=PARTUUID=%s-02 rootwait resize vc4.force_hotplug=1 video=HDMI-A-1:1920x1080@60D%s\n" % (DISK, SPLASH), fw=True)
        self.fails("firmware", "sets a mode for the display")

    def test_the_sound_card_off(self):
        self.put("config.txt", "dtparam=audio=on\narm_64bit=1\n[all]\nenable_uart=1\ndtparam=i2c_arm=on\ndtparam=i2s=on\n", fw=True)
        c = self.checks().check_firmware()
        self.assertIn("config.txt lacks dtoverlay=wm8960-soundcard", c)
        self.assertIn("config.txt: the Pi's own audio is on", c)

    def test_switches_left_on_the_boot_partition(self):
        for n in ("ssh", "userconf.txt", "firstrun.sh"):
            with self.subTest(n):
                self.put(n, "", fw=True)
                self.fails("firmware", "boot partition: " + n)
                self.rm(n, fw=True)

    def test_a_user_for_every_card(self):
        self.put("user-data", "#cloud-config\nusers:\n  - name: me\n    ssh_authorized_keys: [%s]\n" % KEY, fw=True)
        self.fails("firmware", "user-data holds settings")

    def test_the_boot_partition_for_everybody_to_read(self):
        self.put("etc/fstab", "PARTUUID=%s-01  /boot/firmware  vfat    defaults          0       2\n" % DISK)
        self.fails("firmware", "umask=0077")


class PublicAndTheVocoder(Image):
    def test_the_adapter_source_is_no_codec(self):
        c = self.checks()
        self.assertEqual(c.check_not_for_handing_out(), [])
        self.assertEqual(c.check_vocoder(), [])

    def test_an_adapter_file_that_is_not_the_one_of_the_source(self):
        self.put(payload.ADAPTER_SOURCE[0], "/* something else under that name */\n")
        self.fails("not_for_handing_out", "mbelib_neo_plugin.c: a speech codec")

    def test_a_program_under_the_adapter_name(self):
        self.put(payload.ADAPTER_SOURCE[0], ELF)
        self.fails("not_for_handing_out", "a speech codec")

    def test_the_vocoder_plugin_in_an_image_for_everybody(self):
        self.put(payload.PLUGIN, PLUGIN_BYTES)
        c = self.checks()
        self.assertIn(payload.PLUGIN + ": a speech codec", c.check_not_for_handing_out())
        self.assertIn("did not ask for one", "\n".join(c.check_vocoder()))
        # and giving its digest does not make it welcome
        c = self.checks(plugin_sha256=PLUGIN_SUM)
        self.assertTrue(c.check_not_for_handing_out())
        self.assertTrue(c.check_vocoder())

    def test_an_empty_plugin_directory(self):
        os.makedirs(self.root + "/usr/local/lib/smartspotd")
        self.fails("vocoder", "usr/local/lib/smartspotd is in the image")

    def test_codec_source(self):
        for path in ("usr/local/src/smartspot-vocoder/mbelib-neo/src/ambe/ambe3600x2450_enc.c", "opt/x/pffft.c",
                     "home/sysop/imbe7200x4400.h"):
            with self.subTest(path):
                self.put(path, "int x;\n")
                self.assertIn(path + ": source of a speech codec", self.checks().check_not_for_handing_out())
                self.rm(path.split("/")[0] + "/" + path.split("/")[1])

    def test_a_directory_of_codec_source(self):
        for path in ("usr/local/src/smartspot-vocoder", "opt/smartspot/third_party/mbelib-neo", "srv/pffft-neo", "opt/op25"):
            with self.subTest(path):
                self.put(path + "/README", "x\n")
                self.assertIn(path + "/: a directory of a speech codec", self.checks().check_not_for_handing_out())
                self.rm(path)

    def test_the_old_decode_only_adapter(self):
        self.put("opt/smartspot/contrib/vocoder-plugins/mbelib/Makefile", "all:\n")
        bad = self.checks().check_not_for_handing_out()
        self.assertIn("opt/smartspot/contrib/vocoder-plugins/mbelib: the old decode-only adapter", bad)

    def test_op25(self):
        self.put("usr/local/lib/libop25_repeater.so", "x")
        self.fails("not_for_handing_out", "OP25")

    def test_it_does_not_call_itself_a_bench_image(self):
        self.put("etc/issue", "SmartSPOT\nPRIVATE BENCH IMAGE\n")
        self.fails("vocoder", "says it is a private bench image")


class Bench(Image):
    profile = "bench"

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks(plugin_sha256=PLUGIN_SUM).run(out), 0, out.getvalue())

    def test_it_is_never_accepted_as_a_public_image(self):
        for kw in ({}, {"plugin_sha256": PLUGIN_SUM}):
            c = self.checks(profile="public", **kw)
            self.assertIn(payload.PLUGIN + ": a speech codec", c.check_not_for_handing_out())
            self.assertTrue(c.check_vocoder())
            self.assertTrue(c.check_setup_package())
            self.assertGreaterEqual(c.run(io.StringIO()), 3)

    def test_it_is_as_closed_as_the_public_one(self):
        self.put("home/sysop/.ssh/authorized_keys", KEY + "\n", 0o600)
        self.fails("authorized_keys", "authorized_keys", plugin_sha256=PLUGIN_SUM)
        self.rm("home/sysop/.ssh")
        self.enable("ssh.service")
        self.fails("ssh_server", "enabled", plugin_sha256=PLUGIN_SUM)

    def test_without_a_digest_to_compare_with(self):
        self.fails("vocoder", "no digest was given")

    def test_another_plugin_than_the_one_of_the_manifest(self):
        self.put(payload.PLUGIN, PLUGIN_BYTES + b"x")
        self.fails("vocoder", "is not the plugin of the manifest", plugin_sha256=PLUGIN_SUM)

    def test_no_plugin(self):
        self.rm(payload.PLUGIN)
        self.fails("vocoder", "an image that asked for the vocoder, without it", plugin_sha256=PLUGIN_SUM)

    def test_a_plugin_from_other_source(self):
        for data in (ELF + b"origin mbelib-neo, UNVERIFIED source (built with PIN_CHECK=0)\0",
                     ELF + b"origin arancormonk/mbelib-neo v2.6.14 0000 (files match the reviewed revisions)\0"):
            with self.subTest(data[-40:]):
                self.put(payload.PLUGIN, data)
                self.fails("vocoder", "pinned mbelib-neo v2.6.15", plugin_sha256=hashlib.sha256(data).hexdigest())

    def test_a_plugin_for_another_machine(self):
        data = PLUGIN_BYTES.replace(b"\x03\x00\xb7\x00", b"\x03\x00\x3e\x00")
        self.put(payload.PLUGIN, data)
        self.fails("vocoder", "not an arm64 shared object", plugin_sha256=hashlib.sha256(data).hexdigest())

    def test_a_plugin_the_daemon_would_refuse(self):
        os.chmod(self.root + "/usr/local/lib", 0o775)
        self.fails("vocoder", "usr/local/lib: owner 0:0 mode 775", plugin_sha256=PLUGIN_SUM)
        os.chmod(self.root + "/usr/local/lib", 0o755)
        os.chmod(self.root + "/" + payload.PLUGIN, 0o664)
        self.fails("vocoder", "mode 664", plugin_sha256=PLUGIN_SUM)
        os.chmod(self.root + "/" + payload.PLUGIN, 0o644)
        self.tree.owners[payload.PLUGIN] = (1001, 1001)
        self.fails("vocoder", "owner 1001:1001", plugin_sha256=PLUGIN_SUM)

    def test_something_next_to_the_plugin(self):
        self.put("usr/local/lib/smartspotd/other.so", ELF)
        self.fails("vocoder", "more than the plugin", plugin_sha256=PLUGIN_SUM)

    def test_the_configuration_is_the_software_default(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF + "[vocoder]\nbackend = hardware\n", 0o660)
        self.fails("vocoder", "not the software default", plugin_sha256=PLUGIN_SUM)
        self.put("etc/smartspotd/smartspotd.conf", CONF + "[vocoder]\nplugin = /opt/other.so\n", 0o660)
        self.fails("vocoder", "names another plugin", plugin_sha256=PLUGIN_SUM)

    def test_no_digital_mode_is_switched_on(self):
        for sect in ("brandmeister", "dstar", "fusion"):
            with self.subTest(sect):
                self.put("etc/smartspotd/smartspotd.conf", CONF + "[%s]\nenabled = on\n" % sect.replace("brandmeister", "dstar2"), 0o660)
                self.put("etc/smartspotd/smartspotd.conf", CONF.replace("[brandmeister]", "[brandmeister]\nenabled = on")
                         if sect == "brandmeister" else CONF + "[%s]\nenabled = on\n" % sect, 0o660)
                self.fails("vocoder", "[%s] is switched on" % sect, plugin_sha256=PLUGIN_SUM)

    def test_it_has_to_say_what_it_is(self):
        self.put("etc/issue", "SmartSPOT\n")
        self.fails("vocoder", "console", plugin_sha256=PLUGIN_SUM)

    def test_the_notice_and_the_licences_of_the_codec(self):
        for n in VOC_DOCS:
            with self.subTest(n):
                self.rm("usr/share/doc/smartspot/" + n)
                self.fails("vocoder", n + " is not there", plugin_sha256=PLUGIN_SUM)
                self.put("usr/share/doc/smartspot/" + n, "text\n")

    def test_codec_source_is_in_no_image(self):
        self.put("usr/local/src/smartspot-vocoder/mbelib-neo/src/ambe/ambe3600x2450_enc.c", "int x;\n")
        c = self.checks(plugin_sha256=PLUGIN_SUM)
        self.assertTrue(c.check_not_for_handing_out())
        self.assertIn("usr/local/src/smartspot-vocoder: codec source in the image", c.check_vocoder())

    def test_the_old_adapter_and_op25_are_in_no_image(self):
        self.put("opt/smartspot/contrib/vocoder-plugins/mbelib/mbelib_plugin.c", "int x;\n")
        self.assertTrue(self.checks(plugin_sha256=PLUGIN_SUM).check_not_for_handing_out())
        self.rm("opt/smartspot/contrib/vocoder-plugins/mbelib")
        self.put("usr/local/lib/smartspotd/smartspot-vocoder-op25.so", ELF)
        self.assertIn("usr/local/lib/smartspotd/smartspot-vocoder-op25.so: OP25",
                      self.checks(plugin_sha256=PLUGIN_SUM).check_not_for_handing_out())


class Developer(Image):
    profile = "dev"

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks(dev_keys=[KEY]).run(out), 0, out.getvalue())

    def test_it_is_never_accepted_as_a_public_image(self):
        c = self.checks(profile="public")
        self.assertTrue(c.check_authorized_keys())
        self.assertTrue(c.check_ssh_server())
        self.assertTrue(c.check_setup_package())
        self.assertGreaterEqual(c.run(io.StringIO()), 3)

    def test_another_key_than_the_ones_given(self):
        other = KEY.replace("MadeUp", "Another")
        self.fails("authorized_keys", "exactly the keys", dev_keys=[other])

    def test_a_key_for_root_too(self):
        self.put("root/.ssh/authorized_keys", KEY + "\n")
        self.fails("authorized_keys", "expected exactly", dev_keys=[KEY])

    def test_it_has_to_say_what_it_is(self):
        self.put("etc/issue", "SmartSPOT\n")
        self.fails("setup_package", "console", dev_keys=[KEY])


class MatrixImage:
    """The images for one board and one sound card (image/targets.conf): what each of the five has to hold."""

    def pin_overlay(self, data):
        """Put this overlay in place of the image's, and pin it: only what it says counts."""
        self.put("overlays/%s.dtbo" % self.row["overlay"], data, fw=True)
        key = "PIN_TI_AIC3204_DTBO_SHA256" if self.codec == "ti" else "PIN_WM8960_DTBO_SHA256"
        payload.PINS[key] = hashlib.sha256(data).hexdigest()

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks(plugin_sha256=PLUGIN_SUM if self.vocoder != "none" else "").run(out), 0, out.getvalue())
        self.assertIn("target: %s" % self.target, out.getvalue())

    def test_it_is_not_the_legacy_image(self):
        self.assertGreaterEqual(self.checks(target="legacy", vocoder="none").run(io.StringIO()), 2)

    def test_it_is_not_the_image_of_the_other_board_or_the_other_codec(self):
        for t in payload.TARGETS:
            if t == self.target:
                continue
            with self.subTest(t):
                c = self.checks(target=t)
                self.assertTrue(c.check_hardware())
                self.assertTrue(c.check_firmware())

    # config.txt: the overlay on the boards of its filter, and nowhere else
    def test_the_overlay_for_every_board(self):
        self.put("config.txt", self.BASE_CONFIG + "dtoverlay=%s\n" % self.row["overlay"], fw=True)
        self.fails("firmware", "the image is for [%s] only" % self.row["board"])

    def test_the_overlay_under_the_other_board(self):
        other = "pi5" if self.row["board"] == "pi4" else "pi4"
        self.put("config.txt", self.BASE_CONFIG + "[%s]\ndtoverlay=%s\n[all]\n" % (other, self.row["overlay"]), fw=True)
        self.fails("firmware", "takes no sound overlay, not exactly dtoverlay=" + self.row["overlay"])

    def test_two_sound_overlays(self):
        for more in ("dtoverlay=wm8960-soundcard", "dtoverlay=smartspot-ti-aic3204", "dtoverlay=audiosense-pi", "dtoverlay=i2s-mmap"):
            if more == "dtoverlay=" + self.row["overlay"]:
                continue
            with self.subTest(more):
                self.put("config.txt", self.config_txt() + more + "\n", fw=True)
                self.fails("firmware", "not exactly dtoverlay=" + self.row["overlay"])

    def test_the_overlay_twice(self):
        self.put("config.txt", self.config_txt().replace("[all]\n", "dtoverlay=%s\n[all]\n" % self.row["overlay"]), fw=True)
        self.fails("firmware", "not exactly")

    def test_an_overlay_under_a_filter_that_cannot_be_told(self):
        for f in ("[HDMI:0]", "[gpio4=1]", "[none]", "[pi9]"):
            with self.subTest(f):
                self.put("config.txt", self.config_txt() + "%s\ndtoverlay=%s\n" % (f, self.row["overlay"]), fw=True)
                self.fails("firmware", "under a filter that cannot be told from here")

    def test_the_bus_or_the_serial_port_off_for_the_board(self):
        self.put("config.txt", self.config_txt().replace("dtparam=i2s=on\n", "[pi4]\n[pi5]\ndtparam=i2s=on\n[all]\n"), fw=True)
        if self.row["board"] != "pi5":
            self.fails("firmware", "does not take dtparam=i2s=on")

    # the overlay itself
    def test_another_overlay_file(self):
        self.put("overlays/%s.dtbo" % self.row["overlay"], (TI_DTBO if self.codec == "ti" else WM_DTBO) + b"\0\0\0\0", fw=True)
        self.fails("firmware", "is not the pinned one")

    def test_no_overlay_file(self):
        self.rm("overlays/%s.dtbo" % self.row["overlay"], fw=True)
        self.fails("firmware", "overlays/%s.dtbo is not there" % self.row["overlay"])

    def test_an_overlay_that_is_no_device_tree(self):
        self.pin_overlay(b"dtbo")
        self.fails("firmware", "is no device tree overlay")

    # the boards' own device trees
    def test_a_device_tree_of_the_board_missing(self):
        for name in self.row["dtbs"]:
            with self.subTest(name):
                self.rm(name + ".dtb", fw=True)
                self.fails("firmware", "%s.dtb, a device tree of the %s, cannot be read" % (name, self.row["board"]))
                self.put(name + ".dtb", dtfix.BOARDS[name], fw=True)

    def test_a_device_tree_without_a_label_the_overlay_needs(self):
        name = self.row["dtbs"][-1]
        for label in ("i2c1", "sound", "vdd_3v3_reg", "gpio" if self.codec == "ti" else "i2s"):
            with self.subTest(label):
                self.put(name + ".dtb", dtfix.board(self.row["compatible"][:1],
                                                    dtfix.PI4_I2S, dtfix.PI4_I2S, drop=(label,)), fw=True)
                self.fails("firmware", "does not fit %s.dtb: it needs %s" % (name, label))

    def test_a_device_tree_of_another_board(self):
        name = self.row["dtbs"][0]
        self.put(name + ".dtb", dtfix.board(("raspberrypi,400", "brcm,bcm2711"), dtfix.PI4_I2S, dtfix.PI4_I2S), fw=True)
        self.fails("firmware", "%s.dtb says it is ['raspberrypi,400'" % name)

    # what the image says it is for
    def test_no_hardware_file(self):
        self.rm(payload.HARDWARE)
        self.fails("hardware", "is not there: the gate would let the hotspot program start nowhere")

    def test_a_hardware_file_for_something_else(self):
        for k, v in (("card", "vc4hdmi"), ("board", "pi3"), ("compatible", "raspberrypi,400")):
            with self.subTest(k):
                text = "".join(line if not line.startswith(k + "=") else "%s=%s\n" % (k, v)
                               for line in self.tree.read(payload.HARDWARE).splitlines(True))
                self.put(payload.HARDWARE, text)
                self.fails("hardware", "says %s=%s" % (k, v))
                self.sound_card()

    def test_the_console_does_not_say_what_it_is_for(self):
        self.put("etc/issue", "SmartSPOT\n")
        self.fails("hardware", "etc/issue does not say")

    # the daemon: this card, by its id, and the gate
    def test_the_card_by_number(self):
        for dev in ("plughw:0", "hw:1", "default", "plughw:CARD=vc4hdmi"):
            with self.subTest(dev):
                self.put("etc/smartspotd/smartspotd.conf", CONF.replace("[audio]\n", "[audio]\nalsa_device = %s\n" % dev), 0o660)
                self.fails("daemon", "not plughw:CARD=" + self.row["card"])

    def test_no_card_at_all(self):
        self.put("etc/smartspotd/smartspotd.conf", CONF, 0o660)
        self.fails("daemon", "not set (plughw:0)")

    def test_the_gate_missing_or_elsewhere(self):
        self.rm(payload.DROPIN + "20-audio.conf")
        self.fails("daemon", "not held back by smartspot-audio-gate in 20-audio.conf")
        self.put(payload.DROPIN + "30-other.conf", "[Service]\n" + payload.GATE + "\n")
        self.fails("daemon", "found in: 30-other.conf")

    def test_the_kernel_of_the_board_missing(self):
        k = "6.18.65+rpt-rpi-" + self.row["kernel"]
        self.rm("lib/modules/" + k)
        found = self.checks()
        self.assertIn("no kernel *-rpi-%s" % self.row["kernel"], "\n".join(found.check_driver()))
        self.assertIn("no kernel *-rpi-%s" % self.row["kernel"], "\n".join(found.check_screen()), "nor an initramfs that goes with one")


class TiImage(MatrixImage):
    def test_a_new_card_has_no_channel_of_its_own(self):
        """The board says its band, and the channel goes with it. The images up to f292a5f had 434.9250 MHz there."""
        path = "etc/smartspotd/smartspotd.conf"
        with open(self.root + "/" + path, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(self.checks().check_daemon(), [])
        for old, new, word in (("#freq_rx", "freq_rx", "[radio.main] freq_rx is 434.9250, not left to the board's band"),
                               ("#freq_tx", "freq_tx", "[radio.main] freq_tx is 434.9250, not left"), ("band = auto", "band = uhf", "band is not auto")):
            self.put(path, text.replace(old, new), 0o660)
            self.fails("daemon", word)

    def test_a_new_card_says_that_it_has_no_levels(self):
        """radio.py sets the radio defaults on such a card, once. The images up to 2e29104 did not have the note."""
        self.assertEqual(self.checks().check_daemon(), [])
        with open(os.path.join(SRC, "image", "customize.sh"), encoding="utf-8") as f:
            self.assertIn('if [ "$T_CODEC" = ti ]; then\n    LEVELS_NEW=%s\n' % radio.FIRST, f.read())
        self.assertEqual("/" + payload.LEVELS_NEW, radio.FIRST)
        self.rm(payload.LEVELS_NEW)
        self.fails("daemon", "radio-levels-new is not there")
        self.put(payload.LEVELS_NEW, "note\n", 0o666)
        self.fails("daemon", "radio-levels-new is not there as root's")
        self.put(payload.LEVELS_NEW, "note\n")
        path = "usr/local/lib/smartspot-setup/smartspot_setup/daemon.py"
        with open(self.root + "/" + path, encoding="utf-8") as f:
            text = f.read()
        self.put(path, text.replace("radio.first(self.env, self.links.keep)", "(True, None)"))
        self.assertIn("does not set the radio defaults on a new card", "\n".join(self.checks().check_daemon()))

    def test_what_the_overlay_says(self):
        for kw, word in (({"flag": 0}, "active low"), ({"gpio": 25}, "GPIO 26"), ({"reg": 0x19}, "0x18"),
                         ({"osc": 24000000}, "12 MHz"), ({"controller": "i2s"}, "i2s_clk_consumer"),
                         ({"card": "simple-audio-card"}, "0 nodes are as,audiosense-pi")):
            with self.subTest(kw):
                self.pin_overlay(dtfix.ti_overlay(**kw))
                self.fails("firmware", word)

    def test_a_board_without_an_i2s_block_for_the_codecs_clocks(self):
        name = self.row["dtbs"][0]
        self.put(name + ".dtb", dtfix.board(self.row["compatible"][:1], dtfix.PI4_I2S, "", drop=("i2s_clk_consumer",)), fw=True)
        c = "\n".join(self.checks().check_firmware())
        self.assertIn("has no I2S block that takes its clocks from the codec", c)

    def test_the_wm8960_driver_in_a_ti_image(self):
        for path, check, top in (("usr/src/wm8960-soundcard-1.0/wm8960.c", "driver", "usr/src/wm8960-soundcard-1.0"),
                                 ("lib/modules/6.18.65+rpt-rpi-v8/updates/dkms/snd-soc-wm8960.ko.xz", "driver", ""),
                                 ("lib/systemd/system/wm8960-soundcard.service", "units", ""), ("usr/bin/wm8960-soundcard", "units", "")):
            with self.subTest(path):
                self.put(path, "x")
                self.fails(check, "WM8960")
                self.rm(top or path)
        self.put("etc/modules", "i2c-dev\nsnd-soc-wm8960\n")
        self.fails("driver", "the WM8960 driver is in an image for the TI codec")
        self.put("etc/modules", "i2c-dev\n")
        self.enable("wm8960-soundcard.service")
        self.fails("units", "the WM8960 driver's loader")

    def test_the_preset_for_the_wm8960(self):
        self.put("etc/systemd/system-preset/00-smartspot.preset", PRESET + "enable smartspot-ti-audio.service\n")
        self.fails("units", "the preset enables the WM8960 driver's loader")
        self.put("etc/systemd/system-preset/00-smartspot.preset", PRESET.replace("enable wm8960-soundcard.service\n", ""))
        self.fails("units", "the preset lacks 'enable smartspot-ti-audio.service'")

    def test_the_ti_set_up(self):
        self.rm("etc/systemd/system/multi-user.target.wants/" + payload.TI_UNIT)
        self.fails("units", "not enabled: " + payload.TI_UNIT)
        self.enable(payload.TI_UNIT)
        self.put(payload.TI_LIB + "/ti-audio", "#!/bin/sh\nexit 0\n", 0o755)
        self.fails("driver", "ti-audio differs from this source tree")
        self.sound_card()
        os.chmod(self.root + "/" + payload.TI_LIB + "/ti-audio", 0o775)
        self.fails("driver", "mode 775")
        self.sound_card()
        self.put("etc/systemd/system/" + payload.TI_UNIT, "[Service]\nExecStart=/bin/true\n")
        self.fails("driver", "is not the one of this source tree")
        self.sound_card()
        self.rm(payload.DROPIN + "25-ti-audio.conf")
        self.fails("daemon", "25-ti-audio.conf lacks 'Wants=smartspot-ti-audio.service'")

    def test_a_driver_missing_from_the_kernel_of_the_board(self):
        k = "6.18.65+rpt-rpi-" + self.row["kernel"]
        for m in payload.TI_MODULES:
            with self.subTest(m):
                self.rm("lib/modules/%s/kernel/sound/soc/codecs/%s.xz" % (k, m))
                self.fails("driver", "%s is not in the kernel %s" % (m, k))
                self.put("lib/modules/%s/kernel/sound/soc/codecs/%s.xz" % (k, m), "m")


class WmImage(MatrixImage):
    def test_no_note_about_the_levels_of_another_codec(self):
        self.put("etc/smartspot-setup/radio-levels-new", "note\n")
        self.fails("daemon", "is in an image for another codec")

    def test_what_the_overlay_says(self):
        for kw, word in (({"reg": 0x1b}, "0x1a"), ({"mclk": 12000000}, "12.288 MHz"),
                         ({"routing": dtfix.WM_ROUTING[:-2]}, "routes"), ({"dai": "i2s_clk_consumer"}, "base tree's i2s")):
            with self.subTest(kw):
                self.pin_overlay(dtfix.wm_overlay(**kw))
                self.fails("firmware", word)

    def test_a_board_whose_i2s_label_is_not_the_clock_producer(self):
        name = self.row["dtbs"][0]
        self.put(name + ".dtb", dtfix.board(self.row["compatible"][:1], dtfix.PI5_PRODUCER, dtfix.PI5_CONSUMER,
                                            i2s=dtfix.PI5_CONSUMER), fw=True)
        self.fails("firmware", "is not the block that drives the clocks")

    def test_the_driver_loader_before_the_daemon(self):
        self.rm(payload.DROPIN + "25-wm8960.conf")
        self.fails("daemon", "25-wm8960.conf lacks 'After=wm8960-soundcard.service'")

    def test_the_driver_for_the_kernel_of_the_board(self):
        k = "6.18.65+rpt-rpi-" + self.row["kernel"]
        self.rm("lib/modules/%s/updates" % k)
        self.fails("driver", k)


class Pi4Ti(TiImage, Image):
    target = "pi4-ti"


class Pi5Ti(TiImage, Image):
    target = "pi5-ti"


class Pi4Wm8960(WmImage, Image):
    target = "pi4-wm8960"


class Pi5Wm8960(WmImage, Image):
    target = "pi5-wm8960"


class Zero2wWm8960(WmImage, Image):
    target = "zero2w-wm8960"

    def test_compute_module_zero_also_reads_pi02(self):
        self.put("config.txt", self.config_txt().replace("[board-type=0x12]\n", ""), fw=True)
        self.fails("firmware", "a cm0 board takes dtoverlay=wm8960-soundcard too")

    def test_a_shared_soc_does_not_identify_the_board(self):
        name = self.row["dtbs"][0]
        self.put(name + ".dtb", dtfix.board(("raspberrypi,3-model-b", "brcm,bcm2837"), dtfix.PI4_I2S, dtfix.PI4_I2S), fw=True)
        self.fails("firmware", "%s.dtb says it is ['raspberrypi,3-model-b'" % name)


class AmbeImage:
    """An image that asked for the vocoder plugin (SMARTSPOT_VOCODER=mbelib-neo): public, and with it."""
    vocoder = "mbelib-neo"

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks(plugin_sha256=PLUGIN_SUM).run(out), 0, out.getvalue())
        self.assertIn("vocoder: the plugin", out.getvalue())

    def test_without_a_digest_to_compare_with(self):
        self.fails("vocoder", "no digest was given")

    def test_judged_as_an_image_without_the_vocoder(self):
        c = self.checks(vocoder="none", plugin_sha256=PLUGIN_SUM)
        self.assertIn(payload.PLUGIN + ": a speech codec", c.check_not_for_handing_out())
        self.assertIn("did not ask for one", "\n".join(c.check_vocoder()))

    def test_another_plugin_than_the_one_of_the_manifest(self):
        self.put(payload.PLUGIN, PLUGIN_BYTES + b"x")
        self.fails("vocoder", "is not the plugin of the manifest", plugin_sha256=PLUGIN_SUM)

    def test_the_notice_and_the_licences(self):
        for n in AMBE_DOCS:
            with self.subTest(n):
                self.rm("usr/share/doc/smartspot/" + n)
                self.fails("vocoder", n + " is not there", plugin_sha256=PLUGIN_SUM)
                self.put("usr/share/doc/smartspot/" + n, "text\n")
        self.fails("vocoder", "VOCODER-NOTICE.md is not the one of this source tree", plugin_sha256=PLUGIN_SUM)

    def test_it_does_not_call_itself_a_bench_image(self):
        self.put("usr/share/doc/smartspot/PRIVATE-BENCH.md", "text\n")
        self.fails("vocoder", "says it is a private bench image", plugin_sha256=PLUGIN_SUM)

    def test_codec_source_is_not_in_it(self):
        self.put("usr/local/src/smartspot-vocoder/mbelib-neo/src/ambe/ambe3600x2450_enc.c", "int x;\n")
        c = self.checks(plugin_sha256=PLUGIN_SUM)
        self.assertTrue(c.check_not_for_handing_out())
        self.assertIn("usr/local/src/smartspot-vocoder: codec source in the image", c.check_vocoder())


class Pi4TiAmbe(AmbeImage, Image):
    target = "pi4-ti"


class Pi5TiAmbe(AmbeImage, Image):
    target = "pi5-ti"


class Pi4Wm8960Ambe(AmbeImage, Image):
    target = "pi4-wm8960"


class Pi5Wm8960Ambe(AmbeImage, Image):
    target = "pi5-wm8960"


class Zero2wWm8960Ambe(AmbeImage, Image):
    target = "zero2w-wm8960"


class Pi4TiAmbeKristin(Image):
    """A TEST image that asked for the voice (SMARTSPOT_VOICE=kristin): pi4-ti with the vocoder plugin, Piper as its pinned archive
    unpacks, and en_US-kristin-medium, spoken with. Piper's files and the voice are stand-ins, pinned as such for these tests; the
    real pins and the real list of Piper's files are looked at in test_the_real_pins_and_the_list_of_piper."""
    target = "pi4-ti"
    vocoder = "mbelib-neo"
    voice = "kristin"

    def setUp(self):
        files = payload.PIPER_FILES
        payload.PIPER_FILES = PIPER_TEST_FILES
        self.addCleanup(setattr, payload, "PIPER_FILES", files)
        super().setUp()
        payload.PINS = dict(payload.PINS, **VOICE_TEST_PINS)        # Image.setUp's clean-up puts the real ones back

    def good(self):
        super().good()
        for path, (data, mode) in PIPER_STANDIN.items():
            self.put(path, data, mode)
        for path, target in PIPER_LINKS.items():
            self.link(path, target)
        for path, data in VOICE_STANDIN.items():
            self.put(path, data)
        for dirpath, _dirs, _files in os.walk(self.root + "/" + payload.PIPER_DIR):
            os.chmod(dirpath, 0o755)
        self.speak(payload.TTS_KRISTIN)

    def checks(self, **kw):
        kw.setdefault("plugin_sha256", PLUGIN_SUM)
        return super().checks(**kw)

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks().run(out), 0, out.getvalue())
        self.assertIn("\n%d checks, 0 failed (profile: public, target: pi4-ti, vocoder: the plugin, voice: kristin)\n"
                      % len(self.checks().names()), out.getvalue())
        self.assertIn("ok    the voice", out.getvalue())

    def test_another_model_as_the_voice(self):
        for data in (b"en_US-lessac-low (a stand-in)", VOICE_STANDIN["opt/piper/voice.onnx"] + b"\0"):
            with self.subTest(data):
                self.put("opt/piper/voice.onnx", data)
                self.fails("voice", "opt/piper/voice.onnx is not en_US-kristin-medium's (pins.conf)")
        self.rm("opt/piper/voice.onnx")
        self.put("opt/piper/en_US-kristin-medium.onnx", VOICE_STANDIN["opt/piper/voice.onnx"])
        self.link("opt/piper/voice.onnx", "en_US-kristin-medium.onnx")
        self.fails("voice", "opt/piper/en_US-kristin-medium.onnx: a voice model that is not part of Piper")

    def test_the_settings_or_the_card_of_another_voice(self):
        self.put("opt/piper/voice.onnx.json", b'{"dataset": "lessac"}\n')
        self.fails("voice", "opt/piper/voice.onnx.json is not en_US-kristin-medium's (pins.conf)")
        self.put("opt/piper/voice.onnx.json", VOICE_STANDIN["opt/piper/voice.onnx.json"])
        card = "usr/share/doc/smartspot/voice/MODEL_CARD"
        self.put(card, "# Model card for lessac (low)\n")
        self.fails("voice", card + " is not the voice's card of pins.conf")
        self.rm(card)
        self.fails("voice", card + " is not there")

    def test_another_model_beside_it(self):
        for path in ("opt/piper/en_US-amy-low.onnx", "opt/piper/espeak-ng-data/voice.onnx.json", "opt/piper/lessac.txt"):
            with self.subTest(path):
                self.put(path, "model")
                self.fails("voice", path + ": a voice model that is not part of Piper 2023.11.14-2")
                self.rm(path)
        self.put("opt/piper/notes.txt", "text")
        self.fails("voice", "opt/piper/notes.txt: something that is not part of Piper 2023.11.14-2 or of the voice")

    def test_other_voices_anywhere_else(self):
        """No other model anywhere, and Lessac, Amy and Ryan by their names whatever they are."""
        for path, word in (("usr/share/voices/en_US-lessac-medium.onnx", "a voice model or Piper"),
                           ("var/lib/smartspot/voice.onnx", "a voice model or Piper"),
                           ("usr/local/share/en_US-amy-low.onnx.json", "a voice model or Piper"),
                           ("usr/local/share/en_US-ryan-high.tar.gz", "a voice no image may have"),
                           ("usr/share/doc/smartspot/voice/en_US-amy-medium.md", "a voice no image may have")):
            with self.subTest(path):
                self.put(path, "model")
                self.fails("not_for_handing_out", path + ": " + word)
                self.rm(path)

    def test_the_program_is_the_pinned_one(self):
        self.put("opt/piper/piper", ELF + b"another Piper", 0o755)
        self.fails("voice", "opt/piper/piper is not Piper 2023.11.14-2's (image/voice/)")
        self.put("opt/piper/piper", PIPER_STANDIN["opt/piper/piper"][0], 0o755)
        self.rm("opt/piper/espeak-ng-data/en_dict")
        self.fails("voice", "opt/piper/espeak-ng-data/en_dict is not there")

    def test_a_link_of_piper_elsewhere(self):
        self.link("opt/piper/libonnxruntime.so", "/usr/lib/aarch64-linux-gnu/libonnxruntime.so")
        self.fails("voice", "opt/piper/libonnxruntime.so is not Piper 2023.11.14-2's")
        self.rm("opt/piper/libonnxruntime.so")
        self.put("opt/piper/libonnxruntime.so", PIPER_STANDIN["opt/piper/libonnxruntime.so.1.14.1"][0])
        self.fails("voice", "opt/piper/libonnxruntime.so is not Piper 2023.11.14-2's")

    def test_root_s_and_nobody_else_s_to_change(self):
        for path, mode in (("opt/piper/piper", 0o775), ("opt/piper/piper", 0o644), ("opt/piper/voice.onnx", 0o666),
                           ("opt/piper/espeak-ng-data", 0o775), ("opt/piper", 0o777)):
            with self.subTest(path=path, mode=mode):
                was = stat.S_IMODE(os.lstat(self.tree.p(path)).st_mode)
                os.chmod(self.tree.p(path), mode)
                self.fails("voice", "%s: owner 0:0 mode %o" % (path, mode))
                os.chmod(self.tree.p(path), was)
        self.tree.owners["opt/piper/voice.onnx"] = (999, 990)
        self.fails("voice", "opt/piper/voice.onnx: owner 999:990 mode 644")

    def test_what_the_daemon_speaks_with(self):
        for command in (None, "", "/usr/bin/pico2wave -w {wav}", payload.TTS_KRISTIN.replace("1.3", "1.0"),
                        payload.TTS_KRISTIN.replace("voice.onnx", "en_US-lessac-low.onnx"), payload.TTS_KRISTIN + "\ntts_cmd = "):
            with self.subTest(command):
                self.speak(command)
                self.fails("voice", "[audio] tts_cmd is")

    def test_announcements_in_morse(self):
        for mode in ("cw", None, "voice\nannounce_mode = cw"):
            with self.subTest(mode):
                self.speak(payload.TTS_KRISTIN, mode)
                self.fails("voice", "announce_mode")

    def test_pico2wave_beside_it(self):
        self.put("usr/bin/pico2wave", ELF, 0o755)
        self.fails("voice", "pico2wave is in the image beside the voice")
        self.rm("usr/bin/pico2wave")
        self.put("var/lib/dpkg/status", self.tree.read("var/lib/dpkg/status")
                 + "\nPackage: libttspico-utils\nStatus: install ok installed\nArchitecture: arm64\nVersion: 1.0+git20130326-14\n")
        self.fails("voice", "pico2wave is in the image beside the voice")

    def test_without_piper(self):
        self.rm("opt/piper")
        self.fails("voice", "without Piper")
        self.put("opt/piper", "a file")
        self.fails("voice", "without Piper")

    def test_nothing_to_compare_piper_with(self):
        payload.PIPER_FILES = {}
        self.fails("voice", "image/voice/ has no list of what Piper unpacks to")

    def test_judged_as_an_image_without_a_voice(self):
        c = self.checks(voice="none")
        self.assertIn("opt/piper is in the image", c.check_not_for_handing_out())
        self.assertIn("opt/piper/voice.onnx: a voice model or Piper", c.check_not_for_handing_out())
        self.assertIn("[audio] tts_cmd names a program that is not in the image", c.check_daemon())
        self.assertIn("did not ask for one", "\n".join(c.check_voice()))
        self.assertNotIn("voice:", payload.scope("public", "pi4-ti", True))

    def test_judged_as_the_image_of_pico2wave(self):
        c = self.checks(voice="pico")
        self.assertIn("opt/piper is in the image", c.check_not_for_handing_out())
        self.assertIn("opt/piper/voice.onnx: a voice model or Piper", c.check_not_for_handing_out())
        said = "\n".join(c.check_voice())
        for word in ("[audio] tts_cmd is %s, not empty" % payload.TTS_KRISTIN, "the package libttspico-utils is not installed",
                     "usr/bin/pico2wave is not there as a program", "the card of a voice, in an image that did not ask for one"):
            self.assertIn(word, said)

    def test_what_is_not_a_voice(self):
        for voice in ("lessac", "amy", "ryan", "Kristin", "", "en_US-kristin-medium", "Pico", "pico2wave", "en-GB", "pico en-US"):
            with self.subTest(voice):
                self.assertRaises(ValueError, self.checks, voice=voice)

    def test_the_real_pins_and_the_list_of_piper(self):
        """pins.conf has the voice as it was handed over; Piper is what bootstrap.sh pins (2023.11.14-2, aarch64), as image/voice/
        lists it: its program, nothing that is a voice, and nothing outside opt/piper."""
        self.assertEqual(pin("PIN_KRISTIN_ONNX_SHA256"), "5849957f929cbf720c258f8458692d6103fff2f0e3d3b19c8259474bb06a18d4")
        self.assertEqual(pin("PIN_KRISTIN_JSON_SHA256"), "5681426d4aead22195de70531eeeeddb46493cfaffc5764b2ea3db73428b651c")
        self.assertEqual(pin("PIN_KRISTIN_CARD_SHA256"), "8c181b1d5f7d8152b914faab941fcbe6b8f0495e63e5189d6f27b8c68c8393fc")
        with open(os.path.join(SRC, "bootstrap.sh"), encoding="utf-8") as f:
            boot = dict(re.findall(r"(?m)^(PIPER_URL|PIPER_SHA256)=(\S+)$", f.read()))
        self.assertEqual((pin("PIN_PIPER_URL"), pin("PIN_PIPER_SHA256")), (boot["PIPER_URL"], boot["PIPER_SHA256"]))
        self.assertIn("/2023.11.14-2/piper_linux_aarch64.tar.gz", pin("PIN_PIPER_URL"))
        real = payload._piper_files()
        self.assertEqual(len(real), 367)
        self.assertEqual(real["opt/piper/piper"], ("file", "0c44a6360a21367b5d03b8656c3e274f4de715f6533245d8c1f17c242631912b"))
        self.assertEqual(real["opt/piper/libonnxruntime.so"], ("link", "libonnxruntime.so.1.14.1"))
        for path in real:
            low = path.lower()
            self.assertTrue(path.startswith("opt/piper/") and ".." not in path.split("/"), path)
            self.assertFalse(low.endswith((".onnx", ".onnx.json")) or "lessac" in low or payload.OTHER_VOICE.search(low), path)
        self.assertFalse({p for p, _ in payload.VOICE_PINS} & set(real))

    def test_the_command_of_customize_and_of_the_example(self):
        self.assertEqual(payload.TTS_KRISTIN, "/opt/piper/piper -m /opt/piper/voice.onnx --length_scale 1.3 -f {wav}")
        with open(os.path.join(SRC, "image/customize.sh"), encoding="utf-8") as f:
            self.assertEqual(re.findall(r'TTS_CMD="(/[^"]*)"', f.read()), [payload.TTS_KRISTIN])
        with open(os.path.join(SRC, "config/smartspotd.conf.example"), encoding="utf-8") as f:
            self.assertIn("#     tts_cmd = %s\n" % payload.TTS_KRISTIN, f.read())
        self.assertLess(len(payload.TTS_KRISTIN), 256)             # what the daemon's [audio] tts_cmd holds

    def test_the_last_words(self):
        self.assertEqual(payload.scope("public", "pi4-ti", True), "(profile: public, target: pi4-ti, vocoder: the plugin)")
        self.assertEqual(payload.scope("public", "pi4-ti", True, "kristin"),
                         "(profile: public, target: pi4-ti, vocoder: the plugin, voice: kristin)")


class Pi4TiAmbePico(Image):
    """An image with pico2wave (SMARTSPOT_PICO=1, as every image of a release, or a TEST image that asked for it): pi4-ti with the vocoder plugin, pico2wave from its package with
    its en-US data, and [audio] tts_cmd empty, so that the daemon speaks with its own command, pico2wave -l en-US. No Piper, no
    voice model. The packages and files are stand-ins (PICO_STANZAS, PICO_STANDIN, DAEMON_PICO)."""
    target = "pi4-ti"
    vocoder = "mbelib-neo"
    voice = "pico"

    def good(self):
        super().good()
        self.put("var/lib/dpkg/status", self.tree.read("var/lib/dpkg/status") + PICO_STANZAS)
        for path, (data, mode) in PICO_STANDIN.items():
            self.put(path, data, mode)
        self.put(payload.DAEMON, DAEMON_PICO, 0o755)
        self.speak("")

    def checks(self, **kw):
        kw.setdefault("plugin_sha256", PLUGIN_SUM)
        return super().checks(**kw)

    def test_it_passes_as_what_it_is(self):
        out = io.StringIO()
        self.assertEqual(self.checks().run(out), 0, out.getvalue())
        self.assertIn("\n%d checks, 0 failed (profile: public, target: pi4-ti, vocoder: the plugin, voice: pico)\n"
                      % len(self.checks().names()), out.getvalue())
        self.assertIn("ok    the voice", out.getvalue())

    def test_without_pico2wave(self):
        status = self.tree.read("var/lib/dpkg/status")
        self.put("var/lib/dpkg/status", status.replace(PICO_STANZAS.split("\n\n", 1)[0] + "\n\n", ""))
        self.fails("voice", "the package libttspico-utils is not installed: no pico2wave, in an image that asked for it")
        self.put("var/lib/dpkg/status", status)
        os.chmod(self.tree.p("usr/bin/pico2wave"), 0o644)
        self.fails("voice", "usr/bin/pico2wave is not there as a program")
        self.rm("usr/bin/pico2wave")
        self.fails("voice", "usr/bin/pico2wave is not there as a program")
        os.makedirs(self.tree.p("usr/bin/pico2wave"), 0o755)
        self.fails("voice", "usr/bin/pico2wave is not there as a program")

    def test_without_its_en_us_data(self):
        for path in payload.PICO_EN_US:
            with self.subTest(path):
                self.rm(path)
                self.fails("voice", path + " is not there: pico2wave -l en-US has nothing to speak with")
                self.put(path, PICO_STANDIN[path][0])

    def test_what_the_daemon_speaks_with(self):
        """[audio] tts_cmd empty and nothing else: a command, even pico2wave's own or another language's, is what it would speak with."""
        for command in (None, payload.TTS_PICO, payload.TTS_PICO.replace("en-US", "en-GB"), payload.TTS_KRISTIN, "\ntts_cmd = ",
                        "\ntts_cmd = espeak-ng -w {wav} {text}"):
            with self.subTest(command):
                self.speak(command)
                self.fails("voice", "[audio] tts_cmd is")

    def test_announcements_in_morse(self):
        for mode in ("cw", None, "voice\nannounce_mode = cw"):
            with self.subTest(mode):
                self.speak("", mode)
                self.fails("voice", "announce_mode")

    def test_the_daemon_s_own_command(self):
        """en-US, as src/announce.c has it: a daemon that would speak another language, or that has no such command, fails."""
        for data in (DAEMON_PICO.replace(b"en-US", b"en-GB"), DAEMON_PICO.replace(b"{text}\0", b"{text} \0"), ELF):
            with self.subTest(data):
                self.put(payload.DAEMON, data, 0o755)
                self.fails("voice", "usr/local/sbin/smartspotd does not speak with pico2wave -l en-US -w {wav} {text} when [audio] tts_cmd is empty")

    def test_no_piper_and_no_voice_model(self):
        """pico2wave is what speaks: no Piper and no voice model beside it, Kristin's no more than Lessac's, Amy's or Ryan's."""
        for path, top, check, word in (
                ("opt/piper/voice.onnx", "opt/piper", "not_for_handing_out", "opt/piper is in the image"),
                ("opt/piper/piper", "opt/piper", "not_for_handing_out", "opt/piper/piper: a voice model or Piper"),
                ("usr/share/voices/en_US-kristin-medium.onnx", "usr/share/voices", "not_for_handing_out", "a voice model or Piper"),
                ("usr/local/share/en_US-lessac-low.onnx.json", "usr/local/share", "not_for_handing_out", "a voice model or Piper"),
                ("usr/local/share/en_US-ryan-high.tar.gz", "usr/local/share", "not_for_handing_out", "a voice no image may have"),
                ("usr/share/doc/smartspot/voice/MODEL_CARD", "usr/share/doc/smartspot/voice", "voice", "the card of a voice")):
            with self.subTest(path):
                self.put(path, "model")
                self.fails(check, word)
                self.rm(top)

    def test_judged_as_another_image(self):
        """Judged as an image without a voice, or as one with Piper and Kristin, the same tree fails: that is not what speaks."""
        self.fails("voice", "pico2wave is in the image (libttspico-utils and usr/bin/pico2wave), which did not ask for it", voice="none")
        self.fails("voice", "pico2wave is in the image beside the voice", voice="kristin")

    def test_the_command_of_the_daemon_of_customize_and_of_the_example(self):
        """The command looked for is the daemon's own (src/announce.c), the one customize.sh insists on and speaks with, and the example's."""
        self.assertEqual(payload.TTS_PICO, "pico2wave -l en-US -w {wav} {text}")
        with open(os.path.join(SRC, "src/announce.c"), encoding="utf-8") as f:
            self.assertEqual(re.findall(r'"(pico2wave [^"]*)"', f.read()), [payload.TTS_PICO])
        with open(os.path.join(SRC, "image/customize.sh"), encoding="utf-8") as f:
            self.assertEqual(re.findall(r'\[ "\$own" = "([^"]*)" \]', f.read()), [payload.TTS_PICO])
        with open(os.path.join(SRC, "config/smartspotd.conf.example"), encoding="utf-8") as f:
            self.assertIn(payload.TTS_PICO + "\n", f.read())
        self.assertEqual(DAEMON_PICO.count(payload.TTS_PICO.encode() + b"\0"), 1)

    def test_the_last_words(self):
        self.assertEqual(payload.scope("public", "pi4-ti", True, "pico"),
                         "(profile: public, target: pi4-ti, vocoder: the plugin, voice: pico)")


class LegacyAndTheMatrix(Image):
    def test_a_vocoder_notice_without_a_vocoder(self):
        self.put("usr/share/doc/smartspot/VOCODER-NOTICE.md", "text\n")
        self.fails("vocoder", "the vocoder's notice and no vocoder")

    def test_the_legacy_image_has_no_gate(self):
        self.put(payload.DROPIN + "20-audio.conf", "[Service]\n" + payload.GATE + "\n")
        self.fails("daemon", "the legacy image has the board and sound card gate")
        self.rm(payload.DROPIN + "20-audio.conf")
        self.put(payload.HARDWARE, "target=pi4-ti\n")
        self.assertTrue(self.checks().check_hardware())

    def test_the_legacy_overlay_on_some_boards_only(self):
        self.put("config.txt", self.BASE_CONFIG + "[pi4]\ndtoverlay=wm8960-soundcard\n[all]\n", fw=True)
        self.fails("firmware", "does not take exactly the WM8960 overlay")

    def test_the_legacy_overlay_is_the_pinned_one(self):
        self.put("overlays/wm8960-soundcard.dtbo", WM_DTBO + b"\0\0\0\0", fw=True)
        self.fails("firmware", "is not the pinned one")

    def test_what_is_not_a_target_or_a_vocoder(self):
        for kw in ({"target": "pi3-ti"}, {"target": "pi4"}, {"vocoder": "op25"}, {"vocoder": "mbelib-neo"},
                   {"profile": "bench", "target": "pi4-ti", "vocoder": "mbelib-neo"}):
            with self.subTest(kw):
                self.assertRaises(ValueError, self.checks, **kw)

    def test_the_matrix_as_the_checks_read_it(self):
        self.assertEqual(list(payload.TARGETS), ["pi4-ti", "pi5-ti", "pi4-wm8960", "pi5-wm8960", "zero2w-wm8960"])
        for t, r in payload.TARGETS.items():
            board, codec = t.split("-")
            if board == "zero2w":
                board = "pi02"
            self.assertEqual((r["board"], r["codec"]), (board, codec))
            self.assertEqual(r["card"], {"ti": "audiosensepi", "wm8960": "wm8960soundcard"}[codec])
            self.assertEqual(r["overlay"], {"ti": "smartspot-ti-aic3204", "wm8960": "wm8960-soundcard"}[codec])
            self.assertEqual(r["kernel"], {"pi4": "v8", "pi5": "2712", "pi02": "v8"}[board])
            self.assertEqual(r["dtbs"], {"pi4": ["bcm2711-rpi-4-b"],
                                         "pi5": ["bcm2712-rpi-5-b", "bcm2712d0-rpi-5-b", "bcm2712-d-rpi-5-b"],
                                         "pi02": ["bcm2710-rpi-zero-2-w", "bcm2710-rpi-zero-2"]}[board])
            self.assertEqual(r["compatible"], {"pi4": ["raspberrypi,4-model-b"],
                                               "pi5": ["raspberrypi,5-model-b", "raspberrypi,5-model-b-d0"],
                                               "pi02": ["raspberrypi,model-zero-2-w", "brcm,bcm2837"]}[board])


class ConfigFilters(unittest.TestCase):
    """config.txt as the firmware reads it, for one kind of board (payload.effective)."""
    TEXT = "a=1\n[pi4]\nb=1\n[pi5]\nc=1\n[all]\nd=1\n[cm4]\ne=1\n[HDMI:0]\nf=1\n[all]\n# g=1\n  h=1  \n[none]\ni=1\n[all]\nj=1\n"

    def test_what_each_board_takes(self):
        for kind, take in (("pi4", ["a=1", "b=1", "d=1", "h=1", "j=1"]), ("pi400", ["a=1", "b=1", "d=1", "h=1", "j=1"]),
                           ("cm4", ["a=1", "b=1", "d=1", "e=1", "h=1", "j=1"]), ("pi5", ["a=1", "c=1", "d=1", "h=1", "j=1"]),
                           ("cm5", ["a=1", "c=1", "d=1", "h=1", "j=1"]), ("pi02", ["a=1", "d=1", "h=1", "j=1"])):
            with self.subTest(kind):
                self.assertEqual(payload.effective(self.TEXT, kind)[0], take)

    def test_what_cannot_be_told_from_here(self):
        self.assertEqual(payload.effective(self.TEXT, "cm4")[1], ["f=1", "i=1"])
        self.assertEqual(payload.effective(self.TEXT, "pi4")[1], ["i=1"])        # f=1 is under [cm4] as well
        self.assertEqual(payload.effective("[pi9]\nx=1\n", "pi5"), ([], ["x=1"]))


class Fdt(unittest.TestCase):
    """image/checks/fdt.py: the device trees, read without dtc."""

    def test_written_and_read_back(self):
        tree = payload.fdt.parse(TI_DTBO)
        node = tree.find(dtfix.TI_CODEC)
        self.assertEqual(payload.fdt.strings(node.props["compatible"]), ["ti,tlv320aic32x4"])
        self.assertEqual(payload.fdt.cells(node.props["reset-gpios"]), [dtfix.PH, 26, 1])
        self.assertEqual(sorted(payload.fdt.fixups(tree)), ["gpio", "i2c1", "i2s_clk_consumer", "sound", "vdd_3v3_reg"])
        self.assertEqual([p for p, _ in tree.walk()][:3], ["/", "/fragment@0", "/fragment@0/__overlay__"])
        self.assertIsNone(tree.find("/nothing/here"))

    def test_an_overlay_and_a_board(self):
        ti, pi5 = payload.fdt.parse(TI_DTBO), payload.fdt.parse(dtfix.BOARDS["bcm2712-rpi-5-b"])
        self.assertEqual(payload.fdt.unresolved(ti, pi5), [])
        self.assertEqual(payload.fdt.symbols(pi5)["i2s_clk_consumer"], dtfix.PI5_CONSUMER)
        bare = payload.fdt.parse(dtfix.board(("x",), "/a", "/b", drop=("gpio", "sound")))
        self.assertEqual(payload.fdt.unresolved(ti, bare), ["gpio", "sound"])

    def test_what_is_no_device_tree(self):
        for data in (b"", b"\xd0\x0d\xfe\xed" + b"\0" * 36, b"dtbo" * 20, TI_DTBO[:60]):
            with self.subTest(data[:8]):
                self.assertRaises(ValueError, payload.fdt.parse, data)
        self.assertRaises(ValueError, payload.fdt.cells, b"\0\0\0")


class Parsing(unittest.TestCase):
    def test_the_configuration_is_read_as_the_daemon_reads_it(self):
        self.assertEqual(payload.conf_get(CONF, "node", "callsign"), "N0CALL")
        self.assertEqual(payload.conf_get(CONF, "control", "password"), "")
        self.assertIsNone(payload.conf_get(CONF, "node", "password"))
        self.assertIsNone(payload.conf_get(CONF, "nothing", "x"))

    def test_the_command_line(self):
        err, sys.stderr = sys.stderr, io.StringIO()
        try:
            self.assertEqual(payload.main([]), 2)
            self.assertEqual(payload.main(["--root", "/x", "--firmware", "/y", "--profile", "other"]), 2)
            self.assertIn("payload.py --root DIR", sys.stderr.getvalue())
        finally:
            sys.stderr = err


if __name__ == "__main__":
    unittest.main(verbosity=1)
