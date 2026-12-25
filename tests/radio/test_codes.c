/* test_codes.c — the feature codes #<code>#: #1# mutes the current talkgroup and takes it back, #6# is nobody's, the others are
 * what they were. With the template, and with the lines a unit has that was set up with the one before, which had #1# for the
 * input level and #6# for the mute. The digits are put in where the audio thread leaves them, and once as tones into the sound
 * card's stand-in; nothing is sent or keyed anywhere. Real config.c, command.c, engine.c, control.c and audio.c on rig.c.
 *
 * On a source tree from before this the checks fail, not the compiler (make codes-red). */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "opus_codec.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define PORT 18947
#define SEC  RATE

static rig_t      R;
static control_t *ctl;
static int        fd = -1;
static char       heard[1 << 18];
static uint8_t    frame[400];           /* 20 ms of somebody on a link */
static int        frame_len;
static int16_t   *voice;
static int        n_voice;
static char       dir[240];             /* of the unit that is up: <dir>/mutelock */

/* As the template had them until this, comments and all; and what it has now. */
#define OTHERS \
	"code.0         = manual_id               # #0#  speak callsign + current TG\n" \
	"code.2         = parrot                  # #2#  toggle local echo (record over, replay it)\n" \
	"code.3         = announce_version        # #3#  speak chip model + firmware\n" \
	"code.4         = speak_ip                # #4#  speak local IP\n" \
	"code.5         = lock_hard               # #5#  HARD lock current/last TG (exclusive:\n" \
	"                                         #      ignore all other traffic until unlocked)\n" \
	"code.00        = announce_monitor_list   # #00# speak the monitored-TG list\n"
#define BEFORE "[dtmf]\nenabled = true\ncode.1         = tune_input              # #1#  input level auto-tune (key up, talk)\n" OTHERS \
	"code.6         = mute                    # #6#  mute current/last TG (auto-follow won't\n" \
	"                                         #      switch to it until unmuted)\n"
#define NOW    "[dtmf]\nenabled = true\ncode.1 = mute\n" OTHERS

/* ---- two reflectors and BrandMeister, which all have a talkgroup 8, EchoLink and Fusion: slots 1 to 5 ---- */
enum { ONE, TWO, BM, EL, YSF, N };
static engine_link_t L[N];

