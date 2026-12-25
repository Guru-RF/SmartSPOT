# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; the card is patterned on TailChaser src/admin.html (d18734d), see image/PROVENANCE.md
"""Tailscale, a section of the System page: what Tailscale does on the unit, joining a tailnet with a
login link, calling that off, and disconnecting or leaving. Only who is signed in has it, on the unit's
own network or through the owner's HTTPS frontend; the setup network does not.

It says what is so, and for how long: "connected" is not said to outlast a restart when Tailscale is not
switched on for every start (there is a button for that), no contact is not shown as off, a login that
ran out is asked for by that name, and Cancel is there for as long as a join is under way and not after.

What it shows is what the controller says (tailscale.card()), and its words are ours: the name, the
addresses and the tailnet are text on the page, escaped. The login link is shown as a link only when
it is one of login.tailscale.com (tailscale.LINK) and is not followed or sent anywhere by the unit: it
is opened by who reads it, in a tab of its own, and no page redirects to it.

The forms are plain ones like all others on these pages, with the page's token, refused when they come
from somewhere else (portal.py). Each one has exactly the fields in FORMS. The page that follows a join
(PAGE) looks again every few seconds by itself; to look at it changes nothing.

Private HTTPS (tailhttps.py) has a part of its own there, once the unit is on a tailnet: what it opens and
to whom, one button to switch it on or why there is none, and one to switch it off. No file is to be edited
for it and no command typed on the unit. What is on is said only when all of it is so. Through private
HTTPS itself, switching it off wants a box ticked: who does that is out, and has to go to the unit's own
network to undo it.

Disconnect asks first, on PAGE, as Power does (powerpage.py): the yes counts once, for OPEN seconds,
not in the first SOON one after it was shown (the second click of a double one), and only from the
session that asked. The leaving itself comes a few seconds after the page that says so: through the
tailnet that page would not arrive otherwise.

There is no auth key on these pages: they travel unencrypted on the unit's own network. Over SSH,
`smartspot-helper tailscale-up` takes one on standard input (README.md).
"""
import html
import math
import re
import secrets
import threading
import time

from . import tailhttps

PAGE = "/setup/tailscale"
FORMS = {"/tailscale-join": (["hostname", "token"], ["hostname", "ssh", "token"]), "/tailscale-cancel": (["token"],),
         "/tailscale-boot": (["token"],), "/tailscale-leave": (["token"],), "/tailscale-leave-confirm": (["how", "ticket", "token"],),
         "/tailscale-leave-cancel": (["ticket", "token"],), "/tailscale-https": (["do", "name", "token"], ["do", "name", "sure", "token"])}
HOW = ("down", "logout")
NUMBER = re.compile(r"[0-9a-f]{32}")
OPEN = 60                       # s a question can be answered
SOON = 1.0                      # s after it was shown in which a click was not meant for it
FOLLOW = 3                      # s between two looks of PAGE while something is under way
SLOW = 10                       # s, while it waits for something that nobody on this page does
SOON_OUT = 14                   # days before its login runs out from which that is said loudly

WORDS = {"missing": ("", "not installed"), "off": ("", "off"), "failed": ("bad", "failed"), "no-answer": ("warn", "no answer"),
         "starting": ("warn", "starting"), "calling-off": ("warn", "being called off"), "login": ("warn", "waiting for your login"),
         "approval": ("warn", "waiting for approval"), "connected": ("ok", "connected"), "away": ("warn", "no contact now"),
         "reauth": ("warn", "needs a new login"), "stopped": ("", "disconnected"), "signed-out": ("", "not on a tailnet"),
         "leaving": ("warn", "leaving")}
UNDER_WAY = ("starting", "calling-off", "login", "leaving")
WAITING = ("away", "approval")
LAST = {"timeout": "the login link was not used within a quarter of an hour, and nothing was joined.",
        "approval": "somebody logged in, and an admin of the tailnet still had to approve this device.",
        "refused": "Tailscale did not join (the tailnet said no, or it could not be reached). Tailscale is as it was before.",
        "cancelled": "it was called off, and nothing was joined. Tailscale is as it was before.",
        "failed": "it could not be started. Tailscale is as it was before.",
        "settings": ("this unit has settings of its own that a join from this page does not carry over (made on the unit itself, besides "
                     "its name and Tailscale SSH), or they could not be read, and nothing was joined. On the unit, <code>sudo tailscale "
                     "up</code> with them brings it back: Tailscale says which they are. Tailscale is as it was before.")}

