# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The radio of the hotspot program, for the dashboard's Radio tab behind the
setup pages: its channel, the two audio levels, the calibration of the receive
level, what the S-meter is read for, the output test and the internal parrot.
And for its Control tab: leave to listen. And for /app/ (apppage.py): leave to
hear and to talk there in the place of the radio.

The hotspot program has the radio module and the sound card open, so it is the
one that sets them: it is asked through a socket of its own
(/run/smartspotd/radio.sock, src/radioctl.h), which only root can open. It
looks at what is asked by its own rules (the band of the module, the limits of
the owner, what the codec has, what goes on: src/radioctl.h has the table; what
is received stands in the way of the output test only), reads back what it set,
and says so. Only then is the same written to its configuration, so
that the next start has it too:

  channel   freq_rx, freq_tx, bandwidth, ctcss_tx in the first [radio.*], and band
            (auto, uhf, vhf) when the page says something about it. The hotspot
            program takes another band only together with a channel that is in it
  squelch   squelch in the first [radio.*]: the module's squelch level, a whole number
            from 1 to 8 (8: only a clear signal opens it). Given to the module as a
            channel is, on the channel it has, also while somebody is received; the
            page says which level it showed, and when that is not the one the program
            has any more, nothing is set. A level of 0 that a configuration has by hand
            (always open) is shown as it is, and stays until a level is chosen here
  level     one of LEVEL_KEYS in [audio]; which one, the hotspot program says. The transmit
            level of the TI codec is the gain of its analog line-out driver (ti_lo_gain).
            The digital volume of its converter (ti_output) is no level to choose: the
            hotspot program keeps it at -1.0 dB, and nothing here ever asks for another one
  cal       the hotspot program listens for 20 s of speech and says which input
            gain that needs. It is set, written, and the hotspot program told
            that it was: without that last word it takes the gain back by itself
  smeter    smeter_notenna2 in the first [radio.*]: true is the dummy load, false an
            external antenna. Only the dashboard's S-meter is another one; the two
            ends of the dummy load (smeter_rssi_lo, smeter_rssi_hi) are not set here
            and stay what they are, whichever of the two it is read for
  test      nothing is written, ever. One test tone or two at once on the transmitter, for
            TEST_MAX at most: the hotspot program ends it then, and within two seconds
            when nobody asks for it to go on. Whoever starts it says each time that the
            transmitter may be keyed, and a start that had to wait somewhere is none.
            [audio] output_test left out is on, for the unit's own network only: a start
            that came through the owner's HTTPS frontend ("where": "front", which the pages
            know by the socket it came in on, never by what a request says) needs the
            owner's own output_test = on. Written off, there is none from anywhere
  listen    nor here: a number made here is told to the hotspot program and to who
            asked. Whoever shows it on the control port within ten seconds may hear
            there, once, what the radio receives or sends (src/control.c)
  remote    the same for a session of /app/: whoever shows it may hear there, and take
            the key when the channel is free (src/remote.h). Nothing is keyed here
  parrot    nor here: the internal parrot, the same as #2# on the radio, armed or
            disarmed. Arming keys nothing: the next over on the radio is played back
            when it ends; one that is on while it is armed goes on as it was. The
            hotspot program does not arm it while it transmits, or while something
            else has the radio (src/radioctl.h); disarming it is always taken. It
            is off at every start of the program

  ctcss     the CTCSS tab: [ctcss] map, announce and announce_follow (on, off), announce_tone
            (radio, none or a tone) and one line tone.<Hz> = <link> <talkgroup> for each tone that stands
            for a talkgroup. The dashboard keeps the memory name in a comment beside that
            line. Both go away when the mapping is removed.
            The tones are made and found by the hotspot program itself ([ctcss] software,
            which is not set here), so it takes this over as it runs and the module is not
            touched. The radio's own tone is the channel's (above), and only shown there

When the configuration cannot be written, the radio is given back what it had.
A value that is the same already is neither set nor written. Every other line
of the file stays byte for byte as it is: a change of channel does not write a
squelch level, nor does a page from before there was one. An RX tone in it keeps
counting; it is not set here, and whether there is one is told, so that nobody
looks for a fault.

A save of the links that is on its way into the hotspot program (apply.py) goes
on: what is set here is no reason for it to wait for a start by hand
(take_tuned() in src/apply.c), and it stays when that save is taken back.

