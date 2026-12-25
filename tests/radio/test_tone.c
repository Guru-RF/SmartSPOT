/* test_tone.c — the two test tones of the Radio page, one (1 kHz) and two at once (700 and 1900 Hz): what they are, sample by
 * sample, that nothing keeps them on for more than five minutes, and that everything that ends them sooner takes both the tone and
 * the transmitter away. Asked for through the page's own socket, on the real radioctl.c, engine.c, radio.c and audio.c; the five
 * minutes are the rig's clock. (test_radio.c: one tone for five seconds, as a setup service from before there were two asks for it.)
 * On an old source (`make tone-red`) one check is left out: the engine's own limit cannot be asked for there. */
#include "t.h"
#include "rig.h"
#include "command.h"

#include <limits.h>
#include <math.h>

#include "page.h"

#define MOST  300000        /* ms, as it was asked for; not a name from the source */
#define LEASE 2000
#define TAIL  (R.cfg.radios[0].tx_tail_ms + 60)     /* ... and two periods of the rig */
#define LOOK  100           /* ms: what a link gives reaches the transmitter this much later ([tx] normalize looks ahead) */

/* ---- what goes to the sound card ---- */
enum { K1000, K700, K1900, N_HZ };
static const int HZ[N_HZ] = { 1000, 700, 1900 };
static const int ONE[N_HZ] = { 8192, 0, 0 }, TWO[N_HZ] = { 0, 4096, 4096 };    /* two at once, each 6 dB down: the same peak */
static double sn[N_HZ][RATE], cs[N_HZ][RATE];

static struct {
	const int *want;
	uint64_t  first, last;          /* rig_now of the first and the last period with something in it */
	long      n, len;               /* samples since the first; up to the last one that is not silent */
	int       peak, other, early;   /* the loudest; on the other channel, where no radio is; in the first 2 ms */
	double    s[N_HZ], c[N_HZ], e;  /* the second that is on                                         */
	int       at, high;
	int       seconds, off;         /* whole ones heard, and those that were not `want`              */
	double    worst;                /* the most that was beside the tones in one of them, in dB      */
	bool      over;                 /* it became silent ...                                          */
	int       again;                /* ... and periods with something in them after that             */
} ear;

static void second(void)
{
	double in = 0;
	bool   ok = ear.high >= 8190;       /* every second gets to the peak: 700 and 1900 Hz meet there every 10 ms */
	for (int k = 0; k < N_HZ; k++) {
		double a = 2.0 / RATE * hypot(ear.s[k], ear.c[k]);
		in += a * a / 2 * RATE;
		ok = ok && fabs(a - ear.want[k]) < 1.0;
	}
	double beside = 10 * log10(fmax(ear.e - in, 1e-6) / ear.e);
	if (ear.seconds++ == 0 || beside > ear.worst) ear.worst = beside;
	if (!ok || beside > -70) ear.off++;
	memset(ear.s, 0, sizeof ear.s);
	memset(ear.c, 0, sizeof ear.c);
	ear.e = 0;
	ear.at = ear.high = 0;
}

enum { TAPE = 1024 };
static int16_t tape[TAPE][PERIOD];      /* the left channel of every period, while it is wanted */
static int     n_tape;
static bool    taping;

static void listen_to(const int16_t *lr, int frames)
{
	bool any = false;
	if (taping) {
		for (int i = 0; i < PERIOD; i++) tape[n_tape % TAPE][i] = lr[2 * i];
		n_tape++;
	}
	for (int i = 0; i < frames; i++) {
		any |= lr[2 * i] != 0;
		if (abs(lr[2 * i + 1]) > ear.other) ear.other = abs(lr[2 * i + 1]);
	}
	if (!any) { ear.over = ear.first != 0; return; }
	if (ear.over) ear.again++;
	if (!ear.first) ear.first = rig_now;
	ear.last = rig_now;
	for (int i = 0; i < frames; i++) {
		int v = lr[2 * i], h = abs(v);
		if (h > ear.peak) ear.peak = h;
		if (ear.n < RATE / 500 && h > ear.early) ear.early = h;
		if (h) ear.len = ear.n + 1;
		if (ear.n++ < PERIOD) continue;                 /* it comes up softly */
		for (int k = 0; k < N_HZ; k++) { ear.s[k] += v * sn[k][ear.at]; ear.c[k] += v * cs[k][ear.at]; }
		ear.e += (double)v * v;
		if (h > ear.high) ear.high = h;
		if (++ear.at == RATE) second();
	}
}

