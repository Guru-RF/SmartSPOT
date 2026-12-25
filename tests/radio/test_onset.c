/* test_onset.c — the first moment of an over. The receiver's audio can begin a little before the squelch line says
 * "open", or before the main thread has passed that on to the audio thread, which looks at it once a period (20 ms):
 * then the beginning of the first word comes in while, for the audio thread, there is no over yet. Before, all of
 * that was dropped where it came in (audio.c, process_capture(): nothing is kept while the squelch is closed), and
 * the network got the word without its first 20 to 80 ms: a soft first sound, an /h/ or an /f/, was gone.
 *
 * Now the sound that ran up to the over, at most the last 60 ms of it, goes into the voice gate once, ahead of
 * the over's first block, and out with the over only when a voice is heard in it. A word whose squelch line came up to
 * 60 ms late is coded and sent exactly as if the line had been on time: the same samples to the encoder, the same
 * packets, the same audio at the link. Nothing else changes: an over whose line is on time is coded as before; noise,
 * a word with no over to it, and DTMF digits stay off the network; nothing of the over before, nor of what came before
 * a transmission, a calibration or another channel, nor of what came in while a calibration ran, comes with it; the
 * time to the network is the same; the PTT line is not touched. What the receiver never gave (a module that keeps its
 * audio off until its own squelch opens) is not made up, and more than 60 ms before the line stays lost.
 *
 * The real audio.c, voicegate.c, rxnorm.c, engine.c, radio.c, dtmf.c and Opus on rig.c; the links decode what they get.
 * Recorded speech (speech/), time is the rig's. On the earlier source (make onset-red) the checks fail, not the compiler. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "dtmf.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define SEC     RATE
#define BACK    3                       /* 60 ms in periods of 20 ms: as much as is kept from before the line */
#define WORD_S  (SEC * 5 / 2)           /* how much of each recording is said */
#define MAXB    (WORD_S / PERIOD + 64)

static const struct { const char *file, *what; } WORD[] = {
	{ "cmu_us_rms_arctic_a0009.wav", "\"He turned sharply\", a soft /h/ first" },
	{ "cmu_us_clb_arctic_a0003.wav", "\"For the twentieth time\", an /f/ first" },
};
#define WORDS ((int)(sizeof WORD / sizeof WORD[0]))
static int16_t word[WORDS][WORD_S];

static rig_t R;
static int16_t stream[MAXB * PERIOD];
static int     n_blocks;

/* What came out of one run, for comparing two. */
typedef struct {
	int      coded, sent, n_mic, n_net, keyings;
	uint32_t pkts;
	uint8_t  gen0;
	bool     one_gen;
	int16_t *mic, *net;
	uint64_t to_link_ms;                /* from the squelch line to the first frame at a link */
	char     digits[64];
} took_t;

static void up(bool norm)
{
	rig_defaults(&R.cfg);
	R.gate = true;
	R.norm = norm;
	rig_start(&R, NULL, NULL);
	rig_idle(&R, 400);
	rig_clear();
}

/* the power of a block without its offset, in dBFS */
static double block_db(const int16_t *p, int n)
{
	double s = 0.0, q = 0.0;
	for (int i = 0; i < n; i++) { s += p[i]; q += (double)p[i] * p[i]; }
	double pw = q / n - (s / n) * (s / n);
	return pw > 0.0 ? 10.0 * log10(pw / (32768.0 * 32768.0)) : -200.0;
}

/* Each recording from its first sound on: the first 5 ms louder than -55 dBFS. */
static void load(void)
{
	for (int w = 0; w < WORDS; w++) {
		int16_t *pcm;
		int n = sig_wav(WORD[w].file, &pcm), on = 0;
		while (on + 80 < n && block_db(pcm + on, 80) < -55.0) on += 8;
		if (on + WORD_S > n) { fprintf(stderr, "%s: too short\n", WORD[w].file); exit(2); }
		memcpy(word[w], pcm + on, sizeof word[w]);
		free(pcm);
	}
}

/* silence, then word w from sample `o` of the first period on */
static void make_stream(int w, int o)
{
	memset(stream, 0, sizeof stream);
	memcpy(stream + o, word[w], sizeof word[w]);
	n_blocks = (o + WORD_S) / PERIOD;
}

