/* ambe_fec.c — AMBE channel-frame FEC and interleave (see ambe_fec.h).
 *
 * ---- Notice for the part taken from MMDVMHost ------------------------------
 * The three bit-position tables DMR_A, DMR_B and DMR_C below are the
 * DMR_A_TABLE, DMR_B_TABLE and DMR_C_TABLE of MMDVMHost's AMBEFEC.cpp
 * (https://github.com/g4klx/MMDVMHost, read at commit
 * e7757d2bc825287318c8ca51f6039ba92f21fc08), and the D-STAR position functions
 * dstar_a/dstar_b express the pattern of that file's DSTAR_A_TABLE and
 * DSTAR_B_TABLE as arithmetic (dstar_c covers the positions of its
 * DSTAR_C_TABLE, taken in on-air order instead). That file carries this notice:
 *
 *   Copyright (C) 2010,2014,2016,2018,2021,2023,2025 by Jonathan Naylor G4KLX
 *   Copyright (C) 2016 Mathias Weyland, HB9FRV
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
 * Modified 2026-12-11 for SmartSPOT: tables renamed and narrowed to uint8_t,
 * rewritten in C; nothing else of that file is used. This file is therefore
 * under GPL-2.0-or-later at least as far as those tables go. The licence tag
 * and copyright line for the rest of the file are the project owner's to
 * set (no SPDX tag is written here on their behalf).
 *
 * ---- What is NOT taken from anywhere ----------------------------------------
 * The Golay(23,12)/(24,12) code is computed from its generator polynomial
 * (no syndrome table or routine of MMDVMHost's Golay24128.cpp is used). The
 * scrambler is computed from its recurrence; it reproduces MMDVMHost's
 * PRNG_TABLE (checked against the copy in src/ysf/ysf_frame.c by
 * tests/vocoder/test_ambe_fec.c) without containing it.
 * The "vocoder order" of the information bits (ambe2_to_bits,
 * ambe_dstar_to_bits) is the numbering of mbelib's ambe_d arrays (ISC); for
 * D-STAR it was derived by reading mbelib 1.3.0's decoder and compared with
 * the packing of the OP25 AMBE encoder (no code or table of either is here).
 * The four nine-byte "nothing to say" frames are constants carried by many
 * amateur DV programs; where they first came from is not established.
 */
#include "ambe_fec.h"

#include <pthread.h>
#include <string.h>

const uint8_t AMBE2_SILENCE[AMBE_FRAME_BYTES] = {
	0xB9, 0xE8, 0x81, 0x52, 0x61, 0x73, 0x00, 0x2A, 0x6B
};
const uint8_t AMBE2_NULL[AMBE_FRAME_BYTES] = {
	0xAC, 0xAA, 0x40, 0x20, 0x00, 0x44, 0x40, 0x80, 0x80
};
const uint8_t AMBE_DSTAR_NULL[AMBE_FRAME_BYTES] = {
	0x9E, 0x8D, 0x32, 0x88, 0x26, 0x1A, 0x3F, 0x61, 0xE8
};
const uint8_t AMBE_DSTAR_SILENCE[AMBE_FRAME_BYTES] = {
	0xB2, 0x4D, 0x22, 0x48, 0xC0, 0x16, 0x28, 0x26, 0xC8
};

/* ---- bit positions (MSB of byte 0 = position 0) -------------------------- */

static const uint8_t DMR_A[24] = {
	 0,  4,  8, 12, 16, 20, 24, 28, 32, 36, 40, 44,
	48, 52, 56, 60, 64, 68,  1,  5,  9, 13, 17, 21
};
static const uint8_t DMR_B[23] = {
	25, 29, 33, 37, 41, 45, 49, 53, 57, 61, 65, 69,
	 2,  6, 10, 14, 18, 22, 26, 30, 34, 38, 42
};
static const uint8_t DMR_C[25] = {
	46, 50, 54, 58, 62, 66, 70,  3,  7, 11, 15, 19,
	23, 27, 31, 35, 39, 43, 47, 51, 55, 59, 63, 67, 71
};

/* D-STAR: the 72 bits come in 12 groups of 6; within a group the first four
 * positions belong to C0, C0, C1, C1 and the last two are unprotected. */
static unsigned dstar_a(unsigned i) { return i < 12 ? 6u * i      : 6u * (i - 12) + 1u; }
static unsigned dstar_b(unsigned i) { return i < 12 ? 6u * i + 2u : 6u * (i - 12) + 3u; }
static unsigned dstar_c(unsigned i) { return 6u * (i / 2) + 4u + (i & 1u); }

static unsigned rd_bit(const uint8_t *p, unsigned pos)
{
	return (p[pos >> 3] >> (7u - (pos & 7u))) & 1u;
}

static void wr_bit(uint8_t *p, unsigned pos, unsigned v)
{
	uint8_t m = (uint8_t)(0x80u >> (pos & 7u));
	if (v) p[pos >> 3] |= m;
	else   p[pos >> 3] &= (uint8_t)~m;
}

