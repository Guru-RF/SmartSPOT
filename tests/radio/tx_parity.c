/* tx_parity.c — is it TailChaser's? What goes to the transmitter here, sample by sample, against what a TailChaser
 * checkout makes of the same audio: `make tx-parity TAILCHASER=...`. Three stages, each against its own there:
 *
 *   the level of what the links give the transmitter and its look-ahead (txlevel_hear(), txlevel_pass()), against the
 *       talkgroup normaliser (src/audioproc.c: agc_measure(), agc_apply()) driven as src/engine.c drives it
 *       (net_frame(), net_out(), net_over_begin(), net_over_end(): written out below, as far as they touch the
 *       level): on blocks no radio gives, and on the whole way from a link's Opus frames through the engine and the
 *       audio thread to the sound card;
 *   the ceiling, [tx] limit_db (txceil_block()), against the transmit shaper without pre-emphasis (txshape_process());
 *   the level and the limiter of the announcements (txlevel_speech()), against those of announce_begin() in
 *       src/engine.c: on clips, and on what announce_render_voice() makes of a voice.
 *
 * Its src/audioproc.c is compiled where it is, under its own licence (GPL-3.0-or-later). The limiter of
 * announce_begin() with sat16(), NET_LOOK and the defaults compared are cut out of its src/engine.c and src/config.c
 * into the build directory when the test is made (Makefile, tx-parity). Nothing of it is in this repository.
 * T_TX_DEBUG=1: every frame of the whole way that is not the same, on stderr. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "radio.h"
#include "announce.h"
#include "opus_codec.h"
#include "txlevel.h"
#include TAILCHASER_AUDIOPROC
#include TAILCHASER_TX

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Where the compiler may fuse a multiplication with an addition, or the C library has another powf() or tanhf(),
 * two programs that do the same can be a bit apart. On x86-64 they are not. */
#ifdef __x86_64__
#define T_PARITY_MAY_DIFFER 0           /* samples of a thousand */
#define T_PARITY_BY         0
#else
#define T_PARITY_MAY_DIFFER 1
#define T_PARITY_BY         1
#endif

#define SEC RATE
static const char *const CLIP[] = {
	"cmu_us_slt_arctic_a0002.wav", "cmu_us_clb_arctic_a0003.wav",
	"cmu_us_bdl_arctic_a0005.wav", "cmu_us_rms_arctic_a0009.wav",
};

/* What was compared, stage by stage. `bent`: what the stage had to bend or hold under its top. */
typedef struct { const char *name; long compared, wrong, furthest, up, down, bent; } tally_t;
static tally_t LEVEL = { .name = "the level of the links" }, PATH = { .name = "... on the whole way to the sound card" },
               CEILING = { .name = "the ceiling" }, SPEECH = { .name = "the announcements" };
static void count(tally_t *t, const int16_t *raw, const int16_t *ours, const int16_t *theirs, int n, int bend)
{
	for (int i = 0; i < n; i++) {
		long d = labs((long)ours[i] - theirs[i]);
		if (d) t->wrong++;
		if (d > t->furthest) t->furthest = d;
		if (abs(theirs[i]) > bend) t->bent++;
		if (abs(theirs[i]) > abs(raw[i])) t->up++;
		if (abs(theirs[i]) < abs(raw[i])) t->down++;
	}
	t->compared += n;
}
static bool fine(const tally_t *t, long before, long n) { return t->wrong - before <= T_PARITY_MAY_DIFFER * n / 1000 && t->furthest <= T_PARITY_BY; }

static uint32_t rnd_s = 1;
static double rnd(void) { rnd_s = rnd_s * 1664525u + 1013904223u; return (rnd_s >> 8) / 16777216.0; }

