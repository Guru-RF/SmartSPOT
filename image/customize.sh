#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; adapted from TailChaser image/customize.sh
# (https://github.com/Guru-RF/TailChaser at d18734d), see image/PROVENANCE.md
# Changed for SmartSPOT, December 2026: adapted section by section.
#
# SmartSPOT: what makes the SD card image out of "Raspberry Pi OS Lite". Runs
# inside the image (build.sh chroots into it), never on a running system.
#
# The aim: write the card, power on. With a network cable the unit is on the
# network as smartspot.local. Without one, and with no Wi-Fi network it knows,
# it starts a setup network of its own (README.md). Nothing asks a question
# on the first boot, nothing transmits before the owner has given a callsign,
# and nobody can log in until the owner adds an SSH key.
#
# What bootstrap.sh does on a running Pi is done here at build time, step by
# step and in its order: the packages, the user, the build, the sound card's
# driver, the firmware settings. Nothing is fetched or compiled on the first
# boot (smartspot-firstboot.service and firstboot.sh are not used).
#
# Left exactly as Raspberry Pi OS ships it, because it works unattended:
#   - the first boot grows the root partition and filesystem to the whole
#     card and gives the card a disk identifier of its own ("resize" in
#     cmdline.txt);
#   - the first boot makes the SSH host keys (regenerate_ssh_host_keys);
#   - Ethernet with DHCP (NetworkManager), Wi-Fi and Bluetooth as they are;
#   - keyboard, locale, time zone: a hotspot needs no screen (UTC until set).

set -Eeuo pipefail
ERR_TRAP='printf "\ncustomize.sh: stopped at line %s: %s\n" "$LINENO" "$BASH_COMMAND" >&2'
# shellcheck disable=SC2064  # the text is meant to be taken now: it is the trap
trap "$ERR_TRAP" ERR

[ "${SMARTSPOT_IMAGE:-0}" = 1 ] ||
    { echo "customize.sh is for the image build only (image/build.sh runs it)" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "customize.sh: not root" >&2; exit 1; }

SRC=/opt/smartspot
IN=/tmp/inputs                  # what build.sh fetched and checked (pins.conf); not part of the image
VERSION=${SMARTSPOT_VERSION:-dev}
PROFILE=${SMARTSPOT_PROFILE:-public}
TARGET=${SMARTSPOT_TARGET:-legacy}         # the board and sound card the image is for (image/targets.conf)
VOCODER=${SMARTSPOT_VOCODER:-none}         # mbelib-neo: the software vocoder plugin, from the source build.sh fetched
NEW_HOSTNAME=${SMARTSPOT_HOSTNAME:-}       # empty: every card makes a name of its own (section 10)
TI_OUTPUT_MAX=${SMARTSPOT_TI_OUTPUT_MAX:-}  # [audio] ti_output_max, for a hotspot program from before ti_lo_gain; empty: no such line
CLOUD_INIT=${SMARTSPOT_CLOUD_INIT:-1}
PICO=${SMARTSPOT_PICO:-0}
VOICE=${SMARTSPOT_VOICE:-none}              # kristin: Piper and en_US-kristin-medium in /opt/piper, the daemon speaks with it (section 5)
KEEP_SOURCE=${SMARTSPOT_KEEP_SOURCE:-1}
PIPER_RELEASE=${SMARTSPOT_PIPER_RELEASE:?}
PIPER_SHA256=${SMARTSPOT_PIPER_SHA256:?}
KRISTIN_ONNX_SHA256=${SMARTSPOT_KRISTIN_ONNX_SHA256:?}
KRISTIN_JSON_SHA256=${SMARTSPOT_KRISTIN_JSON_SHA256:?}
KRISTIN_CARD_SHA256=${SMARTSPOT_KRISTIN_CARD_SHA256:?}
WM8960_DTBO_SHA256=${SMARTSPOT_WM8960_DTBO_SHA256:?}
TI_DTBO_SHA256=${SMARTSPOT_TI_DTBO_SHA256:?}
TAILSCALE_REPO=${SMARTSPOT_TAILSCALE_REPO:?}
TAILSCALE_VERSION=${SMARTSPOT_TAILSCALE_VERSION:?}
BLUEZ_VERSION=${SMARTSPOT_BLUEZ_VERSION:?}
PLYMOUTH_VERSION=${SMARTSPOT_PLYMOUTH_VERSION:?}
SERVICE_USER=smartspot          # runs smartspotd; no shell, no home (as bootstrap.sh makes it)
MAINT_USER=sysop                # logs in over SSH, with a key the owner adds
PORTAL_USER=smartspot-setup     # serves the setup pages; owns nothing
LIB=/usr/local/lib/smartspot-setup
CONFIG_TXT=/boot/firmware/config.txt
CMDLINE=/boot/firmware/cmdline.txt

info() { printf '    %s\n' "$*"; }
fail() { echo "customize.sh: $*" >&2; exit 1; }
[ -f "$SRC/Makefile" ] && [ -d "$SRC/image/setup/smartspot_setup" ] || fail "no source in $SRC"
[ -f "$CONFIG_TXT" ] && [ -f "$CMDLINE" ] || fail "no $CONFIG_TXT / $CMDLINE"
[ -d "$IN/wm8960" ] && [ -f "$IN/tailscale-archive-keyring.gpg" ] || fail "no inputs in $IN"
case $PROFILE in public | dev | bench) ;; *) fail "profile '$PROFILE'" ;; esac
case $VOCODER in none | mbelib-neo) ;; *) fail "vocoder '$VOCODER'" ;; esac
[ "$PROFILE" != bench ] || [ "$VOCODER" = none ] || fail "the private bench image brings its own vocoder source"
PLUGIN=/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so
WITH_PLUGIN=0
if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then WITH_PLUGIN=1; fi
# The voice: the one command the daemon speaks with ([audio] tts_cmd; text on stdin, {wav} the file it writes). Empty: pico2wave or CW.
case $VOICE in none | kristin) ;; *) fail "voice '$VOICE'" ;; esac
TTS_CMD=""
if [ "$VOICE" = kristin ]; then
    TTS_CMD="/opt/piper/piper -m /opt/piper/voice.onnx --length_scale 1.3 -f {wav}"
    [ "$PICO" = 0 ] || fail "no pico2wave beside the voice"
    [ -f "$IN/voice/piper.tar.gz" ] || fail "no Piper and voice in $IN/voice: no image with the voice without them"
else
    [ ! -e "$IN/voice" ] || fail "a voice was given to a build that did not ask for one"
fi

# The board and the sound card (image/targets.conf). "legacy": the WM8960 for every board, as before.
T_BOARD="" T_CODEC=wm8960 T_CARD=wm8960soundcard T_OVERLAY=wm8960-soundcard T_KERNEL="" T_COMPAT=""
if [ "$TARGET" != legacy ]; then
    T_CODEC=""
    read -r _ T_BOARD T_CODEC T_CARD T_OVERLAY T_KERNEL _ T_COMPAT < <(awk -v t="$TARGET" '!/^#/ && $1 == t' "$SRC/image/targets.conf") || true
    [ -n "$T_CODEC" ] && [ -n "$T_COMPAT" ] || fail "target '$TARGET' is not in image/targets.conf"
    case $T_CODEC in ti | wm8960) ;; *) fail "target $TARGET: codec '$T_CODEC'" ;; esac
    case $T_BOARD in
        pi4) BOARD_NAME="Raspberry Pi 4 Model B" ;;
        pi5) BOARD_NAME="Raspberry Pi 5" ;;
        pi02) BOARD_NAME="Raspberry Pi Zero 2 W" ;;
        *) fail "target $TARGET: board '$T_BOARD'" ;;
    esac
fi

# --- 1. packages ------------------------------------------------------------------------------------
#
# What bootstrap.sh installs to build smartspotd and the sound card's driver,
# and what the onboarding needs: NetworkManager (in the base image already),
# dnsmasq and nftables for the setup network, avahi for the name
# smartspot.local, sudo and python3 for the helper.
#
# The kernel headers are those of the kernels in this image, by their exact
# version: a "latest" header package would stop matching the day Raspberry Pi
# publishes a newer kernel, and the driver would silently not be built.

KERNELS=$(cd /lib/modules && for k in *; do [ ! -d "$k/kernel" ] || echo "$k"; done)
[ -n "$KERNELS" ] || fail "no kernel in the image"
HEADERS=""
for k in $KERNELS; do HEADERS="$HEADERS linux-headers-$k"; done

apt-get update -qq
# shellcheck disable=SC2086
apt-get install -y -qq --no-install-recommends \
    build-essential pkg-config git ca-certificates curl \
    libasound2-dev libopus-dev libgpiod-dev libssl-dev libgsm1-dev \
    network-manager dnsmasq-base nftables iw avahi-daemon \
    python3 sudo alsa-utils openssh-server \
    dkms i2c-tools libasound2-plugins $HEADERS >/dev/null
