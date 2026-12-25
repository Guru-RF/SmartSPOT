#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The address lookup of the dashboard's Links tab: what is typed goes to the
one address service the owner named in setup.conf, over HTTPS, when somebody
who is signed in asks for it, and to nobody else; what comes back is a few
places with their position, for that person to pick one from. Nothing of it is
written down, and nothing of it is kept, but for what OpenStreetMap's public
service answered: that is in this process's memory for a while, because the
same question must not go there again.

  Text      lookup.py as text in, text out: which address of a service is
            taken, the locator, what is made of an answer; what may go to
            OpenStreetMap's public service.
  Often     how often that one is asked at the most: the time is the test's
            own, and the service a list.
  Asked     one lookup against a stand-in for such a service: HTTPS on the
            test container's loopback, with a certificate made here. What it
            gets to see, to the byte, and what happens when it is slow, away,
            somebody else, or answers nonsense.
  Pages     the real pages over HTTP, as in test_links.py: who can ask and
            who cannot, the limits, and that nothing of it stays anywhere.
  Public    the same pages on a unit whose owner chose OpenStreetMap's public
            service, and what happens when it is changed for another or none.
  Switch    that service switched on and off on the Links tab by who is
            signed in, with a yes to what the page says about it; what
            setup.conf says comes first. Switching asks nothing of anybody.
            Places in several languages, with and without a country.

