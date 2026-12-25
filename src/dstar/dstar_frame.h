/*
 * dstar_frame.h — D-STAR digital-voice (DV) framing, protocol-agnostic.
 *
 * A D-STAR transmission is an RF header (flags + 5 callsigns + CRC) followed by
 * a stream of 20 ms voice frames. Each voice frame is 9 bytes of AMBE plus 3
 * bytes of "slow data". Frame sequence numbers cycle 0..20; on frame 0 of each
 * cycle the 3 slow-data bytes carry a raw sync pattern, otherwise they carry a
 * scrambled slow-data byte-stream (text message / header / GPS / filler).
 *
 * This module builds the header (with its CRC) and the per-frame slow-data, and
 * exposes the canonical silence/sync/filler constants. The network wire framing
 * (DCS 100-byte packet, etc.) lives in the transport layer (dcs.c). The 9 AMBE
 * bytes come straight from the vocoder — D-STAR applies no extra interleave to
 * them at the network layer.
 *
 * Ported verbatim from SvxLink-Bridge (dstar/src/dstar/dstar.c) — renamed to
 * dstar_frame.* so it does not clash with the SmartSPOT D-STAR backend. The
 * byte patterns, the header layout and the slow-data format are those of
 * MMDVMHost; dstar_frame.c names its files and carries their notice.
 */
#ifndef SMARTSPOT_DSTAR_FRAME_H
#define SMARTSPOT_DSTAR_FRAME_H

#include <stddef.h>
#include <stdint.h>

#define DSTAR_HEADER_BYTES  41 /* flags(3)+RPT2(8)+RPT1(8)+UR(8)+MY1(8)+MY2(4)+CRC(2) */
#define DSTAR_AMBE_BYTES     9 /* one 72-bit AMBE voice frame */
#define DSTAR_DVDATA_BYTES   3 /* slow-data per voice frame   */
#define DSTAR_CALL_BYTES     8 /* a D-STAR callsign field     */
#define DSTAR_SUFFIX_BYTES   4 /* the MY2 suffix field        */
#define DSTAR_FRAMES_PER_CYCLE 21

/* Canonical D-STAR byte patterns (MMDVMHost DStarDefines.h, see dstar_frame.c). */
extern const uint8_t DSTAR_NULL_AMBE[DSTAR_AMBE_BYTES];    /* silence/comfort-noise voice */
extern const uint8_t DSTAR_SYNC_DATA[DSTAR_DVDATA_BYTES];  /* 55 2D 16 — frame-0 sync (raw) */
extern const uint8_t DSTAR_NULL_SLOWDATA[DSTAR_DVDATA_BYTES]; /* 16 29 F5 — scrambled 'fff' filler */
extern const uint8_t DSTAR_END_SLOWDATA[DSTAR_DVDATA_BYTES];  /* 55 55 55 — last-frame slow-data */

/*
 * Format a base callsign (e.g. "N0CALL") into an 8-char, space-padded field.
 * If `module` is non-zero it is placed in the 8th position (index 7), so
 * "N0CALL" + 'B' -> "N0CALL B". Output is NOT NUL-terminated (exactly 8 bytes).
 */
void dstar_callsign(char out[DSTAR_CALL_BYTES], const char *base, char module);

/*
 * CRC-16/X-25 over `len` bytes (poly 0x1021, init 0xFFFF, reflected in/out,
 * final XOR 0xFFFF) — the D-STAR header CRC. Returned host-side; callers append
 * it low-byte-first.
 */
uint16_t dstar_header_crc(const uint8_t *data, size_t len);

/*
 * Build a 41-byte D-STAR RF header. Callsign args are 8-byte (MY2 is 4-byte)
 * space-padded fields as produced by dstar_callsign(). The CRC over bytes
 * [0..38] is written little-endian into [39..40].
 */
void dstar_build_header(uint8_t out[DSTAR_HEADER_BYTES],
			uint8_t flag1, uint8_t flag2, uint8_t flag3,
			const char rpt2[DSTAR_CALL_BYTES],
			const char rpt1[DSTAR_CALL_BYTES],
			const char ur[DSTAR_CALL_BYTES],
			const char my1[DSTAR_CALL_BYTES],
			const char my2[DSTAR_SUFFIX_BYTES]);

/* Slow-data text encoder: holds a 20-char message as a D-STAR text block. */
typedef struct {
	uint8_t blk[24]; /* unscrambled: 4 segments of [0x40|seg][5 chars] */
	int     have_text;
} dstar_slow_t;

/* Prepare the text block from `text` (NULL/"" -> filler only). */
void dstar_slow_init(dstar_slow_t *s, const char *text);

/*
 * Emit the 3 slow-data bytes for frame `seq`. seq%21==0 -> raw sync pattern;
 * the first 8 data frames of each cycle carry the scrambled 24-byte text block,
 * the remainder carry scrambled filler.
 */
void dstar_slow_frame(const dstar_slow_t *s, int seq, uint8_t out[DSTAR_DVDATA_BYTES]);

/* Self-test: CRC test vector + header round-trip + scramble/sync constants. 0=ok. */
int dstar_selftest(void);

#endif /* SMARTSPOT_DSTAR_FRAME_H */