info "packages installed (kernel headers for: ${KERNELS//$'\n'/ })"

if [ "$PICO" = 1 ]; then
    # pico2wave: what smartspotd speaks with when no other command is set. Debian "non-free"; in every image of
    # a release, and in a TEST build that asks for it (SMARTSPOT_PICO=1). Without it every announcement that would be spoken goes out as
    # CW (Morse) instead: the daemon renders the voice first and falls back to CW when the voice command
    # fails (src/announce_worker.c). An owner who wants a voice installs one on the unit.
    apt-get install -y -qq --no-install-recommends libttspico-utils >/dev/null
    info "pico2wave installed (speech; Debian non-free, see PROVENANCE.md)"
elif [ "$VOICE" = kristin ]; then
    info "no pico2wave: announcements are spoken by Piper with en_US-kristin-medium (section 5)"
else
    info "no pico2wave (SMARTSPOT_PICO=0, a TEST build): announcements go out as CW (Morse)"
fi

# Raspberry Pi Connect (rpi-connect-lite, in Raspberry Pi OS Lite) is not in this image: Raspberry Pi
# publishes no source package for it, so its source could not go with the image (release/README.md).
# The unit is reached on its own network, Wi-Fi or LAN, and over Tailscale. Purged by itself: nothing
# in the image depends on it, and nothing else may go with it (checked).
if [ "$(dpkg-query -W -f='${Status}' rpi-connect-lite 2>/dev/null || true)" = "install ok installed" ]; then
    before=$(dpkg-query -W -f='${Package}\n' | sort)
    apt-get purge -y -qq rpi-connect-lite >/dev/null
    gone=$(comm -23 <(printf '%s\n' "$before") <(dpkg-query -W -f='${Package}\n' | sort) | tr '\n' ' ')
    [ "$gone" = "rpi-connect-lite " ] || fail "purging rpi-connect-lite took more with it: $gone"
fi
for p in rpi-connect-lite rpi-connect; do
    case $(dpkg-query -W -f='${Status}' "$p" 2>/dev/null || true) in
    "" | *not-installed) ;;
    *) fail "$p (Raspberry Pi Connect) is still in the image" ;;
    esac
done
info "Raspberry Pi Connect: not in the image (rpi-connect-lite purged)"

# BlueZ: every package of the source bluez in the image (in Raspberry Pi OS Lite: bluez and libbluetooth3)
# at exactly the version of pins.conf, from the Raspberry Pi archive. The base image's own version is no
# longer in that archive's signed index, so its source could not be checked against it. Only these packages
# change: installed by version, nothing new, nothing removed, nothing else upgraded (checked).
mapfile -t bluez_pkgs < <(dpkg-query -W -f='${db:Status-Abbrev}\t${Package}\t${source:Package}\n' |
    awk -F'\t' '$1 ~ /^ii/ && $3 == "bluez" { print $2 }' | sort)
[ "${#bluez_pkgs[@]}" -gt 0 ] || fail "no package of the source bluez in the base image"
before=$(dpkg-query -W -f='${Package} ${Version}\n' | sort)
apt-get install -y -qq --no-install-recommends "${bluez_pkgs[@]/%/=$BLUEZ_VERSION}" >/dev/null ||
    fail "BlueZ $BLUEZ_VERSION (pins.conf) could not be installed from the Raspberry Pi archive: ${bluez_pkgs[*]}"
changed=$(comm -3 <(printf '%s\n' "$before") <(dpkg-query -W -f='${Package} ${Version}\n' | sort) | awk '{ print $1 }' | sort -u | tr '\n' ' ')
[ "$changed" = "$(printf '%s ' "${bluez_pkgs[@]}")" ] || fail "installing BlueZ $BLUEZ_VERSION changed more than ${bluez_pkgs[*]}: $changed"
for p in "${bluez_pkgs[@]}"; do
    [ "$(dpkg-query -W -f='${Version}' "$p")" = "$BLUEZ_VERSION" ] || fail "$p is not BlueZ $BLUEZ_VERSION"
done
info "BlueZ $BLUEZ_VERSION (pinned): ${bluez_pkgs[*]}"

# --- 2. Tailscale: installed, and down ------------------------------------------------------------
#
# From Tailscale's own package repository, so that apt can keep it up to date
# later; in the image exactly the version of pins.conf. The repository's key is
# the one pinned there too (build.sh has checked its digest). It stays off until
# its owner joins a tailnet (System page, or smartspot-helper tailscale-login),
# and from then on it starts with the unit. No state of it is in the image.
#
# Without its Recommends: tailscale-archive-keyring would be a second copy of the
# key, as a package whose source Tailscale does not publish; iproute2, the other
# one, is in the image already. The key stays the pinned file. When Tailscale
# signs its repository with another key, apt on the unit refuses its updates,
# and says why, until the key is changed on purpose (pins.conf).

install -m 644 "$IN/tailscale-archive-keyring.gpg" /usr/share/keyrings/tailscale-archive-keyring.gpg
# shellcheck source=/dev/null
CODENAME=$(. /etc/os-release && echo "$VERSION_CODENAME")
[ -n "$CODENAME" ] || fail "/etc/os-release names no release"
printf '# Tailscale packages for debian %s\ndeb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] %s %s main\n' \
    "$CODENAME" "$TAILSCALE_REPO" "$CODENAME" >/etc/apt/sources.list.d/tailscale.list
apt-get update -qq
apt-get install -y -qq --no-install-recommends "tailscale=$TAILSCALE_VERSION" >/dev/null ||
    fail "Tailscale $TAILSCALE_VERSION (pins.conf) could not be installed from $TAILSCALE_REPO"
[ "$(dpkg-query -W -f='${Version}' tailscale)" = "$TAILSCALE_VERSION" ] || fail "Tailscale is not the pinned $TAILSCALE_VERSION"
for p in iptables iproute2; do
    [ "$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null || true)" = "install ok installed" ] || fail "$p is not installed (Tailscale needs it)"
done
case $(dpkg-query -W -f='${Status}' tailscale-archive-keyring 2>/dev/null || true) in
"" | *not-installed) ;;
*) fail "tailscale-archive-keyring is installed: the key is the pinned file, not a package" ;;
esac
cmp -s "$IN/tailscale-archive-keyring.gpg" /usr/share/keyrings/tailscale-archive-keyring.gpg || fail "the Tailscale key is not the pinned file any more"
! dpkg -S /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null 2>&1 || fail "a package owns the Tailscale key file"
systemctl disable tailscaled.service >/dev/null 2>&1 || true
rm -rf /var/lib/tailscale
info "Tailscale $(dpkg-query -W -f='${Version}' tailscale) installed (pinned), off"

# --- 3. the users -----------------------------------------------------------------------------------
#
# "smartspot" runs the daemon, as on a Pi set up with bootstrap.sh.
# "sysop" is for looking after the unit over SSH. Its password is locked: the
# only way in is a key the owner adds (which also switches the SSH server on).
# With a key it may use sudo, like the first user of a stock Raspberry Pi OS.
# "smartspot-setup" serves the setup pages and may do nothing else.

id "$SERVICE_USER" >/dev/null 2>&1 ||
    useradd --system --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
getent group gpio >/dev/null || groupadd --system gpio
usermod -aG audio,gpio,dialout "$SERVICE_USER"

id "$PORTAL_USER" >/dev/null 2>&1 ||
    useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$PORTAL_USER"

id "$MAINT_USER" >/dev/null 2>&1 || useradd --create-home --shell /bin/bash "$MAINT_USER"
usermod -aG sudo,audio,gpio,dialout "$MAINT_USER"
passwd -l "$MAINT_USER" >/dev/null
[ "$(passwd -S "$MAINT_USER" | awk '{ print $2 }')" = L ] || fail "the password of $MAINT_USER is not locked"
printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$MAINT_USER" >/etc/sudoers.d/010-smartspot-sysop
chmod 0440 /etc/sudoers.d/010-smartspot-sysop
visudo -cf /etc/sudoers.d/010-smartspot-sysop >/dev/null
info "users: $SERVICE_USER (the daemon), $MAINT_USER (SSH, password locked), $PORTAL_USER (the setup pages)"

# --- 4. the onboarding: smartspot-setup ---------------------------------------------------------------
#
# image/setup: the controller (Ethernet first, a setup network when there is
# no other), the setup pages, the helper. Python, standard library only.

