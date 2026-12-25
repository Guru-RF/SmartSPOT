# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The Ethernet-first decision.

A unit is on its normal network when a cable gives it an address, or a Wi-Fi
network it knows does. Only when neither happens does it start its own setup
network, and the setup pages with it; and as soon as a normal network is
there again, both go away. Never the two at once for longer than it takes to
be sure.

This module decides, and does nothing else: step() takes what is seen now
(an Obs) and says what should be (a Decision). It has no clock of its own and
touches nothing, so every case can be played through by a test, second by
second. netctl.py looks and acts.

The states:

    boot      just started: NetworkManager gets a bounded time to bring a
              network up by itself
    online    a usable network. No setup network
    holding   the network went away: it gets time to come back before
              anything is done about it
    setup     the setup network is up, with the setup pages
    joining   somebody gave a Wi-Fi network to join: the setup network is
              down while that is tried (one radio does one thing)
    retrying  the same, without being asked: a network this unit knows is
              tried again, further and further apart
    offline   no network and no way to offer the setup network (no Wi-Fi
              radio, or the setup network is switched off)

What keeps it from flapping:

  - online to setup takes a network that stays away (loss_hold)
  - setup to online takes a network that stays (settle)
  - a retry by itself waits its turn (retry_delays, growing), and waits for
    somebody who is using the setup pages (portal_quiet, retry_defer_max)
  - a retry that finds nothing to join is over in seconds (scan_wait)