None of this is for who is not signed in, and none of it is on the hotspot
program's control port.
"""
import json
import os
import re
import secrets
import socket
import stat
import time

from . import links, nodeconf
from .store import read_text, write_file
from .validate import Refused, clean

SOCKET = "/run/smartspotd/radio.sock"
WAIT = {"channel": 25, "squelch": 25}       # s: the module is slow, and is asked again when it did not take it
SQUELCH = (1, 8)                # what the page may choose; 8 when the configuration does not say (src/config.c)
LEVEL_KEYS = ("capture_pct", "headphone_pct", "ti_input", "ti_lo_gain")
MAX_ANSWER = 16 * 1024
CAL_PHASES = ("wait", "measure", "ready", "set", "over")
SMETER = {"dummy": "true", "external": "false"}     # what smeter_notenna2 is for each of the two
BANDS = ("auto", "uhf", "vhf")                      # band = ... in the configuration
BAND_FROM = ("manual", "board", "channel", "default")       # what says the band that is in use (src/config.h)
TONES = {"one": "1 kHz", "two": "700 and 1900 Hz"}          # the output test (src/audio.h)
MODEL = "RF.Guru Hotspot UHF 5th gen"   # the owner's name for one hardware, given only by MODEL_RULE (_model)
VHF_MODEL = "RF.Guru Hotspot VHF 5th gen"
MODEL_RULE = {"firmware": "SA818S_V1.2", "codec": "tlv320aic3204"}
BOARD_MODELS = {"uhf": MODEL, "vhf": VHF_MODEL}
POLICIES = ("default", "on", "off")     # [audio] output_test: left out (on, the unit's own network only), written on, written off
WHERE = ("lan", "front")                # where a start comes from: the unit's own network, or the owner's HTTPS frontend
LOCAL_ONLY = ("Only from the unit's own network: through the HTTPS frontend, only once the owner of the unit "
              "has switched the output test on in its configuration")
TEST_MAX = 300000               # ms: ENGINE_TEST_MS of src/engine.h
START_WITHIN = 3                # s: a test that was asked for longer ago than this is not started any more
UNSAID = {"ti_output": 125, "ti_lo_gain": 6}    # [audio]: what the hotspot program starts with when there is no line for it (src/config.h)
OLD = "The hotspot program that runs does not know this yet: it has to be started again"
AWAY = "The hotspot program does not answer for its radio: it does not run, or is starting"

# The radio defaults: per hardware model (MODEL, by MODEL_RULE: _model()), the receive and transmit levels
# and nothing else. Each is (the key in [audio] that the hotspot program names for that level, its
# value in the codec's own steps, the dB that is: what the page shows). converter: what comes before the transmit level, the
# digital volume, which the hotspot program keeps where it is; its line is written with the two, so that a file from before
# says what is so. A model that is not here has none, and nothing
# is guessed for another firmware, band, codec or board. Another model: one more entry, with its own measurements.
# RF.Guru Hotspot UHF 5th gen: +23.5 dB receive (47 half-dB steps) for software de-emphasis with the module flat.
# Transmit: one unit, narrow FM, 2026-12-20 (gen5-uhf-output-cal/MEASURE-HANDOFF.md), all of it with the line-out driver at
# 0 dB (ti_lo_gain 6). The owner chose -1.0 dB for the converter
# (125), one step under the -0.5 dB of the calibration: an RFOne cross-check of that unit (gen5-uhf-rfone-crosscheck/
# MEASURE2-HANDOFF.md) measured its 1 kHz test tone (-12 dBFS) at 524.9 Hz deviation there; a straight line from there to
# full scale, with the whole CTCSS wave, makes 2350 to 2377 Hz peak: 123 to 150 Hz under 2500 Hz (at -0.5 dB: 6 to 35 Hz
# under). That full-scale peak is extrapolated, not measured, and it is one unit: no promise for other units of the model.
# The line-out driver turned up, 2026-12-25 (docs/ARCHITECTURE.md): tones of -12 dBFS are clean up to +12 dB, where the page
# ends, but voice is overdriven there already. The page can set that, and it is no default.
DEFAULTS = {
    MODEL: {"name": "rf-guru-hotspot-uhf-5th-gen", "input": ("ti_input", 47, 23.5), "converter": ("ti_output", 125, -1.0),
            "output": ("ti_lo_gain", 6, 0.0)},
    VHF_MODEL: {"name": "rf-guru-hotspot-vhf-5th-gen", "input": ("ti_input", 57, 28.5), "converter": ("ti_output", 125, -1.0),
                "output": ("ti_lo_gain", 7, 1.0)},
}
NO_MODEL = ("There are no radio defaults for this hardware: only for a model that the unit knows by its firmware, its board "
            "and its codec together")
NO_LEVELS = "The levels of this sound card are not the ones the radio defaults were measured with"
NO_FILE = "The configuration of the hotspot program cannot be read here"
# A card fresh from the image has no level of the codec in its configuration, and what the codec's set-up gives it (ti-audio)
# is made for no radio. This note says that a card is such a one: image/customize.sh writes it into the images for the TI
# codec, and a confirmed bench reset restores it. first() goes by it, once; a unit brought up to date in place never had it.
FIRST = "/etc/smartspot-setup/radio-levels-new"
FIRST_KEYS = ("ti_input", "ti_output", "ti_lo_gain")
STALE = "The radio defaults or the levels of this unit are other ones now than the page showed: the page shows them again"


def _tell(env, line):
    """What the hotspot program answers; Refused with its own words when it says no."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(WAIT.get(line.split()[0], 4))
        s.connect(env.p(SOCKET))
        s.sendall(line.encode("ascii") + b"\n")
        data = b""
        while b"\n" not in data and len(data) <= MAX_ANSWER:
            chunk = s.recv(8192)
            if not chunk:
                break
            data += chunk
        ans = json.loads(data.decode("utf-8"))
    except (OSError, ValueError):
        raise Refused(AWAY) from None
    finally:
        s.close()
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        raise Refused(clean(ans.get("error", "") if isinstance(ans, dict) else "", 200) or AWAY)
    return ans


def _int(v, lo, hi):
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise Refused(AWAY)
    return v


def _db(v):
    return round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and -200 <= v <= 200 else None


def _level(v):
    if not isinstance(v, dict) or v.get("key") not in LEVEL_KEYS or v.get("unit") not in ("percent", "steps"):
        return None
    out = {"value": _int(v.get("value"), 0, 255), "min": _int(v.get("min"), 0, 255), "max": _int(v.get("max"), 0, 255),
           "unit": v["unit"], "key": v["key"]}
    if _db(v.get("db")) is not None and _db(v.get("db_step")) is not None:
        out["db"], out["db_step"] = _db(v["db"]), _db(v["db_step"])
    return out


def _smeter(v):
    """What the S-meter is read for, with the two ends of the dummy load; None from a hotspot program from before this."""
    if not isinstance(v, dict) or not isinstance(v.get("profile"), str) or v["profile"] not in SMETER:
        return None
    if not all(isinstance(v.get(k), int) and not isinstance(v[k], bool) and abs(v[k]) < 1000000 for k in ("lo", "hi")):
        return None
    return {k: v[k] for k in ("profile", "lo", "hi")}


def _span(v):
    return isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and not isinstance(x, bool) and 0 < x < 1 << 32 for x in v)


def _band(r):
    """Beside the band in use: the owner's word about it, what says it, what the board says, and what may be set in each
    (None: nothing). Nothing at all from a hotspot program from before this."""
    lim = r.get("limits")
    if (r.get("band_set") in BANDS and r.get("band_from") in BAND_FROM and r.get("board_band") in ("none", "uhf", "vhf") and
            isinstance(lim, dict) and all(k in lim and (lim[k] is None or _span(lim[k])) for k in ("uhf", "vhf"))):
        return {"band_set": r["band_set"], "band_from": r["band_from"], "board_band": r["board_band"], "limits": {k: lim[k] for k in ("uhf", "vhf")}}
    return dict.fromkeys(("band_set", "band_from", "board_band", "limits"))


def _test(t):
    """The output test: may there be one, by whose word (POLICIES), for how long at most, and which is on ("": none). mode
    None: the hotspot program is from before there were two of them, and has to be started again first. One from before
    there was a word for it had the test only when the owner had written it on; a word that is none of POLICIES counts
    for the unit's own network at most."""
    mode, policy = t.get("mode"), t.get("policy")
    if "policy" not in t:
        policy = "on" if t.get("allowed") is True else "off"
    elif not isinstance(policy, str) or policy not in POLICIES:
        policy = "default" if t.get("allowed") is True else "off"
    return {"allowed": t.get("allowed") is True and policy != "off", "policy": policy, "max_ms": _int(t.get("most_ms", t.get("max_ms")), 0, TEST_MAX),
            "mode": mode if isinstance(mode, str) and mode in ("", *TONES) else None,
            "left_ms": _int(t.get("left_ms"), 0, TEST_MAX), "ended": clean(t.get("ended", ""), 60)}


def _model(r, band, au):
    """The owner's name for this hardware (MODEL), by the owner's rule and nothing less: the module's firmware is exactly
    MODEL_RULE's, letter for letter and all of what it said (the hotspot program says whether it had to leave something
    out); the board itself says UHF or VHF by its pins (board_band: not the band that is set, nor what Auto makes of nothing);
    and the codec the hotspot program found by its controls on the sound card is the TI one. Anything else, missing,
    or from a hotspot program from before this: "" (the page says that it is not known). The firmware's name alone is
    no proof of the hardware, and the board's generation the hotspot program logs is not used."""
    if (r.get("firmware") == MODEL_RULE["firmware"] and r.get("firmware_whole") is True and au.get("codec") == MODEL_RULE["codec"]):
        return BOARD_MODELS.get(band.get("board_band"), "")
    return ""