static void start(void)
{
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	rig_idle(&R, 400);
	rig_clear();
	heard[0] = '\0';
}
static void up(const char *codes)
{
	static int units;
	static char conf[4096];
	/* and an alias of before, as a unit may still have it: read by nothing, the aliases of the links are retired */
	snprintf(conf, sizeof conf, "%s[echolink]\nalias = 61 ON0TST-R Station\n", codes);
	rig_audio_conf = conf;                 /* it goes between two sections */
	rig_defaults(&R.cfg);
	rig_audio_conf = "";
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	snprintf(R.cfg.reflector[0].monitor_tgs, sizeof R.cfg.reflector[0].monitor_tgs, "8, 9990");
	snprintf(dir, sizeof dir, "%s/codes%d.%d", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".", (int)getpid(), units++);
	if (mkdir(dir, 0700) != 0) { perror(dir); exit(2); }
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%s/pki", dir);
	L[ONE] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = (reflector_t *)&rig_who[1], .default_tg = 9, .name = "one.example", .label = "" };
	L[TWO] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = (reflector_t *)&rig_who[2], .default_tg = 235, .name = "two.example", .label = "", .index = 1 };
	L[BM]  = (engine_link_t){ .type = SLOT_BRANDMEISTER, .bm = (brandmeister_t *)&rig_who[3], .default_tg = 91, .name = "brandmeister", .label = "" };
	L[EL]  = (engine_link_t){ .type = SLOT_ECHOLINK, .echolink = (echolink_t *)&rig_who[4], .name = "echolink", .label = "" };
	L[YSF] = (engine_link_t){ .type = SLOT_FUSION, .ysf = (ysf_t *)&rig_who[5], .default_tg = 10, .name = "fusion", .label = "" };
	rig_links = L;
	rig_n_links = N;
	start();
}
static void down(void)
{
	close(fd);
	control_free(ctl);
	rig_stop(&R);
	rig_links = NULL;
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

/* ---- what the operator does, and others ---- */
static void dial(const char *digits)             /* an over with nothing but that in it */
{
	rig_squelch(&R, true);
	run(NULL, 5);
	for (; *digits; digits++) { engine_on_digit(R.eng, *digits); run(NULL, 8); }
	rig_squelch(&R, false);
	run(NULL, 25);
}
static void talk(void)                           /* an over with a voice in it */
{
	rig_squelch(&R, true);
	run(voice, n_voice / PERIOD);
	rig_squelch(&R, false);
	run(NULL, 50);
}
static void pick(int slot, uint32_t tg)
{
	command_action_t a = { .type = CMD_SELECT_TG, .slot = slot, .tg = tg };
	T_CHECK(engine_api_command(R.eng, &a, "api"));
	run(NULL, 5);
}
uint32_t reflector_selected_tg(const reflector_t *r);      /* rig.c's; an old reflector.h has none */
/* Somebody talks there. A reflector says so of every talkgroup we monitor, and gives the audio of the selected one only. */
static void talks(int link, uint32_t tg, int ms)
{
	engine_on_net_talker(R.eng, link, tg);
	for (int t = 0; t < ms; t += 20) {
		if (link > TWO || reflector_selected_tg(L[link].refl) == tg) engine_on_net_audio(R.eng, frame, frame_len, link);
		run(NULL, 1);
	}
}
static void fresh(void) { heard[0] = '\0'; rig_clear(); }

/* ---- what is so ---- */
static const char *does(const config_t *c, const char *code)
{
	for (int i = 0; i < c->dtmf.n_codes; i++)
		if (!strcmp(c->dtmf.codes[i].code, code)) return c->dtmf.codes[i].action;
	return "";
}
static bool muted(int link, uint32_t tg)
{
	int l[16]; uint32_t t[16];
	for (int i = 0, n = engine_muted_list(R.eng, l, t, 16); i < n; i++) if (l[i] == link && t[i] == tg) return true;
	return false;
}
static int n_muted(void) { int l[16]; uint32_t t[16]; return engine_muted_list(R.eng, l, t, 16); }
static bool kept(const char *line)               /* is it in the file for the next start? */
{
	char p[340], s[2000];
	snprintf(p, sizeof p, "%s/mutelock", dir);
	FILE *f = fopen(p, "r");
	if (!f) return false;
	s[fread(s, 1, sizeof s - 1, f)] = '\0';
	fclose(f);
	return strstr(s, line) != NULL;
}
static bool heard_now(int link, uint32_t tg)     /* does somebody who talks there come out of the loudspeaker? */
{
	run(NULL, 100);
	rig_clear();
	talks(link, tg, 600);
	bool yes = out.keyed_ms > 300 && out.tx_samples > 0;
	run(NULL, 100);
	return yes;
}
#define ON(link, tg) T_CHECK_MSG(engine_cur_link(R.eng) == (link) && engine_cur_tg(R.eng) == (tg), "on link %d, talkgroup %u", \
	engine_cur_link(R.eng), engine_cur_tg(R.eng))
#define SAID(what) T_CHECK_MSG(!strcmp(out.said, what "|"), "said \"%s\"", out.said)
#define INVALID "invalid command"              /* "?" in Morse */
#define TOLD(what) T_CHECK_MSG(!strcmp(out.told, what), "told \"%s\"", out.told)
#define EVENT(what) T_CHECK_MSG(strstr(heard, what) != NULL, "%s", heard)

