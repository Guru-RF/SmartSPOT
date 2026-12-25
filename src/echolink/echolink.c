/*
 * echolink.c — EchoLink client (see echolink.h, docs/echolink-protocol.md).
 *
 * One worker thread doing three things:
 *   1. keeps this hotspot LOGGED IN to the EchoLink directory (TCP 5200: send the
 *      'l' ONLINE login, re-send every 5 min as the keep-alive),
 *   2. resolves a selected node number -> peer IP via the directory station list,
 *   3. holds at most one QSO to that peer: RTCP SDES handshake on UDP 5199
 *      (control: SDES connect/keepalive, BYE teardown) and a bidirectional audio
 *      bridge on UDP 5198 — engine Opus@16k <-> 8k PCM <-> GSM 06.10 voice.
 *
 * echolink_connected() reports a real QSO (qso_up), so the engine only relays
 * audio when a node connection is actually established.
 *
 * The two local UDP sockets bind FIXED ports (5198 audio / 5199 control) so the
 * external NAT mapping is stable + forwardable; bind failure is non-fatal
 * (outbound still works). Demux is by source IP (the EchoLink convention).
 *
 * Threading: lock-free. tx/rx/evt SPSC rings + two eventfds; running / registered
 * / qso_up / sel_node / tx_stop_req are C11 atomics. The QSO struct is private to
 * the worker thread.
 *
 * The RTCP code (el_make_sdes, el_make_bye, el_rtcp_has, el_parse_sdes) is
 * ported from SvxLink's echolib (https://github.com/sm0svx/svxlink,
 * src/echolib/rtpacket.cpp as read at commit
 * cba03b33a0b1e83c124da3ab30cff39c7d430ffa: rtp_make_sdes, rtp_make_bye,
 * isRTCPSdespacket, isRTCPByepacket and parseSDES). Modified for SmartSPOT
 * (C, fixed-size buffers); named here on 2026-12-20 (docs/PROVENANCE.md).
 * rtpacket.cpp carries no notice of its own; the COPYRIGHT file at the top
 * of that tree begins:
 *
 *   SvxLink License
 *   ===============
 *
 *   Most of the software in this source tree is released under the GNU General
 *   Public License. Exceptions are:
 *
 *   WOL (Wide Open License):
 *   	async/audio/AudioDecimator.*
 *   	async/audio/AudioInterpolator.*
 *
 *   Zlib (Aladdin Enterprises):
 *           echolib/md5.{c,h}
 *
 *   MIT License:
 *           svxlink/trx/Macho.{hpp,cpp}
 *
 *   LGPL-2.1:
 *           async/audio/fidlib.*
 *
 * and then gives the text of the GNU General Public License, version 2.
 * The licence tag and copyright line for SmartSPOT's own part of this file
 * are the project owner's to set (no SPDX tag is written here on their
 * behalf).
 */
#include "echolink.h"
#include "../util.h"
#include "../log.h"
#include "../opus_codec.h"
#include "../bm/resample.h"

#include <gsm/gsm.h>

#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdio.h>
#include <unistd.h>
#include <stdatomic.h>
#include <pthread.h>
#include <errno.h>
#include <poll.h>
#include <time.h>
#include <fcntl.h>
#include <ctype.h>
#include <netdb.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/eventfd.h>

#define EL_OPUS_MAX     512   /* matches AH_MAX_OPUS                          */
#define EL_RING_SLOTS   32
#define EL_FRAME_SAMPLES 160  /* one GSM frame = 20 ms @8k                    */
#define EL_FRAMES_PER_PKT 4
#define EL_PKT_SAMPLES  640   /* one EchoLink voice packet = 80 ms @8k        */
#define EL_GSM_BYTES    33
#define EL_PKT_PAYLOAD  132   /* 4 * 33                                       */
#define EL_HDR          12
#define EL_PKT_BYTES    144   /* 12 + 132                                     */

