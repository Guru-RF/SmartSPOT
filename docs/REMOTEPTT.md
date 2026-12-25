# SmartSPOT — Remote PTT Client Protocol

**Status: design / contract.** Not yet implemented. This documents the wire
protocol + audio model for a **remote app** (phone / desktop) that is a full **peer
of the local RF radio**: it **hears** everything on the channel and can **transmit
(PTT)** into the selected network, exactly as if it keyed the local radio.

> **What exists instead (checked 2026-12-20 against the 1.0.0 source):** no UDP
> listener, no remote session, no PTT grant and no virtual COS — nothing below is
> built, and there is no phone app. What
> does exist: the browser `listen` command, which sends receive-only PCM of the
> selected input or output **to** a signed-in browser over WebSocket
> ([`API.md`](API.md) §7.1), and on the card image optional private HTTPS to the
> setup pages, signed in with the unit's setup code
> ([Entry points](API.md#entry-points)). Neither carries a microphone or a PTT.
> Two product decisions stay open: the arbitration policy (§7) and whether a remote
> keyup may confirm a power request ([`TODO.md`](../TODO.md)).

In this proposal the app connects to the daemon (LAN, or over a tailnet). Control +
telemetry (who's talking, switch TG, etc.) is the separate JSON API in
[`API.md`](API.md) — this file is **the audio + PTT path only**.

---

## 1. Core principle — the app speaks Opus; the daemon transcodes like it does for RF

The internal audio bus is **Opus, 16 kHz mono, 20 ms (320-sample) frames** — the
canonical `opus_chan` format (`src/opus_codec.h`; 16 k / 20 kbps / complexity 5 /
VOIP / FEC on). Every backend already transcodes **between this Opus and its network
codec** (Opus↔AMBE for DMR/D-STAR/Fusion, Opus↔8 k µ-law/G.726 for AllStar, Opus↔GSM
for EchoLink, Opus passthrough for SvxReflector).

**The remote app uses the same Opus on the wire.** So:

- **The RF path today is:** mic PCM → `opus_chan_encode` → `engine_on_radio_rx` →
  `net_send_audio` → *backend transcodes Opus → network codec*.
- **The remote app simply supplies the Opus** that the RF mic+encoder would have. Its
  frames enter at the **same point** (`net_send_audio`), so **the Opus→network
  transcoding is identical** — nothing backend-specific changes. The app replaces the
  microphone + ALSA + Opus-encoder; everything downstream is unchanged.

Likewise the **hear** stream is Opus: the daemon Opus-encodes the channel audio (what
the SA818 transmits, post duck/trim/announce/roger-beep) and sends it to the app.

> **Why not raw PCM on the wire?** Opus is ~12× smaller (20 kbps vs 256 kbps), it's
> already the daemon's native format, and it matches what every backend expects — so
> the remote app is indistinguishable from the local radio to the rest of the daemon.

---

## 2. The single coherent channel bus ("dedupe" = mix-minus, no echo)

Model the hotspot's RF channel as **one half-duplex bus** with three kinds of
participant: the **local RF radio**, the **selected network(s)**, and **remote app(s)**.

**Rules (this is the "dedupe"):**

1. **One talker at a time.** Whoever keys first owns the bus until they unkey.
2. **Every participant hears the bus *except its own transmission*** (mix-minus — no
   echo, no doubling).
3. A participant's audio is **relayed to the other two**:

| Source talking | → local RF (SA818 TX) | → networks (`net_send_audio`) | → remote app (hear) |
|---|---|---|---|
| **local RF** (`ENG_RX`, `cos_open`) | — (it's transmitting on RF) | ✔ (today) | ✔ **(new)** |
| **network** (`ENG_TX`) | ✔ (today) | — | ✔ **(new)** |
| **remote app** (remote PTT) | ✔ **(new)** | ✔ **(new)** | — (no echo) |

The first two rows already exist (the daemon bridges RF↔network). The remote app adds:
hearing the local RF user, hearing the network, **and** — when the remote transmits —
being played out on local RF (so people near the hotspot hear the remote operator)
**and** sent to the network, while **not** hearing itself.

This is exactly the existing half-duplex state machine (`src/engine.c`): network audio
is dropped while `cos_open || ENG_ANNOUNCE || ENG_PARROT || ringing`
(`engine_on_net_audio`), and local RF is dropped unless `ENG_RX`
(`engine_on_radio_rx`). The remote PTT becomes a **second uplink source** that
arbitrates with RF for the single `ENG_RX`/transmit slot.

---

## 3. Transport

- **Realtime audio + PTT:** **UDP** over the tailnet (or LAN), low-latency, one Opus
  frame per datagram (20 ms). Proposed endpoint: `udp://<unit>:<audio_port>`; no
  listener exists yet.
- **Session setup / control / telemetry:** the JSON API in `API.md` (WebSocket) — the
  app uses it to authenticate, learn state, switch TG, and see who's talking. Who is
  talking rides the API `talker` event (and the snapshot `talker` object for a
  mid-over join). Its identity is backend-specific and may be absent: BrandMeister
  gives the received DMR **source** ID, with a callsign and first name only where the
  radioid list is loaded; AllStar gives the connected **peer node** number, not the
  station behind it; EchoLink gives the callsign of the **QSO peer**; D-STAR, YSF and
  SvxLink give the callsign from their own header or event. The UDP `RX_AUDIO`
  `flags` only tag the source *type* (rf/net/remote); the caller ID comes over the
  control WS.
- **Auth (proposal; open decision):** the **tailnet identity** (tailscaled) gates
  reachability; the app first does a `hello` handshake (below) carrying a secret.
  Today `control.token` only elevates a control connection, and the card image does
  not use tailnet identity to authorize anything (its sign-in is the setup code), so
  how a remote session is authorized is still to be decided.

A pure-UDP path is used for audio because the WebSocket/TCP head-of-line blocking adds
jitter; PTT key/unkey are sent on **both** (UDP for immediacy + the control channel for
reliability/telemetry).

---

## 4. Wire format (UDP datagrams)

Little-endian. One datagram = one message. Audio messages carry exactly one 20 ms
Opus frame (≤ `AH_MAX_OPUS` = 512 bytes).

```
struct hdr {                  // 8 bytes, every datagram
  u8   magic;                 // 0xA7
  u8   op;                    // opcode (below)
  u8   radio;                 // target radio index (0 = HOTSPOT_RADIO)
  u8   flags;                 // bit0 = source is 'rf', bit1 = 'net', bit2 = 'remote'
  u16  seq;                   // per-direction frame counter (loss/reorder)
  u16  session;               // session id from HELLO_ACK
}
// then, per opcode:
HELLO      (0x01) app→daemon : { u8 ver; char token[…] }      // open a session
HELLO_ACK  (0x81) daemon→app : { u16 session; u8 ver; u32 audio_params }
PTT_DOWN   (0x02) app→daemon : —          // request the uplink (start TX)
PTT_UP     (0x03) app→daemon : —          // release the uplink (end TX)
TX_AUDIO   (0x04) app→daemon : { u16 len; u8 opus[len] }      // 16k mono 20ms Opus
RX_AUDIO   (0x84) daemon→app : { u16 len; u8 opus[len] }      // the channel mix, Opus
PTT_STATE  (0x85) daemon→app : { u8 granted; u8 owner }       // uplink grant/deny + who owns it
KEEPALIVE  (0x06) both       : —          // ~1 s when idle
BYE        (0x07) app→daemon : —          // close session
```

- `flags` source bits on `RX_AUDIO` tell the app whether it's hearing **local RF**,
  the **network**, or (it never hears) **remote** — so the UI can label the talker.
- `seq` lets the app run a tiny jitter buffer + detect loss (Opus FEC covers 1 frame).

---

## 5. Transmit (the app keys up)

1. App sends **`PTT_DOWN`**.
2. Daemon arbitrates the uplink (§7). It replies **`PTT_STATE{granted}`**.
   - If **granted**: the daemon asserts a **virtual COS** for the session — equivalent
     to `engine_on_cos(e, true)` → state `ENG_RX`, `over_out_start` stamped, network
     audio now gated out (no echo to anyone).
   - If **denied** (RF or another remote owns it): `granted=0`; the app shows "busy"
     and buffers/drops its mic until a later `PTT_STATE{granted}`.
3. App streams **`TX_AUDIO`** (one 20 ms Opus frame every 20 ms). The daemon feeds each
   frame in **exactly where RF's Opus enters** — `engine_on_radio_rx`-equivalent →
   `net_send_audio` → **the backend transcodes Opus→network codec as today** — **and**
   decodes it once to play on local RF (`radio_push_tx_audio`) so people on RF hear the
   remote. (Generation-stamped per over, like the RF path, to drop a stale tail on a
   fast re-key.)
4. App sends **`PTT_UP`** → daemon drops the virtual COS → `stop_tx` path (honouring the
   deferred talker-stop guard) → bus is free.

The app's mic capture must be **16 kHz mono**, encoded with the **same Opus params**
(§1). If the phone records at 48 kHz, resample to 16 k before encoding.

---

## 6. Receive (the app hears the channel)

While the session is open and the app is **not** the uplink owner, the daemon sends
**`RX_AUDIO`** frames = the **channel monitor mix**, Opus-encoded by a dedicated
per-session `opus_chan`:

- When the SA818 is **transmitting** (`ENG_TX` / `ENG_ANNOUNCE` / roger beep): tap the
  **final per-radio mono output** in `build_playback` (post auto-duck, output-delay,
  follow-ID mix, announce/roger-beep) — i.e. exactly what the SA818 radiates.
- When a **local RF user is keyed** (`ENG_RX`, `cos_open`): tap the **captured RF mono**
  (`process_capture`) so the app hears the local operator.
- When **this app is the uplink owner** (it's transmitting): **no `RX_AUDIO`** (or
  silence) — mix-minus, no echo.
- When idle: no frames (the app plays silence / comfort noise locally).

Re-encoding the processed PCM to Opus (one `opus_chan_encode` per active 20 ms frame)
is cheap and gives the app the **same audio an RF listener hears**, including the
audio-polish (duck/trim/roger-beep).

---

## 7. Arbitration & collision

One uplink (`ENG_RX`/transmit) at a time, shared by RF + every remote session.

- **Policy (recommended): local-RF-priority, then first-come among remotes.** The
  physical radio always wins — if `cos_open` goes true while a remote owns the uplink,
  the remote is **pre-empted** (its `TX_AUDIO` is dropped, it gets `PTT_STATE{owner:rf}`)
  and local RF takes over. Among remotes (and vs. an idle RF), **first-come wins** and
  holds until `PTT_UP` or a timeout.
- A network talker (`ENG_TX`) blocks new uplink requests until it ends (same as a local
  user can't key over inbound network audio mid-over today — the existing priority/`+`
  preempt rules apply unchanged).
- **Anti-lock:** a granted uplink with no `TX_AUDIO`/`KEEPALIVE` for ~2 s is force-released
  (a dropped phone must never wedge the carrier — mirror the existing 700 ms idle-timeout
  backstop on the TX side).

> The collision policy (local-RF-priority vs. pure first-come, and whether a second
> remote can pre-empt) is an **open product decision** — defaulting to
> local-RF-priority is safest for a shared hotspot.

> **Power confirmation is a second open decision.** Today a PTT keyup on the local
> radio confirms a daemon `service` request (restart, reboot, power-off;
> [`API.md`](API.md) §7), and the card image's System page has its own confirmation.
> Letting a remote session's keyup confirm a power request would change who can
> authorize it, so it is not assumed here ([`TODO.md`](../TODO.md)).

---

## 8. Implementation notes (for whoever builds it)

- **New module** (e.g. `src/remote/`) owning the UDP socket + per-session state +
  per-session `opus_chan` (decode TX, encode RX). It runs off the engine thread and
  posts/reads via the same lock-free pattern the audio thread uses.
- **TX injection:** add an engine entry like `engine_on_remote_rx(e, session, opus,
  len, gen)` that mirrors `engine_on_radio_rx` (forward to `net_send_audio`) **and**
  pushes the decoded frame to `radio_push_tx_audio` so RF hears it; plus
  `engine_on_remote_cos(e, session, bool)` for the virtual COS + arbitration. The
  single-talker state machine already exists — extend the "who owns RX" check to
  include remote sessions.
- **RX tap:** in `build_playback`, after the final mono is computed (the
  `network → RF` write the earlier monitor-tap noted) and in `process_capture` for the
  RF-RX case, hand the mono to the remote module **gated on the mix-minus rule** (skip
  the session that is the current uplink owner). Encode once per session-group, not per
  session, if multiple apps are connected.
- **Format invariants:** everything is 16 kHz / mono / 20 ms / 320-sample Opus, ≤512 B.
  Reuse `opus_chan_new(16000, 20000, 5, OPUS_APP_VOIP)`.
- **No new transcoding code:** because the wire is the daemon's native Opus, the remote
  path reuses every backend's existing Opus↔codec transcode — the whole point of §1.
- **Security (proposal):** bind the UDP socket to the tailnet interface (or gate by
  source IP = tailnet CGNAT range); require the `HELLO` token if `control.token` is
  set. How a remote session is authorized is an open decision (see the status note
  at the top).
