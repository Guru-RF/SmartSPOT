/*
 * homebrew.c — BrandMeister Homebrew/MMDVM DMR protocol client.
 *
 * Wire format (big-endian; only DMRD is binary, the rest are ASCII tag + id):
 *   login:  C->M RPTL+id(4)
 *           M->C RPTACK+salt(4)            (or MSTNAK+id)
 *           C->M RPTK+id(4)+sha256(salt|pass)(32)
 *           M->C RPTACK+id                 (or MSTNAK+id)
 *           C->M RPTC+<302-byte config>
 *           M->C RPTACK+id
 *   keep:   C->M RPTPING+id(4)  ;  M->C MSTPONG+id(4)
 *   close:  C->M RPTCL+id(4)
 *   voice:  DMRD frame, 53/55 bytes
 */
#include "homebrew.h"

#include <errno.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/select.h>
#include <sys/socket.h>

#include <openssl/evp.h>

struct hb {
	int               fd;
	hb_config_t       cfg;
	struct addrinfo  *master; /* resolved master address */
};

/* ---- low-level UDP ---------------------------------------------------- */

static int udp_send(hb_t *h, const void *buf, size_t len)
{
	ssize_t n = sendto(h->fd, buf, len, 0, h->master->ai_addr, h->master->ai_addrlen);
	return (n == (ssize_t)len) ? 0 : -1;
}

/* Receive one datagram, up to timeout_ms. Returns length, 0 on timeout, <0 err. */
static int udp_recv(hb_t *h, void *buf, size_t cap, int timeout_ms)
{
	fd_set set;
	FD_ZERO(&set);
	FD_SET(h->fd, &set);
	struct timeval tv = {.tv_sec = timeout_ms / 1000,
			     .tv_usec = (timeout_ms % 1000) * 1000};
	int r = select(h->fd + 1, &set, NULL, NULL, &tv);
	if (r < 0)
		return (errno == EINTR) ? 0 : -1;
	if (r == 0)
		return 0;
	ssize_t n = recv(h->fd, buf, cap, 0);
	return (n < 0) ? -1 : (int)n;
}

/* big-endian uint32 into buf */
static void put_be32(uint8_t *b, uint32_t v)
{
	b[0] = v >> 24;
	b[1] = v >> 16;
	b[2] = v >> 8;
	b[3] = v;
}

static uint32_t get_be24(const uint8_t *b)
{
	return ((uint32_t)b[0] << 16) | ((uint32_t)b[1] << 8) | b[2];
}

/* ---- config file ----------------------------------------------------- */

static void trim(char *s)
{
	char *p = s;
	while (*p == ' ' || *p == '\t')
		p++;
	if (p != s)
		memmove(s, p, strlen(p) + 1);
	size_t n = strlen(s);
	while (n && (s[n - 1] == ' ' || s[n - 1] == '\t' || s[n - 1] == '\r' ||
		     s[n - 1] == '\n'))
		s[--n] = '\0';
}