/* ---- the page ---- */
static const char *const WORD[2] = { "one", "two" };
static uint64_t b0, b1;             /* it began between these two */
static long     told;               /* what is left, as it was told then */
static int      wrong_left;         /* times that its end was somewhere else later */

static long left_of(void) { const char *p = strstr(reply, "\"left_ms\":"); return p ? atol(p + 10) : -1; }

static void fresh(const int *want)
{
	memset(&ear, 0, sizeof ear);
	ear.want = want;
	rig_clear();
}

static bool begin(int two)
{
	char l[80];
	snprintf(l, sizeof l, "test-start " ID " %s", WORD[two]);
	fresh(two ? TWO : ONE);
	wrong_left = 0;
	b0 = rig_now;
	bool ok = strstr(ask(l), "\"ok\":true") == reply + 1;
	b1 = rig_now;
	told = left_of();
	T_CHECK_MSG(ok, "%s: %s", l, reply);
	return ok;
}

/* A page keeps test `id` alive twice a second, for `ms`. */
static void watch(const char *id, int ms)
{
	char l[60];
	snprintf(l, sizeof l, "test-keep %s", id);
	for (uint64_t end = rig_now + (uint64_t)ms, next = rig_now; rig_now < end; turn(NULL)) {
		if (rig_now < next) continue;
		next = rig_now + 500;
		uint64_t then = rig_now;
		ask(l);
		long is = left_of();
		if (is > 0 && ((long)then + is > (long)b1 + told || (long)rig_now + is < (long)b0 + told)) wrong_left++;
	}
}
static void rest(void) { rig_idle(&R, 3200); }

static void what_they_are(void)
{
	card(WM, 3);                    /* the level of the codec is none of this, whichever it is */
	up(CODEC_WM8960, true); begin(1); watch(ID, 3000); T_EQ(ear.off, 0); T_EQ(ear.peak, 8192); OK("test-stop"); down();
	for (int two = 0; two < 2; two++) {
		T_CASE(two ? "two tones at once: 700 and 1900 Hz, and nothing beside them" : "one tone: 1 kHz, and nothing beside it");
		card(TI, 4);
		up(CODEC_TI3204, true);
		int w = writes();
		OK("get"); T_CHECK_MSG(strstr(reply, "\"mode\":\"\"") && strstr(reply, "\"most_ms\":300000"), "%s", reply);
		begin(two);
		T_CHECK_MSG(strstr(reply, two ? "\"mode\":\"two\"" : "\"mode\":\"one\"") && left_of() > MOST - 400 && left_of() <= MOST, "%s", reply);
		T_CHECK(out.keyed); T_EQ(engine_state(R.eng), ENG_TEST);
		watch(ID, 6000);
		T_CHECK_MSG(strstr(reply, two ? "\"mode\":\"two\"" : "\"mode\":\"one\""), "%s", reply);
		OK("get");
		T_CHECK_MSG(strstr(reply, two ? "\"mode\":\"two\"" : "\"mode\":\"one\"") && strstr(reply, "\"quiet\":false"), "%s", reply);
		T_CHECK_MSG(ear.seconds >= 5 && ear.off == 0, "%d of %d seconds are something else; beside it %.1f dB", ear.off, ear.seconds, ear.worst);
		T_EQ(ear.peak, 8192);                       /* -12 dBFS, the one as the two */
		T_CHECK_MSG(ear.early > 0 && ear.early <= 8192 / 5, "it comes up with a click: %d in the first 2 ms", ear.early);        /* 10 ms up to all of it */
		T_EQ(ear.other, 0);                         /* the other channel of the card stays silent */
		T_CHECK_MSG(ear.first >= b0 + (uint64_t)R.cfg.radios[0].tx_delay_ms, "it begins before the transmitter is up");
		T_EQ(writes(), w);                          /* no level is set for it */
		OK("test-stop");
		down();
	}
}