#define EL_KEEPALIVE_MS    10000   /* resend SDES on an up QSO every 10 s      */
#define EL_CONNECTING_MS   3000    /* resend SDES while connecting (fast reconnect) */
#define EL_CON_TIMEOUT_MS  50000   /* QSO inactivity teardown                 */
#define EL_CONNECT_RETRY   10      /* give up an unanswered outbound connect (~30 s) */
#define EL_DIR_REFRESH_MS  300000  /* directory re-login (keep-alive) cadence */
#define EL_RX_IDLE_MS      1000     /* inbound talker considered stopped       */
#define EL_RX_VAD_THRESH   500      /* |sample| above this = real audio        */
#define EL_RX_VAD_HANG_MS  800      /* keep the RX gate open this long after voice */
#define EL_UNMON_MS        600000   /* a node that drops the link sooner than this
                                     * (10 min) is deemed unmonitorable: stop the
                                     * auto-reconnect cycle + announce it (the node's
                                     * sysop set a short link timeout we can't change) */
#define EL_BLOCKED_MAX     8

/* RTP / RTCP constants (rtp.h). EchoLink uses RTP_VERSION 3 (top 2 bits 11). */
#define EL_RTP_VERSION   3
#define RTCP_RR          201
#define RTCP_SDES        202
#define RTCP_BYE         203
#define SDES_END         0
#define SDES_CNAME       1
#define SDES_NAME        2
#define SDES_EMAIL       3
#define SDES_PHONE       4
#define SDES_PRIV        8

/* ============================ RTCP packet build / parse ====================
 * Composite packets: an 8-byte null RR prefix then the SDES/BYE subpacket.
 * Ported byte-for-byte from svxlink echolib rtpacket.cpp. */

static int el_make_sdes(uint8_t *p, const char *callsign, const char *name)
{
    uint8_t *base = p, *ap;
    /* null receiver-report prefix */
    *p++ = EL_RTP_VERSION << 6; *p++ = RTCP_RR;
    *p++ = 0; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0;
    /* SDES subpacket header: version/type + source count 1 */
    unsigned short ver = (EL_RTP_VERSION << 14) | RTCP_SDES | (1 << 8);
    p[0] = (uint8_t)(ver >> 8); p[1] = (uint8_t)ver;
    p[4] = p[5] = p[6] = p[7] = 0;          /* SSRC = 0 */
    ap = p + 8;
    char tmp[256];
#define ADDTEXT(t) do { int sl = (int)strlen(t); *ap++ = (uint8_t)sl; memcpy(ap, (t), (size_t)sl); ap += sl; } while (0)
    *ap++ = SDES_CNAME; ADDTEXT("CALLSIGN");
    *ap++ = SDES_NAME;  snprintf(tmp, sizeof tmp, "%-15s%s", callsign, name); ADDTEXT(tmp);
    *ap++ = SDES_EMAIL; ADDTEXT("CALLSIGN");
    *ap++ = SDES_PHONE; ADDTEXT("08:30");
    *ap++ = SDES_END;   *ap++ = 0;
#undef ADDTEXT
    while ((ap - p) & 3) *ap++ = 0;          /* pad to 4-byte boundary */
    int len = (int)((ap - p) / 4) - 1;
    p[2] = (uint8_t)(len >> 8); p[3] = (uint8_t)len;
    return (int)(ap - base);                  /* (ap - p) + 8 */
}

static int el_make_bye(uint8_t *p)
{
    uint8_t *base = p, *ap;
    *p++ = EL_RTP_VERSION << 6; *p++ = RTCP_RR;
    *p++ = 0; *p++ = 1; *p++ = 0; *p++ = 0; *p++ = 0; *p++ = 0;
    unsigned short ver = (EL_RTP_VERSION << 14) | RTCP_BYE | (1 << 8);
    p[0] = (uint8_t)(ver >> 8); p[1] = (uint8_t)ver;
    p[4] = p[5] = p[6] = p[7] = 0;
    ap = p + 8;
    { const char *t = "jan2002"; int sl = (int)strlen(t); *ap++ = (uint8_t)sl; memcpy(ap, t, (size_t)sl); ap += sl; }
    while ((ap - p) & 3) *ap++ = 0;
    int len = (int)((ap - p) / 4) - 1;
    p[2] = (uint8_t)(len >> 8); p[3] = (uint8_t)len;
    return (int)(ap - base);
}

/* Walk a (possibly composite) RTCP packet; true if it contains a subpacket of
 * type `want` (RTCP_SDES / RTCP_BYE). First subpacket must be SR/RR. */
static bool el_rtcp_has(const uint8_t *p, int len, int want)
{
    const uint8_t *end = p + len;
    if (len < 4) return false;
    if ((((p[0] >> 6) & 3) != EL_RTP_VERSION && ((p[0] >> 6) & 3) != 1) ||
        (p[0] & 0x20) || (p[1] != 200 && p[1] != RTCP_RR))
        return false;
    bool saw = false;
    do {
        if (p[1] == want) saw = true;
        int sublen = ((int)ntohs(*(const uint16_t *)(p + 2)) + 1) * 4;
        if (sublen <= 0) break;
        p += sublen;
    } while (p + 4 <= end && (((p[0] >> 6) & 3) == EL_RTP_VERSION));
    return saw;
}

/* Extract SDES item `item` (e.g. SDES_NAME) into out; false if not present. */
static bool el_parse_sdes(const uint8_t *packet, int len, uint8_t item, char *out, int outcap)
{
    const uint8_t *p = packet, *end = packet + len;
    out[0] = 0;
    while (p + 4 <= end && (((p[0] >> 6) & 3) == EL_RTP_VERSION || ((p[0] >> 6) & 3) == 1)) {
        int sublen = ((int)ntohs(*(const uint16_t *)(p + 2)) + 1) * 4;
        if (sublen <= 0) break;
        if (p[1] == RTCP_SDES && (p[0] & 0x1F) > 0) {
            const uint8_t *cp = p + 8, *lp = cp + sublen;
            if (lp > end) lp = end;
            while (cp + 2 <= lp) {
                uint8_t itype = cp[0], ilen = cp[1];
                if (itype == SDES_END) break;
                if (itype == item) {
                    int n = ilen < outcap - 1 ? ilen : outcap - 1;
                    if (cp + 2 + n > lp) n = (int)(lp - (cp + 2));
                    if (n < 0) n = 0;
                    memcpy(out, cp + 2, (size_t)n); out[n] = 0;
                    return true;
                }
                cp += ilen + 2;
            }
            break;
        }
        p += sublen;
    }
    return false;
}

/* "<callsign padded to 15> <name>" -> just the callsign token (first word). */
static void el_name_to_call(const char *name_item, char *out, int cap)
{
    int i = 0;
    while (name_item[i] && !isspace((unsigned char)name_item[i]) && i < cap - 1) {
        out[i] = name_item[i]; i++;
    }
    out[i] = 0;
}

/* ============================ Directory client (TCP 5200) ================== */

/* Buffered line reader over a blocking socket with a poll() timeout. */
typedef struct { int fd; char buf[8192]; int len, pos; bool eof; } linerd_t;

static int linerd_line(linerd_t *lr, char *out, int cap, int timeout_ms)
{
    int oi = 0;
    for (;;) {
        while (lr->pos < lr->len) {
            char c = lr->buf[lr->pos++];
            if (c == '\n') { out[oi] = 0; return oi; }
            if (oi < cap - 1) out[oi++] = c;
        }
        if (lr->eof) { if (oi > 0) { out[oi] = 0; return oi; } return -1; }
        struct pollfd pf = { .fd = lr->fd, .events = POLLIN };
        int pr = poll(&pf, 1, timeout_ms);
        if (pr <= 0) return -1;                 /* timeout / error */
        ssize_t r = recv(lr->fd, lr->buf, sizeof lr->buf, 0);
        if (r <= 0) { lr->eof = true; continue; }
        lr->len = (int)r; lr->pos = 0;
    }
}

/* Connect TCP to host:port, trying each resolved address; non-blocking connect
 * with a 5 s budget. Returns a connected blocking fd or -1. */
static int el_tcp_connect(const char *host, int port)
{
    char portstr[16]; snprintf(portstr, sizeof portstr, "%d", port);
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_STREAM }, *res = NULL, *ai;
    if (getaddrinfo(host, portstr, &hints, &res) != 0 || !res) return -1;
    int fd = -1;
    for (ai = res; ai; ai = ai->ai_next) {
        fd = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (fd < 0) continue;
        int fl = fcntl(fd, F_GETFL, 0); fcntl(fd, F_SETFL, fl | O_NONBLOCK);
        int rc = connect(fd, ai->ai_addr, ai->ai_addrlen);
        if (rc == 0) { fcntl(fd, F_SETFL, fl); break; }
        if (errno == EINPROGRESS) {
            struct pollfd pf = { .fd = fd, .events = POLLOUT };
            if (poll(&pf, 1, 5000) == 1 && (pf.revents & POLLOUT)) {
                int err = 0; socklen_t el = sizeof err;
                getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &el);
                if (err == 0) { fcntl(fd, F_SETFL, fl); break; }
            }
        }
        close(fd); fd = -1;
    }
    freeaddrinfo(res);
    return fd;
}

