# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Saved links, on their way into the hotspot program that is running.

links.py writes a change into the configuration of the hotspot program, which
reads that file when it starts and not again. So it is told, and this keeps
an eye on it until it runs on what was saved:

  saved       First a record of this save (state.json): a word for it, and the
              sum of the file that is about to be written. Then the file as it
              was (KEPT, for root only), when the program is running on that.
              Then the file itself. Then the word goes into MARK, and that is
              all that is said to the hotspot program.
  taken over  by the program itself (src/apply.c), when nobody is talking:
              only it can know that. It takes a change over as it runs, or
              ends and is started again by systemd. In STATUS it says which
              word it runs on, and what it is waiting for.
  looked at   here, every few seconds. "active" is: it runs on this word, and
              has for a while. When it does not stay up with it, the file as
              it was comes back ("restored"); when it does not stay up with
              that either, nothing more is tried ("failed").

Nothing is stopped or restarted from here, so a hotspot program that somebody
stopped stays stopped, and one that waits for the channel is left alone for as
long as that takes. It is started from here in one case: systemd has given up
on it, and what was saved may put that right, or what is put back.

What the hotspot program writes is read with care and believed as little: it
runs as a user with few rights, and this runs as root. No value of the
configuration is in the record, in the log or in what the pages are told.
"""
import hashlib
import os
import re
import secrets
import stat

from . import links
from .store import read_text, write_file

UNIT = "smartspotd.service"
MARK = "/etc/smartspotd/links.saved"        # SMARTSPOT_LINKS_SAVED in image/systemd/smartspotd.service.d/15-links.conf
STATUS = "/run/smartspotd/links"            # its RuntimeDirectory; written by src/apply.c
KEPT = "links-before.conf"                  # in the state directory of the setup service
TRIES = 4                                   # starts after a save that did not last, until it is taken back
YOUNG = 10                                  # seconds a program may take until it says something
PROPS = ("ActiveState", "Result", "MainPID", "NRestarts", "ActiveEnterTimestampMonotonic")
WORD = re.compile(r"[A-Za-z0-9_-]{8,64}")
PHASES = ("saving", "saved", "active", "restored", "failed")

# What the pages are told (web/app.js has a text for each): the state, and for some of them why.
STATES = ("waiting", "starting", "active", "manual", "stopped", "restored", "failed", "unknown")
BUSY = ("receiving", "call", "sending", "power", "tuning", "echo", "announcing", "connecting", "selection", "radio",
        "quiet")                            # engine_busy()
WHY = ("",) + BUSY + ("busy", "settling", "still", "config",        # waiting (busy: for something this does not know)
                      "other", "old",                               # manual
                      "off", "gate", "failed",                      # stopped
                      "up",                                         # restored, and the program runs on it
                      "both")                                       # failed, and not with the one before it either


def _sum(text):
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _small(path, limit=2048):
    """A small file that somebody else writes: its text, "" when it is not a plain one. Never waits for anybody."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        data = os.read(fd, limit) if stat.S_ISREG(st.st_mode) and st.st_size <= limit else b""
    except OSError:
        data = b""
    finally:
        os.close(fd)
    return data.decode("utf-8", "replace")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _starts(unit):
    n = unit["NRestarts"] if unit else ""
    return int(n) if n.isdecimal() else 0


