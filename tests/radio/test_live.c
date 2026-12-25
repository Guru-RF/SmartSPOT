/* test_live.c — the Radio page while the receiver hears something all the time: a carrier with noise that does not go
 * away, a station that talks on and on. What is set there is set at once, as on a quiet channel: the input gain, the
 * output level, the channel and its tone, a calibration, the parrot. The over that is on when the receiver is taken for
 * something of the page's own (a calibration, another channel) ends there for the links, and the rest of it goes to
 * nobody, as does an over that begins while the module is being set. What transmits is still waited for, and said so in its own words; the output test still needs a quiet
 * channel; nothing is transmitted while the module is being set, nor on a channel that it may not have; and the module
 * is never set while the PTT line is down. A module that does not take a channel, takes none, or does not answer, and a
 * codec that does not take a gain, are said as they are, with the noise there too.
 *
 * The real radioctl.c, engine.c, radio.c, serial_worker.c, sa818.c, levels.c, calibrate.c and audio.c on rig.c: the
 * module on a pseudo-terminal, the codecs' controls, a PTT line that tells what the module had each time it went down.
 * Time is the rig's; recorded speech (speech/), made-up noise; no radio. On the source from before this (make live-red)
 * the checks fail, not the compiler. */
#include "page.h"
#include "util.h"

#include <math.h>

#define S20  (RATE * 20)
#define SPEECH "cmu_us_clb_arctic_a0003.wav"
#define HOME "0,434.9250,434.9250,0012,3,0012"      /* what the module has at every start of the rig */

static int16_t talk[S20 + RATE], hiss[S20 + RATE];
static enum { NOTHING, NOISE, VOICE } sound;       /* what is there while the squelch is open */
static int      at_pos;
static int      keep_every;                       /* ms between two cal-keep of the page; 0: no calibration is watched */
static uint64_t asked_at;
static char     keyed_on[16][64];                 /* what the module had each time the PTT line went down */
static int      n_keyed;
static uint8_t  pkt[8];                           /* a frame from a link: nothing in it */

static void on_ptt(bool on)
{
	if (on && n_keyed < 16) module_group(&M, keyed_on[n_keyed], sizeof keyed_on[0]);
	if (on) n_keyed++;
}

/* what the converter gets: what is there, through the gain the codec had four periods ago */
static double gain_db(void)
{
	static long past[5];
	for (int i = 4; i > 0; i--) past[i] = past[i - 1];
	past[0] = rig_ctls[0].v[0];
	return rig_ctls == TI ? 0.5 * (double)(past[4] - 33) : 0.75 * (double)(past[4] - 12);
}
static const int16_t *heard(void)
{
	static int16_t p[PERIOD];
	double db = gain_db();
	if (!rig_cos_level || sound == NOTHING) return NULL;
	memcpy(p, (sound == VOICE ? talk : hiss) + at_pos, sizeof p);
	at_pos = (at_pos + PERIOD) % (S20 + RATE - RATE % PERIOD - PERIOD);
	sig_gain(p, PERIOD, db);
	return p;
}
/* what the page hears to one line, while the receiver goes on hearing what it hears */
static const char *say(const char *line)
{
	char l[200];
	size_t n = 0;
	snprintf(l, sizeof l, "%s\n", line);
	int fd = client(l);
	reply[0] = '\0';
	for (int i = 0; i < 3000 && fd >= 0; i++) {
		turn(heard());
		ssize_t k = read(fd, reply + n, sizeof reply - 1 - n);
		if (k == 0) break;
		if (k > 0) { n += (size_t)k; reply[n] = '\0'; }
		else if (i > 3) t_msleep(5);                /* the module and the serial worker are threads in real time */
	}
	if (fd >= 0) close(fd);
	return reply;
}
#define YES(line)      T_CHECK_MSG(strstr(say(line), "\"ok\":true") == reply + 1, "%s: %s", line, reply)
#define NOT(line, why) T_CHECK_MSG(strstr(say(line), "\"ok\":false") && strstr(reply, why), "%s: %s", line, reply)

