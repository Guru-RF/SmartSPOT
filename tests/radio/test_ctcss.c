/* test_ctcss.c — the sub-audible tones in software ([ctcss] in config.h): the module is given no tone, a tone that
 * is heard selects the talkgroup the map has for it, what is transmitted has the tone of the talkgroup it comes from,
 * and announcements can follow the selection, use a fixed tone or be off. The tone goes on after the level of the links and
 * under the ceiling ([tx]). Real ctcss.c, audio.c, engine.c, radio.c, serial_worker.c, sa818.c, radioctl.c and
 * txlevel.c on the stand-ins of rig.c; what is set is set as the CTCSS page sets it. */
#include "page.h"
#include "ctcss.h"
#include "audio.h"
#include "opus_codec.h"
#include "reflector.h"

#include <math.h>

enum { SVX, BM };                               /* the links of rig.c: slots 1 and 2 */
enum { T77 = 4, T797 = 5, T885 = 8, T915 = 9, T100 = 12, T123 = 18 };     /* their numbers in the table of sa818.c */

static int16_t buf[RATE * 6];

/* ---- what goes to the transmitter, period by period, and what the hotspot was doing meanwhile ---- */
static int16_t dac[RATE * 30];
static uint8_t was[RATE * 30 / PERIOD];
static int     n_dac;
static void listen_in(const int16_t *lr, int frames)
{
	if (n_dac + frames > (int)(sizeof dac / sizeof dac[0])) return;
	was[n_dac / PERIOD] = (uint8_t)engine_state(R.eng);
	for (int i = 0; i < frames; i++) dac[n_dac + i] = lr[2 * i];
	n_dac += frames;
}
/* How loud `hz` is, as the peak of a sine, in the periods that went out in `state`: but for the first and the last
 * few of each stretch, where the transmitter's audio is not on yet (tx_delay) or a tone comes or goes. */
static double level(double hz, engine_state_t state)
{
	double re = 0, im = 0;
	long n = 0;
	for (int p = 0; p < n_dac / PERIOD; p++) {
		bool in = true;
		for (int k = -8; k <= 8; k++)
			if (p + k < 0 || p + k >= n_dac / PERIOD || was[p + k] != state) in = false;
		for (int i = 0; in && i < PERIOD; i++, n++) {
			double w = 2 * M_PI * hz * (p * PERIOD + i) / RATE;
			re += dac[p * PERIOD + i] * cos(w);
			im -= dac[p * PERIOD + i] * sin(w);
		}
	}
	return n ? 2 * sqrt(re * re + im * im) / (double)n : 0;
}
static int periods(engine_state_t state)
{
	int n = 0;
	for (int p = 0; p < n_dac / PERIOD; p++) n += was[p] == state;
	return n;
}
static void fresh(void) { rig_clear(); n_dac = 0; }

/* A talker who says nothing still gives the decoder's own whisper, a few steps of 16 bits: nothing more than that. */
#define SILENT 100
#define FULL   (32768 * pow(10, -16 / 20.0))    /* [ctcss] level_db as it comes */
#define ANN_PEAK (32768 * pow(10, -24 / 20.0))  /* [ctcss] announce_level_db as it comes */
#define NEAR   300      /* what a tone 3 Hz away leaves in a measurement of three seconds */
/* The announcer's 600 Hz is pre-emphasised while a tone is in use (emphasis.h): 750 us, 0 dB at 1 kHz, make it -4.1 dB. */
#define PRE600 0.622

/* ---- what happens on the channel and on the links ---- */
static int sent_at_select;      /* frames a link had when the first of them was told where to go; -1: none was */
/* An over: a voice (a tone of 1 kHz stands in for one) with a sub-audible tone under it for its first `tone_ms`. */
static void over(double hz, int tone_ms, int ms)
{
	int n = ms * (RATE / 1000);
	memset(buf, 0, sizeof buf);
	sig_tone(buf, n, 1000, -20);
	if (hz > 0) sig_tone(buf, tone_ms * (RATE / 1000), hz, -28);
	sent_at_select = -1;
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		turn(buf + i);
		if (sent_at_select < 0 && out.told[0]) sent_at_select = out.sent;
	}
	rig_squelch(&R, false);
	for (int i = 0; i < 60; i++) turn(NULL);
}
/* Somebody talks on a talkgroup of a link, and says nothing: all that is transmitted is what this unit adds. */
static void talks(int link, uint32_t tg, int ms)
{
	uint8_t frame[8] = { 0 };
	engine_on_net_talker(R.eng, link, tg);
	for (int t = 0; t < ms; t += 20) { engine_on_net_audio(R.eng, frame, 3, link); turn(NULL); }
}
static void quiet(int ms) { for (int t = 0; t < ms; t += 20) turn(NULL); }
/* A clip for the announcer: 1.5 s of 600 Hz. */
static void clip(int tag)
{
	int n = RATE * 3 / 2;
	int16_t *pcm = calloc((size_t)n, sizeof *pcm);
	sig_tone(pcm, n, 600, -12);
	engine_on_announce_clip(R.eng, pcm, n, tag);
}
static void pick(int slot, uint32_t tg)
{
	command_action_t a = { .type = CMD_SELECT_TG, .slot = slot, .tg = tg };
	T_CHECK(engine_api_command(R.eng, &a, "api"));
	quiet(100);
}
static const char *module_lines(void) { static char h[2048]; module_heard(&M, h, sizeof h); return h; }
/* The module is told by a thread of its own: wait until it has heard this, for two seconds at most. */
static bool module_hears(const char *what)
{
	static char all[4096];
	all[0] = '\0';
	for (int k = 0; k < 400; k++) {
		turn(NULL);
		strncat(all, module_lines(), sizeof all - strlen(all) - 1);
		if (strstr(all, what)) return true;
		t_msleep(5);
	}
	return false;
}
/* Was anything selected that the map has? */
static bool switched(void) { return strstr(out.told, "svxlink 26|") || strstr(out.told, "brandmeister 206|") || strstr(out.told, "svxlink 5|"); }

static bool with_gate;
static void start(const char *conf)
{
	rig_audio_conf = conf;
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.gate = with_gate;
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	card(TI, 6);
	rig_start(&R, sw, dev);
	rig_heard = listen_in;
	snprintf(path, sizeof path, "%s/radio.sock", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_TI3204);
	if (!C) { t_log_dump(); exit(2); }
	quiet(400);
	module_lines();
	fresh();
}
static void stop(void) { rig_heard = NULL; down(); }

#define MAP "8:svxlink:26 12:brandmeister:206 18:svxlink:5"       /* 88.5, 100.0 and 123.0 Hz */
#define SPOT "[radio.main]\nctcss_tx = 77.0\nctcss_rx = none\n[ctcss]\nannounce_tone = 100.0\n" \
             "tone.79.7 = svxlink 8670\ntone.74.4 = svxlink 8400\ntone.71.9 = svxlink 1745\ntone.67.0 = svxlink 8\n"
