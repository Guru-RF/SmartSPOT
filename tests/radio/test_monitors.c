/* test_monitors.c — the monitor list: what the button of the Control page (its command on the control port) and #00#
 * on the air have the hotspot say. Real control.c, command.c, dtmf.c, engine.c, tg.c and announce.c; the announcer is
 * rig.c's, which keeps the texts. Nothing here compiles differently on an old source: `make monitors-red`. */
#include "t.h"
#include "rig.h"
#include "announce.h"
#include "control.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 18941

static rig_t      R;
static control_t *ctl;
static int        fd = -1;
static char       heard[1 << 20];      /* what the browser was sent since the last press */

/* ---- the links, as main.c makes them of a configuration ---- */
static engine_link_t L[ENGINE_MAX_LINKS];
static int           n;
#define IT ((void *)&out)              /* rig.c's links are all one; nobody looks at it */
static void link_is(slot_type_t t, int index, const char *name, const char *label, uint32_t home)
{
	L[n++] = (engine_link_t){ .type = t, .index = index, .name = name, .label = label, .default_tg = home,
		.refl = t == SLOT_SVXLINK ? IT : NULL, .bm = t == SLOT_BRANDMEISTER ? IT : NULL, .allstar = t == SLOT_ALLSTAR ? IT : NULL,
		.dstar = t == SLOT_DSTAR ? IT : NULL, .echolink = t == SLOT_ECHOLINK ? IT : NULL, .ysf = t == SLOT_FUSION ? IT : NULL };
}

static void up(bool voice)
{
	R.cfg.audio.announce_mode = voice ? ANNOUNCE_VOICE : ANNOUNCE_CW;
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	R.cfg.dtmf.n_codes = 0;
	static const char *const code[][2] = { { "0", "manual_id" }, { "00", "announce_monitor_list" }, { "5", "lock_hard" } };
	for (int i = 0; i < 3; i++) {
		dtmf_code_t *d = &R.cfg.dtmf.codes[R.cfg.dtmf.n_codes++];
		snprintf(d->code, sizeof d->code, "%s", code[i][0]);
		snprintf(d->action, sizeof d->action, "%s", code[i][1]);
	}
	rig_links = L;
	rig_n_links = n;
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	rig_idle(&R, voice ? 400 : 10000);     /* in Morse the hotspot says its name first */
	rig_clear();
}
static void down(void)
{
	close(fd);
	control_free(ctl);
	rig_stop(&R);
	rig_links = NULL;
	n = 0;
}
static void run(const int16_t *pcm, int periods)
{
	size_t l = strlen(heard);
	for (int i = 0; i < periods; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(ctl);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(ctl, fds[j]);
		rig_period(&R, pcm ? pcm + i * PERIOD : NULL);
		control_tick(ctl, rig_now);
		ssize_t g;
		while (l < sizeof heard - 1 && (g = read(fd, heard + l, sizeof heard - 1 - l)) > 0) l += (size_t)g;
		heard[l] = '\0';
	}
}
static void ask(const char *line)
{
	if (write(fd, line, strlen(line)) != (ssize_t)strlen(line)) T_CHECK(false);
	run(NULL, 4);
}
/* The button: what is said is in out.said. */
static const char *press(void)
{
	rig_clear();
	heard[0] = '\0';
	ask("{\"id\":\"m\",\"cmd\":\"feature\",\"action\":\"announce_monitor_list\"}\n");
	T_CHECK_MSG(strstr(heard, "\"id\":\"m\",\"ok\":true"), "%s", heard);
	return out.said;
}
static void pick(int slot, unsigned to)
{
	char l[120];
	snprintf(l, sizeof l, "{\"id\":\"s\",\"cmd\":\"select\",\"slot\":%d,\"target\":%u}\n", slot, to);
	ask(l);
}
#define SAYS(want) T_CHECK_MSG(!strcmp(press(), want "|"), "said \"%s\"", out.said)
#define MONITORS(i, list) snprintf(R.cfg.reflector[i].monitor_tgs, sizeof R.cfg.reflector[i].monitor_tgs, "%s", list)

