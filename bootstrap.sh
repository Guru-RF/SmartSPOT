#!/usr/bin/env bash
# SmartSPOT — bootstrap a Raspberry Pi (fresh Raspberry Pi OS / Debian
# Trixie image) for smartspotd, then build + install it.
#
# Adapted from Analog-HotSPOT-SVXLink/install-radiomodule.sh, but for the
# standalone daemon:
#   - installs our own C build deps (no svxlink, no python sa818),
#   - drives the SA818 on /dev/serial0 (the Pi's default UART routing; unlike the
#     legacy box it does not disable BT),
#   - installs the WM8960 Audio HAT driver and frees the UART.
#
# Usage:
#   sudo ./bootstrap.sh                 # full: deps + build/install + HAT + UART,
#                                       #   then enable the smartspotd service
#   sudo ./bootstrap.sh deps-only       # deps + build/install only (no firmware,
#                                       #   no service enable — safe on any box)
#   sudo ./bootstrap.sh prime-firstboot # stage /opt/smartspot + arm a one-shot
#                                       #   that runs `full` on the next boot (for
#                                       #   baking a self-installing SD image)
#
# Optional, off unless asked for:
#   sudo SMARTSPOT_PIPER=1 ./bootstrap.sh ...   also install the Piper speech
#                                       #   program (pinned aarch64 release, checked
#                                       #   against its digest). No voice comes with
#                                       #   it: see "Piper" below.
#
# Everything this script downloads is fixed to one version and checked: the
# Piper archive by its SHA-256, the WM8960 driver by its git commit.
set -u

MODE="${1:-full}"
SERVICE_USER="smartspot"
OPT_DIR="/opt/smartspot"
FIRSTBOOT_MARK="/var/lib/smartspot/.firstboot-done"

run()  { printf '\033[38;5;104m --> %s\033[39m\n' "$*"; eval "$@"; }
say()  { printf '\033[38;5;220m%s\033[38;5;255m\n' "$*"; }
warn() { printf '\033[38;5;208m[warn] %s\033[39m\n' "$*"; }
die()  { printf '\033[38;5;196m[err] %s\033[39m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root: sudo ./bootstrap.sh [full|deps-only|prime-firstboot]"
case "$MODE" in full|deps-only|prime-firstboot) ;; *) die "unknown mode '$MODE'";; esac

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"

# Pinned downloads (the WM8960 commit is the one image/pins.conf names).
PIPER_URL=https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz
PIPER_SHA256=fea0fd2d87c54dbc7078d0f878289f404bd4d6eea6e7444a77835d1537ab88eb
WM8960_REPO=https://github.com/waveshare/WM8960-Audio-HAT
WM8960_COMMIT=d4915ac97730e78e43f985dabcf3903e85eb8b0a

# Firmware config locations (current images use /boot/firmware).
CONFIG_TXT=/boot/firmware/config.txt; [ -f "$CONFIG_TXT" ] || CONFIG_TXT=/boot/config.txt
CMDLINE=/boot/firmware/cmdline.txt;   [ -f "$CMDLINE"   ] || CMDLINE=/boot/cmdline.txt

# ---------------------------------------------------------------------------
# prime-firstboot: stage the repo at /opt/smartspot and arm the one-shot
# that runs `bootstrap.sh full` on the next boot. Run this once when preparing
# a golden SD image; do NOT do the heavy work now.
if [ "$MODE" = "prime-firstboot" ]; then
    say "Priming first-boot self-install"
    if [ "$REPO_DIR" != "$OPT_DIR" ]; then
        run "mkdir -p '$OPT_DIR'"
        run "cp -a '$REPO_DIR/.' '$OPT_DIR/'"
        run "rm -rf '$OPT_DIR/.git'"
    fi
    run "chmod +x '$OPT_DIR/bootstrap.sh' '$OPT_DIR/firstboot.sh'"
    run "install -Dm644 '$OPT_DIR/systemd/smartspot-firstboot.service' \
            /etc/systemd/system/smartspot-firstboot.service"
    run "systemctl daemon-reload"
    run "systemctl enable smartspot-firstboot.service"
    say "Primed: $OPT_DIR staged, first-boot one-shot enabled."
    say "Image this card (or reboot) — first boot self-installs, then reboots."
    exit 0
fi

# ---------------------------------------------------------------------------
say "[1/7] Installing build dependencies"
run "apt-get update -qq"
run "apt-get install -y build-essential pkg-config git \
        libasound2-dev libopus-dev libgpiod-dev libssl-dev libgsm1-dev"