/* ---- which code does what ---- */
static void the_table(void)
{
	static const char *const REST[][2] = { { "0", "manual_id" }, { "2", "parrot" }, { "3", "announce_version" }, { "4", "speak_ip" },
		{ "5", "lock_hard" }, { "00", "announce_monitor_list" } };
	config_t *c = malloc(sizeof *c);

	for (int k = 0; k < 2; k++) {
		T_CASE(k ? "a unit that was set up with the template before this" : "the template");
		if (k) { rig_audio_conf = BEFORE; rig_defaults(c); rig_audio_conf = ""; }
		else   { config_defaults(c); T_EQ(config_load(c, "../../config/smartspotd.conf.example"), 0); }
		T_CHECK_MSG(!strcmp(does(c, "1"), "mute"), "#1# is \"%s\"", does(c, "1"));
		T_CHECK_MSG(!*does(c, "6"), "#6# is \"%s\"", does(c, "6"));
		for (size_t i = 0; i < sizeof REST / sizeof REST[0]; i++)
			T_CHECK_MSG(!strcmp(does(c, REST[i][0]), REST[i][1]), "#%s# is \"%s\"", REST[i][0], does(c, REST[i][0]));
		T_EQ(c->dtmf.n_codes, 7);
	}

	T_CASE("what somebody wrote there of their own stays, and both have another code");
	rig_audio_conf = "[dtmf]\ncode.1 = parrot\ncode.6 = speak_ip\ncode.9 = tune_input\ncode.66 = mute\ncode.11 = tune_input\n";
	rig_defaults(c);
	rig_audio_conf = "";
	static const char *const OWN[][2] = { { "1", "parrot" }, { "6", "speak_ip" }, { "9", "tune_input" }, { "66", "mute" }, { "11", "tune_input" } };
	for (int i = 0; i < 5; i++) T_CHECK_MSG(!strcmp(does(c, OWN[i][0]), OWN[i][1]), "#%s# is \"%s\"", OWN[i][0], does(c, OWN[i][0]));
	T_EQ(c->dtmf.n_codes, 5);

	T_CASE("nobody has a code who wrote none down");
	rig_defaults(c);
	T_EQ(c->dtmf.n_codes, 0);
	free(c);

	T_CASE("the journal says it once, however often the file is read");
	T_EQ(t_log_count("code.1 = tune_input is of an older template"), 1);
	T_EQ(t_log_count("code.6 = mute is of an older template"), 1);
}

/* ---- #1# ---- */
static void mutes(const char *codes)
{
	T_CASE("#1# mutes the talkgroup one is on, on the network one is on");
	up(codes);
	pick(1, 8);
	fresh();
	dial("#1#");
	SAID("MUTE 8");
	T_CHECK(n_muted() == 1 && muted(ONE, 8));
	ON(ONE, 8);                                      /* and one stays there */
	TOLD("");
	EVENT("\"type\":\"lock\"");
	EVENT("\"kind\":\"mute\",\"on\":true,\"slot\":1,\"target\":8");
	T_CHECK(kept("mute one.example 8\n"));
	heard[0] = '\0';
	control_push_state(ctl);
	run(NULL, 3);
	EVENT("\"muted\":[{\"slot\":1,\"target\":8}]");
	EVENT("{\"code\":\"1\",\"action\":\"mute\"}");        /* the table of the DTMF page */
	T_CHECK_MSG(!strstr(heard, "\"code\":\"6\""), "%s", strstr(heard, "\"code\":\"6\""));

	T_CASE("it does not play, the same number elsewhere does");
	T_CHECK(!heard_now(ONE, 8));
	run(NULL, 600);                                  /* until nothing is held */
	T_CHECK(heard_now(BM, 8));
	run(NULL, 600);
	T_CHECK(!heard_now(ONE, 8));                     /* and is not followed either */
	ON(BM, 91);
	T_CHECK(heard_now(TWO, 8));
	run(NULL, 600);

	T_CASE("what one says oneself goes out as ever: no level is measured, nothing is kept back");
	pick(1, 8);
	fresh();
	talk();
	T_CHECK_MSG(out.sent > n_voice / PERIOD / 2 && out.links == 1 << 0, "%d frames, to the links %d", out.sent, out.links);

	T_CASE("a second #1# takes it back");
	fresh();
	dial("#1#");
	SAID("UNMUTE 8");
	T_EQ(n_muted(), 0);
	ON(ONE, 8);
	TOLD("");
	EVENT("\"kind\":\"mute\",\"on\":false,\"slot\":1,\"target\":8");
	T_CHECK(!kept("mute"));
	T_CHECK(heard_now(ONE, 8));
	down();
}