static void five_minutes(void)
{
	for (int two = 0; two < 2; two++) {
		T_CASE(two ? "two tones, kept alive all the time: five minutes and no more" : "one tone, kept alive all the time: five minutes and no more");
		up(CODEC_TI3204, true);
		begin(two);
		watch(ID, MOST - 2000);
		T_CHECK(out.keyed); T_EQ(engine_state(R.eng), ENG_TEST);
		watch(ID, 12000);                           /* the page goes on asking */
		T_CHECK_MSG(strstr(reply, "\"left_ms\":0,\"ended\":\"time is up\""), "%s", reply);
		T_EQ(wrong_left, 0);                        /* to keep it alive never moved its end */
		T_CHECK(!out.keyed); T_EQ(engine_state(R.eng), ENG_IDLE); T_EQ(out.keyings, 1);
		T_CHECK_MSG(out.keyed_ms >= MOST - 400 && out.keyed_ms <= MOST, "keyed for %d ms", out.keyed_ms);      /* its tail with it */
		T_CHECK_MSG(ear.last && ear.last <= b1 + MOST, "the tone went on for %d ms", (int)(ear.last - b0));
		T_CHECK_MSG(ear.seconds >= MOST / 1000 - 2 && ear.off == 0, "%d of %d seconds are something else; beside it %.1f dB", ear.off, ear.seconds, ear.worst);
		T_EQ(ear.peak, 8192); T_EQ(ear.other, 0);
		watch(ID, 60000);                           /* a minute later */
		T_EQ(out.keyings, 1); T_EQ(ear.again, 0);
		T_EQ(out.coded, 0); T_EQ(out.sent, 0); T_EQ(out.stops, 0);              /* nothing of it went to a link */
		T_CHECK_MSG(!*out.told && !*out.said, "told %s said %s", out.told, out.said);
		OK("test-start " ID2 " one"); OK("test-stop");                          /* the next one is somebody's again */
		down();
	}
}

/* ---- everything that ends it sooner, in the middle of it ---- */
static void by_stop(void)     { OK("test-stop"); }
static void by_nobody(void)   { }
static void by_squelch(void)  { rig_squelch(&R, true); }
static void by_link(void)     { uint8_t pkt[8] = { 0 }; engine_on_net_audio(R.eng, pkt, 3, 0); }
static void by_announce(void) { engine_on_announce_clip(R.eng, calloc(RATE, sizeof(int16_t)), RATE, ANN_TAG_NORMAL); }
static void by_power(void)    { engine_api_service(R.eng, "restart"); int16_t *clip = calloc(RATE, sizeof *clip); engine_on_announce_clip(R.eng, clip, RATE, ANN_TAG_NORMAL); }

