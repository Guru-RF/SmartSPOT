/* test_defaults.c — the radio defaults of the Radio page (image/setup/smartspot_setup/radio.py): the codec's input gain and
 * output level together, in one word on the socket, both or neither, and the volume of the converter with them, which is no
 * level to choose and goes back to where it stays. Both are checked before anything is written, each is
 * read back, and when the second is not taken the first gets back exactly what it had; refused by the same table as each
 * of the two alone (radioctl.h), so that what goes on (the output test, a calibration, #09#, a keyed transmitter, a change
 * of channel, a channel held closed) is never set under, while what is received is no reason to wait. The page is told
 * that the program knows the word; the answer says what the codec reads back. Nothing is keyed, the module is told
 * nothing, and the program's configuration in memory has what the codec has.
 *
 * Real radioctl.c, levels.c, engine.c, serial_worker.c, sa818.c and config.c on the stand-ins of rig.c (the codec's
 * controls in memory, the module on a pseudo-terminal). On a source without them (make defaults-red) the checks fail, not the
 * compiler. */
#include "t.h"
#include "rig.h"
#include "config.h"
#include "levels.h"
#include "radioctl.h"
#include "sa818.h"

#include <stdio.h>
#include <string.h>

#include "page.h"

#define WORD "levels 47 6 tlv320aic3204"
#define BACK "levels 20 9 tlv320aic3204"
#define PROOF "{\"ok\":true,\"changed\":true,\"input\":{\"key\":\"ti_input\",\"value\":47},\"output\":{\"key\":\"ti_lo_gain\",\"value\":6}}"
#ifdef TI_LO_GAIN_0DB
#define LO_GAIN R.cfg.audio.ti_lo_gain
#else   /* a source from before the line-out driver was the level (make defaults-red) */
#define LO_GAIN R.cfg.audio.ti_output
#endif

static rig_ctl_t *const IN = &TI[0], *const CONV = &TI[1], *const LINE = &TI[2];
static void at(int in, int out_) { IN->v[0] = IN->v[1] = in; LINE->v[0] = LINE->v[1] = out_; }
static bool has(int in, int out_) { return IN->v[0] == in && IN->v[1] == in && LINE->v[0] == out_ && LINE->v[1] == out_; }
static void converter(int l, int r) { CONV->v[0] = l; CONV->v[1] = r; }
static bool stays(void) { return CONV->v[0] == 125 && CONV->v[1] == 125; }

/* the TLV320AIC3204 board as it runs with other levels than the defaults: +10 dB in, the line-out driver at +3 dB, and the
 * converter at -1.0 dB, as every start leaves it */
static void ti_up(void)
{
	for (int k = 0; k < 6; k++) TI[k].stuck = TI[k].writes = 0;
	rig_ctl_wrote = NULL;
	at(20, 9);
	converter(125, 125);
	card(TI, 6);
	up(CODEC_TI3204, true);
	R.cfg.audio.ti_input = 20; LO_GAIN = 9;
	module_heard(&M, reply, sizeof reply);
}
/* the program's configuration in memory: as at the start of a case */
static bool cfg_as_it_was(void) { return R.cfg.audio.ti_input == 20 && LO_GAIN == 9; }

/* what the module was told since the last look: nothing but what is asked of it all the time */
static bool module_told_nothing(void)
{
	char h[2048];
	module_heard(&M, h, sizeof h);
	for (char *l = strtok(h, "|"); l; l = strtok(NULL, "|"))
		if (strcmp(l, "RSSI?") && strcmp(l, "AT+DMOREADGROUP")) {
			fprintf(stderr, "the module was told: %s\n", l);
			return false;
		}
	return true;
}

/* asked while a link talks on, a frame of it with every turn: the hotspot transmits all the time */
static const char *ask_talking(const char *line)
{
	uint8_t frame[8] = { 0 };
	char l[200];
	size_t n = 0;
	snprintf(l, sizeof l, "%s\n", line);
	int fd = client(l);
	reply[0] = '\0';
	for (int k = 0; k < 3000 && fd >= 0; k++) {
		engine_on_net_audio(R.eng, frame, 3, 0);
		turn(NULL);
		ssize_t got = read(fd, reply + n, sizeof reply - 1 - n);
		if (got == 0) break;
		if (got > 0) { n += (size_t)got; reply[n] = '\0'; }
		else if (k > 3) t_msleep(5);
	}
	if (fd >= 0) close(fd);
	return reply;
}

