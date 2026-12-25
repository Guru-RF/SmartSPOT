/* test_ta.c — the DMR embedded signalling a BrandMeister voice stream carries
 * in bursts B-E, as src/bm/dmr.c receives it (dmr_emb_rx_*): the embedded
 * group/unit LC and the Talker Alias, against hostile input.
 *
 * The vectors come from a test-side encoder (ta_sender.h) written from the ETSI rules
 * (TS 102 361-1 annex B; TS 102 361-2 Talker Alias header and blocks), NOT
 * from dmrtx.c's Talker Alias encoder:
 *   - LC (9 bytes) -> BPTC(128,72): an 8 x 16 matrix whose rows 0-6 hold 11
 *     information bits + Hamming(16,11,4) parity, row 7 the even parity of
 *     every column. The information bits are the 72 LC bits, except column 10
 *     of rows 2-6, which holds the 5-bit checksum (sum of the 9 LC bytes mod
 *     31, row 2 = MSB). The matrix is sent column by column, 32 bits in each
 *     of bursts B, C, D, E (burst bits 116-147);
 *   - EMB (colour code, PI, LCSS 1/3/3/2 for B-E) from the standard QR(16,7,6)
 *     table, around the fragment (burst bits 108-115 and 148-155);
 *   - Talker Alias: header (FLCO 4) and blocks 1-3 (FLCO 5-7), FID 0, each
 *     carrying LC bytes 2-8; header byte 2 = format(2) | length(5) | 1 bit.
 *     7-bit characters start at that last bit, 8- and 16-bit data at byte 3.
 * One case decodes the embedded group LC that dmrtx.c sends (its encoder is a
 * port of MMDVMHost's: a second, independent implementation of the FEC). */
#include "t.h"

#include <limits.h>

#include "../../src/bm/dmr.h"
#include "ta_sender.h"

/* ---- helpers ------------------------------------------------------------- */

static uint32_t rnd_state = 0x5EED7A11u;
static uint32_t rnd(void)
{
	rnd_state = rnd_state * 1664525u + 1013904223u;
	return rnd_state >> 8;
}

static void bit_flip(uint8_t *p, unsigned i)
{
	p[i / 8] ^= (uint8_t)(0x80u >> (i % 8));
}

static int popcount16(unsigned v)
{
	int n = 0;
	for (; v; v &= v - 1)
		n++;
	return n;
}

/* One voice superframe A-F as BrandMeister relays it. */
typedef struct {
	uint8_t b[6][DMR_FRAME_BYTES];
	int     vseq[6], ft[6]; /* DMRD vseq and frame type of each burst */
} sf_t;

static void sf_build_cs(sf_t *s, const uint8_t lc[9], int cs_force, int cc)
{
	uint8_t raw[128];
	enc_bptc(lc, cs_force, raw);
	for (int v = 0; v < 6; v++) {
		for (int i = 0; i < DMR_FRAME_BYTES; i++)
			s->b[v][i] = (uint8_t)rnd(); /* the AMBE bits: noise */
		s->vseq[v] = v;
		s->ft[v] = v == 0; /* A: voice sync */
	}
	dmr_insert_sync(s->b[0], DMR_BS_AUDIO_SYNC);
	static const int lcss[4] = { 1, 3, 3, 2 }; /* first, continuation x2, last */
	for (int k = 0; k < 4; k++) {
		enc_emb(s->b[1 + k], cc, 0, lcss[k]);
		for (int i = 0; i < 32; i++)
			bit_put(s->b[1 + k], FRAG_BIT(i), raw[32 * k + i]);
	}
	enc_emb(s->b[5], cc, 0, 0); /* F: single fragment / null */
	for (int i = 0; i < 32; i++)
		bit_put(s->b[5], FRAG_BIT(i), 0);
}

static void sf_build(sf_t *s, const uint8_t lc[9])
{
	sf_build_cs(s, lc, -1, 1);
}

/* Flip BPTC matrix bit (row, col) where it travels: bit 8*col+row of the 128
 * sent, i.e. bit (8*col+row) % 32 of the fragment in burst B + (8*col+row)/32. */
static void sf_flip_matrix(sf_t *s, int row, int col)
{
	unsigned p = (unsigned)(8 * col + row);
	bit_flip(s->b[1 + p / 32], FRAG_BIT(p % 32));
}

/* ---- the receiver under test ------------------------------------------------ */

typedef struct {
	int  lc, ta;        /* bursts that returned DMR_EMB_LC / DMR_EMB_TA        */
	int  misplaced;     /* flags from a burst other than E, or unknown flags  */
	int  clobbered;     /* ta_out written although no alias was returned      */
	int  unterminated;  /* an alias returned without a NUL inside ta_out      */
	char text[DMR_TA_TEXT_MAX]; /* the last alias returned                    */
	char all[600];      /* every alias returned, '|'-separated               */
} rx_t;

static void rx_burst(dmr_emb_rx_t *r, const uint8_t *b, int vseq, int ft, rx_t *o)
{
	char out[DMR_TA_TEXT_MAX];
	memset(out, 0x5A, sizeof out);
	int x = dmr_emb_rx_burst(r, b, vseq, ft, out);
	if (x & ~(DMR_EMB_LC | DMR_EMB_TA))
		o->misplaced++;
	if (x & DMR_EMB_LC)
		o->lc++;
	if (x & DMR_EMB_TA) {
		o->ta++;
		if (!memchr(out, 0, sizeof out)) {
			o->unterminated++;
			out[sizeof out - 1] = 0;
		}
		memcpy(o->text, out, sizeof o->text);
		size_t l = strlen(o->all), n = strlen(out);
		if (l + n + 2 < sizeof o->all) {
			if (l)
				o->all[l++] = '|';
			memcpy(o->all + l, out, n + 1);
		}
	} else {
		for (size_t i = 0; i < sizeof out; i++)
			if ((uint8_t)out[i] != 0x5A) {
				o->clobbered++;
				break;
			}
	}
}

static void sf_feed(dmr_emb_rx_t *r, const sf_t *s, rx_t *o)
{
	for (int v = 0; v < 6; v++) {
		int before = o->lc + o->ta;
		rx_burst(r, s->b[v], s->vseq[v], s->ft[v], o);
		if (v != 4 && o->lc + o->ta != before)
			o->misplaced++; /* only burst E can complete anything */
	}
}

static void send_lc(dmr_emb_rx_t *r, const uint8_t lc[9], rx_t *o)
{
	sf_t s;
	sf_build(&s, lc);
	sf_feed(r, &s, o);
}