install -d -m 755 "$LIB" "$LIB/bin" "$LIB/smartspot_setup"
install -m 644 "$SRC"/image/setup/smartspot_setup/*.py "$LIB/smartspot_setup/"
install -m 755 "$SRC"/image/setup/bin/* "$LIB/bin/"
ln -sfn "$LIB/bin/smartspot-helper" /usr/local/sbin/smartspot-helper
python3 -I -m compileall -q "$LIB/smartspot_setup" >/dev/null

install -d -m 755 /etc/smartspot-setup
install -m 644 "$SRC/image/etc/setup.conf" /etc/smartspot-setup/setup.conf
printf 'SSH_USER=%s\n' "$MAINT_USER" >/etc/smartspot-setup/system.conf
printf '%s\n' "$PROFILE" >/etc/smartspot-setup/profile

for u in smartspot-setup.service smartspot-setup-dns.service smartspot-setup-portal.service \
    smartspot-setup-lan.service smartspot-provision.service smartspot-hostkeys.service smartspot-hostname.service \
    smartspot-update-recover.service; do
    install -m 644 "$SRC/image/systemd/$u" "/etc/systemd/system/$u"
done
install -d -m 755 /etc/systemd/system/smartspotd.service.d
DROPINS="10-image.conf 15-links.conf"
# An image for one board and one sound card: the hotspot program starts on that board and with that card only
# (smartspot-audio-gate), after the card's own set-up.
[ "$TARGET" = legacy ] || DROPINS="$DROPINS 20-audio.conf 25-$( [ "$T_CODEC" = ti ] && echo ti-audio || echo wm8960).conf"
for d in $DROPINS; do
    install -m 644 "$SRC/image/systemd/smartspotd.service.d/$d" "/etc/systemd/system/smartspotd.service.d/$d"
done
if [ "$TARGET" != legacy ]; then
    install -d -m 755 /etc/smartspot-image
    {
        printf '# SmartSPOT image: the board and the sound card this image was made for (image/targets.conf).\n'
        printf '# smartspot-audio-gate starts the hotspot program on such a board, with this card, only.\n'
        printf 'target=%s\nboard=%s\ncodec=%s\ncard=%s\noverlay=%s\nkernel=%s\ncompatible=%s\n' \
            "$TARGET" "$T_BOARD" "$T_CODEC" "$T_CARD" "$T_OVERLAY" "$T_KERNEL" "$T_COMPAT"
    } >/etc/smartspot-image/hardware
    chmod 644 /etc/smartspot-image/hardware
    info "made for: $TARGET ($T_BOARD, $T_CODEC, card $T_CARD); smartspotd starts on such a board with that card only"
fi

# The boot partition holds this unit's setup secret once it runs (SMARTSPOT-ACCESS.txt) and may
# hold a file with a Wi-Fi passphrase for a moment (smartspot-setup.txt): for root only.
grep -Eq '^[^#[:space:]]+[[:space:]]+/boot/firmware[[:space:]]+vfat[[:space:]]+defaults[[:space:]]' /etc/fstab ||
    fail "/etc/fstab has no line for /boot/firmware as this script expects it"
sed -i -E 's|^([^#[:space:]]+[[:space:]]+/boot/firmware[[:space:]]+vfat[[:space:]]+)defaults([[:space:]])|\1defaults,umask=0077\2|' /etc/fstab
install -m 644 "$SRC/image/etc/smartspot-setup.example.txt" /boot/firmware/smartspot-setup.example.txt

install -d -m 755 /usr/share/doc/smartspot /usr/share/doc/smartspot/LICENSES
install -m 644 "$SRC/image/README.md" "$SRC/image/PROVENANCE.md" "$SRC/image/IMAGE-NOTICE.md" /usr/share/doc/smartspot/
install -m 644 "$SRC"/image/LICENSES/* /usr/share/doc/smartspot/LICENSES/
[ ! -f "$SRC/LICENSE" ] || install -m 644 "$SRC/LICENSE" /usr/share/doc/smartspot/LICENSE

helper_says=$({ /usr/local/sbin/smartspot-helper 2>&1 || true; })
grep -q 'wifi-add' <<<"$helper_says" || fail "smartspot-helper does not run"
info "smartspot-setup installed in $LIB"

# --- 5. smartspotd ------------------------------------------------------------------------------------
#
# Built here, from /opt/smartspot, with the Makefile's own targets. The image
# comes with the example configuration and its callsign N0CALL, which the
# daemon refuses; smartspotd.service is enabled but does not start before
# there is a real one (smartspotd.service.d/10-image.conf).
#
# Two lines of the example are not taken over:
#   [control] password   empty. The example's "hotspot" is known to everybody;
#                        with an empty password nobody can log in to the
#                        daemon's own login (what changes its configuration or
#                        restarts it) until the owner sets one.
#   [control] enabled    on, and bind stays 127.0.0.1:9999: the control port on the
#                        unit itself only. The setup pages on port 80 pass the
#                        dashboard's WebSocket on to it for who signed in with the
#                        setup code (image/README.md); nothing else can reach it.
#   [audio] tts_cmd      empty (the built-in pico2wave): the example names Piper, which is
#                        not in the image (its voice is not for handing out). In a TEST image
#                        with the voice (SMARTSPOT_VOICE=kristin): exactly the example's Piper
#                        command, with en_US-kristin-medium as /opt/piper/voice.onnx. In a TEST
#                        image with pico2wave (SMARTSPOT_PICO=1): empty, and spoken with it.
# And one is switched off until the owner wants it:
#   [brandmeister] user_db_url   empty. The example fetches the radioid.net user
#                        list (other people's personal data) by itself.

#
# The vocoder. The daemon can load a software vocoder plugin (docs/VOCODER.md);
# no codec is in this source tree.
#   without one   the daemon alone (VOCODER_BACKEND=none): no plugin is built,
#                 none is in the image. The digital modes need one, or a DV
#                 stick ([vocoder] backend = hardware); the analog modes do not.
#   mbelib-neo    (SMARTSPOT_VOCODER=mbelib-neo, or the private bench image) the
#                 plugin is built here from the codec source build.sh has fetched
#                 or been given, and checked file by file against the digests of
#                 the pinned revisions, and put on the tmpfs; it is installed where
#                 the daemon looks for it. Without that source the build STOPS: an
#                 image that asked for the vocoder is not made without it
#                 (bootstrap.sh's "build without it" is for a Pi, not for this).
if [ "$WITH_PLUGIN" = 1 ]; then
    NEO=$IN/vocoder/mbelib-neo
    PFFFT=$IN/vocoder/pffft-neo
    [ -f "$NEO/include/mbelib-neo/mbelib.h" ] && [ -f "$PFFFT/src/pffft.c" ] ||
        fail "no codec source in $IN/vocoder: no image with the vocoder plugin without it"
    VOC=("MBELIB_NEO_DIR=$NEO" "PFFFT_DIR=$PFFFT")
else
    [ ! -e "$IN/vocoder" ] || fail "codec source was given to a build that did not ask for the vocoder"
    VOC=("VOCODER_BACKEND=none")
fi
make -C "$SRC" clean >/dev/null
rm -rf "$SRC/build"
make -C "$SRC" -j"$(nproc)" VERSION="$VERSION" "${VOC[@]}" >/dev/null
make -C "$SRC" test-app VERSION="$VERSION" "${VOC[@]}" >/dev/null
make -C "$SRC" install VERSION="$VERSION" "${VOC[@]}" >/dev/null
if [ "${SMARTSPOT_BENCH_PRINT:-0}" = 1 ]; then
    bench=$IN/bench-print
    make -C "$SRC" -f Makefile -f "$bench/radio.mk" BENCH="$bench" VERSION="$VERSION" "${VOC[@]}" bench-radio >/dev/null
    install -d /usr/local/lib/smartspot-bench
    install -m 755 "$bench/radio" /usr/local/lib/smartspot-bench/
    install -m 644 "$bench/bench.py" /usr/local/lib/smartspot-bench/
    install -m 644 "$bench/smartspot-bench-print.service" /etc/systemd/system/
    # Give the bench radio the normal daemon's permissions and hardware
    # checks, but no enable link or override of smartspotd.service.
    system=/etc/systemd/system
    {
        sed '/^\[Install\]/,$d' "$system/smartspotd.service"
        cat "$system/smartspotd.service.d/"{10-image,20-audio,25-ti-audio}.conf "$bench/radio.conf"
    } >"$system/smartspot-bench-radio.service"
    systemctl enable smartspot-bench-print.service
    systemctl is-enabled --quiet smartspot-bench-print.service || fail "bench program is not enabled"
    info "TEST only: two Brother labels once, buffered CW and local parrot after writing board levels on each boot without a callsign"
fi
install -m 755 "$SRC/ah-test" /usr/local/sbin/ah-test
# The unit names the project's documentation: in the image, the public repository and no other GitHub address
# (a repository of the project under another name is replaced by it; verify checks every unit of the image).
PUBLIC_REPO=https://github.com/Guru-RF/SmartSPOT
sed -i -E "s#^Documentation=https://github\.com/Guru-RF/SmartSPOT[^/[:space:]]*/?\$#Documentation=$PUBLIC_REPO#" \
    /etc/systemd/system/smartspotd.service
other=$(grep -oE 'https?://github\.com/[A-Za-z0-9._/#-]*' /etc/systemd/system/smartspotd.service | sed 's/\.*$//' |
    grep -vxE 'https://github\.com/Guru-RF/SmartSPOT([/#][A-Za-z0-9._/#-]*)?' || true)
