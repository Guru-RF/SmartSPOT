# EchoLink protocol notes (for `src/echolink/`)

Byte-exact reference distilled from svxlink EchoLib (`sm0svx/svxlink:src/echolib/`).
EchoLink is reverse-engineered + quirky — reproduce the literals verbatim or interop
breaks. The sections below describe **that reference**; where SmartSPOT's own worker
(`src/echolink/echolink.c`) differs, see
[What `src/echolink/` does](#what-srcecholink-does) at the end. Ports: **TCP 5200** directory, **UDP 5198 = AUDIO**, **UDP 5199 = CONTROL**
(note: audio is the LOW port; control = base+1).

## Directory (TCP 5200) — one short-lived connection per operation

Each op = connect → send command → read reply → close. No persistent socket.

- **Login / go ONLINE** (also the keep-alive, re-sent every **5 min**):
  `'l'` + `CALLSIGN`(upper) + `0xAC 0xAC` + `PASSWORD` + `0x0D` + `"ONLINE3.38("` + `HH:MM`(local, 5 ch) + `")"` + `0x0D` + `DESCRIPTION`(≤27 ch) + `0x0D`. Reply = literal `"OK"` (2 bytes), then close.
- **BUSY**: same but status token `"BUSY3.40("`…. **OFFLINE**: status `"OFF-V3.40"` + `0x0D` (no time).
- **Station list**: send single byte `'s'`. Response = `@@@\n` + `<count>\n` + count×record + `+++`.
  Record = 4 LF-terminated lines: callsign / data / node-id(atoi) / ip(dotted-quad).
  Data line = `<desc>[<status>] HH:MM`; status contains `ON`→online, `BUSY`→busy.
  Special: callsign `"."` = section separator (skip, no count dec); `" "` = server message
  (a message starting `INCORRECT PASSWORD` = auth error).
- **Resolve a callsign/node → IP**: fetch the list, match callsign/id, read its IP line. The
  directory gives only the IP; the QSO always uses the fixed UDP 5198/5199.

## QSO state machine (control on UDP 5199)

States: DISCONNECTED / CONNECTING / BYE_RECEIVED / CONNECTED.
- **Outgoing connect**: send our **SDES** on 5199 → state CONNECTING; resend SDES every
  **10 s** (keepalive); give up after **5** unanswered (~50 s). Peer's SDES → CONNECTED.
- **Incoming**: peer SDES from an unknown source IP → `incomingConnection` → accept (jump
  to CONNECTED) or reject (send BYE).
- **CONNECTED**: each inbound SDES resets the **50 s** inactivity timeout. Entering CONNECTED
  sends our info (`oNDATA`) once on the audio port.
- **Disconnect**: send **BYE** on 5199. On *receiving* BYE → set BYE_RECEIVED first so the
  ensuing disconnect does NOT echo a BYE (avoids storms). A BYE while already DISCONNECTED
  *does* reply BYE.
- **Demux is by SOURCE IP only** (port ignored). One QSO per remote IP.

## RTCP control packets (UDP 5199) — RTP_VERSION = **3**

Every control packet is a **composite**: an 8-byte **null RR** prefix then the SDES/BYE.
- Null RR prefix: `C0 C9 00 01 00 00 00 00` (`0xC0`=ver3<<6, `0xC9`=RR(201), len=1).
- **SDES** subpacket @off 8: `p[0]=0xC1` (ver3, SC=1), `p[1]=0xCA`(SDES=202), `p[2..3]`=len
  (uint16, =(words−1), zero-padded to 4B), then SSRC(4, =0), then items
  `type,len,text…`, terminated by an END(0) byte. Items in order: CNAME(1)=`"CALLSIGN"`
  *(literal!)*, NAME(2)=`sprintf("%-15s%s", callsign, name)` *(callsign left-just to 15 +
  name — this is the only real id; receiver `strtok`s on whitespace)*, EMAIL(3)=`"CALLSIGN"`,
  PHONE(4)=`"08:30"`, plus a PRIV item carrying the codec hint (empty/`0` ⇒ GSM-only).
- **BYE** subpacket @off 8: `p[0]=0xC1`, `p[1]=0xCB`(BYE=203), len, SSRC(4,=0), then a
  length-prefixed reason text `"jan2002"` *(literal!)*.
- Parse: walk subpackets, len bytes = `(ntohs(word@+2)+1)*4`; version OK if `(p[0]>>6)&3`
  is 3 **or** 1; first subpacket must be RR/SR.

## Voice packets (UDP 5198) — GSM 06.10

- 12-byte header (packed, BE): `version=0xC0`, `pt=0x03`(GSM; 0x96=Speex, unused),
  `seqNum=htons(seq++)`, `time=htonl(0)`, `ssrc=htonl(0)`. Then **4 GSM frames × 33 B = 132**
  ⇒ total **144 bytes**. Audio magic = `buf[0]==0xC0`. Short packet (<144) dropped.
- **Non-audio over 5198** (info/chat): `buf[0]!=0xC0`, bytes `'o','N','D','A','T','A'`; `buf[6]==0x0D`
  ⇒ info/status (text @7), else chat (text @6). NUL-terminated.
- **GSM**: libgsm `gsm_create()` default = **33-byte RFC3551/TS101318** frame (NOT WAV49
  65-byte — never call `gsm_option(GSM_OPT_WAV49)`). One persistent encode + one decode handle
  per session (stateful filters). 1 frame = 160 PCM int16 @8k = 20 ms; 4 frames = 640 = 80 ms.

## Audio bridge (mirror `src/allstar/allstar.c`)

- **RX (EchoLink→radio)**: for each of 4 frames `gsm_decode(33B→160 PCM8)`; per 160:
  `resample_up_8k_16k`→320@16k → `opus_chan_encode` → rx_ring + rx_fd.
- **TX (radio→EchoLink)**: tx_ring opus → `opus_chan_decode`→16k → `resample_down_16k_8k`→8k,
  accumulate (carry residual) to **640** samples → 4× `gsm_encode` → 144-B voice packet → 5198.
  Flush a zero-padded final packet at end-of-over.
- Constants: `EL_FRAME_SAMPLES=160`, `EL_FRAMES_PER_PKT=4`, `EL_PKT_SAMPLES=640`,
  `EL_GSM_BYTES=33`, `EL_PKT_BYTES=144`. Reuse `bm/resample.h` + `opus_codec.h` exactly as
  allstar does; only the codec primitive (GSM vs G.711/G.726) differs.

## Quirks that MUST be reproduced
- RTP version **3** (`0xC0`/`0xC1` high bits), not 2.
- The 8-byte null-RR prefix before every SDES/BYE.
- Literal strings: CNAME/EMAIL = `"CALLSIGN"`, PHONE = `"08:30"`, BYE reason = `"jan2002"`.
- NAME = `"%-15s%s"` (callsign padded to 15, then name).
- GSM = plain 33-byte frames, 4 per packet, 80 ms.
- Demux by source IP only.

## What `src/echolink/` does

*Checked 2026-12-20 against the 1.0.0 source. This is an implementation note, not a conformance or NAT report:
offline tests do not show that a given peer or router accepts it.*

- **One QSO at a time**, in three states: `QSO_NONE`, `QSO_CONNECTING`, `QSO_UP`, plus a
  `bye_received` flag that keeps a received BYE from being answered with one.
- **Connecting out:** SDES every 3 s (`EL_CONNECTING_MS`), giving up after 10
  unanswered (`EL_CONNECT_RETRY`, about 30 s). The peer's SDES makes the QSO up.
- **Up:** SDES every 10 s (`EL_KEEPALIVE_MS`); 50 s without an SDES from the peer
  ends the QSO (`EL_CON_TIMEOUT_MS`). Packets are matched to the QSO by source IP.
- **Directory:** login again every 5 min (`EL_DIR_REFRESH_MS`).
- **SDES items:** CNAME, NAME, EMAIL and PHONE as above, then END. There is no PRIV
  item, so peers see a GSM-only station.
- **Being connected to:** an idle worker that receives an SDES from a new peer
  accepts the QSO when `[echolink] allow_inbound` is on (the default) and answers BYE
  when it is off. Whether the peer's packets reach UDP 5198/5199 at all depends on the
  network: [`REQUIREMENTS.md`](REQUIREMENTS.md).
