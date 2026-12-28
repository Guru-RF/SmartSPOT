# SmartSPOT

SmartSPOT connects an analog FM handheld to amateur radio voice networks through a Raspberry Pi hotspot. Pick a talkgroup on the radio keypad, press PTT to talk, and hear the reply on the same handheld. The browser dashboard shows which link you’re on, how strongly the hotspot hears your radio, and how much audio reaches its sound card.

<p align="center">
  <img src="docs/screenshots/monitor.png" width="960" alt="SmartSPOT Monitor receiving on sample talkgroup 42. The S-meter reads S9+10, input audio averages −21 dBFS, and the activity log shows the keypad selection.">
</p>

*Dashboard with sample data. The read-only Monitor shows the RF signal on the segmented S-meter and the received audio on the level bar and spectrum below it.*

[User guide: which image to take](docs/GUIDE.md) · [Build an SD card image](image/README.md#building) · [Build the daemon from source](#build-the-daemon-from-source) · [Control API](docs/API.md) · [Status and hardware checks](docs/STATUS.md)

## Choose a link from the radio

SmartSPOT can map up to ten links to keypad slots 0–9. SvxReflector and BrandMeister DMR use talkgroups. AllStarLink makes outbound IAX2 calls to one node at a time, and EchoLink connects to stations by node number or callsign. D-STAR uses DCS/XLX reflector modules, and YSF/Fusion uses reflectors and DG-IDs. For network-specific reachability, see the [network requirements](docs/REQUIREMENTS.md).

1. Tune the handheld to the hotspot’s channel and match its bandwidth and configured tones.
2. Open **DTMF** in the dashboard to see the slot map for this unit. In the example below, slot 1 is SvxReflector, so dialing `*142#` selects talkgroup 42. You can also select a target in the **Control** tab.
3. Talk on the handheld, then release PTT to hear the other end. Dial `**#` to hear the current status or `*#` to park the selection. The configured feature codes are in the same [DTMF reference](docs/API.md#10-dtmf-on-the-air).

<p align="center">
  <img src="docs/screenshots/dtmf-mobile.png" width="400" alt="Mobile DTMF tab listing slot 1 for SvxReflector and slot 2 for BrandMeister, followed by keypad commands for park, spoken status, lock and local parrot.">
</p>

*Standalone dashboard, sample data. The DTMF tab builds this keypad reference from the unit’s configured links and feature codes.*

## Talk from a phone or a computer

Open `/app/` on the unit to use a phone or a computer in place of a handheld. Sign in and press **Start** to hear the local radio and the network. Hold the talk button to transmit, or swipe across it to switch to **Toggle** and tap once to start and again to stop. Your voice goes to the selected link only, and not out on the hotspot’s radio; what the network says is still repeated there. You can select a link and talkgroup, use saved shortcuts on a card, and lock the link alone or both together. The hotspot stays on its channel. One person talks at a time, and a station on the radio always comes first.

A browser gives a page its microphone, and lets you install it on a phone or a desktop, over HTTPS only. On a card, switch on [private HTTPS](image/README.md#over-your-own-tailnet-with-https-optional) first; over plain HTTP the page can listen but not talk. It is in the 1.2.0 images. The 1.0.0 and 1.1.0 images do not have it, and it has not been tried on the air yet. Your own program can use the same socket. [Remote operator](docs/API.md#72-a-remote-operator-to-hear-and-to-talk)

## Radio hardware and digital voice

The **RF.Guru Hotspot UHF 5th gen** is a **0.5 W** UHF unit with a TI TLV320AIC3204 audio codec. The daemon also supports SA818, SA818Pro and SA868 radio modules with UART tuning, GPIO push-to-talk and carrier detect. The module handles carrier squelch. SmartSPOT detects and transmits CTCSS in software by default; while a tone is in use, the module passes the audio flat and SmartSPOT does the emphasis and the voice filters. The [CTCSS tab](docs/API.md#110-the-ctcss-tab) maps tones to talkgroups and controls the tone under announcements.

By default, the hotspot sends a [short data frame under the voice](docs/SUBAUDIO.md) with its callsign, the mode, the talkgroup and the station that is heard. Set `enable = false` in `[subaudio]` to turn it off. PortaRF decoded a frame sent on the air on 2026-12-25. The published 1.0.0 images still default to off.

It also listens for the [frame a station's radio can send about itself](docs/SUBAUDIO.md#a-stations-own-frame) and shows it on the dashboard: callsign, radio, power, and a position when the station sends one. Listening is on unless you set `input = false` in `[subaudio]`. The 1.0.0 and 1.1.0 images do not listen. On 2026-12-26 the hotspot decoded frames PortaRF sent on the air.

The WM8960 Audio HAT needs its out-of-tree DKMS driver. For a VHF board, set the receive and transmit frequencies for that band or remove the example’s UHF frequencies. On boards without band straps, also set `band = vhf`.

**Restore radio defaults** offers receive +23.5 dB and transmit 0 dB (the codec's analog line-out driver) when the module firmware, UHF band pins and TI codec match. The receive level accounts for software de-emphasis. The full-scale transmit deviation is an estimate based on a test tone on one narrow-FM unit. Hardware acceptance of the button, RF power and full deviation checks, and a WM8960 cold boot are still outstanding. [Radio defaults](docs/API.md#111-restore-radio-defaults) · [Hardware checklist](docs/STATUS.md#open-hardware-acceptance)

DMR, D-STAR and Fusion need a voice codec; the repository contains none. The default build makes a software vocoder plugin from two pinned codec source trees that the builder supplies. A binary that contains it has to carry their licence files and corresponding source, and the codec's own README carries a patent notice ([licences, notices and patents](docs/VOCODER.md#5-licences-notices-and-patents)). Without the plugin, as in a `make VOCODER_BACKEND=none` build, digital voice needs a DVSI AMBE-3000 USB stick: set `backend = hardware` under `[vocoder]`. Which card images carry the plugin is in the [image README](image/README.md#building). D-STAR on-air acceptance is still open. [Vocoder builds, licenses and test coverage](docs/VOCODER.md)

## Build an SD card image

[Choose one of five SmartSPOT 1.2.1 images](docs/GUIDE.md#which-image) by Raspberry Pi and sound card. The TI images are `pi4-ti` and `pi5-ti`. The WM8960 images are `pi4-wm8960`, `pi5-wm8960` and `zero2w-wm8960`. The commands below build the default `legacy` image for local use.

The image creator in [`image/`](image/README.md) turns a pinned Raspberry Pi OS Lite (64-bit, Debian 13 “Trixie”) into a ready-to-write card with SmartSPOT built and installed. It needs no root: it runs inside a rootless `podman` container.

```sh
image/build.sh
image/verify image/out/smartspot-<version>-rpi-arm64.img.xz
```

`verify` opens the finished image read-only and fails if it finds a key, a saved network, a setup secret, a password that is not locked, SSH switched on or a callsign already set, or codec files its build profile does not allow. By default nobody can log in until the operator adds a key, and nothing transmits before a callsign is set. [Requirements, settings and profiles](image/README.md#building) · [Writing the card](image/README.md#writing-the-card)

Write the image to a card and boot the Pi from it; the software is already installed. On the local network, open the unit’s address on port 80. The setup page works before a callsign is set. Once the daemon is ready, the same address opens the Monitor. Sign in with the unit’s setup code to set the callsign, configure links and adjust the radio. For a screenless unit, the first boot writes `SMARTSPOT-ACCESS.txt` to the boot partition. Shut the unit down before removing the card to read it. [Card setup and discovery](image/README.md#finding-a-unit-that-has-no-screen)

**Status.** This is the source of SmartSPOT 1.2.1. Whether an image switches on the HDMI console and the boot logo is in the [image README](image/README.md#building). A second radio for full duplex remains a design proposal. [Status and open hardware checks](docs/STATUS.md) · [Original architecture and implementation notes](docs/ARCHITECTURE.md)

## Build the daemon from source

The standalone daemon, `smartspotd`, has its own configuration and dashboard. Target a 64-bit Raspberry Pi OS or Debian system with **libgpiod v2**. Trixie provides it. Stock Bookworm has v1 and needs a v2 backport.

### Bootstrap on a fresh Pi

Choose one command. Full bootstrap prepares the WM8960 driver and UART and enables the service for the next boot.

```sh
sudo ./bootstrap.sh                  # full hardware setup, build and install
sudo ./bootstrap.sh deps-only        # dependencies and install, skip firmware and enablement
sudo ./bootstrap.sh prime-firstboot  # stage a source card to run full bootstrap on first boot
```

After full bootstrap, edit `/etc/smartspotd/smartspotd.conf`, set the callsign under `[node]`, check the channel and link settings, then reboot. A SvxReflector link using certificate enrolment connects once its sysop signs the request. The source card made with `prime-firstboot` builds and installs at first boot. A card written from an [SD card image](#build-an-sd-card-image) starts directly in setup.

### Manual build and install

For a daemon-only build, run these commands on the Pi. To include the software vocoder, supply the two pinned source trees and use plain `make` and `sudo make install` in place of the two make commands below. [Vocoder build instructions](docs/VOCODER.md)

```sh
sudo apt install build-essential pkg-config libasound2-dev libopus-dev \
    libgpiod-dev libssl-dev libgsm1-dev
make VOCODER_BACKEND=none
sudo make VOCODER_BACKEND=none install
```

For manual hardware setup, enable the UART with `enable_uart=1`, remove `console=serial0,115200` from the kernel command line and disable `serial-getty@ttyS0`. Keep the Pi’s default Bluetooth routing so the module uses `/dev/serial0`. Apply the hardware settings at reboot.

On a fresh manual install, create the service account and seed its configuration. Set your callsign, channel and links before starting the service.

```sh
sudo useradd --system --no-create-home --shell /usr/sbin/nologin smartspot
sudo usermod -aG audio,gpio,dialout smartspot
sudo cp -n /etc/smartspotd/smartspotd.conf.example /etc/smartspotd/smartspotd.conf
sudoedit /etc/smartspotd/smartspotd.conf
sudo systemctl daemon-reload
sudo systemctl enable --now smartspotd
```

For hardware bring-up with the service stopped, `make ah-test` builds the hardware test and `sudo ./ah-test` records and replays audio over the air. Run `sudo ./smartspotd -c /etc/smartspotd/smartspotd.conf -v` for foreground diagnostics.

The standalone dashboard is off by default. In `[control]`, set `enabled = on` and `web_root = /usr/local/share/smartspotd/web` to serve it on the control port. The default bind is loopback. Everyday controls are available to clients that can reach that port. See the [standalone and appliance entry points](docs/API.md#entry-points) before changing the bind address.

## Project origins

SmartSPOT’s hardware layer comes from Guru-RF’s AetherLink270-Base. Its native C SvxReflector v3 client follows the Swift implementation in SVXConnect-OSX. Both are separate projects. The Pi bootstrap adapts the radio setup from Analog-HotSPOT-SVXLink. The SD card image creator and its SSH-key and Tailscale onboarding follow TailChaser. Code ported from other projects (MMDVMHost, MMDVM_CM, SvxLink, TAP-plugins and the Sun G.711/G.72x reference code) keeps its notices. [NOTICE](NOTICE) lists it, and [source provenance](docs/PROVENANCE.md) says where each part came from and on what evidence. [Image provenance](image/PROVENANCE.md) · [Open work](TODO.md)

## License

Original SmartSPOT code is licensed under the GNU General Public License,
version 3 or (at your option) any later version (`GPL-3.0-or-later`). See
[LICENSE](LICENSE). Third-party material retains its applicable terms and
notices. This license choice does not clear third-party code or any SD card
image for public distribution.

The original SD card image scripts in [`image/`](image/README.md) remain
`GPL-3.0-or-later`; the parts adapted from TailChaser keep its notices and list
of authors. A card image built with them also contains a Linux kernel,
operating-system packages and firmware, which retain their own licenses.
[Third-party notices](NOTICE) · [Image provenance and licenses](image/PROVENANCE.md) · [Image notice](image/IMAGE-NOTICE.md)

## Names and logos

The names SmartSPOT, RF.Guru and Guru-RF, and the logos in this repository (the
boot-logo artwork in `image/plymouth/`), are not covered by the code licence
above. No file in this repository gives permission to use them or states terms
for them.