/* The periods from..n_blocks of the stream; the squelch line is seen after `line` of them came in (from <= line). */
static void play(int from, int line, took_t *t)
{
	uint64_t line_at = 0;
	for (int b = from; b < n_blocks; b++) {
		if (b == line) { rig_squelch(&R, true); line_at = rig_now; }
		rig_period(&R, stream + b * PERIOD);
		if (!t->to_link_ms && out.sent) t->to_link_ms = rig_now - line_at;
	}
	rig_squelch(&R, false);
	for (int k = 0; k < 60; k++) {
		rig_period(&R, NULL);
		if (!t->to_link_ms && out.sent) t->to_link_ms = rig_now - line_at;
	}
}

static void take(took_t *t)
{
	t->coded = out.coded; t->sent = out.sent; t->n_mic = out.n_mic; t->n_net = out.n_net;
	t->pkts = out.pkts; t->keyings = out.keyings;
	t->gen0 = out.gen[0];
	t->one_gen = true;
	for (int i = 1; i < out.coded && i < (int)sizeof out.gen; i++) t->one_gen &= out.gen[i] == out.gen[0];
	t->mic = malloc((size_t)out.n_mic * 2 + 2); memcpy(t->mic, out.mic, (size_t)out.n_mic * 2);
	t->net = malloc((size_t)out.n_net * 2 + 2); memcpy(t->net, out.net, (size_t)out.n_net * 2);
	snprintf(t->digits, sizeof t->digits, "%s", out.digits);
}
static void drop(took_t *t) { free(t->mic); free(t->net); memset(t, 0, sizeof *t); }

/* one over of the stream, on a fresh rig: the line seen after `line` periods, the first period fed `from` */
static void run(bool norm, int from, int line, took_t *t)
{
	memset(t, 0, sizeof *t);
	up(norm);
	if (from > 0) rig_idle(&R, 20 * from);  /* the same time on the rig's clock for every run */
	play(from, line, t);
	take(t);
	rig_stop(&R);
}

/* The block of the stream that the encoder got first, -1: none of them (or none of the word). */
static int first_block(const took_t *t)
{
	if (t->n_mic < PERIOD) return -1;
	for (int b = 0; b < n_blocks; b++)
		if (!memcmp(t->mic, stream + b * PERIOD, PERIOD * 2) && block_db(stream + b * PERIOD, PERIOD) > -100.0) return b;
	return -1;
}

/* The last periods before the line, from where their sound began: what audio.c keeps (at most BACK of them). */
static int expect_from(int line)
{
	int b = line;
	while (b > 0 && b > line - BACK && block_db(stream + (b - 1) * PERIOD, PERIOD) > -65.0) b--;
	return b;
}

static void late_line(void)
{
	static const struct { int line, o; } LATE[] = {
		{ 1, 0 }, { 1, 200 }, { 2, 0 }, { 2, 100 }, { 3, 0 }, { 3, 200 }, { 4, 0 }, { 5, 100 },
	};
	for (int norm = 0; norm < 2; norm++)
		for (int w = 0; w < WORDS; w++)
			for (int k = 0; k < (int)(sizeof LATE / sizeof LATE[0]); k++) {
				int line = LATE[k].line, o = LATE[k].o;
				char what[200];
				snprintf(what, sizeof what, "%s, the squelch line seen %d period%s (%.1f ms of it) after the word began%s",
				         WORD[w].what, line, line > 1 ? "s" : "", (line * PERIOD - o) / 16.0, norm ? ", the normaliser on" : "");
				T_CASE(what);
				make_stream(w, o);
				int from = expect_from(line);
				took_t late, ontime;
				run(norm, 0, line, &late);      /* the line late */
				run(norm, from, from, &ontime); /* the line on time, at the first period kept from before it */
				int got = norm ? -2 : first_block(&late);   /* with the normaliser the samples are not the stream's */
				double lost = got < 0 ? -1.0 : (got * PERIOD - o) / 16.0;
				if (!norm)
					T_CHECK_MSG(got == from, "the encoder's first block is period %d of the word, not %d: the first %.1f ms of it "
					            "came in before the squelch line was seen, and were dropped right there (audio.c, process_capture: "
					            "nothing is sent while the squelch is closed)%s", got, from, lost,
					            got == line ? "; the first block coded is the one that came with the line" : "");
				if (line * PERIOD - o <= BACK * PERIOD)     /* all of the word is there */
					T_CHECK_MSG(from == 0 && (norm || got == 0), "the word's first sample (period 0, sample %d) is not the first coded", o);
				else                                       /* more than 60 ms before the line: that much stays lost */
					T_CHECK_MSG(from == line - BACK, "not the last %d periods before the line (from %d)", BACK, from);
				T_EQ(late.n_mic, (n_blocks - from + 5) * PERIOD);   /* from there to the end, and the tail */
				/* the same over as with the line on time: samples, packets, what the link heard */
				T_EQ(late.n_mic, ontime.n_mic);
				T_CHECK_MSG(late.n_mic == ontime.n_mic && !memcmp(late.mic, ontime.mic, (size_t)late.n_mic * 2),
				            "the encoder got other samples than with the line on time");
				T_CHECK_MSG(late.pkts == ontime.pkts, "other packets than with the line on time");
				T_EQ(late.sent, ontime.sent);
				T_EQ(late.coded, late.sent);    /* each of them went to the link */
				T_EQ(late.n_net, ontime.n_net); /* the same packets (above), all of them at the link, in their order: the same
				                                 * sound there (the rig's one decoder goes on from run to run: not compared) */
				T_CHECK(late.one_gen);
				/* no longer from the line to the network than with the line on time, and that is the forward guard's 500 ms */
				T_CHECK_MSG(late.to_link_ms > 0 && late.to_link_ms <= ontime.to_link_ms && late.to_link_ms <= 540,
				            "%llu ms from the line to the link, %llu with the line on time",
				            (unsigned long long)late.to_link_ms, (unsigned long long)ontime.to_link_ms);
				/* the first coded block is the word's sound, and the link has it too, within 10 dB, once the codec is going */
				if (got >= 0 && late.n_net >= 3 * PERIOD) {
					double in = block_db(stream + (got + 1) * PERIOD, 2 * PERIOD), heard = block_db(late.net + PERIOD, 2 * PERIOD);
					T_CHECK_MSG(heard > in - 10.0, "the link's first 40 ms: %.1f dBFS, the word's %.1f dBFS", heard, in);
				}
				T_EQ(late.keyings, 0);
				drop(&late);
				drop(&ontime);
			}
}

