/* norm_parity.c — is it TailChaser's? What reaches the encoder here, sample by sample, against what the
 * receive normaliser of a TailChaser checkout makes of the same audio: `make norm-parity TAILCHASER=...`.
 * Its src/audioproc.c is compiled where it is, under its own licence; nothing of it is in this repository.
 *
 * The whole path is run twice. With `normalize = off` the encoder gets what the other one is given (a new
 * over begins where the over's number changes); with it on, the encoder must get what the other one gives. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "rxnorm.h"
#include TAILCHASER_AUDIOPROC

#include <math.h>

/* Where the compiler may fuse a multiplication with an addition, or the C library has another powf(), two
 * programs that do the same can be a bit apart. On x86-64 they are not. */
#ifdef __x86_64__
#define T_PARITY_MAY_DIFFER 0           /* samples of a thousand */
#define T_PARITY_BY         0
#define T_PARITY_DB         0.0f
#else
#define T_PARITY_MAY_DIFFER 1
#define T_PARITY_BY         1
#define T_PARITY_DB         1e-4f
#endif

#define SEC RATE
static const char *const CLIP[] = {
	"cmu_us_slt_arctic_a0002.wav", "cmu_us_clb_arctic_a0003.wav",
	"cmu_us_bdl_arctic_a0005.wav", "cmu_us_rms_arctic_a0009.wav",
};
static int16_t buf[SEC * 50], want[SEC * 60];
static uint8_t gen[SEC * 60 / PERIOD];
static long compared, wrong, furthest, bent, up_, down_;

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
static void talker(int16_t *to, int which, int n, double at)
{
	int16_t *w;
	int len = sig_wav(CLIP[which], &w);
	double g = pow(10, (at - talk_db(w, len)) / 20);
	for (int i = 0; i < n; i++) to[i] = (int16_t)lrint(fmax(-32768, fmin(32767, to[i] + w[i % len] * g)));
	free(w);
}

static void count(const int16_t *raw, const int16_t *ours, const int16_t *theirs, int n)
{
	for (int i = 0; i < n; i++) {
		long d = labs((long)ours[i] - theirs[i]);
		if (d) wrong++;
		if (d > furthest) furthest = d;
		if (abs(theirs[i]) > 22938) bent++;
		if (abs(theirs[i]) > abs(raw[i])) up_++;
		if (abs(theirs[i]) < abs(raw[i])) down_++;
	}
	compared += n;
}

/* One over of n samples (the squelch opens at each `open[]`, and closes 300 ms before the next). */
static int run(const char *conf, bool gate, int n, const int *open, int overs)
{
	rig_t r = {0};
	rig_audio_conf = conf;
	rig_defaults(&r.cfg);
	rig_audio_conf = "";
	r.gate = gate;
	r.norm = true;
	rig_start(&r, NULL, NULL);
	rig_idle(&r, 400);
	rig_clear();
	for (int o = 0; o < overs; o++) {
		int end = o + 1 < overs ? open[o + 1] - 15 * PERIOD : n;
		rig_squelch(&r, true);
		rig_play(&r, buf + open[o], end - open[o]);
		rig_squelch(&r, false);
		rig_idle(&r, 300);
	}
	rig_idle(&r, 1000);
	rig_stop(&r);
	return out.n_mic;
}
static void path(const char *what, bool gate, float target, float most, int n, const int *open, int overs)
{
	static int16_t raw[SEC * 60];
	char conf[160];
	int m = run("normalize = off\n", gate, n, open, overs);
	memcpy(raw, out.mic, (size_t)m * 2);
	memcpy(want, raw, (size_t)m * 2);
	memcpy(gen, out.gen, sizeof gen);

	agc_params_t p;
	agc_t t;
	agc_default_params(&p);
	p.target_db = target;
	p.max_gain_db = most;
	agc_init(&t, &p);
	int began = 0;
	for (int b = 0; b < m / PERIOD; b++) {
		if (b == 0 || gen[b] != gen[b - 1]) { agc_begin_over(&t); began++; }
		agc_process(&t, want + b * PERIOD, PERIOD);
	}
	snprintf(conf, sizeof conf, "normalize_target_db = %g\nnormalize_max_gain_db = %g\n", (double)target, (double)most);
	int k = run(conf, gate, n, open, overs);
	T_CASE(what);
	T_EQ(k, m);
	T_CHECK_MSG(!memcmp(gen, out.gen, (size_t)(m / PERIOD)), "gate %d: the overs begin elsewhere", gate);
	T_CHECK_MSG(m > SEC / 2 && began >= 1, "gate %d: %d samples, %d overs", gate, m, began);
	long before = wrong;
	count(raw, out.mic, want, m);
	T_CHECK_MSG(wrong - before <= T_PARITY_MAY_DIFFER * (long)m / 1000 && furthest <= T_PARITY_BY, "gate %d: %ld of %d samples differ, by %ld at most", gate, wrong - before, m, furthest);
}

