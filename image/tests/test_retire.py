#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What the links had of their own and have no more, aliases and a linger_sec
(retire.py): taken out once, when the setup controller starts, on a unit that
still has them.

Two layers:

  Model    retire.py as text in, text out: which aliases there were (as the
           program that read them had them); which lines are taken out, with
           the comment that goes on below one, and which stay byte for byte,
           the linger_sec of [node] among them; and what becomes of each button
           made from an alias: one to its number (on EchoLink to its station's
           callsign) where that can be told for sure, and otherwise as it was,
           doing nothing (test_buttons.py: what such a one says).
  Unit     the real controller on a simulated unit (support.Bench): the copies
           of before, kept where nothing writes over them and readable only by
           root; buttons.json first, the configuration second; a second start
           that does nothing; going back; a unit with nothing to retire, with
           no configuration, with one that cannot be read; a write that fails
           half way; a save under Links afterwards.

Every callsign, key and password here is made up.
"""
import json
import os
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_buttons import BE, CONF, DCS011, SECRETS, UK, YSF        # noqa: E402  pylint: disable=wrong-import-position
from test_links import sets                                        # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import buttons, links, retire                 # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

# The linger_sec of BrandMeister as the first template had it, word for word: its comment goes on below it
BM_LINGER = """linger_sec   = 30                         # a freshly-selected (UNLOCKED) TG / private call is
                                          #   dynamic: it holds priority and reverts to the home
                                          #   (default) TG after this many idle seconds. Lock the
                                          #   current TG with *0# to make it permanent (toggle).
                                          #   Must be >= 1. Applies to svxlink + BrandMeister.
"""
# ... and the one of [node], which is another thing: how long a selection stays, on every link
NODE_LINGER = """linger_sec    = 12                        # seconds that a selected or followed TG stays in
                                          #   focus while nobody talks there, for every network
