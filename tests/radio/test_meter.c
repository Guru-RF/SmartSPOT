/* test_meter.c — the audio meter of the Control page and listening to it: the measurement (meter.c), the two taps of the
 * audio thread (audio.c), and what the control port gives to whom (control.c), on rig.c. Every sound is made here.
 *
 *   in   what the sound card's converter gives: tones at the middle of a band of their own (A, 1062.5 Hz)
 *   out  what is given to the transmitter: an announcement with another one in it (B, 2562.5 Hz)
 *
 * With -DT_NO_METER it builds on a source tree from before the meter (make meter-red): what asks the control port then fails.
 * With -DT_OLD_METER on one with the meter as it was first (make auto-red): DC and hum were measured, it told ten times a
 * second, and who listened had to say to which of the two.
 * With -DT_OLD_CLIP on one where what goes to the transmitter counted as clipped from 32700 up, as what comes in does
 * (make rail-red).
 * As it was on the earlier source (make cut-red): there a sample that went to the transmitter at the end of the scale counted as
 * clipped, whoever made it so. Now that is what the program itself cut when it mixed, counted where it does it, and the
 * samples at the ends are told beside it ("full_scale"). */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "opus_codec.h"
#ifndef T_NO_METER
#include "meter.h"
#endif
#ifdef T_OLD_METER
#define meter_new(rate, from) meter_new(rate)
#define METER_HUM_HZ 200.0
#endif
#if defined T_OLD_METER || defined T_OLD_CLIP
#define meter_clip_at(m, low, high) ((void)(m))      /* there was one limit, for both sides */
#endif

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/tcp.h>
#include <sys/socket.h>

#include "page.h"

#define PORT   18935
#define LOOP   (2 * RATE)      /* both tones come round after two seconds, without a step */
#define BAND   125.0
#define A_HZ   1062.5          /* the middle of band 8  */
#define A_BAND 8
#define B_HZ   2562.5          /* the middle of band 20 */
#define B_BAND 20

/* ---- a browser: a WebSocket to the control port ---- */
typedef struct {
	int      fd;
	bool     dead;             /* the other side closed it */
	uint8_t  raw[1 << 20];
	size_t   n;
	char     last[65536];      /* the last meter message */
	int      meters, states, levels;
	int      clips[2], clipped[2];     /* of "in" and "out": messages that count any, and all those samples together */
	int      fulls, full;      /* the same of "out"'s samples at the ends of the scale ("full_scale") */
	int      rx_clipped;       /* ... and what the Radio page's own level counted */
	char     reply[2048];      /* the last answer to a command */
	char     listen[512];      /* the last {"type":"listen"} */
	int      listens;
	int16_t  pcm[RATE * 30];   /* what it was given to play */
	int      n_pcm, blocks, odd;
	int16_t  of[2][RATE * 5];  /* ... the same by side, as each block says */
	int      n_of[2], turned;  /* how often the next block was of the other side */
	uint32_t seq;              /* of the last block */
	int      gaps;
	int      stream, src;
} web_t;

static web_t web, other;
static control_t *ctl;
static double num(const web_t *w, const char *which, const char *key);

static void web_send(web_t *w, const char *text)
{
	uint8_t f[600];
	size_t n = strlen(text), h = 2;
	f[0] = 0x81;
	if (n < 126) f[1] = (uint8_t)(0x80 | n);
	else { f[1] = 0xFE; f[2] = (uint8_t)(n >> 8); f[3] = (uint8_t)n; h = 4; }
	memset(f + h, 0, 4);                              /* masked with nothing */
	memcpy(f + h + 4, text, n);
	if (write(w->fd, f, h + 4 + n) != (ssize_t)(h + 4 + n)) w->dead = true;
}

static void web_frame(web_t *w, int op, const uint8_t *p, size_t n)
{
	static char s[65536];
	if (op == 2) {                                    /* sound: version, source, stream (2), number (4), samples */
		if (n < 10 || p[0] != 1) { w->odd++; return; }
		uint32_t seq = (uint32_t)p[4] | (uint32_t)p[5] << 8 | (uint32_t)p[6] << 16 | (uint32_t)p[7] << 24;
		int stream = p[2] | p[3] << 8;
		if (stream == w->stream && w->blocks && seq != w->seq + 1) w->gaps++;
		if (stream == w->stream && w->blocks && p[1] != w->src) w->turned++;
		for (size_t i = 8, k = p[1] & 1; i + 1 < n && w->n_of[k] < RATE * 5; i += 2)
			w->of[k][w->n_of[k]++] = (int16_t)(p[i] | p[i + 1] << 8);
		w->stream = stream; w->src = p[1]; w->seq = seq; w->blocks++;
		for (size_t i = 8; i + 1 < n && w->n_pcm < (int)(sizeof w->pcm / sizeof w->pcm[0]); i += 2)
			w->pcm[w->n_pcm++] = (int16_t)(p[i] | p[i + 1] << 8);
		return;
	}
	if (op != 1 || n >= sizeof s) return;
	memcpy(s, p, n);
	s[n] = '\0';
	if (strstr(s, "\"type\":\"meter\"")) {
		w->meters++;
		snprintf(w->last, sizeof w->last, "%s", s);
		for (int k = 0; k < 2; k++) {
			int c = (int)num(w, k ? "out" : "in", "clipped");
			if (c > 0) { w->clips[k]++; w->clipped[k] += c; }
		}
		int f = (int)num(w, "out", "full_scale");
		if (f > 0) { w->fulls++; w->full += f; }
	}
	else if (strstr(s, "\"type\":\"state\"")) w->states++;
	else if (strstr(s, "\"type\":\"level\"")) { w->levels++; w->rx_clipped += atoi(strstr(s, "\"clipped\":") + 10); }
	else if (strstr(s, "\"type\":\"listen\"")) { w->listens++; snprintf(w->listen, sizeof w->listen, "%.500s", s); }
	else if (strstr(s, "\"ok\":")) snprintf(w->reply, sizeof w->reply, "%.2000s", s);
}

static void web_read(web_t *w)
{
	ssize_t g;
	while ((g = read(w->fd, w->raw + w->n, sizeof w->raw - w->n)) > 0) {
		w->n += (size_t)g;
		for (;;) {
			size_t n = w->n > 1 ? w->raw[1] & 0x7F : 0, h = 2;
			if (w->n < 2) break;
			if (n == 126) { if (w->n < 4) break; n = (size_t)w->raw[2] << 8 | w->raw[3]; h = 4; }
			if (w->n < h + n) break;
			web_frame(w, w->raw[0] & 0x0F, w->raw + h, n);
			memmove(w->raw, w->raw + h + n, w->n - h - n);
			w->n -= h + n;
		}
	}
	if (g == 0) w->dead = true;
}

/* one turn of main.c's loop, 20 ms, with the control port in it; this period (or NULL) comes in */
static void step(const int16_t *period)
{
	int fds[CONTROL_MAX_CLIENTS];
	bool want[CONTROL_MAX_CLIENTS];
	control_on_accept(ctl);
	int k = control_client_fds(ctl, fds, want);
	for (int j = 0; j < k; j++) {
		control_on_client_readable(ctl, fds[j]);
		if (want[j]) control_on_client_writable(ctl, fds[j]);
	}
	turn(period);
	control_tick(ctl, rig_now);
	if (web.fd > 0) web_read(&web);
	if (other.fd > 0) web_read(&other);
}

/* the program does something else for that long and does not get round to the control port; the sound card goes on */
static void held_up(const int16_t *loop, int turns) { for (int i = 0; i < turns; i++) turn(loop + i * PERIOD % LOOP); }

/* some of them; `loop` (or NULL) are two seconds that come in over and over, going on where they were the last time */
static void run(const int16_t *loop, int turns)
{
	static int at;
	for (int i = 0; i < turns; i++, at = (at + PERIOD) % LOOP)
		step(loop ? loop + at : NULL);
}

static int tcp(int rcvbuf)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT) };
	inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
	int fd = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);     /* the test's clock runs faster than the real one */
	if (rcvbuf) setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &rcvbuf, sizeof rcvbuf);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	return fd;
}

static void web_open(web_t *w)
{
	static const char ask[] = "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
		"Sec-WebSocket-Key: c21hcnRzcG90LXNldHVwLQ==\r\nSec-WebSocket-Version: 13\r\n\r\n";
	char head[1024];
	size_t n = 0;
	memset(w, 0, sizeof *w);
	int fd = tcp(0);
	if (write(fd, ask, sizeof ask - 1) != (ssize_t)sizeof ask - 1) exit(2);
	run(NULL, 1);
	while (n < sizeof head - 1 && (n < 4 || memcmp(head + n - 4, "\r\n\r\n", 4))) if (read(fd, head + n, 1) == 1) n++; else exit(2);
	fcntl(fd, F_SETFL, O_NONBLOCK);
	w->fd = fd;
	run(NULL, 1);
}
static void web_close(web_t *w) { if (w->fd > 0) close(w->fd); w->fd = 0; run(NULL, 2); }

