/* test_emphasis.c — who shapes the voice, the radio module or this program: config_module_filter() and emphasis.h.
 * While a sub-audible tone of this program's is in use the module is told 1,1,1 with SETFILTER, all three of its filters
 * bypassed, and the voice gets its high-pass, its emphasis and (what is transmitted) its low-pass here. The tones go
 * past all of that: a received one is measured in what the sound card gave, and the one that is sent is added last.
 * Without such a tone the module has the three settings of the file and the voice passes here as it came. Which of the
 * two it is, only the tones say: [audio] emphasis_domain has no part in it.
 * The curves are checked against their definitions, worked out here, and not against the code. Real emphasis.c,
 * ctcss.c, txlevel.c, audio.c, engine.c, radio.c, serial_worker.c, sa818.c and radioctl.c on the stand-ins of rig.c. */
#include "page.h"
#include "audio.h"
#include "ctcss.h"
#include "emphasis.h"
#include "opus_codec.h"

#include <math.h>

enum { T885 = 8 };                              /* 88.5 Hz in the table of sa818.c */
#define SEC   RATE
#define TWO_S (2 * RATE)                        /* what is measured: a whole number of turns of 88.5 Hz too */
#define USED  "[ctcss]\ntone.88.5 = svxlink 26\n"        /* a map with a tone in it: software CTCSS is in use */

static int16_t buf[SEC * 6], ref[SEC * 6];

/* ---- what it should be, in dB ---- */

/* The emphasis: one RC section of 750 us, 0 dB at 1 kHz. What is received goes down with it, what is sent up. */
static double rc_db(double hz)
{
	double w = 2 * M_PI * 750e-6;
	return 10 * log10((1 + w * w * 1e6) / (1 + w * w * hz * hz));
}
/* The ends of the band: Butterworth, fourth order. 3 dB down at 300 Hz; and, the two halves of it together, at 3 kHz. */
static double low_db(double hz)  { return -10 * log10(1 + pow(300 / hz, 8)); }
static double high_db(double hz) { return -20 * log10(1 + (sqrt(2) - 1) * pow(hz / 3000, 8)); }

/* ---- what it is ---- */

/* How loud `hz` is in two seconds of p, as the peak of a sine, in dBFS. */
static double peak_db(const int16_t *p, double hz)
{
	double re = 0, im = 0;
	for (int i = 0; i < TWO_S; i++) {
		double w = 2 * M_PI * hz * i / RATE;
		re += p[i] * cos(w);
		im -= p[i] * sin(w);
	}
	return 20 * log10((2 * hypot(re, im) / TWO_S + 1e-3) / 32768);
}
static int loudest(const int16_t *p, int n)
{
	int most = 0;
	for (int i = 0; i < n; i++) if (abs(p[i]) > most) most = abs(p[i]);
	return most;
}
/* How much of n samples lies above `hz`, in dB of all of it: blocks of 32 ms, Hann-windowed. */
static double above_db(const int16_t *p, int n, double hz)
{
	enum { N = 512 };
	double all = 0, high = 0;
	for (int b = 0; b + N <= n; b += N)
		for (int k = 1; k < N / 2; k++) {
			double re = 0, im = 0, c = 1, s = 0, dc = cos(2 * M_PI * k / N), ds = sin(2 * M_PI * k / N);
			for (int i = 0; i < N; i++) {
				double x = p[b + i] * (0.5 - 0.5 * cos(2 * M_PI * (i + 0.5) / N)), t = c * dc - s * ds;
				re += x * c;
				im -= x * s;
				s = s * dc + c * ds;
				c = t;
			}
			all += re * re + im * im;
			if ((double)k * RATE / N >= hz) high += re * re + im * im;
		}
	return 10 * log10((high + 1e-3) / (all + 1e-3));
}
static double curve_db(int rate, double hz, int way)     /* emph_t alone: 1 received, -1 transmitted, 0 the one after the other */
{
	emph_t de, pre;
	double re = 0, im = 0;
	emph_init(&de, rate);
	emph_init(&pre, rate);
	for (int i = 0; i < 2 * rate; i++) {
		double w = 2 * M_PI * hz * i / rate, x = sin(w);
		if (way <= 0) x = emph_pre(&pre, x);
		if (way >= 0) x = emph_de(&de, x);
		if (i >= rate) { re += x * cos(w); im -= x * sin(w); }
	}
	return 20 * log10(2 * hypot(re, im) / rate);
}

