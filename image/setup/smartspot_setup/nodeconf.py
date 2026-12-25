# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The one thing the setup has to say to smartspotd itself: the callsign.

/etc/smartspotd/smartspotd.conf is the daemon's own file, with its own
comments. A value is changed on its line and everything else stays as it is,
comments behind the value included. The rules for reading are the daemon's
(src/config.c): '[section]', 'key = value', a '#' or ';' starts a comment at
the start of a value or after white space.

The image comes with the callsign N0CALL, which the daemon refuses. Until
somebody gives a real one, the daemon is not started at all (smartspot-ready,
the ExecCondition of smartspotd.service in the image): a unit that has not
been set up does not transmit, and does not start over and over.
"""
import os
import re

from .store import read_text, write_file
from .validate import Refused
from . import validate

PLACEHOLDER = "N0CALL"


def _value(rest):
    """The value of what follows '=': the daemon's strip_inline_comment() and trim()."""
    rest = rest.strip()
    for i, c in enumerate(rest):
        if c in "#;" and (i == 0 or rest[i - 1].isspace()):
            rest = rest[:i]
            break
    return rest.strip()


def get_key(text, section, key):
    """The value of key in [section]; None when it is not there."""
    cur = None
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]\s*([#;].*)?", s)
        if m:
            cur = m.group(1).strip()
            continue
        if cur == section and "=" in s:
            k, rest = s.split("=", 1)
            if k.strip() == key:
                return _value(rest)
    return None


def set_key(text, section, key, value):
    """The text with key = value in [section]: on the line it has, else as a new line."""
    if "\n" in value or "\r" in value or re.search(r"(^|\s)[#;]", value):
        raise Refused("That value cannot be written to the configuration")
    lines = text.splitlines()
    cur, header, done = None, None, False
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]\s*([#;].*)?", s)
        if m:
            cur = m.group(1).strip()
            if cur == section and header is None:
                header = i
            continue
        if cur == section and "=" in s:
            m = re.match(r"(\s*%s\s*=)([ \t]*)(.*)$" % re.escape(key), line)
            if not m:
                continue
            rest = m.group(3)
            comment = ""
            for j, c in enumerate(rest):
                if c in "#;" and (j == 0 or rest[j - 1].isspace()):
                    old = rest[:j]
                    # keep the comment where it was, as far as the new value leaves room
                    pad = max(1, len(old) - len(value)) if old.strip() or j else 1
                    comment = " " * pad + rest[j:]
                    break
            lines[i] = m.group(1) + (m.group(2) or " ") + value + comment
            done = True
            break
    if not done:
        new = "%s = %s" % (key, value)
        if header is None:
            lines += ["", "[%s]" % section, new]
        else:
            lines.insert(header + 1, new)
    return "\n".join(lines) + "\n"


def callsign(env):
    """The callsign in the daemon's configuration; '' when there is none to speak of."""
    v = get_key(read_text(env.node_conf), "node", "callsign") or ""
    return "" if v.upper() == PLACEHOLDER else v


def ready(env):
    return bool(callsign(env))


def set_callsign(env, text):
    """Write the callsign. The file keeps its owner, group and mode: the daemon
    reads it, and the dashboard writes to it, as the user smartspot."""
    call = validate.callsign(text)
    path = env.node_conf
    old = read_text(path, 1 << 20)
    if not old:
        raise Refused("There is no %s on this box" % path.replace(env.root, "", 1))
    new = set_key(old, "node", "callsign", call)
    if (get_key(old, "node", "sysop") or "").upper() in ("", PLACEHOLDER):
        new = set_key(new, "node", "sysop", call.split("-")[0])
    if get_key(new, "node", "callsign") != call:
        raise Refused("The configuration did not take the callsign")       # never leave a file that reads differently
    st = os.stat(path)
    write_file(path, new, st.st_mode & 0o7777, None if env.test else st.st_uid, None if env.test else st.st_gid)
    return call
