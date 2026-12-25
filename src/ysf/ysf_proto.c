/*
 * ysf_proto.c — YSFReflector protocol client (see ysf_proto.h).
 *
 * Packet sizes (verified against MMDVMHost YSFNetwork.cpp + a live poll against
 * europelink.pa7lim.nl): 14 YSFP/YSFU, 155 YSFD. Mirrors dcs.c (D-STAR DCS).
 * The svxbridge config loader is dropped — the worker fills ysf_proto_config_t.
 */
#include "ysf_proto.h"
#include "../log.h"

#include <ctype.h>
#include <errno.h>
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/select.h>
#include <sys/socket.h>

struct ysf_proto {
    int              fd;
    ysf_proto_config_t cfg;
    struct addrinfo *refl;     /* resolved reflector address */
    uint8_t          txcount;  /* running 7-bit YSFD frame counter (byte [34]) */
};

/* ---- low-level UDP (mirrors dcs.c) ----------------------------------- */

static int udp_send(ysf_proto_t *h, const void *buf, size_t len)
{
    ssize_t n = sendto(h->fd, buf, len, 0, h->refl->ai_addr, h->refl->ai_addrlen);
    return (n == (ssize_t)len) ? 0 : -1;
}

static int udp_recv(ysf_proto_t *h, void *buf, size_t cap, int timeout_ms)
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

/* YSF callsign field: EXACTLY 10 bytes, ASCII upper, SPACE-padded (never NUL). */
static void put_call10(uint8_t *dst, const char *base)
{
    memset(dst, ' ', YSF_CALL_LEN);
    for (int i = 0; base && base[i] && i < YSF_CALL_LEN; i++)
        dst[i] = (uint8_t)toupper((unsigned char)base[i]);
}

/* ---- open / close ---------------------------------------------------- */

ysf_proto_t *ysf_proto_open(const ysf_proto_config_t *cfg)
{
    ysf_proto_t *h = calloc(1, sizeof *h);
    if (!h)
        return NULL;
    h->cfg = *cfg;
    h->fd = -1;

    char port[8];
    snprintf(port, sizeof port, "%d", cfg->port ? cfg->port : YSF_PORT);
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_DGRAM };
    int rc = getaddrinfo(cfg->host, port, &hints, &h->refl);
    if (rc != 0) {
        log_error("ysf: resolve %s: %s", cfg->host, gai_strerror(rc));
        free(h);
        return NULL;
    }
    h->fd = socket(h->refl->ai_family, h->refl->ai_socktype, 0);
    if (h->fd < 0) {
        log_error("ysf: socket: %s", strerror(errno));
        freeaddrinfo(h->refl);
        free(h);
        return NULL;
    }
    return h;
}

void ysf_proto_close(ysf_proto_t *h)
{
    if (!h)
        return;
    if (h->fd >= 0)
        close(h->fd);
    if (h->refl)
        freeaddrinfo(h->refl);
    free(h);
}

/* ---- link / poll / unlink -------------------------------------------- */

/* 14-byte "YSF<x>" + 10-byte callsign. */
static int send_tagged(ysf_proto_t *h, char x)
{
    uint8_t pkt[14];
    pkt[0] = 'Y'; pkt[1] = 'S'; pkt[2] = 'F'; pkt[3] = (uint8_t)x;
    put_call10(pkt + 4, h->cfg.callsign);
    return udp_send(h, pkt, sizeof pkt);
}

int ysf_proto_poll(ysf_proto_t *h) { return send_tagged(h, 'P'); }

int ysf_proto_link(ysf_proto_t *h)
{
    if (send_tagged(h, 'P') < 0)
        return -1;
    /* Wait for the reflector's YSFP echo (it returns "YSFP" + its name). */
    for (int tries = 0; tries < 6; tries++) {
        uint8_t buf[256];
        int n = udp_recv(h, buf, sizeof buf, 1000);
        if (n <= 0)
            continue;
        if (n >= 4 && memcmp(buf, "YSFP", 4) == 0)
            return 0;
        /* ignore stray data/status while waiting */
    }
    log_warn("ysf: no YSFP echo from %s within timeout", h->cfg.host);
    return -1;
}