OWN = "a setting made on the unit itself besides its name and Tailscale SSH"    # which Tailscale wants told again, and a join does not
NO_FORM = "<section><p>That was not a form of these pages, and nothing was done. <a href='/setup/'>Back to the System page</a>.</p></section>"
CLOSED = "That question is not open any more, and this click did nothing. Choose again if it is still wanted."
RAN_OUT = "Nothing was done: nobody said yes within a minute."
CALLED_OFF = "Nothing was done: the unit stays on the tailnet."
NO_ANSWER = "Nothing was done: the unit did not answer. Try again in a moment."
STAYS = "Switched on: this unit connects to the tailnet by itself after every start."
SURE = ("Nothing was done: you are on this page through private HTTPS, and it would stop answering here. To switch it off from here, tick the box "
        "next to the button first.")


def esc(s):
    return html.escape(str(s), quote=True)


def refresh(ts):
    """s until PAGE looks again by itself; 0: it does not."""
    return (FOLLOW if ts.get("joining") or ts.get("state") in UNDER_WAY or (ts.get("https") or {}).get("busy") else
            SLOW if ts.get("state") in WAITING else 0)


class Question:
    """Disconnect was chosen: is it really wanted?"""

    def __init__(self, now):
        self.id, self.since = secrets.token_hex(16), now
        self.shown = None               # when it was last on a page
        self.fast = False               # there was a yes that came too soon to be one
        self.told = None                # the page the yes was answered with
        self.lock = threading.Lock()

    def left(self, now):
        return 0 if self.told else max(0, self.since + OPEN - now)

    def soon(self, now):
        return self.shown is None or now - self.shown < SOON


def form(path, f):
    """The fields of one of the forms, or None when it is not exactly one of them. f: {name: [value, ...]}"""
    if sorted(f) not in [list(x) for x in FORMS.get(path, ())] or any(len(v) != 1 for v in f.values()):
        return None
    d = {k: v[0] for k, v in f.items()}
    if ("ssh" in d and d["ssh"] != "1") or ("how" in d and d["how"] not in HOW) or ("ticket" in d and not NUMBER.fullmatch(d["ticket"])):
        return None
    if ("do" in d and d["do"] not in ("on", "off")) or ("sure" in d and d["sure"] != "1") or ("name" in d and not re.fullmatch(r"[a-z0-9.-]{0,253}", d["name"])):
        return None
    if "hostname" in d and (len(d["hostname"]) > 63 or not re.fullmatch(r"[A-Za-z0-9-]*", d["hostname"].strip())):
        return None
    return d


def _form(to, fields, button, quiet=False, style=""):
    return "<form method=post action=%s>%s<button type=submit%s%s>%s</button></form>" % (
        to, "".join("<input type=hidden name=%s value='%s'>" % (k, esc(v)) for k, v in fields),
        " class=quiet" if quiet else "", " style='%s'" % style if style else "", button)


def _link(ts):
    """The login link, as a link that opens elsewhere and tells that site nothing of this page; or why there is none."""
    url = ts.get("link") or ""
    if url and re.fullmatch(r"https://login\.tailscale\.com/a/[A-Za-z0-9]{6,64}", url):
        return ("<p><b>Open this link and log in to Tailscale</b>, on any computer or phone:</p><p><a href='%s' target=_blank "
                "rel='noopener noreferrer'>Log in to Tailscale</a></p><p class=note><code>%s</code></p>" % (esc(url), esc(url)))
    if ts.get("elsewhere"):
        return ("<p class=note>Tailscale waits for a login on a login server of its own, which this page does not link to: "
                "<code>tailscale status</code> on the unit shows where.</p>")
    return "<p class=note>Tailscale gives the link in a moment.</p>"


def _https_form(do, text, name, hid, quiet=False, sure=False):
    """One of the two buttons of private HTTPS. name: the one this page shows, which the unit compares. sure: with a box to tick."""
    return ("<form method=post action=/tailscale-https>%s<input type=hidden name=do value='%s'><input type=hidden name=name value='%s'>%s"
            "<button type=submit%s>%s</button></form>" % (
                hid, do, esc(name), "<label class=chk><input type=checkbox name=sure value=1 required><span>I am on this page through it: it stops "
                "answering here, and only on the unit's own network can it be switched on again.</span></label>" if sure else "",
                " class=quiet%s" % (" style='margin-top:.6rem'" if sure else "") if quiet else "", text))


