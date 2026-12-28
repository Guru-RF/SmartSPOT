/* SmartSPOT — control & telemetry API server (docs/API.md).
 *
 * Single-threaded JSON server living inside main.c's poll loop (see control.h).
 * No threads, no locks. Two framings over one protocol: newline-delimited JSON
 * and RFC 6455 WebSocket (auto-detected per client). JSON is hand-built with
 * snprintf and parsed with a tiny scanner — there is no JSON library in-tree.
 *
 * Sections below:
 *   1. types + struct control / cclient
 *   2. small helpers (time, JSON escape, JSON scanner)
 *   3. per-client TX (grow/flush/send) + lifecycle (add/remove/find)
 *   4. WebSocket framing (handshake, frame read, frame write)
 *   5. snapshot + hello builders
 *   6. command dispatch (inbound JSON -> engine paths), and who may listen
 *   7. event trampoline (engine_event_t -> broadcast)
 *   8. public API (new / fds / accept / readable / writable / tick / free)
 */
#include "control.h"

#include "meter.h"
#include "util.h"   /* mono_ms() — not used for ts (see note) */
#include "command.h"
#include "remote.h"
#include "tg.h"     /* tg_parse_list() for monitor arrays */
#include "sa818.h"  /* CTCSS parse/str for the [radio] set_config */

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <openssl/evp.h>

#include <arpa/inet.h>
#include <limits.h>
#include <math.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/stat.h>

#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0   /* macOS: SIGPIPE is SIG_IGN'd in main.c instead */
#endif

#ifndef AH_VERSION
#define AH_VERSION "dev"   /* overridden by the Makefile's -DAH_VERSION (git describe) */
#endif

/* ------------------------------------------------------------------ */
/* 1. types                                                            */

#define CONTROL_RX_CAP     4096
#define RX_ROUNDS          4                /* so often that is read full for one client in one turn */
#define LEVEL_LOOK_MS      5000             /* RX level events after one "level" command */
#define LEVEL_EVERY_MS     150
#define METER_LOOK_MS      5000             /* the audio meter, after one "meter" command  */
#define METER_EVERY_MS     50               /* a page draws what is in between: at 100 ms a syllable was one step */
#define METER_GONE_MS      500              /* no period from the sound card for so long: there are no samples */
#define TAP_LATE_MS        300              /* this loop was held up for longer: what waits in the tap is not of now */
#define LISTEN_SAMPLES     640              /* in one block of sound: 40 ms                */
#define LISTEN_HEAD        8                /* bytes before them                           */
#define LISTEN_AHEAD       20               /* blocks on their way to a page that has not said that it has them */
#define LISTEN_LOST_MS     3000             /* ... and not a word about them for so long: it is over */
#define LISTEN_MAX         4                /* pages at once                               */
#define TICKET_MS          10000            /* to use a ticket                             */
#define TICKETS            4
#define CONTROL_TX_CAP_MAX (256 * 1024)
#define CONTROL_WS_HS_CAP  4096           /* handshake header accumulation cap   */
#define CONTROL_WS_MAX_PL  (64 * 1024)    /* reject inbound frames larger        */
#define CONTROL_IDLE_MS    120000         /* drop a client idle this long        */
#define CONTROL_HB_MS      30000          /* server-side ping cadence            */

/* What one page listens to: one of the two taps (audio_tap_t), from when it asked; or the one that is of now. */
enum { LISTEN_IN, LISTEN_OUT, LISTEN_AUTO };      /* auto: out while the transmitter is fed, else in */
typedef struct {
    bool     on;
    int      src;            /* LISTEN_IN, _OUT or _AUTO                         */
    int      side;           /* of what is in pcm: 0 = in, 1 = out               */
    unsigned stream;         /* its number: another one every time               */
    uint32_t sent, heard;    /* the last block sent, the last one the page has   */
    uint64_t since;          /* it said so, or a first one was on its way        */
    int      n;
    int16_t  pcm[LISTEN_SAMPLES];
} listen_t;

typedef struct {
    int      fd;
    uint16_t remote;         /* the remote session on this WebSocket (remote.h); 0: none */
    bool     ws;             /* WebSocket framing (else raw line JSON)           */
    bool     ws_handshaking; /* still consuming the HTTP upgrade request         */
    bool     authed;         /* elevated (admin): may run config/power commands  */
    uint8_t  rx[CONTROL_RX_CAP];
    size_t   rxlen;
    uint8_t *tx;             /* growable heap buffer                             */
    size_t   txoff, txlen, txcap;
    bool     dead;
    bool     want_close;     /* HTTP one-shot: drop the client once tx drains    */
    uint64_t last_rx_ms;
    uint64_t last_ping_ms;
    bool     full;           /* the socket took no more the last time: it waits  */
    uint64_t meter_until;    /* somebody looks at the audio meter here till then */
    uint64_t meter_since;    /* ... when they asked last                         */
    long     meter_stamp;    /* ... and by the page's own clock: it gets that back */
    listen_t listen;
} cclient;

struct control {
    const config_t *cfg;     /* borrowed */
    engine_t       *eng;     /* borrowed */
    audio_t        *audio;   /* borrowed; NULL ok (set_config audio-knob live path) */
    remote_t       *remote;  /* who talks and hears from here; NULL: nobody can  */
    int             lfd;     /* listen fd, or -1 */
    cclient         cl[CONTROL_MAX_CLIENTS];
    int             n;
    uint64_t        level_until;    /* somebody looks at the RX level (cmd "level") till then */
    uint32_t  shown[7];      /* the radio's channel and the S-meter's reading in the last snapshot everybody got */
    uint64_t        level_at;       /* when it was told last                                  */
    int             last_rssi;   /* latest RX S-meter reading (raw SA818 0..255; -1 = unknown/squelch closed) */
    audio_station_t station, station_told;  /* what a station says of itself: as read last, and in the last snapshot
                                             * that everybody got because of it */

    /* the two taps of the audio thread, while somebody looks at the meter or listens */
    bool            tapped, looked;
    unsigned        tap_seq;        /* the last period */
    uint64_t        tap_at;         /* ... and when it came */
    uint64_t        tap_seen;       /* when this loop last took what there was */
    int             tap_new;        /* periods since the last reading */
    int             out_cut;        /* ... and the samples the audio thread cut in them, mixing for the transmitter */
    meter_t        *meter[2];       /* in, out; made when somebody looks for the first time */
    uint64_t        meter_at;       /* the last reading */
    unsigned        streams;
    struct { char id[33]; uint64_t until; bool remote; } ticket[TICKETS];
};

/* ------------------------------------------------------------------ */
/* 2. helpers                                                          */

/* Wall-clock unix milliseconds. docs/API.md calls "ts" unix_ms; the engine uses
 * a monotonic clock internally but the dashboard wants wall time, so v1 uses
 * time(NULL)*1000. Good enough for ordering/labelling at second granularity. */
static uint64_t ts_now_ms(void)
{
    return (uint64_t)time(NULL) * 1000u;
}

static const char *net_str(slot_type_t t)
{
    switch (t) {
    case SLOT_SVXLINK:      return "svxlink";
    case SLOT_BRANDMEISTER: return "brandmeister";
    case SLOT_ALLSTAR:      return "allstar";
    case SLOT_DSTAR:        return "dstar";
    case SLOT_ECHOLINK:     return "echolink";
    case SLOT_FUSION:       return "fusion";
    case SLOT_EMPTY:        return "";
    }
    return "";
}

/* JSON-escape src into out (NUL-terminated, never overruns cap). Escapes the
 * two mandatory chars (" and \) plus all control bytes < 0x20. */
static void json_escape(char *out, size_t cap, const char *src)
{
    size_t o = 0;
    if (cap == 0) return;
    if (!src) src = "";
    for (size_t i = 0; src[i] && o + 7 < cap; i++) {
        unsigned char ch = (unsigned char)src[i];
        switch (ch) {
        case '"':  out[o++] = '\\'; out[o++] = '"';  break;
        case '\\': out[o++] = '\\'; out[o++] = '\\'; break;
        case '\n': out[o++] = '\\'; out[o++] = 'n';  break;
        case '\r': out[o++] = '\\'; out[o++] = 'r';  break;
        case '\t': out[o++] = '\\'; out[o++] = 't';  break;
        default:
            if (ch < 0x20) {
                o += (size_t)snprintf(out + o, cap - o, "\\u%04x", ch);
            } else {
                out[o++] = (char)ch;
            }
        }
    }
    out[o] = '\0';
}

/* ---- tiny hand-rolled JSON scanner ----
 * The inbound objects are flat ({"id":"c1","cmd":"select","slot":2,...}); we
 * only need to fetch a value by key. These find "<key>" then read the value
 * token after the ':' (a quoted string, or a bare number/bool token ending at
 * ',' '}' or whitespace). Not a full parser — robust enough for our shapes and
 * never reads out of bounds (buf is NUL-terminated). */

/* Locate the value start for "key": in buf. Returns a pointer just past the
 * colon (skipping spaces), or NULL. Matches a "key" only when it is followed by
 * an optional run of spaces and then ':'. */
static const char *json_find_value(const char *buf, const char *key)
{
    size_t klen = strlen(key);
    const char *p = buf;
    while ((p = strchr(p, '"')) != NULL) {
        const char *kstart = p + 1;
        if (strncmp(kstart, key, klen) == 0 && kstart[klen] == '"') {
            const char *q = kstart + klen + 1;
            while (*q == ' ' || *q == '\t') q++;
            if (*q == ':') {
                q++;
                while (*q == ' ' || *q == '\t') q++;
                return q;
            }
        }
        p = kstart;  /* advance past this quote and keep scanning */
    }
    return NULL;
}

/* Copy the (string or bare) value for key into out (cap). Returns true if found.
 * Quoted values are unescaped for the handful of escapes we emit. */
static bool json_get_str(const char *buf, const char *key, char *out, size_t cap)
{
    const char *v = json_find_value(buf, key);
    if (!v || cap == 0) return false;
    size_t o = 0;
    if (*v == '"') {
        v++;
        while (*v && *v != '"' && o + 1 < cap) {
            if (*v == '\\' && v[1]) {
                v++;
                switch (*v) {
                case 'n': out[o++] = '\n'; break;
                case 'r': out[o++] = '\r'; break;
                case 't': out[o++] = '\t'; break;
                default:  out[o++] = *v;   break;  /* \" \\ \/ and the rest */
                }
                v++;
            } else {
                out[o++] = *v++;
            }
        }
    } else {
        while (*v && *v != ',' && *v != '}' && *v != ' ' && *v != '\t' &&
               *v != '\r' && *v != '\n' && o + 1 < cap) {
            out[o++] = *v++;
        }
    }
    out[o] = '\0';
    return true;
}

static bool json_get_int(const char *buf, const char *key, long *v)
{
    char tok[32];
    if (!json_get_str(buf, key, tok, sizeof tok)) return false;
    if (tok[0] == '\0') return false;
    char *end = NULL;
    long val = strtol(tok, &end, 10);
    if (end == tok) return false;
    *v = val;
    return true;
}

static bool json_get_u32(const char *buf, const char *key, uint32_t *v)
{
    char tok[32];
    if (!json_get_str(buf, key, tok, sizeof tok)) return false;
    if (tok[0] == '\0') return false;
    char *end = NULL;
    unsigned long val = strtoul(tok, &end, 10);
    if (end == tok) return false;
    *v = (uint32_t)val;
    return true;
}

static bool json_get_bool(const char *buf, const char *key, bool *v)
{
    char tok[8];
    if (!json_get_str(buf, key, tok, sizeof tok)) return false;
    if (strcmp(tok, "true") == 0 || strcmp(tok, "1") == 0)  { *v = true;  return true; }
    if (strcmp(tok, "false") == 0 || strcmp(tok, "0") == 0) { *v = false; return true; }
    return false;
}

/* ------------------------------------------------------------------ */
/* 3. per-client TX + lifecycle                                        */

static cclient *find_client(control_t *c, int fd)
{
    for (int i = 0; i < c->n; i++)
        if (c->cl[i].fd == fd && !c->cl[i].dead) return &c->cl[i];
    return NULL;
}

/* Append len bytes to cl->tx, growing (doubling) up to CONTROL_TX_CAP_MAX. If
 * the append would exceed the cap the client is marked dead (slow-reader drop —
 * the never-stall guarantee). */
static void tx_append(cclient *cl, const uint8_t *data, size_t len)
{
    if (cl->dead || len == 0) return;
    size_t need = cl->txlen + len;
    if (need > CONTROL_TX_CAP_MAX) { cl->dead = true; return; }
    if (need > cl->txcap) {
        size_t cap = cl->txcap ? cl->txcap : 1024;
        while (cap < need) cap *= 2;
        if (cap > CONTROL_TX_CAP_MAX) cap = CONTROL_TX_CAP_MAX;
        uint8_t *nb = realloc(cl->tx, cap);
        if (!nb) { cl->dead = true; return; }
        cl->tx = nb;
        cl->txcap = cap;
    }
    memcpy(cl->tx + cl->txlen, data, len);
    cl->txlen += len;
}

/* Try to drain cl->tx to the socket. On EAGAIN stop (caller polls POLLOUT); on
 * EPIPE / peer-close / other error mark dead; reset offsets when fully drained. */
static void tx_flush(cclient *cl)
{
    while (cl->txoff < cl->txlen) {
        ssize_t w = send(cl->fd, cl->tx + cl->txoff, cl->txlen - cl->txoff,
                         MSG_NOSIGNAL);
        if (w > 0) {
            cl->txoff += (size_t)w;
            continue;
        }
        if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            cl->full = true;
            return;             /* socket full — resume on POLLOUT */
        }
        cl->dead = true;        /* EPIPE / ECONNRESET / 0 / other  */
        return;
    }
    cl->txoff = cl->txlen = 0;  /* fully drained */
    cl->full = false;
    if (cl->want_close) cl->dead = true;   /* HTTP response sent -> close */
}

/* Frame writer for WebSocket (server->client, never masked). Wraps payload
 * [len] into a single frame (op: 1 = text, 2 = binary) appended to cl->tx. */
static void ws_send_frame(cclient *cl, int op, const uint8_t *payload, size_t len)
{
    uint8_t hdr[10];
    size_t hlen = 0;
    hdr[0] = (uint8_t)(0x80 | op);  /* FIN + text or binary */
    if (len < 126) {
        hdr[1] = (uint8_t)len;
        hlen = 2;
    } else if (len <= 0xFFFF) {
        hdr[1] = 0x7E;
        hdr[2] = (uint8_t)((len >> 8) & 0xFF);
        hdr[3] = (uint8_t)(len & 0xFF);
        hlen = 4;
    } else {
        hdr[1] = 0x7F;
        for (int i = 0; i < 8; i++)
            hdr[2 + i] = (uint8_t)((uint64_t)len >> (56 - 8 * i)) & 0xFF;
        hlen = 10;
    }
    tx_append(cl, hdr, hlen);
    tx_append(cl, payload, len);
}

/* Send a WS protocol PING (opcode 0x9, empty payload); a conforming browser auto-
 * replies with a PONG, which refreshes last_rx_ms so a passive (listen-only)
 * dashboard is not idle-reaped at CONTROL_IDLE_MS. */
static void ws_send_ping(cclient *cl)
{
    uint8_t f[2] = { 0x89, 0x00 };
    tx_append(cl, f, sizeof f);
}

/* Send one complete JSON object to a client: WS text frame (no trailing \n) or
 * a '\n'-terminated line for the raw protocol. */
