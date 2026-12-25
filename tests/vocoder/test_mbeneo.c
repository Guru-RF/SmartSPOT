/* test_mbeneo.c — the default software vocoder: the mbelib-neo plugin
 * (contrib/vocoder-plugins/mbelib-neo), built from the pinned source trees the
 * person running the tests supplied (make test MBELIB_NEO_DIR=... PFFFT_DIR=...).
 * Nothing of mbelib-neo is in this repository.
 *
 * The real encoder and the real decoder run here, with no stick anywhere:
 *   - the plugin loads through the real loader, passes the known-answer tests
 *     any plugin must pass, and says what it was built from;
 *   - it serves all four routes; nothing looks for a stick;
 *   - encoding is deterministic, every frame is a valid code word, and the
 *     pitch field of an encoded tone names the tone's pitch (read with
 *     SmartSPOT's own bit allocation, not with the library);
 *   - frames built from each codec's bit allocation (not by the library) play
 *     at the pitch they name; tones survive encode + decode;
 *   - streams share no state; threads may code at once;
 *   - any nine bytes give 20 ms of audio back;
 *   - each network backend (BrandMeister DMR, Fusion DN, D-STAR), against a
 *     fake peer on 127.0.0.1 speaking the real protocol framing, plays what it
 *     receives and transmits valid frames at the talked pitch.
 *
 * What it cannot show: how speech sounds, or that a DVSI chip or a real radio
 * agrees — above all for D-STAR, where no independent decoder confirms this
 * encoder (docs/VOCODER.md). Peers, frames and the stick-less node are
 * simulated; no RF, no reflector, no hardware.
 */
#include "t.h"
#include "netrig.h"

#include "vocoder/ambe_fec.h"
#include "vocoder/vocoder.h"
#include "vocoder/vocoder_kat.h"
#include "vocoder/vocoder_soft.h"

#include <math.h>
#include <pthread.h>

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE
#define N 160

static const char *plugin_path;
static vocoder_t *g_gen;          /* a second, separate instance: makes and checks frames */

static vocoder_t *mk(void)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = VOC_SOFTWARE;          /* and no hardware anywhere */
	snprintf(c.plugin, sizeof c.plugin, "%s", plugin_path);
	return vocoder_new(&c);
}

static const char *cname(vocoder_codec_t c) { return c == A2 ? "AMBE+2" : "D-STAR"; }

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
	double y[16000];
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

/* The largest share of the signal's energy that sits on whole multiples of a
 * pitch frequency, for pitch periods from per*lo to per*hi (steps of 0.1 %):
 * ~1 for a signal with such a pitch, small otherwise. Works when the period is
 * not a whole number of samples and when one high harmonic carries most of the
 * energy — the D-STAR test frames, where a time-domain lag test misreads the
 * pitch. *at gets the period that fitted best. */
static double harmonic_share(const int16_t *x, int n, double per, double lo, double hi, double *at)
{
	double total = 0.0, best = 0.0;
	if (n > 8 * N) n = 8 * N;
	for (int i = 0; i < n; i++) total += (double)x[i] * x[i];
	if (at) *at = 0.0;
	if (total <= 0.0) return 0.0;
	for (double sc = lo; sc <= hi + 1e-9; sc += 0.001) {
		const double f0 = 1.0 / (per * sc);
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
		if (e / total > best) { best = e / total; if (at) *at = per * sc; }
	}
	return best;
}

/* A voiced test signal: ten harmonics of 8000/period Hz, falling 1/k. The
 * phase carries on from call to call. Deterministic. */
static void harmonic(int16_t *pcm, int n, double period, double amp, double *t)
{
	for (int i = 0; i < n; i++) {
		double s = 0.0;
		for (int k = 1; k <= 10; k++)
			if (k / period < 0.45)
				s += cos(2.0 * M_PI * k * (*t) / period + 0.7 * k) / k;
		pcm[i] = (int16_t)lrint(amp * s);
		*t += 1.0;
	}
}

static uint64_t fnv(uint64_t h, const uint8_t *p, size_t n)
{
	for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ull; }
	return h;
}

/* The pitch a frame's pitch field names, in Hz, by SmartSPOT's bit allocation
 * (0 = not a voice pitch code). */
