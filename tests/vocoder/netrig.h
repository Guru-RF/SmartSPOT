/* netrig.h — what the worker-level tests share: fake network peers on
 * 127.0.0.1 (a BrandMeister master, a DCS reflector, a YSF reflector) and a
 * "rig" that runs one backend against its peer with an Opus encoder standing
 * in for the radio side.
 *
 * Real protocol framing, built and parsed by the daemon's own code; no real
 * network, reflector, stick or radio.
 */
#ifndef SMARTSPOT_TEST_NETRIG_H
#define SMARTSPOT_TEST_NETRIG_H

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>

#include "bm/ambe_shared.h"
#include "config.h"
#include "opus_codec.h"
#include "vocoder/vocoder_plugin.h"

#ifdef T_BASELINE
typedef ambe_shared_t *voc_t;      /* the tree this change set started from */
#else
#include "vocoder/vocoder.h"
typedef vocoder_t *voc_t;
#endif

#define C_A2 SSV_CODEC_AMBE2_3600X2450
#define C_DS SSV_CODEC_AMBE_3600X2400
#define BM_TG 91u                  /* the talkgroup the fake master carries */

extern config_t netrig_cfg;        /* defaults; audio and backend settings come from here */
void netrig_init(void);

/* Makes the voice frames the fake peers send: one frame of `codec` with the
 * given pitch period (samples at 8 kHz). Default: the toy fixture's frames. */
extern void (*netrig_frame)(int codec, int period, uint8_t frame[9]);

typedef struct peer peer_t;
typedef struct { int hdr, term, voice_pkts, frames, undecodable, ready; } seen_t;
seen_t peer_seen(peer_t *p);
/* Copy the AMBE frames the peer has received so far (in order) into `out`;
 * returns how many there are in total. */
int peer_frames(peer_t *p, uint8_t (*out)[9], int cap);
/* BrandMeister: one DMRD packet the fake master relays, of stream sid from src to BM_TG. flags: byte 15 (slot, call type,
 * frame type, data type or voice sequence); burst: its 33 bytes. */
void netrig_bm_dmrd(peer_t *p, uint8_t seq, uint8_t flags, uint32_t src, uint32_t sid, const uint8_t burst[33]);

typedef struct {
	const char *name;       /* log prefix of the backend      */
	int codec;              /* SSV_CODEC_*                    */
	int per_pkt;            /* AMBE frames per network packet */
	int has_header;         /* sends a separate header packet */
	void (*peer_on)(peer_t *, const uint8_t *, int);
	void *(*start)(voc_t v, int port);
	void (*stop)(void *w);
	bool (*connected)(void *w);
	int  (*send)(void *w, const uint8_t *opus, int len);
	void (*tx_stop)(void *w);
	int  (*rx_pop)(void *w, uint8_t *out, int cap);
	void (*events)(void *w, int *starts, int *stops);
	void (*inject)(peer_t *p, int period, int n_frames, void (*between)(void *), void *arg);
} net_t;

extern const net_t NET_BM, NET_DS, NET_YS;

typedef struct {
	const net_t *net;
	peer_t *peer;
	void *w;
	opus_chan_t *mic;       /* our "radio receiver": makes the Opus the engine would hand over */
	opus_chan_t *spk;       /* our "radio transmitter": decodes what the backend plays */
	int16_t heard[16000 * 4];
	int n_heard;
	unsigned ph;
} rig_t;

/* Start the backend against a fresh peer and wait until it is linked. 0 = up. */
int  rig_up(rig_t *r, const net_t *net, voc_t v);
void rig_down(rig_t *r);
/* Collect whatever audio the backend has decoded for the radio (arg = rig_t*). */
void rig_listen(void *arg);
/* Hand the backend `n` 20 ms frames of a 200 Hz tone, as the engine would.
 * Returns how many it accepted. With `insist`, a full queue is retried. */
int  rig_talk(rig_t *r, int n, int insist);

/* What the peer received between two frame indices: frames that are valid for
 * the codec, frames that are not, toy frames at the talked pitch, makers' tags. */
typedef struct { int valid, invalid, pitched, tag_plugin, tag_stick, silence_const; } tally_t;
tally_t tally(rig_t *r, int from, int to);

#endif
