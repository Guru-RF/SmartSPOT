/* test_gate.c — what of the analog receiver gets to a network, and from where in
 * an over: the production path from the sound card's samples to the link, fed with
 * made-up noise, carriers, tones and digits, and with recorded speech (speech/).
 *
 * The baseline run (make gate-red) is the same program on the source as it was
 * before the voice gate. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "dtmf.h"
#include "opus_codec.h"

#include <math.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/stat.h>

#define SEC RATE
static const char *const CLIP[] = {
	"cmu_us_slt_arctic_a0002.wav", "cmu_us_clb_arctic_a0003.wav",
	"cmu_us_bdl_arctic_a0005.wav", "cmu_us_rms_arctic_a0009.wav",
};
#define CLIPS ((int)(sizeof CLIP / sizeof CLIP[0]))

static int16_t buf[SEC * 40];
static rig_t R;

static void up(void)
{
	rig_defaults(&R.cfg);
	R.gate = true;
	rig_start(&R, NULL, NULL);
	rig_idle(&R, 400);
	rig_clear();
}
static void blank(void) { memset(buf, 0, sizeof buf); }

/* buf[0..n] as one over: nothing of it may get out. */
static void shut(const char *what, int n)
{
	rig_clear();
	rig_over(&R, buf, n);
	T_CHECK_MSG(out.sent == 0 && out.stops == 0, "%s: %d frames went to the network", what, out.sent);
}

static void no_voice(void)
{
	T_CASE("no voice, no talk spurt");
	up();
	blank(); shut("digital silence", 10 * SEC);
	blank(); sig_noise(buf, 10 * SEC, -62); shut("quiet carrier", 10 * SEC);
	blank(); shut("brief press, dead", SEC / 5);
	blank(); sig_noise(buf, SEC, -55); sig_fm_noise(buf, SEC / 25, -10);
	sig_fm_noise(buf + SEC * 24 / 25, SEC / 25, -10); shut("brief press with squelch bursts", SEC);
	blank(); sig_fm_noise(buf, 10 * SEC, -12); shut("open squelch noise", 10 * SEC);
	blank(); sig_noise(buf, 10 * SEC, -20); shut("white noise", 10 * SEC);
	blank(); sig_noise(buf, 12 * SEC, -10); sig_ramp(buf, 12 * SEC, -50, 0); shut("rising noise", 12 * SEC);
	blank(); sig_fm_noise(buf, 12 * SEC, -8); sig_ramp(buf, 12 * SEC, 0, -50); shut("falling noise (a fading carrier)", 12 * SEC);
	blank();
	for (int i = 0; i < 10; i++) sig_fm_noise(buf + i * SEC, SEC / 6, -10);
	shut("noise bursts", 10 * SEC);
	blank();
	for (int h = 1; h < 12; h++) sig_tone(buf, 10 * SEC, 50.0 * h, -18 - 2 * h);
	sig_noise(buf, 10 * SEC, -50); shut("mains hum", 10 * SEC);
	blank();
	for (int h = 1; h < 6; h++) sig_tone(buf, 10 * SEC, 88.5 * h, -14 - 8 * h);
	sig_noise(buf, 10 * SEC, -50); shut("CTCSS with harmonics", 10 * SEC);
	static const double hz[] = { 400, 1000, 1750, 2175 };
	for (int i = 0; i < 4; i++) {
		blank(); sig_tone(buf, 8 * SEC, hz[i], -12); sig_noise(buf, 8 * SEC, -45);
		shut("tone", 8 * SEC);
		blank(); sig_tone(buf, 8 * SEC, hz[i], -16); sig_noise(buf, 8 * SEC, -22);
		shut("tone in noise", 8 * SEC);
	}
	rig_stop(&R);
}

