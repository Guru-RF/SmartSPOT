/* test_over.c — whose over it is, and where the answer goes: two links with a life of their own and one of them selected. What
 * the engine makes of it, and what the control port tells who looks: the events, and the snapshot for who comes in the middle.
 * The real engine.c, audio.c and control.c on rig.c. SvxLink is slot 1 and has TG 9990 at home, BrandMeister slot 2 and TG 206.
 *
 * A reflector sends a client the audio of the one TG the client has selected, and of those it monitors only word of who talks.
 * That word comes over another connection than the audio: either can be first. BrandMeister says before every over what it is for.
 *
 * On a source tree from before this the checks fail, not the compiler (make over-red). */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "command.h"
#include "control.h"
#include "opus_codec.h"
#include "reflector.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 18937
#define SVX  0
#define BM   1
#define ECHO 4
#define FUS  5

static rig_t      R;
static control_t *ctl;
static int        fd;
static int16_t   *voice;
static int        n_voice;
static uint8_t    pkt[400];
static int        pkt_len;
static bool       no_delay;        /* [audio] output_delay_ms = 0: an over ends with the word of it */

/* ---- who looks: everything the control port said, line by line ---- */
typedef struct { uint64_t at; char s[400]; } word_t;
static word_t word[20000];
static int    n_word;
static char   snap[60000];         /* the last snapshot */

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
			else if (n_word < (int)(sizeof word / sizeof word[0])) {
				word[n_word].at = rig_now;
				snprintf(word[n_word++].s, sizeof word[0].s, "%.390s", from);
			}
			from = end + 1;
		}
		n -= (size_t)(from - raw);
		memmove(raw, from, n + 1);
	}
}

/* what the control port still has for us */
static void served(void)
{
	int fds[CONTROL_MAX_CLIENTS];
	bool want[CONTROL_MAX_CLIENTS];
	control_on_accept(ctl);
	int k = control_client_fds(ctl, fds, want);
	for (int j = 0; j < k; j++) {
		control_on_client_readable(ctl, fds[j]);
		if (want[j]) control_on_client_writable(ctl, fds[j]);
	}
	hear();
}
/* one turn of main.c's loop, 20 ms */
static void step(const int16_t *pcm)
{
	rig_period(&R, pcm);
	control_tick(ctl, rig_now);
	served();
}
static void idle(int ms) { for (int t = 0; t < ms; t += 20) step(NULL); }
static void fresh(void) { n_word = 0; rig_clear(); }

static void up(uint32_t svx_home, uint32_t bm_home)
{
	rig_defaults(&R.cfg);
	R.gate = true;
	R.norm = true;
	R.cfg.node.linger_sec = 30;
	if (no_delay) R.cfg.audio.output_delay_ms = 0;
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	rig_home[0] = svx_home;
	rig_home[1] = bm_home;
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	if (write(fd, "{\"cmd\":\"nothing\"}\n", 18) != 18) exit(2);
	idle(3000);
	fresh();
}
static void down(void)
{
	control_free(ctl);
	close(fd);
	rig_stop(&R);
}

static bool has(const char *s, const char *what) { return strstr(s, what) != NULL; }
#define TYPE(s, t) has(s, "\"type\":\"" t "\"")
/* the n-th event with all of these in it (NULL: any); "" when there is none */
static const char *nth(int n, const char *a, const char *b, const char *c)
{
	for (int i = 0; i < n_word; i++)
		if ((!a || has(word[i].s, a)) && (!b || has(word[i].s, b)) && (!c || has(word[i].s, c)) && !n--) return word[i].s;
	return "";
}
static int count(const char *a, const char *b, const char *c) { int n = 0; while (nth(n, a, b, c)[0]) n++; return n; }
static const char *look(void)        /* what somebody is told who comes now; "" when nobody talks */
{
	static char t[400];
	served();
	snap[0] = '\0';
	control_push_state(ctl);
	T_WAIT((served(), snap[0]), 1000);
	const char *p = strstr(snap, "\"talker\":");
	T_CHECK(p != NULL);
	t[0] = '\0';
	if (p && strncmp(p, "\"talker\":null", 13)) { snprintf(t, sizeof t, "%s", p); char *e = strchr(t, '}'); if (e) e[1] = '\0'; }
	return t;
}
#define TALKER "\"type\":\"talker\""
#define OVER   "\"type\":\"over\""
#define ON     "\"active\":true"
#define OFF    "\"active\":false"
#define SVXNET "\"network\":\"svxlink\""
#define BMNET  "\"network\":\"brandmeister\""

