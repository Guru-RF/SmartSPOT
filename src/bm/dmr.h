/*
 * dmr.h — DMR frame (burst) layer: pack/unpack AMBE voice frames into the
 * 264-bit (33-byte) DMR burst that travels in a DMRD packet.
 *
 * A DMR voice burst carries three 72-bit AMBE frames around a 48-bit middle
 * field (sync on burst A, embedded signalling on B-F):
 *
 *   bits   0..71   AMBE frame 0
 *   bits  72..107  AMBE frame 1 (first 36 bits)
 *   bits 108..155  SYNC / embedded signalling (48 bits)
 *   bits 156..191  AMBE frame 1 (last 36 bits)
 *   bits 192..263  AMBE frame 2
 */
#ifndef SVXBRIDGE_DMR_H
#define SVXBRIDGE_DMR_H

#include <stdbool.h>
#include <stdint.h>

#define DMR_FRAME_BYTES    33 /* one 264-bit burst                 */
#define DMR_AMBE_BYTES      9 /* one 72-bit AMBE frame             */
#define DMR_AMBE_PER_BURST  3

/* BS-sourced sync patterns (7-byte, half-byte aligned to OR into a burst). */
extern const uint8_t DMR_BS_AUDIO_SYNC[7];
extern const uint8_t DMR_BS_DATA_SYNC[7];

/* Extract the three AMBE frames from a voice burst. */
void dmr_extract_ambe(const uint8_t burst[DMR_FRAME_BYTES],
		      uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES]);

/* Pack three AMBE frames into a voice burst (middle 48 bits left zeroed). */
void dmr_pack_ambe(const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
		   uint8_t burst[DMR_FRAME_BYTES]);

/* Overlay a 48-bit sync/EMB pattern (7-byte aligned form) into the burst. */
void dmr_insert_sync(uint8_t burst[DMR_FRAME_BYTES], const uint8_t sync7[7]);

/* Read the 7-byte (half-byte aligned) middle field back out of a burst. */
void dmr_extract_sync(const uint8_t burst[DMR_FRAME_BYTES], uint8_t sync7[7]);

/* Generic MSB-first bit access over a byte buffer. */
uint8_t dmr_get_bit(const uint8_t *p, unsigned bit);
void    dmr_set_bit(uint8_t *p, unsigned bit, uint8_t v);

/* ---- TX burst builders (dmrtx.c) ------------------------------------- */

/* Voice LC header / terminator data bursts. priv!=0 => private (unit) call. */
void dmr_build_lc_header(uint32_t src, uint32_t dst, int priv, uint8_t burst[DMR_FRAME_BYTES]);
void dmr_build_terminator(uint32_t src, uint32_t dst, int priv, uint8_t burst[DMR_FRAME_BYTES]);

/* Voice burst: pack 3 AMBE frames; is_sync!=0 inserts the voice sync (burst A). */
void dmr_build_voice(const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
		     int is_sync, uint8_t burst[DMR_FRAME_BYTES]);

/*
 * Embedded-LC + Talker Alias encoder. Carries the group LC (late entry) and,
 * if a callsign is given, a DMR Talker Alias in bursts B-E, so receivers/BM
 * show the operator. Alternates LC/TA per superframe.
 */
typedef struct {
	bool         raw_lc[128]; /* encoded group voice LC block */
	bool         raw_ta[128]; /* encoded Talker Alias header block */
	const bool  *cur;         /* block in use for the current superframe */
	int          has_ta;
	int          block;       /* toggles LC <-> TA each superframe */
} dmr_emb_t;

/* Prepare the LC (and TA from callsign, may be "") blocks for a stream. */
void dmr_emb_init(dmr_emb_t *e, uint32_t src, uint32_t dst, int priv, const char *callsign);

/* Build voice burst for vseq 0-5 with embedded signalling (A=sync, B-E=LC/TA
 * fragments, F=null). cc = color code. */
void dmr_emb_build_voice(dmr_emb_t *e, int vseq, uint8_t cc,
			 const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
			 uint8_t burst[DMR_FRAME_BYTES]);

