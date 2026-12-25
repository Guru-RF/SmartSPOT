/* test_cal.c — the calibration of the input gain: what is taken for speech and how loud it is, how long it
 * takes, what it sets on which codec, and that nothing else happens meanwhile. The real calibrate.c, audio.c,
 * engine.c, levels.c and radioctl.c on the stand-ins of rig.c; recorded speech (speech/), made-up noise. */
#include "page.h"
#include "calibrate.h"
#include "util.h"

#include <math.h>

#define S20 (RATE * 20)

static const char *const VOICES[] = { "cmu_us_bdl_arctic_a0005.wav", "cmu_us_clb_arctic_a0003.wav",
                                      "cmu_us_rms_arctic_a0009.wav", "cmu_us_slt_arctic_a0002.wav" };
static int16_t talk[S20 + RATE], work[S20 + RATE], noise[S20];

/* 21 s of somebody talking, the sentence over and over */
static void voice(int16_t *to, int which, double db)
{
	int16_t *v;
	int n = sig_wav(VOICES[which], &v);
	for (int i = 0; i < S20 + RATE; i++) to[i] = v[i % n];
	free(v);
	sig_gain(to, S20 + RATE, db);
}

/* ---- the measurement alone ---- */
static cal_result_t judged(const int16_t *pcm, int n, voicegate_sound_t sound)
{
	cal_result_t r;
	calmeter_t *m = calmeter_new(RATE, PERIOD, 60000);
	calmeter_begin(m);
	for (int i = 0; i + PERIOD <= n; i += PERIOD) calmeter_push(m, pcm + i, PERIOD, i == 0, sound);
	calmeter_judge(m, &r);
	calmeter_free(m);
	return r;
}

static void measuring(void)
{
	T_CASE("speech, loud and soft: it is brought to where it belongs, with headroom");
	for (int k = 0; k < 4; k++)
		for (int g = -24; g <= 0; g += 6) {
			voice(work, k, g);
			cal_result_t r = judged(work, S20, VG_SOUND);
			T_CHECK_MSG(r.verdict == CAL_OK, "%s at %d dB: %d, %d ms", VOICES[k], g, r.verdict, r.voice_ms);
			sig_gain(work, S20, r.change_db);
			cal_result_t a = judged(work, S20, VG_SOUND);
			T_CHECK_MSG(a.loud_db <= -8.5 && a.loud_db >= -12 && a.top_db <= -2.9 && !a.clipped,
			            "%s at %d dB, %+.1f: loud %.1f top %.1f", VOICES[k], g, r.change_db, a.loud_db, a.top_db);
		}
	T_CASE("what is no voice has no level");
	T_EQ(judged(work, 0, VG_SOUND).verdict, CAL_NO_CARRIER);
	memset(work, 0, sizeof work);
	T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
	for (int d = -50; d <= -10; d += 10) {
		memset(work, 0, sizeof work); sig_noise(work, S20, d); T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
		memset(work, 0, sizeof work); sig_fm_noise(work, S20, d); T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
		memset(work, 0, sizeof work); sig_tone(work, S20, 1000, d); T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
		memset(work, 0, sizeof work); sig_tone(work, S20, 88.5, d); sig_fm_noise(work, S20, -50);
		T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
	}
	memset(work, 0, sizeof work);
	for (int i = 0; i < 100; i++) sig_dtmf(work + i * RATE / 5, RATE / 10, "147*2580369#"[i % 12], -10);
	T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_NO_VOICE);
	voice(work, 1, -10);
	T_EQ(judged(work, S20, VG_DIGIT).verdict, CAL_NO_VOICE);        /* what the decoder calls a digit is none, whatever it is */

	T_CASE("too little of a voice");
	voice(work, 1, -10);
	memset(work + 3 * RATE, 0, sizeof work - 3 * RATE * sizeof work[0]);
	T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_LITTLE);
	T_CASE("clipped speech has no level");
	for (int k = 0; k < 4; k++) { voice(work, k, 15); T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_CLIPPED); }
	T_CASE("speech in noise");
	for (int k = 0; k < 4; k++) {
		voice(work, k, -10); sig_fm_noise(work, S20, -25);
		cal_result_t r = judged(work, S20, VG_SOUND);
		T_CHECK_MSG(r.verdict == CAL_NOISY || r.verdict == CAL_LITTLE, "%s: %d", VOICES[k], r.verdict);
		T_EQ(r.change_db, 0.0);
		voice(work, k, -10); sig_fm_noise(work, S20, -50);
		T_EQ(judged(work, S20, VG_SOUND).verdict, CAL_OK);
	}
	T_CASE("the squelch's own click and the noise it closes on do not count");
	voice(work, 1, -20);
	double want = judged(work, S20, VG_SOUND).change_db;
	for (int i = 0; i < RATE / 10; i++) work[i] = work[S20 - 1 - i] = i % 2 ? 32767 : -32768;
	cal_result_t r = judged(work, S20, VG_SOUND);
	T_CHECK_MSG(r.verdict == CAL_OK && fabs(r.change_db - want) < 0.5, "%d %.1f %.1f", r.verdict, r.change_db, want);
	for (int i = 0; i < 2; i++) work[5 * RATE + i * 3 * RATE] = 32767;      /* a click in the middle */
	r = judged(work, S20, VG_SOUND);
	T_CHECK_MSG(r.verdict == CAL_OK && fabs(r.change_db - want) < 0.5, "%d %.1f %.1f", r.verdict, r.change_db, want);
	T_CASE("one loud syllable keeps the headroom");
	voice(work, 1, -20); voice(talk, 1, -4);
	memcpy(work + 8 * RATE, talk, RATE * sizeof *work);
	r = judged(work, S20, VG_SOUND);
	T_CHECK_MSG(r.verdict == CAL_OK && r.change_db + r.top_db <= -2.99 && r.top_db > -10, "%.1f %.1f", r.change_db, r.top_db);
	T_CASE("a few peaks far above the rest: they stay below clipping, too");
	voice(work, 1, -20);
	for (int i = 0; i < 6; i++) work[(3 + i) * RATE] = -14000;
	r = judged(work, S20, VG_SOUND);
	T_CHECK_MSG(r.verdict == CAL_OK && fabs(r.change_db + r.top_db - CAL_TOP_DB) < 0.01 && r.change_db + r.loud_db < CAL_LOUD_DB - 1, "%.1f loud %.1f top %.1f", r.change_db, r.loud_db, r.top_db);
	T_CASE("digits between the words do not count");
	voice(work, 1, -20);
	want = judged(work, S20, VG_SOUND).change_db;
	calmeter_t *d = calmeter_new(RATE, PERIOD, 60000);
	calmeter_begin(d);
	for (int i = 0; i + PERIOD <= S20; i += PERIOD) {
		bool digit = i / PERIOD % 100 >= 90;            /* 200 ms of every 2 s */
		if (digit) { memset(work + i, 0, PERIOD * sizeof *work); sig_dtmf(work + i, PERIOD, '5', -3); }
		calmeter_push(d, work + i, PERIOD, i == 0, digit ? VG_DIGIT : VG_SOUND);
	}
	calmeter_judge(d, &r);
	T_CHECK_MSG(r.verdict == CAL_OK && fabs(r.change_db - want) < 0.6, "%d %.1f %.1f", r.verdict, r.change_db, want);
	T_CASE("what was heard in one over says nothing of the next");
	calmeter_begin(d);
	voice(work, 1, -20);
	int last = 0;
	for (int i = 0, was = 0; i + PERIOD <= 5 * RATE; i += PERIOD) {       /* up to the middle of a word */
		calmeter_push(d, work + i, PERIOD, i == 0, VG_SOUND);
		if (calmeter_voice_ms(d) > was) last = i + PERIOD;
		was = calmeter_voice_ms(d);
	}
	calmeter_begin(d);
	for (int i = 0; i < last; i += PERIOD) calmeter_push(d, work + i, PERIOD, i == 0, VG_SOUND);
	int ms = calmeter_voice_ms(d);
	memset(work, 0, sizeof work); sig_noise(work, RATE, -80);
	for (int i = 0; i < RATE; i += PERIOD) calmeter_push(d, work + i, PERIOD, i == 0, VG_SOUND);
	T_EQ(calmeter_voice_ms(d), ms);
	calmeter_free(d);
	T_CASE("clipped blocks are told as they come, a little late; the squelch's own at both ends of an over are not");
	d = calmeter_new(RATE, PERIOD, 60000);
	calmeter_begin(d);
	for (int over = 0; over < 2; over++)
		for (int b = 0; b < 50; b++) {
			bool crash = b < 9 || b >= 45, loud = b >= 20 && b < 25;
			for (int i = 0; i < PERIOD; i++) work[i] = (int16_t)((i % 2 ? 1 : -1) * (crash || (loud && over) ? 32767 : loud ? 20000 : 300));
			calmeter_push(d, work, PERIOD, b == 0, VG_SOUND);
			T_EQ(calmeter_clipped(d), over * (b < 25 ? 0 : b < 30 ? b - 24 : 5));
			T_EQ(calmeter_hot(d), over * 5 + (b < 25 ? 0 : b < 30 ? b - 24 : 5));
		}
	calmeter_begin(d);
	T_EQ(calmeter_clipped(d) + calmeter_hot(d), 0);
	calmeter_free(d);
	T_CASE("a measurement that goes on and on");
	calmeter_t *m = calmeter_new(RATE, PERIOD, 1000);
	calmeter_begin(m);
	for (int i = 0; i < S20; i += PERIOD) calmeter_push(m, work + i, PERIOD, false, VG_SOUND);
	T_CHECK(calmeter_carrier_ms(m) >= 1000 && calmeter_carrier_ms(m) < 1100);
	calmeter_begin(m);
	T_EQ(calmeter_carrier_ms(m) + calmeter_voice_ms(m), 0);
	calmeter_free(m);
}

