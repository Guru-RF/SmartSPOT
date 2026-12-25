/* test_mbelib.c — the optional, out-of-tree mbelib adapter
 * (contrib/vocoder-plugins/mbelib), built against an mbelib checkout that the
 * person running the tests supplied (make test MBELIB_DIR=...). Not part of
 * the default test run; nothing of mbelib is in this repository.
 *
 * This is the one suite in which a real speech decoder runs. What it shows:
 *   - the plugin loads through the real loader and passes the same
 *     known-answer tests any plugin must pass;
 *   - it is receive-only, says so, and the seam refuses to transmit with it;
 *   - voiced frames built from each codec's bit allocation come out at the
 *     pitch their pitch field names — for every pitch code of both codecs;
 *   - damaged frames are repeated a few times and then muted, any nine bytes
 *     give 20 ms of audio back, nothing is printed;
 *   - with no stick anywhere, each network backend plays what it receives.
 *
 * What it cannot show: how speech sounds, or that a DVSI chip would agree.
 * The frames are synthetic; no recording made by a chip is available here.
 */
#include "t.h"
#include "netrig.h"

#include "bm/brandmeister.h"
#include "vocoder/ambe_fec.h"
#include "vocoder/vocoder.h"
#include "vocoder/vocoder_kat.h"
#include "vocoder/vocoder_soft.h"

#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef T_MBELIB_DSTAR
#define T_MBELIB_DSTAR 0        /* set by the Makefile: was the D-STAR file there? */
#endif

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE
#define N 160

static const char *plugin_path;

static uint32_t rnd_state = 0xC0FFEEu;
static uint32_t rnd(void)
{
	rnd_state = rnd_state * 1664525u + 1013904223u;
	return rnd_state >> 8;
}

static vocoder_t *mk(void)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = VOC_SOFTWARE;          /* and no hardware anywhere */
	snprintf(c.plugin, sizeof c.plugin, "%s", plugin_path);
	return vocoder_new(&c);
}

static double rms(const int16_t *x, int n)
{
	double e = 0.0;
	for (int i = 0; i < n; i++) e += (double)x[i] * x[i];
	return n > 0 ? sqrt(e / n) : 0.0;
}

/* Best normalised autocorrelation for a period between lo and hi samples,
 * after an 8-sample running mean (the pitch, not the top octave). */
static double periodic(const int16_t *x, int n, int lo, int hi)
{
	double y[16000];                 /* on the stack: several threads use this */
	double best = -1.0;
	if (n > (int)(sizeof y / sizeof y[0])) n = (int)(sizeof y / sizeof y[0]);
	for (int i = 0; i < n; i++) {
		double a = 0.0;
		for (int k = 0; k < 8 && i - k >= 0; k++) a += x[i - k];
		y[i] = a / 8.0;
	}
	for (int l = lo; l <= hi; l++) {
		double num = 0.0, d0 = 0.0, d1 = 0.0;
		for (int i = 0; i + l < n; i++) {
			num += y[i] * y[i + l];
			d0 += y[i] * y[i];
			d1 += y[i + l] * y[i + l];
		}
		double c = (d0 > 0.0 && d1 > 0.0) ? num / sqrt(d0 * d1) : 0.0;
		if (c > best) best = c;
	}
	return best;
}

/* The pitch period a b0 code stands for in this decoder, and the test frame. */
static double period_of(vocoder_codec_t c, int b0)
{
	return c == A2 ? 8000.0 / vocoder_kat_ambe2_f0(b0) : vocoder_kat_dstar_period(b0);
}

static void voiced(vocoder_codec_t c, int b0, uint8_t fr[9])
{
	if (c == A2) vocoder_kat_ambe2_voiced(b0, fr);
	else vocoder_kat_dstar_voiced(b0, fr);
}

/* The share of the signal's energy that sits on whole multiples of the pitch
 * frequency 1/per (cycles per sample): ~1 for a signal with that pitch, small
 * for one with another pitch. Works when the period is not a whole number of
 * samples and when one high harmonic carries most of the energy — the case of
 * the D-STAR test frames, where a time-domain lag test misreads the pitch.
 * The period is searched within +-1 % (rounding of the decoder's own table). */
