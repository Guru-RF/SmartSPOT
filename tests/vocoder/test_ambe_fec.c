/* test_ambe_fec.c — the FEC/interleave layer (src/vocoder/ambe_fec.c).
 *
 * Checks it against things it did not produce itself:
 *   - four frames that amateur DV software has carried for years as the
 *     vocoder chip's "nothing to say" output (they must be valid code words);
 *   - the AMBE+2 <-> YSF conversion in src/ysf/ysf_frame.c, which is ported
 *     from MMDVMHost and regenerates the same Golay words and scrambler from
 *     the information bits — an implementation written independently of this one;
 *   - the D-STAR null frame the D-STAR backend already sends (dstar_frame.c).
 */
#include "t.h"

#include <math.h>

#include "../../src/vocoder/ambe_fec.h"
#include "../../src/vocoder/vocoder_kat.h"
#include "../../src/dstar/dstar_frame.h"
#include "../../src/ysf/ysf_frame.h"

#define A2 SSV_CODEC_AMBE2_3600X2450
#define DS SSV_CODEC_AMBE_3600X2400

static uint32_t rnd_state = 0x1234567u;
static uint32_t rnd(void)
{
	rnd_state = rnd_state * 1664525u + 1013904223u;
	return rnd_state >> 8;
}

static void flip(uint8_t f[9], int bit) { f[bit / 8] ^= (uint8_t)(0x80 >> (bit % 8)); }

static void known_vectors(void)
{
	static const struct {
		const char *name; int codec; const uint8_t *v;
		unsigned u0, u1; uint32_t c; int b0;
	} k[] = {
		{ "AMBE+2 silence", A2, AMBE2_SILENCE,      0xF80, 0x1A9, 0x13F19C1, 124 },
		{ "AMBE+2 erasure", A2, AMBE2_NULL,         0xF00, 0x000, 0x0000000, 120 },
		{ "D-STAR null",    DS, AMBE_DSTAR_NULL,    0xF85, 0x4AA, 0x0C2A2EC, -1 },
		{ "D-STAR silence", DS, AMBE_DSTAR_SILENCE, 0xF00, 0x8AB, 0x00282AC, -1 },
	};
	static const uint8_t bytes[4][9] = {
		{ 0xB9, 0xE8, 0x81, 0x52, 0x61, 0x73, 0x00, 0x2A, 0x6B },
		{ 0xAC, 0xAA, 0x40, 0x20, 0x00, 0x44, 0x40, 0x80, 0x80 },
		{ 0x9E, 0x8D, 0x32, 0x88, 0x26, 0x1A, 0x3F, 0x61, 0xE8 },
		{ 0xB2, 0x4D, 0x22, 0x48, 0xC0, 0x16, 0x28, 0x26, 0xC8 },
	};
	T_CASE("known vectors are valid code words");
	for (int i = 0; i < 4; i++) {
		ambe_fec_t f;
		uint8_t back[9];
		T_CHECK_MSG(!memcmp(k[i].v, bytes[i], 9), "%s constant changed", k[i].name);
		T_CHECK_MSG(ambe_fec_unpack(k[i].codec, k[i].v, &f) == 0, "%s has FEC errors", k[i].name);
		T_EQ(f.errs_c0, 0);
		T_EQ(f.errs_c1, 0);
		T_EQ(f.u0, k[i].u0);
		T_EQ(f.u1, k[i].u1);
		T_EQ(f.c, k[i].c);
		T_EQ(ambe_fec_pack(k[i].codec, &f, back), 0);
		T_CHECK_MSG(!memcmp(back, k[i].v, 9), "%s does not repack bit-exactly", k[i].name);
		T_EQ(ambe_fec_errors(k[i].codec, k[i].v), 0);
		if (k[i].b0 >= 0)
			T_EQ(ambe2_b0(&f), k[i].b0);
	}
	/* The D-STAR backend's own end-of-over frame is the same null frame. */
	T_CHECK(!memcmp(DSTAR_NULL_AMBE, AMBE_DSTAR_NULL, 9));
}

static void not_frames(void)
{
	static const uint8_t zero[9] = { 0 };
	uint8_t ones[9];
	memset(ones, 0xFF, sizeof ones);
	T_CASE("things that are not frames are told apart");
	T_CHECK(ambe_fec_errors(A2, zero) > 0);  /* what BrandMeister used to pad with */
	T_CHECK(ambe_fec_errors(DS, zero) > 0);
	T_CHECK(ambe_fec_errors(A2, ones) > 0);
	T_CHECK(ambe_fec_errors(DS, ones) > 0);
	/* a frame of one codec handed to the other */
	T_CHECK(ambe_fec_errors(A2, AMBE_DSTAR_NULL) > 0);
	T_CHECK(ambe_fec_errors(A2, AMBE_DSTAR_SILENCE) > 0);
	T_CHECK(ambe_fec_errors(DS, AMBE2_SILENCE) > 0);
	T_CHECK(ambe_fec_errors(DS, AMBE2_NULL) > 0);
	/* unknown codec numbers */
	T_EQ(ambe_fec_errors(2, AMBE2_SILENCE), -1);
	T_EQ(ambe_fec_errors(-1, AMBE2_SILENCE), -1);
	ambe_fec_t f = { 0 };
	uint8_t out[9];
	T_EQ(ambe_fec_pack(7, &f, out), -1);
	T_EQ(ambe_fec_unpack(7, zero, &f), -1);
	/* out may be NULL */
	T_EQ(ambe_fec_unpack(A2, AMBE2_SILENCE, NULL), 0);
}