#define SPOT_MAP "1:svxlink:8 2:svxlink:1745 3:svxlink:8400 5:svxlink:8670"

static void defaults(void)
{
	T_CASE("as it comes: in software, a map with nothing in it, announcements with the radio's tone");
	start("");
	(void)writes; (void)up; (void)WM;
	T_CHECK(R.cfg.ctcss.software && R.cfg.ctcss.map && R.cfg.ctcss.announce);
	T_CHECK(!R.cfg.ctcss.announce_follow);
	T_EQ(R.cfg.ctcss.announce_tone, CTCSS_TONE_RADIO);
	T_CHECK(!config_ctcss_in_use(&R.cfg, 0));
	module_filter_t own = config_module_filter(&R.cfg, 0);
	T_CHECK(own.emphasis == 0 && own.highpass == 0 && own.lowpass == 0);    /* the module's, as the file has them */
	OK("ctcss");
	T_CHECK_MSG(strstr(reply, "\"software\":true,\"map\":true,\"announce\":true,\"announce_tone\":\"radio\",\"radio_tone\":\"off\""), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"level_db\":-16.0,\"announce_level_db\":-24.0"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"links\":[{\"link\":\"svxlink\",\"name\":\"reflector.example\"},{\"link\":\"brandmeister\",\"name\":\"brandmeister\"}]"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "\"entries\":[]"), "%s", reply);
	/* nothing is asked of an over, and nothing is added to what goes out */
	over(88.5, 2000, 2000);
	T_CHECK_MSG(out.sent > 80 && !out.told[0], "%d frames, told %s", out.sent, out.told);
	fresh();
	talks(SVX, 8, 2000);
	T_CHECK(periods(ENG_TX) > 50);
	T_CHECK_MSG(out.tx_peak < SILENT, "something goes out under a talker who says nothing: %d", out.tx_peak);
	T_CHECK(!strstr(module_lines(), "SETFILTER"));
	stop();

	T_CASE("what the file says");
	start("[ctcss]\nmap = off\nannounce = off\nannounce_tone = 77.0\nlevel_db = -20\ntone.88.5 = svxlink 26\ntone.100.0 = bm 206\ntone.123.0 = svxlink 5\n");
	T_CHECK(!R.cfg.ctcss.map && !R.cfg.ctcss.announce);
	T_EQ(R.cfg.ctcss.announce_tone, T77);
	T_CHECK(R.cfg.ctcss.tone[T885].set && !strcmp(R.cfg.ctcss.tone[T885].link, "svxlink") && R.cfg.ctcss.tone[T885].tg == 26);
	T_CHECK(!strcmp(R.cfg.ctcss.tone[T100].link, "brandmeister") && R.cfg.ctcss.tone[T100].tg == 206);
	T_EQ(config_ctcss_for(&R.cfg.ctcss, "svxlink", 5), T123);
	T_EQ(config_ctcss_for(&R.cfg.ctcss, "svxlink", 6), 0);
	OK("ctcss");
	T_CHECK_MSG(strstr(reply, "\"map\":false,\"announce\":false,\"announce_tone\":\"77.0\"") && strstr(reply, "\"level_db\":-20.0"), "%s", reply);
	T_CHECK_MSG(strstr(reply, "{\"tone\":\"88.5\",\"link\":\"svxlink\",\"tg\":26},{\"tone\":\"100.0\",\"link\":\"brandmeister\",\"tg\":206},{\"tone\":\"123.0\",\"link\":\"svxlink\",\"tg\":5}"), "%s", reply);
	stop();

	T_CASE("a file that is wrong is not read");
	static const char *const wrong[] = {
		"[ctcss]\ntone.90.0 = svxlink 5\n", "[ctcss]\ntone.8 = svxlink 5\n", "[ctcss]\ntone.88.5 = nowhere 5\n", "[ctcss]\ntone.88.5 = svxlink\n",
		"[ctcss]\ntone.88.5 = svxlink five\n", "[ctcss]\nannounce_tone = 90.0\n", "[ctcss]\nlevel_db = 0\n", "[ctcss]\nmap = maybe\n",
		"[ctcss]\nannounce_follow = maybe\n", "[ctcss]\nannounce_level_db = -41\n", "[ctcss]\nannounce_level_db = -5\n",
		"[ctcss]\nannounce_level_db = nan\n",
	};
	for (size_t i = 0; i < sizeof wrong / sizeof wrong[0]; i++) {
		char p[300];
		config_t *c = calloc(1, sizeof *c);
		snprintf(p, sizeof p, "%s/wrong.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
		FILE *f = fopen(p, "w");
		fputs(wrong[i], f);
		fclose(f);
		config_defaults(c);
		T_CHECK_MSG(config_load(c, p) != 0, "%s", wrong[i]);
		free(c);
	}
	{       /* one tone for a talkgroup: the one that is said last */
		char p[300];
		config_t *c = calloc(1, sizeof *c);
		snprintf(p, sizeof p, "%s/twice.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
		FILE *f = fopen(p, "w");
		fputs("[ctcss]\ntone.88.5 = svxlink 5\ntone.100.0 = svxlink 5\n", f);
		fclose(f);
		config_defaults(c);
		T_EQ(config_load(c, p), 0);
		T_CHECK(!c->ctcss.tone[T885].set && c->ctcss.tone[T100].set);
		free(c);
	}
}

static void the_map(void)
{
	T_CASE("the CTCSS page sets the map, all of it or nothing");
	start("");
	OK("ctcss-set 1 1 radio " MAP);
	T_CHECK(strstr(reply, "\"changed\":true"));
	OK("ctcss-set 1 1 radio " MAP);
	T_CHECK(strstr(reply, "\"changed\":false"));
	OK("ctcss");
	T_CHECK_MSG(strstr(reply, "{\"tone\":\"88.5\",\"link\":\"svxlink\",\"tg\":26},{\"tone\":\"100.0\",\"link\":\"brandmeister\",\"tg\":206},{\"tone\":\"123.0\",\"link\":\"svxlink\",\"tg\":5}"), "%s", reply);
	NO("ctcss-set 1 1 radio 8:svxlink:26 8:svxlink:27", "twice");
	NO("ctcss-set 1 1 radio 8:svxlink:26 9:svxlink:26", "twice");
	NO("ctcss-set 1 1 radio 39:svxlink:26", "no tone");
	NO("ctcss-set 1 1 radio 0:svxlink:26", "no tone");
	NO("ctcss-set 1 1 39", "no tone");
	NO("ctcss-set 1 1 radio 8:nowhere:26", "not one");
	NO("ctcss-set 1 1 radio 8:svxlink:0", "not one");
	NO("ctcss-set 1 1 radio 8:svxlink", "Bad request");
	NO("ctcss-set 2 1 radio", "Bad request");
	NO("ctcss-set 1 1", "Bad request");
	NO("ctcss-set", "Bad request");
	T_CHECK(R.cfg.ctcss.tone[T885].set && R.cfg.ctcss.tone[T100].set && R.cfg.ctcss.tone[T123].set && R.cfg.ctcss.map);
	{       /* every tone of the table at once: the longest line there is */
		static char all[1600];
		int o = snprintf(all, sizeof all, "ctcss-set 1 1 radio");
		for (int t = 1; t < CTCSS_TONES; t++) o += snprintf(all + o, sizeof all - (size_t)o, " %d:brandmeister:%u", t, 4000000000u + (unsigned)t);
		char l[1700];
		snprintf(l, sizeof l, "%s\n", all);
		T_CHECK_MSG(strstr(hear(client(l), 3000), "\"ok\":true"), "%s", reply);
		T_EQ(R.cfg.ctcss.tone[38].tg, 4000000038u);
		OK("ctcss");
		T_CHECK_MSG(strstr(reply, "{\"tone\":\"250.3\",\"link\":\"brandmeister\",\"tg\":4000000038}]"), "%s", reply);
	}
	OK("ctcss-set 1 1 radio " MAP);
	/* tones are in use: the module passes the audio flat, all three of its filters bypassed (test_emphasis.c) */
	T_CHECK(module_hears("1,1,1|"));                /* AT+SETFILTER, and nothing else ends so */
	T_CHECK(config_ctcss_in_use(&R.cfg, 0));
	module_filter_t flat = config_module_filter(&R.cfg, 0);
	T_CHECK(flat.emphasis == 1 && flat.highpass == 1 && flat.lowpass == 1);

	T_CASE("a tone of the map that is heard selects its talkgroup, and drops the one that was on");
	T_EQ(engine_cur_link(R.eng), SVX); T_EQ(engine_cur_tg(R.eng), 8);
	fresh();
	over(0, 0, 1500);                               /* an over without a tone: to the one that is on */
	T_CHECK_MSG(out.sent > 60 && !out.told[0], "%d frames, told %s", out.sent, out.told);
	fresh();
	rig_squelch(&R, true);                          /* keyed again before that one was told the talker stopped */
	quiet(0);
	rig_squelch(&R, false);
	fresh();
	over(100.0, 3000, 3000);
	T_CHECK_MSG(!strcmp(out.told, "brandmeister 206|"), "%s", out.told);
	T_EQ(engine_cur_link(R.eng), BM); T_EQ(engine_cur_tg(R.eng), 206);
	T_CHECK_MSG(sent_at_select == 0, "%d frames of it went to the one that was on", sent_at_select);
	T_CHECK_MSG(out.sent > 130 && out.links == 1 << BM, "%d frames, links %d", out.sent, out.links);
	T_CHECK_MSG(!out.said[0], "it is announced: %s", out.said);
	T_CHECK(fabs(sig_rms_db(out.net + RATE, RATE) + 23) < 3);               /* the voice, as it was */
	{       /* ... and without the tone: what a link gets has nothing below 300 Hz */
		double re = 0, im = 0;
		for (int i = 0; i < RATE; i++) { double w = 2 * M_PI * 100.0 * i / RATE; re += out.net[RATE + i] * cos(w); im -= out.net[RATE + i] * sin(w); }
		double left = 2 * sqrt(re * re + im * im) / RATE;
		T_CHECK_MSG(left < 32768 * pow(10, -28 / 20.0) / 8, "the tone goes to the link: %.0f", left);
	}

	T_CASE("the uplink to the talkgroup that was on is ended before the other one is selected");
	pick(1, 8);                                     /* by hand: the reflector, talkgroup 8 */
	quiet(12000);
	fresh();
	rig_squelch(&R, true);
	memset(buf, 0, sizeof buf);
	sig_tone(buf, RATE, 1000, -20);
	for (int i = 0; i + PERIOD <= RATE; i += PERIOD) turn(buf + i);         /* a second to talkgroup 8 */
	rig_squelch(&R, false);
	turn(NULL);
	int before = out.stops;
	T_CHECK(out.sent > 0 && out.links == 1 << SVX);
	rig_squelch(&R, true);                          /* and again at once, on the channel with 100.0 Hz */
	sig_tone(buf, RATE * 2, 100.0, -28);
	sig_tone(buf + RATE, RATE, 1000, -20);
	int stops_at_select = -1;
	for (int i = 0; i + PERIOD <= RATE * 2; i += PERIOD) {
		turn(buf + i);
		if (stops_at_select < 0 && strstr(out.told, "brandmeister 206|")) stops_at_select = out.stops;
	}
	rig_squelch(&R, false);
	quiet(1200);
	T_CHECK_MSG(stops_at_select == before + 1, "stops: %d before, %d when it was selected", before, stops_at_select);
	T_EQ(engine_cur_link(R.eng), BM); T_EQ(engine_cur_tg(R.eng), 206);

	T_CASE("a second tone of the map switches again");
	fresh();
	over(88.5, 3000, 3000);
	T_CHECK_MSG(!strcmp(out.told, "svxlink 26|"), "%s", out.told);
	T_EQ(engine_cur_link(R.eng), SVX); T_EQ(engine_cur_tg(R.eng), 26);
	T_CHECK_MSG(sent_at_select == 0 && out.sent > 130 && out.links == 1 << SVX, "%d at the select, %d frames, links %d", sent_at_select, out.sent, out.links);
	fresh();
	over(123.0, 3000, 3000);                        /* another talkgroup of the same link */
	T_CHECK_MSG(!strcmp(out.told, "svxlink 5|"), "%s", out.told);
	T_EQ(engine_cur_tg(R.eng), 5);

	T_CASE("the tone of the talkgroup that is on does not select it again");
	for (int k = 0; k < 3; k++) {
		int selects = rig_svx_selects;
		fresh();
		over(123.0, 3000, 3000);
		T_CHECK_MSG(!out.told[0] && rig_svx_selects == selects, "told %s", out.told);
		T_CHECK_MSG(!out.said[0], "said %s", out.said);
		T_CHECK_MSG(out.sent > 130 && out.links == 1 << SVX, "%d frames", out.sent);
		T_EQ(engine_cur_link(R.eng), SVX); T_EQ(engine_cur_tg(R.eng), 5);
		T_EQ(out.keyings, 0);                   /* nothing is said back */
	}

	T_CASE("one frame is not enough, nor are a few");
	static const int too_short[] = { 20, 60, 100, 160 };
	for (size_t i = 0; i < sizeof too_short / sizeof too_short[0]; i++) {
		fresh();
		over(100.0, too_short[i], 3000);
		T_CHECK_MSG(!out.told[0], "%d ms of a tone: %s", too_short[i], out.told);
		T_EQ(engine_cur_tg(R.eng), 5);
	}
	fresh();
	over(90.0, 3000, 3000);                         /* between two of the list: neither */
	T_CHECK_MSG(!out.told[0], "%s", out.told);
	fresh();
	over(100.0, 3000, 3000);                        /* and one that lasts does */
	T_CHECK_MSG(!strcmp(out.told, "brandmeister 206|"), "%s", out.told);

	T_CASE("what comes from a talkgroup goes out with its tone, and with no other");
	quiet(12000);                                   /* until nothing is in focus any more */
	static const struct { int link; uint32_t tg; double hz; } from[] = { { BM, 206, 100.0 }, { SVX, 8, 0 }, { BM, 91, 0 } };
	for (size_t i = 0; i < sizeof from / sizeof from[0]; i++) {
		fresh();
		talks(from[i].link, from[i].tg, 3000);
		quiet(2000);
		T_CHECK_MSG(periods(ENG_TX) > 100, "%d periods of it", periods(ENG_TX));
		static const double all[] = { 77.0, 88.5, 91.5, 100.0, 123.0 };
		for (size_t k = 0; k < sizeof all / sizeof all[0]; k++) {
			double l = level(all[k], ENG_TX), want = all[k] == from[i].hz ? FULL : 0;
			T_CHECK_MSG(fabs(l - want) < 60, "%s %u: %.1f Hz at %.0f, not %.0f", from[i].link ? "brandmeister" : "svxlink", from[i].tg, all[k], l, want);
		}
		quiet(11000);
	}
	stop();
}

static void map_off(void)
{
	T_CASE("the map off: a tone selects nothing");
	start("[ctcss]\ntone.88.5 = svxlink 26\ntone.100.0 = brandmeister 206\ntone.123.0 = svxlink 5\n");
	OK("ctcss-set 0 1 radio " MAP);
	T_CHECK(!R.cfg.ctcss.map && R.cfg.ctcss.tone[T885].set);         /* it is kept for when it is on again */
	static const double tones[] = { 88.5, 100.0, 123.0 };
	for (size_t i = 0; i < sizeof tones / sizeof tones[0]; i++) {
		fresh();
		over(tones[i], 3000, 3000);
		T_CHECK_MSG(!out.told[0] && rig_svx_selects == 0, "%.1f: %s", tones[i], out.told);
		T_EQ(engine_cur_link(R.eng), SVX); T_EQ(engine_cur_tg(R.eng), 8);
		T_CHECK_MSG(out.sent > 130 && out.links == 1 << SVX, "%.1f: %d frames", tones[i], out.sent);
	}
	fresh();
	talks(BM, 206, 3000);                           /* and what comes from a talkgroup of the map has no tone */
	T_CHECK(periods(ENG_TX) > 100);
	T_CHECK_MSG(out.tx_peak < SILENT, "%d", out.tx_peak);
	quiet(12000);

	T_CASE("the map off: the radio's own tone is the one, both ways, and the module is given none");
	module_set_group(&M, "0,434.9250,434.9250,0000,1,0000");
	module_lines();
	OK("channel 434925000 434925000 0 9");          /* the Radio page: 91.5 Hz */
	T_EQ(R.cfg.radios[0].ctcss_tx, T915);
	T_EQ(config_ctcss_tone(&R.cfg, 0), T915);
	{
		char g[64];
		module_group(&M, g, sizeof g);
		const char *h = module_lines();
		T_CHECK_MSG(!strcmp(g, "0,434.9250,434.9250,0000,8,0000"), "%s", g);
		T_CHECK_MSG(strstr(h, "DMOSETGROUP") && strstr(h, "0,434.9250,434.9250,0000,8,0000|") && !strstr(h, "0009"), "%s", h);
		/* module_lines() drains the log. The worker may already have sent SETFILTER with the bypass. */
		T_CHECK(strstr(h, "AT+SETFILTER") || module_hears("AT+SETFILTER"));
	}
	OK("ctcss");
	T_CHECK_MSG(strstr(reply, "\"radio_tone\":\"91.5\""), "%s", reply);
	fresh();
	talks(BM, 206, 3000);
	quiet(1000);
	T_CHECK_MSG(fabs(level(91.5, ENG_TX) - FULL) < 60, "91.5 Hz at %.0f", level(91.5, ENG_TX));
	T_CHECK_MSG(level(100.0, ENG_TX) < 60 && level(88.5, ENG_TX) < NEAR, "100.0 Hz at %.0f, 88.5 Hz at %.0f", level(100.0, ENG_TX), level(88.5, ENG_TX));
	quiet(12000);
	pick(1, 8);
	for (size_t i = 0; i < sizeof tones / sizeof tones[0]; i++) {
		fresh();
		over(tones[i], 3000, 3000);             /* a tone of the map: not the radio's, so it is nobody's over */
		T_CHECK_MSG(!switched() && out.sent == 0, "%.1f: told %s, %d frames", tones[i], out.told, out.sent);
	}
	fresh();
	over(0, 0, 3000);                               /* nor is one without a tone */
	T_EQ(out.sent, 0);
	fresh();
	over(91.5, 3000, 3000);                         /* the radio's: to the one that is on, and nothing is selected */
	T_CHECK_MSG(!switched() && out.sent > 130 && out.links == 1 << SVX, "told %s, %d frames", out.told, out.sent);
	T_EQ(engine_cur_tg(R.eng), 8);

	T_CASE("the map on again: its tones select, the radio's tone lets through, and the module still has none");
	OK("ctcss-set 1 1 radio " MAP);
	fresh();
	over(100.0, 3000, 3000);
	T_CHECK_MSG(!strcmp(out.told, "brandmeister 206|") && out.sent > 130, "%s, %d frames", out.told, out.sent);
	fresh();
	over(91.5, 3000, 3000);
	T_CHECK_MSG(!out.told[0] && out.sent > 130 && out.links == 1 << BM, "told %s, %d frames", out.told, out.sent);
	fresh();
	over(0, 0, 3000);
	T_EQ(out.sent, 0);
	quiet(12000);
	fresh();
	talks(SVX, 8, 3000);                            /* a talkgroup without a tone of its own: the radio's */
	quiet(1000);
	T_CHECK_MSG(fabs(level(91.5, ENG_TX) - FULL) < 60, "91.5 Hz at %.0f", level(91.5, ENG_TX));
	T_CHECK(!strstr(module_lines(), "0009"));
	stop();

	T_CASE("in the module: no map, no tone from here, and the module has the radio's");
	start("[ctcss]\nsoftware = off\ntone.100.0 = brandmeister 206\n");
	module_set_group(&M, "0,434.9250,434.9250,0000,1,0000");
	module_lines();
	OK("channel 434925000 434925000 0 9");
	{
		char g[64];
		module_group(&M, g, sizeof g);
		T_CHECK_MSG(!strcmp(g, "0,434.9250,434.9250,0009,8,0000"), "%s", g);
	}
	fresh();
	over(100.0, 3000, 3000);
	T_CHECK_MSG(!out.told[0] && out.sent > 130, "told %s, %d frames", out.told, out.sent);
	fresh();
	talks(BM, 206, 2000);
	T_CHECK_MSG(periods(ENG_TX) > 50 && out.tx_peak < SILENT, "%d", out.tx_peak);
	T_CHECK(!strstr(module_lines(), "SETFILTER"));
	quiet(3000);
	OK("channel 434925000 434925000 0 0");
	stop();
}

static void check_announcement(double hz)
{
	fresh();
	clip(0);
	quiet(3000);
	T_CHECK(periods(ENG_ANNOUNCE) > 60);
	T_CHECK_MSG(level(600, ENG_ANNOUNCE) > 5500 * PRE600, "speech at %.0f", level(600, ENG_ANNOUNCE));
	const double tones[] = { 79.7, 77.0, 100.0 };
	for (int k = 0; k < 3; k++) {
		double peak = level(tones[k], ENG_ANNOUNCE);
		T_CHECK_MSG(tones[k] == hz ? fabs(peak - ANN_PEAK) < 80 : peak < NEAR,
		            "expected %.1f Hz, measured %.1f Hz at %.0f", hz, tones[k], peak);
	}
	printf("  Announcement on TG %u: %.1f Hz at %.0f, 600 Hz at %.0f\n",
	       engine_cur_tg(R.eng), hz, level(hz, ENG_ANNOUNCE), level(600, ENG_ANNOUNCE));
}

static void follow(void)
{
	T_CASE("the fixed tone stays saved when announcements follow the current selection");
	start(SPOT "announce_follow = on\n");
	T_CHECK(R.cfg.ctcss.announce_follow);
	OK("ctcss");
	T_CHECK(strstr(reply, "\"announce_follow\":true") && strstr(reply, "\"announce_tone\":\"100.0\""));
	pick(1, 8670);
	check_announcement(79.7);
	OK("ctcss-set 1 1 12 " SPOT_MAP);           /* old request, follow off */
	T_CHECK(!R.cfg.ctcss.announce_follow);
	check_announcement(100.0);
	OK("ctcss-set 1 1 12 follow " SPOT_MAP);
	T_CHECK(R.cfg.ctcss.announce_follow);
	NO("ctcss-set 1 1 12 followx " SPOT_MAP, "Bad request");
	T_CHECK(R.cfg.ctcss.announce_follow);
	command_action_t park = { .type = CMD_PARK };
	T_CHECK(engine_api_command(R.eng, &park, "api"));
	T_EQ(engine_cur_tg(R.eng), 0);
	check_announcement(77.0);
	OK("ctcss-set 1 1 12 " SPOT_MAP);
	check_announcement(100.0);
	OK("ctcss-set 1 1 12 follow " SPOT_MAP);
	pick(1, 9999);                             /* selected but no mapping */
	check_announcement(77.0);
	OK("ctcss-set 0 1 12 follow " SPOT_MAP);
	pick(1, 8670);                             /* map switched off */
	check_announcement(77.0);
	OK("ctcss-set 1 0 12 follow " SPOT_MAP);
	fresh();
	clip(0);
	quiet(3000);
	T_EQ(out.keyings, 0);
	T_EQ(out.tx_peak, 0);
	stop();
}

static void tone_levels(void)
{
	T_CASE("the same radio tone under standalone announcements and traffic has independent peak levels");
	static const struct { const char *settings; double announcement, traffic; } cases[] = {
		{ "", -24, -16 },
		{ "level_db = -24\n", -24, -24 },
		{ "level_db = -20\n", -24, -20 },
		{ "announce_level_db = -30\nlevel_db = -20\n", -30, -20 },
		{ "announce_level_db = -40\n", -40, -16 },
		{ "announce_level_db = -6\n", -6, -16 },
	};
	for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
		char conf[160];
		snprintf(conf, sizeof conf, "[radio.main]\nctcss_tx = 77.0\n[ctcss]\n%s", cases[i].settings);
		start(conf);
		clip(0);
		quiet(3000);
		double ann = 20 * log10(level(77.0, ENG_ANNOUNCE) / 32768);
		fresh();
		talks(SVX, 8, 2000);
		double traffic = 20 * log10(level(77.0, ENG_TX) / 32768);
		T_CHECK_MSG(fabs(ann - cases[i].announcement) < 0.5, "announcement %.2f dBFS, expected %.1f", ann, cases[i].announcement);
		T_CHECK_MSG(fabs(traffic - cases[i].traffic) < 0.5, "traffic %.2f dBFS, expected %.1f", traffic, cases[i].traffic);
		printf("  77.0 Hz peak: announcement %.2f dBFS, traffic %.2f dBFS\n", ann, traffic);
		stop();
	}
}