/* ---- the networks ---- */
/* 20 ms of somebody on a TG of the reflector; we get it when the link has that TG selected, and longer than 250 ms (reflector.c) */
static void svx_audio(uint32_t tg)
{
	if (rig_svx_tg == tg && rig_now >= rig_svx_at + 250) engine_on_net_audio(R.eng, pkt, pkt_len, SVX);
}
static void svx_word(bool start, uint32_t tg, const char *call)
{
	reflector_event_t ev = { .type = start ? RE_TALKER_START : RE_TALKER_STOP, .tg = tg };
	snprintf(ev.callsign, sizeof ev.callsign, "%s", call);
	engine_on_reflector_event(R.eng, &ev, SVX);
}
static void bm_audio(void) { engine_on_net_audio(R.eng, pkt, pkt_len, BM); }
static void bm_word(uint32_t tg, const char *call)
{
	engine_set_link_call(R.eng, BM, call);
	engine_set_link_name(R.eng, BM, "");
	engine_on_net_talker(R.eng, BM, tg);
}
/* An over on the reflector. Word of it comes `late` ms after its first audio (below 0: before). */
static void svx_over(uint32_t tg, const char *call, int ms, int late)
{
	if (late < 0) svx_word(true, tg, call);
	for (int t = 0; t < ms; t += 20) {
		if (late >= 0 && t >= late && t - 20 < late) svx_word(true, tg, call);
		svx_audio(tg);
		step(NULL);
	}
	svx_word(false, tg, call);
	step(NULL);
}
static void bm_over(uint32_t tg, const char *call, int ms)
{
	bm_word(tg, call);
	for (int t = 0; t < ms; t += 20) { bm_audio(); step(NULL); }
}

/* ---- the operator ---- */
static bool pick(int slot, uint32_t tg)
{
	command_action_t a = { .type = CMD_SELECT_TG, .slot = slot, .tg = tg };
	return engine_api_command(R.eng, &a, "api");
}
static void lock(void) { command_action_t a = { .type = CMD_LOCK }; engine_api_command(R.eng, &a, "api"); }
static void squelch(bool open)
{
	rig_squelch(&R, open);
	served();
}
/* an over with a voice in it, after `pause` ms of carrier */
static void talk(int pause)
{
	squelch(true);
	for (int t = 0; t < pause; t += 20) step(NULL);
	for (int i = 0; i + PERIOD <= n_voice; i += PERIOD) step(voice + i);
	squelch(false);
	idle(1000);
}
static void selected(int link, uint32_t tg)
{
	T_EQ(engine_cur_link(R.eng), link);
	T_EQ(engine_cur_tg(R.eng), tg);
}
static void got_it(int link, const char *what)
{
	T_CHECK_MSG(out.sent > 100 && out.links == 1 << link, "%s: %d frames, to the links %d", what, out.sent, out.links);
}

/* ---- what was seen on the owner's unit, 2026-12-16 ---- */
static void another_network(void)
{
	static const int LATE[] = { -20, 0, 60, 400 };
	for (int i = 0; i < 4; i++) {
		char what[160];
		snprintf(what, sizeof what, "BrandMeister 206 is selected, somebody talks on the reflector's 9990; word of it %d ms after the audio", LATE[i]);
		T_CASE(what);
		up(9990, 206);
		T_CHECK(pick(2, 206));
		idle(31000);                                    /* selected, and not held any more */
		selected(BM, 206);
		fresh();
		for (int t = 0; t < 1500; t += 20) {
			if (LATE[i] < 0 && !t) svx_word(true, 9990, "N0AAA");
			if (LATE[i] >= 0 && t >= LATE[i] && t - 20 < LATE[i]) svx_word(true, 9990, "N0AAA");
			svx_audio(9990);
			step(NULL);
		}
		const char *t = look();
		T_CHECK_MSG(has(t, SVXNET) && has(t, "\"slot\":1") && has(t, "\"target\":9990") && has(t, "\"callsign\":\"N0AAA\""), "snapshot: %s", t);
		for (int k = 0; k < 1500; k += 20) { svx_audio(9990); step(NULL); }
		svx_word(false, 9990, "N0AAA");
		idle(1000);

		T_CHECK_MSG(count(TALKER, NULL, NULL) >= 2, "%d", count(TALKER, NULL, NULL));
		T_EQ(count(TALKER, "\"target\":206", NULL), 0);
		T_EQ(count(TALKER, BMNET, NULL), 0);
		const char *first = nth(0, TALKER, ON, NULL), *named = nth(0, TALKER, ON, "\"callsign\":\"N0AAA\""), *stop = nth(0, TALKER, OFF, NULL);
		T_CHECK_MSG(has(first, SVXNET) && has(first, "\"slot\":1") && has(first, "\"target\":9990"), "first: %s", first);
		T_CHECK_MSG(has(named, SVXNET) && has(named, "\"target\":9990"), "named: %s", named);
		T_CHECK_MSG(has(stop, SVXNET) && has(stop, "\"slot\":1") && has(stop, "\"target\":9990"), "stop: %s", stop);
		T_EQ(count(TALKER, OFF, NULL), 1);
		const char *o = nth(0, OVER, NULL, NULL);
		T_CHECK_MSG(has(o, "\"dir\":\"in\"") && has(o, SVXNET) && has(o, "\"slot\":1") && has(o, "\"target\":9990"), "over: %s", o);
		T_EQ(count(OVER, NULL, NULL), 1);
		T_CHECK_MSG(!look()[0], "after it: %s", look());
		/* what plays is not cut to select what is selected there already (reflector.c drops the next 250 ms then) */
		T_EQ(rig_svx_selects, LATE[i] > 0 ? 0 : 1);
		T_CHECK_MSG(out.keyed_ms >= (LATE[i] > 0 ? 3000 : 2700), "%d ms of 3000 were sent out", out.keyed_ms);

		T_CASE("... and the answer goes to who was heard");
		selected(SVX, 9990);
		fresh();
		talk(0);
		got_it(SVX, what);
		o = nth(0, OVER, "\"dir\":\"out\"", NULL);
		T_CHECK_MSG(has(o, SVXNET) && has(o, "\"slot\":1") && has(o, "\"target\":9990"), "over: %s", o);

		T_CASE("... and stays there: what is held goes to the home TG of its own network, not to what was selected before that");
		idle(31000);
		selected(SVX, 9990);
		T_CHECK_MSG(has(nth(0, "\"type\":\"revert\"", NULL, NULL), "\"target\":9990"), "%s", nth(0, "\"type\":\"revert\"", NULL, NULL));
		down();
	}
}

