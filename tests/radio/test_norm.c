/* test_norm.c — every station goes to the links equally loud (src/rxnorm.h): the production path from the
 * sound card's samples to the link, looked at where the audio thread hands a block to its encoder (out.mic)
 * and at what a link got (out.net). Recorded speech (speech/), made-up noise, tones and digits.
 *
 * The normaliser is to do what TailChaser's does, and no better: it needs SETTLE to find the level, and
 * before that the first syllable can be far too loud (it is bent then, never cut off or turned over).
 * That they are the same is for norm_parity.c; here is what a listener can count on.
 *
 * The red run (make norm-red) is the same program on the source as it was before the normaliser. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "command.h"
#include "opus_codec.h"
#ifndef T_NO_NORM
#include "rxnorm.h"
#endif

#include <math.h>
#include <pthread.h>

#define SEC    RATE
#define SETTLE (SEC / 2)
#define BENT   22938            /* 0.70 of full scale: above it the normaliser bends the wave */
static const char *const CLIP[] = {
	"cmu_us_slt_arctic_a0002.wav", "cmu_us_clb_arctic_a0003.wav",
	"cmu_us_bdl_arctic_a0005.wav", "cmu_us_rms_arctic_a0009.wav",
};
#define CLIPS ((int)(sizeof CLIP / sizeof CLIP[0]))

static int16_t buf[SEC * 40];
static rig_t R;
static bool with_filter;        /* tx_filter_chain, which the example has on */

static void up(bool gate, const char *conf)
{
	rig_audio_conf = conf;
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.cfg.audio.tx_filter_chain = with_filter;
	R.gate = gate;
	R.norm = true;
	rig_start(&R, NULL, NULL);
	rig_idle(&R, 400);
	rig_clear();
}
static void blank(void) { memset(buf, 0, sizeof buf); }

/* How loud a talker is: the blocks of 20 ms that are within 18 dB of the loudest one. */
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
static void louder(int16_t *p, int n, double db)         /* ... with a converter's end at full scale */
{
	double g = pow(10, db / 20);
	for (int i = 0; i < n; i++) p[i] = (int16_t)lrint(fmax(-32768, fmin(32767, p[i] * g)));
}
static int top_of(const int16_t *p, int n) { int t = 0; for (int i = 0; i < n; i++) if (abs(p[i]) > t) t = abs(p[i]); return t; }

/* A talker at `db`, n samples: the sentence over and over. */
static void talker(int16_t *to, int which, int n, double db)
{
	int16_t *w;
	int len = sig_wav(CLIP[which], &w);
	louder(w, len, db - talk_db(w, len));
	for (int i = 0; i < n; i++) to[i] = w[i % len];
	free(w);
}

/* ---- what it is for ---- */
static void equally_loud(void)
{
	static const double in[] = { -45, -38, -30, -22, -16, -8 };   /* hardly deviated ... driven into the stops */
	for (int c = 0; c < CLIPS; c++) {
		double lo = 99, hi = -199;
		T_CASE("a weak and a strong station come out equally loud, at -20 dBFS");
		for (int i = 0; i < 6; i++) {
			up(true, "");                   /* each on a fresh one: nothing is left of the one before */
			talker(buf, c, 6 * SEC, in[i]);
			rig_over(&R, buf, 6 * SEC);
			double d = talk_db(out.mic + SEC, out.n_mic - SEC), l = talk_db(out.net + SEC, out.n_net - SEC);
			lo = fmin(lo, d); hi = fmax(hi, d);
			T_CHECK_MSG(fabs(d + 20) <= 3, "%s at %.0f dBFS came out at %.1f", CLIP[c], in[i], d);
			T_CHECK_MSG(fabs(l + 20) <= 3, "%s at %.0f dBFS: a link got %.1f", CLIP[c], in[i], l);
			T_CHECK_MSG(top_of(out.mic + SETTLE, out.n_mic - SETTLE) <= BENT, "%s at %.0f dBFS: a peak of %d", CLIP[c], in[i], top_of(out.mic + SETTLE, out.n_mic - SETTLE));
			rig_stop(&R);
		}
		T_CHECK_MSG(hi - lo <= 3, "%s: %.1f dB apart", CLIP[c], hi - lo);
	}
}

static void behind_the_filter(void)
{
	T_CASE("with tx_filter_chain, which is louder by itself: the same level");
	with_filter = true;
	for (int c = 0; c < CLIPS; c++)
		for (int i = -40; i <= -10; i += 10) {
			up(true, "");
			talker(buf, c, 6 * SEC, i);
			rig_over(&R, buf, 6 * SEC);
			double d = talk_db(out.mic + SEC, out.n_mic - SEC);
			int over = 0;                           /* it makes the peaks sharper, too */
			for (int k = SETTLE; k < out.n_mic; k++) if (abs(out.mic[k]) > BENT) over++;
			T_CHECK_MSG(fabs(d + 20) <= 3 && over * 1000L <= out.n_mic, "%s at %d dBFS came out at %.1f, %d of %d samples bent", CLIP[c], i, d, over, out.n_mic);
			rig_stop(&R);
		}
	T_CASE("... it has the last word, whatever the filter adds");
	up(true, "normalize_target_db = -36\n");
	talker(buf, 1, 6 * SEC, -40);
	rig_over(&R, buf, 6 * SEC);
	T_CHECK_MSG(fabs(talk_db(out.mic + SEC, out.n_mic - SEC) + 36) <= 3, "%.1f", talk_db(out.mic + SEC, out.n_mic - SEC));
	rig_stop(&R);
	with_filter = false;
}

