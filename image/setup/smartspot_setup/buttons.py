# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The dashboard's Buttons: shortcuts with a title of the owner's own, each to
one link of the hotspot program and one talkgroup (module, node, station, room)
there. They are made in the Buttons tab and shown above the links on Control;
a click there selects that link and that talkgroup, as a click in the list of
links does.

They belong to the dashboard and not to the hotspot program: they are kept in
buttons.json in the state directory of the setup pages (root only, like
state.json), and saving one changes nothing in the hotspot program or its
configuration. What is here reads that configuration (links.py) to know which
links there are.

What a button is pinned to, when it is saved:

  the link    by its section ([reflector2]) AND by where it goes (goes():
              "uk.svx.example port 5301"). The section alone is only a place,
              where an owner can put another reflector one day.
  the target  by its number: a talkgroup, a module of D-STAR (A is 1), an
              AllStar or EchoLink node, a DG-ID of Fusion; on EchoLink also by
              a station's callsign instead.

What becomes of it when something is changed under Links afterwards:

  another name, digit or priority of the link:
      nothing; it shows the new name.
  the link switched off, removed, without a digit, or going elsewhere:
      it is still there, says why, and does nothing. It never goes to another
      link, talkgroup or station than the one it was saved for: somebody has to
      look at it and save it again. When the link is put back as it was, the
      button works again.

The links had aliases once, and a button could be made from one ("by":
"alias"). They are retired (retire.py): such a button became one to the
alias's number, or on EchoLink to its station's callsign, where that could be
told for sure. One where it could not stays as it was, with its title and the
alias's name, does nothing, and says so; changing it (choosing the talkgroup,
node or station again) puts it right. No button is made from an alias any more.