static void quiet(void)
{
	for (int t = 0; t < 30000 && !engine_quiet(R.eng); t += 20) turn(NULL);
	T_CHECK(engine_quiet(R.eng));
}

static void both(void)
{
	T_CASE("both at once: set, read back, and the program's configuration has them");
	ti_up();
	OK("get");
	T_CHECK_MSG(strstr(reply, "\"voice_gate\":true,\"both\":true}"), "the page is not told that the program knows the word: %s", reply);
	int w = writes();
	OK(WORD);
	T_CHECK_MSG(!strcmp(reply, PROOF "\n"), "%s", reply);
	T_CHECK(has(47, 6)); T_CHECK(stays());
	T_EQ(writes() - w, 2);                                  /* one write each */
	T_EQ(CONV->writes + TI[3].writes + TI[4].writes + TI[5].writes, 0);     /* the converter has it already; its input side, the AGC: not */
	T_EQ(R.cfg.audio.ti_input, 47); T_EQ(LO_GAIN, 6); T_EQ(R.cfg.audio.ti_output, 125);
	OK("get");
	T_CHECK_MSG(strstr(reply, "\"input\":{\"value\":47,\"min\":0,\"max\":80,\"unit\":\"steps\",\"key\":\"ti_input\",\"db\":23.5,\"db_step\":0.5}"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"output\":{\"value\":6,\"min\":0,\"max\":18,\"unit\":\"steps\",\"key\":\"ti_lo_gain\",\"db\":0.0,\"db_step\":1.0}"), "%s", reply);

	T_CASE("the same again: nothing is written, and it says so");
	w = writes();
	OK(WORD);
	T_CHECK_MSG(!strcmp(reply, "{\"ok\":true,\"changed\":false,\"input\":{\"key\":\"ti_input\",\"value\":47},\"output\":{\"key\":\"ti_lo_gain\",\"value\":6}}\n"), "%s", reply);
	T_EQ(writes(), w);

	T_CASE("one of the two is so already: only the other is written");
	OK("levels 47 3 tlv320aic3204");
	T_CHECK_MSG(strstr(reply, "\"changed\":true,\"input\":{\"key\":\"ti_input\",\"value\":47},\"output\":{\"key\":\"ti_lo_gain\",\"value\":3}"), "%s", reply);
	T_EQ(writes() - w, 1); T_CHECK(has(47, 3)); T_EQ(LO_GAIN, 3);
	OK(BACK); T_CHECK(has(20, 9)); T_EQ(R.cfg.audio.ti_input, 20);

	T_CASE("the converter somewhere else, by hand: it goes back to where it stays, on both channels, and that is a change");
	static const int hand[][2] = { { 139, 139 }, { 104, 104 }, { 125, 139 }, { 0, 125 } };
	for (int k = 0; k < 4; k++) {
		converter(hand[k][0], hand[k][1]);
		R.cfg.audio.ti_output = 139;
		w = writes();
		OK(BACK);                                       /* the two have these already */
		T_CHECK_MSG(strstr(reply, "\"changed\":true,"), "%s", reply);
		T_CHECK(stays()); T_CHECK(has(20, 9)); T_EQ(writes() - w, 1); T_EQ(R.cfg.audio.ti_output, 125);
	}
	converter(139, 139);                                    /* the slider alone is the driver's, and only that */
	OK("level output 3"); T_CHECK(has(20, 3)); T_EQ(CONV->v[0], 139);
	OK(BACK); T_CHECK(stays());
	T_EQ(out.keyings, 0);                                   /* levels never key */
	T_CHECK(module_told_nothing());
	T_EQ(R.cfg.radios[0].squelch, 3); T_EQ(R.cfg.radios[0].ctcss_rx, 12); T_EQ(R.cfg.radios[0].ctcss_tx, 12);
	down();

	T_CASE("the same word on a WM8960, in its percent; the TI's word is not its own");
	card(WM, 3);
	up(CODEC_WM8960, true);
	NO(WORD, "another one");
	T_EQ(writes(), 0);
	OK("levels 30 60 wm8960");
	T_CHECK_MSG(strstr(reply, "\"input\":{\"key\":\"capture_pct\",\"value\":30},\"output\":{\"key\":\"headphone_pct\",\"value\":60}"), "%s", reply);
	T_EQ(R.cfg.audio.capture_pct, 30); T_EQ(R.cfg.audio.headphone_pct, 60);
	NO("levels 30 78 wm8960", "outside");                   /* not above what this board runs with */
	down();
}

