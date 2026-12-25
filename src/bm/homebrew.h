/*
 * homebrew.h — BrandMeister "Homebrew / MMDVM" DMR protocol client.
 *
 * Implements the repeater side of the protocol: UDP login handshake
 * (RPTL -> salt -> RPTK SHA256 -> RPTC config -> RPTPING/MSTPONG keepalive)
 * and DMRD voice/data frame send/receive. Verified against HBlink3 hblink.py.
 */
#ifndef SVXBRIDGE_HOMEBREW_H
#define SVXBRIDGE_HOMEBREW_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* DMRD packet is 55 bytes (53 + optional 2-byte BER/RSSI we don't send). */
#define HB_DMRD_LEN 55

typedef struct {
	char     callsign[16];
	uint32_t id;            /* DMR / repeater ID, e.g. 1234567 */
	char     passphrase[64];
	char     master_host[128];
	int      master_port;   /* BrandMeister: 62031 */

	/* RPTC config record (cosmetic for a network bridge, but must be present). */
	char     rx_freq[16];   /* "438800000" (Hz) */
	char     tx_freq[16];
	int      power;         /* 0..99 */
	int      color_code;    /* 0..15 */
	char     latitude[16];  /* "+50.9000"  */
	char     longitude[16]; /* "+004.2400" */
	int      height;        /* metres */
	char     location[32];
	char     description[32];
	char     url[64];
	int      slots;         /* 1=TS1, 2=TS2, 3/4=both/simplex */

	/* Software/package identity. BrandMeister REJECTS configs whose package id
	 * is not a recognized client, so these must look like an MMDVM client. */
	char     software_id[48];
	char     package_id[48];
} hb_config_t;

typedef enum {
	HB_NONE = 0, /* timeout / nothing */
	HB_PONG,     /* MSTPONG keepalive reply */
	HB_DMRD,     /* a DMR voice/data frame (copied to caller buffer) */
	HB_ACK,      /* RPTACK */
	HB_NAK,      /* MSTNAK — master rejected/closed us */
	HB_CLOSE,    /* MSTCL — master closing */
	HB_OTHER,
	HB_ERR,
} hb_event_t;

typedef struct hb hb_t;

/* Create a client + UDP socket and resolve the master. NULL on failure. */
hb_t *hb_open(const hb_config_t *cfg);
void  hb_close(hb_t *h);

/* Load a key=value config file into cfg (with sane defaults). 0 ok, <0 error. */
int hb_load_config(const char *path, hb_config_t *cfg);

/* Run the full login handshake. Returns 0 when connected, <0 on failure. */
int hb_login(hb_t *h);

/* Send an RPTO options string (e.g. "TS2_1=91;") to set static talkgroups. */
int hb_set_options(hb_t *h, const char *options);

/* Send RPTPING; call about every 5 s. */
int hb_ping(hb_t *h);

/* Politely disconnect (RPTCL). */
int hb_disconnect(hb_t *h);

/*
 * Wait up to timeout_ms for one datagram and classify it. For HB_DMRD the raw
 * frame is copied into `dmrd` (cap bytes) and *dmrd_len set.
 */
hb_event_t hb_recv(hb_t *h, int timeout_ms, uint8_t *dmrd, size_t cap, size_t *dmrd_len);

/* Send a DMRD frame (the 53/55-byte packet built by the framing layer). */
int hb_send_dmrd(hb_t *h, const uint8_t *frame, size_t len);

/*
 * Build and send one DMRD frame wrapping a 33-byte burst.
 *   frame_type: 0=voice, 1=voice-sync (burst A), 2=data-sync (LC hdr/term)
 *   dtype_vseq: voice sequence 0-5, or data type (1=hdr, 2=term)
 *   slot: 1 or 2; call is treated as a group call.
 */
int hb_send_voice(hb_t *h, uint8_t seq, uint32_t src, uint32_t dst, int slot,
		  int priv, int frame_type, int dtype_vseq, uint32_t stream_id,
		  const uint8_t *burst33);

/* Helpers to decode DMRD header fields from a received frame. */
uint32_t hb_dmrd_src(const uint8_t *f);
uint32_t hb_dmrd_dst(const uint8_t *f);
int      hb_dmrd_slot(const uint8_t *f);       /* 1 or 2 */
int      hb_dmrd_frame_type(const uint8_t *f); /* 0 voice, 1 voice-sync, 2 data-sync */

#endif /* SVXBRIDGE_HOMEBREW_H */
