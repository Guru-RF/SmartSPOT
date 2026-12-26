/* test_parrot.c — who arms the internal parrot, which plays the next over back ON THE AIR. Three ways lead into this
 * program, and each has its own word on it:
 *
 *   at the radio      #2#, or another code the owner gave it: arms and disarms, and says so on the air
 *   the Radio page    a socket that only root opens (radioctl.c). The setup service asks there for who is signed in, and
 *                     arms for them on the unit's own network only (portal.py; image/tests/test_radio.py has that part)
 *   the control port  what every open dashboard talks to, wherever it is, with no sign-in of its own for what is asked
 *                     every day (control.c): it tells whether the parrot is armed, and neither arms nor disarms it
 *
 * Real control.c, radioctl.c, command.c, engine.c and audio.c on rig.c, all three at the same engine; nothing is keyed or
 * sent anywhere. On the source from just before this the checks fail, not the compiler (make parrot-red). */
#include "t.h"
#include "rig.h"
#include "control.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <sys/socket.h>

#include "page.h"

#define PORT 18953

enum { LINE, PAGE, WAYS };                       /* the two forms a request to the control port has: a line, and a page's WebSocket */
static const char *const WAY[] = { "by a line", "by a page's WebSocket" };
static control_t *ctl;
static int        port[WAYS];
static char       heard[1 << 18];                /* what both were told since fresh(), one behind the other */
static int16_t   *voice;
static int        n_voice;

/* One turn of main.c's loop after another, 20 ms each, with the Radio page's socket and the control port in it. */
static void run(const int16_t *pcm, int turns)
{
	for (int i = 0; i < turns; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(ctl);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) {
			control_on_client_readable(ctl, fds[j]);
			if (want[j]) control_on_client_writable(ctl, fds[j]);
		}
		turn(pcm ? pcm + i * PERIOD : NULL);
		control_tick(ctl, rig_now);
		for (int w = 0; w < WAYS; w++) {
			size_t l = strlen(heard);
			if (l > sizeof heard / 2) { memmove(heard, heard + l - sizeof heard / 4, sizeof heard / 4 + 1); l = strlen(heard); }
			ssize_t g = read(port[w], heard + l, sizeof heard - 1 - l);
			for (ssize_t b = 0; b < g; b++) if (!heard[l + (size_t)b]) heard[l + (size_t)b] = ' ';     /* the head of a frame, or sound */
			heard[l + (size_t)(g > 0 ? g : 0)] = '\0';
		}
	}
}
static void fresh(void) { heard[0] = '\0'; rig_clear(); }
static void quiet(void)                          /* until whatever was said or played back is over */
{
	for (int t = 0; t < 60000 && !engine_quiet(R.eng); t += 20) run(NULL, 1);
	T_CHECK(engine_quiet(R.eng));
}

/* Asked on the control port, the fields as they are: its answer ("ok":...), or "" when there was none. */
static const char *asked(int way, const char *fields)
{
	static int n;
	static char got[600];
	char m[500], want[40];
	snprintf(want, sizeof want, "{\"id\":\"q%d\",\"ok\":", ++n);
	int len = snprintf(m, sizeof m, "{\"id\":\"q%d\",%s}\n", n, fields);
	if (way == PAGE) {                       /* one text message, masked with nothing */
		uint8_t f[520] = { 0x81, 0x80 | 126, (uint8_t)((len - 1) >> 8), (uint8_t)(len - 1) };
		memcpy(f + 8, m, (size_t)len - 1);
		T_CHECK(write(port[way], f, (size_t)len + 7) == len + 7);
	} else
		T_CHECK(write(port[way], m, (size_t)len) == len);
	got[0] = '\0';
	for (int i = 0; i < 100 && !got[0]; i++) {
		run(NULL, 1);
		const char *at = strstr(heard, want);
		if (at) snprintf(got, sizeof got, "%.*s", (int)(sizeof got - 1), at + strlen(want) - 5);
		else if (i > 10) t_msleep(1);
	}
	return got;
}
#define YES(way, fields) T_CHECK_MSG(!strncmp(asked(way, fields), "\"ok\":true", 9), "%s, %s", WAY[way], fields)
#define REFUSED(way, fields, why) do { const char *a_ = asked(way, fields); \
	T_CHECK_MSG(!strncmp(a_, "\"ok\":false,\"error\":\"" why "\"", strlen("\"ok\":false,\"error\":\"" why "\"")), "%s, %s: %.200s", WAY[way], fields, a_); } while (0)
