# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""All the settings of a unit in one file, and back from it: System -> Backup and restore. The pages' side of it
is backuppage.py; they cannot read any of this themselves and ask the controller for it (daemon.py, root).

The file is text. Its first line says what it is and in which format (HEAD, FORMAT); the rest is one JSON object
with the members of MEMBERS, all of them and no other:

    smartspotd.conf     the configuration of the hotspot, line by line: the station, the links with their
                        passwords and digits, the channel, the levels, the CTCSS rows. Links, Radio and CTCSS
                        on the dashboard all keep what they set there
    buttons             the buttons of the dashboard (buttons.py)
    capture_pct         the receive level that the hotspot program found itself (#09#) on the boards where it
                        does that; null when there is none. It counts before the one in the configuration
    hostname, country, ssh_keys, setup_code, setup_passphrase, address_lookup, wifi
                        what the System page keeps besides, and the Links tab's address lookup. wifi: the networks
                        that were given on these pages, each with its passphrase
    made                when it was made, by the clock of the unit

None of them is a path, so a file cannot say where something is to be put; and a directory that the configuration
names for a reflector has to be one the Links tab would take.

NOT IN IT, because a restore on another card or another unit would copy who that unit is, or would be about
something that is no setting: logs, the installed software and the operating system, Tailscale's keys, the
certificates of the reflectors, private HTTPS, the name of the setup network, what is muted or locked just now.
A Wi-Fi network that was set up another way (Raspberry Pi Imager, nmcli) or changed by hand since is left out,
as are SSH keys that these pages would not have added: a restore leaves those alone.

LINES THAT STAY THIS UNIT'S OWN (OWN): the main use of a backup is a new SD card, perhaps for another board. So the
lines of the configuration that say which sound card, GPIO lines, DV stick, vocoder and voice there are, and how
the dashboard gets in, are in the file and are never taken from it (settle()): the ones of the unit it is restored on
stay. That is also why no file can name a program for this unit to run or a library to load.

HOW A RESTORE GOES. Everything is looked through first, and the hotspot program is asked whether it would start with
that configuration; whatever is not right is refused before anything was written. Then the settings there are
now are written down, in the same format, for root only (BEFORE: one generation, for "Put back", which is a
restore of that file). Then the parts, one after the other (PARTS), each the way its own page does it. When one
fails, all of them are put back. When the power goes in between, the note of the restore says that it was not
done, and BEFORE has all that was there: that one is kept until a restore has come to its end.

What is as it should be already is not touched, and the Wi-Fi network that the unit is on now stays as it is
whatever the file says: without it nobody could reach the unit. Nothing is stopped, started or restarted here: the
hotspot program hears of its configuration as after any other save (apply.py).

No value of the file is in a log line or in what the pages are told, but for the file itself, for its owner.
"""
import base64
import json
import os
import re
import time

from . import blob, buttons, links, nodeconf, sshkeys, unitname, update, validate
from .netctl import MAX_NETWORKS
from .power import BOOT
from .store import read_text, write_file
from .validate import Refused, clean

HEAD, FORMAT = "SmartSPOT settings backup, format ", 1
MAX_FILE = 512 * 1024           # bytes. The configuration is a few tens of KiB, and may be links.MAX_FILE
BEFORE = "settings-before.txt"  # in the state directory: the settings from before the last restore
CHECKED = "restore.conf"        # in the run directory, for the moment it takes to ask the hotspot program about it
STAND_IN = "N0CHECK"            # the callsign for that moment, when the file is of a unit that had none yet

SPACE = " \t\n\v\f\r"           # what the hotspot program takes for white space (isspace()); Python's own idea of it is wider
LINE, SECTION = 510, 63         # bytes of a line, and of a section's name, that it reads as one (config_load)

# (sections, keys) that stay this unit's own
OWN = (("vocoder|gpio|control", ".*"),
       ("audio", "alsa_device|tts_cmd|ti_output_max"),
       ("radio[.].*", "serial_port|audio_channel|(ptt|cos)_(line|active_low)"),
       ("brandmeister", "ambe_device|ambe_baud|user_db(_url|_refresh_days)?"),
       ("(dstar|fusion|ysf)[0-9]*", "ambe_device|ambe_baud"))
# where on the dashboard the rest is found; what is in none of these is only in the file
TABS = (("node|slots|(reflector|dstar|fusion|ysf)[0-9]*|brandmeister|allstar|echolink", "Links"), ("radio[.].*|audio|tx", "Radio"),
        ("ctcss|subaudio", "CTCSS"))
LEVEL = re.compile(re.escape(links.STATE_DIRS) + "[^/]+/?")      # certificates there: the level is kept beside them (util_state_path() in src/util.c)

NOT_ONE = "That is not a SmartSPOT settings backup"
DAMAGED = "That settings backup is damaged or was changed: it is not as a unit writes one"
NOT_HERE = "There are no settings from before a restore on this unit (any more)"


# ---- the configuration of the hotspot, read as the hotspot program reads it (config_load in src/config.c) ----------------

def _value(rest):
    v = rest.strip(SPACE)
    m = re.search(r"(?:^|(?<=[ \t\n\v\f\r]))[#;]", v)
    return (v[:m.start()] if m else v).strip(SPACE)


def scan(text, strict=True):
    """Of each line (the section it is in or opens, its key or None, its value). A line that the hotspot program would stop at,
    or would not read as one line: Refused, or (not strict) one that sets nothing."""
    out, section = [], ""
    for n, line in enumerate(text.split("\n"), 1):
        s, key, value, good = line.strip(SPACE), None, "", len(line.encode("utf-8")) <= LINE
        if s[:1] == "[":
            section = s[1:].split("]")[0].strip(SPACE)
            good = good and "]" in s and len(section.encode("utf-8")) <= SECTION
        elif s and s[0] not in "#;":
            left, sign, rest = s.partition("=")
            key, value = left.strip(SPACE), _value(rest)
            good = good and bool(sign and section)
        if strict and not good:
            raise Refused("The hotspot's configuration in that file is not right at its line %d" % n)
        out.append((section, key if good else None, value))
    return out


def _one(section):
    """The one name of a section that has several: [ysf2] is [fusion2], [dstar1] is [dstar]."""
    m = re.fullmatch(r"(reflector|dstar|fusion|ysf)([0-9]{0,9})", section)
    if not m:
        return section
    n = int(m.group(2) or 1)
    return m.group(1).replace("ysf", "fusion") + ("" if n == 1 else str(n))


def _among(table, section, key=None):
    return next((row[1] for row in table if re.fullmatch(row[0], section) and (key is None or re.fullmatch(row[1], key))), None)


def _radios(parsed):
    """The radios of a configuration, in their order; one of that name when it says nothing of any."""
    return list(dict.fromkeys(s for s, key, _ in parsed if key is not None and s.startswith("radio."))) or ["radio.main"]


def _values(text):
    return {(_one(s), key): value for s, key, value in scan(text, False) if key is not None}


def settle(theirs, mine, strict=True):
    """(the configuration theirs, with the lines that are a unit's own as mine has them; is any of those another one there)."""
    got, have = scan(theirs, strict), scan(mine, False)
    names, ours = _radios(got), _radios(have)
    spare = [r for r in names if r not in ours]
    radio = {r: r if r in names else spare.pop(0) if spare else None for r in ours}       # by name, else in their order
    keep, there = {}, {}                                    # {(section, key): its lines}, of this unit and of the file
    for to, parsed, text in ((keep, have, mine), (there, got, theirs)):
        for (section, key, _), line in zip(parsed, text.split("\n")):
            if key is not None and _among(OWN, section, key):
                section = radio.get(section) if to is keep and section in radio else _one(section)
                if section is not None:                     # (a radio that the file does not have)
                    to.setdefault((section, key), []).append(line)
    if keep == there:
        return theirs, False
    out = []
    for (section, key, _), line in zip(got, theirs.split("\n")):
        out += [line] if key is None or not _among(OWN, section, key) else keep.pop((_one(section), key), [])
    for (section, key), its in reversed(list(keep.items())):        # what the file says nothing of
        heads = [i for i, line in enumerate(out) if line.strip(SPACE)[:1] == "[" and _one(scan(line, False)[0][0]) == section]
        if heads:
            out[heads[-1] + 1:heads[-1] + 1] = its
        else:
            out = (out[:-1] if out[-1] == "" else out) + ["", "[%s]" % section] + its + [""]
    a, b = ({k: v for k, v in _values(t).items() if _among(OWN, *k)} for t in ("\n".join(out), theirs))
    return "\n".join(out), a != b


# ---- the file --------------------------------------------------------------------------------------------------------------------

def _as_is(check, empty=False):
    """A text that check() takes as it stands (it raises Refused for one that it does not take at all)."""
    return lambda v: isinstance(v, str) and (v == "" if empty and v == "" else check(v) == v)


def _all(v, most, one):
    return isinstance(v, list) and len(v) <= most and all(one(x) for x in v)


def _key(line):
    """The line of an SSH key as these pages write it; "" for a line that they would not have added."""
    try:
        return sshkeys.new_key(line)[1]
    except Refused:
        return ""


def _net(n):
    kinds = {"ssid": str, "passphrase": str, "security": str, "hidden": bool, "keep": bool, "joined": bool}
    return (isinstance(n, dict) and {k: type(x) for k, x in n.items()} == kinds and bool(validate.ssid(n["ssid"]))
            and n["security"] in ("open", "wpa", "sae") and (n["security"] == "open") == (n["passphrase"] == "")
            and (n["passphrase"] == "" or validate.passphrase(n["passphrase"]) == n["passphrase"]))


def _conf(v):
    text = "\n".join(v) if _all(v, links.MAX_FILE, lambda x: isinstance(x, str) and "\n" not in x) else ""
    return bool(text.strip()) and len(text.encode("utf-8")) <= links.MAX_FILE and not re.search("[\r\0\ufffd]", text)


# member -> (what a person calls it, can it be the one of a unit)
MEMBERS = {
    "made": ("the date", lambda v: type(v) is int and 0 <= v < 1 << 40),
    "hostname": ("the hostname", _as_is(validate.hostname, True)),
    "country": ("the country", _as_is(validate.country, True)),
    "ssh_keys": ("the SSH keys", lambda v: _all(v, MAX_FILE, lambda k: isinstance(k, str) and _key(k) == k != "") and len(set(v)) == len(v)),
    "buttons": ("the buttons", lambda v: _all(v, buttons.MOST, buttons._sound) and len({b["id"] for b in v}) == len(v)),      # pylint: disable=protected-access
    "capture_pct": ("the receive level", lambda v: v is None or type(v) is int and 0 <= v <= 100),
    "setup_code": ("the setup code", _as_is(validate.setup_code)),
    "setup_passphrase": ("the passphrase of the setup network", _as_is(validate.setup_passphrase)),
    "address_lookup": ("the address lookup", lambda v: isinstance(v, bool)),
    "wifi": ("the Wi-Fi networks", lambda v: _all(v, MAX_NETWORKS, _net) and len({n["ssid"] for n in v}) == len(v)),
    "smartspotd.conf": ("the hotspot's configuration", _conf),
}
PARTS = [m for m in MEMBERS if m != "made"]     # and in this order they are restored: first what may still be refused, last what the hotspot program hears of


def write(settings):
    """The file with these settings, as bytes."""
    data = ("%s%d\n%s\n" % (HEAD, FORMAT, json.dumps(settings, indent=1, sort_keys=True, ensure_ascii=False))).encode("utf-8")
    if len(data) > MAX_FILE:
        raise Refused("The settings of this unit are larger than a settings backup can be (%d KiB)" % (MAX_FILE // 1024))
    return data


def _once(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a member that is there twice")
    return dict(pairs)


def read(data):
    """The settings in a file, each of them one that a unit could have; Refused for any other file. Writes nothing."""
    if len(data) > MAX_FILE:
        raise Refused("That file is larger than a SmartSPOT settings backup can be (%d KiB)" % (MAX_FILE // 1024))
    try:
        head, _, body = data.decode("utf-8-sig").partition("\n")        # (an editor may have put its mark before it)
    except UnicodeDecodeError:
        raise Refused(NOT_ONE) from None
    m = re.fullmatch(re.escape(HEAD) + r"([1-9][0-9]{0,5})\r?", head)
    if not m:
        raise Refused(NOT_ONE)
    if int(m.group(1)) != FORMAT:
        raise Refused("That is a SmartSPOT settings backup of format %d, and the software of this unit reads format %d" % (int(m.group(1)), FORMAT))
    try:
        settings = json.loads(body, object_pairs_hook=_once)
        json.dumps(settings, ensure_ascii=False).encode("utf-8")        # (half of a surrogate pair, which JSON can say, is in no file)
    except (ValueError, RecursionError):
        raise Refused(DAMAGED) from None
    if not isinstance(settings, dict) or set(settings) != set(MEMBERS):
        raise Refused("That settings backup has something in it that is not one of the settings of a unit, or one of them is not there")
    for name, (called, good) in MEMBERS.items():
        why = ""
        try:
            fine = good(settings[name])
        except Refused as e:                    # (its text never repeats what was given)
            fine, why = False, ". %s" % e
        except (ValueError, TypeError):
            fine = False
        if not fine:
            raise Refused("In that settings backup %s cannot be the one of a unit%s" % (called, why))
    return settings


# ---- of this unit ----------------------------------------------------------------------------------------------------------------

class Backup:
    """used: gives the uuids of the Wi-Fi networks that the unit is on or is joining."""

    def __init__(self, env, state, net, apply, clock, log, used):
        self.env, self.state, self.net, self.apply, self.clock, self.log, self.used = env, state, net, apply, clock, log, used
        self.kept = env.state_dir + "/" + BEFORE
        self.name = None                        # what unitname.rename() said of a new hostname
        self.parts = {"hostname": self._hostname, "country": self._country, "ssh_keys": self._ssh_keys, "buttons": self._buttons,
                      "capture_pct": self._level, "setup_code": self._setup_code, "setup_passphrase": self._setup_passphrase,
                      "address_lookup": self._lookup, "wifi": self._wifi, "smartspotd.conf": self._hotspot}

    def _conf(self):
        path, text = links._load(self.env)              # pylint: disable=protected-access
        links._text_file(text)                          # pylint: disable=protected-access
        return path, text

    def _once_given(self):
        """The two that a unit may not have, and that no page can take away again: settings that have none ("") leave them as they are."""
        return {"hostname": unitname.current(self.env), "country": self.state.get("country") or ""}

    def have(self):
        """Every setting there is now, as a file has them."""
        text = self._conf()[1]
        return dict(self._once_given(), **{
            "made": int(time.time()), "ssh_keys": list(dict.fromkeys(k for k in map(_key, self._ssh_lines()) if k)), "buttons": buttons.load(self.env)[0],
            "capture_pct": self._level_now(text)[1], "setup_code": self.net.claim, "setup_passphrase": self.net.ident["psk"],
            "address_lookup": self.state.get("osm_lookup") is True, "wifi": [n for _, n in self.net.kept()], "smartspotd.conf": text.split("\n")})

    # ---- the parts: each says how it is not as wanted, None when it is; and with do makes it so ----------------------------------

    def _hostname(self, want, do):
        name = want["hostname"]
        if name in ("", unitname.current(self.env)):
            return None
        unitname.check(name)
        if do:
            self.name = unitname.rename(self.env, name, self.log)
            self.net.follow_name(self.clock())
        return True

    def _country(self, want, do):
        cc = self.net.country_code(want["country"])
        if cc in ("", self.state.get("country")):
            return None
        if do:
            self.net.set_country(cc)
        return True

    def _ssh_lines(self):
        name, home, uid, gid = sshkeys.ssh_user(self.env)
        return sshkeys.as_user(self.env, uid, gid, lambda: sshkeys.keys_read(home)) if name else []

    def _ssh_keys(self, want, do):
        name, home, uid, gid = sshkeys.ssh_user(self.env)
        if not name:
            return None
        lines = self._ssh_lines()
        have = [_key(line) for line in lines]
        put = [k for k in want["ssh_keys"] if k not in have]
        new = [line for line, k in zip(lines, have) if not k or k in want["ssh_keys"]] + put
        if new == lines:
            return None
        if do:
            sshkeys.as_user(self.env, uid, gid, lambda: sshkeys.keys_write(home, new))
            if put:
                sshkeys.enable_server(self.env)
        return {"put": len(put), "drop": len(lines) + len(put) - len(new), "first": bool(put) and not any(map(sshkeys.parse_line, lines))}

    def _buttons(self, want, do):
        now, whole = buttons.load(self.env)
        if now == want["buttons"]:
            return None
        if do:
            buttons._store(self.env, want["buttons"], whole)        # pylint: disable=protected-access
        return {"now": len(now), "then": len(want["buttons"])}

    def _level_now(self, text):
        """(where the hotspot program keeps the receive level it found when it runs on this configuration, that level or None)."""
        at = links.view(text)["networks"]["reflector"]["state_dir"]
        if not LEVEL.fullmatch(at) or ".." in at:               # certificates somewhere else than on any card: then it is left alone
            return "", None
        path = self.env.p(links.STATE_DIRS + "capture_pct")
        m = re.fullmatch(r"([0-9]{1,3})\s*", read_text(path, 16))
        return path, int(m.group(1)) if m and int(m.group(1)) <= 100 else None

    def _level(self, want, do):
        path, now = self._level_now("\n".join(want["smartspotd.conf"]))
        level = want["capture_pct"]
        if not path or now == level:
            return None
        if do:
            _remove(path if level is None else path + ".new")
            if level is not None:
                os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)       # a new card, on which the program never ran
                self._put(path, "%d\n" % level)
        return True

    def _put(self, path, text):
        """A file in the directory of the hotspot program's user: nothing that lies there is written into, or followed."""
        st = os.stat(os.path.dirname(path))
        fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            if not self.env.test:
                os.fchown(fd, st.st_uid, st.st_gid)
            os.write(fd, text.encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(path + ".new", path)

    def _setup_code(self, want, do):
        if want["setup_code"] == self.net.claim == self.state.get("claim"):
            return None
        if do:
            self.net.set_claim(want["setup_code"])
        return True

    def _setup_passphrase(self, want, do):
        if want["setup_passphrase"] == self.net.ident["psk"] == (self.state.get("ap") or {}).get("psk"):
            return None
        if do:
            self.net.set_ap_passphrase(want["setup_passphrase"])
        return True

    def _lookup(self, want, do):
        on = want["address_lookup"]
        if on == (self.state.get("osm_lookup") is True) or self.net.geocoder()[1] == "conf":
            return None
        if do:
            self.net.set_osm_lookup(on, self.clock())
        return "on" if on else "off"

    def _wifi(self, want, do):
        put, drop, _ = self.net.wifi_news(want["wifi"], self.used())
        if not put and not drop:
            return None
        there = sum(1 for p in self.net.profiles().values() if p.get("ours"))
        if there - len(drop) + sum(1 for uuid, _ in put if not uuid) > MAX_NETWORKS:
            raise Refused("With the Wi-Fi networks of that file this unit would have more than %d: forget one first" % MAX_NETWORKS)
        if do:
            self.net.wifi_change(put, drop)
        return {"put": len(put), "drop": [n["ssid"] for _, n in drop]}

    def _hotspot(self, want, do):
        path, old = self._conf()
        new = "\n".join(want["smartspotd.conf"])
        if new == old:
            return None
        if do:
            self.apply.store(self.env, path, old, new)
        a, b = _values(old), _values(new)
        other = [k for k in {**a, **b} if a.get(k) != b.get(k) and k != ("node", "callsign")]
        tabs = {_among(TABS, section) or "" for section, _ in other}
        return {"callsign": a.get(("node", "callsign")) != b.get(("node", "callsign")), "tabs": [t for t in ("Links", "Radio", "CTCSS", "") if t in tabs]}

    # ---- what a file would change ------------------------------------------------------------------------------------------------

    def _fits(self, text, mine):
        """Refused when the hotspot program would not run with this configuration, or when a directory it names is not one for it."""
        used = [v for (s, key), v in _values(mine).items() if key == "state_dir"]
        for section, key, value in scan(text):
            if key == "state_dir" and re.fullmatch("reflector[0-9]*", section) and value not in used:
                links._check("dir:255", value, "In that settings backup, the directory for the certificates of [%s]" % section)      # pylint: disable=protected-access
        if _values(text).get(("node", "callsign"), "").upper() in ("", nodeconf.PLACEHOLDER):
            text += "\n[node]\ncallsign = %s\n" % STAND_IN          # nobody gave one yet; whether the rest is right can be told all the same
        env, program, path = self.env, self.env.p(blob.PREFIX + "/" + blob.PROGRAM), self.env.run_dir + "/" + CHECKED
        try:
            write_file(path, text, 0o640, None, None if env.test else os.stat(env.node_conf).st_gid)
            version, starts = update.says(env, program, path, update.ITS_USER)
        finally:
            for name in (path, path + ".new"):
                _remove(name)
        if not starts and (version or update.says(env, program, env.node_conf, update.ITS_USER)[0]):       # what it says about it is not repeated: it may quote
            raise Refused("The hotspot program of this unit would not start with the configuration in that file")

    def _plan(self, want, mine):
        """(want, with this unit's own lines in it; {part: how it is not as wanted}; what of it stays as it is here). mine: is it what this unit
        kept itself? Refused when it cannot be restored; nothing is written either way."""
        busy = update.under_way(self.env)
        if busy:
            raise Refused(update.BUSY[busy])
        now, text = self._conf()[1], "\n".join(want["smartspotd.conf"])
        text, own = settle(text, now, not mine) if text != now else (now, False)
        if text != now and not mine:
            self._fits(text, now)
        want = dict(want, **{"smartspotd.conf": text.split("\n")})
        news = {name: how for name, how in ((name, self.parts[name](want, False)) for name in PARTS) if how}
        if self._cut():
            news["cut"] = True                  # with this one that is over, also when nothing else is different any more
        stays = {"own": own, "none": [MEMBERS[name][0] for name, now in self._once_given().items() if now and not want[name]],
                 "wifi": [n["ssid"] for n in self.net.wifi_news(want["wifi"], self.used())[2]],
                 "ssh": bool(want["ssh_keys"]) and not sshkeys.ssh_user(self.env)[0],
                 "lookup": self.net.geocoder()[1] == "conf" and want["address_lookup"] != (self.state.get("osm_lookup") is True)}
        return want, news, stays

    def _before(self):
        """The settings from before the last restore, or None. They are this unit's own: what they were, they may be again."""
        text = read_text(self.kept, MAX_FILE + 1)
        return read(text.encode("utf-8")) if text else None

    # ---- a restore ---------------------------------------------------------------------------------------------------------------

    def _note(self, rec):
        """What there is to say of the last restore (state.json, restore): at: when; how: from a file, or put back; done: did it come to its
        end; word: the one of the hotspot's configuration (apply.py), when that was changed; level: the start of the hotspot program that knows nothing
        of a receive level yet."""
        if rec is not None:
            self.state.set("restore", rec)
        elif self.state.data.pop("restore", None) is not None:
            self.state.save()

    def _cut(self):
        """The note of the last restore when that one did not come to its end, else None."""
        rec = self.state.get("restore")
        return rec if isinstance(rec, dict) and rec.get("done") is not True else None

    def _start(self):
        """Which start of the hotspot program is the last one."""
        unit = self.apply._unit()                       # pylint: disable=protected-access
        return [read_text(self.env.p(BOOT), 64).strip(), unit["ActiveEnterTimestampMonotonic"]] if unit else None

    def _restore(self, want, how, news):
        have, rec, was, cut = self.have(), self.state.get("restore"), read_text(self.kept, MAX_FILE + 1), self._cut() or {}
        data, now = write(have), {"at": have["made"], "how": how}

        def level():
            return self._start() if "capture_pct" in news else cut.get("level")

        self.name = None
        try:
            if not (cut and was):               # after one that was cut off, the settings from before that one are the ones to go back to
                write_file(self.kept, data, 0o600)
            self._note(dict(now, done=False, level=level()))
            for name in PARTS:
                self.parts[name](want, True)
        except (Refused, OSError) as e:
            self._back(have, rec, was, str(e) if isinstance(e, Refused) else e.strerror or str(e))
        word = (self.apply.look() or {}).get("id") if cut or "smartspotd.conf" in news else None
        try:
            self._note(dict(now, done=True, word=word, level=level()))
        except OSError as e:
            self.log("backup: %s cannot be written (%s)" % (self.state.path, e.strerror))
        self.log("backup: %s: %s" % ("the settings from before the last restore were put back" if how == "before" else "settings were restored from a file",
                                     ", ".join(name for name in PARTS if name in news) or "all of them were there"))

    def _back(self, have, rec, was, why):
        """It did not work: everything as it was, the settings kept before that and the note of the restore before included."""
        lost = []
        for name in PARTS:
            try:
                self.parts[name](have, True)
            except (Refused, OSError):
                lost.append(name)
        lost += [name for name, there in self._once_given().items() if there and not have[name]]
        if not lost:
            try:
                if was:
                    write_file(self.kept, was, 0o600)
                else:
                    _remove(self.kept)
                self._note(rec)
            except OSError:
                pass
        self.log("backup: a restore did not work (%s); %s" % (clean(why, 200), "not put back: " + ", ".join(lost) if lost else "everything is as it was"))
        why = clean(why, 200).rstrip(".")
        if lost:                                # the note says that it was not done, and "Put back" is there for it
            raise Refused("The restore stopped: %s. The settings from before it are back, but not all: %s." % (why, ", ".join(MEMBERS[name][0] for name in lost)))
        raise Refused("The restore stopped: %s. The settings from before it are back." % why)

    # ---- what the pages ask ------------------------------------------------------------------------------------------------------

    def card(self):
        """For the section: what became of the last restore, are there settings from before one, and which Wi-Fi networks are not in a backup."""
        rec, mine = self.state.get("restore"), [uuid for uuid, _ in self.net.kept()]
        out = {"last": None, "before": os.path.exists(self.kept), "others": [p["ssid"] for p in self.net.saved if p["uuid"] not in mine]}
        if isinstance(rec, dict):
            now = self.apply.look() if rec.get("word") else None
            out["last"] = {"at": rec.get("at"), "how": rec.get("how"), "done": rec.get("done") is True,
                           "apply": now if now and now["id"] == rec["word"] else None,         # (else something was saved since, and that is what counts)
                           "level": bool(rec.get("level")) and rec["level"] == self._start()}
        return out

    def _wanted(self, req, *more):
        """(the settings that are meant, "file" or "before"): the file itself, or the ones this unit kept."""
        if sorted(req) == sorted(("op", "file") + more) and isinstance(req["file"], str):
            try:
                return read(base64.b64decode(req["file"], validate=True)), "file"
            except ValueError:
                pass
        elif sorted(req) == sorted(("op", "before") + more) and req["before"] is True:
            want = self._before()
            if want is None:
                raise Refused(NOT_HERE)
            return want, "before"
        raise Refused("Bad request")

    def asked(self, op, req):
        if op == "backup-get":
            return {"card": self.card()}
        if op == "backup-file":
            have = self.have()
            data = write(have)
            self.log("backup: the settings of this unit were downloaded")
            return {"file": base64.b64encode(data).decode("ascii"),
                    "name": "%s-settings-%s.txt" % (have["hostname"] or "smartspot", time.strftime("%Y-%m-%d", time.gmtime(have["made"])))}
        do = op == "backup-restore"
        if not do and op != "backup-look":
            raise Refused("Bad request")
        try:
            want, how = self._wanted(req, *["made"] * do)
            if do and want["made"] != req["made"]:          # made: of the settings that were on the page with the question
                raise Refused("The settings to be put back are other ones by now: look at the question again")
            want, news, stays = self._plan(want, how == "before")
        except Refused as e:
            raise Refused("%s. Nothing was changed." % str(e).rstrip(".")) from None
        if not do:
            return {"made": want["made"], "news": news, "stays": stays}
        if news:
            self._restore(want, how, news)
        return {"news": news, "name": self.name if "hostname" in news else None}


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