static void announcements(void)
{
	T_CASE("an announcement has the announcements' tone, while no talkgroup is on the air");
	start("");
	OK("ctcss-set 1 1 4 " MAP);                     /* 77.0 Hz */
	T_EQ(R.cfg.ctcss.announce_tone, T77);
	fresh();
	pick(1, 8);
	T_CHECK_MSG(out.said[0], "nothing was given to the announcer");
	fresh();
	clip(0);
	quiet(3000);
	T_CHECK_MSG(periods(ENG_ANNOUNCE) > 60, "%d periods of it", periods(ENG_ANNOUNCE));
	T_CHECK_MSG(fabs(level(77.0, ENG_ANNOUNCE) - ANN_PEAK) < 80, "77.0 Hz at %.0f", level(77.0, ENG_ANNOUNCE));
	T_CHECK_MSG(level(600, ENG_ANNOUNCE) > 2000, "the announcement itself at %.0f", level(600, ENG_ANNOUNCE));
	T_CHECK_MSG(level(100.0, ENG_ANNOUNCE) < NEAR && level(88.5, ENG_ANNOUNCE) < NEAR, "another tone under it");

	T_CASE("under a talkgroup that is on the air it is that talkgroup's tone, and never the announcements'");
	quiet(12000);
	fresh();
	talks(BM, 206, 1000);
	clip(ANN_TAG_MIX);                              /* an ID, mixed under the over */
	talks(BM, 206, 3000);
	quiet(1500);
	T_EQ(periods(ENG_ANNOUNCE), 0);
	T_CHECK_MSG(level(600, ENG_TX) > 300, "the ID was not under it: %.0f", level(600, ENG_TX));
	T_CHECK_MSG(level(77.0, ENG_TX) < 80, "77.0 Hz at %.0f", level(77.0, ENG_TX));
	T_CHECK_MSG(fabs(level(100.0, ENG_TX) - FULL) < 80, "100.0 Hz at %.0f", level(100.0, ENG_TX));
	quiet(12000);
	fresh();
	talks(SVX, 8, 1000);                            /* a talkgroup without a tone: none, and not the announcements' */
	clip(ANN_TAG_MIX);
	talks(SVX, 8, 3000);
	quiet(1500);
	T_CHECK_MSG(level(600, ENG_TX) > 300, "the ID was not under it: %.0f", level(600, ENG_TX));
	T_CHECK_MSG(level(77.0, ENG_TX) < 80, "77.0 Hz at %.0f", level(77.0, ENG_TX));
	quiet(12000);

	T_CASE("no tone for them, and the radio's tone for them");
	OK("ctcss-set 1 1 0 " MAP);
	fresh();
	clip(0);
	quiet(3000);
	T_CHECK(periods(ENG_ANNOUNCE) > 60);
	T_CHECK_MSG(level(77.0, ENG_ANNOUNCE) < NEAR && level(91.5, ENG_ANNOUNCE) < NEAR, "a tone under it");
	OK("channel 434925000 434925000 0 9");
	OK("ctcss-set 1 1 radio " MAP);
	fresh();
	clip(0);
	quiet(3000);
	T_CHECK_MSG(fabs(level(91.5, ENG_ANNOUNCE) - ANN_PEAK) < 80, "91.5 Hz at %.0f", level(91.5, ENG_ANNOUNCE));
	OK("channel 434925000 434925000 0 0");

	T_CASE("announcements off: nothing is queued, nothing is spoken");
	OK("ctcss-set 1 0 4 " MAP);
	T_CHECK(!R.cfg.ctcss.announce);
	quiet(100);
	fresh();
	pick(1, 26);                                    /* what is announced when they are on (above) */
	T_EQ(engine_cur_tg(R.eng), 26);                 /* it is done all the same */
	T_CHECK_MSG(!out.said[0], "%s", out.said);
	command_action_t park = { .type = CMD_PARK };
	T_CHECK(engine_api_command(R.eng, &park, "api"));
	quiet(500);
	T_CHECK_MSG(!out.said[0], "%s", out.said);
	clip(0);                                        /* one that was on its way when they were switched off */
	quiet(3000);
	T_EQ(out.keyings, 0);
	T_EQ(periods(ENG_ANNOUNCE), 0);
	T_EQ(out.tx_peak, 0);
	over(100.0, 3000, 3000);                        /* a tone still selects, and without a word */
	T_CHECK_MSG(strstr(out.told, "brandmeister 206|") && !out.said[0], "told %s, said %s", out.told, out.said);
	T_EQ(out.keyings, 0);
	OK("ctcss-set 1 1 4 " MAP);
	quiet(100);
	fresh();
	pick(1, 8);
	T_CHECK_MSG(out.said[0], "they are on again, and nothing is given to the announcer");
	stop();

	T_CASE("off in the file: none from the start, not the one that says the program runs either");
	rig_audio_conf = "[ctcss]\nannounce = off\n";
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.gate = false;
	rig_start(&R, NULL, NULL);
	engine_free(R.eng);
	rig_clear();
	engine_link_t l[1] = { { .type = SLOT_SVXLINK, .refl = (reflector_t *)&out, .default_tg = 8, .name = "reflector.example", .label = "" } };
	int slots[10] = { -1, 0, -1, -1, -1, -1, -1, -1, -1, -1 };
	R.eng = engine_new(R.mgr, l, 1, slots, 0, 700, &R.cfg, (ann_worker_t *)&out, false);    /* not a quiet start */
	rig_idle(&R, 2000);
	T_CHECK_MSG(!out.said[0], "%s", out.said);
	T_EQ(out.keyings, 0);
	rig_stop(&R);
}

