/* test_rssi.c — the S-meter's readings around the squelch. The module is asked how strong the signal is while the squelch is open,
 * and answers over a slow serial line: the carrier it was asked about can be gone by then, or another one be there. What is told to who
 * looks (the events, and the snapshot for who comes later) is about the carrier that is there now, or there is none.
 *
 * The real radio.c, serial_worker.c, sa818.c, engine.c and control.c; turn() does with them what main.c does. The module is a thread
 * on a pseudo-terminal, so the waiting in here is real.
 *
 * With -DT_OLD_RSSI it does what main.c did before this, on a source tree from then (make rssi-red). */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "sa818.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 18939

static rig_t            R;
static control_t       *ctl;
static module_t         M;
static serial_worker_t *sw;
static int              fd;
static char             said[200000];      /* since fresh(), without the snapshots */
static char             snap[60000];       /* the last snapshot */
static int              results;

static void hear(void)
{
	static char raw[100000];
	static size_t n;
	ssize_t g;
	while ((g = read(fd, raw + n, sizeof raw - 1 - n)) > 0) {
		n += (size_t)g;
		raw[n] = '\0';
		char *from = raw, *end;
		while ((end = strchr(from, '\n'))) {
			*end = '\0';
			size_t l = strlen(said);
			if (strstr(from, "\"type\":\"state\"")) snprintf(snap, sizeof snap, "%.50000s", from);
			else snprintf(said + l, sizeof said - l, "%.400s\n", from);
			from = end + 1;
		}
		n -= (size_t)(from - raw);
		memmove(raw, from, n + 1);
	}
}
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

/* the part of main.c's loop that has to do with it */
static void turn(void)
{
	sw_result_t res;
	while (serial_worker_get_result(sw, &res) == 0) {
		results++;
		radio_on_serial_result(R.mgr, &res);
#ifdef T_OLD_RSSI
		if (res.type == SW_RSSI && res.status == 0) control_push_rssi(ctl, res.radio_idx, res.rssi, true);
#else
		if (radio_rssi_now(R.mgr, &res)) control_push_rssi(ctl, res.radio_idx, res.status == 0 ? res.rssi : -1, true);
#endif
	}
	rig_period(&R, NULL);
	control_tick(ctl, rig_now);
	served();
}
static void squelch(bool open)
{
	rig_squelch(&R, open);
	if (!open) control_push_rssi(ctl, 0, -1, false);
	served();
}
static void ask(void)                        /* and it gets there */
{
	int was = M.asked;
	radio_request_rssi(R.mgr, 0);
	T_WAIT(M.asked > was, 2000);
	T_CHECK(M.asked > was);
}
static void answered(int n) { T_WAIT((turn(), results >= n), 6000); T_EQ(results, n); }
static void fresh(void) { served(); said[0] = '\0'; results = 0; }

static int count(const char *what) { int n = 0; for (const char *p = said; (p = strstr(p, what)); p++) n++; return n; }
static const char *last(void)                /* the last word about it */
{
	static char l[300];
	const char *p = NULL;
	for (const char *q = said; (q = strstr(q, "{\"type\":\"rssi\"")); q++) p = q;
	snprintf(l, sizeof l, "%.200s", p ? p : "");
	char *e = strchr(l, '\n');
	if (e) *e = '\0';
	return l;
}
static const char *look(void)                /* what somebody is told who comes now */
{
	static char t[60];
	served();
	snap[0] = '\0';
	control_push_state(ctl);
	T_WAIT((served(), snap[0]), 1000);
	const char *p = strstr(snap, "\"cos_open\":");
	snprintf(t, sizeof t, "%.40s", p ? p : "");
	char *e = strstr(t, ",\"smeter");
	if (e) *e = '\0';
	return t;
}
#define IS(text, want) do { const char *t_ = (text); T_CHECK_MSG(strstr(t_, want), "%s, not %s", t_, want); } while (0)
#define NOTHING "\"rssi\":-1,\"cos_open\":false"