def _squelch(v):
    """The module's squelch level, 0 to 8 (0: set by hand, always open); None: a hotspot program that does not tell."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 8 else None


def _parrot(p):
    """The internal parrot: armed, and playing an over back now. None: the hotspot program is from before the Radio tab
    could arm it."""
    if not isinstance(p, dict):
        return None
    return {"armed": p.get("armed") is True, "playing": p.get("playing") is True}


def get(env):
    """What the radio has now, and what may be set: these fields and no other. firmware is what the module calls its
    firmware (a hotspot program from before this said "module"); what the module is, nothing tells. model is the
    owner's name for the hardware when all of _model() is so, and "" else. defaults: _defaults()."""
    a = _tell(env, "get")
    return dict(_view(a), defaults=_defaults(a, _conf_text(env)))


def _view(a):
    r, au, t = (a.get(k) if isinstance(a.get(k), dict) else {} for k in ("radio", "audio", "test"))
    tones = [x for x in r.get("tones", []) if isinstance(x, str) and re.fullmatch(r"[0-9]{2,3}\.[0-9]", x)][:60]
    band = _band(r)
    return {
        "radio": {**band, "model": _model(r, band, au), "firmware": clean(r.get("firmware", r.get("module", "")), 40), "band": "vhf" if r.get("band") == "vhf" else "uhf",
                  "rx_hz": _int(r.get("rx_hz"), 1, 1 << 32), "tx_hz": _int(r.get("tx_hz"), 1, 1 << 32), "wide": r.get("wide") is True,
                  "tx_tone": r["tx_tone"] if r.get("tx_tone") in tones else "off", "tones": tones,
                  "rx_tone_set": r.get("rx_tone_set") is True, "own_limits": r.get("own_limits") is True,
                  "squelch": _squelch(r.get("squelch")),
                  "min_hz": _int(r.get("min_hz"), 0, 1 << 32), "max_hz": _int(r.get("max_hz"), 0, 1 << 32)},
        "audio": {"codec": clean(au.get("codec", ""), 24), "input": _level(au.get("input")), "output": _level(au.get("output")),
                  "voice_gate": au.get("voice_gate") is True},
        "test": _test(t),
        "cal": isinstance(a.get("cal"), dict) and a["cal"].get("on") is True,
        "cal_stuck": isinstance(a.get("cal"), dict) and a["cal"].get("stuck") is True,      # the codec does not take its gain back
        "quiet": a.get("quiet") is True,
        "smeter": _smeter(a.get("smeter")),
        "parrot": _parrot(a.get("parrot")),
    }


def _conf_text(env):
    """The configuration as it is now; None when there is none that can be read."""
    try:
        return links._load(env)[1]
    except (OSError, Refused):
        return None


def _lines(p):
    """What a model's entry writes in [audio]: (key, value) of each, both levels and the converter's volume between them."""
    return tuple(p[w][:2] for w in ("input", "converter", "output"))


def _profile_id(p):
    """What a page is shown and sends back: the model's entry and its values, so that other defaults are another id."""
    return "%s:%s" % (p["name"], ",".join("%s=%d" % x for x in _lines(p)))


def _file_int(text, key):
    """The value of [audio] key that the configuration gives the next start: the last line of it, a whole number as strtol()
    takes it all (src/config.c), or what no line means (UNSAID); None: no value, or none the hotspot program would take."""
    said = [v for sec, k, v in _scan(text) if sec == "audio" and k == key]
    if not said:
        return UNSAID.get(key)
    return int(said[-1]) if re.fullmatch(r"[+-]?[0-9]{1,9}", said[-1]) else None


def _digital(au):
    """A hotspot program from before ti_lo_gain: what it calls the output level of the TI codec is the digital volume of its
    converter. That is not set from here, and a step of the line-out driver would make it all but silent."""
    return isinstance(au.get("output"), dict) and au["output"].get("key") == "ti_output"


def _dbs(db):
    return "%+.1f dB" % db if db else "0.0 dB"


def _defaults(a, text):
    """The radio defaults of this unit, from what the hotspot program says (`get`) and the configuration (text; None when
    it cannot be read): {"id", "model", "input", "output", "applied", "why"}. id "": none for this hardware (NO_MODEL).
    input and output: {"key", "value", "db"} of the model's entry. applied: the codec has both now, and the configuration
    has both for the next start, and no other volume of the converter. why "": they can be restored; else why not, in words
    for the page: a hotspot program that cannot set both at once, or whose output level is another control (_digital), levels
    that are not the ones they were measured with, a configuration that cannot be read or changed."""
    r, au = (a.get(k) if isinstance(a.get(k), dict) else {} for k in ("radio", "audio"))
    model = _model(r, _band(r), au)
    p = DEFAULTS.get(model) if model else None
    if p is None:
        return {"id": "", "model": "", "input": None, "output": None, "applied": False, "why": NO_MODEL}
    out = {"id": _profile_id(p), "model": model, "applied": False, "why": ""}
    out.update({w: {"key": p[w][0], "value": p[w][1], "db": p[w][2]} for w in ("input", "output")})
    live = {w: _level(au.get(w)) for w in ("input", "output")}
    fits = all(lv is not None and lv["key"] == p[w][0] and lv["unit"] == "steps" and lv.get("db_step") is not None and
               lv["min"] <= p[w][1] <= lv["max"] and abs(_db_at(lv, p[w][1]) - p[w][2]) < 0.05 for w, lv in live.items())
    if au.get("both") is not True or _digital(au):
        out["why"] = OLD
    elif not fits:
        out["why"] = NO_LEVELS
    elif text is None:
        out["why"] = NO_FILE
    else:
        try:
            links._text_file(text)
        except Refused as e:
            out["why"] = str(e)
    out["applied"] = bool(text is not None and all(live[w] is not None and live[w]["key"] == p[w][0] and live[w]["value"] == p[w][1]
                                                   for w in ("input", "output")) and all(_file_int(text, k) == n for k, n in _lines(p)))
    return out


# ---- the configuration ----------------------------------------------------------------------------------

def _scan(text):
    """(section, key or None, value) of each line, as config_load() reads it."""
    out, cur = [], ""
    for line in text.split("\n"):
        s = line.strip()
        key = value = None
        if s[:1] == "[":
            cur = s[1:s.index("]")].strip() if "]" in s else ""
        elif s and s[0] not in "#;" and "=" in s:
            key, _, rest = s.partition("=")
            key, value = key.strip(), links._value(rest)
        out.append((cur, key, value))
    return out


# Only the private card installs a snapshot of its factory radio sections.
FACTORY_RADIO = "/usr/local/lib/smartspot-bench/factory-radio.conf"


def radio_sections(text, include=True):
    """Split at section boundaries, keeping the image's comments and hardware-specific settings."""
    return "\n".join(line for line, (sec, _, _) in zip(text.split("\n"), _scan(text))
                     if (sec in ("audio", "tx", "ctcss") or sec.startswith("radio.")) == include)


