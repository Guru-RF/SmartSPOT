# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; adapted from TailChaser tools/tailchaser-helper ("Tailscale"), see image/PROVENANCE.md
# TailChaser d18734d (GPL-3.0-or-later, its authors: image/LICENSES/TailChaser-AUTHORS); changed for SmartSPOT, December 2026.
"""Joining and leaving a tailnet.

Tailscale is installed in the image and switched off: there is no node key, no
state and no auth key in it. A unit joins when its operator says so, on the
unit, once it is on the internet:

    login   Tailscale gives a link; the operator opens it and logs in. The
            waiting for that is done in a unit of its own.
    up      with an auth key, which comes on standard input, is kept in a file
            only root reads for as long as the joining takes, and is never
            printed, logged or left behind.
    down    out of the tailnet, and Tailscale off again.

Nobody came, or the key was refused: Tailscale is switched off again, as it was.

A unit that is on a tailnet stays on it: its service is switched on for every start
of the unit, its node key is on the card (for root only, Tailscale's own file), and
tailscaled connects again by itself after a restart, a power cut and an outage. When
the switching on does not work, nothing here says that it did: systemd is asked again
afterwards (boot_on()), and the System page says what it answers (card(): "boot").

The System page has a section of its own for it (tailpage.py), for who is signed
in. What it shows is card() here, which only looks; what it can ask is a join
with a login link (join(), in LOGIN_UNIT as a login from the shell is), calling
that off, and to disconnect or leave (disconnect() and down(), a few seconds
later in LEAVE_UNIT, so that the page that says so gets there first). Its rules:

  - a unit without a place on a tailnet (place()) joins with what the page says
    (Tailscale SSH only when it is ticked, which it is not at first); a unit
    with one joins as it was, with its own name and settings: nothing it had is
    reset. Tailscale's own `up` refuses a setting of the unit's own that it is
    not told again (Tailscale 1.106.4, the card's, also a bare `tailscale up`),
    so the two a join from the page can make, its name and Tailscale SSH, are
    told again exactly as they are; one made on the unit itself besides those,
    which the page knows nothing of, makes Tailscale refuse, and then nothing is
    done and the page says so ("settings");
  - not joined after all (nobody used the link in time, the tailnet said no, it
    was called off): Tailscale is as it was before, and the link joins nothing
    later. That last one takes the end of tailscaled: for as long as that runs,
    the link it gave stays good, whatever `logout` is told meanwhile (seen with
    1.106.4); so one that was running before starts again, and any other stops;
  - logged in, and an admin of the tailnet has to approve the unit, which can
    take longer than the link: the unit has its place, so Tailscale stays on,
    and connects by itself once that is done ("approval");
  - the link is shown only when it is one of login.tailscale.com (LINK), and is
    never logged; there is no auth key on the pages: they are plain HTTP on the
    unit's own network (`tailscale-up` above takes one over SSH);
  - nothing here changes what Tailscale Serve passes on: card() only says what
    Serve does. tailhttps.py lets it pass these pages on, inside the tailnet,
    when somebody asks for that. Nothing ever switches Funnel on.
"""
import calendar
import ipaddress
import json
import os
import re
import time

from .validate import Refused, clean

LOGIN_UNIT = "smartspot-tailscale-login.service"
LEAVE_UNIT = "smartspot-tailscale-leave"                # a .timer and its .service: disconnect() or down(), LEAVE_AFTER s later
HTTPS_ON = "smartspot-tailscale-https-on.service"       # tailhttps.on(), and
HTTPS_OFF = "smartspot-tailscale-https-off"             # off(): a .timer and its .service, OFF_AFTER s later
ASIDE = (LOGIN_UNIT, HTTPS_ON)                          # what is stopped first when the unit goes (off() may end: these pages first of all)
HELPER = "/usr/local/sbin/smartspot-helper"
RESULT = "/run/smartspot-helper/tailscale-join.json"    # how the last join() went: {"result": RESULTS, "at": epoch s}
RESULTS = ("joined", "approval", "timeout", "refused", "cancelled", "failed", "settings",
           "unsaid")                                    # (and of a down(): it left, and the tailnet could not be told)
