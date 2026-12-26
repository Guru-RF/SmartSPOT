/* standin.c — a hotspot program without a radio that runs in real time, for trying the
 * dashboard's Radio tab through the real setup pages: the receive/transmit path, the
 * levels, the radio's socket and the control port are the real ones, the sound card,
 * the module, the PTT line and the links are rig.c's.
 *
 *   standin SOCKET PORT wm|ti on|off      on: the owner allows the output test
 *
 * stdin:  carrier 0|1 · level <dBFS> (a 1 kHz tone on the receiver) · talk <dB> (somebody speaks instead, through
 *         the input gain as it is set; speech/ is looked for in T_SPEECH) · jam 0|1 (the codec takes no input gain) · say · quit
 *         tone <Hz> <dBFS> (another tone on the receiver) · send <Hz> <dBFS> <ms> (the hotspot transmits this one, as
 *         it does an announcement) · rssi <0..255> (what the module says of the signal; -1: none) · stall 0|1 (the
 *         sound card stands still) · told (one line: where the links were told to go since it was last asked, and what
 *         was said on the air) · digit <c> (the DTMF decoder heard that digit) · bm <tg> <id> <call> <name> (a new
 *         stream on BrandMeister, as main.c tells the engine of one; "-" for no callsign or name) · bmplay <ms> (its
 *         audio, a tone, for so long) · ta <id> <alias> (what that talker says it is, a DMR Talker Alias; one line:
 *         "ta 1" taken, "ta 0" not)
 * stdout: "keyed 1", "keyed 0 <ms>" as it happens; to "say" one line of what is set.
 * T_CONF  a configuration file: what the S-meter is read for comes from there, as it does when the hotspot program
 *         starts. With T_ALL everything else in it as well: the channel and its band, the links with their names and
 *         lists (every one that is on), the slots, the time in focus. T_LOGIN a word: the login of the control port is
 *         "owner" with that word. T_WEB the directory of the dashboard's files: the control port gives them out too.
 * T_FIRMWARE  what the module answers to AT+VERSION. T_MADE_FOR U or V: it takes channels of that band only.
 * T_BOARD uhf or vhf: what the board says with its straps (with T_ALL).
 * It ends with its stdin. Nothing is played, keyed or sent anywhere. */
#include "rig.h"
#include "control.h"
#include "levels.h"
#include "opus_codec.h"
#include "radioctl.h"
#include "sa818.h"
#include "t.h"

#include <math.h>
#include <poll.h>
#include <time.h>
#include <unistd.h>

static rig_t    R;
static module_t M;
static rig_ctl_t WM[] = {
	{ .name = "Capture Volume", .max = 63, .v = { 12, 12 }, .count = 2 },
	{ .name = "Headphone Playback Volume", .max = 127, .v = { 97, 97 }, .count = 2 },
	{ .name = "ALC Function", .max = 3, .count = 1 },
};
static rig_ctl_t TI[] = {
	{ .name = "PGA Level Volume", .max = 95, .v = { 33, 33 }, .count = 2 },
	{ .name = "PCM Playback Volume", .max = 175, .v = { 104, 104 }, .count = 2, .db_min = -6350, .db_step = 50 },     /* tlv320aic32x4.c: tlv_pcm */
	{ .name = "LO Driver Gain Volume", .max = 35, .v = { 6, 6 }, .count = 2, .db_min = -600, .db_step = 100 },       /* ... tlv_driver_gain */
	{ .name = "ADC Level Volume", .max = 64, .v = { 24, 24 }, .count = 2 },
	{ .name = "AGC Left Switch", .max = 1, .count = 1 },
	{ .name = "AGC Right Switch", .max = 1, .count = 1 },
};

static control_t *hears;
static void to_control(const uint8_t *opus, int len) { control_on_radio_rx(hears, opus, len); }
static bool operator_keyed(void) { return control_remote_keyed(hears); }