static bool link_to(int kind)
{
	command_action_t a = { .type = CMD_SELECT_TG, .slot = kind + 1, .tg = kind ? 2 : 8 };
	return engine_api_command(R.eng, &a, "test");
}
static void every_link(void)
{
	static const char *const KIND[] = { "SvxLink", "BrandMeister", "AllStar", "D-STAR", "EchoLink", "Fusion" };
	static int16_t once[SEC * 6];
	T_CASE("every kind of link gets it at that level, weak and strong, one link after the other");
	rig_all_links = true;
	up(true, "");
	for (int k = 5; k >= 0; k--)
		for (int i = 0; i < 2; i++) {
			talker(buf, k % CLIPS, 4 * SEC, i ? -12 : -37);
			T_CHECK(link_to(k));
			rig_idle(&R, 12000);
			rig_clear();
			rig_over(&R, buf, 4 * SEC);
			double d = talk_db(out.net + SETTLE, out.n_net - SETTLE);
			T_CHECK_MSG(out.links == 1 << k && out.sent > 150, "%s: the links %x got %d blocks", KIND[k], out.links, out.sent);
			T_CHECK_MSG(fabs(d + 20) <= 3, "%s at %d dBFS got %.1f", KIND[k], i ? -12 : -37, d);
		}
	rig_stop(&R);

	T_CASE("another link in the middle of an over: the talker is still the same one");
	talker(buf, 2, 5 * SEC, -34);
	for (int with = 0; with < 2; with++) {
		up(true, "");
		rig_squelch(&R, true);
		rig_play(&R, buf, 2 * SEC);
		if (with) T_CHECK(link_to(3));
		rig_play(&R, buf + 2 * SEC, 3 * SEC);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		if (!with) memcpy(once, out.mic, (size_t)out.n_mic * 2);
		else T_CHECK_MSG(out.links == (1 | 1 << 3) && out.n_mic > 4 * SEC && !memcmp(once, out.mic, (size_t)out.n_mic * 2), "links %x, %d samples", out.links, out.n_mic);
		rig_stop(&R);
	}
	rig_all_links = false;
}

static void one_after_the_other(void)
{
	static int16_t fresh[SEC * 6];
	T_CASE("the station before says nothing of this one");
	static const double pair[][2] = { { -12, -40 }, { -40, -12 }, { -12, -12 }, { -40, -40 } };
	for (int g = 0; g < 2; g++)
		for (int i = 0; i < 4; i++) {
			talker(buf + 10 * SEC, 2, 5 * SEC, pair[i][1]);
			up(g, "");
			rig_over(&R, buf + 10 * SEC, 5 * SEC);          /* as if nobody had been before */
			int n = out.n_mic;
			memcpy(fresh, out.mic, (size_t)n * 2);
			rig_stop(&R);
			up(g, "");
			talker(buf, 0, 5 * SEC, pair[i][0]);
			rig_over(&R, buf, 5 * SEC);
			rig_clear();
			rig_over(&R, buf + 10 * SEC, 5 * SEC);
			T_EQ(out.n_mic, n);
			double half = sig_rms_db(out.mic + SETTLE, SETTLE) - sig_rms_db(fresh + SETTLE, SETTLE);
			double rest = sig_rms_db(out.mic + SEC, 4 * SEC) - sig_rms_db(fresh + SEC, 4 * SEC);
			T_CHECK_MSG(fabs(half) < 1 && fabs(rest) < 0.1, "gate %d, %.0f after %.0f dBFS: %+.2f dB in the second half second, %+.2f later",
			            g, pair[i][1], pair[i][0], half, rest);
			double d = talk_db(out.mic + SETTLE, 5 * SEC - SETTLE);
			T_CHECK_MSG(fabs(d + 20) <= 3 && top_of(out.mic + SETTLE, 5 * SEC - SETTLE) <= BENT, "gate %d, %.0f after %.0f dBFS: at %.1f, a peak of %d",
			            g, pair[i][1], pair[i][0], d, top_of(out.mic + SETTLE, 5 * SEC - SETTLE));
			rig_stop(&R);
		}
}

static void settings(void)
{
	T_CASE("normalize_max_gain_db: not more than that");
	up(true, "normalize_max_gain_db = 6\n");
	talker(buf, 1, 5 * SEC, -40);
	double was = talk_db(buf, 5 * SEC);
	rig_over(&R, buf, 5 * SEC);
	T_CHECK_MSG(fabs(talk_db(out.mic, out.n_mic) - was - 6) < 0.5, "%.1f came out at %.1f", was, talk_db(out.mic, out.n_mic));
	rig_stop(&R);
	T_CASE("normalize_target_db: another level");
	up(true, "normalize_target_db = -26.5\n");
	talker(buf, 1, 5 * SEC, -15);
	rig_over(&R, buf, 5 * SEC);
	T_CHECK_MSG(fabs(talk_db(out.mic + SEC, out.n_mic - SEC) + 26.5) <= 3, "%.1f", talk_db(out.mic + SEC, out.n_mic - SEC));
	rig_stop(&R);

#ifndef T_NO_NORM
	config_t c;
	T_CASE("the defaults are TailChaser's, and the example has them");
	config_defaults(&c);
	T_CHECK(c.audio.normalize && c.audio.normalize_target_db == -20.0f && c.audio.normalize_max_gain_db == 30.0f);
	c.audio.normalize = false;
	c.audio.normalize_target_db = c.audio.normalize_max_gain_db = 1;
	t_log_reset();
	T_EQ(config_load(&c, "../../config/smartspotd.conf.example"), 0);
	T_EQ(t_log_count("unknown key 'normalize"), 0);
	T_CHECK(c.audio.normalize && c.audio.normalize_target_db == -20.0f && c.audio.normalize_max_gain_db == 30.0f);

	T_CASE("a value that cannot be is not taken for something else");
	static const struct { const char *key, *val; bool loads, valid; } V[] = {
		{ "normalize_target_db", "-40", true, true }, { "normalize_target_db", "-3", true, true }, { "normalize_target_db", "-19.5", true, true },
		{ "normalize_target_db", "-41", true, false }, { "normalize_target_db", "-2", true, false }, { "normalize_target_db", "20", true, false },
		{ "normalize_target_db", "loud", false, false }, { "normalize_target_db", "-20 dB", false, false }, { "normalize_target_db", "", false, false },
		{ "normalize_target_db", "nan", true, false }, { "normalize_target_db", "inf", true, false }, { "normalize_target_db", "1e999", false, false },
		{ "normalize_max_gain_db", "0", true, true }, { "normalize_max_gain_db", "40", true, true },
		{ "normalize_max_gain_db", "-1", true, false }, { "normalize_max_gain_db", "40.5", true, false }, { "normalize_max_gain_db", "nan", true, false },
		{ "normalize", "off", true, true }, { "normalize", "yes", true, true }, { "normalize", "maybe", false, false },
	};
	for (int i = 0; i < (int)(sizeof V / sizeof V[0]); i++) {
		rig_defaults(&c);
		int got = config_apply_kv(&c, "audio", V[i].key, V[i].val);
		T_CHECK_MSG((got == 0) == V[i].loads, "%s = %s: %d", V[i].key, V[i].val, got);
		if (got == 0) T_CHECK_MSG((config_validate(&c, 1) == 0) == V[i].valid, "%s = %s", V[i].key, V[i].val);
	}
#endif
}

