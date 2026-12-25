# Vocoders: the software default, and the hardware stick as a manual fallback

**Status in one paragraph.** The digital-voice modes use a **software vocoder by
default and need no DV stick**: the daemon loads a plugin built from mbelib-neo v2.6.15
(`contrib/vocoder-plugins/mbelib-neo/`), which encodes and decodes both codecs.
The repository contains no speech codec: the plugin is built from pinned source the
builder supplies, and the build checks every file of it against the digest lists of
those revisions. The DVSI AMBE-3000 stick remains supported, but only when the config
asks for it. In simulation (fake peers, real protocol framing) all three modes receive
and transmit through the real codec. **None of this has been heard on a real radio or
checked against a DVSI chip, and for D-STAR no independent decoder confirms the
encoder**; see §5 for the licences and the patent notice that come with the codec.

**Which build has which vocoder.**

| Build | Vocoder | Digital modes work |
|---|---|---|
| plain `make` | the mbelib-neo plugin, from pinned codec source the builder supplies | without a stick |
| `make VOCODER_BACKEND=none` | the plugin loader, no plugin | with a stick (`[vocoder] backend = hardware`) |
| card images (`image/`) | as [`image/README.md`](../image/README.md#building) says for each | |

Which backend the daemon uses, and whether it falls back from one to the other, is
a separate setting (`[vocoder]`); choosing a backend enables no link. What a binary
that contains the plugin has to carry is in §5.

The evidence below is of four kinds, kept apart: (1) offline tests with simulated
peers and a simulated stick, (2) the codec's frames decoded by another decoder (the
encoder comparison), (3) a reflector or peer accepting what was sent, (4) a station
on the air understanding it. Only (1) and, for AMBE+2, (2) are recorded here.

## 1. What the daemon actually uses

