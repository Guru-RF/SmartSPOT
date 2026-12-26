# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; the shape of it (commands, secrets on standard input) is adapted from TailChaser tools/tailchaser-helper, see image/PROVENANCE.md
# TailChaser d18734d (GPL-3.0-or-later, its authors: image/LICENSES/TailChaser-AUTHORS); changed for SmartSPOT, December 2026.
"""smartspot-helper: looking after the unit from a shell, as root (sudo).

    status [--json]           the network, the setup network, SSH, Tailscale
    wifi-add SSID [--hidden]  keep a Wi-Fi network and join it; its passphrase
                              on standard input (nothing for an open one)
    wifi-list                 the Wi-Fi networks the unit knows
    wifi-forget UUID
    wifi-retry                try the known networks again now
    wifi-country CC           where the radio is: BE, NL, DE, US, ...
    callsign CALL             the hotspot's callsign; starts the hotspot program
    hostname NAME
    ssh-add                   one public key on standard input, for the login user
    ssh-remove SHA256:...     the key with that fingerprint
    tailscale-login [--ssh] [hostname]
                              join a tailnet by logging in with a browser:
                              prints the link to open
    tailscale-up [--ssh] [hostname]
                              join with an auth key, on standard input
    tailscale-down            leave the tailnet, and Tailscale off again
    setup-show                the setup network: its name, passphrase, address
    setup-passphrase [--new]  your own passphrase for it on standard input;
                              --new: a fresh one made by the unit
    setup-ap on|off           off: this unit never starts a setup network
    setup-code [--new|--set]  the setup code the pages on your network ask for;
                              --new: a fresh one made by the unit; --set: your
                              own, on standard input
    update-check              is there a newer release of SmartSPOT, with an update
                              for this unit?
    update-fetch VERSION      download that update and check it
    update-take FILE          or take one that was copied to the unit, with its
                              list of sums beside it (FILE.sha256)
    update-apply VERSION      put it in place; the unit runs it after a restart
    update-back               the files from before the last update in place again
    system-check              which packages of the system would be updated
    system-apply ID           update exactly those; system-check says the ID

The Update tab of the dashboard has the controller start the same commands
(update.py, packages.py). update-recover, which undoes an update that was
interrupted, is run by systemd and not listed above.

The System page asks three more of it through its controller, which starts them in
a unit of their own: tailscale-join (a login link, waited for there),
tailscale-disconnect (off the tailnet, keeping its place) and tailscale-https on
or off (these pages on the tailnet). They are not listed above; tailscale.py and
tailhttps.py say what they do.

Every argument is checked against what it may be before anything uses it.
Nothing is ever given to a shell. A secret (a passphrase, an auth key) comes
on standard input, never as an argument, and is not printed or logged;
setup-show prints the passphrase of the setup network, and setup-code the
setup code, because that is what they are for.
"""
import json
import os
import signal
import sys

from . import config, factory, nodeconf, packages, provision, sshkeys, tailhttps, tailscale, update, validate
from .daemon import ask
from .env import from_process
from .netctl import Net
from .store import State, ensure_claim, ensure_identity
from .validate import Refused, clean

UPDATES = {"update-check": (update.check, ""), "update-fetch": (update.fetch, "VERSION"), "update-take": (update.take, "FILE"),
           "update-apply": (update.apply, "VERSION"), "update-back": (update.back, ""), "update-recover": (update.recover, ""),
           "system-check": (packages.check, ""), "system-apply": (packages.apply, "ID")}      # what is done, and with which argument
TAKES_INPUT = {"wifi-add": 256, "ssh-add": 16384, "tailscale-up": 512, "setup-passphrase": 256, "setup-code": 256}
COMMANDS = ("status", "wifi-add", "wifi-list", "wifi-forget", "wifi-retry", "wifi-country", "callsign", "hostname",
            "ssh-add", "ssh-remove", "tailscale-login", "tailscale-up", "tailscale-wait", "tailscale-down",
            "tailscale-join", "tailscale-disconnect", "tailscale-https", "setup-show", "setup-passphrase", "setup-ap", "setup-code", "provision", *UPDATES)
UNLISTED = ("tailscale-wait", "tailscale-join", "tailscale-disconnect", "tailscale-https", "update-recover")    # what only the controller and systemd start


def say(text=""):
    sys.stdout.write(text + "\n")


def controller(env, req, timeout=60):
    """Ask the controller; a refusal from it is ours. None: it does not run."""
    ans = ask(env, req, timeout)
    if ans is not None and not ans.get("ok"):
        raise Refused(clean(ans.get("error", "the controller refused"), 300))
    return ans