/* ---- where the tones meet the level of the links ([tx] normalize) and the ceiling ([tx] limit_db), txlevel.h ----
 * The tone is added after the leveller and after everything else that is mixed, with room under the ceiling: a soft talker is
 * turned up and the tone is not. And the announcements' tone never
 * comes under what a talkgroup sends, the 100 ms that the leveller holds back included. */
static opus_chan_t *coder;
/* Somebody on a link says `pcm`, coded as that link's backend would have it: a frame a period. */
static void says(int link, const int16_t *pcm, int n)
{
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(coder, pcm + i, PERIOD, pkt, sizeof pkt);
		if (len > 0) engine_on_net_audio(R.eng, pkt, len, link);
		turn(NULL);
	}
}
/* How loud `hz` is in period p of what went out, as the peak of a sine. Hann-windowed: what lies more than 100 Hz away
 * (a voice of 1 kHz, an announcement of 600 Hz) says next to nothing of a sub-audible tone, nor the other way round. */
static double at(int p, double hz)
{
	double re = 0, im = 0, sum = 0;
	for (int i = 0; i < PERIOD; i++) {
		double w = 0.5 - 0.5 * cos(2 * M_PI * (i + 0.5) / PERIOD), ph = 2 * M_PI * hz * i / RATE;
		re += w * dac[p * PERIOD + i] * cos(ph);
		im -= w * dac[p * PERIOD + i] * sin(ph);
		sum += w;
	}
	return 2 * sqrt(re * re + im * im) / sum;
}
/* The loudest sample of the periods that went out in `state`. */
static int top(engine_state_t state)
{
	int most = 0;
	for (int p = 0; p < n_dac / PERIOD; p++)
		for (int i = 0; was[p] == state && i < PERIOD; i++)
			if (abs(dac[p * PERIOD + i]) > most) most = abs(dac[p * PERIOD + i]);
	return most;
}

