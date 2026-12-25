/* test_linger.c — how long a selected or followed talkgroup stays in focus while nobody talks there before the hotspot
 * monitors again ([node] linger_sec, Links -> Settings on the dashboard), by a clock that the test turns, and what the
 * control port takes as that setting. Real engine.c, control.c and config.c on rig.c. Nothing here compiles differently
 * on an old source: `make linger-red`. */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "opus_codec.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define PORT 18943

static rig_t      R;
static control_t *ctl;
static int        fd = -1;
static char       heard[1 << 18];
static uint8_t    frame[400];           /* 20 ms of somebody on a link */
static int        frame_len;

/* ---- two reflectors and BrandMeister: slots 1 to 3; BrandMeister's talkgroup 911 has a + ---- */
#define IT ((void *)&out)
static engine_link_t L[3];
enum { ONE, TWO, BM };

static void up(int sec)                  /* sec < 0: what the configuration has when nobody wrote it down */
{
	rig_defaults(&R.cfg);
	if (sec >= 0) R.cfg.node.linger_sec = sec;
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	L[ONE] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = IT, .default_tg = 9, .name = "one.example", .label = "" };
	L[TWO] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = IT, .default_tg = 235, .name = "two.example", .label = "", .index = 1 };
	L[BM]  = (engine_link_t){ .type = SLOT_BRANDMEISTER, .bm = IT, .default_tg = 91, .name = "brandmeister", .label = "",
	                          .tg_prio = { { .tg = 911, .prio = 1 } }, .n_tg_prio = 1 };
	rig_links = L;
	rig_n_links = 3;
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	rig_idle(&R, 400);
	rig_clear();
}
static void down(void)
{
	close(fd);
	control_free(ctl);
	rig_stop(&R);
	rig_links = NULL;
}

/* ---- time ---- */
static void run(int periods)
{
	size_t l = strlen(heard);
	for (int i = 0; i < periods; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(ctl);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(ctl, fds[j]);
		rig_period(&R, NULL);
		control_tick(ctl, rig_now);
		ssize_t g;
		while (l < sizeof heard - 1 && (g = read(fd, heard + l, sizeof heard - 1 - l)) > 0) l += (size_t)g;
		heard[l] = '\0';
	}
}
static void at(uint64_t t)               /* until then; a long while in steps of a second, with the pings of a page */
{
	static const char ping[] = "{\"type\":\"ping\"}\n";
	for (int i = 1; rig_now < t; i++) {
		if (t - rig_now > 5000) rig_now += 980;
		run(1);
		if (i % 60 == 0) {
			if (write(fd, ping, sizeof ping - 1) < 0) T_CHECK(false);
			heard[0] = '\0';
		}
	}
}
/* How long after `since` the selection is no longer held (ms); -1: it still is after `most`. */
static int held(uint64_t since, int most)
{
	while (rig_now - since <= (uint64_t)most) {
		if (!engine_follow_active(R.eng)) return (int)(rig_now - since);
		run(1);
	}
	return -1;
}
#define HELD(since, sec) do { int ms_ = held(since, (sec) * 1000 + 2000); \
	T_CHECK_MSG(ms_ >= (sec) * 1000 && ms_ <= (sec) * 1000 + 60, "held for %d ms, not %d s", ms_, (sec)); } while (0)

/* ---- what happens ---- */
static const char *ask(const char *line)
{
	heard[0] = '\0';
	if (write(fd, line, strlen(line)) != (ssize_t)strlen(line)) T_CHECK(false);
	run(3);
	return heard;
}
static uint64_t pick(int slot, unsigned to)     /* the moment of it */
{
	char l[120];
	uint64_t t = rig_now;
	snprintf(l, sizeof l, "{\"id\":\"s\",\"cmd\":\"select\",\"slot\":%d,\"target\":%u}\n", slot, to);
	T_CHECK_MSG(strstr(ask(l), "\"id\":\"s\",\"ok\":true"), "%s", heard);
	return t;
}
static void talks(int link, unsigned tg, int ms)
{
	engine_on_net_talker(R.eng, link, tg);
	for (int t = 0; t < ms; t += 20) {
		engine_on_net_audio(R.eng, frame, frame_len, link);
		run(1);
	}
}
#define ON(link, tg) T_CHECK_MSG(engine_cur_link(R.eng) == (link) && engine_cur_tg(R.eng) == (tg), "on link %d, talkgroup %u", \
	engine_cur_link(R.eng), engine_cur_tg(R.eng))