[ -z "$other" ] || fail "smartspotd.service names another repository than $PUBLIC_REPO: $other"
make -C "$SRC" clean >/dev/null
rm -rf "$SRC/build"
/usr/local/sbin/smartspotd -h >/dev/null 2>&1 || fail "smartspotd does not run"
if [ "$WITH_PLUGIN" = 1 ]; then
    [ -f "$PLUGIN" ] || fail "the vocoder plugin was not installed"
    [ "$(stat -c '%U:%G %a' "$PLUGIN")" = "root:root 644" ] || fail "$PLUGIN: $(stat -c '%U:%G %a' "$PLUGIN")"
    [ "$(stat -c '%U:%G %a' "$(dirname "$PLUGIN")")" = "root:root 755" ] || fail "$(dirname "$PLUGIN"): $(stat -c '%U:%G %a' "$(dirname "$PLUGIN")")"
    [ "$(find "$(dirname "$PLUGIN")" -mindepth 1 | wc -l)" = 1 ] || fail "$(dirname "$PLUGIN") holds more than the plugin"
else
    [ ! -e "$(dirname "$PLUGIN")" ] || fail "a vocoder plugin directory in an image that did not ask for the vocoder"
fi

install -d -m 0770 -o root -g "$SERVICE_USER" /etc/smartspotd
# An image for one sound card opens that card by its ALSA id (image/targets.conf); "legacy" keeps the example's plughw:0.
ALSA_DEVICE=""
[ "$TARGET" = legacy ] || ALSA_DEVICE="plughw:CARD=$T_CARD"
TI_OUTPUT_MAX="$TI_OUTPUT_MAX" ALSA_DEVICE="$ALSA_DEVICE" CODEC="$T_CODEC" TTS_CMD="$TTS_CMD" PICO="$PICO" python3 -I - <<'EOF'
import os
import re
import sys
sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup import nodeconf
with open("/etc/smartspotd/smartspotd.conf.example", encoding="utf-8") as f:
    text = f.read()
top = os.environ.get("TI_OUTPUT_MAX", "")
if top:
    # No level, and used by nothing any more: a hotspot program from before ti_lo_gain does not start with ti_output = 125 without it
    assert top.isdigit() and 0 <= int(top) <= 145, top
    text = nodeconf.set_key(text, "audio", "ti_output_max", str(int(top)))
    assert nodeconf.get_key(text, "audio", "ti_output_max") == str(int(top))
device = os.environ.get("ALSA_DEVICE", "")
if device:
    # the example's line says "WM8960 card" in its comment: the whole line is this image's own
    assert len(re.findall(r"(?m)^\s*alsa_device\s*=", text)) == 1, "alsa_device is in the example more than once"
    text = nodeconf.set_key(text, "audio", "alsa_device", device)
    text = re.sub(r"(?m)^\s*alsa_device\s*=.*$", "alsa_device   = %s   # this image's sound card, by its ALSA id "
                  "(image/targets.conf)" % device, text)
    assert nodeconf.get_key(text, "audio", "alsa_device") == device
if os.environ["CODEC"] == "ti":
    # Revision 6: the board says its band, and without a channel here the hotspot program takes the one of that band (src/detect.h).
    # Every other board keeps the example's, 434.9250 MHz.
    for key in ("freq_rx", "freq_tx"):
        text, n = re.subn(r"(?m)^(?=%s\s*=)" % key, "#", text)
        assert n == 1 and nodeconf.get_key(text, "radio.main", key) is None, key
for key in ("ti_output", "ti_lo_gain"):         # an image sets no level of the codec
    assert nodeconf.get_key(text, "audio", key) in (None, ""), key
text = nodeconf.set_key(text, "control", "password", "")
text = nodeconf.set_key(text, "control", "enabled", "on")
text = nodeconf.set_key(text, "audio", "tts_cmd", os.environ["TTS_CMD"])
text = nodeconf.set_key(text, "brandmeister", "user_db_url", "")
assert nodeconf.get_key(text, "audio", "tts_cmd") == os.environ["TTS_CMD"]
assert not (os.environ["TTS_CMD"] or os.environ["PICO"] == "1") or nodeconf.get_key(text, "audio", "announce_mode") == "voice"  # spoken, not Morse
assert nodeconf.get_key(text, "brandmeister", "user_db_url") == ""
# What goes to the transmitter, as the example has it (TailChaser's defaults): the links at one level, turned up by 15 dB at
# the most, and no ceiling, so that nothing else is touched.
assert nodeconf.get_key(text, "tx", "normalize") == "true"
assert nodeconf.get_key(text, "tx", "normalize_max_gain_db") == "15"
assert nodeconf.get_key(text, "tx", "limit_db") == "0"
# The sub-audible tones, as the example has them: in software (the module is given none), and announcements on.
assert nodeconf.get_key(text, "ctcss", "software") == "on"
assert nodeconf.get_key(text, "ctcss", "announce") == "on"
assert nodeconf.get_key(text, "node", "callsign") == "N0CALL"
assert nodeconf.get_key(text, "control", "password") == ""
assert nodeconf.get_key(text, "control", "enabled") == "on"
assert nodeconf.get_key(text, "control", "bind") == "127.0.0.1:9999"
assert nodeconf.get_key(text, "control", "web_root") == ""
assert nodeconf.get_key(text, "control", "token") == ""
with open("/etc/smartspotd/smartspotd.conf", "w", encoding="utf-8") as f:
    f.write(text)
EOF
chown root:"$SERVICE_USER" /etc/smartspotd/smartspotd.conf
chmod 0660 /etc/smartspotd/smartspotd.conf
if [ "${SMARTSPOT_BENCH_PRINT:-0}" = 1 ]; then
    python3 -I - <<'EOF'
import sys
from pathlib import Path
sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup import radio
fresh = Path("/etc/smartspotd/smartspotd.conf").read_text()
Path(radio.FACTORY_RADIO).write_text(radio.radio_sections(fresh))
EOF
fi
! "$LIB/bin/smartspot-ready" 2>/dev/null || fail "smartspot-ready lets the daemon start with N0CALL"
info "smartspotd $VERSION installed; callsign N0CALL, it does not start before the owner gives one"
[ -z "$TI_OUTPUT_MAX" ] || info "[audio] ti_output_max = $TI_OUTPUT_MAX, for a hotspot program from before ti_lo_gain; no level is set here"

