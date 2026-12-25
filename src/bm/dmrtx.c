/*
 * dmrtx.c — build the DMR bursts needed to TRANSMIT a voice stream:
 *   - voice LC header  (Full LC -> RS(12,9) -> BPTC(196,96) + slot type + sync)
 *   - terminator with LC
 *   - voice bursts A-F (AMBE + voice sync / embedded signalling)
 *
 * The FEC (Hamming, BPTC(196,96), Golay(20,8), QR(16,7), Reed-Solomon(12,9)),
 * the slot type, the Full LC and the embedded signalling are a C port of
 * MMDVMHost (https://github.com/g4klx/MMDVMHost) as read at commit
 * e7757d2bc825287318c8ca51f6039ba92f21fc08: Hamming.cpp, BPTC19696.cpp,
 * Golay2087.cpp, QR1676.cpp, RS129.cpp, DMRSlotType.cpp, DMRFullLC.cpp,
 * DMRLC.cpp, DMREmbeddedData.cpp, DMREMB.cpp and DMRDefines.h. Modified for
 * SmartSPOT (C, transmit side only); these sources were named here on
 * 2026-12-20 (docs/PROVENANCE.md).
 *
 * Those files carry these copyright lines:
 *   Hamming.cpp:         Copyright (C) 2015,2016,2025 by Jonathan Naylor G4KLX
 *   BPTC19696.cpp:       Copyright (C) 2012 by Ian Wraith
 *                        Copyright (C) 2015,2023,2025 by Jonathan Naylor G4KLX
 *   Golay2087.cpp:       Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   QR1676.cpp:          Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   RS129.cpp:           Copyright (C) 2015,2023,2025 by Jonathan Naylor G4KLX
 *   DMRSlotType.cpp:     Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   DMRFullLC.cpp:       Copyright (C) 2012 by Ian Wraith
 *                        Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   DMRLC.cpp:           Copyright (C) 2015,2016,2019,2021,2022,2023,2025 by Jonathan Naylor G4KLX
 *   DMREmbeddedData.cpp: Copyright (C) 2015,2016,2017,2023,2025 by Jonathan Naylor G4KLX
 *   DMREMB.cpp:          Copyright (C) 2015,2016,2023,2025 by Jonathan Naylor G4KLX
 *   DMRDefines.h:        Copyright (C) 2015,2016,2021,2025 by Jonathan Naylor G4KLX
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

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

/* ---- DMR constants (DMRDefines.h) ------------------------------------ */
#define DT_VOICE_LC_HEADER    0x01
#define DT_TERMINATOR_WITH_LC 0x02
#define FLCO_GROUP            0x00
#define DMR_COLOR_CODE        1

static const uint8_t VOICE_LC_HEADER_CRC_MASK[3]    = {0x96, 0x96, 0x96};
static const uint8_t TERMINATOR_WITH_LC_CRC_MASK[3] = {0x99, 0x99, 0x99};

/* ---- bit helpers (MSB first) ----------------------------------------- */
static void byte_to_bits(uint8_t b, bool *o)
{
	for (int i = 0; i < 8; i++)
		o[i] = (b >> (7 - i)) & 1;
}
static uint8_t bits_to_byte(const bool *o)
{
	uint8_t b = 0;
	for (int i = 0; i < 8; i++)
		b |= (uint8_t)(o[i] << (7 - i));
	return b;
}

/* ---- Hamming codes used by BPTC --------------------------------------- */
static void hamming_15_11_3(bool *d) /* fills d[11..14] */
{
	d[11] = d[0] ^ d[1] ^ d[2] ^ d[3] ^ d[5] ^ d[7] ^ d[8];
	d[12] = d[1] ^ d[2] ^ d[3] ^ d[4] ^ d[6] ^ d[8] ^ d[9];
	d[13] = d[2] ^ d[3] ^ d[4] ^ d[5] ^ d[7] ^ d[9] ^ d[10];
	d[14] = d[0] ^ d[1] ^ d[2] ^ d[4] ^ d[6] ^ d[7] ^ d[10];
}
static void hamming_13_9_3(bool *d) /* fills d[9..12] */
{
	d[9]  = d[0] ^ d[1] ^ d[3] ^ d[5] ^ d[6];
	d[10] = d[0] ^ d[1] ^ d[2] ^ d[4] ^ d[6] ^ d[7];
	d[11] = d[0] ^ d[1] ^ d[2] ^ d[3] ^ d[5] ^ d[7] ^ d[8];
	d[12] = d[0] ^ d[2] ^ d[4] ^ d[5] ^ d[8];
}