static void hotspot(void)
{
	T_CASE("the same 300 ms of capture at 16 and 48 kHz, whole or in uneven pieces");
	for (int rate = 16000; rate <= 48000; rate += 32000) {
		int n = rate * CTCSS_WINDOW_MS / 1000;
		for (int i = 0; i < n; i++)
			buf[i] = (int16_t)lrint(1300 * sin(2 * M_PI * 79.7 * i / rate));
		ctcss_det_t *d = ctcss_det_new(rate, rate / 50);
		if (!d) exit(2);
		ctcss_det_want(d, CTCSS_BIT(T77) | CTCSS_BIT(T797));
		T_EQ(ctcss_det_push(d, buf, n), T797);
		ctcss_det_reset(d);
		int heard = 0;
		for (int i = 0; i < n; i += 137)
			heard = ctcss_det_push(d, buf + i, n - i < 137 ? n - i : 137);
		T_EQ(heard, T797);
		ctcss_det_free(d);
	}

	T_CASE("one window of 79.7 on the TI input selects 8670 before squelch closes, without a voice");
	with_gate = true;
	start(SPOT);
	T_EQ(config_ctcss_tone(&R.cfg, 0), T77);
	int window = RATE * CTCSS_WINDOW_MS / 1000;
	memset(buf, 0, sizeof buf);
	sig_tone(buf, window, 79.7, -28);
	t_log_reset();
	rig_squelch(&R, true);
	rig_play(&R, buf, window);
	T_EQ(audio_ctcss_heard(R.audio, 0), T797);
	T_EQ(t_log_count("ctcss: tone 79.7 heard"), 1);
	T_CHECK_MSG(!strcmp(out.told, "svxlink 8670|"), "%s", out.told);
	T_EQ(engine_cur_tg(R.eng), 8670);
	T_EQ(out.sent, 0);
	rig_squelch(&R, false);
	rig_squelch(&R, true);                  /* no audio period between these two edges */
	T_EQ(audio_ctcss_heard(R.audio, 0), 0);
	quiet(400);
	rig_squelch(&R, false);
	quiet(400);
	T_EQ(out.sent, 0);

	T_CASE("the selected reflector's return audio carries 79.7 with the normal transmit settings");
	fresh();
	talks(SVX, 8670, 3000);
	quiet(1200);
	T_CHECK(periods(ENG_TX) >= 150);
	T_CHECK_MSG(fabs(level(79.7, ENG_TX) - FULL) < 60, "79.7 at %.0f", level(79.7, ENG_TX));
	T_CHECK(level(77.0, ENG_TX) < NEAR && level(100.0, ENG_TX) < NEAR);
	printf("  TG 8670 selected by capture: 79.7 Hz at %.0f on playback (%.0f as made)\n", level(79.7, ENG_TX), FULL);

	T_CASE("one quiet window with a 2% DC offset identifies each low tone and keeps 77.0 distinct");
	static const struct { double hz; uint32_t tg; } low[] = {
		{ 67.0, 8 }, { 71.9, 1745 }, { 74.4, 8400 }, { 79.7, 8670 }, { 77.0, 8670 }
	};
	for (size_t t = 0; t < sizeof low / sizeof low[0]; t++) {
		fresh();
		t_log_reset();
		for (int i = 0; i < window; i++) buf[i] = 650;
		sig_tone(buf, window, low[t].hz, -56);
		rig_squelch(&R, true);
		rig_play(&R, buf, window);
		double heard = sa818_ctcss_hz(audio_ctcss_heard(R.audio, 0));
		T_CHECK_MSG(fabs(heard - low[t].hz) < 0.01, "%.1f Hz heard as %.1f", low[t].hz, heard);
		T_EQ(engine_cur_tg(R.eng), low[t].tg);
		T_EQ(t_log_count("ctcss: tone "), 1);
		if (low[t].hz == 77.0) T_CHECK(!out.told[0]);
		rig_squelch(&R, false);
		quiet(400);
	}
	stop();

	T_CASE("a long opening in short reads still spans a full detector window, left channel only");
	start(SPOT);
	int n = RATE * 49 / 10;
	memset(buf, 0, sizeof buf);
	sig_tone(buf, n, 79.7, -28);
	rig_squelch(&R, true);
	for (int i = 0; i < n; i += PERIOD / 2) {
		rig_feed(R.audio, buf + i, NULL, PERIOD / 2);
		rig_now += 10;
		engine_tick(R.eng, rig_now);
	}
	T_EQ(audio_ctcss_heard(R.audio, 0), T797);
	T_EQ(engine_cur_tg(R.eng), 8670);
	rig_squelch(&R, false);
	quiet(400);
	T_EQ(out.sent, 0);
	stop();

	T_CASE("quiet 79.7 above the local noise floor with converter offset, and the same noise alone");
	start(SPOT);
	for (int i = 0; i < n; i++) buf[i] = 650;
	sig_fm_noise(buf, n, -45);
	rig_over(&R, buf, n);
	T_CHECK(!out.told[0]);
	sig_tone(buf, n, 79.7, -56);
	rig_over(&R, buf, n);
	T_CHECK_MSG(!strcmp(out.told, "svxlink 8670|"), "%s", out.told);
	T_EQ(engine_cur_tg(R.eng), 8670);
	T_EQ(out.sent, 0);
	with_gate = false;
	stop();
}

