# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Private HTTPS: these pages and the dashboard at https://<the unit's name on its tailnet>/, for the
devices of that tailnet and nobody else. Switched on and off on the System page (tailpage.py), by
somebody who is signed in; joining a tailnet alone does not do it.

Two things make it, both on the unit and both already there:

  - the pages answer for that one name on a port of 127.0.0.1 (portal.py: Front), where only programs on
    the unit get to; the controller writes the name down for them ("tailscale-front", root only, kept in
    its state: netctl.front_host());
  - Tailscale Serve takes https://name/ on the tailnet, with a certificate of its own, and passes it on to
    that port. One route, always the same one: port 443, at /, to http://127.0.0.1:<that port>.

The helper does it (`smartspot-helper tailscale-https on|off`, in a unit of its own that the controller
starts) because it can take a minute and a half. Its rules:

  - nothing is asked of it but on or off: the name is the one Tailscale gives for this unit (tailscale.py:
    full_name()), the port the one of setup.conf; what the page says is only compared;
  - it is only switched on when nothing is in the way (why_not()): what Serve passes on at that place is
    somebody's own and stays, Tailscale would replace it without a word; where Funnel is on, which puts
    things on the internet, nothing of ours is added;
  - first the pages have to answer for that name, then Serve is told, and then it is looked at what Serve
    does: exactly what it did before, and ours. Anything else, or no answer: our route is taken off again,
    and the pages answer for what they did before;
  - to switch it off, the pages stop answering first, whatever becomes of the rest, and then that one route
    is taken off, if it is ours. `tailscale serve reset` is never used: it would take off everything;
  - never Funnel, no port on a router, no route, no exit node; the pages refuse what comes through a Funnel
    all the same (portal.py);
  - to leave the tailnet forgets the name; to disconnect keeps it, and it is there again with the tailnet.

The setup code is asked there as on the unit's own network, and what is not allowed through an HTTPS
frontend (the internal parrot; the output test unless setup.conf says so) is not allowed through this one.