/* ---- BPTC(196,96) encode: in[12] payload -> burst[33] ---------------- */
static void bptc_encode(const uint8_t in[12], uint8_t out[DMR_FRAME_BYTES])
{
	bool data[96], deInter[196], raw[196];
	memset(deInter, 0, sizeof deInter);
	memset(raw, 0, sizeof raw);

	for (int i = 0; i < 12; i++)
		byte_to_bits(in[i], data + i * 8);

	/* Place the 96 data bits (MMDVMHost encodeExtractData positions). */
	unsigned pos = 0;
	for (unsigned a = 4;   a <= 11;  a++) deInter[a] = data[pos++];
	for (unsigned a = 16;  a <= 26;  a++) deInter[a] = data[pos++];
	for (unsigned a = 31;  a <= 41;  a++) deInter[a] = data[pos++];
	for (unsigned a = 46;  a <= 56;  a++) deInter[a] = data[pos++];
	for (unsigned a = 61;  a <= 71;  a++) deInter[a] = data[pos++];
	for (unsigned a = 76;  a <= 86;  a++) deInter[a] = data[pos++];
	for (unsigned a = 91;  a <= 101; a++) deInter[a] = data[pos++];
	for (unsigned a = 106; a <= 116; a++) deInter[a] = data[pos++];
	for (unsigned a = 121; a <= 131; a++) deInter[a] = data[pos++];

	/* Row Hamming(15,11,3), then column Hamming(13,9,3). */
	for (unsigned r = 0; r < 9; r++)
		hamming_15_11_3(deInter + r * 15 + 1);
	for (unsigned c = 0; c < 15; c++) {
		bool col[13];
		unsigned p = c + 1;
		for (unsigned a = 0; a < 13; a++) { col[a] = deInter[p]; p += 15; }
		hamming_13_9_3(col);
		p = c + 1;
		for (unsigned a = 0; a < 13; a++) { deInter[p] = col[a]; p += 15; }
	}

	/* Interleave. */
	for (unsigned a = 0; a < 196; a++)
		raw[(a * 181) % 196] = deInter[a];

	/* Pack into the burst, preserving the slot-type region (RMW on 12/20). */
	for (int i = 0; i < 12; i++)
		out[i] = bits_to_byte(raw + i * 8);
	uint8_t byte = bits_to_byte(raw + 96);
	out[12] = (out[12] & 0x3F) | ((byte >> 0) & 0xC0);
	out[20] = (out[20] & 0xFC) | ((byte >> 4) & 0x03);
	for (int i = 0; i < 12; i++)
		out[21 + i] = bits_to_byte(raw + 100 + i * 8);
}

/* ---- Golay(20,8) for the slot type ----------------------------------- */
static const unsigned ENCODING_TABLE_2087[256] = {
	0x0000,0xB08E,0xE093,0x501D,0x70A9,0xC027,0x903A,0x20B4,0x60DC,0xD052,0x804F,0x30C1,
	0x1075,0xA0FB,0xF0E6,0x4068,0x7036,0xC0B8,0x90A5,0x202B,0x009F,0xB011,0xE00C,0x5082,
	0x10EA,0xA064,0xF079,0x40F7,0x6043,0xD0CD,0x80D0,0x305E,0xD06C,0x60E2,0x30FF,0x8071,
	0xA0C5,0x104B,0x4056,0xF0D8,0xB0B0,0x003E,0x5023,0xE0AD,0xC019,0x7097,0x208A,0x9004,
	0xA05A,0x10D4,0x40C9,0xF047,0xD0F3,0x607D,0x3060,0x80EE,0xC086,0x7008,0x2015,0x909B,
	0xB02F,0x00A1,0x50BC,0xE032,0x90D9,0x2057,0x704A,0xC0C4,0xE070,0x50FE,0x00E3,0xB06D,
	0xF005,0x408B,0x1096,0xA018,0x80AC,0x3022,0x603F,0xD0B1,0xE0EF,0x5061,0x007C,0xB0F2,
	0x9046,0x20C8,0x70D5,0xC05B,0x8033,0x30BD,0x60A0,0xD02E,0xF09A,0x4014,0x1009,0xA087,
	0x40B5,0xF03B,0xA026,0x10A8,0x301C,0x8092,0xD08F,0x6001,0x2069,0x90E7,0xC0FA,0x7074,
	0x50C0,0xE04E,0xB053,0x00DD,0x3083,0x800D,0xD010,0x609E,0x402A,0xF0A4,0xA0B9,0x1037,
	0x505F,0xE0D1,0xB0CC,0x0042,0x20F6,0x9078,0xC065,0x70EB,0xA03D,0x10B3,0x40AE,0xF020,
	0xD094,0x601A,0x3007,0x8089,0xC0E1,0x706F,0x2072,0x90FC,0xB048,0x00C6,0x50DB,0xE055,
	0xD00B,0x6085,0x3098,0x8016,0xA0A2,0x102C,0x4031,0xF0BF,0xB0D7,0x0059,0x5044,0xE0CA,
	0xC07E,0x70F0,0x20ED,0x9063,0x7051,0xC0DF,0x90C2,0x204C,0x00F8,0xB076,0xE06B,0x50E5,
	0x108D,0xA003,0xF01E,0x4090,0x6024,0xD0AA,0x80B7,0x3039,0x0067,0xB0E9,0xE0F4,0x507A,
	0x70CE,0xC040,0x905D,0x20D3,0x60BB,0xD035,0x8028,0x30A6,0x1012,0xA09C,0xF081,0x400F,
	0x30E4,0x806A,0xD077,0x60F9,0x404D,0xF0C3,0xA0DE,0x1050,0x5038,0xE0B6,0xB0AB,0x0025,
	0x2091,0x901F,0xC002,0x708C,0x40D2,0xF05C,0xA041,0x10CF,0x307B,0x80F5,0xD0E8,0x6066,
	0x200E,0x9080,0xC09D,0x7013,0x50A7,0xE029,0xB034,0x00BA,0xE088,0x5006,0x001B,0xB095,
	0x9021,0x20AF,0x70B2,0xC03C,0x8054,0x30DA,0x60C7,0xD049,0xF0FD,0x4073,0x106E,0xA0E0,
	0x90BE,0x2030,0x702D,0xC0A3,0xE017,0x5099,0x0084,0xB00A,0xF062,0x40EC,0x10F1,0xA07F,
	0x80CB,0x3045,0x6058,0xD0D6};