/* ---- the time itself ---- */
static void the_default(void)
{
	T_CASE("ten seconds when nobody has written it down");
	up(-1);
	T_EQ(R.cfg.node.linger_sec, 10);
	rig_clear();
	uint64_t t = pick(1, 8);
	ON(ONE, 8);
	at(t + 9000);
	T_CHECK(engine_follow_active(R.eng));
	talks(BM, 3100, 200);                  /* monitoring waits: the other links are not heard, and not followed */
	ON(ONE, 8);
	T_CHECK(engine_state(R.eng) == ENG_IDLE);
	HELD(t, 10);
	ON(ONE, 9);                            /* its own talkgroup */
	T_CHECK_MSG(!strcmp(out.told, "svxlink 8|svxlink 9|"), "told %s", out.told);
	talks(BM, 3100, 200);                  /* and the others are monitored again */
	ON(BM, 3100);
	T_CHECK(engine_state(R.eng) == ENG_TX && engine_rx_link(R.eng) == BM);
	down();
}

static void as_written(void)
{
	T_CASE("what somebody wrote down is what counts, also the thirty seconds it used to be");
	static const int sec[] = { 30, 1, 5, 120 };
	for (size_t i = 0; i < sizeof sec / sizeof sec[0]; i++) {
		char more[60], path[300];
		const char *dir = getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".";
		snprintf(more, sizeof more, "[node]\nlinger_sec = %d\n", sec[i]);
		snprintf(path, sizeof path, "%s/linger%zu.conf", dir, i);
		FILE *f = fopen(path, "w");
		if (!f || fprintf(f, "[node]\ncallsign = N0TEST\n[reflector]\nhost = reflector.example\nauth_mode = authkey\nauth_key = x\n%s", more) < 0 || fclose(f) != 0) exit(2);
		config_t *c = malloc(sizeof *c);
		config_defaults(c);
		T_EQ(config_load(c, path), 0);
		T_EQ(c->node.linger_sec, sec[i]);
		up(c->node.linger_sec);
		free(c);
		uint64_t t = pick(2, 5);
		ON(TWO, 5);
		HELD(t, sec[i]);
		ON(TWO, 235);
		down();
	}

	T_CASE("an hour, the longest there is");
	up(3600);
	uint64_t t = pick(1, 8);
	at(t + 3599000);
	T_CHECK(engine_follow_active(R.eng));
	ON(ONE, 8);
	at(t + 3601000);
	T_CHECK(!engine_follow_active(R.eng));
	ON(ONE, 9);
	down();

	T_CASE("zero: nothing is held, and nothing goes back");
	up(0);
	t = pick(1, 8);
	T_CHECK(!engine_follow_active(R.eng));
	at(t + 60000);
	ON(ONE, 8);
	talks(BM, 3100, 200);
	ON(BM, 3100);
	T_CHECK(engine_state(R.eng) == ENG_TX && engine_rx_link(R.eng) == BM);
	down();
}

static void activity(void)
{
	T_CASE("the time starts anew with everything that is heard there, or said");
	up(10);
	uint64_t t = pick(1, 8);
	at(t + 8000);
	talks(ONE, 8, 1000);
	HELD(rig_now - 20, 10);
	ON(ONE, 9);

	t = pick(1, 8);
	at(t + 8000);
	talks(TWO, 5, 1000);                   /* another link is none of it */
	HELD(t, 10);

	t = pick(1, 8);
	at(t + 8000);
	static int16_t voice[RATE * 3];
	memset(voice, 0, sizeof voice);
	sig_tone(voice, RATE * 3, 700, -15);
	rig_squelch(&R, true);
	rig_play(&R, voice, RATE * 3);
	uint64_t said = rig_now;
	rig_squelch(&R, false);
	T_CHECK_MSG(out.sent > 100, "%d", out.sent);
	{
		int ms = held(said, 12000);        /* (the last of it goes out up to the forward guard later) */
		T_CHECK_MSG(ms >= 9900 && ms <= 11000, "held for %d ms after one's own over", ms);
	}

	T_CASE("an over longer than the time is not cut off");
	t = pick(1, 8);
	run(20);
	engine_on_net_talker(R.eng, ONE, 8);
	for (int i = 0; i < 40000 / 20; i++) {
		engine_on_net_audio(R.eng, frame, frame_len, ONE);
		run(1);
		if (engine_cur_tg(R.eng) != 8 || !engine_follow_active(R.eng) || engine_state(R.eng) != ENG_TX) { T_CHECK_MSG(false, "after %d ms", i * 20); break; }
	}
	HELD(rig_now - 20, 10);
	ON(ONE, 9);

	T_CASE("a talker that is followed is held for the same time");
	talks(TWO, 77, 1000);
	ON(TWO, 77);
	HELD(rig_now - 20, 10);
	ON(TWO, 235);
	down();
}