/* ---- the codecs ---- */
static void steps(void)
{
	config_t c;
	int v;
	double db, b;
	bool ch;
	rig_defaults(&c);
	T_CASE("decibels on a TLV320AIC3204: half of one a step");
	card(TI, 6);
	T_CHECK(!levels_cal_refused("hw:0", CODEC_TI3204));
	static const struct { double ask, got, beyond; int v; } ti[] = {
		{ 6, 6, 0, 45 }, { 6.4, 6, 0, 45 }, { -3, -3, 0, 27 }, { -3.2, -3.5, 0, 26 }, { 0.3, 0, 0, 33 },
		{ 23.5, 23.5, 0, 80 }, { 30, 23.5, 6.5, 80 }, { -20, -16.5, -3.5, 0 } };
	for (int i = 0; i < 8; i++) {
		db = ti[i].ask;
		T_CHECK(levels_input_by("hw:0", CODEC_TI3204, &c, &db, &v, &b));
		T_CHECK_MSG(v == ti[i].v && fabs(db - ti[i].got) < 1e-6 && fabs(b - ti[i].beyond) < 1e-6, "%.1f: %d %.2f %.2f", ti[i].ask, v, db, b);
	}
	T_CASE("decibels on a WM8960: three quarters a step, and its percentages");
	card(WM, 3);
	WM[0].v[0] = WM[0].v[1] = 12;                   /* 20 % */
	T_CHECK(!levels_cal_refused("hw:0", CODEC_WM8960));
	for (int up = -9; up <= 47; up++) {             /* 5 %: step 3; 95 %: step 59 */
		db = up * 0.75 + 0.1;
		T_CHECK(levels_input_by("hw:0", CODEC_WM8960, &c, &db, &v, &b));
		T_CHECK_MSG(63 * v / 100 == 12 + up && fabs(db - up * 0.75) < 1e-6 && b == 0.0, "%d: %d %.2f", up, v, db);
		T_EQ(levels_set("hw:0", CODEC_WM8960, LEVEL_INPUT, &c, v, &ch), 0);
		T_EQ(WM[0].v[0], 12 + up);
		WM[0].v[0] = WM[0].v[1] = 12;
	}
	db = 40; levels_input_by("hw:0", CODEC_WM8960, &c, &db, &v, &b);
	T_CHECK_MSG(63 * v / 100 == 59 && fabs(b - 4.75) < 1e-6, "%d %.2f", v, b);
	T_CHECK(!levels_input_by("hw:0", CODEC_UNKNOWN, &c, &db, &v, &b));

	T_CASE("a card that is not as it has to be");
#define REFUSED(codec, word) do { const char *w_ = levels_cal_refused("hw:0", codec); T_CHECK_MSG(w_ && strstr(w_, word), "%s", w_ ? w_ : "(it may)"); } while (0)
	REFUSED(CODEC_UNKNOWN, "none whose levels"); REFUSED(CODEC_TI3204, "none whose levels");
	WM[2].v[0] = 3; REFUSED(CODEC_WM8960, "(ALC)"); WM[2].v[0] = 0;
	WM[0].max = 31; REFUSED(CODEC_WM8960, "other steps"); WM[0].max = 63;
	WM[0].v[1] = 13; REFUSED(CODEC_WM8960, "both channels"); WM[0].v[1] = 12;
	card(TI, 6);
	TI[4].v[0] = 1; REFUSED(CODEC_TI3204, "(AGC)"); TI[4].v[0] = 0;
	TI[5].v[0] = 1; REFUSED(CODEC_TI3204, "(AGC)"); TI[5].v[0] = 0;
	TI[3].v[1] = 20; REFUSED(CODEC_TI3204, "0 dB"); TI[3].v[1] = 24;
	TI[0].max = 119; REFUSED(CODEC_TI3204, "other steps"); TI[0].max = 95;
	card(TI, 5); REFUSED(CODEC_TI3204, "all the controls");
	rig_no_card = true; REFUSED(CODEC_TI3204, "none whose levels"); rig_no_card = false;
	T_EQ(writes(), 0);
}

