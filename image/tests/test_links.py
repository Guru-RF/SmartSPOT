#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The dashboard's Links tab behind the setup pages: the links of the hotspot
program (its network backends, the DTMF slot map) read and changed by who
has signed in with this unit's setup code, and by nobody else. The aliases the
links had are retired: an alias line in the file is read by nothing here and
never written (what takes them out once: test_retire.py).

Three layers, each asked on its own:

  Model        links.py as text in, text out: what is shown (never a secret),
               what a change does to the file (that line and no other), what
               is refused.
  Asked        the controller's two requests (links-get, links-set), which
               the setup pages ask through its socket.
  Pages        the real pages over HTTP, as in test_dash.py: who gets
               /dashboard/links and who does not, and that nothing of it goes
               to the hotspot program's control port or starts anything. (How
               the hotspot program comes to run on it: test_apply.py.)

Every callsign, key, passphrase and password here is made up. The last two
classes open sockets, so they only run in the tests container without a
network (support.sandbox()).
"""
import json
import os
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox                                 # noqa: E402  pylint: disable=wrong-import-position
from test_lan import ETH                                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import apply, links                           # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup.validate import Refused                       # noqa: E402  pylint: disable=wrong-import-position

SECRETS = {"refl": "made-up-reflector-key-41", "bm": "made-up-bm-passphrase-52", "asl": "made-up-asl-secret-63",
           "el": "made-up-echolink-pass-74", "ctl": "made-up-admin-pass-85", "tok": "made-up-control-token-96"}

CONF = """# SmartSPOT: a card in use (every value here is made up)
[reflector]
domain        = be.svx.example          # SRV lookup
host          =
port          = 5300
auth_mode     = authkey
auth_key      = %(refl)s
username      = ON0TST-T
name          = Belgium
default_tg    = 9990
monitor_tgs   = 54, 9990++                  # monitored TGs
alias         = 9990 Parrot
alias         = 54 Vlaanderen
proto_major   = 3
some_future_key = kept as it is

[reflector2]
host          = uk.svx.example
state_dir     = /var/lib/smartspotd/pki2
monitor_tgs   =

[node]
# REQUIRED. Set to your callsign.
callsign      = ON0TST-HS
sysop         = ON0TST
location      = Oostende
cert_email    = sysop@example.org
default_call  = 1 9990

[audio]
alsa_device   = plughw:0
roger_beep    = on

[radio.main]
freq_rx       = 433.0000
freq_tx       = 433.0000

[slots]
1 = svxlink ++
2 = bm
5 = ysf2

[control]
enabled       = on
bind          = 127.0.0.1:9999
username      = hotspot                 ; the hotspot program's own login
password      = %(ctl)s
token         = %(tok)s

[brandmeister]
enabled       = no
radio_id      = 2060000
passphrase    = %(bm)s
master_host   = bm.example.net
default_tg    = 2061
ambe_device   = auto
user_db_url   = https://db.example.net/user.csv

[allstar]
enabled       = false
node          = 60000
password      = %(asl)s

[dstar]
enabled       = false
dstar_host    = dcs.example.net
dstar_module  = c

[echolink]
enabled       = false
callsign      = ON0TST-L
password      = %(el)s
alias         = 61 ON0AAA-R Antwerpen
alias         = 62 ON0BBB-R

[ysf2]
enabled       = true
host          = ysf.example.net
default_tg    = none

[vocoder]
plugin        = /usr/local/lib/smartspotd/vocoder.so