def _https(ts, front, hid, here, follow):
    """Private HTTPS (tailhttps.py): these pages on the tailnet. What is so now, and the button for it, or why there is none."""
    h, sv, name = ts.get("https") or {}, ts.get("serve") or {}, ts.get("name") or ""
    why, busy, last = h.get("why") or "", h.get("busy") or "", h.get("last") or {}
    at, said = "<code>https://%s/</code>" % esc(name), lambda key: esc(tailhttps.SAID[key])
    written = (front or {}).get("by") == "page"             # the pages answer for a name of it
    ours = sv.get("route") == "ours"                        # Serve passes them on
    head = lambda look, word: "<p style='margin-top:1rem'><b>Private HTTPS</b> <span class='pill %s'>%s</span></p>" % (look, word)
    off = _https_form("off", "Switch private HTTPS off", name, hid, quiet=True, sure=here)
    if busy:
        follow_it = "" if follow else " <a href='%s'>Follow it here</a>." % PAGE
        if busy == "off":
            return head("warn", "being switched off") + "<p class=note>These pages stop answering there in a moment.%s</p>" % follow_it
        return head("warn", "being switched on") + (
            "<p class=note>These pages are at %s now. Its certificate is being made: the first time that can take a minute or two.%s</p>" % (at, follow_it)
            if h.get("on") else "<p class=note>These pages are made ready for %s, and then Tailscale is told. That takes a moment.%s</p>" % (at, follow_it))
    more = "<p class=note>Tailscale Serve passes something else on elsewhere, which stays as it is.</p>" if sv.get("other") and why != "taken" else ""
    if h.get("on"):
        return head("ok", "on") + (
            "<p class=note>At %s, inside the tailnet only: that is how you are on this page now.</p>" % at if here else
            "<p>Open <a href='https://%s/' target=_blank rel='noopener noreferrer'>https://%s/</a> on any device of your tailnet. Inside the tailnet "
            "only: it is not on the internet.</p>" % (esc(name), esc(name))) + (
                "<p class=note>Its certificate had not come when it was switched on: the first visit gets it, and that can take a minute.</p>"
                if last.get("result") == "on" and last.get("cert") is False else "") + more + off
    if why == "away":
        return head("warn", "no contact now") + "<p class=note>At %s again as soon as the unit has contact with its tailnet.</p>" % at + off if written else ""
    out = [head("", "off" if not written else "not reachable")]
    if why == "funnel":
        out.append("<p class='msg err'>%s They refuse whoever comes that way, and are not switched on here while it is. Whoever has set it up on the "
                   "unit can end it there.</p>" % said(why))
    elif why:
        out.append("<p class=note>Cannot be switched on %s: %s%s</p>" % (
            "yet" if why in ("certs", "name") else "now", said(why), " This page shows the button once that is done." if why in ("certs", "name") else ""))
    if h.get("renamed"):
        out.append("<p class='msg err'>This unit was <code>%s</code> on the tailnet when it was switched on, and is <code>%s</code> now. These pages do not "
                   "answer there until it is switched on again, for the new name.</p>" % (esc(h["renamed"]), esc(name)))
    elif written and not ours and not why:
        out.append("<p class='msg err'>Switched on, but Tailscale Serve does not pass these pages on: somebody has changed that on the unit.</p>")
    elif ours and not written and (front or {}).get("by") != "conf":
        out.append("<p class=note>These pages do not answer there. Tailscale Serve still has the way to them, which leads to nobody.</p>")
    if last.get("result") in tailhttps.SAID and last["result"] not in (why, "stuck"):
        out.append("<p class='msg err'>It was not switched on the last time: %s</p>" % said(last["result"]))
    if not why:
        out.append("<p class=note>Opens these pages and the dashboard to your other devices on the tailnet, wherever they are, at %s: encrypted, with a "
                   "certificate that browsers trust. The setup code is asked there as it is here; the Monitor is shown without it, as on the unit's own "
                   "network. Who gets there at all is set by your tailnet's access rules.</p><p class=note>The certificate puts this name in a public "
                   "list, as every one of its kind does. The pages are never on the internet.</p>" % at)
    out.append(more)
    if not why:
        out.append(_https_form("on", "Switch it on for the new name" if h.get("renamed") else "Switch it on again" if written else "Switch private HTTPS on",
                               name, hid))
    if written or ours:
        out.append("<div style='margin-top:.6rem'>%s</div>" % (off if written else _https_form(
            "off", "Take it off Tailscale Serve", name, hid, quiet=True, sure=here)))
    return "".join(out)