static void ctrl_send_json(cclient *cl, const char *json)
{
    size_t len = strlen(json);
    if (cl->ws) {
        ws_send_frame(cl, 1, (const uint8_t *)json, len);
    } else {
        tx_append(cl, (const uint8_t *)json, len);
        tx_append(cl, (const uint8_t *)"\n", 1);
    }
}

static void broadcast_json(control_t *c, const char *json)
{
    /* Events are OPEN telemetry (same as the snapshot every client gets on connect),
     * so fan out to every connected client — NOT just authed (admin) ones. Auth gates
     * privileged COMMANDS, not receiving telemetry. */
    for (int i = 0; i < c->n; i++) {
        cclient *cl = &c->cl[i];
        if (cl->dead || cl->ws_handshaking) continue;
        ctrl_send_json(cl, json);
    }
}

static void remote_end(control_t *c, cclient *cl);

/* Remove every dead client: close fd, free tx, compact the array. Safe to call
 * any time (lookups elsewhere are by fd). */
static void reap_dead(control_t *c)
{
    /* First what hangs on them: a key that is down is let go. The others are told of that, and one of them can turn out
     * to be too slow then: from the start again. */
    for (int i = 0; i < c->n; i++)
        if (c->cl[i].dead && c->cl[i].remote) {
            remote_end(c, &c->cl[i]);
            i = -1;
        }
    int w = 0;
    for (int i = 0; i < c->n; i++) {
        if (c->cl[i].dead) {
            if (c->cl[i].fd >= 0) close(c->cl[i].fd);
            free(c->cl[i].tx);
            continue;
        }
        if (w != i) c->cl[w] = c->cl[i];
        w++;
    }
    c->n = w;
}

/* ------------------------------------------------------------------ */
/* 5. snapshot + hello builders (forward-declared; used by accept)     */

#define SNAP_MAX 40960      /* ten links with all they can have, and the rest */
static void build_snapshot(control_t *c, const char *id, char *out, size_t cap);
static void send_hello_and_state(control_t *c, cclient *cl);

/* ------------------------------------------------------------------ */
/* 4. WebSocket handshake                                              */

/* Case-insensitive search for needle in haystack[hlen]. Returns a pointer to
 * the match or NULL. */
static const char *memcasestr(const char *hay, size_t hlen, const char *needle)
{
    size_t nlen = strlen(needle);
    if (nlen == 0 || nlen > hlen) return NULL;
    for (size_t i = 0; i + nlen <= hlen; i++) {
        size_t j = 0;
        for (; j < nlen; j++)
            if (tolower((unsigned char)hay[i + j]) != tolower((unsigned char)needle[j]))
                break;
        if (j == nlen) return hay + i;
    }
    return NULL;
}

/* Complete the WebSocket upgrade once the full header block is in cl->rx.
 * Returns true on success (handshake reply queued, cl->ws set), false to drop. */
static bool ws_do_handshake(control_t *c, cclient *cl)
{
    const char *buf = (const char *)cl->rx;
    size_t blen = cl->rxlen;

    const char *kp = memcasestr(buf, blen, "Sec-WebSocket-Key:");
    if (!kp) return false;
    kp += strlen("Sec-WebSocket-Key:");
    while (kp < buf + blen && (*kp == ' ' || *kp == '\t')) kp++;
    char key[64];
    size_t kl = 0;
    while (kp < buf + blen && *kp != '\r' && *kp != '\n' && kl + 1 < sizeof key)
        key[kl++] = *kp++;
    key[kl] = '\0';
    /* trim trailing whitespace */
    while (kl > 0 && (key[kl - 1] == ' ' || key[kl - 1] == '\t')) key[--kl] = '\0';
    if (kl == 0) return false;

    /* accept = base64( SHA1( key + GUID ) ) */
    char concat[128];
    int cn = snprintf(concat, sizeof concat,
                      "%s258EAFA5-E914-47DA-95CA-C5AB0DC85B11", key);
    if (cn <= 0 || cn >= (int)sizeof concat) return false;

    unsigned char dig[20];
    unsigned int  dl = 0;
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    bool ok = md &&
              EVP_DigestInit_ex(md, EVP_sha1(), NULL) &&
              EVP_DigestUpdate(md, concat, (size_t)cn) &&
              EVP_DigestFinal_ex(md, dig, &dl) && dl == 20;
    if (md) EVP_MD_CTX_free(md);
    if (!ok) return false;

    char accept[64];
    int an = EVP_EncodeBlock((unsigned char *)accept, dig, 20);  /* 28 chars */
    if (an <= 0 || an >= (int)sizeof accept) return false;
    accept[an] = '\0';

    char resp[256];
    int rn = snprintf(resp, sizeof resp,
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Accept: %s\r\n\r\n", accept);
    if (rn <= 0 || rn >= (int)sizeof resp) return false;

    cl->ws = true;
    cl->ws_handshaking = false;
    cl->rxlen = 0;                  /* drop the consumed HTTP request */
    tx_append(cl, (const uint8_t *)resp, (size_t)rn);
    send_hello_and_state(c, cl);   /* open connection: hello+snapshot immediately */
    return true;
}

/* ------------------------------------------------------------------ */
/* 6. command dispatch                                                 */

/* Find the link index for a DTMF slot digit (inverse of engine_slot_for_link).
 * Returns -1 if no configured link maps to that slot. Also fills *type when a
 * link is found and type != NULL. */
static int link_for_slot(control_t *c, int slot, slot_type_t *type)
{
    int n = engine_n_links(c->eng);
    for (int i = 0; i < n; i++) {
        if (engine_slot_for_link(c->eng, i) == slot) {
            if (type) {
                slot_type_t t = SLOT_EMPTY;
                engine_link_info(c->eng, i, &t, NULL, NULL, NULL, NULL);
                *type = t;
            }
            return i;
        }
    }
    if (type) *type = SLOT_EMPTY;
    return -1;
}

/* A digit is only a place: after a change of [slots], or of where a link goes, it leads elsewhere. Who saved a button before
 * that says what was meant: link, the link's token, dest, where it went. On EchoLink target is a node number, or call a
 * callsign. A button made from an alias of before says alias, the callsign its code stood for: the aliases of the links are
 * retired (config.h), and that code is a node number now, another station. Why nothing may be selected for this request;
 * NULL: it is that link, or the request says nothing about it. */
static const char *not_meant(control_t *c, const char *buf, int slot)
{
    char want[32], goes[CFG_DEST_LEN], token[32], call[24] = "";
    const char *dest = "";
    slot_type_t t;
    if (!json_get_str(buf, "link", want, sizeof want)) return NULL;
    int i = slot >= 0 ? link_for_slot(c, slot, &t) : -1;        /* (-1 is what a link without a digit says) */
    if (!json_get_str(buf, "dest", goes, sizeof goes) || !engine_link_id(c->eng, i, token, sizeof token, &dest) ||
        strcmp(token, want) != 0 || strcmp(dest, goes) != 0)
        return "nothing was selected: there is another link than the one this button is for";
    if (t != SLOT_ECHOLINK || (json_get_str(buf, "call", call, sizeof call) && call[0])) return NULL;
    return json_get_str(buf, "alias", call, sizeof call) && call[0]
        ? "nothing was selected: that number is another station than the one this button is for" : NULL;
}

/* Of a talker that is told: its DMR id and what it said it is (BrandMeister; each left out when there is none), and
 * "update" when this is more of who the same over is (an alias that came late): the client changes what it showed. */
static void talker_more(char *out, size_t cap, uint32_t dmr, const char *alias, bool update)
{
    char a[2 * ENGINE_ALIAS_LEN + 8];
    json_escape(a, sizeof a, alias ? alias : "");
    int o = snprintf(out, cap, "%s", "");
    if (dmr)    o += snprintf(out + o, cap - (size_t)o, "\"dmr_id\":%u,", dmr);
    if (a[0])   o += snprintf(out + o, cap - (size_t)o, "\"alias\":\"%s\",", a);
    if (update) snprintf(out + o, cap - (size_t)o, "\"update\":true,");
}

/* Reply envelopes. id may be ""; the field is always emitted for symmetry. */
static void reply_ok(cclient *cl, const char *id, const char *result_obj)
{
    char idesc[64];
    json_escape(idesc, sizeof idesc, id ? id : "");
    const char *r = result_obj ? result_obj : "{}";
    /* Size the envelope to the payload: a get_state snapshot can be several KB,
     * far past any fixed stack buffer — a fixed buf[] would silently truncate. */
    size_t need = strlen(idesc) + strlen(r) + 48;   /* envelope overhead + NUL */
    char *buf = malloc(need);
    if (!buf) { cl->dead = true; return; }
    snprintf(buf, need, "{\"id\":\"%s\",\"ok\":true,\"result\":%s}", idesc, r);
    ctrl_send_json(cl, buf);
    free(buf);
}

static void reply_err(cclient *cl, const char *id, const char *reason)
{
    char idesc[64], resc[128], buf[256];
    json_escape(idesc, sizeof idesc, id ? id : "");
    json_escape(resc, sizeof resc, reason ? reason : "error");
    snprintf(buf, sizeof buf, "{\"id\":\"%s\",\"ok\":false,\"error\":\"%s\"}",
             idesc, resc);
    ctrl_send_json(cl, buf);
}

/* ---- who may listen ----
 * To look is free here; to listen is not. The unit's setup pages, which know who is signed in, leave a ticket on the
 * Radio page's socket (radioctl.c) that is good for one start within TICKET_MS, and give its number to that page only. A
 * client that logged in here (`auth`) needs none. To talk as well (`remote`) takes a ticket of its own kind: one for
 * listening does not open that. */

static bool ticket_put(control_t *c, const char *id, bool remote)
{
    if (strlen(id) != 32) return false;
    int at = 0;
    for (int i = 1; i < TICKETS; i++) if (c->ticket[i].until < c->ticket[at].until) at = i;   /* a free one, or the oldest */
    memcpy(c->ticket[at].id, id, 33);
    c->ticket[at].until  = mono_ms() + TICKET_MS;
    c->ticket[at].remote = remote;
    return true;
}
bool control_ticket(control_t *c, const char *id)        { return c && c->audio && ticket_put(c, id, false); }
bool control_remote_ticket(control_t *c, const char *id) { return c && c->remote && ticket_put(c, id, true); }

/* Is this one of them? Then that was its one time. */
static bool ticket_take(control_t *c, const char *id, bool remote)
{
    bool good = false;
    uint64_t now = mono_ms();
    for (int i = 0; i < TICKETS && strlen(id) == 32; i++)
        if (now < c->ticket[i].until && c->ticket[i].remote == remote && ct_memcmp(c->ticket[i].id, id, 32) == 0) {
            c->ticket[i].until = 0;
            good = true;
        }
    return good;
}

/* listen {on, src:"in"|"out"|"auto", ticket?}: whatever comes of it, what this client listened to before is over first. */
static void do_listen(control_t *c, cclient *cl, const char *buf, const char *id)
{
    bool on = false;
    char src[8] = "", ticket[40] = "", res[96];
    if (!json_get_bool(buf, "on", &on)) { reply_err(cl, id, "missing on"); return; }
    cl->listen.on = false;
    if (!on) { reply_ok(cl, id, "{}"); return; }
    json_get_str(buf, "src", src, sizeof src);
    json_get_str(buf, "ticket", ticket, sizeof ticket);
    int n = 0;
    for (int i = 0; i < c->n; i++) n += !c->cl[i].dead && c->cl[i].listen.on;
    int which = !strcmp(src, "in") ? LISTEN_IN : !strcmp(src, "out") ? LISTEN_OUT : !strcmp(src, "auto") ? LISTEN_AUTO : -1;
    const char *why = which < 0                                     ? "missing src"
                    : !c->audio                                     ? "no audio"
                    : !cl->ws                                       ? "only over a WebSocket"
                    : !cl->authed && !ticket_take(c, ticket, false) ? "not allowed: sign in"
                    : n >= LISTEN_MAX                               ? "too many listen already" : NULL;
    if (why) { reply_err(cl, id, why); return; }
    c->streams = c->streams % 0xFFFF + 1;
    cl->listen = (listen_t){ .on = true, .src = which, .stream = c->streams };
    snprintf(res, sizeof res, "{\"stream\":%u,\"src\":\"%s\",\"rate\":%d}", c->streams, src, c->cfg->audio.sample_rate);
    reply_ok(cl, id, res);
}

/* ---- who is on the channel from here (remote.h; docs/API.md, 7.2) ----
 * The sessions, the key and the sound are remote.c's. Here is who may have one, on which WebSocket it is, and the way
 * to that: every session is found by its number, never by a pointer into c->cl[]. */

static cclient *remote_client(control_t *c, uint16_t session)
{
    for (int i = 0; session && i < c->n; i++)
        if (c->cl[i].remote == session && !c->cl[i].dead) return &c->cl[i];
    return NULL;
}
static void remote_text(void *to, uint16_t session, const char *json)
{
    cclient *cl = remote_client(to, session);
    if (cl) ctrl_send_json(cl, json);
}
static void remote_binary(void *to, uint16_t session, const uint8_t *frame, size_t len)
{
    cclient *cl = remote_client(to, session);
    if (cl) ws_send_frame(cl, 2, frame, len);
}

void control_set_radio(control_t *c, radio_mgr_t *mgr)
{
    const remote_out_t out = { c, remote_text, remote_binary };
    if (c && !c->remote) c->remote = remote_new(c->cfg, c->eng, mgr, &out);
}
bool control_remote_keyed(const control_t *c) { return c && remote_keyed(c->remote); }
void control_on_radio_rx(control_t *c, const uint8_t *opus, int len) { if (c) remote_rx(c->remote, opus, len); }

static void remote_end(control_t *c, cclient *cl)
{
    uint16_t session = cl->remote;
    cl->remote = 0;                 /* whatever comes of it, this client is told no more of it */
    remote_close(c->remote, session);
}

/* remote {on, hear?, ticket?}: whatever comes of it, the session that this client had before is over first. */
static void do_remote(control_t *c, cclient *cl, const char *buf, const char *id)
{
    bool on = false, hear = true;
    char ticket[40] = "", res[160];
    if (!json_get_bool(buf, "on", &on)) { reply_err(cl, id, "missing on"); return; }
    remote_end(c, cl);
    if (!on) { reply_ok(cl, id, "{}"); return; }
    json_get_bool(buf, "hear", &hear);
    json_get_str(buf, "ticket", ticket, sizeof ticket);
    const char *why = !c->remote                                   ? "no radio"
                    : !cl->ws                                      ? "only over a WebSocket"
                    : !cl->authed && !ticket_take(c, ticket, true) ? "not allowed: sign in"
                    : !(cl->remote = remote_open(c->remote, hear)) ? "too many remote sessions already" : NULL;
    if (why) { reply_err(cl, id, why); return; }
    snprintf(res, sizeof res, "{\"session\":%u,\"codec\":\"opus\",\"rate\":16000,\"channels\":1,\"frame_ms\":20,"
             "\"max_bytes\":%d,\"ahead\":%d}", cl->remote, AH_MAX_OPUS, REMOTE_AHEAD);
    reply_ok(cl, id, res);
    remote_look(c->remote);         /* and who has the channel now */
}

/* ptt {on}: only on the WebSocket of a session, and only who is signed in has one. */
static void do_ptt(control_t *c, cclient *cl, const char *buf, const char *id)
{
    bool on = false;
    const char *why = !json_get_bool(buf, "on", &on) ? "missing on"
                    : !cl->remote                    ? (cl->authed ? "no session: remote first" : "not allowed: sign in")
                    : remote_ptt(c->remote, cl->remote, on);
    if (why) reply_err(cl, id, why);
    else     reply_ok(cl, id, on ? "{\"granted\":true}" : "{}");
    remote_look(c->remote);
}

/* heard {stream, n}: block n and all before it are there. No more than LISTEN_AHEAD are ever on their way.
 * heard {session, seq}: the same of what a remote session hears. */
static void do_heard(control_t *c, cclient *cl, const char *buf)
{
    uint32_t stream = 0, n = 0;
    listen_t *l = &cl->listen;
    if (cl->remote && json_get_u32(buf, "session", &stream) && json_get_u32(buf, "seq", &n)) {
        if (stream == cl->remote && n <= 0xFFFF) remote_heard(c->remote, cl->remote, (uint16_t)n);
        return;
    }
    if (!l->on || !json_get_u32(buf, "stream", &stream) || !json_get_u32(buf, "n", &n) || stream != l->stream ||
        n - l->heard > l->sent - l->heard)          /* none that was not sent */
        return;
    l->heard = n;
    l->since = mono_ms();
}

/* Serialise the live config (or one section) with secrets redacted. v1 covers
 * the sections a dashboard needs; unknown sections yield {}. */
/* Bounded append into a buffer. snprintf returns the WOULD-BE length, so a naive
 * `off += snprintf(...)` runs `off` past the buffer once it fills, and the next
 * `size - off` underflows (size_t) into a huge value -> out-of-bounds write that
 * corrupts adjacent stack data. This clamps `off` so it can never exceed `size`. */
#define JAPPEND(buf, size, off, ...) do {                              \
    if ((off) < (size)) {                                              \
        int _n = snprintf((buf) + (off), (size) - (off), __VA_ARGS__); \
        (off) = (_n > 0) ? (off) + (size_t)_n : (off);                 \
        if ((off) >= (size)) (off) = (size) - 1;                       \
    }                                                                  \
} while (0)

