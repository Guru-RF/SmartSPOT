# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""smartspot-setupd: looks at the network every few seconds, lets fsm.py
decide, and has netctl.py do it. Runs as root (smartspot-setup.service).

The setup pages run as a user without rights of their own and ask for things
here, through a socket only they and root can open
(/run/smartspot-setup/control.sock): one line of JSON, one line back. What
they ask is checked here once more, by the same rules as everywhere else. No
answer to them ever holds a passphrase, but for the one that is a file for the
owner to keep: the backup (below). (Root, through smartspot-helper, may
ask for a new passphrase of the setup network to be made, and gets that one
back: somebody has to be told. The same goes for the setup code.)

The pages on the normal network ask for this unit's setup code. They do not
know it: what somebody typed is sent here and compared here ("claim-check"),
no more often than CHECKS allows, and the answer is yes or no.

For the dashboard's Links tab the same pages ask for the links of the hotspot
program ("links-get") and for a change of them ("links-set"): links.py, which
reads and writes the hotspot program's
configuration here because the pages cannot (and are not to) open it. No
secret of that file is in either answer. The hotspot program takes over what was
saved by itself, when nobody is talking; apply.py tells it, and looks after it
until it runs on it. No request stops, starts or restarts it for a link. The
aliases the links had are retired, and so is a linger_sec of a link's own: at
every start, retire.py looks whether this unit still has any, keeps a copy of
what it had, puts the buttons made from aliases right where that can be told
for sure, and takes those lines out of that configuration; when there are none
it does nothing.

For its Radio tab they ask for the radio ("radio-get", "radio-channel",
"radio-level", "radio-squelch", "radio-cal", "radio-smeter", "radio-test", "radio-parrot",
"radio-defaults"; and "radio-ctcss" for the CTCSS tab beside it): radio.py, which has the hotspot program set it and then keeps it in the same
configuration; the internal parrot is not kept, as #2# on the radio is not. And
for leave to listen on its Control tab ("radio-listen"), or to hear and talk from
/app/ ("radio-remote"), which changes nothing.

For its Buttons tab, and to show the buttons on Control, they ask for the
shortcuts this unit keeps ("buttons-get", "buttons-put", "buttons-remove"):
buttons.py, which changes a file of its own and nothing of the hotspot
program. What a button does when it is pressed is no request here: the
dashboard selects that link and talkgroup as it always does.

For the Power section of the System page they ask for the unit to be rebooted,
halted or shut down ("power"): power.py. That is the one request with a second
part: the answer says that it can be done, and it is done when who asked says
"go" on the same connection, having told the browser. Shut down… on the sign-in
page and on the page of the setup network asks for the setup code first: it is
compared here, as for signing in, and a right one gives a grant for one Shut
down ("off-grant"), which that "power" request has to bring along. On a card as
the image made it, that nobody has set up yet, nobody can know that code: there
they ask for a grant without it ("first-off"), which counts for that Shut down
alone and only as long as the card is what it was (factory.py). That is looked
at here when the grant is given, when it is brought, and once more right before
the command; and every request that changes something makes the grants that
were given before it worth nothing (the epoch), whatever became of the request.

For System -> Hostname they ask for the unit's name on its own network to be
changed ("hostname-set", the name and nothing else): unitname.rename(), which
first keeps the unit's name on a tailnet as it is (keep_tailnet_name: Tailscale
would follow the hostname at its next start), then writes /etc/hosts and
/etc/hostname, gives the kernel the name and tells mDNS, and puts back what was
there when a step does not take. The screen, the file on the card and lan.conf
follow at once (netctl.follow_name); a name changed another way is followed at
the next look (netctl.name_sync).

For Backup and restore on the System page they ask what became of the last
restore ("backup-get"), for the file with all the settings of the unit
("backup-file"), what a file would change here ("backup-look", which changes
nothing) and for its settings to be put in place ("backup-restore"); the last two
also for the settings that this unit kept from before the last restore:
backup.py. That file has every password of the unit in it, so only the pages on the
unit's own network, or behind its HTTPS frontend, get it (their part of it is to
ask nobody but who is signed in: portal.py), and it is in no log line, in no other
answer, and on the unit for root alone.

For "This unit" on the System page, and on the page of the setup network, they
ask what the unit's interfaces are on ("netinfo"): netinfo.py, which changes
nothing and scans for nothing. Its answer is kept for NETINFO_FRESH seconds, and
nothing of it is written to the log.