static void every_link(void)
{
	T_CASE("every link with a list of its own, each number with its network");
	rig_defaults(&R.cfg);
	MONITORS(0, "8++, 23+, 50");
	MONITORS(1, "235, 8");
	snprintf(R.cfg.brandmeister.monitor_tgs, sizeof R.cfg.brandmeister.monitor_tgs, "206, 8");
	R.cfg.allstar.default_node = 41522;
	R.cfg.echolink.default_node = 9999;
	link_is(SLOT_SVXLINK, 0, "one.example", "Belgium", 9);
	link_is(SLOT_SVXLINK, 1, "two.example", "UK", 235);
	link_is(SLOT_BRANDMEISTER, 0, "brandmeister", NULL, 91);
	link_is(SLOT_ALLSTAR, 0, "allstar", NULL, 41522);
	link_is(SLOT_DSTAR, 0, "dstar", "DCS011", 2);
	link_is(SLOT_ECHOLINK, 0, "echolink", NULL, 9999);
	link_is(SLOT_FUSION, 0, "fusion", "Europelink", 0);
	up(true);
#define ALL "MON SVX Belgium TG 8 23 50 SVX UK TG 235 8 BM TG 206 8 ASL 41522"
	SAYS(ALL);

	T_CASE("whatever is selected, and reading it selects nothing");
	static const struct { int slot; unsigned to; } at[] = { { 2, 235 }, { 3, 206 }, { 4, 41522 }, { 5, 3 }, { 7, 18 }, { 1, 8 }, { 1, 4711 } };
	for (size_t i = 0; i < sizeof at / sizeof at[0]; i++) {
		pick(at[i].slot, at[i].to);
		int link = engine_cur_link(R.eng);
		T_EQ(link, at[i].slot - 1); T_EQ(engine_cur_tg(R.eng), at[i].to);
		SAYS(ALL);
		T_EQ(engine_cur_link(R.eng), link); T_EQ(engine_cur_tg(R.eng), at[i].to);
		T_CHECK_MSG(!out.told[0], "a link was told: %s", out.told);
		T_CHECK_MSG(!strstr(heard, "\"type\":\"select\""), "%s", heard);
	}
	T_CASE("locked to one of them too, and it stays locked");
	ask("{\"id\":\"l\",\"cmd\":\"lock\",\"kind\":\"hard\",\"on\":true}\n");
	T_CHECK(engine_hard_locked(R.eng));
	SAYS(ALL);
	T_CHECK(engine_hard_locked(R.eng)); T_CHECK(engine_sel_locked(R.eng));
	T_CHECK_MSG(!out.told[0], "a link was told: %s", out.told);
	ask("{\"id\":\"l\",\"cmd\":\"lock\",\"kind\":\"hard\",\"on\":false}\n");

	T_CASE("the same from the keypad of a radio");
	static int16_t pcm[RATE * 2];
	memset(pcm, 0, sizeof pcm);
	for (int i = 0; i < 4; i++) sig_dtmf(pcm + RATE / 5 + i * RATE / 4, RATE / 8, "#00#"[i], -12);
	run(NULL, 100);
	rig_clear();
	heard[0] = '\0';
	rig_squelch(&R, true);
	run(pcm, RATE * 2 / PERIOD);
	rig_squelch(&R, false);
	run(NULL, 50);
	T_CHECK_MSG(!strcmp(out.digits, "#00#"), "decoded %s", out.digits);
	T_CHECK_MSG(!strcmp(out.said, ALL "|"), "said \"%s\"", out.said);
	T_EQ(out.sent, 0);
	T_CASE("and another code is what it was");
	for (int i = 0; i < 3; i++) engine_on_digit(R.eng, "#0#"[i]);
	T_CHECK_MSG(strstr(out.said, "|DE N0TEST TG "), "said \"%s\"", out.said);

	T_CASE("what the dashboard is told is what is said");
	press();
	T_CHECK_MSG(strstr(heard, ",\"text\":\"" ALL "\"}"), "%s", heard);
	T_EQ(out.keyings, 0);                  /* the announcer is not a real one: nothing was on the air */
	down();
}

