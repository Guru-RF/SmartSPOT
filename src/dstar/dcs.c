/*
 * dcs.c — D-STAR "DCS" reflector protocol client (see dcs.h).
 *
 * Packet sizes (verified against xlxd cdcsprotocol.cpp + ircDDBGateway):
 *   519  link request      11   short unlink form
 *   19   unlink            14   ACK/NAK reply ([10..12] = "ACK"/"NAK")
 *   17   keepalive (out)   22   keepalive (in)
 *   100  voice/data frame ("0001" magic)
 *
 * Ported from SvxLink-Bridge dstar/src/dstar/dcs.c. The svxbridge.conf loader is
 * dropped (SmartSPOT fills dcs_config_t directly); operational diagnostics
 * go through log.h instead of stderr (the DCS_DEBUG hexdump is kept verbatim).
 */
#include "dcs.h"
#include "../log.h"

#include <errno.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/select.h>
#include <sys/socket.h>

struct dcs {
	int              fd;
	dcs_config_t     cfg;
	struct addrinfo *refl;     /* resolved reflector address */
	uint32_t         pkt_seq;  /* 24-bit running counter, frame bytes [58..60] */
};

/* ---- low-level UDP (mirrors bm/homebrew.c) --------------------------- */

static int udp_send(dcs_t *h, const void *buf, size_t len)
{
	ssize_t n = sendto(h->fd, buf, len, 0, h->refl->ai_addr, h->refl->ai_addrlen);
	return (n == (ssize_t)len) ? 0 : -1;
}

static int udp_recv(dcs_t *h, void *buf, size_t cap, int timeout_ms)
{
	fd_set set;
	FD_ZERO(&set);
	FD_SET(h->fd, &set);
	struct timeval tv = { .tv_sec = timeout_ms / 1000,
			      .tv_usec = (timeout_ms % 1000) * 1000 };
	int r = select(h->fd + 1, &set, NULL, NULL, &tv);
	if (r < 0)
		return (errno == EINTR) ? 0 : -1;
	if (r == 0)
		return 0;
	ssize_t n = recv(h->fd, buf, cap, 0);
	return (n < 0) ? -1 : (int)n;
}

/* ---- open / close ---------------------------------------------------- */

dcs_t *dcs_open(const dcs_config_t *cfg)
{
	dcs_t *h = calloc(1, sizeof *h);
	if (!h)
		return NULL;
	h->cfg = *cfg;
	h->fd = -1;

	char port[8];
	snprintf(port, sizeof port, "%d", cfg->port ? cfg->port : DCS_PORT);
	struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_DGRAM };
	int rc = getaddrinfo(cfg->host, port, &hints, &h->refl);
	if (rc != 0) {
		log_error("dcs: resolve %s: %s", cfg->host, gai_strerror(rc));
		free(h);
		return NULL;
	}
	h->fd = socket(h->refl->ai_family, h->refl->ai_socktype, 0);
	if (h->fd < 0) {
		log_error("dcs: socket: %s", strerror(errno));
		freeaddrinfo(h->refl);
		free(h);
		return NULL;
	}
	return h;
}

void dcs_close(dcs_t *h)
{
	if (!h)
		return;
	if (h->fd >= 0)
		close(h->fd);
	if (h->refl)
		freeaddrinfo(h->refl);
	free(h);
}

/* ---- helpers --------------------------------------------------------- */

/* Decode + hexdump a 100-byte DV frame when DCS_DEBUG is set. Lets us compare a
 * known-good inbound frame (the reflector relays to us = valid) against the
 * frames we generate, to spot a bad header field the reflector rejects. */
