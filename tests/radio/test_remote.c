/* test_remote.c — somebody at a phone or a computer in the place of the radio (remote.c), over the control port as it is
 * (control.c), on rig.c: who may have the key and who may not, one talker at a time, that what an operator says goes to the
 * link and never to the transmitter, which still sends what a link says, what the operators hear and that nobody hears
 * themselves, and what takes the key away again.
 *
 * Every sound is made here, at a pitch of its own:
 *   A  2700 Hz   one operator            B  1600 Hz   another one
 *   R   700 Hz   the radio (with a voice in front of it where the voice gate wants one)
 *   L  2200 Hz   a link                  U  1300 Hz   the hotspot itself, an announcement */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "ctcss.h"
#include "opus_codec.h"
#include "remote.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <sys/socket.h>

#include <opus/opus.h>

#include "page.h"

#define PORT 18955
#define A_HZ 2700
#define B_HZ 1600
#define R_HZ 700
#define L_HZ 2200
#define U_HZ 1300

/* ---- an app: a WebSocket to the control port ---- */
typedef struct {
	int      fd;
	bool     dead;             /* the other side closed it */
	bool     quiet;            /* does not say what it has */
	uint8_t  raw[1 << 18];
	size_t   n;
	char     reply[1024];      /* the last answer to a command */
	int      replies;
	int      session;          /* of the last {"cmd":"remote"} that was taken */
	char     ptt[256];         /* the last {"type":"ptt"} */
	int      ptts;
	char     hello[64];
	int      frames[8];        /* of sound, by whose it is */
	int      odd;              /* ... that are not what docs/REMOTEPTT.md says */
	uint16_t seq;
	int16_t  pcm[RATE * 12];   /* ... decoded, the receiver's and the others' each by a decoder of its own */
	int      n_pcm;
	opus_chan_t *dec[2], *enc;
	long     at;               /* what it says: where in its tone */
	uint16_t said;
} app_t;

static app_t a, b, c, d, e;
static app_t *const ALL[] = { &a, &b, &c, &d, &e };
#define APPS 5
static control_t *ctl;
static int16_t dac[RATE * 40];      /* what went to the transmitter */
static int     n_dac;
static int     queued;              /* the most frames that waited for the transmitter at once */

static void heard_rf(const int16_t *lr, int frames)
{
	for (int i = 0; out.keyed && i < frames && n_dac < (int)(sizeof dac / sizeof dac[0]); i++) dac[n_dac++] = lr[2 * i];
}

/* how much of these n samples is a tone of that pitch: dBFS of its peak */
static double at_hz(const int16_t *p, int n, double hz)
{
	double re = 0, im = 0, w = 2 * M_PI * hz / RATE, sum = 0;
	for (int i = 0; i < n; i++) {
		double win = 0.5 - 0.5 * cos(2 * M_PI * i / n);
		re += win * p[i] * cos(w * i);
		im += win * p[i] * sin(w * i);
		sum += win;
	}
	double v = sum > 0 ? 2 * sqrt(re * re + im * im) / sum / 32768 : 0;
	return v > 1e-9 ? 20 * log10(v) : -180;
}
/* how many ms of it are that tone and not much else, looked at 20 ms at a time */
static int ms_of(const int16_t *p, int n, double hz)
{
	int ms = 0;
	for (int i = 0; i + PERIOD <= n; i += PERIOD) {
		double t = at_hz(p + i, PERIOD, hz) - 3;
		ms += t > -45 && t > sig_rms_db(p + i, PERIOD) - 3 ? 20 : 0;
	}
	return ms;
}

static void frame(app_t *w, int op, const uint8_t *p, size_t n)
{
	static char s[65536];
	if (op == 2) {
		int len = n >= 10 ? p[8] | p[9] << 8 : 0;
		bool ok = n >= 11 && n == (size_t)(10 + len) && p[0] == 0xA7 && p[1] == 0x84 && p[2] == 0 && p[3] < 8 &&
		          (p[6] | p[7] << 8) == w->session && (uint16_t)(w->seq + 1) == (p[4] | p[5] << 8);
		if (!ok) { w->odd++; return; }
		w->seq = (uint16_t)(p[4] | p[5] << 8);
		w->frames[p[3]]++;
		int k = p[3] == REMOTE_RF, got;
		if (w->n_pcm + PERIOD > (int)(sizeof w->pcm / sizeof w->pcm[0])) w->n_pcm = 0;
		if ((got = opus_chan_decode(w->dec[k], p + 10, len, w->pcm + w->n_pcm, PERIOD)) != PERIOD) w->odd++;
		else w->n_pcm += got;
		return;
	}
	if (op != 1 || n >= sizeof s) return;
	memcpy(s, p, n);
	s[n] = '\0';
	if (strstr(s, "\"type\":\"ptt\"")) { w->ptts++; snprintf(w->ptt, sizeof w->ptt, "%.250s", s); }
	else if (strstr(s, "\"type\":\"hello\"")) snprintf(w->hello, sizeof w->hello, "hello");
	else if (strstr(s, "\"ok\":")) {
		w->replies++;
		snprintf(w->reply, sizeof w->reply, "%.1000s", s);
		if (strstr(s, "\"session\":")) { w->session = atoi(strstr(s, "\"session\":") + 10); w->seq = 0; }
	}
}

static void app_read(app_t *w)
{
	ssize_t g;
	while ((g = read(w->fd, w->raw + w->n, sizeof w->raw - w->n)) > 0) {
		w->n += (size_t)g;
		for (;;) {
			size_t n = w->n > 1 ? w->raw[1] & 0x7F : 0, h = 2;
			if (w->n < 2) break;
			if (n == 126) { if (w->n < 4) break; n = (size_t)w->raw[2] << 8 | w->raw[3]; h = 4; }
			if (w->n < h + n) break;
			frame(w, w->raw[0] & 0x0F, w->raw + h, n);
			memmove(w->raw, w->raw + h + n, w->n - h - n);
			w->n -= h + n;
		}
	}
	if (g == 0) w->dead = true;
}

static void put(app_t *w, int op, const void *p, size_t n)
{
	static uint8_t f[70000];
	size_t h = 2;
	f[0] = (uint8_t)(0x80 | op);
	if (n < 126) f[1] = (uint8_t)(0x80 | n);
	else { f[1] = 0xFE; f[2] = (uint8_t)(n >> 8); f[3] = (uint8_t)n; h = 4; }
	memcpy(f + h, "\x11\x22\x33\x44", 4);
	for (size_t i = 0; i < n; i++) f[h + 4 + i] = ((const uint8_t *)p)[i] ^ (uint8_t)"\x11\x22\x33\x44"[i & 3];
	if (send(w->fd, f, h + 4 + n, MSG_NOSIGNAL) != (ssize_t)(h + 4 + n)) w->dead = true;
}

/* one turn of main.c's loop, 20 ms, with the control port in it; this period (or NULL) comes in on the radio */
static void step(const int16_t *rf)
{
	int fds[CONTROL_MAX_CLIENTS];
	bool want[CONTROL_MAX_CLIENTS];
	control_on_accept(ctl);
	int k = control_client_fds(ctl, fds, want);
	for (int j = 0; j < k; j++) {
		control_on_client_readable(ctl, fds[j]);
		if (want[j]) control_on_client_writable(ctl, fds[j]);
	}
	int waits = radio_tx_pending(R.mgr, 0);            /* what is given to a transmitter that is off waits there for ever */
	if (waits > queued) queued = waits;
	turn(rf);
	control_tick(ctl, rig_now);
	for (int i = 0; i < APPS; i++) {
		app_t *w = ALL[i];
		uint16_t had = w->seq;
		char l[80];
		if (w->fd <= 0) continue;
		app_read(w);
		if (w->seq == had || w->quiet) continue;
		snprintf(l, sizeof l, "{\"cmd\":\"heard\",\"session\":%d,\"seq\":%d}", w->session, w->seq);
		put(w, 1, l, strlen(l));
	}
}
static void run(int ms) { for (int t = 0; t < ms; t += 20) step(NULL); }
static void to_control(const uint8_t *opus, int len) { control_on_radio_rx(ctl, opus, len); }
static bool held(void) { return control_remote_keyed(ctl); }       /* an operator has the key */

