# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What System → This unit shows of the unit's own ways onto a network: its cable
(Ethernet) and Wi-Fi interfaces, whether each is connected, its addresses, and which
one is the way out (the uplink) when that is known.

It is asked of the controller ("netinfo") by the pages, and only for a page that
shows it: the System page of who is signed in, on the normal network or through the
owner's HTTPS frontend, and the page of the setup network (who is there has that
network's own passphrase). Never for the dashboard, its Monitor, or anybody who is
not signed in; nothing of it is written to a log.

Where it comes from, all of it there already and asked without changing anything:

  NetworkManager's own view of its devices: `nmcli -t -f FIELDS device show`. The
      kind, the state, the cable's carrier, the addresses, and the routes. The way
      out is the device of the default route with the lowest metric (IPv4 first,
      IPv6 when there is no IPv4 one); when two are as good, or there is none, it is
      not known. The gateway itself is not shown.
  the Wi-Fi network the radio is associated with: the row marked ACTIVE of
      `nmcli -t -f ACTIVE,SSID,SIGNAL device wifi list ifname <dev> --rescan no`. That
      is the list NetworkManager has already (nothing is scanned for this), and the
      name there is the network's own (SSID), not that of the saved profile. No such
      row: the name and the signal are not known.
  the link speed and duplex of a cable that has a carrier: /sys/class/net/<dev>/speed
      and duplex, as the driver reports them. Not reported, or nonsense: not shown.

Only interfaces of the kinds in KINDS are told (a tunnel such as the tailnet's, a
bridge, loopback are not: the tailnet has a section of its own). The unit's own
setup network on its Wi-Fi interface is told as that. Every text that comes from
elsewhere (a network's name above all) is cleaned here and escaped by the page.
"""
import ipaddress
import re

from . import netctl
from .validate import clean

FIELDS = ("GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CON-UUID,WIRED-PROPERTIES.CARRIER,"
          "IP4.ADDRESS,IP6.ADDRESS,IP4.ROUTE,IP6.ROUTE")
KINDS = {"ethernet": "ethernet", "veth": "ethernet", "wifi": "wifi"}      # "veth": a cable in the tests (test_system.py)
STATES = ((100, "connected"), (40, "connecting"), (30, "disconnected"), (20, "unavailable"), (10, "unmanaged"))
MAX_IFACES = 6                  # of each kind: more is a unit nobody built
MAX_ADDRESSES = 8               # of each family, on one interface
DEV = r"[A-Za-z0-9_.-]{1,15}"
SHARED = ipaddress.ip_network("100.64.0.0/10")


def scope(address):
    """What kind of address "a/len" is, for a person: lan, link-local, unique-local, global, shared, public;
    None for one that is not shown at all (loopback, unspecified, multicast, not an address)."""
    try:
        ip = ipaddress.ip_interface(address.strip()).ip
    except (ValueError, AttributeError):
        return None
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return None
    if ip.is_link_local:
        return "link-local"
    if ip.version == 4:
        if any(ip in n for n in netctl.LAN_V4):
            return "lan"
        return "shared" if ip in SHARED else "public"
    if ip in ipaddress.ip_network("fc00::/7"):
        return "unique-local"
    return "global" if ip in ipaddress.ip_network("2000::/3") else "other"


def _addresses(values):
    out = []
    for a in values or ():
        s = scope(a)
        if s is not None:
            out.append({"address": str(ipaddress.ip_interface(a.strip())), "scope": s})
    return out[:MAX_ADDRESSES]


NO_METRIC = 1 << 40             # a default route of which NetworkManager does not say the metric


def default_metric(routes, family):
    """The lowest metric of a default route of this family, in NetworkManager's words ("dst = 0.0.0.0/0, nh = 192.168.1.1,
    mt = 100"): None when there is none, NO_METRIC when there is one without a metric. What does not read so is no route."""
    best = None
    for r in routes or ():
        m = re.fullmatch(r"\s*dst = ([0-9A-Fa-f.:]{2,45}/[0-9]{1,3}), nh = [0-9A-Fa-f.:]{2,45}(?:, mt = ([0-9]{1,10}))?(?:, (?!mt\b)[^,]*)*",
                         r if isinstance(r, str) else "")
        if not m:
            continue
        try:
            dst = ipaddress.ip_network(m.group(1), strict=False)
        except ValueError:
            continue
        if dst.prefixlen == 0 and dst.version == family:
            metric = int(m.group(2)) if m.group(2) else NO_METRIC
            best = metric if best is None else min(best, metric)
    return best


def _state(number):
    for at, word in STATES:
        if number >= at:
            return word
    return "unknown"


def _sys(env, dev, name):
    try:
        with open(env.p("/sys/class/net/%s/%s" % (dev, name)), encoding="ascii", errors="replace") as f:
            return f.read(32).strip()
    except OSError:                 # no such file, or the driver does not say (EINVAL without a link)
        return ""


def _wire(env, dev):
    """Speed (Mb/s) and duplex of a cable with a carrier, as its driver says: None for each that it does not say."""
    speed, duplex = _sys(env, dev, "speed"), _sys(env, dev, "duplex")
    return (int(speed) if re.fullmatch(r"[1-9][0-9]{0,6}", speed) else None,
            duplex if duplex in ("full", "half") else None)


def _wifi(env, dev):
    """The network the radio is associated with now, from what NetworkManager has already: (SSID, signal %) or (None, None)."""
    rc, out, _ = env.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "ifname", dev, "--rescan", "no"], 10)
    if rc != 0:
        return None, None
    for line in out.splitlines():
        f = netctl.split_terse(line)
        if len(f) == 3 and f[0] == "yes":
            name = clean(f[1], 64)              # "": one that does not show its name (netctl.py's list leaves such out)
            signal = int(f[2]) if re.fullmatch(r"[0-9]{1,3}", f[2]) and int(f[2]) <= 100 else None
            return name, signal
    return None, None


