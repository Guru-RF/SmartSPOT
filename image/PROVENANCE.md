# Where the image comes from

For whoever looks after licences and notices. Three things are kept apart
here: what was taken from TailChaser, what else ends up in an image, and what
is still to be decided. Nothing here is legal advice; the open points are
marked **for the license lane**.

## 1. TailChaser

The image build and the SSH-key and Tailscale onboarding follow
[TailChaser](https://github.com/Guru-RF/TailChaser), commit
`d18734d91e49c8f0c642d0dac0f4bd4ff30e1eea` (public; GPL-3.0-or-later; its
authors are in its `AUTHORS`).

Its licence text and its list of authors are in `LICENSES/GPL-3.0.txt` and
`LICENSES/TailChaser-AUTHORS`, unchanged, and are installed in every image
under `/usr/share/doc/smartspot/LICENSES/`, next to `IMAGE-NOTICE.md` (the
notice for an image, after the licence audit's proposal). TailChaser's `AUTHORS` asks that
whoever passes it on passes on the source and that list with it.

Because parts of TailChaser are adapted, **everything under `image/` is
GPL-3.0-or-later** and says so in its first lines (`SPDX-License-Identifier`).
The adapted files name TailChaser and the date of the change (December 2026)
in their header.

| here | from TailChaser | what was taken |
|---|---|---|
| `image/build.sh` | `image/build.sh` | the steps and their order, the checks (two partitions, `root=PARTUUID`, `resize`, machine-id), `in_image`, `copy_source`, `tidy`, the header's wording. Rewritten to run without root (container, FUSE, mtools) |
| `image/customize.sh` | `image/customize.sh` | sections 2 (Tailscale installed and off), 3 (users, locked password, sudo rule), 5 (firmware: UART, audio), 6 (no first-boot wizard), 7 (SSH off, keys only, presets), 8 (host name, `/etc/issue`), 9 (cloud-init), 10 (machine-id): adapted nearly line by line, comments included |
| `image/etc/sshd-smartspot.conf`, `image/etc/smartspot.preset` | the two here-documents in `image/customize.sh` | adapted |
| `image/setup/smartspot_setup/sshkeys.py` | `tools/tailchaser-helper` (`ssh-add`, `ssh-remove`, key parsing, writing as the login user) | adapted |
| `image/setup/smartspot_setup/tailscale.py` | `tools/tailchaser-helper` (`tailscale-up`, `-login`, `-wait`, `-down`, status) | adapted; the auth key now goes through a root-only file instead of an argument |
| `image/setup/smartspot_setup/store.py` (`write_file`) | `tools/tailchaser-helper` (atomic write) | adapted |
| `image/setup/smartspot_setup/env.py`, `cli.py` | `tools/tailchaser-helper` | the shape: a root helper with checked arguments, secrets on standard input, a test directory for somebody who is not root |
| `image/tests/fakes/fakebin` | `tests/system.sh` | the idea of stand-ins in a test directory |

Written for SmartSPOT, not taken from TailChaser: the Ethernet-first
controller and the setup network (`fsm.py`, `netctl.py`, `daemon.py`,
`config.py`), the setup pages (`portal.py`), the settings file
(`provision.py`), `validate.py`, `nodeconf.py`, the unit files, `verify` and
its checks, and the tests with their simulated unit.

**The look of the pages.** The setup pages (the style sheet in `portal.py`) and
the dashboard (`web/style.css`, `web/index.html`) follow the visual idiom of
TailChaser's own pages at the same commit (`src/admin.html`, `src/status.c`,
and the screenshot `on0ora-simplex-admin.png` on its site): a dark charcoal
ground, one amber accent, thin borders, compact cards, small upper-case
labels, status as a word in a coloured pill. The colour values and those
conventions were taken over; the style sheets were written here for
SmartSPOT's own markup. No TailChaser markup, text, script, logo or image is
in SmartSPOT, nothing is loaded from elsewhere (the dashboard's two web-font
links were removed), and the name on the pages is SmartSPOT's, as text.

**The remote page.** `web/app/`, `image/setup/smartspot_setup/apppage.py` and their
tests were written for SmartSPOT in December 2026, in the dashboard's colours. The
icons are the drawing that `web/index.html` carries: `icon.svg` is that drawing byte
for byte, `icon-192.png` and `icon-512.png` are pictures of it, and `icon-180.png` and
`icon-full-512.png` have its mark on a full dark square, for a home screen that cuts
a shape of its own.

TailChaser has no release workflow (no CI); its one release was made by hand.
Nothing here publishes anything either.

## 2. What else is in an image

| what | from | licence | source |
|---|---|---|---|
| Raspberry Pi OS Lite arm64 (Debian 13) | `pins.conf`: URL and SHA-256 of the base image | per package: `/usr/share/doc/*/copyright` in the image | Debian and Raspberry Pi archives; exact versions in `….packages.txt` of each build |
| firmware and boot files on the boot partition | the base image | Broadcom/Raspberry Pi redistribution licence (`LICENCE.broadcom` on the boot partition) and others, as shipped | — |
| packages added by `customize.sh` | Debian/Raspberry Pi archives, verified by apt | per package | as above |
| `libttspico-utils` (pico2wave) | Debian **non-free** | Apache-2.0 code; in non-free because its language data has no source | Debian. Only with `SMARTSPOT_PICO=1`: every image of a release, and a TEST build that asks for it |
| Piper 2023.11.14-2 (aarch64) and the voice `en_US-kristin-medium`: only a TEST build with `SMARTSPOT_VOICE=kristin`, never a release | Piper: the archive `bootstrap.sh` pins (`pins.conf`: URL and SHA-256), unpacked in `/opt/piper` and checked file by file against `voice/files-of-piper-2023.11.14-2-aarch64.list`. The voice: its `.onnx`, `.onnx.json` and model card given by the owner (`SMARTSPOT_VOICE_DIR`, never fetched by the build), each with the SHA-256 of `pins.conf` (huggingface.co/rhasspy/piper-voices `v1.0.0`) | the voice: public domain (its model card; dataset LibriVox). Piper's archive: Piper, piper-phonemize, ONNX Runtime and espeak-ng (GPL-3.0-or-later) as binaries, with no licence texts | no source in the archive and none beside the image: such an image is its owner's, **not for handing out** |
| Tailscale | `pkgs.tailscale.com`, signed by the key pinned in `pins.conf`; exactly the version pinned there (1.106.4 since 2026-12-17: the one whose join, reconnect and Serve were tried, `README.md`); installed without its Recommends, so its key is that pinned file and not the package `tailscale-archive-keyring`, whose source Tailscale does not publish | BSD-3-Clause (client) | github.com/tailscale/tailscale |
| BlueZ (`bluez`, `libbluetooth3`) | the Raspberry Pi archive, exactly the version pinned in `pins.conf` (5.82-1.1+rpt3 since 2026-12-20: the base image's own was no longer in that archive's signed index) | per its copyright file (`/usr/share/doc/bluez/copyright`) | Raspberry Pi's archive, checked against its signed `Sources` index |
| Plymouth (`plymouth`, `libplymouth5`), and what it needs: `libevdev2`, `libxkbcommon0` | the Debian archive, exactly the version pinned in `pins.conf` (24.004.60-5); the two libraries from the Debian and Raspberry Pi archives. `customize.sh` stops when anything else comes with them or any other package changes. Without `plymouth-themes` and `plymouth-label` | Plymouth GPL-2.0-or-later; the libraries MIT and alike; per package `/usr/share/doc/*/copyright` | the Debian and Raspberry Pi archives, checked against their signed `Sources` indexes |
| WM8960 Audio HAT driver (WM8960 and legacy images), as kernel modules built by DKMS, plus its overlay, script and unit | github.com/waveshare/WM8960-Audio-HAT at the commit in `pins.conf` | `wm8960.c`, `wm8960.h`, `wm8960-soundcard.c`: `SPDX GPL-2.0-only` / `MODULE_LICENSE("GPL v2")`. The repository's `LICENSE` file is the GPL-3 text | complete in the image: `/usr/src/wm8960-soundcard-1.0/` (DKMS builds from it), with the `.dts` of the overlay; the overlay is compiled from that `.dts` in the image and must be the pinned bytes, which are also those of the driver's prebuilt file |
| The TI TLV320AIC3204 overlay (TI images) | `overlays/smartspot-ti-aic3204.dts`: the Linux kernel's `audiosense-pi-overlay.dts` (raspberrypi/linux `rpi-6.18.y` at `7b0090ac2e6e`, sha256 `055d830d…ca80`) with its reset line enabled (`reset-gpios` flag 1) | GPL-2.0-only, as the kernel | in this tree; compiled in the image, pinned in `pins.conf` |
| The TI set-up (TI images): `audio/ti-audio`, `audio/ti-level.py`, `systemd/smartspot-ti-audio.service` | this directory, ported from SmartSPOT's private TI bench package of December 2026 (see below) | GPL-3.0-or-later | this tree |
| The vocoder plugin (`-ambe` images) | built in the image from github.com/arancormonk/mbelib-neo `v2.6.15` (`ee5c8c34…`) and github.com/arancormonk/pffft-neo (`fd97fd63…`), fetched by commit, every file compiled checked against `contrib/vocoder-plugins/mbelib-neo/*.sha256` | GPL-2.0-or-later, ISC (original mbelib), PFFFT/FFTPACK terms; `VOCODER-NOTICE.md` | the two trees beside the image (`….sources/`), never in it |
| smartspotd, ah-test, the dashboard | this repository | GPL-3.0-or-later for original SmartSPOT code (`LICENSE`, December 2026); no licence file in the source before December 2026; ported parts keep their own terms, **for the license lane** | complete in the image: `/opt/smartspot` (left out with `SMARTSPOT_KEEP_SOURCE=0`) |
| the onboarding (`image/setup`) | this directory | GPL-3.0-or-later | Python: what runs is the source |

Never in an image: Piper and any voice model (but Piper and
`en_US-kristin-medium` exactly as pinned, in a TEST build that asked for them
with `SMARTSPOT_VOICE=kristin`; never Lessac, Amy or Ryan), the RadioID user
list, Raspberry Pi Connect (Raspberry Pi publishes no source for it), and any
speech codec or software vocoder but the plugin of an `-ambe` image (exactly
the one of its manifest). `image/verify` fails an image that has one.

## 3. Findings

1. **No Piper voice in any image.** The voice `bootstrap.sh` used to install
   by default, `en_US-lessac-low`, has a model card that points to the
   Blizzard 2013 data, licensed for research only. The licence audit (gate G7)
   says not to ship it, so the image build has no way to add it: no pin, no
   switch. The `bootstrap.sh` of the 1.0.0 source (changed outside this
   directory) installs no voice either: Piper only when asked for, from one
   pinned download, and no voice model. The one voice the build can add is
   `en_US-kristin-medium` (public domain, as its model card says), and only to
   a TEST build that asks for it (`SMARTSPOT_VOICE=kristin`, with the voice's
   files given and pinned): `SMARTSPOT_RELEASE=1` refuses it, and
   `image/verify --voice kristin` takes exactly that voice and Piper's pinned
   archive, nothing else. Amy (a fine-tune of Lessac) and Ryan (CC BY-NC-SA)
   are in no image either. Piper's archive brings espeak-ng
   (GPL-3.0-or-later) and its other parts without source or licence texts, so
   an image with the voice is not for handing out.
2. **pico2wave is from Debian non-free.** Redistributable (Apache-2.0), but not
   "free" by Debian's rules. It is in an image only when the build asks for
   it (`SMARTSPOT_PICO=1`). The owner decided on 2026-12-25 that every image
   of a release has it: a release is built with it and refuses
   `SMARTSPOT_PICO=0`. `[audio] tts_cmd` stays empty and the daemon speaks
   with its own command, `pico2wave -l en-US`; `image/verify --voice pico`
   checks that, and that no Piper and no voice model are beside it. A TEST
   build without it and without Piper gives its announcements in Morse (CW),
   as `src/announce_worker.c` does when there is no speech program.
3. **The WM8960 driver's licence statements disagree** (GPL-2.0-only in the
   files, GPL-3 text as `LICENSE`). As kernel modules they can only be
   GPL-2.0-compatible; the image carries the files as they are, with both.
   The image puts the driver's `wm8960-soundcard.dtbo` over the kernel's own,
   as the driver's `install.sh` does on a Pi; since the 1.0.0 preparation it
   is compiled in the image from the driver's `.dts` (`dtc -@ -b 0`, the
   options of its `builddtbo.sh`) and has to be the pinned bytes, which are
   byte for byte those of the driver's prebuilt file.
