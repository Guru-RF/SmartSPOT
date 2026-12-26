#!/usr/bin/python3 -I
"""Somebody who uses the hotspot from a phone or a computer (/app/, docs/API.md 7.2), with the real hotspot program, setup
service and pages under a real systemd: what they say goes to the link and never to the transmitter, which still sends what
the link says, they hear the channel, the radio comes first, and who has not given the setup code gets nothing but the files
of the page.

In real time and over the unit's network cable, as web/app/ does it, or a program that has only read docs/API.md. Everything
else is as in tests/apply: its unit.py (the unit), reflector.py (who it is connected to), fakehw.c (its board).
Only ever in the container that tests/remote/run starts.
"""
import array
import json
import math
import os
import struct
import sys
import threading
import time
import unittest
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "apply"))
import test_rig as base                                                # noqa: E402
import unit                                                            # noqa: E402
from reflector import SILENCE                                          # noqa: E402
from unit import BOARD, HOTSPOT, board, keyed, now_ms, pid, put, sh, wait   # noqa: E402

RF, NET = 1, 2                                                         # whose sound it is
TX_AUDIO, RX_AUDIO, ALIVE = 0x04, 0x84, 0x06

setUpModule = base.setUpModule


def channels(since):
    """What the radio was told of a channel (frequencies, width and tones) since then."""
    return [w for _, w in board(since) if w.startswith("sa818 AT+DMOSETGROUP")]


class App(unit.Page):
    """Somebody with the page /app/, or with another program: its own way in."""

    def try_code(self, code):
        return self.http("POST", "/app/signin", {"code": code})

    def sign_in(self):
        status, head, text = self.try_code(json.loads(unit.get(unit.STATE))["claim"])
        assert status == 200, (status, text)
        self.cookie, self.token = head["set-cookie"].split(";")[0], json.loads(text)["token"]
        return self

    def leave(self):
        """What the setup pages give for one session."""
        status, ans = self.set_radio("remote", {})
        assert (status, ans["ok"], len(ans["id"])) == (200, True, 32), (status, ans)
        return ans["id"]


class Far(App, unit.Through):
    """The same through the private HTTPS address, the one way in on which a browser gives a page its microphone."""


class Operator(unit.Dash):
    """A WebSocket with a session on it."""

    def __init__(self, page):
        super().__init__(page)
        self.number, self.last, self.sound, self.told, self.at = 0, 0, [], [], 0
        ans = self.ask("remote", on=True, ticket=page.leave())
        assert ans["ok"], ans
        self.offer = ans["result"]
        self.session = self.offer["session"]

    def frames(self, seconds):
        for m in super().frames(seconds):
            if isinstance(m, bytes):
                magic, op, radio, whose, number, session, n = struct.unpack("<BBBBHHH", m[:10])
                assert (magic, op, radio, number, session, n) == (0xA7, RX_AUDIO, 0, self.last + 1, self.session, len(m) - 10), m[:10].hex()
                self.last = number
                self.sound.append((whose, m[10:]))
                if number % 10 == 0:
                    self.say(cmd="heard", session=session, seq=number)
            elif m.get("type") == "ptt":
                self.told.append((m["granted"], m["owner"], m.get("why")))
                self.at = now_ms()
            yield m

    def look(self, seconds):
        for _ in self.frames(seconds):
            pass

    def until(self, *want, seconds=5):
        """Until that is the last it was told of the channel (granted, owner, why); when it came."""
        end = time.monotonic() + seconds
        while self.told[-1:] != [want]:
            assert time.monotonic() < end, "not %s, but %s" % (want, self.told)
            self.look(0.01)
        return self.at

    def heard(self):
        """What came since the last time: [(whose, packet)]."""
        self.sound, was = [], self.sound
        return was

    def key(self, on):
        return self.ask("ptt", on=on)

    def send(self, op, opus=None):
        self.number += 1
        m = struct.pack("<BBBBHH", 0xA7, op, 0, 0, self.number, self.session)
        if opus is not None:
            m += struct.pack("<H", len(opus)) + opus
        self.s.settimeout(5)
        self.s.sendall(b"\x82" + (bytes([0x80 | len(m)]) if len(m) < 126 else b"\xfe" + struct.pack(">H", len(m))) + b"\0\0\0\0" + m)

    def speak(self, packets, *others):
        """One every 20 ms; everybody goes on listening meanwhile."""
        at = time.monotonic()
        for p in packets:
            self.send(TX_AUDIO, p)
            at += 0.02
            for o in (self,) + others:
                o.look(0.001)
            time.sleep(max(0, at - time.monotonic()))