/* a number out of the last meter message: side "in" or "out" */
static const char *side(const web_t *w, const char *which)
{
	char k[16];
	snprintf(k, sizeof k, "\"%s\":{", which);
	const char *p = strstr(w->last, k);
	return p ? p : "";
}
static double num(const web_t *w, const char *which, const char *key)
{
	char k[32];
	snprintf(k, sizeof k, "\"%s\":", key);
	const char *p = strstr(side(w, which), k);
	return p ? atof(p + strlen(k)) : -999;
}
static bool state(const web_t *w, const char *which, const char *is)
{
	char k[40];
	snprintf(k, sizeof k, "\"state\":\"%s\"", is);
	const char *p = side(w, which), *e = strchr(p, '}');
	const char *f = strstr(p, k);
	return f && e && f < e;
}
/* its 64 bands; how many there were (0: none in this message) */
static int bands(const web_t *w, const char *which, int *b)
{
	const char *p = side(w, which), *e = strchr(p, '}');
	p = strstr(p, "\"bands\":[");
	if (!p || !e || p > e) return 0;
	p += 9;
	int n = 0;
	for (char *q; n < 64; n++) { b[n] = (int)strtol(p, &q, 10); if (q == p) break; p = q; if (*p != ',') { n++; break; } p++; }
	return *p == ']' ? n : -1;
}
static int top(const int *b) { int t = 0; for (int i = 1; i < 64; i++) if (b[i] > b[t]) t = i; return t; }

static int16_t tone_a[LOOP], tone_b[LOOP * 5];

static void port_up(bool with_audio)
{
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	ctl = control_new(&R.cfg, R.eng, with_audio ? R.audio : NULL);
	if (!ctl) { t_log_dump(); exit(2); }
#ifndef T_NO_METER
	radioctl_set_control(C, ctl);
#endif
}
static void port_down(void)
{
#ifndef T_NO_METER
	radioctl_set_control(C, NULL);
#endif
	control_free(ctl);
	ctl = NULL;
}

#ifndef T_NO_METER
/* ---- the measurement ---- */
static double all(const meter_read_t *r)
{
	double p = 0;
	for (int i = 0; i < METER_BANDS; i++) p += pow(10, r->band_db[i] / 10);
	return 10 * log10(p);
}
static meter_read_t measured(meter_t *m, const int16_t *p, int n)
{
	meter_read_t r;
	meter_reset(m);
	meter_push(m, p, n);
	meter_take(m, &r);
	return r;
}

static void measurement(void)
{
	static int16_t p[RATE], zero[RATE];
	meter_read_t r, q;
	meter_t *m = meter_new(RATE, 0);
	T_CHECK(m != NULL);

	T_CASE("silence is the floor, not a number made up for it");
	r = measured(m, zero, 1600);
	T_EQ(r.samples, 1600);
	T_CHECK(r.peak_db == METER_FLOOR_DB && r.rms_db == METER_FLOOR_DB); T_EQ(r.clipped, 0);
	T_CHECK(r.spectrum);
	for (int i = 0; i < METER_BANDS; i++) T_CHECK(r.band_db[i] == METER_FLOOR_DB);
	T_CASE("nothing came: no reading");
	meter_take(m, &r);
	T_EQ(r.samples, 0); T_CHECK(!r.spectrum);

	T_CASE("a full-scale sine is 0 dBFS peak and -3 dBFS average, in the band it is in");
	memset(p, 0, sizeof p); sig_tone(p, RATE, A_HZ, 0);
	r = measured(m, p, 1600);
	T_CHECK_MSG(fabs(r.peak_db) < 0.02, "%.3f", r.peak_db);
	T_CHECK_MSG(fabs(r.rms_db + 3.01) < 0.02, "%.3f", r.rms_db);
	T_CHECK_MSG(fabs(r.band_db[A_BAND] + 3.01) < 0.05, "%.3f", r.band_db[A_BAND]);
	for (int i = 0; i < METER_BANDS; i++) T_CHECK_MSG(i == A_BAND || r.band_db[i] < -80, "band %d: %.1f", i, r.band_db[i]);

	T_CASE("every band is where it says, and as loud as it is");
	for (int b = 0; b < METER_BANDS; b++)
		for (int db = -12; db >= -60; db -= 24) {
			memset(p, 0, sizeof p); sig_tone(p, 4000, (b + 0.5) * BAND, db);
			r = measured(m, p, 4000);
			int t = 0;
			for (int i = 1; i < METER_BANDS; i++) if (r.band_db[i] > r.band_db[t]) t = i;
			T_EQ(t, b);
			T_CHECK_MSG(fabs(r.band_db[b] - (db - 3.01)) < 0.15, "%d dBFS at %.1f Hz: %.2f", db, (b + 0.5) * BAND, r.band_db[b]);
			T_CHECK_MSG(fabs(r.rms_db - (db - 3.01)) < 0.15, "%d dBFS: average %.2f", db, r.rms_db);
			T_CHECK_MSG(fabs(r.peak_db - db) < 0.4, "%d dBFS: peak %.2f", db, r.peak_db);
		}
	T_CASE("also between two bands");
	for (double hz = 300; hz < 7900; hz += 137) {
		memset(p, 0, sizeof p); sig_tone(p, 4000, hz, -10);
		r = measured(m, p, 4000);
		int at = (int)(hz / BAND);
		double near = pow(10, r.band_db[at] / 10) + (at ? pow(10, r.band_db[at - 1] / 10) : 0) + (at < 63 ? pow(10, r.band_db[at + 1] / 10) : 0);
		T_CHECK_MSG(fabs(10 * log10(near) + 13.01) < 0.1, "%.0f Hz: %.2f", hz, 10 * log10(near));
		for (int i = 0; i < METER_BANDS; i++) T_CHECK_MSG(abs(i - at) < 3 || r.band_db[i] < -55, "%.0f Hz leaks into band %d: %.1f", hz, i, r.band_db[i]);
	}
	T_CASE("all bands together are the average level");
	memset(p, 0, sizeof p); sig_noise(p, RATE, -20);
	r = measured(m, p, RATE);
	T_CHECK_MSG(fabs(all(&r) - r.rms_db) < 0.2, "bands %.2f, average %.2f", all(&r), r.rms_db);
	T_CASE("the two ends of the scale");
	for (int i = 0; i < RATE; i++) p[i] = 3277;               /* -20 dBFS that does not move */
	r = measured(m, p, 1600);
	T_CHECK_MSG(fabs(r.band_db[0] + 20) < 0.2 && r.band_db[3] < -80, "0 Hz: %.1f %.1f", r.band_db[0], r.band_db[3]);
	for (int i = 0; i < RATE; i++) p[i] = i & 1 ? 3277 : -3277;
	r = measured(m, p, 1600);
	T_CHECK_MSG(fabs(r.band_db[63] + 20) < 0.2 && r.band_db[60] < -80, "8 kHz: %.1f %.1f", r.band_db[63], r.band_db[60]);

	T_CASE("what clips is counted, and -32768 is no accident");
	memset(p, 0, sizeof p); sig_tone(p, 1600, A_HZ, 6);
	r = measured(m, p, 1600);
	T_CHECK_MSG(r.clipped > 600 && r.clipped < 1200 && r.peak_db <= 0 && r.peak_db > -0.01, "%d, %.2f", r.clipped, r.peak_db);
	for (int i = 0; i < 1600; i++) p[i] = -32768;
	r = measured(m, p, 1600);
	T_EQ(r.clipped, 1600); T_CHECK(r.peak_db == 0 && fabs(r.rms_db) < 0.001);
	p[0] = 32699; r = measured(m, p, 1); T_EQ(r.clipped, 0);
	p[0] = 32700; r = measured(m, p, 1); T_EQ(r.clipped, 1);

	T_CASE("a spectrum is of a whole window, and says when there is none");
	memset(p, 0, sizeof p); sig_tone(p, RATE, A_HZ, -10);
	r = measured(m, p, METER_WINDOW - 1);
	T_EQ(r.samples, METER_WINDOW - 1); T_CHECK(!r.spectrum && fabs(r.peak_db + 10) < 0.2);
	meter_push(m, p + METER_WINDOW - 1, 1);                   /* it goes on where it was */
	meter_take(m, &r);
	T_EQ(r.samples, 1); T_CHECK(r.spectrum);
	T_CHECK_MSG(fabs(r.band_db[A_BAND] + 13.01) < 0.05 && r.band_db[A_BAND + 2] < -80, "%.2f %.2f", r.band_db[A_BAND], r.band_db[A_BAND + 2]);

	T_CASE("it does not matter in which pieces it comes");
	memset(p, 0, sizeof p); sig_noise(p, RATE, -20); sig_tone(p, RATE, B_HZ, -12);
	r = measured(m, p, 8000);
	meter_reset(m);
	for (int i = 0, n = 1; i < 8000; i += n, n = (n * 7 + 3) % 701) { if (n > 8000 - i) n = 8000 - i; meter_push(m, p + i, n); }
	meter_take(m, &q);
	T_EQ(q.samples, r.samples); T_CHECK(q.peak_db == r.peak_db && fabs(q.rms_db - r.rms_db) < 1e-9);
	for (int i = 0; i < METER_BANDS; i++) T_CHECK(fabs(q.band_db[i] - r.band_db[i]) < 1e-6);

	T_CASE("after a reset nothing of before is in it");
	memset(p, 0, sizeof p); sig_tone(p, RATE, A_HZ, 0);
	meter_push(m, p, 1500);
	meter_reset(m);
	memset(p, 0, sizeof p); sig_tone(p, RATE, B_HZ, -20);
	meter_push(m, p, 1600);
	meter_take(m, &r);
	T_EQ(r.samples, 1600);
	T_CHECK_MSG(r.band_db[A_BAND] < -80 && fabs(r.band_db[B_BAND] + 23.01) < 0.05 && fabs(r.peak_db + 20) < 0.1, "%.1f %.1f %.1f",
		r.band_db[A_BAND], r.band_db[B_BAND], r.peak_db);
	meter_free(m);

	T_CASE("at another sample rate the bands are as wide as that makes them");
	int rates[] = { 8000, 48000 };
	for (int k = 0; k < 2; k++) {
		m = meter_new(rates[k], 0);
		T_CHECK_MSG(fabs(meter_band_hz(m) - rates[k] / 128.0) < 1e-9, "%f", meter_band_hz(m));
		for (int i = 0; i < 4000; i++) p[i] = (int16_t)lrint(3277 * sin(2 * M_PI * (10.5 / 128.0) * i));
		r = measured(m, p, 4000);
		T_CHECK_MSG(fabs(r.band_db[10] + 23.01) < 0.05, "%.2f", r.band_db[10]);
		meter_free(m);
	}
	T_CHECK(meter_new(0, 0) == NULL);
	meter_free(NULL);
}