static void the_curve(void)
{
	T_CASE("the curve is the one of 750 us, 6 dB an octave, and the one way undoes the other");
	static const int rates[] = { 16000, 48000 };
	static const double hz[] = { 300, 400, 600, 1000, 1700, 2400, 3000 };
	for (size_t r = 0; r < sizeof rates / sizeof rates[0]; r++) {
		for (size_t k = 0; k < sizeof hz / sizeof hz[0]; k++) {
			double down = curve_db(rates[r], hz[k], 1), up_ = curve_db(rates[r], hz[k], -1), both = curve_db(rates[r], hz[k], 0);
			T_CHECK_MSG(fabs(down - rc_db(hz[k])) < 0.5, "%d Hz: %.0f Hz received at %+.2f dB, the RC section has %+.2f", rates[r], hz[k], down, rc_db(hz[k]));
			T_CHECK_MSG(fabs(up_ + rc_db(hz[k])) < 0.5, "%d Hz: %.0f Hz sent at %+.2f dB, the RC section has %+.2f", rates[r], hz[k], up_, -rc_db(hz[k]));
			T_CHECK_MSG(fabs(both) < 1 && fabs(down + up_) < 1, "%d Hz: %.0f Hz there and back is off by %+.2f dB", rates[r], hz[k], both);
		}
		/* the corner, 212 Hz, is near: the first octaves are a little less steep than the ones further up */
		double first = (curve_db(rates[r], 1000, 1) - curve_db(rates[r], 300, 1)) / log2(1000 / 300.0);
		double next  = (curve_db(rates[r], 3000, 1) - curve_db(rates[r], 1000, 1)) / log2(3);
		T_CHECK_MSG(fabs(first + 6) < 1, "%d Hz: %+.2f dB an octave from 300 to 1000 Hz", rates[r], first);
		T_CHECK_MSG(fabs(next + 6) < 0.5, "%d Hz: %+.2f dB an octave from 1 to 3 kHz", rates[r], next);
		printf("  At %d Hz: 300 Hz %+.2f dB, 3 kHz %+.2f dB; %+.2f dB an octave from 300 to 1000 Hz\n", rates[r],
		       curve_db(rates[r], 300, 1), curve_db(rates[r], 3000, 1), first);
	}
}

/* ---- the hotspot ---- */
static int16_t dac[SEC * 30];
static uint8_t was[SEC * 30 / PERIOD];
static int     n_dac;
static void listen_in(const int16_t *lr, int frames)
{
	if (n_dac + frames > (int)(sizeof dac / sizeof dac[0])) return;
	was[n_dac / PERIOD] = (uint8_t)engine_state(R.eng);
	for (int i = 0; i < frames; i++) dac[n_dac + i] = lr[2 * i];
	n_dac += frames;
}
static void quiet(int ms) { for (int t = 0; t < ms; t += 20) turn(NULL); }
static void fresh(void) { rig_clear(); n_dac = 0; }
static void start(const char *conf, bool gate)
{
	rig_audio_conf = conf;
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.gate = gate;
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	card(TI, 6);
	rig_start(&R, sw, dev);
	rig_heard = listen_in;
	snprintf(path, sizeof path, "%s/radio.sock", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_TI3204);
	if (!C) { t_log_dump(); exit(2); }
	quiet(400);
	fresh();
}
static void stop(void) { rig_heard = NULL; down(); }

/* The settings of every SETFILTER the module gets, each with a | behind it. It is told by a thread of its own: wait for
 * the first one, two seconds at most, and then until nothing has come for a while. */
static const char *filters(void)
{
	static char told[400];
	size_t n = 0;
	told[0] = '\0';
	for (int still = 0, k = 0; k < 400 && (!n || still < 20); still++, k++) {
		char h[2048];
		turn(NULL);
		t_msleep(5);
		module_heard(&M, h, sizeof h);
		for (const char *p = h; (p = strstr(p, "AT+SETFILTER")) != NULL; still = 0) {
			p += 13;                        /* and the : or = behind it, which differs by module */
			size_t l = strcspn(p, "|") + 1;
			if (n + l < sizeof told) { memcpy(told + n, p, l); told[n += l] = '\0'; }
		}
	}
	return told;
}