static void both_have_the_number(void)
{
	T_CASE("the same number on both networks");
	up(206, 206);
	selected(SVX, 206);
	bm_over(206, "N0BBB", 2000);
	const char *t = look();
	T_CHECK_MSG(has(t, BMNET) && has(t, "\"slot\":2") && has(t, "\"target\":206") && has(t, "\"callsign\":\"N0BBB\""), "snapshot: %s", t);
	idle(1000);
	T_EQ(count(TALKER, SVXNET, NULL), 0);
	T_CHECK(has(nth(0, OVER, "\"dir\":\"in\"", NULL), BMNET));
	selected(BM, 206);
	fresh();
	talk(0);
	got_it(BM, "the answer on BrandMeister");
	T_CHECK(has(nth(0, OVER, "\"dir\":\"out\"", NULL), BMNET));

	idle(31000);                                            /* nobody holds BrandMeister any more */
	fresh();
	svx_over(206, "N0AAA", 2000, 60);
	idle(1000);
	T_EQ(count(TALKER, BMNET, NULL), 0);
	T_CHECK(has(nth(0, OVER, "\"dir\":\"in\"", NULL), SVXNET));
	selected(SVX, 206);
	fresh();
	talk(0);
	got_it(SVX, "the answer on SvxLink");
	down();
}

/* A selection that is held, or locked, or the other one muted: the other network stays out, whatever comes first. */
static void kept_out(void)
{
	static const char *const HOW[] = { "held", "locked", "locked alone", "muted" };
	for (int how = 0; how < 4; how++)
		for (int late = -20; late <= 60; late += 80) {
			char what[100];
			snprintf(what, sizeof what, "BrandMeister 206 is selected and the reflector kept out (%s), word %s", HOW[how], late < 0 ? "first" : "later");
			T_CASE(what);
			up(9990, 206);
			pick(2, 206);
			if (how == 1) lock();
			if (how == 2) engine_api_feature(R.eng, "lock_hard");
			if (how == 3) { svx_word(true, 9990, "N0AAA"); svx_word(false, 9990, "N0AAA"); engine_api_mute(R.eng, SVX, 9990, true); }
			idle(how ? 31000 : 2000);
			fresh();
			svx_over(9990, "N0AAA", 2000, late);
			idle(200);
			T_EQ(count(TALKER, NULL, NULL), 0);
			T_EQ(count(OVER, NULL, NULL), 0);
			T_EQ(out.keyings, 0);
			selected(BM, 206);
			talk(0);
			got_it(BM, what);
			down();
		}
}

/* The reflector also says who talks on the TGs that are only monitored. That is no word about what plays. */
static void monitored(void)
{
	for (int d = 0; d < 2; d++) {
	no_delay = d;
	T_CASE(d ? "word of another TG of the reflector while somebody is heard, no output delay" : "word of another TG of the reflector while somebody is heard");
	up(9990, 206);
	svx_word(true, 9990, "N0AAA");
	int hole = 0, silent = 0;
	for (int t = 0; t < 4000; t += 20) {
		if (t == 1000) svx_word(true, 10, "N0BBB");
		if (t == 2000) { const char *s = look(); T_CHECK_MSG(has(s, "\"target\":9990") && has(s, "N0AAA"), "snapshot: %s", s); }
		if (t == 3000) svx_word(false, 10, "N0BBB");
		svx_audio(9990);
		step(NULL);
		int16_t dac[PERIOD];
		rig_dac(&R, dac, PERIOD);
		silent = sig_rms_db(dac, PERIOD) < -60 ? silent + 20 : 0;
		if (t >= 2500 && silent > hole) hole = silent;
	}
	T_CHECK_MSG(hole == 0, "%d ms of what is sent out are silent", hole);
	T_EQ(count(TALKER, "N0BBB", NULL), 0);
	T_EQ(count(TALKER, "\"target\":10,", NULL), 0);
	T_EQ(count(TALKER, OFF, NULL), 0);
	T_EQ(count(OVER, NULL, NULL), 0);
	T_EQ(out.keyings, 1);                                   /* the transmitter goes on, too */
	T_CHECK(out.keyed);
	svx_word(false, 9990, "N0AAA");
	idle(1000);
	T_EQ(count(TALKER, OFF, "\"target\":9990"), 1);
	T_EQ(count(OVER, "\"target\":9990", NULL), 1);
	selected(SVX, 9990);
	down();
	}
	no_delay = false;

	T_CASE("nobody is heard: it is followed, and is what is heard from then on");
	up(9990, 206);
	svx_over(10, "N0BBB", 3000, -20);
	const char *t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"target\":10,") && has(t, "N0BBB"), "%s", t);
	T_EQ(count(TALKER, "\"target\":9990", NULL), 0);
	selected(SVX, 10);
	down();

	T_CASE("... but the one that is heard goes on after a word of another, followed or not");
	up(9990, 206);
	pick(1, 9990);
	idle(1000);
	fresh();
	svx_word(true, 9990, "N0AAA");
	for (int k = 0; k < 2000; k += 20) { if (k == 500) svx_word(true, 10, "N0BBB"); svx_audio(9990); step(NULL); }
	T_EQ(rig_svx_tg, 9990);
	T_CHECK_MSG(out.keyed_ms > 1700, "%d ms of it were sent out", out.keyed_ms);
	down();
}