static int row(const char *digits, int on_ms, int off_ms, double db, double noise)
{
	int at = SEC * 3 / 10;
	blank();
	for (const char *d = digits; *d; d++) {
		sig_dtmf(buf + at, on_ms * RATE / 1000, *d, db);
		at += (on_ms + off_ms) * RATE / 1000;
	}
	at += SEC / 5;
	at -= at % PERIOD;
	sig_noise(buf, at, noise);
	return at;
}

static void digits(void)
{
	static const char *const ROW[] = { "1", "0", "#", "D", "123", "*21#", "1234567890", "5555", "*0#", "**#", "ABCD", "#02#", "147*2580369#" };
	static const struct { int on, off; double db, noise; } WAY[] = {
		{ 120, 80, -12, -60 }, { 60, 60, -12, -60 }, { 300, 40, -9, -60 }, { 100, 100, -18, -38 }, { 80, 200, -24, -60 },
	};
	T_CASE("DTMF alone opens nothing, and works");
	for (int w = 0; w < 5; w++)
		for (int i = 0; i < (int)(sizeof ROW / sizeof ROW[0]); i++) {
			up();       /* a command of the row before must not speak into this one */
			int n = row(ROW[i], WAY[w].on, WAY[w].off, WAY[w].db, WAY[w].noise);
			rig_over(&R, buf, n);
			T_CHECK_MSG(out.sent == 0, "%s (way %d): %d frames went to the network", ROW[i], w, out.sent);
			T_CHECK_MSG(!strcmp(out.digits, ROW[i]), "%s (way %d): decoded \"%s\"", ROW[i], w, out.digits);
			rig_stop(&R);
		}
	T_CASE("a command in an over without a voice is carried out");
	up();
	rig_over(&R, buf, row("*291#", 120, 80, -12, -60));
	T_EQ(engine_cur_link(R.eng), 1);
	T_EQ(engine_cur_tg(R.eng), 91);
	T_EQ(out.sent, 0);
	rig_stop(&R);
	T_CASE("digits held for long, one after another, in one over");
	up();
	blank();
	for (int i = 0; i < 12; i++) sig_dtmf(buf + i * SEC, SEC * 9 / 10, "1234567890*#"[i], -12);
	shut("long digits", 12 * SEC);
	rig_stop(&R);
}

/* Where the audio of `n` samples begins and ends (above db). */
static void edges(const int16_t *p, int n, double db, int *from, int *to)
{
	*from = -1; *to = -1;
	for (int i = 0; i + 160 <= n; i += 160)
		if (sig_rms_db(p + i, 160) > db) { if (*from < 0) *from = i; *to = i + 160; }
}

static void speech(void)
{
	T_CASE("a voice goes out, all of it");
	up();
	for (int lead = 0; lead < 3; lead++)
		for (int c = 0; c < CLIPS; c++)
			for (int weak = 0; weak < 3; weak++) {
				int16_t *w;
				int n = sig_wav(CLIP[c], &w), at = lead * SEC / 4, total;
				blank();
				memcpy(buf + at, w, (size_t)n * 2);
				free(w);
				total = (at + n) / PERIOD * PERIOD;
				double lvl = sig_rms_db(buf + at, n);
				sig_gain(buf, total, (weak == 1 ? -38 : -22) - lvl);    /* weak: hardly deviated */
				if (weak == 2) sig_noise(buf, total, -34);              /* 12 dB over the noise  */
				rig_clear();
				rig_over(&R, buf, total);
				int f0, t0, f1, t1;
				double floor_ = weak == 1 ? -55 : weak == 2 ? -29 : -42;
				edges(buf, total, floor_, &f0, &t0);
				edges(out.net, out.n_net, floor_, &f1, &t1);
				T_CHECK_MSG(out.sent > 0 && f1 >= 0, "%s lead %d kind %d: nothing went out", CLIP[c], lead, weak);
				if (f1 < 0) continue;
				/* as long as it was: no syllable is missing at either end (40 ms for the codec) */
				T_CHECK_MSG(abs((t1 - f1) - (t0 - f0)) <= SEC * 40 / 1000, "%s lead %d kind %d: %d ms came out as %d ms (%d frames of %d)", CLIP[c],
					    lead, weak, (t0 - f0) * 1000 / RATE, (t1 - f1) * 1000 / RATE, out.sent, total / PERIOD);
				T_CHECK_MSG(fabs(sig_rms_db(out.net + f1, t1 - f1) - sig_rms_db(buf + f0, t0 - f0)) < 2.0, "%s: level %f, was %f",
					    CLIP[c], sig_rms_db(out.net + f1, t1 - f1), sig_rms_db(buf + f0, t0 - f0));
				T_EQ(out.stops, 1);
			}
	rig_stop(&R);
}

