# SmartSPOT user guide

SmartSPOT turns a Raspberry Pi with a SmartSPOT radio board into an analog FM
hotspot: what it does and how you use it on the air is in the
[README](../README.md). This page is about the SD card images of version
1.2.0: which one to take, how to check it, and where the rest is written
down.

The five images will be built from the tag `v1.2.0`. Board testing follows
publication ([release decisions](../image/release/DECISIONS.md)). You can
also [build an image yourself](../image/README.md#building).

## Which image

There are five, one for each Raspberry Pi and SmartSPOT board. An image is
made for exactly that pair and starts the hotspot program only there.

| your Raspberry Pi | your SmartSPOT board | image |
|---|---|---|
| Pi 4 Model B | 5th generation (TI TLV320AIC3204 codec) | `pi4-ti` |
| Pi 5 | 5th generation (TI TLV320AIC3204 codec) | `pi5-ti` |
| Pi 4 Model B | 4th generation or older (WM8960 codec) | `pi4-wm8960` |
| Pi 5 | 4th generation or older (WM8960 codec) | `pi5-wm8960` |
| Pi Zero 2 W | 4th generation or older (WM8960 codec) | `zero2w-wm8960` |

There is no TI image for the Zero 2 W. There are no release images for a
Pi 3, Pi 400 or Compute Module.

What changed since 1.0.0:

- Raspberry Pi Zero 2 W, WM8960 board: smartspot-1.1.0-zero2w-wm8960-ambe.img.xz. The Pi 4 and Pi 5 images are the other four.
- The hotspot sends the sub-audio data frame under the voice unless the config sets [subaudio] enable = false. Version 1.0.0 left that off. The frame is unchanged. PortaRF decoded a frame sent on the air on 2026-12-25.

What changed since 1.1.0 is in [release decisions](../image/release/DECISIONS.md): the remote page, settings backup, the Update tab, and listening for a station's own frame.

## What is in a release image

- **Announcements are spoken, in English.** A release image speaks with
  pico2wave (`pico2wave -l en-US`). Its package, `libttspico-utils`, comes
  from Debian's non-free section: the program is Apache-2.0, and Debian puts
  it there because its language data has no source
  ([image/PROVENANCE.md](../image/PROVENANCE.md)). There is no Piper voice in
  a release image.
- **The mbelib-neo vocoder plugin is included.** DMR, Fusion (DN) and D-STAR
  work without a DV stick. Every release image has it, which is what `-ambe`
  in the file name says. Read
  [image/VOCODER-NOTICE.md](../image/VOCODER-NOTICE.md) before you use it: no
  patent clearance is claimed for the codec.
- Nobody can log in until you add an SSH key, and nothing transmits before
  you have set a callsign.

## The file, and checking it

An image is named `smartspot-1.2.0-<target>-ambe.img.xz`, for example
`smartspot-1.2.0-pi5-ti-ambe.img.xz`. Next to it is
`smartspot-1.2.0-<target>-ambe.img.xz.sha256`. Download both into the same
directory and check the image **before** you write it to a card:

```sh
sha256sum -c smartspot-1.2.0-pi5-ti-ambe.img.xz.sha256
```

It has to answer `OK`. If it does not, download the image again and do not
write it.

The same release also holds, for each image, its manifest
(`….manifest.txt`: what it was built from), its package list, and its source
bundle (`….bundle.partNN-of-MM.tar`, listed in `….bundle.SHA256SUMS`): the
complete corresponding source of everything in the image.

Then write the card and start the unit:
[Writing the card](../image/README.md#writing-the-card) ·
[What the unit does when it starts](../image/README.md#what-the-unit-does-when-it-starts) ·
[Finding a unit that has no screen](../image/README.md#finding-a-unit-that-has-no-screen)

## A newer version on a unit you have

The images 1.0.0 and 1.1.0 take a newer version as a new SD card. An image made after
them has an **Update** tab on the dashboard: it can take a newer version of the
SmartSPOT program, and newer versions of the system's packages, while the card stays in
the unit. What the tab does, what happens when an update is interrupted, and how to go
back: [UPDATE.md](UPDATE.md).

## Keeping the settings of a unit

**Backup and restore**, on the System page of who is signed in, gives you all the
settings of the unit as one file, and puts them back from it: on the same unit, on a
new SD card or on another unit. The passwords are in that file, and anybody can read
them there: keep it where only you can get at it. It leaves out logs, the installed
software and the operating system, the certificates of the reflectors, and Tailscale.
The images 1.0.0 and 1.1.0 do not have it.

What is in the file, what stays as it is on a unit, and how a restore goes:
[Backup and restore](../image/README.md#backup-and-restore).

## Data under the voice

SmartSPOT can send a short data frame under the voice of what it transmits:
its callsign, the mode, the talkgroup, a signal report and the station that
is heard. Set `enable = false` in `[subaudio]` to turn it off.

The on-air format is in [SUBAUDIO.md](SUBAUDIO.md), which is meant to be
enough to build a receiver from.

The last four bits of the 12-bit header are the flags `X`, `F`, `W` and `P`
(the station on a repeater's own input clipped, is off frequency, is too
wide; the sender repeats its own input). They are for repeaters. **A hotspot
sends `0000`** there. The signal report is the S-meter reading of the last
over the hotspot heard on its own radio; once there has been one, it is in
every frame.

The source also has the other direction, which is not in the 1.0.0 or 1.1.0 images: a
station's radio can send a frame about itself while it talks to the hotspot, and
the dashboard shows who is talking. It is on unless you set `input = false` in
`[subaudio]`. On 2026-12-26 the hotspot decoded frames PortaRF sent on the air
([SUBAUDIO.md](SUBAUDIO.md#a-stations-own-frame)).

## For maintainers: publishing a release

Nothing is published while a gate is open. Once every gate of
`image/release/gates.conf` has been cleared by reviewed commits and the tag
`v1.2.0` exists, two commands publish the five images:

```sh
gh workflow run images.yml --ref v1.2.0 -f release=true
gh workflow run release.yml --ref main -f version=1.2.0 -f run_id=<the number of that images.yml run>
```

The first builds, verifies and uploads the five images as artifacts of its
run (kept 14 days). The second builds nothing: it stops with an error while
any gate is open, and otherwise fetches those artifacts, checks them again
and creates the GitHub Release `v1.2.0`. To see which gates are open without
starting anything:

```sh
image/release/gates --for release
```

The details are in [image/release/README.md](../image/release/README.md).

## Licence

SmartSPOT's own code is free software under the GNU General Public License,
version 3 or (at your option) any later version (`GPL-3.0-or-later`):
[LICENSE](../LICENSE). Code taken from other projects keeps its own terms
([NOTICE](../NOTICE)), and an SD card image also holds a Linux system,
firmware and the vocoder plugin, each under its own licence
([image/IMAGE-NOTICE.md](../image/IMAGE-NOTICE.md)).