/* the last answer to this */
static const char *say(app_t *w, const char *json)
{
	int had = w->replies;
	put(w, 1, json, strlen(json));
	for (int i = 0; i < 5 && w->replies == had; i++) step(NULL);
	return w->replies == had ? "" : w->reply;
}
#define YES(w, json)       T_CHECK_MSG(strstr(say(w, json), "\"ok\":true"), "%s: %s", json, (w)->reply)
#define REFUSED(w, json, why) T_CHECK_MSG(strstr(say(w, json), "\"ok\":false,\"error\":\"" why "\""), "%s: %s", json, (w)->reply)
#define KEY    "{\"id\":\"2\",\"cmd\":\"ptt\",\"on\":true}"
#define UNKEY  "{\"id\":\"3\",\"cmd\":\"ptt\",\"on\":false}"
#define REMOTE "{\"id\":\"1\",\"cmd\":\"remote\",\"on\":true}"
#define LOGIN  "{\"id\":\"0\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}"
/* what it was told last of the channel */
static bool told(const app_t *w, bool granted, const char *owner, const char *why)
{
	char g[80], y[40] = "";
	snprintf(g, sizeof g, "\"session\":%d,\"granted\":%s,\"owner\":\"%s\"", w->session, granted ? "true" : "false", owner);
	if (why) snprintf(y, sizeof y, ",\"why\":\"%s\"}", why);
	return strstr(w->ptt, g) && (why ? strstr(w->ptt, y) != NULL : !strstr(w->ptt, "\"why\""));
}
#define TOLD(w, granted, owner, why) T_CHECK_MSG(told(w, granted, owner, why), "session %d: %s", (w)->session, (w)->ptt)

static void app_open(app_t *w)
{
	static const char want[] = "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
		"Sec-WebSocket-Key: c21hcnRzcG90LXNldHVwLQ==\r\nSec-WebSocket-Version: 13\r\n\r\n";
	struct sockaddr_in to = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	char head[1024];
	size_t n = 0;
	int one = 1;
	opus_chan_free(w->dec[0]); opus_chan_free(w->dec[1]); opus_chan_free(w->enc);
	memset(w, 0, sizeof *w);
	w->dec[0] = opus_chan_new(RATE, 20000, 5, 0);
	w->dec[1] = opus_chan_new(RATE, 20000, 5, 0);
	w->enc    = opus_chan_new(RATE, 20000, 5, 0);
	inet_pton(AF_INET, "127.0.0.1", &to.sin_addr);
	int fd = socket(AF_INET, SOCK_STREAM, 0);
	setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
	if (connect(fd, (struct sockaddr *)&to, sizeof to) != 0) { perror("connect"); exit(2); }
	if (write(fd, want, sizeof want - 1) != (ssize_t)sizeof want - 1) exit(2);
	run(20);
	while (n < sizeof head - 1 && (n < 4 || memcmp(head + n - 4, "\r\n\r\n", 4))) if (read(fd, head + n, 1) == 1) n++; else exit(2);
	fcntl(fd, F_SETFL, O_NONBLOCK);
	w->fd = fd;
	run(20);
}
static void app_close(app_t *w) { if (w->fd > 0) close(w->fd); w->fd = 0; run(40); }
/* signed in, with a session */
static void app_in(app_t *w)
{
	app_open(w);
	YES(w, LOGIN);
	YES(w, REMOTE);
}
static void forget(app_t *w) { memset(w->frames, 0, sizeof w->frames); w->n_pcm = 0; w->odd = 0; }

static size_t packet(app_t *w, int op, int session, const uint8_t *opus, int n, uint8_t *to)
{
	const uint8_t head[8] = { 0xA7, (uint8_t)op, 0, 0, (uint8_t)++w->said, (uint8_t)(w->said >> 8), (uint8_t)session, (uint8_t)(session >> 8) };
	memcpy(to, head, 8);
	if (!opus) return 8;
	to[8] = (uint8_t)n; to[9] = (uint8_t)(n >> 8);
	memcpy(to + 10, opus, (size_t)n);
	return (size_t)(10 + n);
}
/* 20 ms of a tone out of the app's microphone, sent as of this session */
static void speak_as(app_t *w, int session, double hz)
{
	int16_t p[PERIOD];
	uint8_t o[AH_MAX_OPUS], f[AH_MAX_OPUS + 10];
	for (int i = 0; i < PERIOD; i++, w->at++) p[i] = (int16_t)lrint(3277 * sin(2 * M_PI * hz * (double)w->at / RATE));
	int n = opus_chan_encode(w->enc, p, PERIOD, o, sizeof o);
	put(w, 2, f, packet(w, REMOTE_TX_AUDIO, session, o, n, f));
}
/* ... for so long, while the radio gives nothing (or silence with a carrier) */
static void speak(app_t *w, double hz, int ms) { for (int t = 0; t < ms; t += 20) { speak_as(w, w->session, hz); step(NULL); } }

static void clear(void) { rig_clear(); n_dac = queued = 0; for (int i = 0; i < APPS; i++) forget(ALL[i]); }
/* how many frames of sound it was given, whoever's */
static int given(const app_t *w) { int n = 0; for (int i = 0; i < 8; i++) n += w->frames[i]; return n; }
/* since clear() the transmitter was not keyed, was given nothing, and gave nothing */
#define OFF_AIR() T_CHECK_MSG(!out.keyed && !out.keyings && !queued && !out.tx_samples, "keyed %d times, %d frames waited for it, %d samples went out", \
                              out.keyings, queued, out.tx_samples)

/* a second of a link's sound */
static void link_talks(int link, double hz, int ms)
{
	static opus_chan_t *enc;
	static long at;
	if (!enc) enc = opus_chan_new(RATE, 20000, 5, 0);
	for (int t = 0; t < ms; t += 20) {
		int16_t p[PERIOD];
		uint8_t o[AH_MAX_OPUS];
		for (int i = 0; i < PERIOD; i++, at++) p[i] = (int16_t)lrint(3277 * sin(2 * M_PI * hz * (double)at / RATE));
		int n = opus_chan_encode(enc, p, PERIOD, o, sizeof o);
		engine_on_net_audio(R.eng, o, n, link);
		step(NULL);
	}
}
static void announce(int ms)
{
	int n = ms * (RATE / 1000);
	int16_t *clip = calloc((size_t)n, sizeof *clip);           /* the engine frees it */
	sig_tone(clip, n, U_HZ, -20);
	engine_on_announce_clip(R.eng, clip, n, 0);
}

static void port_up(void)
{
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	control_set_radio(ctl, R.mgr);
	radioctl_set_control(C, ctl);
	rig_on_rx = to_control;
	rig_remote = held;
	rig_heard = heard_rf;
	clear();
}
static void port_down(void)
{
	rig_on_rx = NULL;
	rig_remote = NULL;
	rig_heard = NULL;
	radioctl_set_control(C, NULL);
	control_free(ctl);
	ctl = NULL;
	for (int i = 0; i < APPS; i++) {
		if (ALL[i]->fd > 0) close(ALL[i]->fd);
		opus_chan_free(ALL[i]->dec[0]); opus_chan_free(ALL[i]->dec[1]); opus_chan_free(ALL[i]->enc);
		memset(ALL[i], 0, sizeof *ALL[i]);
	}
}
static void start(void) { card(WM, 3); up(CODEC_WM8960, true); port_up(); }
static void stop(void)  { port_down(); down(); }
static bool idle(void)  { return engine_state(R.eng) == ENG_IDLE && !out.keyed && !engine_cos_open(R.eng); }
/* the key is nobody's now, and nothing goes out for that */
static bool let_go(void)
{
	bool key = held();
	run(140);
	return !key && !out.keyed;
}