static void whose(void)
{
	T_CASE("nothing is selected: it is the talkgroup that was followed, and it can be taken back there");
	up(BEFORE);
	talks(BM, 3100, 1000);
	run(NULL, 100);
	ON(BM, 3100);
	fresh();
	dial("#1#");
	SAID("MUTE 3100");
	T_CHECK(n_muted() == 1 && muted(BM, 3100));
	run(NULL, 1200);                                 /* home again, on its own network */
	ON(BM, 91);
	T_CHECK(!heard_now(BM, 3100));
	ON(BM, 91);
	pick(3, 3100);
	fresh();
	dial("#1#");
	SAID("UNMUTE 3100");
	T_EQ(n_muted(), 0);
	down();

	T_CASE("a network that gives the audio of many talkgroups at once: only the muted one is silent");
	up(BEFORE);
	pick(3, 3100);
	dial("#1#");
	run(NULL, 600);
	ON(BM, 91);
	T_CHECK(!heard_now(BM, 3100));
	ON(BM, 91);
	T_CHECK(heard_now(BM, 91));
	T_CHECK(!heard_now(BM, 3100));
	T_CHECK(heard_now(BM, 206));
	run(NULL, 600);
	pick(5, 18);
	dial("#1#");
	run(NULL, 600);
	ON(YSF, 10);
	T_CHECK(!heard_now(YSF, 18));
	T_CHECK(heard_now(YSF, 10));
	T_CHECK(heard_now(YSF, 11));
	T_CHECK(n_muted() == 2 && muted(BM, 3100) && muted(YSF, 18));
	down();

	T_CASE("EchoLink: the station is known by the number it was selected with here, and by its node number there");
	up(BEFORE);
	fresh();
	dial("*461#");
	run(NULL, 100);
	SAID("ECHOLINK 61");                   /* node 61, also where an alias had that code before */
	T_CHECK(heard_now(EL, 357361));
	ON(EL, 61);
	dial("#1#");
	T_CHECK(n_muted() == 1 && muted(EL, 61));
	T_CHECK(!heard_now(EL, 357361));
	ON(EL, 61);
	dial("#1#");
	T_EQ(n_muted(), 0);
	T_CHECK(heard_now(EL, 357361));
	down();

	T_CASE("a lock stays what it is");
	up(BEFORE);
	pick(2, 8);
	dial("*0#");
	T_CHECK(engine_sel_locked(R.eng));
	fresh();
	dial("#1#");
	T_CHECK(n_muted() == 1 && muted(TWO, 8) && engine_sel_locked(R.eng) && !engine_hard_locked(R.eng));
	dial("#1#");
	T_CHECK(n_muted() == 0 && engine_sel_locked(R.eng));
	ON(TWO, 8);
	down();

	T_CASE("parked: there is nothing to mute");
	up(BEFORE);
	dial("*#");
	ON(ONE, 0);
	fresh();
	dial("#1#");
	SAID(INVALID);
	T_EQ(n_muted(), 0);
	TOLD("");
	down();

	T_CASE("it is still so after a start");
	up(BEFORE);
	pick(1, 8);
	dial("#1#");
	T_CHECK(muted(ONE, 8));
	down();
	rig_links = L;
	start();
	T_CHECK(n_muted() == 1 && muted(ONE, 8));
	pick(1, 8);
	dial("#1#");
	T_EQ(n_muted(), 0);
	down();
}