4. **GPL binaries need their source or an offer.** For the three things built
   from source here the complete source is in the image (table above). For the
   Debian and Raspberry Pi packages the image relies on the public archives
   and the per-build package list. A written offer, or a mirror of those
   sources next to a published image, is **for the license lane**, and so is
   the notice text that goes with a release.
5. **SmartSPOT had no licence file before December 2026**, and its unit
   file's `Documentation=` pointed to the repository of the project's
   history (an image now names the public one, §4). Shipping
   `/opt/smartspot` in an image hands its source to whoever gets the image:
   right for a GPL release, premature before one. **For the license lane**;
   nothing was published by this lane. Since December 2026 the source carries
   `LICENSE`: GPL-3.0-or-later for original SmartSPOT code. That publishes
   nothing and clears nothing else: ported and third-party code keeps its own
   terms, and the rest of this point stays open.
6. **Things found in the SmartSPOT source that matter for an image**, reported
   and not changed (outside this lane): the daemon's compiled-in dashboard
   login is `hotspot`/`hotspot` when the configuration has no `password` line
   (the image writes an empty one, which disables the login); the dashboard's
   everyday commands need no login once it is switched on; the sudo rule its
   power buttons need is not in the repository.

## 4. Version 1.0.0: one image for each board and sound card (December 2026)

