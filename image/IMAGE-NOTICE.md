# SmartSPOT appliance image — notices

This text is installed in every image as
`/usr/share/doc/smartspot/IMAGE-NOTICE.md`. The decisions that let an image
of version 1.0.0 be uploaded at all are in
`/opt/smartspot/image/release/DECISIONS.md` (2026-12-25). A GitHub Release
is still not made: each exact image still has to pass on its own board, and
the owner still publishes by hand (`gates.conf`, the `release` gates).

The build that made a given image, its digests and its pins are in the
`….manifest.txt` written next to it.

## What this image is

Raspberry Pi OS Lite (64-bit, Debian 13) with SmartSPOT, its onboarding and
their dependencies installed, for one board and one sound card (its manifest
and `/etc/smartspot-image/hardware` say which). It is an aggregate of many
separate programs, each under its own licence.

## Source code

You are entitled to the source of every GPL- and LGPL-licensed program in this
image.

- **SmartSPOT** (daemon, dashboard, image scripts): complete in the image, in
  `/opt/smartspot`. Its original code is GPL-3.0-or-later
  (`/opt/smartspot/LICENSE`, the owner's choice of December 2026); an image
  built from older source has no licence file there.
  The notices of the code ported into it are below. Whether an image of
  version 1.0.0 may be uploaded is `image/release/DECISIONS.md`; publishing
  it still waits on the hardware gates.
- **The onboarding** (`/usr/local/lib/smartspot-setup`): Python, what runs is
  the source; GPL-3.0-or-later. Parts are adapted from TailChaser
  (GPL-3.0-or-later): see `PROVENANCE.md` and `LICENSES/` next to this file.
- **The WM8960 audio driver** (WM8960 images only), built into the image as
  kernel modules: its complete source, as built, is in
  `/usr/src/wm8960-soundcard-1.0/`; the upstream commit is in the manifest.
  Changes made to it at build time, if any, are the `sed` lines of
  `wm8960_asoc_compat_patch` in `/opt/smartspot/bootstrap.sh`, applied to
  that directory.
- **The TI TLV320AIC3204** (TI images only): its drivers are the kernel's own;
  its overlay is compiled in the image from
  `/opt/smartspot/image/overlays/smartspot-ti-aic3204.dts` (GPL-2.0-only,
  from the Linux kernel's `audiosense-pi` overlay).
- **The vocoder plugin** (`-ambe` images only): see `VOCODER-NOTICE.md` next
  to this file.
- **Every Debian / Raspberry Pi OS package**, at the exact version in this
  image: the list is `/usr/share/doc/smartspot/packages.txt`.
  Whoever hands this image out publishes the source packages for that list
  next to it. The build and `image/release/bundle` collect them, each at
  exactly its version, into the image's `….bundle/` (its `sources/` and
  `check.txt`). For version 1.0.0 that bundle's volumes go on the GitHub
  Release next to the image, kept for as long as the image is offered and
  for at least three years (`image/release/DECISIONS.md`). Distribution
  archives do not keep old versions; the Release is the copy that is kept.

## Components and licences

| Component | Licence | Note |
|---|---|---|
| SmartSPOT daemon and dashboard | GPL-3.0-or-later for its original code (`LICENSE`, December 2026, as the audit recommended) | contains ported code under GPL-2.0-or-later, Sun and MIT terms, whose notices the audit lists; that code keeps its own terms |
| Onboarding and image scripts | GPL-3.0-or-later | adapted in part from TailChaser |
| Raspberry Pi OS / Debian packages | various | per package: `/usr/share/doc/*/copyright` |
| Raspberry Pi firmware (boot partition) | Broadcom / Raspberry Pi licence | binary only, unmodified; only for developing for, running or using a Raspberry Pi device (or an authorised derivative device); its notice has to go with every copy: `LICENCE.broadcom` is kept on the boot partition. Accepted for these images on 2026-12-25 (`image/release/DECISIONS.md`) |
| Linux kernel and modules, incl. the WM8960 driver (WM8960 and legacy images) | GPL-2.0 | the driver's files are tagged GPL-2.0 / GPL-2.0-only; its repository also carries a GPL v3 text |
| The TI overlay (`smartspot-ti-aic3204.dtbo`, TI images only) | GPL-2.0-only | compiled from the kernel's `audiosense-pi` overlay with its reset line enabled |
| Tailscale client | BSD-3-Clause | installed, switched off, not enrolled; no account or key is included. Its repository's signing key is a file pinned in `pins.conf`, not a package (Tailscale is installed without its Recommends). Its own licence and those of the Go modules built into it are in the image's bundle (`notices/go/`) |
| The vocoder plugin (`-ambe` images only) | GPL-2.0-or-later, ISC, PFFFT/FFTPACK terms | `VOCODER-NOTICE.md`; no patent clearance is claimed |
| SVOX Pico (`libttspico-utils`, pico2wave with its en-US data: in every release image, and in a TEST image whose manifest says so under `speech:`) | Apache-2.0; Debian "non-free" | see `/usr/share/doc/libttspico*/copyright` |
| Piper 2023.11.14-2 and the voice `en_US-kristin-medium` (only in a TEST image whose manifest says so under `speech:`: built with `SMARTSPOT_VOICE=kristin`; never in a release) | the voice: public domain, as its model card says (`/usr/share/doc/smartspot/voice/MODEL_CARD`, dataset LibriVox); Piper's prebuilt archive brings Piper, piper-phonemize, ONNX Runtime and espeak-ng (GPL-3.0-or-later) with its data, as binaries | that archive carries neither their source nor their licence texts: such an image is its owner's TEST image, **not for handing out** |

## What this image does not contain

- No Piper and no voice model, except in a TEST image whose manifest says it
  was built with `SMARTSPOT_VOICE=kristin`: there exactly Piper 2023.11.14-2
  as its pinned archive unpacks (`/opt/piper`) and the one voice
  `en_US-kristin-medium`, with the digests of `pins.conf`. Never
  `en_US-lessac-*`, whose training data is licensed for research only, nor
  `en_US-amy-*` (a fine-tune of Lessac) or `en_US-ryan-*` (CC BY-NC-SA).
- No AMBE, AMBE+2 or IMBE speech codec, plugin or firmware, and no other
  software vocoder, except in an `-ambe` image: there exactly the plugin of
  its manifest (`VOCODER-NOTICE.md`).
- No Raspberry Pi Connect (`rpi-connect-lite`, part of Raspberry Pi OS Lite):
  Raspberry Pi publishes no source package for it, so it is purged from the
  image.
- No Piper and no voice model. A release image speaks its announcements with
  pico2wave, in English (`pico2wave -l en-US`; built with `SMARTSPOT_PICO=1`,
  as its manifest says under `speech:`; the package is Debian non-free). A
  TEST image built without it gives them in Morse (CW); a TEST image with the
  voice speaks them with it, and has no pico2wave.
- No RadioID user list, and the unit does not fetch one until its owner sets
  `[brandmeister] user_db_url`.
- No SSH host keys, user keys, passwords, VPN state or enrolment keys: each
  unit makes its own keys, and its owner enrols it.
- No callsign and no network account.

`image/verify` checks each of these on the finished image.

## Trade marks and warranty

Raspberry Pi is a trademark of Raspberry Pi Ltd; this image is not an
official Raspberry Pi product. The name SmartSPOT and this description were
checked against Raspberry Pi Ltd's trademark rules of 17 June 2026 on
2026-12-25 (`image/release/DECISIONS.md`). Other names are trade marks of
their owners and are used descriptively.

This image comes without warranty of any kind, to the extent permitted by
law. Operating a transmitter is the operator's responsibility under their own
licence and national rules.
