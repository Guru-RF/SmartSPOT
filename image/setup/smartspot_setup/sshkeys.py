# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; adapted from TailChaser tools/tailchaser-helper ("SSH keys"), see image/PROVENANCE.md
# TailChaser d18734d (GPL-3.0-or-later, its authors: image/LICENSES/TailChaser-AUTHORS); changed for SmartSPOT, December 2026.
"""SSH public keys of the login user: who may log in over SSH.

The image has no key in it and its SSH server is off. A key is added by the
operator, on the unit: on the setup pages, from a file on the boot partition,
or with `smartspot-helper ssh-add`. The first key switches the SSH server on.
Nothing here ever switches it off.

Only public keys are taken, one on a line, with nothing before the key type
(no options). A private key is refused and not written anywhere.
"""
import base64
import hashlib
import json
import os
import re

from .store import read_text
from .validate import Refused, clean

MAX_KEYS = 32
RSA_MIN_BITS = 3072
KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")
EC_POINT = {"nistp256": (256, 65), "nistp384": (384, 97), "nistp521": (521, 133)}
SERVICE_USERS = ("root", "smartspot", "smartspot-setup")


def blob_fields(blob):
    out, i = [], 0
    while i < len(blob):
        n = int.from_bytes(blob[i:i + 4], "big")
        if i + 4 + n > len(blob):
            return None
        out.append(blob[i + 4:i + 4 + n])
        i += 4 + n
    return out


def key_of(kind, b64):
    """{type, bits, fingerprint} of a public key, None when it is not a whole key of that type."""
    try:
        blob = base64.b64decode(b64, validate=True)
    except ValueError:
        return None
    f = blob_fields(blob)
    if not f or f[0] != kind.encode():
        return None
    bits = 0
    if kind == "ssh-ed25519":
        if len(f) != 2 or len(f[1]) != 32:
            return None
        bits = 256
    elif kind.startswith("ecdsa-sha2-") and kind in KEY_TYPES:
        bits, point = EC_POINT[kind[11:]]
        if len(f) != 3 or f[1] != kind[11:].encode() or len(f[2]) != point or f[2][:1] != b"\x04":
            return None
    elif kind == "ssh-rsa":
        if len(f) != 3:
            return None
        bits = int.from_bytes(f[2], "big").bit_length()
    else:
        return None
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return {"type": kind, "bits": bits, "fingerprint": fp}


def parse_line(line):
    """The key on a line of authorized_keys, None for anything else. Options before the key are skipped."""
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    parts = s.split()
    for i in range(len(parts) - 1):
        if re.fullmatch(r"[a-z0-9][a-z0-9@.-]{2,63}", parts[i]):
            key = key_of(parts[i], parts[i + 1])
            if key:
                key["comment"] = clean(" ".join(parts[i + 2:]), 200)
                return key
    return None


def new_key(text):
    """(key, the line to add) for what was pasted."""
    if "PRIVATE KEY" in text:
        raise Refused("That is a private key, which stays on your computer: paste the line of the .pub file")
    text = text.strip()
    if not text:
        raise Refused("Paste a public key: one line, ssh-ed25519 AAAA... you@computer")
    if "\n" in text or "\r" in text:
        raise Refused("One key at a time, on one line")
    if len(text) > 8192:
        raise Refused("Too long for a public key")
    parts = text.split(None, 2)
    if parts[0] not in KEY_TYPES:
        raise Refused("The line starts with the key type: ssh-ed25519, ecdsa-sha2-nistp256 (384, 521) or "
                      "ssh-rsa, with nothing before it")
    key = key_of(parts[0], parts[1]) if len(parts) >= 2 else None
    if not key:
        raise Refused("Not a whole %s key: copy the line again" % parts[0])
    if key["type"] == "ssh-rsa" and key["bits"] < RSA_MIN_BITS:
        raise Refused("An RSA key of %d bits: %d or more, or an ed25519 key (ssh-keygen -t ed25519)"
                      % (key["bits"], RSA_MIN_BITS))
    comment = parts[2] if len(parts) > 2 else ""
    if len(comment) > 200 or any(not c.isprintable() for c in comment):
        raise Refused("The comment after the key: up to 200 characters, no tabs or control characters")
    key["comment"] = comment
    return key, " ".join(parts)