static void round_trip(int codec)
{
	const uint32_t cmask = codec == A2 ? 0x1FFFFFFu : 0xFFFFFFu;
	int bad = 0;
	T_CASE(codec == A2 ? "AMBE+2 pack/unpack round trip" : "D-STAR pack/unpack round trip");
	for (int i = 0; i < 4000; i++) {
		ambe_fec_t f = { .u0 = (uint16_t)(rnd() & 0xFFF), .u1 = (uint16_t)(rnd() & 0xFFF),
				 .c = rnd() & cmask }, g;
		uint8_t fr[9];
		ambe_fec_pack(codec, &f, fr);
		int e = ambe_fec_unpack(codec, fr, &g);
		if (e != 0 || g.u0 != f.u0 || g.u1 != f.u1 || g.c != f.c)
			bad++;
	}
	T_EQ(bad, 0);
}

static void correction(int codec)
{
	ambe_fec_t f = { .u0 = 0xA5C, .u1 = 0x3E1, .c = codec == A2 ? 0x155AA33u : 0xC3A55Au }, g;
	uint8_t ref[9], fr[9];
	int in_c0[72], in_c1[72], n0 = 0, n1 = 0, nu = 0, bad = 0;

	T_CASE(codec == A2 ? "AMBE+2 error correction" : "D-STAR error correction");
	ambe_fec_pack(codec, &f, ref);

	/* every single-bit error: corrected if protected, else lands in c */
	for (int b = 0; b < 72; b++) {
		memcpy(fr, ref, 9);
		flip(fr, b);
		int e = ambe_fec_unpack(codec, fr, &g);
		if (e == 1 && g.u0 == f.u0 && g.u1 == f.u1 && g.c == f.c) {
			if (g.errs_c0 == 1) in_c0[n0++] = b;
			else if (g.errs_c1 == 1) in_c1[n1++] = b;
			else bad++;
		} else if (e == 0 && g.u0 == f.u0 && g.u1 == f.u1 && g.c != f.c) {
			nu++;
		} else {
			bad++;
		}
	}
	T_EQ(bad, 0);
	T_EQ(n0, 24);                          /* C0 is a 24-bit word in both codecs */
	T_EQ(n1, codec == A2 ? 23 : 24);
	T_EQ(nu, codec == A2 ? 25 : 24);

	/* three errors in one word are corrected and counted */
	bad = 0;
	for (int t = 0; t < 300; t++) {
		int a = (int)(rnd() % (unsigned)n0), b = (int)(rnd() % (unsigned)n0), c = (int)(rnd() % (unsigned)n0);
		if (a == b || b == c || a == c) continue;
		memcpy(fr, ref, 9);
		flip(fr, in_c0[a]); flip(fr, in_c0[b]); flip(fr, in_c0[c]);
		int e = ambe_fec_unpack(codec, fr, &g);
		if (e != 3 || g.errs_c0 != 3 || g.u0 != f.u0 || g.u1 != f.u1 || g.c != f.c) bad++;
		a = (int)(rnd() % (unsigned)n1); b = (int)(rnd() % (unsigned)n1); c = (int)(rnd() % (unsigned)n1);
		if (a == b || b == c || a == c) continue;
		memcpy(fr, ref, 9);
		flip(fr, in_c1[a]); flip(fr, in_c1[b]); flip(fr, in_c1[c]);
		e = ambe_fec_unpack(codec, fr, &g);
		if (e != 3 || g.errs_c1 != 3 || g.u0 != f.u0 || g.u1 != f.u1 || g.c != f.c) bad++;
	}
	T_EQ(bad, 0);

	/* four errors in a 24-bit word cannot be corrected, and that is reported */
	bad = 0;
	for (int t = 0; t < 300; t++) {
		int p[4], dup = 0;
		for (int i = 0; i < 4; i++) p[i] = (int)(rnd() % (unsigned)n0);
		for (int i = 0; i < 4; i++) for (int j = i + 1; j < 4; j++) if (p[i] == p[j]) dup = 1;
		if (dup) continue;
		memcpy(fr, ref, 9);
		for (int i = 0; i < 4; i++) flip(fr, in_c0[p[i]]);
		if (ambe_fec_unpack(codec, fr, &g) < 4 || g.errs_c0 != 4) bad++;
	}
	T_EQ(bad, 0);
}