def local_net(env):
    """For when the controller does not run: the same things, done here.
    (When it runs, it alone writes the state: everything goes through it.)"""
    net = Net(env, State(env), config.load(env))
    net.start()
    return net


def local_name(env):
    from .store import read_text
    return read_text(env.p("/etc/hostname"), 256).strip().lower()


def show_status(env, as_json):
    ans = controller(env, {"op": "status"}, 20)
    st = ans["status"] if ans else {"state": "the controller does not run (smartspot-setup.service)", "why": "",
                                    "ssh": sshkeys.status(env), "callsign": nodeconf.callsign(env)}
    st["tailscale"] = tailscale.status(env)
    if as_json:
        say(json.dumps(st, indent=1, sort_keys=True))
        return
    say("network     %s%s" % (st["state"], ": " + st["why"] if st.get("why") else ""))
    if "uplink" in st:
        up = st["uplink"]
        say("  cable     %s" % ("address" if up["ethernet"] else "link, no address" if up["link"] else "no link"))
        say("  Wi-Fi     %s" % ("joined" if up["wifi"] else "not joined" if up["radio"] else "no radio"))
        s = st["setup"]
        say("setup net   %s%s%s" % (s["ssid"], " (up at http://%s/)" % s["address"] if s["up"] else " (down)",
                                    "" if s["allowed"] else " — switched off"))
        if s.get("error"):
            say("  problem   " + s["error"])
        if st.get("last_error"):
            say("  last try  could not join '%s': %s" % (st["last_error"].get("ssid", ""), st["last_error"].get("why", "")))
        for p in st.get("saved", []):
            say("  knows     %s  %s%s" % (p["uuid"], p["ssid"], "" if p["verified"] else "  (never joined yet)"))
    if "lan" in st:
        say("setup pages %s" % ("switched off on the normal network (lan_portal)" if not st["lan"]["on"] else
                                ", ".join("http://%s/" % (a if ":" not in a else "[%s]" % a) for a in st["lan"]["addresses"])
                                or "no address on the normal network yet"))
    say("callsign    %s" % (st.get("callsign") or "not set: the hotspot program is not started"))
    if st.get("hotspot"):
        say("hotspot     %s" % st["hotspot"])
    ssh = st.get("ssh") or {}
    say("SSH         %s, %d key(s) for %s" % ("on" if ssh.get("running") else "off", len(ssh.get("keys", [])),
                                             ssh.get("user") or "nobody"))
    for k in ssh.get("keys", []):
        say("  key       %s %s %s" % (k["fingerprint"], k["type"], k.get("comment", "")))
    ts = st["tailscale"]
    say("Tailscale   %s%s" % (ts["state"], " as %s (%s)" % (ts["name"] or ts["hostname"], ts["ip"]) if ts["ip"] else ""))
    if ts.get("login_url"):
        say("  log in at " + ts["login_url"])
    if ts.get("boot") is False:
        say("  problem   not switched on for every start: after a restart of the unit it is off the tailnet")


def updates(env, cmd, args):
    """The software update and the system update, one step of them."""
    do, wants = UPDATES[cmd]
    if len(args) != (1 if wants else 0):
        raise Refused(("usage: %s %s" % (cmd, wants)).strip())
    os.umask(0o022)                     # what is put in place is for everybody to read, whatever shell this was started from
    got = do(env, *args)
    if got is None:
        return
    say(got["said"])
    if got["state"] in ("listed", "done"):
        for name, was, then in got["packages"]:
            say("  %s  %s -> %s" % (name, was, then))
    if got.get("kept"):
        say("These stay as they are: " + " ".join(got["kept"]))
    if got["state"] == "listed":
        say("To update them: smartspot-helper system-apply " + got["id"])


def stoppable():
    """From here on a SIGTERM (the unit this runs in is stopped) is an exception: what was begun is put back, and then it ends."""
    def called_off(_sig, _frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)           # once: what is put back is not stopped halfway
        raise tailscale.Called()
    signal.signal(signal.SIGTERM, called_off)


