#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image; adapted from TailChaser image/build.sh
# (https://github.com/Guru-RF/TailChaser at d18734d), see image/PROVENANCE.md
# Changed for SmartSPOT, December 2026: rewritten to run without root.
#
# SmartSPOT: build a ready-to-write SD card image for the Raspberry Pi.
#
#   image/build.sh                  the image for everybody
#   image/build.sh --fetch-only     get and check the pinned inputs, build nothing
#   image/build.sh --plan           check the settings and say what would be built (key=value lines), nothing else
#   image/build.sh --builder        build only the container image/verify opens an image in, nothing else
#
# It takes the pinned Raspberry Pi OS Lite (64-bit, Debian 13 "Trixie"; pins.conf),
# builds and installs SmartSPOT in it from this source tree (customize.sh, which
# runs inside the image), and writes, NAME being as below,
#
#   image/out/NAME.img.xz
#   image/out/NAME.img.xz.sha256
#   image/out/NAME.manifest.txt       what went in, and the digests
#   image/out/NAME.packages.txt       every Debian package in it, with its version
#   image/out/NAME.inventory.json     every package with its source package, source version and archive (image/release)
#   image/out/NAME.sources/           the source of what the build compiled into the image itself (image/release)
#
#   NAME  smartspot-<version>-rpi-arm64                    target "legacy" (the default)
#         smartspot-TEST-<version>-<target>-<vocoder>      a target of targets.conf, any build but a release
#         smartspot-<release>-<target>-<vocoder>           a release (SMARTSPOT_RELEASE=1; image/release/README.md)
#   with -DEV or -PRIVATE-BENCH after it for those profiles; <vocoder> is "ambe" or "nocodec". A release
#   is always "ambe": version 1.1.0 is the five targets of targets.conf with the vocoder plugin, and no other.
#
# What is in the image is in customize.sh; what a headless owner does with it
# is in README.md.
#
# NO ROOT. TailChaser's build.sh, which this follows step by step, needs root
# for loop devices, mounts and the chroot. This one does the same work as an
# ordinary user: it runs itself once more inside a rootless container (podman),
# and there
#   - the root filesystem of the base image is copied out into a directory
#     (read through fuse2fs), changed there, and a new ext4 filesystem with
#     the same name, UUID and features is made from that directory
#     (mke2fs -d). Nothing is ever WRITTEN through fuse2fs: the one in Debian 13
#     (1.47.2) does not truncate a file that is opened to be overwritten, so a
#     shorter text written over a longer one kept the old end. The first
#     images built here had "smartspot\ni\n" as their host name that way;
#     image/verify found it;
#   - the firmware (FAT) partition is unpacked and packed again with mtools;
#   - the partition table is written into a plain file with sfdisk;
#   - arm64 programs run through qemu-user (binfmt_misc of the machine).
# Nothing is mounted on the machine itself, no loop device is used, and
# nothing of the machine's network is changed.
#
# Needs, on the Linux machine that builds:
#   - podman, usable without root (rootless), and /dev/fuse;
#   - on anything but an arm64 machine: qemu-user-static registered with
#     binfmt_misc with the F flag (the usual packages do that), so that the
#     arm64 programs inside the image can run;
#       Debian/Ubuntu:  apt install qemu-user-static binfmt-support
#       Arch:           pacman -S qemu-user-static qemu-user-static-binfmt
#       Fedora:         dnf install qemu-user-static
#   - about 12 GB of free disk space in image/work, and the network: the base
#     image, Debian packages, Tailscale's package, the sound card's driver.
#     What is fetched is pinned in pins.conf and checked, except the Debian
#     packages, which apt checks against the keys in the base image; their
#     versions are written to the .packages.txt.
# Under emulation a build takes roughly half an hour.
#
# Environment:
#   SMARTSPOT_TARGET=legacy         the board and the sound card (image/targets.conf): pi4-ti, pi5-ti, pi4-wm8960,
#                                   pi5-wm8960, zero2w-wm8960. "legacy": the WM8960 overlay for every board.
#   SMARTSPOT_VOCODER=none          mbelib-neo: the software vocoder plugin (AMBE+2, AMBE) in the image, built from
#                                   mbelib-neo and pffft-neo, which the build fetches by commit (pins.conf) and
#                                   checks file by file. Whether such an image may be handed out, and where, is
#                                   not decided here (image/release/gates.conf). A release always has it
#                                   (SMARTSPOT_RELEASE=1 refuses "none"); "none" is a test build without a speech
#                                   codec, made only when asked for, for development.
#   SMARTSPOT_RELEASE=0             1: the release named in image/release/VERSION. Only from a clean checkout whose
#                                   HEAD carries the tag v<that version>, for a target of targets.conf, the public
#                                   profile, and none of the settings below changed. Any other build is a test
#                                   build: TEST is in its name, and a version that looks like a release is refused.
#   SMARTSPOT_VERSION=...           the version of a test build (default: git describe)
#   SMARTSPOT_PROFILE=public        public: nobody can log in until the owner adds a key.
#                                   dev: the keys in SMARTSPOT_DEV_AUTHORIZED_KEYS may log in
#                                   as sysop from the first boot. NOT FOR HANDING OUT; the
#                                   file name of the image says DEV.
#   SMARTSPOT_DEV_AUTHORIZED_KEYS=file   public keys, one per line (dev only)
#
#   PRIVATE BENCH IMAGE (see image/PRIVATE-BENCH.md). As the public image — nobody can log
#   in, nothing transmits before the owner sets it up — and with the software vocoder
#   plugin built in, from codec source its builder supplies. For the owner's own bench;
#   NOT FOR HANDING OUT, and the file name says so. All four are needed:
#   SMARTSPOT_PROFILE=bench
#   SMARTSPOT_PRIVATE_BENCH=owner-only-not-for-distribution
#   SMARTSPOT_MBELIB_NEO_DIR=dir    mbelib-neo at the commit pinned in pins.conf
#   SMARTSPOT_PFFFT_DIR=dir         pffft-neo at the commit pinned in pins.conf
#   Neither is fetched; a tree with any other content is refused; there is no
#   fallback to an image without the plugin.
#   SMARTSPOT_HOSTNAME=name          one name for every card of the image. Without it (the default) every card makes
#                                   a name of its own at its first start: smartspot-xxxx (setup/smartspot_setup/unitname.py)
#   SMARTSPOT_TI_OUTPUT_MAX=steps    [audio] ti_output_max of the image, 0 to 145. The hotspot program reads it and no longer goes
#                                   by it (the transmit level of a TLV320AIC3204 board is ti_lo_gain). One from before that
#                                   does not start with a ti_output above it, and the Radio page's "Restore radio defaults"
#                                   writes 125 there: so for the TI targets it is 139 without this, and never below 125.
#                                   Without it the other targets have no such line. It sets no level
#   SMARTSPOT_GROW_MB=1024          room added to the root filesystem
#   SMARTSPOT_CLOUD_INIT=1          0 switches cloud-init off (see customize.sh)
#   SMARTSPOT_PICO=0                1 puts in the pico2wave speech package (libttspico-utils, Debian non-free):
#                                   announcements are spoken, in English (pico2wave -l en-US). Without it they go
#                                   out as CW. Every image of a release has it: with SMARTSPOT_RELEASE=1 it is 1
#                                   when not given, and 0 is refused
#   SMARTSPOT_VOICE=none            kristin: announcements spoken by Piper 2023.11.14-2 (the archive bootstrap.sh pins)
#                                   with the public-domain voice en_US-kristin-medium, [audio] tts_cmd set to it
#                                   (pins.conf). A TEST build only: a release refuses it, and it is refused beside SMARTSPOT_PICO=1.
#                                   No other voice can be put in an image (image/verify)
#   SMARTSPOT_VOICE_DIR=dir         with it: the voice's three files, each as pinned (en_US-kristin-medium.onnx,
#                                   en_US-kristin-medium.onnx.json, MODEL_CARD). The voice is never fetched
#   SMARTSPOT_BENCH_PRINT=0         1: local pi4-ti TEST only, with Pico. Prints two setup labels
#                                   and runs the parrot on every unconfigured boot (bench-print/README.md).
#   SMARTSPOT_KEEP_SOURCE=1         0 removes /opt/smartspot (this source tree) after the build
#   SMARTSPOT_BASE_IMAGE=file       a base image that is already here (.img or .img.xz, NOT checked)
#   SMARTSPOT_KEEP_IMG=0            1 keeps the uncompressed image in the work directory
#   SMARTSPOT_XZ_LEVEL=6
#   SMARTSPOT_WORK, SMARTSPOT_OUT   other directories for image/work and image/out
#   SMARTSPOT_BUILDER=name          the builder container image to use instead of building it

set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
SRC=$(dirname "$HERE")

# shellcheck source=pins.conf
. "$HERE/pins.conf"

PROFILE=${SMARTSPOT_PROFILE:-public}
TARGET=${SMARTSPOT_TARGET:-legacy}
VOCODER=${SMARTSPOT_VOCODER:-none}
RELEASE=${SMARTSPOT_RELEASE:-0}
BENCH_PRINT=${SMARTSPOT_BENCH_PRINT:-0}
DEV_KEYS=${SMARTSPOT_DEV_AUTHORIZED_KEYS:-}
BENCH_ACK=${SMARTSPOT_PRIVATE_BENCH:-}
BENCH_WORD=owner-only-not-for-distribution
NEO_DIR=${SMARTSPOT_MBELIB_NEO_DIR:-}
PFFFT_DIR=${SMARTSPOT_PFFFT_DIR:-}
HOSTNAME_NEW=${SMARTSPOT_HOSTNAME:-}
TI_OUTPUT_MAX=${SMARTSPOT_TI_OUTPUT_MAX:-}
GROW_MB=${SMARTSPOT_GROW_MB:-1024}
CLOUD_INIT=${SMARTSPOT_CLOUD_INIT:-1}
VOICE=${SMARTSPOT_VOICE:-none}
PICO=${SMARTSPOT_PICO:-}
# every image of a release speaks with pico2wave: a release that does not say has it (release_checks refuses 0)
if [ -z "$PICO" ]; then
    if [ "$RELEASE" = 1 ] && [ "$VOICE" = none ]; then PICO=1; else PICO=0; fi
fi
VOICE_DIR=${SMARTSPOT_VOICE_DIR:-}
KEEP_SOURCE=${SMARTSPOT_KEEP_SOURCE:-1}
BASE_IMAGE=${SMARTSPOT_BASE_IMAGE:-}
KEEP_IMG=${SMARTSPOT_KEEP_IMG:-0}
XZ_LEVEL=${SMARTSPOT_XZ_LEVEL:-6}
WORK=${SMARTSPOT_WORK:-$HERE/work}
OUT=${SMARTSPOT_OUT:-$HERE/out}
VERSION=${SMARTSPOT_VERSION:-}

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '    warning: %s\n' "$*" >&2; }
die()  { printf '\nbuild.sh: %s\n' "$*" >&2; exit 1; }

