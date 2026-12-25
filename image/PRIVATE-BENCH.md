# SmartSPOT — the private bench image

**Private. Experimental. For its owner's own bench. Not for handing out.**

This is the SmartSPOT SD card image (`image/README.md`) with one thing added:
the software vocoder plugin, so that DMR, Fusion (DN) and D-STAR can be tried
with no DV stick. Everything else is as in the image for everybody: nobody can
log in until the owner adds an SSH key, nothing is started and nothing
transmits before the owner has given a callsign, Tailscale is installed and
off, the unit goes for Ethernet first and starts its own setup network when it
finds no network.

## What is different from the image for everybody

| | image for everybody (`public`) | this one (`bench`) |
|---|---|---|
| vocoder plugin | none; no speech codec in the image | `/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so`, root's, mode 644 |
| built from | — | mbelib-neo v2.6.15 (`ee5c8c3434079a4d8c892751b6ac18758df09eb5`) and pffft-neo (`fd97fd6368c3fbf392b27671140aee0c95d9f587`), source given by the builder, every file digest-checked, never fetched; TETRA not built |
| codec source in the image | none | none (the licence texts that came with it are in `/usr/share/doc/smartspot/vocoder-LICENSES/`) |
| file name | `…-rpi-arm64.img.xz` | `…-rpi-arm64-PRIVATE-BENCH.img.xz` |
| console (`/etc/issue`) | — | says "PRIVATE BENCH IMAGE" |
| `image/verify FILE` | passes | **fails** (a speech codec, a vocoder plugin, the wrong profile) |
| `image/verify FILE --profile bench --plugin-sha256 …` | fails | passes only with exactly the plugin of its manifest |

Neither image holds the old decode-only mbelib adapter, OP25, Piper or a voice
model.

Both have the setup pages on port 80 of the unit's own network
(`http://<host name>.local/`, behind the setup code of the unit; `image/README.md`,
*The setup pages on your own network*), and behind the same sign-in the
dashboard at `/dashboard/` (*One address for the dashboard and the setup pages*;
for that the daemon's control port is on, on the unit itself only). That is the
same in every profile: it is not a bench extra, and it changes nothing about the
codec or the radio.

## Why it is not for handing out

- The plugin implements AMBE+2 and AMBE speech coding. Whether it may be
  distributed, and in which countries it may be used, is **not settled**: the
  provenance, patent and licence review of the project is open, and public
  release is on hold. Nothing in this image or its documents says otherwise or
  grants anything.
- The plugin is GPL-2.0-or-later / ISC code (mbelib-neo, pffft-neo) linked into
  one shared object. Its source is not in the image. For the owner, who built
  it, that is no distribution; for anybody else it would be one, with
  obligations nobody has met here.
- Earlier bench images carry SmartSPOT's source (`/opt/smartspot`) without a
  licence file: its own licence was chosen later, in December 2026
  (`LICENSE`: GPL-3.0-or-later for its original code). That choice clears
  nothing in this list: the plugin, its sources and these images stay on hold.
- D-STAR through this encoder has not been confirmed by any independent
  decoder, radio or DVSI chip. Nothing here was tested on the air.

## Building one

```
SMARTSPOT_PROFILE=bench \
SMARTSPOT_PRIVATE_BENCH=owner-only-not-for-distribution \
SMARTSPOT_MBELIB_NEO_DIR=/path/to/mbelib-neo \
SMARTSPOT_PFFFT_DIR=/path/to/pffft-neo \
SMARTSPOT_VERSION=<version> image/build.sh
```

All four settings are needed. Without the second the build refuses and says
why. The two directories are the builder's own copies of the pinned revisions
(`image/pins.conf`); the build compares every file the plugin is made from
with the digest lists in `contrib/vocoder-plugins/mbelib-neo/` and stops at
the first difference. There is no bench image without the plugin: where
`bootstrap.sh` on a Pi carries on without codec source, this build stops.
At the end of the build the daemon's own check (`smartspotd -V`) has to report
all four directions as passing, or no image is made.

A plain `image/build.sh` builds the image for everybody, as before, and
refuses the three bench settings.

## Checking one

```
image/verify FILE-PRIVATE-BENCH.img.xz --profile bench \
    --plugin-sha256 <the "vocoder plugin" line of FILE.manifest.txt> [--hostname NAME]
```

On the unit: `sudo smartspotd -V -c /etc/smartspotd/smartspotd.conf` (or as
any user who may read the configuration). It opens no radio, sound card,
serial port or network connection.
