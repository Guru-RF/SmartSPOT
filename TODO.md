# SmartSPOT — TODO / backlog

Open items only. The radio and remote-PTT entries were checked against the source
on 2026-12-20. The control contract is [`docs/API.md`](docs/API.md), the remote-PTT
proposal [`docs/REMOTEPTT.md`](docs/REMOTEPTT.md), and what 1.0.0 has and its open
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

## Remote PTT (phone app)

- [ ] **Daemon remote PTT** · Open; needs a product decision on power
      confirmation. Design and implement authenticated remote PTT and
      bidirectional session audio, with local-RF arbitration, timeout and
      mix-minus. Decide explicitly whether remote sessions may confirm a power
      request.
      *Why:* there is no UDP session, PTT grant or virtual COS in the daemon.
      The browser `listen` stream is receive-only. A local PTT keyup confirms a
      daemon power request, so letting a remote keyup do the same changes who
      can authorize power.
- [ ] **Phone app** · Deferred. After the daemon contract and authorization policy
      are settled, build a mobile client and verify mic uplink, received audio,
      grant/deny, pre-emption and session loss against that daemon.
      *Why:* the tracked client is the browser dashboard. The browser-only
      Tailscale join and private HTTPS reach the existing pages; they are neither
      a mobile PTT client nor its listener.

## Management and updates

- [ ] **Token-authenticated API** · Open. Provide a management API with scoped,
      revocable access tokens.
- [ ] **Automatic Raspberry Pi OS updates** · Open. Apply security updates
      automatically and schedule any required reboot to avoid interrupting radio
      activity.
- [ ] **SmartSPOT OTA updates** · Open. Install verified SmartSPOT releases over
      the network without reflashing the SD card, preserving settings and
      supporting rollback.