/* ---- all of it ---- */

static int  at_pos;             /* where the talker is in talk[] */
static bool talking;
static int  keep_every = 600;   /* ms between two questions of the page; 0: it is gone */
static uint64_t asked_at;
static char first_word[12];     /* busy words seen that were none of those expected */

static double more;             /* dB the talker is louder than talk[]: at the codec's input, where nothing clips yet */
/* what the converter gets: the talker, through the gain the codec had when it was recorded, four periods ago */
static double gain_db(void)
{
	static long past[5];
	for (int i = 4; i > 0; i--) past[i] = past[i - 1];
	past[0] = rig_ctls[0].v[0];
	return more + (rig_ctls == TI ? 0.5 * (double)(past[4] - 33) : 0.75 * (double)(past[4] - 12));
}
static const int16_t *heard(void)
{
	static int16_t p[PERIOD];
	double db = gain_db();
	if (!talking) return NULL;
	memcpy(p, talk + at_pos, sizeof p);
	at_pos = (at_pos + PERIOD) % (S20 + RATE - RATE % PERIOD - PERIOD);
	sig_gain(p, PERIOD, db);
	return p;
}
/* what the page hears to one line, while the talker goes on */
static const char *say(const char *line)
{
	char l[200];
	size_t n = 0;
	snprintf(l, sizeof l, "%s\n", line);
	int fd = client(l);
	reply[0] = '\0';
	for (int i = 0; i < 100 && fd >= 0; i++) {
		turn(heard());
		ssize_t k = read(fd, reply + n, sizeof reply - 1 - n);
		if (k == 0) break;
		if (k > 0) { n += (size_t)k; reply[n] = '\0'; }
	}
	if (fd >= 0) close(fd);
	return reply;
}
static void go_on(int ms, bool job)
{
	for (uint64_t end = rig_now + (uint64_t)ms; rig_now < end;) {
		const char *b = engine_busy(R.eng, rig_now);
		if (job && (!b || (strcmp(b, "radio") && strcmp(b, "receiving"))) && !first_word[0]) snprintf(first_word, sizeof first_word, "%s", b ? b : "(none)");
		if (keep_every && rig_now - asked_at >= (uint64_t)keep_every) { asked_at = rig_now; say("cal-keep " ID); }
		else turn(heard());
	}
}
#define ALL 26000               /* turning the gain down to the talker, and the 20 seconds */
static int  others(void) { return writes() - rig_ctls[0].writes; }      /* writes to anything but the input gain */
static const char *note(void)
{
	static char f[300];
	util_state_path(R.cfg.reflector[0].state_dir, "cal_input", f, sizeof f);
	return f;
}
static bool noted(const char *text)
{
	char t[64] = "";
	FILE *f = fopen(note(), "r");
	if (!f) return false;
	if (!fgets(t, sizeof t, f)) t[0] = 0;
	fclose(f);
	return !text || !strcmp(t, text);
}
static void key(bool on) { talking = on; rig_squelch(&R, on); }
static bool phase(const char *p) { char w[40]; snprintf(w, sizeof w, "\"phase\":\"%s\"", p); return strstr(say("cal-keep " ID), w) != NULL; }
static int  number(const char *name) { char w[40]; snprintf(w, sizeof w, "\"%s\":", name); const char *p = strstr(reply, w); return p ? atoi(p + strlen(w)) : -1; }
static void begin(void)
{
	first_word[0] = '\0'; asked_at = rig_now;
	T_CHECK_MSG(strstr(say("cal-start " ID), "\"ok\":true,\"phase\":\"wait\",\"left_ms\":30000,\"measure_ms\":20000"), "%s", reply);
}
/* ends with nothing changed, the engine its own again, and the next over a normal one */
static void as_before(int line, long gain, int w)
{
	T_CHECK_MSG(rig_ctls[0].v[0] == gain && rig_ctls[0].v[1] == gain, "line %d: gain %ld, was %ld", line, rig_ctls[0].v[0], gain);
	T_CHECK_MSG(others() == w, "line %d: %d writes to others, were %d", line, others(), w);
	T_CHECK_MSG(!noted(NULL), "line %d: the note is still there", line);
	if (rig_cos_level) key(false);
	talking = false;
	more = 0;
	go_on(1500, false);
	T_CHECK_MSG(rig_ctls[0].v[0] == gain, "line %d: gain %ld a while later, was %ld", line, rig_ctls[0].v[0], gain);
	T_CHECK_MSG(engine_quiet(R.eng), "line %d: not quiet", line);
	T_CHECK_MSG(out.sent == 0 && out.keyings == 0 && out.n_digits == 0 && out.stops == 0, "line %d: sent %d keyed %d digits %s", line, out.sent, out.keyings, out.digits);
	key(true); go_on(4000, false); key(false); go_on(1500, false);
	T_CHECK_MSG(out.sent > 100 && out.stops == 1, "line %d: the next over: %d frames, %d ends", line, out.sent, out.stops);
	go_on(31000, false);
	T_CHECK_MSG(!engine_busy(R.eng, rig_now), "line %d: still busy: %s", line, engine_busy(R.eng, rig_now));
	rig_clear();
}