def factory_reset(env, keep):
    template = read_text(env.p(FACTORY_RADIO), links.MAX_FILE)
    if (not template or template != radio_sections(template) or _said(template)
            or not nodeconf.get_key(template, "audio", "alsa_device") or _section(template) != "radio.main"):
        raise Refused("The original radio settings are unavailable on this unit")

    def reset(text):
        links._text_file(text)
        other = radio_sections(text, include=False)
        call = nodeconf.get_key(other, "node", "callsign") or ""
        if call and nodeconf.get_key(other, "node", "sysop") == call.split("-")[0]:
            other = nodeconf.set_key(other, "node", "sysop", nodeconf.PLACEHOLDER)
        other = nodeconf.set_key(other, "node", "callsign", nodeconf.PLACEHOLDER)
        return other.rstrip("\n") + "\n\n" + template.rstrip("\n") + "\n"

    path, old = links._load(env)
    new = reset(old)
    if env.systemctl("stop", "smartspot-bench-print.service", "smartspot-bench-radio.service", "smartspotd.service")[0]:
        raise Refused("The radio could not be stopped. No settings were changed")
    # Write the marker first. A power cut before the atomic config replacement
    # leaves any saved levels intact, which first() always respects.
    write_file(env.p(FIRST), "Apply the board profile on the next start.\n", 0o644)
    keep(env, path, old, new, reset)


def _section(text):
    """The hotspot's radio: the first [radio.*] with a setting in it."""
    for sec, key, _ in _scan(text):
        if key is not None and sec.startswith("radio.") and len(sec) > 6:
            return sec
    raise Refused("The configuration on this unit has no [radio.*] section: nothing was changed")


def _put(text, section, sets, same):
    """text with these keys set in section: on the line that counts, else below the section's head.
    same(key, the value there is or None, the new one): is it so already?"""
    links._text_file(text)
    for key, value in sets:
        at = head = None
        for i, (sec, k, _) in enumerate(_scan(text)):
            if sec == section:
                head = i if head is None else head
                at = i if k == key else at
        lines = text.split("\n")
        if same(key, None if at is None else _scan(text)[at][2], value):
            continue
        if at is not None:
            lines[at] = links._rewrite(lines[at], value)
        elif head is not None:
            lines.insert(head + 1, "%s = %s" % (key, value))
        else:
            links._append(lines, section, ["%s = %s" % (key, value)])
        text = "\n".join(lines)
        if [v for sec, k, v in _scan(text) if sec == section and k == key][-1:] != [value]:
            raise Refused("The configuration did not take %s" % key)
    return text


def _hz(v):
    m = re.fullmatch(r"([0-9]{2,3})(?:\.([0-9]{1,6}))?", v) if isinstance(v, str) else None
    return int(m.group(1)) * 1000000 + int((m.group(2) or "").ljust(6, "0")) if m else None


def _mhz(hz):
    s = "%d.%06d" % divmod(hz, 1000000)
    while s.endswith("0") and len(s.split(".")[1]) > 4:
        s = s[:-1]
    return s


def _same_channel(tones):
    def same(key, old, new):
        if key == "band":
            return (old or "auto").lower() == new
        if key == "bandwidth":
            old = "1" if old is None else {"wide": "1", "narrow": "0"}.get(old.lower(), "1" if links._atoi(old) > 0 else "0")
            return old == new
        if key == "ctcss_tx":
            old = (old or "off").lower()
            if re.fullmatch(r"[0-9]{1,2}", old):                            # an index into the same table
                old = (["off"] + tones)[int(old)] if int(old) <= len(tones) else old
            return ("off" if old == "none" else old) == new
        return old is not None and _hz(old) == _hz(new)
    return same


def _write(env, path, _old, new, _again):
    links.put(env, path, new)


def channel(env, req, store=_write):
    """Another channel: {"rx": "434.9250", "tx": ..., "wide": bool, "tone": "88.5" or "off"}, and "band": one of BANDS when
    that is to be set too. (answer, what to log or None)"""
    rx, tx, wide, tone, band = _hz(req.get("rx")), _hz(req.get("tx")), req.get("wide"), req.get("tone"), req.get("band")
    if rx is None or tx is None:
        raise Refused("A frequency is a number of MHz, such as 434.9250")
    if not isinstance(wide, bool) or ("band" in req and band not in BANDS):
        raise Refused("Bad request")
    path, text = links._load(env)
    section = _section(text)
    now = get(env)["radio"]
    if tone not in ["off"] + now["tones"]:
        raise Refused("That is not a CTCSS tone the radio has")
    if band and now["band_set"] is None:
        raise Refused(OLD)

    def line(c):
        return "channel %d %d %d %d" % (c["rx_hz"], c["tx_hz"], c["wide"], (["off"] + now["tones"]).index(c["tx_tone"])) + (" " + c["band_set"] if band else "")
    want = {"rx_hz": rx, "tx_hz": tx, "wide": wide, "tx_tone": tone, "band_set": band}
    sets = (("freq_rx", _mhz(rx)), ("freq_tx", _mhz(tx)), ("bandwidth", "1" if wide else "0"), ("ctcss_tx", tone)) + ((("band", band),) if band else ())

    def put(t):
        return _put(t, section, sets, _same_channel(now["tones"]))
    new = put(text)
    ans = _tell(env, line(want))
    if new != text:
        _keep(lambda: store(env, path, text, new, put), env, line(now) if ans.get("changed") is True else None)
    changed = ans.get("changed") is True or new != text
    out = {"ok": True, "changed": changed, "read_back": ans.get("read_back") is not False, "output_followed": ans.get("output_followed") is not False}
    if ans.get("retuned") is False:         # only the word about the band: the radio was not touched
        out["retuned"] = False
    return out, ("radio: %s / %s MHz, %s, tone %s%s" % (_mhz(rx), _mhz(tx), "wide" if wide else "narrow", tone, ", band " + band if band else "")
                 if changed else None)


def squelch(env, req, store=_write):
    """The module's squelch level: {"level": 1..8, "was": what the page showed, 0..8}. Set as a channel is, then written:
    squelch in the first [radio.*]; when that cannot be written, the module gets back the level it had."""
    lv, was = req.get("level"), req.get("was")
    if not isinstance(lv, int) or isinstance(lv, bool) or not SQUELCH[0] <= lv <= SQUELCH[1]:
        raise Refused("The squelch is a whole number from %d to %d" % SQUELCH)
    if not isinstance(was, int) or isinstance(was, bool) or not 0 <= was <= 8:
        raise Refused("Bad request")
    path, text = links._load(env)
    section = _section(text)
    now = get(env)["radio"]["squelch"]
    if now is None:
        raise Refused(OLD)
    if was != now:                          # somebody else, or the file and a start, changed it since the page was loaded
        raise Refused("The squelch level is %d now, not %d: the page shows it again. Choose once more" % (now, was))

    def put(t):
        return _put(t, section, (("squelch", str(lv)),),         # a file that says nothing has 8, as src/config.c
                    lambda _k, old, v: (SQUELCH[1] if old is None else links._atoi(old)) == int(v))
    new = put(text)
    if lv == now and new == text:           # what is there is not touched
        return {"ok": True, "changed": False, "squelch": lv}, None
    try:
        ans = _tell(env, "squelch %d" % lv)
    except Refused as e:                    # the program from before this does not know the word
        raise Refused(OLD if str(e) == "Bad request" else str(e)) from None
    if ans.get("squelch") not in (None, lv):
        raise Refused(AWAY)
    if new != text:
        _keep(lambda: store(env, path, text, new, put), env, "squelch %d" % now if ans.get("changed") is True else None)
    return ({"ok": True, "changed": True, "squelch": lv, "read_back": ans.get("read_back") is not False},
            "radio: squelch %d (it was %d)" % (lv, now))


