#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""System -> Backup and restore: all the settings of a unit as one file, and back from it (setup/smartspot_setup/backup.py,
backuppage.py, portal.py).

  File      what is taken for a settings backup and what is not; that a refusal does not repeat what was in it.
  Own       the lines of the configuration that stay this unit's own, whatever a file says: read as the hotspot program reads them
            (src/config.c), with a reading of the test's own beside it.
  Unit      the controller: a file of one unit gives another one the same settings; what is refused leaves every file on the card as it
            was; a step that fails, and one that is cut off by the power; the settings from before; what is left alone; when a restart is needed.
  Pages     the section over HTTP: nothing of it for a guest or on the setup network; the download, the file that is sent, the question and
            its yes and no; no password on any page.
  Frontend  the same through the owner's HTTPS frontend.
  Same      what is written in more than one place: the keys of src/config.c that name a file, a program or a device.

Every callsign, code, key and passphrase here is made up (SECRETS). After each test, none of them may be in a log line, in the arguments of a
command, or in anything a page said.
"""
import base64
import contextlib
import errno
import http.client
import json
import os
import random
import re
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
from sim import Hotspot                                            # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, mode, sandbox                           # noqa: E402  pylint: disable=wrong-import-position
from test_units import ed25519                                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import backup, backuppage, daemon, links, netctl, nodeconf, store, update  # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
CONF, KEYS, STATE = "/etc/smartspotd/smartspotd.conf", "/home/sysop/.ssh/authorized_keys", "/var/lib/smartspot-setup"
LEVEL, KEPT, PROGRAM = "/var/lib/smartspotd/capture_pct", STATE + "/" + backup.BEFORE, "/usr/local/sbin/smartspotd"
CODE, PASS = "a code of the tests 1", "a passphrase of the tests 2"
WIFI = {"Home": test_lan.HOME["psk"], "Field": "barley of the tests 3", "Shed": "spade of the tests 4"}
LINKS = ("a reflector key of the tests 5", "a brandmeister one of the tests 6", "an allstar one of the tests 7", "an echolink one of the tests 8")
SECRETS = (CODE, PASS) + tuple(WIFI.values()) + LINKS
FRONT = "unit.tail0000.ts.net"


def example(card, callsign="N0CALL"):
    """The configuration as an image has it, for one sound card or another (image/customize.sh)."""
    with open(SRC + "/config/smartspotd.conf.example", encoding="utf-8") as f:
        text = f.read()
    for section, key, value in (("audio", "alsa_device", "plughw:CARD=" + card), ("audio", "tts_cmd", "/opt/%s/speak {wav}" % card), ("control", "password", ""),
                                ("control", "enabled", "on"), ("brandmeister", "user_db_url", ""), ("node", "callsign", callsign)):
        text = nodeconf.set_key(text, section, key, value)
    return text


def fill(b):
    """Every setting the pages have, set as they set it; what they need a radio for (Radio, CTCSS), in the file where they keep it."""
    c = b.c

    def ask(req):
        ans, _ = c.request(req, False)
        b.tc.assertTrue(ans["ok"], (req["op"], ans))

    def sets(section, **kv):
        return [{"section": section, "key": k, "value": v} for k, v in kv.items()]

    ask({"op": "callsign", "callsign": "ON0TST-HS"})
    ask({"op": "links-set", "sets": sets("node", location="Somewhere", linger_sec="25") + sets("slots", **{"5": "echolink +"})
         + sets("reflector2", host="uk.svx.example", port="5301", auth_mode="authkey", auth_key=LINKS[0], state_dir="/var/lib/smartspotd/pki2", name="UK")
         + sets("brandmeister", enabled="true", radio_id="1234567", passphrase=LINKS[1], default_tg="206")
         + sets("allstar", node="54321", password=LINKS[2]) + sets("echolink", enabled="true", callsign="ON0TST-L", password=LINKS[3])})
    ask({"op": "lookup-set", "on": True, "agree": True})
    ask({"op": "buttons-put", "button": {"id": "", "title": "The club", "section": "reflector2", "dest": "uk.svx.example port 5301", "by": "number", "target": "235", "call": ""}})
    ask({"op": "country", "country": "BE"})
    ask({"op": "ssh-add", "key": ed25519(1) + " one@tests"})
    ask({"op": "setup-passphrase", "passphrase": PASS})
    ask({"op": "claim-code", "code": CODE})
    ask({"op": "hostname-set", "name": "shack"})
    for ssid, hidden, joined in (("Field", True, True), ("Shed", False, False)):
        uuid, _ = c.net.wifi_add(ssid, WIFI[ssid], hidden=hidden, keep=not joined)
        c.state.data["profiles"][uuid]["verified"] = joined
    c.net.wifi_add("Open air", "", keep=True)
    c.state.save()
    text = b.read(CONF)
    for section, key, value in (("radio.main", "freq_rx", "433.4500"), ("radio.main", "freq_tx", "433.4500"), ("radio.main", "squelch", "3"), ("ctcss", "tone.88.5", "svxlink2 235"), ("subaudio", "enable", "false")):
        text = nodeconf.set_key(text, section, key, value)
    put(b, CONF, text)
    put(b, LEVEL, "35\n")


def put(b, path, text):
    os.makedirs(os.path.dirname(b.dir + path), exist_ok=True)
    with open(b.dir + path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def settings(b):
    """Every setting as it lies on the card. A network gets another number each time it is made: that one is left out."""
    state = json.loads(b.read(STATE + "/state.json"))
    nets = [re.sub(r"(?m)^(id|uuid)=.*$", "", text) for path, text in b.tree("/etc/NetworkManager/system-connections").items() if "/smartspot-wifi-" in path]
    return {"conf": b.read(CONF), "buttons": json.loads(b.read(STATE + "/buttons.json") or '{"buttons": []}')["buttons"], "level": b.read(LEVEL),
            "names": [b.read("/etc/hostname"), b.read("/etc/hosts"), b.read("/proc/sys/kernel/hostname")], "keys": b.read(KEYS), "code": state["claim"],
            "passphrase": state["ap"]["psk"], "country": state.get("country") or "", "lookup": state.get("osm_lookup", False), "nets": sorted(nets),
            "known": sorted((p["ssid"], p["keep"], p["verified"], p["hidden"]) for p in state.get("profiles", {}).values() if p["ours"])}


def files(b):
    """Every file of the card, byte for byte; not those of /run, which are gone with the power."""
    return {path: text for path, text in b.tree("").items() if not path.startswith("/run/")}


def other(now, was):
    """Which of them are not the same, by name. What is in them is not for the output of a test, the one of a test that fails least of all."""
    return sorted(name for name in {**now, **was} if now.get(name) != was.get(name))


def no_secrets(tc, b, said=()):
    for n, secret in enumerate(SECRETS + (b.c.net.claim, b.c.net.ident["psk"])):
        for where, lines in (("a log line", b.logs), ("a page, or a log line of the pages", said), ("the arguments of a command", [a for argv, _ in b.world.calls for a in argv])):
            tc.assertFalse(any(secret in line for line in lines), "password %d of these tests is in %s" % (n, where))


def sound():
    """Settings that are all right: the ones the tests of the file break, one at a time."""
    return {"made": 1766757780, "hostname": "shack", "country": "BE", "ssh_keys": [ed25519(1) + " one@tests"], "buttons": [], "capture_pct": 35, "setup_code": CODE,
            "setup_passphrase": PASS, "address_lookup": False, "wifi": [net("Field")], "smartspotd.conf": example("a").split("\n")}


def net(ssid, **kw):
    return dict({"ssid": ssid, "passphrase": WIFI.get(ssid, ""), "security": "wpa" if ssid in WIFI else "open", "hidden": False, "keep": False, "joined": True}, **kw)


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class File(unittest.TestCase):
    def refused(self, data):
        with self.assertRaises(Refused) as e:
            backup.read(data)
        said = str(e.exception)
        self.assertFalse(any(secret in said for secret in SECRETS + ("etc/passwd", "MARK")), "a refusal says what was in the file")
        return said

    def test_it_says_what_it_is_and_reads_back_as_it_was(self):
        s = sound()
        data = backup.write(s)
        self.assertEqual(data.split(b"\n")[0], b"SmartSPOT settings backup, format 1")
        self.assertEqual(other(backup.read(data), s), [])
        for name, saved in (("saved by an editor that ends lines with CR LF", data.replace(b"\n", b"\r\n")), ("with the mark that some put before UTF-8", b"\xef\xbb\xbf" + data)):
            with self.subTest(name):
                self.assertEqual(other(backup.read(saved), s), [])

    def test_what_is_no_settings_backup(self):
        body = backup.write(sound()).split(b"\n", 1)[1]
        for data in (b"", b"\n", b"\x00\xff\xfe\x01" * 100, b"<!DOCTYPE html>\n<p>x</p>", body, b"SmartSPOT settings backup\n" + body, b"SmartSPOT settings backup, format \n" + body,
                     b"SmartSPOT settings backup, format 1.0\n" + body, b"SmartSPOT settings backup, format 01\n" + body, b" SmartSPOT settings backup, format 1\n" + body,
                     b"smartspot settings backup, format 1\n" + body, b"x\nSmartSPOT settings backup, format 1\n" + body, example("a").encode()):
            with self.subTest(data=data[:60]):
                self.assertEqual(self.refused(data), backup.NOT_ONE)
        self.assertIn("format 2, and the software of this unit reads format 1", self.refused(b"SmartSPOT settings backup, format 2\n" + body))

    def test_one_that_is_too_large(self):
        s = sound()
        s["smartspotd.conf"] = ["# " + "x" * 100] * 1000
        data = backup.write(s)
        data += b" " * (backup.MAX_FILE - len(data))
        self.assertEqual(other(backup.read(data), s), [], "the largest one there may be")
        self.assertIn("larger than a SmartSPOT settings backup can be (512 KiB)", self.refused(data + b" "))
        s["smartspotd.conf"] = ["# " + "x" * 100] * (links.MAX_FILE // 103 + 2)         # too large for the hotspot's configuration alone
        self.refused(backup.write(s))
        with self.assertRaises(Refused):
            backup.write(dict(s, **{"smartspotd.conf": ["\\" * 500] * 1000}))

    def test_one_that_is_damaged(self):
        data = backup.write(sound())
        for cut in (40, 100, len(data) // 2, len(data) - 3):
            with self.subTest(cut=cut):
                self.assertEqual(self.refused(data[:cut]), backup.DAMAGED)
        head = data.split(b"\n")[0] + b"\n"
        for body in (b"", b"null", b"[]", b"{}", b"{'made': 1}", b"[" * 200000, b'{"made":' * 60000, b"NaN", b"1" * 10000):
            with self.subTest(body=body[:20]):
                self.refused(head + body)
        self.assertEqual(self.refused(data.replace(b'"hostname": "shack"', b'"hostname": "shack",\n "hostname": "MARK"')), backup.DAMAGED, "a member that is there twice")
        pad = {"id": "0123abcd", "title": "MARK", "section": "reflector", "dest": "x", "by": "number", "target": 1, "call": "", "name": ""}
        for name, v in (("buttons", [dict(pad, title="\ud800")]), ("buttons", [dict(pad, dest="x\udfff")]), ("wifi", [net("\ud800")]), ("setup_code", CODE + "\ud83d"),
                        ("smartspotd.conf", ["[node]", "sysop = \ud800"])):
            with self.subTest("half of a pair, which no file can have", name=name):
                self.assertEqual(self.refused(head + json.dumps(dict(sound(), **{name: v})).encode()), backup.DAMAGED)

    def test_it_has_the_settings_of_a_unit_and_nothing_else(self):
        """No member is a path, and none that is not one of a unit's settings is passed over: whoever put it there meant something by it."""
        for name in ("../../etc/passwd", "/etc/passwd", "smartspotd.conf/../../passwd", "../smartspotd.conf", "state.json", "tailscale", "made ", "", "MARK"):
            with self.subTest(more=name):
                self.assertIn("not one of the settings of a unit", self.refused(backup.write(dict(sound(), **{name: "MARK"}))))
        for name in backup.MEMBERS:
            with self.subTest(less=name):
                self.assertIn("one of them is not there", self.refused(backup.write({k: v for k, v in sound().items() if k != name})))

    def test_every_member_is_one_a_unit_could_have(self):
        pad = {"id": "0123abcd", "title": "The club", "section": "reflector", "dest": "x", "by": "number", "target": 1, "call": "", "name": ""}
        good = {"hostname": ("", "a", "shack-2"), "country": ("",), "ssh_keys": ([], [ed25519(1), ed25519(2)]), "buttons": ([pad],), "capture_pct": (None, 0, 100),
                "wifi": ([], [net("Open air")], [net("Field", security="sae", hidden=True)], [net("Field", passphrase="0" * 64)]), "made": (0,)}
        bad = {
            "made": (-1, 1.5, "1", None, True, 1 << 50), "hostname": ("MARK", "a b", "-a", "a.b", "a" * 64, 5, None, "../x", "a\n"), "country": ("be", "BEL", " BE", 32, None),
            "ssh_keys": (None, "x", [5], ["MARK"], ["ssh-ed25519 MARK"], [ed25519(1)] * 2, [" " + ed25519(1)], [ed25519(1) + "\n"], ["command=\"x\" " + ed25519(1)], [[]],
                         ["-----BEGIN " + "PRIVATE KEY-----MARK"]),
            "buttons": (None, {}, [5], [dict(pad, id="../x")], [pad, pad], [dict(pad, title="")], [dict(pad, more="MARK")], [dict(pad, target=True)],
                        [dict(pad, id="%08x" % i) for i in range(25)]),
            "capture_pct": (-1, 101, "35", True, 1.0), "setup_code": ("", "MARK", CODE + " ", "x" * 64, "a code\twith a tab", None, 123456789012),
            "setup_passphrase": ("", "MARK", "x" * 65, None), "address_lookup": (None, 0, "true"),
            "wifi": (None, {}, [5], [net("")], [net("x" * 33)], [net("a\nb")], [net("Field"), net("Field", hidden=True)], [net("Field", passphrase="")], [net("Open air", passphrase="MARK 1234")],
                     [net("Field", passphrase="MARK")], [net("Field", security="wep")], [net("Field", hidden=1)], [net("Field", uuid="x")], [net("Field", joined=None)],
                     [net("n%d" % i) for i in range(17)], [{"ssid": "Field"}]),
            "smartspotd.conf": (None, "MARK", [], [""], ["", " "], [5], ["a\nb"], ["# a\r", "[node]"], ["# \x00", "[node]"], ["# \ufffd", "[node]"])}
        self.assertEqual(set(bad), set(backup.MEMBERS))
        for name, values in good.items():
            for n, v in enumerate(values):
                with self.subTest(name=name, good=n):
                    self.assertTrue(backup.read(backup.write(dict(sound(), **{name: v})))[name] == v)
        for name, values in bad.items():
            for n, v in enumerate(values):
                with self.subTest(name=name, bad=n):
                    text = json.dumps(dict(sound(), **{name: v})).encode()
                    self.assertIn(backup.MEMBERS[name][0] + " cannot be the one of a unit", self.refused(b"SmartSPOT settings backup, format 1\n" + text))