/* What goes to the transmitter is calculated, and what does not fit is cut at the two ends of 16 bits and nowhere else: only a
 * sample that is there counts. 32766 and -32767 are loud, and whole. */
static void the_ends_of_the_scale(void)
{
	static int16_t p[65536], zero[800];
	meter_read_t r, q;
	meter_t *near = meter_new(RATE, 0), *rails = meter_new(RATE, 0);
	meter_clip_at(rails, INT16_MIN, INT16_MAX);

	T_CASE("at the ends only: one sample there counts, the one next to it does not");
	static const struct { int v, near, rails; } one[] = {
		{ 32767, 1, 1 }, { 32766, 1, 0 }, { 32701, 1, 0 }, { 32700, 1, 0 }, { 32699, 0, 0 }, { 1, 0, 0 }, { 0, 0, 0 }, { -1, 0, 0 },
		{ -32699, 0, 0 }, { -32700, 1, 0 }, { -32701, 1, 0 }, { -32766, 1, 0 }, { -32767, 1, 0 }, { -32768, 1, 1 } };
	for (size_t i = 0; i < sizeof one / sizeof one[0]; i++) {
		memcpy(p, zero, sizeof zero);
		p[399] = (int16_t)one[i].v;                            /* one in a reading of 50 ms */
		r = measured(near, p, 800); q = measured(rails, p, 800);
		T_CHECK_MSG(r.clipped == one[i].near, "%d: %d where 32700 is the limit", one[i].v, r.clipped);
		T_CHECK_MSG(q.clipped == one[i].rails, "%d: %d where the ends are", one[i].v, q.clipped);
	}
	T_CASE("... of every value there is: two, and nothing is above the end of the scale");
	for (int i = 0; i < 65536; i++) p[i] = (int16_t)(i - 32768);
	r = measured(near, p, 65536); q = measured(rails, p, 65536);
	T_EQ(r.clipped, 68 + 69); T_EQ(q.clipped, 2);
	T_CASE("as many as there are");
	for (int i = 0; i < 1600; i++) p[i] = i % 4 == 0 ? 32767 : i % 4 == 1 ? -32768 : i % 4 == 2 ? 32766 : -32767;
	q = measured(rails, p, 1600);
	T_EQ(q.clipped, 800);
	T_CASE("it stays so: after a reading, after a cut and after a reset");
	meter_push(rails, p + 2, 2); meter_take(rails, &q); T_EQ(q.clipped, 0);
	meter_cut(rails); meter_push(rails, p + 2, 2); meter_take(rails, &q); T_EQ(q.clipped, 0);
	meter_reset(rails); meter_push(rails, p + 2, 2); meter_take(rails, &q); T_EQ(q.clipped, 0);
	meter_push(rails, p, 2); meter_take(rails, &q); T_EQ(q.clipped, 2);
	T_CASE("nothing else of a reading has to do with it");
	memset(p, 0, sizeof p); sig_tone(p, RATE, A_HZ, 3); sig_noise(p, RATE, -20);
	r = measured(near, p, RATE); q = measured(rails, p, RATE);
	T_CHECK_MSG(r.clipped > q.clipped && q.clipped > 100, "%d and %d", r.clipped, q.clipped);
	q.clipped = r.clipped;
	T_CHECK(r.samples == q.samples && r.peak_db == q.peak_db && r.rms_db == q.rms_db && r.spectrum == q.spectrum && !memcmp(r.band_db, q.band_db, sizeof r.band_db));
	meter_free(near); meter_free(rails);

	T_CASE("what comes in is measured from 200 Hz up, and counted as it came, from 32700 up");
	meter_t *in = meter_new(RATE, METER_HUM_HZ);
	for (size_t i = 0; i < sizeof one / sizeof one[0]; i++) {
		memcpy(p, zero, sizeof zero);
		p[399] = (int16_t)one[i].v;
		r = measured(in, p, 800);
		T_CHECK_MSG(r.clipped == one[i].near, "%d: %d", one[i].v, r.clipped);
	}
	meter_free(in);
}

/* What the receiver's side is measured with: from METER_HUM_HZ up. A converter that is off centre, hum and CTCSS are no sound
 * of anybody; what is above is as it was. */
static double left(double hz) { return 10 * log10(1 + pow(METER_HUM_HZ / hz, 8)); }      /* dB taken away: a Butterworth of the 4th order */
static void off_centre(int16_t *p, int n, int by) { for (int i = 0; i < n; i++) p[i] = (int16_t)(p[i] + by); }

static void the_low_end(void)
{
	static int16_t p[RATE], zero[RATE];
	meter_read_t r, q;
	meter_t *m = meter_new(RATE, METER_HUM_HZ);
	int t;
	T_CHECK(m != NULL);

	T_CASE("a converter that is off centre is no level and no band, from the first reading on");
	for (int k = 0; k < 3; k++) {
		static const int by[3] = { 3277, -583, 33 };              /* -20, -35 and -60 dBFS */
		memset(p, 0, sizeof p); off_centre(p, RATE, by[k]);
		r = measured(m, p, 800);
		T_CHECK_MSG(r.peak_db < -100 && r.rms_db < -100, "%d: peak %.1f, average %.1f", by[k], r.peak_db, r.rms_db);
		for (int b = 0; b < METER_BANDS; b++) T_CHECK_MSG(r.band_db[b] < -100, "%d: band %d has %.1f", by[k], b, r.band_db[b]);
	}
	T_CASE("hum and CTCSS are taken away, the more the lower; a voice is not");
	static const double hz[] = { 50, 60, 67, 88.5, 100, 120, 131.8, 203.5, 254.1, 300, 350, 500, 1000, 3000, 7000 };
	for (size_t k = 0; k < sizeof hz / sizeof hz[0]; k++) {
		memset(p, 0, sizeof p); sig_tone(p, RATE, hz[k], -20);
		r = measured(m, p, RATE);
		T_CHECK_MSG(fabs(r.rms_db - (-23.01 - left(hz[k]))) < 0.25, "%.1f Hz: %.2f, and %.2f is to go", hz[k], r.rms_db, left(hz[k]));
	}
	T_CHECK(left(50) > 48 && left(100) > 24 && left(300) < 0.2);
	T_CASE("with both there, what is heard is all there is: the first reading too, and no peak that nobody made");
	for (int k = 0; k < 8; k++) {
		memset(p, 0, sizeof p); sig_tone(p, RATE, A_HZ, -40); sig_tone(p, RATE, 50, -30); off_centre(p, RATE, k & 1 ? 1036 : -1036);
		r = measured(m, p + 37 * k, 800);
		T_CHECK_MSG(fabs(r.peak_db + 40) < 0.5 && fabs(r.rms_db + 43.01) < 0.2, "%d: peak %.2f, average %.2f", k, r.peak_db, r.rms_db);
		t = 0;
		for (int b = 1; b < METER_BANDS; b++) if (r.band_db[b] > r.band_db[t]) t = b;
		T_EQ(t, A_BAND);
		T_CHECK_MSG(r.band_db[0] < -70 && fabs(r.band_db[A_BAND] + 43.01) < 0.3, "%d: %.1f, %.1f", k, r.band_db[0], r.band_db[A_BAND]);
	}
	T_CASE("a step of it is none either: what does not follow begins anew");
	memset(p, 0, sizeof p); off_centre(p, RATE, 3277);
	meter_reset(m);
	meter_push(m, p, 800);
	off_centre(p, RATE, -2 * 3277);
	meter_cut(m);
	meter_push(m, p, 800);
	meter_take(m, &r);
	T_CHECK_MSG(r.samples > 1200 && r.peak_db < -90, "%d samples, %.1f", r.samples, r.peak_db);
	T_CASE("a short sound is as loud as it is, give or take the one dB of its sudden start");
	memset(p, 0, sizeof p); sig_tone(p + 300, 960, A_HZ, -12); off_centre(p, RATE, 3277);
	r = measured(m, p, 1600);
	T_CHECK_MSG(fabs(r.peak_db + 12) < 1, "%.2f", r.peak_db);
	T_CASE("all bands together are the average level here too");
	memset(p, 0, sizeof p); sig_noise(p, RATE, -20); off_centre(p, RATE, 3277);
	r = measured(m, p, RATE);
	T_CHECK_MSG(fabs(all(&r) - r.rms_db) < 0.2, "bands %.2f, average %.2f", all(&r), r.rms_db);
	T_CASE("what clips is what the converter gave, and nothing is above full scale");
	memset(p, 0, sizeof p); sig_tone(p, 1600, 60, 6);                 /* below, all of it: the converter is at its end all the same */
	r = measured(m, p, 1600);
	T_CHECK_MSG(r.clipped > 600 && r.rms_db < -15, "%d, %.1f", r.clipped, r.rms_db);      /* what is left is what the clipping made of it */
	for (int i = 0; i < 1600; i++) p[i] = i / 16 & 1 ? 32767 : -32768;
	r = measured(m, p, 1600);
	T_CHECK_MSG(r.peak_db == 0 && r.rms_db <= 0, "%.2f %.2f", r.peak_db, r.rms_db);
	T_CASE("silence is the floor, and it does not matter in which pieces it comes");
	r = measured(m, zero, 1600);
	T_CHECK(r.peak_db == METER_FLOOR_DB && r.rms_db == METER_FLOOR_DB && r.band_db[0] == METER_FLOOR_DB);
	memset(p, 0, sizeof p); sig_noise(p, RATE, -20); off_centre(p, RATE, -583);
	r = measured(m, p, 8000);
	meter_reset(m);
	for (int i = 0, n = 1; i < 8000; i += n, n = (n * 7 + 3) % 701) { if (n > 8000 - i) n = 8000 - i; meter_push(m, p + i, n); }
	meter_take(m, &q);
	T_CHECK(q.samples == r.samples && q.peak_db == r.peak_db && fabs(q.rms_db - r.rms_db) < 1e-9);
	meter_free(m);
}

