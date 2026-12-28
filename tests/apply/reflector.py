"""A SvxReflector that is not one: enough of protocol 2 (plain text) for smartspotd
to sign in, choose a talk group and hear somebody talk, on this machine's loopback.

It keeps what it was told: who signed in and when (the identity a hotspot really
uses, as the other side sees it), the talk group each one chose and the ones it
listens to. What is on the wire: src/refmsg.h.
"""
import hashlib
import hmac
import os
import socket
import struct
import threading
import time

HEARTBEAT, PROTO, DOWNGRADE, CHALLENGE, RESPONSE, AUTH_OK, ERROR = 1, 5, 6, 10, 11, 12, 13
SERVER_INFO, TALKER_START, TALKER_STOP, SELECT_TG, TG_MONITOR = 100, 104, 105, 106, 107
REQUEST_QSY = 109
U_HEARTBEAT, U_AUDIO = 1, 101
SILENCE = b"\xf8\xff\xfe"               # an Opus frame of 20 ms without sound


def text(s):
    b = s.encode()
    return struct.pack(">H", len(b)) + b


class Peer:
    """One hotspot that is connected."""

    def __init__(self, sock, ident):
        self.sock, self.id, self.call, self.tg, self.monitor, self.udp = sock, ident, "", None, [], None
        self.lock = threading.Lock()

    def send(self, kind, body=b""):
        with self.lock:
            self.sock.sendall(struct.pack(">IH", 2 + len(body), kind) + body)


class Reflector:
    def __init__(self, port, keys):
        self.keys = keys                # {callsign: auth key}: who may sign in
        self.logins = []                # (time, callsign) of everybody who was let in
        self.refused = []               # (time, callsign) of everybody who was not
        self.gone = []                  # (time, callsign) of everybody whose connection ended
        self.heard = 0                  # audio packets from hotspots
        self.peers = []
        self.port = port
        self.closing = False
        self.tcp = socket.create_server(("127.0.0.1", port), reuse_port=False)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", port))
        for f in (self._accept, self._datagrams):
            threading.Thread(target=f, daemon=True).start()

    def close(self):
        self.closing = True
        for s in [self.tcp, self.udp] + [p.sock for p in self.peers]:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def _accept(self):
        n = 0
        while not self.closing:
            try:
                s, _ = self.tcp.accept()
            except OSError:
                return
            n += 1
            threading.Thread(target=self._serve, args=(Peer(s, n),), daemon=True).start()

    def _datagrams(self):
        while not self.closing:
            try:
                data, addr = self.udp.recvfrom(4096)
            except OSError:
                return
            if len(data) < 6:
                continue
            kind, ident, _ = struct.unpack(">HHH", data[:6])
            for p in list(self.peers):
                if p.id == ident:
                    p.udp = addr
            if kind == U_AUDIO:
                self.heard += 1

    def _serve(self, p):
        challenge, buf = os.urandom(20), b""
        try:
            while True:
                while len(buf) < 4 or len(buf) < 4 + struct.unpack(">I", buf[:4])[0]:
                    more = p.sock.recv(8192)
                    if not more:
                        return
                    buf += more
                n = struct.unpack(">I", buf[:4])[0]
                kind, body, buf = struct.unpack(">H", buf[4:6])[0], buf[6:4 + n], buf[4 + n:]
                if kind == PROTO:
                    if struct.unpack(">H", body[:2])[0] > 2:
                        p.send(DOWNGRADE, struct.pack(">HH", 2, 0))
                    else:
                        p.send(CHALLENGE, struct.pack(">H", 20) + challenge)
                elif kind == RESPONSE:
                    size = struct.unpack(">H", body[:2])[0]
                    p.call, digest = body[2:2 + size].decode(), body[4 + size:]
                    key = self.keys.get(p.call)
                    if key is None or not hmac.compare_digest(hmac.new(key.encode(), challenge, hashlib.sha1).digest(), digest):
                        self.refused.append((time.monotonic(), p.call))
                        p.send(ERROR, text("Access denied"))
                        return
                    self.logins.append((time.monotonic(), p.call))
                    self.peers.append(p)
                    p.send(AUTH_OK)
                    p.send(SERVER_INFO, struct.pack(">HHHH", 0, p.id, 0, 0))
                elif kind == SELECT_TG:
                    p.tg = struct.unpack(">I", body[:4])[0]
                elif kind == TG_MONITOR:
                    n = struct.unpack(">H", body[:2])[0]
                    p.monitor = list(struct.unpack(">%dI" % n, body[2:2 + 4 * n]))
                elif kind == HEARTBEAT:
                    p.send(HEARTBEAT)
        except OSError:
            pass
        finally:
            if p in self.peers:
                self.peers.remove(p)
                self.gone.append((time.monotonic(), p.call))
            p.sock.close()

    # ---- what a test asks and does ---------------------------------------------------------------

    def who(self):
        """The callsigns that are connected now."""
        return [p.call for p in list(self.peers)]

    def calls(self):
        return [c for _, c in self.logins]

    def drop(self):
        """End every connection, as a reflector that is started again does."""
        for p in list(self.peers):
            try:
                p.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def talk(self, tg, seconds, call="Q9ZZZ", late=0, opus=(SILENCE,)):
        """Somebody talks on a talk group: their callsign, then audio, in real time. The one goes by TCP and the other by UDP: late says after how
        many packets of the audio the callsign comes. opus: the packets, one after the other and then again from the first."""
        def named():
            for p in list(self.peers):
                p.send(TALKER_START, struct.pack(">I", tg) + text(call))
        if not late:
            named()
        end = time.monotonic() + seconds
        seq = 0
        while time.monotonic() < end:
            if late and seq == late:
                named()
            for p in list(self.peers):
                if p.udp:
                    sound = opus[seq % len(opus)]
                    self.udp.sendto(struct.pack(">HHHH", U_AUDIO, p.id, seq & 0xFFFF, len(sound)) + sound, p.udp)
            seq += 1
            time.sleep(0.02)
        for p in list(self.peers):
            p.send(TALKER_STOP, struct.pack(">I", tg) + text(call))
