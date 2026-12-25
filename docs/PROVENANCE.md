# Source provenance

What in this repository comes from elsewhere: from which project and revision,
under which notice, and what was checked. [`NOTICE`](../NOTICE) has the notices
themselves. The card image keeps its own inventory in
[`image/PROVENANCE.md`](../image/PROVENANCE.md). Written 2026-12-20 for the 1.0.0
source.

Words used here:

- **taken** or **ported**: code or data copied from the named file, or translated
  from it to C;
- **follows**: the same method or values, written anew;
- **checked against**: compared; nothing was copied;
- **blob**: the git object id of an upstream file at the revision named.
  `git rev-parse <revision>:<path>` in a clone of that project gives the same id.

## 1. Code taken from other projects, with its notice

| SmartSPOT file | Project, revision | What was taken | Notice |
|---|---|---|---|
| `src/dstar/dstar_frame.c` | MMDVMHost `e7757d2` | the D-STAR constants (null AMBE, sync, filler, scrambler, end), the 41-byte header layout, the CRC-16/X-25 header check, the slow-data text blocks and the frame sequence (§3) | GPL-2.0-or-later, quoted in the file |
| `src/bm/dmrtx.c` | MMDVMHost `e7757d2` | the codes and framing of the DMR voice transmitter: Hamming, BPTC(196,96), Golay(20,8), QR(16,7), Reed-Solomon(12,9), the slot type, the full LC and the embedded signalling | GPL-2.0-or-later, quoted in the file |
| `src/bm/dmr.c` | MMDVMHost `e7757d2` | the BS-sourced sync patterns, the QR(16,7) table, the layout of the IDs in the LC. Its receive checks are written from ETSI TS 102 361-1 and -2 | GPL-2.0-or-later, quoted in the file |
| `src/ysf/ysf_frame.c` | MMDVMHost `e7757d2`; MMDVM_CM `7328c9e` | the FICH coding (field packing, interleave, convolutional code, Viterbi decoder, CRC), the AMBE+2 bit tables, and the regrouping of the 49 voice bits from MMDVM_CM's `DMR2YSF/ModeConv.cpp`. The Golay arithmetic, whitening, data channels and voice channel are written from the Yaesu specification (revision 1.02, 2015); the file's header separates the two kinds | GPL-2.0-or-later, quoted in the file |
| `src/vocoder/ambe_fec.c` | MMDVMHost `e7757d2` | the DMR_A, DMR_B and DMR_C bit-position tables, and the pattern of the D-STAR tables as arithmetic. The Golay code and the scrambler are computed, not taken | GPL-2.0-or-later, quoted in the file |
| `src/refmsg.h` | SvxLink `cba03b3` | the message type numbers and the protocol version of `ReflectorMsg.h` | GPL-2.0-or-later, quoted in the file |
| `src/echolink/echolink.c` | SvxLink `cba03b3` | the RTCP SDES and BYE code of `src/echolib/rtpacket.cpp` | that file has none; the opening of SvxLink's `COPYRIGHT` is quoted |
| `src/txfilter.c` | TAP-plugins `8564022` | presets 4 and 13 of `tap_dynamics_presets.h`, value for value; the envelope and curve interpolation of `tap_dynamics_m.c` and `tap_utils.h` | GPL-2.0-or-later, quoted in the file |
| `src/allstar/g726.c`, `g726.h` | GNU Radio `651667e` (`gr-vocoder/lib/g7xx/`) | Sun's G.721 ADPCM reference code (`g72x.c`, `g721.c`, `g72x.h`): the 32 kbit/s linear path | Sun's notice, quoted in `g726.c` |
| `src/allstar/allstar.c` | GNU Radio `651667e` | `ulaw2lin`, `lin2alaw` and `alaw2lin` follow Sun's `g711.c`. `lin2ulaw` is the widely copied 16-bit µ-law encoder; which copy it came from is not recorded | Sun's notice, quoted in the file |

The upstream files, at those revisions:

| Project | Repository, revision | File | Blob |
|---|---|---|---|
| MMDVMHost | https://github.com/g4klx/MMDVMHost `e7757d2bc825287318c8ca51f6039ba92f21fc08` | `DStarDefines.h` | `3df93d8f053f70ec7eb4ed739b2654b8c857df38` |
| | | `DStarHeader.cpp` | `a74c36c711d80eb62f1f312560d89872b6705890` |
| | | `DStarSlowData.cpp` | `2a392443a18e70c7841b149530d00fac733b0bc3` |
| | | `DStarNetwork.cpp` | `70ba920bd074d6c1bbda7aeeabb51e890d7c4fe1` |
| | | `CRC.cpp` | `fce82ac2d5a73062f9b601f657047c010eaacc50` |
| | | `Hamming.cpp` | `a0a6415fb3d9e0b94e65d995bc80f812d1d2343e` |
| | | `BPTC19696.cpp` | `667fc0aa9609bd6036f88b14bb784cf3b12e5814` |
| | | `Golay2087.cpp` | `a08d0d19139d4e4c4aff4aa744eb2098a413c0c6` |
| | | `QR1676.cpp` | `f2f1e63f0f608c64f0d440f722a414fa4ec849a7` |
| | | `RS129.cpp` | `144f6bda8d3ab7c688c80a5ca98fd848094b716a` |
| | | `DMRSlotType.cpp` | `96c0ea1c0299008fd91a1a6c72c4c5f0effbb104` |
| | | `DMRFullLC.cpp` | `31c7e53a5d55cc2460690e1f18664150a82ea3d7` |
| | | `DMRLC.cpp` | `ecfba19d7ab0c023aababb77b69fbba4fe95cf23` |
| | | `DMREmbeddedData.cpp` | `97e84910609e81f1661088b25d80931d050ecd41` |
| | | `DMREMB.cpp` | `89c4635e863744f6999348ed6167d63c060e8b22` |
| | | `DMRDefines.h` | `fed922b79915cddf2d58497b7195d8d9b77fd594` |
| | | `YSFFICH.cpp` | `333aad077ab3cbd04c27e812bb6199085083d590` |
| | | `YSFConvolution.cpp` | `8210bf1d72eeb6766c99f9668f1cebec35b0d681` |
| | | `YSFDefines.h` | `0efccc89a34b67343d613284a190bacc7c01541f` |
| | | `AMBEFEC.cpp` | `62e81aa45b2a329095169a095937a6a1c7f976bb` |
| MMDVM_CM | https://github.com/juribeparada/MMDVM_CM `7328c9e9532d29cf4d9d7d24541d57f825207be4` | `DMR2YSF/ModeConv.cpp` | `5c9c35889a8e4945517fb31db17930ee71d2a214` |
| SvxLink | https://github.com/sm0svx/svxlink `cba03b33a0b1e83c124da3ab30cff39c7d430ffa` | `src/svxlink/reflector/ReflectorMsg.h` | `a17881b19dbea7ee8f80c249ea709d96b655519d` |
| | | `src/echolib/rtpacket.cpp` | `7329e30111bc56305e4b6bf0c4a20868eb199496` |
| | | `COPYRIGHT` | `2fa0b161f4a1892641413cbe47f389b4587a747a` |
| TAP-plugins | https://git.hq.sig7.se/tap-plugins.git `85640223047d49a305e90ba1b92303eb066ba474` | `tap_dynamics_presets.h` | `317c45746a56755d6dc543a8a5aca56a2ea5610e` |
| | | `tap_dynamics_m.c` | `533178647d36291f1cdf7b370d99d03658353c21` |
| | | `tap_utils.h` | `ee20df0b1decdb3367514e3233b55f774c09c682` |
| GNU Radio | https://github.com/gnuradio/gnuradio `651667e0ebfcf005ee8ef33903ac7eb6781ee573` | `gr-vocoder/lib/g7xx/g72x.c` | `cadcf7707f32b0b498edeec4812e1b07094701bd` |
| | | `gr-vocoder/lib/g7xx/g721.c` | `dd0f930e15da077ac9b851d3b23cf57f0b69ea23` |
| | | `gr-vocoder/lib/g7xx/g72x.h` | `86dcadd217754b87ba4e81a994230f5123f11c0e` |
| | | `gr-vocoder/lib/g7xx/g711.c` | `e73739892417925a7c1b37fd2189eae5a3017b1b` |

