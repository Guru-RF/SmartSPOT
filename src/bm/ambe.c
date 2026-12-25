/*
 * ambe.c — DVSI AMBE-3000 serial packet protocol (DMR mode).
 *
 * Protocol reference (DVSI AMBE-3000R manual; cross-checked against the
 * janakj/ambe and DVSwitch AMBEserver implementations):
 *
 *   Packet = 0x61 | len_hi | len_lo | type | payload[len]
 *            len is big-endian and counts only the payload bytes.
 *   type: 0x00 control, 0x01 channel (AMBE bits), 0x02 speech (PCM samples)
 *
 *   A payload is a sequence of fields, each starting with a 1-byte field id.
 *   We only build/parse the handful of fields needed for DMR voice.
 */
#include "ambe.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/select.h>

#ifdef __APPLE__
#include <IOKit/serial/ioss.h> /* IOSSIOSPEED for non-standard baud rates */
#endif

#ifdef __linux__
#include <linux/serial.h>      /* ASYNC_LOW_LATENCY: FTDI 1 ms latency timer */
#endif

/* ---- protocol constants ---------------------------------------------- */

#define PKT_START   0x61
#define PKT_CONTROL 0x00
#define PKT_CHANNEL 0x01
#define PKT_SPEECH  0x02

#define FLD_SPCHD        0x00 /* speech samples: [0x00][nsamples][int16 BE...] */
#define FLD_CHAND        0x01 /* channel bits:   [0x01][nbits][bytes...]       */
#define FLD_ECMODE       0x05 /* encoder mode:   [0x05][hi][lo] (16-bit word)  */
#define FLD_RATET        0x09 /* rate from table:[0x09][index]                 */
#define FLD_RATEP        0x0a /* custom rate:    [0x0a][6 x uint16 BE]         */
#define FLD_PARITY       0x2f
#define FLD_PRODID       0x30
#define FLD_VERSTRING    0x31
#define FLD_RESETSOFTCFG 0x34
#define FLD_READY        0x39

/* DMR with FEC = AMBE-3000 rate table index 33 (matches G4KLX/MMDVM tooling).
 * Equivalent custom config would be RATEP {0x0431,0x0754,0x2400,0,0,0x6F48}. */
#define RATE_DMR_FEC 33

/* D-STAR (AMBE 2400x1200 with FEC). There is no single rate-table index for the
 * 3600 bps D-STAR voice+FEC frame, so it is driven via the custom RATEP words
 * {0x0130,0x0763,0x4000,0x0000,0x0000,0x0048} — byte-for-byte the config used by
 * G4KLX AMBETools/DummyRepeater. Produces the same 72-bit / 9-byte frame. */
static const uint8_t RATEP_DSTAR[12] = {
	0x01, 0x30, 0x07, 0x63, 0x40, 0x00,
	0x00, 0x00, 0x00, 0x00, 0x00, 0x48,
};

#define IO_TIMEOUT_MS 2000
#define MAX_PAYLOAD   2048

struct ambe {
	int fd;
};

/* ---- low-level serial I/O -------------------------------------------- */

/* Wait until fd is ready for read (want_read=1) or write (0). select() is used
 * instead of poll() because poll() is unreliable on serial devices on macOS. */
static int wait_fd(int fd, int want_read, int timeout_ms)
{
	fd_set set;
	FD_ZERO(&set);
	FD_SET(fd, &set);
	struct timeval tv = {.tv_sec = timeout_ms / 1000,
			     .tv_usec = (timeout_ms % 1000) * 1000};
	return select(fd + 1, want_read ? &set : NULL, want_read ? NULL : &set,
		      NULL, &tv);
}

static int write_all(int fd, const void *buf, size_t n)
{
	size_t off = 0;
	while (off < n) {
		ssize_t k = write(fd, (const char *)buf + off, n - off);
		if (k < 0) {
			if (errno == EINTR)
				continue;
			if (errno == EAGAIN) {
				wait_fd(fd, 0, IO_TIMEOUT_MS);
				continue;
			}
			return -1;
		}
		off += (size_t)k;
	}
	return 0;
}