static void cut_short(void)
{
	static const struct {
		const char *what;
		void      (*how)(void);
		int         ms;             /* ... later the tone is gone                     */
		const char *why;            /* what the page is told, to the last letter      */
		bool        keys;           /* what came instead has the transmitter then     */
	} BY[] = {
		{ "somebody stops it",              by_stop,     20,         "stopped",                  false },
		{ "nobody keeps it alive any more", by_nobody,   LEASE + 20, "nobody watches it",        false },
		{ "the squelch opens",              by_squelch,  20,         "the squelch opened",       false },
		{ "a talker on a link",             by_link,     20,         "a link wants the channel", true },
		{ "an announcement",                by_announce, 40,         "the channel is wanted",    true },
		{ "a restart is asked for",         by_power,    40,         "the channel is wanted",    true },
	};
	for (size_t i = 0; i < 2 * sizeof BY / sizeof BY[0]; i++) {
		static char name[120];
		int two = (int)(i & 1);
		snprintf(name, sizeof name, "%s in the middle of %s", BY[i / 2].what, two ? "two tones" : "one tone");
		T_CASE(name);
		up(CODEC_TI3204, true);
		if (!begin(two)) { down(); continue; }
		watch(ID, 200000);
		T_CHECK(out.keyed); T_EQ(ear.off, 0);
		uint64_t t = rig_now;
		BY[i / 2].how();
		rig_idle(&R, BY[i / 2].ms);
		if (BY[i / 2].how != by_nobody) T_CHECK(engine_state(R.eng) != ENG_TEST);
		rig_idle(&R, 60);
		T_CHECK_MSG(ear.last <= t + (uint64_t)BY[i / 2].ms + 20, "the tone went on for %d ms", (int)(ear.last - t));
		T_CHECK(engine_state(R.eng) != ENG_TEST);
		rig_idle(&R, TAIL + LOOK);                  /* ... and what came instead has been sent */
		if (!BY[i / 2].keys) T_CHECK_MSG(!out.keyed, "still keyed");
		char want[80];
		snprintf(want, sizeof want, "\"left_ms\":0,\"ended\":\"%s\"", BY[i / 2].why);
		ask("test-keep " ID);                       /* the page that comes back finds it over, and starts nothing */
		T_CHECK_MSG(strstr(reply, want), "%s", reply);
		if (rig_cos_level) rig_squelch(&R, false);
		ear.again = 0;
		int keyings = out.keyings;
		watch(ID, 20000);
		T_EQ(ear.again, 0);
		if (!BY[i / 2].keys) T_EQ(out.keyings, keyings);
		T_EQ(engine_state(R.eng), ENG_IDLE);
		down();
	}

	T_CASE("the program ends in the middle of it");
	up(CODEC_TI3204, true);
	begin(1); watch(ID, 5000);
	uint64_t t = rig_now;
	radioctl_free(C);
	rig_idle(&R, 300);
	T_CHECK(!out.keyed); T_CHECK_MSG(ear.last <= t, "the tone went on for %d ms", (int)(ear.last - t));
	rig_stop(&R);
}