static void dump_dv(const char *dir, const uint8_t *f)
{
	if (!getenv("DCS_DEBUG"))
		return;
	char rpt2[9], rpt1[9], ur[9], my1[9], my2[5];
	memcpy(rpt2, f + 7, 8);  rpt2[8] = 0;
	memcpy(rpt1, f + 15, 8); rpt1[8] = 0;
	memcpy(ur,   f + 23, 8); ur[8]  = 0;
	memcpy(my1,  f + 31, 8); my1[8] = 0;
	memcpy(my2,  f + 39, 4); my2[4] = 0;
	fprintf(stderr,
		"[DCS %s] flags=%02x %02x %02x  RPT2='%s' RPT1='%s' UR='%s' MY='%s'/'%s'  "
		"sid=%02x%02x seq=%02x\n  hex:",
		dir, f[4], f[5], f[6], rpt2, rpt1, ur, my1, my2, f[44], f[43], f[45]);
	for (int i = 0; i < 64; i++)
		fprintf(stderr, " %02x", f[i]);
	fprintf(stderr, "\n");
}

/* Write `base` (space-padded) into 8 bytes, module letter at index 7 if given. */
static void put_callsign(uint8_t *dst, const char *base, char module)
{
	memset(dst, ' ', 8);
	for (size_t i = 0; base[i] && i < 7; i++)
		dst[i] = (uint8_t)base[i];
	if (module)
		dst[7] = (uint8_t)module;
}

/* ---- link / unlink / poll -------------------------------------------- */

int dcs_link(dcs_t *h)
{
	uint8_t pkt[519];
	memset(pkt, 0, sizeof pkt);
	put_callsign(pkt, h->cfg.local_call, 0); /* [0..7] base, space at [7] */
	pkt[8] = (uint8_t)h->cfg.local_module;   /* [8] local module          */
	pkt[9] = (uint8_t)h->cfg.refl_module;    /* [9] target module         */
	pkt[10] = 0x00;
	put_callsign(pkt + 11, h->cfg.refl_call, 0); /* [11..18] reflector callsign */
	if (udp_send(h, pkt, sizeof pkt) < 0)
		return -1;

	/* Wait for the 14-byte ACK/NAK (retry the read a few times). */
	for (int tries = 0; tries < 6; tries++) {
		uint8_t buf[128];
		int n = udp_recv(h, buf, sizeof buf, 1000);
		if (n <= 0)
			continue;
		if (n == 14 && buf[10] == 'A' && buf[11] == 'C' && buf[12] == 'K')
			return 0;
		if (n == 14 && buf[10] == 'N' && buf[11] == 'A' && buf[12] == 'K') {
			log_warn("dcs: link refused (NAK) by %s %c",
				 h->cfg.refl_call, h->cfg.refl_module);
			return -1;
		}
		/* ignore stray polls/data while waiting */
	}
	log_warn("dcs: no ACK from %s %c within timeout",
		 h->cfg.refl_call, h->cfg.refl_module);
	return -1;
}

int dcs_unlink(dcs_t *h)
{
	/* Same shape as the link request, but byte [9] = space marks unlink. */
	uint8_t pkt[19];
	memset(pkt, 0, sizeof pkt);
	put_callsign(pkt, h->cfg.local_call, 0); /* [0..7] base, space at [7] */
	pkt[8] = (uint8_t)h->cfg.local_module;   /* [8] local module          */
	pkt[9] = 0x20;                           /* [9] space marks unlink     */
	pkt[10] = 0x00;
	put_callsign(pkt + 11, h->cfg.refl_call, 0); /* [11..18] reflector callsign */
	return udp_send(h, pkt, sizeof pkt);
}

int dcs_poll(dcs_t *h)
{
	uint8_t pkt[17];
	memset(pkt, ' ', sizeof pkt);
	put_callsign(pkt, h->cfg.local_call, h->cfg.local_module); /* [0..7] */
	pkt[8] = 0x00;
	put_callsign(pkt + 9, h->cfg.refl_call, h->cfg.refl_module); /* [9..16] */
	return udp_send(h, pkt, sizeof pkt);
}

/* ---- receive --------------------------------------------------------- */