/* ---- what it must leave alone ---- */

/* An hour on the receiver in half a minute: what is no voice, digits, voices, a blinking squelch. */
typedef struct { int coded, sent, stops, digits, top, meter_n; double meter; uint32_t when; char dig[32]; } trace_t;
static int programme(void)
{
	int at = 0;
	blank();
	sig_noise(buf, SEC, -62); at += SEC;                                    /* an empty carrier   */
	talker(buf + at, 0, 4 * SEC, -36); sig_noise(buf + at, 4 * SEC, -60); at += 4 * SEC;
	for (int i = 0; i < 3; i++) sig_dtmf(buf + at + i * SEC / 5, SEC / 8, "258"[i], -14);
	at += SEC;
	talker(buf + at, 3, 4 * SEC, -10); at += 4 * SEC;
	sig_fm_noise(buf + at, SEC / 2, -12); at += SEC / 2;                    /* the squelch's end  */
	return at;
}
static void watch(bool gate, const char *conf, int n, trace_t *t)
{
	up(gate, conf);
	memset(t, 0, sizeof *t);
	audio_meter_enable(R.audio, 0, true);
	audio_level_enable(R.audio, 0, true);
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		rig_period(&R, buf + i);
		t->when = (t->when ^ (uint32_t)out.coded ^ (uint32_t)out.n_digits << 16) * 16777619u;    /* each block in its period */
		audio_level_t l;
		if (audio_level_take(R.audio, 0, &l)) { t->meter += l.rms; t->meter_n += l.clipped + l.peak; }
	}
	rig_squelch(&R, false);
	rig_idle(&R, 1000);
	t->coded = out.coded; t->sent = out.sent; t->stops = out.stops; t->digits = out.n_digits;
	t->top = audio_meter_peak(R.audio, 0);
	snprintf(t->dig, sizeof t->dig, "%.31s", out.digits);
}

static void the_rest_is_as_it_was(void)
{
	static int16_t raw[SEC * 40], norm[SEC * 40];
	static uint8_t gen[SEC * 60 / PERIOD];
	int len = programme();
	for (int g = 0; g < 2; g++) {
		trace_t a, b;
		T_CASE(g ? "the gate, the digits and the meters hear the receiver, not the normaliser" : "... and without the gate");
		watch(g, "normalize = off\n", len, &a);
		int n = out.n_mic;
		memcpy(raw, out.mic, (size_t)n * 2);
		memcpy(gen, out.gen, sizeof gen);
		rig_stop(&R);
		watch(g, "", len, &b);
		memcpy(norm, out.mic, (size_t)n * 2);
		T_EQ(out.n_mic, n);
		T_CHECK_MSG(a.coded > 300 && !strcmp(a.dig, "258"), "%d blocks, \"%s\"", a.coded, a.dig);
		T_CHECK_MSG(a.coded == b.coded && a.sent == b.sent && a.stops == b.stops && a.when == b.when, "blocks %d/%d sent %d/%d stops %d/%d when %08x/%08x",
		            a.coded, b.coded, a.sent, b.sent, a.stops, b.stops, a.when, b.when);
		T_CHECK_MSG(!memcmp(gen, out.gen, sizeof gen), "the overs are stamped otherwise");
		T_CHECK_MSG(!strcmp(a.dig, b.dig) && a.top == b.top && a.meter == b.meter && a.meter_n == b.meter_n, "digits %s/%s peak %d/%d level %f/%f",
		            a.dig, b.dig, a.top, b.top, a.meter, b.meter);

		T_CASE("no sample comes later, none is lost: it is the same wave, louder");
		int turned = 0, moved = 0;
		for (int i = 0; i < n; i++) {
			if ((long)raw[i] * norm[i] < 0) turned++;
			if (abs(raw[i]) > 200 && norm[i] == 0) moved++;
		}
		T_EQ(turned, 0);
		T_EQ(moved, 0);
		T_CHECK_MSG(memcmp(raw, norm, (size_t)n * 2) != 0, "nothing was done to it at all");
		rig_stop(&R);
	}
}

static void no_voice(void)
{
	T_CASE("what is no voice opens nothing, louder or not");
	up(true, "");
	struct { const char *what; int n; } W[] = { { "silence", 5 }, { "hiss", 5 }, { "open squelch", 5 }, { "a tone", 5 }, { "CTCSS", 5 }, { "digits", 5 } };
	for (int i = 0; i < 6; i++) {
		blank();
		if (i == 1) sig_noise(buf, 5 * SEC, -55);
		if (i == 2) sig_fm_noise(buf, 5 * SEC, -12);
		if (i == 3) sig_tone(buf, 5 * SEC, 1000, -30);
		if (i == 4) { sig_tone(buf, 5 * SEC, 88.5, -20); sig_noise(buf, 5 * SEC, -55); }
		if (i == 5) for (int k = 0; k < 8; k++) sig_dtmf(buf + k * SEC / 2, SEC / 5, "12345678"[k], -20);
		rig_clear();
		rig_over(&R, buf, W[i].n * SEC);
		T_CHECK_MSG(out.sent == 0 && out.n_mic == 0, "%s: %d blocks", W[i].what, out.n_mic / PERIOD);
	}
	rig_stop(&R);

	T_CASE("hiss below the floor says nothing of a level");         /* without the gate it does go out */
	up(false, "");
	blank(); sig_noise(buf, 3 * SEC, -74);
	double was = sig_rms_db(buf, 3 * SEC);
	rig_over(&R, buf, 3 * SEC);
	T_CHECK_MSG(out.sent > 100 && fabs(sig_rms_db(out.mic, 3 * SEC) - was) < 0.1, "%.1f came out at %.1f", was, sig_rms_db(out.mic, 3 * SEC));
	rig_stop(&R);
}