def _https_kept(front):
    """Off the tailnet for now: what private HTTPS does then."""
    if (front or {}).get("by") != "page":
        return ""
    return ("<p class=note>Private HTTPS stays switched on: these pages are at <code>https://%s/</code> again once the unit is back on its "
            "tailnet.</p>" % esc(front.get("host") or ""))


def _join(ts, hid):
    if ts.get("identity") is True:
        return ("<form method=post action=/tailscale-join>%s<input type=hidden name=hostname value=''><button type=submit>Join again</button>"
                "<p class=note>This unit has been on a tailnet: it comes back as it was, with its own name and settings. If the "
                "tailnet wants a new login for it, you get a link to open. With %s, Tailscale wants that told again, and nothing is "
                "joined.</p></form>" % (hid, OWN))
    return ("<form method=post action=/tailscale-join>%s<label for=tsname>Name on the tailnet (empty: the unit's own name)</label>"
            "<input type=text id=tsname name=hostname maxlength=63 autocomplete=off autocapitalize=none spellcheck=false>"
            "<label class=chk><input type=checkbox name=ssh value=1><span>Tailscale SSH: log in to this unit with <code>ssh</code> from "
            "your tailnet, without an SSH key here. Who may is set in your tailnet's access rules.</span></label>"
            "<button type=submit>Join with a login link</button><p class=note>You get a link to open in your browser, on any computer "
            "or phone, good for a quarter of an hour. If this unit kept its place on a tailnet (Disconnect), it comes back as it was "
            "then, with its own name and settings and without a link, and these two are not used (with %s, Tailscale wants that "
            "told again, and nothing is joined).</p></form>"
            "<p class=note>With an auth key instead: over SSH, <code>sudo smartspot-helper tailscale-up</code>, and paste the key (it is "
            "read from standard input). Not on this page, which travels unencrypted on your network.</p>" % (hid, OWN))


def _day(at):
    """A day, as it is written: 15 June 2027. (Ours, whatever language the unit speaks.)"""
    t = time.gmtime(at)
    return "%d %s %d" % (t.tm_mday, ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                                     "November", "December")[t.tm_mon - 1], t.tm_year)


def _facts(ts):
    """What is known of the unit on its tailnet. Without contact, only that (after a start without a network that is little)."""
    out = ts.get("expires")
    rows = [("Name", "<code>%s</code>" % esc(ts["name"]) if ts.get("name") else ""),
            ("Addresses", " ".join("<code>%s</code>" % esc(a) for a in ts.get("addresses") or ()) + " (on the tailnet only)"
             if ts.get("addresses") else ""),
            ("Tailnet", esc(ts["tailnet"]) if ts.get("tailnet") else ""),
            ("Tailscale SSH", {True: "on", False: "off"}.get(ts.get("ssh"), "")),
            ("After a restart", {True: "connects again by itself", False: "stays off the tailnet"}.get(ts.get("boot"), "")),
            ("Login", "" if out is None else "good until %s" % _day(out) if out else "does not run out")]
    return "<dl class=facts>%s</dl>" % "".join("<dt>%s</dt><dd>%s</dd>" % (k, v or "not known") for k, v in rows if v or ts.get("state") == "connected")


def _stays(ts, hid):
    """On the tailnet now, and off it after the next start: said loudly, with the button that puts it right."""
    if ts.get("boot") is not False:
        return ""
    return ("<p class='msg err'>%s, but not after the next start of this unit: Tailscale is not switched on for every start. A restart or a "
            "power cut takes the unit off the tailnet, until somebody joins it again here.</p><form method=post action=/tailscale-boot>%s"
            "<button type=submit>Switch it on for every start</button></form>" % (
                {"connected": "Connected now", "approval": "Logged in now"}.get(ts.get("state"), "On the tailnet now"), hid))


