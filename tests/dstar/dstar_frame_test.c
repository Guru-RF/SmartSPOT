/* dstar_frame_test — pins the bit-exact behaviour of src/dstar/dstar_frame.c.
 *
 * Offline and deterministic. Three kinds of check:
 *   1. the four byte patterns and the size constants, byte by byte;
 *   2. worked examples written out in hex: the CRC check value, two complete
 *      41-byte headers, callsign fields and a full slow-data cycle;
 *   3. a sweep of 20000 pseudo-random headers (flags, callsigns, module
 *      letters, MY2) and slow-data runs (messages of 0..24 characters, 63
 *      frames each, starting anywhere in the cycle), everything produced
 *      folded into one 64-bit digest.
 *
 * The expected values were recorded by running this program (with -p) on the
 * implementation as it stood before its provenance comments were rewritten on
 * 2026-12-20. They are measurements of what goes on the air, not text taken
 * from any program. A change in one transmitted bit fails this test.
 *
 * dstar_selftest() runs first.
 *
 * Build and run:  make test-dstar   (AddressSanitizer + UBSan)
 * Record:         build/tests/dstar_frame_test -p   (prints, checks nothing)
 */
#include "dstar/dstar_frame.h"

#include <stdio.h>
#include <string.h>

#define EXPECT_SWEEP 0x60af085097834cf8ULL

static int print_only;
static int failures;

/* ---- a digest of everything produced (FNV-1a, 64 bit) ------------------- */
static uint64_t digest;
static void fold(const void *p, size_t n)
{
	const unsigned char *b = p;
	for (size_t i = 0; i < n; i++) {
		digest ^= b[i];
		digest *= 0x100000001b3ULL;
	}
}

/* ---- a fixed pseudo-random sequence (xorshift64) ------------------------- */
static uint64_t rng = 0x5eed0d57a12ULL;
static unsigned next(unsigned n)
{
	rng ^= rng << 13;
	rng ^= rng >> 7;
	rng ^= rng << 17;
	return (unsigned)(rng % n);
}

static void hex(char *out, const uint8_t *p, size_t n)
{
	for (size_t i = 0; i < n; i++)
		sprintf(out + 2 * i, "%02x", p[i]);
	out[2 * n] = '\0';
}

static void expect_hex(const char *what, const void *p, size_t n, const char *want)
{
	char got[2 * 256 + 1];
	hex(got, p, n);
	if (print_only) {
		printf("%-34s %s\n", what, got);
		return;
	}
	if (strcmp(got, want) != 0) {
		fprintf(stderr, "FAIL %s\n  got  %s\n  want %s\n", what, got, want);
		failures++;
	}
}

static void expect_int(const char *what, long got, long want)
{
	if (print_only) {
		printf("%-34s %ld\n", what, got);
		return;
	}
	if (got != want) {
		fprintf(stderr, "FAIL %s: got %ld, want %ld\n", what, got, want);
		failures++;
	}
}

/* ---- 1. the constants ----------------------------------------------------- */
static void constants(void)
{
	expect_int("DSTAR_HEADER_BYTES", DSTAR_HEADER_BYTES, 41);
	expect_int("DSTAR_AMBE_BYTES", DSTAR_AMBE_BYTES, 9);
	expect_int("DSTAR_DVDATA_BYTES", DSTAR_DVDATA_BYTES, 3);
	expect_int("DSTAR_CALL_BYTES", DSTAR_CALL_BYTES, 8);
	expect_int("DSTAR_SUFFIX_BYTES", DSTAR_SUFFIX_BYTES, 4);
	expect_int("DSTAR_FRAMES_PER_CYCLE", DSTAR_FRAMES_PER_CYCLE, 21);
	expect_hex("DSTAR_NULL_AMBE", DSTAR_NULL_AMBE, DSTAR_AMBE_BYTES, "9e8d3288261a3f61e8");
	expect_hex("DSTAR_SYNC_DATA", DSTAR_SYNC_DATA, DSTAR_DVDATA_BYTES, "552d16");
	expect_hex("DSTAR_NULL_SLOWDATA", DSTAR_NULL_SLOWDATA, DSTAR_DVDATA_BYTES, "1629f5");
	expect_hex("DSTAR_END_SLOWDATA", DSTAR_END_SLOWDATA, DSTAR_DVDATA_BYTES, "555555");
}