static void build_config(control_t *c, const char *section, char *out, size_t cap)
{
    const config_t *cfg = c->cfg;
    const audio_config_t *a = &cfg->audio;
    const node_config_t  *nd = &cfg->node;
    bool all = (!section || section[0] == '\0');

    /* Exposed sections: node, audio, control (password redacted). Other sections'
     * secrets (auth_key/passphrase/password) are never serialised. */
    char nodebuf[900] = "", audiobuf[512] = "", ctrlbuf[160] = "", radiobuf[768] = "";
    if (all || strcmp(section, "node") == 0) {
        char cs[64], sy[64], lo[192], la[48], ln[48], gr[32], em[192];
        json_escape(cs, sizeof cs, nd->callsign);
        json_escape(sy, sizeof sy, nd->sysop);
        json_escape(lo, sizeof lo, nd->location);
        json_escape(la, sizeof la, nd->latitude);
        json_escape(ln, sizeof ln, nd->longitude);
        json_escape(gr, sizeof gr, nd->locator);
        json_escape(em, sizeof em, nd->cert_email);
        snprintf(nodebuf, sizeof nodebuf,
                 "\"node\":{\"callsign\":\"%s\",\"sysop\":\"%s\",\"location\":\"%s\","
                 "\"latitude\":\"%s\",\"longitude\":\"%s\",\"locator\":\"%s\",\"cert_email\":\"%s\","
                 "\"linger_sec\":%d}",
                 cs, sy, lo, la, ln, gr, em, nd->linger_sec);
    }
    if (all || strcmp(section, "audio") == 0) {
        snprintf(audiobuf, sizeof audiobuf,
                 "\"audio\":{\"auto_duck\":%s,\"auto_duck_pct\":%d,"
                 "\"roger_beep\":%s,\"roger_beep_min_sec\":%d,"
                 "\"output_delay_ms\":%d,\"trim_end_ms\":%d}",
                 a->auto_duck ? "true" : "false", a->auto_duck_pct,
                 a->roger_beep ? "true" : "false", a->roger_beep_min_ms / 1000,
                 a->output_delay_ms, a->trim_end_ms);
    }
    if (all || strcmp(section, "control") == 0) {
        char un[64]; json_escape(un, sizeof un, cfg->control.username);
        snprintf(ctrlbuf, sizeof ctrlbuf,
                 "\"control\":{\"username\":\"%s\",\"password\":\"***\"}", un);
    }
    if ((all || strcmp(section, "radio") == 0) && cfg->n_radios > 0) {
        const radio_config_t *r = &cfg->radios[0];
        const char *ctr = r->ctcss_rx ? sa818_ctcss_str(r->ctcss_rx) : "off";
        const char *ctt = r->ctcss_tx ? sa818_ctcss_str(r->ctcss_tx) : "off";
        /* the chip's CTCSS tone list (index 1..N-1; 0 = off) for the dropdowns */
        char opts[400]; size_t oo = 0;
        for (int i = 1; i < SA818_CTCSS_COUNT; i++) {
            const char *s = sa818_ctcss_str(i);
            if (!s || oo + 12 >= sizeof opts) break;
            oo += (size_t)snprintf(opts + oo, sizeof opts - oo, "%s\"%s\"", oo ? "," : "", s);
        }
        const char *bands = r->band == BAND_VHF ? "vhf" : r->band == BAND_UHF ? "uhf" : "auto";
        uint32_t lo, hi;
        config_radio_bounds(r, &lo, &hi);           /* what the Radio page may set */
        snprintf(radiobuf, sizeof radiobuf,
                 "\"radio\":{\"freq_rx\":\"%.4f\",\"freq_tx\":\"%.4f\",\"band\":\"%s\","
                 "\"min_hz\":%u,\"max_hz\":%u,\"own_limits\":%s,"
                 "\"bandwidth\":\"%s\",\"ctcss_rx\":\"%s\",\"ctcss_tx\":\"%s\","
                 "\"smeter_notenna2\":%s,\"smeter_rssi_lo\":%d,\"smeter_rssi_hi\":%d,"
                 "\"ctcss_options\":[%s]}",
                 r->freq_rx_hz / 1e6, r->freq_tx_hz / 1e6, bands,
                 lo, hi, r->freq_min_hz || r->freq_max_hz ? "true" : "false",
                 r->bandwidth ? "wide" : "narrow",
                 ctr ? ctr : "off", ctt ? ctt : "off",
                 r->smeter_notenna2 ? "true" : "false", r->smeter_rssi_lo, r->smeter_rssi_hi,
                 opts);
    }

    /* networks: the editable per-backend endpoints + TG/monitor lists (Links tab).
     * Secrets (auth_key/passphrase/password) are NEVER included. Only configured/
     * enabled backends appear. */
    char netbuf[26000] = "", slotbuf[640] = "";
    if (all || strcmp(section, "networks") == 0) {
        size_t no = 0;
        JAPPEND(netbuf, sizeof netbuf, no, "\"networks\":{");
        bool nf = true;
        /* reflectors 0..9 — shown even when empty so the operator can add one
         * ([reflector], [reflector2]..[reflector10]) */
        for (int i = 0; i < CFG_MAX_REFLECTORS; i++) {
            const reflector_config_t *r = config_reflector((config_t *)cfg, i);
            if (!r) continue;
            char rnm[16];
            if (i == 0) snprintf(rnm, sizeof rnm, "reflector");
            else        snprintf(rnm, sizeof rnm, "reflector%d", i + 1);
            char nm[64], dm[192], ho[300], mt[300], sd[300], un[64];
            json_escape(nm, sizeof nm, r->name);   json_escape(dm, sizeof dm, r->domain);
            json_escape(ho, sizeof ho, r->host);   json_escape(mt, sizeof mt, r->monitor_tgs);
            json_escape(sd, sizeof sd, r->state_dir); json_escape(un, sizeof un, r->username);
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"%s\":{\"kind\":\"svxlink\",\"name\":\"%s\",\"domain\":\"%s\",\"host\":\"%s\","
                "\"port\":%d,\"username\":\"%s\",\"auth_mode\":\"%s\",\"auth_key\":\"%s\","
                "\"default_tg\":%u,\"monitor_tgs\":\"%s\",\"state_dir\":\"%s\"}",
                nf ? "" : ",", rnm, nm, dm, ho, r->port, un,
                r->auth_mode == AUTH_CERT ? "cert" : "authkey", r->auth_key[0] ? "***" : "",
                r->default_tg, mt, sd);
            nf = false;
        }
        {   /* brandmeister */
            const brandmeister_config_t *b = &cfg->brandmeister;
            char cs[64], mh[192], de[80], ur[192], mt[300];
            json_escape(cs, sizeof cs, b->callsign);   json_escape(mh, sizeof mh, b->master_host);
            json_escape(de, sizeof de, b->description); json_escape(ur, sizeof ur, b->url);
            json_escape(mt, sizeof mt, b->monitor_tgs);
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"brandmeister\":{\"kind\":\"brandmeister\",\"enabled\":%s,\"callsign\":\"%s\","
                "\"radio_id\":%u,\"node\":%u,\"passphrase\":\"%s\",\"master_host\":\"%s\",\"master_port\":%d,"
                "\"color_code\":%d,\"slot\":%d,\"power\":%d,\"description\":\"%s\",\"url\":\"%s\","
                "\"default_tg\":%u,\"monitor_tgs\":\"%s\",\"tx_level\":%d}",
                nf ? "" : ",", b->enabled ? "true" : "false", cs, b->radio_id, b->node_id,
                b->passphrase[0] ? "***" : "", mh, b->master_port, b->color_code, b->slot, b->power,
                de, ur, b->default_tg, mt, b->tx_level);
            nf = false;
        }
        {   /* allstar */
            const allstar_config_t *as = &cfg->allstar;
            char cs[64], rh[192];
            json_escape(cs, sizeof cs, as->callsign); json_escape(rh, sizeof rh, as->register_host);
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"allstar\":{\"kind\":\"allstar\",\"enabled\":%s,\"node\":%u,\"callsign\":\"%s\","
                "\"password\":\"%s\",\"register_host\":\"%s\",\"register_port\":%d,\"bind_port\":%d,"
                "\"default_node\":%u}",
                nf ? "" : ",", as->enabled ? "true" : "false", as->node, cs,
                as->password[0] ? "***" : "", rh, as->register_port, as->bind_port, as->default_node);
            nf = false;
        }
        /* dstar, dstar2..dstar10 — DCS links ONE module per connection, no monitor list */
        for (int i = 0; i < CFG_MAX_DSTAR; i++) {
            const dstar_config_t *d = config_dstar((config_t *)cfg, i);
            if (!d) continue;
            char dnm[16];
            if (i == 0) snprintf(dnm, sizeof dnm, "dstar");
            else        snprintf(dnm, sizeof dnm, "dstar%d", i + 1);
            char ho[192], rf[32], cs[64], su[16];
            char md[2] = { d->module, 0 }, lm[2] = { d->local_module, 0 };   /* "" when unset */
            json_escape(ho, sizeof ho, d->host);   json_escape(rf, sizeof rf, d->reflector);
            json_escape(cs, sizeof cs, d->callsign); json_escape(su, sizeof su, d->my_suffix);
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"%s\":{\"kind\":\"dstar\",\"enabled\":%s,\"host\":\"%s\",\"port\":%d,"
                "\"reflector\":\"%s\",\"module\":\"%s\",\"local_module\":\"%s\",\"callsign\":\"%s\","
                "\"my_suffix\":\"%s\",\"default_tg\":%u,\"tx_level\":%d}",
                nf ? "" : ",", dnm, d->enabled ? "true" : "false", ho, d->port, rf, md, lm, cs, su,
                d->default_tg, d->tx_level);
            nf = false;
        }
        {   /* echolink */
            const echolink_config_t *e = &cfg->echolink;
            char cs[64], nm[64], de[64], dh[192], dc[64];
            json_escape(cs, sizeof cs, e->callsign);   json_escape(nm, sizeof nm, e->name);
            json_escape(de, sizeof de, e->description); json_escape(dh, sizeof dh, e->directory_host);
            json_escape(dc, sizeof dc, e->default_call);
            /* node (the hotspot's own EchoLink node #) is unused — login is by
             * callsign. default_node is superseded by default_call. Both dropped
             * from the UI; the parser still accepts them in legacy configs. */
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"echolink\":{\"kind\":\"echolink\",\"enabled\":%s,\"callsign\":\"%s\","
                "\"password\":\"%s\",\"name\":\"%s\",\"description\":\"%s\",\"directory_host\":\"%s\","
                "\"directory_port\":%d,\"bind_port\":%d,\"allow_inbound\":%s,"
                "\"default_call\":\"%s\"}",
                nf ? "" : ",", e->enabled ? "true" : "false", cs, e->password[0] ? "***" : "",
                nm, de, dh, e->directory_port, e->bind_port, e->allow_inbound ? "true" : "false",
                dc);
            nf = false;
        }
        /* fusion, fusion2..fusion10 */
        for (int i = 0; i < CFG_MAX_YSF; i++) {
            const ysf_config_t *y = config_ysf((config_t *)cfg, i);
            if (!y) continue;
            char ynm[16];
            if (i == 0) snprintf(ynm, sizeof ynm, "fusion");
            else        snprintf(ynm, sizeof ynm, "fusion%d", i + 1);
            char ho[192], cs[64], nm[64], mt[300], dtg[16];
            json_escape(ho, sizeof ho, y->host);   json_escape(cs, sizeof cs, y->callsign);
            json_escape(nm, sizeof nm, y->name);   json_escape(mt, sizeof mt, y->monitor_tgs);
            if (y->default_tg == YSF_ROOM_NONE) snprintf(dtg, sizeof dtg, "none");
            else snprintf(dtg, sizeof dtg, "%u", y->default_tg);
            JAPPEND(netbuf, sizeof netbuf, no,
                "%s\"%s\":{\"kind\":\"fusion\",\"enabled\":%s,\"host\":\"%s\",\"port\":%d,"
                "\"callsign\":\"%s\",\"name\":\"%s\",\"default_tg\":\"%s\",\"monitor_tgs\":\"%s\","
                "\"tx_level\":%d}",
                nf ? "" : ",", ynm, y->enabled ? "true" : "false", ho, y->port, cs, nm, dtg, mt,
                y->tx_level);
            nf = false;
        }
        JAPPEND(netbuf, sizeof netbuf, no, "}");
    }
    if (all || strcmp(section, "slots") == 0) {
        size_t so = 0;
        JAPPEND(slotbuf, sizeof slotbuf, so, "\"slots\":[");
        for (int d = 0; d < 10; d++) {
            char tok[32]; config_slot_token(&cfg->slots[d], tok, sizeof tok);
            JAPPEND(slotbuf, sizeof slotbuf, so,
                "%s{\"slot\":%d,\"target\":\"%s\",\"priority\":%d}",
                d ? "," : "", d, tok, cfg->slots[d].priority);
        }
        JAPPEND(slotbuf, sizeof slotbuf, so, "]");
    }

    /* join the non-empty section objects with commas */
    const char *parts[] = { nodebuf, audiobuf, ctrlbuf, radiobuf, netbuf, slotbuf };
    size_t o = 0;
    JAPPEND(out, cap, o, "{");
    bool first = true;
    for (int i = 0; i < (int)(sizeof parts / sizeof parts[0]); i++) {
        if (!parts[i][0]) continue;
        JAPPEND(out, cap, o, "%s%s", first ? "" : ",", parts[i]);
        first = false;
    }
    JAPPEND(out, cap, o, "}");
}

