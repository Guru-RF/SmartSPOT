/*
 * dstar_frame.c — D-STAR DV framing (see dstar_frame.h).
 *
 * The values and layouts in this file are those of MMDVMHost
 * (https://github.com/g4klx/MMDVMHost), each checked against that program as
 * read at commit e7757d2bc825287318c8ca51f6039ba92f21fc08:
 *   - DSTAR_NULL_AMBE, DSTAR_SYNC_DATA, DSTAR_NULL_SLOWDATA and SCRAMBLE:
 *     DStarDefines.h (DSTAR_NULL_AMBE_DATA_BYTES, DSTAR_NULL_SLOW_SYNC_BYTES,
 *     DSTAR_NULL_SLOW_DATA_BYTES, the first three DSTAR_SCRAMBLER_BYTES);
 *     DSTAR_END_SLOWDATA repeats the 0x55 of its DSTAR_END_PATTERN_BYTES;
 *   - the 41-byte header: field offsets as in DStarHeader.cpp, lengths as in
 *     DStarDefines.h (DSTAR_HEADER_LENGTH_BYTES, DSTAR_LONG_CALLSIGN_LENGTH,
 *     DSTAR_SHORT_CALLSIGN_LENGTH);
 *   - the header check sum: CCRC::addCCITT161 in CRC.cpp (CRC-16/X-25, initial
 *     value 0xFFFF, reflected, inverted, low byte first);
 *   - slow data: the 20-character message as four blocks [0x40 | n][5
 *     characters], each three-byte frame XORed with the scrambler, 'f' as the
 *     filler: CDStarSlowData::setText and getSlowData in DStarSlowData.cpp;
 *   - the frame sequence 0..20 with the sync pattern in frame 0:
 *     DStarNetwork.cpp.
 * The code is C written for this project (the CRC is computed, not looked up
 * in a table) and was cross-checked against LX3JL/xlxd (cdvheaderpacket /
 * cdvframepacket). Ported from SvxLink-Bridge dstar/src/dstar/dstar.c.
 * Modified for SmartSPOT; these sources were named here on 2026-12-20
 * (docs/PROVENANCE.md).
 *
 * Those MMDVMHost files carry these copyright lines:
 *   DStarDefines.h:    Copyright (C) 2015,2016,2018,2019,2021,2025 by Jonathan Naylor G4KLX
 *   DStarHeader.cpp:   Copyright (C) 2016,2023,2025 by Jonathan Naylor G4KLX
 *   DStarSlowData.cpp: Copyright (C) 2016,2023,2025 by Jonathan Naylor G4KLX
 *   DStarNetwork.cpp:  Copyright (C) 2009-2014,2016,2019,2020,2021,2023,2024,2025,2026 by Jonathan Naylor G4KLX
 *   CRC.cpp:           Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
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
 * material goes. The licence tag and copyright line for the rest of the file
 * are the project owner's to set (no SPDX tag is written here on their
 * behalf). tests/dstar/dstar_frame_test.c pins every byte this file produces
 * (make test-dstar).
 */
#include "dstar_frame.h"

#include <stdio.h>
#include <string.h>

/* Slow-data scrambler: each 3-byte slow-data frame is XORed with this triplet
 * (the scrambler resets to phase 0 at every frame). */
static const uint8_t SCRAMBLE[DSTAR_DVDATA_BYTES] = { 0x70, 0x4F, 0x93 };

const uint8_t DSTAR_NULL_AMBE[DSTAR_AMBE_BYTES] =
	{ 0x9E, 0x8D, 0x32, 0x88, 0x26, 0x1A, 0x3F, 0x61, 0xE8 };
const uint8_t DSTAR_SYNC_DATA[DSTAR_DVDATA_BYTES]     = { 0x55, 0x2D, 0x16 };
const uint8_t DSTAR_NULL_SLOWDATA[DSTAR_DVDATA_BYTES] = { 0x16, 0x29, 0xF5 }; /* 'f'^scramble */
const uint8_t DSTAR_END_SLOWDATA[DSTAR_DVDATA_BYTES]  = { 0x55, 0x55, 0x55 };

void dstar_callsign(char out[DSTAR_CALL_BYTES], const char *base, char module)
{
	memset(out, ' ', DSTAR_CALL_BYTES);
	size_t n = 0;
	for (; base && base[n] && n < 7; n++) /* leave index 7 for the module */
		out[n] = base[n];
	if (module)
		out[7] = module;
}

/* CRC-16/X-25 (reflected CCITT, poly 0x1021 -> 0x8408 reflected). */
uint16_t dstar_header_crc(const uint8_t *data, size_t len)
{
	uint16_t crc = 0xFFFF;
	for (size_t i = 0; i < len; i++) {
		crc ^= data[i];
		for (int b = 0; b < 8; b++)
			crc = (crc & 1) ? (uint16_t)((crc >> 1) ^ 0x8408) : (uint16_t)(crc >> 1);
	}
	return (uint16_t)~crc;
}