/* The alias parts listed in `order` ('0' header, '1'-'3' blocks), one superframe each. */
static void send_parts(dmr_emb_rx_t *r, const uint8_t a[28], const char *order, int fid, rx_t *o)
{
	for (const char *p = order; *p; p++) {
		uint8_t lc[9];
		ta_lc(lc, a, *p - '0', fid);
		send_lc(r, lc, o);
	}
}

/* A fresh stream that receives `order`: how many aliases came back (last in o->text). */
static int alias_of(const uint8_t a[28], const char *order, rx_t *o)
{
	dmr_emb_rx_t r;
	dmr_emb_rx_reset(&r);
	memset(o, 0, sizeof *o);
	send_parts(&r, a, order, 0, o);
	return o->ta;
}

#define EXPECT_ALIAS(a, order, want) do { rx_t o_; int n_ = alias_of((a), (order), &o_); \
	T_CHECK_MSG(n_ == 1 && !strcmp(o_.text, (want)), "parts \"%s\": %d aliases, last \"%s\", want \"%s\"", \
		    (order), n_, o_.text, (want)); \
	T_EQ(o_.misplaced + o_.clobbered + o_.unterminated, 0); } while (0)

#define EXPECT_NONE(a, order) do { rx_t o_; int n_ = alias_of((a), (order), &o_); \
	T_CHECK_MSG(n_ == 0, "parts \"%s\": unexpected alias \"%s\"", (order), o_.text); \
	T_EQ(o_.misplaced + o_.clobbered + o_.unterminated, 0); } while (0)

/* A fresh stream that receives the listed bursts of one superframe ('A'-'F';
 * 'x' = a data-sync frame such as a terminator): how many LCs came back. */
static int lcs_of(const sf_t *s, const char *order)
{
	dmr_emb_rx_t r;
	rx_t o;
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	for (const char *p = order; *p; p++) {
		if (*p == 'x') {
			rx_burst(&r, s->b[0], 1, 2, &o);
		} else {
			int v = *p - 'A';
			rx_burst(&r, s->b[v], s->vseq[v], s->ft[v], &o);
		}
	}
	return o.lc;
}

/* Source id of the one LC a fresh stream decodes from s, or -1. */
static long lc_src_of(const sf_t *s)
{
	dmr_emb_rx_t r;
	rx_t o;
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	sf_feed(&r, s, &o);
	return o.lc == 1 && r.lc_valid ? (long)r.lc.src : -1;
}

/* ---- EMB ------------------------------------------------------------------- */

static void emb_cases(void)
{
	T_CASE("EMB: the table is a systematic distance-6 code");
	int dmin = 16, sys = 0;
	for (int i = 0; i < 128; i++) {
		sys += (QR1676[i] >> 9) == i;
		for (int j = i + 1; j < 128; j++) {
			int d = popcount16((unsigned)(QR1676[i] ^ QR1676[j]));
			if (d < dmin)
				dmin = d;
		}
	}
	T_EQ(sys, 128);
	T_EQ(dmin, 6);

	T_CASE("EMB: every code word decodes; 1-2 bit errors corrected; 3 rejected");
	static uint16_t pat[700];
	int npat = 0;
	for (unsigned e = 0; e < 65536; e++)
		if (popcount16(e) <= 3 && npat < 700)
			pat[npat++] = (uint16_t)e;
	T_EQ(npat, 1 + 16 + 120 + 560);
	int wrong = 0, taken3 = 0;
	for (int v = 0; v < 128; v++) {
		uint8_t b[DMR_FRAME_BYTES];
		for (int i = 0; i < DMR_FRAME_BYTES; i++)
			b[i] = (uint8_t)rnd();
		enc_emb(b, v >> 3, (v >> 2) & 1, v & 3);
		for (int p = 0; p < npat; p++) {
			uint8_t e[DMR_FRAME_BYTES];
			memcpy(e, b, sizeof e);
			for (int i = 0; i < 16; i++)
				if ((pat[p] >> (15 - i)) & 1)
					bit_flip(e, EMB_BIT(i));
			uint8_t cc = 0xEE, pi = 0xEE, lcss = 0xEE;
			int got = dmr_emb_field_decode(e, &cc, &pi, &lcss);
			int w = popcount16(pat[p]);
			if (w <= 2) {
				if (got != w || cc != (v >> 3) || pi != ((v >> 2) & 1) || lcss != (v & 3))
					wrong++;
			} else if (got != -1) {
				taken3++;
			}
		}
	}
	T_EQ(wrong, 0);
	T_EQ(taken3, 0);

	T_CASE("EMB: NULL burst, NULL outputs");
	uint8_t b[DMR_FRAME_BYTES];
	memset(b, 0, sizeof b);
	enc_emb(b, 7, 1, 2);
	T_EQ(dmr_emb_field_decode(NULL, NULL, NULL, NULL), -1);
	T_EQ(dmr_emb_field_decode(b, NULL, NULL, NULL), 0);
	uint8_t lcss = 0;
	T_EQ(dmr_emb_field_decode(b, NULL, NULL, &lcss), 0);
	T_EQ(lcss, 2);
}

/* ---- embedded LC ------------------------------------------------------------ */