static void slot_type_insert(uint8_t *burst, uint8_t cc, uint8_t dt)
{
	uint8_t st[3];
	st[0] = (uint8_t)((cc << 4) | (dt & 0x0F));
	unsigned cksum = ENCODING_TABLE_2087[st[0]];
	st[1] = cksum & 0xFF;
	st[2] = cksum >> 8;

	burst[12] = (burst[12] & 0xC0) | ((st[0] >> 2) & 0x3F);
	burst[13] = (burst[13] & 0x0F) | ((st[0] << 6) & 0xC0) | ((st[1] >> 2) & 0x30);
	burst[19] = (burst[19] & 0xF0) | ((st[1] >> 2) & 0x0F);
	burst[20] = (burst[20] & 0x03) | ((st[1] << 6) & 0xC0) | ((st[2] >> 2) & 0x3C);
}

/* ---- Reed-Solomon(12,9) over GF(256) for the Full LC ------------------ */
static const uint8_t RS_EXP[] = {
	0x01,0x02,0x04,0x08,0x10,0x20,0x40,0x80,0x1D,0x3A,0x74,0xE8,0xCD,0x87,0x13,0x26,
	0x4C,0x98,0x2D,0x5A,0xB4,0x75,0xEA,0xC9,0x8F,0x03,0x06,0x0C,0x18,0x30,0x60,0xC0,
	0x9D,0x27,0x4E,0x9C,0x25,0x4A,0x94,0x35,0x6A,0xD4,0xB5,0x77,0xEE,0xC1,0x9F,0x23,
	0x46,0x8C,0x05,0x0A,0x14,0x28,0x50,0xA0,0x5D,0xBA,0x69,0xD2,0xB9,0x6F,0xDE,0xA1,
	0x5F,0xBE,0x61,0xC2,0x99,0x2F,0x5E,0xBC,0x65,0xCA,0x89,0x0F,0x1E,0x3C,0x78,0xF0,
	0xFD,0xE7,0xD3,0xBB,0x6B,0xD6,0xB1,0x7F,0xFE,0xE1,0xDF,0xA3,0x5B,0xB6,0x71,0xE2,
	0xD9,0xAF,0x43,0x86,0x11,0x22,0x44,0x88,0x0D,0x1A,0x34,0x68,0xD0,0xBD,0x67,0xCE,
	0x81,0x1F,0x3E,0x7C,0xF8,0xED,0xC7,0x93,0x3B,0x76,0xEC,0xC5,0x97,0x33,0x66,0xCC,
	0x85,0x17,0x2E,0x5C,0xB8,0x6D,0xDA,0xA9,0x4F,0x9E,0x21,0x42,0x84,0x15,0x2A,0x54,
	0xA8,0x4D,0x9A,0x29,0x52,0xA4,0x55,0xAA,0x49,0x92,0x39,0x72,0xE4,0xD5,0xB7,0x73,
	0xE6,0xD1,0xBF,0x63,0xC6,0x91,0x3F,0x7E,0xFC,0xE5,0xD7,0xB3,0x7B,0xF6,0xF1,0xFF,
	0xE3,0xDB,0xAB,0x4B,0x96,0x31,0x62,0xC4,0x95,0x37,0x6E,0xDC,0xA5,0x57,0xAE,0x41,
	0x82,0x19,0x32,0x64,0xC8,0x8D,0x07,0x0E,0x1C,0x38,0x70,0xE0,0xDD,0xA7,0x53,0xA6,
	0x51,0xA2,0x59,0xB2,0x79,0xF2,0xF9,0xEF,0xC3,0x9B,0x2B,0x56,0xAC,0x45,0x8A,0x09,
	0x12,0x24,0x48,0x90,0x3D,0x7A,0xF4,0xF5,0xF7,0xF3,0xFB,0xEB,0xCB,0x8B,0x0B,0x16,
	0x2C,0x58,0xB0,0x7D,0xFA,0xE9,0xCF,0x83,0x1B,0x36,0x6C,0xD8,0xAD,0x47,0x8E,0x01,
	0x02,0x04,0x08,0x10,0x20,0x40,0x80,0x1D,0x3A,0x74,0xE8,0xCD,0x87,0x13,0x26,0x4C,
	0x98,0x2D,0x5A,0xB4,0x75,0xEA,0xC9,0x8F,0x03,0x06,0x0C,0x18,0x30,0x60,0xC0,0x9D,
	0x27,0x4E,0x9C,0x25,0x4A,0x94,0x35,0x6A,0xD4,0xB5,0x77,0xEE,0xC1,0x9F,0x23,0x46,
	0x8C,0x05,0x0A,0x14,0x28,0x50,0xA0,0x5D,0xBA,0x69,0xD2,0xB9,0x6F,0xDE,0xA1,0x5F,
	0xBE,0x61,0xC2,0x99,0x2F,0x5E,0xBC,0x65,0xCA,0x89,0x0F,0x1E,0x3C,0x78,0xF0,0xFD,
	0xE7,0xD3,0xBB,0x6B,0xD6,0xB1,0x7F,0xFE,0xE1,0xDF,0xA3,0x5B,0xB6,0x71,0xE2,0xD9,
	0xAF,0x43,0x86,0x11,0x22,0x44,0x88,0x0D,0x1A,0x34,0x68,0xD0,0xBD,0x67,0xCE,0x81,
	0x1F,0x3E,0x7C,0xF8,0xED,0xC7,0x93,0x3B,0x76,0xEC,0xC5,0x97,0x33,0x66,0xCC,0x85,
	0x17,0x2E,0x5C,0xB8,0x6D,0xDA,0xA9,0x4F,0x9E,0x21,0x42,0x84,0x15,0x2A,0x54,0xA8,
	0x4D,0x9A,0x29,0x52,0xA4,0x55,0xAA,0x49,0x92,0x39,0x72,0xE4,0xD5,0xB7,0x73,0xE6,
	0xD1,0xBF,0x63,0xC6,0x91,0x3F,0x7E,0xFC,0xE5,0xD7,0xB3,0x7B,0xF6,0xF1,0xFF,0xE3,
	0xDB,0xAB,0x4B,0x96,0x31,0x62,0xC4,0x95,0x37,0x6E,0xDC,0xA5,0x57,0xAE,0x41,0x82,
	0x19,0x32,0x64,0xC8,0x8D,0x07,0x0E,0x1C,0x38,0x70,0xE0,0xDD,0xA7,0x53,0xA6,0x51,
	0xA2,0x59,0xB2,0x79,0xF2,0xF9,0xEF,0xC3,0x9B,0x2B,0x56,0xAC,0x45,0x8A,0x09,0x12,
	0x24,0x48,0x90,0x3D,0x7A,0xF4,0xF5,0xF7,0xF3,0xFB,0xEB,0xCB,0x8B,0x0B,0x16,0x2C,
	0x58,0xB0,0x7D,0xFA,0xE9,0xCF,0x83,0x1B,0x36,0x6C,0xD8,0xAD,0x47,0x8E,0x01,0x00};