/* The name belongs to an over, not to the link. */
static void names(void)
{
	T_CASE("the next one's audio is first: not the name of the one before");
	up(9990, 206);
	svx_over(9990, "N0AAA", 2000, -20);
	idle(3000);
	fresh();
	svx_over(9990, "N0CCC", 2000, 100);
	idle(1000);
	T_EQ(count(TALKER, "N0AAA", NULL), 0);
	const char *t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"callsign\":\"\""), "first: %s", t);
	T_EQ(count(TALKER, ON, "N0CCC"), 1);
	T_EQ(count(TALKER, ON, NULL), 2);
	T_EQ(count(TALKER, OFF, NULL), 1);
	down();

	T_CASE("word of it comes after its last audio");
	up(9990, 206);
	for (int k = 0; k < 10; k++) { svx_audio(9990); step(NULL); }
	svx_word(true, 9990, "N0AAA");
	idle(100);
	T_EQ(count(TALKER, ON, "N0AAA"), 1);
	selected(SVX, 9990);
	down();

	T_CASE("two on BrandMeister, the second at once after the first");
	up(9990, 206);
	pick(2, 206);
	idle(31000);
	fresh();
	bm_over(206, "N0BBB", 1500);
	idle(300);
	bm_over(206, "N0DDD", 1500);
	t = look();
	T_CHECK_MSG(has(t, "N0DDD") && has(t, "\"target\":206"), "snapshot: %s", t);
	T_EQ(count(TALKER, ON, "N0BBB"), 1);
	T_EQ(count(TALKER, ON, "N0DDD"), 1);
	idle(1000);
	T_EQ(count(TALKER, OFF, NULL), 1);
	T_CASE("... and the second on another TG: two overs, each with its own");
	fresh();
	bm_over(206, "N0BBB", 1500);
	idle(300);
	bm_over(2061, "N0DDD", 2500);
	t = look();
	T_CHECK_MSG(has(t, "N0DDD") && has(t, "\"target\":2061"), "snapshot: %s", t);
	idle(1000);
	T_EQ(count(TALKER, ON, "\"target\":206,"), 1);
	T_EQ(count(TALKER, OFF, "\"target\":206,"), 1);
	T_EQ(count(TALKER, ON, "\"target\":2061"), 1);
	T_EQ(count(TALKER, OFF, "\"target\":2061"), 1);
	T_EQ(count(OVER, NULL, NULL), 2);
	t = nth(0, OVER, "\"target\":206,", NULL);
	T_CHECK_MSG(has(t, "\"seconds\":1.8"), "%s", t);
	t = nth(0, OVER, "\"target\":2061", NULL);
	T_CHECK_MSG(has(t, "\"seconds\":3."), "%s", t);      /* 2.5 s, and how long it takes to see that it is over */
	T_EQ(out.keyings, 1);                                /* one transmission, as before */
	down();
}

/* A link with a '+' in [slots] takes over in the middle of another one's over. */
static void cut_in(void)
{
	T_CASE("a link with priority takes over: one over ends, the other begins, each with its own");
	rig_prio[1] = 1;
	up(9990, 206);
	svx_word(true, 9990, "N0AAA");
	for (int t = 0; t < 3000; t += 20) {
		if (t == 1000) bm_word(2061, "N0BBB");
		svx_audio(9990);
		if (t >= 1000) bm_audio();
		step(NULL);
	}
	const char *t = look();
	T_CHECK_MSG(has(t, BMNET) && has(t, "\"target\":2061") && has(t, "N0BBB"), "snapshot: %s", t);
	idle(1000);
	T_EQ(count(TALKER, ON, NULL), 2);
	T_EQ(count(TALKER, OFF, NULL), 2);
	T_EQ(count(OVER, NULL, NULL), 2);
	t = nth(0, TALKER, OFF, NULL);
	T_CHECK_MSG(has(t, SVXNET) && has(t, "\"target\":9990"), "%s", t);
	t = nth(0, OVER, NULL, NULL);
	T_CHECK_MSG(has(t, SVXNET) && has(t, "\"target\":9990") && has(t, "\"seconds\":1.0"), "%s", t);
	t = nth(1, OVER, NULL, NULL);
	T_CHECK_MSG(has(t, BMNET) && has(t, "\"target\":2061"), "%s", t);
	T_EQ(out.keyings, 1);
	selected(BM, 2061);
	down();
	rig_prio[1] = 0;
}