No place in here exists, and no address of anybody's is in it. The last three
classes open sockets, so they only run in the tests container without a
network (support.sandbox()). OpenStreetMap's service is never asked by a test:
its name leads to the stand-in (leads_to()).
"""
import contextlib
import json
import math
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))    # python3 -I: say where the tests are

import test_dash                                                   # noqa: E402  pylint: disable=wrong-import-position
import test_lan                                                    # noqa: E402  pylint: disable=wrong-import-position
import test_links                                                  # noqa: E402  pylint: disable=wrong-import-position
from support import Bench, sandbox, tmpdir                         # noqa: E402  pylint: disable=wrong-import-position
from smartspot_setup import config, links, lookup, portal          # noqa: E402  pylint: disable=wrong-import-position

LICENCE = "Data © OpenStreetMap contributors, ODbL 1.0. http://osm.org/copyright"
WORD, OSM_HOST = "openstreetmap-public", "nominatim.openstreetmap.org"      # how the owner chooses it in setup.conf, and who is asked then


def place(lat="51.5", lon="2.5", name="Kade 1, Fictiedorp, Noordzee", **address):
    return {"place_id": 1, "licence": LICENCE, "osm_type": "node", "osm_id": 1, "lat": lat, "lon": lon, "category": "place",
            "type": "house", "importance": 0.1, "display_name": name, "boundingbox": ["51.4", "51.6", "2.4", "2.6"],
            "address": address or {"road": "Kade", "village": "Fictiedorp", "county": "Noordzee", "country": "Nergensland"}}


def answer(*places):
    return json.dumps(list(places)).encode()


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class Text(unittest.TestCase):
    def test_which_address_of_a_service_is_taken(self):
        for text, want, shown in (
                ("https://geocoder.example.net", ("geocoder.example.net", 443, ""), "geocoder.example.net"),
                ("https://geocoder.example.net/", ("geocoder.example.net", 443, ""), "geocoder.example.net"),
                ("https://geocoder.example.net:8443/nominatim/", ("geocoder.example.net", 8443, "/nominatim"), "geocoder.example.net:8443"),
                ("https://nas.local/a/b-c_d.e~f", ("nas.local", 443, "/a/b-c_d.e~f"), "nas.local"),
                ("https://192.168.1.60:444", ("192.168.1.60", 444, ""), "192.168.1.60:444"),
                ("https://not-openstreetmap.org", ("not-openstreetmap.org", 443, ""), "not-openstreetmap.org")):
            got = lookup.provider(text)
            self.assertEqual((got.host, got.port, got.path), want, text)
            self.assertEqual(lookup.shown(got), shown)
        for bad in ("", "geocoder.example.net", "http://geocoder.example.net", "ftp://geocoder.example.net", "//geocoder.example.net",
                    "HTTPS://geocoder.example.net", "https://Geocoder.example.net", "https://", "https:///x", "https://.example.net", "https://a..b",
                    "https://-a.example", "https://user@geocoder.example.net", "https://user:pw@geocoder.example.net", "https://geocoder.example.net?x=1",
                    "https://geocoder.example.net/search?q=", "https://geocoder.example.net/#x", "https://geocoder.example.net:0", "https://geocoder.example.net:65536",
                    "https://geocoder.example.net:", "https://geocoder.example.net:x", "https://geocoder.example.net/a b", "https://geocoder.example.net/../x",
                    "https://geocoder.example.net/./x", "https://geocoder.example.net//x", "https://geocoder.example.net/%2e%2e/x", "https://geocoder.example.net\r\nX: y",
                    "https://geocoder.example.net\n", " https://geocoder.example.net", "https://[::1]/", "https://" + "a" * 64 + ".example", "https://" + "a." * 130 + "example",
                    "https://geocoder.example.net/" + "a" * 300, "https://geöcoder.example.net", "https://geocoder.example.net\\@other.example",
                    None, 5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lookup.provider(bad)

    def test_the_public_service_of_openstreetmap_is_not_taken_by_its_address(self):
        # its usage policy: not for personal addresses, nor for what a program puts in by itself. As anybody's own service it would be asked too often, and anything
        for host in ("nominatim.openstreetmap.org", "openstreetmap.org", "www.openstreetmap.org", "nominatim.osm.org", "osm.org", "nominatim.osmfoundation.org",
                     "nominatim.openstreetmap.org."):
            with self.assertRaises(ValueError, msg=host) as e:
                lookup.provider("https://%s/" % host)
            if not host.endswith("."):
                self.assertIn("your own", str(e.exception))
                self.assertIn(WORD, str(e.exception), "how one private unit can ask it is not said")

    def test_it_is_taken_by_a_word_of_its_own(self):
        got = lookup.provider(WORD)
        self.assertEqual((got.host, got.port, got.path, got.public), (OSM_HOST, 443, "", True))
        self.assertEqual(lookup.shown(got), OSM_HOST)
        for bad in ("openstreetmap", "public", "OpenStreetMap-public", WORD + "/", " " + WORD, WORD + "\n", WORD + " https://geocoder.example.net", OSM_HOST):
            with self.assertRaises(ValueError, msg=repr(bad)):
                lookup.provider(bad)
        for own in ("https://geocoder.example.net", "https://" + WORD, "https://%s.example/%s" % (WORD, WORD)):
            self.assertFalse(lookup.provider(own).public, own)
        # it is in the code in one place, and nothing but that word leads there
        with open(lookup.__file__, encoding="utf-8") as f:
            code = f.read()
        self.assertNotIn("https://nominatim", code)
        self.assertEqual([code.count('"%s"' % x) for x in (OSM_HOST, WORD)], [1, 1])

    def test_what_may_go_to_the_public_service(self):
        # towns and places that everybody knows: no house number, postcode, telephone number, callsign, position or e-mail address leaves the unit
        for text in ("Fictiedorp", "Fictiedorp, Nergensland", "  Sint-Één   aan Zee ", "vuurtoren van Fictiedorp", "\u4e09\u91cd"):
            self.assertEqual(lookup.place_query(text), lookup.query(text))
        for text in ("Kade 1, Fictiedorp", "9999 Fictiedorp", "Kade 1A", "Kade\u00a01", "ON0TST", "51.5, 2.5", "+00 000", "somebody@example.org", "Kade \u0661", "Kade \u00b2"):
            with self.assertRaises(lookup.Failed, msg=text) as e:
                lookup.place_query(text)
            self.assertEqual(e.exception.code, 400)
            self.assertIn("by hand", str(e.exception), "what can be done instead is not said")
            self.assertNotIn(text, str(e.exception))
        for bad in ("", "   ", "x" * 201, "\x00", None, 5):
            with self.assertRaises(lookup.Failed, msg=repr(bad)):
                lookup.place_query(bad)

    def test_where_the_public_service_can_be(self):
        # it is on the Internet. A name server that leads its name to this network or to the unit itself is not followed there; the owner's own service can be anywhere
        out, inside = ("8.8.8.8", "2a02:1810::5"), ("192.168.1.60", "10.1.2.3", "172.16.0.1", "127.0.0.1", "0.0.0.0", "169.254.3.4", "100.101.102.103", "::1", "fe80::1", "fd00:1::5", "::")
        self.addCleanup(setattr, socket, "getaddrinfo", socket.getaddrinfo)

        def led(where, *addresses):
            socket.getaddrinfo = lambda host, port, type=0: [                     # pylint: disable=redefined-builtin
                (socket.AF_INET6 if ":" in a else socket.AF_INET, type, 6, "", (a, port, 0, 0) if ":" in a else (a, port)) for a in addresses]
            return [x[4][0] for x in lookup._addresses(lookup.provider(where))]   # pylint: disable=protected-access

        for address in out:
            self.assertEqual(led(WORD, address), [address])
        for address in inside:
            self.assertEqual(led(WORD, address), [], address)
            self.assertEqual(led("https://geocoder.example.net", address), [address])
        self.assertEqual(led(WORD, *(inside + out)), list(out))
        self.assertEqual(len(led("https://geocoder.example.net", *inside)), 4)
        self.assertEqual(len(led(WORD, *(out * 4))), 4)
        led(WORD, "127.0.0.1", "192.168.1.60")
        with self.assertRaises(lookup.Failed) as e:
            lookup.ask(lookup.provider(WORD), "Fictiedorp", 3.0)
        self.assertIn("not be reached", str(e.exception))

    def test_the_locator_of_a_position(self):
        # squares that are written down elsewhere (the usual examples for such a routine), and the edges
        for lat, lon, want in ((48.14666, 11.60833, "JN58TD"), (-34.91, -56.21166, "GF15VC"), (38.92, -77.065, "FM18LW"), (-41.28333, 174.745, "RE78IR"),
                               (51.5, 2.5, "JO11GM"), (0, 0, "JJ00AA"), (-90, -180, "AA00AA"), (90, 180, "RR99XX"), (90, 0, "JR09AX"), (0, 180, "RJ90XA"),
                               (-0.000001, -0.000001, "II99XX"), (51.999999, 3.999999, "JO11XX"), (52, 4, "JO22AA")):
            self.assertEqual(lookup.locator(lat, lon), want, (lat, lon))

    def test_what_is_made_of_an_answer(self):
        got, credit = lookup.matches(answer(place()))
        self.assertEqual(got, [{"name": "Kade 1, Fictiedorp, Noordzee", "place": "Fictiedorp", "latitude": "51.5", "longitude": "2.5", "locator": "JO11GM"}])
        self.assertEqual(credit, LICENCE, "whose data it is has to be said where it is shown")
        self.assertEqual(lookup.matches(b"[]"), ([], ""), "nothing found is an answer")
        # numbers as numbers, as text, with more digits than anybody needs
        for lat, lon, want in ((51.5, 2.5, ("51.5", "2.5")), ("-33.123456789", "018.5", ("-33.123457", "18.5")), ("-0.0000001", "0", ("0", "0")),
                               ("90", "-180", ("90", "-180")), ("+1.10", " 2 ", ("1.1", "2")), (51, 2, ("51", "2"))):
            got = lookup.matches(answer(place(lat, lon)))[0]
            self.assertEqual([(m["latitude"], m["longitude"]) for m in got], [want], (lat, lon))
        # the locality: the town it is in, however the service calls that; a house or a street is not one
        for address, want in (({"city": "A", "town": "B"}, "A"), ({"town": "B", "county": "C"}, "B"), ({"village": "V", "municipality": "M"}, "V"), ({"hamlet": "H"}, "H"),
                              ({"municipality": "M", "state": "S"}, "M"), ({"county": "C"}, "C"), ({"road": "Kade", "house_number": "1", "country": "Nergensland"}, ""),
                              ({"city": 5, "town": ["x"], "village": " ", "hamlet": "H"}, "H")):
            self.assertEqual(lookup.matches(answer(place(**address)))[0][0]["place"], want, address)
        got = lookup.matches(answer(dict(place(), address="none of this kind")))[0]
        self.assertEqual((got[0]["place"], got[0]["name"]), ("", "Kade 1, Fictiedorp, Noordzee"))
        # five at most, the same place once
        many = [place(lat="%d.5" % n, name="Kade %d" % n) for n in range(9)]
        self.assertEqual([m["name"] for m in lookup.matches(answer(*many))[0]], ["Kade %d" % n for n in range(5)])
        self.assertEqual(len(lookup.matches(answer(place(), place(), place(lat="1")))[0]), 2)

    def test_what_is_not_an_answer(self):
        good = place()
        for data in (b"", b"<html>a page</html>", b"null", b"{}", b'{"error":"x"}', b'"x"', b"5", b"[", b"\xff\xfe[]", b"[" * 100000, b'{"a":' * 50000, b"[1" + b"1" * 5000 + b"]"):
            with self.assertRaises(lookup.Failed, msg=data[:30]):
                lookup.matches(data)
        # entries that say nothing that can be used: passed over, and when there is no other that is no answer
        bad = [None, 5, "x", [], {}, dict(good, lat=None), dict(good, lat="north"), dict(good, lat="91"), dict(good, lon="180.1"), dict(good, lon=True), dict(good, lat=[51.5]),
               dict(good, lat="5e1"), dict(good, lat="NaN"), dict(good, lat="1" * 500), dict(good, lon=""), dict(good, display_name=None), dict(good, display_name=" \n "),
               dict(good, display_name=5), {"lat": "1", "lon": "1"}]
        self.assertEqual(lookup.matches(answer(*(bad + [good])))[0], lookup.matches(answer(good))[0])
        for entry in bad:
            with self.assertRaises(lookup.Failed, msg=repr(entry)[:60]):
                lookup.matches(answer(entry))
        for raw in ("NaN", "Infinity", "-Infinity", "1e999", "9" * 400):
            with self.assertRaises(lookup.Failed, msg=raw[:9]):
                lookup.matches(b'[{"lat":%s,"lon":2.5,"display_name":"x"}]' % raw.encode())
        self.assertTrue(math.isfinite(float(lookup.matches(answer(good))[0][0]["latitude"])))

    def test_whatever_a_service_says_fits_the_boxes_it_is_for(self):
        # the four values a person can put in the boxes are taken by links.py, which keeps the configuration
        names = ["Fictiedorp", "# a comment", "; another", "a #b ;c", "'s-Nergensdorp", "Sint-Één-aan-Zee", "\u65e5\u672c" * 40, "x" * 500, "a\nb = c", "tab\tbed",
                 "nul\x00", "\ud800half", "\u202eright to left", "  many   spaces ", "e\u0301" * 60, "a, b", "\"quoted\"", "</script><b>x</b>", "\U0001f4e1 mast", "\u00a0odd\u2003space"]
        for name in names:
            for lat, lon in (("51.5", "2.5"), ("-90", "-180"), ("0.0000004", "179.9999999")):
                m = lookup.matches(answer(place(lat, lon, name=name + " x", village=name)))[0][0]
                sets = [{"section": "node", "key": k, "value": v} for k, v in (("location", m["place"]), ("latitude", m["latitude"]),
                                                                               ("longitude", m["longitude"]), ("locator", m["locator"])) if v]
                self.assertGreaterEqual(len(sets), 3)
                new, _ = links.change("[node]\ncallsign = ON0TST\n", sets)
                node = links.view(new)["node"]
                self.assertEqual((node["location"], node["latitude"], node["longitude"], node["locator"]), (m["place"], m["latitude"], m["longitude"], m["locator"]), name)
                self.assertLessEqual(len(m["name"]), 200)
                self.assertTrue(m["name"].isprintable(), name)
        self.assertEqual(lookup.matches(answer(place(village="# a comment")))[0][0]["place"], "a comment")
        self.assertEqual(lookup.matches(answer(place(village="a\nb = c")))[0][0]["place"], "a b = c")

    def test_what_is_typed(self):
        # pasted out of something else it may have characters that cannot be seen; it is looked up as it is read
        for text, want in (("Kade 1, Fictiedorp", "Kade 1, Fictiedorp"), ("  Kade 1 \u00a0 Fictiedorp ", "Kade 1 Fictiedorp"), ("Sint-Één", "Sint-Één"), ("x" * 200, "x" * 200),
                           ("\u202aKade\u200b 1\u202c\tFictiedorp", "Kade 1 Fictiedorp"), ("a\r\nHost: x", "a Host: x"), ("a\x00b", "a b")):
            self.assertEqual(lookup.query(text), want)
        for bad in ("", "   ", "x" * 201, "\r\n", "\x00", "\ud800", "\u202e", None, 5, ["x"]):
            with self.assertRaises(lookup.Failed, msg=repr(bad)):
                lookup.query(bad)

    def test_the_setting(self):
        def load(text):
            b = Bench(self, conf=text)
            log = []
            return config.load(b.env, log.append)["geocoder_url"], log

        self.assertEqual(load(""), ("", []), "a service of its own accord")
        self.assertEqual(load("geocoder_url =\n"), ("", []))
        self.assertEqual(load("geocoder_url = https://geocoder.example.net:8443/nominatim   # mine\n"), ("https://geocoder.example.net:8443/nominatim", []))
        for bad in ("http://geocoder.example.net", "geocoder.example.net", "https://nominatim.openstreetmap.org", "https://me:made-up-secret-1@geocoder.example.net/",
                    "https://geocoder.example.net/?key=made-up-secret-1"):
            got, log = load("geocoder_url = %s\n" % bad)
            self.assertEqual((got, len(log)), ("", 1), bad)
            self.assertIn("geocoder_url", log[0])
            self.assertNotIn("made-up-secret-1", log[0], "what does not belong in an address is in the log")

        # OpenStreetMap's public service: by its word, and by nothing that is left over. A service of the owner's own stays, whatever comes after it;
        # and when a later line names another one, or none, or has a mistake in it, the public one is not asked in its place
        own, mine = "https://geocoder.example.net", "geocoder_url = https://geocoder.example.net\n"
        public = "geocoder_url = %s\n" % WORD
        self.assertEqual(load(public), (WORD, []))
        for text, want, logged in ((mine + public, own, 1), (public + mine, own, 0), (public + "geocoder_url =\n", "", 0), ("geocoder_url =\n" + public, WORD, 0),
                                   (public + "geocoder_url = http://geocoder.example.net\n", "", 1), (public + "geocoder_url = off\n", "off", 0), (public + public, WORD, 0),
                                   ("# " + public, "", 0), ("geocoder_url = OpenStreetMap-Public\n", "", 1), (mine + mine, own, 0)):
            got, log = load(text)
            self.assertEqual((got, len(log)), (want, logged), text)
        self.assertIn("line 2", load(mine + public)[1][0])

    def test_no_image_has_it_on(self):
        # what the image installs is all comments, so there is no lookup; that it stays so is looked at in every image (checks/payload.py, test_payload.py)
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "etc", "setup.conf"), encoding="utf-8") as f:
            text = f.read()
        self.assertFalse([line for line in text.splitlines() if line.strip() and not line.startswith("#")])
        self.assertIn("# geocoder_url = %s" % WORD, text, "how one private unit can choose it is not said there")
        log = []
        self.assertEqual(config.load(Bench(self, conf=text).env, log.append)["geocoder_url"], "")
        self.assertEqual(log, [])


@unittest.skipIf(sandbox(), "in a file of tests that open sockets, and this is " + sandbox())
class Often(unittest.TestCase):
    """OpenStreetMap's public service and its usage policy: at most one request a second, all of an application together; nothing in bulk; not the same
    question again. Here the time is the test's own, and the service is a list of what it was asked."""

    def setUp(self):
        self.now, self.asked, self.how = 1000.0, [], lambda text: answer(place(name=text))
        self.desk, self.public = lookup.Desk(lambda: self.now), lookup.provider(WORD)
        self.addCleanup(setattr, lookup, "_fetch", lookup._fetch)                 # pylint: disable=protected-access
        self.addCleanup(setattr, lookup, "TIME", lookup.TIME)
        lookup._fetch = self.fetch                                                # pylint: disable=protected-access

    def fetch(self, where, text, _end):
        self.asked.append((self.now, where.host, text))
        return self.how(text)

    def look(self, text, where=None):
        """The name of the place that was found, "" for none, or the status the page answers with."""
        try:
            places, _credit = self.desk.ask(where or self.public, text)
        except lookup.Failed as e:
            return e.code
        return places[0]["name"] if places else ""

    def later(self, text, seconds):
        self.now += seconds
        return self.look(text)

    def test_a_pause_after_every_one(self):
        self.assertGreaterEqual(lookup.OSM_PAUSE, 1.0, "more than one request a second")
        self.assertEqual((self.look("dorp a"), self.look("dorp b")), ("dorp a", 429))
        self.assertEqual((self.later("dorp b", lookup.OSM_PAUSE - 0.1), self.later("dorp b", 0.2)), (429, "dorp b"))
        self.assertEqual([x[2] for x in self.asked], ["dorp a", "dorp b"])

    def test_the_pause_begins_when_the_last_one_has_ended(self):
        # counted from its beginning, one that a slow name server held up and the next one could reach the service together
        def slow(text):
            self.now += 6.0
            return answer(place(name=text))

        self.how = slow
        self.assertEqual((self.look("dorp a"), self.look("dorp b")), ("dorp a", 429))
        self.assertEqual((self.later("dorp b", lookup.OSM_PAUSE - 0.1), self.later("dorp b", 0.2)), (429, "dorp b"))

    def test_one_at_a_time(self):
        gate, inside = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        self.how = lambda text: (inside.set(), gate.wait(10), answer(place(name=text)))[2]
        got = []
        first = threading.Thread(target=lambda: got.append(self.look("dorp a")), daemon=True)
        first.start()
        self.assertTrue(inside.wait(5))
        self.assertEqual([self.later("dorp %s" % x, 60) for x in "bcd"], [429] * 3, "a second one while the first is under way")
        gate.set()
        first.join(10)
        self.assertEqual((got, self.look("dorp b"), self.later("dorp b", lookup.OSM_PAUSE + 0.1)), (["dorp a"], 429, "dorp b"))
        self.assertEqual(len(self.asked), 2)

    def test_one_that_nobody_waits_for_any_more_is_still_under_way(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.how = lambda text: (gate.wait(10), answer(place(name=text)))[1]
        lookup.TIME = 0.2
        self.assertEqual(self.look("dorp a"), 504)
        self.assertEqual(self.later("dorp b", 60), 429)
        gate.set()
        self.assertTrue(test_dash.wait(lambda: not lookups()))
        self.assertEqual((self.look("dorp b"), self.later("dorp b", lookup.OSM_PAUSE + 0.1)), (429, "dorp b"))

    def test_nothing_in_bulk(self):
        step = lookup.OSM_PAUSE + 0.1
        many = ["dorp " + a + b for a in "abcdefgh" for b in "abcdefgh"]
        got = [self.later(text, step) for text in many[:lookup.OSM_BURST + 2]]
        self.assertEqual(got, many[:lookup.OSM_BURST] + [429] * 2)
        self.assertEqual([self.later(text, lookup.OSM_EVERY if not n else step) for n, text in enumerate(many[20:22])], [many[20], 429])
        self.now += 7 * 86400
        self.assertEqual([self.later(text, step) for text in many[30:30 + lookup.OSM_BURST + 1]][-2:], [many[30 + lookup.OSM_BURST - 1], 429], "a quiet week is saved up")
        self.assertLessEqual(lookup.OSM_BURST + 3600 / lookup.OSM_EVERY, 100, "in an hour")

    def test_the_same_question_does_not_go_there_again(self):
        self.assertEqual([self.look(x) for x in ("Fictiedorp", "Fictiedorp", "  FICTIEDORP\u00a0", "fictiedorp")], ["Fictiedorp"] * 4)
        self.assertEqual(self.later("Fictiedorp", lookup.OSM_KEEP - 1), "Fictiedorp")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual((self.later("Fictiedorp", 2), len(self.asked)), ("Fictiedorp", 2), "an answer of yesterday")
        self.how = lambda text: b"[]"                                             # that there is none is an answer too
        self.assertEqual((self.later("dorp a", 60), self.look("dorp a"), len(self.asked)), ("", "", 3))
        self.how = lambda text: b"<html>"                                         # ... and what is none is not kept
        self.assertEqual((self.later("dorp b", 60), self.later("dorp b", 60), len(self.asked)), (502, 502, 5))

    def test_what_is_kept_has_an_end(self):
        many = ["dorp " + a + b for a in "abcdefgh" for b in "abcdefgh"][:lookup.OSM_KEPT + 3]
        for text in many[:lookup.OSM_KEPT]:
            self.assertEqual(self.later(text, lookup.OSM_EVERY), text)
        self.assertEqual(self.look(many[0]), many[0])                             # wanted again: not the next one to go
        for text in many[lookup.OSM_KEPT:]:
            self.assertEqual(self.later(text, lookup.OSM_EVERY), text)
        asked = len(self.asked)
        self.assertEqual(([self.look(x) for x in (many[0], many[-1], many[4])], len(self.asked)), ([many[0], many[-1], many[4]], asked))
        self.assertEqual((self.later(many[1], lookup.OSM_EVERY), len(self.asked)), (many[1], asked + 1), "more is kept than was said")

    def test_when_it_has_had_enough_it_is_left_alone(self):
        self.assertEqual(self.look("dorp a"), "dorp a")

        def no(status):
            raise lookup.Failed("the address service answered with an error (%d)" % status, status=status)

        for status in (403, 429, 500, 503):
            self.how = lambda text, status=status: no(status)
            asked = len(self.asked)
            self.assertEqual(self.later("dorp b", 600), 502)
            self.how = lambda text: answer(place(name=text))
            self.assertEqual((self.later("dorp b", lookup.OSM_REST - 1), self.look("dorp c"), self.look("dorp a")), (429, 429, "dorp a"), status)
            self.assertEqual(len(self.asked), asked + 1, status)
        self.assertEqual(self.later("dorp b", 2), "dorp b")
        self.how = lambda text: no(404)                                           # nothing wrong with how often it was asked
        self.assertEqual((self.later("dorp d", 60), self.later("dorp d", 60)), (502, 502))

    def test_an_own_service_is_asked_as_before(self):
        # every time, and it knows nothing of the other one's limits, nor the other one of its
        own = lookup.provider("https://geocoder.example.net")
        self.assertEqual([self.look("Kade 1, Fictiedorp", own) for _ in range(lookup.BURST + 1)], ["Kade 1, Fictiedorp"] * lookup.BURST + [429])
        self.assertEqual([x[1] for x in self.asked], ["geocoder.example.net"] * lookup.BURST)
        self.assertEqual(self.look("dorp a"), "dorp a")
        self.now += 60
        self.assertEqual([self.look("dorp a", own), self.look("dorp a", own)], ["dorp a"] * 2)
        self.assertEqual([x[1] for x in self.asked[-3:]], [OSM_HOST] + ["geocoder.example.net"] * 2, "what one answered was given for the other")

    def test_when_another_service_is_chosen_it_is_forgotten(self):
        self.assertEqual((self.look("dorp a"), self.look("dorp a"), len(self.asked)), ("dorp a", "dorp a", 1))
        self.desk.forget()
        self.assertEqual((self.look("dorp a"), self.later("dorp a", 60), len(self.asked)), (429, "dorp a", 2))
        # also of one that was under way then; and the limits stay
        gate, inside = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        self.how = lambda text: (inside.set(), gate.wait(10), answer(place(name=text)))[2]
        first = threading.Thread(target=self.later, args=("dorp b", 60), daemon=True)
        first.start()
        self.assertTrue(inside.wait(5))
        self.desk.forget()
        self.assertEqual(self.look("dorp c"), 429)
        gate.set()
        first.join(10)
        self.assertEqual(self.later("dorp b", 60), "dorp b")
        self.assertEqual(len(self.asked), 4, "what came after that was kept")


@contextlib.contextmanager
def environ(**kw):
    old = {k: os.environ.get(k) for k in kw}
    try:
        for k, v in kw.items():
            os.environ[k] = v
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def certificate(d, names):
    """A certificate for those names, made for this run. Returns (certificate file, key file)."""
    cert, key = d + "/cert.pem", d + "/key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "2", "-subj", "/CN=stand-in", "-addext", "subjectAltName=" + names], check=True, capture_output=True, stdin=subprocess.DEVNULL,
                   env={"PATH": "/usr/bin:/bin", "HOME": d, "RANDFILE": d + "/rnd"})
    return cert, key