REVERTS = "changing settings via 'tailscale up'"        # how Tailscale's `up` begins to say that it was not told a setting of the unit's own
LINK = re.compile(r"https://login\.tailscale\.com/a/[A-Za-z0-9]{6,64}")
JOIN_WAIT = 15 * 60                                     # s a login link waits for somebody (tailscale up --timeout)
LEAVE_AFTER = 3                                         # s

HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")    # a name on the tailnet
BAD_NAME = "The name on the tailnet: letters, digits and '-', 63 at most"

TS_STATES = {"Running": "connected", "NeedsLogin": "not joined",
             "NeedsMachineAuth": "waiting for approval in the tailnet",
             "Stopped": "stopped", "Starting": "starting", "NoState": "starting"}


def status(env):
    out = {"installed": True, "state": "off", "hostname": "", "name": "", "ip": "", "tailnet": "",
           "login_url": "", "ssh": False, "boot": None}
    rc, text, _ = env.run(["tailscale", "status", "--json", "--peers=false"], 8)
    if rc == 127:
        out.update(installed=False, state="not installed")
        return out
    try:
        j = json.loads(text)
    except ValueError:
        return out                                  # tailscaled does not run: off
    if not isinstance(j, dict):
        return out
    state = j.get("BackendState", "")
    out["state"] = TS_STATES.get(state, clean(state, 40) or "off")
    me = j.get("Self") or {}
    out["hostname"] = clean(me.get("HostName", ""), 63)
    url = j.get("AuthURL") or ""
    # The link to log in with, while Tailscale waits for somebody to open it.
    if (state != "Running" and isinstance(url, str)
            and re.fullmatch(r"https://[A-Za-z0-9.-]{4,100}/[A-Za-z0-9/_-]{1,120}", url)):
        out["login_url"] = url
        out["state"] = "waiting for your login"
    if state == "Running":
        out["name"] = clean(me.get("DNSName", ""), 255).rstrip(".")
        ips = j.get("TailscaleIPs") or me.get("TailscaleIPs") or []
        v4 = [a for a in ips if isinstance(a, str) and re.fullmatch(r"[0-9.]{7,15}", a)]
        out["ip"] = v4[0] if v4 else ""
        out["tailnet"] = clean((j.get("CurrentTailnet") or {}).get("Name", ""), 255)
        out["boot"] = boots(env)
        try:
            out["ssh"] = json.loads(env.run(["tailscale", "debug", "prefs"], 8)[1]).get("RunSSH") is True
        except (ValueError, AttributeError):
            pass
    return out


def up_options(args, usage):
    """The options for `tailscale up` from [--ssh] [hostname]."""
    ssh = "--ssh" in args
    rest = [a for a in args if a != "--ssh"]
    if len(rest) > 1 or args.count("--ssh") > 1:
        raise Refused("usage: " + usage)
    hostname = rest[0].lower() if rest else ""
    if hostname and not HOSTNAME.fullmatch(hostname):
        raise Refused(BAD_NAME)
    opts = ["--reset"]
    if ssh:
        opts.append("--ssh")                        # Tailscale SSH: the tailnet's own rules say who may log in
    if hostname:
        opts.append("--hostname=" + hostname)
    return opts


def start(env, sleep=time.sleep):
    """tailscaled on, and answering."""
    if env.run(["tailscale", "version"], 8)[0] == 127:
        raise Refused("Tailscale is not installed on this box")
    env.systemctl("stop", LOGIN_UNIT)               # an earlier login that still waits
    env.systemctl("enable", "tailscaled.service")   # (not with --now: that starts nothing when the enabling fails. boots() says whether it did)
    _answers(env, sleep)


def off(env):
    env.systemctl("disable", "--now", "tailscaled.service")


def boots(env):
    """Does Tailscale start with the unit? What systemd says: True, False, or None when it says nothing. (enabled-runtime is a no:
    that is until the next start.)"""
    word = env.systemctl("is-enabled", "tailscaled.service", timeout=10)[1].strip()
    return word == "enabled" if word else None


def boot_on(env):
    """Tailscale switched on for every start of the unit. "" when it is so afterwards, which systemd is asked; otherwise why not."""
    _, _, err = env.systemctl("enable", "tailscaled.service")
    if boots(env):
        return ""
    said = err.strip().splitlines()
    return "Tailscale could not be switched on for every start of the unit" + (": " + clean(said[-1], 200) if said else "")