static void lc_cases(void)
{
	dmr_emb_rx_t r;
	rx_t o;
	uint8_t lc[9];

	T_CASE("embedded group LC (FLCO 0): source and destination");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	T_EQ(r.lc_valid, 0);
	lc_bytes(lc, 0x00, 0, 0, 91, 1234567);
	send_lc(&r, lc, &o);
	T_EQ(o.lc, 1);
	T_EQ(o.ta, 0);
	T_EQ(o.misplaced, 0);
	T_EQ(r.lc_valid, 1);
	T_EQ(r.lc.flco, 0);
	T_EQ(r.lc.fid, 0);
	T_EQ(r.lc.opts, 0);
	T_EQ(r.lc.dst, 91);
	T_EQ(r.lc.src, 1234567);
	send_lc(&r, lc, &o); /* reported each superframe that carries it */
	T_EQ(o.lc, 2);

	T_CASE("embedded unit LC (FLCO 3)");
	lc_bytes(lc, 0x03, 0, 0x20, 2060001, 0xFFFFFF);
	send_lc(&r, lc, &o);
	T_EQ(o.lc, 3);
	T_EQ(r.lc.flco, 3);
	T_EQ(r.lc.opts, 0x20);
	T_EQ(r.lc.dst, 2060001);
	T_EQ(r.lc.src, 0xFFFFFF);

	T_CASE("embedded LC: another FID is passed on; PF set or another FLCO is not an LC");
	lc_bytes(lc, 0x00, 0x10, 0, 9990, 1234567);
	send_lc(&r, lc, &o);
	T_EQ(o.lc, 4);
	T_EQ(r.lc.fid, 0x10);
	T_EQ(r.lc.dst, 9990);
	T_EQ(r.lc.src, 1234567);
	lc_bytes(lc, 0x80, 0, 0, 1, 2); /* PF: the rest of the LC is protected */
	send_lc(&r, lc, &o);
	lc_bytes(lc, 0x83, 0, 0, 1, 2);
	send_lc(&r, lc, &o);
	lc_bytes(lc, 0x08, 0, 0, 1, 2); /* GPS info */
	send_lc(&r, lc, &o);
	lc_bytes(lc, 0x30, 0, 0, 1, 2);
	send_lc(&r, lc, &o);
	T_EQ(o.lc, 4);
	T_EQ(r.lc.dst, 9990); /* unchanged */
	lc_bytes(lc, 0x40, 0, 0, 1, 2); /* R (reserved) set: still a group LC */
	send_lc(&r, lc, &o);
	T_EQ(o.lc, 5);
	T_EQ(r.lc.dst, 1);
	T_EQ(o.ta, 0);
	T_EQ(o.misplaced + o.clobbered, 0);

	T_CASE("embedded LC: what dmrtx.c sends (MMDVMHost port) decodes");
	for (int priv = 0; priv <= 1; priv++) {
		uint32_t dst = priv ? 2060001u : 9990u;
		dmr_emb_t e;
		dmr_emb_init(&e, 1234567u, dst, priv, ""); /* no alias: the LC in every superframe */
		dmr_emb_rx_reset(&r);
		memset(&o, 0, sizeof o);
		uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES], bu[DMR_FRAME_BYTES];
		int emb_ok = 0;
		for (int sfn = 0; sfn < 3; sfn++)
			for (int v = 0; v < 6; v++) {
				for (int k = 0; k < DMR_AMBE_PER_BURST; k++)
					for (int i = 0; i < DMR_AMBE_BYTES; i++)
						am[k][i] = (uint8_t)rnd();
				dmr_emb_build_voice(&e, v, 1, (const uint8_t (*)[DMR_AMBE_BYTES])am, bu);
				uint8_t cc = 0;
				if (v && dmr_emb_field_decode(bu, &cc, NULL, NULL) == 0 && cc == 1)
					emb_ok++;
				rx_burst(&r, bu, v, v == 0, &o);
			}
		T_EQ(emb_ok, 15);
		T_EQ(o.lc, 3);
		T_EQ(o.ta, 0);
		T_EQ(r.lc.flco, priv ? 3 : 0);
		T_EQ(r.lc.src, 1234567);
		T_EQ(r.lc.dst, dst);
	}
}

/* ---- BPTC(128,72) and checksum ------------------------------------------------ */

static void fec_cases(void)
{
	uint8_t lc[9];
	sf_t s;
	lc_bytes(lc, 0x00, 0, 0, 91, 1234567);

	T_CASE("BPTC: control — the clean superframe decodes");
	sf_build(&s, lc);
	T_EQ(lc_src_of(&s), 1234567);

	T_CASE("BPTC: a single bit error anywhere in rows 0-6 is corrected");
	int bad = 0;
	for (int row = 0; row < 7; row++)
		for (int col = 0; col < 16; col++) {
			sf_build(&s, lc);
			sf_flip_matrix(&s, row, col);
			if (lc_src_of(&s) != 1234567)
				bad++;
		}
	T_EQ(bad, 0);

	T_CASE("BPTC: one bit error in each of the seven rows is corrected");
	bad = 0;
	for (int t = 0; t < 50; t++) {
		sf_build(&s, lc);
		for (int row = 0; row < 7; row++)
			sf_flip_matrix(&s, row, (int)(rnd() % 16));
		if (lc_src_of(&s) != 1234567)
			bad++;
	}
	T_EQ(bad, 0);

	T_CASE("BPTC: a bit error in the column parity row is rejected");
	bad = 0;
	for (int col = 0; col < 16; col++) {
		sf_build(&s, lc);
		sf_flip_matrix(&s, 7, col);
		if (lc_src_of(&s) != -1)
			bad++;
	}
	T_EQ(bad, 0);

	T_CASE("BPTC: two bit errors in one row are rejected");
	bad = 0;
	for (int row = 0; row < 7; row++)
		for (int c1 = 0; c1 < 16; c1++)
			for (int c2 = c1 + 1; c2 < 16; c2++) {
				sf_build(&s, lc);
				sf_flip_matrix(&s, row, c1);
				sf_flip_matrix(&s, row, c2);
				if (lc_src_of(&s) != -1)
					bad++;
			}
	T_EQ(bad, 0);

	T_CASE("BPTC: two errors in each of two rows, same columns (column parity even), rejected");
	bad = 0;
	for (int t = 0; t < 200; t++) {
		int r1 = (int)(rnd() % 7), r2 = (int)(rnd() % 7), c1 = (int)(rnd() % 16), c2 = (int)(rnd() % 16);
		if (r1 == r2 || c1 == c2)
			continue;
		sf_build(&s, lc);
		sf_flip_matrix(&s, r1, c1);
		sf_flip_matrix(&s, r1, c2);
		sf_flip_matrix(&s, r2, c1);
		sf_flip_matrix(&s, r2, c2);
		if (lc_src_of(&s) != -1)
			bad++;
	}
	sf_build(&s, lc); /* the parity columns alone: the LC bytes stay right */
	sf_flip_matrix(&s, 0, 11);
	sf_flip_matrix(&s, 0, 12);
	sf_flip_matrix(&s, 1, 11);
	sf_flip_matrix(&s, 1, 12);
	if (lc_src_of(&s) != -1)
		bad++;
	T_EQ(bad, 0);

	T_CASE("BPTC: every wrong 5-bit checksum is rejected");
	unsigned sum = 0;
	for (int i = 0; i < 9; i++)
		sum += lc[i];
	bad = 0;
	for (int cs = 0; cs < 32; cs++) {
		sf_build_cs(&s, lc, cs, 1);
		long got = lc_src_of(&s);
		if (cs == (int)(sum % 31) ? got != 1234567 : got != -1)
			bad++;
	}
	T_EQ(bad, 0);

	T_CASE("BPTC: an alias with a corrected bit error still arrives");
	uint8_t a[28], tl[9];
	ta_7bit(a, 6, "ON4ABC");
	ta_lc(tl, a, 0, 0);
	sf_build(&s, tl);
	sf_flip_matrix(&s, 3, 5);
	dmr_emb_rx_t r;
	rx_t o;
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	sf_feed(&r, &s, &o);
	T_EQ(o.ta, 1);
	T_CHECK(!strcmp(o.text, "ON4ABC"));
	sf_build_cs(&s, tl, 0, 1); /* the same with a wrong checksum: nothing */
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	sf_feed(&r, &s, &o);
	T_EQ(o.ta, 0);
}