"""
# Lines of somebody's own that stay although they come right after one that goes
STAY = ["                                          #   behind a line without a comment", "# at the front, about what comes next",
        "                           # one place further to the left than that comment"]

# CONF of test_buttons.py, with a few more lines that a card in use may have: a second alias with a number that is there
# already (the program took the first), one it never took, one where no link had them, and alias lines in comments; a
# linger_sec in each kind of link that had it, one of them under the older name of a section, and in two that never had it
MORE = CONF.replace("alias         = 62 ON0BBB-R\n", "alias         = 62 ON0BBB-R\nalias         = 61 ON0ZZZ-R Second\n"
                    "alias         = 63\n#alias         = 64 ON0CCC-R\n").replace(
    "[allstar]\n", "[allstar]\nalias         = 5 Never\nlinger_sec = 7\n").replace(
    "[node]\n", "[node]\nalias         = 1 Not a link\n" + NODE_LINGER + "#linger_sec = 13\n").replace(
    "[reflector2]\n", "[reflector2]\nlinger_sec = 8\n").replace(
    "[brandmeister]\n", "[brandmeister]\nuser_db_refresh_days = 7                  # older than this (0 = never)\n" + BM_LINGER).replace(
    "[dstar]\n", "[dstar]\nlinger_sec=0\n" + STAY[0] + "\n").replace(
    "[echolink]\n", "[echolink]\nlinger_sec     = 30                          # idle revert-to-default timer (0 = inherit)\n" + STAY[1] + "\n").replace(
    "[slots]\n", "[ysf3]\nlinger_sec = 45             # a third room\n" + STAY[2] + "\n\n[slots]\n")
LINGERED = ["brandmeister", "dstar", "echolink", "fusion3"]         # the links of MORE that had one, in the order of the file

SAID = "what the links have no more"        # in the journal, when something was taken out

BUTTON = {"id": "", "title": "", "section": "", "dest": "", "by": "alias", "target": 0, "call": "", "name": ""}


def legacy_button(num, title, section, dest, target, call="", name="", by="alias"):
    return dict(BUTTON, id=num, title=title, section=section, dest=dest, by=by, target=target, call=call, name=name)


# what a unit made with the aliases of MORE before they were retired: every kind of case, and two made by number
SAVED = [
    legacy_button("000000a1", "UK repeaters", "reflector2", UK, 8, name="Repeaters"),
    legacy_button("000000a2", "Regio", "reflector", BE, 8, name="Regio"),
    legacy_button("000000a3", "By hand", "reflector", BE, 9, by="number"),
    legacy_button("000000a4", "Antwerp", "echolink", "EchoLink", 61, call="ON0AAA-R", name="Antwerpen"),
    legacy_button("000000a5", "BBB", "echolink", "EchoLink", 62, call="ON0BBB-R"),
    legacy_button("000000a6", "Renamed since", "reflector", BE, 54, name="Flanders"),
    legacy_button("000000a7", "Gone", "reflector2", UK, 9, name="Nine"),
    legacy_button("000000a8", "Other station now", "echolink", "EchoLink", 62, call="ON0OLD-R", name="Old"),
    legacy_button("000000a9", "No such module", "dstar", DCS011, 40, name="Nowhere"),
    legacy_button("000000aa", "No such room", "fusion2", YSF, 4711, name="Much"),
    legacy_button("000000ab", "Region", "brandmeister", "BrandMeister", 8, name="Region"),
    legacy_button("000000ac", "Third", "dstar", DCS011, 3, name="Third"),
    legacy_button("000000ad", "Station by hand", "echolink", "EchoLink", 0, call="ON0DDD-R", by="number"),
    legacy_button("000000ae", "Room", "fusion2", YSF, 21, name="Room"),
]
PUT_RIGHT = {"000000a1": (8, ""), "000000a2": (8, ""), "000000a4": (0, "ON0AAA-R"), "000000a5": (0, "ON0BBB-R"), "000000a6": (54, ""),
             "000000ab": (8, ""), "000000ac": (3, ""), "000000ae": (21, "")}
LEFT = ("000000a7", "000000a8", "000000a9", "000000aa")


def lines(text):
    return text.split("\n")


class Model(unittest.TestCase):
    def test_the_aliases_as_the_program_that_read_them_had_them(self):
        got = retire.legacy(MORE)
        self.assertEqual(sorted(got), ["brandmeister", "dstar", "echolink", "fusion2", "reflector", "reflector2"], "not [allstar], not [node]")
        self.assertEqual(got["reflector"], [{"key": 8, "call": "", "name": "Regio"}, {"key": 54, "call": "", "name": "Vlaanderen"}])
        self.assertEqual([(a["key"], a["call"], a["name"]) for a in got["echolink"]],
                         [(61, "ON0AAA-R", "Antwerpen"), (62, "ON0BBB-R", ""), (61, "ON0ZZZ-R", "Second")], "63 had no station: never taken")
        self.assertEqual([len(x) for x in got.values()], [2, 1, 1, 2, 3, 2], "a linger_sec was taken for an alias")
        many = "[reflector]\n" + "".join("alias = %d n%d\n" % (n, n) for n in range(1, 30))
        self.assertEqual(len(retire.legacy(many)["reflector"]), retire.MAX, "no more than the program took")
        self.assertEqual(retire.legacy("[reflector]\nalias = 4294967296 Too big\nalias = x\nalias =\n"), {}, "none it took")
        self.assertEqual(retire.legacy("[ysf3]\nalias = 7 Seven  # a comment\n"), {"fusion3": [{"key": 7, "call": "", "name": "Seven"}]})

    def test_only_the_alias_and_linger_lines_of_the_links_are_taken_out(self):
        new, gone = retire.strip(MORE)
        out = [x for _, _, what in gone for x in lines(what)]
        self.assertEqual([x for x in lines(MORE) if x not in out], lines(new), "every other line, in its order, byte for byte")
        self.assertEqual([sum(1 for _, key, _ in gone if key == k) for k in ("alias", "linger_sec")], [12, len(LINGERED)])
        self.assertEqual({s for s, key, _ in gone if key == "alias"}, {"reflector", "reflector2", "brandmeister", "dstar", "echolink", "fusion2"})
        self.assertEqual([s for s, key, _ in gone if key == "linger_sec"], LINGERED)
        for kept in ("#alias         = 64 ON0CCC-R", "alias         = 5 Never", "alias         = 1 Not a link",
                     "linger_sec = 7", "linger_sec = 8", "#linger_sec = 13"):
            self.assertIn(kept, lines(new), "a comment, a section that had none, one that is no link's")
        self.assertIn(NODE_LINGER, new, "the delay before returning to monitoring went with the links' own")
        self.assertEqual(links.view(new), links.view(MORE), "nothing that is read of it changes")
        self.assertEqual(links.view(new)["node"]["linger_sec"], 12)
        self.assertEqual(retire.strip(new), (new, []), "a second time: nothing")
        for text in ("", "\n", "[reflector]\nname = x", "[reflector]\nname = x\n"):
            self.assertEqual(retire.strip(text), (text, []), repr(text))
        self.assertEqual(retire.strip("[echolink]\nalias = 61 ON0AAA-R\n")[0], "[echolink]\n", "the end of the file as it was")
        for secret in SECRETS:
            self.assertEqual(new.count(secret), MORE.count(secret))

    def test_a_comment_that_goes_on_below_such_a_line_goes_with_it(self):
        """The first template explained BrandMeister's linger_sec in five lines. Left there, the last four would be about
        the setting above it. What goes are the lines right below that are nothing but a comment, and begin in the very
        column in which the line's own comment began."""
        new, gone = retire.strip(MORE)
        self.assertEqual([what for s, key, what in gone if (s, key) == ("brandmeister", "linger_sec")], [BM_LINGER.rstrip("\n")])
        self.assertIn("\nuser_db_refresh_days = 7                  # older than this (0 = never)\nenabled       = true\n", new)
        for kept in STAY:
            self.assertEqual(lines(new).count(kept), 1, kept)
        for mine, left in (
                ("linger_sec = 5 # one\n               # two\n               # three\nslot = 2\n", "slot = 2\n"),
                ("linger_sec = 5 ; one\n               ; two\n               # three\n", ""),
                ("linger_sec =# one\n            # two\n", ""),
                ("alias = 5 x # one\n            # two\n", ""),
                ("linger_sec = 5#6 # one\n                 # two\n              # at the first mark, which is in the value\n",
                 "              # at the first mark, which is in the value\n"),
                ("linger_sec = 5 # one\n\n               # two\n", "\n               # two\n"),
                ("linger_sec = 5 # one\nslot = 2\n               # two\n", "slot = 2\n               # two\n"),
                ("linger_sec = 5 # one\n              # two\n", "              # two\n"),
                ("linger_sec = 5 # one\n                # two\n", "                # two\n"),
                ("linger_sec = 5 # one\nnode = 2060000 # two\n", "node = 2060000 # two\n"),
                ("linger_sec = 5\n               # two\n", "               # two\n"),
                ("linger_sec = 5\n# two\n", "# two\n"),
                ("linger_sec = 5 # one\n               # two\nlinger_sec = 6\n               # three\n", "               # three\n")):
            self.assertEqual(retire.strip("[brandmeister]\n" + mine)[0], "[brandmeister]\n" + left, mine)

    def test_a_button_made_from_an_alias_becomes_one_to_its_number_or_station(self):
        new, said = retire.convert(MORE, SAVED)
        self.assertEqual([b["id"] for b in new], [b["id"] for b in SAVED], "each one where it was")
        for old, b in zip(SAVED, new):
            self.assertEqual({k: b[k] for k in ("id", "title", "section", "dest")}, {k: old[k] for k in ("id", "title", "section", "dest")})
            if old["id"] in PUT_RIGHT:
                self.assertEqual((b["by"], b["target"], b["call"], b["name"]), ("number",) + PUT_RIGHT[old["id"]] + ("",), old["title"])
            else:
                self.assertIs(b, old, "%s: left as it was" % old["title"])
        self.assertEqual([x["id"] for x in said], [b["id"] for b in SAVED if b["by"] == "alias"], "a word on every one made from an alias")
        for x in said:
            self.assertEqual(bool(x["now"]), x["id"] in PUT_RIGHT, x)
            self.assertEqual(bool(x["why"]), x["id"] in LEFT, x)
        why = {x["id"]: x["why"] for x in said}
        self.assertIn("not in the configuration", why["000000a7"])
        self.assertIn("another station", why["000000a8"])
        self.assertIn("not one the link has", why["000000a9"])
        self.assertIn("not one the link has", why["000000aa"])
        view = buttons.view(links.view(retire.strip(MORE)[0]), new)["buttons"]
        self.assertEqual([b["id"] for b in view if not b["why"]], [b["id"] for b in SAVED if b["id"] in PUT_RIGHT or b["by"] == "number"],
                         "the ones put right go where they went; nothing else does")
        for b in view:
            if b["id"] in LEFT:
                self.assertIn("aliases are no more", b["why"])

    def test_the_first_alias_with_a_number_is_the_one(self):
        """Two EchoLink aliases with one number: the program dialled the first; a button for the second station stays."""
        text = "[echolink]\nenabled = true\nalias = 61 ON0AAA-R\nalias = 61 ON0ZZZ-R\n"
        new, said = retire.convert(text, [legacy_button("000000b1", "Z", "echolink", "EchoLink", 61, call="ON0ZZZ-R"),
                                          legacy_button("000000b2", "A", "echolink", "EchoLink", 61, call="on0aaa-r")])
        self.assertEqual([(b["by"], b["target"], b["call"]) for b in new], [("alias", 61, "ON0ZZZ-R"), ("number", 0, "ON0AAA-R")])
        self.assertEqual([bool(x["now"]) for x in said], [False, True])

    def test_buttons_by_number_and_none_at_all(self):
        mine = [b for b in SAVED if b["by"] == "number"]
        self.assertEqual(retire.convert(MORE, mine), (mine, []))
        self.assertEqual(retire.convert(MORE, []), ([], []))
        new, said = retire.convert("", SAVED)
        self.assertEqual((new, len(said), [x["now"] for x in said if x["now"]]), (SAVED, 12, []), "no aliases left: nothing can be told for sure")


