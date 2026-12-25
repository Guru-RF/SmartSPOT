# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""This unit's name on its local network: smartspot-xxxx.local, its own from its first start on, and changed only by its owner.

An image is copied onto many cards, so a name in it would be the same on all of them. The image therefore carries the name
smartspot (TEMPLATE) and a note that the unit still has to get one of its own (PENDING). At the first start, before the
network, mDNS, cloud-init and the setup service come up (smartspot-hostname.service), first_start() makes one: smartspot-
and four small letters or digits, drawn from the kernel's random numbers (secrets). Nothing of the card, the board, its
serial number or network address, the machine's identity or the image goes into it. It is written to /etc/hostname, then
to /etc/hosts, then given to the kernel, and the note is taken away: from then on it is this unit's name at every start,
until somebody changes it: on the System page (rename()), with hostname = in smartspot-setup.txt (provision.py), or by
hand. A name that is not the template when the note is still there was given on purpose, or was made by a start that
ended half way: it is kept, and the rest is finished.

Four characters are 36^4 = 1 679 616 names: two units with the same name on one network are unlikely, not impossible.
mDNS (Avahi) then calls the second one smartspot-xxxx-2.local, which the pages answer to as well (portal.Shared.is_mine);
the unit's own address always works, and either unit can be given another name on the System page. No name is ever
changed by itself because of that.

An image built with SMARTSPOT_HOSTNAME has that name and no note: every card of it has that name, as before.

rename() is the System page's: a name the owner chooses, put in the same places and handed to the kernel through
systemd-hostnamed (so NetworkManager hears of it), with what mDNS announces changed too. What it does not change: the
callsign, the setup code, the networks, SSH, and the unit's name on a tailnet, which is Tailscale's own. When a step does
not take, what was there is put back.