def inner(env, cmd, args, data):
    text = data.decode("utf-8", "replace").rstrip("\r\n") if data else ""
    if cmd == "status":
        if args not in ([], ["--json"]):
            raise Refused("usage: status [--json]")
        show_status(env, bool(args))
    elif cmd == "wifi-add":
        hidden = "--hidden" in args
        rest = [a for a in args if a != "--hidden"]
        if len(rest) != 1:
            raise Refused("usage: wifi-add SSID [--hidden]   (the passphrase on standard input)")
        ans = controller(env, {"op": "wifi", "ssid": rest[0], "psk": text, "hidden": hidden, "keep": True}, 90)
        if ans is None:
            net = local_net(env)
            uuid, _ = net.wifi_add(rest[0], text, hidden, keep=True)
            env.run(["nmcli", "--wait", "0", "connection", "up", "uuid", uuid], 20)
        say("kept; the unit is trying to join it now (status says how that went)")
    elif cmd == "wifi-list":
        if args:
            raise Refused("usage: wifi-list")
        ans = controller(env, {"op": "status"}, 20)
        saved = ans["status"]["saved"] if ans else [{"uuid": u, "ssid": p.get("ssid", ""), "verified": p.get("verified")}
                                                    for u, p in (State(env).get("profiles") or {}).items()]
        for p in saved:
            say("%s  %s%s" % (p["uuid"], p["ssid"], "" if p["verified"] else "  (never joined yet)"))
    elif cmd == "wifi-forget":
        if len(args) != 1:
            raise Refused("usage: wifi-forget UUID   (wifi-list shows them)")
        if controller(env, {"op": "wifi-forget", "uuid": args[0]}) is None:
            local_net(env).wifi_forget(args[0])
        say("forgotten")
    elif cmd == "wifi-retry":
        if args:
            raise Refused("usage: wifi-retry")
        if controller(env, {"op": "retry"}) is None:
            raise Refused("The controller does not run (smartspot-setup.service)")
        say("trying the known networks now")
    elif cmd == "wifi-country":
        if len(args) != 1:
            raise Refused("usage: wifi-country CC")
        if controller(env, {"op": "country", "country": args[0]}, 90) is None:
            local_net(env).set_country(args[0])
        say("country set to " + validate.country(args[0]))
    elif cmd == "callsign":
        if len(args) != 1:
            raise Refused("usage: callsign CALL")
        call = nodeconf.set_callsign(env, args[0])
        env.systemctl("restart", "--no-block", "smartspotd.service")
        say("callsign %s; the hotspot program is starting" % call)
    elif cmd == "hostname":
        if len(args) != 1:
            raise Refused("usage: hostname NAME")
        say("host name " + provision.set_hostname(env, args[0]))
    elif cmd == "ssh-add":
        if args:
            raise Refused("usage: ssh-add   (one public key on standard input)")
        key = sshkeys.add(env, data.decode("utf-8", "replace"))
        say("added %s %s; the SSH server is on" % (key["type"], key["fingerprint"]))
    elif cmd == "ssh-remove":
        if len(args) != 1:
            raise Refused("usage: ssh-remove SHA256:<fingerprint>")
        sshkeys.remove(env, args[0])
        say("removed")
    elif cmd == "tailscale-login":
        st = tailscale.login(env, args, helper=sys.argv[0] if env.test else tailscale.HELPER)
        if st["login_url"]:
            say("Open this link and log in (it waits a quarter of an hour):")
            say("  " + st["login_url"])
        else:
            say("already on the tailnet as %s" % (st["name"] or st["hostname"]))
    elif cmd == "tailscale-up":
        tailscale.up(env, args, data)
        st = tailscale.status(env)
        say("on the tailnet as %s (%s)" % (st["name"] or st["hostname"], st["ip"]))
        if not tailscale.boots(env):
            raise Refused("But it will not come back by itself after a restart: systemd did not switch tailscaled.service on for every start of the unit")
    elif cmd == "tailscale-wait":
        tailscale.wait(env, args)
    elif cmd == "tailscale-down":
        told = tailscale.down(env, args)
        tailhttps.forget(env, lambda req: ask(env, req, 20))
        if not told:
            raise Refused("Tailscale is off, and this unit has given up its place, but the tailnet could not be told (is it on the internet?): "
                          "remove it there, in the admin console under Machines, if it is still in the list")
        say("left the tailnet; Tailscale is off")
    elif cmd == "tailscale-join":
        stoppable()
        tailscale.join(env, args)
    elif cmd == "tailscale-https":
        if args not in (["on"], ["off"]):
            raise Refused("usage: tailscale-https on|off")
        if args == ["on"]:
            stoppable()
            tailhttps.on(env, lambda req: ask(env, req, 20))
            say("private HTTPS for these pages is on")
        else:
            tailhttps.off(env, lambda req: ask(env, req, 20))
            say("private HTTPS for these pages is off")
    elif cmd == "tailscale-disconnect":
        tailscale.disconnect(env, args)
        say("off the tailnet, keeping its place there; Tailscale is off")
    elif cmd == "setup-show":
        if args:
            raise Refused("usage: setup-show")
        cfg = config.load(env)
        ident = State(env).get("ap")
        if not isinstance(ident, dict) or not ident.get("psk"):
            if ask(env, {"op": "status"}, 5) is not None:
                raise Refused("The controller is still starting: try again in a moment")
            ident = ensure_identity(env, State(env), cfg["ap_ssid_prefix"])
        say("Wi-Fi network : " + ident["ssid"])
        say("Passphrase    : " + ident["psk"])
        say("Then open     : http://%s/" % config.ap_network(cfg)[0])
    elif cmd == "setup-passphrase":
        new = args == ["--new"]
        if args and not new:
            raise Refused("usage: setup-passphrase [--new]   (your own on standard input)")
        if new:
            ans = controller(env, {"op": "setup-passphrase", "new": True})
            psk = ans["passphrase"] if ans else local_net(env).set_ap_passphrase("")
            say("the setup network has a new passphrase, from the next time it starts: " + psk)
        else:
            if not text:
                raise Refused("Give the passphrase on standard input, or --new for one made here")
            if controller(env, {"op": "setup-passphrase", "passphrase": text}) is None:
                local_net(env).set_ap_passphrase(text)
            say("the setup network has your passphrase, from the next time it starts")
    elif cmd == "setup-ap":
        if len(args) != 1:
            raise Refused("usage: setup-ap on|off")
        on = validate.yesno(args[0], "setup-ap")
        if controller(env, {"op": "setup-ap", "on": "yes" if on else "no"}) is None:
            State(env).set("setup_ap", on)
            local_net(env).write_discovery()
        say("the setup network is " + ("allowed" if on else "switched off"))
    elif cmd == "setup-code":
        if args not in ([], ["--new"], ["--set"]):
            raise Refused("usage: setup-code [--new|--set]   (--set: your own on standard input)")
        if args == ["--set"]:
            if not text:
                raise Refused("Give the setup code on standard input")
            if controller(env, {"op": "claim-code", "code": text}) is None:
                local_net(env).set_claim(text)
                factory.close(env)                  # (the controller does this itself: factory.py)
            say("the pages on your network ask for your setup code from now on")
        else:
            new = args == ["--new"]
            ans = controller(env, {"op": "claim-code", "new": True} if new else {"op": "claim-code", "show": True})
            if ans:
                code = ans["code"]
            elif new:
                code = local_net(env).set_claim("")
            else:
                code = ensure_claim(State(env))
            if not ans:
                factory.close(env)                  # somebody has the code now (the controller does this itself: factory.py)
            say("Setup code    : " + code)
            say("Then open     : http://%s.local/ on your own network" % (local_name(env) or "smartspot"))
    elif cmd in UPDATES:
        updates(env, cmd, args)
    elif cmd == "provision":
        if args:
            raise Refused("usage: provision")
        had = provision.run(env, lambda t: sys.stderr.write(t + "\n"))
        if not had:
            say("no smartspot-setup.txt on the boot partition")


def main():
    env = from_process("smartspot-helper")
    args = sys.argv[1:]
    if not args or args[0] not in COMMANDS:
        sys.stderr.write("usage: smartspot-helper %s\n" % " | ".join(c for c in COMMANDS if c not in UNLISTED))
        return 2
    cmd, args = args[0], args[1:]
    if len(args) > 3 or any(len(a) > 128 or not a.isprintable() for a in args):
        sys.stderr.write("smartspot-helper: bad arguments\n")
        return 2
    data = b""
    if cmd in TAKES_INPUT and not (cmd == "setup-passphrase" and args == ["--new"]) \
            and not (cmd == "setup-code" and args != ["--set"]):
        data = sys.stdin.buffer.read(TAKES_INPUT[cmd] + 1)
        if len(data) > TAKES_INPUT[cmd]:
            sys.stderr.write("Too much on standard input\n")
            return 1
    try:
        inner(env, cmd, args, data)
    except Refused as e:
        sys.stderr.write(str(e) + "\n")
        return 1
    except tailscale.Called:                # before anything was changed
        sys.stderr.write("called off\n")
        return 1
    except OSError as e:
        sys.stderr.write("smartspot-helper: %s\n" % e)
        return 1
    return 0
