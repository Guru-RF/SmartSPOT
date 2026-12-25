/* test_loud.c — what goes to the transmitter (audio.c, "One level for what the links give the transmitter"; txlevel.h):
 * every stream a link gives at one level ([tx] normalize, on by default), measured 100 ms before it is set; a ceiling for
 * everything that is transmitted ([tx] limit_db, off by default); and what it leaves alone. The production path from a
 * link's Opus frames through the engine and the audio thread to what the sound card gets for the transmitter (rig_dac),
 * for SvxLink, D-STAR and BrandMeister. Recorded speech (speech/), made-up noise and tones. D-STAR and BrandMeister come
 * from a vocoder at 8 kHz: their speech is narrowed to that band before it is coded. That it is TailChaser's, sample for
 * sample, is tx_parity.c's to show; this is what it does on the way.
 *
 * Most runs are made twice, with the stage switched off and on (radio_set_net_level()) as the over begins: the same frames
 * at the same moments. With it on, everything a link gives goes out 100 ms later (the look-ahead): keep() takes that off,
 * so that the two lie side by side sample for sample, and what the one has more than the other is the stage's gain. What
 * reaches the transmitter is measured; how loud a receiver makes it, and the deviation, are not.
 *
 * A talker ends an over, or a stream, the way people do: the last word fades out (ends()). The stage's measuring filter
 * goes on from one stream to the next (TailChaser's does: agc_begin_over() leaves hp_x and hp_y), so a stream cut off in
 * the middle of a word leaves a step that is measured in the next one's first 20 ms, and the next one begins at a gain
 * for that.
 *
 * The red run (make loud-red) is this program on the source from before the stage: there is nothing to switch there,
 * and both runs are what came in. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "radio.h"
#include "opus_codec.h"
#include "reflector.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define SEC     RATE
#define TARGET  (-20.0)         /* where speech is to come out (dBFS) ...                                    */
#define NEAR    2.0             /* ... give or take this, once it has settled ...                             */
#define NEAR1   5.0             /* ... and this in its first half second, and in any half second: it starts from its
                                 * own level, at the gain its first 20 ms call for, and comes down by 3 dB in 20 ms */
#define MOST    15.0            /* [tx] normalize_max_gain_db: turned up by this at the most                  */
#define BEND    22938           /* 0.70 of full scale: above it the wave is bent toward full scale, never over it */
#define LOOK    (5 * PERIOD)    /* the look-ahead: with the stage on, what a link gives goes out this much later */
#define FIRST   (SEC / 2)       /* the first half second of an over                                           */
#define SVX     0               /* the links of rig_all_links */
#define BM      1
#define DSTAR   3
#define DELAY   5               /* periods: output_delay_ms = 100, behind the stage */

static const char *const CLIP[] = {
	"cmu_us_slt_arctic_a0002.wav", "cmu_us_clb_arctic_a0003.wav",
	"cmu_us_bdl_arctic_a0005.wav", "cmu_us_rms_arctic_a0009.wav",
};

static rig_t R;
static int16_t buf[SEC * 30], buf2[SEC * 30];
static int16_t dac[SEC * 40];                    /* what the transmitter got in this run */
static int     n_dac;
static int16_t res[2][SEC * 40];                 /* ... with the stage off [0] and on [1] */
static int     n_res[2];
static bool    looking;                          /* the stage was on as the overs of this run began */
static opus_chan_t *enc[6];                      /* a coder for each link, as each backend has its own */
static void  (*each)(void);                      /* somebody who looks after every period */

/* What the engine says when a backend says a new stream begins (engine.h). Declared here as well, and weak: on a tree
 * from before it the test builds and its checks fail. */
void engine_on_net_stream(engine_t *e, int link);
#pragma weak engine_on_net_stream

#ifdef T_NO_LOUD
static void level(bool on) { (void)on; }         /* nothing to switch on the old source */
static void level_reset(void) {}
#else
static void level(bool on) { radio_set_net_level(R.mgr, 0, on); }
static void level_reset(void) { radio_net_level_reset(R.mgr, 0); }
#endif

/* ---- the rig ---- */
#define AS_IT_STARTS 2                           /* nobody switches anything */
static void up(const char *conf, int on)         /* the stage off (0), on (1), or AS_IT_STARTS */
{
	rig_audio_conf = conf;
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	rig_all_links = true;
	rig_start(&R, NULL, NULL);
	if (on != AS_IT_STARTS) level(on);
	looking = on != 0;
#ifdef T_NO_LOUD
	looking = false;
#endif
	rig_idle(&R, 400);
	rig_clear();
	n_dac = 0;
	for (int k = 0; k < 6; k++) {
		if (enc[k]) opus_chan_free(enc[k]);
		enc[k] = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	}
}
/* What the transmitter got, without the look-ahead's 100 ms when the stage was on: in step with a run without it. */
static void keep(int k)
{
	int skip = looking && n_dac > LOOK ? LOOK : 0;
	memcpy(res[k], dac + skip, (size_t)(n_dac - skip) * sizeof *dac);
	memset(res[k] + n_dac - skip, 0, (size_t)skip * sizeof *dac);
	n_res[k] = n_dac;
	rig_stop(&R);
}

/* One period: 20 ms of a talker on `link` (NULL: nobody), and what the transmitter got of it. */
static void period(int link, const int16_t *p)
{
	if (p) {
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(enc[link], p, PERIOD, pkt, sizeof pkt);
		if (len > 0) engine_on_net_audio(R.eng, pkt, len, link);
	}
	rig_period(&R, NULL);
	if (n_dac + PERIOD <= (int)(sizeof dac / sizeof dac[0])) n_dac += rig_dac(&R, dac + n_dac, PERIOD);
	if (each) each();
}
static void say(int link, const int16_t *p, int n) { for (int i = 0; i + PERIOD <= n; i += PERIOD) period(link, p + i); }
static void hush(int ms) { for (int t = 0; t < ms; t += 20) period(SVX, NULL); }

/* ---- signals and measures ---- */
/* How loud a talker is: the blocks of 20 ms that are within 18 dB of the loudest one (as test_norm.c). */
static double talk_db(const int16_t *p, int n)
{
	double top = -200, sum = 0;
	int k = 0;
	for (int i = 0; i + PERIOD <= n; i += PERIOD) top = fmax(top, sig_rms_db(p + i, PERIOD));
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		double d = sig_rms_db(p + i, PERIOD);
		if (d > top - 18) { sum += pow(10, d / 10); k++; }
	}
	return k ? 10 * log10(sum / k) : -200;
}
static void louder(int16_t *p, int n, double db)         /* ... with the converter's end at full scale */
{
	double g = pow(10, db / 20);
	for (int i = 0; i < n; i++) p[i] = (int16_t)lrint(fmax(-32768, fmin(32767, p[i] * g)));
}
/* The 8 kHz of a vocoder: nothing above 3.6 kHz. */
static void narrow(int16_t *p, int n)
{
	enum { TAPS = 63 };
	double h[TAPS], sum = 0, fc = 3600.0 / RATE;
	for (int k = 0; k < TAPS; k++) {
		double m = k - (TAPS - 1) / 2.0;
		h[k] = (m == 0 ? 2 * fc : sin(2 * M_PI * fc * m) / (M_PI * m)) * (0.54 - 0.46 * cos(2 * M_PI * k / (TAPS - 1)));
		sum += h[k];
	}
	double *x = malloc((size_t)n * sizeof *x);
	for (int i = 0; i < n; i++) x[i] = p[i];
	for (int i = 0; i < n; i++) {
		double y = 0;
		for (int k = 0; k < TAPS; k++) {
			int j = i + k - (TAPS - 1) / 2;
			if (j >= 0 && j < n) y += h[k] / sum * x[j];
		}
		p[i] = (int16_t)lrint(fmax(-32768, fmin(32767, y)));
	}
	free(x);
}
/* A talker at `db`, n samples: the sentence over and over, from its first sound on (the first syllable comes with
 * the first frame of the over); `vocoder`: in the band of D-STAR and BrandMeister. */