static void up(void)
{
	rig_defaults(&R.cfg);
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	rig_start(&R, sw, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	if (write(fd, "{\"cmd\":\"nothing\"}\n", 18) != 18) exit(2);
	for (int i = 0; i < 100; i++) turn();
	fresh();
}
static void down(void)
{
	control_free(ctl);
	close(fd);
	rig_stop(&R);
}

static void steady(void)
{
	T_CASE("a carrier, and how strong it is");
	up();
	M.rssi_ms = 0;
	IS(look(), "\"cos_open\":false,\"rssi\":-1");
	squelch(true);
	IS(look(), "\"cos_open\":true,\"rssi\":-1");              /* nobody knows yet */
	static const int IT[] = { 79, 120, 120, 0, 255, 100 };
	for (int i = 0; i < 6; i++) {
		char want[60];
		fresh();
		M.rssi = IT[i];
		ask();
		answered(1);
		snprintf(want, sizeof want, "\"rssi\":%d,\"cos_open\":true", IT[i]);
		IS(last(), want);                                  /* as the module said it */
		T_EQ(count("\"type\":\"rssi\""), 1);
		snprintf(want, sizeof want, "\"cos_open\":true,\"rssi\":%d", IT[i]);
		IS(look(), want);
	}
	T_CASE("it closes: nothing at once, and nothing after it");
	fresh();
	squelch(false);
	IS(last(), NOTHING);
	for (int i = 0; i < 50; i++) turn();
	T_EQ(count("\"cos_open\":true"), 0);
	IS(look(), "\"cos_open\":false,\"rssi\":-1");
	down();
}

/* What the owner saw: the meter at S9+60, IDLE, and nobody there. */
static void too_late(void)
{
	T_CASE("the answer comes after the squelch has closed");
	up();
	squelch(true);
	M.rssi = 120;
	M.rssi_ms = 150;
	ask();
	squelch(false);
	answered(1);
	for (int i = 0; i < 10; i++) turn();
	IS(last(), NOTHING);
	T_EQ(count("\"rssi\":120"), 0);
	IS(look(), "\"cos_open\":false,\"rssi\":-1");

	T_CASE("... and another carrier is there by then: not its strength");
	fresh();
	squelch(true);
	ask();
	squelch(false);
	M.rssi = 85;
	squelch(true);
	answered(1);
	T_EQ(count("\"rssi\":120"), 0);
	IS(look(), "\"cos_open\":true,\"rssi\":-1");
	ask();
	answered(2);
	IS(last(), "\"rssi\":85,\"cos_open\":true");

	T_CASE("... closed and open again before anybody looked");
	fresh();
	M.rssi = 120;
	ask();
	rig_squelch_blink(&R);
	answered(1);
	T_EQ(count("\"rssi\":120"), 0);
	M.rssi = 90;
	ask();
	answered(2);
	IS(last(), "\"rssi\":90,\"cos_open\":true");

	T_CASE("several were under way");
	fresh();
	M.rssi = 120;
	for (int i = 0; i < 4; i++) radio_request_rssi(R.mgr, 0);
	squelch(false);
	answered(4);
	IS(last(), NOTHING);
	T_EQ(count("\"rssi\":120"), 0);

	T_CASE("what the network sends out meanwhile changes nothing about that");
	fresh();
	M.rssi = 120;
	squelch(true);
	ask();
	squelch(false);
	uint8_t pkt[4] = { 0xF8, 0xFF, 0xFE, 0 };
	for (int i = 0; i < 40 && results < 1; i++) { engine_on_net_audio(R.eng, pkt, 3, 0); turn(); t_msleep(10); }
	T_EQ(results, 1);
	T_EQ(engine_state(R.eng), ENG_TX);
	IS(last(), NOTHING);
	T_EQ(count("\"rssi\":120"), 0);
	T_EQ(count("\"state\":\"tx\",\"cos_open\":false"), 1);
	IS(look(), "\"cos_open\":false,\"rssi\":-1");
	down();
}

static void no_answer(void)
{
	T_CASE("the module says nothing any more: no reading, and not the last one for ever");
	up();
	M.rssi_ms = 0;
	squelch(true);
	M.rssi = 110;
	ask();
	answered(1);
	IS(last(), "\"rssi\":110,\"cos_open\":true");
	M.rssi = -1;
	ask();
	answered(2);
	IS(last(), "\"rssi\":-1,\"cos_open\":true");
	IS(look(), "\"cos_open\":true,\"rssi\":-1");
	M.rssi = 108;
	ask();
	answered(3);
	IS(last(), "\"rssi\":108,\"cos_open\":true");

	T_CASE("whoever asks for it: without a carrier there is no reading");
	squelch(false);
	fresh();
	control_push_rssi(ctl, 0, 120, true);
	served();
	T_EQ(count("\"cos_open\":true"), 0);
	T_EQ(count("\"rssi\":120"), 0);
	IS(look(), "\"cos_open\":false,\"rssi\":-1");

	T_CASE("... nor who asks when it has only just closed, and nobody has been told yet");
	fresh();
	M.rssi = 112;
	squelch(true);
	ask();
	answered(1);
	IS(look(), "\"cos_open\":true,\"rssi\":112");
	rig_squelch(&R, false);
	IS(look(), "\"cos_open\":false,\"rssi\":-1");
	down();
}

/* Every answer can be heard in what is received (issue #12): not one more than it takes. */
static void once(void)
{
	T_CASE("the module is asked once for every opening of the squelch");
	up();
	M.rssi = 101;
	M.rssi_ms = 0;
	int was = M.asked;
	for (int i = 0; i < 20; i++) { radio_rssi_once(R.mgr, 0); turn(); }
	T_EQ(M.asked, was);                                        /* nobody there */
	squelch(true);
	radio_rssi_once(R.mgr, 0);
	answered(1);
	IS(last(), "\"rssi\":101,\"cos_open\":true");
	for (int i = 0; i < 100; i++) { radio_rssi_once(R.mgr, 0); turn(); }
	t_msleep(50);
	T_EQ(M.asked, was + 1);
	IS(look(), "\"cos_open\":true,\"rssi\":101");              /* and that stays what it is */

	T_CASE("... and again for the next one, also when nobody saw it close");
	fresh();
	squelch(false);
	M.rssi = 95;
	squelch(true);
	radio_rssi_once(R.mgr, 0);
	answered(1);
	IS(last(), "\"rssi\":95,\"cos_open\":true");
	M.rssi = 88;
	rig_squelch_blink(&R);
	radio_rssi_once(R.mgr, 0);
	answered(2);
	IS(last(), "\"rssi\":88,\"cos_open\":true");
	T_EQ(M.asked, was + 3);
	down();
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0000,8,0000") != 0) { perror("module"); return 2; }
	sa818_t *dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	steady();
	too_late();
	no_answer();
	once();
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	return t_done("rssi");
}