/* The links of the configuration, as main.c makes them, and the slots they are on. */
static void links_of(const config_t *c)
{
	static engine_link_t L[ENGINE_MAX_LINKS];
	static char name[ENGINE_MAX_LINKS][16];
	int n = 0;
	for (int i = 0; i < CFG_MAX_REFLECTORS && n < ENGINE_MAX_LINKS; i++) {
		const reflector_config_t *r = config_reflector(&R.cfg, i);
		if (r && (r->domain[0] || r->host[0]))
			L[n++] = (engine_link_t){ .type = SLOT_SVXLINK, .index = i, .refl = (reflector_t *)&rig_who[i], .default_tg = r->default_tg,
						  .name = r->domain[0] ? r->domain : r->host, .label = r->name };
	}
	if (c->brandmeister.enabled && n < ENGINE_MAX_LINKS)
		L[n++] = (engine_link_t){ .type = SLOT_BRANDMEISTER, .bm = (brandmeister_t *)rig_who, .default_tg = c->brandmeister.default_tg, .name = "brandmeister" };
	if (c->allstar.enabled && n < ENGINE_MAX_LINKS)
		L[n++] = (engine_link_t){ .type = SLOT_ALLSTAR, .allstar = (allstar_t *)rig_who, .default_tg = c->allstar.default_node, .name = "allstar" };
	for (int i = 0; i < CFG_MAX_DSTAR && n < ENGINE_MAX_LINKS; i++) {
		const dstar_config_t *d = config_dstar(&R.cfg, i);
		if (!d || !d->enabled) continue;
		snprintf(name[n], sizeof name[n], i ? "dstar%d" : "dstar", i + 1);
		L[n] = (engine_link_t){ .type = SLOT_DSTAR, .index = i, .dstar = (dstar_t *)&rig_who[i], .default_tg = d->default_tg, .name = name[n], .label = d->reflector };
		n++;
	}
	if (c->echolink.enabled && n < ENGINE_MAX_LINKS)
		L[n++] = (engine_link_t){ .type = SLOT_ECHOLINK, .echolink = (echolink_t *)rig_who, .default_tg = c->echolink.default_node, .name = "echolink" };
	for (int i = 0; i < CFG_MAX_YSF && n < ENGINE_MAX_LINKS; i++) {
		const ysf_config_t *y = config_ysf(&R.cfg, i);
		if (!y || !y->enabled) continue;
		snprintf(name[n], sizeof name[n], i ? "fusion%d" : "fusion", i + 1);
		L[n] = (engine_link_t){ .type = SLOT_FUSION, .index = i, .ysf = (ysf_t *)&rig_who[i], .default_tg = y->default_tg, .name = name[n], .label = y->name };
		n++;
	}
	rig_links = L;
	rig_n_links = n;
}
static void slots_of(const config_t *c)
{
	int on[10];
	for (int d = 0; d < 10; d++) {
		const slot_def_t *s = &c->slots[d];
		int nth = s->type == SLOT_SVXLINK ? s->refl_index : s->type == SLOT_DSTAR ? s->dstar_index : s->type == SLOT_FUSION ? s->ysf_index : 0;
		on[d] = -1;
		for (int i = 0; i < rig_n_links && s->type != SLOT_EMPTY; i++)
			if (rig_links[i].type == s->type && rig_links[i].index == nth) on[d] = i;
	}
	engine_set_slots(R.eng, rig_links, on);
}

int main(int argc, char **argv)
{
	if (argc != 5 || (strcmp(argv[4], "on") && strcmp(argv[4], "off") && strcmp(argv[4], "default"))) {
		fprintf(stderr, "standin SOCKET PORT wm|ti on|off|default\n");   /* [audio] output_test written on or off, or left out */
		return 2;
	}
	bool ti = !strcmp(argv[3], "ti"), was = false;
	int16_t pcm[PERIOD];
	double db = -200, hz = 1000, turned = 0;
	bool stall = false;
	int16_t *talk = NULL;
	int n_talk = 0, at = 0, bm = -1, bm_left = 0;
	uint8_t pkt[400];
	int pkt_len = 0;
	char line[200];
	size_t have = 0;

	setvbuf(stdout, NULL, _IOLBF, 0);
	rig_ctls = ti ? TI : WM;
	rig_n_ctls = ti ? 6 : 3;
	static config_t kept;
	const char *all = getenv("T_ALL");
	char group[64] = "0,434.9250,434.9250,0008,1,0000";
	if (getenv("T_CONF")) {
		config_defaults(&kept);
		if (config_load(&kept, getenv("T_CONF")) != 0) { t_log_dump(); return 2; }
		radio_config_t *r = &kept.radios[0];
		if (all && getenv("T_BOARD")) r->board_band = !strcmp(getenv("T_BOARD"), "vhf") ? BAND_VHF : BAND_UHF;
		if (all) config_seed_channel(r);
		if (all) snprintf(group, sizeof group, "%d,%.4f,%.4f,%04d,%d,%04d", r->bandwidth, r->freq_tx_hz / 1e6, r->freq_rx_hz / 1e6, r->ctcss_tx, r->squelch, r->ctcss_rx);
	}
	if (module_start(&M, group) != 0) { perror("module"); return 2; }
	if (getenv("T_FIRMWARE")) module_set_firmware(&M, getenv("T_FIRMWARE"));
	if (getenv("T_MADE_FOR")) M.only = getenv("T_MADE_FOR")[0];
	sa818_t *dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	serial_worker_t *sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);

	rig_defaults(&R.cfg);
	R.cfg.radios[0].ctcss_tx = 8;