static void other_kinds(void)
{
	T_CASE("a TG that is not known is left out, and not made up");
	rig_all_links = true;
	up(9990, 206);
	engine_set_link_call(R.eng, FUS, "N0FFF");
	engine_on_net_talker(R.eng, FUS, 18);
	for (int k = 0; k < 50; k++) { engine_on_net_audio(R.eng, pkt, pkt_len, FUS); step(NULL); }
	const char *t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"network\":\"fusion\"") && has(t, "\"target\":18") && has(t, "N0FFF"), "%s", t);
	idle(32000);
	pick(1, 9990);
	idle(32000);
	fresh();
	engine_set_link_call(R.eng, FUS, "N0GGG");
	engine_on_net_talker(R.eng, FUS, 0);                 /* no DG-ID: everybody */
	for (int k = 0; k < 50; k++) { engine_on_net_audio(R.eng, pkt, pkt_len, FUS); step(NULL); }
	t = look();
	T_CHECK_MSG(has(t, "\"network\":\"fusion\"") && !has(t, "target") && has(t, "N0GGG"), "snapshot: %s", t);
	idle(1000);
	T_CHECK(count(TALKER, NULL, NULL) >= 2);
	T_EQ(count(TALKER, "target", NULL), 0);
	T_EQ(count(OVER, NULL, NULL), 1);
	T_EQ(count(OVER, "target", NULL), 0);
	selected(SVX, 9990);                                 /* and not followed */
	down();
	rig_all_links = false;
}

/* The selection goes home when nobody used it for 30 s. Not under the hands of who is talking. */
static void the_hold(void)
{
	T_CASE("it runs out while the squelch is open and no voice was heard yet");
	up(9990, 206);
	T_CHECK(pick(1, 10));
	idle(29000);
	fresh();
	talk(3000);
	T_CHECK_MSG(out.sent > 100 && out.links == 1, "%d frames, to the links %d", out.sent, out.links);
	T_EQ(rig_svx_tg, 10);
	selected(SVX, 10);
	T_EQ(count("\"type\":\"revert\"", NULL, NULL), 0);
	T_CHECK(has(nth(0, OVER, "\"dir\":\"out\"", NULL), "\"target\":10,"));
	idle(28000);
	selected(SVX, 10);                                   /* held anew, from the voice on */
	idle(4000);
	selected(SVX, 9990);

	T_CASE("... on BrandMeister the same");
	T_CHECK(pick(2, 2061));
	idle(29000);
	fresh();
	talk(3000);
	got_it(BM, "an over after 3 s of carrier");
	selected(BM, 2061);

	T_CASE("no voice came: it goes home as soon as the squelch closes");
	idle(27000);
	squelch(true);
	idle(5000);
	selected(BM, 2061);
	squelch(false);
	idle(100);
	selected(BM, 206);
	fresh();
	talk(0);
	got_it(BM, "at home");

	T_CASE("nobody has the squelch open: as ever");
	T_CHECK(pick(1, 10));
	idle(29900);
	selected(SVX, 10);
	idle(300);
	selected(SVX, 9990);
	down();

	T_CASE("a private call: not hung up while the squelch is open, and hung up after it");
	rig_all_links = true;
	up(9990, 206);
	engine_on_incoming_call(R.eng, ECHO, "N0EEE");
	idle(1000);
	T_CHECK(engine_ringing(R.eng));
	squelch(true); idle(400); squelch(false);
	T_CHECK(engine_in_call(R.eng));
	idle(28000);
	fresh();
	talk(3000);
	got_it(ECHO, "an over in a private call");
	T_CHECK(engine_in_call(R.eng));
	idle(28000);
	T_CHECK(engine_in_call(R.eng));
	idle(4000);
	T_CHECK(!engine_in_call(R.eng));
	selected(SVX, 9990);
	down();
	rig_all_links = false;
}

/* Nearly the whole of 4 s, in one line of the log: `before`, the seconds, `after`. */
static bool all_of_it(const char *before, const char *after)
{
	char t[200];
	for (int c = 380; c <= 400; c++) {
		snprintf(t, sizeof t, "%s%.2f%s", before, c / 100.0, after);
		if (t_log_count(t) == 1) return true;
	}
	return false;
}

