# The SmartSPOT SD card image

A card that is written, put into a Raspberry Pi with the SmartSPOT hardware and
switched on. Nothing is installed or compiled on the first start, nothing asks
a question on a screen, nothing transmits before the owner has given a
callsign, and nobody can log in before the owner has added a key.

This directory holds the build (`build.sh`, `customize.sh`), the onboarding
that runs on the unit (`setup/`, `systemd/`, `etc/`), its tests (`tests/`) and
this manual. Where the design and parts of the code come from is in
[PROVENANCE.md](PROVENANCE.md).

**Version 1.1.0 is in preparation.** The owner approved release of all
five images without a prior boot. Board testing follows publication
([release decisions](release/DECISIONS.md)). The checks are described at
the end.

## What it is for

One image for each board and sound card. Each is made for exactly that pair
and starts the hotspot program only there (see *One board, one sound card*):

| image (`SMARTSPOT_TARGET`) | board | SmartSPOT board and its codec | sound card (ALSA id) | overlay |
|---|---|---|---|---|
| `pi4-ti` | Raspberry Pi 4 Model B | 5th generation, TI TLV320AIC3204 | `audiosensepi` | `smartspot-ti-aic3204` (this directory) |
| `pi5-ti` | Raspberry Pi 5 | 5th generation, TI TLV320AIC3204 | `audiosensepi` | `smartspot-ti-aic3204` |
| `pi4-wm8960` | Raspberry Pi 4 Model B | 4th generation and older, WM8960 | `wm8960soundcard` | `wm8960-soundcard` (the driver's) |
| `pi5-wm8960` | Raspberry Pi 5 | 4th generation and older, WM8960 | `wm8960soundcard` | `wm8960-soundcard` |
| `zero2w-wm8960` | Raspberry Pi Zero 2 W | 4th generation and older, WM8960 | `wm8960soundcard` | `wm8960-soundcard` |

Each image of version 1.1.0 has the software vocoder plugin (`-ambe`: DMR,
Fusion DN and D-STAR without a DV stick; [VOCODER-NOTICE.md](VOCODER-NOTICE.md));
there is no release image without it. Each also speaks its announcements
with pico2wave, in English (`pico2wave -l en-US`; the package
`libttspico-utils` is Debian non-free, [PROVENANCE.md](PROVENANCE.md)), and
has no Piper voice. A test build without any speech codec
(`SMARTSPOT_VOCODER=none`, named `…-nocodec`) can still be made when asked
for, for development; it is never a release. `targets.conf` is the table the
build, the checks and the unit read.

A TEST build can be given a voice for its announcements, when its owner asks
for it with `SMARTSPOT_VOICE=kristin SMARTSPOT_VOICE_DIR=<dir>`: Piper
2023.11.14-2 (the archive `bootstrap.sh` pins) in `/opt/piper`, and the
public-domain voice `en_US-kristin-medium`, whose three files (`.onnx`,
`.onnx.json`, `MODEL_CARD`) are given in that directory, each with the digest
of `pins.conf`; nothing of the voice is fetched. `[audio] tts_cmd` speaks with
them, and there is no pico2wave beside them. It is never a release
(`SMARTSPOT_RELEASE=1` refuses it) and is not for handing out: Piper's archive
brings espeak-ng (GPL-3.0-or-later) and its other parts without source or
licence texts. `image/verify … --voice kristin` checks it; any other voice
model, and Lessac, Amy or Ryan by name, fail every image.

An image with pico2wave (`SMARTSPOT_PICO=1`, Debian non-free) speaks its
announcements: `[audio] tts_cmd` stays empty, so smartspotd speaks with its own
command, `pico2wave -l en-US`. The build has it speak one phrase so, as the
daemon's user, and makes no image when it does not. No Piper and no voice model
are in it. Every image of a release is built so (`SMARTSPOT_RELEASE=1` has
pico2wave when nothing is said, and refuses `SMARTSPOT_PICO=0`); a TEST build
has it when asked for, and without it gives its announcements in Morse (CW).
`image/verify … --voice pico` checks it: the package, its en-US data, the
empty `tts_cmd` and the daemon's command; without `--voice pico` an image
with pico2wave fails.

| | |
|---|---|
| System | Raspberry Pi OS Lite, 64-bit (arm64), Debian 13 "Trixie"; the exact base image is pinned in `pins.conf` |
| Hardware | SA818 radio module on the serial port, and the board's codec as above |
| Kernels | the two in the base image (`rpi-v8` for the Pi 4 and Zero 2 W, `rpi-2712` for the Pi 5): the TI codec's drivers are the kernel's own; a WM8960 image builds the WM8960 driver for both |
| Other boards | Pi 400, Compute Modules, Pi 500 and Pi 3 have no release image, and an image does not start the hotspot program there |

`SMARTSPOT_TARGET=legacy` (the default of `build.sh`, for compatibility) still
builds the earlier image: the WM8960 overlay on every board, no board check,
never a release.

## Building

```
image/build.sh
```

That builds the legacy image, the default. The five images of version 1.1.0
are built with `SMARTSPOT_TARGET=<target> SMARTSPOT_VOCODER=mbelib-neo
SMARTSPOT_PICO=1`; what each of them is and carries (each also speaks with
pico2wave, en-US):

| image (release name; a test build is `smartspot-TEST-<version>-…`) | board | sound card | vocoder plugin (AMBE+2, AMBE) | its notices, in `/usr/share/doc/smartspot/` |
|---|---|---|---|---|
| `smartspot-1.1.0-pi4-ti-ambe` | Pi 4 Model B | TI TLV320AIC3204 | yes: mbelib-neo v2.6.15 with pffft-neo | `IMAGE-NOTICE.md`, `VOCODER-NOTICE.md`, `vocoder-LICENSES/` (six files) |
| `smartspot-1.1.0-pi5-ti-ambe` | Pi 5 | TI TLV320AIC3204 | yes, as above | `IMAGE-NOTICE.md`, `VOCODER-NOTICE.md`, `vocoder-LICENSES/` |
| `smartspot-1.1.0-pi4-wm8960-ambe` | Pi 4 Model B | WM8960 | yes, as above | `IMAGE-NOTICE.md`, `VOCODER-NOTICE.md`, `vocoder-LICENSES/` |
| `smartspot-1.1.0-pi5-wm8960-ambe` | Pi 5 | WM8960 | yes, as above | `IMAGE-NOTICE.md`, `VOCODER-NOTICE.md`, `vocoder-LICENSES/` |
| `smartspot-1.1.0-zero2w-wm8960-ambe` | Pi Zero 2 W | WM8960 | yes, as above | `IMAGE-NOTICE.md`, `VOCODER-NOTICE.md`, `vocoder-LICENSES/` |

Every image also has the package list and the licences of the onboarding
(`packages.txt`, `LICENSES/`) there, and the source that goes with it is
written beside it (`….sources/`, and the bundle of *release/README.md*). In
every image, the same: **the HDMI console and the boot logo are switched on**
(their units are enabled, and Plymouth with the logo is in both of the files a
unit starts from, `initramfs8` for a Pi 4 or Zero 2 W and `initramfs_2712` for a Pi 5: *A
screen and a keyboard at the unit*), and `vc4.force_hotplug=1` is on the
kernel's command line. `verify` looks at all of that in the finished image and
not at its sources. No image is a release until
[release/README.md](release/README.md) says so; none has been started on its
board yet.

No root. The script starts itself again inside a rootless `podman` container
and does everything there with plain files: the root filesystem of the base
image is copied out into a directory, changed there, and made into a new ext4
filesystem with `mke2fs -d` (same name, UUID and features); the firmware
partition is unpacked and packed with `mtools`, arm64 programs run through `qemu-user`. Nothing is mounted on the
machine and no network setting of the machine is touched. The header of
`build.sh` lists what the machine needs and every setting.

It writes to `image/out/` (or `SMARTSPOT_OUT`):

| file | |
|---|---|
| `NAME.img.xz` | the image |
| `….img.xz.sha256` | its SHA-256 |
| `….manifest.txt` | what went in: the pins, the settings, the target, the vocoder, the digests |
| `….packages.txt` | every Debian package in it, with its version |
| `….inventory.json` | every package with its source package and source version, and the archive it came from |
| `….sources/` | the source of what the build compiled itself (SmartSPOT; in a WM8960 image the WM8960 driver, as fetched and as built; in an `-ambe` image the vocoder's two trees) and `RECIPE.txt` |

NAME is `smartspot-TEST-<version>-<target>-ambe` for a test build (`-nocodec`
for one without the plugin, made only when asked for),
`smartspot-1.1.0-<target>-ambe` only for a release build
(`SMARTSPOT_RELEASE=1`, from the tagged commit; [release/README.md](release/README.md)),
and `smartspot-<version>-rpi-arm64` for the legacy image. `image/build.sh --plan`
says what a set of settings would build, without building.

```
SMARTSPOT_TARGET=pi5-ti SMARTSPOT_VOCODER=mbelib-neo SMARTSPOT_PICO=1 image/build.sh
image/release/verify-built image/out/smartspot-TEST-<version>-pi5-ti-ambe.img.xz
image/release/bundle image/out/smartspot-TEST-<version>-pi5-ti-ambe.img.xz
```

`release/verify-built` runs `image/verify` with what the image's manifest
says it was built as (`--target pi5-ti --vocoder mbelib-neo --plugin-sha256
<the plugin's digest> --ti-output-max 139 --voice pico` here);
`release/plan-all` prints the names of the five images and checks the
settings `build.sh` has to refuse (a release without the plugin and one
without pico2wave among them), without building anything.

`verify` opens the finished image read-only (again in the container, without
root) and looks at what is really in it: no SSH host keys, no `authorized_keys`,
no saved network, no Tailscale state, no setup secret, no private key of any
kind, no voice model (but exactly the pinned one of an image built with
`SMARTSPOT_VOICE=kristin`), no speech codec unless the image asked for the vocoder
plugin (and then exactly the one of its manifest, with its notice), every
password locked, SSH and Tailscale off, the callsign still `N0CALL`, the
partition table and the first-boot settings intact; and for an image of the
table above: its overlay under its board's filter only, the overlay's bytes as
pinned, what the overlay says (the codec's address, clock, reset line,
routes), that it fits every device tree of that board on the card, the sound
card's set-up and the gate. It prints one line per check and fails if one does
not hold. `release/bundle` puts everything that has to go with the image next
to it and checks that it is all there: [release/README.md](release/README.md).

What is fetched is pinned and checked (`pins.conf`): the base image by its
SHA-256, the sound card's driver by its git commit, both overlays by the
SHA-256 of what the image's own `dtc` makes of their source, the vocoder's
two trees by commit and by the digest of every file compiled, Tailscale's
archive key by its SHA-256. Debian packages are whatever the archives hold on the day of the
build; apt checks them against the keys in the base image and their versions
go into the packages file. A build is therefore not bit-for-bit repeatable;
the manifest says exactly what one build contains.

### The image for everybody, and the other one

`build.sh` builds the image for everybody: **nobody has access to it**. There is
no key in it and no password works.

An image that lets its maker in from the first boot has to be asked for, twice:
`SMARTSPOT_PROFILE=dev` and `SMARTSPOT_DEV_AUTHORIZED_KEYS=<file with public
keys>`. Its file name ends in `-DEV`, its manifest and its console say what it
is, and `verify` refuses it unless told `--profile dev`. It is for the bench of
whoever built it, never for handing out. Giving keys without asking for the
profile stops the build.

### One board, one sound card

An image of the table above carries `/etc/smartspot-image/hardware`: the
board, the codec, the sound card and the overlay it was made for. Its
`config.txt` loads the overlay under `[pi4]`, `[pi5]` or `[pi02]`. The Zero 2 W
image also uses `[board-type=0x12]` because Compute Module 0 reads `[pi02]`
too ([model filters](https://www.raspberrypi.com/documentation/computers/config_txt.html#model-filters)).
At every start `smartspot-audio-gate`, a second condition of
`smartspotd.service`, lets the hotspot program start only when

- the board's device tree says it is one of the image's
  (`raspberrypi,4-model-b`, `raspberrypi,5-model-b`, `raspberrypi,5-model-b-d0`
  or `raspberrypi,model-zero-2-w`). The Zero 2 W and Pi 3 share
  `brcm,bcm2837`, so that string alone cannot identify the board.
- the image's sound card is there, by its ALSA id (it waits up to 15 seconds
  for it);
- on a TI image, `smartspot-ti-audio.service` passed in this boot, on that card;
- `[audio] alsa_device` opens that card (`plughw:CARD=<id>`, as the image
  writes it).

Otherwise the program is not started, and nothing transmits. The setup pages
and the network go on as always, and the reason is in
`journalctl -u smartspotd`, once. An image does not find out which board is
fitted: writing the image of that board and codec is the choice, and a card
with the wrong image says so instead of trying.

The TI images write `ti_output_max = 139` into `[audio]`. The hotspot program
reads it and no longer goes by it: the transmit level is `ti_lo_gain`, the gain
of the codec's line-out driver. A hotspot program from before that needs it: with
less than 125 there it does not start on the `ti_output = 125` that the radio
defaults of the 5th-generation board write. `SMARTSPOT_TI_OUTPUT_MAX` changes it;
less than 125 stops the build.

## Writing the card

Any tool that writes an `.img.xz` (Raspberry Pi Imager: "Use custom";
`xz -dc … | sudo dd of=/dev/sdX bs=4M conv=fsync`). The first start grows the
filesystem to the whole card, as Raspberry Pi OS does.

Raspberry Pi Imager's own settings (host name, user, key, Wi-Fi) still work:
cloud-init is left as the base image has it. Two things differ from stock: SSH
takes keys only, never a password, and a Wi-Fi network given there is kept by
this unit even while it cannot be joined.

## What the unit does when it starts

**Ethernet first.** The unit wants a normal network: a cable that gives it an
address, or a Wi-Fi network it knows. Only when neither happens does it start a
Wi-Fi network of its own for the setup, and that one goes away again as soon as
a normal network is there.

| state | |
|---|---|
| `boot` | just started; NetworkManager gets time to bring a network up by itself: 45 s, 15 s when there is no cable and no known Wi-Fi network, never more than 90 s |
| `online` | a usable network (an address that is not just link-local). No setup network |
| `holding` | the network went away; it gets 120 s to come back |
| `setup` | the setup network and the setup pages are up |
| `joining` | the owner gave a Wi-Fi network: the setup network is down while that is tried (one radio does one thing), 60 s at most |
| `retrying` | the same, by itself: a known network is tried again after 2, 5, 10, 20, then every 30 minutes |
| `offline` | no network and no way to offer one (no Wi-Fi radio, or `setup_ap = no`) |

A cable with a link but no address (a switch without DHCP) counts as no
network, and the setup pages say so. A cable that gets its address later ends
the setup network within about 10 seconds. A retry does not interrupt somebody
who is using the setup pages (it waits, 15 minutes at most), and one that finds
nothing to join is over in seconds. The times are in
`/etc/smartspot-setup/setup.conf`.

A network that was given on the setup pages and could not be joined is not
kept (unless "keep it" was ticked): a typing mistake does not stay behind. A
network that has worked once is never removed by the unit, whatever happens.

## Finding a unit that has no screen

1. **On a cable**, it asks for an address and announces itself under a name
   of its own, `smartspot-xxxx.local` (mDNS; *The unit's name* below). Open
   `http://smartspot-xxxx.local/` (or `http://` and the address the router
   gave it; the router's list of devices shows the name too): the setup pages
   are there, on port 80, behind the setup code of this unit (see *The setup
   pages on your own network* below). No SSH, no radio and no Wi-Fi are needed
   for that.
2. **Without a network**, about a minute after power-on it starts the Wi-Fi
   network `SmartSPOT-Setup-XXXX` (the last four characters of the board's
   serial number). Its passphrase is in the file `SMARTSPOT-ACCESS.txt` on the
   small partition of the SD card that every computer shows: start the unit
   once, take the card out, read the file. Join that network and a phone or
   laptop opens the setup pages by itself; otherwise `http://192.168.249.1/`.
3. **Before the first start**, put a file `smartspot-setup.txt` on that same
   partition (`smartspot-setup.example.txt` there is the template): a Wi-Fi
   network, an SSH key, the callsign, a host name, a passphrase of your own for
   the setup network, a setup code of your own. The unit takes the settings
   over when it starts, takes the file away and leaves
   `smartspot-setup.done.txt`, which says what was done with each line,
   without the passphrases. **Without a screen this is the way to know the
   setup code (and the name) from the very first start**: then the card never
   has to come out of a running unit to read them.
4. **Raspberry Pi Imager**, as above.

A screen on HDMI shows the same hints above the login prompt, with the unit's
name and its setup code: the easiest way to read them.

### A screen and a keyboard at the unit

Switched on in every image: `customize.sh` installs and enables the units that
start it (`smartspot-hdmi.service`, `smartspot-hdmi-access.socket` with
`smartspot-hdmi-access@.service`, in `image/systemd/`), Plymouth with the boot
logo (`image/plymouth/`), and the login prompt on the first console, which is
the way back when the screen's program does not come. The four images
`ed841c6-r100ambe-a1` had the programs and nothing that started them: a screen
there kept the last message of the start. `verify` fails such an image. How it
looks on a real monitor, on each board, is still to be seen.

With a monitor on HDMI and a USB keyboard the unit shows itself, on a console
of its own (the seventh: **Alt+F7** leads there, **Alt+F1** to **Alt+F6** to
the others, which stay as they are; nothing about a login prompt is changed).
It is a small program that draws with characters on the kernel's own console:
no browser, nothing graphical to install. The kernel finds the display, so a
monitor that is plugged in, switched on or woken up long after the unit has
started simply shows the picture, a moment later. Without a display the
program draws nothing and asks nobody anything; nothing waits for a display
when the unit starts, and sound never goes to HDMI.

**Which HDMI socket.** Some monitors tell the kernel nothing while they are
asleep, or behind a switch; a unit that starts then has no display, and stays
without one until the plug is pulled and put back. So every image has one word
for this on the kernel's command line (`cmdline.txt` on the card's small
partition, at its end): `vc4.force_hotplug=1`. The first HDMI socket then
counts as connected whatever the monitor says, and the kernel asks the monitor
what it can show, as it does for any other: no mode is set, and none is forced.
`customize.sh` puts the word there, with `smartspot-bootline hotplug`
(`image/setup/smartspot_setup/bootline.py`), the same for every image whatever
its sound card. On a Pi 4 or 5 the first socket is the one next to the power
socket (HDMI0); a Pi Zero 2 W or 3 has only that one.

- A monitor on the **second** socket of a Pi 4 or 5 is found as before: when
  it says that it is there. For one that does not, change the word by hand on
  any computer: `vc4.force_hotplug=2` is the second socket, `=3` both.
- `vc4.force_hotplug=0` is a unit that goes by the monitor alone.
- A line that says something on this already is never changed by SmartSPOT,
  and the word is never there twice.
- On a unit that was made before:
  `sudo /usr/local/lib/smartspot-setup/bin/smartspot-bootline hotplug /boot/firmware/cmdline.txt`
  (`show` in place of `hotplug` only says what is there). It counts from the
  next start of the unit; nothing is started again by it.

- **While the unit starts**: the SmartSPOT logo of the dashboard above the
  RF.Guru wordmark, in the middle of the screen (`image/plymouth/smartspot/`, a
  Plymouth theme; `image/plymouth/make-logo.py` draws the badge from the page's
  own logo, `image/plymouth/compose-lockup.py` puts it above the wordmark
  `image/plymouth/rfguru-wordmark.png` into the one picture, `logo.png`, as
  `image/PROVENANCE.md` tells; `image/plymouth/smartspot-kms` has a Raspberry
  Pi 4 or 5 show it early).
  It stays until there is something to show: the dashboard on a unit that
  runs, the setup information at once on one that has no callsign, and
  whatever there is after 15 seconds. The logo is shown by Debian's
  Plymouth (pinned in `pins.conf`), from the initramfs, and by four words on
  the kernel's command line, which make the start quiet as well. Every image
  has them; on a unit
  `sudo /usr/local/lib/smartspot-setup/bin/smartspot-bootline splash /boot/firmware/cmdline.txt`
  adds `quiet splash plymouth.ignore-serial-consoles logo.nologo`, each only
  when it is not there, and changes nothing else in the line; `nosplash` in
  the place of `splash` takes them out again, which is the way back to a start
  with its messages. Nothing is lost while it is quiet: the messages are in
  the journal (`journalctl -b`).
- **When the screen stays dark or stays at the logo**, and the pages cannot be
  reached either: put the card in another computer and open `cmdline.txt` on
  its small partition. Take out `quiet` and `splash` and put
  `plymouth.enable=0` at the end, all on the one line: the next start shows its
  messages, and at the end of them the login prompt with the unit's name.
  Nothing else in the line may be changed (the first start needs `root=` and
  `resize`). `systemd.mask=smartspot-hdmi.service` at the end leaves the
  screen's program out as well. **Alt+F1** on a keyboard at the unit leads to
  the login prompt at any time.
- **While there is no dashboard** (no callsign yet, the hotspot program not
  running or not answering): the unit's name, `http://smartspot-xxxx.local/`
  and its addresses, the state of its network, the setup network when it is
  up, else what its Wi-Fi does (the network it has joined and the address there,
  the one it is joining, not connected, no radio; never the passphrase of a
  network it has joined), and why there is no dashboard, in the words of the pages. Below that,
  *Setup access*: on a unit that **nobody has set up yet**, whether it has a
  network or not, the setup code and
  the passphrase of the setup network, as in `SMARTSPOT-ACCESS.txt`; on every
  other unit, and whenever that cannot be told for sure, only where the code
  is (that file, or `sudo smartspot-helper setup-code`). The code is written
  to the display by a second, small program that can write to that one console
  and nowhere else; the program that draws the screen never has it, and it is
  in no log, no file and no answer.
- **The dashboard**, by itself as soon as the hotspot program answers, and
  again after it was started anew: in the top line the unit's name right beside
  SmartSPOT, then the callsign; on the left what is on the air (state,
  S-meter, who talks, the audio meter with its spectrum while there is a
  carrier or an over) and the Buttons; on the right all links and Activity.
  It is the Monitor's read model, what anybody on the unit's network may see
  without signing in. The Buttons are the owner's own, read from the setup
  service only while the keys are on (below).

| key | |
|---|---|
| `R` | read everything again |
| `Enter` | all links, or only the active one |
| `←` `→` | move to another Button |
| `Space` | select the Button the cursor is on |
| `P` `L` `E` | Park, Lock, Exclusive |
| `I` `V` `M` | Speak IP, Version, Monitor list |

**The keyboard at the unit needs no setup code.** Who sits at the unit's own
screen has the unit in their hands, as with the buttons on a radio: the Buttons
are shown and the keys work as soon as the dashboard is there. That holds for
this one keyboard and for nothing else. A browser signs in with the setup code
as before, on every network, and what it gets without signing in is what it
got; SSH, the setup pages and a card that nobody has set up yet are as they
were. The screen's program never asks for the setup code and is never given
it: there is nothing to sign in to, and nothing to sign out of.

`R` and `Enter` only change the picture. The other keys work the hotspot, and
are **on** only while all of this holds (the top line says `keys on` or
`keys off`, the Buttons panel says why they are off, and so does
`/run/smartspot-hdmi/status.json`):

- the program runs on one of the kernel's own consoles (the seventh), not on a
  terminal of somebody who is logged in from elsewhere;
- that console is the one in front, which is where the kernel sends what is
  typed: after **Alt+F1** to **Alt+F6** the keys are off, and so is the picture;
- a monitor has told the unit what it is. The first HDMI socket counts as
  connected with nothing plugged in (*Which HDMI socket*, above), so that is
  not enough: the keys go by what the monitor says of itself (its EDID). A
  unit without a monitor has no keys, and a monitor that says nothing of
  itself gets the picture and no keys;
- the dashboard is shown, and is of now: not the setup information, and not
  while the hotspot program does not answer.

When one of these stops holding, the keys go off and the connection they use
is closed: at once when the dashboard goes or stops answering, within a second
for another console or the monitor, and in any case before the next key does
anything (a key that works the hotspot looks at the console and the display
once more, at that moment). When all hold again the keys come on by
themselves. Nothing is done when they come on, and nothing that was pressed in
between is done later: a key asks the hotspot program once, when it is
pressed, or not at all.

What the keys can ask is the list above, and no more: there is no key for the
transmitter (no PTT, no tone), none that changes a setting or a Button, none
that restarts the unit or switches it off, and nothing can be typed in. `I`,
`V` and `M` have the unit say something on its frequency, as the same buttons
of the dashboard page do. A key counts when it was pressed alone: with Shift,
Ctrl or Alt held it does nothing, and a key that is held down does its thing
once. Nothing is ever selected or said by itself.

What the kernel cannot tell, this cannot tell either: a monitor that is
switched off with its own button, or one that left a socket that counts as
connected whatever is plugged in, still looks as if it were there. Then the
keys stay on with nobody looking; they still do only what is in the list.

*Manual ID* is no longer among the buttons of the dashboard page, and not on
this screen either. The radio still has it (`#0#`, see
[`docs/API.md` §10](../docs/API.md#10-dtmf-on-the-air)).

### The unit's name

An image built without `SMARTSPOT_HOSTNAME` (the default) is called
`smartspot`, and every card of it makes a name of its own at its first start,
before the network, mDNS and the setup pages are up:
`smartspot-` and four small letters or digits (`smartspot-k3x9`), drawn from
the system's random source (`smartspot-hostname.service`,
`setup/smartspot_setup/unitname.py`). Nothing of the board, its serial number,
network address or machine identity, and nothing of the image goes into it,
and it is made once: from then on it is the unit's name at every start, in
`/etc/hostname`, `/etc/hosts`, the kernel, mDNS, the setup pages, the screen
and `SMARTSPOT-ACCESS.txt` alike. It changes only when somebody changes it:
on the System page (*Hostname*, below), with `hostname =` in
`smartspot-setup.txt`, or by hand. Four characters are 1 679 616 names: two
units with the same one on one network are unlikely, not impossible. mDNS then
calls the second one `smartspot-xxxx-2.local`, which its pages answer to as
well; its address always works, and either unit can be given another name.
`SMARTSPOT_HOSTNAME=name` at the build gives every card that one name, as
before.

### The setup network

- **No shared secret.** The passphrase is made by each unit at its first start
  (`xxxx-xxxx-xxxx`, about 59 bits from the system's random source). It is not
  in the image, and no two units have the same one. WPA2 with AES; the name
  holds nothing secret.
- **Who can read it:** whoever holds the SD card, and root on the unit
  (`sudo smartspot-helper setup-show`). The boot partition is mounted for root
  only. A passphrase of your own: `setup-passphrase`, the setup pages, or the
  settings file.
- **It leads nowhere.** It is not shared, not routed and not bridged: what
  joins it reaches the setup pages and nothing behind them, even while a cable
  is plugged in. A packet filter of its own allows DHCP, DNS, the setup pages
  (port 80) and SSH (keys only; `ap_ssh = no` closes it) from that network, and
  drops everything that would pass through. The other way round too: the
  setup address answers nobody who comes in over the cable. When the filter
  cannot be loaded, the setup network is not started.
- **Its pages are only there, and open to who is there.** They listen on the
  setup network's address, tied to its interface. Who has joined the setup
  network has this unit's passphrase, and is asked for nothing else. (The
  pages on the cable or on a Wi-Fi network the unit has joined are another
  service, and ask for the setup code: below.) They run as a user that owns
  nothing, in a sandbox, and can only ask the controller for the things on
  the page. A form counts only with the token of the page it came from and
  only when sent to the unit's own address.
- **Passphrases are not shown, logged or passed as arguments.** A Wi-Fi
  passphrase goes from the form into NetworkManager's key file (root only) and
  nowhere else; the pages never show one back. When joining fails the page
  says why ("the passphrase was not accepted", "the network is not in range",
  "joined, but got no address").
- **It goes away.** Ten seconds after a normal network is usable the setup
  network, its DHCP/DNS, the pages and the packet filter are gone, also when
  the controller stops or is restarted.
- `setup_ap = no` (setup.conf, the settings file, or
  `smartspot-helper setup-ap off`): the unit never starts one.

Until a country is set the setup network uses channel 6 of 2.4 GHz, which every
country allows. Give the country on the setup pages (or `wifi_country`,
`smartspot-helper wifi-country`) before joining a network.

### The setup pages on your own network

Whenever the unit is on a normal network (a cable that gave it an address, or
a Wi-Fi network it has joined) the same pages are on **port 80**:
`http://smartspot-xxxx.local/`, or `http://` and the unit's address (the settings
themselves at `/setup/`; `/` leads there, or to the dashboard once that can be
shown: "One address for the dashboard and the setup pages" below). They are there
from the first start, before anything is set up, and they stay: come back any
time to change what was set. They do not need the hotspot program: when that
cannot start (no callsign yet, no radio board, a mistake in its
configuration) the pages are there all the same and say so.

- **What is on them:** the Wi-Fi network to join and the country, the
  callsign, SSH public keys (adding the first one switches SSH on, keys only),
  the passphrase of the setup network, the setup code itself, all the settings
  as one file (*Backup and restore*, below), and at the
  bottom Reboot, Halt and Shut down (below). The rest of the
  hotspot's configuration is not there: that is
  `/etc/smartspotd/smartspotd.conf` (SSH), or the dashboard, which is behind
  the same sign-in (below).
- **The setup code.** Every unit makes its own at its first start
  (`xxxx-xxxx-xxxx`, about 59 bits), different from the passphrase of its
  setup network; none is in the image and no code works on two units. Where
  it is: above the login prompt of a screen on HDMI (the easiest); in
  `SMARTSPOT-ACCESS.txt` on the small partition of the SD card, to be read
  once the unit has been **shut down** (*Shut down… before signing in*, below:
  on a card that nobody has set up yet it needs no code; never take the card
  out of a unit that runs); and
  `sudo smartspot-helper setup-code` for somebody logged in. A code of your
  own: on the pages, `setup-code --set`, or `setup_code` in the settings
  file before the first start (without a screen, the way to know it from the
  start); `setup-code --new` makes a fresh one.
- **Before signing in** the page says how to sign in and nothing about the
  unit: no callsign, no networks, no keys. (On a card that nobody has set up
  yet it says that much: there Shut down… needs no code.)
- **This unit**, on the System page of who is signed in (and on the setup
  network's own page), says which interfaces the unit has and what each is
  on: Cable (Ethernet) with its link (speed and duplex when the driver says
  them), Wi-Fi with the name of the network it is associated with (what is in
  the air, not the name of a saved profile) and its signal, the IPv4 and IPv6
  addresses of each, marked local network, link-local, unique local or
  global, and which of them is the way out (the default route of the lowest
  metric; when two are as good, or there is none, it says so). All of it is
  what NetworkManager already has: nothing is scanned for it and nothing is
  changed, and none of it is in the log, the dashboard or its Monitor. The
  tailnet is not among them: it has its own section.
- **Signing in** gives the browser a session (a cookie that scripts cannot
  read and other sites cannot send), which ends after 30 minutes without a
  page, after 12 hours in any case, when the unit restarts, and for everybody
  else when the code is changed. A form counts only from a signed-in session,
  with the token of its page, sent to one of the unit's own names from a page
  of that same name. A wrong code is answered, at most five in a row from one
  address and then one every ten seconds; the unit as a whole compares no
  more than one every two seconds.
- **Only your own local network.** This is plain HTTP, without encryption:
  whoever can listen on the network can read what is typed, the setup code
  included. So the pages listen only on private addresses (10/8, 172.16/12,
  192.168/16; IPv6 only link-local and fc00::/7) of a cable or Wi-Fi
  interface that NetworkManager has connected, each socket tied to its
  interface, and they answer only a machine in the same local network as
  that address. Not on a VPN interface (Tailscale), not on a public address,
  not for a connection that came through a router or a forwarded port, not
  for a program on the unit itself, and not under a name that is not the
  unit's. Addresses that come and go (DHCP) are followed within seconds. Use
  them on a network you trust; do not put a proxy in front of them.
- **Off:** `lan_portal = no` in `/etc/smartspot-setup/setup.conf`. Then the
  pages are on the setup network only, as before.

### Hostname

On the System page of who is signed in: the unit's name on the local network
(`name.local`, with its addresses) and, apart from it, its name on the tailnet
when it has joined one. A new local name is one DNS label: a to z, 0 to 9 and
`-`, up to 63, not starting or ending with `-` (`.local` is added by itself).
It counts at once, without a restart: `/etc/hosts` (other names on the line of
127.0.1.1 stay), `/etc/hostname`, the kernel (through systemd-hostnamed, so
NetworkManager hears of it), what mDNS announces (Avahi's own interface; when
Avahi does not answer, from its next start, and the page says so), the names
the pages answer to, the screen and `SMARTSPOT-ACCESS.txt`. Each step is read
back; when one does not take, what was there is put back and the page says
that nothing was changed. The page then shows the new address and the unit's
IP addresses; the browser does not take the sign-in along to another name, so
there you sign in once more. The old name is not answered any more.

Nothing else changes: the callsign, the radio, the setup code, the networks,
SSH, the sessions of the HTTPS frontend, and the unit's name on a tailnet. That
last one takes a step of its own. tailscaled tells the tailnet the unit's
hostname when it starts (not while it runs), unless Tailscale was given a name
of its own for the unit, and the tailnet names the unit after it when it is new
(the admin console's "Auto-generate from OS hostname", unless an admin named the
unit there). A unit that joined *without* a name for Tailscale would therefore be
renamed on its tailnet at its next start, and its private HTTPS, which is for
the old name, would stop. So before the new local name, such a unit's Tailscale
is given the name it has now as its own (`tailscale set --hostname=<that name>`):
on the tailnet nothing changes, now or after a restart, and the page says so.
Nothing else of Tailscale is touched: no login, no `up`, no Serve. A unit whose
Tailscale is off but still has its place on a tailnet (Disconnect) gets the same,
with tailscaled running for the moment it takes, as for a leave. The name is not
changed at all, and the page says why, while a Tailscale join or a leave is under
way, when tailscaled failed or does not answer, when its settings cannot be read,
or when that `set` does not take. (Seen with the card's Tailscale 1.106.4 and a
stand-in control server, in containers; that stand-in is not part of this
repository.)

### Backup and restore

On the System page of who is signed in, above Power: all the settings of the
unit as one file, and back from it. It is there for a new SD card, for a second
unit, and for the day a change was the wrong one.

- **In the file** is what is set on the System page (the hostname, the Wi-Fi
  networks given there and the country, the callsign, the SSH keys, the
  passphrase of the setup network, the setup code) and on the dashboard under
  Links, Radio, CTCSS and Buttons: the whole configuration of the hotspot
  (`smartspotd.conf`), the buttons, the address lookup, and the receive level
  that `#09#` found. **The passwords are in it, and anybody can read them
  there**: without them a restore could not bring the unit back. It travels as
  the pages do: unencrypted on your own network, encrypted through private
  HTTPS.
- **Not in it** are logs, the installed software and the operating system, the
  certificates of the reflectors (a new card asks for new ones, which the
  reflector's sysop signs), and Tailscale, private HTTPS included: with its node
  keys (`/var/lib/tailscale`) another unit would pass for this one. Nor is what
  no page sets (`setup.conf`, the name of the setup network and whether it is
  switched off), or what is muted or locked just now. A Wi-Fi network that was
  set up another way (Raspberry Pi Imager, `nmcli`) or changed by hand since is
  not in it either, nor is an SSH key that these pages would not take (one with
  options before it): a restore leaves those alone.
- **The file** is text, `<hostname>-settings-<date>.txt`, of 512 KiB at most. Its
  first line is `SmartSPOT settings backup, format 1`; the rest is one JSON
  object with the settings by name. It says what they are and never where they
  go, and a file with anything else in it is refused.
- **What stays the unit's own**, whatever the file says, are the lines of
  `smartspotd.conf` about its hardware and software: the sound card and the
  ceiling of the transmit level (`ti_output_max`), the GPIO lines, the radio's
  serial port with its PTT and squelch lines, a DV stick, the vocoder, the
  voice, the list of DMR ids, and the hotspot program's control port with its
  login. So a file can be restored on another board, and it cannot name a
  program for the unit to run. The Wi-Fi network that the unit is on stays as
  well: without it nobody could reach it. A country or a hostname that the
  file does not have stays as it is.
- **Restore… only asks.** The file is looked through first, and the hotspot
  program is asked whether it would start with that configuration; when
  something is not right, the page says so and nothing is changed. Then a page of
  its own says which settings change (never to what), and asks. The question is
  open for five minutes and its Yes counts once, as under Power.
- **The settings from before are kept**, one generation of them, for root only
  (`/var/lib/smartspot-setup/settings-before.txt`): *Put the settings from before
  back…*, in the same section, is a restore of those. When a step of a restore
  fails, what was there is put back and the page says why (and what could not be
  put back, if there is any). When the power goes in the middle of one, the page
  says afterwards that it did not come to its end, and the settings from before
  are still there.
- **Nothing is restarted.** The hotspot program takes over what it can by itself,
  when nobody is talking; the section says how far that is, and when a restart is
  needed (Reboot under Power; or save the callsign, which starts only the hotspot
  program again).

### Shut down… before signing in

From the first start on, the page that asks for the setup code (on your own
network) and the setup network's own page have **Shut down…**: a unit that is
only being set up can be switched off in good order before it has a callsign,
and without anything else of the pages. Then the same question as below, for
Shut down only: open for a minute, its Yes counts once, a double click or a
Yes too late does nothing, and when somebody is talking or the radio is being
set, it says no. Reboot and Halt stay behind the sign-in. Not through an HTTPS
frontend.

- **A card that nobody has set up yet: no setup code.** Without a screen, the
  setup code of a card that was just written is only on that card
  (`SMARTSPOT-ACCESS.txt`), and a card does not come out of a unit that runs.
  So as long as nobody has set the unit up, Shut down… goes straight to the
  question with its Yes and its No: it asks for no code, signs nobody in, and
  opens nothing else. Only on the sign-in page of the unit's own network (from
  a machine on that same network: not through a router, the HTTPS frontend or
  Tailscale) and on the setup network's page. A request that says something
  passed it on (`Forwarded`, `X-Forwarded-…`, `Via`, `X-Real-IP`, Tailscale's
  headers) gets the page for the setup code instead: such a header only ever
  takes away.
- **Which card that is.** The image has one note for it,
  `/etc/smartspot-setup/factory-new`: root's, 0644, one line of text. Only the
  image build writes it; a unit brought up to date in place never had it, and
  anything else in its place (another text, owner or mode, a link, a second
  name) counts as no note.
- **When that is over, for good.** The setup service takes the note away and
  writes down why (`factory` in `/var/lib/smartspot-setup/state.json`) as soon
  as one of these holds: the setup code is given (signing in, or for Shut
  down…), or set, made new or shown with the helper; the hotspot program's
  configuration has a callsign (from a page, the helper or by hand), or cannot
  be read as the image's; an SSH key is added (whoever holds it may use sudo,
  and so read the code); anything else is changed through the setup service
  (the radio, links, buttons, the name, Tailscale, the setup network switched
  off, an HTTPS frontend); `smartspot-setup.txt` is on the boot partition (the
  note goes before anything of it is done), or that partition has
  `smartspot-setup.done.txt` or cannot be looked at; the setup service's state
  was found broken once. What the setup network's page does without the code
  and that gives nobody the code leaves the card as it was: a Wi-Fi network
  joined or forgotten, the setup network's passphrase, the country, a retry.
  Nothing opens it again: not signing out, a lost network, a stopped radio, a
  callsign taken away, a configuration gone missing, or a restart.
- **A Yes after a change counts no more.** Whatever asks the setup service to
  change something while the question is open (also a change that leaves the
  card new) makes that Yes do nothing, and the page says so: Shut down… once
  more asks again, or for the setup code once the unit has been set up. The
  setup service looks again right before the command, holding a lock that a
  setup from the boot partition waits for.
- **Once the unit has been set up** Shut down… asks for the setup code first,
  as before: who does not have it gets no further, and nothing else opens with
  it (it is no sign-in).

Take the power away, or the card out, only when the unit has shut down: wait
half a minute after the page said so. Then `SMARTSPOT-ACCESS.txt` on the card
has the setup code.

**Writing SMARTSPOT-ACCESS.txt does not switch the unit off** (the owner
asked). At its first start the unit writes that file, and again when its name or
its setup network changes, and goes on running: its setup network or its pages
stay there. Nothing in writing it runs a command, let alone `poweroff`. So to
read the card: Shut down… on the setup page (on a card that nobody has set up
yet: the question with its Yes and its No, and no code; once it has been set up:
the setup code first), wait half a minute after the Yes, then take the power away
and the card out. The file itself says this, in the same words. The sign-in
page says it too; through an HTTPS frontend, where Shut down… is never offered
before signing in, it says only that switching off is under Power on the
System page once signed in.

### Reboot, Halt and Shut down

At the bottom of the System page, for who is signed in there. All three are
about the whole unit: until it is back nobody can talk through it, and no page
of it answers. To start only the hotspot program again, save the callsign: the
unit stays on.

| | what is asked of the system | and then |
|---|---|---|
| **Reboot** | `systemctl reboot` | the unit starts again by itself, in a minute or two |
| **Halt** | `systemctl halt` | the system stops, in good order, and stays stopped; nothing asks for the power to go off |
| **Shut down** | `systemctl poweroff` | the system stops, in good order, and asks the board to switch its power off |

After Halt and Shut down the unit does not come back by itself: somebody has to
be at the unit, to take its power away and give it again. Whether the power
really goes off, and what still gets some, depends on the board.

- **A button only asks.** The question is on a page of its own, says what is
  going to happen, and is open for a minute. Only its Yes counts: once, for the
  one that was chosen, from the session that chose it, and not when it comes
  right behind the click before it (a double click). No, going back, loading a
  page again or leaving it does nothing.
- **Nobody is cut off.** Only the hotspot program can know that nobody is
  talking, so it is asked to close the channel first (`src/standby.h`). When
  somebody is talking, the hotspot is transmitting (a test tone too), or the
  radio is being set, tested or calibrated, it says no, and then nothing is done
  and nothing is kept for later: the page says why. Once the channel is closed no over begins,
  in either direction, until the unit is down. Should it not go down, the
  channel opens again by itself, after 75 seconds at most. What never ends is a
  no that never ends: a squelch that does not close, a gain that a calibration
  could not put back, a speech program that hangs. Then stop the hotspot program
  first (`systemctl stop smartspotd`): there is nobody to cut off any more.
- **When that cannot be known, it is not done.** A hotspot program that does not
  answer, is just being started or stopped, or is from before this and was not
  started again since an update, is never taken for a quiet one. One that is
  stopped is in nobody's way, nor is one that does not stay up.
- **First told, then done.** The page that says what happens is sent before it
  does, and gets a second to arrive: there may be nobody left to send it
  afterwards. When the browser has gone by then, nothing is done.
- **Once.** Nothing is tried again, and nothing is done because of what is
  written down: a unit that has started again stays up. How the last one went is
  on the System page ("Last time"); the last five are in `state.json`, and the
  journal of `smartspot-setup.service` has them too.
- **Only there.** On your own network, and through an HTTPS frontend when you
  have set one up (below). Not on the setup network, not for who is not signed
  in, and nothing else can be asked this way: the three
  commands are written out in `power.py`, and no part of them comes from a
  browser. The pages themselves still have no rights to do any of it; the setup
  service does it, which runs as root as it always did.
- The restart, reboot and poweroff that are asked for with DTMF and confirmed
  over the radio are something else, and are as they were.

### One address for the dashboard and the setup pages

`http://smartspot-xxxx.local/` (or `http://` and the unit's address) is the one
address to remember, on a cable and on a Wi-Fi network the unit has joined
alike. No SSH and no tunnel is needed for everyday use.

- **`/`** sends the browser on (a temporary redirect, looked at again every
  time): to **`/dashboard/`** when the dashboard can be shown, to **`/setup/`**
  when it cannot. "Can be shown" is more than a network or a callsign: a
  callsign is set, the hotspot program runs, its control port is on and on the
  unit itself (`[control] enabled = on`, `bind = 127.0.0.1:...`), and it
  answered just now.
- **`/setup/`** is the setup pages, always, whatever the hotspot program does.
  When the dashboard cannot be shown, they say why and what to do about it.
- **`/dashboard/`** is smartspotd's own dashboard (Dashboard), with a link back
  to the setup pages (System). When the hotspot program does not run or
  does not answer, it is a page that says so, with that link, and looks again
  every five seconds; it never sends the browser round in a circle. An open
  dashboard reconnects by itself when the program is back.
- **To look needs no sign-in.** Anybody on that local network who opens
  `/dashboard/` gets it to look at only: the callsign, the frequency, the mode
  (idle, receiving, transmitting), the selected talkgroup and link, the links
  and whether they are up, who is talking, the S-meter, how loud the sound is
  (the audio meter: below), and the last things
  that happened. Unless the configuration says `[subaudio] input = false`, also what a station
  on the radio says of itself while it talks: callsign, radio and power, and where it is when
  it sends that. There is nothing on it to click that does anything on the unit, and the
  unit takes no command from such a browser by any path: what it gets is
  `/dashboard/monitor`, an answer to a plain GET with a small read model the
  unit keeps itself, and `/dashboard/meter`, the same for the audio meter. For that the unit holds ONE connection of its own to the
  control port, however many people look and only while somebody does; on it
  the unit sends its handshake, an empty reply to the heartbeat and, while
  somebody looks at the audio meter, the one fixed question how loud it is, nothing
  else, and nothing a browser sent. Of what the hotspot program says there, a
  fixed list of fields is copied and the rest is dropped (not copied: its
  settings, the audio and DTMF settings, host names of links, log lines,
  spoken announcements, answers to commands). A page of another site cannot
  read it through a visitor's browser.
- **One sign-in for everything that changes something:** this unit's setup
  code, once, for `/setup/` and for the dashboard's controls alike ("Sign in"
  on the dashboard leads to the same one-box form and back). There is no second
  password: the hotspot program's own username/password form is not in the
  page the unit gives out, nothing is kept in the browser, and no login is
  sent to the hotspot program. Signing out or a session that has run out
  leaves the page to look at only; its controls are gone and the
  unit has closed their connection.
- **How the controls are passed on.** The dashboard's files are given out by the
  setup pages themselves. Its WebSocket (`/dashboard/ws`) is accepted only
  from a signed-in browser, for this unit's own name, from the dashboard's own
  page (`Origin`), and then connected to the control port on `127.0.0.1` with
  a request of the unit's own: no cookie, no header and no address of the
  browser reaches the hotspot program. Port 9999 itself is not reachable from
  any network and nothing else of it (the raw JSON protocol, pages) is passed
  on. Signing out, a new setup code, twelve hours, or the address going away
  cut an open dashboard off within about a second. While a dashboard is
  open its session is not ended for being quiet (it would otherwise go dark in
  the middle of an evening); closed, the usual half hour applies. At most
  eight dashboards at a time, four for one sign-in.
- **What a signed-in browser can do** is what the control port gives without
  its own login (docs/API.md): see the state, select and park talkgroups and
  links, lock, mute, modules and features; and the **Links**, **Buttons**, **Radio** and **Update** tabs (next
  points). What restarts or reconnects the hotspot program at a press, or changes
  its other settings, needs smartspotd's own login, which these pages neither ask
  for nor send: the dashboard's System tab, its "Log in" and "Re-enroll
  cert" are not shown here. Those are in `/etc/smartspotd/smartspotd.conf`
  and `systemctl` (SSH); the callsign, Wi-Fi and SSH keys are on `/setup/`.
- **The Links tab** is there for who is signed in with the setup code, with
  no second sign-in: the cards of the links (SvxLink, BrandMeister,
  AllStar, D-STAR, EchoLink, Fusion; ten of a kind at most),
  the slot map, sysop, location, position and locator of the node, and above
  the networks, under Settings, one number: the delay before returning to
  monitoring (`linger_sec` in `[node]`, 0 to 3600 seconds, 10 when the
  configuration does not say), for every link. It does not go through smartspotd: the page reads `/dashboard/links` and sends
  a change there as a form with the session's token; the setup pages hand it
  to the unit's controller (`links-get`, `links-set` on its
  socket, which takes them from the setup pages' user only), and
  `smartspot_setup/links.py` there reads and rewrites
  `/etc/smartspotd/smartspotd.conf`: only keys of those sections that it
  knows, each checked as smartspotd reads it, every other line (comments,
  keys it does not know, the control port's and the radio's settings) left
  byte for byte, a change of several keys written whole or not at all, and
  none that would newly keep smartspotd from starting. Keys, passphrases and
  passwords of links are never sent to a browser (the page learns only
  whether one is set); a new one can be typed, an empty box keeps the old,
  and none can be emptied from here. A reflector's certificate directory can
  only be one under `/var/lib/smartspotd/`. The unit's log names the keys
  that were changed, never their values. A guest's page has no Links tab and
  the unit refuses a guest both addresses (401, 403); the setup network has
  neither.
- **From saved to in use.** What is saved on the Links tab is taken over by the
  running hotspot by itself, without SSH and without loading the page again. The
  page says for the last save where it is: waiting, and for what; starting; in
  use; or not in use, and why. What is typed and not saved stays in its boxes.
  - The controller writes the configuration, and then a word it has not used
    before into `/etc/smartspotd/links.saved`. That is all it says to smartspotd.
  - The slot map and the delay before returning to monitoring
    change as it runs, some seconds after the save and without a break. Saves that follow each other are taken over together.
  - Everything else of a link, and of the node, needs a new start of smartspotd.
    It waits for that until nothing is going on, and nobody has talked or given a
    command for half a minute: no transmission in either direction, no call,
    announcement, echo test or auto-tune of the input level, no link that is just
    connecting, no chosen talkgroup that it will leave by itself. On a busy
    talkgroup that can take long. Then it ends by itself (exit status 75) and
    systemd starts it again (`smartspotd.service.d/15-links.conf`). The links are
    away for a few seconds, nothing is said on the air, and the talkgroup that was
    selected, with its lock, is selected again.
  - "In use" means that smartspotd has been up with that very save for twenty
    seconds. It does not mean that a network has let it in: a wrong key or
    callsign is not undone, and shows on the Control tab.
  - When smartspotd does not stay up with what was saved (three or four starts),
    the configuration from before comes back, once; when it does not stay up
    with that either, nothing more is tried. (Until then it is kept in
    `/var/lib/smartspot-setup/links-before.conf`, for root only.)
  - What it does not do: a smartspotd that somebody stopped is not started, and
    its start conditions (the callsign) count as always. When other settings than
    links (the radio, the sound) were changed in the file by hand as well, all of
    it waits for a restart by hand: a change of a link never puts those on the air.
    What is set on the Radio tab is no such change: the radio has it already.
  - Only what is saved here does this. A file that is edited by hand counts from
    the next start (`sudo systemctl restart smartspotd`), as before;
    `sudo smartspotd -C` says whether smartspotd starts with the file as it is,
    and touches nothing. To switch the taking over off altogether: remove
    `15-links.conf`, `sudo systemctl daemon-reload`, and restart smartspotd.
  - `journalctl -u smartspot-setup -u smartspotd` tells every step.
- **What the links had of their own and have no more**: aliases (`alias = …`; the Buttons tab has taken their place), and a
  `linger_sec` (nothing read it any more; the delay before returning to monitoring is the one of `[node]`). A unit that was
  set up before has such lines in `/etc/smartspotd/smartspotd.conf`. They are read by nothing, and the setup service takes them
  out when it starts (`smartspot_setup/retire.py`), each with the comment that belongs to it and nothing else; a button made from an
  alias becomes one to its number or station where that can be told for sure. The two files as they were are kept, for root only,
  in `/var/lib/smartspot-setup/retired-settings/`, in a directory of that time, with `what.json` that says what was done; the
  journal of `smartspot-setup` says it in a line.
- **The Buttons tab**, between Links and DTMF, is where who is signed in makes
  shortcuts: a title of their own (32 characters), one of the links that are set up, and the number of a talkgroup there
  (a module on D-STAR, a node on
  AllStar, a node or callsign on EchoLink, a DG-ID on Fusion). They stand on
  Control, above the links, 24 at most. A click on one is the
  same selection as a click in the list of links: it is announced as that is, and keys nothing else.
  Opening a page selects nothing, and neither does making a button.
  - A button is kept for its link **and** where that link went when it was saved, and for the number of the talkgroup. It never goes anywhere
    else by itself. Another name, digit or priority of the link
    changes nothing but what it shows. When the link goes to
    another reflector, is switched off, removed or left without a digit, the button stays, says why, and does
    nothing. Put back as it was, it works again; or open it under Buttons and save it as it has to be now.
    One that was made from an alias and could not be put right is such a one as well.
  - That is looked at twice: by the unit, in its configuration, whenever the page reads the
    buttons, and by the hotspot program, in what it is running on, at the click itself
    (docs/API.md, "Said for one link"). So a change that was saved and is not in use yet,
    or a page that has been open since before it, sends nobody elsewhere either.
  - They belong to the dashboard, not to the hotspot program: they are in
    `/var/lib/smartspot-setup/buttons.json` (root only), saving one leaves
    `smartspotd.conf` as it is and starts nothing again. The page reads and changes them at
    `/dashboard/buttons`, as the Links tab does its own (`buttons-get`, `buttons-put`, `buttons-remove` of the
    controller; `smartspot_setup/buttons.py`). A file that cannot be read is put aside as `buttons.json.unreadable` at
    the next save, not thrown away.
  - A guest's page has none of it, the unit refuses a guest the address (401, 403), and the setup
    network does not have it. Neither has the page that smartspotd gives out itself, or the DTMF codes.
- **The audio meter** on Control, under the S-meter, is on as long as Control
  is open: how loud it is (dBFS: how far the converter is driven; not RF power,
  not deviation) and where between 0 and 8 kHz. *Input* is what the
  receiver gives the unit's sound card, also without a carrier, measured from
  200 Hz up (no hum, no CTCSS tone); *Output* is what goes to the transmitter,
  everything mixed, before the output level. The unit receives or transmits, so
  there is nothing to pick: it is Output while the transmitter is fed, and Input
  otherwise. Bar and number are the average, the white line is the highest peak of
  the last second and a half. A reading that is not of just
  now is not shown. These are numbers, no sound. Who is not signed in gets
  coarser ones: whole dB and 32 bands in steps of 3 dB, four times a second.
- **Listening** to the one that is shown is for who is signed in, and muted
  until they click on *Listen*: on every newly opened page, and again after
  signing out, a lost connection, another tab of the dashboard, or a new start
  of smartspotd. For every click the page asks for leave as the Radio tab asks
  for its things (session, token, this very page); the controller (`radio-listen`)
  gives smartspotd a number that is good once, for ten seconds, and with that the
  page gets the sound over its own WebSocket: what comes in, and what is
  transmitted while the unit transmits. Four can listen at a time. It comes
  a fifth of a second late; what does not arrive in time is left out, not
  played later. Nothing is recorded, nothing is sent, the browser's microphone is
  not used, and nothing on the air or on a link changes. The way to the browser
  is plain HTTP like everything here: who controls that network can hear along.
- **The remote page, `/app/`** (*Remote* on the dashboard; `web/app/` in the source),
  is the hotspot from a phone or a computer, with its microphone and speaker in the
  place of a radio: a dial for the channel, the link and the talkgroup, and a button
  to hold while talking. Its files are for anybody on that network; it does nothing before
  it was given the setup code, the same one sign-in as everywhere here
  (`POST /app/signin`), and a guest cannot hear, talk or change anything there. What it
  sets, it sets through the same doors as the dashboard. For every session the
  controller (`radio-remote`) gives smartspotd a number that is good once, for ten
  seconds, and only with that somebody can take the key. A browser gives a page the
  microphone, and lets it be installed, over HTTPS only: talking takes private HTTPS
  (below), and at `http://` the page listens and says so. How another program does
  the same is in `docs/API.md`, section 7.2.
- **The Radio tab** is there for who is signed in, too: the receive level
  (dBFS: how far the converter is driven, not the deviation of a signal) with
  the input gain and its calibration, what the S-meter is read for, the output level, the output test, the firmware
  version that the radio module reports, the channel (band, frequencies, Narrow/Wide, TX CTCSS) and the squelch (below). The page reads and changes it at
  `/dashboard/radio`, as the Links tab does its own; the controller
  (`radio-get`, `radio-channel`, `radio-level`, `radio-squelch`, `radio-smeter`, `radio-cal`, `radio-test`) has the running
  hotspot program do it through `/run/smartspotd/radio.sock`, which only root
  can open, and writes it to `/etc/smartspotd/smartspotd.conf` once the
  hotspot program has read it back; when that cannot be written, the radio
  gets back what it had. Frequencies: the amateur band that the radio is for,
  or `freq_min`/`freq_max` of its `[radio.*]` section. Nothing is set
  by looking or by moving a slider. What is received (noise that keeps the squelch open, a station) is no
  reason to wait, except for the output test; what transmits, the output test, a calibration, `#09#`, a
  call or a power action is, and the answer says which (`src/radioctl.h` has the table).
  An RX tone in the configuration stays as it is and is not shown. A saved change of the links that is on its way goes on: the
  new start for it waits until the radio has been left alone for half a
  minute, and when that change has to be taken back, what was set here stays.
- **Squelch** on the Radio tab is the radio module's own squelch level, a slider
  from 1 to 8 with **Apply squelch**: 1 opens on the weakest signal, 8 only on a
  clear one. A new unit has 8 (`squelch = 8` in `[radio.*]`; a configuration that
  leaves the line out has 8 too). Applied, it is given to the module the way a channel
  is, with the frequencies, the width and both tones it has: read back, and when the
  module does not take it, the level it had again. Also while something is
  received (that over ends there for the links), not while the hotspot transmits,
  the output test is on or a calibration runs; no restart. Saved as `squelch = N`
  only once the module has it, and when that cannot be written the module gets back
  the level it had. The page says which level it showed: when the program has
  another one by then (another tab), nothing is set and the page shows it again. A
  configuration from before with `squelch = 0` (always open) is shown as
  *0, set by hand: always open* and stays so until a level is chosen and applied;
  nothing rewrites it by itself. A change of channel keeps the level. Whatever the
  level, the voice gate keeps noise and tones off the network.
- **Band** on the Radio tab is Auto, UHF or VHF (`band` in `[radio.*]`). It says which one is in
  use and what says so: chosen by hand, the board, a VHF channel that is set already, or the
  default, UHF. Boards of the 1st to the 4th generation say their band with straps that are read
  when the hotspot program starts, and so do those of revision 6 (TI codec); one from before
  those says nothing, so on a VHF one choose VHF. A new card of an image for the TI codec has no
  channel in its configuration: it starts on 434.9250 MHz on a UHF board and on 145.9250 MHz on
  a VHF one. On an image for the older boards it starts on 434.9250 MHz. Where the board says another band than the one in use, the page says that too.
  Another band is taken only together with a receive and a transmit
  frequency in it, and a module that does not take them stays on the channel and the band it
  had. The choice alone never retunes, keys or changes a limit (`docs/ARCHITECTURE.md`,
  "Frequency / band"). The **firmware version** is what the module answers when it is asked;
  which module it is, it does not tell, so the page says that the model is unknown.
- **Signal meter** on the Radio tab says what the S-meter of Control is read for:
  *Dummy load* (the default, the NoTenna2: `smeter_rssi_lo` is S1 and `smeter_rssi_hi` is
  S9+40, 79 and 100 unless the owner has others in the configuration) or *External antenna*
  (RSSI 79 is S1 and 100 is S9+60, as a TailChaser simplex station has it when its owner set
  nothing else). The unit does not find out which one it is, and switches nothing: only
  what the meter shows changes, at once, for everybody who looks, and after a restart too
  (`smeter_notenna2` in `[radio.*]`). Neither is a calibration of this unit's receiver. A
  unit that had `smeter_notenna2 = false` before there was this choice has shown the raw 0 to
  255 until now, and shows the external antenna's scale from now on.
- **The voice gate** holds back what is no speech (noise, hum, tones, an empty
  carrier) between the receiver and the links. A very short over can be held
  back with it, and of a dull or thin voice the first seconds. `journalctl -u smartspotd`
  says of every over from when it was sent and how much of its start is missing,
  or that nothing was and why (`rx: …`). `voice_gate = off` under `[audio]`, and a restart of
  smartspotd, gives the path without it back.
- **One level for the links.** Every over goes to them equally loud, be the
  station weak or strong: speech is brought to -20 dBFS, with 30 dB of gain at
  most (`normalize_target_db`, `normalize_max_gain_db`). It is the last thing
  before the links, so the meter, the DTMF decoder and Calibrate still show and
  measure what comes in, and what is transmitted is not touched. It does not
  make up for a wrong input gain: what is clipped stays clipped, and what
  drowns in noise is turned up with the noise. And it can be fooled: after a
  pop as the squelch opens, or a burst of noise, a weak station can stay soft
  until it lets go of the key. `normalize = off` under `[audio]`, and a restart
  of smartspotd, gives the path without it back.
- **One level on the air.** What the links give the transmitter (SvxLink,
  D-STAR, BrandMeister) is brought to the same -20 dBFS, turned up by 15 dB at
  most, as TailChaser does with talkgroup audio (`[tx] normalize`,
  `normalize_max_gain_db`). It looks 100 ms ahead, so that a loud word after a
  quiet one is turned down before it is sent: link audio reaches the
  transmitter 100 ms later than it did. It does not know speech from noise: a
  hiss above -65 dBFS is turned up as speech would be (the duck still lowers it
  between the words). The parrot's echo, announcements, the roger beep and the
  output test are not levelled. Spoken announcements are brought to -16 dBFS,
  their peaks held under 0.9 of full scale. `[tx] limit_db` puts a ceiling on
  all that is transmitted (dBFS, with 0 for the full 16-bit range).
  How wide any of it is on the air was not measured. `normalize = false` under
  `[tx]`, and a restart of smartspotd, gives the path without it back.
- **CTCSS in software.** The radio module is programmed without a tone either
  way (`[ctcss] software = on`, which `image/verify` asks of every image):
  smartspotd detects the tone before filtering speech and mixes the outgoing
  tone last, with room reserved under the transmit ceiling. While there is a
  tone to make or to find, the module passes the audio flat, its emphasis,
  high-pass and low-pass bypassed, and smartspotd does the emphasis (750 µs)
  and the filters of the voice. The CTCSS tab
  assigns each talkgroup a tone for both directions. Standalone announcements
  use the fixed tone by default. **Use the selected talkgroup’s tone**
  (`announce_follow = on`) follows the current selection and falls back to the
  Radio tab's tone when there is no selection or mapping. Announcements can
  also be switched off altogether. How far the
  tone deviates on the air was not measured. `software = off` under `[ctcss]`
  gives the module its tones back.
- **Calibrate**, next to the receive level, sets the input gain once; it is no
  automatic gain control. Press it, transmit to the hotspot and speak
  normally. It listens at the highest input gain (step 80 of the TI codec's,
  95 % of a WM8960's), so that a soft voice is heard too, and turns that down
  by 6 dB at a time while you are too loud for it; what it heard until then
  does not count. It waits up to 30 seconds for a voice; from the moment one
  is heard it measures for 20 seconds by the unit's own clock, pauses
  included. Somebody who gets so loud half way that it clips makes the 20
  seconds begin again; after 80 seconds in all it gives up. Then the gain is
  back at what it was.
  The gain is then set so that the loudest syllables (95 of 100 parts of the
  speech are softer) come to -9 dBFS and no peak above -3, read back, and
  written to the configuration (`capture_pct` or `ti_input`); it goes back
  when any of that fails. Nothing is changed when it hears no voice, less
  than 1.5 seconds of it, too much noise behind it, or clipping at every
  gain, when the gain is right within 1 dB, or when it is
  cancelled, the page is left, somebody signs out, or the page is not heard
  of for 6 seconds. DTMF digits do not count. Meanwhile nothing is
  transmitted, what is said goes to no link and is kept nowhere, and nothing
  else of the radio can be set. It needs a codec it knows (WM8960,
  TLV320AIC3204) that does not regulate the level itself. What is clipped
  before the converter (in the radio module, say) it cannot see. However it
  ends, the codec gets back exactly the gain it had, or has the new one; that
  is read back before anything is received for the links again. A codec that
  does not take it keeps the hotspot silent, and the page says so. Was the
  program killed half way, then its next start puts the gain right (it is
  noted in `/var/lib/smartspotd/cal_input` meanwhile).
- **The output test** keys the transmitter for a tone: **Send tone** is 1 kHz,
  **Send 2 tone** is 700 and 1900 Hz together, both with the same peak. When
  the configuration says nothing about it, it is there for who is signed in
  **on the unit's own network** (these pages on port 80), and not through an
  HTTPS frontend of the owner's (below): a frontend may bring in somebody from
  far away, and nobody there sees the frequency. `output_test = off` under
  `[audio]` switches it off for everybody; `output_test = on` (also `yes`,
  `true`, `1`) lets it through the frontend as well, as before. Which way a
  request came is the socket it came in on, never something it says. No page
  can change any of this. It needs a click, with the box ticked each time. The
  button becomes **Stop**, on every page that is open. The unit itself ends
  it: after 5 minutes by its own clock, which nothing can move; when the page
  that started it is not heard from for 2 seconds (closed, hidden, the phone
  locked, the Wi-Fi gone); at signing out or when the session ends; when the
  receiver opens, a link has something to send, or a saved change has to start
  the hotspot again. It never starts by itself, and goes to no link.
  While the hotspot transmits it hears nobody: for 5 minutes nobody can call
  it. The radio module emphasises the higher tones unless its filter is set
  otherwise, so on the air the two tones are not equally strong; while CTCSS in
  software is in use it does not, and they should be. Nothing but
  the 5 minutes limits it: there is no thermal limit, and how warm the module
  gets is not measured. If the hotspot program is killed while it transmits,
  the carrier stays on until systemd has started it again; if its main loop
  hangs, the tone ends but the carrier does not. The page says so too.
- **The output level** of a TLV320AIC3204 is the gain of its analog line-out
  driver (`[audio] ti_lo_gain`). 1 dB a step: 0 is -6 dB, 6 is 0 dB, 18 is
  +12 dB and the highest there is, and only when the sound card itself says
  that its steps are so; otherwise 6. No image sets it: without a line for it
  a start has 0 dB. At +12 dB voice is overdriven already, and past it the
  module compresses instead of deviating further. The digital volume of the
  converter before it (`ti_output`) is not for anybody to choose: it is put at
  125, -1.0 dB, at every start. Above 0 dB it clips, and the transmitter gets
  hardly any louder. A new card has the radio defaults set and kept once
  (+23.5 dB in, 0 dB out) when the unit is found to be an RF.Guru Hotspot UHF 5th gen
  (`docs/API.md`, 11.1). It is the level of the sound that goes into the transmitter: not
  a measure of the deviation, and not its power; how wide it is on the air is
  not measured by anything here.
- **What a guest sees of the radio** is the frequency, Narrow or Wide and the
  TX tone, as before in the line on top.
- **The Update tab** is there for everybody. Who has not signed in reads on it
  which version of the hotspot program runs, and gets nothing else: no button, and
  no answer to a request that would begin something. For who is signed in it has
  the software update (this program, its web files and its unit file, from a
  release of the project) and the system update (the packages of the system). Each
  goes in steps that somebody presses, never by itself, and one at a time: while
  one goes on the other is refused. The unit has to be restarted for either; the
  tab says so, and does not do it. What a unit takes for an update, what an
  interruption leaves behind and the way back: [docs/UPDATE.md](../docs/UPDATE.md).
- **Plain HTTP, your own local network only**, as the setup pages: no
  encryption, so the setup code, the session and what the dashboard shows can
  be read and changed by who controls that network. Not for a network you
  share with strangers.
- **The setup network gets none of it**: there the setup pages are as before,
  without sign-in and without any dashboard.
- **Off:** `[control] enabled = off`: `/` then always leads to `/setup/`.
  `lan_portal = no` takes port 80 away from the normal network altogether.

#### Over your own tailnet, with HTTPS (optional)

Once the unit is on a tailnet (*Tailscale*, under *Looking after the unit*), the
same pages can be reached from the owner's other devices on that tailnet, at
`https://<unit>.<tailnet>.ts.net/`, with a certificate for that name: **Switch
private HTTPS on** in the Tailscale section of the System page, on the unit's
own network. It is a step of its own, never a part of joining, and nothing of it
is done by the image. What it needs first, in the tailnet's admin console:
HTTPS certificates enabled (DNS, *HTTPS Certificates*), and in the access rules
who may reach the unit at all.

What the button does on the unit, and nothing else:

1. The pages also answer on `127.0.0.1:8443` of the unit (and on no network),
   only for that one name, and only for forms and WebSockets that come from
   `https://` that name.
2. Once they answer there, Tailscale Serve is told to pass `https://<name>/` on
   to them, inside the tailnet only: `tailscale serve --bg --https=443
   http://127.0.0.1:8443`. **Never** Funnel: nothing of SmartSPOT puts these pages
   on the internet, the sign-in with everything behind it, switching the unit off
   included.
3. Serve is read again: these pages at `https://<name>/`, and everything else as
   it was before. If not (something else came in at the same moment), it takes its
   own route off again, the pages stop answering for that name, and the page says why.
4. It waits for the certificate, which the first time can take a minute or two.
   If it has not come by then, the page says so: the first visit gets it.

It is not switched on, and the page says why, when the unit has no contact with
its tailnet, when the tailnet gives out no certificates, when Funnel is on for
anything on the unit, or when `https://<name>/` already passes something else on
(or port 443 is passed on as plain TCP, or a `tailscale serve` in a shell has it):
whether that may be replaced is the owner's to say, on the unit. Routes elsewhere
(other ports, other paths, other names) stay as they are. Nothing on the unit ever
runs `tailscale serve reset`, which would end everything Serve does there.

**Switch private HTTPS off** takes off exactly the one route (`tailscale serve
--https=443 --set-path=/ off`), and the pages no longer answer for that name.
Pressed over private HTTPS itself, it asks first, and ends the page it was pressed
on three seconds later; the unit's own network still has the pages. Disconnect
keeps it (it is back with the tailnet); leaving the tailnet forgets it. After a
rename of the unit on the tailnet, the page says so and offers to switch it on for
the new name.

There the sign-in is still the setup code: who the tailnet says is asking is not
believed and not used (every header Serve adds is ignored, and what comes through
a Funnel is refused). The Monitor is shown without it, as on the unit's own
network. The session cookie is marked `Secure`; the dashboard uses `wss://`. It
is the same System page, with Reboot, Halt and Shut down at the
bottom. After Reboot it is back by itself, also here. After Halt and Shut down it
is not, and somebody has to go to the unit, however far that is.

The Radio tab's output test is not offered here unless the configuration says
`output_test = on` in so many words: left out, it is for the unit's own network
only; the parrot cannot be armed from here at all. Which way a page came is told by
the socket it came in on, not by anything a browser or a frontend says.

Somebody who has signed in can talk from here, with the remote page at `/app/`: it is
the way in on which a browser gives a page its microphone. What they say goes to the
selected link, from wherever they are, and does not key the unit's transmitter. The
hotspot program lets go of the key by itself when the sound stops for two seconds,
after five minutes, and as soon as somebody is on the radio.

Every certificate is in public logs (certificate transparency): the name
`<unit>.<tailnet>.ts.net` can be read there by anybody. Reaching it cannot: that
is for the tailnet, and its access rules, only.

By hand instead, for another program on the unit that does HTTPS: name the one
HTTPS name in `/etc/smartspot-setup/setup.conf` (`https_frontend_host =
<unit>.<tailnet>.ts.net`), `systemctl restart smartspot-setup`, and let that
program pass it on to `127.0.0.1:8443`. A name there wins: the page then leaves
private HTTPS alone and says so. To stop: empty `https_frontend_host` (and for
Tailscale `tailscale serve --https=443 --set-path=/ off`, this one route only).
The tailnet interface itself gets no port 80 either way.

#### An address lookup of your own (optional, yours to set up)

The Links tab has the place of the node: Location, Latitude, Longitude and
Locator, to be typed in by hand. With an address service they can be looked up:
somebody who is signed in types an address or a place, presses **Look up**,
and chooses from at most five places what goes into those boxes, where it can
still be changed; **Save node** saves it like everything else there. **No image
has such a service switched on.** Until one is chosen, the box is there, switched
off, and says so; and it offers OpenStreetMap's public place search, to be
switched on there by whoever is signed in: the next section but one.

What you need is a service that answers as a [Nominatim](https://nominatim.org/)
does (`/search` with `format=jsonv2`), over HTTPS, that is yours to use: your
own, with the map of your region, or one that is run for you. For a single
private unit there is also OpenStreetMap's public one: the next section. Its
address (`https://nominatim.openstreetmap.org`) is not taken here, because what
its usage policy asks for goes with the other way only.

1. In `/etc/smartspot-setup/setup.conf`, name it:
   `geocoder_url = https://geocoder.example.net/` (a port and a path, if it has
   them: `https://geocoder.example.net:8443/nominatim`). No user name, password
   or key can be in it: let the service tell by the unit's address who may ask.
2. Its certificate has to be one the unit trusts, for the name in that address.
   With a certificate authority of your own: put that authority's certificate
   (PEM, not its key) on the unit as `/usr/local/share/ca-certificates/<name>.crt`
   and run `sudo update-ca-certificates`. It has to say that it may sign others:
   one made with a plain `openssl req -x509` does not, and is not taken; with
   `-addext keyUsage=critical,keyCertSign,cRLSign` it is. (A certificate that the
   service made for itself, with its name in `subjectAltName`, goes there too.)
3. `sudo systemctl restart smartspot-setup`, and sign in again. The box in Links >
   Node / identity now names the service. If it does not,
   `journalctl -u smartspot-setup` says what is wrong with the line.

What leaves the unit is the text in that box, and only when Look up (or Enter)
is pressed: not while somebody types, not when the tab is opened, not on Save.
The page says so, and to whom, before anything is sent. The unit's setup pages
ask the service themselves (the user `smartspot-setup`, which may do nothing
else; not the controller, which runs as root, and not the browser), with
nothing in the request that says who asks: no callsign, no cookie, no name. The
service does see the address of your network, and may keep the question in its
own log; that is for whoever runs it. The unit keeps neither the question nor
the answer, in no file and no log. Only a signed-in browser on the normal
network can ask, never a guest, and there is no lookup on the setup network. A
browser cannot say where the question goes; it says which service its page
named, and when you have chosen another one since, nothing is asked and the page
names that one first. A lookup ends after eight seconds and 256 KiB, a redirect
is not followed, and no more than five at once and then one every two seconds
are asked.

#### OpenStreetMap's public address service (one private unit only)

For **one unit of your own**, with a lookup now and then, you need not run a
service: the unit can ask OpenStreetMap's public Nominatim,
`https://nominatim.openstreetmap.org/search`, and no other.

- **On the Links tab, without SSH.** Signed in, Links > Node / identity
  says *Address lookup: off*, and below it what switching on **OpenStreetMap
  (Nominatim)** means: the endpoint, who sees what, the limits below, the
  attribution and a link to the usage policy. Tick *I have read this: this is my
  own unit…* and press **Switch on OpenStreetMap (Nominatim)**. Nothing is looked
  up by that, nor by a restart: only Look up asks. **Switch off the address
  lookup**, there as well, takes it away again. The setup service keeps it
  (`osm_lookup` in `/var/lib/smartspot-setup/state.json`) over restarts; a guest,
  a page of another site, an old token or the setup network cannot change it.
- **Or in `/etc/smartspot-setup/setup.conf`**, which comes first:

  ```
  geocoder_url = openstreetmap-public
  ```

  Then `sudo systemctl restart smartspot-setup`, sign in again and open Links: the
  box now says *Town or public place* and names OpenStreetMap (Nominatim). To
  switch it off, take the line out, or put the address of a service of your own in
  its place, and restart the same way; no update of the unit is needed for either.
- **What setup.conf says, the page does not change.** A service of your own there
  (`geocoder_url = https://...`) is what is asked, and the page offers no switch;
  `geocoder_url = off` means no address lookup at all, and the page offers none;
  with `openstreetmap-public` there the page cannot switch it off. Only when
  setup.conf says nothing about it does the switch on the Links tab count.

That service is run for everybody by the OpenStreetMap Foundation, and its
[usage policy](https://operations.osmfoundation.org/policies/nominatim/) holds for
who asks it. So this is not the same as the lookup above:

- **It is nobody's default.** `verify` refuses an image with any setting in this
  file, this one too, and you should not put it on units that you give to others.
  The policy counts an application as a whole: a hundred units that keep to one
  request a second are a hundred a second. More than one unit needs a service that
  is yours to use (`geocoder_url = https://...`), or a proxy of your own that keeps
  the limit for all of them together, under terms that allow it.
- **Towns and public places only.** Who runs it sees what is typed and the address
  of your network, and may keep both. The page says so before anything is sent.
  The unit sends nothing that has a digit or an `@` in it, so no house number,
  postcode, telephone number, callsign, position or e-mail address; a name it
  cannot tell from a place, so that is up to you. What you want to keep to
  yourself, an exact position above all, is typed in by hand, and then nothing is
  asked of anybody.
- **Seldom, and never by itself.** One request when somebody who is signed in
  presses Look up, for the whole unit one at a time, with a pause of 1.5 seconds
  after each one has ended, ten in a row and then one a minute. The same question
  within a day is answered out of the memory of the pages' service (the last fifty
  answers; they are gone when it starts again, and when you choose another service).
  When the service says that it has had enough, or is in trouble, it is left alone for
  five minutes.
- **Nothing is asked in its place, and it is asked in nobody's place.** There is one
  `geocoder_url`, and one service: when that does not answer, the page says so, and
  that is all. With a service of your own in the file a second line with this word
  changes nothing, and the log says so.
- **Whose map it is.** The data is © OpenStreetMap contributors
  ([ODbL](https://www.openstreetmap.org/copyright)); the page says so, before you ask
  and with what was found.

The request has the text, as above, and says that the application is
"SmartSPOT-setup", for one private unit; nothing about you or your unit. It goes to that
name with a certificate for it, and only to an address on the Internet, not to one of your
own network that a name server gives in its place.

(The dashboard as smartspotd itself serves it on another installation, without
these pages, has an older lookup that the browser sends straight to
OpenStreetMap's public service. It is not in the page the unit gives out, and
the unit's pages tell the browser to let nothing through to another machine.)

## Looking after the unit

```
ssh sysop@smartspot-xxxx.local   # its own name (see "The unit's name"); once a key has been added, then:
sudo smartspot-helper status
```

`sudo smartspot-helper` without arguments lists everything: Wi-Fi networks,
the callsign, SSH keys, Tailscale, the setup network. A secret (a passphrase,
an auth key) is read from standard input, never taken as an argument.

- **SSH** is off until the first key is added (setup pages, settings file or
  `ssh-add`), which makes the unit's own host keys and switches it on. Keys
  only; no password works anywhere; not as root. The user is `sysop`, with
  `sudo`.
- **Tailscale** is in the image (the version of `pins.conf`), off, with no
  state: no node, no key, no login. It is joined on the System page (below),
  with no SSH and nothing installed. Over SSH there is also `sudo
  smartspot-helper tailscale-login`, which prints a link to log in with, and
  `tailscale-up`, which takes an auth key on standard input: the key is held in
  a root-only file under `/run` for the moment `tailscale` reads it, never as an
  argument, and is not repeated in an error. `tailscale-down` leaves the
  tailnet and switches it off again. No unit is enrolled by the image. A unit
  whose card has no Tailscale is not given one from the pages: that comes with
  a new card image (or the update that brings it), not with a command typed in
  a browser.
- **A newer version of SmartSPOT** goes onto the unit from the Update tab of the
  dashboard, or in a shell with `update-check`, `update-fetch`, `update-apply` and
  `update-back` of `smartspot-helper` ([docs/UPDATE.md](../docs/UPDATE.md)). It
  replaces `smartspotd`, its vocoder plugin, its web files and its unit file. The
  setup service with the setup pages and the updater, the HDMI console and the sound
  card's driver come with the card image only.
- **Packages, and their updates.** The Update tab (System update), `system-check` and
  `system-apply` do what `apt update` and `apt upgrade` do, and show the list
  first. Tailscale is installed without its
  Recommends: the key `apt` checks Tailscale's repository with is the file
  pinned in `pins.conf`, not the package `tailscale-archive-keyring` (whose
  source Tailscale does not publish); `iptables` and `iproute2`, which it
  needs, are in the image. Its repository stays on, so `apt update` and `apt
  upgrade` on the unit take Tailscale's updates as for any other package. When
  Tailscale signs its repository with another key, `apt` refuses its updates
  and says why, until the key is changed on purpose: a new image with a new
  pin, or the owner installing Tailscale's new key. Raspberry Pi Connect
  (`rpi-connect-lite`, part of Raspberry Pi OS Lite) is not in the image:
  Raspberry Pi publishes no source for it; the unit is reached on its own
  network (Wi-Fi or LAN) and over Tailscale. BlueZ (`bluez`, `libbluetooth3`)
  is the version of `pins.conf`, from Raspberry Pi's archive: the base image's
  own version is no longer in that archive's signed index.
- **Tailscale on the System page**, for who is signed in (not on the setup
  network): what Tailscale does (off, starting, waiting for a login, waiting
  for approval, connected with its name, addresses, tailnet and Tailscale SSH,
  no contact now, needs a new login, disconnected), whether it comes back after
  a restart, until when its login is good, and what can be asked:
  - **Join with a login link**: the link appears on the page, to be opened on
    any computer or phone; the page follows along and Cancel calls it off. A
    unit that was never on a tailnet joins with the name and Tailscale SSH
    the page says (SSH is not ticked at first). A unit that was (Tailscale has
    a node key for it) joins as it was, with its own name and settings:
    nothing it had is reset. Tailscale's own `up` wants every setting of the
    unit's own told again, so its name and Tailscale SSH are, as they are; a
    setting made on the unit itself besides those two (with `tailscale up` or
    `tailscale set`) makes Tailscale refuse, and then nothing is joined and
    the page says so: `sudo tailscale up` with that setting, on the unit,
    brings it back. Not joined in the end (nobody used the link in a
    quarter of an hour, the tailnet said no, Cancel): Tailscale is as it was
    before, a half-made node key is thrown away, and the page says why. A
    link that was given out is good for as long as `tailscaled` runs, so
    `tailscaled` is then started again (or stopped, when it was off): an old
    link joins nothing later.
  - **Disconnect…** asks first, as Power does. *Yes, disconnect*: off the
    tailnet now and after a restart too, keeping its place there (a join on
    the System page brings it back as it was, without a new login, as long as
    the tailnet keeps it and it has no setting of its own besides its name and
    Tailscale SSH). *Yes, and leave the tailnet*: it logs out, and the tailnet
    is told, so that the unit is no longer one of its devices. That needs
    contact with the tailnet: without, the unit gives up its place all the
    same, and the page says that the tailnet could not be told (the device is
    then still listed in the admin console, until it is removed there).
    Either happens three seconds after the page that says so, and Tailscale
    is switched off. The unit stays on its own network and keeps its setup
    network as before.
  - The link is shown only when it is one of `https://login.tailscale.com/`;
    another one (a login server of your own) is not linked to. No page
    redirects to it, it is in no log, and the unit does not open it.
  - **Switch private HTTPS on** / **off**, once it is joined: these pages over
    the tailnet (*Over your own tailnet, with HTTPS*, above).

  There is **no auth key on the pages**: they travel unencrypted on your
  network. Use `tailscale-up` over SSH for that. Nothing on the pages changes
  the tailnet's own settings (access rules, routes, an exit node, who may
  approve, key expiry), and nothing switches on Funnel, a subnet route, an exit
  node or Tailscale SSH by itself.

**On a tailnet for good, without SSH.** With the card as the image made it:

1. Sign in to the setup pages on the unit's own network, with its setup code.
2. System, Tailscale: **Join with a login link** (with a name for the unit on
   the tailnet, if you like; Tailscale SSH stays off unless it is ticked).
3. Open the link that appears, on any computer or phone, and log in there with
   the account of your tailnet: the same one as for your other devices, an
   OpenX6X00 radio for instance. If the tailnet has new devices approved first,
   approve this one in its admin console (Machines). The page shows the unit's
   name and addresses on the tailnet once it is in.
4. From then on it stays: `tailscaled` starts with the unit, and the unit is
   back on the tailnet by itself, as the same device (name, addresses, node
   key, which only root can read), after a restart, a power cut or a network
   that was away for a while, on the cable or on Wi-Fi. Nobody logs in again at
   every start. The page says *After a restart: connects again by itself*. When
   systemd could not switch `tailscaled` on for every start, the join says so
   instead of claiming success, the page says it loudly (connected now, not
   after the next start), and offers to try again: **Switch it on for every
   start**.
5. For the pages over the tailnet: **Switch private HTTPS on** (above), and
   open `https://<unit>.<tailnet>.ts.net/` on any device of the tailnet.

Tailscale's own rules still hold, set in the tailnet's admin console and never
by the unit: who approves devices, who may reach the unit, renames, removing a
device, and how long a login is good (key expiry, set per tailnet). When the
login of the unit has run out, the page says *needs a new login* and offers
**Log in again** (a new link, the same device). Until then the page says until
when the login is good, loudly from two weeks before.
For a unit that has to stay on by itself there is **Disable key expiry** for
this one device, in the admin console (Machines, the unit, its menu). Then it
never needs a new login, and neither does whoever has the unit or a copy of
its card: that device stays on the tailnet until somebody removes it there.
That is the owner's choice; the unit does not make it, and the page only says
it.
- **The callsign.** The image has the example configuration with `N0CALL`.
  `smartspotd.service` is enabled but is not started while the callsign is
  `N0CALL`: no transmission, and no failing and restarting. The setup pages,
  the settings file or `smartspot-helper callsign` set it and start the
  daemon. Everything else is `/etc/smartspotd/smartspotd.conf`, as in the
  SmartSPOT README.
- **The dashboard** of smartspotd is behind the setup pages and the setup
  code ("One address for the dashboard and the setup pages"). Its control
  port is on in the image, on the unit itself only (`127.0.0.1:9999`); the
  daemon serves no pages of its own (`web_root` empty) and its own login has
  an empty password (the example's is known to everybody), so nobody can
  log in to it until you set one. Do not move `bind` to a network address:
  the control port answers some commands without any login, which is why it
  is only reached through the sign-in on port 80. With a `bind` that is not
  on the unit itself the pages do not connect to it at all.

## What is in the image

| | default |
|---|---|
| `smartspot-setup.service` | on: the Ethernet-first controller |
| `smartspot-setup-dns`, `-portal` | only while the setup network is up |
| `smartspot-setup-lan.service` | started by the controller, for as long as it runs: the setup pages on port 80 of the normal network, behind the setup code |
| `smartspot-provision.service` | on; does nothing without `smartspot-setup.txt` |
| `/etc/smartspot-setup/factory-new` | root's, 0644: nobody has set this unit up yet, and Shut down… before signing in needs no setup code. Taken away for good once it is set up (*Shut down… before signing in*) |
| `smartspot-update-recover.service` | on; does nothing unless a software update was cut off while its files were moved into place: then it puts the previous files back, before each start of `smartspotd` ([docs/UPDATE.md](../docs/UPDATE.md)) |
| `smartspotd.service` | on, held back until there is a callsign; takes over saved links by itself; in an image of the table above also until `smartspot-audio-gate` finds the board and the sound card it was made for (`/etc/smartspot-image/hardware`) |
| `wm8960-soundcard.service` | WM8960 images: on (the driver's own) |
| `smartspot-ti-audio.service` | TI images: on; once per boot, before the hotspot program, it sets the codec's route, reads it back and checks one second of capture (`/run/smartspot-audio/status`) |
| `ssh.service` | **off** until a key is added |
| `tailscaled.service` | **off** until a tailnet is joined; from then on at every start, until Disconnect or leaving the tailnet |
| `smartspot-tailscale-https-on`, `-off` | none; started for a moment by **Switch private HTTPS on** / **off** |
| `userconfig.service` (first-boot wizard) | masked |
| users | `sysop` (login, password locked, sudo), `smartspot` (the daemon), `smartspot-setup` (the pages); nobody has a password |
| not in it | SSH host keys, `authorized_keys`, saved networks, Tailscale state, a setup passphrase, a machine-id |

Compared with `bootstrap.sh` on a running Pi: the same packages, user, build,
driver and firmware settings, done at build time. Not taken over:
`smartspot-firstboot.service` (nothing is installed on the first start) and
Piper: the `bootstrap.sh` of the 1.0.0 source installs it only when asked and
downloads no voice, and no release image carries Piper or a voice model. The
voice it used to install was trained on data for research only: there is no
switch for that one. Only a TEST build that asks for it gets Piper and
`en_US-kristin-medium` (`SMARTSPOT_VOICE=kristin`, above). pico2wave (Debian
non-free) is in every image of a release and in a TEST build made with
`SMARTSPOT_PICO=1` (above): the unit speaks its announcements with it, in
English. A TEST build without it gives them in Morse (CW), as smartspotd
does when there is no speech program (an image with the voice speaks them with it).
Only an `-ambe` image holds a speech codec, and its configuration does not
fetch the RadioID user list until the owner sets `user_db_url`.
What goes with an image that is handed out is in
[IMAGE-NOTICE.md](IMAGE-NOTICE.md). The driver is built for the kernels in the
image, not for the running one, and Tailscale and the onboarding are added.
`bootstrap.sh`, the Makefile and the sources are used as they are; nothing
outside `image/` was changed.

## Tests

```
image/tests/run            everything, in a container without a network
image/tests/run --quick    only the tests that start nothing (seconds)
image/tests/run --mutate   break the code on purpose, one line at a time: a test must notice
image/tests/run --lint     shellcheck on the shell scripts, and no grep -q at the end of a pipe
```

Everything is offline and deterministic. No radio, no real network, no real
service of the machine is touched: tests that start programs or open sockets
refuse to run anywhere but in a container whose only network is its own
loopback (`tests/test_harness.py` holds that; it is there for a reason).

| | |
|---|---|
| `test_matrix.py` | the controller, second by second, on a simulated unit: usable Ethernet, no Ethernet, a link without an address, a saved Wi-Fi network, wrong credentials, Ethernet coming back, restarts, no flapping, teardown, isolation, secrets |
| `test_units.py` | every part by itself: what may be typed in, key files, SSH keys, the configuration, the settings file, Tailscale |
| `test_cli.py` | `smartspot-helper` as a program, with stand-ins for the system's programs |
| `test_portal.py` | the setup pages over HTTP, as a phone would use them |
| `test_lanctl.py` | port 80 on the normal network, the controller's part: which addresses the pages may listen on, following them, the setup code and who is told it |
| `test_lan.py` | port 80 on the normal network over HTTP: before and after signing in, the forms and what stays after a restart, links that come and go, the pages without the hotspot program |
| `test_dash.py` | the one entry on port 80: where `/` leads and when, `/dashboard/` signed in and not, its files, the Monitor's read model for who is not signed in (which fields, that nothing such a browser does reaches the stand-in control port, one connection for all, its limits; the audio meter for them, its steps and limits), its WebSocket passed on for who is signed in (who gets it, what reaches the port, what cuts it), the setup network without any of it, the optional HTTPS frontend. Who talks on BrandMeister (the station's DMR id and the Talker Alias it sends) for a guest as on Control; nothing of the internal parrot for a guest. What a station on the radio says of itself, for a guest too: of the right kind and in range |
| `test_apppage.py` | the remote page behind the setup pages: its files for anybody and nothing else beside them, its sign-in (the right code, a wrong one, too many, another site), the number for each session (only for who is signed in, never the same twice, none after signing out), its WebSocket with sound in both directions and how that ends with the session, all of it through an HTTPS frontend, that the setup network has none of it, and that the service worker, the unit and the directory name the same files |
| `test_links.py` | the Links tab behind the setup pages: `links.py` by itself (what it shows and never shows, what it takes, which lines it changes and that the rest stays byte for byte, what it refuses), the controller's three requests, and over HTTP who may read and change (signed in; not a guest, another site, another host name, a missing or old token, a session that was ended), that nothing else can be asked there, that an unchanged save is none, the setup network without it |
| `test_buttons.py` | the Buttons tab behind the setup pages: `buttons.py` by itself (which links can be chosen, and that no alias list is needed for that; what is refused; what a button made from a retired alias says, and for every change under Links whether a button still goes where it went or does nothing and says why), where a link goes in the words of the hotspot program (`tests/radio/goes.txt`, asked of both), the controller's three requests and the file, and over HTTP who may. What a click sends: `tests/web/buttons_test.js` (`make test-web`); what the hotspot program makes of it: `tests/radio/test_select.c`; all of it together: the class `Buttons` of `tests/apply/test_rig.py` |
| `test_retire.py` | the aliases and the `linger_sec` of the links taken out, once, when the controller starts on a unit that still has them (`retire.py`): which lines go (with the comment that goes on below one) and which stay byte for byte, the `linger_sec` of `[node]` among them, each button made from an alias to its number (on EchoLink to its station's callsign) where that can be told for sure and otherwise kept, doing nothing, with a word how to repair it; the copies of before, readable only by root and never written over; a second start that does nothing; going back with the copies; nothing to retire, no configuration, one that cannot be read, a write that fails half way, a save under Links afterwards that brings nothing back |
| `test_lookup.py` | the address lookup of the Links tab: which services can be named, what is made of an answer (positions, locators, names that are not to be trusted), one request to a stand-in with a certificate (its exact bytes, the certificate checked, no redirect, its limits in time and size), and over HTTP who may ask (signed in; not a guest, another site, another host name, the setup network), that nothing typed or found is kept, how many may be asked, and that the controller never asks. For OpenStreetMap's public service, which no test asks (its name leads to a stand-in): that only its word in `setup.conf` chooses it, what may be typed, never more than one request a second, one at a time and not in bulk, the same question not again, that it is left alone when it has had enough, and that neither service is asked for the other, nor for a page that named another one. What the page says and sends: `tests/web/lookup_test.js` |
| `test_power.py` | Reboot, Halt and Shut down. The controller on the simulated unit: which command, once, when not and why not, and what is there afterwards. Its socket: the word without which nothing is done. The pages over HTTP: the question, Yes, No, too fast, too late, twice, two at once, gone, signed out, another site, the setup network; and all of it once more through an HTTPS frontend. No such command is ever run: systemctl is a stand-in |
| `test_apply.py` | a saved change on its way into the running hotspot program, on a simulated one: once, and only for what was really saved; when the channel is free; the last of several saves; the configuration from before when it does not stay up; cut off anywhere; what the pages hear, and who hears it |
| `test_radio.py` | the Radio tab behind the setup pages: which lines of the configuration a change touches, the controller's requests against a stand-in for the hotspot program's socket (what is passed on, what is refused, giving the old value back when it cannot be written), the calibration (set, written, and taken back when any step fails; only the session that started it), the output test (which of the two tones; somebody has to say so each time; a request that waited too long starts nothing; a stop that overtakes its start; signing out ends it), the internal parrot (on or off and nothing else, nothing written, refused while the output test is on; armed from the local network only: not through an HTTPS frontend, whatever a request says of itself, disarmed from anywhere), and over HTTP who may (signed in; not a guest, another site, an old token, the setup network). What the page does: `tests/web/tone_test.js` and `tests/web/parrot_test.js` (`make test-web`). The hotspot program's side is in `tests/radio` (`make test-radio`) |
| `test_update.py` | the Update tab behind the setup pages: which version is newer than which; what is taken for an update and what is refused (a flipped byte, a changed file, a name that leads out of the prefix, a link, a file too many or too few, an older version, another machine), on updates made of this tree's files by the program that `make update-blob` runs; putting one in place on a simulated unit, cut off at every step there is and undone, a step that fails, and what has to be on the disk before what; the releases with a stand-in for the connection to GitHub; that a software update and a system update refuse each other, both ways; the packages with a stand-in for `apt-get` (that nothing is installed that was not shown); and over HTTP who may ask: a guest gets the version that runs and can begin nothing, nor can another site, an old token, a session that was ended or the setup network |
| `test_backup.py` | System → Backup and restore: what is taken for a settings backup and what is refused (another format, damaged, too large, something in it that is no setting, a path for one, certificates outside their directory, a configuration the hotspot program does not start with), each time with every file on the card as it was; which lines stay the unit's own, read as `src/config.c` reads them; on simulated units, that a file brings every setting back, on the same unit and on another card for another board, and what it leaves alone (the Wi-Fi network in use, networks made by hand, SSH keys with options); a step that fails, the power gone in the middle, a card that is full; the settings from before, for root only, and put back; when a restart is needed; and over HTTP who may (signed in; not a guest, another site, an old token, a session that ended, the setup network), the question (once, not too fast, not too late, only its own session), all of it once more through an HTTPS frontend, and that no password of the file is on a page, in a log line or in the arguments of a command |
| `test_netinfo.py` | System → This unit: what is made of NetworkManager's words (kinds of addresses, default routes and their metrics), the controller's request on a simulated unit (cable, Wi-Fi, both and which is the way out, a hidden network, an odd name, the setup network, NetworkManager away; that it scans for nothing, changes nothing and logs nothing), and over HTTP who is told it (signed in, through the HTTPS frontend, the setup network; not who is not signed in) |
| `test_tailscale.py` | Tailscale on the System page: the helper's join on a simulated unit (a unit never on a tailnet, one that was with its own name and Tailscale SSH, one that left while the tailnet could not be told, one with a setting the page does not know, an older Tailscale; approved at once or later, refused, run out, called off, and Tailscale as it was after each, the link of a join that came to nothing made worthless), on for every start once joined (what systemd says afterwards, not what it was asked; a card that cannot be written to: said, never taken for a success), the helper as a program stopped by SIGTERM while it waits, the controller's requests (every state in its words, no contact now and a login that ran out among them, the link only when it is `login.tailscale.com`'s, what is refused, exactly what is run, the log), and over HTTP who may (signed in; not a guest, another site, an old token, a session that ended, the setup network), forms that are not exactly those, Cancel, the question before Disconnect (once, not too fast, not too late, only its own session), Disconnect and leaving (with and without contact). Private HTTPS from the button to the page and back, through the real pages, controller and helper: what Serve has before and after (somebody else's route, plain TCP on 443, a `tailscale serve` in a shell, Funnel, another name, a rename, a change at the same moment), the pages answering for that name and no other before Serve is told, the certificate (a real TLS server with a certificate made for the test: trusted and for that name, or not), what comes through a Funnel refused, switching off through itself (asked first), leaving forgets it, no contact, and that to look changes nothing |
| `test_firstoff.py` | Shut down… before signing in: the controller's grant (only for the right setup code, rate-limited, once, for Shut down only and never Reboot or Halt, the last few only), and over HTTP on the unit's own network and the setup network (the link before the callsign, the code asked, the question, Yes once, too fast, too late, No, busy, the hotspot program never started, forms that are not exactly those, another site, another name, a frontend that has none of it, no secret in the log). On a card that nobody has set up: the grant without a code (for that Shut down only, never for one with the code, nor the other way round; once; worth nothing after any change, or once the unit is set up between the yes and the command; the lock of a setup from the boot partition), what closes it for good and that nothing opens it again (restarts, the note put back, the callsign taken away), cards that are not as the image made them, and over HTTP on both networks: no code asked, nothing done by looking, No, Yes once, a request passed on, set up while the question is open, signed in once. No command is ever run: systemctl is a stand-in |
| `test_unitname.py` | The unit's name: what a made name is and what is made of `/etc/hosts`; two cards of one image get names of their own from random numbers alone, a start later changes nothing, a start that ended half way is finished, a name given on purpose is kept, what cannot be written is tried again; the unit that runs it, early; System → Hostname at the controller (every place that has the name, mDNS, another device with that name, no systemd-hostnamed, no Avahi, a step that does not take or does not read back and is put back, twice, two at once, a name changed by hand, and what is not touched), the name on a tailnet kept (a unit that joined without a name for Tailscale, one with a name of its own, Disconnected, left, never joined, no Tailscale; refused with nothing changed while a join or a leave is under way, tailscaled failed, does not answer, its settings unreadable, `set` failing; the test world's Tailscale follows the hostname at its start as 1.106.4 does) and over HTTP (the section, the new address, the old name no longer answered, what is refused, a first start found by its name and after a restart, the HTTPS frontend's sessions kept). The kernel's name is a file of the test's own; nothing renames the machine it runs on |
| `test_system.py` | the real NetworkManager, nftables and dnsmasq on interfaces made for the test: Ethernet with and without an address, the packet filter, DHCP and DNS of the setup network, the pages tied to their interface; the service on the normal network as a user without rights: who reaches it and who does not |
| `test_payload.py` | the checks of `verify`, on directory trees made to pass and to fail |
| `test_harness.py` | that none of this can reach the machine |

The software update from one end to the other is `make test-update`
(`tests/update`): made of this tree by the make target, then refused or put on a
unit that is a directory, with a real `kill -9` in between. The Update tab's script
is in `make test-web`. `tests/update/run` is all of it together on the unit of
`tests/apply` (next paragraph): steps pressed on the page, a download over HTTPS from
releases that are made up and lie in the container, apply, restart and the way back; the
helper killed in the middle, and a cut-off update that is undone before the hotspot
program starts again; and a system update with the real `apt-get` and `dpkg`.

The hotspot program's side of a saved change (`src/apply.c`) has its own tests in
`tests/apply`: `make test` for the part by itself, and `tests/apply/run` for all of
it together, in real time: the real programs and units under a real systemd, a
pretended radio and sound card, and a reflector that sees who signs in. That one
needs a container that can build smartspotd.

How the hotspot program closes the channel before the unit goes down
(`src/standby.c`) is tested the same way in `tests/power`: `make test` for the part
by itself, and `tests/power/run` for all of it together, on the unit of
`tests/apply`. There `systemctl` is a stand-in that writes down what would take a
machine down and does nothing with it, and the targets it would start are masked.

Somebody at `/app/` in the place of the radio (`src/remote.c`) is tested on that unit
as well: `tests/remote/run`, from the sign-in on the page to the reflector, the
transmitter, which is not keyed for it, and the sound that comes back, on the unit's
own network and through the HTTPS frontend.

## Not tested, and other limits

- What a real radio module and sound card do in the seconds in which smartspotd
  starts again for a saved link was not tried: in the tests both are pretended.
- **No unit was ever rebooted, halted or shut down for these tests.** That the
  command is run, once, and what happens around it is tested; what a Pi then does
  is not. To be looked at on a unit, by somebody who is at the unit: that it
  comes back after Reboot; that it is still stopped more than two minutes after
  Halt (a hardware watchdog that keeps running would start it again); and what
  is still powered after Shut down. The same holds for Shut down… before signing in.
- **Shut down… on a card that nobody has set up** was tried on the simulated
  unit, its pages in headless Chromium in a container without a network, never
  on a unit. That the image has the note, root's and 0644, is checked by
  `verify` on the files of an image (`checks/payload.py`); no image was built
  for it.
- **No Raspberry Pi was ever updated for these tests.** The software update and the
  system update were tried on simulated units and on units in containers: with a
  program that was really built, a real systemd, `apt-get` and `dpkg`, and with
  releases and packages that were made up. Not from a real release, and with no real
  power cut: what a card has written by then is not tested. How long a system update
  takes on a Pi Zero 2 W is not known.
- **Backup and restore** was tried on simulated units, its pages in headless
  Chromium and Firefox, and once on the unit of `tests/apply` (the real programs
  under a real systemd and NetworkManager, in a container): there and back, all
  but the hostname, and with the setup service killed in the middle. Never on a
  Raspberry Pi: not with a Wi-Fi radio, and not with a real power cut. That the
  configuration is read as the hotspot program reads it was compared once with
  `src/config.c` itself, compiled for that.
- **The unit's name on a real network.** Made at the first start and changed on
  the System page in the tests and in a container with systemd; what a real
  router, phone or laptop makes of a new `.local` name (how long they keep the
  old one) was not looked at. That the name on a tailnet stays was seen with the
  card's Tailscale 1.106.4 and a stand-in control server that names a unit as
  "Auto-generate from OS hostname" does; Tailscale's own servers and admin
  console were not used.
- **The output level above 0 dB** (the line-out driver of the TLV320AIC3204, up to
  +12 dB): what it does to the deviation and the distortion on the air was
  measured on one 5th-generation UHF unit, with tones of -12 dBFS
  (`docs/ARCHITECTURE.md`). Voice was only listened to: it is overdriven at
  +12 dB, and from which step on is not known. It is the level into the radio
  module, not RF power.
- **No hardware.** None of the images of the table above has been booted on
  a Pi; earlier private test cards were, on the maintainer's bench, which
  says nothing about these. Untested there: the first boot itself; for each
  of the five pairs, the codec, its overlay and its route on the real board
  (the TI set-up and its capture check, the WM8960 driver; on the Pi 5 the
  I2S block of the RP1 for either); the gate on a board the image is not for;
  the serial port, the Wi-Fi radio in access-point mode (brcmfmac), switching
  between access point and station, mDNS, cloud-init with this image, the
  captive-portal detection of real phones, and anything on the air.
- **The overlays.** Both are compiled in the image by its own `dtc` and must
  be the pinned bytes; that each fits every device tree of its board was
  checked on the files of the card (labels it needs, the clock producer), not
  by the firmware of a running Pi.
- The simulated unit follows what NetworkManager 1.52 does on Debian 13 (its
  output was compared with the real one for Ethernet). Wi-Fi in the tests is
  the simulation only: there is no radio in a container.
- `smartspot-helper tailscale-*` and the Tailscale section of the System page
  are tested against stand-ins in `test_tailscale.py` and `test_cli.py`. Apart
  from those tests, the whole of it was tried with the Tailscale this image
  ships (1.106.4, the `tailscaled` and `tailscale` of a built card): this
  tree installed as the image installs it, in a container that runs systemd
  and NetworkManager, with a stand-in for Tailscale's coordination server,
  login page and relay, in containers with no network but their own. Tried
  there, from a browser: the join and its approval, restarts, a power cut,
  the internet away and back, the cable out and in, a start without a cable,
  private HTTPS through `tailscale serve` (with a certificate of the
  stand-in's own authority where Let's Encrypt's would be), opened from a
  second device of that tailnet in Chromium with its sign-in and the
  dashboard's WebSocket, other Serve routes and a Funnel left alone,
  Disconnect, a login that ran out, leaving, a join called off, a `systemctl
  enable` that fails, and leaving without contact. What `tailscaled` says
  (`HaveNodeKey`, `serve status --json`) was read from it there; the form of
  a login link is the stand-in's copy of Tailscale's. Not tried: Tailscale's
  own servers, login page, admin console and relays, a real tailnet with its
  access rules, Let's Encrypt, a real Pi with its SD card, a real power cut,
  and a login that runs out after Tailscale's own time.
- The interfaces on System → This unit are tested on the simulated
  NetworkManager only: the words of a real one for routes (`IP4.ROUTE`,
  `IP6.ROUTE`) and for the network a radio is on (`ACTIVE` of `device wifi
  list`) were taken from its documentation, not from a unit.
- A build needs the network; there is no fully offline build.
- The root filesystem of an image is made anew from its files (`mke2fs -d`)
  with the base image's name, UUID and features, because the `fuse2fs` of
  Debian 13 cannot be trusted to write (see the header of `build.sh`). It
  passes `e2fsck` and `verify`, and its files were compared with the base
  image's; that the first boot grows it on a real card is among the things
  not tested on hardware.
- Nothing has been published, and an image may not be handed out before the
  open points of [IMAGE-NOTICE.md](IMAGE-NOTICE.md) are settled.
- Builds on an arm64 machine are written for but were not run.
- The setup network is WPA2-PSK. Whoever can read the SD card can read its
  passphrase.

## The private bench image

The `-ambe` images get the software vocoder plugin from its public
repositories, fetched by commit (`SMARTSPOT_VOCODER=mbelib-neo`), with its
licences and [VOCODER-NOTICE.md](VOCODER-NOTICE.md). Whether such an image may
be handed out, and where, is not decided by the build
([release/gates.conf](release/gates.conf)).

`SMARTSPOT_PROFILE=bench` builds the older private bench image: the vocoder
from source trees the builder gives, for its owner's own bench, never for
handing out; it has to be asked for with four settings and its file name says
PRIVATE-BENCH. `image/verify` without `--profile bench` refuses a bench image.
Everything about it: [PRIVATE-BENCH.md](PRIVATE-BENCH.md).