/* Apply one config key IN MEMORY (+ live where the reader re-reads cfg/audio).
 * Sets *live (true = took effect now; false = needs a restart) and `vtok` (the
 * value in native JSON type for the "config" event, secrets redacted). Returns
 * false for an unknown section/key. The CALLER persists to disk + broadcasts.
 * Readers: the audio THREAD keeps a private copy (auto_duck* go via audio_set_*);
 * the ENGINE borrows the same const config_t (roger_beep + trim_end live); the auth
 * gate reads control fields live; node fields + output_delay_ms need a restart. */
static bool apply_set_config(control_t *c, const char *section, const char *key,
                             const char *value, bool *live, char *vtok, size_t vcap)
{
    config_t *cfg = (config_t *)c->cfg;
    if (!section || !value) return false;
    *live = false;
    snprintf(vtok, vcap, "null");
    long iv = 0;
    bool have_i = (sscanf(value, "%ld", &iv) == 1);
    bool bv = (value[0] == 't' || value[0] == 'T' || value[0] == '1');

    if (strcmp(section, "audio") == 0) {
        if (strcmp(key, "auto_duck_pct") == 0 && have_i) {
            if (iv < 0) iv = 0;
            if (iv > 100) iv = 100;
            cfg->audio.auto_duck_pct = (int)iv; audio_set_auto_duck_pct(c->audio, (int)iv);
            snprintf(vtok, vcap, "%d", (int)iv); *live = true;
        } else if (strcmp(key, "auto_duck") == 0) {
            cfg->audio.auto_duck = bv; audio_set_auto_duck(c->audio, bv);
            snprintf(vtok, vcap, "%s", bv ? "true" : "false"); *live = true;
        } else if (strcmp(key, "roger_beep") == 0) {
            cfg->audio.roger_beep = bv; snprintf(vtok, vcap, "%s", bv ? "true" : "false"); *live = true;
        } else if ((strcmp(key, "roger_beep_min_sec") == 0 || strcmp(key, "roger_beep_min_ms") == 0) && have_i) {
            if (iv < 0) iv = 0;
            cfg->audio.roger_beep_min_ms = (strcmp(key, "roger_beep_min_sec") == 0) ? (int)iv * 1000 : (int)iv;
            snprintf(vtok, vcap, "%ld", iv); *live = true;
        } else if (strcmp(key, "trim_end_ms") == 0 && have_i) {
            if (iv < 0) iv = 0;
            cfg->audio.trim_end_ms = (int)iv;
            snprintf(vtok, vcap, "%d", (int)iv); *live = true;
        } else if (strcmp(key, "output_delay_ms") == 0 && have_i) {
            if (iv < 0) iv = 0;
            cfg->audio.output_delay_ms = (int)iv;
            snprintf(vtok, vcap, "%d", (int)iv); *live = false;   /* delay line sized at boot */
        } else return false;
        return true;
    }
    if (strcmp(section, "control") == 0) {
        if (strcmp(key, "username") == 0)      snprintf(cfg->control.username, sizeof cfg->control.username, "%s", value);
        else if (strcmp(key, "password") == 0) snprintf(cfg->control.password, sizeof cfg->control.password, "%s", value);
        else return false;
        snprintf(vtok, vcap, "\"***\"");   /* never echo credentials over the event bus */
        *live = true;   /* the auth gate reads control.* live (next login uses it) */
        return true;
    }
    if (strcmp(section, "radio") == 0 && cfg->n_radios > 0) {
        radio_config_t *r = &cfg->radios[0];   /* the hotspot radio */
        if (strcmp(key, "freq_rx") == 0 || strcmp(key, "freq_tx") == 0) {
            double mhz = atof(value);
            if (!((mhz >= 134.0 && mhz <= 174.0) || (mhz >= 400.0 && mhz <= 480.0)))
                return false;   /* SA818 VHF (134-174) / UHF (400-480) bands only */
            uint32_t hz = (uint32_t)(mhz * 1e6 + 0.5);
            if (key[5] == 'r') r->freq_rx_hz = hz; else r->freq_tx_hz = hz;
            char e[64]; json_escape(e, sizeof e, value);
            snprintf(vtok, vcap, "\"%s\"", e);
        } else if (strcmp(key, "band") == 0) {
            if      (!strcasecmp(value, "auto")) r->band = BAND_AUTO;
            else if (!strcasecmp(value, "vhf"))  r->band = BAND_VHF;
            else if (!strcasecmp(value, "uhf"))  r->band = BAND_UHF;
            else return false;
            snprintf(vtok, vcap, "\"%s\"", r->band == BAND_VHF ? "vhf" : r->band == BAND_UHF ? "uhf" : "auto");
        } else if (strcmp(key, "bandwidth") == 0) {
            int bw = !strcasecmp(value, "wide") ? 1 : !strcasecmp(value, "narrow") ? 0 : atoi(value);
            r->bandwidth = bw ? 1 : 0;
            snprintf(vtok, vcap, "\"%s\"", r->bandwidth ? "wide" : "narrow");
        } else if (strcmp(key, "ctcss_rx") == 0 || strcmp(key, "ctcss_tx") == 0) {
            int t = sa818_ctcss_parse(value);
            if (t < 0) return false;
            if (key[6] == 'r') r->ctcss_rx = t; else r->ctcss_tx = t;
            snprintf(vtok, vcap, "\"%s\"", t ? sa818_ctcss_str(t) : "off");
        } else if (strcmp(key, "smeter_notenna2") == 0) {
            /* dashboard S-meter calibration — display only, applied client-side,
             * so it takes effect immediately (no SA818 reprogram / restart). */
            r->smeter_notenna2 = bv;
            snprintf(vtok, vcap, "%s", bv ? "true" : "false");
            *live = true; return true;
        } else if ((strcmp(key, "smeter_rssi_lo") == 0 || strcmp(key, "smeter_rssi_hi") == 0) && have_i) {
            if (iv < 0) iv = 0;
            if (iv > 255) iv = 255;
            if (key[12] == 'l') r->smeter_rssi_lo = (int)iv; else r->smeter_rssi_hi = (int)iv;
            snprintf(vtok, vcap, "%ld", iv);
            *live = true; return true;
        } else return false;
        *live = false;   /* the SA818 is programmed at startup -> restart to apply */
        return true;
    }

    /* node.linger_sec is read live by the engine (linger_arm), so it applies on the
     * next TG select/follow with no restart — flag it live (still persisted below).
     * The caller has seen to it that it is one (linger_of). */
    if (strcmp(section, "node") == 0 && strcmp(key, "linger_sec") == 0) {
        cfg->node.linger_sec = (int)iv;
        snprintf(vtok, vcap, "%ld", iv);
        *live = true;
        return true;
    }

    /* ---- Links tab: node identity + network backends + [slots]. Every key is
     * routed through the file parser (config_apply_kv) so ALL config keys are
     * settable without re-listing them here. All restart-required; secrets are
     * settable but redacted in the config event (and in get_config). ---- */
    bool is_net = !strcmp(section, "node") || !strcmp(section, "slots") ||
                  !strcmp(section, "brandmeister") || !strcmp(section, "allstar") ||
                  !strcmp(section, "echolink");
    if (!is_net) {   /* numbered backends: reflector<N>, dstar<N>/ds<N>, fusion<N>/ysf<N> */
        int idx;
        if      ((idx = config_section_index(section, "reflector")) >= 0 && idx < CFG_MAX_REFLECTORS) is_net = true;
        else if (((idx = config_section_index(section, "dstar")) >= 0 ||
                  (idx = config_section_index(section, "ds")) >= 0) && idx < CFG_MAX_DSTAR) is_net = true;
        else if (((idx = config_section_index(section, "fusion")) >= 0 ||
                  (idx = config_section_index(section, "ysf")) >= 0) && idx < CFG_MAX_YSF) is_net = true;
    }
    if (is_net) {
        if (config_apply_kv(cfg, section, key, value) != 0)
            return false;   /* unknown key or bad value -> "unknown key" */
        if (!strcmp(key, "auth_key") || !strcmp(key, "passphrase") || !strcmp(key, "password")) {
            snprintf(vtok, vcap, "\"***\"");   /* never echo a secret over the event bus */
        } else {
            char esc[300]; json_escape(esc, sizeof esc, value);
            snprintf(vtok, vcap, "\"%s\"", esc);
        }
        *live = false;   /* network / identity changes take effect on the next restart */
        return true;
    }
    return false;
}

/* A band is saved only when the frequencies that are there are in it, and a frequency only when it is in the band that was
 * chosen: each setting comes by itself here, and after none of them may the configuration have a channel of the other band.
 * What is no band or no frequency at all is for apply_set_config(). */
static bool band_fits(const radio_config_t *r, const char *key, const char *value, char *why, size_t cap)
{
    if (strcmp(key, "band") == 0) {
        radio_config_t then = *r;
        if      (!strcasecmp(value, "auto")) then.band = BAND_AUTO;
        else if (!strcasecmp(value, "vhf"))  then.band = BAND_VHF;
        else if (!strcasecmp(value, "uhf"))  then.band = BAND_UHF;
        else return true;
        radio_band_t b = config_radio_band(&then, NULL);
        snprintf(why, cap, "band: the radio is set to %.4f / %.4f MHz, which is not %s: set freq_rx and freq_tx first",
                 r->freq_rx_hz / 1e6, r->freq_tx_hz / 1e6, config_band_name(b));
        return config_in_band(b, r->freq_rx_hz) && config_in_band(b, r->freq_tx_hz);
    }
    if ((strcmp(key, "freq_rx") == 0 || strcmp(key, "freq_tx") == 0) && r->band != BAND_AUTO) {
        double mhz = atof(value);
        uint32_t hz = mhz > 0 && mhz < 1000 ? (uint32_t)(mhz * 1e6 + 0.5) : 0;
        snprintf(why, cap, "%s: %.4f MHz is not in %s, the band that is set: set band = auto first", key, hz / 1e6, config_band_name(r->band));
        return config_in_band(r->band, hz) || !(config_in_band(BAND_VHF, hz) || config_in_band(BAND_UHF, hz));
    }
    return true;
}

/* What somebody typed as node.linger_sec: whole seconds, 0 to LINGER_MAX_SEC; -1 when it is not that. */
static int linger_of(const char *v)
{
    size_t n = strspn(v, "0123456789");
    int sec = n > 0 && n <= 6 && v[n] == '\0' ? atoi(v) : -1;
    return sec <= LINGER_MAX_SEC ? sec : -1;
}
/* ... and what the file has, which somebody may have written to since the start; -1: it cannot be read. */
static int linger_in_file(const char *path)
{
    config_t *f = malloc(sizeof *f);
    int sec = -1;
    if (f) {
        config_defaults(f);
        if (config_load(f, path) == 0) sec = f->node.linger_sec;
        free(f);
    }
    return sec;
}