# The voice (SMARTSPOT_VOICE=kristin; a TEST image, never a release). Piper as bootstrap.sh pins it: its prebuilt
# aarch64 archive, fetched by build.sh by its digest, unpacked into /opt/piper, which then holds exactly the files of
# image/voice/files-of-piper-<release>-aarch64.list. The voice en_US-kristin-medium (public domain), given by the builder and
# checked against pins.conf: /opt/piper/voice.onnx and voice.onnx.json, its model card in /usr/share/doc/smartspot/voice/.
# [audio] tts_cmd (above) names them. One phrase is spoken here as the daemon speaks, as its user, or no image is made.
if [ "$VOICE" = kristin ]; then
    V=$IN/voice
    [ ! -e /opt/piper ] || fail "/opt/piper was in the image before the voice"
    [ "$(sha256sum "$V/piper.tar.gz" | cut -d' ' -f1)" = "$PIPER_SHA256" ] || fail "the Piper archive is not the pinned one"
    for f in en_US-kristin-medium.onnx:$KRISTIN_ONNX_SHA256 en_US-kristin-medium.onnx.json:$KRISTIN_JSON_SHA256 MODEL_CARD:$KRISTIN_CARD_SHA256; do
        [ "$(sha256sum "$V/${f%%:*}" | cut -d' ' -f1)" = "${f#*:}" ] || fail "${f%%:*} is not the one pinned in image/pins.conf"
    done
    tar -C /opt --no-same-owner -xzf "$V/piper.tar.gz"
    # Every file and link of it, as build.sh lists a tree (tree_list): its digest, or where it points, and its path.
    have=$(cd /opt && find ./piper \( -type f -o -type l \) -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' f; do
        if [ -L "$f" ]; then printf 'link %s -> %s\n' "$f" "$(readlink "$f")"; else printf '%s %s\n' "$(sha256sum <"$f" | cut -c1-64)" "$f"; fi
    done)
    [ "$have" = "$(cat "$SRC/image/voice/files-of-piper-$PIPER_RELEASE-aarch64.list")" ] ||
        fail "/opt/piper does not hold exactly the files of image/voice/files-of-piper-$PIPER_RELEASE-aarch64.list"
    [ -z "$(find /opt/piper ! -type l \( ! -user root -o ! -group root -o -perm /022 \) -print -quit)" ] ||
        fail "/opt/piper holds a file that is not root's or that others may write"
    install -m 644 "$V/en_US-kristin-medium.onnx" /opt/piper/voice.onnx
    install -m 644 "$V/en_US-kristin-medium.onnx.json" /opt/piper/voice.onnx.json
    install -d -m 755 /usr/share/doc/smartspot/voice
    install -m 644 "$V/MODEL_CARD" /usr/share/doc/smartspot/voice/MODEL_CARD
    # As src/announce.c runs it: the command split at its spaces, {wav} the file it writes, the text on stdin.
    install -d -m 0700 -o "$SERVICE_USER" /tmp/voice-test
    printf 'SmartSPOT, voice test.\n' >/tmp/voice-test/say.txt
    read -r -a argv <<<"$TTS_CMD"
    for i in "${!argv[@]}"; do [ "${argv[i]}" != "{wav}" ] || argv[i]=/tmp/voice-test/o.wav; done
    setpriv --reuid="$SERVICE_USER" --regid="$SERVICE_USER" --init-groups -- "${argv[@]}" </tmp/voice-test/say.txt >/tmp/voice-test/out 2>&1 ||
        { cat /tmp/voice-test/out >&2; fail "Piper does not speak with the voice (as $SERVICE_USER)"; }
    said=$(python3 -I -c 'import sys, wave
w = wave.open(sys.argv[1])
if (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 22050) and w.getnframes() >= 22050:
    print("%.1f s" % (w.getnframes() / 22050.0))' /tmp/voice-test/o.wav) || said=""
    [ -n "$said" ] || fail "what Piper made is not the voice's speech: 22050 Hz, mono, 16 bit, a second at least"
    info "Piper $PIPER_RELEASE in /opt/piper as listed, en_US-kristin-medium beside it; as $SERVICE_USER it spoke $said of a test phrase"
else
    [ ! -e /opt/piper ] || fail "/opt/piper is in the image"
fi

# pico2wave (SMARTSPOT_PICO=1): one phrase is spoken the way smartspotd speaks with an empty [audio] tts_cmd, as its user, or
# no image is made. The command is the daemon's own, read out of its program (src/announce.c), and it has to be en-US. It is
# run as run_tts runs it: split at its spaces, {wav} a file in a directory of its own, {text} the text as one argument. What
# it writes has to be what read_wav takes: a RIFF WAVE of 16-bit samples, here mono at 16 kHz, and half a second at least.
if [ "$PICO" = 1 ]; then
    [ -z "$TTS_CMD" ] || fail "pico2wave, and [audio] tts_cmd names another program"
    own=$(grep -a -o -E 'pico2wave -l [A-Za-z-]+ -w \{wav\} \{text\}' /usr/local/sbin/smartspotd | sort -u) || own=""
    [ "$own" = "pico2wave -l en-US -w {wav} {text}" ] || fail "smartspotd's own command is not pico2wave -l en-US: '$own'"
    install -d -m 0700 -o "$SERVICE_USER" /tmp/pico-test
    read -r -a argv <<<"$own"
    for i in "${!argv[@]}"; do
        case ${argv[i]} in "{wav}") argv[i]=/tmp/pico-test/o.wav ;; "{text}") argv[i]="SmartSPOT, voice test." ;; esac
    done
    setpriv --reuid="$SERVICE_USER" --regid="$SERVICE_USER" --init-groups -- "${argv[@]}" </dev/null >/tmp/pico-test/out 2>&1 ||
        { cat /tmp/pico-test/out >&2; fail "pico2wave does not speak (as $SERVICE_USER)"; }
    said=$(python3 -I -c 'import hashlib, os, sys, wave
w = wave.open(sys.argv[1])
if (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000) and w.getnframes() >= 8000:
    with open(sys.argv[1], "rb") as f:
        print("%.2f s, %d bytes, sha256 %s" % (w.getnframes() / 16000.0, os.path.getsize(sys.argv[1]), hashlib.sha256(f.read()).hexdigest()))' \
        /tmp/pico-test/o.wav) || said=""
    [ -n "$said" ] || fail "what pico2wave wrote is not speech as smartspotd reads it: 16-bit mono at 16 kHz, half a second at least"
    info "pico2wave: smartspotd's own command ($own) spoke a test phrase as $SERVICE_USER, a wav of 16 kHz mono 16 bit: $said"
fi

# An image with the vocoder plugin: the daemon's own check of the vocoder, with the configuration the
# image carries (no [vocoder] section, as every configuration written before there was one).
# It opens no GPIO, radio, sound card, serial port or socket. All four directions have to pass.
if [ "$WITH_PLUGIN" = 1 ]; then
    voc=$(/usr/local/sbin/smartspotd -V -c /etc/smartspotd/smartspotd.conf 2>&1) ||
        { printf '%s\n' "$voc" >&2; fail "smartspotd -V: the vocoder plugin does not pass"; }
    printf '%s\n' "$voc" | sed -n 's/^[0-9:.]* \[INF\] /      /p'
    for want in 'AMBE+2 3600x2450 decode passed its known-answer test' 'AMBE+2 3600x2450 encode passed its known-answer test' \
        'AMBE 3600x2400 decode passed its known-answer test' 'AMBE 3600x2400 encode passed its known-answer test' \
        'no DV stick is looked for or opened' "plugin = $PLUGIN" "$SMARTSPOT_MBELIB_NEO_COMMIT" '(files match the reviewed revisions)'; do
        grep -qF -- "$want" <<<"$voc" || fail "smartspotd -V does not say: $want"
    done
    ! grep -qi 'UNVERIFIED' <<<"$voc" || fail "the plugin says it was built from unverified source"
    # The six licence files of the two trees, each under its path in its tree (the list of the source's NOTICE):
    # the GPL and ISC texts, and the PFFFT and FFTPACK terms, which ask for their notice next to the binary.
    for f in mbelib-neo/LICENSE mbelib-neo/LICENSES/GPL-2.0-or-later.txt mbelib-neo/LICENSES/ISC.txt \
        pffft-neo/LICENSE pffft-neo/third_party/pffft/LICENSE.txt pffft-neo/third_party/pffft/LicenseRef-PFFFT.txt; do
        install -D -m 644 "$IN/vocoder/$f" "/usr/share/doc/smartspot/vocoder-LICENSES/$f"
    done
    [ ! -e /usr/local/src/smartspot-vocoder ] || fail "codec source in /usr/local/src"
    if [ "$PROFILE" = bench ]; then
        install -m 644 "$SRC/image/PRIVATE-BENCH.md" /usr/share/doc/smartspot/PRIVATE-BENCH.md
        info "PRIVATE BENCH IMAGE: software vocoder plugin installed, all four directions pass its self-test; no DV stick"
    else
        # What the plugin is, where its source is and under which licences, and what this notice does not say.
        install -m 644 "$SRC/image/VOCODER-NOTICE.md" /usr/share/doc/smartspot/VOCODER-NOTICE.md
        info "software vocoder plugin (mbelib-neo, fetched by commit) installed, all four directions pass its self-test; no DV stick"
    fi
fi

# --- 6. the sound card --------------------------------------------------------------------------------
#
# The overlays are compiled here, from their source, by the image's own dtc (device-tree-compiler of the
# base image), and each has to come out as the file pinned in pins.conf. No overlay of the image is a
# file that came compiled from somewhere else.

command -v dtc >/dev/null || fail "the image has no dtc (device-tree-compiler) to compile its sound overlay with"
DTC_VERSION=$(dpkg-query -W -f='${Version}' device-tree-compiler)
overlay() {     # overlay SOURCE NAME SHA256 [dtc options]: compile, compare with the pin, install
    local src=$1 name=$2 want=$3 have
    shift 3
    mkdir -p /tmp/overlays
    dtc "$@" -I dts -O dtb -o "/tmp/overlays/$name.dtbo" "$src" 2>/tmp/overlays/"$name".warnings ||
        { cat /tmp/overlays/"$name".warnings >&2; fail "dtc could not compile $src"; }
    have=$(sha256sum "/tmp/overlays/$name.dtbo" | cut -d' ' -f1)
    [ "$have" = "$want" ] || fail "$name.dtbo compiled by this image's dtc ($DTC_VERSION) is $have, not the pinned $want"
    install -m 644 "/tmp/overlays/$name.dtbo" "/boot/firmware/overlays/$name.dtbo"
    rm -rf /tmp/overlays
}
if [ "$TARGET" != legacy ]; then
    KFLAV="" KBOARD=""
    for k in $KERNELS; do case $k in *-rpi-"$T_KERNEL") KBOARD=$k ;; esac; KFLAV="$KFLAV $k"; done
    [ -n "$KBOARD" ] || fail "target $TARGET: no kernel *-rpi-$T_KERNEL in the image (it has:$KFLAV)"
fi

if [ "$T_CODEC" = ti ]; then
# The TI TLV320AIC3204 of the 5th-generation board. Its drivers are the kernel's own (codec, its I2C part, the
# card), in every kernel of the base image: nothing is built. The overlay: image/overlays/smartspot-ti-aic3204.dts.
# Once per boot, before the hotspot program, ti-audio sets the codec's route and checks that capture runs
# (smartspot-ti-audio.service); smartspot-audio-gate lets the program start only when that passed.
for m in snd-soc-tlv320aic32x4 snd-soc-tlv320aic32x4-i2c snd-soc-audiosense-pi; do
    [ -n "$(find "/lib/modules/$KBOARD/kernel/sound" -name "$m.ko*" 2>/dev/null)" ] || fail "$m is not in the kernel $KBOARD"
