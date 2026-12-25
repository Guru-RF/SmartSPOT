/* fake_stick.c — see fake_stick.h. TEST FIXTURE ONLY. */
#include "fake_stick.h"
#include "toy_codec.h"

#include "../../src/vocoder/ambe_fec.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

#define PKT_START   0x61
#define PKT_CONTROL 0x00
#define PKT_CHANNEL 0x01
#define PKT_SPEECH  0x02

#define FLD_SPCHD        0x00
#define FLD_CHAND        0x01
#define FLD_ECMODE       0x05
#define FLD_RATET        0x09
#define FLD_RATEP        0x0a
#define FLD_PRODID       0x30
#define FLD_VERSTRING    0x31
#define FLD_RESETSOFTCFG 0x34
#define FLD_READY        0x39

static const uint8_t RATEP_DSTAR[12] = {
	0x01, 0x30, 0x07, 0x63, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x48,
};

struct fake_stick {
	int        master, keeper;      /* keeper: our own open of the slave, so the
					 * line never reads as hung up            */
	char       path[128];
	pthread_t  thread;
	_Atomic int stop;
	_Atomic int knob[FS_KNOBS];

	pthread_mutex_t    lock;        /* stats */
	fake_stick_stats_t st;

	int   rate;                     /* -1 none, else SSV_CODEC_* */
	toy_t enc[2], dec[2];

	uint8_t buf[8192];
	size_t  len;
};

static void bump(fake_stick_t *s, int *field)
{
	pthread_mutex_lock(&s->lock);
	(*field)++;
	pthread_mutex_unlock(&s->lock);
}

static void reply(fake_stick_t *s, uint8_t type, const uint8_t *pl, size_t n)
{
	if (atomic_load(&s->knob[FS_MUTE]))
		return;
	int d = atomic_load(&s->knob[FS_DELAY_MS]);
	if (d > 0)
		usleep((useconds_t)d * 1000);
	uint8_t pkt[4 + 400];
	size_t o = 0;
	if (atomic_load(&s->knob[FS_GARBAGE])) {
		static const uint8_t noise[5] = { 0x00, 0xFF, 0x13, 0x37, 0x62 };
		memcpy(pkt, noise, sizeof noise);
		o = sizeof noise;
		if (write(s->master, pkt, o) < 0) { /* the reader will time out */ }
		o = 0;
	}
	pkt[o++] = PKT_START;
	pkt[o++] = (uint8_t)(n >> 8);
	pkt[o++] = (uint8_t)(n & 0xFF);
	pkt[o++] = type;
	memcpy(pkt + o, pl, n);
	o += n;
	size_t off = 0;
	while (off < o) {
		ssize_t k = write(s->master, pkt + off, o - off);
		if (k < 0) {
			if (errno == EINTR || errno == EAGAIN) { usleep(200); continue; }
			return;
		}
		off += (size_t)k;
	}
}

static void set_rate(fake_stick_t *s, int rate)
{
	pthread_mutex_lock(&s->lock);
	if (s->rate >= 0 && s->rate != rate)
		s->st.mode_switches++;
	pthread_mutex_unlock(&s->lock);
	s->rate = rate;
}