/* ---- the taps of the audio thread ---- */
static void taps(void)
{
	static int16_t in[RATE], got[RATE * 2];
	audio_tap_t t;
	card(TI, 6);
	up(CODEC_TI3204, false);
	sig_tone(in, RATE, A_HZ, -20);

	T_CASE("nobody looks: nothing is kept");
	rig_play(&R, in, 10 * PERIOD);
	T_CHECK(!audio_tap_take(R.audio, 0, &t));

	T_CASE("in: what the converter gave, sample for sample, with the squelch closed too");
	T_CHECK(audio_tap_enable(R.audio, 0, true));
	unsigned seq = 0;
	int n = 0;
	for (int i = 0; i < 20; i++) {
		rig_period(&R, in + i * PERIOD);
		T_CHECK(audio_tap_take(R.audio, 0, &t));
		T_CHECK(!t.tx && t.frames == PERIOD && (i == 0 || t.seq == seq + 1));
		seq = t.seq;
		memcpy(got + n, t.in, PERIOD * sizeof *got); n += PERIOD;
		T_CHECK(!audio_tap_take(R.audio, 0, &t));
	}
	T_CHECK(!memcmp(got, in, (size_t)n * sizeof *got));
	T_EQ(out.sent, 0);

	T_CASE("out: what went to the transmitter, sample for sample, and not a word of it before or after");
	T_EQ(audio_announce_play(R.audio, 0, tone_b, 40 * PERIOD), 0);
	for (int i = 0; i < 3; i++) {
		rig_period(&R, in + i * PERIOD);
		T_CHECK(audio_tap_take(R.audio, 0, &t) && !t.tx);
	}
	audio_set_tx(R.audio, 0, true);
	for (int i = 0; i < 40; i++) {
		int16_t dac[PERIOD];
		rig_period(&R, in + (i % 20) * PERIOD);
		T_EQ(rig_dac(&R, dac, PERIOD), PERIOD);
		T_CHECK(audio_tap_take(R.audio, 0, &t) && t.tx);
		T_CHECK(!memcmp(t.out, dac, sizeof dac) && !memcmp(t.out, tone_b + i * PERIOD, sizeof dac));
		T_CHECK(!memcmp(t.in, in + (i % 20) * PERIOD, sizeof dac));
	}
	audio_set_tx(R.audio, 0, false);
	rig_period(&R, in);
	T_CHECK(audio_tap_take(R.audio, 0, &t) && !t.tx);

	T_CASE("nobody takes them: the audio thread goes on, and the gap can be seen");
	for (int i = 0; i < 100; i++) rig_period(&R, in + (i % 50) * PERIOD);
	seq = t.seq;
	n = 0;
	while (audio_tap_take(R.audio, 0, &t)) { n++; T_EQ(t.seq, seq + 1); seq = t.seq; }
	T_CHECK_MSG(n >= 16 && n <= 64, "%d periods kept", n);
	rig_period(&R, in);
	T_CHECK(audio_tap_take(R.audio, 0, &t));
	T_EQ(t.seq, seq + 1 + (unsigned)(100 - n));

	T_CASE("switched off and on again: what was left of before is gone");
	for (int i = 0; i < 5; i++) rig_period(&R, in);
	audio_tap_enable(R.audio, 0, false);
	T_CHECK(!audio_tap_take(R.audio, 0, &t));
	rig_period(&R, in);
	audio_tap_enable(R.audio, 0, true);
	T_CHECK(!audio_tap_take(R.audio, 0, &t));
	rig_period(&R, NULL);
	T_CHECK(audio_tap_take(R.audio, 0, &t));
	for (int i = 0; i < PERIOD; i++) if (t.in[i]) { T_CHECK(!"old samples"); break; }
	T_CHECK(!audio_tap_take(R.audio, 0, &t));
	T_CHECK(!audio_tap_enable(R.audio, 1, true) && !audio_tap_enable(R.audio, -1, true) && !audio_tap_enable(NULL, 0, true));
	T_CHECK(!audio_tap_take(R.audio, 1, &t) && !audio_tap_take(NULL, 0, &t));
	down();
}

/* What goes out to the links and to the transmitter is bit for bit the same, whether somebody looks or not. */
static void nothing_else_changes(void)
{
	static int16_t pcm[RATE * 4];
	uint32_t pkts[2];
	int sent[2], peak[2], mic[2];
	static int16_t heard[2][RATE * 4];
	T_CASE("a meter changes nothing of what is received or sent");
	memset(pcm, 0, sizeof pcm);
	sig_noise(pcm, RATE * 4, -50);
	int16_t *talk;
	int n = sig_wav("cmu_us_clb_arctic_a0003.wav", &talk);
	T_CHECK(n > RATE);
	for (int i = 0; i < n && i < RATE * 3; i++) pcm[RATE / 2 + i] = (int16_t)(pcm[RATE / 2 + i] + talk[i] / 2);
	free(talk);
	for (int k = 0; k < 2; k++) {
		card(TI, 6);
		up(CODEC_TI3204, false);
		port_up(true);
		web_open(&web);
		rig_clear();
		rig_squelch(&R, true);
		for (int i = 0; i < 200; i++) {
			if (k && i % 100 == 0) web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
			step(pcm + i * PERIOD);
		}
		rig_squelch(&R, false);
		run(NULL, 60);
		T_CHECK_MSG(!k || web.meters > 20, "%d meter messages", web.meters);
		pkts[k] = out.pkts; sent[k] = out.sent; peak[k] = out.tx_peak; mic[k] = out.n_mic;
		memcpy(heard[k], out.mic, sizeof heard[k]);
		web_close(&web);
		port_down();
		down();
	}
	T_CHECK_MSG(sent[0] > 50, "%d", sent[0]);
	T_EQ(sent[0], sent[1]); T_EQ(pkts[0], pkts[1]); T_EQ(peak[0], peak[1]); T_EQ(mic[0], mic[1]);
	T_CHECK(!memcmp(heard[0], heard[1], sizeof heard[0]));
}
#endif

/* ---- what the control port tells who looks ---- */

/* the hotspot says B for `ms`; what is at the receiver's end goes on */
static void announce_b(int ms)
{
	if (audio_announce_play(R.audio, 0, tone_b, ms * RATE / 1000) != 0) T_CHECK(!"no announcement");
	audio_set_ptt(R.audio, 0, true);
	audio_set_tx(R.audio, 0, true);
}
static void announce_end(void)
{
	audio_announce_stop(R.audio, 0);
	audio_set_tx(R.audio, 0, false);
	audio_set_ptt(R.audio, 0, false);
}

static void who_looks(void)
{
	int b[64];
	card(TI, 6);
	up(CODEC_TI3204, false);
	port_up(true);
	web_open(&web); web_open(&other);
	T_CASE("nobody asked: nobody is told, and nothing is in a hurry for it");
	run(tone_a, 50);
	T_EQ(web.meters, 0); T_EQ(other.meters, 0);
#ifndef T_NO_METER
	T_EQ(control_wait_ms(ctl, rig_now), -1); T_EQ(control_wait_ms(NULL, rig_now), -1);
#endif

	T_CASE("who asks is told, at once and twenty times a second (every third turn here), for five seconds");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":4711}");
	run(tone_a, 50);
	T_CHECK_MSG(web.meters >= 15 && web.meters <= 17, "%d in a second", web.meters);
	T_EQ(other.meters, 0);                                        /* ... and only they */
	T_CHECK_MSG(strstr(web.last, "\"t\":4711,"), "%s", web.last);
	const char *dt = strstr(web.last, "\"dt\":");
	T_CHECK_MSG(dt && atoi(dt + 5) >= 920 && atoi(dt + 5) <= 1000, "%s", web.last);     /* how long ago they asked */
	T_CHECK_MSG(strstr(web.last, "\"rate\":16000,\"band_hz\":125,"), "%s", web.last);
#ifndef T_NO_METER
	for (int i = 0; i < 20; i++) { int ms = control_wait_ms(ctl, rig_now); T_CHECK_MSG(ms > 0 && ms <= 50, "%d ms", ms); run(tone_a, 1); }
	run(tone_a, 230);
	T_EQ(control_wait_ms(ctl, rig_now), -1);
#else
	run(tone_a, 250);