int ysf_proto_unlink(ysf_proto_t *h)
{
    int rc = 0;
    for (int i = 0; i < 3; i++)
        rc |= send_tagged(h, 'U');
    return rc;
}

/* 50-byte "YSFO" + 10-byte callsign + 36-byte option string (space-padded).
 * Mirrors YSFGateway CYSFNetwork::setOptions. The option string is the DG-ID
 * text that selects the relayed room on a pYSFReflector. */
int ysf_proto_set_options(ysf_proto_t *h, const char *opts)
{
    if (!h)
        return -1;
    uint8_t pkt[50];
    memset(pkt, ' ', sizeof pkt);
    pkt[0] = 'Y'; pkt[1] = 'S'; pkt[2] = 'F'; pkt[3] = 'O';
    put_call10(pkt + 4, h->cfg.callsign);
    for (int i = 0; opts && opts[i] && i < (int)(sizeof pkt) - 14; i++)
        pkt[14 + i] = (uint8_t)opts[i];
    return udp_send(h, pkt, sizeof pkt);
}

/* ---- receive --------------------------------------------------------- */

ysf_proto_event_t ysf_proto_recv(ysf_proto_t *h, int timeout_ms,
                                 uint8_t *frame, size_t cap, size_t *flen)
{
    uint8_t buf[256];
    int n = udp_recv(h, buf, sizeof buf, timeout_ms);
    if (n < 0)
        return YSF_ERR;
    if (n == 0)
        return YSF_NONE;

    if (n >= YSF_FRAME_LEN && memcmp(buf, "YSFD", 4) == 0) {
        size_t len = (size_t)n;
        if (len > cap)
            len = cap;
        memcpy(frame, buf, len);
        if (flen)
            *flen = len;
        return YSF_DATA;
    }
    if (n >= 4 && memcmp(buf, "YSFP", 4) == 0)
        return YSF_POLL;
    return YSF_OTHER;       /* YSFS status, YSFO options, etc. — ignored */
}

/* ---- transmit DV (stage 3 fills the C4FM; this builds the YSFD wrapper) */

int ysf_proto_send_dv(ysf_proto_t *h, const uint8_t c4fm[YSF_C4FM_LEN],
                      const char *src_call, const char *dst_call, int last)
{
    uint8_t pkt[YSF_FRAME_LEN];
    memset(pkt, 0, sizeof pkt);
    pkt[0] = 'Y'; pkt[1] = 'S'; pkt[2] = 'F'; pkt[3] = 'D';
    put_call10(pkt + 4,  h->cfg.callsign);                 /* gateway/stream tag */
    put_call10(pkt + 14, src_call ? src_call : h->cfg.callsign);
    put_call10(pkt + 24, (dst_call && dst_call[0]) ? dst_call : "ALL");
    pkt[34] = (uint8_t)((last ? 0x01 : 0x00) | ((h->txcount & 0x7F) << 1));
    memcpy(pkt + 35, c4fm, YSF_C4FM_LEN);
    h->txcount = (uint8_t)((h->txcount + 1) & 0x7F);
    return udp_send(h, pkt, sizeof pkt);
}

/* ---- frame accessors ------------------------------------------------- */

const uint8_t *ysf_frame_tag(const uint8_t *f)    { return f + 4; }
int            ysf_frame_is_last(const uint8_t *f){ return f[34] & 0x01; }
int            ysf_frame_count(const uint8_t *f)  { return (f[34] >> 1) & 0x7F; }
const uint8_t *ysf_frame_c4fm(const uint8_t *f)   { return f + 35; }

void ysf_frame_src(const uint8_t *f, char out[11])
{
    memcpy(out, f + 14, YSF_CALL_LEN);
    out[YSF_CALL_LEN] = '\0';
    for (int i = YSF_CALL_LEN - 1; i >= 0 && (out[i] == ' ' || out[i] == '\0'); i--)
        out[i] = '\0';
}
