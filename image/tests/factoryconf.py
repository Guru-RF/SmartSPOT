# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""The configuration that a new card has: what image/customize.sh makes of config/smartspotd.conf.example for a target.

The program inside customize.sh itself is run, with the variables that its own line gives it, and the files of the
image are ones in a directory of the test's. For the tests of the image and for the rig of tests/apply.
"""
import contextlib
import os
import re
import sys
from unittest import mock

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
HEAD = re.compile(r"(?m)^((?:[A-Z_]+=\"\$[A-Z_]+\" )+)python3 -I - <<'EOF'\n((?:(?!EOF\n).*\n)*?.*smartspotd\.conf\.example(?:.*\n)*?)EOF\n")


def targets():
    """{name: (codec, card)} of image/targets.conf, and "legacy"."""
    out = {"legacy": ("wm8960", "wm8960soundcard")}
    with open(os.path.join(SRC, "image", "targets.conf"), encoding="utf-8") as f:
        for line in f:
            w = line.split()
            if w and not line.startswith("#"):
                out[w[0]] = (w[2], w[3])
    return out


def factory(target, where, ti_output_max="", tts_cmd="", pico="0"):
    """The text of /etc/smartspotd/smartspotd.conf in a new image for that target; `where`: a directory to write in.
    tts_cmd: what customize.sh speaks with, "" in an image without a voice (SMARTSPOT_VOICE). pico: "1" in an image with
    pico2wave (SMARTSPOT_PICO=1)."""
    codec, card = targets()[target]
    shell = {"TI_OUTPUT_MAX": ti_output_max, "T_CODEC": codec, "ALSA_DEVICE": "" if target == "legacy" else "plughw:CARD=" + card,
             "TTS_CMD": tts_cmd, "PICO": pico}
    with open(os.path.join(SRC, "image", "customize.sh"), encoding="utf-8") as f:
        found = HEAD.findall(f.read())
    assert len(found) == 1, "customize.sh makes the configuration in one place"
    env = {k: shell[v] for k, v in re.findall(r'([A-Z_]+)="\$([A-Z_]+)"', found[0][0])}
    with open(os.path.join(SRC, "config", "smartspotd.conf.example"), encoding="utf-8") as f:
        example = f.read()
    with open(os.path.join(where, "smartspotd.conf.example"), "w", encoding="utf-8") as f:
        f.write(example)
    program = found[0][1].replace("/etc/smartspotd/", where + "/").replace("/usr/local/lib/smartspot-setup", os.path.join(SRC, "image", "setup"))
    with mock.patch.dict(os.environ, env), mock.patch.object(sys, "path", list(sys.path)), contextlib.redirect_stdout(sys.stderr):
        exec(compile(program, "customize.sh", "exec"), {"__name__": "customize"})      # pylint: disable=exec-used
    with open(os.path.join(where, "smartspotd.conf"), encoding="utf-8") as f:
        return f.read()