## 2. What was checked

- **The notices.** Every notice quoted in a SmartSPOT file was compared with the
  upstream file at the revision named. The 24 MMDVMHost, MMDVM_CM and TAP-plugins
  files above carry the same GPL-2.0-or-later notice, word for word, under their own
  copyright lines. The four Sun files carry the same Sun notice.
- **The grants in MMDVMHost.** At `e7757d2`, 160 of its source files carry the
  GPL-2.0-or-later notice, 17 a GPL version 2 notice without "or later", `BCH.cpp`
  a non-commercial notice and `Golay24128.cpp` none. Every MMDVMHost file in §1 is
  among the 160.
- **Overlap with the files outside those terms.** `dstar_frame.c`, `dmrtx.c`,
  `dmr.c`, `dmr.h`, `ysf_frame.c` and `ambe_fec.c` were compared, comments
  removed, with those 19 MMDVMHost files. The comparison looked for runs of eight
  numbers in the same order (tables) and for identical code lines of 24 characters
  or more, and discounted what the 160 GPL-2.0-or-later files also contain. No
  code line was found. The only numeric match was in `dstar_frame.c`: the array
  indices 0 0 0 1 1 1 2 2 of three XOR statements (line 140), a sequence that
  `DStarControl.cpp` also contains. Compared the same way with ircDDBGateway's
  `DStarDefines.h`, `SlowDataEncoder.cpp` and `CCITTChecksum.cpp` (revision
  `f5ab9f7c93c6f28147b84a8f9667f6cc4c027eaa`, GPL version 2 without "or later"),
  `dstar_frame.c` showed nothing.
- **SvxLink.** `echolink.c` and `rtpacket.cpp` share 38 runs of eight numbers (the
  RTCP packet layout) and no code line. `refmsg.h` and `ReflectorMsg.h` share one
  run, the message type numbers 12 to 19.

## 3. D-STAR: what changed on 2026-12-20

Until then `dstar_frame.c` and `dstar_frame.h` said that their patterns and the
header layout were "taken verbatim from G4KLX's ircDDBGateway", whose files carry
a GPL version 2 notice without "or later". Each value is now named from the
MMDVMHost file in §1 that has it (GPL-2.0-or-later), and that notice is quoted.
The code itself was not changed, and the bytes on the air are the same:

- `make test-dstar` (`tests/dstar/dstar_frame_test.c`) checks the constants, the
  header fields and check sum, the slow-data message, the CRC check value 0x906E
  and a sweep of 20,000 cases. Its expected values were recorded from the
  implementation before the change; it passes on that one and on this one.
- Thirteen deliberate faults (in each constant, the CRC parameters and byte
  order, a header field offset, the callsign length, the text tag, the cycle length
  and the text block offsets) each make the test fail.
- Built before and after, the five functions that make the frames have the same
  machine code and the read-only data is the same. Only the self-test's sample
  callsigns differ.

## 4. Statements outside the licence notices

The READMEs of two of the projects in §1 say more than the notices in their files:

- MMDVMHost (`e7757d2`): "This software is licenced under the GPL v2 and is
  primarily intended for amateur and educational use."
- MMDVM_CM (`7328c9e`): "This software is licenced under the GPL v2 and is
  intended for amateur and educational use only. Use of this software for
  commercial purposes is strictly forbidden."

The files named in §1 carry the GPL-2.0-or-later notice quoted in `NOTICE`. This
document does not say how those statements and the notices relate.

## 5. Other projects named in the source

Comments in these files name projects that SmartSPOT came out of. "Published"
says whether the project's source and a licence are public.