static double field_f0(vocoder_codec_t c, const uint8_t fr[9])
{
	ambe_fec_t f;
	if (ambe_fec_unpack((int)c, fr, &f) < 0) return 0.0;
	if (c == A2) {
		int b0 = ambe2_b0(&f);
		return b0 < 120 ? vocoder_kat_ambe2_f0(b0) : 0.0;
	}
	int b0 = ambe_dstar_b0(&f);
	return b0 < 120 ? 8000.0 / vocoder_kat_dstar_period(b0) : 0.0;
}

/* Encode `frames` frames of a tone of the given period on a fresh stream. */
static int encode_tone(vocoder_t *v, vocoder_codec_t c, double period, int frames, uint8_t (*out)[9])
{
	vocoder_stream_t *s = vocoder_stream_open(v, c, "enc");
	double t = 0.0;
	int bad = 0;
	for (int i = 0; i < frames; i++) {
		int16_t pcm[N];
		harmonic(pcm, N, period, 5000.0, &t);
		if (vocoder_encode(s, pcm, out[i], 9) != 9) bad++;
	}
	vocoder_stream_close(s);
	return bad;
}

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
	T_CHECK(!strcmp(p->name, "mbelib-neo"));
	T_CHECK_MSG(!strcmp(p->version, "2.6.15"), "version '%s'", p->version);
	T_CHECK(!strcmp(p->license, "GPL-2.0-or-later"));
	T_CHECK_MSG(strstr(p->origin, "ee5c8c3434079a4d8c892751b6ac18758df09eb5") != NULL, "origin '%s'", p->origin);
	T_CHECK_MSG(strstr(p->origin, "files match the reviewed revisions") != NULL, "origin '%s'", p->origin);
	T_CHECK(strstr(p->origin, "TETRA not built") != NULL);
	T_EQ(p->caps[SSV_CODEC_AMBE2_3600X2450], SSV_CAP_DECODE | SSV_CAP_ENCODE);
	T_EQ(p->caps[SSV_CODEC_AMBE_3600X2400], SSV_CAP_DECODE | SSV_CAP_ENCODE);
	T_CHECK((p->flags & SSV_FLAG_THREADSAFE) != 0);
	T_EQ(t_log_count("passed its known-answer test"), 4);
	T_EQ(t_log_count("FAILED its known-answer test"), 0);
	T_EQ(t_log_count("license GPL-2.0-or-later"), 1);
	T_CHECK(p->open(7) == NULL);
	vocoder_soft_free(s);
}

/* ---- 2. behind the seam: everything, and no stick -------------------------- */

static int g_find_calls;
static int counting_find(const char *hint, int baud, char *found, size_t found_cap,
			 char *id_out, size_t id_cap)
{
	(void)hint; (void)baud; (void)found; (void)found_cap; (void)id_out; (void)id_cap;
	g_find_calls++;
	return -1;
}

