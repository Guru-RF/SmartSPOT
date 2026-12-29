# SPDX-License-Identifier: GPL-3.0-or-later
# Decisions for version 1.2.3

## release-decision

On 2026-12-29 the owner ordered SmartSPOT 1.2.3 built and published from
`v1.2.3`. A missing boot is not a halt. This file does not claim that any
1.2.3 image has been booted.

What changed since 1.2.2:

- The CTCSS tone under a standalone announcement defaults to -24 dB peak. Traffic keeps its own tone level.
- A release now has to include `smartspot-<version>-update-arm64.tar.xz` and its `.sha256`. A unit can take this version without a new card. Not tried on a Raspberry Pi.

# Decisions for version 1.2.2

## release-decision

On 2026-12-28 the owner ordered SmartSPOT 1.2.2 built and published from
`v1.2.2`. A missing boot is not a halt. This file does not claim that any
1.2.2 image has been booted.

What changed since 1.2.1:

- The live Links list has Remove certificate on a SvxLink link that uses a certificate. It deletes that certificate and the link reconnects to enrol again. Not tried on a reflector.

# Decisions for version 1.2.1

## release-decision

On 2026-12-28 the owner ordered SmartSPOT 1.2.1 built and published from
`v1.2.1`. A missing boot is not a halt. This file does not claim that any
1.2.1 image has been booted.

What changed since 1.2.0:

- The BrandMeister ID on the Links page is the 7-digit repeater ID. An SSID is refused. This is not a terminal login.
- A SvxReflector auto-QSY is followed and announced. Not tried on the air.
- The AllStar control says that `*#` disconnects and that a new node replaces the current one.
- Settings that are not on the page are named as `/etc/smartspotd/smartspotd.conf`.
- The user guide includes the install steps.

# Decisions for version 1.2.0

## release-decision

On 2026-12-26 the owner ordered SmartSPOT 1.2.0 built and published from
`v1.2.0`. A missing boot is not a halt for any of the five images. Testing
on each board follows publication. This file does not claim that any 1.2.0
image has been booted.

What changed since 1.1.0:

- A remote operator page at `/app/`. A phone or a computer hears the local radio and the network. While that person talks, the microphone goes to the selected link only and does not key the hotspot's radio. What comes from the network is still repeated on the radio. With nothing selected, a remote transmission goes nowhere. It has not been tried on the air.
- Backup and restore of a unit's settings, on the System page of who is signed in.
- An Update tab: a newer program, or newer system packages, without writing a new card. The 1.0.0 and 1.1.0 images do not have it.
- The hotspot listens for a station's own sub-audio frame unless `[subaudio]` sets `input = false`. On 2026-12-26 it decoded frames PortaRF sent. The frame the hotspot sends is unchanged, and its flags stay `0000`.

# Decisions for version 1.1.0

## release-decision and hardware-zero2w-wm8960

On 2026-12-26 the owner ordered SmartSPOT 1.1.0 built and published from
`v1.1.0`, including the Raspberry Pi Zero 2 W image for the WM8960 board.
A missing boot is not a halt for any of the five images. Testing on each
board, including a Raspberry Pi Zero 2 W with a WM8960 board, follows
publication.

What changed since 1.0.0:

- Raspberry Pi Zero 2 W, WM8960 board: smartspot-1.1.0-zero2w-wm8960-ambe.img.xz. The Pi 4 and Pi 5 images are the other four.
- The hotspot sends the sub-audio data frame under the voice unless the config sets [subaudio] enable = false. Version 1.0.0 left that off. The frame is unchanged. PortaRF decoded a frame sent on the air on 2026-12-25.

# Decisions for version 1.0.0

Recorded 2026-12-25, because the owner asked for the four images of version
1.0.0 to be released, and then said to release now and make the images.
Not having booted one on a board does not halt that. `gates.conf` points
here. Board testing of the published files follows; this file does not
claim that any 1.0.0 image has been booted.

## source-cleared

<https://github.com/Guru-RF/SmartSPOT> is public. Its history is one cleaned
snapshot, not the private repository's history. The audit of 2026-12-20
refused to publish that private history and asked for a new repository whose
root is the cleared tree. This repository is that tree. Clearing this gate
means the snapshot at the commit that contains this line is the source that
may be tagged `v1.0.0`.

## firmware-terms

The boot firmware is the unmodified firmware of the pinned Raspberry Pi OS
Lite image. `LICENCE.broadcom` stays on the boot partition of every image;
the build does not strip it. As `../IMAGE-NOTICE.md` quotes it, that binary
may be redistributed only for developing for, running or using a Raspberry
Pi device, and the notice has to go with every copy. These images are SD
cards for a Raspberry Pi 4 Model B or a Raspberry Pi 5. That is the
acceptance of those terms for this distribution. It is not a licence from
Broadcom or Raspberry Pi Ltd beyond what that notice already grants.

## trademark

Checked on 2026-12-25 against Raspberry Pi Ltd's trademark rules and brand
guidelines, last updated 17 June 2026
(<https://www.raspberrypi.com/trademark-rules/>).

- The product name is SmartSPOT. It does not contain the words "Raspberry
  Pi". The repository is `Guru-RF/SmartSPOT`. No Raspberry Pi logo is used
  as a mark of this project.
- "Raspberry Pi", "Raspberry Pi 4", "Raspberry Pi 5" and "Raspberry Pi OS"
  are used only to say which computer an image runs on and which OS it is
  built from. `../IMAGE-NOTICE.md` says "Raspberry Pi is a trademark of
  Raspberry Pi Ltd" and that the image is not an official Raspberry Pi
  product.
- The images are offered at no charge. Those rules require a licence from
  Raspberry Pi Ltd for a commercial use (charging, or other monetisation
  such as affiliate marketing). This project has no such licence, and this
  decision does not create one. Charging for the image, or putting the
  words "Raspberry Pi" into the product name, is not covered here.

## source-hosting

The complete corresponding source of an image is its `NAME.bundle`, made by
`bundle` and checked by `compliance.py check`. A GitHub Release of version
1.0.0 publishes that bundle's volumes next to the `.img.xz`
(`.github/workflows/release.yml`). The Release is kept for as long as that
image is offered for download, and for at least three years from the day it
is published (GPL-2.0 section 3, GPL-3.0 section 6). An Actions artifact is
not that copy: it expires after 14 days.

## vocoder-distribution

On 2026-12-25 the owner asked for the four images to be released, each with
the vocoder plugin, through this public GitHub repository. A Release, and
an Actions artifact of a public repository, can be downloaded from
anywhere. This decision does not pretend otherwise. It is the distribution
decision for these four images, in place of the earlier note that treated
the codec as a Europe-only question.

It is not a patent clearance. `../VOCODER-NOTICE.md` stands: SmartSPOT
claims none, and a patent's date is not treated as one.

## hardware-pi4-ti, hardware-pi5-ti, hardware-pi4-wm8960, hardware-pi5-wm8960

On 2026-12-25 the owner said that not having booted an image on a board
cannot halt the release, and that testing comes afterwards. These four
gates record that decision. They do not record a boot, a setup, an audio
check, a reception or a transmission of the 1.0.0 images: none of those
images existed when the decision was made. Board testing of the published
files follows this release.

## release-decision

On 2026-12-25 the owner said to release 1.0.0 now and to make the images.
The tag is `v1.0.0`. The four images are built by `images.yml` with
`release=true` on that tag, and `release.yml` publishes the checked
artifacts. Board testing is not a precondition.