class Service:
    """A stand-in for the owner's address service: HTTPS on 127.0.0.1. Writes down every byte that reaches it.
    how(service, connection, request) answers; what it does not close is closed behind it."""

    def __init__(self, cert=None, how=None, port=0):
        self.ctx = None
        if cert:
            self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.ctx.load_cert_chain(*cert)
        self.how = how or (lambda s, c, r: s.reply(c, answer(place())))
        self.seen, self.taken, self.sent, self.lock = [], 0, 0, threading.Lock()
        self.over = threading.Event()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.over.set()
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.taken += 1
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            c.settimeout(20)
            if self.ctx:
                c = self.ctx.wrap_socket(c, server_side=True)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = c.recv(4096)
                if not chunk:
                    return
                data += chunk
            with self.lock:
                self.seen.append(data)
            self.how(self, c, data)
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                c.close()

    def reply(self, c, body, status="200 OK", headers=()):
        self.give(c, ("HTTP/1.1 %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n%s\r\n" % (
            status, len(body), "".join("%s: %s\r\n" % h for h in headers))).encode() + body)

    def give(self, c, data):
        c.sendall(data)
        with self.lock:
            self.sent += len(data)

    def asked(self):
        """What was looked up here, in order."""
        with self.lock:
            return [urllib.parse.parse_qs(x.split(b" ")[1].decode().partition("?")[2]).get("q", [""])[0] for x in self.seen]


