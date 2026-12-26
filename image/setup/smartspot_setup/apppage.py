# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""/app/ on the unit's normal network: the hotspot from a phone or a computer, with the microphone and the speaker of that in
the place of a radio (web/app/ in the SmartSPOT source; docs/API.md, section 7.2).

What is here is which files that page has, and what a browser may do with them. They are given out as they are, to anybody on
that network, as the dashboard's are: nothing of this unit is in them. All that the page does, it does as somebody who has
signed in with the setup code, and by the same doors as the dashboard (portal.py): the session, the WebSocket /dashboard/ws, and
/dashboard/radio, which it asks for the number that leave to hear and talk is given with. That is all it wants of the radio's
settings: the channel is set on the Radio tab, never from here. The one door of its own is
POST /app/signin: the sign-in of /login, answered in a word or two for a page (or a program) that stays where it is.

A browser gives its microphone to a page that came over HTTPS, and only such a page can be installed: so somebody talks
through private HTTPS (tailhttps.py) or a frontend of the owner's own, and over plain HTTP the page is there to hear and to
select the link. A key that comes that way is not held back as the output test is (radio.py): it is what the page is for,
it takes the setup code, and the hotspot program lets go of it by itself when the sound stops (src/remote.c).
"""

_JS = "text/javascript; charset=utf-8"
FILES = {
    "": ("app/index.html", "text/html; charset=utf-8"),
    "style.css": ("app/style.css", "text/css; charset=utf-8"),
    **{name: ("app/" + name, _JS) for name in ("app.js", "ptt.js", "sound.js", "worklet.js", "sw.js")},
    "manifest.webmanifest": ("app/manifest.webmanifest", "application/manifest+json"),
    "icon.svg": ("app/icon.svg", "image/svg+xml"),
    **{name: ("app/" + name, "image/png") for name in ("icon-180.png", "icon-192.png", "icon-512.png", "icon-full-512.png")},
}


def csp(authority):
    """What the page may do, and its service worker, which goes by the policy that its own file came with: its own files, its
    own WebSocket, and nothing of any other machine. So this goes out with each of them."""
    return ("default-src 'none'; script-src 'self'; worker-src 'self'; manifest-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self' ws://%s wss://%s; form-action 'self'; base-uri 'none'; frame-ancestors 'none'" % (authority, authority))
