/* test_together.c — what was made in one place and what was put right in another, at the same time and with one clock: a button
 * of the dashboard, the delay before monitoring goes on, the monitor list and the mute of #1# on one side; on the other who is
 * heard, to whom the answer goes, the voice gate, the one level and the meters. Three links of which two are reflectors, all
 * with a talkgroup 8; the configuration is that of a unit set up with an older template, and nobody saved a delay.
 * Real config.c, control.c, engine.c and audio.c on rig.c; nothing is sent or keyed anywhere. */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "opus_codec.h"
#include "reflector.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <math.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define PORT 18949
#define SEC  RATE

static rig_t      R;
static control_t *ctl;
static int        fd = -1;
static uint8_t    pkt[400];
static int        pkt_len;
static int16_t   *voice;
static int        n_voice;

enum { BE, UK, BM, N };                 /* slots 1 to 3 */
static engine_link_t L[N];

/* The lines that count here, as older templates wrote them: the 30 below was never read by anything. */
#define OLDER "[brandmeister]\nlinger_sec   = 30\n[dtmf]\nenabled = true\ncommand_guard_ms = 500\ncode.0 = manual_id\ncode.1 = tune_input\n" \
              "code.2 = parrot\ncode.3 = announce_version\ncode.4 = speak_ip\ncode.5 = lock_hard\ncode.6 = mute\ncode.00 = announce_monitor_list\n"

/* ---- who looks: everything the control port says, line by line ---- */
typedef struct { uint64_t at; char s[500]; } word_t;
static word_t word[20000];
static int    n_word, n_meter;
static char   snap[60000];
static uint64_t meter_at;
static int    meter_gap = 1 << 30;      /* the shortest time between two of the meter's */

static void hear(void)
{
	static char raw[200000];
	static size_t n;
	ssize_t g;
	while ((g = read(fd, raw + n, sizeof raw - 1 - n)) > 0) {
		n += (size_t)g;
		raw[n] = '\0';
		char *from = raw, *end;
		while ((end = strchr(from, '\n'))) {
			*end = '\0';
			if (strstr(from, "\"type\":\"state\"")) snprintf(snap, sizeof snap, "%.50000s", from);
			else if (strstr(from, "\"type\":\"meter\"")) {
				if (n_meter++ && (int)(rig_now - meter_at) < meter_gap) meter_gap = (int)(rig_now - meter_at);
				meter_at = rig_now;
			} else if (n_word < (int)(sizeof word / sizeof word[0])) {
				word[n_word].at = rig_now;
				snprintf(word[n_word++].s, sizeof word[0].s, "%.490s", from);
			}
			from = end + 1;
		}
		n -= (size_t)(from - raw);
		memmove(raw, from, n + 1);
	}
}
static void tell(const char *line) { if (write(fd, line, strlen(line)) != (ssize_t)strlen(line)) { T_CHECK(false); } }
static void step(const int16_t *pcm)     /* one turn of main.c's loop, 20 ms */
{
	static int t;
	int fds[CONTROL_MAX_CLIENTS];
	bool want[CONTROL_MAX_CLIENTS];
	if (t++ % 100 == 0) tell("{\"cmd\":\"meter\",\"t\":1}\n");     /* a page that shows the meters */
	rig_period(&R, pcm);
	control_tick(ctl, rig_now);
	control_on_accept(ctl);
	int k = control_client_fds(ctl, fds, want);
	for (int j = 0; j < k; j++) {
		control_on_client_readable(ctl, fds[j]);
		if (want[j]) control_on_client_writable(ctl, fds[j]);
	}
	hear();
}
static void idle(int ms) { for (int t = 0; t < ms; t += 20) step(NULL); }
static void fresh(void) { n_word = 0; rig_clear(); }