static void the_module(void)
{
	static const int set[][3] = { { 0, 0, 0 }, { 0, 1, 0 }, { 1, 0, 1 }, { 1, 1, 0 }, { 0, 0, 1 } };
	(void)writes; (void)up; (void)WM;
	for (size_t k = 0; k < sizeof set / sizeof set[0]; k++) {
		const int *f = set[k];
		char conf[300], own[16];
		const char *told;
		module_filter_t m;
		snprintf(own, sizeof own, "%d,%d,%d|", f[0], f[1], f[2]);

		T_CASE("software CTCSS in use: the module is told 1,1,1 and nothing else, whatever the file has");
		snprintf(conf, sizeof conf, "emphasis_domain = chip\n[radio.main]\nfilter_emphasis = %d\nfilter_highpass = %d\nfilter_lowpass = %d\n" USED, f[0], f[1], f[2]);
		start(conf, false);
		m = config_module_filter(&R.cfg, 0);            /* what main.c tells it when the program starts */
		T_CHECK_MSG(m.emphasis == 1 && m.highpass == 1 && m.lowpass == 1, "%d,%d,%d", m.emphasis, m.highpass, m.lowpass);
		T_EQ(radio_sync_filter(R.mgr, 0), 0);           /* ... and what it is told while it runs */
		told = filters();
		T_CHECK_MSG(!strcmp(told, "1,1,1|"), "%s for %s", told, own);
		const radio_state_t *st = radio_mgr_state(R.mgr, 0);
		T_CHECK(st->filter_emphasis == 1 && st->filter_highpass == 1 && st->filter_lowpass == 1);

		T_CASE("no tone is in use any more: the module has the three of the file again, and 1,1,1 with the next one");
		OK("ctcss-set 0 1 radio 8:svxlink:26");
		told = filters();
		T_CHECK_MSG(!strcmp(told, own), "%s for %s", told, own);
		OK("ctcss-set 1 1 radio 8:svxlink:26");
		told = filters();
		T_CHECK_MSG(!strcmp(told, "1,1,1|"), "%s for %s", told, own);
		T_CASE("... and the settings themselves were not touched by any of it");
		const radio_config_t *rc = &R.cfg.radios[0];
		T_CHECK_MSG(rc->filter_emphasis == f[0] && rc->filter_highpass == f[1] && rc->filter_lowpass == f[2] && R.cfg.audio.emphasis_domain == EMPH_CHIP,
		            "%d,%d,%d now, %s before", rc->filter_emphasis, rc->filter_highpass, rc->filter_lowpass, own);
		stop();

		T_CASE("software CTCSS off, or on without a tone: the module is told the three of the file");
		for (int off = 0; off < 2; off++) {
			snprintf(conf, sizeof conf, "emphasis_domain = %s\n[radio.main]\nfilter_emphasis = %d\nfilter_highpass = %d\nfilter_lowpass = %d\n%s",
			         off ? "chip" : "software", f[0], f[1], f[2], off ? USED "software = off\n" : "");
			start(conf, false);
			m = config_module_filter(&R.cfg, 0);
			T_CHECK_MSG(m.emphasis == f[0] && m.highpass == f[1] && m.lowpass == f[2], "%d,%d,%d for %s", m.emphasis, m.highpass, m.lowpass, own);
			T_EQ(radio_sync_filter(R.mgr, 0), 0);
			told = filters();
			T_CHECK_MSG(!strcmp(told, own), "%s for %s", told, own);
			stop();
		}
	}
	T_CASE("a radio there is none of");
	config_t *c = calloc(1, sizeof *c);
	rig_defaults(c);
	module_filter_t no = config_module_filter(c, 1);
	T_CHECK(!no.emphasis && !no.highpass && !no.lowpass);
	free(c);
}

/* Voices are stood in for by tones. None of them is one of a DTMF pair, which would be kept off the network. */
static const double VOICE[] = { 400, 600, 1000, 1700, 2400, 3000, 3400 };
#define VOICES (int)(sizeof VOICE / sizeof VOICE[0])