# The targets of targets.conf, and one field of this build's (1 target, 2 board, 3 codec, 4 card, 5 overlay, ...)
targets() { awk '!/^#/ && NF >= 8 { print $1 }' "$HERE/targets.conf"; }
target_field() { awk -v t="$TARGET" -v n="$1" '!/^#/ && NF >= 8 && $1 == t { print $n; f = 1 } END { exit !f }' "$HERE/targets.conf"; }
codec_of() { if [ "$TARGET" = legacy ]; then echo wm8960; else target_field 3; fi; }
# A version that a release could have: 1.0.0, v1.0.0, 1.0. Only SMARTSPOT_RELEASE=1 makes an image with one.
release_like() { [[ $1 =~ ^v?[0-9]+(\.[0-9]+){1,3}$ ]]; }
RELEASE_VERSION=$(sed -n '1{s/[[:space:]]//g;p}' "$HERE/release/VERSION" 2>/dev/null || true)
# Piper (SMARTSPOT_VOICE): the release its pinned URL names, and the list of what its archive unpacks to.
PIPER_RELEASE=$(basename "$(dirname "$PIN_PIPER_URL")")
PIPER_LIST=$HERE/voice/files-of-piper-$PIPER_RELEASE-aarch64.list
VOICE_FILES="en_US-kristin-medium.onnx:$PIN_KRISTIN_ONNX_SHA256 en_US-kristin-medium.onnx.json:$PIN_KRISTIN_JSON_SHA256 MODEL_CARD:$PIN_KRISTIN_CARD_SHA256"

check_settings() {
    case $PROFILE in public | dev | bench) ;; *) die "SMARTSPOT_PROFILE is 'public', 'dev' or 'bench', not '$PROFILE'" ;; esac
    case $VOCODER in none | mbelib-neo) ;; *) die "SMARTSPOT_VOCODER is 'none' or 'mbelib-neo', not '$VOCODER'" ;; esac
    case $RELEASE in 0 | 1) ;; *) die "SMARTSPOT_RELEASE is 0 or 1, not '$RELEASE'" ;; esac
    case $BENCH_PRINT in
    0) ;;
    1)
        [ "$RELEASE" = 0 ] || die "SMARTSPOT_RELEASE=1 refuses SMARTSPOT_BENCH_PRINT"
        [ "$TARGET" = pi4-ti ] && [ "$PICO" = 1 ] || die "SMARTSPOT_BENCH_PRINT needs SMARTSPOT_TARGET=pi4-ti and SMARTSPOT_PICO=1"
        ;;
    *) die "SMARTSPOT_BENCH_PRINT is 0 or 1" ;;
    esac
    [ "$TARGET" = legacy ] || target_field 1 >/dev/null ||
        die "SMARTSPOT_TARGET: '$TARGET' is neither 'legacy' nor a target of image/targets.conf ($(targets | tr '\n' ' ' | sed 's/ $//'))"
    [ "$PROFILE" != bench ] || [ "$VOCODER" = none ] ||
        die "the private bench image brings its own codec source (SMARTSPOT_MBELIB_NEO_DIR, SMARTSPOT_PFFFT_DIR); SMARTSPOT_VOCODER is not for it"
    [ "$TARGET" != legacy ] || [ "$VOCODER" = none ] ||
        die "SMARTSPOT_VOCODER=mbelib-neo is for the images of image/targets.conf (SMARTSPOT_TARGET), not the legacy image"
    [[ $RELEASE_VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "image/release/VERSION does not hold a version (x.y.z)"
    if [ "$(codec_of)" = ti ]; then
        # The TI targets: without it a hotspot program from before ti_lo_gain does not start with the 5th-generation board's ti_output (125).
        [ -n "$TI_OUTPUT_MAX" ] || TI_OUTPUT_MAX=139
        [[ $TI_OUTPUT_MAX =~ ^[0-9]{1,3}$ ]] && [ "$TI_OUTPUT_MAX" -ge 125 ] ||
            die "SMARTSPOT_TI_OUTPUT_MAX: $TARGET needs 125 at least (the 5th-generation board's own output level, -1.0 dB), not '$TI_OUTPUT_MAX'"
    fi
    if [ "$PROFILE" = bench ]; then
        [ "$BENCH_ACK" = "$BENCH_WORD" ] || die "SMARTSPOT_PROFILE=bench builds an image with a speech codec in it, for its owner's bench only.
    It is not for handing out. To say that this is understood: SMARTSPOT_PRIVATE_BENCH=$BENCH_WORD"
        [ -n "$NEO_DIR" ] && [ -n "$PFFFT_DIR" ] || die "SMARTSPOT_PROFILE=bench needs SMARTSPOT_MBELIB_NEO_DIR and SMARTSPOT_PFFFT_DIR
    (the two pinned source trees, image/pins.conf). Nothing is fetched, and there is no bench image without the plugin."
    else
        [ -z "$BENCH_ACK$NEO_DIR$PFFFT_DIR" ] || die "SMARTSPOT_PRIVATE_BENCH / SMARTSPOT_MBELIB_NEO_DIR / SMARTSPOT_PFFFT_DIR are set, but this is not
    the private bench image. An image with a speech codec in it has to be asked for: SMARTSPOT_VOCODER=mbelib-neo
    (fetched by commit) or SMARTSPOT_PROFILE=bench (source given by the builder)"
    fi
    if [ "$PROFILE" = dev ]; then
        [ -n "$DEV_KEYS" ] || die "SMARTSPOT_PROFILE=dev needs SMARTSPOT_DEV_AUTHORIZED_KEYS=<file with public keys>"
    else
        [ -z "$DEV_KEYS" ] || die "SMARTSPOT_DEV_AUTHORIZED_KEYS is set, but this is the image for everybody.
    An image that lets somebody in from the first boot has to be asked for: SMARTSPOT_PROFILE=dev"
    fi
    [ -z "$HOSTNAME_NEW" ] || [[ $HOSTNAME_NEW =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] ||
        die "SMARTSPOT_HOSTNAME: '$HOSTNAME_NEW' is not a host name"
    [ -z "$TI_OUTPUT_MAX" ] || { [[ $TI_OUTPUT_MAX =~ ^[0-9]{1,3}$ ]] && [ "$TI_OUTPUT_MAX" -le 145 ]; } ||
        die "SMARTSPOT_TI_OUTPUT_MAX: '$TI_OUTPUT_MAX' is not a step of the codec from 0 to 145"
    [[ $GROW_MB =~ ^[0-9]{1,5}$ ]] || die "SMARTSPOT_GROW_MB: '$GROW_MB' is not a number of megabytes"
    [[ $XZ_LEVEL =~ ^[0-9]$ ]] || die "SMARTSPOT_XZ_LEVEL: 0 to 9"
    local v
    for v in "$CLOUD_INIT" "$PICO" "$KEEP_SOURCE" "$KEEP_IMG"; do
        case $v in 0 | 1) ;; *) die "the switches (SMARTSPOT_PICO and the like) are 0 or 1, not '$v'" ;; esac
    done
    case $VOICE in none | kristin) ;; *) die "SMARTSPOT_VOICE is 'none' or 'kristin', not '$VOICE'" ;; esac
    if [ "$VOICE" = kristin ]; then
        [ -n "$VOICE_DIR" ] || die "SMARTSPOT_VOICE=kristin needs SMARTSPOT_VOICE_DIR: the directory with the voice's three files
    (en_US-kristin-medium.onnx, en_US-kristin-medium.onnx.json, MODEL_CARD), each as pinned in image/pins.conf. Nothing of it is fetched"
        [ "$PICO" = 0 ] || die "SMARTSPOT_VOICE=kristin is the image's voice: no pico2wave beside it (SMARTSPOT_PICO=1)"
    else
        [ -z "$VOICE_DIR" ] || die "SMARTSPOT_VOICE_DIR is set, but this image has no voice. A voice has to be asked for: SMARTSPOT_VOICE=kristin"
    fi
}

# A release: exactly the tagged commit, nothing changed, nothing chosen that the tagged source does not say.
release_checks() {
    local v tag
    [ "$TARGET" != legacy ] || die "SMARTSPOT_RELEASE=1: no release is made of the legacy image; name a target of image/targets.conf"
    [ "$PROFILE" = public ] || die "SMARTSPOT_RELEASE=1 is the public profile only, not '$PROFILE'"
    [ "$VOCODER" = mbelib-neo ] ||
        die "SMARTSPOT_RELEASE=1: every image of a release has the vocoder plugin (SMARTSPOT_VOCODER=mbelib-neo); there is no release image without it"
    [ -z "${SMARTSPOT_VERSION:-}" ] || [ "$SMARTSPOT_VERSION" = "$RELEASE_VERSION" ] ||
        die "SMARTSPOT_RELEASE=1 is version $RELEASE_VERSION (image/release/VERSION), not $SMARTSPOT_VERSION"
    [ "$VOICE" = none ] || die "SMARTSPOT_RELEASE=1 has no voice: Piper and en_US-kristin-medium (SMARTSPOT_VOICE) are for a TEST build only"
    for v in SMARTSPOT_HOSTNAME SMARTSPOT_BASE_IMAGE SMARTSPOT_BUILDER SMARTSPOT_DEV_AUTHORIZED_KEYS SMARTSPOT_PRIVATE_BENCH \
        SMARTSPOT_MBELIB_NEO_DIR SMARTSPOT_PFFFT_DIR SMARTSPOT_TI_OUTPUT_MAX SMARTSPOT_VOICE_DIR; do
        [ -z "${!v:-}" ] || die "SMARTSPOT_RELEASE=1 takes no $v: a release is what the tagged source makes by itself"
    done
    [ "$PICO" = 1 ] ||
        die "SMARTSPOT_RELEASE=1: every image of a release speaks with pico2wave (SMARTSPOT_PICO=1, en-US); a release without pico2wave is not made"
    [ "$CLOUD_INIT" = 1 ] && [ "$KEEP_SOURCE" = 1 ] && [ "$GROW_MB" = 1024 ] ||
        die "SMARTSPOT_RELEASE=1 takes the defaults of SMARTSPOT_CLOUD_INIT, SMARTSPOT_KEEP_SOURCE and SMARTSPOT_GROW_MB"
    git -C "$SRC" rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "SMARTSPOT_RELEASE=1: $SRC is not a git checkout"
    [ -z "$(GIT_OPTIONAL_LOCKS=0 git -C "$SRC" status --porcelain --untracked-files=all 2>/dev/null)" ] ||
        die "SMARTSPOT_RELEASE=1: the checkout is not clean (git status shows changes or files git does not know)"
    tag=$(git -C "$SRC" describe --exact-match --tags HEAD 2>/dev/null || true)
    [ "$tag" = "v$RELEASE_VERSION" ] || die "SMARTSPOT_RELEASE=1: HEAD is not the commit of the tag v$RELEASE_VERSION (it is ${tag:-not tagged})"
}

# ======================================================================================================
# On the machine: start the container, and do the rest in there.
# ======================================================================================================

# The name of the image (see the top of this file), from VERSION, TARGET, PROFILE, VOCODER and RELEASE.
image_name() {
    local voc=nocodec name
    if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then voc=ambe; fi
    if [ "$TARGET" = legacy ]; then
        name=smartspot-$VERSION-rpi-arm64
    elif [ "$RELEASE" = 1 ]; then
        name=smartspot-$VERSION-$TARGET-$voc
    else
        name=smartspot-TEST-$VERSION-$TARGET-$voc
    fi
    case $PROFILE in dev) name=$name-DEV ;; bench) name=$name-PRIVATE-BENCH ;; esac
    printf '%s\n' "$name"
}

