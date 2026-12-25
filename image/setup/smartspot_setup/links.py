# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The links of the hotspot program, for the dashboard's Links tab behind the
setup pages: its network backends (SvxLink reflectors, BrandMeister, AllStar,
D-STAR, EchoLink, Fusion), the DTMF slot map, and the few lines of [node] that
go with them.

The links had aliases of their own, and most of them a linger_sec that nothing
read (how long a selection stays is the one of [node]). Both are retired: such
lines are read by nothing here any more, never written, and taken out of the
file once, with a copy of it kept first (retire.py).

The hotspot program has this itself (get_config, set_config on its control
port, src/control.c), behind a login of its own. The setup pages
have no such login and are given none. What is here does the same to the same
file, /etc/smartspotd/smartspotd.conf, for somebody who signed in with this
unit's setup code: the controller (daemon.py, root) reads and writes it, asked
by the pages through its socket. How the hotspot program, which reads its
configuration when it starts, comes to run on what was saved: apply.py.

The rules:

  what is shown    view(): the keys of the Links tab and no other, as the
                   hotspot program would read them (src/config.c: its
                   defaults, its older names for a key or a section, the last
                   line winning). A secret (auth_key, passphrase, password)
                   is shown as "***" when there is one and "" when not, never
                   as it is. Nothing of [control], [audio], [radio.*],
                   [vocoder], [gpio], [dtmf], [log].
  what is changed  change(): only KINDS' keys in LINK sections,
                   NODE's keys in [node] and the ten digits of [slots]; each
                   value of the kind its key has, within what the hotspot
                   program's own buffers hold. The line that counts is
                   rewritten where it is, with its comment; every other line
                   of the file stays byte for byte, the ones this does not
                   know included. A secret is only ever replaced by a new
                   one, never emptied, never read back.
  what is refused  everything else; a change of several keys that is not
                   right in all of them, as a whole; and a change after which
                   the hotspot program would refuse its configuration
                   (config_validate) when it would not have before.