def up(env, args, data, sleep=time.sleep):
    opts = up_options(args, "tailscale-up [--ssh] [hostname]   (the auth key on standard input)")
    key = data.decode("ascii", "replace").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key):
        raise Refused("That is not an auth key: make one in the Tailscale admin console (Settings > Keys) "
                      "and paste it whole, it starts with tskey-auth-")
    start(env, sleep)
    # The key goes in a file only root reads, for as long as the joining takes:
    # as an argument it would show in the process list.
    keydir = env.p("/run/smartspot-helper")
    os.makedirs(keydir, mode=0o700, exist_ok=True)
    os.chmod(keydir, 0o700)
    keyfile = keydir + "/authkey"
    fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, key.encode())
        os.close(fd)
        rc, out, err = env.run(["tailscale", "up", *opts, "--auth-key=file:" + keyfile, "--timeout=45s"], 60)
    finally:
        try:
            os.remove(keyfile)
        except OSError:
            pass
    if rc != 0:
        text = (err or out).replace(key, "(the key)").strip()
        why = clean(text.splitlines()[-1] if text else "", 300)
        if status(env)["state"] != "connected":
            off(env)                                # down until it is joined
        raise Refused("Tailscale did not join: " + (why or "no reason given"))


def login(env, args, helper=HELPER, sleep=time.sleep):
    """Join by logging in with a browser. Tailscale gives a link and then
    waits for somebody to open it: that waiting is done in a unit of its own
    (wait() below), and this only stays until the link is there."""
    up_options(args, "tailscale-login [--ssh] [hostname]")
    start(env, sleep)
    rc, _, err = env.run(["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + LOGIN_UNIT, "--",
                          helper, "tailscale-wait", *args])
    if rc != 0:
        off(env)
        raise Refused("Could not start the login: " + clean(err.strip(), 300))
    for _ in range(16):                             # eight seconds
        st = status(env)
        if st["login_url"] or st["state"] == "connected":
            return st
        sleep(0.5)
    env.systemctl("stop", LOGIN_UNIT)
    off(env)
    raise Refused("Tailscale gave no login link. Is this box on the internet?")


def wait(env, args):
    """The login itself: `tailscale up` stays until somebody has logged in
    with the link, a quarter of an hour at most. Nobody came: Tailscale is
    switched off again, as it was."""
    opts = up_options(args, "tailscale-wait [--ssh] [hostname]")
    rc = env.run(["tailscale", "up", *opts, "--timeout=15m"], 960)[0]
    if rc != 0 and status(env)["state"] != "connected":
        off(env)


def down(env, args, sleep=time.sleep):
    """Out of the tailnet, its place there given up, and Tailscale off. False when there was a place and the tailnet could not be
    told (no internet): the unit does not go back to it, but there it is still in the list, and an admin has to remove it. Said on
    the System page too ("unsaid"). A unit that was off (disconnect()) still has its place: Tailscale runs for the moment it takes."""
    if args:
        raise Refused("usage: tailscale-down")
    env.systemctl("stop", *ASIDE)
    missing = env.run(["tailscale", "version"], 8)[0] == 127
    if not missing and now(env) is None:
        _answers(env, sleep)
    told = env.run(["tailscale", "logout"], 20)[0] == 0 or missing      # (nothing to give up: that is exit 0 too)
    off(env)
    if told:
        try:
            os.remove(env.p(RESULT))                    # how a join went once is no news any more
        except OSError:
            pass
    else:
        _said(env, "unsaid")
    return told


# ---- the System page (tailpage.py), through the controller ------------------------------------------

class Called(Exception):
    """The join was called off: Cancel on the System page stops its unit (SIGTERM, cli.py)."""


def _json(env, argv, timeout=8):
    rc, out, _ = env.run(argv, timeout)
    if rc != 0:
        return None
    try:
        j = json.loads(out)
    except ValueError:
        return None
    return j if isinstance(j, dict) else None


def _said(env, result):
    """How the last join went, for the System page (card): written whole or not at all."""
    d = env.p(os.path.dirname(RESULT))
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = env.p(RESULT) + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        json.dump({"result": result, "at": int(time.time())}, f)
    os.replace(tmp, env.p(RESULT))