# The version of this build: the release's, or one that cannot be taken for a release.
resolve_version() {
    if [ "$RELEASE" = 1 ]; then
        release_checks
        VERSION=$RELEASE_VERSION
    elif [ "$BENCH_PRINT" = 1 ]; then
        VERSION=$(git -C "$SRC" rev-parse --short HEAD)-bench-brother-pcm
    else
        if [ -n "$VERSION" ] && release_like "$VERSION"; then
            die "SMARTSPOT_VERSION=$VERSION looks like a release. A release is made with SMARTSPOT_RELEASE=1 only
    (image/release/README.md); a test build has a version that cannot be taken for one (e.g. $VERSION-test1)"
        fi
        if [ -z "$VERSION" ]; then
            VERSION=$(GIT_OPTIONAL_LOCKS=0 git -C "$SRC" describe --tags --always --dirty 2>/dev/null || true)    # reads only: the checkout's index is not written
            [ -n "$VERSION" ] || VERSION=dev
            ! release_like "$VERSION" || VERSION=$VERSION-local      # a test build of a tagged commit is not that release
        fi
    fi
    [[ $VERSION =~ ^[A-Za-z0-9._-]{1,40}$ ]] || die "the version '$VERSION' cannot be part of a file name"
}

host_main() {
    local fetch_only=0 plan=0 builder_only=0 arch base builder tag f
    case ${1:-} in
    "") ;;
    --fetch-only) fetch_only=1 ;;
    --plan) plan=1 ;;
    --builder) builder_only=1 ;;
    *) sed -n '5,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
    esac
    if [ "$builder_only" != 1 ]; then
        check_settings
        resolve_version
    fi
    if [ "$plan" = 1 ]; then
        printf 'build=%s\nversion=%s\nname=%s\ntarget=%s\nprofile=%s\nvocoder=%s\n' "$([ "$RELEASE" = 1 ] && echo release || echo test)" \
            "$VERSION" "$(image_name)" "$TARGET" "$PROFILE" "$([ "$PROFILE" = bench ] && echo bench-given || echo "$VOCODER")"
        [ "$TARGET" = legacy ] || printf 'board=%s\ncodec=%s\ncard=%s\noverlay=%s\n' "$(target_field 2)" "$(target_field 3)" "$(target_field 4)" "$(target_field 5)"
        printf 'ti_output_max=%s\nvoice=%s\npico=%s\n' "${TI_OUTPUT_MAX:-default}" "$VOICE" "$PICO"
        return 0
    fi

    local print_token
    if [ "$BENCH_PRINT" = 1 ] && [ "$builder_only" = 0 ] && [ "$fetch_only" = 0 ]; then
        print_token=$(dirname "$(git -C "$SRC" rev-parse --path-format=absolute --git-common-dir)")/.rf-guru-print-token
        [ -f "$print_token" ] && grep -q '[^[:space:]]' "$print_token" ||
            die "bench printing needs a nonempty .rf-guru-print-token in the main checkout"
    fi

    step "The machine"
    command -v podman >/dev/null || die "podman is not installed (the build runs in a rootless container)"
    [ -c /dev/fuse ] || die "there is no /dev/fuse (the root filesystem of the image is mounted with fuse2fs)"
    arch=$(uname -m)
    case $arch in
    aarch64 | arm64) base=$PIN_BUILDER_BASE_ARM64 ;;
    x86_64)
        base=$PIN_BUILDER_BASE_AMD64
        f=/proc/sys/fs/binfmt_misc/qemu-aarch64
        if ! { [ -r "$f" ] && grep -qx enabled "$f" && grep -q '^flags:.*F' "$f"; }; then
            die "arm64 programs cannot run here: qemu-user-static is not registered with binfmt_misc (flag F).
      Debian/Ubuntu:  apt install qemu-user-static binfmt-support
      Arch:           pacman -S qemu-user-static qemu-user-static-binfmt
      Fedora:         dnf install qemu-user-static"
        fi
        ;;
    *) die "this builds on x86_64 or arm64 machines, not on $arch" ;;
    esac
    if [ "$builder_only" = 1 ]; then
        info "$arch, $(podman --version); the builder container only"
    else
        info "$arch, $(podman --version), SmartSPOT $VERSION ($([ "$RELEASE" = 1 ] && echo release || echo test build)), profile $PROFILE, target $TARGET, vocoder $VOCODER, voice $VOICE"
    fi

    step "The builder container"
    builder=${SMARTSPOT_BUILDER:-}
    if [ -z "$builder" ]; then
        tag=$( { printf '%s\n' "$base"; cat "$HERE/builder/Containerfile"; } | sha256sum | cut -c1-12)
        builder=localhost/smartspot-image-builder:$tag
        if podman image exists "$builder"; then
            info "$builder (already built)"
        else
            podman build --quiet --target builder --build-arg BASE="$base" -t "$builder" \
                -f "$HERE/builder/Containerfile" "$HERE/builder" >/dev/null ||
                die "the builder container could not be built"
            info "$builder (from $base)"
        fi
    else
        info "$builder (given)"
    fi
    if [ "$builder_only" = 1 ]; then
        return 0
    fi

    mkdir -p "$WORK" "$OUT"
    local -a mounts=(-v "$SRC:/src:ro" -v "$WORK:/work" -v "$OUT:/out")
    if [ -n "${print_token:-}" ]; then
        mounts+=(-v "$print_token:/input/.rf-guru-print-token:ro")
    fi
    if [ -n "$BASE_IMAGE" ]; then
        [ -f "$BASE_IMAGE" ] || die "SMARTSPOT_BASE_IMAGE: $BASE_IMAGE is not a file"
        mounts+=(-v "$(realpath "$BASE_IMAGE"):/input/$(basename "$BASE_IMAGE"):ro")
        BASE_IMAGE=/input/$(basename "$BASE_IMAGE")
    fi
    if [ -n "$DEV_KEYS" ]; then
        [ -f "$DEV_KEYS" ] || die "SMARTSPOT_DEV_AUTHORIZED_KEYS: $DEV_KEYS is not a file"
        ! grep -q 'PRIVATE KEY' "$DEV_KEYS" || die "SMARTSPOT_DEV_AUTHORIZED_KEYS holds a PRIVATE key. Give the .pub file."
        mounts+=(-v "$(realpath "$DEV_KEYS"):/input/dev_authorized_keys:ro")
        DEV_KEYS=/input/dev_authorized_keys
    fi
    if [ "$PROFILE" = bench ]; then
        [ -d "$NEO_DIR" ] || die "SMARTSPOT_MBELIB_NEO_DIR: $NEO_DIR is not a directory"
        [ -d "$PFFFT_DIR" ] || die "SMARTSPOT_PFFFT_DIR: $PFFFT_DIR is not a directory"
        mounts+=(-v "$(realpath "$NEO_DIR"):/input/vocoder/mbelib-neo:ro" -v "$(realpath "$PFFFT_DIR"):/input/vocoder/pffft-neo:ro")
        NEO_DIR=/input/vocoder/mbelib-neo
        PFFFT_DIR=/input/vocoder/pffft-neo
    fi
    if [ "$VOICE" != none ]; then
        [ -d "$VOICE_DIR" ] || die "SMARTSPOT_VOICE_DIR: $VOICE_DIR is not a directory"
        mounts+=(-v "$(realpath "$VOICE_DIR"):/input/voice:ro")
        VOICE_DIR=/input/voice
    fi

    # The container: its own root (which is this user outside), /dev/fuse and the right to mount
    # inside itself. Its network is podman's ordinary one, used for downloads only.
    exec podman run --rm --device /dev/fuse --cap-add SYS_ADMIN --security-opt label=disable \
        "${mounts[@]}" \
        -e SMARTSPOT_IN_CONTAINER=1 -e SMARTSPOT_FETCH_ONLY="$fetch_only" -e SMARTSPOT_VERSION="$VERSION" \
        -e SMARTSPOT_TARGET="$TARGET" -e SMARTSPOT_VOCODER="$VOCODER" -e SMARTSPOT_RELEASE \
        -e SMARTSPOT_BENCH_PRINT="$BENCH_PRINT" \
        -e SMARTSPOT_PROFILE="$PROFILE" -e SMARTSPOT_DEV_AUTHORIZED_KEYS="$DEV_KEYS" \
        -e SMARTSPOT_PRIVATE_BENCH="$BENCH_ACK" -e SMARTSPOT_MBELIB_NEO_DIR="$NEO_DIR" -e SMARTSPOT_PFFFT_DIR="$PFFFT_DIR" \
        -e SMARTSPOT_HOSTNAME="$HOSTNAME_NEW" -e SMARTSPOT_TI_OUTPUT_MAX="$TI_OUTPUT_MAX" -e SMARTSPOT_GROW_MB="$GROW_MB" -e SMARTSPOT_CLOUD_INIT="$CLOUD_INIT" \
        -e SMARTSPOT_PICO="$PICO" -e SMARTSPOT_VOICE="$VOICE" -e SMARTSPOT_VOICE_DIR="$VOICE_DIR" -e SMARTSPOT_KEEP_SOURCE="$KEEP_SOURCE" \
        -e SMARTSPOT_BASE_IMAGE="$BASE_IMAGE" -e SMARTSPOT_KEEP_IMG="$KEEP_IMG" -e SMARTSPOT_XZ_LEVEL="$XZ_LEVEL" \
        -e SMARTSPOT_WORK=/work -e SMARTSPOT_OUT=/out -e SMARTSPOT_BUILDER_BASE="$base" \
        "$builder" /src/image/build.sh --in-container
}

# ======================================================================================================
# In the container.
# ======================================================================================================

B=$WORK/build          # everything of one build; made anew every time
CACHE=$WORK/cache      # what was fetched, checked; kept between builds
PIPER_ARCHIVE=$CACHE/piper-$PIPER_RELEASE-aarch64.tar.gz     # SMARTSPOT_VOICE: Piper's archive, as fetched and checked
MNT=$B/mnt
FW=$B/fw               # the files of the firmware partition
NAME=""
IMG=""
BASE=""
S1=0 Z1=0 S2=0 Z2=0    # start and size of the two partitions, in sectors
DISKID=""
MADE_POLICY=0
MOUNTED=0
FUSE_UP=0
FS_UUID="" FS_LABEL="" FS_FEATURES="" FS_INODE="" HARDLINKS=0

# --- getting out again -----------------------------------------------------------------------------

unmount_image() {
    local m
    if [ "$FUSE_UP" = 1 ]; then umount "$B/basemnt" 2>/dev/null || umount -l "$B/basemnt" 2>/dev/null || true; wait_fuse; FUSE_UP=0; fi
    [ "$MOUNTED" = 1 ] || return 0
    for m in "$MNT/mnt/inputs" "$MNT/boot/firmware" "$MNT/etc/resolv.conf" "$MNT/tmp" "$MNT/run" "$MNT/proc"; do
        if mountpoint -q "$m" 2>/dev/null; then umount "$m" 2>/dev/null || umount -l "$m" 2>/dev/null || true; fi
    done
    for m in "$MNT/dev" "$MNT/sys"; do
        if mountpoint -q "$m" 2>/dev/null; then umount -R "$m" 2>/dev/null || umount -R -l "$m" 2>/dev/null || true; fi
    done
    MOUNTED=0
}

on_exit() {
    local status=$?
    trap - EXIT
    unmount_image
    if [ $status -ne 0 ]; then
        printf '\nbuild.sh: no image was made (exit status %s). The build directory is kept: %s\n' "$status" "$B" >&2
    fi
    exit $status
}