static void up(void)
{
	static int units;
	char dir[200];
	rig_audio_conf = OLDER;
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.gate = R.norm = true;
	config_t *c = &R.cfg;
	c->control.enabled = true;
	snprintf(c->control.bind, sizeof c->control.bind, "127.0.0.1:%d", PORT);
	snprintf(dir, sizeof dir, "%.150s/together%d.%d", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".", (int)getpid(), units++);
	if (mkdir(dir, 0700) != 0) { perror(dir); exit(2); }
	snprintf(c->reflector[0].state_dir, sizeof c->reflector[0].state_dir, "%s/pki", dir);
	snprintf(c->reflector[0].host, sizeof c->reflector[0].host, "be.example");
	snprintf(c->reflector[0].monitor_tgs, sizeof c->reflector[0].monitor_tgs, "9990, 8");
	snprintf(c->reflector[1].host, sizeof c->reflector[1].host, "uk.example");
	snprintf(c->reflector[1].monitor_tgs, sizeof c->reflector[1].monitor_tgs, "235, 8");
	snprintf(c->brandmeister.monitor_tgs, sizeof c->brandmeister.monitor_tgs, "206, 8");
	snprintf(c->brandmeister.master_host, sizeof c->brandmeister.master_host, "master.example");
	L[BE] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = (reflector_t *)&rig_who[1], .default_tg = 9990, .name = "be.example", .label = "Belgium" };
	L[UK] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = (reflector_t *)&rig_who[2], .default_tg = 235, .name = "uk.example", .label = "UK", .index = 1 };
	L[BM] = (engine_link_t){ .type = SLOT_BRANDMEISTER, .bm = (brandmeister_t *)&rig_who[3], .default_tg = 206, .name = "brandmeister", .label = "" };
	rig_links = L;
	rig_n_links = N;
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	idle(1000);
	fresh();
}
static void down(void)
{
	close(fd);
	control_free(ctl);
	rig_stop(&R);
	rig_links = NULL;
}

static bool has(const char *s, const char *what) { return strstr(s, what) != NULL; }
/* the n-th line with all of these in it (NULL: any); "" when there is none */
static const char *nth(int n, const char *a, const char *b, const char *c)
{
	for (int i = 0; i < n_word; i++)
		if ((!a || has(word[i].s, a)) && (!b || has(word[i].s, b)) && (!c || has(word[i].s, c)) && !n--) return word[i].s;
	return "";
}
static int count(const char *a, const char *b, const char *c) { int n = 0; while (nth(n, a, b, c)[0]) n++; return n; }
#define TALKER "\"type\":\"talker\""
#define OVER   "\"type\":\"over\""
#define SAYS   "\"active\":true"
#define AT(slot, net, tg) "\"slot\":" #slot ",\"network\":\"" net "\",\"target\":" #tg ","
#define TOLD(what) T_CHECK_MSG(!strcmp(out.told, what), "told \"%s\"", out.told)
#define SAID(what) T_CHECK_MSG(!strcmp(out.said, what), "said \"%s\"", out.said)
#define ON(link, tg) T_CHECK_MSG(engine_cur_link(R.eng) == (link) && engine_cur_tg(R.eng) == (tg), "on link %d, talkgroup %u", \
	engine_cur_link(R.eng), engine_cur_tg(R.eng))

/* ---- the networks ---- */
static void svx_word(int link, bool start, uint32_t tg, const char *call)
{
	reflector_event_t ev = { .type = start ? RE_TALKER_START : RE_TALKER_STOP, .tg = tg };
	snprintf(ev.callsign, sizeof ev.callsign, "%s", call);
	engine_on_reflector_event(R.eng, &ev, link);
}
/* An over on a reflector: its audio is here when the link has that TG selected, word of it `late` ms after that (below 0: before). */
static void svx_over(int link, uint32_t tg, const char *call, int ms, int late)
{
	if (late < 0) svx_word(link, true, tg, call);
	for (int t = 0; t < ms; t += 20) {
		if (late >= 0 && t >= late && t - 20 < late) svx_word(link, true, tg, call);
		if (reflector_selected_tg(L[link].refl) == tg) engine_on_net_audio(R.eng, pkt, pkt_len, link);
		step(NULL);
	}
	svx_word(link, false, tg, call);
	step(NULL);
}
static void bm_over(uint32_t tg, const char *call, int ms)
{
	engine_set_link_call(R.eng, BM, call);
	engine_set_link_name(R.eng, BM, "");
	engine_on_net_talker(R.eng, BM, tg);
	for (int t = 0; t < ms; t += 20) { engine_on_net_audio(R.eng, pkt, pkt_len, BM); step(NULL); }
}