static void talker(int16_t *to, int which, int n, double db, bool vocoder)
{
	int16_t *w;
	int len = sig_wav(CLIP[which], &w), s = 0;
	while (s < len && abs(w[s]) < 1000) s++;
	s = s > 160 ? s - 160 : 0;
	len -= s;
	memmove(w, w + s, (size_t)len * sizeof *w);
	if (vocoder) narrow(w, len);
	louder(w, len, db - talk_db(w, len));
	for (int i = 0; i < n; i++) to[i] = w[i % len];
	free(w);
}
/* The talker stops: the last `len` samples of p[0..n) fade out to nothing. */
static void ends(int16_t *p, int n, int len)
{
	for (int i = 0; i < len; i++) p[n - len + i] = (int16_t)lrint(p[n - len + i] * (double)(len - 1 - i) / len);
}
/* How much louder `on` is than `off` (dB). */
static double gain_db(const int16_t *on, const int16_t *off, int n)
{
	double a = 1e-9, b = 1e-9;
	for (int i = 0; i < n; i++) { a += (double)on[i] * on[i]; b += (double)off[i] * off[i]; }
	return 10 * log10(a / b);
}
static int top_of(const int16_t *p, int n) { int t = 0; for (int i = 0; i < n; i++) if (abs(p[i]) > t) t = abs(p[i]); return t; }
static int onset(const int16_t *p, int from, int n) { for (int i = from; i < n; i++) if (abs(p[i]) > 330) return i; return n; }
static bool same(const int16_t *a, const int16_t *b, int n) { return n > 0 && !memcmp(a, b, (size_t)n * sizeof *a); }
static int at_full_scale(const int16_t *p, int n) { int k = 0; for (int i = 0; i < n; i++) if (p[i] >= 32767 || p[i] <= -32767) k++; return k; }
/* The first half second from where the over (or the stream) begins: as loud as it is to be, give or take NEAR1. */
static double first_db(const int16_t *p, int from, int n) { return from + FIRST <= n ? talk_db(p + from, FIRST) : -200; }

/* What every pair of runs is to show besides its own point: the same length, nothing at full scale that was not, and
 * the first half second of the over already near the level: it starts from its own. */
static void as_it_should(const char *what, int from)
{
	int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = onset(res[0], from, n);
	T_CHECK_MSG(n_res[0] == n_res[1], "%s: %d and %d samples", what, n_res[0], n_res[1]);
	T_CHECK_MSG(at_full_scale(res[1], n) <= at_full_scale(res[0], n), "%s: %d samples at full scale, %d without", what,
	            at_full_scale(res[1], n), at_full_scale(res[0], n));
	T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "%s: the first half second at %.1f dBFS (%.1f as it came)", what,
	            first_db(res[1], o, n), first_db(res[0], o, n));
}

/* Half second by half second, from the over's first sound to `to`: how far from -20 dBFS it came out at the worst (dB).
 * The gain follows the speech from syllable to syllable: it is not one number for the over. */
static double worst_half(int to)
{
	int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], w = SEC / 2, o = onset(res[0], 0, n);
	double worst = 0;
	for (int i = o; i + w <= to && i + w <= n; i += w) {
		if (sig_rms_db(res[0] + i, w) < -50) continue;
		double d = talk_db(res[1] + i, w) - TARGET;
		if (fabs(d) > fabs(worst)) worst = d;
	}
	return worst;
}

/* ---- what it is for ---- */
static const int         KIND[3] = { SVX, DSTAR, BM };
static const char *const KIND_NAME[3] = { "SvxLink", "D-STAR", "BrandMeister" };

static void equally_loud(void)
{
	static const double in[] = { -32, -26, -20, -14, -8 };
	printf("\n  The same speech (%s) at five levels, as it reached the transmitter 5 to 12 s into the over:\n", CLIP[0]);
	printf("  %-13s %8s %8s %8s %8s %8s %6s %8s\n", "link", "in", "off", "on", "gain", "first", "peak", "worst");
	for (int k = 0; k < 3; k++) {
		double lo[2] = { 99, 99 }, hi[2] = { -199, -199 };
		for (int i = 0; i < 5; i++) {
			char what[80];
			snprintf(what, sizeof what, "%s at %.0f dBFS", KIND_NAME[k], in[i]);
			T_CASE("one level for every link: within 2 dB of -20 dBFS once settled");
			talker(buf, 0, 12 * SEC, in[i], KIND[k] != SVX);
			for (int on = 0; on < 2; on++) { up("", on); say(KIND[k], buf, 12 * SEC); hush(1500); keep(on); }
			double d[2];
			for (int on = 0; on < 2; on++) {
				d[on] = talk_db(res[on] + 5 * SEC, 7 * SEC);
				lo[on] = fmin(lo[on], d[on]);
				hi[on] = fmax(hi[on], d[on]);
			}
			T_CHECK_MSG(fabs(d[1] - TARGET) <= NEAR, "%s came out at %.1f (%.1f without the stage)", what, d[1], d[0]);
			T_CASE("... from its first half second on, nothing at full scale that was not");
			as_it_should(what, 0);
			T_CASE("... and so it is half second by half second, from the first one on");
			double w = worst_half(12 * SEC);
			T_CHECK_MSG(fabs(w) <= NEAR1, "%s: %+.1f dB off in one half second", what, w);
			printf("  %-13s %8.1f %8.1f %8.1f %+8.1f %8.1f %6.2f %+8.1f\n", KIND_NAME[k], in[i], d[0], d[1], d[1] - d[0],
			       first_db(res[1], onset(res[0], 0, n_res[0]), n_res[1]), top_of(res[1] + SEC, n_res[1] - SEC) / 32768.0, w);
		}
		T_CASE("... the levels lie much closer together than without it");
		T_CHECK_MSG(hi[1] - lo[1] <= 3 && hi[1] - lo[1] <= (hi[0] - lo[0]) / 4, "%s: %.1f dB apart, %.1f without the stage",
		            KIND_NAME[k], hi[1] - lo[1], hi[0] - lo[0]);
		printf("  %-13s spread %.1f dB without the stage, %.1f with it\n", KIND_NAME[k], hi[0] - lo[0], hi[1] - lo[1]);
	}
}