static void on_control(fake_stick_t *s, const uint8_t *p, size_t n)
{
	if (n < 1)
		return;
	switch (p[0]) {
	case FLD_RESETSOFTCFG: {
		uint8_t r[1] = { FLD_READY };
		bump(s, &s->st.resets);
		s->rate = -1;
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	case FLD_PRODID: {
		static const uint8_t r[] = { FLD_PRODID, 'F','A','K','E','3','0','0','0', 0 };
		bump(s, &s->st.prodid);
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	case FLD_VERSTRING: {
		static const uint8_t r[] = { FLD_VERSTRING, 't','e','s','t','-','f','i','x','t','u','r','e', 0 };
		bump(s, &s->st.verstring);
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	case FLD_RATET: {
		uint8_t r[2] = { FLD_RATET, 0x00 };
		bump(s, &s->st.ratet);
		if (n >= 2 && p[1] == 33)
			set_rate(s, SSV_CODEC_AMBE2_3600X2450);
		else
			bump(s, &s->st.bad_rate);
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	case FLD_RATEP: {
		uint8_t r[2] = { FLD_RATEP, 0x00 };
		bump(s, &s->st.ratep);
		if (atomic_load(&s->knob[FS_FAIL_RATEP])) {
			r[1] = 0x01;
		} else if (n >= 13 && !memcmp(p + 1, RATEP_DSTAR, 12)) {
			set_rate(s, SSV_CODEC_AMBE_3600X2400);
		} else {
			bump(s, &s->st.bad_rate);
		}
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	case FLD_ECMODE: {
		uint8_t r[2] = { FLD_ECMODE, 0x00 };
		pthread_mutex_lock(&s->lock);
		s->st.ecmode++;
		s->st.last_ecmode = n >= 3 ? (p[1] << 8) | p[2] : -1;
		pthread_mutex_unlock(&s->lock);
		reply(s, PKT_CONTROL, r, sizeof r);
		break;
	}
	default:
		bump(s, &s->st.proto_err);
		break;
	}
}

static void on_speech(fake_stick_t *s, const uint8_t *p, size_t n)
{
	if (n != 2 + 320 || p[0] != FLD_SPCHD || p[1] != 160) {
		bump(s, &s->st.proto_err);
		return;
	}
	if (s->rate < 0) {
		bump(s, &s->st.unconfigured);
		return;
	}
	int16_t pcm[160];
	for (int i = 0; i < 160; i++)
		pcm[i] = (int16_t)(uint16_t)((p[2 + 2 * i] << 8) | p[3 + 2 * i]);
	if ((pcm[159] == FS_MARK_AMBE2 && s->rate != SSV_CODEC_AMBE2_3600X2450) ||
	    (pcm[159] == FS_MARK_DSTAR && s->rate != SSV_CODEC_AMBE_3600X2400))
		bump(s, &s->st.enc_mode_mismatch);
	bump(s, &s->st.enc[s->rate]);

	if (atomic_load(&s->knob[FS_WRONG_TYPE])) {
		uint8_t r[1] = { FLD_READY };
		reply(s, PKT_CONTROL, r, sizeof r);
		return;
	}
	uint8_t fr[9], r[2 + 9];
	toy_encode(&s->enc[s->rate], pcm, fr);
	r[0] = FLD_CHAND;
	if (atomic_load(&s->knob[FS_SHORT_ENCODE])) {
		r[1] = 49;                      /* a 49-bit frame: 7 bytes */
		memcpy(r + 2, fr, 7);
		reply(s, PKT_CHANNEL, r, 2 + 7);
	} else {
		r[1] = 72;
		memcpy(r + 2, fr, 9);
		reply(s, PKT_CHANNEL, r, 2 + 9);
	}
}

static void on_channel(fake_stick_t *s, const uint8_t *p, size_t n)
{
	if (n < 2 || p[0] != FLD_CHAND || (size_t)((p[1] + 7) / 8) + 2 != n) {
		bump(s, &s->st.proto_err);
		return;
	}
	if (s->rate < 0) {
		bump(s, &s->st.unconfigured);
		return;
	}
	int16_t pcm[160];
	memset(pcm, 0, sizeof pcm);
	if (p[1] == 72) {
		const int other = 1 - s->rate;
		if (ambe_fec_errors(s->rate, p + 2) != 0 && ambe_fec_errors(other, p + 2) == 0)
			bump(s, &s->st.dec_mode_mismatch);
		toy_decode(&s->dec[s->rate], p + 2, pcm);
	}
	bump(s, &s->st.dec[s->rate]);

	int ns = atomic_load(&s->knob[FS_SHORT_DECODE]) ? 80 : 160;
	uint8_t r[2 + 320];
	r[0] = FLD_SPCHD;
	r[1] = (uint8_t)ns;
	for (int i = 0; i < ns; i++) {
		r[2 + 2 * i] = (uint8_t)((uint16_t)pcm[i] >> 8);
		r[3 + 2 * i] = (uint8_t)((uint16_t)pcm[i] & 0xFF);
	}
	reply(s, PKT_SPEECH, r, 2 + 2 * (size_t)ns);
}

static void parse(fake_stick_t *s)
{
	for (;;) {
		size_t skip = 0;
		while (skip < s->len && s->buf[skip] != PKT_START)
			skip++;
		if (skip) {
			pthread_mutex_lock(&s->lock);
			s->st.proto_err += (int)skip;
			pthread_mutex_unlock(&s->lock);
			memmove(s->buf, s->buf + skip, s->len - skip);
			s->len -= skip;
		}
		if (s->len < 4)
			return;
		size_t n = ((size_t)s->buf[1] << 8) | s->buf[2];
		if (n > 2048) {                 /* not a length the driver ever sends */
			bump(s, &s->st.proto_err);
			memmove(s->buf, s->buf + 1, --s->len);
			continue;
		}
		if (s->len < 4 + n)
			return;
		uint8_t type = s->buf[3];
		if (type == PKT_CONTROL)      on_control(s, s->buf + 4, n);
		else if (type == PKT_SPEECH)  on_speech(s, s->buf + 4, n);
		else if (type == PKT_CHANNEL) on_channel(s, s->buf + 4, n);
		else                          bump(s, &s->st.proto_err);
		memmove(s->buf, s->buf + 4 + n, s->len - 4 - n);
		s->len -= 4 + n;
	}
}

static void *run(void *arg)
{
	fake_stick_t *s = arg;
	while (!atomic_load(&s->stop)) {
		struct pollfd pf = { .fd = s->master, .events = POLLIN };
		int r = poll(&pf, 1, 20);
		if (r <= 0)
			continue;
		if (s->len >= sizeof s->buf)
			s->len = 0;
		ssize_t k = read(s->master, s->buf + s->len, sizeof s->buf - s->len);
		if (k <= 0) {
			usleep(1000);
			continue;
		}
		s->len += (size_t)k;
		parse(s);
	}
	return NULL;
}

fake_stick_t *fake_stick_new(void)
{
	fake_stick_t *s = calloc(1, sizeof *s);
	if (!s)
		return NULL;
	s->master = s->keeper = -1;
	s->rate = -1;
	pthread_mutex_init(&s->lock, NULL);
	for (int c = 0; c < 2; c++) {
		toy_init(&s->enc[c], c, TOY_TAG_STICK);
		toy_init(&s->dec[c], c, TOY_TAG_STICK);
	}
	s->master = posix_openpt(O_RDWR | O_NOCTTY);
	if (s->master < 0 || grantpt(s->master) != 0 || unlockpt(s->master) != 0 ||
	    ptsname_r(s->master, s->path, sizeof s->path) != 0)
		goto fail;
	s->keeper = open(s->path, O_RDWR | O_NOCTTY);
	if (s->keeper < 0)
		goto fail;
	struct termios tio;                     /* raw from the first byte on */
	if (tcgetattr(s->keeper, &tio) == 0) {
		cfmakeraw(&tio);
		tcsetattr(s->keeper, TCSANOW, &tio);
	}
	if (pthread_create(&s->thread, NULL, run, s) != 0)
		goto fail;
	return s;
fail:
	if (s->keeper >= 0) close(s->keeper);
	if (s->master >= 0) close(s->master);
	free(s);
	return NULL;
}

const char *fake_stick_path(const fake_stick_t *s) { return s->path; }

void fake_stick_set(fake_stick_t *s, fake_stick_knob_t k, int value)
{
	if (k >= 0 && k < FS_KNOBS)
		atomic_store(&s->knob[k], value);
}

void fake_stick_stats(fake_stick_t *s, fake_stick_stats_t *out)
{
	pthread_mutex_lock(&s->lock);
	*out = s->st;
	pthread_mutex_unlock(&s->lock);
}

static void halt(fake_stick_t *s)
{
	if (!atomic_exchange(&s->stop, 1))
		pthread_join(s->thread, NULL);
	if (s->keeper >= 0) { close(s->keeper); s->keeper = -1; }
	if (s->master >= 0) { close(s->master); s->master = -1; }
}

void fake_stick_unplug(fake_stick_t *s) { halt(s); }

void fake_stick_free(fake_stick_t *s)
{
	if (!s)
		return;
	halt(s);
	pthread_mutex_destroy(&s->lock);
	free(s);
}