static void through(rig_ctl_t *k, int n, codec_t codec, const char *keyname)
{
	T_CASE(codec == CODEC_TI3204 ? "20 seconds on a TLV320AIC3204" : "20 seconds on a WM8960");
	card(k, n);
	long old = codec == CODEC_TI3204 ? 33 : 12;
	k[0].v[0] = k[0].v[1] = old;
	int at_first = k[0].writes;
	up(codec, true);
	keep_every = 600;
	voice(talk, 1, -15);                            /* loud syllables at about -20 dBFS */
	OK("get"); T_CHECK_MSG(strstr(reply, "\"cal\":{\"on\":false,\"stuck\":false}"), "%s", reply);
	T_EQ(k[0].writes, at_first);                    /* a start and a look change no gain */
	int w = others();
	long least, top;
	double step;
	T_CHECK(levels_input_range(codec, &least, &top, &step));
	T_CHECK(top == (codec == CODEC_TI3204 ? 80 : 59) && least == (codec == CODEC_TI3204 ? 0 : 3));
	begin();
	T_CHECK_MSG(k[0].v[0] == top && k[0].v[1] == top, "it listens at %ld", k[0].v[0]);
	T_CHECK(noted(codec == CODEC_TI3204 ? "tlv320aic3204 33\n" : "wm8960 12\n"));
	go_on(5000, true);
	T_EQ(k[0].v[0], top);
	T_CHECK(phase("wait")); T_EQ(number("voice_ms"), 0);
	uint64_t t0 = rig_now;
	key(true);
	go_on(5000, true);                              /* too loud for the highest gain: it goes down, twice or three times */
	T_CHECK(phase("measure"));
	int downs = number("downs");
	long with = k[0].v[0];
	T_CHECK_MSG(downs >= 2 && downs <= 4 && with == top - downs * (codec == CODEC_TI3204 ? 12 : 8), "%d times down to %ld", downs, with);
	t0 = rig_now + (uint64_t)number("left_ms") - CAL_MEASURE_MS;
	go_on(14000, true);
	T_CHECK(phase("measure")); T_CHECK(number("voice_ms") > CAL_NEED_MS);
	T_CHECK(number("downs") == downs && k[0].v[0] == with && number("gain") == with);       /* and stays there */
	OK("get"); T_CHECK_MSG(strstr(reply, "\"cal\":{\"on\":true,\"stuck\":false},\"quiet\":false"), "%s", reply);
	T_CHECK_MSG(strstr(reply, codec == CODEC_TI3204 ? "\"input\":{\"value\":33," : "\"input\":{\"value\":20,"), "nobody is told that gain as the one that is set: %s", reply);
	while (phase("measure")) { }
	T_CHECK_MSG(rig_now - t0 >= 20000 && rig_now - t0 <= 20200, "it took %d ms", (int)(rig_now - t0));
	T_CHECK_MSG(strstr(reply, "\"phase\":\"ready\"") && k[0].v[0] == old && others() == w && noted(NULL), "%s", reply);
	int from = number("from"), to = number("to");
	T_CHECK_MSG(say("cal-apply " ID) && strstr(reply, "\"ok\":true") && strstr(reply, keyname) && number("value") == to, "%s", reply);
	T_CHECK(phase("set"));
	T_EQ(codec == CODEC_TI3204 ? R.cfg.audio.ti_input : R.cfg.audio.capture_pct, codec == CODEC_TI3204 ? -1 : 19);      /* not before it is written down */
	T_CHECK_MSG(strstr(say("cal-done " ID), "\"ok\":true"), "%s", reply);
	T_CHECK_MSG(phase("over") && strstr(reply, "\"why\":\"\"") && number("from") == from && number("to") == to, "%s", reply);
	T_EQ(codec == CODEC_TI3204 ? R.cfg.audio.ti_input : R.cfg.audio.capture_pct, to);
	double db = (codec == CODEC_TI3204 ? 0.5 : 0.75) * (double)(k[0].v[0] - old);
	T_CHECK_MSG(db > 9.5 && db < 13, "%d -> %d: %.1f dB", from, to, db);
	T_EQ(k[0].v[1], k[0].v[0]);
	T_EQ(others(), w);                              /* no other control */
	T_CHECK_MSG(!first_word[0], "busy said \"%s\"", first_word);
	go_on(3000, false);                             /* still talking: that over stays here */
	T_EQ(R.cfg.radios[0].freq_rx_hz, 434925000); T_EQ(R.cfg.radios[0].squelch, 3);
	long now = k[0].v[0];
	as_before(__LINE__, now, w);

	if (codec == CODEC_WM8960) {                    /* #09# left its file, and that one counts at a start */
		char f[300], was[8] = "";
		util_state_path(R.cfg.reflector[0].state_dir, "capture_pct", f, sizeof f);
		FILE *h = fopen(f, "r");
		T_CHECK(h && fgets(was, sizeof was, h) && atoi(was) == to);
		if (h) fclose(h);
	}

	T_CASE("again: it is right as it is");
	begin(); key(true); go_on(ALL, true);
	T_CHECK_MSG(phase("over") && strstr(reply, "\"why\":\"\"") && number("from") == to && number("to") == to, "%s", reply);
	NO("cal-apply " ID, "nothing to be set");
	NO("cal-done " ID, "took too long");
	as_before(__LINE__, now, w);
	if (codec == CODEC_TI3204) {
		T_CASE("half a decibel beside it is right, too");
		k[0].v[0] = k[0].v[1] = now - 1;
		begin(); key(true); go_on(ALL, true);
		T_CHECK_MSG(phase("over") && strstr(reply, "\"why\":\"\"") && number("from") == now - 1 && number("to") == now - 1, "%s", reply);
		as_before(__LINE__, now - 1, w);
	}
	T_CASE("and again, louder");
	voice(talk, 1, -2);
	k[0].v[0] = k[0].v[1] = old;
	begin(); key(true); go_on(ALL, true);
	say("cal-apply " ID); say("cal-done " ID);
	T_CHECK_MSG(k[0].v[0] < old && k[0].v[0] > old - 8, "%ld", k[0].v[0]);
	as_before(__LINE__, k[0].v[0], w);
	down();
}