static const uint8_t RS_LOG[] = {
	0x00,0x00,0x01,0x19,0x02,0x32,0x1A,0xC6,0x03,0xDF,0x33,0xEE,0x1B,0x68,0xC7,0x4B,
	0x04,0x64,0xE0,0x0E,0x34,0x8D,0xEF,0x81,0x1C,0xC1,0x69,0xF8,0xC8,0x08,0x4C,0x71,
	0x05,0x8A,0x65,0x2F,0xE1,0x24,0x0F,0x21,0x35,0x93,0x8E,0xDA,0xF0,0x12,0x82,0x45,
	0x1D,0xB5,0xC2,0x7D,0x6A,0x27,0xF9,0xB9,0xC9,0x9A,0x09,0x78,0x4D,0xE4,0x72,0xA6,
	0x06,0xBF,0x8B,0x62,0x66,0xDD,0x30,0xFD,0xE2,0x98,0x25,0xB3,0x10,0x91,0x22,0x88,
	0x36,0xD0,0x94,0xCE,0x8F,0x96,0xDB,0xBD,0xF1,0xD2,0x13,0x5C,0x83,0x38,0x46,0x40,
	0x1E,0x42,0xB6,0xA3,0xC3,0x48,0x7E,0x6E,0x6B,0x3A,0x28,0x54,0xFA,0x85,0xBA,0x3D,
	0xCA,0x5E,0x9B,0x9F,0x0A,0x15,0x79,0x2B,0x4E,0xD4,0xE5,0xAC,0x73,0xF3,0xA7,0x57,
	0x07,0x70,0xC0,0xF7,0x8C,0x80,0x63,0x0D,0x67,0x4A,0xDE,0xED,0x31,0xC5,0xFE,0x18,
	0xE3,0xA5,0x99,0x77,0x26,0xB8,0xB4,0x7C,0x11,0x44,0x92,0xD9,0x23,0x20,0x89,0x2E,
	0x37,0x3F,0xD1,0x5B,0x95,0xBC,0xCF,0xCD,0x90,0x87,0x97,0xB2,0xDC,0xFC,0xBE,0x61,
	0xF2,0x56,0xD3,0xAB,0x14,0x2A,0x5D,0x9E,0x84,0x3C,0x39,0x53,0x47,0x6D,0x41,0xA2,
	0x1F,0x2D,0x43,0xD8,0xB7,0x7B,0xA4,0x76,0xC4,0x17,0x49,0xEC,0x7F,0x0C,0x6F,0xF6,
	0x6C,0xA1,0x3B,0x52,0x29,0x9D,0x55,0xAA,0xFB,0x60,0x86,0xB1,0xBB,0xCC,0x3E,0x5A,
	0xCB,0x59,0x5F,0xB0,0x9C,0xA9,0xA0,0x51,0x0B,0xF5,0x16,0xEB,0x7A,0x75,0x2C,0xD7,
	0x4F,0xAE,0xD5,0xE9,0xE6,0xE7,0xAD,0xE8,0x74,0xD6,0xF4,0xEA,0xA8,0x50,0x58,0xAF};