static void go_on(int ms)
{
	for (uint64_t end = rig_now + (uint64_t)ms; rig_now < end;) {
		if (keep_every && rig_now - asked_at >= (uint64_t)keep_every) { asked_at = rig_now; say("cal-keep " ID); }
		else turn(heard());
	}
}
static void on(int what) { sound = what; if (!rig_cos_level) rig_squelch(&R, true); }
static void off(void) { if (rig_cos_level) rig_squelch(&R, false); sound = NOTHING; }
static const char *group(void) { static char g[64]; module_group(&M, g, sizeof g); return g; }
static bool phase(const char *p) { char w[40]; snprintf(w, sizeof w, "\"phase\":\"%s\"", p); return strstr(say("cal-keep " ID), w) != NULL; }
static int  number(const char *name) { char w[40]; snprintf(w, sizeof w, "\"%s\":", name); const char *p = strstr(reply, w); return p ? atoi(p + strlen(w)) : -1; }
static bool noted(void)
{
	char f[300];
	util_state_path(R.cfg.reflector[0].state_dir, "cal_input", f, sizeof f);
	return access(f, F_OK) == 0;
}
static void start(rig_ctl_t *k, int n, codec_t codec)
{
	card(k, n);
	k[0].v[0] = k[0].v[1] = codec == CODEC_TI3204 ? 33 : 12;
	module_set_group(&M, HOME);
	up(codec, true);
	keep_every = 0;
	n_keyed = 0;
	M.keyed_sets = 0;
}
static void stop(void) { off(); keep_every = 0; down(); }
/* a link that has something to say, for a while: the transmitter goes down when nothing else has the channel */
static void link_talks(int ms) { for (int t = 0; t < ms; t += 20) { engine_on_net_audio(R.eng, pkt, 3, 0); turn(heard()); } }
static void until_quiet(void) { for (int t = 0; t < 30000 && (!engine_quiet(R.eng) || out.keyed); t += 20) turn(heard()); }
#ifdef T_OLD_GATE   /* the source from before this (make live-red) has no engine_uses(): what engine_busy() says, the squelch first */
static bool retuning(void) { const char *b = engine_busy(R.eng, rig_now); return b && !strcmp(b, "radio"); }
#else               /* the module is given a channel (engine_set_retune) */
static bool retuning(void) { return engine_uses(R.eng) & ENGINE_RETUNE; }
#endif

