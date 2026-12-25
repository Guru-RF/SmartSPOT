# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Power, the last section of the System page: Reboot, Halt and Shut down; the question behind each of
them, and what counts as a yes to it.

All three are about the whole unit. Nobody can reach it for a while, and after two of them not until
somebody has been there. So a button does nothing but ask, on a page of its own (/setup/power), and
the yes to that (POST /power-confirm) counts

  once       for the one that was chosen, by who chose it: the question is kept with that session, under
             a number that is in its form and nowhere else;
  in time    for OPEN seconds, and not in the first one after it was shown: the second click of a double
             one comes down on whatever the next page has in that place;
  exactly    when every field of the form is there once, and nothing else is.

The same yes sent again (a double click, the page after it loaded again) is told what the first one
was told, and does nothing. To look at any page never does anything.

They are plain forms like all others on these pages, with the page's token, refused when they come from
somewhere else (portal.py, which calls what is here). Only who is signed in has them, on the unit's own
network or through an HTTPS frontend of the owner's; the setup network does not. What is done with a yes,
and when it is not, is up to the controller (power.py).

Shut down… before signing in (OFF): a unit that is being set up is not to be switched off by taking its
power away. So the sign-in page of the unit's own network and the page of the setup network have a link to
it; not the HTTPS frontend, which is not the unit's own network. The link leads to a page that asks for
this unit's setup code; a right one (compared by the controller, no more often than for signing in) gives
a grant for one Shut down, kept by the pages with a cookie of its own (OFF_COOKIE) that is no session and
opens nothing else. Then comes the same question as above, answered in the same way: once, in time, and
exactly; Shut down and nothing else. Reboot and Halt stay behind signing in.