/* ---- who may ---- */
static void who_may(void)
{
	start();
	T_CASE("who is not signed in opens no session and has no key");
	app_open(&a);
	REFUSED(&a, REMOTE, "not allowed: sign in");
	REFUSED(&a, KEY, "not allowed: sign in");
	REFUSED(&a, UNKEY, "not allowed: sign in");
	speak(&a, A_HZ, 400);
	T_CHECK(idle()); T_EQ(out.keyings, 0); T_EQ(out.sent, 0); T_EQ(out.stops, 0);
	T_CHECK(!a.dead);                                  /* ... and what it sends is nothing, not a fault */
	T_EQ(a.ptts, 0);

	T_CASE("nor who gives the wrong word");
	REFUSED(&a, "{\"id\":\"0\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"something\"}", "auth failed");
	REFUSED(&a, REMOTE, "not allowed: sign in");
	REFUSED(&a, KEY, "not allowed: sign in");
	REFUSED(&a, "{\"id\":\"1\",\"cmd\":\"remote\",\"on\":true,\"ticket\":\"" ID "\"}", "not allowed: sign in");

	T_CASE("nor who sends sound as of somebody who is, while that one has the key");
	app_in(&b);
	T_CHECK(b.session > 0);
	TOLD(&b, false, "none", NULL);
	YES(&b, KEY);
	TOLD(&b, true, "remote", NULL);
	clear();
	for (int t = 0; t < 400; t += 20) { speak_as(&a, b.session, A_HZ); step(NULL); }
	T_EQ(out.sent, 0);
	T_CHECK(!a.dead);
	speak(&b, B_HZ, 400);
	T_EQ(out.sent, 20);
	T_CHECK_MSG(ms_of(out.net, out.n_net, A_HZ) == 0 && ms_of(out.net, out.n_net, B_HZ) >= 360, "%d ms of A, %d of B", ms_of(out.net, out.n_net, A_HZ), ms_of(out.net, out.n_net, B_HZ));
	T_CASE("nor lets it go for them");
	REFUSED(&a, UNKEY, "not allowed: sign in");
	T_CHECK(engine_cos_open(R.eng) && held());
	YES(&b, UNKEY);
	run(1500);
	T_CHECK(idle());

	T_CASE("who is signed in says so first, and opens a session before the key");
	app_open(&c);
	YES(&c, LOGIN);
	REFUSED(&c, KEY, "no session: remote first");
	T_CHECK(idle());
	YES(&c, REMOTE);
	T_CHECK_MSG(strstr(c.reply, "\"codec\":\"opus\",\"rate\":16000,\"channels\":1,\"frame_ms\":20,\"max_bytes\":512,\"ahead\":100}"), "%s", c.reply);
	T_CHECK(c.session > 0 && c.session != b.session);

	T_CASE("signed in no more: the session is over, and the key with it");
	YES(&c, KEY);
	speak(&c, A_HZ, 200);
	REFUSED(&c, "{\"id\":\"0\",\"type\":\"auth\",\"token\":\"nonsense\"}", "auth failed");
	T_CHECK(!engine_cos_open(R.eng) && let_go());
	REFUSED(&c, KEY, "not allowed: sign in");
	app_close(&a); app_close(&b); app_close(&c);

	T_CASE("a line of JSON without a WebSocket: signed in or not, there is no way for the sound");
	{
		struct sockaddr_in to = { .sin_family = AF_INET, .sin_port = htons(PORT) };
		char got[65536];
		inet_pton(AF_INET, "127.0.0.1", &to.sin_addr);
		int fd = socket(AF_INET, SOCK_STREAM, 0);
		T_CHECK(connect(fd, (struct sockaddr *)&to, sizeof to) == 0);
		fcntl(fd, F_SETFL, O_NONBLOCK);
		T_CHECK(write(fd, LOGIN "\n" REMOTE "\n" KEY "\n", sizeof LOGIN + sizeof REMOTE + sizeof KEY) > 0);
		run(100);
		ssize_t n = read(fd, got, sizeof got - 1);
		got[n > 0 ? n : 0] = '\0';
		T_CHECK_MSG(strstr(got, "\"authed\":true") && strstr(got, "\"id\":\"1\",\"ok\":false,\"error\":\"only over a WebSocket\"") &&
		            strstr(got, "\"id\":\"2\",\"ok\":false"), "%.300s", got);
		T_CHECK(idle());
		close(fd);
		run(40);
	}

	T_CASE("the setup pages know who is signed in: a ticket of theirs is good once");
	#define TICKET(id) "{\"id\":\"1\",\"cmd\":\"remote\",\"on\":true,\"ticket\":\"" id "\"}"
	#define LISTEN(id) "{\"id\":\"1\",\"cmd\":\"listen\",\"on\":true,\"src\":\"auto\",\"ticket\":\"" id "\"}"
	OK("remote " ID);
	app_open(&a);
	REFUSED(&a, TICKET(ID2), "not allowed: sign in");
	YES(&a, TICKET(ID));
	YES(&a, KEY);
	T_CHECK(held());
	YES(&a, UNKEY);
	run(500);
	app_open(&b);
	REFUSED(&b, TICKET(ID), "not allowed: sign in");
	T_CASE("... for ten seconds");
	OK("remote " ID2);
	run(10100);
	REFUSED(&b, TICKET(ID2), "not allowed: sign in");
	T_CASE("one to listen is not one to talk, and the other way round");
	OK("listen " ID);
	REFUSED(&b, TICKET(ID), "not allowed: sign in");
	YES(&b, LISTEN(ID));
	OK("remote " ID2);
	REFUSED(&b, LISTEN(ID2), "not allowed: sign in");
	YES(&b, TICKET(ID2));
	NO("remote 0123", "Bad request");
	NO("remote " ID " ", "Bad request");
	T_CASE("without the control port there is nothing to leave one for");
	radioctl_set_control(C, NULL);
	NO("remote " ID, "no way in for a remote operator");
	radioctl_set_control(C, ctl);

	T_CASE("no more than four at once");
	app_in(&c);
	app_in(&d);
	app_open(&e);
	YES(&e, LOGIN);
	REFUSED(&e, REMOTE, "too many remote sessions already");
	REFUSED(&e, KEY, "no session: remote first");
	app_close(&c);
	YES(&e, REMOTE);
	stop();
}

/* ---- one over ---- */
static void one_over(void)
{
	start();
	app_in(&a);
	app_in(&b);
	T_CASE("what an operator says goes to the link, as a local over does");
	clear();
	int before = a.ptts;
	YES(&a, KEY);
	T_CHECK_MSG(strstr(a.reply, "{\"id\":\"2\",\"ok\":true,\"result\":{\"granted\":true}}"), "%s", a.reply);
	T_EQ(a.ptts, before + 1);
	TOLD(&a, true, "remote", NULL);
	TOLD(&b, false, "remote", NULL);
	T_CHECK(engine_cos_open(R.eng) && engine_state(R.eng) == ENG_RX);
	T_CHECK(held());
	speak(&a, A_HZ, 2000);
	YES(&a, UNKEY);
	T_CHECK_MSG(strstr(a.reply, "{\"id\":\"3\",\"ok\":true,\"result\":{}}"), "%s", a.reply);
	T_CHECK(idle() && !held());                        /* nothing of it is on its way anywhere: the channel is free at once */
	TOLD(&a, false, "none", NULL);
	TOLD(&b, false, "none", NULL);
	run(1500);
	T_EQ(out.sent, 100); T_EQ(out.links, 1); T_EQ(out.stops, 1);
	int net = ms_of(out.net, out.n_net, A_HZ);
	T_CHECK_MSG(net >= 1960, "%d ms of 2000 to the link", net);
	T_CHECK_MSG(at_hz(out.net + RATE / 2, RATE, A_HZ) > -22, "%.1f dBFS to the link", at_hz(out.net + RATE / 2, RATE, A_HZ));
	T_CASE("... and nowhere else: it does not key the radio, and nothing of it is queued to be transmitted");
	OFF_AIR();
	T_CASE("nobody hears it from here: not who talks, then or after, and not another operator");
	T_EQ(given(&a), 0); T_EQ(given(&b), 0);
	T_EQ(a.odd, 0); T_EQ(b.odd, 0);

	T_CASE("what a link says does key the radio, and goes out on it as it did");
	clear();
	link_talks(0, L_HZ, 2000);
	run(1500);
	T_EQ(out.keyings, 1);
	T_CHECK_MSG(queued > 0, "nothing was queued for the transmitter");
	int rf = ms_of(dac, n_dac, L_HZ);
	T_CHECK_MSG(rf >= 1940, "%d ms of 2000 to the transmitter", rf);
	T_EQ(out.sent, 0); T_CHECK(idle());

	T_CASE("over after over, each its own, and the link has them all");
	clear();
	for (int k = 0; k < 6; k++) {
		app_t *w = k & 1 ? &b : &a;
		YES(w, KEY);
		speak(w, k & 1 ? B_HZ : A_HZ, 400);
		YES(w, UNKEY);
		run(k == 3 ? 1500 : 460);
	}
	run(1500);
	T_EQ(out.sent, 6 * 20); OFF_AIR(); T_CHECK(idle());
	int of_a = ms_of(out.net, out.n_net, A_HZ), of_b = ms_of(out.net, out.n_net, B_HZ);
	T_CHECK_MSG(abs(of_a - 1200) <= 120 && abs(of_b - 1200) <= 120, "%d ms of A, %d of B", of_a, of_b);
	T_EQ(given(&a) + given(&b), 0);

	T_CASE("down again before the hotspot has looked: the same over goes on");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 400);
	before = a.ptts;
	put(&a, 1, UNKEY, strlen(UNKEY));
	YES(&a, KEY);
	T_EQ(a.ptts, before); T_CHECK(held());
	T_CASE("... and after that it is the next one, which goes on for the link, as a second local over does");
	YES(&a, UNKEY);
	TOLD(&a, false, "none", NULL);
	YES(&a, KEY);
	speak(&a, A_HZ, 400);
	YES(&a, UNKEY);
	run(2000);
	OFF_AIR(); T_EQ(out.sent, 40); T_EQ(out.stops, 1);
	T_CHECK(idle());

	T_CASE("a key that is up already is let go of all the same");
	YES(&a, UNKEY);
	T_CASE("a press without a word");
	clear();
	YES(&a, KEY);
	YES(&a, UNKEY);
	T_CHECK(let_go()); T_EQ(out.sent, 0);
	run(1000);
	T_EQ(out.stops, 0);
	T_CHECK(idle());

	T_CASE("without a link it goes nowhere");
	rig_away = true;
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 600);
	YES(&a, UNKEY);
	run(1500);
	T_EQ(out.sent, 0); OFF_AIR();
	rig_away = false;

	T_CASE("one who does not want to hear is given nothing, and talks");
	YES(&b, "{\"id\":\"1\",\"cmd\":\"remote\",\"on\":true,\"hear\":false}");
	clear();
	link_talks(0, L_HZ, 400); run(1000);
	T_EQ(given(&b), 0);
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, L_HZ) >= 360, "%d ms", ms_of(a.pcm, a.n_pcm, L_HZ));
	YES(&b, KEY); speak(&b, B_HZ, 400); YES(&b, UNKEY); run(1000);
	T_EQ(out.sent, 20);
	stop();
}

