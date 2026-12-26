#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What a SmartSPOT image may hold, and what it may not: looked up in the
image itself, not in the scripts that made it.

    payload.py --root DIR --firmware DIR [--profile public|dev|bench] [--diskid HEX]
               [--hostname per-unit|NAME] [--source DIR] [--dev-keys FILE] [--plugin-sha256 HEX]
               [--ti-output-max STEPS] [--target legacy|TARGET] [--vocoder none|mbelib-neo] [--voice none|kristin|pico]

DIR are the two filesystems of a finished image, opened read-only (image/verify
does that). One line per check: "ok" or "FAIL" with what was found. Exit
status 1 when a check fails.

The point of most checks: an image is copied onto many cards, so nothing that
has to differ from unit to unit, and nothing that lets somebody in, may be in
it. profile "public" is the image for everybody. "dev" is the one that lets
its maker in (build.sh, SMARTSPOT_PROFILE=dev); it has to say so, and is never
accepted as a public one. "bench" is the private bench image: as closed as
the public one, and with the software vocoder plugin in it. It has to say what
it is, to hold exactly the plugin whose digest is given (--plugin-sha256, from
its manifest), and is never accepted as a public one either.

--target is the board and sound card the image was made for (image/targets.conf;
"legacy", the default, is the WM8960 for every board): its overlay, under that
board's filter only, the pinned bytes, fitting every device tree of that board,
and its sound card's set-up and gate. --vocoder mbelib-neo is an image that asked
for the software vocoder plugin (SMARTSPOT_VOCODER): it has to hold exactly the
one whose digest is given, with its notice and the six licence files of the
codec's two trees, and is not a bench image. The images of version 1.1.0 are
the five targets, each with the plugin (-ambe, --vocoder mbelib-neo). Without
it (-nocodec, --vocoder none, no speech codec at all) is a test build only,
made when asked for; no release is.

--voice kristin is a TEST image that asked for spoken announcements (SMARTSPOT_VOICE):
Piper exactly as its pinned archive unpacks (image/voice/), the public-domain voice
en_US-kristin-medium beside it with the digests of pins.conf, and the daemon's
[audio] tts_cmd speaking with them. Without it no image may hold Piper or any voice
model, and no image ever holds another voice (Lessac, Amy, Ryan or any other).
--voice pico is an image built with SMARTSPOT_PICO=1 (every image of a release, and
a TEST image that asked for it): pico2wave and its en-US data installed, [audio]
tts_cmd empty, and the daemon's own command for that case pico2wave -l en-US; no
Piper and no voice model either. Without it pico2wave is in no image.

Reads only. Starts nothing.
"""
import hashlib
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))     # -I: fdt.py and initramfs.py are next to this file
import fdt  # noqa: E402  pylint: disable=wrong-import-position
import initramfs  # noqa: E402  pylint: disable=wrong-import-position

# A key, not the words: programs that read keys carry the first line as text. A key has a body.
PRIVATE = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n(?:[A-Za-z0-9-]+: [^\n]*\r?\n|\r?\n)*[A-Za-z0-9+/=]{40,}\r?\n")
SECRET_WORDS = (b"tskey-auth-", b"tskey-client-", b"tskey-api-")
# Software speech codecs for digital voice (AMBE, IMBE): in no image that did not ask for one. The five -ambe
# images of 1.1.0 (--vocoder mbelib-neo) and the private bench image hold exactly the plugin of their manifest,
# with its notice and licences (check_vocoder); whether such an image may be handed out, and where, is no
# check of an image: image/release/gates.conf.
CODEC = re.compile(r"(mbelib|libmbe|mbevocoder|mbe_vocoder|md380[-_]?(vocoder|emu)|imbe[-_]?vocoder|libambe|ambe[-_]?(server|vocoder|codec)|op25[-_]?(ambe|imbe)|dsd[-_]?fme?$)")
# Source files of a codec (mbelib-neo, pffft): never in an image, not even the private bench one.
CODEC_SOURCE = re.compile(r"(ambe3600x24\d\d|imbe7[12]00x4400|ambe_encoder|mbe_encoder|pffft(_common)?)[\w.-]*\.(c|cc|cpp|h)$")
OP25 = re.compile(r"(^|lib|[^a-z])op25")      # the other encoder that was tried: in no image
# The vocoder plugin of an -ambe or private bench image, and where the daemon looks for it.
PLUGIN = "usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so"
PLUGIN_PIN = b"arancormonk/mbelib-neo v2.6.15 ee5c8c3434079a4d8c892751b6ac18758df09eb5"
# The project's repository: the one GitHub address a SmartSPOT unit of an image may name.
PUBLIC_REPO = "https://github.com/Guru-RF/SmartSPOT"
# Files of this project that have the codec's name in theirs and hold none of it: the adapter
# between the daemon and the library, and the two lists of digests of the library's files.
ADAPTER_SOURCE = ("opt/smartspot/contrib/vocoder-plugins/mbelib-neo/mbelib_neo_plugin.c",
                  "opt/smartspot/contrib/vocoder-plugins/mbelib-neo/mbelib-neo-ee5c8c34.sha256",
                  "opt/smartspot/contrib/vocoder-plugins/mbelib-neo/pffft-neo-fd97fd63.sha256")
CODEC_DIRS_OK = ("opt/smartspot/contrib/vocoder-plugins/mbelib-neo",
                 "usr/share/doc/smartspot/vocoder-LICENSES/mbelib-neo", "usr/share/doc/smartspot/vocoder-LICENSES/pffft-neo")
SCAN_MAX = 8 * 1024 * 1024          # a key is small; larger files are read up to here
# What an image speaks with (--voice). kristin only in a TEST image that asked for it; pico in every image of a release and in
# a TEST image that asked for it; and neither in any other image:
#   kristin (SMARTSPOT_VOICE=kristin): Piper in PIPER_DIR as its pinned archive unpacks (PIPER_FILES, below), the voice and its
#           card with the digests of pins.conf, and the command the daemon speaks with ([audio] tts_cmd: the text on stdin,
#           {wav} the file Piper writes);
#   pico    (SMARTSPOT_PICO=1): pico2wave from its package (Debian non-free) with the data of its language (libttspico-data), and
#           [audio] tts_cmd empty, so that the daemon speaks with its own command (TTS_PICO, as in src/announce.c).
# none: neither of them; the announcements go out as CW.
VOICES = ("none", "kristin", "pico")
TTS_PICO = "pico2wave -l en-US -w {wav} {text}"
PICO_PACKAGE, PICO_PROGRAM = "libttspico-utils", "usr/bin/pico2wave"
PICO_EN_US = ("usr/share/pico/lang/en-US_ta.bin", "usr/share/pico/lang/en-US_lh0_sg.bin")
DAEMON = "usr/local/sbin/smartspotd"
PIPER_DIR = "opt/piper"
VOICE_PINS = (("opt/piper/voice.onnx", "PIN_KRISTIN_ONNX_SHA256"), ("opt/piper/voice.onnx.json", "PIN_KRISTIN_JSON_SHA256"),
              ("usr/share/doc/smartspot/voice/MODEL_CARD", "PIN_KRISTIN_CARD_SHA256"))
TTS_KRISTIN = "/opt/piper/piper -m /opt/piper/voice.onnx --length_scale 1.3 -f {wav}"
# Voices no image may have, by their names wherever they are (a model is caught as .onnx anyway): en_US-lessac-*, en_US-amy-*
# (a fine-tune of Lessac) and en_US-ryan-* (CC BY-NC-SA), as Piper names its voices: <name>-<quality>.
OTHER_VOICE = re.compile(r"(^|[^a-z0-9])(lessac|amy|ryan)[-_](x_low|low|medium|high)([^a-z0-9]|$)")

# Private keys that every Debian system has: published test keys inside packages. One counts as
# such only when it is in a file of a package and that file is what the package installed (the
# checksum dpkg keeps), or is the compiled form Python made of such a file. Every line has its reason.
PRIVATE_OK = (
    # (path pattern, why)
    (r"usr/lib/python3[^/]*/test/", "test data of the Python standard library"),
    (r"usr/lib/python3/dist-packages/Cryptodome/SelfTest/", "test vectors of pycryptodome"),
    (r"usr/lib/[^/]+/libgnutls\.so\.", "the key GnuTLS tests itself with"),
)

ENABLED_PUBLIC = ("smartspot-setup.service", "smartspot-provision.service", "smartspot-hostkeys.service",
                  "smartspot-update-recover.service", "smartspotd.service", "wm8960-soundcard.service", "NetworkManager.service", "avahi-daemon.service")
NEVER_ENABLED = ("smartspot-setup-dns.service", "smartspot-setup-portal.service", "smartspot-setup-lan.service",
                 "tailscaled.service",
                 "smartspot-firstboot.service")
SETUP_BIN = ("smartspot-helper", "smartspot-setupd", "smartspot-portal", "smartspot-provision", "smartspot-ready", "smartspot-hostname",
             "smartspot-audio-gate")

# The licence texts next to the vocoder plugin (customize.sh): mbelib-neo's (GPL-2.0-or-later, the ISC of the original
# mbelib), pffft-neo's (GPL-2.0-or-later) and the notice of its PFFFT and FFTPACK parts, which their terms ask to go with the binary.
VOCODER_LICENCES = ("vocoder-LICENSES/mbelib-neo/LICENSE", "vocoder-LICENSES/mbelib-neo/LICENSES/GPL-2.0-or-later.txt",
                    "vocoder-LICENSES/mbelib-neo/LICENSES/ISC.txt", "vocoder-LICENSES/pffft-neo/LICENSE",
                    "vocoder-LICENSES/pffft-neo/third_party/pffft/LICENSE.txt",
                    "vocoder-LICENSES/pffft-neo/third_party/pffft/LicenseRef-PFFFT.txt")

# The images made for one board and one sound card (image/targets.conf, read below), and what goes with each codec.
HARDWARE = "etc/smartspot-image/hardware"
GATE = "ExecCondition=/usr/local/lib/smartspot-setup/bin/smartspot-audio-gate"
DROPIN = "etc/systemd/system/smartspotd.service.d/"
TI_LIB = "usr/local/lib/smartspot-audio"
TI_UNIT = "smartspot-ti-audio.service"
TI_MODULES = ("snd-soc-tlv320aic32x4.ko", "snd-soc-tlv320aic32x4-i2c.ko", "snd-soc-audiosense-pi.ko")
SOUND_OVERLAY = re.compile(r"^dtoverlay=(wm8960-soundcard|smartspot-ti-aic3204|audiosense-pi|i2s-mmap)([,:]|$)")
# The routes of the WM8960 card (Waveshare's wm8960-soundcard.dts at the pinned commit): what the overlay must still say.
WM8960_ROUTING = ["Headphone Jack", "HP_L", "Headphone Jack", "HP_R", "Speaker", "SPK_LP", "Speaker", "SPK_LN",
                  "LINPUT1", "Mic Jack", "LINPUT3", "Mic Jack", "RINPUT1", "Mic Jack", "RINPUT2", "Mic Jack"]
# config.txt filters of one board kind (https://www.raspberrypi.com/documentation/computers/config_txt.html, "Conditional
# filtering"): the model filters a board of that kind matches. A board matches [all] always and [none] never.
MATCHES = {"pi0": {"pi0"}, "pi0w": {"pi0", "pi0w"}, "pi02": {"pi0", "pi0w", "pi02"}, "cm0": {"pi02", "cm0"},
           "pi3": {"pi3"}, "pi4": {"pi4"}, "pi400": {"pi4", "pi400"}, "cm4": {"pi4", "cm4"},
           "cm4s": {"pi4", "cm4s"}, "pi5": {"pi5"}, "pi500": {"pi5", "pi500"}, "cm5": {"pi5", "cm5"}}
MODEL_FILTERS = {"pi0", "pi0w", "pi02", "pi1", "pi2", "pi3", "pi3+", "pi4", "pi400", "pi5", "pi500", "cm0", "cm1", "cm3", "cm3+", "cm4", "cm4s", "cm5"}
# An image built without SMARTSPOT_HOSTNAME (--hostname per-unit): it is called smartspot (TEMPLATE) and carries the note PENDING, and
# smartspot-hostname.service gives every card a name of its own at its first start (setup/smartspot_setup/unitname.py).
PER_UNIT, TEMPLATE = "per-unit", "smartspot"
PENDING = "etc/smartspot-setup/unit-name.pending"
NAME_UNIT = "smartspot-hostname.service"
# Every image is a card that nobody has set up: Shut down… on its first page asks for no setup code until somebody has
# (setup/smartspot_setup/factory.py). The note that says so: root's, 0644, exactly this (written out here as well).
FACTORY = "etc/smartspot-setup/factory-new"
FACTORY_TEXT = ("As the image made it: nobody has set up this unit yet, so Shut down... before signing in needs no setup code. "
                "The setup service takes this note away for good once it is set up.\n")

# A card for the TI codec has none of its levels set, and says so: the setup service then sets the radio defaults once, on the hardware they
# were measured with (setup/smartspot_setup/radio.py, first()). Without the note they would only come from a button on the Radio tab.
LEVELS_NEW = "etc/smartspot-setup/radio-levels-new"

# The screen at the unit (README.md, "A screen and a keyboard at the unit"): the logo while the unit starts, and then the console with the
# setup information or the dashboard. That the programs are in the image shows nothing on a screen: what starts them is looked at here.
SCREEN_WORDS = (
    ("hdmi.py", '"name": dash._text((self.unit.status or {}).get("hostname"), 63)', "the dashboard on the screen is not given the unit's name"),
    ("hdmiview.py", "name = _head_name(name, ", "the dashboard on the screen does not show the unit's name beside SmartSPOT"),
    ("daemon.py", '"wifi": self._wifi_now()', "the setup service does not say what the Wi-Fi does"),
    ("hdmi.py", '"wifi": {"state": dash._text(wifi.get("state"), 16)', "the screen is not given what the Wi-Fi does"),
    ("hdmiview.py", 'wifi = wifi_line(f["wifi"], ', "the setup information on the screen does not say what the Wi-Fi does"),
)
SCREEN_UNITS = {"smartspot-hdmi.service": "multi-user.target.wants", "smartspot-hdmi-access.socket": "sockets.target.wants",
                "smartspot-hdmi-access@.service": None}        # the unit: where it is switched on (None: started by its socket only)
SPLASH_WORDS = ("quiet", "splash", "plymouth.ignore-serial-consoles", "logo.nologo")     # bootline.py puts them there; written out here as well
SPLASH_AGAINST = re.compile(r"nosplash|plymouth\.enable=0|(loglevel|debug|ignore_loglevel|systemd\.show_status)=?.*|console=tty\d+")   # a console on a serial port: check_firmware
THEME = "usr/share/plymouth/themes/smartspot"
THEME_FILES = ("smartspot.plymouth", "smartspot.script", "logo.png")
PLYMOUTH_LIB = "usr/lib/aarch64-linux-gnu/plymouth/"
KMS_HOOK = "etc/initramfs-tools/hooks/smartspot-kms"
KMS_MODULES = ("vc4", "i2c-brcmstb")                            # the display's driver, and the bus a socket reads its monitor's EDID on
# The firmware takes one of these by the board (auto_initramfs=1): initramfs8 with kernel8.img (Pi 4 and Zero 2 W), initramfs_2712 with kernel_2712.img (Pi 5)
INITRAMFS = {"v8": "initramfs8", "2712": "initramfs_2712"}
# Of Raspberry Pi OS, in its initramfs: the first start grows the card and gives it an identifier of its own with these. A new one must have them.
INITRAMFS_STOCK = ("scripts/local-premount/resize_early", "scripts/local-bottom/set_partuuid", "scripts/local-bottom/imager_fixup",
                   "scripts/init-top/rpi_wd", "scripts/init-top/udev", "usr/sbin/fsck", "usr/sbin/fsck.ext4", "usr/bin/parted", "usr/bin/lsblk", "usr/bin/findmnt")


class Tree:
    """The files of an image, by their path inside it ("etc/hostname")."""

    def __init__(self, root, firmware):
        self.root = os.path.realpath(root)
        self.fw = os.path.realpath(firmware)

    def p(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def f(self, path):
        return os.path.join(self.fw, path)

    def exists(self, path):
        return os.path.lexists(self.p(path))

    def isfile(self, path):
        try:
            return stat.S_ISREG(os.lstat(self.p(path)).st_mode)
        except OSError:
            return False

    def read(self, path, limit=1 << 20, firmware=False):
        """The text of a file; "" when it is not there."""
        try:
            with open(self.f(path) if firmware else self.p(path), "rb") as fh:
                return fh.read(limit).decode("utf-8", "replace")
        except OSError:
            return ""

    def link(self, path):
        try:
            return os.readlink(self.p(path))
        except OSError:
            return None

    def ls(self, path):
        try:
            return sorted(os.listdir(self.p(path)))
        except OSError:
            return []

    def owner(self, path):
        """(uid, gid, mode) of what is at path itself (a link is not followed)."""
        st = os.lstat(self.p(path))
        return st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)

    def capability(self, full):
        """The security.capability attribute of a file, or None."""
        try:
            return os.getxattr(full, "security.capability", follow_symlinks=False)
        except OSError:
            return None

    def walk(self):
        """(path inside the image, full path, lstat) of everything in the root filesystem."""
        skip = {os.path.join(self.root, d) for d in ("proc", "sys", "dev", "run")}
        for dirpath, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in skip]
            for name in dirs + files:
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                yield full[len(self.root) + 1:], full, st


def installed(status, package):
    """The version of a package that dpkg has as installed (var/lib/dpkg/status), or None."""
    for stanza in status.split("\n\n"):
        f = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line and not line.startswith(" "))
        if f.get("Package") == package and f.get("Status") == "install ok installed":
            return f.get("Version")
    return None


def installed_packages(status):
    """{package: (version, source package)} of what dpkg has as installed (var/lib/dpkg/status)."""
    out = {}
    for stanza in status.split("\n\n"):
        f = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line and not line.startswith(" "))
        if f.get("Package") and f.get("Status") == "install ok installed":
            out[f["Package"]] = (f.get("Version"), (f.get("Source") or f["Package"]).split(" ")[0])
    return out


def _pins():
    """image/pins.conf, next to this directory."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pins.conf"), encoding="utf-8") as f:
            return dict(line.strip().split("=", 1) for line in f if re.match(r"PIN_[A-Z0-9_]+=", line))
    except OSError:
        return {}