/* Build + send the 'l' directory login; returns 0 if the server replies "OK".
 * online=true => "ONLINE3.38(HH:MM)" status; false => "OFF-V3.40" (logout). */
static int el_dir_login(const char *host, int port, const char *callsign,
                        const char *password, const char *description, bool online)
{
    int fd = el_tcp_connect(host, port);
    if (fd < 0) return -1;
    char up[40]; int i = 0;
    for (; callsign[i] && i < (int)sizeof up - 1; i++) up[i] = (char)toupper((unsigned char)callsign[i]);
    up[i] = 0;
    char cmd[512]; int n = 0;
    cmd[n++] = 'l';
    n += snprintf(cmd + n, sizeof cmd - n, "%s", up);
    cmd[n++] = (char)0xAC; cmd[n++] = (char)0xAC;
    n += snprintf(cmd + n, sizeof cmd - n, "%s", password);
    cmd[n++] = 0x0D;
    if (online) {
        char hhmm[8]; time_t t = time(NULL); struct tm tmv; localtime_r(&t, &tmv);
        strftime(hhmm, sizeof hhmm, "%H:%M", &tmv);
        n += snprintf(cmd + n, sizeof cmd - n, "ONLINE3.38(%s)", hhmm);
    } else {
        n += snprintf(cmd + n, sizeof cmd - n, "OFF-V3.40");
    }
    cmd[n++] = 0x0D;
    n += snprintf(cmd + n, sizeof cmd - n, "%.27s", description ? description : "");
    cmd[n++] = 0x0D;
    if (send(fd, cmd, (size_t)n, 0) != n) { close(fd); return -1; }
    char rb[16]; struct pollfd pf = { .fd = fd, .events = POLLIN };
    int rc = -1;
    if (poll(&pf, 1, 5000) == 1) {
        ssize_t r = recv(fd, rb, sizeof rb, 0);
        if (r >= 2 && rb[0] == 'O' && rb[1] == 'K') rc = 0;
    }
    close(fd);
    return rc;
}

/* One cached station-directory record. */
typedef struct { uint32_t node; struct in_addr ip; char call[16]; } el_rec_t;

#define EL_LIST_MAX     8192    /* cap on cached stations */
#define EL_LIST_TTL_MS  60000   /* re-fetch the directory at most this often */

/* Fetch + parse the full station list into out[0..max-1]. Returns the record
 * count (>=0), or -1 if the fetch failed (so a stale cache can be kept). */
static int el_list_fetch(const char *host, int port, el_rec_t *out, int max)
{
    int fd = el_tcp_connect(host, port);
    if (fd < 0) return -1;
    char s = 's';
    if (send(fd, &s, 1, 0) != 1) { close(fd); return -1; }

    linerd_t lr = { .fd = fd };
    char line[128];
    enum { WSTART, WCOUNT, WCALL, WDATA, WID, WIP } st = WSTART;
    int count = 0, n = 0; bool got_start = false;
    char cur_call[64]; uint32_t cur_id = 0;
    while (linerd_line(&lr, line, sizeof line, 8000) >= 0) {
        switch (st) {
        case WSTART: if (!strncmp(line, "@@@", 3)) { st = WCOUNT; got_start = true; } break;
        case WCOUNT: count = atoi(line); st = WCALL; break;
        case WCALL:
            if (!strncmp(line, "+++", 3)) goto done;
            snprintf(cur_call, sizeof cur_call, "%.63s", line); st = WDATA; break;
        case WDATA: st = WID; break;
        case WID:   cur_id = (uint32_t)strtoul(line, NULL, 10); st = WIP; break;
        case WIP: {
            if (!strcmp(cur_call, ".")) { st = WCALL; break; }   /* separator, no count dec */
            bool is_msg = !strcmp(cur_call, " ") || cur_call[0] == 0;
            if (!is_msg && n < max) {
                struct in_addr ia;
                if (inet_aton(line, &ia)) {
                    out[n].node = cur_id; out[n].ip = ia;
                    snprintf(out[n].call, sizeof out[n].call, "%.15s", cur_call);
                    n++;
                }
            }
            if (--count <= 0) goto done;
            st = WCALL; break;
        }
        }
    }
done:
    close(fd);
    return got_start ? n : -1;
}

/* Resolve a node-id (match_node != 0) or callsign (case-insensitive) to its IP,
 * using a cached list that is refreshed at most every EL_LIST_TTL_MS. The cache
 * (list/list_n/list_at) is owned by the worker. Returns 0 on match, -1 otherwise. */
static int el_resolve(const char *host, int port, el_rec_t *list, int *list_n,
                      uint64_t *list_at, uint32_t match_node, const char *match_call,
                      uint32_t *out_node, struct in_addr *out_ip, char *out_call, int call_cap)
{
    uint64_t now = mono_ms();
    if (*list_n == 0 || now - *list_at >= EL_LIST_TTL_MS) {
        int n = el_list_fetch(host, port, list, EL_LIST_MAX);
        if (n >= 0) { *list_n = n; *list_at = now; }   /* keep stale cache on failure */
    }
    for (int i = 0; i < *list_n; i++) {
        bool hit = match_node ? (list[i].node == match_node)
                              : (match_call && !strcasecmp(list[i].call, match_call));
        if (hit) {
            *out_node = list[i].node; *out_ip = list[i].ip;
            if (out_call) snprintf(out_call, call_cap, "%.15s", list[i].call);
            return 0;
        }
    }
    return -1;
}

/* ============================ backend state ================================ */

struct echolink {
    echolink_config_t cfg;
    audio_config_t    acfg;
    char callsign[40];     /* EchoLink callsign incl. suffix (login + SDES)  */
    char name[40];         /* operator name (SDES NAME)                      */

    pthread_t        thread;
    _Atomic bool     running;
    _Atomic bool     registered;  /* logged into the directory */
    _Atomic bool     qso_up;      /* a node QSO is established (drives _connected) */
    _Atomic uint32_t sel_node;    /* selected target node (0 = idle) */
    _Atomic bool     tx_stop_req;
    /* manually-typed callsign select (resolved to a node by the worker, which owns
     * the directory list). Guarded by sel_lock; sel_call_pending flags a new value. */
    pthread_mutex_t  sel_lock;
    char             sel_call[24];
    bool             sel_call_pending;

