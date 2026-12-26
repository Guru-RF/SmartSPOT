#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The dashboard's Buttons tab behind the setup pages: shortcuts with a title
of the owner's own, each to one link of the hotspot program and one talkgroup
(module, node, station, room) there.

Three layers, each asked on its own:

  Model        buttons.py on a configuration in text: what can be chosen, what
               is refused, and what becomes of a button when its link is
               changed afterwards: it goes where it went or nowhere. The links
               had aliases once: a button made from one before they were
               retired, that could not be put right (test_retire.py), does
               nothing and says how to put it right.
  Asked        the controller's three requests (buttons-get, buttons-put,
               buttons-remove): where the buttons are kept, and that nothing
               else is touched: not the hotspot program's configuration, not
               the program.
  Pages        the real pages over HTTP, as in test_links.py: who gets
               /dashboard/buttons and who does not. That a click selects the
               right thing: tests/web/buttons_test.js, tests/radio/test_select.c
               and the class Buttons of tests/apply/test_rig.py.

Every callsign, key and password here is made up. The last two classes open
sockets, so they only run in the tests container without a network.
"""
import json
import os
import re
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_links import card, portal_idle, sets                     # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apply, buttons, links, portal          # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

SECRETS = ("made-up-reflector-key-41", "made-up-bm-passphrase-52", "made-up-asl-secret-63", "made-up-echolink-pass-74", "made-up-admin-pass-85")

# every kind of link, two reflectors and two D-STAR links among them; the third reflector has no digit, the first Fusion link is off
CONF = """# SmartSPOT: a card in use (every value here is made up)
[node]
callsign      = ON0TST-HS

[reflector]
domain        = be.svx.example          # SRV lookup
auth_mode     = authkey
auth_key      = %s
name          = Belgium
alias         = 8 Regio
alias         = 54 Vlaanderen

[reflector2]
host          = uk.svx.example
port          = 5301
auth_mode     = authkey
auth_key      = made-up-reflector-key-41
name          = UK
alias         = 8 Repeaters

[reflector3]
host          = late.svx.example
auth_mode     = authkey
auth_key      = made-up-reflector-key-41

[brandmeister]
enabled       = true
radio_id      = 2060000
passphrase    = %s
default_tg    = 2061
master_host   = 2061.master.brandmeister.network
alias         = 8 Region

[allstar]
enabled       = true
node          = 60000
password      = %s

[dstar]
enabled       = true
alias         = 3 Third
alias         = 40 Nowhere

[dstar2]
enabled       = true
host          = dcs012.example
reflector     = DCS012

[echolink]
enabled       = true
callsign      = ON0TST-L
password      = %s
alias         = 61 ON0AAA-R Antwerpen
alias         = 62 ON0BBB-R

[fusion]
enabled       = false
host          = off.example

[fusion2]
enabled       = true
host          = ysf.example
alias         = 21 Room
alias         = 4711 Much

[slots]
1 = svxlink ++
2 = bm
3 = asl
4 = svxlink2
5 = dstar
6 = dstar2
7 = el
8 = ysf2
9 = ysf

