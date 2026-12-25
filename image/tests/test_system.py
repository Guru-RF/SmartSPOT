#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The parts that the simulated unit can only assume, with the real programs:

  SetupNetwork  what netctl.py writes for nftables and dnsmasq, loaded by the
                real nft and dnsmasq on interfaces made for the test, and the
                real setup pages: what somebody on the setup network reaches
                (the pages, DHCP, DNS) and what not (everything else on the
                unit, everything behind it), and that the pages and dnsmasq
                are not there for anybody on the other side
  NormalNetwork the pages on the unit's normal network: the real service
                program, as a user without rights, on real interfaces. Who on
                the cable reaches it, and that nobody else does: not the setup
                network, not a VPN, not the unit itself, not a machine behind
                a router; and that it follows the addresses it is given
  Ethernet      the real NetworkManager on a virtual cable: netctl.observe()
                on a cable without an address, with one, pulled, and back
  KeyFiles      the key files netctl.py writes, read by the real NetworkManager

Only in the tests container, started without a network (image/tests/run): as
root there, with interfaces that exist nowhere else. The classes skip
themselves anywhere else.
"""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "setup"))
from support import sandbox, tmpdir                                 # noqa: E402
from sim import make_root                                            # noqa: E402
from smartspot_setup import config, netctl                           # noqa: E402
from smartspot_setup.env import Env                                  # noqa: E402
from smartspot_setup.portal import Portal                            # noqa: E402
from smartspot_setup.store import State                              # noqa: E402

AP_IP, LAN_IP, LAN_HOST = "192.168.249.1", "10.77.0.1", "10.77.0.2"
WHY = sandbox() or ("" if os.geteuid() == 0 else "needs to be root in the tests container")

# Run in another network namespace: prints one word.
TCP = r"""
import socket, sys
s = socket.socket(); s.settimeout(3)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
    if len(sys.argv) > 3:
        s.sendall(b"GET / HTTP/1.0\r\nHost: " + sys.argv[1].encode() + b"\r\n\r\n")
        print("http", s.recv(64).split(b" ")[1].decode())
    else:
        print("open")
except ConnectionRefusedError: print("refused")
except (socket.timeout, TimeoutError): print("silence")
except OSError as e: print("error", e.errno)
"""
# One page asked for: "http <status>", or what happened instead. Arguments: address, port, Host[, from address].
WEB = r"""
import socket, sys
try:
    info = socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), type=socket.SOCK_STREAM)[0]
    s = socket.socket(info[0], socket.SOCK_STREAM); s.settimeout(3)
    if len(sys.argv) > 4:
        s.bind((sys.argv[4], 0))
    s.connect(info[4])
    s.sendall(b"GET /setup/ HTTP/1.0\r\nHost: " + sys.argv[3].encode() + b"\r\n\r\n")
    a = s.recv(64)
    print("http " + a.split(b" ")[1].decode() if a else "closed")
except ConnectionRefusedError: print("refused")
except ConnectionResetError: print("closed")
except (socket.timeout, TimeoutError): print("silence")
except OSError as e: print("error", e.errno)
"""
UDP = r"""
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2)
s.connect((sys.argv[1], int(sys.argv[2])))
try:
    s.send(b"x"); s.recv(10); print("answer")
except ConnectionRefusedError: print("refused")
except (socket.timeout, TimeoutError): print("silence")
"""
DNS = r"""
import socket, sys
q = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + b"".join(bytes([len(p)]) + p.encode() for p in sys.argv[2].split(".")) + b"\x00\x00\x01\x00\x01"
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
try:
    s.sendto(q, (sys.argv[1], 53)); a = s.recv(512)
    print("answer", socket.inet_ntoa(a[-4:]) if a[7] else "none")