def write(path, text, mode):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Unit(unittest.TestCase):
    FILE = "/var/lib/smartspot-setup/buttons.json"
    RETIRED = "/var/lib/smartspot-setup/" + retire.RETIRED

    def unit(self, conf=MORE, saved=SAVED, raw=None):
        """A unit as it is when the controller starts: the configuration and the buttons of before."""
        b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        write(b.env.node_conf, conf, 0o640)
        if saved is not None or raw is not None:
            os.makedirs(b.dir + os.path.dirname(self.FILE), mode=0o700, exist_ok=True)
            write(b.dir + self.FILE, raw if raw is not None else json.dumps({"v": 1, "buttons": saved}, indent=1) + "\n", 0o600)
        return b

    def copies(self, b):
        top = b.dir + self.RETIRED
        return sorted(os.listdir(top)) if os.path.isdir(top) else []

    def read(self, b, path):
        with open(b.dir + path, "rb") as f:
            return f.read()

    def test_at_the_start_of_a_unit_that_has_them(self):
        b = self.unit()
        conf_before, buttons_before = self.read(b, "/etc/smartspotd/smartspotd.conf"), self.read(b, self.FILE)
        b.boot()
        # the configuration: those lines out, every other one as it was, and the file keeps its mode
        now = self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8")
        self.assertEqual(now, retire.strip(MORE)[0])
        self.assertEqual(stat.S_IMODE(os.stat(b.env.node_conf).st_mode), 0o640)
        # the buttons: put right where that can be told for sure, in their places
        kept = json.loads(self.read(b, self.FILE))
        self.assertEqual(kept["buttons"], retire.convert(MORE, SAVED)[0])
        self.assertEqual(stat.S_IMODE(os.stat(b.dir + self.FILE).st_mode), 0o600)
        # the copies of before: byte for byte, for root only, with what was done
        names = self.copies(b)
        self.assertEqual(len(names), 1)
        where = self.RETIRED + "/" + names[0]
        self.assertEqual(stat.S_IMODE(os.stat(b.dir + self.RETIRED).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(b.dir + where).st_mode), 0o700)
        self.assertEqual(sorted(os.listdir(b.dir + where)), ["buttons.json", "smartspotd.conf", "what.json"])
        for name in ("buttons.json", "smartspotd.conf", "what.json"):
            self.assertEqual(stat.S_IMODE(os.stat(b.dir + where + "/" + name).st_mode), 0o600, name)
        self.assertEqual(self.read(b, where + "/smartspotd.conf"), conf_before)
        self.assertEqual(self.read(b, where + "/buttons.json"), buttons_before)
        what = json.loads(self.read(b, where + "/what.json"))
        self.assertEqual((what["v"], len(what["aliases"]), [x["id"] for x in what["buttons"] if x["now"] is None]), (1, 12, list(LEFT)))
        self.assertEqual(what["aliases"][0], {"section": "reflector", "line": "alias         = 8 Regio"})
        self.assertEqual([x["section"] for x in what["linger"]], LINGERED)
        self.assertEqual(what["linger"][0]["line"] + "\n", BM_LINGER)
        # said once, with no value of the configuration in it
        said = [line for line in b.logs if SAID in line]
        self.assertEqual(len(said), 1)
        self.assertIn("12 alias line(s), 4 linger_sec line(s); 8 button(s) made from an alias put right, 4 left", said[0])
        for secret in SECRETS:
            for line in b.logs:
                self.assertNotIn(secret, line)
        # what the pages show now
        shown = b.ask({"op": "buttons-get"})["buttons"]
        self.assertEqual([x["id"] for x in shown if not x["why"]], [x["id"] for x in SAVED if x["id"] in PUT_RIGHT or x["by"] == "number"])
        shown = b.ask({"op": "links-get"})["links"]
        self.assertFalse(any("aliases" in n or "linger_sec" in n for n in shown["networks"].values()))
        self.assertEqual(shown["node"]["linger_sec"], 12)

    def test_a_unit_with_nothing_but_the_lingers_of_its_template(self):
        """As most are: no alias, no button. The lines go, the file as it was is kept, and there is no buttons.json to keep."""
        after = retire.strip(MORE)[0]
        conf = after.replace("enabled       = true\nradio_id", BM_LINGER + "enabled       = true\nradio_id").replace("[fusion2]\n", "[fusion2]\nlinger_sec     = 30\n")
        self.assertEqual(len(lines(conf)) - len(lines(after)), 6)
        b = self.unit(conf, None)
        b.boot()
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), after)
        where = self.RETIRED + "/" + self.copies(b)[0]
        self.assertEqual(sorted(os.listdir(b.dir + where)), ["smartspotd.conf", "what.json"])
        self.assertEqual(self.read(b, where + "/smartspotd.conf").decode("utf-8"), conf)
        self.assertTrue([x for x in b.logs if "0 alias line(s), 2 linger_sec line(s); 0 button(s) made from an alias put right, 0 left" in x], b.logs)
        self.assertFalse(os.path.exists(b.dir + self.FILE), "a list of buttons that nobody made")

    def test_what_would_be_done_without_doing_it(self):
        """look(): what the update's own script asks before anything is installed. Nothing is written, and run() does that."""
        for conf, saved in ((MORE, SAVED), (MORE, None), (retire.strip(MORE)[0], SAVED), (retire.strip(MORE)[0], None)):
            b = self.unit(conf, saved)
            before = b.tree("/etc/smartspotd"), b.tree("/var/lib/smartspot-setup")
            todo = retire.look(b.env)
            self.assertEqual((b.tree("/etc/smartspotd"), b.tree("/var/lib/smartspot-setup"), self.copies(b)), before + ([],), "looking wrote something")
            if conf != MORE:
                self.assertIsNone(todo, "there is nothing to take out, and buttons that nothing can be done about are not work")
                self.assertIsNone(retire.run(b.env))
                continue
            self.assertEqual((todo["text"], todo["new"], todo["gone"]), (MORE,) + retire.strip(MORE))
            self.assertEqual((todo["buttons"], todo["said"]), retire.convert(MORE, saved or []))
            retire.run(b.env)
            self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), todo["new"])
            if saved:
                self.assertEqual(json.loads(self.read(b, self.FILE))["buttons"], todo["buttons"])
            self.assertIsNone(retire.look(b.env))
        b = self.unit()
        os.remove(b.env.node_conf)
        self.assertIsNone(retire.look(b.env), "no configuration (yet)")

    def test_a_second_start_does_nothing(self):
        b = self.unit()
        b.boot()
        conf, saved, names = self.read(b, "/etc/smartspotd/smartspotd.conf"), self.read(b, self.FILE), self.copies(b)
        logs = len(b.logs)
        b.boot()
        self.assertEqual((self.read(b, "/etc/smartspotd/smartspotd.conf"), self.read(b, self.FILE), self.copies(b)), (conf, saved, names))
        self.assertFalse([line for line in b.logs[logs:] if SAID in line or "linger" in line])

    def test_going_back(self):
        """What the copies are for: put back, the program of before has what it had, byte for byte. When this one starts
        again on them, it retires them again, and keeps both copies."""
        b = self.unit()
        before = (self.read(b, "/etc/smartspotd/smartspotd.conf"), self.read(b, self.FILE))
        b.boot()
        where = self.RETIRED + "/" + self.copies(b)[0]
        for name, path in (("smartspotd.conf", "/etc/smartspotd/smartspotd.conf"), ("buttons.json", self.FILE)):
            with open(b.dir + path, "wb") as f:
                f.write(self.read(b, where + "/" + name))
        self.assertEqual((self.read(b, "/etc/smartspotd/smartspotd.conf"), self.read(b, self.FILE)), before)
        self.assertEqual(json.loads(before[1])["buttons"], buttons.load(b.env)[0], "the program of before reads every button as it was")
        b.boot()
        self.assertEqual(len(self.copies(b)), 2, "the first copy is not written over")
        self.assertEqual(self.read(b, where + "/smartspotd.conf"), before[0])
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), retire.strip(MORE)[0])

    def test_a_unit_with_nothing_to_retire(self):
        """No such line: whatever the buttons are (by number, none, or ones made from an alias that could not be put right
        before), nothing is written and nothing is kept."""
        mine = [x for x in SAVED if x["by"] == "number"]
        for saved in (mine, None, [x for x in SAVED if x["id"] in LEFT]):
            b = self.unit(retire.strip(MORE)[0], saved)
            before = b.tree("/etc/smartspotd"), b.tree("/var/lib/smartspot-setup")
            stamps = {p: os.stat(b.dir + p).st_mtime_ns for p in list(before[0]) + list(before[1])}
            b.boot()
            self.assertEqual(b.tree("/etc/smartspotd"), before[0])
            self.assertEqual({p: t for p, t in b.tree("/var/lib/smartspot-setup").items() if p == self.FILE},
                             {p: t for p, t in before[1].items() if p == self.FILE})
            self.assertEqual({p: os.stat(b.dir + p).st_mtime_ns for p in stamps}, stamps, "a file was written again")
            self.assertEqual(self.copies(b), [], "nothing done, nothing kept")
            self.assertFalse([line for line in b.logs if SAID in line or "linger" in line])

    def test_a_unit_without_a_configuration_or_with_one_that_cannot_be_read(self):
        b = self.unit()
        os.remove(b.env.node_conf)
        b.boot()
        self.assertEqual((self.copies(b), json.loads(self.read(b, self.FILE))["buttons"]), ([], SAVED), "nothing to go by: nothing is changed")
        b = self.unit(MORE.replace("\n", "\r\n"))
        b.boot()
        self.assertEqual((self.copies(b), json.loads(self.read(b, self.FILE))["buttons"]), ([], SAVED))
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), MORE.replace("\n", "\r\n"))
        self.assertTrue([line for line in b.logs if "could not be taken out yet" in line])
        self.assertTrue(any("started" in line for line in b.logs), "the controller starts all the same")

    def test_buttons_that_cannot_be_read(self):
        b = self.unit(raw="{not json")
        b.boot()
        self.assertEqual(self.read(b, self.FILE), b"{not json", "a file that cannot be read is not written over")
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), retire.strip(MORE)[0])
        names = self.copies(b)
        self.assertEqual(self.read(b, self.RETIRED + "/" + names[0] + "/buttons.json"), b"{not json")

    def test_a_write_that_fails_half_way(self):
        """The configuration cannot be written: the buttons are put right already, and the lines are taken out
        at the next start. Nothing is lost on the way."""
        b = self.unit()
        before = self.read(b, "/etc/smartspotd/smartspotd.conf")

        def fails(*_):
            raise OSError(28, "No space left on device")
        with self.assertRaises(OSError):
            retire.run(b.env, fails, clock=lambda: 1765900000)
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf"), before)
        self.assertEqual(json.loads(self.read(b, self.FILE))["buttons"], retire.convert(MORE, SAVED)[0])
        b.boot()
        self.assertEqual(self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8"), retire.strip(MORE)[0])
        self.assertEqual(json.loads(self.read(b, self.FILE))["buttons"], retire.convert(MORE, SAVED)[0])
        names = self.copies(b)
        self.assertEqual(len(names), 2)
        self.assertEqual(self.read(b, self.RETIRED + "/" + names[0] + "/smartspotd.conf"), before)

    def test_copies_are_never_written_over(self):
        b = self.unit()
        clock = lambda: 1765900000          # noqa: E731  one second for all of them
        os.makedirs(b.dir + self.RETIRED + "/20251216T154640Z", mode=0o700)
        with open(b.dir + self.RETIRED + "/20251216T154640Z/smartspotd.conf", "w", encoding="utf-8") as f:
            f.write("somebody's\n")
        said = retire.run(b.env, clock=clock)
        self.assertIn("20251216T154640Z-1", said)
        self.assertEqual(self.read(b, self.RETIRED + "/20251216T154640Z/smartspotd.conf"), b"somebody's\n")
        self.assertEqual(retire.run(b.env, clock=clock), None, "and once is enough")

    def test_a_save_under_links_afterwards_writes_neither(self):
        b = self.unit()
        b.boot()
        self.assertEqual(b.ask({"op": "links-set", "sets": sets(("reflector", "name", "Vlaanderen"), ("echolink", "callsign", "ON0TST-R"),
                                                                ("dstar4", "host", "dcs.example.net"), ("dstar4", "tx_level", "90"))})["ok"], True)
        now = self.read(b, "/etc/smartspotd/smartspotd.conf").decode("utf-8")
        self.assertEqual([x for x in lines(now) if x.startswith("alias")], ["alias         = 1 Not a link", "alias         = 5 Never"],
                         "only the two that were never aliases of a link")
        self.assertIn("#alias         = 64 ON0CCC-R", now)
        self.assertEqual([x.split("#")[0].strip() for x in lines(now) if x.startswith("linger_sec")], ["linger_sec    = 12", "linger_sec = 8", "linger_sec = 7"],
                         "only the one of [node], and the two in sections that never had it")
        self.assertEqual(b.ask({"op": "links-aliases", "section": "reflector", "aliases": [{"key": 8, "name": "Regio"}]}).get("ok"), False)
        for what in (("reflector", "alias", "8 Regio"), ("echolink", "linger_sec", "30")):
            with self.assertRaises(Refused):
                links.change(now, sets(what))


if __name__ == "__main__":
    unittest.main(verbosity=2)