static void protected_tone(void)
{
	T_CASE("the codec gets 79.7 throughout levelled SvxLink audio and its trimmed tail");
	start("normalize_target_db = -10\n" SPOT "level_db = -24\n[tx]\nlimit_db = -12\n");
	pick(1, 8670);
	fresh();
	memset(buf, 0, sizeof buf);
	sig_tone(buf, 3 * RATE, 1000, -6);
	reflector_event_t ev = { .type = RE_TALKER_START, .tg = 8670 };
	engine_on_reflector_event(R.eng, &ev, SVX);
	says(SVX, buf, 3 * RATE);
	ev.type = RE_TALKER_STOP;
	engine_on_reflector_event(R.eng, &ev, SVX);
	quiet(1200);
	double want = 32768 * pow(10, -24 / 20.0);
	int ceiling = (int)lrint(32767 * pow(10, -12 / 20.0));
	T_CHECK(periods(ENG_TX) >= 150 && level(1000, ENG_TX) > 2500);
	T_CHECK_MSG(fabs(level(79.7, ENG_TX) - want) < 60, "79.7 at %.0f, expected %.0f", level(79.7, ENG_TX), want);
	printf("  Loud TG 8670, limit_db = -12: 79.7 Hz at %.0f (%.0f as made)\n", level(79.7, ENG_TX), want);
	T_CHECK(level(77.0, ENG_TX) < NEAR && level(100.0, ENG_TX) < NEAR);
	T_CHECK(top(ENG_TX) <= ceiling);
	int last = n_dac / PERIOD - 1;
	while (last >= 0 && was[last] != ENG_TX) last--;
	T_CHECK(last > 0 && at(last, 79.7) > want * 0.9);

	T_CASE("loud announcements cannot squeeze out 100.0 Hz at the transmit ceiling");
	fresh();
	int16_t *pcm = calloc(2 * RATE, sizeof *pcm);
	sig_tone(pcm, 2 * RATE, 600, -2);
	engine_on_announce_clip(R.eng, pcm, 2 * RATE, 0);
	quiet(3000);
	T_CHECK(top(ENG_ANNOUNCE) <= ceiling && level(600, ENG_ANNOUNCE) > 4000);
	T_CHECK_MSG(fabs(level(100.0, ENG_ANNOUNCE) - want) < 60, "100.0 at %.0f, expected %.0f", level(100.0, ENG_ANNOUNCE), want);
	printf("  Loud announcement, limit_db = -12: 100.0 Hz at %.0f (%.0f as made)\n", level(100.0, ENG_ANNOUNCE), want);
	stop();

	T_CASE("full-scale peaks without a configured ceiling also leave room for the tone");
	start(SPOT);
	pcm = calloc(2 * RATE, sizeof *pcm);
	sig_tone(pcm, 2 * RATE, 600, 0);
	engine_on_announce_clip(R.eng, pcm, 2 * RATE, 0);
	quiet(3000);
	T_CHECK_MSG(level(600, ENG_ANNOUNCE) > 16000 * PRE600, "%.0f", level(600, ENG_ANNOUNCE));
	T_CHECK_MSG(fabs(level(100.0, ENG_ANNOUNCE) - ANN_PEAK) < 60, "100.0 at %.0f, expected %.0f", level(100.0, ENG_ANNOUNCE), ANN_PEAK);
	stop();
}