/* Four voices: what one does well the others do too. */
static void voices(void)
{
	static const double in[] = { -32, -20, -8 };
	printf("\n  Four voices on SvxLink (in -> on, dBFS):\n");
	for (int c = 0; c < 4; c++) {
		double lo = 99, hi = -199;
		printf("  %-28s", CLIP[c]);
		for (int i = 0; i < 3; i++) {
			char what[80];
			snprintf(what, sizeof what, "%s at %.0f dBFS", CLIP[c], in[i]);
			T_CASE("every voice comes out at -20 dBFS");
			talker(buf, c, 10 * SEC, in[i], false);
			for (int on = 0; on < 2; on++) { up("", on); say(SVX, buf, 10 * SEC); hush(1500); keep(on); }
			double d = talk_db(res[1] + 5 * SEC, 5 * SEC);
			lo = fmin(lo, d); hi = fmax(hi, d);
			T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%s came out at %.1f", what, d);
			as_it_should(what, 0);
			printf(" %6.1f -> %6.1f", in[i], d);
		}
		printf("\n");
		T_CHECK_MSG(hi - lo <= 3, "%s: %.1f dB apart", CLIP[c], hi - lo);
	}
}

/* Nobody talks: noise, a tone, a hiss that comes and goes. The stage does not know speech from anything else that is
 * louder than -65 dBFS where it is measured, above some 200 Hz (TailChaser's does not): it is turned up as speech would
 * be, by 15 dB at the most. Softer than that it is nobody, and nothing is turned up: a hum of 50 Hz is measured some
 * 12 dB softer than it is. */
static void sweep(int16_t *p, int n) { for (int i = 0; i < n; i++) p[i] = (int16_t)lrint(p[i] * pow(10, (-10 + 10 * sin(2 * M_PI * 3 * i / RATE)) / 20)); }
static void noise_only(void)
{
	static const struct { const char *what; int kind; double db; bool nobody; } N[] = {
		{ "white noise", 0, -50, false }, { "white noise", 0, -35, false }, { "receiver noise", 1, -30, false },
		{ "a tone of 1 kHz", 2, -30, false }, { "DTMF 5", 3, -20, false }, { "noise coming and going three times a second", 4, -30, false },
		{ "nothing at all", 5, 0, true }, { "a tone of 1 kHz that begins after 1.5 s of nothing", 6, -30, false },
		{ "a hum of 150 Hz that wavers by 6 dB", 7, -30, false }, { "white noise", 0, -75, true },
		{ "a hum of 50 Hz", 9, -40, false }, { "a hum of 50 Hz", 9, -56, true },
	};
	printf("\n  Nobody talks (auto_duck off): what the stage did to it\n");
	for (int k = 0; k < (int)(sizeof N / sizeof N[0]); k++) {
		T_CASE(N[k].nobody ? "nobody talks, softer than -65 dBFS where it is measured: nothing is turned up"
		                   : "nobody talks, but something sounds: turned up by 15 dB at the most");
		memset(buf, 0, sizeof buf);
		switch (N[k].kind) {
		case 0: sig_noise(buf, 8 * SEC, N[k].db); break;
		case 1: sig_fm_noise(buf, 8 * SEC, N[k].db); break;
		case 2: sig_tone(buf, 8 * SEC, 1000, N[k].db); break;
		case 3: sig_dtmf(buf, 8 * SEC, '5', N[k].db); break;
		case 4: sig_noise(buf, 8 * SEC, N[k].db); sweep(buf, 8 * SEC); break;
		case 6: sig_tone(buf + SEC * 3 / 2, 8 * SEC - SEC * 3 / 2, 1000, N[k].db); break;
		case 7: for (int i = 0; i < 8 * SEC; i++)
				buf[i] = (int16_t)lrint(32768 * pow(10, (N[k].db + 3 + 3 * sin(2 * M_PI * 4 * i / RATE)) / 20) * sin(2 * M_PI * 150 * i / RATE));
			break;
		case 9: sig_tone(buf, 8 * SEC, 50, N[k].db); break;
		default: break;
		}
		for (int on = 0; on < 2; on++) { up("auto_duck = off\n", on); say(SVX, buf, 8 * SEC); hush(1500); keep(on); }
		int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1];
		double g = top_of(res[0] + SEC, 6 * SEC) ? gain_db(res[1] + SEC, res[0] + SEC, 6 * SEC) : 0.0;   /* while it sounds */
		if (N[k].nobody)
			T_CHECK_MSG(same(res[1] + SEC, res[0] + SEC, 6 * SEC) && at_full_scale(res[1], n) == 0, "%s at %.0f dBFS: %+.2f dB",
			            N[k].what, N[k].db, g);
		else T_CHECK_MSG(g <= MOST + 0.2, "%s at %.0f dBFS was turned up by %.1f dB", N[k].what, N[k].db, g);
		T_CHECK_MSG(at_full_scale(res[1], n) <= at_full_scale(res[0], n), "%s: at full scale", N[k].what);
		printf("  %-50s %6.0f dBFS: %+5.1f dB\n", N[k].what, N[k].db, g);
	}
}

/* ---- its limits ---- */
/* Period by period (the stage's own blocks): how much louder with it than without; one in which next to nothing sounds,
 * or the wave was bent, says nothing of it. */
static bool sounds(const int16_t *off, int i) { return sig_rms_db(off + i, PERIOD) > -55; }
static double gain_at(int i) { return gain_db(res[1] + i, res[0] + i, PERIOD); }

