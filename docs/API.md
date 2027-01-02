# SmartSPOT — Control & Telemetry API

**Status: implemented**, in two places with different owners and sign-ins: the
daemon's own control port (`src/control.c`, `[control] enabled`, default **off**)
and, on the SD card image, the setup service on port 80 in front of it
(`image/setup/`). This page describes SmartSPOT 1.2.0 ([`STATUS.md`](STATUS.md)).
Read [Entry points](#entry-points) first.

The daemon side is configured by the **`[control]`** section (`enabled`, `bind`,
`web_root`, `username`, `password`, `token` — `src/config.h`; the legacy
`socket_path`/`tcp_compat`/`state_file` fields are still parsed for back-compat but
are unused). This file is **events + control + config**, the receive-only meter and
listening of §7.1, and the remote operator of §7.2, who hears the channel and talks
over the same WebSocket. That last one is in the 1.2.0 images and in none of
1.0.0 or 1.1.0; its design is [`REMOTEPTT.md`](REMOTEPTT.md).

---

## Entry points

| Reader | Where | Who may do what |
|---|---|---|
| **Standalone daemon** (source install) | the control port: `[control] enabled = on` (default off), `bind` default `127.0.0.1:9999`; raw newline-JSON or WebSocket on the same port (§1). With `web_root` set, that port also serves the dashboard at `/` and the remote page at `/app/` (§7.2) | The everyday commands of §7 work without signing in. `get_config`, `set_config`, `reconnect`, `reset_cert`, `service`, the alias commands, `listen` and `remote` need the daemon's own login (below), per connection |
| **SD card image** | `http://<unit>/` on the local network, port 80 (the setup service). `/` leads to `/dashboard/` when the dashboard can be shown, else to `/setup/`; `/setup/` is always there | A guest gets the Monitor only: `GET /dashboard/monitor` and the coarser `GET /dashboard/meter`, with no control connection and no listening. Who signs in with the unit's setup code gets `/dashboard/ws` (passed on to the daemon's control port), the Links, Buttons, Radio and Update tabs, and the System page at `/setup/`. A guest's Update tab says which version runs, and nothing else. The remote page at `/app/` (§7.2) asks for the same code: a guest gets its files and nothing else |
| **The same pages over a tailnet** (image, optional) | `https://<unit>.<tailnet>.ts.net/`: Tailscale Serve on 443, inside the tailnet only, to the setup service on `127.0.0.1:8443`. The owner switches it on, on the System page | The same setup-code sign-in; who the tailnet says is asking is not used. A few actions are local-network only (below) |

- **Two ports, two programs.** On the card image the daemon's control port is
  enabled on `127.0.0.1:9999` with an empty `web_root`; nothing on the network
  reaches it except through the setup service. Do not bind it to a network address
  there. On a standalone install, binding it to a LAN or tailnet address gives every
  client that can reach it the everyday commands (select, mute, lock and so on)
  without a sign-in.
- **The daemon's own login.** `{"type":"auth","user":"…","pass":"…"}` against
  `[control] username`/`password`, or `{"type":"auth","token":"…"}` against
  `[control] token`. The reply is `{"ok":true,"result":{"authed":true}}` or
  `auth failed`; it lasts for that connection. The compiled-in default login is
  publicly known: a standalone install must set its own before anybody else can
  reach the port. The card image writes an empty `password` and `token`, so nobody
  can elevate there unless the owner sets one in the file by hand. Its dashboard
  does not use `auth` and has no daemon System tab.