void dstar_build_header(uint8_t out[DSTAR_HEADER_BYTES],
			uint8_t flag1, uint8_t flag2, uint8_t flag3,
			const char rpt2[DSTAR_CALL_BYTES],
			const char rpt1[DSTAR_CALL_BYTES],
			const char ur[DSTAR_CALL_BYTES],
			const char my1[DSTAR_CALL_BYTES],
			const char my2[DSTAR_SUFFIX_BYTES])
{
	out[0] = flag1;
	out[1] = flag2;
	out[2] = flag3;
	memcpy(out + 3,  rpt2, DSTAR_CALL_BYTES);   /* 3..10  */
	memcpy(out + 11, rpt1, DSTAR_CALL_BYTES);   /* 11..18 */
	memcpy(out + 19, ur,   DSTAR_CALL_BYTES);   /* 19..26 */
	memcpy(out + 27, my1,  DSTAR_CALL_BYTES);   /* 27..34 */
	memcpy(out + 35, my2,  DSTAR_SUFFIX_BYTES); /* 35..38 */
	uint16_t crc = dstar_header_crc(out, 39);   /* over flags + callsigns */
	out[39] = (uint8_t)(crc & 0xFF);            /* little-endian */
	out[40] = (uint8_t)(crc >> 8);
}

void dstar_slow_init(dstar_slow_t *s, const char *text)
{
	memset(s, 0, sizeof *s);
	if (!text || !text[0]) {
		s->have_text = 0;
		return;
	}
	char msg[20];
	memset(msg, ' ', sizeof msg);
	for (size_t i = 0; i < sizeof msg && text[i]; i++)
		msg[i] = text[i];
	for (int seg = 0; seg < 4; seg++) {
		s->blk[seg * 6] = (uint8_t)(0x40 | seg);
		memcpy(&s->blk[seg * 6 + 1], &msg[seg * 5], 5);
	}
	s->have_text = 1;
}

void dstar_slow_frame(const dstar_slow_t *s, int seq, uint8_t out[DSTAR_DVDATA_BYTES])
{
	int f = seq % DSTAR_FRAMES_PER_CYCLE;
	if (f == 0) { /* sync frame: raw, not scrambled */
		memcpy(out, DSTAR_SYNC_DATA, DSTAR_DVDATA_BYTES);
		return;
	}
	int di = (f - 1) * DSTAR_DVDATA_BYTES; /* index into the 24-byte text block */
	if (s->have_text && di + DSTAR_DVDATA_BYTES <= (int)sizeof s->blk) {
		out[0] = s->blk[di + 0] ^ SCRAMBLE[0];
		out[1] = s->blk[di + 1] ^ SCRAMBLE[1];
		out[2] = s->blk[di + 2] ^ SCRAMBLE[2];
	} else {
		memcpy(out, DSTAR_NULL_SLOWDATA, DSTAR_DVDATA_BYTES);
	}
}

int dstar_selftest(void)
{
	/* 1. CRC-16/X-25 check value for ASCII "123456789" is 0x906E. */
	if (dstar_header_crc((const uint8_t *)"123456789", 9) != 0x906E) {
		fprintf(stderr, "dstar: CRC check vector failed\n");
		return -1;
	}

	/* 2. Header round-trip: the stored little-endian CRC must verify. */
	char rpt2[8], rpt1[8], ur[8], my1[8]; char my2[4] = { ' ', ' ', ' ', ' ' };
	dstar_callsign(rpt2, "N0CALL", 'G');
	dstar_callsign(rpt1, "N0CALL", 'B');
	dstar_callsign(ur,   "CQCQCQ", 0);
	dstar_callsign(my1,  "N1CALL", 0);
	uint8_t hdr[DSTAR_HEADER_BYTES];
	dstar_build_header(hdr, 0, 0, 0, rpt2, rpt1, ur, my1, my2);
	uint16_t crc = dstar_header_crc(hdr, 39);
	if (hdr[39] != (uint8_t)(crc & 0xFF) || hdr[40] != (uint8_t)(crc >> 8)) {
		fprintf(stderr, "dstar: header CRC round-trip failed\n");
		return -1;
	}
	if (rpt1[7] != 'B' || rpt2[7] != 'G' || memcmp(ur, "CQCQCQ  ", 8) != 0) {
		fprintf(stderr, "dstar: callsign formatting failed\n");
		return -1;
	}

	/* 3. Scramble: null filler 'f'^scramble == 16 29 F5. */
	uint8_t f3[3] = { 'f' ^ 0x70, 'f' ^ 0x4F, 'f' ^ 0x93 };
	if (memcmp(f3, DSTAR_NULL_SLOWDATA, 3) != 0) {
		fprintf(stderr, "dstar: filler scramble mismatch\n");
		return -1;
	}

	/* 4. Slow-data: frame 0 is the raw sync pattern; a text segment scrambles. */
	dstar_slow_t sd; dstar_slow_init(&sd, "TEST");
	uint8_t out[3];
	dstar_slow_frame(&sd, 0, out);
	if (memcmp(out, DSTAR_SYNC_DATA, 3) != 0) {
		fprintf(stderr, "dstar: sync frame mismatch\n");
		return -1;
	}
	dstar_slow_frame(&sd, 1, out); /* first text frame: tag 0x40 ^ 0x70 = 0x30 */
	if (out[0] != (uint8_t)(0x40 ^ 0x70)) {
		fprintf(stderr, "dstar: text scramble mismatch\n");
		return -1;
	}

	return 0;
}
