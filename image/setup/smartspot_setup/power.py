# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Reboot, Halt and Shut down: what the System page asks of the whole unit.

Three words, each of them one command (COMMANDS) that is written out here; no
part of it comes from a request, and nothing else can be asked. In this order:

  asked       by the setup pages, for somebody who is signed in, chose one of
              the three and confirmed that (powerpage.py). It is checked here
              once more.
              Or Shut down alone, by somebody who is not signed in, on the
              sign-in page of the unit's own network or on the page of the
              setup network: with a grant (GRANT) that this controller gave
              for the setup code a moment before ("off-grant", daemon.py),
              once. The pages cannot make one up: a unit that is being set
              up is shut down by who has its setup code, and by nobody else.
              Or, on a card as the image made it that nobody has set up yet
              (factory.py), Shut down alone with a grant that the controller
              gave without a code ("first-off"), for that and nothing else: it
              is looked at again when it is brought, and once more, with the
              note's lock held, right before the command. A grant of one kind
              never counts for the other.
  closed      The hotspot program is asked to close the channel
              (src/standby.c). Only it can know that nobody is talking, and
              keep it so: whoever looks from outside and then acts can cut off
              an over that began in between. When it says no, that is the end
              of it: nothing is kept for later. When it does not answer, or it
              cannot be told whether it runs, that is a no as well. When it
              does not run there is nobody to cut off.
  answered    yes, to the pages (daemon.Server). Nothing was done yet. They tell
              the browser, while the unit still can, and then say "go". Without
              that word nothing is done and the channel is opened.
  done        Looked at once more, written down, and then the command is run.
              Once: how it went is written down as well, and whatever it was,
              nothing is tried again.

The record (state.json) is there to be read: by the System page and by whoever
wants to know why a unit was away. Nothing is ever done because of what is in
it, so a unit that has come up again stays up.

