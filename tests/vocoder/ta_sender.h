/* ta_sender.h — DMR embedded signalling as a sender lays it out, written for the tests from the ETSI rules (the rules are
 * in test_ta.c's head): the BPTC(128,72) code word of an LC and its four fragments in bursts B-E, the EMB around them, and
 * the Talker Alias header and blocks. test_ta.c holds the receiver (src/bm/dmr.c) to it against hostile input,
 * test_workers.c the BrandMeister worker end to end. Not dmrtx.c's encoder: a second, independent one. Test-only. */
#ifndef TA_SENDER_H
#define TA_SENDER_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "../../src/bm/dmr.h"


static inline int bit_get(const uint8_t *p, unsigned i)
{
	return (p[i / 8] >> (7 - i % 8)) & 1;
}

static inline void bit_put(uint8_t *p, unsigned i, int v)
{
	uint8_t m = (uint8_t)(0x80u >> (i % 8));
	if (v)
		p[i / 8] |= m;
	else
		p[i / 8] &= (uint8_t)~m;
}

/* Where things sit in a voice burst (bit numbers, MSB first): the 48-bit
 * middle field, bits 108-155 = EMB bits 0-7 | 32-bit fragment | EMB bits 8-15. */
#define EMB_BIT(i)  ((unsigned)((i) < 8 ? 108 + (i) : 148 + (i) - 8))
#define FRAG_BIT(i) (116u + (unsigned)(i))

/* ---- test-side encoder ----------------------------------------------------- */

/* QR(16,7,6) code word of every 7-bit EMB value CC(4)|PI(1)|LCSS(2): the
 * standard table (ETSI TS 102 361-1 B.3.2). */
static const uint16_t QR1676[128] = {
	0x0000, 0x0273, 0x04E5, 0x0696, 0x09C9, 0x0BBA, 0x0D2C, 0x0F5F, 0x11E2, 0x1391, 0x1507, 0x1774,
	0x182B, 0x1A58, 0x1CCE, 0x1EBD, 0x21B7, 0x23C4, 0x2552, 0x2721, 0x287E, 0x2A0D, 0x2C9B, 0x2EE8,
	0x3055, 0x3226, 0x34B0, 0x36C3, 0x399C, 0x3BEF, 0x3D79, 0x3F0A, 0x411E, 0x436D, 0x45FB, 0x4788,
	0x48D7, 0x4AA4, 0x4C32, 0x4E41, 0x50FC, 0x528F, 0x5419, 0x566A, 0x5935, 0x5B46, 0x5DD0, 0x5FA3,
	0x60A9, 0x62DA, 0x644C, 0x663F, 0x6960, 0x6B13, 0x6D85, 0x6FF6, 0x714B, 0x7338, 0x75AE, 0x77DD,
	0x7882, 0x7AF1, 0x7C67, 0x7E14, 0x804F, 0x823C, 0x84AA, 0x86D9, 0x8986, 0x8BF5, 0x8D63, 0x8F10,
	0x91AD, 0x93DE, 0x9548, 0x973B, 0x9864, 0x9A17, 0x9C81, 0x9EF2, 0xA1F8, 0xA38B, 0xA51D, 0xA76E,
	0xA831, 0xAA42, 0xACD4, 0xAEA7, 0xB01A, 0xB269, 0xB4FF, 0xB68C, 0xB9D3, 0xBBA0, 0xBD36, 0xBF45,
	0xC151, 0xC322, 0xC5B4, 0xC7C7, 0xC898, 0xCAEB, 0xCC7D, 0xCE0E, 0xD0B3, 0xD2C0, 0xD456, 0xD625,
	0xD97A, 0xDB09, 0xDD9F, 0xDFEC, 0xE0E6, 0xE295, 0xE403, 0xE670, 0xE92F, 0xEB5C, 0xEDCA, 0xEFB9,
	0xF104, 0xF377, 0xF5E1, 0xF792, 0xF8CD, 0xFABE, 0xFC28, 0xFE5B,
};

/* Hamming(16,11,4): the data columns (0-10) that each parity column 11-15 covers. */
static const uint8_t HAM_COLS[5][7] = {
	{ 0, 1, 2, 3, 5, 7, 8 },
	{ 1, 2, 3, 4, 6, 8, 9 },
	{ 2, 3, 4, 5, 7, 9, 10 },
	{ 0, 1, 2, 4, 6, 7, 10 },
	{ 0, 2, 5, 6, 8, 9, 10 },
};

/* 9 LC bytes -> the 128 bits in the order they are sent (raw[i] is 0/1).
 * cs_force < 0: the right checksum; otherwise that 5-bit value instead. */
static inline void enc_bptc(const uint8_t lc[9], int cs_force, uint8_t raw[128])
{
	uint8_t m[8][16];
	memset(m, 0, sizeof m);
	unsigned sum = 0;
	for (int i = 0; i < 9; i++)
		sum += lc[i];
	unsigned cs = cs_force < 0 ? sum % 31 : (unsigned)cs_force & 31;

	unsigned k = 0;
	for (int r = 0; r < 7; r++) {
		int n = r < 2 ? 11 : 10;
		for (int c = 0; c < n; c++)
			m[r][c] = (uint8_t)bit_get(lc, k++);
		if (r >= 2)
			m[r][10] = (uint8_t)((cs >> (6 - r)) & 1); /* row 2 = MSB .. row 6 = LSB */
		for (int j = 0; j < 5; j++) {
			uint8_t p = 0;
			for (int t = 0; t < 7; t++)
				p ^= m[r][HAM_COLS[j][t]];
			m[r][11 + j] = p;
		}
	}
	for (int c = 0; c < 16; c++) {
		uint8_t p = 0;
		for (int r = 0; r < 7; r++)
			p ^= m[r][c];
		m[7][c] = p;
	}
	for (int c = 0; c < 16; c++) /* sent column by column */
		for (int r = 0; r < 8; r++)
			raw[8 * c + r] = m[r][c];
}

