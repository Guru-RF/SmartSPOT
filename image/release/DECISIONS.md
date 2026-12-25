# SPDX-License-Identifier: GPL-3.0-or-later
# Decisions that clear the artifact gates

Recorded 2026-12-25, because the owner asked for the four images of version
1.0.0 to be released. `gates.conf` points here. This file does not clear a
hardware gate, does not tag `v1.0.0`, and does not publish a Release.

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

## Still open

`hardware-pi4-ti`, `hardware-pi5-ti`, `hardware-pi4-wm8960` and
`hardware-pi5-wm8960` each need the sha256 of the release image that was
actually built, and a pass of that exact image on that board: boot, setup,
audio, receive, transmit. No release image exists yet.

`release-decision` is the owner publishing version 1.0.0 from those checked
artifacts, by hand, after those four gates are cleared. This file does not
do that.