done
overlay "$SRC/image/overlays/smartspot-ti-aic3204.dts" smartspot-ti-aic3204 "$TI_DTBO_SHA256" -@
install -d -m 755 /usr/local/lib/smartspot-audio
install -m 755 "$SRC/image/audio/ti-audio" /usr/local/lib/smartspot-audio/ti-audio
install -m 644 "$SRC/image/audio/ti-level.py" /usr/local/lib/smartspot-audio/ti-level.py
install -m 644 "$SRC/image/systemd/smartspot-ti-audio.service" /etc/systemd/system/smartspot-ti-audio.service
systemctl enable smartspot-ti-audio.service >/dev/null 2>&1
systemctl is-enabled --quiet smartspot-ti-audio.service || fail "smartspot-ti-audio.service is not enabled"
info "TI TLV320AIC3204: kernel drivers of $KBOARD; overlay compiled by dtc $DTC_VERSION as pinned; ti-audio before smartspotd"
else
# The WM8960 Audio HAT driver: the steps of the driver's own install.sh (which bootstrap.sh runs on a Pi),
# at the commit pinned in pins.conf, for every kernel in the image instead of the running one. Before the
# build the source gets the same adjustments for newer kernels as on a Pi: the function is taken from
# bootstrap.sh as it is.

MOD=wm8960-soundcard
MODVER=1.0
rm -rf "/usr/src/$MOD-$MODVER"
mkdir -p "/usr/src/$MOD-$MODVER"
cp -a "$IN"/wm8960/* "/usr/src/$MOD-$MODVER/"
eval "$(sed -n '/^wm8960_asoc_compat_patch() {$/,/^}$/p' "$SRC/bootstrap.sh")"
declare -F wm8960_asoc_compat_patch >/dev/null || fail "bootstrap.sh has no wm8960_asoc_compat_patch any more"
before=$(cat "/usr/src/$MOD-$MODVER"/*.c | sha256sum)
# bootstrap.sh does not run with pipefail or an ERR trap: its function is run as it is meant to be
trap - ERR; set +o pipefail
wm8960_asoc_compat_patch "/usr/src/$MOD-$MODVER"
set -o pipefail
# shellcheck disable=SC2064
trap "$ERR_TRAP" ERR
[ "$before" = "$(cat "/usr/src/$MOD-$MODVER"/*.c | sha256sum)" ] && patched="needed no adjustment" || patched="adjusted for this kernel by bootstrap.sh's wm8960_asoc_compat_patch"
dkms add -m "$MOD" -v "$MODVER" >/dev/null
for k in $KERNELS; do
    dkms build -m "$MOD" -v "$MODVER" -k "$k" >/dev/null ||
        { cat "/var/lib/dkms/$MOD/$MODVER/build/make.log" >&2 2>/dev/null; fail "the WM8960 driver does not build for $k"; }
    dkms install --force -m "$MOD" -v "$MODVER" -k "$k" >/dev/null
    for m in snd-soc-wm8960 snd-soc-wm8960-soundcard; do
        [ -n "$(find "/lib/modules/$k/updates" -name "$m.ko*" 2>/dev/null)" ] || fail "$m was not installed for $k"
    done
done
mkdir -p "/var/lib/dkms/$MOD/$MODVER/0.0.0"       # install.sh: keeps the source over kernel updates
# dkms may have made itself a key to sign modules with. A key made here would be the same on
# every card: gone. (These kernels do not check signatures; dkms makes a new one when it needs it.)
rm -f /var/lib/dkms/mok.key /var/lib/dkms/mok.pub

# install.sh: "cp wm8960-soundcard.dtbo /boot/overlays" (a link to /boot/firmware/overlays here). The overlay is
# compiled here from the driver's wm8960-soundcard.dts with the options of its builddtbo.sh; the result has to be the
# pinned file, which is also the one the driver ships prebuilt (compared here too).
overlay "$IN/wm8960/wm8960-soundcard.dts" wm8960-soundcard "$WM8960_DTBO_SHA256" -@ -b 0 -Wno-unit_address_vs_reg
[ "$(sha256sum "$IN/wm8960/wm8960-soundcard.dtbo" | cut -d' ' -f1)" = "$WM8960_DTBO_SHA256" ] ||
    fail "the driver's prebuilt wm8960-soundcard.dtbo is not the one its source compiles to"
for m in i2c-dev snd-soc-wm8960 snd-soc-wm8960-soundcard; do
    grep -qx "$m" /etc/modules || echo "$m" >>/etc/modules
done
mkdir -p /etc/wm8960-soundcard
cp "$IN"/wm8960/*.conf "$IN"/wm8960/*.state /etc/wm8960-soundcard/
install -m 755 "$IN/wm8960/wm8960-soundcard" /usr/bin/wm8960-soundcard
install -m 644 "$IN/wm8960/wm8960-soundcard.service" /lib/systemd/system/wm8960-soundcard.service
systemctl enable wm8960-soundcard.service >/dev/null 2>&1
info "WM8960 driver ${SMARTSPOT_WM8960_COMMIT:0:12} built for: ${KERNELS//$'\n'/ } ($patched); overlay compiled by dtc $DTC_VERSION as pinned"
fi

# --- 7. the firmware: UART, sound ---------------------------------------------------------------------
#
# As bootstrap.sh does ("[5/7] Audio + UART") and the driver's install.sh: the
# serial port is the SA818's (no console on it; Bluetooth stays), the Pi's own
# audio is off so that the HAT is the sound card, I2C and I2S are on.

sed -i 's/^dtparam=audio=on/dtparam=audio=off/' "$CONFIG_TXT"
grep -q 'vc4-kms-v3d,noaudio' "$CONFIG_TXT" ||
    sed -i 's/^dtoverlay=vc4-kms-v3d$/dtoverlay=vc4-kms-v3d,noaudio/' "$CONFIG_TXT"
sed -i -e 's:^#dtparam=i2c_arm=on:dtparam=i2c_arm=on:' -e 's:^#dtparam=i2s=on:dtparam=i2s=on:' "$CONFIG_TXT"
sed -i -E -e 's/[[:space:]]*console=serial0,[0-9]+//g' -e 's/^[[:space:]]+//' "$CMDLINE"
systemctl disable serial-getty@ttyS0.service >/dev/null 2>&1 || true
need_i2c=1 need_i2s=1
! grep -q '^dtparam=i2c_arm=on' "$CONFIG_TXT" || need_i2c=0
! grep -q '^dtparam=i2s=on' "$CONFIG_TXT" || need_i2s=0
case $T_CODEC in ti) CODEC_NAME="the TI TLV320AIC3204 (5th-generation board)" ;; *) CODEC_NAME="the WM8960 (4th-generation and older boards)" ;; esac
{
    printf '\n# --- SmartSPOT image ---\n[all]\n'
    [ "$need_i2c" = 0 ] || printf 'dtparam=i2c_arm=on\n'
    [ "$need_i2s" = 0 ] || printf 'dtparam=i2s=on\n'
    printf '# The serial port (GPIO 14/15) is the SA818 radio module.\nenable_uart=1\n'
    if [ "$TARGET" = legacy ]; then
        printf '# The WM8960 Audio HAT.\ndtoverlay=i2s-mmap\ndtoverlay=wm8960-soundcard\n'
    else
        # Close the model filter at once. CM0 also reads [pi02], so restrict it to the Zero 2 W's type.
        printf '# This image (%s) is for a %s with %s.\n' "$TARGET" "$BOARD_NAME" "$CODEC_NAME"
        printf '# smartspot-audio-gate checks the board and sound card before starting the hotspot.\n'
        printf '[%s]\n' "$T_BOARD"
        [ "$T_BOARD" != pi02 ] || printf '[board-type=0x12]\n'
        printf 'dtoverlay=%s\n[all]\n' "$T_OVERLAY"
    fi
    printf '# --- end of SmartSPOT image ---\n'
} >>"$CONFIG_TXT"
! grep -q 'console=serial0' "$CMDLINE" || fail "cmdline.txt still has a console on the serial port"
grep -q '^dtparam=audio=off' "$CONFIG_TXT" || fail "config.txt: the Pi's own audio is not off"
[ "$(grep -c -E '^[[:space:]]*dtoverlay=(wm8960-soundcard|smartspot-ti-aic3204|audiosense-pi)([,:[:space:]]|$)' "$CONFIG_TXT")" = 1 ] ||
    fail "config.txt does not load exactly one sound overlay"
[ -f "/boot/firmware/overlays/$T_OVERLAY.dtbo" ] || fail "overlays/$T_OVERLAY.dtbo is not on the boot partition"
info "serial port free for the SA818, the Pi's own audio off, sound overlay $T_OVERLAY on${T_BOARD:+ for [$T_BOARD] only}"

# The screen at the unit (README.md, "A monitor and a keyboard at the unit"): the first HDMI socket counts as
# connected, whatever the monitor says (vc4.force_hotplug=1). A monitor that is asleep when the unit starts tells
# the kernel nothing, and the unit would have no display until somebody pulls the plug. One word at the end of
# cmdline.txt, put there by the program a unit has for it too (bootline.py: it says what it leaves alone, which is
# every other word, and a line that says something on this already). No mode is set, and nothing is forced on a
# monitor: the kernel asks it what it can do, as for any other. The same for every image, whatever its sound card.
"$LIB/bin/smartspot-bootline" hotplug "$CMDLINE" >/dev/null || fail "cmdline.txt: the default for HDMI could not be set"
[ "$(tr -s ' \t' '\n\n' <"$CMDLINE" | grep -Ec '^vc4\.force[-_]hotplug=')" = 1 ] ||
    fail "cmdline.txt does not have vc4.force_hotplug exactly once"
info "HDMI: $("$LIB/bin/smartspot-bootline" show "$CMDLINE" | sed -n '1s/^cmdline\.txt: //p')"

# The console with the setup information and the dashboard (hdmi.py, on tty7): the programs are in $LIB since
# section 4, and these units start them. The service runs as the user of the setup pages, on that one console;
# the setup access of a card nobody has set up is written there by the socket's own small program.
for u in smartspot-hdmi.service smartspot-hdmi-access.socket smartspot-hdmi-access@.service; do
    install -m 644 "$SRC/image/systemd/$u" "/etc/systemd/system/$u"
done
# The way back when that console does not come: the login prompt on the first console, with the unit's name above it.
# Raspberry Pi OS leaves it to its first-boot wizard to switch this on, and the wizard is off here (section 8).
SCREEN_UNITS="smartspot-hdmi.service smartspot-hdmi-access.socket getty@tty1.service"
# shellcheck disable=SC2086
systemctl enable $SCREEN_UNITS >/dev/null 2>&1
for u in $SCREEN_UNITS; do systemctl is-enabled --quiet "$u" || fail "$u is not enabled"; done

# The logo while the unit starts: Debian's Plymouth, with the theme of image/plymouth/smartspot. It has to be in the
# initramfs, and so has the display's driver (the hook smartspot-kms), so both of them are made anew: the firmware
# takes initramfs8 on a Pi 4 or Zero 2 W and initramfs_2712 on a Pi 5, and every image has both. Four packages come, nothing else
# changes (checked). plymouth-label and plymouth-themes are left out: the theme writes no text.
before=$(dpkg-query -W -f='${Package} ${Version}\n' | sort)
kept=/tmp/initramfs-before
mkdir "$kept"
for k in $KERNELS; do
    [ -f "/boot/initrd.img-$k" ] || fail "no /boot/initrd.img-$k in the base image"
    lsinitramfs "/boot/initrd.img-$k" | sort -u >"$kept/$k"
    [ "$(wc -l <"$kept/$k")" -gt 100 ] || fail "/boot/initrd.img-$k of the base image could not be listed"
done
install -d -m 755 /usr/share/plymouth/themes/smartspot /etc/initramfs-tools/hooks
install -m 644 "$SRC"/image/plymouth/smartspot/* /usr/share/plymouth/themes/smartspot/
install -m 755 "$SRC/image/plymouth/smartspot-kms" /etc/initramfs-tools/hooks/smartspot-kms
# Raspberry Pi makes the initramfs of its image with MODULES=most, for every board, and then leaves "dep" for the unit
# itself: only what that board needs. Here "dep" would mean the machine that builds the image. In the same way
# FSTYPE=auto looks at the card itself for its file system, to take fsck along for it; there is no card here, so
# without the name the check of the card at each start would be lost. So: most and ext4, now, and the file as it was
# again afterwards.
INITRAMFS_CONF=/etc/initramfs-tools/initramfs.conf
for want in MODULES=dep FSTYPE=auto; do
    grep -qx "$want" "$INITRAMFS_CONF" || fail "$INITRAMFS_CONF of the base image does not say $want; this script needs a look"
done
cp -p "$INITRAMFS_CONF" "$kept/initramfs.conf"
sed -i 's/^MODULES=dep$/MODULES=most/; s/^FSTYPE=auto$/FSTYPE=ext4/' "$INITRAMFS_CONF"
apt-get install -y -qq --no-install-recommends "plymouth=$PLYMOUTH_VERSION" "libplymouth5=$PLYMOUTH_VERSION" >/dev/null ||
    fail "Plymouth $PLYMOUTH_VERSION (pins.conf) could not be installed from the Debian archive"
after=$(dpkg-query -W -f='${Package} ${Version}\n' | sort)
[ -z "$(comm -23 <(printf '%s\n' "$before") <(printf '%s\n' "$after"))" ] || fail "installing Plymouth changed or removed another package"
came=$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after") | awk '{ print $1 }' | tr '\n' ' ')
[ "$came" = "libevdev2 libplymouth5 libxkbcommon0 plymouth " ] || fail "installing Plymouth brought other packages than expected: $came"
plymouth-set-default-theme smartspot
[ "$(plymouth-set-default-theme)" = smartspot ] || fail "Plymouth does not take the theme smartspot"
update-initramfs -u -k all >"$kept/log" 2>&1 || { cat "$kept/log" >&2; fail "the initramfs could not be made"; }
cp -p "$kept/initramfs.conf" "$INITRAMFS_CONF"
for k in $KERNELS; do
    case $k in *-rpi-v8) fw=initramfs8 ;; *-rpi-2712) fw=initramfs_2712 ;; *) fail "no name known for the initramfs of $k on the boot partition" ;; esac
    lsinitramfs "/boot/initrd.img-$k" | sort -u >"$kept/$k.new"
    lost=$(comm -23 "$kept/$k" "$kept/$k.new" | sed -n '1,5p' | tr '\n' ' ')
    [ -z "$lost" ] || fail "the new initramfs of $k lacks what Raspberry Pi OS had in it: $lost"
    for want in usr/sbin/plymouthd usr/share/plymouth/themes/smartspot/logo.png; do
        grep -qx "$want" "$kept/$k.new" || fail "$want is not in the initramfs of $k"
    done
    grep -q '/vc4\.ko' "$kept/$k.new" || fail "the display's driver (vc4) is not in the initramfs of $k"
    cmp -s "/boot/initrd.img-$k" "/boot/firmware/$fw" || fail "$fw on the boot partition is not the initramfs of $k"
done
rm -rf "$kept"
info "Plymouth $PLYMOUTH_VERSION (pinned), theme smartspot, in the initramfs of: ${KERNELS//$'\n'/ }"

# And the words for it at the end of cmdline.txt: a quiet start with the logo (bootline.py). "resize" and all the rest stay.
"$LIB/bin/smartspot-bootline" splash "$CMDLINE" >/dev/null || fail "cmdline.txt: the words for the logo could not be set"
info "the start: $("$LIB/bin/smartspot-bootline" show "$CMDLINE" | sed -n '3s/^cmdline\.txt: //p')"

# --- 8. no questions on the first boot ------------------------------------------------------------
#
# A stock image starts userconfig.service on the first boot: it asks for a
# keyboard layout, a user name and a password on the screen. Here there is
# nothing to ask, and the screen is another program's (section 7). Masked, and what goes with it removed: the
# SSH banner that says no user has been set up yet, and the wizard's state.

systemctl disable userconfig.service >/dev/null 2>&1 || true
ln -sfn /dev/null /etc/systemd/system/userconfig.service
rm -f /etc/ssh/sshd_config.d/rename_user.conf
rm -rf /var/lib/userconf-pi
rm -f /boot/firmware/userconf /boot/firmware/userconf.txt
info "first-boot wizard off"

# --- 9. SSH: off, and keys only -------------------------------------------------------------------
#
# Off until the owner adds the first key (on the setup pages, from the boot
# partition, or with smartspot-helper ssh-add: each switches it on). The stock
# switch stays as well — an empty file called "ssh" on the boot partition —
# and lets nobody in by itself: no user has a password, and passwords are not
# taken.

systemctl disable ssh.service ssh.socket >/dev/null 2>&1 || true
rm -f /boot/firmware/ssh /boot/firmware/ssh.txt
mkdir -p /etc/ssh/sshd_config.d
install -m 644 "$SRC/image/etc/sshd-smartspot.conf" /etc/ssh/sshd_config.d/10-smartspot.conf

# systemd may, on a first boot, apply its presets, and a unit without a preset
# counts as "enable". These lines keep that right.
mkdir -p /etc/systemd/system-preset
install -m 644 "$SRC/image/etc/smartspot.preset" /etc/systemd/system-preset/00-smartspot.preset
if [ "$T_CODEC" = ti ]; then
    # no WM8960 driver and no loader in a TI image; the TI set-up instead
    sed -i '/^enable wm8960-soundcard\.service$/d' /etc/systemd/system-preset/00-smartspot.preset
    printf 'enable smartspot-ti-audio.service\n' >>/etc/systemd/system-preset/00-smartspot.preset
fi
systemctl enable smartspot-setup.service smartspot-provision.service smartspot-hostkeys.service smartspotd.service \
    smartspot-hostname.service smartspot-update-recover.service >/dev/null 2>&1
for u in smartspot-setup.service smartspot-provision.service smartspot-hostkeys.service smartspotd.service smartspot-hostname.service \
    smartspot-update-recover.service; do
    systemctl is-enabled --quiet "$u" || fail "$u is not enabled"
done
for u in smartspot-setup-dns.service smartspot-setup-portal.service smartspot-setup-lan.service ssh.service tailscaled.service; do
    # "static" (a unit that only another one starts) is not enabled; is-enabled calls it a success
    case $(systemctl is-enabled "$u" 2>/dev/null || true) in enabled | enabled-runtime | alias) fail "$u is enabled" ;; esac
done
info "SSH off, keys only"

# --- 10. host name, and where the unit is found ---------------------------------------------------
#
# Without SMARTSPOT_HOSTNAME the image is called smartspot and carries a note (unit-name.pending): at its
# first start every card makes a name of its own, smartspot-xxxx, from random numbers of its own, before
# anything uses the name (smartspot-hostname.service, unitname.py). With it, every card has that name.
# A screen, when there is one, says the name above the login prompt.

PENDING=/etc/smartspot-setup/unit-name.pending
if [ -n "$NEW_HOSTNAME" ]; then
    rm -f "$PENDING"
else
    NEW_HOSTNAME=smartspot
    printf 'This unit makes a name of its own at its first start (smartspot-hostname.service).\n' >"$PENDING"
    chmod 644 "$PENDING"
fi
printf '%s\n' "$NEW_HOSTNAME" >/etc/hostname
if grep -q '^127\.0\.1\.1[[:space:]]' /etc/hosts; then
    sed -i "s/^127\.0\.1\.1[[:space:]].*/127.0.1.1\t\t$NEW_HOSTNAME/" /etc/hosts