/* ---- the ordinary settings ---- */
static void settings(rig_ctl_t *k, int n, codec_t codec)
{
	bool ti = codec == CODEC_TI3204;
	T_CASE(ti ? "a carrier with noise that does not end, on a TLV320AIC3204: every setting at once, and nothing keyed"
	          : "a carrier with noise that does not end, on a WM8960: every setting at once, and nothing keyed");
	start(k, n, codec);
	radio_config_t *r = &R.cfg.radios[0];
	on(NOISE); go_on(3000);
	T_CHECK(!engine_quiet(R.eng));                  /* something is received, and that is all */
	int sets = M.sets;
	if (ti) {
		YES("level input 40"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"key\":\"ti_input\",\"value\":40"), "%s", reply);
		T_EQ(TI[0].v[0], 40); T_EQ(TI[0].v[1], 40); T_EQ(R.cfg.audio.ti_input, 40);
		YES("level output 9"); T_EQ(TI[2].v[0], 9); T_EQ(TI[2].v[1], 9); T_EQ(TI[1].v[0], 104);      /* the line-out driver, not the converter */
#ifdef TI_LO_GAIN_0DB       /* the source from before this (make live-red) has no such key */
		T_EQ(R.cfg.audio.ti_lo_gain, 9);
#endif
	} else {
		YES("level input 30"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"key\":\"capture_pct\",\"value\":30"), "%s", reply);
		T_EQ(WM[0].v[0], 63 * 30 / 100); T_EQ(R.cfg.audio.capture_pct, 30);
		YES("level output 50"); T_EQ(R.cfg.audio.headphone_pct, 50);
	}
	YES("channel 433450000 433450000 0 9"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_CHECK_MSG(!strcmp(group(), "0,433.4500,433.4500,0009,3,0012"), "%s", group());
	T_EQ(r->freq_rx_hz, 433450000); T_EQ(r->freq_tx_hz, 433450000); T_EQ(r->ctcss_tx, 9);
	T_EQ(radio_mgr_state(R.mgr, 0)->channel.freq_rx_hz, 433450000);
	YES("channel 433450000 433450000 1 9");         /* wide */
	T_CHECK_MSG(!strcmp(group(), "1,433.4500,433.4500,0009,3,0012"), "%s", group());
	YES("channel 433450000 433450000 1 12");        /* another tone */
	T_CHECK_MSG(!strcmp(group(), "1,433.4500,433.4500,0012,3,0012"), "%s", group());
	T_EQ(M.sets, sets + 3);
	YES("get");
	T_CHECK_MSG(strstr(reply, "\"rx_hz\":433450000,\"tx_hz\":433450000,\"wide\":true,\"tx_tone\":\"100.0\""), "%s", reply);
	T_CHECK_MSG(strstr(reply, ti ? "\"input\":{\"value\":40," : "\"input\":{\"value\":30,"), "%s", reply);
	if (ti) {                                       /* a codec that does not take it, in the noise as well */
		for (int how = 1; how <= 2; how++) {           /* a write that does nothing; one that fails */
			TI[0].stuck = how;
			NOT("level input 45", "has the one it had");
			T_CHECK_MSG(TI[0].v[0] == 40 && TI[0].v[1] == 40 && R.cfg.audio.ti_input == 40, "%d: %ld %ld, %d", how,
			            TI[0].v[0], TI[0].v[1], R.cfg.audio.ti_input);
			TI[0].stuck = 0;
		}
		YES("get"); T_CHECK_MSG(strstr(reply, "\"input\":{\"value\":40,"), "%s", reply);
		TI[0].stuck = 3;                                /* one that ends up elsewhere: said as it is */
		NOT("level input 45", "nor the old one");
		TI[0].stuck = 0;
		T_EQ(R.cfg.audio.ti_input, 40);
		YES("get"); T_CHECK_MSG(strstr(reply, "\"input\":{\"value\":41,"), "%s", reply);
		YES("level input 40"); T_EQ(TI[0].v[0], 40); T_EQ(TI[0].v[1], 40);
	}
	go_on(3000);                                    /* the noise goes on */
	T_EQ(out.keyings, 0); T_EQ(M.keyed_sets, 0); T_EQ(out.sent, 0); T_EQ(out.said[0], 0);
	off(); go_on(1500);
	T_CHECK(engine_quiet(R.eng));
	stop();
}

/* ---- another channel while a station talks ---- */
static void retunes(void)
{
	T_CASE("another channel while a station talks: that over ends there for the link, and nothing more of it goes out, also not when the squelch closes before its end has gone out");
	start(TI, 6, CODEC_TI3204);
	on(VOICE); go_on(3000);
	T_CHECK_MSG(out.sent > 50 && out.stops == 0, "%d frames, %d ends before", out.sent, out.stops);
	int fd = client("channel 433450000 433450000 0 9\n");
	for (int i = 0; i < 3 && !retuning(); i++) turn(heard());
	T_CHECK(retuning());   /* the line is taken: the over ends here for the link */
	int cut = out.sent;
	off();                                          /* the squelch closes at once: the end of the over is still to go out */
	T_EQ(out.stops, 0);
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"read_back\":true"), "%s", reply);
	for (int t = 0; t < 2000; t += 20) turn(NULL);
	T_CHECK_MSG(out.stops == 1 && out.sent == cut, "the link: %d ends, %d frames after the cut", out.stops, out.sent - cut);
	T_EQ(out.keyings, 0); T_EQ(M.keyed_sets, 0);
	T_CHECK_MSG(!strcmp(group(), "0,433.4500,433.4500,0009,3,0012"), "%s", group());
	T_CASE("... and the next over goes out as always");
	on(VOICE); go_on(3000); off(); go_on(1500);
	T_CHECK_MSG(out.sent > cut + 50 && out.stops == 2, "the next over: %d frames, %d ends", out.sent - cut, out.stops);

	T_CASE("an over that begins while the module is being set goes to nobody, to its end; the one after it goes out");
	int was = out.sent, ends = out.stops;
	M.slow_ms = 300;                                /* the module takes its time */
	fd = client("channel 433500000 433500000 0 9\n");
	for (int i = 0; i < 3 && !retuning(); i++) turn(NULL);
	T_CHECK(retuning());
	on(VOICE);                                      /* somebody keys up just then */
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"read_back\":true"), "%s", reply);
	M.slow_ms = 0;
	go_on(3000); off(); go_on(1500);                /* and talks on, on the new channel */
	T_CHECK_MSG(out.sent == was && out.stops == ends, "the link: %d frames, %d ends", out.sent - was, out.stops - ends);
	T_CHECK_MSG(!strcmp(group(), "0,433.5000,433.5000,0009,3,0012"), "%s", group());
	on(VOICE); go_on(3000); off(); go_on(1500);
	T_CHECK_MSG(out.sent > was + 50 && out.stops == ends + 1, "the next over: %d frames, %d ends", out.sent - was, out.stops - ends);
	T_EQ(out.keyings, 0); T_EQ(M.keyed_sets, 0);
	stop();
}