PINS = _pins()
TAILSCALE_KEY = "usr/share/keyrings/tailscale-archive-keyring.gpg"     # the pinned key, as a file (pins.conf)


def _piper_files():
    """What the pinned archive of Piper unpacks to, from image/voice/files-of-piper-<release>-aarch64.list (the release its URL in pins.conf
    names; the list as build.sh's tree_list writes it): {path in the image: ("file", sha256) or ("link", where it points)}. {}: no list."""
    release = os.path.basename(os.path.dirname(PINS.get("PIN_PIPER_URL", "")))
    out = {}
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice", "files-of-piper-%s-aarch64.list" % release),
                  encoding="utf-8") as f:
            for line in f.read().splitlines():
                if line.startswith("link "):
                    kind, (path, what) = "link", line[5:].split(" -> ", 1)
                else:
                    kind, (what, path) = "file", line.split(" ", 1)
                    if not re.fullmatch(r"[0-9a-f]{64}", what):
                        return {}
                if not path.startswith("./piper/"):
                    return {}
                out["opt/" + path[2:]] = (kind, what)
    except (OSError, ValueError):
        return {}
    return out


PIPER_FILES = _piper_files()


def _targets():
    """image/targets.conf: {target: {board, codec, card, overlay, kernel, dtbs [list], compatible [list]}}."""
    out = {}
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "targets.conf"), encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 8 and not line.startswith("#"):
                    out[parts[0]] = {"board": parts[1], "codec": parts[2], "card": parts[3], "overlay": parts[4], "kernel": parts[5],
                                     "dtbs": parts[6].split(","), "compatible": parts[7].split("|")}
    except OSError:
        pass
    return out


TARGETS = _targets()


def scope(profile, target, with_plugin, voice="none"):
    """The last words of a run, what it judged: "(profile: P, target: T, vocoder: the plugin|none)", and ", voice: V" for an image
    that speaks. image/release/eligible asks the output of image/verify for exactly these words, from this function, with the
    voice "pico": an image with the Piper voice, or with none, never ends as an image of the release does."""
    return "(profile: %s, target: %s, vocoder: %s%s)" % (profile, target, "the plugin" if with_plugin else "none",
                                                          "" if voice == "none" else ", voice: " + voice)


def effective(config, kind):
    """The lines of config.txt a board of this kind takes (MATCHES), and, as a second list, the lines it may or
    may not take: those under a filter that cannot be told from here (HDMI:x, EDID=, gpioN=, a serial number,
    tryboot, unknown board types, [none] and what follows it). Model filters replace each other; [all] ends every filter."""
    model, zero2w, other, take, unsure = None, False, False, [], []
    for line in config.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.fullmatch(r"\[([^\]]*)\]", s)
        if m:
            f = m.group(1).strip().lower()
            if f == "all":
                model, zero2w, other = None, False, False
            elif f == "board-type=0x12":
                zero2w = True
            elif f in MODEL_FILTERS:
                model = f
            else:
                other = True
            continue
        if (zero2w and kind != "pi02") or (model is not None and model not in MATCHES[kind]):
            continue
        (unsure if other else take).append(s)
    return take, unsure


def lines_of(text):
    """The lines that say something: no comments, no empty ones."""
    return [s.strip() for s in text.splitlines() if s.strip() and not s.strip().startswith("#")]


def ids(text):
    """{name: number} from passwd or group."""
    out = {}
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 3 and parts[2].isdigit():
            out[parts[0]] = int(parts[2])
    return out