#define ARMED(is) T_CHECK_MSG(engine_parrot_armed(R.eng) == (is), "armed: %d", engine_parrot_armed(R.eng))
#define TOLD(what) T_CHECK_MSG(strstr(heard, what) != NULL, "not told %s", what)
#define SILENT() T_CHECK_MSG(out.keyings == 0 && !out.keyed && !out.said[0], "keyed %d times, said \"%s\"", out.keyings, out.said)

static int dashboard(bool page)
{
	static const char hello[] = "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
		"Sec-WebSocket-Key: c21hcnRzcG90LXBhcnJvdA==\r\nSec-WebSocket-Version: 13\r\n\r\n";
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	int fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	if (page) T_CHECK(write(fd, hello, sizeof hello - 1) == (ssize_t)sizeof hello - 1);
	return fd;
}
static void begin(void)
{
	card(TI, 6);
	rig_audio_conf = "[dtmf]\nenabled = true\ncode.0 = manual_id\ncode.2 = parrot\ncode.7 = parrot\n";
	up(CODEC_TI3204, true);
	rig_audio_conf = "";
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	control_set_radio(ctl, R.mgr);                   /* somebody can talk from there, too */
	radioctl_set_control(C, ctl);
	for (int w = 0; w < WAYS; w++) port[w] = dashboard(w == PAGE);
	run(NULL, 20);
	TOLD("\"type\":\"hello\"");
	quiet();
	fresh();
}
static void end(void)
{
	for (int w = 0; w < WAYS; w++) close(port[w]);
	radioctl_set_control(C, NULL);
	control_free(ctl);
	down();
}

static void dial(const char *digits)             /* an over with nothing but that in it */
{
	rig_squelch(&R, true);
	run(NULL, 5);
	for (; *digits; digits++) { engine_on_digit(R.eng, *digits); run(NULL, 8); }
	rig_squelch(&R, false);
	run(NULL, 25);
	quiet();
}
static void over(void)                           /* somebody at the radio says something */
{
	rig_squelch(&R, true);
	run(voice, n_voice / PERIOD);
	rig_squelch(&R, false);
	run(NULL, 50);
}
static void is_to_be(bool on)                    /* as the Radio page does it, when it is not so */
{
	quiet();
	engine_parrot_arm(R.eng, on);
	run(NULL, 2);
	ARMED(on);
	fresh();
}