int hb_load_config(const char *path, hb_config_t *c)
{
	FILE *f = fopen(path, "r");
	if (!f) {
		fprintf(stderr, "hb: cannot open config %s\n", path);
		return -1;
	}
	c->master_port = 62031;
	c->slots = 4;
	c->color_code = 1;
	/* BrandMeister rejects unrecognized clients; identify as an MMDVM client. */
	snprintf(c->software_id, sizeof c->software_id, "%s", "20210101");
	snprintf(c->package_id, sizeof c->package_id, "%s", "MMDVM_MMDVM_HS_Hat");

	char line[256];
	while (fgets(line, sizeof line, f)) {
		char *hash = strchr(line, '#');
		if (hash)
			*hash = '\0';
		char *eq = strchr(line, '=');
		if (!eq)
			continue;
		*eq = '\0';
		char *key = line, *val = eq + 1; /* parse in place (no fixed copies) */
		trim(key);
		trim(val);
		if (!*key)
			continue;

		if (!strcmp(key, "callsign"))         snprintf(c->callsign, sizeof c->callsign, "%s", val);
		else if (!strcmp(key, "dmr_id"))      c->id = (uint32_t)strtoul(val, NULL, 10);
		else if (!strcmp(key, "passphrase"))  snprintf(c->passphrase, sizeof c->passphrase, "%s", val);
		else if (!strcmp(key, "master_host")) snprintf(c->master_host, sizeof c->master_host, "%s", val);
		else if (!strcmp(key, "master_port")) c->master_port = atoi(val);
		else if (!strcmp(key, "rx_freq"))     snprintf(c->rx_freq, sizeof c->rx_freq, "%s", val);
		else if (!strcmp(key, "tx_freq"))     snprintf(c->tx_freq, sizeof c->tx_freq, "%s", val);
		else if (!strcmp(key, "power"))       c->power = atoi(val);
		else if (!strcmp(key, "color_code"))  c->color_code = atoi(val);
		else if (!strcmp(key, "latitude"))    snprintf(c->latitude, sizeof c->latitude, "%s", val);
		else if (!strcmp(key, "longitude"))   snprintf(c->longitude, sizeof c->longitude, "%s", val);
		else if (!strcmp(key, "height"))      c->height = atoi(val);
		else if (!strcmp(key, "location"))    snprintf(c->location, sizeof c->location, "%s", val);
		else if (!strcmp(key, "description")) snprintf(c->description, sizeof c->description, "%s", val);
		else if (!strcmp(key, "url"))         snprintf(c->url, sizeof c->url, "%s", val);
		else if (!strcmp(key, "slots"))       c->slots = atoi(val);
		else if (!strcmp(key, "software_id")) snprintf(c->software_id, sizeof c->software_id, "%s", val);
		else if (!strcmp(key, "package_id"))  snprintf(c->package_id, sizeof c->package_id, "%s", val);
	}
	fclose(f);

	if (!c->id || !c->passphrase[0] || !c->master_host[0]) {
		fprintf(stderr, "hb: config needs dmr_id, passphrase, master_host\n");
		return -1;
	}
	return 0;
}

/* ---- open / close ---------------------------------------------------- */

hb_t *hb_open(const hb_config_t *cfg)
{
	hb_t *h = calloc(1, sizeof(*h));
	if (!h)
		return NULL;
	h->cfg = *cfg;
	h->fd = -1;

	char port[8];
	snprintf(port, sizeof port, "%d", cfg->master_port);
	struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_DGRAM};
	int rc = getaddrinfo(cfg->master_host, port, &hints, &h->master);
	if (rc != 0) {
		fprintf(stderr, "hb: resolve %s: %s\n", cfg->master_host, gai_strerror(rc));
		free(h);
		return NULL;
	}

	h->fd = socket(h->master->ai_family, h->master->ai_socktype, 0);
	if (h->fd < 0) {
		fprintf(stderr, "hb: socket: %s\n", strerror(errno));
		freeaddrinfo(h->master);
		free(h);
		return NULL;
	}
	return h;
}

void hb_close(hb_t *h)
{
	if (!h)
		return;
	if (h->fd >= 0)
		close(h->fd);
	if (h->master)
		freeaddrinfo(h->master);
	free(h);
}

/* ---- login ----------------------------------------------------------- */

/* Send a tagged command: tag + id(4). */
static int send_cmd_id(hb_t *h, const char *tag)
{
	uint8_t pkt[16];
	size_t n = strlen(tag);
	memcpy(pkt, tag, n);
	put_be32(pkt + n, h->cfg.id);
	return udp_send(h, pkt, n + 4);
}

/* Build the 302-byte RPTC config record (DMRGateway/MMDVM layout, the de-facto
 * BrandMeister format): "RPTC" | id(4 binary) | Callsign(8) | RXFreq(9) |
 * TXFreq(9) | Power(2) | ColorCode(2) | Lat(8) | Lon(9) | Height(3) |
 * Location(20) | Description(19) | slots(1) | URL(124) | Version(40) | Soft(40). */