static double db(double power) { return 10 * log10(power + 1e-30); }
static double talk_db(const int16_t *p, int n)
{
	double top = 0, sum = 0;
	int k = 0;
	for (int i = 0; i + PERIOD <= n; i += PERIOD) top = fmax(top, pow(10, sig_rms_db(p + i, PERIOD) / 10));
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		double d = pow(10, sig_rms_db(p + i, PERIOD) / 10);
		if (d > top / 63.1) { sum += d; k++; }
	}
	return k ? db(sum / k) : -200;
}
/* A voice at `at` dBFS (its loud parts) on top of what `to` has, n samples: the sentence over and over. */
static void talker(int16_t *to, int which, int n, double at)
{
	int16_t *w;
	int len = sig_wav(CLIP[which], &w);
	double g = pow(10, (at - talk_db(w, len)) / 20);
	for (int i = 0; i < n; i++) to[i] = (int16_t)lrint(fmax(-32768, fmin(32767, to[i] + w[i % len] * g)));
	free(w);
}
/* 20 ms no radio gives: noise or a tone with a little noise, anywhere from -90 dBFS to far beyond full scale. */
static void anything_block(int16_t *raw, double amp, double f)
{
	for (int i = 0; i < PERIOD; i++)
		raw[i] = (int16_t)fmax(-32768, fmin(32767, 32768 * amp * (f < 0.1 ? 2 * rnd() - 1 : sin(6.2831853 * f * i) + 0.2 * rnd())));
}

/* ---- TailChaser's talkgroup -> radio, as far as the level goes ----
 * src/engine.c: net_frame() measures every frame (agc_measure) and holds NET_LOOK of them; from then on it gives the
 * oldest to net_out(), which sets the gain (agc_apply) and multiplies by tx_gain (1: [tx] gain_db 0) on the way to the
 * transmit queue. net_over_begin() begins an over (agc_begin_over) with nothing held; net_over_end() gives what is
 * still held to net_out() first. */
typedef struct {
	agc_t    agc;
	bool     active;
	int16_t  look[TC_NET_LOOK][PERIOD];
	int      head, n;
	int16_t *out;                       /* what went to the transmit queue, frame after frame */
	int      n_out;
} tc_net_t;
static void tc_out(tc_net_t *t, int16_t *pcm)
{
	agc_apply(&t->agc, pcm, PERIOD);
	memcpy(t->out + (size_t)t->n_out * PERIOD, pcm, PERIOD * sizeof *pcm);
	t->n_out++;
}
static void tc_begin(tc_net_t *t) { t->active = true; agc_begin_over(&t->agc); t->head = t->n = 0; }
static void tc_end(tc_net_t *t)
{
	if (!t->active)
		return;
	while (t->n > 0) {
		tc_out(t, t->look[t->head]);
		t->head = (t->head + 1) % TC_NET_LOOK;
		t->n--;
	}
	t->active = false;
}
static void tc_frame(tc_net_t *t, const int16_t *in, bool normalize)
{
	int16_t pcm[PERIOD];
	memcpy(pcm, in, sizeof pcm);
	if (!t->active)
		tc_begin(t);
	if (normalize) {
		agc_measure(&t->agc, pcm, PERIOD);
		if (t->n < TC_NET_LOOK) {
			memcpy(t->look[(t->head + t->n++) % TC_NET_LOOK], pcm, sizeof pcm);
			return;
		}
		int16_t old[PERIOD];
		memcpy(old, t->look[t->head], sizeof old);
		memcpy(t->look[t->head], pcm, sizeof pcm);
		t->head = (t->head + 1) % TC_NET_LOOK;
		tc_out(t, old);
		return;
	}
	tc_out(t, pcm);
}
static void tc_init(tc_net_t *t, int16_t *to, bool normalize, float target, float most)
{
	agc_params_t p;
	agc_default_params(&p);
	p.enabled = normalize;
	p.sample_rate = RATE;
	p.target_db = target;
	p.max_gain_db = most;
	memset(t, 0, sizeof *t);
	agc_init(&t->agc, &p);
	t->out = to;
}

/* ---- the same here, as the audio thread drives it: one block a period, the decoder's in, what went out kept ---- */
typedef struct { txlevel_t *q; int16_t *out; int n_out; uint32_t seq; } ours_t;
static void ours_block(ours_t *o, const int16_t *in, bool real)
{
	int16_t pcm[PERIOD];
	bool went = false;
	memcpy(pcm, in, sizeof pcm);
	if (real)
		txlevel_hear(o->q, pcm, PERIOD);
	int n = txlevel_pass(o->q, pcm, PERIOD, true, real, ++o->seq, &went);
	if (went && n == PERIOD) {
		memcpy(o->out + (size_t)o->n_out * PERIOD, pcm, sizeof pcm);
		o->n_out++;
	}
}
/* The end of a transmission: what the decoder makes up (nothing, here) behind the last frame, until nothing is held. */
static void ours_flush(ours_t *o)
{
	static const int16_t none[PERIOD];
	while (txlevel_holds(o->q))
		ours_block(o, none, false);
}