static void two_of_a_kind(void)
{
	T_CASE("two links of one kind that have no name, or the same");
	rig_defaults(&R.cfg);
	MONITORS(0, "8"); MONITORS(1, "8, 9"); MONITORS(2, "8"); MONITORS(3, "10");
	link_is(SLOT_SVXLINK, 0, "one.example", "", 9);
	link_is(SLOT_SVXLINK, 1, "two.example", "", 9);
	up(true);
	SAYS("MON SVX 1 TG 8 SVX 2 TG 8 9");
	pick(2, 8);
	SAYS("MON SVX 1 TG 8 SVX 2 TG 8 9");
	down();
	link_is(SLOT_SVXLINK, 0, "one.example", "Twin", 9);
	link_is(SLOT_SVXLINK, 2, "three.example", "Twin", 9);
	link_is(SLOT_SVXLINK, 3, "four.example", "Other", 9);
	up(true);
	SAYS("MON SVX Twin 1 TG 8 SVX Twin 3 TG 8 SVX Other TG 10");
	down();
	T_CASE("one that is alone needs no number, whichever it is");
	link_is(SLOT_SVXLINK, 1, "two.example", "", 9);
	up(true);
	SAYS("MON SVX TG 8 9");
	down();
}

static void no_lists(void)
{
	T_CASE("a link that is off, or has no list, is not in it");
	rig_defaults(&R.cfg);
	MONITORS(0, ""); MONITORS(1, "8"); MONITORS(2, " , ");
	snprintf(R.cfg.brandmeister.monitor_tgs, sizeof R.cfg.brandmeister.monitor_tgs, "206, 2061");      /* as the example has it, switched off */
	R.cfg.allstar.default_node = 41522;
	link_is(SLOT_SVXLINK, 0, "one.example", "Belgium", 9);
	link_is(SLOT_SVXLINK, 2, "three.example", "UK", 235);
	link_is(SLOT_DSTAR, 0, "dstar", "DCS011", 2);
	link_is(SLOT_ECHOLINK, 0, "echolink", NULL, 0);
	link_is(SLOT_FUSION, 0, "fusion", NULL, 18);
	up(true);
	SAYS("MON NONE");                      /* neither the home of a link nor a module, a room or a station is made into a talkgroup */
	MONITORS(2, "235");
	SAYS("MON SVX UK TG 235");             /* the one that is selected has none */
	T_EQ(engine_cur_link(R.eng), 0);
	MONITORS(0, "0, 8, 8+, 008, 4294967295");
	SAYS("MON SVX Belgium TG 8 4294967295 SVX UK TG 235");
	down();

	T_CASE("a list somebody wrote for a mode without talkgroups is called what it is there");
	rig_defaults(&R.cfg);
	snprintf(R.cfg.dstar[0].monitor_tgs, sizeof R.cfg.dstar[0].monitor_tgs, "1, 3, 3, 0, 27");
	snprintf(R.cfg.dstar[1].monitor_tgs, sizeof R.cfg.dstar[1].monitor_tgs, "3");
	snprintf(R.cfg.ysf[0].monitor_tgs, sizeof R.cfg.ysf[0].monitor_tgs, "0, 18");
	link_is(SLOT_DSTAR, 0, "dstar", "DCS011", 2);
	link_is(SLOT_FUSION, 0, "fusion", "Europelink", 18);
	up(true);
	SAYS("MON DSTAR A C FUSION Europelink WORLD 18");
	down();
	link_is(SLOT_DSTAR, 0, "dstar", "DCS011", 2);
	link_is(SLOT_DSTAR, 1, "dstar2", "DCS011", 2);
	up(true);
	SAYS("MON DSTAR 1 A C DSTAR 2 C");
	down();
}