else
    printf '127.0.1.1\t\t%s\n' "$NEW_HOSTNAME" >>/etc/hosts
fi
cat >/etc/issue <<'EOF'
SmartSPOT — \n

  On a network: this unit is \n.local (address \4).
  With no network it starts a Wi-Fi network of its own for the setup. Its name
  and passphrase are in the file SMARTSPOT-ACCESS.txt on the SD card.

  Logging in here or over SSH needs a key (user sysop); the setup pages add one.

EOF
if [ "$TARGET" != legacy ]; then
    printf '  This image (%s) is for a %s with %s.\n\n' "$TARGET" "$BOARD_NAME" "$CODEC_NAME" >>/etc/issue
fi
if [ -e "$PENDING" ]; then info "host name: smartspot-xxxx, made by each card at its first start"; else info "host name $NEW_HOSTNAME"; fi

# --- 11. cloud-init -------------------------------------------------------------------------------
#
# Raspberry Pi OS configures itself on the first boot through cloud-init, from
# user-data and network-config on the boot partition. That is where Raspberry
# Pi Imager writes its settings (a host name, a user, an SSH key, a Wi-Fi
# network), so by default it stays. Without settings it does nothing that
# shows. SMARTSPOT_CLOUD_INIT=0 switches it off for good.

if [ "$CLOUD_INIT" = 0 ] && [ -d /etc/cloud ]; then
    : >/etc/cloud/cloud-init.disabled
    info "cloud-init off"