on_error() { printf '\nbuild.sh: stopped at line %s: %s\n' "$1" "$2" >&2; }

# --- 1. what is fetched -----------------------------------------------------------------------------

# fetch URL SHA256 FILE: FILE is there afterwards and has that digest, or the build stops.
fetch() {
    local url=$1 want=$2 file=$3 have
    if [ -f "$file" ] && [ "$(sha256sum "$file" | cut -d' ' -f1)" = "$want" ]; then
        info "$(basename "$file"): here already, digest as pinned"
        return 0
    fi
    info "fetching $url"
    curl -fL --proto '=https' --retry 3 --retry-delay 5 -sS -o "$file.part" "$url" || die "could not fetch $url"
    have=$(sha256sum "$file.part" | cut -d' ' -f1)
    if [ "$have" != "$want" ]; then
        rm -f "$file.part"
        die "$url does not have the pinned SHA-256
      wanted $want
      got    $have
    If the pin in image/pins.conf is to follow, look at what changed first."
    fi
    mv "$file.part" "$file"
    info "$(basename "$file"): digest as pinned"
}

fetch_inputs() {
    step "Inputs (image/pins.conf)"
    mkdir -p "$CACHE"
    if [ -n "$BASE_IMAGE" ]; then
        BASE=$BASE_IMAGE
        warn "base image $BASE: given by hand, not checked against the pin"
    else
        BASE=$CACHE/$(basename "$PIN_BASE_URL")
        fetch "$PIN_BASE_URL" "$PIN_BASE_SHA256" "$BASE"
    fi

    # The WM8960 Audio HAT driver, at one commit (its source tree, and its overlay's source, for every image).
    git_at "$PIN_WM8960_REPO" "$PIN_WM8960_COMMIT" wm8960
    info "WM8960 driver: $PIN_WM8960_REPO at ${PIN_WM8960_COMMIT:0:12}"

    fetch "$PIN_TAILSCALE_KEY_URL" "$PIN_TAILSCALE_KEY_SHA256" "$CACHE/tailscale-archive-keyring.gpg"

    if [ "$PROFILE" = bench ]; then check_codec_source "given by the builder, not fetched"; fi
    if [ "$VOCODER" = mbelib-neo ]; then
        # The software vocoder: both trees fetched from their public repositories by commit, then checked file by file.
        git_at "$PIN_MBELIB_NEO_REPO" "$PIN_MBELIB_NEO_COMMIT" mbelib-neo
        NEO_DIR=$GIT_AT
        git_at "$PIN_PFFFT_NEO_REPO" "$PIN_PFFFT_NEO_COMMIT" pffft-neo
        PFFFT_DIR=$GIT_AT
        check_codec_source "fetched by commit"
        codec_archive "$PIN_MBELIB_NEO_REPO" "$PIN_MBELIB_NEO_COMMIT" "$PIN_MBELIB_NEO_ARCHIVE_SHA256" mbelib-neo "$NEO_DIR"
        codec_archive "$PIN_PFFFT_NEO_REPO" "$PIN_PFFFT_NEO_COMMIT" "$PIN_PFFFT_NEO_ARCHIVE_SHA256" pffft-neo "$PFFFT_DIR"
        local tagged
        tagged=$(git ls-remote "$PIN_MBELIB_NEO_REPO" "refs/tags/$PIN_MBELIB_NEO_TAG^{}" 2>/dev/null | cut -f1 || true)
        if [ "$tagged" = "$PIN_MBELIB_NEO_COMMIT" ]; then
            CODEC_TAG_SAYS="the tag $PIN_MBELIB_NEO_TAG of $PIN_MBELIB_NEO_REPO is this commit (git ls-remote, at the build)"
        else
            CODEC_TAG_SAYS="the tag $PIN_MBELIB_NEO_TAG could not be read or is ${tagged:-unknown}: the commit is what was built"
            warn "$CODEC_TAG_SAYS"
        fi
    fi
    if [ "$VOICE" = kristin ]; then
        # Piper as bootstrap.sh pins it: the prebuilt aarch64 archive of its release, by digest. What it unpacks to is
        # compared with image/voice/ in the image (customize.sh). The voice is never fetched: its builder gives it.
        local f want
        [ -f "$PIPER_LIST" ] || die "this source tree has no list of what Piper $PIPER_RELEASE unpacks to ($PIPER_LIST)"
        fetch "$PIN_PIPER_URL" "$PIN_PIPER_SHA256" "$PIPER_ARCHIVE"
        for f in $VOICE_FILES; do
            want=${f#*:} f=${f%%:*}
            [ -f "$VOICE_DIR/$f" ] || die "SMARTSPOT_VOICE_DIR has no $f"
            [ "$(sha256sum "$VOICE_DIR/$f" | cut -d' ' -f1)" = "$want" ] || die "SMARTSPOT_VOICE_DIR: $f is not the one pinned in image/pins.conf"
        done
        info "voice en_US-kristin-medium: model, configuration and card as pinned (given by the builder, not fetched)"
    fi
}

# git_at REPO COMMIT NAME: that commit's tree in $CACHE/NAME-COMMIT (GIT_AT), fetched once by its commit,
# checked every time: HEAD is the commit, and nothing in the tree was changed since.
GIT_AT=""
git_at() {
    local repo=$1 commit=$2 dir=$CACHE/$3-$2
    if [ ! -f "$dir/.complete" ]; then
        rm -rf "$dir" && mkdir -p "$dir"
        git -C "$dir" init -q
        git -C "$dir" remote add origin "$repo"
        git -C "$dir" fetch -q --depth 1 origin "$commit" || die "could not fetch $repo at $commit"
        git -C "$dir" -c advice.detachedHead=false checkout -q FETCH_HEAD
        : >"$dir/.complete"
    fi
    [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || die "$dir is not at the pinned commit"
    [ -z "$(git -C "$dir" status --porcelain --untracked-files=no)" ] || die "$dir was changed after it was fetched"
    GIT_AT=$dir
}

# GitHub's archive of a codec commit, by its pinned digest: the source that goes beside the image. It has to hold
# exactly the files of the tree the plugin is built from (git's own files aside), or the build stops.
codec_archive() {
    local repo=$1 commit=$2 sum=$3 name=$4 tree=$5 file x
    file=$CACHE/$name-$commit.tar.gz
    [[ $repo == https://github.com/* ]] || die "$name: the archive of a commit is taken from GitHub only, not from $repo"
    [[ $sum =~ ^[0-9a-f]{64}$ ]] || die "$name: no archive digest in image/pins.conf"
    fetch "https://codeload.github.com/${repo#https://github.com/}/tar.gz/$commit" "$sum" "$file"
    x=$(mktemp -d)
    tar -C "$x" --strip-components=1 -xzf "$file" || { rm -rf "$x"; die "$name: $file cannot be unpacked"; }
    if ! cmp -s <(tree_list "$x") <(tree_list "$tree"); then
        rm -rf "$x"
        die "$name: GitHub's archive of $commit does not hold exactly the files of the tree the plugin is built from"
    fi
    rm -rf "$x"
    info "$name: GitHub's archive of ${commit:0:12}, sha256 as pinned, holds exactly the files built from"
}

# Every file and link of a tree but git's own: its digest (or where it points) and its path.
tree_list() {
    (cd "$1" && find . -path ./.git -prune -o \( -type f -o -type l \) ! -name .complete -print0 | LC_ALL=C sort -z |
        while IFS= read -r -d '' f; do
            if [ -L "$f" ]; then printf 'link %s -> %s\n' "$f" "$(readlink "$f")"; else printf '%s %s\n' "$(sha256sum <"$f" | cut -c1-64)" "$f"; fi
        done)
}

# The two codec trees, fetched (SMARTSPOT_VOCODER=mbelib-neo) or given (the private bench image). They are
# taken only when every file the plugin is built from has the digest of the pinned revision (the lists are
# part of this source tree, next to the adapter).
CODEC_TAG_SAYS=""
check_codec_source() {
    local lists=$SRC/contrib/vocoder-plugins/mbelib-neo
    local neo_list=$lists/mbelib-neo-${PIN_MBELIB_NEO_COMMIT:0:8}.sha256 pffft_list=$lists/pffft-neo-${PIN_PFFFT_NEO_COMMIT:0:8}.sha256
    [ -f "$neo_list" ] && [ -f "$pffft_list" ] ||
        die "this source tree has no digest lists for mbelib-neo ${PIN_MBELIB_NEO_COMMIT:0:8} / pffft-neo ${PIN_PFFFT_NEO_COMMIT:0:8}"
    grep -q "NEO_PIN *:= *$PIN_MBELIB_NEO_COMMIT\$" "$lists/Makefile" && grep -q "PFFFT_PIN *:= *$PIN_PFFFT_NEO_COMMIT\$" "$lists/Makefile" ||
        die "the adapter's Makefile and image/pins.conf do not name the same revisions of the codec"
    (cd "$NEO_DIR" && sha256sum --check --quiet --strict "$neo_list") >/dev/null 2>&1 ||
        die "SMARTSPOT_MBELIB_NEO_DIR does not hold mbelib-neo $PIN_MBELIB_NEO_TAG ($PIN_MBELIB_NEO_COMMIT): a file is missing or another"
    (cd "$PFFFT_DIR" && sha256sum --check --quiet --strict "$pffft_list") >/dev/null 2>&1 ||
        die "SMARTSPOT_PFFFT_DIR does not hold pffft-neo $PIN_PFFFT_NEO_COMMIT: a file is missing or another"
    [ -f "$NEO_DIR/LICENSE" ] && [ -f "$NEO_DIR/LICENSES/GPL-2.0-or-later.txt" ] && [ -f "$NEO_DIR/LICENSES/ISC.txt" ] && [ -f "$PFFFT_DIR/LICENSE" ] &&
        [ -f "$PFFFT_DIR/third_party/pffft/LICENSE.txt" ] && [ -f "$PFFFT_DIR/third_party/pffft/LicenseRef-PFFFT.txt" ] ||
        die "the codec source trees came without their licence files"
    info "codec source ($1): mbelib-neo $PIN_MBELIB_NEO_TAG ${PIN_MBELIB_NEO_COMMIT:0:12} ($(wc -l <"$neo_list") files as pinned), pffft-neo ${PIN_PFFFT_NEO_COMMIT:0:12} ($(wc -l <"$pffft_list") files as pinned)"
}

# --- 2. unpack, grow, mount ---------------------------------------------------------------------------

geometry() {    # geometry FILE N: "start size" of partition N, in sectors
    sfdisk -d "$1" | grep ': start=' | sed -n "${2}p" |
        sed -E 's/.*start= *([0-9]+), *size= *([0-9]+).*/\1 \2/'
}

prepare_image() {
    step "Image"
    rm -rf "$B"
    mkdir -p "$B" "$MNT" "$FW"
    if [ "$BENCH_PRINT" = 1 ]; then chmod 700 "$B"; fi
    IMG=$B/$NAME.img
    case $BASE in
    *.xz) xz -dc "$BASE" >"$B/base.img" ;;
    *.img) cp --reflink=auto "$BASE" "$B/base.img" ;;
    *) die "$BASE: neither .img nor .img.xz" ;;
    esac
    [ "$(sfdisk -d "$B/base.img" | grep -c ': start=')" -eq 2 ] ||
        die "the base image does not have exactly two partitions; this script needs a look"
    DISKID=$(sfdisk -d "$B/base.img" | sed -n 's/^label-id: *0x//p')
    [ -z "$BASE_IMAGE" ] && [ "0x$DISKID" != "$PIN_BASE_DISK_ID" ] &&
        die "the base image has disk identifier 0x$DISKID, the pin says $PIN_BASE_DISK_ID"
    read -r S1 Z1 <<<"$(geometry "$B/base.img" 1)"
    read -r S2 Z2 <<<"$(geometry "$B/base.img" 2)"
    [ "$S1" -gt 0 ] && [ "$Z1" -gt 0 ] && [ "$S2" -ge $((S1 + Z1)) ] && [ "$Z2" -gt 0 ] ||
        die "the partition table of the base image is not what this script expects"

    # Three plain files: what is in front of the first partition, the firmware partition, the root
    # filesystem. They are put together again at the end (assemble).
    dd if="$B/base.img" of="$B/head.bin" bs=512 count="$S1" status=none
    dd if="$B/base.img" of="$B/p1.fat" bs=1M iflag=skip_bytes,count_bytes skip=$((S1 * 512)) count=$((Z1 * 512)) status=none
    dd if="$B/base.img" of="$B/base-root.ext4" bs=1M iflag=skip_bytes,count_bytes skip=$((S2 * 512)) count=$((Z2 * 512)) status=none
    rm -f "$B/base.img"
    e2fsck -fn "$B/base-root.ext4" >/dev/null 2>&1 || die "e2fsck finds faults in the root filesystem of the base image"

    # What the new filesystem has to be like.
    FS_UUID=$(dumpe2fs -h "$B/base-root.ext4" 2>/dev/null | sed -n 's/^Filesystem UUID: *//p')
    FS_LABEL=$(dumpe2fs -h "$B/base-root.ext4" 2>/dev/null | sed -n 's/^Filesystem volume name: *//p')
    FS_FEATURES=$(dumpe2fs -h "$B/base-root.ext4" 2>/dev/null | sed -n 's/^Filesystem features: *//p' | tr ' ' '\n' | sort | tr '\n' ' ')
    FS_INODE=$(dumpe2fs -h "$B/base-root.ext4" 2>/dev/null | sed -n 's/^Inode size: *//p')
    [ -n "$FS_UUID" ] && [ -n "$FS_FEATURES" ] && [ "$(dumpe2fs -h "$B/base-root.ext4" 2>/dev/null | sed -n 's/^Block size: *//p')" = 4096 ] ||
        die "the root filesystem of the base image is not an ext4 this script knows"

    # Its files, into a directory. Read through fuse2fs (reading is all it is used for).
    mkdir -p "$B/basemnt"
    fuse2fs -o ro,allow_other "$B/base-root.ext4" "$B/basemnt" >/dev/null || die "fuse2fs could not open the root filesystem of the base image"
    FUSE_UP=1
    # Device nodes cannot be made by somebody who is not root outside: they are written down
    # here and put into the new filesystem at the end (debugfs). Raspberry Pi OS has eight, in /dev.
    find "$B/basemnt" \( -type b -o -type c \) -printf '%P\t%y\t%m\t%U\t%G\t' -exec stat -c '%t %T' {} \; >"$B/devnodes.txt"
    [ "$(find "$B/basemnt" -type s | wc -l)" = 0 ] || die "the base image holds sockets; this script needs a look"
    local before
    before=$(find "$B/basemnt" ! -type b ! -type c | wc -l)
    tar -C "$B/basemnt" -S --xattrs --xattrs-include='*' --acls --numeric-owner --exclude-from=<(cut -f1 "$B/devnodes.txt" | sed 's|^|./|') -cf - . 2>"$B/tar-out.log" |
        tar -C "$MNT" -xpf - -S --xattrs --xattrs-include='*' --acls --numeric-owner 2>"$B/tar-in.log" ||
        { cat "$B/tar-out.log" "$B/tar-in.log" >&2; die "the root filesystem of the base image could not be copied out"; }
    ! grep -qv -e 'Warning: Cannot fgetxattr' -e '^$' "$B/tar-out.log" || { cat "$B/tar-out.log" >&2; die "reading the base image gave errors"; }
    [ "$(find "$MNT" | wc -l)" = "$before" ] || die "not every file of the base image was copied out ($(find "$MNT" | wc -l) of $before)"
    (cd "$B/basemnt" && find . -xdev -type f -links +1 -printf '%P\n' | LC_ALL=C sort) >"$B/hardlinks.names"
    umount "$B/basemnt"
    wait_fuse
    FUSE_UP=0

    # Hard links. fuse2fs gives every NAME an inode number of its own, so tar could not see which
    # names are one file and wrote each as a file by itself (628 in Raspberry Pi OS: perl, unzip,
    # ...). The real numbers are asked of the filesystem itself (debugfs), and the names that
    # share one are made one file again.
    ! grep -q '["\\]' "$B/hardlinks.names" || die "a hard-linked file of the base image has a quote in its name"
    sed 's|.*|stat "/&"|' "$B/hardlinks.names" >"$B/hardlinks.debugfs"
    debugfs -f "$B/hardlinks.debugfs" "$B/base-root.ext4" 2>/dev/null >"$B/hardlinks.out"
    python3 -I - "$B/hardlinks.names" "$B/hardlinks.out" "$MNT" <<'PYEOF' || die "the hard links of the base image could not be made again"
import filecmp, os, re, sys
names = open(sys.argv[1], encoding="utf-8", errors="surrogateescape").read().splitlines()
text = open(sys.argv[2], encoding="utf-8", errors="replace").read()
found = re.findall(r"(?m)^Inode: (\d+)\s+Type: (\w+)[^\n]*\n(?:(?!Inode: )[^\n]*\n)*?[^\n]*Links: (\d+)", text)
if len(found) != len(names) or any(kind != "regular" for _, kind, _ in found):
    sys.exit("debugfs told of %d files, asked for %d" % (len(found), len(names)))
groups = {}
for name, (ino, _, links) in zip(names, found):
    groups.setdefault(ino, [int(links)]).append(name)
for ino, (links, *group) in sorted(groups.items()):
    if len(group) != links:
        sys.exit("inode %s has %d names, %d were found" % (ino, links, len(group)))
    first = os.path.join(sys.argv[3], group[0])
    a = os.lstat(first)
    for other in group[1:]:
        path = os.path.join(sys.argv[3], other)
        b = os.lstat(path)
        if (a.st_mode, a.st_uid, a.st_gid, a.st_size) != (b.st_mode, b.st_uid, b.st_gid, b.st_size) or not filecmp.cmp(first, path, False):
            sys.exit("%s and %s are one file in the base image and not the same here" % (group[0], other))
        os.remove(path)
        os.link(first, path)
PYEOF
    HARDLINKS=$(wc -l <"$B/hardlinks.names")
    [ "$(find "$MNT" -xdev -type f -links +1 | wc -l)" = "$HARDLINKS" ] || die "the hard links of the base image were not all made again"
    rm -f "$B/base-root.ext4"
    Z2=$((Z2 + GROW_MB * 2048))
    info "base $(basename "$BASE"), disk identifier 0x$DISKID; $before files copied out, $(wc -l <"$B/devnodes.txt") device nodes noted, $HARDLINKS hard-linked names made one file again"
    info "new root filesystem: $((Z2 / 2048)) MB ($GROW_MB MB more than the base's), UUID $FS_UUID"
}

wait_fuse() {
    local n=0
    while pgrep -x fuse2fs >/dev/null 2>&1 && [ $n -lt 300 ]; do sleep 0.2; n=$((n + 1)); done
}

mount_image() {
    step "Mount (no root)"
    MOUNTED=1
    [ -d "$MNT/etc" ] && [ -x "$MNT/usr/bin/env" ] || die "the root filesystem was not copied out"

    # The firmware partition: its files, as files. customize.sh works on them where it expects them.
    mcopy -s -p -m -Q -i "$B/p1.fat" '::*' "$FW/" || die "could not read the firmware partition"
    [ -f "$FW/config.txt" ] && [ -f "$FW/cmdline.txt" ] || die "the firmware partition has no config.txt / cmdline.txt"
    mount --bind "$FW" "$MNT/boot/firmware"

    mount -t proc proc "$MNT/proc"
    mount --rbind -o ro /sys "$MNT/sys" 2>/dev/null || mount --rbind /sys "$MNT/sys"
    mount --rbind /dev "$MNT/dev"
    mount -t tmpfs -o mode=0755 tmpfs "$MNT/run"
    mount -t tmpfs -o mode=1777 tmpfs "$MNT/tmp"

    # Name resolution inside: the container's, laid over the image's file without changing it.
    if [ -f "$MNT/etc/resolv.conf" ] && [ ! -L "$MNT/etc/resolv.conf" ]; then
        cp -L /etc/resolv.conf "$B/resolv.conf"
        mount --bind "$B/resolv.conf" "$MNT/etc/resolv.conf"
    else
        warn "/etc/resolv.conf of the image is not a plain file; name resolution inside may fail"
    fi

    # The first boot gives the card an identifier of its own and rewrites cmdline.txt and fstab to
    # match. That only works while they agree now.
    grep -q "root=PARTUUID=$DISKID-02" "$FW/cmdline.txt" ||
        die "cmdline.txt of the base image does not say root=PARTUUID=$DISKID-02; this script needs a look"
}

# --- 3. running things inside ------------------------------------------------------------------------

in_image() {
    chroot "$MNT" /usr/bin/env -i \
        HOME=/root TERM=dumb LC_ALL=C DEBIAN_FRONTEND=noninteractive \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        "$@"
}

prepare_chroot() {
    step "Chroot"
    in_image /bin/true 2>/dev/null ||
        die "an arm64 program does not start inside the image. On an x86_64 machine that needs
    qemu-user-static (the static build) registered with binfmt_misc, flag F."
    [ "$(in_image dpkg --print-architecture)" = arm64 ] || die "the image is not arm64"
    # shellcheck disable=SC1091
    [ "$(. "$MNT/etc/os-release" && echo "$VERSION_CODENAME")" = "$PIN_BASE_CODENAME" ] ||
        die "the image is not Debian $PIN_BASE_CODENAME"
    # No service of the image is started while packages are installed.
    if [ ! -e "$MNT/usr/sbin/policy-rc.d" ]; then
        printf '#!/bin/sh\nexit 101\n' >"$MNT/usr/sbin/policy-rc.d"
        chmod 755 "$MNT/usr/sbin/policy-rc.d"
        MADE_POLICY=1
    fi
    info "arm64, $PIN_BASE_CODENAME, $(uname -m) machine"
}

# --- 4. SmartSPOT -------------------------------------------------------------------------------------

copy_source() {
    local f
    step "Source"
    rm -rf "$MNT/opt/smartspot"
    mkdir -p "$MNT/opt/smartspot"
    tar -C "$SRC" \
        --exclude=./image/bench-print \
        --exclude=.rf-guru-print-token --exclude=./BENCH-HANDOFF.md --exclude=./.git --exclude=./.claude --exclude=./.worktrees --exclude=./smartspotd --exclude=./ah-test \
        --exclude='*.o' --exclude='./src/*.d' --exclude='./tests/*.d' --exclude=./config/smartspotd.conf --exclude=./user.csv \
        --exclude=./image/work --exclude=./image/out --exclude='*.pyc' --exclude=__pycache__ \
        --exclude=./build --exclude='*.so' --exclude=./tests/ysf/ysf_golden_test \
        --exclude=./contrib/vocoder-plugins/mbelib --exclude=./tests/vocoder/test_mbelib.c \
        -cf - . | tar -C "$MNT/opt/smartspot" --no-same-owner -xf -
    chmod -R a+rX,go-w "$MNT/opt/smartspot"
    printf '%s\n' "$VERSION" >"$MNT/opt/smartspot/VERSION"
    info "this source tree -> /opt/smartspot (version $VERSION)"

    # What customize.sh needs and what does not belong in the image: on a tmpfs.
    mkdir -p "$MNT/tmp/inputs"
    if [ "$BENCH_PRINT" = 1 ]; then
        cp -r "$HERE/bench-print" "$MNT/tmp/inputs/"
    fi
    tar -C "$CACHE/wm8960-$PIN_WM8960_COMMIT" --exclude=./.git --exclude=./.complete -cf - . |
        tar -C "$MNT/tmp/inputs" --no-same-owner --one-top-level=wm8960 -xf -
    cp "$CACHE/tailscale-archive-keyring.gpg" "$MNT/tmp/inputs/"
    if [ "$PROFILE" = dev ]; then
        cp "$DEV_KEYS" "$MNT/tmp/inputs/dev_authorized_keys"
    fi
    # The codec source: on the same tmpfs, for the build inside. It is gone with it; the image
    # gets the plugin built from it, and the licence texts that came with it.
    if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then
        mkdir -p "$MNT/tmp/inputs/vocoder/mbelib-neo" "$MNT/tmp/inputs/vocoder/pffft-neo"
        tar -C "$NEO_DIR" --exclude=./.git --exclude=./.complete -cf - . | tar -C "$MNT/tmp/inputs/vocoder/mbelib-neo" --no-same-owner -xf -
        tar -C "$PFFFT_DIR" --exclude=./.git --exclude=./.complete -cf - . | tar -C "$MNT/tmp/inputs/vocoder/pffft-neo" --no-same-owner -xf -
        info "codec source -> a tmpfs inside (not part of the image)"
    fi
    # Piper's archive and the voice: on the same tmpfs; customize.sh puts them in /opt/piper.
    if [ "$VOICE" = kristin ]; then
        mkdir -p "$MNT/tmp/inputs/voice"
        cp "$PIPER_ARCHIVE" "$MNT/tmp/inputs/voice/piper.tar.gz"
        for f in $VOICE_FILES; do cp "$VOICE_DIR/${f%%:*}" "$MNT/tmp/inputs/voice/"; done
        info "Piper $PIPER_RELEASE and the voice en_US-kristin-medium -> a tmpfs inside"
    fi
    build_sources
}

# The source of what this build compiles into the image itself, as it was used: this source tree (what
# /opt/smartspot gets), in an image with the WM8960 driver that driver at its commit, and, in an image with
# the vocoder plugin, the two codec trees. Beside the image (NAME.sources/), for image/release/bundle; never
# inside the image. A TI image builds no WM8960 driver, so its source is not there.
build_sources() {
    local s=$B/sources
    local -a omit=(--exclude=./image/bench-print)
    if [ "$BENCH_PRINT" = 1 ]; then omit=(); fi
    rm -rf "$s" && mkdir -p "$s"
    tar -C "$SRC" --sort=name --owner=0 --group=0 --numeric-owner \
        "${omit[@]}" \
        --exclude=.rf-guru-print-token --exclude=./BENCH-HANDOFF.md --exclude=./.git --exclude=./.claude --exclude=./.worktrees --exclude=./smartspotd --exclude=./ah-test \
        --exclude='*.o' --exclude='./src/*.d' --exclude='./tests/*.d' --exclude=./config/smartspotd.conf --exclude=./user.csv \
        --exclude=./image/work --exclude=./image/out --exclude='*.pyc' --exclude=__pycache__ \
        --exclude=./build --exclude='*.so' --exclude=./tests/ysf/ysf_golden_test \
        --exclude=./contrib/vocoder-plugins/mbelib --exclude=./tests/vocoder/test_mbelib.c \
        --transform "s|^\.|smartspot-$VERSION|" -cf "$s/smartspot-$VERSION-source.tar" .
    if [ "$(codec_of)" = wm8960 ]; then
        git -C "$CACHE/wm8960-$PIN_WM8960_COMMIT" archive --format=tar --prefix="WM8960-Audio-HAT-$PIN_WM8960_COMMIT/" \
            -o "$s/WM8960-Audio-HAT-$PIN_WM8960_COMMIT.tar" HEAD
    fi
    if [ "$VOCODER" = mbelib-neo ]; then
        # GitHub's archives of the two commits, as fetched and checked (codec_archive): the same files as the trees
        cp "$CACHE/mbelib-neo-$PIN_MBELIB_NEO_COMMIT.tar.gz" "$CACHE/pffft-neo-$PIN_PFFFT_NEO_COMMIT.tar.gz" "$s/"
    elif [ "$PROFILE" = bench ]; then
        tar -C "$NEO_DIR" --sort=name --exclude=./.git --transform "s|^\.|mbelib-neo-$PIN_MBELIB_NEO_COMMIT|" -cf "$s/mbelib-neo-$PIN_MBELIB_NEO_COMMIT.tar" .
        tar -C "$PFFFT_DIR" --sort=name --exclude=./.git --transform "s|^\.|pffft-neo-$PIN_PFFFT_NEO_COMMIT|" -cf "$s/pffft-neo-$PIN_PFFFT_NEO_COMMIT.tar" .
    fi
    info "the source of what is compiled here -> $(basename "$s")/ ($(du -sm "$s" | cut -f1) MB, beside the image, not in it)"
}

run_customize() {
    step "customize.sh (inside the image)"
    in_image SMARTSPOT_IMAGE=1 SMARTSPOT_VERSION="$VERSION" SMARTSPOT_PROFILE="$PROFILE" \
        SMARTSPOT_BENCH_PRINT="$BENCH_PRINT" \
        SMARTSPOT_TARGET="$TARGET" SMARTSPOT_VOCODER="$VOCODER" \
        SMARTSPOT_HOSTNAME="$HOSTNAME_NEW" SMARTSPOT_TI_OUTPUT_MAX="$TI_OUTPUT_MAX" SMARTSPOT_CLOUD_INIT="$CLOUD_INIT" SMARTSPOT_PICO="$PICO" \
        SMARTSPOT_KEEP_SOURCE="$KEEP_SOURCE" SMARTSPOT_VOICE="$VOICE" SMARTSPOT_PIPER_RELEASE="$PIPER_RELEASE" SMARTSPOT_PIPER_SHA256="$PIN_PIPER_SHA256" \
        SMARTSPOT_KRISTIN_ONNX_SHA256="$PIN_KRISTIN_ONNX_SHA256" SMARTSPOT_KRISTIN_JSON_SHA256="$PIN_KRISTIN_JSON_SHA256" \
        SMARTSPOT_KRISTIN_CARD_SHA256="$PIN_KRISTIN_CARD_SHA256" \
        SMARTSPOT_TAILSCALE_REPO="$PIN_TAILSCALE_REPO" SMARTSPOT_TAILSCALE_VERSION="$PIN_TAILSCALE_VERSION" SMARTSPOT_WM8960_COMMIT="$PIN_WM8960_COMMIT" \
        SMARTSPOT_MBELIB_NEO_COMMIT="$PIN_MBELIB_NEO_COMMIT" SMARTSPOT_BLUEZ_VERSION="$PIN_BLUEZ_VERSION" SMARTSPOT_PLYMOUTH_VERSION="$PIN_PLYMOUTH_VERSION" \
        SMARTSPOT_WM8960_DTBO_SHA256="$PIN_WM8960_DTBO_SHA256" SMARTSPOT_TI_DTBO_SHA256="$PIN_TI_AIC3204_DTBO_SHA256" \
        bash /opt/smartspot/image/customize.sh ||
        die "customize.sh failed inside the image (the lines above say where)"
}

# --- 5. tidy, close, put together, compress -------------------------------------------------------------

tidy() {
    step "Tidy"
    # Every installed package with its source package, source version and the archive it came from: read now,
    # while apt's lists of this build are still there (image/release/compliance.py). The bundle made later
    # (image/release/bundle) checks it against the image's own dpkg status.
    python3 -I "$SRC/image/release/compliance.py" inventory --root "$MNT" --out "$B/inventory.json" ||
        die "the inventory of the image's packages could not be made"
    info "inventory: $(python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(len(d["packages"]), "packages,", len({(p["source"], p["source_version"]) for p in d["packages"]}), "source packages")' "$B/inventory.json")"
    record_recipe
    in_image apt-get clean
    find "$MNT/var/lib/apt/lists" -mindepth 1 -delete 2>/dev/null || true
    rm -f "$MNT"/etc/ssh/ssh_host_*                # every unit makes its own
    rm -rf "$MNT"/root/.cache "$MNT"/root/.bash_history "$MNT"/root/.wget-hsts "$MNT"/var/tmp/*
    rm -f "$MNT"/var/cache/debconf/*-old "$MNT"/var/lib/dpkg/*-old
    find "$MNT/var/log" -type f -exec truncate -s 0 {} + 2>/dev/null || true
    if [ "$MADE_POLICY" = 1 ]; then rm -f "$MNT/usr/sbin/policy-rc.d"; fi

    [ "$(cat "$MNT/etc/machine-id")" = uninitialized ] || die "/etc/machine-id is not 'uninitialized' (customize.sh)"
    grep -q ' resize' "$FW/cmdline.txt" ||
        warn "cmdline.txt has lost 'resize': the first boot will not grow the root filesystem"
    info "cmdline.txt: $(head -n 1 "$FW/cmdline.txt")"
    info "root filesystem: $(du -sxm "$MNT" 2>/dev/null | cut -f1) MB of files"

    in_image dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' | sort >"$B/packages.txt"
    # The list goes into the image too: the notice there points to it (source of every package).
    install -m 644 "$B/packages.txt" "$MNT/usr/share/doc/smartspot/packages.txt"
    {
        printf 'kernels: %s\n' "$(cd "$MNT/lib/modules" && echo *)"
        printf 'tailscale: %s\n' "$(in_image dpkg-query -W -f='${Version}' tailscale 2>/dev/null || echo none)"
        printf 'network-manager: %s\n' "$(in_image dpkg-query -W -f='${Version}' network-manager)"
        printf 'python3: %s\n' "$(in_image python3 --version 2>&1)"
        printf 'smartspotd: %s\n' "$(sha256sum "$MNT/usr/local/sbin/smartspotd" | cut -d' ' -f1)"
        if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then
            printf 'vocoder plugin: %s  /usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so\n' \
                "$(sha256sum "$MNT/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so" | cut -d' ' -f1)"
        else
            printf 'vocoder plugin: none\n'
        fi
        if [ "$VOICE" = kristin ]; then
            printf 'voice: %s  /opt/piper/voice.onnx (en_US-kristin-medium)\n' "$(sha256sum "$MNT/opt/piper/voice.onnx" | cut -d' ' -f1)"
            printf 'piper: %s  /opt/piper/piper (Piper %s)\n' "$(sha256sum "$MNT/opt/piper/piper" | cut -d' ' -f1)" "$PIPER_RELEASE"
        elif [ "$PICO" = 1 ]; then
            printf 'pico2wave: %s  /usr/bin/pico2wave (libttspico-utils %s)\n' "$(sha256sum "$MNT/usr/bin/pico2wave" | cut -d' ' -f1)" \
                "$(in_image dpkg-query -W -f='${Version}' libttspico-utils)"
        fi
        printf 'initramfs: %s  /boot/firmware/initramfs8 (Pi 4 and Zero 2 W)\n' "$(sha256sum "$FW/initramfs8" | cut -d' ' -f1)"
        printf 'initramfs: %s  /boot/firmware/initramfs_2712 (Pi 5)\n' "$(sha256sum "$FW/initramfs_2712" | cut -d' ' -f1)"
        printf 'sound overlay: %s  /boot/firmware/overlays/%s.dtbo\n' "$(sha256sum "$FW/overlays/$(overlay_of).dtbo" | cut -d' ' -f1)" "$(overlay_of)"
        printf 'wm8960 modules: %s\n' "$(find "$MNT/lib/modules" -name 'snd-soc-wm8960*' -path '*updates*' | sed "s|^$MNT||" | sort | tr '\n' ' ')"
        if [ "$(codec_of)" = ti ]; then
            printf 'ti modules: %s\n' "$(find "$MNT/lib/modules" \( -name 'snd-soc-tlv320aic32x4*' -o -name 'snd-soc-audiosense-pi*' \) | sed "s|^$MNT||" | sort | tr '\n' ' ')"
        fi
    } >"$B/inside.txt"
}

overlay_of() { if [ "$TARGET" = legacy ]; then echo wm8960-soundcard; else target_field 5; fi; }

# How what was compiled in the build was made, for NAME.sources/ (the corresponding source and its recipe).
record_recipe() {
    local s=$B/sources
    if [ -d "$MNT/usr/src/wm8960-soundcard-1.0" ]; then
        # the DKMS source as the modules were built from it: the commit above with bootstrap.sh's adjustment
        tar -C "$MNT/usr/src" --sort=name --owner=0 --group=0 --numeric-owner -cf "$s/wm8960-soundcard-1.0-as-built.tar" wm8960-soundcard-1.0
    fi
    {
        printf 'How the parts of %s compiled in its build were made (image/build.sh, image/customize.sh)\n\n' "$NAME"
        printf 'All of it inside the image (Debian %s, arm64), with its own tools:\n' "$PIN_BASE_CODENAME"
        printf '  compiler:         %s\n' "$(in_image gcc --version 2>/dev/null | head -n 1)"
        printf '  dtc:              device-tree-compiler %s\n' "$(in_image dpkg-query -W -f='${Version}' device-tree-compiler 2>/dev/null)"
        printf '  kernel headers:   %s\n' "$(in_image dpkg-query -W -f='${Package}=${Version} ' 'linux-headers-*' 2>/dev/null)"
        printf '\nsmartspotd, ah-test:  smartspot-%s-source.tar, make VERSION=%s %s\n' "$VERSION" "$VERSION" \
            "$([ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ] && echo 'MBELIB_NEO_DIR=<mbelib-neo tree> PFFFT_DIR=<pffft-neo tree>' || echo 'VOCODER_BACKEND=none')"
        if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then
            if [ "$VOCODER" = mbelib-neo ]; then
                printf 'vocoder plugin:       contrib/vocoder-plugins/mbelib-neo of that tree, with the trees of mbelib-neo-%s.tar.gz\n' "$PIN_MBELIB_NEO_COMMIT"
                printf '                      and pffft-neo-%s.tar.gz (GitHub'"'"'s archives of those commits, sha256 %s\n' "$PIN_PFFFT_NEO_COMMIT" "$PIN_MBELIB_NEO_ARCHIVE_SHA256"
                printf '                      and %s; each holds exactly the files built from), TETRA not built\n' "$PIN_PFFFT_NEO_ARCHIVE_SHA256"
            else
                printf 'vocoder plugin:       contrib/vocoder-plugins/mbelib-neo of that tree, with mbelib-neo-%s.tar and pffft-neo-%s.tar\n' \
                    "$PIN_MBELIB_NEO_COMMIT" "$PIN_PFFFT_NEO_COMMIT"
            fi
        fi
        if [ -d "$MNT/usr/src/wm8960-soundcard-1.0" ]; then
            printf 'WM8960 modules:       dkms build of wm8960-soundcard-1.0-as-built.tar (WM8960-Audio-HAT-%s.tar,\n' "$PIN_WM8960_COMMIT"
            printf '                      adjusted by wm8960_asoc_compat_patch of bootstrap.sh in the source tree) for: %s\n' "$(cd "$MNT/lib/modules" && echo *)"
            printf 'wm8960-soundcard.dtbo: dtc -@ -b 0 -Wno-unit_address_vs_reg -I dts -O dtb, of wm8960-soundcard.dts of that commit\n'
        fi
        if [ "$(codec_of)" = ti ]; then
            printf 'smartspot-ti-aic3204.dtbo: dtc -@ -I dts -O dtb, of image/overlays/smartspot-ti-aic3204.dts of the source tree\n'
        fi
        if [ "$VOICE" = kristin ]; then
            printf '\nNot compiled here (SMARTSPOT_VOICE=kristin, a TEST image): /opt/piper is the prebuilt archive %s\n' "$PIN_PIPER_URL"
            printf '(sha256 %s) as it unpacks, with the voice en_US-kristin-medium beside it as given (image/pins.conf).\n' "$PIN_PIPER_SHA256"
            printf 'Neither its source nor licence texts came with that archive, and none are here.\n'
            printf 'Everything else'
        else
            printf '\nEverything else'
        fi
        printf ' in the image is a Debian, Raspberry Pi or Tailscale package as the archives built it\n'
        printf '(NAME.inventory.json: package, version, source package and version, archive).\n'
    } >"$s/RECIPE.txt"
}

close_image() {
    step "Close"
    unmount_image
    local m path kind mode uid gid maj min got n=0
    for m in proc sys dev run tmp boot/firmware; do
        ! mountpoint -q "$MNT/$m" || die "/$m of the image is still mounted"
    done
    [ -z "$(find "$MNT" -xdev \( -type b -o -type c -o -type s \) -print -quit)" ] || die "a device node or socket got into the image's files"
    for m in proc sys tmp boot/firmware; do      # /dev and /run have the base image's own entries
        [ -z "$(ls -A "$MNT/$m")" ] || die "/$m of the image is not empty: $(ls -A "$MNT/$m" | head -3 | tr '\n' ' ')"
    done
    # A new filesystem from the directory, like the base image's own: same name, UUID, features.
    rm -f "$B/root.ext4"
    truncate -s $((Z2 * 512)) "$B/root.ext4"
    mke2fs -q -F -t ext4 -L "$FS_LABEL" -U "$FS_UUID" -I "$FS_INODE" -m 5 -O '^64bit,^huge_file,metadata_csum_seed' \
        -E root_owner=0:0 -d "$MNT" "$B/root.ext4" >"$B/mke2fs.log" 2>&1 ||
        { cat "$B/mke2fs.log" >&2; die "mke2fs could not make the root filesystem"; }
    got=$(dumpe2fs -h "$B/root.ext4" 2>/dev/null | sed -n 's/^Filesystem features: *//p' | tr ' ' '\n' | sort | tr '\n' ' ')
    [ "$got" = "$FS_FEATURES" ] || die "the new root filesystem has other features than the base image's:
      base: $FS_FEATURES
      new:  $got"
    : >"$B/devnodes.debugfs"
    while IFS=$'\t' read -r path kind mode uid gid maj; do
        min=${maj#* } maj=${maj% *}
        case $kind in c) mode=$((020000 | 0$mode)) ;; b) mode=$((060000 | 0$mode)) ;; *) die "devnodes.txt: $kind" ;; esac
        # debugfs makes a node in the directory it is in: a path would become its name
        printf 'cd /%s\nmknod %s %s %s %s\nsif %s mode 0%o\nsif %s uid %s\nsif %s gid %s\n' "$(dirname "$path")" \
            "$(basename "$path")" "$kind" "$((16#$maj))" "$((16#$min))" "$(basename "$path")" "$mode" \
            "$(basename "$path")" "$uid" "$(basename "$path")" "$gid" >>"$B/devnodes.debugfs"
        n=$((n + 1))
    done <"$B/devnodes.txt"
    debugfs -w -f "$B/devnodes.debugfs" "$B/root.ext4" >"$B/debugfs.log" 2>&1 || { cat "$B/debugfs.log" >&2; die "debugfs could not put the device nodes back"; }
    ! grep -Ei 'not found|error|invalid|no such|usage' "$B/debugfs.log" || die "debugfs could not put the device nodes back"
    e2fsck -fn "$B/root.ext4" >"$B/e2fsck.log" 2>&1 || { cat "$B/e2fsck.log" >&2; die "the new root filesystem is not clean"; }
    info "root filesystem: made anew from the files (mke2fs -d), $n device nodes put back, checked, clean"
    info "$(dumpe2fs -h "$B/root.ext4" 2>/dev/null | awk -F: '/^(Inode count|Free inodes|Block count|Free blocks)/ { gsub(/ +/, "", $2); printf "%s %s  ", $1, $2 }')"
}