Added for the release preparation; nothing of TailChaser was taken for it.

- `targets.conf`, and in `build.sh`, `customize.sh`, `verify` and
  `checks/payload.py`: the targets `pi4-ti`, `pi5-ti`, `pi4-wm8960`,
  `pi5-wm8960`, the vocoder fetched by commit (`SMARTSPOT_VOCODER`), the
  release build (`SMARTSPOT_RELEASE`, `release/VERSION`) and the names of
  test builds. `checks/fdt.py` reads device trees without `dtc`.
- **The TI set-up** comes from SmartSPOT's private TI bench package of
  December 2026, which was written for SmartSPOT (GPL-3.0-or-later), and its
  record of origins: `ti-audio` and `ti-level.py` keep their logic and their
  31 settings, with the image's paths (`/run/smartspot-audio`,
  `/usr/local/lib/smartspot-audio`) and the target in place of the bench
  variant; its unit is `smartspot-ti-audio.service`; its start condition
  (`ti-gate`) is replaced by `smartspot-audio-gate`
  (`setup/smartspot_setup/audiogate.py`), which also checks the board and the
  device the daemon opens. Its overlay is `overlays/smartspot-ti-aic3204.dts`,
  as in the table above. The board's facts (codec at I2C1 0x18, 12 MHz, RESET#
  on GPIO 26, IN1_L in and LOL out) are the owner's and those documented in
  the public TailChaser repository at `d18734d`; no TailChaser file is used
  for them. No binary, image or log of that package is part of this tree.