/* ---- and what it has to wait for, or leave alone ---- */
static void not_while(void)
{
	T_CASE("only on a channel that nobody uses");
	card(TI, 6);                                    /* all that a calibration looks at, too */
	up(CODEC_TI3204, true);
	fresh(ONE);
	rig_squelch(&R, true); NO("test-start " ID " one", "in use"); NO("test-start " ID " two", "in use");
	rig_squelch(&R, false); rig_idle(&R, 1000);
	engine_on_net_audio(R.eng, (const uint8_t *)"\0\0\0", 3, 0); NO("test-start " ID " two", "transmitting");
	rig_idle(&R, 3000);
	engine_on_announce_clip(R.eng, calloc(RATE, sizeof(int16_t)), RATE, ANN_TAG_NORMAL); NO("test-start " ID " one", "transmitting");
	rig_idle(&R, 3000);
	engine_set_retune(R.eng, true); NO("test-start " ID " two", "another channel"); engine_set_retune(R.eng, false);
	OK("cal-start " ID2); NO("test-start " ID " one", "calibrated"); OK("cal-stop " ID2);
	rig_idle(&R, 4000);
	T_CHECK_MSG(ear.peak < 100, "%d", ear.peak);    /* no tone was heard for any of these (a packet of a link is not quite silent) */

	T_CASE("one at a time: who comes second changes nothing of the first");
	begin(1); watch(ID, 10000);
	NO("test-start " ID2 " one", "output test is on"); NO("test-start " ID " one", "output test is on"); NO("test-start " ID2, "output test is on");
	NO("level output 100", "output test is on"); NO("channel 433450000 433450000 0 1", "output test is on"); NO("cal-start " ID2, "output test is on");
	OK("test-keep " ID2); T_EQ(left_of(), 0);       /* a number it does not know keeps nothing alive */
	watch(ID, 10000);
	T_EQ(wrong_left, 0); T_EQ(ear.off, 0); T_CHECK_MSG(ear.seconds >= 19, "%d seconds", ear.seconds);
	T_CHECK_MSG(strstr(reply, "\"mode\":\"two\""), "%s", reply);
	T_EQ(out.keyings, 1);
	watch(ID2, 4000);                               /* ... nor does it end it any later than the lease does */
	T_CHECK(!out.keyed); OK("get"); T_CHECK_MSG(strstr(reply, "nobody watches it") && strstr(reply, "\"mode\":\"\""), "%s", reply);

	T_CASE("a moment of rest between two, and the number of the one before is worth nothing");
	rest(); begin(0); OK("test-stop"); NO("test-start " ID2 " two", "Wait a few seconds");
	rest(); OK("test-start " ID2 " two"); uint64_t t = rig_now;
	watch(ID, 5000);
	T_CHECK(!out.keyed); T_CHECK_MSG(ear.last <= t + LEASE + 40, "on for %d ms", (int)(ear.last - t));

	T_CASE("a stop that finds no test leaves alone what is on");
	rest(); rig_clear();
	int16_t *clip = calloc(2 * RATE, sizeof *clip);
	sig_tone(clip, 2 * RATE, 440, -20);
	engine_on_announce_clip(R.eng, clip, 2 * RATE, ANN_TAG_NORMAL);
	rig_idle(&R, 600); OK("test-stop"); T_EQ(engine_state(R.eng), ENG_ANNOUNCE); T_CHECK(out.keyed);
	rig_idle(&R, 3000); T_CHECK_MSG(out.tx_samples > 2 * RATE * 95 / 100, "%d samples of %d", out.tx_samples, 2 * RATE);
	rig_squelch(&R, true); OK("test-stop"); T_EQ(engine_state(R.eng), ENG_RX); rig_squelch(&R, false); rig_idle(&R, 1000);
	engine_on_net_audio(R.eng, (const uint8_t *)"\0\0\0", 3, 0); OK("test-stop"); T_EQ(engine_state(R.eng), ENG_TX); rig_idle(&R, 3000);
	OK("cal-start " ID2); OK("test-stop"); OK("cal-keep " ID2); T_CHECK_MSG(strstr(reply, "\"phase\":\"wait\""), "%s", reply); OK("cal-stop " ID2);
	down();
}