except (socket.timeout, TimeoutError, ConnectionRefusedError) as e: print("silence")
"""
DHCP = r"""
import fcntl, socket, struct, sys, time
t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
mac = fcntl.ioctl(t.fileno(), 0x8927, struct.pack("256s", sys.argv[1].encode()))[18:24]      # SIOCGIFHWADDR
p = b"\x01\x01\x06\x00" + b"\xab\xcd\x00\x01" + b"\x00\x00\x80\x00" + b"\x00" * 16 + mac + b"\x00" * 10 + b"\x00" * 192
p += b"\x63\x82\x53\x63" + b"\x35\x01\x01" + b"\x37\x02\x03\x06" + b"\xff"
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, sys.argv[1].encode()); s.bind(("", 68))
# the answer is read off the wire, as a DHCP client does: an interface without an address is given no broadcast
r = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800)); r.bind((sys.argv[1], 0x0800))
end = time.monotonic() + float(sys.argv[2])
s.sendto(p, ("255.255.255.255", 67))
a = None
while a is None and time.monotonic() < end:
    r.settimeout(max(0.05, end - time.monotonic()))
    try:
        f = r.recv(2000)
    except (socket.timeout, TimeoutError):
        break
    h = (f[0] & 15) * 4
    if f[9] == 17 and f[h + 2:h + 4] == b"\x00\x44" and f[h + 8] == 2 and f[h + 12:h + 16] == b"\xab\xcd\x00\x01":
        a = f[h + 8:]
if a is None:
    print("silence"); sys.exit()
opts, i, o = {}, 240, a
while i < len(o) and o[i] != 255:
    opts[o[i]] = o[i + 2:i + 2 + o[i + 1]]; i += 2 + o[i + 1]