- **Guest, owner and the first-use exception (image).** Before signing in, the
  sign-in page and the setup network's page offer **Shut down…** and nothing else.
  On a card that nobody has set up yet it needs no setup code. That ends for good
  once the unit is claimed: the setup code is given or set, a callsign or SSH key is
  added, or anything is changed through the setup service. Through the HTTPS
  frontend it is never offered before signing in. Details:
  [`image/README.md`](../image/README.md#shut-down-before-signing-in).
- **Tailscale (image).** Joining a tailnet is done in the browser, on the System
  page, and can last across restarts. Joining alone does not publish the dashboard,
  switch on Tailscale SSH, share routes, use Funnel or carry audio. Private HTTPS
  (the third row) is a separate step of the owner's, never Funnel. Through it,
  these stay unavailable: arming the internal parrot, Shut down… before signing in,
  and the output test unless `[audio] output_test = on`. A remote operator (§7.2)
  who has signed in can talk on the selected link that way: a browser gives a page
  its microphone over HTTPS only. That does not key the transmitter.
- **Power: two different confirmations.** The daemon's `service` command (§7) is
  confirmed by a PTT keyup on the radio within 30 s and then runs
  `sudo -n systemctl …`, which needs a sudoers grant for the daemon's user; the
  card image gives none. The card's System page has its own Reboot, Halt and
  Shut down: confirmed on the page and run by the setup service, after it asked
  the daemon whether anybody would be cut off (`src/standby.h`).
- **Configuration changes.** A daemon `set_config` rewrites the daemon's file and
  applies live where it can (§9). On the card a Links save belongs to the setup
  controller: it writes the file and a save marker; the daemon takes over what it
  can at once and restarts itself for the rest when nobody is talking
  (`src/apply.h`, `image/systemd/smartspotd.service.d/15-links.conf`).

---

## 1. Transport

A **single TCP port** (`control.bind`, default `127.0.0.1:9999`) carries the JSON
protocol over **two wire framings on the same port** — the server sniffs the first
bytes of each connection and picks one:

1. **Raw newline-JSON** — one JSON object per `\n`-terminated line, bidirectional.
   Local helpers connect this way (a socket, `nc`).
2. **WebSocket** — if the connection opens with an HTTP `GET` request line the
   server completes an RFC 6455 handshake and then exchanges the same JSON as WS
   text frames. On a standalone install a browser dashboard connects directly:
   `new WebSocket("ws://<host>:9999/")` —
   **no separate bridge/sidecar process is required**.

Keep the default `127.0.0.1` bind. What a network bind exposes is under
[Entry points](#entry-points); on the card image the setup pages are the way in.

**On the SD card image** the port stays on `127.0.0.1:9999` and is not served to any
network. A browser reaches the dashboard at `http://<unit>/dashboard/`, where the setup
pages (port 80) give out `web/` themselves and pass the dashboard's WebSocket
(`/dashboard/ws`) on to this port for a browser signed in with the unit's setup code only —
see `image/README.md`, "One address for the dashboard and the setup pages". A browser that
is not signed in gets no connection to this port: it reads `/dashboard/monitor`, a small read
model the setup pages keep from one listening connection of their own (they send nothing on
it but the handshake, an empty pong and, while somebody looks at the audio meter, the fixed
`{"cmd":"meter"}`), and `/dashboard/meter`, a coarser reading of that meter; `web/app.js`
shows them without any control. The
`auth` message below is not used behind the setup pages, and neither are `get_config`,
`set_config`, `set_aliases` (which only answers that the aliases of the links are retired), `reconnect`, `reset_cert` and `service`: the Links tab there
reads and changes the links through the setup pages instead (`GET`/`POST /dashboard/links`,
for a browser signed in with the setup code; the unit's controller edits the configuration
file, and the daemon takes the change over by itself when nothing is going on — `src/apply.h`,
`image/README.md`), with the same shape of
`config` as `get_config` gives (`node`, `networks`, `slots`; secrets as `"***"` or `""`) so
that the page draws the same cards. The Update tab is the setup pages' as well
(`GET`/`POST /dashboard/update`, [`UPDATE.md`](UPDATE.md)): `GET` gives a browser that is not
signed in `{"ok":true,"running":"<version>"}` and nothing more, and who is signed in also what is
installed, what is under way and what there is to update; `POST` (`token`, `op`, `of`) begins one step
(`check`, `fetch`, `apply`, `system-check`, `system-apply`) and needs the session. Its address lookup (`POST /dashboard/lookup`) is the setup
pages' too: they ask a service the unit's owner named, and nothing of it reaches this port. The
dashboard's own System tab (the daemon's configuration and `service`) is not offered there; the
card's System page is a page of the setup service at `/setup/` (Entry points). Because the
operating commands below need no auth, do not bind this port to a network address there;
`web/app.js` picks its WebSocket address by where it was loaded from (`/dashboard/` →
`/dashboard/ws`, `wss:` under HTTPS; anywhere else → `/` on the same host, as before).

The protocol is identical on both framings; "send a message" / "receive a message"
below means one JSON object (a WS text frame, or one `\n`-terminated line). Two things
exist on a WebSocket only, both with binary frames: the sound of `listen` (§7.1) and a
remote session (§7.2).

**Auth (two-tier):** the connection is **open** — `hello` + the state snapshot are sent
immediately and the everyday **operating** commands (`get_state`, `select`, `park`,
`status`, `lock`, `mute`, `module`, `feature`, `level` and `meter`)
need no auth, so anyone who reaches the port can observe and switch talkgroups. Only the
**privileged** commands — `get_config`, `set_config`, `service` (restart/reboot/poweroff),
`reconnect`, `reset_cert` and the alias setters — require an elevated client; they return
`{"ok":false,"error":"auth required"}` otherwise. `listen` (§7.1) and `remote` (§7.2) require
one too, or a ticket of the setup pages, and say `not allowed: sign in` otherwise. To elevate,
send the `auth` message of [Entry points](#entry-points) at any time, with the fields `user` and `pass`
(`[control] username`/`password`) or `token` (`[control] token`); it lasts for that
connection. On a standalone install with `[control] web_root` set, the daemon serves the
dashboard on the same port, so `http://<bind>/` is the whole app (the panel is open; a
**Log in** button unlocks the System/config controls). On the card image `web_root` is
empty: the setup service gives out the dashboard's files, and the daemon serves no page.

---

## 2. Message envelope

- **Server → client (event):** `{ "type": "<event>", "ts": <unix_ms>, … }`
- **Client → server (command):** `{ "id": "<corr>", "cmd": "<command>", … }`
- **Server → client (command reply):**
  `{ "id": "<corr>", "ok": true, "result": { … } }` or
  `{ "id": "<corr>", "ok": false, "error": "<reason>" }`

`id` is any client-chosen correlation string. Events have no `id`.

---

## 3. Connection lifecycle

On connect the server sends, in order:

1. `{ "type": "hello", "ts":…, "fw": "<git-describe>", "proto": 1,
     "node": { "callsign": "N0CALL-HS", "operator": "N0CALL" } }`
2. `{ "type": "state", … }` — the **full snapshot** (§6).

Then it streams live events (§5). Either side may send `{ "type":"ping" }`; the peer
replies `{ "type":"pong" }`. Idle clients are dropped after a missed heartbeat.

---

## 4. Networks & the unified model

The daemon bridges one RF channel to up to **10 links** (`ENGINE_MAX_LINKS`) of **six
network kinds** (`slot_type_t` in `src/config.h`; `SLOT_EMPTY` only marks an unused digit).
A kind is not an instance: SvxReflector, D-STAR and Fusion can each be configured
several times (`[reflector]`…`[reflector10]`, `[dstar]`…`[dstar10]`,
`[fusion]`…`[fusion10]`), and at most ten links run in one engine.
Every link is addressed by its **DTMF slot digit** (`0-9`, the `[slots]` map) and has
a stable `network` kind. All backends share one event shape (connect/disconnect +
talker start/stop), so the API uses **one schema** keyed by `network` + `slot`.

| `network` | backend | selector field | example |
|---|---|---|---|
| `svxlink` | SvxReflector | `tg` (talkgroup) | 1745 |
| `brandmeister` | DMR (AMBE+2) | `tg` (+ `private`) | 2061 |
| `allstar` | AllStarLink IAX2, outbound calls only | `node` | 2000 |
| `dstar` | D-STAR DCS/XLX | `module` (a letter `A`–`Z`; on DTMF its code 1–26, §10) | B |
| `echolink` | EchoLink | `node` | 357361 |
| `fusion` | YSF/Fusion | `dgid` (room) | 0 (WORLD) |

`selector` in messages is the active one of `{tg|node|module|dgid}`; messages also
carry a generic `target` (number or letter) so a dashboard can stay backend-agnostic.

---

## 5. Events (server → client)

All events have `type` + `ts`. Field set per type:

| `type` | fields | source in daemon |
|---|---|---|
| `state` | full snapshot (§6) | on connect / after `get_state` / after another channel was set (`src/radioctl.c`) / when `station` changed: a frame was taken, or its opening of the squelch is over |
| `link` | `network, slot, label, connected` (bool) | `engine_on_net_status`, `*_CONNECTED/DISCONNECTED` |
| `talker` | `network, slot, target?, callsign, name, dmr_id?, alias?, update?, active` (bool) | whose over plays here: `in_over_tell()`, `in_over_done()`. BrandMeister: `dmr_id` is the DMR id of the station whose stream it is, `alias` the DMR Talker Alias that station sends with it, once it was received whole and valid (plain text, at most 112 bytes; a client shows it as text). `update: true`: more of who the same over is (an alias that came late): the client changes what it showed for that over, it is no new one |
| `select` | `slot, network, target, label, locked, source` | `dispatch()` CMD_SELECT_TG / boot / `default_call` |
| `follow` | `slot, network, target, callsign` | A monitored talker became active or the hotspot accepted a reflector QSY request. |
| `revert` | `slot, network, target` | idle revert (`net_revert`) |
| `tx` | `state` (`idle\|rx\|tx\|announce\|parrot\|test`), `cos_open`, `rx_link` | engine state-machine + `engine_on_cos` |
| `over` | `dir` (`in`/`out`), `slot, network, target?, seconds` | `"… in %.1f s"` / `"… out %.1f s"`; `out` only when something of that over went to the link |
| `call` | `event` (`ringing\|answered\|ended\|rejected`), `network, caller, cause` | `engine_on_incoming_call/end`, `call_reject`. Only `rejected` has a producer today (an AllStar or EchoLink peer refusing our call); no backend calls the ring machine yet, so `ringing`, `answered` and `ended` do not occur ([`TODO.md`](../TODO.md)) |
| `lock` | `kind` (`soft\|hard\|mute`), `on` (bool), `slot, target` | `*0#` (soft), the `lock_hard` and `mute` features (`#5#` and `#1#` in the template, §10) (`hard_locked`, `muted[]`) |
| `parrot` | `armed` (bool) | The internal parrot was armed or disarmed: `#2#` (or another code for it), or the Radio tab of the setup pages (`src/radioctl.h`); no command here does either. Not for a guest |
| `level` | `carrier` (bool), `peak_db, rms_db` (dBFS), `clipped` (samples) | RX converter level, every 150 ms for 5 s after a `level` command |
| `rssi` | `radio, rssi, cos_open` | the radio module's answer about the carrier that is there now, asked once when the squelch opens (every answer can be heard as a tick in the received audio); `-1, false` when the squelch closes |
| `meter` | `t, dt, rate, band_hz, in, out` (§7.1; no `ts`) | The audio meter, every 50 ms for 5 s after a `meter` command, **only to the client that sent it** |
| `listen` | `on` (false), `stream`, `why` | The daemon ended what this client listened to (§7.1; no `ts`) |
| `ptt` | `session`, `granted` (bool), `owner` (`none\|rf\|net\|remote\|unit`), `why?` | Who has the channel, **only to a client with a remote session** (§7.2) |
| `announce` | `text` | `announce_text()` (what was spoken) |
| `config` | `section, key, value` | after a `set_config` |
| `log` | `level, msg` | (optional) mirror of `log_info` for a log pane; the daemon does not send it |

**Source tag.** `select.source ∈ {dtmf, api, follow, revert, boot, default_call}` so
the UI can distinguish an operator action from an automatic QSY.

`talker.active=true` is a START, `false` a STOP. A dashboard renders "who's talking,
where" from the `talker` + `select`/`follow` stream.

`slot`, `network` and `target` of `talker` and `over` are those **of the over**, not of what
is selected here: an over of SvxLink TG 9990 says so also while BrandMeister TG 206 is selected.
`target` (TG, node, module or DG-ID, whatever that network has) is **left out** when the network
did not say what the over is for; it is never filled in with the selection. A second START
without a STOP is the same over, of which the name or the TG became known late. On SvxLink the
audio (UDP) and the word of who talks (TCP) can come in either order.

Whether there is a carrier is told by `tx`, the snapshot and the `carrier` of a `meter` reading.
`rssi` is only how strong it is: without a carrier there is no reading, whatever came before.

---

## 6. State snapshot (`state` event / `get_state` result)

```jsonc
{
  "type": "state", "ts": 1719700000000,
  "node":  { "callsign": "N0CALL-HS", "operator": "N0CALL" },
  "radio": { "freq_hz": 434925000, "bandwidth": "wide",
             "ctcss_rx": "88.5", "ctcss_tx": "88.5", "cos_open": false,
             "rssi": -1,             // 0..255 as the SA818 says it, -1 without a carrier or an answer
             // what the S-meter is read for: true = dummy load, lo..hi is S1..S9+40;
             // false = external antenna, 79..100 is S1..S9+60 (lo and hi are kept, not used)
             "smeter_notenna2": true, "smeter_rssi_lo": 79, "smeter_rssi_hi": 100 },
  "engine": {
    "state": "idle",                 // idle|rx|tx|announce|parrot|test
    "rx_link": -1,
    "selected": { "slot": 1, "network": "svxlink", "target": 1745,
                  "label": "Belgium", "priority": 0,
                  "locked": false, "hard_locked": false },
    "follow":  { "active": false },
    "call":    { "ringing": false, "in_call": false },
    "parrot":  false                 // the internal parrot is armed (#2#, the Radio tab)
  },
  "links": [
    { "slot": 1, "link": "svxlink", "dest": "be.svx.link",   // which link it is, and where it goes: "select" below
      "network": "svxlink", "name": "be.svx.link", "label": "Belgium",
      "connected": true, "priority": 0, "default_tg": 1745,
      "monitor": [4,6,8,23,2000,8400,8401,8670],
      "uses_cert": true },    // SvxLink only, false for key authentication
    { "slot": 2, "link": "brandmeister", "dest": "BrandMeister",
      "network": "brandmeister", "label": "", "connected": true,
      "default_tg": 0, "monitor": [206,2061] }
    // … one per configured link (svxlink ×n, BM, AllStar, D-STAR ×n, EchoLink, Fusion ×n); slot -1: no digit leads there
  ],
  "muted": [ { "slot": 2, "target": 2061 } ],     // the mute feature (#1# in the template), persisted in mutelock
  "talker": { "active": true, "slot": 2, "network": "brandmeister", "target": 206,
              "callsign": "N0CALL", "name": "Robin" },  // live inbound over, else null; no target: not known
                                                       // BrandMeister also dmr_id, and alias once one came
  "station": { "decode": true, "call": "ON4XXX", "radio": "PortaRF", "type": 1, "firmware": "1.2.3", "power_w": 5,
               "frames": 2, "level_db": -30.0, "total_frames": 17,      // who is heard on the radio here: below
               "position": { "lat": 51.21944, "lon": 2.89721, "ambiguity": 0, "heard": 1773490014 } },
  "audio": { "auto_duck": true, "auto_duck_pct": 5, "roger_beep": true,
             "roger_beep_min_sec": 3, "output_delay_ms": 100, "trim_end_ms": 50 }
}
```

**`station`** is what a station that is heard on the radio here says of itself, with
[a data frame under its voice](SUBAUDIO.md#a-stations-own-frame). It is always there, with an empty `call` while nobody
has said who it is, and it lasts for one opening of the squelch.

| field | |
|---|---|
| `decode` | such frames are read here: `true` unless `[subaudio] input = false`, or the sample rate is one it cannot be done at |
| `call` | the station's callsign, `""`: not known, and then all the others but `decode` and `total_frames` are empty or 0 |
| `radio`, `type` | the name of its radio, `""` when the number has none here, and the number, 0: not said |
| `firmware` | `"1.2.3"`, `""`: not said |
| `power_w` | watts, 0: not said |
| `frames`, `level_db` | frames taken in this opening of the squelch, and how strong the data of the last one came in (RMS, dBFS) |
| `total_frames` | frames taken since the daemon started |
| `position` | only when the station has said where it is: degrees (north and east positive), `ambiguity` 0 to 4 (nothing, a tenth of a minute, a minute, ten minutes, a degree taken off), and when it was `heard`, in seconds since 1970 |

Nothing in such a frame proves who sent it. `GET /dashboard/monitor` has the same object for a guest.

---

## 7. Commands (client → server)

Each maps to an existing `dispatch()` path or a config setter (executed on the engine
thread; the reply is sent after it's applied). `slot` is the DTMF digit.

| `cmd` | args | effect (daemon path) |
|---|---|---|
| `get_state` | — | returns the §6 snapshot |
| `select` | `slot, target, private?, link?, dest?, alias?` | CMD_SELECT_TG — pick TG/node/module on the slot's link. On EchoLink `call` (a callsign) instead of `target` selects that station. With `link`: only when it is still that link, see "Said for one link". `link`, `dest` and `alias` are bench-line fields |
| `park` | — | CMD_PARK — TG 0 on the home link (monitor only) |
| `status` | — | CMD_STATUS — speak current TG + link status |
| `lock` | `kind` (`soft\|hard`), `on?` | `*0#` soft lock / the `lock_hard` feature (`#5#` in the template), exclusive hard lock (toggle if `on` omitted) |
| `mute` | `slot, target, on?` | what the `mute` feature (`#1#` in the template) does for the TG one is on: mute/unmute a (link,tg) pair (persists to mutelock) |
| `feature` | `action` | `tune`\|`manual_id`\|`speak_ip`\|`announce_version`\|`announce_monitor_list` (what every link is set to monitor, each list with its network; nothing is selected for it. Up to four `announce` events; the DTMF codes for these are in §10). Anything else is answered `unknown action`, `parrot` too: that one is retired here, see "Not here". Public `main` still accepts `parrot` |
| `level` | — | RX level as `level` events for the next 5 s (repeat to go on). It sets nothing. |
| `meter` | `t?` (a whole number) | Level and spectrum of what is received and of what is transmitted, as `meter` events to this client for the next 5 s (repeat to go on). It sets nothing. §7.1 |
| `listen` | `on`, `src` (`auto\|in\|out`), `ticket?` | **Auth or a ticket required, WebSocket only.** The sound of one of the two, or of the one that is of now, in binary frames, to the client. §7.1 |
| `remote` | `on`, `hear?`, `ticket?` | **Auth or a ticket required, WebSocket only.** Opens or ends this connection's session as a remote operator: the sound of the channel, and the right to the key. §7.2 |
| `ptt` | `on` | **Only in a remote session.** The key goes down or up. §7.2 |
| `heard` | `stream, n` or `session, seq` | No answer. Block `n` of that stream, or frame `seq` of that remote session, and all before it have arrived. §7.1, §7.2 |
| `module` | `slot, module` (a letter `A`–`Z`) | D-STAR module switch (the same as `*<slot><code>#`, §10) |
| `reconnect` | `slot` | **auth required.** Bounce that link's backend (stop+start on a detached thread → the link drops ~1–2 s and re-establishes). Reply `{"slot":N,"network":"…","reconnecting":true}`. Rejects a second bounce of the same link while one is in flight. |
| `reset_cert` | `slot` | **auth required.** A SvxLink link that authenticates by certificate enrols a new one and reconnects. |
| `get_config` | `section?` | return config (live `config_t`), **secrets redacted** (`auth_key`, `passphrase`, `password` → `"***"`) |
| `set_config` | `section, key, value` | set one key; applied live where possible (TG/monitor/audio knobs), else flagged `"restart_required": true` in the reply |
| `service` | `action` (`restart\|reboot\|poweroff`) | **auth required, RF-confirmed**: announces the request on the RF and arms a 30 s window (`PWR_CONFIRM_MS`) in which inbound network audio is muted; the operator's next **PTT keyup** confirms (else auto-cancels). Reply: `{"pending":"<action>","confirm":"ptt"}`. Confirmation runs `sudo -n systemctl …` (needs a sudoers grant for the daemon's user, which the card image does not give: there the System page does this, [Entry points](#entry-points)). Watch the `announce`/`tx` events for the prompt + confirm/cancel. |

**Examples**

```jsonc
// switch to BrandMeister TG 2061
{ "id":"c1", "cmd":"select", "slot":2, "target":2061 }
→ { "id":"c1", "ok":true, "result": { "slot":2, "network":"brandmeister", "target":2061 } }

// the same, meant for one link: a saved button, made some time ago
{ "id":"c4", "cmd":"select", "slot":4, "link":"svxlink2", "dest":"uk.svx.example port 5301", "target":8 }
→ { "id":"c4", "ok":false, "error":"nothing was selected: there is another link than the one this button is for" }

// mute a noisy TG
{ "id":"c2", "cmd":"mute", "slot":2, "target":2061, "on":true }

// lower the auto-duck level live
{ "id":"c3", "cmd":"set_config", "section":"audio", "key":"auto_duck_pct", "value":3 }
```

**Said for one link.**
A digit is only a place: the slot map can put another link there, and an owner can
send a link elsewhere. Who keeps a selection for later (the Buttons of the dashboard) says which link it was made for:
`link` and `dest` exactly as the snapshot had them. `link` is the link's token in `[slots]` (`svxlink2`, `brandmeister`,
`dstar`); `dest` is where it goes, in words, as it was when the program started: the domain of a SvxLink reflector, or its
host and port (`"uk.svx.example port 5301"`); `BrandMeister`, whichever of its masters, or the host and port of another
network; `AllStar`, `EchoLink`; reflector, host and port for D-STAR; host and port for Fusion. It is compared letter by letter. When the link on that digit is
another one, nothing is selected, nothing is announced, and the answer is an error. On EchoLink a number is a node
number. A button that was made from an alias of before (the aliases of the links are retired) says `alias`: the callsign
that its number stood for. That number is another station now, so nothing is selected and the answer says so; the setup
service turns such buttons into ones with `call` where it can tell the station for sure. `get_config` has no aliases any
more, and `set_aliases` and `set_echolink_aliases` answer with an error.
A `select` without `link` looks at the digit only, as it always did.

Not here: keying the transmitter for the test tones (1 kHz, or 700 + 1900 Hz), the module's channel, the codec
levels (and both of them at once for Restore radio defaults, §11), the calibration of the input gain,
arming or disarming the internal parrot, and what the S-meter is read for as the setup pages set it. Those are on a Unix
socket that only root can open (`/run/smartspotd/radio.sock`, `src/radioctl.h`, with a table of what each of them waits
for: what is received is a reason for the test tones only). Who has the login here can set what the
S-meter is read for too (`set_config`, `radio`, `smeter_notenna2`); both change the same value, and everybody gets a new `state`.

The internal parrot plays the next over back on the air, so it is armed at the radio (`#2#`, or another code the owner gave
it), or on the Radio tab by somebody who is signed in on the unit's own network. This port tells whether it is armed (the
`parrot` event, `engine.parrot`) and changes nothing about it, with the login or without: every open dashboard is connected
here, also one far away, and the port cannot tell which one that is. `feature` had an action `parrot` that switched it; it
is gone, and nothing here takes its place.

### 7.1 The audio meter, and listening

The audio thread leaves copies of its samples at two places, while somebody looks or listens and not else:

| | where | when |
|---|---|---|
| `in` | what the sound card's converter gives, before the squelch, the filter and the normaliser | always, carrier or not |
| `out` | what is written to the sound card for the transmitter: links, announcements, beeps and tones mixed, before the codec's output level | while the transmitter is fed |

`{"cmd":"meter","t":4711}` is answered by a reading every 50 ms for five seconds:

```jsonc
{ "type": "meter", "t": 4711, "dt": 300,     // the t of the last `meter` command, and ms since it came: how old this is, by the client's own clock
  "rate": 16000, "band_hz": 125,             // 64 bands of the same width, from 0 to half the sample rate
  "in":  { "state": "ok", "carrier": false, "peak_db": -12.0, "rms_db": -15.0, "clipped": 0, "bands": [-120, …] },
  "out": { "state": "idle" } }
```

- `in` is measured **from 200 Hz up** (24 dB per octave): a converter that stands beside zero, hum and a CTCSS tone are nothing
  that anybody says, and would be most of the level of a silent channel and its highest band. That is done to the copy that is
  measured and to nothing else; what is listened to, sent to a link or decoded is as it was. `out` is measured whole.
- `state`: `ok`; `idle` (`out` only) — nothing is transmitted, so there is no level and no spectrum; `none` — no samples
  at all for half a second (the sound card stands still), said twice a second. `out.state` is `ok` while the audio thread writes
  for the transmitter and at no other time: by that the dashboard turns to Output and back, since this is a simplex radio.
- `peak_db`, `rms_db`: the loudest sample and the average (RMS) since the last reading, in **dBFS**: how far the converter
  is driven. A sine that just reaches full scale is 0 peak and -3 average. It is **not** RF power and **not** deviation.
  -120 is the floor.
- `clipped`: samples that were clipped since the last reading; the page shows "clipping" for two seconds after a reading that has
  one, and forgets it when it turns from Input to Output or back. `in`: samples at 32700 or more, up or down, because a converter
  that is driven too far can stop a hair before its end. `out`: samples **this program cut** because what it calculated for the
  transmitter did not fit the scale. It can only happen where it adds an announcement to what a link gives, and it is counted
  there, in the audio thread, sample by sample: not read off the values afterwards. Everything else on the way to the transmitter
  passes a link's sound on as it came or turns it down (turned up, it is kept below 0.70 of full scale).
- `full_scale` (`out` only): samples at one of the two ends of 16 bits, 32767 and -32768, among what went to the transmitter,
  whoever made them so. A link's decoder gives such samples for speech that was sent at or above full scale; they go out as they
  came, `peak_db` is 0 with them, and they are **not** `clipped`: nothing was cut here.
- Both are counted at this tap, **before** the codec's output level: they are no proof that the codec clips or that the transmitter
  deviates too far, and 0 is no proof that they do not. What a decoder did to speech that was louder than the scale holds, before it
  gave these samples, is not measured either.
- `bands`: the power in each band in whole dBFS (Hann windows of 512 samples, half overlapped, averaged): a tone shows its
  average level in its band, and all bands together make `rms_db`. `null` when fewer samples than one window came.
- A client that does not read is left out of readings, not given them later. Without a sound card: `"error":"no audio"`.

`{"id":"1","cmd":"listen","on":true,"src":"auto","ticket":"…"}` is answered by `{"stream":7,"src":"auto","rate":16000}`, and
then by binary frames, each a block of 40 ms (the last one before the side turns can be shorter), all little-endian:

| bytes | |
|---|---|
| 0 | 1 (the version of this) |
| 1 | 0 = `in`, 1 = `out` |
| 2–3 | the stream, as in the answer |
| 4–7 | the number of the block, from 1 |
| 8… | samples, signed 16 bit, mono |

- **Who**: a client with the daemon's own login; or one that brings a ticket: 32 hex digits that the setup pages had put in
  for a signed-in browser over `/run/smartspotd/radio.sock` (`listen <ticket>`), good once and for ten seconds. Four at a
  time. Everybody else gets `"not allowed: sign in"`.
- **One source at a time**: every `listen` first ends what that client listened to, also when it is refused; no block has samples
  of both sides, and the stream number tells late ones apart. `{"cmd":"listen","on":false}` ends it.
- `auto` is what the dashboard asks for: `out` while the transmitter is fed, `in` otherwise, one after the other in one stream
  with one ticket. With `out` alone nothing comes while nothing is transmitted.
- **No queue**: the client says what has arrived (`{"cmd":"heard","stream":7,"n":12}`); with 20 blocks (0.8 s) on their
  way nothing more is sent, and what was not sent is dropped. A client that says nothing for 3 s while blocks are on their
  way gets `{"type":"listen","on":false,"stream":7,"why":"…"}` and no more.
- Neither command keys, routes, records or changes anything. Sound goes *to* the daemon only in a remote session (§7.2).

Behind the setup pages a guest gets `GET /dashboard/meter` instead: `{"v":1,"seq":12,"age":20,"next":250,"rate":16000,"in":{"state":
"ok","carrier":false,"peak":-12,"rms":-15,"clip":false,"bands":[…]},"out":{"state":"idle"},"now":{"state":"idle","cos_open":false,
"rssi":-1}}`, four readings a second for all guests together, whole dB, 32 bands of 250 Hz in steps of 3 dB; `in` and `out` are
`null` when there is no reading of the last 1.5 s. `next` is in how many ms to ask again: just after the next reading is made, so
once for each. `now` is the state, the carrier and its level of this moment, as in `/dashboard/monitor`, which is asked for less
often; it is missing while the hotspot program is away. No sample, no phase and no waveform is in it. (It was not tested whether
anything of speech can be made out from such readings; the pitch of a tone and who talks when can.)

### 7.2 A remote operator: to hear and to talk

A phone or a computer stands in for a handheld (`src/remote.h`). Its operator hears the local radio and the network, and takes
the key when the channel is free. While they hold it, their microphone goes to the selected link only, as a local over does.
It does not key the hotspot's transmitter and is not sent to it, so nobody near the hotspot hears it, and no other operator
does. With nothing selected (parked) nobody hears it at all. What comes from the network is still repeated on the radio. The
page at `/app/` works this way, and any other program can: what it needs is in this file.
*In the 1.2.0 images, and in none of 1.0.0 or 1.1.0. Tested offline only (`tests/radio/test_remote.c`, `tests/remote/run`), not on the air yet.*

A session, one over and its end, as they go over the WebSocket (`→` from the client; `state`, `tx` and `over` events left out):

```jsonc
→ { "id": "1", "cmd": "remote", "on": true, "ticket": "<32 hex digits>" }     // no ticket after the daemon's own login
← { "id": "1", "ok": true, "result": { "session": 7, "codec": "opus", "rate": 16000, "channels": 1,
                                       "frame_ms": 20, "max_bytes": 512, "ahead": 100 } }
← { "type": "ptt", "ts": 1798285048000, "session": 7, "granted": false, "owner": "none" }

// key down
→ { "id": "2", "cmd": "ptt", "on": true }
← { "id": "2", "ok": true, "result": { "granted": true } }
← { "type": "ptt", "ts": 1798285049000, "session": 7, "granted": true, "owner": "remote" }
→ a7 04 00 00  01 00  07 00  34 00  <0x34 bytes of Opus>        // binary, one every 20 ms: frame 1, 2, 3 …

// key up, after the last frame
→ { "id": "3", "cmd": "ptt", "on": false }
← { "id": "3", "ok": true, "result": {} }
← { "type": "ptt", "ts": 1798285050000, "session": 7, "granted": false, "owner": "none" }     // the over has ended, the channel is free

// or the key-down is refused
← { "id": "2", "ok": false, "error": "busy: rf" }
```

**Signing in.** Hearing and talking both follow the rule of `listen` (§7.1): the connection needs the daemon's own login, or a
ticket of the setup pages. Without one of them there is no session, and without a session there is no sound and no key.

- *Standalone daemon*: connect to `ws://<bind>/`, send `auth` ([Entry points](#entry-points)), then `remote` without a `ticket`.
- *Card image*, over `http://<unit>` or the private `https://<unit>.<tailnet>.ts.net`. `<unit>` is one of the unit's own names
  or addresses; any other `Host` is refused. Forms are `application/x-www-form-urlencoded`.
  1. `POST /app/signin` with `code=<the unit's setup code>`. The answer is `{"ok":true,"token":"…"}` and the cookie
     `smartspot_setup`. Otherwise it is `{"ok":false,"error":"…"}` with 403 (the code is not right), 429 (too many tries from
     this address: five at once, then one every ten seconds) or 503 (the unit did not answer).
  2. `POST /dashboard/radio` with `token`, `op=remote` and `data={}`, and with that cookie. The answer is
     `{"ok":true,"id":"<32 hex digits>"}`: the ticket. It is good for ten seconds, for one `remote` whatever comes of it, and for
     nothing else: a ticket of `listen` opens no remote session, nor the other way round. 403 means signed out, so begin
     again; 400 has an `error` that says why there is none now.
  3. The WebSocket `/dashboard/ws`, with the cookie and with the header `Origin: <scheme>://<host>` of this same unit. Without
     that header it is refused. The forms may leave it out; one that names another site is refused.
  4. `remote` with the `ticket`.

  `GET /dashboard/session` answers 204 while signed in and 401 after that. A sign-in belongs to the network address it came
  from. It ends with `POST /logout` (with `token`), after half an hour without a request or an open WebSocket, after twelve
  hours, or with a new setup code, and its WebSockets close then. There are eight sign-ins at most; one more takes the place
  of the one that was quiet longest. Eight WebSockets can be open at a time, four of one sign-in.

**The session.** With `"hear":false` it has no sound. There are four at a time in all, and one for each connection: a new
`remote` first ends the one that this connection had, also when it is refused. `{"cmd":"remote","on":false}` ends it, and so do
closing the connection and an `auth` that fails. A session that ends with the key down ends the over as well, and its client
gets no `ptt` event for that. `remote` is refused with
`not allowed: sign in` (no login, and no ticket that is still good), `too many remote sessions already`, `only over a WebSocket`,
`no radio` or `missing on`.

**The key.** One talker at a time, and the radio comes first. A key-down is refused with one of these:

| `error` | |
|---|---|
| `busy: rf` | somebody is on the radio |
| `busy: net` | a link is talking |
| `busy: remote` | another operator has the key |
| `busy: unit` | the hotspot itself is transmitting (an announcement, the output test), or has something to say |
| `busy: radio` | the channel is being set, the receive level is being calibrated, or the unit is about to go down |
| `busy: parrot` | the internal parrot is armed |
| `busy: tuning` | the input level is being set over DTMF (`tune_input`) |
| `busy: power` | a `service` request waits for its confirmation. That takes a key on the radio itself: a remote one confirms nothing |
| `no session: remote first` | this connection has no session (`not allowed: sign in` when it has no login either) |

- **The `ptt` event** goes to every session when the channel changes hands. `granted`: this session has the key. `owner`:
  `none`; `rf`, the radio; `net`, a link; `remote`, an operator, which can be this one; `unit`, the hotspot itself.
- **The key can be taken away.** Then the event has a `why`: `rf`, the squelch opened; `radio`, the channel is being set or
  closed; `quiet`, no good frame came for two seconds; `time`, the key was down for five minutes. Frames that come after
  that are dropped. The key does not come back by itself. A client should not press again for an operator who is still
  holding a button: that would put them on the air when they do not expect it.
- **Before the answer nothing is taken.** Frames that arrive before the key is granted are dropped. The page at `/app/` keeps
  the last 100 ms and sends them after the answer, so that the first syllable is not lost.
- **After a key-up** no more frames are taken. What was sent before it has gone to the link by then, so the over ends at once:
  `"granted":false` says so, and the channel is free. A key-down that arrives before that event goes on with the same over.
- **For the rest of this API it is a local over**: `tx` says `rx` with `cos_open`, `over` says `out`, and a `meter` reading
  says `carrier`, though there is none on the radio: the `owner` of the `ptt` event tells which it is. The Radio tab waits for
  it, as for anything that transmits. DTMF tones in it are sound, not commands. It would answer a call that rings, as a
  key on the radio does (no link makes one ring today, §9).

**The frames.** One frame is one binary WebSocket message, not in fragments. Numbers of two bytes have the low byte first.

| bytes | |
|---|---|
| 0 | `0xA7` |
| 1 | `0x04` sound to the hotspot; `0x84` sound from it; `0x06` the key is still held (to the hotspot; the message ends after byte 7) |
| 2 | 0, the radio |
| 3 | from the hotspot, whose sound it is: 1 = the radio, 2 = a link, 0 = the hotspot itself (announcements, beeps). 4 = another operator: what they say is not sent, so that can only be on the last frames of a transmission that ended as they took the key. To the hotspot: 0 |
| 4–5 | the number of the frame, from 1, counted for each direction by itself; 0 comes after 65535 |
| 6–7 | the session |
| 8–9 | the length of the packet, 1 to 512 |
| 10… | one Opus packet |

- **To the hotspot**: Opus, mono, 20 ms in each packet. Any other length is dropped, and so is stereo. The packets go to the
  link as they are, so code them as the hotspot does: 16 kHz, 20 kbit/s, for speech (`OPUS_APPLICATION_VOIP`). Send one every
  20 ms. After a stall up to a second may come at once; what comes faster than that is dropped. A client that holds the key
  and has nothing to send says so with an `0x06`, at least every two seconds.
- **From the hotspot**: what is on the channel, while there is something on it, and never what an operator says. Sound
  with a 1 in byte 3 is the receiver's, in the same packets that the links get. All other sound is what goes to the
  transmitter, coded once more, without the CTCSS tone and the data under the voice. These are two coders: give each a
  decoder of its own.
- **It is not evenly spaced.** When somebody begins to speak on the radio, up to a second of sound that the voice gate held
  back arrives faster than it is heard. Play from a queue, and skip silence until the queue has caught up.
- **`heard`** says how far a client is: `{"cmd":"heard","session":7,"seq":120}`, without an answer; every tenth frame is enough.
  With `ahead` frames (100: two seconds) on their way nothing more is sent, and what was not sent then is never sent.

**The link and the talkgroup** are those of the dashboard: `select`, `module` and `park` (§7) with the `links` of the snapshot.

**The channel stays as it is.** A remote operator talks and listens on the channel that the hotspot is on. A session has no
message for a frequency or a channel width, and the page at `/app/` sends neither. They are set on the Radio tab (§11), or on a
standalone daemon in its configuration (`radio`, §9).

**The page** is served at `/app/` by the standalone daemon (with `web_root` set) and by the card image. Its files are for anybody
who reaches them; it does nothing before its sign-in. With its manifest and service worker a phone or a computer can install
it. The worker keeps the page's own files and nothing that the hotspot answers. A browser gives a page the microphone, and
lets it be installed, over HTTPS or on `localhost` only: on the card that is Private HTTPS ([Entry points](#entry-points)). Over
plain HTTP the page listens (§7.1), can select the link and the talkgroup, and says why it cannot talk. To talk, the browser
also has to code Opus itself (WebCodecs).

---

## 8. Implementation notes (for whoever builds it)

*Written before the control port was built (June 2026) and kept as its design notes; the
transport and auth bullet is corrected for what exists now.*

- **Where events come from:** they already exist as engine entry points
  (`engine_on_*`), the `dispatch()` selection path, `net_revert()`, the ring/call
  paths, and the `log_info` sites (`src/engine.c`, `src/main.c`). Add a small
  **`control` module** that the engine calls (or that taps a single fan-out hook) to
  serialize each as one JSON line to every connected `[control]`-socket client.
- **Commands** validate, then post a `command_action_t` (or a typed control message)
  onto the **engine thread** (the engine is single-threaded; never touch its state
  from the socket thread). Reuse `dispatch()` so the API and DTMF share one code path.
- **Config:** `get_config` serializes the live `config_t` (redact secrets);
  `set_config` updates the field and, for live-applyable keys, re-applies (e.g. a
  TG/monitor change → `reflector_select_tg` / re-send monitor list; an `[audio]` knob
  → the audio thread reads it). Persisting to `/etc` is optional (document which keys
  are runtime-only vs persisted).
- **Auth/transport:** the daemon serves raw-JSON **and** WebSocket itself on the one
  `control.bind` TCP port (no sidecar). The connection is open; `control.token` is a
  second way to elevate a connection, not a gate in front of it. Remote access is not
  done by binding this port to a network address ([Entry points](#entry-points)); on the
  card image it is the setup pages, optionally over private HTTPS on a tailnet.
- **Versioning:** bump `hello.proto` on any breaking schema change.

---

## 9. v1 conformance notes (current `src/control.c`)

The transport, `hello`/`state` snapshot, `get_state`/`get_config`, the live event
stream (`link`/`talker`/`select`/`follow`/`revert`/`tx`/`over`/`lock`/`announce`),
and the read/select/park/lock/mute/feature/module commands are implemented, and were
seen working on a development unit. A few gaps remain vs. the schema above — build the dashboard
defensively around them (open work is in [`TODO.md`](../TODO.md)):

- **`set_config` applies live where possible AND persists to `/etc`** (the daemon
  rewrites its own config; admin/elevated only). Sections + keys: **`node`**
  (`callsign`, `sysop`, `location`, and live: `linger_sec`, whole seconds from 0 to 3600, anything
  else is refused and nothing written), **`audio`** (`auto_duck`, `auto_duck_pct`,
  `roger_beep`, `roger_beep_min_sec` [also `…_ms`], `output_delay_ms`, `trim_end_ms`),
  **`control`** (`username`, `password`), **`radio`** (`freq_rx`/`freq_tx`, `band` [`auto`, `uhf`, `vhf`;
  refused while the two frequencies are not in it, as a frequency is that is not in the band that was chosen], `bandwidth`,
  `ctcss_rx`/`ctcss_tx`, and live: `smeter_notenna2`, `smeter_rssi_lo`, `smeter_rssi_hi`). **Network/slots (Links tab, all restart-required):** the
  reflectors **`reflector`**/**`reflector2..4`** (`label`, `domain`, `host`,
  `default_tg`, `monitor_tgs`), **`brandmeister`**/**`dstar`**/**`fusion`**/**`fusion2`**
  (`default_tg`, `monitor_tgs`, + `host`/`label` for dstar/fusion), **`allstar`**/
  **`echolink`** (`default_node`), and **`slots`** (key = digit `0`–`9`, value =
  target token + `+` per priority level, e.g. `"svxlink2+"`). Reply:
  `{"applied":<bool>,"restart_required":<bool>,"persisted":<bool>}`. Audio knobs +
  `control.*` apply live; everything else persists but needs a **restart** (use
  `service restart`). A `config` event is broadcast with `value` in its **native** JSON
  type (secrets redacted). Unknown section/key → `{"ok":false,"error":"unknown key"}`.
- **`get_config`** returns `node`/`audio`/`control`/`radio` plus a **`networks`** object
  (per enabled backend, secrets never included) and a **`slots`** array
  (`[{slot,target,priority}]`) that drive the **Links** tab. `radio` says what the channel may
  be set to: `min_hz` and `max_hz`, and with `own_limits: true` those are the owner's
  (`freq_min`, `freq_max`), else the amateur band's.
- **`call` event** has the shape `event` ∈ `ringing`/`answered`/`ended`/`rejected`,
  with `caller` (from the ring) and `cause` (on reject), and the snapshot has
  `call.ringing`/`call.in_call`. Only `rejected` is produced today (an AllStar or
  EchoLink peer refusing our outbound call). The ring machine exists in the engine,
  but no backend calls it: a private DMR call to this unit is accepted by the
  BrandMeister worker and can play as an ordinary over, without ringing
  (BrandMeister private inbound, [`TODO.md`](../TODO.md)).
- **`follow.active`** is true while the selection has an idle timeout. A reflector
  QSY can produce a `follow` event before anyone speaks on the new talkgroup.
- **Talker `callsign`** is what each backend's producer supplies, and the identities
  differ: BrandMeister (the received DMR **source** id → callsign via the radioid.net
  `user.csv`, downloaded in the background — empty until it lands, and on the card
  image empty unless the owner sets `[brandmeister] user_db_url`), D-STAR (MY1 from
  the header), YSF/Fusion (YSFD SRC), EchoLink (the callsign of the QSO peer, from its
  SDES), and SvxLink (`RE_TALKER_START`). AllStar supplies the connected **peer node**
  number and no callsign: a node-owner lookup would name the node's owner, not the
  station talking behind it ([`TODO.md`](../TODO.md)). The live `talker` event
  carries it, and the snapshot `talker` object exposes the same for a client that
  connects mid-over; both are `""`/absent when unknown. Clients should still fall back
  to `TG <target>` / the node number when the callsign is empty.
- **Talker `name`** is the operator's first name from the radioid `user.csv`
  (`FIRST_NAME`), so it's **BrandMeister-only** (D-STAR/YSF/EchoLink/SvxLink carry a
  callsign but no name in-band) and `""` when the id isn't in the DB or has no name on
  file. Render it as a secondary label next to the callsign, never as a fallback for it.
- **Still thin:** a non-svxlink `link` `label` may be empty. `select`/`link` carry the
  configured label.
- **Inbound frame cap:** raw lines and WS frames are bounded by `CONTROL_RX_CAP`
  (~4 KB); commands are tiny and a frame of sound (§7.2) is 522 bytes at most, so this is not a
  practical limit. Each message is one WS frame: a fragmented one ends the connection. **Server→client**
  payloads (e.g. the state snapshot) are unbounded and sized to fit.
- **Heartbeat:** the server sends a WS-protocol ping (browsers auto-pong) **and** an
  app-level `{"type":"ping"}`; an idle client is reaped after 120 s. A custom
  (non-browser) client should reply `{"type":"pong"}` or send periodic traffic.

---

## 10. DTMF on the air

The radio-side controls, as the parser (`src/command.c`) and the configuration
template (`config/smartspotd.conf.example`, `[slots]` and `[dtmf]`) define them.
Tones are decoded on the unit and are not relayed to a link.

| Keyed | Action |
|---|---|
| `*<slot><target>#` | select talkgroup, node, room or D-STAR module `<target>` on the link of DTMF slot `<slot>` (0–9, `[slots]`) |
| `**<slot><id>#` | private/unit call on that link (BrandMeister) |
| `*#` | park: TG 0 on the home link (monitor only) |
| `**#` | status announcement |
| `*0#` | soft lock of the current selection (toggle) |
| `#<code>#` | a feature, by the `code.<code> = <action>` lines of `[dtmf]` |

**Slots** are configuration. Without `[slots]` the defaults are `1` = SvxLink
(`[reflector]`), `2` = BrandMeister, `3` = AllStar and `4` = the second reflector
(`[reflector2]`). D-STAR, EchoLink and Fusion have no slot until one is assigned.
Older notes that give fixed digits for them (5, 6, 7) describe one configuration.

**Feature codes** are configuration too: the daemon has none built in. The
templates assign these:

| Code | Feature |
|---|---|
| `#0#` | `manual_id`: callsign and current TG |
| `#1#` | `mute` the current/last TG, until `#1#` there again |
| `#2#` | `parrot`: arm or disarm the internal parrot |
| `#3#` | `announce_version`: the radio module's firmware |
| `#4#` | `speak_ip` |
| `#5#` | `lock_hard`: exclusive lock on the current/last TG |
| `#6#` | not used |
| `#00#` | `announce_monitor_list` |

Earlier versions gave `#1#` to `tune_input` (input level auto-tune) and `#6#` to
`mute`. A file that still says `code.1 = tune_input` or `code.6 = mute` is read as
the table above; the input auto-tune then has no code unless the owner gives it one
(`code.9 = tune_input`, for example).

**D-STAR modules.** On a D-STAR link the target is a module code: 1 = A, 2 = B,
3 = C, … 17 = Q, … 26 = Z (`dstar_modules` in `src/dstar/dstar.c`). With D-STAR
on slot 5, `*51#` selects module A, `*52#` B, `*53#` C and `*517#` Q. The
template's `[slots]` comment that pairs `*5<1/2/3>#` with A/B/Q is wrong about Q.

---

## 11. The Radio tab of the card image

On the card image the dashboard's Radio tab belongs to the setup service, for who
has signed in ([Entry points](#entry-points)); guests have no Radio tab.
`GET /dashboard/radio` reads it; `POST /dashboard/radio` with an `op`, its data and
the page's token changes it. The setup controller asks the daemon on
`/run/smartspotd/radio.sock` (root only; `src/radioctl.h` lists each word and what
it waits for). The operations are `channel`, `level`, `squelch`, `smeter`, the
output test (`test-start`, `test-keep`, `test-stop`), the input calibration
(`cal-start`, `cal-keep`, `cal-stop`), `listen` (a ticket for §7.1), `remote` (a
ticket for §7.2), `parrot` and `defaults`. Through the HTTPS frontend the parrot
cannot be armed, and the output test is offered only when `[audio] output_test = on`.

A `POST` is a form with the fields `op`, `data` (JSON) and `token`. The answer is JSON:
`{"ok":true,…}`, or `{"ok":false,"error":"…"}` with a sentence for people. The channel:

```jsonc
// GET /dashboard/radio (of "radio", what the channel is about)
{ "ok": true, "token": "…", "radio": { "rx_hz": 434925000, "tx_hz": 434925000, "wide": false, "tx_tone": "88.5",
    "min_hz": 430000000, "max_hz": 440000000, "own_limits": false, "band": "uhf", … }, … }
// POST op=channel: all four, frequencies as text in MHz
{ "rx": "433.4500", "tx": "433.4500", "wide": false, "tone": "88.5" }
→ { "ok": true, "changed": true, "read_back": true, "output_followed": true }
```

Both frequencies are multiples of 6.25 kHz from `min_hz` to `max_hz`, and `tone` is the
`tx_tone` that is there, unless it is meant to change. The radio is on the new channel at once
and after a restart; every connection to the control port gets a new `state`.

### 11.0 The CTCSS tab

The CTCSS tab uses the same permissions and requests as Radio. The `ctcss` object
in `GET /dashboard/radio` contains the booleans `software`, `map`, `announce` and
`announce_follow`, plus `announce_tone` (`"radio"`, `"off"` or a tone), `radio_tone`
(`"off"` or a tone), `tones`, `links` (`link`, `name`) and `entries` (`tone`, `link`,
`tg`, `name`). Older daemons without software CTCSS return `null` for `ctcss`.

An existing entry without a memory name reads back with `name: ""`. Every entry
kept on save needs a name of 1–40 printable characters after trimming. The setup
service writes a `# memory-name <Hz> <link> <tg> <name>` comment beside each
mapping in `[ctcss]`. The radio socket still carries only the routing data.
The dashboard saves before export and reads back the channel and tone map.
The handheld receives on the hotspot's `tx_hz` and transmits on its `rx_hz`.
The three radio formats use up to 16 characters for the memory name. Plain
CSV uses the full name in `callsign`, the link in `network` and the TG in `info`.

Standalone announcements use `announce_tone` by default. When `announce_follow`
is true they use the selected link and talkgroup's mapped tone. With no selection,
no mapping or the map disabled they use `radio_tone`. The fixed choice stays saved.
An ID mixed with traffic and the beep at its end keep the transmission's tone.
`announce=false` disables speech and Morse in either mode.

Send `map`, `announce`, `announce_tone`, `announce_follow` and `entries` together
in a `POST` with `op=ctcss`. Omitting `announce_follow` means false. Each tone
maps to one talkgroup on one link and vice versa. The daemon applies the change
first (`ctcss-set` on the radio socket). If writing `[ctcss]` fails, the setup
service restores the previous settings. Success returns `{"ok": true, "changed": …}`.

### 11.1 Restore radio defaults

*New in 1.0.0. The transmit level is the gain of the codec's analog line-out
driver since 2026-12-25. Before that it was the digital volume of the converter,
which now stays at −1.0 dB. The button has not been tried on hardware.*

A **Restore radio defaults** button in the Radio module card puts back the receive
and transmit levels for one detected hardware model. It leaves all other settings alone.

| Hardware model | Detected when all of these hold | Receive | Transmit |
|---|---|---|---|
| RF.Guru Hotspot UHF 5th gen | the module reports the whole firmware name `SA818S_V1.2`; the board's own band pins say UHF (not the band that is set); the daemon found the TI TLV320AIC3204 codec | +23.5 dB (`[audio] ti_input` 47) | 0 dB (`[audio] ti_lo_gain` 6), behind a converter at −1.0 dB (`ti_output` 125) |

- **Detector.** `_model()` and `DEFAULTS` in `image/setup/smartspot_setup/radio.py`.
  The firmware name alone is no proof of the hardware. This product line uses
  0.5 W units only (the owner, 2026-12-20), so there is no power-variant check. Other
  hardware has no defaults, and the card says so.
- **Offered only when** the running daemon can set both levels at once (`get` says
  `"both":true`) and has the line-out driver as its output level (`get` names the
  key `ti_lo_gain`), the codec's controls are the ones the values were measured
  with, and the configuration can be read. Otherwise the card says why not. An
  older daemon names `ti_output` there: it has to be restarted first, and until
  then neither this button nor the slider sends it a level. `[audio] ti_output_max`
  was a ceiling for that one, and has no say any more.
- **Opt-in.** The owner presses the button, sees a preview (the two values, the
  current levels, and any unapplied slider change that will be dropped) and
  confirms. The request carries only the profile id and the two levels the page
  showed: `op=defaults` with `{"profile": …, "was": {"input": …, "output": …}}`. A
  stale page is refused. The profile id names the model and its values
  (`rf-guru-hotspot-uhf-5th-gen:ti_input=47,ti_output=125,ti_lo_gain=6`). The
  controller rejects pages offering earlier ones (no `ti_lo_gain`, `ti_input=33`,
  `ti_output=126`).
  One restore runs at a time per unit. The daemon refuses it
  whenever it would refuse either level alone: while transmitting, during the
  output test, the input auto-tune (`tune_input`) or a calibration, while the
  channel is being set, or when the codec is stuck (the table in `src/radioctl.h`).
- **What it changes.** The daemon sets both levels together or neither
  (`levels <input> <output> <codec>` on `radio.sock`, `levels_set_both()` in
  `src/levels.c`) and reads them back. The converter's digital volume goes to 125
  with them. The controller then writes only `ti_input`, `ti_output` and `ti_lo_gain`
  in `[audio]` and reads the file back. On any failure both are given back, and
  the answer says what could not be. It does not restart the daemon, change any
  other setting or key the transmitter. At every start the daemon has what its
  configuration says.
- **The first start of a new card.** A card image for the TI codec sets no level;
  the codec's own set-up gives +16.5 dB in, and the daemon starts with 0 dB out
  (the converter at −1.0 dB). The image carries a note
  (`/etc/smartspot-setup/radio-levels-new`), and while it is there the setup
  controller does once what the button does, by the same rules and on the same
  detected hardware only, as soon as the daemon and its module answer
  (`first()` in `radio.py`; it tries again while it cannot be done). It does so
  only while `[audio]` has none of the three keys: one that is there,
  whatever it says, is left alone, and so are the others. Then the note goes for
  good, as it does when somebody chooses a level first. A unit brought up to date
  in place never had it. Other hardware with this codec keeps what a start gives,
  and the WM8960 has no such defaults: none were measured.
- **Evidence and limits.** The +23.5 dB receive default accounts for software
  de-emphasis with the module passing audio flat. The −1.0 dB of the converter
  was chosen on one narrow-FM unit on 2026-12-20, with the line-out driver at
  0 dB, one step under the −0.5 dB
  of its first calibration (about 2.36 kHz peak deviation, CTCSS included,
  on a remote receiver). An SDR
  cross-check of the same unit then measured the 1 kHz test tone (−12 dBFS) at
  524.9 Hz deviation at −1.0 dB. A straight line from there to full scale, with
  the whole CTCSS wave, gives 2350–2377 Hz peak, 123–150 Hz under 2.5 kHz (at
  −0.5 dB: 2465–2494 Hz). That full-scale figure is extrapolated, not measured;
  the SDR was checked against made-up signals only, and what the module's
  limiter does above the test tone was not seen. On 2026-12-25 it was, with the
  line-out driver turned up on tones of −12 dBFS: it holds the swing near
  ±2.1 kHz, and past +12 dB, the top of the slider, the module only compresses.
  Voice is overdriven at +12 dB already, so 0 dB stays the default
  ([`ARCHITECTURE.md`](ARCHITECTURE.md#the-output-level-of-the-tlv320aic3204-levelsc)).
  The earlier transmit measurements predate software CTCSS and used the module's
  own emphasis. While a tone is in use the module passes the audio flat now
  ([`ARCHITECTURE.md`](ARCHITECTURE.md#the-voice-while-software-ctcss-is-in-use-emphasisc)),
  and what these levels give then has not been measured. One unit on one day: no
  guarantee for other units of the model, and no default for wide FM. The button
  was tested offline only (`tests/radio/test_defaults.c`,
  `image/tests/test_defaults.py`, `tests/web/defaults_test.js`).
