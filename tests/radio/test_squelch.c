/* test_squelch.c — the module's squelch level from the Radio page: a whole number from 1 to 8, given to the module
 * the way a channel is (the same checks, read back, the channel it had again when it is not taken), while somebody is
 * received too, and never while the PTT line is down. Nothing else of the channel changes with it: frequencies, width,
 * both tones; no filter, no volume is sent to the module; nothing is keyed. A level the program is started without is 8.
 *
 * Real radioctl.c, serial_worker.c, sa818.c, radio.c, engine.c and config.c on the stand-ins of rig.c (the module on a
 * pseudo-terminal), with the WM8960 board's codec and with the TLV320AIC3204 board's. On the earlier source (make squelch-red)
 * the checks fail, not the compiler. */
#include "t.h"
#include "rig.h"
#include "config.h"
#include "radioctl.h"
#include "sa818.h"

#include <stdio.h>
#include <string.h>

#include "page.h"

static const char *group(void) { static char g[64]; module_group(&M, g, sizeof g); return g; }

/* what the module was told since the last look: only setting and reading the group, and nothing else */
static bool only_group(void)
{
	char h[2048];
	module_heard(&M, h, sizeof h);
	for (char *l = strtok(h, "|"); l; l = strtok(NULL, "|"))
		if (strncmp(l, "AT+DMOSETGROUP", 14) && strcmp(l, "AT+DMOREADGROUP") && strcmp(l, "RSSI?")) {    /* = or : (sa818.c) */
			fprintf(stderr, "the module was told: %s\n", l);
			return false;
		}
	return true;
}