/* ---- 2. worked examples --------------------------------------------------- */
static void examples(void)
{
	/* CRC-16/X-25 check value, and the value over nothing. */
	expect_int("crc(\"123456789\")", dstar_header_crc((const uint8_t *)"123456789", 9), 0x906E);
	expect_int("crc(empty)", dstar_header_crc((const uint8_t *)"", 0), 0x0000);

	/* Callsign fields. */
	char f[DSTAR_CALL_BYTES];
	dstar_callsign(f, "N0CALL", 'B');
	expect_hex("callsign N0CALL + B", f, sizeof f, "4e3043414c4c2042");
	dstar_callsign(f, "N0CALL", 0);
	expect_hex("callsign N0CALL", f, sizeof f, "4e3043414c4c2020");
	dstar_callsign(f, "ABCDEFGHIJ", 'C');
	expect_hex("callsign 10 chars + C", f, sizeof f, "4142434445464743");
	dstar_callsign(f, "ABCDEFGHIJ", 0);
	expect_hex("callsign 10 chars", f, sizeof f, "4142434445464720");
	dstar_callsign(f, NULL, 'G');
	expect_hex("callsign NULL + G", f, sizeof f, "2020202020202047");
	dstar_callsign(f, "", 0);
	expect_hex("callsign empty", f, sizeof f, "2020202020202020");

	/* Two complete headers: a plain voice header to a reflector module, and
	 * one with all three flag bytes set. */
	char rpt2[8], rpt1[8], ur[8], my1[8];
	char my2[4] = { 'T', 'E', 'S', 'T' };
	uint8_t hdr[DSTAR_HEADER_BYTES];
	dstar_callsign(rpt2, "DCS001", 'C');
	dstar_callsign(rpt1, "N0CALL", 'B');
	dstar_callsign(ur, "CQCQCQ", 0);
	dstar_callsign(my1, "N0CALL", 0);
	dstar_build_header(hdr, 0, 0, 0, rpt2, rpt1, ur, my1, my2);
	expect_hex("header, flags 00 00 00", hdr, sizeof hdr,
		   "000000" /* flags */
		   "4443533030312043" /* RPT2 */
		   "4e3043414c4c2042" /* RPT1 */
		   "4351435143512020" /* UR */
		   "4e3043414c4c2020" /* MY1 */
		   "54455354" /* MY2 */
		   "0810" /* CRC */);
	dstar_build_header(hdr, 0x40, 0x01, 0xFF, rpt2, rpt1, ur, my1, my2);
	expect_hex("header, flags 40 01 ff", hdr, sizeof hdr,
		   "4001ff" /* flags */
		   "4443533030312043" /* RPT2 */
		   "4e3043414c4c2042" /* RPT1 */
		   "4351435143512020" /* UR */
		   "4e3043414c4c2020" /* MY1 */
		   "54455354" /* MY2 */
		   "8d65" /* CRC */);

	/* One full slow-data cycle and the first frame of the next, with a
	 * message and without one. */
	dstar_slow_t s;
	uint8_t frames[22 * DSTAR_DVDATA_BYTES];
	dstar_slow_init(&s, "SmartSPOT N0CALL");
	for (int seq = 0; seq < 22; seq++)
		dstar_slow_frame(&s, seq, frames + seq * DSTAR_DVDATA_BYTES);
	expect_hex("slow data, message", frames, sizeof frames,
		   "552d16"
		   "301cfe" "113de7" "311cc3" "3f1bb3" "3201a3" "330edf" "3303b3"
		   "506fb3" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5"
		   "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5"
		   "552d16");
	dstar_slow_init(&s, NULL);
	for (int seq = 0; seq < 22; seq++)
		dstar_slow_frame(&s, seq, frames + seq * DSTAR_DVDATA_BYTES);
	expect_hex("slow data, none", frames, sizeof frames,
		   "552d16"
		   "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5"
		   "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5"
		   "1629f5" "1629f5" "1629f5" "1629f5" "1629f5" "1629f5"
		   "552d16");
}

/* ---- 3. the sweep --------------------------------------------------------- */
static void random_call(char *out, size_t max)
{
	static const char set[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 /-";
	size_t n = next((unsigned)max + 1);
	for (size_t i = 0; i < n; i++)
		out[i] = set[next(sizeof set - 1)];
	out[n] = '\0';
}

static void sweep(void)
{
	digest = 0xcbf29ce484222325ULL;
	for (int round = 0; round < 20000; round++) {
		char base[16], text[32];
		char rpt2[8], rpt1[8], ur[8], my1[8], my2[4];
		uint8_t hdr[DSTAR_HEADER_BYTES];

		random_call(base, 10);
		dstar_callsign(rpt2, base, next(2) ? (char)('A' + next(26)) : 0);
		random_call(base, 10);
		dstar_callsign(rpt1, base, next(2) ? (char)('A' + next(26)) : 0);
		random_call(base, 10);
		dstar_callsign(ur, base, 0);
		random_call(base, 10);
		dstar_callsign(my1, base, 0);
		for (int i = 0; i < 4; i++)
			my2[i] = (char)(' ' + next(95));
		dstar_build_header(hdr, (uint8_t)next(256), (uint8_t)next(256), (uint8_t)next(256),
				   rpt2, rpt1, ur, my1, my2);
		fold(hdr, sizeof hdr);
		uint16_t crc = dstar_header_crc(hdr, (size_t)next(DSTAR_HEADER_BYTES + 1));
		fold(&(uint8_t[2]){ (uint8_t)(crc & 0xFF), (uint8_t)(crc >> 8) }, 2);

		random_call(text, 24);
		dstar_slow_t s;
		dstar_slow_init(&s, next(8) ? text : NULL);
		int start = (int)next(1000);
		for (int k = 0; k < 63; k++) {
			uint8_t out[DSTAR_DVDATA_BYTES];
			dstar_slow_frame(&s, start + k, out);
			fold(out, sizeof out);
		}
	}
	if (print_only)
		printf("%-34s 0x%016llxULL\n", "EXPECT_SWEEP", (unsigned long long)digest);
	else if (digest != EXPECT_SWEEP) {
		fprintf(stderr, "FAIL sweep digest: got 0x%016llx, want 0x%016llx\n",
			(unsigned long long)digest, (unsigned long long)EXPECT_SWEEP);
		failures++;
	}
}

int main(int argc, char **argv)
{
	print_only = argc > 1 && strcmp(argv[1], "-p") == 0;
	if (dstar_selftest() != 0) {
		fprintf(stderr, "FAIL dstar_selftest\n");
		return 1;
	}
	constants();
	examples();
	sweep();
	if (print_only)
		return 0;
	if (failures) {
		fprintf(stderr, "dstar_frame_test: %d check(s) failed\n", failures);
		return 1;
	}
	printf("dstar_frame_test: constants, worked examples and the 20000-case sweep match\n");
	return 0;
}