The restart, reboot and poweroff that the hotspot program knows over the radio
(DTMF, confirmed there) are its own and have nothing to do with this.
"""
import contextlib
import hmac
import re
import secrets
import time

from .apply import UNIT, _small
from .store import read_text, write_file
from .validate import Refused, clean

COMMANDS = {"reboot": ("systemctl", "reboot"), "halt": ("systemctl", "halt"), "shutdown": ("systemctl", "poweroff")}
REQUEST = "standby"                     # in the runtime directory of this service: STANDBY_REQUEST in src/standby.h
ANSWER = "/run/smartspotd/standby"      # in the one of the hotspot program, which writes it
BOOT = "/proc/sys/kernel/random/boot_id"
NUMBER = re.compile(r"[0-9a-f]{32}")    # of one confirmed question: it counts once
PROPS = ("ActiveState", "SubState", "MainPID", "ExecMainPID", "Job")
HOLD = 75                               # seconds the channel is closed at most (src/standby.h: STANDBY_MAX_MS)
WAIT = 3.0                              # seconds the hotspot program has for its answer
PAUSE = 0.25                            # seconds between two looks at it
RUN = 30                                # seconds the command has; it only starts what it is named after
WATCH = 90                              # seconds after which a unit that is still here was not brought down by it
KEEP = 5                                # so many are kept in the record
GRANT = 120                             # seconds a grant for Shut down counts (powerpage.OPEN and PATIENCE, and some)
GRANTS = 4                              # so many at most: a new one makes room by taking the oldest away

# asked: the command was run and said yes. failed: it said no. unknown: it said nothing, or was ended itself.
# not: confirmed, and it did not come to that. still: asked or unknown, and the unit was there after WATCH all the same.
STATES = ("asked", "failed", "unknown", "not", "still")

NOT_DONE = "Nothing was done: %s. Try again when %s."
IN_USE = {                              # engine_busy() in src/engine.c, as far as somebody would be cut off
    "receiving": ("somebody is talking", "the channel is free"),
    "call": ("a call is going on", "it has ended"),
    "sending": ("the hotspot is transmitting", "the channel is free"),
    "power": ("a command that was given over the radio is being carried out", "that is done"),
    "tuning": ("a measurement that was asked for over the radio is going on", "that is done"),
    "echo": ("the echo test is on", "it has ended"),
    "radio": ("the radio is being set, tested or calibrated", "that is done"),
    "announcing": ("the hotspot is saying something", "it has finished"),
    "connecting": ("a link is being connected", "that is done"),
}
UNSURE = ("The hotspot program is neither running nor stopped right now, as far as can be seen. Nothing was done: somebody could be "
          "cut off. Try again in a moment.")
LOOPS = ("The hotspot program does not stay up and is being started again. Nothing was done: it could be on the air in a moment. "
         "Try again, or stop it first.")
OLD = ("The hotspot program that runs does not know this yet, so nobody can say whether somebody is talking. Nothing was done. "
       "It knows it once it has been started again after the update.")
GONE = "Whoever confirmed it was gone before that could be told."
AGAIN = "Nothing was done: give the setup code again, and confirm once more."
FIRST_AGAIN = ("Nothing was done: this unit was being set up meanwhile. Choose Shut down… again; once somebody has set it up, "
               "that asks for its setup code.")
SILENT = "The hotspot program does not answer. Nothing was done: somebody could be talking. Try again in a moment."


def _busy(why):
    return NOT_DONE % IN_USE.get(why, ("the hotspot is in use", "it is not"))


class Power:
    def __init__(self, env, state, clock, log, sleep=time.sleep):
        self.env, self.state, self.clock, self.log, self.sleep = env, state, clock, log, sleep
        self.asked = None                       # (what, the number, the word the channel is closed under): yes was said, "go" was not
        self.word = ""                          # the one it was closed under for the last command
        self.watch = None                       # until when the unit may still be about to go
        self.used = []                          # numbers that were carried out
        self.grants = {}                        # a grant for Shut down: (until when it counts, "code" or "first", the controller's epoch)
        self.how = ""                           # who confirmed the one that was asked: "page" (signed in), "code" or "first" (a grant)
        self.epoch = None                       # of the "first" grant it was asked with
        self.first = lambda epoch: FIRST_AGAIN  # the controller's: None while a "first" grant of that epoch still counts, else why not
        self.hold = lambda: contextlib.nullcontext(False)      # the controller's: the lock of factory.held()

    @property
    def boot(self):
        """Another one every time the unit starts."""
        return read_text(self.env.p(BOOT), 64).strip()

    # ---- the record ----------------------------------------------------------------------------

    def _records(self):
        """What was written down, the last one at the end; nothing that does not look like it."""
        r = self.state.get("power")
        return [x for x in r if isinstance(x, dict) and isinstance(x.get("do"), str) and x["do"] in COMMANDS and x.get("state") in STATES
                and type(x.get("at")) is int] if isinstance(r, list) else []

    def _write(self, do, state, why="", new=True):
        """new: one more; else how the last one went on. A card that cannot be written to is no reason not to go on:
        it may well be why somebody wants the unit to start again."""
        have = self._records()
        at = int(time.time()) if new or not have else have[-1]["at"]
        rec = {"do": do, "state": state, "at": at, "boot": self.boot, "why": clean(why, 160)}
        try:
            self.state.set("power", ((have if new else have[:-1]) + [rec])[-KEEP:])
        except OSError as e:
            self.log("power: %s (%s) could not be written down: %s" % (do, state, e.strerror or e))

    def status(self):
        """The last one, for the System page: what, how it went and why, when, and whether the unit has started since. None: there was none."""
        have, boot = self._records(), self.boot
        if not have:
            return None
        last = have[-1]
        return {"do": last["do"], "state": last["state"], "at": last["at"], "why": clean(last.get("why") or "", 160),
                "again": bool(boot and last.get("boot") and last["boot"] != boot)}

    def start(self):
        """This service starts. What is in the record was done, or was not; none of it is done now."""
        last = self.status()
        if last is None or last["state"] not in ("asked", "unknown"):
            return
        if last["again"]:
            self.log("power: the unit has started again since %s was asked for" % last["do"])
        else:                                   # only this service did, and the unit may be about to go
            self.watch = self.clock() + WATCH

    def tick(self):
        if self.watch is None or self.clock() < self.watch:
            return
        self.watch = None
        last = self.status()
        if last is not None and last["state"] in ("asked", "unknown"):
            self._write(last["do"], "still", new=False)
            self.log("power: %s was asked for, and the unit is still running" % last["do"])
        self._open()

    # ---- the channel ---------------------------------------------------------------------------

    def _request(self, word, until):
        write_file(self.env.run_dir + "/" + REQUEST, "%s %d\n" % (word, until), 0o644)

    def _open(self):
        """Nothing is going to happen: the hotspot goes on. (If this cannot be said, it does so by itself after HOLD seconds.)"""
        word, self.word = self.word, ""
        if not word:
            return
        try:
            self._request(word, 0)
        except OSError as e:
            self.log("power: the hotspot program could not be told to go on: %s" % (e.strerror or e))

    def _unit(self):
        """What systemd says of the hotspot program; None when it does not say."""
        status, out, _ = self.env.systemctl("show", UNIT, *["-p" + p for p in PROPS], timeout=10)
        d = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
        return d if status == 0 and all(p in d for p in PROPS) else None

    def _answer(self):
        """What the hotspot program says. It runs as a user with few rights, and this as root: read with care."""
        d = dict(x.split("=", 1) for x in _small(self.env.p(ANSWER), 512).splitlines() if "=" in x)
        return d if all(k in d for k in ("pid", "word", "state", "why")) else {}

    def _no(self):
        """Why the unit cannot go down under the word that was asked, and whether that is final; None: nobody is cut off, and nobody
        can begin any more. The order matters: systemd first, so that the answer is younger than what it is compared with."""
        u = self._unit()
        a = self._answer()
        if u is None or u["Job"] not in ("", "0"):              # a job: it is about to be started or stopped
            return UNSURE, False
        state, pid = (u["ActiveState"], u["SubState"]), u["MainPID"]
        if state in (("inactive", "dead"), ("failed", "failed")) and pid == "0":
            return None                                         # (started by somebody now, it begins with the channel closed)
        if state == ("activating", "auto-restart") and pid == "0":
            return None if a and a["pid"] == u["ExecMainPID"] else (LOOPS, False)       # the one that just ended could close it: so will the next
        if state != ("active", "running") or pid == "0":
            return UNSURE, False
        if a.get("pid") != pid:
            return OLD, False
        if a["word"] != self.word:
            return SILENT, False
        if a["state"] == "busy":
            return _busy(a["why"]), True
        return None if a["state"] == "held" else (SILENT, False)

    def _clear(self):
        """None as soon as the unit can go down; the reason when it cannot, or not within WAIT seconds."""
        end = self.clock() + WAIT
        while True:
            no = self._no()
            if no is None or no[1] or self.clock() >= end:
                return no and no[0]
            self.sleep(PAUSE)

    # ---- a grant -------------------------------------------------------------------------------

    def grant(self, purpose="code", epoch=None):
        """For Shut down, and for nothing else: a grant that counts once and for GRANT seconds. purpose: "code", the setup code was
        given for it; "first", nobody has set this unit up yet (factory.py), and then only as long as that is so and the controller's
        epoch is still this one."""
        now = self.clock()
        self.grants = {g: v for g, v in self.grants.items() if now < v[0]}
        while len(self.grants) >= GRANTS:
            del self.grants[min(self.grants, key=lambda g: self.grants[g][0])]
        g = secrets.token_hex(16)
        self.grants[g] = (now + GRANT, purpose, epoch)
        return g

    def drop_first(self):
        """Something is being set up or changed: no grant that was given without the setup code counts any more."""
        self.grants = {g: v for g, v in self.grants.items() if v[1] != "first"}

    def _take(self, grant, purpose):
        """The grant, when it counts, and for this; None when not. Whether it does or not, it is gone: it counts once."""
        now, hit = self.clock(), None
        for g in list(self.grants):
            if hmac.compare_digest(g.encode(), grant.encode()):
                hit = g
        got = self.grants.pop(hit) if hit is not None else None
        return got if got is not None and now < got[0] and got[1] == purpose else None

    # ---- one request ---------------------------------------------------------------------------

    def ask(self, do, num, grant=None, first=False):
        """Somebody who may has confirmed this. Raises Refused when it is not done; otherwise the channel is closed and done() is next.
        grant: Shut down only, by who gave the setup code for it (grant()), not by who is signed in. first: that grant was given
        without a code, on a unit nobody has set up (factory.py); it is asked whether that still holds."""
        if not isinstance(do, str) or do not in COMMANDS or not isinstance(num, str) or not NUMBER.fullmatch(num):
            raise Refused("Bad request")
        epoch = None
        if grant is not None:
            if do != "shutdown" or not isinstance(grant, str) or not NUMBER.fullmatch(grant):
                raise Refused("Bad request")
            got = self._take(grant, "first" if first is True else "code")
            if got is None:
                raise Refused(FIRST_AGAIN if first is True else AGAIN)
            epoch = got[2]
            if first is True:
                no = self.first(epoch)
                if no is not None:
                    self.log("power: shutdown before anybody set up this unit, not done: %s" % no)
                    raise Refused(no)
        elif first is not False:
            raise Refused("Bad request")
        if num in self.used:
            raise Refused("That was done already.")
        if self.watch is not None:
            raise Refused("Nothing was done: the unit was told to go down already, a moment ago.")
        self._open()
        word = secrets.token_hex(16)
        self._request(word, int((self.clock() + HOLD) * 1000))
        self.word = word
        no = self._clear()
        if no is not None:
            self._open()
            self.log("power: %s was confirmed and not done: %s" % (do, no))
            raise Refused(no)
        self.asked = (do, num)
        self.how = "first" if first is True else "code" if grant is not None else "page"
        self.epoch = epoch

    def done(self, go):
        """Who asked has told the browser (go), or could not, and then it does not happen. This is the one place where a command is run.
        A Shut down that nobody gave a code for is looked at once more, with the lock of factory.held(): from that look until the
        command, a setup from the boot partition cannot begin (provision.py takes the same lock first)."""
        if self.asked is None or self.how != "first":
            return self._done(go, True)
        with self.hold() as held:
            return self._done(go, held)

    def _done(self, go, held):
        asked, self.asked = self.asked, None
        if asked is None:
            return
        do, num = asked
        if go:
            self.used = (self.used + [num])[-64:]
        no = self._clear() if go else GONE
        if no is None and self.how == "first":  # still nobody has set it up, and nothing was changed: the last thing before the command
            no = self.first(self.epoch) if held else FIRST_AGAIN
        if no is not None:
            self._open()
            self._write(do, "not", no)
            self.log("power: %s was confirmed and not done: %s" % (do, no))
            return
        self._write(do, "asked")                # before it is: there may be no time after
        self.log("power: %s, confirmed %s: %s" % (do, {"code": "with the setup code, before signing in",
                                                      "first": "before signing in, on a unit that nobody has set up yet"}.get(self.how, "on the System page"),
                                                 " ".join(COMMANDS[do])))
        self.watch = self.clock() + WATCH
        status, _, err = self.env.run(list(COMMANDS[do]), timeout=RUN)
        if status == 0:
            return
        if status < 0 or status == 124:         # ended by a signal, as everything is in a unit that goes down; or no answer in time
            self._write(do, "unknown", err, new=False)
            self.log("power: it is not known how %s went (%s)" % (do, "no answer in %d s" % RUN if status == 124 else "signal %d" % -status))
            return
        self.watch = None
        self._open()
        self._write(do, "failed", "exit status %d: %s" % (status, err), new=False)
        self.log("power: %s failed, exit status %d: %s" % (do, status, clean(err, 160)))