/* ---- Golay(23,12), generator x^11+x^10+x^6+x^5+x^4+x^2+1 ----------------- */

#define GOLAY_POLY 0xC75u

static uint32_t golay_syndrome(uint32_t w23)
{
	for (int i = 22; i >= 11; i--)
		if (w23 & (1u << i))
			w23 ^= GOLAY_POLY << (i - 11);
	return w23 & 0x7FFu;
}

static uint32_t golay23_encode(uint32_t data12)
{
	uint32_t s = (data12 & 0xFFFu) << 11;
	return s | golay_syndrome(s);
}

static unsigned popcount32(uint32_t v)
{
	unsigned n = 0;
	for (; v; v &= v - 1) n++;
	return n;
}

static uint32_t golay24_encode(uint32_t data12)
{
	uint32_t w = golay23_encode(data12);
	return (w << 1) | (popcount32(w) & 1u);   /* even overall parity */
}

/* The code is perfect: each of the 2048 syndromes names exactly one error
 * pattern of weight <= 3. Built once. */
static uint32_t        g_err[2048];
static pthread_once_t  g_err_once = PTHREAD_ONCE_INIT;

static void build_err_table(void)
{
	g_err[0] = 0;
	for (int i = 0; i < 23; i++) {
		uint32_t e1 = 1u << i;
		g_err[golay_syndrome(e1)] = e1;
		for (int j = i + 1; j < 23; j++) {
			uint32_t e2 = e1 | (1u << j);
			g_err[golay_syndrome(e2)] = e2;
			for (int k = j + 1; k < 23; k++) {
				uint32_t e3 = e2 | (1u << k);
				g_err[golay_syndrome(e3)] = e3;
			}
		}
	}
}

/* Returns the number of bits changed (0..3). */
static unsigned golay23_decode(uint32_t w23, uint32_t *data12)
{
	pthread_once(&g_err_once, build_err_table);
	uint32_t e = g_err[golay_syndrome(w23 & 0x7FFFFFu)];
	*data12 = ((w23 ^ e) >> 11) & 0xFFFu;
	return popcount32(e);
}

/* Returns 0..3 for a corrected word, 4 when the parity bit says there were
 * more errors than the (23,12) part can have corrected. */
static unsigned golay24_decode(uint32_t w24, uint32_t *data12)
{
	pthread_once(&g_err_once, build_err_table);
	uint32_t w23 = (w24 >> 1) & 0x7FFFFFu;
	uint32_t e = g_err[golay_syndrome(w23)];
	uint32_t fixed = w23 ^ e;
	unsigned n = popcount32(e);
	if ((popcount32(fixed) & 1u) != (w24 & 1u))
		n++;
	*data12 = (fixed >> 11) & 0xFFFu;
	return n;
}

static uint32_t scramble_bits(uint32_t u0, int nbits)
{
	uint32_t pr = (16u * (u0 & 0xFFFu)) & 0xFFFFu, m = 0;
	for (int n = 0; n < nbits; n++) {
		pr = (173u * pr + 13849u) & 0xFFFFu;
		m = (m << 1) | (pr >> 15);
	}
	return m;
}

/* ---- public -------------------------------------------------------------- */

int ambe_fec_unpack(int codec, const uint8_t in[AMBE_FRAME_BYTES], ambe_fec_t *out)
{
	uint32_t a = 0, b = 0, c = 0, u0 = 0, u1 = 0;
	unsigned e0, e1;

	if (codec == SSV_CODEC_AMBE2_3600X2450) {
		for (unsigned i = 0; i < 24; i++) a = (a << 1) | rd_bit(in, DMR_A[i]);
		for (unsigned i = 0; i < 23; i++) b = (b << 1) | rd_bit(in, DMR_B[i]);
		for (unsigned i = 0; i < 25; i++) c = (c << 1) | rd_bit(in, DMR_C[i]);
		e0 = golay24_decode(a, &u0);
		e1 = golay23_decode(b ^ scramble_bits(u0, 23), &u1);
	} else if (codec == SSV_CODEC_AMBE_3600X2400) {
		for (unsigned i = 0; i < 24; i++) a = (a << 1) | rd_bit(in, dstar_a(i));
		for (unsigned i = 0; i < 24; i++) b = (b << 1) | rd_bit(in, dstar_b(i));
		for (unsigned i = 0; i < 24; i++) c = (c << 1) | rd_bit(in, dstar_c(i));
		e0 = golay24_decode(a, &u0);
		e1 = golay24_decode(b ^ scramble_bits(u0, 24), &u1);
	} else {
		return -1;
	}
	if (out) {
		out->u0 = (uint16_t)u0;
		out->u1 = (uint16_t)u1;
		out->c = c;
		out->errs_c0 = (uint8_t)e0;
		out->errs_c1 = (uint8_t)e1;
	}
	return (int)(e0 + e1);
}