/* ---- one talker at a time ---- */
static void one_talker(void)
{
	start();
	app_in(&a);
	app_in(&b);
	T_CASE("a second operator is refused while the first has the key");
	YES(&a, KEY);
	clear();
	REFUSED(&b, KEY, "busy: remote");
	for (int t = 0; t < 600; t += 20) { speak_as(&a, a.session, A_HZ); speak_as(&b, b.session, B_HZ); step(NULL); }
	T_EQ(out.sent, 30);
	T_CHECK_MSG(ms_of(out.net, out.n_net, A_HZ) >= 560 && ms_of(out.net, out.n_net, B_HZ) == 0, "%d ms of A, %d of B", ms_of(out.net, out.n_net, A_HZ), ms_of(out.net, out.n_net, B_HZ));
	TOLD(&a, true, "remote", NULL); TOLD(&b, false, "remote", NULL);
	T_CASE("... and lets go of nothing of the first one's");
	YES(&b, UNKEY);
	T_CHECK(held());
	speak(&a, A_HZ, 100);
	T_EQ(out.sent, 35);
	T_CASE("... and has it as soon as that one lets go");
	YES(&a, UNKEY);
	YES(&b, KEY);
	TOLD(&b, true, "remote", NULL); TOLD(&a, false, "remote", NULL);
	REFUSED(&a, KEY, "busy: remote");
	T_CASE("the one with the key goes away: it is free at once");
	speak(&b, B_HZ, 200);
	T_CHECK(held());
	app_close(&b);
	TOLD(&a, false, "none", NULL);
	T_CHECK(!engine_cos_open(R.eng) && let_go());
	YES(&a, KEY);
	T_CASE("so does the one who says it is over");
	speak(&a, A_HZ, 200);
	YES(&a, "{\"id\":\"4\",\"cmd\":\"remote\",\"on\":false}");
	T_CHECK(!engine_cos_open(R.eng) && let_go());
	REFUSED(&a, KEY, "no session: remote first");
	T_CASE("another session on the same WebSocket is another one");
	int was = a.session;
	YES(&a, REMOTE);
	YES(&a, KEY);
	T_CHECK(a.session != was);
	clear();
	for (int t = 0; t < 200; t += 20) { speak_as(&a, was, A_HZ); step(NULL); }
	T_EQ(out.sent, 0);
	YES(&a, REMOTE);
	T_CHECK(let_go());
	run(1000);

	T_CASE("a link that talks: the operators hear it, and the key waits for its end");
	app_in(&b);
	clear();
	link_talks(0, L_HZ, 1000);
	TOLD(&a, false, "net", NULL);
	REFUSED(&a, KEY, "busy: net");
	speak(&a, A_HZ, 100);
	T_EQ(out.sent, 0);
	run(1500);
	TOLD(&a, false, "none", NULL);
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, L_HZ) >= 940 && ms_of(b.pcm, b.n_pcm, L_HZ) >= 940, "%d and %d ms", ms_of(a.pcm, a.n_pcm, L_HZ), ms_of(b.pcm, b.n_pcm, L_HZ));
	T_CHECK(a.frames[REMOTE_NET] >= 47); T_EQ(a.frames[REMOTE_RF] + a.frames[REMOTE_REMOTE], 0);
	T_CHECK_MSG(a.frames[0] == 0 && b.frames[0] == 0, "%d of the link's are said to be the hotspot's own", a.frames[0]);
	T_CASE("... to its last frame, also when the radio takes the channel from it");
	clear();
	link_talks(0, L_HZ, 600);
	turn(NULL);                                        /* this period went out before the squelch opens, and is looked at after that */
	rig_squelch(&R, true);
	control_tick(ctl, rig_now);
	run(60);
	rig_squelch(&R, false);
	run(1500);
	T_CHECK_MSG(a.frames[REMOTE_NET] >= 20 && a.frames[0] == 0, "%d of the link's, %d of the hotspot's own", a.frames[REMOTE_NET], a.frames[0]);
	T_CASE("... which waits for the operator's in the same way");
	clear();
	YES(&a, KEY);
	for (int t = 0; t < 600; t += 20) { speak_as(&a, a.session, A_HZ); link_talks(0, L_HZ, 20); }
	OFF_AIR(); T_EQ(given(&b), 0);
	T_EQ(out.sent, 30);
	YES(&a, UNKEY);
	run(500);
	T_CHECK(idle());
	clear();
	link_talks(0, L_HZ, 600);
	run(1500);
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, L_HZ) >= 560, "who just talked hears %d ms of the answer", ms_of(a.pcm, a.n_pcm, L_HZ));

	T_CASE("the hotspot speaks: the key waits, and the operators hear that too");
	clear();
	announce(1000);
	step(NULL);
	TOLD(&a, false, "unit", NULL);
	REFUSED(&a, KEY, "busy: unit");
	run(2500);
	T_CHECK(idle());
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, U_HZ) >= 940, "%d ms", ms_of(a.pcm, a.n_pcm, U_HZ));
	T_EQ(a.frames[0], a.n_pcm / PERIOD);
	T_CASE("what it has to say while an operator talks comes after that");
	clear();
	YES(&a, KEY);
	announce(400);
	speak(&a, A_HZ, 600);
	OFF_AIR();
	YES(&a, UNKEY);
	run(2000);
	T_CHECK_MSG(ms_of(dac, n_dac, U_HZ) >= 360 && ms_of(dac, n_dac, A_HZ) == 0, "%d ms of it, %d of A", ms_of(dac, n_dac, U_HZ), ms_of(dac, n_dac, A_HZ));
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, U_HZ) >= 360 && ms_of(a.pcm, a.n_pcm, A_HZ) == 0, "A hears %d ms of it, %d of A", ms_of(a.pcm, a.n_pcm, U_HZ), ms_of(a.pcm, a.n_pcm, A_HZ));
	T_CHECK(idle());

	T_CASE("a call: the key waits while the ring sounds, and after it answers, as the radio's does");
	engine_on_incoming_call(R.eng, 0, "Q0CALL");
	run(60);
	TOLD(&a, false, "unit", NULL);
	REFUSED(&a, KEY, "busy: unit");
	T_CHECK(engine_ringing(R.eng) && !engine_in_call(R.eng));
	for (int t = 0; t < 3800 && !told(&a, false, "none", NULL); t += 20) step(NULL);       /* four seconds after the first one it rings again */
	T_CHECK(engine_ringing(R.eng));
	clear();
	YES(&a, KEY);
	T_CHECK(!engine_ringing(R.eng) && engine_in_call(R.eng));
	speak(&a, A_HZ, 400);
	YES(&a, UNKEY);
	run(500);
	T_EQ(out.sent, 20);
	engine_on_incoming_end(R.eng, 0);
	T_CHECK(!engine_in_call(R.eng));
	run(500);
	T_CHECK(idle());
	stop();
}