static void asked_wrong(void)
{
	T_CASE("without the owner's leave there is neither");
	up(CODEC_TI3204, false);
	fresh(ONE);
	NO("test-start " ID " one", "switched off"); NO("test-start " ID " two", "switched off");
	OK("get"); T_CHECK_MSG(strstr(reply, "\"allowed\":false") && strstr(reply, "\"mode\":\"\""), "%s", reply);
	OK("test-keep " ID); T_EQ(left_of(), 0);
	rig_idle(&R, 5000);
	T_EQ(out.keyings, 0); T_EQ(ear.peak, 0);
	down();

	T_CASE("only these two, and written like this");
	up(CODEC_TI3204, true);
	static const char *const bad[] = { "test-start " ID " three", "test-start " ID " on", "test-start " ID " ONE", "test-start " ID " one two", "test-start " ID "  one",
		"test-start " ID " one ", "test-start " ID " ", "test-start " ID " 1", "test-start " ID "one", "test-start one " ID, "test-start one", "test-start " ID " one\t",
		"test-start " ID " two 999999", "test-keep " ID " one", "test-stop " ID, "test-start " ID " twofold" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) NO(bad[i], "Bad request");
	rig_idle(&R, 1000);
	T_EQ(out.keyings, 0); T_EQ(ear.peak, 0);

	T_CASE("who asked has gone before it was their turn: nothing starts with nobody there");
	static const char *const gone[] = { "test-start " ID " one\n", "test-start " ID " two\n", "test-start " ID "\n" };
	for (int k = 0; k < 3; k++) {
		fresh(ONE);
		int fd = client(gone[k]);
		T_CHECK(fd >= 0);
		close(fd);
		rig_idle(&R, 100);                              /* (it is looked after in turn(), not here) */
		for (int i = 0; i < 100; i++) turn(NULL);
		T_EQ(out.keyings, 0); T_EQ(ear.peak, 0); T_EQ(engine_state(R.eng), ENG_IDLE);
	}

	T_CASE("a setup service from before there were two: one tone for five seconds, as it knows it");
	rest();
	fresh(ONE);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"max_ms\":5000"), "%s", reply);      /* it takes no more than 60000 there */
	OK("test-start " ID); T_CHECK_MSG(left_of() > 4600 && left_of() <= 5000, "%s", reply);
	watch(ID, 8000);
	T_CHECK(!out.keyed); T_EQ(ear.off, 0); T_EQ(ear.peak, 8192);
	T_CHECK_MSG(out.keyed_ms >= 4600 && out.keyed_ms <= 5000, "keyed for %d ms", out.keyed_ms);
	rest();
	OK("test-start " ID); by_link(); rig_idle(&R, 3000); OK("test-keep " ID);
	T_CHECK_MSG(strstr(reply, "\"ended\":\"a link wants the channel\""), "%s", reply);       /* to the last letter */
	down();
}