/* An over of which nothing was sent looks on the air like one that was: the log says which it was, and since when. */
static void the_log(void)
{
	static int16_t buf[RATE * 4];
	T_CASE("an over that was sent: from when, and after how long there was a voice");
	up(9990, 206);
	t_log_reset();
	talk(0);
	T_CHECK(out.sent > 100);
	T_EQ(t_log_count("rx: sent from 0."), 1);
	T_EQ(t_log_count("until then"), 0);
	T_EQ(t_log_count("without its first"), 0);
	T_EQ(t_log_count("rx: nothing"), 0);
	T_EQ(count(OVER, "\"dir\":\"out\"", NULL), 1);
	T_CASE("... 3 s of carrier first: that is not in it, but for the last second");
	t_log_reset();
	talk(3000);
	T_EQ(t_log_count("rx: sent from 3."), 1);
	T_CHECK(t_log_count("(a voice after 3.") == 1 && t_log_count("; until then loud 0.") == 1);
	T_CHECK(t_log_count("without its first 2.") == 1);
	T_CASE("... 2 s that the gate takes for a tone first: it says that this is what took so long");
	memset(buf, 0, sizeof buf);
	sig_tone(buf, RATE * 2, 1000, -15);
	t_log_reset();
	squelch(true);
	for (int k = 0; k + PERIOD <= RATE * 2; k += PERIOD) step(buf + k);
	for (int i = 0; i + PERIOD <= n_voice; i += PERIOD) step(voice + i);
	squelch(false);
	idle(1000);
	T_EQ(t_log_count("rx: sent from 2."), 1);
	if (t_log_count("; until then loud 2.") != 1) t_log_dump();
	T_CHECK(t_log_count("; until then loud 2.") == 1 && t_log_count(" s like a tone or two and 0.") == 1);

	T_CASE("a voice in it, and a link that is not connected, or does not take it: that it says, and not that there was no voice, or too late");
	for (int i = 0; i < 2; i++) {
		rig_away = !i; rig_refuses = i;
		fresh();
		t_log_reset();
		talk(0);
		rig_away = rig_refuses = false;
		T_EQ(out.sent, 0);
		T_EQ(t_log_count_level(2, i ? "was sent: reflector.example did not take it" : "was sent: reflector.example is not connected"), 1);
		T_EQ(t_log_count_level(2, "rx: "), 1);
		T_EQ(count(OVER, NULL, NULL), 0);
	}
	T_CASE("... that takes it only after a while: sent from then on, and it says why not before");
	for (int i = 0; i < 2; i++) {
		rig_away = !i; rig_refuses = i;
		fresh();
		t_log_reset();
		squelch(true);
		for (int k = 0; k + PERIOD <= n_voice; k += PERIOD) {
			if (k >= RATE * 3 / 2) rig_away = rig_refuses = false;
			step(voice + k);
		}
		squelch(false);
		idle(1000);
		T_CHECK(out.sent > 50);
		if (t_log_count("rx: sent from 1.5") != 1) t_log_dump();
		T_EQ(t_log_count("rx: sent from 1.5"), 1);
		T_EQ(t_log_count(", reflector.example did not take it before"), 1);
	}
	T_CASE("... that does not take the last of it: nothing to say of that");
	fresh();
	t_log_reset();
	squelch(true);
	for (int k = 0; k + PERIOD <= n_voice; k += PERIOD) {
		if (k >= RATE * 3 / 2) rig_refuses = true;
		step(voice + k);
	}
	squelch(false);
	idle(1000);
	rig_refuses = false;
	T_EQ(t_log_count("rx: sent from 0.5"), 1);
	T_EQ(t_log_count("did not take it"), 0);
	T_CASE("... and the next over is another one");
	fresh();
	t_log_reset();
	talk(0);
	T_EQ(t_log_count("rx: sent from 0.5"), 1);
	T_EQ(t_log_count("did not take it"), 0);
	T_CASE("... that is connected again when the squelch closes");
	fresh();
	t_log_reset();
	rig_away = true;
	squelch(true);
	for (int i = 0; i + PERIOD <= n_voice; i += PERIOD) step(voice + i);
	rig_away = false;
	squelch(false);
	idle(1000);
	T_EQ(t_log_count("a voice too late in it"), 0);
	T_CHECK(t_log_count("was sent: reflector.example did not take it") == 1 || t_log_count("rx: sent from ") == 1);

	T_CASE("keyed up again at once, and nothing in it: one over was sent, not two");
	fresh();
	t_log_reset();
	squelch(true);
	for (int i = 0; i + PERIOD <= n_voice; i += PERIOD) step(voice + i);
	squelch(false);
	idle(200);                                              /* the link has not been told of the end yet */
	squelch(true);
	idle(1500);
	squelch(false);
	idle(1000);
	T_EQ(count(OVER, "\"dir\":\"out\"", NULL), 1);
	T_EQ(t_log_count("rx: sent from 0."), 1);
	T_EQ(t_log_count_level(2, "rx: nothing of these 1.5 s was sent: no voice heard"), 1);

	T_CASE("nothing in it");
	static const struct { const char *what, *says; } IS[] = {
		{ "a carrier", "no voice heard (loud 0.00 s" },
		{ "a tone", "s like a tone or two and 0.00 s noise; a voice for 0.00 s, and it takes 0.10" },
		{ "noise", "of that 0.00 s like a tone or two and" },
	};
	for (int i = 0; i < 3; i++) {
		memset(buf, 0, sizeof buf);
		if (i == 1) sig_tone(buf, RATE * 4, 1000, -15);
		if (i == 2) sig_noise(buf, RATE * 4, -15);
		fresh();
		t_log_reset();
		squelch(true);
		for (int k = 0; k + PERIOD <= RATE * 4; k += PERIOD) step(buf + k);
		squelch(false);
		idle(1000);
		T_EQ(out.sent, 0);
		T_CHECK_MSG(t_log_count_level(2, "rx: nothing of these 4.0 s was sent: no voice heard") == 1, "%s", IS[i].what);
		if (t_log_count(IS[i].says) != 1) t_log_dump();
		T_CHECK_MSG(t_log_count(IS[i].says) == 1, "%s", IS[i].what);
		if (i) {                        /* what it was, for nearly all of the four seconds */
			bool loud = all_of_it("(loud ", " s, of that "), kind = i == 1 ? all_of_it("of that ", " s like a tone or two and") : all_of_it("like a tone or two and ", " s noise;");
			if (!loud || !kind) t_log_dump();
			T_CHECK_MSG(loud && kind, "%s", IS[i].what);
		}
		T_EQ(count(OVER, NULL, NULL), 0);
	}
	T_CASE("a short press: not worth a line");
	t_log_reset();
	squelch(true); idle(300); squelch(false); idle(1000);
	T_EQ(t_log_count_level(2, "rx: "), 0);
	T_CASE("a command: neither");
	t_log_reset();
	memset(buf, 0, sizeof buf);
	for (int i = 0; i < 5; i++) sig_dtmf(buf + RATE / 2 + i * RATE / 4, RATE / 8, "*210#"[i], -12);
	squelch(true);
	for (int k = 0; k + PERIOD <= RATE * 2; k += PERIOD) step(buf + k);
	squelch(false);
	idle(1000);
	selected(BM, 10);
	T_EQ(t_log_count_level(2, "rx: "), 0);
	T_CASE("... one that was not finished");
	t_log_reset();
	squelch(true);
	for (int k = 0; k + PERIOD <= RATE; k += PERIOD) step(buf + k);
	squelch(false);
	idle(1000);
	T_EQ(t_log_count("a command was begun in it"), 1);
	T_EQ(out.sent, 0);
	down();
}