static void words(void)
{
	T_CASE("what is not the word is not passed on");
	ti_up();
	static const char *const BAD[] = {
		"levels", "levels ", "levels 33", "levels 33 6", "levels 33 6 ", "levels 33 6 tlv320aic3204 ", "levels 33 6 tlv320aic3204 x",
		"levels  33 6 tlv320aic3204", "levels 33  6 tlv320aic3204", "levels 33 6  tlv320aic3204", "LEVELS 33 6 tlv320aic3204",
		"levels 033 6 tlv320aic3204", "levels 33 06 tlv320aic3204", "levels +33 6 tlv320aic3204", "levels -1 6 tlv320aic3204",
		"levels 33 -6 tlv320aic3204", "levels 33 +6 tlv320aic3204", "levels 33 6 125 tlv320aic3204",
		"levels 33 1250 tlv320aic3204", "levels 33.0 6 tlv320aic3204", "levels 0x21 6 tlv320aic3204", "levels 33 6 TLV320AIC3204",
		"levels 33,6 tlv320aic3204", "levels 33 6tlv320aic3204", "levels33 6 tlv320aic3204", "levels 33 6 tlv320aic3204\t",
		"levels input 33", "level 33 6 tlv320aic3204", "levels 33 6 tlv320aic3204;level output 12" };
	for (int k = 0; k < (int)(sizeof BAD / sizeof BAD[0]); k++) NO(BAD[k], "Bad request");
	T_EQ(writes(), 0); T_CHECK(has(20, 9));

	T_CASE("another codec than the one the page was told of: nothing");
	NO("levels 33 6 wm8960", "another one"); NO("levels 33 6 unknown", "another one"); NO("levels 33 6 tlv320aic3104", "another one");
	T_EQ(writes(), 0);

	T_CASE("outside what may be set: nothing is written, not the one that may be either");
	converter(139, 139);                                    /* nor is the converter */
	NO("levels 81 6 tlv320aic3204", "outside"); NO("levels 33 19 tlv320aic3204", "outside"); NO("levels 33 35 tlv320aic3204", "outside"); NO("levels 33 999 tlv320aic3204", "outside");
	NO("levels 999 6 tlv320aic3204", "outside");
	NO("levels 47 125 tlv320aic3204", "outside");           /* the word of a setup service from before: that was the converter's step */
	NO("levels 47 104 tlv320aic3204", "outside");
	T_EQ(writes(), 0); T_CHECK(has(20, 9)); T_CHECK(cfg_as_it_was());
	LINE->db_step = 0;                                      /* a card that does not say its steps: 0 dB at most */
	NO("levels 33 7 tlv320aic3204", "outside");
	T_EQ(writes(), 0); T_EQ(CONV->v[0], 139);
	OK("levels 20 6 tlv320aic3204"); T_CHECK(has(20, 6)); T_CHECK(stays());
	LINE->db_step = 100;
	down();

	T_CASE("a sound card whose levels are not known here");
	up(CODEC_UNKNOWN, true);
	NO("levels 33 6 unknown", "none whose levels are known"); NO(WORD, "none whose levels are known");
	down();
}

static void input_breaks(rig_ctl_t *k) { if (k == IN) IN->stuck = 2; }