/* ---- what else goes on in five minutes ---- */
static void meanwhile(void)
{
	T_CASE("a talkgroup that was selected goes home after the test, not in the middle of it");
	up(CODEC_TI3204, true);
	R.cfg.node.linger_sec = 10;
	command_action_t a = { .type = CMD_SELECT_TG, .slot = 1, .tg = 1234 };
	engine_api_command(R.eng, &a, "api");
	rig_idle(&R, 2000);
	rig_clear();
	begin(0); watch(ID, 60000);
	T_CHECK(out.keyed); T_EQ(ear.off, 0);
	T_CHECK_MSG(!*out.told && !*out.said, "told %s said %s", out.told, out.said);
	OK("test-stop"); rig_idle(&R, 1000);
	T_CHECK_MSG(strstr(out.told, "svxlink 8|"), "told %s", out.told);
	down();

	T_CASE("a call that comes in finds the channel in use, as it does in an over");
	up(CODEC_TI3204, true);
	begin(1); watch(ID, 5000);
	int rung = t_log_count("but busy");
	engine_on_incoming_call(R.eng, 1, "Q0CALL");
	watch(ID, 5000);
	T_EQ(t_log_count("but busy"), rung + 1); T_EQ(engine_state(R.eng), ENG_TEST); T_EQ(ear.off, 0);
	T_CHECK_MSG(ear.seconds >= 9 && !*out.said, "%d seconds, said %s", ear.seconds, out.said);
	OK("test-stop"); rig_idle(&R, 3000); T_EQ(engine_state(R.eng), ENG_IDLE); T_CHECK(!*out.said);     /* nor does it ring afterwards */
	down();

	T_CASE("the audio meter of the Control page has it like every sound that goes out: sample for sample, and not a moment longer");
	up(CODEC_TI3204, true);
	if (begin(1)) {
		audio_tap_t t;
		int got = 0, with = 0, unlike = 0, loud = 0;
		T_CHECK(audio_tap_enable(R.audio, 0, true));
		n_tape = 0; taping = true;
		for (int i = 0; i < 300; i++) {                     /* three seconds of the test, its end, and what comes after */
			if (i == 150) OK("test-stop");
			turn(NULL);
			if (i < 150 && i % 25 == 0) OK("test-keep " ID);
			for (; audio_tap_take(R.audio, 0, &t); got++) {
				const int16_t *card = tape[got % TAPE];
				with += t.tx;
				if (t.tx && (t.frames != PERIOD || memcmp(t.out, card, sizeof tape[0]))) unlike++;
				for (int k = 0; k < PERIOD && !t.tx; k++) if (card[k]) { loud++; break; }
			}
		}
		taping = false;
		audio_tap_enable(R.audio, 0, false);
		T_CHECK_MSG(got == n_tape && with >= 150 && got - with >= 100, "%d of %d periods, %d with output", got, n_tape, with);
		T_EQ(unlike, 0); T_EQ(loud, 0);
	}
	down();

	T_CASE("the sound card stands still: the transmitter does not wait for it, and a longer tail is in the five minutes, too");
	for (int tail = 100; tail <= 900; tail += 800) {
		up(CODEC_TI3204, true);
		R.cfg.radios[0].tx_tail_ms = tail;
		if (!begin(1)) { down(); continue; }
		uint64_t t = rig_now;
		while (out.keyed && rig_now < t + 2 * MOST) {
			rig_now += 20;
			engine_test_keep(R.eng, rig_now);
			engine_tick(R.eng, rig_now);
			radio_tick(R.mgr, rig_now);
		}
		T_CHECK_MSG(!out.keyed && (int)(rig_now - b0) <= MOST && (int)(rig_now - b0) > MOST - 400, "%d ms with a tail of %d", (int)(rig_now - b0), tail);
		down();
	}

	T_CASE("the main thread hangs: the tone ends all the same, 0.1 s and the tail before the five minutes, to the sample");
	for (int tail = 100; tail <= 110; tail += 10) {             /* with the end of a period of the sound card, and in the middle of one */
		up(CODEC_TI3204, true);
		R.cfg.radios[0].tx_tail_ms = tail;
		if (begin(0)) {
			watch(ID, 1000);
			uint64_t t = rig_now;
			for (int i = 0; i < 2 * MOST / 20; i++) { rig_play_only(&R); rig_now += 20; }
			T_CHECK_MSG(ear.last > t && ear.last <= b1 + MOST, "the tone went on for %d ms", (int)(ear.last - b0));
			T_EQ(ear.len, (long)(MOST - 100 - tail) * RATE / 1000);
			T_EQ(ear.off, 0); T_EQ(ear.again, 0);
		}
		down();
	}

#ifdef ENGINE_TEST_LOOK_MS
	T_CASE("the engine's own limit: whoever asks it for more than five minutes gets five minutes");
	static const int more[] = { MOST + 1, 2 * MOST, INT_MAX };
	for (size_t i = 0; i < sizeof more / sizeof more[0]; i++) {
		up(CODEC_TI3204, true);
		fresh(ONE);
		T_EQ(engine_test_start(R.eng, TONE_ONE, more[i], rig_now), TEST_OK);
		T_CHECK_MSG(engine_test_left_ms(R.eng, rig_now) <= MOST, "%d ms are left", engine_test_left_ms(R.eng, rig_now));
		uint64_t t = rig_now;
		while (out.keyed && rig_now < t + 2 * MOST) { engine_test_keep(R.eng, rig_now); rig_idle(&R, 20); }
		T_CHECK_MSG(!out.keyed && out.keyed_ms > MOST - 400 && out.keyed_ms <= MOST, "keyed for %d ms", out.keyed_ms);
		down();
	}
#endif
}

int main(void)
{
	for (int k = 0; k < N_HZ; k++)
		for (int i = 0; i < RATE; i++) { double x = 2 * M_PI * HZ[k] * i / RATE; sn[k][i] = sin(x); cs[k][i] = cos(x); }
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	rig_heard = listen_to;
	ear.want = ONE;
	what_they_are();
	five_minutes();
	cut_short();
	not_while();
	asked_wrong();
	meanwhile();
	rig_heard = NULL;
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	return t_done("tone");
}