/* ---- what the control port has under "feature": announcements, the auto-tune, and no more ---- */
static void features(void)
{
	static const char *const HAS_NOT[] = { "parrot", "tune_input", "lock_hard", "mute", "reboot", "" };
	static const struct { const char *action, *says; } HAS[] = { { "manual_id", "DE N0TEST TG " }, { "speak_ip", "" }, { "announce_version", "VER " },
		{ "announce_monitor_list", "MON " }, { "tune", "~tune armed" } };
	char f[100];
	for (int w = 0; w < WAYS; w++) {
		begin();
		T_CASE("what it has not is refused, says nothing and does nothing");
		for (size_t i = 0; i < sizeof HAS_NOT / sizeof HAS_NOT[0]; i++) {
			is_to_be(false);
			snprintf(f, sizeof f, "\"cmd\":\"feature\",\"action\":\"%s\"", HAS_NOT[i]);
			REFUSED(w, f, "unknown action");
			run(NULL, 100);
			ARMED(false);
			SILENT();
			T_CHECK_MSG(!engine_sel_locked(R.eng) && !engine_hard_locked(R.eng) && !strstr(heard, "\"type\":\"lock\"") && !strstr(heard, "\"type\":\"parrot\""), "%s: %.300s", f, heard);
		}
		T_CASE("the exclusive lock, which takes the same way into the engine, is still there");
		for (int on = 1; on >= 0; on--) {
			YES(w, "\"cmd\":\"lock\",\"kind\":\"hard\"");
			T_CHECK(engine_hard_locked(R.eng) == on);
			quiet();
		}
		T_CASE("what it has is taken, and is what it was");
		for (size_t i = 0; i < sizeof HAS / sizeof HAS[0]; i++) {
			fresh();
			snprintf(f, sizeof f, "\"cmd\":\"feature\",\"action\":\"%s\"", HAS[i].action);
			YES(w, f);
			run(NULL, 5);
			T_CHECK_MSG(out.said[0] && !strncmp(out.said, HAS[i].says, strlen(HAS[i].says)), "%s said \"%s\"", HAS[i].action, out.said);
			ARMED(false);
			if (i + 1 < sizeof HAS / sizeof HAS[0]) quiet();     /* the auto-tune, the last one, waits for a voice: this rig has no mixer for what it does then */
		}
		end();
	}
}

/* ---- whatever is asked there, the parrot stays as it is ---- */
static const char *const CMD[] = { "feature", "get_state", "level", "meter", "listen", "heard", "select", "park", "status", "lock", "mute", "module", "service",
	"reconnect", "reset_cert", "set_aliases", "set_echolink_aliases", "get_config", "set_config", "remote", "ptt", "parrot", "parrot on", "parrot off" };
#define N_CMD (sizeof CMD / sizeof CMD[0])

/* Is every command that control.c knows in that list? One that comes later has to be asked here as well. */
static void every_command(void)
{
	FILE *f = fopen("../../src/control.c", "r");
	char l[1000];
	int found = 0;
	T_CASE("every command of the control port is asked here");
	while (f && fgets(l, sizeof l, f))
		for (const char *c = l; (c = strstr(c, "strcmp(cmd, \"")) != NULL; found++) {
			c += strlen("strcmp(cmd, \"");
			size_t n = strcspn(c, "\""), i = 0;
			while (i < N_CMD && (strlen(CMD[i]) != n || strncmp(CMD[i], c, n))) i++;
			T_CHECK_MSG(i < N_CMD, "\"%.*s\" is not", (int)n, c);
		}
	if (f) fclose(f);
	T_CHECK_MSG(found >= 19, "%d commands found in control.c", found);
}

