/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — somebody at a phone or a computer in the place of the radio (docs/REMOTEPTT.md).
 *
 * The hotspot is one half-duplex channel with one talker at a time: somebody on the radio, a link, the hotspot itself,
 * or an operator who came over the network. This is that last one, and what they hear.
 *
 * What an operator says comes in as the Opus that the links are given anyway (16 kHz, mono, 20 ms). It goes in where
 * the receiver's does (engine_on_radio_rx()), so it goes to the selected link as a local over does, and nowhere else: it
 * does not key the transmitter, and neither who is near the hotspot nor another operator hears it from here. For the
 * engine it is a local over: a squelch that is opened and closed here (engine_on_cos()). The receiver is not muted
 * meanwhile, so main.c keeps what it gives out of that over. What an operator hears is what is on the channel: the
 * receiver's own Opus, as the links get it, and what goes to the transmitter, which is what the links and the hotspot
 * itself say, coded here once for all of them.
 *
 * Who is signed in is for control.c to know, and the sockets are its: it opens a session here for who is, and only a
 * session can have the key. The messages are in docs/API.md, section 7.2.
 *
 * The key is taken when the channel is free, and only then: not while the squelch is open, while a link is heard, while
 * the hotspot speaks or has something to say, and not while another operator has it. The radio comes first: when its
 * squelch opens, the operator is off. A key that brings no audio is let go after REMOTE_QUIET_MS, whatever became of
 * the phone, and any key after REMOTE_TALK_MS. It confirms no power action (docs/REMOTEPTT.md, section 7).
 *
 * All of it runs on main.c's thread: no thread of its own, and no lock. */
#ifndef SMARTSPOT_REMOTE_H
#define SMARTSPOT_REMOTE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "audio.h"
#include "config.h"
#include "engine.h"
#include "radio.h"

#define REMOTE_MAX      4                   /* sessions at once                                           */
#define REMOTE_QUIET_MS 2000                /* a key without a sign of life for so long is let go          */
#define REMOTE_TALK_MS  (5 * 60 * 1000)     /* ... and one that is down for so long                       */
#define REMOTE_AHEAD    100                 /* frames on their way to somebody who has not said to have them */

/* The binary frames: docs/REMOTEPTT.md, section 4. All numbers are little-endian. */
#define REMOTE_MAGIC     0xA7
#define REMOTE_TX_AUDIO  0x04               /* from the operator: header, length, Opus                    */
#define REMOTE_KEEPALIVE 0x06               /* ... header: still there, and nothing to say just now       */
#define REMOTE_RX_AUDIO  0x84               /* to the operator: header, length, Opus                      */
#define REMOTE_HEAD      8                  /* bytes: magic, op, radio, flags, number (2), session (2)    */
enum { REMOTE_RF = 1, REMOTE_NET = 2, REMOTE_REMOTE = 4 };      /* flags: whose sound it is; 0: the hotspot's own */

typedef struct remote remote_t;

/* How a session is told something: by its number, on the WebSocket it was opened on. */
typedef struct {
    void *to;
    void (*text)(void *to, uint16_t session, const char *json);
    void (*binary)(void *to, uint16_t session, const uint8_t *frame, size_t len);
} remote_out_t;

/* Borrows all of them. NULL: no memory. Everything below takes a NULL remote_t: then there is nobody. */
remote_t *remote_new(const config_t *cfg, engine_t *eng, radio_mgr_t *mgr, const remote_out_t *out);
void      remote_free(remote_t *r);         /* a key that is down is let go */

/* A session for somebody who is signed in; hear: with the sound of the channel. Its number, or 0: REMOTE_MAX are open. */
uint16_t    remote_open(remote_t *r, bool hear);
/* It is over, and its key with it. */
void        remote_close(remote_t *r, uint16_t session);
/* The key goes down or up. NULL: so it is; else why it could not go down. After an up nothing more is taken, and the over
 * ends with the next remote_tick(). */
const char *remote_ptt(remote_t *r, uint16_t session, bool down);
/* A binary frame came on the WebSocket of this session. What is not one of the above, is not of this session, or comes
 * while it has not the key, is nothing. */
void        remote_frame(remote_t *r, uint16_t session, const uint8_t *frame, size_t len);
/* The operator has frame `number` and all before it. */
void        remote_heard(remote_t *r, uint16_t session, uint16_t number);

/* Has an operator the channel? */
bool remote_keyed(const remote_t *r);

/* What the receiver gave for the links, as main.c gives it to the engine. */
void remote_rx(remote_t *r, const uint8_t *opus, int len);
/* What goes to the transmitter: does anybody want it, and one period of it (audio_tap_t). late: it is not of now. */
bool remote_taps(const remote_t *r);
void remote_tap(remote_t *r, const audio_tap_t *t, bool late);

/* Tell every session who has the channel, if that is not what it was told last. */
void remote_look(remote_t *r);
/* Every turn of the main loop, after the periods that were there. */
void remote_tick(remote_t *r, uint64_t now_ms);
/* How long the main loop may sleep: ms, or -1 when nobody needs it. */
int  remote_wait_ms(const remote_t *r);

#endif /* SMARTSPOT_REMOTE_H */