    int audio_sock;   /* UDP bind_port   (5198) */
    int ctrl_sock;    /* UDP bind_port+1 (5199) */

    /* nodes that proved unmonitorable (dropped the link within EL_UNMON_MS): the
     * auto/home reconnect skips them. Worker-thread only (no atomics). */
    uint32_t blocked[EL_BLOCKED_MAX];
    int      n_blocked;

    frame_ring_t *tx_ring;   /* Opus in  (engine local-RX -> us) */
    frame_ring_t *rx_ring;   /* Opus out (us -> radio)           */
    int           rx_fd;
    frame_ring_t *evt_ring;
    int           evt_fd;
};

/* Worker-private QSO state. */
typedef enum { QSO_NONE = 0, QSO_CONNECTING, QSO_UP } qso_state_t;
typedef struct {
    qso_state_t        state;
    uint32_t           node;            /* node we connected to (0 = inbound)  */
    char               remote_call[16];
    struct in_addr     peer;            /* peer IP (audio = :5198, ctrl = :5199) */
    bool               remote_initiated;
    int                connect_retry;
    bool               bye_received;    /* don't echo a BYE on teardown        */
    uint64_t           last_sdes_ms;    /* last keepalive SDES sent            */
    uint64_t           last_ctrl_ms;    /* last inbound SDES (timeout)         */
    uint64_t           last_rx_ms;      /* last inbound audio (talker)         */
    bool               rx_active, tx_active;
    uint64_t           up_ms;           /* when the QSO became CONNECTED       */
    uint16_t           tx_seq;
    int16_t            tx_buf[EL_PKT_SAMPLES]; int tx_buf_n;  /* TX accumulate to 640 */
    int16_t            rx_resid[EL_FRAME_SAMPLES]; int rx_resid_n; /* RX <20ms carry @8k */
    uint64_t           voice_until;     /* RX VAD gate open until (ms)         */
    gsm                enc, dec;        /* persistent GSM handles              */
} qso_t;