/* ---- the hotspot's own, right behind somebody else's ---- */
static void a_beep(void)
{
	rig_audio_conf = "roger_beep = on\nroger_beep_min_sec = 1\n";
	start();
	app_in(&a);
	T_CASE("the beep after a long over of a link is the hotspot's own, and the over is the link's");
	clear();
	link_talks(0, L_HZ, 1500);
	run(1500);
	T_CHECK_MSG(a.frames[REMOTE_NET] >= 72 && a.frames[0] >= 6 && a.frames[0] <= 12, "%d of the link's, %d of the hotspot's own", a.frames[REMOTE_NET], a.frames[0]);
	T_CHECK(idle());
	T_CASE("an operator's over has none after it: the radio is not keyed for that either");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 1500);
	YES(&a, UNKEY);
	run(1500);
	T_EQ(out.sent, 75); OFF_AIR(); T_EQ(given(&a), 0);
	T_CHECK(idle());
	stop();
	rig_audio_conf = "";
}

/* ---- the radio comes first ---- */
static int16_t *voice;
static int      n_voice;
static int16_t  rf[RATE * 4];       /* half a second of somebody's voice, and then the tone R */

static void radio_first(void)
{
	start();
	app_in(&a);
	app_in(&b);
	T_CASE("somebody on the radio: the key waits, and the operators hear them as the links do");
	clear();
	rig_squelch(&R, true);
	step(rf);
	TOLD(&a, false, "rf", NULL);
	REFUSED(&a, KEY, "busy: rf");
	for (int i = PERIOD; i + PERIOD <= (int)(sizeof rf / sizeof rf[0]); i += PERIOD) step(rf + i);
	rig_squelch(&R, false);
	run(1500);
	TOLD(&a, false, "none", NULL);
	int links = ms_of(out.net, out.n_net, R_HZ), ears = ms_of(a.pcm, a.n_pcm, R_HZ);
	T_CHECK_MSG(links >= 1500 && ears == links, "%d ms to the link, %d to the operator", links, ears);
	T_EQ(a.frames[REMOTE_RF], a.n_pcm / PERIOD); T_EQ(b.frames[REMOTE_RF], a.frames[REMOTE_RF]); T_EQ(a.odd, 0);

	T_CASE("the squelch opens while an operator talks: that one is off, and the radio's over is the radio's");
	run(1000);
	YES(&a, KEY);
	speak(&a, A_HZ, 600);
	clear();
	rig_squelch(&R, true);
	speak_as(&a, a.session, A_HZ);
	step(rf);
	TOLD(&a, false, "rf", "rf");
	TOLD(&b, false, "rf", NULL);
	T_CHECK(engine_cos_open(R.eng) && engine_state(R.eng) == ENG_RX && !held());
	T_CHECK(out.sent <= 1);
	T_EQ(given(&b), 0);
	clear();
	for (int i = PERIOD; i + PERIOD <= (int)(sizeof rf / sizeof rf[0]); i += PERIOD) {
		speak_as(&a, a.session, A_HZ);
		step(rf + i);
	}
	REFUSED(&a, KEY, "busy: rf");
	rig_squelch(&R, false);
	run(1500);
	T_CHECK_MSG(ms_of(out.net, out.n_net, R_HZ) >= 1400 && ms_of(out.net, out.n_net, A_HZ) == 0, "%d ms of the radio, %d of A",
	            ms_of(out.net, out.n_net, R_HZ), ms_of(out.net, out.n_net, A_HZ));
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, R_HZ) >= 1400 && ms_of(a.pcm, a.n_pcm, A_HZ) == 0, "A hears %d ms of the radio, %d of A",
	            ms_of(a.pcm, a.n_pcm, R_HZ), ms_of(a.pcm, a.n_pcm, A_HZ));
	T_EQ(b.frames[REMOTE_RF], given(&b));
	OFF_AIR();
	T_CHECK(idle());

	T_CASE("... for a moment, open and closed before anybody looked");
	YES(&a, KEY);
	speak(&a, A_HZ, 200);
	rig_squelch(&R, true);
	rig_squelch(&R, false);
	step(NULL);
	TOLD(&a, false, "none", "rf");
	T_CHECK(!engine_cos_open(R.eng) && let_go());
	run(1000);
	T_CHECK(idle());

	T_CASE("... and a link talks before anybody looked: its carrier stays up when the key is taken away");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 200);
	rig_squelch(&R, true);
	rig_squelch(&R, false);
	T_CHECK(held() && !engine_cos_open(R.eng));
	link_talks(0, L_HZ, 20);
	T_CHECK(!held() && out.keyed && engine_state(R.eng) == ENG_TX);
	TOLD(&a, false, "net", "rf");
	link_talks(0, L_HZ, 580);
	T_CHECK(out.keyed);
	run(1500);
	T_EQ(out.keyings, 1);
	T_CHECK_MSG(ms_of(dac, n_dac, L_HZ) >= 540 && ms_of(dac, n_dac, A_HZ) == 0, "%d ms of the link went out, %d of A", ms_of(dac, n_dac, L_HZ), ms_of(dac, n_dac, A_HZ));
	T_CHECK(idle());

	T_CASE("... and the hotspot had something to say: that is not cut off");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 200);
	announce(600);
	rig_squelch(&R, true);
	rig_squelch(&R, false);
	run(3000);
	T_CHECK_MSG(ms_of(dac, n_dac, U_HZ) >= 540, "%d ms", ms_of(dac, n_dac, U_HZ));
	T_CHECK(idle());

	T_CASE("the end of a local over is not the operator's, whose key comes right after it");
	clear();
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= (int)(sizeof rf / sizeof rf[0]); i += PERIOD) step(rf + i);
	rig_squelch(&R, false);
	int radios = out.sent;
	YES(&a, KEY);
	for (int i = 0; i < 30; i++) { speak_as(&a, a.session, A_HZ); step(rf + 3 * RATE); }       /* (the receiver is not muted: nothing is transmitted) */
	YES(&a, UNKEY);
	T_EQ(out.sent - radios, 30);
	run(2000);
	T_CHECK_MSG(ms_of(out.net, out.n_net, A_HZ) >= 560, "%d ms of A", ms_of(out.net, out.n_net, A_HZ));
	T_EQ(out.stops, 1);                                /* for the link it goes on, as with a second local over */
	T_CHECK_MSG(ms_of(a.pcm, a.n_pcm, A_HZ) == 0, "%d ms", ms_of(a.pcm, a.n_pcm, A_HZ));
	T_CASE("... and a local over right after an operator's is all there");
	clear();
	YES(&a, KEY); speak(&a, A_HZ, 400); YES(&a, UNKEY);
	OFF_AIR();
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= (int)(sizeof rf / sizeof rf[0]); i += PERIOD) step(rf + i);
	rig_squelch(&R, false);
	run(1500);
	T_CHECK_MSG(ms_of(out.net, out.n_net, R_HZ) >= 1500, "%d ms of the radio", ms_of(out.net, out.n_net, R_HZ));
	stop();
}

/* ---- a receiver that is always coded ([radio] rx_gate), without the voice gate: only the transmitter would mute it ---- */
static void not_the_receivers(void)
{
	static int16_t noise[RATE], digit[RATE];
	card(WM, 3);
	rig_defaults(&R.cfg);
	R.gate = false;
	R.cfg.radios[0].rx_gate = RX_GATE_CONTINUOUS;
	rig_start(&R, sw, dev);
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_WM8960);
	rig_idle(&R, 400);
	port_up();
	app_in(&a);
	sig_tone(noise, RATE, R_HZ, -20);
	T_CASE("what the receiver gives while an operator talks is not of that over, the second time neither");
	for (int k = 0; k < 4; k++) {
		clear();
		YES(&a, KEY);
		for (int i = 0; i < 50; i++) { speak_as(&a, a.session, A_HZ); step(noise + i * PERIOD); }
		T_CHECK_MSG(out.coded >= 50 && out.sent == 50, "%d of the receiver, %d to the link", out.coded, out.sent);
		T_CHECK_MSG(ms_of(out.net, out.n_net, A_HZ) >= 960, "%d ms of A", ms_of(out.net, out.n_net, A_HZ));
		YES(&a, UNKEY);
		run(1500);
	}
	T_CASE("nor is a digit in it the beginning of a command, which would hold the over back");
	sig_dtmf(digit, RATE / 5, '#', -20);
	clear();
	YES(&a, KEY);
	for (int i = 0; i < 50; i++) { speak_as(&a, a.session, A_HZ); step(digit + i * PERIOD); }
	T_CHECK_MSG(!strcmp(out.digits, "#"), "the receiver had \"%s\"", out.digits);
	T_EQ(out.sent, 50);
	YES(&a, UNKEY);
	run(1500);
	OFF_AIR();
	stop();
}