def now(env, timeout=8):
    """What Tailscale says of itself and of this unit; None when it does not."""
    return _json(env, ["tailscale", "status", "--json", "--peers=false"], timeout)


def _prefs(env, timeout=8):
    return _json(env, ["tailscale", "debug", "prefs"], timeout)


def _answers(env, sleep):
    """tailscaled started (not switched on for good), and what it says once it answers; None when it does not."""
    env.systemctl("start", "tailscaled.service")
    for _ in range(20):                                 # its socket takes a moment
        st = now(env)
        if st is not None:
            return st
        sleep(0.5)
    return None


def place(st, prefs):
    """Has this unit a place on a tailnet, to come back to? True, False, or None when that cannot be told. st and prefs: what
    Tailscale says (`status --json`, `debug prefs`). Seen with 1.106.4: HaveNodeKey is true or not there at all; the settings
    have a Config exactly when there is a node key, which older ones have too; and LoggedOut is true on a new unit and after a
    logout, also one that the tailnet could not be told: then there is a key left, and nothing to come back to."""
    if prefs is not None and prefs.get("LoggedOut") is True:
        return False
    if st.get("HaveNodeKey") is True:
        return True
    if prefs is None or "Config" not in prefs:
        return None
    return prefs["Config"] is not None


def _as_it_was(p):
    """The options of `tailscale up` that keep what a join from the System page can set, as a unit that was on a tailnet has
    them: Tailscale SSH and its name, as Tailscale gave them (p: `debug prefs`), told again unchanged. None: they cannot be read,
    or are none that may be given (then nothing is guessed, and the unit is not brought up from here)."""
    if p is None:
        return None
    ssh, name = p.get("RunSSH", False), p.get("Hostname", "")
    if not isinstance(ssh, bool) or not isinstance(name, str) or (name and not HOSTNAME.fullmatch(name.lower())):
        return None
    return (["--ssh"] if ssh else []) + (["--hostname=" + name] if name else [])


def join(env, args, clock=time.monotonic, sleep=time.sleep):
    """A join asked on the System page, in LOGIN_UNIT: up with a login link, waiting JOIN_WAIT for somebody to use it.
    A unit with a place on a tailnet joins as it was, with its own name and Tailscale SSH told again (_as_it_was); one without
    one with --reset and what was asked. Joined: switched on for every start of the unit, or it says that this did not work.
    Not joined: Tailscale as it was (module docstring)."""
    opts = up_options(args, "tailscale-join [--ssh] [hostname]")
    was = env.systemctl("is-active", "tailscaled.service", timeout=10)[1].strip() == "active"
    fresh, before, asked, result, stays = False, "", False, "failed", ""
    try:
        if env.run(["tailscale", "version"], 8)[0] == 127:
            raise Refused("Tailscale is not installed on this box")
        st = _answers(env, sleep)                           # (switched on for good only once it is joined)
        if st is None:
            raise Refused("tailscaled does not answer")
        before = st.get("BackendState") if isinstance(st.get("BackendState"), str) else ""
        prefs = None if before == "Running" else _prefs(env)
        fresh = before != "Running" and place(st, prefs) is False       # cannot be told: as one that was, nothing is reset
        keep = opts if fresh else _as_it_was(prefs)
        if before == "Running":
            result = "joined"
        elif keep is None:
            result = "settings"
        else:
            t, asked = clock(), True
            err = env.run(["tailscale", "up", *keep, "--timeout=%ds" % JOIN_WAIT], JOIN_WAIT + 60)[2]
            is_ = (now(env) or {}).get("BackendState")
            result = ("joined" if is_ == "Running" else "approval" if is_ == "NeedsMachineAuth"
                      else "settings" if not fresh and REVERTS in (err or "") else "timeout" if clock() - t >= JOIN_WAIT - 30 else "refused")
    except Called:
        result = "cancelled"
    finally:
        if result in ("joined", "approval"):
            stays = boot_on(env)                            # and so back after a reboot
        else:
            if fresh:
                env.run(["tailscale", "logout"], 20)        # somebody had logged in already: that place is given back
            elif before == "Stopped":
                env.run(["tailscale", "down"], 20)          # it was down: it is again
            if not was:
                env.systemctl("stop", "tailscaled.service")
            elif asked:
                env.systemctl("restart", "tailscaled.service")      # with it goes the link, which would be good for as long as it runs
        _said(env, result)
    if stays:
        raise Refused("The unit is on the tailnet now, but it will not come back by itself after a restart. " + stays)
    if result not in ("joined", "approval"):
        raise Refused({"timeout": "Nobody used the login link in time", "refused": "Tailscale did not join",
                       "cancelled": "called off", "settings": "Tailscale has settings of its own for this unit that a join from the "
                       "System page does not carry over, or they could not be read: nothing was joined"}.get(result, "Tailscale did not join") + "; Tailscale is as it was")