static void whole_path(void)
{
	static const int one[] = { 0 };
	for (int gate = 0; gate < 2; gate++) {
		for (int c = 0; c < 4; c++)
			for (int at = -45; at <= -5; at += 8) {
				memset(buf, 0, sizeof buf);
				talker(buf, c, 6 * SEC, at);
				path("a voice", gate, -20, 30, 6 * SEC, one, 1);
			}
		static const struct { float target, most; } set[] = { { -20, 0 }, { -20, 6 }, { -20, 40 }, { -40, 30 }, { -26.5f, 12.5f }, { -3, 40 } };
		for (int i = 0; i < 6; i++) {
			memset(buf, 0, sizeof buf);
			talker(buf, i % 4, 5 * SEC, -33);
			path("other settings", gate, set[i].target, set[i].most, 5 * SEC, one, 1);
		}
		static const int hiss[] = { -75, -66, -64, -58, -50, -40 };
		for (int i = 0; i < 6; i++) {
			memset(buf, 0, sizeof buf);
			talker(buf + SEC, i % 4, 4 * SEC, -28);
			sig_noise(buf, 6 * SEC, hiss[i]);
			path("behind a carrier that hisses", gate, -20, 30, 6 * SEC, one, 1);
		}
		memset(buf, 0, sizeof buf);
		talker(buf, 0, 8 * SEC, -24);
		sig_tone(buf, 8 * SEC, 88.5, -30);
		sig_tone(buf, 8 * SEC, 50, -34);
		path("with CTCSS and hum", gate, -20, 30, 8 * SEC, one, 1);

		memset(buf, 0, sizeof buf);
		for (int i = 0; i < 8 * SEC; i += SEC) talker(buf + i, i / SEC % 4, SEC * 3 / 4, i / SEC % 2 ? -42 : -4);
		path("each word at another level", gate, -20, 30, 8 * SEC, one, 1);

		memset(buf, 0, sizeof buf);
		talker(buf, 1, 8 * SEC, -22);
		for (int i = 0; i < 8; i++) sig_dtmf(buf + SEC * 5 / 2 + i * SEC / 5, SEC / 10, "147*2580"[i], -12);
		path("with digits in it", gate, -20, 30, 8 * SEC, one, 1);

		static const int open[] = { 0, 3 * SEC, 6 * SEC, 8 * SEC, 10 * SEC, 11 * SEC, 14 * SEC, 20 * SEC, 22 * SEC };
		memset(buf, 0, sizeof buf);
		static const int at[] = { -35, -8, -44, -30, -12, -25, -50, -3, -20 };
		for (int i = 0; i < 9; i++) talker(buf + open[i], i % 4, (i < 8 ? open[i + 1] : 26 * SEC) - open[i], at[i]);
		sig_noise(buf, 26 * SEC, -62);
		for (int i = 1; i < 9; i++) sig_fm_noise(buf + open[i] - 20 * PERIOD, 5 * PERIOD, -10);      /* what the squelch closes on */
		path("nine overs, one after the other", gate, -20, 30, 26 * SEC, open, 9);
	}
}

/* Blocks no radio gives, straight into both; the state after each block, too. */
static uint32_t rnd_s = 1;
static double rnd(void) { rnd_s = rnd_s * 1664525u + 1013904223u; return (rnd_s >> 8) / 16777216.0; }
static void anything(void)
{
	long before = wrong, moved = 0;
	T_CASE("anything at all");
	for (int round = 0; round < 400; round++) {
		agc_params_t p;
		agc_t t;
		rxnorm_t q;
		agc_default_params(&p);
		p.target_db = (float)(-40 + rnd() * 37);
		p.max_gain_db = (float)(rnd() * 40);
		agc_init(&t, &p);
		rxnorm_init(&q, RATE, p.target_db, p.max_gain_db);
		double amp = 0, f = 0;
		for (int b = 0; b < 300; b++) {
			int16_t raw[PERIOD], a[PERIOD], o[PERIOD];
			if (rnd() < 0.1) amp = pow(10, -4.5 + rnd() * 5), f = rnd() * 0.4;
			if (rnd() < 0.03) { agc_begin_over(&t); rxnorm_over(&q); }
			for (int i = 0; i < PERIOD; i++) raw[i] = (int16_t)fmax(-32768, fmin(32767, 32768 * amp * (f < 0.1 ? 2 * rnd() - 1 : sin(6.2831853 * f * i) + 0.2 * rnd())));
			memcpy(a, raw, sizeof a); memcpy(o, raw, sizeof o);
			agc_process(&t, a, PERIOD);
			rxnorm_block(&q, o, PERIOD);
			count(raw, o, a, PERIOD);
			if (fabsf(t.gain_db - q.gain_db) > T_PARITY_DB || (t.have_level && fabsf(t.level_db - q.level_db) > T_PARITY_DB) || t.measured != q.n_sum) moved++;
		}
		float in, gain;
		if (rxnorm_told(&q, &in, &gain) != (t.measured > 0)) moved++;
		else if (t.measured && (fabs(in - t.sum_in_db / t.measured) > 2 * T_PARITY_DB + 1e-5 || fabs(gain - t.sum_gain_db / t.measured) > 2 * T_PARITY_DB + 1e-5)) moved++;
	}
	T_EQ(moved, 0);
	T_CHECK_MSG(wrong - before <= T_PARITY_MAY_DIFFER * 400L * 300 * PERIOD / 1000 && furthest <= T_PARITY_BY, "%ld samples differ, by %ld at most", wrong - before, furthest);
}

int main(void)
{
	agc_params_t p;
	config_t c;
	T_CASE("the same defaults");
	agc_default_params(&p);
	config_defaults(&c);
	T_CHECK(p.enabled == c.audio.normalize && p.target_db == c.audio.normalize_target_db && p.max_gain_db == c.audio.normalize_max_gain_db);
	T_EQ(p.sample_rate, c.audio.sample_rate);
	anything();
	whole_path();
	T_CASE("the comparison is one: there was something to do");
	T_CHECK(compared > 10000000 && bent > 10000 && up_ > 1000000 && down_ > 1000000);
	printf("norm-parity: %ld samples compared (%ld turned up, %ld down, %ld bent): %ld differ, by %ld at most\n", compared, up_, down_, bent, wrong, furthest);
	return t_done("norm-parity");
}