static void ambe2_bits(void)
{
	T_CASE("AMBE+2 vocoder bit order");
	int bad = 0;
	for (int i = 0; i < 2000; i++) {
		ambe_fec_t f = { .u0 = (uint16_t)(rnd() & 0xFFF), .u1 = (uint16_t)(rnd() & 0xFFF),
				 .c = rnd() & 0x1FFFFFFu }, g = { 0 };
		uint8_t bits[AMBE2_INFO_BITS];
		ambe2_to_bits(&f, bits);
		for (int k = 0; k < AMBE2_INFO_BITS; k++) if (bits[k] > 1) bad++;
		ambe2_from_bits(bits, &g);
		if (g.u0 != f.u0 || g.u1 != f.u1 || g.c != f.c) bad++;
		/* b0 = vocoder bits 0,1,2,3,37,38,39 */
		int b0 = (bits[0] << 6) | (bits[1] << 5) | (bits[2] << 4) | (bits[3] << 3) |
			 (bits[37] << 2) | (bits[38] << 1) | bits[39];
		if (b0 != ambe2_b0(&f)) bad++;
	}
	T_EQ(bad, 0);
	/* u0 MSB is vocoder bit 0, the last unprotected bit is vocoder bit 48 */
	ambe_fec_t f = { .u0 = 0x800, .u1 = 0, .c = 1 };
	uint8_t bits[AMBE2_INFO_BITS];
	ambe2_to_bits(&f, bits);
	T_EQ(bits[0], 1);
	T_EQ(bits[48], 1);
	int ones = 0;
	for (int k = 0; k < AMBE2_INFO_BITS; k++) ones += bits[k];
	T_EQ(ones, 2);
}

static int field(const uint8_t *bits, const int *pos, int n)
{
	int v = 0;
	for (int i = 0; i < n; i++) v = (v << 1) | bits[pos[i]];
	return v;
}