static void received(void)
{
	T_CASE("88.5 Hz at the detector is within 1 dB of what the sound card gave: before the high-pass and the de-emphasis");
	start(USED, false);
	double heard[2];
	int tone;
	float level, snr;
	int n = 3 * SEC;
	for (int flat = 1; flat >= 0; flat--) {
		audio_ctcss_filter(R.audio, 0, flat);           /* with this program's filters, and without them */
		memset(buf, 0, sizeof buf);
		for (int k = 0; k < VOICES; k++) sig_tone(buf, n, VOICE[k], -34);
		sig_tone(buf, n, 88.5, -50);
		fresh();
		rig_squelch(&R, true);
		rig_play(&R, buf, n);
		rig_tone_look(&R, &tone, &level, &snr);
		T_EQ(tone, T885);
		T_CHECK_MSG(fabs(level + 50) < 1, "%s: -50 dBFS is measured as %.2f", flat ? "de-emphasised here" : "as it came", level);
		heard[flat] = level;
		rig_squelch(&R, false);
		quiet(1000);
		if (!flat) break;
		printf("  88.5 Hz at -50.00 dBFS on the input: %.2f at the detector, %.2f in what the links get\n", level, peak_db(out.mic + SEC / 2, 88.5));

		T_CASE("the voice toward the link: a 300 Hz high-pass and the de-emphasis, and otherwise as it came");
		T_CHECK(out.n_mic >= n);
		for (int k = 0; k < VOICES; k++) {
			double is = peak_db(out.mic + SEC / 2, VOICE[k]), want = -34 + low_db(VOICE[k]) + rc_db(VOICE[k]);
			T_CHECK_MSG(fabs(is - want) < 1, "%.0f Hz at %.2f dBFS, not %.2f", VOICE[k], is, want);
		}
		T_CHECK_MSG(peak_db(out.mic + SEC / 2, 88.5) < -50 - 25, "the tone goes to the link at %.1f dBFS", peak_db(out.mic + SEC / 2, 88.5));
		T_CASE("the same measured without them");
	}
	T_CHECK_MSG(fabs(heard[1] - heard[0]) < 0.01, "%.2f and %.2f", heard[1], heard[0]);
	audio_ctcss_filter(R.audio, 0, true);

	T_CASE("how loud a tone has to be is what it was: -60 dBFS");
	static const double edge[] = { -59, -61 };
	for (int k = 0; k < 2; k++) {
		memset(buf, 0, sizeof buf);
		sig_tone(buf, SEC, 88.5, edge[k]);
		rig_squelch(&R, true);
		rig_play(&R, buf, SEC);
		T_EQ(audio_ctcss_heard(R.audio, 0), k ? 0 : T885);
		rig_squelch(&R, false);
		quiet(1000);
	}

	T_CASE("the end of an over, which comes in after the squelch has closed, as the rest of it");
	memset(buf, 0, sizeof buf);
	for (int k = 0; k < VOICES; k++) sig_tone(buf, n, VOICE[k], -30);
	emph_rx_t rx;
	emph_rx_init(&rx, RATE);
	memcpy(ref, buf, sizeof ref);
	emph_rx_run(&rx, ref, n);
	fresh();
	rig_squelch(&R, true);
	rig_play(&R, buf, SEC);
	T_EQ(out.n_mic, SEC);
	rig_squelch(&R, false);
	rig_play(&R, buf + SEC, SEC);
	T_CHECK_MSG(out.n_mic >= SEC + 2 * PERIOD && out.n_mic < SEC + 20 * PERIOD, "%d samples after the squelch closed", out.n_mic - SEC);
	T_CHECK(!memcmp(out.mic, ref, (size_t)out.n_mic * sizeof *ref));
	quiet(400);

	T_CASE("a tone taken out of the map: the module filters again, and the next over goes as it comes");
	OK("ctcss-set 0 1 radio 8:svxlink:26");
	fresh();
	rig_squelch(&R, true);
	rig_play(&R, buf, SEC);
	T_CHECK(out.n_mic == SEC && !memcmp(out.mic, buf, SEC * sizeof *buf));
	rig_squelch(&R, false);
	quiet(400);
	stop();

	T_CASE("what is kept from just before an over, for a squelch that opens late, as the over");
	start(USED, true);
	int16_t *word;
	int words = sig_wav("cmu_us_clb_arctic_a0003.wav", &word), late = 3 * PERIOD;
	int on = 0;
	while (on + PERIOD < words && sig_rms_db(word + on, PERIOD) < -40) on += PERIOD;
	n = words - on < 3 * SEC ? (words - on) / PERIOD * PERIOD : 3 * SEC;
	T_CHECK(n > 2 * SEC);
	memcpy(ref, word + on, (size_t)n * sizeof *ref);
	emph_rx_init(&rx, RATE);
	emph_rx_run(&rx, ref, late);                    /* all that came before it: silence, and then this */
	emph_rx_init(&rx, RATE);
	emph_rx_run(&rx, ref + late, n - late);         /* the over: it begins afresh */
	fresh();
	rig_play(&R, word + on, late);                  /* the squelch is still closed */
	T_EQ(out.n_mic, 0);
	rig_squelch(&R, true);
	rig_play(&R, word + on + late, n - late);
	T_CHECK_MSG(out.n_mic > n / 2, "%d samples of %d", out.n_mic, n);
	int same = 0;
	while (same < out.n_mic && out.mic[same] == ref[same]) same++;
	T_CHECK_MSG(same == out.n_mic, "sample %d of %d is another one", same, out.n_mic);
	rig_squelch(&R, false);
	quiet(1000);
	free(word);
	stop();

	T_CASE("a receiver that always gives to the links: no over has to come first");
	start("[radio.main]\nrx_gate = continuous\n" USED, false);
	memset(buf, 0, sizeof buf);
	for (int k = 0; k < VOICES; k++) sig_tone(buf, SEC, VOICE[k], -30);
	memcpy(ref, buf, sizeof ref);
	emph_rx_init(&rx, RATE);
	emph_rx_run(&rx, ref, SEC);
	fresh();
	rig_play(&R, buf, SEC);                         /* the squelch is closed */
	T_CHECK(out.n_mic == SEC && !memcmp(out.mic, ref, SEC * sizeof *ref));
	stop();
}