static void defaults(void)
{
	T_CASE("a configuration that says nothing of it: 8, the module's highest");
	config_t c;
	rig_defaults(&c);
	T_EQ(c.radios[0].squelch, 8);
	config_t d;

	T_CASE("one that says so keeps its own, 0 too");
	static const char *const SAID[] = { "0", "1", "5", "8" };
	for (int k = 0; k < 4; k++) {
		char p[300];
		snprintf(p, sizeof p, "%s/sq%d.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".", k);
		FILE *f = fopen(p, "w");
		fprintf(f, "[node]\ncallsign = N0TEST\n[reflector]\nhost = reflector.example\nauth_mode = authkey\nauth_key = x\n"
		           "[radio.main]\nserial_port = /dev/null\nfreq_rx = 434.9250\nfreq_tx = 434.9250\nsquelch = %s\n", SAID[k]);
		fclose(f);
		memset(&d, 0, sizeof d);
		config_defaults(&d);
		T_EQ(config_load(&d, p), 0);
		T_EQ(d.radios[0].squelch, SAID[k][0] - '0');
	}
}

static void levels(codec_t codec, rig_ctl_t *k, int n)
{
	const radio_config_t *r = &R.cfg.radios[0];
	T_CASE(codec == CODEC_WM8960 ? "the squelch level on the WM8960 board: each of them, and the rest as it was"
	                             : "the squelch level on the TLV320AIC3204 board: each of them, and the rest as it was");
	card(k, n);
	up(codec, true);
	module_set_group(&M, "0,434.9250,434.9250,0012,3,0012");
	module_heard(&M, reply, sizeof reply);
	OK("get"); T_CHECK_MSG(strstr(reply, "\"squelch\":3"), "%s", reply);
	int sets = M.sets, w = writes();
	OK("squelch 3"); T_CHECK_MSG(strstr(reply, "\"changed\":false"), "%s", reply); T_EQ(M.sets, sets);
	for (int v = 1; v <= 8; v++) {
		char l[32], want[64];
		snprintf(l, sizeof l, "squelch %d", v);
		OK(l);
		T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
		snprintf(want, sizeof want, "\"squelch\":%d", v);
		T_CHECK_MSG(strstr(reply, want), "%s", reply);
		snprintf(want, sizeof want, "0,434.9250,434.9250,0012,%d,0012", v);
		T_CHECK_MSG(!strcmp(group(), want), "%s, not %s", group(), want);
		T_EQ(r->squelch, v);
		T_EQ(radio_mgr_state(R.mgr, 0)->channel.squelch, v);
		T_EQ(r->freq_rx_hz, 434925000); T_EQ(r->freq_tx_hz, 434925000); T_EQ(r->bandwidth, 0);
		T_EQ(r->ctcss_tx, 12); T_EQ(r->ctcss_rx, 12);
		OK("get");
		snprintf(want, sizeof want, "\"squelch\":%d", v);
		T_CHECK_MSG(strstr(reply, want), "get: %s", reply);
	}
	T_EQ(M.sets, sets + 8);                 /* 3 to 1, then each to the next */
	T_CHECK(only_group());
	T_EQ(writes(), w);                      /* nothing of the codec */
	T_EQ(M.keyed_sets, 0);
	T_EQ(out.keyings, 0);
	T_CHECK(t_log_count("squelch=8 (the squelch level)") >= 1);
	down();
}

static void refused(void)
{
	const radio_config_t *r = &R.cfg.radios[0];
	card(WM, 3);
	up(CODEC_WM8960, true);
	module_set_group(&M, "0,434.9250,434.9250,0012,3,0012");
	module_heard(&M, reply, sizeof reply);
	T_CASE("what is not a squelch level is not passed on");
	int sets = M.sets;
	static const char *const BAD[] = { "squelch 9", "squelch -1", "squelch 1.5", "squelch 08", "squelch", "squelch ", "squelch x",
	                                   "squelch  5", "squelch 5 ", "SQUELCH 5", "squelch 5 5", "squelch +5", "squelch 0x5", "squelch5" };
	for (int k = 0; k < (int)(sizeof BAD / sizeof BAD[0]); k++) NO(BAD[k], "Bad request");
	T_EQ(M.sets, sets); T_EQ(r->squelch, 3);
	T_CHECK(!strcmp(group(), "0,434.9250,434.9250,0012,3,0012"));

	T_CASE("a module that refuses: it has the level it had, and so has the configuration");
	M.refuse = 2;
	NO("squelch 6", "it is on the channel it was on");
	T_CHECK_MSG(!strcmp(group(), "0,434.9250,434.9250,0012,3,0012"), "%s", group());
	T_EQ(r->squelch, 3); T_EQ(radio_mgr_state(R.mgr, 0)->channel.squelch, 3);
	OK("get"); T_CHECK(strstr(reply, "\"squelch\":3"));
	T_CASE("a module that says yes and does not");
	M.lie = 1;
	NO("squelch 6", "it is on the channel it was on");
	T_EQ(r->squelch, 3);
	T_CHECK_MSG(!strcmp(group(), "0,434.9250,434.9250,0012,3,0012"), "%s", group());
	T_CASE("a module without read-back: taken, and said so");
	M.deaf = 1;
	OK("squelch 6"); T_CHECK_MSG(strstr(reply, "\"read_back\":false") && strstr(reply, "\"squelch\":6"), "%s", reply);
	T_EQ(r->squelch, 6);
	M.deaf = 0;
	T_CASE("a module that is gone: nothing is transmitted until it has a channel that is known again; the squelch gives it one");
	M.refuse = 99; M.deaf = 1;
	NO("squelch 2", "restart");
	T_EQ(r->squelch, 6);
	M.refuse = 0; M.deaf = 0;
	OK("squelch 2"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_EQ(r->squelch, 2);
	T_CHECK_MSG(!strcmp(group(), "0,434.9250,434.9250,0012,2,0012"), "%s", group());
	OK("get"); T_CHECK(strstr(reply, "\"quiet\":true"));
	T_CHECK(only_group());

	T_CASE("while the hotspot transmits: not now, and the module is not told anything");
	sets = M.sets;
	uint8_t frame[8] = { 0 };
	for (int k = 0; k < 20 && !out.keyed; k++) { engine_on_net_audio(R.eng, frame, 3, 0); turn(NULL); }
	T_CHECK(out.keyed);
	NO("squelch 7", "transmitting");
	T_EQ(M.sets, sets); T_EQ(r->squelch, 2);
	for (int k = 0; k < 400 && out.keyed; k++) turn(NULL);
	T_CHECK(!out.keyed);
	T_EQ(M.keyed_sets, 0);

	T_CASE("while somebody is received, with noise: at once, and the over ends there for the links");
	int16_t hiss[PERIOD];
	rig_squelch(&R, true);
	for (int k = 0; k < 10; k++) { memset(hiss, 0, sizeof hiss); sig_fm_noise(hiss, PERIOD, -12); turn(hiss); }
	OK("squelch 7"); T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_EQ(r->squelch, 7);
	T_CHECK(t_log_count("the Radio page takes the receiver") >= 1);
	for (int k = 0; k < 10; k++) { memset(hiss, 0, sizeof hiss); sig_fm_noise(hiss, PERIOD, -12); turn(hiss); }
	rig_squelch(&R, false);
	for (int k = 0; k < 100; k++) turn(NULL);
	T_CASE("one at a time");
	M.slow_ms = 300;
	int fd = client("squelch 4\n");
	turn(NULL); turn(NULL);
	NO("squelch 5", "another channel");
	NO("channel 433000000 433000000 0 9", "another channel");
	T_CHECK_MSG(strstr(hear(fd, 3000), "\"changed\":true"), "%s", reply);
	M.slow_ms = 0;
	T_EQ(r->squelch, 4);
	T_CASE("a channel afterwards keeps the level");
	OK("channel 433450000 433450000 0 12");
	T_CHECK_MSG(!strcmp(group(), "0,433.4500,433.4500,0012,4,0012"), "%s", group());
	T_EQ(r->squelch, 4);
	T_CHECK(only_group());
	T_EQ(M.keyed_sets, 0);
	down();
}

int main(void)
{
	defaults();
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	levels(CODEC_WM8960, WM, 3);
	levels(CODEC_TI3204, TI, 6);
	refused();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("squelch");
}