static const uint8_t RS_POLY[3] = {64, 56, 14}; /* NPAR=3 generator coeffs */

static uint8_t gmult(uint8_t a, uint8_t b)
{
	if (a == 0 || b == 0)
		return 0;
	return RS_EXP[RS_LOG[a] + RS_LOG[b]];
}

static void rs129_encode(const uint8_t *msg, unsigned nbytes, uint8_t parity[3])
{
	parity[0] = parity[1] = parity[2] = 0;
	for (unsigned i = 0; i < nbytes; i++) {
		uint8_t dbyte = msg[i] ^ parity[2];
		parity[2] = parity[1] ^ gmult(RS_POLY[2], dbyte);
		parity[1] = parity[0] ^ gmult(RS_POLY[1], dbyte);
		parity[0] = gmult(RS_POLY[0], dbyte);
	}
}

/* ---- public burst builders ------------------------------------------- */

#define FLCO_UNIT 0x03            /* private (unit-to-unit) call */

static void build_lc(uint32_t src, uint32_t dst, uint8_t dt, int priv,
		     const uint8_t crc_mask[3], uint8_t burst[DMR_FRAME_BYTES])
{
	uint8_t lc[12];
	lc[0] = priv ? FLCO_UNIT : FLCO_GROUP; /* PF/R clear */
	lc[1] = 0x00;                  /* FID */
	lc[2] = 0x00;                  /* options */
	lc[3] = (dst >> 16) & 0xFF;    /* dst (TG) */
	lc[4] = (dst >> 8) & 0xFF;
	lc[5] = dst & 0xFF;
	lc[6] = (src >> 16) & 0xFF;    /* src */
	lc[7] = (src >> 8) & 0xFF;
	lc[8] = src & 0xFF;

	uint8_t parity[3];
	rs129_encode(lc, 9, parity);
	lc[9]  = parity[2] ^ crc_mask[0];
	lc[10] = parity[1] ^ crc_mask[1];
	lc[11] = parity[0] ^ crc_mask[2];

	memset(burst, 0, DMR_FRAME_BYTES);
	bptc_encode(lc, burst);
	slot_type_insert(burst, DMR_COLOR_CODE, dt);
	dmr_insert_sync(burst, DMR_BS_DATA_SYNC);
}

void dmr_build_lc_header(uint32_t src, uint32_t dst, int priv, uint8_t burst[DMR_FRAME_BYTES])
{
	build_lc(src, dst, DT_VOICE_LC_HEADER, priv, VOICE_LC_HEADER_CRC_MASK, burst);
}

void dmr_build_terminator(uint32_t src, uint32_t dst, int priv, uint8_t burst[DMR_FRAME_BYTES])
{
	build_lc(src, dst, DT_TERMINATOR_WITH_LC, priv, TERMINATOR_WITH_LC_CRC_MASK, burst);
}

void dmr_build_voice(const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
		     int is_sync, uint8_t burst[DMR_FRAME_BYTES])
{
	dmr_pack_ambe(ambe, burst);
	if (is_sync)
		dmr_insert_sync(burst, DMR_BS_AUDIO_SYNC); /* burst A */
	/* Bursts B-F carry embedded signalling here; left null for now. */
}

/* ---- embedded LC + Talker Alias (bursts B-E) ------------------------- */
/* Ports MMDVMHost CDMREmbeddedData (BPTC 128/72 via Hamming(16,11,4) + 5-bit
 * CRC) and CDMREMB (EMB = CC|PI|LCSS via QR(16,7)). */

#define FLCO_UNIT 0x03
#define FLCO_TA_HEADER 0x04

static void hamming_16_11_4(bool *d) /* fills d[11..15] */
{
	d[11] = d[0] ^ d[1] ^ d[2] ^ d[3] ^ d[5] ^ d[7] ^ d[8];
	d[12] = d[1] ^ d[2] ^ d[3] ^ d[4] ^ d[6] ^ d[8] ^ d[9];
	d[13] = d[2] ^ d[3] ^ d[4] ^ d[5] ^ d[7] ^ d[9] ^ d[10];
	d[14] = d[0] ^ d[1] ^ d[2] ^ d[4] ^ d[6] ^ d[7] ^ d[10];
	d[15] = d[0] ^ d[2] ^ d[5] ^ d[6] ^ d[8] ^ d[9] ^ d[10];
}

