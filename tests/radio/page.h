/* page.h — the Radio page's end of the socket, on rig.c: for test_radio.c and test_cal.c. */
#ifndef SMARTSPOT_TEST_PAGE_H
#define SMARTSPOT_TEST_PAGE_H

#include "t.h"
#include "rig.h"
#include "levels.h"
#include "radioctl.h"
#include "sa818.h"

#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#define ID  "0123456789abcdef0123456789abcdef"
#define ID2 "ffffffffffffffffffffffffffffffff"

static rig_t       R;
static radioctl_t *C;
static module_t    M;
static sa818_t    *dev;
static serial_worker_t *sw;
static char        path[200];
static char        reply[4096];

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
static void card(rig_ctl_t *k, int n) { rig_ctls = k; rig_n_ctls = n; }
static int  writes(void) { int w = 0; for (int i = 0; i < rig_n_ctls; i++) w += rig_ctls[i].writes; return w; }

static void up(codec_t codec, bool test_on)
{
	rig_defaults(&R.cfg);
	R.gate = true;
	R.cfg.audio.output_test = test_on;
	R.cfg.radios[0].ctcss_rx = 12;          /* an owner's RX tone and squelch: stay */
	R.cfg.radios[0].squelch = 3;
	R.cfg.radios[0].ctcss_tx = 12;
#ifdef CFG_CTCSS_TONES
	R.cfg.ctcss.software = false;           /* ... made and found by the module itself here; in software: test_ctcss.c */
#endif
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	rig_start(&R, sw, dev);
	snprintf(path, sizeof path, "%s/radio.sock", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", codec);
	if (!C) { t_log_dump(); exit(2); }
	rig_idle(&R, 400);
	rig_clear();
}
static void down(void) { radioctl_free(C); rig_stop(&R); }

/* one turn of main.c's loop, 20 ms */
static void turn(const int16_t *pcm)
{
	struct pollfd f[RADIOCTL_MAX_FDS];
	sw_result_t res;
	int n = radioctl_fds(C, f);
	if (poll(f, (nfds_t)n, 0) > 0)
		for (int i = 0; i < n; i++)
			if (f[i].revents) radioctl_on_ready(C, f[i].fd);
	while (sw && serial_worker_get_result(sw, &res) == 0) {
		radio_on_serial_result(R.mgr, &res);
		radioctl_on_serial_result(C, &res);
	}
	radioctl_tick(C, rig_now);
	rig_period(&R, pcm);
}

static int client(const char *line)
{
	struct sockaddr_un a = { .sun_family = AF_UNIX };
	snprintf(a.sun_path, sizeof a.sun_path, "%.100s", path);
	int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { close(fd); return -1; }
	if (line && write(fd, line, strlen(line)) < 0) { close(fd); return -1; }
	return fd;
}
/* what it says before it hangs up; reply is "" when it said nothing */
static const char *hear(int fd, int turns)
{
	size_t n = 0;
	reply[0] = '\0';
	for (int i = 0; i < turns; i++) {
		turn(NULL);
		ssize_t k = read(fd, reply + n, sizeof reply - 1 - n);
		if (k == 0) break;
		if (k > 0) { n += (size_t)k; reply[n] = '\0'; continue; }
		if (i > 3) t_msleep(5);
	}
	close(fd);
	return reply;
}
static const char *ask(const char *line)
{
	char l[200];
	snprintf(l, sizeof l, "%s\n", line);
	int fd = client(l);
	return fd < 0 ? "" : hear(fd, 3000);
}
#define OK(line)      T_CHECK_MSG(strstr(ask(line), "\"ok\":true") == reply + 1, "%s: %s", line, reply)
#define NO(line, why) T_CHECK_MSG(strstr(ask(line), "\"ok\":false") && strstr(reply, why), "%s: %s", line, reply)

#endif