/* Handle one fully-parsed inbound JSON object (a command, ping, or auth). */
static void handle_message(control_t *c, cclient *cl, const char *buf)
{
    char type[32] = "", cmd[32] = "", id[64] = "";
    json_get_str(buf, "type", type, sizeof type);
    json_get_str(buf, "cmd", cmd, sizeof cmd);
    json_get_str(buf, "id", id, sizeof id);

    /* The connection is OPEN: hello/state + the everyday operating commands
     * (select, park, status, lock, mute, module, feature) need NO auth — anyone on
     * the network can observe + switch talkgroups. Only the PRIVILEGED commands
     * (`get_config`/`set_config` and `service` = restart/reboot/poweroff) require an
     * authed client; they check cl->authed individually. `{type:"auth"}` elevates. */

    /* ping / pong heartbeat */
    if (strcmp(type, "ping") == 0) {
        ctrl_send_json(cl, "{\"type\":\"pong\"}");
        return;
    }
    if (strcmp(type, "pong") == 0) return;
    if (strcmp(type, "auth") == 0) {           /* elevate this connection to admin */
        const control_config_t *cc = &c->cfg->control;
        char u[64], p[64], tok[64];
        bool ok = false;
        if (cc->username[0] && cc->password[0] &&
            json_get_str(buf, "user", u, sizeof u) &&
            json_get_str(buf, "pass", p, sizeof p) &&
            strcmp(u, cc->username) == 0 && strcmp(p, cc->password) == 0)
            ok = true;
        if (!ok && cc->token[0] &&
            json_get_str(buf, "token", tok, sizeof tok) &&
            strcmp(tok, cc->token) == 0)
            ok = true;
        cl->authed = ok;
        if (ok) reply_ok(cl, id, "{\"authed\":true}");
        else    reply_err(cl, id, "auth failed");
        if (!ok) remote_end(c, cl);         /* signed in no more: nor on the channel */
        return;
    }

    if (cmd[0] == '\0') { reply_err(cl, id, "missing cmd"); return; }

    /* ---- get_state ---- */
    if (strcmp(cmd, "get_state") == 0) {
        char snap[SNAP_MAX];
        build_snapshot(c, NULL, snap, sizeof snap);
        reply_ok(cl, id, snap);
        return;
    }

    /* ---- level: the RX level as "level" events, for LEVEL_LOOK_MS from now. Looking
     * only: it sets nothing, and it stops when nobody asks again. ---- */
    if (strcmp(cmd, "level") == 0) {
        if (!c->audio) { reply_err(cl, id, "no audio"); return; }
        c->level_until = mono_ms() + LEVEL_LOOK_MS;
        audio_level_enable(c->audio, 0, true);
        reply_ok(cl, id, "{}");
        return;
    }

    /* ---- meter {t?}: how loud the two taps of the audio thread are and where between 0 and 8 kHz, as "meter" messages to
     * this client alone, for METER_LOOK_MS from now. Looking only, as `level`. ---- */
    if (strcmp(cmd, "meter") == 0) {
        if (!c->audio) { reply_err(cl, id, "no audio"); return; }
        if (!json_get_int(buf, "t", &cl->meter_stamp)) cl->meter_stamp = 0;
        cl->meter_since = mono_ms();
        cl->meter_until = cl->meter_since + METER_LOOK_MS;
        reply_ok(cl, id, "{}");
        return;
    }

    /* ---- listen {on, src, ticket?}, and heard {stream, n}, which gets no answer ---- */
    if (strcmp(cmd, "listen") == 0) { do_listen(c, cl, buf, id); return; }
    if (strcmp(cmd, "heard") == 0)  { do_heard(c, cl, buf); return; }

    /* ---- remote {on, hear?, ticket?} and ptt {on}: in the place of the radio ---- */
    if (strcmp(cmd, "remote") == 0) { do_remote(c, cl, buf, id); return; }
    if (strcmp(cmd, "ptt") == 0)    { do_ptt(c, cl, buf, id); return; }

    /* ---- select {slot,target,private?} | {slot,call} (EchoLink callsign); both with link and dest: not_meant() ---- */
    if (strcmp(cmd, "select") == 0) {
        long slot = -1; uint32_t target = 0; bool priv = false;
        if (!json_get_int(buf, "slot", &slot)) { reply_err(cl, id, "missing slot"); return; }
        const char *no = not_meant(c, buf, (int)slot);
        if (no) { reply_err(cl, id, no); return; }
        char call[24] = "";
        if (json_get_str(buf, "call", call, sizeof call) && call[0]) {
            /* EchoLink: connect by callsign (worker resolves it against the directory) */
            if (!engine_api_select_call(c->eng, (int)slot, call)) { reply_err(cl, id, "rejected"); return; }
            char res[96]; snprintf(res, sizeof res, "{\"slot\":%ld,\"call\":\"%.20s\"}", slot, call);
            reply_ok(cl, id, res);
            return;
        }
        json_get_u32(buf, "target", &target);
        json_get_bool(buf, "private", &priv);
        slot_type_t t = SLOT_EMPTY;
        link_for_slot(c, (int)slot, &t);
        command_action_t a = {0};
        a.type = CMD_SELECT_TG;
        a.slot = (int)slot;
        a.tg   = target;
        a.priv = priv;
        bool ok = engine_api_command(c->eng, &a, "api");
        if (!ok) { reply_err(cl, id, "rejected"); return; }
        char res[128];
        snprintf(res, sizeof res,
                 "{\"slot\":%ld,\"network\":\"%s\",\"target\":%u}",
                 slot, net_str(t), target);
        reply_ok(cl, id, res);
        return;
    }

    /* ---- park ---- */
    if (strcmp(cmd, "park") == 0) {
        command_action_t a = {0};
        a.type = CMD_PARK;
        bool ok = engine_api_command(c->eng, &a, "api");
        if (ok) reply_ok(cl, id, "{}"); else reply_err(cl, id, "rejected");
        return;
    }

    /* ---- status ---- */
    if (strcmp(cmd, "status") == 0) {
        command_action_t a = {0};
        a.type = CMD_STATUS;
        bool ok = engine_api_command(c->eng, &a, "api");
        if (ok) reply_ok(cl, id, "{}"); else reply_err(cl, id, "rejected");
        return;
    }

    /* ---- lock {kind,on?} ---- */
    if (strcmp(cmd, "lock") == 0) {
        char kind[16] = "";
        json_get_str(buf, "kind", kind, sizeof kind);
        bool ok;
        if (strcmp(kind, "hard") == 0) {
            ok = engine_api_feature(c->eng, "lock_hard");
        } else {
            command_action_t a = {0};
            a.type = CMD_LOCK;       /* soft lock (current TG) */
            ok = engine_api_command(c->eng, &a, "api");
        }
        if (ok) reply_ok(cl, id, "{}"); else reply_err(cl, id, "rejected");
        return;
    }

    /* ---- mute {slot,target,on?} ---- */
    if (strcmp(cmd, "mute") == 0) {
        long slot = -1; uint32_t target = 0; bool on = false;
        if (!json_get_int(buf, "slot", &slot)) { reply_err(cl, id, "missing slot"); return; }
        json_get_u32(buf, "target", &target);
        bool have_on = json_get_bool(buf, "on", &on);
        int link = link_for_slot(c, (int)slot, NULL);
        if (link < 0) { reply_err(cl, id, "unknown slot"); return; }
        if (!have_on) {
            /* toggle: scan the current mute list for this (link,target) */
            int ml[ENGINE_MAX_LINKS * 4];
            uint32_t mt[ENGINE_MAX_LINKS * 4];
            int mn = engine_muted_list(c->eng, ml, mt,
                                       (int)(sizeof ml / sizeof ml[0]));
            bool muted = false;
            for (int i = 0; i < mn; i++)
                if (ml[i] == link && mt[i] == target) { muted = true; break; }
            on = !muted;
        }
        bool ok = engine_api_mute(c->eng, link, target, on);
        if (!ok) { reply_err(cl, id, "rejected"); return; }
        char res[96];
        snprintf(res, sizeof res, "{\"slot\":%ld,\"target\":%u,\"on\":%s}",
                 slot, target, on ? "true" : "false");
        reply_ok(cl, id, res);
        return;
    }

    /* ---- feature {action}: an announcement that somebody asks for, or the auto-tune. Not the internal parrot, which plays an
     * over back on the air: every open dashboard gets here, also one far away, and this port cannot tell which one that is.
     * The parrot is armed at the radio (its DTMF code) or on the Radio page (radioctl.h). ---- */
    if (strcmp(cmd, "feature") == 0) {
        char action[32] = "";
        json_get_str(buf, "action", action, sizeof action);
        static const char *allow[] = {
            "tune", "manual_id", "speak_ip",
            "announce_version", "announce_monitor_list",
        };
        bool ok_action = false;
        for (size_t i = 0; i < sizeof allow / sizeof allow[0]; i++)
            if (strcmp(action, allow[i]) == 0) { ok_action = true; break; }
        if (!ok_action) { reply_err(cl, id, "unknown action"); return; }
        bool ok = engine_api_feature(c->eng, action);
        if (ok) reply_ok(cl, id, "{}"); else reply_err(cl, id, "rejected");
        return;
    }

    /* ---- module {slot,module A/B/Q} ---- */
    if (strcmp(cmd, "module") == 0) {
        long slot = -1;
        char mod[8] = "";
        if (!json_get_int(buf, "slot", &slot)) { reply_err(cl, id, "missing slot"); return; }
        json_get_str(buf, "module", mod, sizeof mod);
        char letter = (char)toupper((unsigned char)mod[0]);
        uint32_t code = 0;
        for (int i = 0; i < DSTAR_MODULE_COUNT; i++)   /* letter -> code, from dstar.c's table */
            if (dstar_modules[i].letter == letter) { code = dstar_modules[i].code; break; }
        if (!code) { reply_err(cl, id, "bad module"); return; }
        slot_type_t t = SLOT_EMPTY;
        link_for_slot(c, (int)slot, &t);
        command_action_t a = {0};
        a.type = CMD_SELECT_TG;
        a.slot = (int)slot;
        a.tg   = code;
        bool ok = engine_api_command(c->eng, &a, "api");
        if (!ok) { reply_err(cl, id, "rejected"); return; }
        char res[96];
        snprintf(res, sizeof res, "{\"slot\":%ld,\"network\":\"%s\",\"module\":\"%c\"}",
                 slot, net_str(t), letter);
        reply_ok(cl, id, res);
        return;
    }

    /* ---- service {action: restart/reboot/poweroff} -> RF-confirmed ---- */
    if (strcmp(cmd, "service") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        char action[16] = "";
        json_get_str(buf, "action", action, sizeof action);
        if (!engine_api_service(c->eng, action)) { reply_err(cl, id, "unknown action"); return; }
        char res[96];
        snprintf(res, sizeof res, "{\"pending\":\"%s\",\"confirm\":\"ptt\"}", action);
        reply_ok(cl, id, res);   /* the action runs only after an RF keyup confirms */
        return;
    }

    /* ---- reconnect {slot} : bounce one link's backend (admin) ---- */
    if (strcmp(cmd, "reconnect") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        long slot = -1;
        if (!json_get_int(buf, "slot", &slot)) { reply_err(cl, id, "missing slot"); return; }
        slot_type_t t = SLOT_EMPTY;
        link_for_slot(c, (int)slot, &t);
        if (!engine_api_reconnect(c->eng, (int)slot)) {
            reply_err(cl, id, "no such link / already reconnecting"); return;
        }
        char res[96];
        snprintf(res, sizeof res, "{\"slot\":%ld,\"network\":\"%s\",\"reconnecting\":true}",
                 slot, net_str(t));
        reply_ok(cl, id, res);
        return;
    }

    /* ---- reset_cert {slot} : re-enroll a cert-auth svxlink link (admin) ---- */
    if (strcmp(cmd, "reset_cert") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        long slot = -1;
        if (!json_get_int(buf, "slot", &slot)) { reply_err(cl, id, "missing slot"); return; }
        if (!engine_api_reset_cert(c->eng, (int)slot)) {
            reply_err(cl, id, "not a cert svxlink link / already reconnecting"); return;
        }
        char res[96];
        snprintf(res, sizeof res, "{\"slot\":%ld,\"network\":\"svxlink\",\"cert_reset\":true,\"reconnecting\":true}", slot);
        reply_ok(cl, id, res);
        return;
    }

    /* ---- set_aliases, set_echolink_aliases: the aliases of the links are retired (config.h) ---- */
    if (strcmp(cmd, "set_aliases") == 0 || strcmp(cmd, "set_echolink_aliases") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        reply_err(cl, id, "the aliases of the links are retired: a button on the Buttons tab goes there");
        return;
    }

    /* ---- get_config {section?} ---- */
    if (strcmp(cmd, "get_config") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        char section[32] = "";
        json_get_str(buf, "section", section, sizeof section);
        char cfgbuf[49152];
        build_config(c, section, cfgbuf, sizeof cfgbuf);
        reply_ok(cl, id, cfgbuf);
        return;
    }

    /* ---- set_config {section,key,value} ---- */
    if (strcmp(cmd, "set_config") == 0) {
        if (!cl->authed) { reply_err(cl, id, "auth required"); return; }
        char section[32] = "", key[48] = "", value[256] = "";
        json_get_str(buf, "section", section, sizeof section);
        json_get_str(buf, "key", key, sizeof key);
        json_get_str(buf, "value", value, sizeof value);
        if (key[0] == '\0') { reply_err(cl, id, "missing key"); return; }
        if (strcmp(section, "node") == 0 && strcmp(key, "linger_sec") == 0) {
            int sec = linger_of(value);
            if (sec < 0) { reply_err(cl, id, "linger_sec: whole seconds, 0 to 3600"); return; }
            if (sec == c->cfg->node.linger_sec && sec == linger_in_file(c->cfg->path)) {    /* it is so already */
                reply_ok(cl, id, "{\"applied\":true,\"restart_required\":false,\"persisted\":true}");
                return;
            }
            snprintf(value, sizeof value, "%d", sec);
        }
        char why[160];
        if (strcmp(section, "radio") == 0 && c->cfg->n_radios > 0 && !band_fits(&c->cfg->radios[0], key, value, why, sizeof why)) {
            reply_err(cl, id, why); return;
        }
        bool live; char vtok[320];
        if (!apply_set_config(c, section, key, value, &live, vtok, sizeof vtok)) {
            reply_err(cl, id, "unknown key"); return;
        }
        /* persist to /etc so the change survives a restart (daemon owns the conf).
         * the radio's config section is [radio.<name>], not [radio]. */
        const char *psec = section;
        char radiosec[80];
        if (strcmp(section, "radio") == 0 && c->cfg->n_radios > 0) {
            snprintf(radiosec, sizeof radiosec, "radio.%s", c->cfg->radios[0].name);
            psec = radiosec;
        }
        bool persisted = config_persist_key(c->cfg->path, psec, key, value);
        /* broadcast a "config" event (native-typed value, secrets redacted) */
        char ksc[64], ev[512];
        json_escape(ksc, sizeof ksc, key);
        snprintf(ev, sizeof ev,
                 "{\"type\":\"config\",\"ts\":%llu,\"section\":\"%s\",\"key\":\"%s\",\"value\":%s}",
                 (unsigned long long)ts_now_ms(), section, ksc, vtok);
        broadcast_json(c, ev);
        char res[112];
        snprintf(res, sizeof res,
                 "{\"applied\":%s,\"restart_required\":%s,\"persisted\":%s}",
                 live ? "true" : "false", live ? "false" : "true", persisted ? "true" : "false");
        reply_ok(cl, id, res);
        return;
    }

    reply_err(cl, id, "unknown cmd");
}

/* ------------------------------------------------------------------ */
/* 5. snapshot + hello builders (definitions)                          */

/* Parse the configured monitor_tgs for a link's slot type into a JSON array of
 * numeric ids (informational). Returns the array text (e.g. "[4,6,8]") in out. */
static void monitor_array_for(const config_t *cfg, slot_type_t t, int net_idx,
                              char *out, size_t cap)
{
    const char *raw = "";
    switch (t) {
    case SLOT_SVXLINK: {
        const reflector_config_t *r = config_reflector((config_t *)cfg, net_idx);
        raw = r ? r->monitor_tgs : "";
        break;
    }
    case SLOT_BRANDMEISTER: raw = cfg->brandmeister.monitor_tgs; break;
    case SLOT_DSTAR: {
        const dstar_config_t *d = config_dstar((config_t *)cfg, net_idx);
        raw = d ? d->monitor_tgs : "";
        break;
    }
    case SLOT_FUSION: {
        const ysf_config_t *y = config_ysf((config_t *)cfg, net_idx);
        raw = y ? y->monitor_tgs : "";
        break;
    }
    default:                raw = "";                            break;
    }

    uint32_t ids[32];
    int n = tg_parse_list(raw, ids, (int)(sizeof ids / sizeof ids[0]));
    size_t o = 0;
    o += (size_t)snprintf(out + o, cap - o, "[");
    for (int i = 0; i < n && o + 16 < cap; i++)
        o += (size_t)snprintf(out + o, cap - o, "%s%u", i ? "," : "", ids[i]);
    if (o + 2 < cap) snprintf(out + o, cap - o, "]");
}

/* Map a DTMF slot to its per-backend instance index (svxlink reflector,
 * D-STAR, or Fusion instance) by reading the config slot. Best-effort; 0 when
 * unknown. Used to pick the right monitor_tgs for the snapshot. */
static int refl_index_for_slot(const config_t *cfg, int slot)
{
    if (slot < 0 || slot > 9) return 0;
    const slot_def_t *s = &cfg->slots[slot];
    switch (s->type) {
    case SLOT_SVXLINK: return s->refl_index;
    case SLOT_DSTAR:   return s->dstar_index;
    case SLOT_FUSION:  return s->ysf_index;
    default:           return 0;
    }
}

/* What the station that is heard says of itself under its voice ([subaudio] input, docs/API.md). Nothing in it needs an
 * escape: the callsign is of the frame's own alphabet, the names are ours. */
static void station_json(control_t *c, char *out, size_t cap)
{
    audio_station_t *s = &c->station;
    char firmware[SUBAUDIO_FIRMWARE], position[128] = "";
    if (c->audio) audio_station(c->audio, 0, s);        /* false: it is being written just now, and this is what was read last */
    subaudio_firmware(s->firmware, firmware);
    if (s->placed)
        snprintf(position, sizeof position, ",\"position\":{\"lat\":%.5f,\"lon\":%.5f,\"ambiguity\":%d,\"heard\":%lld}",
                 subaudio_degrees(s->lat, 90), subaudio_degrees(s->lon, 180), s->ambiguity, (long long)s->heard);
    snprintf(out, cap,
        "{\"decode\":%s,\"call\":\"%s\",\"radio\":\"%s\",\"type\":%d,\"firmware\":\"%s\",\"power_w\":%g,"
        "\"frames\":%u,\"level_db\":%.1f,\"total_frames\":%u%s}",
        s->decode ? "true" : "false", s->call, subaudio_type_name(s->type), s->type, firmware, subaudio_power_w(s->power),
        s->frames, (double)s->level_db, s->total, position);
}

/* Build the full state snapshot. When id != NULL it is a get_state reply body
 * (the result object); when id == NULL the SAME object doubles as the result
 * for get_state and the body of the "state" event (the caller wraps it). */