class Remote(base.Rig):
    def setUp(self):
        super().setUp()
        put(BOARD + "/ear", "", 0o666)
        self.page = self.signed_in(App)
        self.assertTrue(self.page, "the page has no way in")

    def operator(self, page=None):
        o = Operator(page or self.page)
        self.addCleanup(o.s.close)
        o.until(False, "none", None)
        return o

    def sent(self, since):
        """What the transmitter did since then: keyed, let go, and what it was given to send."""
        return [w for _, w in board(since) if w.startswith(("ptt", "heard"))]


class Talks(Remote):
    def words(self, *who):
        """Somebody transmits to the hotspot: two seconds of speech, which the voice gate asks for, and then a tone of 1000 Hz.
        Everybody hears that as the link gets it; and a second and a half of the tone is what an operator says here."""
        with wave.open(unit.SRC + "/tests/radio/speech/cmu_us_clb_arctic_a0003.wav", "rb") as f:
            self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (16000, 1, 2))
            pcm = array.array("h", (x // 4 for x in array.array("h", f.readframes(32000))))
        pcm.extend(int(4000 * math.sin(2 * math.pi * 1000 * i / 16000)) for i in range(16000 * 4))
        with open(BOARD + "/voice", "wb") as f:
            f.write(pcm.tobytes())
        self.addCleanup(lambda: os.path.exists(BOARD + "/voice") and os.remove(BOARD + "/voice"))
        t, link = now_ms(), self.reflector.heard
        unit.squelch(True)
        opened = time.monotonic()
        end = opened + 5
        while time.monotonic() < end:
            for o in who:
                o.look(0.01)
        self.assertEqual([o.key(True)["error"] for o in who], ["busy: rf"] * len(who))
        unit.squelch(False)
        all_of_it = int((time.monotonic() - opened) * 50)
        for o in who:
            o.until(False, "none", None)
            o.look(0.7)                             # the end of it is on its way still
        got = [o.heard() for o in who]
        self.assertEqual({whose for g in got for whose, _ in g}, {RF})
        self.assertTrue(all(g == got[0] for g in got), "they were given different ones")
        self.assertTrue(all_of_it - 20 <= len(got[0]) <= all_of_it + 25, "%d of %d" % (len(got[0]), all_of_it))
        self.assertEqual((self.reflector.heard - link, keyed(t)), (len(got[0]), []), "the link got others, or the transmitter was keyed")
        return [p for _, p in got[0]][-95:-20]

    def over(self, a, b, words):
        """One over of a's, with everything that comes of it: the link gets it, and nobody else."""
        for o in (a, b):
            o.look(0.1)
            o.heard()
        t, link = now_ms(), self.reflector.heard
        self.assertEqual((a.key(True)["result"], b.key(True)["error"]), ({"granted": True}, "busy: remote"))
        a.speak(words, b)
        self.assertEqual((a.told[-1], b.told[-1]), ((True, "remote", None), (False, "remote", None)))
        up = now_ms()
        self.assertEqual(a.key(False)["result"], {})
        free = max(o.until(False, "none", None) for o in (a, b)) - up
        for o in (a, b):
            o.look(0.5)
        self.assertEqual(self.reflector.heard - link, len(words), "what the link got")
        self.assertEqual((a.heard(), b.heard()), ([], []), "what an operator says is heard from here")
        self.assertEqual(self.sent(t), [], "the transmitter was keyed for it, or given it")
        self.assertEqual(channels(t), [], "an over from here is on the channel that the radio has")
        print("      %d packets to the link, nothing to the transmitter; the channel is free %d ms after the key-up" % (len(words), free), flush=True)
        self.assertLess(free, 300)


class Once(Talks):
    def test_an_over_from_a_phone_and_what_comes_back(self):
        a, b = self.operator(), self.operator(self.signed_in(App))
        self.assertEqual({k: v for k, v in a.offer.items() if k != "session"},
                         {"codec": "opus", "rate": 16000, "channels": 1, "frame_ms": 20, "max_bytes": 512, "ahead": 100})
        words = self.words(a, b)
        self.over(a, b, words)
        self.over(b, a, words)                      # and the answer
        # somebody on the network talks: that goes out on the transmitter, both hear it, and the key waits
        t = now_ms()
        talk = threading.Thread(target=self.reflector.talk, args=(91, 2), kwargs={"opus": words})
        talk.start()
        for o in (a, b):
            o.until(False, "net", None)
        self.assertEqual(a.key(True)["error"], "busy: net")
        for o in (a, b):
            o.until(False, "none", None)
            o.look(0.3)
            got = o.heard()
            self.assertEqual({whose for whose, _ in got}, {NET})
            self.assertTrue(90 <= len(got) <= 130, len(got))
        talk.join()
        self.assertTrue(wait(lambda: len(self.sent(t)) > 2, 5), self.sent(t))
        sent = self.sent(t)
        self.assertEqual([w.split()[0] for w in sent].count("heard"), 1, sent)
        self.assertEqual([w for w in sent if w.startswith("ptt")], ["ptt 1", "ptt 0"], sent)
        n, peak, low, mid, high = map(int, next(w for w in sent if w.startswith("heard")).split()[1:])
        print("      the link's %d ms went out on the transmitter" % (n // 16), flush=True)
        self.assertTrue(mid > 1000 and mid > 20 * max(low, high), "not the tone that was said: %s" % sent)
        self.assertTrue(29000 <= n <= 42000, "%d ms of it" % (n // 16))
        self.assertEqual(pid(), self.pid)


class Away(Talks):
    def test_through_the_private_https_address(self):
        was = unit.get(unit.SETTINGS)
        self.addCleanup(put, unit.SETTINGS, was)
        put(unit.SETTINGS, was + "\nhttps_frontend_host = %s\n" % unit.FRONT)
        sh("systemctl", "restart", "smartspot-setup.service")
        here = wait(lambda: self.signed_in(App), 60, 0.5)
        far = wait(lambda: self.signed_in(Far), 60, 0.5)
        self.assertTrue(here and far, "nobody can sign in")
        a, b = self.operator(far), self.operator(here)
        words = self.words(a, b)
        self.over(a, b, words)
        t = now_ms()                                # the channel, as the Radio tab sets it (the page never does), from there too
        status, ans = far.set_radio("channel", {"rx": "433.4500", "tx": "433.4500", "wide": False, "tone": far.radio()["radio"]["tx_tone"]})
        self.assertEqual((status, ans["ok"], ans["changed"]), (200, True, True), ans)
        told = channels(t)
        self.assertTrue(told and "433.4500,433.4500" in told[-1], told)
        self.assertEqual(pid(), self.pid, "a new start for another channel")


class First(Remote):
    def test_the_radio_takes_the_key_and_who_is_gone_has_let_go(self):
        a, b = self.operator(), self.operator(self.signed_in(App))
        t = now_ms()

        def talking(o):
            self.assertEqual(o.key(True)["result"], {"granted": True})
            o.speak([SILENCE] * 40, b)
            self.assertEqual((o.told[-1], b.told[-1]), ((True, "remote", None), (False, "remote", None)))
        # somebody is on the radio
        talking(a)
        unit.squelch(True)
        opened = now_ms()
        a.speak([SILENCE] * 25, b)                  # a page that has not been told yet
        self.assertEqual((a.told[-1], b.told[-1]), ((False, "rf", "rf"), (False, "rf", None)))
        self.assertLessEqual({whose for whose, _ in a.heard() + b.heard()}, {RF}, "what an operator said is heard from here")
        print("      it is the radio's %d ms after the squelch opened" % (a.at - opened), flush=True)
        self.assertLess(a.at - opened, 150)
        self.assertEqual(a.key(True)["error"], "busy: rf")
        unit.squelch(False)
        a.until(False, "none", None)
        # the Radio page waits, as for whatever transmits
        talking(a)
        channel = {"rx": "433.4500", "tx": "433.4500", "wide": False, "tone": self.page.radio()["radio"]["tx_tone"]}
        a.send(ALIVE)
        status, ans = self.page.set_radio("channel", channel)
        self.assertEqual((status, ans["ok"], "transmitting" in ans["error"]), (400, False, True), ans)
        # not a word any more, and the key still down
        last = now_ms()
        a.send(ALIVE)
        a.until(False, "none", "quiet")
        self.assertTrue(1900 < now_ms() - last < 2300, now_ms() - last)
        b.until(False, "none", None)
        # the phone is gone
        talking(a)
        a.s.close()
        gone = now_ms()
        free = b.until(False, "none", None) - gone
        print("      free %d ms after the connection" % free, flush=True)
        self.assertLess(free, 300)
        # signed out
        a = self.operator()
        talking(a)
        self.assertEqual(self.page.http("POST", "/logout", {"token": self.page.token})[0], 303)
        asked = now_ms()
        self.assertLess(b.until(False, "none", None) - asked, 2500)
        a.look(3)
        self.assertTrue(a.over, "signed out, and the connection is still there")
        self.assertEqual(self.page.set_radio("remote", {})[0], 403)
        self.assertEqual((self.sent(t), pid()), ([], self.pid), "the transmitter was keyed")


class Others(Remote):
    def test_the_program_ends_in_the_middle_of_it(self):
        a = self.operator()
        t = now_ms()
        self.assertEqual(a.key(True)["result"], {"granted": True})
        a.speak([SILENCE] * 40)
        sh("systemctl", "stop", HOTSPOT)
        self.assertEqual(self.sent(t), ["ptt 0", "ptt 0"])      # as it ends, and as it closes the board: it was not keyed before that
        self.assertEqual(unit.show("Result"), "success")
        a.look(1)
        self.assertTrue(a.over, "the program has ended, and the connection is still there")

    def test_who_has_not_given_the_code_gets_the_files_and_nothing_else(self):
        guest = App(self.house)
        names = sorted(os.listdir(unit.SRC + "/web/app"))
        self.assertTrue({"index.html", "manifest.webmanifest", "sw.js"} <= set(names), names)
        self.assertEqual({n: guest.http("GET", "/app/" + (n if n != "index.html" else ""))[0] for n in names}, dict.fromkeys(names, 200))
        self.assertEqual((guest.try_code("NOT-THE-CODE")[0], guest.http("GET", "/dashboard/session")[0]), (403, 401))
        self.assertEqual(guest.set_radio("remote", {}, token="x" * 32)[0], 403)
        with self.assertRaises(AssertionError):     # no way to the hotspot program either
            unit.Dash(guest)
        # who is signed in, but has nothing to show for it; and with a ticket that is for listening
        d = unit.Dash(self.page)
        self.addCleanup(d.s.close)
        for more in ({}, {"ticket": "0" * 32}, {"ticket": self.page.set_radio("listen", {})[1]["id"]}):
            self.assertEqual(d.ask("remote", on=True, **more).get("error"), "not allowed: sign in", more)
            self.assertEqual(d.ask("ptt", on=True).get("error"), "not allowed: sign in", more)
        # one ticket is one session
        a, once = self.operator(), self.page.leave()
        self.assertTrue(d.ask("remote", on=True, ticket=once)["ok"])
        self.assertEqual(d.ask("remote", on=True, ticket=once).get("error"), "not allowed: sign in")
        # the program's own port, on the unit: no login, no session, no key
        c = unit.Control()
        self.assertEqual((c.ask("remote", on=True)["error"], c.ask("ptt", on=True)["error"]), ("only over a WebSocket", "not allowed: sign in"))
        a.look(0.2)
        self.assertEqual((a.told, keyed(self.t0), pid()), ([(False, "none", None)], [], self.pid))


if __name__ == "__main__":
    unittest.main(verbosity=2)