[log]
level         = info
""" % SECRETS


def sets(*triples):
    return [{"section": s, "key": k, "value": v} for s, k, v in triples]


def changed_lines(old, new):
    """The lines of new that are not in old at the same place, when both have as many lines."""
    a, b = old.split("\n"), new.split("\n")
    return [(x, y) for x, y in zip(a, b) if x != y] if len(a) == len(b) else None


@unittest.skipIf(sandbox(), "in a file of tests that start programs, and this is " + sandbox())
class Model(unittest.TestCase):
    # ---- what is shown -------------------------------------------------------------------------

    def test_what_is_shown_is_what_the_hotspot_program_reads(self):
        v = links.view(CONF)
        self.assertEqual(sorted(v), ["networks", "node", "slots"])
        self.assertEqual(v["node"], {"callsign": "ON0TST-HS", "cert_email": "sysop@example.org", "sysop": "ON0TST",
                                     "location": "Oostende", "latitude": "", "longitude": "", "locator": "", "linger_sec": 10})
        nets = v["networks"]
        self.assertEqual(len(nets), 33, "ten reflectors, ten D-STAR, ten Fusion, BrandMeister, AllStar, EchoLink")
        r = nets["reflector"]
        self.assertEqual((r["kind"], r["name"], r["domain"], r["host"], r["port"], r["username"], r["auth_mode"], r["default_tg"]),
                         ("svxlink", "Belgium", "be.svx.example", "", 5300, "ON0TST-T", "authkey", 9990))
        self.assertEqual(r["monitor_tgs"], "54, 9990++", "the comment behind a value is not the value")
        self.assertEqual(r["state_dir"], "/var/lib/smartspotd/pki", "the hotspot program's own default")
        self.assertNotIn("aliases", r, "the aliases are retired: the alias lines in the file are read by nothing")
        self.assertEqual((nets["reflector2"]["host"], nets["reflector2"]["domain"], nets["reflector2"]["auth_mode"]), ("uk.svx.example", "", "cert"))
        self.assertEqual((nets["reflector3"]["host"], nets["reflector3"]["domain"], nets["reflector3"]["port"]), ("", "", 5300))
        bm = nets["brandmeister"]
        self.assertEqual((bm["enabled"], bm["radio_id"], bm["node"], bm["master_host"], bm["master_port"], bm["default_tg"]),
                         (False, 2060000, 206000001, "bm.example.net", 62031, 2061))
        self.assertEqual((nets["allstar"]["node"], nets["allstar"]["register_host"]), (60000, "register.allstarlink.org"))
        d = nets["dstar"]
        self.assertEqual((d["host"], d["module"], d["local_module"], d["reflector"], d["default_tg"]),
                         ("dcs.example.net", "C", "B", "DCS011", 2), "the older names of its keys are read as it reads them")
        self.assertEqual(nets["dstar2"]["host"], "")
        e = nets["echolink"]
        self.assertFalse([n for n in nets if "aliases" in nets[n]])
        self.assertEqual((e["callsign"], e["directory_host"], e["allow_inbound"]), ("ON0TST-L", "servers.echolink.org", True))
        f = nets["fusion2"]
        self.assertEqual((f["enabled"], f["host"], f["default_tg"], f["port"]), (True, "ysf.example.net", "none", 42000), "[ysf2] is [fusion2]")
        self.assertEqual((nets["fusion"]["enabled"], nets["fusion"]["host"]), (False, "europelink.pa7lim.nl"))
        self.assertEqual(v["slots"][1], {"slot": 1, "target": "svxlink", "priority": 2})
        self.assertEqual(v["slots"][2], {"slot": 2, "target": "brandmeister", "priority": 0})
        self.assertEqual(v["slots"][3], {"slot": 3, "target": "allstar", "priority": 0}, "its default")
        self.assertEqual(v["slots"][5], {"slot": 5, "target": "fusion2", "priority": 0})
        self.assertEqual(v["slots"][0], {"slot": 0, "target": "none", "priority": 0})
        self.assertEqual(len(v["slots"]), 10)

    def test_no_secret_is_ever_shown(self):
        text = json.dumps(links.view(CONF))
        for name, secret in SECRETS.items():
            self.assertNotIn(secret, text, name)
        v = links.view(CONF)["networks"]
        self.assertEqual((v["reflector"]["auth_key"], v["brandmeister"]["passphrase"], v["allstar"]["password"], v["echolink"]["password"]),
                         ("***", "***", "***", "***"))
        self.assertEqual(v["reflector2"]["auth_key"], "", "none there: said so, and nothing else")
        for word in ("control", "token", "127.0.0.1:9999", "vocoder", "plugin", "alsa_device", "freq_rx", "ambe_device", "user_db_url",
                     "some_future_key", "proto_major", "default_call\": \"1"):
            self.assertNotIn(word, text, "what the Links tab does not show")

    def test_a_file_that_is_not_one_shows_the_defaults_and_does_not_fail(self):
        for text in ("", "\x00\x01[[[", "[reflector\nport = x\n=\n[slots]\nx = y\n11 = svxlink\n1 = nothing\n", "[brandmeister]\nenabled = maybe\n"):
            v = links.view(text)
            self.assertEqual(len(v["networks"]), 33)
            self.assertEqual(v["slots"][4], {"slot": 4, "target": "svxlink2", "priority": 0})

    # ---- what a change does to the file ------------------------------------------------------------

    def test_a_change_is_that_line_and_no_other(self):
        new, names = links.change(CONF, sets(("reflector", "default_tg", "54"), ("reflector", "monitor_tgs", "54, 8+")))
        self.assertEqual(changed_lines(CONF, new), [
            ("default_tg    = 9990", "default_tg    = 54"),
            ("monitor_tgs   = 54, 9990++" + " " * 18 + "# monitored TGs", "monitor_tgs   = 54, 8+" + " " * 22 + "# monitored TGs")])
        self.assertIn("monitor_tgs   = 54, 9990++" + " " * 18 + "# monitored TGs\n", CONF)
        self.assertEqual(names, ["reflector.default_tg", "reflector.monitor_tgs"])
        v = links.view(new)["networks"]["reflector"]
        self.assertEqual((v["default_tg"], v["monitor_tgs"]), (54, "54, 8+"))

    def test_a_key_under_its_older_name_or_section_is_changed_where_it_is(self):
        new, _ = links.change(CONF, sets(("dstar", "host", "xlx.example.net"), ("dstar", "module", "D"), ("fusion2", "host", "ysf2.example.net"),
                                         ("fusion2", "default_tg", "21")))
        self.assertEqual(changed_lines(CONF, new), [("dstar_host    = dcs.example.net", "dstar_host    = xlx.example.net"),
                                                    ("dstar_module  = c", "dstar_module  = D"),
                                                    ("host          = ysf.example.net", "host          = ysf2.example.net"),
                                                    ("default_tg    = none", "default_tg    = 21")])
        v = links.view(new)["networks"]
        self.assertEqual((v["dstar"]["host"], v["dstar"]["module"], v["fusion2"]["host"], v["fusion2"]["default_tg"]),
                         ("xlx.example.net", "D", "ysf2.example.net", "21"))

    def test_when_a_key_is_there_twice_the_one_that_counts_is_changed(self):
        text = "[brandmeister]\nmaster_port = 1\n[node]\ncallsign = ON0TST-HS\n[brandmeister]\nmaster_port = 62031\n"
        new, _ = links.change(text, sets(("brandmeister", "master_port", "62032")))
        self.assertEqual(new, text.replace("62031", "62032"))
        self.assertEqual(links.view(new)["networks"]["brandmeister"]["master_port"], 62032)

    def test_a_key_or_a_section_that_is_not_there_yet_is_added(self):
        new, _ = links.change(CONF, sets(("reflector2", "name", "UK"), ("fusion", "enabled", "true"), ("reflector3", "host", "third.example.net"),
                                         ("reflector3", "state_dir", "/var/lib/smartspotd/pki3")))
        v = links.view(new)["networks"]
        self.assertEqual((v["reflector2"]["name"], v["fusion"]["enabled"], v["reflector3"]["host"], v["reflector3"]["state_dir"]),
                         ("UK", True, "third.example.net", "/var/lib/smartspotd/pki3"))
        for line in CONF.split("\n"):
            self.assertIn(line, new.split("\n"), "a line that was there is gone")
        self.assertEqual(len(new.split("\n")) - len(CONF.split("\n")), 1 + 3 + 4, "one line, a section of one, a section of two")

    def test_what_is_not_changed_stays_byte_for_byte(self):
        new, _ = links.change(CONF, sets(("echolink", "enabled", "true"), ("slots", "6", "echolink+")))
        for name, secret in SECRETS.items():
            self.assertEqual(CONF.count(secret), new.count(secret), name)
        for line in ("some_future_key = kept as it is", "proto_major   = 3", "plugin        = /usr/local/lib/smartspotd/vocoder.so",
                     "username      = hotspot                 ; the hotspot program's own login", "# REQUIRED. Set to your callsign.",
                     "user_db_url   = https://db.example.net/user.csv", "freq_rx       = 433.0000", "default_call  = 1 9990"):
            self.assertIn(line, new.split("\n"))
        self.assertEqual(links.view(new)["slots"][6], {"slot": 6, "target": "echolink", "priority": 1})

    def test_a_secret_stays_unless_a_new_one_is_given(self):
        new, names = links.change(CONF, sets(("brandmeister", "passphrase", "made-up-new-passphrase-1")))
        self.assertEqual(changed_lines(CONF, new), [("passphrase    = " + SECRETS["bm"], "passphrase    = made-up-new-passphrase-1")])
        self.assertEqual(names, ["brandmeister.passphrase"], "what is said about the change names the key, not the value")
        for value in ("", " ", "***"):
            with self.assertRaises(Refused, msg=repr(value)):
                links.change(CONF, sets(("brandmeister", "passphrase", value)))
        with self.assertRaises(Refused):
            links.change(CONF, sets(("reflector", "auth_key", "")))

    def test_no_change_is_no_change(self):
        new, names = links.change(CONF, sets(("reflector", "port", "5300"), ("brandmeister", "enabled", "false")))
        self.assertEqual((new, names), (CONF, []))
        self.assertEqual(links.change(CONF, []), (CONF, []))

    # ---- what is refused ---------------------------------------------------------------------------

    def test_only_the_sections_and_keys_of_the_links_tab(self):
        for section, key, value in (
                ("control", "password", "x"), ("control", "token", "x"), ("control", "enabled", "on"), ("control", "bind", "0.0.0.0:9999"),
                ("control", "username", "x"), ("control", "web_root", "/tmp"), ("control", "helper_path", "/tmp/x"),
                ("audio", "alsa_device", "x"), ("audio", "tts_cmd", "x"), ("radio", "freq_tx", "145.000"), ("radio.main", "freq_tx", "145.000"),
                ("vocoder", "plugin", "/tmp/x.so"), ("gpio", "chip", "x"), ("dtmf", "enabled", "off"), ("log", "level", "debug"),
                ("node", "callsign", "ON0XXX"), ("node", "linger", "5"), ("node", "default_call", "1 8"),
                ("reflector", "proto_major", "2"), ("reflector", "tcp_heartbeat_ms", "1"), ("reflector", "alias", "1 x"),
                ("brandmeister", "linger_sec", "30"), ("dstar", "linger_sec", "30"), ("echolink", "linger_sec", "30"), ("fusion2", "linger_sec", "30"),
                ("brandmeister", "ambe_device", "/dev/null"), ("brandmeister", "user_db", "/etc/passwd"), ("brandmeister", "user_db_url", "http://x"),
                ("brandmeister", "software_id", "x"), ("dstar", "ambe_device", "x"), ("fusion", "ambe_baud", "1"),
                ("reflector11", "host", "x.example"), ("reflector0", "host", "x.example"), ("dstar11", "host", "x"), ("fusion99", "host", "x"),
                ("ysf2", "host", "x.example"), ("ysf", "port", "42001"), ("reflector1", "host", "x.example"), ("dstar1", "port", "30052"),
                ("svxlink", "host", "x"), ("slots", "10", "svxlink"), ("slots", "a", "svxlink"), ("slots", "", "svxlink"),
                ("", "host", "x"), ("reflector]\n[control", "password", "x"), ("reflector", "host]\npassword", "x"), ("reflector", "", "x")):
            with self.assertRaises(Refused, msg="[%s] %s" % (section, key)):
                links.change(CONF, sets((section, key, value)))

    def test_only_values_of_the_right_kind(self):
        for section, key, value in (
                ("reflector", "port", "0"), ("reflector", "port", "65536"), ("reflector", "port", "53x"), ("reflector", "port", ""),
                ("reflector", "port", "-1"), ("reflector", "default_tg", "4294967296"), ("reflector", "default_tg", "1e3"),
                ("reflector", "auth_mode", "none"), ("reflector", "host", "a b"), ("reflector", "host", "x.example\npassword = y"),
                ("reflector", "host", "x.example\r"), ("reflector", "domain", "x" * 128), ("reflector", "domain", "-x.example"),
                ("reflector", "name", "Belgium # no"), ("reflector", "name", "; no"), ("reflector", "name", "x" * 24),
                ("reflector", "name", "tab\there"), ("reflector", "name", "nul\x00"), ("reflector", "monitor_tgs", "54, abc"),
                ("reflector", "username", "ON0 TST"), ("reflector", "state_dir", "/etc/smartspotd"), ("reflector", "state_dir", "/var/lib/smartspotd/../x"),
                ("reflector", "state_dir", "/var/lib/smartspotd"), ("reflector", "state_dir", "pki"), ("reflector", "state_dir", "/var/lib/smartspotd/a b"),
                ("reflector", "auth_key", "x" * 128), ("reflector", "auth_key", " lead"), ("reflector", "auth_key", "a #b"),
                ("brandmeister", "enabled", "maybe"), ("brandmeister", "enabled", ""), ("brandmeister", "color_code", "16"),
                ("brandmeister", "slot", "3"), ("brandmeister", "tx_level", "1000"),
                ("brandmeister", "url", "x" * 128), ("dstar", "module", "BB"), ("dstar", "module", "1"), ("dstar", "default_tg", "27"),
                ("dstar", "my_suffix", "TOOLONG"), ("fusion", "default_tg", "room"), ("echolink", "allow_inbound", "2"),
                ("node", "cert_email", "not an address"), ("node", "latitude", "north"), ("node", "latitude", "91"), ("node", "longitude", "-181"),
                ("node", "locator", "ZZ99"), ("node", "linger_sec", ""), ("node", "linger_sec", "-1"), ("node", "linger_sec", "3601"),
                ("node", "linger_sec", "12abc"), ("node", "linger_sec", "5.5"), ("node", "linger_sec", "1e3"), ("node", "linger_sec", " 5"),
                ("node", "linger_sec", "\u0665"), ("node", "linger_sec", "99999999999"), ("node", "linger_sec", "ten"),
                ("slots", "1", "svxlink11"), ("slots", "1", "pager"), ("slots", "1", "svxlink++++++++++"),
                ("slots", "1", "svxlink # x")):
            with self.assertRaises(Refused, msg="[%s] %s = %r" % (section, key, value)):
                links.change(CONF, sets((section, key, value)))
        for bad in (None, "x", [None], [{}], [{"section": "reflector", "key": "port"}], [{"section": "reflector", "key": "port", "value": 5300}],
                    [{"section": 1, "key": "port", "value": "1"}], sets(("reflector", "port", "5301")) * 65,
                    [{"section": "reflector", "key": "port", "value": "5301", "more": "x"}]):
            with self.assertRaises(Refused, msg=repr(bad)[:60]):
                links.change(CONF, bad)

    def test_the_time_in_focus(self):
        """[node] linger_sec: the one time there is, for every link, and none of a network's. Ten seconds when nobody wrote it down,
        as in src/config.c; what somebody did write down stays what it is, the thirty seconds of before included."""
        def has(text):
            return links.view(text)["node"]["linger_sec"]
        head = "[node]\n# REQUIRED. Set to your callsign.\n"
        self.assertNotIn("linger_sec", CONF)
        self.assertEqual(has(CONF), 10)
        self.assertEqual(links.view("")["node"]["linger_sec"], 10)
        written = CONF.replace(head, head + "linger_sec    = 30    # as it always was\n")
        self.assertEqual(has(written), 30)
        # what the hotspot program makes of a line that somebody wrote there (config_load: atoi, nothing below 0)
        for value, sec in (("0", 0), ("-5", 0), ("abc", 0), ("7200", 7200), ("12 s", 12)):
            self.assertEqual(has(CONF.replace(head, head + "linger_sec = %s\n" % value)), sec, value)
        # it is so already: nothing is written, and so nothing is taken over
        self.assertEqual(links.change(CONF, sets(("node", "linger_sec", "10"))), (CONF, []))
        self.assertEqual(links.change(written, sets(("node", "linger_sec", "30"))), (written, []))
        new, names = links.change(written, sets(("node", "linger_sec", "45")))
        self.assertEqual(names, ["node.linger_sec"])
        self.assertEqual(changed_lines(written, new), [("linger_sec    = 30    # as it always was", "linger_sec    = 45    # as it always was")])
        new, names = links.change(written, sets(("node", "linger_sec", "10")))
        self.assertEqual((names, has(new)), (["node.linger_sec"], 10), "thirty that was written is changed into ten by who asks for it")
        new, names = links.change(CONF, sets(("node", "linger_sec", "0")))
        self.assertEqual((names, has(new), len(new.split("\n")) - len(CONF.split("\n"))), (["node.linger_sec"], 0, 1))
        for line in CONF.split("\n"):
            self.assertIn(line, new.split("\n"), "a line that was there is gone")
        # a new unit: the configuration it is made from says it (image/customize.sh, bootstrap.sh)
        with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "config", "smartspotd.conf.example"), encoding="utf-8") as f:
            shipped = f.read()
        self.assertEqual((has(shipped), shipped.count("\nlinger_sec    = 10 "), shipped.count("\nlinger_sec")), (10, 1, 1))
        # no link has one of its own
        self.assertFalse([n for n, net in links.view(new)["networks"].items() if "linger_sec" in net])
        with self.assertRaises(Refused) as e:
            links.change(CONF, sets(("node", "linger_sec", "3601")))
        self.assertEqual(str(e.exception), "Delay before returning to monitoring (seconds): a number from 0 to 3600")

    def test_a_change_of_many_is_all_or_nothing(self):
        with self.assertRaises(Refused):
            links.change(CONF, sets(("reflector", "default_tg", "54"), ("reflector", "port", "0")))
        with self.assertRaises(Refused):
            links.change(CONF, sets(("reflector", "default_tg", "54"), ("reflector", "default_tg", "55")))

    def test_a_change_of_more_keys_than_the_tab_has_at_once(self):
        many = [(s, k, "4%04d" % n) for n, (s, k) in enumerate(
            (s, k) for k in ("port", "default_tg") for s in links.SECTIONS if s.startswith("reflector") or (k == "port" and s[:3] in ("dst", "fus")))]
        self.assertEqual(len(many), 40)
        many += [("reflector%s" % ("" if i == 0 else i + 1), "name", "n%d" % i) for i in range(10)]
        many += [("fusion%s" % ("" if i == 0 else i + 1), "name", "n%d" % i) for i in range(10)]
        many += [("dstar%s" % ("" if i == 0 else i + 1), "tx_level", "%d" % i) for i in range(5)]
        self.assertEqual(len(many), links.MAX_SETS + 1)
        new, names = links.change(CONF, sets(*many[:links.MAX_SETS]))
        self.assertGreater(len(names), links.MAX_SETS - 4)          # (a few are so already)
        with self.assertRaises(Refused):
            links.change(CONF, sets(*many))

    def test_a_file_that_is_not_plain_text_is_left_alone(self):
        for text in (CONF.replace("\n", "\r\n"), CONF + "\x00", CONF.replace("Belgium", "Belgi\ufffd"), "[reflector]\rhost = a.example\n"):
            with self.assertRaises(Refused):
                links.change(text, sets(("reflector", "port", "5301")))
        self.assertEqual(links.change(CONF, sets(("reflector", "port", "5301")))[1], ["reflector.port"])

    def test_no_line_longer_than_the_hotspot_program_reads(self):
        # the comment behind a value stays; with a long one the line would pass the 511 bytes smartspotd reads of a line,
        # and what is behind them would be read as a line of its own
        text = CONF.replace("host          =\n", "host          = a.example   # " + "x" * 300 + " auth_key = taken-over\n", 1)
        self.assertEqual(links.change(text, sets(("reflector", "host", "b.example")))[1], ["reflector.host"])
        with self.assertRaises(Refused):
            links.change(text, sets(("reflector", "host", ", ".join(["h%02d.example.net" % i for i in range(14)]))))

    def test_what_was_written_is_read_back_before_it_is_kept(self):
        # the last guard: if the line that was written does not read as what was asked (here: a writer that is made
        # to write nothing), the change is refused and not kept
        real = links._rewrite                                          # pylint: disable=protected-access
        links._rewrite = lambda line, value: line                      # pylint: disable=protected-access
        try:
            with self.assertRaises(Refused):
                links.change(CONF, sets(("reflector", "port", "5301")))
        finally:
            links._rewrite = real                                      # pylint: disable=protected-access
        self.assertEqual(links.change(CONF, sets(("reflector", "port", "5301")))[1], ["reflector.port"])

    def test_a_change_after_which_the_hotspot_program_would_not_start_is_refused(self):
        for bad in (sets(("brandmeister", "enabled", "true"), ("brandmeister", "radio_id", "0")),
                    sets(("brandmeister", "enabled", "true"), ("brandmeister", "default_tg", "0")),
                    sets(("reflector", "domain", "")),                                              # neither a domain nor a host
                    sets(("reflector3", "host", "third.example.net")),                              # cert, and no directory of its own
                    sets(("reflector2", "auth_mode", "authkey"))):                                  # no key
            with self.assertRaises(Refused, msg=repr(bad)):
                links.change(CONF, bad)
        new, _ = links.change(CONF, sets(("brandmeister", "enabled", "true")))                     # with what is there, it starts
        self.assertTrue(links.view(new)["networks"]["brandmeister"]["enabled"])
        new, _ = links.change(CONF, sets(("reflector2", "auth_mode", "authkey"), ("reflector2", "auth_key", "made-up-second-key-7")))
        self.assertEqual(links.view(new)["networks"]["reflector2"]["auth_key"], "***")
        # a file that would not start as it is can still be changed, also into one that does
        broken = CONF.replace("radio_id      = 2060000", "radio_id      = 0").replace("enabled       = no", "enabled       = yes")
        new, _ = links.change(broken, sets(("brandmeister", "color_code", "2")))
        self.assertEqual(links.view(new)["networks"]["brandmeister"]["color_code"], 2)
        links.change(broken, sets(("brandmeister", "radio_id", "2060001")))

    # ---- a new link -------------------------------------------------------------------------------

    def test_a_new_link_starts_at_a_tx_level_of_100(self):
        """What a link that nobody wrote a TX level down for has, wherever the link has one: what the Links tab shows and
        saves, as the hotspot program takes it (src/config.c; tests/apply/test_apply.c there)."""
        for n, net in links.view("")["networks"].items():
            self.assertEqual(net.get("tx_level"), 100 if net["kind"] in ("brandmeister", "dstar", "fusion") else None, n)
        # what is written down stays what it is, whatever it is
        mine = "[dstar2]\nhost = dcs.example.net\ntx_level = 0\n[ysf3]\ntx_level = 250\n[brandmeister]\ntx_level = 40\n"
        nets = links.view(mine)["networks"]
        self.assertEqual([nets[n]["tx_level"] for n in ("dstar2", "fusion3", "brandmeister", "dstar")], [0, 250, 40, 100])
        # saving another setting of such a link writes that line and leaves those as they are
        new, names = links.change(mine, sets(("dstar2", "port", "30052"), ("fusion3", "name", "Room")))
        self.assertEqual(names, ["dstar2.port", "fusion3.name"])
        nets = links.view(new)["networks"]
        self.assertEqual([nets[n]["tx_level"] for n in ("dstar2", "fusion3", "brandmeister")], [0, 250, 40])
        for line in mine.split("\n"):
            self.assertIn(line, new.split("\n"))
        # a new link saved as the tab shows it: that is so already, and is not written
        self.assertEqual(links.change("", sets(("dstar3", "tx_level", "100"))), ("", []))
        new, names = links.change("", sets(("dstar3", "host", "dcs.example.net"), ("dstar3", "tx_level", "100")))
        self.assertEqual((names, new.strip("\n")), (["dstar3.host"], "[dstar3]\nhost = dcs.example.net"), "the host and nothing else is written")
        # the one a unit is made from says the same where it says anything
        with open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "config", "smartspotd.conf.example"), encoding="utf-8") as f:
            nets = links.view(f.read())["networks"]
        self.assertEqual([nets[n]["tx_level"] for n in ("brandmeister", "dstar", "fusion")], [100, 100, 100])

    # ---- the aliases and the lingers of the links, retired ------------------------------------------------

    def test_alias_lines_are_read_by_nothing_and_never_written(self):
        """An alias line that is still in a file (retire.py takes them out at the next start) is neither shown nor
        changed: a change of the link's other settings leaves it where and as it is, and no change writes one."""
        self.assertIn("alias         = 9990 Parrot", CONF)
        self.assertFalse(hasattr(links, "aliases") or hasattr(links, "save_aliases") or hasattr(links, "MAX_ALIASES"))
        without = "\n".join(x for x in CONF.split("\n") if not x.startswith("alias "))
        self.assertEqual(links.view(without), links.view(CONF), "an alias line made a difference")
        new, names = links.change(CONF, sets(("reflector", "default_tg", "54"), ("echolink", "callsign", "ON0TST-R")))
        self.assertEqual(names, ["reflector.default_tg", "echolink.callsign"])
        self.assertEqual([x for x in new.split("\n") if x.startswith("alias")], [x for x in CONF.split("\n") if x.startswith("alias")])
        new, _ = links.change(without, sets(("reflector", "default_tg", "54"), ("echolink", "callsign", "ON0TST-R")))
        self.assertNotIn("alias", new.replace("# alias", ""))
        for section in ("reflector", "echolink", "brandmeister", "dstar", "fusion2"):
            with self.assertRaises(Refused):
                links.change(CONF, sets((section, "alias", "8 Regio")))

    def test_a_linger_of_a_link_is_read_by_nothing_and_never_written(self):
        """A linger_sec line that is still in a link's section: not shown, whatever it says; not in the way of a save (one
        below 1 of BrandMeister kept the program of before from starting); left where it is by a change of something else."""
        for value in ("30", "0", "-1", "abc", ""):
            mine = CONF.replace("[brandmeister]\n", "[brandmeister]\nlinger_sec = %s\n" % value).replace("[echolink]\n", "[echolink]\nlinger_sec = %s\n" % value)
            self.assertEqual(mine.count("\nlinger_sec = "), 2)
            self.assertEqual(links.view(mine), links.view(CONF), value)
            self.assertEqual(links.problems(links.view(mine)), set(), value)
            new, names = links.change(mine, sets(("brandmeister", "color_code", "3"), ("echolink", "callsign", "ON0TST-R")))
            self.assertEqual((names, new.count("\nlinger_sec = %s\n" % value)), (["brandmeister.color_code", "echolink.callsign"], 2))
            self.assertEqual(links.view(new)["node"]["linger_sec"], 10, "a link's own was taken for the delay of all")

    def test_what_is_there_already_is_no_change(self):
        """However it is written in the file: a change is what starts the hotspot program again (test_apply.py)."""
        for section, key, value in (("reflector", "auth_key", SECRETS["refl"]), ("brandmeister", "passphrase", SECRETS["bm"]),
                                    ("reflector", "default_tg", "9990"), ("reflector", "port", "5300")):
            self.assertEqual(links.change(CONF, sets((section, key, value))), (CONF, []), key)