def look(env, setup_uuid=""):
    """What there is now: {"ok": bool, "uplink": dev or "", "ifaces": [...]}. ok False: NetworkManager did not answer."""
    rc, out, _ = env.run(["nmcli", "-t", "-f", FIELDS, "device", "show"], 15)
    if rc != 0:
        return {"ok": False, "uplink": "", "ifaces": []}
    ifaces, best = [], {}
    count = dict.fromkeys(set(KINDS.values()), 0)
    for d in netctl.parse_show(out):
        dev, kind = d.get("GENERAL.DEVICE", ""), KINDS.get(d.get("GENERAL.TYPE", ""))
        if kind is None or not re.fullmatch(DEV, dev) or count[kind] >= MAX_IFACES:
            continue
        count[kind] += 1
        number = netctl.state_number(d.get("GENERAL.STATE", ""))
        connected = number == 100
        i = {"dev": dev, "kind": kind, "state": _state(number),
             "external": "externally" in d.get("GENERAL.STATE", ""),
             "setup": bool(setup_uuid) and d.get("GENERAL.CON-UUID", "") == setup_uuid,
             "ipv4": _addresses(d.get("IP4.ADDRESS")) if connected else [],
             "ipv6": _addresses(d.get("IP6.ADDRESS")) if connected else []}
        if kind == "ethernet":
            carrier = d.get("WIRED-PROPERTIES.CARRIER")
            i["carrier"] = True if carrier == "on" else False if carrier == "off" else None
            i["speed"], i["duplex"] = _wire(env, dev) if i["carrier"] else (None, None)
        else:
            i["ssid"], i["signal"] = _wifi(env, dev) if connected and not i["setup"] else (None, None)
        if connected and not i["setup"] and not i["external"]:
            for family in (4, 6):
                m = default_metric(d.get("IP%d.ROUTE" % family), family)
                if m is not None:
                    best.setdefault(family, []).append((m, dev))
        ifaces.append(i)
    uplink = ""
    for family in (4, 6):               # the way out: the one default route, or the one of the lowest metric; else not known
        if best.get(family):
            ranked = sorted(best[family])
            if len(ranked) == 1 or (all(m < NO_METRIC for m, _ in ranked) and ranked[0][0] < ranked[1][0]):
                uplink = ranked[0][1]
            break
    for i in ifaces:
        i["uplink"] = i["dev"] == uplink
    return {"ok": True, "uplink": uplink, "ifaces": ifaces}