static int one(int16_t *p, int c)
{
	int16_t *w;
	int n = sig_wav(CLIP[c], &w) / PERIOD * PERIOD;
	memcpy(p, w, (size_t)n * 2);
	free(w);
	return n;
}

static void late_voice(void)
{
	T_CASE("a long dead carrier before the voice stays here");
	up();
	blank();
	int lead = 6 * SEC, n = lead + one(buf + lead, 0);
	sig_noise(buf, n, -62);
	rig_clear();
	rig_over(&R, buf, n);
	int most = (n - lead) / PERIOD + 1000 / 20 + 10;
	T_CHECK_MSG(out.sent > 0 && out.sent <= most, "%d frames, at most %d", out.sent, most);
	T_CASE("a pause in the over does not close it");
	blank();
	n = one(buf, 1);
	int n2 = n + 5 * SEC;
	n2 += one(buf + n2, 2);
	rig_clear();
	rig_over(&R, buf, n2);
	T_CHECK_MSG(out.sent > n2 / PERIOD * 95 / 100, "%d of %d frames", out.sent, n2 / PERIOD);
	T_EQ(out.stops, 1);
	rig_stop(&R);
}

static void every_over_anew(void)
{
	T_CASE("the verdict ends with the carrier");
	up();
	blank();
	int n = one(buf, 0);
	rig_clear();
	rig_over(&R, buf, n);
	T_CHECK(out.sent > 0);
	blank(); sig_noise(buf, 5 * SEC, -20);
	shut("noise after an over with a voice", 5 * SEC);
	blank(); sig_tone(buf, 5 * SEC, 1000, -12);
	shut("tone after an over with a voice", 5 * SEC);

	T_CASE("nothing of the over before comes out of the next");
	blank();
	sig_tone(buf, SEC / 2, 700, -10);           /* kept, never sent */
	rig_squelch(&R, true); rig_play(&R, buf, SEC / 2); rig_squelch(&R, false);
	rig_period(&R, NULL);                       /* opened again at once */
	blank();
	n = one(buf, 1);
	rig_clear();
	rig_over(&R, buf, n);
	T_CHECK(out.sent > 0);
	int f, t;
	edges(out.net, out.n_net, -30, &f, &t);
	dtmf_t d; (void)d;
	double s = 0, c = 0;                        /* 700 Hz in the first 200 ms */
	for (int i = 0; i < SEC / 5 && i < out.n_net; i++) { s += out.net[i] * sin(2 * M_PI * 700 * i / RATE); c += out.net[i] * cos(2 * M_PI * 700 * i / RATE); }
	T_CHECK_MSG(sqrt(s * s + c * c) / (SEC / 5) < 300, "the tone is in it: %f", sqrt(s * s + c * c) / (SEC / 5));

	T_CASE("a carrier that blinks is a new one");
	blank();
	n = one(buf, 2);
	rig_clear();
	rig_squelch(&R, true);
	rig_play(&R, buf, n);
	T_CHECK(out.sent > 0);
	rig_squelch_blink(&R);                      /* faster than the main loop looks */
	rig_idle(&R, 100);
	int was = out.sent;
	blank(); sig_noise(buf, 5 * SEC, -20);
	rig_play(&R, buf, 5 * SEC);
	T_CHECK_MSG(out.sent == was, "%d frames of noise after a blink", out.sent - was);
	rig_squelch(&R, false);
	rig_idle(&R, 1000);
	rig_stop(&R);
}