/* ---- what is transmitted ---- */

/* Where the transmitter's audio begins in this state (the PTT goes down before that), and how many periods the state lasts. */
static const int16_t *begins(engine_state_t state)
{
	int p = 0;
	while (p < n_dac / PERIOD && (was[p] != state || !loudest(dac + p * PERIOD, PERIOD))) p++;
	T_CHECK_MSG((p + 150) * PERIOD <= n_dac && was[p + 149] == state, "nothing for three seconds: from period %d of %d", p, n_dac / PERIOD);
	return (p + 150) * PERIOD <= n_dac ? dac + p * PERIOD : dac;
}
static int sent(engine_state_t state) { int n = 0; for (int p = 0; p < n_dac / PERIOD; p++) n += was[p] == state; return n; }
/* A clip of three seconds for the announcer (the engine frees it), as it went to the sound card. When it has a tone under
 * it that begins 0.6 s earlier: two seconds that have both are from SEC on, either way. */
static const int16_t *announced(const int16_t *pcm)
{
	int16_t *c = malloc(3 * SEC * sizeof *c);
	memcpy(c, pcm, 3 * SEC * sizeof *c);
	fresh();
	engine_on_announce_clip(R.eng, c, 3 * SEC, ANN_TAG_NORMAL);
	quiet(5000);
	return begins(ENG_ANNOUNCE);
}