static double gain_at(const int16_t *raw, const int16_t *got, int from, int n)
{
	return sig_rms_db(got + from, n) - sig_rms_db(raw + from, n);
}

static void pauses_and_tones(void)
{
	static int16_t raw[SEC * 40];
	T_CASE("a pause is not pumped up");
	up(false, "");
	blank();
	talker(buf, 1, 3 * SEC, -30); talker(buf + 6 * SEC, 1, 3 * SEC, -30);
	sig_noise(buf, 9 * SEC, -58);
	memcpy(raw, buf, sizeof raw);
	rig_over(&R, buf, 9 * SEC);
	double before = gain_at(raw, out.mic, 3 * SEC, SEC / 5), after = gain_at(raw, out.mic, 6 * SEC - SEC / 5, SEC / 5);
	T_CHECK_MSG(fabs(before - after) < 0.1 && before > 4, "%.2f dB at its beginning, %.2f at its end", before, after);
	rig_stop(&R);

	T_CASE("digits between the words do not move the level");
	double g[2];
	for (int with = 0; with < 2; with++) {
		up(true, "");
		blank();
		talker(buf, 2, 3 * SEC, -34);
		for (int k = 0; with && k < 5; k++) sig_dtmf(buf + 3 * SEC + SEC / 5 + k * SEC / 4, SEC / 8, "13579"[k], -6);
		talker(buf + 5 * SEC, 2, 3 * SEC, -34);
		rig_over(&R, buf, 8 * SEC);
		T_EQ(out.n_digits, with ? 5 : 0);
		int at = out.n_mic - PERIOD * (R.cfg.audio.buffer_periods + 1) - 3 * SEC;    /* the second sentence, from its end */
		g[with] = talk_db(out.mic + at, SEC / 2) - talk_db(buf + 5 * SEC, SEC / 2);
		rig_stop(&R);
	}
	T_CHECK_MSG(fabs(g[1] - g[0]) < 1.0 && g[0] > 8, "%.2f dB with digits before, %.2f without", g[1], g[0]);

	T_CASE("a CTCSS tone that is let through is not taken for the talker");
	for (int with = 0; with < 2; with++) {
		up(false, "");
		talker(buf, 0, 6 * SEC, -30);
		if (with) sig_tone(buf, 6 * SEC, 88.5, -38);
		rig_over(&R, buf, 6 * SEC);
		g[with] = gain_at(buf, out.mic, 3 * SEC, 3 * SEC);
		rig_stop(&R);
	}
	T_CHECK_MSG(fabs(g[1] - g[0]) < 1.0, "%.2f dB with it, %.2f without", g[1], g[0]);
}

static void beginnings_and_ends(void)
{
	T_CASE("a hard onset: full scale out of nothing");
	up(false, "");
	blank();
	talker(buf, 3, 3 * SEC, -42);                                           /* the gain is up ... */
	talker(buf + 3 * SEC, 3, 3 * SEC, -6);                                  /* ... and somebody shouts */
	rig_over(&R, buf, 6 * SEC);
	int over = 0, turned = 0;
	for (int i = 0; i < 6 * SEC; i++) {
		if ((long)buf[i] * out.mic[i] < 0) turned++;
		if (i >= 3 * SEC + SETTLE && abs(out.mic[i]) > BENT) over++;
	}
	T_CHECK_MSG(turned == 0 && over == 0, "%d samples turned over, %d still bent half a second later", turned, over);
	double d = talk_db(out.mic + 3 * SEC + SETTLE, 3 * SEC - SETTLE);
	T_CHECK_MSG(fabs(d + 20) < 3, "half a second later it is at %.1f", d);
	rig_stop(&R);

	T_CASE("a short over, and the noise the squelch closes on, spoil nothing of the next");
	for (int g = 0; g < 2; g++) {
		up(g, "");
		talker(buf, 0, 6 * SEC, -35);
		for (int k = 0; k < 6; k++) {
			rig_squelch(&R, true);
			rig_play(&R, buf, SEC / 5);                             /* 200 ms */
			rig_squelch(&R, false);
			static int16_t tail[PERIOD * 5];
			memset(tail, 0, sizeof tail); sig_fm_noise(tail, PERIOD * 5, -8);
			rig_play(&R, tail, PERIOD * 5);
			rig_idle(&R, 100);
		}
		rig_clear();
		rig_over(&R, buf, 6 * SEC);
		d = talk_db(out.mic + SETTLE, out.n_mic - SETTLE - 10 * PERIOD);
		T_CHECK_MSG(out.n_mic > 4 * SEC && fabs(d + 20) < 3, "gate %d: %d blocks at %.1f dBFS", g, out.n_mic / PERIOD, d);
		rig_stop(&R);
	}

	T_CASE("a quick new over: the end of the last one keeps the last one's level");
	up(false, "");
	talker(buf, 1, 4 * SEC, -10);
	rig_squelch(&R, true); rig_play(&R, buf, 3 * SEC); rig_squelch(&R, false);
	rig_play(&R, buf + 3 * SEC, PERIOD);
	rig_clear();
	rig_buffered = 2 * PERIOD;                                              /* still in the sound card */
	rig_squelch(&R, true);
	static int16_t raw[SEC * 4];
	memcpy(raw, buf + 3 * SEC + PERIOD, 2 * PERIOD * 2);
	talker(raw + 2 * PERIOD, 1, 3 * SEC, -40);
	rig_play(&R, raw, 2 * PERIOD + 3 * SEC);
	rig_buffered = 0;
	rig_squelch(&R, false); rig_idle(&R, 1000);
	T_CHECK(out.gen[0] == out.gen[1] && out.gen[2] == (uint8_t)(out.gen[1] + 1));
	double old = gain_at(raw, out.mic, 0, 2 * PERIOD), fresh = gain_at(raw, out.mic, 2 * PERIOD + SEC, SEC);
	T_CHECK_MSG(old < -5 && fresh > 15, "the end %.1f dB, the new one %.1f dB", old, fresh);
	rig_stop(&R);
}