def lookups():
    """The threads of lookups that are still under way."""
    return [t for t in threading.enumerate() if t.name == "lookup"]


def leads_to(case, port):
    """The name of OpenStreetMap's public service leads to a stand-in on this container's loopback, for one test. Everything behind the name server is as it
    is on a unit: TLS, the certificate, the name that has to be in it, and what is sent. (Which addresses that name may have: Text.)"""
    real = lookup._addresses                                                      # pylint: disable=protected-access
    case.addCleanup(setattr, lookup, "_addresses", real)
    lookup._addresses = lambda where: (                                           # pylint: disable=protected-access
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] if (where.host, where.port) == (OSM_HOST, 443) else real(where))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Asked(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir(self)
        self.cert = certificate(self.d, "DNS:localhost,IP:127.0.0.1")
        env = environ(SSL_CERT_FILE=self.cert[0])
        env.__enter__()                                # pylint: disable=unnecessary-dunder-call
        self.addCleanup(env.__exit__, None, None, None)

    def service(self, how=None, cert=True):
        s = Service(self.cert if cert is True else cert, how)
        self.addCleanup(s.close)
        return s

    def at(self, s, path="", host="localhost"):
        return lookup.provider("https://%s:%d%s" % (host, s.port, path))

    def fails(self, where, text="Fictiedorp", seconds=3.0):
        start = time.monotonic()
        with self.assertRaises(lookup.Failed) as e:
            lookup.ask(where, text, seconds)
        self.assertLess(time.monotonic() - start, seconds + 1.0)
        return str(e.exception)

    def test_one_question_is_one_request_and_this_is_all_of_it(self):
        s = self.service()
        got, credit = lookup.ask(self.at(s, "/nominatim"), "Kade 1 & co #2, Fictiedorp + Één?", 5.0)
        self.assertEqual((got, credit), lookup.matches(answer(place())))
        head = s.seen[0].decode("ascii").split("\r\n")
        self.assertEqual(head[0], "GET /nominatim/search?q=Kade+1+%26+co+%232%2C+Fictiedorp+%2B+%C3%89%C3%A9n%3F&format=jsonv2&addressdetails=1&limit=5 HTTP/1.1")
        self.assertEqual(sorted(head[1:-2]), ["Accept-Encoding: identity", "Accept: application/json", "Connection: close", "Host: localhost:%d" % s.port,
                                              "User-Agent: smartspot-setup"])
        self.assertEqual((head[-2:], s.taken, len(s.seen)), (["", ""], 1, 1))
        self.assertEqual(s.asked(), ["Kade 1 & co #2, Fictiedorp + Één?"])
        # by an address too; and without a path of its own
        lookup.ask(self.at(s, host="127.0.0.1"), "x", 5.0)
        self.assertTrue(s.seen[1].startswith(b"GET /search?q=x&format=jsonv2"))

    def test_it_has_to_be_that_service(self):
        # a certificate nobody this unit trusts has signed, one for another name, no HTTPS at all
        other = certificate(tmpdir(self), "DNS:localhost,IP:127.0.0.1")
        s = self.service(cert=other)
        self.assertIn("certificate", self.fails(self.at(s)))
        self.assertEqual(s.seen, [], "the question went to somebody else")
        s = self.service()
        with environ(SSL_CERT_FILE=certificate(tmpdir(self), "DNS:geocoder.example.net")[0]):
            self.assertIn("certificate", self.fails(self.at(s)))
        named = certificate(tmpdir(self), "DNS:geocoder.example.net")
        s = self.service(cert=named)
        with environ(SSL_CERT_FILE=named[0]):
            self.assertIn("certificate", self.fails(self.at(s)))
        self.assertEqual(s.seen, [])
        plain = self.service(cert=None)
        self.fails(self.at(plain))
        self.assertFalse([x for x in plain.seen if b"Fictiedorp" in x], "the question went out in the clear")

    def test_no_other_place_is_asked(self):
        elsewhere = self.service()
        for status in ("301 Moved", "302 Found", "303 See Other", "307 Temporary Redirect", "308 Permanent Redirect"):
            s = self.service(lambda s, c, r, status=status: s.reply(c, answer(place()), status, (("Location", "https://localhost:%d/search?q=x" % elsewhere.port),)))
            self.assertIn(status[:3], self.fails(self.at(s)))
            self.assertEqual(len(s.seen), 1)
        self.assertEqual(elsewhere.taken, 0, "a redirect was followed")
        s = self.service()
        proxy = "http://127.0.0.1:%d" % elsewhere.port
        with environ(https_proxy=proxy, HTTPS_PROXY=proxy, all_proxy=proxy, ALL_PROXY=proxy, http_proxy=proxy):
            self.assertEqual(len(lookup.ask(self.at(s), "x", 5.0)[0]), 1)
        self.assertEqual(elsewhere.taken, 0, "a proxy of the environment was used")

    def test_a_service_that_says_no(self):
        for status in ("204 No Content", "400 Bad Request", "403 Forbidden", "404 Not Found", "429 Too Many Requests", "500 Internal Server Error", "503 Service Unavailable"):
            s = self.service(lambda s, c, r, status=status: s.reply(c, b"" if status[:3] == "204" else answer(place()), status))
            self.assertIn(status[:3], self.fails(self.at(s)))

    def test_a_service_that_answers_nonsense(self):
        for data in (b"<html>sign in to this network</html>", b'{"error":"x"}', b"", b"[" * 60000, b'[{"lat":"x"}]'):
            s = self.service(lambda s, c, r, data=data: s.reply(c, data))
            self.assertIn("not understood", self.fails(self.at(s)), data[:20])
        for raw in (b"", b"\r\n\r\n", b"SSH-2.0-x\r\n", b"HTTP/1.1 200 OK\r\n", b"HTTP/1.1 twohundred\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n[]",
                    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n", b"HTTP/1.1 200 OK\r\n" + b"X-a: b\r\n" * 5000 + b"\r\n[]",
                    b"HTTP/1.1 200 " + b"x" * 70000):
            s = self.service(lambda s, c, r, raw=raw: s.give(c, raw))
            self.fails(self.at(s))
        # a body in pieces is a body
        data = answer(place())
        s = self.service(lambda s, c, r: s.give(c, b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(data), data)))
        self.assertEqual(len(lookup.ask(self.at(s), "x", 5.0)[0]), 1)

    def test_an_answer_without_an_end(self):
        def flood(s, c, _r):
            s.give(c, b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n[")
            while not s.over.is_set():
                s.give(c, b" " * 16384)
        s = self.service(flood)
        self.assertIn("more than", self.fails(self.at(s), seconds=10.0))
        time.sleep(0.3)
        self.assertLess(s.sent, 8 * 1024 * 1024)
        s = self.service(lambda s, c, r: s.give(c, b"HTTP/1.1 200 OK\r\nContent-Length: 999999999\r\n\r\n["))
        self.fails(self.at(s))

    def test_a_service_that_is_slow(self):
        def drip(s, c, _r):
            for b in b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" + b" " * 100000:
                if s.over.wait(0.05):
                    return
                s.give(c, bytes((b,)))

        def again(s, c, _r):
            while not s.over.wait(0.02):
                s.give(c, b"HTTP/1.1 100 Continue\r\n\r\n")

        for how in (lambda s, c, r: s.over.wait(20), drip, again):
            s = self.service(how)
            start = time.monotonic()
            self.assertIn("in time", self.fails(self.at(s), seconds=1.0))
            self.assertGreater(time.monotonic() - start, 0.8)
            self.assertTrue(test_dash.wait(lambda: not lookups(), 3.0), "that lookup goes on although nobody waits for it")
        # one that takes the connection and says nothing at all, not even a handshake
        mute = socket.socket()
        self.addCleanup(mute.close)
        mute.bind(("127.0.0.1", 0))
        mute.listen(4)
        self.assertIn("in time", self.fails(lookup.provider("https://localhost:%d" % mute.getsockname()[1]), seconds=1.0))
        self.assertTrue(test_dash.wait(lambda: not lookups(), 3.0))

    def public(self, how=None, names="DNS:" + OSM_HOST):
        """A stand-in for OpenStreetMap's public service, under its name."""
        cert = certificate(tmpdir(self), names)
        s = Service(cert, how)
        self.addCleanup(s.close)
        leads_to(self, s.port)
        env = environ(SSL_CERT_FILE=cert[0])
        env.__enter__()                                # pylint: disable=unnecessary-dunder-call
        self.addCleanup(env.__exit__, None, None, None)
        return s

    def test_what_the_public_service_gets(self):
        s = self.public()
        got, credit = lookup.ask(lookup.provider(WORD), "Fictiedorp, Nergensland", 5.0)
        self.assertEqual((got, credit), lookup.matches(answer(place())))
        head = s.seen[0].decode("ascii").split("\r\n")
        self.assertEqual(head[0], "GET /search?q=Fictiedorp%2C+Nergensland&format=jsonv2&addressdetails=1&limit=5 HTTP/1.1")
        agent = [x for x in head if x.startswith("User-Agent: ")]
        self.assertEqual(sorted(head[1:-2]), sorted(["Accept-Encoding: identity", "Accept: application/json", "Connection: close", "Host: " + OSM_HOST] + agent))
        # its usage policy wants to know which application it is: ours by its name, what it is for, and nobody's name, address or callsign
        self.assertRegex(agent[0], r"^User-Agent: SmartSPOT-setup \([a-z ,;-]+\)$")
        self.assertEqual((head[-2:], s.taken, len(s.seen)), (["", ""], 1, 1))

    def test_the_public_service_has_to_be_itself(self):
        s = self.public(names="DNS:geocoder.example.net,DNS:localhost")
        self.assertIn("certificate", self.fails(lookup.provider(WORD)))
        self.assertEqual(s.seen, [], "the question went to somebody else")
        elsewhere = self.service()
        for status in ("301 Moved", "302 Found", "307 Temporary Redirect", "308 Permanent Redirect"):
            s = self.public(lambda s, c, r, status=status: s.reply(c, answer(place()), status, (("Location", "https://localhost:%d/search?q=x" % elsewhere.port),)))
            self.assertIn(status[:3], self.fails(lookup.provider(WORD)))
            self.assertEqual(len(s.seen), 1)
        proxy = "http://127.0.0.1:%d" % elsewhere.port
        s = self.public()
        with environ(https_proxy=proxy, HTTPS_PROXY=proxy, all_proxy=proxy, ALL_PROXY=proxy):
            self.assertEqual(len(lookup.ask(lookup.provider(WORD), "x", 5.0)[0]), 1)
        self.assertEqual((elsewhere.taken, len(s.seen)), (0, 1), "a redirect was followed, or a proxy of the environment used")

    def test_never_more_than_one_a_second_however_many_ask(self):
        # in real time, as it reaches the service: eight who press all the time, and a service that is quick, slow and wrong by turns
        when, under, most = [], [], []

        def how(s, c, _r):
            when.append(time.monotonic())
            under.append(1)
            most.append(len(under))
            time.sleep((0.0, 0.4, 0.0)[len(when) % 3])
            under.pop()
            s.reply(c, answer(place()) if len(when) % 3 else b"nothing that can be read")

        s = self.public(how)
        desk, stop, came = lookup.Desk(time.monotonic), time.monotonic() + 7.0, []

        def press(who):
            n = 0
            while time.monotonic() < stop:
                n += 1
                try:
                    came.append(len(desk.ask(lookup.provider(WORD), "dorp %s%s" % (who, "x" * (n % 60)))[0]))
                except lookup.Failed as e:
                    came.append(e.code)
                time.sleep(0.01)

        threads = [threading.Thread(target=press, args=(who,), daemon=True) for who in "abcdefgh"]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        gaps = [b - a for a, b in zip(when, when[1:])]
        self.assertGreaterEqual(len(when), 3, "nothing was asked")
        self.assertGreater(min(gaps), 1.0, gaps)
        self.assertEqual((max(most), s.taken), (1, len(when)))
        self.assertGreater(came.count(429), 100, "nobody was held back")

    def test_a_service_that_is_not_there(self):
        s = self.service()
        port = s.port
        s.close()
        self.assertIn("not be reached", self.fails(lookup.provider("https://localhost:%d" % port)))
        self.assertIn("not be reached", self.fails(lookup.provider("https://nowhere.invalid"), seconds=15.0))


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Pages(test_dash.Fixture):
    AT = "/dashboard/lookup"
    TEXT = "Kade 1, Fictiedorp"

    def setUp(self):
        super().setUp()
        self.cert = certificate(tmpdir(self), "DNS:localhost")
        env = environ(SSL_CERT_FILE=self.cert[0])
        env.__enter__()                                # pylint: disable=unnecessary-dunder-call
        self.addCleanup(env.__exit__, None, None, None)

    def card_unit(self, how=None, conf="geocoder_url = https://localhost:%d/\n", **kw):
        self.service = Service(self.cert, how)
        self.addCleanup(self.service.close)
        b = self.unit(conf=conf % self.service.port if "%d" in conf else conf, **kw)
        test_links.card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        return b

    def read(self):
        with open(self.b.env.node_conf, encoding="utf-8") as f:
            return f.read()

    def links(self, cookie):
        status, _, text = self.http("GET", "/dashboard/links", cookie=cookie)
        self.assertEqual(status, 200)
        return json.loads(text)

    def look(self, cookie, text=TEXT, token=None, form=None, **kw):
        if token is None:
            token = self.links(cookie)["token"]
        status, headers, got = self.http("POST", self.AT, dict({"token": token, "q": text}, **(form or {})), cookie=cookie, **kw)
        return status, headers, (json.loads(got) if got.startswith("{") else got)

    def test_a_lookup_by_who_is_signed_in(self):
        b = self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.links(cookie)["lookup"], "localhost:%d" % self.service.port, "the page cannot say where a question goes")
        self.assertEqual(self.service.taken, 0, "something was looked up by opening the page")
        calls, answers = len(b.world.calls), len(b.logs)
        status, headers, got = self.look(cookie)
        self.assertEqual(status, 200)
        self.assertEqual(got, {"ok": True, "results": [{"name": "Kade 1, Fictiedorp, Noordzee", "place": "Fictiedorp", "latitude": "51.5", "longitude": "2.5",
                                                        "locator": "JO11GM"}], "credit": LICENCE})
        self.assertEqual((headers["content-type"], headers["cache-control"]), ("application/json", "no-store"))
        self.assertEqual(self.service.asked(), [self.TEXT])
        seen = self.service.seen[0].decode()
        for word in (cookie.split("=")[1], "ON0TST", "Cookie", "Origin", "Referer", "smartspot.local", b.c.net.claim, "192.168."):
            self.assertNotIn(word, seen, "more than the question went out")
        # nothing is saved by looking, or kept, or written down
        self.assertEqual(self.read(), self.conf)
        self.assertEqual((b.world.calls[calls:], b.logs[answers:]), ([], []))
        for path, text in b.tree("").items():
            self.assertNotIn("Fictiedorp", text, path)
        for line in b.logs + self.unit.logs + b.answers:
            self.assertNotIn("Fictiedorp", line)
        self.assertEqual(self.backend.cmds, [])
        self.assertEqual(self.backend.passed_on(), [])
        # what was found can be saved, by a change like any other
        status, _, text = self.http("POST", "/dashboard/links", {"token": self.links(cookie)["token"], "op": "set", "data": json.dumps({"sets": [
            {"section": "node", "key": k, "value": got["results"][0][v]} for k, v in (("location", "place"), ("latitude", "latitude"), ("longitude", "longitude"), ("locator", "locator"))]})},
            cookie=cookie)
        self.assertEqual((status, json.loads(text)["saved"]), (200, 4))
        node = self.links(cookie)["config"]["node"]
        self.assertEqual((node["location"], node["latitude"], node["longitude"], node["locator"], node["sysop"]), ("Fictiedorp", "51.5", "2.5", "JO11GM", "ON0TST"))
        self.assertNotIn("Kade", self.read(), "the street is in the configuration")

    def test_nothing_is_asked_for_who_is_not_signed_in(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        self.assertEqual(self.look(None, token=token)[0], 403)
        self.assertEqual(self.look(None, token=self.token())[0], 403, "the sign-in form's token is not a session")
        self.assertEqual(self.look("smartspot_setup=" + "A" * 32, token=token)[0], 403)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.look(cookie, token=bad)[0], 403, "token %r" % bad[:6])
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.look(cookie, token=token, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.look(cookie, token=token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.look(cookie, token=token, host="evil.example")[0], 403)
        for path in (self.AT, self.AT + "?q=Fictiedorp&token=" + token):
            self.assertEqual(self.http("GET", path, cookie=cookie)[0], 404, "a question in an address")
            self.assertEqual(self.http("GET", path)[0], 404)
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.look(cookie, token=token)[0], 403, "signed out")
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        self.skew = portal.SESSION_IDLE + 5
        self.assertEqual(self.look(cookie, token=token)[0], 403, "a session that ran out")
        self.assertEqual(self.service.taken, 0)
        # and a guest does not even learn that there is such a service
        self.skew = 0.0
        for path in ("/dashboard/monitor", "/dashboard/", "/setup/", "/dashboard/links"):
            self.assertNotIn(str(self.service.port), self.http("GET", path)[2], path)

    def test_the_setup_network_has_no_lookup(self):
        s = Service(self.cert)
        self.addCleanup(s.close)
        b = self.start(cable=False, callsign="ON0TST-HS", conf="geocoder_url = https://localhost:%d/\n" % s.port)
        self.until(b.ap_up, 60, "the setup network")
        self.until(lambda: self.reachable("ap"), 5, "the pages on the setup network")
        token = self.token(address="ap")
        self.assertIsNone(self.unit.ap.shared.geocoder, "the pages on the setup network are told of the service")
        self.unit.ap.shared.geocoder = lookup.provider("https://localhost:%d/" % s.port)       # ... and if they were
        self.assertEqual(self.look(None, token=token, address="ap")[0], 404)
        self.assertEqual(self.http("GET", self.AT, address="ap")[0], 302)
        self.assertEqual(s.taken, 0)

    def none_there(self, conf):
        self.card_unit(conf=conf)
        cookie = self.sign_in()
        self.assertIsNone(self.links(cookie)["lookup"])
        status, _, got = self.look(cookie)
        self.assertEqual((status, got["ok"]), (404, False))
        self.assertIn("by hand", got["error"])
        self.assertEqual(self.service.taken, 0)

    def test_a_unit_without_such_a_service(self):
        self.none_there("")

    def test_a_unit_whose_owner_named_the_public_one(self):
        self.none_there("geocoder_url = https://nominatim.openstreetmap.org/\n")

    def test_a_unit_whose_owner_named_one_without_https(self):
        self.none_there("geocoder_url = http://localhost:8080/\n")

    def test_where_it_goes_is_the_units_setting_and_nothing_else(self):
        self.card_unit()
        other = Service(self.cert)
        self.addCleanup(other.close)
        cookie = self.sign_in()
        there = "https://localhost:%d/" % other.port
        for form in ({"url": there}, {"host": "localhost:%d" % other.port}, {"provider": there}, {"geocoder_url": there}, {"lookup": there}, {"format": "xml", "limit": "50"}):
            self.assertEqual(self.look(cookie, form=form)[0], 200)
            self.b.world.now += 10
        for text in (there, "x HTTP/1.1\tHost: evil.example", "&format=xml&url=" + there, "../../x", "x#frag"):
            self.assertIn(self.look(cookie, text)[0], (200, 400))
            self.b.world.now += 10
        self.assertEqual(other.taken, 0)
        self.assertEqual({x.split(b"?")[0] for x in self.service.seen}, {b"GET /search"})
        self.assertEqual({x.split(b" ")[1].split(b"&format=")[1] for x in self.service.seen}, {b"jsonv2&addressdetails=1&limit=5"})
        # what lan.conf says is checked again by who reads it
        path = self.b.env.run_dir + "/lan.conf"
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("geocoder=https://localhost:%d/\n" % self.service.port, text)
        for bad in ("http://localhost:%d/" % other.port, "https://nominatim.openstreetmap.org/", "https://a b/", ""):
            with open(path, "w", encoding="utf-8") as f:
                f.write("".join("geocoder=%s\n" % bad if x.startswith("geocoder=") else x + "\n" for x in text.splitlines()))
            self.unit.lan.sync()
            self.assertIsNone(self.unit.lan.shared.geocoder, bad)

    def test_what_is_typed_is_checked_before_it_is_sent(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        for text in ("", "   ", "x" * 201, "\r\n", "\x00"):
            status, _, got = self.look(cookie, text, token)
            self.assertEqual((status, got["ok"]), (400, False), repr(text))
            self.assertIsInstance(got["error"], str)
        status, _, text = self.http("POST", self.AT, {"token": token}, cookie=cookie)
        self.assertEqual(status, 400)
        self.assertEqual(self.http("POST", self.AT, cookie=cookie, raw=b"token=" + token.encode() + b"&q=\xff\xfe")[0], 400)
        self.assertEqual(self.http("POST", self.AT, {"token": token, "q": "x" * (portal.MAX_BODY + 1)}, cookie=cookie)[0], 413)
        self.assertEqual(self.service.taken, 0)
        self.assertEqual(self.look(cookie, "a\r\nX-Header: y", token)[0], 200)
        self.assertEqual(self.service.seen[0].split(b"\r\n")[0], b"GET /search?q=a+X-Header%3A+y&format=jsonv2&addressdetails=1&limit=5 HTTP/1.1")
        self.assertNotIn(b"\r\nX-Header", self.service.seen[0])

    def test_when_the_service_does_not_help(self):
        b = self.card_unit(lambda s, c, r: s.reply(c, b"[]"))
        cookie = self.sign_in()
        status, _, got = self.look(cookie)
        self.assertEqual((status, got), (200, {"ok": True, "results": [], "credit": ""}))
        for how, want in ((lambda s, c, r: s.reply(c, answer(place()), "503 Service Unavailable"), 502), (lambda s, c, r: s.reply(c, b"<html>"), 502),
                          (lambda s, c, r: s.give(c, b""), 502), (lambda s, c, r: s.over.wait(20), 504)):
            self.addCleanup(setattr, lookup, "TIME", lookup.TIME)
            lookup.TIME = 1.0
            self.service.how = how
            b.world.now += 10
            status, _, got = self.look(cookie)
            self.assertEqual((status, got["ok"], sorted(got)), (want, False, ["error", "ok"]))
            self.assertNotIn(self.TEXT, got["error"])
        self.assertTrue(test_dash.wait(lambda: not lookups(), 3.0))
        self.service.close()
        b.world.now += 10
        self.assertEqual(self.look(cookie)[0], 502)
        self.assertEqual(self.read(), self.conf)
        self.assertEqual(self.http("GET", "/dashboard/links", cookie=cookie)[0], 200, "the Links tab went with it")

    def test_not_more_than_a_person_asks(self):
        b = self.card_unit()
        cookie, second = self.sign_in(), self.sign_in()
        token = self.links(cookie)["token"]
        got = [self.look(cookie if n % 2 else second, "x%d" % n, None)[0] for n in range(lookup.BURST + 3)]
        self.assertEqual(got, [200] * lookup.BURST + [429] * 3, "the limit is the unit's, not one for every browser")
        self.assertEqual(self.service.taken, lookup.BURST)
        self.assertEqual(self.links(cookie)["token"], token, "still signed in")
        b.world.now += lookup.EVERY + 0.1
        self.assertEqual([self.look(cookie, "y%d" % n)[0] for n in range(2)], [200, 429])
        b.world.now += 3600
        cookie = self.sign_in()
        self.assertEqual([self.look(cookie, "z%d" % n)[0] for n in range(lookup.BURST + 1)], [200] * lookup.BURST + [429], "a quiet hour is not saved up")

    def test_two_at_a_time(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        b = self.card_unit(lambda s, c, r: (gate.wait(10), s.reply(c, answer(place())))[1])
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        got = []

        def one():
            import http.client                         # pylint: disable=import-outside-toplevel
            conn = http.client.HTTPConnection("127.0.0.1", self.unit.port(test_dash.ETH), timeout=20)
            body = urllib.parse.urlencode({"token": token, "q": "x"})
            conn.request("POST", self.AT, body, {"Host": "smartspot.local", "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
            got.append(conn.getresponse().status)
            conn.close()

        threads = [threading.Thread(target=one, daemon=True) for _ in range(2)]
        for t in threads:
            t.start()
        self.assertTrue(test_dash.wait(lambda: self.service.taken == 2))
        b.world.now += 60
        self.assertEqual(self.look(cookie, token=token)[0], 429, "a third while two wait")
        self.assertEqual(self.http("GET", "/dashboard/links", cookie=cookie)[0], 200, "the pages wait with them")
        gate.set()
        for t in threads:
            t.join(10)
        self.assertEqual(got, [200, 200])
        self.assertTrue(test_dash.wait(lambda: not lookups()))
        self.assertEqual(self.look(cookie, token=token)[0], 200)

    def test_behind_the_https_frontend(self):
        name = "unit.tail0000.ts.net"
        self.card_unit(conf="geocoder_url = https://localhost:%d/\nhttps_frontend_host = unit.tail0000.ts.net\nhttps_frontend_port = 18443\n")
        cookie = self.sign_in()
        self.unit.sync()
        front = self.unit.lan.front[1].server_address[1]
        self.unit.port = lambda address, real=self.unit.port: front if address == "front" else real(address)
        kw = {"host": name, "address": "front"}
        status, _, text = self.http("GET", "/dashboard/links", cookie=cookie, **kw)
        self.assertEqual(status, 200)
        token = json.loads(text)["token"]
        self.assertEqual(self.look(cookie, token=token, headers=(("Origin", "http://" + name),), **kw)[0], 403)
        self.assertEqual(self.service.taken, 0)
        status, _, got = self.look(cookie, token=token, headers=(("Origin", "https://" + name),), **kw)
        self.assertEqual(status, 200, got)
        self.assertEqual(self.service.asked(), [self.TEXT])

    def test_the_page_has_to_have_said_whom_it_asks(self):
        # a page that was opened before the owner chose another service still shows the old one's name. It says which; what it says is compared, and goes nowhere
        self.card_unit()
        cookie = self.sign_in()
        here = "localhost:%d" % self.service.port
        for to in ("nominatim.openstreetmap.org", "localhost", here + "/", "https://" + here, "evil.example"):
            status, _, got = self.look(cookie, form={"to": to})
            self.assertEqual((status, sorted(got), got["lookup"]), (409, ["error", "lookup", "ok"], here), to)
            self.assertNotIn("evil", got["error"])
        self.assertEqual(self.service.taken, 0)
        self.assertEqual(self.look(cookie, form={"to": here})[0], 200)
        self.b.world.now += 10
        self.assertEqual(self.look(cookie)[0], 200, "an own service, asked as before")

    def test_the_controller_never_asks_such_a_service(self):
        # it runs as root: the address passes through it as text, the questions do not
        base = os.path.dirname(lookup.__file__)
        for name in ("daemon.py", "netctl.py", "links.py", "config.py", "store.py"):
            with open(os.path.join(base, name), encoding="utf-8") as f:
                text = f.read()
            for word in ("lookup.ask", "lookup.Desk", "http.client", "urllib.request", "import ssl"):
                self.assertNotIn(word, text, name)
        b = self.card_unit()
        for op in ("lookup", "links-lookup", "geocode"):
            self.assertEqual(b.ask({"op": op, "q": self.TEXT}).get("ok"), False)
            self.assertEqual(b.ask({"op": op, "q": self.TEXT}, root=True).get("ok"), False)
        self.assertEqual(self.service.taken, 0)


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Public(test_dash.Fixture):
    """A unit whose owner chose OpenStreetMap's public service."""
    AT, TEXT, CONF = Pages.AT, "Fictiedorp, Nergensland", "geocoder_url = %s\n" % WORD
    read, links = Pages.read, Pages.links

    def setUp(self):
        super().setUp()
        self.cert = certificate(tmpdir(self), "DNS:%s,DNS:localhost" % OSM_HOST)
        env = environ(SSL_CERT_FILE=self.cert[0])
        env.__enter__()                                # pylint: disable=unnecessary-dunder-call
        self.addCleanup(env.__exit__, None, None, None)

    def stand_in(self, how=None):
        s = Service(self.cert, how)
        self.addCleanup(s.close)
        return s

    def card_unit(self, how=None, conf=CONF):
        self.service = self.stand_in(how)
        leads_to(self, self.service.port)
        b = self.unit(conf=conf)
        test_links.card(self, b)
        self.control("on", "127.0.0.1:%d" % self.backend.port)
        self.conf = self.read()
        return b

    def look(self, cookie, text=TEXT, token=None, to=OSM_HOST, **kw):
        form = {} if to is None else {"to": to}
        return Pages.look(self, cookie, text, token, dict(form, **kw.pop("form", {})), **kw)

    def choose(self, line):
        """Another service in setup.conf, or none: what the controller writes for the pages when it starts with that."""
        path = self.b.env.run_dir + "/lan.conf"
        with open(path, encoding="utf-8") as f:
            text = [x for x in f.read().splitlines() if not x.startswith("geocoder=")]
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(text + (["geocoder=" + line] if line else [])) + "\n")
        self.unit.lan.sync()

    def test_a_lookup_by_who_is_signed_in(self):
        b = self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.links(cookie)["lookup"], OSM_HOST, "the page cannot say where a question goes")
        self.assertEqual(self.service.taken, 0, "something was looked up by opening the page")
        calls, answers = len(b.world.calls), len(b.logs)
        status, headers, got = self.look(cookie)
        found = {"ok": True, "results": [{"name": "Kade 1, Fictiedorp, Noordzee", "place": "Fictiedorp", "latitude": "51.5", "longitude": "2.5", "locator": "JO11GM"}],
                 "credit": LICENCE}
        self.assertEqual((status, got), (200, found))
        self.assertEqual((headers["content-type"], headers["cache-control"]), ("application/json", "no-store"))
        self.assertEqual(self.service.asked(), [self.TEXT])
        seen = self.service.seen[0].decode()
        for word in (cookie.split("=")[1], "ON0TST", "Cookie", "Origin", "Referer", "smartspot.local", b.c.net.claim, "192.168.", "to="):
            self.assertNotIn(word, seen, "more than the question went out")
        # the same question again, by anybody here: out of memory
        second = self.sign_in()
        self.assertEqual([self.look(x, "  fictiedorp,   NERGENSLAND")[2] for x in (cookie, second)], [found] * 2)
        self.assertEqual(self.service.taken, 1)
        # and nowhere but there: not on the card, not in a log, not with the controller, not with the hotspot program
        self.assertEqual(self.read(), self.conf)
        self.assertEqual((b.world.calls[calls:], b.logs[answers:]), ([], []))
        for path, text in b.tree("").items():
            self.assertNotIn("Fictiedorp", text, path)
        for line in b.logs + self.unit.logs + b.answers:
            self.assertNotIn("Fictiedorp", line)
        self.assertEqual((self.backend.cmds, self.backend.passed_on()), ([], []))

    def test_nothing_is_asked_for_anybody_else(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        self.assertEqual(self.look(None, token=token)[0], 403)
        self.assertEqual(self.look(None, token=self.token())[0], 403, "the sign-in form's token is not a session")
        self.assertEqual(self.look("smartspot_setup=" + "A" * 32, token=token)[0], 403)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.look(cookie, token=bad)[0], 403, "token %r" % bad[:6])
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.look(cookie, token=token, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.look(cookie, token=token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.look(cookie, token=token, host="evil.example")[0], 403)
        for path in (self.AT, self.AT + "?q=Fictiedorp&to=%s&token=%s" % (OSM_HOST, token)):
            self.assertEqual((self.http("GET", path, cookie=cookie)[0], self.http("GET", path)[0]), (404, 404), "a question in an address")
        for path in ("/dashboard/monitor", "/dashboard/", "/setup/", "/dashboard/links"):
            self.assertNotIn(OSM_HOST, self.http("GET", path)[2], "a guest is told of the service: " + path)
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.look(cookie, token=token)[0], 403, "signed out")
        self.assertEqual(self.service.taken, 0)

    def test_what_does_not_go_there(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        for text in ("Kade 1, Fictiedorp", "9999 Fictiedorp", "51.5, 2.5", "ON0TST", "somebody@example.org", "", "x" * 201):
            status, _, got = self.look(cookie, text, token)
            self.assertEqual((status, got["ok"], sorted(got)), (400, False, ["error", "ok"]), text[:20])
        self.assertIn("by hand", self.look(cookie, "Kade 1, Fictiedorp", token)[2]["error"])
        # nor what a page asks that has not said that it goes there: one from before, one that shows another service's name
        for to in (None, "", "geocoder.example.net", "https://" + OSM_HOST, OSM_HOST + ":443"):
            status, _, got = self.look(cookie, token=token, to=to)
            self.assertEqual((status, got["ok"], got["lookup"]), (409, False, OSM_HOST), to)
        self.assertEqual(self.service.taken, 0)
        # what else a browser says goes nowhere
        other = self.stand_in()
        there = "https://localhost:%d/" % other.port
        self.assertEqual(self.look(cookie, token=token, form={"url": there, "host": there, "provider": there, "geocoder_url": there, "format": "xml", "limit": "50",
                                                               "email": "somebody@example.org", "cert_email": "somebody@example.org"})[0], 200)
        self.assertEqual((other.taken, [x.split(b"\r\n")[0] for x in self.service.seen]),
                         (0, [b"GET /search?q=Fictiedorp%2C+Nergensland&format=jsonv2&addressdetails=1&limit=5 HTTP/1.1"]))

    def test_one_for_all_of_the_unit(self):
        b = self.card_unit()
        first, second = self.sign_in(), self.sign_in()
        self.assertEqual([self.look(x, "dorp " + y)[0] for x, y in ((first, "a"), (second, "b"), (first, "c"))], [200, 429, 429])
        got = self.look(second, "dorp b")[2]
        self.assertEqual((sorted(got), got["ok"]), (["error", "ok"], False))
        b.world.now += lookup.OSM_PAUSE + 0.1
        self.assertEqual([self.look(x, "dorp " + y)[0] for x, y in ((second, "b"), (first, "c"))], [200, 429])
        self.assertEqual(self.service.asked(), ["dorp a", "dorp b"])

    def test_when_the_service_does_not_help(self):
        b = self.card_unit(lambda s, c, r: s.reply(c, b"[]"))
        cookie = self.sign_in()
        self.assertEqual(self.look(cookie, "dorp a")[::2], (200, {"ok": True, "results": [], "credit": ""}))
        self.addCleanup(setattr, lookup, "TIME", lookup.TIME)
        lookup.TIME = 1.0
        for n, (how, want) in enumerate(((lambda s, c, r: s.reply(c, b"<html>blocked</html>", "403 Forbidden"), 502), (lambda s, c, r: s.reply(c, b"", "429 Too Many Requests"), 502),
                                         (lambda s, c, r: s.reply(c, b"<html>"), 502), (lambda s, c, r: s.give(c, b""), 502), (lambda s, c, r: s.over.wait(20), 504))):
            self.service.how = how
            b.world.now += lookup.OSM_REST + 1
            status, _, got = self.look(cookie, "dorp b")
            self.assertEqual((status, got["ok"], sorted(got)), (want, False, ["error", "ok"]), n)
            self.assertNotIn("dorp b", got["error"])
            self.assertNotIn("html", got["error"])
        self.assertTrue(test_dash.wait(lambda: not lookups(), 3.0))
        self.assertEqual((self.service.taken, self.read()), (6, self.conf), "it was asked again by itself, or something was saved")
        self.assertEqual(self.http("GET", "/dashboard/links", cookie=cookie)[0], 200, "the Links tab went with it")

    def test_chosen_and_changed_without_an_update(self):
        # another line in setup.conf, and from then on only that one is asked: what the one before answered is not given for it, and nothing is asked in its place
        b = self.card_unit()
        own = self.stand_in(lambda s, c, r: s.reply(c, answer(place(lat="1.5"))))
        cookie = self.sign_in()
        at, here = "https://localhost:%d/" % own.port, "localhost:%d" % own.port
        self.assertEqual(self.look(cookie)[2]["results"][0]["latitude"], "51.5")
        self.choose(at)
        self.assertEqual(self.links(cookie)["lookup"], here)
        self.assertEqual(self.look(cookie)[0], 409, "asked by a page that still shows the other one's name")
        self.assertEqual(self.look(cookie, to=here)[2]["results"][0]["latitude"], "1.5")
        self.assertEqual(self.look(cookie, "Kade 1, Fictiedorp", to=here)[0], 200, "an own service is asked whatever the owner likes")
        self.assertEqual((self.service.taken, own.taken), (1, 2))
        own.close()                                    # away: that is said, and the public one is not asked for it
        b.world.now += 60
        self.assertEqual((self.look(cookie, to=here)[0], self.service.taken), (502, 1))
        # back to the public one: asked anew, since nothing of it was kept
        self.choose(WORD)
        self.assertEqual((self.look(cookie)[0], self.service.taken), (200, 2))
        for line in ("", "https://%s/" % OSM_HOST, "OpenStreetMap-Public", "http://localhost/"):
            self.choose(line)
            self.assertIsNone(self.links(cookie)["lookup"], line)
            b.world.now += 60
            status, _, got = self.look(cookie)
            self.assertEqual((status, self.service.taken), (404, 2), line)
            self.assertIn("by hand", got["error"])

    def test_behind_the_https_frontend(self):
        name = "unit.tail0000.ts.net"
        self.card_unit(conf=self.CONF + "https_frontend_host = unit.tail0000.ts.net\nhttps_frontend_port = 18443\n")
        cookie = self.sign_in()
        self.unit.sync()
        front = self.unit.lan.front[1].server_address[1]
        self.unit.port = lambda address, real=self.unit.port: front if address == "front" else real(address)
        kw = {"host": name, "address": "front"}
        token = json.loads(self.http("GET", "/dashboard/links", cookie=cookie, **kw)[2])["token"]
        self.assertEqual(self.look(cookie, token=token, headers=(("Origin", "http://" + name),), **kw)[0], 403)
        self.assertEqual(self.look(cookie, token=token, headers=(("Origin", "https://" + name),), **kw)[0], 200)
        self.assertEqual(self.look(cookie, "dorp a", token=token)[0], 429, "its own limits, beside those of the other address")
        self.assertEqual(self.service.asked(), [self.TEXT])


@unittest.skipIf(sandbox(), "opens sockets, and this is " + sandbox())
class Switch(test_dash.Fixture):
    """OpenStreetMap's public service (Nominatim) switched on on the Links tab, by who is signed in and only with a yes to
    what the page says about it; off again there. What setup.conf says comes first: a service of the owner's own, the word for
    the public one, or off. Nothing is asked of anybody by switching, by a restart or by opening the tab: only Look up asks."""
    AT, TEXT, ON = Pages.AT, Public.TEXT, {"on": True, "agree": True}
    read, links = Pages.read, Pages.links

    def setUp(self):
        super().setUp()
        self.cert = certificate(tmpdir(self), "DNS:%s,DNS:localhost" % OSM_HOST)
        env = environ(SSL_CERT_FILE=self.cert[0])
        env.__enter__()                                # pylint: disable=unnecessary-dunder-call
        self.addCleanup(env.__exit__, None, None, None)

    def card_unit(self, how=None, conf=""):
        return Public.card_unit(self, how, conf)

    def stand_in(self, how=None):
        return Public.stand_in(self, how)

    def look(self, cookie, text=TEXT, token=None, to=OSM_HOST, **kw):
        return Public.look(self, cookie, text, token, to, **kw)

    def switch(self, cookie, data, token=None, **kw):
        if token is None:
            token = self.links(cookie)["token"]
        status, _, text = self.http("POST", "/dashboard/links", {"token": token, "op": "lookup", "data": data if isinstance(data, str) else json.dumps(data)},
                                    cookie=cookie, **kw)
        got = json.loads(text) if text.startswith("{") else text
        if status == 200:                   # what a change of the links under way is, as with every change there (links-get)
            self.assertIn("apply", got)
            got.pop("apply")
        return status, got

    def where(self, cookie):
        got = self.links(cookie)
        return got["lookup"], got["lookup_by"]

    def test_off_until_switched_on_with_a_yes_and_nothing_asked_by_that(self):
        b = self.card_unit()
        cookie = self.sign_in()
        self.assertEqual(self.where(cookie), (None, ""))
        self.assertEqual(self.look(cookie)[0], 404, "asked while it is off")
        for bad in ({"on": True}, {"on": True, "agree": False}, {"on": True, "agree": "yes"}, {"on": True, "agree": 1}, {"on": "true", "agree": True},
                    {"on": 1, "agree": True}, {"on": None}, {"on": False, "agree": True}, {"agree": True}, {}, [True], "on", "{",
                    {"on": True, "agree": True, "url": "https://localhost/"}, {"on": True, "agree": True, "geocoder_url": "https://localhost/"}):
            status, got = self.switch(cookie, bad)
            self.assertEqual((status, got["ok"]), (400, False), bad)
        self.assertEqual(self.where(cookie), (None, ""))
        self.assertEqual(self.switch(cookie, self.ON), (200, {"ok": True, "changed": True, "lookup": OSM_HOST, "lookup_by": "page"}))
        self.assertEqual(self.service.taken, 0, "switching it on asked something")
        self.assertEqual(self.where(cookie), (OSM_HOST, "page"))
        self.assertTrue(any("OpenStreetMap's public service (Nominatim), switched on on the Links tab" in x for x in b.logs))
        self.assertEqual(self.switch(cookie, self.ON), (200, {"ok": True, "changed": False, "lookup": OSM_HOST, "lookup_by": "page"}))
        self.assertEqual((self.read(), self.service.taken), (self.conf, 0), "saved into the hotspot's configuration, or asked")
        # a press of Look up: then, and only then
        status, _, got = self.look(cookie)
        self.assertEqual((status, got["ok"], got["credit"]), (200, True, LICENCE))
        self.assertEqual(self.service.asked(), [self.TEXT])
        head = self.service.seen[0].decode().split("\r\n")
        self.assertEqual(head[0], "GET /search?q=Fictiedorp%2C+Nergensland&format=jsonv2&addressdetails=1&limit=5 HTTP/1.1")
        self.assertIn("User-Agent: " + lookup.OSM_AGENT, head)
        self.assertIn("Host: " + OSM_HOST, head)
        # a restart of the controller and of the pages: still on, and nothing is asked by that
        self._stop_controller()
        b.boot()
        self._controller()
        self.unit.close()
        self.unit = test_lan.Unit(b)
        cookie = self.sign_in()
        self.assertEqual((self.where(cookie), self.service.taken), ((OSM_HOST, "page"), 1))
        # off again: nothing is asked from then on, and what it answered is not given any more
        self.assertEqual(self.switch(cookie, {"on": False}), (200, {"ok": True, "changed": True, "lookup": None, "lookup_by": ""}))
        status, _, got = self.look(cookie)
        self.assertEqual((status, self.service.taken), (404, 1))
        self.assertIn("by hand", got["error"])
        self.assertEqual(self.switch(cookie, self.ON)[1]["lookup"], OSM_HOST)
        self.assertEqual((self.look(cookie)[0], self.service.taken), (200, 2), "asked anew: nothing of it was kept")

    def test_nobody_else_can_switch_it(self):
        self.card_unit()
        cookie = self.sign_in()
        token = self.links(cookie)["token"]
        for who, tok in ((None, token), (None, self.token()), ("smartspot_setup=" + "A" * 32, token)):
            self.assertEqual(self.switch(who, self.ON, token=tok)[0], 403)
        for bad in ("", "x" * 32, token[:-1], self.token()):
            self.assertEqual(self.switch(cookie, self.ON, token=bad)[0], 403)
        for origin in ("http://evil.example", "null", "https://smartspot.local", "http://smartspot.local:8080"):
            self.assertEqual(self.switch(cookie, self.ON, token=token, headers=(("Origin", origin),))[0], 403, origin)
        self.assertEqual(self.switch(cookie, self.ON, token=token, headers=(("Sec-Fetch-Site", "cross-site"),))[0], 403)
        self.assertEqual(self.switch(cookie, self.ON, token=token, host="evil.example")[0], 403)
        for path in ("/dashboard/links?op=lookup&data=%7B%22on%22%3Atrue%2C%22agree%22%3Atrue%7D&token=" + token, "/dashboard/lookup"):
            self.http("GET", path, cookie=cookie)
            self.http("GET", path)
        self.http("POST", "/logout", {"token": token}, cookie=cookie)
        self.assertEqual(self.switch(cookie, self.ON, token=token)[0], 403, "signed out")
        cookie = self.sign_in()
        self.assertEqual((self.where(cookie), self.service.taken), ((None, ""), 0))
        for path in ("/dashboard/monitor", "/dashboard/", "/setup/"):
            self.assertNotIn(OSM_HOST, self.http("GET", path)[2], "a guest is told of the service: " + path)

    def conf_first(self, conf, want, own=None):
        self.card_unit(conf=conf)
        cookie = self.sign_in()
        self.assertEqual(self.where(cookie), want)
        for req in (self.ON, {"on": False}):
            status, got = self.switch(cookie, req)
            self.assertEqual((status, got["ok"]), (400, False), req)
            self.assertIn("setup.conf", got["error"])
        self.assertEqual(self.where(cookie), want)
        self.assertEqual((self.service.taken, own.taken if own else 0), (0, 0))

    def test_an_own_service_in_setup_conf_comes_first(self):
        own = self.stand_in()
        self.conf_first("geocoder_url = https://localhost:%d/\n" % own.port, ("localhost:%d" % own.port, "conf"), own)

    def test_the_public_service_by_setup_conf_is_not_switched_off_here(self):
        self.conf_first("geocoder_url = %s\n" % WORD, (OSM_HOST, "conf"))

    def test_off_in_setup_conf_is_off(self):
        self.conf_first("geocoder_url = off\n", (None, "conf"))
        cookie = self.sign_in()
        self.assertEqual(self.look(cookie)[0], 404)
        self.assertEqual(self.service.taken, 0)

    def test_places_in_several_languages_with_and_without_a_country(self):
        names = {"Zürich, Schweiz": place("47.3769", "8.5417", "Zürich, Bezirk Zürich, Zürich, Schweiz/Suisse/Svizzera/Svizra", city="Zürich", country="Schweiz"),
                 "Liège": place("50.6326", "5.5797", "Liège, Wallonie, België / Belgique / Belgien", city="Liège", country="België / Belgique / Belgien"),
                 "Sint-Niklaas, België": place("51.1650", "4.1437", "Sint-Niklaas, Oost-Vlaanderen, Vlaanderen, België", city="Sint-Niklaas"),
                 "Kraków": place("50.0619", "19.9368", "Kraków, województwo małopolskie, Polska", city="Kraków"),
                 "Москва": place("55.7505", "37.6175", "Москва, Центральный федеральный округ, Россия", city="Москва"),
                 "東京都": place("35.6769", "139.7639", "東京都, 日本", city="東京都"),
                 "Αθήνα, Ελλάδα": place("37.9839", "23.7283", "Αθήνα, Δήμος Αθηναίων, Ελλάς", city="Αθήνα"),
                 "São Paulo, Brasil": place("-23.5506", "-46.6333", "São Paulo, Região Metropolitana de São Paulo, Brasil", city="São Paulo"),
                 "Reykjavík": place("64.1460", "-21.9422", "Reykjavík, Höfuðborgarsvæðið, Ísland", city="Reykjavík")}

        def how(s, c, r):
            q = urllib.parse.parse_qs(r.split(b" ")[1].decode().partition("?")[2])["q"][0]
            s.reply(c, answer(names[q]) if q in names else b"[]")
        b = self.card_unit(how)
        cookie = self.sign_in()
        self.switch(cookie, self.ON)
        for k, (text, p) in enumerate(names.items()):
            b.world.now += 61                           # the public service's own pace (Often): not what is looked at here
            status, _, got = self.look(cookie, text)
            self.assertEqual((status, got["ok"]), (200, True), text)
            self.assertEqual(len(got["results"]), 1, text)
            r = got["results"][0]
            self.assertEqual((r["name"], r["place"], float(r["latitude"]), float(r["longitude"])), (p["display_name"], p["address"]["city"], float(p["lat"]),
                                                                                                     float(p["lon"])), text)
            self.assertEqual(r["locator"], lookup.locator(float(p["lat"]), float(p["lon"])), text)
            self.assertEqual(self.service.asked()[k], text, "what was typed, as it was typed: no country is added")
        self.assertEqual(self.read(), self.conf)
        for line in b.logs + self.unit.logs + b.answers:
            for text in names:
                self.assertNotIn(text, line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