/* ---- what takes the key away ---- */
static void no_key_for_ever(void)
{
	uint8_t f[16];
	start();
	app_in(&a);
	T_CASE("a key without a word is let go after two seconds");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 400);
	run(1900);
	T_CHECK(held());
	run(200);
	T_CHECK(!held() && idle());
	TOLD(&a, false, "none", "quiet");
	T_CASE("... what comes then is nobody's, until the next press");
	clear();
	speak(&a, A_HZ, 400);
	T_EQ(out.sent, 0); T_CHECK(idle());
	YES(&a, KEY);
	T_CASE("a sign of life keeps it");
	for (int i = 0; i < 6; i++) { put(&a, 2, f, packet(&a, REMOTE_KEEPALIVE, a.session, NULL, 0, f)); run(1000); }
	T_CHECK(held());
	T_CASE("... but one of somebody else's session does not");
	for (int i = 0; i < 3; i++) { put(&a, 2, f, packet(&a, REMOTE_KEEPALIVE, a.session + 1, NULL, 0, f)); run(1000); }
	T_CHECK(!held());
	T_CASE("five minutes are enough for anybody");
	YES(&a, KEY);
	T_CHECK(held());
	uint64_t from = rig_now;
	while (held() && rig_now - from < 400000) speak(&a, A_HZ, 20);
	T_CHECK_MSG(rig_now - from >= 299000 && rig_now - from <= 301000, "%llu ms", (unsigned long long)(rig_now - from));
	TOLD(&a, false, "none", "time");
	run(1000);
	T_CHECK(idle());
	T_CASE("the program ends with the key down");
	YES(&a, KEY);
	speak(&a, A_HZ, 200);
	T_CHECK(held());
	OFF_AIR();
	port_down();
	rig_idle(&R, 140);
	T_CHECK(!out.keyed && !engine_cos_open(R.eng));
	port_up();

	T_CASE("the unit goes down, or a calibration has the receiver");
	app_in(&a);
	YES(&a, KEY);
	speak(&a, A_HZ, 200);
	engine_set_cal(R.eng, true);
	step(NULL);
	TOLD(&a, false, "none", "radio");
	T_CHECK(let_go());
	REFUSED(&a, KEY, "busy: radio");
	engine_set_cal(R.eng, false);
	run(1000);
	stop();
}

/* ---- what the key is not for ---- */
static void not_for(void)
{
	uint8_t f[16];
	start();
	app_in(&a);
	T_CASE("it confirms no power action: that takes a key on the radio");
	T_CHECK(engine_api_service(R.eng, "reboot"));
	run(200);
	REFUSED(&a, KEY, "busy: power");
	T_EQ(engine_take_power_action(R.eng), PWR_NONE);
	T_CHECK(engine_uses(R.eng) & ENGINE_POWER);
	run(31000);                                        /* nobody confirms it */
	T_CHECK(!(engine_uses(R.eng) & ENGINE_POWER));
	T_CASE("the parrot is armed: what it plays back is what the radio said");
	OK("parrot on");
	REFUSED(&a, KEY, "busy: parrot");
	OK("parrot off");
	T_CASE("the input level is being set by #09#");
	T_CHECK(engine_api_feature(R.eng, "tune"));
	run(100);
	REFUSED(&a, KEY, "busy: tuning");
	run(40000);
	T_CHECK(!(engine_uses(R.eng) & ENGINE_TUNING));
	T_CHECK(idle());

	T_CASE("while an operator talks the Radio page waits, as for anything that transmits");
	YES(&a, KEY);
	speak(&a, A_HZ, 100);
	#define KEEP() put(&a, 2, f, packet(&a, REMOTE_KEEPALIVE, a.session, NULL, 0, f))
	KEEP(); NO("channel 434950000 434950000 0 0", "transmitting");
	KEEP(); NO("squelch 4", "transmitting");
	KEEP(); NO("cal-start " ID, "transmitting");
	KEEP(); NO("parrot on", "transmitting");
	KEEP(); NO("test-start " ID " one", "transmitting");
	KEEP(); NO("level output 90", "transmitting");
	KEEP(); OK("level input 13");
	T_CHECK(held() && !out.keyed);
	speak(&a, A_HZ, 100);
	YES(&a, UNKEY);
	run(2000);
	OK("parrot on");
	OK("parrot off");
	stop();
}

/* ---- what does not count ---- */
static void odd_packets(void)
{
	uint8_t f[2000], o[AH_MAX_OPUS];
	int16_t p[PERIOD * 4] = { 0 };
	int err;
	start();
	app_in(&a);
	YES(&a, KEY);
	T_CASE("only one frame of 20 ms, mono, as docs/REMOTEPTT.md has it");
	sig_tone(p, PERIOD * 4, A_HZ, -20);
	int n = opus_chan_encode(a.enc, p, PERIOD, o, sizeof o);
	size_t good = packet(&a, REMOTE_TX_AUDIO, a.session, o, n, f);
	uint8_t g[2000];
	clear();
	#define ODD(what) do { memcpy(g, f, good); size_t len = good; what; put(&a, 2, g, len); step(NULL); T_CHECK_MSG(out.sent == 0 && !a.dead, "%s", #what); } while (0)
	ODD(g[0] = 0xA6);
	ODD(g[1] = 0x05);
	ODD(g[1] = 0x84);
	ODD(g[2] = 1);
	ODD(g[6]++);
	ODD(g[8]++);
	ODD(len--);
	ODD(len = 10; g[8] = g[9] = 0);
	ODD(len = 9);
	ODD(len = 7);
	ODD(len = 0);
	ODD(g[8] = 0x01; g[9] = 0x02; len = 10 + 513);            /* one byte too many */
	ODD(g[10] = 0xFF; memset(g + 11, 0xFF, 40); g[8] = 41; len = 51);      /* a packet that is none */
	T_CASE("40 ms, 10 ms, and stereo are not that");
	OpusEncoder *enc = opus_encoder_create(RATE, 1, OPUS_APPLICATION_VOIP, &err);
	n = opus_encode(enc, p, PERIOD * 2, o, sizeof o);
	put(&a, 2, g, packet(&a, REMOTE_TX_AUDIO, a.session, o, n, g)); step(NULL);
	n = opus_encode(enc, p, PERIOD / 2, o, sizeof o);
	put(&a, 2, g, packet(&a, REMOTE_TX_AUDIO, a.session, o, n, g)); step(NULL);
	opus_encoder_destroy(enc);
	enc = opus_encoder_create(RATE, 2, OPUS_APPLICATION_AUDIO, &err);
	opus_encoder_ctl(enc, OPUS_SET_FORCE_CHANNELS(2));
	n = opus_encode(enc, p, PERIOD, o, sizeof o);
	T_EQ(opus_packet_get_nb_channels(o), 2);
	put(&a, 2, g, packet(&a, REMOTE_TX_AUDIO, a.session, o, n, g)); step(NULL);
	opus_encoder_destroy(enc);
	T_EQ(out.sent, 0); T_CHECK(!a.dead && held());
	put(&a, 2, f, good); step(NULL);
	T_EQ(out.sent, 1);
	T_CASE("... and no sign of life either");
	for (int i = 0; i < 120 && held(); i++) { memcpy(g, f, good); g[8]++; put(&a, 2, g, good); step(NULL); }
	T_CHECK(!held());
	TOLD(&a, false, "none", "quiet");
	T_CASE("a word in the wrong place");
	REFUSED(&a, "{\"id\":\"5\",\"cmd\":\"ptt\"}", "missing on");
	REFUSED(&a, "{\"id\":\"5\",\"cmd\":\"remote\"}", "missing on");
	T_CHECK(!held());
	YES(&a, KEY);                                      /* the session is still there */
	YES(&a, UNKEY);
	run(500);

	T_CASE("a second and a half that was held up on the way comes at once: a second of it is taken");
	clear();
	YES(&a, KEY);
	run(1500);
	for (int i = 0; i < 75; i++) speak_as(&a, a.session, A_HZ);
	run(40);
	T_CHECK(!a.dead);
	T_CHECK_MSG(out.sent >= 50, "%d of 75 to the link", out.sent);
	YES(&a, UNKEY);
	run(2000);
	T_CHECK(idle());
	T_CASE("nobody speaks faster than that: what comes beyond a second ahead is dropped");
	clear();
	YES(&a, KEY);
	for (int i = 0; i < 50; i++) { for (int k = 0; k < 5; k++) speak_as(&a, a.session, A_HZ); step(NULL); }
	T_CHECK_MSG(out.sent >= 50 && out.sent <= 105, "%d of 250 in a second", out.sent);
	T_CHECK(!a.dead);
	YES(&a, UNKEY);
	run(2000);
	T_CHECK(idle());
	T_CASE("a frame that is larger than any of these ends the connection, as it did");
	memset(g, 0, sizeof g);
	{
		static uint8_t big[6000];
		put(&a, 2, big, sizeof big);
		run(100);
		T_CHECK(a.dead);
	}
	stop();
}

