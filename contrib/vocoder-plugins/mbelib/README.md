# mbelib adapter — receive only, built by you, from source you supply

This directory holds glue only: `mbelib_plugin.c` (written for SmartSPOT), a
Makefile and two checksum lists. **No file of mbelib is here**, nothing is
downloaded, the top-level build never enters this directory, and the card image
recipe leaves it out. mbelib is ISC-licensed and its README carries a patent
notice; `docs/VOCODER.md` §4 and §5 have what applies to the codec plugins.

What it gives: decode of AMBE+2 3600x2450 (DMR, YSF DN) and, when
`ambe3600x2400.c` is present, AMBE 3600x2400 (D-STAR). **It cannot transmit**:
mbelib has no encoder. With it and no stick the hotspot is receive-only for the
digital modes, and says so in the log.

```
make MBELIB_DIR=/path/to/mbelib OUT=/somewhere/outside/the/repo
```

The files in `MBELIB_DIR` are compared with the SHA-256 lists of the revision
this glue was written against (szechyjs/mbelib
`9a04ed5c78176a9965f3d43f7aa1b1f5330e771f`, release 1.3.0, ISC). Another
revision is refused unless you pass `PIN_CHECK=0`; the plugin then reports
itself as built from unverified source.

Tests: `make -C tests/vocoder test MBELIB_DIR=/path/to/mbelib BUILD=/scratch/dir`.

Known limits of the library itself are listed in `docs/VOCODER.md` §3.