static void guards(void)
{
	T_CASE("a lock holds for as long as it is on, and the time starts when it is released");
	static const char *const lock[] = { "{\"id\":\"k\",\"cmd\":\"lock\"}\n", "{\"id\":\"k\",\"cmd\":\"lock\",\"kind\":\"hard\"}\n" };
	for (int i = 0; i < 2; i++) {
		up(10);
		uint64_t t = pick(1, 8);
		at(t + 3000);
		T_CHECK(strstr(ask(lock[i]), "\"ok\":true"));
		at(t + 7200000);
		ON(ONE, 8);
		talks(BM, 911, 200);               /* not even the one with the priority */
		ON(ONE, 8);
		T_CHECK(engine_state(R.eng) == ENG_IDLE);
		uint64_t off = rig_now;
		T_CHECK(strstr(ask(lock[i]), "\"ok\":true"));
		ON(ONE, 8);
		HELD(off, 10);
		ON(ONE, 9);
		down();
	}

	T_CASE("a talkgroup with priority does not wait for it, and is held for the same time itself");
	up(10);
	uint64_t t = pick(1, 8);
	at(t + 2000);
	talks(BM, 911, 1000);
	ON(BM, 911);
	T_CHECK(engine_state(R.eng) == ENG_TX && engine_rx_link(R.eng) == BM);
	uint64_t last = rig_now - 20;
	at(last + 5000);
	talks(ONE, 8, 200);                    /* one without does */
	ON(BM, 911);
	HELD(last, 10);
	ON(BM, 91);
	down();

	T_CASE("a call that was answered ends after the same time of silence, and after ten seconds when nothing is held");
	static const int sec[][2] = { { 7, 7 }, { 0, 10 } };
	for (int i = 0; i < 2; i++) {
		up(sec[i][0]);
		engine_on_incoming_call(R.eng, BM, "Q0CALL");
		run(5);
		rig_squelch(&R, true);             /* keying up answers it */
		run(10);
		rig_squelch(&R, false);
		ON(BM, engine_cur_tg(R.eng));
		engine_on_net_audio(R.eng, frame, frame_len, BM);
		HELD(rig_now, sec[i][1]);
		ON(ONE, 9);
		down();
	}
}

/* ---- as it is set over the control port, by who has its login ---- */
static long size_and_time(const char *path, struct stat *st) { return stat(path, st) == 0 ? (long)st->st_ino : -1; }
static bool in_file(const char *line)
{
	static char b[4096];
	char want[80];
	FILE *f = fopen(R.cfg.path, "r");
	size_t n = f ? fread(b, 1, sizeof b - 1, f) : 0;
	if (f) fclose(f);
	b[n] = '\0';
	snprintf(want, sizeof want, "\n%s\n", line);
	return strstr(b, want) != NULL;
}
static const char *set(const char *value)
{
	char l[200];
	snprintf(l, sizeof l, "{\"id\":\"c\",\"cmd\":\"set_config\",\"section\":\"node\",\"key\":\"linger_sec\",\"value\":\"%s\"}\n", value);
	return ask(l);
}