def level(env, req, store=_write):
    """One of the two levels: {"which": "input" or "output", "value": n}, a step or a percentage of the control that the hotspot
    program names for it."""
    which, value = req.get("which"), req.get("value")
    if which not in ("input", "output") or not isinstance(value, int) or isinstance(value, bool):
        raise Refused("Bad request")
    path, text = links._load(env)
    a = _tell(env, "get")
    now = _view(a)["audio"][which]
    if now is None:
        raise Refused(OLD if which == "output" and isinstance(a.get("audio"), dict) and _digital(a["audio"]) else
                      "This unit's sound card has no such level that is known here")
    if not now["min"] <= value <= now["max"]:
        raise Refused("The level goes from %d to %d" % (now["min"], now["max"]))
    if value == now["value"]:               # what is there is not touched, nor pinned down in the file
        return {"ok": True, "changed": False, "value": value}, None

    def put(t):
        return _put(t, "audio", ((now["key"], str(value)),), lambda _k, old, v: old == v)
    new = put(text)
    _tell(env, "level %s %d" % (which, value))
    if new != text:
        _keep(lambda: store(env, path, text, new, put), env, "level %s %d" % (which, now["value"]))
    return {"ok": True, "changed": True, "value": value}, "radio: %s level %d (%s)" % (which, value, now["key"])


def first_due(env):
    """Is this still a card on which nobody, and no first start, has set the levels of the codec?"""
    try:
        return stat.S_ISREG(os.lstat(env.p(FIRST)).st_mode)
    except OSError:
        return False


def first_over(env):
    """The note goes, for good. OSError when it cannot be taken away."""
    try:
        os.unlink(env.p(FIRST))
    except FileNotFoundError:
        pass


def _said(text):
    """The levels of the codec that the configuration has a line for, whatever it says there: those are somebody's choice."""
    return [k for k in FIRST_KEYS if any(sec == "audio" and key == k for sec, key, _ in _scan(text))]


def first(env, store=_write):
    """The radio defaults on a card that is new (first_due()): (is that over now, what to log). Set and kept exactly as somebody
    who presses Restore radio defaults has them, by the same rules: on the hardware they were measured with and no other,
    both or neither. Only while the configuration has no line of FIRST_KEYS: one that is there is
    left alone, and so are the others then. Refused when it cannot be done now (the hotspot program does not answer yet, the
    module has not said what it is, somebody talks, or this hardware has no defaults): then nothing was changed, and it
    is asked again later."""
    text = links._load(env)[1]
    said = _said(text)
    if said:
        return True, "radio: the configuration has %s: the levels stay as they are" % " and ".join(said)
    a = _tell(env, "get")
    d, v = _defaults(a, text), _view(a)
    if d["why"]:
        raise Refused(d["why"])
    return True, defaults(env, {"profile": d["id"], "was": {w: v["audio"][w]["value"] for w in ("input", "output")}}, store, fresh=True)[1]


def defaults(env, req, store=_write, fresh=False):
    """The radio defaults back (DEFAULTS): {"profile": the id the page showed, "was": {"input": n, "output": n}, the two levels
    it showed}. What they are, and whether this hardware has any, the unit's own look says now (_defaults()); a request
    says no level, codec or hardware of its own. Both are set at once or neither (`levels`, src/radioctl.h), as the codec
    reads them back, and then kept in [audio] of the configuration, read back as written, with the line of the converter's
    volume (_lines()). When that cannot be done, the
    radio gets back what it had, and so do those lines. Nothing else of the radio or of the file changes, and the
    hotspot program is not started again. fresh: for first(), and only while the file has none of them."""
    profile, was = req.get("profile"), req.get("was")
    if (set(req) - {"op", "profile", "was"} or not isinstance(profile, str) or not re.fullmatch(r"[a-z0-9:=,_.-]{0,120}", profile)
            or not isinstance(was, dict) or sorted(was) != ["input", "output"]
            or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 255 for x in was.values())):
        raise Refused("Bad request")
    path, text = links._load(env)
    if fresh and _said(text):
        raise Refused(STALE)
    a = _tell(env, "get")
    v, d = _view(a), _defaults(a, text)
    if d["why"]:
        raise Refused(d["why"])
    if v["cal_stuck"]:          # the program says so too (src/radioctl.c), but nothing is asked of it while it is so
        raise Refused("The codec did not take back the input gain of a calibration: start the hotspot program again first")
    if v["cal"]:
        raise Refused("The receive level is being calibrated: wait until that is done, or cancel it")
    if v["test"]["mode"] or v["test"]["left_ms"]:
        raise Refused("The output test is on: stop it first")
    if profile != d["id"]:
        raise Refused(STALE)
    p, now = DEFAULTS[d["model"]], {w: v["audio"][w]["value"] for w in ("input", "output")}
    done = {"ok": True, "input": d["input"], "output": d["output"]}
    if d["applied"]:            # a second click, or a page from before the first: so it is, and nothing is set or written
        return dict(done, changed=False), None
    if was != now:              # set otherwise since the page looked: it does not say which of the two it means
        raise Refused(STALE)
    sets = tuple((k, str(n)) for k, n in _lines(p))
    had = {k: ([x for sec, kk, x in _scan(text) if sec == "audio" and kk == k] or [None])[-1] for k, _ in sets}

    def put(t):
        return _put(t, "audio", sets, lambda _k, old, new_: old == new_)

    def back(t):                # those lines as they were, in whatever else the file has (and in the copy from before a save of the links)
        for k, _ in sets:
            t = _put(t, "audio", ((k, had[k]),), lambda _k, old, new_: old == new_) if had[k] is not None else _without(t, "audio", k)
        return t

    def proved(ans, vals):      # what the codec reads back, as the program says it: each level of this profile, with that value
        return all(isinstance(ans.get(w), dict) and ans[w].get("key") == p[w][0] and isinstance(ans[w].get("value"), int)
                   and not isinstance(ans[w]["value"], bool) and ans[w]["value"] == x for w, x in zip(("input", "output"), vals))

    def undo(maybe=False):      # the radio as it was, read back as well: the words for what came of it (maybe: whether it took them is not known)
        try:
            ok = proved(_tell(env, "levels %d %d %s" % (now["input"], now["output"], v["audio"]["codec"])), (now["input"], now["output"]))
        except Refused:
            ok = False
        return ("The radio has again what it had" if ok else
                "Whether it took the two levels is not known, and it could not be told to give them back; the configuration was not changed" if maybe else
                "The two levels could not be given back to what they were: the radio keeps them until the next start of the hotspot program")

    def reread():
        try:
            return links._load(env)[1]
        except (OSError, Refused):
            return None
    new = put(text)
    try:
        got = _tell(env, "levels %d %d %s" % (p["input"][1], p["output"][1], v["audio"]["codec"]))
    except Refused as e:
        if str(e) == AWAY:      # it may have set them, and the answer was lost
            raise Refused("%s. %s" % (AWAY, undo(maybe=True))) from None
        raise Refused(str(e) if str(e) != "Bad request" else OLD) from None
    if not proved(got, (p["input"][1], p["output"][1])):
        raise Refused("The hotspot program did not say what the codec has now. %s" % undo())
    if reread() != text:        # by hand, while the radio was set: that is not written over
        raise Refused("The configuration was changed meanwhile, or cannot be read any more: nothing was written. %s" % undo())
    if new != text:
        try:
            store(env, path, text, new, put)
        except (OSError, Refused) as e:
            raise Refused("It could not be written to the configuration (%s). %s" % (clean(getattr(e, "strerror", None) or e, 80), undo())) from None
    there = reread()
    if there != new:            # what the hotspot program would start with is not what was written
        words = undo()
        try:
            fixed = back(there) if there is not None else None
            if fixed is not None and fixed != there:
                store(env, path, there, fixed, back)
            ok = fixed is not None and reread() == fixed
        except (OSError, Refused):
            ok = False
        raise Refused("The configuration does not read back as it was written. %s, %s" % (
            words, "and its lines in [audio] are as they were" if ok else
            "but its lines in [audio] could not be given back: look at %s, %s and %s there" % tuple(k for k, _ in sets)))
    said = "radio: the radio defaults of %s %s: receive %s (%s %d -> %d), transmit %s (%s %d -> %d), the converter at %s (%s = %d)" % (
        d["model"], "were set on this new card" if fresh else "were restored",
        _dbs(p["input"][2]), p["input"][0], now["input"], p["input"][1],
        _dbs(p["output"][2]), p["output"][0], now["output"], p["output"][1], _dbs(p["converter"][2]), *p["converter"][:2])
    return dict(done, changed=True), said


