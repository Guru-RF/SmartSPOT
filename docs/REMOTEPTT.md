# SmartSPOT — Remote PTT Client Protocol

**Status: built, over the control WebSocket (December 2026). The UDP transport is
not built.** A **remote app** (phone / desktop) stands in for a handheld. It **hears**
the local radio and the network. While its key is down, its microphone goes to the
**selected link only**. That does not key the local radio, and nothing of it is sent
there. What comes from the network is still repeated on the local radio. The page at
`/app/` (`web/app/`) works this way, and any other program can. The
messages, with an example of each, are in
[`API.md` §7.2](API.md#72-a-remote-operator-to-hear-and-to-talk); this file is the model
behind them. A client needs these two files and nothing else.

It is no way to tune the hotspot. The page sends no frequency and no channel width: the
hotspot stays on the channel that its Radio tab has.

It is newer than version 1.1.0 and in none of its images. It was tested offline only
(`tests/radio/test_remote.c`, `image/tests/test_apppage.py`, `tests/web/app_test.js`
and the two beside it, and `tests/remote/run` for all of it together with a pretended
radio), and has not been tried on the air.

| Section | What is built |
|---|---|
| §1 Opus on the wire | as described |
| §2 one talker, and nobody hears a remote app from the hotspot | as described |
| §3 transport | the control WebSocket, for messages and sound. No UDP listener |
| §3 authorization | the sign-in that is there already: the daemon's own login, or on the card image the unit's setup code and a ticket for each session. Who is not signed in neither hears nor keys |
| §4 wire format | the header, with `TX_AUDIO`, `RX_AUDIO` and `KEEPALIVE`. The other messages are JSON on the same socket |
| §5 to transmit, §6 to receive | as described, but for what each of them says at its end |
| §7 arbitration | the recommended policy: local RF first, then who came first |
| §7 power confirmation | a remote key confirms nothing |

The last two were open product decisions. What is built is the careful answer to each,
and the owner can still choose another ([`TODO.md`](../TODO.md)). There is no native
phone app; a browser can install the page.

### Using the remote page

Sign in at `/app/` and press **Start**. Talking requires HTTPS or localhost.
Wait for **On the air** before speaking. What you say goes to the selected link, and
not out on the hotspot's radio. While the hotspot is parked nobody hears it.

- **Hold** is the default. Keep the button pressed to talk and release it to stop.
  The page waits 180 ms for a stationary press so a swipe can start without keying.
- Swipe left or right across the button to switch modes. In **Toggle**, tap once
  to start and again to stop. The space bar follows the same mode. This browser
  remembers the mode. It never saves a transmission in progress.
- Switching back to Hold stops a transmission. So do leaving or hiding the page,
  losing focus, signing out, losing the connection or microphone, and having the
  key refused or taken away. Talking again requires a fresh press.

**lock** keeps the link while talkgroups on it can still follow. **excl** keeps
both the link and the talkgroup, so both indicators light. Press the active
control again to release it. On a card the page also shows shortcuts saved in
the dashboard's Buttons tab. The selected destination is highlighted. A shortcut
to another link stays disabled while locked, and an unavailable shortcut says why.

The header, selection and meters stay above the scrolling controls. The S-meter
always shows the radio's RX signal strength. The dBFS bar and spectrum show one of
these, with its name beside the bar:

- **RX**, the hotspot's input, while the radio has a carrier.
- The selected channel by its name, such as **TG 9990**, while the radio has none. It
  is measured on the sound that the page plays, about every 50 ms, so a page that is
  muted or was not started shows nothing.
- **Mic** from when you ask for the key through the end of your transmission. It is
  measured in the same way, on the microphone stream that feeds the encoder.
- Nothing while the radio has no carrier and the hotspot is parked. Without a carrier
  the input has only the receiver's noise, and that is not shown.

The display clears when the source changes or a reading is a second old. While
visible, the page renews the [meter subscription](API.md#71-the-audio-meter-and-listening)
every two seconds on the control WebSocket.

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
3. The radio's and the network's audio is **relayed to the other two**. A remote app's
   goes to the network only:

| Source talking | → local RF (SA818 TX) | → networks (`net_send_audio`) | → remote app (hear) |
|---|---|---|---|
| **local RF** (`ENG_RX`, `cos_open`) | — (it's transmitting on RF) | ✔ (today) | ✔ **(new)** |
| **network** (`ENG_TX`) | ✔ (today) | — | ✔ **(new)** |
| **remote app** (remote PTT) | — (it does not key the SA818) | ✔ **(new)** | — (no echo, and no other app hears it) |

The first two rows already exist (the daemon bridges RF↔network). The remote app adds:
hearing the local RF user, hearing the network, **and** — when the remote transmits —
being sent to the network. It is **not** played out on local RF: people near the hotspot
do not hear the remote operator, but still hear what the network says.

This is exactly the existing half-duplex state machine (`src/engine.c`): network audio
is dropped while `cos_open || ENG_ANNOUNCE || ENG_PARROT || ringing`
(`engine_on_net_audio`), and local RF is dropped unless `ENG_RX`
(`engine_on_radio_rx`). The remote PTT becomes a **second uplink source** that
arbitrates with RF for the single `ENG_RX`/transmit slot.

---

## 3. Transport

- **Realtime audio + PTT, as built:** the same WebSocket as everything else, one
  binary message for each Opus frame (20 ms). Nothing is lost or reordered on it.
  After a stall many frames come at once instead: the daemon takes up to a second of
  them, and has up to two seconds on their way to a client
  ([`API.md` §7.2](API.md#72-a-remote-operator-to-hear-and-to-talk)).
- **Not built: UDP** over the tailnet (or LAN), one Opus frame per datagram. Proposed
  endpoint: `udp://<unit>:<audio_port>`; there is no listener.
- **Session setup / control / telemetry:** the JSON API in `API.md` (WebSocket) — the
  app uses it to authenticate, learn state, switch TG, and see who's talking. Who is
  talking rides the API `talker` event (and the snapshot `talker` object for a
  mid-over join). Its identity is backend-specific and may be absent: BrandMeister
  gives the received DMR **source** ID, with a callsign and first name only where the
  radioid list is loaded; AllStar gives the connected **peer node** number, not the
  station behind it; EchoLink gives the callsign of the **QSO peer**; D-STAR, YSF and
  SvxLink give the callsign from their own header or event. The `flags` of
  `RX_AUDIO` only tag the source *type* (rf/net/remote); the caller ID comes in the
  JSON events.
- **Auth, as built:** a session is opened by a connection that has the daemon's own
  login, or that shows a ticket. The setup pages of the card image give one to who is
  signed in with the unit's setup code, good once and for ten seconds. Tailnet
  identity authorizes nothing: it only says who can reach the unit.

The reason for UDP was that the head-of-line blocking of WebSocket/TCP adds jitter.
Whether that is heard on a real network has not been measured. With UDP, PTT key/unkey
would be sent on **both** (UDP for immediacy + the control channel for
reliability/telemetry).

---

## 4. Wire format

Little-endian. One binary WebSocket message (over UDP: one datagram) = one message of
these. Audio messages carry exactly one 20 ms Opus frame (≤ `AH_MAX_OPUS` = 512 bytes).

```
struct hdr {                  // 8 bytes, every message
  u8   magic;                 // 0xA7
  u8   op;                    // opcode (below)
  u8   radio;                 // target radio index (0 = HOTSPOT_RADIO)
  u8   flags;                 // bit0 = source is 'rf', bit1 = 'net', bit2 = 'remote'
  u16  seq;                   // per-direction frame counter (loss/reorder)
  u16  session;               // session id: from HELLO_ACK, as built from the answer to `remote`
}
// built, binary; then, per opcode:
TX_AUDIO   (0x04) app→daemon : { u16 len; u8 opus[len] }      // 16k mono 20ms Opus
RX_AUDIO   (0x84) daemon→app : { u16 len; u8 opus[len] }      // the channel mix, Opus
KEEPALIVE  (0x06) app→daemon : —          // the key is down and there is nothing to send

// not built as binary messages: JSON on the same socket has their part
HELLO      (0x01) app→daemon : { u8 ver; char token[…] }      // {"cmd":"remote","on":true}
HELLO_ACK  (0x81) daemon→app : { u16 session; u8 ver; u32 audio_params }      // its answer
PTT_DOWN   (0x02) app→daemon : —                              // {"cmd":"ptt","on":true}
PTT_UP     (0x03) app→daemon : —                              // {"cmd":"ptt","on":false}
PTT_STATE  (0x85) daemon→app : { u8 granted; u8 owner }       // {"type":"ptt",…}
BYE        (0x07) app→daemon : —                              // {"cmd":"remote","on":false}
```

- `flags` source bits on `RX_AUDIO` tell the app whether it's hearing **local RF** or
  the **network** — so the UI can label the talker. No bit: the hotspot's own
  announcements and beeps. What a remote operator says is not sent to anybody here, so
  `remote` can only be on the last frames of a transmission that ended as they keyed.
- `seq` counts from 1 in each direction. On the WebSocket nothing is lost, and the app
  only says with it how far it is (`heard`). Over UDP it would let the app run a tiny
  jitter buffer + detect loss (Opus FEC covers 1 frame).
- An idle session needs no `KEEPALIVE`: the socket has a heartbeat of its own.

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
   `net_send_audio` → **the backend transcodes Opus→network codec as today**. It goes
   nowhere else: the SA818 is not keyed, no CTCSS tone is set for it, and nothing is
   queued to be transmitted. (Generation-stamped per over, like the RF path, to drop a
   stale tail on a fast re-key.)
4. App sends **`PTT_UP`** → daemon drops the virtual COS → `stop_tx` path (honouring the
   deferred talker-stop guard) → bus is free.

The app's mic capture must be **16 kHz mono**, encoded with the **same Opus params**
(§1). If the phone records at 48 kHz, resample to 16 k before encoding.

*As built:* a press that is denied stays denied; nothing is granted later by itself, so
that nobody is put on the air when they do not expect it. What was sent before `PTT_UP`
is with the link by then, so the virtual COS drops at once and the bus is free.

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
- When **this app or another one is the uplink owner**: **no `RX_AUDIO`** — nothing of
  that over is transmitted here, and there is no echo.
- When idle: no frames (the app plays silence / comfort noise locally).

Re-encoding the processed PCM to Opus (one `opus_chan_encode` per active 20 ms frame)
is cheap and gives the app the **same audio an RF listener hears**, including the
audio-polish (duck/trim/roger-beep).

*As built:* a local RF user is heard as the links hear them, by the very packets that
were coded for the links. What the SA818 transmits is coded once for all sessions, not
once for each, after the CTCSS tone, the data under the voice and the module's
pre-emphasis were taken out of it: they are not for ears.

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
  backstop on the TX side). As built, five minutes are the longest for any key-down.

> **As built, the collision policy** is this one: the local radio takes the key from an
> operator at any time, a second remote never does. The key also waits while the hotspot
> speaks or has something to say, and while the channel is being set. The policy was an
> open product decision; local-RF-priority is safest for a shared hotspot.

> **As built, a remote key confirms no power request.** A PTT keyup on the local
> radio confirms a daemon `service` request (restart, reboot, power-off;
> [`API.md`](API.md) §7), and the card image's System page has its own confirmation.
> Letting a remote session's keyup do the same would change who can authorize it, so
> the key is refused (`busy: power`) while such a request waits ([`TODO.md`](../TODO.md)).

---

## 8. How it is built

- **The module** is `src/remote.c` (`src/remote.h` says what it does). It has the
  sessions, the key and the sound. The sockets and the sign-in are `src/control.c`'s.
  All of it runs on the main thread, with no thread and no socket of its own.
- **TX injection** needs no new entry into the engine. An operator's over goes in by
  `engine_on_cos()` and `engine_on_radio_rx()`, as one of the receiver's does. The
  engine asks one thing as an over begins, `remote_over()`: which generation its audio
  has, and that it is let out without a CTCSS tone and without the wait for a DTMF
  command.
- **The transmitter** is the engine's alone. `remote.c` neither keys it nor lets it go,
  so a carrier for network traffic stays up when a key is taken away. Because nothing
  is transmitted, the receiver is not muted during an operator's over: `main.c` keeps
  its frames and DTMF digits from the engine until the key is up.
- **RX tap:** the receiver's packets as `main.c` gives them to the engine, and the
  copies of what goes to the transmitter that the audio meter takes too
  (`audio_tap_t`), **gated on the mix-minus rule**: the session that has the key gets
  none, nor does what was still on its way when it let go.
- **Format invariants:** everything is 16 kHz / mono / 20 ms / 320-sample Opus, ≤512 B,
  and a packet that is not is dropped before it reaches a link.
- **No new transcoding code:** because the wire is the daemon's native Opus, the remote
  path reuses every backend's existing Opus↔codec transcode — the whole point of §1.
- **For a UDP transport (proposal):** bind the socket to the tailnet interface (or gate
  by source IP = tailnet CGNAT range), and take a session only with a secret that was
  given out over the signed-in WebSocket.