"""

DEFAULTS = {
    "boot_grace": 45,           # s after the start: this long for the network to come up by itself
    "boot_grace_min": 15,       # s: no cable and no Wi-Fi network known, so nothing to wait for
    "boot_grace_max": 90,       # s: the bound, whatever is still under way
    "loss_hold": 120,           # s without a network before the setup network starts
    "settle": 10,               # s with a network before the setup network stops
    "join_timeout": 60,         # s for one try at joining a Wi-Fi network
    "scan_wait": 12,            # s for a network to show up after the setup network went down
    "retry_delays": (120, 300, 600, 1200, 1800),   # s in setup before the 1st, 2nd, ... retry
    "retry_defer_max": 900,     # s a retry waits at most for somebody using the setup network
    "portal_quiet": 120,        # s since the setup pages were last asked for anything
}

STATES = ("boot", "online", "holding", "setup", "joining", "retrying", "offline")


class Obs:
    """What is seen at one moment."""

    def __init__(self, now, eth_usable=False, eth_link=False, eth_busy=False,
                 wifi_present=True, wifi_usable=False, wifi_busy=False, wifi_uuid="",
                 saved=(), visible=None, recent=None, ap_up=False, clients=0, portal_idle=float("inf"),
                 join_rc=None, join_why=""):
        self.now = now
        self.eth_usable = eth_usable        # a wired interface is connected and has a usable address
        self.eth_link = eth_link            # a wired interface has a link (a cable that leads somewhere)
        self.eth_busy = eth_busy            # a wired interface is being brought up right now
        self.wifi_present = wifi_present    # there is a Wi-Fi radio that can be used
        self.wifi_usable = wifi_usable      # it has joined a network and has a usable address
        self.wifi_busy = wifi_busy          # it is joining one right now
        self.wifi_uuid = wifi_uuid          # the profile it is on, or going to
        self.saved = list(saved)            # the Wi-Fi networks known: {uuid, ssid, verified, keep, hidden}
        self.visible = dict(visible or {})  # the networks in the air right now: ssid -> signal (0..100)
        # ... and a moment ago: between two looks of the radio the list is empty,
        # which does not mean that the networks are gone
        self.recent = dict(recent if recent is not None else self.visible)
        self.ap_up = ap_up                  # the setup network is up
        self.clients = clients              # how many devices are on it
        self.portal_idle = portal_idle      # s since the setup pages were last asked for anything
        self.join_rc = join_rc              # how the try that was started ended: None while it runs
        self.join_why = join_why            # and why, when it failed

    @property
    def usable(self):
        return self.eth_usable or self.wifi_usable


class Decision:
    def __init__(self, state, ap, actions, why):
        self.state = state          # one of STATES
        self.ap = ap                # the setup network should be up
        self.actions = actions      # what else to do now, in this order
        self.why = why              # in words, for the log and the pages

    def __repr__(self):
        return "Decision(%s, ap=%s, %r)" % (self.state, self.ap, self.actions)


class Fsm:
    def __init__(self, now, cfg=None, ap_allowed=True):
        self.cfg = dict(DEFAULTS)
        self.cfg.update(cfg or {})
        self.ap_allowed = ap_allowed
        self.state = "boot"
        self.since = now            # when this state was entered
        self.started = now
        self.t_up = None            # since when there has been a usable network, without a break
        self.t_lost = None          # since when there has been none
        self.retries = 0            # retries by itself since the last time online
        self.retry_due = None
        self.join = None            # the try under way: see _begin()
        self.fails = {}             # uuid -> tries in a row that failed
        self.pending = None         # a request to join, not looked at yet
        self.retry_now = False      # a request to retry without waiting
        self.why = "just started"

    # ---- requests ------------------------------------------------------------------------------

    def request_join(self, uuid, ssid, hidden=False):
        """Somebody gave a network to join: try it at the next step, whatever the state."""
        self.pending = {"uuid": uuid, "ssid": ssid, "hidden": bool(hidden)}

    def request_retry(self):
        """Somebody asked for the known networks to be tried again now."""
        self.retry_now = True

    # ---- helpers -------------------------------------------------------------------------------

    def _go(self, state, now, why):
        self.state = state
        self.since = now
        self.why = why
        if state == "online":
            self.retries = 0

    def candidates(self, o, recent=False):
        """The known networks worth a try now, best first: the ones in the air
        (a hidden one is never seen, so it always counts), fewest failures
        first, then the ones that have worked before, then the strongest.
        recent: seen a moment ago counts too."""
        seen = o.recent if recent else o.visible
        out = [p for p in o.saved if p.get("hidden") or p.get("ssid") in seen]
        out.sort(key=lambda p: (self.fails.get(p["uuid"], 0), not p.get("verified"),
                                -seen.get(p.get("ssid"), 0), p["uuid"]))
        return out

    def _retry_delay(self):
        d = self.cfg["retry_delays"]
        return d[min(self.retries, len(d) - 1)]

    def _to_setup(self, o, why, acts):
        """No network: the setup network, when there is a radio for it."""
        # A network that was given, never worked and was not asked to be kept
        # does not stay behind (a try that was cut short by a power cut).
        for p in o.saved:
            if not p.get("verified") and not p.get("keep") and ("forget", p["uuid"]) not in acts:
                acts.append(("forget", p["uuid"]))
        if self.ap_allowed and o.wifi_present:
            self._go("setup", o.now, why)
            self.retry_due = o.now + self._retry_delay()
        else:
            self._go("offline", o.now, why + "; no setup network: " +
                     ("it is switched off" if not self.ap_allowed else "no Wi-Fi radio"))

    def _begin(self, o, auto, target, came_from):
        self.join = {"auto": auto, "uuid": target["uuid"] if target else "", "ssid": target["ssid"] if target else "",
                     "hidden": bool(target and target.get("hidden")), "phase": "down", "t": o.now,
                     "from_setup": came_from == "setup", "rescan": False}
        self._go("retrying" if auto else "joining", o.now,
                 "trying the known Wi-Fi networks again" if auto else "trying to join the Wi-Fi network that was given")

    def _end_join(self, o, ok, why, acts):
        j, self.join = self.join, None
        if ok:
            self.fails.pop(j["uuid"], None)
            acts.append(("clear_error",))
            self._go("online", o.now, "joined the Wi-Fi network")
            return
        if j["uuid"]:
            self.fails[j["uuid"]] = self.fails.get(j["uuid"], 0) + 1
            acts.append(("error", j["uuid"], j["ssid"], why))
            p = next((p for p in o.saved if p["uuid"] == j["uuid"]), None)
            if p is not None and not p.get("verified") and not p.get("keep"):
                acts.append(("forget", j["uuid"]))
        if j["auto"]:
            self.retries += 1
        if o.usable:
            self._go("online", o.now, "on the network (the Wi-Fi try failed: %s)" % why)
        elif j["from_setup"] or j["auto"]:
            self._to_setup(o, ("could not join: " + why) if j["uuid"] else why, acts)
        else:
            # It was online before the try: what it was on gets its time to come back.
            self.t_lost = o.now
            self._go("holding", o.now, "the Wi-Fi try failed (%s): waiting for the network to come back" % why)

    def _joining(self, o, acts):
        j, c = self.join, self.cfg
        if j["phase"] == "down":
            if o.ap_up:
                return                              # netctl is taking the setup network down
            j["phase"], j["t"] = "scan", o.now
            if not j["hidden"]:
                acts.append(("scan",))
        if j["phase"] == "scan":
            if j["auto"] and not j["uuid"]:
                cand = self.candidates(o)
                if cand:
                    j["uuid"], j["ssid"], j["hidden"] = cand[0]["uuid"], cand[0]["ssid"], bool(cand[0].get("hidden"))
            seen = j["uuid"] and (j["hidden"] or j["ssid"] in o.visible)
            if seen:
                j["phase"], j["t"] = "connect", o.now
                acts.append(("up", j["uuid"]))
                return
            waited = o.now - j["t"]
            if waited >= c["scan_wait"]:
                self._end_join(o, False, "the network is not in range" if j["uuid"]
                               else "none of the known Wi-Fi networks is in range", acts)
            elif waited >= c["scan_wait"] / 2 and not j["rescan"]:
                j["rescan"] = True
                acts.append(("scan",))
            return
        # phase "connect": NetworkManager is at it; netctl says how it ended
        if o.wifi_usable and o.wifi_uuid == j["uuid"]:
            self._end_join(o, True, "", acts)
        elif o.join_rc is not None and o.join_rc != 0:
            self._end_join(o, False, o.join_why or "NetworkManager gave no reason", acts)
        elif o.now - j["t"] >= c["join_timeout"]:
            acts.append(("cancel", j["uuid"]))
            self._end_join(o, False, "joined, but got no address from the network" if o.join_rc == 0
                           else "no answer in time", acts)

    # ---- one step ------------------------------------------------------------------------------

    def step(self, o):
        c, acts = self.cfg, []
        if o.usable:
            if self.t_up is None:
                self.t_up = o.now
        else:
            self.t_up = None
        # A network that has worked once is a good one from then on.
        if o.wifi_usable and o.wifi_uuid:
            p = next((p for p in o.saved if p["uuid"] == o.wifi_uuid), None)
            if p is not None and not p.get("verified"):
                acts.append(("verified", o.wifi_uuid))
            self.fails.pop(o.wifi_uuid, None)

        if self.pending is not None:
            target, self.pending = self.pending, None
            came_from = self.state
            if self.join is not None:
                if self.join["phase"] == "connect":
                    acts.append(("cancel", self.join["uuid"]))
                if self.join["from_setup"]:
                    came_from = "setup"
            self._begin(o, False, target, came_from)

        s = self.state
        if s in ("joining", "retrying"):
            self._joining(o, acts)

        elif s == "boot":
            t = o.now - self.started
            busy = o.eth_busy or o.wifi_busy
            cand = self.candidates(o, recent=True)
            if o.usable:
                self._go("online", o.now, "on the network")
            elif (t >= c["boot_grace_max"] or (t >= c["boot_grace"] and not busy)
                  or (t >= c["boot_grace_min"] and not busy and not o.eth_link and not o.saved)):
                if cand and o.wifi_present:
                    # A known network is in the air and NetworkManager did not get on it by itself:
                    # one try that says why, before the setup network.
                    self._begin(o, True, None, "boot")
                    self._joining(o, acts)
                else:
                    self._to_setup(o, self._no_network(o), acts)

        elif s == "online":
            if not o.usable:
                self.t_lost = o.now
                self._go("holding", o.now, "the network went away: waiting for it to come back")

        elif s == "holding":
            if o.usable:
                self._go("online", o.now, "on the network again")
            elif o.now - self.t_lost >= c["loss_hold"] and not (o.eth_busy or o.wifi_busy):
                if self.candidates(o, recent=True) and o.wifi_present:
                    self._begin(o, True, None, "holding")
                    self._joining(o, acts)
                else:
                    self._to_setup(o, self._no_network(o), acts)
            elif o.now - self.t_lost >= c["loss_hold"] + c["join_timeout"]:
                self._to_setup(o, self._no_network(o), acts)

        elif s == "setup":
            if not self.ap_allowed or not o.wifi_present:
                self._go("offline", o.now, "no setup network: " +
                         ("it is switched off" if not self.ap_allowed else "no Wi-Fi radio"))
            elif self.t_up is not None and o.now - self.t_up >= c["settle"]:
                self._go("online", o.now, "on the network: the setup network is not needed any more")
            elif o.saved and self.t_up is None:
                due = self.retry_due if self.retry_due is not None else o.now
                in_use = o.clients > 0 or o.portal_idle < c["portal_quiet"]
                if self.retry_now or (o.now >= due and (not in_use or o.now >= due + c["retry_defer_max"])):
                    self.retry_now = False
                    self._begin(o, True, None, "setup")

        elif s == "offline":
            if o.usable:
                self._go("online", o.now, "on the network")
            elif self.ap_allowed and o.wifi_present:
                self._to_setup(o, self._no_network(o), acts)

        self.retry_now = False
        return Decision(self.state, self.state == "setup", acts, self.why)

    @staticmethod
    def _no_network(o):
        if o.eth_link:
            wired = "the cable gives a link but no address"
        else:
            wired = "no network cable"
        if not o.saved:
            return wired + ", and no Wi-Fi network is known yet"
        return wired + ", and no known Wi-Fi network could be joined"

    def retry_in(self, now):
        """Seconds until the next retry by itself; None when there is none coming."""
        if self.state != "setup" or self.retry_due is None:
            return None
        return max(0, int(self.retry_due - now))