/* Blocks no radio gives, straight into both: new transmissions and new streams anywhere. */
static void anything(void)
{
	static int16_t in[400 * PERIOD], theirs[400 * PERIOD], ours[400 * PERIOD];
	long before = LEVEL.wrong, n_all = 0;
	int short_ = 0;
	T_CASE("anything at all: the level of the links and its look-ahead, new transmissions and new streams anywhere");
	for (int round = 0; round < 400; round++) {
		float target = (float)(-40 + rnd() * 37), most = (float)(rnd() * 40);
		tc_net_t t;
		tc_init(&t, theirs, true, target, most);
		ours_t o = { txlevel_new(RATE, PERIOD, target, most), ours, 0, 0 };
		if (!o.q) { short_++; continue; }
		double amp = 0, f = 0;
		int blocks = 100 + (int)(rnd() * 300);
		for (int b = 0; b < blocks; b++) {
			double u = rnd();
			if (b == 0 || u < 0.015) {                  /* a new transmission */
				ours_flush(&o);
				tc_end(&t);
				txlevel_start(o.q, true);
			} else if (u < 0.04) {                      /* a new stream while the transmitter stays on */
				tc_end(&t);
				txlevel_stream(o.q);
			}
			if (rnd() < 0.1) amp = pow(10, -4.5 + rnd() * 5), f = rnd() * 0.4;
			anything_block(in + b * PERIOD, amp, f);
			tc_frame(&t, in + b * PERIOD, true);
			ours_block(&o, in + b * PERIOD, true);
		}
		ours_flush(&o);
		tc_end(&t);
		if (o.n_out != blocks || t.n_out != blocks) short_++;
		int n = o.n_out < t.n_out ? o.n_out : t.n_out;
		count(&LEVEL, in, ours, theirs, n * PERIOD, 22938);
		n_all += (long)n * PERIOD;
		txlevel_free(o.q);
	}
	T_CHECK_MSG(short_ == 0, "%d rounds without every block, in its turn", short_);
	T_CHECK_MSG(fine(&LEVEL, before, n_all), "%ld of %ld samples differ, by %ld at most", LEVEL.wrong - before, n_all, LEVEL.furthest);
}

/* ---- the whole way: a link's Opus frames, the engine, the audio thread, the sound card ---- */
typedef struct { int clip; double db; int frames; char how; } piece_t;   /* how: 'o' a new over, after a silence;
                                                                         * 's' a new stream in the same over; 0: on */
#define MOST_P (SEC * 120 / PERIOD)
typedef struct {
	int16_t dac[SEC * 120];
	int     n_dac;
	int     at[MOST_P];             /* the period that took frame k off the queue */
	int     n_at, pushed, keyings, odd;
} run_t;
static int begins[MOST_P];          /* frame k begins an over (2), a stream (1), or neither */