/* ---- a calibration ---- */
static void calibrations(void)
{
	T_CASE("calibrated in a carrier with noise that was there before and stays: no voice, so nothing is set");
	start(TI, 6, CODEC_TI3204);
	on(NOISE); go_on(2000);
	keep_every = 600; asked_at = rig_now;
	T_CHECK_MSG(strstr(say("cal-start " ID), "\"ok\":true,\"phase\":\"wait\""), "%s", reply);
	T_CHECK(noted());
	go_on(CAL_WAIT_MS + 600);
	T_CHECK_MSG(phase("over") && strstr(reply, "no voice was heard"), "%s", reply);
	T_EQ(TI[0].v[0], 33); T_EQ(TI[0].v[1], 33); T_EQ(R.cfg.audio.ti_input, -1); T_CHECK(!noted());
	NOT("cal-apply " ID, "nothing to be set");
	T_EQ(out.sent, 0); T_EQ(out.keyings, 0);
	keep_every = 0;
	off(); go_on(1500);

	T_CASE("calibrated while a station talks that began before it: that over ends for the link, is measured, and the gain is set and read back");
	on(VOICE); go_on(3000);
	T_CHECK_MSG(out.sent > 50 && out.stops == 0, "%d frames, %d ends before", out.sent, out.stops);
	keep_every = 600; asked_at = rig_now;
	T_CHECK_MSG(strstr(say("cal-start " ID), "\"ok\":true,\"phase\":\"wait\""), "%s", reply);
	int then = out.sent;
	go_on(1000);
	T_CHECK_MSG(out.stops == 1 && out.sent <= then + 2, "the link: %d ends, %d frames after the start", out.stops, out.sent - then);
	then = out.sent;
	go_on(26000);
	T_CHECK_MSG(phase("ready"), "%s", reply);
	int to = number("to");
	T_CHECK_MSG(TI[0].v[0] == 33 && to > 33, "%ld, to %d", TI[0].v[0], to);
	T_CHECK_MSG(strstr(say("cal-apply " ID), "\"ok\":true") && number("value") == to, "%s", reply);
	T_CHECK_MSG(strstr(say("cal-done " ID), "\"ok\":true"), "%s", reply);
	T_CHECK_MSG(phase("over") && strstr(reply, "\"why\":\"\""), "%s", reply);
	keep_every = 0;
	T_EQ(TI[0].v[0], to); T_EQ(TI[0].v[1], to); T_EQ(R.cfg.audio.ti_input, to); T_CHECK(!noted());
	YES("get");
	char want[40];
	snprintf(want, sizeof want, "\"input\":{\"value\":%d,", to);
	T_CHECK_MSG(strstr(reply, want) && strstr(reply, "\"cal\":{\"on\":false,\"stuck\":false}"), "%s", reply);
	go_on(3000);                                    /* the same over, still: it stays here to its end */
	T_EQ(out.sent, then); T_EQ(out.keyings, 0); T_EQ(out.n_digits, 0);
	off(); go_on(1500);
	on(VOICE); go_on(4000); off(); go_on(1500);
	T_CHECK_MSG(out.sent > then + 100 && out.stops == 2, "the next over: %d frames, %d ends", out.sent - then, out.stops);

	T_CASE("cancelled while the station goes on: the gain it had, at once, and the rest of that over stays here");
	TI[0].v[0] = TI[0].v[1] = 33;
	on(VOICE); go_on(2000);
	keep_every = 600; asked_at = rig_now;
	T_CHECK_MSG(strstr(say("cal-start " ID), "\"ok\":true"), "%s", reply);
	go_on(4000);
	T_CHECK(TI[0].v[0] != 33);
	T_CHECK_MSG(strstr(say("cal-stop " ID), "\"ok\":true"), "%s", reply);
	T_EQ(TI[0].v[0], 33); T_CHECK(!noted());
	keep_every = 0;
	then = out.sent;
	go_on(3000);
	T_EQ(out.sent, then); T_EQ(out.keyings, 0);
	off(); go_on(1500);
	stop();

	T_CASE("a WM8960, while a station talks: measured and set");
	start(WM, 3, CODEC_WM8960);
	on(VOICE); go_on(2000);
	keep_every = 600; asked_at = rig_now;
	T_CHECK_MSG(strstr(say("cal-start " ID), "\"ok\":true"), "%s", reply);
	go_on(27000);
	T_CHECK_MSG(phase("ready"), "%s", reply);
	to = number("to");
	say("cal-apply " ID);
	T_CHECK_MSG(strstr(say("cal-done " ID), "\"ok\":true"), "%s", reply);
	keep_every = 0;
	T_EQ(R.cfg.audio.capture_pct, to); T_EQ(WM[0].v[0], WM[0].v[1]);
	T_EQ(out.keyings, 0);
	stop();
}