For the Tailscale section of the System page they ask what Tailscale is doing
("tailscale-get", which changes nothing either), for a join with a login link
("tailscale-join"), for that to be called off ("tailscale-cancel"), for Tailscale
to be switched on for every start of the unit when that did not work
("tailscale-boot"), and for the unit to disconnect or leave the tailnet
("tailscale-leave"): tailscale.py, which starts the helper for a join and to leave
in a unit of its own and does not wait for it. The login link is in no log.

And for private HTTPS, these pages on the unit's tailnet, to be switched on or off
("tailscale-https"): tailhttps.py, by the helper in the same way. The one name the
pages answer for there is written down here and only for root ("tailscale-front"):
the pages cannot choose it.

For the Update tab they ask which version of the hotspot program runs and what
is under way ("update-get", which changes nothing), and for one step of the
software update or of the system update to begin ("update-do"): update.py and
packages.py, by the helper in a unit of its own. Where an update comes from and
what is put where is decided there; the pages name a step, and the version or the
list of packages that they showed, which is only compared.
"""
import json
import os
import select
import signal
import socket
import struct
import sys
import time

from . import VERSION, buttons, config, dash, factory, links, netinfo, nodeconf, radio, retire, sshkeys, tailhttps, tailscale, unitname, update
from .apply import Apply
from .backup import MAX_FILE, Backup
from .env import from_process
from .fsm import Fsm
from .netctl import Net
from .power import FIRST_AGAIN, Power
from .store import State
from .validate import Refused, clean, yesno

PORTAL_USER = "smartspot-setup"
CHECKS = (30, 2.0)              # setup codes compared: this many at once, then one more every so many seconds
MAX_REQUEST = 32 * 1024
MAX_BACKUP = MAX_FILE // 3 * 4 + 1024        # the same for a request that brings a settings backup, in base64
WITH_FILE = ("backup-look", "backup-restore")
NETINFO_FRESH = 2.0             # s one look at the interfaces counts for (netinfo.py)
# Requests that change nothing: the only ones after which a grant for Shut down that was given without the setup code still counts.
QUIET = ("status", "ping", "netinfo", "links-get", "buttons-get", "radio-get", "tailscale-get", "update-get", "backup-get", "backup-look", "first-off-get",
         "first-off", "power")
# What the page of the setup network does without the setup code and that gives nobody the code: done, it leaves a card as the image
# made it as such (factory.py). Any other request that is done closes that for good (an SSH key too: its holder may use sudo).
STAYS_NEW = ("wifi", "wifi-forget", "retry", "country", "setup-passphrase")
LEVELS_AGAIN = (10, 60, 30)     # s between two tries at the radio defaults of a new card (radio.first()): this, and that after so many tries
FIRST_SHUT = "This unit has been set up: Shut down… asks for its setup code."


def log(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


class Controller:
    def __init__(self, env, clock=time.monotonic, logger=log):
        self.env, self.clock, self.log = env, clock, logger
        self.cfg = config.load(env, logger)
        self.state = State(env)
        self.net = Net(env, self.state, self.cfg, logger)
        self.links = Apply(env, self.state, clock, logger)
        self.power = Power(env, self.state, clock, logger)
        self.backup = Backup(env, self.state, self.net, self.links, clock, logger, self._wifi_used)
        self.versions = update.Versions(env)
        self.fsm = None
        self.obs = None
        self.said = None
        self.checks = [float(CHECKS[0]), None]      # how many more codes may be compared, and since when
        self.refused = 0
        self.netinfo = (None, None)                 # (when, what netinfo.look() said then)
        self.tscard = (None, None)                  # (when, what tailscale.card() said then)
        self.epoch = 0                              # one more whenever something is set up or changed (factory.py)
        self.first_shut = ""                        # why this is no card as the image made it (any more); "" while it is
        self.levels_due, self.levels_next, self.levels_tries, self.levels_why = radio.first_due(env), 0.0, 0, ""
        self.power.first = self._first_still
        self.power.hold = lambda: factory.held(self.env)

    def ap_allowed(self):
        return bool(self.cfg["setup_ap"]) and self.state.get("setup_ap", True) is not False

    def start(self):
        self.net.start()
        self.links.start()
        try:
            said = retire.run(self.env, self.links.keep)
        except (OSError, Refused) as e:
            said = "what the links have no more could not be taken out yet (next start again): %s" % clean(str(e), 200)
        if said:
            self.log(said)
        self.power.start()
        self._first_open()
        self.fsm = Fsm(self.clock(), self.cfg, self.ap_allowed())
        self.log("smartspot-setup %s: started; setup network %s%s" % (
            VERSION, self.net.ident["ssid"], "" if self.ap_allowed() else " (switched off)"))

    def tick(self):
        now = self.clock()
        o = self.net.observe(now, self.fsm.state)
        d = self.fsm.step(o)
        self.net.apply(d, o)
        self.obs = o
        if (d.state, d.why) != self.said:
            self.said = (d.state, d.why)
            self.log("%s: %s" % (d.state, d.why))
        self.links.tick()
        self.power.tick()
        if not self.first_shut:
            self._first_open()
        if self.levels_due:
            self._levels_first(now)
        return d

    def _levels_first(self, now):
        """The radio defaults on a card fresh from the image, once the hotspot program and its radio answer (radio.first())."""
        if now < self.levels_next or not os.path.exists(self.env.p(radio.SOCKET)):
            return
        self.levels_tries += 1
        self.levels_next = now + LEVELS_AGAIN[self.levels_tries > LEVELS_AGAIN[2]]
        try:
            over, said = radio.first(self.env, self.links.keep)
        except (OSError, Refused) as e:
            why = clean(getattr(e, "strerror", None) or str(e), 200)
            if why != self.levels_why:          # once for each reason, not at every try
                self.levels_why = why
                self.log("radio: the radio defaults of this new card are not set (yet): %s" % why)
            return
        if said:
            self.log(said)
        if over:
            self._levels_over()

    def _levels_over(self):
        """Whoever set the levels, from now on they are what the configuration and the Radio tab say."""
        if not self.levels_due:
            return
        self.levels_due = False
        try:
            radio.first_over(self.env)
        except OSError as e:                    # the next start finds the lines in the configuration, and takes it away then
            self.log("the note of a card without levels could not be taken away: %s" % clean(e.strerror or e, 120))

    def stop(self):
        self.net.teardown()
        self.log("stopped; no setup network")

    # ---- what the setup pages and the helper see -----------------------------------------------

    def status(self):
        now, o, net = self.clock(), self.obs, self.net
        ip = config.ap_network(self.cfg)[0]
        return {
            "version": VERSION,
            "state": self.fsm.state,
            "why": self.fsm.why,
            "uplink": {"ethernet": bool(o and o.eth_usable), "link": bool(o and o.eth_link),
                       "wifi": bool(o and o.wifi_usable), "radio": bool(o and o.wifi_present)},
            "setup": {"ssid": net.ident["ssid"], "address": ip, "up": bool(o and o.ap_up),
                      "allowed": self.ap_allowed(), "clients": o.clients if o else 0, "error": net.ap_error},
            "wifi": self._wifi_now(),
            "retry_in": self.fsm.retry_in(now),
            "last_error": self.state.get("last_error"),
            "networks": net.networks(),
            "networks_age": None if net.scan_at is None else int(now - net.scan_at),
            "saved": [{"uuid": p["uuid"], "ssid": p["ssid"], "verified": p["verified"], "ours": p["ours"]}
                      for p in net.saved],
            "country": self.state.get("country") or "",
            "callsign": nodeconf.callsign(self.env),
            "bench_reset": os.path.isfile(self.env.p(radio.FACTORY_RADIO)),
            "ssh": sshkeys.status(self.env),
            "hostname": net.hostname(),
            "lan": {"on": bool(self.cfg["lan_portal"]), "addresses": [a.split("/")[0] for _, a in net.lan]},
            "hotspot": self.hotspot(),
            "dashboard": dash.control_setting(self.env),
            "power": self.power.status(),
            "first_off": self._first_open() and self._first_here(),
            "as_made": self._first_open(),              # nobody has set this unit up, whether its pages can be reached or not
        }

    def _wifi_used(self):
        """The Wi-Fi networks, by UUID, that the unit is on, is joining, or was asked to join."""
        o, job, join = self.obs, self.net.job, self.fsm.join
        return {u for u in (o.wifi_uuid if o else "", job[0] if job else "", join["uuid"] if join else "") if u}

    def _wifi_now(self):
        """What the Wi-Fi radio is doing, from the last look (nothing is asked or scanned for it): {"state", "ssid", "addresses"}.
        For the screen at the unit; no page shows it to who is not signed in. Never a passphrase. state:
            unknown   nothing was looked at yet, or NetworkManager does not answer
            none      no radio that can be used
            setup     the unit's own setup network is up (status "setup" has its name)
            starting  it is on its way; failed: it did not start, and is tried again
            joined    on a network, with an address; no-address: on it, without one
            joining   on its way to one
            idle      none of these"""
        o, net, st = self.obs, self.net, self.fsm.state
        if o is None or net.nm_down:
            return {"state": "unknown", "ssid": "", "addresses": []}
        name = next((p["ssid"] for p in o.saved if p["uuid"] == o.wifi_uuid), "") if o.wifi_uuid else ""
        if not o.wifi_present:              # just started, the radio is still blocked (netctl.py unblocks it)
            word = "unknown" if st == "boot" else "none"
        elif o.ap_up:
            word = "setup"
        elif o.wifi_usable:
            word = "joined"
        elif o.wifi_busy or net.wifi_on:
            word = "joining" if o.wifi_busy else "no-address"
        elif st in ("joining", "retrying"):
            word, name = "joining", (self.fsm.join or {}).get("ssid", "")
        elif st == "setup":
            word = "failed" if net.ap_error else "starting"
        else:
            word = "idle"
        return {"state": word, "ssid": name if word in ("joined", "joining", "no-address") else "",
                "addresses": [a.split("/")[0] for dev, a in net.lan if dev == net.iface] if word == "joined" else []}

    def hotspot(self):
        """What systemd says about the hotspot program, in one word."""
        _, out, _ = self.env.systemctl("is-active", "smartspotd.service", timeout=10)
        word = (out.strip().splitlines() or ["unknown"])[0]
        return word if word in ("active", "activating", "inactive", "failed", "deactivating") else "unknown"

    def _may_check(self):
        now = self.clock()
        left, at = self.checks
        if at is not None and now > at:
            left = min(float(CHECKS[0]), left + (now - at) / CHECKS[1])
        if left < 1:
            self.checks = [left, now]
            return False
        self.checks = [left - 1, now]
        return True

    def _netinfo(self):
        now, (at, got) = self.clock(), self.netinfo
        if at is None or not 0 <= now - at < NETINFO_FRESH:
            got = netinfo.look(self.env, self.net.ident.get("uuid", ""))
            self.netinfo = (now, got)
        return got

    def _tailscale(self):
        now, (at, got) = self.clock(), self.tscard
        if at is None or not 0 <= now - at < NETINFO_FRESH:
            front = self.net.front()
            got = tailscale.card(self.env, front["port"])
            got["https"] = tailhttps.card(self.env, got, front)
            self.tscard = (now, got)
        return got

    def _offers_power(self):
        """Are the pages there that offer it: on the unit's own network, or (a unit on a modem) behind the owner's HTTPS frontend
        alone? Those of the setup network ask through the same socket, and do not offer it."""
        return bool(self.net.lan or (self.net.front()["host"] and self.fsm.state == "online"))

    # ---- Shut down… before anybody has set this unit up (factory.py) ---------------------------------------------------------------

    def _first_open(self):
        """Is this still a card as the image made it, that nobody has set up? As soon as anything says otherwise it is closed, for good."""
        if self.first_shut:
            return False
        if self.state.get(factory.RECORD) is not None:
            self.first_shut = "it was closed before"
            if factory.present(self.env):                   # the note could not be taken away then: now
                factory.close(self.env, self.log)
            return False
        if not factory.intact(self.env):
            self._first_close("the note of the image is not as it wrote it" if factory.present(self.env) else "")
            return False
        why = factory.evidence(self.env) or ("an HTTPS frontend is named for the pages" if self.net.front()["host"] else "")
        if why:
            self._first_close(why)
            return False
        return True

    def _first_here(self):
        """Are the pages there that offer it: on the unit's own network, or the setup network's (up, or being brought up)?"""
        return bool(self.net.lan or self.fsm.state == "setup" or (self.obs and self.obs.ap_up))

    def _first_stale(self):
        """Something is being set up or changed: a grant given without the setup code before this counts no more."""
        self.epoch += 1
        self.power.drop_first()

    def _first_close(self, why):
        """For good: from now on Shut down… before signing in asks for the setup code on this unit as well. why "": there was no note."""
        if self.first_shut:
            return
        self.first_shut = why or "this card is not as the image made it"
        self._first_stale()
        if not why:
            return
        factory.close(self.env, self.log)       # (no lock for this: whoever takes it away, it is gone; the lock is for a look and what follows it)
        try:
            self.state.set(factory.RECORD, {"closed": int(time.time()), "why": clean(why, 120)})
        except OSError as e:
            self.log("could not write down that this unit has been set up: %s" % clean(e.strerror or e, 120))
        self.log("Shut down… before signing in asks for the setup code from now on: %s" % why)

    def _first_still(self, epoch):
        """For power.py, when a grant given without the setup code is brought and once more right before the command: None while it
        counts (the same epoch, still a card nobody has set up, the pages that offer it there), else why not."""
        if epoch == self.epoch and self._first_open() and self._first_here():
            return None
        return FIRST_AGAIN

    # ---- one request ---------------------------------------------------------------------------

    @staticmethod
    def _text(req, name, limit, default=None):
        v = req.get(name, default)
        if not isinstance(v, str) or len(v) > limit:
            raise Refused("Bad request: " + name)
        return v

    def request(self, req, root=False):
        """(answer, did it change anything). Never raises: a request is not worth the controller.
        root: it is root that asks, not the setup pages."""
        try:
            if not isinstance(req, dict) or not isinstance(req.get("op"), str):
                raise Refused("Bad request")
            if req["op"] not in QUIET:
                self._first_stale()             # before it is done, whatever becomes of it
            ans, changed = self._request(req, root)
            if ans.get("ok") is True and req["op"] not in QUIET and req["op"] not in STAYS_NEW:
                self._first_close("the setup code was given" if req["op"] in ("claim-check", "off-grant") else "%s was done" % req["op"])
            return ans, changed
        except Refused as e:
            return {"ok": False, "error": str(e)}, False
        except OSError as e:
            self.log("request %s: %s" % (clean(req.get("op"), 24) if isinstance(req, dict) else "?", e))
            return {"ok": False, "error": "That did not work on this unit (%s)" % clean(e.strerror or e, 120)}, False

    def _request(self, req, root):
        op, env, net = req["op"], self.env, self.net
        if op == "status":
            return {"ok": True, "status": self.status()}, False
        if op == "ping":
            net.touch_portal(self.clock())
            return {"ok": True}, False
        if op == "wifi":
            ssid = self._text(req, "ssid", 128)
            psk = self._text(req, "psk", 128, "")
            hidden, keep = req.get("hidden") is True, req.get("keep") is True
            country = self._text(req, "country", 8, "")
            if country:
                net.set_country(country)
            uuid, name = net.wifi_add(ssid, psk, hidden, keep)
            self.fsm.request_join(uuid, name, hidden)
            self.log("asked to join the Wi-Fi network '%s'" % clean(name, 64))
            return {"ok": True, "ssid": name}, True
        if op == "wifi-forget":
            net.wifi_forget(self._text(req, "uuid", 64))
            return {"ok": True}, True
        if op == "retry":
            self.fsm.request_retry()
            return {"ok": True}, True
        if op == "country":
            return {"ok": True, "country": net.set_country(self._text(req, "country", 8))}, False
        if op == "ssh-add":
            key = sshkeys.add(env, self._text(req, "key", 16384))
            self.log("SSH key added: %s" % key["fingerprint"])
            return {"ok": True, "fingerprint": key["fingerprint"]}, False
        if op == "ssh-remove":
            sshkeys.remove(env, self._text(req, "fingerprint", 64))
            return {"ok": True}, False
        if op == "factory-reset":
            radio.factory_reset(env, self.links.keep)
            self.levels_due = True
            self.levels_next = self.levels_tries = 0
            self.levels_why = ""
            self.log("bench callsign and radio settings reset")
            return {"ok": True}, False
        if op == "callsign":
            call = nodeconf.set_callsign(env, self._text(req, "callsign", 40))
            env.systemctl("restart", "--no-block", "smartspotd.service")
            self.log("callsign set: %s" % call)
            return {"ok": True, "callsign": call}, False
        if op == "links-get":
            return {"ok": True, "links": links.read(env), "apply": self.links.look()}, False
        if op == "links-set":
            names = links.save(env, req.get("sets"), self.links.store)
            if names:               # which settings, never what they were set to
                self.log("links: changed %s" % ", ".join(names))
            return {"ok": True, "saved": len(names), "apply": self.links.look()}, False
        if op == "lookup-set":     # OpenStreetMap's public service for the Links tab: switched on with a yes to what that means, or off
            on = req.get("on")
            if not isinstance(on, bool) or sorted(req) != (["agree", "on", "op"] if on else ["on", "op"]) or (on and req["agree"] is not True):
                raise Refused("Bad request")
            if net.set_osm_lookup(on, self.clock()):
                self.log("address lookup: %s" % ("OpenStreetMap's public service (Nominatim), switched on on the Links tab with the yes of who did "
                                                 "it; it is asked only when somebody presses Look up" if on else "switched off on the Links tab"))
                return {"ok": True, "changed": True, "lookup": net.geocoder()[0], "apply": self.links.look()}, False
            return {"ok": True, "changed": False, "lookup": net.geocoder()[0], "apply": self.links.look()}, False
        if op == "buttons-get":
            return dict({"ok": True}, **buttons.get(env)), False
        if op in ("buttons-put", "buttons-remove"):
            ans, there = buttons.save(env, req.get("button")) if op == "buttons-put" else buttons.drop(env, req.get("id"))
            if ans["saved"]:
                self.log("a button of the dashboard was %s (%d now)" % ("saved" if op == "buttons-put" else "removed", there))
            return dict({"ok": True}, **ans), False
        if op == "radio-get":
            try:                                # the CTCSS tab's, with it: None from a hotspot program from before that
                tones = radio.ctcss_get(env)
            except Refused as e:
                if str(e) != radio.OLD:
                    raise
                tones = None
            return dict({"ok": True}, **radio.get(env), ctcss=tones), False
        if op == "update-get":
            return dict({"ok": True}, **update.look(env, self.versions)), False
        if op == "update-do":
            do, of = self._text(req, "do", 16), self._text(req, "of", 40)
            update.ask(env, do, of)
            self.log("update: %s%s was asked for" % (do, " of " + clean(of, 40) if of else ""))
            return {"ok": True}, False
        if op == "netinfo":
            return {"ok": True, "net": self._netinfo()}, False
        if op == "tailscale-get":
            return {"ok": True, "ts": self._tailscale(), "front": net.front()}, False
        if op == "tailscale-join":
            ssh = req.get("ssh", False)
            if not isinstance(ssh, bool):
                raise Refused("Bad request: ssh")
            name = self._text(req, "hostname", 63, "").lower()
            tailscale.ask_join(env, ssh, name)
            self.tscard = (None, None)
            self.log("tailscale: a join with a login link was asked%s%s" % (", Tailscale SSH on" if ssh else "", ", as " + name if name else ""))
            return {"ok": True}, False
        if op == "tailscale-cancel":
            called = tailscale.ask_cancel(env)
            self.tscard = (None, None)
            if called:
                self.log("tailscale: the join was called off")
            return {"ok": True, "called_off": called}, False
        if op == "tailscale-boot":
            tailscale.ask_boot(env)
            self.tscard = (None, None)
            self.log("tailscale: switched on for every start of the unit, as asked")
            return {"ok": True}, False
        if op == "tailscale-https":
            on, name = req.get("on"), self._text(req, "name", 253)
            if not isinstance(on, bool):
                raise Refused("Bad request: on")
            self.tscard = (None, None)
            ts = self._tailscale()
            after = tailhttps.ask_change(env, ts, net.front(), on, name)
            self.tscard = (None, None)
            self.log("tailscale: private HTTPS for these pages at https://%s/ was asked" % ts["name"] if on else
                     "tailscale: private HTTPS for these pages goes off in %d s, as asked" % after)
            return {"ok": True, "after": after}, False
        if op == "tailscale-front":
            if not root:
                raise Refused("Bad request")
            host = self._text(req, "host", 253)
            was = net.set_front(host, self.clock())
            self.tscard = (None, None)
            if was != host:
                self.log("the pages answer for %s behind private HTTPS" % host if host else "the pages answer for no name behind private HTTPS any more")
            return {"ok": True, "was": was}, False
        if op == "tailscale-leave":
            how = self._text(req, "how", 8)
            tailscale.ask_leave(env, how)
            self.tscard = (None, None)
            self.log("tailscale: %s in %d s, as asked" % ("off the tailnet" if how == "down" else "leaving the tailnet", tailscale.LEAVE_AFTER))
            return {"ok": True, "after": tailscale.LEAVE_AFTER}, False
        if op in ("radio-channel", "radio-level", "radio-squelch", "radio-cal", "radio-smeter", "radio-test", "radio-listen", "radio-remote", "radio-parrot",
                  "radio-defaults", "radio-ctcss"):
            if op in ("radio-test", "radio-listen", "radio-remote", "radio-parrot"):
                ans, said = {"radio-test": radio.test, "radio-listen": radio.listen, "radio-remote": radio.remote, "radio-parrot": radio.parrot}[op](env, req)
            else:
                do = {"radio-channel": radio.channel, "radio-level": radio.level, "radio-squelch": radio.squelch, "radio-cal": radio.calibrate,
                      "radio-smeter": radio.smeter, "radio-defaults": radio.defaults, "radio-ctcss": radio.ctcss}[op]
                ans, said = do(env, req, self.links.keep)
            if said:
                self.log(said)
            if op in ("radio-level", "radio-defaults"):     # somebody chose, also when it is what the codec had already
                self._levels_over()
            return ans, False
        if op == "setup-passphrase":
            if req.get("new") is True:
                if not root:
                    raise Refused("Bad request")
                psk = net.set_ap_passphrase("")
                self.log("the setup network has a new passphrase, made here")
                return {"ok": True, "passphrase": psk}, False
            text = self._text(req, "passphrase", 128)
            if not text:
                raise Refused("Give the new passphrase of the setup network")
            net.set_ap_passphrase(text)
            self.log("the passphrase of the setup network was changed")
            return {"ok": True}, False
        if op in ("claim-check", "off-grant"):
            if op == "off-grant" and sorted(req) != ["code", "op"]:
                raise Refused("Bad request")
            code = self._text(req, "code", 128)
            if not self._may_check():
                return {"ok": False, "error": "Too many tries: wait a minute", "wait": True}, False
            if not net.claim_matches(code):
                self.refused += 1
                if self.refused in (1, 10, 100) or self.refused % 1000 == 0:
                    self.log("a setup code that is not this unit's was given (%d so far)" % self.refused)
                return {"ok": False, "error": "That is not the setup code of this unit"}, False
            if op == "off-grant":               # for Shut down… before signing in, and for nothing else (power.py)
                return {"ok": True, "grant": self.power.grant()}, False
            return {"ok": True}, False
        if op == "claim-code":
            if req.get("show") is True or req.get("new") is True:
                if not root:
                    raise Refused("Bad request")
                if req.get("new") is True:
                    net.set_claim("")
                    self.log("the unit has a new setup code, made here")
                return {"ok": True, "code": net.claim}, False
            text = self._text(req, "code", 128)
            if not text:
                raise Refused("Give the new setup code")
            net.set_claim(text)
            self.log("the setup code was changed")
            return {"ok": True}, False
        if op == "hostname-set":
            if sorted(req) != ["name", "op"]:
                raise Refused("Bad request")
            ans = unitname.rename(env, req["name"], self.log)      # one DNS label, checked there; nothing but the names is touched
            if ans["changed"]:
                net.follow_name(self.clock())
            return dict({"ok": True, "addresses": [a.split("/")[0] for _, a in net.lan]}, **ans), False
        if op.startswith("backup-"):
            if not self._offers_power():            # the same pages have it as Reboot: never the ones of the setup network
                raise Refused("Bad request")
            ans = self.backup.asked(op, req)
            if op == "backup-restore":
                self.tscard = (None, None)
                ans["addresses"] = [a.split("/")[0] for _, a in net.lan]
            return dict({"ok": True}, **ans), op == "backup-restore"
        if op == "setup-ap":
            on = yesno(self._text(req, "on", 8), "The setup network")
            self.state.set("setup_ap", on)
            self.fsm.ap_allowed = self.ap_allowed()
            net.write_discovery()
            return {"ok": True, "on": on}, True
        if op == "first-off-get":               # is Shut down… without the setup code offered? Looks at files, starts nothing
            if sorted(req) != ["op"]:
                raise Refused("Bad request")
            # open: is it offered on the pages. as_made: has nobody set this unit up yet, also while it has no network at all
            # (what is shown at the unit itself goes by that). Neither opens anything.
            return {"ok": True, "open": self._first_open() and self._first_here(), "as_made": self._first_open()}, False
        if op == "first-off":                   # a grant for Shut down… without the setup code: nobody has set this unit up yet
            if sorted(req) != ["op"]:
                raise Refused("Bad request")
            if not (self._first_open() and self._first_here()):
                raise Refused(FIRST_SHUT)
            return {"ok": True, "grant": self.power.grant("first", self.epoch)}, False
        if op == "power":
            if sorted(req) == ["do", "first", "grant", "id", "op"]:
                if req["first"] is not True or req["do"] != "shutdown" or not isinstance(req["grant"], str):
                    raise Refused("Bad request")
                self.power.ask(req["do"], req["id"], req["grant"], first=True)     # wherever the pages are: power.py and factory.py
                return {"ok": True}, False
            if sorted(req) == ["do", "grant", "id", "op"] and req["do"] == "shutdown" and isinstance(req["grant"], str):
                self.power.ask(req["do"], req["id"], req["grant"])      # the setup code was given for it: wherever the pages are
                return {"ok": True}, False
            if not self._offers_power() or sorted(req) != ["do", "id", "op"]:
                raise Refused("Bad request")
            self.power.ask(req["do"], req["id"])
            return {"ok": True}, False          # nothing was done yet: Server.serve()
        raise Refused("Bad request")


class Server:
    """The socket the setup pages and the helper ask through."""

    def __init__(self, env, controller):
        self.c = controller
        self.path = env.run_dir + "/control.sock"
        self.allowed = {0, os.getuid()}
        self.root = {0, os.getuid()} if env.test else {0}
        gid = -1
        if not env.test:
            import pwd
            try:
                pw = pwd.getpwnam(PORTAL_USER)
                self.allowed.add(pw.pw_uid)
                gid = pw.pw_gid
            except KeyError:
                pass
        try:
            os.remove(self.path)
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            self.sock.bind(self.path)
        finally:
            os.umask(old)
        if gid >= 0:
            os.chown(self.path, 0, gid)
        os.chmod(self.path, 0o660)
        self.sock.listen(8)
        self.sock.setblocking(False)

    def serve(self, timeout):
        """Answer what is asked within timeout seconds; True as soon as something changed."""
        try:
            ready, _, _ = select.select([self.sock], [], [], max(0.0, timeout))
        except InterruptedError:
            return False
        if not ready:
            return False
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return False
        changed = go = False
        with conn:
            try:
                conn.settimeout(3)
                cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                uid = struct.unpack("3i", cred)[1]
                if uid not in self.allowed:
                    return False
                data = b""
                while b"\n" not in data and len(data) <= MAX_BACKUP:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                try:
                    req = json.loads(data.decode("utf-8")) if len(data) <= MAX_BACKUP else None
                except (ValueError, RecursionError):
                    req = None
                if len(data) > MAX_REQUEST and not (isinstance(req, dict) and req.get("op") in WITH_FILE):
                    req = None
                answer, changed = self.c.request(req, uid in self.root)
                conn.sendall(json.dumps(answer).encode() + b"\n")
                go = self.c.power.asked is not None and self._go(conn)
            except OSError:
                pass
        self.c.power.done(go)
        return changed

    @staticmethod
    def _go(conn):
        """The unit is about to go down: has who asked told the browser? One word and no other; no word is a no."""
        data = b""
        while b"\n" not in data and len(data) < 3:
            chunk = conn.recv(16)
            if not chunk:
                break
            data += chunk
        return data == b"go\n"

    def close(self):
        self.sock.close()
        try:
            os.remove(self.path)
        except OSError:
            pass


def ask(env, req, timeout=30, then=None):
    """Ask the controller: its answer, or None when it does not run.
    then: for a request with a second part (power): called after a yes, and when it says True the controller goes on."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(env.run_dir + "/control.sock")
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while b"\n" not in data and len(data) < 1 << 20:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        ans = json.loads(data.decode("utf-8"))
        if then is not None and ans.get("ok") is True and then():
            s.sendall(b"go\n")
        return ans
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        s.close()


def main():
    env = from_process("smartspot-setupd")
    stop = []

    def on_signal(_n, _f):
        stop.append(1)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    c = Controller(env)
    c.start()
    srv = Server(env, c)
    tick = c.cfg["tick"]
    try:
        while not stop:
            c.tick()
            deadline = time.monotonic() + tick
            while not stop:
                left = deadline - time.monotonic()
                if left <= 0 or srv.serve(left):
                    break
    finally:
        srv.close()
        c.stop()
    return 0