def _login_ends(ts, here):
    """The login of a unit runs out, at most tailnets after half a year: when, and what can be done about it, at Tailscale."""
    out = ts.get("expires")
    if not out:
        return ""
    days, loud = max(0, math.ceil((out - time.time()) / 86400)), ""
    if days <= SOON_OUT:
        loud = ("<p class='msg err'>The login of this unit runs out %s: then it is off the tailnet until somebody logs it in again, on this "
                "page on the unit's own network.</p>" % ("today" if not days else "in %d day%s" % (days, "" if days == 1 else "s")))
    return loud + ("<p class=note>When its login runs out, this unit is off the tailnet until somebody logs it in again, on this page on its own "
                   "network%s. For a unit that has to stay on by itself, an admin of the tailnet can end that for this one device: in Tailscale's "
                   "admin console, under Machines, this unit, <b>Disable key expiry</b>. It then stays until it is removed there, and so does "
                   "whoever has this unit or a copy of its card. Nothing on this unit changes that.</p>" % (" (not through the tailnet, where you are "
                                                                                                            "now)" if here else ""))


def _leave(token, here):
    return (_form("/tailscale-leave", (("token", token),), "Disconnect…", quiet=True, style="margin-top:.6rem")
            + "<p class=note>Asks first.%s</p>" % (" You are on this page through the tailnet: after that it is gone here." if here else ""))


def _last(ts):
    """How the last join ended, for as long as that is what became of it."""
    last = (ts.get("last") or {}).get("result")
    if last == "unsaid" and ts.get("state") in ("off", "signed-out", "failed"):
        return ("<p class='msg err'>This unit left the tailnet, but the tailnet could not be told (was it on the internet?). Remove it there too, in "
                "Tailscale's admin console under Machines, if it is still in the list.</p>")
    return ("<p class=note>The last join from this page: %s</p>" % LAST[last]
            if last in LAST and ts.get("state") not in ("connected", "away", "approval") else "")


def body(ts, front, token, here, follow=False):
    """What is said of Tailscale now: on the System page (follow False) or on PAGE (True). here: this page came through the
    HTTPS frontend, so through the tailnet."""
    hid = "<input type=hidden name=token value='%s'>" % esc(token)
    st = ts.get("state") if ts.get("state") in WORDS else "no-answer"
    look, word = WORDS[st]
    out = ["<h2>Tailscale <span class='pill %s'>%s</span></h2>" % (look, esc(word))]
    if not follow:
        out.append("<p class=note>Puts this unit on your own tailnet, and keeps it there: once it has joined, it connects by itself after every "
                   "start, on whatever network it is, and no port is opened on a router. To reach these pages and the dashboard from your "
                   "other devices is a step of its own, once it is joined. Nothing of this is on the internet.</p>")
    if st == "missing":
        out.append("<p class=note>Tailscale is not on this unit. It comes with the SmartSPOT image: an update of the unit, or a card made from a "
                   "newer image, brings it. Nothing is installed from this page.</p>")
    elif st in ("connected", "away"):
        if st == "away":
            out.append("<p>Tailscale has no contact with the tailnet now. It connects again by itself, as soon as this unit is on the internet: "
                       "there is nothing to do here, and it takes no new login.</p>")
        out.append(_facts(ts))
        out.append(_stays(ts, hid))
        out.append(_login_ends(ts, here))
        out.append(_https(ts, front, hid, here, follow))
        out.append(_leave(token, here))
    elif st == "approval":
        out.append("<p>Logged in. An admin of the tailnet still has to approve this device%s, in the tailnet's admin console.%s</p>" % (
            " (<code>%s</code>)" % esc(ts["name"]) if ts.get("name") else "",
            "" if ts.get("joining") else " Once that is done it connects by itself, whenever that is: there is nothing more to do here."))
        if ts.get("joining"):
            out.append(_cancel(token))
        else:
            out.append(_stays(ts, hid))
            out.append(_leave(token, here))
    elif st == "reauth":
        ran = ts.get("expires")
        out.append("<p><b>This unit needs a new login for its tailnet.</b> %s Until then it is off the tailnet; on its own network everything is as "
                   "always.</p>" % ("Its login ran out on %s." % _day(ran) if ran and ran <= time.time() else
                                    "Its login has ended: it ran out, or this unit was removed from the tailnet."))
        out.append("<form method=post action=/tailscale-join>%s<input type=hidden name=hostname value=''><button type=submit>Log in again</button>"
                   "<p class=note>You get a link to open in your browser, on any computer or phone, good for a quarter of an hour. The unit comes back "
                   "with its own name and settings. With %s, Tailscale wants that told again, and nothing is joined.</p></form>" % (hid, OWN))
        out.append(_https_kept(front))
        out.append(_leave(token, here))
    elif st in ("starting", "login"):
        if st == "login":
            out.append(_link(ts))
            out.append("<p class=note>The link is good for a quarter of an hour.%s</p>" % (
                "" if follow else " <a href='%s'>Follow it here</a>: that page shows the unit's name on the tailnet once it is in." % PAGE))
        else:
            out.append("<p>Tailscale is starting.%s</p>" % ("" if follow else " <a href='%s'>Follow it here</a>." % PAGE))
        if ts.get("joining"):
            out.append(_cancel(token))
    elif st == "calling-off":
        out.append("<p>The join is being called off: Tailscale is put back as it was before.</p>")
    elif st == "leaving":
        out.append("<p>The unit is leaving the tailnet. Its pages stay on its own network, as they are.</p>")
    else:
        out.append({"off": "<p class=note>Tailscale is off.</p>",
                    "failed": "<p class=note>Tailscale's service failed. A join starts it again.</p>",
                    "no-answer": "<p class=note>Tailscale does not answer now. Try again in a moment.</p>",
                    "stopped": "<p class=note>Off the tailnet, keeping its place there.</p>",
                    "signed-out": "<p class=note>Not on a tailnet.</p>"}[st])
        out.append(_https_kept(front) if st != "signed-out" else "")
        out.append(_join(ts, hid))
    out.append(_last(ts))
    if follow and st not in UNDER_WAY:
        out.append("<p><a href='/setup/'>Back to the System page</a></p>")
    return "".join(out)