int ambe_fec_pack(int codec, const ambe_fec_t *f, uint8_t out[AMBE_FRAME_BYTES])
{
	uint32_t a = golay24_encode(f->u0);

	memset(out, 0, AMBE_FRAME_BYTES);
	if (codec == SSV_CODEC_AMBE2_3600X2450) {
		uint32_t b = golay23_encode(f->u1) ^ scramble_bits(f->u0, 23);
		for (unsigned i = 0; i < 24; i++) wr_bit(out, DMR_A[i], (a >> (23 - i)) & 1u);
		for (unsigned i = 0; i < 23; i++) wr_bit(out, DMR_B[i], (b >> (22 - i)) & 1u);
		for (unsigned i = 0; i < 25; i++) wr_bit(out, DMR_C[i], (f->c >> (24 - i)) & 1u);
	} else if (codec == SSV_CODEC_AMBE_3600X2400) {
		uint32_t b = golay24_encode(f->u1) ^ scramble_bits(f->u0, 24);
		for (unsigned i = 0; i < 24; i++) wr_bit(out, dstar_a(i), (a >> (23 - i)) & 1u);
		for (unsigned i = 0; i < 24; i++) wr_bit(out, dstar_b(i), (b >> (23 - i)) & 1u);
		for (unsigned i = 0; i < 24; i++) wr_bit(out, dstar_c(i), (f->c >> (23 - i)) & 1u);
	} else {
		return -1;
	}
	return 0;
}

int ambe_fec_errors(int codec, const uint8_t in[AMBE_FRAME_BYTES])
{
	return ambe_fec_unpack(codec, in, NULL);
}

void ambe2_to_bits(const ambe_fec_t *f, uint8_t bits[AMBE2_INFO_BITS])
{
	for (int i = 0; i < 12; i++) bits[i]      = (uint8_t)((f->u0 >> (11 - i)) & 1u);
	for (int i = 0; i < 12; i++) bits[12 + i] = (uint8_t)((f->u1 >> (11 - i)) & 1u);
	for (int i = 0; i < 25; i++) bits[24 + i] = (uint8_t)((f->c  >> (24 - i)) & 1u);
}

void ambe2_from_bits(const uint8_t bits[AMBE2_INFO_BITS], ambe_fec_t *f)
{
	uint32_t u0 = 0, u1 = 0, c = 0;
	for (int i = 0; i < 12; i++) u0 = (u0 << 1) | (bits[i] & 1u);
	for (int i = 0; i < 12; i++) u1 = (u1 << 1) | (bits[12 + i] & 1u);
	for (int i = 0; i < 25; i++) c  = (c  << 1) | (bits[24 + i] & 1u);
	f->u0 = (uint16_t)u0;
	f->u1 = (uint16_t)u1;
	f->c = c;
	f->errs_c0 = f->errs_c1 = 0;
}

void ambe_dstar_to_bits(const ambe_fec_t *f, uint8_t bits[AMBE_DSTAR_INFO_BITS])
{
	for (int i = 0; i < 12; i++) bits[i]      = (uint8_t)((f->u0 >> (11 - i)) & 1u);
	for (int i = 0; i < 12; i++) bits[12 + i] = (uint8_t)((f->u1 >> (11 - i)) & 1u);
	bits[24] = 0;
	/* f->c holds the unprotected bits in air order: pair k is bits 23-2k, 22-2k */
	for (int k = 0; k < 12; k++) bits[25 + k] = (uint8_t)((f->c >> (23 - 2 * k)) & 1u);
	for (int k = 0; k < 12; k++) bits[37 + k] = (uint8_t)((f->c >> (22 - 2 * k)) & 1u);
}

void ambe_dstar_from_bits(const uint8_t bits[AMBE_DSTAR_INFO_BITS], ambe_fec_t *f)
{
	uint32_t u0 = 0, u1 = 0, c = 0;
	for (int i = 0; i < 12; i++) u0 = (u0 << 1) | (bits[i] & 1u);
	for (int i = 0; i < 12; i++) u1 = (u1 << 1) | (bits[12 + i] & 1u);
	for (int k = 0; k < 12; k++) {
		c |= (uint32_t)(bits[25 + k] & 1u) << (23 - 2 * k);
		c |= (uint32_t)(bits[37 + k] & 1u) << (22 - 2 * k);
	}
	f->u0 = (uint16_t)u0;
	f->u1 = (uint16_t)u1;
	f->c = c;
	f->errs_c0 = f->errs_c1 = 0;
}

int ambe_dstar_b0(const ambe_fec_t *f)
{
	/* positions 0..5 (the top of u0) and 48 (the last unprotected bit) */
	return (int)((((uint32_t)f->u0 >> 6) & 0x3Fu) << 1 | (f->c & 1u));
}

int ambe2_b0(const ambe_fec_t *f)
{
	/* b0 = vocoder bits 0..3 (the top of u0) and 37..39 (unprotected 13..15) */
	return (int)((((uint32_t)f->u0 >> 8) & 0xFu) << 3 | ((f->c >> 9) & 0x7u));
}
