/* test_smeter.c — what the S-meter on the dashboard is read for ("smeter dummy" or "smeter external" on
 * the Radio page's socket): set and told by the real radioctl.c and control.c, on rig.c. It is a way to
 * show a number: no module, codec, squelch or transmitter hears of it, and what the owner calibrated
 * the dummy load with stays. What the page makes of it is tests/web/smeter_test.js. */
#include "t.h"
#include "rig.h"
#include "control.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>

#include "page.h"

#define PORT 18933

static char said[65536];

static int tcp(void)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
	int fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	return fd;
}

/* some turns of main.c's loop with the control port in it: said = what it told fd meanwhile */
static void control_run(control_t *c, int fd, int turns)
{
	size_t l = 0;
	said[0] = '\0';
	for (int i = 0; i < turns; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(c);
		int k = control_client_fds(c, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(c, fds[j]);
		turn(NULL);
		control_tick(c, rig_now);
		ssize_t g;
		while (l < sizeof said - 1 && (g = read(fd, said + l, sizeof said - 1 - l)) > 0) l += (size_t)g;
		said[l] = '\0';
	}
}
static int count(const char *what) { int n = 0; for (const char *p = said; (p = strstr(p, what)); p++) n++; return n; }

static void said_and_kept(void)
{
	const radio_config_t *r = &R.cfg.radios[0];
	card(TI, 6);
	up(CODEC_TI3204, true);
	int sets = M.sets, w = writes();
	T_CASE("it is for the dummy load when nobody said otherwise");
	T_CHECK(r->smeter_notenna2);
	OK("get");
	T_CHECK_MSG(strstr(reply, "\"smeter\":{\"profile\":\"dummy\",\"lo\":79,\"hi\":100}"), "%s", reply);
	OK("smeter dummy");
	T_CHECK_MSG(strstr(reply, "\"changed\":false,\"key\":\"smeter_notenna2\",\"value\":\"true\""), "%s", reply);

	T_CASE("the other one, and what the dummy load was calibrated with stays");
	R.cfg.radios[0].smeter_rssi_lo = 63;
	R.cfg.radios[0].smeter_rssi_hi = 117;
	OK("smeter external");
	T_CHECK_MSG(strstr(reply, "\"changed\":true,\"key\":\"smeter_notenna2\",\"value\":\"false\""), "%s", reply);
	T_CHECK(!r->smeter_notenna2);
	T_EQ(r->smeter_rssi_lo, 63); T_EQ(r->smeter_rssi_hi, 117);
	OK("get");
	T_CHECK_MSG(strstr(reply, "\"smeter\":{\"profile\":\"external\",\"lo\":63,\"hi\":117}"), "%s", reply);
	OK("smeter external"); T_CHECK_MSG(strstr(reply, "\"changed\":false"), "%s", reply);
	OK("smeter dummy"); T_CHECK(r->smeter_notenna2);
	T_EQ(r->smeter_rssi_lo, 63); T_EQ(r->smeter_rssi_hi, 117);

	T_CASE("nothing else is one of the two");
	static const char *const bad[] = { "smeter", "smeter ", "smeter 1", "smeter true", "smeter notenna2", "smeter dummyload", "smeter Dummy",
		"smeter external 1", "smeter external ", "smeter  external", "smeter dummy external", "smeters dummy" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) NO(bad[i], "Bad request");
	T_CHECK(r->smeter_notenna2);

	T_CASE("it waits for nothing, and nothing waits for it");
	T_CHECK_MSG(!engine_busy(R.eng, rig_now), "busy: %s", engine_busy(R.eng, rig_now));
	OK("smeter external");
	T_CHECK_MSG(!engine_busy(R.eng, rig_now), "busy: %s", engine_busy(R.eng, rig_now));      /* not a use of the radio */
	rig_squelch(&R, true);
	OK("smeter dummy");
	T_EQ(engine_state(R.eng), ENG_RX);
	rig_squelch(&R, false); rig_idle(&R, 3000);
	OK("test-start " ID); T_CHECK(out.keyed);
	int keyings = out.keyings;
	OK("smeter external");
	T_CHECK(out.keyed); T_EQ(out.keyings, keyings);
	OK("test-stop"); rig_idle(&R, 1000); T_CHECK(!out.keyed);
	T_CASE("no module, codec or transmitter hears of it");
	T_EQ(M.sets, sets); T_EQ(writes(), w); T_EQ(out.keyings, keyings);
	T_EQ(r->squelch, 3); T_EQ(r->ctcss_rx, 12);
	down();
}

static void everybody_is_told(void)
{
	T_CASE("who looks at the dashboard is told at once");
	card(WM, 3);
	up(CODEC_WM8960, false);
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	control_t *c = control_new(&R.cfg, R.eng, R.audio);
	if (!c) { t_log_dump(); exit(2); }
	int fd = tcp();
	if (write(fd, "{\"cmd\":\"nothing\"}\n", 18) != 18) T_CHECK(false);
	control_run(c, fd, 20);
	T_CHECK_MSG(strstr(said, "\"smeter_notenna2\":true,\"smeter_rssi_lo\":79,\"smeter_rssi_hi\":100"), "%s", said);
	control_run(c, fd, 50);
	T_EQ(count("\"type\":\"state\""), 0);               /* nothing changed */
	OK("smeter external");
	control_run(c, fd, 5);
	T_EQ(count("\"type\":\"state\""), 1);
	T_CHECK_MSG(strstr(said, "\"smeter_notenna2\":false,\"smeter_rssi_lo\":79,\"smeter_rssi_hi\":100"), "%s", said);
	OK("smeter external");
	control_run(c, fd, 50);
	T_EQ(count("\"type\":\"state\""), 0);               /* it was that already */
	T_CASE("also of what the hotspot's own page changes there");
	R.cfg.radios[0].smeter_rssi_hi = 110;               /* set_config on the control port does just this */
	control_run(c, fd, 5);
	T_EQ(count("\"type\":\"state\""), 1);
	T_CHECK_MSG(strstr(said, "\"smeter_rssi_hi\":110"), "%s", said);
	control_run(c, fd, 50);
	T_EQ(count("\"type\":\"state\""), 0);
	T_CASE("a channel as before");
	T_EQ(out.keyings, 0);
	control_free(c);
	close(fd);
	down();
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	said_and_kept();
	everybody_is_told();
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	return t_done("smeter");
}
