# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Device trees for the tests, made with image/checks/fdt.py and shaped as the real ones: the overlay of
image/overlays/smartspot-ti-aic3204.dts, the WM8960 driver's wm8960-soundcard.dts, and the labels
(__symbols__) of the boards' own trees. Not the real bytes (dtc makes those in the image): the tests set
payload.py's pins to the digests of these."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "checks"))
import fdt  # noqa: E402  pylint: disable=wrong-import-position
from fdt import cell_prop as c, string_prop as s  # noqa: E402  pylint: disable=wrong-import-position

PH = 0xFFFFFFFF                     # a reference to the base tree: dtc -@ writes this, __fixups__ say where it goes
TI_CODEC = "/fragment@3/__overlay__/tlv320aic32x4@18"
WM_CODEC = "/fragment@2/__overlay__/wm8960"
WM_ROUTING = ("Headphone Jack", "HP_L", "Headphone Jack", "HP_R", "Speaker", "SPK_LP", "Speaker", "SPK_LN",
              "LINPUT1", "Mic Jack", "LINPUT3", "Mic Jack", "RINPUT1", "Mic Jack", "RINPUT2", "Mic Jack")


def node(name, props=None, children=()):
    n = fdt.Node(name)
    n.props.update(props or {})
    n.children.extend(children)
    return n


def ti_overlay(reg=0x18, gpio=26, flag=1, osc=12000000, controller="i2s_clk_consumer", card="as,audiosense-pi"):
    codec = node("tlv320aic32x4@18", {"compatible": s("ti,tlv320aic32x4"), "reg": c(reg), "clocks": c(1), "clock-names": s("mclk"),
                                      "reset-gpios": c(PH, gpio, flag), "iov-supply": c(PH), "ldoin-supply": c(PH), "status": s("okay")})
    tree = node("", {"compatible": s("brcm,bcm2835")}, [
        node("fragment@0", {"target": c(PH)}, [node("__overlay__", {"status": s("okay")})]),
        node("fragment@1", {"target-path": s("/")}, [node("__overlay__", {}, [
            node("codec_osc", {"compatible": s("fixed-clock"), "#clock-cells": c(0), "clock-frequency": c(osc), "phandle": c(1)})])]),
        node("fragment@3", {"target": c(PH)}, [node("__overlay__", {"#address-cells": c(1), "#size-cells": c(0), "status": s("okay")}, [codec])]),
        node("fragment@4", {"target": c(PH)}, [node("__overlay__", {"compatible": s(card), "i2s-controller": c(PH), "status": s("okay")})]),
        node("__symbols__", {"codec_osc": s("/fragment@1/__overlay__/codec_osc")}),
        node("__fixups__", {controller: s("/fragment@0:target:0", "/fragment@4/__overlay__:i2s-controller:0"),
                            "i2c1": s("/fragment@3:target:0"),
                            "vdd_3v3_reg": s(TI_CODEC + ":iov-supply:0", TI_CODEC + ":ldoin-supply:0"),
                            "gpio": s(TI_CODEC + ":reset-gpios:0"),
                            "sound": s("/fragment@4:target:0")}),
    ])
    return fdt.encode(tree)


def wm_overlay(reg=0x1a, mclk=12288000, routing=WM_ROUTING, dai="i2s"):
    tree = node("", {"compatible": s("brcm,bcm2708")}, [
        node("fragment@0", {"target": c(PH)}, [node("__overlay__", {"status": s("okay")})]),
        node("fragment@1", {"target-path": s("/")}, [node("__overlay__", {}, [
            node("wm8960_mclk", {"compatible": s("fixed-clock"), "#clock-cells": c(0), "clock-frequency": c(mclk), "phandle": c(1)})])]),
        node("fragment@2", {"target": c(PH)}, [node("__overlay__", {"#address-cells": c(1), "#size-cells": c(0), "status": s("okay")}, [
            node("wm8960", {"compatible": s("wlf,wm8960"), "reg": c(reg), "#sound-dai-cells": c(0), "AVDD-supply": c(PH),
                            "DVDD-supply": c(PH), "phandle": c(2)})])]),
        node("fragment@3", {"target": c(PH)}, [node("__overlay__", {"compatible": s("simple-audio-card"),
                                                                    "simple-audio-card,routing": s(*routing)}, [
            node("simple-audio-card,cpu", {"sound-dai": c(PH)}),
            node("simple-audio-card,codec", {"sound-dai": c(2), "clocks": c(1)})])]),
        node("__fixups__", {dai: s("/fragment@0:target:0", "/fragment@3/__overlay__/simple-audio-card,cpu:sound-dai:0"),
                            "i2c1": s("/fragment@2:target:0"),
                            "vdd_5v0_reg": s(WM_CODEC + ":AVDD-supply:0"),
                            "vdd_3v3_reg": s(WM_CODEC + ":DVDD-supply:0"),
                            "sound": s("/fragment@3:target:0")}),
    ])
    return fdt.encode(tree)


PI4_I2S = "/soc/i2s@7e203000"
PI5_PRODUCER, PI5_CONSUMER = "/axi/pcie@1000120000/rp1/i2s@a0000", "/axi/pcie@1000120000/rp1/i2s@a4000"


def board(compatible, producer, consumer, i2s=None, drop=()):
    labels = {"i2s": i2s or producer, "i2s_clk_producer": producer, "i2s_clk_consumer": consumer, "i2c1": "/soc/i2c@7e804000",
              "sound": "/soc/sound", "gpio": "/soc/gpio@7e200000", "vdd_3v3_reg": "/fixedregulator_3v3", "vdd_5v0_reg": "/fixedregulator_5v0"}
    return fdt.encode(node("", {"compatible": s(*compatible)}, [
        node("__symbols__", {k: s(v) for k, v in labels.items() if k not in drop})]))


# The device trees of the boards, by file name (image/targets.conf names them), shaped as those of the firmware.
ZERO2W = board(("raspberrypi,model-zero-2-w", "brcm,bcm2837"), PI4_I2S, PI4_I2S)
BOARDS = {
    "bcm2711-rpi-4-b": board(("raspberrypi,4-model-b", "brcm,bcm2711"), PI4_I2S, PI4_I2S),
    "bcm2712-rpi-5-b": board(("raspberrypi,5-model-b", "brcm,bcm2712"), PI5_PRODUCER, PI5_CONSUMER),
    "bcm2712d0-rpi-5-b": board(("raspberrypi,5-model-b", "brcm,bcm2712"), PI5_PRODUCER, PI5_CONSUMER),
    "bcm2710-rpi-zero-2-w": ZERO2W,
    "bcm2710-rpi-zero-2": ZERO2W,
    "bcm2712-d-rpi-5-b": board(("raspberrypi,5-model-b-d0", "brcm,bcm2712"), PI5_PRODUCER, PI5_CONSUMER),
}