view() says all that of every button (its "why" is empty when it can be used).
The hotspot program looks once more when the button is pressed, at what it is
running on (src/control.c, not_meant()): a change that was saved and not taken
over yet cannot send anybody elsewhere either.
"""
import json
import os
import re
import secrets

from . import links
from .store import read_text, write_file
from .validate import Refused

MOST = 24                       # buttons
MAX_TITLE = 32                  # characters
MAX_FILE = 64 * 1024
FIELDS = {"id": str, "title": str, "section": str, "dest": str, "by": str, "target": int, "call": str, "name": str}
LEGACY = "alias"                # "by" of a button made from an alias before they were retired: kept, never made
ASKED = ("by", "call", "dest", "id", "section", "target", "title")

# kind of link -> (what its targets are called, the lowest, the highest one its protocol has)
TARGETS = {
    "svxlink": ("talkgroup", 1, 0xFFFFFFFF),
    "brandmeister": ("talkgroup", 1, 0xFFFFFF),     # 24 bits in DMR
    "allstar": ("node", 1, 0xFFFFFFFF),
    "dstar": ("module", 1, 26),
    "echolink": ("node", 1, 9999999),
    "fusion": ("DG-ID", 0, 99),                     # two digits; more do not fit in its frames
}
NAMES = {"reflector": "SvxLink", "dstar": "D-STAR", "fusion": "Fusion", "brandmeister": "BrandMeister", "allstar": "AllStar", "echolink": "EchoLink"}


def title_of(section):
    """What the dashboard calls that link (linkTitle() in web/app.js): "SvxLink 2", "BrandMeister"."""
    base, num = re.fullmatch(r"([a-z]+)([0-9]*)", section).groups()
    return NAMES[base] + (" %s" % (num or 1) if base in ("reflector", "dstar", "fusion") else "")


def token_of(section):
    """What [slots] and the hotspot program call it: "svxlink2", "brandmeister"."""
    return section.replace("reflector", "svxlink")


def goes(net):
    """Where a link goes, in words; "" when it is not set up. The same words as config_link_dest() in src/config.c: what
    the page hands back to the hotspot program is compared there letter by letter."""
    kind = net["kind"]
    if kind in ("allstar", "echolink"):
        return NAMES[kind]
    if kind == "brandmeister":          # its masters are one network; the host of another network is not
        host, port = net["master_host"], net["master_port"]
        if host == "" or re.search(r"(^|\.)brandmeister\.network$", host.lower()):
            return NAMES[kind]
    elif kind == "svxlink" and net["domain"]:       # asked first, whatever host says
        return net["domain"]
    else:
        host, port = net["host"], net["port"]
    what = net["reflector"] + " " if kind == "dstar" and net["reflector"] else ""
    return "%s%s port %d" % (what, host, port) if host else ""


def _set_up(net):
    return bool(net["domain"] or net["host"]) if net["kind"] == "svxlink" else net["enabled"] is True


def _link_why(v, section, dest=None):
    """Why that link cannot be selected; "" when it can. dest: where it has to go."""
    net, name = v["networks"].get(section), title_of(section)
    if not net or not _set_up(net):
        return "%s is not set up under Links" % name if not net or net["kind"] == "svxlink" else "%s is switched off under Links" % name
    now = goes(net)
    if dest is not None and dest != now:
        return "%s goes to %s now, and this button is for %s" % (name, now or "nowhere", dest or "nowhere")
    if not now:
        return "%s has no host under Links" % name
    if token_of(section) not in [s["target"] for s in v["slots"]]:
        return "%s has no digit in the DTMF slot map, so it cannot be selected" % name
    return ""


def _range_why(kind, target):
    what, low, high = TARGETS[kind]
    if low <= target <= high:
        return ""
    return "D-STAR has the modules A to Z" if kind == "dstar" else "%s: a number from %d to %d" % (what[0].upper() + what[1:], low, high)


def legacy_why(b):
    """What a button made from an alias, that could not be put right when the aliases were retired, says."""
    what = TARGETS[links.section_of(b["section"])[1]][0]
    alias = "%s (%d)" % (b["name"], b["target"]) if b["name"] else str(b["target"])
    return ("It was made from the alias %s of %s, and the aliases are no more: change it, choose the %s again%s, and save it"
            % (alias, title_of(b["section"]), what, " or the station's callsign" if b["section"] == "echolink" else ""))


def _why(v, b):
    """Why this button does nothing; "" when it can be used."""
    if b["by"] == LEGACY:
        return legacy_why(b)
    why = _link_why(v, b["section"], b["dest"])
    if why:
        return why
    kind = v["networks"][b["section"]]["kind"]
    if kind == "echolink" and b["call"]:
        return ""
    return _range_why(kind, b["target"])


def view(v, saved):
    """The buttons as the dashboard shows them, and the links there are to make one for. v: links.view()."""
    out = []
    for section, net in v["networks"].items():
        if not _set_up(net):
            continue
        kind, token = net["kind"], token_of(section)
        digits = [s["slot"] for s in v["slots"] if s["target"] == token]
        out.append({"section": section, "link": token, "kind": kind, "name": net["reflector"] if kind == "dstar" else net["name"] if kind in ("svxlink", "fusion") else "",
                    "dest": goes(net), "slot": digits[0] if digits else None, "why": _link_why(v, section), "low": TARGETS[kind][1], "high": TARGETS[kind][2]})
    return {"most": MOST, "links": out,
            "buttons": [{"id": b["id"], "title": b["title"], "section": b["section"], "link": token_of(b["section"]), "kind": links.section_of(b["section"])[1],
                         "dest": b["dest"], "by": b["by"], "target": b["target"], "call": b["call"], "name": b["name"] if b["by"] == LEGACY else "",
                         "why": _why(v, b)} for b in saved]}


# ---- a change ------------------------------------------------------------------------------------------

def _title(text):
    text = text.strip()
    if not text:
        raise Refused("Give the button a title")
    if len(text) > MAX_TITLE:
        raise Refused("The title is too long: %d characters at most" % MAX_TITLE)
    if not text.isprintable():
        raise Refused("The title has a character in it that cannot be shown")
    return text


def _target(net, text):
    """(the number, the callsign on EchoLink) of what was typed; or Refused."""
    kind, text = net["kind"], text.strip()
    if kind == "dstar" and re.fullmatch(r"[A-Za-z]", text):
        return ord(text.upper()) - ord("A") + 1, ""
    if kind == "echolink" and not re.fullmatch(r"[0-9]*", text):
        if not re.fullmatch(r"[A-Za-z0-9*][A-Za-z0-9/*-]{2,22}", text):
            raise Refused("A station of EchoLink: its node number or its callsign, such as ON0ABC-R")
        return 0, text.upper()
    number = int(text) if re.fullmatch(r"[0-9]{1,10}", text) else -1
    why = _range_why(kind, number)
    if why:
        raise Refused(why + (", or a callsign" if kind == "echolink" else ""))
    return number, ""


def put(v, saved, asked):
    """(the buttons with this one among them, its id, was anything changed). asked: what the page sends for one button, all of
    it text: id ("" for a new one), title, section and dest as view() gave them, by ("number"), target, and call, which is
    empty: a page from before the aliases were retired may still send "alias" and the alias's callsign, and is told so."""
    if not isinstance(asked, dict) or tuple(sorted(asked)) != ASKED or not all(isinstance(x, str) and len(x) <= 1024 for x in asked.values()):
        raise Refused("Bad request")
    num, section, by = asked["id"], asked["section"], asked["by"]
    if section not in links.SECTIONS or by not in ("number", LEGACY) or (by == "number" and asked["call"]):
        raise Refused("Bad request")
    if by == LEGACY:
        raise Refused("The links have no aliases any more: type the number of the %s%s" %
                      (TARGETS[links.section_of(section)[1]][0], " or the station's callsign" if section == "echolink" else ""))
    old = next((b for b in saved if b["id"] == num), None)
    if num and old is None:
        raise Refused("That button was removed meanwhile")
    if not num and len(saved) >= MOST:
        raise Refused("There are %d buttons already, and no more than that: remove one first" % MOST)
    title = _title(asked["title"])
    why = _link_why(v, section)
    if why:
        raise Refused(why)
    net = v["networks"][section]
    if goes(net) != asked["dest"]:
        raise Refused("%s was changed meanwhile, and goes to %s now: look at it and save again" % (title_of(section), goes(net)))
    target, call = _target(net, asked["target"])
    while not num or (old is None and any(b["id"] == num for b in saved)):
        num = secrets.token_hex(4)
    new = {"id": num, "title": title, "section": section, "dest": asked["dest"], "by": "number", "target": target, "call": call, "name": ""}
    return [new if b is old else b for b in saved] + ([] if old else [new]), num, new != old