/* ---- who it is: BrandMeister tells the DMR id of who talks, and the station can say who it is itself ---- */
/* What this adds to the engine (engine.h). Declared here as well, and weak: built on a tree from before it, the test builds and
 * its checks fail there (make over-red). */
void engine_set_link_dmr(engine_t *e, int link, uint32_t id);
bool engine_set_link_alias(engine_t *e, int link, uint32_t id, const char *alias);
#pragma weak engine_set_link_dmr
#pragma weak engine_set_link_alias

/* What main.c hands the engine of what the BrandMeister worker tells (src/bm/brandmeister.c): at the start of a stream the
 * callsign and first name the RadioID file has for its source ("" when it has none) and that DMR id; later in the stream,
 * what the station said it is in its DMR Talker Alias, when it did. */
static void bm_stream(uint32_t tg, uint32_t id, const char *call, const char *name)
{
	engine_set_link_call(R.eng, BM, call);
	engine_set_link_name(R.eng, BM, name);
	if (engine_set_link_dmr) engine_set_link_dmr(R.eng, BM, id);
	engine_on_net_talker(R.eng, BM, tg);
}
static bool bm_says(uint32_t id, const char *alias)
{
	return engine_set_link_alias ? engine_set_link_alias(R.eng, BM, id, alias) : false;
}
static void bm_play(int ms) { for (int t = 0; t < ms; t += 20) { bm_audio(); step(NULL); } }

