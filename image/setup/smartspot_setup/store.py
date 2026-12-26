# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; write_file() is adapted from TailChaser tools/tailchaser-helper, see image/PROVENANCE.md
# TailChaser d18734d (GPL-3.0-or-later, its authors: image/LICENSES/TailChaser-AUTHORS); changed for SmartSPOT, December 2026.
"""Files that hold settings and secrets: written whole or not at all, with the
mode they are meant to have from the first byte on.

The unit's own setup secret (the passphrase of its setup network) is made
here, once, on the unit itself: no two units share one and the image holds
none.
"""
import json
import os
import secrets
import uuid

# What a person can read off a screen and type on a phone without mistakes:
# no 0/o, 1/l/i.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def write_file(path, text, mode, uid=None, gid=None):
    """Replace a file in a directory only root writes to."""
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    try:
        os.fchmod(fd, mode)             # a file left over from before keeps no wider mode
        if uid is not None or gid is not None:
            os.fchown(fd, -1 if uid is None else uid, -1 if gid is None else gid)
        left = memoryview(data)
        while left:                     # a card that is nearly full takes a part of it, and says so at the next try only
            left = left[os.write(fd, left):]
        os.fsync(fd)
    except OSError:
        os.remove(tmp)
        raise
    finally:
        os.close(fd)
    os.replace(tmp, path)


def write_fat(path, text):
    """A file on the firmware partition. FAT keeps no owner and no mode, and
    the Pi's own tools write there in place; so does this."""
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_text(path, limit=256 * 1024):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as f:
        return f.read(limit).decode("utf-8", "replace")


def new_secret(groups=3, per=4):
    """abcd-efgh-jkmn: 12 characters out of 31, about 59 bits."""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(per)) for _ in range(groups))


def new_uuid():
    return str(uuid.UUID(bytes=secrets.token_bytes(16), version=4))


class State:
    """state.json in the state directory: root only (0700 / 0600).

    ap          {uuid, ssid, psk}: this unit's setup network
    verified    the Wi-Fi profiles, by UUID, that have connected at least once
    last_error  why the last try to join a network failed (never a passphrase)
    country     the Wi-Fi regulatory domain, when somebody chose one
    setup_ap    False: never start the setup network (a unit on a cable)
    claim       this unit's setup code: what the pages on the normal network ask for
    https_front the unit's name on its tailnet that the pages answer for behind Tailscale
                Serve, when private HTTPS was switched on on the System page (tailhttps.py)
    restore     the last restore of the settings, and whether it came to its end (backup.py)
    """

    def __init__(self, env):
        self.env = env
        self.path = env.state_dir + "/state.json"
        self.data = {}
        self.load()

    def load(self):
        self.data = {}
        text = read_text(self.path)
        if text:
            try:
                d = json.loads(text)
                if isinstance(d, dict):
                    self.data = d
            except ValueError:
                # Unreadable: start again rather than stop the box from coming up.
                try:
                    os.replace(self.path, self.path + ".unreadable")
                except OSError:
                    pass
        return self.data

    def save(self):
        os.makedirs(self.env.state_dir, mode=0o700, exist_ok=True)
        os.chmod(self.env.state_dir, 0o700)
        write_file(self.path, json.dumps(self.data, indent=1, sort_keys=True) + "\n", 0o600)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        if self.data.get(key) != value:
            self.data[key] = value
            self.save()


def ensure_claim(state):
    """This unit's setup code: made on its first start, the same until somebody changes it."""
    code = state.get("claim")
    if isinstance(code, str) and len(code) >= 12:
        return code
    code = new_secret()
    state.set("claim", code)
    return code


def unit_suffix(env):
    """Four characters that tell this unit from the next one, for the name of
    its setup network: the end of the board's serial number. Not a secret."""
    for path in ("/sys/firmware/devicetree/base/serial-number", "/proc/device-tree/serial-number"):
        s = "".join(c for c in read_text(env.p(path), 64) if c.isalnum())
        if len(s) >= 4:
            return s[-4:].upper()
    s = "".join(c for c in read_text(env.p("/etc/machine-id"), 64) if c in "0123456789abcdef")
    if len(s) >= 4 and s != "uninitialized":
        return s[-4:].upper()
    return "".join(secrets.choice("0123456789ABCDEF") for _ in range(4))


def ensure_identity(env, state, prefix="SmartSPOT-Setup"):
    """This unit's setup network: made on its first start, the same from then on."""
    ap = state.get("ap")
    if (isinstance(ap, dict) and isinstance(ap.get("psk"), str) and len(ap["psk"]) >= 12
            and isinstance(ap.get("uuid"), str) and isinstance(ap.get("ssid"), str) and ap["ssid"]):
        return ap
    ap = {"uuid": new_uuid(), "ssid": "%s-%s" % (prefix, unit_suffix(env)), "psk": new_secret()}
    state.set("ap", ap)
    return ap