- `release/`: `compliance.py` (inventory, sources, Go modules, notices, SBOM,
  the strict check, volumes), `bundle`, `eligible`, `gates.conf`, `VERSION`,
  `verify-built`, `plan-all`, `check-upload` and `runner-setup`
  ([release/README.md](release/README.md)). `.github/workflows/`: the tests,
  and the image builds by hand only.
- `VOCODER-NOTICE.md` goes into the `-ambe` images; it states the public facts
  of the vocoder's licences and that no patent clearance is claimed.
- The `Documentation=` of the installed `smartspotd.service` names
  `https://github.com/Guru-RF/SmartSPOT`: a repository of the project under
  another name is replaced by it (the file in `systemd/` is outside this
  directory). `verify` fails an image any of whose SmartSPOT units names
  another GitHub address.

## Version 1.1.0 adds the Raspberry Pi Zero 2 W (2026-12-26)

The fifth target, `zero2w-wm8960`, uses the same driver and overlay as
`pi4-wm8960`. The boot partition of the 64-bit Raspberry Pi OS Lite image
pinned in `pins.conf` has two identical files, `bcm2710-rpi-zero-2-w.dtb`
and `bcm2710-rpi-zero-2.dtb`. In both, `checks/fdt.py` reads
`raspberrypi,model-zero-2-w` and `brcm,bcm2837` from the root `compatible`
property. The Pi 3 shares the second string. The boot partition has
`arm_64bit=1` in `config.txt`, and `kernel8.img` matches
`vmlinuz-6.18.65+rpt-rpi-v8` byte for byte.