static double harmonic_share(const int16_t *x, int n, double per)
{
	double total = 0.0, best = 0.0;
	if (n > 8 * N) n = 8 * N;
	for (int i = 0; i < n; i++) total += (double)x[i] * x[i];
	if (total <= 0.0) return 0.0;
	for (int s = -10; s <= 10; s++) {
		const double f0 = 1.0 / (per * (1.0 + s * 0.001));
		const int K = (int)floor(0.47 / f0);
		double e = 0.0;
		for (int k = 1; k <= K; k++) {
			const double w = 2.0 * M_PI * k * f0;
			double re = 0.0, im = 0.0;
			for (int i = 0; i < n; i++) {
				re += x[i] * cos(w * i);
				im -= x[i] * sin(w * i);
			}
			e += 2.0 * (re * re + im * im) / n;
		}
		if (e / total > best) best = e / total;
	}
	return best;
}

/* How clearly x has the pitch of code b0. AMBE+2: repeats at the standard's
 * period, to the sample. D-STAR: energy on the harmonics of the pitch. */
static double at_pitch(vocoder_codec_t c, int b0, const int16_t *x, int n)
{
	double per = period_of(c, b0);
	int lag = (int)lrint(per);
	if (c == A2) return periodic(x, n, lag - 1, lag + 1);
	return harmonic_share(x, n, per);
}

static const char *cname(vocoder_codec_t c) { return c == A2 ? "AMBE+2" : "D-STAR"; }
static int n_codecs(void) { return T_MBELIB_DSTAR ? 2 : 1; }

/* ---- 1. loading ----------------------------------------------------------- */

static void loads(void)
{
	char err[256] = "";
	T_CASE("the plugin loads and describes itself truthfully");
	t_log_reset();
	vocoder_soft_t *s = vocoder_soft_load(plugin_path, err, sizeof err);
	T_CHECK_MSG(s != NULL, "load failed: %s", err);
	if (!s) return;
	const smartspot_vocoder_plugin_t *p = s->p;
	T_CHECK(!strcmp(p->name, "mbelib"));
	T_CHECK_MSG(!strcmp(p->version, "1.3.0"), "version '%s'", p->version);
	T_CHECK(!strcmp(p->license, "ISC"));
	T_CHECK_MSG(strstr(p->origin, "decode only") != NULL, "origin '%s'", p->origin);
	T_CHECK(p->encode == NULL);
	T_EQ(p->caps[SSV_CODEC_AMBE2_3600X2450], SSV_CAP_DECODE);
	T_EQ(p->caps[SSV_CODEC_AMBE_3600X2400], T_MBELIB_DSTAR ? SSV_CAP_DECODE : 0u);
	T_EQ(p->flags & SSV_FLAG_THREADSAFE, 0u);
	T_EQ(t_log_count("passed its known-answer test"), n_codecs());
	T_EQ(t_log_count("FAILED its known-answer test"), 0);
	T_EQ(t_log_count("license ISC"), 1);
	/* a codec it was not built for cannot be opened behind the seam's back */
	if (!T_MBELIB_DSTAR) T_CHECK(p->open(SSV_CODEC_AMBE_3600X2400) == NULL);
	T_CHECK(p->open(7) == NULL);
	vocoder_soft_free(s);
}

/* ---- 2. behind the seam: receive only ------------------------------------- */

static void receive_only(void)
{
	char d[200];
	int16_t pcm[N] = { 0 };
	uint8_t fr[9];
	T_CASE("behind the seam it decodes and never encodes");
	t_log_reset();
	vocoder_t *v = mk();
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_EQ(vocoder_route(v, DS, DEC), T_MBELIB_DSTAR ? VOC_SOFTWARE : VOC_NONE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_NONE);
	vocoder_describe(v, A2, d, sizeof d);
	T_CHECK_MSG(!strcmp(d, "decode=software:mbelib 1.3.0 (ISC) encode=none"), "'%s'", d);

	T_CHECK(vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count_level(1, "brandmeister: vocoder is RECEIVE-ONLY"), 1);
	T_EQ(t_log_count("transmitting to BrandMeister will be refused"), 1);
	T_EQ(vocoder_backend_ready(v, DS, "dstar", "D-STAR"), T_MBELIB_DSTAR ? true : false);
	if (T_MBELIB_DSTAR) T_EQ(t_log_count_level(1, "dstar: vocoder is RECEIVE-ONLY"), 1);
	else T_EQ(t_log_count("dstar: no usable AMBE 3600x2400 vocoder"), 1);

	for (int c = 0; c < n_codecs(); c++) {
		vocoder_stream_t *s = vocoder_stream_open(v, (vocoder_codec_t)c, "t");
		T_CHECK(vocoder_stream_can(s, DEC));
		T_CHECK(!vocoder_stream_can(s, ENC));
		memset(fr, 0x5A, sizeof fr);
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
		T_EQ(fr[0], 0x5A);                              /* and nothing was written */
		vocoder_stream_close(s);
	}
	vocoder_free(v);
}