class Apply:
    def __init__(self, env, state, clock, log):
        self.env, self.state, self.clock, self.log = env, state, clock, log
        self.kept = env.state_dir + "/" + KEPT
        self.mute = ""                      # what went wrong and was said already
        self.asked = None                   # when the program was started from here

    # ---- what there is -------------------------------------------------------------------------

    def _rec(self):
        """The record of the last save, or None:

        id      its word            sum     of the file with it
        phase   saving (not told yet), saved (told), active, restored, failed
        starts  how often systemd had started the program again by then
        lost    the word of the save that this one takes back
        up      restored, and the program runs on it
        before, kept, then    while it is being saved: the record before it; KEPT was made for it; the phase after that
        """
        r = self.state.get("links")
        if (isinstance(r, dict) and isinstance(r.get("id"), str) and WORD.fullmatch(r["id"]) and isinstance(r.get("sum"), str)
                and r.get("phase") in PHASES and isinstance(r.get("starts"), int) and isinstance(r.get("lost", ""), str)):
            return r
        return None

    @staticmethod
    def _ended(rec):
        """Is there nothing to look after: no save, or the program has proven itself with it (or with the one before)?"""
        return rec is None or rec["phase"] == "active" or bool(rec.get("up"))

    def _put(self, rec):
        if rec is not None:
            self.state.set("links", rec)
        elif self.state.data.pop("links", None) is not None:
            self.state.save()

    def _marker(self):
        w = _small(self.env.p(MARK)).strip()
        return w if WORD.fullmatch(w) else ""

    def _file(self):
        return read_text(self.env.node_conf, links.MAX_FILE + 1)

    def _unit(self):
        """What systemd says of the hotspot program; None when it does not say."""
        status, out, _ = self.env.systemctl("show", UNIT, *["-p" + p for p in PROPS], timeout=10)
        d = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
        return d if status == 0 and all(p in d for p in PROPS) else None

    def _said(self, unit):
        """What the program that systemd runs now has written into STATUS; None when there is nothing of it."""
        d = dict(x.split("=", 1) for x in _small(self.env.p(STATUS)).splitlines() if "=" in x)
        if unit["MainPID"] == "0" or d.get("pid") != unit["MainPID"]:
            return None
        if d.get("state") not in ("starting", "running", "waiting", "refused", "manual", "leaving"):
            return None
        why = d.get("why", "")
        return {"state": d["state"], "why": why if why in WHY else "busy", "active": d.get("active", ""), "wanted": d.get("wanted", "")}

    def _on(self, unit, word, states):
        """Is the program up, and was it started on that word ("": before the first save)?"""
        st = self._said(unit) if unit and unit["ActiveState"] == "active" else None
        return st is not None and st["active"] == word and st["state"] in states

    # ---- a save --------------------------------------------------------------------------------

    def store(self, env, path, old, new):
        """Write a changed configuration, as links.put() does, and tell the hotspot program. All of it or nothing:
        an OSError means that nothing was saved, and what is cut off in the middle is sorted out by tick()."""
        unit, before = self._unit(), self._rec()
        if not self._ended(before) and before["phase"] != "saving" and self._on(unit, before["id"], ("running",)):
            self._runs(before)              # tick() has not been there yet; from now on that is what to go back to
            before = self._rec()
        rec = {"id": secrets.token_urlsafe(12), "sum": _sum(new), "phase": "saving", "starts": _starts(unit),
               "kept": not os.path.exists(self.kept) and self._on(unit, self._marker(), ("starting", "running"))}
        if before:
            rec["before"] = {k: v for k, v in before.items() if k not in ("before", "kept")}
        try:
            self._put(rec)
            if rec["kept"]:
                write_file(self.kept, old, 0o600)
            links.put(env, path, new)
        except OSError:
            self._undo(rec)
            raise
        self._finish()
        if unit and unit["ActiveState"] == "failed":
            self._start()

    def keep(self, env, path, old, new, again):
        """Write a change that is not one of the links, and that the running program has already (radio.py): it is told
        nothing. But a save of the links may be on its way, and may have to be taken back: then this change stays, so
        it goes into the copy from before that save as well. again(text) makes the same change there."""
        rec = self._rec()
        if rec and rec["phase"] == "saving":        # the word of that save could not be written yet
            self._finish()
            rec = self._rec()
        kept = read_text(self.kept, links.MAX_FILE + 1)
        if kept:
            write_file(self.kept, again(kept), 0o600)
        try:
            links.put(env, path, new)
        except OSError:
            if kept:
                write_file(self.kept, kept, 0o600)
            raise
        if not self._ended(rec) and rec["sum"] == _sum(old):
            try:
                self._put(dict(rec, sum=_sum(new)))
            except OSError as e:                    # then that save cannot be taken back: _back() leaves such a file alone
                self._once("links: %s cannot be written (%s)" % (self.state.path, e.strerror))

    def _undo(self, rec):
        """The file was not written: as if nobody had asked."""
        if rec.get("kept"):
            _remove(self.kept)
        try:
            self._put(rec.get("before"))
        except OSError:
            pass                            # it is so in memory; from the card tick() sees it by the sum

    def _finish(self):
        """The second half of a save, once the file is there: tell the program, and write down that it was told."""
        rec = self._rec()
        if self._marker() != rec["id"]:
            if _sum(self._file()) != rec["sum"]:
                self._undo(rec)
                return
            if not self._tell(rec):
                return
        if rec.get("then") == "restored":
            _remove(self.kept)              # it is the file now
        done = {k: v for k, v in rec.items() if k not in ("before", "kept", "then")}
        try:
            self._put(dict(done, phase=rec.get("then", "saved")))
        except OSError as e:
            self._once("links: %s cannot be written (%s)" % (self.state.path, e.strerror))
            return
        self.mute = ""

    def _tell(self, rec):
        try:
            self._mark(rec["id"])
            return True
        except OSError as e:
            self._once("links: %s cannot be written (%s): the hotspot program does not know of the change yet" % (MARK, e.strerror))
            return False

    def _mark(self, word):
        """The directory belongs to the hotspot program's group: nothing that lies there is written into."""
        path = self.env.p(MARK)
        _remove(path + ".new")
        fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, (word + "\n").encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(path + ".new", path)

    def _once(self, text):
        if text != self.mute:
            self.mute = text
            self.log(text)

    # ---- and what becomes of it ----------------------------------------------------------------

    def start(self):
        """The setup service starts: a copy that belongs to no save must not come back with the next one."""
        if self._ended(self._rec()):
            _remove(self.kept)

    def tick(self):
        rec = self._rec()
        if self._ended(rec):
            return
        if rec["phase"] == "saving":
            self._finish()
            return
        if rec["phase"] == "failed" and rec["id"] not in _small(self.env.p(STATUS)):
            return                          # nothing more is tried; but it may have come up after all
        if rec["phase"] != "failed" and self._marker() != rec["id"]:
            self._tell(rec)                 # somebody removed it; without it nobody would ever hear how this ends
        unit = self._unit()
        if unit is None:
            return                          # nothing is known, so nothing is done
        if self._on(unit, rec["id"], ("running",)):
            self._runs(rec)
        elif rec["phase"] != "failed" and (self._refused(rec, unit) or self._down(rec, unit)):
            self._back(rec, unit)

    def _runs(self, rec):
        _remove(self.kept)
        try:
            self._put(dict(rec, phase="restored", up=True) if "lost" in rec else dict(rec, phase="active"))
        except OSError as e:
            self._once("links: %s cannot be written (%s)" % (self.state.path, e.strerror))
        self.log("links: the hotspot program runs on %s" % ("the links from before the last save" if "lost" in rec else "what was saved"))

    def _refused(self, rec, unit):
        """It runs, and says it would not start with this (links.py should not have let it through)."""
        st = self._said(unit)
        return st is not None and st["state"] == "refused" and st["wanted"] == rec["id"]

    def _down(self, rec, unit):
        """Was it started with this, and does not stay up? Not: is it stopped, or held back by a start condition."""
        if unit["ActiveState"] == "failed":
            return self.asked is None or self.clock() - self.asked > YOUNG
        n = _starts(unit)                   # systemd counts from 0 again after a start by hand
        return (n - rec["starts"] if n >= rec["starts"] else n) >= TRIES

    def _back(self, rec, unit):
        """Once: the file as it was, when the program ran on that, and nobody else has written it since."""
        old = read_text(self.kept, links.MAX_FILE + 1)
        if "lost" in rec or not old or _sum(self._file()) != rec["sum"]:
            self._put(dict(rec, phase="failed"))
            self.log("links: the hotspot program does not stay up with %s; nothing more is tried"
                     % ("the configuration from before it either" if "lost" in rec else "what was saved"))
            return
        new = {"id": secrets.token_urlsafe(12), "sum": _sum(old), "phase": "saving", "then": "restored", "lost": rec["id"],
               "starts": _starts(unit), "before": rec}
        try:
            self._put(new)
            links.put(self.env, self.env.node_conf, old)
        except OSError as e:
            self._undo(new)
            self._once("links: the hotspot program does not stay up with what was saved, and the configuration from before "
                       "it cannot be put back (%s)" % e.strerror)
            return
        self._finish()
        self.log("links: the hotspot program does not stay up with what was saved; the configuration from before it is back")
        if unit["ActiveState"] == "failed":
            self._start()

    def _start(self):
        """Start the program that systemd has given up on. Nobody asked for that on the air: the note that src/apply.c
        reads has it start without a word. (reset-failed removes the directory, so the note comes after it; at the start
        systemd gives the directory to the program's user.)"""
        self.asked = self.clock()
        self.env.systemctl("reset-failed", UNIT)
        path = self.env.p(STATUS)
        try:
            os.mkdir(os.path.dirname(path), 0o755)
            write_file(path, "state=leaving\nquiet=1\n", 0o644)
        except OSError:
            pass
        self.env.systemctl("start", "--no-block", UNIT)

    # ---- for the pages -------------------------------------------------------------------------

    def look(self):
        """Where the last save is: {"id", "state", "why"}, or None when nothing was saved yet. id is the word of what
        somebody saved, also when it was taken back."""
        rec = self._rec()
        if rec is None:
            return None
        state, why = self._where(rec)
        return {"id": rec.get("lost", rec["id"]), "state": state, "why": why}

    def _where(self, rec):
        phase = rec["phase"]
        if phase == "active":
            return "active", ""
        if phase == "failed":
            return "failed", "both" if "lost" in rec else ""
        if "lost" in rec:
            return "restored", "up" if rec.get("up") else ""
        unit = self._unit()
        if unit is None:
            return "unknown", ""
        active = unit["ActiveState"]
        if active == "failed":
            return "stopped", "failed"
        if active == "inactive":
            return "stopped", "gate" if unit["Result"] == "exec-condition" else "off"
        if active != "active":
            return "starting", ""
        st = self._said(unit)
        if st is None:
            return ("starting", "") if self._young(unit) else ("manual", "old")
        if st["active"] == rec["id"]:
            return ("active" if st["state"] == "running" else "starting"), ""
        if st["state"] == "leaving":
            return "starting", ""
        if st["wanted"] == rec["id"] and st["state"] in ("manual", "refused", "waiting"):
            return ("manual", "other") if st["state"] == "manual" else ("waiting", st["why"])
        return "waiting", "settling"

    def _young(self, unit):
        t = unit["ActiveEnterTimestampMonotonic"]
        return t.isdecimal() and self.clock() - int(t) / 1e6 < YOUNG
