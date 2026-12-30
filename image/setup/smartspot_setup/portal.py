# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The setup pages: what a phone or a laptop sees on port 80.

Two services run this, both as the user smartspot-setup, which owns nothing
and may do nothing:

  smartspot-setup-portal.service   on the setup network, only while that is
      up, on its address alone, tied to its interface. Who is there has
      this unit's own passphrase of that network: the pages are open to them,
      and every other name leads here ("sign in to network").

  smartspot-setup-lan.service      (smartspot-portal --lan) on the normal
      network: the cable, or a Wi-Fi network the unit has joined. One socket
      for each private address the controller names in
      /run/smartspot-setup/lan.conf, tied to its interface, opened and closed
      as addresses come and go; nothing on any other interface or address.
      Only a machine on that same local network is answered at all. The
      settings, and everything that changes something, are behind this
      unit's own setup code (it is in SMARTSPOT-ACCESS.txt on the SD card,
      and on a screen when there is one).

      It is the one entry for a browser: / leads to /dashboard/ when the
      dashboard can be shown (a callsign, the hotspot program running, its
      control port on the unit itself answering) and to /setup/ when not;
      /setup/ is always there. /dashboard/ is the hotspot program's own
      dashboard, in two ways:

        to look (the Monitor), for anybody there, without signing in: the
        dashboard's files, and /dashboard/monitor, a GET that answers
        with a small read model the unit keeps itself (dash.Feed: a few
        named fields of what the hotspot program says). Nothing such a
        browser sends goes to the hotspot program, by any path.

        to work it, for who has signed in with the setup code (the same
        code, the same session as /setup/; /dashboard/signin asks for it):
        its WebSocket (/dashboard/ws), passed on by dash.py to the control
        port on 127.0.0.1 after the same checks as a form (this unit's
        name, the page's own origin, a session) and cut when the session
        ends.

        and, for the same session, the dashboard's Links tab:
        /dashboard/links, a GET that answers with the links of the hotspot
        program (links.py: its backends and slot map; no secret)
        and a POST, with the session's token like every form here, that
        changes them. Both are asked of the controller, which keeps the
        hotspot program's configuration and says how far the last change
        is on its way into the program that is running (apply.py);
        nothing of them goes to the control port. The Radio tab is the
        same with /dashboard/radio (radio.py): channel, levels, output test,
        internal parrot. That last one is armed from the local network only:
        not through an HTTPS frontend, whatever a request says of itself.
        So is the Buttons tab with /dashboard/buttons (buttons.py): the
        owner's shortcuts, which the unit keeps and shows on Control.
        And the Update tab with /dashboard/update (update.py, packages.py):
        the software update and the system update, one step at a time. A guest
        who asks there is told which version runs, and nothing more.

        /app/ is one more page of the same kind (apppage.py): the hotspot from a
        phone or a computer, with its microphone and speaker in the place of a
        radio. Its files are for anybody there; to hear, to talk and to change
        something it signs in with the same setup code (POST /app/signin, the
        sign-in of /login for a page that stays where it is) and then has the
        dashboard's own ways: /dashboard/ws and /dashboard/radio.

        /dashboard/lookup, a POST in the same way: the Links tab's address
        lookup, when the owner has chosen a service for it in setup.conf
        (lookup.py). It is asked from here, by this user, and is the one
        thing this service asks of anybody outside the unit.

      Nothing else of that port is reachable and no login of the hotspot
      program is added. The setup network gets none of this.

      When private HTTPS is switched on (tailhttps.py), or the owner names an
      HTTPS frontend by hand (setup.conf), the same pages
      also answer on one port of 127.0.0.1, for a program on the unit that
      does HTTPS for that one name: class Front. One thing is not the same
      there: the Radio tab's output test, which is on for the unit's own
      network when the owner has said nothing about it, keys the
      transmitter through a frontend only when the owner has written it on
      (radio.py). Which way a request came is the socket it came in on.

This is plain HTTP: no encryption. It is meant for one's own local network
and for the protected setup network, and that is all it listens on.

It keeps nothing and decides nothing, and it does not know the setup code:
what somebody typed is compared by the controller. What is filled in goes to the
controller (daemon.py) through its socket, which checks it; what comes back
is shown. Every name on the setup network leads here (dnsmasq), so a phone
finds the pages by itself ("sign in to network").

Plain HTML forms, which all work without a script. There is one, PICK_JS, and
only next to the list of Wi-Fi networks. A form only counts with the token the
page itself gave out, and only when it was sent to this unit's own address.

The one thing that is done before signing in: Shut down…, on the sign-in page of
the normal network and on the page of the setup network (powerpage.py), behind
this unit's setup code and a question. Not through an HTTPS frontend. On a card
as the image made it, that nobody has set up yet (factory.py), behind the
question alone: there nobody can know the code. Only the controller says which
card that is; only these two ways in offer it (the socket a request came in on,
never a header), and a request that says something passed it on gets the code.

System -> Hostname, for who is signed in: the unit's name on its own network,
which the controller changes (unitname.py), and Tailscale's name of it apart. The
pages answer to the new name from their next look at lan.conf, and no longer to
the old one; nobody is signed out.

System -> Backup and restore, for who is signed in (backuppage.py): all the
settings of the unit as a file to download, and back from one. The controller
makes the file, looks through the one that somebody picked, and restores it
(backup.py); here it is passed on, and nothing of it is written or shown. The one
that was picked waits in memory, with that session, until its question is
answered. It is the only form that brings a file, and the only one that may be
larger than MAX_BODY.
"""
import base64
import hashlib
import html
import http.server
import ipaddress
import json
import re
import secrets
import signal
import socket
import socketserver
import sys
import threading
import time
import urllib.parse

from . import apppage, backuppage, dash, lookup, radio, update
from .daemon import ask
from .env import Env
from . import powerpage, tailpage
from .store import read_text
from .validate import clean

MAX_BODY = 20 * 1024
COOKIE = "smartspot_setup"
SESSION_IDLE = 30 * 60          # s without a page: signed out
SESSION_MAX = 12 * 3600         # s at most, whatever happens
MAX_SESSIONS = 8
TRIES = (5, 10.0)               # setup codes from one address: this many at once, then one more every so many s
POLL = 2                        # s between two looks at lan.conf
READY_AGE = 2.0                 # s one look at whether the dashboard is ready counts for
MAX_TUNNELS = (8, 4)            # dashboard WebSockets passed on at once: in all, and of one session
TITLE = "SmartSPOT setup"
SETUP, DASH, APP = "/setup/", "/dashboard/", "/app/"
SIGNED_OUT = "<section><p>You are not signed in (any more). <a href='/setup/'>Sign in</a>.</p></section>"
OLD_PAGE = "<section><p>That page was an old one. <a href='%s'>Open it again</a>.</p></section>"
TOO_MANY = "Too many tries from this address: wait a minute."
PARROT_HERE = ("The internal parrot is armed from the local network only, not through the HTTPS frontend: "
               "it keys this unit's transmitter when somebody talks into it")
RESTORING = "Restoring the radio defaults is under way already, from this page or another one: wait for that"
CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"

# The network picked from the list goes into the name field, as it is. Once somebody changes that field the list is on its first
# line again: what was picked before is not joined behind their back, and can be picked again. What is still as it was picked is
# sent as the pick alone: do_POST takes the spaces off the ends of the field, and those can belong to the name of a network.
# Nothing is ever filled in here: these same characters on every unit, which is what PICK_CSP allows, and no other script.
PICK_JS = """(function () {
  var pick = document.getElementById('pick'), ssid = document.getElementById('ssid');
  pick.addEventListener('change', function () { if (pick.value) ssid.value = pick.value; });
  ssid.addEventListener('input', function () { pick.value = ''; });
  ssid.form.addEventListener('submit', function () { ssid.name = ssid.value === pick.value ? '' : 'ssid'; });
})();"""
PICK_CSP = CSP + "; script-src 'sha256-%s'" % base64.b64encode(hashlib.sha256(PICK_JS.encode()).digest()).decode()

CSS = """
:root{--bg:#0b0d10;--card:#12151a;--fg:#f5f3ee;--mut:#9aa0ab;--line:#262b34;--ok:#6ad19b;--okbg:#14301f;--bad:#ff8a80;--badbg:#3b1c1a;--warn:#f9b934;--warnbg:#3a2c0e;--acc:#f9b934}
*{box-sizing:border-box}
html{scrollbar-gutter:stable}
body{font:15px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;margin:0;background:var(--bg);color:var(--fg)}
main{max-width:34rem;margin:0 auto;padding:1rem}
main.wide{max-width:1100px;padding:16px}
main.wide form,main.wide p,main.wide ul{max-width:34rem}
@media (max-width:560px){main.wide{padding:10px}}
header{display:flex;align-items:center;gap:.75rem;flex-wrap:wrap;margin:.2rem 0 1rem}
h1{font-size:1.7rem;line-height:1;margin:0;font-weight:800;letter-spacing:-.02em}
h1 b{color:var(--acc)}
.tag{font:.68rem ui-monospace,Menlo,Consolas,monospace;letter-spacing:.28em;color:var(--mut);margin-top:.35rem}
nav{margin-left:auto;display:flex;gap:.4rem}
nav a{padding:.3rem .75rem;border:1px solid var(--line);border-radius:999px;color:var(--mut);text-decoration:none;font-size:.85rem;font-weight:600}
nav a.on{color:#14171c;background:var(--acc);border-color:var(--acc)}
h2{font-size:.78rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);font-weight:600;margin:0 0 .6rem}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1rem;margin:0 0 .8rem}
p{margin:0 0 .6rem}
label{display:block;margin:.7rem 0 .2rem;font-size:.75rem;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
input[type=text],input[type=password],select,textarea{width:100%;font:inherit;padding:.5rem .6rem;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg)}
input[type=file]{width:100%;font:inherit;font-size:.9rem}
input::file-selector-button{font:inherit;padding:.3rem .6rem;margin-right:.6rem;border:1px solid var(--line);border-radius:7px;background:transparent;color:var(--fg);cursor:pointer}
textarea{min-height:5.5rem;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.85rem}
button{font:inherit;font-weight:600;padding:.5rem .9rem;margin-top:.8rem;border:1px solid var(--acc);border-radius:7px;background:var(--acc);color:#14171c;cursor:pointer}
button.quiet{background:transparent;color:var(--fg);border-color:var(--line);font-weight:400;padding:.3rem .6rem;margin:0}
a.btn{display:inline-block;font-weight:600;padding:.5rem .9rem;margin-top:.2rem;border:1px solid var(--bad);border-radius:7px;background:var(--badbg);color:var(--bad);text-decoration:none}
a{color:var(--acc)}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.note{color:var(--mut);font-size:.87rem;margin:.3rem 0}
.msg{padding:.6rem .9rem;border-radius:10px;margin:0 0 .8rem;background:var(--okbg);border:1px solid #1f4a30;color:var(--ok)}
.err{background:var(--badbg);border-color:#5a2a26;color:var(--bad)}
.pill{display:inline-block;padding:1px 9px;border-radius:999px;font-size:.78rem;font-weight:600;background:var(--line);color:var(--mut);white-space:nowrap}
.pill.ok{background:var(--okbg);color:var(--ok)}.pill.bad{background:var(--badbg);color:var(--bad)}.pill.warn{background:var(--warnbg);color:var(--warn)}
.pills{display:flex;gap:.4rem;flex-wrap:wrap;margin:0 0 .6rem}
.row{display:flex;justify-content:space-between;align-items:center;gap:.5rem;padding:.4rem 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}
code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.85rem;word-break:break-all;color:var(--fg)}
.chk{display:flex;gap:.5rem;align-items:center;font-size:.9rem;color:var(--fg);text-transform:none;letter-spacing:0;margin:.7rem 0 0}
.chk input{width:1.1rem;height:1.1rem;flex:none;accent-color:var(--acc)}
.iface{border-top:1px solid var(--line);padding:.55rem 0 .15rem}
.iface .pills{margin:0 0 .35rem;align-items:center}
.iface b{font-weight:600}
dl.facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:.15rem .8rem;margin:0 0 .3rem;font-size:.87rem}
dl.facts dt{color:var(--mut)}
dl.facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
@media (max-width:420px){dl.facts{grid-template-columns:minmax(0,1fr)}dl.facts dd{margin-bottom:.35rem}}
"""


def esc(s):
    return html.escape(str(s), quote=True)


def page(title, body, nav="", tag="SYSTEM", refresh=0, wide=False):
    """One page in the unit's look. nav: on the normal network, which of the two surfaces this is
    (SETUP, named System, or DASH, named Dashboard); "" on the setup network, which has one.
    wide: as wide as the Dashboard (body in web/style.css), with lines and fields no longer than elsewhere."""
    links = ""
    if nav:
        links = "<nav aria-label=Sections>%s</nav>" % "".join(
            "<a href='%s'%s>%s</a>" % (href, " class=on aria-current=page" if href == nav else "", text)
            for href, text in ((DASH, "Dashboard"), (SETUP, "System")))
    # Keep the Setup AP and Dashboard sign-in unchanged; System uses the same mark as Dashboard.
    logo = ('<div style="display:flex;align-items:center;gap:10px">'
            '<svg id="smartspot-system-logo" aria-hidden="true" xmlns="http://www.w3.org/2000/svg" width="42" height="42" viewBox="0 0 96 96">'
            '<rect width="96" height="96" rx="23" fill="#6B5327"/>'
            '<rect x="2.4" y="2.4" width="91.2" height="91.2" rx="20.6" fill="#12151A"/>'
            '<g fill="none" stroke="#F9B934" stroke-width="9" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M41 26L44.5 22.5A20.506 20.506 0 0 1 73.5 51.5L70 55"/>'
            '<path d="M55 70L51.5 73.5A20.506 20.506 0 0 1 22.5 44.5L26 41"/></g>'
            '<circle cx="48" cy="48" r="11" fill="#F9B934"/></svg>') if nav == SETUP else ""
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'><meta name=color-scheme content=dark>%s"
            "<title>%s</title><style>%s</style></head><body><main%s><header>%s<div><h1>Smart<b>SPOT</b></h1>"
            "<div class=tag>%s</div></div>%s%s</header>%s"
            "<p class=note>SmartSPOT setup</p></main></body></html>"
            % ("<meta http-equiv=refresh content=%d>" % refresh if refresh else "", esc(title), CSS, " class=wide" if wide else "",
               logo, esc(tag), "</div>" if logo else "", links, body)).encode("utf-8")


HOTSPOT = {
    "active": "The hotspot program runs.",
    "activating": "The hotspot program is starting.",
    "failed": "The hotspot program did not start, or stopped with an error. These pages work without it: check the "
              "callsign here; the rest of its configuration is in /etc/smartspotd/smartspotd.conf on the unit (SSH).",
}


def landing(token, flash=None, nxt="setup", front=False, first=False):
    """What anybody on the local network may see: how to sign in, and nothing about this unit.
    nxt: where the sign-in leads, and comes back to when the code was wrong ("setup" or "dashboard").
    front: it came through the HTTPS frontend on the unit (class Front), not over plain HTTP.
    first: a card as the image made it (factory.py): Shut down… asks for no code (and that much it does say of the unit)."""
    out = []
    if flash:
        out.append("<div class='msg%s'>%s</div>" % (" err" if flash[0] == "err" else "", esc(flash[1])))
    out.append("<section><h2>Sign in</h2><p class=note>This is a SmartSPOT hotspot. Its settings are behind the "
               "setup code of this unit.</p><form method=post action=/login>"
               "<input type=hidden name=token value='%s'><input type=hidden name=next value='%s'>"
               "<label for=code>Setup code</label>"
               "<input type=password id=code name=code maxlength=63 autocomplete=off autocapitalize=none "
               "spellcheck=false autofocus><button type=submit>Sign in</button></form></section>"
               % (esc(token), "dashboard" if nxt == "dashboard" else "setup"))
    if not front:                       # the unit's own network only: never through the frontend
        out.append(powerpage.entry(token if first else None))
    out.append("<section><h2>Where the setup code is</h2><p class=note>Every unit makes its own at its first start; "
               "there is no code that works on all of them.</p><ul class=note>"
               "<li>On a screen connected to the unit (HDMI), above the login prompt: nothing has to be switched off for it.</li>"
               "<li>In the file <code>SMARTSPOT-ACCESS.txt</code> on the small partition of the SD card, which any computer can "
               "open. The unit writes it at its first start and goes on running: writing it switches nothing off. "
               + ("Take the card out only after the unit has been switched off, never while it runs: through this HTTPS "
                  "frontend that is under Power on the System page, once you have signed in; give it half a minute after the "
                  "Yes.</li>" if front else           # the frontend offers no way to switch off before signing in (test_firstoff)
                  "Take the card out only after the unit has been shut down, never while it runs: Shut down… on these pages, on "
                  "your own network or on the setup network, asks a unit that nobody has set up yet only whether you are sure, "
                  "Yes or No, and once it has been set up the setup code first; give it half a minute after the Yes.</li>") +
               "<li>A code of your own, given before the first start: <code>setup_code = ...</code> in a file "
               "<code>smartspot-setup.txt</code> on that partition.</li>"
               "<li>For somebody logged in on the unit: <code>sudo smartspot-helper setup-code</code>.</li></ul>"
               + ("<p class=note>This page came over HTTPS, through the HTTPS frontend on the unit itself (private "
                  "HTTPS).</p></section>" if front else
                  "<p class=note>This page is plain HTTP, without encryption: it only answers on your own local "
                  "network.</p></section>"))
    return page(TITLE, "".join(out), nav=DASH if nxt == "dashboard" else SETUP,
                tag="DASHBOARD" if nxt == "dashboard" else "SYSTEM")


def unavailable(why, guest=False):
    """/dashboard/ while the dashboard cannot be shown: why, and the way on. guest: for somebody who
    is not signed in, who is told that it is away and not what is wrong with the unit."""
    if guest:
        say, on = dash.guest_why(why), ("The settings are behind the setup code of this unit: "
                                        "<a href='/dashboard/signin'>sign in</a>.")
    else:
        say, on = dash.NOT_READY.get(why, why), "The settings do not need the hotspot program: <a href='/setup/'>the setup page</a>."
    return page("SmartSPOT dashboard", "<section><h2>Dashboard</h2><p class=pills><span class='pill bad'>not available</span></p>"
                "<p>%s</p><p class=note>This page looks again by itself every few seconds. %s</p></section>" % (esc(say), on),
                nav=DASH, tag="DASHBOARD", refresh=5)


def policy(st):
    """The Content-Security-Policy of what render() makes of this status: a script only where the list of networks is."""
    return PICK_CSP if st.get("networks") else CSP


KIND = {"ethernet": "Cable (Ethernet)", "wifi": "Wi-Fi"}
STATE_PILL = {"connected": "ok", "connecting": "warn", "disconnected": "", "unavailable": "", "unmanaged": "", "unknown": ""}
SCOPE = {"lan": "local network", "link-local": "link-local: this cable or Wi-Fi only", "unique-local": "unique local: this site only",
         "global": "global", "shared": "shared (100.64/10)", "public": "public", "other": "other"}


def network(net):
    """System → This unit: which interfaces the unit has, what each is on, and which is the way out (netinfo.py). Every
    word that comes from elsewhere is escaped; the tailnet has a section of its own."""
    if not isinstance(net, dict) or not net.get("ok"):
        return "<p class=note>What the interfaces are on is not known now: NetworkManager did not answer.</p>"
    ifaces = [i for i in net.get("ifaces") or () if isinstance(i, dict) and i.get("kind") in KIND]
    up = [i for i in ifaces if i.get("uplink")]
    out = ["<p class=note>Way out to the internet (uplink): %s.</p>" % (
        "%s, <code>%s</code>" % (KIND[up[0]["kind"]], esc(up[0].get("dev", ""))) if up else
        "not known" if any(i.get("state") == "connected" and not i.get("setup") for i in ifaces) else "none")]
    for kind in KIND:
        mine = [i for i in ifaces if i["kind"] == kind]
        if not mine:
            out.append("<div class=iface><p class=pills><b>%s</b> <span class=pill>not found</span></p><p class=note>%s</p></div>" % (
                KIND[kind], "This unit has no such interface, or NetworkManager does not see one."))
        for i in mine:
            state = i.get("state") if i.get("state") in STATE_PILL else "unknown"
            pills = ["<b>%s</b>" % KIND[kind], "<code>%s</code>" % esc(i.get("dev", "")),
                     "<span class='pill %s'>%s</span>" % (STATE_PILL[state], esc(state))]
            if i.get("uplink"):
                pills.append("<span class='pill ok'>uplink</span>")
            facts = []
            if kind == "ethernet":
                carrier = i.get("carrier")
                link = "no cable, or nothing at its other end" if carrier is False else "not reported" if carrier is None else "cable in"
                if carrier:
                    speed, duplex = i.get("speed"), i.get("duplex")
                    link += ", " + ("%d Mb/s" % speed if isinstance(speed, int) and not isinstance(speed, bool) else "speed not reported")
                    link += ", " + ("%s duplex" % duplex if duplex in ("full", "half") else "duplex not reported")
                facts.append(("Link", esc(link)))
            elif i.get("setup"):
                facts.append(("Network", "the unit's own setup network"))
            elif state == "connected":
                name, signal = i.get("ssid"), i.get("signal")
                facts.append(("Network", "not known" if name is None else
                              "a network that does not show its name" if name == "" else "<code>%s</code>" % esc(clean(name, 64))))
                if isinstance(signal, int) and not isinstance(signal, bool) and 0 <= signal <= 100:
                    facts.append(("Signal", "%d %%" % signal))
            for fam, key in (("IPv4", "ipv4"), ("IPv6", "ipv6")):
                addrs = [a for a in i.get(key) or () if isinstance(a, dict)]
                if addrs:
                    facts.append((fam, "<br>".join("<code>%s</code> %s" % (esc(a.get("address", "")), esc(SCOPE.get(a.get("scope"), "other")))
                                                   for a in addrs)))
                elif state == "connected":
                    facts.append((fam, "none"))
            out.append("<div class=iface><p class=pills>%s</p>%s</div>" % (" ".join(pills), "<dl class=facts>%s</dl>" % "".join(
                "<dt>%s</dt><dd>%s</dd>" % f for f in facts) if facts else ""))
    return "".join(out)


def render(st, token, flash=None, lan=False, why=None, net=None, ts=None, here=False, first=False, backup=None):
    """The one page, from the controller's status. why: on the normal network, "" when the dashboard
    is ready, else the word in dash.NOT_READY that says why it is not. net: what netinfo.py says of the interfaces
    (None: not shown). ts: what the controller says of Tailscale, for the section of who is signed in (tailpage.py);
    here: this page came through the owner's HTTPS frontend. first: the setup network's page of a card as the image
    made it (factory.py): Shut down… asks for no code."""
    hid = "<input type=hidden name=token value='%s'>" % esc(token)
    out = []
    if flash:
        out.append("<div class='msg%s'>%s</div>" % (" err" if flash[0] == "err" else "", esc(flash[1])))
    err = st.get("last_error")
    if isinstance(err, dict) and err.get("why"):
        out.append("<div class='msg err'>Could not join the Wi-Fi network <b>%s</b>: %s.</div>"
                   % (esc(err.get("ssid", "")), esc(err["why"])))
    up = st.get("uplink", {})
    hot = st.get("hotspot")
    pills = ["<span class='pill %s'>%s</span>" % (("ok", "network: cable") if up.get("ethernet") else
                                                 ("ok", "network: Wi-Fi") if up.get("wifi") else ("warn", "network: setup only"))]
    if hot:
        pills.append("<span class='pill %s'>hotspot: %s</span>" % {
            "active": ("ok", "running"), "activating": ("warn", "starting"), "failed": ("bad", "failed")}.get(hot, ("", "not running")))
    if lan and why is not None:
        pills.append("<span class='pill %s'>dashboard: %s</span>" % (("ok", "ready") if not why else ("warn", "not available")))
    out.append("<section><h2>This unit</h2><p class=pills>%s</p><p class=note>%s.</p>" % ("".join(pills), esc(st.get("why", ""))))
    if lan and why is not None:
        out.append("<p class=note>%s</p>" % ("The dashboard shows the hotspot at work: <a href='/dashboard/'>open the dashboard</a>."
                                             if not why else "The dashboard is not available: " + esc(dash.NOT_READY.get(why, why))))
    if lan:
        where = (st.get("lan") or {}).get("addresses") or []
        out.append("<p class=note>On your network as <code>%s.local</code>%s.</p>" % (
            esc(st.get("hostname") or "smartspot"),
            " (%s)" % ", ".join("<code>%s</code>" % esc(a) for a in where[:6]) if where else ""))
    if net is not None:
        out.append(network(net))
    if hot in HOTSPOT:
        out.append("<p class=note>%s</p>" % esc(HOTSPOT[hot]))
    elif hot and st.get("callsign"):
        out.append("<p class=note>The hotspot program does not run.</p>")
    if up.get("link") and not up.get("ethernet"):
        out.append("<p class=note>The network cable gives a link, but the unit got no address on it.</p>")
    if st.get("retry_in") is not None and st.get("saved"):
        out.append("<p class=note>It tries the Wi-Fi networks it knows again by itself, the next time in about "
                   "%d min; nobody has to be here for that.</p>" % max(1, (st["retry_in"] + 59) // 60))
    out.append("</section>")
    if not lan:                         # the setup network: before anything is set up (signed in, it is Power, at the bottom)
        out.append(powerpage.entry(token if first else None))

    # --- Wi-Fi ---
    nets = st.get("networks") or []
    opts = "".join("<option value='%s'>%s (%d%%%s)</option>" % (
        esc(n["ssid"]), esc(n["ssid"]), n.get("signal", 0), "" if n.get("security") else ", open") for n in nets)
    out.append("<section><h2>Wi-Fi network</h2><form method=post action=/wifi>" + hid)
    if nets:
        age = st.get("networks_age")
        out.append("<label for=pick>Networks seen%s</label><select id=pick name=pick><option value=''>"
                   "(type the name below)</option>%s</select>"
                   % ("" if age is None or age < 90 else " %d min ago" % (age // 60), opts))
    out.append("<label for=ssid>Network name (SSID)</label>"
               "<input type=text id=ssid name=ssid maxlength=32 autocomplete=off autocapitalize=none spellcheck=false>"
               "<label for=psk>Passphrase</label>"
               "<input type=text id=psk name=psk maxlength=64 autocomplete=off autocapitalize=none spellcheck=false>"
               "<p class=note>Leave the passphrase empty for an open network.</p>"
               "<label for=country>Country (two letters, as in BE, NL, DE, US)</label>"
               "<input type=text id=country name=country maxlength=2 value='%s' autocomplete=off>"
               "<p class=note>Tells the radio which channels it may use where you are.</p>"
               "<label class=chk><input type=checkbox name=hidden value=1> The network does not show its name (hidden)</label>"
               "<label class=chk><input type=checkbox name=keep value=1> Keep it even if it cannot be joined now "
               "(it is somewhere else)</label>"
               "<button type=submit>Join this network</button>"
               "<p class=note>%s</p></form>" % (esc(st.get("country", "")), esc(
                   "The unit tries at once and keeps the network it is on. If you reach it over its Wi-Fi, that "
                   "goes away for the try: when the new network cannot be joined, this page says why once the unit "
                   "is back." if lan else
                   "The setup network goes away while the unit tries. If it could not join, the setup "
                   "network is back within a minute or two and this page says why.")))
    if nets:
        out.append("<script>%s</script>" % PICK_JS)
    saved = st.get("saved") or []
    if saved:
        out.append("<h2 style='margin-top:1rem'>Known networks</h2>")
        for p in saved:
            out.append("<div class=row><span>%s%s</span><form method=post action=/forget>%s"
                       "<input type=hidden name=uuid value='%s'><button class=quiet type=submit>Forget</button></form></div>"
                       % (esc(p.get("ssid", "")), "" if p.get("verified") else " <span class=note>(never joined yet)</span>",
                          hid, esc(p.get("uuid", ""))))
        out.append("<form method=post action=/retry>%s<button class=quiet type=submit style='margin-top:.6rem'>"
                   "Try the known networks again now</button></form>" % hid)
    out.append("</section>")

    # --- callsign ---
    call = st.get("callsign", "")
    reset = (" <button class=quiet type=submit formaction=/factory-reset formnovalidate>Factory reset</button>"
             if lan and st.get("bench_reset") else "")
    note = "Saving starts the hotspot program again."
    if not call:
        note = ("The bench radio starts on boot until you save a callsign." if st.get("bench_reset") else
                "The hotspot program starts once it has a callsign; it does not transmit before.")
    out.append("<section><h2>Callsign</h2><form method=post action=/callsign>%s"
               "<label for=call>The callsign of this hotspot</label>"
               "<input type=text id=call name=callsign maxlength=31 value='%s' autocomplete=off autocapitalize=characters "
               "spellcheck=false><p class=note>%s</p><button type=submit>Save</button>%s</form></section>"
               % (hid, esc(call), note, reset))

    # --- SSH ---
    ssh = st.get("ssh") or {}
    out.append("<section><h2>SSH key</h2>")
    if not ssh.get("user"):
        out.append("<p class=note>This unit has no login user for SSH.</p>")
    else:
        out.append("<p class=note>Logging in is with a key, as the user <code>%s</code>; there is no password. "
                   "The SSH server is %s.</p>" % (esc(ssh["user"]), "on" if ssh.get("running") else
                                                  "off until the first key is added"))
        for k in ssh.get("keys") or []:
            out.append("<div class=row><span><code>%s</code><br><span class=note>%s %s</span></span>"
                       "<form method=post action=/ssh-remove>%s<input type=hidden name=fingerprint value='%s'>"
                       "<button class=quiet type=submit>Remove</button></form></div>"
                       % (esc(k.get("fingerprint", "")), esc(k.get("type", "")), esc(k.get("comment", "")), hid,
                          esc(k.get("fingerprint", ""))))
        out.append("<form method=post action=/ssh-add>%s<label for=key>Public key (the line in your .pub file)</label>"
                   "<textarea id=key name=key autocomplete=off autocapitalize=none spellcheck=false></textarea>"
                   "<button type=submit>Add key</button></form>" % hid)
    out.append("</section>")

    # --- the setup network itself ---
    setup = st.get("setup") or {}
    out.append("<section><h2>The setup network</h2><p class=note>%s <b>%s</b>. It is only up while the unit "
               "has no other network.</p><form method=post action=/setup-passphrase>%s"
               "<label for=sp>A passphrase of your own for it (12 characters or more)</label>"
               "<input type=text id=sp name=passphrase maxlength=63 autocomplete=off autocapitalize=none spellcheck=false>"
               "<button type=submit>Change</button><p class=note>Counts from the next time the setup network starts. "
               "It is also in the file SMARTSPOT-ACCESS.txt on the SD card.</p></form></section>"
               % ("Without a network the unit starts its own:" if lan else "You are on", esc(setup.get("ssid", "")), hid))
    if lan:
        out.append(hostname_section(st, ts, hid))
        out.append("<section><h2>Setup code</h2><form method=post action=/setup-code>%s"
                   "<label for=nc>A setup code of your own (12 characters or more)</label>"
                   "<input type=password id=nc name=code maxlength=63 autocomplete=off autocapitalize=none "
                   "spellcheck=false><button type=submit>Change</button><p class=note>It is what these pages ask "
                   "for on your network, and it is written to SMARTSPOT-ACCESS.txt on the SD card. Everybody else "
                   "who was signed in is signed out.</p></form>"
                   "<form method=post action=/logout>%s<button class=quiet type=submit style='margin-top:.6rem'>"
                   "Sign out</button></form></section>" % (hid, hid))
        if ts is not None:
            out.append(tailpage.section(ts["ts"], ts["front"], token, here))
        if backup is not None:
            out.append(backuppage.section(backup, token))
        out.append(powerpage.section(st.get("power"), token))        # last, and in no other form
    return page(TITLE, "".join(out), nav=SETUP if lan else "", wide=lan)


def hostname_section(st, ts, hid):
    """System -> Hostname: the unit's name on its own network, which the owner may change here (unitname.rename), and Tailscale's
    name of it, which is Tailscale's and not changed here."""
    name = st.get("hostname") or "smartspot"
    where = (st.get("lan") or {}).get("addresses") or []
    tsname = (((ts or {}).get("ts") or {}).get("name") or "").rstrip(".")
    rows = [("Local network (mDNS)", "<code>%s.local</code>%s" % (esc(name), " (%s)" % ", ".join(
                "<code>%s</code>" % esc(a) for a in where[:6]) if where else "")),
            ("Tailnet (Tailscale)", "<code>%s</code>" % esc(tsname) if tsname else "none")]
    return ("<section><h2>Hostname</h2><dl class=facts>%s</dl><p class=note>The tailnet name is Tailscale's own, and a change "
            "here leaves it as it is. (Tailscale tells the tailnet the unit's name when it starts: when it has no name of its own "
            "for this unit, it is first given the one it has on the tailnet now.)</p><form method=post action=/hostname>%s<label for=hn>Another name on the local network</label>"
            "<input type=text id=hn name=name maxlength=63 value='%s' autocomplete=off autocapitalize=none spellcheck=false>"
            "<button type=submit>Change</button><p class=note>Letters a to z, digits and -, up to 63 of them; <code>.local</code> "
            "is added by itself. It counts at once, with no restart; the pages are then at the new name, where you sign in once "
            "more. The callsign, the setup code, the networks and Tailscale stay as they are.</p></form></section>"
            % ("".join("<dt>%s</dt><dd>%s</dd>" % r for r in rows), hid, esc(name)))


def renamed(ans, front, code=""):
    """The page after a new name: where the pages are now. code: the name came with a restore (backuppage.done()), which says itself what else
    changed; and which setup code it is that opens the pages there."""
    name = ans["name"]
    links = ["<a href='http://%s.local/setup/'>http://%s.local/</a>" % (name, name)]
    for a in ans.get("addresses") or []:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_link_local:                    # fe80::...: no address to open without the name of the interface
            continue
        host = "[%s]" % ip if ip.version == 6 else str(ip)
        links.append("<a href='http://%s/setup/'>http://%s/</a>" % (esc(host), esc(host)))
    if ans.get("mdns") == "announced" and ans.get("as"):
        mdns = ("Another device on the network has that name already: for now, mDNS calls this unit <code>%s.local</code>, and "
                "the pages answer to that too. Give it another name if you like." % esc(ans["as"]))
    elif ans.get("mdns") == "announced":
        mdns = "Other devices find it by the new name at once; some remember the old one for a minute or so."
    else:
        mdns = ("mDNS (the <code>.local</code> name) says the new name from the next start of the unit; by its address it "
                "is there now.")
    body = ["<section><h2>The unit is called %s now</h2>" % esc(name),
            "<p>On your network: %s%s.</p>" % (links[0], ", or by its address: " + ", ".join(links[1:]) if links[1:] else ""),
            "<p class=note>%s</p>" % mdns,
            "<p class=note>%sThe old name is no longer this unit's.</p>" % (
                "" if code else "No restart: the hotspot, the callsign, the setup code and the networks are as they were. ")]
    if ans.get("tailnet_dns"):
        body.append("<p class=note>On the tailnet it stays <code>%s</code>%s.</p>" % (esc(ans["tailnet_dns"]), (
            ": Tailscale was given <code>%s</code>, the name it had, as its own, so that it does not follow the new one" % esc(ans["tailnet"])
            if ans.get("tailnet") else ", which Tailscale has as a name of its own")))
    elif ans.get("tailnet"):
        body.append("<p class=note>Tailscale was given <code>%s</code>, the name it had, as its own: on a tailnet it does not follow "
                    "the new one.</p>" % esc(ans["tailnet"]))
    if front:
        body.append("<p>This address stays as it is: <a href='/setup/'>back to the System page</a>.</p>")
    else:
        body.append("<p>The browser does not take the sign-in along to another name: sign in once more there, with %s.</p>" % (
            code or "the same setup code"))
    body.append("</section>")
    return "".join(body)


def host_of(header):
    """(name, port) of a Host header, in small letters; ('', '') when it is none."""
    h = (header or "").strip().lower()
    m = re.fullmatch(r"(\[[0-9a-f:.]+(%25[a-z0-9_.-]+)?\]|[a-z0-9.-]+)(:([0-9]{1,5}))?", h)
    if not m:
        return "", ""
    name = m.group(1)
    if name.startswith("["):
        name = "[" + name[1:-1].split("%")[0] + "]"
    return name.rstrip("."), m.group(4) or ""


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "smartspot-setup"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = 15

    def log_message(self, fmt, *args):      # nothing a client sends is written to the journal
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=(), csp=CSP):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Content-Type-Options", "nosniff")
        # Not "no-referrer": with that a browser sends the forms of these pages with "Origin: null",
        # and do_POST rightly refuses a form that does not say it comes from this unit. With
        # "same-origin" the unit's own pages say so, and nothing is told to any other site.
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _home(self):
        return "http://%s/" % self.server.address

    def _redirect(self, code=302, extra=(), where=SETUP):
        # On the normal network the unit has more than one name: back to the one that was used.
        if self.server.kind != "lan":
            where = self._home()
        self._send(code, b"", extra=(("Location", where),) + tuple(extra))

    def _mine(self):
        srv = self.server
        if srv.kind != "lan":
            host = (self.headers.get("Host") or "").strip().lower()
            return host in (srv.address, srv.address + ":80")
        name, port = host_of(self.headers.get("Host"))
        if srv.front:
            # Behind the owner's HTTPS frontend: the one name it was set up for, or this port itself. And never the internet: nothing here
            # switches a Tailscale Funnel on, but somebody on the unit can, and then Tailscale says so of every request that comes that way.
            if self.headers.get("Tailscale-Funnel-Request") is not None:
                return False
            return (name == srv.front and port in ("", "443")) or (name == "127.0.0.1" and port == str(srv.server_address[1]))
        return srv.shared.is_mine(name) and port in ("", "80", str(srv.server_address[1]))

    def _origin(self):
        """What the browser says a page of this unit comes from."""
        if self.server.front:
            return "https://" + self.server.front
        return "http://" + (self.headers.get("Host") or "").strip().lower()

    def _same_origin(self, need=False):
        """A form that a page of another site made the browser send says so: not taken. need: the
        browser has to say where it comes from (a WebSocket: a browser always does)."""
        origin = self.headers.get("Origin")
        if origin is None:
            if need:
                return False
        elif origin.strip().lower() != self._origin():
            return False
        return (self.headers.get("Sec-Fetch-Site") or "same-origin").strip().lower() in ("same-origin", "none")

    def _session(self):
        """The session of who asks, on the normal network; None when they are not signed in."""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return self.server.shared.session(v, self.client_address[0])
        return None

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        srv = self.server
        path = self.path.split("?", 1)[0]
        if srv.kind == "lan":
            return self._get_lan(path)
        if not self._mine() or path not in ("/", powerpage.OFF):
            # Any other name or page: a phone checking whether it is on the internet. Send it here.
            return self._redirect()
        if path == powerpage.OFF:
            return self._off_page()
        ask(srv.env, {"op": "ping"}, 5)
        ans = ask(srv.env, {"op": "status"}, 10)
        if not ans or not ans.get("ok"):
            return self._send(503, page("SmartSPOT setup", "<section><p>The unit is busy. Try again in a moment.</p></section>"))
        flash = srv.take_flash(self.client_address[0])
        self._send(200, render(ans["status"], srv.token, flash, net=self._netinfo(), first=self._first(ans["status"])),
                   csp=policy(ans["status"]))

    def _first(self, st=None):
        """Shut down… without the setup code for this request? Only when the controller says this is a card as the image made it
        (factory.py; st: its status when the page has it already, else it is asked, with "first-off-get": that only looks at files),
        and only on the two ways in that offer it: the setup network's socket, and one of the unit's own network that is no HTTPS
        frontend; never for a request that says something passed it on."""
        if self.server.front or powerpage.relayed(self.headers):
            return False
        if st is None:
            ans = ask(self.server.env, {"op": "first-off-get"}, 10)
            return bool(ans) and ans.get("ok") is True and ans.get("open") is True
        return isinstance(st, dict) and st.get("first_off") is True

    def _netinfo(self):
        """What the interfaces are on, for a page that shows it (netinfo.py): {"ok": False} when it cannot be asked."""
        ans = ask(self.server.env, {"op": "netinfo"}, 10)
        return ans["net"] if ans and ans.get("ok") and isinstance(ans.get("net"), dict) else {"ok": False}

    def _get_lan(self, path):
        srv, sh = self.server, self.server.shared
        if not self._mine():
            # A name that is not this unit's (another site's name made to point here): nothing.
            return self._send(421, b"This is not the name or address of this unit.\n", "text/plain; charset=utf-8")
        if path == "/":
            # The one entry: the dashboard when it can be shown, else the setup page. For now, not for good.
            return self._send(302, b"", extra=(("Location", DASH if sh.look()[0] else SETUP),))
        if path in ("/setup", "/dashboard", "/app"):
            return self._send(308, b"", extra=(("Location", path + "/"),))
        who = self.client_address[0]
        sess = self._session()
        if path.startswith(DASH):
            return self._dashboard(path[len(DASH):], sess, who)
        if path.startswith(APP):
            got = dash.asset(srv.env, path[len(APP):], apppage.FILES)
            if got is None:
                return self._send(404, b"")
            return self._send(200, got[0], got[1], csp=apppage.csp(self._origin().split("//", 1)[1]))
        if path == powerpage.QUESTION:
            return self._question(sess)
        if path == powerpage.OFF:
            return self._off_page()
        if path == tailpage.PAGE:
            return self._tailscale_page(sess)
        if path == backuppage.PAGE:
            return self._question(sess, "restore", backuppage)
        if path != SETUP:
            return self._send(404, b"")
        if sess is None and self._first():          # a card as the image made it: Shut down… without the setup code (never through a frontend)
            return self._send(200, landing(sh.token, sh.take_flash(who), first=True))
        if sess is None:
            return self._send(200, landing(sh.token, sh.take_flash(who), front=bool(srv.front)))
        ans = ask(srv.env, {"op": "status"}, 10)
        if not ans or not ans.get("ok"):
            return self._send(503, page(TITLE, "<section><p>The unit is busy. Try again in a moment.</p></section>", nav=SETUP))
        flash = sess.pop("said", None) or sh.take_flash(who)
        self._send(200, render(ans["status"], sess["csrf"], flash, lan=True, why=sh.look()[1], net=self._netinfo(), ts=self._tscard(),
                               backup=self._backup_card(), here=bool(srv.front)), csp=policy(ans["status"]))

    def _tscard(self):
        """What the controller says of Tailscale (tailscale.card()), for the section of who is signed in."""
        ans = ask(self.server.env, {"op": "tailscale-get"}, 15)
        if ans and ans.get("ok") and isinstance(ans.get("ts"), dict):
            return {"ts": ans["ts"], "front": ans.get("front") if isinstance(ans.get("front"), dict) else {}}
        return {"ts": {"state": "no-answer"}, "front": {}}

    def _backup_card(self):
        """What there is to say under Backup and restore (backup.py, card()); None when the controller does not have it for these pages."""
        ans = ask(self.server.env, {"op": "backup-get"}, 15)
        return ans["card"] if ans and ans.get("ok") and isinstance(ans.get("card"), dict) else None

    def _tailscale_page(self, sess):
        """GET /setup/tailscale: how a join goes, looked at again every few seconds while it does; or the question about
        Disconnect. To look at it changes nothing."""
        srv, sh = self.server, self.server.shared
        if sess is None:
            return self._redirect(303)
        q, now = sess.get("tsleave"), sh.clock()
        if q is not None:
            with q.lock:
                if q.told:
                    sess["tsleave"] = None
                elif not q.left(now):
                    sess["tsleave"] = None
                    sess["said"] = ("ok", tailpage.RAN_OUT)
                    return self._redirect(303)
                else:
                    q.shown = now
                    return self._send(200, page(TITLE, tailpage.question(q, sess["csrf"], bool(srv.front), sh.name()), nav=SETUP,
                                                refresh=int(q.left(now)) + 1))
        card, said = self._tscard(), sess.pop("said", None)
        body = ("<div class='msg%s'>%s</div>" % (" err" if said[0] == "err" else "", esc(said[1])) if said else "") + "<section>%s</section>" % (
            tailpage.body(card["ts"], card["front"], sess["csrf"], bool(srv.front), follow=True))
        return self._send(200, page(TITLE, body, nav=SETUP, refresh=tailpage.refresh(card["ts"])))

    def _dashboard(self, rest, sess, who):
        """/dashboard/...: only what is named here. To look needs no session; the WebSocket, which
        is the one way to work the hotspot, does (_ws)."""
        srv, sh = self.server, self.server.shared
        if rest == "ws":
            return self._ws(sess)
        if rest == "session":           # the open dashboard asks whether it is signed in (still)
            return self._send(204 if sess is not None else 401, b"")
        if rest == "monitor":           # the read model, for anybody here; nothing of this request goes anywhere
            if not self._same_origin():
                return self._send(403, b"")
            code, body = sh.feed.read()
            return self._send(code, body, "application/json")
        if rest == "meter":             # the audio meter, for anybody here in the same way: how loud it is, and no sound
            if not self._same_origin():
                return self._send(403, b"")
            return self._send(200, sh.feed.meter(), "application/json")
        if rest == "links":             # the Links tab, for who is signed in: read here, changed by a POST (do_POST)
            if sess is None:
                return self._send(401, b"")
            if not self._same_origin():
                return self._send(403, b"")
            ans = ask(srv.env, {"op": "links-get"}, 10)
            if not ans or not ans.get("ok") or not isinstance(ans.get("links"), dict):
                return self._json(503, {"ok": False, "error": clean(ans.get("error", ""), 300) if ans else "The unit did not answer. Try again in a moment."})
            return self._json(200, {"ok": True, "token": sess["csrf"], "config": ans["links"], "apply": ans.get("apply"),
                                    "lookup": lookup.shown(sh.geocoder) if sh.geocoder else None, "lookup_by": sh.geocoder_by})
        if rest == "radio":             # the Radio tab, for who is signed in, as the Links tab is
            if sess is None:
                return self._send(401, b"")
            if not self._same_origin():
                return self._send(403, b"")
            ans = ask(srv.env, {"op": "radio-get"}, 10)
            if not ans or not ans.get("ok"):
                return self._json(503, {"ok": False, "error": clean(ans.get("error", ""), 300) if ans else "The unit did not answer. Try again in a moment."})
            got = {k: ans.get(k) for k in ("radio", "audio", "test", "cal", "cal_stuck", "quiet", "smeter", "parrot", "defaults", "ctcss")}
            if srv.front and isinstance(got["test"], dict) and got["test"].get("policy") != "on":
                got["test"] = dict(got["test"], allowed=False)      # through the HTTPS frontend: only by the owner's own word (radio.py)
            return self._json(200, {"ok": True, "token": sess["csrf"], "front": bool(srv.front), **got})
        if rest == "buttons":           # the Buttons tab and the buttons on Control, for who is signed in, as the Links tab is
            if sess is None:
                return self._send(401, b"")
            if not self._same_origin():
                return self._send(403, b"")
            ans = ask(srv.env, {"op": "buttons-get"}, 10)
            if not ans or not ans.get("ok"):
                return self._json(503, {"ok": False, "error": clean(ans.get("error", ""), 300) if ans else "The unit did not answer. Try again in a moment."})
            return self._json(200, {"ok": True, "token": sess["csrf"], **{k: ans.get(k) for k in ("buttons", "links", "most")}})
        if rest == "update":            # the Update tab. A guest is told which version runs, as the Monitor says it too
            if not self._same_origin():
                return self._send(403, b"")
            if sess is None:
                return self._json(200, {"ok": True, "running": sh.feed.version()})
            ans = ask(srv.env, {"op": "update-get"}, 30)
            if not ans or not ans.get("ok"):
                return self._json(503, {"ok": False, "error": clean(ans.get("error", ""), 300) if ans else "The unit did not answer. Try again in a moment."})
            return self._json(200, {"ok": True, "token": sess["csrf"], **{k: ans.get(k) for k in ("running", "installed", "restart", "busy", "software", "system")}})
        if rest == "signin":            # the way from the Monitor to its controls: the setup code
            if sess is not None:
                return self._send(303, b"", extra=(("Location", DASH),))
            return self._send(200, landing(sh.token, sh.take_flash(who), "dashboard", front=bool(self.server.front)))
        if rest == "":
            backend, why = sh.look()
            got = dash.asset(srv.env, "") if backend else None
            if got is None:
                return self._send(503, unavailable(why or "files", guest=sess is None))
            return self._send(200, got[0], got[1], csp=dash.csp(self._origin().split("//", 1)[1]))
        got = dash.asset(srv.env, rest)
        if got is None:
            return self._send(404, b"")
        self._send(200, got[0], got[1])

    def _ws(self, sess):
        """The dashboard's WebSocket: checked as a form is, then passed on to the hotspot program's
        control port on the unit's own loopback address, for as long as the session counts."""
        srv, sh, h = self.server, self.server.shared, self.headers
        if sess is None or not self._same_origin(need=True):
            return self._send(403, b"")
        key = (h.get("Sec-WebSocket-Key") or "").strip()
        if (self.command != "GET" or (h.get("Upgrade") or "").strip().lower() != "websocket"
                or "upgrade" not in [t.strip().lower() for t in (h.get("Connection") or "").split(",")]
                or (h.get("Sec-WebSocket-Version") or "").strip() != "13" or not dash.KEY.fullmatch(key)):
            return self._send(400, b"")
        backend = sh.look()[0]
        if backend is None or not sh.tunnel(sess, +1):
            return self._send(503, b"")
        up = None
        try:
            try:
                up, early = dash.connect(backend, key)
            except OSError:
                return self._send(502, b"")
            down = self.connection
            srv.detach(down)                    # from here on this is not one of the few requests at once
            dash.at_once(down)
            try:
                down.setblocking(False)
                try:
                    sent = self.rfile.read1(65536) or b""       # what the browser sent behind its request already
                except OSError:
                    sent = b""
                down.settimeout(dash.SEND_WAIT)
                down.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              "Sec-WebSocket-Accept: %s\r\n\r\n" % dash.accept_of(key)).encode("ascii") + early)
                if sent:
                    up.sendall(sent)
            except OSError:
                return None
            dash.relay(down, up, lambda: sh.alive(sess) and not srv.closing)
        finally:
            sh.tunnel(sess, -1)
            if up is not None:
                up.close()
            self.close_connection = True
        return None

    def do_POST(self):
        srv = self.server
        if not self._mine() or not self._same_origin():
            return self._send(403, b"")
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            n = -1
        if srv.kind == "lan" and self.path == backuppage.UPLOAD and n >= 0:
            return self._upload(n)
        if n < 0 or n > MAX_BODY:
            return self._send(413, b"")
        try:
            f = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8"), keep_blank_values=True,
                                      strict_parsing=False, max_num_fields=16)
        except (UnicodeDecodeError, ValueError):
            return self._send(400, b"")

        def get(name):
            return f.get(name, [""])[0]

        path = self.path.split("?", 1)[0]
        who = self.client_address[0]
        lan = srv.kind == "lan"
        if path in powerpage.OFF_FORMS:         # before signing in, with tokens of its own
            return self._off(path, f)
        if lan and path == APP + "signin":      # this is the sign-in: there is no session yet to have a token of
            return self._app_signin(get("code"))
        sess = self._session() if lan else None
        if lan and path == "/login":
            want = srv.shared.token
        elif lan:
            if sess is None:
                return self._send(403, page(TITLE, SIGNED_OUT, nav=SETUP))
            want = sess["csrf"]
        else:
            want = srv.token
        if not secrets.compare_digest(get("token").encode(), want.encode()):
            return self._send(403, page("SmartSPOT setup", OLD_PAGE % (SETUP if lan else "/"), nav=SETUP if lan else ""))
        if lan and path == "/login":
            return self._login(get("code"), DASH if get("next") == "dashboard" else SETUP)
        if lan and path == "/logout":           # then the entry again: the Monitor when it can be shown, to look only
            srv.shared.drop(sess)
            if sess.pop("testing", False):      # an output test of theirs ends now, not when it is missed
                ask(srv.env, {"op": "radio-test", "do": "stop"}, 10)
            num = sess.pop("cal", None)         # and so does a calibration, with nothing changed
            if num:
                ask(srv.env, {"op": "radio-cal", "do": "stop", "id": num}, 10)
            return self._redirect(303, where="/", extra=(("Set-Cookie", COOKIE + "=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"
                                                           + ("; Secure" if srv.front else "")),))
        if lan and path == DASH + "links":
            return self._links(get("op"), get("data"))
        if lan and path == DASH + "buttons":
            return self._buttons(get("op"), get("data"))
        if lan and path == DASH + "update":
            return self._update(get("op"), get("of"))
        if lan and path == DASH + "lookup":
            return self._lookup(get("q"), get("to"))
        if lan and path == DASH + "radio":
            return self._radio(sess, get("op"), get("data"))
        if lan and path in powerpage.FORMS:
            return self._power(sess, f)
        if lan and path in tailpage.FORMS:
            return self._tailscale(sess, f)
        if lan and path in backuppage.FORMS:
            return self._restore(sess, f)
        if lan and path == "/hostname":
            return self._rename(get("name"))
        if not lan:
            ask(srv.env, {"op": "ping"}, 5)
        done = ""
        if lan and path == "/setup-code":
            ans, done = ask(srv.env, {"op": "claim-code", "code": get("code")}, 30), "The setup code was changed."
            if ans and ans.get("ok"):
                srv.shared.drop_all(keep=sess)
        elif path == "/wifi":
            ssid = get("ssid").strip() or get("pick")
            req = {"op": "wifi", "ssid": ssid, "psk": get("psk"), "hidden": get("hidden") == "1",
                   "keep": get("keep") == "1", "country": get("country").strip()}
            ans = ask(srv.env, req, 90)
            if ans and ans.get("ok"):
                if lan:
                    body = ("<section><h2>Trying to join %s</h2><p>That takes up to a minute. The unit keeps the "
                            "network it is on; <a href='/setup/'>back to the setup page</a>, which says how it went.</p>"
                            "<p>If you reached the unit over its Wi-Fi, that is gone for the try: find the unit on "
                            "the new network by the same name, or, when it could not join, back where it was or on "
                            "its own setup network.</p></section>" % esc(ans.get("ssid", ssid)))
                    return self._send(200, page(TITLE, body, nav=SETUP))
                body = ("<section><h2>Trying to join %s</h2><p>The setup network goes away now, and your phone or "
                        "laptop with it.</p><p>When the unit is on your network, the setup network stays away: "
                        "you are done here. Find the unit there as <code>%s.local</code>, where the same pages "
                        "ask for its setup code (SMARTSPOT-ACCESS.txt on the SD card).</p>"
                        "<p>When the setup network is back in a minute or two, the unit could not join. Connect to "
                        "it again and this page says why.</p></section>"
                        % (esc(ans.get("ssid", ssid)), esc(srv.shared.name())))
                return self._send(200, page("SmartSPOT setup", body))
        elif path == "/forget":
            ans, done = ask(srv.env, {"op": "wifi-forget", "uuid": get("uuid")}, 30), "Forgotten."
        elif path == "/retry":
            ans, done = ask(srv.env, {"op": "retry"}, 30), "Trying the known networks: the setup network goes away for a moment."
        elif lan and path == "/factory-reset":
            nonce = sess["reset"] = secrets.token_urlsafe(24)
            body = ("<section><h2>Factory reset?</h2><p>This stops the radio, clears the callsign and restores the "
                    "original radio settings. Wi-Fi, the setup code and hostname stay the same.</p>"
                    "<p>On the next boot the hotspot will send CW and start the parrot. It will keep the existing labels.</p>"
                    "<form method=post action=/factory-reset-confirm><input type=hidden name=token value='%s'>"
                    "<input type=hidden name=confirm value='%s'><button type=submit>Confirm factory reset</button> "
                    "<a href='/setup/'>Cancel</a></form></section>" % (esc(want), nonce))
            return self._send(200, page(TITLE, body, nav=SETUP))
        elif lan and path == "/factory-reset-confirm":
            nonce = sess.pop("reset", None)
            if not nonce or not secrets.compare_digest(get("confirm").encode(), nonce.encode()):
                return self._send(403, page(TITLE, OLD_PAGE % SETUP, nav=SETUP))
            ans = ask(srv.env, {"op": "factory-reset"}, 65)
            done = "Callsign and radio settings reset. Restart the unit to start the bench parrot."
        elif path == "/callsign":
            ans, done = ask(srv.env, {"op": "callsign", "callsign": get("callsign")}, 30), "Callsign saved."
        elif path == "/ssh-add":
            ans, done = ask(srv.env, {"op": "ssh-add", "key": get("key")}, 90), "Key added. The SSH server is on."
        elif path == "/ssh-remove":
            ans, done = ask(srv.env, {"op": "ssh-remove", "fingerprint": get("fingerprint")}, 30), "Key removed."
        elif path == "/setup-passphrase":
            ans = ask(srv.env, {"op": "setup-passphrase", "passphrase": get("passphrase")}, 30)
            done = "The setup network has a new passphrase, from the next time it starts."
        else:
            return self._send(404, b"")
        sh = srv.shared
        if ans is None:
            sh.put_flash(who, ("err", "The unit did not answer. Try again in a moment."))
        elif not ans.get("ok"):
            sh.put_flash(who, ("err", clean(ans.get("error", "That did not work."), 300)))
        else:
            sh.put_flash(who, ("ok", done))
        self._redirect(303)

    def _rename(self, text):
        """POST /hostname, from who is signed in: the unit's name on its own network (unitname.rename, through the controller)."""
        srv, sh, who = self.server, self.server.shared, self.client_address[0]
        ans = ask(srv.env, {"op": "hostname-set", "name": text if len(text) <= 255 else ""}, 60)
        if ans is None:
            sh.put_flash(who, ("err", "The unit did not answer. Try again in a moment."))
        elif not ans.get("ok"):
            sh.put_flash(who, ("err", clean(ans.get("error", "That did not work."), 300)))
        elif not isinstance(ans.get("name"), str) or not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", ans["name"]):
            sh.put_flash(who, ("err", "The unit gave an answer that is not a name."))
        elif not ans.get("changed"):
            sh.put_flash(who, ("ok", "%s.local is its name already: nothing was changed." % ans["name"]))
        else:
            return self._send(200, page(TITLE, renamed(ans, srv.front), nav=SETUP))
        return self._redirect(303)

    def _question(self, sess, about="power", of=powerpage):
        """GET /setup/power, or /setup/restore: the question about what was chosen. To look at it does nothing but show it."""
        sh = self.server.shared
        q, now = sess.get(about) if sess else None, sh.clock()
        if q is None or q.over():
            return self._redirect(303)
        left = q.left(now)
        if not left:
            with q.lock:                                # a yes that came in time may still be under way: nobody stops it by looking
                if not q.over():
                    sess[about] = None
                    sess["said"] = ("ok", of.RAN_OUT)
            return self._redirect(303)
        q.shown = now
        return self._send(200, page(TITLE, of.question(q, sess["csrf"]), nav=SETUP, refresh=int(left) + 1))

    def _power(self, sess, f):
        """Reboot, Halt, Shut down (powerpage.py): one is chosen, and then there is a yes or a no. do_POST saw to the
        session and the token, and to where the form comes from."""
        sh, d = self.server.shared, powerpage.form(self.path, f)
        if d is None:
            return self._send(400, page(TITLE, powerpage.NO_FORM, nav=SETUP))
        if self.path == "/power":
            sess["power"] = powerpage.Question(d["do"], sh.clock())
            return self._redirect(303, where=powerpage.QUESTION)
        q = sess.get("power")
        if q is None or not secrets.compare_digest(q.id, d["ticket"]):      # (one that was chosen since stays open)
            return self._not_done(sess, powerpage.CLOSED)
        if self.path == "/power-cancel" and not q.over():
            sess["power"] = None                        # a yes that is under way stops at this,
            with q.lock:                                # or was faster
                if not q.told:
                    return self._not_done(sess, powerpage.CALLED_OFF, "ok")
        if q.do != d.get("do", q.do):
            sess["power"] = None
            return self._not_done(sess, powerpage.CLOSED)
        with q.lock:
            if q.told:                                  # the same again: the same answer
                return self._send(200, q.told)
            if q.no:
                return self._not_done(sess, q.no)
            now = sh.clock()
            if sess.get("power") is not q or not q.left(now):
                return self._not_done(sess, powerpage.CLOSED)
            q.fast = q.soon(now)
            if q.fast:
                return self._redirect(303, where=powerpage.QUESTION)
            return self._yes(sess, q)

    # ---- Backup and restore (backuppage.py) ------------------------------------------------------------

    def _upload(self, n):
        """POST /restore: a file with settings. The one form that is not read as all others are; who sends it is looked at before what it
        is. do_POST saw to where it comes from."""
        sess = self._session()
        if sess is None or n > backuppage.MAX_UPLOAD:
            left = min(n, backuppage.THROWN_AWAY)           # a browser reads the answer once it has sent all of it
            while left > 0:
                got = len(self.rfile.read(min(left, 65536)))
                left = left - got if got else 0
            return self._send(403, page(TITLE, SIGNED_OUT, nav=SETUP)) if sess is None else self._not_done(sess, backuppage.TOO_LARGE)
        got = backuppage.parts(self.headers.get("Content-Type") or "", self.rfile.read(n))
        if got is None:
            return self._send(400, page(TITLE, backuppage.NO_FORM, nav=SETUP))
        token, name, data = got
        if not secrets.compare_digest(token.encode(), sess["csrf"].encode()):
            return self._send(403, page("SmartSPOT setup", OLD_PAGE % SETUP, nav=SETUP))
        if not data:
            return self._not_done(sess, backuppage.NO_FILE)
        return self._ask_restore(sess, {"file": base64.b64encode(data).decode("ascii")}, name)

    def _ask_restore(self, sess, req, name):
        """The controller says what those settings would change here, or why they are none; then there is the question."""
        srv = self.server
        ans = ask(srv.env, dict(req, op="backup-look"), 60)
        if ans is None or not ans.get("ok"):
            return self._not_done(sess, clean(ans.get("error", "That did not work."), 400) if ans else backuppage.NO_ANSWER)
        if not ans["news"]:
            return self._not_done(sess, backuppage.SAME, "ok")
        sess["restore"] = backuppage.Question(req, ans, name, srv.shared.clock())
        return self._redirect(303, where=backuppage.PAGE)

    def _restore(self, sess, f):
        """The other forms: the download, the settings from before, and the yes or the no. do_POST saw to the session and the token."""
        srv, sh, d = self.server, self.server.shared, backuppage.form(self.path, f)
        if d is None:
            return self._send(400, page(TITLE, backuppage.NO_FORM, nav=SETUP))
        if self.path == "/backup":
            ans = ask(srv.env, {"op": "backup-file"}, 60)
            if ans is None or not ans.get("ok"):
                return self._not_done(sess, clean(ans.get("error", "That did not work."), 400) if ans else backuppage.NO_ANSWER)
            return self._send(200, base64.b64decode(ans["file"]), "application/octet-stream",
                              extra=(("Content-Disposition", 'attachment; filename="%s"' % re.sub(r"[^a-z0-9.-]", "", ans["name"])),))
        if self.path == "/restore-before":
            return self._ask_restore(sess, {"before": True}, None)
        q = sess.get("restore")
        if q is None or not secrets.compare_digest(q.id, d["ticket"]):      # (one that was asked since stays open)
            return self._not_done(sess, backuppage.CLOSED)
        with q.lock:
            if q.told:                                  # the same again, or a no that came behind the yes: what became of it
                return self._send(200, q.told)
            if q.no:
                return self._not_done(sess, q.no)
            if self.path == "/restore-cancel":
                sess["restore"] = None
                return self._not_done(sess, backuppage.CALLED_OFF, "ok")
            now, req = sh.clock(), q.req
            if req is None or not q.left(now):
                sess["restore"] = None
                return self._not_done(sess, backuppage.CLOSED)
            q.fast = q.soon(now)
            if q.fast:
                return self._redirect(303, where=backuppage.PAGE)
            ans = ask(srv.env, dict(req, op="backup-restore", made=q.ans["made"]), backuppage.PATIENCE)
            q.req = None
            if ans is None or not ans.get("ok"):
                q.no = clean(ans.get("error", "That did not work."), 400) if ans else backuppage.NO_WORD
                return self._not_done(sess, q.no)
            news, name = ans["news"], ans.get("name")
            if news.get("setup_code"):
                sh.drop_all(keep=sess)
            q.told = page(TITLE, backuppage.done(news, bool(name)) + (renamed(
                dict(name, addresses=ans.get("addresses")), srv.front,
                "the setup code of the restored settings" if news.get("setup_code") else "the same setup code") if name else ""), nav=SETUP)
            return self._send(200, q.told)

    # ---- Shut down… before signing in (powerpage.py) ---------------------------------------------------

    def _off_grant(self):
        """The grant for Shut down… of who asks, by its cookie and their address; None when there is none. It is no session."""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == powerpage.OFF_COOKIE:
                return self.server.shared.off_get(v, self.client_address[0])
        return None

    def _off_to(self, where=powerpage.OFF, extra=()):
        return self._send(303, b"", extra=(("Location", where),) + tuple(extra))

    def _off_page(self):
        """GET /setup/off: the setup code is asked for (a card as the image made it: a button, no code); with a grant, the question.
        To look at it does nothing but show it."""
        srv, sh, who = self.server, self.server.shared, self.client_address[0]
        if srv.front:
            return self._send(404, b"")
        nav, g, now = SETUP if srv.kind == "lan" else "", self._off_grant(), sh.clock()
        if g is not None:
            q = g["q"]
            left = q.left(now)
            if left:
                q.shown = now
                return self._send(200, page(TITLE, powerpage.question(q, g["csrf"], early=True), nav=nav, refresh=int(left) + 1))
            with q.lock:                                # a yes that came in time may still be under way: nobody stops it by looking
                if not q.over():
                    sh.put_flash(who, ("ok", powerpage.RAN_OUT))
                sh.off_drop(g)
        back = SETUP if srv.kind == "lan" else "/"
        if self._first():
            return self._send(200, page(TITLE, powerpage.off_first(sh.token, sh.take_flash(who), back), nav=nav))
        return self._send(200, page(TITLE, powerpage.off_code(sh.token, sh.take_flash(who), back), nav=nav))

    def _off(self, path, f):
        """POST /off (the setup code), /off-first (no code, on a card as the image made it: the controller decides), /off-confirm and
        /off-cancel. do_POST saw to this unit's name and to where the form comes from."""
        srv, sh, who = self.server, self.server.shared, self.client_address[0]
        if srv.front:
            return self._send(404, b"")
        nav, d = SETUP if srv.kind == "lan" else "", powerpage.off_form(path, f)
        if d is None:
            return self._send(400, page(TITLE, powerpage.NO_OFF_FORM, nav=nav))
        if path == "/off":
            if not secrets.compare_digest(d["token"].encode(), sh.token.encode()):
                return self._send(403, page(TITLE, powerpage.OLD_OFF, nav=nav))
            if not sh.may_try(who):
                sh.put_flash(who, ("err", "Too many tries from this address: wait a minute."))
                return self._off_to()
            ans = ask(srv.env, {"op": "off-grant", "code": d["code"]}, 10)
            if ans is None:
                sh.put_flash(who, ("err", "The unit did not answer. Try again in a moment."))
            elif not ans.get("ok") or not isinstance(ans.get("grant"), str):
                sh.put_flash(who, ("err", clean(ans.get("error", "That did not work."), 300)))
            else:
                g = sh.off_new(who, ans["grant"])
                return self._off_to(extra=(("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (powerpage.OFF_COOKIE, g["id"])),))
            return self._off_to()
        if path == "/off-first":
            if not secrets.compare_digest(d["token"].encode(), sh.token.encode()):
                return self._send(403, page(TITLE, powerpage.OLD_OFF, nav=nav))
            if powerpage.relayed(self.headers):
                sh.put_flash(who, ("err", powerpage.NOT_FIRST))
                return self._off_to()
            ans = ask(srv.env, {"op": "first-off"}, 10)
            if ans is None:
                sh.put_flash(who, ("err", "The unit did not answer. Try again in a moment."))
            elif not ans.get("ok") or not isinstance(ans.get("grant"), str):
                sh.put_flash(who, ("err", clean(ans.get("error", "That did not work."), 300)))
            else:
                g = sh.off_new(who, ans["grant"], first=True)
                return self._off_to(extra=(("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (powerpage.OFF_COOKIE, g["id"])),))
            return self._off_to()
        g = self._off_grant()
        if g is None or not secrets.compare_digest(d["token"].encode(), g["csrf"].encode()):
            return self._send(403, page(TITLE, powerpage.OLD_OFF, nav=nav))
        q = g["q"]
        if not secrets.compare_digest(q.id, d["ticket"]):
            sh.put_flash(who, ("err", powerpage.CLOSED))
            return self._off_to()
        if path == "/off-cancel" and not q.over():
            sh.off_drop(g)                              # a yes that is under way stops at this,
            with q.lock:                                # or was faster
                if not q.told:
                    sh.put_flash(who, ("ok", powerpage.CALLED_OFF))
                    return self._off_to(SETUP if srv.kind == "lan" else "/")
        with q.lock:
            if q.told:                                  # the same again: the same answer, and nothing more is done
                return self._send(200, q.told)
            if q.no:
                sh.put_flash(who, ("err", q.no))
                return self._off_to()
            now = sh.clock()
            if sh.off_get(g["id"], who) is not g or not q.left(now):
                sh.off_drop(g)
                sh.put_flash(who, ("err", powerpage.CLOSED))
                return self._off_to()
            q.fast = q.soon(now)
            if q.fast:
                return self._off_to()
            return self._off_yes(g)

    def _off_yes(self, g):
        """As _yes: the controller is asked with the grant, which closes the channel; then the browser is told; and only then it happens."""
        sh, q, sent = self.server.shared, g["q"], []
        body = page(TITLE, powerpage.off_done(self.server.kind != "lan", g["first"]), nav=SETUP if self.server.kind == "lan" else "")

        def tell():
            if sh.off_get(g["id"], g["who"]) is not g or powerpage.hung_up(self.connection):
                return False
            sent.append(1)
            self._send(200, body)
            q.told = body
            powerpage.arrive(self.connection, self.server.front)
            return True

        grant, g["grant"] = g["grant"], ""             # it counts once, whatever the controller says
        req = {"op": "power", "do": "shutdown", "id": q.id, "grant": grant}
        if g["first"]:                                  # given without a code: for that and nothing else (factory.py)
            req["first"] = True
        ans = ask(self.server.env, req, powerpage.PATIENCE, tell)
        if sent:
            return None
        if ans is None or not ans.get("ok"):
            q.no = clean(ans.get("error", "That did not work."), 300) if ans else powerpage.NO_ANSWER
            sh.put_flash(g["who"], ("err", q.no))
        return self._off_to()                           # called off meanwhile, or nobody is there to read this

    def _tailscale(self, sess, f):
        """Join, Cancel, Disconnect (tailpage.py). do_POST saw to the session and the token, and to where the form comes from."""
        srv, sh, d = self.server, self.server.shared, tailpage.form(self.path, f)
        if d is None:
            return self._send(400, page(TITLE, tailpage.NO_FORM, nav=SETUP))
        if self.path in ("/tailscale-join", "/tailscale-cancel"):
            join = self.path == "/tailscale-join"
            ans = ask(srv.env, {"op": "tailscale-join", "ssh": "ssh" in d, "hostname": d["hostname"].strip()} if join else {"op": "tailscale-cancel"}, 30)
            if ans is None or not ans.get("ok"):
                return self._not_done(sess, clean(ans.get("error", "That did not work."), 300) if ans else tailpage.NO_ANSWER)
            if not join:
                sess["said"] = ("ok", "Called off: nothing is joined, and Tailscale is put back as it was." if ans.get("called_off") else
                                "There was no join under way to call off.")
            return self._redirect(303, where=tailpage.PAGE)
        if self.path == "/tailscale-boot":
            ans = ask(srv.env, {"op": "tailscale-boot"}, 60)
            sess["said"] = (("ok", tailpage.STAYS) if ans and ans.get("ok") else
                            ("err", clean(ans.get("error", "That did not work."), 400) if ans else tailpage.NO_ANSWER))
            return self._redirect(303, where=tailpage.PAGE)
        if self.path == "/tailscale-https":
            if d["do"] == "off" and srv.front and "sure" not in d:
                sess["said"] = ("err", tailpage.SURE)
                return self._redirect(303, where=tailpage.PAGE)
            ans = ask(srv.env, {"op": "tailscale-https", "on": d["do"] == "on", "name": d["name"]}, 60)
            if ans is None or not ans.get("ok"):
                text = clean(ans.get("error", "That did not work."), 400) if ans else tailpage.NO_ANSWER
                sess["said"] = ("err", text[:1].upper() + text[1:])
            elif d["do"] == "off" and srv.front:        # no page to go on to: it would not be there any more
                after = ans.get("after") if isinstance(ans.get("after"), int) and not isinstance(ans.get("after"), bool) else 3
                return self._send(200, page(TITLE, tailpage.https_off(after, sh.name()), nav=SETUP))
            return self._redirect(303, where=tailpage.PAGE)
        if self.path == "/tailscale-leave":
            sess["tsleave"] = tailpage.Question(sh.clock())
            return self._redirect(303, where=tailpage.PAGE)
        q = sess.get("tsleave")
        if q is None or not secrets.compare_digest(q.id, d["ticket"]):      # (one that was asked since stays open)
            return self._not_done(sess, tailpage.CLOSED)
        with q.lock:
            if q.told:                                  # the same again: the same answer, and nothing more is done
                return self._send(200, q.told) if self.path == "/tailscale-leave-confirm" else self._not_done(sess, tailpage.CLOSED)
            if self.path == "/tailscale-leave-cancel":
                sess["tsleave"] = None
                return self._not_done(sess, tailpage.CALLED_OFF, "ok")
            now = sh.clock()
            if not q.left(now):
                sess["tsleave"] = None
                return self._not_done(sess, tailpage.CLOSED)
            q.fast = q.soon(now)
            if q.fast:
                return self._redirect(303, where=tailpage.PAGE)
            ans = ask(srv.env, {"op": "tailscale-leave", "how": d["how"]}, 30)
            if ans is None or not ans.get("ok"):
                sess["tsleave"] = None
                return self._not_done(sess, clean(ans.get("error", "That did not work."), 300) if ans else tailpage.NO_ANSWER)
            after = ans.get("after") if isinstance(ans.get("after"), int) and not isinstance(ans.get("after"), bool) else 3
            q.told = page(TITLE, tailpage.done(d["how"], after, bool(srv.front), sh.name()), nav=SETUP)
            return self._send(200, q.told)

    def _not_done(self, sess, text, how="err"):
        """Back to the System page, which says so to them alone: behind a frontend everybody comes from one address (put_flash)."""
        sess["said"] = (how, text)
        return self._redirect(303)

    def _yes(self, sess, q):
        """The controller is asked, which closes the channel; then the browser is told; and only then it happens (power.py)."""
        sh, body, sent = self.server.shared, page(TITLE, powerpage.done(q.do), nav=SETUP), []

        def tell():
            if not sh.alive(sess) or sess.get("power") is not q or powerpage.hung_up(self.connection):
                return False
            sent.append(1)
            self._send(200, body)                       # (when this fails nobody was told: the next click may still be a yes)
            q.told = body
            powerpage.arrive(self.connection, self.server.front)
            return True

        ans = ask(self.server.env, {"op": "power", "do": q.do, "id": q.id}, powerpage.PATIENCE, tell)
        if sent:
            return None
        if ans is None or not ans.get("ok"):
            q.no = clean(ans.get("error", "That did not work."), 300) if ans else powerpage.NO_ANSWER
            return self._not_done(sess, q.no)
        if not sh.alive(sess):
            return self._send(403, page(TITLE, powerpage.SIGNED_OUT, nav=SETUP))
        return self._redirect(303)                      # called off meanwhile, or nobody is there to read this

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json")

    def _links(self, op, data):
        """A change of the links, from the dashboard's Links tab of somebody who is signed in (do_POST saw to
        that, and to the token). One thing can be asked and no other (the aliases a link had are retired:
        retire.py); what it holds is checked by links.py, where the controller runs it."""
        try:
            d = json.loads(data)
        except ValueError:
            d = None
        if op == "set" and isinstance(d, dict) and sorted(d) == ["sets"]:
            req = {"op": "links-set", "sets": d["sets"]}
        elif op == "lookup" and isinstance(d, dict) and isinstance(d.get("on"), bool) and sorted(d) == (["agree", "on"] if d["on"] else ["on"]) \
                and d.get("agree", True) is True:
            return self._lookup_set(d)
        else:
            return self._json(400, {"ok": False, "error": "Bad request"})
        ans = ask(self.server.env, req, 30)
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(400, {"ok": False, "error": clean(ans.get("error", "That did not work."), 300)})
        return self._json(200, {k: ans[k] for k in ("ok", "saved", "count", "apply") if k in ans})

    def _lookup_set(self, d):
        """OpenStreetMap's public service as this unit's address lookup, switched on or off on the Links tab by who is signed in;
        on only with their yes to what the page said about it (d["agree"]). The controller keeps it, and lan.conf says it to the
        listeners, which take it over before this answers, so that the next Look up goes where the page says. Nothing is
        looked up by it, and it changes nothing that setup.conf says."""
        ans = ask(self.server.env, dict(d, op="lookup-set"), 15)
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(400, {"ok": False, "error": clean(ans.get("error", "That did not work."), 300)})
        sh = self.server.shared
        sh.geo_read()                       # the controller has written lan.conf before it answered
        return self._json(200, {"ok": True, "changed": ans.get("changed") is True, "lookup": lookup.shown(sh.geocoder) if sh.geocoder else None,
                                "lookup_by": sh.geocoder_by, "apply": ans.get("apply")})

    def _buttons(self, op, data):
        """The Buttons tab, as _links() for the Links tab: make or change one, remove one; checked by buttons.py. To press
        one is not asked here: that goes to the hotspot program on the WebSocket, as every selection does."""
        try:
            d = json.loads(data)
        except ValueError:
            d = None
        if op == "put" and isinstance(d, dict):
            req = {"op": "buttons-put", "button": d}
        elif op == "remove" and isinstance(d, dict) and sorted(d) == ["id"]:
            req = {"op": "buttons-remove", "id": d["id"]}
        else:
            return self._json(400, {"ok": False, "error": "Bad request"})
        ans = ask(self.server.env, req, 15)
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(400, {"ok": False, "error": clean(ans.get("error", "That did not work."), 400)})
        return self._json(200, {k: ans[k] for k in ("ok", "saved", "id") if k in ans})

    def _update(self, op, of):
        """The Update tab, as _buttons() for the Buttons tab: one step of the software update or of the system update begins. of: the version, or the
        list of packages, that the page showed to who pressed the button. How it goes is asked for with a GET."""
        if op not in update.JOBS or len(of) > 40:
            return self._json(400, {"ok": False, "error": "Bad request"})
        ans = ask(self.server.env, {"op": "update-do", "do": op, "of": of}, 40)
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(400, {"ok": False, "error": clean(ans.get("error", "That did not work."), 300)})
        return self._json(200, {"ok": True})

    def _lookup(self, text, to):
        """The places for an address, for the Links tab of somebody who is signed in (do_POST saw to that, and to the
        token). Which service is asked is this unit's setting: of the request only the text to look for is used. to: the
        service that the page has named to who typed it. When the owner has chosen another one since, the text does not go
        there before the page has said so, and nothing goes to a public one that the page did not name."""
        sh = self.server.shared
        where = sh.geocoder
        if where is None:
            return self._json(404, {"ok": False, "error": "no address lookup is set up on this unit; the position can be typed in by hand"})
        if to != lookup.shown(where) and (to or where.public):
            return self._json(409, {"ok": False, "lookup": lookup.shown(where),
                                    "error": "this unit asks another address service now than the one this page named. It is named here now: "
                                             "press Look up again if the text may go there"})
        try:
            places, credit = sh.desk.ask(where, text)
        except lookup.Failed as e:
            return self._json(e.code, {"ok": False, "error": str(e)})
        return self._json(200, {"ok": True, "results": places, "credit": credit})

    def _radio(self, sess, op, data):
        """The Radio tab, as _links() for the Links tab: these requests and no other, checked by radio.py."""
        try:
            d = json.loads(data)
        except ValueError:
            d = None
        keys = {"channel": ["rx", "tone", "tx", "wide"], "level": ["value", "which"], "squelch": ["level", "was"], "smeter": ["profile"],
                "test-start": ["mode", "ready"], "test-keep": ["id"], "test-stop": [],
                "cal-start": [], "cal-keep": ["id"], "cal-stop": ["id"], "listen": [], "remote": [], "parrot": ["on"], "defaults": ["profile", "was"],
                "ctcss": ["announce", "announce_follow", "announce_tone", "entries", "map"]}.get(op)
        if op == "ctcss" and isinstance(d, dict):
            d.setdefault("announce_follow", False)                         # a page opened before this option
        if op == "channel" and isinstance(d, dict) and "band" in d:         # not from a page that was open before there was one
            keys = ["band"] + keys
        if keys is None or not isinstance(d, dict) or sorted(d) != keys or op == "parrot" and not isinstance(d["on"], bool):
            return self._json(400, {"ok": False, "error": "Bad request"})
        if op == "parrot" and d["on"] and self.server.front:      # the listener it came in on: no header counts for that
            return self._json(403, {"ok": False, "error": PARROT_HERE})
        if op.startswith(("test-", "cal-")):
            d = dict(d, do=op.split("-")[1])
        if op in ("test-start", "test-keep"):     # by the socket it came in on (Front), never by what was sent (radio.py)
            d["where"] = "front" if self.server.front else "lan"
        if op in ("cal-keep", "cal-stop") and (not sess.get("cal") or d["id"] != sess["cal"]):      # only the session that started it
            return self._json(400, {"ok": False, "error": "There is no such calibration (any more)"})
        if op == "test-start":
            d["by"] = time.monotonic() + radio.START_WITHIN
            sess["testing"] = True
        if op == "test-stop":
            sess["stops"] = sess.get("stops", 0) + 1
        stops = sess.get("stops", 0)
        if op == "defaults" and not self.server.shared.begin("defaults"):     # one at a time on this unit, from every page
            return self._json(409, {"ok": False, "error": RESTORING})
        try:
            ans = ask(self.server.env, dict(d, op="radio-" + op.split("-")[0]), 60 if op in ("channel", "squelch") else 15)
        finally:
            if op == "defaults":
                self.server.shared.end("defaults")
        if op == "test-start" and (sess.get("stops", 0) != stops or not self.server.shared.alive(sess)):      # stopped, or signed out, while it was asked
            ask(self.server.env, {"op": "radio-test", "do": "stop"}, 10)
        if op == "cal-start" and ans and ans.get("ok"):
            sess["cal"] = ans["id"]
            if not self.server.shared.alive(sess):
                ask(self.server.env, {"op": "radio-cal", "do": "stop", "id": ans["id"]}, 10)
        if op in ("listen", "remote") and not self.server.shared.alive(sess):      # the ticket is given to nobody and runs out by itself
            return self._json(400, {"ok": False, "error": "You are signed out"})
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(400, {"ok": False, "error": clean(ans.get("error", "That did not work."), 300)})
        return self._json(200, {k: ans[k] for k in ("ok", "changed", "armed", "value", "profile", "squelch", "read_back", "output_followed", "retuned", "id", "mode", "left_ms", "ended",
                                              "phase", "measure_ms", "voice_ms", "need_ms", "downs", "why", "stuck", "from", "to", "unit", "from_db", "to_db", "loud_db",
                                              "input", "output") if k in ans})

    def _signed(self, sid):
        """The header that makes a browser somebody who has signed in."""
        return ("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Strict%s" % (COOKIE, sid, "; Secure" if self.server.front else ""))

    def _app_signin(self, code):
        """POST /app/signin: the setup code, as _login() has it, and the same session. The answer is for a page that stays where
        it is, or for a program (docs/API.md): {"ok": true, "token": what each change is sent with}, or why not."""
        srv, sh, who = self.server, self.server.shared, self.client_address[0]
        if not sh.may_try(who):
            return self._json(429, {"ok": False, "error": TOO_MANY})
        ans = ask(srv.env, {"op": "claim-check", "code": code[:128]}, 10)
        if ans is None:
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        if not ans.get("ok"):
            return self._json(403, {"ok": False, "error": clean(ans.get("error", "That did not work."), 300)})
        sid = sh.sign_in(who)
        sess = sh.session(sid, who)
        if sess is None:                        # the setup code was changed at this very moment
            return self._json(503, {"ok": False, "error": "The unit did not answer. Try again in a moment."})
        return self._send(200, json.dumps({"ok": True, "token": sess["csrf"]}, separators=(",", ":")).encode("utf-8"), "application/json",
                          extra=(self._signed(sid),))

    def _login(self, code, where):
        srv, sh, who = self.server, self.server.shared, self.client_address[0]
        back = DASH + "signin" if where == DASH else SETUP      # where the code is asked again when it was not right
        if not sh.may_try(who):
            sh.put_flash(who, ("err", TOO_MANY))
            return self._redirect(303, where=back)
        ans = ask(srv.env, {"op": "claim-check", "code": code[:128]}, 10)
        if ans is None:
            sh.put_flash(who, ("err", "The unit did not answer. Try again in a moment."))
        elif not ans.get("ok"):
            sh.put_flash(who, ("err", clean(ans.get("error", "That did not work."), 300)))
        else:
            return self._redirect(303, where=where, extra=(self._signed(sh.sign_in(who)),))
        self._redirect(303, where=back)


class Shared:
    """What the sockets of one service have in common: who is signed in, what is to be said once."""

    def __init__(self, env, clock=time.monotonic):
        self.env, self.clock = env, clock
        self.token = secrets.token_urlsafe(18)      # in the forms of who is not signed in
        self.flash = {}
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(12)
        self.sessions = {}                          # id -> {who, csrf, since, seen}
        self.tries = {}                             # address -> [tries left, when]
        self.hosts = frozenset()                    # the names and addresses this unit answers to
        self.hostname = ""
        self.tunnels = {}                           # session id -> dashboard WebSockets passed on for it
        self.feed = dash.Feed(self.look)            # the Monitor's read model, for who is not signed in
        self.geocoder = None                        # the address service the owner chose (lookup.Provider), from lan.conf; None: no lookup
        self.geocoder_by = ""                       # who chose it, or chose none: "conf" (setup.conf), "page" (the Links tab), "" nobody
        self.desk = lookup.Desk(lambda: self.clock())
        self.seen, self.seen_at = (None, "busy"), None      # the dashboard: (control port or None, why not), and when looked
        self.offs = {}                              # Shut down… before signing in: cookie -> {id, who, csrf, grant, first, q, since}
        self.geo_lock = threading.Lock()
        self.under_way = set()                      # what is done for one page at a time on this unit (begin, end)

    def begin(self, what):
        """False when it is under way already, for this page or another one; else it is now, until end()."""
        with self.lock:
            if what in self.under_way:
                return False
            self.under_way.add(what)
            return True

    def end(self, what):
        with self.lock:
            self.under_way.discard(what)

    def geo_read(self):
        """The address service lan.conf names, and who chose it, taken over: at every look of the listeners, and at once when it
        was switched on the Links tab. Read and taken over in one go, so that the newest file is what counts."""
        geocoder, by = None, ""
        with self.geo_lock:
            for line in read_text(self.env.run_dir + "/lan.conf", 16384).splitlines():
                key, _, val = line.partition("=")
                if key == "geocoder":
                    try:
                        geocoder = lookup.provider(val)
                    except ValueError:
                        continue
                elif key == "geocoder_by" and val in ("conf", "page"):
                    by = val
            if geocoder != self.geocoder:
                self.geocoder = geocoder
                self.desk.forget()
            self.geocoder_by = by if by == "conf" or geocoder is not None else ""

    def look(self):
        """(the hotspot program's control port, "") when the dashboard can be shown right now, else
        (None, why not). One look counts for READY_AGE seconds, whoever asks."""
        now = time.monotonic()
        with self.lock:
            if self.seen_at is not None and 0 <= now - self.seen_at < READY_AGE:
                return self.seen
        ans = ask(self.env, {"op": "status"}, 10)
        seen = dash.state(ans.get("status") if ans and ans.get("ok") else None)
        with self.lock:
            self.seen, self.seen_at = seen, now
        return seen

    def tunnel(self, sess, n):
        """One more (n=+1; False when there are too many) or one fewer (n=-1) WebSocket for this session."""
        with self.lock:
            have = self.tunnels.get(sess["id"], 0)
            if n > 0 and (sum(self.tunnels.values()) >= MAX_TUNNELS[0] or have >= MAX_TUNNELS[1]):
                return False
            if have + n > 0:
                self.tunnels[sess["id"]] = have + n
            else:
                self.tunnels.pop(sess["id"], None)
            return True

    def alive(self, sess):
        """Does this session still count? An open dashboard keeps it from running out for being
        quiet; signing out, a new setup code and SESSION_MAX end it all the same."""
        now = self.clock()
        with self.lock:
            self._sweep(now)
            if self.sessions.get(sess["id"]) is not sess:
                return False
            sess["seen"] = now
            return True

    def is_mine(self, name):
        """Is this one of the unit's names or addresses? Its host name with a number behind it is
        too: what mDNS calls a unit whose name another machine on the network already has."""
        if not name:
            return False
        if name in self.hosts:
            return True
        return bool(self.hostname) and re.fullmatch(re.escape(self.hostname) + r"-[0-9]{1,3}(\.local)?", name) is not None

    def name(self):
        return self.hostname or (read_text(self.env.p("/etc/hostname"), 256).strip().lower() or "smartspot")

    def put_flash(self, who, flash):
        with self.lock:
            if len(self.flash) > 64:
                self.flash.clear()
            self.flash[who] = flash

    def take_flash(self, who):
        with self.lock:
            return self.flash.pop(who, None)

    def may_try(self, who):
        """One more setup code from this address? A handful at once, then one every TRIES[1] seconds."""
        now = self.clock()
        with self.lock:
            if len(self.tries) > 256:
                self.tries.clear()
            left, at = self.tries.get(who, (float(TRIES[0]), now))
            left = min(float(TRIES[0]), left + max(0.0, now - at) / TRIES[1])
            if left < 1:
                self.tries[who] = [left, now]
                return False
            self.tries[who] = [left - 1, now]
            return True

    def sign_in(self, who):
        now = self.clock()
        sid = secrets.token_urlsafe(24)
        with self.lock:
            self._sweep(now)
            while len(self.sessions) >= MAX_SESSIONS:       # the one that was quiet longest makes room
                del self.sessions[min(self.sessions, key=lambda k: self.sessions[k]["seen"])]
            self.sessions[sid] = {"id": sid, "who": who, "csrf": secrets.token_urlsafe(18), "since": now, "seen": now}
        return sid

    def _sweep(self, now):
        for sid in [k for k, v in self.sessions.items()
                    if now - v["seen"] > SESSION_IDLE or now - v["since"] > SESSION_MAX]:
            del self.sessions[sid]
        for sess in self.sessions.values():
            q = sess.get("restore")
            if q is not None and not q.left(now):       # a file with settings is kept no longer than its question is open
                q.req = None

    def session(self, sid, who):
        now = self.clock()
        with self.lock:
            self._sweep(now)
            for k, v in self.sessions.items():
                if secrets.compare_digest(k.encode(), sid.encode("utf-8", "replace")) and v["who"] == who:
                    v["seen"] = now
                    return v
        return None

    def drop(self, sess):
        with self.lock:
            if sess:
                self.sessions.pop(sess["id"], None)

    def drop_all(self, keep=None):
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if keep is not None and k == keep["id"]}

    # Shut down… before signing in: a grant of the controller's for one Shut down, with its question. No session: it opens nothing else.

    def _off_sweep(self, now):
        for k in [k for k, v in self.offs.items() if not 0 <= now - v["since"] <= powerpage.OFF_KEEP]:
            del self.offs[k]

    def off_new(self, who, grant, first=False):
        """first: the grant was given without a code, on a card as the image made it (factory.py)."""
        now = self.clock()
        with self.lock:
            self._off_sweep(now)
            for k in [k for k, v in self.offs.items() if v["who"] == who]:     # one for each address: the last one
                del self.offs[k]
            while len(self.offs) >= powerpage.OFF_MAX:
                del self.offs[min(self.offs, key=lambda k: self.offs[k]["since"])]
            g = {"id": secrets.token_urlsafe(24), "who": who, "csrf": secrets.token_urlsafe(18), "grant": grant, "first": first is True,
                 "q": powerpage.Question("shutdown", now), "since": now}
            self.offs[g["id"]] = g
        return g

    def off_get(self, oid, who):
        now = self.clock()
        with self.lock:
            self._off_sweep(now)
            for k, v in self.offs.items():
                if secrets.compare_digest(k.encode(), oid.encode("utf-8", "replace")) and v["who"] == who:
                    return v
        return None

    def off_drop(self, g):
        with self.lock:
            self.offs.pop(g["id"], None)


class Portal(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16
    kind = "ap"
    front = ""                  # the name of the owner's HTTPS frontend this socket is for (Front)
    closing = False

    def __init__(self, env, address, iface, port=80, shared=None):
        self.env, self.address, self.iface = env, address, iface
        self.shared = shared or Shared(env)
        self.token = self.shared.token
        self.lock = self.shared.lock
        self.slots = self.shared.slots
        self.detached = set()
        super().__init__(self._where(address, port), Handler)

    def _where(self, address, port):
        return (address, port)

    def server_bind(self):
        if self.iface:
            # Only what comes in on this interface ever reaches this socket.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.iface.encode() + b"\0")
        socketserver.TCPServer.server_bind(self)        # not HTTPServer's: that one asks the DNS for a name
        self.server_name, self.server_port = self.address, self.server_address[1]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):      # too many at once: this one waits for nobody
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.lock:
                held = request not in self.detached
                self.detached.discard(request)
            if held:
                self.slots.release()

    def detach(self, request):
        """This request has become a long connection (the dashboard's WebSocket): it gives its place
        among the requests at once back now, and counts among the WebSockets instead."""
        with self.lock:
            self.detached.add(request)
        self.slots.release()

    def handle_error(self, request, client_address):   # a client that went away is not news
        pass

    def put_flash(self, who, flash):
        self.shared.put_flash(who, flash)

    def take_flash(self, who):
        return self.shared.take_flash(who)


class Listener(Portal):
    """One address of the unit on its normal network: tied to its interface, and
    answering only who is on the same local network as that address."""
    kind = "lan"

    def __init__(self, shared, iface, address, port=80, loopback=False):
        self.net = ipaddress.ip_interface(address)
        self.loopback = loopback        # the tests: the container's loopback stands for the interface
        if self.net.version == 6:
            self.address_family = socket.AF_INET6
        super().__init__(shared.env, str(self.net.ip), "" if loopback else iface, port, shared)
        self.iface = iface

    def _where(self, address, port):
        if self.loopback:
            return ("::1" if self.net.version == 6 else "127.0.0.1", port)
        if self.net.version == 6:
            return (address, port, 0, socket.if_nametoindex(self.iface) if self.net.ip.is_link_local else 0)
        return (address, port)

    def server_bind(self):
        if self.net.version == 6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()

    def verify_request(self, request, client_address):
        try:
            peer = ipaddress.ip_address(client_address[0].split("%")[0])
        except ValueError:
            return False
        if self.loopback:
            return peer.is_loopback
        # Not from this local network (it came through a router, a forwarded port): no answer. Nor
        # the unit itself: a program on it that passes connections on (a proxy, a VPN's "serve")
        # would put these pages where they are not meant to be.
        return peer.version == self.net.version and peer in self.net.network and peer != self.net.ip


class Front(Listener):
    """The unit's own loopback address, for an HTTPS frontend on the unit (Tailscale Serve): private
    HTTPS (tailhttps.py), or one the owner has set up by hand and named in setup.conf. Only
    programs on the unit reach it; it answers to that frontend's one name, takes forms and WebSockets
    that say they come from https://<that name>, and asks for the setup code like every other way in.
    Nothing a frontend adds to a request (who it says is asking, from where) is believed or used, but
    for one thing: what Tailscale says came through a Funnel, from the internet, is not answered."""

    def __init__(self, shared, port, host):
        super().__init__(shared, "lo", "127.0.0.1/8", port, loopback=True)
        self.front = host


class Lan:
    """The pages on the normal network: a Listener for every address in lan.conf,
    looked at again every POLL seconds."""

    def __init__(self, env, port=80, loopback=False, log=None):
        self.env, self.port, self.loopback = env, port, loopback
        self.shared = Shared(env)
        self.listeners = {}             # (interface, address) -> Listener
        self.front = None               # ((port, name), Front) when the owner has an HTTPS frontend
        self.failed = set()
        self.log = log or (lambda text: (sys.stderr.write(text + "\n"), sys.stderr.flush()))

    def wanted(self):
        """(host name, {(interface, address/prefix)}, (port, name) of an HTTPS frontend or None) from lan.conf; the address service
        is Shared.geo_read()'s."""
        name, want, front = "", set(), None
        for line in read_text(self.env.run_dir + "/lan.conf", 16384).splitlines():
            key, _, val = line.partition("=")
            if key == "hostname" and re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", val.strip()):
                name = val.strip()
            elif key == "listen":
                f = val.split()
                if len(f) == 2 and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", f[0]):
                    try:
                        ipaddress.ip_interface(f[1])
                    except ValueError:
                        continue
                    want.add((f[0], f[1]))
            elif key == "front":
                f = val.split()
                if (len(f) == 2 and re.fullmatch(r"[0-9]{4,5}", f[0]) and 1024 <= int(f[0]) <= 65535
                        and re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", f[1]) and "." in f[1]):
                    front = (int(f[0]), f[1])
        return name, want, front

    def _front(self, want):
        if self.front is not None and self.front[0] != want:
            self._end(self.front[1])
            self.front = None
            self.log("no longer listening for the HTTPS frontend")
        if want is not None and self.front is None:
            try:
                srv = Front(self.shared, want[0], want[1])
            except (OSError, ValueError) as e:
                if ("front",) + want not in self.failed:
                    self.failed.add(("front",) + want)
                    self.log("cannot listen on 127.0.0.1 port %d for the HTTPS frontend: %s" % (want[0], e))
                return
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
            self.front = (want, srv)
            self.log("for the HTTPS frontend https://%s/: http://127.0.0.1:%d/ (this unit only)" % (want[1], srv.server_address[1]))

    def sync(self):
        name, want, front = self.wanted()
        self.shared.geo_read()
        self._front(front)
        for key in [k for k in self.listeners if k not in want]:
            self._close(key)
            self.log("no longer listening on %s (%s)" % (key[1].split("/")[0], key[0]))
        self.failed &= want | ({("front",) + front} if front else set())
        for key in sorted(want - set(self.listeners)):
            try:
                srv = Listener(self.shared, key[0], key[1], self.port, self.loopback)
            except (OSError, ValueError) as e:
                if key not in self.failed:      # an address that is not quite there yet: tried again at the next look
                    self.failed.add(key)
                    self.log("cannot listen on %s (%s) yet: %s" % (key[1].split("/")[0], key[0], e))
                continue
            self.failed.discard(key)
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
            self.listeners[key] = srv
            self.log("the setup pages are at http://%s/ on %s" % (
                ("[%s]" if ":" in srv.address else "%s") % srv.address, key[0]))
        hosts = set()
        if name:
            hosts |= {name, name + ".local"}
        for _iface, addr in self.listeners:
            ip = ipaddress.ip_interface(addr).ip
            hosts.add("[%s]" % ip if ip.version == 6 else str(ip))
        self.shared.hostname, self.shared.hosts = name, frozenset(hosts)

    @staticmethod
    def _end(srv):
        srv.closing = True              # a dashboard WebSocket that came in here ends with it
        srv.shutdown()
        srv.server_close()

    def _close(self, key):
        self._end(self.listeners.pop(key))

    def close(self):
        self.shared.feed.stop()
        for key in list(self.listeners):
            self._close(key)
        self._front(None)

    def serve(self, stop):
        try:
            while not stop.is_set():
                self.sync()
                stop.wait(POLL)
        finally:
            self.close()


def main_lan():
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda _n, _f: stop.set())
    signal.signal(signal.SIGINT, lambda _n, _f: stop.set())
    Lan(Env()).serve(stop)
    return 0


def main():
    if sys.argv[1:] == ["--lan"]:
        return main_lan()
    env = Env()
    conf = dict(line.split("=", 1) for line in read_text(env.run_dir + "/portal.conf", 4096).splitlines() if "=" in line)
    address, iface = conf.get("address", "").strip(), conf.get("iface", "").strip()
    if not address or not iface:
        sys.stderr.write("smartspot-portal: the setup network is not up (no portal.conf)\n")
        return 1
    srv = Portal(env, address, iface)
    sys.stderr.write("the setup pages are at http://%s/ on %s\n" % (address, iface))
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
