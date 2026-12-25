/*
 * dmr.c — DMR burst <-> AMBE frame packing (see dmr.h).
 *
 * Two tables are those of MMDVMHost (https://github.com/g4klx/MMDVMHost) as
 * read at commit e7757d2bc825287318c8ca51f6039ba92f21fc08: the sync patterns
 * DMR_BS_AUDIO_SYNC and DMR_BS_DATA_SYNC (BS_SOURCED_AUDIO_SYNC and
 * BS_SOURCED_DATA_SYNC in DMRDefines.h) and QR1676_CODE (ENCODING_TABLE_1676
 * in QR1676.cpp); the destination and source IDs are taken from the link
 * control bytes as in DMRLC.cpp. The receive-side checks (EMB, BPTC(128,72),
 * the 5-bit checksum and Talker Alias) were written for this project from ETSI
 * TS 102 361-1 and -2. Modified for SmartSPOT; these sources were named here
 * on 2026-12-20 (docs/PROVENANCE.md).
 *
 * Those MMDVMHost files carry these copyright lines:
 *   DMRDefines.h: Copyright (C) 2015,2016,2021,2025 by Jonathan Naylor G4KLX
 *   QR1676.cpp:   Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   DMRLC.cpp:    Copyright (C) 2015,2016,2019,2021,2022,2023,2025 by Jonathan Naylor G4KLX
 * and each of them this notice:
 *
 *   This program is free software; you can redistribute it and/or modify
 *   it under the terms of the GNU General Public License as published by
 *   the Free Software Foundation; either version 2 of the License, or
 *   (at your option) any later version.
 *
 *   This program is distributed in the hope that it will be useful,
 *   but WITHOUT ANY WARRANTY; without even the implied warranty of
 *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *   GNU General Public License for more details.
 *
 *   You should have received a copy of the GNU General Public License
 *   along with this program; if not, write to the Free Software
 *   Foundation, Inc., 675 Mass Ave, Cambridge, MA 02139, USA.
 *
 * This file is therefore under GPL-2.0-or-later at least as far as that
 * material goes.
 * The licence tag and copyright line for SmartSPOT's own part of this file
 * are the project owner's to set (no SPDX tag is written here on their
 * behalf).
 */
#include "dmr.h"

#include <string.h>

/* From ETSI / MMDVMHost DMRDefines.h (BS = base-station / repeater sourced). */
const uint8_t DMR_BS_AUDIO_SYNC[7] = {0x07, 0x55, 0xFD, 0x7D, 0xF7, 0x5F, 0x70};
const uint8_t DMR_BS_DATA_SYNC[7]  = {0x0D, 0xFF, 0x57, 0xD7, 0x5D, 0xF5, 0xD0};

/* The middle field spans bytes 13..19 (bits 108..155), half-byte aligned. */
static const uint8_t SYNC_MASK[7] = {0x0F, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xF0};
#define SYNC_OFFSET 13

uint8_t dmr_get_bit(const uint8_t *p, unsigned bit)
{
	return (p[bit >> 3] >> (7 - (bit & 7))) & 1;
}

void dmr_set_bit(uint8_t *p, unsigned bit, uint8_t v)
{
	uint8_t mask = 0x80U >> (bit & 7);
	if (v)
		p[bit >> 3] |= mask;
	else
		p[bit >> 3] &= ~mask;
}

void dmr_extract_ambe(const uint8_t burst[DMR_FRAME_BYTES],
		      uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES])
{
	memset(ambe, 0, DMR_AMBE_PER_BURST * DMR_AMBE_BYTES);
	for (unsigned i = 0; i < 72; i++)
		dmr_set_bit(ambe[0], i, dmr_get_bit(burst, i));        /* 0..71   */
	for (unsigned i = 0; i < 36; i++)
		dmr_set_bit(ambe[1], i, dmr_get_bit(burst, 72 + i));   /* 72..107 */
	for (unsigned i = 0; i < 36; i++)
		dmr_set_bit(ambe[1], 36 + i, dmr_get_bit(burst, 156 + i)); /* 156..191 */
	for (unsigned i = 0; i < 72; i++)
		dmr_set_bit(ambe[2], i, dmr_get_bit(burst, 192 + i));  /* 192..263 */
}