/* An over whose line is on time: block for block what came with the line, and nothing from before it. */
static void on_time(void)
{
	T_CASE("an over whose squelch line is on time: coded from its own first block, as ever");
	for (int w = 0; w < WORDS; w++) {
		make_stream(w, 0);
		took_t t;
		run(false, 0, 0, &t);
		T_EQ(first_block(&t), 0);
		T_EQ(t.n_mic, (n_blocks + 5) * PERIOD);         /* the word, and the five periods of the tail */
		T_CHECK(!memcmp(t.mic, stream, (size_t)n_blocks * PERIOD * 2));
		T_EQ(t.coded, t.sent);
		drop(&t);
	}
	T_CASE("... and with quiet hiss before it (-70 dBFS): none of that either");
	make_stream(0, 0);
	{
		took_t t;
		memset(&t, 0, sizeof t);
		up(false);
		int16_t h[PERIOD];
		for (int k = 0; k < 10; k++) { memset(h, 0, sizeof h); sig_noise(h, PERIOD, -70); rig_period(&R, h); }
		play(0, 0, &t);
		take(&t);
		rig_stop(&R);
		T_EQ(first_block(&t), 0);
		T_EQ(t.n_mic, (n_blocks + 5) * PERIOD);
		drop(&t);
	}
}

static int16_t noise[SEC * 4];

/* Noise, or a word with no voice in its over: nothing of it goes out, before the line or after. */
static void nothing_out(void)
{
	T_CASE("loud noise before the line and in the over (a receiver whose audio is never off): nothing goes out");
	up(false);
	memset(noise, 0, sizeof noise);
	sig_fm_noise(noise, SEC * 4, -12);
	rig_play(&R, noise, SEC);
	rig_squelch(&R, true);
	rig_play(&R, noise + SEC, SEC * 3);
	rig_squelch(&R, false);
	rig_idle(&R, 1000);
	T_EQ(out.sent, 0);
	T_EQ(out.coded, 0);
	rig_stop(&R);

	T_CASE("the beginning of a word before the line, and nothing after it: it does not open the gate");
	for (int w = 0; w < WORDS; w++) {
		up(false);
		rig_play(&R, word[w], BACK * PERIOD);
		rig_squelch(&R, true);
		rig_idle(&R, 2000);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		T_EQ(out.sent, 0);
		T_EQ(out.coded, 0);
		rig_stop(&R);
	}
	T_CASE("... nor with noise in the over");
	up(false);
	rig_play(&R, word[0], BACK * PERIOD);
	rig_squelch(&R, true);
	memset(noise, 0, sizeof noise);
	sig_noise(noise, SEC * 3, -30);
	rig_play(&R, noise, SEC * 3);
	rig_squelch(&R, false);
	rig_idle(&R, 1000);
	T_EQ(out.sent, 0);
	rig_stop(&R);
}