/* ---- fragment collection (EMB/LCSS, order) ------------------------------------- */

static void seq_cases(void)
{
	uint8_t lc[9];
	sf_t s, t;
	lc_bytes(lc, 0x00, 0, 0, 91, 1234567);
	sf_build(&s, lc);

	T_CASE("fragments: B-E in order make one LC (control)");
	T_EQ(lcs_of(&s, "ABCDEF"), 1);
	T_EQ(lcs_of(&s, "BCDE"), 1);
	T_EQ(lcs_of(&s, "ABCDEFABCDEF"), 2);

	T_CASE("fragments: a missing burst discards the LC");
	T_EQ(lcs_of(&s, "ACDEF"), 0);
	T_EQ(lcs_of(&s, "ABDEF"), 0);
	T_EQ(lcs_of(&s, "ABCEF"), 0);
	T_EQ(lcs_of(&s, "ABCDF"), 0);
	T_EQ(lcs_of(&s, "ABCD"), 0);

	T_CASE("fragments: bursts out of order discard the LC");
	T_EQ(lcs_of(&s, "ABDCEF"), 0);
	T_EQ(lcs_of(&s, "ABCEDF"), 0);
	T_EQ(lcs_of(&s, "ACBDEF"), 0);
	T_EQ(lcs_of(&s, "AEDCBF"), 0);
	T_EQ(lcs_of(&s, "ABCCDEF"), 0); /* a repeated continuation */
	T_EQ(lcs_of(&s, "ABBCDEF"), 1); /* a repeated first fragment starts again */

	T_CASE("fragments: a sync burst in between discards the LC");
	T_EQ(lcs_of(&s, "ABCADEF"), 0);
	T_EQ(lcs_of(&s, "ABCDAEF"), 0);
	T_EQ(lcs_of(&s, "ABxCDEF"), 0);
	T_EQ(lcs_of(&s, "ABCDxE"), 0);

	T_CASE("fragments: after a discarded LC the next superframe decodes");
	T_EQ(lcs_of(&s, "ABDEFABCDEF"), 1);
	T_EQ(lcs_of(&s, "ABCxABCDEF"), 1);

	T_CASE("fragments: wrong LCSS sequences are rejected");
	static const struct { int l[4]; int ok; } L[] = {
		{ { 1, 3, 3, 2 }, 1 }, { { 1, 3, 2, 3 }, 0 }, { { 1, 3, 3, 3 }, 0 }, { { 3, 3, 3, 2 }, 0 },
		{ { 1, 1, 3, 2 }, 0 }, { { 1, 3, 3, 0 }, 0 }, { { 2, 3, 3, 2 }, 0 }, { { 0, 0, 0, 0 }, 0 },
		{ { 1, 2, 3, 2 }, 0 }, { { 1, 3, 1, 2 }, 0 }, { { 0, 3, 3, 2 }, 0 }, { { 1, 0, 3, 2 }, 0 },
	};
	for (size_t i = 0; i < sizeof L / sizeof L[0]; i++) {
		t = s;
		for (int k = 0; k < 4; k++)
			enc_emb(t.b[1 + k], 1, 0, L[i].l[k]);
		T_CHECK_MSG(lcs_of(&t, "ABCDEF") == L[i].ok, "LCSS %d %d %d %d", L[i].l[0], L[i].l[1],
			    L[i].l[2], L[i].l[3]);
	}

	T_CASE("fragments: the burst a fragment came in must match (vseq, frame type)");
	t = s;
	t.vseq[4] = 5; /* E labelled F */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	for (int v = 1; v <= 4; v++)
		t.vseq[v] = v + 1; /* everything one slot late */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.vseq[2] = 3; /* fragments and LCSS in order, but C labelled D */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.vseq[3] = 2; /* D labelled C */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.vseq[1] = 3; /* the first fragment labelled D, then C, D, E: the first must be B */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.ft[2] = 1; /* C claimed to carry a sync */
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.ft[3] = 2;
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	t.ft[1] = 3;
	T_EQ(lcs_of(&t, "ABCDEF"), 0);

	T_CASE("fragments: the colour code must not change within one LC");
	t = s;
	enc_emb(t.b[4], 2, 0, 2);
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	sf_build_cs(&t, lc, -1, 9); /* any colour code, kept throughout */
	T_EQ(lcs_of(&t, "ABCDEF"), 1);

	T_CASE("fragments: a bad EMB discards the LC; 2 bit errors in it are corrected");
	t = s;
	bit_flip(t.b[2], EMB_BIT(0));
	bit_flip(t.b[2], EMB_BIT(5));
	bit_flip(t.b[2], EMB_BIT(9));
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
	t = s;
	bit_flip(t.b[2], EMB_BIT(0));
	bit_flip(t.b[2], EMB_BIT(9));
	T_EQ(lcs_of(&t, "ABCDEF"), 1);
	t = s;
	for (int i = 0; i < 16; i++)
		bit_flip(t.b[3], EMB_BIT(i));
	T_EQ(lcs_of(&t, "ABCDEF"), 0);
}

/* ---- Talker Alias formats --------------------------------------------------------- */

static const char S31[] = "ON4ABC Jan - Gent JO11 145.500!";
static const char ZOE[] = "Zo\xC3\xAB \xE6\x9D\xB1\xE4\xBA\xAC"; /* "Zoë 東京" */