static const unsigned ENCODING_TABLE_1676[128] = {
	0x0000,0x0273,0x04E5,0x0696,0x09C9,0x0BBA,0x0D2C,0x0F5F,0x11E2,0x1391,0x1507,0x1774,
	0x182B,0x1A58,0x1CCE,0x1EBD,0x21B7,0x23C4,0x2552,0x2721,0x287E,0x2A0D,0x2C9B,0x2EE8,
	0x3055,0x3226,0x34B0,0x36C3,0x399C,0x3BEF,0x3D79,0x3F0A,0x411E,0x436D,0x45FB,0x4788,
	0x48D7,0x4AA4,0x4C32,0x4E41,0x50FC,0x528F,0x5419,0x566A,0x5935,0x5B46,0x5DD0,0x5FA3,
	0x60A9,0x62DA,0x644C,0x663F,0x6960,0x6B13,0x6D85,0x6FF6,0x714B,0x7338,0x75AE,0x77DD,
	0x7882,0x7AF1,0x7C67,0x7E14,0x804F,0x823C,0x84AA,0x86D9,0x8986,0x8BF5,0x8D63,0x8F10,
	0x91AD,0x93DE,0x9548,0x973B,0x9864,0x9A17,0x9C81,0x9EF2,0xA1F8,0xA38B,0xA51D,0xA76E,
	0xA831,0xAA42,0xACD4,0xAEA7,0xB01A,0xB269,0xB4FF,0xB68C,0xB9D3,0xBBA0,0xBD36,0xBF45,
	0xC151,0xC322,0xC5B4,0xC7C7,0xC898,0xCAEB,0xCC7D,0xCE0E,0xD0B3,0xD2C0,0xD456,0xD625,
	0xD97A,0xDB09,0xDD9F,0xDFEC,0xE0E6,0xE295,0xE403,0xE670,0xE92F,0xEB5C,0xEDCA,0xEFB9,
	0xF104,0xF377,0xF5E1,0xF792,0xF8CD,0xFABE,0xFC28,0xFE5B};

/* Encode a 9-byte embedded LC block into 128 on-air bits. */
static void emb_encode(const uint8_t lc9[9], bool raw[128])
{
	bool md[72];
	for (int i = 0; i < 72; i++)
		md[i] = dmr_get_bit(lc9, (unsigned)i);
	unsigned crc = 0;
	for (int i = 0; i < 9; i++)
		crc += lc9[i];
	crc %= 31;

	bool data[128];
	memset(data, 0, sizeof data);
	data[106] = crc & 0x01; data[90] = (crc & 0x02) != 0; data[74] = (crc & 0x04) != 0;
	data[58]  = (crc & 0x08) != 0; data[42] = (crc & 0x10) != 0;

	int b = 0;
	for (int a = 0;  a < 11;  a++) data[a] = md[b++];
	for (int a = 16; a < 27;  a++) data[a] = md[b++];
	for (int a = 32; a < 42;  a++) data[a] = md[b++];
	for (int a = 48; a < 58;  a++) data[a] = md[b++];
	for (int a = 64; a < 74;  a++) data[a] = md[b++];
	for (int a = 80; a < 90;  a++) data[a] = md[b++];
	for (int a = 96; a < 106; a++) data[a] = md[b++];

	for (int a = 0; a < 112; a += 16)
		hamming_16_11_4(data + a);
	for (int a = 0; a < 16; a++)
		data[a + 112] = data[a] ^ data[a+16] ^ data[a+32] ^ data[a+48] ^ data[a+64] ^ data[a+80] ^ data[a+96];

	b = 0;
	for (int a = 0; a < 128; a++) { raw[a] = data[b]; b += 16; if (b > 127) b -= 127; }
}

/* EMB (CC|PI|LCSS) via QR(16,7), into the outer nibbles of the sync field. */
static void emb_into_burst(uint8_t burst[DMR_FRAME_BYTES], uint8_t cc, uint8_t lcss)
{
	uint8_t e[2];
	e[0] = (uint8_t)(((cc << 4) & 0xF0) | ((lcss << 1) & 0x06));
	e[1] = 0;
	unsigned v = (e[0] >> 1) & 0x7F;
	unsigned cksum = ENCODING_TABLE_1676[v];
	e[0] = cksum >> 8;
	e[1] = cksum & 0xFF;
	burst[13] = (burst[13] & 0xF0) | ((e[0] >> 4) & 0x0F);
	burst[14] = (burst[14] & 0x0F) | ((e[0] << 4) & 0xF0);
	burst[18] = (burst[18] & 0xF0) | ((e[1] >> 4) & 0x0F);
	burst[19] = (burst[19] & 0x0F) | ((e[1] << 4) & 0xF0);
}

/* One 32-bit embedded-data fragment (frag 0..3) into the centre of the field. */
static void frag_into_burst(uint8_t burst[DMR_FRAME_BYTES], const bool raw[128], int frag)
{
	bool bits[40];
	memset(bits, 0, sizeof bits);
	memcpy(bits + 4, raw + frag * 32, 32 * sizeof(bool));
	uint8_t by[5];
	for (int i = 0; i < 5; i++) by[i] = bits_to_byte(bits + i * 8);
	burst[14] = (burst[14] & 0xF0) | (by[0] & 0x0F);
	burst[15] = by[1];
	burst[16] = by[2];
	burst[17] = by[3];
	burst[18] = (burst[18] & 0x0F) | (by[4] & 0xF0);
}