static void one_period(rig_t *r, run_t *w)
{
	int was = audio_tx_pending(r->audio, 0);
	rig_period(r, NULL);
	int now = audio_tx_pending(r->audio, 0);
	if (now == was - 1 && w->n_at < MOST_P) w->at[w->n_at++] = w->n_dac / PERIOD;
	else if (now != was) w->odd++;
	if (w->n_dac + PERIOD <= (int)(sizeof w->dac / sizeof w->dac[0])) w->n_dac += rig_dac(r, w->dac + w->n_dac, PERIOD);
}
static void run_path(const char *conf, const piece_t *pc, int n_pc, run_t *w)
{
	static int16_t talk[SEC * 30];
	rig_t r = {0};
	rig_audio_conf = conf;
	rig_defaults(&r.cfg);
	rig_audio_conf = "";
	rig_start(&r, NULL, NULL);
	rig_idle(&r, 400);
	rig_clear();
	w->n_dac = w->n_at = w->pushed = w->odd = 0;
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	for (int k = 0; k < n_pc; k++) {
		if (pc[k].how == 'o' && k)
			for (int t = 0; t < 75; t++) one_period(&r, w);          /* 1.5 s: the over ends, the transmitter goes off */
		if (pc[k].how == 's')
			radio_net_level_reset(r.mgr, 0);
		memset(talk, 0, (size_t)pc[k].frames * PERIOD * sizeof *talk);
		talker(talk, pc[k].clip, pc[k].frames * PERIOD, pc[k].db);
		for (int f = 0; f < pc[k].frames; f++) {
			uint8_t pkt[AH_MAX_OPUS];
			int len = opus_chan_encode(enc, talk + f * PERIOD, PERIOD, pkt, sizeof pkt);
			if (len <= 0 || w->pushed >= MOST_P) { w->odd++; continue; }
			begins[w->pushed++] = f ? 0 : pc[k].how == 's' ? 1 : pc[k].how == 'o' ? 2 : 0;
			engine_on_net_audio(r.eng, pkt, len, 0);
			one_period(&r, w);
		}
	}
	for (int t = 0; t < 100; t++) one_period(&r, w);
	w->keyings = out.keyings;
	opus_chan_free(enc);
	rig_stop(&r);
}
/* A link's overs as the sound card got them without the stage, and with it: frame for frame against TailChaser. */
static void path(const char *what, const piece_t *pc, int n_pc, int delay_ms, float target, float most, float limit)
{
	static run_t raw, on;
	static int16_t theirs[MOST_P * PERIOD];
	char conf[400];
	int overs = 0;
	for (int k = 0; k < n_pc; k++) overs += pc[k].how == 'o';
	snprintf(conf, sizeof conf, "auto_duck = off\noutput_delay_ms = %d\nnormalize_target_db = %g\n[tx]\nnormalize = false\n",
	         delay_ms, (double)target);
	run_path(conf, pc, n_pc, &raw);
	snprintf(conf, sizeof conf, "auto_duck = off\noutput_delay_ms = %d\nnormalize_target_db = %g\n"
	         "[tx]\nnormalize = true\nnormalize_max_gain_db = %g\nlimit_db = %g\n", delay_ms, (double)target, (double)most, (double)limit);
	run_path(conf, pc, n_pc, &on);
	T_CASE(what);
	T_CHECK_MSG(raw.odd == 0 && on.odd == 0 && raw.n_at == raw.pushed && on.n_at == on.pushed && raw.pushed == on.pushed,
	            "%d and %d frames handed over, %d and %d taken off the queue one a period, %d and %d otherwise",
	            raw.pushed, on.pushed, raw.n_at, on.n_at, raw.odd, on.odd);
	T_CHECK_MSG(raw.keyings == overs && on.keyings == overs, "%d overs, keyed %d and %d times", overs, raw.keyings, on.keyings);
	T_CHECK_MSG(raw.n_at == on.n_at && !memcmp(raw.at, on.at, (size_t)raw.n_at * sizeof raw.at[0]), "the frames were taken off at other times");
	int frames = raw.n_at < on.n_at ? raw.n_at : on.n_at;
	tc_net_t t;
	tc_init(&t, theirs, true, target, most);
	int dly = delay_ms / (1000 * PERIOD / RATE);                /* periods: the output delay, in both runs */
	for (int k = 0; k < frames; k++) {
		if (begins[k]) tc_end(&t);
		tc_frame(&t, raw.dac + (raw.at[k] + dly) * PERIOD, true);
	}
	tc_end(&t);
	txshape_t s;
	txshape_init(&s, RATE, false, limit);
	txshape_process(&s, theirs, t.n_out * PERIOD);
	int late = TC_NET_LOOK + dly, missing = 0;
	long before = PATH.wrong, n_all = 0;
	for (int k = 0; k < frames && k < t.n_out; k++) {
		int p = on.at[k] + late;
		if ((p + 1) * PERIOD > on.n_dac) { missing++; continue; }
		if (getenv("T_TX_DEBUG") && memcmp(on.dac + p * PERIOD, theirs + k * PERIOD, PERIOD * sizeof *theirs))
			fprintf(stderr, "frame %d (begins %d, taken off at %d): raw %.1f, ours %.1f, theirs %.1f dBFS\n", k, begins[k], on.at[k],
			        sig_rms_db(raw.dac + (raw.at[k] + dly) * PERIOD, PERIOD), sig_rms_db(on.dac + p * PERIOD, PERIOD), sig_rms_db(theirs + k * PERIOD, PERIOD));
		count(&PATH, raw.dac + (raw.at[k] + dly) * PERIOD, on.dac + p * PERIOD, theirs + k * PERIOD, PERIOD, 22938);
		n_all += PERIOD;
	}
	T_CHECK_MSG(t.n_out == frames && missing == 0 && frames > 100, "%d frames, %d of TailChaser's, %d not in what the sound card got",
	            frames, t.n_out, missing);
	T_CHECK_MSG(fine(&PATH, before, n_all), "%ld of %ld samples differ, by %ld at most", PATH.wrong - before, n_all, PATH.furthest);
}
static void whole_path(void)
{
	static const piece_t talk[] = {
		{ 0, -32, 150, 'o' }, { 1, -8, 100, 's' }, { 2, -20, 120, 0 }, { 3, -44, 150, 's' },
		{ 1, -26, 200, 'o' }, { 0, -3, 75, 's' }, { 2, -50, 100, 's' }, { 3, -14, 150, 0 },
		{ 2, -38, 120, 'o' },
	};
	static const piece_t loud[] = { { 3, -2, 200, 'o' }, { 1, -40, 150, 's' }, { 0, -6, 150, 'o' } };
	const int n = (int)(sizeof talk / sizeof talk[0]), m = (int)(sizeof loud / sizeof loud[0]);
	path("the whole way: what the sound card gets is TailChaser's, the defaults", talk, n, 0, -20, 15, 0);
	path("... behind the output delay", talk, n, 100, -20, 15, 0);
	path("... turned up by 40 dB at most, to -26.5 dBFS, under a ceiling at -3 dBFS", talk, n, 100, -26.5f, 40, -3);
	path("... never turned up, under a ceiling at -12 dBFS", talk, n, 0, -20, 0, -12);
	path("... loud talkers, under a ceiling at -0.5 dBFS", loud, m, 100, -20, 15, -0.5f);
}