static void ta_format_cases(void)
{
	uint8_t a[28];

	T_CASE("TA 7-bit: \"ON4ABC\" in the header alone (hand-packed vector)");
	/* 00 | 00110 | O 1001111 | N 1001110 | 4 0110100 | A 1000001 | B 1000010 | C 1000011 | 0000000 */
	static const uint8_t hdr[9] = { 0x04, 0x00, 0x0D, 0x3E, 0x73, 0x48, 0x30, 0xA1, 0x80 };
	ta_7bit(a, 6, "ON4ABC");
	T_CHECK(!memcmp(a, hdr + 2, 7)); /* the test encoder agrees with the hand packing */
	dmr_emb_rx_t r;
	rx_t o;
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_lc(&r, hdr, &o);
	T_EQ(o.ta, 1);
	T_CHECK(!strcmp(o.text, "ON4ABC"));
	T_CHECK(!strcmp(r.ta, "ON4ABC"));
	T_EQ(o.lc, 0);
	T_EQ(o.misplaced + o.clobbered + o.unterminated, 0);

	T_CASE("TA 7-bit: 31 characters over the header and all three blocks");
	T_EQ(strlen(S31), 31);
	ta_7bit(a, 31, S31);
	EXPECT_ALIAS(a, "0123", S31);
	EXPECT_ALIAS(a, "0321", S31); /* blocks in any order once the header is in */
	EXPECT_ALIAS(a, "0213", S31);
	EXPECT_NONE(a, "012");
	EXPECT_NONE(a, "013");
	EXPECT_NONE(a, "023");

	T_CASE("TA ISO-8859-1: e-acute and u-umlaut become UTF-8");
	static const uint8_t iso[] = { 'Z', 'o', 0xEB, ' ', 'M', 0xFC, 'l', 'l', 'e', 'r', ' ', 0xE9 };
	ta_bytes(a, TA_ISO, (int)sizeof iso, iso, sizeof iso);
	EXPECT_ALIAS(a, "01", "Zo\xC3\xAB M\xC3\xBC" "ller \xC3\xA9");
	EXPECT_NONE(a, "0");

	T_CASE("TA UTF-8: multi-byte \"Zoë 東京\"");
	ta_bytes(a, TA_UTF8, (int)strlen(ZOE), ZOE, strlen(ZOE));
	EXPECT_ALIAS(a, "01", ZOE);
	EXPECT_NONE(a, "0");

	T_CASE("TA UTF-16BE: \"Zoë 東京\" and a surrogate pair");
	static const uint16_t zoe16[] = { 0x005A, 0x006F, 0x00EB, 0x0020, 0x6771, 0x4EAC };
	ta_utf16(a, 6, zoe16, 6);
	EXPECT_ALIAS(a, "01", ZOE);
	EXPECT_NONE(a, "0");
	static const uint16_t radio[] = { '7', '3', ' ', 0xD83D, 0xDCFB }; /* "73 " U+1F4FB */
	ta_utf16(a, 5, radio, 5);
	EXPECT_ALIAS(a, "01", "73 \xF0\x9F\x93\xBB");

	T_CASE("TA: every length needs exactly the blocks it fills");
	static const struct { int fmt, max; } F[] = {
		{ TA_7BIT, 31 }, { TA_ISO, 27 }, { TA_UTF8, 27 }, { TA_UTF16, 13 },
	};
	for (size_t f = 0; f < sizeof F / sizeof F[0]; f++)
		for (int len = 1; len <= F[f].max; len++) {
			char want[40], part[5];
			for (int i = 0; i < len; i++)
				want[i] = (char)('A' + (i * 7 + len) % 26);
			want[len] = 0;
			if (F[f].fmt == TA_7BIT) {
				ta_7bit(a, len, want);
			} else if (F[f].fmt == TA_UTF16) {
				uint16_t u[13];
				for (int i = 0; i < len; i++)
					u[i] = (uint16_t)want[i];
				ta_utf16(a, len, u, len);
			} else {
				ta_bytes(a, F[f].fmt, len, want, (size_t)len);
			}
			snprintf(part, sizeof part, "%s", parts_for(F[f].fmt, len));
			EXPECT_ALIAS(a, part, want);
			size_t pl = strlen(part);
			if (pl > 1) { /* one block short: nothing */
				part[pl - 1] = 0;
				EXPECT_NONE(a, part);
			}
		}
	T_EQ(blocks_needed(TA_7BIT, 7), 0); /* the sweep above covers every boundary */
	T_EQ(blocks_needed(TA_7BIT, 8), 1);
	T_EQ(blocks_needed(TA_ISO, 6), 0);
	T_EQ(blocks_needed(TA_ISO, 7), 1);
	T_EQ(blocks_needed(TA_UTF16, 3), 0);
	T_EQ(blocks_needed(TA_UTF16, 13), 3);
}

/* ---- Talker Alias assembly rules --------------------------------------------------- */