static void no_level(void)
{
	T_CASE("nobody keys up: half a minute");
	card(TI, 6);
	TI[0].v[0] = TI[0].v[1] = 33;
	up(CODEC_TI3204, true);
	keep_every = 600;
	voice(talk, 1, -15);
	int w = others();
#define ENDS_AT(word, g) do { T_CHECK_MSG(phase("over") && strstr(reply, word), "%s", reply); as_before(__LINE__, g, w); } while (0)
#define ENDS(word) do { T_CHECK_MSG(phase("over") && strstr(reply, word), "%s", reply); as_before(__LINE__, 33, w); } while (0)
	begin(); go_on(29800, true); T_CHECK(phase("wait")); go_on(400, false);
	ENDS("Nothing was received");
	T_CASE("a carrier without a voice");
	begin(); key(true); talking = false; go_on(30400, false); ENDS("no voice was heard");
	T_CASE("noise");
	memset(talk, 0, sizeof talk); sig_fm_noise(talk, S20, -20);
	begin(); key(true); go_on(30400, false);
	T_CHECK_MSG(phase("over") && strstr(reply, "no voice was heard"), "%s", reply);
	voice(talk, 1, -15); as_before(__LINE__, 33, w);
	T_CASE("DTMF: no level, no command either");
	memset(talk, 0, sizeof talk);
	for (int i = 0; i < 100; i++) sig_dtmf(talk + i * RATE / 5, RATE / 10, "*91#*09#"[i % 8], -10);
	begin(); key(true); go_on(30400, false);
	T_CHECK_MSG(phase("over") && strstr(reply, "no voice was heard"), "%s", reply);
	T_EQ(out.said[0], 0);
	voice(talk, 1, -15); as_before(__LINE__, 33, w);
	T_CASE("a few words, then nothing");
	begin(); key(true); go_on(4000, true); T_CHECK(phase("measure")); key(false); go_on(21000, false); ENDS("Too little speech");
	T_CASE("a few words only while the gain still goes down");
	begin(); key(true); go_on(900, true); key(false); go_on(33000, false); T_CHECK(phase("over") && !strstr(reply, "\"why\":\"\"")); as_before(__LINE__, 33, w);
	T_CASE("clipped, whatever the gain");
	more = 45;
	begin(); key(true); go_on(8000, false); ENDS("clipped even at the lowest");
	T_CASE("too weak for the codec");
	TI[0].v[0] = TI[0].v[1] = 78;
	int16_t *keep = noise;
	memcpy(keep, talk, sizeof noise);
	voice(talk, 1, -15 - 22.5 - 12);
	begin(); key(true); go_on(ALL, false);
	T_CHECK_MSG(phase("over") && strstr(reply, "too weak"), "%s", reply);
	key(false); voice(talk, 1, -15 - 22.5);
	as_before(__LINE__, 78, w);
	TI[0].v[0] = TI[0].v[1] = 33;
	voice(talk, 1, -15);
	T_CASE("with pauses, in several overs");
	begin();
	for (int i = 0; i < 6; i++) { key(true); go_on(3500, true); key(false); go_on(700, true); }
	T_CHECK_MSG(phase("ready"), "%s", reply);
	say("cal-stop " ID);
	ENDS("Cancelled");
	down();
}

static void ends(void)
{
	T_CASE("cancelled while it waits, while it measures, when it is ready, when it is set");
	card(TI, 6);
	up(CODEC_TI3204, true);
	keep_every = 600;
	voice(talk, 1, -15);
	int w = others();
	begin(); say("cal-stop " ID); ENDS("Cancelled");
	begin(); key(true); go_on(8000, true); T_CHECK(phase("measure")); T_CHECK(TI[0].v[0] != 33); say("cal-stop " ID);
	T_EQ(TI[0].v[0], 33); T_CHECK(!noted(NULL));       /* at once */
	go_on(3000, false);                             /* goes on talking: not to a link */
	T_EQ(out.sent, 0); T_EQ(out.coded, 0); ENDS("Cancelled");
	begin(); key(true); go_on(ALL, true); T_CHECK(phase("ready")); say("cal-stop " ID); ENDS("Cancelled");
	begin(); key(true); go_on(ALL, true); say("cal-apply " ID); T_CHECK(TI[0].v[0] > 50); say("cal-stop " ID);
	ENDS("Cancelled"); T_EQ(R.cfg.audio.ti_input, -1);
	T_CASE("not written down in time: it goes back");
	begin(); key(true); go_on(ALL, true); say("cal-apply " ID); go_on(CAL_SET_MS + 100, false);
	NO("cal-done " ID, "took too long"); ENDS("not written down"); T_EQ(R.cfg.audio.ti_input, -1);
	begin(); key(true); go_on(ALL, true); go_on(CAL_SET_MS, false); ENDS("not written down");     /* nor is it ready for ever */
	T_CASE("the page is gone");
	begin(); key(true); go_on(4000, true); say("cal-keep " ID); keep_every = 0;
	go_on(CAL_LEASE_MS - 200, true); T_CHECK(!engine_quiet(R.eng));
	key(false); go_on(400, false); T_CHECK(engine_quiet(R.eng));
	ENDS("Nobody asked");
	begin(); key(true); keep_every = 600; go_on(ALL, true); say("cal-apply " ID); keep_every = 0; go_on(CAL_LEASE_MS + 100, false);
	ENDS("Nobody asked"); T_EQ(R.cfg.audio.ti_input, -1);
	keep_every = 600;
	T_CASE("somebody else's number");
	begin(); key(true); go_on(4000, true);
	NO("cal-start " ID2, "being calibrated"); NO("cal-start " ID, "being calibrated");
	NO("cal-keep " ID2, "no such"); NO("cal-apply " ID2, "no such"); NO("cal-done " ID2, "no such"); NO("cal-stop " ID2, "no such");
	T_CHECK(phase("measure")); say("cal-stop " ID); ENDS("Cancelled");
	static const char *const bad[] = { "cal-start", "cal-start 0123", "cal-start " ID "0", "cal-start " ID " 1", "cal-again " ID, "cal-set " ID, "cal- " ID };
	for (int i = 0; i < 7; i++) T_CHECK_MSG(strstr(ask(bad[i]), "\"ok\":false"), "%s: %s", bad[i], reply);
	T_CASE("the sound card stands still");
	begin(); key(true); go_on(3000, true); key(false);
	for (int i = 0; i < 230; i++) {                 /* no audio thread any more */
		rig_now += 20;
		radioctl_tick(C, rig_now);
		engine_tick(R.eng, rig_now);
		if (i == 120) { T_EQ(TI[0].v[0], 33); T_CHECK(!engine_quiet(R.eng)); }  /* something of it could still come */
	}
	T_CHECK(engine_quiet(R.eng));                   /* but not for ever */
	ENDS("sound card gives nothing");
	T_CASE("the codec does not take it, or is another one by then");
	for (int s = 1; s <= 3; s++) {
		begin(); key(true); go_on(ALL, true);
		TI[0].stuck = s;
		T_CHECK_MSG(strstr(say("cal-apply " ID), "\"ok\":false") && strstr(reply, s == 3 ? "did not take back" : "has the one it had"), "%s", reply);
		T_EQ(noted(NULL), s == 3);
		TI[0].stuck = 0;
		if (s == 3) go_on(CAL_AGAIN_MS + 100, false);           /* it is tried again by itself */
		ENDS("did not take");
	}
	begin(); key(true); go_on(ALL, true); TI[0].v[0] = TI[0].v[1] = 40;
	NO("cal-apply " ID, "changed meanwhile"); TI[0].v[0] = TI[0].v[1] = 33; ENDS("changed meanwhile");
	begin(); key(true); go_on(ALL, true); TI[4].v[0] = 1;
	NO("cal-apply " ID, "(AGC)"); TI[4].v[0] = 0; ENDS("(AGC)");
	T_CASE("it does not take it back");
	begin(); key(true); go_on(ALL, true); say("cal-apply " ID); TI[0].stuck = 1; say("cal-stop " ID);
	T_CHECK_MSG(phase("over") && strstr(reply, "Restart the hotspot program") && strstr(reply, "\"stuck\":true"), "%s", reply);
	TI[0].stuck = 0; go_on(CAL_AGAIN_MS + 100, false); as_before(__LINE__, 33, w);
	T_CASE("the program ends");
	begin(); key(true); go_on(ALL, true); say("cal-apply " ID); T_CHECK(TI[0].v[0] > 50);
	radioctl_free(C); T_EQ(TI[0].v[0], 33);
	rig_stop(&R);
	talking = false;

	T_CASE("a WM8960's gain that cannot be written down for the next start");
	card(WM, 3);
	WM[0].v[0] = WM[0].v[1] = 12;
	up(CODEC_WM8960, true);
	begin(); key(true); go_on(ALL, true); say("cal-apply " ID); T_CHECK(WM[0].v[0] > 20);
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "/nowhere/at/all");
	NO("cal-done " ID, "could not be written down");
	T_EQ(WM[0].v[0], 12); T_EQ(R.cfg.audio.capture_pct, 20);
	down();
}