static void push_event(echolink_t *el, echolink_event_type_t t, uint32_t node, const char *call)
{
    echolink_event_t e = { .type = t, .node = node, .call = "" };
    if (call) snprintf(e.call, sizeof e.call, "%s", call);
    if (frame_ring_push(el->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1; ssize_t w = write(el->evt_fd, &one, sizeof one); (void)w;
    }
}
static void push_reject(echolink_t *el, uint32_t node, int code)
{
    echolink_event_t e = { .type = EL_CALL_REJECT, .node = node, .call = "", .code = code };
    if (frame_ring_push(el->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1; ssize_t w = write(el->evt_fd, &one, sizeof one); (void)w;
    }
}

static void backoff_sleep(echolink_t *el, int ms)
{
    while (ms > 0 && atomic_load(&el->running)) {
        int chunk = ms > 100 ? 100 : ms;
        struct timespec ts = { chunk / 1000, (long)(chunk % 1000) * 1000000L };
        nanosleep(&ts, NULL);
        ms -= chunk;
    }
}

/* ---- control-plane senders (UDP 5199 to peer:5199) ---- */
static struct sockaddr_in peer_addr(const struct in_addr *ip, int port)
{
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_addr = *ip, .sin_port = htons((uint16_t)port) };
    return a;
}
static void qso_send_sdes(echolink_t *el, qso_t *q)
{
    uint8_t pkt[512];
    int n = el_make_sdes(pkt, el->callsign, el->name);
    struct sockaddr_in to = peer_addr(&q->peer, el->cfg.bind_port + 1);
    sendto(el->ctrl_sock, pkt, (size_t)n, 0, (struct sockaddr *)&to, sizeof to);
    q->last_sdes_ms = mono_ms();
}
static void qso_send_bye(echolink_t *el, qso_t *q)
{
    uint8_t pkt[64];
    int n = el_make_bye(pkt);
    struct sockaddr_in to = peer_addr(&q->peer, el->cfg.bind_port + 1);
    sendto(el->ctrl_sock, pkt, (size_t)n, 0, (struct sockaddr *)&to, sizeof to);
}
static void qso_send_info(echolink_t *el, qso_t *q)
{
    char info[128];
    int n = snprintf(info, sizeof info, "oNDATA\r%s %s", el->callsign, el->name);
    struct sockaddr_in to = peer_addr(&q->peer, el->cfg.bind_port);   /* info -> audio port */
    sendto(el->audio_sock, info, (size_t)n + 1, 0, (struct sockaddr *)&to, sizeof to);  /* incl NUL */
}

/* ============================ audio bridge ================================= */

/* One inbound voice packet payload (132 B = 4 GSM frames) -> Opus@16k -> rx_ring,
 * accumulating into 20 ms (160-sample) units. Mirrors allstar's call_rx_audio. */
static void qso_rx_audio(echolink_t *el, qso_t *q, opus_chan_t *oc, resample_t *rs,
                         const uint8_t *payload, int nbytes)
{
    if (nbytes < EL_PKT_PAYLOAD) return;
    uint64_t now = mono_ms();
    int16_t pcm[EL_PKT_SAMPLES];
    for (int f = 0; f < EL_FRAMES_PER_PKT; f++)
        gsm_decode(q->dec, (gsm_byte *)(uintptr_t)(payload + f * EL_GSM_BYTES), pcm + f * EL_FRAME_SAMPLES);
    int nsamp = EL_PKT_SAMPLES, peak = 0;
    for (int i = 0; i < nsamp; i++) { int a = pcm[i] < 0 ? -pcm[i] : pcm[i]; if (a > peak) peak = a; }

    /* VAD squelch: forward only real audio so the hotspot never keys on silence. */
    if (peak >= EL_RX_VAD_THRESH) q->voice_until = now + EL_RX_VAD_HANG_MS;
    if (now >= q->voice_until) { q->rx_resid_n = 0; return; }

    q->last_rx_ms = now;
    if (!q->rx_active) { q->rx_active = true; push_event(el, EL_TALKER_START, q->node, q->remote_call); }

    int16_t buf[EL_FRAME_SAMPLES + EL_PKT_SAMPLES];
    int bn = q->rx_resid_n;
    if (bn) memcpy(buf, q->rx_resid, (size_t)bn * sizeof(int16_t));
    for (int i = 0; i < nsamp; i++) buf[bn++] = pcm[i];
    int off = 0;
    for (; off + EL_FRAME_SAMPLES <= bn; off += EL_FRAME_SAMPLES) {
        int16_t p16[640];
        int n16 = resample_up_8k_16k(rs, buf + off, EL_FRAME_SAMPLES, p16);   /* 160 -> 320 */
        uint8_t op[EL_OPUS_MAX];
        int ol = opus_chan_encode(oc, p16, n16, op, sizeof op);
        if (ol > 0 && frame_ring_push(el->rx_ring, op, (size_t)ol) == 0) {
            uint64_t one = 1; ssize_t w = write(el->rx_fd, &one, sizeof one); (void)w;
        }
    }
    q->rx_resid_n = bn - off;
    if (q->rx_resid_n) memmove(q->rx_resid, buf + off, (size_t)q->rx_resid_n * sizeof(int16_t));
}

/* Drain queued outbound Opus -> GSM voice packets (4 frames / 80 ms) to the peer.
 * Accumulates to a full 640-sample packet, carrying a residual across calls. */
static void qso_tx_audio(echolink_t *el, qso_t *q, opus_chan_t *oc, resample_t *rs)
{
    uint8_t opus[EL_OPUS_MAX];
    ssize_t ol;
    while ((ol = frame_ring_pop(el->tx_ring, opus, sizeof opus)) > 0) {
        int16_t p16[1920], p8[960];
        int n16 = opus_chan_decode(oc, opus, (int)ol, p16, 1920);
        if (n16 <= 0) continue;
        int n8 = resample_down_16k_8k(rs, p16, n16, p8);

        int16_t buf[EL_PKT_SAMPLES + 960];
        int bn = q->tx_buf_n;
        if (bn) memcpy(buf, q->tx_buf, (size_t)bn * sizeof(int16_t));
        memcpy(buf + bn, p8, (size_t)n8 * sizeof(int16_t));
        bn += n8;
        int off = 0;
        for (; off + EL_PKT_SAMPLES <= bn; off += EL_PKT_SAMPLES) {
            uint8_t pkt[EL_PKT_BYTES];
            pkt[0] = 0xC0; pkt[1] = 0x03;
            pkt[2] = (uint8_t)(q->tx_seq >> 8); pkt[3] = (uint8_t)q->tx_seq; q->tx_seq++;
            memset(pkt + 4, 0, 8);
            for (int f = 0; f < EL_FRAMES_PER_PKT; f++)
                gsm_encode(q->enc, buf + off + f * EL_FRAME_SAMPLES, pkt + EL_HDR + f * EL_GSM_BYTES);
            struct sockaddr_in to = peer_addr(&q->peer, el->cfg.bind_port);
            sendto(el->audio_sock, pkt, sizeof pkt, 0, (struct sockaddr *)&to, sizeof to);
            q->tx_active = true;
        }
        q->tx_buf_n = bn - off;
        if (q->tx_buf_n) memmove(q->tx_buf, buf + off, (size_t)q->tx_buf_n * sizeof(int16_t));
    }
    if (atomic_load(&el->tx_stop_req)) {
        /* flush a final (zero-padded) packet so trailing audio isn't lost */
        if (q->tx_buf_n > 0 && q->state == QSO_UP) {
            uint8_t pkt[EL_PKT_BYTES];
            int16_t buf[EL_PKT_SAMPLES]; memset(buf, 0, sizeof buf);
            memcpy(buf, q->tx_buf, (size_t)q->tx_buf_n * sizeof(int16_t));
            pkt[0] = 0xC0; pkt[1] = 0x03;
            pkt[2] = (uint8_t)(q->tx_seq >> 8); pkt[3] = (uint8_t)q->tx_seq; q->tx_seq++;
            memset(pkt + 4, 0, 8);
            for (int f = 0; f < EL_FRAMES_PER_PKT; f++)
                gsm_encode(q->enc, buf + f * EL_FRAME_SAMPLES, pkt + EL_HDR + f * EL_GSM_BYTES);
            struct sockaddr_in to = peer_addr(&q->peer, el->cfg.bind_port);
            sendto(el->audio_sock, pkt, sizeof pkt, 0, (struct sockaddr *)&to, sizeof to);
        }
        q->tx_active = false;
        q->tx_buf_n  = 0;
        atomic_store(&el->tx_stop_req, false);
    }
}

/* ============================ QSO control ================================== */

static bool el_is_blocked(const echolink_t *el, uint32_t node)
{
    for (int i = 0; i < el->n_blocked; i++) if (el->blocked[i] == node) return true;
    return false;
}
static void el_block_add(echolink_t *el, uint32_t node)
{
    if (node == 0 || el_is_blocked(el, node)) return;
    if (el->n_blocked < EL_BLOCKED_MAX) el->blocked[el->n_blocked++] = node;
}
static void el_unblock(echolink_t *el, uint32_t node)
{
    for (int i = 0; i < el->n_blocked; i++)
        if (el->blocked[i] == node) { el->blocked[i] = el->blocked[--el->n_blocked]; return; }
}

/* peer_dropped = the FAR end ended the link (BYE / inactivity timeout) — as
 * opposed to us leaving (select change, shutdown). A peer-drop sooner than
 * EL_UNMON_MS marks the node unmonitorable: stop auto-reconnecting + announce. */
static void qso_teardown(echolink_t *el, qso_t *q, bool send_bye, bool peer_dropped)
{
    if (q->state != QSO_NONE && send_bye && !q->bye_received) qso_send_bye(el, q);
    if (q->state == QSO_UP) {
        if (q->rx_active) push_event(el, EL_TALKER_STOP, q->node, NULL);
        uint64_t uptime = mono_ms() - q->up_ms;
        if (peer_dropped && q->node != 0 && uptime < EL_UNMON_MS) {
            el_block_add(el, q->node);
            log_warn("echolink: %s dropped the link after %llus (< %d min) — unmonitorable, "
                     "stopping auto-reconnect", q->remote_call[0] ? q->remote_call : "node",
                     (unsigned long long)(uptime / 1000), EL_UNMON_MS / 60000);
            push_event(el, EL_UNMONITORABLE, q->node, q->remote_call);
        } else {
            log_info("echolink: QSO with %s%s(node %u) ended",
                     q->remote_call[0] ? q->remote_call : "", q->remote_call[0] ? " " : "", q->node);
        }
        /* (a SUSTAINED-drop EL_DISCONNECTED is emitted by the worker debounce.) */
    }
    atomic_store(&el->qso_up, false);
    /* reset state but KEEP the gsm handles (re-created per QSO below) */
    if (q->enc) gsm_destroy(q->enc);
    if (q->dec) gsm_destroy(q->dec);
    memset(q, 0, sizeof *q);
}

static void qso_connect(echolink_t *el, qso_t *q, uint32_t node,
                        const struct in_addr *ip, const char *call)
{
    memset(q, 0, sizeof *q);
    q->node = node;
    q->peer = *ip;
    snprintf(q->remote_call, sizeof q->remote_call, "%.15s", call ? call : "");
    q->enc = gsm_create(); q->dec = gsm_create();
    q->state = QSO_CONNECTING;
    qso_send_sdes(el, q);
    char ipstr[32]; inet_ntop(AF_INET, ip, ipstr, sizeof ipstr);
    log_info("echolink: connecting to %s (node %u) at %s", q->remote_call, node, ipstr);
}

static void qso_accept(echolink_t *el, qso_t *q, const struct in_addr *from, const char *call)
{
    memset(q, 0, sizeof *q);
    q->peer = *from;
    q->remote_initiated = true;
    snprintf(q->remote_call, sizeof q->remote_call, "%s", call ? call : "");
    q->enc = gsm_create(); q->dec = gsm_create();
    q->state = QSO_UP;
    q->up_ms = q->last_ctrl_ms = mono_ms();
    atomic_store(&el->qso_up, true);
    qso_send_sdes(el, q);
    qso_send_info(el, q);
    log_info("echolink: inbound QSO from %s", q->remote_call[0] ? q->remote_call : "(unknown)");
    /* EL_CONNECTED emitted by the worker (sustained-state debounce). */
}

/* Inbound control packet (UDP 5199) from q->peer. */
static void qso_on_ctrl(echolink_t *el, qso_t *q, const uint8_t *buf, int len)
{
    if (el_rtcp_has(buf, len, RTCP_BYE)) {
        if (q->state != QSO_NONE) {
            q->bye_received = true;
            log_info("echolink: %s sent BYE", q->remote_call[0] ? q->remote_call : "peer");
            qso_teardown(el, q, false, true);   /* peer dropped us */
        }
        return;
    }
    if (el_rtcp_has(buf, len, RTCP_SDES)) {
        char nm[256]; if (el_parse_sdes(buf, len, SDES_NAME, nm, sizeof nm) && q->remote_call[0] == 0)
            el_name_to_call(nm, q->remote_call, sizeof q->remote_call);
        q->last_ctrl_ms = mono_ms();
        if (q->state == QSO_CONNECTING) {
            q->state = QSO_UP;
            q->up_ms = mono_ms();
            atomic_store(&el->qso_up, true);
            qso_send_info(el, q);
            log_info("echolink: QSO up with %s (node %u)",
                     q->remote_call[0] ? q->remote_call : "peer", q->node);
            /* EL_CONNECTED emitted by the worker (sustained-state debounce). */
        }
    }
}

/* Inbound audio-port packet (UDP 5198) from q->peer. */
static void qso_on_audio(echolink_t *el, qso_t *q, opus_chan_t *oc, resample_t *rs,
                         const uint8_t *buf, int len)
{
    if (q->state != QSO_UP) return;
    if (len >= EL_PKT_BYTES && buf[0] == 0xC0)
        qso_rx_audio(el, q, oc, rs, buf + EL_HDR, len - EL_HDR);
    /* else: oNDATA info/chat — ignored for now */
}

/* ============================ sockets ===================================== */

static int udp_bind(int port)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return -1;
    int one = 1; setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in la = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_ANY),
                              .sin_port = htons((uint16_t)port) };
    if (bind(s, (struct sockaddr *)&la, sizeof la) < 0)
        log_warn("echolink: bind UDP %d failed (%s) — outbound only", port, strerror(errno));
    return s;
}

