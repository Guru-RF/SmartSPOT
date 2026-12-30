# Local Pi 4 + TI bench card

Keep this test image and its printed credentials private. On first boot it
sends the setup credentials to the RF.Guru labels API over HTTPS.

Place the token in `.rf-guru-print-token` at the root of the main checkout.
The builder finds it there even when run from a linked worktree. A missing or
empty file stops the build. The token goes into the image as a root-owned
file with mode 0600. Both source archives and `/opt/smartspot` exclude it.

Run the offline tests, then build from the worktree root. The image includes
Pico. The temporary bench radio uses CW. Release builds refuse this flag.

```sh
python3 -B image/bench-print/test_bench.py
image/bench-print/test-radio
SMARTSPOT_TARGET=pi4-ti SMARTSPOT_VOCODER=mbelib-neo SMARTSPOT_PICO=1 SMARTSPOT_BENCH_PRINT=1 image/build.sh
```

## Provisioning

The bench service runs on every boot. It leaves a configured hotspot alone.
On a fresh unconfigured card it waits for a connected Ethernet interface with a
usable IPv4 address, the machine hostname and a complete `SMARTSPOT-ACCESS.txt`.
It records the provisioning boot ID in the bench directory and syncs the
filesystem before submitting either job. A power cut can therefore leave
a label missing but cannot cause a second copy. A service restart on the
same boot skips both printing and radio. If power fails before the marker
is created, provisioning is still pending.

Both requests use that Ethernet interface. Each request sends
one JSON text job to
`https://rf-guru-labels-cli-607123754720.europe-west1.run.app/v1/print/text`
for `brother-bleukenweg-large` (Brother QL-820NWB, Large label Bleukenweg,
38 × 90 mm). The labels print in this order, with each item on its own line.

1. `Wi-Fi`, network name, passphrase
2. Machine hostname with one `.local` suffix, setup code

The service reads the bearer credential from the installed root-only file.
It passes the authorization header through an anonymous file descriptor
and the JSON through standard input. Each job asks for one copy and waits
for confirmation. Its request ID combines the Linux boot ID with `-wifi`
or `-setup`, giving the same label the same ID if replayed during that boot.

The service submits each job once, even if the other fails. Only a response
with status `printed` confirms a label. If either label is unconfirmed,
the service writes one line without credentials to
`SMARTSPOT-PRINT-ERROR.txt` on the boot partition and continues. A queued
job may still print later.

## Radio on every unconfigured boot

After both label attempts on the first boot, and without waiting for Ethernet
on later boots, the service starts the private radio if the real callsign
is still empty or `N0CALL`. Only its configuration in `/run` contains the
temporary ID `ON6URE`. It uses the normal board and TI audio checks and
private networking.

The bench controller sends both profiles from the Radio defaults table
in one command. The private TI radio selects the profile by the board band
pins and writes input, line-out and converter before keying. UHF uses
47, 6, 125 and VHF uses 57, 7, 125. It checks readback once. A failed
or stale readback produces one warning and transmission continues.
Unknown band pins or a failed write keep PTT off. The Radio page and
setup's first-boot save run independently. The bench adjustment leaves
saved levels intact.

The private program runs without network clients. It loads the full
`THE PARROT IS STARTING DE ON6URE` waveform before keying. Once ALSA
accepts the complete clip with nonzero samples, the parrot listens for
an over. The squelch line gates recording directly, including test tones.
The radio buffers the decoded over before replay and stays armed for
further overs. While this simplex module transmits, changes on the
squelch line cannot cut off the clip. The receiver checks the line again
after the carrier drops.

Check `journalctl -b -u smartspot-bench-radio` for the CW sample count,
receive events and replay completion. The controller checks for a completed
replay separately from arming. The sample counts tell what ALSA accepted.
Use an RF analyzer to check actual deviation.
No timeout, playback or label result triggers shutdown or removal of any
installed files.

Saving a real callsign through setup starts the stock `smartspotd.service`.
Systemd stops the conflicting bench radio before the stock daemon takes
the radio. The bench controller also watches the real configuration for a
manual change. On a configured boot it exits without starting either radio
or sending labels, even if the stored callsign itself is `ON6URE`.

## Factory reset

On the bench image, sign in and choose **Factory reset** beside **Save**
in the System page's Callsign card. Confirm to stop the radio, restore
`N0CALL` and restore the image's audio, TX, radio and CTCSS sections.
Wi-Fi, hostname, setup code and the label marker remain. Reboot for the
first-boot levels, CW and parrot again.
