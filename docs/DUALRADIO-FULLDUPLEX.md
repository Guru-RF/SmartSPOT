# Dual-Radio Full-Duplex — Design & Phased Plan

Status: **design only, awaiting hardware.** One radio is installed on the
development unit; the 2nd-radio / full-duplex path below is not built yet so every
phase can be hardware-verified when the second radio arrives. The two *safety fixes*
and the *RX/TX frequency split* described in §2–§3 are **already shipped**.

> **Checked 2026-12-20.** The safety fixes and the RX/TX split are in the 1.0.0
> source. Nothing else here is built: the daemon runs one engine on radio 0
> (`HOTSPOT_RADIO` in `src/main.c`), and network audio is dropped while the local
> squelch is open (`engine_on_net_audio()` in `src/engine.c`), so a unit stays
> half-duplex. Simultaneous receive and transmit has not been shown on any hardware.
> Detecting a second radio, its audio routing and the concurrency of §4–§5 wait for
> a second radio and its own hardware acceptance ([`STATUS.md`](STATUS.md)).

Line references are as of the architecture survey (2026-08); treat them as
navigational, not exact — they drift as the files change.

---

## 1. Goal

When a **2nd radio is detected at startup**, switch from today's single-radio
half-duplex (simplex) to **full-duplex**:

- **Radio 0** = the existing standard-UART SA818 → **TX** radio (network audio → RF out).
- **Radio 1** = the 2nd radio → **RX** radio (RF in → network).

With two radios the hotspot transmits and receives simultaneously (true duplex).

**Audio topology decision (locked): Path A — both SA818s share the one WM8960
stereo codec.** Radio 0 on the Left channel, radio 1 on the Right. This is the
light path: the audio engine already de-interleaves stereo per-radio, so almost no
`audio.c` change is needed (see §4.3). A separate USB sound card per radio (Path B)
was considered and rejected for its two-independent-clocks drift/xrun problem.

---

## 2. Current architecture (baseline)

- **One radio, half-duplex.** A radio is `radio_config_t` (`src/config.h`) held in
  `config_t.radios[CFG_MAX_RADIOS]` (`CFG_MAX_RADIOS = 4`) with `n_radios`. Every
  runtime array is already sized to it: `devs[]`, `lb[]`, GPIO arrays, `radio_mgr`
  `st[CFG_MAX_RADIOS]` (`m->n = cfg->n_radios`).
- **Everything binds by array index `i`.** SA818 UART → `devs[i]`, GPIO PTT/COS per
  radio, one `sa818_t` per module. The HAL fan-out loops `i < cfg.n_radios` already.
- **The engine is single-radio, one-state.** `#define HOTSPOT_RADIO 0` is passed to
  `engine_new()`; the engine holds one `e->radio` used for **both** TX (PTT/push)
  and RX (COS/discard), and one one-hot `e->state` (`ENG_IDLE/RX/TX/ANNOUNCE/
  PARROT`), so `ENG_TX` and `ENG_RX` are mutually exclusive **by construction**.
- **Audio is one stereo WM8960, half-duplex by policy.** `audio_start()` opens the
  single `alsa_device` twice — capture + playback. Radios are separated by stereo
  channel (`radio_for_ch[2]`), not by device. Half-duplex is enforced only in
  `process_capture()`, which mutes a radio's RX while that radio's own PTT is up.
- **GPIO is already fully per-radio** with **no** half-duplex assumption — see §4.4.
- **Detection does not exist.** `autodetect_radios()` hard-adds exactly one radio;
  `detect.c` only reads the Pi model + board straps. There is **no** serial/USB
  enumeration anywhere. A 2nd radio can appear today only via an explicit
  `[radio.<name>]` config section.

---

## 3. Shipped already (context)

These are in the 1.0.0 source:

- **Safety 2a** — startup checks `sa818_set_group()`'s return; a failed channel
  program aborts startup loudly instead of running with dead RF.
- **Safety 2b** — `config_validate()` rejects out-of-band freqs (VHF 134–174 /
  UHF 400–480 MHz) before they reach the module.
- **Frequency RX/TX split** — the dashboard exposes separate RX/TX fields; the
  backend already stored/routed `freq_rx_hz`/`freq_tx_hz` independently. This is the
  foundation for the split meaning below.

### Split ↔ full-duplex interaction

In full-duplex the two frequencies live on **two different radios**:

- **TX radio (radio 0):** the field that matters is `radios[0].freq_tx_hz`. Its
  `freq_rx_hz` is unused (radio 0 never receives in duplex).
- **RX radio (radio 1):** the field that matters is `radios[1].freq_rx_hz`. Its
  `freq_tx_hz` is unused (radio 1 never keys).

The current control API hardcodes `radios[0]`, so radio 1's freq is unreachable from
the UI today. Per-radio addressing rides along with the full-duplex API work (§4.7).

---

## 4. Full-duplex design

### 4.1 Detection → mode selection