/* ---- what transmits ---- */
static void transmitting(void)
{
	T_CASE("a link's over that goes out is waited for, and said so: the channel, the output level, a calibration, the test");
	start(TI, 6, CODEC_TI3204);
	rig_on_ptt = on_ptt;
	int sets = M.sets;
	link_talks(500);
	T_CHECK(out.keyed);
	NOT("channel 433450000 433450000 0 9", "transmitting");
	NOT("level output 9", "transmitting");
	NOT("cal-start " ID, "transmitting");
	NOT("test-start " ID, "transmitting");
	YES("level input 41");                          /* the receiver's own: it is set */
	T_EQ(TI[0].v[0], 41); T_EQ(R.cfg.audio.ti_input, 41);
	T_EQ(M.sets, sets);
	T_CASE("... and so is the transmitter's tail: the module is not set while the PTT line is down");
	for (int t = 0; t < 5000 && radio_mgr_state(R.mgr, 0)->ptt; t += 20) turn(NULL);
	T_CHECK(radio_mgr_state(R.mgr, 0)->carrier && out.keyed);
	NOT("channel 433450000 433450000 0 9", "transmitting");
	T_EQ(M.sets, sets); T_EQ(M.keyed_sets, 0);
	go_on(400);
	T_CHECK(!out.keyed);
	YES("channel 433450000 433450000 0 9");
	T_EQ(M.keyed_sets, 0);

	T_CASE("a key that comes while the module is being set waits for it, and goes out on the new channel");
	M.slow_ms = 300;
	n_keyed = 0;
	int fd = client("channel 434000000 434000000 0 9\n");
	turn(NULL); turn(NULL);
	NOT("channel 432000000 432000000 0 9", "another channel");
	NOT("level input 40", "another channel");
	NOT("cal-start " ID, "another channel");
	NOT("parrot on", "another channel");
	link_talks(200);
	engine_on_announce_clip(R.eng, calloc(RATE, sizeof(int16_t)), RATE, ANN_TAG_NORMAL);
	T_CHECK(!out.keyed); T_EQ(n_keyed, 0);
	T_EQ(R.cfg.radios[0].freq_rx_hz, 433450000);   /* not before the module has it */
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"changed\":true,\"read_back\":true"), "%s", reply);
	M.slow_ms = 0;
	T_EQ(R.cfg.radios[0].freq_rx_hz, 434000000);
	until_quiet();
	T_CHECK_MSG(n_keyed >= 1 && strstr(keyed_on[0], "434.0000,434.0000,0009"), "%d: %s", n_keyed, keyed_on[0]);
	n_keyed = 0;
	link_talks(300); until_quiet();
	T_CHECK_MSG(n_keyed == 1 && strstr(keyed_on[0], "434.0000,434.0000,0009"), "%d: %s", n_keyed, keyed_on[0]);
	T_EQ(M.keyed_sets, 0);

	T_CASE("a module that does not answer for 20 s: the channel stays closed, and each that asks is told so");
	M.slow_ms = 1500;                               /* of this machine's time: the rig's goes much faster */
	n_keyed = 0;
	for (int i = 0; i < 3; i++)                     /* as if the sound card had not taken the end of an over before */
		radio_push_tx_audio(R.mgr, 0, pkt, 3);
	int left = radio_tx_pending(R.mgr, 0);
	T_CHECK(!out.keyed && left == 3);
	fd = client("channel 433450000 433450000 0 9\n");          /* (non-blocking) */
	ssize_t k = 0;
	for (int t = 0; t < 21000 && (k = read(fd, reply, sizeof reply - 1)) <= 0; t += 20) {
		turn(NULL);
		if (t % 1000 == 500 && retuning())
			engine_on_net_audio(R.eng, pkt, 3, 0);  /* a link that has something now and then, once it is under way */
	}
	reply[k > 0 ? k : 0] = '\0';
	T_CHECK_MSG(strstr(reply, "does not answer: restart"), "%s", reply);
	close(fd);
	T_CHECK_MSG(radio_tx_pending(R.mgr, 0) == 0, "%d frames for the transmitter, %d before", radio_tx_pending(R.mgr, 0), left);
	NOT("level input 40", "does not answer: restart");
	NOT("channel 432000000 432000000 0 9", "does not answer: restart");
	T_CHECK(!out.keyed); T_EQ(n_keyed, 0);
	for (int i = 0; i < 400 && retuning(); i++) { turn(NULL); t_msleep(10); }
	M.slow_ms = 0;
	T_CHECK(!retuning());    /* it did answer in the end, and has that channel */
	T_EQ(R.cfg.radios[0].freq_rx_hz, 433450000);
	T_CHECK_MSG(strstr(group(), "433.4500,433.4500,0009"), "%s", group());
	YES("level input 40");
	YES("channel 434000000 434000000 0 9");
	T_EQ(M.keyed_sets, 0);

	T_CASE("a module that does not take it, while a carrier is there: the channel it had, and transmits there again");
	on(NOISE); go_on(1000);
	M.refuse = 2;
	NOT("channel 434500000 434500000 0 9", "it is on the channel it was on");
	T_CHECK_MSG(strstr(group(), "434.0000,434.0000,0009"), "%s", group());
	T_EQ(R.cfg.radios[0].freq_rx_hz, 434000000);
	off(); go_on(1500);
	n_keyed = 0;
	link_talks(300); until_quiet();
	T_CHECK_MSG(n_keyed == 1 && strstr(keyed_on[0], "434.0000,434.0000,0009"), "%d: %s", n_keyed, keyed_on[0]);

	T_CASE("a module whose channel nobody knows any more: nothing is transmitted until it has one again");
	M.refuse = 99; M.deaf = 1;
	NOT("channel 433000000 433000000 0 9", "restart");
	M.refuse = 0; M.deaf = 0;
	n_keyed = 0;
	link_talks(500); go_on(2000);
	engine_on_announce_clip(R.eng, calloc(RATE, sizeof(int16_t)), RATE, ANN_TAG_NORMAL);
	go_on(2000);
	T_EQ(n_keyed, 0); T_CHECK(!out.keyed);
	NOT("test-start " ID, "no channel that is known");
	NOT("cal-start " ID, "no channel that is known");
	YES("get"); T_CHECK_MSG(strstr(reply, "\"quiet\":false"), "%s", reply);
	YES("level input 40");                          /* the codec's: as always */
	YES("channel 434000000 434000000 0 9");         /* the same channel once more: now it is known */
	T_CHECK_MSG(strstr(reply, "\"read_back\":true"), "%s", reply);
	until_quiet();                                  /* what waited is said now, there */
	T_CHECK_MSG(n_keyed == 1 && strstr(keyed_on[0], "434.0000,434.0000,0009"), "%d: %s", n_keyed, keyed_on[0]);
	T_EQ(M.keyed_sets, 0);
	T_CASE("... and so is the one it had, when it takes that back instead of a new one");
	M.refuse = 99; M.deaf = 1;
	NOT("channel 433000000 433000000 0 9", "restart");
	M.refuse = 0; M.deaf = 0;
	n_keyed = 0;
	engine_on_announce_clip(R.eng, calloc(RATE, sizeof(int16_t)), RATE, ANN_TAG_NORMAL);
	go_on(1000);
	T_EQ(n_keyed, 0);
	M.refuse = 1;                                   /* the new one not; the one it had, read back */
	NOT("channel 433000000 433000000 0 9", "it is on the channel it was on");
	T_EQ(R.cfg.radios[0].freq_rx_hz, 434000000);
	until_quiet();
	T_CHECK_MSG(n_keyed == 1 && strstr(keyed_on[0], "434.0000,434.0000,0009"), "%d: %s", n_keyed, keyed_on[0]);
	YES("get"); T_CHECK_MSG(strstr(reply, "\"quiet\":true"), "%s", reply);
	T_EQ(M.keyed_sets, 0);
	rig_on_ptt = NULL;
	stop();

	T_CASE("the output test still needs a quiet channel, and says so");
	start(TI, 6, CODEC_TI3204);
	on(NOISE); go_on(500);
	NOT("test-start " ID, "in use");
	go_on(1000);
	T_EQ(out.keyings, 0);
	off(); go_on(1500);
	T_CASE("... and what the output test is on for is not cut short by a setting: it says it is on");
	YES("test-start " ID);
	NOT("channel 433450000 433450000 0 9", "output test");
	NOT("level output 9", "output test");
	NOT("cal-start " ID, "output test");
	YES("level input 40");
	YES("test-stop");
	stop();
}