static void all_routes(void)
{
	char d[300], dev[160] = "auto";
	T_CASE("behind the seam it serves all four routes and nothing looks for a stick");
	t_log_reset();
	vocoder_t *v = mk();
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int dir = 0; dir < VOCODER_DIRS; dir++)
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)dir), VOC_SOFTWARE);
	vocoder_describe(v, DS, d, sizeof d);
	T_CHECK_MSG(!strcmp(d, "decode=software:mbelib-neo 2.6.15 (GPL-2.0-or-later) "
			       "encode=software:mbelib-neo 2.6.15 (GPL-2.0-or-later)"), "'%s'", d);
	g_find_calls = 0;
	T_EQ(vocoder_autoattach(v, "brandmeister", counting_find, dev, sizeof dev, 460800, 0, NULL), 1);
	T_EQ(g_find_calls, 0);
	T_CHECK(!vocoder_wants_hardware(v) && !vocoder_has_hardware(v));
	T_CHECK(vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_CHECK(vocoder_backend_ready(v, A2, "ysf", "Fusion"));
	T_CHECK(vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	T_EQ(t_log_count("RECEIVE-ONLY") + t_log_count("TRANSMIT-ONLY") + t_log_count("no usable"), 0);
	T_EQ(vocoder_selfcheck(&(vocoder_config_t){ .prefer = { VOC_SOFTWARE, VOC_NONE } }), 1);  /* no plugin named */
	{
		vocoder_config_t c;
		memset(&c, 0, sizeof c);
		c.prefer[0] = VOC_SOFTWARE;
		snprintf(c.plugin, sizeof c.plugin, "%s", plugin_path);
		T_EQ(vocoder_selfcheck(&c), 0);
	}
	vocoder_free(v);
}

/* ---- 3. the encoder --------------------------------------------------------- */

static void encoder(vocoder_codec_t c)
{
	char name[160];
	enum { F = 150 };
	static uint8_t a[F][9], b[F][9];
	snprintf(name, sizeof name, "%s encode: deterministic, every frame a code word, the pitch field names the pitch", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	static const double PER[] = { 80.0, 64.0, 50.0, 40.0, 32.0 };   /* 100 .. 250 Hz */
	uint64_t h = 1469598103934665603ull;
	for (size_t k = 0; k < sizeof PER / sizeof PER[0]; k++) {
		T_EQ(encode_tone(v, c, PER[k], F, a), 0);
		T_EQ(encode_tone(v, c, PER[k], F, b), 0);
		T_CHECK(!memcmp(a, b, sizeof a));                   /* same input, same bits */
		int invalid = 0, near = 0, voiced = 0;
		const double want = 8000.0 / PER[k];
		for (int i = 0; i < F; i++) {
			if (ambe_fec_errors((int)c, a[i]) != 0) invalid++;
			if (i < 10) continue;                           /* the encoder's look-ahead settles */
			double f0 = field_f0(c, a[i]);
			if (f0 > 0.0) voiced++;
			if (f0 > want * 0.88 && f0 < want * 1.12) near++;
		}
		T_EQ(invalid, 0);
		T_CHECK_MSG(near >= (F - 10) * 9 / 10, "%s %.0f Hz: pitch field right in %d of %d frames (%d voiced)",
			    cname(c), want, near, F - 10, voiced);
		h = fnv(h, &a[0][0], sizeof a);
	}
	/* silence in: valid frames out, and they decode quietly */
	{
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
		int16_t z[N] = { 0 }, out[N];
		uint8_t fr[9];
		int invalid = 0;
		double loud = 0.0;
		for (int i = 0; i < 50; i++) {
			if (vocoder_encode(s, z, fr, 9) != 9 || ambe_fec_errors((int)c, fr) != 0) invalid++;
			if (vocoder_decode(s, fr, 9, out) != N) invalid++;
			if (i >= 5 && rms(out, N) > loud) loud = rms(out, N);
			h = fnv(h, fr, 9);
		}
		T_EQ(invalid, 0);
		T_CHECK_MSG(loud < 100.0, "encoded silence plays at RMS %.1f", loud);
		vocoder_stream_close(s);
	}
	fprintf(stderr, "  %s encoder bitstream digest (5 tones x %d frames + 50 silence): %016llx\n",
		cname(c), F, (unsigned long long)h);
	/* The same digest on x86_64 and on aarch64 (see the handoff): what one
	 * build encodes, the other encodes bit for bit. */
	const char *want = getenv(c == A2 ? "T_NEO_DIGEST_AMBE2" : "T_NEO_DIGEST_DSTAR");
	if (want && want[0]) {
		char got[20];
		snprintf(got, sizeof got, "%016llx", (unsigned long long)h);
		T_CHECK_MSG(!strcmp(got, want), "digest %s, expected %s", got, want);
	}
	vocoder_free(v);
}

/* ---- 4. the decoder, on frames the library did not make --------------------- */

static void decoder(vocoder_codec_t c)
{
	char name[160];
	int wrong = 0, faint = 0, n = 0, drift = 0;
	double off = 0.0;
	snprintf(name, sizeof name, "%s decode: a voiced frame built from the bit allocation plays at the pitch it names", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	for (int b0 = 10; b0 <= 110; b0 += 5, n++) {
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
		int16_t buf[24 * N];
		uint8_t fr[9];
		double per;
		if (c == A2) { vocoder_kat_ambe2_voiced(b0, fr); per = 8000.0 / vocoder_kat_ambe2_f0(b0); }
		else         { vocoder_kat_dstar_voiced(b0, fr); per = vocoder_kat_dstar_period(b0); }
		T_EQ(ambe_fec_errors((int)c, fr), 0);
		for (int i = 0; i < 24; i++) vocoder_decode(s, fr, 9, buf + i * N);
		vocoder_stream_close(s);
		const int16_t *x = buf + 8 * N;
		if (rms(x, 16 * N) < 300.0) faint++;
		/* AMBE+2: the standard's pitch, to the sample. D-STAR: energy on
		 * the harmonics of a pitch whose period is within -6 %/+1 % of the
		 * nominal law — this decoder follows a pitch table said to be
		 * measured on a chip, about 3 % above the nominal law in frequency. */
		double q, at = per;
		if (c == A2) q = periodic(x, 16 * N, (int)lrint(per) - 1, (int)lrint(per) + 1);
		else         q = harmonic_share(x, 8 * N, per, 0.94, 1.01, &at);
		if (c == DS) { off += at / per - 1.0; if (at / per < 0.95 || at / per > 1.005) drift++; }
		if (q < 0.80) {
			fprintf(stderr, "  %s b0=%d: nominal period %.2f, best fit %.2f at period %.2f, RMS %.0f\n",
				cname(c), b0, per, q, at, rms(x, 16 * N));
			wrong++;
		}
	}
	T_EQ(faint, 0);
	T_CHECK_MSG(wrong == 0, "%d of %d pitch codes do not play at their pitch", wrong, n);
	if (c == DS) {
		fprintf(stderr, "  D-STAR decode: pitch period is %+.1f %% from the nominal law on average over %d codes\n",
			100.0 * off / n, n);
		T_EQ(drift, 0);
	}

	/* the frames that mean nothing-to-say are quiet */
	static const struct { vocoder_codec_t c; const uint8_t *fr; const char *what; } K[] = {
		{ A2, AMBE2_SILENCE, "AMBE+2 silence" }, { A2, AMBE2_NULL, "AMBE+2 erasure" },
		{ DS, AMBE_DSTAR_NULL, "D-STAR null" },  { DS, AMBE_DSTAR_SILENCE, "D-STAR silence" },
	};
	for (size_t k = 0; k < sizeof K / sizeof K[0]; k++) {
		if (K[k].c != c) continue;
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
		static int16_t buf[50 * N];
		int bad = 0;
		for (int i = 0; i < 50; i++)
			if (vocoder_decode(s, K[k].fr, 9, buf + i * N) != N) bad++;
		T_EQ(bad, 0);
		T_CHECK_MSG(rms(buf, 50 * N) < 150.0, "%s plays at RMS %.1f", K[k].what, rms(buf, 50 * N));
		vocoder_stream_close(s);
	}
	vocoder_free(v);
}

/* ---- 5. encode + decode ------------------------------------------------------ */

static void roundtrip(vocoder_codec_t c)
{
	char name[160];
	snprintf(name, sizeof name, "%s: a tone keeps its pitch through encode and decode", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	static const int PER[] = { 80, 64, 50, 40, 32 };
	for (size_t k = 0; k < sizeof PER / sizeof PER[0]; k++) {
		vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
		static int16_t out[60 * N];
		double t = 0.0;
		int bad = 0;
		for (int i = 0; i < 60; i++) {
			int16_t pcm[N];
			uint8_t fr[9];
			harmonic(pcm, N, PER[k], 5000.0, &t);
			if (vocoder_encode(s, pcm, fr, 9) != 9) bad++;
			if (vocoder_decode(s, fr, 9, out + i * N) != N) bad++;
		}
		vocoder_stream_close(s);
		T_EQ(bad, 0);
		const int16_t *x = out + 20 * N;
		/* D-STAR: this decoder's pitch table sits about 3 % above the
		 * nominal law the field is read with; allow the lag for it */
		int lo = PER[k] - 1 - (c == DS ? (PER[k] * 4 + 99) / 100 : 0), hi = PER[k] + 1;
		double q = periodic(x, 30 * N, lo, hi);
		T_CHECK_MSG(rms(x, 30 * N) > 500.0, "%s period %d: RMS %.0f", cname(c), PER[k], rms(x, 30 * N));
		T_CHECK_MSG(q > 0.75, "%s period %d: periodicity %.2f in [%d..%d]", cname(c), PER[k], q, lo, hi);
		if (PER[k] >= 50)        /* and not at a pitch a third of an octave away */
			T_CHECK(q > periodic(x, 30 * N, PER[k] * 3 / 4 - 1, PER[k] * 3 / 4 + 1));
	}
	vocoder_free(v);
}

/* ---- 6. any nine bytes -------------------------------------------------------- */

static void any_bytes(vocoder_codec_t c)
{
	char name[160];
	uint32_t st = 0xC0FFEEu;
	int bad = 0;
	snprintf(name, sizeof name, "%s: any nine bytes give 20 ms of audio back, and the stream recovers", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
	int16_t pcm[N];
	uint8_t fr[9];
	for (int i = 0; i < 20000; i++) {
		for (int k = 0; k < 9; k++) { st = st * 1664525u + 1013904223u; fr[k] = (uint8_t)(st >> 16); }
		if (vocoder_decode(s, fr, 9, pcm) != N) bad++;
	}
	uint8_t z[9] = { 0 }, o[9];
	memset(o, 0xFF, sizeof o);
	if (vocoder_decode(s, z, 9, pcm) != N) bad++;
	if (vocoder_decode(s, o, 9, pcm) != N) bad++;
	T_EQ(bad, 0);
	T_EQ(vocoder_route(v, c, DEC), VOC_SOFTWARE);           /* none of that counted as a fault */
	/* a frame with one wrong bit in the protected part plays like the clean one */
	uint8_t good[9], fix[9];
	static int16_t pa[16 * N], pb[16 * N];
	if (c == A2) vocoder_kat_ambe2_voiced(60, good); else vocoder_kat_dstar_voiced(60, good);
	memcpy(fix, good, 9);
	fix[0] ^= 0x80;
	T_EQ(ambe_fec_errors((int)c, fix), 1);
	vocoder_stream_t *s1 = vocoder_stream_open(v, c, "t"), *s2 = vocoder_stream_open(v, c, "t");
	for (int i = 0; i < 16; i++) {
		vocoder_decode(s1, good, 9, pa + i * N);
		vocoder_decode(s2, fix, 9, pb + i * N);
	}
	T_CHECK(rms(pa + 8 * N, 8 * N) > 300.0);
	T_CHECK(rms(pb + 8 * N, 8 * N) > 0.5 * rms(pa + 8 * N, 8 * N));
	vocoder_stream_close(s1);
	vocoder_stream_close(s2);
	vocoder_stream_close(s);
	vocoder_free(v);
}

/* ---- 7. streams and threads ---------------------------------------------------- */

/* One stream's whole life: encode a tone, decode what was encoded; digest of
 * every frame and every sample. */
static uint64_t life(vocoder_t *v, vocoder_codec_t c, double period, int frames, int *bad)
{
	vocoder_stream_t *s = vocoder_stream_open(v, c, "life");
	uint64_t h = 1469598103934665603ull;
	double t = 0.0;
	for (int i = 0; i < frames; i++) {
		int16_t pcm[N], out[N];
		uint8_t fr[9];
		harmonic(pcm, N, period, 5000.0, &t);
		if (vocoder_encode(s, pcm, fr, 9) != 9) { (*bad)++; continue; }
		if (vocoder_decode(s, fr, 9, out) != N) { (*bad)++; continue; }
		h = fnv(h, fr, 9);
		h = fnv(h, (const uint8_t *)out, sizeof out);
	}
	vocoder_stream_close(s);
	return h;
}

/* Decode `frames` damaged frames (random bytes: mostly beyond repair, so the
 * decoder repeats, mutes and fills with its comfort noise) on stream s;
 * digest of the audio. */
static uint64_t wreck(vocoder_stream_t *s, uint32_t seed, int frames, uint64_t h, int *bad)
{
	uint32_t st = seed;
	for (int i = 0; i < frames; i++) {
		int16_t out[N];
		uint8_t fr[9];
		for (int k = 0; k < 9; k++) { st = st * 1664525u + 1013904223u; fr[k] = (uint8_t)(st >> 16); }
		if (vocoder_decode(s, fr, 9, out) != N) { (*bad)++; continue; }
		h = fnv(h, (const uint8_t *)out, sizeof out);
	}
	return h;
}

/* The library keeps its mute/comfort-noise generator per thread, not per
 * stream; the adapter seeds it from the stream's own frame count. So what a
 * stream plays for damaged frames does not depend on its neighbours either. */
static void isolation_damaged(vocoder_codec_t c)
{
	char name[160];
	const uint64_t H0 = 1469598103934665603ull;
	int bad = 0;
	snprintf(name, sizeof name, "%s: what a stream plays for damaged frames does not depend on other streams of the thread", cname(c));
	T_CASE(name);
	vocoder_t *v = mk();
	vocoder_stream_t *a = vocoder_stream_open(v, c, "a");
	const uint64_t alone = wreck(a, 0xBADC0DEu, 300, H0, &bad);
	vocoder_stream_close(a);
	/* the same frames again, with two other streams (one of each codec) being
	 * fed other damage in between, on this thread */
	a = vocoder_stream_open(v, c, "a");
	vocoder_stream_t *b = vocoder_stream_open(v, A2, "b"), *d = vocoder_stream_open(v, DS, "d");
	uint64_t h = H0, other = H0;
	uint32_t st = 0xBADC0DEu;
	for (int i = 0; i < 300; i++) {
		int16_t out[N];
		uint8_t fr[9];
		other = wreck(b, 0x1000u + (uint32_t)i, 1 + i % 3, other, &bad);
		for (int k = 0; k < 9; k++) { st = st * 1664525u + 1013904223u; fr[k] = (uint8_t)(st >> 16); }
		if (vocoder_decode(a, fr, 9, out) != N) { bad++; continue; }
		h = fnv(h, (const uint8_t *)out, sizeof out);
		other = wreck(d, 0x2000u + (uint32_t)i, i % 2, other, &bad);
	}
	vocoder_stream_close(a);
	vocoder_stream_close(b);
	vocoder_stream_close(d);
	T_EQ(bad, 0);
	T_CHECK(h == alone);
	vocoder_free(v);
}

static void isolation(void)
{
	T_CASE("streams share no state: interleaved streams code what each codes alone");
	vocoder_t *v = mk();
	int bad = 0;
	const uint64_t ref_a = life(v, A2, 50.0, 80, &bad), ref_d = life(v, DS, 64.0, 80, &bad);
	T_EQ(bad, 0);
	T_CHECK(life(v, A2, 50.0, 80, &bad) == ref_a);          /* a fresh stream after others: the same */
	/* three streams advanced frame by frame in turn: BrandMeister and Fusion
	 * (both AMBE+2) and D-STAR, as on a node with all three modes on */
	vocoder_stream_t *s[3] = { vocoder_stream_open(v, A2, "bm"), vocoder_stream_open(v, A2, "ysf"),
				   vocoder_stream_open(v, DS, "dstar") };
	const double per[3] = { 50.0, 40.0, 64.0 };
	double t[3] = { 0.0, 0.0, 0.0 };
	uint64_t h[3] = { 1469598103934665603ull, 1469598103934665603ull, 1469598103934665603ull };
	for (int i = 0; i < 80; i++)
		for (int k = 0; k < 3; k++) {
			int16_t pcm[N], out[N];
			uint8_t fr[9];
			harmonic(pcm, N, per[k], 5000.0, &t[k]);
			if (vocoder_encode(s[k], pcm, fr, 9) != 9 || vocoder_decode(s[k], fr, 9, out) != N) { bad++; continue; }
			h[k] = fnv(h[k], fr, 9);
			h[k] = fnv(h[k], (const uint8_t *)out, sizeof out);
		}
	for (int k = 0; k < 3; k++) vocoder_stream_close(s[k]);
	T_EQ(bad, 0);
	T_CHECK(h[0] == ref_a);
	T_CHECK(h[1] == life(v, A2, 40.0, 80, &bad));
	T_CHECK(h[2] == ref_d);
	vocoder_free(v);
}

typedef struct { vocoder_t *v; vocoder_codec_t c; double period; uint64_t h; int bad; } job_t;

static void *job(void *arg)
{
	job_t *j = arg;
	for (int round = 0; round < 3; round++) {
		uint64_t h = life(j->v, j->c, j->period, 60, &j->bad);
		if (round == 0) j->h = h;
		else if (h != j->h) j->bad++;
	}
	return NULL;
}

static void threads(void)
{
	T_CASE("six threads encode and decode at once and get what one thread gets");
	vocoder_t *v = mk();
	pthread_t th[6];
	job_t jobs[6];
	uint64_t ref[6];
	int bad = 0;
	for (int i = 0; i < 6; i++) {
		jobs[i] = (job_t){ v, (vocoder_codec_t)(i % 2), 40.0 + 8.0 * i, 0, 0 };
		ref[i] = life(v, jobs[i].c, jobs[i].period, 60, &bad);
	}
	for (int i = 0; i < 6; i++) pthread_create(&th[i], NULL, job, &jobs[i]);
	for (int i = 0; i < 6; i++) {
		pthread_join(th[i], NULL);
		bad += jobs[i].bad;
		T_CHECK(jobs[i].h == ref[i]);
	}
	T_EQ(bad, 0);
	vocoder_free(v);
}

/* ---- 8. the network backends, with no stick anywhere ----------------------- */

/* Voice for the fake peers: frames built from the codec's bit allocation at
 * (about) that pitch — not made by the library under test. */
static void alloc_frame(int codec, int period, uint8_t frame[9])
{
	if (codec == C_A2) {
		int b0 = (int)lrint(45.368 * log2((double)period) - 195.626);
		vocoder_kat_ambe2_voiced(b0, frame);
	} else {
		int b0 = (int)lrint((log2((double)period) - 4.311767578125) / 2.1336e-2 - 0.5);
		vocoder_kat_dstar_voiced(b0, frame);
	}
}

static void rx_check(rig_t *r, const net_t *net, int period)
{
	int starts = 0, stops = 0;
	r->n_heard = 0;
	net->inject(r->peer, period, 60, rig_listen, r);        /* 1.2 s of voice */
	t_msleep(200);
	rig_listen(r);
	net->events(r->w, &starts, &stops);
	T_CHECK(starts >= 1);
	T_CHECK_MSG(r->n_heard >= 40 * 320, "%s heard only %d samples", net->name, r->n_heard);
	if (r->n_heard >= 40 * 320) {
		const int16_t *x = r->heard + 10 * 320;             /* 16 kHz on the radio side */
		int n = r->n_heard - 10 * 320;
		if (n > 16000) n = 16000;
		int lag = 2 * period;
		/* D-STAR: this decoder's pitch table, about 3 % above nominal */
		int lo = lag - 3 - (net->codec == C_DS ? lag * 4 / 100 : 0), hi = lag + 3;
		T_CHECK_MSG(rms(x, n) > 300.0, "%s RMS %.0f", net->name, rms(x, n));
		double q = periodic(x, n, lo, hi);
		T_CHECK_MSG(q > 0.6, "%s: not periodic at the sent pitch (%.2f in [%d..%d])", net->name, q, lo, hi);
		T_CHECK(q > periodic(x, n, lag * 3 / 4 - 3, lag * 3 / 4 + 3));
	}
	T_WAIT((net->events(r->w, &starts, &stops), stops >= 1), 3000);
	T_CHECK(stops >= 1);
}

static void tx_check(rig_t *r, const net_t *net)
{
	static uint8_t fr[1024][9];
	char msg[160];
	const seen_t before = peer_seen(r->peer);
	T_CHECK_MSG(rig_talk(r, 75, 1) >= 70, "%s: the backend did not take the audio", net->name);  /* 1.5 s, 200 Hz */
	net->tx_stop(r->w);
	T_WAIT(peer_seen(r->peer).term > before.term, 3000);
	t_msleep(200);
	const seen_t after = peer_seen(r->peer);
	int n = peer_frames(r->peer, fr, 1024);
	if (n > 1024) n = 1024;
	const int got = n - before.frames;
	T_CHECK_MSG(got >= 50, "%s: only %d voice frames reached the peer", net->name, got);
	T_EQ(after.undecodable - before.undecodable, 0);
	if (net->has_header) T_CHECK(after.hdr > before.hdr);
	T_CHECK(after.term > before.term);
	int invalid = 0, near = 0, counted = 0;
	for (int i = before.frames; i < n; i++) {
		if (ambe_fec_errors(net->codec, fr[i]) != 0) invalid++;
		if (i < before.frames + 12 || i >= n - 6) continue;  /* onset; padding of the last packet */
		double f0 = field_f0((vocoder_codec_t)net->codec, fr[i]);
		counted++;
		if (f0 > 176.0 && f0 < 224.0) near++;
	}
	T_EQ(invalid, 0);
	T_CHECK_MSG(counted > 0 && near >= counted * 8 / 10,
		    "%s: the pitch field says 200 Hz in %d of %d frames", net->name, near, counted);
	/* and what was sent plays, on a decoder instance of its own */
	if (got >= 50) {
		static int16_t out[1024 * N];
		vocoder_stream_t *s = vocoder_stream_open(g_gen, (vocoder_codec_t)net->codec, "peer");
		int bad = 0;
		for (int i = 0; i < got; i++)
			if (vocoder_decode(s, fr[before.frames + i], 9, out + i * N) != N) bad++;
		vocoder_stream_close(s);
		T_EQ(bad, 0);
		const int16_t *x = out + 15 * N;
		const int len = (got - 25) * N;
		T_CHECK_MSG(rms(x, len) > 300.0, "%s: sent audio decodes at RMS %.0f", net->name, rms(x, len));
		double q = periodic(x, len, 38, 41);
		T_CHECK_MSG(q > 0.6, "%s: sent audio is not periodic at 200 Hz (%.2f)", net->name, q);
	}
	snprintf(msg, sizeof msg, "%s: transmit audio refused", net->name);
	T_EQ(t_log_count(msg), 0);
}

static void network(const net_t *net)
{
	char name[200];
	rig_t r;
	snprintf(name, sizeof name, "%s with only this plugin, no stick: receive is played, transmit goes out as valid frames at the talked pitch", net->name);
	T_CASE(name);
	vocoder_t *v = mk();
	if (rig_up(&r, net, v) != 0) {
		T_CHECK_MSG(0, "%s did not connect to the fake peer", net->name);
		rig_down(&r);
		vocoder_free(v);
		return;
	}
	t_log_reset();
	rx_check(&r, net, 50);
	tx_check(&r, net);
	rx_check(&r, net, 64);                                  /* and receive again after transmitting */
	T_EQ(t_log_count("received audio dropped"), 0);
	T_CHECK(!vocoder_has_hardware(v));
	T_EQ(vocoder_route(v, (vocoder_codec_t)net->codec, DEC), VOC_SOFTWARE);   /* nothing failed over or gave up */
	T_EQ(vocoder_route(v, (vocoder_codec_t)net->codec, ENC), VOC_SOFTWARE);
	rig_down(&r);
	vocoder_free(v);
}

typedef struct { rig_t *r; const net_t *net; int period; } both_t;
static void *rx_thread(void *arg)
{
	both_t *b = arg;
	rx_check(b->r, b->net, b->period);
	return NULL;
}

static void all_at_once(void)
{
	static rig_t r[3];
	const net_t *nets[3] = { &NET_BM, &NET_YS, &NET_DS };
	const int period[3] = { 50, 40, 64 };
	T_CASE("all three modes on one node at once, one vocoder: each plays its own talker");
	vocoder_t *v = mk();
	int up = 0;
	for (int i = 0; i < 3; i++)
		if (rig_up(&r[i], nets[i], v) == 0) up++;
	T_EQ(up, 3);
	if (up == 3) {
		pthread_t th[3];
		both_t b[3];
		for (int i = 0; i < 3; i++) {
			b[i] = (both_t){ &r[i], nets[i], period[i] };
			pthread_create(&th[i], NULL, rx_thread, &b[i]);
		}
		for (int i = 0; i < 3; i++) pthread_join(th[i], NULL);
		for (int i = 0; i < 3; i++) tx_check(&r[i], nets[i]);
	}
	for (int i = 0; i < 3; i++) rig_down(&r[i]);
	T_CHECK(!vocoder_has_hardware(v));
	vocoder_free(v);
}

int main(void)
{
	plugin_path = getenv("T_MBENEO_PLUGIN");
	if (!plugin_path || !plugin_path[0]) {
		fprintf(stderr, "test_mbeneo: T_MBENEO_PLUGIN is not set (run it through the Makefile)\n");
		return 2;
	}
	netrig_init();
	loads();
	g_gen = mk();
	all_routes();
	for (int c = 0; c < 2; c++) {
		encoder((vocoder_codec_t)c);
		decoder((vocoder_codec_t)c);
		roundtrip((vocoder_codec_t)c);
		any_bytes((vocoder_codec_t)c);
	}
	isolation();
	isolation_damaged(A2);
	isolation_damaged(DS);
	threads();
	netrig_frame = alloc_frame;
	network(&NET_BM);
	network(&NET_YS);
	network(&NET_DS);
	all_at_once();
	vocoder_free(g_gen);
	return t_done("test_mbeneo (mbelib-neo: AMBE+2 and D-STAR, encode and decode, no stick)");
}