#endif
	int was = web.meters;
	T_CHECK_MSG(was >= 80 && was <= 86, "%d in five seconds", was);
	run(tone_a, 50);
	T_EQ(web.meters, was);                                        /* not asked again: over */

	T_CASE("in: with the squelch closed, the tone that is there, where it is and as loud as it is");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(tone_a, 30);
	T_CHECK_MSG(state(&web, "in", "ok") && strstr(side(&web, "in"), "\"carrier\":false"), "%s", web.last);
	T_CHECK_MSG(fabs(num(&web, "in", "peak_db") + 12) < 0.11 && fabs(num(&web, "in", "rms_db") + 15) < 0.11, "%s", web.last);
	T_EQ(bands(&web, "in", b), 64);
	T_EQ(top(b), A_BAND); T_CHECK_MSG(b[A_BAND] == -15 && b[B_BAND] < -80, "%d %d", b[A_BAND], b[B_BAND]);
	T_CASE("out: nothing goes out, and that is what it says: no level, no spectrum, nothing of what comes in");
	T_CHECK_MSG(state(&web, "out", "idle"), "%s", web.last);
	T_CHECK_MSG(strstr(web.last, "\"out\":{\"state\":\"idle\"}"), "%s", web.last);

	T_CASE("both at once, each its own");
	rig_squelch(&R, true);
	run(tone_a, 10);
	T_CHECK_MSG(strstr(side(&web, "in"), "\"carrier\":true"), "%s", web.last);
	rig_squelch(&R, false);
	run(tone_a, 60);
	announce_b(3000);
	run(tone_a, 30);
	T_CHECK_MSG(state(&web, "out", "ok") && state(&web, "in", "ok"), "%s", web.last);
	T_EQ(bands(&web, "out", b), 64);
	T_EQ(top(b), B_BAND); T_CHECK_MSG(b[B_BAND] == -9 && b[A_BAND] < -80, "%d %d", b[B_BAND], b[A_BAND]);
	T_CHECK_MSG(fabs(num(&web, "out", "peak_db") + 6) < 0.11 && fabs(num(&web, "out", "rms_db") + 9) < 0.11, "%s", web.last);
	T_EQ(bands(&web, "in", b), 64);
	T_EQ(top(b), A_BAND); T_CHECK_MSG(b[A_BAND] == -15 && b[B_BAND] < -80, "%d %d", b[A_BAND], b[B_BAND]);
	T_CASE("it stops: idle again within the next message or two, not the last thing over and over");
	announce_end();
	was = web.meters;
	run(tone_a, 7);
	T_CHECK(web.meters > was);
	T_CHECK_MSG(strstr(web.last, "\"out\":{\"state\":\"idle\"}"), "%s", web.last);

	T_CASE("a short sound: told of within 80 ms of its start, and gone from what is told 120 ms after its end (two readings)");
	int on = 0, off = 0;
	for (int k = 0; k < 15; k++) {                                /* at every place between two readings */
		web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		run(NULL, 20 + k);
		int i = 0;
		for (; i < 20 && !(num(&web, "in", "peak_db") > -13); i++) run(i < 3 ? tone_a : NULL, 1);
		if (i > on) on = i;
		run(i < 3 ? tone_a : NULL, i < 3 ? 3 - i : 0);
		for (i = i < 3 ? 3 : i; i < 40 && num(&web, "in", "peak_db") > -60; i++) run(NULL, 1);
		if (i - 3 > off) off = i - 3;
	}
	T_CHECK_MSG(on <= 4 && off <= 6, "%d ms, %d ms", 20 * on, 20 * off);

	T_CASE("a receiver's converter that is off centre, with hum on it: only what is above is told");
	static int16_t dirty[LOOP];
	memset(dirty, 0, sizeof dirty);
	sig_tone(dirty, LOOP, 50, -36);
	for (int i = 0; i < LOOP; i++) dirty[i] = (int16_t)(dirty[i] + 500);
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(dirty, 30);
	T_CHECK_MSG(state(&web, "in", "ok") && num(&web, "in", "rms_db") < -80 && num(&web, "in", "peak_db") < -78, "%s", web.last);
	T_EQ(bands(&web, "in", b), 64);
	T_CHECK_MSG(b[top(b)] < -80, "band %d: %d", top(b), b[top(b)]);
	sig_tone(dirty, LOOP, A_HZ, -40);
	run(dirty, 30);
	T_EQ(bands(&web, "in", b), 64);
	T_CHECK_MSG(top(b) == A_BAND && b[A_BAND] == -43 && fabs(num(&web, "in", "rms_db") + 43) < 0.11 && fabs(num(&web, "in", "peak_db") + 40) < 0.3, "%s", web.last);
	T_CASE("... and what goes to the transmitter is told as it is, all of it");
	static int16_t low[RATE];
	memset(low, 0, sizeof low);
	sig_tone(low, RATE, 62.5, -20);
	T_EQ(audio_announce_play(R.audio, 0, low, RATE), 0);
	audio_set_ptt(R.audio, 0, true); audio_set_tx(R.audio, 0, true);
	run(tone_a, 30);
	T_CHECK_MSG(state(&web, "out", "ok") && fabs(num(&web, "out", "rms_db") + 23) < 0.3, "%s", web.last);
	T_EQ(bands(&web, "out", b), 64); T_EQ(top(b), 0);
	announce_end();
	run(tone_a, 20);

	T_CASE("A, B, A: nothing of the one is in the first reading of the other");
	for (int k = 0; k < 6; k++) {
		const int16_t *p = k & 1 ? tone_b : tone_a;
		int mine = k & 1 ? B_BAND : A_BAND, theirs = k & 1 ? A_BAND : B_BAND;
		web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		run(p, 11);                                           /* 220 ms: at most one reading has both */
		was = web.meters;
		for (int i = 0; i < 20 && web.meters == was; i++) run(p, 1);
		T_EQ(bands(&web, "in", b), 64);
		T_EQ(top(b), mine); T_CHECK_MSG(b[theirs] < -80, "%d: %d", k, b[theirs]);
	}

	T_CASE("the program was held up: what waited meanwhile is not shown as if it were of now");
	for (int k = 0; k < 4; k++) {
		static const int ms[4] = { 400, 640, 1500, 4000 };
		web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		run(tone_a, 20);
		held_up(tone_a, ms[k] / 20);
		was = web.meters;
		for (int i = 0; i < 20 && web.meters == was; i++) run(tone_b, 1);
		T_CHECK_MSG(web.meters > was && state(&web, "in", "ok"), "%d ms: %s", ms[k], web.last);
		T_EQ(bands(&web, "in", b), 64);
		T_EQ(top(b), B_BAND); T_CHECK_MSG(b[A_BAND] < -80, "%d ms: %d", ms[k], b[A_BAND]);
		T_CHECK_MSG(fabs(num(&web, "in", "rms_db") + 9) < 0.2, "%d ms: %s", ms[k], web.last);      /* B is made at -6 */
	}

	T_CASE("silence is silence");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(NULL, 20);
	T_CHECK_MSG(state(&web, "in", "ok") && num(&web, "in", "peak_db") == -120 && num(&web, "in", "rms_db") == -120, "%s", web.last);
	T_EQ(bands(&web, "in", b), 64); T_EQ(b[top(b)], -120);
	T_CASE("too loud is said");
	static int16_t loud[LOOP];
	sig_tone(loud, LOOP, A_HZ, 3);
	run(loud, 20);
	T_CHECK_MSG(num(&web, "in", "clipped") > 100 && num(&web, "in", "peak_db") == 0, "%s", web.last);
	run(tone_a, 20);
	T_CHECK_MSG(num(&web, "in", "clipped") == 0, "%s", web.last);

	T_CASE("two that look, and one that leaves");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}"); web_send(&other, "{\"cmd\":\"meter\",\"t\":77}");
	was = web.meters;
	run(tone_a, 50);
	T_CHECK_MSG(web.meters - was >= 15 && other.meters >= 15, "%d %d", web.meters - was, other.meters);
	T_CHECK(strstr(web.last, "\"t\":1,") && strstr(other.last, "\"t\":77,"));
	web_close(&web);
	was = other.meters;
	run(tone_a, 50);
	T_CHECK_MSG(other.meters - was >= 15, "%d", other.meters - was);
	T_CASE("no number that is not one");
	web_open(&web);
	web_send(&web, "{\"cmd\":\"meter\"}");
	run(tone_a, 10);
	T_CHECK_MSG(strstr(web.last, "\"type\":\"meter\",\"t\":0,"), "%s", web.last);
	web_send(&web, "{\"cmd\":\"meter\",\"t\":\"1,\\\"x\\\":[\"}");
	run(tone_a, 10);
	T_CHECK_MSG(strstr(web.last, "\"type\":\"meter\",\"t\":1,\"dt\":"), "%s", web.last);
	T_CASE("the receive level of the Radio tab goes on beside it");
	rig_squelch(&R, true);
	was = web.levels;
	web_send(&web, "{\"cmd\":\"level\"}");
	run(tone_a, 50);
	T_CHECK_MSG(web.levels - was >= 5, "%d", web.levels - was);
	rig_squelch(&R, false);
	web_close(&web); web_close(&other);
	T_CASE("nothing was keyed for it");
	T_EQ(out.keyings, 0);
	port_down();
	down();
}

/* ---- the warning: what counts as clipped, on which side ---- */
static int16_t went[RATE * 8], said[RATE * 4];       /* what the sound card got for the transmitter; what was to go there */
static int     n_went;
static void keep_it(const int16_t *lr, int frames)
{
	for (int i = 0; i < frames && n_went < (int)(sizeof went / sizeof went[0]); i++) went[n_went++] = lr[2 * i];
}
static void count_from_here(web_t *w) { memset(w->clips, 0, sizeof w->clips); memset(w->clipped, 0, sizeof w->clipped); w->rx_clipped = 0; w->fulls = w->full = 0; }
/* This period once at the receiver's end, and silence around it; with both readings it can be in. */
static void comes_in(const int16_t *period) { run(NULL, 6); step(period); run(NULL, 6); }
/* `said` goes to the transmitter (n whole periods), while `period` (or NULL) comes in over and over */
static void goes_out(int n, const int16_t *period)
{
	count_from_here(&web);
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	n_went = 0;
	rig_heard = keep_it;
	if (audio_announce_play(R.audio, 0, said, n * PERIOD) != 0) T_CHECK(!"no announcement");
	audio_set_ptt(R.audio, 0, true); audio_set_tx(R.audio, 0, true);
	for (int i = 0; i < n; i++) step(period);
	rig_heard = NULL;
	announce_end();
	for (int i = 0; i < 8; i++) step(period);
}