/* As the program starts it is on: nobody has to switch it. */
static void as_it_starts(void)
{
	T_CASE("as the program starts, without anybody switching it: it is on");
	talker(buf, 0, 8 * SEC, -32, false);
	for (int k = 0; k < 2; k++) { up("", k ? AS_IT_STARTS : 1); say(SVX, buf, 8 * SEC); hush(1000); keep(k); }
	double d = talk_db(res[1] + 5 * SEC, 3 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%.1f dBFS", d);
	T_CHECK_MSG(n_res[0] == n_res[1] && same(res[0], res[1], n_res[0]), "not as when it is switched on");
}

/* Far too soft and far too loud: by 15 dB up and no more, down as far as it must, and never in a jump: up by 0.25 dB and
 * down by 3 dB in 20 ms at the most. Between the middles of two blocks of 20 ms the gain goes on for 20 ms, and for 40 at
 * the most when the one is loud at its begin and the other at its end. */
static void how_far(void)
{
	static const struct { const char *what; double db, most; } L[] = {
		{ "a talker far too soft is turned up by 15 dB and no more", -44, MOST },
		{ "a talker far too loud is turned down as far as it must", -4, TARGET + 4 },
	};
	printf("\n  How far, and how fast:\n");
	for (int k = 0; k < 2; k++) {
		talker(buf, 0, 12 * SEC, L[k].db, false);
		for (int on = 0; on < 2; on++) { up("auto_duck = off\n", on); say(SVX, buf, 12 * SEC); hush(1500); keep(on); }
		int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = onset(res[0], 0, n);
		double far = 0, up_ = 0, down = 0, was = 99;
		for (int i = o / PERIOD * PERIOD + PERIOD; i + PERIOD <= n && i + PERIOD <= 12 * SEC; i += PERIOD) {   /* from the over's second block on */
			if (!sounds(res[0], i) || top_of(res[1] + i, PERIOD) > BEND) { was = 99; continue; }
			double g = gain_at(i);
			if (fabs(g) > fabs(far)) far = g;
			if (was < 99) { up_ = fmax(up_, g - was); down = fmax(down, was - g); }
			was = g;
		}
		T_CASE(L[k].what);
		T_CHECK_MSG(fabs(far - L[k].most) <= (k ? NEAR : 0.2), "at %.0f dBFS: %+.2f dB", L[k].db, far);
		T_CHECK(at_full_scale(res[1], n) <= at_full_scale(res[0], n));
		T_CASE("... at its own pace, never in a jump");
		T_CHECK_MSG(up_ <= 2 * 0.25 + 0.05 && down <= 2 * 3.0 + 0.05, "up by %.2f dB, down by %.2f dB from one 20 ms to the next", up_, down);
		printf("  at %4.0f dBFS: %+.1f dB at the most; from one 20 ms to the next up by %.2f dB, down by %.2f dB at the most\n",
		       L[k].db, far, up_, down);
	}
}

/* A loud word after a quiet passage: the gain is down before the word goes out, not a moment after it. Measured 100 ms
 * before it is set: by the time its first 20 ms go out, six blocks of it have been measured, and the gain has come down by
 * up to 3 dB for each. Without the look-ahead those 20 ms would go out at the quiet passage's gain, less 3 dB at the most:
 * some 25 dB too loud, and bent. */
static void loud_word(void)
{
	T_CASE("a loud word after a quiet passage: the gain is down before it goes out, no spike");
	talker(buf, 1, 4 * SEC, -40, false);
	talker(buf + 4 * SEC, 2, 2 * SEC, -8, false);
	for (int on = 0; on < 2; on++) { up("auto_duck = off\n", on); say(SVX, buf, 6 * SEC); hush(1500); keep(on); }
	int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], at = 0;
	for (int i = 3 * SEC + SEC / 2; i + PERIOD <= n && !at; i += PERIOD)     /* the first block of the loud word */
		if (sig_rms_db(res[0] + i, PERIOD) > -30) at = i;
	double before = gain_db(res[1] + at - SEC, res[0] + at - SEC, SEC * 9 / 10), first = gain_db(res[1] + at, res[0] + at, PERIOD);
	int top = top_of(res[1] + at, SEC / 10);
	T_CHECK_MSG(at > 0 && before >= MOST - 1, "the quiet passage was turned up by %+.1f dB only", before);
	T_CHECK_MSG(at > 0 && first <= before - 12, "its first 20 ms: %+.1f dB, the quiet passage %+.1f dB", first, before);
	T_CHECK_MSG(at > 0 && top <= BEND, "its first 100 ms peak at %.2f of full scale", top / 32768.0);
	printf("\n  A word at -8 dBFS after 4 s at -40: %+.1f dB before it, %+.1f dB on its first 20 ms, peak %.2f in its first 100 ms\n",
	       before, first, top / 32768.0);
}

/* A pause with noise in it, 18 dB and more below the talker: it does not move the level, and it is not turned up more
 * than the talker was. After it the talker goes on at -20 dBFS. */
static void pauses(void)
{
	T_CASE("a pause: the noise in it is not turned up more than the talker was");
	talker(buf, 1, 5 * SEC, -32, false);
	memset(buf + 5 * SEC, 0, 3 * SEC * sizeof *buf);
	sig_noise(buf + 5 * SEC, 3 * SEC, -56);
	talker(buf + 8 * SEC, 1, 3 * SEC, -32, false);
	for (int on = 0; on < 2; on++) { up("auto_duck = off\n", on); say(SVX, buf, 11 * SEC); hush(1500); keep(on); }
	/* in the DAC everything is some 0.1 s late: the talker until 5.1 s, the pause until 8.1 s */
	double before = -99, most = -99;
	for (int i = 3 * SEC; i + SEC / 10 <= 5 * SEC + SEC / 10; i += SEC / 10)
		if (sig_rms_db(res[0] + i, SEC / 10) > -50) before = fmax(before, gain_db(res[1] + i, res[0] + i, SEC / 10));
	for (int i = 5 * SEC + SEC / 2; i + SEC / 10 <= 8 * SEC; i += SEC / 10) most = fmax(most, gain_db(res[1] + i, res[0] + i, SEC / 10));
	double after = talk_db(res[1] + 8 * SEC + SEC / 5, 2 * SEC);
	T_CHECK_MSG(before >= 6, "the quiet talker was turned up by %.1f dB only", before);
	T_CHECK_MSG(most <= before + 0.5, "in the pause: up to %+.1f dB, the talker before it up to %+.1f dB", most, before);
	T_CASE("... and after it the talker goes on at -20 dBFS");
	T_CHECK_MSG(fabs(after - TARGET) <= NEAR, "%.1f dBFS", after);
	as_it_should("a pause", 0);
	printf("\n  A pause of 3 s with noise at -56 dBFS: the talker before it up to %+.1f dB, the pause up to %+.1f dB; after it %.1f dBFS\n",
	       before, most, after);
}

/* It measures what came from the decoder: auto_duck, which takes the noise between the words down and opens a little late,
 * changes nothing of the gain. Sample by sample: what the stage made of a sample, over what it was given. */
static void before_the_duck(void)
{
	static int16_t on[2][SEC * 14], off[2][SEC * 14];
	T_CASE("auto_duck changes nothing of the gain: it is measured before it");
	talker(buf, 0, 12 * SEC, -30, false);
	for (int i = 0; i < 12 * SEC; i++) if (i % SEC >= SEC * 3 / 5) buf[i] = 0;       /* with gaps, in which the duck closes */
	for (int duck = 0; duck < 2; duck++) {
		for (int o = 0; o < 2; o++) { up(duck ? "auto_duck = on\n" : "auto_duck = off\n", o); say(SVX, buf, 12 * SEC); hush(1000); keep(o); }
		memcpy(off[duck], res[0], 13 * SEC * sizeof *dac);
		memcpy(on[duck], res[1], 13 * SEC * sizeof *dac);
	}
	double taken = 0, worst = 0;
	int seen = 0;
	for (int i = 0; i + PERIOD <= 12 * SEC; i += PERIOD) {
		double a = sig_rms_db(off[0] + i, PERIOD), b = sig_rms_db(off[1] + i, PERIOD);
		if (a > -55 && b > -55) taken = fmax(taken, a - b);
	}
	for (int i = 0; i < 12 * SEC; i++) {
		if (abs(off[0][i]) < 1000 || abs(off[1][i]) < 1000 || abs(on[0][i]) > BEND || abs(on[1][i]) > BEND) continue;
		double g0 = (double)on[0][i] / off[0][i], g1 = (double)on[1][i] / off[1][i];
		worst = fmax(worst, fabs(20 * log10(g1 / g0)));
		seen++;
	}
	T_CHECK_MSG(taken >= 3, "the duck took away %.1f dB at the most: nothing to see", taken);
	T_CHECK_MSG(seen > SEC && worst <= 0.02, "up to %.3f dB, %d samples", worst, seen);
}

/* Frames that never reach the transmitter: dropped on their way (somebody keys the receiver), or more at once than there
 * is room for. The next stream starts from its own level all the same. */