/* #2# at the radio: the parrot on, or off again. */
static void hash_two(void)
{
	rig_squelch(&R, true); rig_idle(&R, 100);
	for (const char *d = "#2#"; *d; d++) { engine_on_digit(R.eng, *d); rig_idle(&R, 160); }
	rig_squelch(&R, false); rig_idle(&R, 1000);
}

static void goes_on_the_air(void)
{
	static int16_t dac[2][SEC * 12];
	int n[2];
	T_CASE("the parrot's echo is transmitted as it came in");
	for (int on = 0; on < 2; on++) {
		up(true, on ? "[dtmf]\ncode.2 = parrot\n" : "normalize = off\n[dtmf]\ncode.2 = parrot\n");
		hash_two();
		T_CHECK_MSG(strstr(out.said, "parrot on"), "said \"%s\"", out.said);
		rig_idle(&R, 200);
		talker(buf, 0, 3 * SEC, -32);
		rig_squelch(&R, true); rig_play(&R, buf, 3 * SEC);
		rig_clear();
		rig_squelch(&R, false);
		n[on] = 0;
		for (int i = 0; i < 10 * 50; i++) {
			rig_period(&R, NULL);
			n[on] += rig_dac(&R, dac[on] + n[on], SEC * 12 - n[on]);
		}
		T_CHECK_MSG(out.keyings == 1 && out.tx_samples > 2 * SEC && out.sent == 0, "keyed %d times, %d samples, %d to a link", out.keyings, out.tx_samples, out.sent);
		T_CASE("... and afterwards the links get their level again");
		hash_two();
		T_CHECK_MSG(strstr(out.said, "parrot off"), "said \"%s\"", out.said);
		rig_idle(&R, 200);
		rig_clear();
		rig_over(&R, buf, 3 * SEC);
		double d = talk_db(out.net, out.n_net);
		T_CHECK_MSG(fabs(d - (on ? -20 : -32)) < 3, "normaliser %d: %.1f dBFS", on, d);
		rig_stop(&R);
		T_CASE("the parrot's echo is transmitted as it came in");
	}
	T_CHECK_MSG(n[0] == n[1] && !memcmp(dac[0], dac[1], (size_t)n[0] * 2), "it is another signal with the normaliser on (peaks %d, %d)",
	            top_of(dac[0], n[0]), top_of(dac[1], n[1]));

	T_CASE("network to radio: the same samples with it and without");
	talker(buf, 3, 3 * SEC, -28);
	for (int on = 0; on < 2; on++) {
		up(true, on ? "" : "normalize = off\n");
		opus_chan_t *e = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
		n[on] = 0;
		for (int i = 0; i < 4 * 50; i++) {
			uint8_t pkt[512];
			if (i < 3 * 50) engine_on_net_audio(R.eng, pkt, opus_chan_encode(e, buf + i * PERIOD, PERIOD, pkt, sizeof pkt), 0);
			rig_period(&R, NULL);
			n[on] += rig_dac(&R, dac[on] + n[on], SEC * 12 - n[on]);
		}
		T_CHECK_MSG(out.keyings == 1 && out.tx_samples > 2 * SEC, "%d %d", out.keyings, out.tx_samples);
		opus_chan_free(e);
		rig_stop(&R);
	}
	T_CHECK(n[0] == n[1] && !memcmp(dac[0], dac[1], (size_t)n[0] * 2));
}

static void calibration(void)
{
	T_CASE("the calibration measures the receiver, and the normaliser hears nothing of it");
	cal_result_t r[2];
	uint32_t pk[2];
	memset(r, 0, sizeof r);
	for (int on = 0; on < 2; on++) {
		up(true, on ? "" : "normalize = off\n");
		T_CHECK(audio_cal_start(R.audio, 0, 30000));
		talker(buf, 2, 12 * SEC, -33);
		rig_over(&R, buf, 12 * SEC);
		T_CHECK(audio_cal_judge(R.audio, 0, &r[on]));
		T_CHECK_MSG(r[on].verdict == CAL_OK && out.n_mic == 0 && out.coded == 0, "%d, %d blocks", r[on].verdict, out.n_mic / PERIOD);
		audio_cal_stop(R.audio, 0);
		rig_idle(&R, 200);
		rig_clear();
		talker(buf, 1, 3 * SEC, -20);
		rig_over(&R, buf, 3 * SEC);
		pk[on] = out.pkts;
		if (on) T_CHECK_MSG(fabs(talk_db(out.mic + SETTLE, out.n_mic - SETTLE) + 20) < 2, "the over after it: %.1f", talk_db(out.mic + SETTLE, out.n_mic - SETTLE));
		rig_stop(&R);
	}
	T_CHECK_MSG(!memcmp(&r[0], &r[1], sizeof r[0]), "%.2f dB and %.2f", r[0].change_db, r[1].change_db);
	T_CHECK(pk[0] != pk[1]);
}