static void the_warning(void)
{
	static int16_t p[PERIOD];
	static const int near[] = { 32700, 32766, -32700, -32767 }, end[] = { 32767, -32768 };
	card(TI, 6);
	up(CODEC_TI3204, false);
	port_up(true);
	web_open(&web);

	T_CASE("out: all the way up to the end of the scale, and not at it: as loud as it can be, and not clipped");
	for (int i = 0; i < 60 * PERIOD; i++) said[i] = (int16_t)(near[i % 4]);
	goes_out(60, NULL);
	T_CHECK_MSG(web.meters > 10 && web.clips[1] == 0, "%d of %d messages count %d samples", web.clips[1], web.meters, web.clipped[1]);
	T_CASE("out: a voice that is bent just below the end, as rxnorm.c and a limiter leave it");
	for (int i = 0; i < 60 * PERIOD; i++) said[i] = (int16_t)lrint(32766 * tanh(5 * sin(2 * M_PI * 440 * i / RATE)));
	goes_out(60, NULL);
	T_CHECK_MSG(web.clips[1] == 0, "%d messages count %d samples", web.clips[1], web.clipped[1]);
	T_CASE("out: one sample at either end in more than a second is told as what it is, once, and whichever end it is: at full scale, and cut by nobody");
	for (int k = 0; k < 2; k++)
		for (int at = 0; at < 3; at++) {
			memcpy(said, tone_b, 60 * PERIOD * sizeof *said);
			said[at == 0 ? 0 : at == 1 ? 31 * PERIOD + 7 : 60 * PERIOD - 1] = (int16_t)end[k];       /* the first, one in between, the last */
			goes_out(60, NULL);
			T_CHECK_MSG(web.fulls == 1 && web.full == 1, "%d at place %d: %d messages count %d at full scale", end[k], at, web.fulls, web.full);
			T_CHECK_MSG(web.clips[1] == 0, "%d at place %d: %d messages count %d as clipped", end[k], at, web.clips[1], web.clipped[1]);
			T_EQ(web.clips[0], 0);
		}
	T_CASE("out: as many as there are");
	memcpy(said, tone_b, 60 * PERIOD * sizeof *said);
	for (int i = 0; i < 37; i++) said[4000 + 311 * i] = (int16_t)end[i & 1];
	goes_out(60, NULL);
	T_EQ(web.full, 37);
	T_EQ(web.clips[1], 0);

	T_CASE("in: from 32700 up on either side, as before");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	static const int v[] = { 32699, -32699, 32700, -32700, 32766, -32767, 32767, -32768 };
	for (int i = 0; i < 8; i++) {
		memset(p, 0, sizeof p);
		p[150] = (int16_t)v[i];
		web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		run(NULL, 6);
		count_from_here(&web);
		comes_in(p);
		T_CHECK_MSG(web.clipped[0] == (i < 2 ? 0 : 1), "%d: %d", v[i], web.clipped[0]);
		T_EQ(web.clips[1], 0);
	}
	T_CASE("the same sound on both sides at once: too loud for the one, whole for the other");
	for (int i = 0; i < 60 * PERIOD; i++) said[i] = (int16_t)(near[i / 8 % 4]);
	memcpy(p, said, sizeof p);
	goes_out(60, p);
	T_CHECK_MSG(web.clipped[0] > 10000 && web.clipped[1] == 0, "in %d, out %d", web.clipped[0], web.clipped[1]);
	T_CASE("the Radio page's own level counts as before");
	rig_squelch(&R, true);
	web_send(&web, "{\"cmd\":\"level\"}");
	run(NULL, 12);
	count_from_here(&web);
	memset(p, 0, sizeof p);
	p[10] = 32700; p[20] = -32700; p[30] = 32699;
	comes_in(p);
	T_EQ(web.rx_clipped, 2);
	rig_squelch(&R, false);
	run(NULL, 60);

	T_CASE("it stays so when nobody looked for a while, and when the program was held up");
	for (int i = 0; i < 60 * PERIOD; i++) said[i] = (int16_t)(near[i % 4]);
	run(NULL, 400);                                               /* eight seconds without a question: the taps are off */
	goes_out(60, NULL);
	T_CHECK_MSG(web.clips[1] == 0, "%d messages count %d samples", web.clips[1], web.clipped[1]);
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(NULL, 10);
	held_up(tone_a, 40);
	goes_out(60, NULL);
	T_CHECK_MSG(web.clips[1] == 0, "%d messages count %d samples", web.clips[1], web.clipped[1]);

	T_CASE("what does not fit any more is cut at the ends by the mixer, and that is told");
	rig_heard = keep_it;
	n_went = 0;
	count_from_here(&web);
	for (int i = 0; i < RATE; i++) said[i] = (int16_t)lrint(32000 * sin(2 * M_PI * 700 * i / RATE));
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	for (int i = 0; i < 50; i++) {                                /* a link talks, and the program says something over it */
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(enc, tone_b + i * PERIOD, PERIOD, pkt, sizeof pkt);
		if (i % 20 == 0) web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		if (len > 0) engine_on_net_audio(R.eng, pkt, len, 0);
		if (i == 15) T_EQ(audio_announce_mix(R.audio, 0, said, RATE / 2, 100), 0);
		run(NULL, 1);
	}
	run(NULL, 150);
	opus_chan_free(enc);
	rig_heard = NULL;
	int at_end = 0, lo = 0, hi = 0;
	for (int i = 0; i < n_went; i++) { lo += went[i] == -32768; hi += went[i] == 32767; }
	at_end = lo + hi;
	T_CHECK_MSG(lo > 0 && hi > 0, "nothing was cut here: %d and %d samples", lo, hi);
	/* every sample it cut is at an end; one that came to lie there exactly was not cut (if there is any) */
	T_CHECK_MSG(web.clips[1] > 0 && web.clipped[1] <= at_end && web.clipped[1] >= at_end - 2, "%d told as cut, %d of %d samples are at the ends", web.clipped[1], at_end, n_went);
	T_CHECK_MSG(web.full == at_end, "%d told at full scale, %d are", web.full, at_end);
	T_CASE("... and no more of it in what goes out next");
	memcpy(said, tone_b, 60 * PERIOD * sizeof *said);
	goes_out(60, NULL);
	T_CHECK_MSG(web.meters > 10 && web.clips[1] == 0 && web.fulls == 0, "%d messages count %d as clipped, %d count %d at full scale", web.clips[1], web.clipped[1], web.fulls, web.full);

	/* What a link gives is levelled before it goes out ([tx] normalize, txlevel.c): nothing comes to the ends then.
	 * Without it the link's own samples go out as they came, as the parrot's echo does. */
	T_CASE("with the level of the links off, what a link gives at the end of the scale goes out as it came: nobody here cut it, and it is not called clipping");
	radio_set_net_level(R.mgr, 0, false);
	rig_heard = keep_it;
	n_went = 0;
	count_from_here(&web);
	for (int i = 0; i < RATE * 2; i++) said[i] = (int16_t)lrint(32767 * tanh(5 * sin(2 * M_PI * 440 * i / RATE)));       /* as loud as speech can be sent */
	enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	for (int i = 0; i < 100; i++) {                               /* a link talks, two seconds, and nothing else goes out */
		uint8_t pkt[AH_MAX_OPUS];
		int len = opus_chan_encode(enc, said + i * PERIOD, PERIOD, pkt, sizeof pkt);
		if (i % 20 == 0) web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
		if (len > 0) engine_on_net_audio(R.eng, pkt, len, 0);
		run(NULL, 1);
	}
	run(NULL, 150);
	opus_chan_free(enc);
	rig_heard = NULL;
	lo = hi = 0;
	for (int i = 0; i < n_went; i++) { lo += went[i] == -32768; hi += went[i] == 32767; }
	T_CHECK_MSG(lo + hi > 20, "the decoder gave nothing at the ends this time: %d and %d of %d samples", lo, hi, n_went);
	T_CHECK_MSG(web.full == lo + hi && web.fulls > 0, "%d told at full scale, %d went out so", web.full, lo + hi);
	T_CHECK_MSG(web.clips[1] == 0, "%d messages count %d samples as clipped: %d + %d went out at the ends, and nothing was cut", web.clips[1], web.clipped[1], lo, hi);
	radio_set_net_level(R.mgr, 0, true);

	T_CASE("nothing of the sound changes, whoever looks: what is at the ends goes out as it is, and so does what is next to them");
	for (int i = 0; i < 60 * PERIOD; i++) said[i] = (int16_t)(i % 5 == 0 ? end[i & 1] : near[i % 4]);
	for (int k = 0; k < 2; k++) {
		if (k) goes_out(60, NULL);
		else {                                                    /* nobody looks */
			run(NULL, 400);
			n_went = 0;
			rig_heard = keep_it;
			if (audio_announce_play(R.audio, 0, said, 60 * PERIOD) != 0) T_CHECK(!"no announcement");
			audio_set_ptt(R.audio, 0, true); audio_set_tx(R.audio, 0, true);
			run(NULL, 60);
			rig_heard = NULL;
			announce_end();
		}
		T_EQ(n_went, 60 * PERIOD);
		T_CHECK_MSG(!memcmp(went, said, 60 * PERIOD * sizeof *went), "%s", k ? "somebody looks" : "nobody looks");
	}
	T_EQ(writes(), 0);                                            /* nor anything in the codec */
	web_close(&web);
	port_down();
	down();
}