static void lost_frames(void)
{
	static const char *const HOW[2] = { "frames were dropped on their way: the next stream starts from its own level",
	                                    "more frames came at once than there is room for: the same" };
	talker(buf, 0, 6 * SEC, -8, true);
	ends(buf, 5 * SEC + SEC / 2, SEC / 5);
	talker(buf2, 3, 4 * SEC, -32, true);
	for (int how = 0; how < 2; how++) {
		int q = 0, at = 0, most = 0;
		for (int on = 0; on < 2; on++) {
			up("", on);
			say(BM, buf, 4 * SEC);
			for (int i = 0; i < (how ? 24 : 6); i++) {       /* at once */
				uint8_t pkt[AH_MAX_OPUS];
				int len = opus_chan_encode(enc[BM], buf + 4 * SEC + i * PERIOD, PERIOD, pkt, sizeof pkt);
				if (len > 0) engine_on_net_audio(R.eng, pkt, len, BM);
			}
			most = audio_tx_pending(R.audio, 0);
			if (!how) audio_tx_discard(R.audio, 0);
			say(BM, buf + 5 * SEC, SEC / 2);
			level_reset();
			q = audio_tx_pending(R.audio, 0);
			at = n_dac;
			say(BM, buf2, 4 * SEC); hush(1000);
			T_CHECK_MSG(out.keyings == 1, "keyed %d times", out.keyings);
			keep(on);
		}
		int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = at + (q + DELAY) * PERIOD;
		T_CASE(HOW[how]);
		T_CHECK_MSG(how ? most >= 16 : most >= 6 && q < most, "%d frames were on their way, %d at the new stream", most, q);
		T_CHECK_MSG(gain_db(res[1] + o - SEC / 2, res[0] + o - SEC / 2, SEC * 3 / 10) <= -6, "the one before: %+.1f dB",
		            gain_db(res[1] + o - SEC / 2, res[0] + o - SEC / 2, SEC * 3 / 10));
		T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "the new one's first half second: %.1f dBFS (%.1f as it came)",
		            first_db(res[1], o, n), first_db(res[0], o, n));
	}
}

/* A link with priority (the '+' in [slots]) cuts in on another one, the transmitter stays on: it starts from its own level. */
static void cuts_in(void)
{
	int q = 0, at = 0;
	T_CASE("a link with priority cuts in, the transmitter stays on: it starts from its own level");
	talker(buf, 0, 5 * SEC, -8, false);
	talker(buf2, 3, 5 * SEC, -32, true);
	rig_prio[1] = 1;
	for (int on = 0; on < 2; on++) {
		up("", on);
		say(SVX, buf, 5 * SEC);
		q = audio_tx_pending(R.audio, 0);
		at = n_dac;
		say(BM, buf2, 5 * SEC); hush(1000);
		T_CHECK_MSG(out.keyings == 1, "keyed %d times", out.keyings);
		keep(on);
	}
	rig_prio[1] = 0;
	int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = at + (q + DELAY) * PERIOD;
	T_CHECK_MSG(gain_db(res[1] + o - SEC / 10, res[0] + o - SEC / 10, SEC / 10) <= -6, "the one before: %+.1f dB",
	            gain_db(res[1] + o - SEC / 10, res[0] + o - SEC / 10, SEC / 10));
	T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "its first half second: %.1f dBFS", first_db(res[1], o, n));
}

/* Overs of a second: each starts from its own level, whatever the one before was turned to. */
static void short_overs(void)
{
	T_CASE("short overs, one after the other: each starts from its own level");
	talker(buf, 2, 2 * SEC, -8, false);
	int at[5];
	for (int on = 0; on < 2; on++) {
		up("", on);
		for (int k = 0; k < 5; k++) { at[k] = n_dac; say(SVX, buf, SEC + SEC / 5); hush(2000); }
		T_CHECK_MSG(out.keyings == 5, "keyed %d times", out.keyings);
		keep(on);
	}
	int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1];
	for (int k = 0; k < 5; k++) {
		int o = onset(res[0], at[k], n);
		T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "over %d: the first half second at %.1f dBFS (%.1f as it came)", k + 1,
		            first_db(res[1], o, n), first_db(res[0], o, n));
	}
	T_CHECK(at_full_scale(res[1], n) <= at_full_scale(res[0], n));
}

/* A loud over on one link and a quiet one on another: the second goes as it would on a fresh start, but for its first
 * 20 ms, in which the gain goes from where the last over left it to where this one begins. */
static void another_link(void)
{
	static int16_t alone[2][SEC * 12];
	T_CASE("a loud over on SvxLink, a quiet one on BrandMeister: the second as on a fresh start");
	talker(buf, 0, 6 * SEC, -8, false);
	ends(buf, 6 * SEC, SEC / 5);
	talker(buf2, 3, 8 * SEC, -32, true);
	int at = 0;
	for (int on = 0; on < 2; on++) {
		up("", on);
		say(SVX, buf, 6 * SEC); hush(2000);
		at = n_dac;
		say(BM, buf2, 8 * SEC); hush(1000);
		T_CHECK_MSG(out.keyings == 2, "keyed %d times", out.keyings);
		keep(on);
	}
	as_it_should("after the loud over", at);
	static int16_t both[2][SEC * 40];
	memcpy(both, res, sizeof both);
	for (int on = 0; on < 2; on++) {
		up("", on);
		say(BM, buf2, 8 * SEC); hush(1000);
		keep(on);
		memcpy(alone[on], res[on], (size_t)(n_res[on] < SEC * 12 ? n_res[on] : SEC * 12) * sizeof *dac);
	}
	double worst = 0;
	for (int i = SEC / 5; i + SEC / 5 <= 8 * SEC; i += SEC / 5) {
		if (sig_rms_db(alone[0] + i, SEC / 5) < -50) continue;
		double a = gain_db(alone[1] + i, alone[0] + i, SEC / 5), b = gain_db(both[1] + at + i, both[0] + at + i, SEC / 5);
		if (fabs(a - b) > fabs(worst)) worst = b - a;
	}
	T_CHECK_MSG(fabs(worst) <= 0.5, "its gain was up to %+.1f dB off what it is on a fresh start", worst);
	double d = talk_db(both[1] + at + 5 * SEC, 3 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "the quiet one came out at %.1f", d);
}

/* A new talker on the same link while the transmitter stays on: from that one's first frame on its own level, and the
 * frames of the one before that were still on their way keep their gain. Without the word that a new one begins, the
 * stage takes much of a quiet talker after a loud one for pauses of that one (18 dB and more below its level): it starts
 * at the loud one's gain, and comes up only as fast as the level lets go of the loud one. */