/* How many blocks of what the encoder got have a digit's two tones, as a decoder of its own hears them. */
static int coded_tones(const took_t *t)
{
	dtmf_t d;
	dtmf_init(&d, RATE);
	int tones = 0;
	for (int i = 0; i + PERIOD <= t->n_mic; i += PERIOD) {
		bool tone = false;
		dtmf_process(&d, t->mic + i, PERIOD, &tone);
		tones += tone;
	}
	return tones;
}

/* A DTMF digit that began before the line: told, as before, and no sound of it on the network. */
static void digit_first(void)
{
	T_CASE("a digit that began 40 ms before the squelch line, then a word: the digit is told, and none of it goes out");
	for (int w = 0; w < WORDS; w++) {
		memset(stream, 0, sizeof stream);
		sig_dtmf(stream, 8 * PERIOD, '5', -12);
		memcpy(stream + 20 * PERIOD, word[w], sizeof word[w]);
		n_blocks = 20 + WORD_S / PERIOD;
		took_t t;
		run(false, 0, 2, &t);
		T_CHECK_MSG(!strcmp(t.digits, "5"), "told \"%s\"", t.digits);
		T_CHECK(t.sent > 0);
		dtmf_t d;
		dtmf_init(&d, RATE);
		int tones = 0;
		for (int i = 0; i + PERIOD <= t.n_mic; i += PERIOD) {
			bool tone = false;
			dtmf_process(&d, t.mic + i, PERIOD, &tone);
			tones += tone;
		}
		T_CHECK_MSG(tones == 0, "%d coded blocks have the digit's two tones", tones);
		drop(&t);
	}
	/* Here the over has none of the digit, so nothing in the gate takes the kept tones back: only what is kept is
	 * looked at for them (audio.c, before_replay()). */
	T_CASE("a digit's two tones that end as the squelch line comes, and a word with the line: none of the tones goes out");
	for (int w = 0; w < WORDS; w++) {
		memset(stream, 0, sizeof stream);
		sig_dtmf(stream + 2 * PERIOD, BACK * PERIOD, '5', -12);        /* 60 ms: all of it in what is kept */
		memcpy(stream + (2 + BACK) * PERIOD, word[w], sizeof word[w]);
		n_blocks = 2 + BACK + WORD_S / PERIOD;
		took_t t;
		run(false, 0, 2 + BACK, &t);
		T_CHECK(t.sent > 0);
		T_CHECK_MSG(t.n_mic >= PERIOD && !memcmp(t.mic, stream + (2 + BACK) * PERIOD, PERIOD * 2),
		            "the over does not begin with the period that came with its line");
		int tones = coded_tones(&t);
		T_CHECK_MSG(tones == 0, "%d coded blocks have the digit's two tones", tones);
		drop(&t);
	}
}