/* ---- the operator ---- */
/* An over: `pause` ms of carrier, then a voice, then `tail` ms of carrier. */
static void talk(int pause, int tail)
{
	rig_squelch(&R, true);
	idle(pause);
	for (int i = 0; i + PERIOD <= n_voice; i += PERIOD) step(voice + i);
	idle(tail);
	rig_squelch(&R, false);
	step(NULL);
}
static void keys(const char *digits)     /* an over with these tones and nothing else */
{
	static int16_t buf[SEC * 4];
	memset(buf, 0, sizeof buf);
	int at = SEC / 10;
	for (; *digits; digits++) { sig_dtmf(buf + at, SEC / 10, *digits, -12); at += SEC / 6; }
	at += SEC / 2;
	sig_noise(buf, at, -60);
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= at; i += PERIOD) step(buf + i);
	rig_squelch(&R, false);
	idle(1000);
}
/* A button of the dashboard, with what it was saved for. */
static const char *press(int slot, unsigned tg, const char *link, const char *dest)
{
	char s[400];
	int n = n_word;
	snprintf(s, sizeof s, "{\"id\":\"b\",\"cmd\":\"select\",\"slot\":%d,\"target\":%u,\"link\":\"%s\",\"dest\":\"%s\"}\n", slot, tg, link, dest);
	tell(s);
	step(NULL); step(NULL);
	for (; n < n_word; n++) if (has(word[n].s, "\"id\":\"b\"")) return word[n].s;
	return "no answer";
}
static const char *dest_of(int link)
{
	static char t[32];
	const char *d = "";
	T_CHECK(engine_link_id(R.eng, link, t, sizeof t, &d));
	return d;
}

