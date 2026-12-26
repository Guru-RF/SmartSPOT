# SmartSPOT — TODO / backlog

Open items only. The radio entries were checked against the source on 2026-12-20,
the remote-PTT entries on 2026-12-26. The control contract is
[`docs/API.md`](docs/API.md), the model of remote PTT
[`docs/REMOTEPTT.md`](docs/REMOTEPTT.md), and what 1.0.0 has and its open
hardware acceptance are in [`docs/STATUS.md`](docs/STATUS.md).

Each entry has a kind:

- **Open** — to be built; the text says what "done" means.
- **Deferred** — not to be started before the named decision.
- **Bench-only** — no code change is expected; it needs hardware, a partner
  station or a test window.

## Backend features

- [ ] **AllStar node → callsign** · Open. Display the connected AllStar node owner's
      callsign when a verified directory mapping is available. Label it as the node
      owner, keep the node number as fallback, and leave the transmitting station
      unknown unless independently identified.
      *Why:* the AllStar worker reports the peer node and no callsign
      (`AS_TALKER_START` in `src/allstar/allstar.c`). Behind a linked node the
      speaker can be anybody. BrandMeister's lookup works on a different
      identifier, the received DMR source ID.
- [ ] **AllStar multiple-node transceive** · Deferred until the policy is decided.
      Define which linked node may play, which node receives a reply, and what
      per-node mute means during simultaneous traffic. Then implement and test
      multiple identified sessions.
      *Why:* one worker holds one call and replaces it when the selected node
      changes. A monitor chip on the dashboard is not an active session. Adding a
      snapshot case alone gives neither several calls nor audio attribution or
      reply routing.
- [ ] **BrandMeister private inbound ring** · Open; acceptance needs a DMR partner.
      Implement ringing and answering for a private DMR call addressed to this
      unit. Preserve the caller, call type and stream identity through start, reply
      selection and end. Check a group call, busy/timeout behavior and two
      consecutive callers before partner acceptance.
      *Why:* private calls to this unit are already accepted and can play as
      ordinary overs. The talker start carries no private flag, nothing handles
      the worker's stop event, and that stop identifies a stream, not a caller.
      Adding a flag and calling the two engine hooks would leave the reply
      destination and the end of the call unresolved.
- [ ] **AllStar tail-trim** · Open; investigate first. Determine whether a supported
      AllStar peer supplies a timely end-of-over signal. Trim only the playing over
      when such a signal is established. Validate speech endings, squelch tails,
      pauses and rapid re-key.
      *Why:* the worker's talker stop comes on teardown or after more than 1 s
      without admitted audio, behind an 800 ms voice hang, and the main loop does
      not act on it. Treating that late timeout as the talker's unkey is
      unsubstantiated.
- [ ] **D-STAR on-air verification** · Bench-only. On an enabled DCS/XLX link with a
      working codec, record the configured D-STAR slot, reflector/module and codec
      profile. With a partner verify intelligible RX, TX header and voice
      acceptance, module relink and end-of-over. Use `*<assigned slot><module code>#`.
      *Note:* D-STAR has no default slot. Module codes are 1 = A, 2 = B, 3 = C …
      17 = Q ([`docs/API.md`](docs/API.md) §10). Offline worker and codec tests do
      not show that a remote radio accepted the speech.

## Remote PTT (`/app/`)

- [ ] **Remote operator on the air** · Bench-only. On a unit with private HTTPS, talk
      from a phone and from a computer. Listen on the link for the beginning and the
      end of each over, its level and its delay, and on a second receiver that the
      hotspot does not transmit it, while an answer from the link does go out. Key up
      on a radio while the phone talks, and take the phone off its network while it
      talks. Write down the browsers.
      *Why:* the page and its socket ([`docs/API.md`](docs/API.md) §7.2) were tested
      offline only, with a pretended radio and a tone for a microphone.
- [ ] **Policy of a remote key** · Open; for the owner to confirm or change. As built
      the local radio takes the key from a remote operator, a second operator never
      does, a key is let go after two seconds without sound or five minutes, and a
      remote key is refused while a power request waits for its confirmation.
      *Why:* the design left the order and the power confirmation open
      ([`docs/REMOTEPTT.md`](docs/REMOTEPTT.md) §7). A local PTT keyup confirms a
      daemon power request; letting a remote keyup do the same would change who can
      authorize power.
- [ ] **UDP for the remote sound** · Deferred until the delay of the WebSocket is heard
      on a real network. The design is in [`docs/REMOTEPTT.md`](docs/REMOTEPTT.md)
      §3 and §4.
- [ ] **Native phone app** · Deferred. The socket and the sign-in are documented for
      it, and a browser can install `/app/` meanwhile.
      *Why:* a page cannot hold a key while the phone is locked, and needs a browser
      that can code Opus.

## Management and updates

- [ ] **Token-authenticated API** · Open. Provide a management API with scoped,
      revocable access tokens.
- [ ] **Automatic Raspberry Pi OS updates** · Open. Apply security updates
      automatically and schedule any required reboot to avoid interrupting radio
      activity.
- [ ] **SmartSPOT OTA updates** · Open. Install verified SmartSPOT releases over
      the network without reflashing the SD card, preserving settings and
      supporting rollback.