def conf_all(text, section, key):
    """Every value the key has in that section of smartspotd.conf, in order."""
    cur, out = None, []
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]\s*([#;].*)?", s)
        if m:
            cur = m.group(1).strip()
            continue
        if cur == section and "=" in s:
            k, v = s.split("=", 1)
            if k.strip() == key:
                out.append(re.split(r"(?:^|\s)[#;]", v, maxsplit=1)[0].strip())
    return out


def shown(values):
    """The values conf_all found, to be read in a message: an empty one as "", none at all as "not there"."""
    return " / ".join(v or '""' for v in values) or "not there"


def conf_get(text, section, key):
    """A value from smartspotd.conf, read as the daemon reads it (None: not there)."""
    cur = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]\s*([#;].*)?", s)
        if m:
            cur = m.group(1).strip()
            continue
        if cur == section and "=" in s:
            k, v = s.split("=", 1)
            if k.strip() == key:
                v = re.split(r"(?:^|\s)[#;]", v, maxsplit=1)[0]
                return v.strip()
    return None


class Checks:
    def __init__(self, tree, profile="public", diskid="", hostname=PER_UNIT, source="", dev_keys=(), plugin_sha256="", ti_output_max="",
                 target="legacy", vocoder="none", voice="none"):
        self.t, self.profile, self.diskid, self.hostname = tree, profile, diskid.lower().replace("0x", ""), hostname
        # [audio] ti_output_max as the image was built (SMARTSPOT_TI_OUTPUT_MAX), "" for no such line: steps of the codec, 0 to 145
        if ti_output_max and not (re.fullmatch(r"[0-9]{1,3}", ti_output_max) and int(ti_output_max) <= 145):
            raise ValueError("--ti-output-max: 0 to 145 (the codec's steps), not %r" % ti_output_max)
        self.ti_output_max = str(int(ti_output_max)) if ti_output_max else ""
        if target != "legacy" and target not in TARGETS:
            raise ValueError("--target: legacy or one of image/targets.conf (%s), not %r" % (", ".join(sorted(TARGETS)), target))
        if vocoder not in ("none", "mbelib-neo"):
            raise ValueError("--vocoder: none or mbelib-neo, not %r" % vocoder)
        if profile == "bench" and vocoder != "none":
            raise ValueError("--vocoder: the private bench image has its plugin by its profile")
        if target == "legacy" and vocoder != "none":
            raise ValueError("--vocoder: the legacy image is built without the plugin (build.sh)")
        self.target, self.vocoder = target, vocoder
        self.row = TARGETS.get(target)                  # None for the legacy image
        self.codec = self.row["codec"] if self.row else "wm8960"
        self.overlay = self.row["overlay"] if self.row else "wm8960-soundcard"
        self.with_plugin = profile == "bench" or vocoder == "mbelib-neo"
        if voice not in VOICES:
            raise ValueError("--voice: none, kristin or pico, not %r" % voice)
        self.voice = voice      # kristin: Piper and en_US-kristin-medium (SMARTSPOT_VOICE); pico: pico2wave (SMARTSPOT_PICO=1)
        self.plugin_sha256 = plugin_sha256.lower()
        self.source, self.dev_keys = source, [k.split()[1] for k in dev_keys if len(k.split()) >= 2]
        self.passwd = ids(tree.read("etc/passwd"))
        self.group = ids(tree.read("etc/group"))
        self._wants = None
        self._md5 = None

    # ---- helpers ---------------------------------------------------------------------------------

    def enabled(self, unit):
        """Is there a link to the unit in a .wants or .requires directory?"""
        if self._wants is None:
            self._wants = set()
            for top in ("etc/systemd/system", "usr/lib/systemd/system", "lib/systemd/system"):
                for d in self.t.ls(top):
                    if d.endswith((".wants", ".requires")):
                        self._wants.update(self.t.ls(top + "/" + d))
        return unit in self._wants

    def masked(self, unit):
        return self.t.link("etc/systemd/system/" + unit) == "/dev/null"

    def members(self, group):
        for line in self.t.read("etc/group").splitlines():
            parts = line.split(":")
            if parts[0] == group and len(parts) >= 4:
                return [m for m in parts[3].split(",") if m]
        return []

    # ---- nothing that lets somebody in --------------------------------------------------------------

    def check_host_keys(self):
        """no SSH host keys: every unit makes its own"""
        return ["etc/ssh/" + n for n in self.t.ls("etc/ssh") if n.startswith("ssh_host_")]

    def check_authorized_keys(self):
        """no authorized_keys: nobody can log in until the owner adds a key"""
        bad, found = [], []
        for path, full, st in self.t.walk():
            name = os.path.basename(path)
            if stat.S_ISREG(st.st_mode) and name.startswith("authorized_keys") and "/usr/share/" not in "/" + path:
                with open(full, "rb") as fh:
                    if lines_of(fh.read(1 << 20).decode("utf-8", "replace")):
                        found.append(path)
        for name in ["etc/ssh/sshd_config"] + ["etc/ssh/sshd_config.d/" + n for n in self.t.ls("etc/ssh/sshd_config.d")]:
            for line in lines_of(self.t.read(name)):
                if re.match(r"(?i)(AuthorizedKeysFile|AuthorizedKeysCommand|AuthorizedPrincipals|TrustedUserCAKeys)\w*\s", line):
                    bad.append("%s: %s" % (name, line))
        if self.profile != "dev":
            return bad + found
        want = "home/sysop/.ssh/authorized_keys"
        if found != [want]:
            return bad + ["expected exactly %s, found %s" % (want, found or "none")]
        have = [k.split()[1] for k in lines_of(self.t.read(want)) if len(k.split()) >= 2]
        if self.dev_keys and sorted(have) != sorted(self.dev_keys):
            bad.append("%s does not hold exactly the keys that were given" % want)
        uid, _gid, mode = self.t.owner(want)
        if uid != self.passwd.get("sysop") or mode != 0o600:
            bad.append("%s: owner %d, mode %o" % (want, uid, mode))
        return bad

    def check_private_keys(self):
        """no private key and no auth key anywhere"""
        bad = []
        for path, full, st in self.t.walk():
            if not stat.S_ISREG(st.st_mode) or st.st_size < 32:
                continue
            try:
                with open(full, "rb") as fh:
                    data = fh.read(SCAN_MAX)
            except OSError as e:
                bad.append("%s: cannot be read (%s)" % (path, e.strerror))
                continue
            if PRIVATE.search(data):
                why = self.packaged_key(path, full)
                if why:
                    bad.append("%s: a private key%s" % (path, why))
            for word in SECRET_WORDS:
                i = data.find(word)
                if i >= 0 and re.match(rb"[A-Za-z0-9_-]{20,}", data[i + len(word):]):
                    bad.append(path + ": a Tailscale key")
        for name in ("var/lib/tailscale/tailscaled.state", "var/lib/dkms/mok.key", "etc/ssl/private/ssl-cert-snakeoil.key",
                     "var/lib/NetworkManager/secret_key", "var/lib/systemd/random-seed", "var/lib/systemd/credential.secret"):
            if self.t.exists(name):
                bad.append(name + ": made at build time, the same on every card")
        return bad

    def packaged_key(self, path, full):
        """"" when the key in this file is a known one of a package; otherwise what is wrong with it."""
        if not any(re.match(pat, path) for pat, _ in PRIVATE_OK):
            return " "
        if self._md5 is None:
            self._md5 = {}
            for name in self.t.ls("var/lib/dpkg/info"):
                if name.endswith(".md5sums"):
                    for line in self.t.read("var/lib/dpkg/info/" + name, 8 << 20).splitlines():
                        digest, _, name2 = line.partition("  ")
                        self._md5[name2] = digest
        source = path
        m = re.match(r"(.*)/__pycache__/([^/]+)\.cpython-\d+\.pyc$", path)
        if m:                                   # compiled when the package was installed: judged by its source
            source, full = "%s/%s.py" % m.groups(), self.t.p("%s/%s.py" % m.groups())
        if source not in self._md5:
            return " (in no package)"
        try:
            with open(full, "rb") as fh:
                digest = hashlib.md5(fh.read(), usedforsecurity=False).hexdigest()
        except OSError:
            return " (its source is gone)"
        return "" if digest == self._md5[source] else " (in a file of a package that was changed)"

    def check_passwords(self):
        """no account has a password"""
        bad = []
        shadow = self.t.read("etc/shadow")
        if not shadow:
            return ["etc/shadow is not there"]
        for line in shadow.splitlines():
            parts = line.split(":")
            if len(parts) < 2:
                continue
            if parts[1] == "":
                bad.append("%s: EMPTY password" % parts[0])
            elif not parts[1].startswith(("!", "*")):
                bad.append("%s: has a password" % parts[0])
        for line in self.t.read("etc/passwd").splitlines():
            parts = line.split(":")
            if len(parts) >= 3:
                if parts[1] != "x":
                    bad.append("%s: password field in passwd" % parts[0])
                if parts[2] == "0" and parts[0] != "root":
                    bad.append("%s: a second root" % parts[0])
        return bad

    def check_sudo(self):
        """sudo without a password for sysop only"""
        bad = []
        want = "sysop ALL=(ALL) NOPASSWD: ALL"
        if lines_of(self.t.read("etc/sudoers.d/010-smartspot-sysop")) != [want]:
            bad.append("etc/sudoers.d/010-smartspot-sysop is not '%s'" % want)
        elif self.t.owner("etc/sudoers.d/010-smartspot-sysop")[2] != 0o440:
            bad.append("etc/sudoers.d/010-smartspot-sysop: mode %o" % self.t.owner("etc/sudoers.d/010-smartspot-sysop")[2])
        for name in ["etc/sudoers"] + ["etc/sudoers.d/" + n for n in self.t.ls("etc/sudoers.d")]:
            for line in lines_of(self.t.read(name)):
                if "NOPASSWD" in line and line != want:
                    bad.append("%s: %s" % (name, line))
        return bad

    def check_ssh_server(self):
        """the SSH server: off, and keys only"""
        bad = []
        on = [u for u in ("ssh.service", "ssh.socket", "sshd.service") if self.enabled(u)]
        if self.profile != "dev" and on:
            bad.append("enabled: " + ", ".join(on))
        if self.profile == "dev" and "ssh.service" not in on:
            bad.append("the developer image does not have ssh.service enabled")
        drop = lines_of(self.t.read("etc/ssh/sshd_config.d/10-smartspot.conf"))
        for want in ("PasswordAuthentication no", "KbdInteractiveAuthentication no", "PermitRootLogin no"):
            if want not in drop:
                bad.append("etc/ssh/sshd_config.d/10-smartspot.conf lacks '%s'" % want)
        # sshd takes the first value it reads: nothing may say otherwise before our file
        main = lines_of(self.t.read("etc/ssh/sshd_config"))
        inc = [i for i, s in enumerate(main) if re.match(r"(?i)Include\s+/etc/ssh/sshd_config\.d/\*\.conf", s)]
        early = [s for s in (main[:inc[0]] if inc else main) if re.match(r"(?i)(PasswordAuthentication|PermitRootLogin|KbdInteractive)", s)]
        if not inc:
            bad.append("etc/ssh/sshd_config does not include sshd_config.d")
        for s in early:
            bad.append("etc/ssh/sshd_config sets '%s' before the include" % s)
        for n in self.t.ls("etc/ssh/sshd_config.d"):
            if n < "10-smartspot.conf" and n.endswith(".conf"):
                for s in lines_of(self.t.read("etc/ssh/sshd_config.d/" + n)):
                    if re.match(r"(?i)(PasswordAuthentication|PermitRootLogin|KbdInteractive)\w*\s+yes", s):
                        bad.append("etc/ssh/sshd_config.d/%s: %s" % (n, s))
        if self.t.exists("etc/ssh/sshd_config.d/rename_user.conf"):
            bad.append("the first-boot wizard's sshd banner is still there")
        return bad

    def check_tailscale(self):
        """Tailscale: installed, the pinned version, off, no state"""
        bad = []
        if not (self.t.isfile("usr/sbin/tailscaled") and self.t.isfile("usr/bin/tailscale")):
            bad.append("not installed")
        version = installed(self.t.read("var/lib/dpkg/status"), "tailscale")
        if version is None:
            bad.append("not installed as a package")
        elif version != PINS.get("PIN_TAILSCALE_VERSION"):
            bad.append("tailscale %s is not the pinned %s (pins.conf)" % (version, PINS.get("PIN_TAILSCALE_VERSION")))
        if self.enabled("tailscaled.service"):
            bad.append("tailscaled.service is enabled")
        if self.t.ls("var/lib/tailscale"):
            bad.append("var/lib/tailscale holds state: " + ", ".join(self.t.ls("var/lib/tailscale")[:5]))
        for line in lines_of(self.t.read("etc/default/tailscaled")):
            if re.match(r"(TS_AUTHKEY|TS_AUTH_KEY)\s*=\s*\S", line):
                bad.append("etc/default/tailscaled holds an auth key")
        src = self.t.read("etc/apt/sources.list.d/tailscale.list")
        if "signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg" not in src:
            bad.append("the package source does not name its key")
        # the source on (so that apt keeps Tailscale up to date), with exactly the pinned key as a file
        on = [line for line in lines_of(src) if line.startswith("deb ")]
        want = "deb [signed-by=/%s] %s " % (TAILSCALE_KEY, PINS.get("PIN_TAILSCALE_REPO", "?"))
        if len(on) != 1 or not on[0].startswith(want) or not on[0].endswith(" main"):
            bad.append("the package source is not on as one line, its repository with its key: %s" % (on or "no deb line"))
        if not self.t.isfile(TAILSCALE_KEY):
            bad.append(TAILSCALE_KEY + " is not there")
        else:
            with open(self.t.p(TAILSCALE_KEY), "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            if digest != PINS.get("PIN_TAILSCALE_KEY_SHA256"):
                bad.append("%s is not the pinned key (pins.conf): it has %s" % (TAILSCALE_KEY, digest))
        pk = installed_packages(self.t.read("var/lib/dpkg/status"))
        if "tailscale-archive-keyring" in pk:
            bad.append("tailscale-archive-keyring is installed: the key is the pinned file, not a package")
        for need in ("iptables", "iproute2"):
            if need not in pk:
                bad.append("%s is not installed (Tailscale needs it)" % need)
        return bad

    def check_packages(self):
        """the packages: no Raspberry Pi Connect, BlueZ the pinned version"""
        bad = []
        pk = installed_packages(self.t.read("var/lib/dpkg/status"))
        for name in ("rpi-connect-lite", "rpi-connect"):
            if name in pk:
                bad.append("%s %s is installed (Raspberry Pi publishes no source for it)" % (name, pk[name][0]))
        for path in ("usr/bin/rpi-connect", "usr/bin/rpi-connectd"):
            if self.t.exists(path):
                bad.append(path + " is there")
        want = PINS.get("PIN_BLUEZ_VERSION")
        if "bluez" not in pk:
            bad.append("bluez is not installed")
        for name, (version, source) in sorted(pk.items()):
            if source == "bluez" and version != want:
                bad.append("%s %s is not the pinned BlueZ %s (pins.conf)" % (name, version, want))
        return bad

    def check_networks(self):
        """no saved network, no Wi-Fi passphrase"""
        bad = ["etc/NetworkManager/system-connections/" + n for n in self.t.ls("etc/NetworkManager/system-connections")]
        for top in ("etc/NetworkManager", "etc/wpa_supplicant", "etc/netplan"):
            for dirpath, _dirs, files in os.walk(self.t.p(top)):
                for name in files:
                    rel = os.path.join(dirpath, name)[len(self.t.root) + 1:]
                    text = self.t.read(rel)
                    if re.search(r"(?m)^\s*(psk|password|wep-key\d?)\s*[=:]\s*\S", text) or "network={" in text:
                        bad.append(rel + ": holds a network or a passphrase")
        for name in ("wpa_supplicant.conf", "network-config"):
            text = self.t.read(name, firmware=True)
            if lines_of(text) and name == "wpa_supplicant.conf":
                bad.append("boot partition: wpa_supplicant.conf")
            if name == "network-config" and lines_of(text):
                bad.append("boot partition: network-config holds settings")
        return bad

    def check_setup_secret(self):
        """no setup secret: every unit makes its own passphrase at its first start"""
        bad = []
        if self.t.exists("var/lib/smartspot-setup"):
            bad.append("var/lib/smartspot-setup is in the image")
        for name in os.listdir(self.t.fw):
            if name.lower() in ("smartspot-setup.txt", "smartspot-setup.done.txt", "smartspot-access.txt"):
                bad.append("boot partition: " + name + " (one unit's own settings or secret)")
        example = self.t.read("smartspot-setup.example.txt", firmware=True)
        if not example:
            bad.append("boot partition: smartspot-setup.example.txt is not there")
        if lines_of(example):
            bad.append("boot partition: smartspot-setup.example.txt has settings that are switched on")
        conf = self.t.read("etc/smartspot-setup/setup.conf")
        if lines_of(conf):
            bad.append("etc/smartspot-setup/setup.conf is not all defaults: " + "; ".join(lines_of(conf))[:120])
        if lines_of(self.t.read("etc/smartspot-setup/system.conf")) != ["SSH_USER=sysop"]:
            bad.append("etc/smartspot-setup/system.conf is not 'SSH_USER=sysop'")
        return sorted(set(bad))

    # ---- every card its own machine -------------------------------------------------------------------

    def check_identity(self):
        """machine-id uninitialized, the host name, nothing left of the build machine"""
        bad = []
        if self.t.read("etc/machine-id") != "uninitialized\n":
            bad.append("etc/machine-id is not 'uninitialized'")
        if self.t.isfile("var/lib/dbus/machine-id"):
            bad.append("var/lib/dbus/machine-id is in the image")
        name = TEMPLATE if self.hostname == PER_UNIT else self.hostname
        if self.t.read("etc/hostname") != name + "\n":
            bad.append("etc/hostname is not '%s' but %r" % (name, self.t.read("etc/hostname")[:80]))
        if not re.search(r"(?m)^127\.0\.1\.1\s+%s$" % re.escape(name), self.t.read("etc/hosts")):
            bad.append("etc/hosts does not name %s" % name)
        bad += self._name_of_its_own()
        bad += self._as_made()
        resolv = self.t.read("etc/resolv.conf")
        if re.search(r"(?m)^\s*(search|domain)\s", resolv) or re.search(
                r"nameserver\s+(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|127\.)", resolv):
            bad.append("etc/resolv.conf carries the build machine's resolver")
        return bad

    def _name_of_its_own(self):
        """per-unit: the note, and the unit that reads it, enabled early and by the preset as well. A name: no note."""
        bad = []
        if self.hostname != PER_UNIT:
            if self.t.exists(PENDING):
                bad.append("%s is there: every card would make a name of its own, not be called %s" % (PENDING, self.hostname))
            return bad
        try:
            uid, gid, mode = self.t.owner(PENDING)
        except OSError:
            uid = gid = mode = None
        if not self.t.isfile(PENDING) or (uid, gid, mode) != (0, 0, 0o644):
            bad.append("%s is not there as a file of root's (0644): the cards would all be called %s" % (PENDING, TEMPLATE))
        unit = "etc/systemd/system/" + NAME_UNIT
        if self.source:
            try:
                with open(os.path.join(self.source, "image/systemd", NAME_UNIT), encoding="utf-8") as f:
                    want = f.read()
            except OSError:
                want = None
            if self.t.read(unit) != want:
                bad.append("%s is not the one of the source" % unit)
        if "ConditionPathExists=/" + PENDING not in lines_of(self.t.read(unit)):
            bad.append("%s does not look for %s" % (unit, PENDING))
        if self.t.link("etc/systemd/system/sysinit.target.wants/" + NAME_UNIT) != "/etc/systemd/system/" + NAME_UNIT:
            bad.append("%s is not enabled before everything else (sysinit.target)" % NAME_UNIT)
        if "enable " + NAME_UNIT not in lines_of(self.t.read("etc/systemd/system-preset/00-smartspot.preset")):
            bad.append("the preset lacks 'enable %s'" % NAME_UNIT)
        return bad

    def _as_made(self):
        """The note of a card that nobody has set up (factory.py): there, root's, 0644, and exactly its text."""
        try:
            uid, gid, mode = self.t.owner(FACTORY)
        except OSError:
            uid = gid = mode = None
        if not self.t.isfile(FACTORY) or (uid, gid, mode) != (0, 0, 0o644) or self.t.read(FACTORY) != FACTORY_TEXT:
            return ["%s is not there as root's (0644) with its one line: Shut down… on the first page of a new card would ask "
                    "for a setup code nobody can know yet" % FACTORY]
        return []

    def _levels_new(self):
        """The note of a card without levels of the TI codec (LEVELS_NEW), and the setup service that goes by it."""
        if self.codec != "ti":
            return ["%s is in an image for another codec" % LEVELS_NEW] if self.t.exists(LEVELS_NEW) else []
        try:
            owner = self.t.owner(LEVELS_NEW)
        except OSError:
            owner = None
        bad = [] if self.t.isfile(LEVELS_NEW) and owner == (0, 0, 0o644) else [
            "%s is not there as root's (0644): a new card would transmit at the level the codec's set-up gives, not at the radio defaults" % LEVELS_NEW]
        for name, word in (("radio.py", 'FIRST = "/%s"' % LEVELS_NEW), ("daemon.py", "radio.first(self.env, self.links.keep)")):
            if word not in self.t.read("usr/local/lib/smartspot-setup/smartspot_setup/" + name):
                bad.append("the setup service does not set the radio defaults on a new card: no '%s' in %s" % (word, name))
        return bad

    def check_leftovers(self):
        """nothing left over from the build"""
        bad = []
        for name in ("usr/sbin/policy-rc.d", "root/.bash_history", "etc/cloud/cloud-init.disabled.tmp"):
            if self.t.exists(name):
                bad.append(name)
        bad += ["usr/bin/" + n for n in self.t.ls("usr/bin") if re.match(r"qemu-.*-static$", n)]
        bad += ["var/lib/apt/lists/" + n for n in self.t.ls("var/lib/apt/lists") if n not in ("lock", "partial", "auxfiles")]
        bad += ["var/cache/apt/archives/" + n for n in self.t.ls("var/cache/apt/archives") if n.endswith(".deb")]
        bad += ["tmp/" + n for n in self.t.ls("tmp")] + ["var/tmp/" + n for n in self.t.ls("var/tmp")]
        for dirpath, _dirs, files in os.walk(self.t.p("var/log")):
            for name in files:
                full = os.path.join(dirpath, name)
                if os.path.isfile(full) and not os.path.islink(full) and os.path.getsize(full):
                    bad.append(full[len(self.t.root) + 1:] + ": a log of the build")
        return bad

    def check_ownership(self):
        """every file belongs to a user of the image; no capability tied to the build"""
        uids, gids = set(self.passwd.values()), set(self.group.values())
        bad, n = [], 0
        for path, full, st in self.t.walk():
            if st.st_uid not in uids or st.st_gid not in gids:
                n += 1
                if n <= 5:
                    bad.append("%s: owner %d:%d is nobody in this image" % (path, st.st_uid, st.st_gid))
            if stat.S_ISREG(st.st_mode) and st.st_mode & 0o111:
                cap = self.t.capability(full)
                # revision 3 carries the user ID of the namespace it was set in: it would not work on a Pi
                if cap is not None and (len(cap) < 4 or cap[3] != 0x02):
                    bad.append("%s: a file capability of revision %s" % (path, cap[3] if len(cap) > 3 else "?"))
        if n > 5:
            bad.append("... and %d more" % (n - 5))
        return bad

    # ---- what is switched on ----------------------------------------------------------------------------

    def check_units(self):
        """services: the onboarding on, everything that needs the owner off"""
        # the sound card's own unit: the WM8960 driver's loader, or the TI set-up (and then no WM8960 loader at all)
        sound = "wm8960-soundcard.service" if self.codec == "wm8960" else TI_UNIT
        enabled = [u for u in ENABLED_PUBLIC if u != "wm8960-soundcard.service"] + [sound]
        bad = ["not enabled: " + u for u in enabled if not self.enabled(u)]
        bad += ["enabled: " + u for u in NEVER_ENABLED if self.enabled(u)]
        if self.codec == "ti" and (self.enabled("wm8960-soundcard.service") or self.t.exists("usr/bin/wm8960-soundcard") or
                                   [d for d in ("etc", "lib", "usr/lib") if self.t.exists(d + "/systemd/system/wm8960-soundcard.service")]):
            bad.append("the WM8960 driver's loader is in an image for the TI codec")
        if not self.masked("userconfig.service"):
            bad.append("the first-boot wizard (userconfig.service) is not masked")
        preset = lines_of(self.t.read("etc/systemd/system-preset/00-smartspot.preset"))
        want = ["disable ssh.socket", "disable userconfig.service", "disable tailscaled.service",
                "enable smartspot-setup.service", "enable smartspot-provision.service", "enable smartspotd.service",
                "enable smartspot-update-recover.service",
                ("enable" if self.profile == "dev" else "disable") + " ssh.service", "enable " + sound]
        bad += ["the preset lacks '%s'" % w for w in want if w not in preset]
        if self.codec == "ti" and "enable wm8960-soundcard.service" in preset:
            bad.append("the preset enables the WM8960 driver's loader in an image for the TI codec")
        for u in ("smartspot-setup.service", "smartspot-setup-dns.service", "smartspot-setup-portal.service",
                  "smartspot-setup-lan.service", "smartspot-provision.service", "smartspot-hostkeys.service",
                  "smartspot-update-recover.service", "smartspotd.service"):
            if not self.t.isfile("etc/systemd/system/" + u):
                bad.append("etc/systemd/system/%s is not there" % u)
        if self.t.link("etc/systemd/system/smartspotd.service.wants/smartspot-update-recover.service") is None:
            bad.append("an update that was interrupted is not undone at every start of smartspotd (smartspotd.service.wants)")
        portal = self.t.read("etc/systemd/system/smartspot-setup-portal.service")
        if "User=smartspot-setup" not in lines_of(portal) or "NoNewPrivileges=yes" not in lines_of(portal):
            bad.append("the setup pages would not run as their own user")
        # The pages on the normal network (port 80): the same user without rights, one capability,
        # started by the controller only, and the program that asks for the setup code.
        lan = lines_of(self.t.read("etc/systemd/system/smartspot-setup-lan.service"))
        for want in ("User=smartspot-setup", "NoNewPrivileges=yes", "CapabilityBoundingSet=CAP_NET_BIND_SERVICE",
                     "BindsTo=smartspot-setup.service", "ConditionPathExists=/run/smartspot-setup/lan.conf",
                     "ExecStart=/usr/local/lib/smartspot-setup/bin/smartspot-portal --lan"):
            if want not in lan:
                bad.append("the setup pages on the normal network: no '%s' in smartspot-setup-lan.service" % want)
        if any(line.startswith("[Install]") or line.startswith("WantedBy=") for line in lan):
            bad.append("smartspot-setup-lan.service can be enabled by itself")
        return bad

    def check_daemon(self):
        """smartspotd: installed, callsign N0CALL, held back until there is one; takes saved links over; control port on the unit itself only, no login; the links at one level on the air, no ceiling; CTCSS made and found in software, announcements on"""
        bad = []
        conf = self.t.read("etc/smartspotd/smartspotd.conf")
        if conf_get(conf, "node", "callsign") != "N0CALL":
            bad.append("the callsign is not N0CALL: %r" % conf_get(conf, "node", "callsign"))
        if conf_get(conf, "control", "password") != "":
            bad.append("[control] password is not empty (absent means the built-in 'hotspot')")
        # The control port: on, for the dashboard behind the setup pages, and on the unit itself only. Its
        # own web pages and its token stay off: port 80 is the one way in, behind the setup code.
        if conf_get(conf, "control", "enabled") != "on":
            bad.append("[control] enabled is not on (the dashboard behind the setup pages needs it)")
        if conf_get(conf, "control", "bind") != "127.0.0.1:9999":
            bad.append("[control] bind is not 127.0.0.1:9999 (the unit itself only)")
        if conf_get(conf, "control", "web_root"):
            bad.append("[control] web_root is filled in (the daemon would serve pages of its own)")
        if conf_get(conf, "control", "token"):
            bad.append("[control] token is filled in")
        for sect, key in (("reflector", "password"), ("brandmeister", "password"), ("allstar", "password"), ("echolink", "password")):
            if conf_get(conf, sect, key):
                bad.append("[%s] %s is filled in" % (sect, key))
        if self.voice == "none" and conf_get(conf, "audio", "tts_cmd") != "":       # an image with a voice: check_voice
            bad.append("[audio] tts_cmd names a program that is not in the image")
        # [audio] ti_output_max, as the image was built. The hotspot program of this source reads it and goes by it no more: the transmit
        # level of the TLV320AIC3204 is the gain of its line-out driver (ti_lo_gain). One from before that needs it on a unit that has
        # ti_output = 125. Never a level itself: until the owner chooses one, a start has the program's own.
        top, said = conf_all(conf, "audio", "ti_output_max"), lambda v: v or "the program's own"
        if len(top) > 1:
            bad.append("[audio] ti_output_max is there more than once: %s" % ", ".join(top))
        elif (top[0] if top else "") != self.ti_output_max:
            bad.append("[audio] ti_output_max is %s, not %s" % (said(top[0] if top else ""), said(self.ti_output_max)))
        for key in ("ti_output", "ti_lo_gain", "ti_input"):
            if conf_all(conf, "audio", key):
                bad.append("[audio] %s is set: an image sets no level of the codec" % key)
        # The channel: on an image for the TI codec (revision 6) none, so that the hotspot program takes that of the band the board
        # says; on every other one 434.9250 MHz.
        for key in ("freq_rx", "freq_tx"):
            is_, want = conf_all(conf, "radio.main", key), [] if self.codec == "ti" else ["434.9250"]
            if is_ != want:
                bad.append("[radio.main] %s is %s, not %s" % (key, ", ".join(is_) or "not there", "left to the board's band" if not want else want[0]))
        if conf_all(conf, "radio.main", "band") != ["auto"]:
            bad.append("[radio.main] band is not auto")
        bad += self._levels_new()
        # What goes to the transmitter, TailChaser's defaults: every link at one level, turned up by 15 dB at the most, and no
        # ceiling, so that nothing else is touched.
        for key, want in (("normalize", "true"), ("normalize_max_gain_db", "15"), ("limit_db", "0")):
            is_ = conf_all(conf, "tx", key)
            if is_ != [want]:
                bad.append("[tx] %s is %s, not %s" % (key, shown(is_), want))
        # The sub-audible tones, as the example has them: made and found by the hotspot program, the module given none; and
        # announcements on, or nothing is spoken at all, whatever the voice (check_voice).
        for key, want in (("software", "on"), ("announce", "on")):
            is_ = conf_all(conf, "ctcss", key)
            if is_ != [want]:
                bad.append("[ctcss] %s is %s, not %s" % (key, shown(is_), want))
        if conf_get(conf, "brandmeister", "user_db_url") != "":
            bad.append("[brandmeister] user_db_url is set: the unit would fetch the RadioID user list by itself")
        try:
            uid, gid, mode = self.t.owner("etc/smartspotd/smartspotd.conf")
            if (uid, gid, mode) != (0, self.group.get("smartspot"), 0o660):
                bad.append("etc/smartspotd/smartspotd.conf: owner %d:%d mode %o" % (uid, gid, mode))
            uid, gid, mode = self.t.owner("etc/smartspotd")
            if (uid, gid, mode) != (0, self.group.get("smartspot"), 0o770):
                bad.append("etc/smartspotd: owner %d:%d mode %o" % (uid, gid, mode))
        except OSError:
            bad.append("etc/smartspotd/smartspotd.conf is not there")
        drop = lines_of(self.t.read("etc/systemd/system/smartspotd.service.d/10-image.conf"))
        if "ExecCondition=/usr/local/lib/smartspot-setup/bin/smartspot-ready" not in drop:
            bad.append("smartspotd.service is not held back until there is a callsign")
        links = lines_of(self.t.read("etc/systemd/system/smartspotd.service.d/15-links.conf"))
        for want in ("Environment=SMARTSPOT_LINKS_SAVED=/etc/smartspotd/links.saved", "RestartForceExitStatus=75",
                     "SuccessExitStatus=75", "RuntimeDirectoryPreserve=restart"):
            if want not in links:
                bad.append("the daemon would not take over saved links: no '%s' in smartspotd.service.d/15-links.conf" % want)
        bad += self._audio_gate(conf)
        for d in ("etc/systemd/system", "lib/systemd/system", "usr/lib/systemd/system"):
            for n in self.t.ls(d):
                if not n.startswith("smartspot"):
                    continue
                for url in re.findall(r"https?://github\.com/[A-Za-z0-9._/#-]*", self.t.read(d + "/" + n)):
                    if not re.fullmatch(re.escape(PUBLIC_REPO) + r"([/#][A-Za-z0-9._/#-]*)?", url.rstrip(".")):
                        bad.append("%s/%s names another repository than %s: %s" % (d, n, PUBLIC_REPO, url.rstrip(".")))
        for name in ("usr/local/sbin/smartspotd", "usr/local/sbin/ah-test"):
            try:
                with open(self.t.p(name), "rb") as fh:
                    head = fh.read(20)
            except OSError:
                bad.append(name + " is not there")
                continue
            if head[:4] != b"\x7fELF" or head[4] != 2 or head[18:20] != b"\xb7\x00":
                bad.append(name + " is not an arm64 program")
        if not self.t.isfile("etc/systemd/system/smartspotd.service"):
            bad.append("etc/systemd/system/smartspotd.service is not there")
        return bad

    def _audio_gate(self, conf):
        """An image for one board and one card: the daemon opens that card by its id, and starts on that board with it only."""
        bad = []
        drops = self.t.ls(DROPIN.rstrip("/"))
        gate = [n for n in drops if GATE in lines_of(self.t.read(DROPIN + n))]
        devices = conf_all(conf, "audio", "alsa_device")
        if self.row is None:
            if gate or self.t.exists(HARDWARE):
                bad.append("the legacy image has the board and sound card gate (it says it was made for no board)")
            if devices[-1:] not in ([], ["plughw:0"]):
                bad.append("[audio] alsa_device of the legacy image is %s, not the example's plughw:0" % devices[-1])
            return bad
        want = "plughw:CARD=" + self.row["card"]
        if devices[-1:] != [want]:
            bad.append("[audio] alsa_device is %s, not %s (the sound card of %s, by its id)"
                       % (devices[-1] if devices else "not set (plughw:0)", want, self.target))
        if gate != ["20-audio.conf"]:
            bad.append("smartspotd.service is not held back by smartspot-audio-gate in 20-audio.conf (found in: %s)" % (", ".join(gate) or "none"))
        if self.codec == "ti":
            ti = lines_of(self.t.read(DROPIN + "25-ti-audio.conf"))
            for w in ("Wants=" + TI_UNIT, "After=" + TI_UNIT):
                if w not in ti:
                    bad.append("smartspotd.service.d/25-ti-audio.conf lacks '%s'" % w)
        elif "After=wm8960-soundcard.service" not in lines_of(self.t.read(DROPIN + "25-wm8960.conf")):
            bad.append("smartspotd.service.d/25-wm8960.conf lacks 'After=wm8960-soundcard.service'")
        return bad

    def check_hardware(self):
        """the board and the sound card the image was made for: said, and the same as image/targets.conf"""
        if self.row is None:
            return [HARDWARE + " is in the legacy image"] if self.t.exists(HARDWARE) else []
        bad = []
        said = dict(s.split("=", 1) for s in lines_of(self.t.read(HARDWARE)) if "=" in s)
        want = {"target": self.target, "board": self.row["board"], "codec": self.codec, "card": self.row["card"],
                "overlay": self.overlay, "kernel": self.row["kernel"], "compatible": "|".join(self.row["compatible"])}
        if not said:
            return [HARDWARE + " is not there: the gate would let the hotspot program start nowhere"]
        for k, v in want.items():
            if said.get(k) != v:
                bad.append("%s says %s=%s, not %s" % (HARDWARE, k, said.get(k), v))
        try:
            if self.t.owner(HARDWARE) != (0, 0, 0o644):
                bad.append("%s: owner %d:%d mode %o" % ((HARDWARE,) + self.t.owner(HARDWARE)))
        except OSError:
            pass
        if self.target not in self.t.read("etc/issue"):
            bad.append("etc/issue does not say which board and sound card the image is for")
        return bad

    def check_users(self):
        """the three users, and what they may do"""
        bad = []
        pw = {}
        for line in self.t.read("etc/passwd").splitlines():
            parts = line.split(":")
            if len(parts) >= 7:
                pw[parts[0]] = parts
        for name, shell in (("sysop", "/bin/bash"), ("smartspot", "/usr/sbin/nologin"), ("smartspot-setup", "/usr/sbin/nologin")):
            if name not in pw:
                bad.append("no user " + name)
            elif pw[name][6] != shell:
                bad.append("%s: shell %s" % (name, pw[name][6]))
        if "sysop" not in self.members("sudo"):
            bad.append("sysop is not in the group sudo")
        for g in ("audio", "gpio", "dialout"):
            if "smartspot" not in self.members(g):
                bad.append("smartspot is not in the group " + g)
        for line in self.t.read("etc/group").splitlines():
            parts = line.split(":")
            if len(parts) >= 4 and "smartspot-setup" in parts[3].split(","):
                bad.append("smartspot-setup is in the group " + parts[0])
        shells = [n for n, parts in pw.items() if parts[6] not in ("/usr/sbin/nologin", "/bin/false", "/bin/sync", "/sbin/nologin")]
        for n in sorted(set(shells) - {"root", "sysop"}):
            bad.append("%s can log in (shell %s)" % (n, pw[n][6]))
        return bad

    def check_setup_package(self):
        """the onboarding programs: installed, root's, as in this source tree"""
        bad = []
        lib = "usr/local/lib/smartspot-setup"
        names = ["bin/" + n for n in SETUP_BIN] + ["smartspot_setup/" + n for n in self.t.ls(lib + "/smartspot_setup") if n.endswith(".py")]
        if len(names) < len(SETUP_BIN) + 10:
            bad.append("%s/smartspot_setup is incomplete" % lib)
        for n in names:
            try:
                uid, gid, mode = self.t.owner(lib + "/" + n)
            except OSError:
                bad.append("%s/%s is not there" % (lib, n))
                continue
            if (uid, gid) != (0, 0) or mode != (0o755 if n.startswith("bin/") else 0o644):
                bad.append("%s/%s: owner %d:%d mode %o" % (lib, n, uid, gid, mode))
            if self.source:
                try:
                    with open(os.path.join(self.source, "image/setup", n), "rb") as a, open(self.t.p(lib + "/" + n), "rb") as b:
                        if a.read() != b.read():
                            bad.append("%s/%s differs from this source tree" % (lib, n))
                except OSError:
                    bad.append("%s/%s is not in this source tree" % (lib, n))
        if self.t.link("usr/local/sbin/smartspot-helper") != "/" + lib + "/bin/smartspot-helper":
            bad.append("usr/local/sbin/smartspot-helper does not lead to the helper")
        if (self.t.read("etc/smartspot-setup/profile") or "").strip() != self.profile:
            bad.append("etc/smartspot-setup/profile says '%s'" % self.t.read("etc/smartspot-setup/profile").strip())
        if self.profile == "dev" and "DEVELOPER IMAGE" not in self.t.read("etc/issue"):
            bad.append("the developer image does not say on its console what it is")
        for n in ("README.md", "PROVENANCE.md", "LICENSES/GPL-3.0.txt", "LICENSES/TailChaser-AUTHORS"):
            if not self.t.isfile("usr/share/doc/smartspot/" + n):
                bad.append("usr/share/doc/smartspot/%s is not there" % n)
        return bad

    def check_driver(self):
        """the sound card's driver: the WM8960's for every kernel with its source, or the TI's in the board's kernel with its set-up"""
        bad = []
        kernels = [k for k in self.t.ls("lib/modules") if os.path.isdir(self.t.p("lib/modules/" + k + "/kernel"))]
        if not kernels:
            bad.append("no kernel in the image")
        if self.row is not None:
            board = [k for k in kernels if k.endswith("-rpi-" + self.row["kernel"])]
            if not board:
                bad.append("no kernel *-rpi-%s for %s in the image" % (self.row["kernel"], self.row["board"]))
            kernels_of_board = board
        else:
            kernels_of_board = kernels
        if self.codec == "ti":
            return bad + self._ti_driver(kernels_of_board)
        for k in kernels:
            mods = []
            for dirpath, _dirs, files in os.walk(self.t.p("lib/modules/" + k + "/updates")):
                mods += files
            for m in ("snd-soc-wm8960.ko", "snd-soc-wm8960-soundcard.ko"):
                if not any(f.startswith(m) for f in mods):
                    bad.append("%s is not there for %s" % (m, k))
        for n in ("wm8960.c", "wm8960-soundcard.c", "dkms.conf", "wm8960-soundcard.dts", "LICENSE"):
            if not self.t.isfile("usr/src/wm8960-soundcard-1.0/" + n):
                bad.append("usr/src/wm8960-soundcard-1.0/%s is not there" % n)
        for m in ("i2c-dev", "snd-soc-wm8960", "snd-soc-wm8960-soundcard"):
            if m not in lines_of(self.t.read("etc/modules")):
                bad.append("etc/modules lacks " + m)
        return bad

    def _ti_driver(self, kernels):
        """The TI TLV320AIC3204: the kernel's own drivers, no WM8960 driver, and ti-audio as in this source tree."""
        bad = []
        for k in kernels:
            found = set()
            for dirpath, _dirs, files in os.walk(self.t.p("lib/modules/%s/kernel/sound" % k)):
                found.update(f for f in files if f.startswith(TI_MODULES))
            for m in TI_MODULES:
                if not any(f.startswith(m) for f in found):
                    bad.append("%s is not in the kernel %s" % (m, k))
        if self.t.exists("usr/src/wm8960-soundcard-1.0") or [m for m in lines_of(self.t.read("etc/modules")) if "wm8960" in m]:
            bad.append("the WM8960 driver is in an image for the TI codec")
        for k in self.t.ls("lib/modules"):
            for dirpath, _dirs, files in os.walk(self.t.p("lib/modules/%s/updates" % k)):
                if any(f.startswith("snd-soc-wm8960") for f in files):
                    bad.append("a WM8960 module for %s in an image for the TI codec" % k)
        for name, mode in (("ti-audio", 0o755), ("ti-level.py", 0o644)):
            path = TI_LIB + "/" + name
            try:
                if self.t.owner(path) != (0, 0, mode):
                    bad.append("%s: owner %d:%d mode %o" % ((path,) + self.t.owner(path)))
            except OSError:
                bad.append(path + " is not there")
                continue
            if self.source and not self._same(path, "image/audio/" + name):
                bad.append(path + " differs from this source tree")
        if self.source and not self._same("etc/systemd/system/" + TI_UNIT, "image/systemd/" + TI_UNIT):
            bad.append("etc/systemd/system/%s is not the one of this source tree" % TI_UNIT)
        return bad

    def _same(self, path, src):
        """Is the image's file the same as this one of the source tree?"""
        try:
            with open(self.t.p(path), "rb") as a, open(os.path.join(self.source, src), "rb") as b:
                return a.read() == b.read()
        except OSError:
            return False

    def check_not_for_handing_out(self):
        """no voice model, no speech codec, no user list of other people"""
        bad = []
        if self.t.exists("opt/piper") and self.voice != "kristin":
            bad.append("opt/piper is in the image")
        for path, _full, st in self.t.walk():
            name = os.path.basename(path).lower()
            if self.voice == "kristin" and (path + "/").startswith(PIPER_DIR + "/"):
                continue                        # the image's voice: judged by check_voice, file by file
            if stat.S_ISDIR(st.st_mode):
                # a directory of a codec's source, wherever it is (the adapter's own directory and
                # the licence texts next to the plugin of an image that has one are neither)
                if path in CODEC_DIRS_OK[:1] or (self.with_plugin and path in CODEC_DIRS_OK[1:]):
                    continue
                if name in ("mbelib", "mbelib-neo", "pffft-neo", "smartspot-vocoder") or OP25.search(name):
                    bad.append(path + "/: a directory of a speech codec")
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            if name.endswith((".onnx", ".onnx.json")) or "lessac" in name or re.match(r"piper($|[-_.])", name):
                bad.append(path + ": a voice model or Piper")
            elif OTHER_VOICE.search(name):
                bad.append(path + ": a voice no image may have (Lessac, Amy, Ryan)")
            elif CODEC_SOURCE.search(name):
                bad.append(path + ": source of a speech codec")
            elif OP25.search(name):
                bad.append(path + ": OP25")
            elif CODEC.search(name):
                if path in ADAPTER_SOURCE and self.adapter_source(path):
                    continue
                if path == PLUGIN and self.with_plugin:
                    continue                    # judged by check_vocoder
                bad.append(path + ": a speech codec")
            elif name in ("user.csv", "dmrids.dat", "dmrid.dat", "nxdn.csv"):
                bad.append(path + ": a list of other people's call signs")
        if self.t.exists("opt/smartspot/contrib/vocoder-plugins/mbelib"):
            bad.append("opt/smartspot/contrib/vocoder-plugins/mbelib: the old decode-only adapter")
        for n in ("IMAGE-NOTICE.md", "packages.txt"):
            if not self.t.isfile("usr/share/doc/smartspot/" + n):
                bad.append("usr/share/doc/smartspot/%s is not there" % n)
        if not os.path.isfile(self.t.f("LICENCE.broadcom")):
            bad.append("boot partition: LICENCE.broadcom (the firmware's licence) is not there")
        return bad

    def adapter_source(self, path):
        """Is this the project's own adapter file (text, and as in this source tree when one is given)?"""
        try:
            with open(self.t.p(path), "rb") as fh:
                data = fh.read()
        except OSError:
            return False
        if data[:4] == b"\x7fELF" or b"\0" in data:
            return False
        if self.source:
            try:
                with open(os.path.join(self.source, path[len("opt/smartspot/"):]), "rb") as fh:
                    return fh.read() == data
            except OSError:
                return False
        return True

    def check_vocoder(self):
        """the software vocoder: only in an image that asked for it (or the private bench one), and there exactly the one that was built"""
        bad = []
        there = self.t.exists("usr/local/lib/smartspotd")
        conf = self.t.read("etc/smartspotd/smartspotd.conf")
        if self.t.exists("usr/local/src/smartspot-vocoder"):
            bad.append("usr/local/src/smartspot-vocoder: codec source in the image")
        if self.profile != "bench" and ("PRIVATE BENCH" in self.t.read("etc/issue") or self.t.exists("usr/share/doc/smartspot/PRIVATE-BENCH.md")):
            bad.append("the image says it is a private bench image")
        if not self.with_plugin:
            if there:
                bad.append("usr/local/lib/smartspotd is in the image: a vocoder plugin, in an image that did not ask for one")
            if self.t.exists("usr/share/doc/smartspot/VOCODER-NOTICE.md"):
                bad.append("the image has the vocoder's notice and no vocoder")
            return bad
        if not self.t.isfile(PLUGIN):
            return bad + [PLUGIN + " is not there: an image that asked for the vocoder, without it"]
        with open(self.t.p(PLUGIN), "rb") as fh:
            data = fh.read()
        if data[:4] != b"\x7fELF" or data[4] != 2 or data[16:18] != b"\x03\x00" or data[18:20] != b"\xb7\x00":
            bad.append(PLUGIN + " is not an arm64 shared object")
        digest = hashlib.sha256(data).hexdigest()
        if not self.plugin_sha256:
            bad.append("no digest was given to compare the plugin with (--plugin-sha256, from the manifest); it has " + digest)
        elif digest != self.plugin_sha256:
            bad.append("%s is not the plugin of the manifest: it has %s" % (PLUGIN, digest))
        if PLUGIN_PIN not in data or b"(files match the reviewed revisions)" not in data:
            bad.append(PLUGIN + " does not say it was built from the pinned mbelib-neo v2.6.15 source")
        if b"UNVERIFIED" in data:
            bad.append(PLUGIN + " says it was built from unverified source")
        if self.t.ls("usr/local/lib/smartspotd") != [os.path.basename(PLUGIN)]:
            bad.append("usr/local/lib/smartspotd holds more than the plugin: " + ", ".join(self.t.ls("usr/local/lib/smartspotd")))
        # the daemon's loader takes a plugin only when root owns it and nobody else can write on the way to it
        for d, want in (("usr", None), ("usr/local", None), ("usr/local/lib", None), ("usr/local/lib/smartspotd", 0o755), (PLUGIN, 0o644)):
            uid, gid, mode = self.t.owner(d)
            if uid != 0 or mode & 0o022 or (want is not None and (mode != want or gid != 0)):
                bad.append("%s: owner %d:%d mode %o (the daemon would refuse the plugin)" % (d, uid, gid, mode))
        if conf_get(conf, "vocoder", "backend") not in (None, "software"):
            bad.append("[vocoder] backend is '%s': not the software default" % conf_get(conf, "vocoder", "backend"))
        if conf_get(conf, "vocoder", "plugin"):
            bad.append("[vocoder] plugin names another plugin")
        for sect in ("brandmeister", "dstar", "fusion", "allstar", "echolink"):
            if conf_get(conf, sect, "enabled") not in (None, "off", "false", "no", "0"):
                bad.append("[%s] is switched on in the image" % sect)
        docs = list(VOCODER_LICENCES)
        if self.profile == "bench":
            docs.append("PRIVATE-BENCH.md")
            if "PRIVATE BENCH IMAGE" not in self.t.read("etc/issue"):
                bad.append("the private bench image does not say on its console what it is")
        else:
            docs.append("VOCODER-NOTICE.md")
            if self.source and not self._same("usr/share/doc/smartspot/VOCODER-NOTICE.md", "image/VOCODER-NOTICE.md"):
                bad.append("usr/share/doc/smartspot/VOCODER-NOTICE.md is not the one of this source tree")
        for n in docs:
            if not self.t.isfile("usr/share/doc/smartspot/" + n):
                bad.append("usr/share/doc/smartspot/%s is not there" % n)
        return bad

    def check_voice(self):
        """the voice: only the one the image asked for, and exactly that: pico2wave with the daemon's own command, or Piper and en_US-kristin-medium as pinned"""
        bad = []
        card = VOICE_PINS[2][0]
        pico = [what for what, there in ((PICO_PACKAGE, PICO_PACKAGE in installed_packages(self.t.read("var/lib/dpkg/status"))),
                                         (PICO_PROGRAM, self.t.exists(PICO_PROGRAM))) if there]
        if self.voice != "kristin" and self.t.exists(os.path.dirname(card)):
            bad.append(os.path.dirname(card) + " is in the image: the card of a voice, in an image that did not ask for one")
        if self.voice == "none":
            if pico:
                bad.append("pico2wave is in the image (%s), which did not ask for it: SMARTSPOT_PICO=1 is --voice pico" % " and ".join(pico))
            return bad
        conf = self.t.read("etc/smartspotd/smartspotd.conf")
        if conf_all(conf, "audio", "announce_mode") != ["voice"]:
            bad.append("[audio] announce_mode is %s, not voice: the announcements would not be spoken"
                       % (" / ".join(conf_all(conf, "audio", "announce_mode")) or "not there"))
        if self.voice == "pico":
            return bad + self._pico(conf, pico)
        if conf_all(conf, "audio", "tts_cmd") != [TTS_KRISTIN]:
            bad.append("[audio] tts_cmd is %s, not the voice's: %s" % (shown(conf_all(conf, "audio", "tts_cmd")), TTS_KRISTIN))
        if pico:
            bad.append("pico2wave is in the image beside the voice")
        if not self.t.isfile(card):
            bad.append(card + " is not there (the voice's model card, which says its licence)")
        elif self._sha256(card) != PINS.get(VOICE_PINS[2][1]):
            bad.append(card + " is not the voice's card of pins.conf")
        if not PIPER_FILES:
            return bad + ["image/voice/ has no list of what Piper unpacks to (the release of PIN_PIPER_URL): nothing to compare with"]
        found = self._piper_tree(bad)
        if found is None:
            return bad + [PIPER_DIR + " is not there: an image that asked for the voice, without Piper"]
        release = os.path.basename(os.path.dirname(PINS.get("PIN_PIPER_URL", "")))
        voice = {path: ("file", PINS.get(key, "")) for path, key in VOICE_PINS[:2]}
        want = dict(PIPER_FILES, **voice)
        for path in sorted(set(want) | set(found)):
            have, should = found.get(path), want.get(path)
            low = os.path.basename(path).lower()
            if should is None:
                model = low.endswith((".onnx", ".onnx.json")) or "lessac" in low or OTHER_VOICE.search(low)
                bad.append("%s: %s that is not part of Piper %s or of the voice" % (path, "a voice model" if model else "something", release))
            elif have is None:
                bad.append(path + " is not there")
            elif have != should:
                whose = "en_US-kristin-medium's (pins.conf)" if path in voice else "Piper %s's (image/voice/)" % release
                bad.append("%s is not %s: %s %s, wanted %s %s" % (path, whose, have[0], have[1], should[0], should[1]))
        return bad

    def _pico(self, conf, pico):
        """--voice pico: pico2wave from its package, with its en-US data, and smartspotd speaking with its own command"""
        bad = []
        if conf_all(conf, "audio", "tts_cmd") != [""]:
            bad.append("[audio] tts_cmd is %s, not empty: smartspotd speaks with its own command, %s, only when it is"
                       % (shown(conf_all(conf, "audio", "tts_cmd")), TTS_PICO))
        if PICO_PACKAGE not in pico:
            bad.append("the package %s is not installed: no pico2wave, in an image that asked for it" % PICO_PACKAGE)
        if not (self.t.isfile(PICO_PROGRAM) and self.t.owner(PICO_PROGRAM)[2] & 0o111):
            bad.append(PICO_PROGRAM + " is not there as a program")
        for path in PICO_EN_US:
            if not self.t.isfile(path):
                bad.append(path + " is not there: pico2wave -l en-US has nothing to speak with")
        try:
            with open(self.t.p(DAEMON), "rb") as fh:
                own = TTS_PICO.encode() + b"\0" in fh.read()
        except OSError:
            own = False
        if not own:
            bad.append("%s does not speak with %s when [audio] tts_cmd is empty" % (DAEMON, TTS_PICO))
        return bad

    def _sha256(self, path):
        h = hashlib.sha256()
        with open(self.t.p(path), "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def _piper_tree(self, bad):
        """{path: ("file", sha256) or ("link", where it points)} of what is in PIPER_DIR (its directories aside), each root's and
        nobody else's to change (bad gets what is not): the program and its directories 0755, its files and the voice 0644 or 0755.
        None: PIPER_DIR is not a directory."""
        top = self.t.p(PIPER_DIR)
        if os.path.islink(top) or not os.path.isdir(top):
            return None
        found = {}
        if self.t.owner(PIPER_DIR) != (0, 0, 0o755):
            bad.append("%s: owner %d:%d mode %o" % ((PIPER_DIR,) + self.t.owner(PIPER_DIR)))
        for dirpath, dirs, files in os.walk(top):
            for name in dirs + files:
                path = os.path.join(dirpath, name)[len(self.t.root) + 1:]
                st = os.lstat(self.t.p(path))
                uid, gid, mode = self.t.owner(path)
                if stat.S_ISLNK(st.st_mode):
                    found[path] = ("link", os.readlink(self.t.p(path)))
                    continue
                if stat.S_ISREG(st.st_mode):
                    found[path] = ("file", self._sha256(path))
                    ok = mode == 0o755 if path == PIPER_DIR + "/piper" else mode in (0o644, 0o755)
                else:
                    if not stat.S_ISDIR(st.st_mode):
                        found[path] = ("special file", "")
                    ok = mode == 0o755
                if (uid, gid) != (0, 0) or not ok:
                    bad.append("%s: owner %d:%d mode %o" % (path, uid, gid, mode))
        return found

    # ---- the screen at the unit -----------------------------------------------------------------------------

    def check_screen(self):
        """the screen at the unit: a quiet start with the logo, from both initramfses, then the console that is switched on for it"""
        bad = []
        # the console with the setup information and the dashboard: its units, as in the source, and switched on
        for unit, wants in SCREEN_UNITS.items():
            path = "etc/systemd/system/" + unit
            if not self.t.isfile(path):
                bad.append(path + " is not there: nothing would ever draw on the screen")
            elif self.source and not self._same(path, "image/systemd/" + unit):
                bad.append(path + " is not the one of this source tree")
            if self.t.exists(path + ".d"):
                bad.append(path + ".d changes it")
            if wants and self.t.link("etc/systemd/system/%s/%s" % (wants, unit)) != "/" + path:
                bad.append("%s is not enabled (%s)" % (unit, wants))
            if wants and "enable " + unit not in lines_of(self.t.read("etc/systemd/system-preset/00-smartspot.preset")):
                bad.append("the preset lacks 'enable %s'" % unit)
        # the way back when that console does not come: a login prompt with the unit's name on the first console
        if self.t.link("etc/systemd/system/getty.target.wants/getty@tty1.service") is None or self.masked("getty@tty1.service"):
            bad.append("getty@tty1.service is not enabled: without the screen's program the first console would stay with the last message of the start")
        # what that console shows: the unit's name in the head of the dashboard, and what its Wi-Fi does while there is no dashboard
        for name, word, what in SCREEN_WORDS:
            if word not in self.t.read("usr/local/lib/smartspot-setup/smartspot_setup/" + name):
                bad.append("%s: %s" % (name, what))
        bad += self._splash_installed()
        # the words for a quiet start with the logo
        words = self.t.read("cmdline.txt", firmware=True).split()
        for w in SPLASH_WORDS:
            if words.count(w) != 1:
                bad.append("cmdline.txt has '%s' %s" % (w, "%d times" % words.count(w) if w in words else "nowhere: the start shows its messages, not the logo"))
        for w in words:
            if SPLASH_AGAINST.fullmatch(w) and w != "console=tty1":
                bad.append("cmdline.txt has '%s', which is against a quiet start with the logo" % w)
        if words.count("console=tty1") != 1:
            bad.append("cmdline.txt does not name the first console (console=tty1) exactly once")
        bad += self._firmware_takes()
        kernels = {k.rsplit("-rpi-", 1)[-1]: k for k in self.t.ls("lib/modules") if os.path.isdir(self.t.p("lib/modules/" + k + "/kernel"))}
        for flavour, name in INITRAMFS.items():
            if flavour not in kernels:
                bad.append("no kernel *-rpi-%s for %s" % (flavour, name))
                continue
            bad += ["boot partition: %s: %s" % (name, b) for b in self._initramfs(name, kernels[flavour])]
        return bad

    def _splash_installed(self):
        """Plymouth at its pinned version, with the theme of this source tree, chosen."""
        bad = []
        pk = installed_packages(self.t.read("var/lib/dpkg/status", 16 << 20))
        want = PINS.get("PIN_PLYMOUTH_VERSION")
        for name in ("plymouth", "libplymouth5"):
            if name not in pk:
                bad.append("%s is not installed: no logo while the unit starts" % name)
        for name, (version, source) in sorted(pk.items()):
            if source == "plymouth" and version != want:
                bad.append("%s %s is not the pinned Plymouth %s (pins.conf)" % (name, version, want))
        for n in THEME_FILES:
            if not self.t.isfile(THEME + "/" + n):
                bad.append("%s/%s is not there" % (THEME, n))
            elif self.source and not self._same(THEME + "/" + n, "image/plymouth/smartspot/" + n):
                bad.append("%s/%s is not the one of this source tree" % (THEME, n))
        if "Theme=smartspot" not in lines_of(self.t.read("etc/plymouth/plymouthd.conf")):
            bad.append("etc/plymouth/plymouthd.conf does not choose the theme smartspot")
        if not self.t.isfile(KMS_HOOK) or self.t.owner(KMS_HOOK) != (0, 0, 0o755) or (self.source and not self._same(KMS_HOOK, "image/plymouth/smartspot-kms")):
            bad.append("%s is not there as in this source tree (0755): the next initramfs would not have the display's driver" % KMS_HOOK)
        for u in ("plymouth-start.service", "plymouth-quit.service", "plymouth-quit-wait.service"):
            if self.masked(u):
                bad.append(u + " is masked")
        return bad

    def _firmware_takes(self):
        """config.txt has the firmware take the initramfs that goes with the kernel, and the display's own driver, on every board."""
        bad = []
        for kind in sorted(MATCHES):
            take, _unsure = effective(self.t.read("config.txt", firmware=True), kind)
            if "auto_initramfs=1" not in take:
                bad.append("config.txt: a %s board does not take auto_initramfs=1: it would start without an initramfs" % kind)
            if not [s for s in take if re.match(r"dtoverlay=vc4-kms-v3d(-pi[45])?(,|$)", s)]:
                bad.append("config.txt: a %s board does not take vc4-kms-v3d, the display's driver" % kind)
            for s in take:
                if re.match(r"(initramfs|ramfsfile|kernel|os_prefix|cmdline)[ =]", s):
                    bad.append("config.txt: a %s board takes another file than those looked at here (%s)" % (kind, s))
        return bad

    def _initramfs(self, name, kernel):
        """What the firmware gives that kernel to start with: the logo and what draws it, and all that Raspberry Pi OS has in it."""
        bad = []
        try:
            with open(self.t.f(name), "rb") as f:
                data = f.read()
        except OSError:
            return ["is not there"]
        try:
            with open(self.t.p("boot/initrd.img-" + kernel), "rb") as f:
                if f.read() != data:
                    bad.append("is not /boot/initrd.img-%s" % kernel)
        except OSError:
            bad.append("/boot/initrd.img-%s is not there" % kernel)
        try:
            files = initramfs.read(data)
        except ValueError as e:
            return bad + ["cannot be read: %s" % e]
        for n in INITRAMFS_STOCK:
            if initramfs.get(files, n) is None:
                bad.append("%s of Raspberry Pi OS is not in it" % n)
        # Made for every board, as Raspberry Pi OS makes it: with MODULES=dep it would have the modules of the machine that built the image
        if "MODULES=most" not in lines_of((initramfs.get(files, "conf/initramfs.conf") or b"").decode("utf-8", "replace")):
            bad.append("was not made with MODULES=most: it holds the drivers of the machine it was made on")
        if "usr/sbin/plymouthd" not in files:
            return bad + ["has no Plymouth: no logo"]
        for n in ("usr/bin/plymouth", "scripts/init-premount/plymouth", "scripts/init-bottom/plymouth", PLYMOUTH_LIB + "script.so", PLYMOUTH_LIB + "renderers/drm.so"):
            if initramfs.get(files, n) is None:
                bad.append(n + " is not in it")
        for n in [THEME + "/" + x for x in THEME_FILES] + ["etc/plymouth/plymouthd.conf"]:
            try:
                with open(self.t.p(n), "rb") as f:
                    same = f.read() == initramfs.get(files, n)
            except OSError:
                same = False
            if not same:
                bad.append("%s in it is not the image's" % n)
        # the display's driver with everything it needs (modules.dep), and what loads it (modules.alias, read by udev)
        dep = {}
        for line in self.t.read("lib/modules/%s/modules.dep" % kernel, 16 << 20).splitlines():
            path, _, needs = line.partition(":")
            dep[re.sub(r"\.ko(\.\w+)?$", "", os.path.basename(path)).replace("-", "_")] = [path] + needs.split()
        for m in KMS_MODULES:
            need = dep.get(m.replace("-", "_"))
            if not need:
                bad.append("%s is not a module of the kernel %s" % (m, kernel))
                continue
            gone = [os.path.basename(p) for p in need if initramfs.get(files, "lib/modules/%s/%s" % (kernel, p)) is None]
            if gone:
                bad.append("the display's driver %s is not whole in it: no %s" % (m, ", ".join(gone)))
        if not re.search(rb"(?m)^alias of:\S+ vc4$", initramfs.get(files, "lib/modules/%s/modules.alias" % kernel) or
                         b"") and initramfs.get(files, "lib/modules/%s/modules.alias.bin" % kernel) is None:
            bad.append("nothing in it says for which device vc4 is (modules.alias)")
        return bad

    # ---- the boot partition ---------------------------------------------------------------------------------

    def check_firmware(self):
        """the boot partition: first-boot settings intact, serial port free, sound card on, no switches left"""
        bad = []
        cmd = self.t.read("cmdline.txt", firmware=True)
        if len(cmd.strip().splitlines()) != 1:
            bad.append("cmdline.txt is not one line")
        want = r"root=PARTUUID=%s-02(\s|$)" % (re.escape(self.diskid) if self.diskid else r"[0-9a-f]{8}")
        if not re.search(want, cmd):
            bad.append("cmdline.txt does not name the root partition of this image")
        if not re.search(r"(^|\s)resize(\s|$)", cmd):
            bad.append("cmdline.txt has lost 'resize': the first boot would not grow the filesystem")
        if "console=serial0" in cmd:
            bad.append("cmdline.txt puts a console on the radio's serial port")
        # The screen at the unit: the first HDMI socket counts as connected (customize.sh, bootline.py), said once, and no mode is set
        hot = [w for w in cmd.split() if w.split("=", 1)[0].replace("-", "_") == "vc4.force_hotplug"]
        if hot != ["vc4.force_hotplug=1"]:
            bad.append("cmdline.txt: vc4.force_hotplug=1 is not there exactly once (%s): the first HDMI socket would not count as connected"
                       % (" ".join(hot) or "nothing"))
        if any(w.split("=", 1)[0] == "video" for w in cmd.split()):
            bad.append("cmdline.txt sets a mode for the display (video=): the image sets none")
        text = self.t.read("config.txt", firmware=True)
        conf = lines_of(text)
        for w in ("dtparam=audio=off", "enable_uart=1", "dtparam=i2s=on", "dtparam=i2c_arm=on", "arm_64bit=1") + \
                (("dtoverlay=wm8960-soundcard",) if self.row is None else ()):
            if w not in conf:
                bad.append("config.txt lacks " + w)
        if "dtparam=audio=on" in conf:
            bad.append("config.txt: the Pi's own audio is on")
        for name in ("ssh", "ssh.txt", "userconf", "userconf.txt", "wpa_supplicant.conf", "custom.toml", "firstrun.sh"):
            if os.path.lexists(self.t.f(name)):
                bad.append("boot partition: " + name)
        bad += self._sound_overlay(text)
        data = self.t.read("user-data", firmware=True)
        if [s for s in lines_of(data) if s != "#cloud-config"]:
            bad.append("boot partition: user-data holds settings (a user, a key or a password for every card)")
        fstab = lines_of(self.t.read("etc/fstab"))
        fw = [s.split() for s in fstab if len(s.split()) >= 4 and s.split()[1] == "/boot/firmware"]
        if len(fw) != 1 or "umask=0077" not in fw[0][3].split(","):
            bad.append("etc/fstab: /boot/firmware is not for root only (umask=0077)")
        if self.diskid:
            for s in fstab:
                m = re.match(r"PARTUUID=([0-9a-f]{8})-0\d", s)
                if m and m.group(1) != self.diskid:
                    bad.append("etc/fstab names another disk: " + s.split()[0])
        return bad

    def _sound_overlay(self, text):
        """config.txt loads the image's sound overlay, on the boards it is for only; the overlay is the pinned one,
        says what its source says, and fits every device tree of those boards."""
        bad = []
        want = "dtoverlay=" + self.overlay
        board = self.row["board"] if self.row else None
        for kind in sorted(MATCHES):
            take, unsure = effective(text, kind)
            if [s for s in unsure if SOUND_OVERLAY.match(s)]:
                bad.append("config.txt loads a sound overlay under a filter that cannot be told from here")
            sound = [s for s in take if SOUND_OVERLAY.match(s)]
            if board is None:
                if [s for s in sound if s.startswith("dtoverlay=wm8960-soundcard")] != [want] or \
                        [s for s in sound if not s.startswith(("dtoverlay=wm8960-soundcard", "dtoverlay=i2s-mmap"))]:
                    bad.append("config.txt: a %s board does not take exactly the WM8960 overlay (%s)" % (kind, ", ".join(sound) or "none"))
            elif board == kind or (board != "pi02" and board in MATCHES[kind]):
                if sound != [want]:
                    bad.append("config.txt: a %s board takes %s, not exactly %s" % (kind, ", ".join(sound) or "no sound overlay", want))
                for w in ("enable_uart=1", "dtparam=i2c_arm=on", "dtparam=i2s=on"):
                    if w not in take:
                        bad.append("config.txt: a %s board does not take %s" % (kind, w))
            elif sound:
                bad.append("config.txt: a %s board takes %s too: the image is for [%s] only" % (kind, ", ".join(sound), board))
        path = "overlays/%s.dtbo" % self.overlay
        try:
            with open(self.t.f(path), "rb") as f:
                data = f.read()
        except OSError:
            return bad + ["boot partition: %s is not there" % path]
        pin = PINS.get("PIN_TI_AIC3204_DTBO_SHA256" if self.codec == "ti" else "PIN_WM8960_DTBO_SHA256")
        if hashlib.sha256(data).hexdigest() != pin:
            bad.append("boot partition: %s is not the pinned one (%s): it has %s" % (path, pin, hashlib.sha256(data).hexdigest()))
        try:
            overlay = fdt.parse(data)
        except ValueError as e:
            return bad + ["boot partition: %s is no device tree overlay (%s)" % (path, e)]
        bad += ["%s: %s" % (path, b) for b in self._overlay_says(overlay)]
        for name in (self.row["dtbs"] if self.row else ()):
            try:
                with open(self.t.f(name + ".dtb"), "rb") as f:
                    base = fdt.parse(f.read())
            except (OSError, ValueError) as e:
                bad.append("boot partition: %s.dtb, a device tree of the %s, cannot be read (%s)" % (name, board, e))
                continue
            missing = fdt.unresolved(overlay, base)
            if missing:
                bad.append("%s does not fit %s.dtb: it needs %s, which that tree does not have" % (path, name, ", ".join(missing)))
            sym = fdt.symbols(base)
            if self.codec == "wm8960" and sym.get("i2s") != sym.get("i2s_clk_producer"):
                bad.append("%s.dtb: the WM8960's I2S (label i2s) is not the block that drives the clocks (i2s_clk_producer)" % name)
            if self.codec == "ti" and not sym.get("i2s_clk_consumer"):
                bad.append("%s.dtb has no I2S block that takes its clocks from the codec (i2s_clk_consumer)" % name)
            models = {c for c in self.row["compatible"] if c.startswith("raspberrypi,")}
            if not set(fdt.strings(base.props.get("compatible", b""))) & models:
                bad.append("%s.dtb says it is %s, not one of %s" % (name, fdt.strings(base.props.get("compatible", b"")),
                                                                    ", ".join(sorted(models))))
        return bad

    def _overlay_says(self, overlay):
        """What the overlay's source says, read back from the compiled file."""
        bad, nodes = [], {}
        for path, node in overlay.walk():
            for c in fdt.strings(node.props.get("compatible", b"")):
                nodes.setdefault(c, []).append((path, node))
        fix = fdt.fixups(overlay)

        def one(compatible):
            found = nodes.get(compatible, [])
            if len(found) != 1:
                bad.append("%d nodes are %s, not one" % (len(found), compatible))
                return None, None
            return found[0]

        clock = [fdt.cells(n.props.get("clock-frequency", b"")) for _, n in nodes.get("fixed-clock", [])]
        if self.codec == "ti":
            path, codec = one("ti,tlv320aic32x4")
            if codec is not None:
                if fdt.cells(codec.props.get("reg", b"")) != [0x18]:
                    bad.append("the TLV320AIC3204 is not at I2C address 0x18")
                reset = fdt.cells(codec.props.get("reset-gpios", b""))
                if reset[1:] != [26, 1] or "%s:reset-gpios:0" % path not in fix.get("gpio", []):
                    bad.append("the reset line is not GPIO 26, active low (flag 1): %s" % reset[1:])
            if clock != [[12000000]]:
                bad.append("the master clock is not one 12 MHz oscillator: %s" % clock)
            one("as,audiosense-pi")
            for label in ("i2c1", "i2s_clk_consumer", "sound", "gpio"):
                if label not in fix:
                    bad.append("it does not use the base tree's %s" % label)
        else:
            _path, codec = one("wlf,wm8960")
            if codec is not None and fdt.cells(codec.props.get("reg", b"")) != [0x1a]:
                bad.append("the WM8960 is not at I2C address 0x1a")
            if clock != [[12288000]]:
                bad.append("the master clock (MCLK) is not one fixed 12.288 MHz clock: %s" % clock)
            _path, card = one("simple-audio-card")
            if card is not None and fdt.strings(card.props.get("simple-audio-card,routing", b"")) != WM8960_ROUTING:
                bad.append("the card's routes are not those of the driver's source")
            for label in ("i2c1", "i2s", "sound"):
                if label not in fix:
                    bad.append("it does not use the base tree's %s" % label)
        return bad

    # ---- all of them ----------------------------------------------------------------------------------------

    def names(self):
        return [n[6:] for n in dir(self) if n.startswith("check_")]

    def run(self, out=sys.stdout):
        failed = 0
        order = ["host_keys", "authorized_keys", "private_keys", "passwords", "sudo", "ssh_server", "tailscale", "packages", "networks",
                 "setup_secret", "identity", "leftovers", "ownership", "units", "daemon", "users", "setup_package",
                 "hardware", "driver", "not_for_handing_out", "vocoder", "voice", "firmware", "screen"]
        assert sorted(order) == sorted(self.names()), "a check is missing from the order"
        for name in order:
            fn = getattr(self, "check_" + name)
            try:
                bad = fn()
            except OSError as e:
                bad = ["could not be checked: %s" % e]
            what = (fn.__doc__ or name).strip()
            if bad:
                failed += 1
                out.write("FAIL  %s\n" % what)
                for b in bad[:12]:
                    out.write("        %s\n" % b)
                if len(bad) > 12:
                    out.write("        ... %d more\n" % (len(bad) - 12))
            else:
                out.write("ok    %s\n" % what)
        out.write("\n%d checks, %d failed %s\n" % (len(order), failed, scope(self.profile, self.target, self.with_plugin, self.voice)))
        return failed


def main(argv):
    opts = {"--root": "", "--firmware": "", "--profile": "public", "--diskid": "", "--hostname": PER_UNIT,
            "--source": "", "--dev-keys": "", "--plugin-sha256": "", "--ti-output-max": "", "--target": "legacy", "--vocoder": "none",
            "--voice": "none"}
    args = list(argv)
    while args:
        a = args.pop(0)
        if a in opts and args:
            opts[a] = args.pop(0)
        else:
            sys.stderr.write(__doc__)
            return 2
    if not opts["--root"] or not opts["--firmware"] or opts["--profile"] not in ("public", "dev", "bench"):
        sys.stderr.write(__doc__)
        return 2
    keys = []
    if opts["--dev-keys"]:
        with open(opts["--dev-keys"], encoding="utf-8") as f:
            keys = lines_of(f.read())
    try:
        checks = Checks(Tree(opts["--root"], opts["--firmware"]), opts["--profile"], opts["--diskid"], opts["--hostname"],
                        opts["--source"], keys, opts["--plugin-sha256"], opts["--ti-output-max"], opts["--target"], opts["--vocoder"],
                        opts["--voice"])
    except ValueError as e:
        sys.stderr.write("payload.py: %s\n" % e)
        return 2
    return 1 if checks.run() else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