dcs_event_t dcs_recv(dcs_t *h, int timeout_ms, uint8_t *frame, size_t cap, size_t *flen)
{
	uint8_t buf[256];
	int n = udp_recv(h, buf, sizeof buf, timeout_ms);
	if (n < 0)
		return DCS_ERR;
	if (n == 0)
		return DCS_NONE;

	if (n >= DCS_FRAME_LEN && memcmp(buf, "0001", 4) == 0) {
		size_t len = (size_t)n;
		if (len > cap)
			len = cap;
		memcpy(frame, buf, len);
		if (flen)
			*flen = len;
		if ((buf[45] & 0x3F) == 0) /* dump once per 21-frame cycle */
			dump_dv("RX", buf);
		return DCS_DATA;
	}
	if (n == 14) {
		if (buf[10] == 'A' && buf[11] == 'C' && buf[12] == 'K')
			return DCS_ACK;
		if (buf[10] == 'N' && buf[11] == 'A' && buf[12] == 'K')
			return DCS_NAK;
	}
	if (n == 15 || n == 17 || n == 22)
		return DCS_POLL;
	return DCS_OTHER;
}

/* ---- transmit DV ----------------------------------------------------- */

int dcs_send_dv(dcs_t *h, const uint8_t header41[DSTAR_HEADER_BYTES],
		uint16_t stream_id, int seq, int last,
		const uint8_t ambe9[DSTAR_AMBE_BYTES],
		const uint8_t slow3[DSTAR_DVDATA_BYTES])
{
	uint8_t pkt[DCS_FRAME_LEN];
	memset(pkt, 0, sizeof pkt);
	pkt[0] = '0'; pkt[1] = '0'; pkt[2] = '0'; pkt[3] = '1';

	/* RF header: flags + 5 callsigns = header bytes [0..38] -> frame [4..42]. */
	memcpy(pkt + 4, header41, 39);

	pkt[43] = (uint8_t)(stream_id & 0xFF); /* little-endian id */
	pkt[44] = (uint8_t)(stream_id >> 8);
	pkt[45] = (uint8_t)(seq % DSTAR_FRAMES_PER_CYCLE);
	if (last)
		pkt[45] |= 0x40;

	memcpy(pkt + 46, ambe9, DSTAR_AMBE_BYTES);          /* [46..54] */
	if (last)
		memcpy(pkt + 55, DSTAR_END_SLOWDATA, DSTAR_DVDATA_BYTES);
	else
		memcpy(pkt + 55, slow3, DSTAR_DVDATA_BYTES);    /* [55..57] */

	pkt[58] = (uint8_t)(h->pkt_seq & 0xFF);             /* 24-bit LE counter */
	pkt[59] = (uint8_t)((h->pkt_seq >> 8) & 0xFF);
	pkt[60] = (uint8_t)((h->pkt_seq >> 16) & 0xFF);
	h->pkt_seq = (h->pkt_seq + 1) & 0xFFFFFF;
	pkt[61] = 0x01;
	pkt[62] = 0x00;
	pkt[63] = 0x21;
	/* [64..99] left zero */

	if (seq == 0) /* first frame of this transmission */
		dump_dv("TX", pkt);
	return udp_send(h, pkt, sizeof pkt);
}

/* ---- frame accessors ------------------------------------------------- */

uint16_t dcs_frame_streamid(const uint8_t *f)
{
	return (uint16_t)(f[43] | ((uint16_t)f[44] << 8));
}

int dcs_frame_seq(const uint8_t *f)        { return f[45] & 0x3F; }
int dcs_frame_is_last(const uint8_t *f)    { return (f[45] & 0x40) != 0; }
const uint8_t *dcs_frame_ambe(const uint8_t *f) { return f + 46; }

void dcs_frame_mycall(const uint8_t *f, char out[9])
{
	memcpy(out, f + 31, 8); /* MY1 */
	out[8] = '\0';
	for (int i = 7; i >= 0 && (out[i] == ' ' || out[i] == '\0'); i--)
		out[i] = '\0';
}