static void set_over_the_port(void)
{
	struct stat was, is;

	T_CASE("without the login nothing is set");
	up(-1);
	T_CHECK(size_and_time(R.cfg.path, &was) > 0);
	T_CHECK_MSG(strstr(set("15"), "\"ok\":false"), "%s", heard);
	T_EQ(R.cfg.node.linger_sec, 10);
	T_CHECK(size_and_time(R.cfg.path, &is) == (long)was.st_ino && !in_file("linger_sec = 15"));

	T_CASE("with it: at once, and in the file");
	T_CHECK(strstr(ask("{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}\n"), "\"authed\":true"));
	T_CHECK_MSG(strstr(set("15"), "\"id\":\"c\",\"ok\":true") && strstr(heard, "\"applied\":true,\"restart_required\":false,\"persisted\":true"), "%s", heard);
	T_CHECK_MSG(strstr(heard, "\"type\":\"config\"") && strstr(heard, "\"key\":\"linger_sec\",\"value\":15}"), "%s", heard);
	T_EQ(R.cfg.node.linger_sec, 15);
	T_CHECK(in_file("linger_sec = 15"));
	uint64_t t = pick(1, 8);
	HELD(t, 15);

	T_CASE("a change counts from the next thing that happens there");
	t = pick(1, 8);
	at(t + 2000);
	set("4");
	T_CHECK(engine_follow_active(R.eng));
	at(t + 5000);
	T_CHECK(engine_follow_active(R.eng));
	talks(ONE, 8, 200);
	HELD(rig_now - 20, 4);

	T_CASE("the same again changes nothing and writes nothing");
	T_CHECK(size_and_time(R.cfg.path, &was) > 0);
	T_CHECK_MSG(strstr(set("4"), "\"id\":\"c\",\"ok\":true") && strstr(heard, "\"restart_required\":false,\"persisted\":true"), "%s", heard);
	T_CHECK(size_and_time(R.cfg.path, &is) == (long)was.st_ino);
	T_CHECK_MSG(!strstr(heard, "\"type\":\"config\""), "%s", heard);

	T_CASE("a number of whole seconds from 0 to 3600, or nothing happens");
	static const char *const bad[] = { "", " ", "abc", "12abc", "-1", "3601", "5.5", "1e3", "0x10", "+5", " 5", "5 ", "99999999999999999999", "ten", "0 # x" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
		T_CHECK_MSG(strstr(set(bad[i]), "\"id\":\"c\",\"ok\":false"), "\"%s\": %s", bad[i], heard);
		T_CHECK_MSG(R.cfg.node.linger_sec == 4, "\"%s\" makes it %d", bad[i], R.cfg.node.linger_sec);
		T_CHECK_MSG(size_and_time(R.cfg.path, &is) == (long)was.st_ino, "\"%s\" was written", bad[i]);
		T_CHECK_MSG(!strstr(heard, "\"type\":\"config\""), "\"%s\": %s", bad[i], heard);
	}
	static const struct { const char *text; int sec; } good[] = { { "0", 0 }, { "3600", 3600 }, { "007", 7 } };
	for (size_t i = 0; i < sizeof good / sizeof good[0]; i++) {
		T_CHECK_MSG(strstr(set(good[i].text), "\"id\":\"c\",\"ok\":true"), "\"%s\": %s", good[i].text, heard);
		T_EQ(R.cfg.node.linger_sec, good[i].sec);
		config_t *c = malloc(sizeof *c);
		config_defaults(c);
		T_EQ(config_load(c, R.cfg.path), 0);
		T_EQ(c->node.linger_sec, good[i].sec);
		free(c);
	}

	T_CASE("written by hand it is read again: the same number in memory is no reason to leave another one in the file");
	set("20");
	T_CHECK(config_persist_key(R.cfg.path, "node", "linger_sec", "45"));
	T_CHECK(strstr(set("20"), "\"ok\":true"));
	T_CHECK(in_file("linger_sec = 20"));
	down();
}

int main(void)
{
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	int16_t pcm[PERIOD] = { 0 };
	sig_tone(pcm, PERIOD, 800, -20);
	frame_len = enc ? opus_chan_encode(enc, pcm, PERIOD, frame, (int)sizeof frame) : -1;
	if (frame_len <= 0) { fprintf(stderr, "no frame\n"); return 2; }
	opus_chan_free(enc);

	the_default();
	as_written();
	activity();
	guards();
	set_over_the_port();
	return t_done("linger");
}