/* ============================ worker ====================================== */

static void *el_thread(void *arg)
{
    echolink_t *el = arg;
    opus_chan_t *oc = opus_chan_new(el->acfg.sample_rate, el->acfg.opus_bitrate,
                                    el->acfg.opus_complexity, (int)el->acfg.opus_application);
    resample_t  *rs = resample_new();
    if (!oc || !rs) { log_error("echolink: codec/resampler init failed"); atomic_store(&el->running, false); }

    el->audio_sock = udp_bind(el->cfg.bind_port);
    el->ctrl_sock  = udp_bind(el->cfg.bind_port + 1);
    if (el->audio_sock < 0 || el->ctrl_sock < 0) { atomic_store(&el->running, false); }
    else log_info("echolink: bound UDP %d (audio) + %d (control) — forward both for inbound",
                  el->cfg.bind_port, el->cfg.bind_port + 1);

    qso_t qso; memset(&qso, 0, sizeof qso);
    uint32_t target = 0;
    uint32_t home_node = el->cfg.default_node;   /* idle-revert target (engine selects 0) */
    uint64_t attempt_at = 0, last_login = 0, default_done = 0;
    bool default_resolved = (el->cfg.default_call[0] == 0);

    /* directory station-list cache (refreshed at most every EL_LIST_TTL_MS) so we
     * don't re-fetch the whole list on every connect/retry (would hammer the
     * directory + get the IP rate-limited). */
    el_rec_t *list = malloc(sizeof(el_rec_t) * EL_LIST_MAX);
    int list_n = 0; uint64_t list_at = 0;
    if (!list) { log_error("echolink: list-cache alloc failed"); atomic_store(&el->running, false); }

    /* connect/disconnect announce debounce: emit EL_CONNECTED once the QSO is up
     * and EL_DISCONNECTED only after a SUSTAINED drop, so a home node that cycles
     * (idle-link policy) + auto-reconnects doesn't churn the RF announce. */
    bool emitted_up = false; uint64_t down_since = 0;

    while (atomic_load(&el->running)) {
        uint64_t now = mono_ms();

        /* directory login + 5 min keepalive. Refresh even during a QSO (the
         * hotspot may stay linked to its default node for hours and must not drop
         * off the directory): the login is its own short-lived TCP connection, so
         * unlike AllStar it doesn't disturb the UDP QSO — only a brief worker
         * stall (bounded by the connect/recv timeouts; TODO: move off this thread). */
        if (last_login == 0 || now - last_login >= EL_DIR_REFRESH_MS) {
            if (el_dir_login(el->cfg.directory_host, el->cfg.directory_port, el->callsign,
                             el->cfg.password, el->cfg.description, true) == 0) {
                if (!atomic_load(&el->registered)) log_info("echolink: logged in as %s", el->callsign);
                atomic_store(&el->registered, true);
                last_login = now;
            } else {
                atomic_store(&el->registered, false);
                log_warn("echolink: directory login failed (%s) — retrying", el->cfg.directory_host);
                backoff_sleep(el, 10000);
                continue;
            }
        }

        /* resolve a callsign default (e.g. ON0WV-R) -> node number, once. */
        if (!default_resolved && qso.state == QSO_NONE && now - default_done >= 30000) {
            uint32_t rn = 0; struct in_addr ip; char rc[16] = "";
            if (el_resolve(el->cfg.directory_host, el->cfg.directory_port, list, &list_n, &list_at,
                           0, el->cfg.default_call, &rn, &ip, rc, sizeof rc) == 0) {
                log_info("echolink: default %s -> node %u", el->cfg.default_call, rn);
                home_node = rn;
                /* NB: do NOT set sel_node here — the default connection is driven by
                 * the home_node fallback below, which honours the unmonitorable
                 * block. (Setting sel_node would make the connect path treat it as
                 * an explicit selection and reconnect once even after "stop".) */
                default_resolved = true;
            } else {
                log_warn("echolink: default %s not in directory (validated callsign? will retry)",
                         el->cfg.default_call);
                default_done = now;
            }
        }

        /* poll both UDP sockets */
        struct pollfd pf[2] = {
            { .fd = el->audio_sock, .events = POLLIN },
            { .fd = el->ctrl_sock,  .events = POLLIN },
        };
        int pr = poll(pf, 2, 20);
        if (pr > 0) {
            uint8_t rx[1500];
            struct sockaddr_in from; socklen_t fl;
            if (pf[1].revents & POLLIN) {            /* control (SDES/BYE) */
                fl = sizeof from;
                ssize_t r = recvfrom(el->ctrl_sock, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
                if (r > 0) {
                    if (qso.state != QSO_NONE && from.sin_addr.s_addr == qso.peer.s_addr) {
                        qso_on_ctrl(el, &qso, rx, (int)r);
                    } else if (qso.state == QSO_NONE && el_rtcp_has(rx, (int)r, RTCP_SDES)) {
                        /* inbound connect from a new peer */
                        if (el->cfg.allow_inbound) {
                            char nm[256], call[16] = "";
                            if (el_parse_sdes(rx, (int)r, SDES_NAME, nm, sizeof nm)) el_name_to_call(nm, call, sizeof call);
                            qso_accept(el, &qso, &from.sin_addr, call);
                        } else {
                            qso_t tmp = { .peer = from.sin_addr };   /* refuse: send a BYE */
                            qso_send_bye(el, &tmp);
                        }
                    }
                }
            }
            if (pf[0].revents & POLLIN) {            /* audio (voice/oNDATA) */
                fl = sizeof from;
                ssize_t r = recvfrom(el->audio_sock, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
                if (r > 0 && qso.state != QSO_NONE && from.sin_addr.s_addr == qso.peer.s_addr)
                    qso_on_audio(el, &qso, oc, rs, rx, (int)r);
            }
        }

        now = mono_ms();

        /* selection -> QSO management. A 0 selection (idle revert) falls back to
         * the resolved home node so the hotspot returns to its default, not idle. */
        /* a manually-typed callsign select: resolve it here (worker owns the
         * directory list), then drive the normal connect path via sel_node. */
        char pend[24] = "";
        pthread_mutex_lock(&el->sel_lock);
        if (el->sel_call_pending) { snprintf(pend, sizeof pend, "%s", el->sel_call); el->sel_call_pending = false; }
        pthread_mutex_unlock(&el->sel_lock);
        if (pend[0]) {
            uint32_t rn = 0; struct in_addr rip; char rc[16] = "";
            if (el_resolve(el->cfg.directory_host, el->cfg.directory_port, list, &list_n, &list_at,
                           0, pend, &rn, &rip, rc, sizeof rc) == 0 && rn != 0) {
                atomic_store(&el->sel_node, rn);
                log_info("echolink: callsign %s -> node %u", pend, rn);
            } else {
                log_warn("echolink: callsign %s not in directory (offline or unvalidated)", pend);
            }
        }
        uint32_t sel  = atomic_load(&el->sel_node);
        uint32_t want = sel;
        if (want == 0 && home_node != 0 && !el_is_blocked(el, home_node))
            want = home_node;                 /* skip the home node if it's unmonitorable */
        if (want != target) {
            target = want;
            if (sel != 0) el_unblock(el, sel);   /* an explicit select clears any block */
            if (qso.state != QSO_NONE) qso_teardown(el, &qso, true, false);   /* we left */
            attempt_at = now;
        }
        if (target != 0 && qso.state == QSO_NONE && now >= attempt_at) {
            uint32_t rn = 0; struct in_addr ip; char rc[16] = "";
            /* target is an EchoLink node number (a callsign was made one above); the
             * aliases of the links, a code for a callsign, are retired (config.h) */
            if (el_resolve(el->cfg.directory_host, el->cfg.directory_port, list, &list_n, &list_at,
                           target, NULL, &rn, &ip, rc, sizeof rc) == 0) {
                qso_connect(el, &qso, target, &ip, rc);
            } else {
                /* offline / not visible (e.g. unvalidated callsign) — log only; this
                 * is not a connect REFUSAL, so don't announce it on RF (retries 30 s). */
                log_warn("echolink: node %u not in directory (offline, or callsign not validated)", target);
            }
            attempt_at = now + 30000;             /* retry in 30 s (uses the cache) */
        }

        /* connecting: resend SDES every few s, give up after N tries */
        if (qso.state == QSO_CONNECTING && now - qso.last_sdes_ms >= EL_CONNECTING_MS) {
            if (++qso.connect_retry >= EL_CONNECT_RETRY) {
                log_warn("echolink: node %u did not answer — giving up", qso.node);
                push_reject(el, qso.node, 0);
                qso_teardown(el, &qso, true, false);   /* never came up */
            } else {
                qso_send_sdes(el, &qso);
            }
        }

        if (qso.state == QSO_UP) {
            qso_tx_audio(el, &qso, oc, rs);
            if (qso.rx_active && now - qso.last_rx_ms > EL_RX_IDLE_MS) {
                qso.rx_active = false;
                push_event(el, EL_TALKER_STOP, qso.node, NULL);
            }
            if (now - qso.last_sdes_ms >= EL_KEEPALIVE_MS) qso_send_sdes(el, &qso);   /* keepalive */
            if (now - qso.last_ctrl_ms >= EL_CON_TIMEOUT_MS) {
                log_warn("echolink: QSO with %s timed out", qso.remote_call[0] ? qso.remote_call : "peer");
                qso_teardown(el, &qso, true, true);    /* peer went silent = dropped */
            }
        } else {
            /* no QSO: drain queued outbound audio so it can't pile up */
            uint8_t scratch[EL_OPUS_MAX];
            while (frame_ring_pop(el->tx_ring, scratch, sizeof scratch) > 0) ;
            atomic_store(&el->tx_stop_req, false);
        }

        /* debounced connect/disconnect announce (see locals above) */
        if (qso.state == QSO_UP) {
            down_since = 0;
            if (!emitted_up) { push_event(el, EL_CONNECTED, qso.node, qso.remote_call); emitted_up = true; }
        } else {
            if (down_since == 0) down_since = now;
            if (emitted_up && now - down_since >= 30000) {   /* sustained drop */
                push_event(el, EL_DISCONNECTED, 0, NULL); emitted_up = false;
            }
        }
    }

    if (qso.state != QSO_NONE) qso_teardown(el, &qso, true, false);   /* shutdown */
    if (atomic_load(&el->registered))
        el_dir_login(el->cfg.directory_host, el->cfg.directory_port, el->callsign,
                     el->cfg.password, el->cfg.description, false);   /* go OFFLINE */
    atomic_store(&el->registered, false);
    if (el->audio_sock >= 0) { close(el->audio_sock); el->audio_sock = -1; }
    if (el->ctrl_sock  >= 0) { close(el->ctrl_sock);  el->ctrl_sock  = -1; }
    free(list);
    opus_chan_free(oc);
    resample_free(rs);
    return NULL;
}

/* ============================ public API ================================== */

echolink_t *echolink_new(const echolink_config_t *cfg, const audio_config_t *acfg,
                         const char *node_callsign)
{
    if (!cfg || !acfg) return NULL;
    echolink_t *el = calloc(1, sizeof *el);
    if (!el) return NULL;
    el->cfg  = *cfg;
    el->acfg = *acfg;
    el->audio_sock = el->ctrl_sock = -1;
    snprintf(el->callsign, sizeof el->callsign, "%s",
             cfg->callsign[0] ? cfg->callsign : (node_callsign ? node_callsign : ""));
    snprintf(el->name, sizeof el->name, "%s", cfg->name[0] ? cfg->name : "SmartSPOT");
    atomic_init(&el->running, false);
    atomic_init(&el->registered, false);
    atomic_init(&el->qso_up, false);
    atomic_init(&el->sel_node, cfg->default_node);
    atomic_init(&el->tx_stop_req, false);
    pthread_mutex_init(&el->sel_lock, NULL);
    el->rx_fd  = eventfd(0, EFD_NONBLOCK);
    el->evt_fd = eventfd(0, EFD_NONBLOCK);
    el->tx_ring  = frame_ring_new(EL_RING_SLOTS, EL_OPUS_MAX);
    el->rx_ring  = frame_ring_new(EL_RING_SLOTS, EL_OPUS_MAX);
    el->evt_ring = frame_ring_new(16, sizeof(echolink_event_t));
    if (el->rx_fd < 0 || el->evt_fd < 0 || !el->tx_ring || !el->rx_ring || !el->evt_ring) {
        echolink_free(el);
        return NULL;
    }
    return el;
}

int echolink_start(echolink_t *el)
{
    if (!el) return -1;
    atomic_store(&el->running, true);
    if (pthread_create(&el->thread, NULL, el_thread, el) != 0) {
        atomic_store(&el->running, false);
        return -1;
    }
    return 0;
}

void echolink_stop(echolink_t *el)
{
    if (!el || !atomic_load(&el->running)) return;
    atomic_store(&el->running, false);
    pthread_join(el->thread, NULL);
}

void echolink_free(echolink_t *el)
{
    if (!el) return;
    echolink_stop(el);            /* joins the worker -> safe to destroy the lock */
    pthread_mutex_destroy(&el->sel_lock);
    if (el->tx_ring)  frame_ring_free(el->tx_ring);
    if (el->rx_ring)  frame_ring_free(el->rx_ring);
    if (el->evt_ring) frame_ring_free(el->evt_ring);
    if (el->rx_fd  >= 0) close(el->rx_fd);
    if (el->evt_fd >= 0) close(el->evt_fd);
    free(el);
}

bool echolink_connected(const echolink_t *el)
{
    return el && atomic_load((_Atomic bool *)&el->qso_up);
}

int echolink_send_audio(echolink_t *el, const uint8_t *opus, int len)
{
    if (!el || len <= 0) return -1;
    return frame_ring_push(el->tx_ring, opus, (size_t)len) == 0 ? 0 : -1;
}

void echolink_tx_stop(echolink_t *el)
{
    if (el) atomic_store(&el->tx_stop_req, true);
}

void echolink_select(echolink_t *el, uint32_t node)
{
    if (el) atomic_store(&el->sel_node, node);
}

/* Select by callsign (e.g. "ON0BEL-R"): the worker resolves it against the
 * directory and connects. Case-insensitive; the directory match handles the
 * -R/-L suffix rules. */
void echolink_select_call(echolink_t *el, const char *call)
{
    if (!el || !call || !call[0]) return;
    pthread_mutex_lock(&el->sel_lock);
    snprintf(el->sel_call, sizeof el->sel_call, "%s", call);
    el->sel_call_pending = true;
    pthread_mutex_unlock(&el->sel_lock);
}

int echolink_event_fd(const echolink_t *el) { return el ? el->evt_fd : -1; }

int echolink_get_event(echolink_t *el, echolink_event_t *out)
{
    if (!el) return -1;
    return frame_ring_pop(el->evt_ring, out, sizeof *out) > 0 ? 0 : -1;
}

int echolink_rx_audio_fd(const echolink_t *el) { return el ? el->rx_fd : -1; }

int echolink_rx_audio_pop(echolink_t *el, uint8_t *out, int cap)
{
    if (!el) return -1;
    ssize_t n = frame_ring_pop(el->rx_ring, out, (size_t)cap);
    return n > 0 ? (int)n : -1;
}