/* ---- two radios, other periods, and no room in the ring ---- */
static audio_t *bare(int radios, int rate, int period, bool gate)
{
	audio_layout_t l;
	config_t c;
	rig_defaults(&c);
	c.audio.sample_rate = rate;
	c.audio.period_frames = period;
	memset(&l, 0, sizeof l);
	l.n_radios = radios;
	l.channel[0] = AUDIO_CH_LEFT;
	l.channel[1] = AUDIO_CH_RIGHT;
	l.voice_gate = gate;
#ifndef T_NO_NORM
	l.normalize = true;
#endif
	audio_t *a = audio_new(&c.audio, &l);
	if (!a) { t_log_dump(); exit(2); }
	return a;
}
/* An over of both radios; what a listener to radio r hears into `to`. */
static int bare_over(audio_t *a, int r, const int16_t *left, const int16_t *right, int n, int rate, int period, int16_t *to)
{
	opus_chan_t *d = opus_chan_new(rate, 20000, 5, OPUS_APP_AUDIO);
	uint8_t p[AH_MAX_OPUS], g;
	int got = 0;
	for (int k = 0; k < 2; k++) audio_set_cos(a, k, true);
	for (int i = 0; i + period <= n; i += period) {
		rig_feed(a, left ? left + i : NULL, right ? right + i : NULL, period);
		for (int k = 0; k < 2; k++)
			for (int l; (l = audio_rx_pop(a, k, p, sizeof p, &g)) >= 0;)
				if (k == r) got += opus_chan_decode(d, p, l, to + got, period);
	}
	for (int k = 0; k < 2; k++) audio_set_cos(a, k, false);
	for (int i = 0; i < 10; i++) rig_feed(a, NULL, NULL, period);
	for (int k = 0; k < 2; k++) audio_rx_discard(a, k);
	opus_chan_free(d);
	return got;
}

static void two_radios(void)
{
	static int16_t l[SEC * 5], r[SEC * 5], both[SEC * 6], alone[SEC * 6];
	T_CASE("two radios: each has its own level");
	talker(l, 0, 5 * SEC, -42);
	talker(r, 3, 5 * SEC, -9);
	for (int k = 0; k < 2; k++) {
		audio_t *a = bare(2, RATE, PERIOD, true);
		int n = bare_over(a, k, l, r, 5 * SEC, RATE, PERIOD, both);
		audio_free(a);
		T_CHECK_MSG(n > 3 * SEC && fabs(talk_db(both + SEC, n - SEC) + 20) < 3, "radio %d: %.1f dBFS", k, talk_db(both + SEC, n - SEC));
		a = bare(2, RATE, PERIOD, true);
		int m = bare_over(a, k, k ? NULL : l, k ? r : NULL, 5 * SEC, RATE, PERIOD, alone);
		audio_free(a);
		T_CHECK_MSG(n == m && !memcmp(both, alone, (size_t)n * 2), "radio %d sounds otherwise when the other one is busy", k);
	}
}

static void periods(void)
{
	static int16_t in[SEC * 5 * 3], got[SEC * 6 * 3];
	T_CASE("other periods and 48 kHz");
	static const struct { int rate, period; } P[] = { { 16000, 160 }, { 16000, 640 }, { 16000, 960 }, { 48000, 960 }, { 48000, 480 }, { 48000, 1920 }, { 8000, 160 } };
	for (int i = 0; i < (int)(sizeof P / sizeof P[0]); i++)
		for (int weak = 0; weak < 2; weak++) {
			int n = P[i].rate * 5;
			talker(buf, 2, 5 * SEC, weak ? -38 : -12);
			for (int k = 0; k < n; k++) {
				double at = (double)k * SEC / P[i].rate;
				int j = (int)at;
				double f = at - j;
				in[k] = (int16_t)lrint(buf[j] * (1 - f) + (j + 1 < 5 * SEC ? buf[j + 1] : 0) * f);
			}
			audio_t *a = bare(1, P[i].rate, P[i].period, false);
			int m = bare_over(a, 0, in, NULL, n, P[i].rate, P[i].period, got);
			audio_free(a);
			double sum = 0, top = 0;                       /* talk_db() at this rate */
			int f = P[i].rate / 50, cnt = 0;
			for (int p = 0; p < 2; p++)
				for (int k = P[i].rate; k + f <= m; k += f) {
					double d = sig_rms_db(got + k, f), w = pow(10, d / 10);
					if (!p) top = fmax(top, w); else if (w > top / 63) { sum += w; cnt++; }
				}
			double d = cnt ? 10 * log10(sum / cnt) : -200;
			T_CHECK_MSG(fabs(d + 20) < 3, "%d Hz, periods of %d: %.0f dBFS came out at %.1f", P[i].rate, P[i].period, weak ? -38.0 : -12.0, d);
		}
	T_CASE("... and as fast: a second after a tone got 14 dB softer the gain has come up by 5 dB");
	for (int i = 0; i < (int)(sizeof P / sizeof P[0]); i++) {
		int n = P[i].rate * 3, tenth = P[i].rate / 10;
		for (int k = 0; k < n; k++) in[k] = (int16_t)lrint((k < 2 * P[i].rate ? 8230 : 1642) * sin(2 * M_PI * 1000 * k / P[i].rate));
		audio_t *a = bare(1, P[i].rate, P[i].period, false);
		int m = bare_over(a, 0, in, NULL, n, P[i].rate, P[i].period, got);
		audio_free(a);
		double d = sig_rms_db(got + n - 2 * tenth, tenth);      /* what the codec is late by is less than the rest */
		T_CHECK_MSG(m >= n && fabs(d + 26) < 1.2, "%d Hz, periods of %d: at %.1f dBFS", P[i].rate, P[i].period, d);
	}
}

void rig_capture_only(rig_t *r, const int16_t *pcm);
static void no_room(void)
{
	T_CASE("when nobody takes the blocks: as many are lost as before, and the next over is right");
	int left[2];
	for (int on = 0; on < 2; on++) {
		up(true, on ? "" : "normalize = off\n");
		talker(buf, 0, 8 * SEC, -36);
		rig_cos_level = true; rig_cos_edges = 1;
		rig_period(&R, buf);
		for (int i = PERIOD; i + PERIOD <= 8 * SEC; i += PERIOD) rig_capture_only(&R, buf + i);
		rig_clear();
		rig_period(&R, NULL);
		left[on] = out.coded;
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		rig_clear();
		rig_over(&R, buf, 4 * SEC);
		T_CHECK_MSG(out.n_mic > 3 * SEC && fabs(talk_db(out.mic + SEC, out.n_mic - SEC) - (on ? -20 : -36)) < 3, "%.1f", talk_db(out.mic + SEC, out.n_mic - SEC));
		rig_stop(&R);
	}
	T_CHECK_MSG(left[0] == left[1] && left[0] >= 16, "%d blocks were left, %d without", left[1], left[0]);
}