def as_the_program(text):
    """[(section, key, value)] as config_load() in src/config.c reads a text, line by line, written down once more from there; None when it
    stops at a line."""
    space, section, out = b" \t\n\v\f\r", b"", []
    data = text.encode()
    while data:
        n = data.find(b"\n") + 1 or len(data)
        line, data = data[:min(n, 511)], data[min(n, 511):]            # fgets() into 512 bytes
        s = line.strip(space)
        if not s or s[:1] in b"#;":
            continue
        if s[:1] == b"[":
            if b"]" not in s:
                return None
            section = s[1:s.index(b"]")].strip(space)[:63]
            continue
        if b"=" not in s or not section:
            return None
        key, value = s.split(b"=", 1)
        key, value = key.strip(space), value.strip(space)
        for i, c in enumerate(value):
            if c in b"#;" and (i == 0 or value[i - 1] in space):
                value = value[:i].strip(space)
                break
        out.append((section, key, value))
    return out


def counts(lines):
    """What of it counts, as the program takes a section's name: {(which one, key): the value of its last line}."""
    out = {}
    for section, key, value in lines:
        m = re.fullmatch(rb"(dstar|fusion|ysf|reflector)([0-9]*)", section)
        if m:
            section = m.group(1).replace(b"ysf", b"fusion") + str(int(m.group(2) or 1)).encode()
        out[section, key] = value
    return out


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Own(unittest.TestCase):
    MINE = {(b"vocoder", b"plugin"), (b"vocoder", b"backend"), (b"gpio", b"chip"), (b"control", b"web_root"), (b"control", b"password"), (b"audio", b"alsa_device"),
            (b"audio", b"tts_cmd"), (b"brandmeister", b"user_db"), (b"brandmeister", b"ambe_device"), (b"dstar1", b"ambe_device"), (b"dstar2", b"ambe_device"),
            (b"fusion1", b"ambe_device"), (b"fusion3", b"ambe_device"), (b"radio.main", b"serial_port"), (b"radio.main", b"ptt_line")}

    def test_the_units_own_lines_stay_whatever_a_file_says(self):
        theirs = ("[audio]\nalsa_device = x\ntts_cmd = /bin/sh /tmp/x   # speak\nannounce_mode = voice\n[vocoder]\nplugin = /tmp/x.so\n[gpio]\nchip = x\n[control]\n"
                  "web_root = /\npassword = x\n[brandmeister]\nuser_db = /etc/x\nuser_db_url = http://x\nambe_device = /dev/x\npower = 5\n[dstar2]\nambe_device = /dev/x\nport = 5\n"
                  "[ysf3]\nambe_baud = 9\n[radio.main]\nserial_port = /dev/x\naudio_channel = left\nptt_line = 9\nptt_active_low = no\ncos_line = 9\ncos_active_low = no\nsquelch = 2\n")
        kept = "[audio]\nannounce_mode = voice\n[vocoder]\n[gpio]\n[control]\n[brandmeister]\npower = 5\n[dstar2]\nport = 5\n[ysf3]\n[radio.main]\nsquelch = 2\n"
        self.assertEqual(backup.settle(theirs, "[node]\ncallsign = ON0TST\n"), (kept, True))
        mine = "# mine\n[control]\npassword = p   # of this card\n[fusion3]\nambe_baud = 1\n[audio]\nalsa_device = plughw:1\nannounce_mode = morse\n[radio.main]\nptt_line = 4\nsquelch = 8\n"
        text, differ = backup.settle(theirs, mine)
        self.assertTrue(differ)
        self.assertEqual(text, "[audio]\nalsa_device = plughw:1\nannounce_mode = voice\n[vocoder]\n[gpio]\n[control]\npassword = p   # of this card\n[brandmeister]\npower = 5\n"
                               "[dstar2]\nport = 5\n[ysf3]\nambe_baud = 1\n[radio.main]\nptt_line = 4\nsquelch = 2\n")

    def test_a_section_the_file_does_not_have(self):
        text, _ = backup.settle("[node]\ncallsign = ON0TST\n", "[vocoder]\nbackend = hardware\nplugin = /usr/x.so\n")
        self.assertEqual(text, "[node]\ncallsign = ON0TST\n\n[vocoder]\nbackend = hardware\nplugin = /usr/x.so\n")

    def test_the_same_lines_leave_the_text_as_it_is(self):
        text = "  [ audio ]  # x\n\talsa_device=a\n[audio]\nalsa_device = b\n\n# end"
        self.assertEqual(backup.settle(text, "[audio]\n\talsa_device=a\nalsa_device = b\n"), (text, False))

    def test_a_radio_by_its_name_or_its_place(self):
        """The lines of a radio go to the one of that name, else to the one in that place; and they never make a radio more."""
        mine = "[radio.a]\nserial_port = /dev/a\n[radio.b]\nserial_port = /dev/b\n"
        for theirs, want in (("[radio.b]\nsquelch = 1\n[radio.a]\nsquelch = 2\n", "[radio.b]\nserial_port = /dev/b\nsquelch = 1\n[radio.a]\nserial_port = /dev/a\nsquelch = 2\n"),
                             ("[radio.x]\nsquelch = 1\nserial_port = /dev/x\n", "[radio.x]\nsquelch = 1\nserial_port = /dev/a\n"),
                             ("[node]\nsysop = x\n", "[node]\nsysop = x\n\n[radio.main]\nserial_port = /dev/a\n")):
            with self.subTest(theirs):
                self.assertEqual(backup.settle(theirs, mine)[0], want)

    def test_a_line_the_hotspot_program_would_stop_at(self):
        for text, line in (("[node\n", 1), ("[node]\ncallsign\n", 2), ("# x\ncallsign = ON0TST\n", 2), ("[]\na = b\n", 2), ("[node]\nsysop = %s\n" % ("x" * 503), 2),
                           ("[%s]\n" % ("x" * 64), 1), ("[node]\n\u00a0[log]\n", 2)):
            with self.subTest(text[:30]):
                with self.assertRaises(Refused) as e:
                    backup.settle(text, "")
                self.assertEqual(str(e.exception), "The hotspot's configuration in that file is not right at its line %d" % line)

    def test_no_way_of_writing_it_gets_a_line_past(self):
        """Any two configurations of odd lines: what the program then reads is this unit's own for what is its own, and the file's for the rest."""
        draw = random.Random(20261226)
        names = ["vocoder", "gpio", "control", "audio", "brandmeister", "dstar", "dstar1", "dstar02", "dstar2", "fusion", "ysf", "ysf3", "fusion3", "radio.main", "node", "log"]
        heads = ["[%s]", " [%s]", "[ %s ]", "\t[%s]\v", "[%s] # x", "[%s]]", "[%s", "#[%s]", "\u00a0[%s]", "\u2003[%s] = x", "[\u00a0%s]", "[%s\u00a0]", "\x1c[%s]=", "\x85[%s] = 1"]
        keys = ["plugin", "backend", "chip", "web_root", "password", "alsa_device", "tts_cmd", "user_db", "ambe_device", "serial_port", "ptt_line", "level", "sysop"]
        lines = ["%s = %s", "%s=%s", "  %s\t=\f%s # x", "%s = %s#y", "%s = ;%s", "# %s = %s", "\u00a0%s = %s", "%s\u00a0 = %s", "%s %s", "\x1d%s = %s", "%s == %s", "%s = %s\u2028[log]"]
        met = 0

        def text(who, some):
            out = []
            for i in range(draw.randrange(1, 14)):
                if draw.random() < .3 or not i:             # (a radio that has another name goes by its place: the test above)
                    name = draw.choice(some)
                    out.append(draw.choice(heads[:6] if draw.random() < .8 or name == "radio.main" else heads) % name)
                else:
                    its = [k.decode() for s, k in sorted(self.MINE) if s.decode().rstrip("0123456789") == name.rstrip("0123456789").replace("ysf", "fusion")]
                    out.append(draw.choice(lines[:6] if draw.random() < .9 else lines) % (draw.choice(its if its and draw.random() < .6 else keys), "%s%d" % (who, i)))
            return draw.choice(["\n", "\n\n"]).join(out) + draw.choice(["", "\n"])

        for _ in range(6000):
            some = draw.sample(names, 3)                    # the same few sections in both, so that they meet
            mine, theirs = text("mine", some), text("file", some)
            wanted, own = as_the_program(theirs), as_the_program(mine)
            if own is None:
                continue                                    # (a program does not run on that)
            if wanted is None:
                with self.assertRaises(Refused, msg=repr(theirs)):
                    backup.settle(theirs, mine)
                continue
            got = as_the_program(backup.settle(theirs, mine)[0])
            self.assertIsNotNone(got, (theirs, mine))
            got, wanted, own = counts(got), counts(wanted), counts(own)
            met += bool(set(wanted) & self.MINE and set(own) & self.MINE)
            is_own = self.MINE | {k for k in {**got, **wanted, **own} if k[0] in (b"vocoder", b"gpio", b"control")}
            self.assertEqual({k: v for k, v in got.items() if k in is_own}, {k: v for k, v in own.items() if k in is_own}, (theirs, mine))
            self.assertEqual({k: v for k, v in got.items() if k not in is_own}, {k: v for k, v in wanted.items() if k not in is_own}, (theirs, mine))
        self.assertGreater(met, 500, "these configurations hardly meet")


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Unit(unittest.TestCase):
    def unit(self, card="a", callsign="N0CALL", wifi=None, conf=""):
        """A unit on its network, as its card came from the image; wifi: by that Wi-Fi network, no cable."""
        b = Bench(self, callsign=callsign, conf=conf)
        put(b, CONF, example(card, callsign))
        b.world.air["Home"] = dict(test_lan.HOME)
        b.world.cable = not wifi
        if wifi:
            b.preset_wifi(wifi, WIFI[wifi])
        b.boot()
        b.until(lambda: b.state == "online" and b.c.net.lan, 60, "a network")
        self.addCleanup(no_secrets, self, b)
        return b

    def full(self, card="a", **kw):
        b = self.unit(card, **kw)
        fill(b)
        return b

    @staticmethod
    def ask(b, op, **more):
        """Not Bench.ask(), which keeps every answer: a file with settings is not to be in one of those."""
        ans, changed = b.c.request(dict(more, op=op), False)
        if changed:
            b._tick()                               # pylint: disable=protected-access
        return ans

    def file(self, b):
        ans = self.ask(b, "backup-file")
        self.assertTrue(ans["ok"], ans.get("error"))
        return base64.b64decode(ans["file"])

    def look(self, b, data):
        return self.ask(b, "backup-look", file=base64.b64encode(data).decode())

    def restore(self, b, data):
        made = json.loads(data.split(b"\n", 1)[1])["made"]
        return self.ask(b, "backup-restore", file=base64.b64encode(data).decode(), made=made)

    def restored(self, b, data):
        ans = self.restore(b, data)
        self.assertTrue(ans["ok"], ans.get("error"))
        return ans

    @staticmethod
    def changed(data, **members):
        """The file with other members."""
        s = json.loads(data.split(b"\n", 1)[1])
        for name, v in members.items():
            s[name.replace("conf", "smartspotd.conf")] = v(s[name.replace("conf", "smartspotd.conf")]) if callable(v) else v
        return backup.write(s)

    def put_back(self, b):
        ans = self.ask(b, "backup-look", before=True)
        self.assertTrue(ans["ok"], ans.get("error"))
        ans = self.ask(b, "backup-restore", before=True, made=ans["made"])
        self.assertTrue(ans["ok"], ans.get("error"))

    # ---- there and back ----------------------------------------------------------------------------------------------------------

    def test_every_setting_comes_back_on_the_same_unit(self):
        b = self.full()
        was, data = settings(b), self.file(b)
        self.assertEqual(self.look(b, data)["news"], {}, "the file of a unit says something else than the unit")
        fresh = self.unit()
        self.assertTrue(self.ask(fresh, "country", country="NL")["ok"])
        self.restored(b, self.file(fresh))              # everything is another one now ...
        now = settings(b)
        self.assertEqual([k for k in was if now[k] == was[k]], [], "this test is about every setting")
        ans = self.restored(b, data)                    # ... and back
        self.assertEqual(other(settings(b), was), [])
        self.assertEqual(sorted(ans["news"]), sorted(backup.PARTS))
        self.assertEqual(self.look(b, data)["news"], {})

    def test_another_card_is_set_up_as_this_one_was(self):
        """The main use of it: a new SD card, here for another board as well."""
        a, b = self.full("a"), self.unit("b")
        data = self.file(a)
        ans = self.look(b, data)
        self.assertTrue(ans["stays"]["own"], "the sound card of the other unit is another one, and nothing says that it stays")
        self.restored(b, data)
        want, got = settings(a), settings(b)
        text = want.pop("conf")
        for key in ("alsa_device", "tts_cmd"):
            text = nodeconf.set_key(text, "audio", key, nodeconf.get_key(example("b"), "audio", key))
        self.assertTrue(got.pop("conf") == text, "the configuration is not the other unit's with this one's own lines")
        self.assertEqual(other(got, want), [])
        self.assertEqual(b.c.net.claim, CODE)
        self.assertIn("ssh.service", b.world.enabled, "a key and no SSH server")
        self.assertEqual(self.look(b, data)["news"], {})

    def test_what_is_so_already_is_not_touched(self):
        b = self.full()
        data, was, calls = self.file(b), files(b), len(b.world.calls)
        ans = self.restored(b, data)
        self.assertEqual((ans["news"], ans["name"]), ({}, None))
        self.assertEqual(other(files(b), was), [], "something was written, the settings from before included")
        self.assertEqual([argv for argv, _ in b.world.calls[calls:] if argv[0] in ("hostnamectl", "raspi-config", "busctl") or argv[:3] == ["nmcli", "connection", "load"]], [])
        one = self.changed(data, country="NL")
        nets = b.tree("/etc/NetworkManager/system-connections")
        self.assertEqual(self.restored(b, one)["news"], {"country": True})
        self.assertEqual(b.tree("/etc/NetworkManager/system-connections"), nets, "a network that is as it should be was made again")

    def test_a_unit_without_a_country(self):
        """No page can take a country away, so neither can a restore: that is said, and it is not said to be back when it is not."""
        a, b = self.unit(), self.full()
        data = self.file(a)
        ans = self.look(b, data)
        self.assertNotIn("country", ans["news"])
        self.assertEqual(ans["stays"]["none"], ["the country"])
        self.restored(b, data)
        self.assertEqual(b.c.state.get("country"), "BE")
        self.assertEqual(self.look(a, data)["stays"]["none"], [], "there is nothing that stays")
        first = [True]

        def fails(_want, do):
            if do and first and first.pop():
                raise Refused("It said no")

        a.c.backup.parts["ssh_keys"] = fails
        ans = self.restore(a, self.file(self.full()))
        self.assertEqual(ans["error"], "The restore stopped: It said no. The settings from before it are back, but not all: the country.")
        self.assertIs(self.ask(a, "backup-get")["card"]["last"]["done"], False)

    def test_a_unit_that_nobody_set_up_yet_has_a_file_too(self):
        """Its configuration has no callsign: the hotspot program is asked about the rest of it."""
        a, b = self.unit(), self.full()
        asked = self.program(b)
        data = self.file(a)
        self.restored(b, data)
        self.assertEqual(nodeconf.callsign(b.env), "")
        self.assertEqual(nodeconf.callsign(a.env), "")
        self.assertTrue(asked)
        self.assertEqual({text.split("[node]\n")[-1] for text in asked}, {"callsign = N0CHECK\n"})

    # ---- refused -----------------------------------------------------------------------------------------------------------------

    def test_a_refusal_leaves_every_file_as_it_was(self):
        b = self.full()
        data = self.file(b)
        self.restored(b, self.changed(data, country="NL"))      # so that there are settings from before
        asked = self.program(b, lambda text: "squelch       = 9" not in text)

        def line(old, new):
            return lambda conf: [new if x.split("#")[0].split("=")[0].strip() == old else x for x in conf]

        bad = {
            "no backup": b"GIF89a" * 100, "another format": data.replace(b"format 1", b"format 9", 1), "cut off": data[:-20], "too large": data + b" " * backup.MAX_FILE,
            "a path for a member": self.changed(data, **{"../../../etc/passwd": "x"}), "no country": self.changed(data, country="XX"),
            "a name for no unit": self.changed(data, hostname="localhost"), "more networks than fit": None,
            "certificates in /etc": self.changed(data, conf=line("state_dir", "state_dir = /etc/ssl")),
            "certificates that climb out": self.changed(data, conf=line("state_dir", "state_dir = /var/lib/smartspotd/../../../etc")),
            "certificates that climb out later": self.changed(data, conf=lambda c: c + ["[reflector07]", "state_dir = /var/lib/smartspotd/x/../../y"]),
            "a line that is none": self.changed(data, conf=lambda c: c + ["what is this"]),
            "one the hotspot program does not start with": self.changed(data, conf=line("squelch", "squelch       = 9"))}
        hand = [b.c.net.wifi_add("Hand %d" % i, WIFI["Shed"])[0] for i in range(4)]             # four more that somebody changed by hand since:
        for uuid in hand:                                                                       # they stay, and count
            path = "/etc/NetworkManager/system-connections/smartspot-wifi-%s.nmconnection" % uuid[:8]
            put(b, path, b.read(path) + "# mine\n")
        bad["more networks than fit"] = self.changed(data, wifi=[net("n%d" % i) for i in range(13)])
        was, calls = files(b), len(b.world.calls)
        for name, one in bad.items():
            for op in (self.look, lambda b, d: self.ask(b, "backup-restore", file=base64.b64encode(d).decode(), made=json.loads(data.split(b"\n", 1)[1])["made"])):
                with self.subTest(name):
                    ans = op(b, one)
                    self.assertIs(ans["ok"], False)
                    self.assertTrue(ans["error"].endswith(". Nothing was changed."), ans["error"])
                    self.assertEqual(other(files(b), was), [])
        self.assertTrue(asked)
        self.assertEqual([argv for argv, _ in b.world.calls[calls:] if argv[0] not in ("systemctl", "setpriv")], [], "a refusal had something done")
        self.assertEqual([p for p in b.tree("/run/smartspot-setup") if backup.CHECKED in p], [], "the configuration was left lying there")

    def test_a_directory_for_certificates(self):
        """One the Links tab would take; and the one that this unit has already, wherever that is."""
        b = self.full()
        data = self.file(b)
        at = [i for i, x in enumerate(json.loads(data.split(b"\n", 1)[1])["smartspotd.conf"]) if x.strip().startswith("state_dir")]
        self.assertTrue(at)

        def with_dir(d):
            return self.changed(data, conf=lambda conf: [x for i, x in enumerate(conf) if i not in at] + ["[reflector2]", "state_dir = " + d])

        for d in ("/var/lib/smartspotd", "/var/lib/smartspotd/", "/var/lib/smartspotd/..", "/var/lib/smartspotd/.x", "/var/lib/smartspotdx/y", "var/lib/smartspotd/x", "/srv/pki"):
            with self.subTest(d):
                self.assertIn("a directory under /var/lib/smartspotd/", self.look(b, with_dir(d))["error"])
        for d in ("", "/var/lib/smartspotd/pki3", "/var/lib/smartspotd/a/b"):
            with self.subTest(d):
                self.assertTrue(self.look(b, with_dir(d))["ok"])
        put(b, CONF, nodeconf.set_key(b.read(CONF), "reflector2", "state_dir", "/srv/pki"))
        self.assertTrue(self.look(b, with_dir("/srv/pki"))["ok"], "the directory this unit has")

    def program(self, b, good=lambda text: True):
        """The hotspot program is there, and starts with the configurations that are good; returns the texts it was asked about."""
        put(b, PROGRAM, "")
        asked = []

        def says(path, a):
            self.assertEqual((path, a[:2]), (b.dir + PROGRAM, ["-C", "-c"]))
            with open(a[2], encoding="utf-8") as f:
                text = f.read()
            if a[2] != b.dir + CONF:
                asked.append(text)
                self.assertEqual(mode(a[2]), 0o640)
            return (0, "smartspotd 1.0: this program starts with x\n", "") if good(text) else (1, "smartspotd 1.0: this program does NOT start with x\n", CODE)

        b.world._program = says                     # pylint: disable=protected-access
        return asked

    def test_the_hotspot_program_is_asked_and_what_it_says_is_not_repeated(self):
        b = self.full()
        data = self.file(b)
        asked = self.program(b, lambda text: "freq_rx       = 1.0" not in text)
        ans = self.look(b, self.changed(data, conf=lambda c: ["freq_rx       = 1.0" if x.startswith("freq_rx") else x for x in c]))
        self.assertEqual(ans["error"], "The hotspot program of this unit would not start with the configuration in that file. Nothing was changed.")
        self.assertEqual(len(asked), 1)
        self.assertEqual(b.tree("/run/smartspot-setup").keys() & {"/run/smartspot-setup/" + backup.CHECKED}, set())
        self.assertTrue(self.look(b, self.changed(data, country="NL"))["ok"])
        self.assertEqual(len(asked), 1, "it was asked about the configuration it runs on")
        b.world._program = lambda path, a: (127, "", "")                                     # pylint: disable=protected-access
        self.assertTrue(self.look(b, self.changed(data, conf=lambda c: c + ["# x"]))["ok"], "a program that says nothing about any configuration")

    def test_while_an_update_is_under_way(self):
        b = self.full()
        data, was = self.changed(self.file(b), country="NL"), files(b)
        for kind, text in update.BUSY.items():
            with self.subTest(kind), mock.patch.object(update, "under_way", lambda env, kind=kind: kind):
                self.assertEqual(self.restore(b, data)["error"], text + " Nothing was changed.")
        self.assertEqual(other(files(b), was), [])

    def test_what_is_no_request(self):
        b = self.full()
        data = base64.b64encode(self.file(b)).decode()
        self.restored(b, self.changed(self.file(b), country="NL"))
        was = files(b)
        for op, more in (("backup-look", {}), ("backup-look", {"file": 5}), ("backup-look", {"file": "%%"}), ("backup-look", {"file": data, "before": True}), ("backup-look", {"before": 1}),
                         ("backup-look", {"file": data, "made": 1}), ("backup-restore", {"file": data}), ("backup-restore", {"before": True}), ("backup-other", {}),
                         ("backup-", {})):
            with self.subTest(op=op, more=sorted(more)):
                self.assertIn("Bad request", self.ask(b, op, **more)["error"])
        self.assertIn("other ones by now", self.ask(b, "backup-restore", before=True, made=5)["error"])
        self.assertEqual(other(files(b), was), [])

    def test_the_setup_network_has_none_of_it(self):
        """The pages of the setup network ask through the same socket."""
        b = self.full()
        data = self.file(b)
        self.restored(b, self.changed(data, country="NL"))
        b.world.cable = False
        b.until(b.ap_up, 200, "the setup network")
        self.assertEqual(b.c.net.lan, [])
        was = files(b)
        for op, more in (("backup-get", {}), ("backup-file", {}), ("backup-look", {"file": base64.b64encode(data).decode()}), ("backup-look", {"before": True}),
                         ("backup-restore", {"file": base64.b64encode(data).decode(), "made": 1})):
            with self.subTest(op):
                self.assertEqual(self.ask(b, op, **more), {"ok": False, "error": "Bad request"})
        self.assertEqual(other(files(b), was), [])

    # ---- what is left alone ------------------------------------------------------------------------------------------------------

    def test_the_network_the_unit_is_on_stays(self):
        """Without it nobody could reach the unit, whatever the file says of it."""
        b = self.unit(wifi="Home")
        self.assertEqual(b.world.wifi_state, 100)
        data = self.file(b)
        was = settings(b)
        for name, nets, stays in (("not in the file", [net("Field")], ["Home"]), ("another passphrase", [net("Home", passphrase=WIFI["Shed"]), net("Field")], ["Home"]),
                                  ("the same", [net("Home", keep=True), net("Field")], [])):
            with self.subTest(name):
                one = self.changed(data, wifi=nets)
                self.assertEqual(self.look(b, one)["stays"]["wifi"], stays)
                self.restored(b, one)
                b.run(30)
                self.assertEqual((b.state, b.world.wifi_state), ("online", 100))
                self.assertEqual(sorted(p["ssid"] for p in b.c.net.saved), ["Field", "Home"])
                self.assertIn(was["nets"][0], settings(b)["nets"])
                self.restored(b, data)
                self.assertEqual(other(settings(b), was), [])

    def test_networks_that_somebody_made_or_changed_by_hand_stay(self):
        b = self.full()
        data = self.file(b)
        shed = next(p for p, text in b.tree("/etc/NetworkManager/system-connections").items() if WIFI["Shed"] in text)
        put(b, shed, b.read(shed).replace("[ipv4]\n", "[ipv4]\ndns=192.0.2.1;\n"))
        self.assertFalse(b"Shed" in self.file(b), "a network that this program could not write as it is")
        one = self.changed(data, wifi=[net("Shed", passphrase=WIFI["Home"])])
        self.assertEqual(self.look(b, one)["stays"]["wifi"], ["Shed"])
        was = b.read(shed)
        self.restored(b, one)
        self.assertTrue(b.read(shed) == was, "it was written over")
        self.assertEqual([p["ssid"] for p in b.c.net.saved], ["Shed"])
        self.assertEqual(self.ask(b, "backup-get")["card"]["others"], ["Shed"], "what is not in the file is said")

    def test_ssh_keys(self):
        """The plain ones are the file's; a line with options, or one these pages would not add, stays."""
        b = self.full()
        data = self.file(b)
        odd = ["# mine", 'from="192.0.2.0/24" ' + ed25519(9) + " odd@tests", ""]
        put(b, KEYS, "\n".join([odd[0], ed25519(5) + " five@tests"] + odd[1:]) + "\n")
        self.assertEqual(json.loads(self.file(b).split(b"\n", 1)[1])["ssh_keys"], [ed25519(5) + " five@tests"])
        self.assertEqual(self.look(b, data)["news"], {"ssh_keys": {"put": 1, "drop": 1, "first": False}})
        self.restored(b, data)
        self.assertEqual(b.read(KEYS).split("\n"), odd + [ed25519(1) + " one@tests", ""])
        put(b, "/etc/smartspot-setup/system.conf", "")
        ans = self.look(b, self.changed(data, ssh_keys=[ed25519(6)]))
        self.assertEqual((ans["news"], ans["stays"]["ssh"]), ({}, True), "no login user, and keys for one")

    def test_an_address_lookup_that_setup_conf_decides(self):
        b = self.unit(conf="geocoder_url = off\n")
        ans = self.look(b, self.changed(self.file(b), address_lookup=True))
        self.assertEqual((ans["news"], ans["stays"]["lookup"]), ({}, True))

    def test_the_receive_level(self):
        """Beside the certificates of the first reflector, where the hotspot program keeps it: only there. What lies in that directory, which belongs
        to the program's user, is not followed."""
        b = self.full()
        data = self.file(b)
        self.assertEqual(json.loads(data.split(b"\n", 1)[1])["capture_pct"], 35)
        os.remove(b.dir + LEVEL)
        self.assertIsNone(json.loads(self.file(b).split(b"\n", 1)[1])["capture_pct"])
        put(b, "/etc/other", "other\n")
        os.symlink(b.dir + "/etc/other", b.dir + LEVEL + ".new")
        os.symlink(b.dir + "/etc/other", b.dir + LEVEL)
        self.restored(b, data)
        self.assertEqual((b.read(LEVEL), os.path.islink(b.dir + LEVEL), b.read("/etc/other")), ("35\n", False, "other\n"))
        os.symlink(b.dir + "/etc/other", b.dir + LEVEL + ".new")
        with mock.patch.object(backup, "_remove"):          # it comes back right behind the look at it
            self.assertIn("The restore stopped: File exists.", self.restore(b, self.changed(data, capture_pct=50))["error"])
        self.assertEqual((b.read(LEVEL), b.read("/etc/other")), ("35\n", "other\n"))
        os.remove(b.dir + LEVEL + ".new")
        self.restored(b, self.changed(data, capture_pct=None))
        self.assertFalse(os.path.lexists(b.dir + LEVEL))
        for d in ("/srv/pki", "/var/lib/smartspotd/a/b", ""):
            with self.subTest(d):
                put(b, CONF, nodeconf.set_key(b.read(CONF), "reflector", "state_dir", d))
                put(b, LEVEL, "50\n")
                self.assertIsNone(json.loads(self.file(b).split(b"\n", 1)[1])["capture_pct"])

    # ---- the settings from before ------------------------------------------------------------------------------------------------

    def test_the_settings_from_before_are_kept_and_put_back(self):
        a, b = self.unit(), self.full()
        self.assertIs(self.ask(b, "backup-get")["card"]["before"], False)
        self.assertIn(backup.NOT_HERE, self.ask(b, "backup-look", before=True)["error"])
        full, was = settings(b), self.file(b)
        self.restored(b, self.file(a))
        empty = settings(b)
        self.assertEqual((mode(b.dir + KEPT), mode(b.dir + STATE)), (0o600, 0o700), "who may read them")
        kept = backup.read(b.read(KEPT).encode())
        self.assertEqual(other(kept, dict(backup.read(was), made=kept["made"])), [])
        self.assertIs(self.ask(b, "backup-get")["card"]["before"], True)
        self.put_back(b)
        self.assertEqual(other(settings(b), full), [])
        self.assertEqual(self.ask(b, "backup-get")["card"]["last"]["how"], "before")
        self.put_back(b)                                # and that can be undone in turn
        self.assertEqual(other(settings(b), empty), [])
        self.restored(b, self.changed(was, country="NL"))
        self.put_back(b)
        self.assertEqual(other(settings(b), empty), [], "one generation: what was there last")
        self.assertEqual([p for p in b.tree(STATE) if "before" in p], [KEPT])

    def test_a_configuration_that_was_wrong_can_be_put_back_as_it_was(self):
        """It was this unit's own, right or not: nothing is asked about it."""
        b = self.full()
        data = self.file(b)
        put(b, CONF, b.read(CONF) + "what is this\n[reflector4]\nstate_dir = /srv/pki\n")
        was = b.read(CONF)
        self.assertIn("not right at its line", self.look(b, self.changed(self.file(b), conf=lambda c: c + ["# x"]))["error"])
        self.restored(b, data)
        self.assertFalse("what is this" in b.read(CONF))
        self.program(b, lambda text: False)
        self.put_back(b)
        self.assertTrue(b.read(CONF) == was, "the configuration is not as it was")

    def test_a_step_that_fails_puts_all_of_it_back(self):
        a = self.unit()
        data = self.file(a)
        for name in backup.PARTS:
            for error, why in ((OSError(errno.ENOSPC, "No space left on device"), "No space left on device"), (Refused("It said no."), "It said no")):
                for earlier in (False, True):
                    with self.subTest(name, why=why, earlier=earlier):
                        b = self.full()
                        if earlier:
                            self.restored(b, self.changed(self.file(b), country="NL"))
                        was, kept, card = settings(b), b.read(KEPT), self.ask(b, "backup-get")["card"]
                        real, first = b.c.backup.parts[name], [True]

                        def fails(want, do, real=real, first=first, error=error):
                            if do and first and first.pop():
                                raise error
                            return real(want, do)

                        b.c.backup.parts[name] = fails
                        ans = self.restore(b, data)
                        self.assertEqual(ans, {"ok": False, "error": "The restore stopped: %s. The settings from before it are back." % why})
                        self.assertEqual(other(settings(b), was), [])
                        self.assertEqual((b.read(KEPT), self.ask(b, "backup-get")["card"]), (kept, card))
                        self.assertTrue(any("backup: a restore did not work" in line for line in b.logs))

    def test_what_cannot_be_put_back_is_said_and_can_be_tried_again(self):
        a, b = self.unit(), self.full()
        was, real = settings(b), b.c.backup.parts["country"]
        self.restored(b, self.changed(self.file(b), country="NL"))
        self.put_back(b)

        def fails(want, do):
            if do:
                raise OSError(errno.EIO, "Input/output error")
            return real(want, do)

        b.c.backup.parts["wifi"] = fails
        ans = self.restore(b, self.changed(self.file(a), country="DE"))
        self.assertEqual(ans["error"], "The restore stopped: Input/output error. The settings from before it are back, but not all: the Wi-Fi networks.")
        card = self.ask(b, "backup-get")["card"]
        self.assertEqual((card["before"], card["last"]["done"]), (True, False))
        b.c.backup.parts["wifi"] = b.c.backup._wifi         # pylint: disable=protected-access
        self.assertEqual(other(settings(b), was), [])

    def test_the_power_goes_in_the_middle(self):
        """The next start has some settings of the file and others from before: it says so, and the ones from before are all still there, also
        after the same file was restored once more."""
        a = self.unit()
        data = self.file(a)
        for name in backup.PARTS[1:]:
            for again in (False, True):
                with self.subTest(name, again=again):
                    b = self.full()
                    was = settings(b)

                    class Gone(BaseException):
                        pass

                    def dark(_want, _do):
                        raise Gone

                    b.c.backup.parts[name] = dark
                    with self.assertRaises(Gone):
                        with mock.patch.object(b.c.backup, "_plan", lambda want, mine: (want, dict.fromkeys(backup.PARTS, True), {})):
                            self.restore(b, data)
                    b.boot()
                    b.until(lambda b=b: b.state == "online" and b.c.net.lan, 60, "a network")
                    self.assertNotEqual(other(settings(b), was), [])
                    card = self.ask(b, "backup-get")["card"]
                    self.assertEqual((card["before"], card["last"]["done"]), (True, False))
                    if again:
                        self.restored(b, data)
                        self.assertIs(self.ask(b, "backup-get")["card"]["last"]["done"], True)
                    self.put_back(b)
                    self.assertEqual(other(settings(b), was), [])

    def test_the_power_goes_at_the_very_end(self):
        """Every setting is there and the note is not: the same file, or the ones from before, bring it to its end."""
        for again in (False, True):
            with self.subTest(again=again):
                b = self.full()
                was, data = settings(b), self.changed(self.file(b), country="NL", capture_pct=50, conf=lambda c: ["squelch = 1" if x.startswith("squelch") else x for x in c])
                hot = Hotspot(b.world)
                hot.takes = lambda old, new: "manual"
                hot.start()
                b.run(30)
                real = b.c.backup._note                     # pylint: disable=protected-access

                def note(rec, real=real):
                    if rec["done"]:
                        raise KeyboardInterrupt
                    real(rec)

                with mock.patch.object(b.c.backup, "_note", note), self.assertRaises(KeyboardInterrupt):
                    self.restore(b, data)
                b.run(30)
                self.assertIs(self.ask(b, "backup-get")["card"]["last"]["done"], False)
                if again:
                    self.assertEqual(self.look(b, data)["news"], {"cut": True})
                    self.assertEqual(self.restored(b, data)["news"], {"cut": True})
                    last = self.ask(b, "backup-get")["card"]["last"]
                    self.assertEqual((last["done"], last["apply"]["state"], last["level"]), (True, "manual", True), "a restart is needed, and nobody is told")
                    self.assertEqual(self.look(b, data)["news"], {})
                self.put_back(b)
                self.assertEqual(other(settings(b), was), [])
                self.assertIs(self.ask(b, "backup-get")["card"]["last"]["done"], True)

    def test_a_card_that_is_nearly_full(self):
        """A file is written whole, or it stays what it was (store.write_file): a card takes the first part of it, and says no to the rest."""
        b = self.full()
        path, real = b.dir + CONF, os.write
        was = b.read(CONF)
        with mock.patch.object(os, "write", lambda fd, data: real(fd, bytes(data[:1000]))):
            store.write_file(path, was + "# more\n", 0o660)
        self.assertTrue(b.read(CONF) == was + "# more\n", "a part of a file took the place of all of it")
        room = [1000]

        def full(fd, data):
            if not room:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(fd, bytes(data[:room.pop()]))

        with mock.patch.object(os, "write", full):
            with self.assertRaises(OSError):
                store.write_file(path, "x" * 5000, 0o660)
        self.assertTrue(b.read(CONF) == was + "# more\n", "a part of a file took the place of all of it")
        self.assertFalse(os.path.exists(path + ".new"), "what is left of it takes the room that is needed")

    # ---- the hotspot program -----------------------------------------------------------------------------------------------------

    def test_when_a_restart_is_needed(self):
        """Nothing is restarted from here, and what the hotspot program does with it is told as it is."""
        for takes, busy, sees, starts in (("restart", "", ["starting", "active"], 2), ("live", "", ["active"], 1), ("manual", "", ["manual"], 1), ("restart", "receiving", ["waiting"], 1)):
            with self.subTest(takes, busy=busy):
                b = self.full()
                hot = Hotspot(b.world)
                hot.takes = lambda old, new, takes=takes: takes
                hot.start()
                b.run(30)
                hot.busy = busy
                calls = len(b.world.calls)
                self.restored(b, self.changed(self.file(b), conf=lambda c: ["squelch       = 5" if x.startswith("squelch") else x for x in c]))
                self.assertEqual(self.ask(b, "backup-get")["card"]["last"]["apply"]["state"], "waiting")
                seen = []
                for _ in range(80):
                    b.run(1)
                    last = self.ask(b, "backup-get")["card"]["last"]
                    if last["apply"]["state"] not in seen + ["waiting"] or not seen and sees == ["waiting"]:
                        seen.append(last["apply"]["state"])
                self.assertEqual((seen, last["level"], len(hot.starts)), (sees, False, starts))
                self.assertEqual([argv for argv, _ in b.world.calls[calls:] if argv[0] == "systemctl" and argv[1] in ("start", "restart", "stop", "reboot", "poweroff")], [])
                # somebody saves another change: that is the one that counts from then on
                self.assertTrue(self.ask(b, "links-set", sets=[{"section": "node", "key": "location", "value": "Elsewhere"}])["ok"])
                self.assertIsNone(self.ask(b, "backup-get")["card"]["last"]["apply"])

    def test_a_receive_level_waits_for_a_start(self):
        b = self.full()
        hot = Hotspot(b.world)
        hot.start()
        b.run(30)
        self.restored(b, self.changed(self.file(b), capture_pct=50))
        last = self.ask(b, "backup-get")["card"]["last"]
        self.assertEqual((last["apply"], last["level"]), (None, True))
        b.run(60)
        self.assertIs(self.ask(b, "backup-get")["card"]["last"]["level"], True)
        hot.stop()
        b.run(2)
        hot.start()
        self.assertIs(self.ask(b, "backup-get")["card"]["last"]["level"], False)

    def test_a_configuration_the_hotspot_program_does_not_stay_up_with(self):
        """It comes back by itself, as after any other save (apply.py); and is said."""
        b = self.full()
        hot = Hotspot(b.world)
        hot.start()
        b.run(30)
        was = b.read(CONF)
        hot.bad = lambda text: "squelch       = 5" in text
        self.restored(b, self.changed(self.file(b), country="NL", conf=lambda c: ["squelch       = 5" if x.startswith("squelch") else x for x in c]))
        b.until(lambda: self.ask(b, "backup-get")["card"]["last"]["apply"]["state"] == "restored", 200, "the configuration from before")
        self.assertTrue(b.read(CONF) == was, "the configuration is not as it was")
        self.assertEqual(b.c.state.get("country"), "NL")

    # ---- who may read it ---------------------------------------------------------------------------------------------------------

    def test_no_password_is_anywhere_but_where_it_belongs(self):
        a, b = self.unit(), self.full()
        self.restored(b, self.file(a))
        self.put_back(b)
        self.restored(b, self.file(a))
        for secret in SECRETS:
            if secret != WIFI["Home"]:
                b.assert_secret_only_in(secret, [KEPT])
        self.put_back(b)
        nets = "/etc/NetworkManager/system-connections"
        for secret, where in ((CODE, [STATE + "/state.json", test_lan.ACCESS, "/run/issue.d/smartspot-code.issue"]), (PASS, [STATE + "/state.json", test_lan.ACCESS]),
                              (LINKS[0], [CONF]), (LINKS[3], [CONF]),
                              (WIFI["Field"], [p for p, text in b.tree(nets).items() if "ssid=70;105;101;108;100;" in text])):
            with self.subTest(n=SECRETS.index(secret)):
                b.assert_secret_only_in(secret, where)

    def test_a_key_file_that_is_as_it_was_written(self):
        """netctl.station_of() is the way back of station_keyfile(), and takes nothing else for one."""
        for ssid, psk, hidden, sae in (("Field", "of no network 1", False, False), (" sp;ce=\\ ", " lead;ing \\s and \\\\ trail ", True, True), ("Café ☕", "", False, False),
                                       ("Home", "é" * 20, True, False), ("x" * 32, "0" * 64, False, False)):
            with self.subTest(ssid):
                text = netctl.station_keyfile("0b2f08c5-0000-4000-8000-000000000001", ssid.encode(), psk, hidden, sae)
                self.assertEqual(netctl.station_of(text), (ssid.encode(), psk, hidden, sae and bool(psk)))
                for other in (text + "x=1\n", text.replace("[ipv4]", "[ipv4]\ndns=192.0.2.1;"), text[:-5], "", text.replace("ssid=", "ssid=999;")):
                    self.assertIsNone(netctl.station_of(other))