# NetworkManager for Wi-Fi provisioning.
run "apt-get install -y network-manager || true"
# Voice announcements: pico2wave, the default ([audio] tts_cmd empty); CW when
# speech fails.
run "apt-get install -y libttspico-utils || true"
# Piper: only with SMARTSPOT_PIPER=1. It installs the program and no voice: put
# a voice whose terms allow your use at /opt/piper/voice.onnx (with its
# voice.onnx.json), then set [audio] tts_cmd as the example configuration shows.
if [ "${SMARTSPOT_PIPER:-0}" = 1 ]; then
    if [ -x /opt/piper/piper ]; then
        say "Piper is already installed at /opt/piper"
    elif [ "$(uname -m)" != "aarch64" ]; then
        warn "SMARTSPOT_PIPER=1: the pinned Piper release is for aarch64 only — not installed"
    else
        say "Installing Piper 2023.11.14-2 (aarch64), without a voice"
        PT="$(mktemp -d)"
        if run "curl -fL --retry 2 -o '$PT/piper.tgz' '$PIPER_URL'" &&
           printf '%s  %s\n' "$PIPER_SHA256" "$PT/piper.tgz" | sha256sum --check --strict --quiet; then
            run "tar xzf '$PT/piper.tgz' -C /opt && chmod -R a+rX /opt/piper"
        else
            warn "Piper was not downloaded, or it is not the pinned archive — not installed; announcements use pico2wave/CW"
        fi
        rm -rf "$PT"
    fi
fi

# ---------------------------------------------------------------------------
say "[2/7] Creating service user '$SERVICE_USER'"
id "$SERVICE_USER" >/dev/null 2>&1 || \
    run "useradd --system --no-create-home --shell /usr/sbin/nologin $SERVICE_USER"
run "usermod -aG audio,gpio,dialout $SERVICE_USER"

# ---------------------------------------------------------------------------
say "[3/7] Building + installing smartspotd"
# The software vocoder plugin is built only from codec source the builder has
# put on the machine (docs/VOCODER.md); this script never fetches or bundles
# it. Without that source the daemon is built alone: the analog modes work and
# the digital modes stay off (the log says why) until a plugin is installed.
VOC_ARGS=""
if [ ! -d /usr/local/src/smartspot-vocoder/mbelib-neo ] || \
   [ ! -d /usr/local/src/smartspot-vocoder/pffft-neo ]; then
    VOC_ARGS="VOCODER_BACKEND=none"
    echo "NOTE: no vocoder source under /usr/local/src/smartspot-vocoder — building without the" \
         "software vocoder plugin; DMR/Fusion/D-STAR stay off until one is installed (docs/VOCODER.md)"
fi
run "make -C '$REPO_DIR' clean"
run "make -C '$REPO_DIR' $VOC_ARGS"
run "make -C '$REPO_DIR' $VOC_ARGS install"

if [ "$MODE" = "deps-only" ]; then
    say "deps-only: skipping WM8960 / audio / UART firmware changes."
    say "Done. Edit /etc/smartspotd/smartspotd.conf, then start the service."
    exit 0
fi

# ---------------------------------------------------------------------------
# Patch the Waveshare WM8960 source for ASoC API drift on newer kernels. It
# introspects the RUNNING kernel's headers, so older kernels are left untouched.
wm8960_asoc_compat_patch() {
    local dir="$1" snd
    # The ASoC DAI headers live in the kernel-headers tree; on split-package RPi
    # OS (e.g. Trixie) they're in the -common package, NOT the arch one — and
    # /lib/modules/<rel>/build symlinks to the arch package, which has no
    # include/sound. Locate them wherever they actually are (by the file that
    # defines SND_SOC_DAIFMT_MASTER_MASK), so the version guards below don't
    # silently skip and leave the source uncompilable on a newer kernel.
    snd=$(dirname "$(grep -rlsm1 SND_SOC_DAIFMT_MASTER_MASK \
            /usr/src/linux-headers-*/include/sound \
            "/lib/modules/$(uname -r)/build/include/sound" 2>/dev/null | head -1)")
    [ -d "$snd" ] || snd="/usr/src/linux-headers-$(uname -r)/include/sound"
    # DAIFMT clock-provider macros renamed (~6.0): CBM_CFM -> CBP_CFP, etc.
    if grep -rqs "SND_SOC_DAIFMT_CBP_CFP" "$snd"; then
        sed -i -e "s/SND_SOC_DAIFMT_CBM_CFM/SND_SOC_DAIFMT_CBP_CFP/g" \
               -e "s/SND_SOC_DAIFMT_CBS_CFS/SND_SOC_DAIFMT_CBC_CFC/g" \
               -e "s/SND_SOC_DAIFMT_CBM_CFS/SND_SOC_DAIFMT_CBP_CFC/g" \
               -e "s/SND_SOC_DAIFMT_CBS_CFM/SND_SOC_DAIFMT_CBC_CFP/g" \
               "$dir/wm8960.c" "$dir/wm8960-soundcard.c" 2>/dev/null || true
    fi
    # simple_util_*() first arg became struct simple_util_priv* on newer kernels.
    if grep -A2 -s "simple_util_set_dailink_name" "$snd/simple_card_utils.h" | grep -qs "simple_util_priv"; then
        sed -i -e "s/simple_util_set_dailink_name(dev,/simple_util_set_dailink_name(priv,/g" \
               -e "s/simple_util_parse_card_name(card,/simple_util_parse_card_name(priv,/g" \
               "$dir/wm8960-soundcard.c" 2>/dev/null || true
    fi
    # snd_soc_dai_link_set_capabilities() removed from the API -> drop the call.
    if ! grep -rqs "snd_soc_dai_link_set_capabilities" "$snd"; then
        sed -i "/snd_soc_dai_link_set_capabilities(dai_link);/d" "$dir/wm8960-soundcard.c" 2>/dev/null || true
    fi
}