static size_t build_config(hb_t *h, uint8_t *out)
{
	const hb_config_t *c = &h->cfg;

	memcpy(out, "RPTC", 4);
	put_be32(out + 4, c->id);

	int len = sprintf((char *)out + 8,
		"%-8.8s%9.9s%9.9s%02d%02d%+08.4f%+09.4f%03d%-20.20s%-19.19s%c%-124.124s%-40.40s%-40.40s",
		c->callsign, c->rx_freq, c->tx_freq, c->power % 100, c->color_code % 100,
		atof(c->latitude), atof(c->longitude), c->height % 1000,
		c->location, c->description, (char)('0' + (c->slots % 10)), c->url,
		c->software_id, c->package_id);

	size_t total = 8 + (size_t)len;
	if (getenv("HB_DEBUG"))
		fprintf(stderr, "hb: RPTC %zu bytes: callsign=|%-8.8s| pkg=|%s|\n",
			total, c->callsign, c->package_id);
	return total; /* == 302 */
}

/* Wait for an RPTACK (returns its salt bytes if want_salt). */
static int expect_ack(hb_t *h, uint8_t *salt_out, int want_salt)
{
	uint8_t buf[128];
	int n = udp_recv(h, buf, sizeof buf, 3000);
	if (n <= 0) {
		fprintf(stderr, "hb: (no reply within 3s)\n");
		return -1;
	}
	if (getenv("HB_DEBUG")) {
		fprintf(stderr, "hb: <- %d bytes: ", n);
		for (int i = 0; i < n && i < 24; i++)
			fprintf(stderr, "%02x ", buf[i]);
		fprintf(stderr, "| %.*s\n", n < 12 ? n : 12, buf);
	}
	if (n >= 6 && memcmp(buf, "MSTNAK", 6) == 0)
		return -2; /* rejected */
	if (n >= 6 && memcmp(buf, "RPTACK", 6) == 0) {
		if (want_salt) {
			if (n < 10)
				return -1;
			memcpy(salt_out, buf + 6, 4);
		}
		return 0;
	}
	return -1;
}

int hb_login(hb_t *h)
{
	/* 1. RPTL + id */
	if (send_cmd_id(h, "RPTL") < 0)
		return -1;

	/* 2. RPTACK + salt */
	uint8_t salt[4];
	int r = expect_ack(h, salt, 1);
	if (r < 0) {
		fprintf(stderr, "hb: login: no/!ACK to RPTL (%s)\n",
			r == -2 ? "MSTNAK — bad ID?" : "timeout");
		return -1;
	}

	/* 3. RPTK + id + SHA256(salt || passphrase) */
	uint8_t hashbuf[4 + 64];
	memcpy(hashbuf, salt, 4);
	size_t plen = strlen(h->cfg.passphrase);
	memcpy(hashbuf + 4, h->cfg.passphrase, plen);
	uint8_t md[EVP_MAX_MD_SIZE];
	unsigned int mdlen = 0;
	EVP_Digest(hashbuf, 4 + plen, md, &mdlen, EVP_sha256(), NULL);

	uint8_t key[4 + 4 + 32];
	memcpy(key, "RPTK", 4);
	put_be32(key + 4, h->cfg.id);
	memcpy(key + 8, md, 32);
	if (udp_send(h, key, sizeof key) < 0)
		return -1;

	/* 4. RPTACK (auth ok) */
	if (expect_ack(h, NULL, 0) != 0) {
		fprintf(stderr, "hb: login: auth rejected (wrong passphrase?)\n");
		return -1;
	}

	/* 5. RPTC config */
	uint8_t cfgbuf[320];
	size_t clen = build_config(h, cfgbuf);
	if (udp_send(h, cfgbuf, clen) < 0)
		return -1;

	/* 6. RPTACK (config accepted) */
	if (expect_ack(h, NULL, 0) != 0) {
		fprintf(stderr, "hb: login: config rejected\n");
		return -1;
	}
	return 0;
}