def ssh_user(env):
    """(name, home, uid, gid) of the login user the keys are for; name "" when there is none."""
    name = ""
    for line in read_text(env.conf_dir + "/system.conf", 4096).splitlines():
        if line.startswith("SSH_USER="):
            name = line[9:].strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name) or name in SERVICE_USERS:
        return "", "", 0, 0
    if env.test:
        return name, env.p("/home/" + name), os.getuid(), os.getgid()
    import pwd
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        return "", "", 0, 0
    if pw.pw_uid < 1000:
        return "", "", 0, 0
    return name, pw.pw_dir, pw.pw_uid, pw.pw_gid


def as_user(env, uid, gid, fn):
    """fn() with the rights of the login user, not root's: whatever that user has
    put in its own home (a link to somewhere else), root does not follow it."""
    if env.test:
        return fn()
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.close(r)
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            os.umask(0o077)
            os.write(w, json.dumps(fn()).encode())
            code = 0
        except BaseException as e:      # pylint: disable=broad-except
            try:
                os.write(w, str(e).encode()[:300])
            except OSError:
                pass
        os._exit(code)
    os.close(w)
    data = b""
    while True:
        chunk = os.read(r, 65536)
        if not chunk:
            break
        data += chunk
    os.close(r)
    _, st = os.waitpid(pid, 0)
    if st != 0:
        raise Refused("Cannot get at the keys: " + clean(data.decode("utf-8", "replace"), 300))
    return json.loads(data)


def keys_read(home):
    try:
        fd = os.open(home + "/.ssh/authorized_keys", os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, errors="replace") as f:
        return f.read(1 << 20).splitlines()


def keys_write(home, lines):
    d = home + "/.ssh"
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = d + "/authorized_keys.new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(line + "\n" for line in lines))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, d + "/authorized_keys")
    return True


def status(env):
    name, home, uid, gid = ssh_user(env)
    out = {"user": name, "keys": [], "max": MAX_KEYS, "running": False}
    if not name:
        return out
    try:
        lines = as_user(env, uid, gid, lambda: keys_read(home))
    except (Refused, OSError):
        lines = []
    out["keys"] = [k for k in map(parse_line, lines) if k]
    out["running"] = env.systemctl("is-active", "--quiet", "ssh.service", timeout=8)[0] == 0
    return out


def need_user(env):
    name, home, uid, gid = ssh_user(env)
    if not name:
        raise Refused("No login user is set for SSH on this box (SSH_USER in /etc/smartspot-setup/system.conf)")
    return home, uid, gid


def add(env, text):
    """One public key for the login user. The SSH server is switched on with the first one."""
    key, line = new_key(text)
    home, uid, gid = need_user(env)
    lines = as_user(env, uid, gid, lambda: keys_read(home))
    have = [k for k in map(parse_line, lines) if k]
    same = [k for k in have if k["fingerprint"] == key["fingerprint"]]
    if same:
        raise Refused("This key is there already" + (" (%s)" % same[0]["comment"] if same[0]["comment"] else ""))
    if len(have) >= MAX_KEYS:
        raise Refused("%d keys at most: remove one first" % MAX_KEYS)
    as_user(env, uid, gid, lambda: keys_write(home, lines + [line]))
    enable_server(env)
    return key


def enable_server(env):
    """A key is of no use without the SSH server. Its host keys are this
    unit's own: made on its first boot, or here when they are not there yet.
    The image never carries any."""
    enabled = env.systemctl("is-enabled", "--quiet", "ssh.service", timeout=8)[0] == 0
    active = env.systemctl("is-active", "--quiet", "ssh.service", timeout=8)[0] == 0
    if enabled and active:
        return
    env.run(["ssh-keygen", "-A"], 60)
    if not enabled:
        env.systemctl("enable", "ssh.service")
    if not active:
        # --no-block: this also runs early in the boot (a key left on the boot
        # partition), ordered before the network, and must not wait for a unit
        # that itself waits for the network.
        env.systemctl("start", "--no-block", "ssh.service")


def remove(env, fingerprint):
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint or ""):
        raise Refused("usage: ssh-remove SHA256:<fingerprint>")
    home, uid, gid = need_user(env)
    lines = as_user(env, uid, gid, lambda: keys_read(home))
    keep = [line for line in lines if (parse_line(line) or {}).get("fingerprint") != fingerprint]
    if len(keep) == len(lines):
        raise Refused("That key is not there any more")
    as_user(env, uid, gid, lambda: keys_write(home, keep))
