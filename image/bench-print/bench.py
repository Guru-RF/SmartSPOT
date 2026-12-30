# SPDX-License-Identifier: GPL-3.0-or-later
"""Provision once, then run the bench parrot on boots without a stored callsign."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup import netctl, nodeconf, radio, store, unitname
from smartspot_setup.env import Env
from smartspot_setup.validate import Refused

BOOT = Path("/boot/firmware")
LIB = Path("/usr/local/lib/smartspot-bench")
PROVISIONED = LIB / "provisioned"
RADIO = "smartspot-bench-radio.service"
CONFIG = Path("/run/smartspot-bench.conf")
TOKEN = LIB / ".rf-guru-print-token"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
API = "https://rf-guru-labels-cli-607123754720.europe-west1.run.app/v1/print/text"
PRINTER = "brother-bleukenweg-large"
FIELDS = ("Wi-Fi network", "Passphrase", "Setup code")


def ethernet(env):
    rc, devices, _ = env.run(["nmcli", "-t", "-f", "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,"
                              "WIRED-PROPERTIES.CARRIER,IP4.ADDRESS", "device", "show"], 10)
    if not rc:
        for d in netctl.parse_show(devices):
            if (d.get("GENERAL.TYPE") == "ethernet" and d.get("WIRED-PROPERTIES.CARRIER") == "on"
                    and netctl.state_number(d.get("GENERAL.STATE")) == 100
                    and netctl.usable_address(d.get("IP4.ADDRESS"))):
                return d["GENERAL.DEVICE"]
    return None


def ready(env):
    while not nodeconf.ready(env):
        dev = ethernet(env)
        if dev:
            values = {}
            for line in store.read_text(BOOT / netctl.DISCOVERY).splitlines():
                key, _, value = line.partition(":")
                if key.strip() in FIELDS and value.strip():
                    values[key.strip()] = value.strip()
            hostname = unitname.kernel(env).rstrip(".")
            if hostname and all(key in values for key in FIELDS):
                if not hostname.lower().endswith(".local"):
                    hostname += ".local"
                wifi = ("Wi-Fi", values["Wi-Fi network"], values["Passphrase"])
                return dev, wifi, (hostname, values["Setup code"])
        time.sleep(2)


def print_label(dev, lines, token, request_id):
    if not token or len(token.splitlines()) != 1 or any(not line or len(line) > 80 for line in lines):
        return False
    body = {"text": "\n".join(lines), "printer": PRINTER, "copies": 1,
            "wait": True, "request_id": request_id}
    try:
        # Keep the header and JSON off the command line and out of the journal.
        with os.fdopen(os.memfd_create("header"), "wb") as header:
            header.write(b"Authorization: Bearer " + token + b"\n")
            header.seek(0)
            fd = header.fileno()
            result = subprocess.run(
                ["curl", "-q", "--fail", "--silent", "--noproxy", "*", "--interface", "if!" + dev,
                 "--connect-timeout", "6", "--max-time", "35", "--header", f"@/proc/self/fd/{fd}",
                 "--header", "Content-Type: application/json", "--data-binary", "@-", API],
                pass_fds=(fd,), input=json.dumps(body).encode(), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=40, check=True)
        reply = json.loads(result.stdout)
        return isinstance(reply, dict) and reply.get("status") == "printed"
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def print_labels(dev, wifi, setup, boot_id):
    # Stable per label even if this boot's requests are replayed.
    token = store.read_text(TOKEN).strip().encode()
    wifi_ok = print_label(dev, wifi, token, boot_id + "-wifi")
    setup_ok = print_label(dev, setup, token, boot_id + "-setup")
    return wifi_ok and setup_ok


def replay_complete(env):
    # The command starts CW once. Further requests return playback status.
    # The private radio selects from the two profiles using its board pins.
    # Setup's first-boot save and the Radio page's readback can finish later.
    if nodeconf.ready(env):
        return False
    steps = [str(radio.DEFAULTS[radio.BOARD_MODELS[band]][level][1])
             for band in ("uhf", "vhf") for level in ("input", "output")]
    return radio._tell(env, "bench parrot levels " + " ".join(steps)).get("replayed") is True


def start_radio(env):
    # Bind this copy in the daemon's namespace only. Both stock ExecConditions
    # (callsign and the board / TI audio gate) still check what will run.
    text = Path(env.node_conf).read_text()
    for section, key, value in (("node", "callsign", "ON6URE"), ("reflector", "domain", ""),
                                ("reflector", "host", "127.0.0.1:5300"), ("reflector", "state_dir", "/run/smartspotd/pki"),
                                ("audio", "announce_mode", "cw"), ("audio", "voice_gate", "off"),
                                ("audio", "tx_filter_chain", "off"), ("ctcss", "announce", "on"),
                                ("dtmf", "enabled", "false"), ("control", "enabled", "off"), ("subaudio", "enable", "false"),
                                ("log", "level", "info")):
        text = nodeconf.set_key(text, section, key, value)
    store.write_file(str(CONFIG), text, 0o640, gid=Path(env.node_conf).stat().st_gid)
    if nodeconf.ready(env):
        return
    subprocess.run(["systemctl", "start", RADIO], check=True)

    # Read the real configuration outside the radio's mount namespace.
    # A callsign saved through setup starts smartspotd, which conflicts with
    # the bench radio. Also stand down if the file was edited by hand.
    replayed = False
    while not nodeconf.ready(env):
        if not replayed:
            try:
                replayed = replay_complete(env)
            except Refused:
                pass  # The socket is starting or the channel is in use.
        time.sleep(2 if replayed else 0.5)
    subprocess.run(["systemctl", "stop", RADIO], check=True)


def provision(env, boot_id):
    labels = ready(env)
    if not labels or nodeconf.ready(env):
        return
    # Claim both jobs durably before the first POST. A restart during this
    # same boot must neither print again nor turn on the radio.
    try:
        with PROVISIONED.open("x") as marker:
            marker.write(boot_id + "\n")
    except FileExistsError:
        return
    os.sync()
    if not print_labels(*labels, boot_id):
        try:
            store.write_fat(BOOT / "SMARTSPOT-PRINT-ERROR.txt", "One or both setup labels were not confirmed.\r\n")
        except OSError:
            print("Could not write print failure to boot partition", file=sys.stderr)
    return True


def main():
    env = Env()
    if nodeconf.ready(env):
        return
    boot_id = BOOT_ID.read_text().strip()
    if not boot_id:
        return
    try:
        first_boot = PROVISIONED.read_text().strip()
    except FileNotFoundError:
        if not provision(env, boot_id):
            return
    else:
        if first_boot == boot_id:
            return
    if not nodeconf.ready(env):
        start_radio(env)


if __name__ == "__main__":
    main()
