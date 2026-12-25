# mbelib-neo vocoder plugin — the default software vocoder

This directory holds an adapter and a build recipe, not a codec. Nothing of
mbelib-neo or pffft-neo is in this repository, and nothing is downloaded by any
Makefile: whoever builds supplies both source trees, and the build checks every
file of them against the digest lists here. The plugin that results contains
GPL-2.0-or-later code and implements AMBE speech coding. What has to go with a
binary of it, and the patent notice of mbelib-neo, are under "Licences and
notices" below and in `docs/VOCODER.md` §5.

What it does: encode and decode, AMBE+2 3600x2450 (DMR, Fusion DN) and AMBE
3600x2400 (D-STAR), behind SmartSPOT's plugin ABI v1. With it installed the
daemon needs no DV stick.

## Sources (pinned)

| What | Revision | How to check |
|---|---|---|
| `arancormonk/mbelib-neo` | tag `v2.6.15`, commit `ee5c8c3434079a4d8c892751b6ac18758df09eb5` | `git rev-parse HEAD` in the checkout |
| `arancormonk/pffft-neo` (its FFT) | commit `fd97fd6368c3fbf392b27671140aee0c95d9f587` | archive sha256 `1bc556eba591b0d69c177e502c94eed0a9604c21fe5702d21e6c93726a6e4221` (the value mbelib-neo itself pins in `tools/ci-dependency-pins.env`) |

```
git clone https://github.com/arancormonk/mbelib-neo /usr/local/src/smartspot-vocoder/mbelib-neo
git -C /usr/local/src/smartspot-vocoder/mbelib-neo checkout --detach ee5c8c3434079a4d8c892751b6ac18758df09eb5
# pffft-neo: fetch https://codeload.github.com/arancormonk/pffft-neo/tar.gz/fd97fd6368c3fbf392b27671140aee0c95d9f587,
# compare its sha256 with the value above, unpack to /usr/local/src/smartspot-vocoder/pffft-neo
```

Those two paths are the top-level Makefile's defaults; anywhere else works with
`make MBELIB_NEO_DIR=... PFFFT_DIR=...`.

## Build

From the repository root, plain `make` builds the daemon and this plugin
(`build/vocoder-plugin/smartspot-vocoder-mbelib-neo.so`); `make install` puts
it at `$(PREFIX)/lib/smartspotd/`, where the daemon looks by default. Here:

```
make MBELIB_NEO_DIR=/path/to/mbelib-neo PFFFT_DIR=/path/to/pffft-neo [OUT=dir] [CC=aarch64-linux-gnu-gcc]
```

The build

1. compares every file it can compile or include with `mbelib-neo-ee5c8c34.sha256`
   and `pffft-neo-fd97fd63.sha256` (66 + 4 and 30 files) and refuses other
   source (`PIN_CHECK=0` overrides; the plugin then calls itself UNVERIFIED);
2. compiles upstream's own source list **minus the TETRA codec**
   (`src/tetra/*`; its tables live there and in `src/internal/tetra_*`). Upstream
   has no switch for this. The digest lists do not name those files;
3. links with no undefined symbol and one exported symbol;
4. fails, and removes the plugin, if the compiler read any file with "tetra"
   in its name, if any `tetra`/`acelp` symbol is in the result, or if more than
   `smartspot_vocoder_plugin_v1` is exported.

Compiler settings follow upstream's Release build for GCC (`-std=gnu99 -O3
-fexcess-precision=fast`, pffft's own SIMD selection) without `-march=native`
and without the AVX2 run-time dispatch, so one architecture gives one binary
behaviour. IMBE (P25) units are compiled because the library's core refers to
them; the plugin offers no IMBE.

## What is and is not shown

`tests/vocoder/test_mbeneo.c` (run by `make test` when the sources are present)
loads this plugin through the real loader and runs the real encoder and decoder
through the seam and through the BrandMeister, Fusion and D-STAR workers against
simulated peers. That shows the plugin, the framing and the daemon paths work
together. It does not show that a DVSI chip or a real radio agrees:

* AMBE+2: frames also decode on an independent free decoder (mbelib 1.3.0);
  no chip or on-air check has been made.
* **D-STAR: no independent decoder confirms this encoder**, and this decoder's
  pitch table differs by about 3 % from the nominal law other free decoders
  use. Treat D-STAR as unconfirmed until it has been heard on a real radio.

## Two things the library does per thread, not per stream

* **Noise of muted frames.** The library draws it from a generator owned by
  the calling thread. The adapter re-seeds that generator from the stream's own
  frame count before every decode, so a stream's audio depends on that stream
  alone (`test_mbeneo.c` fails without this).
* **One FFT plan per thread, never released.** A thread that has coded a frame
  and then ends leaves a few kB behind (measured by LeakSanitizer; upstream has
  no call to free it). The daemon's coding threads are its backend workers, one
  per enabled backend, alive as long as the backend — so this is a one-off
  cost, growing only if backends are stopped and started over and over.
  `make test SAN=1` suppresses exactly this report, for this suite only.

## Licences and notices

As the pinned sources state them (every file named here is in the digest lists,
so the build has checked it):

| Component | Licence | Files that carry it |
|---|---|---|
| mbelib-neo | GPL-2.0-or-later (the SPDX tag of every source file the plugin is built from) | `LICENSE`, `LICENSES/GPL-2.0-or-later.txt` |
| mbelib-neo, parts from mbelib | ISC, "Copyright (C) 2010 mbelib Author" | `LICENSES/ISC.txt` |
| pffft-neo | GPL-2.0-or-later; 14 of the files in `include/` and `src/` also LicenseRef-PFFFT (BSD-style) | `LICENSE`, `third_party/pffft/LICENSE.txt`, `third_party/pffft/LicenseRef-PFFFT.txt` |

A binary of the plugin, or a package or card image with it, needs all of these
files and the corresponding source of both trees at the pinned commits (or the
GPL's written offer of it): the GPL asks for the source, and the PFFFT terms ask
that binary redistributions reproduce their notice, conditions and disclaimer.
mbelib-neo's README says that use and distribution of the vocoders may implicate
patents and that its project has not established third-party patent clearance;
`docs/VOCODER.md` §5 quotes that notice in full.

## Trust

The daemon loads the plugin only from an absolute path that resolves to a
regular file owned by root (or the daemon's user), not writable by group or
others, in directories with the same property all the way up. `smartspotd -V`
prints whether it loaded and which of the four routes passed their self-tests.