static void dstar_bits(void)
{
	static const int B0[7] = { 0, 1, 2, 3, 4, 5, 48 }, B1[4] = { 38, 39, 40, 41 },
			 B2[6] = { 6, 7, 8, 9, 42, 43 };
	T_CASE("D-STAR vocoder bit order");
	int bad = 0;
	for (int i = 0; i < 2000; i++) {
		ambe_fec_t f = { .u0 = (uint16_t)(rnd() & 0xFFF), .u1 = (uint16_t)(rnd() & 0xFFF),
				 .c = rnd() & 0xFFFFFFu }, g = { 0 };
		uint8_t bits[AMBE_DSTAR_INFO_BITS];
		ambe_dstar_to_bits(&f, bits);
		for (int k = 0; k < AMBE_DSTAR_INFO_BITS; k++) if (bits[k] > 1) bad++;
		if (bits[24] != 0) bad++;
		ambe_dstar_from_bits(bits, &g);
		if (g.u0 != f.u0 || g.u1 != f.u1 || g.c != f.c) bad++;
		if (field(bits, B0, 7) != ambe_dstar_b0(&f)) bad++;
	}
	T_EQ(bad, 0);

	/* Where the unprotected bits sit on the air: two at the end of every
	 * group of six bits. Vocoder position 25 is the first of the first pair
	 * (the 5th bit of byte 0 counted from the top), 37 the second of that
	 * pair, 48 the second of the last pair (the lowest bit of byte 8). */
	static const struct { int pos; int byte; uint8_t mask; } W[] = {
		{ 25, 0, 0x08 }, { 37, 0, 0x04 }, { 26, 1, 0x20 }, { 38, 1, 0x10 },
		{ 36, 8, 0x02 }, { 48, 8, 0x01 },
	};
	for (size_t i = 0; i < sizeof W / sizeof W[0]; i++) {
		uint8_t bits[AMBE_DSTAR_INFO_BITS] = { 0 }, a[9], b[9];
		ambe_fec_t f;
		ambe_dstar_from_bits(bits, &f);
		ambe_fec_pack(DS, &f, a);
		bits[W[i].pos] = 1;
		ambe_dstar_from_bits(bits, &f);
		ambe_fec_pack(DS, &f, b);
		int diff = 0;
		for (int k = 0; k < 9; k++) diff += __builtin_popcount((unsigned)(a[k] ^ b[k]));
		T_EQ(diff, 1);                  /* unprotected: one bit in, one bit out */
		T_EQ(a[W[i].byte] ^ b[W[i].byte], W[i].mask);
	}

	/* What the two constants every gateway carries say, read this way. */
	T_CASE("D-STAR null and silence frames, field by field");
	ambe_fec_t f;
	uint8_t bits[AMBE_DSTAR_INFO_BITS];
	T_EQ(ambe_fec_unpack(DS, AMBE_DSTAR_NULL, &f), 0);
	ambe_dstar_to_bits(&f, bits);
	T_EQ(ambe_dstar_b0(&f), 124);
	T_EQ(field(bits, B1, 4), 0);        /* no band voiced */
	T_EQ(field(bits, B2, 6), 4);        /* near the bottom of the gain table */
	T_EQ(ambe_fec_unpack(DS, AMBE_DSTAR_SILENCE, &f), 0);
	ambe_dstar_to_bits(&f, bits);
	T_EQ(ambe_dstar_b0(&f), 120);
	T_EQ(field(bits, B1, 4), 0);
	T_EQ(field(bits, B2, 6), 0);

	/* The known-answer test frames are what their comments say they are. */
	T_CASE("the known-answer test frames");
	uint8_t fr[9];
	for (int b0 = 0; b0 < 124; b0++) {
		vocoder_kat_dstar_voiced(b0, fr);
		if (ambe_fec_unpack(DS, fr, &f) != 0) bad++;
		ambe_dstar_to_bits(&f, bits);
		if (ambe_dstar_b0(&f) != b0 || field(bits, B1, 4) != 15 || field(bits, B2, 6) != 16) bad++;
		int ones = 0;
		for (int k = 0; k < AMBE_DSTAR_INFO_BITS; k++) ones += bits[k];
		if (ones != __builtin_popcount((unsigned)b0) + 4 + 1) bad++;
	}
	for (int b0 = 0; b0 < 120; b0++) {
		static const int A0[7] = { 0, 1, 2, 3, 37, 38, 39 }, A1[5] = { 4, 5, 6, 7, 35 },
				 A2g[5] = { 8, 9, 10, 11, 36 };
		uint8_t b2[AMBE2_INFO_BITS];
		vocoder_kat_ambe2_voiced(b0, fr);
		if (ambe_fec_unpack(A2, fr, &f) != 0) bad++;
		ambe2_to_bits(&f, b2);
		if (ambe2_b0(&f) != b0 || field(b2, A0, 7) != b0 || field(b2, A1, 5) != 0 ||
		    field(b2, A2g, 5) != 16) bad++;
	}
	T_EQ(bad, 0);
	/* pitch laws: period in samples at 8 kHz */
	T_CHECK(fabs(vocoder_kat_dstar_period(0) - 20.01) < 0.01);
	T_CHECK(fabs(vocoder_kat_dstar_period(100) - 87.79) < 0.01);
	T_CHECK(fabs(8000.0 / vocoder_kat_ambe2_f0(40) - 36.60) < 0.01);
}

/* The YSF frame code (ported from MMDVMHost) carries AMBE+2 as bare
 * information bits and rebuilds the DMR-layout frame — both Golay words and
 * the scrambler — on the way out. If this file's idea of the frame differed
 * from that code's in any bit, the frame would not come back the same. */
static void cross_check_mmdvm(void)
{
	T_CASE("AMBE+2 frames survive the MMDVM-derived YSF conversion bit-exactly");
	int bad = 0, total = 0;
	for (int t = 0; t < 400; t++) {
		uint8_t in[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES], out[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
		uint8_t c4fm[120];
		for (int k = 0; k < YSF_VD2_AMBE_FRAMES; k++) {
			ambe_fec_t f = { .u0 = (uint16_t)(rnd() & 0xFFF), .u1 = (uint16_t)(rnd() & 0xFFF),
					 .c = rnd() & 0x1FFFFFFu };
			ambe_fec_pack(A2, &f, in[k]);
		}
		if (t == 0) {                   /* and the known vectors themselves */
			memcpy(in[0], AMBE2_SILENCE, 9);
			memcpy(in[1], AMBE2_NULL, 9);
		}
		ysf_build_vd2(c4fm, t % 7, YSF_VD2_FT, 18, in, "T3ST", "ALL");
		memset(out, 0, sizeof out);
		if (ysf_extract_dmr_ambe(c4fm, out) != YSF_VD2_AMBE_FRAMES) { bad++; continue; }
		for (int k = 0; k < YSF_VD2_AMBE_FRAMES; k++) {
			total++;
			if (memcmp(in[k], out[k], 9) != 0) bad++;
			if (ambe_fec_errors(A2, out[k]) != 0) bad++;
		}
	}
	T_EQ(bad, 0);
	T_EQ(total, 2000);
}

int main(void)
{
	known_vectors();
	not_frames();
	round_trip(A2);
	round_trip(DS);
	correction(A2);
	correction(DS);
	ambe2_bits();
	dstar_bits();
	cross_check_mmdvm();
	return t_done("test_ambe_fec");
}