static void nothing_moves_it(void)
{
	begin();
	for (int in = 0; in < 2; in++)
		for (int on = 0; on < 2; on++)
			for (int w = 0; w < WAYS; w++) {
				char what[120];
				snprintf(what, sizeof what, "%s, %s: the parrot is %s and stays so", WAY[w], in ? "with the hotspot's own login" : "as everybody", on ? "armed" : "off");
				T_CASE(what);
				if (in) YES(w, "\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"");
				for (size_t i = 0; i < N_CMD; i++) {
					char f[200];
					is_to_be(on);
					/* each with the parrot for what it may take, and the other way round than it is */
					snprintf(f, sizeof f, "\"cmd\":\"%s\",\"action\":\"parrot\",\"kind\":\"parrot\",\"on\":%s,\"section\":\"dtmf\",\"key\":\"code.2\",\"value\":\"parrot\"", CMD[i], on ? "false" : "true");
					const char *a = asked(w, f);
					T_CHECK_MSG(a[0] || !strcmp(CMD[i], "heard"), "%s: no answer", CMD[i]);
					run(NULL, 5);
					T_CHECK_MSG(engine_parrot_armed(R.eng) == on && !strstr(heard, "\"type\":\"parrot\""), "%s: %.200s", CMD[i], a);
				}
			}
	T_CASE("and the engine takes it from none of them");         /* what control.c hands on, whatever it lets through */
	for (int on = 0; on < 2; on++) {
		is_to_be(on);
		T_CHECK(!engine_api_feature(R.eng, "parrot"));
		run(NULL, 100);
		ARMED(on);
		SILENT();
	}
	end();
}

/* ---- and the over that comes after it ---- */
static void the_next_over(void)
{
	for (int w = 0; w < WAYS; w++) {
		begin();
		T_CASE("refused: the next over goes to the link as always, and nothing of it is played back");
		REFUSED(w, "\"cmd\":\"feature\",\"action\":\"parrot\"", "unknown action");
		over();
		run(NULL, 500);
		T_CHECK_MSG(out.sent > n_voice / PERIOD / 2, "%d frames to the link", out.sent);
		SILENT();

		T_CASE("armed on the Radio page, and refused: the next over is played back all the same, and goes to no link");
		is_to_be(true);
		REFUSED(w, "\"cmd\":\"feature\",\"action\":\"parrot\"", "unknown action");
		over();
		quiet();
		T_CHECK_MSG(out.keyings == 1 && out.tx_samples > 0 && out.sent == 0, "keyed %d times, %d to a link", out.keyings, out.sent);
		ARMED(true);
		end();
	}
}

/* ---- who may: one switch, and the dashboards are told of it each time ---- */
static void who_may(void)
{
	begin();
	T_CASE("at the radio, with either code: armed and disarmed, said on the air");
	static const struct { const char *code; bool on; } AT_THE_RADIO[] = { { "#2#", true }, { "#2#", false }, { "#7#", true }, { "#2#", false }, { "#2#", true }, { "#7#", false } };
	for (size_t i = 0; i < sizeof AT_THE_RADIO / sizeof AT_THE_RADIO[0]; i++) {
		bool on = AT_THE_RADIO[i].on;
		fresh();
		dial(AT_THE_RADIO[i].code);
		ARMED(on);
		T_CHECK_MSG(!strncmp(out.said, on ? "~parrot on" : "~parrot off", on ? 10 : 11), "said \"%s\"", out.said);
		TOLD("{\"type\":\"parrot\",\"ts\":");
		TOLD(on ? "\"armed\":true}" : "\"armed\":false}");
		fresh();
		YES(PAGE, "\"cmd\":\"get_state\"");
		TOLD(on ? "\"parrot\":true" : "\"parrot\":false");
	}

	T_CASE("on the Radio page: armed and disarmed, and nothing is said or keyed for it");
	for (int i = 0; i < 4; i++) {
		bool on = i % 2 == 0;
		fresh();
		ask(on ? "parrot on" : "parrot off");
		T_CHECK_MSG(strstr(reply, "\"ok\":true") && strstr(reply, on ? "\"changed\":true,\"armed\":true" : "\"changed\":true,\"armed\":false"), "%s", reply);
		run(NULL, 100);
		ARMED(on);
		SILENT();
		TOLD(on ? "\"armed\":true}" : "\"armed\":false}");
	}

	T_CASE("both are one switch: what the one armed the other disarms");
	dial("#2#"); ARMED(true);  OK("parrot off"); ARMED(false);
	OK("parrot on"); ARMED(true); dial("#7#"); ARMED(false);

	T_CASE("a code that nobody gave it, or gave something else, does not arm it");
	dial("#9#"); ARMED(false);
	dial("#0#"); ARMED(false);
	end();
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	(void)WM; (void)M; (void)writes;         /* page.h has more than this needs */
	n_voice = sig_wav("cmu_us_slt_arctic_a0002.wav", &voice) / PERIOD * PERIOD;
	features();
	every_command();
	nothing_moves_it();
	the_next_over();
	who_may();
	return t_done("parrot");
}