- Add a 2nd-radio probe after the straps read in startup. When a second radio is
  present, append it via the existing `config_add_default_radio()` so
  `n_radios == 2`, tag roles (§4.2), and set a `full_duplex` mode flag.
- **Mode rule:** `n_radios >= 2` **and** both roles present ⇒ `full_duplex`; else
  `simplex`, exactly as today.
- **Probe mechanism — OPEN QUESTION (§6.1).** No enumeration exists today. Candidates:
  a fixed second UART device path, scanning `/dev/serial/by-id`, or purely
  config-declared via `[radio.<name>]`. Until decided, the scaffold hook is an
  explicit `[radio.<name>]` section (already parsed) so config plumbing can be
  exercised without the probe.

### 4.2 Role model / config

- **No role field exists** on `radio_config_t`. Add one:
  - Per-radio `role` enum `{ TXRX, TX_ONLY, RX_ONLY }` (or a top-level `duplex` flag
    with implicit `radio0=TX, radio1=RX`).
  - Default `TXRX` in `radio_defaults()` (preserves simplex).
  - Parser key `role=` in the `[radio.<name>]` block.
- **Path A needs no per-radio ALSA device field** — both radios share the one card;
  they differ only by `audio_channel` (already exists: `radio_config_t.audio_channel`,
  fanned into the audio layout at startup). Assign radio0 = Left, radio1 = Right.
- **Extend `config_validate()`** with full-duplex invariants: exactly one TX and one
  RX radio; TX radio has a valid `freq_tx_hz`, RX radio a valid `freq_rx_hz`
  (building on the §2b range check).
- **Auto vs explicit:** default auto (`radio0 = TX`, `radio1 = RX`); allow override
  via `role=`. Probe-order stability is OPEN QUESTION §6.2.

### 4.3 Audio routing — Path A (shared WM8960), minimal change

The stereo codec carries both radios on its two channels:

- **Capture (ADC):** Left = radio0's RX audio, Right = radio1's RX audio.
- **Playback (DAC):** Left = radio0's TX audio (to radio0's mod input), Right =
  radio1's.

For full-duplex (radio0 = TX, radio1 = RX):