static void ta_rule_cases(void)
{
	uint8_t a[28], x[28], y[28];
	dmr_emb_rx_t r;
	rx_t o;

	T_CASE("TA: parts with FID != 0 are ignored");
	ta_7bit(a, 6, "ON4ABC");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, a, "0", 0x10, &o);
	send_parts(&r, a, "0", 0x01, &o);
	send_parts(&r, a, "0", 0xFF, &o);
	T_EQ(o.ta, 0);
	send_parts(&r, a, "0", 0, &o);
	T_EQ(o.ta, 1);
	ta_7bit(a, 20, "ON4ABC Jan from Gent");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, a, "0", 0, &o);
	send_parts(&r, a, "12", 0x10, &o);
	T_EQ(o.ta, 0);
	send_parts(&r, a, "1", 0, &o);
	T_EQ(o.ta, 0);
	send_parts(&r, a, "2", 0, &o);
	T_EQ(o.ta, 1);
	T_CHECK(!strcmp(o.text, "ON4ABC Jan from Gent"));
	ta_7bit(x, 6, "XX9XXX"); /* nor does an FID != 0 header replace (restart) the standard one */
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, a, "01", 0, &o);
	send_parts(&r, x, "0", 0x10, &o);
	send_parts(&r, a, "2", 0, &o);
	T_EQ(o.ta, 1);
	T_CHECK(!strcmp(o.all, "ON4ABC Jan from Gent"));

	T_CASE("TA: blocks without a header before them are ignored");
	ta_7bit(a, 31, S31);
	EXPECT_NONE(a, "123");
	EXPECT_NONE(a, "1230");
	EXPECT_NONE(a, "12301");
	EXPECT_ALIAS(a, "1230123", S31);

	T_CASE("TA: a length beyond what arrives, or one no blocks can hold, gives nothing");
	ta_7bit(a, 20, "ON4ABC Jan from Gent");
	EXPECT_NONE(a, "01010101");
	ta_7bit(a, 31, "ON4ABC");
	EXPECT_NONE(a, "012");
	for (int len = 28; len <= 31; len++) {
		ta_bytes(a, TA_ISO, len, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0", 27);
		EXPECT_NONE(a, "0123");
		ta_bytes(a, TA_UTF8, len, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0", 27);
		EXPECT_NONE(a, "0123");
	}
	static const uint16_t u13[13] = { 'A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J', 'K', 'L', 'M' };
	for (int len = 14; len <= 31; len++) {
		ta_utf16(a, len, u13, 13);
		EXPECT_NONE(a, "0123");
	}
	for (int fmt = 0; fmt < 4; fmt++) { /* length 0 */
		ta_bytes(a, fmt, 0, "ABCDEFGHIJKLMNOPQRSTUVWXYZ0", 27);
		EXPECT_NONE(a, "0123");
	}

	T_CASE("TA: a changed header restarts the assembly (no mixing)");
	ta_7bit(x, 20, "AAAAAAABBBBBBBBCCCCC");
	ta_7bit(y, 20, "DDDDDDDEEEEEEEEFFFFF");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, x, "012", 0, &o);
	T_EQ(o.ta, 1);
	send_parts(&r, y, "02", 0, &o); /* X's block 1 must not complete Y */
	T_EQ(o.ta, 1);
	send_parts(&r, y, "1", 0, &o);
	T_EQ(o.ta, 2);
	T_CHECK_MSG(!strcmp(o.all, "AAAAAAABBBBBBBBCCCCC|DDDDDDDEEEEEEEEFFFFF"), "got %s", o.all);
	ta_7bit(x, 15, "ON4ABCDEFGHIJKL"); /* headers that differ in the length alone */
	ta_7bit(y, 12, "ON4ABCDXYZWV");
	T_CHECK(x[0] != y[0] && !memcmp(x + 1, y + 1, 6));
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, x, "01", 0, &o);
	T_EQ(o.ta, 1);
	send_parts(&r, y, "0", 0, &o); /* X's block 1 must not complete Y */
	T_EQ(o.ta, 1);
	send_parts(&r, y, "1", 0, &o);
	T_EQ(o.ta, 2);
	T_CHECK_MSG(!strcmp(o.all, "ON4ABCDEFGHIJKL|ON4ABCDXYZWV"), "got %s", o.all);
	ta_bytes(x, TA_ISO, 10, "ON4ABC Jan", 10); /* headers that differ in the format alone */
	ta_bytes(y, TA_UTF8, 10, "ON4ABC Pet", 10);
	T_CHECK(x[0] != y[0] && !memcmp(x + 1, y + 1, 6));
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, x, "01", 0, &o);
	T_EQ(o.ta, 1);
	send_parts(&r, y, "0", 0, &o);
	T_EQ(o.ta, 1);
	send_parts(&r, y, "1", 0, &o);
	T_EQ(o.ta, 2);
	T_CHECK_MSG(!strcmp(o.all, "ON4ABC Jan|ON4ABC Pet"), "got %s", o.all);

	T_CASE("TA: a changed block restarts the assembly (no mixing)");
	ta_7bit(x, 20, "SAMEHDR11111111AAAAA");
	ta_7bit(y, 20, "SAMEHDR22222222BBBBB");
	T_CHECK(!memcmp(x, y, 7)); /* the same header */
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, x, "01", 0, &o);  /* X: header + block 1; block 2 still missing */
	send_parts(&r, y, "12", 0, &o);  /* Y's block 1 differs: restart; its block 2 then has no header */
	T_EQ(o.ta, 0);
	send_parts(&r, y, "02", 0, &o);  /* X's block 1 is gone with the restart */
	T_EQ(o.ta, 0);
	send_parts(&r, y, "1", 0, &o);
	T_EQ(o.ta, 1);
	T_CHECK_MSG(!strcmp(o.all, "SAMEHDR22222222BBBBB"), "got %s", o.all);

	T_CASE("TA: identical repeats change nothing");
	ta_7bit(a, 20, "ON4ABC Jan from Gent");
	EXPECT_ALIAS(a, "0101012", "ON4ABC Jan from Gent");
	EXPECT_ALIAS(a, "0102010201020", "ON4ABC Jan from Gent");

	T_CASE("TA: the same alias assembled again after a restart is not returned again");
	memcpy(x, a, sizeof x);
	x[21] ^= 0x55; /* another (unused) block 3 */
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, a, "0123", 0, &o);
	send_parts(&r, x, "3", 0, &o); /* block 3 changed: start over */
	send_parts(&r, a, "012", 0, &o);
	T_EQ(o.ta, 1);
	T_CHECK(!strcmp(o.all, "ON4ABC Jan from Gent"));

	T_CASE("TA: repeated superframes do not return it again");
	uint8_t grp[9];
	lc_bytes(grp, 0x00, 0, 0, 91, 1234567);
	ta_7bit(a, 31, S31);
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	for (int i = 0; i < 5; i++) {
		send_parts(&r, a, "0123", 0, &o);
		send_lc(&r, grp, &o);
	}
	T_EQ(o.ta, 1);
	T_EQ(o.lc, 5);
	T_CHECK(!strcmp(r.ta, S31));
	T_EQ(o.misplaced + o.clobbered + o.unterminated, 0);

	T_CASE("TA: returned again only when it differs from the last one returned");
	ta_7bit(x, 6, "ON4ABC");
	ta_7bit(y, 6, "ON4XYZ");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, x, "00", 0, &o);
	send_parts(&r, y, "00", 0, &o);
	send_parts(&r, x, "0", 0, &o);
	send_parts(&r, x, "0", 0, &o);
	send_parts(&r, y, "0", 0, &o);
	T_EQ(o.ta, 4);
	T_CHECK_MSG(!strcmp(o.all, "ON4ABC|ON4XYZ|ON4ABC|ON4XYZ"), "got %s", o.all);

	T_CASE("reset: nothing carries over to the next stream");
	ta_7bit(a, 31, S31);
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	send_parts(&r, a, "01", 0, &o);
	dmr_emb_rx_reset(&r);           /* new stream */
	send_parts(&r, a, "23", 0, &o);
	T_EQ(o.ta, 0);                  /* stream 2 has no header of its own */
	send_parts(&r, a, "0123", 0, &o);
	T_EQ(o.ta, 1);
	send_lc(&r, grp, &o);
	T_EQ(r.lc_valid, 1);
	dmr_emb_rx_reset(&r);
	T_EQ(r.ta[0], 0);
	T_EQ(r.lc_valid, 0);
	T_EQ(r.lc.src, 0);
	send_parts(&r, a, "0123", 0, &o);
	T_EQ(o.ta, 2);                  /* the same alias in a new stream is news */
	sf_t s;
	sf_build(&s, grp);              /* fragments B, C before a reset and D, E after it */
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	rx_burst(&r, s.b[0], 0, 1, &o);
	rx_burst(&r, s.b[1], 1, 0, &o);
	rx_burst(&r, s.b[2], 2, 0, &o);
	dmr_emb_rx_reset(&r);
	rx_burst(&r, s.b[3], 3, 0, &o);
	rx_burst(&r, s.b[4], 4, 0, &o);
	rx_burst(&r, s.b[5], 5, 0, &o);
	T_EQ(o.lc, 0);
	T_EQ(r.lc_valid, 0);
}

/* ---- Talker Alias content rules ----------------------------------------------------- */

/* "AB" + seq + "CD" sent as a UTF-8 alias: 0 = no alias came back, 1 = exactly
 * that text came back, -1 = anything else (another text, or misbehaviour). */
static int utf8_alias(const char *seq)
{
	char s[32];
	uint8_t a[28];
	rx_t o;
	snprintf(s, sizeof s, "AB%sCD", seq);
	int len = (int)strlen(s);
	ta_bytes(a, TA_UTF8, len, s, (size_t)len);
	int n = alias_of(a, parts_for(TA_UTF8, len), &o);
	if (o.misplaced + o.clobbered + o.unterminated)
		return -1;
	if (n == 0)
		return 0;
	return n == 1 && !strcmp(o.text, s) ? 1 : -1;
}