def multipart(token, data, name="settings.txt", mark="----x"):
    """The form as browsers send it."""
    return ("multipart/form-data; boundary=" + mark, b"--%s\r\nContent-Disposition: form-data; name=\"token\"\r\n\r\n%s\r\n--%s\r\nContent-Disposition: form-data; name=\"file\"; "
            b"filename=\"%s\"\r\nContent-Type: text/plain\r\n\r\n%s\r\n--%s--\r\n" % (mark.encode(), token.encode(), mark.encode(), name.encode(), data, mark.encode()))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_lan.Pages):
    HOST, AT, ORIGIN = "smartspot.local", test_lan.ETH, "http://smartspot.local"

    def setUp(self):
        self.signed = {}                                                    # what the pages need from who is signed in
        self.start_unit()
        self.addCleanup(self.told_nobody)

    def start_unit(self, conf=""):
        b = self.online_on_the_cable(conf=conf)
        put(b, CONF, example("a"))
        fill(b)
        b.c.request({"op": "hostname-set", "name": "smartspot"}, False)     # (the name the tests ask for)
        self.run_for(5)

    def told_nobody(self):
        no_secrets(self, self.b, self.responses + self.unit.logs)

    def sign(self, code=CODE):
        """Signs in: the cookie. What a page then asks with is in self.signed."""
        cookie = self.sign_in(code, host=self.HOST, address=self.AT)
        self.assertTrue(cookie)
        self.signed = {"cookie": cookie, "token": self.token(cookie=cookie, host=self.HOST, address=self.AT)}
        return cookie

    def page(self, path="/setup/", cookie=None):
        return self.http("GET", path, host=self.HOST, address=self.AT, cookie=cookie or self.signed.get("cookie"))

    def section(self, cookie=None):
        text = self.page(cookie=cookie)[2]
        return text.split("<h2>Backup and restore</h2>")[1].split("</section>")[0] if "Backup and restore" in text else None

    def post(self, path, form=None, **kw):
        return self.http("POST", path, dict({"token": self.signed["token"]}, **(form or {})), **dict({"host": self.HOST, "address": self.AT, "cookie": self.signed["cookie"]}, **kw))

    def send(self, path, kind, body, cookie=None, origin=None):
        """(status, headers, the answer as bytes) of something that is no plain form. Not kept, as http() keeps what it gets: it may be the file."""
        self.unit.sync()
        conn = http.client.HTTPConnection("127.0.0.1", self.unit.port(self.AT), timeout=20)
        with contextlib.closing(conn):
            conn.request("POST", path, body, {"Host": self.HOST, "Content-Type": kind, "Origin": origin or self.ORIGIN, "Cookie": self.signed.get("cookie", "") if cookie is None else cookie})
            r = conn.getresponse()
            got = r.read()
        self.unit.sync()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, got

    def download(self):
        status, headers, data = self.send("/backup", "application/x-www-form-urlencoded", b"token=" + self.signed["token"].encode())
        self.assertEqual(status, 200)
        return data, headers

    def upload(self, data, name="settings.txt", token=None, **kw):
        status, headers, text = self.send("/restore", *multipart(token or self.signed["token"], data, name), **kw)
        self.responses.append(repr(headers) + text.decode())
        return status, headers, text.decode()

    def ticket(self):
        """The question, and the number in its forms."""
        status, _, text = self.page(backuppage.PAGE)
        self.assertEqual(status, 200)
        return re.search(r"action=/restore-confirm>.*?name=ticket value='([0-9a-f]{32})'", text).group(1), text

    def later(self, seconds=2):
        self.run_for(seconds)

    def pick(self, data, name="settings.txt"):
        status, headers, _ = self.upload(data, name)
        self.assertEqual((status, headers.get("location")), (303, backuppage.PAGE), self.said())
        return self.ticket()

    def said(self):
        return self.flash(host=self.HOST, address=self.AT, cookie=self.signed["cookie"])

    def yes(self, data):
        ticket, _ = self.pick(data)
        self.later()
        status, _, text = self.post("/restore-confirm", {"ticket": ticket})
        self.assertEqual(status, 200)
        return text

    # ---- who has it --------------------------------------------------------------------------------------------------------------

    def test_a_guest_has_nothing_of_it(self):
        """Not on the page, not by asking for it, and not with what is left of a session."""
        b = self.b
        cookie = self.sign()
        data, _ = self.download()
        ticket, _ = self.pick(Unit.changed(data, country="NL"))
        self.later()
        gone = self.sign()                                      # another one, who signs out again
        old = dict(self.signed)
        self.post("/logout")
        guests = {"nobody": "", "a cookie that is none": "smartspot_setup=" + "A" * 32, "who signed out": gone}
        was = files(b)
        for who, had in guests.items():
            with self.subTest(who):
                text = self.http("GET", "/setup/", host=self.HOST, address=self.AT, cookie=had)[2]
                self.assertIn("<h2>Sign in</h2>", text)
                for word in ("Backup", "/backup", "Restore", "restore"):
                    self.assertNotIn(word, text)
                for token in (old["token"], self.token(host=self.HOST, address=self.AT)):
                    status, headers, got = self.send("/backup", "application/x-www-form-urlencoded", b"token=" + token.encode(), cookie=had)
                    self.assertEqual(status, 403)
                    self.assertNotIn("content-disposition", headers)
                    self.assertFalse(b"settings backup" in got, "a guest has the file")
                    self.assertEqual(self.upload(Unit.changed(data, country="NL"), token=token, cookie=had)[0], 403)
                    self.assertEqual(self.upload(b"x" * 3000000, token=token, cookie=had)[0], 403)
                    for path, more in (("/restore-before", {}), ("/restore-confirm", {"ticket": ticket}), ("/restore-cancel", {"ticket": ticket})):
                        self.assertEqual(self.http("POST", path, dict(more, token=token), host=self.HOST, address=self.AT, cookie=had)[0], 403)
                status, headers, _ = self.http("GET", backuppage.PAGE, host=self.HOST, address=self.AT, cookie=had)
                self.assertEqual((status, headers["location"]), (303, "/setup/"))
        for path in ("/backup", "/restore", "/restore-before", "/restore-confirm"):
            self.assertEqual(self.page(path, cookie)[0], 404, "a page that is only a form's: " + path)
        self.assertEqual(other(files(b), was), [])

    def test_the_setup_network_has_nothing_of_it(self):
        b = self.b
        self.sign()
        data, _ = self.download()
        b.world.cable = False
        self.until(lambda: b.ap_up() and self.reachable("ap"), 200, "the pages of the setup network")
        text = self.http("GET", "/", address="ap")[2]
        for word in ("Backup", "/backup", "Restore", "/restore"):
            self.assertNotIn(word, text)
        token, was = self.token(address="ap"), files(b)
        self.HOST, self.AT, self.ORIGIN = "127.0.0.1", "ap", "http://127.0.0.1"
        for path in ("/backup", "/restore-before", "/restore-confirm"):
            self.assertEqual(self.http("POST", path, {"token": token, "ticket": "0" * 32}, address="ap")[0], 404)
        self.assertEqual(self.upload(data, token=token)[0], 413)
        self.assertEqual(self.upload(b"x", token=token)[0], 403)
        self.assertEqual(other(files(b), was), [])

    def test_a_form_of_another_site_or_an_old_page(self):
        b = self.b
        self.sign()
        data, _ = self.download()
        was = files(b)
        for what, kw, want in (("another site", {"origin": "http://evil.example"}, 403), ("no page's", {"origin": "null"}, 403), ("an old page", {"token": "x" * 24}, 403)):
            with self.subTest(what):
                self.assertEqual(self.upload(data, **kw)[0], want)
                if "origin" in kw:
                    status, headers, _ = self.send("/backup", "application/x-www-form-urlencoded", b"token=" + self.signed["token"].encode(), **kw)
                    self.assertEqual((status, headers.get("content-disposition")), (want, None))
        self.assertEqual(self.post("/backup", {"token": "x" * 24})[0], 403)
        self.assertEqual(other(files(b), was), [])

    # ---- the section -------------------------------------------------------------------------------------------------------------

    def test_the_section(self):
        self.sign()
        text = self.page()[2]
        heads = [re.sub("<.*", "", x).strip() for x in re.findall(r"<h2>(.*?)</h2>", text)]
        self.assertEqual(heads[-3:], ["Tailscale", "Backup and restore", "Power"])
        section = self.section()
        self.assertIn("It leaves out logs, the installed software and the operating system, the certificates of the reflectors (a new card asks for new ones), and "
                      "Tailscale, private HTTPS included: with its node keys (<code>/var/lib/tailscale</code>) another unit would pass for this one.", section)
        self.assertIn("The passwords are in it", section)
        self.assertIn("action=/backup>", section)
        self.assertIn("<form method=post action=/restore enctype=multipart/form-data>", section)
        self.assertNotIn("/restore-before", section, "there is nothing to put back yet")
        self.assertNotIn("Last time", section)
        self.assertNotIn("<script", section)

    def test_the_download(self):
        self.sign()
        data, headers = self.download()
        self.assertEqual((headers["content-type"], headers["cache-control"], headers["x-content-type-options"]), ("application/octet-stream", "no-store", "nosniff"))
        self.assertRegex(headers["content-disposition"], r'\Aattachment; filename="smartspot-settings-[0-9]{4}-[0-9]{2}-[0-9]{2}\.txt"\Z')
        got = backup.read(data)
        self.assertEqual(([n["ssid"] for n in got["wifi"]], got["hostname"]), (["Field", "Open air", "Shed"], "smartspot"))
        for secret in SECRETS:
            if secret != WIFI["Home"]:
                self.assertTrue(secret in data.decode(), "without it a restore cannot bring the unit back")
        self.assertIn("backup: the settings of this unit were downloaded", self.b.logs)

    # ---- a restore ---------------------------------------------------------------------------------------------------------------

    def test_the_file_brings_the_same_settings_back(self):
        """Nothing before the yes; and then everything, on the unit as somebody has it by then."""
        b = self.b
        self.sign()
        was = settings(b)
        data, _ = self.download()
        for form in (("/callsign", {"callsign": "ON0XYZ-7"}), ("/setup-passphrase", {"passphrase": "another one of the tests"}), ("/ssh-add", {"key": ed25519(4)})):
            self.assertEqual(self.post(*form)[0], 303)
        for button in json.loads(b.read(STATE + "/buttons.json"))["buttons"]:
            b.c.request({"op": "buttons-remove", "id": button["id"]}, False)
        self.run_for(3)
        now = files(b)
        ticket, text = self.pick(data, "my <unit>.txt")
        self.assertIn("my &lt;unit&gt;.txt", text)
        for line in ("the callsign", "the buttons of the dashboard: 0 now, 1 then", "the SSH keys, so who may log in to this unit: 1 goes", "the passphrase of the setup network"):
            self.assertIn("<li>%s</li>" % line, text)
        self.later()
        self.assertEqual(other(files(b), now), [], "something was written before anybody said yes")
        status, _, text = self.post("/restore-confirm", {"ticket": ticket})
        self.assertEqual(status, 200)
        self.assertIn("The settings are restored", text)
        self.assertIn("does not restart by itself", text)
        self.assertEqual(other(settings(b), was), [])
        self.assertEqual(self.post("/restore-confirm", {"ticket": ticket})[2], text, "the same click again")

    def test_a_bad_file_is_refused(self):
        b = self.b
        self.sign()
        data, _ = self.download()
        was = files(b)
        for name, one, why in (("a photo", b"\xff\xd8\xff\xe0" * 1000, backup.NOT_ONE), ("another format", data.replace(b"format 1", b"format 2", 1), "of format 2"),
                               ("a path for a member", Unit.changed(data, **{"../../etc/passwd": "x"}), "not one of the settings of a unit"),
                               ("certificates somewhere else", Unit.changed(data, conf=lambda c: c + ["[reflector3]", "state_dir = /var/lib/smartspotd/../../x"]), "a directory under"),
                               ("too large", data + b" " * backup.MAX_FILE, "larger than"), ("much too large", b"x" * 5000000, "larger than"), ("nothing", b"", "Choose the file")):
            with self.subTest(name):
                status, headers, _ = self.upload(one)
                self.assertEqual((status, headers["location"]), (303, "/setup/"))
                bad, text = self.said()
                self.assertTrue(bad)
                self.assertIn(why, text)
                self.assertIn("Nothing was changed", text)
                self.assertEqual(other(files(b), was), [])
                self.assertEqual(self.page(backuppage.PAGE)[0], 303, "a question about a file that was refused")
        self.assertEqual(self.upload(data)[1]["location"], "/setup/")
        self.assertEqual(self.said(), (False, "This unit has exactly these settings already: nothing was changed."))

    def test_the_settings_from_before_are_put_back_from_the_page(self):
        b = self.b
        self.sign()
        was = settings(b)
        data, _ = self.download()
        self.yes(Unit.changed(data, country="NL", buttons=[], wifi=[], conf=lambda c: ["squelch = 1" if x.startswith("squelch") else x for x in c]))
        now = settings(b)
        self.assertNotEqual(other(now, was), [])
        section = self.section()
        self.assertIn("action=/restore-before>", section)
        self.assertRegex(section, r"Last time: [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} UTC, restored from a file\.")
        status, headers, _ = self.post("/restore-before")
        self.assertEqual((status, headers["location"]), (303, backuppage.PAGE))
        ticket, text = self.ticket()
        self.assertIn("the settings that this unit had before the last restore", text)
        self.later()
        self.assertEqual(other(settings(b), now), [])
        self.assertIn("The settings are restored", self.post("/restore-confirm", {"ticket": ticket})[2])
        self.assertEqual(other(settings(b), was), [])
        self.assertIn("the settings from before were put back", self.section())

    def test_no_and_every_other_way_not_to_say_yes(self):
        b = self.b
        self.sign()
        data = Unit.changed(self.download()[0], country="NL")
        was = files(b)

        def refused(path, form, kind=303, said=None, **kw):
            self.assertEqual(self.post(path, form, **kw)[0], kind)
            if said:
                self.assertEqual(self.said()[1], said)
            self.assertEqual(other(files(b), was), [])

        ticket, _ = self.pick(data)
        self.later()
        refused("/restore-cancel", {"ticket": ticket}, said=backuppage.CALLED_OFF)
        refused("/restore-confirm", {"ticket": ticket}, said=backuppage.CLOSED.replace("'", "&#x27;"))
        first, _ = self.pick(data)
        ticket, text = self.pick(data)                          # the file is picked again: that is another question
        self.assertNotIn("Nothing has been done yet: that click", text)
        self.later()
        refused("/restore-confirm", {"ticket": first}, said=backuppage.CLOSED)
        refused("/restore-confirm", {"ticket": "0" * 32}, said=backuppage.CLOSED)
        for form in ({}, {"ticket": "x"}, {"ticket": ticket, "more": "1"}):
            refused("/restore-confirm", form, 400)
        ticket, _ = self.pick(data)                             # a double click: the second one came down on the yes
        refused("/restore-confirm", {"ticket": ticket})
        self.assertIn("that click came right behind the one before it", self.ticket()[1])
        mine = dict(self.signed)                                # somebody else who is signed in, with the number of this question
        self.sign()
        self.later()
        refused("/restore-confirm", {"ticket": ticket}, said=backuppage.CLOSED)
        self.signed = mine
        self.later(backuppage.OPEN + 1)                         # and nobody says anything for a while
        was = files(b)
        self.assertEqual(self.page(backuppage.PAGE)[0], 303)
        self.assertEqual(self.said(), (False, backuppage.RAN_OUT))
        refused("/restore-confirm", {"ticket": ticket}, said=backuppage.CLOSED)
        ticket, _ = self.pick(data)
        self.later(backuppage.OPEN + 1)
        was = files(b)
        refused("/restore-confirm", {"ticket": ticket}, said=backuppage.CLOSED)
        self.assertEqual([s["restore"] for s in self.unit.lan.shared.sessions.values() if s.get("restore")], [])

    def test_the_file_is_let_go_with_its_question(self):
        self.sign()
        data = Unit.changed(self.download()[0], country="NL")
        self.pick(data)
        q = next(s["restore"] for s in self.unit.lan.shared.sessions.values() if s.get("restore"))
        self.assertIn("file", q.req)
        self.later(backuppage.OPEN + 1)
        self.page()                                             # any page of anybody
        self.assertIsNone(q.req)
        ticket, _ = self.pick(data)
        q = next(s["restore"] for s in self.unit.lan.shared.sessions.values() if s.get("restore"))
        self.later()
        self.post("/restore-confirm", {"ticket": ticket})
        self.assertIsNone(q.req)

    def test_another_setup_code_signs_the_others_out(self):
        b = self.b
        self.sign()
        data = Unit.changed(self.download()[0], setup_code="another code of the tests")
        other = self.signed["cookie"]
        self.sign()
        self.assertIsNotNone(self.section(other))
        self.assertIn("the setup code of those settings", self.yes(data))
        self.assertEqual(b.c.net.claim, "another code of the tests")
        self.assertIsNotNone(self.section(), "who restored it is still signed in")
        self.assertIsNone(self.section(other))

    def test_another_name(self):
        """The unit is somewhere else on the network afterwards: the page says where, and nothing that is not so."""
        self.sign()
        text = self.yes(Unit.changed(self.download()[0], hostname="shack"))
        self.assertIn("The unit is called shack now", text)
        self.assertIn("http://shack.local/setup/", text)
        self.assertNotIn("the hotspot, the callsign, the setup code and the networks are as they were", text)
        self.assertIn("No restart is needed", text)
        self.assertEqual(self.b.read("/etc/hostname"), "shack\n")

    def test_it_did_not_work(self):
        b = self.b
        self.sign()
        data = Unit.changed(self.download()[0], country="NL")
        was = settings(b)
        with mock.patch.object(b.c.net, "set_country", side_effect=Refused("The country could not be set: it said no")):
            ticket, _ = self.pick(data)
            self.later()
            for _ in range(2):                                  # the same click again hears the same
                self.assertEqual(self.post("/restore-confirm", {"ticket": ticket})[0], 303)
                self.assertEqual(self.said(), (True, "The restore stopped: The country could not be set: it said no. The settings from before it are back."))
        self.assertEqual(other(settings(b), was), [])
        self.assertNotIn("Last time", self.section())

    def test_when_a_restart_is_needed_the_page_says_so(self):
        self.sign()
        self.yes(Unit.changed(self.download()[0], conf=lambda c: ["squelch = 1" if x.startswith("squelch") else x for x in c]))
        for state, words in (("manual", "<b>A restart is needed.</b> The hotspot program still runs on the settings from before. Reboot under Power, below; or, to start only the "
                                        "hotspot program again, save the callsign above: the unit stays on."),
                             ("active", "The hotspot program runs on these settings."), ("waiting", "as soon as nobody is talking"), ("stopped", "does not run now"),
                             ("restored", "has that part from before again"), ("failed", "does not stay up"), ("starting", "is starting"), ("unknown", "cannot be told")):
            with self.subTest(state):
                word = self.b.c.state.get("restore")["word"]
                with mock.patch.object(self.b.c.links, "look", lambda state=state, word=word: {"id": word, "state": state, "why": ""}):
                    section = self.section()
                self.assertIn(words, section)
                self.assertEqual("A restart is needed" in section, state == "manual")
                self.assertNotIn("squelch", section)
        self.assertEqual(set(backuppage.STATES), set(daemon.Apply.look.__globals__["STATES"]), "a word of apply.py that the page has no text for")
        with mock.patch.object(self.b.c.backup, "card", lambda: {"last": {"at": 1, "how": "file", "done": False}, "before": True, "others": []}):
            self.assertIn("The last restore did not come to its end", self.section())
        with mock.patch.object(self.b.c.backup, "card", lambda: {"last": {"at": 1, "how": "file", "done": True, "apply": None, "level": True}, "before": True, "others": []}):
            self.assertIn("<b>A restart is needed.</b> The hotspot program still has the receive level from before.", self.section())

    # ---- how it travels ----------------------------------------------------------------------------------------------------------

    def test_the_form_with_the_file_is_exactly_that(self):
        kind, body = multipart("tok", b"a\r\n--b\r\n\r\nc\n")
        self.assertEqual(backuppage.parts(kind, body), ("tok", "settings.txt", b"a\r\n--b\r\n\r\nc\n"))
        self.assertEqual(backuppage.parts('Multipart/Form-Data;boundary="----x"', body)[0], "tok")
        two = body.replace(b"--------x--", b"------x")
        for what, k, one in (("no form", "text/plain", body), ("no boundary", "multipart/form-data", body), ("another boundary", "multipart/form-data; boundary=y", body), ("cut off", kind, body[:-8]),
                             ("nothing", kind, b""), ("something before it", kind, b"x\r\n" + body), ("something behind it", kind, body + b"x"), ("no token", kind, body.replace(b'"token"', b'"other"')),
                             ("no file", kind, body.replace(b'"file"', b'"token"')), ("a token with a file's name", kind, body.replace(b'name="token"', b'name="token"; filename="x"')),
                             ("a file without a name", kind, body.replace(b'; filename="settings.txt"', b"")), ("a head that is none", kind, body.replace(b"Content-Disposition", b"X")),
                             ("one more field", kind, two.replace(b"------x--", b"------x\r\nContent-Disposition: form-data; name=\"more\"\r\n\r\n1\r\n------x--"))):
            with self.subTest(what):
                self.assertIsNone(backuppage.parts(k, one))
        self.sign()
        was = files(self.b)
        status, _, _ = self.send("/restore", "application/x-www-form-urlencoded", b"token=" + self.signed["token"].encode() + b"&file=x")
        self.assertEqual((status, files(self.b)), (400, was))

    def test_only_a_file_may_be_that_large(self):
        """What the pages ask of the controller has the bound it had, but for the two requests that bring a file."""
        self.assertLess(len(base64.b64encode(b"x" * backup.MAX_FILE)) + 200, daemon.MAX_BACKUP)
        env = self.b.env
        self.assertEqual(daemon.ask(env, {"op": "status", "x": "x" * 40000}), {"ok": False, "error": "Bad request"})
        self.assertEqual(daemon.ask(env, {"op": "ping"}), {"ok": True})
        self.assertIn(backup.NOT_ONE, daemon.ask(env, {"op": "backup-look", "file": base64.b64encode(b"x" * backup.MAX_FILE).decode()})["error"])
        self.assertIn("ok", daemon.ask(env, {"op": "ping"}))

    def test_the_largest_file_there_is(self):
        self.sign()
        data = Unit.changed(self.download()[0], country="NL")
        self.assertIn("The settings are restored", self.yes(data + b" " * (backup.MAX_FILE - len(data))))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Frontend(Pages):
    """All of that through an HTTPS frontend that the owner has set up: the same session, the same question, the same file."""
    HOST, AT, ORIGIN = FRONT, "front", "https://" + FRONT

    def start_unit(self, conf=""):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        super().start_unit("https_frontend_host = %s\nhttps_frontend_port = %d\n" % (FRONT, port))
        real = self.unit.port
        self.unit.port = lambda address: port if address == "front" else real(address)

    def test_the_setup_network_has_nothing_of_it(self):
        self.skipTest("the setup network has no frontend: class Pages")

    def test_another_name(self):
        """This address is the frontend's, and stays."""
        self.sign()
        text = self.yes(Unit.changed(self.download()[0], hostname="shack"))
        self.assertIn("The unit is called shack now", text)
        self.assertIn("This address stays as it is: <a href='/setup/'>back to the System page</a>", text)
        self.assertIsNotNone(self.section())


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Same(unittest.TestCase):
    """What is written in more than one place."""

    def source(self, path):
        with open(SRC + "/" + path, encoding="utf-8") as f:
            return f.read()

    def test_every_key_that_takes_a_text_is_known_for_what_it_is(self):
        """A key of the configuration that takes any text may name a program, a file or a device: such a one is the unit's own (backup.OWN), or it is
        known here to name none. A new one in src/config.c is neither, until somebody has looked at it."""
        known = {"domain", "host", "auth_key", "username", "name", "monitor_tgs", "callsign", "sysop", "location", "latitude", "longitude", "locator", "cert_email", "passphrase",
                 "master_host", "description", "url", "software_id", "package_id", "password", "register_host", "reflector", "my_suffix", "directory_host", "default_call",
                 "state_dir"}                       # (that one is looked at by itself: Unit.test_a_directory_for_certificates)
        own = {"alsa_device", "tts_cmd", "chip", "socket_path", "tcp_compat", "state_file", "helper_path", "bind", "token", "web_root", "ambe_device", "user_db", "user_db_url",
               "plugin", "serial_port"}
        text = self.source("src/config.c")
        found = set(re.findall(r'!strcmp\(key, "([a-z0-9_.]+)"\)\)\s*\{?\s*(?:snprintf|strncpy|strcpy|memcpy|copy_str)\(', text))
        self.assertGreater(len(found), 25)
        self.assertEqual(found - known - own, set(), "a key of src/config.c that takes any text: is it the unit's own (backup.OWN)?")
        self.assertIn('!strcmp(key, "plugin")', text)
        for section, key in (("audio", "alsa_device"), ("audio", "tts_cmd"), ("gpio", "chip"), ("control", "web_root"), ("control", "helper_path"), ("control", "token"),
                             ("vocoder", "plugin"), ("vocoder", "backend"), ("brandmeister", "ambe_device"), ("brandmeister", "user_db"), ("brandmeister", "user_db_url"),
                             ("dstar", "ambe_device"), ("dstar10", "ambe_device"), ("ysf2", "ambe_device"), ("fusion", "ambe_device"), ("radio.main", "serial_port")):
            with self.subTest(section=section, key=key):
                self.assertTrue(backup._among(backup.OWN, section, key))               # pylint: disable=protected-access

    def test_a_line_is_read_as_the_hotspot_program_reads_it(self):
        text = self.source("src/config.c").split("int config_load(")[1].split("\n}")[0]
        self.assertIn("char section[%d]" % (backup.SECTION + 1), text)
        self.assertIn("char line[%d]" % (backup.LINE + 2), text)
        self.assertIn("util_state_path(cfg.reflector[0].state_dir, \"capture_pct\"", self.source("src/main.c"))

    def test_what_an_image_sets_for_its_board_stays_that_boards(self):
        text = self.source("image/customize.sh")
        for section, key in re.findall(r'set_key\(text, "([a-z]+)", "([a-z_]+)"', text):
            with self.subTest(section=section, key=key):
                self.assertTrue(backup._among(backup.OWN, section, key))               # pylint: disable=protected-access

    def test_the_hotspot_program_would_start_with_the_stand_in(self):
        """The two callsigns with which it does not are none and the one of the image."""
        self.assertIn("if (cfg->node.callsign[0] == '\\0' || !strcasecmp(cfg->node.callsign, \"%s\")) {" % nodeconf.PLACEHOLDER,
                      self.source("src/config.c").split("int config_validate(")[1])
        self.assertNotIn(backup.STAND_IN.upper(), ("", nodeconf.PLACEHOLDER))


if __name__ == "__main__":
    unittest.main()