static void new_talker(void)
{
	int q = 0, at = 0;
	double first[2] = { 0, 0 }, late[2] = { 0, 0 };
	talker(buf, 0, 6 * SEC, -8, true);
	ends(buf, 6 * SEC, SEC / 5);
	talker(buf2, 3, 12 * SEC, -32, true);
	for (int ask = 1; ask >= 0; ask--) {
		for (int on = 0; on < 2; on++) {
			up("", on);
			say(BM, buf, 6 * SEC);
			if (ask) level_reset();
			q = audio_tx_pending(R.audio, 0);
			at = n_dac;
			say(BM, buf2, 12 * SEC); hush(1000);
			T_CHECK_MSG(out.keyings == 1, "keyed %d times", out.keyings);
			keep(on);
		}
		int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = at + (q + DELAY) * PERIOD;
		if (ask) {
			T_CASE("a new talker, the transmitter stays on: the old one's frames on their way keep their gain");
			T_CHECK_MSG(q >= 1 && gain_db(res[1] + at + DELAY * PERIOD, res[0] + at + DELAY * PERIOD, q * PERIOD) <= -6,
			            "%d frames on their way: %+.1f dB", q, gain_db(res[1] + at + DELAY * PERIOD, res[0] + at + DELAY * PERIOD, q * PERIOD));
			T_CHECK_MSG(sig_rms_db(res[0] + at + DELAY * PERIOD, q * PERIOD) > -50, "what was on its way is %.1f dBFS: nothing to see",
			            sig_rms_db(res[0] + at + DELAY * PERIOD, q * PERIOD));
			T_CASE("... and the new one starts from its own level");
			T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "%.1f dBFS", first_db(res[1], o, n));
		}
		first[ask] = gain_db(res[1] + o, res[0] + o, FIRST);
		late[ask] = talk_db(res[1] + at + 9 * SEC, 3 * SEC);
		T_CHECK(at_full_scale(res[1], n) <= at_full_scale(res[0], n));
	}
	T_CASE("... the new one is at -20 dBFS");
	T_CHECK_MSG(fabs(late[1] - TARGET) <= NEAR, "%.1f", late[1]);
	T_CASE("without the word that a new one begins, the quiet one starts at the loud one's gain");
	T_CHECK_MSG(first[0] <= -6 && first[1] - first[0] >= 12, "its first half second %+.1f dB, %+.1f dB with the word", first[0], first[1]);
	printf("\n  A quiet talker after a loud one, TX on all along: first half second %+.1f dB, from 9 s on %.1f dBFS; "
	       "without the word %+.1f dB and %.1f dBFS\n", first[1], late[1], first[0], late[0]);
}

/* What SvxLink says of who talks on the TG the link has (rig_home[0]), over its other connection. */
static void svx_says(bool start, const char *call)
{
	reflector_event_t ev = { .type = start ? RE_TALKER_START : RE_TALKER_STOP, .tg = rig_home[0] };
	snprintf(ev.callsign, sizeof ev.callsign, "%s", call);
	engine_on_reflector_event(R.eng, &ev, SVX);
}

/* A new stream on the link that plays while the transmitter stays on, as the daemon learns of it: the backend says a new
 * stream begins (BrandMeister, D-STAR, Fusion: engine_on_net_stream()), SvxLink says its talker stopped and the next
 * one's audio comes before the end of the over was played out, or SvxLink names another talker. Each starts from the new
 * one's own level at its first frame. */
static void streams(void)
{
	static const char *const HOW[3] = { "BrandMeister says a new stream begins: the next one starts from its own level",
	                                    "SvxLink says its talker stopped, and the next one talks at once: the same",
	                                    "SvxLink names another talker: the same" };
	for (int how = 0; how < 3; how++) {
		int link = how == 0 ? BM : SVX, q = 0, at = 0;
		talker(buf, 0, 6 * SEC, -8, how == 0);
		ends(buf, 6 * SEC, SEC / 5);
		talker(buf2, 3, 6 * SEC, -32, how == 0);
		for (int on = 0; on < 2; on++) {
			up("", on);
			if (link == SVX) svx_says(true, "N0AAA");
			say(link, buf, 6 * SEC);
			if (how == 0) { if (engine_on_net_stream) engine_on_net_stream(R.eng, BM); }
			else if (how == 1) svx_says(false, "N0AAA");
			else svx_says(true, "N0BBB");
			q = audio_tx_pending(R.audio, 0);
			at = n_dac;
			say(link, buf2, 6 * SEC); hush(1000);
			T_CHECK_MSG(out.keyings == 1, "keyed %d times", out.keyings);
			keep(on);
		}
		int n = n_res[0] < n_res[1] ? n_res[0] : n_res[1], o = at + (q + DELAY) * PERIOD;
		T_CASE(HOW[how]);
		if (how == 0) T_CHECK_MSG(engine_on_net_stream != NULL, "the engine is told of no new stream");
		T_CHECK_MSG(fabs(first_db(res[1], o, n) - TARGET) <= NEAR1, "the new one's first half second: %.1f dBFS (%.1f as it came)",
		            first_db(res[1], o, n), first_db(res[0], o, n));
		T_CHECK(at_full_scale(res[1], n) <= at_full_scale(res[0], n));
	}
}

/* SvxLink names its talker after the talker's first audio (the word comes over another connection than the audio): no new talker,
 * and the level goes on where it was. */
