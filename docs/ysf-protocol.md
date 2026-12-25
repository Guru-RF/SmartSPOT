# YSF / Fusion (C4FM) backend notes (`src/ysf/`)

Implementation reference for the SLOT_FUSION backend. Mirrors the D-STAR backend
(`src/dstar/`) structurally; only the wire protocol + the C4FM FEC + the select-by-
bare-TG differ. **FEC source of truth: MMDVMHost** (Jonathan Naylor G4KLX; a local
clone was used) — `YSFFICH.cpp`, `YSFPayload.cpp`, `YSFConvolution.cpp`,
`Golay24128.cpp`, `CRC.cpp`, `YSFDefines.h`. Reflector protocol: MMDVMHost
`YSFNetwork.cpp` + YSFClients `YSFGateway/`.

Live target: **europelink.pa7lim.nl:42000**, **DG-ID/TG 18**, slot `*7`.
Validated: a 14-byte `YSFP` poll gets a `YSFP` echo back (link confirmed). ✅

> **As built (checked 2026-12-20 against the 1.0.0 source).** These are the notes for the
> first stage; all three stages of the plan below are built: link and keepalive,
> receive (FICH and voice decode, talker events) and transmit (header, voice frames,
> terminator with the end bit). The poll echo above confirms the link, not a QSO; an
> exchange with a station on the air is not recorded here. Since these notes:
>
> - **Links:** up to ten links in one engine (`ENGINE_MAX_LINKS`), with `[fusion]` …
>   `[fusion10]`. Fusion has no default DTMF slot; `*7` was one configuration. A
>   room is selected with `*<slot><room>#`.
> - **Rooms:** the selected room is sent to the reflector in a `YSFO` options
>   packet. The reflector relays that room at FICH DG-ID 0, so received traffic is
>   labelled with the selected room, not with its DG-ID. `default_tg` now defaults to
>   *parked*: nothing is played and no talker is raised until a room (0 = WORLD
>   included) is selected.
> - **Talker:** a new talker starts when the YSFD stream tag changes; its callsign
>   is the YSFD source field (SRC).
> - **Vocoder:** decode and encode go through the selected vocoder
>   (`vocoder_stream`: a DV stick or the software plugin, [`VOCODER.md`](VOCODER.md)),
>   not to the shared DV stick directly as in *Key decisions*.
> - **Linger:** how long a selection stays is the node-wide `[node] linger_sec`.
> - **Provenance:** `src/ysf/ysf_frame.c` states which parts were
>   written from the Yaesu specification, one receive rule kept as before, and which
>   were ported from MMDVMHost and MMDVM_CM, under their notices.
> - **Evidence:** `make test-ysf` pins the frame coding bit for bit,
>   offline. It does not show that a reflector or a radio accepted a transmission.

## Key decisions
- **AMBE: reuse `AMBE_MODE_DMR`** — YSF DN (V/D mode 2) voice is AMBE+2 2450×1150,
  byte-identical to DMR. ZERO changes to `ambe.c/ambe_shared.c`; call the existing
  `ambe_shared_encode/decode(voc, AMBE_MODE_DMR, buf9, AMBE_DMR_BYTES, …)`. Shares
  the one DVstick with BrandMeister + D-STAR (200 ms lease; tolerate decode `<0`).
