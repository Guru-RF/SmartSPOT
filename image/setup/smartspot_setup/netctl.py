# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What the decision of fsm.py does to the system, and what it is made from.

Everything goes through NetworkManager, the way Raspberry Pi OS itself does
it: nmcli to look and to act, key files in
/etc/NetworkManager/system-connections (0600, root) for what is to be kept.

The setup network is a NetworkManager access point profile with a fixed
address and no routing: NetworkManager's own "shared" mode is not used,
because that turns on forwarding and address translation, and the setup
network must lead nowhere but to this unit. Next to it run a dnsmasq for
addresses and names (smartspot-setup-dns.service: every name is this unit),
the setup pages (smartspot-setup-portal.service) and a packet filter
(nftables, table inet smartspot_setup) that lets a device on the setup
network reach those and nothing else, and drops whatever would be forwarded.
If the filter cannot be set, the setup network does not start.

A Wi-Fi passphrase is written to one place: the network's key file. It is
never an argument of a command, never in a log line and never in the state
file, and it is in one answer to the pages: the backup that their owner
downloads (backup.py), which is no page and is kept nowhere on the unit but
as the settings from before the last restore, for root alone.

On its normal network (a cable, or a Wi-Fi network it has joined) the unit
has the same pages on port 80, behind this unit's own setup code
(smartspot-setup-lan.service, portal.py). Which addresses they listen on is
decided here, from what NetworkManager shows, and written to
/run/smartspot-setup/lan.conf every time it changes: an address that comes
(DHCP), goes or is renewed is followed within seconds. Only private
addresses of a cable or Wi-Fi interface that NetworkManager itself has
connected; never a VPN, a container bridge, a mobile link or a public
address.
"""
import hmac
import ipaddress
import os
import re

from . import config, lookup
from .fsm import Obs
from .store import ensure_claim, ensure_identity, new_secret, new_uuid, read_text, write_fat, write_file
from .validate import Refused, clean
from . import validate

AP_ID = "smartspot-setup"
NFT_TABLE = "smartspot_setup"
DNS_UNIT = "smartspot-setup-dns.service"
PORTAL_UNIT = "smartspot-setup-portal.service"
LAN_UNIT = "smartspot-setup-lan.service"
LAN_TYPES = ("ethernet", "veth", "wifi")   # where the pages may be on the normal network ("veth": the tests)
LAN_V4 = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LAN_V6 = tuple(ipaddress.ip_network(n) for n in ("fe80::/10", "fc00::/7"))
LAN_CHECK = 30                  # s between two looks whether the pages on the normal network still run
CLAIM_FORM = r"[a-z2-9]{4}(-[a-z2-9]{4}){2}"   # what store.new_secret() makes
DISCOVERY = "SMARTSPOT-ACCESS.txt"
# "veth" is what a cable is in the tests (test_system.py). On a unit, the veth of a container
# is not NetworkManager's ("connected (externally)") and does not count: see observe().
UPLINK_TYPES = ("ethernet", "veth", "gsm", "cdma", "bridge", "bond", "vlan", "team")
MAX_NETWORKS = 16               # Wi-Fi networks this unit keeps
KEYFILE = r"smartspot-wifi-[0-9a-f]{8}\.nmconnection"      # the key files of those
SCAN_FRESH = 60                 # s: this long, what the radio last saw counts as in the air


# ---- NetworkManager key files -------------------------------------------------------------------

def kf_string(value):
    """A string as a GKeyFile value: what the reader would take away or take
    for something else is written with a backslash."""
    out = value.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    lead = len(out) - len(out.lstrip(" "))
    out = "\\s" * lead + out[lead:]
    trail = len(out) - len(out.rstrip(" "))
    if trail:
        out = out[:len(out) - trail] + "\\s" * trail
    return out


def kf_plain(value):
    """What kf_string() made of a string, as it was."""
    return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "r": "\r", "t": "\t"}.get(m.group(1), m.group(1)), value)


def kf_bytes(raw):
    """Bytes as NetworkManager's list of numbers: right for any network name."""
    return "".join("%d;" % b for b in raw)