def remove(saved, num):
    if not isinstance(num, str) or not any(b["id"] == num for b in saved):
        raise Refused("There is no such button (any more)")
    return [b for b in saved if b["id"] != num]


# ---- the file ------------------------------------------------------------------------------------------

def _sound(b):
    """Is this one as put() makes them? (Whether it can be used is another thing: _why().)"""
    if not isinstance(b, dict) or set(b) != set(FIELDS) or not all(type(b[k]) is t for k, t in FIELDS.items()):
        return False
    return (re.fullmatch(r"[0-9a-f]{8}", b["id"]) is not None and b["section"] in links.SECTIONS and b["by"] in ("number", LEGACY)
            and 0 <= b["target"] <= 0xFFFFFFFF and 0 < len(b["title"]) <= MAX_TITLE
            and all(len(b[k]) <= 1024 and (b[k] == "" or b[k].isprintable()) for k in ("title", "dest", "call", "name")))


def load(env):
    """(the buttons of this unit, is that all there is in the file)."""
    text = read_text(_path(env), MAX_FILE + 1)
    if not text:
        return [], not os.path.exists(_path(env))
    try:
        data = json.loads(text) if len(text) <= MAX_FILE else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("buttons"), list):
        return [], False
    out = []
    for b in data["buttons"]:
        if _sound(b) and len(out) < MOST and b["id"] not in [x["id"] for x in out]:
            out.append(b)
    return out, len(out) == len(data["buttons"])


def _path(env):
    return env.state_dir + "/buttons.json"


def _store(env, saved, whole):
    path = _path(env)
    if not whole:                       # something in it could not be read: it is kept, beside the new one
        os.replace(path, path + ".unreadable")
    os.makedirs(env.state_dir, mode=0o700, exist_ok=True)
    write_file(path, json.dumps({"v": 1, "buttons": saved}, indent=1, sort_keys=True, ensure_ascii=False) + "\n", 0o600)


# ---- what the controller asks --------------------------------------------------------------------------

def get(env):
    return view(links.read(env), load(env)[0])


def save(env, asked):
    """Make one or change one: ({"id", "saved"}, how many there are)."""
    saved, whole = load(env)
    new, num, changed = put(links.read(env), saved, asked)
    if changed:
        _store(env, new, whole)
    return {"id": num, "saved": int(changed)}, len(new)


def drop(env, num):
    saved, whole = load(env)
    new = remove(saved, num)
    _store(env, new, whole)
    return {"saved": 1}, len(new)