/* ---- the parrot ---- */
static void parrot(void)
{
	T_CASE("the parrot armed while a station talks: that over goes on to the link and is not played back; the next one is");
	start(TI, 6, CODEC_TI3204);
	on(VOICE); go_on(3000);
	int was = out.sent;
	T_CHECK(was > 50);
	YES("parrot on"); T_CHECK_MSG(strstr(reply, "\"armed\":true"), "%s", reply);
	go_on(3000);
	T_CHECK_MSG(out.sent > was + 100, "%d frames after it was armed", out.sent - was);
	off(); go_on(3000);
	T_EQ(out.keyings, 0);                           /* nothing of it is played back */
	T_EQ(out.stops, 1);
	int s = out.sent;
	on(VOICE); go_on(3000); off();
	go_on(6000);
	T_CHECK_MSG(out.sent == s && out.keyings == 1 && out.keyed_ms >= 2500, "%d frames to the link, keyed %d times for %d ms", out.sent - s, out.keyings, out.keyed_ms);
	YES("parrot off");
	T_CASE("... armed and disarmed in one over: it goes on to the link, whole");
	on(VOICE); go_on(2000);
	was = out.sent;
	YES("parrot on"); go_on(1000); YES("parrot off"); go_on(2000);
	T_CHECK_MSG(out.sent > was + 100, "%d frames", out.sent - was);
	off(); go_on(3000);
	T_EQ(out.keyings, 1);
	stop();
}

int main(void)
{
	int16_t *v;
	int n = sig_wav(SPEECH, &v);
	if (n <= 0) { fprintf(stderr, "no speech\n"); return 2; }
	for (int i = 0; i < S20 + RATE; i++) talk[i] = v[i % n];
	free(v);
	sig_gain(talk, S20 + RATE, -15);
	sig_fm_noise(hiss, S20 + RATE, -20);
	if (module_start(&M, HOME) != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	settings(TI, 6, CODEC_TI3204);
	settings(WM, 3, CODEC_WM8960);
	retunes();
	calibrations();
	transmitting();
	parrot();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("live");
}