#ifdef CFG_CTCSS_TONES
	R.cfg.ctcss.software = false;           /* what is played into it here has no tone in it */
#endif
	if (getenv("T_CONF") && all) {
		R.cfg = kept;
		R.cfg.audio.announce_mode = ANNOUNCE_VOICE;
		R.cfg.audio.tx_filter_chain = false;
		links_of(&R.cfg);
	}
	R.gate = true;
	R.cfg.audio.output_test = strcmp(argv[4], "off") != 0;
	R.cfg.audio.output_test_set = strcmp(argv[4], "default") != 0;
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%s", argv[2]);
	if (getenv("T_CONF")) {
		R.cfg.radios[0].smeter_notenna2 = kept.radios[0].smeter_notenna2;
		R.cfg.radios[0].smeter_rssi_lo = kept.radios[0].smeter_rssi_lo;
		R.cfg.radios[0].smeter_rssi_hi = kept.radios[0].smeter_rssi_hi;
	}
	if (getenv("T_LOGIN")) {
		snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
		snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "%.60s", getenv("T_LOGIN"));
	}
	if (getenv("T_WEB")) snprintf(R.cfg.control.web_root, sizeof R.cfg.control.web_root, "%s", getenv("T_WEB"));
	rig_start(&R, sw, dev);
	if (rig_links) slots_of(&R.cfg);
	for (int i = 0; i < rig_n_links; i++) if (rig_links[i].type == SLOT_BRANDMEISTER) bm = i;
	{
		int16_t tone[PERIOD] = { 0 };
		sig_tone(tone, PERIOD, 500, -20);
		opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
		if (enc) { pkt_len = opus_chan_encode(enc, tone, PERIOD, pkt, sizeof pkt); opus_chan_free(enc); }
	}
	levels_start("hw:0", ti ? CODEC_TI3204 : CODEC_WM8960, &R.cfg);         /* as main.c does */
	radioctl_t *rc = radioctl_new(argv[1], &R.cfg, R.mgr, R.eng, "hw:0", ti ? CODEC_TI3204 : CODEC_WM8960);
	control_t *c = control_new(&R.cfg, R.eng, R.audio);
	if (!rc || !c) { t_log_dump(); return 2; }
	radioctl_set_control(rc, c);
	control_set_radio(c, R.mgr);            /* somebody can talk from there in place of the radio, and hears it */
	hears = c;
	rig_on_rx = to_control;
	rig_remote = operator_keyed;
	printf("ready\n");
	struct timespec next;
	clock_gettime(CLOCK_MONOTONIC, &next);

	for (unsigned long turn = 0;; turn++) {
		struct pollfd f[1 + RADIOCTL_MAX_FDS + 1 + CONTROL_MAX_CLIENTS];
		int fds[CONTROL_MAX_CLIENTS], n = 0;
		bool want[CONTROL_MAX_CLIENTS];
		f[n++] = (struct pollfd){ .fd = 0, .events = POLLIN };
		int nr = radioctl_fds(rc, f + n);
		n += nr;
		f[n++] = (struct pollfd){ .fd = control_listen_fd(c), .events = POLLIN };
		int nc = control_client_fds(c, fds, want);
		for (int i = 0; i < nc; i++) f[n++] = (struct pollfd){ .fd = fds[i], .events = (short)(POLLIN | (want[i] ? POLLOUT : 0)) };
		if (poll(f, (nfds_t)n, 0) > 0) {
			if (f[0].revents) {
				ssize_t k = read(0, line + have, sizeof line - 1 - have);
				if (k <= 0) break;
				have += (size_t)k;
				line[have] = '\0';
				for (char *e; (e = strchr(line, '\n')); memmove(line, e + 1, strlen(e + 1) + 1)) {
					*e = '\0';
					double to_hz, to_db;
					int ms;
					if (!strncmp(line, "carrier ", 8)) { rig_squelch(&R, line[8] == '1'); if (line[8] != '1') control_push_rssi(c, 0, -1, false); }
					else if (!strncmp(line, "level ", 6)) { db = atof(line + 6); hz = 1000; n_talk = 0; }
					else if (sscanf(line, "tone %lf %lf", &hz, &db) == 2) n_talk = 0;
					else if (sscanf(line, "send %lf %lf %d", &to_hz, &to_db, &ms) == 3) {
						int len = ms * (RATE / 1000);
						int16_t *clip = calloc((size_t)len, sizeof *clip);     /* the engine frees it */
						if (clip) {
							sig_tone(clip, len, to_hz, to_db);
							for (int i = 0; i < RATE / 100 && i < len / 2; i++) {         /* no click at its ends */
								clip[i] = (int16_t)(clip[i] * i / (RATE / 100));
								clip[len - 1 - i] = (int16_t)(clip[len - 1 - i] * i / (RATE / 100));
							}
							engine_on_announce_clip(R.eng, clip, len, 0);
						}
					}
					else if (!strncmp(line, "rssi ", 5)) control_push_rssi(c, 0, atoi(line + 5), atoi(line + 5) >= 0);
					else if (!strncmp(line, "stall ", 6)) stall = line[6] == '1';
					else if (!strncmp(line, "talk ", 5)) { db = atof(line + 5); free(talk); n_talk = sig_wav("cmu_us_clb_arctic_a0003.wav", &talk); }
					else if (!strncmp(line, "jam ", 4)) rig_ctls[0].stuck = line[4] == '1';
					else if (!strcmp(line, "told")) { printf("told %s said %s\n", out.told, out.said); out.told[0] = out.said[0] = '\0'; }
					else if (!strcmp(line, "quit")) goto done;
					else if (!strncmp(line, "digit ", 6) && line[6]) engine_on_digit(R.eng, line[6]);
					else if (!strncmp(line, "bm ", 3) && bm >= 0) {
						unsigned tg, id;
						char call[32], name[32];
						if (sscanf(line + 3, "%u %u %31s %31s", &tg, &id, call, name) == 4) {
							engine_set_link_call(R.eng, bm, strcmp(call, "-") ? call : "");
							engine_set_link_name(R.eng, bm, strcmp(name, "-") ? name : "");
							engine_set_link_dmr(R.eng, bm, id);
							engine_on_net_stream(R.eng, bm);
							engine_on_net_talker(R.eng, bm, tg);
						}
					}
					else if (!strncmp(line, "bmplay ", 7)) bm_left = atoi(line + 7);
					else if (!strncmp(line, "ta ", 3) && bm >= 0) {
						char *alias = NULL;
						unsigned long id = strtoul(line + 3, &alias, 10);
						if (alias && *alias == ' ') alias++;
						printf("ta %d\n", alias ? engine_set_link_alias(R.eng, bm, (uint32_t)id, alias) : 0);
					}
					else if (!strcmp(line, "say")) {
						char g[64];
						module_group(&M, g, sizeof g);
						printf("is %s sets=%d in=%ld out=%ld keyings=%d sent=%d\n", g, M.sets, rig_ctls[0].v[0], rig_ctls[ti ? 2 : 1].v[0], out.keyings, out.sent);
					}
				}
				have = strlen(line);
			}
			for (int i = 1; i <= nr; i++) if (f[i].revents) radioctl_on_ready(rc, f[i].fd);
			if (f[1 + nr].revents) control_on_accept(c);
			for (int i = 2 + nr; i < n; i++) {
				if (f[i].revents & (POLLIN | POLLHUP | POLLERR)) control_on_client_readable(c, f[i].fd);
				if (f[i].revents & POLLOUT) control_on_client_writable(c, f[i].fd);
			}
		}
		sw_result_t res;
		while (serial_worker_get_result(sw, &res) == 0) {
			radio_on_serial_result(R.mgr, &res);
			radioctl_on_serial_result(rc, &res);
		}
		radioctl_tick(rc, rig_now);
		control_tick(c, rig_now);
		double a = pow(10, db / 20) * 32768;
		for (int i = 0; i < PERIOD; i++, turned = fmod(turned + hz / RATE, 1)) pcm[i] = (int16_t)lrint(fmax(-32768, fmin(32767, a * sin(2 * M_PI * turned))));
		for (int i = 0; i < PERIOD && n_talk; i++) pcm[i] = talk[at++ % n_talk];
		if (n_talk) sig_gain(pcm, PERIOD, db + (ti ? 0.5 * (double)(TI[0].v[0] - 33) : 0.75 * (double)(WM[0].v[0] - 12)));
		if (bm_left > 0 && bm >= 0 && pkt_len > 0) { engine_on_net_audio(R.eng, pkt, pkt_len, bm); bm_left -= 20; }
		if (stall) rig_now += 20; else rig_period(&R, pcm);
		if (out.keyed != was) {
			was = out.keyed;
			if (was) printf("keyed 1\n"); else printf("keyed 0 %d\n", out.keyed_ms);
		}
		if (!out.keyed) out.keyed_ms = 0;
		if (out.n_net > RATE) out.n_net = 0;
		if ((next.tv_nsec += 20000000) >= 1000000000) { next.tv_sec++; next.tv_nsec -= 1000000000; }
		clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
	}
done:
	free(talk);
	control_free(c);
	radioctl_free(rc);
	rig_stop(&R);
	if (out.keyed) printf("STILL KEYED\n");
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return 0;
}