/* Build the 9-byte Talker Alias header block (7-bit format, up to 8 chars). */
static void build_ta_header(const char *cs, uint8_t blk[9])
{
	memset(blk, 0, 9);
	blk[0] = FLCO_TA_HEADER;
	int n = 0;
	while (cs[n] && n < 8) n++;
	int bi = 2; /* format(2 bits)=00 already; length next */
	for (int k = 4; k >= 0; k--) { if ((n >> k) & 1) blk[1 + bi / 8] |= (0x80 >> (bi % 8)); bi++; }
	for (int i = 0; i < n; i++) {
		uint8_t c = (uint8_t)cs[i] & 0x7F;
		for (int k = 6; k >= 0; k--) { if ((c >> k) & 1) blk[1 + bi / 8] |= (0x80 >> (bi % 8)); bi++; }
	}
}

void dmr_emb_init(dmr_emb_t *e, uint32_t src, uint32_t dst, int priv, const char *callsign)
{
	uint8_t lc[9];
	lc[0] = priv ? FLCO_UNIT : FLCO_GROUP;
	lc[1] = 0; lc[2] = 0;
	lc[3] = (dst >> 16) & 0xFF; lc[4] = (dst >> 8) & 0xFF; lc[5] = dst & 0xFF;
	lc[6] = (src >> 16) & 0xFF; lc[7] = (src >> 8) & 0xFF; lc[8] = src & 0xFF;
	emb_encode(lc, e->raw_lc);

	e->has_ta = (callsign && callsign[0]) ? 1 : 0;
	if (e->has_ta) {
		uint8_t ta[9];
		build_ta_header(callsign, ta);
		emb_encode(ta, e->raw_ta);
	}
	e->block = e->has_ta; /* send TA first (superframe 1) so short overs carry it */
	e->cur = e->has_ta ? e->raw_ta : e->raw_lc;
}

void dmr_emb_build_voice(dmr_emb_t *e, int vseq, uint8_t cc,
			 const uint8_t ambe[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES],
			 uint8_t burst[DMR_FRAME_BYTES])
{
	dmr_pack_ambe(ambe, burst);
	if (vseq == 0) { /* burst A: voice sync; choose this superframe's LC block */
		dmr_insert_sync(burst, DMR_BS_AUDIO_SYNC);
		e->cur = (e->has_ta && e->block) ? e->raw_ta : e->raw_lc;
		e->block ^= 1;
		return;
	}
	if (vseq >= 1 && vseq <= 4) { /* bursts B-E: EMB + one LC fragment */
		uint8_t lcss = (vseq == 1) ? 1 : (vseq == 4) ? 2 : 3;
		emb_into_burst(burst, cc, lcss);
		frag_into_burst(burst, e->cur, vseq - 1);
	} else { /* burst F: null embedded signalling */
		emb_into_burst(burst, cc, 0);
	}
}

/* ---- self-test: BPTC encode->decode round-trip of an LC header -------- */

/* Inverse of bptc_encode (no error correction): burst -> 12 payload bytes. */
static void bptc_decode(const uint8_t burst[DMR_FRAME_BYTES], uint8_t out12[12])
{
	bool raw[196], deInter[196], data[96];
	memset(raw, 0, sizeof raw);

	for (int i = 0; i < 12; i++)
		for (int j = 0; j < 8; j++)
			raw[i * 8 + j] = (burst[i] >> (7 - j)) & 1;
	raw[96] = (burst[12] >> 7) & 1;
	raw[97] = (burst[12] >> 6) & 1;
	/* raw[98] and raw[99] are data bits too (deInter[98] and [111]); bptc_encode
	 * puts them in bits 1 and 0 of burst[20], as MMDVMHost's BPTC19696 does. */
	raw[98] = (burst[20] >> 1) & 1;
	raw[99] = burst[20] & 1;
	for (int i = 0; i < 12; i++)
		for (int j = 0; j < 8; j++)
			raw[100 + i * 8 + j] = (burst[21 + i] >> (7 - j)) & 1;

	for (unsigned a = 0; a < 196; a++)
		deInter[a] = raw[(a * 181) % 196];

	unsigned pos = 0;
	for (unsigned a = 4;   a <= 11;  a++) data[pos++] = deInter[a];
	for (unsigned a = 16;  a <= 26;  a++) data[pos++] = deInter[a];
	for (unsigned a = 31;  a <= 41;  a++) data[pos++] = deInter[a];
	for (unsigned a = 46;  a <= 56;  a++) data[pos++] = deInter[a];
	for (unsigned a = 61;  a <= 71;  a++) data[pos++] = deInter[a];
	for (unsigned a = 76;  a <= 86;  a++) data[pos++] = deInter[a];
	for (unsigned a = 91;  a <= 101; a++) data[pos++] = deInter[a];
	for (unsigned a = 106; a <= 116; a++) data[pos++] = deInter[a];
	for (unsigned a = 121; a <= 131; a++) data[pos++] = deInter[a];

	for (int i = 0; i < 12; i++)
		out12[i] = bits_to_byte(data + i * 8);
}