/* ---- the ceiling ---- */
static void ceiling(void)
{
	static const float L[] = { 0, -0.01f, -0.5f, -1, -3, -6, -12, -20, -30 };
	long before = CEILING.wrong, n_all = 0;
	int touched_off = 0, other = 0;
	T_CASE("the ceiling, [tx] limit_db: the transmit shaper's, without pre-emphasis");
	for (int k = 0; k < 9 + 60; k++) {
		float limit = k < 9 ? L[k] : (float)(-30 * rnd());
		txshape_t s;
		txceil_t c;
		txshape_init(&s, RATE, false, limit);
		txceil_init(&c, limit);
		int bend = c.on ? (int)(c.knee * 32767.0f) : 32767;            /* above the knee: bent */
		for (int b = 0; b < 300; b++) {
			int16_t raw[PERIOD], theirs[PERIOD], lr[2 * PERIOD], ours[PERIOD];
			double amp = pow(10, -3 + rnd() * 3.5), f = rnd() * 0.4;
			anything_block(raw, amp, f);
			if (b % 50 == 0) for (int i = 0; i < PERIOD; i++) raw[i] = (int16_t)(i % 3 == 0 ? 32767 : i % 3 == 1 ? -32768 : 0);
			memcpy(theirs, raw, sizeof raw);
			txshape_process(&s, theirs, PERIOD);
			for (int i = 0; i < PERIOD; i++) { lr[2 * i] = raw[i]; lr[2 * i + 1] = (int16_t)(i * 97); }
			txceil_block(&c, lr, PERIOD, 2);                    /* one channel of the two: the other is not touched */
			for (int i = 0; i < PERIOD; i++) { ours[i] = lr[2 * i]; other += lr[2 * i + 1] != (int16_t)(i * 97); }
			count(&CEILING, raw, ours, theirs, PERIOD, bend);
			n_all += PERIOD;
			if (k == 0 && memcmp(ours, raw, sizeof raw)) touched_off++;
		}
	}
	T_CHECK_MSG(fine(&CEILING, before, n_all), "%ld of %ld samples differ, by %ld at most", CEILING.wrong - before, n_all, CEILING.furthest);
	T_CASE("... at 0 dBFS, the default, no sample is touched; the other channel never");
	T_CHECK_MSG(touched_off == 0 && other == 0, "%d blocks touched at 0 dBFS, %d samples of the other channel", touched_off, other);
}