int hb_set_options(hb_t *h, const char *options)
{
	uint8_t pkt[8 + 256];
	memcpy(pkt, "RPTO", 4);
	put_be32(pkt + 4, h->cfg.id);
	size_t n = strlen(options);
	if (n > 256)
		n = 256;
	memcpy(pkt + 8, options, n);
	return udp_send(h, pkt, 8 + n);
}

int hb_ping(hb_t *h)
{
	return send_cmd_id(h, "RPTPING");
}

int hb_disconnect(hb_t *h)
{
	return send_cmd_id(h, "RPTCL");
}

/* ---- receive / send -------------------------------------------------- */

hb_event_t hb_recv(hb_t *h, int timeout_ms, uint8_t *dmrd, size_t cap, size_t *dmrd_len)
{
	uint8_t buf[256];
	int n = udp_recv(h, buf, sizeof buf, timeout_ms);
	if (n < 0)
		return HB_ERR;
	if (n == 0)
		return HB_NONE;

	if (n >= 4 && memcmp(buf, "DMRD", 4) == 0) {
		size_t len = (size_t)n;
		if (len > cap)
			len = cap;
		memcpy(dmrd, buf, len);
		if (dmrd_len)
			*dmrd_len = len;
		return HB_DMRD;
	}
	if (n >= 7 && memcmp(buf, "MSTPONG", 7) == 0)
		return HB_PONG;
	if (n >= 6 && memcmp(buf, "MSTNAK", 6) == 0)
		return HB_NAK;
	if (n >= 5 && memcmp(buf, "MSTCL", 5) == 0)
		return HB_CLOSE;
	if (n >= 6 && memcmp(buf, "RPTACK", 6) == 0)
		return HB_ACK;
	return HB_OTHER;
}

int hb_send_dmrd(hb_t *h, const uint8_t *frame, size_t len)
{
	return udp_send(h, frame, len);
}

int hb_send_voice(hb_t *h, uint8_t seq, uint32_t src, uint32_t dst, int slot,
		  int priv, int frame_type, int dtype_vseq, uint32_t stream_id,
		  const uint8_t *burst33)
{
	uint8_t pkt[HB_DMRD_LEN];
	memset(pkt, 0, sizeof pkt);
	memcpy(pkt, "DMRD", 4);
	pkt[4] = seq;
	pkt[5] = (src >> 16) & 0xFF;
	pkt[6] = (src >> 8) & 0xFF;
	pkt[7] = src & 0xFF;
	pkt[8] = (dst >> 16) & 0xFF;
	pkt[9] = (dst >> 8) & 0xFF;
	pkt[10] = dst & 0xFF;
	put_be32(pkt + 11, h->cfg.id);

	uint8_t bits = 0;
	if (slot == 2)
		bits |= 0x80;          /* slot 2 */
	if (priv)
		bits |= 0x40;          /* private (unit) call */
	if (frame_type == 1)
		bits |= 0x10;          /* voice sync */
	else if (frame_type == 2)
		bits |= 0x20;          /* data sync */
	bits |= (uint8_t)(dtype_vseq & 0x0F);
	pkt[15] = bits;

	put_be32(pkt + 16, stream_id);
	memcpy(pkt + 20, burst33, 33);
	return udp_send(h, pkt, HB_DMRD_LEN);
}

/* ---- DMRD field accessors -------------------------------------------- */

uint32_t hb_dmrd_src(const uint8_t *f)        { return get_be24(f + 5); }
uint32_t hb_dmrd_dst(const uint8_t *f)        { return get_be24(f + 8); }
int      hb_dmrd_slot(const uint8_t *f)       { return (f[15] & 0x80) ? 2 : 1; }
int      hb_dmrd_frame_type(const uint8_t *f) { return (f[15] & 0x30) >> 4; }
