# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""May the hotspot program start on this board, with this sound card? (smartspot-audio-gate)

An image made for one board and one sound card (image/targets.conf) carries /etc/smartspot-image/hardware,
which says what for. Its hotspot program is started only when all of this holds:

  - the board says it is one of those: its device tree's "compatible" names one of the image's;
  - the image's sound card is there, by its ALSA id (never by a number alone);
  - on a TI image: the TI set-up of this boot passed (/run/smartspot-audio/status, written by ti-audio:
    result=ok, and the card it set up is still that card);
  - [audio] alsa_device of the daemon's configuration opens that card: plughw:CARD=<id> or hw:CARD=<id>, or
    plughw:N / hw:N with N the card's number now. (The daemon opens the card's controls as hw:<what follows
    the colon>; a device with ",DEV" or ",0" in it would give it no controls, and is refused here.)

Otherwise the start is skipped and the reason is said once, in the unit's log. Reads only; changes nothing,
prints no value of the configuration but the device. The image without the file (target "legacy") does not
have this gate at all.
"""
import os
import re
import time

HARDWARE = "/etc/smartspot-image/hardware"
STATUS = "/run/smartspot-audio/status"
COMPATIBLE = "/sys/firmware/devicetree/base/compatible"
MODEL = "/sys/firmware/devicetree/base/model"
ASOUND = "/proc/asound"
BOARDS = {"pi4": "a Raspberry Pi 4 Model B", "pi5": "a Raspberry Pi 5", "pi02": "a Raspberry Pi Zero 2 W"}
CODECS = {"ti": "the TI TLV320AIC3204 of the 5th-generation board",
          "wm8960": "the WM8960 of the 4th-generation and older boards"}
KEYS = ("target", "board", "codec", "card", "overlay", "compatible")


def _read(env, path, limit=1 << 16):
    try:
        with open(env.p(path), "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def hardware(env):
    """What the image was made for: {key: value}, or None when the image says nothing or something incomplete."""
    text = _read(env, HARDWARE)
    if text is None:
        return None
    hw = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            hw[k.strip()] = v.strip()
    if any(not hw.get(k) for k in KEYS) or hw["codec"] not in CODECS or hw["board"] not in BOARDS:
        return None
    if not re.fullmatch(r"[a-z0-9_]{1,32}", hw["card"]):
        return None
    return hw


def board(env):
    """(what the board says it is: its compatible strings, its model) from its device tree."""
    text = _read(env, COMPATIBLE) or ""
    model = (_read(env, MODEL) or "").strip("\0\n ") or "a board that does not say what it is"
    return [s for s in text.split("\0") if s], model


def card_index(env, card):
    """The number of the sound card with this ALSA id now, or None."""
    try:
        names = os.listdir(env.p(ASOUND))
    except OSError:
        return None
    for name in sorted(names):
        m = re.fullmatch(r"card(\d+)", name)
        if m and (_read(env, "%s/%s/id" % (ASOUND, name)) or "").strip() == card:
            return m.group(1)
    return None


def alsa_device(text):
    """[audio] alsa_device as the daemon takes it: the last one, without what follows a comment sign; plughw:0 without."""
    section, found = None, None
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]\s*([#;].*)?", s)
        if m:
            section = m.group(1).strip()
            continue
        if section == "audio" and "=" in s:
            k, v = s.split("=", 1)
            if k.strip() == "alsa_device":
                found = re.split(r"(?:^|\s)[#;]", v, maxsplit=1)[0].strip()
    return found or "plughw:0"


def opens(device, card, index):
    """Does this alsa_device open that card, and give the daemon its controls?"""
    return device in ("plughw:CARD=%s" % card, "hw:CARD=%s" % card) or (
        index is not None and device in ("plughw:%s" % index, "hw:%s" % index))


def ti_status(env, card, index):
    """"" when the TI set-up of this boot passed on that card; otherwise why not."""
    text = _read(env, STATUS)
    if text is None:
        return "the TI set-up has not run in this boot (smartspot-ti-audio.service)"
    status = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if status.get("result") != "ok":
        return "the TI set-up of this boot did not pass: %s" % (status.get("reason") or "it says nothing")[:200]
    if status.get("card_id") != card or status.get("card_index") != index:
        return "the TI set-up was done on another card than %s (card %s now)" % (card, index)
    return ""


def decide(env, wait=0, sleep=time.sleep):
    """(start?, what was found). wait: seconds to give a card that is not there yet."""
    hw = hardware(env)
    if hw is None:
        return False, "%s is not there or incomplete: this image does not say what it was made for" % HARDWARE
    said, model = board(env)
    # The Zero 2 W and Pi 3 share brcm,bcm2837. Only a board identifier can authorise startup.
    want = [c for c in hw["compatible"].split("|") if c.startswith("raspberrypi,")]
    if not set(said) & set(want):
        return False, ("this image (%s) was made for %s with %s; this unit is %s. Write the image made for this "
                       "board and sound card to the card" % (hw["target"], BOARDS[hw["board"]], CODECS[hw["codec"]], model))
    index = card_index(env, hw["card"])
    waited = 0.0
    while index is None and waited < wait:
        sleep(0.5)
        waited += 0.5
        index = card_index(env, hw["card"])
    if index is None:
        return False, ("there is no sound card %s: %s did not come up (is it the board this image was made for, "
                       "and is it seated?)" % (hw["card"], CODECS[hw["codec"]]))
    if hw["codec"] == "ti":
        why = ti_status(env, hw["card"], index)
        if why:
            return False, why
    device = alsa_device(_read(env, "/etc/smartspotd/smartspotd.conf", 1 << 20))
    if not opens(device, hw["card"], index):
        return False, ("[audio] alsa_device = %s does not open the sound card %s (card %s); the image's own is "
                       "plughw:CARD=%s" % (device[:64], hw["card"], index, hw["card"]))
    return True, "%s on %s: sound card %s is card %s, opened as %s" % (hw["target"], model, hw["card"], index, device)