# ---------------------------------------------------------------------------
say "[4/7] Installing WM8960 Audio HAT driver"
# Kernel headers for the DKMS build (the Waveshare installer asks for the wrong
# package name on Trixie, so make sure the right one is present first).
run "apt-get install -y linux-headers-$(uname -r) || apt-get install -y linux-headers-rpi-v8 || true"
if lsmod | grep -q snd_soc_wm8960_soundcard; then
    say "WM8960 (Waveshare) driver already loaded — skipping"
else
    TMP="$(mktemp -d)"
    if run "git init -q '$TMP/wm8960'" &&
       run "git -C '$TMP/wm8960' fetch -q --depth 1 '$WM8960_REPO' '$WM8960_COMMIT'" &&
       run "git -C '$TMP/wm8960' -c advice.detachedHead=false checkout -q FETCH_HEAD" &&
       [ "$(git -C "$TMP/wm8960" rev-parse HEAD)" = "$WM8960_COMMIT" ]; then
        wm8960_asoc_compat_patch "$TMP/wm8960"   # kernel-ASoC compat (no-op on old kernels)
        ( cd "$TMP/wm8960" && run "./install.sh" ) \
            || warn "WM8960 install.sh failed — see the DKMS make.log"
    else
        warn "Could not fetch the WM8960 driver at commit $WM8960_COMMIT"
    fi
    rm -rf "$TMP"
fi

# ---------------------------------------------------------------------------
say "[5/7] Audio + UART"
# Make the WM8960 the capture/playback card: turn off onboard + HDMI audio.
run "perl -i -pe 's/^dtparam=audio=on/dtparam=audio=off/g' '$CONFIG_TXT'"
grep -q 'vc4-kms-v3d,noaudio' "$CONFIG_TXT" || \
    run "perl -i -pe 's/dtoverlay=vc4-kms-v3d\b/dtoverlay=vc4-kms-v3d,noaudio/g' '$CONFIG_TXT'"
# Free the UART for the SA818 (GPIO14/15 -> /dev/serial0). Do NOT disable-bt.
grep -q '^enable_uart=1' "$CONFIG_TXT" || run "echo 'enable_uart=1' >> '$CONFIG_TXT'"
run "perl -i -pe 's/\s*console=serial0,[0-9]+//g' '$CMDLINE'"
run "systemctl disable serial-getty@ttyS0.service 2>/dev/null || true"

# ---------------------------------------------------------------------------
say "[6/7] Board notes"
MODEL="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || true)"
say "Detected board: ${MODEL:-unknown}"
# [gpio] chip = auto resolves the right 40-pin header controller per model
# (incl. the Pi 5 RP1), so no manual gpiochip selection is needed.

# ---------------------------------------------------------------------------
say "[7/7] Enabling the smartspotd service"
# Seed a live config from the example if the operator hasn't created one yet.
if [ ! -f /etc/smartspotd/smartspotd.conf ]; then
    run "cp /etc/smartspotd/smartspotd.conf.example /etc/smartspotd/smartspotd.conf"
fi
run "systemctl daemon-reload"
# enable (not --now): WM8960 + UART need a reboot first, and the service won't
# pass config validation until the callsign is set below.
run "systemctl enable smartspotd.service"

cat <<EOF

$(say "Bootstrap complete — the smartspotd service is ENABLED (starts on boot).")
Before it can connect:
  1. edit /etc/smartspotd/smartspotd.conf — set [node] callsign
     (the radio comes up on 434.9250 MHz; on a VHF board take freq_rx and
      freq_tx out of [radio.main], or write your own there. One from before
      the band straps does not say that it is one: set band = vhf, too)
  2. sudo reboot                  # applies the WM8960 + UART firmware changes
  3. first connect enrolls a client cert — once a sysop signs it, the node
     connects automatically (watch: journalctl -u smartspotd -f)
Optional: sudo $REPO_DIR/ah-test   # verify the radio + audio path
EOF