static void neither(void)
{
	T_CASE("the output does not take it: the input gets back what it had, and both are what they were");
	ti_up();
	LINE->stuck = 1;
	NO(WORD, "both are what they were");
	T_CHECK(has(20, 9)); T_EQ(IN->writes, 2);              /* set, and back */
	T_CHECK(cfg_as_it_was());
	LINE->stuck = 2;                                        /* it fails */
	NO(WORD, "both are what they were");
	T_CHECK(has(20, 9));
	T_CHECK(cfg_as_it_was());

	T_CASE("the input does not take it: the output is not touched");
	LINE->stuck = 0; IN->stuck = 1;
	int before = LINE->writes + CONV->writes;
	NO(WORD, "both are what they were");
	T_CHECK(has(20, 9)); T_EQ(LINE->writes + CONV->writes, before);
	IN->stuck = 0;

	T_CASE("the converter does not go back to where it stays: the two are what they were, and so is that");
	for (int s = 1; s <= 2; s++) {
		converter(104, 104);
		CONV->stuck = s;
		NO(WORD, "both are what they were");
		T_CHECK(has(20, 9)); T_EQ(CONV->v[0], 104); T_EQ(CONV->v[1], 104); T_CHECK(cfg_as_it_was());
		CONV->stuck = 0;
	}
	converter(125, 125);

	T_CASE("nor what it had: it says so");
	LINE->stuck = 3;                                        /* one step further, the way back as well */
	NO(WORD, "restart the hotspot program");
	T_EQ(IN->v[0], 20); T_EQ(IN->v[1], 20);                /* the input is back */
	T_CHECK(cfg_as_it_was());
	LINE->stuck = 0; at(20, 9);
	rig_ctl_wrote = input_breaks;                           /* the input takes the new one, and nothing after that */
	LINE->stuck = 1;
	NO(WORD, "restart the hotspot program");
	T_EQ(IN->v[0], 47); T_EQ(LINE->v[0], 9);
	rig_ctl_wrote = NULL;
	T_CHECK(cfg_as_it_was());
	T_EQ(out.keyings, 0);
	down();
}

static void not_now(void)
{
	ti_up();
	T_CASE("the output test is on: not now");
	OK("test-start " ID);
	NO(WORD, "output test is on");
	OK("test-stop");
	quiet();
	T_EQ(writes(), 0);

	T_CASE("while the hotspot transmits a link's over: not now");
	uint8_t frame[8] = { 0 };
	for (int k = 0; k < 25; k++) { engine_on_net_audio(R.eng, frame, 3, 0); turn(NULL); }
	T_CHECK(out.keyed); T_CHECK(engine_uses(R.eng) & ENGINE_TRANSMITTING);
	T_CHECK_MSG(strstr(ask_talking(WORD), "\"ok\":false") && strstr(reply, "transmitting"), "%s", reply);
	T_CHECK_MSG(strstr(ask_talking("level output 6"), "\"ok\":false") && strstr(reply, "transmitting"), "the output level alone: %s", reply);
	T_EQ(writes(), 0);
	for (int k = 0; k < 400 && out.keyed; k++) turn(NULL);
	T_CHECK(!out.keyed);
	quiet();

	T_CASE("while the receive level is calibrated: not now, and the calibration gives back what it had");
	OK("cal-start " ID);
	NO(WORD, "calibrated");
	ask("cal-stop " ID);
	quiet();
	for (int k = 0; k < 100; k++) turn(NULL);
	T_CHECK_MSG(has(20, 9), "%ld %ld", IN->v[0], LINE->v[0]);
	T_EQ(LO_GAIN, 9);

	T_CASE("while the module is set to another channel: not now");
	M.slow_ms = 300;
	int fd = client("channel 433450000 433450000 0 12\n");
	turn(NULL); turn(NULL);
	NO(WORD, "another channel");
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"ok\":true"), "%s", reply);
	M.slow_ms = 0;
	T_CHECK(has(20, 9));

	T_CASE("while the hotspot holds the channel closed: not now");
	engine_set_cal(R.eng, true);                            /* as for a unit that goes down (standby.h) */
	NO(WORD, "holds the channel closed");
	engine_set_cal(R.eng, false);
	T_CHECK(has(20, 9));

	T_CASE("while somebody is received, with noise: at once, as each level alone");
	int16_t hiss[PERIOD];
	rig_squelch(&R, true);
	for (int k = 0; k < 10; k++) { memset(hiss, 0, sizeof hiss); sig_fm_noise(hiss, PERIOD, -12); turn(hiss); }
	OK(WORD);
	T_CHECK_MSG(!strcmp(reply, PROOF "\n"), "%s", reply);
	T_CHECK(has(47, 6));
	for (int k = 0; k < 10; k++) { memset(hiss, 0, sizeof hiss); sig_fm_noise(hiss, PERIOD, -12); turn(hiss); }
	rig_squelch(&R, false);
	quiet();

	T_CASE("while the input level is tuned (#09#): not now");
	T_CHECK(engine_api_feature(R.eng, "tune"));
	NO(BACK, "tuned (#09#)");
	T_CHECK(has(47, 6)); T_CHECK(stays());
	T_EQ(R.cfg.audio.ti_input, 47); T_EQ(LO_GAIN, 6);
	down();
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	both();
	words();
	neither();
	not_now();
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	return t_done("defaults");
}