/* Read exactly n bytes or fail. Returns 0 ok, -1 error, -2 timeout. */
static int read_exact(int fd, void *buf, size_t n, int timeout_ms)
{
	size_t off = 0;
	while (off < n) {
		int r = wait_fd(fd, 1, timeout_ms);
		if (r < 0) {
			if (errno == EINTR)
				continue;
			return -1;
		}
		if (r == 0)
			return -2;
		ssize_t k = read(fd, (char *)buf + off, n - off);
		if (k < 0) {
			if (errno == EINTR || errno == EAGAIN)
				continue;
			return -1;
		}
		if (k == 0)
			return -1;
		off += (size_t)k;
	}
	return 0;
}

static int write_packet(ambe_t *a, uint8_t type, const uint8_t *payload, size_t len)
{
	uint8_t hdr[4] = {PKT_START, (uint8_t)(len >> 8), (uint8_t)(len & 0xff), type};
	if (write_all(a->fd, hdr, 4) < 0)
		return -1;
	if (len && write_all(a->fd, payload, len) < 0)
		return -1;
	return 0;
}

/* Read the next protocol packet. Fills type/payload/len. Returns 0/-1/-2. */
static int read_packet(ambe_t *a, uint8_t *type, uint8_t *payload, size_t cap, size_t *len)
{
	uint8_t b;
	for (;;) { /* hunt for start byte */
		int r = read_exact(a->fd, &b, 1, IO_TIMEOUT_MS);
		if (r)
			return r;
		if (b == PKT_START)
			break;
	}
	uint8_t hdr[3];
	int r = read_exact(a->fd, hdr, 3, IO_TIMEOUT_MS);
	if (r)
		return r;
	size_t n = ((size_t)hdr[0] << 8) | hdr[1];
	*type = hdr[2];
	if (n > cap)
		return -3;
	r = read_exact(a->fd, payload, n, IO_TIMEOUT_MS);
	if (r)
		return r;
	*len = n;
	return 0;
}

/* ---- field helpers --------------------------------------------------- */

/*
 * Locate field `id` in a payload, skipping a leading CHANNEL0 selector if
 * present. Returns the offset of the byte *after* the field id (i.e. the
 * field's first parameter), or -1 if not found at the expected position.
 */
static int field_at(const uint8_t *p, size_t len, uint8_t id)
{
	size_t i = 0;
	if (i < len && p[i] == 0x40) /* tolerate a leading CHANNEL0 selector */
		i++;
	if (i < len && p[i] == id)
		return (int)(i + 1);
	return -1;
}

/* ---- public: open / close -------------------------------------------- */

/* Map a baud rate to a Bxxxx termios constant, or 0 if there isn't one on this
 * platform (macOS tops out at B230400; higher rates need IOSSIOSPEED). */
static speed_t baud_to_speed(int b)
{
	switch (b) {
	case 9600:   return B9600;
	case 19200:  return B19200;
	case 38400:  return B38400;
	case 57600:  return B57600;
	case 115200: return B115200;
	case 230400: return B230400;
#ifdef B460800
	case 460800: return B460800;
#endif
#ifdef B921600
	case 921600: return B921600;
#endif
	default:     return (speed_t)0;
	}
}