/* The over before, a transmission, a calibration, another channel: nothing of what came before them. */
static void nothing_before(void)
{
	T_CASE("the over before goes on in the receiver 160 ms after its line closed, a pause, the next word 40 ms before its line");
	{
		up(false);
		rig_squelch(&R, true);
		rig_play(&R, word[0], SEC);
		rig_squelch(&R, false);
		rig_play(&R, word[0] + SEC, 8 * PERIOD);        /* the tail (5) and what the receiver gave after it (3) */
		rig_idle(&R, 40);                               /* a pause */
		make_stream(1, 0);
		rig_period(&R, stream);
		rig_period(&R, stream + PERIOD);
		uint8_t g0 = out.gen[0];
		int before = out.coded;
		rig_squelch(&R, true);
		for (int b = 2; b < n_blocks; b++) rig_period(&R, stream + b * PERIOD);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		T_CHECK(before > 0);
		T_CHECK_MSG(out.coded > before && out.gen[before] != g0, "the next word is not an over of its own");
		T_CHECK_MSG(out.n_mic >= (before + 1) * PERIOD && !memcmp(out.mic + before * PERIOD, stream, PERIOD * 2),
		            "the next over does not begin with its own word's first period");
		rig_stop(&R);
	}
	T_CASE("the over before goes on in the receiver past its tail, right into the next word 40 ms before its line: nothing of it");
	{
		up(false);
		rig_squelch(&R, true);
		rig_play(&R, word[0], SEC);
		rig_squelch(&R, false);
		rig_play(&R, word[0] + SEC, 6 * PERIOD);        /* the tail (5) and one period more from the receiver, no pause */
		make_stream(1, 0);
		rig_period(&R, stream);
		rig_period(&R, stream + PERIOD);
		int before = out.coded;
		rig_squelch(&R, true);
		for (int b = 2; b < n_blocks; b++) rig_period(&R, stream + b * PERIOD);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		T_CHECK(before > 0);
		T_CHECK_MSG(out.coded > before && out.gen[before] != out.gen[0], "the next word is not an over of its own");
		T_CHECK_MSG(out.n_mic >= (before + 1) * PERIOD && !memcmp(out.mic + before * PERIOD, stream + 2 * PERIOD, PERIOD * 2),
		            "the next over does not begin with the period that came with its line");
		rig_stop(&R);
	}
	T_CASE("a quick new over inside the tail of the one before: its own blocks, from the line on");
	{
		up(false);
		rig_squelch(&R, true);
		rig_play(&R, word[0], SEC);
		rig_squelch(&R, false);
		rig_idle(&R, 40);
		int before = out.coded;
		make_stream(1, 0);
		rig_squelch(&R, true);
		for (int b = 0; b < n_blocks; b++) rig_period(&R, stream + b * PERIOD);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		int at = -1;
		for (int i = 0; i < out.coded && i < (int)sizeof out.gen; i++) if (out.gen[i] != out.gen[0]) { at = i; break; }
		T_CHECK(at >= before);
		T_CHECK_MSG(at >= 0 && !memcmp(out.mic + at * PERIOD, stream, PERIOD * 2), "the new over does not begin with its line");
		rig_stop(&R);
	}
	struct { const char *what; int how; } CUT[] = {
		{ "the hotspot transmits between the word's beginning and its squelch line: nothing from before the transmission", 0 },
		{ "a calibration between the word's beginning and its squelch line: nothing from before it", 1 },
#ifndef T_OLD_ONSET
		{ "the receiver is given another channel between the word's beginning and its squelch line: nothing from before", 2 },
#endif
	};
	for (int c = 0; c < (int)(sizeof CUT / sizeof CUT[0]); c++) {
		T_CASE(CUT[c].what);
		up(false);
		make_stream(0, 0);
		rig_period(&R, stream);
		rig_period(&R, stream + PERIOD);
		if (CUT[c].how == 0) {
			audio_set_ptt(R.audio, 0, true);
			rig_idle(&R, 200);
			audio_set_ptt(R.audio, 0, false);
		} else if (CUT[c].how == 1) {
			T_CHECK(audio_cal_start(R.audio, 0, 5000));
			rig_idle(&R, 200);
			audio_cal_stop(R.audio, 0);
#ifndef T_OLD_ONSET
		} else {
			audio_rx_moved(R.audio, 0);
#endif
		}
		rig_squelch(&R, true);
		for (int b = 2; b < n_blocks; b++) rig_period(&R, stream + b * PERIOD);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		T_CHECK(out.sent > 0);
		T_CHECK_MSG(out.n_mic >= PERIOD && !memcmp(out.mic, stream + 2 * PERIOD, PERIOD * 2),
		            "the over does not begin with the period that came with its line");
		T_EQ(out.keyings, 0);
		rig_stop(&R);
	}
	T_CASE("a calibration while the word's beginning comes in, stopped the period before its squelch line: nothing of it");
	{
		up(false);
		make_stream(0, 0);
		rig_period(&R, stream);
		T_CHECK(audio_cal_start(R.audio, 0, 5000));
		rig_period(&R, stream + PERIOD);                /* the word goes on while it measures, the squelch still closed */
		rig_period(&R, stream + 2 * PERIOD);
		audio_cal_stop(R.audio, 0);
		rig_squelch(&R, true);
		for (int b = 3; b < n_blocks; b++) rig_period(&R, stream + b * PERIOD);
		rig_squelch(&R, false);
		rig_idle(&R, 1000);
		T_CHECK(out.sent > 0);
		T_CHECK_MSG(out.n_mic >= PERIOD && !memcmp(out.mic, stream + 3 * PERIOD, PERIOD * 2),
		            "the over does not begin with the period that came with its line");
		T_EQ(out.keyings, 0);
		rig_stop(&R);
	}
}

int main(void)
{
	load();
	late_line();
	on_time();
	nothing_out();
	digit_first();
	nothing_before();
	return t_done("onset");
}