/* ---- the highest gain, and back ---- */
static void boost(void)
{
	T_CASE("a voice that the gain there is leaves below what is taken for one");
	card(TI, 6);
	TI[0].v[0] = TI[0].v[1] = 0;
	up(CODEC_TI3204, true);
	keep_every = 600;
	voice(talk, 1, -15);
	int w = others();
	more = -15;
	begin(); key(true); go_on(22500, true);
	T_CHECK_MSG(phase("ready") && number("from") == 0 && number("to") >= 76 && number("to") <= 80, "%s", reply);
	T_EQ(TI[0].v[0], 0);                            /* and not yet set */
	say("cal-apply " ID); T_CHECK_MSG(strstr(say("cal-done " ID), "\"ok\":true"), "%s", reply);
	long now = TI[0].v[0];
	T_CHECK(now >= 76 && R.cfg.audio.ti_input == now);
	as_before(__LINE__, now, w);
	T_CASE("... and once more: it stays");
	more = -15;
	begin(); key(true); go_on(22500, true);
	T_CHECK_MSG(phase("over") && strstr(reply, "\"why\":\"\"") && number("to") == now, "%s", reply);
	as_before(__LINE__, now, w);

	T_CASE("however loud: the same voice comes out at the same level");
	double step = 0.5, at33 = 0;
	for (int d = 0; d <= 30; d += 10) {
		TI[0].v[0] = TI[0].v[1] = 33;
		more = d - 10;
		begin(); key(true); go_on(ALL + 3000, true);
		T_CHECK_MSG(phase("ready"), "%d dB: %s", d, reply);
		double sum = step * (number("to") - 33) + d;    /* what it makes of it, less what it was louder */
		if (!d) at33 = sum;
		T_CHECK_MSG(fabs(sum - at33) <= 1.01, "%d dB: %.1f, was %.1f", d, sum, at33);
		say("cal-stop " ID); as_before(__LINE__, 33, w);
	}

	T_CASE("somebody who gets louder half way: the 20 seconds begin again, and only these count");
	begin(); key(true); go_on(12000, true); T_CHECK(phase("measure")); T_CHECK(number("left_ms") < 12000);
	long before = TI[0].v[0];
	more = 16; go_on(5000, true);
	T_CHECK_MSG(phase("measure") && number("left_ms") > 15000 && TI[0].v[0] < before, "%s", reply);
	uint64_t t0 = rig_now + (uint64_t)number("left_ms") - CAL_MEASURE_MS;
	while (phase("measure")) { }
	T_CHECK_MSG(rig_now - t0 >= 20000 && rig_now - t0 <= 20200, "%d ms", (int)(rig_now - t0));
	T_CHECK_MSG(phase("ready") && fabs(step * (number("to") - 33) + 16 + 10 - at33) <= 1.01, "%s, %.1f", reply, at33);
	say("cal-stop " ID); as_before(__LINE__, 33, w);

	T_CASE("a little louder for a second, but not clipped: that belongs to it");
	begin(); key(true); go_on(8000, true); T_CHECK(phase("measure"));
	int times = number("downs"), left = number("left_ms");
	more = 6; go_on(1500, true); more = 0; go_on(500, true);
	T_CHECK_MSG(phase("measure") && number("downs") == times && number("left_ms") < left - 1900, "%s", reply);
	say("cal-stop " ID); as_before(__LINE__, 33, w);
	T_CASE("... and then says no more");
	begin(); key(true); go_on(8000, true); T_CHECK(phase("measure"));
	more = 25; go_on(700, true); key(false); go_on(33000, false);
	ENDS("Too little speech");
	T_CASE("louder again and again: it has an end");
	more = -15; begin(); t0 = rig_now;
	go_on(25000, true); key(true);
	int louder = 0;
	while (say("cal-keep " ID) && (strstr(reply, "\"wait\"") || strstr(reply, "\"measure\""))) {
		if (phase("measure") && number("left_ms") < 7000) { more += 16; louder++; go_on(1000, false); }
		go_on(100, false);
	}
	T_CHECK_MSG(louder == 3 && strstr(reply, "again and again"), "%d: %s", louder, reply);
	T_CHECK_MSG(rig_now - t0 <= CAL_TOTAL_MS, "%d ms", (int)(rig_now - t0));
	as_before(__LINE__, 33, w);
	T_CASE("noise that is too loud for the highest gain, and no voice after it");
	memset(talk, 0, sizeof talk); sig_fm_noise(talk, S20, -12);
	begin(); key(true); go_on(5000, false); T_CHECK(phase("wait") && number("downs") > 0 && TI[0].v[0] < 80);
	go_on(26000, false); T_CHECK_MSG(phase("over") && strstr(reply, "no voice was heard"), "%s", reply);
	voice(talk, 1, -15); as_before(__LINE__, 33, w);

	T_CASE("an over right after the end: nothing that was recorded at the other gain goes out");
	begin(); go_on(2000, true); T_EQ(TI[0].v[0], 80);
	say("cal-stop " ID); T_EQ(TI[0].v[0], 33);
	T_CHECK(!engine_quiet(R.eng));                  /* not yet */
	NO("level input 40", "being calibrated");
	rig_squelch(&R, true); talking = true; go_on(3000, false); key(false); go_on(500, false);
	T_EQ(out.sent, 0); T_EQ(out.coded, 0);
	begin(); go_on(2000, true); say("cal-stop " ID); go_on(400, false);
	T_CHECK(engine_quiet(R.eng));
	key(true); go_on(3000, false); key(false); go_on(1500, false);
	double loud = 0;
	for (int i = 0; i < out.n_net; i++) if (abs(out.net[i]) > loud) loud = abs(out.net[i]);
	T_CHECK_MSG(out.sent > 50 && loud > 1000 && loud < 9000, "%d frames, %.0f", out.sent, loud);
	rig_clear(); as_before(__LINE__, 33, w);

	T_CASE("a gain that nobody may set by hand: that one comes back all the same");
	TI[0].v[0] = TI[0].v[1] = 93;
	more = -25; begin(); T_EQ(TI[0].v[0], 80); key(true); go_on(5000, true); say("cal-stop " ID);
	ENDS_AT("Cancelled", 93);
	TI[0].v[0] = TI[0].v[1] = 33;

	T_CASE("the codec does not take the highest gain");
	for (int k = 1; k <= 3; k++) {
		TI[0].stuck = k;
		NO("cal-start " ID, k == 3 ? "did not take back" : "did not take the highest");
		T_EQ(noted(NULL), k == 3);
		OK("get"); T_CHECK_MSG(strstr(reply, k == 3 ? "\"on\":true,\"stuck\":true" : "\"on\":false,\"stuck\":false"), "%s", reply);
		TI[0].stuck = 0;
		if (k == 3) go_on(CAL_AGAIN_MS + 100, false);
		as_before(__LINE__, 33, w);
	}
	T_CASE("... nor a lower one");
	begin(); TI[0].stuck = 2; key(true); go_on(3000, false); TI[0].stuck = 0; go_on(1500, false);
	T_CHECK_MSG(phase("over") && strstr(reply, "did not take"), "%s", reply);
	as_before(__LINE__, 33, w);
	T_CASE("somebody else turns it meanwhile");
	begin(); key(true); go_on(8000, true); TI[0].v[0] = TI[0].v[1] = 50; go_on(ALL - 8000, true);
	ENDS("changed meanwhile");
	T_CASE("there is nowhere to note down what it was: it is not touched");
	char dir[sizeof R.cfg.reflector[0].state_dir];
	memcpy(dir, R.cfg.reflector[0].state_dir, sizeof dir);
	int had = TI[0].writes;
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "/nowhere/at/all");
	NO("cal-start " ID, "could not be noted down"); T_EQ(TI[0].writes, had);
	memcpy(R.cfg.reflector[0].state_dir, dir, sizeof dir);
	as_before(__LINE__, 33, w);

	T_CASE("it does not take its own gain back: the hotspot keeps silent until it does");
	begin(); key(true); go_on(6000, true); TI[0].stuck = 1; say("cal-stop " ID);
	T_CHECK_MSG(phase("over") && strstr(reply, "nothing is received or transmitted until it does") && strstr(reply, "\"stuck\":true"), "%s", reply);
	key(false); go_on(2000, false);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"cal\":{\"on\":true,\"stuck\":true},\"quiet\":false") && strstr(reply, "\"input\":{\"value\":33,"), "%s", reply);
	NO("cal-start " ID2, "did not take back"); NO("level input 33", "did not take back");
	NO("channel 433000000 433000000 0 9", "did not take back"); NO("test-start " ID, "did not take back");
	int16_t *clip = calloc(RATE, sizeof *clip);
	engine_on_announce_clip(R.eng, clip, RATE, ANN_TAG_NORMAL);
	key(true); go_on(5000, false); key(false); go_on(3000, false);
	T_EQ(out.sent, 0); T_EQ(out.coded, 0); T_EQ(out.keyings, 0); T_CHECK(noted("tlv320aic3204 33\n"));
	TI[0].stuck = 0; go_on(CAL_AGAIN_MS + 500, false);
	T_EQ(TI[0].v[0], 33); T_CHECK(!noted(NULL));
	go_on(4000, false); rig_clear();                /* what was to be said is said now */
	as_before(__LINE__, 33, w);

	T_CASE("the program ends while it listens");
	begin(); key(true); go_on(6000, true); T_CHECK(TI[0].v[0] != 33);
	radioctl_free(C); T_EQ(TI[0].v[0], 33); T_CHECK(!noted(NULL));
	rig_stop(&R); talking = false;
}