"""
import os
import re

from .store import read_text, write_file
from .validate import Refused

MAX_FILE = 256 * 1024           # the configuration is a few KiB
MAX_SETS = 64                   # keys in one change
MAX_LINE = 480                  # the hotspot program reads lines of 511 bytes at most
INSTANCES = 10                  # [reflector]..[reflector10], [dstar]..[dstar10], [fusion]..[fusion10]
SECRETS = ("auth_key", "passphrase", "password")
STATE_DIRS = "/var/lib/smartspotd/"     # where a reflector's certificates may be kept

# kind -> (key, what kind of value, the hotspot program's default, its other names for the key)
KINDS = {
    "svxlink": (("name", "text:23", "", ()), ("domain", "host:127", "", ()), ("host", "hosts:255", "", ()), ("port", "port", 5300, ()),
                ("username", "call:31", "", ()), ("auth_mode", "auth", "cert", ()), ("auth_key", "secret:127", "", ()),
                ("default_tg", "uint", 0, ()), ("monitor_tgs", "tgs:255", "", ()), ("state_dir", "dir:255", "", ())),
    "brandmeister": (("enabled", "bool", False, ()), ("callsign", "call:31", "", ()), ("radio_id", "uint", 0, ()),
                     ("node", "uint", 0, ("node_id",)), ("passphrase", "secret:63", "", ()), ("master_host", "host:127", "", ()),
                     ("master_port", "port", 62031, ()), ("color_code", "int:0:15", 1, ()), ("slot", "int:1:2", 2, ()),
                     ("power", "int:0:99", 1, ()), ("description", "text:39", "", ()), ("url", "text:127", "", ()),
                     ("default_tg", "uint", 0, ()), ("monitor_tgs", "tgs:255", "", ()), ("tx_level", "int:0:400", 100, ())),
    "allstar": (("enabled", "bool", False, ()), ("node", "uint", 0, ()), ("callsign", "call:31", "", ()), ("password", "secret:63", "", ()),
                ("register_host", "host:127", "register.allstarlink.org", ()), ("register_port", "port", 4569, ()),
                ("bind_port", "port", 4569, ()), ("default_node", "uint", 0, ())),
    "dstar": (("enabled", "bool", False, ()), ("host", "host:127", "", ("dstar_host",)), ("port", "port", 30051, ("dstar_port",)),
              ("reflector", "refl:15", "DCS011", ("dstar_reflector",)), ("module", "letter", "B", ("dstar_module",)),
              ("local_module", "letter", "B", ("dstar_local_module",)), ("callsign", "call:31", "", ("dstar_callsign",)),
              ("my_suffix", "suffix:4", "RFGU", ("dstar_my_suffix",)), ("default_tg", "int:1:26", 2, ()),
              ("tx_level", "int:0:400", 100, ())),
    "echolink": (("enabled", "bool", False, ()), ("callsign", "call:31", "", ()), ("password", "secret:63", "", ()),
                 ("name", "text:31", "SmartSPOT", ()), ("description", "text:31", "", ("location",)),
                 ("directory_host", "host:127", "servers.echolink.org", ("host",)), ("directory_port", "port", 5200, ("port",)),
                 ("bind_port", "port", 5198, ()), ("allow_inbound", "bool", True, ()), ("default_call", "call:31", "", ())),
    "fusion": (("enabled", "bool", False, ()), ("host", "host:127", "", ()), ("port", "port", 42000, ()), ("callsign", "call:31", "", ()),
               ("name", "text:31", "", ()), ("default_tg", "room", "none", ()), ("monitor_tgs", "tgs:255", "", ()),
               ("tx_level", "int:0:400", 100, ())),
}
FIRST = {"reflector": {"domain": "be.svx.link", "state_dir": "/var/lib/smartspotd/pki"},      # what only the first of each has
         "dstar": {"host": "dcs011.xreflector.net"}, "fusion": {"host": "europelink.pa7lim.nl"}}
NODE = (("cert_email", "email:95", ""), ("sysop", "text:31", ""), ("location", "text:63", ""), ("latitude", "lat", ""), ("longitude", "lon", ""),
        ("locator", "locator", ""), ("linger_sec", "int:0:3600", 10))      # the last one: how long a selection stays in focus, on every link (src/engine.c)
NODE_KINDS = {key: what for key, what, _ in NODE}
SAID = {"node.linger_sec": "Delay before returning to monitoring (seconds)"}     # what a person knows a setting by, when its name says little
OTHER = {kind: {o: e[0] for e in entries for o in e[3]} for kind, entries in KINDS.items()}       # an older name -> the key
SLOT_DEFAULTS = {1: ("svxlink", 0), 2: ("brandmeister", 0), 3: ("allstar", 0), 4: ("svxlink2", 0)}
SLOT_NAMES = {"bm": "brandmeister", "asl": "allstar", "el": "echolink", "": "none"}


def _numbered(name, base):
    """0..9 when name is base, or base and a number from 1 (config_section_index); else None."""
    if not name.startswith(base):
        return None
    n = name[len(base):]
    if n == "":
        return 0
    if not n.isascii() or not n.isdigit() or len(n) > 6:
        return None
    return int(n) - 1 if 1 <= int(n) <= INSTANCES else None


def _nth(base, i):
    return base if i == 0 else "%s%d" % (base, i + 1)


def section_of(name):
    """(the one name of a section of the links, its kind) as the hotspot program takes the name; (None, None) for any other."""
    if name in ("brandmeister", "allstar", "echolink"):
        return name, name
    for base, to, kind in (("reflector", "reflector", "svxlink"), ("dstar", "dstar", "dstar"), ("fusion", "fusion", "fusion"),
                           ("ysf", "fusion", "fusion")):
        i = _numbered(name, base)
        if i is not None:
            return _nth(to, i), kind
    return None, None


SECTIONS = ([_nth("reflector", i) for i in range(INSTANCES)] + ["brandmeister", "allstar"] + [_nth("dstar", i) for i in range(INSTANCES)]
            + ["echolink"] + [_nth("fusion", i) for i in range(INSTANCES)])
SLOT_TARGETS = (["none"] + [_nth("svxlink", i) for i in range(INSTANCES)] + ["brandmeister", "allstar"]
                + [_nth("dstar", i) for i in range(INSTANCES)] + ["echolink"] + [_nth("fusion", i) for i in range(INSTANCES)])


# ---- reading, as the hotspot program does (config_load) ---------------------------------------------

def _value(rest):
    rest = rest.strip()
    for i, c in enumerate(rest):
        if c in "#;" and (i == 0 or rest[i - 1].isspace()):
            rest = rest[:i]
            break
    return rest.strip()


def _lines(text):
    """Of each line: (the section it is in or opens, its key or None, its value). The section is the one
    name of a section of the links, "node", "slots", or None for every other."""
    out, cur = [], None
    for line in text.split("\n"):
        s = line.strip()
        if not s or s[0] in "#;":
            out.append((cur, None, None))
            continue
        if s[0] == "[":
            name = s[1:s.index("]")].strip() if "]" in s else ""
            cur = name if name in ("node", "slots") else section_of(name)[0]
            out.append((cur, None, None))
            continue
        if "=" not in s:
            out.append((cur, None, None))
            continue
        k, rest = s.split("=", 1)
        out.append((cur, k.strip(), _value(rest)))
    return out


def _atoi(v):
    m = re.match(r"\s*([+-]?[0-9]{1,12})", v)
    return int(m.group(1)) if m else 0


def _bool(v, default):
    if v.lower() in ("true", "yes", "on") or v == "1":
        return True
    if v.lower() in ("false", "no", "off") or v == "0":
        return False
    return default


def _node(v, what, default):
    if v is None:
        return default
    return max(0, _atoi(v)) if what.startswith("int") else v


def _slot(v):
    """(target, priority) of a [slots] value (config_slot_parse); None for one that names nothing."""
    token = "".join(c for c in v if c != "+" and not c.isspace()).lower()
    token = SLOT_NAMES.get(token, token)
    for base, to in (("svxlink", "svxlink"), ("dstar", "dstar"), ("ds", "dstar"), ("fusion", "fusion"), ("ysf", "fusion")):
        i = _numbered(token, base)
        if i is not None and token not in ("none",):
            token = _nth(to, i)
            break
    return (token, min(v.count("+"), 9)) if token in SLOT_TARGETS else None


def view(text):
    """What the Links tab shows of the configuration: see the head of this file."""
    raw, node, slots = {s: {} for s in SECTIONS}, {}, dict(SLOT_DEFAULTS)
    for section, key, value in _lines(text):
        if key is None or section is None:
            continue
        if section == "node":
            node[key] = value
        elif section == "slots":
            if len(key) == 1 and key.isascii() and key.isdigit() and _slot(value):
                slots[int(key)] = _slot(value)
        else:
            raw[section][OTHER[section_of(section)[1]].get(key, key)] = value     # the line further down counts
    nets = {}
    for section in SECTIONS:
        kind = section_of(section)[1]
        obj = {"kind": kind}
        for key, what, default, _ in KINDS[kind]:       # these and no other: not an alias or linger_sec of before (retire.py)
            default = FIRST.get(section, {}).get(key, default)
            v = raw[section].get(key)
            if what.startswith("secret"):
                obj[key] = "***" if v else ""
            elif v is None:
                obj[key] = default
            elif what == "bool":
                obj[key] = _bool(v, default)
            elif what in ("port", "uint") or what.startswith("int"):
                obj[key] = max(0, _atoi(v)) if what == "uint" else _atoi(v)
            elif what == "auth":
                obj[key] = v.lower() if v.lower() in ("cert", "authkey") else default
            elif what == "letter":
                obj[key] = v[:1].upper()
            elif what == "room":
                obj[key] = "none" if v in ("none", "off", "park") else str(max(0, _atoi(v)))
            else:
                obj[key] = v
        if kind == "brandmeister" and obj["node"] == 0 and obj["radio_id"]:
            obj["node"] = obj["radio_id"] * 100 + 1
        nets[section] = obj
    return {"node": dict({"callsign": node.get("callsign", "")}, **{k: _node(node.get(k), what, default) for k, what, default in NODE}),
            "networks": nets,
            "slots": [{"slot": d, "target": slots.get(d, ("none", 0))[0], "priority": slots.get(d, ("none", 0))[1]} for d in range(10)]}


def _find(parsed, section, keys):
    """The number of the line that gives one of keys in section its value: the last one."""
    found = None
    for i, (sec, key, _) in enumerate(parsed):
        if sec == section and key in keys:
            found = i
    return found


def _effective(text, section, keys):
    parsed = _lines(text)
    i = _find(parsed, section, keys)
    return None if i is None else parsed[i][2]


# ---- values -------------------------------------------------------------------------------------------

def _plain(v, limit, what):
    """A value that can stand on a line of the file and comes back from it as it is."""
    if not isinstance(v, str):
        raise Refused("Bad request")
    if v != v.strip() or not all(c.isprintable() for c in v) or re.search(r"(^|\s)[#;]", v):
        raise Refused("%s: that cannot be written to the configuration (no #, ; or space at its start)" % what)
    if len(v.encode("utf-8")) > limit:
        raise Refused("%s: too long (%d at most)" % (what, limit))
    return v


def _number(v, lo, hi, what):
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,10}", v) or not lo <= int(v) <= hi:
        raise Refused("%s: a number from %d to %d" % (what, lo, hi))
    return str(int(v))


def _check(what, v, name):
    """The value as it is written, or Refused."""
    kind, _, arg = what.partition(":")
    if kind == "bool":
        if v not in ("true", "false"):
            raise Refused("%s: true or false" % name)
        return v
    if kind == "port":
        return _number(v, 1, 65535, name)
    if kind == "uint":
        return _number(v, 0, 0xFFFFFFFF, name)
    if kind == "int":
        lo, hi = arg.split(":")
        return _number(v, int(lo), int(hi), name)
    if kind == "auth":
        if v not in ("cert", "authkey"):
            raise Refused("%s: cert or authkey" % name)
        return v
    if kind == "letter":
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z]", v):
            raise Refused("%s: one letter" % name)
        return v.upper()
    if kind == "room":
        return v if v == "none" else _number(v, 0, 0xFFFFFFFF, name + " (or none)")
    if kind == "lat" or kind == "lon":
        top = 90 if kind == "lat" else 180
        if v != "" and (not isinstance(v, str) or not re.fullmatch(r"-?[0-9]{1,3}(\.[0-9]{1,12})?", v) or abs(float(v)) > top):
            raise Refused("%s: degrees as a number, -%d to %d" % (name, top, top))
        return v
    if kind == "locator":
        if v != "" and (not isinstance(v, str) or not re.fullmatch(r"[A-Ra-r]{2}[0-9]{2}([A-Xa-x]{2})?", v)):
            raise Refused("%s: a locator such as JO11KA" % name)
        return v
    v = _plain(v, int(arg), name)
    if kind == "secret":
        if v == "" or v == "***":
            raise Refused("%s: give the new one, or leave it out to keep the one there is" % name)
        return v
    rules = {"host": r"([A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?)?", "hosts": r"([A-Za-z0-9][A-Za-z0-9._:-]*(, ?[A-Za-z0-9][A-Za-z0-9._:-]*)*)?",
             "call": r"[A-Za-z0-9/*-]*", "tgs": r"[0-9+, ]*", "refl": r"[A-Za-z0-9 ]*", "suffix": r"[A-Za-z0-9]*",
             "email": r"([A-Za-z0-9._%+-]+@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?)?",
             "dir": r"(%s[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*)?" % re.escape(STATE_DIRS), "text": r".*"}
    if not re.fullmatch(rules[kind], v):
        hint = {"dir": "a directory under " + STATE_DIRS, "host": "a host name or an address", "hosts": "host names or addresses",
                "call": "a callsign", "tgs": "talkgroup numbers with commas (and + marks)", "email": "an e-mail address"}.get(kind, "not that")
        raise Refused("%s: %s" % (name, hint))
    return v


def _wanted(sets):
    """[(section, (key and its other names), the value as written, "section.key")] of a change that is asked."""
    if not isinstance(sets, list) or len(sets) > MAX_SETS:
        raise Refused("Bad request")
    out, seen = [], set()
    for s in sets:
        if not isinstance(s, dict) or sorted(s) != ["key", "section", "value"] or not all(isinstance(x, str) for x in s.values()):
            raise Refused("Bad request")
        section, key, value = s["section"], s["key"], s["value"]
        name = "%s.%s" % (section, key)
        if section == "node":
            what = NODE_KINDS.get(key)
            keys = (key,)
        elif section == "slots":
            what, keys = ("slot" if len(key) == 1 and key.isascii() and key.isdigit() else None), (key,)
        else:
            kind = section_of(section)[1] if section in SECTIONS else None
            entry = [e for e in KINDS.get(kind, ()) if e[0] == key]
            what, keys = (entry[0][1], (key,) + entry[0][3]) if entry else (None, None)
        if what is None:
            raise Refused("That is not a setting of the links (%s)" % re.sub(r"[^A-Za-z0-9_.]", "?", name)[:48])
        if name in seen:
            raise Refused("Bad request")
        seen.add(name)
        if what == "slot":
            got = _slot(value) if isinstance(value, str) and re.fullmatch(r"[a-z0-9]{1,16} ?\+{0,9}", value) else None
            if not got or value.count("+") > 9:
                raise Refused("%s: one of the links (or none), with up to nine + marks" % name)
            value = got[0] + "+" * got[1]
        else:
            value = _check(what, value, SAID.get(name, name))
        out.append((section, keys, value, name))
    return out


def problems(v):
    """Why the hotspot program would refuse this configuration of its links (config_validate), as a set of words."""
    out, nets = set(), v["networks"]
    for i in range(INSTANCES):
        name = _nth("reflector", i)
        r = nets[name]
        if not r["domain"] and not r["host"]:
            if i == 0:
                out.add("the first reflector needs a domain or a host")
            continue
        if not 1 <= r["port"] <= 65535:
            out.add("%s: its port" % name)
        if r["auth_mode"] == "authkey" and not r["auth_key"]:
            out.add("%s: auth mode authkey needs an auth key" % name)
        if i and r["auth_mode"] == "cert" and not r["state_dir"]:
            out.add("%s: auth mode cert needs a state dir of its own (under %s)" % (name, STATE_DIRS))
    bm = nets["brandmeister"]
    if bm["enabled"] and not bm["radio_id"]:
        out.add("brandmeister: enabled needs a radio id")
    if bm["enabled"] and not bm["default_tg"]:
        out.add("brandmeister: enabled needs a default talkgroup")
    return out


# ---- writing ------------------------------------------------------------------------------------------

def _rewrite(line, value):
    """line with its value replaced: the key, the spaces and the comment behind it stay where they are."""
    m = re.match(r"(\s*[^=]*=)([ \t]*)(.*)$", line)
    rest, comment = m.group(3), ""
    for j, c in enumerate(rest):
        if c in "#;" and (j == 0 or rest[j - 1].isspace()):
            old = rest[:j]
            comment = " " * (max(1, len(old) - len(value)) if old.strip() or j else 1) + rest[j:]
            break
    return m.group(1) + (m.group(2) or " ") + value + comment


def _headers(text):
    """Line numbers of the headers of each section of the links, node and slots: {section: [numbers]}."""
    out = {}
    for i, line in enumerate(text.split("\n")):
        s = line.strip()
        if s[:1] == "[":
            name = s[1:s.index("]")].strip() if "]" in s else ""
            sec = name if name in ("node", "slots") else section_of(name)[0]
            if sec:
                out.setdefault(sec, []).append(i)
    return out


def _kind_of(section, key):
    """What kind of value key of section has (the key is one of the links': _wanted() saw to that)."""
    if section == "node":
        return NODE_KINDS[key]
    if section == "slots":
        return "slot"
    return [e[1] for e in KINDS[section_of(section)[1]] if e[0] == key][0]


def _shown(v, section, key, value=None):
    """What view() v shows for that key; with value: value as view() would show it."""
    what = _kind_of(section, key)
    if value is not None:
        if what == "bool":
            return value == "true"
        return int(value) if what in ("port", "uint") or what.startswith("int") else value
    if section == "node":
        return v["node"][key]
    if section == "slots":
        return v["slots"][int(key)]["target"] + "+" * v["slots"][int(key)]["priority"]
    return v["networks"][section][key]


def _text_file(text):
    if "\r" in text or "\x00" in text or "\ufffd" in text:
        raise Refused("The configuration on this unit is not a text file as the setup pages can change it")


def _append(lines, section, new):
    """A section that is not in the file yet, at its end."""
    if lines and lines[-1] == "":
        lines.pop()
    lines += ["", "[%s]" % section] + new + [""]


def change(text, sets):
    """(the configuration with these keys set, ["section.key", ...] of the ones that were not so already).
    All of it or Refused."""
    wanted = _wanted(sets)
    _text_file(text)
    before = view(text)
    lines, names = text.split("\n"), []
    for section, keys, value, name in wanted:
        secret = _kind_of(section, keys[0]).startswith("secret")
        if (_effective("\n".join(lines), section, keys) == value if secret
                else _shown(before, section, keys[0]) == _shown(None, section, keys[0], value)):
            continue                                        # it is so already (or the hotspot program's default is)
        i = _find(_lines("\n".join(lines)), section, keys)
        if i is not None:
            lines[i] = _rewrite(lines[i], value)
        else:
            heads = _headers("\n".join(lines)).get(section)
            if heads:
                i = heads[-1] + 1
                lines.insert(i, "%s = %s" % (keys[0], value))
            else:
                _append(lines, section, ["%s = %s" % (keys[0], value)])
                i = len(lines) - 2
        if len(lines[i].encode("utf-8")) > MAX_LINE:
            raise Refused("%s: too long" % name)
        names.append(name)
    new = "\n".join(lines)
    for section, keys, value, name in wanted:               # never leave a file that reads differently from what was asked
        if name in names and _effective(new, section, keys) != value:
            raise Refused("The configuration did not take %s" % name)
    worse = problems(view(new)) - problems(before)
    if worse:
        raise Refused("The hotspot program would not start with that: " + "; ".join(sorted(worse)))
    return new, names


# ---- the file -----------------------------------------------------------------------------------------

def _load(env):
    path = env.node_conf
    try:
        size = os.stat(path).st_size
    except OSError:
        size = -1
    text = read_text(path, MAX_FILE + 1) if 0 < size <= MAX_FILE else ""
    if not text:
        raise Refused("There is no configuration of the hotspot program on this unit that the setup pages can read")
    return path, text


def put(env, path, new):
    st = os.stat(path)                  # the file keeps its owner, group and mode: the hotspot program reads it as its own user
    write_file(path, new, st.st_mode & 0o7777, None if env.test else st.st_uid, None if env.test else st.st_gid)


def read(env):
    return view(_load(env)[1])


def _store(env, path, _old, new):
    put(env, path, new)


def save(env, sets, store=_store):
    """Write a change of settings; the names of what was changed (never a value). Only when there is something to
    change: store(env, path, the text as it was, the new one)."""
    if not sets:
        raise Refused("Bad request")
    path, old = _load(env)
    new, names = change(old, sets)
    if names:
        store(env, path, old, new)
    return names