void dmr_pack_ambe(const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
		   uint8_t burst[DMR_FRAME_BYTES])
{
	memset(burst, 0, DMR_FRAME_BYTES);
	for (unsigned i = 0; i < 72; i++)
		dmr_set_bit(burst, i, dmr_get_bit(ambe[0], i));
	for (unsigned i = 0; i < 36; i++)
		dmr_set_bit(burst, 72 + i, dmr_get_bit(ambe[1], i));
	for (unsigned i = 0; i < 36; i++)
		dmr_set_bit(burst, 156 + i, dmr_get_bit(ambe[1], 36 + i));
	for (unsigned i = 0; i < 72; i++)
		dmr_set_bit(burst, 192 + i, dmr_get_bit(ambe[2], i));
}

void dmr_insert_sync(uint8_t burst[DMR_FRAME_BYTES], const uint8_t sync7[7])
{
	for (int i = 0; i < 7; i++)
		burst[SYNC_OFFSET + i] = (burst[SYNC_OFFSET + i] & ~SYNC_MASK[i]) |
					 (sync7[i] & SYNC_MASK[i]);
}

void dmr_extract_sync(const uint8_t burst[DMR_FRAME_BYTES], uint8_t sync7[7])
{
	for (int i = 0; i < 7; i++)
		sync7[i] = burst[SYNC_OFFSET + i] & SYNC_MASK[i];
}

/* ==== RX: embedded signalling of voice bursts B-F (see dmr.h) ============ */
/*
 * Following ETSI TS 102 361-1 (EMB, BPTC(128,72), 5-bit checksum) and
 * TS 102 361-2 (Talker Alias header and blocks). Every check rejects; the
 * only corrections are those the codes are built for:
 *   - EMB: QR(16,7,6), minimum distance 6: a word within distance 2 of a code
 *     word is corrected to it, anything further is rejected (3 bit errors are
 *     always detected, never miscorrected);
 *   - BPTC(128,72): one bit per Hamming(16,11,4) row (rows 0-6); two in a row
 *     are rejected, and so is any column parity error (row 7 has no Hamming
 *     code of its own) or a wrong checksum.
 * The middle field of bursts B-F (bit numbers in the 264-bit burst, MSB
 * first): EMB bits 0-7 at 108-115, the 32-bit fragment at 116-147, EMB bits
 * 8-15 at 148-155.
 */
#define EMB_HI_BIT 108u
#define FRAG_BIT   116u
#define EMB_LO_BIT 148u

/* QR(16,7,6) code word of each 7-bit EMB value CC(4)|PI(1)|LCSS(2): the
 * standard table (the same one dmrtx.c encodes with). */