#ifndef T_NO_NORM
/* ---- the measurement alone ---- */
static double db_of(double v) { return 20 * log10(v); }

static void alone(void)
{
	static int16_t x[PERIOD * 400], y[PERIOD * 400];
	rxnorm_t q;

	T_CASE("the gain moves across a block, never with a step: down by 3 dB in 20 ms at most, up by a quarter");
	/* a tone on a direct voltage, which is not measured: so there is a sample to tell the gain from at any time */
	memset(x, 0, sizeof x);
	sig_tone(x, 100 * PERIOD, 1000, -38);
	sig_tone(x + 100 * PERIOD, 100 * PERIOD, 1000, -24);
	sig_tone(x + 200 * PERIOD, 200 * PERIOD, 1000, -38);
	for (int i = 0; i < PERIOD * 400; i++) x[i] = (int16_t)(x[i] + 4000);
	memcpy(y, x, sizeof y);
	rxnorm_init(&q, RATE, -28, 30);
	rxnorm_over(&q);
	double last = 0, step = 0, down = 0, up_ = 0, from = 0;
	for (int b = 0; b < 400; b++) {
		rxnorm_block(&q, y + b * PERIOD, PERIOD);
		if (b) { down = fmax(down, from - q.gain_db); up_ = fmax(up_, q.gain_db - from); }
		from = q.gain_db;
		for (int i = 0; i < PERIOD; i++) {
			double g = db_of((double)y[b * PERIOD + i] / x[b * PERIOD + i]);
			step = fmax(step, fabs(g - last));
			last = g;
		}
		T_CHECK_MSG(fabs(last - q.gain_db) < 0.01, "block %d ends at %.2f dB, it was to be %.2f", b, last, q.gain_db);
	}
	T_CHECK_MSG(step < 0.07, "%.3f dB from one sample to the next", step);
	T_CHECK_MSG(fabs(down - 3) < 0.001 && fabs(up_ - 0.25) < 0.001, "down %.3f, up %.3f", down, up_);
	T_CASE("an over begins at once where it belongs");      /* a tone's RMS is 3 dB below its peak, and the high-pass takes 0.5 */
	for (int k = 0; k < 3; k++) {
		static const int at[] = { -38, -12, -50 };      /* the last one's gain is nothing to it */
		memset(y, 0, sizeof y);
		rxnorm_block(&q, y, PERIOD);                    /* the high-pass remembers a millisecond */
		sig_tone(y, PERIOD, 1000, at[k]);
		rxnorm_over(&q);
		rxnorm_block(&q, y, PERIOD);
		T_CHECK_MSG(fabs(q.gain_db - (-28 - at[k] + 3.5)) < 0.1, "%.2f dB in the first block at %d dBFS", q.gain_db, at[k]);
	}

	T_CASE("until there is something to measure the gain stays where it was");
	memset(y, 0, sizeof y);
	sig_tone(y, 50 * PERIOD, 1000, -40);
	for (int b = 0; b < 50; b++) rxnorm_block(&q, y + b * PERIOD, PERIOD);
	memset(y, 0, sizeof y);
	sig_noise(y, 10 * PERIOD, -70);
	memcpy(x, y, sizeof y);
	rxnorm_over(&q);
	for (int b = 0; b < 10; b++) rxnorm_block(&q, y + b * PERIOD, PERIOD);
	T_CHECK_MSG(fabs(gain_at(x, y, 0, 10 * PERIOD) - 15.5) < 0.2, "%.2f dB", gain_at(x, y, 0, 10 * PERIOD));

	T_CASE("up to 0.70 of full scale a straight line, from there a bend that never gets to the end");
	static const int in[] = { 100, 10000, 22937, 22938, 26000, 30000, 32767, -22937, -30000, -32768 };
	static const int to[] = { 100, 10000, 22936, 22937, 25904, 28992, 30423, -22936, -28992, -30423 };
	rxnorm_init(&q, RATE, -3, 0);                                           /* a gain of 1, as nothing here is loud */
	memset(y, 0, sizeof y);
	for (int i = 0; i < 10; i++) y[20 + 30 * i] = (int16_t)in[i];
	rxnorm_block(&q, y, PERIOD);
	for (int i = 0; i < 10; i++) T_CHECK_MSG(abs(y[20 + 30 * i] - to[i]) <= 1, "%d became %d, not %d", in[i], y[20 + 30 * i], to[i]);

	T_CASE("shorter blocks move it by as much less");
	static const int part[] = { PERIOD / 2, PERIOD / 4, PERIOD / 10 };
	for (int k = 0; k < 3; k++) {
		double each = (double)part[k] / PERIOD;
		int half = PERIOD * 100;
		memset(y, 0, sizeof y);
		sig_tone(y, half, 1000, -40);
		sig_tone(y + half, half, 1000, -15);
		sig_tone(y + 2 * half, 2 * half, 1000, -28);
		rxnorm_init(&q, RATE, -20, 30);
		down = up_ = 0;
		double at[4] = { 0 };
		for (int s = 0; s + part[k] <= 4 * half; s += part[k]) {
			from = q.gain_db;
			rxnorm_block(&q, y + s, part[k]);
			if (s) { down = fmax(down, from - q.gain_db); up_ = fmax(up_, q.gain_db - from); }
			if (s < half + PERIOD * 3) at[0] = q.gain_db;   /* 60 ms after the louder one began */
			if (s < 3 * half) at[1] = q.gain_db;            /* 2 s after the softer one did     */
		}
		T_CHECK_MSG(fabs(down - 3 * each) < 0.01 && up_ <= 0.25 * each + 0.01, "blocks of %d: down %.2f, up %.3f", part[k], down, up_);
		T_CHECK_MSG(fabs(at[0] - 14.5) < 1.2 && fabs(at[1] - 9.8) < 0.5, "blocks of %d: %.1f dB, %.1f dB", part[k], at[0], at[1]);
	}

	T_CASE("the same whether the blocks come one by one or three at a time");
	for (int k = 2; k <= 3; k++) {
		static int16_t z[PERIOD * 400];
		rxnorm_t p;
		talker(x, 2, 396 * PERIOD, -33);
		memcpy(y, x, sizeof y); memcpy(z, x, sizeof z);
		rxnorm_init(&q, RATE, -20, 30); rxnorm_init(&p, RATE, -20, 30);
		for (int i = 0; i < 396; i++) rxnorm_block(&q, y + i * PERIOD, PERIOD);
		for (int i = 0; i < 396; i += k) rxnorm_block(&p, z + i * PERIOD, k * PERIOD);
		T_CHECK(!memcmp(y, z, 396 * PERIOD * 2));
	}

	T_CASE("nothing it is given breaks it");
	rxnorm_init(&q, RATE, -20, 30);
	for (int i = 0; i < PERIOD * 400; i++) x[i] = i / 8 % 2 ? 32767 : -32768;
	memcpy(y, x, sizeof y);
	rxnorm_block(&q, y, 0);
	rxnorm_block(&q, y, -5);
	T_CHECK(!memcmp(y, x, sizeof y));
	int at = 0, bad = 0;
	for (int n = 1; at + n <= PERIOD * 400; at += n, n = n % 977 + 13) rxnorm_block(&q, y + at, n);
	for (int i = 0; i < at; i++) if ((long)x[i] * y[i] < 0 || y[i] == -32768) bad++;
	T_EQ(bad, 0);
	T_CHECK_MSG(fabs(sig_rms_db(y + PERIOD * 200, PERIOD * 100) + 20) < 0.5, "%.2f", sig_rms_db(y + PERIOD * 200, PERIOD * 100));
	rxnorm_init(&q, RATE, -3, 40);                                           /* as hot as it can be set */
	memset(y, 0, sizeof y); sig_noise(y, PERIOD * 400, -30);
	memcpy(x, y, sizeof y);
	for (int i = 0; i < 400; i++) rxnorm_block(&q, y + i * PERIOD, PERIOD);
	bad = 0;
	for (int i = 0; i < PERIOD * 400; i++) if ((long)x[i] * y[i] < 0 || y[i] == -32768) bad++;
	T_EQ(bad, 0);
}