/* ---- an evening ---- */
static void an_evening(int late)
{
	char what[120];
	snprintf(what, sizeof what, "a button, a long answer, and then somebody on another network (word of it %d ms after the audio)", late);
	T_CASE(what);
	up();
	T_EQ(R.cfg.node.linger_sec, 10);
	uint64_t t0 = rig_now;
	T_CHECK_MSG(has(press(3, 8, "brandmeister", dest_of(BM)), "\"ok\":true"), "%s", press(3, 8, "brandmeister", dest_of(BM)));
	ON(BM, 8);
	TOLD("brandmeister 8 @4|");
	SAID("BM TG 8|");
	idle(3000);
	fresh();
	svx_over(UK, 8, "N0UK8", 1000, late);               /* the same number elsewhere, and somebody at home: they wait */
	svx_over(BE, 9990, "N0HOM", 1000, late);
	T_EQ(count(TALKER, NULL, NULL), 0);
	T_CHECK(!out.told[0] && !out.keyings);
	ON(BM, 8);

	T_CASE("... the carrier is there before the delay is over, and nothing goes back under it, also not while nobody speaks yet");
	while (rig_now < t0 + 9800) step(NULL);
	fresh();
	uint64_t open = rig_now;
	talk(3000, 400);
	uint64_t shut = rig_now;
	T_CHECK_MSG(shut > t0 + 12000, "only %d ms", (int)(shut - open));
	ON(BM, 8);
	T_EQ(count("\"type\":\"revert\"", NULL, NULL), 0);
	T_CHECK_MSG(out.sent > n_voice / PERIOD * 3 / 4 && out.links == 1 << 1, "%d frames, to the links %d", out.sent, out.links);
	T_CHECK_MSG(out.n_net > 0 && fabs(sig_rms_db(out.net, out.n_net) + 20) < 4, "at %.1f dBFS", sig_rms_db(out.net, out.n_net));
	idle(1500);
	const char *o = nth(0, OVER, "\"dir\":\"out\"", NULL);
	T_CHECK_MSG(has(o, AT(3, "brandmeister", 8)), "over: %s", o);
	T_EQ(count(OVER, NULL, NULL), 1);

	T_CASE("... ten seconds after the last of it, monitoring goes on, at the home of that network");
	while (engine_follow_active(R.eng) && rig_now < shut + 20000) step(NULL);
	T_CHECK_MSG(rig_now >= shut + 9000 && rig_now <= shut + 10100, "%d ms after the carrier", (int)(rig_now - shut));
	ON(BM, 206);
	idle(200);
	T_CHECK_MSG(has(nth(0, "\"type\":\"revert\"", NULL, NULL), "\"slot\":3,\"network\":\"brandmeister\",\"target\":206}"), "%s", nth(0, "\"type\":\"revert\"", NULL, NULL));

	T_CASE("... who talks now is who is shown, heard and answered, not what was selected");
	idle(2000);
	fresh();
	int selects = rig_svx_selects;
	svx_over(BE, 9990, "N0HOM", 3000, late);
	idle(1000);
	ON(BE, 9990);
	T_EQ(count(TALKER, "\"network\":\"brandmeister\"", NULL), 0);
	T_CHECK_MSG(has(nth(0, TALKER, SAYS, "N0HOM"), AT(1, "svxlink", 9990)), "%s", nth(0, TALKER, SAYS, "N0HOM"));
	T_CHECK_MSG(has(nth(0, OVER, "\"dir\":\"in\"", NULL), AT(1, "svxlink", 9990)), "%s", nth(0, OVER, "\"dir\":\"in\"", NULL));
	T_CHECK_MSG(late < 0 || rig_svx_selects == selects, "selected %d times in the middle of it", rig_svx_selects - selects);
	T_CHECK_MSG(out.keyed_ms >= 2900, "%d ms of 3000 were sent out", out.keyed_ms);
	fresh();
	talk(0, 0);
	idle(1500);
	T_CHECK_MSG(out.sent > n_voice / PERIOD * 3 / 4 && out.links == 1 << 0, "%d frames, to the links %d", out.sent, out.links);
	T_CHECK_MSG(has(nth(0, OVER, "\"dir\":\"out\"", NULL), AT(1, "svxlink", 9990)), "%s", nth(0, OVER, "\"dir\":\"out\"", NULL));

	T_CASE("... the monitor list names every network, and neither selects, nor holds, nor asks anything");
	uint64_t held = rig_now;
	fresh();
	tell("{\"id\":\"m\",\"cmd\":\"feature\",\"action\":\"announce_monitor_list\"}\n");
	idle(200);
	SAID("MON SVX Belgium TG 9990 8 SVX UK TG 235 8 BM TG 206 8|");
	TOLD("");
	ON(BE, 9990);
	T_EQ(out.sent, 0);
	while (engine_follow_active(R.eng) && rig_now < held + 20000) step(NULL);
	T_CHECK_MSG(rig_now < held + 10000, "held %d ms more", (int)(rig_now - held));

	T_CASE("... #1# mutes who was followed, on that network alone");
	idle(1000);
	bm_over(8, "N0BM8", 2000);
	idle(1000);
	ON(BM, 8);
	fresh();
	keys("#1#");
	T_CHECK_MSG(!strcmp(out.digits, "#1#"), "decoded \"%s\"", out.digits);
	SAID("MUTE 8|");
	T_CHECK_MSG(out.sent == 0 && !out.told[0], "%d frames of it went out, told \"%s\"", out.sent, out.told);
	T_CHECK_MSG(count("\"type\":\"lock\"", "\"kind\":\"mute\",\"on\":true,\"slot\":3,\"target\":8", NULL) == 1, "%s", nth(0, "\"type\":\"lock\"", NULL, NULL));
	ON(BM, 8);
	idle(11000);
	ON(BM, 206);
	fresh();
	bm_over(8, "N0BM8", 2000);
	idle(1000);
	ON(BM, 206);
	T_EQ(out.keyings, 0);
	T_EQ(count(TALKER, NULL, NULL), 0);
	svx_over(UK, 8, "N0UK8", 2000, -20);
	idle(1000);
	ON(UK, 8);
	T_CHECK_MSG(has(nth(0, TALKER, SAYS, NULL), AT(2, "svxlink", 8)) && has(nth(0, TALKER, SAYS, NULL), "N0UK8"), "%s", nth(0, TALKER, SAYS, NULL));
	T_CHECK_MSG(out.keyings == 1 && out.keyed_ms > 1600, "keyed %d times, %d ms", out.keyings, out.keyed_ms);

	T_CASE("... and #6# nothing at all");
	fresh();
	keys("#6#");
	SAID("invalid command|");
	TOLD("");
	ON(UK, 8);
	T_EQ(out.sent, 0);
	T_EQ(count("\"type\":\"lock\"", NULL, NULL) + count("\"type\":\"select\"", NULL, NULL), 0);

	T_CASE("... a button for a link that is another one now does nothing, whoever is heard");
	engine_on_net_talker(R.eng, UK, 8);
	for (int t = 0; t < 1000; t += 20) { engine_on_net_audio(R.eng, pkt, pkt_len, UK); step(NULL); }
	fresh();
	T_CHECK_MSG(has(press(1, 8, "svxlink", "another.example"), "\"ok\":false"), "%s", press(1, 8, "svxlink", "another.example"));
	T_CHECK_MSG(has(press(1, 8, "svxlink2", dest_of(UK)), "\"ok\":false"), "%s", press(1, 8, "svxlink2", dest_of(UK)));
	ON(UK, 8);
	TOLD("");
	T_CHECK(!out.said[0] && engine_state(R.eng) == ENG_TX && engine_rx_link(R.eng) == UK);

	T_CASE("... the snapshot has the one side's and the other's");
	snap[0] = '\0';
	engine_on_net_audio(R.eng, pkt, pkt_len, UK);
	control_push_state(ctl);
	idle(60);
	T_CHECK_MSG(has(snap, "\"talker\":{\"active\":true,\"slot\":2,\"network\":\"svxlink\",\"target\":8,"), "%s", snap);
	T_CHECK_MSG(has(snap, "\"rssi\":-1") && has(snap, "\"muted\":[{\"slot\":3,\"target\":8}]"), "%s", snap);
	T_CHECK_MSG(has(snap, "\"link\":\"svxlink2\",\"dest\":\"") && has(snap, "\"link\":\"brandmeister\",\"dest\":\""), "%s", snap);
	T_CHECK_MSG(has(snap, "{\"code\":\"1\",\"action\":\"mute\"}") && !has(snap, "\"code\":\"6\""), "%s", snap);
	T_CHECK_MSG(meter_gap >= 40, "%d ms between two of the meter", meter_gap);
	int seen = n_meter;
	idle(3000);
	T_CHECK_MSG(n_meter - seen >= 45 && n_meter - seen <= 60, "the meter spoke %d times in 3 s", n_meter - seen);

	T_CASE("... and a level as long as there is a carrier: one that comes late is nobody's");
	rig_squelch(&R, true);
	control_push_rssi(ctl, 0, 90, true);
	control_push_state(ctl);
	idle(60);
	T_CHECK_MSG(has(snap, "\"cos_open\":true,\"rssi\":90"), "%s", strstr(snap, "\"cos_open\"") ? strstr(snap, "\"cos_open\"") : snap);
	rig_squelch(&R, false);                  /* main.c has not told it yet that the carrier is gone */
	control_push_state(ctl);
	idle(60);
	T_CHECK_MSG(has(snap, "\"cos_open\":false,\"rssi\":-1"), "%s", strstr(snap, "\"cos_open\"") ? strstr(snap, "\"cos_open\"") : snap);
	fresh();
	control_push_rssi(ctl, 0, 90, true);
	idle(40);
	T_CHECK_MSG(has(nth(0, "\"type\":\"rssi\"", NULL, NULL), "\"rssi\":-1,\"cos_open\":false"), "%s", nth(0, "\"type\":\"rssi\"", NULL, NULL));
	down();
}