static void sound_card_gone(void)
{
	T_CASE("no samples at all: that is said, twice a second");
	card(TI, 6);
	up(CODEC_TI3204, false);
	port_up(true);
	web_open(&web);
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(tone_a, 20);
	T_CHECK(state(&web, "in", "ok"));
	int was = web.meters;
	for (int i = 0; i < 100; i++) {                               /* the sound card stands still; the rest goes on */
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(ctl, fds[j]);
		rig_now += 20;
		control_tick(ctl, rig_now);
		web_read(&web);
	}
	T_CHECK_MSG(web.meters - was >= 2 && web.meters - was <= 5, "%d in two seconds", web.meters - was);
	T_CHECK_MSG(strstr(web.last, "\"in\":{\"state\":\"none\"}") && strstr(web.last, "\"out\":{\"state\":\"none\"}"), "%s", web.last);
	T_CASE("and it comes back");
	run(tone_a, 20);
	T_CHECK_MSG(state(&web, "in", "ok"), "%s", web.last);
	web_close(&web);
	port_down();
	T_CASE("a hotspot without a sound card has none, and says so");
	port_up(false);
	web_open(&web);
	web_send(&web, "{\"id\":\"m1\",\"cmd\":\"meter\",\"t\":1}");
	run(NULL, 20);
	T_CHECK_MSG(strstr(web.reply, "\"id\":\"m1\",\"ok\":false"), "%s", web.reply);
	T_EQ(web.meters, 0);
	web_close(&web);
	port_down();
	down();
}

static void who_does_not_read(void)
{
	T_CASE("who does not read gets none on top of what still waits, and holds up nobody");
	card(TI, 6);
	up(CODEC_TI3204, false);
	port_up(true);
	int slow = tcp(2048);
	fcntl(slow, F_SETFL, O_NONBLOCK);
	int fds[CONTROL_MAX_CLIENTS], little = 4096;
	bool want[CONTROL_MAX_CLIENTS];
	run(NULL, 1);
	T_EQ(control_client_fds(ctl, fds, want), 1);
	setsockopt(fds[0], SOL_SOCKET, SO_SNDBUF, &little, sizeof little);      /* else this machine keeps megabytes for it */
	if (write(slow, "{\"cmd\":\"meter\",\"t\":1}\n", 22) != 22) T_CHECK(false);
	web_open(&other);
	int waits = 0;
	size_t had = 0;
	for (int i = 0; i < 4000; i++) {                              /* eighty seconds */
		if (i % 100 == 0) { if (write(slow, "{\"cmd\":\"meter\",\"t\":1}\n", 22) != 22) break; web_send(&other, "{\"cmd\":\"meter\",\"t\":1}"); }
		run(tone_a, 1);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) waits += want[j];
	}
	T_CHECK_MSG(other.meters >= 780, "%d", other.meters);
	T_CHECK_MSG(waits > 3000, "%d: it never was behind", waits);
	char buf[65536];
	ssize_t g;
	T_CASE("... and when it reads again it gets what is of then, after the little that was on its way");
	T_EQ(write(slow, "{\"cmd\":\"meter\",\"t\":2}\n", 22), 22);
	const char *then = NULL;
	for (int i = 0; i < 200 && !then; i++) {                      /* the kernel takes its time with so little room */
		while (had < sizeof buf - 1 && (g = read(slow, buf + had, sizeof buf - 1 - had)) > 0) had += (size_t)g;
		buf[had] = '\0';
		then = strstr(buf, "\"type\":\"meter\",\"t\":2,\"dt\":");
		run(tone_a, 1);
		t_msleep(2);
	}
	T_CHECK_MSG(then != NULL, "%zu bytes, and it is not there", had);
	int before = 0;
	for (const char *p = buf; (p = strstr(p, "\"type\":\"meter\",\"t\":1,")); p++) before++;
	T_CHECK_MSG(before > 3 && before < 40, "%d readings of before", before);
	close(slow);
	web_close(&other);
	port_down();
	down();
}

/* ---- listening ---- */
#define T1 "00112233445566778899aabbccddeeff"
#define T2 "ffeeddccbbaa99887766554433221100"
#define T3 "0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f"

static const char *ticket(const char *id) { static char s[80]; snprintf(s, sizeof s, "listen %s", id); return s; }
static void listen_to(web_t *w, const char *id, const char *src)
{
	char s[200];
	snprintf(s, sizeof s, "{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"ticket\":\"%s\",\"src\":\"%s\"}", id, src);
	w->reply[0] = '\0';
	web_send(w, s);
}
static void heard(web_t *w) { char s[80]; snprintf(s, sizeof s, "{\"cmd\":\"heard\",\"stream\":%d,\"n\":%u}", w->stream, w->seq); web_send(w, s); }
/* runs, and the page says what it has played */
static void never_sent(web_t *w)
{
	static const char *const n[] = { "4000000000", "4000000000", "-1", "\"x\"" };
	char s[80];
	for (int j = 0; j < 4; j++) {
		snprintf(s, sizeof s, "{\"cmd\":\"heard\",\"stream\":%d,\"n\":%s}", j ? w->stream : 0, n[j]);
		web_send(w, s);
	}
}
static void play(web_t *w, const int16_t *pcm, int turns) { for (int i = 0; i < turns; i += 5) { run(pcm, 5); if (w->blocks) heard(w); } }
static void forget(web_t *w) { w->n_pcm = w->blocks = w->gaps = w->odd = w->turned = w->n_of[0] = w->n_of[1] = 0; w->listens = 0; w->listen[0] = '\0'; }

/* is every sample of it in `p` (that repeats after LOOP), in order and with none left out? */
static bool all_of(const int16_t *got, int n, const int16_t *p)
{
	for (int at = 0; at < LOOP; at += PERIOD) {
		int i = 0;
		while (i < n && got[i] == p[(at + i) % LOOP]) i++;
		if (i == n) return i > 0;
	}
	return false;
}
static bool is_of(const web_t *w, const int16_t *p) { return all_of(w->pcm, w->n_pcm, p); }