/* ---- #6# ---- */
static void nobody(void)
{
	static const char *const CODE[] = { "#6#", "#61#", "#68#", "#62061#", "#06#" };
	static const char *const HOW[] = { "at home", "held", "locked", "locked alone", "parked", "muted" };
	for (int how = 0; how < 6; how++) {
		char what[100];
		snprintf(what, sizeof what, "#6# does nothing: %s", HOW[how]);
		T_CASE(what);
		for (size_t k = 0; k < sizeof CODE / sizeof CODE[0]; k++) {
			up(BEFORE);
			if (how && how < 4) pick(3, 8);
			if (how == 2) dial("*0#");
			if (how == 3) dial("#5#");
			if (how == 4) dial("*#");
			if (how == 5) { pick(1, 8); dial("#1#"); }
			int link = engine_cur_link(R.eng), n = n_muted();
			uint32_t tg = engine_cur_tg(R.eng);
			bool soft = engine_sel_locked(R.eng), hard = engine_hard_locked(R.eng), held = engine_follow_active(R.eng);
			fresh();
			dial(CODE[k]);
			SAID(INVALID);
			TOLD("");
			ON(link, tg);
			T_CHECK(engine_sel_locked(R.eng) == soft && engine_hard_locked(R.eng) == hard && engine_follow_active(R.eng) == held);
			T_EQ(n_muted(), n);
			T_CHECK_MSG(!strstr(heard, "\"type\":\"lock\"") && !strstr(heard, "\"type\":\"select\"") && !strstr(heard, "\"type\":\"follow\""), "%s", heard);
			if (how != 4) {
				fresh();
				talk();                  /* what is said next is said to whom it was before */
				T_CHECK_MSG(out.sent > n_voice / PERIOD / 2 && out.links == 1 << (link == BM ? 1 : 0), "%d frames, to the links %d", out.sent, out.links);
			}
			down();
		}
	}

	T_CASE("... as any other code nobody has a line for");
	char said[2][100];
	int back[2];
	for (int k = 0; k < 2; k++) {
		up(BEFORE);
		uint64_t t = rig_now;
		pick(3, 8);
		fresh();
		dial(k ? "#7#" : "#6#");
		snprintf(said[k], sizeof said[k], "%.99s", out.said);
		for (back[k] = 0; back[k] < 2000 && engine_follow_active(R.eng); back[k]++) run(NULL, 1);
		T_CHECK_MSG(rig_now - t >= 10000 && rig_now - t < 10100, "held for %d ms", (int)(rig_now - t));
		down();
	}
	T_CHECK(!strcmp(said[0], said[1]) && back[0] == back[1]);
}

/* ---- the others ---- */
static void the_others(const char *codes)
{
	T_CASE("the other codes do what they did");
	up(codes);
	pick(1, 8);
	fresh(); dial("#0#");  SAID("DE N0TEST TG 8");
	fresh(); dial("#3#");  SAID("VER UNKNOWN");
	fresh(); dial("#00#"); SAID("MON SVX 1 TG 8 9990");
	fresh(); dial("#4#");  T_CHECK_MSG(!strncmp(out.said, "IP ", 3) || !strcmp(out.said, "NO IP|"), "said \"%s\"", out.said);
	fresh(); dial("#2#");  T_CHECK_MSG(!strncmp(out.said, "~parrot on", 10), "said \"%s\"", out.said);
	fresh(); dial("#2#");  SAID("~parrot off");
	ON(ONE, 8);
	T_EQ(n_muted(), 0);
	fresh(); dial("#5#");  SAID("exclusive lock 8");
	T_CHECK(engine_hard_locked(R.eng));
	T_CHECK(kept("lock one.example 8\n"));
	fresh(); dial("#5#");  SAID("exclusive unlock 8");
	T_CHECK(!engine_hard_locked(R.eng));
	fresh(); dial("*38#"); ON(BM, 8);
	fresh(); dial("*0#");  SAID("LOCK 8");
	fresh(); dial("**#");  SAID("N0TEST TG 8 C");
	down();

	T_CASE("the auto-tune is where somebody puts it, and where the dashboard asks for it");
	up("[dtmf]\ncode.9 = tune_input\n");
	fresh();
	dial("#9#");
	T_CHECK_MSG(!strncmp(out.said, "~tune armed", 11), "said \"%s\"", out.said);
	down();
	up(codes);
	fresh();
	T_CHECK(engine_api_feature(R.eng, "tune"));
	run(NULL, 5);
	T_CHECK_MSG(!strncmp(out.said, "~tune armed", 11), "said \"%s\"", out.said);
	down();
}