/* Encode->decode round-trip check of a voice LC header. 0 = pass. */
int dmr_tx_selftest(void);

/* ---- RX: embedded signalling of received voice bursts (dmr.c) -------- */
/*
 * Bursts B-E of a voice superframe carry, around their middle, an EMB
 * (colour code, PI, LCSS) and one 32-bit fragment of a 72-bit embedded LC
 * protected by BPTC(128,72). That LC is the group/unit voice LC (FLCO 0/3:
 * source and destination, for late entry) or a Talker Alias header (FLCO 4)
 * or block 1-3 (FLCO 5-7). dmr_emb_rx_burst() collects the four fragments of
 * one superframe, checks every layer and assembles the alias. All input is
 * treated as hostile: nothing is read or written out of bounds, whatever the
 * burst, vseq or frame type. No allocation and no global state: one
 * dmr_emb_rx_t per stream (thread-compatible).
 */
#define DMR_TA_TEXT_MAX 112 /* bytes incl. NUL: enough for 31 chars as UTF-8 */

#define DMR_EMB_LC 0x01 /* this burst completed a valid group/unit LC: r->lc     */
#define DMR_EMB_TA 0x02 /* this burst completed a new valid Talker Alias: ta_out */

typedef struct {
	uint8_t  flco; /* 0 = group voice (dst is a talkgroup), 3 = unit to unit */
	uint8_t  fid;  /* feature set id; 0 = standard (any value is passed on)  */
	uint8_t  opts; /* service options                                         */
	uint32_t dst;  /* 24-bit destination                                      */
	uint32_t src;  /* 24-bit source                                           */
} dmr_emb_lc_t;

/* Receive state of ONE stream. Plain data; all-zero is the start state. */
typedef struct {
	/* results, for the caller to read */
	dmr_emb_lc_t lc;                  /* last valid group/unit LC, if lc_valid  */
	bool         lc_valid;
	char         ta[DMR_TA_TEXT_MAX]; /* last Talker Alias returned; "" = none  */
	/* internal */
	uint8_t      raw[16];       /* fragments received so far (128 bits)     */
	uint8_t      nfrag;         /* how many: 0-3 (0 = none pending)         */
	uint8_t      cc;            /* colour code of the first fragment        */
	uint8_t      ta_have;       /* bit 0 = header, bit k = block k held     */
	uint8_t      ta_part[4][7]; /* LC bytes 2-8 of the header, blocks 1-3   */
} dmr_emb_rx_t;

/* Start of a new stream (a new stream id): forget fragments, LC and alias. */
void dmr_emb_rx_reset(dmr_emb_rx_t *r);

/*
 * One received DMRD frame of the stream, in arrival order: its burst, vseq
 * (DMRD byte 15 low nibble: 0-5 = A-F) and frame type (byte 15 bits 4-5:
 * 0 voice, 1 voice sync, 2 data sync). Pass every frame of the stream, data
 * sync included (it discards a partly collected LC). Returns a bit set:
 *   DMR_EMB_TA: this burst completed a valid Talker Alias that differs from
 *     the last one returned for this stream. It is copied, NUL-terminated
 *     UTF-8 plain text (not escaped), into ta_out if that is not NULL, and
 *     into r->ta. ta_out is not written otherwise.
 *   DMR_EMB_LC: this burst completed a valid embedded group/unit LC (FLCO 0
 *     or 3), now in r->lc — every time one completes, changed or not.
 */
int dmr_emb_rx_burst(dmr_emb_rx_t *r, const uint8_t burst[DMR_FRAME_BYTES],
		     int vseq, int frame_type, char ta_out[DMR_TA_TEXT_MAX]);

/*
 * Decode the EMB (QR(16,7,6): colour code, PI, LCSS) of voice burst B-F.
 * Corrects up to 2 bit errors. Returns how many it corrected (0-2), or -1 if
 * the field is no code word within distance 2. Out pointers may be NULL.
 */
int dmr_emb_field_decode(const uint8_t burst[DMR_FRAME_BYTES],
			 uint8_t *cc, uint8_t *pi, uint8_t *lcss);

#endif /* SVXBRIDGE_DMR_H */