- **Play** network audio on the **Left** channel → radio0 transmits it.
- **Capture** from the **Right** channel → radio1's received audio → network.
- Left-capture (radio0's own RX) and Right-play (radio1 TX) are simply unused.

What this needs in `audio.c`: **essentially nothing structural.** The engine already
routes per-radio via `radio_for_ch[2]` and the `2*i+ch` de-interleave math; assign
`radios[0].audio_channel` / `radios[1].audio_channel` to different channels and the
existing paths carry them. The half-duplex PTT-mute (`process_capture()`) mutes
radio0's capture while radio0's PTT is up — harmless in duplex, because radio0 is
TX-only (its capture is unused) and radio1 keeps capturing regardless. The load is
in the **engine** (§4.5), not the audio layer.

> Hardware prerequisite: both SA818 modules must be wired to the same WM8960 —
> radio0 audio on L (ADC-L in, DAC-L out), radio1 audio on R. This is the
> build-time assumption Path A rests on.

### 4.4 GPIO — already full-duplex-ready, no change

The GPIO layer is entirely per-radio with no half-duplex gate: per-radio `ptt[]` /
`cos[]` arrays, every API bounds-checked by `radio_idx`. `gpio_ptt_set(g,0,true)`
(PTT on radio0) and `gpio_cos_read(g,1)` (COS on radio1) touch disjoint slots on
disjoint line-request handles — no cross-coupling, no "is-transmitting" gate. Wiring
already loops all radios (init, COS-fd registration, dispatch).

**Required change: none.** Optional: skip `gpio_ptt_init` on the RX-only radio and
`gpio_cos_init` on the TX-only radio to save two lines (cosmetic).

### 4.5 Engine — remove the two half-duplex locks, split state (highest risk)

This is where the simplex assumption is structural. All of this sits **behind the
`full_duplex` flag** so simplex stays byte-for-byte identical (flag off).

1. **Split the single radio index.** `e->radio` → `tx_radio` / `rx_radio` (set from
   the two indices in `engine_new`). Retarget every TX-side call
   (`radio_ptt` / `radio_push_tx_audio` / `radio_tx_discard` / `radio_announce_*`)
   to `tx_radio`; retarget the RX-side `radio_rx_discard` + tune metering to
   `rx_radio`.
2. **Remove the half-duplex lock in `engine_on_net_audio`.** Drop the `e->cos_open`
   term from the play-out guard so network audio keeps playing out radio0 while
   radio1's COS is open. **Keep** the `ENG_ANNOUNCE`/`ENG_PARROT`/`ringing` terms
   (those still contend for the TX radio).
3. **Remove the keyup-preempt in `engine_on_cos`.** In full-duplex a COS edge on
   radio1 must **not** end the over / drop TX PTT / discard queued net frames — the
   `if (e->state == ENG_TX) …` preempt block must not run in full-duplex mode.
4. **Split the one-hot `e->state`.** One `engine_state_t` cannot represent TX and RX
   at once → separate `tx_state` and `rx_state`. Rework the couplings: the RX-relay
   gate (`if (e->state != ENG_RX …)`), the `stop_tx` fall-through
   (`e->state = e->cos_open ? ENG_RX : ENG_IDLE`), and the telemetry `EV_TX` event
   (collapses state+cos into one — must report both directions).
5. **RX path stays COS-driven** (`engine_on_cos`, `engine_on_radio_rx`), fed from
   radio1 once main.c routing (§4.6) is repointed.

> Live-on-air risk: this drives PTT. Keep the simplex path unchanged (flag off) and
> regression-test simplex TX / RX / announce / parrot on the dev Pi before any
> duplex work. Duplex concurrency can only be verified with the 2nd radio.

### 4.6 main.c wiring

- **Generalize `HOTSPOT_RADIO`.** Introduce `TX_RADIO = 0` and
  `RX_RADIO = (n_radios >= 2 ? 1 : 0)`; both resolve to 0 while `n_radios == 1`
  (simplex no-op).
- **Engine construction:** pass both TX and RX indices to `engine_new` (signature
  change per §4.5).
- **Repoint the per-role gates** currently keyed on `i == HOTSPOT_RADIO`: RX audio
  forward (`engine_on_radio_rx`) → `RX_RADIO`; COS→engine (`engine_on_cos`) →
  `RX_RADIO`; COS seed → read `RX_RADIO` squelch; DTMF + announce → the correct role
  radio; BM freq announce uses `radios[TX_RADIO].freq_tx_hz`.
- **HAL fan-out already loops `i < cfg.n_radios`** and needs no growth (SA818
  open+program, GPIO, serial_worker, `radio_mgr_new`, `lb[]`, poll COS fds, RSSI, RX
  drain). The `pfd` array already reserves `CFG_MAX_RADIOS` COS slots.
- **Startup programming:** program radio0 for its TX freq, radio1 for its RX freq —
  both still through the same `sa818_set_group` (now return-checked per §2a).
- Add a `radio_mgr` TX/RX-index accessor so callers stop hardcoding index 0.

### 4.7 Control / API for two radios

Every access hardcodes `radios[0]` (get_config, set_config, persistence, snapshot),
so radio1 is invisible. Full-duplex needs **per-radio addressing** in the wire
protocol:

- A radio index on the `"radio"` section (or a second named section / array) so
  `set_config` routes `freq_rx`/`ctcss_rx` to the RX radio and `freq_tx`/`ctcss_tx`
  to the TX radio.
- `get_config` emits per-radio blocks; persistence writes to each radio's own
  `[radio.<name>]` section (already parsed).
- Snapshot represents both radios (or at least TX-radio + RX-radio state) so the
  dashboard can show which is TX vs RX.
- Web: per-radio grouping / "TX radio / RX radio" labeling.

---

## 5. Phased plan

| Phase | Content | Status |
|------|---------|--------|
| 0 | Safety fixes (2a `sa818_set_group` return, 2b freq range-check) | **DONE** |
| 1 | Frequency RX/TX split (web + snapshot `freq_tx_hz`) | **DONE** |
| 2 | Role model + `TX_RADIO`/`RX_RADIO` generalization + `full_duplex` flag (no-op for simplex; validation) | pending — SAFE to build, no-op until 2nd radio |
| 3 | Engine de-coupling (split `e->radio`/`e->state`, remove the two locks) behind the flag | pending — needs 2nd radio to fully test |
| 4 | Audio channel assignment for Path A (radio0=L/TX, radio1=R/RX) | pending — needs 2nd radio wired to the codec |
| 5 | Detection probe + per-radio control/API + web per-radio grouping | pending — needs 2nd radio |

**What stays a no-op until a 2nd radio exists:** the probe, the engine lock-removals
(flag off), and all radio1 API/UI addressing. Simplex on a one-radio unit must be unaffected
through every phase with the flag off.

---

## 6. Open questions (resolve when hardware is chosen)

1. **2nd-radio detection mechanism** — fixed second UART path, `/dev/serial/by-id`
   scan, or config-declared `[radio.<name>]`? No enumeration exists today.
2. **Role assignment stability** — auto `radio0(UART)=TX`, `radio1=RX`, or explicit
   `role=`? What if USB/serial probe order is unstable across boots?
3. **Force full-duplex via config?** A top-level `duplex=on` independent of
   detection, and should detecting a 2nd radio ever be disable-able?
4. **WM8960 channel wiring confirmation** — confirm the physical build puts radio0's
   RX/TX audio on the codec Left and radio1's on the Right (the Path A assumption).
5. **Runtime channel-set failures (adjacent to 2a)** — the runtime re-program path
   drops `SW_SET_CHANNEL` failures (`radio_on_serial_result` consumes only
   `SW_RSSI`). Surface it, or is boot-time checking enough?
6. **Per-radio API shape** — radio index on the `"radio"` section vs. a second named
   section vs. an array (affects get/set/persist/snapshot + web layout).