# The firmware partition is made anew, with the geometry, the label and the serial number of the
# one in the base image, and filled with the files as they are now.
pack_firmware() {
    step "Firmware partition"
    local bps spc rsv hidden volid label
    read -r bps spc rsv hidden volid label <<<"$(python3 -I - "$B/p1.fat" <<'EOF'
import struct, sys
with open(sys.argv[1], "rb") as f:
    b = f.read(512)
bps, spc, rsv = struct.unpack_from("<HBH", b, 11)
hidden, = struct.unpack_from("<I", b, 28)
if b[82:87] != b"FAT32" or b[510:512] != b"\x55\xaa":
    sys.exit("not a FAT32 boot sector")
volid, = struct.unpack_from("<I", b, 67)
label = b[71:82].decode("ascii", "replace").strip() or "bootfs"
print(bps, spc, rsv, hidden, "%08x" % volid, label)
EOF
    )" || die "the firmware partition of the base image is not FAT32"
    rm -f "$B/p1.new"
    truncate -s $((Z1 * 512)) "$B/p1.new"
    mkfs.vfat -F 32 -S "$bps" -s "$spc" -R "$rsv" -h "$hidden" -n "$label" -i "$volid" "$B/p1.new" >/dev/null ||
        die "mkfs.vfat failed"
    (cd "$FW" && find . -mindepth 1 -maxdepth 1 -print0 | xargs -0 sh -c 'mcopy -s -p -m -Q -i "$0" -- "$@" ::' "$B/p1.new") ||
        die "could not write the firmware partition (is it full?)"
    fsck.fat -n "$B/p1.new" >/dev/null 2>&1 || die "the new firmware partition does not pass fsck.fat"
    mkdir "$B/fw.check"
    mcopy -s -p -m -Q -i "$B/p1.new" '::*' "$B/fw.check/"
    diff -r "$FW" "$B/fw.check" >/dev/null || die "the firmware partition does not hold what was written to it"
    rm -rf "$B/fw.check"
    info "FAT32 '$label', serial $volid, $(find "$FW" -type f | wc -l) files, $(du -sm "$FW" | cut -f1) MB"
}