That last one takes a step of its own (keep_tailnet_name). tailscaled tells the tailnet the unit's hostname when it starts,
not while it runs, unless Tailscale was given a name of its own for the unit; and the tailnet names the unit after what it
hears when that is new, unless an admin named it there (Tailscale's "auto-generate from OS hostname"). Seen with the card's
1.106.4 and a stand-in control server (not part of this repository). Without that step, a unit that joined without a
name for Tailscale would be renamed on its tailnet at its next start, and its private HTTPS, which is for the old name, would
stop. So before the new name, Tailscale is given the name it has now as its own, `tailscale set --hostname`: on the tailnet
nothing changes, now or later. A join or a leave under way, a tailscaled that failed or does not answer, settings that cannot
be read, or a `set` that did not take: then the name is not changed at all.
"""
import os
import re
import secrets
import stat
import string
import time

from .store import read_text, write_file
from .validate import Refused, clean
from . import tailscale, validate

TEMPLATE = "smartspot"                              # the name in the image, until the first start
PREFIX = "smartspot-"
ALPHABET = string.ascii_lowercase + string.digits
SUFFIX = 4
PENDING = "/etc/smartspot-setup/unit-name.pending"  # the image's note: this unit has no name of its own yet
HOSTNAME = "/etc/hostname"
HOSTS = "/etc/hosts"
KERNEL = "/proc/sys/kernel/hostname"
LOOPBACK = "127.0.1.1"                              # the address Debian gives the host's own name
NOT_NAMES = ("localhost", "localhost-localdomain", "ip6-localhost", "ip6-loopback")
AVAHI = ("busctl", "--timeout=5", "call", "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server")


def make(choice=secrets.choice):
    """A new name: smartspot- and SUFFIX small letters or digits. choice: where they come from (the tests give their own)."""
    return PREFIX + "".join(choice(ALPHABET) for _ in range(SUFFIX))


def current(env):
    """The name in /etc/hostname; "" when it is none that could be a name."""
    name = read_text(env.p(HOSTNAME), 256).strip().lower()
    return name if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name) else ""


def kernel(env):
    """The name the kernel has now."""
    return read_text(env.p(KERNEL), 256).strip()


def hosts_with(text, old, new):
    """/etc/hosts with new where old was on the line of 127.0.1.1, and old.something as new.something; every other name on it
    and every other line as they were. Without such a line, one is added."""
    lines, found = text.split("\n"), False
    for i, line in enumerate(lines):
        m = re.fullmatch(r"(\s*%s)(\s+)([^#]*?)(\s*#.*)?" % re.escape(LOOPBACK), line)
        if not m:
            continue
        names = m.group(3).split()
        if not names:
            continue
        found = True
        out = []
        for n in names:
            if old and n == old:
                n = new
            elif old and n.startswith(old + "."):
                n = new + n[len(old):]
            if n not in out:
                out.append(n)
        if new not in out:
            out.insert(0, new)
        lines[i] = m.group(1) + m.group(2) + " ".join(out) + (m.group(4) or "")
    if not found:
        if lines and lines[-1] == "":
            lines.insert(len(lines) - 1, "%s\t\t%s" % (LOOPBACK, new))
        else:
            lines.append("%s\t\t%s" % (LOOPBACK, new))
    out = "\n".join(lines)
    return out if out.endswith("\n") else out + "\n"


def names_in_hosts(text):
    """The names on the line(s) of 127.0.1.1."""
    names = []
    for line in text.split("\n"):
        m = re.fullmatch(r"\s*%s\s+([^#]*?)(\s*#.*)?" % re.escape(LOOPBACK), line)
        if m:
            names += m.group(1).split()
    return names


def _put(env, path, text):
    """Replace the file whole (store.write_file: written beside it and renamed over it), with the owner and mode it had."""
    p = env.p(path)
    try:
        st = os.stat(p)
        mode, uid, gid = stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid
    except FileNotFoundError:
        mode, uid, gid = 0o644, None, None
    write_file(p, text, mode, uid, gid)


def _kernel_put(env, name):
    """The kernel's name, without systemd: at the first start, before D-Bus is there, or when systemd-hostnamed does not answer."""
    fd = os.open(env.p(KERNEL), os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
    try:
        os.write(fd, name.encode("ascii"))
    finally:
        os.close(fd)


def _sync_dir(env, path):
    try:
        fd = os.open(env.p(os.path.dirname(path)), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# ---- the first start ---------------------------------------------------------------------------------

def first_start(env, choice=secrets.choice, log=lambda text: None):
    """smartspot-hostname.service: a name of this unit's own, when the image's note says it has none yet. (name, made): made is
    False when a name was there already (given on purpose, or made by a start that ended half way) and is kept. None when there
    is no note: nothing is done, ever again."""
    if not os.path.isfile(env.p(PENDING)):
        return None
    name, made = current(env), False
    if not name or name == TEMPLATE:
        name, made = make(choice), True
        _put(env, HOSTNAME, name + "\n")            # first: from here on it is this unit's name
    hosts = read_text(env.p(HOSTS), 65536)
    want = hosts_with(hosts, TEMPLATE, name)
    if want != hosts:
        _put(env, HOSTS, want)
    try:
        _kernel_put(env, name)
    except OSError as e:
        log("the kernel did not take the name %s now (%s): it has it from the next start" % (name, e.strerror or e))
    os.remove(env.p(PENDING))
    _sync_dir(env, PENDING)
    log("this unit's name: %s.local (%s)" % (name, "made at its first start" if made else "kept: it was there already"))
    return name, made


# ---- the owner's name, from the System page --------------------------------------------------------

def check(text):
    """The name the owner typed, as it will be written: one DNS label, a to z, 0 to 9 and -."""
    if not isinstance(text, str):
        raise Refused("Bad request: name")
    name = text.strip().lower()
    if name.endswith(".local"):
        name = name[:-len(".local")]
    if not name:
        raise Refused("Give the new name of the unit")
    try:
        name = validate.hostname(name)
    except Refused:
        raise Refused("Not a name for the local network: one to 63 letters a to z, digits and -, not starting or ending with -, "
                      "without dots (.local is added by itself)") from None
    if name in NOT_NAMES or name.isdigit():
        raise Refused("That name is not to be given to a unit")
    return name


def _avahi(env, name):
    """What mDNS announces: changed now, through Avahi's own interface. (Avahi does not follow the kernel's name by itself.)
    "announced" (and as what, when another device has the name already) or "later" (with the next start of Avahi)."""
    rc, _, _ = env.run(list(AVAHI) + ["SetHostName", "s", name], timeout=10)
    if rc != 0:
        return "later", ""
    rc, out, _ = env.run(list(AVAHI) + ["GetHostName"], timeout=10)
    m = re.fullmatch(r's "([a-z0-9-]{1,63})"', out.strip()) if rc == 0 else None
    return "announced", m.group(1) if m else ""


TS_STATE = "/var/lib/tailscale/tailscaled.state"     # the card's Tailscale keeps its keys and settings there (tailscaled.service)
BUSY = ("active", "activating", "deactivating", "reloading")


def keep_tailnet_name(env, old, log=lambda text: None, sleep=time.sleep):
    """Before the unit's own name changes: its name on a tailnet stays as it is (module docstring). old: the unit's hostname now.
    Returns {"kept": the name Tailscale was given as its own now, or "", "dns": the unit's name on the tailnet, when it has one}.
    Raises Refused, with nothing changed, when that cannot be told or done. tailscaled that is off is started for the moment it
    takes, as for a leave (tailscale.down), and only on a card where it ever ran: one where it never did has nothing to keep."""
    if env.run(["tailscale", "version"], 8)[0] == 127:
        return {"kept": "", "dns": ""}                  # no Tailscale on this unit
    u = tailscale._units(env)                           # pylint: disable=protected-access
    if u[tailscale.LOGIN_UNIT] in BUSY:
        raise Refused("A Tailscale join is under way: change the name once it has ended, or after Cancel. Nothing was changed")
    if u[tailscale.LEAVE_UNIT + ".timer"] in BUSY or u[tailscale.LEAVE_UNIT + ".service"] in BUSY:
        raise Refused("Tailscale is leaving its tailnet just now: change the name in a moment. Nothing was changed")
    if u["tailscaled.service"] not in ("active", "inactive"):
        raise Refused("Tailscale is %s on this unit (see Tailscale below): whether its name on a tailnet would stay cannot be told. "
                      "Nothing was changed" % ("failed" if u["tailscaled.service"] == "failed" else "not in a state that can be read"))
    was = u["tailscaled.service"] == "active"
    if not was:
        try:
            ever = os.stat(env.p(TS_STATE)).st_size > 0
        except OSError:
            ever = False
        if not ever:
            return {"kept": "", "dns": ""}              # never on a tailnet from this card
    try:
        st = tailscale.now(env) if was else tailscale._answers(env, sleep)       # pylint: disable=protected-access
        prefs = tailscale._prefs(env) if st is not None else None               # pylint: disable=protected-access
        if st is None or prefs is None:
            raise Refused("Tailscale does not answer as it should: whether its name on a tailnet would stay cannot be told. "
                          "Nothing was changed")
        where = tailscale.place(st, prefs)
        if where is False:
            return {"kept": "", "dns": ""}              # no place on a tailnet (left, or never joined)
        own = prefs.get("Hostname")
        if where is None or not isinstance(own, str):
            raise Refused("Tailscale's settings for this unit cannot be read: whether its name on a tailnet would stay cannot be "
                          "told. Nothing was changed")
        dns = tailscale.full_name(st)
        if own:
            return {"kept": "", "dns": dns}             # a name of its own already: the tailnet does not follow the hostname
        me = st.get("Self") if isinstance(st.get("Self"), dict) else {}
        said = me.get("HostName") if isinstance(me.get("HostName"), str) else ""
        keep = said.strip().lower() if tailscale.HOSTNAME.fullmatch(said.strip().lower()) else old
        if not keep or not tailscale.HOSTNAME.fullmatch(keep):
            raise Refused("The name Tailscale has for this unit is not one it can be given as its own. Nothing was changed")
        rc, out, err = env.run(["tailscale", "set", "--hostname=" + keep], 20)
        now = tailscale._prefs(env)                     # pylint: disable=protected-access
        if rc != 0 or now is None or now.get("Hostname") != keep:
            said = (err or out or "").strip().splitlines()
            raise Refused("Tailscale's name for this unit could not be kept as it is%s. Nothing was changed" % (
                " (%s)" % clean(said[-1], 160) if said else ""))
        log("tailscale: its name on the tailnet stays %s: given to Tailscale as its own (tailscale set --hostname=%s), before the "
            "unit's own name changes" % (dns or keep, keep))
        return {"kept": keep, "dns": dns}
    finally:
        if not was:
            env.systemctl("stop", "tailscaled.service")         # off again, as it was


def rename(env, text, log=lambda text: None, sleep=time.sleep):
    """Give the unit the name the owner chose: /etc/hosts, /etc/hostname, the kernel (through systemd-hostnamed, else directly),
    mDNS; its name on a tailnet first kept as it is (keep_tailnet_name). Raises Refused when it is not a name, or when it did not
    take (and what was there is put back). Returns {"name", "was", "changed", "mdns": "announced" | "later", "as": the name mDNS
    uses when that is another one, "tailnet": the name Tailscale was given as its own now (""), "tailnet_dns": its name there}."""
    new, old = check(text), current(env)
    if new == old and kernel(env) == new:
        return {"name": new, "was": old, "changed": False, "mdns": "", "as": "", "tailnet": "", "tailnet_dns": ""}
    ts = keep_tailnet_name(env, old, log, sleep)
    saved = {}
    for path in (HOSTS, HOSTNAME):
        saved[path] = read_text(env.p(path), 65536) if os.path.isfile(env.p(path)) else None
    was_kernel = kernel(env)
    try:
        _put(env, HOSTS, hosts_with(saved[HOSTS] or "", old, new))
        _put(env, HOSTNAME, new + "\n")
        if env.run(["hostnamectl", "set-hostname", new], timeout=20)[0] != 0:
            _kernel_put(env, new)
        if current(env) != new or kernel(env) != new or new not in names_in_hosts(read_text(env.p(HOSTS), 65536)):
            raise OSError("what was written does not read back as %s" % new)
    except OSError as e:
        why = clean(e.strerror or str(e), 160)
        log("the name %s did not take (%s): putting %s back" % (new, why, old or "the old one"))
        back = _put_back(env, saved, old, was_kernel)
        raise Refused("The name was not changed: %s.%s" % (why, "" if back else " What was there could not all be put back either: "
                                                          "the unit has its old name again from its next start")) from None
    mdns, seen = _avahi(env, new)
    log("this unit's name: %s.local (was %s.local)%s" % (new, old or "?", "" if mdns == "announced" else "; mDNS from its next start"))
    return {"name": new, "was": old, "changed": True, "mdns": mdns, "as": seen if seen and seen != new else "", "tailnet": ts["kept"],
            "tailnet_dns": ts["dns"]}


def _put_back(env, saved, old, was_kernel):
    ok = True
    for path, text in saved.items():
        try:
            if text is not None and read_text(env.p(path), 65536) != text:
                _put(env, path, text)
        except OSError:
            ok = False
    name = old or was_kernel
    if name and kernel(env) != name:
        if env.run(["hostnamectl", "set-hostname", name], timeout=20)[0] != 0:
            try:
                _kernel_put(env, name)
            except OSError:
                ok = False
    return ok and current(env) == old and (not name or kernel(env) == name)
