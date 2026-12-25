/* ysf_golden_test — pins the bit-exact behaviour of src/ysf/ysf_frame.c.
 *
 * Offline and deterministic: frames are built and decoded through the public
 * API only, with pseudo-random voice data and pseudo-random bit errors, and
 * everything observable is folded into one 64-bit digest per stage.
 *
 * The three expected digests were recorded by running this same program on
 * the implementation as it was before the Golay arithmetic and the
 * payload channels were re-implemented from the specification. They are
 * measurements of what goes on the air, not text taken from any program. A
 * change in one transmitted bit, or in what the decoders correct or reject,
 * fails this test.
 *
 * ysf_frame_selftest() runs first; it includes the check of the Golay encoder
 * against the generator matrix printed in the specification.
 *
 * Build and run:  make test-ysf   (AddressSanitizer + UBSan)
 */
#include "ysf/ysf_frame.h"

#include <stdio.h>
#include <string.h>

#define EXPECT_BUILD  0xd76b37ae6624fcedULL
#define EXPECT_DECODE 0x04a306db7f46bf9aULL
#define EXPECT_ERRORS 0x9e984dce6d4688d4ULL

static uint64_t digest;
static void fold(const void *p, size_t n)
{
	const uint8_t *b = p;
	for (size_t i = 0; i < n; i++) {
		digest ^= b[i];
		digest *= 0x100000001B3ULL;
	}
}
static void fold_int(int v) { fold(&v, sizeof v); }

static uint32_t rng_state;
static uint32_t rng(void)
{
	rng_state = rng_state * 1664525U + 1013904223U;
	return rng_state >> 8;
}

static void observe(const uint8_t f[120])
{
	ysf_fich_t fi;
	uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
	uint8_t call[YSF_CALLSIGN_LEN];

	memset(&fi, 0, sizeof fi);
	int rc = ysf_fich_decode(f, &fi);
	fold_int(rc);
	if (rc == 0) {
		fold_int(fi.fi); fold_int(fi.dt); fold_int(fi.fn);
		fold_int(fi.ft); fold_int(fi.dgid);
	}
	memset(ambe, 0, sizeof ambe);
	rc = ysf_extract_dmr_ambe(f, ambe);
	fold_int(rc);
	if (rc > 0)
		fold(ambe, sizeof ambe);
	memset(call, 0, sizeof call);
	rc = ysf_vd2_dch_decode(f, 0, call);
	fold_int(rc);
	if (rc == 0)
		fold(call, sizeof call);
}

static const char *const CALLS[][2] = {
	{ "N0CALL", "ALL" }, { "AB1CDE-ROOM", "*****E0000" }, { "x9y", "" },
};

static int check(const char *name, uint64_t want)
{
	int ok = digest == want;
	printf("%-8s %016llx %s\n", name, (unsigned long long)digest,
	       ok ? "ok" : "MISMATCH");
	return ok ? 0 : 1;
}

int main(void)
{
	uint8_t frames[64][120];
	int nframes = 0, fail = 0;

	if (ysf_frame_selftest() != 0) {
		printf("ysf_frame_selftest failed\n");
		return 1;
	}

	/* 1. every transmitted bit of a set of complete overs */
	digest = 0xCBF29CE484222325ULL;
	rng_state = 0x59534631U;
	for (unsigned c = 0; c < 3; c++) {
		const char *src = CALLS[c][0], *dst = CALLS[c][1];
		int dgid = (int)(rng() % 128U);

		ysf_build_header(frames[nframes++], dgid, src, dst);
		for (int fn = 0; fn <= YSF_VD2_FT; fn++) {
			uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
			for (int j = 0; j < YSF_VD2_AMBE_FRAMES; j++)
				for (int k = 0; k < AMBE_DMR_BYTES; k++)
					ambe[j][k] = (uint8_t)rng();
			ysf_build_vd2(frames[nframes++], fn, YSF_VD2_FT, dgid, ambe, src, dst);
		}
		ysf_build_vd2(frames[nframes++], 3, YSF_VD2_FT, dgid, NULL, src, dst);
		ysf_build_terminator(frames[nframes++], 5, YSF_VD2_FT, dgid, src, dst);
	}
	fold(frames, (size_t)nframes * 120U);
	fail += check("build", EXPECT_BUILD);

	/* 2. what the decoders return for those clean frames */
	digest = 0xCBF29CE484222325ULL;
	for (int i = 0; i < nframes; i++)
		observe(frames[i]);
	fail += check("decode", EXPECT_DECODE);

	/* 3. the same with 1..24 random bit errors: pins Golay, Viterbi, CRC and
	 *    majority-vote behaviour, including what is rejected */
	digest = 0xCBF29CE484222325ULL;
	for (int t = 0; t < 6000; t++) {
		uint8_t f[120];
		memcpy(f, frames[rng() % (uint32_t)nframes], 120);
		int nerr = 1 + (int)(rng() % 24U);
		for (int e = 0; e < nerr; e++) {
			uint32_t bit = 40U + rng() % (960U - 40U);
			f[bit >> 3] ^= (uint8_t)(0x80U >> (bit & 7U));
		}
		observe(f);
	}
	fail += check("errors", EXPECT_ERRORS);

	printf("ysf_golden_test: %s\n", fail ? "FAIL" : "PASS");
	return fail ? 1 : 0;
}