static void transmitted(void)
{
	static const double below = 100, above[] = { 4500, 6000 };
	T_CASE("the voice is pre-emphasised, between 300 Hz and 3 kHz");
	start("[ctcss]\nannounce_tone = 88.5\n", false);
	T_CHECK(config_ctcss_in_use(&R.cfg, 0));
	memset(buf, 0, sizeof buf);
	for (int k = 0; k < VOICES; k++) sig_tone(buf, 3 * SEC, VOICE[k], -38);
	sig_tone(buf, 3 * SEC, below, -38);
	sig_tone(buf, 3 * SEC, above[0], -38);
	sig_tone(buf, 3 * SEC, above[1], -38);
	const int16_t *p = announced(buf) + SEC;
	for (int k = 0; k < VOICES; k++) {
		double is = peak_db(p, VOICE[k]), want = -38 - rc_db(VOICE[k]) + low_db(VOICE[k]) + high_db(VOICE[k]);
		/* above the corner the low-pass has the warp of its transform, and falls faster than the one it is made after */
		bool in = VOICE[k] <= 3000;
		T_CHECK_MSG(in ? fabs(is - want) < 1 : is < want + 0.5, "%.0f Hz at %.2f dBFS, not %.2f", VOICE[k], is, want);
	}
	T_CHECK_MSG(peak_db(p, below) < -38 - 40, "%.0f Hz of the voice under the tone: %.1f dBFS", below, peak_db(p, below));
	for (int k = 0; k < 2; k++)
		T_CHECK_MSG(peak_db(p, above[k]) < -38 - rc_db(above[k]) - 30, "%.0f Hz goes out at %.1f dBFS", above[k], peak_db(p, above[k]));

	T_CASE("the tone is mixed after that: within 1 dB of the level that was asked for");
	double tone = peak_db(p, 88.5);
	T_CHECK_MSG(fabs(tone + 16) < 1, "88.5 Hz at %.2f dBFS, not -16", tone);
	printf("  Announced: 600 Hz %+.2f dB, 1 kHz %+.2f, 2.4 kHz %+.2f, 3 kHz %+.2f; 88.5 Hz at %.2f dBFS, asked for -16\n",
	       peak_db(p, 600) + 38, peak_db(p, 1000) + 38, peak_db(p, 2400) + 38, peak_db(p, 3000) + 38, tone);
	stop();

	T_CASE("there and back: what one unit sends, another one gives its links as it was");
	{
		emph_tx_t tx;
		emph_rx_t rx;
		txceil_t none;
		txceil_init(&none, 0.0f);
		emph_tx_init(&tx, RATE);
		emph_rx_init(&rx, RATE);
		memset(buf, 0, sizeof buf);
		for (int k = 0; k < VOICES; k++) sig_tone(buf, 3 * SEC, VOICE[k], -38);
		emph_tx_run(&tx, &none, buf, 3 * SEC, 1);
		emph_rx_run(&rx, buf, 3 * SEC);
		for (int k = 0; k < VOICES; k++) {
			double is = peak_db(buf + SEC / 2, VOICE[k]) + 38, want = 2 * low_db(VOICE[k]) + high_db(VOICE[k]);
			if (VOICE[k] <= 3000) T_CHECK_MSG(fabs(is - want) < 1, "%.0f Hz comes back %+.2f dB, the ends of the band have %+.2f", VOICE[k], is, want);
		}
	}

	T_CASE("far too loud: nothing over the ceiling, and the tone as before");
	start("[ctcss]\nannounce_tone = 88.5\n[tx]\nlimit_db = -6\n", false);
	memset(buf, 0, sizeof buf);
	sig_tone(buf, 3 * SEC, 1000, -8);
	sig_tone(buf, 3 * SEC, 2400, -8);
	p = announced(buf);
	int ceiling = (int)lrint(32767 * pow(10, -6 / 20.0));
	T_CHECK_MSG(loudest(p, 3 * SEC) <= ceiling && loudest(p, 3 * SEC) > ceiling * 9 / 10, "the loudest sample is %d, the ceiling %d", loudest(p, 3 * SEC), ceiling);
	T_CHECK_MSG(fabs(peak_db(p + SEC, 88.5) + 16) < 1, "88.5 Hz at %.2f dBFS, not -16", peak_db(p + SEC, 88.5));

	/* What the ceiling bends has new, higher waves in it, and those are what reaches the channel beside this one. With a
	 * low-pass before the ceiling only they are at -21 dB here, and at -7 dB with none. */
	T_CASE("a voice as loud as an announcement is, bent by the ceiling: next to nothing above 4 kHz");
	int16_t *voice;
	int n = sig_wav("cmu_us_rms_arctic_a0009.wav", &voice);
	T_CHECK(n >= 3 * SEC);
	if (n >= 3 * SEC) {
		sig_gain(voice, 3 * SEC, -16 - sig_rms_db(voice, 3 * SEC));
		p = announced(voice);
		T_CHECK_MSG(loudest(p, 3 * SEC) <= ceiling && loudest(p, 3 * SEC) > ceiling * 9 / 10, "the loudest sample is %d, the ceiling %d", loudest(p, 3 * SEC), ceiling);
		double high = above_db(p + SEC, TWO_S, 4000);
		T_CHECK_MSG(high < -27, "%.1f dB above 4 kHz", high);
		printf("  A voice at -16 dBFS under limit_db = -6: the loudest sample %d of %d, %.1f dB above 4 kHz\n", loudest(p, 3 * SEC), ceiling, high);
	}
	free(voice);
	stop();

	T_CASE("no ceiling and no tone: what the pre-emphasis takes beyond full scale is bent, not cut and not folded over");
	start(USED "announce_tone = none\n", false);
	memset(buf, 0, sizeof buf);
	sig_tone(buf, 3 * SEC, 2400, -1);
	p = announced(buf) + SEC;
	T_CHECK_MSG(loudest(p, TWO_S) > 29000, "%d", loudest(p, TWO_S));
	double wave = 0;
	for (int i = 0; i < TWO_S; i++) wave += (double)p[i] * p[i] / TWO_S;
	double pure = pow(32768 * pow(10, peak_db(p, 2400) / 20), 2) / 2;
	T_CHECK_MSG(10 * log10(fabs(wave - pure) / pure + 1e-12) < -20, "what is not 2.4 kHz is at %.1f dB", 10 * log10(fabs(wave - pure) / pure + 1e-12));
	T_CHECK_MSG(peak_db(p, 88.5) < -80, "%.1f", peak_db(p, 88.5));
	stop();

	T_CASE("what a link sends gets the same");
	start("auto_duck = off\n" USED, false);
	opus_chan_t *coder = opus_chan_new(RATE, 32000, 5, OPUS_APP_AUDIO);
	memset(buf, 0, sizeof buf);
	sig_tone(buf, 4 * SEC, 600, -26);
	sig_tone(buf, 4 * SEC, 2400, -26);
	fresh();
	engine_on_net_talker(R.eng, 0, 26);
	for (int i = 0; coder && i + PERIOD <= 4 * SEC; i += PERIOD) {
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(coder, buf + i, PERIOD, pkt, sizeof pkt);
		if (len > 0) engine_on_net_audio(R.eng, pkt, len, 0);
		turn(NULL);
	}
	T_CHECK_MSG(sent(ENG_TX) > 180, "%d periods", sent(ENG_TX));
	p = begins(ENG_TX) + SEC;                       /* the leveller has settled */
	double tilt = peak_db(p, 2400) - peak_db(p, 600), want = rc_db(600) - rc_db(2400) + low_db(2400) + high_db(2400) - low_db(600) - high_db(600);
	T_CHECK_MSG(fabs(tilt - want) < 1, "2.4 kHz goes out %+.2f dB over 600 Hz, not %+.2f", tilt, want);
	T_CHECK_MSG(fabs(peak_db(p, 88.5) + 16) < 1, "88.5 Hz at %.2f dBFS, not -16", peak_db(p, 88.5));
	quiet(2000);
	opus_chan_free(coder);

	T_CASE("the output test's two tones go out as they are, and so equally strong on the air");
	R.cfg.audio.output_test = true;
	quiet(4000);
	fresh();
	OK("test-start " ID " two");
	for (int k = 0; k < 8; k++) { quiet(400); OK("test-keep " ID); }
	p = begins(ENG_TEST) + SEC / 2;
	T_CHECK_MSG(fabs(peak_db(p, 700) - peak_db(p, 1900)) < 0.1 && fabs(peak_db(p, 700) + 18) < 0.2, "%.2f and %.2f dBFS", peak_db(p, 700), peak_db(p, 1900));
	T_CHECK_MSG(peak_db(p, 88.5) < -70, "88.5 Hz at %.1f dBFS", peak_db(p, 88.5));
	OK("test-stop");
	stop();
}

