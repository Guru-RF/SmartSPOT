# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Settings left on the boot partition before the unit starts.

The small partition of the SD card is the one every computer can read and
write. A file smartspot-setup.txt there is read at the start
(smartspot-provision.service, before the network comes up) and its settings
are taken over, each by the same rules as on the setup pages:

    wifi_ssid = My network
    wifi_passphrase = ...
    wifi_country = BE
    wifi_hidden = no
    ssh_key = ssh-ed25519 AAAA... me@laptop          (more than one line may be there)
    callsign = ON0OWN-HS
    hostname = smartspot
    setup_passphrase = ...       (12 or more: your own passphrase for the setup network)
    setup_ap = yes               (no: this unit never starts a setup network)
    setup_code = ...             (12 or more: your own setup code for the pages on your network)

Then the file is taken away: what it said is overwritten where it lay, and a
smartspot-setup.done.txt says what was done with each line, without the
secrets. A card that is read by somebody else afterwards does not give the
Wi-Fi passphrase away that easily (flash memory keeps old data in places no
file system reaches; a card that held a secret is best treated as one).

Nothing here needs the network, and nothing here joins anything: Tailscale is
joined by the operator, on the unit, when it is online.

A card that has such a file is no card as the image made it any more, whatever
the file holds: before anything of it is done, the note that says so is taken
away for good (factory.py), with the lock that the controller holds from its
last look at that note until it gives a Shut down… that nobody gave a code for.
So that one is either given before this begins, or not at all.
"""
import os
import re

from . import factory, nodeconf, sshkeys, unitname, validate
from .netctl import Net
from .store import State, read_text, write_fat, write_file
from .validate import Refused, clean
from . import config

FILE = "smartspot-setup.txt"
DONE = "smartspot-setup.done.txt"
SECRET_KEYS = ("wifi_passphrase", "setup_passphrase", "setup_code")
KEYS = ("wifi_ssid", "wifi_passphrase", "wifi_country", "wifi_hidden", "ssh_key", "callsign", "hostname",
        "setup_passphrase", "setup_ap", "setup_code")
MAX_FILE = 64 * 1024
LOCK_WAIT = 60                  # seconds to wait for the controller's lock (factory.held): it holds it while it gives the command at most


def parse(text):
    """([(line number, key, value)], [what was wrong]). A value is what follows
    the first '=', without the white space around it; between double quotes it
    is taken as it stands (a passphrase that starts or ends with a space)."""
    items, wrong = [], []
    for n, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        s = line.strip().lstrip("﻿")
        if not s or s.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Za-z_]+)\s*=\s*(.*)", s)
        if not m:
            wrong.append("line %d: not 'key = value'" % n)
            continue
        key, val = m.group(1).lower(), m.group(2).rstrip()
        if len(val) >= 2 and val[0] == val[-1] == '"':
            val = val[1:-1]
        if key not in KEYS:
            wrong.append("line %d: '%s' is not a setting" % (n, clean(key, 32)))
            continue
        items.append((n, key, val))
    return items, wrong


def set_hostname(env, text, live=True):
    name = validate.hostname(text)
    old = unitname.current(env)
    write_file(env.p("/etc/hostname"), name + "\n", 0o644)
    # the old name where it was on the line of 127.0.1.1, and whatever else is on it kept (unitname.hosts_with)
    write_file(env.p("/etc/hosts"), unitname.hosts_with(read_text(env.p("/etc/hosts"), 65536), old, name), 0o644)
    if live:
        if env.run(["hostnamectl", "set-hostname", name], 20)[0] != 0:
            env.run(["hostname", name], 10)
    return name


def apply(env, text, log=lambda t: None):
    """Take the settings over. The report: one line for each thing, no secret in any."""
    items, report = parse(text)
    last = {}
    keys = []
    for n, key, val in items:
        if key == "ssh_key":
            keys.append((n, val))
        else:
            last[key] = (n, val)
    cfg = config.load(env, log)
    state = State(env)
    net = Net(env, state, cfg, log)

    def did(key, fn):
        if key not in last:
            return
        try:
            report.append("%s: %s" % (key, fn(last[key][1])))
        except Refused as e:
            report.append("%s (line %d): NOT done. %s" % (key, last[key][0], e))
        except OSError as e:
            report.append("%s (line %d): NOT done. %s" % (key, last[key][0], clean(e.strerror or e, 120)))

    did("hostname", lambda v: "set to " + set_hostname(env, v))
    did("setup_ap", lambda v: _setup_ap(state, v))
    # The setup network's identity is made here if it is not there yet, so that
    # a passphrase of the operator's own is the first one it ever has.
    net.start()
    did("setup_passphrase", lambda v: _setup_passphrase(net, v))
    did("setup_code", lambda v: _setup_code(net, v))
    did("wifi_country", lambda v: "set to " + (net.set_country(v) or "nothing"))
    if "wifi_ssid" in last:
        def wifi(v):
            hidden = validate.yesno(last["wifi_hidden"][1], "wifi_hidden") if "wifi_hidden" in last else False
            psk = last["wifi_passphrase"][1] if "wifi_passphrase" in last else ""
            # keep: it was given on purpose, and may be for another place than this bench
            _, ssid = net.wifi_add(v, psk, hidden, keep=True)
            return "the network '%s' is kept%s" % (clean(ssid, 64), "" if psk else " (open: no passphrase)")
        did("wifi_ssid", wifi)
    elif "wifi_passphrase" in last:
        report.append("wifi_passphrase (line %d): NOT done. There is no wifi_ssid to go with it" % last["wifi_passphrase"][0])
    for n, val in keys:
        try:
            key = sshkeys.add(env, val)
            report.append("ssh_key (line %d): added, %s %s" % (n, key["type"], key["fingerprint"]))
        except Refused as e:
            report.append("ssh_key (line %d): NOT done. %s" % (n, e))
        except OSError as e:
            report.append("ssh_key (line %d): NOT done. %s" % (n, clean(e.strerror or e, 120)))
    did("callsign", lambda v: "set to " + nodeconf.set_callsign(env, v))
    net.write_discovery()
    return report


def _setup_ap(state, v):
    on = validate.yesno(v, "setup_ap")
    state.set("setup_ap", on)
    return "the setup network is " + ("allowed" if on else "switched off")


def _setup_passphrase(net, v):
    net.set_ap_passphrase(validate.setup_passphrase(v))
    return "the setup network has your passphrase"


def _setup_code(net, v):
    net.set_claim(validate.setup_code(v))
    return "the pages on your network ask for your setup code"


def scrub(path):
    """Overwrite a file where it lies, then take it away."""
    try:
        size = os.path.getsize(path)
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
        try:
            os.write(fd, b"#" * size)
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
    try:
        os.remove(path)
    except OSError:
        pass


def run(env, log=lambda t: None):
    """Read the file, take its settings over, take it away. True when there was one."""
    fw = env.fw_dir
    if not fw:
        return False
    path = fw + "/" + FILE
    if not os.path.isfile(path) or os.path.islink(path):
        return False
    with factory.held(env, LOCK_WAIT):              # had or not: it goes, first of all
        if factory.present(env) and factory.close(env, log):
            log("smartspot-setup.txt: this unit is set up from the boot partition, and Shut down… before signing in asks for the setup code")
    text = read_text(path, MAX_FILE + 1)
    if len(text) > MAX_FILE:
        report = ["the file is too large (%d bytes at most): nothing was done" % MAX_FILE]
    else:
        report = apply(env, text, log)
    scrub(path)
    body = ["SmartSPOT: what was done with smartspot-setup.txt", "",
            "The file itself was taken away after reading: it may have held passphrases.", ""]
    body += ["  " + line for line in report] or ["  (it had no settings in it)"]
    try:
        write_fat(fw + "/" + DONE, "\r\n".join(body) + "\r\n")
    except OSError as e:
        log("could not write %s: %s" % (DONE, e))
    env.run(["sync"], 30)
    for line in report:
        log("smartspot-setup.txt: " + line)
    return True
