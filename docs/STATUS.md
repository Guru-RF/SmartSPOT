# SmartSPOT 1.0.0 — status and open hardware acceptance

This note says what the 1.0.0 source has, what of it has been shown on hardware and
what has not. The licence of the original code is in [`LICENSE`](../LICENSE); the
third-party material in this tree and its notices are in [`NOTICE`](../NOTICE) and
[`PROVENANCE.md`](PROVENANCE.md). Which card images are built, and what each carries,
is in [`image/README.md`](../image/README.md#building) and
[`image/PROVENANCE.md`](../image/PROVENANCE.md).

Open software work is in [`TODO.md`](../TODO.md). The control and dashboard routes
are in [`API.md`](API.md), network ports per backend in
[`REQUIREMENTS.md`](REQUIREMENTS.md).

## What the source has

- **The daemon and its dashboard**, with offline tests (`make test`, `make test-web`,
  `make test-radio`, `make test-ysf`, `make test-dstar`).
- **An Update tab** ([`UPDATE.md`](UPDATE.md)): a software update and a system update of a
  running unit, with offline tests (`make test-update`, `image/tests/test_update.py`,
  `tests/update/run`).
  The images 1.0.0 and 1.1.0 do not have it.
- **The software vocoder by default** ([`VOCODER.md`](VOCODER.md)): a plugin built
  from pinned mbelib-neo source that the builder supplies. `make VOCODER_BACKEND=none`
  builds the daemon without it; the digital modes then need a DVSI stick.
- **The card image recipe** in [`image/`](../image/README.md), with the setup pages,
  the HDMI console and its local keys, and the boot logo.
- **Backup and restore of a unit's settings** on the card's System page, in the 1.2.0 images and in none of 1.0.0 or 1.1.0: all of them as one file, and back from it
  ([`image/README.md`](../image/README.md#backup-and-restore)). It has offline tests only
  (`image/tests/test_backup.py`).
- **A remote operator**, in the 1.2.0 images and in none of 1.0.0 or 1.1.0: the page
  at `/app/` and its socket ([`API.md` §7.2](API.md#72-a-remote-operator-to-hear-and-to-talk)),
  to hear the channel and to talk from a phone or a computer after signing in. Talking
  goes to the selected link only and does not key the radio. It has offline tests only,
  and has not been tried on the air.

The Output "clipping" badge counts only samples this unit cut (decoder samples at
full scale are reported as `full_scale`,
[`API.md` §7.1](API.md#71-the-audio-meter-and-listening)), and a SvxLink reply ends
when its transmit queue has played instead of a fixed time after "talker stopped".

**The first channel** of a new card goes with the band the board says on an image for the
TI codec (revision 6): 434.9250 MHz on UHF, 145.9250 MHz on VHF. An image for the older
boards starts on 434.9250 MHz. This is from the drawings of revision 6 and offline tests; it
has not been seen on a revision 6 VHF board yet.

**Restore radio defaults** (Radio tab, signed-in owner only) sets two levels for one
detected hardware model, the RF.Guru Hotspot UHF 5th gen. It sets receive to
+23.5 dB (step 47) and transmit to 0 dB of the codec's analog line-out driver
(step 6), with the digital volume of the converter at −1.0 dB (step 125). It is
offered only when the module firmware, the board's band pins and the TI codec all
match.
A new card for the TI codec gets both levels once on that hardware if none
is saved. This leaves the transmitter unkeyed. The receive level accounts
for software de-emphasis. The transmit level comes from one narrow-FM unit.
The button still needs a hardware test. See [`API.md` §11.1](API.md#111-restore-radio-defaults).

## HDMI console, local keys and boot logo

The source is the programs in `image/setup/`, their units in `image/systemd/` and the
boot logo's theme in `image/plymouth/`, with offline tests
([`image/README.md`](../image/README.md)). The keys need no setup code and act only
on the unit's own local console. Whether an image installs and switches on the
console, its units, Plymouth and the theme is said in
[`image/README.md`](../image/README.md#building).

On one test unit (a Raspberry Pi 4) the console, its keys and the boot logo were
installed by hand, before any image carried them:

- **HDMI console.** The dashboard program for the HDMI screen was installed first.
  Its service was read back as active, with its modules installed.
- **Local keys.** A later install of the local keys reported done, and a second
  installed-file check passed. The dashboard in front then read back `keys.on=true`
  and `sent=0`. Only the HDMI service restarted; the radio daemon kept running.
- **Boot logo.** The two-logo boot splash (the SmartSPOT badge above the RF.Guru
  wordmark) was installed. The rebuilt initramfs for each kernel (`v8` and `2712`)
  contained the new logo and matched its copy on the boot partition, and kept the
  earlier kernel modules. The update did not reboot the unit or restart a service.
- **Not established:** a physical keypress on that keyboard, and a watched cold
  boot that shows the logo and then the console.

## Open hardware acceptance

None of these was run for this note.

- [ ] **WM8960 board, cold boot.** Start a WM8960 image from power-off, on each
      Raspberry Pi model it is built for. Check the sound card is bound, capture and
      playback, COS and PTT. An earlier TI check on a Pi 5 (overlay, ALSA binding,
      capture) does not cover this board.
- [ ] **D-STAR on air.** On an enabled DCS/XLX link with a working codec, record
      the slot, reflector/module and codec profile. With a partner, check
      intelligible receive, accepted TX header and voice, module relink and
      end-of-over ([`TODO.md`](../TODO.md)).
- [ ] **DMR private call.** Once inbound private calls are built, test them with a
      partner station: ringing, answer, a group call, busy/timeout, two callers.
- [ ] **Remote operator on the air.** Talk from `/app/` on a phone and on a computer
      over private HTTPS, and listen on the link, and on a second receiver that only
      the answer is transmitted ([`TODO.md`](../TODO.md)).
- [ ] **HDMI.** On a unit with the console, press a key on the local keyboard, and
      watch a cold boot from power-off through the logo to the console, on each
      Raspberry Pi model an image with the console is built for.
- [ ] **Restore radio defaults on hardware.** On a matching unit, apply, then
      check the read-back and the levels after a restart. On a new card of a
      matching unit, check that both are there after the first start. On a non-matching
      unit, check that the button stays disabled with its reason.
- [ ] **RF.** Transmit deviation and RF power have not been part of a release
      check. On the test unit, a remote receiver gave about 2.36 kHz peak at
      −0.5 dB; an SDR cross-check then measured the test tone at −1.0 dB and, by a
      straight line to full scale with CTCSS, 2350–2377 Hz peak
      ([`API.md` §11.1](API.md#111-restore-radio-defaults)). Full-scale deviation
      itself, RF power and other units of the model are still unmeasured. The
      line-out driver was measured on one unit, with tones of −12 dBFS only
      ([`ARCHITECTURE.md`](ARCHITECTURE.md#the-output-level-of-the-tlv320aic3204-levelsc)).
      Voice was heard to be overdriven at +12 dB: measure from which step above
      0 dB on it is.
- [ ] **Software CTCSS with the module flat.** While a tone is in use the module is
      told `SETFILTER=1,1,1` and the daemon does the emphasis
      ([`ARCHITECTURE.md`](ARCHITECTURE.md#the-voice-while-software-ctcss-is-in-use-emphasisc)).
      On a unit, check the log for `filters emphasis=off highpass=off lowpass=off`;
      capture a station's tone and voice before and after and compare their levels;
      set the input level again; measure the deviation of the 1 kHz test tone and of
      the CTCSS tone; listen on the air and on a link; and see that the module still
      passes the audio flat after a transmission.
- [ ] **Data under the voice.** A unit sends a [data frame](SUBAUDIO.md) at
      260 to 300 Hz unless `[subaudio] enable = false`. PortaRF decoded a frame sent
      on the air on 2026-12-25. Use an SDR to check the signal and measure its
      deviation. Decode a frame from a discriminator and from a speaker
      output. Check that handhelds with tone squelch on 250.3 Hz and on other tones
      open on their tone and on nothing else. Listen for it on a radio with no decoder.
- [ ] **A station's own frame on the receiver.** A unit reads
      [the frame a station sends about itself](SUBAUDIO.md#a-stations-own-frame) unless
      `[subaudio] input = false`. On 2026-12-26 the hotspot decoded frames PortaRF sent
      on the air. Still open: send one with software CTCSS in use and without; see it on
      the dashboard; check that it is not in what a link gets; and measure what the
      receiver takes of the processor.
- [ ] **An update on a unit.** On a card with the Update tab: apply a software update made
      for the images' system and restart; check that the new version runs, and that
      `update-back` and a restart bring the one from before. Take the power away while
      one is applied, a few times, and check that the unit comes up with the previous
      version. Do a system update and restart. See how long each takes on a Pi Zero 2 W.
- [ ] **Tailscale on a real tailnet.** The join and the private HTTPS route were
      tested against a stand-in control server only.