/* ---- the delay and a carrier ---- */
/* The carrier opens `before` ms before the delay is over and stays for `ms`, without a voice: what is selected stays as long
 * as it is there, and not for a delay more, as nothing was said. */
static void dead_carrier(int sec, int before, int ms)
{
	char what[120];
	snprintf(what, sizeof what, "a delay of %d s, and a carrier without a voice from %d ms before its end, for %d ms", sec, before, ms);
	T_CASE(what);
	up();
	R.cfg.node.linger_sec = sec;
	uint64_t t0 = rig_now;
	press(2, 8, "svxlink2", dest_of(UK));
	ON(UK, 8);
	while (rig_now < t0 + (uint64_t)(sec * 1000 - before)) step(NULL);
	fresh();
	static int16_t hiss[PERIOD];
	memset(hiss, 0, sizeof hiss);
	sig_noise(hiss, PERIOD, -50);
	rig_squelch(&R, true);
	for (int t = 0; t < ms; t += 20) {
		step(hiss);
		if (engine_cur_tg(R.eng) != 8 || out.told[0]) { T_CHECK_MSG(false, "after %d ms of it: talkgroup %u, told \"%s\"", t, engine_cur_tg(R.eng), out.told); break; }
	}
	rig_squelch(&R, false);
	uint64_t shut = rig_now;
	T_EQ(out.sent, 0);
	while (engine_follow_active(R.eng) && rig_now < shut + 5000) step(NULL);
	uint64_t due = t0 + (uint64_t)sec * 1000 > shut ? t0 + (uint64_t)sec * 1000 : shut;
	T_CHECK_MSG(rig_now >= due && rig_now <= due + 100, "%d ms after it was due", (int)(rig_now - due));
	ON(UK, 235);
	TOLD("svxlink 235 @3|");
	idle(1000);
	svx_over(BE, 9990, "N0HOM", 1000, 60);              /* and the others are heard again */
	ON(BE, 9990);
	down();
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	static int16_t pcm[PERIOD];
	sig_tone(pcm, PERIOD, 1000, -12);
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	pkt_len = opus_chan_encode(enc, pcm, PERIOD, pkt, sizeof pkt);
	if (pkt_len <= 0) return 2;
	opus_chan_free(enc);
	n_voice = sig_wav("cmu_us_bdl_arctic_a0005.wav", &voice) / PERIOD * PERIOD;

	an_evening(-20);
	an_evening(60);
	dead_carrier(10, 200, 4000);
	dead_carrier(10, 5000, 2000);
	dead_carrier(1, 100, 3000);
	dead_carrier(30, 200, 12000);
	return t_done("together");
}