- **Select by bare numeric TG** (DG-ID), echolink-style — no module-letter mapping.
- `slot_type_t`: APPEND `SLOT_FUSION` after `SLOT_ECHOLINK` (don't renumber).
  Bump `ENGINE_MAX_LINKS` to **9**.

## Reflector protocol (`ysf_proto.c`, clone of `dcs.c`) — UDP 42000
Callsigns are **EXACTLY 10 bytes, ASCII upper, SPACE-padded (0x20), never NUL**.
- **YSFP** (poll/link/keepalive, every 5 s): `"YSFP"` + 10-byte node callsign = 14 B.
  Link = send YSFP, wait for a datagram with tag `YSFP` (reflector echo).
- **YSFU** (unlink): `"YSFU"` + callsign = 14 B, send ×3, no reply.
- **YSFD** (data, fixed **155 B**): `[0..3]="YSFD"`, `[4..13]`=gateway callsign (RX:
  the 10-byte stream **de-dup tag**), `[14..23]`=SRC, `[24..33]`=DEST, `[34]`=control
  = `(end?0x01:0) | ((count&0x7F)<<1)`, `[35..154]`=the 120-byte C4FM frame.
- RX de-dup: latch the 10-byte tag at offset 4 on a stream's first frame; drop YSFD
  with a different tag until the end bit clears it. Skip `YSFS`/`YSFO`.

## C4FM frame (`ysf_frame.c`) — 120 bytes = sync(5) + FICH region + 5×18-B blocks
- Sync = `{0xD4,0x71,0xC9,0x63,0x4D}`. All bit ops MSB-first (`BIT_MASK_TABLE`).
- **FICH** (port `YSFFICH.cpp`): deinterleave 100 dibits → K=5 Viterbi (g1=0x19,
  g2=0x17, 96-bit chainback) → 4× Golay(24,12) `decode24128` → reassemble 6 bytes →
  verify CRC16-CCITT (poly 0x1021, init 0, finalXOR 0xFFFF over bytes 0..3). Fields:
  `FI=b0>>6&3` (0=HEADER,1=COMM,2=TERMINATOR), `DT=b2&3` (**0x02 = V/D mode2 = DN**),
  `FN=b1>>3&7`, `FT=b1&7`, **`DGID=b3&0x7F`** (= the talkgroup, e.g. 18).
  End-of-over = `FI==TERMINATOR` (or the YSFD `[34]` end bit).
- **VCH AMBE+2 extract** (port `YSFPayload.cpp processVDMode2Audio`): per the 5 VCH
  (offset 40, stride 144): deinterleave 104 bits (`INTERLEAVE_TABLE_26_4`: idx = r +
  c*4) → de-whiten (`WHITENING_DATA` 13 bytes) → 3×-repeat majority vote over bits
  0..80 (27 triplets) → 27 protected bits **+ the unprotected tail bits 81..102** =
  49-bit AMBE+2 codeword → pack into the 9-byte DMR/AMBE+2 layout (MSB-first) the
  AMBE-3000 DMR decode expects. DCH (callsign) decode is optional metadata (talker id).
- One YSFD = **5 VCH = 5 AMBE frames = 100 ms** → RX emits 5 decode+resample+opus
  cycles per packet; TX buffers 5 encodes per C4FM frame. (Divergence from dstar: 1/frame.)

## Backend API (`ysf.h`, clone `dstar.h`, drop module letter)
Events `YSF_CONNECTED/_DISCONNECTED/_TALKER_START/_TALKER_STOP` (`dst`=TG, `call`=DCH src).
`ysf_new(cfg,acfg,voc) / start/stop/free / connected / send_audio / tx_stop /
select(uint32 tg) / event_fd / get_event / rx_audio_fd / rx_audio_pop`.

## `[fusion]` config
`enabled`, `host`(=europelink.pa7lim.nl), `port`(42000), `callsign`(""→[node]),
`default_tg`(18), `monitor_tgs`, `ambe_device`(auto), `ambe_baud`(460800), `tx_level`.

## Staged plan
1. **Scaffolding + protocol/poll** (this stage): `ysf_proto.c/.h`, `ysf.h`, stub `ysf.c`
   (link/keepalive/relink, emit CONNECTED/DISCONNECTED, no audio), config + SLOT_FUSION
   + `[fusion]` + Makefile + ENGINE_MAX_LINKS=9 + engine/main wiring. Verify link +
   keepalive to europelink (status log, no audio).
2. **RX audio**: `ysf_frame.c` FICH decode + VCH AMBE extract; inbound arm (tag de-dup,
   5× `ambe_shared_decode(DMR)`+resample+opus, talker events). `ysf_selftest()`.
3. **TX audio**: FICH/VCH encode + AMBE re-pack + sync; outbound drain + terminator;
   end-to-end QSO on TG 18.

## Top risks
FICH Golay nibble packing + Viterbi generators; VCH needing the unprotected tail bits
(MMDVMHost only vote-corrects the 27 protected bits in place); MSB-first + 0x20-padding
traps; shared-stick contention (tolerate decode `<0`); 5-AMBE-per-YSFD buffering.