/* The lists as far as they were said: every number once and whole, every link by name, and how many are left out. */
static int told(const char *said, char (*names)[40], int *more, int cap)
{
	static char t[sizeof out.said];
	int texts = 0, at = -1, numbers = 0;
	snprintf(t, sizeof t, "%s", said);
	for (char *save, *text = strtok_r(t, "|", &save); text; text = strtok_r(NULL, "|", &save), texts++) {
		T_CHECK_MSG(strlen(text) < 180, "%zu: %s", strlen(text), text);
		T_CHECK_MSG(!strncmp(text, "MON SVX ", 8), "%s", text);
		char *in, *w = strtok_r(text, " ", &in);
		while ((w = strtok_r(NULL, " ", &in))) {
			if (!strcmp(w, "SVX")) {
				w = strtok_r(NULL, " ", &in);
				for (at = 0; w && at < cap && strcmp(names[at], w); at++) {}
				T_CHECK_MSG(w && at < cap, "which link is %s?", w ? w : "that");
				w = strtok_r(NULL, " ", &in);
				T_CHECK_MSG(w && !strcmp(w, "TG"), "%s", w ? w : "nothing behind the name");
			} else if (!strcmp(w, "and")) {
				w = strtok_r(NULL, " ", &in);
				if (at >= 0 && at < cap && w) more[at] += atoi(w);
				w = strtok_r(NULL, " ", &in);
				T_CHECK_MSG(w && !strcmp(w, "more"), "%s", w ? w : "and how many");
			} else {
				unsigned long v = strtoul(w, NULL, 10);
				T_CHECK_MSG(v >= 4000000000ul && v < 4000000064ul, "cut: %s", w);
				if (at >= 0 && at < cap) more[at]++;
				numbers++;
			}
		}
	}
	T_CHECK_MSG(texts >= 1 && texts <= 4, "%d texts", texts);
	return numbers;
}

static void long_lists(void)
{
	T_CASE("a long one: never a number cut in two, and nothing that was queued falls out");
	static char names[ENGINE_MAX_LINKS][40];
	int more[ENGINE_MAX_LINKS] = { 0 };
	rig_defaults(&R.cfg);
	for (int i = 0; i < ENGINE_MAX_LINKS; i++) {
		snprintf(names[i], sizeof names[i], "Network-%c-of-ten-links", 'A' + i);        /* as long as a name may be */
		T_EQ(strlen(names[i]), 23 - 1);
	}
	char list[256];
	size_t o = 0;
	int entries = 0;
	while (entries < 23) o += (size_t)snprintf(list + o, sizeof list - o, "%s%lu", entries ? "," : "", 4000000000ul + (unsigned)entries), entries++;
	T_EQ(strlen(list), 252);
	MONITORS(0, list);
	link_is(SLOT_SVXLINK, 0, "a.example", names[0], 9);
	up(true);
	int all = told(press(), names, more, 1);
	T_EQ(all, 23);                         /* one link alone: all of it, in more texts than one */
	T_EQ(more[0], 23);
	down();

	for (int i = 0; i < ENGINE_MAX_LINKS; i++) {
		MONITORS(i, list);
		link_is(SLOT_SVXLINK, i, "x.example", names[i], 9);
		more[i] = 0;
	}
	up(true);
	told(press(), names, more, ENGINE_MAX_LINKS);
	for (int i = 0; i < ENGINE_MAX_LINKS; i++) T_EQ(more[i], 23);       /* every link, and none of its numbers forgotten */
	T_CHECK_MSG(strstr(out.said, " and "), "%s", out.said);
	T_CASE("what the dashboard is told of a long one is all of it, too");
	char *save, *t = strtok_r(out.said, "|", &save);
	for (; t; t = strtok_r(NULL, "|", &save)) {
		char want[300];
		snprintf(want, sizeof want, ",\"text\":\"%s\"}", t);
		T_CHECK_MSG(strstr(heard, want), "not %s", want);
	}
	down();

	T_CASE("in Morse it goes through the same queue to the transmitter, one after the other");
	for (int i = 0; i < 3; i++) link_is(SLOT_SVXLINK, i, "x.example", names[i], 9);
	MONITORS(0, "8"); MONITORS(1, "23"); MONITORS(2, list);
	up(false);
	t_log_reset();
	press();
	int texts = 0, ms = 0;
	for (char *at = heard, *end; (at = strstr(at, "\"text\":\"MON ")) && (end = strchr(at + 8, '"')); at = end + 1, texts++) {
		*end = '\0';
		ms += announce_cw_samples(at + 8, ANNOUNCE_WPM) / (RATE / 1000);
	}
	T_CHECK_MSG(texts == 2, "%d texts", texts);         /* that many at most: each is a minute or two on the air */
	T_EQ(t_log_count("queue full"), 0);
	int silent = 0;
	for (int i = 0; i < 60 * 50 * 20 && silent < 100; i++) { rig_period(&R, NULL); silent = out.keyed ? 0 : silent + 1; }
	T_CHECK_MSG(out.keyed_ms > ms && out.keyed_ms < ms + texts * 1500, "on the air for %d ms, %d of it texts", out.keyed_ms, ms);
	T_CHECK(!out.keyed);
	T_EQ(out.sent, 0);                     /* and none of it to a link */
	down();

	T_CASE("more links than go into two: none is left out for it");
	for (int i = 0; i < ENGINE_MAX_LINKS; i++) { MONITORS(i, list); link_is(SLOT_SVXLINK, i, "x.example", names[i], 9); }
	up(false);
	press();
	texts = 0;
	for (const char *at = heard; (at = strstr(at, "\"text\":\"MON ")); at++) texts++;
	T_CHECK_MSG(texts > 2 && texts <= 4, "%d texts", texts);
	for (int i = 0; i < ENGINE_MAX_LINKS; i++) T_CHECK_MSG(strstr(heard, names[i]), "%s is not in it", names[i]);
	down();
}