def smeter(env, req, store=_write):
    """What the S-meter of the dashboard is read for: {"profile": "dummy" or "external"}. A way to show a number: the
    hotspot program takes it over as it runs, and nothing of the radio is set."""
    profile = req.get("profile")
    if not isinstance(profile, str) or profile not in SMETER:
        raise Refused("Bad request")
    path, text = links._load(env)
    section = _section(text)
    now = get(env)["smeter"]
    if now is None:
        raise Refused(OLD)

    def put(t):                             # a file that says nothing means the dummy load, as src/config.c has it
        return _put(t, section, (("smeter_notenna2", SMETER[profile]),),
                    lambda _k, old, v: links._bool("" if old is None else old, True) == (v == "true"))
    new, other = put(text), now["profile"] != profile
    if other:
        _tell(env, "smeter " + profile)
    if new != text:
        _keep(lambda: store(env, path, text, new, put), env, "smeter " + now["profile"] if other else None)
    changed = other or new != text
    return ({"ok": True, "changed": changed, "profile": profile},
            "radio: S-meter read for %s" % ("a dummy load" if profile == "dummy" else "an external antenna") if changed else None)


def _keep(write, env, back):
    """Write the configuration; when that fails, the radio gets back what it had."""
    try:
        write()
    except (OSError, Refused) as e:
        what = "Nothing was changed"
        if back is not None:
            try:
                _tell(env, back)
                what = "The radio has again what it had"
            except Refused:
                what = "The radio keeps it until the next start of the hotspot program"
        raise Refused("It could not be written to the configuration (%s). %s" % (clean(getattr(e, "strerror", None) or e, 80), what)) from None


def _without(text, section, key):
    """text without the last line of this key in section."""
    at = [i for i, (sec, k, _) in enumerate(_scan(text)) if sec == section and k == key]
    lines = text.split("\n")
    return "\n".join(lines[:at[-1]] + lines[at[-1] + 1:]) if at else text


def _cal_set(env, num, ans, store):
    """What was measured asks for another gain: set it, write it down, and say so. Any of these may fail, and
    then neither the radio nor the configuration has it."""
    path, text = links._load(env)
    now = get(env)["audio"]["input"]
    if now is None or now["value"] != ans["from"] or not now["min"] <= ans["to"] <= now["max"]:
        raise Refused("The input gain was changed meanwhile")
    key, value = now["key"], str(ans["to"])

    def put(t):
        return _put(t, "audio", ((key, value),), lambda _k, old, v: old == v)

    def back(t):                                    # the same in the copy from before a save of the links
        return _put(t, "audio", ((key, was),), lambda _k, old, v: old == v) if was is not None else _without(t, "audio", key)
    new = put(text)
    was = ([v for sec, k, v in _scan(text) if sec == "audio" and k == key] or [None])[-1]
    set_ = _tell(env, "cal-apply " + num)
    if set_.get("key") != key or set_.get("value") != ans["to"]:
        raise Refused(AWAY)                         # and it goes back by itself
    if new != text:
        try:
            store(env, path, text, new, put)
        except (OSError, Refused) as e:
            raise Refused("It could not be written to the configuration (%s). The radio has again the input gain it had" %
                          clean(getattr(e, "strerror", None) or e, 80)) from None
    try:
        _tell(env, "cal-done " + num)
    except Refused as e:
        if new != text:
            try:
                store(env, path, new, text, back)
            except (OSError, Refused):
                raise Refused("%s. But the configuration has the new one, and could not be changed back" % e) from None
        raise
    return now


def _db_at(level_, value):
    return round(level_["db"] + (value - level_["value"]) * level_["db_step"], 1) if "db" in level_ else None


