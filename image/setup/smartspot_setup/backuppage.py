# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Backup and restore, a section of the System page above Power: all the settings of the unit as one file to keep, and
back from it. What is in the file, what is not, and how a restore goes: backup.py, in the controller.

Only who is signed in has it, on the unit's own network or through the owner's HTTPS frontend; the setup network does
not. The file has every password of the unit in it, so it is sent as a file to be kept and nothing of it is ever on
a page: the question before a restore says which settings change, and not to what. (The name of the file is there, as
the browser gave it, and when it was made: that is how somebody knows which one they picked.)

A restore asks first, on a page of its own (PAGE), as Power does (powerpage.py): the yes counts once, for OPEN
seconds, not in the first one after it was shown (the second click of a double one), and only from the session that
picked the file. Until then nothing is written. The file waits with that session, in the memory of this service, and is
let go when the question is over.

The forms are plain ones with the page's token, refused when they come from somewhere else (portal.py). The one that
sends the file (UPLOAD) is multipart/form-data, as browsers do that: parts() takes exactly what that form sends.
"""
import html
import re
import time

from . import powerpage
from .backup import MAX_FILE

PAGE = "/setup/restore"
UPLOAD = "/restore"
FORMS = {"/backup": ["token"], "/restore-before": ["token"], "/restore-confirm": ["ticket", "token"], "/restore-cancel": ["ticket", "token"]}
MAX_UPLOAD = MAX_FILE + 4096    # bytes: the largest file, and the form around it
THROWN_AWAY = 8 * 1024 * 1024   # bytes of a larger one that are still taken in, for the browser to see the answer: it reads that after it has sent all
OPEN = 300                      # seconds a question can be answered
PATIENCE = 240                  # seconds a restore may take: every network and the name are told to a program that may be slow
BROWSER = re.compile(r"multipart/form-data;\s*boundary=\"?([A-Za-z0-9'()+_,./:=? -]{1,70})\"?\s*", re.I)
FIELD = re.compile(rb'(?im)^content-disposition:[ \t]*form-data;[ \t]*name="([a-z]+)"(?:;[ \t]*filename="([^"\r\n]*)")?')

NO_FORM = powerpage.NO_FORM
CLOSED = "That question is not open any more, and this click did nothing. Choose the file again if it is still wanted."
RAN_OUT = "Nothing was restored: nobody said yes within five minutes."
CALLED_OFF = "Nothing was restored, and nothing was changed."
NO_ANSWER = "The unit did not answer. Try again in a moment."
NO_WORD = "The unit did not say in time how the restore went: Backup and restore, below, says what became of it."
NO_FILE = "Choose the file with the settings first. Nothing was changed."
TOO_LARGE = "That file is larger than a SmartSPOT settings backup can be (%d KiB). Nothing was changed." % (MAX_FILE // 1024)
SAME = "This unit has exactly these settings already: nothing was changed."

RESTART = ("<b>A restart is needed.</b> %s Reboot under Power, below; or, to start only the hotspot program again, save the callsign above: "
           "the unit stays on.")
STATES = {                      # apply.py's word for how far the hotspot program is -> (is that bad, what is said)
    "active": (False, "The hotspot program runs on these settings."),
    "waiting": (False, "The hotspot program takes them over by itself as soon as nobody is talking. When it cannot, and a restart is needed, that is said "
                       "here: open this page again in a moment."),
    "starting": (False, "The hotspot program is starting with these settings."),
    "manual": (False, RESTART % "The hotspot program still runs on the settings from before."),
    "stopped": (False, "The hotspot program does not run now. Save the callsign above, or reboot under Power, below, and it starts with these settings."),
    "restored": (True, "The hotspot program did not stay up with its part of these settings (what the dashboard has under Links, Radio and CTCSS), and has that "
                       "part from before again. The rest is as it was restored."),
    "failed": (True, "The hotspot program does not stay up with these settings. The ones from before can be put back here."),
    "unknown": (False, "It cannot be told just now whether the hotspot program runs on these settings."),
}


class Question(powerpage.Question):
    """Are these the settings that are wanted? req: how the controller is asked for them, the file in it (None once that is over); ans: what it
    said they would change; file: the name the file had in the browser, None for the settings that this unit kept itself."""

    def __init__(self, req, ans, file, now):
        super().__init__("restore", now)
        self.req, self.ans, self.file = req, ans, file

    def left(self, now):
        return 0 if self.over() else max(0, self.since + OPEN - now)


def form(path, f):
    """The fields of one of FORMS, or None when it is not exactly one of them. f: {name: [value, ...]}"""
    if sorted(f) != FORMS.get(path) or any(len(v) != 1 for v in f.values()):
        return None
    d = {k: v[0] for k, v in f.items()}
    return None if "ticket" in d and not powerpage.NUMBER.fullmatch(d["ticket"]) else d


def parts(kind, body):
    """(the token, the name of the file, what is in it) of the form that sends a file; None when it is not exactly that form.
    kind: its Content-Type."""
    m = BROWSER.fullmatch(kind.strip())
    pieces = (b"\r\n" + body).split(b"\r\n--" + m.group(1).encode("ascii")) if m else []
    if len(pieces) != 4 or pieces[0] or pieces[3] not in (b"--", b"--\r\n"):
        return None
    got = {}
    for piece in pieces[1:3]:
        head, sign, data = piece.partition(b"\r\n\r\n")
        field = FIELD.search(head)
        if not head.startswith(b"\r\n") or not sign or not field:
            return None
        got[field.group(1)] = (field.group(2), data)
    if set(got) != {b"token", b"file"} or got[b"token"][0] is not None or got[b"file"][0] is None:
        return None
    name = got[b"file"][0].decode("utf-8", "replace")
    return got[b"token"][1].decode("utf-8", "replace"), "".join(c if c.isprintable() else "?" for c in name)[:80], got[b"file"][1]


def _esc(s):
    return html.escape(str(s), quote=True)


def _form(to, fields, button, look=""):
    return "<form method=post action=%s>%s<button type=submit%s>%s</button></form>" % (
        to, "".join("<input type=hidden name=%s value='%s'>" % (k, _esc(v)) for k, v in fields), look, button)


def _when(at):
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at)) if type(at) is int else ""
    except (OverflowError, ValueError, OSError):
        return ""


def _names(ssids):
    return ", ".join("<b>%s</b>" % _esc(s) for s in ssids)


# ---- the section -----------------------------------------------------------------------------------------------------------------

def _last(last):
    """What became of the last restore, and whether a restart is needed."""
    if not isinstance(last, dict):
        return ""
    if last.get("done") is not True:
        return ("<div class='msg err'>The last restore did not come to its end: some settings may be the restored ones, and others the ones from before. "
                "Put the settings from before back here, or restore the file once more.</div>")
    state = (last.get("apply") or {}).get("state")
    bad, text = STATES.get(state, (False, ""))
    if last.get("level") and state not in ("manual", "stopped", "failed"):
        bad, text = False, RESTART % "The hotspot program still has the receive level from before."
    said = "Last time: %s, %s. " % (_when(last.get("at")), "the settings from before were put back" if last.get("how") == "before" else "restored from a file")
    return "<div class='msg err'>%s</div>" % (said + text) if bad else "<p class=note>%s%s</p>" % (said, text)


def section(card, token):
    others = card.get("others") or []
    return (
        "<section><h2>Backup and restore</h2><p>All the settings of this unit in one file: what is set on this page, and on the dashboard under Links, Radio, "
        "CTCSS and Buttons. With it another card, or another unit, is set up as this one is.</p>"
        "<p class=note><b>The passwords are in it, and anybody can read them there</b> (Wi-Fi, the links, the setup code): keep the file where only you can get "
        "at it.</p><p class=note>It leaves out logs, the installed software and the operating system, the certificates of the reflectors (a new card asks for "
        "new ones), and Tailscale, private HTTPS included: with its node keys (<code>/var/lib/tailscale</code>) another unit would pass for this one.%s</p>%s"
        "<form method=post action=%s enctype=multipart/form-data><input type=hidden name=token value='%s'><label for=bf>Restore from a file</label>"
        "<input type=file id=bf name=file required><button type=submit>Restore…</button><p class=note>Restore… says first what would change, and asks. "
        "The settings from before are kept, so that they can be put back here.</p></form>%s%s</section>" % (
            " Nor is %s in it: %s set up another way than on these pages, and a restore leaves %s alone." % (
                _names(others), "a network" if len(others) == 1 else "networks", "it" if len(others) == 1 else "them") if others else "",
            _form("/backup", (("token", token),), "Download the settings"), UPLOAD, _esc(token),
            _form("/restore-before", (("token", token),), "Put the settings from before back…", " class=quiet style='margin:.4rem 0 .2rem'") if card.get("before") else "",
            _last(card.get("last"))))


# ---- the question ----------------------------------------------------------------------------------------------------------------

def _many(n, one, more):
    return "%d %s" % (n, one if n == 1 else more)


def _and(words):
    return " and ".join(filter(None, (", ".join(words[:-1]), words[-1])))


def _changes(news):
    """What a restore changes, one line for each; never to what."""
    out, conf, ssh, wifi, pads = [], news.get("smartspotd.conf"), news.get("ssh_keys"), news.get("wifi"), news.get("buttons")
    if news.get("hostname"):
        out.append("the hostname: the unit then has another name on your network")
    if conf:
        tabs = [x for x in conf["tabs"] if x]
        if conf["callsign"]:
            out.append("the callsign")
        if tabs:
            out.append("what the dashboard has under " + _and(tabs))
        if "" in conf["tabs"] or not tabs and not conf["callsign"]:
            out.append("lines of the hotspot's configuration that no page shows")
    if news.get("capture_pct"):
        out.append("the receive level that was found with <code>#09#</code>")
    if pads:
        out.append("the buttons of the dashboard: %d now, %d then" % (pads["now"], pads["then"]))
    if wifi:
        gone = "%s %s forgotten" % (_names(wifi["drop"]), "is" if len(wifi["drop"]) == 1 else "are")
        out.append("the Wi-Fi networks: " + _and([_many(wifi["put"], "comes or changes", "come or change")] * bool(wifi["put"]) + [gone] * bool(wifi["drop"])))
    if news.get("country"):
        out.append("the country the Wi-Fi radio is in")
    if ssh:
        out.append("the SSH keys, so who may log in to this unit: %s%s" % (
            _and([_many(ssh["put"], "comes", "come")] * bool(ssh["put"]) + [_many(ssh["drop"], "goes", "go")] * bool(ssh["drop"])),
            ", which switches the SSH server on" if ssh["first"] else ""))
    if news.get("setup_code"):
        out.append("the setup code: from then on these pages open with the one of those settings, and whoever else is signed in is signed out")
    if news.get("setup_passphrase"):
        out.append("the passphrase of the setup network")
    if news.get("address_lookup"):
        out.append("the address lookup under Links: %s" % ("switched on, so that an address somebody looks up there goes to OpenStreetMap's public service"
                                                           if news["address_lookup"] == "on" else "switched off"))
    if news.get("cut"):
        out.append("the last restore, which did not come to its end: with this one that is over")
    return "<ul>%s</ul>" % "".join("<li>%s</li>" % x for x in out)


def _stays(stays):
    out, nets = [], stays.get("wifi")
    if stays.get("own"):
        out.append("What belongs to this unit's own hardware and software stays as it is here, whatever those settings say: the sound card, the GPIO lines, a DV stick, "
                   "the vocoder, the voice, and the hotspot program's own login.")
    if nets:
        out.append("The Wi-Fi network%s here: in use now, or changed by hand." % (
            (" %s stays as it is" if len(nets) == 1 else "s %s stay as they are") % _names(nets)))
    for what in stays.get("none") or []:
        out.append("%s stays as it is here: those settings have none." % _esc(what[:1].upper() + what[1:]))
    if stays.get("ssh"):
        out.append("The SSH keys are left out: this unit has no login user for them.")
    if stays.get("lookup"):
        out.append("The address lookup under Links stays as this unit's <code>setup.conf</code> has it.")
    return "".join("<p class=note>%s</p>" % x for x in out)


def question(q, token):
    """The page between picking a file and restoring it. The yes comes first, as in the question; the no is there as plainly."""
    at = _when(q.ans.get("made"))
    what = ("the settings that this unit had before the last restore%s" % (" (%s)" % at if at else "") if q.file is None else
            "the settings in <b>%s</b>%s" % (_esc(q.file or "the file you chose"), ", made on %s by the clock of the unit they are from" % at if at else ""))
    return (
        "<section><h2>Restore these settings?</h2>%s<p>This is about %s.</p><p>What changes on this unit:</p>%s%s%s%s<p class=note>Nothing has been changed yet. After a "
        "yes the settings there are now are kept, and can be put back from the System page. The unit does not reboot. The question is open for five "
        "minutes.</p></section>" % (
            "<p class='msg err'>Nothing has been done yet: that click came right behind the one before it, so the question is asked once more.</p>" if q.fast else "",
            what, _changes(q.ans["news"]), _stays(q.ans["stays"]),
            _form("/restore-confirm", (("token", token), ("ticket", q.id)), "Yes, restore them"),
            _form("/restore-cancel", (("token", token), ("ticket", q.id)), "No, leave everything as it is",
                  " class=quiet style='margin-top:.8rem;padding:.5rem .9rem'")))


def done(news, renamed):
    """What a yes is answered with, once it is done. renamed: the unit has another name now, and what comes below says where it is."""
    back = "" if renamed else "<p><a href='/setup/'>Back to the System page</a></p>"
    if not news:
        return "<section><h2>Nothing was changed</h2><p>%s</p>%s</section>" % (SAME, back)
    return ("<section><h2>The settings are restored</h2>%s%s<p class=note>The ones from before are kept: when these were the wrong ones, Backup and restore on the "
            "System page puts them back.</p>%s</section>") % (
        "<p>The unit was not restarted, and does not restart by itself. The hotspot program takes over what it can as soon as nobody is talking; Backup and restore on "
        "the System page says how far that is, and <b>whether a restart is needed</b>.</p>" if any(news.get(k) for k in ("smartspotd.conf", "capture_pct", "cut")) else
        "<p>No restart is needed.</p>",
        "<p>From now on these pages open with the setup code of those settings. You are still signed in here.</p>" if news.get("setup_code") else "", back)
