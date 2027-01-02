# SmartSPOT — Standalone SvxReflector FM Hotspot Daemon: Architecture & Design

**Repo:** this repository (first named AnalogHotspot) · branch `main`
**Binary:** `smartspotd` · **Language:** C11 · **Target:** Raspberry Pi Zero 2W / Pi 4 / Pi 5, aarch64, RPi OS

> Status: design / pre-implementation. Several wire-protocol and hardware facts below are **verified against reference source** (cited inline); a smaller set are **inferred or reconstructed** and are explicitly flagged `[UNVERIFIED]` or `[NEEDS LIVE VERIFICATION]`. Lock the items in §15 (Open Questions) before starting Phase 1.

> **Reading guide (2026-12-20, checked against the 1.0.0 source; see [`STATUS.md`](STATUS.md)).**
> This is the original design of June 2026, kept as the design record. The status line
> above, §13 (roadmap), §15 (open questions) and §16 (traceability) are historical.
> Where the build went another way:
>
> - **Control.** The UNIX socket `ctl.sock`, the `127.0.0.1:10000` sink, the command
>   whitelist, the privileged helper `smartspot-actl` and the state file
>   `/run/smartspotd-state.json` (§2, §9) were not built; their `[control]` defaults in
>   `src/config.c` are not used. Built instead: the JSON control port over TCP and
>   WebSocket ([`API.md`](API.md)) and, on the card image, the setup service in front
>   of it, the root-only `radio.sock` of the Radio tab and the standby file of
>   `src/standby.h`.
> - **Bluetooth** (§10) was dropped.
> - **DTMF** (§8). The parser selects with `*<slot><target>#` on slots 0–9 and takes
>   feature codes from the configuration only; the current grammar is in
>   [`API.md` §10](API.md#10-dtmf-on-the-air).
> - **Audio** (§6). Subsections are marked with the line they belong to. Their levels
>   are levels in the sound path: the deviation on the air depends on the module and
>   has to be measured.
> - **Links.** Besides SvxReflector the daemon has BrandMeister, AllStar, EchoLink,
>   D-STAR and YSF/Fusion backends, up to ten links in one engine ([`API.md`](API.md) §4).

> **Decisions locked (2026-06-22, project owner):**
> 1. **Auth model = TLS + signed client certificate** (the SvxReflector v3 cert-enrollment flow). `auth_mode = cert` is the primary; the `authkey` HMAC fallback may be left unimplemented in v1.
> 2. **All RF chips supported, with FIXED squelch + CTCSS in/out.** The chip is programmed once with a fixed RX-CTCSS tone, TX-CTCSS tone and squelch level; its SQ pin (whatever combination of carrier squelch and in-silicon CTCSS the chip applies) is the COS gate. **No software CTCSS, no CTCSS→TG mapping.** Talkgroup switching is *only* via DTMF (`*<TG>#`) and BLE. Whatever a given chip does with the fixed CTCSS settings is accepted as-is across the fleet.
> 3. Build target = **Phase 0 scaffold first** (this commit): fork the AetherLink HAL into `src/`, retune audio to 16 kHz, new build/config/unit. No reflector/DTMF/BLE code yet.

---

## 1. Overview & Goals

SmartSPOT is a standalone C daemon that bridges an analog FM RF module (SA818 / SA818Pro / SA868 class, AT-commanded over UART) to the **SvxLink reflector protocol v3.0** network — replacing the current `Analog-HotSPOT-SVXLink` stack (svxlink binary + TCL logic + `sa818.py` + PHP portal + Python BLE) with a single native daemon. (Bluetooth/BLE is dropped in this version — see §10.)

It forks the proven module structure of **AetherLink270-Base** (its hardware-abstraction layer: `sa818`, `serial_worker`, `gpio`, `radio`, `mixer`, `audio`, `opus_codec`, `util`, `log`, `config`) and **replaces AetherLink's entire bespoke TCP `proto`/`session`/`net` server with an outbound SvxReflector client** modeled byte-for-byte on `SVXConnect-OSX/SVXConnect/Protocol/`.

### Goals (mapped to the 10 hard requirements; see §16 for the traceability table)

1. **Standalone** — no svxlink/svxreflector binaries, no TCL. Pure C11. (Residual hardware dependency: the WM8960 out-of-tree DKMS kernel driver — a codec driver, not an svxlink component.)
2. **Direct chip control** — reuse AetherLink `sa818.c` AT driver verbatim.
3. **Hardware squelch + hardware CTCSS decode** — chip SQ pin → COS GPIO gates RX audio; zero software CTCSS. **Caveat: fully satisfiable only on SA818Pro/868-class hardware that performs CTCSS decode in silicon** (see §5 and §15 Q2).
4. **Reuse the svxlink audio-filter chain** — WM8960 flat config + the svxlink LADSPA TX chain (hpf300 / lpf3000 / de-esser / presence / compressor) + mutually-exclusive emphasis, **reimplemented in C** (not literally reused — see §6).
5. **Simpler TG switching** — `*<TG>#` DTMF.
6. **DTMF handled locally, never transmitted** — Goertzel decode on captured RX PCM; audio buffered/suppressed during decode (half-duplex acceptable).
7. **Remote control parity** — local control socket sink feeding the same command parser; preserved command/feed contract (see §9 for the honest scope boundary).
8. **Other features via `#<code>#`** DTMF.
9. **BLE control/feed parity + new bonded provisioning** — preserve exact GATT contract for existing companion apps; add net-new bonded provisioning characteristics (see §10 — true BLE Wi-Fi onboarding did not exist before).
10. **Only needed features** — not svxlink's full surface.

### Non-goals (explicit divergences from svxlink)

- **Superseded for CTCSS (December 2026):** the two points below were the first design. The daemon now makes and finds the sub-audible tones itself by default (`[ctcss] software = on`, `src/ctcss.c`): the chip is programmed with no tone either way and passes the audio flat while a tone is in use (its emphasis, high-pass and low-pass bypassed; [the voice gets them in software](#the-voice-while-software-ctcss-is-in-use-emphasisc)), a tone can be mapped to a talkgroup of a link (the same tone both ways, set on the dashboard's CTCSS tab), and announcements have a tone of their own or can be switched off. `[ctcss] software = off` gives the chip its tones back, as described below, and then there is no map.
- **No software CTCSS decode.** svxlink's `SQL_DET=CTCSS` / `CTCSS_MODE=2` path (the path the *legacy box actually uses on non-Pro chips*) is intentionally dropped per req #3. All chips are driven Pro-style: RX CTCSS programmed into the chip, gated via GPIO12.
- **No CTCSS→TG OTA mapping** (`CTCSS_TO_TG`) — replaced by `*<TG>#` DTMF (req #5). The `ct` telemetry field is retained for app compatibility but reports empty/static.
- **No multi-node mixing, no repeater logic, no EchoLink, no module framework.** One radio, one selected TG, hotspot semantics only.
- **No bespoke FM-over-IP TCP protocol** (AetherLink's `0xAE 0x27` framing is removed entirely).
- **No CDCSS/DCS in v1** — the AT driver currently emits only CTCSS indices; DCS field-encoding (`D...N/I`) is a future extension.
- **Plain SA818 V1.0** (no hardware CTCSS decode) gets **carrier-squelch-only** RX gating — a documented hardware limitation, not a reason to reintroduce software CTCSS.

---

## 2. High-Level Architecture + Module / File List

### Architecture

```
                         ┌─────────────────────── smartspotd (C, 3 threads) ──────────────────────┐
   RF (FM)               │                                                                            │
  ┌────────┐  AF + SQ    │  ┌─ AUDIO THREAD (SCHED_FIFO) ──────────────┐                              │
  │ SA818  │◄───UART─────┼─►│ ALSA 16k mono ⇄ WM8960                    │                              │
  │ /Pro/  │   PTT GPIO16│  │ de-interleave · Opus enc/dec · PLC        │                              │
  │  868   │───SQ GPIO12─┼─►│ dtmf.c Goertzel (on captured RX PCM)      │                              │
  └────────┘   (COS)     │  │ announce mixer · dtmf_mute gate           │                              │
                         │  └──────┬───────────────────────┬───────────┘                              │
                         │   rx_ring│ digit_ring   tx_ring  │ (SPSC + eventfd)                         │
                         │  ┌───────▼───────────────────────▼──────────── MAIN/CONTROL THREAD ──────┐ │
                         │  │  poll() loop  ·  engine_t FSM (the hub)                                │ │
                         │  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐ │ │
                         │  │  │ radio.c  │  │ command  │  │announce  │  │ control  │  │  state   │ │ │
                         │  │  │ PTT/COS  │  │ *TG#/#c# │  │  voice   │  │ UNIX sock│  │ snapshot │ │ │
                         │  │  └────┬─────┘  └────┬─────┘  └──────────┘  └────┬─────┘  └────┬─────┘ │ │
                         │  │       │             │                          │             │       │ │
                         │  │  ┌────▼─────────────▼──── REFLECTOR (L3) ──────▼─────────────▼────┐  │ │
                         │  │  │ reflector.c (TCP+TLS state machine) refmsg refcrypto pki srv   │  │ │
                         │  │  │                       jitter.c (RX reorder + replay window)    │  │ │
                         │  │  └───────────────┬──────────────────────────────┬────────────────┘  │ │
                         │  └──────────────────┼──────────────────────────────┼───────────────────┘ │
                         │   ┌─ SERIAL WORKER ─┘ (blocking AT, eventfd)        │                      │
                         └───┼─────────────────────────────────────────────── │ ─────────────────────┘
                             ▼                                        TCP 5300 │ UDP 5300
                        SA818 AT cmds                                   ┌───────▼────────┐
                                                                        │  SvxReflector  │
   ┌─ smartspot-ble (Python/BlueZ, separate process) ─┐             │  (be.svx.link) │
   │ GATT 6b1d6a10… ──UNIX ctl.sock──► daemon              │             └────────────────┘
   │ reads /run/smartspotd-state.json ◄── state.c      │
   │ privileged-action-helper ◄── (polkit/setuid helper)   │
   └──────────────────────────────────────────────────────┘
```

### Module / file list (`src/`)

**Reused near-verbatim from AetherLink270-Base** (that project's `src/`, a separate Guru-RF repository):

| File | Responsibility | Change |
|---|---|---|
| `log.c/.h` | stderr leveled logging, `HH:MM:SS.mmm [TAG]` | verbatim |
| `util.c/.h` | SPSC `frame_ring_t`, `mono_ms/ns`, `ct_memcmp` | verbatim + larger ring option (see §4) |
| `config.c/.h` | INI parser + model | extended sections (§11) |
| `sa818.c/.h` | AT driver: DMOCONNECT/VERSION/DMOSETGROUP(+Pro readback)/SETFILTER/VOLUME/RSSI, CTCSS table 0–38 | verbatim |
| `serial_worker.c/.h` | blocking AT off the hot path, cmd ring + result eventfd | verbatim |
| `gpio.c/.h` | libgpiod v2: PTT out, COS edge-in (debounce-by-reread), strap reads | verbatim |
| `radio.c/.h` | `radio_mgr_t`: PTT keying discipline (tx_delay/tx_tail), COS→audio gate, async chip programming, RSSI | verbatim (becomes a pure keying/GPIO layer under `engine.c`) |
| `mixer.c/.h` | one-shot WM8960 flatten (ALC/deemph/HPF off) | verbatim |
| `audio.c/.h` | ALSA full-duplex, de-interleave, Opus enc/dec, PLC, gating atomics | **substantial rework** — retune 16 kHz/320 + DTMF Goertzel tap + announce mixer + `dtmf_mute` gate + emphasis pole + TX dynamics chain |
| `opus_codec.c/.h` | per-radio Opus enc/dec wrapper | **retune** — 16 kHz, 320, 20 kbps, `SIGNAL_VOICE`; application mode pending §15 Q3 |

> Note on `audio.c`: the design language "retune" understates the work. Adding Goertzel DTMF detection, an announce mixer, a `dtmf_mute` local-buffer ring, and the TX dynamics chain inside the `SCHED_FIFO` 20 ms hot path is **significant new realtime code**, scheduled mostly in Phases 3–4. CPU budget on the Pi Zero 2W must be validated.

**New — core engine:**

| File | Responsibility |
|---|---|
| `main.c` | arg parse (`-c`/`-v`), signal handlers, startup sequence, single `poll()` loop, `goto done` cleanup |
| `engine.c/.h` | **the central FSM** (§4): owns state, drives radio + reflector + announce; converts RF events ↔ network actions |
| `tg.c/.h` | talkgroup model `{id, priority, monitored, muted}`; parse `8++,23+,50` notation; selected-vs-monitor set logic |
| `jitter.c/.h` | RX UDP Opus reorder/jitter buffer + **AES-GCM replay window** (keyed on the per-direction counter) + 250 ms post-switch gate |
| `dtmf.c/.h` | Goertzel DTMF decoder on captured RX PCM (runs in audio thread); digit debounce/inter-digit gap |
| `command.c/.h` | `*<TG>#` / `#<code>#` grammar parser + dispatch table |
| `announce.c/.h` | voice/CW announcements over RF (TG change, connect/IP, status, ident, parrot) |
| `control.c/.h` | local UNIX-socket sink (the `127.0.0.1:10000` / `hotspot_dtmf` equivalent) |
| `meter.c/.h` | level and spectrum of samples, for the audio meter of the Control page (main thread; §6) |
| `remote.c/.h` | somebody at a phone or a computer in the place of the radio: their sessions, the key, and the sound each way (main thread; §6) |
| `standby.c/.h` | closes the channel, when nobody would be cut off, while the whole unit is about to go down (main thread; §9) |
| `state.c/.h` | shared live-state snapshot → `/run/smartspotd-state.json` (BLE feed keys) |

**New — SvxReflector client (L3):**

| File | Responsibility |
|---|---|
| `reflector.c/.h` | v3.0 client: TCP control state machine, UDP audio, TG select/monitor, heartbeats, reconnect/backoff |
| `refmsg.c/.h` | Msg* pack/parse: `u32 len` framing, `u16 type`, `u16-len+UTF-8` strings (all big-endian); UDP inner frames |
| `refcrypto.c/.h` | AES-128-GCM UDP (OpenSSL EVP), IV/AAD/8-byte tag; legacy HMAC-SHA1 helper |
| `tls.c/.h` | OpenSSL STARTTLS-on-socket, TLS 1.2 forced, client cert presentation, server verify vs reflector CA |
| `pki.c/.h` | RSA-2048 keygen, CSR (CN=callsign, email SAN), cert/CA/P12 persistence under state dir |
| `srv.c/.h` | `_svxreflector._tcp.<domain>` SRV lookup (libresolv), priority asc/weight desc, fallback host:port |

**Out-of-process BLE helper:**

| File | Responsibility |
|---|---|
| `ble/smartspot-ble` | BlueZ GATT server (Python/D-Bus, fork of `hotspot-bluetooth`); preserves UUIDs/feed contract; talks to daemon via `ctl.sock` + state file; adds bonded onboarding chars |
| `ble/smartspot-ble.service` | systemd unit (root) |

**Privileged-action helper (new — closes the §9 gap):**

| File | Responsibility |
|---|---|
| `helper/smartspot-actl` | small setuid-root (or polkit-invoked) helper that performs the whitelisted system actions (`reboot`/`poweroff`/`systemctl …`/`nmcli`/`ip link`) on behalf of the unprivileged daemon. Argument-validated against a fixed whitelist. |

**Tooling:** `tools/ah-test.c` (standalone hardware bring-up, ported from `aether-test.c`).

**Rationale for the backbone choice:** AetherLink's reuse map is the most accurate starting point (`radio.c` kept as the keying-discipline hub; BLE stays out-of-process exactly as today). We promote `engine.c` to the policy hub **above** `radio_mgr` so RF-event↔network-action policy is cleanly separated from the reflector transport. BLE stays a separate Python process (lower risk, app-compatible, keeps D-Bus out of the realtime C process) — in-process sd-bus BLE is rejected for v1.

---

## 3. Hardware / Platform Assumptions

- **Board:** Raspberry Pi Zero 2W (default) / Pi 4 / Pi 5. The 40-pin header gpiochip differs (Zero/Pi4 vs Pi 5), so the daemon **auto-detects it by libgpiod controller label** (`bcm2835`/`bcm2711`/`rp1`) when `[gpio] chip = auto`; `detect.c` reads the Pi model from the device tree for logging. Opus complexity tuned for Pi Zero 2W.
- **OS:** RPi OS / Debian aarch64. **libgpiod v2.x required** (Trixie or a backport); `gpio.c` is the libgpiod-v2 "version firewall" file. `make pkgcheck` prints the detected version to catch a v1 host at build time.
- **RF chip:** NiceRF **SA818 / SA818Pro / SA868**, 9600 8N1 over UART, AT command set. **Pro/868 have hardware CTCSS decode + emphasis; plain SA818 V1.0 does not** (verified: `Analog-HotSPOT-SVXLink/README.md` + `hotspot-config-online` drive non-Pro chips with software CTCSS today).
- **Audio codec:** Waveshare **WM8960** Audio HAT, full-duplex ALSA, kept flat (ALC/de-emphasis/ADC-HPF disabled). Mono uses **Left** channel. Out-of-tree DKMS driver required (`github.com/waveshare/WM8960-Audio-HAT`). Boards of revision 6 and later have a TI **TLV320AIC3204** instead (in-tree driver, overlay `audiosense-pi`). Which of the two is there, `levels.c` sees from the names of the sound card's controls; the board straps do not tell (revision 6 has those of the 4th generation), and the codec says nothing about the band.
  **Not there yet:** finding the codec *before* its driver is loaded. The predecessor does that (`hotspot-audio-detect`: the sound cards, else the I²C bus, after letting the TI codec out of its reset on GPIO26) and puts the right overlay in `config.txt`. `bootstrap.sh` and the image set up the WM8960 and nothing else, so on a TI board `dtoverlay=audiosense-pi` has to take the place of `dtoverlay=wm8960-soundcard` by hand.
- **Pin map** (hotspot HAT): PTT out **GPIO16** (active-low); COS/SQ in **GPIO12**; SA818 UART **GPIO14/15 = `/dev/serial0`**. Board straps, read once at the start by `detect.c` (input, pull-up, grounded = asserted): **GPIO13 and GPIO6** say which generation the board is, **GPIO5** UHF (on revision 6 the band alone: high is VHF), **GPIO22** (4th generation; the external PTT on revision 6, not read) or **GPIO7** (1st to 3rd) VHF, **GPIO27** (4th generation) high power (1–2 W), else 0.5 W. The band is used, see "Frequency / band"; the rest is logged.
- **UART setup:** `enable_uart=1`, remove `console=serial0,115200` from `cmdline.txt`, disable `serial-getty@ttyS0`, keep `/dev/serial0` (PL011 stays free for Bluetooth — do **not** `disable-bt`).
- **Defaults:** UHF 434.9250 MHz / VHF 145.9250 MHz, narrowband (12.5 kHz), simplex, squelch 8 (the daemon's default when the line is left out, and the installed configuration's), chip AF volume 1, CTCSS 88.5 Hz.

---

## 4. Threading & State-Machine Model

### Threads (3 in-process + 1 helper process)

1. **Main/control thread** — single `poll()` loop. Owns `engine_t` FSM, reflector TCP fd, reflector UDP fd, serial-worker result eventfd, audio RX eventfd, audio DTMF-digit eventfd, per-radio COS edge fd, control UNIX-socket fd, and timer deadlines. Poll timeout = min(next deadline) clamped **5–200 ms**; deadlines come from `radio_tick()` (PTT delay/tail), TCP heartbeat (5 s), UDP heartbeat (10 s), RSSI poll (2 s), DTMF inter-digit timeout, announce queue, reconnect backoff.
2. **Audio thread** — `SCHED_FIFO` prio 10 (via `CAP_SYS_NICE`). ALSA capture+playback 16 kHz/20 ms (320-frame periods); de-interleave mono (Left); **DTMF Goertzel on captured int16 before Opus encode**; Opus encode RX → `rx_ring`; decode TX from `tx_ring` → TX dynamics chain → DAC; PLC on underrun; announce-clip mixing into TX path. Pushes digit events to `digit_ring`. Reads atomic gate flags `ptt/tx_on/cos/gate/dtmf_mute/announce_active`.
3. **Serial worker thread** — blocking SA818 AT exchanges (up to ~2 s) off the hot path; results via eventfd.
4. **BLE process** — Python/BlueZ; writes to `ctl.sock`, reads state JSON.

Concurrency: C11 `<stdatomic.h>` acquire/release for SPSC rings + gate flags; eventfds + `poll()`; `volatile sig_atomic_t g_stop`; `CLOCK_MONOTONIC`. No locks on the audio hot path.

**Ring sizing — important.** AetherLink's `frame_ring_new(16, …)` (16 × 20 ms = 320 ms) is too small to "buffer while busy" an entire remote over (see §4 half-duplex note). The RX-from-network jitter path (`tx_ring` feeding the DAC) is sized for **reorder/jitter only (~6–10 frames)**; it is **not** a store-and-forward buffer. A remote transmission arriving while the local user holds the channel is **not** buffered indefinitely — see the explicit half-duplex policy below.

### Engine FSM

```c
typedef enum {
    ST_IDLE,          /* squelch closed, not transmitting                    */
    ST_RX,            /* COS open (chip: carrier+CTCSS valid) → stream to net */
    ST_DTMF_CAPTURE,  /* COS open AND DTMF detected → buffer locally, decode  */
    ST_TX,            /* network audio → radio (PTT keyed)                    */
    ST_ANNOUNCE       /* local voice clip → radio (PTT keyed, no net)         */
} engine_state_t;
```

| From | Event | To | Action |
|---|---|---|---|
| IDLE | COS asserts (GPIO edge) | RX | start streaming RX Opus to reflector UDP on selected TG |
| RX | DTMF digit detected (`digit_ring`) | DTMF_CAPTURE | set `dtmf_mute=true` → **stop forwarding RX UDP audio**; buffer captured PCM locally; accumulate digits |
| DTMF_CAPTURE | `#` terminator / inter-digit timeout | RX or IDLE | `command.c` parse+dispatch; **discard buffered audio** (DTMF never sent, req #6); clear mute |
| RX | COS deasserts | IDLE | send `MsgUdpFlushSamples(102)`; stop streaming |
| IDLE | `MsgTalkerStart` on selected/monitored TG | TX | `radio_ptt(on)` → wait `tx_delay_ms` → decode UDP Opus → DAC |
| TX | `MsgTalkerStop` + tail timeout | IDLE | stop DAC, hold `tx_tail_ms`, drop PTT |
| IDLE | local announce queued | ANNOUNCE | key PTT, play clip into TX path |
| ANNOUNCE | clip done | IDLE | hold `tx_tail_ms`, drop PTT |

**Whose over it is, and where the answer goes.** An over that comes in has its own link and TG (`in_tg`, `in_who` in `engine.c`), whatever is selected. A reflector sends the audio of one TG only, the one the link has selected there (`reflector_selected_tg()`); the word of who talks comes by TCP and the audio by UDP, so either can be first, and that word is told of all TGs the link monitors. So: the over is followed also when its audio was first (and the selection stays with that network: after the hold `net_revert()` goes to the home TG of the link that is selected then); the word about another TG neither renames nor ends the one that plays; what is not known is left out and not taken from the selection. The hold after a selection (`linger_sec`) and a private call do not run out while somebody talks into the receiver: their over would end up on another TG.

**What became of an over from the receiver** is in the log, one line for each: `rx: sent from 0.52 s after the squelch opened (a voice after 0.14 s)`; when the voice gate let it through late, with what there was before that: `(a voice after 3.12 s; until then loud 2.24 s, of that 1.98 s like a tone or two and 0.00 s noise), without its first 2.08 s`; with `, NETWORK did not take it before` when the link was not ready for it at first; or `rx: nothing of these 2.0 s was sent: ` and why: no voice heard (the same, and for how long there was one), the link not connected or not taking it, a command begun in it, a voice too late in it. 0.5 s of it is the wait for a DTMF command (`command_guard_ms`). Sent is: handed to the link. Whether it arrived only the other side can tell.

**The first moment of an over ("we are missing the first ms of the speech").** Does the speech buffer before the detection and is it passed on, as in TailChaser? From the moment the squelch line opens, yes: the voice gate keeps everything of the over (up to 1 s, `GATE_PREROLL_MS`) while it decides, and once it has heard a voice it sends all of that first, then the rest; nothing is lost there. TailChaser does the same with its `lookback_ms` (500 ms, at `d18734d91e49c8f0c642d0dac0f4bd4ff30e1eea`). What was lost is what came before the line: the SA818 sets its SQ pin some time after its audio is there, the pin's edge reaches the audio thread a little later still, and a block of 20 ms that was read before the edge was thrown away whole. A soft, unvoiced start (/h/, /f/, /s/) is in exactly those milliseconds. TailChaser looks at the squelch in its audio thread and keeps nothing from before it either.

So the audio thread now keeps the last 60 ms (`VOICEGATE_BEFORE_MS`; 3 blocks of 20 ms) that it reads while the squelch is closed, and when the line opens puts the loud ones of them that end right at the line in front of the over's first block, once (`VG_BEFORE` in `voicegate.c`, `before_keep()`/`before_replay()` in `audio.c`). They go through the voice gate and the normaliser as the over does, are not looked at or counted by the gate's decision, and are never a reason to send. Nothing of it is kept: when the over ends, or anything else happened in between. Not replayed: blocks under -65 dBFS; what was received before an over of the hotspot itself, before or while a calibration ran, before the output test, a capture overrun or a new channel or squelch level (`audio_rx_moved()`); the tail of the previous over (the 60 ms after a squelch closes count as its own, `pre_settle`); and none of the kept blocks when a DTMF pair is in one of them. Memory: one ring of 3 blocks a receiver, fixed at the start; time: a copy of at most 60 ms, once an over. It adds at most 60 ms of audio in front of an over; the test checks that the first sound reaches the link no later than it does when the line is on time (and within 540 ms of it), and that the samples from the first one on are those of the on-time run.

What it cannot do: bring back what the module never gave out. With a squelch level of 1..8 the SA818 itself mutes its audio output until its squelch opens, so what happened on the air before that is not in any sample, and no software brings it back. The 60 ms cover the time between the module's audio and its SQ pin, the pin's way to the audio thread, and the 20 ms of a block; a radio that keys and speaks at the same instant, whose first syllable is shorter than its transmitter's rise, keeps that caveat. Tested with the real audio.c, engine and encoder on stand-ins (`tests/radio/test_onset.c`, `make -C tests/radio onset-red` on an earlier source that dropped what came before the line): a recorded /h/ and /f/ whose line comes 1 to 5 blocks late; not on a radio.

**Half-duplex priority (single antenna).** RX (`ST_RX`/`ST_DTMF_CAPTURE`) and TX/ANNOUNCE are mutually exclusive. If `MsgTalkerStart` arrives while in `ST_RX`, the **local user has the channel and wins**: network TX is *not* started. Inbound UDP audio for the brief contention window is dropped (jitter buffer is bounded; it is not a store-and-forward queue), and the engine logs a "busy" event. When COS closes, if the remote talker is still active (`MsgTalkerStart` not yet matched by `MsgTalkerStop`), the engine transitions to `ST_TX` and begins decoding live audio from that point. This is the acceptable behavior req #6 permits ("buffer local audio while decoding") — note the *buffering* requirement of req #6 applies to the **local DTMF capture path**, not to indefinitely buffering remote network audio.

---

## 5. RF Chip Control

### Init sequence (synchronous, main thread, before serial-worker starts)

Per AetherLink `aether-rfchip §4.3`, canonical order:

```
AT+DMOCONNECT                                   # 3× retry, 200 ms apart; expect +DMOCONNECT:0
AT+VERSION                                      # name of the FIRMWARE; "PRO" in it → commands are written with "="
AT+DMOSETGROUP=<bw>,<txMHz>,<rxMHz>,<ctcssTx>,<sq>,<ctcssRx>   # + Pro :1 readback-verify
AT+SETFILTER=<emphasis>,<highpass>,<lowpass>    # 0=ENABLE, 1=DISABLE (inverted)
AT+DMOSETVOLUME=<1..8>                           # chip AF level
```

Concrete UHF default (from `Analog-HotSPOT-SVXLink/hotspot-uhf`; 88.5 Hz = CTCSS table index 8):

```
AT+DMOSETGROUP=0,434.9250,434.9250,0008,8,0008   # narrow, simplex, TX+RX CTCSS 88.5, squelch 8
AT+SETFILTER=1,1,1                                # chip filters OFF (we do shaping) — old/non-Pro board
AT+DMOSETVOLUME=1
```

Field encoding (`sa818.c`): bandwidth `0`=narrow(12.5k)/`1`=wide(25k); freq MHz 4-decimal; CTCSS = **4-digit table index** (0=none, 8=88.5 Hz); squelch single digit `0..8`. SA818Pro `:1`-on-success quirk → 200 ms + `AT+DMOREADGROUP` verify (replicated). Dual-separator `=`/`:` for Pro/legacy.

### Frequency / band
Simplex (tx == rx) unless the configuration says otherwise. Narrowband by default.

**What the module is** nobody tells: `AT+VERSION` gives the name of its firmware, and the command set has no request for a model. The log, the Radio tab and `#3#` call it a firmware version; that "PRO" is in that name decides how commands are written (`=` instead of `:`) and nothing else, and it is no proof of PRO hardware.

**Which band** the radio is for (`config_radio_band()`), the first of these that says one:

| | Source (`band_from`) | When |
|---|---|---|
| 1 | `manual` | `band = uhf` or `band = vhf`, in the configuration or chosen on the Radio tab |
| 2 | `board` | Auto, and the board says it with its straps, see below |
| 3 | `channel` | Auto, and `freq_rx` is a VHF channel: an existing VHF set-up without `band` goes on |
| 4 | `default` | Auto, and nothing of that: UHF |

- What a board says is told beside the band that is in use (`board_band`), also when the owner chose another one. The Radio tab and the log show that they differ; nothing is retuned for it.
- Without a frequency in the configuration the channel is 434.9250 MHz, or 145.9250 MHz on VHF. When only one of the two is there, the other one gets that. The template has 434.9250 for both, and so has an image for the WM8960; an image for the TI codec (revision 6) has none, so that a new card starts on the channel of the band its board says. A frequency that is there stays, 434.9250 too, also when it is not in the band: the log and the Radio tab say so.
- On the Radio tab another band is taken only with a receive and a transmit frequency that are in it (430–440 or 144–146 MHz, within `freq_min`/`freq_max` when those are there), by the same checked change as any channel: at once, also while something is received (not while the transmitter is keyed, its tail included), read back from the module, and not kept when the module does not take it. When only the choice changes and the channel fits, the radio is not touched. Auto never goes from UHF to VHF because of a frequency alone.
- The control port's `set_config` saves one setting at a time for the next start, and refuses a band that the saved frequencies are not in, and a frequency that is not in the chosen band.

**What the board says.** It pulls lines of the 40-pin header to ground. `detect_straps()` (`src/detect.c`) reads them once, at the start, as inputs with the Pi's pull-up, so that a line the board leaves alone reads high:

| GPIO 13 and 6 | Board | GPIO 5 low | GPIO 22 low | GPIO 7 low | Both low |
|---|---|---|---|---|---|
| both low | 4th generation | UHF | VHF | not looked at | UHF |
| one of them low | 1st to 3rd generation | UHF | not looked at | VHF | VHF |
| none low | from before the straps | not looked at | not looked at | not looked at | says no band |

**Revision 6** (2026-K-941, the board with the TI TLV320AIC3204) has GPIO 13 and 6 low as the 4th generation has, and GPIO 5 alone says its band: low is UHF, high (left open, read with the pull-up) is VHF. Its GPIO 22 is the external PTT and is not looked at. A GPIO 5 that cannot be read says no band, so the radio is on UHF by default. `main.c` finds the codec by the sound card's controls before it reads the straps; that is the one thing that tells revision 6 apart. With other straps than those two low, or with any other codec, the table above holds.

- This is the map of the program before this one, which works with every board there is: `detect_hat()` in `hotspot-detect` of Analog-HotSPOT-SVXLink, at `3db45faaaefe4e5eb6fa5fe8c0d09475d8de9e98`. Its answers to all 64 readings are in `tests/radio/straps.txt`, and `tests/radio/test_band.c` holds `detect.c` against them. The two orders when both are low are that program's too: some VHF boards of the first generations have both.
- VHF has another line on a 4th generation board than on the ones before it, and each is for something else on the other board. So the board comes first, and only its own lines are looked at.
- A line that cannot be read is no answer. A band is said only when that line could not have made it another one; when it is one of the two that say which board it is, none is said. (GPIO 7 cannot be read while the kernel's SPI has it: `dtparam=spi=on`.)
- A board from before the straps needs `band = vhf`, or a VHF channel, when it is one. `[gpio]` has the numbers, and -1 there is a line that is not read.
- GPIO 27 is a strap for the power on a 4th generation board. It is logged, and nothing is done with it.
- Which generation a board is says nothing about the radio module on it, its firmware or the codec.

**What the Radio tab calls the hardware.** One rule of the owner's, for the *Hardware model* line of the Radio tab only (`MODEL_RULE` in `image/setup/smartspot_setup/radio.py`): `RF.Guru Hotspot UHF 5th gen` when all three hold, and the model stays unknown otherwise, as before:

- the module said exactly `SA818S_V1.2`: `firmware` of `get` on `radio.sock`, and `firmware_whole` true there (nothing of what it said was left out to make it fit: a reply with a character that is not shown, or longer than the field, never counts);
- the board's straps say UHF: `board_band`, not the band in use, the one chosen, or a frequency;
- the codec found is the TI TLV320AIC3204 (`audio.codec`, from the sound card's own controls).

It is a name on a page. The firmware line, the band and where it came from, the log's word for the generation of the straps, and the pins stay as they are.

### Software CTCSS and squelch

The module's squelch line opens capture. With software CTCSS enabled, `ct_block()` feeds the selected PCM channel to the detector before the 300 Hz high-pass and the de-emphasis of the voice (`voice_block()`). The detector tracks DC offset at 10 Hz and analyses 20 ms of samples at a time, keeping 300 ms across read boundaries. A tone must reach −60 dBFS peak, stand 15 dB above the surrounding noise and beat the adjacent bins by 6 dB for 60 ms. The detector publishes the confirmed tone with the squelch opening it belongs to and wakes the engine. A mapped tone can select a talkgroup even when the voice gate forwards nothing. A rapid re-key invalidates the previous result.

The engine chooses the outgoing tone for the link and talkgroup supplying the audio. Standalone announcements use the saved `announce_tone` unless `announce_follow` is on. In that case the engine looks up the current selection, falling back to the radio tone when the map has no match or the station is parked. See [the dashboard API](API.md#110-the-ctcss-tab).

### Data under the voice (`[subaudio]`, on by default)

`src/subaudio.c` adds a short data frame to what the hotspot transmits: its callsign, the mode, the talkgroup and the station that is heard. It is a π/4-DQPSK signal of 31.25 symbols a second on 280 Hz, in the gap between the highest CTCSS tone and the voice, and no tone: the format, the level and why no CTCSS detector confirms a tone in it are in [`SUBAUDIO.md`](SUBAUDIO.md). In `build_playback()` the voice first passes a high-pass that keeps it out of 260 to 300 Hz (before its limiter), and the data is added last, beside the CTCSS tone, with its peak taken off the speech ceiling too. The engine tells the audio thread what the next frame says whenever that changes (`sa_sync()`); the audio thread takes it without a lock when a frame begins. Tests: `tests/radio/test_subaudio.c`. PortaRF decoded a frame sent on the air on 2026-12-25.

**The other way** (`[subaudio] input`, on by default): a station's radio can send [a frame about itself](SUBAUDIO.md#a-stations-own-frame), and the daemon reads that one and no other. `process_capture()` gives every block of the first radio's channel to `station_listen()` as the sound card had it, before the tone detector and the voice filters, on the audio thread; `subaudio_dec_run()` finds the frame. It counts while the squelch is open or the tail of the over is still coming in, and what is known is forgotten when the squelch closes or opens again. The audio thread publishes it without a lock and wakes the main thread; `audio_station()` reads it, `control.c` puts it in the snapshot as `station` and pushes a new snapshot when it changed. `send_block()` begins with the high-pass that takes the frame off, before the leveller and the codec, so no link and no parrot gets it. With `input = false` there is no receiver, and neither step does anything. The three places in `audio.c` are marked `SUBAUDIO-INPUT`; the engine has no part in it, because it gets coded audio only. Tests: `tests/radio/test_station.c`, in software: no such frame was received from the air.

### Hardware CTCSS (original design, now optional with `software = off`)

- **TX CTCSS:** chip encodes, `DMOSETGROUP` field 4 (default index 8 = 88.5).
- **RX CTCSS:** chip decodes in hardware, field 6. On **Pro/868** the chip asserts its SQ pin only when RF > squelch **AND** the programmed RX tone is present (`aether-rfchip §3`).
- **Squelch level:** field 5, `squelch` of `[radio.*]`: 8 unless the configuration says otherwise. The Radio tab sets 1..8 without a restart: `squelch N` on `radio.sock` (`radioctl.c`), the same retune as a channel, with the frequencies, width and tones the module has, read back and rolled back (`tests/radio/test_squelch.c`).
- **Gating:** SA818 SQ pin → **GPIO12** → read as **COS** via libgpiod v2 both-edge events, debounced by re-reading level (`gpio_cos_drain`). `radio_on_cos_event()` → `audio_set_cos()` → RX audio is Opus-encoded and streamed to the reflector **only while COS is open** (`rx_gate=cos`). **Zero software CTCSS/squelch DSP.**

> **Honesty note (req #3).** The legacy box's *provided* `svxlink.conf` uses `SQL_DET=CTCSS` / `CTCSS_MODE=2` — i.e. **software** CTCSS — on non-Pro chips. The hardware-CTCSS→GPIO path (`SQL_DET=GPIOD`, `SQL_GPIOD_LINE=!12`) is applied *only on SA818Pro* by `hotspot-config-online` (a runtime override; the GPIOD config file itself was not in the reference set, so this claim is reconstructed from prose, `[UNVERIFIED]` at the config-file level — but the chip behavior of asserting SQ on tone-valid is verified by AetherLink's COS design). Consequently req #3 is **fully met only on Pro/868 hardware**. On plain SA818 V1.0 the daemon programs field 6 = 0 and gates on **carrier squelch only** (any on-frequency signal opens the gate; no tone gating; no CTCSS→TG). This is a real regression vs. the legacy non-Pro behavior and must be accepted by the owner (§15 Q2).

- **CDCSS/DCS:** out of v1 scope (driver emits CTCSS indices only). Future: extend `sa818_set_group` with `D...N/I` encoding.

Runtime re-programming (a `*<code>#` mapped to a freq/CTCSS change, if ever configured) goes async through the serial-worker queue. RSSI is telemetry only, asked once for every opening of the squelch (on an SA868S every answer puts a tick in the received audio), never a gating decision.

---

## 6. Audio Pipeline

### ALSA / codec
- Device `plughw:0` (WM8960), opened twice (capture + playback), `SND_PCM_ACCESS_RW_INTERLEAVED`, `S16_LE`, **2-channel stereo** code path (mono radio uses Left).
- **Sample rate 16000 Hz** (retuned from AetherLink's 48 kHz to match the reflector codec). **Period 320 frames = 20 ms.** Buffer 4 periods (80 ms). xrun recovery: `-EPIPE`→prepare, `-ESTRPIPE`→resume/prepare; the playback then gets its silence back (`refill_playback()`), or it would run dry again every period, and the log says so, at most once in ten seconds.

> `[NEEDS LIVE VERIFICATION]` The legacy box runs the WM8960 at **48000 Hz** (`CARD_SAMPLE_RATE=48000`) and lets svxlink resample to/from 16 kHz internally. Running the WM8960 **natively at 16 kHz** is asserted to be clean but is **not verified** against the HAT/driver. Fallback plan if 16 kHz does not clock cleanly: run ALSA at 48 kHz and resample 48↔16 kHz in `audio.c` (adds CPU + a resampler dependency such as libsamplerate or a fixed 3:1 polyphase filter). Decide on bring-up.

### WM8960 mixer (one-shot at boot, `mixer.c`, from `hotspot_volume`)

*The WM8960 codec. The TLV320AIC3204 has its own levels ("The output level of the TLV320AIC3204" below).*

Flat: `DAC Deemphasis Switch=0`, `ALC Function=0`, all ALC params 0, `ALC Mode=1`, `ADC High Pass Filter Switch=0`.

**TX drive (Headphone, DAC→SA818)** is **bandwidth-dependent** because wide FM needs more deviation than narrow: `headphone_pct = auto` selects **77 % for narrow, 81 % for wide** from the primary radio's `bandwidth` (an explicit `0..100` overrides). Set in `main.c` before `mixer_apply_raw_audio()`.

**RX gain (Capture, SA818→ADC)** is **per-radio** and can't be a fixed default — the analog-RX audio level varies widely between SA8x8 module batches/clones. It is set from `capture_pct` (default 19) and is meant to be set by the **input auto-tune** (below).

### Input level auto-tune (✅ implemented — on a DTMF code of one's own; BLE dropped, see §10 note at top)

The RX-from-radio level differs per chip, so the operator runs a one-shot calibration. **As built (Phase 4B):**

1. trigger via OTA DTMF, on a code the owner gives it (config e.g. `code.09 = tune_input`; none as it comes, the Radio page is the usual way); a BLE trigger is reserved for Phase 6;
2. the hotspot announces a CW prompt `TUNE TALK`, then **arms RX metering and waits** for the operator to key up (20 s timeout);
3. `audio.c` tracks the peak `|sample|` over that one transmission (the over is measured locally, not relayed);
4. on key-down it computes `capture_pct = cur_pct * 16000 / peak` (target ≈ −6 dBFS, clamped 5..95), applies it live (`mixer_set_capture` on the WM8960 "Capture" control), **persists** it to `<state_dir>/capture_pct`, and announces `RX <in%> GAIN <new%>`;
5. `main.c` reloads the persisted value at boot. **Re-running refines** (the new gain is the next run's baseline), which absorbs the percent-vs-dB nonlinearity — this replaces the originally-planned two-pass soft/loud measurement with a simpler iterative single-pass.

Until a run happens, `capture_pct` is the configured default (19).

### Input level calibration from the Radio page (`calibrate.c`, `radioctl.c`)


The same intent, without keying the transmitter, for both codecs. One job at a time, owned by the daemon and asked for on `/run/smartspotd/radio.sock` (`cal-start`, `cal-keep`, `cal-apply`, `cal-done`, `cal-stop`, each with the number it was started with):

| phase | until | then |
|---|---|---|
| `wait` | 100 ms of voice were heard, 30 s at most | `measure`, or over; too loud: the gain goes down, and it goes on waiting |
| `measure` | 20 s later by the daemon's clock, pauses and new overs included | the verdict: `ready`, or over; clipped: the gain goes down, and `wait` again, 80 s in all at most |
| `ready` | the setup service asks for the gain to be set (10 s at most) | `set` |
| `set` | the setup service has written the configuration and says so (10 s at most) | over; otherwise the old gain is put back |

- **The gain it listens with** is the highest one a calibration uses (TLV320AIC3204: step 80, +40 dB; WM8960: 95 %), so that a voice is not missed because the gain there was is far too low. It is set once the engine has the receiver to itself. More than 3 blocks that clip turn it down by 6 dB, whoever made them; while it waits and in the first 2 s of a measurement, blocks above -6 dBFS do so too. The change is made by the main thread; what comes in until the sound card's buffer is through and 100 ms more (counted in periods, not in time) is dropped, and the measurement begins anew: levels at two gains are never mixed.
- **And back**: after the measurement, or however it ends, the codec gets the exact step it had, read back on both channels, and the engine is free again when the sound card's buffer is through. If it does not take that, nothing is relayed or transmitted, it is tried again every second, and `get` says `"stuck":true`. `<state dir>/../cal_input` ("codec step") is there from before the first change until the gain is right again: `radioctl_recover()` at a start sets what is configured, else that. Without that file there is no calibration.
- **Measured** is what the converter gives, in blocks of 20 ms, voice as the voice gate tells it (but from -64 dBFS, as the gain may be far off). The first 200 ms of an over, its last 100 ms, and DTMF do not count.
- **The gain** brings the 95th percentile of the peaks of voiced blocks to -9 dBFS, and the 4th highest block not above -3. A change under 1 dB is none. WM8960: 0.75 dB a step, 5 to 95 %. TLV320AIC3204: PGA, 0.5 dB a step, 0 to 80 steps. It refuses what that range misses by more than 3 dB. "No change" is told from the gain there was, not from the one it measured with.
- **Refused before it starts** when the codec is not known, its input gain has other steps, the channels differ, ALC or AGC is on, or the AIC3204's ADC level is not 0 dB.
- **Started also while something is received**: the squelch that is open, noise or a station, is no reason to wait. An over that is on is ended for the links there, as a squelch that closes would (`engine_end_over()`: the end of the over is sent, a parrot recording is dropped), and its rest is measured as the first over; noise alone sets nothing, as before (`no voice was heard`). Not while the hotspot transmits, the output test is on, a channel is being set, `#09#` tunes, a call or a power action is on, or the module's channel is not known: each is told as what it is.
- **Meanwhile** `engine.c` transmits nothing and opens no over for the links, `audio.c` encodes nothing of what is measured, also not the rest of an over that outlasts it, DTMF is not heard, and everything else that asks for the radio is told that a calibration is on. Nothing of the audio is kept: 8 bytes or so a block, until the next one.
- **It ends by itself**, with the old gain, when nobody asks for 6 s, when the sound card gives nothing for 2 s, and when the program is stopped.

### The output test: a tone, or two (`engine.c`, `radioctl.c`, `audio.c`)


For a deviation meter or a second receiver. `[audio] output_test` (read at the start) allows it: left out it is on, written `off` it is not; `get` tells which of the three (`"policy"`: `default`, `on`, `off`). It is asked for on `/run/smartspotd/radio.sock` alone: `test-start <32 hex> one|two`, `test-keep <32 hex>`, `test-stop`. The setup service asks on behalf of who is signed in; no remote command, DTMF code, link, or the control port can. The setup service also keeps `default` to the unit's own network: a start or a keep that came in through the owner's HTTPS frontend (the socket of `Front` in `portal.py`; nothing a request says) needs `on`, written by the owner (`image/setup/smartspot_setup/radio.py`).

| | |
|---|---|
| `one` | 1000 Hz, peak 8192 of 32768 (-12 dBFS) |
| `two` | 700 + 1900 Hz at once, each 6 dB down: the same peak. The frequencies are those of TailChaser's two-tone test |
| at most | 300 s from the start until the transmitter is off, by the monotonic clock (`ENGINE_TEST_MS`). The tone ends 0.1 s and the tail of the transmitter sooner. Worked out once: no `test-keep` moves it |
| kept on | by a `test-keep` with the same number every 2 s at most (`ENGINE_TEST_LEASE_MS`). That of another page, or of before, keeps nothing |
| between two | 3 s |

- **It starts** when the engine is idle, the squelch is shut, no clip is under way, no calibration runs and the hotspot is not muted or being stopped, and when the one who asked is still there to hear the answer. It is never put in a queue: refused is refused. Nothing starts one at the start of the program, after a reconnect or after a calibration.
- **It ends** at the first of: the 300 s, 2 s without a `test-keep`, `test-stop`, the squelch opens (where the module can hear while it transmits: the SA818 does not), a link has an over for RF, a clip, a DTMF selection or a saved change that wants the channel, the program is stopped. The transmitter then goes off after its usual tail, as after every over. `get` says what is on, for how long yet, and why the last one ended.
- **Two clocks, one end.** The main thread ends it; but the audio thread makes the tone sample by sample (`tone_make()`: whole numbers for the phase, 10 ms soft start, no buffer) and stops by itself after the number of samples that the test may have. A main loop that hangs does not mean a tone that goes on.
- **The way out** is that of every other sound for RF: the same ring position, the same transmit delay, the same tap for the audio meter. Not through the encoder, so no link hears it. There is no limiter behind it: -12 dBFS stays below full scale in the converter, and the output level comes after that.
- **What is not there:** a time-out timer for the transmitter, or a thermal limit. Neither the program nor the module has one for any kind of transmission; the 300 s are the only limit of this one.

### The internal parrot from the Radio page (`radioctl.c`, `engine_parrot_arm()`)


The same switch as `#2#` (and any other code the owner gives `parrot`): one state, `parrot_on`, and one action, `parrot_set()`, which also tells the dashboard (`parrot` event; `engine.parrot` in the snapshot). `#2#` says so on the air; the Radio page does not, so arming it there keys nothing. The setup service asks on `/run/smartspotd/radio.sock`: `parrot on`, `parrot off`; `get` says `parrot: {armed, playing}`.

- **Armed** also while something is received: an over that is on then goes to the links to its end as it was (`parrot_next`), and the normaliser is switched off for the parrot only when the next one begins. Not while the hotspot transmits, or while the output test, a calibration, `#09#`, a call, a power action, a channel being set or a closed channel has the radio (`engine_uses()`; the table in `radioctl.h`). So the over that is recorded is always one that begins after it. Then, as with `#2#`: that over (10 s at most, `PARROT_RING_FRAMES`) goes to no link and is played back when the squelch closes; who keys up meanwhile comes first, and it stays armed.
- **Disarmed** at any time: what was not played back yet is dropped (the transmitter goes off after the few frames that are queued, and its tail), and the rest of an over that is being recorded goes nowhere (`over_had_command`).
- It is not written down: off at every start, as it always was with `#2#`. While it is armed a save of the links waits, and Reboot, Halt and Shut down are told that the channel is busy (`engine_busy()`: `echo`; `standby.h`), as with `#2#` before.
- The setup pages arm it for who is signed in on the local network only: not on the setup network, and not through the owner's HTTPS frontend. That is told by the listener the request came in on (`Front`), not by anything the request says of itself. Disarming is taken from both.
- The control port (`control.c`) has no way to it. Every open dashboard is connected there, also one that came through the frontend, and that port cannot tell which one that is: so it does not ask, it has no such command. `feature` does not know `parrot`, and `engine_api_feature()` does not take that name from anybody. Tests: `tests/radio/test_parrot.c` (all three ways into the program), the class `Parrot` of `tests/apply/test_rig.py` (the whole hotspot with its pages).

### The output level of the TLV320AIC3204 (`levels.c`)


Two controls of the codec make it, one behind the other. Each is written on both channels and read back.

| ALSA control | `[audio]` | steps | who sets it |
|---|---|---|---|
| `PCM Playback Volume`, the digital volume of the converter | `ti_output` | 0.5 dB: 0 is −63.5 dB, 127 is 0 dB, 175 is +24 dB | nobody: it is put at 125 (−1.0 dB) at every start, and by Restore radio defaults |
| `LO Driver Gain Volume`, the analog line-out driver behind it | `ti_lo_gain` | 1 dB: 0 is −6 dB, 6 is 0 dB, 35 is +29 dB | the Transmit level slider of the Radio page, from 0 to 18 (−6 to +12 dB). Left out: 6 |

**Why the digital volume stays at −1.0 dB.** Above 0 dB a full-scale sample has no room left in the converter and is clipped. That distorts, and gives hardly any more deviation. On the bench (a 5th-gen unit on 434.925 MHz, narrow, read with PortaRF) step 139 (+6.0 dB) gave a running peak of 2063/−1954 Hz, against 1848/−1825 Hz at step 125: 7 dB of digital volume made about 1 dB. The line-out driver was at 0 dB both times. So the level is set behind the converter.

**Why 0 dB is the default and +12 dB only the end.** On 2026-12-25 the driver was turned up on a 5th-gen UHF unit (434.925 MHz, narrow, read with PortaRF), with a 1 kHz tone and with 700 + 1900 Hz, both at −12 dBFS peak. They stay clean up to +12 dB, and the deviation still goes up there (±1.78 kHz, SINAD 23 dB). At +18 dB it hardly goes up any more (±1.85 kHz) and SINAD is 15 dB; at +28 dB they are ±2.05 kHz and 12 dB. It never passed 2.5 kHz: the module's limiter holds the swing near ±2.1 kHz, so past +12 dB the module compresses, and what is added is distortion. Speech is louder than those tones and reaches that limiter sooner: heard on the air, voice is overdriven at +12 dB. So the default is 0 dB, where a full-scale peak reaches the module as strong as the tones did at +12 dB. The slider goes above 0 dB only when the card says through ALSA (`SNDRV_CTL_TLVT_DB_SCALE`) that its steps are the ones in the table; otherwise it ends there.

**What is kept.** The configuration of the program is the only place: `levels_start()` applies it at every start, over what the codec's set-up (`image/audio/ti-audio`) gave, and nothing is stored through ALSA (`alsactl`). The page shows what the program reads back from the codec. `smartspotd -C` refuses a `ti_lo_gain` outside 0 to 18. A file from before `ti_lo_gain` still loads: a `ti_output` other than 125 is not followed, and the log says so; `ti_output_max` is read and used by nothing. The TI images still write that one (`SMARTSPOT_TI_OUTPUT_MAX`, `image/customize.sh`), because a program from before this does not start with `ti_output = 125` under its own ceiling of 104.

It is a level in the sound path. What deviation comes out of it depends on the module, its emphasis and filters, and has to be measured: with software CTCSS in use, which bypasses those, and without it.

On the RF.Guru Hotspot UHF 5th gen, Restore radio defaults sets `ti_input` 47 (+23.5 dB) for software de-emphasis and `ti_lo_gain` 6 (0 dB), with `ti_output` 125. On a new card, `first()` in `image/setup/smartspot_setup/radio.py` does so once if none of the three is saved.

### One level for the links (`rxnorm.c`)


Stations differ in deviation and microphone. `[audio] normalize` (default on) brings each over to one speech level before it is coded: `normalize_target_db` (-20 dBFS RMS, -40..-3), by `normalize_max_gain_db` (30, 0..40) at most. It is what TailChaser does to its receiver, with the same measures, limits and defaults; at 16 kHz and blocks of 20 ms the two give the same samples (`make -C tests/radio norm-parity`). These are settings of the file alone, read at the start.

`process_capture()` in `audio.c` runs squelch → CTCSS detection → while software CTCSS is in use the 300 Hz high-pass and the de-emphasis (`emphasis.c`) → meters → DTMF → calibration → voice gate with its pre-roll → `send_block()` → `tx_filter_chain` → **normaliser** → Opus → every link.

| what | hears |
|---|---|
| SvxLink, BrandMeister, D-STAR, Fusion, EchoLink, AllStar (RF → link) | one level: there is one encoder, and all of them take what it gives |
| voice gate, DTMF decoder, meters, calibration | receive audio after that high-pass and de-emphasis, or as it came |
| parrot (`#2#`) and `smartspotd -L` | the receiver: their echo goes on the air, where the level is the deviation |
| link → RF, announcements, roger beep, output test | not concerned |

- **Measured**, every 20 ms: the RMS above 200 Hz (hum and CTCSS are below). At -65 dBFS or less there is nobody, and 18 dB below the level it is a pause: neither says anything. Otherwise the level goes 35 % of the way to a louder block and 2 % to a softer one.
- **The gain** is what is missing to the target, +30 to -20 dB. It falls by 3 dB in 20 ms at most, rises by 0.25 dB, and moves across the block without a step. Above 0.70 of full scale the wave is bent (tanh) and not cut off.
- **A new over** has no level yet, and begins at once with that of its first block above -65 dBFS. Until then the gain is the last one's. It is the over the links are told of: the end of the last one, still in the sound card when the squelch opens again, is not taken for the beginning of the new one.
- **The first half second is the weak part** of it, here as in TailChaser: an empty carrier that hisses above -65 dBFS, or a soft first sound, turns the gain up to 30 dB, and it takes 100 to 200 ms to come down on the first loud syllable, which is bent meanwhile.
- **Noise can be taken for the level**, here as in TailChaser: after a pop as the squelch opens, or a burst of noise in the middle of an over, a talker more than 18 dB below it is a pause, and stays one until the over ends. A weak station then goes out as soft as it came in, or softer. The log line gives it away: a station that is weak on the meter, "speech at -12 dBFS" and a gain below zero.
- A link's own `tx_level` comes after it, so it only says how loud that link is, the same for every station: 100 is what is meant, and far above 200 it clips. A link that is added on the Links tab starts at 100, whatever its section had from a template of before; a link in use keeps what it has. How long a selection stays is no link's: it is `linger_sec` in `[node]`, for every network (a `linger_sec` that a link has of before is read by nothing, and taken out by `retire.py`).
- **Not the same as there**: a DTMF digit is left out of the over here, there it is silence; the pre-roll is 1 s here, 500 ms there; periods other than 20 ms are measured in pieces of 20 ms, and a shorter piece moves level and gain by as much less.
- It takes no memory, waits for nothing and delays nothing. The log says per over how loud it came in and what was done: `rx: speech at -31 dBFS, normalised by +11 dB`.

### One speech level for what the links give the transmitter (`txlevel.c`)


SvxLink, D-STAR and BrandMeister give the transmitter their speech at levels far apart: the station that sends it, a normaliser there or none, the vocoder that made it. Before it goes on the air every stream is brought to one speech level, the level the links are given (`[audio] normalize_target_db`, -20 dBFS). It is what TailChaser does to talkgroup audio, with the same measures, limits and defaults: those of `rxnorm.c`, but +15 dB at most, and with a look-ahead of 100 ms. `[tx] normalize` (default on) and `[tx] normalize_max_gain_db` (15, 0..40) are settings of the file alone, read at the start. At 16 kHz and blocks of 20 ms the two give the same samples (`make -C tests/radio tx-parity TAILCHASER=<a checkout of it>`). The code is SmartSPOT's own, GPL-3.0-or-later; none of TailChaser's is in it.

`build_playback()` in `audio.c` runs `tx_ring` → Opus decoder (or its loss concealment) → **measurement** → `auto_duck` → **the block from 100 ms before, at the gain** → `output_delay_ms` and squelch-tail trim → announcement mixed under traffic → while software CTCSS is in use the 300 Hz high-pass, the low-pass and the pre-emphasis (`emphasis.c`) → **speech ceiling** → **CTCSS mix** → sound card and the copy for the meter and Listen.

| what | gets |
|---|---|
| SvxLink, D-STAR, BrandMeister, and the other links (link → RF) | one speech level, 100 ms later than they would without it: they share the TX ring and its decoder |
| the meter and Listen (`audio_tap_*`) | what the transmitter gets, so the levelled audio |
| the duck | the audio as it came: it is measured before the duck, and the duck decides as before |
| announcements, the roger beep, the output test, the clip mixed under the traffic | not levelled: they are not in the ring. The ceiling holds them too |
| the CTCSS tone made in software (`[ctcss]`) | added last with reserved headroom, independent of speech gain or delay, and not pre-emphasised. The output test uses no CTCSS, and no emphasis |
| the parrot (`#2#`, the Radio tab) and `smartspotd -L` | as they came in, without the 100 ms: the engine and `main.c` switch the stage off for them (see below) |
| RF → link (`rxnorm.c`, the voice gate, DTMF, the meters, the calibration, each link's `tx_level`) | not concerned |

- **Measured**, every block as the decoder gave it: its RMS above 200 Hz (a one-pole high-pass for the measurement only; the audio is not filtered). At -65 dBFS or less there is nobody, and 18 dB below the level it is a pause: neither says anything. Otherwise the level goes 35 % of the way to a louder block and 2 % to a softer one. What the decoder makes up for a frame that did not come is not measured.
- **The gain** is what is missing to the target, +15 to -20 dB. It falls by 3 dB in 20 ms at most, rises by 0.25 dB, and moves across the block without a step. Above 0.70 of full scale the wave is bent (tanh) and not cut off.
- **It looks ahead**: the gain that the newest block calls for goes on the block from 100 ms (5 blocks) before. A word at -8 dBFS after 4 s at -40 dBFS: the quiet part went out at +15 dB, the word's first 20 ms at +0.6 dB, and its first 100 ms peak at 0.45 of full scale (`test_loud.c`). Without it those 20 ms would go out some 25 dB too loud, and bent. That costs 100 ms on the way to the transmitter: the engine waits that much longer for the end of an over before it unkeys (`in_stop_wait()`, `tx_held_ms()`).
- **A new stream has its own level**: its first block above -65 dBFS sets it, and the gain goes there at once, from the gain of before across that one block. So it comes with every over (TX audio switched on), with a new stream (`audio_net_level_reset()`) and when the stage is switched on again. What is still held of the stream before goes out at the gain that one ended with. Five levels from -32 to -8 dBFS, 23.7 dB apart as they came, come out within 0.8 dB of each other, the first half second of each at -18.9 to -19.6 dBFS.
- **The first block decides much**, here as in TailChaser: a soft first sound sets a high gain, which comes down by 3 dB a block on the first loud syllable (the look-ahead hides most of that). The measuring filter is not reset with a new stream (TailChaser's is not either): a stream cut off in the middle of a word leaves a step that is measured in the first block of the next one, which then begins at a lower gain and comes up by 0.25 dB a block. A talker who ends with the end of a word, as people do, leaves nothing.
- **Noise is turned up as speech is**, here as in TailChaser: nothing tells speech from anything else above -65 dBFS. White noise at -50 and -35 dBFS goes out +15.0 dB louder, receiver noise at -30 +13.5 dB, a 1 kHz tone at -30 +13.6 dB, DTMF at -20 +0.4 dB; a hum of 50 Hz is measured some 12 dB softer than it is, and at -56 dBFS it is nobody: silence, white noise at -75 and that hum go out sample for sample as they came (`test_loud.c`, `auto_duck = off`). In a pause the gain stays at what the level calls for, so the noise in it is turned up no more than the talker around it (the duck lowers it as before).
- **Without a reset** a much softer talker after a loud one begins at the loud one's gain: much of their speech is a pause to it, and the level lets go of the loud one by 2 % a block that is not. Measured: the first half second of a talker at -32 dBFS after one at -8, transmitter on all along, went out at +14.9 dB with the reset and at -7.4 dB without it; nine seconds in, both were at -21.4 dBFS.
- After `txlevel_new()` it takes no memory, waits for nothing and makes no system call: a few multiplications a sample, and a look-ahead of 6 blocks a radio (`txlevel_t`, about 4 KB at 20 ms).

| constant (`txlevel.c`) | value | |
|---|---|---|
| target | `[audio] normalize_target_db`, -20 dBFS | the level the links are given |
| `[tx] normalize_max_gain_db`, `LEAST_DB` | +15 dB (0..40), -20 dB | TailChaser's for what it transmits; `rxnorm.c` has +30 |
| `NOBODY_DB`, `PAUSE_DB` | -65 dBFS, 18 dB | nobody, and a pause |
| `LOUDER`, `SOFTER` | 0.35, 0.02 a block | the level of the loud parts of the speech |
| `FALL_DB`, `RISE_DB` | 3 dB, 0.25 dB a block | down fast, up slowly |
| `HUM_HZ` | 200 Hz | hum and CTCSS out of the measurement |
| `BEND` | 0.70 of full scale | bent above it, never cut off |
| `TXLEVEL_LOOK_MS` | 100 ms | TailChaser's `NET_LOOK`, 5 blocks of 20 ms |

**Switching and resetting** (`audio.h`, and `radio_set_net_level()`, `radio_net_level_reset()` in `radio.h`), from the thread that pushes TX audio (the main loop). With `[tx] normalize = false` there is no stage, and both do nothing.

- `audio_set_net_level(a, radio, on)`: off, the decoded frames go to the duck and the delay exactly as they came, from the next frame decoded; on again, as a new stream. An atomic the audio thread reads per frame. A transmission that begins with it off has no look-ahead; one that it is switched off in keeps its 100 ms to the end, and what is held goes out first.
- `audio_net_level_reset(a, radio)`: the next frame given to `audio_tx_push()` begins a new stream, whether the transmitter stays on or not. Frames that are already in the ring or held play on with the gain of the stream they belong to. The mark lies beside the frame (`lev_mark`, twice as many places as the ring has), written before the frame is pushed and read after it is popped, so the ring orders the two and no reset is lost. Frames dropped from the ring (`audio_tx_discard()`: `radio_tx_discard()`, and the PTT line going up or down) are dropped from the look-ahead too: they go out as silence.

The engine switches it off for the parrot's echo, from `parrot_start()` until the echo is over, however it ended (`parrot_level_back()`: drained, cut short by the local user, or disarmed), and `main.c` for `-L`: what is played back there is the station's own deviation. A new stream begins with the first frame of:

- a new over, or a link that takes over from another one (`engine_on_net_audio()`);
- a new stream that a backend reports while the transmitter stays on: BrandMeister a new stream id, D-STAR and Fusion a new header (`engine_on_net_stream()`, from `main.c`);
- the next talker after SvxLink said that its talker stopped (`RE_TALKER_STOP`), when that one's audio comes before the end of the last over was played out (`in_stop_at`);
- another talker than the one that was told (`in_over_tell()`): another callsign, or another DMR id.

Not when SvxLink names its talker after the talker's first audio (the word comes over its TCP connection, the audio over UDP, either can be first): that is no other talker, and the level goes on where it was.

### The transmit ceiling (`[tx] limit_db`, `txceil_*` in `txlevel.c`)

`[tx] limit_db` sets the peak budget from −30 to 0 dBFS. The default 0 uses the full 16-bit range. With a software tone, `txceil_reserve()` subtracts its peak from the speech budget before playback. When a lower ceiling is configured the tone can use up to 40% of that ceiling, leaving at least 60% for speech. This allocation stays constant through words and pauses. The limiter bends speech above 80% of its budget towards the maximum (tanh). With no tone and no configured ceiling it leaves the samples untouched. The encoder adds the sine after limiting, so loud speech cannot suppress it. Short ALSA writes resume at the next unwritten stereo frame.

### The level of the announcements (`txlevel_speech()`, `announce.c`)

A spoken announcement (`pico2wave`, or `tts_cmd`) is brought to -16 dBFS RMS of what is heard of it (its 20 ms blocks above -50 dBFS), TailChaser's level for its announcements, and its peaks are held under 0.9 of full scale by a limiter that sees them coming: per block of 4 ms the gain is the lowest of that block and its two neighbours on either side, with a straight line between the middles of the blocks, so that it does not click. That took the place of pulling the whole file's peak down to -4 dBFS. The cache key has the level in it, so a clip rendered before is rendered again. Morse is not concerned. `make -C tests/radio tx-parity` puts 120 made-up clips and four voices at five levels through both: the same samples.

What is measured here is the PCM that goes to the converter. How much that deviates the transmitter depends on the codec's output level and the radio, and how loud it sounds to a listener on the air was not measured: both are for the bench.

Tests: `make -C tests/radio test` (`test_loud.c`: three link kinds at five levels from -32 to -8 dBFS, four voices, noise and tones, the stage as the program starts it, how far and how fast the gain goes, a loud word after a quiet passage, pauses, `auto_duck` on and off, frames that were dropped or had no room on their way, a link with priority that cuts in, short overs, another link after a loud over, a new talker with and without the reset, a new stream of BrandMeister, the next talker after SvxLink's stop, another talker named, a name that comes late, the parrot's echo sample for sample as it came in and the links levelled after it, the untouched paths, the switch, the meter's copy, the ceiling off and at -6 dBFS, the way in unchanged by the stage); `make -C tests/radio tx-parity TAILCHASER=<checkout>` compares the leveller, the whole way to the sound card, the ceiling and the announcements with TailChaser's, sample for sample.

### The audio meter, and listening (`meter.c`, `audio_tap_*` in `audio.c`, `control.c`)


The Control page shows how loud the sound is and where between 0 and 8 kHz, for what comes in or what goes out, from when it is open. What it is told, and the sound for who listens, is in docs/API.md, 7.1.

- **In the audio thread**: after `build_playback()` the period is copied to a ring (`frame_ring_t`, 32 periods): the converter's samples of the radio's channel before anything is done to them, and, while that radio transmits, the samples written for it. Two copies and one store, and only when the main thread has switched it on. No memory, no lock, no arithmetic, no waiting: is the ring full, then the period is left out, and its number tells the main thread.
- **On the main thread**: `tap_tick()` takes them with every turn of the loop while somebody looks or listens (the loop wakes up for it: `control_wait_ms()`), measures (`meter.c`: peak, RMS, clipped samples, 64 bands from a 512 point FFT) and makes the messages, one every 50 ms. Nobody looks for five seconds: the taps are off.
- **What comes in is measured from 200 Hz up**, as the normaliser does it: `meter.c` has a high-pass of its own for its copy. Without it a converter that stands 2 % beside zero was "-35 dBFS" on a silent channel, with a first band that never moved. What goes out is measured whole.
- **Both sides are as the sound card has them.** While software CTCSS is in use the module passes the audio flat, so what comes in is not de-emphasised yet, and what goes out is pre-emphasised already and has its tone: the bands lean to the high side, and Listen sounds thin.
- **"Clipping" is counted for each side in its own way** (`meter_clip_at()`). What comes in: from 32700 up, as on the Radio page (`audio_level_t`) and in the calibration. What goes out: only at 32767 and -32768. It is calculated in 16 bits, and a sample that has no room ends exactly there (after the duck, the speech level and the mixed announcement; what a decoder or a clip brings with it at those two values is told too). Counted from 32700 up (-0.018 dBFS), a loud voice that nothing had cut gave the warning. It is a count at the tap, before the codec's output level: what the codec, the radio module or the deviation do with it is not seen here. Only the count is different: the tap, the sound, its levels and the two seconds the page shows it for are the same.
- **The side is nobody's to pick.** One radio, one channel: it receives or it transmits. The page shows, and who listens hears (`src: "auto"`), what goes to the transmitter while the audio thread writes for it (`audio_tap_t.tx`), and else what comes in. Events of a network, the engine's state and the frequency do not decide it. Readings that stop, or a connection that ends, lead back to what comes in. There is no duplex radio in this program (docs/DUALRADIO-FULLDUPLEX.md is a design); one would need a choice there, and only there.
- **Nothing old**: switching on begins with an empty ring, a gap or the end of a transmission begins a new window, and a side without samples has no level (`idle`, `none`). Was the main loop held up for more than 0.3 s, then what waits in the ring is from before that, and is left out.
- **Slow clients** cost nobody else anything: a reading that would have to wait is not sent, sound goes only as far ahead as the page has said that it got (20 blocks).
- **Tickets**: the control port has no sign-in of its own for a browser of the setup pages. Every start of listening goes the way of the Radio tab first (session, token, origin; controller; `radio.sock`, root only): `listen <32 hex>` puts a number in that this port takes once, within ten seconds.

### A remote operator (`remote.c`, `control.c`)

The page at `/app/` (`web/app/`), or another program, in the place of a handheld: it hears the radio and the network, and what is said there while it has the key goes to the selected link only. It sets no channel. The messages are in docs/API.md, 7.2, and the model behind them in docs/REMOTEPTT.md.

- **For the engine it is a local over.** `remote.c` opens and closes a squelch of its own with `engine_on_cos()`, and what the operator says goes in where the receiver's does (`engine_on_radio_rx()`). So it goes to the links, waits and ends as a local over does, without a second way through the engine. The engine asks for one thing (`remote_over()`, marked `REMOTE-PTT`): the generation of this over's audio, and that it goes out at once, since there is no carrier that a CTCSS tone or a DTMF digit could be in.
- **It is not transmitted.** `remote.c` does not key the transmitter, set its tone or give it sound, and does not let it go either: a carrier that is up is the engine's, for what a link says or the hotspot itself. So the receiver is not muted meanwhile, as it is while the hotspot transmits, and `main.c` gives the engine nothing of it, neither frames nor digits, while an operator has the key.
- **The radio comes first.** The key is taken only when `engine_uses()`, the squelch and the engine's state say that nobody has the channel. When the squelch opens meanwhile, the operator's over ends and the radio's begins, with what it said from its first block on.
- **No key for ever**: two seconds without a frame, or five minutes. After a key-up the over ends with the next turn of the main loop: what was said is with the link by then.
- **What an operator hears** is the receiver's own packets, and what is written for the transmitter (the audio meter's `audio_tap_t`), coded once for all of them: never what an operator says, since that is not transmitted. Who has the key gets none of it, nor the periods that were still on their way when the key went up; and the coder begins anew before they hear again, because its first packet would carry the end of the last one. The tone, the data under the voice and the pre-emphasis are taken out of that copy first.
- **What comes in is checked**: mono, 20 ms, at most 512 bytes, of this session, while it has the key, and no faster than anybody speaks (a second more than the time that went by). A packet goes on to the links as it is.
- **Who**: `control.c` opens a session for a connection with the daemon's login or with a ticket. The setup service leaves one on `radio.sock` (`remote <32 hex>`) for who is signed in there; one for listening opens no session. A second session, or one more operator, changes nothing for who has the key.
- **What waits for it**: the Radio page, as for anything that transmits. It is told by `control_remote_keyed()`, since the engine itself only sees a local over.

Tests: `tests/radio/test_remote.c` (the control port, the engine, the radio and the transmitter as they are, each voice a tone of its own pitch), `image/tests/test_apppage.py`, `tests/web/ptt_test.js`, `sound_test.js` and `app_test.js`; and `tests/remote/run`, the whole program and the setup pages in a container, with the board and the reflector of `tests/apply`: an over from a phone and the answer, through the HTTPS frontend too, the radio that takes the key, a phone that is gone.

### What the S-meter is read for (`smeter_*` in `[radio.*]`, `web/app.js` `smLevel()`)


The SA818 gives an RSSI of 0 to 255 that is not calibrated. What the 15 segments (S1 to S9, +10 to +60) make of it is said by `smeter_notenna2`, for the dashboard only: no squelch, relay or transmitter hears of it.

| | `smeter_notenna2` | S1 | top |
|---|---|---|---|
| Dummy load (NoTenna2; default) | `true` | `smeter_rssi_lo`, 79 (100 mW) | `smeter_rssi_hi`, 100 (5 W) = S9+40 |
| External antenna | `false` | 79 | 100 = S9+60 |

The second line is TailChaser's simplex station as its source has it (commit `d18734d9`: `[status] rssi_lo` 79 and `rssi_hi` 100 in `src/config.c`, which no simplex setting changes and `config/simplex.conf.example` leaves commented out; the rounding of `sl()` in `src/status.c`, 1 to 15). Those are its defaults, which that file itself calls uncalibrated; what is set on any one station is not known here. Until this, `false` meant the raw 0 to 255 over the 15 segments: a unit that had it shows the new scale, with nothing written to its file. `smeter_rssi_lo` and `_hi` belong to the dummy load, and are kept and not used with an external antenna.

It is set on the Radio tab (`smeter dummy|external` on `radio.sock`, then the one key in the file), or with the control port's own login (System tab of the page that smartspotd gives out itself, `set_config`).

### Opus (per radio, `opus_codec.c`)
**16 kHz mono, 20 ms / 320 samples, bitrate 20000 bps, `OPUS_SIGNAL_VOICE`**, VBR constrained, inband FEC on, packet-loss-perc 5, DTX off, complexity 5. PLC via `opus_decode(NULL,0,…)` on `tx_ring` underrun.

> Application mode (`OPUS_APPLICATION_AUDIO` vs `OPUS_APPLICATION_VOIP`): SVXConnect-OSX's encoder uses `OPUS_APPLICATION_AUDIO`; AetherLink's `opus_codec.c` uses `OPUS_APPLICATION_VOIP`. For 16 kHz narrowband speech VOIP is arguably better. **The reflector's negotiated `codec[]` list in `MsgServerInfo` has not been inspected** — the encoder application/bitrate must match what `be.svx.link` advertises. Verify the live codec string in Phase 1 and set accordingly (`[UNVERIFIED]`; §15 Q3).

### Audio shaping — chip-based by default (req #4)

> **While software CTCSS is in use** the chip does none of it: it is told `SETFILTER=1,1,1`, and the voice gets its emphasis and its filters in software. [See below](#the-voice-while-software-ctcss-is-in-use-emphasisc). What follows here is for when it is not.

> **DEFAULT (current):** the **SA818 chip does the audio shaping** — `AT+SETFILTER` leaves all three filters ENABLED (emphasis + HPF + LPF = `SETFILTER=0,0,0`) and `emphasis_domain = chip`. Software passes audio through raw (`tx_filter_chain = off`). This applies to **all boards/chips** (it's also the only sensible option on the SA818Pro). The svxlink-style software LADSPA chain below is an **optional Phase-4 path** (`tx_filter_chain = on`) for operators who want to reproduce the legacy box's character on chips with weaker on-board shaping — it is NOT the default.

> Scope honesty (the optional software path): these are svxlink **LADSPA `tap_dynamics_m` plugins**; we **reimplement** their behavior in C in `audio.c`. The `tap_dynamics_m` transfer functions (`Function=4`/`13`) are not documented in the reference set, so byte-accurate reproduction is **not guaranteed** — Phase 4 ports them incrementally and tunes by ear/measurement against a reference box. The coefficients below are verified from `svxlink.conf` and are the *targets*. All filter pole coefficients are **sample-rate dependent and must be recomputed for 16 kHz** (the legacy values assume 48 kHz).

**RX path (radio → network):**
1. SA818 hardware carrier squelch + hardware CTCSS gate (COS) — narrowband.
2. WM8960 ADC flat (ALC/deemph/HPF OFF), Capture gain, 16 kHz mono.
3. **De-emphasis** — in the chip; in software (`emphasis.c`) only while software CTCSS is in use. Never both.
4. DTMF Goertzel tap (decode only; does not alter the audio).
5. Opus encode → reflector UDP (gated by COS).

**TX path (network → radio):** decode Opus → ported svxlink LADSPA chain (`svx-rf-squelch-audio §3C`, order matters), in `audio.c`:
1. **HPF 300 Hz** (`hpf:300`)
2. **LPF 3000 Hz** (`lpf:3000`) → 300–3000 Hz passband
3. **De-esser** — `tap_dynamics_m`: Attack=1, Release=60, OffsetGain=0, MakeupGain=0, Function=4
4. **Presence boost** — Attack=3, Release=90, OffsetGain=2, MakeupGain=0, Function=13
5. **Compressor** — Attack=2, Release=120, OffsetGain=5, MakeupGain=5, Function=13
6. **Pre-emphasis** — in the chip; in software (`emphasis.c`) only while software CTCSS is in use. Never both.
→ WM8960 DAC flat (Headphone gain, bandwidth-dependent TX drive) → SA818 (TX CTCSS encode; chip filters ENABLED — `SETFILTER=0,0,0` — by default).

**Emphasis domain** (`emphasis_domain`, `chip` by default) is read and checked, and nothing depends on it. Whose the emphasis is follows from the tones alone: the program's while software CTCSS is in use, else the module's, as `filter_emphasis` has it.

**MVP audio character** comes from the **chip's own filters** (`SETFILTER=0,0,0`); software passes audio raw. The svxlink LADSPA reproduction (de-esser, presence, multi-stage compressor) is a **Phase-4 opt-in** (`tx_filter_chain=on`), not part of the default path.

#### The voice while software CTCSS is in use (`emphasis.c`)

A tone of this program's is in use when the radio has one, a talkgroup in the map that is on, or the announcements (`config_ctcss_in_use()`). The module's emphasis and high-pass work on the band those tones are in. So the module is told to bypass all of its filters (`config_module_filter()`), when the program starts and whenever that changes, and the program does for the voice what they did. The settings in the file stay what they are.

| | software CTCSS in use | not in use, or `[ctcss] software = off` |
|---|---|---|
| `AT+SETFILTER` | `1,1,1` | `filter_emphasis`, `filter_highpass`, `filter_lowpass` of the radio (0,0,0 unless set) |
| received | the tone is looked for in the captured samples; then 300 Hz high-pass → de-emphasis → meters, digits, voice gate, links | as captured |
| transmitted | 300 Hz high-pass → low-pass → pre-emphasis → ceiling → low-pass → ceiling; then the tone is added | the ceiling, when there is one |

- **The curve** is the one of two-way FM: 6 dB an octave from a time constant of 750 µs, a corner at 212 Hz, and 0 dB at 1 kHz. At 16 kHz that is +8.8 dB at 300 Hz and -8.9 dB at 3 kHz on what is received. It is one RC section, and the pre-emphasis is its exact inverse. From 300 to 1000 Hz it falls 5.1 dB an octave and not 6, because the corner is near.
- **Where the 750 µs come from.** Not from NiceRF: the SA818 data sheet ([V3.0](https://arala.r-e-f.org/wp-content/uploads/2022/03/SA818-1W-Embedded-walkie-talkie-moduleV3-74f56469-2bb9-4803-8149-f232e40d80f6.pdf)) does not mention emphasis, and the [programming manual](https://www.qsl.net/ta2ei/devreler/sa818/SA818%20programming%20manual.pdf) and the [SA818S specification 1.7](https://atta.szlcsc.com/upload/public/pdf/source/20250909/77A4136874318C9FB929E64DC658FE59.pdf) say only which value switches it off. Neither do the guides of RF chips of that kind ([AT1846S](https://www.opengd77.com/downloads/datasheets/AT1846S/AT1846S-ProgrammingGuide-1.4.pdf), [RDA1846](http://www.radiomanual.info/schemi/Vari/Baofeng_UV-3R_RDA-1846_programming_guide.pdf)). It is what land mobile radio is said to use by [CTI Products](https://ctiproducts.com/knowledge/pre-emphasis-and-de-emphasis/) and [Trunk Recorder](https://github.com/TrunkRecorder/trunk-recorder/issues/478). No text of a standard was read for it.
- **The low-pass** is the transmitter's only, 3 dB down at 3 kHz, in two halves. The ceiling bends loud peaks, and a bent wave has new, higher ones in it; the module's low-pass came after that and kept them off the neighbour's channel. Worked out for four voices at -16 dBFS under `limit_db = -6` (ideal FM, the ceiling at 2.5 kHz, 12.5 kHz spacing), the neighbour gets -66 dBc or less, and it would be -54 with a low-pass before the ceiling only and -45 with none. A steady tone that is far too loud still gives it -50. That is arithmetic, not a measurement on the air.
- **What is received has no low-pass here**, so hiss above 3 kHz that the module took out before reaches the links, 9 dB down and more from the de-emphasis.
- **The output test** sends its tones without any of this. The module does not emphasise them either then, so its two tones should be equally strong on the air.
- **Not seen on hardware:** what deviation the voice and the tone have with the module flat, and how loud a received tone is then. A module that refuses `AT+SETFILTER` (`sa818: set filter failed` in the log) keeps its own emphasis, and the voice gets it twice. The module is told once: one that forgets it, as those of hotspot v1 and early v2 do after every transmission (README of [Analog-HotSPOT-SVXLink](https://github.com/Guru-RF/Analog-HotSPOT-SVXLink)), is not told again.

Tests: `make -C tests/radio test` (`test_emphasis.c`: the curve against its definition and there and back, what the module is told in each mode, a tone at the detector and the same without the filters, the end of an over and what is kept from before it, the level of the tone that is sent, the ceiling, what a loud voice leaves above 4 kHz, and with no tone in use every sample as it came; `test_ctcss.c`), and `tests/apply/run Radio` for what the module is told when the program starts.

---

## 7. SvxReflector Protocol Client

Implements **SvxLink reflector protocol v3.0** (TLS + certificate variant) per `osx-reflector-protocol` (verified against `SVXConnect-OSX/SVXConnect/Protocol/`). All integers **big-endian**; strings `[u16 len][UTF-8]`. Default port **5300** (TCP control + UDP audio, same number).

### SRV resolution (`srv.c`)
`res_query("_svxreflector._tcp.<domain>", C_IN, T_SRV)` → sort priority asc / weight desc → first; 2 s timeout; fall back to bare `host:5300`. Static fallback list `"h1:port,h2:port"`. *(Service-name string and default port reconstructed from analysis; confirm against `SRVResolver.swift` before coding, §15 Q8.)*

### TCP control framing (`refmsg.c`)
`[ frame_length : u32 BE ][ payload ]`; payload `[ type : u16 BE ][ fields ]`. Reject `len <= 0 || len >= 1_000_000`.

**Message type IDs** (verify the full numeric table against `ReflectorMessages.swift` before coding `refmsg.c` — a subset is verified, the rest follows the official `ReflectorMsg.h`):
Heartbeat=1, ProtoVer=5, ProtoVerDowngrade=6, AuthChallenge=10, AuthResponse=11, AuthOk=12, Error=13, StartEncryptionRequest=14, StartEncryption=15, ClientCsrRequest=16, ClientCsr=17, ClientCert=18, CAInfo=19, CABundleRequest=20, CABundle=21, ServerInfo=100, NodeJoined=102, NodeLeft=103, TalkerStart=104, TalkerStop=105, SelectTG=106, TgMonitor=107, RequestQsy=109, NodeInfo=111, StartUDPEncryption=114.

**Key payloads:**
- `MsgServerInfo(100)`: `reserved:u16, clientID:u16, nodeCount:u16, node[]:string, codecCount:u16, codec[]:string` — **extract `clientID`** (used in UDP IV) and the codec list (drives Opus config, §6).
- `MsgNodeInfo(111)`: `iv_rand_len:u16 + iv_rand[6], key_len:u16 + key[16] (TX AES-128 key), json_len:u16 + json`. *(Field order iv→key→json inferred from the build path, not opened in `ReflectorMessages.swift`; confirm before coding.)* JSON = nodeLocation/sysop/qth/pos; decimal points must be `.` (never locale comma); omit `pos` if no GPS fix.
- `MsgSelectTG(106)`: `tg:u32`. `MsgTgMonitor(107)`: `count:u16, tg[]:u32`. `MsgTalkerStart/Stop(104/105)`: `tg:u32, callsign:string`.
- `MsgRequestQsy(109)` carries a single `tg:u32`. For auto-QSY the reflector sends the chosen destination. The engine selects it with `MsgSelectTG` and announces it without waiting for audio.

### Auth handshake (TLS 1.2 mutual, `reflector.c` + `tls.c` + `pki.c`)

**First connect (cert enrollment):**
```
ProtoVer(5){3,0} → CAInfo(19) → CABundleRequest(20) → CABundle(21)[store ca-bundle.crt]
→ StartEncryptionRequest(14) → StartEncryption(15) → STARTTLS (TLS 1.2, verify server vs reflector CA)
→ ClientCsrRequest(16) → [gen RSA-2048 + CSR, CN=callsign, email SAN] → ClientCsr(17)
→ [sysop signs out-of-band; reconnect every 30 s to re-poll] → ClientCert(18)[store] → disconnect+reconnect
```

**Subsequent connect (cert present):**
```
…STARTTLS presenting client cert+chain → AuthChallenge(10)[20 bytes]
→ AuthResponse(11){callsign, 20 zero bytes}   (cert proves identity in TLS; digest unused)
→ AuthOk(12) → ServerInfo(100)[extract clientID] → connected
→ NodeInfo(111)[ships TX UDP key+IV+JSON] → StartUDPEncryption(114)[RX key] → UDP open
```

A **legacy `AUTH_KEY` HMAC-SHA1 helper** is implemented as a fallback (`refcrypto.c`): `Response = HMAC-SHA1(AUTH_KEY, challenge)` over the 20-byte challenge. Whether `be.svx.link` uses the cert flow or legacy AUTH_KEY is **the single most consequential open question** (§15 Q1) — it determines the entire Phase 1 handshake and onboarding UX.

PKI stored under state dir: `<CALLSIGN>.key/.csr/.crt` + `ca-bundle.crt` (+ `.p12`, password `"svxlink"`, if needed). OpenSSL `SSL_CTX_use_certificate/PrivateKey`; TLS 1.2 min/max forced.

### UDP audio (`refcrypto.c`)
AES-128-GCM (OpenSSL EVP). Wire datagram: `[ AAD ][ TAG : 8 bytes ][ CIPHERTEXT ]`.
- **IV (12 B)** = `iv_rand(6) || client_id:u16 BE || counter:u32 BE`. TX uses own `iv_rand` + assigned `client_id`. RX uses server `iv_rand` + **`client_id = 0x0000`**.
- **AAD** = `counter:u32 BE` (normal); **first packet only** = `counter:u32 BE || client_id:u16 BE`. First TX packet counter = 0; subsequent start at 1 and increment per packet.
- **TAG** = first 8 bytes of the 16-byte GCM tag.
- Empty `StartUDPEncryption` payload (≤4 B) ⇒ **reuse TX key/IV for RX** (verified: `useTxKeyForRx`).

> **Byte-order trap.** `CryptoManager.swift` contains a stray comment saying "client_id LE" while the code uses `.bigEndian`. **The C port MUST use big-endian** (match the code, not the comment). The `client_id=0` RX behavior and the first-packet AAD difference were partly reverse-engineered in the Swift ("Try: server uses 0"), so treat them as `[NEEDS LIVE VERIFICATION]`. **Capture live wire vectors from a known-good SVXConnect session early** and build a `refcrypto` unit test against them (Phase 0) before trusting the implementation — a single wrong byte silently fails GCM auth.

**Inner plaintext** `[ type:u16 BE ][ body ]`:
- `MsgUdpAudio(101)` = `type + audio_len:u16 BE + opus_bytes`.
- `MsgUdpHeartbeat(1)` = type only.
- `MsgUdpFlushSamples(102)` = type only (on PTT/COS release).

Socket bound `0.0.0.0:ephemeral`, **not** connected; inbound validated by the GCM tag.

**Replay protection & jitter (`jitter.c`):** the per-direction `counter` is part of the GCM IV/AAD, so it **cannot be reordered before decrypt** — the counter *is* the IV. The correct pipeline is: (1) read the 4-byte AAD counter, (2) reject counters at/below a sliding **replay window** high-water mark (drop replays/too-old), (3) decrypt+verify GCM, (4) only then hand the decrypted Opus frame to a small reorder/jitter buffer (~6–10 frames) for playout ordering and the 250 ms post-switch gate. Jitter ordering and crypto-counter validation are **distinct steps**, not the same buffer.

### Heartbeats & reconnection
- **TCP** `MsgHeartbeat(1)` every 5 s + immediately echo any server heartbeat.
- **UDP** `MsgUdpHeartbeat` (encrypted, empty) immediately on UDP setup, every 10 s, **and after every TG switch** (NAT pinhole / endpoint re-assert).
- **Reconnect:** exponential backoff (1→2→4…→max 30 s) on TCP drop/TLS failure; 30 s re-poll while cert-pending. State machine resets to `disconnected`; announce connect/disconnect over RF.

### TG select on the wire (`tg.c` + `reflector.c`)
- Selected = `MsgSelectTG(106){tg}` (`tg=0` = none/idle/park).
- **`MsgSelectTG` resets the server monitor list → always re-send `MsgTgMonitor(107)` immediately after**, IDs sorted ascending, **selected TG excluded**, muted TGs subtracted. Locked mode → empty set (count 0).
- On a real TG change: arm a **250 ms RX audio gate** and drop in-flight old-TG UDP audio.
- `MsgTalkerStart/Stop` drive `tk`/`ltk` telemetry, roger beep, optional remote-callsign announce, and TX state.

### Connection state machine
`disconnected → connecting → expectCAInfo → expectStartEncryption → sslHandshake → expectAuthChallenge → expectServerInfo → connected`, plus cert-enrollment substates (`clientCsrRequest`/`clientCert` trigger a reconnect). UDP encryption setup runs after `connected`, on `MsgStartUDPEncryption`.

---

## 8. DTMF Subsystem

### Decode — software DTMF (not chip)
The SA818 does **not** decode DTMF (only CTCSS squelch). svxlink did DTMF internally (`DTMF_DEC_TYPE=INTERNAL`); since we drop svxlink, **`dtmf.c` decodes DTMF in software via Goertzel on captured RX int16 PCM** (audio thread). **This does not violate req #3** — #3 forbids software *CTCSS* (sub-audible squelch tones, kept in the chip), not in-band *DTMF digits*. DTMF runs only on RX audio the chip's COS already gated open; decoded digits are consumed locally and never forwarded.

Decoder params (from svxlink `[Tx1]` defaults): tone length ~200 ms, spacing ~50 ms; standard 8-frequency DTMF grid (697/770/852/941 × 1209/1336/1477/1633 Hz); inter-digit timeout 1.5 s; allowed chars `0-9 A-D * #`; buffer cap 16 digits. CPU: 8 Goertzel bins over a 320-sample block per 20 ms is cheap and fits the budget, but must be validated on the Pi Zero 2W alongside the rest of the audio thread.

### Grammar (req #5, #8)

*The design of June 2026. What was built is the next subsection.*

```
*<digits>#   → SELECT talkgroup <digits>            (simpler than svxlink 91<TG>#)
*#           → park / return to TG0 (idle)
**#          → talkgroup/reflector status announce
*4*<TG>#     → temp-monitor <TG> (~1 h)  ('*' sep avoids colliding with select of 4xxx)
#<code>#     → feature command
```

### The grammar as built (`src/command.c`)

| DTMF | Action | Replaces (svxlink) |
|---|---|---|
| `*<slot><target>#` | Select talkgroup, node, room or D-STAR module `<target>` on the link of DTMF slot `<slot>` (0–9, `[slots]`) | `91<TG>#` |
| `**<slot><id>#` | Private call on that link (BrandMeister) | (new) |
| `*#` | Park → TG0 on the home link (idle/monitor-only) | `910#` |
| `**#` | Status announce | `9*#` |
| `*0#` | Soft lock of the current selection (toggle) | (new) |
| `#<code>#` | Feature, by the `code.<code> = <action>` lines of `[dtmf]` | `D…#` |

There are no feature codes built in: `#<code>#` codes are table-driven in config so new
features map without code changes. The template's codes (`#0#` manual ID, `#1#` mute,
`#2#` parrot, `#3#` version, `#4#` IP, `#5#` hard lock, `#00#` monitor list), the
default slots and the D-STAR module codes are in
[`API.md` §10](API.md#10-dtmf-on-the-air). The design's `*4*<TG>#` temp-monitor and its
fixed `#911#`, `#73#` and `#09#` were not built in that form; the input auto-tune
(`tune_input`) has no code unless the owner gives it one.

### Keeping DTMF local & off the network (req #6, half-duplex)
- On the first DTMF digit detected while `ST_RX`, the engine enters `ST_DTMF_CAPTURE` and sets atomic `dtmf_mute=true`.
- While muted, the main thread **withholds RX Opus frames from the reflector UDP sender** — frames are buffered into a short local ring so a leading partial word isn't lost if the sequence turns out *not* to be a command.
- On a complete `#`-terminated grammar match: dispatch the command, then **drop the buffered audio** (strict default `flush_on_noncmd=false`) and clear mute.
- On inter-digit timeout with no valid command: config choice — **drop** (strict, default) or **flush** the buffered audio onto the network (lenient).

> **Behavioral honesty.** svxlink's `DTMF_MUTING=1` mutes only the *brief tone burst*, not buffered speech. Our default strict-drop discards the whole captured segment from the first tone-like trigger to the timeout, so an accidental `*`-then-talk can silently drop the leading audio of an over. Operators who value never-lose-audio should set `flush_on_noncmd=true`; operators who value never-leak-tones keep the strict default. This is a deliberate trade-off, **not** identical to `DTMF_MUTING=1` (§15 Q6).

DTMF tones therefore **never reach the network**. Half-duplex makes this safe: while the local user keys DTMF, no network voice is being relayed onto RF.

---

## 9. Remote Control (req #7)

> **Design, June 2026; not built in this form** (see the reading guide at the top). Built instead: the JSON control port of [`API.md`](API.md), off by default and bound to loopback, whose `service` command needs a PTT confirmation on the radio and a sudoers grant; on the card image, the setup service and its System page (the note on it below).

Preserve the **universal-sink contract**: today everything funnels to `hotspot_dtmf → 127.0.0.1:10000` (verified: `hotspot_dtmf` is literally `echo $1 | nc -N 127.0.0.1 10000`). The daemon exposes an equivalent **local UNIX-domain control socket** `/run/smartspotd/ctl.sock` **and**, by default, the literal `127.0.0.1:10000` TCP sink for drop-in compatibility with the existing PHP portal and `hotspot_dtmf` (configurable; §15 Q5). Two channels:

**1. DTMF channel** — ASCII `0-9 A-D a-d * #`, ≤64 B → fed into the **same `command.c` parser** as OTA DTMF (minus audio buffering — arrives out-of-band). Every OTA command is thus remotely injectable.

**2. Command whitelist** — device-level actions, names preserved for app compatibility:

| Command | Effect | Via privileged helper |
|---|---|---|
| `reboot` | `systemctl reboot` (fire-and-forget, `ok` notified first) | yes |
| `poweroff` | `systemctl poweroff` (fire-and-forget) | yes |
| `svxlink-start` (alias `daemon-start`) | `systemctl start smartspotd` | yes |
| `svxlink-stop` (alias `daemon-stop`) | `systemctl stop smartspotd` | yes |
| `svxlink-restart` (alias `daemon-restart`) | `systemctl restart smartspotd` | yes |
| `4g-enable` | `systemctl start --no-block hotspot-4g` | yes |
| `4g-disable` | `systemctl stop hotspot-4g` + `ip link set wlan0 up` | yes |

Literal `svxlink-*` names are kept as aliases so existing apps work unchanged. Status responses `ok <name>` / `err rc=N …` exactly as today.

> **Privileged-action design (closes the prior gap).** The daemon runs `User=smartspot` with `NoNewPrivileges=yes` + `ProtectSystem=strict`, so it **cannot** itself call `systemctl reboot` / `nmcli` / `ip link`. These are delegated to `helper/smartspot-actl` — a tiny argument-whitelisted helper invoked either (a) as a **setuid-root** binary that validates the requested action against a fixed compiled-in whitelist and execs the corresponding command, or (b) via **polkit** rules granting the `smartspot` user the specific `org.freedesktop.systemd1.manage-units` / NetworkManager actions. Option (b) is preferred (no setuid binary). The helper never takes free-form arguments — only the seven whitelist tokens above.

> **The System page of the card image is something else.** It reboots, halts and shuts down the unit through its own setup service (root, three fixed commands, `image/setup/smartspot_setup/power.py`), not through this daemon, which gets no new command and no new right. The daemon has one part in it: asked through a file only root can write (`/run/smartspot-setup/standby`), its main loop says in `/run/smartspotd/standby` whether anybody would be cut off, and when nobody would, it keeps the channel closed until the unit is down, or for as long as was asked (two minutes at most). `src/standby.h` has the whole of it, `image/README.md` what it looks like from outside.

**Reflector-originated remote control:** req #7 literally says "over the network." Note the SvxReflector protocol carries no generic remote-command channel (no TG-command injection from peer nodes). "Remote control over the network" is therefore satisfied via the **control socket reachable over the operator's private network** (Tailscale/WireGuard/LAN), the BLE link, and the web portal — the same set of out-of-band paths the legacy box uses. There is no in-band reflector command channel and none is added (§15 Q4).

**Live telemetry** (`state.c`): published natively (no log-tailing) to `/run/smartspotd-state.json` on every change + ~3 s keepalive, with the **exact BLE feed keys**: `ip, cs, fq, ctx, tg, tk, ltk, tx, rx, sg, rf, mt, ct`. `tx/rx` from FSM, `tg/tk/ltk` from reflector talker events, `fq/ctx` from radio config, `sg` tri-state from `qmicli`, `mt` from config, `ct` static/empty (no CTCSS→TG path).

**Announcements over RF** (`announce.c`): TG-change, reflector connect/disconnect, IP-on-online (the `/tmp/svxlink-message` equivalent), optional remote-callsign on `talker_start` (config toggle). Pre-recorded WAV clips played into the TX path via `ST_ANNOUNCE`; CW fallback.

**Scope boundary (honest).** "Same remote-control feature set" covers: DTMF injection, the 7-command whitelist, live telemetry, and announcements. The legacy box additionally ships a **PHP web portal** (`buttons.php`, `hotspot-config-online`), an **OLED** (`svxoled.py`), a **4G monitor**, and **band-switching** (`hotspot_bandswitch`). The portal and OLED are **out of v1 daemon scope** but are trivially re-pointable at `ctl.sock` + the state JSON (the portal already shells to `hotspot_dtmf`; the OLED already tails state). Full 4G management beyond the two whitelist commands and full band-switching parity are deferred (§15 Q4, Q8).

---

## 10. BLE Onboarding (req #9)

> **DROPPED — no Bluetooth in this version.** BLE/BlueZ is not implemented or shipped:
> the `[ble]` config section, the runtime deps (`bluez`/`python3-dbus`/`python3-gi`/
> `rfkill`), and the `smartspot-ble` helper have all been removed. Control +
> telemetry are served over the [control] JSON API (§ API.md) instead. The design
> below is kept only as historical reference should Bluetooth return in a later revision.

Implemented as a **separate Python/BlueZ process** `ble/smartspot-ble` (fork of `hotspot-bluetooth`), coupled to the daemon via `ctl.sock` + state JSON. Keeps D-Bus complexity out of the realtime C process and preserves the contract existing companion apps (`svxlink-hotspot.app`) are built against.

### Preserved GATT (UUIDs unchanged — app compatibility, verified vs `hotspot-bluetooth`)
- **Service** `6b1d6a10-c50f-4d86-a7f3-7f2a3a1b2c3d` (primary, advertised; LocalName = hostname[:20]).
- `…11` **DTMF write** (`write`+`write-without-response`): validate `0-9 A-D a-d * #`, ≤64 B → `ctl.sock` DTMF channel.
- `…12` **Status notify**: `ok …` / `err rc=N …` / `err unknown …`.
- `…13` **Command write**: the 7-command whitelist → `ctl.sock` command channel; fire-and-forget reboot/poweroff (notify `ok` before exec).
- `…14` **Feed notify**: exact JSON keys (`ip/cs/fq/ctx/tg/tk/ltk/tx/rx/sg/rf/mt/ct`), replay-last-on-subscribe, ~3 s keepalive, MTU-247 friendly (Android must `requestMtu(247)`).

BlueZ specifics: LE-only adapter (`ControllerMode=le`), `Pairable`, Just-Works NoInputNoOutput agent (for Android), `rfkill unblock`, advertise service UUID, write/notify-only (no reads), open link (no encrypt flags on the legacy chars — no secrets cross them).

### New onboarding characteristics (net-new — bonded)

> **Honest framing of req #9.** The current hotspot does **not** onboard over BLE — Wi-Fi/credential provisioning was out-of-band (AccessPopup captive AP + `nmtui` + the `gum` `hotspot-config-online` TUI). The legacy BLE service is **runtime control + telemetry only**. "BLE onboarding like the current hotspot" is therefore interpreted as: **(a) preserve the existing BLE control/feed contract exactly** (above), and **(b) optionally add genuine BLE provisioning** as a new feature (below). There is no reference to copy for (b); it is designed fresh and gated by config (`onboarding = true`). The out-of-band AP + web-shell flow remains as the recovery fallback.

Added under the same service with **`encrypt-authenticated-write` + bonding**:

| UUID suffix | Prop | Payload |
|---|---|---|
| `…20` Provision write | enc-auth write | line-oriented `key=value`: `wifi_ssid`, `wifi_psk`, `callsign`, `reflector_domain`, `node_callsign`, `cert_email`, `hostname`, `band`, `freq`, `ctcss_rx`, `ctcss_tx`, `monitor_tgs`, `location` |
| `…21` Provision-apply write | enc-auth write | `apply` → write config + `nmcli` Wi-Fi + trigger PKI enrollment + restart daemon |
| `…22` Provision-status notify | notify | progress: `wifi-associated`, `dhcp <ip>`, `reflector-connecting`, `cert-pending`, `connected`, `err <msg>` |

> **Security caveat (must be accepted by the owner, §15 Q7).** BlueZ **Just-Works** bonding provides **no MITM protection**. Transmitting a Wi-Fi PSK over a Just-Works-bonded link is vulnerable to an active attacker in radio range during the bonding window. Options: (i) accept the risk for a short provisioning window in a trusted environment (typical home setup), (ii) require an out-of-band passkey/OOB pairing for the provisioning characteristics, or (iii) keep PSK provisioning out of BLE and only provision non-secret config over BLE while Wi-Fi stays on the AP/web-shell flow. Default: provisioning disabled (`onboarding = false`); when enabled, document the risk and prefer a passkey if the companion app supports it.

**Flow:** scan by service UUID → connect (keep link) → (Android) negotiate MTU 247 → bond → subscribe Status + Feed (+ Provision-status) → write provisioning keys → `apply` → daemon writes config, applies Wi-Fi via NetworkManager, enrolls cert, restarts → progress streamed on `…22`.

---

## 11. Configuration File (`/etc/smartspotd/smartspotd.conf`)

INI parser ported from AetherLink `config.c` (`#`/`;` comments, `[section]`, `key = value`; fatal on bad section/enum/bool/CTCSS, warn on unknown key, MHz→Hz via `mhz_to_hz`).

```ini
[reflector]
domain        = be.svx.link              # SRV _svxreflector._tcp.<domain>
host          =                          # static fallback "host:port,host:port"
port          = 5300                      # TCP control + UDP audio
auth_mode     = cert                      # cert | authkey   (see §15 Q1)
auth_key      =                           # used only when auth_mode = authkey
default_tg    = 0                         # selected TG at boot (0 = park)
monitor_tgs   = 8++, 23+, 50, 51          # MsgTgMonitor; '+' = priority  → state.mt
proto_major   = 3
proto_minor   = 0
state_dir     = /var/lib/smartspotd/pki
tcp_heartbeat_ms = 5000
udp_heartbeat_ms = 10000
reconnect_max_ms = 30000

[node]
callsign      = N0CALL                    # cert CN + MsgAuthResponse  → state.cs
sysop         = N0CALL
location      = Oostende                  # nodeLocation in MsgNodeInfo
latitude      =                           # optional → qth.pos.lat (omit pos if unset)
longitude     =
locator       =                           # maidenhead grid
cert_email    = me@example.com            # CSR email SAN
announce_remote_call = false              # speak remote talker callsign on TalkerStart

[audio]
alsa_device   = plughw:0
sample_rate   = 16000                     # reflector codec; 48000 = run codec at 48k + resample
period_frames = 320                       # 20 ms @ 16 kHz
buffer_periods= 4
opus_bitrate  = 20000                     # match reflector codec[] (§15 Q3)
opus_application = audio                   # audio | voip  (match reflector; §15 Q3)
opus_complexity = 5
headphone_pct = 65                        # WM8960 DAC→radio
capture_pct   = 19                        # WM8960 radio→ADC (65 on 4th-gen)
emphasis_domain = software                # software | chip (chip on Pro/4th-gen)
tx_filter_chain = on                      # hpf300/lpf3000/deesser/presence/compressor

[gpio]
chip          = /dev/gpiochip0            # gpiochip4 on Pi 5
detect_uhf    = 5                         # these say the band: "Frequency / band"
detect_vhf    = 22                        #   4th generation
detect_vhf_old = 7                        #   1st to 3rd

[radio.main]
serial_port   = /dev/serial0
audio_channel = mono                      # left | right | mono (mono = Left)
ptt_line      = 16
ptt_active_low= true
cos_line      = 12                        # chip SQ pin; -1 = none
cos_active_low= false
tx_delay_ms   = 150                       # NOTE: legacy svxlink TX_DELAY=900 — tune on bring-up (§15 Q5)
tx_tail_ms    = 100
rx_gate       = cos                       # cos | continuous
freq_rx       = 434.9250
freq_tx       = 434.9250                  # simplex
bandwidth     = 0                         # 0 narrow / 1 wide
ctcss_tx      = 88.5                       # idx | Hz | none  → state.ctx
ctcss_rx      = 88.5                       # chip hw decode → COS; 0 on plain SA818
squelch       = 8                          # 0..8 hardware
volume        = 1                          # 1..8 chip AF
filter_emphasis = 1                        # SETFILTER: 0=enable, 1=disable
filter_highpass = 1
filter_lowpass  = 1

[dtmf]
enabled        = true
tone_length_ms = 200
inter_digit_ms = 1500
flush_on_noncmd= false                     # strict: drop buffered audio on non-command (§15 Q6)
code.0         = manual_id
code.1         = mute
code.2         = parrot
code.911       = speak_ip
code.73        = announce_version
code.00        = announce_monitor_list

[control]
socket_path   = /run/smartspotd/ctl.sock
tcp_compat    = 127.0.0.1:10000            # optional drop-in sink ("" to disable; §15 Q5)
state_file    = /run/smartspotd-state.json
helper_path   = /usr/local/sbin/smartspot-actl

[ble]
enabled        = true
onboarding     = false                     # net-new bonded provisioning chars (default off; §15 Q7)
onboard_require_passkey = true             # require OOB passkey for provisioning chars when onboarding=true

[log]
level          = info
```

**Validation (fatal):** empty `callsign`; empty both `domain`+`host`; `auth_mode=authkey` with empty `auth_key`; bad port; `period_frames<=0`; `buffer_periods<2`; bandwidth ∉ {0,1}; squelch ∉ 0..8; volume ∉ 1..8; CTCSS ∉ 0..38; `opus_application` ∉ {audio,voip}.

---

## 12. Build / Deps / systemd / Deploy

**Makefile** (fork AetherLink): `cc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes`, `OPT ?= -O2`, `-MMD -MP`. pkg-config packages: **`alsa opus libgpiod openssl`** + `-lpthread -lm -lresolv`. Targets: `all` (runs `pkgcheck`), `debug` (`-Og -g -fsanitize=address,undefined`), `pkgcheck` (fails loudly, prints libgpiod version to catch v1/v2), `test-app` (`tools/ah-test.c` + sa818/gpio/mixer/log), `clean`, `install`/`uninstall`.

**Build deps (RPi OS aarch64):** `build-essential pkg-config libasound2-dev libopus-dev libgpiod-dev libssl-dev`. **libgpiod v2.x required.** **Runtime (non-linked):** WM8960 DKMS HAT driver; onboarding: NetworkManager (`nmcli`); 4G telemetry: `libqmi-utils` (`qmicli`).

**Install layout** (`PREFIX=/usr/local`, honors `DESTDIR`): binary → `sbin/smartspotd` (755); helper → `sbin/smartspot-actl` (root, polkit-invoked or 4750 setuid); unit → `/etc/systemd/system/smartspotd.service` (644); example config → `/etc/smartspotd/smartspotd.conf.example`; polkit rules → `/usr/share/polkit-1/rules.d/`.

**Update of a running unit** ([`UPDATE.md`](UPDATE.md)): `make update-blob VERSION=x.y.z` packs what `make install` puts there (program, vocoder plugin, `share/smartspotd/web/`, unit file) into `smartspot-<version>-update-<arch>.tar.xz`, with the list of its sha256 sums beside it. The card's setup service checks it and puts it in the same places, one rename for each file, behind a journal: `/usr/local/lib/smartspotd-update/journal.json` on the disk means that the previous files count, and they are put back before `smartspotd` is started. Nothing under `/etc/smartspotd` or `/var/lib/smartspotd` is part of it.

**systemd `smartspotd.service`:**
```ini
[Unit]
After=network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/smartspotd -c /etc/smartspotd/smartspotd.conf
Restart=on-failure
RestartSec=2
User=smartspot
SupplementaryGroups=audio gpio dialout
LimitRTPRIO=20
LimitMEMLOCK=infinity
AmbientCapabilities=CAP_SYS_NICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/etc/smartspotd /var/lib/smartspotd /run/smartspotd
StateDirectory=smartspotd
RuntimeDirectory=smartspotd
DeviceAllow=/dev/snd rw
DeviceAllow=char-gpiochip rw
DeviceAllow=/dev/ttyAMA0 rw
DeviceAllow=/dev/ttyS0 rw
DeviceAllow=/dev/serial0 rw

[Install]
WantedBy=multi-user.target
```

**CLI:** `smartspotd [-c config] [-v] [-h]`. **Use `-c` consistently** in both `main.c` getopt (`"c:vh"`) and the unit `ExecStart` — do **not** repeat AetherLink's `--config` long-option mismatch (`[UNVERIFIED]` in AetherLink, but trivially avoided here). BLE service runs separately as root (BlueZ). Privileged actions go through `smartspot-actl` (polkit preferred), not through the locked-down main unit. UART setup as in §3.

---

## 13. Phased Implementation Roadmap

*Historical: the plan of June 2026 with the status notes of that time. Open work now: [`TODO.md`](../TODO.md); hardware checks: [`STATUS.md`](STATUS.md).*

**Riskiest items, de-risked first:** (1) SvxReflector v3 TLS+cert handshake and AES-128-GCM UDP framing (least reusable, subtlest — first-packet AAD, RX `client_id=0`, empty-StartUDPEncryption key reuse, BE byte order must match byte-for-byte); (2) chip hardware CTCSS→COS gating behaving as a clean squelch on the target chip; (3) DTMF Goertzel + announce mixer + dynamics chain all fitting the 20 ms `SCHED_FIFO` budget on a Pi Zero 2W; (4) WM8960 native-16 kHz vs 48 kHz-resample decision; (5) libgpiod v2 hard dependency.

- **Phase 0 — Skeleton & reuse. — ✅ IMPLEMENTED.** Fork `log/util/config/sa818/serial_worker/gpio/radio/mixer/audio/opus_codec`; retune audio to 16 kHz/320/20 kbps; new Makefile + example config + unit; `pkgcheck` green. **Milestone:** builds & boots, programs SA818, COS edges fire, PTT toggles, 16 kHz full-duplex ALSA loopback. **In parallel:** capture live wire vectors from a known-good SVXConnect session and build a `refcrypto` unit test against them; decide WM8960 16 kHz vs resample.
- **Phase 1 — Reflector vertical slice (HIGH RISK, front-loaded). — ✅ IMPLEMENTED (slice); on-device verification vs `be.svx.link` pending.** Modules `srv`/`refmsg`/`refcrypto`/`pki`/`tls`/`reflector`/`tg` written byte-for-byte from the SVXConnect-OSX Swift source; `smartspotd -T` runs the AES-128-GCM round-trip self-test; `main.c` bridges squelch-gated RX→reflector and reflector→radio (local-wins half-duplex). Adversarially reviewed against the Swift (1 confirmed parity fix applied: CSR v3 extensions). Still needs the live make-or-break test below + capture of real wire vectors for `refcrypto`. `srv` + `refmsg` + `tls`/`pki` + `refcrypto` + `reflector`. Resolve §15 Q1 (cert vs AUTH_KEY) and Q3 (codec) **first** against the live reflector. Full handshake → `connected`, enroll cert (or AUTH_KEY auth), open UDP, `MsgSelectTG` one fixed TG, RX audio → reflector and reflector → TX audio end-to-end against live `be.svx.link`; cross-check wire bytes vs SVXConnect-OSX. **Milestone (make-or-break):** authenticates, cert issued, hears & transmits to a TG.
- **Phase 2 — Engine FSM + squelch gating + half-duplex. — ✅ IMPLEMENTED.** `engine.c` is the IDLE/RX/TX policy hub above `radio.c` (COS→net-forward gate, `MsgUdpFlushSamples` on key-down, network→radio PTT keying with the existing tx_delay/tail, network-idle unkey, local-user-wins half-duplex). `jitter.c` provides the RX **replay filter** (drop counter ≤ last-accepted, two-phase so a forged counter can't poison the stream) and the reflector arms the **250 ms post-TG-switch gate**. Adversarially reviewed (1 confirmed fix applied: duplicate-`StartUDPEncryption` re-entry guard so `jitter_reset` stays single-threaded). **Deferred:** deep reorder buffering (held until the live server counter cadence is observed — SVXConnect plays in arrival order) and immediate-preempt TX flush on local key-up during network playback (currently waits out the ~100 ms tx-tail). **Milestone (pending on-device):** clean half-duplex turnaround, COS-gated RX, no replay glitches.
- **Phase 3 — DTMF + TG switching (= MVP). — ✅ IMPLEMENTED.** `dtmf.c` Goertzel decoder in the audio thread (emits digits, withholds tone blocks from the network with a trailing hangover so tones never leak — req #6); `command.c` grammar (`*<TG>#` select, `*#` park, `**#` status, `*4*<TG>#` temp-monitor, `#<code>#` feature); `engine.c` DTMF-capture (buffers/holds local audio during entry, dispatches TG select/park via the reflector which re-sends `MsgTgMonitor`). Adversarially reviewed; 2 confirmed fixes applied (the `*4*` separator to stop temp-monitor hijacking 4xxx selects; the tone-withhold hangover + re-arm to stop edge leaks/double-emit). **Done in Phase 4:** the `#<code>#` feature *actions* and the status/TG-change *announcements* (`announce.c`). **Still deferred:** temp-monitor (`*4*<TG>#`) announces but does not yet mutate the monitor set; local parrot (`#1#`). **Milestone (pending on-device):** `*91#` switches TG without leaking tones; CPU headroom confirmed on a Pi Zero 2W.
- **Phase 4 — Announcements + `#code#` actions + input auto-tune. — ✅ IMPLEMENTED (announce path on-air verified).** `announce.c` renders CW (Morse) clips on the main thread; `audio.c` injects them into the TX path gated by `tx_on` (so `tx_delay` doesn't clip the start) and preempting network audio; `engine.c` adds `ENG_ANNOUNCE` + a one-deep pending queue (a clip queued mid-over plays on key-down; a local key-up preempts). `#code#` actions are wired: `#0#` manual ID, `#911#` IP, `#73#` version, `#00#` monitor list, `**#` status, TG select/park announce the new TG, and a short `<call> UP` ID on first connect. The **`#09#` input auto-tune** measures the RX peak over one transmission and sets the WM8960 capture gain to hit ≈−6 dBFS (`mixer_set_capture`), persisted to `<state_dir>/capture_pct` and re-loaded at boot; re-running refines. The announce/realtime/FSM core was adversarially reviewed (12 agents): only two cosmetic issues confirmed (status buffer size, CW word-gap spacing) — fixed. **De-scoped (operator decision):** the LADSPA `tap_dynamics_m` TX dynamics chain — filtering is **chip-based only** (SA818 `SETFILTER`/emphasis), so `tx_filter_chain` stays off. **Milestone:** hotspot speaks status/IDs over RF; `#09#` sets a usable input level. **Pending on-air:** the full `#09#` measure→apply cycle (mechanics verified; needs a live transmission).
- **Phase 5 — Remote control + state + privileged helper.** `control.c` UNIX socket (+ `127.0.0.1:10000` compat), DTMF + command-whitelist channels, `smartspot-actl` + polkit rules, `state.c` live JSON. **Milestone:** portal/CLI control parity incl. reboot/restart/4G via the helper.
- **Phase 6 — BLE. DROPPED (no Bluetooth in this version).** Control + telemetry are
  served over the [control] JSON API instead; the BLE helper/deps/config are removed.
- **Phase 7 — Hardening.** Reconnect/backoff tuning, jitter/replay-window tuning, RSSI telemetry, OLED hook via `state.c`, web-portal re-point, watchdog, ASan/UBSan soak, board-variant matrix (SA818/Pro/868; Pi Zero 2W/4/5), 4G path, packaging/image integration. **Milestone:** 24 h stable, auto-recovers from reflector & RF drops.

**MVP = Phases 0–3** (note: MVP TX audio is bandpass+single-pole only; full legacy audio character lands in Phase 4).

---

## 14. Implementation Notes & Known Traps (consolidated)

- **Crypto byte order:** big-endian everywhere; ignore the stray "client_id LE" comment in `CryptoManager.swift`. First UDP packet AAD includes `client_id`; subsequent ones do not. RX IV uses `client_id=0`. Empty `StartUDPEncryption` ⇒ reuse TX key for RX. Test against captured vectors before trusting.
- **Replay vs jitter are separate:** validate the GCM counter against a sliding replay window *before* decrypt; reorder *after* decrypt.
- **Ring sizing:** `tx_ring` is a jitter buffer (~6–10 frames), not a store-and-forward queue. Remote audio during local-channel contention is dropped, not buffered.
- **DTMF strict-drop ≠ `DTMF_MUTING=1`:** document the trade-off; offer `flush_on_noncmd`.
- **Sample-rate-dependent coefficients:** recompute every emphasis/HPF/LPF/dynamics coefficient for the chosen ALSA rate (16 kHz default).
- **Privileged actions:** never call `systemctl`/`nmcli` from the locked-down daemon; always via `smartspot-actl`.
- **getopt/unit flag:** keep `-c` in both places.
- **Reference path:** the protocol source is `SVXConnect-OSX/SVXConnect/Protocol/` (note the doubled `SVXConnect/`).

---

## 15. Open Questions / Decisions Needed Before Phase 1

*Historical: the questions of June 2026, with the answers given then.*

1. ~~**Reflector auth model on `be.svx.link`**~~ — **RESOLVED (2026-06-22): TLS + sysop-signed client cert** (the v3 cert-enrollment flow). `auth_mode = cert` is primary; the legacy `AUTH_KEY` HMAC path may be left unimplemented in v1.
2. ~~**Board/chip matrix at launch**~~ — **RESOLVED (2026-06-22): support all chips with FIXED squelch + CTCSS in/out.** The chip is programmed once with a fixed RX/TX CTCSS tone + squelch; its SQ pin is the COS gate, whatever the chip does with those settings. No software CTCSS, no CTCSS→TG. TG switching only via DTMF/BLE. The owner accepts per-chip behavior as-is (a plain SA818 that doesn't decode CTCSS in silicon effectively gates on carrier squelch).
3. **Opus codec negotiation** — confirm the reflector's `codec[]` string (`MsgServerInfo`) and set `opus_application` (audio vs voip) and `opus_bitrate` to match. And confirm the WM8960 clocks cleanly at 16 kHz, else enable 48 kHz + internal resample.
4. **Web portal / OLED / 4G / band-switch parity** — in v1 daemon scope (portal/OLED re-pointed at `ctl.sock` + state JSON; full 4G/band management), or deferred? Also confirm there is genuinely no need for in-band reflector-originated remote control.
5. **Control-socket compatibility & TX_DELAY** — keep literal `127.0.0.1:10000` TCP for the existing portal/`hotspot_dtmf`, or move fully to the UNIX socket and fork the portal helpers? Separately, the legacy `TX_DELAY=900 ms` vs the shipped default `tx_delay_ms=150` — confirm the real carrier-settle time on the target RF chain (150 may drop leading syllables; 900 suggests the chain is slow).
6. **DTMF non-command audio policy** — strict drop (`flush_on_noncmd=false`, default) vs lenient flush. Confirm the default.
7. **BLE provisioning in v1** — wanted at all (it never existed before)? If yes, is **Just-Works bonding acceptable for transmitting the Wi-Fi PSK**, or must provisioning require an OOB passkey / be excluded from BLE?
8. **Boot TG semantics** — park at `default_tg=0` (legacy `DEFAULT_TG=0`) or auto-select the first monitored TG (svxlink Pro behavior)?

---

## 16. Requirements Traceability

*Historical: the traceability as of June 2026.*

| # | Hard requirement | Where satisfied | Status |
|---|---|---|---|
| 1 | Standalone codebase; no svxlink/svxreflector binaries or TCL | §1 goals/non-goals; §2 file list (native C reflector client `reflector/refmsg/refcrypto/tls/pki/srv`); §7 | **Met** (residual: WM8960 DKMS codec driver — hardware, not svxlink) |
| 2 | Configure RF chip directly over serial like AetherLink | §5 init sequence + AT strings; `sa818.c/serial_worker.c` reused verbatim | **Met** |
| 3 | Chip hardware squelch + CTCSS/CDCSS decode; NO software CTCSS | §5 (RX CTCSS → chip → COS GPIO12 → `audio_set_cos`); §1 non-goals | **Met on Pro/868**; non-Pro = carrier-squelch only (§15 Q2); CDCSS deferred (§1) |
| 4 | Reuse the Analog-HotSPOT-SVXLink audio filtering | §6 TX LADSPA chain + emphasis-domain selection + WM8960 flat mixer | **Met by reimplementation**; full chain in Phase 4 (MVP = bandpass+compressor); coeffs recomputed for 16 kHz |
| 5 | Simpler TG switching via `*<TG>#` DTMF | §8 grammar; §7 `MsgSelectTG`+`MsgTgMonitor`; `command.c`/`tg.c`/`reflector.c` | **Met** |
| 6 | DTMF local only, never transmitted; buffer while decoding | §4 `ST_DTMF_CAPTURE`; §8 `dtmf_mute` + local buffer + discard | **Met** |
| 7 | Remote control over the network; same feature set | §9 `ctl.sock` (+127.0.0.1:10000), DTMF + 7-command whitelist + `smartspot-actl` helper + telemetry + announcements | **Met for control/feed contract**; portal/OLED/full-4G/band-switch deferred (§15 Q4); no in-band reflector command channel |
| 8 | Other features via `#<code>#` DTMF | §8 command table + config-driven `code.*` map | **Met** |
| 9 | BLE onboarding/provisioning like current hotspot | **DROPPED — no Bluetooth in this version** (§10). Control/telemetry served over the [control] JSON API instead | Deferred to a possible later revision |
| 10 | Implement only needed features, not full svxlink | §1 non-goals; §13 phased MVP | **Met** |

---

**Reference files** (in separate Guru-RF projects, named by project) — drivers to fork: `AetherLink270-Base/src/{sa818,serial_worker,gpio,radio,audio,opus_codec,mixer,util,log,config}.{c,h}`, `Makefile`, `systemd/aetherlinkd.service`. Protocol truth: `SVXConnect-OSX/SVXConnect/Protocol/{ReflectorClient,ReflectorMessages,CryptoManager,SRVResolver}.swift`. Filter chain + control surface + BLE: `Analog-HotSPOT-SVXLink/{svxlink.conf,hotspot-uhf,hotspot_volume,hotspot-bluetooth,BLE.md,hotspot_dtmf,Logic.tcl,ReflectorLogic.tcl,hotspot-config-online,README.md}`.