static void spoken(void)
{
	T_CASE("how it is read out");
	int16_t *pcm = NULL;
	int len = 0;
	char word[250], want[1900];
	announce_voice_config("/bin/false", NULL);      /* no voice here: what it was given to say is in the log */
	static const char *const say[][2] = {
		{ "MON NONE", "synthesize \"monitoring, none\"" },
		{ "MON SVX Belgium TG 8 235 BM TG 206 ASL 41522",
		  "synthesize \"monitoring, svxlink, Belgium, talk group, 8, 235, brandmeister, talk group, 206, allstar, 41522\"" },
		{ "MON SVX Twin 2 TG 8 and 12 more", "synthesize \"monitoring, svxlink, Twin, 2, talk group, 8, and, 12, more\"" },
		{ "MON DSTAR A C FUSION WORLD 18", "synthesize \"monitoring, D star, Alpha, Charlie, fusion, world, 18\"" },
		{ "DSTAR C", "synthesize \"D star, Charlie\"" },                /* a module, not "connected" */
		{ "N0TEST TG 8 C", "talk group, 8, connected\"" },              /* and there it still is */
		{ "DSTAR CONNECTED", "synthesize \"D star, connected\"" },
	};
	for (size_t i = 0; i < sizeof say / sizeof say[0]; i++) {
		t_log_reset();
		T_EQ(announce_render_voice(say[i][0], &pcm, &len), -1);
		T_CHECK_MSG(t_log_count(say[i][1]) == 1, "%s: not %s", say[i][0], say[i][1]);
		if (t_log_count(say[i][1]) != 1) t_log_dump();
	}
	T_CASE("also when every letter of it has to be spelled");
	memset(word, 'N', 170);
	word[170] = '\0';
	snprintf(want, sizeof want, "#!/bin/sh\nprintf '%%s' \"$1\" >\"%s/spoken\"\nexit 1\n", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	char path[300], cmd[340];
	snprintf(path, sizeof path, "%s/say.sh", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	FILE *f = fopen(path, "w");
	if (f) { fputs(want, f); fclose(f); }
	snprintf(cmd, sizeof cmd, "/bin/sh %.250s {text}", path);
	announce_voice_config(cmd, NULL);
	T_EQ(announce_render_voice(word, &pcm, &len), -1);
	snprintf(path, sizeof path, "%s/spoken", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	f = fopen(path, "r");
	size_t got = f ? fread(want, 1, sizeof want - 1, f) : 0;
	if (f) fclose(f);
	want[got] = '\0';
	int letters = 0;
	for (const char *p = want; (p = strstr(p, "November")); p++) letters++;
	T_EQ(letters, 170);
	announce_voice_config("", NULL);
}

int main(void)
{
	every_link();
	two_of_a_kind();
	no_lists();
	long_lists();
	spoken();
	return t_done("monitors");
}
