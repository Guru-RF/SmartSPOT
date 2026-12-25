/*
 * dcs.h — D-STAR "DCS" reflector protocol client (UDP, port 30051).
 *
 * Implements the gateway side of the DCS protocol used by DCS reflectors and by
 * XLX reflectors (which accept DCS). Verified against LX3JL/xlxd (cdcsprotocol)
 * and g4klx/ircDDBGateway (ConnectData / PollData / AMBEData):
 *
 *   link:   C->R 519-byte connect ([8]=local module, [9]=target module)
 *           R->C 14-byte "...ACK" (linked) or "...NAK" (refused)
 *   keep:   C->R 17-byte poll every 5 s ; R->C 22-byte poll (any rx resets the
 *           60 s inactivity timer)
 *   voice:  100-byte DV frame ("0001" magic; RF header + AMBE + slow-data)
 *   close:  C->R 19-byte unlink ([9]=space)
 *
 * Ported from SvxLink-Bridge (dstar/src/dstar/dcs.c); the config-file loader is
 * dropped — SmartSPOT fills dcs_config_t from its own [dstar] config block.
 */
#ifndef SMARTSPOT_DCS_H
#define SMARTSPOT_DCS_H

#include <stddef.h>
#include <stdint.h>

#include "dstar_frame.h"

#define DCS_FRAME_LEN 100 /* a DCS voice/data datagram */
#define DCS_PORT      30051

typedef struct {
	char local_call[16];  /* our node base callsign, e.g. "N0CALL"     */
	char local_module;    /* our local module letter (RPT1), e.g. 'B'  */
	char refl_call[16];   /* reflector callsign, e.g. "XLX011"/"DCS011" */
	char refl_module;     /* target reflector module, e.g. 'B'         */
	char host[128];       /* reflector host or IP                      */
	int  port;            /* UDP port (default 30051)                  */
} dcs_config_t;

typedef enum {
	DCS_NONE = 0, /* nothing within the timeout            */
	DCS_ACK,      /* link accepted                         */
	DCS_NAK,      /* link refused                          */
	DCS_POLL,     /* reflector keepalive                   */
	DCS_DATA,     /* 100-byte DV frame copied to caller    */
	DCS_OTHER,
	DCS_ERR,
} dcs_event_t;

typedef struct dcs dcs_t;

/* Create a client + UDP socket and resolve the reflector. NULL on failure. */
dcs_t *dcs_open(const dcs_config_t *cfg);
void   dcs_close(dcs_t *h);

/* Send the 519-byte link request and wait (up to ~6 s) for ACK. 0 ok, <0 fail. */
int dcs_link(dcs_t *h);

/* Send the 19-byte unlink. */
int dcs_unlink(dcs_t *h);

/* Send a 17-byte keepalive poll; call about every 5 s. */
int dcs_poll(dcs_t *h);

/* Wait up to timeout_ms for one datagram and classify it. For DCS_DATA the raw
 * 100-byte frame is copied into `frame` (cap bytes) and *flen set. */
dcs_event_t dcs_recv(dcs_t *h, int timeout_ms, uint8_t *frame, size_t cap, size_t *flen);

/*
 * Build and send one 100-byte DV frame.
 *   header41: the 41-byte D-STAR RF header (only its first 39 bytes are sent)
 *   stream_id: per-transmission id (little-endian on the wire)
 *   seq: frame counter; only seq % 21 goes on the wire (0 => sync frame)
 *   last: non-zero marks the final frame (sets the 0x40 bit; forces 55 55 55)
 *   ambe9 / slow3: the 9 voice + 3 slow-data bytes for this frame
 */
int dcs_send_dv(dcs_t *h, const uint8_t header41[DSTAR_HEADER_BYTES],
		uint16_t stream_id, int seq, int last,
		const uint8_t ambe9[DSTAR_AMBE_BYTES],
		const uint8_t slow3[DSTAR_DVDATA_BYTES]);

/* Accessors for a received 100-byte DV frame. */
uint16_t       dcs_frame_streamid(const uint8_t *f); /* [43..44] little-endian */
int            dcs_frame_seq(const uint8_t *f);      /* [45] & 0x3F            */
int            dcs_frame_is_last(const uint8_t *f);  /* [45] & 0x40            */
const uint8_t *dcs_frame_ambe(const uint8_t *f);     /* &f[46], 9 bytes        */
void           dcs_frame_mycall(const uint8_t *f, char out[9]); /* MY1, NUL-term */

#endif /* SMARTSPOT_DCS_H */