static void build_snapshot(control_t *c, const char *id, char *out, size_t cap)
{
    (void)id;
    const config_t *cfg = c->cfg;
    engine_t *e = c->eng;

    /* engine state word */
    const char *state = "idle";
    switch (engine_state(e)) {
    case ENG_IDLE:     state = "idle";     break;
    case ENG_RX:       state = "rx";       break;
    case ENG_TX:       state = "tx";       break;
    case ENG_ANNOUNCE: state = "announce"; break;
    case ENG_PARROT:   state = "parrot";   break;
    case ENG_TEST:     state = "test";     break;
    }

    int cur_link = engine_cur_link(e);
    uint32_t cur_tg = engine_cur_tg(e);
    int cur_prio = engine_cur_prio(e);
    int cur_slot = (cur_link >= 0) ? engine_slot_for_link(e, cur_link) : -1;
    slot_type_t cur_type = SLOT_EMPTY;
    const char *cur_label = "";
    if (cur_link >= 0)
        engine_link_info(e, cur_link, &cur_type, NULL, &cur_label, NULL, NULL);

    char nodecs[64], nodeop[64], curlabel_esc[64];
    json_escape(nodecs, sizeof nodecs, cfg->node.callsign);
    json_escape(nodeop, sizeof nodeop, cfg->node.sysop[0] ? cfg->node.sysop
                                                          : cfg->node.callsign);
    json_escape(curlabel_esc, sizeof curlabel_esc, cur_label ? cur_label : "");

    uint32_t freq    = cfg->n_radios > 0 ? cfg->radios[0].freq_rx_hz : 0;
    uint32_t freq_tx = cfg->n_radios > 0 ? cfg->radios[0].freq_tx_hz : 0;
    bool sm_nt = cfg->n_radios > 0 ? cfg->radios[0].smeter_notenna2 : true;  /* S-meter calibration */
    int  sm_lo = cfg->n_radios > 0 ? cfg->radios[0].smeter_rssi_lo : 79;
    int  sm_hi = cfg->n_radios > 0 ? cfg->radios[0].smeter_rssi_hi : 100;
    const char *bw = (cfg->n_radios > 0 && cfg->radios[0].bandwidth == 1)
                         ? "wide" : "narrow";
    const char *ctr = "off", *ctt = "off";
    if (cfg->n_radios > 0) {
        if (cfg->radios[0].ctcss_rx) ctr = sa818_ctcss_str(cfg->radios[0].ctcss_rx);
        if (cfg->radios[0].ctcss_tx) ctt = sa818_ctcss_str(cfg->radios[0].ctcss_tx);
        if (!ctr) ctr = "off";
        if (!ctt) ctt = "off";
    }

    size_t o = 0;
    o += (size_t)snprintf(out + o, cap - o,
        "{\"type\":\"state\",\"ts\":%llu,"
        "\"node\":{\"callsign\":\"%s\",\"operator\":\"%s\"},"
        "\"radio\":{\"freq_hz\":%u,\"freq_tx_hz\":%u,\"bandwidth\":\"%s\",\"ctcss_rx\":\"%s\",\"ctcss_tx\":\"%s\",\"cos_open\":%s,\"rssi\":%d,"
        "\"smeter_notenna2\":%s,\"smeter_rssi_lo\":%d,\"smeter_rssi_hi\":%d},"
        "\"engine\":{\"state\":\"%s\",\"rx_link\":%d,"
        "\"selected\":{\"slot\":%d,\"network\":\"%s\",\"target\":%u,"
        "\"label\":\"%s\",\"priority\":%d,\"locked\":%s,\"hard_locked\":%s},"
        "\"follow\":{\"active\":%s},"
        "\"call\":{\"ringing\":%s,\"in_call\":%s},\"parrot\":%s},",
        (unsigned long long)ts_now_ms(),
        nodecs, nodeop,
        freq, freq_tx, bw, ctr, ctt, engine_cos_open(e) ? "true" : "false", engine_cos_open(e) ? c->last_rssi : -1,
        sm_nt ? "true" : "false", sm_lo, sm_hi,
        state, engine_rx_link(e),
        cur_slot, net_str(cur_type), cur_tg, curlabel_esc, cur_prio,
        engine_sel_locked(e) ? "true" : "false",
        engine_hard_locked(e) ? "true" : "false",
        engine_follow_active(e) ? "true" : "false",   /* on a lingering selection */
        engine_ringing(e) ? "true" : "false",
        engine_in_call(e) ? "true" : "false",
        engine_parrot_armed(e) ? "true" : "false");

    /* links[] */
    o += (size_t)snprintf(out + o, cap - o, "\"links\":[");
    int nl = engine_n_links(e);
    bool first = true;
    for (int i = 0; i < nl && o + 3700 < cap; i++) {  /* 3700 > max link entry (modules[] + dest + monitor[]) */
        slot_type_t t = SLOT_EMPTY;
        const char *name = "", *label = "";
        uint32_t def_tg = 0;
        int prio = 0;
        if (!engine_link_info(e, i, &t, &name, &label, &def_tg, &prio)) continue;
        int slot = engine_slot_for_link(e, i);
        int rfx = refl_index_for_slot(cfg, slot);
        char monbuf[256];
        monitor_array_for(cfg, t, rfx, monbuf, sizeof monbuf);
        char nesc[96], lesc[64], token[32] = "", desc[CFG_DEST_LEN + 16];
        const char *dest = "";
        json_escape(nesc, sizeof nesc, name ? name : "");
        json_escape(lesc, sizeof lesc, label ? label : "");
        engine_link_id(e, i, token, sizeof token, &dest);
        json_escape(desc, sizeof desc, dest);
        char extra[900]; extra[0] = '\0';
        if (t == SLOT_SVXLINK) {
            snprintf(extra, sizeof extra, ",\"uses_cert\":%s", engine_link_uses_cert(e, i) ? "true" : "false");
        } else if (t == SLOT_DSTAR) {
            /* The dashboard dropdown uses dstar.c's letter-to-code map. */
            size_t mo = 0;
            JAPPEND(extra, sizeof extra, mo, ",\"modules\":[");
            for (int m = 0; m < DSTAR_MODULE_COUNT; m++)
                JAPPEND(extra, sizeof extra, mo, "%s{\"letter\":\"%c\",\"code\":%u}",
                        m ? "," : "", dstar_modules[m].letter, dstar_modules[m].code);
            JAPPEND(extra, sizeof extra, mo, "]");
        }
        o += (size_t)snprintf(out + o, cap - o,
            "%s{\"slot\":%d,\"link\":\"%s\",\"dest\":\"%s\",\"network\":\"%s\",\"name\":\"%s\",\"label\":\"%s\","
            "\"connected\":%s,\"priority\":%d,\"default_tg\":%u,\"active_tg\":%u,\"monitor\":%s%s}",
            first ? "" : ",", slot, token, desc, net_str(t), nesc, lesc,
            engine_link_connected(e, i) ? "true" : "false",
            prio, def_tg, engine_link_active_tg(e, i), monbuf, extra);
        first = false;
    }
    o += (size_t)snprintf(out + o, cap - o, "],");

    /* muted[] */
    o += (size_t)snprintf(out + o, cap - o, "\"muted\":[");
    int ml[ENGINE_MAX_LINKS * 4];
    uint32_t mt[ENGINE_MAX_LINKS * 4];
    int mn = engine_muted_list(e, ml, mt, (int)(sizeof ml / sizeof ml[0]));
    for (int i = 0; i < mn && o + 64 < cap; i++) {
        int mslot = engine_slot_for_link(e, ml[i]);
        o += (size_t)snprintf(out + o, cap - o,
            "%s{\"slot\":%d,\"target\":%u}", i ? "," : "", mslot, mt[i]);
    }
    o += (size_t)snprintf(out + o, cap - o, "],");

    /* talker: the live inbound over, so a client that connects mid-over sees who
     * is talking without waiting for the next talker event. null when idle. */
    int tlink; uint32_t ttg; const char *tcall = "", *tname = "";
    if (engine_talker(e, &tlink, &ttg, &tcall, &tname)) {
        slot_type_t tt = SLOT_EMPTY;
        engine_link_info(e, tlink, &tt, NULL, NULL, NULL, NULL);
        char tcesc[64], tnesc[64], tmore[2 * ENGINE_ALIAS_LEN + 64];
        json_escape(tcesc, sizeof tcesc, tcall ? tcall : "");
        json_escape(tnesc, sizeof tnesc, tname ? tname : "");
        uint32_t tdmr = 0; const char *talias = "";
        engine_talker_dmr(e, &tdmr, &talias);
        talker_more(tmore, sizeof tmore, tdmr, talias, false);
        char ttarget[32] = "";
        if (ttg) snprintf(ttarget, sizeof ttarget, "\"target\":%u,", ttg);
        o += (size_t)snprintf(out + o, cap - o,
            "\"talker\":{\"active\":true,\"slot\":%d,\"network\":\"%s\",%s%s\"callsign\":\"%s\",\"name\":\"%s\"},",
            engine_slot_for_link(e, tlink), net_str(tt), ttarget, tmore, tcesc, tnesc);
    } else {
        o += (size_t)snprintf(out + o, cap - o, "\"talker\":null,");
    }

    /* station: who is heard on the radio here, when its own frame says so */
    char station[384];
    station_json(c, station, sizeof station);
    o += (size_t)snprintf(out + o, cap - o, "\"station\":%s,", station);

    /* dtmf feature codes (#<code>#) for the DTMF reference tab */
    o += (size_t)snprintf(out + o, cap - o, "\"dtmf\":[");
    for (int i = 0; i < cfg->dtmf.n_codes && o + 96 < cap; i++) {
        char cc[16], ca[48];
        json_escape(cc, sizeof cc, cfg->dtmf.codes[i].code);
        json_escape(ca, sizeof ca, cfg->dtmf.codes[i].action);
        o += (size_t)snprintf(out + o, cap - o, "%s{\"code\":\"%s\",\"action\":\"%s\"}", i ? "," : "", cc, ca);
    }
    o += (size_t)snprintf(out + o, cap - o, "],");

    /* audio */
    const audio_config_t *a = &cfg->audio;
    snprintf(out + o, cap - o,
        "\"audio\":{\"auto_duck\":%s,\"auto_duck_pct\":%d,\"roger_beep\":%s,"
        "\"roger_beep_min_sec\":%d,\"output_delay_ms\":%d,\"trim_end_ms\":%d}}",
        a->auto_duck ? "true" : "false", a->auto_duck_pct,
        a->roger_beep ? "true" : "false", a->roger_beep_min_ms / 1000,
        a->output_delay_ms, a->trim_end_ms);
}

void control_push_state(control_t *c)
{
    if (!c) return;
    char snap[SNAP_MAX];
    build_snapshot(c, NULL, snap, sizeof snap);
    broadcast_json(c, snap);
}

static void send_hello_and_state(control_t *c, cclient *cl)
{
    char nodecs[64], nodeop[64], fw[64], hello[320];
    json_escape(nodecs, sizeof nodecs, c->cfg->node.callsign);
    json_escape(nodeop, sizeof nodeop, c->cfg->node.sysop[0] ? c->cfg->node.sysop
                                                            : c->cfg->node.callsign);
    json_escape(fw, sizeof fw, AH_VERSION);
    snprintf(hello, sizeof hello,
        "{\"type\":\"hello\",\"ts\":%llu,\"fw\":\"%s\",\"proto\":1,"
        "\"node\":{\"callsign\":\"%s\",\"operator\":\"%s\"}}",
        (unsigned long long)ts_now_ms(), fw, nodecs, nodeop);
    ctrl_send_json(cl, hello);

    char snap[SNAP_MAX];
    build_snapshot(c, NULL, snap, sizeof snap);
    ctrl_send_json(cl, snap);
}

/* ------------------------------------------------------------------ */
/* 4. WebSocket frame parsing (client -> server)                       */

/* Consume as many complete WS frames as are buffered in cl->rx. Each text frame
 * is dispatched as one JSON message. Mutates cl->rx/rxlen in place. */
static void ws_process(control_t *c, cclient *cl)
{
    size_t off = 0;
    while (cl->rxlen - off >= 2) {
        const uint8_t *f = cl->rx + off;
        size_t avail = cl->rxlen - off;
        bool fin = (f[0] & 0x80) != 0;
        uint8_t opcode = f[0] & 0x0F;
        bool masked = (f[1] & 0x80) != 0;
        uint64_t plen = f[1] & 0x7F;
        size_t hdr = 2;

        if (plen == 126) {
            if (avail < 4) break;
            plen = ((uint64_t)f[2] << 8) | f[3];
            hdr = 4;
        } else if (plen == 127) {
            if (avail < 10) break;
            plen = 0;
            for (int i = 0; i < 8; i++) plen = (plen << 8) | f[2 + i];
            hdr = 10;
        }
        if (plen > CONTROL_WS_MAX_PL) { cl->dead = true; return; }

        /* client frames MUST be masked (RFC 6455 §5.1) */
        if (!masked) { cl->dead = true; return; }
        if (avail < hdr + 4) break;              /* need the mask key */
        const uint8_t *mask = f + hdr;
        size_t dataoff = hdr + 4;
        if (avail < dataoff + plen) break;       /* full frame not here yet */

        /* unmask in place */
        uint8_t *data = cl->rx + off + dataoff;
        for (uint64_t i = 0; i < plen; i++) data[i] ^= mask[i & 3];

        if (opcode == 0x8) {                     /* close */
            uint8_t cf[2] = { 0x88, 0x00 };
            tx_append(cl, cf, 2);
            cl->dead = true;
            return;
        } else if (opcode == 0x9) {              /* ping -> pong (echo payload) */
            uint8_t hdr2[2] = { 0x8A, (uint8_t)(plen < 126 ? plen : 0) };
            if (plen < 126) {
                tx_append(cl, hdr2, 2);
                tx_append(cl, data, (size_t)plen);
            }
        } else if (opcode == 0xA) {              /* pong: ignore */
        } else if (opcode == 0x1) {              /* text -> JSON */
            if (!fin) { cl->dead = true; return; }  /* no fragmentation in v1 */
            /* NUL-terminate a private copy so the scanner can run on a C string */
            char obj[CONTROL_RX_CAP + 1];
            size_t n = (plen < CONTROL_RX_CAP) ? (size_t)plen : CONTROL_RX_CAP;
            memcpy(obj, data, n);
            obj[n] = '\0';
            handle_message(c, cl, obj);
            if (cl->dead) return;
        } else if (opcode == 0x2 && fin) {       /* binary -> what a remote session sends; nothing without one */
            remote_frame(c->remote, cl->remote, data, (size_t)plen);
        } else {                                 /* unexpected opcode (incl. continuation) */
            cl->dead = true;
            return;
        }

        off += dataoff + (size_t)plen;
    }

    /* shift any partial remainder to the front */
    if (off > 0) {
        memmove(cl->rx, cl->rx + off, cl->rxlen - off);
        cl->rxlen -= off;
    }
}

/* Process raw newline-delimited JSON lines buffered in cl->rx. */
static void line_process(control_t *c, cclient *cl)
{
    size_t start = 0;
    for (size_t i = 0; i < cl->rxlen; i++) {
        if (cl->rx[i] != '\n') continue;
        size_t len = i - start;
        if (len > 0) {
            char obj[CONTROL_RX_CAP + 1];
            size_t n = (len < CONTROL_RX_CAP) ? len : CONTROL_RX_CAP;
            memcpy(obj, cl->rx + start, n);
            obj[n] = '\0';
            handle_message(c, cl, obj);
            if (cl->dead) return;
        }
        start = i + 1;
    }
    if (start > 0) {
        memmove(cl->rx, cl->rx + start, cl->rxlen - start);
        cl->rxlen -= start;
    }
}

/* ------------------------------------------------------------------ */
/* 7. event trampoline (engine_event_t -> broadcast)                   */