/* The module filters, and nothing is done to the voice here: sample by sample what came is what goes. */
static void not_in_use(void)
{
	static const char *const conf[] = { "", USED "software = off\n", "emphasis_domain = software\n", "emphasis_domain = software\n" USED "software = off\n" };
	for (size_t k = 0; k < sizeof conf / sizeof conf[0]; k++) {
		T_CASE("software CTCSS not in use: every sample passes as it came, both ways");
		start(conf[k], false);
		T_CHECK(!config_ctcss_in_use(&R.cfg, 0));
		memset(buf, 0, sizeof buf);
		sig_noise(buf, 3 * SEC, -20);
		sig_tone(buf, 3 * SEC, 88.5, -20);
		sig_tone(buf, 3 * SEC, 5000, -20);
		rig_squelch(&R, true);
		rig_play(&R, buf, 3 * SEC);
		T_CHECK_MSG(out.n_mic == 3 * SEC && !memcmp(out.mic, buf, 3 * SEC * sizeof *buf), "received: %s", conf[k]);
		rig_squelch(&R, false);
		quiet(1000);
		T_CHECK_MSG(!memcmp(announced(buf), buf, 3 * SEC * sizeof *buf), "announced: %s", conf[k]);
		stop();
	}
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0000,1,0000") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	the_curve();
	the_module();
	received();
	transmitted();
	not_in_use();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("emphasis");
}