def _cancel(token):
    return (_form("/tailscale-cancel", (("token", token),), "Cancel", quiet=True)
            + "<p class=note>Cancel: nothing is joined, and Tailscale is as it was before.</p>")


def section(ts, front, token, here):
    """On the System page, above Power."""
    return "<section>%s</section>" % body(ts, front, token, here)


def question(q, token, here, name):
    """The page between Disconnect… and what it does. The yes comes first, as in the question; the no is there as plainly."""
    return ("<section><h2>Disconnect this unit from the tailnet?</h2>%s<p>Its pages, the dashboard and Tailscale SSH can no longer be "
            "reached through the tailnet, and private HTTPS ends with it.</p>%s%s<p class=note>Its place on the tailnet "
            "is kept: a join on the System page brings it back as it was, private HTTPS too, without a new login, as long as the tailnet keeps "
            "it and it has no %s.</p>%s<p class=note>It logs out: its place there is given up and private HTTPS forgotten, and to come back it needs "
            "a new login link.</p>%s"
            "<p class=note>The question is open for a minute.</p></section>" % (
                "<p class='msg err'>Nothing has been done yet: that click came right behind the one before it, so the question is asked "
                "once more.</p>" if q.fast else "",
                ("<p><b>You are on this page through the tailnet: it stops answering here a few seconds after a yes.</b> The unit stays on "
                 "its own network, at <code>http://%s.local/</code>, and on its setup network when it has no other.</p>" % esc(name))
                if here else "<p>The unit stays on its own network, and these pages there, as now.</p>",
                _form("/tailscale-leave-confirm", (("token", token), ("how", "down"), ("ticket", q.id)), "Yes, disconnect"), OWN,
                _form("/tailscale-leave-confirm", (("token", token), ("how", "logout"), ("ticket", q.id)), "Yes, and leave the tailnet",
                      style="margin-top:.8rem;background:var(--badbg);border-color:var(--bad);color:var(--bad)"),
                _form("/tailscale-leave-cancel", (("token", token), ("ticket", q.id)), "No, leave it as it is", quiet=True,
                      style="margin-top:.8rem;padding:.5rem .9rem")))


def https_off(after, name):
    """What "Switch private HTTPS off" is answered with when it came through private HTTPS itself."""
    return ("<section><h2>Private HTTPS goes off</h2><p>In %d seconds. <b>This page stops answering here then.</b> On the unit's own network it is at "
            "<code>http://%s.local/setup/</code>, where it can be switched on again.</p></section>" % (after, esc(name)))


def done(how, after, here, name):
    """What the yes is answered with, before the unit goes from the tailnet."""
    return ("<section><h2>The unit %s</h2><p>In %d seconds. %s</p>%s<p><a href='/setup/'>Back to the System page</a></p></section>" % (
        "disconnects from the tailnet" if how == "down" else "leaves the tailnet", after,
        "Its place there is kept: a join on the System page brings it back." if how == "down" else "To come back it needs a new login link.",
        "<p><b>This page stops answering here then.</b> On the unit's own network it is at <code>http://%s.local/setup/</code>.</p>"
        % esc(name) if here else ""))