static void event_cb(void *ud, const engine_event_t *ev)
{
    control_t *c = ud;
    if (!c || c->n == 0) return;

    /* resolve slot + network + label from the link index */
    int slot = (ev->link >= 0) ? engine_slot_for_link(c->eng, ev->link) : -1;
    slot_type_t t = SLOT_EMPTY;
    const char *link_label = "";
    if (ev->link >= 0)
        engine_link_info(c->eng, ev->link, &t, NULL, &link_label, NULL, NULL);
    const char *net = net_str(t);

    char text[2 * sizeof ev->text + 8], label[64];
    json_escape(text, sizeof text, ev->text);
    json_escape(label, sizeof label, link_label ? link_label : "");
    uint64_t ts = ts_now_ms();
    char msg[1024];
    /* whose over it is: the TG (node, module, DG-ID) is left out when the network did not say */
    char target[32] = "";
    if (ev->target) snprintf(target, sizeof target, "\"target\":%u,", ev->target);

    switch (ev->kind) {
    case EV_LINK:
        snprintf(msg, sizeof msg,
            "{\"type\":\"link\",\"ts\":%llu,\"slot\":%d,\"network\":\"%s\","
            "\"label\":\"%s\",\"connected\":%s}",
            (unsigned long long)ts, slot, net, label, ev->i0 != 0 ? "true" : "false");
        break;
    case EV_TALKER: {
        /* name isn't carried in the event; read the link's live value (set in the
         * same tick, before this event's audio) — BM radioid first name, else "". */
        char tname[64], more[2 * ENGINE_ALIAS_LEN + 64] = "";
        json_escape(tname, sizeof tname, engine_link_name(c->eng, ev->link));
        if (ev->i0) {       /* who it is as far as it is known: BrandMeister has its DMR id, and what it said it is */
            uint32_t dmr = 0; const char *alias = "";
            engine_talker_dmr(c->eng, &dmr, &alias);
            talker_more(more, sizeof more, dmr, alias, ev->b0);
        }
        snprintf(msg, sizeof msg,
            "{\"type\":\"talker\",\"ts\":%llu,\"slot\":%d,\"network\":\"%s\","
            "%s\"callsign\":\"%s\",\"name\":\"%s\",%s\"active\":%s}",
            (unsigned long long)ts, slot, net, target, text, tname, more,
            ev->i0 != 0 ? "true" : "false");
        break;
    }
    case EV_SELECT:
        snprintf(msg, sizeof msg,
            "{\"type\":\"select\",\"ts\":%llu,\"slot\":%d,\"network\":\"%s\","
            "\"target\":%u,\"label\":\"%s\",\"locked\":%s,\"source\":\"%s\"}",
            (unsigned long long)ts, slot, net, ev->target, label,
            ev->b0 ? "true" : "false", text);
        break;
    case EV_FOLLOW:
        snprintf(msg, sizeof msg,
            "{\"type\":\"follow\",\"ts\":%llu,\"slot\":%d,\"network\":\"%s\","
            "\"target\":%u,\"callsign\":\"%s\"}",
            (unsigned long long)ts, slot, net, ev->target, text);
        break;
    case EV_REVERT:
        snprintf(msg, sizeof msg,
            "{\"type\":\"revert\",\"ts\":%llu,\"slot\":%d,\"network\":\"%s\","
            "\"target\":%u}",
            (unsigned long long)ts, slot, net, ev->target);
        break;
    case EV_TX: {
        const char *st = "idle";
        switch (ev->i0) {
        case ENG_IDLE:     st = "idle";     break;
        case ENG_RX:       st = "rx";       break;
        case ENG_TX:       st = "tx";       break;
        case ENG_ANNOUNCE: st = "announce"; break;
        case ENG_PARROT:   st = "parrot";   break;
        case ENG_TEST:     st = "test";     break;
        }
        snprintf(msg, sizeof msg,
            "{\"type\":\"tx\",\"ts\":%llu,\"state\":\"%s\",\"cos_open\":%s,"
            "\"rx_link\":%d}",
            (unsigned long long)ts, st, ev->b0 ? "true" : "false",
            engine_rx_link(c->eng));
        break;
    }
    case EV_OVER:
        snprintf(msg, sizeof msg,
            "{\"type\":\"over\",\"ts\":%llu,\"dir\":\"%s\",\"slot\":%d,\"network\":\"%s\","
            "%s\"seconds\":%.1f}",
            (unsigned long long)ts, text, slot, net, target, ev->d0);
        break;
    case EV_CALL: {
        char caller[64];
        json_escape(caller, sizeof caller, engine_ring_from(c->eng));
        snprintf(msg, sizeof msg,
            "{\"type\":\"call\",\"ts\":%llu,\"event\":\"%s\",\"network\":\"%s\","
            "\"caller\":\"%s\",\"cause\":%d}",
            (unsigned long long)ts, text, net, caller, ev->i0);
        break;
    }
    case EV_LOCK:
        snprintf(msg, sizeof msg,
            "{\"type\":\"lock\",\"ts\":%llu,\"kind\":\"%s\",\"on\":%s,"
            "\"slot\":%d,\"target\":%u}",
            (unsigned long long)ts, text, ev->b0 ? "true" : "false",
            slot, ev->target);
        break;
    case EV_ANNOUNCE:
        snprintf(msg, sizeof msg,
            "{\"type\":\"announce\",\"ts\":%llu,\"text\":\"%s\"}",
            (unsigned long long)ts, text);
        break;
    case EV_PARROT:                   /* #2# or the Radio page: the dashboard shows whether it is armed */
        snprintf(msg, sizeof msg, "{\"type\":\"parrot\",\"ts\":%llu,\"armed\":%s}",
            (unsigned long long)ts, ev->b0 ? "true" : "false");
        break;
    default:
        return;
    }

    broadcast_json(c, msg);
    if (ev->kind == EV_TX) remote_look(c->remote);      /* the channel can be somebody else's now */
    /* Do NOT reap_dead() here. event_cb can fire SYNCHRONOUSLY from inside a
     * command (handle_message -> engine_api_* -> emit_ev) while the caller still
     * holds a cclient* into c->cl[]; reap_dead compacts that array, leaving the
     * held pointer dangling (use-after-free / wrong-client reply / double-free of
     * the shared tx buffer). broadcast_json only *flags* a backed-up client dead;
     * the actual reap runs at the end of control_on_client_readable/_writable/
     * _tick, which always execute after this returns. */
}

/* The EV_CALL "caller" field above reuses ev->text for both the event word and
 * the caller; the engine packs only one string. callers see the event word as
 * caller too — acceptable for v1 (see report notes). */

/* RX S-meter: broadcast a lightweight reading to every client and cache it for
 * the next snapshot. `rssi` is the raw SA818 magnitude (0..255, uncalibrated),
 * or -1 when the squelch is closed / no reading. Fired from main.c's RSSI
 * poll-result drain (cos_open=true) and its COS-close edge (rssi=-1, false).
 * Without a carrier there is no reading, whoever says so: a client lights its bars
 * on this event, and the next "tx" that puts them out can be minutes away. */
void control_push_rssi(control_t *c, int radio_idx, int rssi, bool cos_open)
{
    if (!c) return;
    if (!engine_cos_open(c->eng)) cos_open = false;
    if (!cos_open) rssi = -1;
    c->last_rssi = rssi;
    char msg[128];
    snprintf(msg, sizeof msg,
        "{\"type\":\"rssi\",\"ts\":%llu,\"radio\":%d,\"rssi\":%d,\"cos_open\":%s}",
        (unsigned long long)ts_now_ms(), radio_idx, rssi, cos_open ? "true" : "false");
    broadcast_json(c, msg);   /* do NOT reap here — see event_cb's note */
}

/* ------------------------------------------------------------------ */
/* 8. public API                                                       */

static void set_nonblock(int fd)
{
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
}

control_t *control_new(const config_t *cfg, engine_t *eng, audio_t *audio)
{
    if (!cfg || !eng || !cfg->control.enabled) return NULL;

    /* parse "host:port" */
    char host[64] = "0.0.0.0";
    int port = 0;
    {
        const char *bind = cfg->control.bind;
        const char *colon = strrchr(bind, ':');
        if (colon) {
            size_t hl = (size_t)(colon - bind);
            if (hl > 0 && hl < sizeof host) { memcpy(host, bind, hl); host[hl] = '\0'; }
            port = atoi(colon + 1);
        } else {
            port = atoi(bind);   /* bare port -> bind all interfaces */
        }
    }
    if (port <= 0 || port > 65535) return NULL;

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return NULL;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);

    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    if (host[0] == '\0' || strcmp(host, "0.0.0.0") == 0)
        sa.sin_addr.s_addr = htonl(INADDR_ANY);
    else if (inet_pton(AF_INET, host, &sa.sin_addr) != 1)
        sa.sin_addr.s_addr = htonl(INADDR_ANY);

    if (bind(fd, (struct sockaddr *)&sa, sizeof sa) != 0 ||
        listen(fd, 8) != 0) {
        close(fd);
        return NULL;
    }
    set_nonblock(fd);

    control_t *c = calloc(1, sizeof *c);
    if (!c) { close(fd); return NULL; }
    c->cfg = cfg;
    c->eng = eng;
    c->audio = audio;
    c->lfd = fd;
    c->n = 0;
    c->last_rssi = -1;   /* no reading until the first COS-open poll lands */

    engine_set_event_cb(eng, event_cb, c);
    return c;
}

int control_listen_fd(const control_t *c)
{
    return c ? c->lfd : -1;
}

int control_client_fds(control_t *c, int fds[CONTROL_MAX_CLIENTS],
                       bool want_write[CONTROL_MAX_CLIENTS])
{
    if (!c) return 0;
    int k = 0;
    for (int i = 0; i < c->n && k < CONTROL_MAX_CLIENTS; i++) {
        if (c->cl[i].dead) continue;
        fds[k] = c->cl[i].fd;
        want_write[k] = (c->cl[i].txoff < c->cl[i].txlen);
        k++;
    }
    return k;
}

/* ---- minimal HTTP/1.0 static serving for the dashboard (GET only) -----------
 * A plain (non-WebSocket) GET is answered from cfg->control.web_root. Read-only,
 * GET-only, path-sanitised: the path must start with '/', contain no "..", and the
 * realpath-resolved file must stay under web_root. Not a general web server — just
 * enough to hand a browser the dashboard's index.html + app.js/style.css on one
 * port, same-origin with the WebSocket API. */
static const char *mime_for(const char *path)
{
    const char *d = strrchr(path, '.');
    if (!d) return "application/octet-stream";
    if (!strcmp(d, ".html")) return "text/html; charset=utf-8";
    if (!strcmp(d, ".js"))   return "text/javascript; charset=utf-8";
    if (!strcmp(d, ".css"))  return "text/css; charset=utf-8";
    if (!strcmp(d, ".json")) return "application/json; charset=utf-8";
    if (!strcmp(d, ".svg"))  return "image/svg+xml";
    if (!strcmp(d, ".png"))  return "image/png";
    if (!strcmp(d, ".ico"))  return "image/x-icon";
    if (!strcmp(d, ".woff2")) return "font/woff2";
    if (!strcmp(d, ".webmanifest")) return "application/manifest+json";
    return "application/octet-stream";
}

static void http_error(cclient *cl, int code, const char *msg)
{
    char hdr[160];
    int n = snprintf(hdr, sizeof hdr,
        "HTTP/1.0 %d %s\r\nContent-Type: text/plain\r\nContent-Length: %zu\r\n"
        "Connection: close\r\n\r\n%s", code, msg, strlen(msg), msg);
    if (n > 0) tx_append(cl, (const uint8_t *)hdr, (size_t)n);
    cl->rxlen = 0;
    cl->want_close = true;
}

static void http_moved(cclient *cl, const char *where)
{
    char hdr[160];
    int n = snprintf(hdr, sizeof hdr,
        "HTTP/1.0 308 Permanent Redirect\r\nLocation: %s\r\nContent-Length: 0\r\n"
        "Connection: close\r\n\r\n", where);
    if (n > 0) tx_append(cl, (const uint8_t *)hdr, (size_t)n);
    cl->rxlen = 0;
    cl->want_close = true;
}

static void http_serve_file(control_t *c, cclient *cl)
{
    const char *root = c->cfg->control.web_root;
    if (!root || !root[0]) { http_error(cl, 404, "not found"); return; }

    /* request line: "GET <path> HTTP/1.x" -> <path>, dropping any query string */
    const char *p = (const char *)cl->rx + 4;      /* past "GET " */
    char path[512];
    size_t pl = 0;
    while (*p && *p != ' ' && *p != '\r' && *p != '\n' && *p != '?' && pl + 1 < sizeof path)
        path[pl++] = *p++;
    path[pl] = '\0';

    if (path[0] != '/' || strstr(path, "..")) { http_error(cl, 400, "bad path"); return; }
    if (!strcmp(path, "/")) snprintf(path, sizeof path, "/index.html");
    if (!strcmp(path, "/app")) { http_moved(cl, "/app/"); return; }        /* the page of remote.h: its files are beside it */
    if (!strcmp(path, "/app/")) snprintf(path, sizeof path, "/app/index.html");

    char full[1024];
    if (snprintf(full, sizeof full, "%s%s", root, path) >= (int)sizeof full) {
        http_error(cl, 414, "uri too long"); return;
    }

    /* defence in depth: the resolved real path must stay under web_root */
    char rroot[PATH_MAX], rfile[PATH_MAX];
    if (!realpath(root, rroot) || !realpath(full, rfile) ||
        strncmp(rfile, rroot, strlen(rroot)) != 0) {
        http_error(cl, 404, "not found"); return;
    }

    int fd = open(rfile, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { http_error(cl, 404, "not found"); return; }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd); http_error(cl, 404, "not found"); return;
    }
    if (st.st_size > 240 * 1024) {     /* must fit a single per-client TX buffer */
        close(fd); http_error(cl, 413, "too large"); return;
    }

    char hdr[256];
    int hn = snprintf(hdr, sizeof hdr,
        "HTTP/1.0 200 OK\r\nContent-Type: %s\r\nContent-Length: %lld\r\n"
        "Cache-Control: no-store\r\nConnection: close\r\n\r\n",
        mime_for(path), (long long)st.st_size);
    if (hn > 0) tx_append(cl, (const uint8_t *)hdr, (size_t)hn);

    uint8_t buf[8192];
    ssize_t r;
    while ((r = read(fd, buf, sizeof buf)) > 0)
        tx_append(cl, buf, (size_t)r);
    close(fd);

    cl->rxlen = 0;
    cl->want_close = true;
}

void control_on_accept(control_t *c)
{
    if (!c || c->lfd < 0) return;
    for (;;) {
        int fd = accept(c->lfd, NULL, NULL);
        if (fd < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) break;
            break;
        }
        if (c->n >= CONTROL_MAX_CLIENTS) { close(fd); continue; }
        set_nonblock(fd);
        int one = 1;        /* what is said goes at once: it is small, and the next one is not worth waiting for */
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        cclient *cl = &c->cl[c->n++];
        memset(cl, 0, sizeof *cl);
        cl->fd = fd;
        cl->authed = false;   /* admin (config/power) starts off; open commands work */
        cl->last_rx_ms = mono_ms();
        cl->last_ping_ms = cl->last_rx_ms;
        /* hello+snapshot is sent once the protocol is known: immediately for a
         * raw client (on its first bytes we may still flip to WS), or after the
         * WS upgrade. We defer until the first read so we don't pre-send to a
         * browser that is about to upgrade. */
    }
}