/* ---- who is behind ---- */
static void behind(void)
{
	char l[80];
	start();
	app_in(&a);
	T_CASE("nobody has heard what was never sent: that changes nothing");
	a.quiet = true;
	clear();
	link_talks(0, L_HZ, 400);
	int had = a.frames[REMOTE_NET];
	T_CHECK_MSG(had >= 10, "%d", had);
	snprintf(l, sizeof l, "{\"cmd\":\"heard\",\"session\":%d,\"seq\":%d}", a.session, a.seq + 7);
	put(&a, 1, l, strlen(l));
	link_talks(0, L_HZ, 200);
	T_CHECK_MSG(a.frames[REMOTE_NET] >= had + 9, "%d and then %d", had, a.frames[REMOTE_NET]);
	T_CASE("who does not say what they have is sent two seconds, and no more");
	link_talks(0, L_HZ, 3000);
	T_EQ(a.frames[REMOTE_NET], REMOTE_AHEAD);
	T_CASE("... and goes on when they say it, with what is of then");
	snprintf(l, sizeof l, "{\"cmd\":\"heard\",\"session\":%d,\"seq\":%d}", a.session, a.seq + 7);
	put(&a, 1, l, strlen(l));                          /* what was never sent */
	link_talks(0, L_HZ, 200);
	T_EQ(a.frames[REMOTE_NET], REMOTE_AHEAD);
	snprintf(l, sizeof l, "{\"cmd\":\"heard\",\"session\":%d,\"seq\":%d}", a.session + 1, a.seq);
	put(&a, 1, l, strlen(l));                          /* as somebody else */
	link_talks(0, L_HZ, 200);
	T_EQ(a.frames[REMOTE_NET], REMOTE_AHEAD);
	snprintf(l, sizeof l, "{\"cmd\":\"heard\",\"session\":%d,\"seq\":%d}", a.session, a.seq);
	put(&a, 1, l, strlen(l));
	link_talks(0, L_HZ, 400);
	T_CHECK_MSG(a.frames[REMOTE_NET] >= REMOTE_AHEAD + 18 && a.frames[REMOTE_NET] <= REMOTE_AHEAD + 21, "%d", a.frames[REMOTE_NET]);
	T_EQ(a.odd, 0);
	T_CHECK(!a.dead);
	stop();
}

/* ---- the audio thread is a little ahead of whoever lets go: what went out while they had the key is not for them ---- */
static void no_text(void *to, uint16_t session, const char *json) { }
static void count(void *to, uint16_t session, const uint8_t *f, size_t n) { ((int *)to)[session]++; }

static void on_its_way(void)
{
	static int16_t p[PERIOD];
	int given[8] = { 0 };
	const remote_out_t to = { given, no_text, count };
	start();
	remote_t *r = remote_new(&R.cfg, R.eng, R.mgr, &to);
	audio_tap_t t = { .seq = 1000, .frames = PERIOD, .tx = true, .in = p, .out = p };
	#define PERIODS(k) for (int i_ = 0; i_ < (k); i_++, t.seq++) remote_tap(r, &t, false)
	sig_tone(p, PERIOD, A_HZ, -20);
	remote_tap(r, &t, true);                           /* (it was on for something else before) */
	t.seq++;
	uint16_t me = remote_open(r, true), they = remote_open(r, true);
	PERIODS(10);
	T_CASE("the radio takes the key: what is from before that is not for who had it, and for the other one");
	T_CHECK(remote_ptt(r, me, true) == NULL);
	memset(given, 0, sizeof given);
	PERIODS(5);
	T_CHECK_MSG(given[me] == 0 && given[they] == 5, "%d and %d", given[me], given[they]);
	rig_squelch(&R, true);
	remote_tick(r, rig_now);
	T_CHECK(!remote_keyed(r));
	PERIODS(3);
	T_CHECK_MSG(given[me] == 0 && given[they] == 8, "%d and %d", given[me], given[they]);
	PERIODS(3);
	T_CHECK_MSG(given[me] == 3 && given[they] == 11, "%d and %d", given[me], given[they]);
	rig_squelch(&R, false);
	rig_idle(&R, 2000);
	T_CASE("... nor for the next session of that one");
	T_CHECK(remote_ptt(r, me, true) == NULL);
	remote_close(r, me);
	memset(given, 0, sizeof given);
	uint16_t again = remote_open(r, true);
	PERIODS(3);
	T_CHECK_MSG(again != me && given[again] == 0 && given[they] == 3, "%d and %d", given[again], given[they]);
	PERIODS(3);
	T_CHECK_MSG(given[again] == 3 && given[me] == 0, "%d and %d", given[again], given[me]);
	remote_free(r);
	stop();
}

/* ---- tones, and what is under the voice ---- */
static void tones(void)
{
	/* the radio's own tone, and one of the map for the talkgroup that is selected; made in software, with the data frame */
	const int own = 12, mapped = 30;
	double own_hz = sa818_ctcss_hz(own), map_hz = sa818_ctcss_hz(mapped);
	card(WM, 3);
	rig_load(&R.cfg, "[subaudio]\nenable = true\n");
	R.gate = true;
	R.cfg.radios[0].ctcss_tx = R.cfg.radios[0].ctcss_rx = own;
	R.cfg.ctcss.software = true;
	T_CHECK(config_ctcss_soft(&R.cfg, 0) && config_ctcss_in_use(&R.cfg, 0));
	rig_start(&R, sw, dev);
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_WM8960);
	rig_idle(&R, 400);
	port_up();
	app_in(&a);
	app_in(&b);
	T_CASE("a tone is asked for on the radio: an operator has none, and is let through");
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 2000);
	T_CASE("... and no tone is set for the transmitter either");
	T_EQ(rig_tx_tone(&R), 0);
	YES(&a, UNKEY);
	run(1500);
	T_EQ(out.sent, 100); OFF_AIR();
	T_CASE("what a link says has the tone, as before");
	clear();
	link_talks(0, L_HZ, 2000);
	T_EQ(rig_tx_tone(&R), own);
	run(1500);
	double t = at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, own_hz);
	T_CHECK_MSG(t > -20 && t < -12, "%.1f dBFS at %.1f Hz", t, own_hz);
	t = at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, L_HZ);
	T_CHECK_MSG(t > -20, "%.1f dBFS of the link", t);
	T_CASE("who listens hears neither the tone nor the data, and the voice at the level it had");
	int mid = b.n_pcm / 2 - RATE / 4;
	double v = at_hz(b.pcm + mid, RATE / 2, L_HZ), under = -200;
	for (double hz = 60; hz <= 300; hz += 4) { double x = at_hz(b.pcm + mid, RATE / 2, hz); if (x > under) under = x; }
	T_CHECK_MSG(v > -24 && v < -14, "%.1f dBFS of the voice", v);
	T_CHECK_MSG(under < v - 35, "%.1f dBFS below 300 Hz, the voice has %.1f", under, v);
	double sent_under = -200;
	for (double hz = 262; hz <= 298; hz += 4) { double x = at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, hz); if (x > sent_under) sent_under = x; }
	T_CHECK_MSG(sent_under > -60, "%.1f dBFS of data went out: there was nothing to take away", sent_under);
	T_CASE("the emphasis is taken back as well: a high tone is as loud as a low one");
	double level[2];
	for (int k = 0; k < 2; k++) {
		clear();
		link_talks(0, k ? 2500 : 500, 1500); run(1500);
		level[k] = at_hz(b.pcm + b.n_pcm / 2 - RATE / 4, RATE / 2, k ? 2500 : 500);
	}
	T_CHECK_MSG(fabs(level[0] - level[1]) < 5, "%.1f and %.1f dBFS", level[0], level[1]);
	T_CASE("nor is it set where the map has one for the talkgroup, whichever is selected meanwhile; a link still has it");
	R.cfg.ctcss.map = true;
	ctcss_entry_t line = { .set = true, .tg = 8 };
	snprintf(line.link, sizeof line.link, "svxlink");
	config_ctcss_put(&R.cfg.ctcss, mapped, &line);
	run(100);
	clear();
	link_talks(0, L_HZ, 1000);
	T_EQ(rig_tx_tone(&R), mapped);
	run(1500);
	T_CHECK_MSG(at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, map_hz) > -20 && at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, own_hz) < -40, "%.1f and %.1f dBFS",
	            at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, map_hz), at_hz(dac + n_dac / 2 - RATE / 4, RATE / 2, own_hz));
	clear();
	YES(&a, KEY);
	speak(&a, A_HZ, 400);
	T_EQ(rig_tx_tone(&R), 0);
	YES(&a, "{\"id\":\"9\",\"cmd\":\"select\",\"slot\":2,\"target\":91}");       /* BrandMeister: not in the map */
	speak(&a, A_HZ, 400);
	T_EQ(rig_tx_tone(&R), 0);
	YES(&a, UNKEY);
	OFF_AIR();
	run(1500);
	T_CASE("a local over without the tone is still kept from the links");
	clear();
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= (int)(sizeof rf / sizeof rf[0]); i += PERIOD) step(rf + i);
	rig_squelch(&R, false);
	run(1500);
	T_EQ(out.sent, 0);
	port_down();
	down();
}