def card(tc, b, text=CONF):
    """Give the simulated unit the configuration of a card in use, as the hotspot program's user owns it."""
    path = b.env.node_conf
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o640)
    tc.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
    return path


@unittest.skipIf(sandbox(), "a simulated unit, and this is " + sandbox())
class Asked(unittest.TestCase):
    def setUp(self):
        self.b = Bench(self, ethernet=True, callsign="ON0TST-HS")
        self.b.boot()
        self.path = card(self, self.b)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def test_the_links_as_the_pages_get_them(self):
        ans = self.b.ask({"op": "links-get"})
        self.assertEqual(ans["ok"], True)
        self.assertEqual(ans["links"], links.view(CONF))
        self.assertEqual(self.read(), CONF, "looking changed the file")

    def test_a_change_is_written_once_and_starts_nothing(self):
        before = len(self.b.world.calls)
        ans = self.b.ask({"op": "links-set", "sets": sets(("reflector", "default_tg", "54"), ("brandmeister", "passphrase", "made-up-new-passphrase-1"))})
        self.assertEqual((sorted(ans), ans["ok"], ans["saved"]), (["apply", "ok", "saved"], True, 2))
        new = self.read()
        self.assertEqual(changed_lines(CONF, new), [("default_tg    = 9990", "default_tg    = 54"),
                                                    ("passphrase    = " + SECRETS["bm"], "passphrase    = made-up-new-passphrase-1")])
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640, "the file keeps its mode")
        self.assertEqual({tuple(argv[:3]) for argv, _ in self.b.world.calls[before:]}, {("systemctl", "show", "smartspotd.service")}, "a program was run for it")
        self.assertEqual(self.b.events("start smartspotd.service"), [], "the hotspot program was started")
        self.assertFalse(os.path.exists(self.path + ".new"))
        self.assertTrue(any("links" in line and "reflector.default_tg" in line and "brandmeister.passphrase" in line for line in self.b.logs),
                        "the log does not say what was changed")
        self.b.assert_secret_only_in("made-up-new-passphrase-1", ["/etc/smartspotd/smartspotd.conf"])
        for secret in SECRETS.values():
            for line in self.b.logs + self.b.answers:
                self.assertNotIn(secret, line)
        ans = self.b.ask({"op": "links-get"})
        self.assertEqual((ans["links"]["networks"]["reflector"]["default_tg"], ans["links"]["networks"]["brandmeister"]["passphrase"]), (54, "***"))

    def test_what_is_refused_leaves_the_file_alone(self):
        for req in ({"op": "links-set", "sets": sets(("control", "password", "x"))},
                    {"op": "links-set", "sets": sets(("reflector", "default_tg", "54"), ("reflector", "port", "0"))},
                    {"op": "links-set", "sets": "x"}, {"op": "links-set"}, {"op": "links-set", "sets": []},
                    {"op": "links-aliases", "section": "control", "aliases": [{"key": 1, "name": "x"}]},
                    {"op": "links-aliases", "section": "reflector", "aliases": "1 x"}, {"op": "links-aliases", "section": "reflector"},
                    {"op": "links-aliases", "section": "echolink", "aliases": [{"key": 70, "call": "ON0CCC-L", "name": "Gent"}]},
                    {"op": "links-reconnect", "slot": 1}, {"op": "links-restart"}, {"op": "links-get-raw"}, {"op": "links"}):
            ans = self.b.ask(req)
            self.assertEqual(ans.get("ok"), False, req)
            self.assertEqual(self.read(), CONF, req)
        for line in self.b.answers:
            for secret in SECRETS.values():
                self.assertNotIn(secret, line)

    def test_aliases_are_not_saved_any_more(self):
        """What saved the aliases of a link before they were retired: no such request now, and nothing is written."""
        ans = self.b.ask({"op": "links-aliases", "section": "echolink", "aliases": [{"key": 70, "call": "ON0CCC-L", "name": "Gent"}]})
        self.assertEqual(ans.get("ok"), False)
        self.assertEqual(self.read(), CONF)
        self.assertEqual(self.b.events("start smartspotd.service"), [])

    def test_a_unit_without_the_file_or_with_one_that_is_too_large(self):
        os.remove(self.path)
        self.assertEqual(self.b.ask({"op": "links-get"}).get("ok"), False)
        self.assertEqual(self.b.ask({"op": "links-set", "sets": sets(("reflector", "port", "5301"))}).get("ok"), False)
        self.assertFalse(os.path.exists(self.path), "a file was made")
        card(self, self.b, CONF + "# filler\n" * 200000)
        self.assertEqual(self.b.ask({"op": "links-get"}).get("ok"), False)
        self.assertEqual(self.b.ask({"op": "links-set", "sets": sets(("reflector", "port", "5301"))}).get("ok"), False)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    LINKS = "/dashboard/links"

    def card_unit(self):
        b = self.unit()
        card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        return b

    def read(self):
        with open(self.b.env.node_conf, encoding="utf-8") as f:
            return f.read()

    def get(self, cookie=None, **kw):
        status, headers, text = self.http("GET", self.LINKS, cookie=cookie, **kw)
        return status, headers, (json.loads(text) if text.startswith("{") else text)

    def post(self, cookie, op, data, token=None, **kw):
        if token is None:
            token = self.get(cookie)[2]["token"]
        status, _, text = self.http("POST", self.LINKS, {"token": token, "op": op, "data": json.dumps(data)}, cookie=cookie, **kw)
        return status, (json.loads(text) if text.startswith("{") else text)

    def test_signed_in_the_links_are_read_and_saved_and_read_back(self):
        b = self.card_unit()
        cookie = self.sign_in()
        status, headers, got = self.get(cookie)
        self.assertEqual((status, headers["content-type"]), (200, "application/json"))
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(got["ok"], True)
        self.assertEqual(got["config"], links.view(self.conf))
        self.assertEqual(sorted(got), ["apply", "config", "lookup", "lookup_by", "ok", "token"])     # who chose the lookup (test_lookup.py)
        self.assertIsNone(got["lookup"], "an address lookup nobody has set up (test_lookup.py)")
        status, ans = self.post(cookie, "set", {"sets": sets(("reflector", "name", "Vlaanderen"), ("reflector", "auth_key", "made-up-new-key-9"),
                                                             ("slots", "6", "echolink+"))})
        self.assertEqual((status, sorted(ans), ans["ok"], ans["saved"]), (200, ["apply", "ok", "saved"], True, 3))
        back = self.get(cookie)[2]["config"]
        self.assertEqual((back["networks"]["reflector"]["name"], back["networks"]["reflector"]["auth_key"], back["slots"][6]),
                         ("Vlaanderen", "***", {"slot": 6, "target": "echolink", "priority": 1}))
        old, new = self.conf.split("\n"), self.read().split("\n")
        self.assertEqual(sorted(x for x in new if x not in old), ["6 = echolink+", "auth_key      = made-up-new-key-9", "name          = Vlaanderen"])
        self.assertEqual(sorted(x for x in old if x not in new), ["auth_key      = " + SECRETS["refl"], "name          = Belgium"])
        before = self.read()
        status, ans = self.post(cookie, "aliases", {"section": "reflector", "aliases": [{"key": 8, "name": "Regio"}]})
        self.assertEqual((status, ans["ok"]), (400, False), "the aliases are retired: there is nothing to save them with")
        self.assertEqual(self.read(), before)
        self.assertNotIn("aliases", self.get(cookie)[2]["config"]["networks"]["reflector"])
        # nothing of it went to the hotspot program, and nothing was started from here
        self.assertEqual(self.backend.passed_on(), [])
        self.assertEqual(self.backend.cmds, [])
        self.assertEqual(b.events("start smartspotd.service"), [])
        for secret in list(SECRETS.values()) + ["made-up-new-key-9"]:
            for r in self.responses:
                self.assertNotIn(secret, r, "a secret in an answer of the pages")
            for line in b.logs:
                self.assertNotIn(secret, line)

    def test_the_time_in_focus_is_saved_once_and_read_back_and_only_signed_in(self):
        b = self.card_unit()
        marker = b.env.p(apply.MARK)
        ask = {"sets": sets(("node", "linger_sec", "25"))}
        status, _, _ = self.http("POST", self.LINKS, {"token": self.token(), "op": "set", "data": json.dumps(ask)})
        self.assertEqual((status, self.read(), os.path.exists(marker)), (403, self.conf, False), "somebody who is not signed in")
        cookie = self.sign_in()
        self.assertEqual(self.get(cookie)[2]["config"]["node"]["linger_sec"], 10)
        for value in ("", "3601", "-1", "12abc", "5.5"):
            status, ans = self.post(cookie, "set", {"sets": sets(("node", "linger_sec", value))})
            self.assertEqual((status, ans["ok"]), (400, False), value)
            self.assertIn("Delay before returning to monitoring", ans["error"])
            self.assertEqual((self.read(), os.path.exists(marker)), (self.conf, False), value)
        status, ans = self.post(cookie, "set", {"sets": sets(("node", "linger_sec", "10"))})
        self.assertEqual((status, ans["ok"], ans["saved"]), (200, True, 0), "it is ten already")
        self.assertEqual((self.read(), os.path.exists(marker)), (self.conf, False), "written for nothing")
        status, ans = self.post(cookie, "set", ask)
        self.assertEqual((status, ans["ok"], ans["saved"]), (200, True, 1))
        self.assertEqual([x for x in self.read().split("\n") if x not in self.conf.split("\n")], ["linger_sec = 25"])
        self.assertEqual(self.get(cookie)[2]["config"]["node"]["linger_sec"], 25)
        with open(marker, encoding="utf-8") as f:
            word = f.read()
        status, ans = self.post(cookie, "set", ask)
        self.assertEqual((ans["ok"], ans["saved"]), (True, 0))
        with open(marker, encoding="utf-8") as f:
            self.assertEqual(f.read(), word, "the same again was told to the hotspot program")
        self.assertEqual(self.backend.cmds, [])
        self.assertEqual(b.events("start smartspotd.service"), [])

    def test_who_is_not_signed_in_gets_none_of_it(self):
        self.card_unit()
        self.assertEqual(self.get()[::2], (401, ""))
        self.assertEqual(self.get("smartspot_setup=" + "A" * 32)[::2], (401, ""), "a made-up session")
        status, _, text = self.http("POST", self.LINKS, {"token": "x" * 32, "op": "set", "data": json.dumps({"sets": sets(("reflector", "port", "5301"))})})
        self.assertEqual(status, 403)
        self.assertNotIn("apply", text)
        status, _, _ = self.http("POST", self.LINKS, {"token": self.token(), "op": "set",
                                                      "data": json.dumps({"sets": sets(("reflector", "port", "5301"))})})
        self.assertEqual(status, 403, "the sign-in form's token is not a session")
        status, _, monitor = self.http("GET", "/dashboard/monitor")
        self.assertIn(status, (200, 503), "the Monitor is not there to look at any more")
        self.assertIn('"v":1', monitor)
        for word in ("auth_key", "passphrase", "state_dir", "be.svx.example", "networks"):
            self.assertNotIn(word, monitor)
        self.assertEqual(self.read(), self.conf)

    def test_a_form_of_another_site_an_old_page_or_another_name(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        data = {"sets": sets(("reflector", "port", "5301"))}
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.post(cookie, "set", data, token, headers=(("Origin", origin),))[0], 403, origin)
            self.assertEqual(self.get(cookie, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.post(cookie, "set", data, token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.get(cookie, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.post(cookie, "set", data, token, host="evil.example")[0], 403)
        self.assertEqual(self.get(cookie, host="evil.example")[0], 421)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.post(cookie, "set", data, bad)[0], 403, "token %r" % bad[:6])
        self.assertEqual(self.read(), self.conf)
        status, ans = self.post(cookie, "set", data, token, headers=(("Origin", "http://smartspot.local"),))
        self.assertEqual((status, ans["ok"], ans["saved"]), (200, True, 1))

    def test_signed_out_or_a_session_that_ran_out_cannot_any_more(self):
        self.card_unit()
        data = {"sets": sets(("reflector", "port", "5301"))}
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.get(cookie)[0], 401)
        self.assertEqual(self.post(cookie, "set", data, token)[0], 403)
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self.skew = portal_idle() + 5
        self.assertEqual(self.get(cookie)[0], 401, "a session nobody used for that long")
        self.assertEqual(self.post(cookie, "set", data, token)[0], 403)
        self.skew = 0.0
        mine, other = self.sign_in(), self.sign_in()
        token = self.get(other)[2]["token"]
        self.http("POST", "/setup-code", {"token": self.get(mine)[2]["token"], "code": "a code of my own 1"}, cookie=mine)
        self.assertEqual(self.post(other, "set", data, token)[0], 403, "the setup code was changed: the other sessions are over")
        self.assertEqual(self.get(other)[0], 401)
        self.assertEqual(self.post(mine, "set", data)[0], 200, "and the one who changed it goes on")
        self.assertEqual(self.post(mine, "set", data)[1]["saved"], 0, "the same again changes nothing")

    def test_only_this_one_operation_and_only_well_formed(self):
        b = self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        for op, data in (("reconnect", {"slot": 1}), ("reset_cert", {"slot": 1}), ("service", {"action": "restart"}), ("get", {}), ("", {}),
                         ("set_config", {"section": "control", "key": "password", "value": "x"}), ("set", {"sets": sets(("control", "password", "x"))}),
                         ("set", {"sets": sets(("node", "callsign", "ON0XXX"))}), ("set", {}), ("set", []), ("set", "x"), ("set", {"sets": [], "more": 1}),
                         ("aliases", {"section": "allstar", "aliases": []}), ("aliases", {"section": "reflector"}),
                         ("aliases", {"section": "reflector", "aliases": [{"key": 8, "name": "Regio"}]}),
                         # nothing of the controller's other requests can be named through here
                         ("set", {"op": "callsign", "callsign": "ON0XXX-HS"}), ("set", {"op": "links-set", "sets": sets(("reflector", "port", "5301"))}),
                         ("aliases", {"op": "ssh-key-add", "key": "ssh-ed25519 AAAA made-up"}), ("callsign", {"op": "callsign", "callsign": "ON0XXX-HS"}),
                         ("set", {"sets": sets(("reflector", "port", "5301")), "op": "callsign", "callsign": "ON0XXX-HS"}),
                         ("set", {"sets": sets(("brandmeister", "enabled", "true"), ("brandmeister", "radio_id", "0"))})):
            status, ans = self.post(cookie, op, data, token)
            self.assertEqual((status, ans.get("ok")), (400, False), "%s %r" % (op, data))
            self.assertIsInstance(ans.get("error"), str)
        status, _, text = self.http("POST", self.LINKS, {"token": token, "op": "set", "data": "{not json"}, cookie=cookie)
        self.assertEqual((status, json.loads(text)["ok"]), (400, False))
        for path in ("/dashboard/links/", "/dashboard/links/reflector", "/dashboard/link", "/dashboard/config", "/dashboard/links.json"):
            self.assertIn(self.http("GET", path, cookie=cookie)[0], (403, 404), path)
            self.assertIn(self.http("POST", path, {"token": token, "op": "set", "data": "{}"}, cookie=cookie)[0], (403, 404), path)
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertNotEqual(self.http(method, self.LINKS, cookie=cookie)[0], 200, method)
        self.assertEqual(self.read(), self.conf)
        self.assertEqual(self.backend.cmds, [])
        self.assertEqual(b.events("start smartspotd.service"), [])

    def test_the_setup_network_has_no_links(self):
        b = self.start(cable=False, callsign="ON0TST-HS")
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        card(self, b)
        token = self.token(address="ap")
        status, headers, text = self.http("GET", self.LINKS, address="ap")
        self.assertEqual((status, headers["location"], text), (302, "http://127.0.0.1/", ""))
        status, _, text = self.http("POST", self.LINKS, {"token": token, "op": "set", "data": json.dumps({"sets": sets(("reflector", "port", "5301"))})},
                                    address="ap")
        self.assertIn(status, (403, 404))
        self.assertEqual(self.read(), CONF)

    def test_when_the_controller_does_not_answer(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.get(cookie)[2]["token"]
        self._stop_controller()
        self.assertEqual(self.get(cookie)[0], 503)
        status, ans = self.post(cookie, "set", {"sets": sets(("reflector", "port", "5301"))}, token)
        self.assertEqual((status, ans["ok"]), (503, False))
        self.assertEqual(self.read(), self.conf)


def portal_idle():
    from smartspot_setup import portal              # pylint: disable=import-outside-toplevel
    return portal.SESSION_IDLE


if __name__ == "__main__":
    unittest.main(verbosity=2)