assemble() {
    step "Put together"
    truncate -s $(((S2 + Z2) * 512)) "$IMG"
    dd if="$B/head.bin" of="$IMG" conv=notrunc status=none
    dd if="$B/p1.new" of="$IMG" bs=1M oflag=seek_bytes seek=$((S1 * 512)) conv=notrunc,sparse status=none
    dd if="$B/root.ext4" of="$IMG" bs=1M oflag=seek_bytes seek=$((S2 * 512)) conv=notrunc,sparse status=none
    echo ', +' | sfdisk --quiet --no-reread --no-tell-kernel -N 2 "$IMG" >/dev/null 2>&1 || die "sfdisk could not grow partition 2"
    local s z
    [ "$(sfdisk -d "$IMG" | sed -n 's/^label-id: *0x//p')" = "$DISKID" ] || die "the disk identifier changed"
    read -r s z <<<"$(geometry "$IMG" 1)"
    [ "$s" = "$S1" ] && [ "$z" = "$Z1" ] || die "partition 1 moved"
    read -r s z <<<"$(geometry "$IMG" 2)"
    [ "$s" = "$S2" ] && [ "$z" = "$Z2" ] || die "partition 2 is not where the root filesystem is ($s+$z, wanted $S2+$Z2)"
    rm -f "$B/p1.fat" "$B/p1.new" "$B/root.ext4" "$B/head.bin"
    info "$(basename "$IMG"): $(($(stat -c %s "$IMG") / 1024 / 1024)) MB, disk identifier 0x$DISKID"
}