| Mode (backend) | Codec | Bits | Frame | FEC inside the 72-bit frame | Who does the FEC |
|---|---|---|---|---|---|
| DMR / BrandMeister (`src/bm/`) | AMBE+2 3600x2450 | 49 info + 23 FEC | 9 bytes per 20 ms, three per DMR burst, interleaved by `dmr.c`/`dmrtx.c` | Golay(24,12) + Golay(23,12) scrambled by a sequence seeded from the first word; 25 bits unprotected | the vocoder (stick rate index 33), in both directions |
| YSF / Fusion DN, V/D mode 2 (`src/ysf/`) | the same AMBE+2 frame | 49 info | five per YSF frame; `ysf_frame.c` strips the FEC, re-protects the 49 bits its own way (repetition + whitening) and rebuilds the DMR-layout frame on receive | as DMR at the vocoder; YSF's own on the air | vocoder for the 72-bit frame, `ysf_frame.c` for the air format |
| D-STAR (`src/dstar/`) | AMBE 3600x2400 (the maker's "AMBE+" generation) | 48 info + 24 FEC | 9 bytes per 20 ms after each DCS/DSVT header | two Golay(24,12) words, the second scrambled; 24 bits unprotected | the vocoder (stick custom rate words) |

The two codecs are different bitstreams; one does not decode the other. IMBE
(P25 full rate, YSF VW) is not used. Analog paths (SvxReflector/Opus, AllStar,
EchoLink/GSM) do not touch any of this and are unchanged.

Encode and decode are separate jobs with separate requirements. A library that
only decodes gives a receive-only hotspot; it is not a replacement for the stick.

## 2. The seam

`vocoder_t` (`src/vocoder/vocoder.h`) owns the backends; each user (BrandMeister,
D-STAR, Fusion) opens a `vocoder_stream_t`. There are four routes — codec ×
direction — and each goes to the first backend in the configured order that can
do it:

```
[vocoder]                     # optional; this is what you get without it
backend = software            # also: hardware | software,hardware | hardware,software
plugin  =                     # empty = the plugin installed with the daemon
                              # (/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so)
```

* **The default is software, with or without the section.** A config written
  before the section existed gets the software vocoder; nobody has to opt in.
  In software mode no stick is probed, opened or required: `ambe_device` /
  `ambe_baud` are ignored (a pinned device is mentioned once in the log), and
  the daemon never falls back to a stick by itself — not when the plugin is
  missing, not when it is turned away, not when it only decodes.
* **Fail closed.** If the plugin is absent, of another ABI, not a plugin, or
  fails its known-answer tests, the digital modes that need it are disabled at
  start with a reason and a pointer to `smartspotd -V`; the analog modes run as
  usual. A direction that fails alone is disabled alone (receive-only is
  announced as such; transmit is refused, never faked).
* **Selecting a vocoder enables nothing.** DMR, Fusion and D-STAR are off until
  their own sections say `enabled = on`; `[vocoder]` cannot connect or transmit.
* **Rollback to the stick is manual:** `backend = hardware`. `software,hardware`
  and `hardware,software` give per-route fallback between the two for those who
  want both. `[vocoder]` cannot be set through the control API.
* **`smartspotd -V`** loads the configured plugin, runs its self-tests and
  prints the four routes; exit 0 means receive and transmit for both codecs
  with no stick. It touches no radio, sound card, serial port or network.
* Build: plain `make` compiles the loader and builds the plugin from the pinned
  sources (see the plugin's README); without them it stops and says what to
  get. `make VOCODER_BACKEND=none` builds the daemon without a plugin;
  `make VOCODER_PLUGIN=0 VOCODER_BACKEND=none` is the legacy binary with no
  loader at all (then only `backend = hardware` can work).
* A route with no backend is reported, not hidden: the log says which of
  decode/encode each mode has; a backend without an encoder logs
  `RECEIVE-ONLY` and refuses transmit audio (no header, no voice, no
  terminator goes out); without a decoder no talker is announced and nothing
  is played. Silence is never substituted for a failed frame.
* Failover: after 25 consecutive hard failures a route moves to the next
  backend in the list. A software route with no alternative is disabled until
  restart; a hardware route with no alternative keeps trying (a stick can come
  back). "Busy — the other mode has the chip" is not a failure.
* Every frame a software encoder returns is checked against the codec's FEC
  before it may be sent; a frame that is not a code word is dropped and counted.

### Plugin ABI (`src/vocoder/vocoder_plugin.h`, version 1)

One exported symbol, `smartspot_vocoder_plugin_v1`, pointing at a descriptor:
name, version, licence, origin, per-codec capability bits, flags, and
`open(codec)`, `close`, `decode(ctx, frame[9], pcm[160])`,
`encode(ctx, pcm[160], frame[9])`. Calls are serialised unless the plugin sets
`SSV_FLAG_THREADSAFE`. `src/vocoder/ambe_fec.[ch]` gives an adapter the
information bits so it needs no FEC code of its own.

### What a plugin is trusted with

A plugin is code running inside the daemon with all of its privileges; its
constructors run at load time, and it parses bytes that arrive from the network.
The loader therefore accepts only an absolute path that resolves to a regular
file owned by root or the daemon's user, not writable by group or others, in
directories with the same property all the way up. It cannot make the code
trustworthy; reviewing what you load is the operator's job.

### Known-answer tests at load

Each advertised capability must pass before it gets a route:

* decode — the "nothing to say" frames come out quiet; a voiced frame built from
  the codec's bit allocation comes out loud and periodic at the named pitch
  (AMBE+2 codes 40 and 90, to the sample; D-STAR codes 100 and 115 within −5 %/+3 %);
* encode — silence in gives valid frames; a 200 Hz tone gives valid frames whose
  pitch field says 100/200/400 Hz (±12 %) in most frames.

These catch a mislabelled, deaf, stuck or wrong-codec plugin. They are **not**
proof of interoperability with the DVSI chip, and say nothing about how speech
sounds. No recording made by a chip is in this repository (none is available
under terms that would allow it).

## 3. What has been tested, and what has not

Offline tests live in `tests/vocoder/` (`make test`; needs no radio, stick,
network or libgpiod). The stick is a simulated device on a pseudo-terminal, the
plugin fixtures use a *toy* pitch-only codec that is not a vocoder, the
reflectors are sockets on 127.0.0.1.

| Path | Receive (decode) | Transmit (encode) | Proven with |
|---|---|---|---|
| Hardware stick, all three modes | passes | passes | a **simulated** stick; no real stick was attached |
| Seam with a software plugin, all four routes, no stick | passes | passes | the **toy** fixture — proves routing, refusal, failover, concurrency; not a codec |
| External mbelib 1.3.0 adapter, AMBE+2 (DMR, YSF) | passes with no stick | **not available** (library has no encoder) | synthetic frames; real decoder |
| External mbelib 1.3.0 adapter, D-STAR | passes with no stick | **not available** | synthetic frames; real decoder |
| **Default: mbelib-neo 2.6.15 plugin, AMBE+2 (DMR, Fusion DN)** | passes with no stick | passes with no stick | real encoder and decoder through the BrandMeister and Fusion workers against simulated peers; frames from the bit allocation on receive; pitch field and FEC checked on transmit. In the separate encoder comparison its frames also decoded on mbelib 1.3.0 |
| **Default: mbelib-neo 2.6.15 plugin, D-STAR** | passes with no stick | passes with no stick | the same, through the D-STAR worker. **Self-consistent only: no independent decoder agrees with this encoder** |

`test_default.c` covers the selection itself: no section → software, zero
stick attempts (a simulated stick is plugged in throughout and is never
touched), and every way the default plugin can be missing or wrong.

Nothing was verified on the air, against a reflector, or against a real chip.
The simulated results above say the daemon's paths and the codec work together;
they do not say a radio will decode it. D-STAR encode was self-consistent in the
tested setup. Independent decode and peer acceptance remain unverified here.

Limits of the mbelib result: frames are synthetic (pitch, voicing and gain
fields set, the rest zero); its D-STAR pitch table is its authors' approximation
and differs by up to about 3.5 % from the table a newer fork says was measured
on a chip; it synthesises no tones (tone frames are played as silence by the
adapter); it reads one float beyond an array inside its own parameter struct
(the sanitizer build of the adapter leaves that one check off).

## 4. Candidates (not bundled)

Licences as found in each candidate's source at the commit named; "verified here"
means its source was read or run for this document.

| Candidate (commit) | Licence as found | Decode | Encode | Notes |
|---|---|---|---|---|
| szechyjs/mbelib `9a04ed5c` (1.3.0) | ISC; README carries a patent notice | AMBE 3600x2400, AMBE+2 3600x2450, IMBE — **verified here by running it** | none — **verified here** (no encoder in the source) | unmaintained since 2019; adapter in `contrib/vocoder-plugins/mbelib/` |
| arancormonk/mbelib-neo `ee5c8c34` (v2.6.15) | GPL-2.0-or-later (encoders), ISC (mbelib heritage); pffft-neo dependency | both codecs — **verified here by running it** | both codecs — **verified here by running it** | **the default backend**, built by `contrib/vocoder-plugins/mbelib-neo/` with its TETRA codec left out. Its own record says no encoding of it was played on a DVSI decoder and that patent clearance is not established |
| boatbod/op25 `a43e6cd8` | encoder GPL-3.0-or-later, decoder ISC, no licence file | yes | AMBE half-rate and D-STAR | alternative encoder; a C++ dependency |
| nostar/md380_vocoder | wrapper GPL, codec is a radio firmware image fetched at build | — | — | **excluded**: vendor firmware |
| nostar/DroidStar | tags only; hundreds of codec files without stated origin | — | — | **excluded** until its origin is documented |
| codec2 | LGPL-2.1 | — | — | a different codec; cannot interoperate |

A plugin boundary is not a licence boundary. A plugin loaded into the daemon
forms one program with it under the GPL's usual reading, so a plugin that is
*distributed* must be GPL-compatible. An operator who builds and loads one
privately distributes nothing.

## 5. Licences, notices and patents

Nothing in this section is legal advice. It records what this repository contains and
what the codec's own sources say.

* **In this repository:** no codec source, binary or vendor test vector.
  `contrib/vocoder-plugins/mbelib-neo/` holds an adapter written for SmartSPOT, a
  build recipe and the digest lists of the pinned sources. The daemon never fetches a
  codec.
* **What the plugin is built from**, as those sources state it:

  | Component (commit) | Licence as stated in the source | Licence files there |
  |---|---|---|
  | mbelib-neo v2.6.15 (`ee5c8c3434079a4d8c892751b6ac18758df09eb5`) | GPL-2.0-or-later (the SPDX tag of every source file the plugin is built from); parts from mbelib carry the ISC notice of "mbelib Author" (2010) | `LICENSE`, `LICENSES/GPL-2.0-or-later.txt`, `LICENSES/ISC.txt` |
  | pffft-neo (`fd97fd6368c3fbf392b27671140aee0c95d9f587`) | GPL-2.0-or-later; 14 of the files in its `include/` and `src/`, which the plugin is built from, are GPL-2.0-or-later AND LicenseRef-PFFFT (a BSD-style licence; its copyright lines name Julien Pommier, Hayati Ayguen, Dario Mambro and the University Corporation for Atmospheric Research) | `LICENSE`, `third_party/pffft/LICENSE.txt`, `third_party/pffft/LicenseRef-PFFFT.txt` |

  mbelib-neo's TETRA codec, whose codebook data its README says retains its ETSI
  attribution, is not built (the plugin's build fails if any of it is read), and
  neither is its OP25 tooling.
* **What goes with a binary that contains the plugin.** The GPL asks for the
  corresponding source of both trees at those commits, or the written offer it
  describes; the PFFFT terms ask that redistributions in binary form reproduce their
  copyright notice, conditions and disclaimer. A plugin, package or card image that
  contains it therefore needs every licence file in the table and that source with it.
* **Patents.** mbelib-neo's README carries this notice (quoted as found; the link
  goes to the file at the pinned commit):

  > Use and distribution of the vocoders may implicate patents. The project has
  > not established third-party patent clearance; educational or research use is
  > not asserted as an exemption. AMBE+2 and TETRA remain enabled with the open
  > questions recorded in [the dated patent review](https://github.com/arancormonk/mbelib-neo/blob/ee5c8c3434079a4d8c892751b6ac18758df09eb5/legal/patents.md).

  This document adds no statement about patents, and none about where the plugin may
  be used or distributed. A file offered for download on a public page can be fetched
  from anywhere.

**Open before anyone relies on it:** (1) a test on a real Pi, per mode, with real
radios — above all D-STAR, where nothing independent confirms the encoder; (2) a
decode of its AMBE+2 frames by a DVSI chip or a real DMR/Fusion radio; (3) timing and
memory on the Pi (the ARM64 build has only run under emulation); (4) how tone frames
should be handled (the encoder sends DTMF and pure tones as tone frames); (5) the
library leaves a few kB per ended coding thread (its per-thread FFT plan has no
release call) — harmless for backends that stay up, see the plugin's README.

## 6. Things found on the way

Fixed, each with a regression test that fails on the previous tree:

* BrandMeister padded the last burst of an over with all-zero bytes, which are
  not valid AMBE+2 frames; it now pads with the silence frame.
* A short or failed answer from the stick was sent on as a voice frame (all
  three modes).
* With a dead stick, headers and terminators were still sent with no voice.
* "Yielding the chip to the other mode" and "the chip failed" were the same
  return value.
* `ysf_put_call10` read past the end of a short callsign string (found by the
  address sanitizer; output unchanged).

Left as they were:

* Two streams of the same codec share the one chip's decoder state.
* A Fusion talker that starts within about 10 ms of linking is announced twice.
* With hardware only and a dead stick, incoming talkers are still announced.
* The comment calling the scrambler table in `ysf_frame.c` "not algorithmic" is
  wrong: it is the 16-bit sequence in `ambe_fec.h`.
* `dmr_tx_selftest` / `dstar_selftest` are not reachable from the command line.
* About 0.4 % of random nine-byte strings pass the FEC by chance; that is the
  code's property, not a defect.