static void ta_content_cases(void)
{
	uint8_t a[28];

	T_CASE("TA: control characters are rejected (7-bit)");
	static const uint8_t c7[][6] = {
		{ 'O', 'N', '4', 0x07, 'B', 'C' }, { 'O', 'N', '4', 'A', 'B', 0x7F }, { 'O', 'N', 0, 'A', 'B', 'C' },
		{ 'O', 'N', '\t', 'A', 'B', 'C' }, { 'O', 'N', '4', 'A', 'B', '\n' }, { 0x1B, 'N', '4', 'A', 'B', 'C' },
	};
	for (size_t i = 0; i < sizeof c7 / sizeof c7[0]; i++) {
		ta_7bit_n(a, 6, c7[i], 6);
		EXPECT_NONE(a, "0");
	}

	T_CASE("TA: control characters are rejected (ISO-8859-1, UTF-8, UTF-16)");
	static const uint8_t ci[][4] = { { 'O', 'N', 0x85, 'A' }, { 'O', 'N', 0x9F, 'A' }, { 'O', 'N', 0x80, 'A' },
					 { 'O', 'N', 0x7F, 'A' }, { 'O', 'N', 0x0D, 'A' } };
	for (size_t i = 0; i < sizeof ci / sizeof ci[0]; i++) {
		ta_bytes(a, TA_ISO, 4, ci[i], 4);
		EXPECT_NONE(a, "0");
	}
	T_EQ(utf8_alias("\xC2\x85"), 0);     /* C1 NEL */
	T_EQ(utf8_alias("\xC2\x9B"), 0);     /* C1 CSI */
	T_EQ(utf8_alias("\x1B[2J"), 0);      /* C0 ESC */
	T_EQ(utf8_alias("\x7F"), 0);
	static const uint16_t cu[][3] = { { 'O', 0x0007, 'N' }, { 'O', 0x0085, 'N' }, { 'O', 0x007F, 'N' },
					  { 'O', 0x0000, 'N' } };
	for (size_t i = 0; i < sizeof cu / sizeof cu[0]; i++) {
		ta_utf16(a, 3, cu[i], 3);
		EXPECT_NONE(a, "0");
	}

	T_CASE("TA: line separators and bidi controls are rejected");
	T_EQ(utf8_alias("\xE2\x80\xAE"), 0);  /* U+202E RLO */
	T_EQ(utf8_alias("\xE2\x80\xAA"), 0);  /* U+202A LRE */
	T_EQ(utf8_alias("\xE2\x81\xA6"), 0);  /* U+2066 LRI */
	T_EQ(utf8_alias("\xE2\x81\xA9"), 0);  /* U+2069 PDI */
	T_EQ(utf8_alias("\xE2\x80\x8F"), 0);  /* U+200F RLM */
	T_EQ(utf8_alias("\xD8\x9C"), 0);      /* U+061C ALM */
	T_EQ(utf8_alias("\xE2\x80\xA8"), 0);  /* U+2028 */
	T_EQ(utf8_alias("\xE2\x80\xA9"), 0);  /* U+2029 */
	static const uint16_t rlo[] = { 'O', 0x202E, 'N' };
	ta_utf16(a, 3, rlo, 3);
	EXPECT_NONE(a, "0");

	T_CASE("TA UTF-8: malformed sequences are rejected");
	static const char *const bad[] = {
		"\xC0\xAF", "\xC1\xBF", "\xE0\x80\xAF", "\xE0\x9F\xBF", "\xF0\x80\x80\xAF", "\xF0\x8F\xBF\xBF",
		"\xED\xA0\x80", "\xED\xBF\xBF", "\xED\xA0\xBD\xED\xB2\xBB", "\xF4\x90\x80\x80", "\xF5\x80\x80\x80",
		"\xF8\x88\x80\x80\x80", "\xFE", "\xFF", "\x80", "\xBF", "\xC3\x28", "\xE6\x9D\x28",
		"\xF0\x9F\x93\x28", "\xC3", "\xE6\x9D", "\xF0\x9F\x93", "\xC3\xAB\xAB",
	};
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++)
		T_CHECK_MSG(utf8_alias(bad[i]) == 0, "sequence %zu not rejected", i);
	ta_bytes(a, TA_UTF8, 3, "Zo\xC3\xAB", 4); /* the length cuts a sequence */
	EXPECT_NONE(a, "0");
	ta_bytes(a, TA_UTF8, 3, "AB\xE6\x9D\xB1", 5);
	EXPECT_NONE(a, "0");

	T_CASE("TA UTF-8: well-formed boundary code points are accepted");
	static const char *const good[] = {
		"\xC2\xA0", "\xDF\xBF", "\xE0\xA0\x80", "\xED\x9F\xBF", "\xEE\x80\x80", "\xEF\xBF\xBD",
		"\xF0\x90\x80\x80", "\xF4\x8F\xBF\xBF", "\xC3\xAB", "\xE2\x80\x8B",
	};
	for (size_t i = 0; i < sizeof good / sizeof good[0]; i++)
		T_CHECK_MSG(utf8_alias(good[i]) == 1, "sequence %zu not accepted as is", i);
	ta_bytes(a, TA_ISO, 6, "ON\xA0" "4AB", 6); /* NBSP is no control character */
	EXPECT_ALIAS(a, "0", "ON\xC2\xA0" "4AB");

	T_CASE("TA UTF-16: unpaired surrogates are rejected");
	static const struct { uint16_t u[4]; int n; } us[] = {
		{ { 'A', 0xD83D }, 2 }, { { 'A', 0xD83D, 'B' }, 3 }, { { 'A', 0xDCFB, 'B' }, 3 },
		{ { 'A', 0xD83D, 0xD83D, 0xDCFB }, 4 }, { { 0xDCFB, 0xD83D }, 2 }, { { 'A', 0xD83D, 0xDCFB }, 2 },
	};
	for (size_t i = 0; i < sizeof us / sizeof us[0]; i++) {
		ta_utf16(a, us[i].n, us[i].u, 4);
		EXPECT_NONE(a, "0123");
	}

	T_CASE("TA: trailing NUL and space padding is dropped");
	ta_7bit(a, 10, "ON4ABC    ");
	EXPECT_ALIAS(a, "01", "ON4ABC");
	static const uint8_t pad7[10] = { 'O', 'N', '4', 'A', 'B', 'C', 0, ' ', 0, 0 };
	ta_7bit_n(a, 10, pad7, 10);
	EXPECT_ALIAS(a, "01", "ON4ABC");
	ta_7bit(a, 9, "  ON4 ABC"); /* leading and inner spaces stay */
	EXPECT_ALIAS(a, "01", "  ON4 ABC");
	ta_bytes(a, TA_ISO, 12, "ON4ABC\0\0 \0\0 ", 12);
	EXPECT_ALIAS(a, "01", "ON4ABC");
	ta_bytes(a, TA_UTF8, 12, "Zo\xC3\xAB    \0\0\0\0", 12);
	EXPECT_ALIAS(a, "01", "Zo\xC3\xAB");
	static const uint16_t pad16[8] = { 'O', 'N', '4', 'A', 'B', 'C', 0, ' ' };
	ta_utf16(a, 8, pad16, 8);
	EXPECT_ALIAS(a, parts_for(TA_UTF16, 8), "ON4ABC");

	T_CASE("TA: nothing but padding is no alias");
	ta_7bit(a, 7, "       ");
	EXPECT_NONE(a, "0");
	ta_7bit(a, 7, "");
	EXPECT_NONE(a, "0");
	ta_bytes(a, TA_ISO, 6, "\0 \0 \0 ", 6);
	EXPECT_NONE(a, "0");
	ta_bytes(a, TA_UTF8, 27, "", 0);
	EXPECT_NONE(a, "0123");
}