Raspberry Pi's [model filters](https://www.raspberrypi.com/documentation/computers/config_txt.html#model-filters)
include Compute Module 0 under `[pi02]`. The additional `[board-type=0x12]`
selects the [Zero 2 W board type](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#new-style-revision-codes).

## 5. Reproducing

`pins.conf` holds every pin with its digest. `….manifest.txt` of a build holds
the digests of the image, the digest of the `image/` directory it was built
from, the base image, the builder container's base by digest, and the
settings. Debian package versions are in `….packages.txt`.

## Private bench profile (December 2026, private integration)

Added for the owner's bench test, on top of the files mapped above; nothing of
TailChaser was taken for it. `build.sh`, `customize.sh`, `pins.conf`, `verify`,
`checks/payload.py`, `tests/test_payload.py` and `tests/mutate` were changed,
`PRIVATE-BENCH.md` is new.

- The image for everybody and the dev image now build the daemon with
  `VOCODER_BACKEND=none` (the combined source's plain `make` wants codec
  source, which those images never get) and still hold no speech codec.
- The bench image holds one binary built from third-party source that is not
  in this tree: mbelib-neo v2.6.15 at `ee5c8c3434079a4d8c892751b6ac18758df09eb5`
  (GPL-2.0-or-later / ISC) and pffft-neo at
  `fd97fd6368c3fbf392b27671140aee0c95d9f587`, given by the builder, digest-checked,
  never fetched; TETRA not built. Their licence texts go into the image
  (`/usr/share/doc/smartspot/vocoder-LICENSES/`), their source does not.
- The copy of the source tree in any image leaves out the earlier decode-only
  adapter (`contrib/vocoder-plugins/mbelib/`, `tests/vocoder/test_mbelib.c`).
- Whether such an image may be given to anybody is open (patents, GPL source
  obligations, the project's own licence). It is built for its owner only.

### The software update and the system update (December 2026)

Written for SmartSPOT, December 2026, from nothing else; no file of another
project is in it.

- `image/setup/smartspot_setup/blob.py`, `update.py` and `packages.py`, the unit
  `image/systemd/smartspot-update-recover.service`, `tools/update_blob.py` with the
  target `update-blob` of the Makefile, `web/update.js` and `web/update.css`, and the
  tests (`image/tests/test_update.py`, `tests/update/`, `tests/web/update_test.js`).
- The packages are updated by the system's own `apt-get` and `dpkg`, which are
  Debian's and not in this tree. What `apt-get` 3.0.4 says and does was looked at with
  packages made up for it, in a container without a network.

### Backup and restore of the settings (December 2026)

Written for SmartSPOT, December 2026, from nothing else; no file of another
project is in it: `image/setup/smartspot_setup/backup.py` and `backuppage.py`,
what they need in `daemon.py`, `portal.py`, `netctl.py` and `store.py`, and
`image/tests/test_backup.py`.

### The screen at the unit and the boot logo (December 2026)

Written for SmartSPOT, on its source as it was in December 2026; nothing
of TailChaser and no file of another project is in it.

- `image/setup/smartspot_setup/bootline.py` with its program
  `image/setup/bin/smartspot-bootline` and `image/tests/test_bootline.py`
  (the word for HDMI on the kernel's command line): written for SmartSPOT,
  December 2026, from nothing else.
- `image/setup/smartspot_setup/hdmi.py`, `hdmiaccess.py`, `hdmigate.py`,
  `hdmikeys.py`, `hdmiscreen.py`, `hdmiview.py`, the two programs
  `image/setup/bin/smartspot-hdmi` and `smartspot-hdmi-access`, the three
  units `image/systemd/smartspot-hdmi*`, and the tests
  (`image/tests/test_hdmi.py`, `test_hdmiview.py`, `hdmifix.py`,
  `tests/web/hdmi_test.js` with `hdmi_rules.json`, which that test makes from
  `web/app.js`). What the screen shows follows the dashboard page's own rules
  (`web/app.js`), written again in Python and held to the page's by those
  tests; its colours are the page's. That the keyboard at the unit's own
  screen needs no setup code, and when its keys are on, is the owner's
  decision of December 2026 and SmartSPOT's own rule: taken from nowhere.
- The boot logo, `image/plymouth/smartspot/logo.png` (512 × 512, sha256
  `110d27090079adb45124c14fc743d878201a81fd0155e04ee39ab4547c51483a`): two
  marks, one above the other, and nothing else.
  - The SmartSPOT badge is drawn by `image/plymouth/make-logo.py` from the
    logo that `web/index.html` carries (the image `smartspotLogoPreview`; the
    same drawing as the unit's icon), by that program alone and the same on
    every machine (sha256 `f05dc45cf8b7389ad8f0e8bba23151731e317d394c429eba4260199b4002579c`).
  - The RF.Guru wordmark, `image/plymouth/rfguru-wordmark.png` (1431 × 283,
    sha256 `7671d0b911e9013e235de16d9ab9e291e55a7c5cfcae038ddad53d6e709d0282`),
    is the owner's own brand mark, as the owner gave it on 2026-12-20 and
    unchanged. It is a mark, not code: what may be done with the RF.Guru name
    and mark elsewhere is the owner's to say, not the licence of this
    repository's code.
  - `image/plymouth/compose-lockup.py`, written for SmartSPOT in December
    2026, puts the two together: it takes away the badge's dark tile and the
    wordmark's dark page, scales each to 410 pixels wide and sets them 22
    pixels apart in the middle of a transparent square. It runs on a
    workstation with Pillow (MIT-CMU licence), which is not in this tree and
    in no image; Pillow 13.0.0 made the `logo.png` that is here.
    `image/tests/test_hdmiview.py` holds the badge, the wordmark and the
    picture to the hashes above, and makes the picture again where that
    Pillow is.

  `smartspot.plymouth` and `smartspot.script` are SmartSPOT's own: a Plymouth
  "script" theme that shows that one picture in the middle of the screen.
  `smartspot-kms` is an initramfs-tools hook of two lines that count: which two
  kernel modules a Raspberry Pi 4 or 5 needs for a picture before its card is
  mounted.
- How a logo at the start can hand the screen over (Plymouth with a theme in
  the initramfs, the command-line words `quiet splash
  plymouth.ignore-serial-consoles`, the packages `plymouth` and
  `plymouth-themes`) was looked at in the owner's ChronoSphere project
  (`b311483`, read only), and so was which modules that takes on a Raspberry
  Pi 4. No file, script or picture of it was taken, and none of its brand:
  there the program takes the display itself, sound goes to HDMI and the
  login prompt is masked; here nothing is masked, the console of the start
  stays as it is and the screen is a console of its own.
- Plymouth is Debian's (GPL-2.0-or-later) and is not in this tree. Every image
  has it as Debian's packages (the table above), unchanged, and so have the two
  initramfses made in the image: parts of its programs, its script plugin and
  the theme are copied into them by Debian's own initramfs-tools hook.
