# SPDX-License-Identifier: GPL-3.0-or-later
"""One credential sheet and one minute of internal echo on the Pi 4 bench."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup import netctl, nodeconf, radio, store
from smartspot_setup.env import Env
from smartspot_setup.validate import Refused

BOOT = Path("/boot/firmware")
LIB = Path("/usr/local/lib/smartspot-bench")
UNIT = Path("/etc/systemd/system/smartspot-bench-print.service")
WANTS = UNIT.parent / "multi-user.target.wants" / UNIT.name
DROPIN = Path("/run/systemd/system/smartspotd.service.d/90-bench.conf")
CONFIG = Path("/run/smartspot-bench.conf")
PRINTER = "ipps://172.16.31.60:443/ipp/print"
# Kyocera ECOSYS PA3500cx, self-signed. Authenticate its public key before sending any data.
KEY = "sha256//0snFnjd45a05W9uvvhWK8UpG/yFAXwnDYuDxk8JjrOM="
FIELDS = ("Wi-Fi network", "Passphrase", "Setup code")


def ethernet(env):
    rc, devices, _ = env.run(["nmcli", "-t", "-f", "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,"
                              "WIRED-PROPERTIES.CARRIER,IP4.ADDRESS", "device", "show"], 10)
    if not rc:
        for d in netctl.parse_show(devices):
            if (d.get("GENERAL.TYPE") == "ethernet" and d.get("WIRED-PROPERTIES.CARRIER") == "on"
                    and netctl.state_number(d.get("GENERAL.STATE")) == 100):
                for addr in d.get("IP4.ADDRESS", []):
                    if netctl.usable_address([addr]):
                        return d["GENERAL.DEVICE"], addr.partition("/")[0]
    return None


def ready(env):
    while True:
        wired = ethernet(env)
        if wired:
            values = {}
            for line in store.read_text(BOOT / netctl.DISCOVERY).splitlines():
                key, _, value = line.partition(":")
                if key.strip() in FIELDS and value.strip():
                    values[key.strip()] = value.strip()
            if all(key in values for key in FIELDS):
                return wired, [values[key] for key in FIELDS]
        time.sleep(2)


def page(values, address):
    # Hex strings keep arbitrary punctuation in the credentials out of PostScript syntax.
    lines = ["%!PS-Adobe-3.0", "%%Pages: 1", "%%BoundingBox: 0 0 595 842",
             "<< /PageSize [595 842] >> setpagedevice",
             "/Helvetica-Bold 36 selectfont 48 744 moveto (SmartSPOT) show",
             "/Helvetica 16 selectfont 48 710 moveto (Setup credentials    /    Keep this sheet private) show"]
    for i, (label, value) in enumerate(zip((*FIELDS, "Ethernet address"), [*values, address])):
        y = 618 - i * 143
        size = min(40, 820 // len(value))  # Courier advances 0.6 em
        lines += [f"0.8 setgray 48 {y+32} 498 1 rectfill 0 setgray",
                  f"/Helvetica 19 selectfont 48 {y} moveto ({label}) show",
                  f"/Courier-Bold {size} selectfont 48 {y-55} moveto <{value.encode('ascii').hex()}> show"]
    return ("\n".join(lines) + "\nshowpage\n%%EOF\n").encode("ascii")


def job(document):
    def attr(tag, name, value):
        return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value

    # IPP 1.1 Print-Job, request 1, operation attributes then job attributes.
    return (struct.pack(">BBHIB", 1, 1, 2, 1, 1)
            + attr(0x47, b"attributes-charset", b"utf-8")
            + attr(0x48, b"attributes-natural-language", b"en")
            + attr(0x45, b"printer-uri", PRINTER.encode("ascii"))
            + attr(0x49, b"document-format", b"application/postscript")
            + b"\x02" + attr(0x44, b"media", b"iso_a4_210x297mm")
            + attr(0x21, b"copies", struct.pack(">I", 1)) + b"\x03" + document)


def print_sheet(wired, values):
    dev, ip = wired
    try:
        # No spool file, redirects or retries (a lost reply could mean it already printed).
        result = subprocess.run(["curl", "-q", "--fail", "--silent", "--noproxy", "*",
                                 "--interface", "if!" + dev, "--insecure", "--pinnedpubkey", KEY,
                                 "--connect-timeout", "6", "--max-time", "20",
                                 "-H", "Content-Type: application/ipp", "--data-binary", "@-",
                                 PRINTER.replace("ipps:", "https:")],
                                input=job(page(values, ip)), stdout=subprocess.PIPE, timeout=25, check=True)
        reply = result.stdout
        if (len(reply) >= 9 and reply[0] in (1, 2) and reply[2] == 0
                and reply[4:8] == b"\0\0\0\1" and reply[-1] == 3):
            return True
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        store.write_fat(BOOT / "SMARTSPOT-PRINT-ERROR.txt", "Kyocera print failed or was not confirmed.\r\n")
    except OSError:
        print("Could not write print failure to boot partition", file=sys.stderr)
    return False


def start_radio(env):
    # Bind this copy in the daemon's namespace only. Both stock ExecConditions
    # (callsign and the board / TI audio gate) still check what will run.
    text = Path(env.node_conf).read_text()
    for section, key, value in (("node", "callsign", "ON6URE"), ("reflector", "domain", ""),
                                ("reflector", "host", "127.0.0.1:5300"), ("control", "enabled", "off")):
        text = nodeconf.set_key(text, section, key, value)
    store.write_file(str(CONFIG), text, 0o640, gid=Path(env.node_conf).stat().st_gid)
    DROPIN.parent.mkdir(parents=True, exist_ok=True)
    DROPIN.write_text(f"""[Service]
BindReadOnlyPaths={CONFIG}:{env.node_conf}
PrivateNetwork=yes
ExecStart=
ExecStart={LIB}/radio -c {env.node_conf}
Restart=no
RuntimeMaxSec=5min
""")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "start", "smartspotd.service"], check=True)


def request(env, command, **expected):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            answer = radio._tell(env, command)
            if all(answer.get(k) == v for k, v in expected.items()):
                return
        except Refused:
            pass  # Still starting or the channel is in use.
        time.sleep(0.25)
    raise RuntimeError("Radio did not confirm " + command)


def echo(env, printed):
    request(env, "get", quiet=True)
    if not printed:
        request(env, "bench printer")
        request(env, "get", quiet=True)
    try:
        request(env, "parrot on", armed=True)
        request(env, "bench parrot")
        request(env, "get", quiet=True)
        time.sleep(60)
    finally:
        request(env, "parrot off", armed=False)


def main():
    env = Env()
    wired, values = ready(env)
    # Consume the activation before the first irreversible action. A power
    # interruption must never submit a second copy, even if the reply was lost.
    WANTS.unlink()
    os.sync()
    try:
        printed = print_sheet(wired, values)
        del values
        start_radio(env)
        echo(env, printed)
    finally:
        env.systemctl("stop", "smartspotd.service")
        for path in (DROPIN, CONFIG, UNIT, LIB / "radio", LIB / "bench.py"):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                print("Could not remove", path, file=sys.stderr)
        try:
            LIB.rmdir()
        except OSError:
            print("Could not remove", LIB, file=sys.stderr)
        os.sync()
        env.systemctl("daemon-reload")
        subprocess.run(["systemctl", "poweroff", "--no-block"], check=True)


if __name__ == "__main__":
    main()