compress() {
    step "Compress"
    local out=$OUT/$NAME.img.xz img_sum xz_sum
    img_sum=$(sha256sum "$IMG" | cut -d' ' -f1)
    xz -T0 "-$XZ_LEVEL" -c "$IMG" >"$out.part"
    mv -f "$out.part" "$out"
    (cd "$OUT" && sha256sum "$NAME.img.xz" >"$NAME.img.xz.sha256")
    xz_sum=$(cut -d' ' -f1 "$OUT/$NAME.img.xz.sha256")
    cp "$B/packages.txt" "$OUT/$NAME.packages.txt"
    {
        printf 'SmartSPOT SD card image\n\n'
        printf 'name:            %s\n' "$NAME"
        if [ "$RELEASE" = 1 ]; then
            printf 'build:           release %s (image/release/VERSION; the commit of the tag v%s)\n' "$VERSION" "$VERSION"
        else
            printf 'build:           TEST build, not a release\n'
        fi
        if [ "$TARGET" = legacy ]; then
            printf 'target:          legacy (the WM8960 overlay for every board, no board check)\n'
        else
            printf 'target:          %s (board %s, codec %s, sound card %s, overlay %s under [%s], made for: %s)\n' "$TARGET" \
                "$(target_field 2)" "$(target_field 3)" "$(target_field 4)" "$(target_field 5)" "$(target_field 2)" "$(target_field 8)"
        fi
        printf 'profile:         %s\n' "$PROFILE"
        [ "$PROFILE" != dev ] || printf '                 NOT FOR HANDING OUT: somebody can log in from the first boot\n'
        [ "$PROFILE" != bench ] || printf '                 PRIVATE BENCH IMAGE, NOT FOR HANDING OUT: it holds a speech codec (AMBE+2, AMBE),\n                 built for its owner only. Nothing here says that it may be distributed.\n'
        printf 'built (UTC):     %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        printf 'source version:  %s\n' "$VERSION"
        printf 'image/ scripts:  %s  (sha256 over the files of image/, sorted)\n' "$(image_tree_digest)"
        printf '\n%s  %s.img.xz\n%s  %s.img  (what is in it; %s bytes)\n' "$xz_sum" "$NAME" "$img_sum" "$NAME" "$(stat -c %s "$IMG")"
        printf '\nbase image:      %s\n                 sha256 %s\n' "${BASE_IMAGE:-$PIN_BASE_URL}" \
            "$([ -n "$BASE_IMAGE" ] && echo '(given by hand, not checked)' || echo "$PIN_BASE_SHA256")"
        printf 'builder:         %s\n' "${SMARTSPOT_BUILDER_BASE:-?}"
        printf 'WM8960 driver:   %s at %s\n' "$PIN_WM8960_REPO" "$PIN_WM8960_COMMIT"
        printf 'Tailscale:       %s %s, archive key sha256 %s (the key as a file; no Recommends, no key package)\n' \
            "$PIN_TAILSCALE_REPO" "$PIN_TAILSCALE_VERSION" "$PIN_TAILSCALE_KEY_SHA256"
        printf 'BlueZ:           %s (every package of the source bluez, from the Raspberry Pi archive)\n' "$PIN_BLUEZ_VERSION"
        printf 'Plymouth:        %s (every package of the source plymouth, from the Debian archive; the logo while the unit starts)\n' "$PIN_PLYMOUTH_VERSION"
        printf 'Raspberry Pi Connect: not in the image (rpi-connect-lite purged: Raspberry Pi publishes no source for it)\n'
        if [ "$VOICE" = kristin ]; then
            printf 'speech:          Piper %s with the voice en_US-kristin-medium (public domain, its model card), no pico2wave;\n' "$PIPER_RELEASE"
            printf '                 [audio] tts_cmd speaks with it. Piper: %s, sha256 %s,\n' "$PIN_PIPER_URL" "$PIN_PIPER_SHA256"
            printf '                 prebuilt, without source or licence texts. The voice: given by the builder, sha256 %s.\n' "$PIN_KRISTIN_ONNX_SHA256"
            printf '                 A TEST image for its owner: not for handing out\n'
        elif [ "$PICO" = 1 ]; then
            printf 'speech:          pico2wave (libttspico-utils, Debian non-free) with its en-US data; [audio] tts_cmd empty, so\n'
            printf '                 that smartspotd speaks with its own command, pico2wave -l en-US. No Piper, no voice model.\n'
            if [ "$RELEASE" = 1 ]; then
                printf '                 As every image of a release (SMARTSPOT_PICO=1)\n'
            else
                printf '                 A TEST image (SMARTSPOT_PICO=1), speaking as an image of a release does\n'
            fi
        else
            printf 'speech:          pico2wave no, Piper never (no voice model)\n'
            printf '                 A TEST image: announcements in Morse (CW). A release speaks with pico2wave\n'
        fi
        if [ "$PROFILE" = bench ] || [ "$VOCODER" = mbelib-neo ]; then
            printf 'vocoder:         software plugin (AMBE+2, AMBE), built in the image from source %s:\n' \
                "$([ "$PROFILE" = bench ] && echo 'given by the builder (not fetched)' || echo 'fetched from its repositories by commit')"
            printf '                 %s %s at %s%s\n' "$PIN_MBELIB_NEO_REPO" "$PIN_MBELIB_NEO_TAG" "$PIN_MBELIB_NEO_COMMIT" \
                "$([ "$VOCODER" = mbelib-neo ] && echo " (archive sha256 $PIN_MBELIB_NEO_ARCHIVE_SHA256)")"
            [ -z "$CODEC_TAG_SAYS" ] || printf '                 (%s)\n' "$CODEC_TAG_SAYS"
            printf '                 %s at %s (archive sha256 %s)\n' "$PIN_PFFFT_NEO_REPO" "$PIN_PFFFT_NEO_COMMIT" "$PIN_PFFFT_NEO_ARCHIVE_SHA256"
            printf '                 every file built from as in contrib/vocoder-plugins/mbelib-neo/*.sha256; TETRA not built;\n'
            printf '                 no codec source in the image; no DV stick needed. Whether the image may be handed out,\n'
            printf '                 and where, is not decided by this build (image/release/gates.conf)\n'
        else
            printf 'vocoder:         none (no speech codec; the digital modes need a plugin or a DV stick)\n'
        fi
        printf 'settings:        hostname=%s ti-output-max=%s grow=%sMB cloud-init=%s keep-source=%s xz=-%s\n' \
            "${HOSTNAME_NEW:-per-unit}" "${TI_OUTPUT_MAX:-default}" "$GROW_MB" "$CLOUD_INIT" "$KEEP_SOURCE" "$XZ_LEVEL"
        printf 'beside it:       %s.inventory.json, %s.sources/ (image/release/bundle makes the rest of what goes with it)\n' "$NAME" "$NAME"
        printf '\ninside:\n'
        sed 's/^/  /' "$B/inside.txt"
        printf '  packages: %s (see %s.packages.txt)\n' "$(wc -l <"$B/packages.txt")" "$NAME"
        printf '\nThe Debian packages are whatever the archives held on the day of the build; their\nversions are in the packages file. Everything else is pinned in image/pins.conf.\n'
    } >"$OUT/$NAME.manifest.txt"
    cp "$B/inventory.json" "$OUT/$NAME.inventory.json"
    rm -rf "$OUT/$NAME.sources"
    cp -r "$B/sources" "$OUT/$NAME.sources"
    (cd "$OUT/$NAME.sources" && find . -type f ! -name SHA256SUMS -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum >SHA256SUMS)
    if [ "$KEEP_IMG" != 1 ]; then rm -f "$IMG"; fi
    printf '\n%s  (%s MB)\n%s\n' "$out" "$(($(stat -c %s "$out") / 1024 / 1024))" "$(cat "$out.sha256")"
}