static void with_the_level(void)
{
	coder = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	T_CHECK(coder != NULL);
	if (!coder) return;

	T_CASE("the tone is added after the level of the links: a soft talker is turned up, the tone is not");
	start("auto_duck = off\n");
	T_CHECK(R.cfg.audio.tx_normalize && R.cfg.audio.tx_normalize_max_gain_db == 15.0f && R.cfg.audio.tx_limit_db == 0.0f);
	OK("ctcss-set 1 1 radio " MAP);
	fresh();
	memset(buf, 0, sizeof buf);
	sig_tone(buf, RATE * 4, 1000, -40);             /* 23 dB under the level the links are brought to */
	engine_on_net_talker(R.eng, BM, 206);
	says(BM, buf, RATE * 4);
	quiet(1500);
	T_CHECK_MSG(periods(ENG_TX) > 150, "%d periods of it", periods(ENG_TX));
	double up_db = 20 * log10(level(1000, ENG_TX) / (32768 * pow(10, -40 / 20.0)));
	T_CHECK_MSG(up_db > 13 && up_db < 16.5, "the talker went out %+.1f dB, not +15", up_db);   /* normalize_max_gain_db */
	T_CHECK_MSG(fabs(level(100.0, ENG_TX) - FULL) < 80, "100.0 Hz at %.0f, not %.0f", level(100.0, ENG_TX), FULL);
	printf("\n  A talker at -40 dBFS went out %+.1f dB; the tone under it at %.0f (%.0f as made)\n", up_db, level(100.0, ENG_TX), FULL);
	stop();

	T_CASE("the ceiling holds the tone as it holds the rest of what is transmitted");
	const int ceiling = (int)lrint(32767 * pow(10, -12 / 20.0));
	for (int k = 0; k < 2; k++) {
		start(k ? "[ctcss]\nannounce_level_db = -16\n[tx]\nlimit_db = -12\n" : "[ctcss]\nannounce_level_db = -16\n");
		T_CHECK(R.cfg.audio.tx_limit_db == (k ? -12.0f : 0.0f));
		OK("ctcss-set 1 1 4 " MAP);             /* 77.0 Hz under the announcements */
		fresh();
		clip(0);                                /* 600 Hz with its peaks at -12 dBFS, and the tone at -16 dBFS */
		quiet(3000);
		T_CHECK_MSG(periods(ENG_ANNOUNCE) > 60, "%d periods of it", periods(ENG_ANNOUNCE));
		int most = top(ENG_ANNOUNCE);
		if (k)
			T_CHECK_MSG(most <= ceiling, "a sample at %d, over the ceiling of %d", most, ceiling);
		else            /* ... which the two of them, 600 Hz after its pre-emphasis, go over by a quarter without it */
			T_CHECK_MSG(most > ceiling + 1500, "the loudest sample at %d", most);
		T_CHECK_MSG(level(77.0, ENG_ANNOUNCE) > (k ? FULL / 2 : FULL - 80), "77.0 Hz at %.0f", level(77.0, ENG_ANNOUNCE));
		T_CHECK_MSG(level(600, ENG_ANNOUNCE) > 4000 * PRE600, "the announcement itself at %.0f", level(600, ENG_ANNOUNCE));
		printf("  %s: the loudest sample %d, 77.0 Hz at %.0f, 600 Hz at %.0f\n", k ? "limit_db = -12" : "no ceiling",
		       most, level(77.0, ENG_ANNOUNCE), level(600, ENG_ANNOUNCE));
		stop();
	}

	T_CASE("no announcements' tone under what a talkgroup sends: what the leveller holds back goes out first");
	start("auto_duck = off\ntrim_end_ms = 0\n");      /* the whole of what the talker said is sent, its end too */
	OK("ctcss-set 1 1 4 " MAP);                     /* talkgroup 8 of the reflector has no tone; announcements 77.0 Hz */
	fresh();
	memset(buf, 0, sizeof buf);
	sig_tone(buf, RATE * 2, 1000, -20);
	reflector_event_t ev = { .type = RE_TALKER_START, .tg = 8 };
	snprintf(ev.callsign, sizeof ev.callsign, "ON4XYZ");
	engine_on_reflector_event(R.eng, &ev, SVX);
	says(SVX, buf, RATE);
	clip(0);                                        /* an announcement while the talkgroup is on the air: it waits */
	says(SVX, buf + RATE, RATE);
	ev.type = RE_TALKER_STOP;                       /* ... until the over has ended, which waits for the look-ahead */
	engine_on_reflector_event(R.eng, &ev, SVX);
	quiet(4000);
	int talk = 0, tone = 0, both = 0, last_talk = -1, first_tone = -1;
	for (int p = 0; p < n_dac / PERIOD; p++) {
		bool t = at(p, 1000) > 300, a = at(p, 77.0) > 1000;
		talk += t;
		tone += a;
		both += t && a;
		if (t) last_talk = p;
		if (a && first_tone < 0) first_tone = p;
	}
	T_CHECK_MSG(talk >= 100, "%d periods of the talkgroup went out, of the 100 it said", talk);     /* its last 100 ms too */
	T_CHECK_MSG(tone >= 70, "%d periods with the announcements' tone", tone);
	T_CHECK_MSG(both == 0, "%d periods with the talkgroup and the announcements' tone", both);
	T_CHECK_MSG(first_tone > last_talk, "the announcements' tone from period %d, the talkgroup until %d", first_tone, last_talk);
	T_CHECK_MSG(level(77.0, ENG_TX) < 80, "77.0 Hz at %.0f while the talkgroup was on the air", level(77.0, ENG_TX));
	printf("  SvxLink's talker, then an announcement: %d periods of the talkgroup (to period %d), %d of the announcements' "
	       "tone (from period %d), %d with both\n", talk, last_talk, tone, first_tone, both);
	stop();
	protected_tone();
	opus_chan_free(coder);
	coder = NULL;
}