static void many_silent(void)
{
	T_CASE("a voice after any number of silent openings");
	up();
	static int16_t clip[SEC * 6];
	int n = one(clip, 2);
	rig_over(&R, clip, n);
	for (int k = 0; k < 600; k++) {             /* the generation is one byte */
		rig_squelch(&R, true); rig_idle(&R, 40); rig_squelch(&R, false); rig_idle(&R, 160);
		if (k == 254 || k == 255 || k == 256 || k == 511 || k == 599) {
			rig_clear();
			rig_over(&R, clip, n);
			T_CHECK_MSG(out.sent > n / PERIOD / 2, "after %d silent openings: %d frames", k + 1, out.sent);
		}
	}
	rig_stop(&R);
}

static void mixed(void)
{
	T_CASE("digits inside an over with a voice are decoded and not heard");
	static const char *const ROW[] = { "5", "258", "0" };
	for (int i = 0; i < 3; i++) {
		up();
		blank();
		int n = one(buf, 0), at = n;
		for (const char *d = ROW[i]; *d; d++) { sig_dtmf(buf + at, SEC / 8, *d, -10); at += SEC / 5; }
		at += one(buf + at, 1);
		at = at / PERIOD * PERIOD;
		rig_clear();
		rig_over(&R, buf, at);
		T_CHECK_MSG(!strcmp(out.digits, ROW[i]), "decoded \"%s\", want \"%s\"", out.digits, ROW[i]);
		T_CHECK(out.sent > 0);
		/* is there a digit in what went out: by the decoder, and by the sum of both tones */
		dtmf_t d;
		int tones = 0;
		dtmf_init(&d, RATE);
		for (int k = 0; k + PERIOD <= out.n_net; k += PERIOD) {
			bool t = false;
			if (dtmf_process(&d, out.net + k, PERIOD, &t)) tones++;
		}
		T_CHECK_MSG(tones == 0, "%d digits went to the network", tones);
		rig_stop(&R);
	}
	T_CASE("digits first, then a voice: only the voice goes out");
	up();
	int at = row("58", 120, 80, -10, -60);
	int from = at;
	at += one(buf + at, 3);
	rig_clear();
	rig_over(&R, buf, at);
	T_CHECK(out.sent > 0);
	T_CHECK_MSG(out.sent <= (at - from) / PERIOD + 50, "%d frames for a voice of %d", out.sent, (at - from) / PERIOD);
	double loud = 0;
	for (int k = 0; k + PERIOD <= out.n_net && k < (at - from); k += PERIOD) {
		dtmf_t d; bool t = false;
		dtmf_init(&d, RATE);
		dtmf_process(&d, out.net + k, PERIOD, &t);
		loud += t;
	}
	T_CHECK_MSG(loud <= 1, "%g blocks with a digit went out", loud);
	rig_stop(&R);
}