def calibrate(env, req, store=_write):
    """The calibration of the input gain: start, keep (how far is it?), stop. The hotspot program does it and keeps
    the time; who asks gets to know how far it is, and the one question after its end also sets what came of it."""
    do, num = req.get("do"), req.get("id", "")
    if do == "start":
        num = secrets.token_hex(16)
        try:
            ans = _tell(env, "cal-start " + num)
        except Refused as e:                        # one from before there was a calibration says just that
            if str(e) != "Bad request":
                raise
            raise Refused(OLD) from None
        return {"ok": True, "id": num, "phase": "wait", "left_ms": _int(ans.get("left_ms"), 0, 60000),
                "measure_ms": _int(ans.get("measure_ms"), 1, 60000)}, "radio: calibration of the input gain started"
    if do not in ("keep", "stop") or not isinstance(num, str) or not re.fullmatch(r"[0-9a-f]{32}", num):
        raise Refused("Bad request")
    if do == "stop":
        _tell(env, "cal-stop " + num)
        return {"ok": True}, "radio: calibration cancelled"
    ans = _tell(env, "cal-keep " + num)
    phase = ans.get("phase")
    if phase not in CAL_PHASES:
        raise Refused(AWAY)
    if phase in ("wait", "measure"):
        return {"ok": True, "phase": phase, "left_ms": _int(ans.get("left_ms"), 0, 60000), "voice_ms": _int(ans.get("voice_ms"), 0, 120000),
                "need_ms": _int(ans.get("need_ms"), 0, 60000), "downs": _int(ans.get("downs", 0), 0, 100)}, None
    if phase == "over" and ans.get("why"):
        return {"ok": True, "phase": "over", "why": clean(ans["why"], 200), "stuck": ans.get("stuck") is True}, None
    ans["from"], ans["to"] = _int(ans.get("from"), 0, 255), _int(ans.get("to"), 0, 255)
    if phase == "set":                              # an earlier question never got as far as writing it
        _quietly(env, "cal-stop " + num)
        raise Refused("It could not be finished. The radio has again the input gain it had")
    changed = phase == "ready"
    if changed:
        try:
            now = _cal_set(env, num, ans, store)
        except (OSError, Refused):
            _quietly(env, "cal-stop " + num)        # at once, not only when it is missed
            raise
    else:
        now = get(env)["audio"]["input"]
        if now is None:
            raise Refused(AWAY)
    out = {"ok": True, "phase": "over", "why": "", "changed": changed, "from": ans["from"], "to": ans["to"], "unit": now["unit"],
           "loud_db": _db(ans.get("loud_db"))}
    if "db" in now:
        out["from_db"], out["to_db"] = _db_at(now, ans["from"]), _db_at(now, ans["to"])
    return out, "radio: calibrated: input level %s (%s)" % ("%d -> %d" % (ans["from"], ans["to"]) if changed else "%d, as it was" % ans["to"], now["key"])


def _quietly(env, line):
    try:
        _tell(env, line)
    except Refused:
        pass


def _leave(env, word):
    num = secrets.token_hex(16)
    try:
        _tell(env, word + " " + num)
    except Refused as e:
        if str(e) == "Bad request":
            raise Refused(OLD) from None
        raise
    return {"ok": True, "id": num}, None


def listen(env, _req):
    """Leave to listen, for one time: the pages have seen that who asks is signed in."""
    return _leave(env, "listen")


def remote(env, _req):
    """Leave to hear and to talk from /app/, for one session, in the same way. A number for the one is none for the other."""
    return _leave(env, "remote")


def parrot(env, req):
    """The internal parrot: on or off, and nothing else; the answer says whether that changed anything, and what is so
    now. Who may ask for it, from where, the pages have seen (portal.py)."""
    on = req.get("on")
    if not isinstance(on, bool):
        raise Refused("Bad request")
    try:
        a = _tell(env, "parrot on" if on else "parrot off")
    except Refused as e:                    # one from before there was this says just that
        if str(e) != "Bad request":
            raise
        raise Refused(OLD) from None
    changed, armed = a.get("changed") is True, a.get("armed") is True
    return {"ok": True, "changed": changed, "armed": armed}, ("radio: the internal parrot was %s" % ("armed" if armed else "disarmed")) if changed else None


# ---- the CTCSS tab ---------------------------------------------------------------------------------------

CTCSS = "ctcss"                 # the section
TG_MAX = (1 << 32) - 1
# The radio socket only needs the routing. Keep dashboard metadata in the same
# atomic write, readable by older daemons. A hand-edited route never inherits
# another talkgroup's name just because it uses the same tone.
MEMORY = re.compile(r"# memory-name ([0-9]{2,3}\.[0-9]) ([a-z0-9]{1,16}) ([0-9]{1,10}) (.+)")
MAP_OFF = ("Nothing of this counts while the radio module makes the tones itself ([ctcss] software = off in the "
           "configuration of this unit)")


def _tone_of(key, tones):
    """The tone a line "tone.<Hz>" is for, as the list has it; None: none of it. As src/config.c reads the key."""
    m = re.fullmatch(r"tone\.([0-9]{2,3}\.[0-9]{1,2})", key or "")
    return next((t for t in tones if m and abs(float(t) - float(m.group(1))) < 0.05), None)


def _ctcss_view(a, tones):
    """What the hotspot program says of its tones (`ctcss`), these fields and no other."""
    c = a.get("ctcss") if isinstance(a.get("ctcss"), dict) else {}
    word = ["radio", "off"] + tones
    seen = [x for x in c.get("links", []) if isinstance(x, dict) and isinstance(x.get("link"), str) and re.fullmatch(r"[a-z0-9]{1,16}", x["link"])][:16]
    known = [x["link"] for x in seen]
    entries = [{"tone": x["tone"], "link": x["link"], "tg": x["tg"]} for x in c.get("entries", [])
               if isinstance(x, dict) and x.get("tone") in tones and isinstance(x.get("link"), str) and re.fullmatch(r"[a-z0-9]{1,16}", x["link"])
               and isinstance(x.get("tg"), int) and not isinstance(x["tg"], bool) and 0 < x["tg"] <= TG_MAX][:len(tones)]
    return {"software": c.get("software") is True, "map": c.get("map") is True, "announce": c.get("announce") is True,
            "announce_follow": c.get("announce_follow") is True,
            "announce_tone": c["announce_tone"] if c.get("announce_tone") in word else "radio",
            "radio_tone": c["radio_tone"] if c.get("radio_tone") in tones else "off", "tones": tones,
            "links": [{"link": x["link"], "name": clean(x.get("name", ""), 40)} for x in seen],
            "entries": [e for e in entries if e["link"] in known] + [e for e in entries if e["link"] not in known]}


def ctcss_get(env):
    """The CTCSS tab's: {"software", "map", "announce", "announce_follow", "announce_tone", "radio_tone", "tones", "links", "entries"}.
    Refused (OLD) by a hotspot program from before there was this."""
    try:
        a = _tell(env, "ctcss")
    except Refused as e:
        raise Refused(OLD if str(e) == "Bad request" else str(e)) from None
    view = _ctcss_view(a, _view(_tell(env, "get"))["radio"]["tones"])
    text = _conf_text(env) or ""
    names = {}
    for (sec, _, _), line in zip(_scan(text), text.split("\n")):
        m = MEMORY.fullmatch(line) if sec == CTCSS else None
        if m:
            names[m[1], m[2], int(m[3])] = clean(m[4], 40)
    for e in view["entries"]:
        e["name"] = names.get((e["tone"], e["link"], e["tg"]), "")
    return view


def _ctcss_line(c):
    idx = (["off"] + c["tones"]).index
    return " ".join(["ctcss-set %d %d %s" % (c["map"], c["announce"], "radio" if c["announce_tone"] == "radio" else idx(c["announce_tone"]))] +
                    (["follow"] if c["announce_follow"] else []) +
                    ["%d:%s:%d" % (idx(e["tone"]), e["link"], e["tg"]) for e in c["entries"]])


