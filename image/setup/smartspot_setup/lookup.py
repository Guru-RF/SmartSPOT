# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The address lookup of the dashboard's Links tab: an address or a place in, a
few places with their position out, for a person to pick one from.

There is none unless whoever runs the unit chooses one, and until then the
position is typed in by hand. One of their own in setup.conf, that answers as a
Nominatim does (their own, or one that is run for them):

    geocoder_url = https://geocoder.example.net/

or, for ONE private unit, the public one of OpenStreetMap: by a word there,

    geocoder_url = openstreetmap-public

or switched on by whoever is signed in, on the Links tab, after the page
has said what that means and they have said yes to it (netctl.geocoder()). What
setup.conf says comes first, and the word "off" there means no lookup at all:
the page then offers none.

It is one line, so it is one service: nothing is asked in the place of another
one that is away, has a mistake in its address or was taken out. The public one
is everybody's, and has a usage policy for who asks it
(https://operations.osmfoundation.org/policies/nominatim/), which counts an
application as a whole, wherever it runs: so it is no image's default, its
address is not taken as if it were an owner's service, and with that word come
limits of its own (class _Osm) and what may be asked there: towns and public
places, nothing with a number or an "@" in it (place_query()).

What goes out, and when. One request, when somebody who is signed in presses
"Look up", and at no other moment:

    GET <path>/search?q=<what was typed>&format=jsonv2&addressdetails=1&limit=5

over TLS, the certificate checked, to that one host: a redirect is an error,
a proxy of the environment is not used, and what the browser sent says nothing
about where it goes. (It says whom its page named, and that is only compared:
portal.py.) Nothing about the unit or the person is in it: no cookie, no
callsign, no name, no language. The service sees the text and the address the
unit's network has.

The pages' own service does this (portal.py, a user that may do nothing). The
controller, which runs as root, hands that service the address from setup.conf
as a line of text, and never asks anything of it.

What comes back is not trusted: so many bytes, so many seconds, five places,
and of each a name, a locality and a position, checked and cleaned here. What
was typed and what was found are in no file and no log, and are not kept, with
one exception: what the public service answered stays in this process's memory
for a day, because its policy wants no question twice.
"""
import collections
import io
import ipaddress
import json
import math
import re
import socket
import threading
import time
import unicodedata
import urllib.parse

TIME = 8.0                      # s for one lookup: the name, the connection, all of the answer
MAX_ANSWER = 256 * 1024         # bytes of an answer
MAX_QUERY = 200                 # characters of what is typed
PLACES = 5                      # places one lookup gives
BURST, EVERY = 5, 2.0           # lookups of the whole unit: this many at once, then one more every so many s
AT_ONCE = 2                     # ... and so many under way

# OpenStreetMap's public service: its policy allows one request a second at the very most, nothing in bulk, and not the same one again
OSM_PAUSE = 1.5                 # s after one has ended before the next
OSM_BURST, OSM_EVERY = 10, 60.0     # this many in a row, then one more every so many s
OSM_KEEP, OSM_KEPT = 86400.0, 50    # s an answer is given again, and how many are kept
OSM_REST = 300.0                # s without a request once it has said that it had enough

LOCALITY = ("city", "town", "village", "hamlet", "municipality", "county")     # of an answer's address: the first that is there
HOST = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
PUBLIC = re.compile(r"(.*\.)?(openstreetmap\.org|osm\.org|osmfoundation\.org)")

AWAY = "the address service could not be reached"
SLOW = "the address service did not answer in time"
NOT_IT = "the address service's certificate is not one this unit trusts"
NONSENSE = "the answer of the address service was not understood"
TOO_MUCH = "the address service sent more than an answer can be"
MANY = "too many lookups at once: wait a few seconds"
PUBLIC_ONLY = "this goes to a public service, so a town or a public place, without numbers and without '@'; an exact position is typed in by hand"
SOON = "one lookup at a time, with a pause after it: try again in a moment"
ENOUGH = "that is enough for a public service for now: one more in a minute"
RESTS = "OpenStreetMap's public service wants no more questions right now: wait five minutes, or type the position in by hand"

# public: OpenStreetMap's, which is everybody's
Provider = collections.namedtuple("Provider", "host port path public", defaults=(False,))
OSM_WORD = "openstreetmap-public"
OFF_WORD = "off"                # setup.conf: no address lookup, and the pages offer none
OSM = Provider("nominatim.openstreetmap.org", 443, "", True)
# Who is asking. The policy of the public one wants the application by its name; whose unit it is and where is nobody's business.
AGENT, OSM_AGENT = "smartspot-setup", "SmartSPOT-setup (one private unit; towns and public places, looked up by hand)"


class Failed(Exception):
    """No places, and why, in words for the person who asked. code: the HTTP status the page answers with. status: the one the
    service answered with, when that is why."""

    def __init__(self, text, code=502, status=0):
        super().__init__(text)
        self.code, self.status = code, status


# ---- where it goes -------------------------------------------------------------------------------

def provider(text):
    """The service at this address, or the public one for its word; ValueError says what is wrong with it."""
    if text == OSM_WORD:
        return OSM
    m = re.fullmatch(r"https://(%s)(?::([0-9]{1,5}))?((?:/[A-Za-z0-9._~-]+)*)/?" % HOST, text) if isinstance(text, str) and len(text) <= 300 else None
    if m is None or len(m.group(1)) > 253 or set(m.group(3).split("/")) & {".", ".."} or not 0 < int(m.group(2) or 443) < 65536:
        raise ValueError("https://<name>, with a port and a path if it has them, in small letters, and nothing else: no user, no '?', no '#'")
    if PUBLIC.fullmatch(m.group(1)):
        raise ValueError("OpenStreetMap's public service is not taken by its address, because of its usage policy: name one of your own, "
                         "or read in image/README.md what %s is for" % OSM_WORD)
    return Provider(m.group(1), int(m.group(2) or 443), m.group(3))


def shown(where):
    """What a person is told about where a question goes."""
    return where.host if where.port == 443 else "%s:%d" % (where.host, where.port)


# ---- text ----------------------------------------------------------------------------------------

def _line(text):
    """One line that can be read: what has no shape of its own is gone, whatever separates is a space."""
    out = []
    for c in text:
        if c.isprintable():
            out.append(c)
        elif unicodedata.category(c) in ("Cc", "Zs", "Zl", "Zp"):
            out.append(" ")
    return " ".join("".join(out).split())


def query(text):
    """What was typed, as it is looked up."""
    text = _line(text) if isinstance(text, str) else ""
    if not text:
        raise Failed("type an address or a place first", 400)
    if len(text) > MAX_QUERY:
        raise Failed("that is too long: %d characters at most" % MAX_QUERY, 400)
    return text


def place_query(text):
    """... when it goes to the public service: the name of a town or of a place that everybody knows. With nothing that has a digit in it no house
    number, postcode, telephone number, callsign or position leaves the unit, and without "@" no e-mail address."""
    text = query(text)
    if "@" in text or any(c.isdigit() for c in text):
        raise Failed(PUBLIC_ONLY, 400)
    return text


def _locality(text):
    """The name of a town, as the node's location can be in the configuration: 63 bytes, and nothing in it that
    would start a comment there."""
    text = " ".join(re.sub(r"[#;]", " ", _line(text)).split()) if isinstance(text, str) else ""
    return text.encode("utf-8")[:63].decode("utf-8", "ignore").strip()


# ---- what is made of an answer -------------------------------------------------------------------

def _degrees(v, limit):
    """A latitude or longitude, or None."""
    if isinstance(v, str):
        if not re.fullmatch(r"[-+]?[0-9]{1,3}(\.[0-9]{1,30})?", v.strip()):
            return None
    elif isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        v = float(v)
    except (ValueError, OverflowError):
        return None
    return v if math.isfinite(v) and abs(v) <= limit else None


def _plain(v):
    """Six decimals are ten centimetres; what is zero behind them is left out."""
    text = ("%.6f" % v).rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def locator(lat, lon):
    """The six characters of the Maidenhead locator of a position. Its squares do not hold their own upper edge: the
    north pole and 180 degrees east are in the last ones."""
    y = min(max(round((lat + 90) * 1000000), 0), 180000000 - 1)
    x = min(max(round((lon + 180) * 1000000), 0), 360000000 - 1)
    a = "ABCDEFGHIJKLMNOPQRSTUVWX"
    return (a[x // 20000000] + a[y // 10000000] + str(x % 20000000 // 2000000) + str(y % 10000000 // 1000000) +
            a[x % 2000000 * 24 // 2000000] + a[y % 1000000 * 24 // 1000000])


def _place(entry):
    """What the page gets of one entry of an answer, or None when it cannot be used."""
    if not isinstance(entry, dict):
        return None
    lat, lon = _degrees(entry.get("lat"), 90), _degrees(entry.get("lon"), 180)
    name = _line(entry["display_name"])[:200].strip() if isinstance(entry.get("display_name"), str) else ""
    if lat is None or lon is None or not name:
        return None
    address = entry.get("address")
    towns = [_locality(address.get(k)) for k in LOCALITY] if isinstance(address, dict) else []
    lat, lon = _plain(lat), _plain(lon)
    return {"name": name, "place": next((t for t in towns if t), ""), "latitude": lat, "longitude": lon, "locator": locator(float(lat), float(lon))}


def matches(data):
    """(the places in an answer, five at most, and whose data it says it is)."""
    try:
        got = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Failed(NONSENSE) from None
    if not isinstance(got, list):
        raise Failed(NONSENSE)
    places, credit = [], ""
    for entry in got[:50]:
        p = _place(entry)
        if p is None or p in places:
            continue
        if not places and isinstance(entry.get("licence"), str):
            credit = _line(entry["licence"])[:160]
        places.append(p)
        if len(places) == PLACES:
            break
    if got and not places:
        raise Failed(NONSENSE)
    return places, credit


# ---- asking --------------------------------------------------------------------------------------

def _left(end):
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


class _Wire:
    """The connection as http.client has it: every read gets what is left of the time for all of it, and all of
    them together so many bytes, whatever the other side does."""

    def __init__(self, sock, end):
        self.sock, self.end = sock, end

    def sendall(self, data):
        self.sock.settimeout(_left(self.end))
        self.sock.sendall(data)

    def makefile(self, _mode):
        return io.BufferedReader(_Reader(self.sock, self.end))

    def close(self):                # _fetch does
        pass


class _Reader(io.RawIOBase):
    def __init__(self, sock, end):
        super().__init__()
        self.sock, self.end, self.budget = sock, end, MAX_ANSWER + 65536

    def readable(self):
        return True

    def readinto(self, b):
        self.sock.settimeout(_left(self.end))
        n = self.sock.recv_into(b)
        self.budget -= n
        if self.budget < 0:
            raise Failed(TOO_MUCH)
        return n


def _addresses(where):
    """Where that is, as the unit's name server has it: four addresses at most. The public service is on the Internet. An address of this network or
    of the unit itself (a name server that redirects, a network that wants a sign-in first) is not it, and is not asked."""
    found = socket.getaddrinfo(where.host, where.port, type=socket.SOCK_STREAM)
    if where.public:
        found = [x for x in found if ipaddress.ip_address(x[4][0]).is_global]
    return found[:4]


def _connect(where, end):
    why = None
    for family, kind, proto, _, address in _addresses(where):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(_left(end), 4.0))
            sock.connect(address)
            return sock
        except OSError as e:
            sock.close()
            why = e
    raise why or OSError("no address")


def _fetch(where, text, end):
    """The bytes the service answers with. Imports what it needs itself: the controller reads this file too, for the
    setting, and does without."""
    import http.client              # pylint: disable=import-outside-toplevel
    import ssl                      # pylint: disable=import-outside-toplevel
    sock = None
    try:
        sock = _connect(where, end)
        sock.settimeout(_left(end))
        context = ssl.create_default_context()      # the certificate authorities of this unit; the name has to be right
        sock = context.wrap_socket(sock, server_hostname=where.host)
        conn = http.client.HTTPSConnection(where.host, where.port, context=context)
        conn.sock = _Wire(sock, end)
        conn.request("GET", where.path + "/search?" + urllib.parse.urlencode(
            (("q", text), ("format", "jsonv2"), ("addressdetails", "1"), ("limit", str(PLACES)))),
                     headers={"User-Agent": OSM_AGENT if where.public else AGENT, "Accept": "application/json", "Connection": "close"})
        r = conn.getresponse()
        if r.status != 200:
            raise Failed("the address service answered with an error (%d)" % r.status, status=r.status)
        if r.length is not None and r.length > MAX_ANSWER:
            raise Failed(TOO_MUCH)
        data = b""
        while len(data) <= MAX_ANSWER:
            chunk = r.read1(16384)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_ANSWER:
            raise Failed(TOO_MUCH)
        if r.length:                # it ended before all of it was there
            raise Failed(NONSENSE)
        return data
    except ssl.SSLCertVerificationError:
        raise Failed(NOT_IT) from None
    except TimeoutError:
        raise Failed(SLOW, 504) from None
    except http.client.HTTPException:
        raise Failed(NONSENSE) from None
    except (OSError, UnicodeError):
        raise Failed(AWAY) from None
    finally:
        if sock is not None:
            sock.close()


def ask(where, text, seconds=None, over=lambda: None):
    """The places for this text, as matches() gives them. Nobody waits longer than that many seconds (TIME), whatever
    the service or the name server does. over() is called when the lookup has really ended."""
    end = time.monotonic() + (TIME if seconds is None else seconds)
    got, done = [], threading.Event()

    def work():
        try:
            got.append(matches(_fetch(where, text, end)))
        except Failed as e:
            got.append(e)
        except Exception:           # pylint: disable=broad-except
            got.append(Failed(NONSENSE))
        finally:
            over()
            done.set()

    try:
        threading.Thread(target=work, name="lookup", daemon=True).start()
    except RuntimeError:
        over()
        raise Failed(MANY, 429) from None
    if not done.wait(max(0.0, end - time.monotonic()) + 0.3):
        raise Failed(SLOW, 504)     # the name server, most likely: that cannot be interrupted, and ends by itself
    if isinstance(got[0], Failed):
        raise got[0]
    return got[0]


class _Osm:
    """Takes the lookups that go to OpenStreetMap's public service, of everybody at this unit's pages together.

    One at a time, and the next one no sooner than OSM_PAUSE after the last has really ended: counted from its beginning, one that a slow name server
    held up and the one after it could reach the service in the same second. OSM_BURST in a row, then one every OSM_EVERY. What it answered is given
    again for OSM_KEEP, without asking. And when it says that it had enough, or is in trouble itself, it is left alone for OSM_REST."""

    def __init__(self, clock):
        self.clock, self.lock = clock, threading.Lock()
        self.turns, self.since = float(OSM_BURST), None
        self.busy, self.free, self.why = False, None, SOON      # one is under way; before that moment nothing is asked; what is said then
        self.kept = collections.OrderedDict()                   # question -> (until when, the answer), the one that was wanted last at the end

    def forget(self):
        with self.lock:
            self.kept = collections.OrderedDict()               # a new one: what is still under way goes into the old one

    def _over(self):
        with self.lock:
            self.busy, self.free, self.why = False, self.clock() + OSM_PAUSE, SOON

    def ask(self, where, text):
        text = place_query(text)
        key = text.casefold()
        with self.lock:
            now, kept = self.clock(), self.kept
            for old in [k for k, (until, _) in kept.items() if until <= now]:
                del kept[old]
            if key in kept:
                kept.move_to_end(key)
                return kept[key][1]
            if self.since is not None:
                self.turns = min(float(OSM_BURST), self.turns + max(0.0, now - self.since) / OSM_EVERY)
            self.since = now
            if self.busy or (self.free is not None and now < self.free):
                raise Failed(SOON if self.busy else self.why, 429)
            if self.turns < 1:
                raise Failed(ENOUGH, 429)
            self.busy, self.turns = True, self.turns - 1
        try:
            got = ask(where, text, over=self._over)
        except Failed as e:
            if e.status in (403, 429) or e.status >= 500:
                with self.lock:
                    self.free, self.why = self.clock() + OSM_REST, RESTS
            raise
        with self.lock:
            kept[key] = self.clock() + OSM_KEEP, got
            if len(kept) > OSM_KEPT:
                kept.popitem(last=False)
        return got


class Desk:
    """Takes the lookups of everybody at this unit's pages: no more than a person types, and not many under way."""

    def __init__(self, clock):
        self.clock, self.lock = clock, threading.Lock()
        self.turns, self.since = float(BURST), None
        self.places = threading.BoundedSemaphore(AT_ONCE)
        self.osm = _Osm(clock)

    def forget(self):
        """Another service was chosen, or none: what the public one answered is not given any more."""
        self.osm.forget()

    def ask(self, where, text):
        if where.public:
            return self.osm.ask(where, text)
        text = query(text)          # what cannot be looked up costs no turn
        with self.lock:
            now = self.clock()
            if self.since is not None:
                self.turns = min(float(BURST), self.turns + max(0.0, now - self.since) / EVERY)
            self.since = now
            if self.turns < 1 or not self.places.acquire(blocking=False):
                raise Failed(MANY, 429)
            self.turns -= 1
        return ask(where, text, over=self.places.release)