/* ---- from the air ---- */
static void tones(void)
{
	static int16_t buf[SEC * 4];
	for (int code = 1; code <= 6; code += 5)
		for (int gate = 0; gate < 2; gate++) {
			char what[100], seq[4] = { '#', (char)('0' + code), '#', 0 };
			snprintf(what, sizeof what, "%s as tones, %s the voice gate and the one level", seq, gate ? "with" : "without");
			T_CASE(what);
			R.gate = R.norm = gate;
			up(BEFORE);
			pick(1, 8);
			memset(buf, 0, sizeof buf);
			int at = SEC / 10;
			for (const char *d = seq; *d; d++) { sig_dtmf(buf + at, SEC / 10, *d, -12); at += SEC / 6; }
			sig_noise(buf, at + SEC / 2, -60);
			fresh();
			rig_squelch(&R, true);
			run(buf, (at + SEC / 2) / PERIOD);
			rig_squelch(&R, false);
			run(NULL, 50);
			T_CHECK_MSG(!strcmp(out.digits, seq), "decoded \"%s\"", out.digits);
			T_CHECK_MSG(out.sent == 0, "%d frames of it went to a network", out.sent);
			if (code == 1) SAID("MUTE 8"); else SAID(INVALID);
			T_EQ(n_muted(), code == 1);
			TOLD("");
			fresh();
			talk();
			T_CHECK_MSG(out.sent > n_voice / PERIOD / 2, "%d frames of the next over", out.sent);
			down();
			R.gate = R.norm = false;
		}
}

/* ---- the internal parrot: #2# and the Radio page are one switch (test_radio.c), and the dashboard hears of either ---- */
static void parrot_told(void)
{
	T_CASE("#2# arms the internal parrot: the dashboard is told so, and has it in the state");
	up(NOW);
	fresh();
	dial("#2#");
	T_CHECK_MSG(strstr(out.said, "parrot on"), "said \"%s\"", out.said);
	EVENT("{\"type\":\"parrot\",\"ts\":");
	EVENT("\"armed\":true}");
	heard[0] = '\0';
	control_push_state(ctl);
	run(NULL, 3);
	EVENT("\"parrot\":true");
	T_CASE("... and that #2# disarms it again");
	run(NULL, 300);
	fresh();
	dial("#2#");
	EVENT("\"armed\":false}");
	heard[0] = '\0';
	control_push_state(ctl);
	run(NULL, 3);
	EVENT("\"parrot\":false");
	down();
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	static int16_t pcm[PERIOD];
	sig_tone(pcm, PERIOD, 1000, -12);
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	frame_len = opus_chan_encode(enc, pcm, PERIOD, frame, sizeof frame);
	if (frame_len <= 0) return 2;
	opus_chan_free(enc);
	n_voice = sig_wav("cmu_us_bdl_arctic_a0005.wav", &voice) / PERIOD * PERIOD;

	the_table();
	mutes(BEFORE);
	mutes(NOW);
	whose();
	nobody();
	the_others(BEFORE);
	the_others(NOW);
	tones();
	parrot_told();
	return t_done("codes");
}