static void late_name(void)
{
	T_CASE("SvxLink names the talker after the first audio: no new stream, the same samples as without the word");
	talker(buf, 0, 8 * SEC, -32, false);
	for (int named = 0; named < 2; named++) {
		up("", true);
		say(SVX, buf, 2 * SEC);
		if (named) svx_says(true, "N0AAA");
		say(SVX, buf + 2 * SEC, 6 * SEC); hush(1000);
		T_CHECK_MSG(out.keyings == 1, "keyed %d times", out.keyings);
		keep(named);
	}
	T_CHECK_MSG(n_res[0] == n_res[1] && same(res[0], res[1], n_res[0]), "%d and %d samples, %+.1f dB after the word", n_res[0], n_res[1],
	            gain_db(res[1] + 3 * SEC, res[0] + 3 * SEC, 4 * SEC));
	double d = talk_db(res[1] + 5 * SEC, 3 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%.1f dBFS", d);
}

/* The parrot's echo is the operator's own over: it goes on the air as it came in, the stage stands aside for it, and it
 * is not 100 ms later for it either; what the links give is at its one level again after it. */
static void hash_two(void)                       /* #2# at the radio: the parrot on, or off again */
{
	rig_squelch(&R, true); rig_idle(&R, 100);
	for (const char *d = "#2#"; *d; d++) { engine_on_digit(R.eng, *d); rig_idle(&R, 160); }
	rig_squelch(&R, false); rig_idle(&R, 1000);
}
static void parrot(void)
{
	static int16_t echo[2][SEC * 12];
	int n_echo[2] = { 0, 0 }, began[2] = { 0, 0 };
	talker(buf, 0, 8 * SEC, -32, false);
	for (int on = 0; on < 2; on++) {
		up("[dtmf]\ncode.2 = parrot\n", on);
		hash_two();
		T_CHECK_MSG(strstr(out.said, "parrot on"), "said \"%s\"", out.said);
		rig_idle(&R, 200);
		rig_squelch(&R, true); rig_play(&R, buf, 5 * SEC);
		rig_clear();
		n_dac = 0;
		rig_squelch(&R, false);
		for (int i = 0; i < 10 * 50; i++) period(SVX, NULL);
		memcpy(echo[on], dac, (size_t)n_dac * sizeof *dac);
		n_echo[on] = n_dac;
		began[on] = onset(echo[on], 0, n_dac);
		T_CHECK_MSG(out.keyings == 1 && out.sent == 0, "keyed %d times, %d to a link", out.keyings, out.sent);
		hash_two();
		T_CHECK_MSG(strstr(out.said, "parrot off"), "said \"%s\"", out.said);
		rig_idle(&R, 200);
		rig_clear();
		n_dac = 0;
		looking = true;                          /* the parrot switches the stage on again behind it */
#ifdef T_NO_LOUD
		looking = false;
#endif
		say(SVX, buf, 8 * SEC); hush(1000);
		keep(on);
	}
	T_CASE("the parrot's echo goes on the air as it came in: not levelled, not later");
	int n = n_echo[0] < n_echo[1] ? n_echo[0] : n_echo[1];
	T_CHECK_MSG(n_echo[0] == n_echo[1] && n > 4 * SEC && same(echo[0], echo[1], n), "%d and %d samples, %+.1f dB", n_echo[0], n_echo[1],
	            n > 0 ? gain_db(echo[1], echo[0], n) : 0.0);
	T_CHECK_MSG(began[0] == began[1] && fabs(talk_db(echo[1] + began[1], 4 * SEC) - talk_db(buf, 4 * SEC)) <= 2,
	            "it begins at %d and %d, at %.1f dBFS (%.1f as it was said)", began[0], began[1], talk_db(echo[1] + began[1], 4 * SEC), talk_db(buf, 4 * SEC));
	T_CASE("... and afterwards what the links give is at its one level again");
	double d = talk_db(res[1] + 5 * SEC, 3 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%.1f dBFS", d);
}

/* ---- what it is not for ---- */
/* The output test, a clip and a clip under the traffic while a quiet talker is turned up: each sample as without the
 * stage. 0: nothing, 1: the output test, 2: a clip, 3: a clip mixed under. Only the talker is 100 ms later with it. */
static void untouched(void)
{
	static int16_t got[2][4][SEC * 12], clip[SEC];
	int n = 0;
	memset(clip, 0, sizeof clip);
	sig_tone(clip, SEC, 440, -14);
	sig_ramp(clip, SEC, 0, -20);
	talker(buf, 1, 9 * SEC, -32, false);
	for (int what = 0; what < 4; what++)
		for (int on = 0; on < 2; on++) {
			up("", on);
			say(SVX, buf, 6 * SEC);
			if (what == 1) T_EQ(audio_tone_start(R.audio, 0, TONE_ONE, 1000), 0);
			if (what == 2) T_EQ(audio_announce_play(R.audio, 0, clip, SEC), 0);
			if (what == 3) T_EQ(audio_announce_mix(R.audio, 0, clip, SEC, 50), 0);
			say(SVX, buf + 6 * SEC, SEC);
			if (what == 1) audio_tone_stop(R.audio, 0);
			say(SVX, buf + 7 * SEC, 2 * SEC); hush(1000);
			n = n_dac < SEC * 12 ? n_dac : SEC * 12;
			memcpy(got[on][what], dac, (size_t)n * sizeof *dac);
			rig_stop(&R);
		}
	double g = gain_db(got[1][0] + 5 * SEC + LOOK, got[0][0] + 5 * SEC, SEC);
	T_CASE("while a quiet talker is turned up ...");
	T_CHECK_MSG(g >= 6, "%+.1f dB", g);
	T_CASE("... the output test goes out as without the stage");
	T_CHECK(same(got[1][1] + 6 * SEC, got[0][1] + 6 * SEC, SEC) && top_of(got[1][1] + 6 * SEC, SEC) >= 8000);
	T_CASE("... and a clip, sample for sample as it was given");
	T_CHECK(same(got[1][2] + 6 * SEC, got[0][2] + 6 * SEC, SEC) && same(got[1][2] + 6 * SEC, clip, SEC));
	T_CASE("... and a clip under the traffic adds what it adds without the stage");
	int unlike = 0;
	for (int i = 6 * SEC; i < 7 * SEC + SEC / 5; i++)
		if (got[1][3][i] - got[1][0][i] != got[0][3][i] - got[0][0][i]) unlike++;
	T_CHECK_MSG(unlike == 0 && top_of(got[1][3] + 6 * SEC, SEC) > top_of(got[1][0] + 6 * SEC, SEC), "%d samples are not", unlike);
	T_CASE("... and after a clip the talker goes on at -20 dBFS");
	double after = talk_db(got[1][2] + 7 * SEC + SEC / 2 + LOOK, SEC);
	T_CHECK_MSG(fabs(after - TARGET) <= NEAR, "%.1f dBFS, and %.1f as it came", after, talk_db(got[0][2] + 7 * SEC + SEC / 2, SEC));
}

/* Switched off (the parrot's echo, the loopback): the frames go out as the decoder made them; switched on again: a new
 * stream, from its own level, not from the gain it had. With auto_duck off and no output delay there is nothing else
 * between decoder and transmitter. On from the start (and so 100 ms later all along), off at 5 s, on again at 9 s, and the
 * talker far louder from then on. */
static opus_chan_t *ref;
static int16_t      made[SEC * 40];
static int          n_made;
static void bypass(void)
{
	talker(buf, 2, 9 * SEC, -32, false);
	talker(buf + 9 * SEC, 2, 7 * SEC, -6, false);
	up("auto_duck = off\noutput_delay_ms = 0\n", true);
	ref = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	n_made = 0;
	for (int i = 0; i + PERIOD <= 16 * SEC; i += PERIOD) {
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(enc[SVX], buf + i, PERIOD, pkt, sizeof pkt);
		if (i == 5 * SEC) level(false);          /* from the next frame decoded: a few are still on their way */
		if (i == 9 * SEC) level(true);
		engine_on_net_audio(R.eng, pkt, len, SVX);
		n_made += opus_chan_decode(ref, pkt, len, made + n_made, PERIOD);
		rig_period(&R, NULL);
		n_dac += rig_dac(&R, dac + n_dac, PERIOD);
	}
	hush(1000);
	opus_chan_free(ref);
	int lag = -1;
	for (int k = 0; k < 40 && lag < 0; k++)
		if (same(dac + k * PERIOD + 6 * SEC, made + 6 * SEC, SEC)) lag = k * PERIOD;
	T_CASE("switched off: the frames go out as the decoder made them, sample for sample");
	T_CHECK_MSG(lag >= 0, "6 to 7 s are not in what went out as they came");
	if (lag < 0) { rig_stop(&R); return; }
	T_CHECK(same(dac + lag + 5 * SEC + SEC / 5, made + 5 * SEC + SEC / 5, 3 * SEC + SEC / 2));
	T_CASE("on from the start: 100 ms later, and a quiet talker is turned up");
	T_CHECK_MSG(lag >= LOOK && !same(dac + lag - LOOK, made, SEC), "%d samples late", lag);
	double g = gain_db(dac + lag + 4 * SEC, made + 4 * SEC, SEC);
	T_CHECK_MSG(g >= 6, "%+.1f dB", g);
	T_CASE("switched on again: a new stream, from its own level and not from the gain it had");
	double first = talk_db(dac + lag + 9 * SEC, SEC / 2), came = talk_db(made + 9 * SEC, SEC / 2);
	T_CHECK_MSG(fabs(first - TARGET) <= NEAR1 && came - first >= 10, "%.1f dBFS, %.1f as it came", first, came);
	T_CASE("... and then at -20 dBFS");
	double d = talk_db(dac + lag + 13 * SEC, 3 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%.1f, and %.1f as it came", d, talk_db(made + 13 * SEC, 3 * SEC));
	T_CHECK(at_full_scale(dac, n_dac) <= at_full_scale(made, n_made));
	rig_stop(&R);
}

/* The meter and Listen hear what the transmitter gets: the levelled audio. */
static int16_t heard[SEC * 40];
static int     n_heard, unheard;
static void look(void)
{
	audio_tap_t t;
	if (!audio_tap_take(R.audio, 0, &t)) { unheard++; return; }
	if (!t.tx || !t.out) return;
	if (t.frames != PERIOD || n_dac < PERIOD || memcmp(t.out, dac + n_dac - PERIOD, PERIOD * sizeof *dac)) unheard++;
	if (n_heard + PERIOD <= (int)(sizeof heard / sizeof heard[0])) { memcpy(heard + n_heard, t.out, PERIOD * sizeof *heard); n_heard += PERIOD; }
}
static void meter(void)
{
	T_CASE("the meter and Listen get what the transmitter gets: the speech at its new level");
	talker(buf, 3, 10 * SEC, -32, true);
	up("", true);
	T_CHECK(audio_tap_enable(R.audio, 0, true));
	n_heard = unheard = 0;
	each = look;
	say(DSTAR, buf, 10 * SEC); hush(1000);
	each = NULL;
	T_CHECK_MSG(unheard == 0 && n_heard >= 9 * SEC, "%d periods not as the transmitter got them, %d samples", unheard, n_heard);
	double d = talk_db(heard + 5 * SEC, 4 * SEC);
	T_CHECK_MSG(fabs(d - TARGET) <= NEAR, "%.1f dBFS", d);
	rig_stop(&R);
}

/* ---- the ceiling: [tx] limit_db ---- */
/* A clip that goes to the ends of the scale, and a loud talker: with no ceiling (0 dBFS, the default) every sample of the
 * clip goes out as it was given; at -6 dBFS what is above 0.8 of the ceiling is bent toward it and nothing goes over it:
 * the clip, the talker, and a clip mixed under the talker. */
static void ceiling(void)
{
	static int16_t clip[SEC], got[3][SEC * 12];
	int n[3] = { 0, 0, 0 };
	const double top = pow(10, -6 / 20.0) * 32767;
	for (int i = 0; i < SEC; i++) clip[i] = (int16_t)(i % 40 < 2 ? (i % 40 ? -32768 : 32767) : lrint(20000 * sin(2 * M_PI * 440 * i / RATE)));
	talker(buf, 1, 9 * SEC, -8, false);
	for (int k = 0; k < 3; k++) {                /* 0: no ceiling; 1: -6 dBFS; 2: -6 dBFS, and the clip under the talker */
		up(k ? "[tx]\nlimit_db = -6\n" : "", true);
		say(SVX, buf, 5 * SEC);
		if (k < 2) T_EQ(audio_announce_play(R.audio, 0, clip, SEC), 0);
		else T_EQ(audio_announce_mix(R.audio, 0, clip, SEC, 100), 0);
		say(SVX, buf + 5 * SEC, 3 * SEC); hush(1000);
		n[k] = n_dac < SEC * 12 ? n_dac : SEC * 12;
		memcpy(got[k], dac, (size_t)n[k] * sizeof *dac);
		rig_stop(&R);
	}
	int at = -1;
	for (int i = 0; i + SEC <= n[0] && at < 0; i += PERIOD) if (same(got[0] + i, clip, SEC)) at = i;
	T_CASE("no ceiling, as the program starts: a clip to the ends of the scale goes out sample for sample");
	T_CHECK_MSG(at >= 0, "it is not in what went out");
	if (at < 0) return;
	T_CHECK(at_full_scale(got[0] + at, SEC) == SEC / 20);
	T_CASE("a ceiling at -6 dBFS: whatever is above it is bent under it, the clip too");
	int over = 0, moved = 0, bent = 0;
	for (int i = 0; i < n[1]; i++) over += abs(got[1][i]) > top + 0.5;
	for (int i = 0; i < SEC; i++) {
		int was = clip[i], is = got[1][at + i];
		if (fabs(was / 32768.0) <= 0.8 * top / 32767) moved += abs(is - was) > 1;   /* below the knee: as it was, but for 1 in 32768 */
		else bent += abs(is) < abs(was) && abs(is) >= 0.8 * top - 1 && (is < 0) == (was < 0);
	}
	T_CHECK_MSG(over == 0, "%d samples over %.0f", over, top);
	T_CHECK_MSG(moved == 0 && bent > SEC / 10, "%d below the knee moved, %d above it bent", moved, bent);
	T_CASE("... and so is a clip under the traffic, and the talker");
	over = 0;
	for (int i = 0; i < n[2]; i++) over += abs(got[2][i]) > top + 0.5;
	T_CHECK_MSG(over == 0 && top_of(got[2], n[2]) >= 0.9 * top, "%d samples over %.0f, the loudest at %d", over, top, top_of(got[2], n[2]));
	printf("\n  A ceiling at -6 dBFS (%.0f): the loudest sample %d, a clip to full scale bent under it\n", top, top_of(got[1], n[1]));
}

/* ---- what it does not touch: the way in ---- */
/* What the radio receives, to the links and the DTMF decoder, is the same sample for sample whether what goes to the
 * transmitter is levelled or not: with the links' own normaliser ([audio] normalize) as the program starts it, and
 * without it, so that the leveller of what goes out is the only stage there is. */
static void way_in(void)
{
	static int16_t mic[2][SEC * 12];
	static char digits[2][64];
	static const char *const CONF[2][2] = {
		{ "[tx]\nnormalize = false\n", "" },
		{ "normalize = off\n[tx]\nnormalize = false\n", "normalize = off\n" },
	};
	talker(buf, 0, 6 * SEC, -26, false);
	sig_dtmf(buf + 4 * SEC, SEC / 5, '5', -14);
	for (int rx = 0; rx < 2; rx++) {
		int n[2] = { 0, 0 };
		T_CASE(rx ? "the way in, with nothing on it but what it is: the same with the level of what goes out as without it"
		          : "the way in is not touched by the level of what goes out: what the links get is the same, sample for sample");
		for (int k = 0; k < 2; k++) {
			up(CONF[rx][k], AS_IT_STARTS);
			rig_squelch(&R, true); rig_play(&R, buf, 6 * SEC);
			rig_squelch(&R, false); rig_idle(&R, 1500);
			n[k] = out.n_mic < SEC * 12 ? out.n_mic : SEC * 12;
			memcpy(mic[k], out.mic, (size_t)n[k] * sizeof *mic[k]);
			memcpy(digits[k], out.digits, sizeof digits[k]);
			rig_stop(&R);
		}
		T_CHECK_MSG(n[0] == n[1] && n[0] > 4 * SEC && same(mic[0], mic[1], n[0]), "%d and %d samples", n[0], n[1]);
		T_CHECK_MSG(!strcmp(digits[0], digits[1]) && strchr(digits[1], '5'), "\"%s\" and \"%s\"", digits[0], digits[1]);
		if (rx) T_CHECK_MSG(fabs(talk_db(mic[1], n[1]) - talk_db(buf, 4 * SEC)) <= 2, "the links got %.1f dBFS of a talker at %.1f: "
		                    "levelled after all", talk_db(mic[1], n[1]), talk_db(buf, 4 * SEC));
	}
}

int main(void)
{
	/* a directory of its own: no mute or lock that another test left behind */
	static char dir[300];
	snprintf(dir, sizeof dir, "%s/loud", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	mkdir(dir, 0700);
	setenv("T_TMPDIR", dir, 1);

	equally_loud();
	voices();
	noise_only();
	as_it_starts();
	how_far();
	loud_word();
	pauses();
	before_the_duck();
	lost_frames();
	cuts_in();
	short_overs();
	another_link();
	new_talker();
	streams();
	late_name();
	untouched();
	bypass();
	parrot();
	meter();
	ceiling();
	way_in();
	for (int k = 0; k < 6; k++) if (enc[k]) opus_chan_free(enc[k]);
	printf("\n");
	return t_done("loud");
}