/* ---- a program that was killed meanwhile ---- */
static void leave_note(const char *text)
{
	FILE *f = fopen(note(), "w");
	if (!f) { perror(note()); exit(2); }
	fputs(text, f);
	fclose(f);
}
static void killed(void)
{
	card(TI, 6);
	up(CODEC_TI3204, true);
	keep_every = 600;
	config_t *c = &R.cfg;
#define AFTER(text, had, set, codec, took, is, left) do { rig_ctls[0].v[0] = rig_ctls[0].v[1] = had; \
	if (codec == CODEC_TI3204) c->audio.ti_input = set; else c->audio.capture_pct = set; \
	if (text[0]) leave_note(text); \
	T_EQ(radioctl_recover(c, "hw:0", codec), took); T_EQ(rig_ctls[0].v[0], is); T_EQ(rig_ctls[0].v[1], is); T_EQ(noted(NULL), left); } while (0)
	T_CASE("killed: the next start gives the codec what it had, also when that is nowhere in the configuration");
	AFTER("tlv320aic3204 33\n", 80, -1, CODEC_TI3204, true, 33, false);
	AFTER("tlv320aic3204 93\n", 80, -1, CODEC_TI3204, true, 93, false);
	T_CASE("what is configured counts");
	AFTER("tlv320aic3204 33\n", 80, 41, CODEC_TI3204, true, 41, false);
	AFTER("rubbish", 80, 41, CODEC_TI3204, true, 41, false);
	T_CASE("no note, or none of this codec: nothing is touched");
	int had = TI[0].writes;
	AFTER("", 80, -1, CODEC_TI3204, true, 80, false);
	AFTER("", 33, 41, CODEC_TI3204, true, 33, false);
	AFTER("rubbish", 33, -1, CODEC_TI3204, true, 33, false);
	AFTER("wm8960 12\n", 33, -1, CODEC_TI3204, true, 33, false);
	AFTER("tlv320aic3204 -4\n", 33, -1, CODEC_TI3204, true, 33, false);
	AFTER("tlv320aic3204 33\n", 70, -1, CODEC_UNKNOWN, true, 70, true);
	T_EQ(TI[0].writes, had);
	down();
	T_CASE("it does not take it: the hotspot starts silent, and is itself again when it does");
	up(CODEC_TI3204, true);
	TI[0].stuck = 1;
	AFTER("tlv320aic3204 33\n", 80, -1, CODEC_TI3204, false, 80, true);
	radioctl_free(C);
	T_CHECK(noted(NULL));
	config_t cfg = R.cfg;                           /* the program again, with what it found out */
	rig_stop(&R);
	R.cfg = cfg;
	R.cfg.audio.gain_lost = true;
	rig_clear();
	rig_start(&R, sw, dev);
	int16_t *clip = calloc(RATE, sizeof *clip);     /* it would like to say that it runs */
	engine_on_announce_clip(R.eng, clip, RATE, ANN_TAG_NORMAL);
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_TI3204);
	voice(talk, 1, -15); more = -23;
	key(true); go_on(4000, false); key(false); go_on(1500, false);
	T_EQ(out.sent, 0); T_EQ(out.coded, 0); T_EQ(out.keyings, 0); T_CHECK(!engine_quiet(R.eng));
	OK("get"); T_CHECK_MSG(strstr(reply, "\"stuck\":true"), "%s", reply);
	TI[0].stuck = 0; go_on(CAL_AGAIN_MS + 500, false);
	T_EQ(TI[0].v[0], 33); T_CHECK(!R.cfg.audio.gain_lost);
	go_on(4000, false); T_EQ(out.keyings, 1); rig_clear();      /* and now it does */
	as_before(__LINE__, 33, others());
	down();
	T_CASE("a WM8960");
	card(WM, 3);
	up(CODEC_WM8960, true);
	AFTER("wm8960 12\n", 59, 20, CODEC_WM8960, true, 12, false);
	AFTER("wm8960 12\n", 59, 50, CODEC_WM8960, true, 31, false);
	AFTER("wm8960 12\n", 59, -1, CODEC_WM8960, true, 12, false);
	down();
}