static void around(void)
{
	T_CASE("a continuous receiver waits for the carrier too");
	rig_defaults(&R.cfg);
	R.gate = true;
	R.cfg.radios[0].rx_gate = RX_GATE_CONTINUOUS;
	rig_start(&R, NULL, NULL);
	blank();
	int n = one(buf, 0);
	rig_play(&R, buf, n);                       /* squelch closed */
	T_EQ(out.sent, 0);
	rig_over(&R, buf, n);
	T_CHECK(out.sent > 0);
	rig_stop(&R);

	T_CASE("a squelch that moves while we transmit does not keep the verdict");
	up();
	blank();
	n = one(buf, 0);
	rig_squelch(&R, true);
	rig_play(&R, buf, n);
	T_CHECK(out.sent > 0);
	radio_ptt(R.mgr, 0, true);
	rig_period(&R, NULL);
	rig_squelch(&R, false);                     /* while the receiver is muted */
	rig_period(&R, NULL);
	rig_squelch(&R, true);
	radio_ptt(R.mgr, 0, false);
	rig_idle(&R, 200);
	rig_clear();
	blank(); sig_noise(buf, 4 * SEC, -20);
	rig_play(&R, buf, 4 * SEC);
	T_EQ(out.sent, 0);
	rig_squelch(&R, false);
	rig_idle(&R, 1000);
	rig_stop(&R);

#ifndef T_BASELINE
	T_CASE("voice_gate = off is the old path");
	rig_defaults(&R.cfg);
	R.gate = false;
	rig_start(&R, NULL, NULL);
	blank(); sig_noise(buf, 2 * SEC, -30);
	rig_clear();
	rig_over(&R, buf, 2 * SEC);
	T_CHECK_MSG(out.sent >= 2 * 50, "%d frames", out.sent);
	rig_stop(&R);
	T_CASE("a gate that cannot work is not left out quietly");
	audio_layout_t l;
	memset(&l, 0, sizeof l);
	l.n_radios = 1;
	l.channel[0] = AUDIO_CH_LEFT;
	l.voice_gate = true;
	audio_config_t ac = R.cfg.audio;
	ac.sample_rate = 12000;
	ac.period_frames = 240;
	t_log_reset();
	T_CHECK(audio_new(&ac, &l) == NULL);
	T_EQ(t_log_count("voice gate cannot work"), 1);
#endif
}

/* The network's audio to the transmitter: not touched by any of this. */
static void to_the_radio(void)
{
	T_CASE("network to radio is as it was");
	up();
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, 2049);
	int16_t tone[PERIOD];
	uint8_t pkt[512];
	rig_clear();
	for (int i = 0; i < 100; i++) {             /* a steady tone: no voice, and it is to be heard */
		for (int k = 0; k < PERIOD; k++) tone[k] = (int16_t)(8000 * sin(2 * M_PI * 1000 * (i * PERIOD + k) / RATE));
		int n = opus_chan_encode(enc, tone, PERIOD, pkt, sizeof pkt);
		engine_on_net_audio(R.eng, pkt, n, 0);
		rig_period(&R, NULL);
	}
	T_EQ(out.keyings, 1);
	T_CHECK_MSG(out.tx_peak > 6000 && out.tx_samples > 60 * PERIOD, "peak %d, %d samples", out.tx_peak, out.tx_samples);
	rig_idle(&R, 3000);
	T_CHECK(!out.keyed);
	opus_chan_free(enc);
	rig_stop(&R);
}

#ifndef T_BASELINE
static _Atomic int race_stop;
static void *race_main(void *arg)
{
	audio_t *a = arg;
	audio_level_t l;
	for (int i = 0; i < 3000; i++) {
		audio_set_cos(a, 0, i % 3 != 0);
		audio_set_ptt(a, 0, i % 17 == 0);
		audio_level_enable(a, 0, i % 5 != 0);
		audio_level_take(a, 0, &l);
		uint8_t p[512], g;
		while (audio_rx_pop(a, 0, p, sizeof p, &g) >= 0) { }
		if (i % 100 == 0) t_msleep(1);
	}
	atomic_store(&race_stop, 1);
	return NULL;
}
void rig_capture_only(rig_t *r, const int16_t *pcm);
static void race(void)
{
	T_CASE("main thread and audio thread at once");        /* for TSAN=1 */
	up();
	blank();
	int n = one(buf, 0), i = 0;
	pthread_t t;
	pthread_create(&t, NULL, race_main, R.audio);
	while (!atomic_load(&race_stop)) { rig_capture_only(&R, buf + i); i += PERIOD; if (i + PERIOD > n) i = 0; }
	pthread_join(t, NULL);
	T_CHECK(true);
	rig_stop(&R);
}
#endif

int main(void)
{
	no_voice();
	digits();
	speech();
	late_voice();
	every_over_anew();
	many_silent();
	mixed();
	around();
	to_the_radio();
#ifndef T_BASELINE
	race();
#endif
	return t_done("gate");
}