On a card as the image made it, that nobody has set up yet (factory.py), nobody can know that code: it is
on the SD card, which is not to come out of a unit that runs. There Shut down… is a button that sends the
page's token (/off-first) and gets a grant of the same kind without a code, for that one Shut down and only
as long as the card is what it was; then the same question. Not for a request that says it was passed on by
something in between (relayed): such a request gets what a set-up unit gives. Whatever is shown, the controller
decides (daemon.py), when the grant is given and again before the unit goes. And every page of it says the
same thing: wait until the unit has shut down before its power is taken away.
"""
import html
import re
import secrets
import select
import socket
import threading
import time

ACTIONS = ("reboot", "halt", "shutdown")
QUESTION = "/setup/power"
FORMS = {"/power": ["do", "token"], "/power-confirm": ["do", "ticket", "token"], "/power-cancel": ["ticket", "token"]}
OFF = "/setup/off"                                  # Shut down… before signing in
OFF_FORMS = {"/off": ["code", "token"], "/off-first": ["token"], "/off-confirm": ["do", "ticket", "token"], "/off-cancel": ["ticket", "token"]}
OFF_COOKIE = "smartspot_off"
NUMBER = re.compile(r"[0-9a-f]{32}")
OPEN = 60                       # seconds a question can be answered
SOON = 1.0                      # seconds after it was shown in which a click was not meant for it
PATIENCE = 25                   # seconds the controller may take to say yes or no
ARRIVE = 1.0                    # seconds the answer to a yes gets to reach the browser, before the unit goes
OFF_KEEP = OPEN + PATIENCE + 15     # seconds a grant for Shut down… is kept by the pages, whatever became of it
OFF_MAX = 4                     # grants kept at once, one for each address at most

NAMES = {"reboot": "Reboot", "halt": "Halt", "shutdown": "Shut down"}
LOOKS = {"reboot": "", "halt": "background:transparent;color:var(--acc);", "shutdown": "background:var(--badbg);border-color:var(--bad);color:var(--bad);"}
BACK = "The unit does not come back by itself: somebody has to be at the unit, to take its power away and give it again."

CALLED_OFF = "Nothing was done: the unit stays as it is."
RAN_OUT = "Nothing was done: nobody said yes within a minute."
CLOSED = "That question is not open any more, and this click did nothing. Choose again if it is still wanted."
NO_ANSWER = "Nothing was done: the unit did not answer. Try again in a moment."
NO_FORM = "<section><p>That was not a form of these pages, and nothing was done. <a href='/setup/'>Back to the System page</a>.</p></section>"
NO_OFF_FORM = "<section><p>That was not a form of these pages, and nothing was done. <a href='%s'>Shut down…</a></p></section>" % OFF
OLD_OFF = "<section><p>That page was an old one, and nothing was done. <a href='%s'>Shut down…</a> begins again.</p></section>" % OFF
NOT_FIRST = ("That request was passed on by something in between, not sent straight from a browser on this network: Shut down… "
             "without the setup code is not for it. Give the setup code.")
WAIT_OFF = ("Do not take its power away while it runs: what is on its SD card can be damaged. After the yes, wait until it has shut "
            "down (about half a minute) before you unplug it or take the card out.")
# Headers that only something between the browser and the unit adds (a proxy, Tailscale Serve): a request that has one is no
# browser's own, and never gets Shut down… without the setup code. (Which way a request came is the socket it came in on; a
# header can only take away, never give.)
RELAYED = ("forwarded", "via", "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip")
RELAYED_START = ("x-forwarded-", "tailscale-")
SIGNED_OUT = "<section><p>Nothing was done: you are not signed in (any more). <a href='/setup/'>Sign in</a>.</p></section>"


class Question:
    """One of the three was chosen: is it really wanted?"""

    def __init__(self, do, now):
        self.do, self.id, self.since = do, secrets.token_hex(16), now
        self.shown = None               # when it was last on a page
        self.fast = False               # there was a yes that came too soon to be one
        self.told = None                # the page the yes was answered with
        self.no = ""                    # why it was not done, with a yes
        self.lock = threading.Lock()    # one yes at a time; a second one waits and hears what became of the first

    def over(self):
        return bool(self.told or self.no)

    def left(self, now):
        return 0 if self.over() else max(0, self.since + OPEN - now)

    def soon(self, now):
        return self.shown is None or now - self.shown < SOON


def form(path, f):
    """The fields of one of the three forms, or None when it is not exactly one of them. f: {name: [value, ...]}"""
    if sorted(f) != FORMS.get(path) or any(len(v) != 1 for v in f.values()):
        return None
    d = {k: v[0] for k, v in f.items()}
    return None if ("do" in d and d["do"] not in ACTIONS) or ("ticket" in d and not NUMBER.fullmatch(d["ticket"])) else d


def off_form(path, f):
    """The same for the three forms of Shut down… before signing in: Shut down, and nothing else."""
    if sorted(f) != OFF_FORMS.get(path) or any(len(v) != 1 for v in f.values()):
        return None
    d = {k: v[0] for k, v in f.items()}
    return None if (("do" in d and d["do"] != "shutdown") or ("ticket" in d and not NUMBER.fullmatch(d["ticket"]))
                    or len(d.get("code", "")) > 128) else d


def relayed(headers):
    """Does this request say that something passed it on?"""
    return any(k.strip().lower() in RELAYED or k.strip().lower().startswith(RELAYED_START) for k in headers.keys())


def hung_up(conn):
    """Has the browser gone away (stopped, another page, closed)? Waits for nothing."""
    try:
        return bool(select.select([conn], [], [], 0)[0]) and conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def arrive(conn, front):
    """The answer was sent, and the unit is about to go: ARRIVE seconds for it to get there, or until the browser hangs up, which it
    does when it has all of it. A frontend hangs up too, but has to pass it on yet, and is stopped with the unit: the whole time then."""
    try:
        conn.shutdown(socket.SHUT_WR)               # that was all of it: for who goes by that and not by its length
        if not front:
            select.select([conn], [], [], ARRIVE)
    except (OSError, ValueError):
        pass
    if front:
        time.sleep(ARRIVE)


def _form(to, fields, button, style="", quiet=False):
    return "<form method=post action=%s>%s<button type=submit%s%s>%s</button></form>" % (
        to, "".join("<input type=hidden name=%s value=%s>" % (k, "'%s'" % html.escape(v, quote=True) if k != "do" else v) for k, v in fields),
        " class=quiet" if quiet else "", " style='%s'" % style if style else "", button)


def _last(last):
    """How the last one went, when there was one."""
    if not isinstance(last, dict) or last.get("do") not in NAMES or not isinstance(last.get("at"), int):
        return ""
    why = " " + html.escape(str(last["why"]), quote=True) if last.get("why") else ""
    how = {"asked": "on its way.", "failed": "the system did not take it, and the unit stayed on." + why, "not": "it was not done." + why,
           "unknown": "it is not known how that went.", "still": "the unit was still running a minute and a half later."}.get(last.get("state"))
    if last.get("again") and last.get("state") in ("asked", "unknown"):
        how = "the unit has started again since."
    try:
        at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(last["at"]))
    except (OverflowError, ValueError, OSError):
        return ""
    return "<p class=note>Last time: %s, %s: %s</p>" % (NAMES[last["do"]], at, how) if how else ""


def section(last, token):
    """Below everything else on the System page, and in none of its forms."""
    rows = "".join("<div class=row style='max-width:34rem'><span><b>%s</b><br><span class=note>%s</span></span>%s</div>" % (
        NAMES[do], text, _form("/power", (("token", token), ("do", do)), NAMES[do] + "…", "margin:0;min-width:8.5rem;white-space:nowrap;" + LOOKS[do]))
        for do, text in (("reboot", "The unit stops and starts again by itself, in a minute or two."),
                         ("halt", "The system stops and stays stopped. The power is not switched off."),
                         ("shutdown", "The system stops and asks the board to switch its power off.")))
    return ("<section><h2>Power</h2><p class=note>These are about the whole unit: until it is back nobody can talk through it, and no page "
            "of it answers. Each of them asks first whether you are sure.</p>%s<p class=note>After Halt and Shut down the unit does not come "
            "back by itself: somebody has to be at the unit, to take its power away and give it again. What still gets power until then "
            "depends on the board.</p><p class=note>To start only the hotspot program again, save the callsign above: the unit stays on.</p>"
            "%s</section>" % (rows, _last(last)))


def question(q, token, early=False):
    """The page between a button and what it does. The yes comes first, as in the question; the no is there as plainly.
    early: Shut down… before signing in (OFF), whose forms are its own."""
    name = NAMES[q.do]
    text = {
        "reboot": "<p>The whole unit stops, in good order, and starts again by itself. For a minute or two nobody can talk through it, and "
                  "neither these pages nor the dashboard answer.</p>",
        "halt": "<p>The system on the unit stops, in good order, and stays stopped. It is <b>not asked to switch its power off</b>.</p>"
                "<p>%s Until then nobody can talk through it, and no page of it answers.</p><p class=note>What still works with the power on, "
                "such as lamps, depends on the board.</p>" % BACK,
        "shutdown": "<p>The system on the unit stops, in good order, and <b>asks the board to switch its power off</b>.</p><p>%s Until then nobody "
                    "can talk through it, and no page of it answers.</p><p class=note>Whether the power really goes off, and what still gets some, "
                    "depends on the board.</p>" % BACK}[q.do]
    yes, no = ("/off-confirm", "/off-cancel") if early else ("/power-confirm", "/power-cancel")
    return "<section><h2>%s this unit?</h2>%s%s%s%s<p class=note>%s</p></section>" % (
        name,
        "<p class='msg err'>Nothing has been done yet: that click came right behind the one before it, so the question is asked once more.</p>" if q.fast else "",
        text,
        _form(yes, (("token", token), ("do", q.do), ("ticket", q.id)), "Yes, %s the unit" % name.lower(), LOOKS[q.do]),
        _form(no, (("token", token), ("ticket", q.id)), "No, leave it as it is", "margin-top:.8rem;padding:.5rem .9rem", quiet=True),
        "The question is open for a minute. While somebody is talking nothing is done, and the next page says so." + (
            "" if early else " To start only the hotspot program again, say no and save the callsign: the unit stays on."))


def done(do):
    """What the yes is answered with, before the unit goes: later there may be nobody left to do it."""
    if do == "reboot":
        return ("<section><h2>The unit reboots</h2><p>It stops now and starts again by itself. In a minute or two it is back under the same "
                "name: <a href='/setup/'>the System page</a>, <a href='/dashboard/'>the dashboard</a>. You have to sign in again then.</p>"
                "<p class=note>If it was not away at all two minutes from now, it was not done, and Power on the System page says why.</p></section>")
    what, how = ("halts", "The system stops now and stays stopped.") if do == "halt" else ("shuts down", "The system stops now and asks the board to switch its power off.")
    return ("<section><h2>The unit %s</h2><p>%s Give it half a minute to finish before its power is taken away.</p><p>%s</p>"
            "<p class=note>If <a href='/setup/'>the System page</a> still opens two minutes from now, it was not done, and Power on that page "
            "says why.</p></section>" % (what, how, BACK))


# ---- Shut down… before signing in ---------------------------------------------------------------------

def entry(token=None):
    """On the sign-in page of the unit's own network and on the page of the setup network: the way to Shut down…, a link; nothing is
    sent from the page it is on. token: a card as the image made it (factory.py), where it is a button with the page's token that
    leads to the question at once, asking for no code."""
    if token is not None:
        return ("<section><h2>Switching the unit off</h2><p class=note>Nobody has set up this unit yet, so shutting it down needs no setup "
                "code: Shut down… asks whether you are sure, and nothing is done before you say yes.</p><p class=note>%s</p>%s</section>"
                % (WAIT_OFF, _form("/off-first", (("token", token),), "Shut down…", LOOKS["shutdown"])))
    return ("<section><h2>Switching the unit off</h2><p class=note>Do not take its power away while it runs: what is on its SD card can be "
            "damaged. Shut it down first; it asks for this unit's setup code, and then whether you are sure. After the yes, wait until it "
            "has shut down (about half a minute) before you unplug it.</p>"
            "<p><a class=btn href='%s'>Shut down…</a></p></section>" % OFF)


def off_first(token, flash=None, back="/setup/"):
    """/setup/off on a card as the image made it, before the question: no code, one button. To look at it does nothing."""
    msg = "<div class='msg%s'>%s</div>" % (" err" if flash[0] == "err" else "", html.escape(flash[1], quote=True)) if flash else ""
    return ("%s<section><h2>Shut down this unit</h2><p>Nobody has set up this unit yet, so this needs no setup code. Shut down… asks "
            "whether you are sure; nothing is done before that.</p>%s<p class=note>%s Then its setup code can be read from "
            "SMARTSPOT-ACCESS.txt on the card.</p><p class=note><a href='%s'>Back</a>: nothing is done.</p></section>"
            % (msg, _form("/off-first", (("token", token),), "Shut down…", LOOKS["shutdown"]), WAIT_OFF, html.escape(back, quote=True)))


def off_code(token, flash=None, back="/setup/"):
    """The page that asks for the setup code, before the question. To look at it does nothing."""
    msg = "<div class='msg%s'>%s</div>" % (" err" if flash[0] == "err" else "", html.escape(flash[1], quote=True)) if flash else ""
    return ("%s<section><h2>Shut down this unit</h2><p>Give this unit's setup code. Then you are asked whether you are sure; nothing is done "
            "before that.</p><form method=post action=/off><input type=hidden name=token value='%s'>"
            "<label for=code>Setup code</label><input type=password id=code name=code maxlength=63 autocomplete=off autocapitalize=none "
            "spellcheck=false><button type=submit>Continue</button></form>"
            "<p class=note>The setup code is on a screen connected to the unit, above the login prompt, and in SMARTSPOT-ACCESS.txt on its SD "
            "card. Take the card out only after the unit has been shut down, never while it runs.</p>"
            "<p class=note><a href='%s'>Back</a>: nothing is done.</p></section>" % (msg, html.escape(token, quote=True), back))


def off_done(setup_network, first=False):
    """What the yes is answered with, before the unit goes. first: a card as the image made it (factory.py), whose setup code is on it."""
    if first:                               # (nobody can sign in yet)
        after = ("If the setup network is still there two minutes from now, it was not done: connect to it again and choose Shut down… "
                 "once more." if setup_network else
                 "If this page's address still answers two minutes from now, it was not done: open it again and choose Shut down… once more.")
    else:
        after = ("If the setup network is still there two minutes from now, it was not done: connect to it again, and this unit's pages "
                 "say why once you have signed in on your own network (Power, on the System page)." if setup_network else
                 "If this page's address still answers two minutes from now, it was not done: sign in, and Power on the System page says why.")
    card = ("<p>Once it has shut down, its SD card can come out: the setup code is in SMARTSPOT-ACCESS.txt on it, which any computer "
            "can read.</p>" if first else "")
    return ("<section><h2>The unit shuts down</h2><p>The system stops now and asks the board to switch its power off. Wait until it has "
            "shut down: give it half a minute to finish before its power is taken away.</p>%s<p>%s</p><p class=note>%s</p></section>"
            % (card, BACK, after))