ambe_t *ambe_open(const char *device, int baud, bool rtscts)
{
	/* O_NONBLOCK so a macOS /dev/tty.* device does not block on DCD. */
	int fd = open(device, O_RDWR | O_NOCTTY | O_NONBLOCK);
	if (fd < 0) {
		fprintf(stderr, "ambe: open %s: %s\n", device, strerror(errno));
		return NULL;
	}

	struct termios tty;
	if (tcgetattr(fd, &tty) < 0) {
		fprintf(stderr, "ambe: tcgetattr: %s\n", strerror(errno));
		close(fd);
		return NULL;
	}
	cfmakeraw(&tty);
	tty.c_cflag |= (CLOCAL | CREAD);
	tty.c_cflag &= ~CSIZE;
	tty.c_cflag |= CS8;
	tty.c_cflag &= ~PARENB; /* no parity bit on the line */
	tty.c_cflag &= ~CSTOPB; /* 1 stop bit */
#ifdef CRTSCTS
	if (rtscts)
		tty.c_cflag |= CRTSCTS;
	else
		tty.c_cflag &= ~CRTSCTS;
#endif
	tty.c_cc[VMIN]  = 0; /* non-blocking; we drive timing with poll() */
	tty.c_cc[VTIME] = 0;

	/* Prefer a native Bxxxx constant; fall back to IOSSIOSPEED for rates the
	 * platform's termios cannot express (macOS > B230400). */
	speed_t s = baud_to_speed(baud);
	bool need_ioss = (s == (speed_t)0);
	if (need_ioss)
		s = B230400; /* placeholder, overridden by IOSSIOSPEED below */
	cfsetispeed(&tty, s);
	cfsetospeed(&tty, s);

	if (tcsetattr(fd, TCSANOW, &tty) < 0) {
		fprintf(stderr, "ambe: tcsetattr: %s\n", strerror(errno));
		close(fd);
		return NULL;
	}

#ifdef __APPLE__
	if (need_ioss) {
		speed_t real = (speed_t)baud;
		if (ioctl(fd, IOSSIOSPEED, &real) < 0) {
			fprintf(stderr, "ambe: IOSSIOSPEED %d: %s\n", baud, strerror(errno));
			close(fd);
			return NULL;
		}
	}
	/* Drop the FTDI latency timer from the 16 ms default to 1 ms so each frame's
	 * serial round-trip stays well under the 20 ms realtime budget. Best-effort. */
	unsigned long latency = 1;
	if (ioctl(fd, IOSSDATALAT, &latency) < 0)
		fprintf(stderr, "ambe: IOSSDATALAT (non-fatal): %s\n", strerror(errno));
#else
	if (need_ioss) {
		fprintf(stderr, "ambe: unsupported baud %d (use a standard rate)\n", baud);
		close(fd);
		return NULL;
	}
#ifdef __linux__
	/* Drop the FTDI latency timer from the 16 ms default to 1 ms via
	 * ASYNC_LOW_LATENCY, so each frame's serial round-trip stays under the 20 ms
	 * realtime budget. Without this, audio is badly garbled on Linux/Pi.
	 * Best-effort: ignore if the driver doesn't support it. */
	{
		struct serial_struct ss;
		if (ioctl(fd, TIOCGSERIAL, &ss) == 0) {
			ss.flags |= ASYNC_LOW_LATENCY;
			if (ioctl(fd, TIOCSSERIAL, &ss) < 0)
				fprintf(stderr, "ambe: ASYNC_LOW_LATENCY (non-fatal): %s\n", strerror(errno));
		}
	}
#endif
#endif

	tcflush(fd, TCIOFLUSH);

	ambe_t *a = calloc(1, sizeof(*a));
	if (!a) {
		close(fd);
		return NULL;
	}
	a->fd = fd;
	return a;
}

void ambe_close(ambe_t *a)
{
	if (!a)
		return;
	if (a->fd >= 0)
		close(a->fd);
	free(a);
}

int ambe_fd(const ambe_t *a)
{
	return a ? a->fd : -1;
}

int ambe_set_lines(ambe_t *a, int dtr, int rts)
{
	int bits;
	if (ioctl(a->fd, TIOCMGET, &bits) < 0)
		return -1;
	if (dtr == 1)
		bits |= TIOCM_DTR;
	else if (dtr == 0)
		bits &= ~TIOCM_DTR;
	if (rts == 1)
		bits |= TIOCM_RTS;
	else if (rts == 0)
		bits &= ~TIOCM_RTS;
	return ioctl(a->fd, TIOCMSET, &bits);
}

