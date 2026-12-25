# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What the links had of their own and have no more: aliases, and a linger.

Every link could have aliases in the hotspot program's configuration, lines of
its own in the link's section:

    alias = <number> [name]                 SvxLink, BrandMeister (a talkgroup),
                                            D-STAR (a module), Fusion (a DG-ID)
    alias = <code> <callsign> [name]        EchoLink: a DTMF code for a station

shown as names on the dashboard, offered under Links, Buttons and Control, and
on EchoLink dialled as a code. The owner retired them: the Buttons tab has
taken their place. The BrandMeister talker alias (what a DMR radio says about
who talks) and the names from RadioID are other things, and stay.

BrandMeister, D-STAR, EchoLink and Fusion also had

    linger_sec = <seconds>

which the Links tab showed and saved and nothing read any more: how long a
selection stays is linger_sec in [node], for every link ("Delay before
returning to monitoring" under Links, Settings). That one stays what it is.

What becomes of what a unit has: run(), once, when the setup controller starts
(daemon.py), and again at every start; when there is nothing to do it writes
nothing.

  a button made from an alias   becomes one to the alias's number on that link,
                                with its own title; on EchoLink one to the
                                alias's station by its callsign. Only when that
                                can be told for sure: the alias is in the
                                configuration (the first one with that number:
                                the hotspot program took that one too), its
                                number is one the link has, and on EchoLink it
                                still stands for the station the button was
                                saved for. Otherwise the button stays as it is:
                                it does nothing and says why on the Buttons
                                tab, where changing it puts it right. None goes
                                to another talkgroup, node or station.
  the alias lines, and the      are taken out of the sections of those links,
  linger_sec lines              each with the comment behind it. The template
                                a unit is made from had comments that go on in
                                the lines below: such a line, with nothing but
                                a comment that begins in the same column, goes
                                with it, or it would be about the setting above.
                                Every other line stays byte for byte, comments
                                included, and nothing else of the file is
                                looked at.

Before anything is written, the configuration and buttons.json as they were
are copied into a directory of their own, RETIRED/<time> in the state
directory of the setup pages (root only), with what.json beside them: the
lines that were taken out and what became of every button made from an alias.
Nothing there is ever written over or removed. buttons.json is written first
and the configuration second: when the second fails, the buttons already work
without the aliases, and the next start takes the lines out. To go back,
those two files are copied back: the program from before reads them as they
were. A save under Links never writes such a line again (links.py).

The configuration is written as apply.py writes a change that the running
hotspot program needs no word of (Apply.keep): it reads no such line any more,
so nothing is applied, nothing is started again, and no save of the links is
made of it. A save that is on its way (the power went in the middle of one) is
left to go on as it would have; the copy from before that save, which comes
back when the program does not stay up with it, loses those lines too.
"""
import json
import os
import re
import time

from . import buttons, links
from .store import write_file
from .validate import Refused

RETIRED = "retired-settings"
MAX = 24                        # NET_MAX_ALIASES of the program that read them: no more of one link counted
# the line -> the kinds of link that had it (AllStar had neither)
HAD = {"alias": ("svxlink", "brandmeister", "dstar", "echolink", "fusion"), "linger_sec": ("brandmeister", "dstar", "echolink", "fusion")}
CALL = re.compile(r"[A-Za-z0-9*][A-Za-z0-9/*-]{2,22}")       # a station of EchoLink, as buttons.py takes one


def _alias(value, call):
    """One alias line as the program that read them took it (add_alias() in src/config.c); None for one it refused."""
    m = re.match(r"\s*([0-9]{1,10})(?:\s+(\S{1,23}))?(?:\s+(.{0,63}))?" if call else r"\s*([0-9]{1,10})(?:\s+(.{0,63}))?", value)
    if not m or (call and not m.group(2)) or int(m.group(1)) > 0xFFFFFFFF:
        return None
    name = (m.group(3) if call else m.group(2)) or ""
    return {"key": int(m.group(1)), "call": m.group(2) if call else "", "name": name.strip()[:27]}


def _had(section, key):
    return key in HAD and section in links.SECTIONS and links.section_of(section)[1] in HAD[key]


def legacy(text):
    """{section: [alias, ...]} of the configuration, in the order of the file, as the program that read them had them."""
    out = {}
    for section, key, value in links._lines(text):           # pylint: disable=protected-access
        if key == "alias" and _had(section, key):
            a = _alias(value, section == "echolink")
            if a and len(out.setdefault(section, [])) < MAX:
                out[section].append(a)
    return out


def _comment(line):
    """The column in which the comment behind this setting begins, as the hotspot program takes one; None without."""
    start = line.index("=") + 1
    return next((i for i in range(start, len(line)) if line[i] in "#;" and (i == start or line[i - 1].isspace())), None)


def strip(text):
    """(the configuration without those lines of the links, [(section, key, what was taken out: the line, and the comment
    that goes on below it), ...])."""
    lines, kept, gone, at = text.split("\n"), [], [], None
    for line, (section, key, _) in zip(lines, links._lines(text)):     # pylint: disable=protected-access
        if _had(section, key):
            gone.append((section, key, line))
            at = _comment(line)
        elif at is not None and key is None and line[at:at + 1] in ("#", ";") and not line[:at].strip():
            gone[-1] = gone[-1][:2] + (gone[-1][2] + "\n" + line,)
        else:
            at = None
            kept.append(line)
    return "\n".join(kept), gone


def convert(text, saved):
    """(the buttons with every one made from an alias that can be told for sure put right, [what became of each one])."""
    table, out, said = legacy(text), [], []
    for b in saved:
        if b["by"] != buttons.LEGACY:
            out.append(b)
            continue
        kind = links.section_of(b["section"])[1]
        a = next((x for x in table.get(b["section"], []) if x["key"] == b["target"]), None)
        new, why = None, ""
        if a is None:
            why = "the alias is not in the configuration"
        elif kind == "echolink":
            if not b["call"] or a["call"].upper() != b["call"].upper():
                why = "the EchoLink alias stands for another station than the button was saved for"
            elif not CALL.fullmatch(b["call"]):
                why = "the station's callsign is not one a button can have"
            else:
                new = dict(b, by="number", target=0, call=b["call"].upper(), name="")
        elif buttons._range_why(kind, a["key"]):            # pylint: disable=protected-access
            why = "the alias's number is not one the link has"
        else:
            new = dict(b, by="number", target=a["key"], call="", name="")
        out.append(new or b)
        said.append({"id": b["id"], "title": b["title"], "section": b["section"], "alias": {"key": b["target"], "call": b["call"], "name": b["name"]},
                     "now": {"target": new["target"], "call": new["call"]} if new else None, "why": why})
    return out, said


def _bytes(path, limit):
    """A file as it is, byte for byte (at most limit of them); None when there is none."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        return f.read(limit)


def _keep(env, text, saved_raw, gone, said, clock):
    """The copies of before, in a directory of their own that is never written over; its path."""
    top = os.path.join(env.state_dir, RETIRED)
    os.makedirs(top, mode=0o700, exist_ok=True)
    os.chmod(top, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    for n in range(100):
        where = os.path.join(top, stamp if n == 0 else "%s-%d" % (stamp, n))
        try:
            os.mkdir(where, 0o700)
            break
        except FileExistsError:
            continue
    else:
        raise OSError("no new directory for the copies under %s" % top)
    write_file(os.path.join(where, "smartspotd.conf"), text, 0o600)
    if saved_raw is not None:
        write_file(os.path.join(where, "buttons.json"), saved_raw, 0o600)
    what = {"v": 1, "buttons": said}
    for word, its in (("aliases", "alias"), ("linger", "linger_sec")):
        what[word] = [{"section": s, "line": line} for s, key, line in gone if key == its]
    write_file(os.path.join(where, "what.json"), json.dumps(what, indent=1, sort_keys=True, ensure_ascii=False) + "\n", 0o600)
    return where


def _write(env, path, _old, new, _again):
    links.put(env, path, new)


def look(env):
    """What there is to do on this unit, and nothing of it done: None, or the configuration as it is (path, text) and without
    those lines (new, gone), and the buttons as they are (saved, whole) and put right (buttons, said)."""
    try:
        path, text = links._load(env)                       # pylint: disable=protected-access
    except Refused:
        return None                                         # no configuration (yet): nothing to take out
    links._text_file(text)                                  # pylint: disable=protected-access
    saved, whole = buttons.load(env)
    fixed, said = convert(text, saved)
    new, gone = strip(text)
    if not gone and fixed == saved:
        return None
    return {"path": path, "text": text, "new": new, "gone": gone, "saved": saved, "whole": whole, "buttons": fixed, "said": said}


def run(env, write=_write, clock=time.time):
    """Take those lines out of this unit's configuration, if it still has any: a line for the journal of what was done, or None.
    write(env, path, the text as it was, the new one, what to do to a copy from before): Apply.keep on a unit."""
    todo = look(env)
    if todo is None:
        return None
    text, gone, said = todo["text"], todo["gone"], todo["said"]
    raw = _bytes(buttons._path(env), buttons.MAX_FILE + 1)             # pylint: disable=protected-access
    where = _keep(env, text, raw, gone, said, clock)
    if todo["buttons"] != todo["saved"]:
        buttons._store(env, todo["buttons"], todo["whole"])            # pylint: disable=protected-access
    if gone:
        if links.view(todo["new"]) != links.view(text):     # nothing that is read of the file is in them
            raise Refused("taking those lines out would change more than them")
        write(env, todo["path"], text, todo["new"], lambda kept: strip(kept)[0])
    fixed, aliases = sum(1 for x in said if x["now"]), sum(1 for _, key, _ in gone if key == "alias")
    return ("what the links have no more was taken out of the configuration: %d alias line(s), %d linger_sec line(s); %d button(s) made from an "
            "alias put right, %d left to be changed by hand; the files as they were are in %s" % (aliases, len(gone) - aliases, fixed, len(said) - fixed, where))