/* ---- 3. frames with a known meaning --------------------------------------- */

static void known_frames(void)
{
	static const struct { vocoder_codec_t c; const uint8_t *fr; const char *what; double limit; } K[] = {
		{ A2, AMBE2_SILENCE,      "AMBE+2 silence", 20.0 },
		{ A2, AMBE2_NULL,         "AMBE+2 erasure",  1.0 },
		{ DS, AMBE_DSTAR_NULL,    "D-STAR null",   120.0 },
		{ DS, AMBE_DSTAR_SILENCE, "D-STAR silence", 120.0 },
	};
	T_CASE("the frames that mean nothing-to-say are quiet");
	vocoder_t *v = mk();
	for (size_t k = 0; k < sizeof K / sizeof K[0]; k++) {
		if ((int)K[k].c >= n_codecs()) continue;
		vocoder_stream_t *s = vocoder_stream_open(v, K[k].c, "t");
		int16_t buf[50 * N];
		int bad = 0;
		for (int i = 0; i < 50; i++)
			if (vocoder_decode(s, K[k].fr, 9, buf + i * N) != N) bad++;
		T_EQ(bad, 0);
		T_CHECK_MSG(rms(buf, 50 * N) < K[k].limit, "%s plays at RMS %.1f", K[k].what, rms(buf, 50 * N));
		vocoder_stream_close(s);
	}
	vocoder_free(v);
}

/* ---- 4. pitch: every pitch code of each codec ------------------------------ */

static void every_pitch(vocoder_codec_t c)
{
	char name[120];
	const int codes = c == A2 ? 120 : 124;
	int wrong = 0, faint = 0, worst_b0 = -1;
	double worst = 2.0;
	snprintf(name, sizeof name, "%s: a voiced frame plays at the pitch its pitch field names, all %d codes",
		 cname(c), codes);
	T_CASE(name);
	vocoder_t *v = mk();
	for (int b0 = 0; b0 < codes; b0++) {
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");   /* fresh decoder state */
		int16_t buf[24 * N];
		uint8_t fr[9];
		voiced(c, b0, fr);
		for (int i = 0; i < 24; i++) vocoder_decode(s, fr, 9, buf + i * N);
		vocoder_stream_close(s);
		const int16_t *x = buf + 8 * N;                         /* after the onset */
		double q = at_pitch(c, b0, x, 8 * N);
		/* and it must be THIS pitch: clearly less periodic a neighbour code away */
		if (rms(x, 16 * N) < 1000.0) faint++;
		if (q < 0.80) {
			/* say what was measured instead: the most periodic lag overall */
			int bl = 0;
			double bq = -1.0;
			for (int l = 16; l <= 250; l++) {
				double pq = periodic(x, 16 * N, l, l);
				if (pq > bq) { bq = pq; bl = l; }
			}
			fprintf(stderr, "  %s b0=%d: nominal period %.2f, at it %.2f; most periodic at %d samples (%.2f), RMS %.0f\n",
				cname(c), b0, period_of(c, b0), q, bl, bq, rms(x, 16 * N));
			wrong++;
		}
		if (q < worst) { worst = q; worst_b0 = b0; }
	}
	T_EQ(faint, 0);
	T_CHECK_MSG(wrong == 0, "%d of %d codes are not periodic at their pitch (worst: b0=%d, %.2f)",
		    wrong, codes, worst_b0, worst);

	/* The pitch really follows the field: a frame for one pitch does not
	 * repeat at the period of a pitch a quarter octave away. */
	int confused = 0;
	for (int b0 = 10; b0 < codes - 12; b0 += 7) {
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
		int16_t buf[24 * N];
		uint8_t fr[9];
		voiced(c, b0, fr);
		for (int i = 0; i < 24; i++) vocoder_decode(s, fr, 9, buf + i * N);
		vocoder_stream_close(s);
		if (at_pitch(c, b0 + 12, buf + 8 * N, 8 * N) >= at_pitch(c, b0, buf + 8 * N, 8 * N))
			confused++;
	}
	T_EQ(confused, 0);
	vocoder_free(v);
}

/* ---- 5. damaged frames: repeat, then mute ---------------------------------- */