/* ---- public: control ------------------------------------------------- */

int ambe_reset(ambe_t *a)
{
	/* RESETSOFTCFG with the standard soft-config payload (per G4KLX AMBEtools). */
	uint8_t req[] = {FLD_RESETSOFTCFG, 0x05, 0x00, 0x00, 0x0F, 0x00, 0x00};
	if (write_packet(a, PKT_CONTROL, req, sizeof req) < 0)
		return -1;

	/* Chip emits a READY control packet once it has rebooted. */
	for (int tries = 0; tries < 8; tries++) {
		uint8_t type;
		uint8_t pl[MAX_PAYLOAD];
		size_t len;
		int r = read_packet(a, &type, pl, sizeof pl, &len);
		if (r)
			return r;
		if (type == PKT_CONTROL && len >= 1 && pl[0] == FLD_READY)
			return 0;
	}
	return -1;
}

static int query_string(ambe_t *a, uint8_t field, char *out, size_t cap)
{
	uint8_t req = field;
	if (write_packet(a, PKT_CONTROL, &req, 1) < 0)
		return -1;

	uint8_t type;
	uint8_t pl[MAX_PAYLOAD];
	size_t len;
	int r = read_packet(a, &type, pl, sizeof pl, &len);
	if (r)
		return r;
	if (type != PKT_CONTROL || len < 1 || pl[0] != field)
		return -1;

	/* Copy printable chars after the field id, stop at NUL / parity field. */
	size_t o = 0;
	for (size_t i = 1; i < len && o + 1 < cap; i++) {
		uint8_t c = pl[i];
		if (c == 0x00 || c == FLD_PARITY)
			break;
		if (c >= 0x20 && c < 0x7f)
			out[o++] = (char)c;
	}
	out[o] = '\0';
	return 0;
}

int ambe_product_id(ambe_t *a, char *out, size_t cap)
{
	return query_string(a, FLD_PRODID, out, cap);
}

int ambe_version(ambe_t *a, char *out, size_t cap)
{
	return query_string(a, FLD_VERSTRING, out, cap);
}

int ambe_configure_dmr(ambe_t *a)
{
	/* Select DMR rate from the chip's table: [0x09][33]. */
	uint8_t req[] = {FLD_RATET, RATE_DMR_FEC};
	if (write_packet(a, PKT_CONTROL, req, sizeof req) < 0)
		return -1;

	uint8_t type;
	uint8_t resp[MAX_PAYLOAD];
	size_t len;
	int r = read_packet(a, &type, resp, sizeof resp, &len);
	if (r)
		return r;
	if (type != PKT_CONTROL || field_at(resp, len, FLD_RATET) < 0)
		return -1;

	return 0;
}

int ambe_configure_dstar(ambe_t *a, int noise_suppress)
{
	/* Custom rate: [0x0a][6 x uint16 BE]. */
	uint8_t req[1 + sizeof RATEP_DSTAR];
	req[0] = FLD_RATEP;
	memcpy(req + 1, RATEP_DSTAR, sizeof RATEP_DSTAR);
	if (write_packet(a, PKT_CONTROL, req, sizeof req) < 0)
		return -1;

	uint8_t type;
	uint8_t resp[MAX_PAYLOAD];
	size_t len;
	int r = read_packet(a, &type, resp, sizeof resp, &len);
	if (r)
		return r;
	/* RATEP ack is [0x0a][status]; status 0 = OK. */
	int off = field_at(resp, len, FLD_RATEP);
	if (type != PKT_CONTROL || off < 0 || (size_t)off >= len || resp[off] != 0x00)
		return -1;

	/* Pin the encoder mode word deterministically: the DVstick's NS/CP/TD strap
	 * pins have no internal pulls, so the post-reset value is board-dependent.
	 * Bit 12 (TD_ENABLE) is the documented reset default; bit 6 = NS_ENABLE.
	 * DTX, companding and tone-send are held off — they are the only bits that
	 * would alter the on-air bitstream, and native D-STAR uses none of them. */
	uint16_t ecmode = noise_suppress ? 0x1040 : 0x1000;
	uint8_t ec[3] = { FLD_ECMODE, (uint8_t)(ecmode >> 8), (uint8_t)(ecmode & 0xFF) };
	if (write_packet(a, PKT_CONTROL, ec, sizeof ec) < 0)
		return -1;
	r = read_packet(a, &type, resp, sizeof resp, &len);
	if (r)
		return r;
	if (type != PKT_CONTROL || field_at(resp, len, FLD_ECMODE) < 0)
		return -1;

	return 0;
}