/* ---- the announcements ---- */
/* How many samples TailChaser's limiter held under its top: those that its level alone would have taken above it. */
static long held_of(const int16_t *pcm, int n, float level_db)
{
	lvl_t l;
	lvl_reset(&l);
	for (int off = 0; off + PERIOD <= n; off += PERIOD) lvl_add(&l, pcm + off, PERIOD);
	float gain = powf(10.0f, (level_db - lvl_db(&l)) / 20.0f);
	long k = 0;
	for (int i = 0; i < n; i++) k += (float)abs(pcm[i]) * gain > 0.9f * 32767.0f;
	return k;
}
static void speech_one(const int16_t *raw, int n, float level_db, const int16_t *ours, int *over_top)
{
	int16_t *in = malloc((size_t)n * sizeof *in);
	memcpy(in, raw, (size_t)n * sizeof *in);
	int16_t *theirs = tc_announce(in, n, RATE, PERIOD, level_db);         /* takes `in` */
	if (!theirs) { SPEECH.wrong += n; return; }
	count(&SPEECH, raw, ours, theirs, n, 32767);
	SPEECH.bent += held_of(raw, n, level_db);
	for (int i = 0; i < n; i++) *over_top += abs(ours[i]) > (int)(0.9f * 32767.0f) + 1;
	free(theirs);
}
static void speech_clips(void)
{
	static int16_t raw[SEC * 14], ours[SEC * 14];
	long before = SPEECH.wrong, n_all = 0;
	int over_top = 0;
	T_CASE("the announcements: -16 dBFS, the peaks held under 0.9 of full scale by the limiter that sees them coming");
	for (int k = 0; k < 120; k++) {
		int n = PERIOD + (int)(rnd() * 12 * SEC);
		float level = k < 60 ? TXLEVEL_SPEECH_DB : (float)(-30 + rnd() * 24);
		memset(raw, 0, (size_t)n * sizeof *raw);
		switch (k % 6) {
		case 0: case 1: case 2:                                         /* a voice, soft to far too loud */
			talker(raw, k % 4, n, -50 + rnd() * 52);
			break;
		case 3:                                                         /* a voice in hiss, after a silence */
			talker(raw + n / 5, k % 4, n - n / 5, -40 + rnd() * 30);
			sig_noise(raw, n, -70 + rnd() * 30);
			break;
		case 4:                                                         /* a beep in the middle of it */
			talker(raw, k % 4, n, -30 + rnd() * 20);
			sig_tone(raw + n / 3, n / 6, 1000, -6);
			break;
		default:                                                        /* anything */
			for (int b = 0; b + PERIOD <= n; b += PERIOD) anything_block(raw + b, pow(10, -3 + rnd() * 3.5), rnd() * 0.4);
			break;
		}
		memcpy(ours, raw, (size_t)n * sizeof *raw);
		txlevel_speech(ours, n, RATE, level);
		speech_one(raw, n, level, ours, &over_top);
		n_all += n;
	}
	T_CHECK_MSG(fine(&SPEECH, before, n_all), "%ld of %ld samples differ, by %ld at most", SPEECH.wrong - before, n_all, SPEECH.furthest);
	T_CHECK_MSG(over_top == 0, "%d samples above 0.9 of full scale", over_top);
}