static void damaged(vocoder_codec_t c)
{
	char name[120];
	snprintf(name, sizeof name, "%s: frames too damaged to correct are repeated three times, then muted", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
	int16_t pcm[N];
	uint8_t good[9], bad[9];
	voiced(c, 60, good);
	memcpy(bad, good, 9);
	/* four wrong bits inside the first Golay word: more than it can correct,
	 * and it knows (bits 0, 4, 8, 12 for AMBE+2; 0, 6, 12, 18 for D-STAR) */
	for (int i = 0; i < 4; i++) {
		int bit = (c == A2 ? 4 : 6) * i;
		bad[bit / 8] ^= (uint8_t)(0x80 >> (bit % 8));
	}
	T_CHECK(ambe_fec_errors((int)c, bad) >= 4);
	for (int i = 0; i < 12; i++) vocoder_decode(s, good, 9, pcm);
	T_CHECK(rms(pcm, N) > 1000.0);
	double r[10];
	for (int i = 0; i < 10; i++) {
		T_EQ(vocoder_decode(s, bad, 9, pcm), N);                /* not an error: audio comes back */
		r[i] = rms(pcm, N);
	}
	T_CHECK_MSG(r[0] > 1000.0 && r[1] > 1000.0 && r[2] > 1000.0, "repeats: %.0f %.0f %.0f", r[0], r[1], r[2]);
	for (int i = 4; i < 10; i++)
		T_CHECK_MSG(r[i] < 5.0, "bad frame %d still plays at RMS %.0f", i + 1, r[i]);
	/* and the stream comes back when the frames do */
	for (int i = 0; i < 12; i++) vocoder_decode(s, good, 9, pcm);
	T_CHECK(rms(pcm, N) > 1000.0);

	/* a frame with errors the code can correct plays like the clean one */
	uint8_t fixable[9];
	int16_t a[16 * N], b[16 * N];
	memcpy(fixable, good, 9);
	fixable[0] ^= 0x80;                                     /* one bit, in the first word */
	T_EQ(ambe_fec_errors((int)c, fixable), 1);
	vocoder_stream_t *s1 = vocoder_stream_open(v, c, "t"), *s2 = vocoder_stream_open(v, c, "t");
	for (int i = 0; i < 16; i++) {
		vocoder_decode(s1, good, 9, a + i * N);
		vocoder_decode(s2, fixable, 9, b + i * N);
	}
	T_CHECK_MSG(at_pitch(c, 60, b + 8 * N, 8 * N) > 0.8, "%.2f", at_pitch(c, 60, b + 8 * N, 8 * N));
	T_CHECK(!memcmp(a, b, sizeof a));                       /* corrected = the same audio */
	vocoder_stream_close(s1);
	vocoder_stream_close(s2);
	vocoder_stream_close(s);
	vocoder_free(v);
}

/* ---- 6. any nine bytes ------------------------------------------------------ */

/* Everything the decoder prints while `fn` runs, in bytes (it must be none:
 * the daemon's stderr is the system journal). */
static long printed_during(void (*fn)(vocoder_stream_t *), vocoder_stream_t *s)
{
	char path[600];
	snprintf(path, sizeof path, "%s/mbelib-stderr.txt", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	fflush(stderr);
	fflush(stdout);
	int keep_err = dup(2), keep_out = dup(1);
	int fd = open(path, O_CREAT | O_TRUNC | O_WRONLY, 0600);
	if (fd < 0 || keep_err < 0 || keep_out < 0) return -1;
	dup2(fd, 2);
	dup2(fd, 1);
	fn(s);
	fflush(stderr);
	fflush(stdout);
	dup2(keep_err, 2);
	dup2(keep_out, 1);
	close(keep_err);
	close(keep_out);
	struct stat st;
	long n = fstat(fd, &st) == 0 ? (long)st.st_size : -1;
	close(fd);
	return n;                       /* the file is truncated on the next run */
}

static int g_bad_returns, g_loud_tones;

static void sweep(vocoder_stream_t *s)
{
	int16_t pcm[N];
	uint8_t fr[9];
	/* random bytes */
	for (int i = 0; i < 20000; i++) {
		for (int k = 0; k < 9; k++) fr[k] = (uint8_t)rnd();
		if (vocoder_decode(s, fr, 9, pcm) != N) g_bad_returns++;
	}
}

static vocoder_codec_t g_codec;

/* Every value of every field, in frames whose FEC is valid — the frames that
 * reach the speech decoder untouched. */
static void sweep_fields(vocoder_stream_t *s)
{
	int16_t pcm[N];
	uint8_t fr[9];
	const int nbits = g_codec == A2 ? AMBE2_INFO_BITS : AMBE_DSTAR_INFO_BITS;
	for (int b0 = 0; b0 < 128; b0++) {
		for (int rep = 0; rep < 150; rep++) {
			uint8_t bits[49];
			ambe_fec_t f;
			for (int k = 0; k < nbits; k++) bits[k] = (uint8_t)(rnd() & 1);
			if (g_codec == A2) {
				static const int P0[7] = { 0, 1, 2, 3, 37, 38, 39 };
				for (int i = 0; i < 7; i++) bits[P0[i]] = (uint8_t)((b0 >> (6 - i)) & 1);
				ambe2_from_bits(bits, &f);
			} else {
				for (int i = 0; i < 6; i++) bits[i] = (uint8_t)((b0 >> (6 - i)) & 1);
				bits[48] = (uint8_t)(b0 & 1);
				ambe_dstar_from_bits(bits, &f);
			}
			ambe_fec_pack((int)g_codec, &f, fr);
			if (vocoder_decode(s, fr, 9, pcm) != N) g_bad_returns++;
			/* tone frames (pitch field 126/127): this decoder has no tone
			 * generator and must give silence, not noise */
			if (b0 >= 126 && rms(pcm, N) > 1.0) g_loud_tones++;
		}
	}
}

static void any_bytes(vocoder_codec_t c)
{
	char name[120];
	snprintf(name, sizeof name, "%s: any nine bytes give 20 ms of audio back, and nothing is printed", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
	g_bad_returns = g_loud_tones = 0;
	g_codec = c;
	T_EQ(printed_during(sweep, s), 0);
	T_EQ(printed_during(sweep_fields, s), 0);
	T_EQ(g_bad_returns, 0);
	T_EQ(g_loud_tones, 0);
	T_EQ(vocoder_route(v, c, DEC), VOC_SOFTWARE);           /* none of that counted as a fault */
	/* all-zero and all-one frames too */
	int16_t pcm[N];
	uint8_t z[9] = { 0 }, o[9];
	memset(o, 0xFF, sizeof o);
	T_EQ(vocoder_decode(s, z, 9, pcm), N);
	T_EQ(vocoder_decode(s, o, 9, pcm), N);
	vocoder_stream_close(s);
	vocoder_free(v);
}

/* ---- 7. streams and threads ------------------------------------------------ */

static void two_streams(vocoder_codec_t c)
{
	char name[120];
	snprintf(name, sizeof name, "%s: two streams do not share decoder state", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	vocoder_stream_t *s1 = vocoder_stream_open(v, c, "one"), *s2 = vocoder_stream_open(v, c, "two");
	int16_t a[16 * N], b[16 * N], alone[16 * N];
	uint8_t f1[9], f2[9];
	voiced(c, 30, f1);
	voiced(c, 95, f2);
	for (int i = 0; i < 16; i++) {                          /* interleaved, frame by frame */
		vocoder_decode(s1, f1, 9, a + i * N);
		vocoder_decode(s2, f2, 9, b + i * N);
	}
	vocoder_stream_t *s3 = vocoder_stream_open(v, c, "alone");
	for (int i = 0; i < 16; i++) vocoder_decode(s3, f1, 9, alone + i * N);
	T_CHECK_MSG(at_pitch(c, 30, a + 8 * N, 8 * N) > 0.8, "%.2f", at_pitch(c, 30, a + 8 * N, 8 * N));
	T_CHECK_MSG(at_pitch(c, 95, b + 8 * N, 8 * N) > 0.8, "%.2f", at_pitch(c, 95, b + 8 * N, 8 * N));
	/* all bands voiced: no random part, so sharing nothing means the same samples */
	T_CHECK(!memcmp(a, alone, sizeof a));
	vocoder_stream_close(s1);
	vocoder_stream_close(s2);
	vocoder_stream_close(s3);
	vocoder_free(v);
}

typedef struct { vocoder_t *v; vocoder_codec_t c; int b0; int bad; } job_t;

static void *job(void *arg)
{
	job_t *j = arg;
	vocoder_stream_t *s = vocoder_stream_open(j->v, j->c, "thread");
	int16_t buf[8 * N];
	uint8_t fr[9];
	voiced(j->c, j->b0, fr);
	for (int round = 0; round < 12; round++) {
		for (int i = 0; i < 8; i++)
			if (vocoder_decode(s, fr, 9, buf + i * N) != N) j->bad++;
		if (round >= 2 && at_pitch(j->c, j->b0, buf, 8 * N) < 0.8) j->bad++;
	}
	vocoder_stream_close(s);
	return NULL;
}

static void threads(void)
{
	T_CASE("six threads decode at once (the plugin is called one at a time)");
	vocoder_t *v = mk();
	pthread_t th[6];
	job_t jobs[6];
	for (int i = 0; i < 6; i++) {
		jobs[i] = (job_t){ v, (vocoder_codec_t)(i % n_codecs()), 20 + 15 * i, 0 };
		pthread_create(&th[i], NULL, job, &jobs[i]);
	}
	int bad = 0;
	for (int i = 0; i < 6; i++) { pthread_join(th[i], NULL); bad += jobs[i].bad; }
	T_EQ(bad, 0);
	vocoder_free(v);
}

/* ---- 8. the network backends, with no stick anywhere ----------------------- */

/* Voice for the fake peers: real frames of the codec at (about) that pitch. */
static void real_frame(int codec, int period, uint8_t frame[9])
{
	if (codec == C_A2) {
		int b0 = (int)lrint(45.368 * log2((double)period) - 195.626);
		vocoder_kat_ambe2_voiced(b0, frame);
	} else {
		int b0 = (int)lrint((log2((double)period) - 4.311767578125) / 2.1336e-2 - 0.5);
		vocoder_kat_dstar_voiced(b0, frame);
	}
}

static void network(const net_t *net)
{
	char name[160], msg[200];
	rig_t r;
	snprintf(name, sizeof name, "%s with only this plugin: what is received is played, transmit is refused", net->name);
	T_CASE(name);
	vocoder_t *v = mk();
	if (rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "%s did not connect to the fake peer", net->name); rig_down(&r); vocoder_free(v); return; }
	t_log_reset();

	int starts = 0, stops = 0;
	net->inject(r.peer, 50, 60, rig_listen, &r);            /* 1.2 s of voice at a 50-sample pitch */
	t_msleep(150);
	rig_listen(&r);
	net->events(r.w, &starts, &stops);
	T_EQ(starts, 1);
	T_CHECK_MSG(r.n_heard >= 40 * 320, "heard only %d samples", r.n_heard);
	if (r.n_heard >= 40 * 320) {
		const int16_t *x = r.heard + 10 * 320;              /* 16 kHz on the radio side */
		int n = r.n_heard - 10 * 320;
		if (n > 16000) n = 16000;
		T_CHECK_MSG(rms(x, n) > 1000.0, "RMS %.0f", rms(x, n));
		double q = periodic(x, n, 97, 103);                 /* 50 samples at 8 kHz = 100 at 16 kHz */
		T_CHECK_MSG(q > 0.6, "not periodic at the sent pitch (%.2f)", q);
		T_CHECK(periodic(x, n, 97, 103) > periodic(x, n, 70, 80));
	}
	T_WAIT((net->events(r.w, &starts, &stops), stops >= 1), 2500);
	T_EQ(stops, 1);

	/* transmit: turned away at the door, nothing on the network */
	T_EQ(rig_talk(&r, 30, 0), 0);
	net->tx_stop(r.w);
	t_msleep(300);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.voice_pkts + s.hdr + s.term + s.frames, 0);
	snprintf(msg, sizeof msg, "%s: transmit audio refused — no %s encoder", net->name,
		 net->codec == C_DS ? "AMBE 3600x2400" : "AMBE+2 3600x2450");
	T_EQ(t_log_count_level(1, msg), 1);
	T_EQ(t_log_count("encode=none"), 1);
	rig_down(&r);
	vocoder_free(v);
}

int main(void)
{
	plugin_path = getenv("T_MBELIB_PLUGIN");
	if (!plugin_path || !plugin_path[0]) {
		fprintf(stderr, "test_mbelib: T_MBELIB_PLUGIN is not set (run it through the Makefile)\n");
		return 2;
	}
	netrig_init();
	loads();
	receive_only();
	known_frames();
	for (int c = 0; c < n_codecs(); c++) {
		every_pitch((vocoder_codec_t)c);
		damaged((vocoder_codec_t)c);
		any_bytes((vocoder_codec_t)c);
		two_streams((vocoder_codec_t)c);
	}
	threads();
	netrig_frame = real_frame;
	network(&NET_BM);
	network(&NET_YS);
	if (T_MBELIB_DSTAR) network(&NET_DS);
	return t_done(T_MBELIB_DSTAR ? "test_mbelib (AMBE+2 and D-STAR decode)" : "test_mbelib (AMBE+2 decode only)");
}