static inline void enc_emb(uint8_t b[DMR_FRAME_BYTES], int cc, int pi, int lcss)
{
	unsigned w = QR1676[((cc & 15) << 3) | ((pi & 1) << 2) | (lcss & 3)];
	for (int i = 0; i < 16; i++)
		bit_put(b, EMB_BIT(i), (int)((w >> (15 - i)) & 1));
}

static inline void lc_bytes(uint8_t lc[9], int b0, int fid, int opts, uint32_t dst, uint32_t src)
{
	lc[0] = (uint8_t)b0; /* PF | R | FLCO */
	lc[1] = (uint8_t)fid;
	lc[2] = (uint8_t)opts;
	lc[3] = (uint8_t)(dst >> 16);
	lc[4] = (uint8_t)(dst >> 8);
	lc[5] = (uint8_t)dst;
	lc[6] = (uint8_t)(src >> 16);
	lc[7] = (uint8_t)(src >> 8);
	lc[8] = (uint8_t)src;
}

/* ---- Talker Alias as a sender lays it out ---------------------------------- */

/* A Talker Alias occupies 28 bytes: LC bytes 2-8 of the header (FLCO 4), then
 * of blocks 1-3 (FLCO 5-7). Byte 0 = format(2) | length(5) | one data bit. */
enum { TA_7BIT = 0, TA_ISO = 1, TA_UTF8 = 2, TA_UTF16 = 3 };

/* 7-bit: n characters of 7 bits, the first starting at the last bit of byte 0. */
static inline void ta_7bit_n(uint8_t a[28], int len, const uint8_t *ch, int n)
{
	memset(a, 0, 28);
	a[0] = (uint8_t)((TA_7BIT << 6) | ((len & 31) << 1));
	unsigned bit = 7;
	for (int i = 0; i < n && i < 31; i++)
		for (int k = 6; k >= 0; k--)
			bit_put(a, bit++, (ch[i] >> k) & 1);
}

static inline void ta_7bit(uint8_t a[28], int len, const char *s)
{
	ta_7bit_n(a, len, (const uint8_t *)s, (int)strlen(s));
}

/* 8- and 16-bit formats: the data starts at byte 1 (byte 0's last bit is spare). */
static inline void ta_bytes(uint8_t a[28], int fmt, int len, const void *d, size_t n)
{
	memset(a, 0, 28);
	a[0] = (uint8_t)((fmt << 6) | ((len & 31) << 1));
	memcpy(a + 1, d, n > 27 ? 27 : n);
}

static inline void ta_utf16(uint8_t a[28], int len, const uint16_t *u, int n)
{
	uint8_t d[27];
	memset(d, 0, sizeof d);
	for (int i = 0; i < n && 2 * i + 1 < 27; i++) {
		d[2 * i] = (uint8_t)(u[i] >> 8);
		d[2 * i + 1] = (uint8_t)u[i];
	}
	ta_bytes(a, TA_UTF16, len, d, sizeof d);
}

/* The LC of one part: 0 = header, 1-3 = blocks. */
static inline void ta_lc(uint8_t lc[9], const uint8_t a[28], int part, int fid)
{
	lc[0] = (uint8_t)(4 + part); /* PF 0, R 0, FLCO 4-7 */
	lc[1] = (uint8_t)fid;
	memcpy(lc + 2, a + 7 * part, 7);
}

/* Blocks after the header that an alias fills: it needs 7 bits (7-bit; its
 * first character starts at bit 7) or 8 bits (8- and 16-bit formats) of byte 2,
 * then 7, 8 or 16 bits per character; every part holds 56 bits. */
static inline int blocks_needed(int fmt, int len)
{
	int bits = fmt == TA_7BIT ? 7 + 7 * len : fmt == TA_UTF16 ? 8 + 16 * len : 8 + 8 * len;
	return (bits + 55) / 56 - 1;
}

static inline const char *parts_for(int fmt, int len)
{
	static const char *const p[4] = { "0", "01", "012", "0123" };
	int n = blocks_needed(fmt, len);
	return p[n < 0 ? 0 : n > 3 ? 3 : n];
}

/* One LC spread as a sender spreads it over bursts B-E of a superframe: fragment k (0-3) of its code word into burst b, with
 * the EMB around it (colour code cc; LCSS first, continuation, continuation, last). cs_force as for enc_bptc(). */
static inline void ta_emb_fragment_cs(uint8_t b[DMR_FRAME_BYTES], const uint8_t lc[9], int k, int cc, int cs_force)
{
	static const int lcss[4] = { 1, 3, 3, 2 };
	uint8_t raw[128];
	enc_bptc(lc, cs_force, raw);
	enc_emb(b, cc, 0, lcss[k & 3]);
	for (int i = 0; i < 32; i++)
		bit_put(b, FRAG_BIT(i), raw[32 * (k & 3) + i]);
}

/* Burst F, or B-E of a superframe that carries nothing: a single-fragment EMB (LCSS 0) and a null fragment. */
static inline void ta_emb_null(uint8_t b[DMR_FRAME_BYTES], int cc)
{
	enc_emb(b, cc, 0, 0);
	for (int i = 0; i < 32; i++)
		bit_put(b, FRAG_BIT(i), 0);
}

#endif
