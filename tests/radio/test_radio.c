/* test_radio.c — what the Radio page can do to the radio: levels, channel, the
 * output test, the internal parrot, the level meter, and who may ask. Real serial_worker.c,
 * sa818.c, levels.c, radioctl.c, engine.c and control.c on the stand-ins of rig.c. */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "levels.h"
#include "log.h"
#include "radioctl.h"
#include "sa818.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <limits.h>
#include <math.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include "page.h"

static int16_t buf[RATE * 10];

static void codecs(void)
{
	level_t l;
	bool ch;
	config_t c;
	rig_defaults(&c);
	T_CASE("which codec it is");
	card(WM, 3); T_EQ(levels_codec("hw:0"), CODEC_WM8960);
	card(TI, 4); T_EQ(levels_codec("hw:0"), CODEC_TI3204);
	card(TI, 2); T_EQ(levels_codec("hw:0"), CODEC_UNKNOWN);      /* only half of it */
	card(TI + 1, 2); T_EQ(levels_codec("hw:0"), CODEC_UNKNOWN);
	rig_ctl_t some[] = { TI[0], TI[2] };
	card(some, 2); T_EQ(levels_codec("hw:0"), CODEC_UNKNOWN);
	card(WM, 2); T_EQ(levels_codec("hw:0"), CODEC_UNKNOWN);
	rig_no_card = true; T_EQ(levels_codec("hw:0"), CODEC_UNKNOWN);
	T_EQ(levels_get("hw:0", CODEC_WM8960, LEVEL_INPUT, &c, &l), -1);
	rig_no_card = false;

	T_CASE("a WM8960");
	card(WM, 3);
	T_EQ(levels_get("hw:0", CODEC_WM8960, LEVEL_INPUT, &c, &l), 0);
	T_EQ(l.value, 20); T_EQ(l.min, 0); T_EQ(l.max, 100); T_CHECK(!l.db_known);
	T_EQ(levels_get("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, &l), 0);
	T_EQ(l.value, 77); T_EQ(l.max, 77);             /* what a narrow channel runs with */
	c.radios[0].bandwidth = 1;
	levels_get("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, &l); T_EQ(l.max, 81);
	c.audio.headphone_pct = 90;                     /* the owner's own */
	levels_get("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, &l); T_EQ(l.max, 90);
	c.audio.headphone_pct = -1; c.radios[0].bandwidth = 0;
	for (int v = 0; v <= 77; v++) {                 /* what is set is what is told */
		T_EQ(levels_set("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, v, &ch), 0);
		T_EQ(WM[1].v[0], 127 * v / 100); T_EQ(WM[1].v[1], WM[1].v[0]);
		c.audio.headphone_pct = v;
		levels_get("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, &l); T_EQ(l.value, v);
		c.audio.headphone_pct = -1;
	}
	T_EQ(levels_set("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, 78, &ch), -1);
	T_EQ(levels_set("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, -1, &ch), -1);
	T_EQ(WM[1].v[0], 127 * 77 / 100);
	T_EQ(TI[0].writes + TI[1].writes, 0);

	T_CASE("a TLV320AIC3204");
	card(TI, 4);
	T_EQ(levels_get("hw:0", CODEC_TI3204, LEVEL_INPUT, &c, &l), 0);
	T_EQ(l.value, 33); T_EQ(l.max, 80); T_CHECK(fabs(l.db - 16.5) < 0.01);
	T_EQ(levels_get("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, &l), 0);
	T_EQ(l.value, 6); T_EQ(l.max, 18); T_CHECK(fabs(l.db) < 0.01);  /* the line-out driver: 0 dB */
	T_CHECK_MSG(!strcmp(l.key, "ti_lo_gain"), "%s", l.key);
	T_EQ(levels_set("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, 19, &ch), -1);
	T_EQ(levels_set("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, 6, &ch), 0); T_CHECK(!ch);
	T_EQ(writes(), 0);                              /* it had that already */
	T_EQ(levels_set("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, 4, &ch), 0); T_CHECK(ch);
	T_EQ(TI[2].v[0], 4); T_EQ(TI[2].v[1], 4);
	T_EQ(TI[0].writes + TI[1].writes + TI[3].writes, 0);    /* nothing else is touched: not the converter's digital volume */
	TI[2].v[0] = TI[2].v[1] = 6;

	T_CASE("a codec that does not take it");
	for (int s = 1; s <= 3; s++) {
		TI[0].stuck = s;
		T_EQ(levels_set("hw:0", CODEC_TI3204, LEVEL_INPUT, &c, 40, &ch), s == 3 ? -3 : -2);
		T_CHECK(!ch);
		if (s < 3) T_EQ(TI[0].v[0], 33);
		TI[0].stuck = 0;
		TI[0].v[0] = TI[0].v[1] = 33;
	}
	T_EQ(levels_set("hw:0", CODEC_UNKNOWN, LEVEL_INPUT, &c, 40, &ch), -2);
}

/* The output of the TLV320AIC3204: its analog line-out driver, -6 to +12 dB. What a step of "LO Driver Gain Volume" is comes from
 * the kernel's driver (DECLARE_TLV_DB_SCALE(tlv_driver_gain, -600, 100, 0) over 0..35) and is read from the card: 6 is 0 dB,
 * 18 is +12 dB, where it ends here. The digital volume of the converter before it is no part of that. */
static void line_out(void)
{
	level_t l;
	bool ch;
	config_t c;
	rig_defaults(&c);
	card(TI, 6);
	for (int i = 0; i < 6; i++) TI[i].writes = 0;
#define GET() T_EQ(levels_get("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, &l), 0)
#define SET(v) levels_set("hw:0", CODEC_TI3204, LEVEL_OUTPUT, &c, v, &ch)
	T_CASE("the line-out driver: -6 to +12 dB, whatever a file still says of the ceiling from before");
	static const int ceiling[] = { 104, 0, 5, 120, 127, 139, 145 };
	for (size_t i = 0; i < sizeof ceiling / sizeof ceiling[0]; i++) {
		c.audio.ti_output_max = ceiling[i];
		GET(); T_EQ(l.min, 0); T_EQ(l.max, 18); T_EQ(l.value, 6);
		T_CHECK_MSG(fabs(l.db) < 1e-9 && fabs(l.db_step - 1) < 1e-9, "step 6 is told as %.2f dB, a step as %.2f dB", l.db, l.db_step);
		T_EQ(SET(19), -1); T_EQ(SET(ceiling[i] > 18 ? ceiling[i] : 125), -1);
	}
	T_EQ(writes(), 0);                                      /* that it may be higher does not make it higher */

	T_CASE("the line-out driver: each step on both channels, read back, 1 dB apart, and not one further");
	for (int v = 0; v <= 18; v++) {
		T_EQ(SET(v), 0);
		T_EQ(TI[2].v[0], v); T_EQ(TI[2].v[1], v);
		GET(); T_EQ(l.value, v);
		T_CHECK_MSG(fabs(l.db - (v - 6)) < 1e-9 && fabs(l.db_step - 1) < 1e-9, "step %d is told as %.2f dB", v, l.db);
	}
	static const int no[] = { 19, 35, 36, 104, 125, 139, 145, 255, 256 + 6, 65536 + 6, INT_MAX, -1, -6, INT_MIN };
	for (size_t i = 0; i < sizeof no / sizeof no[0]; i++) { T_EQ(SET(no[i]), -1); T_CHECK(!ch); }
	T_EQ(TI[2].v[0], 18);
	T_EQ(TI[0].writes + TI[1].writes + TI[3].writes + TI[4].writes + TI[5].writes, 0);       /* not the converter's volume, not the receive side */
	TI[2].v[0] = 6; TI[2].v[1] = 9;                         /* the two channels differ: both get it */
	T_EQ(SET(6), 0); T_CHECK(ch); T_EQ(TI[2].v[0], 6); T_EQ(TI[2].v[1], 6);
	for (int s = 1; s <= 3; s++) {                          /* it does not take it: it has what it had, or says that it has not */
		TI[2].stuck = s;
		T_EQ(SET(12), s == 3 ? -3 : -2); T_CHECK(!ch);
		if (s < 3) { T_EQ(TI[2].v[0], 6); T_EQ(TI[2].v[1], 6); }
		TI[2].stuck = 0;
	}
	TI[2].v[0] = TI[2].v[1] = 34;                           /* set further by hand, as the codec can be: told as it is, and it can be turned down */
	GET(); T_EQ(l.value, 34); T_EQ(l.max, 18); T_CHECK_MSG(fabs(l.db - 28) < 1e-9, "step 34 is told as %.2f dB", l.db);
	T_EQ(SET(34), -1); T_EQ(SET(18), 0); T_EQ(TI[2].v[1], 18);
	TI[2].v[0] = TI[2].v[1] = 6;

	T_CASE("the line-out driver: above 0 dB only where the card says that its steps are these");
	static const struct { int min, step, most; } map[] = {
		{ 0, 0, 6 },                                    /* it says nothing of its steps        */
		{ -600, 50, 6 }, { -600, 99, 6 },               /* others are another control          */
		{ 0, 100, 6 }, { -700, 100, 6 }, { -6350, 50, 6 },
		{ -600, 100, 18 },
	};
	for (size_t i = 0; i < sizeof map / sizeof map[0]; i++) {
		TI[2].db_min = map[i].min; TI[2].db_step = map[i].step;
		GET(); T_CHECK_MSG(l.max == map[i].most, "steps from %d by %d: up to %d", map[i].min, map[i].step, l.max);
		T_EQ(SET(map[i].most + 1), -1);
	}
	static const struct { long max; int most; } range[] = { { 4, 4 }, { 6, 6 }, { 9, 9 }, { 17, 17 }, { 18, 18 }, { 19, 18 }, { 200, 18 } };
	for (size_t i = 0; i < 2 * sizeof range / sizeof range[0]; i++) {   /* and no further than it goes: also when it says nothing of its steps */
		size_t k = i / 2;
		bool mute = i & 1;
		int most = mute && range[k].most > 6 ? 6 : range[k].most;
		TI[2].max = range[k].max; TI[2].v[0] = TI[2].v[1] = 2; TI[2].db_step = mute ? 0 : 100;
		GET(); T_CHECK_MSG(l.max == most, "a card up to %ld%s: up to %d", range[k].max, mute ? " that says nothing of its steps" : "", l.max);
		T_EQ(SET(most), 0); T_EQ(TI[2].v[1], most); T_EQ(SET(most + 1), -1);
	}
	TI[2].db_step = 100; TI[2].max = 35; TI[2].v[0] = TI[2].v[1] = 6;

	T_CASE("the line-out driver: a WM8960 keeps the control and the range it had, and an unknown codec gets nothing");
	card(WM, 3);
	c.audio.ti_lo_gain = 12;                                /* a key of the other codec's */
	levels_get("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, &l); T_EQ(l.max, 77); T_CHECK(!strcmp(l.key, "headphone_pct"));
	T_EQ(levels_set("hw:0", CODEC_WM8960, LEVEL_OUTPUT, &c, 78, &ch), -1);
	T_EQ(levels_get("hw:0", CODEC_UNKNOWN, LEVEL_OUTPUT, &c, &l), -1);
	T_EQ(levels_set("hw:0", CODEC_UNKNOWN, LEVEL_OUTPUT, &c, 6, &ch), -2);
#undef GET
#undef SET
}

static void ti_has(long in, long converter, long driver)
{
	TI[0].v[0] = TI[0].v[1] = in; TI[1].v[0] = TI[1].v[1] = converter; TI[2].v[0] = TI[2].v[1] = driver;
}
#define BOTH(k, is) T_CHECK_MSG(TI[k].v[0] == (is) && TI[k].v[1] == (is), "%s: %ld %ld, not %d", TI[k].name, TI[k].v[0], TI[k].v[1], (int)(is))

/* What a start does (main.c) with a codec that has what its own set-up gives it at every boot (image/audio/ti-audio: 33, 104
 * and 6), or what the program before this one left in it. */
static void at_a_start(void)
{
	config_t c;
	T_CASE("a start: the converter at -1.0 dB whatever the file says, the line-out driver as saved, at 0 dB when nothing is");
	static const struct { const char *in, *converter, *ceiling, *driver; int is_in, is_driver; bool said; } file[] = {
		{ NULL, NULL,  NULL,  NULL, 33, 6,  false },    /* nothing saved                                  */
		{ NULL, "125", "139", NULL, 33, 6,  false },    /* a file from before there was ti_lo_gain        */
		{ "47", "125", "139", "6",  47, 6,  false },    /* the radio defaults, restored                   */
		{ "47", "125", "139", "0",  47, 0,  false },    /* the lowest and the highest of the page         */
		{ "20", NULL,  NULL,  "18", 20, 18, false },
		{ "20", NULL,  NULL,  "12", 20, 12, false },    /* and one between them                           */
		{ NULL, "139", "139", NULL, 33, 6,  true },     /* +6 dB, where it clipped: not followed, nor is the driver given it */
		{ NULL, "104", NULL,  NULL, 33, 6,  true },     /* nor a lower one                                */
		{ NULL, "145", "145", "9",  33, 9,  true },
		{ NULL, "0",   "0",   "3",  33, 3,  true },
		{ NULL, "-1",  NULL,  NULL, 33, 6,  true },     /* "leave it": not that either                    */
	};
	static const long was[][2] = { { 104, 6 }, { 125, 6 }, { 139, 6 }, { 0, 35 }, { 175, 0 } };       /* the converter, the driver */
	for (size_t i = 0; i < sizeof file / sizeof file[0]; i++)
		for (size_t k = 0; k < sizeof was / sizeof was[0]; k++) {
			rig_defaults(&c);
			if (file[i].in)        T_EQ(config_apply_kv(&c, "audio", "ti_input", file[i].in), 0);
			if (file[i].converter) T_EQ(config_apply_kv(&c, "audio", "ti_output", file[i].converter), 0);
			if (file[i].ceiling)   T_EQ(config_apply_kv(&c, "audio", "ti_output_max", file[i].ceiling), 0);
			if (file[i].driver)    T_EQ(config_apply_kv(&c, "audio", "ti_lo_gain", file[i].driver), 0);
			T_EQ(config_validate(&c, 1), 0);
			card(TI, 6);
			ti_has(33, was[k][0], was[k][1]);
			t_log_reset();
			levels_start("hw:0", CODEC_TI3204, &c);
			BOTH(0, file[i].is_in); BOTH(1, 125); BOTH(2, file[i].is_driver);
			T_EQ(t_log_count_level(LOG_WARN, "is not followed"), file[i].said);
			T_EQ(t_log_count_level(LOG_WARN, "") + t_log_count_level(LOG_ERROR, ""), file[i].said);
			T_EQ(c.audio.ti_output, 125); T_EQ(c.audio.ti_lo_gain, file[i].is_driver);     /* what it runs on */
			int w = writes();
			levels_start("hw:0", CODEC_TI3204, &c);         /* the next start: it has all of it already */
			T_EQ(writes(), w);
		}
	T_CASE("a start: both channels, also when only one of them is elsewhere");
	rig_defaults(&c);
	ti_has(33, 125, 6); TI[1].v[1] = 139; TI[2].v[0] = 8;
	levels_start("hw:0", CODEC_TI3204, &c);
	BOTH(1, 125); BOTH(2, 6);

	T_CASE("a start: one control that does not take it is said, and the others are set");
	for (int k = 0; k < 3; k++)
		for (int s = 1; s <= 2; s++) {
			rig_defaults(&c);
			c.audio.ti_input = 47; c.audio.ti_output = 139; c.audio.ti_lo_gain = 9;
			ti_has(33, 104, 6);
			TI[k].stuck = s;
			t_log_reset();
			levels_start("hw:0", CODEC_TI3204, &c);
			TI[k].stuck = 0;
			BOTH(0, k == 0 ? 33 : 47); BOTH(1, k == 1 ? 104 : 125); BOTH(2, k == 2 ? 6 : 9);
			T_EQ(t_log_count_level(LOG_WARN, "set-up left it"), 1);
			T_EQ(c.audio.ti_output, k == 1 ? 139 : 125);
		}
	rig_no_card = true;
	t_log_reset();
	levels_start("hw:0", CODEC_TI3204, &c);                 /* nor is a card that does not answer a reason not to start */
	T_EQ(t_log_count_level(LOG_WARN, "set-up left it"), 3);
	rig_no_card = false;

	T_CASE("a start: nothing of it on a WM8960, nor on a codec that is not known");
	rig_defaults(&c);
	c.audio.ti_input = 47; c.audio.ti_output = 139; c.audio.ti_lo_gain = 9;
	ti_has(33, 104, 6);
	t_log_reset();
	for (int k = 0; k < 2; k++) {
		if (k) card(TI, 6); else card(WM, 3);
		int w = writes();
		levels_start("hw:0", k ? CODEC_UNKNOWN : CODEC_WM8960, &c);
		T_EQ(writes(), w);
	}
	T_EQ(t_log_count(""), 0); T_EQ(c.audio.ti_output, 139);

	T_CASE("full scale has room in the converter where it stays");
	T_CHECK(TI_OUTPUT_STEP < TI_OUTPUT_0DB && fabs(0.5 * (TI_OUTPUT_STEP - TI_OUTPUT_0DB) + 1.0) < 1e-9);
}

static void bounds(void)
{
	uint32_t lo, hi;
	config_t c;
	T_CASE("which frequencies, and the new defaults");
	rig_defaults(&c);
	T_EQ(c.radios[0].squelch, 8);                   /* the module's highest level when the file says none (was 1) */
	T_EQ(c.radios[0].ctcss_rx, 0);
	T_CHECK(c.audio.voice_gate && c.audio.ti_input == -1 && c.audio.ti_output == 125 && c.audio.ti_lo_gain == 6);
	T_CHECK(c.audio.output_test && !c.audio.output_test_set);      /* left out: on, and the pages keep it to the unit's own network */
	config_radio_bounds(&c.radios[0], &lo, &hi); T_EQ(lo, 430000000); T_EQ(hi, 440000000);
	c.radios[0].freq_rx_hz = 145500000;
	config_radio_bounds(&c.radios[0], &lo, &hi); T_EQ(lo, 144000000); T_EQ(hi, 146000000);
	T_EQ(config_apply_kv(&c, "radio.main", "freq_min", "100"), 0);
	T_EQ(config_apply_kv(&c, "radio.main", "freq_max", "999"), 0);
	config_radio_bounds(&c.radios[0], &lo, &hi); T_EQ(lo, 134000000); T_EQ(hi, 174000000);
	config_apply_kv(&c, "radio.main", "freq_min", "430"); config_apply_kv(&c, "radio.main", "freq_max", "440");
	config_radio_bounds(&c.radios[0], &lo, &hi); T_CHECK(lo > hi);       /* of the other band: nothing */
	rig_defaults(&c);
	config_apply_kv(&c, "radio.main", "squelch", "8"); T_EQ(c.radios[0].squelch, 8);
	T_EQ(config_validate(&c, 1), 0);
	config_apply_kv(&c, "audio", "ti_input", "96"); T_EQ(config_validate(&c, 1), -1);

	T_CASE("the transmit level in the configuration: 0 to 18, steps of the line-out driver");
	static const struct { const char *v; int ok; } gain[] = {
		{ "0", 0 }, { "6", 0 }, { "12", 0 }, { "18", 0 }, { "19", -1 }, { "35", -1 }, { "125", -1 }, { "-1", -1 }, { "-6", -1 },
	};
	for (size_t i = 0; i < sizeof gain / sizeof gain[0]; i++) {
		rig_defaults(&c);
		T_EQ(config_apply_kv(&c, "audio", "ti_lo_gain", gain[i].v), 0);
		T_CHECK_MSG(config_validate(&c, 1) == gain[i].ok, "ti_lo_gain = %s", gain[i].v);
		T_EQ(c.audio.ti_output, 125);                   /* neither is taken for the other */
	}
	T_CASE("whatever a file from before says of the converter's digital volume, the program starts with it");
	rig_defaults(&c);
	static const struct { const char *max, *out; int ok; } say[] = {
		{ "104", "104", 0 }, { "139", "125", 0 }, { "139", "139", 0 }, { "145", "145", 0 }, { "145", "-1", 0 }, { "0", "0", 0 },
		{ "104", "125", 0 }, { "127", "128", 0 }, { "0", "145", 0 },            /* no ceiling any more: read, and used by nothing */
		{ "145", "146", -1 }, { "145", "-2", -1 }, { "146", "127", -1 }, { "175", "127", -1 }, { "-1", "-1", -1 },
	};
	for (size_t i = 0; i < sizeof say / sizeof say[0]; i++) {
		T_EQ(config_apply_kv(&c, "audio", "ti_output_max", say[i].max), 0);
		T_EQ(config_apply_kv(&c, "audio", "ti_output", say[i].out), 0);
		T_CHECK_MSG(config_validate(&c, 1) == say[i].ok, "ti_output_max = %s, ti_output = %s", say[i].max, say[i].out);
	}
	T_CASE("a level that is no number, or one too large for a number, is none");
	static const char *const key[] = { "ti_input", "ti_lo_gain", "ti_output", "ti_output_max" };
	static const char *const bad[] = { "", "abc", "145x", "9dB", "+", "1e2", "12.5", "4294967441", "18446744073709551761", "-4294967295", "99999999999999999999999" };
	for (size_t k = 0; k < sizeof key / sizeof key[0]; k++)
		for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
			rig_defaults(&c);
			T_CHECK_MSG(config_apply_kv(&c, "audio", key[k], bad[i]) != 0 || config_validate(&c, 1) != 0, "%s = %s is taken (input %d, driver %d, converter %d, %d)",
				    key[k], bad[i], c.audio.ti_input, c.audio.ti_lo_gain, c.audio.ti_output, c.audio.ti_output_max);
		}
}

static void asking(void)
{
	T_CASE("asking sets nothing");
	card(TI, 4);
	up(CODEC_TI3204, false);
	int sets = M.sets, w = writes();
	struct stat st;
	T_CHECK(stat(path, &st) == 0 && (st.st_mode & 0777) == 0600);
	OK("get");
	T_CHECK_MSG(strstr(reply, "\"rx_hz\":434925000,\"tx_hz\":434925000,\"wide\":false,\"tx_tone\":\"100.0\",\"rx_tone_set\":true,\"squelch\":3"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"min_hz\":430000000,\"max_hz\":440000000,\"own_limits\":false"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"tones\":[\"67.0\",") && strstr(reply, "\"250.3\"]"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"codec\":\"tlv320aic3204\",\"input\":{\"value\":33,\"min\":0,\"max\":80,\"unit\":\"steps\",\"key\":\"ti_input\",\"db\":16.5"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"allowed\":false") && strstr(reply, "\"firmware\":\"SA818_V5.0\""), "%s", reply);
	static const char *const bad[] = { "", "GET", "get x", "channel", "channel 434925000 434925000 0", "channel 434925000 434925000 0 12 1",
		"channel 1e9 434925000 0 1", "channel 434925000 434925000 2 1", "channel 434925000 434925000 0 39", "channel 434925000 434925000 0 -1",
		"level", "level gain 5", "level input", "level input 5x", "level input 5 5", "test-start", "test-start 0123", "test-start " ID "0",
		"test-start 0123456789ABCDEF0123456789ABCDEF", "test-start " ID " 1", "ptt on", "test-keep" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) NO(bad[i], "Bad request");
	static char longline[4000];             /* longer than the longest it takes (a ctcss-set with every tone in it) */
	memset(longline, 'a', sizeof longline - 1);
	T_CHECK_MSG(strstr(hear(client(longline), 50), "Bad request"), "%s", reply);
	T_CHECK(strstr(hear(client("get\nget\n"), 50), "Bad request"));
	T_EQ(M.sets, sets); T_EQ(writes(), w); T_EQ(out.keyings, 0);
	T_CASE("who says nothing does not stay");
	int fd[RADIOCTL_MAX_CLIENTS + 2];
	for (int i = 0; i < RADIOCTL_MAX_CLIENTS + 2; i++) { fd[i] = client(NULL); turn(NULL); }
	for (int i = 0; i < 170; i++) turn(NULL);
	OK("get");
	for (int i = 0; i < RADIOCTL_MAX_CLIENTS + 2; i++) close(fd[i]);
	down();
	T_CHECK(stat(path, &st) != 0);
}

static const char *group(void) { static char g[64]; module_group(&M, g, sizeof g); return g; }

static void channel(void)
{
	T_CASE("another channel, checked");
	card(WM, 3);
	WM[1].v[0] = WM[1].v[1] = 97;
	up(CODEC_WM8960, true);
	module_set_group(&M, "0,434.9250,434.9250,0012,3,0012");
	int sets = M.sets;
	const radio_config_t *r = &R.cfg.radios[0];
	OK("channel 434925000 434925000 0 12"); T_CHECK(strstr(reply, "\"changed\":false")); T_EQ(M.sets, sets);
	OK("channel 433450000 433450000 0 12");
	T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_CHECK_MSG(!strcmp(group(), "0,433.4500,433.4500,0012,3,0012"), "%s", group());    /* tone and squelch as they were */
	T_EQ(r->freq_rx_hz, 433450000); T_EQ(radio_mgr_state(R.mgr, 0)->channel.freq_tx_hz, 433450000);
	T_CASE("wide and narrow, with the output level that goes with it");
	OK("channel 433450000 433450000 1 12");
	T_CHECK_MSG(!strncmp(group(), "1,", 2) && strstr(reply, "\"output_followed\":true"), "%s %s", group(), reply);
	T_EQ(WM[1].v[0], 127 * 81 / 100);
	OK("channel 433450000 433450000 0 12"); T_EQ(WM[1].v[0], 127 * 77 / 100);
	T_CASE("tones");
	OK("channel 433450000 433450000 0 0"); T_CHECK_MSG(!strcmp(group(), "0,433.4500,433.4500,0000,3,0012"), "%s", group());
	OK("channel 433450000 433450000 0 38"); T_CHECK_MSG(strstr(group(), ",0038,3,0012"), "%s", group());
	OK("channel 430000000 440000000 0 8"); T_CHECK_MSG(!strcmp(group(), "0,440.0000,430.0000,0008,3,0012"), "%s", group());

	T_CASE("frequencies that are not for this radio");
	sets = M.sets;
	static const char *const no[] = { "145500000 145500000", "429993750 430000000", "430000000 440006250", "400000000 400000000", "0 0", "435000000 145500000" };
	for (int i = 0; i < 6; i++) { char l[80]; snprintf(l, sizeof l, "channel %s 0 8", no[i]); NO(l, "from 430.0000 to 440.0000"); }
	NO("channel 433451000 433450000 0 8", "6.25 kHz");
	T_EQ(M.sets, sets); T_EQ(r->freq_rx_hz, 430000000);
	T_CASE("a frequency outside that is there already may stay");
	R.cfg.radios[0].freq_rx_hz = 451000000;
	OK("channel 451000000 440000000 0 9");
	T_CHECK_MSG(strstr(group(), "440.0000,451.0000,0009"), "%s", group());
	OK("channel 433450000 433450000 0 9");

	T_CASE("a module that refuses");
	M.refuse = 2;                   /* both ways of asking */
	NO("channel 434000000 434000000 0 9", "it is on the channel it was on");
	T_CHECK_MSG(strstr(group(), "433.4500,433.4500,0009"), "%s", group());
	T_EQ(r->freq_rx_hz, 433450000); T_EQ(radio_mgr_state(R.mgr, 0)->channel.freq_rx_hz, 433450000);
	T_CASE("a module that says yes and does not");
	M.lie = 1;
	NO("channel 434000000 434000000 0 9", "it is on the channel it was on");
	T_EQ(r->freq_rx_hz, 433450000);
	T_CASE("a module without read-back");
	M.deaf = 1;
	OK("channel 434000000 434000000 0 9"); T_CHECK_MSG(strstr(reply, "\"read_back\":false"), "%s", reply);
	M.deaf = 0;
	T_CASE("a module that is gone: nothing is transmitted until it has a channel that is known again");
	M.refuse = 99; M.deaf = 1;
	NO("channel 433000000 433000000 0 9", "restart");
	T_EQ(r->freq_rx_hz, 434000000);
	M.refuse = 0; M.deaf = 0;
	int keyings = out.keyings;
	{
		uint8_t frame[8] = { 0 };
		for (int k = 0; k < 10; k++) { engine_on_net_audio(R.eng, frame, 3, 0); turn(NULL); }
		T_CHECK(!out.keyed); T_EQ(out.keyings, keyings);
	}
	NO("test-start " ID, "no channel that is known");
	OK("get"); T_CHECK(strstr(reply, "\"quiet\":false"));

	T_CASE("while the channel is used: the channel and the input gain at once (and so the module is known again), the output test not");
	sets = M.sets;
	rig_squelch(&R, true);
	OK("channel 433500000 433500000 0 9"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_EQ(r->freq_rx_hz, 433500000); T_EQ(M.sets, sets + 1);
	OK("level input 30");
	NO("test-start " ID, "in use");
	rig_squelch(&R, false); rig_idle(&R, 3000);
	T_EQ(out.keyings, keyings);
	T_CASE("one at a time, and nothing is sent meanwhile");
	M.slow_ms = 300;
	int fd = client("channel 433000000 433000000 0 9\n");
	turn(NULL); turn(NULL);
	NO("channel 432000000 432000000 0 9", "another channel");
	NO("test-start " ID, "another channel");
	int16_t pcm[PERIOD] = { 0 };
	uint8_t pkt[8] = { 0 };
	engine_on_net_audio(R.eng, pkt, 3, 0);
	T_CHECK(!out.keyed); T_EQ(out.keyings, 0);
	(void)pcm;
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"changed\":true"), "%s", reply);
	T_CASE("who asked is gone: the radio and what we know of it agree");
	fd = client("channel 432000000 432000000 0 9\n");
	turn(NULL); turn(NULL);
	close(fd);
	for (int i = 0; i < 200; i++) { turn(NULL); t_msleep(5); }
	T_EQ(r->freq_rx_hz, 432000000); T_CHECK_MSG(strstr(group(), "432.0000,432.0000"), "%s", group());
	M.slow_ms = 0;
	OK("get"); T_CHECK(strstr(reply, "\"quiet\":true"));
	down();
}

static void levels(void)
{
	T_CASE("levels over the socket");
	card(TI, 4);
	up(CODEC_TI3204, true);
	OK("level input 40"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"key\":\"ti_input\",\"value\":40"), "%s", reply);
	T_EQ(TI[0].v[0], 40); T_EQ(R.cfg.audio.ti_input, 40);
	NO("level input 81", "outside"); NO("level output 19", "outside");
	TI[2].stuck = 1;
	NO("level output 4", "has the one it had"); T_EQ(R.cfg.audio.ti_lo_gain, 6);
	TI[2].stuck = 0;
	TI[0].v[0] = TI[0].v[1] = 33;
	T_EQ(out.keyings, 0);                           /* a level never keys */
	OK("test-start " ID);
	NO("level output 4", "output test is on");
	OK("test-stop");
	down();
	T_CASE("the transmit level over the socket: the line-out driver, and never the converter's digital volume");
	card(TI, 4);
	TI[1].v[0] = TI[1].v[1] = 125; TI[1].writes = 0;
	up(CODEC_TI3204, false);
	R.cfg.audio.ti_output_max = 139;                        /* as the bench's file still has it: nothing to do with this */
	int before = writes();
	OK("get"); T_CHECK_MSG(strstr(reply, "\"output\":{\"value\":6,\"min\":0,\"max\":18,\"unit\":\"steps\",\"key\":\"ti_lo_gain\",\"db\":0.0,\"db_step\":1.0}"), "%s", reply);
	T_EQ(writes(), before);
	OK("level output 18"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"key\":\"ti_lo_gain\",\"value\":18"), "%s", reply);
	T_EQ(TI[2].v[0], 18); T_EQ(TI[2].v[1], 18); T_EQ(R.cfg.audio.ti_lo_gain, 18); T_EQ(R.cfg.audio.ti_output, 125);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"value\":18,\"min\":0,\"max\":18,") && strstr(reply, "\"db\":12.0,"), "%s", reply);
	OK("level output 0"); T_EQ(TI[2].v[0], 0); T_EQ(TI[2].v[1], 0); T_EQ(R.cfg.audio.ti_lo_gain, 0);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"value\":0,\"min\":0,\"max\":18,") && strstr(reply, "\"db\":-6.0,"), "%s", reply);
	static const char *const from_before[] = { "level output 19", "level output 35", "level output 104", "level output 125", "level output 127", "level output 139", "level output 145", "level output 999" };
	for (size_t i = 0; i < sizeof from_before / sizeof from_before[0]; i++) NO(from_before[i], "outside");      /* what a page that still sent the digital step would ask for */
	NO("level output 1145", "Bad request");
	T_EQ(TI[1].writes, 0); T_EQ(TI[1].v[0], 125); T_EQ(TI[1].v[1], 125); T_EQ(TI[2].v[0], 0); T_EQ(out.keyings, 0);
	down();
	TI[1].v[0] = TI[1].v[1] = 104; TI[2].v[0] = TI[2].v[1] = 6;
	card(WM, 3);
	up(CODEC_WM8960, true);
	OK("level input 25"); T_EQ(R.cfg.audio.capture_pct, 25); T_CHECK(strstr(reply, "capture_pct"));
	OK("level output 60"); T_EQ(R.cfg.audio.headphone_pct, 60);
	down();
	up(CODEC_UNKNOWN, true);
	NO("level input 25", "none whose levels are known");
	OK("get"); T_CHECK_MSG(strstr(reply, "\"input\":null,\"output\":null"), "%s", reply);
	down();
}

/* turns until the line is up, at most ms; keeps the test alive when asked to */
static int keyed_for(int ms, const char *keep)
{
	int t = 0;
	char l[60];
	snprintf(l, sizeof l, "test-keep %s", keep ? keep : "");
	while (t < ms && out.keyed) {
		if (keep && t % 500 == 0) { uint64_t was = rig_now; ask(l); t += (int)(rig_now - was); continue; }
		turn(NULL); t += 20;
	}
	return out.keyed_ms;
}

/* [audio] output_test: left out, it is on and not set; whatever the owner writes counts, in each way a yes or a no was
 * ever written; anything else is no configuration at all. */
static void test_setting(void)
{
	static const struct { const char *v; bool on; } said[] = {
		{ "on", true }, { "ON", true }, { "yes", true }, { "True", true }, { "1", true },
		{ "off", false }, { "Off", false }, { "no", false }, { "false", false }, { "0", false },
	};
	config_t c;
	T_CASE("output_test: left out, on and off, in every way it was written before");
	rig_defaults(&c);
	T_CHECK(c.audio.output_test && !c.audio.output_test_set);
	for (size_t i = 0; i < sizeof said / sizeof said[0]; i++) {
		rig_defaults(&c);
		T_EQ(config_apply_kv(&c, "audio", "output_test", said[i].v), 0);
		T_CHECK_MSG(c.audio.output_test == said[i].on && c.audio.output_test_set, "%s", said[i].v);
	}
	static const char *const bad[] = { "maybe", "", "2", "onn", "default" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
		rig_defaults(&c);
		T_CHECK_MSG(config_apply_kv(&c, "audio", "output_test", bad[i]) != 0, "'%s'", bad[i]);
	}
	T_CASE("and nothing else of the configuration changes with it");
	config_t a, b;
	rig_defaults(&a); rig_defaults(&b);
	config_apply_kv(&b, "audio", "output_test", "on");
	b.audio.output_test_set = false;
	T_CHECK(!memcmp(&a.audio, &b.audio, sizeof a.audio));
	T_CHECK(a.audio.ti_output == 125 && a.audio.ti_lo_gain == 6 && a.audio.ti_input == -1);
}

/* As a setup service asks for it that does not say which tone (until there were two): five seconds. test_tone.c has the rest. */
static void output_test(void)
{
	T_CASE("without the owner's leave there is none");
	card(TI, 4);
	up(CODEC_TI3204, false);
	R.cfg.audio.output_test_set = true;             /* output_test = off */
	OK("get"); T_CHECK_MSG(strstr(reply, "\"test\":{\"allowed\":false,\"policy\":\"off\","), "%s", reply);
	NO("test-start " ID, "switched off");
	rig_idle(&R, 1000);
	T_EQ(out.keyings, 0); T_EQ(out.tx_samples, 0);
	down();

	T_CASE("what the pages are told: on by itself, or by the owner's word");
	up(CODEC_TI3204, true);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"test\":{\"allowed\":true,\"policy\":\"default\","), "%s", reply);
	R.cfg.audio.output_test_set = true;             /* output_test = on */
	OK("get"); T_CHECK_MSG(strstr(reply, "\"test\":{\"allowed\":true,\"policy\":\"on\","), "%s", reply);
	R.cfg.audio.output_test_set = false;
	T_EQ(out.keyings, 0);                           /* looking keys nothing */
	down();

	T_CASE("a test ends by itself, kept alive or not");
	up(CODEC_TI3204, true);
	int w = writes();
	OK("test-start " ID); T_CHECK(out.keyed);
	OK("get"); T_CHECK(strstr(reply, "\"quiet\":false") && !strstr(reply, "\"left_ms\":0"));
	int ms = keyed_for(20000, ID);
	T_CHECK_MSG(ms > 4000 && ms <= 5000, "keyed for %d ms", ms);
	T_CHECK_MSG(out.tx_peak > 7500 && out.tx_peak <= 8192, "peak %d", out.tx_peak);  /* -12 dBFS */
	OK("test-keep " ID); T_CHECK_MSG(strstr(reply, "\"left_ms\":0,\"ended\":\"time is up\""), "%s", reply);
	NO("test-start " ID, "Wait");
	for (int i = 0; i < 1500; i++) turn(NULL);      /* half a minute: nothing starts it again */
	T_EQ(out.keyings, 1); T_EQ(out.sent, 0); T_EQ(out.stops, 0); T_EQ(writes(), w);

	T_CASE("nobody looks: two seconds");
	rig_clear();
	OK("test-start " ID);
	ms = keyed_for(20000, NULL);
	T_CHECK_MSG(ms <= ENGINE_TEST_LEASE_MS + R.cfg.radios[0].tx_tail_ms + 60, "keyed for %d ms", ms);
	OK("get"); T_CHECK_MSG(strstr(reply, "nobody watches it"), "%s", reply);
	T_CASE("another page's number keeps nothing");
	rig_idle(&R, 4000); rig_clear();
	OK("test-start " ID);
	ms = keyed_for(20000, ID2);
	T_CHECK_MSG(ms <= ENGINE_TEST_LEASE_MS + 200, "keyed for %d ms", ms);

	T_CASE("stop");
	rig_idle(&R, 4000); rig_clear();
	OK("test-start " ID); rig_idle(&R, 500); OK("test-stop"); rig_idle(&R, 200);
	T_CHECK(!out.keyed); T_CHECK(out.keyed_ms < 1000);
	int s = out.tx_samples; rig_idle(&R, 1000); T_EQ(out.tx_samples, s);
	OK("test-stop");                                /* twice is fine */

	T_CASE("a station on the channel comes first, and is heard");
	rig_idle(&R, 4000); rig_clear();
	int16_t *v;
	int n = sig_wav("cmu_us_slt_arctic_a0002.wav", &v);
	OK("test-start " ID); rig_idle(&R, 300);
	rig_squelch(&R, true);
	T_EQ(engine_state(R.eng), ENG_RX);
	rig_idle(&R, 120); T_CHECK(!out.keyed);
	rig_play(&R, v, n / PERIOD * PERIOD); rig_squelch(&R, false); rig_idle(&R, 1000);
	T_CHECK(out.sent > 0); T_EQ(out.keyings, 1);
	free(v);
	T_CASE("a talker on a link comes first");
	rig_idle(&R, 4000); rig_clear();
	OK("test-start " ID); rig_idle(&R, 300);
	uint8_t pkt[8] = { 0 };
	engine_on_net_audio(R.eng, pkt, 3, 0);
	T_EQ(engine_state(R.eng), ENG_TX);
	rig_clear(); rig_idle(&R, 400);
	T_CHECK_MSG(out.tx_peak < 100, "the tone goes on under the talker: %d", out.tx_peak);
	rig_idle(&R, 3000); T_CHECK(!out.keyed);
	T_CASE("an announcement in the queue ends it");
	rig_idle(&R, 4000); rig_clear();
	OK("test-start " ID); rig_idle(&R, 300);
	int16_t *clip = calloc(RATE, sizeof *clip);
	engine_on_announce_clip(R.eng, clip, RATE, ANN_TAG_NORMAL);
	rig_idle(&R, 40);
	T_CHECK(engine_state(R.eng) != ENG_TEST);
	rig_idle(&R, 4000); T_CHECK(!out.keyed);

	T_CASE("a sound card that stands still does not hold the transmitter");
	rig_idle(&R, 4000); rig_clear();
	OK("test-start " ID);
	uint64_t t0 = rig_now;
	while (out.keyed && rig_now < t0 + 20000) {     /* no audio thread any more */
		rig_now += 20;
		engine_test_keep(R.eng, rig_now);
		engine_tick(R.eng, rig_now);
		radio_tick(R.mgr, rig_now);
	}
	T_CHECK_MSG(rig_now - t0 <= 5000 + 200, "%d ms", (int)(rig_now - t0));

	T_CASE("a new start for saved links waits for what the Radio page does, and for half a minute after it");
#define BUSY_IS(word) do { const char *b_ = engine_busy(R.eng, rig_now); \
	T_CHECK_MSG(b_ && !strcmp(b_, word), "busy: %s", b_ ? b_ : "(nothing)"); } while (0)
	rig_idle(&R, 60000); rig_clear();
	T_CHECK_MSG(!engine_busy(R.eng, rig_now), "busy: %s", engine_busy(R.eng, rig_now));
	OK("get"); T_CHECK(!engine_busy(R.eng, rig_now));       /* looking is not use */
	OK("test-start " ID); BUSY_IS("radio");
	rig_idle(&R, 1000); BUSY_IS("radio");
	OK("test-stop"); rig_idle(&R, 3000); BUSY_IS("quiet");
	rig_idle(&R, 26000); BUSY_IS("quiet");
	rig_idle(&R, 5000); T_CHECK(!engine_busy(R.eng, rig_now));
	OK("level input 41"); BUSY_IS("quiet");
	rig_idle(&R, 31000); T_CHECK(!engine_busy(R.eng, rig_now));
	OK("level output 9"); BUSY_IS("quiet");
	rig_idle(&R, 31000); T_CHECK(!engine_busy(R.eng, rig_now));
	engine_set_retune(R.eng, true); rig_idle(&R, 40000); BUSY_IS("radio");
	engine_set_retune(R.eng, false); BUSY_IS("quiet");
	rig_idle(&R, 31000); T_CHECK(!engine_busy(R.eng, rig_now));

	T_CASE("the program ends in the middle of one");
	rig_idle(&R, 4000);
	OK("test-start " ID); T_CHECK(out.keyed);
	radioctl_free(C);
	rig_idle(&R, 200);
	T_CHECK(!out.keyed);
	rig_stop(&R);
}

/* ---- the control port ---- */
static int tcp(int port)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons((uint16_t)port) };
	inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
	int fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	return fd;
}
static char   said[65536];
static void control_run(control_t *c, int fd, const int16_t *pcm, int n)
{
	size_t l = 0;
	said[0] = '\0';
	for (int i = 0; i < n; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(c);
		int k = control_client_fds(c, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(c, fds[j]);
		rig_period(&R, pcm);
		control_tick(c, rig_now);
		ssize_t g;
		while (l < sizeof said - 1 && (g = read(fd, said + l, sizeof said - 1 - l)) > 0) l += (size_t)g;
		said[l] = '\0';
	}
}
static int count(const char *what) { int n = 0; for (const char *p = said; (p = strstr(p, what)); p++) n++; return n; }

static void meter(void)
{
	T_CASE("the level meter");
	rig_defaults(&R.cfg);
	R.gate = true;
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:18931");
	rig_start(&R, NULL, NULL);
	control_t *c = control_new(&R.cfg, R.eng, R.audio);
	if (!c) { t_log_dump(); exit(2); }
	int fd = tcp(18931);
	memset(buf, 0, sizeof buf);
	for (int i = 0; i < PERIOD; i++) buf[i] = (int16_t)lrint(8230.9 * sin(2 * M_PI * 1000 * i / RATE));   /* -12 dBFS */
	for (int i = 0; i < PERIOD; i++) buf[PERIOD + i] = i % 2 ? 32767 : -32768;
	rig_squelch(&R, true);
	control_run(c, fd, buf, 100);
	T_EQ(count("\"type\":\"level\""), 0);           /* nobody asked */
	if (write(fd, "{\"id\":\"1\",\"cmd\":\"level\"}\n", 25) != 25) T_CHECK(false);
	control_run(c, fd, buf, 100);
	T_CHECK_MSG(count("\"type\":\"level\"") >= 10, "%s", said);
	T_CHECK_MSG(strstr(said, "\"carrier\":true,\"peak_db\":-12.0,\"rms_db\":-15.0,\"clipped\":0}"), "%s", said);
	control_run(c, fd, buf + PERIOD, 60);
	T_CHECK_MSG(strstr(said, "\"peak_db\":0.0,\"rms_db\":-0.0,\"clipped\":") || strstr(said, "\"peak_db\":0.0,\"rms_db\":0.0,\"clipped\":"), "%s", said);
	rig_squelch(&R, false);
	control_run(c, fd, buf, 40);
	T_CHECK_MSG(strstr(said, "\"carrier\":false,\"peak_db\":-90.0"), "%s", said);
	control_run(c, fd, buf, 200);
	control_run(c, fd, buf, 100);
	T_EQ(count("\"type\":\"level\""), 0);           /* and nobody asked again */
	T_CASE("the control port neither keys nor tunes");
	static const char *const cmd[] = { "test-start", "test-keep", "channel", "ptt", "output_test" };
	for (int i = 0; i < 5; i++) {
		char l[120];
		int n = snprintf(l, sizeof l, "{\"id\":\"2\",\"cmd\":\"%s\",\"id2\":\"" ID "\"}\n", cmd[i]);
		if (write(fd, l, (size_t)n) != n) T_CHECK(false);
		control_run(c, fd, NULL, 4);
		T_CHECK_MSG(strstr(said, "\"ok\":false"), "%s: %s", cmd[i], said);
	}
	T_EQ(out.keyings, 0);
	control_free(c);
	close(fd);
	rig_stop(&R);
}

/* ---- the internal parrot ----
 * On the Radio page the same switch as #2# on the radio (and as any other code the owner gives it), without the words
 * #2# says on the air: arming it keys nothing. Armed while the channel is quiet, so that the next over is the one that is
 * recorded, and played back when it ends, as with #2#; ten seconds of it at most. Disarmed at any time: what was not
 * played back yet is dropped, and so is the rest of an over that is being recorded. */
static const char *parrot_is(void)
{
	ask("get");
	const char *p = strstr(reply, "\"parrot\":{");
	return p ? p : "(none)";
}
#define PARROT(a, p) T_CHECK_MSG(!strncmp(parrot_is(), "\"parrot\":{\"armed\":" #a ",\"playing\":" #p "}", \
	strlen("\"parrot\":{\"armed\":" #a ",\"playing\":" #p "}")), "%.60s", parrot_is())
static int keyed_until_off(int ms)               /* how long it was keyed altogether, once it is not any more */
{
	for (int t = 0; t < ms && out.keyed; t += 20) turn(NULL);
	return out.keyed_ms;
}
static void quiet(void)                          /* until whatever was said or played back is over */
{
	for (int t = 0; t < 30000 && !engine_quiet(R.eng); t += 20) turn(NULL);
	T_CHECK(engine_quiet(R.eng));
}
static void dial(const char *digits)             /* an over with nothing but that in it */
{
	rig_squelch(&R, true);
	rig_idle(&R, 100);
	for (; *digits; digits++) { engine_on_digit(R.eng, *digits); rig_idle(&R, 160); }
	rig_squelch(&R, false);
	rig_idle(&R, 500);
	quiet();
}

static void parrot(void)
{
	int16_t *v;
	int n = sig_wav("cmu_us_slt_arctic_a0002.wav", &v) / PERIOD * PERIOD, n_ms = n * 1000 / RATE;
	card(TI, 6);
	rig_audio_conf = "[dtmf]\nenabled = true\ncode.2 = parrot\ncode.7 = parrot\n";
	up(CODEC_TI3204, true);
	rig_audio_conf = "";

	T_CASE("internal parrot: off at the start; arming it keys nothing and says nothing");
	PARROT(false, false);
	OK("parrot on"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"armed\":true"), "%s", reply);
	rig_idle(&R, 3000);
	T_EQ(out.keyings, 0); T_EQ(out.tx_samples, 0);
	T_CHECK_MSG(!out.said[0], "said \"%s\"", out.said);
	PARROT(true, false);
	OK("parrot on"); T_CHECK_MSG(strstr(reply, "\"changed\":false,\"armed\":true"), "%s", reply);    /* a page from before: so already */

	T_CASE("internal parrot: the next over is played back when it ends, and goes to no link");
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n); rig_squelch(&R, false);
	rig_idle(&R, 300);
	T_CHECK(out.keyed);
	PARROT(true, true);
	int ms = keyed_until_off(20000);
	T_CHECK_MSG(ms >= n_ms - 300 && ms <= n_ms + 800, "keyed for %d ms, for %d ms of speech", ms, n_ms);
	T_EQ(out.keyings, 1); T_EQ(out.sent, 0); T_CHECK(out.tx_samples > 0);
	PARROT(true, false);

	T_CASE("internal parrot: of a long over, ten seconds at most");
	rig_clear();
	rig_squelch(&R, true);
	for (int k = 0; k <= 15000 / n_ms; k++) rig_play(&R, v, n);
	rig_squelch(&R, false);
	ms = keyed_until_off(30000);
	T_CHECK_MSG(ms > 9000 && ms <= 10240 + 500, "keyed for %d ms", ms);
	T_EQ(out.keyings, 1); T_EQ(out.sent, 0);

	T_CASE("internal parrot: armed while somebody talks, that over goes to the link as always, and is not played back");
	OK("parrot off"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"armed\":false"), "%s", reply);
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n / 2);
	OK("parrot on"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"armed\":true"), "%s", reply);
	int half = out.sent;
	rig_play(&R, v + n / 2, n - n / 2); rig_squelch(&R, false);
	rig_idle(&R, 1500);
	T_EQ(out.keyings, 0); T_CHECK_MSG(out.sent > half + 20 && out.stops == 1, "%d frames after it was armed, %d ends", out.sent - half, out.stops);
	PARROT(true, false);
	OK("parrot off");
	PARROT(false, false);
	quiet();

	T_CASE("internal parrot: disarmed while it plays back, it stops at once");
	OK("parrot on");
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n); rig_squelch(&R, false);
	rig_idle(&R, 600);
	T_CHECK(out.keyed);
	OK("parrot off");
	ms = 0;
	while (out.keyed && ms < 5000) { turn(NULL); ms += 20; }
	T_CHECK_MSG(!out.keyed && ms <= 500, "keyed %d ms longer", ms);
	T_CHECK_MSG(out.keyed_ms < n_ms - 500, "keyed for %d ms of %d", out.keyed_ms, n_ms);
	PARROT(false, false);
	rig_idle(&R, 2000);
	T_EQ(out.keyings, 1); T_EQ(out.sent, 0);
	T_CHECK_MSG(!out.said[0], "said \"%s\"", out.said);

	T_CASE("internal parrot: disarmed while its over is recorded, the rest of that over goes nowhere");
	OK("parrot on");
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n / 2);
	OK("parrot off");
	rig_play(&R, v + n / 2, n - n / 2); rig_squelch(&R, false);
	rig_idle(&R, 1500);
	T_EQ(out.keyings, 0); T_EQ(out.sent, 0);
	PARROT(false, false);
	quiet();

	T_CASE("internal parrot: who keys up while it plays back comes first; it stays armed, and plays that over back in turn");
	OK("parrot on");
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n); rig_squelch(&R, false);
	rig_idle(&R, 600);
	T_CHECK(out.keyed);
	rig_squelch(&R, true); rig_idle(&R, 300);
	T_CHECK(!out.keyed);
	PARROT(true, false);
	rig_play(&R, v, n); rig_squelch(&R, false);
	rig_idle(&R, 300);
	T_CHECK(out.keyed);
	keyed_until_off(20000);
	T_EQ(out.keyings, 2); T_EQ(out.sent, 0);

	T_CASE("internal parrot: #2# on the radio and the page are one switch, both ways; and so is another code the owner gave it");
	OK("parrot off");
	quiet();
	rig_clear();
	dial("#2#");
	PARROT(true, false);
	T_CHECK_MSG(strstr(out.said, "parrot on"), "said \"%s\"", out.said);        /* on the air, as #2# always did */
	OK("parrot off"); PARROT(false, false);
	dial("#7#"); PARROT(true, false);
	dial("#2#"); PARROT(false, false);
	OK("parrot on"); dial("#7#"); PARROT(false, false);
	OK("parrot on"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"armed\":true"), "%s", reply);
	rig_clear();
	rig_squelch(&R, true); rig_play(&R, v, n); rig_squelch(&R, false);           /* armed from the page, after #7#: plays back */
	rig_idle(&R, 300);
	T_CHECK(out.keyed);
	keyed_until_off(20000);
	T_EQ(out.sent, 0);
	OK("parrot off");

	T_CASE("internal parrot: not armed while the output test, a calibration or a closed channel has the radio; disarmed always");
	quiet();
	OK("test-start " ID); NO("parrot on", "output test is on"); OK("test-stop");
	quiet();
	OK("cal-start " ID); NO("parrot on", "calibrated"); OK("parrot off"); ask("cal-stop " ID);
	quiet();
	engine_set_cal(R.eng, true);                    /* as for a unit that goes down (standby.h) */
	NO("parrot on", "holds the channel closed");
	engine_set_cal(R.eng, false);
	PARROT(false, false);
	OK("parrot on"); PARROT(true, false);
	OK("parrot off"); PARROT(false, false);

	T_CASE("internal parrot: these two and no other");
	rig_idle(&R, 1000); rig_clear();
	NO("parrot", "Bad request"); NO("parrot yes", "Bad request"); NO("parrot on now", "Bad request");
	NO("parrot  on", "Bad request"); NO("parrot ON", "Bad request"); NO("parrot toggle", "Bad request");
	PARROT(false, false);
	T_EQ(out.keyings, 0);
	down();
	free(v);
}

int main(void)
{
	codecs();
	line_out();
	at_a_start();
	bounds();
	test_setting();
	meter();
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	asking();
	channel();
	levels();
	output_test();
	parrot();
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	return t_done("radio");
}