static void who_it_is(void)
{
	const char *t;
	T_CASE("BrandMeister: who talks by its DMR id, with the callsign and first name the RadioID file has for it");
	T_CHECK_MSG(engine_set_link_dmr && engine_set_link_alias, "the engine takes no DMR id and no Talker Alias");
	up(9990, 206);
	pick(2, 206);
	idle(31000);
	fresh();
	bm_stream(206, 2060001, "N0BBB", "Bob");
	bm_play(1000);
	T_EQ(count(TALKER, ON, NULL), 1);
	t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"dmr_id\":2060001,") && has(t, "\"callsign\":\"N0BBB\"") && has(t, "\"name\":\"Bob\"") &&
	            !has(t, "\"alias\"") && !has(t, "\"update\""), "%s", t);
	t = look();
	T_CHECK_MSG(has(t, "\"dmr_id\":2060001,") && has(t, "\"callsign\":\"N0BBB\"") && !has(t, "\"alias\""), "snapshot: %s", t);

	T_CASE("... what it says it is, after its first audio: told again for the same over and talker, as more of who it is");
	T_CHECK(bm_says(2060001, "N0BBB Bob in Gent"));
	bm_play(400);
	T_EQ(count(TALKER, ON, NULL), 2);
	t = nth(1, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"slot\":2,") && has(t, "\"target\":206,") && has(t, "\"dmr_id\":2060001,") &&
	            has(t, "\"alias\":\"N0BBB Bob in Gent\",") && has(t, "\"update\":true,") && has(t, "\"callsign\":\"N0BBB\""), "%s", t);
	t = look();
	T_CHECK_MSG(has(t, "\"alias\":\"N0BBB Bob in Gent\"") && !has(t, "update"), "snapshot: %s", t);

	T_CASE("... the same again: nothing new to tell");
	T_CHECK(bm_says(2060001, "N0BBB Bob in Gent"));
	bm_play(400);
	T_EQ(count(TALKER, ON, NULL), 2);

	T_CASE("... an alias of another DMR id than the one who talks is not taken");
	T_CHECK(!bm_says(2060002, "N0XXX Mallory"));
	T_CHECK(!bm_says(0, "N0XXX Mallory"));
	bm_play(400);
	T_EQ(count(TALKER, ON, NULL), 2);
	T_EQ(count("Mallory", NULL, NULL), 0);
	t = look();
	T_CHECK_MSG(!has(t, "Mallory") && has(t, "N0BBB Bob in Gent"), "snapshot: %s", t);

	T_CASE("... one over, one transmission; its end says nothing of who it was");
	idle(1500);
	T_EQ(count(TALKER, OFF, NULL), 1);
	T_EQ(count(OVER, NULL, NULL), 1);
	t = nth(0, TALKER, OFF, NULL);
	T_CHECK_MSG(!has(t, "dmr_id") && !has(t, "alias") && !has(t, "update"), "%s", t);
	T_EQ(out.keyings, 1);
	t = look();
	T_CHECK_MSG(t[0] == '\0', "snapshot: %s", t);

	T_CASE("the same station again, a new stream: nothing of what it said before, until it says it again");
	fresh();
	bm_stream(206, 2060001, "N0BBB", "Bob");
	bm_play(600);
	T_EQ(count(TALKER, ON, NULL), 1);
	t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"dmr_id\":2060001,") && !has(t, "alias") && !has(t, "update"), "%s", t);
	t = look();
	T_CHECK_MSG(has(t, "N0BBB") && !has(t, "alias"), "snapshot: %s", t);
	T_CHECK(bm_says(2060001, "N0BBB Bob"));
	bm_play(400);
	T_EQ(count(TALKER, ON, "\"alias\":\"N0BBB Bob\","), 1);

	T_CASE("... taken back: told again without it, as more of the same");
	T_CHECK(bm_says(2060001, ""));
	bm_play(400);
	T_EQ(count(TALKER, ON, NULL), 3);
	t = nth(2, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"update\":true,") && !has(t, "alias") && has(t, "\"callsign\":\"N0BBB\""), "%s", t);

	T_CASE("... another station at once after it: its own, not more of the one before");
	bm_stream(206, 2060003, "", "");
	T_CHECK(!bm_says(2060001, "N0BBB Bob"));                /* the one before, late: not this one's */
	bm_play(600);
	T_EQ(count(TALKER, ON, NULL), 4);
	t = nth(3, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"dmr_id\":2060003,") && has(t, "\"callsign\":\"\"") && !has(t, "alias") && !has(t, "update"), "%s", t);
	idle(1500);
	T_EQ(count(TALKER, OFF, NULL), 1);

	T_CASE("what it says before its first audio is in the first word of its over, as text in JSON");
	fresh();
	bm_stream(206, 2060004, "N0CCC", "");
	T_CHECK(bm_says(2060004, "B\xc3\xa9 \"C\" \\ <b>&"));
	bm_play(600);
	T_EQ(count(TALKER, ON, NULL), 1);
	t = nth(0, TALKER, ON, NULL);
	T_CHECK_MSG(has(t, "\"alias\":\"B\xc3\xa9 \\\"C\\\" \\\\ <b>&\",") && !has(t, "update"), "%s", t);
	idle(1500);
	down();

	T_CASE("SvxLink: no DMR id and no alias; its callsign that comes after its audio is told as before");
	up(9990, 206);
	svx_over(9990, "N0AAA", 2000, 100);
	idle(1000);
	T_EQ(count(TALKER, ON, NULL), 2);
	T_EQ(count(TALKER, "dmr_id", NULL) + count(TALKER, "alias", NULL) + count(TALKER, "update", NULL), 0);
	down();
}

int main(void)
{
	int16_t tone[PERIOD] = { 0 };
	n_voice = sig_wav("cmu_us_clb_arctic_a0003.wav", &voice);
	sig_tone(tone, PERIOD, 500, -20);
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	pkt_len = opus_chan_encode(enc, tone, PERIOD, pkt, sizeof pkt);

	another_network();
	both_have_the_number();
	kept_out();
	monitored();
	names();
	who_it_is();
	cut_in();
	other_kinds();
	the_hold();
#ifndef T_NO_REPORT
	the_log();
#endif

	opus_chan_free(enc);
	free(voice);
	return t_done("over");
}