def disconnect(env, args):
    """Off the tailnet for now, keeping its place there: Tailscale off. A join from the System page brings it back as it was,
    without a new login, as long as the tailnet keeps it (its key has not run out, nobody removed it)."""
    if args:
        raise Refused("usage: tailscale-disconnect")
    env.systemctl("stop", *ASIDE)
    env.run(["tailscale", "down"], 20)
    off(env)


def _units(env):
    """{unit: state} of tailscaled, the join, the leaving and the switching of private HTTPS, in one look."""
    names = ("tailscaled.service", LOGIN_UNIT, LEAVE_UNIT + ".timer", LEAVE_UNIT + ".service", HTTPS_ON, HTTPS_OFF + ".timer", HTTPS_OFF + ".service")
    out = env.systemctl("is-active", *names, timeout=10)[1].split()
    return dict(zip(names, out)) if len(out) == len(names) else dict.fromkeys(names, "unknown")


def serve_config(env):
    """What Tailscale Serve is set to, as Tailscale has it; None when it does not say. Changes nothing."""
    return _json(env, ["tailscale", "serve", "status", "--json"], 5)


def _serve_parts(j):
    return (j.get(k) if isinstance(j.get(k), dict) else {} for k in ("Web", "TCP", "AllowFunnel"))


def serve_state(j, name, port):
    """What Tailscale Serve passes on, in our words: {"route": "ours" | "other" | "off" | "unknown", "funnel": bool, "other": n, "taken": bool}.
    j: serve_config(). name: the unit's, on its tailnet. ours: https://name/ goes to these pages (127.0.0.1:port); only that is looked
    for, and nothing is changed. taken: that place (port 443, at /) passes something else on, or port 443 is no web server of Serve, or
    somebody's shell on the unit has it (a `tailscale serve` without --bg): left to the owner. other: how many more there are, not
    counting what is left of these pages under a name the unit had before (Serve keeps that, and it leads to nobody)."""
    if j is None:
        return {"route": "unknown", "funnel": False, "other": 0, "taken": False}
    web, tcp, fun = _serve_parts(j)
    t, ours, other, taken = tcp.get("443"), False, 0, False
    served = isinstance(t, dict) and t.get("HTTPS") is True
    targets = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port} if port else set()
    here = name + ":443" if name else None
    for where, w in web.items():
        handlers = w.get("Handlers") if isinstance(w, dict) and isinstance(w.get("Handlers"), dict) else {}
        for path, h in handlers.items():
            these = path == "/" and where.endswith(":443") and isinstance(h, dict) and h.get("Proxy") in targets
            if these:
                ours = ours or (where == here and served)       # (port 443 itself can be off while its place is still there: seen after a rename)
            else:
                other += 1
                taken = taken or (where == here and path == "/")
    other += sum(1 for p, t in tcp.items() if not (isinstance(t, dict) and t.get("HTTPS") is True and any(w.endswith(":" + p) for w in web)))
    taken = taken or ("443" in tcp and not served)
    funnel = any(v is True for v in fun.values())
    for f in (j.get("Foreground") if isinstance(j.get("Foreground"), dict) else {}).values():
        if isinstance(f, dict):
            fweb, ftcp, ffun = _serve_parts(f)
            other += len(fweb) or len(ftcp)
            taken = taken or "443" in ftcp
            funnel = funnel or any(v is True for v in ffun.values())
    return {"route": "ours" if ours else "other" if other else "off", "funnel": funnel, "other": other, "taken": taken}


TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))    # Tailscale's own ranges