static void alone(void)
{
	T_CASE("nothing else meanwhile");
	card(TI, 6);
	TI[0].v[0] = TI[0].v[1] = 33;
	up(CODEC_TI3204, true);
	keep_every = 600;
	voice(talk, 1, -15);
	int w = others(), sets = M.sets;
	uint8_t pkt[8] = { 0 };
	begin();
	for (int i = 0; i < 2; i++) {                   /* while it waits, and while it measures */
		NO("level input 40", "being calibrated"); NO("level output 80", "being calibrated");
		NO("channel 433000000 433000000 0 9", "being calibrated"); NO("test-start " ID, "being calibrated");
		engine_on_net_audio(R.eng, pkt, 3, 0);
		int16_t *clip = calloc(RATE, sizeof *clip);
		engine_on_announce_clip(R.eng, clip, RATE, ANN_TAG_NORMAL);
		engine_api_feature(R.eng, "tune");
		go_on(500, true);
		T_EQ(out.keyings, 0); T_EQ(out.said[0], 0);
		if (!i) { key(true); go_on(4000, true); }
	}
	T_EQ(M.sets, sets);
	say("cal-stop " ID); key(false); go_on(6000, false);
	T_CHECK_MSG(out.keyed_ms > 2000 && !out.keyed, "%d ms", out.keyed_ms);    /* what was to be said is said now */
	rig_clear();
	as_before(__LINE__, 33, w);

	T_CASE("the engine by itself lets nothing of it through: no frame, no digit, no answer to a call");
	begin();
	engine_on_digit(R.eng, '*');
	engine_on_incoming_call(R.eng, 0, "Q0TST");
	key(true); go_on(1000, false);
	T_CHECK(!engine_in_call(R.eng));
	for (int g = 0; g < 8; g++) engine_on_radio_rx(R.eng, pkt, 3, (uint8_t)g);
	T_EQ(out.sent, 0); T_EQ(out.coded, 0);
	engine_on_incoming_end(R.eng, 0);
	say("cal-stop " ID); key(false); go_on(300, false);
	T_CHECK(engine_quiet(R.eng));
	go_on(8000, false); rig_clear();
	as_before(__LINE__, 33, w);

	T_CASE("not while something else goes on, and it says what: somebody who is received is no reason (test_live.c)");
	OK("test-start " ID); NO("cal-start " ID2, "output test is on"); OK("test-stop"); go_on(4000, false);
	engine_set_retune(R.eng, true); NO("cal-start " ID, "another channel"); engine_set_retune(R.eng, false);
	engine_api_feature(R.eng, "tune"); NO("cal-start " ID, "#09#");
	go_on(60000, false); rig_clear();
	TI[4].v[0] = 1; NO("cal-start " ID, "(AGC)"); TI[4].v[0] = 0;
	as_before(__LINE__, 33, w);
	T_CASE("without the output test's leave it works all the same, and never keys");
	R.cfg.audio.output_test = false;
	begin(); key(true); go_on(ALL, true); T_CHECK(phase("ready")); say("cal-stop " ID); ENDS("Cancelled");
	down();
	up(CODEC_UNKNOWN, true);
	NO("cal-start " ID, "none whose levels");
	down();

	T_CASE("without the voice gate: the same, and the end of a measured over stays here at a fast re-key");
	rig_defaults(&R.cfg);
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	R.gate = false;
	rig_start(&R, sw, dev);
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_TI3204);
	go_on(400, false); rig_clear();
	begin(); key(true); go_on(5000, true); say("cal-stop " ID); go_on(500, false);
	T_EQ(out.coded, 0);
	rig_buffered = 4 * PERIOD;
	rig_squelch(&R, false); turn(heard()); talking = false; rig_squelch(&R, true);
	for (int i = 0; i < 3; i++) turn(heard());      /* what the card still had of it: not even coded */
	T_EQ(out.coded, 0);
	go_on(3000, false);
	rig_buffered = 0;
	double loud = 0;
	for (int i = 0; i < out.n_net; i++) if (abs(out.net[i]) > loud) loud = abs(out.net[i]);
	T_CHECK_MSG(out.sent > 50 && loud < 200, "%d frames, %.0f", out.sent, loud);
	rig_squelch(&R, false); go_on(3000, false);
	down();
}

int main(void)
{
	measuring();
	steps();
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	through(TI, 6, CODEC_TI3204, "\"ti_input\"");
	through(WM, 3, CODEC_WM8960, "\"capture_pct\"");
	no_level();
	ends();
	boost();
	killed();
	alone();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("cal");
}