static void listening(void)
{
	card(TI, 6);
	up(CODEC_TI3204, false);
	port_up(true);
	web_open(&web); web_open(&other);
	T_CASE("looking at the meter plays nothing");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}");
	run(tone_a, 100);
	T_CHECK(web.meters > 10); T_EQ(web.blocks, 0); T_EQ(web.odd, 0);

	T_CASE("not without a ticket of this unit's setup pages, nor with one that is made up, nor over a plain line");
	static const char *const no[] = { "{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"src\":\"in\"}",
		"{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"src\":\"in\",\"ticket\":\"\"}",
		"{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"src\":\"in\",\"ticket\":\"" T1 "\"}",
		"{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"src\":\"in\",\"authed\":true}" };
	for (size_t i = 0; i < sizeof no / sizeof no[0]; i++) {
		web.reply[0] = '\0';
		web_send(&web, no[i]);
		run(tone_a, 20);
		T_CHECK_MSG(strstr(web.reply, "\"id\":\"l\",\"ok\":false"), "%s: %s", no[i], web.reply);
	}
	NO("listen", "Bad request"); NO("listen 0011", "Bad request"); NO("listen " T1 "0", "Bad request"); NO("listen " T1 " in", "Bad request");
	NO("listen 00112233445566778899aabbccddeefg", "Bad request");
	OK(ticket(T1));
	int line = tcp(0);
	static const char by_line[] = "{\"id\":\"l\",\"cmd\":\"listen\",\"on\":true,\"ticket\":\"" T1 "\",\"src\":\"in\"}\n";
	T_EQ(write(line, by_line, sizeof by_line - 1), (ssize_t)sizeof by_line - 1);
	fcntl(line, F_SETFL, O_NONBLOCK);
	run(tone_a, 20);
	char buf[40000];
	ssize_t g = read(line, buf, sizeof buf - 1);
	buf[g > 0 ? g : 0] = '\0';
	T_CHECK_MSG(strstr(buf, "\"id\":\"l\",\"ok\":false"), "%s", buf);
	close(line);
	web.reply[0] = '\0';
	listen_to(&web, T2, "in");                                    /* one that is good waits: this is not it */
	run(tone_a, 10);
	T_CHECK_MSG(strstr(web.reply, "\"id\":\"l\",\"ok\":false"), "%s", web.reply);
	T_EQ(web.blocks + other.blocks, 0);

	T_CASE("with one: what comes in, sample for sample, to that page and to no other");
	listen_to(&web, T1, "in");
	run(tone_a, 2);
	T_CHECK_MSG(strstr(web.reply, "\"id\":\"l\",\"ok\":true") && strstr(web.reply, "\"rate\":16000") && strstr(web.reply, "\"src\":\"in\""), "%s", web.reply);
	forget(&web);
	play(&web, tone_a, 100);
	T_CHECK_MSG(web.blocks >= 48 && web.blocks <= 51, "%d blocks in two seconds", web.blocks);
	T_EQ(web.src, 0); T_EQ(web.gaps, 0); T_EQ(web.odd, 0); T_EQ(other.blocks, 0);
	T_CHECK_MSG(is_of(&web, tone_a), "not what came in");
	T_CASE("the meter of who listens goes on as before, and the receive level beside it");
	web_send(&web, "{\"cmd\":\"meter\",\"t\":1}"); web_send(&web, "{\"cmd\":\"level\"}");
	int readings = web.meters;
	forget(&web);
	play(&web, tone_a, 100);
	T_CHECK_MSG(web.meters - readings >= 31, "%d readings in two seconds", web.meters - readings);
	T_CHECK_MSG(web.blocks >= 48 && is_of(&web, tone_a), "%d blocks", web.blocks);
	T_CASE("a ticket is good for one time, and for ten seconds");
	listen_to(&other, T1, "in");
	run(tone_a, 10);
	T_CHECK_MSG(strstr(other.reply, "\"ok\":false"), "%s", other.reply); T_EQ(other.blocks, 0);
	OK(ticket(T2));
	play(&web, tone_a, 550);
	listen_to(&other, T2, "in");
	play(&web, tone_a, 10);
	T_CHECK_MSG(strstr(other.reply, "\"ok\":false"), "%s", other.reply); T_EQ(other.blocks, 0);

	T_CASE("the other side of it: the old one ends first, and not one sample of it comes after");
	int old = web.stream;
	OK(ticket(T3));
	announce_b(8000);
	play(&web, tone_a, 20);
	forget(&web);
	listen_to(&web, T3, "out");
	run(tone_a, 1);
	forget(&web);                                                 /* what was on its way */
	play(&web, tone_a, 100);
	T_CHECK_MSG(web.blocks >= 48, "%d", web.blocks); T_EQ(web.src, 1); T_CHECK(web.stream != old);
	T_CHECK_MSG(is_of(&web, tone_b), "not what went out");
	T_CASE("nothing goes out: nothing is played, not what comes in either");
	announce_end();
	play(&web, tone_a, 5);
	forget(&web);
	run(tone_a, 250);                                             /* ... and it is no reason to end it */
	T_EQ(web.blocks, 0); T_EQ(web.listens, 0);
	announce_b(1000);
	play(&web, tone_a, 40);
	T_CHECK_MSG(web.blocks >= 18 && is_of(&web, tone_b), "%d", web.blocks);
	announce_end();

	T_CASE("auto: one stream, with what goes to the transmitter while it is fed, and else with what comes in");
	OK(ticket(T1)); listen_to(&web, T1, "auto");
	run(tone_a, 1);
	T_CHECK_MSG(strstr(web.reply, "\"id\":\"l\",\"ok\":true") && strstr(web.reply, "\"src\":\"auto\""), "%s", web.reply);
	for (int k = 0; k < 3; k++) {
		forget(&web);
		play(&web, tone_a, 45);
		int was = web.stream, n = web.n_of[0];
		T_CHECK_MSG(web.n_of[1] == 0 && n >= 40 * PERIOD && all_of(web.of[0], n, tone_a), "%d: %d samples of what comes in, %d of the other", k, n, web.n_of[1]);
		forget(&web);
		announce_b(2000);
		play(&web, tone_a, 5 * (6 + k));
		T_CHECK_MSG(web.turned <= 1 && web.src == 1 && web.gaps == 0 && web.stream == was, "%d: %d turns, side %d, %d gaps", k, web.turned, web.src, web.gaps);
		T_CHECK_MSG(web.n_of[1] >= 20 * PERIOD && all_of(web.of[1], web.n_of[1], tone_b), "%d: not what goes out, and only that", k);
		T_CHECK_MSG(web.n_of[0] < 640 && (!web.n_of[0] || all_of(web.of[0], web.n_of[0], tone_a)), "%d: %d samples of what comes in are in between", k, web.n_of[0]);
		T_CHECK_MSG(web.n_of[0] + web.n_of[1] > (5 * (6 + k) - 3) * PERIOD, "%d: a hole at the turn: %d and %d samples", k, web.n_of[0], web.n_of[1]);
		forget(&web);
		announce_end();
		play(&web, tone_a, 20);
		T_CHECK_MSG(web.turned <= 1 && web.src == 0 && web.gaps == 0 && web.stream == was && web.listens == 0, "%d: %d turns, side %d", k, web.turned, web.src);
		T_CHECK_MSG(web.n_of[0] >= 16 * PERIOD && all_of(web.of[0], web.n_of[0], tone_a), "%d: not what comes in again", k);
		T_CHECK_MSG(web.n_of[1] < 640, "%d: %d samples of what went out are still told", k, web.n_of[1]);
	}
	T_CASE("... for who may listen, once for each ticket, as before");
	web.reply[0] = '\0';
	listen_to(&web, T1, "auto");
	run(tone_a, 2);
	T_CHECK_MSG(strstr(web.reply, "\"ok\":false"), "%s", web.reply);
	forget(&web);
	run(tone_a, 20);
	T_EQ(web.blocks, 0);

	T_CASE("muted: it stops at once, and stays so");
	OK(ticket(T1)); listen_to(&web, T1, "in"); play(&web, tone_a, 20);
	web.reply[0] = '\0';
	web_send(&web, "{\"id\":\"q\",\"cmd\":\"listen\",\"on\":false}");
	run(tone_a, 1);
	T_CHECK_MSG(strstr(web.reply, "\"id\":\"q\",\"ok\":true"), "%s", web.reply);
	forget(&web);
	run(tone_a, 100);
	T_EQ(web.blocks, 0);
	heard(&web);
	run(tone_a, 10);
	T_EQ(web.blocks, 0);

	T_CASE("a page that does not say it plays gets no more than a moment of it, and then no more at all");
	OK(ticket(T1)); listen_to(&web, T1, "in");
	run(tone_a, 1);
	forget(&web);
	run(tone_a, 60);
	T_CHECK_MSG(web.blocks >= 15 && web.blocks <= 26, "%d blocks on their way", web.blocks);
	int on_way = web.blocks;
	run(tone_b, 60);                                              /* this it misses */
	run(tone_a, 2);
	T_EQ(web.blocks, on_way); T_EQ(web.listens, 0);
	T_CASE("it goes on with now, not with what it missed");
	heard(&web);
	forget(&web);
	run(tone_a, 10);
	T_CHECK_MSG(web.blocks >= 4 && web.blocks <= 6, "%d", web.blocks);
	T_CHECK_MSG(is_of(&web, tone_a), "something else, or a hole");
	run(tone_a, 250);
	T_EQ(web.listens, 1);
	T_CHECK_MSG(strstr(web.listen, "\"on\":false") && strstr(web.listen, "\"why\":\""), "%s", web.listen);
	forget(&web);
	run(tone_a, 50);
	T_EQ(web.blocks, 0);

	T_CASE("the program was held up: who listens goes on with now, and is not blamed for it");
	for (int k = 0; k < 3; k++) {
		static const int ms[3] = { 400, 1500, 4000 };
		OK(ticket(T1)); listen_to(&web, T1, "in");
		play(&web, tone_a, 20);
		run(tone_a, 1);                                           /* something is on its way */
		held_up(tone_a, ms[k] / 20);
		forget(&web);
		play(&web, tone_b, 20);
		T_CHECK_MSG(web.listens == 0 && web.blocks >= 8, "%d ms: %d blocks, %s", ms[k], web.blocks, web.listen);
		T_CHECK_MSG(is_of(&web, tone_b), "%d ms: not only what came in after that", ms[k]);
	}

	T_CASE("acknowledging what was never sent is no way round it");
	OK(ticket(T1)); listen_to(&web, T1, "in");
	run(tone_a, 5);
	T_CHECK(web.blocks > 0);
	forget(&web);
	for (int i = 0; i < 10; i++) { never_sent(&web); run(tone_a, 10); }
	T_CHECK_MSG(web.blocks <= 26, "%d", web.blocks);
	T_CASE("... nor does it end what goes well");
	forget(&web);
	for (int i = 0; i < 20; i++) { heard(&web); never_sent(&web); run(tone_a, 5); }
	T_CHECK_MSG(web.blocks >= 45, "%d blocks in two seconds", web.blocks);
	web_send(&web, "{\"cmd\":\"listen\",\"on\":false}");

	T_CASE("a connection that ends takes it along");
	OK(ticket(T2)); listen_to(&other, T2, "in"); play(&other, tone_a, 10);
	T_CHECK(other.blocks > 2);
	web_close(&other);
	run(tone_a, 10);

	T_CASE("no more than a few at once");
	static web_t more[5];
	int got = 0;
	for (int i = 0; i < 5; i++) {
		char id[33];
		snprintf(id, sizeof id, "%032x", 0x1234 + i);
		web_open(&more[i]);
		OK(ticket(id));
		listen_to(&more[i], id, "in");
		run(tone_a, 2);
		web_read(&more[i]);
		got += strstr(more[i].reply, "\"ok\":true") != NULL;
	}
	T_EQ(got, 4);
	for (int i = 0; i < 5; i++) close(more[i].fd);
	run(tone_a, 5);

	T_CASE("served by the hotspot itself: its own login, and no ticket");
	web_send(&web, "{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}");
	run(tone_a, 2);
	T_CHECK_MSG(strstr(web.reply, "\"authed\":true"), "%s", web.reply);
	forget(&web);
	listen_to(&web, "", "in");
	play(&web, tone_a, 20);
	T_CHECK_MSG(web.blocks >= 8, "%d: %s", web.blocks, web.reply);
	listen_to(&web, "", "both");
	run(tone_a, 2);
	T_CHECK_MSG(strstr(web.reply, "\"ok\":false"), "%s", web.reply);
	T_CASE("nothing was keyed, set or sent for any of it");
	T_EQ(out.keyings, 0); T_EQ(out.sent, 0); T_EQ(writes(), 0);
	web_close(&web);
	port_down();
#ifndef T_NO_METER
	T_CASE("no control port: no ticket");
	NO(ticket(T1), "switched off");
#endif
	down();
}

int main(void)
{
	alarm(1200);                                    /* something waits for what does not come: a failure, not a wait */
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	sig_tone(tone_a, LOOP, A_HZ, -12);
	sig_tone(tone_b, LOOP, B_HZ, -6);
	for (int i = 1; i < 5; i++) memcpy(tone_b + i * LOOP, tone_b, LOOP * sizeof *tone_b);
#ifndef T_NO_METER
	measurement();
	the_ends_of_the_scale();
	the_low_end();
	taps();
	nothing_else_changes();
#endif
	who_looks();
	the_warning();
	sound_card_gone();
	who_does_not_read();
	listening();
	(void)WM;
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	return t_done("meter");
}