/* ---- without the radio: a program that has none to give ---- */
static void no_radio(void)
{
	card(WM, 3);
	up(CODEC_WM8960, true);
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	radioctl_set_control(C, ctl);
	T_CASE("a control port that was given no radio refuses both");
	app_open(&a);
	YES(&a, LOGIN);
	REFUSED(&a, REMOTE, "no radio");
	REFUSED(&a, KEY, "no session: remote first");
	NO("remote " ID, "no way in for a remote operator");
	T_CHECK(!control_remote_keyed(ctl) && !control_remote_keyed(NULL));
	stop();
}

/* ---- the page, as the control port gives it out ---- */
static char   got[1 << 18];
static size_t n_got;
/* the status of this address, and the whole answer in got; 0: it did not come to an end */
static int fetch(const char *address)
{
	struct sockaddr_in to = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	char ask[300];
	ssize_t g = -1;
	int n = snprintf(ask, sizeof ask, "GET %s HTTP/1.1\r\nHost: x\r\n\r\n", address), fd = socket(AF_INET, SOCK_STREAM, 0);
	inet_pton(AF_INET, "127.0.0.1", &to.sin_addr);
	if (connect(fd, (struct sockaddr *)&to, sizeof to) != 0 || write(fd, ask, (size_t)n) != n) { perror("fetch"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	n_got = 0;
	for (int i = 0; i < 100 && g != 0; i++) {
		step(NULL);
		while ((g = read(fd, got + n_got, sizeof got - 1 - n_got)) > 0) n_got += (size_t)g;
	}
	got[n_got] = '\0';
	close(fd);
	return g == 0 && !strncmp(got, "HTTP/1.0 ", 9) ? atoi(got + 9) : 0;
}
/* is it this file, and of that type? */
static bool is_file(const char *file, const char *type)
{
	static char want[1 << 18];
	char where[300], line[100];
	const char *body = strstr(got, "\r\n\r\n");
	snprintf(where, sizeof where, "../../web/%s", file);
	FILE *f = fopen(where, "rb");
	if (!f || !body) { if (f) fclose(f); return false; }
	size_t n = fread(want, 1, sizeof want, f);
	fclose(f);
	snprintf(line, sizeof line, "\r\nContent-Type: %s\r\n", type);
	body += 4;
	return n > 0 && n == n_got - (size_t)(body - got) && !memcmp(want, body, n) && strstr(got, line) && strstr(got, "\r\nCache-Control: no-store\r\n");
}

static void the_page(void)
{
	static const char *const FILES[][2] = {
		{ "app/style.css", "text/css; charset=utf-8" }, { "app/app.js", "text/javascript; charset=utf-8" },
		{ "app/ptt.js", "text/javascript; charset=utf-8" }, { "app/sound.js", "text/javascript; charset=utf-8" }, { "app/worklet.js", "text/javascript; charset=utf-8" },
		{ "app/sw.js", "text/javascript; charset=utf-8" }, { "app/manifest.webmanifest", "application/manifest+json" }, { "app/icon.svg", "image/svg+xml" },
		{ "app/icon-180.png", "image/png" }, { "app/icon-192.png", "image/png" }, { "app/icon-512.png", "image/png" }, { "app/icon-full-512.png", "image/png" },
	};
	start();
	T_CASE("without a web_root there is no page, as there is no dashboard");
	T_EQ(fetch("/app/"), 404);
	T_EQ(fetch("/"), 404);

	T_CASE("/app/ and its files, for anybody, with the type that a browser wants");
	snprintf(R.cfg.control.web_root, sizeof R.cfg.control.web_root, "../../web");
	T_EQ(fetch("/app"), 308);
	T_CHECK_MSG(strstr(got, "\r\nLocation: /app/\r\n"), "%s", got);        /* its files are named from there */
	T_EQ(fetch("/app/"), 200);
	T_CHECK(is_file("app/index.html", "text/html; charset=utf-8"));
	T_EQ(fetch("/app/?from=home"), 200);
	T_CHECK(is_file("app/index.html", "text/html; charset=utf-8"));
	for (size_t i = 0; i < sizeof FILES / sizeof FILES[0]; i++) {
		char name[100];
		snprintf(name, sizeof name, "/%s", FILES[i][0]);
		T_CHECK_MSG(fetch(name) == 200 && is_file(FILES[i][0], FILES[i][1]), "%s: %.200s", name, got);
	}
	T_EQ(fetch("/"), 200);
	T_CHECK(is_file("index.html", "text/html; charset=utf-8"));

	T_CASE("and nothing else by that way");
	T_EQ(fetch("/app/../index.html"), 400);
	T_EQ(fetch("/app/../../Makefile"), 400);
	T_EQ(fetch("/app/%2e%2e/index.html"), 404);
	T_EQ(fetch("/app/nothing.js"), 404);
	T_EQ(fetch("/app/icon.svg/"), 404);
	T_EQ(fetch("/application"), 404);

	T_CASE("the limits of the channel, for who is signed in");
	app_open(&a);
	#define ASK "{\"id\":\"5\",\"cmd\":\"get_config\",\"section\":\"radio\"}"
	T_CHECK_MSG(strstr(say(&a, ASK), "\"ok\":false"), "%s", a.reply);
	YES(&a, LOGIN);
	T_CHECK_MSG(strstr(say(&a, ASK), "\"min_hz\":430000000,\"max_hz\":440000000,\"own_limits\":false"), "%s", a.reply);
	R.cfg.radios[0].freq_min_hz = 433000000;
	T_CHECK_MSG(strstr(say(&a, ASK), "\"min_hz\":433000000,\"max_hz\":440000000,\"own_limits\":true"), "%s", a.reply);
	R.cfg.radios[0].freq_min_hz = 0;
	R.cfg.control.web_root[0] = '\0';
	stop();
}

int main(void)
{
	alarm(1200);                                    /* something waits for what does not come: a failure, not a wait */
	signal(SIGPIPE, SIG_IGN);
	(void)TI, (void)writes;                         /* of page.h, for the tests of the levels */
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);

	n_voice = sig_wav("cmu_us_clb_arctic_a0003.wav", &voice);
	if (n_voice < 2 * RATE) { fprintf(stderr, "no speech\n"); return 2; }
	for (int i = 0; i < 2 * RATE; i++) rf[i] = voice[i];
	sig_tone(rf + 2 * RATE, 2 * RATE, R_HZ, -20);

	who_may();
	one_over();
	one_talker();
	a_beep();
	radio_first();
	not_the_receivers();
	no_key_for_ever();
	not_for();
	odd_packets();
	behind();
	on_its_way();
	tones();
	no_radio();
	the_page();

	free(voice);
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("remote");
}
