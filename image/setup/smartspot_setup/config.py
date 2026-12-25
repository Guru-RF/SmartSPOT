# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""/etc/smartspot-setup/setup.conf: how patient the unit is, and what its setup
network looks like. Every value has a default and bounds; a value outside them
is not used and the default stays (said in the log, never fatal: a typing
mistake in this file must not take the unit off the network).

    key = value          # one on a line; '#' starts a comment
"""
import ipaddress
import re

from . import fsm, lookup
from .store import read_text

# name: (default, lowest, highest), all in seconds
TIMERS = {
    "boot_grace": (fsm.DEFAULTS["boot_grace"], 10, 600),
    "boot_grace_min": (fsm.DEFAULTS["boot_grace_min"], 5, 600),
    "boot_grace_max": (fsm.DEFAULTS["boot_grace_max"], 10, 1200),
    "loss_hold": (fsm.DEFAULTS["loss_hold"], 20, 3600),
    "settle": (fsm.DEFAULTS["settle"], 3, 300),
    "join_timeout": (fsm.DEFAULTS["join_timeout"], 20, 300),
    "scan_wait": (fsm.DEFAULTS["scan_wait"], 4, 60),
    "retry_defer_max": (fsm.DEFAULTS["retry_defer_max"], 0, 86400),
    "portal_quiet": (fsm.DEFAULTS["portal_quiet"], 0, 3600),
    "tick": (3, 1, 30),
}

DEFAULTS = {
    "setup_ap": True,                       # no: never start the setup network
    "ap_ssid_prefix": "SmartSPOT-Setup",    # the unit adds -XXXX, the end of its serial number
    "ap_address": "192.168.249.1/24",       # the unit on its setup network
    "ap_channel": 6,                        # 2.4 GHz, 1..11: allowed everywhere
    "ap_ssh": True,                         # SSH (keys only) reachable on the setup network
    "lan_portal": True,                     # the pages on the normal network too, behind the setup code
    "retry_delays": fsm.DEFAULTS["retry_delays"],
    "https_frontend_host": "",              # the unit's name behind an HTTPS frontend of the owner's (Tailscale Serve); "": none
    "https_frontend_port": 8443,            # the loopback port the pages listen on for that frontend
    "geocoder_url": "",                     # the owner's address service, the word for OpenStreetMap's public one, or "off" (lookup.py);
                                            # "": none by hand, and the Links tab may switch the public one on (netctl.geocoder())
}


def is_full_name(val):
    """Is this one full DNS name in small letters, as in smartspot.example.ts.net? (No address, and no port.)"""
    return (isinstance(val, str) and len(val) <= 253 and not re.fullmatch(r"[0-9.]+", val)
            and re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+", val) is not None)


def load(env, log=lambda text: None):
    cfg = {name: spec[0] for name, spec in TIMERS.items()}
    cfg.update(DEFAULTS)
    for n, line in enumerate(read_text(env.conf_dir + "/setup.conf", 65536).splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"([a-z_]+)\s*=\s*(.*)", line)
        if not m:
            log("setup.conf line %d: not 'key = value', skipped" % n)
            continue
        key, val = m.group(1), m.group(2).strip()
        try:
            if key in TIMERS:
                lo, hi = TIMERS[key][1:]
                v = int(val)
                if not lo <= v <= hi:
                    raise ValueError("%d..%d" % (lo, hi))
                cfg[key] = v
            elif key in ("setup_ap", "ap_ssh", "lan_portal"):
                if val.lower() not in ("yes", "no", "on", "off", "true", "false", "1", "0"):
                    raise ValueError("yes or no")
                cfg[key] = val.lower() in ("yes", "on", "true", "1")
            elif key == "ap_ssid_prefix":
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,22}", val):
                    raise ValueError("letters, digits, space, '_' and '-', 23 at most")
                cfg[key] = val
            elif key == "ap_address":
                net = ipaddress.ip_interface(val)
                if net.version != 4 or not net.ip.is_private or not 24 <= net.network.prefixlen <= 28:
                    raise ValueError("a private IPv4 address with a prefix of /24 to /28")
                host = int(net.ip) - int(net.network.network_address)
                if host != 1:
                    raise ValueError("the first address of its network, as in 192.168.249.1/24")
                cfg[key] = str(net)
            elif key == "ap_channel":
                v = int(val)
                if not 1 <= v <= 11:
                    raise ValueError("1..11")
                cfg[key] = v
            elif key == "https_frontend_host":
                if val and not is_full_name(val):
                    raise ValueError("one full DNS name in small letters, as in smartspot.example.ts.net")
                cfg[key] = val
            elif key == "https_frontend_port":
                v = int(val)
                if not 1024 <= v <= 65535:
                    raise ValueError("1024..65535")
                cfg[key] = v
            elif key == "geocoder_url":
                if cfg[key] == lookup.OSM_WORD:     # OpenStreetMap's public service is never what is left when a later line says something else
                    cfg[key] = ""
                if val == lookup.OFF_WORD:          # no address lookup, whatever a line above says, and the pages offer none
                    cfg[key] = val
                    continue
                if val:
                    try:
                        lookup.provider(val)
                    except ValueError as e:     # without the value: somebody may have put a password in it
                        log("setup.conf line %d: geocoder_url is not used (%s); there is no address lookup" % (n, e))
                        continue
                    if val == lookup.OSM_WORD and cfg[key]:
                        log("setup.conf line %d: geocoder_url = %s is not used: a line above it %s, and that stays" % (
                            n, val, "switches the address lookup off" if cfg[key] == lookup.OFF_WORD else "names a service of your own"))
                        continue
                cfg[key] = val
            elif key == "retry_delays":
                v = tuple(int(x) for x in val.replace(",", " ").split())
                if not v or len(v) > 12 or any(not 30 <= x <= 86400 for x in v):
                    raise ValueError("up to 12 numbers of 30..86400")
                cfg[key] = v
            else:
                log("setup.conf line %d: '%s' is not a setting, skipped" % (n, key))
        except ValueError as e:
            log("setup.conf line %d: %s = %s is not used (%s); the default stays" % (n, key, val[:40], e))
    # The three boot times in the order they mean.
    cfg["boot_grace_min"] = min(cfg["boot_grace_min"], cfg["boot_grace"])
    cfg["boot_grace_max"] = max(cfg["boot_grace_max"], cfg["boot_grace"])
    return cfg


def ap_network(cfg):
    """(address, prefix length, netmask, first lease, last lease) of the setup network."""
    net = ipaddress.ip_interface(cfg["ap_address"])
    hosts = list(net.network.hosts())
    first = hosts[min(9, len(hosts) - 2)]
    last = hosts[-2] if len(hosts) > 12 else hosts[-1]
    return str(net.ip), net.network.prefixlen, str(net.network.netmask), str(first), str(last)