[control]
enabled       = on
bind          = 127.0.0.1:9999
password      = %s
""" % SECRETS

BE, UK = "be.svx.example", "uk.svx.example port 5301"
DCS011, DCS012 = "DCS011 dcs011.xreflector.net port 30051", "DCS012 dcs012.example port 30051"
YSF = "ysf.example port 42000"


def ask(title="SVX Repeaters", section="reflector2", dest=UK, by="number", target="8", call="", at=""):
    """What the page sends for one button; at: the one that is changed."""
    return {"id": at, "title": title, "section": section, "dest": dest, "by": by, "target": target, "call": call}


def swap(old, new, text=CONF):
    assert text.count(old) == 1, old
    return text.replace(old, new)


class Model(unittest.TestCase):
    """buttons.py by itself."""

    def put(self, saved, text=CONF, **kw):
        return buttons.put(links.view(text), saved, ask(**kw))

    def one(self, text=CONF, **kw):
        """One button, made on CONF, as it is shown when the configuration is text."""
        saved = self.put([], **kw)[0]
        shown = buttons.view(links.view(text), saved)["buttons"]
        self.assertEqual(len(shown), 1, "a button that cannot be used is shown all the same")
        self.assertEqual((shown[0]["target"], shown[0]["call"], shown[0]["section"], shown[0]["dest"]),
                         (saved[0]["target"], saved[0]["call"], saved[0]["section"], saved[0]["dest"]), "it was given another target")
        return shown[0]

    def refused(self, saved=(), **kw):
        with self.assertRaises(Refused) as c:
            self.put(list(saved), **kw)
        self.assertNotEqual(str(c.exception), "Bad request", "that says nothing to who typed it: %r" % (kw,))
        return str(c.exception)

    def test_the_links_there_are_to_choose_from(self):
        got = buttons.view(links.view(CONF), [])
        self.assertEqual(got["buttons"], [])
        self.assertEqual([(x["section"], x["link"], x["kind"], x["name"], x["dest"], x["slot"]) for x in got["links"]], [
            ("reflector", "svxlink", "svxlink", "Belgium", BE, 1), ("reflector2", "svxlink2", "svxlink", "UK", UK, 4),
            ("reflector3", "svxlink3", "svxlink", "", "late.svx.example port 5300", None),
            ("brandmeister", "brandmeister", "brandmeister", "", "BrandMeister", 2), ("allstar", "allstar", "allstar", "", "AllStar", 3),
            ("dstar", "dstar", "dstar", "DCS011", DCS011, 5), ("dstar2", "dstar2", "dstar", "DCS012", DCS012, 6),
            ("echolink", "echolink", "echolink", "", "EchoLink", 7), ("fusion2", "fusion2", "fusion", "", YSF, 8)],
            "the ones that are set up, in the order of the configuration; one that is switched off is none")
        by = {x["section"]: x for x in got["links"]}
        self.assertEqual([x["section"] for x in got["links"] if x["why"]], ["reflector3"])
        self.assertIn("digit", by["reflector3"]["why"])
        self.assertEqual([x["section"] for x in got["links"] if "aliases" in x], [], "the aliases are retired: none to choose from")
        self.assertEqual({x["kind"]: (x["low"], x["high"]) for x in got["links"]}, {
            "svxlink": (1, 4294967295), "brandmeister": (1, 16777215), "allstar": (1, 4294967295), "dstar": (1, 26), "echolink": (1, 9999999), "fusion": (0, 99)})
        text = json.dumps(got)
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_where_a_link_goes(self):
        """The words are those of the hotspot program: it is asked about the same configurations (tests/radio/test_select.c)."""
        with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "tests", "radio", "goes.txt"), encoding="utf-8") as f:
            blocks = re.findall(r"((?:^> .*\n)+)((?:^(?!> ).*\n)*)", f.read(), re.M)
        n = 0
        for wanted, conf in blocks:
            nets = links.view(conf)["networks"]
            for token, want in re.findall(r"^> (\w+) = ?(.*)$", wanted, re.M):
                self.assertEqual(buttons.goes(nets[token.replace("svxlink", "reflector")]), want, conf)
                n += 1
        self.assertGreaterEqual(n, 24)

    def test_where_a_link_of_this_unit_goes(self):
        for old, new, section, want in (
                ("", "", "reflector", BE), ("", "", "reflector2", UK), ("", "", "dstar", DCS011), ("", "", "echolink", "EchoLink"),
                ("domain        = be.svx.example          # SRV lookup\n", "domain = be.svx.example\nhost = 198.51.100.1\n", "reflector", BE),
                ("host          = uk.svx.example\n", "host = uk.example:5310, other.example\n", "reflector2", "uk.example:5310, other.example port 5301"),
                ("master_host   = 2061.master.brandmeister.network\n", "", "brandmeister", "BrandMeister"),
                ("2061.master.brandmeister.network", "2062.Master.BrandMeister.Network", "brandmeister", "BrandMeister"),
                ("2061.master.brandmeister.network", "notbrandmeister.network", "brandmeister", "notbrandmeister.network port 62031"),
                ("2061.master.brandmeister.network", "brandmeister.network.example", "brandmeister", "brandmeister.network.example port 62031"),
                ("reflector     = DCS012\n", "reflector     =\n", "dstar2", "dcs012.example port 30051")):
            text = swap(old, new) if old else CONF
            self.assertEqual(buttons.goes(links.view(text)["networks"][section]), want, new)

    def test_a_button_to_a_number(self):
        saved, num, changed = self.put([])
        self.assertTrue(changed)
        self.assertRegex(num, r"^[0-9a-f]{8}$")
        self.assertEqual(saved, [{"id": num, "title": "SVX Repeaters", "section": "reflector2", "dest": UK, "by": "number", "target": 8, "call": "", "name": ""}])
        self.assertEqual(buttons.view(links.view(CONF), saved)["buttons"],
                         [{"id": num, "title": "SVX Repeaters", "section": "reflector2", "link": "svxlink2", "kind": "svxlink", "dest": UK,
                           "by": "number", "target": 8, "call": "", "name": "", "why": ""}])

    def test_no_button_is_made_from_an_alias_any_more(self):
        """What a page of before sends for one (an alias, on EchoLink with its station): refused, saying what to do instead,
        whether or not there is still such an alias line in the file."""
        for kw, word in (({"target": "8"}, "talkgroup"), ({"target": "9"}, "talkgroup"), ({"section": "reflector", "dest": BE, "target": "54"}, "talkgroup"),
                         ({"section": "echolink", "dest": "EchoLink", "target": "61", "call": "ON0AAA-R"}, "callsign"),
                         ({"section": "dstar", "dest": DCS011, "target": "3"}, "module"), ({"section": "fusion2", "dest": YSF, "target": "21"}, "DG-ID"),
                         ({"section": "allstar", "dest": "AllStar", "target": "8"}, "node")):
            why = self.refused(by="alias", **kw)
            self.assertIn("aliases", why, kw)
            self.assertIn(word, why, kw)
        with self.assertRaises(Refused):
            self.put([], by="number", target="61", section="echolink", dest="EchoLink", call="ON0AAA-R")

    def test_the_numbers_each_kind_of_link_has(self):
        for section, dest, good, bad in (
                ("reflector", BE, (("1", 1), ("0008", 8), (" 8 ", 8), ("4294967295", 4294967295)), ("0", "", "4294967296", "-1", "8.5", "8 9", "abc", "0x10", "1e3", "٨")),
                ("brandmeister", "BrandMeister", (("91", 91), ("16777215", 16777215)), ("0", "16777216", "")),
                ("allstar", "AllStar", (("29999", 29999),), ("0", "ON0TST")),
                ("dstar2", DCS012, (("1", 1), ("26", 26), ("c", 3), ("Z", 26)), ("0", "27", "AB", "?", "ç", "")),
                ("fusion2", YSF, (("0", 0), ("21", 21), ("99", 99)), ("100", "-1", "")),
                ("echolink", "EchoLink", (("9999", 9999), ("9999999", 9999999)), ("0", "10000000", "", "ON0 TST", "ON0TST;x", "X" * 24, "-"))):
            for text, want in good:
                self.assertEqual(self.put([], section=section, dest=dest, target=text)[0][0]["target"], want, (section, text))
            for text in bad:
                why = self.refused(section=section, dest=dest, target=text)
                self.assertTrue(why[0].isupper() and len(why) < 160, (section, text, why))
        for section, word in (("reflector", "Talkgroup"), ("brandmeister", "Talkgroup"), ("allstar", "Node"), ("dstar", "modules"), ("echolink", "callsign,"), ("fusion2", "DG-ID")):
            self.assertIn(word, self.refused(section=section, dest=buttons.goes(links.view(CONF)["networks"][section]), target="-").replace(": ", " ").split(" "), section)
        saved = self.put([], section="echolink", dest="EchoLink", target="on0ccc-r")[0]
        self.assertEqual((saved[0]["target"], saved[0]["call"], saved[0]["by"]), (0, "ON0CCC-R", "number"), "a station by its callsign")
        one = self.one(section="echolink", dest="EchoLink", target="61")
        self.assertEqual((one["target"], one["call"], one["why"]), (61, "", ""), "the aliases are retired: 61 is node 61, alias line or not")

    def test_the_title(self):
        for title, want in ((" SVX Repeaters ", "SVX Repeaters"), ("x" * 32, "x" * 32), ("Één <b>&\"'", "Één <b>&\"'"), ("a  b", "a  b"), ("🙂", "🙂"), ("#1; \\n", "#1; \\n")):
            self.assertEqual(self.put([], title=title)[0][0]["title"], want, "as it was typed: the page writes it as text")
        for title in ("", "   ", "x" * 33, "two\nlines", "tab\there", "nul\x00", "‮gnp.exe", "​", "\x7f", "\ud800"):
            self.assertIn("title", self.refused(title=title).lower(), repr(title))
        saved = self.put([], title="Same")[0]
        saved = self.put(saved, title="Same", target="9")[0]
        self.assertEqual([b["title"] for b in saved], ["Same", "Same"], "two with one title: each says what it goes to")
        self.assertNotEqual(saved[0]["id"], saved[1]["id"])

    def test_only_a_link_that_can_be_selected_and_goes_where_the_page_said(self):
        self.assertIn("digit", self.refused(section="reflector3", dest="late.svx.example port 5300"))
        self.assertIn("switched off", self.refused(section="fusion", dest="off.example port 42000"))
        self.assertIn("not set up", self.refused(section="reflector4", dest=""))
        for dest in ("", BE, "uk.svx.example port 5300", UK.upper()):
            why = self.refused(dest=dest)
            self.assertIn(UK, why, "somebody changed the link while the form was open")
        with self.assertRaises(Refused):
            self.put([], section="control", dest="")

    def test_a_request_is_whole_or_it_is_none(self):
        good = ask()
        for bad in (None, [], "x", {}, dict(good, more=1), {k: v for k, v in good.items() if k != "dest"}, dict(good, target=8), dict(good, title=None),
                    dict(good, by="name"), dict(good, section=["reflector2"]), dict(good, call="ON0AAA-R"), dict(good, id=7), dict(good, title="x" * 5000)):
            with self.assertRaises(Refused, msg=repr(bad)):
                buttons.put(links.view(CONF), [], bad)

    LEGACY = {"id": "0000abcd", "title": "UK repeaters", "section": "reflector2", "dest": UK, "by": "alias", "target": 8, "call": "", "name": "Repeaters"}
    LEGACY_EL = {"id": "0000abce", "title": "Antwerp", "section": "echolink", "dest": "EchoLink", "by": "alias", "target": 61, "call": "ON0AAA-R", "name": "Antwerpen"}

    def test_a_button_made_from_an_alias_before_does_nothing_and_says_how_to_put_it_right(self):
        """One that could not be put right when the aliases were retired (test_retire.py): it keeps its place, title and the
        alias's name; it goes nowhere, whether that alias line is still there, gone, or somewhere else; changing it puts it right."""
        manual = buttons.put(links.view(CONF), [], ask(title="By hand", target="9"))[0][0]
        saved = [self.LEGACY, manual, self.LEGACY_EL]
        for text in (CONF, swap("alias         = 8 Repeaters\n", ""), swap("8 Repeaters", "8 Elsewhere"), "\n".join(x for x in CONF.split("\n") if not x.startswith("alias"))):
            shown = buttons.view(links.view(text), saved)["buttons"]
            self.assertEqual([(b["id"], b["title"], b["by"], b["target"], b["call"], b["name"]) for b in shown],
                             [("0000abcd", "UK repeaters", "alias", 8, "", "Repeaters"), (manual["id"], "By hand", "number", 9, "", ""),
                              ("0000abce", "Antwerp", "alias", 61, "ON0AAA-R", "Antwerpen")])
            self.assertEqual(shown[1]["why"], "", "a button by number is none the worse")
            for b, word in ((shown[0], "talkgroup"), (shown[2], "callsign")):
                self.assertIn("Repeaters (8)" if b is shown[0] else "Antwerpen (61)", b["why"], "which alias it was")
                self.assertIn("aliases are no more", b["why"])
                self.assertIn(word, b["why"])
                self.assertIn("change it", b["why"])
        # changed: by number (or callsign) from now on, where it was, with its own title kept as the page sends it
        new, num, changed = buttons.put(links.view(CONF), saved, ask(title="UK repeaters", target="8", at="0000abcd"))
        self.assertEqual((num, changed, new[1:], new[0]), ("0000abcd", True, saved[1:], dict(self.LEGACY, by="number", name="")))
        new = buttons.put(links.view(CONF), new, ask(title="Antwerp", section="echolink", dest="EchoLink", target="on0aaa-r", at="0000abce"))[0]
        self.assertEqual(new[2], dict(self.LEGACY_EL, by="number", target=0, name=""))
        self.assertEqual([b["why"] for b in buttons.view(links.view(CONF), new)["buttons"]], ["", "", ""])
        # removed like any other
        self.assertEqual([b["id"] for b in buttons.remove(saved, "0000abcd")], [manual["id"], "0000abce"])

    def test_a_link_that_was_changed_afterwards(self):
        for text, word in ((swap("host          = uk.svx.example", "host          = nl.svx.example"), "nl.svx.example"), (swap("port          = 5301", "port          = 5302"), "5302"),
                           (swap("host          = uk.svx.example\n", ""), "not set up"), (swap("4 = svxlink2", "4 = svxlink"), "digit"), (swap("4 = svxlink2\n", "4 = none\n"), "digit")):
            one = self.one(text)
            self.assertIn(word, one["why"])
            self.assertIn("SvxLink 2", one["why"])
        one = self.one(swap("enabled       = true\nradio_id", "enabled       = false\nradio_id"), section="brandmeister", dest="BrandMeister")
        self.assertIn("switched off", one["why"])
        one = self.one(swap("2061.master", "2062.master"), section="brandmeister", dest="BrandMeister")
        self.assertEqual(one["why"], "", "another master of the same network")
        # the two reflectors have changed places: each button still says where it belongs, and goes nowhere
        there = "host          = uk.svx.example\nport          = 5301"
        text = swap("@", "domain =\n" + there, swap(there, "domain        = be.svx.example", swap("domain        = be.svx.example          # SRV lookup", "@")))
        self.assertIn(BE, self.one(text)["why"])
        self.assertIn(UK, self.one(text, section="reflector", dest=BE)["why"])
        # another digit, another name of the link, another priority: nothing that a button is about
        for text in (swap("4 = svxlink2", "0 = svxlink2++"), swap("name          = UK", "name          = Britain")):
            self.assertEqual(self.one(text)["why"], "")

    def test_changing_one(self):
        saved = self.put([], title="One")[0]
        saved = self.put(saved, title="Two", target="9")[0]
        num = saved[0]["id"]
        new, same, changed = self.put(saved, title="First", section="brandmeister", dest="BrandMeister", target="91", at=num)
        self.assertEqual((same, changed, [b["title"] for b in new], new[1]), (num, True, ["First", "Two"], saved[1]), "it stays where it is")
        self.assertEqual((new[0]["section"], new[0]["target"], saved[0]["title"]), ("brandmeister", 91, "One"))
        self.assertEqual(self.put(new, title="First", section="brandmeister", dest="BrandMeister", target="91", at=num), (new, num, False), "the same again")
        self.assertIn("removed", self.refused(saved, at="00000000"), "a button that somebody else has removed is not made again")
        self.assertEqual([b["title"] for b in buttons.remove(new, num)], ["Two"])
        with self.assertRaises(Refused):
            buttons.remove(new, "00000000")
        # a link that was changed: saved again, it is the one that is there now
        text = swap("host          = uk.svx.example", "host          = nl.svx.example")
        new = self.put(saved, text, title="One", dest="nl.svx.example port 5301", at=num)[0]
        self.assertEqual(buttons.view(links.view(text), new)["buttons"][0]["why"], "")

    def test_no_more_than_there_is_room_for(self):
        saved = []
        for i in range(buttons.MOST):
            saved = self.put(saved, title="Button %d" % i, target=str(i + 1))[0]
        self.assertIn(str(buttons.MOST), self.refused(saved))
        self.assertEqual(len(self.put(saved, title="Other", at=saved[3]["id"])[0]), buttons.MOST, "one that is there can be changed")
        self.assertEqual(len(set(b["id"] for b in saved)), buttons.MOST)


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Asked(unittest.TestCase):
    FILE = "/var/lib/smartspot-setup/buttons.json"

    def setUp(self):
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.b.boot()
        self.path = card(self, self.b, CONF)

    def put(self, **kw):
        return self.b.ask({"op": "buttons-put", "button": ask(**kw)})

    def shown(self):
        return self.b.ask({"op": "buttons-get"})["buttons"]

    def test_kept_by_the_unit_and_nothing_else_is_touched(self):
        self.assertEqual(self.b.ask({"op": "buttons-get"}), dict({"ok": True}, **buttons.view(links.view(CONF), [])), "a unit comes with no button")
        self.assertFalse(os.path.exists(self.b.dir + self.FILE), "looking made a file")
        before, calls = self.b.tree("/"), len(self.b.world.calls)
        ans = self.put()
        self.assertEqual((sorted(ans), ans["ok"], ans["saved"]), (["id", "ok", "saved"], True, 1))
        after = self.b.tree("/")
        self.assertEqual(sorted(p for p in after if after[p] != before.get(p)), [self.FILE], "the one file that is changed")
        self.assertEqual(stat.S_IMODE(os.stat(self.b.dir + self.FILE).st_mode), 0o600)
        self.assertEqual(self.b.world.calls[calls:], [], "a program was run for it")
        self.assertFalse(os.path.exists(self.b.env.p(apply.MARK)), "the hotspot program was told of it")
        self.assertEqual([(b["title"], b["target"], b["why"]) for b in self.shown()], [("SVX Repeaters", 8, "")])
        again = self.put(at=ans["id"])
        self.assertEqual((again["ok"], again["saved"], again["id"]), (True, 0, ans["id"]))
        self.b.run(30)
        self.assertEqual([b["title"] for b in json.loads(self.b.read(self.FILE))["buttons"]], ["SVX Repeaters"], "on the card, for the next start")
        self.assertEqual(self.b.ask({"op": "buttons-remove", "id": ans["id"]}), {"ok": True, "saved": 1})
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.b.ask({"op": "buttons-remove", "id": ans["id"]})["ok"], False)
        self.assertEqual(self.b.read("/etc/smartspotd/smartspotd.conf"), CONF)
        self.assertEqual(self.b.events("start smartspotd.service"), [])
        self.assertTrue(any("button" in line for line in self.b.logs))
        for line in self.b.logs + self.b.answers:
            for secret in SECRETS:
                self.assertNotIn(secret, line)

    def test_what_is_refused_changes_nothing(self):
        self.put()
        was = self.b.read(self.FILE)
        good = ask(title="Other")
        for req in ({"op": "buttons-put"}, {"op": "buttons-put", "button": "x"}, {"op": "buttons-put", "button": dict(good, target="0")},
                    {"op": "buttons-put", "button": dict(good, dest="elsewhere")}, {"op": "buttons-remove"}, {"op": "buttons-remove", "id": 1}, {"op": "buttons-remove", "id": "x"},
                    {"op": "buttons"}, {"op": "buttons-set"}, {"op": "buttons-press", "id": "x"}):
            self.assertEqual(self.b.ask(req).get("ok"), False, req)
            self.assertEqual(self.b.read(self.FILE), was, req)

    def test_a_change_under_links_is_seen_at_once(self):
        self.put()
        self.b.ask({"op": "links-set", "sets": sets(("slots", "4", "none"))})
        self.assertIn("digit", self.shown()[0]["why"])
        self.b.ask({"op": "links-set", "sets": sets(("slots", "4", "svxlink2"))})
        self.assertEqual(self.shown()[0]["why"], "", "and it goes where it went all along")
        self.b.ask({"op": "links-set", "sets": sets(("reflector2", "port", "5302"))})
        self.assertIn("5302", self.shown()[0]["why"])
        self.assertEqual(self.b.ask({"op": "links-aliases", "section": "reflector2", "aliases": []}).get("ok"), False, "the aliases are retired")

    def test_a_file_that_cannot_be_read_is_put_aside_not_written_over(self):
        path = self.b.dir + self.FILE
        sound = {"id": "0011aabb", "title": "Sound", "section": "reflector", "dest": BE, "by": "number", "target": 54, "call": "", "name": ""}
        for text, there in (("{not json", []), ("[]", []), ('{"v": 2, "buttons": []}', []), ('{"v": 1, "buttons": {}}', []), ("\x00" * 10, []),
                            (json.dumps({"v": 1, "buttons": [{"id": "x"}, sound, dict(sound, target="54"), dict(sound, title="two\nlines"), sound, 7]}), ["Sound"])):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual([b["title"] for b in self.shown()], there, text)
            self.assertEqual(self.b.read(self.FILE), text, "looking changed the file")
            self.assertEqual(self.put()["ok"], True)
            self.assertEqual(self.b.read(self.FILE + ".unreadable"), text)
            self.assertEqual([b["title"] for b in self.shown()], there + ["SVX Repeaters"])
        os.remove(path + ".unreadable")
        self.put(title="Other")
        self.assertFalse(os.path.exists(path + ".unreadable"), "a sound one was put aside")

    def test_what_is_in_the_file_is_not_believed_either(self):
        """Somebody wrote in it by hand: a button that could not have been saved does nothing."""
        self.put()
        data = json.loads(self.b.read(self.FILE))
        good = data["buttons"][0]
        data["buttons"] = [dict(good, id="0000000a", target=0), dict(good, id="0000000b", section="dstar", dest=DCS011, target=27),
                           dict(good, id="0000000c", section="fusion2", dest=YSF, target=128), dict(good, id="0000000d")]
        with open(self.b.dir + self.FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.assertEqual([bool(b["why"]) for b in self.shown()], [True, True, True, False])

    def test_a_unit_without_the_configuration(self):
        os.remove(self.path)
        self.assertEqual(self.b.ask({"op": "buttons-get"}).get("ok"), False)
        self.assertEqual(self.put().get("ok"), False)
        self.assertFalse(os.path.exists(self.b.dir + self.FILE))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    BUTTONS = "/dashboard/buttons"

    def card_unit(self):
        b = self.unit()
        card(self, b, CONF)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        with open(b.env.node_conf, encoding="utf-8") as f:
            self.conf = f.read()
        return b

    def kept(self):
        try:
            with open(self.b.env.state_dir + "/buttons.json", encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def get(self, cookie=None, **kw):
        status, headers, text = self.http("GET", self.BUTTONS, cookie=cookie, **kw)
        return status, headers, (json.loads(text) if text.startswith("{") else text)

    def post(self, cookie, op, data, token=None, **kw):
        if token is None:
            token = self.get(cookie)[2]["token"]
        status, _, text = self.http("POST", self.BUTTONS, {"token": token, "op": op, "data": json.dumps(data)}, cookie=cookie, **kw)
        return status, (json.loads(text) if text.startswith("{") else text)

    def test_signed_in_they_are_made_read_back_changed_and_removed(self):
        b = self.card_unit()
        cookie = self.sign_in()
        status, headers, got = self.get(cookie)
        self.assertEqual((status, headers["content-type"], headers.get("cache-control")), (200, "application/json", "no-store"))
        self.assertEqual(sorted(got), ["buttons", "links", "most", "ok", "token"])
        self.assertEqual((got["buttons"], got["most"], len(got["links"])), ([], buttons.MOST, 9))
        status, ans = self.post(cookie, "put", ask(title="<img src=x onerror=alert(1)>"))
        self.assertEqual((status, sorted(ans), ans["ok"], ans["saved"]), (200, ["id", "ok", "saved"], True, 1))
        status, refused = self.post(cookie, "put", ask(title="SVX Repeaters", by="alias", at=ans["id"]))
        self.assertEqual((status, refused["ok"]), (400, False), "no button is made from an alias any more")
        self.assertIn("aliases", refused["error"])
        status, ans = self.post(cookie, "put", ask(title="SVX Repeaters", at=ans["id"]))
        self.assertEqual((status, ans["saved"]), (200, 1))
        other = self.sign_in()
        back = self.get(other)[2]["buttons"]
        self.assertEqual([(x["title"], x["link"], x["target"], x["name"], x["why"]) for x in back], [("SVX Repeaters", "svxlink2", 8, "", "")])
        status, ans = self.post(cookie, "put", ask(title="x" * 33))
        self.assertEqual((status, ans["ok"]), (400, False))
        self.assertIn("32", ans["error"])
        status, ans = self.post(other, "remove", {"id": back[0]["id"]})
        self.assertEqual((status, ans), (200, {"ok": True, "saved": 1}))
        self.assertEqual(self.get(cookie)[2]["buttons"], [])
        self.assertEqual(self.post(cookie, "remove", {"id": back[0]["id"]})[0], 400)
        # nothing of it went to the hotspot program or its configuration, and nothing was started
        self.assertEqual((self.backend.passed_on(), self.backend.cmds, b.events("start smartspotd.service")), ([], [], []))
        with open(b.env.node_conf, encoding="utf-8") as f:
            self.assertEqual(f.read(), self.conf)
        for secret in SECRETS:
            for r in self.responses:
                self.assertNotIn(secret, r)

    def test_who_is_not_signed_in_gets_none_of_it(self):
        self.card_unit()
        self.post(self.sign_in(), "put", ask())
        was = self.kept()
        self.assertEqual(self.get()[::2], (401, ""))
        self.assertEqual(self.get("smartspot_setup=" + "A" * 32)[::2], (401, ""), "a made-up session")
        for token in ("x" * 32, self.token()):
            for op, data in (("put", ask(title="Mine")), ("remove", {"id": json.loads(was)["buttons"][0]["id"]})):
                self.assertEqual(self.http("POST", self.BUTTONS, {"token": token, "op": op, "data": json.dumps(data)})[0], 403)
        self.assertEqual(self.kept(), was)
        _, _, monitor = self.http("GET", "/dashboard/monitor")
        for word in ("SVX Repeaters", "buttons", "svxlink2", "uk.svx.example", '"dest"', '"link":"'):
            self.assertNotIn(word, monitor, "a guest is told of the buttons")

    def test_a_form_of_another_site_an_old_page_or_a_session_that_is_over(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.post(cookie, "put", ask(), token, headers=(("Origin", origin),))[0], 403, origin)
            self.assertEqual(self.get(cookie, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.post(cookie, "put", ask(), token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.get(cookie, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.post(cookie, "put", ask(), token, host="evil.example")[0], 403)
        self.assertEqual(self.get(cookie, host="evil.example")[0], 421)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.post(cookie, "put", ask(), bad)[0], 403, "token %r" % bad[:6])
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual((self.get(cookie)[0], self.post(cookie, "put", ask(), token)[0]), (401, 403))
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self.skew = portal_idle() + 5
        self.assertEqual((self.get(cookie)[0], self.post(cookie, "put", ask(), token)[0]), (401, 403), "a session nobody used for that long")
        self.assertEqual(self.kept(), "")

    def test_only_these_two_operations_and_only_well_formed(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        good = ask()
        for op, data in (("get", {}), ("", good), ("select", {"slot": 1, "target": 8}), ("press", {"id": "x"}), ("put", {}), ("put", []), ("put", "x"), ("put", None),
                         ("put", dict(good, more=1)), ("put", dict(good, target=8)), ("put", dict(good, op="callsign", callsign="ON0XXX-HS")),
                         ("remove", {}), ("remove", {"id": 1}), ("remove", {"id": "x", "op": "links-set"}), ("remove", "x"), ("put", dict(good, title="x" * 9000))):
            status, ans = self.post(cookie, op, data, token)
            self.assertEqual((status, ans.get("ok")), (400, False), "%s %r" % (op, data))
            self.assertIsInstance(ans.get("error"), str)
        status, _, text = self.http("POST", self.BUTTONS, {"token": token, "op": "put", "data": "{not json"}, cookie=cookie)
        self.assertEqual((status, json.loads(text)["ok"]), (400, False))
        for path in ("/dashboard/buttons/", "/dashboard/button", "/dashboard/buttons.json", "/dashboard/buttons/x"):
            self.assertIn(self.http("GET", path, cookie=cookie)[0], (403, 404), path)
            self.assertIn(self.http("POST", path, {"token": token, "op": "put", "data": json.dumps(good)}, cookie=cookie)[0], (403, 404), path)
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertNotEqual(self.http(method, self.BUTTONS, cookie=cookie)[0], 200, method)
        self.assertEqual((self.kept(), self.backend.cmds), ("", []))

    def test_the_setup_network_has_no_buttons(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card(self, b, CONF)
        token = self.token(address="ap")
        status, headers, text = self.http("GET", self.BUTTONS, address="ap")
        self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""))
        status, _, text = self.http("POST", self.BUTTONS, {"token": token, "op": "put", "data": json.dumps(ask())}, address="ap")
        self.assertIn(status, (403, 404))
        self.assertFalse(os.path.exists(b.env.state_dir + "/buttons.json"))

    def test_when_the_controller_does_not_answer(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self._stop_controller()
        self.assertEqual(self.get(cookie)[0], 503)
        status, ans = self.post(cookie, "put", ask(), token)
        self.assertEqual((status, ans["ok"]), (503, False))


class Page(unittest.TestCase):
    """The files of the dashboard, as they are in the repository (what they do: tests/web/buttons_test.js, and the browser)."""
    WEB = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "web")

    def read(self, name):
        with open(os.path.join(self.WEB, name), encoding="utf-8") as f:
            return f.read()

    def test_the_tab_is_between_links_and_dtmf_and_for_who_is_signed_in(self):
        page, js, css = self.read("index.html"), self.read("app.js"), self.read("style.css")
        self.assertEqual(re.findall(r'<button class="tab[^"]*" data-page="(\w+)">([^<]+)<', page),
                         [("control", "Control"), ("links", "Links"), ("buttons", "Buttons"), ("dtmf", "DTMF"), ("ctcss", "CTCSS"), ("radio", "Radio"), ("system", "System"), ("update", "Update")])
        self.assertEqual(re.findall(r'\n<div id="page-(\w+)"', page), ["control", "system", "links", "buttons", "dtmf", "ctcss", "radio"])
        control = page[page.index('id="page-control"'):page.index('id="page-system"')]
        self.assertLess(control.index('id="shortcuts"'), control.index('id="linkGrid"'), "the buttons are above the links")
        self.assertRegex(control, r'<section class="panel" id="shortcutPanel" hidden>', "nothing is there until there is a button")
        guest = js[js.index("function guestStart() {"):js.index("function refresh()")]
        self.assertIn("buttonsNone()", guest)
        self.assertRegex(css, r"body\.guest \.tab\[data-page=buttons\], body\.guest #page-buttons, body\.guest #shortcutPanel \{ display: none !important; \}")

    def test_what_a_person_typed_is_never_markup(self):
        js = self.read("app.js")
        part = js[js.index("/* ---- BUTTONS:"):js.index("/* ---- RADIO:")]
        for word in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "eval("):
            self.assertNotIn(word, part)
        self.assertNotIn("localStorage", part, "the unit keeps them, not a browser")


if __name__ == "__main__":
    unittest.main(verbosity=2)