The certificate is Let's Encrypt's, through Tailscale, and is made when somebody opens the page for the
first time, which takes a while; so that is done here, at the unit's own address on the tailnet. That it
does not come now is no reason to switch it off again: it comes with the next visit.
"""
import copy
import http.client
import json
import os
import socket
import ssl
import time

from . import config, tailscale
from .tailscale import Called, HELPER, HTTPS_OFF, HTTPS_ON
from .validate import Refused, clean

RESULT = "/run/smartspot-helper/tailscale-https.json"   # how the last on() or off() went: {"result": RESULTS, "at": epoch s, "cert": bool or null}
OFF_AFTER = 3                   # s: who asks may be on the page through it
READY = 20                      # s the pages have to answer for the name (they look at what is written down for them every 2 s)
CERT = 75                       # s the certificate may take here
SERVER = "smartspot-setup"      # what our pages call themselves (portal.py)
NOT_ON = "Private HTTPS was not switched on: "

# Why it is not switched on, for the page and for the log. Plain text.
SAID = {
    "away": "the unit has no contact with its tailnet now.",
    "name": "Tailscale gives no full name for this unit on the tailnet. An admin of the tailnet switches that on in Tailscale's admin console, under DNS (MagicDNS).",
    "conf": "setup.conf on this unit names an HTTPS frontend by hand, with another name (https_frontend_host). That is left as it is.",
    "certs": "the tailnet gives out no HTTPS certificates. An admin of the tailnet switches that on, once, in Tailscale's admin console under DNS (HTTPS Certificates).",
    "unknown": "Tailscale does not say now what its Serve passes on. Try again in a moment.",
    "funnel": "Tailscale Funnel is on on this unit: what it passes on is on the internet, and these pages are not for the internet.",
    "taken": "Tailscale Serve passes something else on at that place, which somebody has set up on the unit. That is left as it is.",
    "pages": "the pages of this unit did not answer for that name. Everything is as it was before.",
    "refused": "Tailscale Serve did not take it. Everything is as it was before.",
    "changed": "Tailscale Serve was changed by something else at the same moment. These pages were taken off it again.",
    "cancelled": "it was stopped halfway. Everything is as it was before.",
    "stuck": ("these pages do not answer there, but Tailscale Serve could not be told to take them off. What it still has leads to nobody; "
              "switch it off once more when the unit is on its tailnet."),
}
RESULTS = ("on", "off") + tuple(SAID)


def route_why(sv):
    """What in Tailscale Serve (tailscale.serve_state()) is in the way of these pages: a key of SAID, or ""."""
    return "unknown" if sv["route"] == "unknown" else "funnel" if sv["funnel"] else "taken" if sv["taken"] else ""


def why_not(ts, front):
    """Why private HTTPS cannot be switched on now, a key of SAID, or "". ts: tailscale.card(); front: {"host", "port", "by"} of the
    controller (netctl.front_host())."""
    if ts["state"] != "connected":
        return "away"
    if not ts["name"]:
        return "name"
    if front["by"] == "conf" and front["host"] != ts["name"]:
        return "conf"
    sv = ts["serve"] or {"route": "unknown"}
    return route_why(sv) or ("" if ts["certs"] else "certs")


def card(env, ts, front):
    """Private HTTPS as it is now, for the System page; changes nothing. on: all of it is there. why: why_not(). busy: it is being
    switched "on" or "off". renamed: the name it is still set for, when the unit has another one by now."""
    sv = ts["serve"] or {}
    why = why_not(ts, front)
    c = {"on": not why and front["host"] == ts["name"] and sv.get("route") == "ours", "why": why, "busy": ts["switching"],
         "renamed": front["host"] if front["host"] and ts["name"] and front["host"] != ts["name"] and front["by"] == "page" else "", "last": None}
    try:
        with open(env.p(RESULT), encoding="ascii") as f:
            last = json.load(f)
        if (isinstance(last, dict) and last.get("result") in RESULTS and isinstance(last.get("at"), int) and not isinstance(last["at"], bool)
                and (last.get("cert") is None or isinstance(last["cert"], bool))):
            c["last"] = {"result": last["result"], "at": last["at"], "cert": last.get("cert")}
    except (OSError, ValueError):
        pass
    return c


def ask_change(env, ts, front, on, name, helper=HELPER):
    """The System page's two buttons: on() or off() in a unit of its own, started here and not waited for. s until it begins.
    name: the one the page showed; it is only compared."""
    busy = ts["switching"]
    if busy:
        raise Refused("Private HTTPS is being switched %s already: a moment" % busy)
    if ts["joining"] or ts["state"] in ("missing", "leaving"):
        raise Refused({"missing": "Tailscale is not installed on this unit", "leaving": "The unit is leaving the tailnet: try again in a moment"}.get(
            ts["state"], "A join is under way: a moment"))
    if on:
        if ts["name"] and name != ts["name"]:
            raise Refused("This unit has another name on the tailnet than that page said: look at it again")
        why = why_not(ts, front)
        if why:
            raise Refused(SAID[why])
    what = (["--unit=" + HTTPS_ON] if on else ["--unit=" + HTTPS_OFF, "--on-active=%d" % OFF_AFTER, "--timer-property=AccuracySec=1s"])
    rc, _, err = env.run(["systemd-run", "--quiet", "--collect", "--no-block", *what, "--", helper, "tailscale-https", "on" if on else "off"], 20)
    if rc != 0:
        raise Refused("Could not do it: " + clean(err.strip(), 200))
    return 0 if on else OFF_AFTER


# ---- the helper's part ------------------------------------------------------------------------------

class _Not(Exception):
    """It does not come to that: args[0] says why, a key of SAID."""


def _said(env, result, cert=None):
    d = env.p(os.path.dirname(RESULT))
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = env.p(RESULT) + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        json.dump({"result": result, "at": int(time.time()), "cert": cert}, f)
    os.replace(tmp, env.p(RESULT))


def _get(conn, host):
    """(status, what the server calls itself) of /setup/ on an open http.client connection; (0, "") when there is no such answer."""
    try:
        conn.request("GET", "/setup/", headers={"Host": host, "Connection": "close"})
        r = conn.getresponse()
        r.read(65536)
        return r.status, (r.getheader("Server") or "").split("/")[0].split(" ")[0]
    except (OSError, http.client.HTTPException):
        return 0, ""
    finally:
        conn.close()


def pages_answer(port, name):
    """Do our pages answer for that name on that port of the unit, and only for that name?"""
    return all(_get(http.client.HTTPConnection("127.0.0.1", port, timeout=5), host) == (want, SERVER)
               for host, want in ((name, 200), ("not-" + name, 421)))


def arrives(name, address, port=443, timeout=65, context=None):     # (Tailscale gives itself a minute for a certificate)
    """The same as somebody on the tailnet has it: https://name/ at the unit's own address there, with a certificate that this unit
    would trust. The first time is when that certificate is made."""
    context = context or ssl.create_default_context()
    try:
        raw = socket.create_connection((address, port), timeout=timeout)
        try:
            tls = context.wrap_socket(raw, server_hostname=name)
        except (OSError, ValueError):
            raw.close()
            return False
    except OSError:
        return False
    conn = http.client.HTTPConnection(name, timeout=timeout)
    conn.sock = tls
    return _get(conn, name) == (200, SERVER)


def _bare(j):
    """What Serve is set to without what is empty: {} and null mean the same there."""
    if isinstance(j, dict):
        return {k: b for k, b in ((k, _bare(v)) for k, v in j.items()) if b not in (None, {})}
    return j


def _with_ours(j, name, port):
    """What Serve is set to once ours is there too, and nothing else has changed."""
    j = copy.deepcopy(j) if j else {}
    for k in ("TCP", "Web"):
        j[k] = j.get(k) or {}
    j["TCP"]["443"] = {"HTTPS": True}
    j["Web"].setdefault(name + ":443", {}).setdefault("Handlers", {})["/"] = {"Proxy": "http://127.0.0.1:%d" % port}
    return j


def _take_off(env, name, port):
    """Our one route out of Serve, if it is there. True when it is not there afterwards."""
    def there():
        return not name or tailscale.serve_state(tailscale.serve_config(env), name, port)["route"] in ("ours", "unknown")
    if not name or not there():
        return bool(name)
    env.run(["tailscale", "serve", "--https=443", "--set-path=/", "off"], 20)
    return not there()


def on(env, ask, answers=pages_answer, arrives=arrives, sleep=time.sleep, clock=time.monotonic):     # pylint: disable=redefined-outer-name
    """Private HTTPS on (module docstring). ask: the controller, as root. Refused when it did not come to that, and then all is as it was."""
    cfg = config.load(env, lambda text: None)
    port, by_hand = cfg["https_frontend_port"], cfg["https_frontend_host"]
    ts = tailscale.card(env, port)
    name, was, asked, told = ts["name"], "", False, False
    try:
        why = "" if cfg["lan_portal"] else "pages"
        why = why or why_not(ts, {"host": by_hand, "port": port, "by": "conf" if by_hand else ""})
        if why:
            raise _Not(why)
        if not by_hand:
            asked = True
            a = ask({"op": "tailscale-front", "host": name})
            if not a or not a.get("ok"):
                raise _Not("pages")
            was = a.get("was") or ""
        t = clock()
        while not answers(port, name):
            if clock() - t >= READY:
                raise _Not("pages")
            sleep(1)
        before = tailscale.serve_config(env)                    # (looked at once more: that took a moment)
        sv = tailscale.serve_state(before, name, port)
        if route_why(sv):
            raise _Not(route_why(sv))
        if sv["route"] != "ours":
            told = True
            env.run(["tailscale", "serve", "--bg", "--https=443", "http://127.0.0.1:%d" % port], 20)
            after = tailscale.serve_config(env)                 # what counts is what is there, not how that command ended
            if tailscale.serve_state(after, name, port)["route"] != "ours":
                raise _Not("refused")
            if _bare(after) != _bare(_with_ours(before, name, port)):
                raise _Not("changed")
    except (_Not, Called) as e:
        why = e.args[0] if isinstance(e, _Not) else "cancelled"
        if told and not _take_off(env, name, port):
            why = "stuck"
        if asked:
            ask({"op": "tailscale-front", "host": was})
        _said(env, why)
        raise Refused(NOT_ON + SAID[why]) from None
    cert, t = False, clock()
    try:
        _said(env, "on", False)
        while ts["addresses"]:
            cert = arrives(name, ts["addresses"][0])
            if cert or clock() - t >= CERT:
                break
            sleep(3)
    except Called:                                              # the unit restarts, or leaves: it is on
        pass
    _said(env, "on", bool(cert))


def off(env, ask):
    """Private HTTPS off. Refused when Serve could not be told: the pages do not answer there any more all the same."""
    cfg = config.load(env, lambda text: None)
    if not cfg["https_frontend_host"]:
        ask({"op": "tailscale-front", "host": ""})
    st = tailscale.now(env)
    gone = st is not None and _take_off(env, tailscale.full_name(st), cfg["https_frontend_port"])
    _said(env, "off" if gone else "stuck")
    if not gone:
        raise Refused("Private HTTPS is off: " + SAID["stuck"])


def forget(env, ask):
    """The unit has left its tailnet: the pages answer for no name there, and how it went once is no news any more."""
    if not config.load(env, lambda text: None)["https_frontend_host"]:
        ask({"op": "tailscale-front", "host": ""})
    try:
        os.remove(env.p(RESULT))
    except OSError:
        pass
