# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""What a setting may be. Every value that came from outside (the setup pages,
a file on the boot partition, a command line) passes through here before
anything uses it.

A Refused says why, in words for the person who typed it. It never repeats a
secret: not a passphrase, not a key.
"""
import re


class Refused(Exception):
    """What was asked cannot be done; the text is for the person who asked."""


def clean(s, limit=255):
    """A string from somewhere else, fit to show on a page or in the log."""
    return "".join(c if c.isprintable() else "?" for c in str(s))[:limit]


def ssid(text):
    """The bytes of a Wi-Fi network name."""
    if not isinstance(text, str) or not text:
        raise Refused("Give the name of the Wi-Fi network (the SSID)")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("The network name is not valid text") from None
    if len(raw) > 32:
        raise Refused("A network name is 32 bytes at most")
    if any(not c.isprintable() for c in text):
        raise Refused("The network name has a character in it that cannot be typed")
    return raw


def passphrase(text):
    """A WPA passphrase: 8 to 63 characters, or the 64 hex digits of the key itself."""
    if not isinstance(text, str):
        raise Refused("Give the Wi-Fi passphrase")
    if re.fullmatch(r"[0-9A-Fa-f]{64}", text):
        return text
    try:
        n = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise Refused("The Wi-Fi passphrase is not valid text") from None
    if n < 8:
        raise Refused("A Wi-Fi passphrase has 8 characters or more")
    if n > 63:
        raise Refused("A Wi-Fi passphrase has 63 characters at most")
    if any(not c.isprintable() for c in text):
        raise Refused("The Wi-Fi passphrase has a character in it that cannot be typed")
    return text


def country(text):
    """An ISO 3166-1 alpha-2 country code, for the Wi-Fi regulatory domain. '' is none."""
    text = (text or "").strip().upper()
    if not text:
        return ""
    if not re.fullmatch(r"[A-Z]{2}", text):
        raise Refused("The country is its two-letter code, as in BE, NL, DE, GB, US")
    return text


def callsign(text):
    """The node's callsign as smartspotd takes it: OR0Z-HS2, ON0OWN, ..."""
    text = (text or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{3,12}(-[A-Z0-9]{1,8})?", text) or len(text) > 31:
        raise Refused("A callsign is letters and digits, optionally with a suffix after '-': ON0OWN, OR0Z-HS2")
    base = text.split("-")[0]
    if not re.search(r"[0-9]", base) or not re.search(r"[A-Z]", base):
        raise Refused("A callsign has letters and at least one digit")
    if base == "N0CALL":
        raise Refused("N0CALL is the placeholder: give your own callsign")
    return text


def hostname(text):
    text = (text or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", text):
        raise Refused("A host name is letters, digits and '-', 63 at most, and does not start or end with '-'")
    return text


def setup_passphrase(text):
    """The operator's own passphrase for the setup network: the same rules as
    any WPA passphrase, and long enough that it is not guessed."""
    text = passphrase(text)
    if len(text) < 12:
        raise Refused("The passphrase of the setup network has 12 characters or more")
    return text


def setup_code(text):
    """The operator's own setup code: 12 to 63 characters that can be typed."""
    if not isinstance(text, str):
        raise Refused("Give the setup code")
    text = text.strip()
    if len(text) < 12:
        raise Refused("A setup code has 12 characters or more")
    if len(text) > 63:
        raise Refused("A setup code has 63 characters at most")
    if any(not c.isprintable() for c in text):
        raise Refused("The setup code has a character in it that cannot be typed")
    return text


def yesno(text, what):
    v = (text or "").strip().lower()
    if v in ("1", "yes", "on", "true"):
        return True
    if v in ("0", "no", "off", "false"):
        return False
    raise Refused("%s is yes or no" % what)