static _Atomic int race_stop;
static void *race_main(void *arg)
{
	audio_t *a = arg;
	float in, gain;
	for (int i = 0; i < 3000; i++) {
		audio_set_cos(a, 0, i % 5 != 0);
		audio_set_normalize(a, 0, i % 7 != 0);
		audio_rx_norm(a, 0, &in, &gain);
		uint8_t p[512], g;
		while (audio_rx_pop(a, 0, p, sizeof p, &g) >= 0) { }
		if (i % 100 == 0) t_msleep(1);
	}
	atomic_store(&race_stop, 1);
	return NULL;
}
static void race(void)
{
	T_CASE("main thread and audio thread at once");        /* for TSAN=1 */
	up(false, "");
	talker(buf, 0, 4 * SEC, -30);
	pthread_t t;
	pthread_create(&t, NULL, race_main, R.audio);
	for (int i = 0; !atomic_load(&race_stop); i = i + 2 * PERIOD > 4 * SEC ? 0 : i + PERIOD) rig_capture_only(&R, buf + i);
	pthread_join(t, NULL);
	T_CHECK(true);
	rig_stop(&R);
}

static void told(void)
{
	T_CASE("the log says what was done to an over, and only of those a link got");
	up(true, "");
	blank(); sig_noise(buf, 2 * SEC, -50);
	t_log_reset();
	rig_over(&R, buf, 2 * SEC);
	T_EQ(t_log_count("rx: speech"), 0);
	talker(buf, 1, 4 * SEC, -35);
	rig_over(&R, buf, 4 * SEC);
	T_EQ(t_log_count("rx: speech at -"), 1);
	T_EQ(t_log_count("normalised by +"), 1);
	float in = 0, gain = 0;
	T_CHECK(audio_rx_norm(R.audio, 0, &in, &gain));
	T_CHECK_MSG(in > -45 && in < -33 && fabsf(in + gain + 20) < 5, "%.1f dBFS, %+.1f dB", (double)in, (double)gain);
	T_CHECK(!audio_rx_norm(R.audio, 1, &in, &gain) && !audio_rx_norm(R.audio, -1, &in, &gain));
	talker(buf, 1, 4 * SEC, -10);
	t_log_reset();
	rig_over(&R, buf, 4 * SEC);
	T_EQ(t_log_count("normalised by -"), 1);
	T_CHECK(audio_rx_norm(R.audio, 0, &in, &gain));
	T_CHECK_MSG(in > -20 && in < -8 && fabsf(in + gain + 20) < 5, "the next one: %.1f dBFS, %+.1f dB", (double)in, (double)gain);
	rig_stop(&R);
	up(true, "normalize = off\n");
	t_log_reset();
	rig_over(&R, buf, 4 * SEC);
	T_EQ(t_log_count("rx: speech"), 0);
	rig_stop(&R);
}
#endif

int main(void)
{
	equally_loud();
	behind_the_filter();
	every_link();
	one_after_the_other();
	settings();
	the_rest_is_as_it_was();
	no_voice();
	pauses_and_tones();
	beginnings_and_ends();
	goes_on_the_air();
	calibration();
	two_radios();
	periods();
	no_room();
#ifndef T_NO_NORM
	alone();
	told();
	race();
#endif
	return t_done("norm");
}