def _addresses(values):
    """The unit's addresses on the tailnet, as Tailscale gives them: only what is in its ranges, at most one of each family."""
    out = {}
    for a in values if isinstance(values, list) else ():
        try:
            ip = ipaddress.ip_address(a) if isinstance(a, str) and len(a) <= 45 else None
        except ValueError:
            ip = None
        if ip is not None and any(ip in n for n in TAILNET):
            out.setdefault(ip.version, str(ip))
    return [out[v] for v in (4, 6) if v in out]


def full_name(st):
    """The unit's whole name on its tailnet, as Tailscale gives it: one label of its own, and the tailnet's name behind it. "" when it
    is not that."""
    me, tn = (st.get(k) if isinstance(st.get(k), dict) else {} for k in ("Self", "CurrentTailnet"))
    name, under = (x.rstrip(".").lower() if isinstance(x, str) else "" for x in (me.get("DNSName"), tn.get("MagicDNSSuffix") or st.get("MagicDNSSuffix")))
    if len(name) > 253 or not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?){1,6}", name):
        return ""
    return name if not under or name.partition(".")[2] == under else ""


def _expires(me):
    """When the login of the unit runs out, in seconds since 1970; 0: it does not (key expiry is off for this device); None: not said."""
    if "KeyExpiry" not in me or not isinstance(me.get("Online"), bool):     # (older ones that do not say Online are not asked this either)
        return 0 if isinstance(me.get("Online"), bool) else None
    try:
        at = calendar.timegm(time.strptime(str(me["KeyExpiry"]).split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None
    return at if at > 0 else None


def card(env, port=0):
    """The Tailscale section of the System page: only looks, and changes nothing (no join, no Serve). port: the one these pages have
    for an HTTPS frontend, to say whether Serve passes them on. Everything Tailscale says is checked or cleaned here.
    boot: does it start with the unit (boots()). identity: has the unit a place on a tailnet (place()). certs: has that tailnet
    HTTPS certificates for its name. switching: private HTTPS is being switched "on" or "off" (tailhttps.py)."""
    c = {"state": "off", "link": "", "elsewhere": False, "name": "", "addresses": [], "tailnet": "", "ssh": None, "identity": None,
         "joining": False, "boot": None, "expires": None, "certs": None, "serve": None, "switching": "", "last": None}
    u = _units(env)
    c["switching"] = next((what for what, names in (("off", (HTTPS_OFF + ".timer", HTTPS_OFF + ".service")), ("on", (HTTPS_ON,)))
                           if any(u[n] in ("active", "activating", "deactivating") for n in names)), "")
    c["joining"] = u[LOGIN_UNIT] in ("active", "activating", "deactivating", "reloading")
    calling_off = u[LOGIN_UNIT] == "deactivating"
    try:
        with open(env.p(RESULT), encoding="ascii") as f:
            last = json.load(f)
        if isinstance(last, dict) and last.get("result") in RESULTS and isinstance(last.get("at"), int) and not isinstance(last["at"], bool):
            c["last"] = {"result": last["result"], "at": last["at"]}
    except (OSError, ValueError):
        pass
    if u[LEAVE_UNIT + ".timer"] in ("active", "activating") or u[LEAVE_UNIT + ".service"] in ("active", "activating", "deactivating"):
        c["state"] = "leaving"
        return c
    c["boot"] = boots(env)
    if u["tailscaled.service"] != "active":
        if env.run(["tailscale", "version"], 5)[0] == 127:
            c["state"] = "missing"
        elif c["joining"]:
            c["state"] = "calling-off" if calling_off else "starting"
        else:
            c["state"] = "failed" if u["tailscaled.service"] == "failed" else "off"
        return c
    j = now(env, 5)
    if j is None:
        c["state"] = "calling-off" if calling_off else "starting" if c["joining"] else "no-answer"
        return c
    prefs = _prefs(env, 5)
    bs = j.get("BackendState") if isinstance(j.get("BackendState"), str) else ""
    me = j.get("Self") if isinstance(j.get("Self"), dict) else {}
    c["identity"] = place(j, prefs)
    url = j.get("AuthURL") if isinstance(j.get("AuthURL"), str) else ""
    if bs in ("Running", "NeedsMachineAuth", "NeedsLogin") and c["identity"] is not False:
        c["name"], c["expires"] = full_name(j), _expires(me)
    if calling_off:
        c["state"] = "calling-off"
    elif bs == "Running":
        c["state"] = "away" if me.get("Online") is False and not c["joining"] else "connected"
        c["addresses"] = _addresses(j.get("TailscaleIPs") if "TailscaleIPs" in j else me.get("TailscaleIPs"))
        tn = j.get("CurrentTailnet") if isinstance(j.get("CurrentTailnet"), dict) else {}
        c["tailnet"] = clean(tn.get("Name") if isinstance(tn.get("Name"), str) else "", 120)
        c["ssh"] = prefs.get("RunSSH") if prefs is not None and isinstance(prefs.get("RunSSH"), bool) else None
        c["certs"] = bool(c["name"]) and isinstance(j.get("CertDomains"), list) and c["name"] in j["CertDomains"]
        c["serve"] = serve_state(serve_config(env), c["name"], port)
    elif bs == "NeedsMachineAuth":
        c["state"] = "approval"
    elif bs == "NeedsLogin" and c["joining"] and url:
        c["state"] = "login"
        if LINK.fullmatch(url):
            c["link"] = url
        else:
            c["elsewhere"] = True                       # another login server, or a link of another form: not shown, not followed
    elif c["joining"] or bs in ("Starting", "NoState"):
        c["state"] = "away" if c["identity"] and not c["joining"] else "starting"       # started without a network: it goes on trying
    elif bs == "NeedsLogin":
        c["state"] = "reauth" if c["identity"] else "signed-out"
    elif bs == "Stopped":
        c["state"] = "stopped"
    else:
        c["state"] = "no-answer"
    return c


def ask_join(env, ssh, hostname, helper=HELPER):
    """The System page's Join: join() in its own unit, started here and not waited for."""
    if not isinstance(ssh, bool) or not isinstance(hostname, str) or (hostname and not HOSTNAME.fullmatch(hostname)):
        raise Refused(BAD_NAME)                         # (checked here: as an argument "--ssh" would be read as the option)
    args = (["--ssh"] if ssh else []) + ([hostname] if hostname else [])
    st = card(env)
    if st["state"] in ("missing", "leaving", "connected", "away", "approval") or st["joining"]:
        raise Refused("A join is under way already" if st["joining"] and st["state"] != "connected" else
                      {"missing": "Tailscale is not installed on this unit", "leaving": "The unit is leaving the tailnet: try again in a moment",
                       "connected": "The unit is on the tailnet already",
                       "away": "The unit is on a tailnet already, and has no contact with it now: it connects again by itself",
                       "approval": "The login is done: an admin of the tailnet still has to approve this unit"}[st["state"]])
    rc, _, err = env.run(["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + LOGIN_UNIT, "--property=TimeoutStopSec=40",
                          "--", helper, "tailscale-join", *args], 20)
    if rc != 0:
        raise Refused("Could not start the join: " + clean(err.strip(), 200))


def ask_cancel(env):
    """Cancel on the System page: the join stops (join() puts Tailscale back as it was). Nothing under way: nothing is done."""
    if _units(env)[LOGIN_UNIT] not in ("active", "activating", "reloading"):
        return False
    env.systemctl("stop", "--no-block", LOGIN_UNIT, timeout=10)
    return True


def ask_boot(env):
    """The System page's "Try again": a unit on a tailnet, switched on for every start (boot_on())."""
    if card(env)["state"] not in ("connected", "away", "approval", "reauth"):
        raise Refused("This unit is not on a tailnet: there is nothing to come back to")
    why = boot_on(env)
    if why:
        raise Refused(why)


def ask_leave(env, how, helper=HELPER):
    """Disconnect ("down": its place on the tailnet is kept) or leave ("logout"), LEAVE_AFTER s from now."""
    cmd = {"down": "tailscale-disconnect", "logout": "tailscale-down"}.get(how)
    if cmd is None:
        raise Refused("Bad request")
    st = card(env)
    if st["state"] in ("missing", "leaving"):
        raise Refused("Tailscale is not installed on this unit" if st["state"] == "missing" else "The unit is leaving the tailnet already")
    rc, _, err = env.run(["systemd-run", "--quiet", "--collect", "--no-block", "--unit=" + LEAVE_UNIT, "--on-active=%d" % LEAVE_AFTER,
                          "--timer-property=AccuracySec=1s", "--", helper, cmd], 20)
    if rc != 0:
        raise Refused("Could not do it: " + clean(err.strip(), 200))