image_tree_digest() {
    (cd "$SRC" && find image -type f ! -path 'image/work/*' ! -path 'image/out/*' ! -name '*.pyc' -print0 |
        LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
}

container_main() {
    [ "$(id -u)" -eq 0 ] || die "--in-container is for the container that build.sh starts"
    check_settings
    [ -n "$VERSION" ] || VERSION=dev
    if [ "$RELEASE" = 1 ]; then
        [ "$VERSION" = "$RELEASE_VERSION" ] && [ "$TARGET" != legacy ] && [ "$PROFILE" = public ] && [ "$VOICE" = none ] && [ "$PICO" = 1 ] ||
            die "not a release build"
    else
        ! release_like "$VERSION" || die "a test build with the version of a release ($VERSION)"
    fi
    NAME=$(image_name)
    trap on_exit EXIT
    trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR
    fetch_inputs
    if [ "${SMARTSPOT_FETCH_ONLY:-0}" = 1 ]; then
        printf '\nThe inputs are in %s, checked. Nothing was built.\n' "$CACHE"
        return 0
    fi
    prepare_image
    mount_image
    prepare_chroot
    copy_source
    run_customize
    tidy
    if [ "$BENCH_PRINT" = 1 ]; then
        # Keep the secret out of the source trees and the build chroot.
        umask 077
        install -o root -g root -m 600 /input/.rf-guru-print-token "$MNT/usr/local/lib/smartspot-bench/"
        [ -s "$MNT/usr/local/lib/smartspot-bench/.rf-guru-print-token" ] || die "empty print token"
    fi
    close_image
    if [ "$BENCH_PRINT" = 1 ]; then rm -f "$MNT/usr/local/lib/smartspot-bench/.rf-guru-print-token"; fi
    pack_firmware
    assemble
    compress
}

if [ "${1:-}" = --in-container ]; then
    [ "${SMARTSPOT_IN_CONTAINER:-0}" = 1 ] || die "--in-container is for the container that build.sh starts"
    container_main
else
    host_main "$@"
fi