def ctcss(env, req, store=_write):
    """The map and the announcements: {"map": bool, "announce": bool, "announce_follow": bool, "announce_tone": "radio", "off" or a tone,
    "entries": [{"tone": "88.5", "link": "svxlink", "tg": 26, "name": "Local"}, ...]}, all of it at once. A tone stands for one talkgroup
    and a talkgroup has one tone; the link is one this unit has. (answer, what to log or None)"""
    on, ann, at, entries = req.get("map"), req.get("announce"), req.get("announce_tone"), req.get("entries")
    follow = req.get("announce_follow", False)
    if not isinstance(on, bool) or not isinstance(ann, bool) or not isinstance(follow, bool) or not isinstance(entries, list):
        raise Refused("Bad request")
    path, text = links._load(env)
    now = ctcss_get(env)
    tones, known = now["tones"], [x["link"] for x in now["links"]]
    if at not in ["radio", "off"] + tones:
        raise Refused("That is not a CTCSS tone the radio has")
    want = []
    for e in entries:
        if not isinstance(e, dict) or sorted(e) != ["link", "name", "tg", "tone"]:
            raise Refused("Bad request")
        if e["tone"] not in tones:
            raise Refused("That is not a CTCSS tone the radio has")
        if e["link"] not in known:
            raise Refused("A tone stands for a talkgroup of a link this unit has")
        if not isinstance(e["tg"], int) or isinstance(e["tg"], bool) or not 0 < e["tg"] <= TG_MAX:
            raise Refused("A talkgroup is a whole number above 0")
        if any(w["tone"] == e["tone"] for w in want):
            raise Refused("A tone stands for one talkgroup: %s Hz is there twice" % e["tone"])
        if any(w["link"] == e["link"] and w["tg"] == e["tg"] for w in want):
            raise Refused("A talkgroup has one tone: %s %d is there twice" % (e["link"], e["tg"]))
        name = e["name"]
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40 or not name.isprintable() or "\ufffd" in name:
            raise Refused("Give each tone a name of 1 to 40 printable characters")
        want.append(dict(e, name=name.strip()))
    want.sort(key=lambda e: tones.index(e["tone"]))
    new_ = dict(now, map=on, announce=ann, announce_follow=follow, announce_tone=at, entries=want)
    lines_ = {"tone." + e["tone"]: "%s %d" % (e["link"], e["tg"]) for e in want}
    names = {"tone." + e["tone"]: "# memory-name {tone} {link} {tg} {name}".format(**e) for e in want}

    def same(key, old, value):
        if key in ("map", "announce", "announce_follow"):
            return links._bool(old or "", key != "announce_follow") == (value == "on")
        if key == "announce_tone":
            old = (old or "radio").lower()
            return ("none" if old == "off" else old) == value or (old not in ("radio", "none") and _tone_of("tone." + old, tones) == value)
        return old is not None and old.split() == value.split()

    def put(t):
        scan = _scan(t)
        mine = [(i, k) for i, (sec, k, _) in enumerate(scan) if sec == CTCSS and k is not None and k.startswith("tone.")]
        last = {k: i for i, k in mine}
        # every line of a tone that stands for nothing any more goes, and so does one that is said again further down
        gone = {i for i, k in mine if k not in lines_ or last[k] != i}
        t = "\n".join(l for i, l in enumerate(t.split("\n")) if i not in gone and not (scan[i][0] == CTCSS and MEMORY.fullmatch(l)))
        sets = (("map", "on" if on else "off"), ("announce", "on" if ann else "off"), ("announce_follow", "on" if follow else "off"),
                ("announce_tone", "none" if at == "off" else at))
        t = _put(t, CTCSS, sets + tuple(lines_.items()), same)
        return "\n".join(names[k] + "\n" + line if sec == CTCSS and k in names else line
                         for (sec, k, _), line in zip(_scan(t), t.split("\n")))
    new = put(text)
    try:
        ans = _tell(env, _ctcss_line(new_))
    except Refused as e:
        raise Refused(OLD if str(e) == "Bad request" else str(e)) from None
    if new != text:
        _keep(lambda: store(env, path, text, new, put), env, _ctcss_line(now) if ans.get("changed") is True else None)
    changed = ans.get("changed") is True or new != text
    said = "ctcss: the map is %s with %d tone%s, announcements are %s (their tone: %s)" % (
        "on" if on else "off", len(want), "" if len(want) == 1 else "s", "on" if ann else "off", "selected talkgroup or radio" if follow else at)
    return {"ok": True, "changed": changed}, said if changed else None


def _near(env, where):
    """A test that is asked for through the owner's HTTPS frontend is for the owner's own word (output_test = on), which
    only the hotspot program has: it is asked. On the unit's own network, the hotspot program decides by itself."""
    if where != "lan":
        t = _tell(env, "get").get("test")
        if _test(t if isinstance(t, dict) else {})["policy"] != "on":
            raise Refused(LOCAL_ONLY)


def test(env, req):
    """The output test: start, keep, stop. Who starts it gets a number, and only with that it is kept on; stopping it
    takes none. "by" is until when a start counts, on the clock that all programs of the unit share: requests wait for
    each other here, and nobody is to be on the air some time after they clicked."""
    do, num = req.get("do"), req.get("id", "")
    if do == "start":
        mode, by, where = req.get("mode"), req.get("by"), req.get("where")
        if not isinstance(mode, str) or mode not in TONES or not isinstance(where, str) or where not in WHERE:
            raise Refused("Bad request")
        if req.get("ready") is not True:    # somebody says so, every time
            raise Refused("Say first that the transmitter may be keyed now")
        if not isinstance(by, (int, float)) or isinstance(by, bool) or not by - START_WITHIN <= time.monotonic() <= by:
            raise Refused("The unit was busy for too long: nothing was transmitted. Try again")
        _near(env, where)
        num = secrets.token_hex(16)
        try:
            ans = _tell(env, "test-start %s %s" % (num, mode))
        except Refused as e:                # one from before there were two tones says just that
            if str(e) != "Bad request":
                raise
            raise Refused(OLD) from None
        return ({"ok": True, "id": num, "mode": mode, "left_ms": _int(ans.get("left_ms"), 0, TEST_MAX)},
                "radio: output test started (%s, %s)" % (TONES[mode], "on the unit's own network" if where == "lan" else "through the HTTPS frontend"))
    if do == "keep" and isinstance(num, str) and re.fullmatch(r"[0-9a-f]{32}", num):
        where = req.get("where")
        if not isinstance(where, str) or where not in WHERE:
            raise Refused("Bad request")
        _near(env, where)                   # not kept on from where it could not have been started: it ends by itself then
        t = _test(dict(_tell(env, "test-keep " + num), max_ms=0))
        return {"ok": True, "mode": t["mode"] or "", "left_ms": t["left_ms"], "ended": t["ended"]}, None
    if do == "stop":
        _tell(env, "test-stop")
        return {"ok": True, "left_ms": 0}, None
    raise Refused("Bad request")