def station_keyfile(uuid, ssid_raw, psk, hidden=False, sae=False):
    lines = ["[connection]", "id=smartspot-wifi-" + uuid[:8], "uuid=" + uuid, "type=wifi",
             "autoconnect=true", "",
             "[wifi]", "mode=infrastructure", "ssid=" + kf_bytes(ssid_raw)]
    if hidden:
        lines.append("hidden=true")
    lines.append("")
    if psk:
        lines += ["[wifi-security]", "key-mgmt=" + ("sae" if sae else "wpa-psk"), "psk=" + kf_string(psk), ""]
    lines += ["[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
    return "\n".join(lines)


def station_of(text):
    """(ssid_raw, psk, hidden, sae) of a key file that is as station_keyfile() wrote it; None for any other one: somebody has
    changed it since (nmcli, NetworkManager's own programs, an editor), and then it is theirs."""
    kv = dict(line.split("=", 1) for line in text.split("\n") if "=" in line)
    try:
        got = (bytes(int(b) for b in kv["ssid"].split(";")[:-1]), kf_plain(kv.get("psk", "")), "hidden" in kv, kv.get("key-mgmt") == "sae")
        return got if station_keyfile(kv["uuid"], *got) == text else None
    except (KeyError, ValueError):
        return None


def ap_keyfile(ident, cfg):
    address = cfg["ap_address"]
    return "\n".join([
        "[connection]", "id=" + AP_ID, "uuid=" + ident["uuid"], "type=wifi", "autoconnect=false", "",
        "[wifi]", "mode=ap", "ssid=" + kf_bytes(ident["ssid"].encode()), "band=bg",
        "channel=%d" % cfg["ap_channel"], "",
        "[wifi-security]", "key-mgmt=wpa-psk", "proto=rsn;", "pairwise=ccmp;", "group=ccmp;",
        # Protected Management Frames off, in words NetworkManager's keyfile takes (pmf=1, "disable"): left at its
        # default, wpa_supplicant's AP mode advertises 802.11w on its own (newer wpa_supplicant versions do this
        # even for a plain WPA2-PSK network, without SAE), and a Mac that sees that capability bit set tries PMF
        # too and never finishes joining: the passphrase is right, but the Mac says it is not.
        "pmf=1",
        "psk=" + kf_string(ident["psk"]), "",
        # A fixed address and nothing else: no "shared", so no forwarding and no NAT.
        "[ipv4]", "method=manual", "address1=" + address, "never-default=true", "",
        "[ipv6]", "method=disabled", ""])


# ---- what nmcli -t prints -----------------------------------------------------------------------

def split_terse(line, limit=-1):
    """The fields of a line of `nmcli -t`: ':' between them, '\\:' and '\\\\' inside one."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ":" and (limit < 0 or len(out) < limit):
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def parse_show(text):
    """`nmcli -t -f ... device show` (or connection show): one dict for each block;
    FIELD[1], FIELD[2] together as a list under FIELD."""
    blocks, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        key, _, val = line.partition(":")
        val = val.replace("\\:", ":").replace("\\\\", "\\")
        m = re.fullmatch(r"(.+)\[\d+\]", key)
        if m:
            cur.setdefault(m.group(1), []).append(val)
        elif key in cur:                # the next device, without an empty line between
            blocks.append(cur)
            cur = {key: val}
        else:
            cur[key] = val
    if cur:
        blocks.append(cur)
    return blocks


def state_number(text):
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m else 0


def usable_address(addresses):
    """Is there an address somebody could reach this unit at? Link-local ones
    (169.254.x.x, fe80::) are what an interface has when nothing gave it one."""
    for a in addresses or ():
        try:
            ip = ipaddress.ip_interface(a.strip()).ip
        except ValueError:
            continue
        if not (ip.is_link_local or ip.is_loopback or ip.is_unspecified or ip.is_multicast):
            return True
    return False


def lan_addresses(addresses):
    """Of an interface's addresses ("192.168.1.20/24", ...), the ones the pages may listen on:
    private IPv4, and IPv6 that does not leave the link or the site (fe80::/10, fc00::/7).
    A public address, a shared one (100.64/10) or a self-assigned IPv4 one is none of them."""
    out = []
    for a in addresses or ():
        try:
            i = ipaddress.ip_interface(a.strip())
        except ValueError:
            continue
        nets = LAN_V4 if i.version == 4 else LAN_V6
        if any(i.ip in n for n in nets) and i.network.prefixlen >= (8 if i.version == 4 else 10):
            out.append(str(i))
    return out


def claim_plain(text):
    """A setup code as typed, for comparing with one this unit made: no dashes or spaces, small letters."""
    return re.sub(r"[\s-]", "", text).lower()


def join_reason(rc, text):
    """Why NetworkManager did not get on a network, in words for the person at the setup pages."""
    text = text or ""
    m = re.search(r"\((\d+)\)", text)
    code = int(m.group(1)) if m else -1
    low = text.lower()
    if code == 7 or "secrets were required" in low:
        return "the passphrase was not accepted"
    if code == 53 or "could not be found" in low:
        return "the network is not in range"
    if code in (5, 6) or "ip configuration" in low:
        return "joined, but got no address from the network"
    if code in (8, 9, 10, 11) or "supplicant" in low:
        return "the network did not let this unit in: check the passphrase (a weak signal does this too)"
    if rc in (3, 124) or "timeout" in low:
        return "no answer in time"
    last = [line for line in text.strip().splitlines() if line.strip() and not line.startswith("Hint")]
    return "NetworkManager: " + (clean(last[-1], 200) if last else "exit status %d" % rc)


class Net:
    def __init__(self, env, state, cfg, log=lambda text: None):
        self.env, self.state, self.cfg, self.log = env, state, cfg, log
        self.ident = None
        self.iface = ""                 # the Wi-Fi interface
        self.wifi_on = False            # it is connected to a network (not the setup network), with or without an address
        self.aux = True                 # the filter, dnsmasq or the pages may be up: not known yet
        self.ap_fail = 0
        self.ap_next = 0.0              # not before this (monotonic) is the setup network tried again
        self.ap_error = ""
        self.job = None                 # (uuid, the nmcli that waits for a join)
        self.join_result = None
        self.scan = {}                  # the networks last seen: ssid -> (signal, security)
        self.scan_at = None
        self.saved = []
        self.saved_at = None
        self.foreign = {}               # uuid -> details of a profile this program did not make
        self.nm_down = False
        self.portal_seen = None         # when the setup pages last asked for something
        self.radio_at = None            # when the radio was last asked to switch on
        self.claim = ""                 # this unit's setup code (for the pages on the normal network)
        self.lan = []                   # (interface, "address/prefix") the pages listen on there
        self.lan_written = None         # what lan.conf holds
        self.lan_checked = None         # when the unit of those pages was last looked at
        self.named = None               # the name of the unit the screen and SMARTSPOT-ACCESS.txt were last written with

    # ---- start and stop ------------------------------------------------------------------------

    def start(self):
        os.makedirs(self.env.run_dir, mode=0o755, exist_ok=True)
        os.chmod(self.env.run_dir, 0o755)
        self.ident = ensure_identity(self.env, self.state, self.cfg["ap_ssid_prefix"])
        self.claim = ensure_claim(self.state)
        self.write_discovery()
        self._code_banner()

    def name_sync(self, quiet=False):
        """The unit's name changed (on the System page, by smartspot-setup.txt or by hand): the screen and SMARTSPOT-ACCESS.txt say
        the new one. (lan.conf has it at its next writing: lan_conf() reads it every time.)"""
        name = self.hostname()
        if name != self.named:
            if self.named is not None and not quiet:
                self.log("this unit's name is %s.local now" % (name or "?"))
            self.write_discovery()
            self._code_banner()

    def follow_name(self, now):
        """After the System page gave the unit another name: every place that has it, at once."""
        self.name_sync(quiet=True)
        self._lan_sync(now)

    def teardown(self):
        """No controller, no setup network, and no pages."""
        if self.job:
            self.job[1].stop()
            self.job = None
        self._ap_stop(force=True)
        self._lan_stop()

    # ---- looking -------------------------------------------------------------------------------

    def profiles(self):
        p = self.state.get("profiles")
        return p if isinstance(p, dict) else {}

    def _save_profiles(self, profiles):
        self.state.data["profiles"] = profiles
        self.state.save()

    def _load_saved(self):
        rc, out, _ = self.env.run(["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show"], 15)
        if rc != 0:
            return
        mine = self.profiles()
        saved = []
        uuids = [f[0] for f in map(split_terse, out.splitlines())
                 if len(f) >= 2 and f[1] == "802-11-wireless" and f[0] != self.ident["uuid"]]
        for uuid in uuids:
            p = mine.get(uuid)
            if p and p.get("ours"):
                saved.append({"uuid": uuid, "ssid": p.get("ssid", ""), "verified": bool(p.get("verified")),
                              "keep": bool(p.get("keep")), "hidden": bool(p.get("hidden")), "ours": True})
                continue
            if uuid not in self.foreign:
                rc, text, _ = self.env.run(["nmcli", "-t", "-f",
                                            "802-11-wireless.ssid,802-11-wireless.mode,802-11-wireless.hidden",
                                            "connection", "show", "uuid", uuid], 15)
                d = (parse_show(text) or [{}])[0] if rc == 0 else {}
                self.foreign[uuid] = {"ssid": d.get("802-11-wireless.ssid", ""),
                                      "mode": d.get("802-11-wireless.mode", "infrastructure"),
                                      "hidden": d.get("802-11-wireless.hidden", "no") in ("yes", "true")}
            f = self.foreign[uuid]
            if f["mode"] not in ("infrastructure", ""):
                continue                    # somebody's own access point profile: not a network to join
            # Not made here (Raspberry Pi Imager, cloud-init, nmcli by hand): never removed by this program.
            saved.append({"uuid": uuid, "ssid": f["ssid"], "verified": bool((p or {}).get("verified")),
                          "keep": True, "hidden": f["hidden"], "ours": False})
        for uuid in [u for u in self.foreign if u not in uuids]:
            del self.foreign[uuid]
        self.saved = saved

    def _load_scan(self, now):
        if not self.iface:
            return {}
        rc, out, _ = self.env.run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                                   "ifname", self.iface, "--rescan", "no"], 15)
        seen = {}
        if rc != 0:
            return seen
        for line in out.splitlines():
            f = split_terse(line)
            if len(f) < 3 or not f[0]:
                continue
            try:
                signal = int(f[1])
            except ValueError:
                signal = 0
            if signal >= seen.get(f[0], (-1, ""))[0]:
                seen[f[0]] = (signal, f[2])
        if seen:
            self.scan, self.scan_at = seen, now
        return seen

    def observe(self, now, fsm_state="boot"):
        o = Obs(now)
        rc, out, _ = self.env.run(["nmcli", "-t", "-f",
                                   "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CON-UUID,"
                                   "WIRED-PROPERTIES.CARRIER,IP4.ADDRESS,IP6.ADDRESS", "device", "show"], 15)
        if rc != 0:
            if not self.nm_down:
                self.log("NetworkManager does not answer (nmcli: exit status %d)" % rc)
            self.nm_down = True
            o.wifi_present = False
            o.saved = self.saved
            return self._job(o)
        if self.nm_down:
            self.log("NetworkManager answers again")
            self.nm_down = False
        wifi = None
        lan = []
        for d in parse_show(out):
            kind, st = d.get("GENERAL.TYPE", ""), state_number(d.get("GENERAL.STATE", ""))
            external = "externally" in d.get("GENERAL.STATE", "")
            addrs = d.get("IP4.ADDRESS", []) + d.get("IP6.ADDRESS", [])
            dev = d.get("GENERAL.DEVICE", "")
            if (kind in LAN_TYPES and st == 100 and not external and d.get("GENERAL.CON-UUID", "") != self.ident["uuid"]
                    and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", dev)):
                lan += [(dev, a) for a in lan_addresses(addrs)]
            if kind == "wifi" and wifi is None:
                wifi = (d, st, addrs)
            elif kind in UPLINK_TYPES and not external:
                if kind in ("ethernet", "veth") and (st >= 30 or d.get("WIRED-PROPERTIES.CARRIER") == "on"):
                    o.eth_link = True
                if 40 <= st <= 90:
                    o.eth_busy = True
                if st == 100 and usable_address(addrs):
                    o.eth_usable = True
        self.lan = sorted(set(lan))
        o.wifi_present = self.wifi_on = False
        if wifi is not None:
            d, st, addrs = wifi
            self.iface = d.get("GENERAL.DEVICE", "") or self.iface
            if st == 20 and (self.radio_at is None or now - self.radio_at >= 30):
                # Raspberry Pi OS keeps the radio blocked until somebody says which
                # country it is in. The setup network is on a 2.4 GHz channel that is
                # allowed everywhere; the country can be given on the setup pages.
                self.radio_at = now
                self.env.run(["nmcli", "radio", "wifi", "on"], 15)
            o.wifi_present = st >= 30
            uuid = d.get("GENERAL.CON-UUID", "")
            if uuid == self.ident["uuid"]:
                o.ap_up = st == 100
            else:
                o.wifi_uuid = uuid if st >= 40 else ""
                o.wifi_busy = 40 <= st <= 90
                self.wifi_on = st == 100
                o.wifi_usable = st == 100 and usable_address(addrs)
        if self.saved_at is None or fsm_state != "online" or now - self.saved_at >= 30:
            self._load_saved()
            self.saved_at = now
        o.saved = self.saved
        if o.wifi_present and not o.ap_up and fsm_state != "online":
            seen = self._load_scan(now)
            o.visible = {ssid: v[0] for ssid, v in seen.items()}
            if not seen and self.scan_at is not None and now - self.scan_at <= SCAN_FRESH:
                seen = self.scan                # between two looks: what was there a moment ago
            o.recent = {ssid: v[0] for ssid, v in seen.items()}
        if o.ap_up and self.iface:
            rc, out, _ = self.env.run(["iw", "dev", self.iface, "station", "dump"], 10)
            o.clients = len(re.findall(r"(?m)^Station ", out)) if rc == 0 else 0
        if self.portal_seen is not None:
            o.portal_idle = max(0.0, now - self.portal_seen)
        return self._job(o)

    def _job(self, o):
        if self.job and self.join_result is None:
            r = self.job[1].done()
            if r is not None:
                rc, out, err = r
                self.join_result = (rc, "" if rc == 0 else join_reason(rc, err or out))
                self.job = None
        if self.join_result is not None:
            o.join_rc, o.join_why = self.join_result
        return o

    # ---- acting --------------------------------------------------------------------------------

    def apply(self, d, o):
        if d.ap:
            if not o.ap_up:
                self._ap_start(o.now)
            else:
                self._ap_check()
        elif o.ap_up or self.aux:
            self._ap_stop()
        for a in d.actions:
            if a[0] == "scan":
                if self.iface:
                    self.env.run(["nmcli", "device", "wifi", "rescan", "ifname", self.iface], 15)
            elif a[0] == "up":
                self._join_stop()
                self.join_result = None
                self.job = (a[1], self.env.spawn(["nmcli", "--wait", str(self.cfg["join_timeout"]),
                                                  "connection", "up", "uuid", a[1]]))
            elif a[0] == "cancel":
                self._join_stop()
            elif a[0] == "forget":
                self.wifi_forget(a[1], quiet=True)
            elif a[0] == "verified":
                profiles = self.profiles()
                p = profiles.setdefault(a[1], {"ours": False, "keep": True})
                p["verified"] = True
                self._save_profiles(profiles)
                self._load_saved()
            elif a[0] == "error":
                self.state.set("last_error", {"ssid": clean(a[2], 64), "why": clean(a[3], 240)})
            elif a[0] == "clear_error":
                self.state.set("last_error", None)
        self.name_sync()
        self._lan_sync(o.now)

    # ---- the pages on the normal network -------------------------------------------------------

    def hostname(self):
        name = read_text(self.env.p("/etc/hostname"), 256).strip().lower()
        return name if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name) else ""

    def front(self):
        """The HTTPS frontend these pages answer behind, on a port of the unit's own loopback: {"host": the one name they answer for
        there, "" for none, "port", "by": "conf" (named by hand in setup.conf, which comes first) or "page" (private HTTPS, switched
        on on the System page: tailhttps.py) or ""}."""
        host, by = self.cfg["https_frontend_host"], "conf"
        if not host:
            host, by = self.state.get("https_front"), "page"
        if not self.cfg["lan_portal"] or not config.is_full_name(host):
            host = by = ""
        return {"host": host, "port": self.cfg["https_frontend_port"], "by": by}

    def set_front(self, host, now):
        """The name the pages answer for behind private HTTPS, "" for none; what it was. The pages read it at once."""
        if not self.cfg["lan_portal"]:
            raise Refused("The pages are switched off on the normal network (lan_portal in setup.conf)")
        if self.cfg["https_frontend_host"]:
            raise Refused("setup.conf names one by hand (https_frontend_host)")
        if host and not config.is_full_name(host):
            raise Refused("Bad request: host")
        was = self.front()["host"]
        self.state.set("https_front", host)
        self._lan_sync(now)
        return was

    def geocoder(self):
        """The address service the pages' service may ask, and who chose it: (what lookup.provider() takes, or "" for none; "conf"
        when setup.conf names it or says off, which comes first and which the pages cannot change; "page" when whoever is signed
        in switched OpenStreetMap's public service on on the Links tab, having been told what that means; "" for nobody)."""
        want = self.cfg.get("geocoder_url") or ""
        if want == lookup.OFF_WORD:
            return "", "conf"
        if want:
            return want, "conf"
        if self.state.get("osm_lookup") is True:
            return lookup.OSM_WORD, "page"
        return "", ""

    def set_osm_lookup(self, on, now):
        """OpenStreetMap's public service for the Links tab, switched on (with the yes of who asked: the portal and the controller
        saw to that) or off. Nothing is asked of it here, nor when it is switched on: only when somebody presses Look up.
        Whether anything changed."""
        if self.geocoder()[1] == "conf":
            raise Refused("This unit's setup.conf says which address lookup it has (geocoder_url): the page cannot change that")
        was = self.state.get("osm_lookup") is True
        if was == on:
            return False
        self.state.set("osm_lookup", on)
        self._lan_sync(now)
        return True

    def lan_conf(self):
        """What smartspot-portal --lan reads: this unit's name, where to listen, the address service it may ask and who chose it."""
        front, (geocoder, by) = self.front(), self.geocoder()
        return "hostname=%s\n%s%s%s%s" % (self.hostname(), "".join("listen=%s %s\n" % x for x in self.lan),
                                         "front=%d %s\n" % (front["port"], front["host"]) if front["host"] else "",
                                         "geocoder=%s\n" % geocoder if geocoder else "", "geocoder_by=%s\n" % by if by else "")

    def _lan_sync(self, now):
        if not self.cfg["lan_portal"]:
            if self.lan_written is not None or self.lan_checked is None:
                self._lan_stop()
                self.lan_checked = now
            return
        if self.nm_down and self.lan_written is not None:
            return                          # NetworkManager is away: what was there stays
        text = self.lan_conf()
        if text != self.lan_written:
            try:
                write_file(self.env.run_dir + "/lan.conf", text, 0o644)
            except OSError as e:
                self.log("could not write lan.conf: %s" % e)
                return
            if (self.lan_written or "").count("listen=") != text.count("listen="):
                self.log("the pages on the normal network: %s" % (", ".join(
                    "%s on %s" % (a.split("/")[0], i) for i, a in self.lan) or "no address to listen on"))
            self.lan_written = text
        if self.lan_checked is None or now - self.lan_checked >= LAN_CHECK or now < self.lan_checked:
            self.lan_checked = now
            _, out, _ = self.env.systemctl("is-active", LAN_UNIT, timeout=10)
            if out.strip() not in ("active", "activating"):
                rc, _, err = self.env.systemctl("start", LAN_UNIT)
                if rc != 0:
                    self.log("%s did not start: %s" % (LAN_UNIT, clean(err.strip().splitlines()[-1] if err.strip() else rc, 160)))

    def _lan_stop(self):
        self.env.systemctl("stop", LAN_UNIT)
        try:
            os.remove(self.env.run_dir + "/lan.conf")
        except OSError:
            pass
        self.lan_written = None

    def _code_banner(self):
        """On a screen, when there is one: where the pages are and this unit's setup code."""
        d = self.env.p("/run/issue.d")
        path = d + "/smartspot-code.issue"
        try:
            if self.cfg["lan_portal"]:
                os.makedirs(d, mode=0o755, exist_ok=True)
                write_file(path, "\nSmartSPOT setup on your network: http://%s.local/ (or the address the router gave)\n"
                           "  setup code %s\n\n" % (self.hostname() or "smartspot", self.claim), 0o600)
            elif os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    def claim_matches(self, text):
        """Is this the setup code? One this unit made is taken with or without its dashes, in any case."""
        if not isinstance(text, str) or not self.claim:
            return False
        text = text.strip()
        if re.fullmatch(CLAIM_FORM, self.claim):
            return hmac.compare_digest(claim_plain(text).encode(), claim_plain(self.claim).encode())
        return hmac.compare_digest(text.encode(), self.claim.encode())

    def set_claim(self, text):
        """The operator's own setup code, or a new one made here ('')."""
        code = validate.setup_code(text) if text else new_secret()
        self.state.set("claim", code)
        self.claim = code
        self.write_discovery()
        self._code_banner()
        return code

    def _join_stop(self):
        if self.job:
            self.job[1].stop()
            self.job = None

    # ---- the setup network ---------------------------------------------------------------------

    def _ap_path(self):
        return self.env.nm_conn_dir + "/" + AP_ID + ".nmconnection"

    def nft_rules(self):
        ports = "53, 80" + (", 22" if self.cfg["ap_ssh"] else "")
        ip = config.ap_network(self.cfg)[0]
        return "\n".join([
            "table inet %s" % NFT_TABLE,
            "delete table inet %s" % NFT_TABLE,
            "table inet %s {" % NFT_TABLE,
            "  chain input {",
            "    type filter hook input priority -10; policy accept;",
            '    iifname "%s" jump from_setup' % self.iface,
            # the setup address is only there for the setup network: a machine on the cable
            # that has a route to it gets no answer from anything that listens on it
            '    iifname != { "%s", "lo" } ip daddr %s drop' % (self.iface, ip),
            "  }",
            "  chain from_setup {",
            "    ct state established,related accept",
            "    udp dport { 53, 67 } accept",
            "    tcp dport { %s } accept" % ports,
            "    icmp type echo-request accept",
            "    meta l4proto tcp reject with tcp reset",
            "    reject",
            "  }",
            "  chain forward {",
            "    type filter hook forward priority -10; policy accept;",
            '    iifname "%s" drop' % self.iface,
            '    oifname "%s" drop' % self.iface,
            "  }",
            "}", ""])

    def dnsmasq_conf(self):
        ip, _, mask, first, last = config.ap_network(self.cfg)
        return "\n".join([
            "# written by smartspot-setup for its setup network; gone when that is",
            "interface=" + self.iface, "bind-interfaces", "listen-address=" + ip, "except-interface=lo",
            "no-resolv", "no-hosts", "no-poll",
            "address=/#/" + ip,                 # every name is this unit: the setup pages
            "dhcp-range=%s,%s,%s,10m" % (first, last, mask),
            "dhcp-option=option:router," + ip,
            "dhcp-option=option:dns-server," + ip,
            "dhcp-authoritative",
            "dhcp-leasefile=" + self.env.run_dir + "/dnsmasq.leases",
            "pid-file=", ""])

    def _ap_start(self, now):
        if now < self.ap_next or not self.iface:
            return
        why = self._ap_start_steps()
        if why:
            self.ap_fail += 1
            delay = min(300, 10 * 2 ** min(self.ap_fail - 1, 5))
            self.ap_next = now + delay
            self.ap_error = why
            self.log("the setup network did not start: %s; again in %d s" % (why, delay))
            self._ap_stop(force=True)
        else:
            self.ap_fail, self.ap_next, self.ap_error = 0, 0.0, ""
            self.log("the setup network %s is up on %s" % (self.ident["ssid"], self.iface))

    def _ap_start_steps(self):
        env = self.env
        self.aux = True
        want = ap_keyfile(self.ident, self.cfg)
        if read_text(self._ap_path()) != want:
            os.makedirs(env.nm_conn_dir, mode=0o700, exist_ok=True)
            write_file(self._ap_path(), want, 0o600)
            if env.run(["nmcli", "connection", "load", self._ap_path()], 20)[0] != 0:
                env.run(["nmcli", "connection", "reload"], 20)
        # The filter first: the setup network is never up without it.
        rc, _, err = env.run(["nft", "-f", "-"], 20, data=self.nft_rules().encode())
        if rc != 0:
            return "the packet filter could not be set (nft: %s)" % clean(err.strip().splitlines()[-1] if err.strip() else rc, 160)
        rc, out, err = env.run(["nmcli", "--wait", "30", "connection", "up", "uuid", self.ident["uuid"],
                                "ifname", self.iface], 45)
        if rc != 0:
            text = (err or out).strip().splitlines()
            return "NetworkManager: " + clean(text[-1] if text else "exit status %d" % rc, 200)
        ip = config.ap_network(self.cfg)[0]
        write_file(env.run_dir + "/dnsmasq.conf", self.dnsmasq_conf(), 0o644)
        write_file(env.run_dir + "/portal.conf", "address=%s\niface=%s\n" % (ip, self.iface), 0o644)
        for unit in (DNS_UNIT, PORTAL_UNIT):
            rc, _, err = env.systemctl("restart", unit)
            if rc != 0:
                return "%s did not start: %s" % (unit, clean(err.strip().splitlines()[-1] if err.strip() else rc, 160))
        self._banner(True)
        return ""

    def _ap_check(self):
        """The setup network is up: so are what belongs to it."""
        rc, out, _ = self.env.systemctl("is-active", DNS_UNIT, PORTAL_UNIT, timeout=10)
        states = out.split()
        for unit, st in zip((DNS_UNIT, PORTAL_UNIT), states + ["unknown", "unknown"]):
            if st not in ("active", "activating"):
                self.log("%s is %s: starting it" % (unit, st))
                self.env.systemctl("restart", unit)
        if self.env.run(["nft", "list", "table", "inet", NFT_TABLE], 10)[0] != 0:
            self.log("the packet filter of the setup network is gone: taking the setup network down")
            self._ap_stop(force=True)

    def _ap_stop(self, force=False):
        env = self.env
        env.systemctl("stop", PORTAL_UNIT, DNS_UNIT)
        if self.ident:
            rc, out, _ = env.run(["nmcli", "-t", "-f", "UUID", "connection", "show", "--active"], 15)
            if force or rc != 0 or self.ident["uuid"] in out:
                env.run(["nmcli", "--wait", "10", "connection", "down", "uuid", self.ident["uuid"]], 20)
        env.run(["nft", "delete", "table", "inet", NFT_TABLE], 10)
        for name in ("dnsmasq.conf", "dnsmasq.leases", "portal.conf"):
            try:
                os.remove(env.run_dir + "/" + name)
            except OSError:
                pass
        self._banner(False)
        self.portal_seen = None
        self.aux = False

    def _banner(self, up):
        """On a screen, when there is one: the same as in the file on the boot partition."""
        d = self.env.p("/run/issue.d")
        path = d + "/smartspot-setup.issue"
        try:
            if up:
                os.makedirs(d, mode=0o755, exist_ok=True)
                ip = config.ap_network(self.cfg)[0]
                write_file(path, "\nSmartSPOT setup: join the Wi-Fi network %s\n  passphrase %s\n  then open http://%s/\n\n"
                           % (self.ident["ssid"], self.ident["psk"], ip), 0o600)
            elif os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    # ---- the file on the boot partition --------------------------------------------------------

    def discovery_text(self):
        ip = config.ap_network(self.cfg)[0]
        on = self.cfg["setup_ap"] and self.state.get("setup_ap", True) is not False
        lines = [
            "SmartSPOT setup",
            "===============",
            "",
            "This file is written by the unit itself. It is on the small partition of the",
            "SD card that every computer can read, so that the unit can be set up without",
            "a screen or a keyboard.",
            "",
        ]
        if on:
            lines += [
                "When the unit has no network (no cable that gives it an address, and no Wi-Fi",
                "network it knows), it starts a Wi-Fi network of its own, about a minute after",
                "it was switched on:",
                "",
                "    Wi-Fi network : " + self.ident["ssid"],
                "    Passphrase    : " + self.ident["psk"],
                "    Then open     : http://%s/" % ip,
                "",
                "Most phones and laptops open that page by themselves (\"sign in to network\").",
                "There you give it your Wi-Fi network, your callsign and an SSH key. As soon as",
                "it is on a normal network, its own network is switched off again.",
                "",
                "The passphrase was made by this unit at its first start. No other unit has",
                "the same one, and it is not in the image. `sudo smartspot-helper setup-passphrase`",
                "changes it.",
            ]
        else:
            lines += ["The setup network of this unit is switched off (setup_ap). It never starts",
                      "a Wi-Fi network of its own: it is reached over its network cable."]
        if self.cfg["lan_portal"]:
            lines += [
                "",
                "When the unit is on your network (a cable, or a Wi-Fi network it has joined),",
                "the same pages are there, behind this unit's own setup code:",
                "",
                "    Open          : http://%s.local/   (or http:// and the address your" % (self.hostname() or "smartspot"),
                "                    router gave the unit)",
                "    Setup code    : " + self.claim,
                "",
                "The setup code was made by this unit at its first start, like the passphrase",
                "above; no other unit has the same one. `sudo smartspot-helper setup-code --new`",
                "makes another, and the pages can set one of your own. The pages are plain",
                "HTTP: they answer on your own local network only, never over the internet",
                "or a VPN.",
            ]
        lines += [
            "",
            "Writing this file does not switch the unit off: it goes on running. Take its",
            "power away, or the card out, only after it was shut down, never while it runs:",
            "",
            "  - Shut down... on the setup page, on your own network or on the setup",
            "    network. As long as nobody has set the unit up, it asks for no setup code:",
            "    only whether you are sure, Yes or No, and nothing is done before the Yes.",
            "    Once the unit has been set up, it asks for the setup code first.",
            "  - Or, signed in, Shut down on the System page; or a keyboard and screen.",
            "",
            "After the Yes, wait half a minute before you take the power away. Then this",
            "file can be read on any computer, with the setup code in it.",
            "",
            "Without the setup network: put a file smartspot-setup.txt next to this one,",
            "before the unit starts (smartspot-setup.example.txt says what goes in it).",
            "",
            "The manual: image/README.md in the SmartSPOT source, /usr/share/doc/smartspot on the unit.",
            "",
        ]
        return "\r\n".join(lines)

    def write_discovery(self):
        self.named = self.hostname()
        fw = self.env.fw_dir
        if not fw:
            return
        text = self.discovery_text()
        path = fw + "/" + DISCOVERY
        try:
            if read_text(path) != text:
                write_fat(path, text)
        except OSError as e:
            self.log("could not write %s on the boot partition: %s" % (DISCOVERY, e))

    # ---- settings ------------------------------------------------------------------------------

    def networks(self):
        """The Wi-Fi networks last seen, strongest first, for the setup pages."""
        out = [{"ssid": ssid, "signal": v[0], "security": v[1]} for ssid, v in self.scan.items()]
        out.sort(key=lambda n: (-n["signal"], n["ssid"]))
        return out[:40]

    def wifi_add(self, ssid_text, psk_text, hidden=False, keep=False):
        """Keep a Wi-Fi network: (uuid, ssid). The passphrase goes into the key file and nowhere else."""
        raw = validate.ssid(ssid_text)
        security = self.scan.get(ssid_text, (0, None))[1]
        if security is not None and ("802.1X" in security or "WEP" in security):
            raise Refused("That network asks for a user name or uses WEP: the setup pages cannot join it")
        psk = validate.passphrase(psk_text) if psk_text else ""
        if not psk and security:
            raise Refused("That network asks for a passphrase")
        if psk and security == "":
            raise Refused("That network is an open one: leave the passphrase empty")
        sae = bool(security) and "WPA3" in security and "WPA2" not in security and "WPA1" not in security
        profiles = self.profiles()
        mine = [u for u, p in profiles.items() if p.get("ours")]
        same = [u for u in mine if profiles[u].get("ssid") == ssid_text]
        if not same and len(mine) >= MAX_NETWORKS:
            raise Refused("%d Wi-Fi networks at most: forget one first" % MAX_NETWORKS)
        uuid = same[0] if same else new_uuid()
        self._wifi_write(uuid, raw, psk, hidden, sae, keep, False, same[1:])
        self._load_saved()
        return uuid, ssid_text

    def _wifi_write(self, uuid, raw, psk, hidden, sae, keep, verified, instead_of=()):
        """One network of these pages: its key file, what the state says of it, and NetworkManager is told."""
        os.makedirs(self.env.nm_conn_dir, mode=0o700, exist_ok=True)
        path = self.env.nm_conn_dir + "/smartspot-wifi-%s.nmconnection" % uuid[:8]
        write_file(path, station_keyfile(uuid, raw, psk, hidden, sae), 0o600)
        for other in instead_of:
            self.wifi_forget(other, quiet=True)
        profiles = self.profiles()
        profiles[uuid] = {"ssid": raw.decode("utf-8"), "ours": True, "keep": bool(keep), "hidden": bool(hidden),
                          "verified": bool(verified), "file": os.path.basename(path)}
        self._save_profiles(profiles)
        if self.env.run(["nmcli", "connection", "load", path], 20)[0] != 0:
            self.env.run(["nmcli", "connection", "reload"], 20)

    def kept(self):
        """[(uuid, network)] for a backup (backup.py): the networks that were given on these pages or in smartspot-setup.txt, by
        name, each with its passphrase. Not one that was set up another way, nor one whose key file somebody has changed since:
        those are not this program's, and it could not write them as they are."""
        out = []
        for uuid, p in self.profiles().items():
            if not p.get("ours") or not re.fullmatch(KEYFILE, p.get("file") or ""):
                continue
            got = station_of(read_text(self.env.nm_conn_dir + "/" + p["file"], 4096))
            if got and got[0] == p.get("ssid", "").encode("utf-8"):
                out.append((uuid, {"ssid": p["ssid"], "passphrase": got[1], "security": "open" if not got[1] else "sae" if got[3] else "wpa",
                                   "hidden": got[2], "keep": bool(p.get("keep")), "joined": bool(p.get("verified"))}))
        return sorted(out, key=lambda x: x[1]["ssid"])

    def wifi_news(self, want, used):
        """What it takes to have the networks of a backup, as kept() gives them, and no other ones of that kind: ([(uuid or "",
        network) to write], [(uuid, network) to forget], [networks that stay as they are although the backup has them otherwise or
        not at all]). Those last ones are in use (used: their uuids), and without the one it is on the unit could not be reached; or
        somebody changed them by hand here (kept())."""
        have, put, stay = {n["ssid"]: (uuid, n) for uuid, n in self.kept()}, [], []
        by_hand = {p.get("ssid") for p in self.profiles().values() if p.get("ours")} - set(have)
        for n in want:
            uuid, old = have.pop(n["ssid"], ("", {}))
            same = all(n[k] == old.get(k) for k in ("passphrase", "security", "hidden"))
            if uuid and uuid in used or n["ssid"] in by_hand:
                stay += [] if same else [n]
                continue
            n = dict(n, joined=n["joined"] or same and old["joined"])       # that it was joined here once stays so
            if n != old:
                put.append((uuid, n))
        stay += [n for uuid, n in have.values() if uuid in used]
        return put, [(uuid, n) for uuid, n in have.values() if uuid not in used], stay

    def wifi_change(self, put, drop):
        """The two lists of wifi_news(), done: first what comes, so that there is no moment without a network the unit knows."""
        for uuid, n in put:
            self._wifi_write(uuid or new_uuid(), validate.ssid(n["ssid"]), n["passphrase"], n["hidden"], n["security"] == "sae", n["keep"], n["joined"])
        for uuid, _ in drop:
            self.wifi_forget(uuid)
        self._load_saved()

    def wifi_forget(self, uuid, quiet=False):
        if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid or ""):
            raise Refused("That is not a network of this unit")
        if self.ident and uuid == self.ident["uuid"]:
            raise Refused("That is the setup network itself")
        profiles = self.profiles()
        p = profiles.pop(uuid, None)
        known = [s for s in self.saved if s["uuid"] == uuid]
        if p is None and not quiet and not known:
            raise Refused("That network is not there any more")
        if not quiet:
            # Forgotten by hand: what went wrong with it is no news any more. (quiet: the unit itself
            # drops a network it could not join, and then the reason is exactly what is to be told.)
            err = self.state.get("last_error")
            if isinstance(err, dict) and err.get("ssid") in [x.get("ssid") for x in known + ([p] if p else [])]:
                self.state.set("last_error", None)
        self.env.run(["nmcli", "connection", "delete", "uuid", uuid], 20)
        if p and p.get("file") and re.fullmatch(KEYFILE, p["file"]):
            try:
                os.remove(self.env.nm_conn_dir + "/" + p["file"])
            except OSError:
                pass
        self._save_profiles(profiles)
        self._load_saved()

    def country_code(self, text):
        """The two letters of a country, "" for none; Refused when there is no such one."""
        cc = validate.country(text)
        tab = read_text(self.env.p("/usr/share/zoneinfo/iso3166.tab"), 65536) if cc else ""
        if tab and not re.search(r"(?m)^%s\t" % cc, tab):
            raise Refused("%s is not a country code" % cc)
        return cc

    def set_country(self, text):
        """The country the radio is in: which channels it may use, and how loud."""
        cc = self.country_code(text)
        if cc in ("", self.state.get("country")):
            return cc
        # The way Raspberry Pi OS does it: kernel command line, the radio now, and unblocked.
        rc, _, err = self.env.run(["raspi-config", "nonint", "do_wifi_country", cc], 60)
        if rc == 127:
            rc, _, err = self.env.run(["iw", "reg", "set", cc], 15)
        if rc != 0:
            raise Refused("The country could not be set: " + clean(err.strip() or "exit status %d" % rc, 160))
        self.state.set("country", cc)
        return cc

    def set_ap_passphrase(self, text):
        """The operator's own passphrase for the setup network, or a new one made here ('')."""
        psk = validate.setup_passphrase(text) if text else new_secret()
        ident = dict(self.ident)
        ident["psk"] = psk
        self.state.set("ap", ident)
        self.ident = ident
        self.write_discovery()
        return psk

    def touch_portal(self, now):
        self.portal_seen = now
