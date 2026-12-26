/* SmartSPOT — control & telemetry API server (docs/API.md).
 *
 * A small, self-contained JSON server that lets a dashboard (or any local
 * helper) observe and command the daemon. It speaks ONE JSON protocol over two
 * framings, auto-detected per client on the first bytes:
 *
 *   - raw newline-delimited JSON  (one object per '\n'-terminated line), and
 *   - WebSocket  (RFC 6455 text frames) for browsers — the upgrade handshake
 *     is handled inline (SHA1 + base64 via OpenSSL EVP).
 *
 * THREADING. The control layer runs ENTIRELY inside main.c's poll loop, on the
 * same single thread as the engine — there are NO threads and NO locks here.
 * control_new() registers itself as the engine's event sink
 * (engine_set_event_cb); the trampoline serialises each engine_event_t into one
 * JSON message and fans it out to every connected client. Snapshots are built
 * on demand from the engine getters + the borrowed config.
 *
 * NEVER-STALL GUARANTEE. Every socket is non-blocking; a client that cannot
 * keep up (its TX buffer would exceed CONTROL_TX_CAP_MAX) is simply dropped, so
 * a slow reader can never block the engine.
 *
 * main.c integration (the only public surface):
 *   - control_new() once at startup (NULL => disabled or bind failed; never fatal).
 *   - add control_listen_fd() + control_client_fds() to the poll set each tick.
 *   - dispatch POLLIN/POLLOUT to control_on_accept / _on_client_readable /
 *     _on_client_writable (clients are addressed BY fd, so mid-loop removal is
 *     safe).
 *   - control_tick() periodically (heartbeat / idle reap).
 *   - control_free() at shutdown.
 */
#ifndef SMARTSPOT_CONTROL_H
#define SMARTSPOT_CONTROL_H

#include <stdbool.h>
#include <stdint.h>

#include "config.h"
#include "engine.h"
#include "audio.h"   /* audio_t — live set_config of audio-thread knobs */
#include "radio.h"

#define CONTROL_MAX_CLIENTS 16

typedef struct control control_t;

/* Create the server. Returns NULL if cfg->control.enabled is false or the
 * listen socket cannot be opened/bound — control is always optional and never
 * fatal. Borrows cfg + eng + audio (must outlive the returned control_t) and
 * installs the engine event callback. `audio` may be NULL (live audio set_config
 * then falls back to restart-required). */
control_t *control_new(const config_t *cfg, engine_t *eng, audio_t *audio);

/* The radio, for who talks from here in its place (remote.h, the commands "remote" and "ptt"): once, right after
 * control_new(). Without it these two are refused. Borrows mgr (it must outlive c). No-op when c is NULL. */
void control_set_radio(control_t *c, radio_mgr_t *mgr);

/* The listening socket fd (poll for POLLIN), or -1 when disabled. */
int control_listen_fd(const control_t *c);

/* Fill fds[] with each live client fd and want_write[i] = true when that client
 * has buffered TX waiting (poll for POLLOUT). Returns the number of entries. */
int control_client_fds(control_t *c, int fds[CONTROL_MAX_CLIENTS],
                       bool want_write[CONTROL_MAX_CLIENTS]);

/* POLLIN fired on the listen fd: accept all pending connections. */
void control_on_accept(control_t *c);

/* POLLIN / POLLOUT fired for a client fd. Addressed by fd (a value copy), so
 * these are no-ops if the client was already removed earlier in the sweep. */
void control_on_client_readable(control_t *c, int fd);
void control_on_client_writable(control_t *c, int fd);

/* Periodic housekeeping: heartbeat / drop idle clients. now_ms is a monotonic
 * millisecond clock (mono_ms()). */
void control_tick(control_t *c, uint64_t now_ms);

/* Broadcast an RX S-meter reading to every client (a "rssi" event) and cache it
 * for the next snapshot. `rssi` is the raw SA818 magnitude (0..255, uncalibrated)
 * or -1 for unknown / squelch-closed. While the engine has the squelch closed it is
 * told as that, whatever is given here. No-op when c is NULL. */
void control_push_rssi(control_t *c, int radio_idx, int rssi, bool cos_open);

/* Send every client the whole state again: slots are other ones now
 * (saved links, apply.h). No-op when c is NULL. */
void control_push_state(control_t *c);

/* How long main.c may sleep for the sake of who looks at the audio meter, listens, or is on the channel from here (remote.h):
 * ms, or -1 when nobody does. */
int control_wait_ms(const control_t *c, uint64_t now_ms);

/* Somebody the setup pages know may start to listen, once and within ten seconds, on a WebSocket here that shows
 * this number (32 characters). false: there is no sound to listen to. Only radioctl.c calls this. */
bool control_ticket(control_t *c, const char *id);

/* The same for a remote session, in which one can talk as well: another ticket, and neither is good for the other.
 * false: this program has none. Only radioctl.c calls this. */
bool control_remote_ticket(control_t *c, const char *id);

/* Does somebody who came in here have the channel just now? No when c is NULL. */
bool control_remote_keyed(const control_t *c);

/* One frame of what the receiver gave for the links, as the engine gets it: for who hears the channel from here. No-op
 * when c is NULL. */
void control_on_radio_rx(control_t *c, const uint8_t *opus, int len);

/* Close every client + the listen socket and free all buffers. */
void control_free(control_t *c);

#endif /* SMARTSPOT_CONTROL_H */