static const uint16_t QR1676_CODE[128] = {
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

static unsigned popcount16(unsigned v)
{
	unsigned n = 0;
	for (v &= 0xFFFFu; v; v &= v - 1)
		n++;
	return n;
}

int dmr_emb_field_decode(const uint8_t burst[DMR_FRAME_BYTES],
			 uint8_t *cc, uint8_t *pi, uint8_t *lcss)
{
	if (!burst)
		return -1;
	unsigned w = 0;
	for (unsigned i = 0; i < 8; i++)
		w = (w << 1) | dmr_get_bit(burst, EMB_HI_BIT + i);
	for (unsigned i = 0; i < 8; i++)
		w = (w << 1) | dmr_get_bit(burst, EMB_LO_BIT + i);

	int best = -1;
	unsigned bestd = 3; /* accept distance 0-2 only */
	for (unsigned v = 0; v < 128; v++) {
		unsigned d = popcount16(w ^ QR1676_CODE[v]);
		if (d < bestd) {
			bestd = d;
			best = (int)v;
		}
	}
	if (best < 0)
		return -1;
	if (cc)
		*cc = (uint8_t)(best >> 3);
	if (pi)
		*pi = (uint8_t)((best >> 2) & 1);
	if (lcss)
		*lcss = (uint8_t)(best & 3);
	return (int)bestd;
}

/* Hamming(16,11,4) rows of BPTC(128,72): parity bit 11+j covers the data bits
 * set in HAM16_MASK[j] (bit c = data bit c). */
static const uint16_t HAM16_MASK[5] = {
	0x01AF, /* d0 d1 d2 d3 d5 d7 d8  */
	0x035E, /* d1 d2 d3 d4 d6 d8 d9  */
	0x06BC, /* d2 d3 d4 d5 d7 d9 d10 */
	0x04D7, /* d0 d1 d2 d4 d6 d7 d10 */
	0x0765, /* d0 d2 d5 d6 d8 d9 d10 */
};

/* Check one row and correct a single bit error: 0 ok, -1 not correctable. */
static int ham16114_fix(uint8_t row[16])
{
	unsigned data = 0, syn = 0;
	for (unsigned c = 0; c < 11; c++)
		data |= (unsigned)(row[c] & 1) << c;
	for (unsigned j = 0; j < 5; j++)
		syn |= ((popcount16(data & HAM16_MASK[j]) ^ row[11 + j]) & 1u) << j;
	if (!syn)
		return 0;
	/* A single error at bit b leaves b's column of the check matrix as the
	 * syndrome. Every column has odd weight, so two errors (an even, non-zero
	 * syndrome) never match one. */
	for (unsigned b = 0; b < 16; b++) {
		unsigned col = 0;
		if (b < 11) {
			for (unsigned j = 0; j < 5; j++)
				col |= ((HAM16_MASK[j] >> b) & 1u) << j;
		} else {
			col = 1u << (b - 11);
		}
		if (col == syn) {
			row[b] ^= 1;
			return 0;
		}
	}
	return -1;
}

/*
 * BPTC(128,72): raw = the 128 bits as received (fragments B-E in order). It is
 * an 8 x 16 matrix sent column by column: received bit 8*c + r is row r,
 * column c. Rows 0-6 are Hamming(16,11,4) words, row 7 is the even parity of
 * each column. Columns 0-10 of rows 0-6 carry the 72 LC bits, except column
 * 10 of rows 2-6: the 5-bit checksum (row 2 = MSB), the sum of the 9 LC bytes
 * mod 31. 0 with lc[9] filled, or -1.
 */
static int emb_lc_decode(const uint8_t raw[16], uint8_t lc[9])
{
	uint8_t m[8][16];
	for (unsigned c = 0; c < 16; c++)
		for (unsigned r = 0; r < 8; r++)
			m[r][c] = dmr_get_bit(raw, 8 * c + r);
	for (unsigned r = 0; r < 7; r++)
		if (ham16114_fix(m[r]) < 0)
			return -1;
	for (unsigned c = 0; c < 16; c++) {
		uint8_t p = 0;
		for (unsigned r = 0; r < 8; r++)
			p ^= m[r][c];
		if (p)
			return -1;
	}

	unsigned k = 0, cs = 0, sum = 0;
	memset(lc, 0, 9);
	for (unsigned r = 0; r < 7; r++) {
		unsigned n = r < 2 ? 11 : 10;
		for (unsigned c = 0; c < n; c++)
			dmr_set_bit(lc, k++, m[r][c]);
		if (r >= 2)
			cs = (cs << 1) | m[r][10];
	}
	for (unsigned i = 0; i < 9; i++)
		sum += lc[i];
	return sum % 31 == cs ? 0 : -1;
}

/* ---- Talker Alias ----------------------------------------------------- */
/*
 * Header (FLCO 4) and blocks 1-3 (FLCO 5-7), FID 0 only, each carrying LC
 * bytes 2-8: together 28 bytes, b[0..27]. b[0] = format (bits 7-6: 0 7-bit,
 * 1 ISO-8859-1, 2 UTF-8, 3 UTF-16BE) | length (bits 5-1) | one data bit.
 *   7-bit:      length characters of 7 bits, from bit 7 of b (the last bit
 *               of b[0]) on: up to 31 (7 in the header, 8 per block);
 *   ISO, UTF-8: length BYTES from b[1]: up to 27 (6 in the header, 7 per
 *               block); for UTF-8 a byte count, as the data length is in
 *               8-bit units;
 *   UTF-16BE:   length 16-bit CODE UNITS (a surrogate pair counts 2) from
 *               b[1]: up to 13.
 * A length that does not fit (or 0) is never complete.
 */
#define TA_MAX_CHARS 31

/* Blocks after the header that the alias fills, or -1 if none can carry it. */
static int ta_blocks(unsigned fmt, unsigned len)
{
	unsigned last; /* index in b[] of the last byte the alias uses */
	if (len == 0 || len > TA_MAX_CHARS)
		return -1;
	if (fmt == 0)
		last = (7 * len + 6) / 8; /* its last bit is 7 + 7*len - 1 */
	else if (fmt == 3)
		last = 2 * len;
	else
		last = len;
	return last < 28 ? (int)(last / 7) : -1;
}

/* Code points an alias may not contain: C0, DEL, C1, line and paragraph
 * separators, and bidi controls (they could make the alias, or text shown
 * next to it, read as something else). */
static bool ta_cp_forbidden(uint32_t c)
{
	return c < 0x20 || (c >= 0x7F && c <= 0x9F) || c == 0x2028 || c == 0x2029 ||
	       c == 0x061C || c == 0x200E || c == 0x200F || (c >= 0x202A && c <= 0x202E) ||
	       (c >= 0x2066 && c <= 0x2069) || (c >= 0xD800 && c <= 0xDFFF) || c > 0x10FFFF;
}

/* One well-formed UTF-8 sequence (Unicode table 3-7) from s[0..n): its
 * length, or 0 if malformed: overlong, a surrogate, above U+10FFFF,
 * truncated, or a stray continuation byte. */
static unsigned utf8_get(const uint8_t *s, unsigned n, uint32_t *cp)
{
	uint8_t c = s[0], lo = 0x80, hi = 0xBF;
	unsigned len;
	uint32_t v;

	if (c < 0x80) {
		*cp = c;
		return 1;
	}
	if (c >= 0xC2 && c <= 0xDF) {
		len = 2;
		v = c & 0x1Fu;
	} else if (c >= 0xE0 && c <= 0xEF) {
		len = 3;
		v = c & 0x0Fu;
		if (c == 0xE0)
			lo = 0xA0; /* overlong */
		if (c == 0xED)
			hi = 0x9F; /* surrogates */
	} else if (c >= 0xF0 && c <= 0xF4) {
		len = 4;
		v = c & 0x07u;
		if (c == 0xF0)
			lo = 0x90; /* overlong */
		if (c == 0xF4)
			hi = 0x8F; /* above U+10FFFF */
	} else {
		return 0; /* 80-C1, F5-FF */
	}
	if (len > n)
		return 0;
	for (unsigned i = 1; i < len; i++) {
		if (s[i] < lo || s[i] > hi)
			return 0;
		lo = 0x80;
		hi = 0xBF;
		v = (v << 6) | (s[i] & 0x3Fu);
	}
	*cp = v;
	return len;
}

/* Append code point c (a valid scalar value) as UTF-8, keeping room for the NUL. */
static int utf8_put(char *out, unsigned cap, unsigned *pos, uint32_t c)
{
	uint8_t t[4];
	unsigned n;

	if (c < 0x80) {
		t[0] = (uint8_t)c;
		n = 1;
	} else if (c < 0x800) {
		t[0] = (uint8_t)(0xC0 | (c >> 6));
		t[1] = (uint8_t)(0x80 | (c & 0x3F));
		n = 2;
	} else if (c < 0x10000) {
		t[0] = (uint8_t)(0xE0 | (c >> 12));
		t[1] = (uint8_t)(0x80 | ((c >> 6) & 0x3F));
		t[2] = (uint8_t)(0x80 | (c & 0x3F));
		n = 3;
	} else {
		t[0] = (uint8_t)(0xF0 | (c >> 18));
		t[1] = (uint8_t)(0x80 | ((c >> 12) & 0x3F));
		t[2] = (uint8_t)(0x80 | ((c >> 6) & 0x3F));
		t[3] = (uint8_t)(0x80 | (c & 0x3F));
		n = 4;
	}
	if (*pos + n >= cap)
		return -1;
	memcpy(out + *pos, t, n);
	*pos += n;
	return 0;
}

/* The alias held in r, if complete and valid, as NUL-terminated UTF-8 (the
 * rest of out zeroed): 0, or -1 (out all zero). */
static int ta_text(const dmr_emb_rx_t *r, char out[DMR_TA_TEXT_MAX])
{
	uint8_t b[28];
	uint32_t cp[TA_MAX_CHARS];
	unsigned n = 0, pos = 0;

	memset(out, 0, DMR_TA_TEXT_MAX);
	if (!(r->ta_have & 1))
		return -1;
	memcpy(b, r->ta_part, sizeof b);
	unsigned fmt = b[0] >> 6, len = (b[0] >> 1) & 0x1Fu;
	int need = ta_blocks(fmt, len);
	if (need < 0)
		return -1;
	for (int k = 1; k <= need; k++)
		if (!(r->ta_have & (1u << k)))
			return -1; /* not complete yet */

	/* ta_blocks() bounds every read below to b[0..27] and n to len <= 31. */
	switch (fmt) {
	case 0: /* 7-bit */
		for (unsigned i = 0; i < len; i++) {
			uint32_t c = 0;
			for (unsigned k = 0; k < 7; k++)
				c = (c << 1) | dmr_get_bit(b, 7 + 7 * i + k);
			cp[n++] = c;
		}
		break;
	case 1: /* ISO-8859-1: the byte is the code point */
		for (unsigned i = 0; i < len; i++)
			cp[n++] = b[1 + i];
		break;
	case 2: /* UTF-8 */
		for (unsigned i = 0; i < len; n++) {
			unsigned k = utf8_get(b + 1 + i, len - i, &cp[n]);
			if (!k)
				return -1;
			i += k;
		}
		break;
	default: /* UTF-16BE */
		for (unsigned i = 0; i < len; i++) {
			uint32_t u = (uint32_t)b[1 + 2 * i] << 8 | b[2 + 2 * i];
			if (u >= 0xD800 && u <= 0xDBFF) {
				if (++i >= len)
					return -1; /* high surrogate without its pair */
				uint32_t l = (uint32_t)b[1 + 2 * i] << 8 | b[2 + 2 * i];
				if (l < 0xDC00 || l > 0xDFFF)
					return -1;
				u = 0x10000 + ((u - 0xD800) << 10) + (l - 0xDC00);
			} else if (u >= 0xDC00 && u <= 0xDFFF) {
				return -1; /* low surrogate alone */
			}
			cp[n++] = u;
		}
		break;
	}

	while (n && (cp[n - 1] == 0 || cp[n - 1] == ' '))
		n--; /* padding */
	if (!n)
		return -1;
	for (unsigned i = 0; i < n; i++)
		if (ta_cp_forbidden(cp[i]) || utf8_put(out, DMR_TA_TEXT_MAX, &pos, cp[i]) < 0) {
			memset(out, 0, DMR_TA_TEXT_MAX);
			return -1;
		}
	return 0;
}

/*
 * One Talker Alias part (0 = header, 1-3 = block), d = its LC bytes 2-8.
 * Blocks count only after a header (which gives format and length); a header
 * that differs from the one held starts the alias over with it; a block that
 * differs from the one held for its number drops everything (the next header
 * starts over), so two aliases never mix.
 */
static int ta_take(dmr_emb_rx_t *r, unsigned part, const uint8_t d[7], char *ta_out)
{
	uint8_t bit = (uint8_t)(1u << part);
	char text[DMR_TA_TEXT_MAX];

	if (part == 0) {
		if ((r->ta_have & 1) && !memcmp(r->ta_part[0], d, 7))
			return 0; /* the same header again */
		r->ta_have = 1;
	} else {
		if (!(r->ta_have & 1))
			return 0; /* no header yet */
		if (r->ta_have & bit) {
			if (memcmp(r->ta_part[part], d, 7))
				r->ta_have = 0; /* changed: start over */
			return 0;
		}
		r->ta_have |= bit;
	}
	memcpy(r->ta_part[part], d, 7);

	if (ta_text(r, text) < 0 || !strncmp(text, r->ta, sizeof text))
		return 0; /* incomplete, invalid, or what was returned last */
	memcpy(r->ta, text, sizeof r->ta);
	if (ta_out)
		memcpy(ta_out, text, DMR_TA_TEXT_MAX);
	return DMR_EMB_TA;
}

/* A checked embedded LC: a group/unit voice LC or a Talker Alias part. */
static int emb_lc_take(dmr_emb_rx_t *r, const uint8_t lc[9], char *ta_out)
{
	unsigned flco = lc[0] & 0x3Fu;

	if (lc[0] & 0x80)
		return 0; /* PF: the rest of the LC is protected, nothing to read */
	if (flco == 0 || flco == 3) {
		r->lc.flco = (uint8_t)flco;
		r->lc.fid = lc[1];
		r->lc.opts = lc[2];
		r->lc.dst = (uint32_t)lc[3] << 16 | (uint32_t)lc[4] << 8 | lc[5];
		r->lc.src = (uint32_t)lc[6] << 16 | (uint32_t)lc[7] << 8 | lc[8];
		r->lc_valid = true;
		return DMR_EMB_LC;
	}
	if (flco >= 4 && flco <= 7 && lc[1] == 0)
		return ta_take(r, flco - 4, lc + 2, ta_out);
	return 0;
}

void dmr_emb_rx_reset(dmr_emb_rx_t *r)
{
	if (r)
		memset(r, 0, sizeof *r);
}

int dmr_emb_rx_burst(dmr_emb_rx_t *r, const uint8_t burst[DMR_FRAME_BYTES],
		     int vseq, int frame_type, char ta_out[DMR_TA_TEXT_MAX])
{
	uint8_t cc, lcss, lc[9];

	if (!r)
		return 0;
	/* A partly collected LC survives only if this burst is its next fragment:
	 * the fragment of burst B (vseq 1, LCSS first), then C and D (continuation),
	 * then E (last), all plain voice bursts with one colour code. Sync and data
	 * bursts, burst F, gaps, repeats, reordering or a bad EMB drop it. */
	unsigned have = r->nfrag;
	r->nfrag = 0;
	if (have > 3)
		have = 0;
	if (!burst || frame_type != 0 || vseq < 1 || vseq > 4)
		return 0;
	if (dmr_emb_field_decode(burst, &cc, NULL, &lcss) < 0)
		return 0;
	if (lcss == 1) {
		if (vseq != 1)
			return 0;
		have = 0;
		r->cc = cc;
	} else if (have == 0 || (unsigned)vseq != have + 1 || cc != r->cc ||
		   lcss != (have == 3 ? 2 : 3)) {
		return 0;
	}
	for (unsigned i = 0; i < 32; i++)
		dmr_set_bit(r->raw, 32 * have + i, dmr_get_bit(burst, FRAG_BIT + i));
	if (++have < 4) {
		r->nfrag = (uint8_t)have;
		return 0;
	}
	if (emb_lc_decode(r->raw, lc) < 0)
		return 0;
	return emb_lc_take(r, lc, ta_out);
}