/* A voice that is a WAV file: announce_render_voice() reads it, as it reads what pico2wave makes. */
static void put_wav(const char *path, const int16_t *pcm, int n)
{
	FILE *f = fopen(path, "wb");
	if (!f) { perror(path); exit(2); }
	uint32_t data = (uint32_t)n * 2, riff = 36 + data, fmt = 16, rate = RATE, bps = RATE * 2;
	uint16_t pcm_ = 1, mono = 1, align = 2, bits = 16;
	fwrite("RIFF", 1, 4, f); fwrite(&riff, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f); fwrite(&fmt, 4, 1, f);
	fwrite(&pcm_, 2, 1, f); fwrite(&mono, 2, 1, f); fwrite(&rate, 4, 1, f); fwrite(&bps, 4, 1, f);
	fwrite(&align, 2, 1, f); fwrite(&bits, 2, 1, f); fwrite("data", 1, 4, f); fwrite(&data, 4, 1, f);
	fwrite(pcm, 2, (size_t)n, f);
	fclose(f);
}
static void speech_voice(void)
{
	static int16_t raw[SEC * 6];
	static const double AT[] = { -40, -26, -16, -6, 0 };
	char wav[400], cmd[480];
	const char *dir = getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".";
	long before = SPEECH.wrong, n_all = 0;
	int over_top = 0, failed = 0;
	snprintf(wav, sizeof wav, "%s/voice.wav", dir);
	snprintf(cmd, sizeof cmd, "cp %s {wav}", wav);
	setenv("RUNTIME_DIRECTORY", dir, 1);
	announce_voice_config(cmd, "");                                     /* no cache */
	T_CASE("... and what announce_render_voice() makes of a voice: the same");
	for (int c = 0; c < 4; c++)
		for (int a = 0; a < 5; a++) {
			int n = 4 * SEC + c * 3 * PERIOD + 77 * a;                  /* not whole periods, mostly */
			memset(raw, 0, (size_t)n * sizeof *raw);
			talker(raw, c, n, AT[a]);
			put_wav(wav, raw, n);
			int16_t *pcm = NULL;
			int got = 0;
			if (announce_render_voice("PARITY", &pcm, &got) != 0 || got != n) { failed++; free(pcm); continue; }
			speech_one(raw, n, TXLEVEL_SPEECH_DB, pcm, &over_top);
			n_all += n;
			free(pcm);
		}
	announce_voice_config("", "");
	T_CHECK_MSG(failed == 0, "%d voices not rendered", failed);
	T_CHECK_MSG(fine(&SPEECH, before, n_all), "%ld of %ld samples differ, by %ld at most", SPEECH.wrong - before, n_all, SPEECH.furthest);
	T_CHECK_MSG(over_top == 0, "%d samples above 0.9 of full scale", over_top);
}

static void tell(const tally_t *t, const char *bent)
{
	printf("tx-parity: %s: %ld samples compared (%ld turned up, %ld down, %ld %s): %ld differ, by %ld at most\n",
	       t->name, t->compared, t->up, t->down, t->bent, bent, t->wrong, t->furthest);
}

int main(void)
{
	agc_params_t p;
	config_t c;
	T_CASE("the same defaults, the same look-ahead");
	agc_default_params(&p);
	config_defaults(&c);
	T_CHECK(TC_TX_NORMALIZE == c.audio.tx_normalize && TC_TX_MOST == c.audio.tx_normalize_max_gain_db && TC_TX_LIMIT == c.audio.tx_limit_db);
	T_CHECK(TC_ANN_LEVEL == TXLEVEL_SPEECH_DB && p.target_db == c.audio.normalize_target_db);
	txlevel_t *q = txlevel_new(c.audio.sample_rate, PERIOD, c.audio.normalize_target_db, c.audio.tx_normalize_max_gain_db);
	T_CHECK(q != NULL);
	if (q) T_EQ(txlevel_look(q), TC_NET_LOOK);
	T_EQ(TC_NET_LOOK * 1000 * PERIOD / RATE, TXLEVEL_LOOK_MS);
	txlevel_free(q);
	T_EQ(c.audio.sample_rate, RATE);

	anything();
	ceiling();
	speech_clips();
	speech_voice();
	whole_path();

	T_CASE("the comparison is one: there was something to do");
	T_CHECK(LEVEL.compared > 10000000 && LEVEL.up > 1000000 && LEVEL.down > 1000000 && LEVEL.bent > 10000);
	T_CHECK(PATH.compared > 1000000 && PATH.up > 100000 && PATH.down > 100000);
	T_CHECK(CEILING.compared > 5000000 && CEILING.bent > 100000 && CEILING.down > 100000);
	T_CHECK(SPEECH.compared > 1000000 && SPEECH.bent > 1000 && SPEECH.up > 100000 && SPEECH.down > 100000);
	tell(&LEVEL, "bent");
	tell(&PATH, "bent");
	tell(&CEILING, "above the knee");
	tell(&SPEECH, "held under the top");
	long all = LEVEL.compared + PATH.compared + CEILING.compared + SPEECH.compared;
	long wrong = LEVEL.wrong + PATH.wrong + CEILING.wrong + SPEECH.wrong;
	long by = LEVEL.furthest;
	if (PATH.furthest > by) by = PATH.furthest;
	if (CEILING.furthest > by) by = CEILING.furthest;
	if (SPEECH.furthest > by) by = SPEECH.furthest;
	printf("tx-parity: %ld samples compared: %ld differ, by %ld at most\n", all, wrong, by);
	return t_done("tx-parity");
}