print("offer", socket.inet_ntoa(a[16:20]), socket.inet_ntoa(opts[3]), socket.inet_ntoa(opts[6]), opts[53][0])
"""


def sh(*cmd, check=True, ns=None):
    if ns is not None:
        cmd = ("nsenter", "-t", str(ns), "-n") + cmd
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60, check=False)
    if check and r.returncode:
        raise AssertionError("%s: %s" % (" ".join(cmd), r.stdout.decode()))
    return r.stdout.decode()


def probe(ns, code, *args):
    return sh("python3", "-I", "-c", code, *[str(a) for a in args], ns=ns).strip()


class Space:
    """A network namespace of its own, held by a process that only waits."""

    def __init__(self, tc):
        self.proc = subprocess.Popen(["unshare", "-n", "sleep", "600"])
        tc.addCleanup(self.close)
        for _ in range(100):
            if os.readlink("/proc/%d/ns/net" % self.proc.pid) != os.readlink("/proc/self/ns/net"):
                break
            time.sleep(0.02)
        self.pid = self.proc.pid
        sh("ip", "link", "set", "lo", "up", ns=self.pid)

    def close(self):
        self.proc.kill()
        self.proc.wait()


def wait(what, seconds=20, step=0.2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        v = what()
        if v:
            return v
        time.sleep(step)
    return what()


def real_env(tc, *programs):
    """A directory that stands for the unit, where the named programs are the real ones."""
    root = tmpdir(tc)
    make_root(root)
    os.makedirs(root + "/bin", exist_ok=True)
    for prog in programs:
        for d in ("/usr/sbin", "/usr/bin", "/sbin", "/bin"):
            if os.path.exists(d + "/" + prog):
                os.symlink(d + "/" + prog, root + "/bin/" + prog)
                break
        else:
            raise AssertionError(prog + " is not in the tests container")
    return Env(root)


def new_net(env, conf=""):
    if conf:
        with open(env.conf_dir + "/setup.conf", "w", encoding="utf-8") as f:
            f.write(conf)
    net = netctl.Net(env, State(env), config.load(env))
    net.start()
    return net


@unittest.skipIf(WHY, WHY)
class SetupNetwork(unittest.TestCase):
    """ap0 stands for the Wi-Fi interface in access point mode, "phone" for what
    joined it, lan0 for the unit's network cable and "lan" for a machine there."""

    def setUp(self):
        self.env = real_env(self, "nft")
        self.net = new_net(self.env)
        self.net.iface = "ap0"
        self.phone, self.lan = Space(self), Space(self)
        self.addCleanup(self.clean)
        self.clean()
        sh("ip", "link", "add", "ap0", "type", "veth", "peer", "name", "cli0")
        sh("ip", "link", "add", "lan0", "type", "veth", "peer", "name", "lanp")
        sh("ip", "link", "set", "cli0", "netns", str(self.phone.pid))
        sh("ip", "link", "set", "lanp", "netns", str(self.lan.pid))
        sh("ip", "addr", "add", AP_IP + "/24", "dev", "ap0")
        sh("ip", "addr", "add", LAN_IP + "/24", "dev", "lan0")
        sh("ip", "link", "set", "ap0", "up")
        sh("ip", "link", "set", "lan0", "up")
        sh("ip", "addr", "add", "192.168.249.50/24", "dev", "cli0", ns=self.phone.pid)
        sh("ip", "link", "set", "cli0", "up", ns=self.phone.pid)
        sh("ip", "route", "add", "default", "via", AP_IP, ns=self.phone.pid)
        sh("ip", "addr", "add", LAN_HOST + "/24", "dev", "lanp", ns=self.lan.pid)
        sh("ip", "link", "set", "lanp", "up", ns=self.lan.pid)
        sh("ip", "route", "add", "default", "via", LAN_IP, ns=self.lan.pid)
        with open("/proc/sys/net/ipv4/ip_forward", encoding="ascii") as f:
            self.assertEqual(f.read().strip(), "1", "the container is to be started with --sysctl net.ipv4.ip_forward=1")
        self.listeners = []
        wait(lambda: probe(self.phone.pid, TCP, AP_IP, 1) in ("refused", "silence"), 5)

    def clean(self):
        for p in getattr(self, "procs", []):
            p.kill()
            p.wait()
        self.procs = []
        sh("nft", "delete", "table", "inet", netctl.NFT_TABLE, check=False)
        for dev in ("ap0", "lan0"):
            sh("ip", "link", "del", dev, check=False)

    def listen(self, address, port, ns=None):
        code = ("import socket,time\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
                "s.bind((%r,%d));s.listen(8)\nprint('up',flush=True)\nwhile True:\n c,_=s.accept();c.close()\n" % (address, port))
        cmd = ["python3", "-I", "-c", code]
        if ns:
            cmd = ["nsenter", "-t", str(ns), "-n"] + cmd
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), b"up")

    def filter_on(self):
        rc, _, err = self.env.run(["nft", "-f", "-"], 20, data=self.net.nft_rules().encode())
        self.assertEqual(rc, 0, err)

    # ---- the packet filter ------------------------------------------------------------------------

    def test_the_real_nft_takes_the_rules_again_and_again(self):
        for _ in range(3):
            self.filter_on()
        text = sh("nft", "list", "table", "inet", netctl.NFT_TABLE)
        self.assertEqual(text.count("chain "), 3, text)
        self.assertIn('iifname "ap0" jump from_setup', text)
        self.assertIn('iifname != { "lo", "ap0" } ip daddr 192.168.249.1 drop', text)
        self.assertIn('iifname "ap0" drop', text)
        self.assertIn('oifname "ap0" drop', text)
        self.assertEqual(sh("nft", "list", "tables").count(netctl.NFT_TABLE), 1)

    def test_from_the_setup_network_only_the_pages_ssh_dns_and_dhcp(self):
        for port in (80, 22, 8080, 9999):
            self.listen("0.0.0.0", port)
        # without the filter everything on the unit answers: what the filter is for
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 9999), "open")
        self.assertEqual(probe(self.phone.pid, TCP, LAN_IP, 8080), "open")
        self.filter_on()
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 80), "open")
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 22), "open")
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 8080), "refused")
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 9999), "refused")     # smartspotd's dashboard port
        self.assertEqual(probe(self.phone.pid, UDP, AP_IP, 5353), "refused")
        # the unit's address on its cable is the unit too: the same rules
        self.assertEqual(probe(self.phone.pid, TCP, LAN_IP, 8080), "refused")
        self.assertEqual(probe(self.phone.pid, TCP, LAN_IP, 9999), "refused")
        # and the cable side is not touched by the filter
        self.assertEqual(probe(self.lan.pid, TCP, LAN_IP, 8080), "open")

    def test_ssh_on_the_setup_network_can_be_closed(self):
        self.net = new_net(self.env, "ap_ssh = no\n")
        self.net.iface = "ap0"
        self.listen("0.0.0.0", 22)
        self.filter_on()
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 22), "refused")

    def test_the_setup_network_leads_nowhere(self):
        self.listen("0.0.0.0", 80, ns=self.lan.pid)
        self.listen("0.0.0.0", 4444, ns=self.phone.pid)
        # the unit would pass packets on (the kernel is told to, as with a VPN or a container on it):
        self.assertEqual(probe(self.phone.pid, TCP, LAN_HOST, 80), "open")
        self.assertEqual(probe(self.lan.pid, TCP, "192.168.249.50", 4444), "open")
        self.filter_on()
        self.assertEqual(probe(self.phone.pid, TCP, LAN_HOST, 80), "silence")
        self.assertEqual(probe(self.lan.pid, TCP, "192.168.249.50", 4444), "silence")
        # gone with the setup network, as _ap_stop() does it
        sh("nft", "delete", "table", "inet", netctl.NFT_TABLE)
        self.assertEqual(probe(self.phone.pid, TCP, LAN_HOST, 80), "open")

    # ---- addresses and names ----------------------------------------------------------------------

    def dnsmasq(self):
        path = self.env.run_dir + "/dnsmasq.conf"
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.net.dnsmasq_conf())
        self.assertIn("syntax check OK", sh("dnsmasq", "--test", "--conf-file=" + path))
        # as smartspot-setup-dns.service starts it
        p = subprocess.Popen(["dnsmasq", "--keep-in-foreground", "--conf-file=" + path, "--log-facility=-"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.procs.append(p)
        self.assertTrue(wait(lambda: probe(self.phone.pid, DNS, AP_IP, "x.test").startswith("answer"), 10), "dnsmasq does not answer")

    def test_dhcp_and_dns_of_the_setup_network(self):
        self.filter_on()
        self.dnsmasq()
        sh("ip", "addr", "flush", "dev", "cli0", ns=self.phone.pid)
        kind, mine, router, dns, msg = probe(self.phone.pid, DHCP, "cli0", 12).split()     # dnsmasq pings the address first
        self.assertEqual((kind, router, dns, msg), ("offer", AP_IP, AP_IP, "2"))
        first, last = config.ap_network(self.net.cfg)[3:5]
        self.assertTrue(socket.inet_aton(first) <= socket.inet_aton(mine) <= socket.inet_aton(last), mine)
        sh("ip", "addr", "add", mine + "/24", "dev", "cli0", ns=self.phone.pid)
        # every name is the unit: that is what makes a phone open the setup pages
        for name in ("connectivitycheck.gstatic.com", "captive.apple.com", "smartspot.local", "example.org"):
            self.assertEqual(probe(self.phone.pid, DNS, AP_IP, name), "answer " + AP_IP, name)

    def test_nobody_on_the_cable_gets_an_address_or_a_name_from_it(self):
        self.dnsmasq()
        sh("ip", "route", "add", "192.168.249.0/24", "via", LAN_IP, ns=self.lan.pid)
        # dnsmasq listens on the setup address, not on the interface: a machine on the cable
        # with a route to it would be answered. The filter is what says no.
        self.assertEqual(probe(self.lan.pid, DNS, AP_IP, "example.org"), "answer " + AP_IP)
        self.filter_on()
        self.assertEqual(probe(self.lan.pid, DHCP, "lanp", 5), "silence")
        self.assertEqual(probe(self.lan.pid, DNS, LAN_IP, "example.org"), "silence")
        self.assertEqual(probe(self.lan.pid, DNS, AP_IP, "example.org"), "silence")
        self.assertEqual(probe(self.phone.pid, DNS, AP_IP, "example.org"), "answer " + AP_IP)

    # ---- the setup pages --------------------------------------------------------------------------

    def test_the_pages_are_on_the_setup_network_and_nowhere_else(self):
        portal = Portal(self.env, AP_IP, "ap0", port=80)
        t = threading.Thread(target=portal.serve_forever, daemon=True)
        t.start()
        self.addCleanup(portal.server_close)
        self.addCleanup(portal.shutdown)
        self.filter_on()
        # somebody on the setup network gets an answer (503: no controller runs in this test)
        self.assertEqual(probe(self.phone.pid, TCP, AP_IP, 80, "get"), "http 503")
        # the cable side: not on the unit's address there, and not on the setup address either,
        # even for a machine that has a route to it
        self.assertEqual(probe(self.lan.pid, TCP, LAN_IP, 80), "refused")
        sh("ip", "route", "add", "192.168.249.0/24", "via", LAN_IP, ns=self.lan.pid)
        self.assertEqual(probe(self.lan.pid, TCP, AP_IP, 80), "silence")
        # nor on the unit itself by another way
        s = socket.socket()
        s.settimeout(2)
        self.addCleanup(s.close)
        self.assertNotEqual(s.connect_ex(("127.0.0.1", 80)), 0)


@unittest.skipIf(WHY, WHY)
class NormalNetwork(unittest.TestCase):
    """lan0 stands for the unit's network cable and "lan" for a machine on it; ap0 for the Wi-Fi
    interface with "phone" on it; vpn0 for a VPN interface (an address as Tailscale gives) with
    "far" behind it. The service is the real program (bin/smartspot-portal --lan), started the way
    smartspot-setup-lan.service starts it: as a user without rights, with the one capability."""
    VPN_IP = "100.101.102.103"
    RUN = "/run/smartspot-setup"

    def setUp(self):
        self.phone, self.lan, self.far = Space(self), Space(self), Space(self)
        self.procs = []
        self.addCleanup(self.clean)
        self.clean()
        for dev, peer, ns, mine, theirs in (("ap0", "cli0", self.phone, AP_IP + "/24", "192.168.249.50/24"),
                                            ("lan0", "lanp", self.lan, LAN_IP + "/24", LAN_HOST + "/24"),
                                            ("vpn0", "vpnp", self.far, self.VPN_IP + "/10", "100.101.102.200/10")):
            sh("ip", "link", "add", dev, "type", "veth", "peer", "name", peer)
            sh("ip", "link", "set", peer, "netns", str(ns.pid))
            sh("ip", "addr", "add", mine, "dev", dev)
            sh("ip", "link", "set", dev, "up")
            sh("ip", "addr", "add", theirs, "dev", peer, ns=ns.pid)
            sh("ip", "link", "set", peer, "up", ns=ns.pid)
            sh("ip", "route", "add", "default", "via", mine.split("/")[0], ns=ns.pid)
        os.makedirs(self.RUN, mode=0o755, exist_ok=True)

    def clean(self):
        for p in getattr(self, "procs", []):
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        self.procs = []
        for dev in ("ap0", "lan0", "vpn0"):
            sh("ip", "link", "del", dev, check=False)
        if os.path.exists(self.RUN + "/lan.conf"):
            os.remove(self.RUN + "/lan.conf")

    def conf(self, *listen):
        tmp = self.RUN + "/lan.conf.new"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("hostname=smartspot\n" + "".join("listen=%s\n" % x for x in listen))
        os.replace(tmp, self.RUN + "/lan.conf")

    def service(self):
        prog = os.path.join(os.path.dirname(HERE), "setup", "bin", "smartspot-portal")
        p = subprocess.Popen(["setpriv", "--reuid", "65534", "--regid", "65534", "--clear-groups",
                              "--inh-caps", "+net_bind_service", "--ambient-caps", "+net_bind_service",
                              "--bounding-set", "-all,+net_bind_service", "python3", "-I", "-B", prog, "--lan"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"})
        self.procs.append(p)
        return p

    def get(self, ns, address, host=None, source=None):
        args = [address, 80, host or address] + ([source] if source else [])
        return probe(ns.pid, WEB, *args)

    def test_who_on_the_cable_reaches_the_pages_and_nobody_else(self):
        self.conf("lan0 %s/24" % LAN_IP)
        p = self.service()
        self.assertEqual(wait(lambda: self.get(self.lan, LAN_IP) == "http 200" or None, 15) and "http 200",
                         "http 200", "a machine on the cable gets no page")
        with open("/proc/%d/status" % p.pid, encoding="ascii") as f:
            status = f.read()
        self.assertRegex(status, r"(?m)^Uid:\s+65534\s+65534\s+65534")
        self.assertRegex(status, r"(?m)^CapEff:\s+0000000000000400$", "more than the one capability, or not that one")
        self.assertEqual(self.get(self.lan, LAN_IP, "smartspot.local"), "http 200")
        # a name that is not the unit's: answered, with nothing
        self.assertEqual(self.get(self.lan, LAN_IP, "evil.example"), "http 421")
        # the unit's cable address, asked from the setup network or through the VPN: nobody there
        self.assertEqual(self.get(self.phone, LAN_IP), "refused")
        self.assertEqual(self.get(self.far, LAN_IP), "refused")
        # nor on those interfaces' own addresses, nor on the unit itself
        self.assertEqual(self.get(self.phone, AP_IP), "refused")
        self.assertEqual(self.get(self.far, self.VPN_IP), "refused")
        s = socket.socket()
        s.settimeout(2)
        self.addCleanup(s.close)
        self.assertNotEqual(s.connect_ex(("127.0.0.1", 80)), 0)
        self.assertEqual(probe(None, WEB, LAN_IP, 80, LAN_IP), "closed", "the pages answer a program on the unit itself")
        # a machine that is not on this local network but comes in over the cable (a router behind
        # which the internet is, a forwarded port): the connection is closed without a word
        sh("ip", "addr", "add", "203.0.113.9/32", "dev", "lanp", ns=self.lan.pid)
        sh("ip", "route", "add", "203.0.113.9/32", "dev", "lan0")
        self.assertEqual(self.get(self.lan, LAN_IP, source="203.0.113.9"), "closed")
        self.assertEqual(self.get(self.lan, LAN_IP), "http 200")
        self.assertIsNone(p.poll())

    def test_an_address_the_vpn_has_is_never_listened_on_even_when_asked(self):
        # what the controller would never write (netctl.lan_addresses), and the interface it would never name
        self.assertEqual(netctl.lan_addresses([self.VPN_IP + "/10", LAN_IP + "/24"]), [LAN_IP + "/24"])
        self.conf("lan0 %s/24" % LAN_IP)
        self.service()
        self.assertTrue(wait(lambda: self.get(self.lan, LAN_IP) == "http 200", 15))
        self.assertEqual(self.get(self.far, self.VPN_IP), "refused")

    def test_the_pages_follow_the_addresses(self):
        self.conf("lan0 %s/24" % LAN_IP, "lan0 10.77.0.200/24")     # the second one is not there yet
        p = self.service()
        self.assertTrue(wait(lambda: self.get(self.lan, LAN_IP) == "http 200", 15))
        self.assertEqual(self.get(self.lan, "10.77.0.200"), "silence")
        sh("ip", "addr", "add", "10.77.0.200/24", "dev", "lan0")    # the router gave another address
        self.assertTrue(wait(lambda: self.get(self.lan, "10.77.0.200") == "http 200", 15), "a new address is not followed")
        self.conf("lan0 10.77.0.200/24")                            # and the first one is gone
        self.assertTrue(wait(lambda: self.get(self.lan, LAN_IP) == "refused", 15), "an address that went is still listened on")
        self.assertEqual(self.get(self.lan, "10.77.0.200"), "http 200")
        self.assertEqual(self.get(self.lan, "10.77.0.200", LAN_IP), "http 421", "the old address is still a name of the unit")
        self.conf()                                                 # the cable is pulled
        self.assertTrue(wait(lambda: self.get(self.lan, "10.77.0.200") == "refused", 15))
        self.conf("lan0 %s/24" % LAN_IP)                            # and back
        self.assertTrue(wait(lambda: self.get(self.lan, LAN_IP) == "http 200", 15))
        self.assertIsNone(p.poll(), "the service did not survive the changes")

    def test_ipv6_on_the_link_only(self):
        out = wait(lambda: " ".join(line for line in sh("ip", "-6", "-o", "addr", "show", "dev", "lan0", "scope", "link").splitlines()
                                    if "tentative" not in line), 10)
        if "fe80" not in (out or ""):
            self.skipTest("this container gives its interfaces no IPv6 address")
        mine = out.split("inet6 ")[1].split("/")[0]
        self.conf("lan0 %s/64" % mine)
        self.service()
        self.assertTrue(wait(lambda: self.get(self.lan, mine + "%lanp", "smartspot.local") == "http 200", 15),
                        "no page on the link-local address")
        self.assertEqual(self.get(self.lan, mine + "%lanp", "[%s]" % mine), "http 200")
        self.assertEqual(self.get(self.lan, LAN_IP), "refused", "IPv4 although only the IPv6 address was given")
        self.assertEqual(self.get(self.phone, AP_IP), "refused")


class Manager:
    """The real NetworkManager, for as long as the test class runs."""
    procs = []

    @classmethod
    def start(cls):
        os.makedirs("/run/dbus", exist_ok=True)
        os.makedirs("/etc/NetworkManager/conf.d", exist_ok=True)
        with open("/etc/NetworkManager/conf.d/test.conf", "w", encoding="ascii") as f:
            # eth0 is NetworkManager's, as on a unit. The other interfaces of these tests are not:
            # it would take them over, as it takes every cable, and remove their addresses.
            f.write("[main]\nplugins=keyfile\nno-auto-default=\n[keyfile]\nunmanaged-devices=except:interface-name:eth0\n"
                    "[device]\nmanaged=1\n[logging]\nlevel=WARN\n")
        if subprocess.run(["pgrep", "-x", "dbus-daemon"], stdout=subprocess.DEVNULL, check=False).returncode != 0:
            for stale in ("/run/dbus/system_bus_socket", "/run/dbus/pid", "/run/NetworkManager/NetworkManager.pid"):
                if os.path.lexists(stale):
                    os.remove(stale)
            sh("dbus-uuidgen", "--ensure", check=False)
            cls.procs.append(subprocess.Popen(["dbus-daemon", "--system", "--nofork", "--nopidfile"]))
            wait(lambda: os.path.exists("/run/dbus/system_bus_socket"), 10)
        cls.procs.append(subprocess.Popen(["NetworkManager", "--no-daemon"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        if not wait(lambda: subprocess.run(["nmcli", "-t", "general", "status"], capture_output=True, check=False).returncode == 0, 30):
            raise AssertionError("NetworkManager did not start in the tests container")

    @classmethod
    def stop(cls):
        for p in reversed(cls.procs):
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        cls.procs = []


def setUpModule():
    if not WHY:
        Manager.start()


def tearDownModule():
    Manager.stop()


@unittest.skipIf(WHY, WHY)
class Ethernet(unittest.TestCase):
    """eth0 is one end of a virtual cable; the other end is in "house", where a
    DHCP server may or may not run. What netctl.observe() makes of it is what
    the Ethernet-first decision is fed with."""

    def setUp(self):
        self.env = real_env(self, "nmcli")
        self.net = new_net(self.env)
        self.house = Space(self)
        self.procs = []
        self.addCleanup(self.clean)
        sh("ip", "link", "del", "eth0", check=False)
        sh("ip", "link", "add", "eth0", "type", "veth", "peer", "name", "up0")
        sh("ip", "link", "set", "up0", "netns", str(self.house.pid))
        sh("ip", "addr", "add", "10.55.0.1/24", "dev", "up0", ns=self.house.pid)
        sh("ip", "link", "set", "up0", "up", ns=self.house.pid)
        sh("ip", "link", "set", "eth0", "up")

    def clean(self):
        for p in self.procs:
            p.kill()
            p.wait()
        sh("ip", "link", "del", "eth0", check=False)

    def dhcp_server(self):
        p = subprocess.Popen(["nsenter", "-t", str(self.house.pid), "-n", "dnsmasq", "--keep-in-foreground", "--conf-file=/dev/null",
                              "--interface=up0", "--bind-interfaces", "--port=0", "--dhcp-range=10.55.0.50,10.55.0.60,2m",
                              "--dhcp-leasefile=/tmp/house.leases", "--pid-file="],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def see(self):
        return self.net.observe(time.monotonic(), "boot")

    def test_a_cable_without_an_address_then_with_one_then_pulled_then_back(self):
        # 1. a link, nobody gives an address (a switch, a laptop): not a network
        o = wait(lambda: (lambda o: o if o.eth_link else None)(self.see()), 20)
        self.assertTrue(o and o.eth_link, "NetworkManager does not see the cable")
        for _ in range(8):
            o = self.see()
            self.assertTrue(o.eth_link)
            self.assertFalse(o.eth_usable, "a cable without an address counted as a network")
            time.sleep(0.5)
        self.assertTrue(o.eth_busy, "NetworkManager is not trying to get an address")
        self.assertFalse(o.wifi_present)

        # 2. the address comes later: usable
        server = self.dhcp_server()
        o = wait(lambda: (lambda o: o if o.eth_usable else None)(self.see()), 60)
        self.assertTrue(o and o.eth_usable and o.eth_link, "the cable did not become usable with a DHCP server")
        self.assertIn("10.55.0.", sh("ip", "-4", "addr", "show", "dev", "eth0"))
        # ... and that address is where the pages on the normal network are to listen
        self.assertEqual([i for i, a in self.net.lan if a.startswith("10.55.0.") and a.endswith("/24")], ["eth0"], self.net.lan)
        self.assertIn("listen=eth0 10.55.0.", self.net.lan_conf())

        # 3. the cable is pulled
        sh("ip", "link", "set", "up0", "down", ns=self.house.pid)
        o = wait(lambda: (lambda o: o if not o.eth_usable and not o.eth_link else None)(self.see()), 30)
        self.assertTrue(o is not None, "a pulled cable still counts")
        self.assertEqual(self.net.lan, [], "the pages would listen on a cable that is pulled")

        # 4. and put back: usable again, by itself
        sh("ip", "link", "set", "up0", "up", ns=self.house.pid)
        o = wait(lambda: (lambda o: o if o.eth_usable else None)(self.see()), 60)
        self.assertTrue(o and o.eth_usable, "the cable did not come back")
        self.assertIsNone(server.poll())

    def test_no_cable_at_all(self):
        sh("ip", "link", "del", "eth0")
        time.sleep(1)
        o = self.see()
        self.assertFalse(o.eth_link or o.eth_usable or o.eth_busy)
        self.assertFalse(self.net.nm_down)

    def test_networkmanager_not_answering_is_no_network(self):
        env = real_env(self)                    # no nmcli in it at all
        net = new_net(env)
        o = net.observe(time.monotonic(), "boot")
        self.assertTrue(net.nm_down)
        self.assertFalse(o.eth_usable or o.eth_link or o.wifi_present)


@unittest.skipIf(WHY, WHY)
class KeyFiles(unittest.TestCase):
    """What a passphrase or a network name with odd characters becomes, read back by the real NetworkManager."""
    DIR = "/etc/NetworkManager/system-connections"

    def load(self, uuid, text):
        path = "%s/smartspot-%s.nmconnection" % (self.DIR, uuid)
        os.makedirs(self.DIR, mode=0o700, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(sh, "nmcli", "connection", "delete", "uuid", uuid, check=False)
        out = sh("nmcli", "connection", "load", path)
        self.assertNotIn("Could not load", out)

    def get(self, uuid, fields):
        return sh("nmcli", "-s", "-g", fields, "connection", "show", "uuid", uuid).rstrip("\n")

    def test_network_names_and_passphrases_come_back_as_given(self):
        cases = [("Cabin", "a plain passphrase"), ("  spaces  ", "  12345678  "), ("semi;colon=equals#hash", "p;a=s#s\\word!"),
                 ("Café ☕ réseau", "pässphrase-ünïcode"), ("[section]", "[x]=y;z" + "'" + '"'), ("a\\b", "x" * 63)]
        for n, (ssid, psk) in enumerate(cases):
            with self.subTest(ssid):
                uuid = "00000000-0000-4000-8000-%012d" % n
                self.load(uuid, netctl.station_keyfile(uuid, ssid.encode(), psk))
                self.assertEqual(self.get(uuid, "802-11-wireless-security.psk"), psk.replace("\\", "\\\\").replace(":", "\\:"))
                self.assertEqual(self.get(uuid, "802-11-wireless-security.key-mgmt"), "wpa-psk")
                raw = sh("nmcli", "-g", "802-11-wireless.ssid", "connection", "show", "uuid", uuid).rstrip("\n")
                self.assertEqual(raw.replace("\\\\", "\\").replace("\\:", ":"), ssid)
                self.assertEqual(self.get(uuid, "connection.autoconnect"), "yes")

    def test_an_open_and_a_hidden_network(self):
        uuid = "00000000-0000-4000-8000-0000000000aa"
        self.load(uuid, netctl.station_keyfile(uuid, b"Open one", "", hidden=True))
        self.assertEqual(self.get(uuid, "802-11-wireless-security.key-mgmt"), "")
        self.assertEqual(self.get(uuid, "802-11-wireless.hidden"), "yes")

    def test_the_setup_network_is_an_access_point_that_shares_nothing(self):
        env = real_env(self)
        net = new_net(env)
        uuid = net.ident["uuid"]
        self.load(uuid, netctl.ap_keyfile(net.ident, net.cfg))
        self.assertEqual(self.get(uuid, "802-11-wireless.mode"), "ap")
        self.assertEqual(self.get(uuid, "ipv4.method"), "manual")            # not "shared": no NAT, no forwarding
        self.assertEqual(self.get(uuid, "ipv4.addresses"), "192.168.249.1/24")
        self.assertIn(self.get(uuid, "ipv6.method"), ("disabled", "ignore"))
        self.assertEqual(self.get(uuid, "connection.autoconnect"), "no")     # only the controller starts it
        self.assertEqual(self.get(uuid, "802-11-wireless-security.key-mgmt"), "wpa-psk")
        self.assertEqual(self.get(uuid, "802-11-wireless-security.psk"), net.ident["psk"])
        self.assertEqual(self.get(uuid, "802-11-wireless.ssid"), net.ident["ssid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