else
    info "cloud-init as stock"
fi

# --- 12. the image that lets its maker in (never the default) ---------------------------------------
#
# SMARTSPOT_PROFILE=dev: the given public keys may log in as sysop from the
# first boot. Checked by the same rules as a key added later. build.sh names
# such an image ...-DEV, and image/verify refuses it as a public one.

if [ "$PROFILE" = dev ]; then
    [ -s "$IN/dev_authorized_keys" ] || fail "profile dev without keys"
    install -d -m 700 -o "$MAINT_USER" -g "$MAINT_USER" "/home/$MAINT_USER/.ssh"
    python3 -I - "$IN/dev_authorized_keys" "/home/$MAINT_USER/.ssh/authorized_keys" <<'EOF'
import sys
sys.path.insert(0, "/usr/local/lib/smartspot-setup")
from smartspot_setup import sshkeys
keys = []
with open(sys.argv[1], encoding="utf-8") as f:
    for text in f:
        if text.strip() and not text.lstrip().startswith("#"):
            keys.append(sshkeys.new_key(text))
if not keys:
    sys.exit("no key in the file")
if len({k["fingerprint"] for k, _ in keys}) != len(keys):
    sys.exit("the same key twice")
with open(sys.argv[2], "w", encoding="utf-8") as f:
    for k, line in keys:
        f.write(line + "\n")
        print("    key for sysop: %s %s" % (k["type"], k["fingerprint"]))
EOF
    chown "$MAINT_USER:$MAINT_USER" "/home/$MAINT_USER/.ssh/authorized_keys"
    chmod 600 "/home/$MAINT_USER/.ssh/authorized_keys"
    sed -i -e 's/^disable ssh\.service$/enable ssh.service/' /etc/systemd/system-preset/00-smartspot.preset
    systemctl enable ssh.service >/dev/null 2>&1
    printf '  THIS IS A DEVELOPER IMAGE: its maker can log in. Not for handing out.\n\n' >>/etc/issue
    info "DEVELOPER IMAGE: SSH on from the first boot for the given keys"
else
    [ ! -e "/home/$MAINT_USER/.ssh/authorized_keys" ] || fail "there is an authorized_keys in the image for everybody"
fi
if [ "$PROFILE" = bench ]; then
    printf '  PRIVATE BENCH IMAGE (%s): software vocoder built in, experimental.\n  For its owner'"'"'s bench only. Not for handing out.\n\n' "$VERSION" >>/etc/issue
fi

# --- 13. every card is its own machine ------------------------------------------------------------
#
# /etc/machine-id holds the word "uninitialized", as in the stock image. An
# empty file would also get a fresh ID on the first boot, but systemd would
# not call that boot a first boot, and the stock services that grow the
# filesystem and make the SSH host keys would not run.
#
# Nothing that has to differ from card to card is made here: no SSH host
# keys, no Tailscale state, no setup secret (the unit makes its own on its
# first start), no saved Wi-Fi network.

printf 'uninitialized\n' >/etc/machine-id
rm -f /var/lib/dbus/machine-id
rm -f /etc/ssh/ssh_host_*
rm -rf /var/lib/tailscale /var/lib/smartspot-setup /run/smartspot-setup
rm -f /var/lib/NetworkManager/secret_key /var/lib/NetworkManager/*.lease /var/lib/systemd/random-seed
[ -z "$(ls -A /etc/NetworkManager/system-connections 2>/dev/null)" ] || fail "there is a saved network in the image"
rm -f /boot/firmware/SMARTSPOT-ACCESS.txt /boot/firmware/smartspot-setup.txt /boot/firmware/smartspot-setup.done.txt
info "machine-id: uninitialized; no host keys, no Tailscale state, no setup secret"

# Nobody has set up a card that comes out of here, and nobody can know its setup code before its first start has written it to
# the card. Until somebody has (smartspot-setup.txt, the setup code, a callsign: setup/smartspot_setup/factory.py), Shut down… on
# its first page asks for no code. This note says which card that is: it is made here and nowhere else, the setup service takes it
# away for good, and a unit brought up to date in place never has it. (The same text is in factory.py and image/checks/payload.py.)
FACTORY=/etc/smartspot-setup/factory-new
printf 'As the image made it: nobody has set up this unit yet, so Shut down... before signing in needs no setup code. The setup service takes this note away for good once it is set up.\n' >"$FACTORY"
chown 0:0 "$FACTORY"
chmod 644 "$FACTORY"
info "a card as the image made it: $FACTORY"

# For the TI codec: no level of it is in the configuration of a new card. The note says so, and the setup service sets the radio
# defaults once, when it has found the hardware they were measured with (setup/smartspot_setup/radio.py, first()), and takes the
# note away. A unit brought up to date in place never has it.
if [ "$T_CODEC" = ti ]; then
    LEVELS_NEW=/etc/smartspot-setup/radio-levels-new
    printf 'As the image made it: nobody has set the levels of the sound chip yet.\n' >"$LEVELS_NEW"
    chown 0:0 "$LEVELS_NEW"
    chmod 644 "$LEVELS_NEW"
    info "a card without levels of the codec: $LEVELS_NEW"
fi

if [ "$KEEP_SOURCE" != 1 ]; then
    rm -rf "$SRC"
    info "/opt/smartspot removed"
fi