/* The voice gate decides on what is left when the tone is out: a carrier with a tone and nobody speaking is no voice. */
static void no_voice(void)
{
	T_CASE("a tone is no voice: the gate lets nothing of an over through that has only a tone");
	with_gate = true;
	start("[ctcss]\ntone.100.0 = brandmeister 206\n");
	memset(buf, 0, sizeof buf);
	sig_tone(buf, RATE * 4, 100.0, -20);            /* a loud one */
	sig_noise(buf, RATE * 4, -60);
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= RATE * 4; i += PERIOD) turn(buf + i);
	rig_squelch(&R, false);
	quiet(1200);
	T_CHECK_MSG(strstr(out.told, "brandmeister 206|"), "%s", out.told);      /* it selects all the same */
	T_CHECK_MSG(out.sent == 0, "%d frames of a tone went to the link", out.sent);
	{
		int16_t *voice = NULL;
		int n = sig_wav("cmu_us_clb_arctic_a0003.wav", &voice);
		T_CHECK(n > RATE * 2);
		if (n > RATE * 2) {                     /* a voice with the tone under it does go */
			if (n > RATE * 5) n = RATE * 5;
			sig_tone(voice, n, 100.0, -28);
			fresh();
			rig_squelch(&R, true);
			for (int i = 0; i + PERIOD <= n; i += PERIOD) turn(voice + i);
			rig_squelch(&R, false);
			quiet(1200);
			T_CHECK_MSG(out.sent > 50, "%d frames of a voice", out.sent);
		}
		free(voice);
	}
	stop();
	with_gate = false;
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0000,1,0000") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	defaults();
	the_map();
	map_off();
	tone_levels();
	announcements();
	follow();
	hotspot();
	with_the_level();
	no_voice();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("ctcss");
}