| Project | Published | Files | What their comments say |
|---|---|---|---|
| AetherLink270-Base | no | `src/util.h`, `serial_worker.h`, `sa818.h`, `mixer.h`, `log.h`, `gpio.h`, `radio.h`, `opus_codec.h`, `audio.h`; `tools/ah-test.c` | forked verbatim, or forked and retuned; `ah-test.c` ported from its `tools/aether-test.c` |
| SVXConnect-OSX | no | `src/refmsg.h`, `reflector.h`, `refcrypto.h`, `pki.c`, `pki.h`, `tls.c`, `tls.h`, `srv.h`, `jitter.h`, `audio.c`, `config.h`; `config/smartspotd.conf.example` | mirrors or matches its Swift code: a C client of the same SvxReflector protocol |
| SvxLink-Bridge | no | `src/dstar/dcs.c`, `dcs.h`, `dstar_frame.c`, `dstar_frame.h` | ported from it. `src/ysf/ysf_proto.c` also says that an "svxbridge" configuration loader was dropped, without naming the project |
| SVXBridge | not found | `src/bm/resample.h`; the `SVXBRIDGE_*` include guards of `src/bm/ambe.h`, `dmr.h`, `homebrew.h`, `talker.h` | `resample.h` extracted from its `brandmeister-mmdvm` reference `audio.c` |
| Analog-HotSPOT-SVXLink | yes: GPL version 3 licence text, no "or later" statement (`3db45fa`) | `bootstrap.sh`, `src/mixer.h`, `src/detect.h`, the Maidenhead function of `web/app.js` | adapted from, equivalent to, or the same map as its scripts |
| TailChaser | yes: GPL-3.0-or-later (`d18734d`) | `src/rxnorm.h` and `rxnorm.c` (the same receive normaliser, checked bit for bit against its `src/audioproc.c` by `make -C tests/radio norm-parity`, which compiles that file from a TailChaser checkout; none of it is in this repository); `src/txlevel.h` and `txlevel.c` (the same leveller for what it transmits with its look-ahead, transmit ceiling and announcement limiter, checked bit for bit by `make -C tests/radio tx-parity`, which compiles its `src/audioproc.c` and, in the build directory only, the announcement limiter cut out of its `src/engine.c`; none of it is in this repository); `src/voicegate.h` (the idea only); the S-meter scale of a simplex station; the look of `web/style.css` | named in each file |

For the projects that are not published, no licence or authorship statement is
published, and this document makes none.

## 6. Other measurements

- **`web/style.css`** and OpenHamClock's `themes.css` (MIT, revision
  `51ef9406b0a89992d44afded9b4f2fc43bf41648`): one of the 18 colours of
  `style.css` (`#f0b429`) is also among OpenHamClock's 182; no font name is shared.
  Nothing else was compared, and no notice is needed for a colour value.
- **Test speech.** `tests/radio/speech/` holds four CMU ARCTIC recordings and their
  licence, `COPYING` (sha256
  `469adc0262e10d84fb9658fa6181c883586415b5692f6bfbc2fde65dfc63f5c5`).

## 7. What `bootstrap.sh` downloads

- The WM8960 driver, from https://github.com/waveshare/WM8960-Audio-HAT at commit
  `d4915ac97730e78e43f985dabcf3903e85eb8b0a`, fetched by that commit and checked
  before its installer runs.
- Only with `SMARTSPOT_PIPER=1`: Piper's `piper_linux_aarch64.tar.gz` of release
  2023.11.14-2, checked against sha256
  `fea0fd2d87c54dbc7078d0f878289f404bd4d6eea6e7444a77835d1537ab88eb` before it is
  unpacked. The archive contains no licence file, though it carries the espeak-ng
  and ONNX Runtime libraries. No voice is downloaded; whoever installs one chooses
  it and its terms.
- Debian packages, through `apt`.

## 8. Everything else

The other files in `src/`, `web/`, `tools/`, `tests/`, `config/` and `systemd/`
name no outside origin. The software vocoder plugin is built from sources outside
this repository; [`VOCODER.md`](VOCODER.md) §5 says which, under what licences,
and what a binary of it has to carry.