void control_on_client_readable(control_t *c, int fd)
{
    if (!c) return;
    cclient *cl = find_client(c, fd);
    if (!cl) return;

    for (int full = 0;;) {
        if (cl->rxlen >= sizeof cl->rx) {
            /* What is complete in it makes room: who talks here can send a second and more at once after a stall. The
             * rest of that waits for the next turn, so that nobody keeps this loop for themselves. */
            if (cl->ws) ws_process(c, cl);
            if (cl->rxlen >= sizeof cl->rx)
                cl->dead = true;        /* full with no frame boundary: oversized line/frame -> drop */
            if (cl->dead || ++full == RX_ROUNDS) break;
        }
        ssize_t r = recv(cl->fd, cl->rx + cl->rxlen, sizeof cl->rx - cl->rxlen, 0);
        if (r > 0) {
            cl->rxlen += (size_t)r;
            cl->last_rx_ms = mono_ms();
            continue;
        }
        if (r == 0) { cl->dead = true; break; }       /* peer closed */
        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
        if (errno == EINTR) continue;
        cl->dead = true; break;
    }

    if (!cl->dead && cl->rxlen > 0) {
        /* protocol detection on the very first bytes (need >=4 to decide) */
        if (!cl->ws && !cl->ws_handshaking) {
            if (cl->rxlen < 4) {
                /* not enough bytes to tell GET from JSON yet — wait */
                goto flush;
            } else if (memcmp(cl->rx, "GET ", 4) == 0) {
                cl->ws_handshaking = true;
            } else {
                /* raw newline-JSON, open connection: announce before the first line */
                send_hello_and_state(c, cl);
            }
        }

        if (cl->ws_handshaking) {
            /* accumulate until the header terminator, cap at CONTROL_WS_HS_CAP */
            if (cl->rxlen > CONTROL_WS_HS_CAP) {
                cl->dead = true;
            } else if (memcasestr((const char *)cl->rx, cl->rxlen, "\r\n\r\n")) {
                /* a Sec-WebSocket-Key means a WS upgrade; any other GET is a plain
                 * HTTP request for the dashboard's static files. */
                if (memcasestr((const char *)cl->rx, cl->rxlen, "Sec-WebSocket-Key:")) {
                    if (!ws_do_handshake(c, cl)) cl->dead = true;
                } else {
                    cl->ws_handshaking = false;
                    http_serve_file(c, cl);
                }
            }
        } else if (cl->ws) {
            ws_process(c, cl);
        } else {
            /* raw client (first or subsequent lines) */
            line_process(c, cl);
        }
    }

flush:
    /* flush even when dead: a command path can mark the client dead AND queue a
     * final reply (e.g. "auth failed", "auth required", or an HTTP response) that
     * must reach the client before reap_dead closes the fd. */
    tx_flush(cl);
    reap_dead(c);
}

void control_on_client_writable(control_t *c, int fd)
{
    if (!c) return;
    cclient *cl = find_client(c, fd);
    if (!cl) return;
    tx_flush(cl);
    reap_dead(c);
}

static double dbfs(double v) { return v > 1.0 ? 20.0 * log10(v / 32768.0) : -90.0; }

static void level_tick(control_t *c, uint64_t now_ms)
{
    if (!c->level_until || now_ms - c->level_at < LEVEL_EVERY_MS) return;
    c->level_at = now_ms;
    if (now_ms >= c->level_until || c->n == 0) {
        c->level_until = 0;
        audio_level_enable(c->audio, 0, false);
        return;
    }
    audio_level_t l;
    bool got = audio_level_take(c->audio, 0, &l);
    char msg[160];
    snprintf(msg, sizeof msg,
        "{\"type\":\"level\",\"ts\":%llu,\"carrier\":%s,\"peak_db\":%.1f,\"rms_db\":%.1f,\"clipped\":%d}",
        (unsigned long long)ts_now_ms(), got ? "true" : "false", got ? dbfs(l.peak) : -90.0,
        got ? dbfs(l.rms) : -90.0, l.clipped);
    broadcast_json(c, msg);
}

/* ---- the audio meter, and listening: everything is made here, on the main thread, of the copies the audio thread leaves ---- */

static void listen_over(cclient *cl, const char *why)
{
    char msg[160];
    cl->listen.on = false;
    snprintf(msg, sizeof msg, "{\"type\":\"listen\",\"on\":false,\"stream\":%u,\"why\":\"%s\"}", cl->listen.stream, why);
    ctrl_send_json(cl, msg);
}

/* What was gathered goes out as one block: version, side, stream, number, samples, all of it little-endian. A page that
 * is behind gets no more until it has said what it has: what does not go now is never sent. */
static void listen_block(cclient *cl, uint64_t now)
{
    listen_t *l = &cl->listen;
    uint8_t b[LISTEN_HEAD + 2 * LISTEN_SAMPLES];
    int n = l->n;
    l->n = 0;
    if (l->sent - l->heard >= LISTEN_AHEAD)
        return;
    if (l->sent == l->heard)
        l->since = now;
    l->sent++;
    b[0] = 1;
    b[1] = (uint8_t)l->side;
    b[2] = (uint8_t)l->stream;
    b[3] = (uint8_t)(l->stream >> 8);
    for (int i = 0; i < 4; i++) b[4 + i] = (uint8_t)(l->sent >> (8 * i));
    for (int i = 0; i < n; i++) {
        b[LISTEN_HEAD + 2 * i]     = (uint8_t)l->pcm[i];
        b[LISTEN_HEAD + 2 * i + 1] = (uint8_t)((uint16_t)l->pcm[i] >> 8);
    }
    ws_send_frame(cl, 2, b, (size_t)(LISTEN_HEAD + 2 * n));
}

static void listen_period(cclient *cl, const audio_tap_t *t, uint64_t now)
{
    listen_t *l = &cl->listen;
    int side = l->src == LISTEN_AUTO ? t->out != NULL : l->src == LISTEN_OUT;
    const int16_t *pcm = side ? t->out : t->in;
    if (l->n && (!pcm || side != l->side))      /* the end of a transmission, or of what came in before it: no block has both */
        listen_block(cl, now);
    l->side = side;
    for (int i = 0; pcm && i < t->frames; i++) {
        l->pcm[l->n++] = pcm[i];
        if (l->n == LISTEN_SAMPLES) listen_block(cl, now);
    }
}

/* One of the two in a "meter" message. `what` is what is left to say when nothing came: "idle" or "none". */
static size_t meter_side(char *out, size_t cap, const char *name, const char *more, const meter_read_t *r, const char *what)
{
    size_t o = 0;
    if (!r->samples) {
        JAPPEND(out, cap, o, "\"%s\":{\"state\":\"%s\"}", name, what);
        return o;
    }
    JAPPEND(out, cap, o, "\"%s\":{\"state\":\"ok\"%s,\"peak_db\":%.1f,\"rms_db\":%.1f,\"clipped\":%d,\"bands\":", name, more,
            r->peak_db, r->rms_db, r->clipped);
    for (int b = 0; b < METER_BANDS && r->spectrum; b++)
        JAPPEND(out, cap, o, "%s%ld", b ? "," : "[", lrint(r->band_db[b]));
    JAPPEND(out, cap, o, "%s}", r->spectrum ? "]" : "null");
    return o;
}

static void meter_send(control_t *c, uint64_t now, const char *none)
{
    meter_read_t in, out;
    char body[1600], msg[1800], more[40];
    size_t o = 0;
    meter_take(c->meter[0], &in);
    meter_take(c->meter[1], &out);
    o += meter_side(body, sizeof body, "in", engine_cos_open(c->eng) ? ",\"carrier\":true" : ",\"carrier\":false", &in, none);
    body[o++] = ',';
    /* What goes to the transmitter: "clipped" is what this program cut when it mixed it (the audio thread counts that
     * where it does it), and nothing else. A sample at the end of the scale that a link's decoder gave so, and that
     * went out as it came, was cut by nobody here: those are told beside it, as "full_scale", and by the peak. */
    snprintf(more, sizeof more, ",\"full_scale\":%d", out.clipped);
    out.clipped = c->out_cut;
    c->out_cut = 0;
    meter_side(body + o, sizeof body - o, "out", more, &out, in.samples ? "idle" : none);
    for (int i = 0; i < c->n; i++) {
        cclient *cl = &c->cl[i];
        if (cl->dead || now >= cl->meter_until || cl->full)     /* it is behind already: this one would be old when it came */
            continue;
        snprintf(msg, sizeof msg, "{\"type\":\"meter\",\"t\":%ld,\"dt\":%llu,\"rate\":%d,\"band_hz\":%g,%s}", cl->meter_stamp,
                 (unsigned long long)(now - cl->meter_since), c->cfg->audio.sample_rate, meter_band_hz(c->meter[0]), body);
        ctrl_send_json(cl, msg);
    }
}

static void who_taps(const control_t *c, uint64_t now, bool *look, bool *hear)
{
    *look = *hear = false;
    for (int i = 0; i < c->n; i++)
        if (!c->cl[i].dead) {
            *look |= now < c->cl[i].meter_until;
            *hear |= c->cl[i].listen.on;
        }
}

static void tap_tick(control_t *c, uint64_t now)
{
    bool look, hear;
    audio_tap_t t;
    who_taps(c, now, &look, &hear);
    if (!look && !hear && !remote_taps(c->remote)) {
        if (c->tapped) audio_tap_enable(c->audio, 0, false);
        c->tapped = c->looked = false;
        return;
    }
    for (int k = 0; k < 2; k++)
        if (look && !c->meter[k]) {
            if (!(c->meter[k] = meter_new(c->cfg->audio.sample_rate, k ? 0 : METER_HUM_HZ))) return;
            if (k) meter_clip_at(c->meter[k], INT16_MIN, INT16_MAX);      /* what goes out: the two ends of the scale ("full_scale") */
        }
    if (!c->tapped) {
        if (!audio_tap_enable(c->audio, 0, true)) return;
        c->tapped = true;
        c->tap_at = c->tap_seen = now;
    }
    bool late = now - c->tap_seen > TAP_LATE_MS;        /* then what waits is left out, and no page had the time to say anything */
    c->tap_seen = now;
    for (int i = 0; i < c->n && late; i++) {
        c->cl[i].listen.n = 0;
        c->cl[i].listen.since = now;
    }
    if (look && (!c->looked || late)) {                 /* nothing from the last time somebody looked */
        meter_reset(c->meter[0]);
        meter_reset(c->meter[1]);
        c->tap_new = 0;
        c->out_cut = 0;
        c->meter_at = now;
    }
    c->looked = look;
    while (audio_tap_take(c->audio, 0, &t)) {
        bool follows = t.seq == c->tap_seq + 1;
        c->tap_seq = t.seq;
        c->tap_at = now;
        remote_tap(c->remote, &t, late);
        if (late) continue;
        if (look) {
            c->tap_new++;
            if (!follows) meter_cut(c->meter[0]);
            if (!follows || !t.out) meter_cut(c->meter[1]);
            meter_push(c->meter[0], t.in, t.frames);
            if (t.out) { meter_push(c->meter[1], t.out, t.frames); c->out_cut += t.cut; }
        }
        for (int i = 0; i < c->n && hear; i++)
            if (!c->cl[i].dead && c->cl[i].listen.on) listen_period(&c->cl[i], &t, now);
    }
    for (int i = 0; i < c->n && hear; i++) {
        listen_t *l = &c->cl[i].listen;
        if (!c->cl[i].dead && l->on && l->sent != l->heard && now - l->since > LISTEN_LOST_MS)
            listen_over(&c->cl[i], "the page did not say any more that it plays this");
    }
    if (!look || now - c->meter_at < (c->tap_new ? METER_EVERY_MS : METER_GONE_MS)) return;
    if (!c->tap_new && now - c->tap_at < METER_GONE_MS) return;
    meter_send(c, now, "none");
    c->tap_new = 0;
    c->meter_at = now;
}

static int tap_wait_ms(const control_t *c, uint64_t now_ms)
{
    bool look, hear;
    who_taps(c, now_ms, &look, &hear);
    if (hear) return LISTEN_SAMPLES * 1000 / 2 / (c->cfg->audio.sample_rate > 0 ? c->cfg->audio.sample_rate : 16000);
    if (!look) return -1;
    uint64_t due = c->meter_at + METER_EVERY_MS;
    return !c->looked || due <= now_ms ? 10 : due - now_ms < METER_EVERY_MS ? (int)(due - now_ms) : METER_EVERY_MS;
}

int control_wait_ms(const control_t *c, uint64_t now_ms)
{
    if (!c) return -1;
    int tap = tap_wait_ms(c, now_ms), remote = remote_wait_ms(c->remote);
    return tap < 0 || (remote >= 0 && remote < tap) ? remote : tap;
}

/* The channel, or what the S-meter is read for, was changed while running (radioctl.c): everybody gets a new snapshot. */
static void channel_tick(control_t *c)
{
    if (c->cfg->n_radios < 1) return;
    const radio_config_t *r = &c->cfg->radios[0];
    const uint32_t is[7] = { r->freq_rx_hz, r->freq_tx_hz, (uint32_t)r->bandwidth, (uint32_t)r->ctcss_tx,
                             r->smeter_notenna2, (uint32_t)r->smeter_rssi_lo, (uint32_t)r->smeter_rssi_hi };
    if (!memcmp(is, c->shown, sizeof is)) return;
    bool first = c->shown[0] == 0;
    memcpy(c->shown, is, sizeof is);
    if (first || c->n == 0) return;
    char snap[SNAP_MAX];
    build_snapshot(c, NULL, snap, sizeof snap);
    broadcast_json(c, snap);
}

/* A station said who it is, or more of it, or its opening of the squelch is over: everybody gets a new snapshot. */
static void station_tick(control_t *c)
{
    if (!c->audio || !audio_station(c->audio, 0, &c->station)) return;      /* (it is being written: that wakes this loop again) */
    bool same = c->station.total == c->station_told.total && c->station.frames == c->station_told.frames;
    c->station_told = c->station;
    if (!same && c->n > 0) control_push_state(c);
}

void control_tick(control_t *c, uint64_t now_ms)
{
    if (!c) return;
    level_tick(c, now_ms);
    channel_tick(c);
    station_tick(c);
    if (c->audio) tap_tick(c, now_ms);
    remote_tick(c->remote, now_ms);         /* after that: what is there of an over is heard before it ends */
    for (int i = 0; i < c->n; i++) {
        cclient *cl = &c->cl[i];
        if (cl->dead) continue;
        if (now_ms - cl->last_rx_ms > CONTROL_IDLE_MS) { cl->dead = true; continue; }
        if (!cl->ws_handshaking &&                        /* heartbeat EVERY client (open too) */
            now_ms - cl->last_ping_ms > CONTROL_HB_MS) {
            if (cl->ws) ws_send_ping(cl);                 /* browser auto-pongs -> not reaped */
            ctrl_send_json(cl, "{\"type\":\"ping\"}");    /* app-level keepalive (raw clients) */
            cl->last_ping_ms = now_ms;
        }
        if (!cl->dead) tx_flush(cl);
    }
    reap_dead(c);
}

void control_free(control_t *c)
{
    if (!c) return;
    /* detach from the engine so no late event_cb fires into freed memory */
    if (c->eng) engine_set_event_cb(c->eng, NULL, NULL);
    remote_free(c->remote);         /* first: it lets go of the key, and the clients are still there to be told */
    for (int i = 0; i < c->n; i++) {
        if (c->cl[i].fd >= 0) close(c->cl[i].fd);
        free(c->cl[i].tx);
    }
    if (c->lfd >= 0) close(c->lfd);
    if (c->tapped) audio_tap_enable(c->audio, 0, false);
    meter_free(c->meter[0]);
    meter_free(c->meter[1]);
    free(c);
}