/* Inverse of emb_encode (no error correction): 128 bits -> 9-byte LC block. */
static void emb_decode(const bool raw[128], uint8_t lc9[9])
{
	bool data[128];
	int b = 0;
	for (int a = 0; a < 128; a++) { data[b] = raw[a]; b += 16; if (b > 127) b -= 127; }
	bool md[72];
	int x = 0;
	for (int a = 0;  a < 11;  a++) md[x++] = data[a];
	for (int a = 16; a < 27;  a++) md[x++] = data[a];
	for (int a = 32; a < 42;  a++) md[x++] = data[a];
	for (int a = 48; a < 58;  a++) md[x++] = data[a];
	for (int a = 64; a < 74;  a++) md[x++] = data[a];
	for (int a = 80; a < 90;  a++) md[x++] = data[a];
	for (int a = 96; a < 106; a++) md[x++] = data[a];
	for (int i = 0; i < 9; i++) {
		uint8_t by = 0;
		for (int k = 0; k < 8; k++) by = (uint8_t)((by << 1) | (md[i * 8 + k] ? 1 : 0));
		lc9[i] = by;
	}
}

/* Decode a 7-bit TA header block back to its string (verifies build_ta_header). */
static void ta_decode(const uint8_t blk[9], char *out, int cap)
{
	const uint8_t *p = blk + 1; /* 64-bit field */
	int len = 0;
	for (int bi = 2; bi <= 6; bi++)
		len = (len << 1) | ((p[bi / 8] >> (7 - bi % 8)) & 1);
	int bi = 7, o = 0;
	for (int i = 0; i < len && o + 1 < cap; i++) {
		uint8_t c = 0;
		for (int k = 0; k < 7; k++, bi++)
			c = (uint8_t)((c << 1) | ((p[bi / 8] >> (7 - bi % 8)) & 1));
		out[o++] = (char)c;
	}
	out[o] = '\0';
}

int dmr_tx_selftest(void)
{
	uint32_t src = 1234567, dst = 9990;
	uint8_t burst[DMR_FRAME_BYTES], out[12];

	/* Embedded Talker Alias round-trip. */
	uint8_t ta[9];
	build_ta_header("N0CALL", ta);
	bool eraw[128];
	emb_encode(ta, eraw);
	uint8_t ta_back[9];
	emb_decode(eraw, ta_back);
	char cs[16];
	ta_decode(ta_back, cs, sizeof cs);
	int ta_ok = (memcmp(ta, ta_back, 9) == 0) && (strcmp(cs, "N0CALL") == 0);
	printf("embedded TA: FLCO=0x%02x len/chars -> '%s' %s\n",
	       ta_back[0], cs, ta_ok ? "ok" : "BAD");

	/* Burst-level: build voice bursts B-E, pull the fragments back out of the
	 * burst bytes, reassemble, and recover the TA — verifies frag placement. */
	dmr_emb_t e;
	dmr_emb_init(&e, src, dst, 0, "N0CALL");
	uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
	memset(am, 0, sizeof am);
	uint8_t bu[DMR_FRAME_BYTES];
	dmr_emb_build_voice(&e, 0, 1, am, bu); /* burst A: selects TA block for B-E */
	bool raw2[128];
	for (int v = 1; v <= 4; v++) {
		dmr_emb_build_voice(&e, v, 1, am, bu);
		uint8_t by[5] = { (uint8_t)(bu[14] & 0x0F), bu[15], bu[16], bu[17], (uint8_t)(bu[18] & 0xF0) };
		bool bits[40];
		for (int i = 0; i < 5; i++) byte_to_bits(by[i], bits + i * 8);
		memcpy(raw2 + (v - 1) * 32, bits + 4, 32 * sizeof(bool));
	}
	uint8_t ta2[9];
	emb_decode(raw2, ta2);
	char cs2[16];
	ta_decode(ta2, cs2, sizeof cs2);
	int burst_ok = (strcmp(cs2, "N0CALL") == 0);
	printf("burst-level TA: bursts B-E -> '%s' %s\n", cs2, burst_ok ? "ok" : "BAD");
	ta_ok = ta_ok && burst_ok;

	dmr_build_lc_header(src, dst, 0, burst);
	bptc_decode(burst, out);

	uint32_t ddst = ((uint32_t)out[3] << 16) | (out[4] << 8) | out[5];
	uint32_t dsrc = ((uint32_t)out[6] << 16) | (out[7] << 8) | out[8];

	/* Verify the RS(12,9) parity: re-encode the 9 LC bytes and compare to the
	 * stored parity XOR the voice-LC-header CRC mask. */
	uint8_t parity[3];
	rs129_encode(out, 9, parity);
	int rs_ok = (out[9]  == (parity[2] ^ VOICE_LC_HEADER_CRC_MASK[0])) &&
		    (out[10] == (parity[1] ^ VOICE_LC_HEADER_CRC_MASK[1])) &&
		    (out[11] == (parity[0] ^ VOICE_LC_HEADER_CRC_MASK[2]));

	int ok = (out[0] == FLCO_GROUP) && (ddst == dst) && (dsrc == src) && rs_ok && ta_ok;
	printf("LC header: FLCO=0x%02x dst=%u src=%u RS=%s -> %s\n",
	       out[0], ddst, dsrc, rs_ok ? "ok" : "BAD", ok ? "PASS" : "FAIL");
	return ok ? 0 : 1;
}