/* ---- hostile input ----------------------------------------------------------------- */

/* Independent check of what may come out: well-formed UTF-8, no C0/DEL/C1, no
 * line separator or bidi control, not empty, no trailing space, fits. */
static int text_ok(const char *t)
{
	const uint8_t *s = (const uint8_t *)t;
	size_t n = strnlen(t, DMR_TA_TEXT_MAX);
	if (n == 0 || n >= DMR_TA_TEXT_MAX || s[n - 1] == ' ')
		return 0;
	for (size_t i = 0; i < n;) {
		uint32_t cp;
		size_t k;
		if (s[i] < 0x80) {
			cp = s[i];
			k = 1;
		} else if ((s[i] & 0xE0) == 0xC0) {
			cp = s[i] & 0x1Fu;
			k = 2;
		} else if ((s[i] & 0xF0) == 0xE0) {
			cp = s[i] & 0x0Fu;
			k = 3;
		} else if ((s[i] & 0xF8) == 0xF0) {
			cp = s[i] & 0x07u;
			k = 4;
		} else {
			return 0;
		}
		if (i + k > n)
			return 0;
		for (size_t j = 1; j < k; j++) {
			if ((s[i + j] & 0xC0) != 0x80)
				return 0;
			cp = (cp << 6) | (s[i + j] & 0x3Fu);
		}
		static const uint32_t min[5] = { 0, 0, 0x80, 0x800, 0x10000 };
		if (cp < min[k] || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF))
			return 0;
		if (cp < 0x20 || (cp >= 0x7F && cp <= 0x9F) || cp == 0x2028 || cp == 0x2029 || cp == 0x061C ||
		    cp == 0x200E || cp == 0x200F || (cp >= 0x202A && cp <= 0x202E) || (cp >= 0x2066 && cp <= 0x2069))
			return 0;
		i += k;
	}
	return 1;
}

static void hostile_cases(void)
{
	dmr_emb_rx_t r;
	rx_t o;
	uint8_t b[DMR_FRAME_BYTES];
	char out[DMR_TA_TEXT_MAX];

	T_CASE("hostile: NULL arguments");
	memset(b, 0, sizeof b);
	dmr_emb_rx_reset(NULL);
	T_EQ(dmr_emb_rx_burst(NULL, b, 1, 0, out), 0);
	dmr_emb_rx_reset(&r);
	T_EQ(dmr_emb_rx_burst(&r, NULL, 1, 0, out), 0);
	uint8_t a[28], tl[9];
	sf_t s;
	ta_7bit(a, 6, "ON4ABC"); /* no ta_out: the alias is still noticed, and kept in r.ta */
	ta_lc(tl, a, 0, 0);
	sf_build(&s, tl);
	int got = 0;
	for (int v = 0; v < 6; v++)
		got |= dmr_emb_rx_burst(&r, s.b[v], s.vseq[v], s.ft[v], NULL);
	T_EQ(got, DMR_EMB_TA);
	T_CHECK(!strcmp(r.ta, "ON4ABC"));

	T_CASE("hostile: random bursts, vseq and frame types");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	static const int odd[] = { INT_MIN, -1, 6, 7, 15, 16, 255, INT_MAX };
	for (int i = 0; i < 100000; i++) {
		for (int k = 0; k < DMR_FRAME_BYTES; k++)
			b[k] = (uint8_t)rnd();
		int vseq = (int)(rnd() % 8), ft = (int)(rnd() % 4);
		if (i % 7 == 0)
			vseq = odd[rnd() % 8];
		if (i % 11 == 0)
			ft = odd[rnd() % 8];
		rx_burst(&r, b, vseq, ft, &o);
	}
	T_EQ(o.misplaced + o.clobbered + o.unterminated, 0);
	T_CHECK(o.ta == 0 || text_ok(o.text));

	T_CASE("hostile: well-protected random alias parts only ever give clean text");
	dmr_emb_rx_reset(&r);
	memset(&o, 0, sizeof o);
	int dirty = 0;
	for (int i = 0; i < 20000; i++) {
		if (i % 400 == 0)
			dmr_emb_rx_reset(&r);
		uint8_t lc[9];
		lc[0] = (uint8_t)(4 + rnd() % 4);
		lc[1] = rnd() % 16 ? 0 : (uint8_t)rnd();
		for (int k = 2; k < 9; k++)
			lc[k] = (uint8_t)rnd();
		if (lc[0] == 4 && rnd() % 2) /* often a short length, so that some complete */
			lc[2] = (uint8_t)((lc[2] & 0xC1) | ((rnd() % 8) << 1));
		if (rnd() % 3 == 0) /* and often printable data */
			for (int k = lc[0] == 4 ? 3 : 2; k < 9; k++)
				lc[k] = (uint8_t)(0x41 + rnd() % 26);
		int before = o.ta;
		send_lc(&r, lc, &o);
		if (o.ta != before && !text_ok(o.text))
			dirty++;
	}
	T_EQ(dirty, 0);
	T_EQ(o.misplaced + o.clobbered + o.unterminated, 0);
	T_CHECK_MSG(o.ta > 20, "only %d aliases came out: the check above proved little", o.ta);
}

int main(void)
{
	emb_cases();
	lc_cases();
	fec_cases();
	seq_cases();
	ta_format_cases();
	ta_rule_cases();
	ta_content_cases();
	hostile_cases();
	return t_done("test_ta");
}