/* ---- public: voice --------------------------------------------------- */

int ambe_encode(ambe_t *a, const int16_t *pcm, uint8_t *out, size_t out_cap)
{
	/* SPEECH request: [0x00][nsamples][int16 BE * nsamples] */
	uint8_t req[2 + 2 * AMBE_PCM_SAMPLES];
	size_t n = 0;
	req[n++] = FLD_SPCHD;
	req[n++] = AMBE_PCM_SAMPLES;
	for (int i = 0; i < AMBE_PCM_SAMPLES; i++) {
		uint16_t s = (uint16_t)pcm[i];
		req[n++] = (uint8_t)(s >> 8); /* big-endian sample */
		req[n++] = (uint8_t)(s & 0xff);
	}
	if (write_packet(a, PKT_SPEECH, req, n) < 0)
		return -1;

	uint8_t type;
	uint8_t pl[MAX_PAYLOAD];
	size_t len;
	int r = read_packet(a, &type, pl, sizeof pl, &len);
	if (r)
		return r;
	if (type != PKT_CHANNEL)
		return -1;

	int off = field_at(pl, len, FLD_CHAND);
	if (off < 0 || (size_t)off >= len)
		return -1;
	uint8_t bits = pl[off];
	size_t bytes = (size_t)(bits + 7) / 8;
	if ((size_t)off + 1 + bytes > len || bytes > out_cap)
		return -1;
	memcpy(out, &pl[off + 1], bytes);
	return (int)bytes;
}

int ambe_decode(ambe_t *a, const uint8_t *in, size_t in_len, int16_t *pcm)
{
	if (in_len > 32)
		return -1;
	/* CHANNEL request: [0x01][nbits][bytes...] */
	uint8_t req[2 + 32];
	size_t n = 0;
	req[n++] = FLD_CHAND;
	req[n++] = (uint8_t)(in_len * 8);
	memcpy(&req[n], in, in_len);
	n += in_len;
	if (write_packet(a, PKT_CHANNEL, req, n) < 0)
		return -1;

	uint8_t type;
	uint8_t pl[MAX_PAYLOAD];
	size_t len;
	int r = read_packet(a, &type, pl, sizeof pl, &len);
	if (r)
		return r;
	if (type != PKT_SPEECH)
		return -1;

	int off = field_at(pl, len, FLD_SPCHD);
	if (off < 0 || (size_t)off >= len)
		return -1;
	uint8_t nsamp = pl[off];
	if (nsamp > AMBE_PCM_SAMPLES)
		nsamp = AMBE_PCM_SAMPLES;
	if ((size_t)off + 1 + (size_t)nsamp * 2 > len)
		return -1;
	const uint8_t *d = &pl[off + 1];
	for (int i = 0; i < nsamp; i++) {
		uint16_t s = (uint16_t)(d[2 * i] << 8) | d[2 * i + 1]; /* big-endian */
		pcm[i] = (int16_t)s;
	}
	return nsamp;
}
