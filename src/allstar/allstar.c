/*
 * allstar.c — AllStarLink IAX2 client (see allstar.h).
 *
 * One worker thread, one unconnected UDP socket, doing two things:
 *   1. keeps this hotspot REGISTERED on the public ASL network (register +
 *      re-register before expiry), and
 *   2. holds at most one CALL to the selected node (*3<node>#): IAX2 call setup
 *      (NEW -> CALLTOKEN -> NEW+token -> [AUTHREQ/AUTHREP] -> ACCEPT -> ANSWER)
 *      and a bidirectional audio bridge — engine Opus@16k <-> 8k PCM <-> G.711
 *      µ-law voice frames. Validated against the live network (tools/iax_*_test.c).
 *
 * allstar_connected() reports call_up (a real call), never mere registration, so
 * the engine only relays audio when a node call is actually established.
 *
 * Threading: lock-free. tx/rx/evt SPSC rings + two eventfds; running / registered
 * / call_up / sel_node / tx_stop_req are C11 atomics. The call state struct is
 * private to the worker thread.
 */
#include "allstar.h"
#include "iax2.h"
#include "../util.h"
#include "../log.h"
#include "../opus_codec.h"
#include "g726.h"
#include "../bm/resample.h"

#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <unistd.h>
#include <stdatomic.h>
#include <pthread.h>
#include <errno.h>
#include <poll.h>
#include <time.h>
#include <netdb.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/eventfd.h>

#define AS_OPUS_MAX     512   /* matches AH_MAX_OPUS                       */
#define AS_RING_SLOTS   32
#define AS_SCALL_MAX    0x7FF0
#define AS_PCM8_20MS    160   /* one 20 ms G.711 frame @8k = 160 samples/bytes */
#define AS_CALL_PING_MS 4000  /* keepalive cadence on an active call       */
#define AS_RX_IDLE_MS   1000  /* inbound talker considered stopped after this */
#define AS_RX_VAD_THRESH 500  /* |sample| above this = real audio (not silence) */
#define AS_RX_VAD_HANG_MS 800 /* keep the RX gate open this long after voice    */

/* ---- G.711 -----------------------------------------------------------------
 * ulaw2lin, lin2alaw and alaw2lin follow ulaw2linear, linear2alaw and
 * alaw2linear of Sun Microsystems' g711.c, in the copy GNU Radio carries
 * (https://github.com/gnuradio/gnuradio, gr-vocoder/lib/g7xx/g711.c as read at
 * commit 651667e0ebfcf005ee8ef33903ac7eb6781ee573), modified for SmartSPOT
 * (16-bit linear samples). lin2ulaw is the widespread 16-bit form of the
 * µ-law encoder (bias 0x84, clip 32635); which copy it was taken from is not
 * recorded. Named here on 2026-12-20 (docs/PROVENANCE.md). g711.c carries this
 * notice, in full:
 *
 *   This source code is a product of Sun Microsystems, Inc. and is provided
 *   for unrestricted use.  Users may copy or modify this source code without
 *   charge.
 *
 *   SUN SOURCE CODE IS PROVIDED AS IS WITH NO WARRANTIES OF ANY KIND INCLUDING
 *   THE WARRANTIES OF DESIGN, MERCHANTIBILITY AND FITNESS FOR A PARTICULAR
 *   PURPOSE, OR ARISING FROM A COURSE OF DEALING, USAGE OR TRADE PRACTICE.
 *
 *   Sun source code is provided with no support and without any obligation on
 *   the part of Sun Microsystems, Inc. to assist in its use, correction,
 *   modification or enhancement.
 *
 *   SUN MICROSYSTEMS, INC. SHALL HAVE NO LIABILITY WITH RESPECT TO THE
 *   INFRINGEMENT OF COPYRIGHTS, TRADE SECRETS OR ANY PATENTS BY THIS SOFTWARE
 *   OR ANY PART THEREOF.
 *
 *   In no event will Sun Microsystems, Inc. be liable for any lost revenue
 *   or profits or other special, indirect and consequential damages, even if
 *   Sun has been advised of the possibility of such damages.
 *
 *   Sun Microsystems, Inc.
 *   2550 Garcia Avenue
 *   Mountain View, California  94043
 */

/* ---- G.711 µ-law ---- */
static uint8_t lin2ulaw(int16_t pcm)
{
    const int BIAS = 0x84, CLIP = 32635;
    int sign = (pcm >> 8) & 0x80;
    if (sign) pcm = (int16_t)-pcm;
    if (pcm > CLIP) pcm = CLIP;
    pcm = (int16_t)(pcm + BIAS);
    int exp = 7, mask = 0x4000;
    while (exp > 0 && (pcm & mask) == 0) { exp--; mask >>= 1; }
    int mant = (pcm >> (exp + 3)) & 0x0F;
    return (uint8_t)~(sign | (exp << 4) | mant);
}
static int16_t ulaw2lin(uint8_t u)
{
    u = (uint8_t)~u;
    int sign = u & 0x80, exp = (u >> 4) & 0x07, mant = u & 0x0F;
    int s = ((mant << 3) + 0x84) << exp;
    s -= 0x84;
    return (int16_t)(sign ? -s : s);
}

/* ---- G.711 A-law ---- */
static uint8_t lin2alaw(int16_t pcm)
{
    static const int seg_end[8] = {0x1F,0x3F,0x7F,0xFF,0x1FF,0x3FF,0x7FF,0xFFF};
    int mask, seg, val = pcm >> 3;          /* 13-bit magnitude domain */
    if (val >= 0) mask = 0xD5;              /* sign bit = 1 */
    else { mask = 0x55; val = -val - 1; if (val < 0) val = 0; }
    for (seg = 0; seg < 8; seg++) if (val <= seg_end[seg]) break;
    if (seg >= 8) return (uint8_t)(0x7F ^ mask);
    uint8_t a = (uint8_t)(seg << 4);
    a |= (uint8_t)((seg < 2) ? ((val >> 1) & 0x0F) : ((val >> seg) & 0x0F));
    return (uint8_t)(a ^ mask);
}
static int16_t alaw2lin(uint8_t a)
{
    a ^= 0x55;
    int t = (a & 0x0F) << 4;
    int seg = (a & 0x70) >> 4;
    switch (seg) {
        case 0:  t += 8; break;
        case 1:  t += 0x108; break;
        default: t += 0x108; t <<= seg - 1;
    }
    return (int16_t)((a & 0x80) ? t : -t);
}

/* Decode `nbytes` of IAX codec `fmt` into up to `maxs` PCM8 samples; returns the
 * sample count. SLIN is 16-bit big-endian (network order); ulaw/alaw 1 byte/sample;
 * G726 (AAL2) carries adaptation in `g` (per-call decode state). */
static int dec_fmt(g726_state *g, uint32_t fmt, const uint8_t *in, int nbytes, int16_t *pcm, int maxs)
{
    int n = 0;
    if (fmt == IAX_FMT_G726_AAL2) {
        n = g726_aal2_decode(g, in, nbytes, pcm, maxs);
    } else if (fmt == IAX_FMT_SLIN) {
        for (int i = 0; i + 1 < nbytes && n < maxs; i += 2)
            pcm[n++] = (int16_t)((in[i] << 8) | in[i + 1]);
    } else if (fmt == IAX_FMT_ALAW) {
        for (int i = 0; i < nbytes && n < maxs; i++) pcm[n++] = alaw2lin(in[i]);
    } else {                                /* ULAW (and the 0 default) */
        for (int i = 0; i < nbytes && n < maxs; i++) pcm[n++] = ulaw2lin(in[i]);
    }
    return n;
}
/* Encode `nsamp` PCM8 samples to IAX codec `fmt`; returns bytes written to `out`.
 * G726 (AAL2) carries adaptation in `g` (per-call encode state). */
static int enc_fmt(g726_state *g, uint32_t fmt, const int16_t *pcm, int nsamp, uint8_t *out)
{
    if (fmt == IAX_FMT_G726_AAL2) return g726_aal2_encode(g, pcm, nsamp, out);
    if (fmt == IAX_FMT_SLIN) {
        for (int i = 0; i < nsamp; i++) { out[2*i] = (uint8_t)(pcm[i] >> 8); out[2*i+1] = (uint8_t)pcm[i]; }
        return nsamp * 2;
    }
    if (fmt == IAX_FMT_ALAW) {
        for (int i = 0; i < nsamp; i++) out[i] = lin2alaw(pcm[i]);
        return nsamp;
    }
    for (int i = 0; i < nsamp; i++) out[i] = lin2ulaw(pcm[i]);
    return nsamp;
}

struct allstar {
    allstar_config_t cfg;
    audio_config_t   acfg;
    char node_str[16];        /* node number as a string (IAX2 username) */
    char node_callsign[32];   /* CALLING_NAME for outbound calls         */

    pthread_t        thread;
    _Atomic bool     running;
    _Atomic bool     registered;  /* registered on the ASL network */
    _Atomic bool     call_up;     /* a node call is established (drives allstar_connected) */
    _Atomic uint32_t sel_node;    /* selected target node (0 = idle) */
    _Atomic bool     tx_stop_req;

    frame_ring_t *tx_ring;   /* Opus in  (engine local-RX -> us) */
    frame_ring_t *rx_ring;   /* Opus out (us -> radio)           */
    int           rx_fd;     /* eventfd: rx audio ready          */
    frame_ring_t *evt_ring;  /* allstar_event_t                  */
    int           evt_fd;    /* eventfd: event ready             */
};

/* Worker-private call state. */
typedef enum { CALL_NONE = 0, CALL_TRYING, CALL_UP } call_state_t;
typedef struct {
    call_state_t       state;
    uint32_t           node;          /* node we are calling                */
    struct sockaddr_in peer;          /* its ip:port                        */
    uint16_t           scall;         /* our call number                    */
    uint16_t           dcall;         /* peer's call number                 */
    uint8_t            oseq, iseq;
    uint64_t           ts0;           /* call start (ms) for timestamps      */
    uint64_t           last_tx_ms;    /* last NEW (retransmit timer)         */
    uint64_t           last_ping_ms;
    uint64_t           last_rx_ms;    /* last inbound audio                  */
    bool               rx_active;     /* inbound talker in progress          */
    bool               tx_active;     /* outbound over in progress           */
    uint32_t           tx_ts;         /* outbound voice timestamp (ms), +20/frame */
    uint32_t           tx_ts_hi;      /* high 16 bits of tx_ts (mini-frame wrap)  */
    int16_t            tx_resid[AS_PCM8_20MS]; int tx_resid_n; /* leftover <20ms @8k out */
    int16_t            rx_resid[AS_PCM8_20MS]; int rx_resid_n; /* leftover <20ms @8k in  */
    uint8_t            token[256];    int token_len;
    uint64_t           voice_until;   /* RX VAD gate open until (ms); 0 = shut  */
    uint32_t           fmt;           /* negotiated IAX codec (IAX_FMT_*; 0 => ulaw) */
    g726_state         g726_enc, g726_dec; /* per-call ADPCM state (when fmt = G726) */
    int dbg_rx_cnt, dbg_rx_peak, dbg_rx_del; uint64_t dbg_ms;  /* rx-level diag  */
} call_t;

static void push_event(allstar_t *as, allstar_event_type_t t, uint32_t node, const char *call)
{
    allstar_event_t e = { .type = t, .node = node, .call = "" };
    if (call) snprintf(e.call, sizeof e.call, "%s", call);
    if (frame_ring_push(as->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1; ssize_t w = write(as->evt_fd, &one, sizeof one); (void)w;
    }
}

static void push_reject(allstar_t *as, uint32_t node, int code)
{
    allstar_event_t e = { .type = AS_CALL_REJECT, .node = node, .call = "", .code = code };
    if (frame_ring_push(as->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1; ssize_t w = write(as->evt_fd, &one, sizeof one); (void)w;
    }
}

static void backoff_sleep(allstar_t *as, int ms)
{
    while (ms > 0 && atomic_load(&as->running)) {
        int chunk = ms > 100 ? 100 : ms;
        struct timespec ts = { chunk / 1000, (long)(chunk % 1000) * 1000000L };
        nanosleep(&ts, NULL);
        ms -= chunk;
    }
}

/* Resolve a node -> ip:port via ASL DNS (<node>.nodes.allstarlink.org, port
 * 4569). DNS is reliable + rate-limit-free (the stats API was flaky/unreachable
 * and required popen+curl). NAT'd home nodes that listen on a non-4569 port are
 * a known limitation (servers/hubs/repeaters — the usual connect targets — are
 * on 4569). */
static int resolve_node(uint32_t node, struct sockaddr_in *out)
{
    char host[64];
    snprintf(host, sizeof host, "%u.nodes.allstarlink.org", node);
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_DGRAM }, *res = NULL;
    if (getaddrinfo(host, "4569", &hints, &res) != 0 || !res)
        return -1;
    memcpy(out, res->ai_addr, sizeof *out);
    freeaddrinfo(res);
    char ipstr[64];
    inet_ntop(AF_INET, &out->sin_addr, ipstr, sizeof ipstr);
    log_info("allstar: node %u -> %s:%u", node, ipstr, ntohs(out->sin_port));
    return 0;
}

/* REGREQ -> REGAUTH(MD5) -> REGREQ+MD5 -> REGACK on the shared socket (to the
 * reg server addr). Returns 0 on REGACK (refresh set), -1 otherwise. */
static int do_register(allstar_t *as, int sock, const struct sockaddr_in *reg,
                       uint16_t scall, uint16_t *refresh_out)
{
    uint8_t  oseq = 0, iseq = 0;
    uint16_t dcall = 0;
    uint8_t  pkt[512];
    int      last_n, sent_md5 = 0;

    int n = iax_full_hdr(pkt, scall, 0, 0, oseq, iseq, IAX_FT_IAX, IAX_REGREQ, 0);
    n = iax_ie_str(pkt, n, sizeof pkt, IE_USERNAME, as->node_str);
    n = iax_ie_u16(pkt, n, sizeof pkt, IE_REFRESH, 60);
    if (n < 0 || sendto(sock, pkt, n, 0, (const struct sockaddr *)reg, sizeof *reg) < 0)
        return -1;
    oseq++; last_n = n;

    for (int it = 0; it < 10 && atomic_load(&as->running); it++) {
        struct pollfd pf = { .fd = sock, .events = POLLIN };
        int pr = poll(&pf, 1, 2000);
        if (pr == 0) {
            uint8_t rt[512]; memcpy(rt, pkt, (size_t)last_n); iax_set_retransmit(rt);
            sendto(sock, rt, last_n, 0, (const struct sockaddr *)reg, sizeof *reg);
            continue;
        }
        if (pr < 0) { if (errno == EINTR) continue; break; }

        uint8_t rx[1500];
        struct sockaddr_in from; socklen_t fl = sizeof from;
        ssize_t r = recvfrom(sock, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
        if (r <= 0) break;
        if (from.sin_addr.s_addr != reg->sin_addr.s_addr) continue;   /* not the reg server */

        iax_frame_t f;
        if (iax_parse(rx, (int)r, &f) < 0 || !f.is_full || f.ftype != IAX_FT_IAX) continue;
        dcall = f.scall; iseq = (uint8_t)(f.oseq + 1);
        iax_ies_t ies; iax_parse_ies(f.body, f.body_len, &ies);

        if (f.sub == IAX_REGAUTH && !sent_md5) {
            if (!ies.have_authmethods || !(ies.authmethods & IAX_AUTH_MD5)) {
                log_warn("allstar: server requires non-MD5 auth (0x%x)", ies.authmethods); return -1;
            }
            if (!ies.have_challenge || ies.challenge[0] == '\0') {
                log_warn("allstar: REGAUTH without a challenge"); return -1;
            }
            char md5[33]; iax_md5_response(ies.challenge, as->cfg.password, md5);
            if (md5[0] == '\0') { log_warn("allstar: MD5 failed"); return -1; }
            n = iax_full_hdr(pkt, scall, dcall, 0, oseq, iseq, IAX_FT_IAX, IAX_REGREQ, 0);
            n = iax_ie_str(pkt, n, sizeof pkt, IE_USERNAME, as->node_str);
            n = iax_ie_str(pkt, n, sizeof pkt, IE_MD5RESULT, md5);
            n = iax_ie_u16(pkt, n, sizeof pkt, IE_REFRESH, 60);
            if (n < 0 || sendto(sock, pkt, n, 0, (const struct sockaddr *)reg, sizeof *reg) < 0) return -1;
            oseq++; last_n = n; sent_md5 = 1;
        } else if (f.sub == IAX_REGACK) {
            uint8_t ack[12];
            int an = iax_full_hdr(ack, scall, dcall, 0, oseq, iseq, IAX_FT_IAX, IAX_ACK, 0);
            sendto(sock, ack, an, 0, (const struct sockaddr *)reg, sizeof *reg);
            if (refresh_out) *refresh_out = ies.have_refresh ? ies.refresh : 60;
            if (ies.have_apparent)
                log_info("allstar: server sees us at %u.%u.%u.%u:%u (node %s)",
                         ies.apparent_ip[0], ies.apparent_ip[1], ies.apparent_ip[2],
                         ies.apparent_ip[3], ies.apparent_port, as->node_str);
            return 0;
        } else if (f.sub == IAX_REGREJ || f.sub == IAX_REJECT || f.sub == IAX_INVAL) {
            log_warn("allstar: registration rejected (%s)", ies.have_cause ? ies.cause : "no reason");
            return -1;
        }
    }
    return -1;
}

/* ---- call helpers (all on the shared unconnected socket) ---- */

static void call_sendto(int sock, call_t *c, const uint8_t *p, int n)
{
    sendto(sock, p, n, 0, (const struct sockaddr *)&c->peer, sizeof c->peer);
}

static int build_new(uint8_t *pkt, int cap, call_t *c, const char *mynode,
                     const char *callsign, const uint8_t *tok, int tok_len)
{
    char called[16]; snprintf(called, sizeof called, "%u", c->node);
    int n = iax_full_hdr(pkt, c->scall, 0, 0, 0, 0, IAX_FT_IAX, IAX_NEW, 0);
    n = iax_ie_u16(pkt, n, cap, IE_VERSION, IAX_PROTO_VERSION);
    n = iax_ie_str(pkt, n, cap, IE_CALLED_NUMBER, called);
    n = iax_ie_str(pkt, n, cap, IE_CALLING_NUMBER, mynode);   /* our node = CALLERID(num) for radio-secure */
    n = iax_ie_str(pkt, n, cap, IE_CALLING_NAME, callsign[0] ? callsign : mynode);
    /* ASL node-to-node terminates in the callee's [radio] type=user stanza (no
     * auth); the IAX2 USERNAME must be "radio" to match it. (Sending our node
     * number matched no user -> "No authority found".) */
    n = iax_ie_str(pkt, n, cap, IE_USERNAME, "radio");
    n = iax_ie_u32(pkt, n, cap, IE_CAPABILITY,
                   IAX_FMT_ULAW | IAX_FMT_ALAW | IAX_FMT_SLIN | IAX_FMT_G726_AAL2);
    n = iax_ie_u32(pkt, n, cap, IE_FORMAT, IAX_FMT_ULAW);   /* preferred; peer may pick another */
    /* CallToken IE, kept LAST. The stock ASL [radio] user has no
     * requirecalltoken line -> CALLTOKEN_DEFAULT -> required, and Asterisk's
     * handle_call_token() bare-REJECTs a NEW that carries NO calltoken IE
     * (Case 3) but CHALLENGES one that carries an EMPTY IE (Case 1). So always
     * advertise support with an empty IE on the first NEW; echo the real token
     * on the resend. (A token-less NEW only worked on calltoken-optional nodes
     * like the Parrot.) */
    if (tok && tok_len > 0)
        n = iax_ie_raw(pkt, n, cap, IE_CALLTOKEN_IE, tok, (uint8_t)tok_len);
    else
        n = iax_ie_raw(pkt, n, cap, IE_CALLTOKEN_IE, NULL, 0);   /* empty -> elicit challenge */
    return n;
}

static void call_start(allstar_t *as, int sock, call_t *c, uint32_t node)
{
    memset(c, 0, sizeof *c);
    c->node  = node;
    /* Unique call number per attempt (1..32000). A peer can keep a stale call
     * from a prior attempt alive; a unique scall means its frames carry a
     * different dcall, so they can't alias or tear down the live call. */
    static uint16_t scall_seq = 1000;   /* clear of the old fixed scall=2 (and its stale calls) */
    scall_seq = (uint16_t)(scall_seq >= 32000 ? 2 : scall_seq + 1);
    c->scall = scall_seq;
    if (resolve_node(node, &c->peer) != 0) {
        log_warn("allstar: cannot resolve node %u — re-select to retry", node);
        c->state = CALL_NONE;
        /* keep c->node = node so the worker does NOT re-attempt every loop
         * (no hammering); a fresh selection re-triggers a call_start. */
        return;
    }
    c->ts0 = mono_ms();
    uint8_t pkt[512];
    int n = build_new(pkt, sizeof pkt, c, as->node_str, as->node_callsign, NULL, 0);
    call_sendto(sock, c, pkt, n);
    c->oseq = 1;                   /* NEW is oseq 0 */
    c->last_tx_ms = mono_ms();
    c->state = CALL_TRYING;
    log_info("allstar: calling node %u", node);
}

/* send_hangup=false for peer-initiated teardown (don't HANGUP a peer that just
 * hung up); true when WE initiate (deselect / revert / disconnect). */
static void call_hangup(allstar_t *as, int sock, call_t *c, bool send_hangup)
{
    if (send_hangup && c->state != CALL_NONE && c->dcall) {
        uint8_t pkt[64];
        int n = iax_full_hdr(pkt, c->scall, c->dcall, mono_ms() - c->ts0,
                             c->oseq, c->iseq, IAX_FT_IAX, IAX_HANGUP, 0);
        n = iax_ie_str(pkt, n, sizeof pkt, IE_CAUSE, "normal clearing");
        call_sendto(sock, c, pkt, n);
    }
    if (c->state == CALL_UP) {
        if (c->rx_active) push_event(as, AS_TALKER_STOP, c->node, NULL);
        log_info("allstar: call to node %u ended", c->node);
    }
    atomic_store(&as->call_up, false);
    memset(c, 0, sizeof *c);
}

/* Send a control ACK for a received full frame. */
static void call_ack(int sock, call_t *c, uint32_t ts)
{
    uint8_t a[12];
    int n = iax_full_hdr(a, c->scall, c->dcall, ts, c->oseq, c->iseq, IAX_FT_IAX, IAX_ACK, 0);
    call_sendto(sock, c, a, n);
}

/* One inbound voice payload (µ-law @8k) -> Opus@16k -> rx_ring. Accumulates into
 * fixed 20 ms (160-sample) units so opus_encode always gets a valid frame size,
 * regardless of the peer's frame size (#6/#12). */
static void call_rx_audio(allstar_t *as, call_t *c, opus_chan_t *oc, resample_t *rs,
                          const uint8_t *ulaw, int nbytes)
{
    if (nbytes <= 0) return;
    if (nbytes > 1024) nbytes = 1024;
    uint64_t now = mono_ms();

    /* Decode the negotiated codec -> PCM8 once, tracking this burst's peak level. */
    int16_t pcm[1024];
    int nsamp = dec_fmt(&c->g726_dec, c->fmt, ulaw, nbytes, pcm, 1024);
    int peak = 0;
    for (int i = 0; i < nsamp; i++) {
        int a = pcm[i] < 0 ? -pcm[i] : pcm[i];
        if (a > peak) peak = a;
    }
    c->dbg_rx_cnt++;
    if (peak > c->dbg_rx_peak) c->dbg_rx_peak = peak;

    /* VAD squelch: app_rpt streams audio CONTINUOUSLY while linked — including
     * digital silence / comfort noise when the far end is idle. Forward only
     * real audio so the hotspot never keys the RF on silence. Open on level,
     * hold open a hang time so speech gaps don't chop the over. */
    if (peak >= AS_RX_VAD_THRESH) c->voice_until = now + AS_RX_VAD_HANG_MS;
    if (now >= c->voice_until) {           /* silence -> drop; the engine unkeys */
        c->rx_resid_n = 0;
        return;
    }
    c->dbg_rx_del++;

    c->last_rx_ms = now;
    if (!c->rx_active) {
        c->rx_active = true;
        push_event(as, AS_TALKER_START, c->node, NULL);
    }
    int16_t buf[AS_PCM8_20MS + 1024];
    int bn = c->rx_resid_n;
    if (bn) memcpy(buf, c->rx_resid, (size_t)bn * sizeof(int16_t));
    for (int i = 0; i < nsamp; i++) buf[bn++] = pcm[i];
    int off = 0;
    for (; off + AS_PCM8_20MS <= bn; off += AS_PCM8_20MS) {
        int16_t p16[640];
        int n16 = resample_up_8k_16k(rs, buf + off, AS_PCM8_20MS, p16);   /* 160 -> 320 */
        uint8_t op[AS_OPUS_MAX];
        int ol = opus_chan_encode(oc, p16, n16, op, sizeof op);
        if (ol > 0 && frame_ring_push(as->rx_ring, op, (size_t)ol) == 0) {
            uint64_t one = 1; ssize_t w = write(as->rx_fd, &one, sizeof one); (void)w;
        }
    }
    c->rx_resid_n = bn - off;
    if (c->rx_resid_n) memmove(c->rx_resid, buf + off, (size_t)c->rx_resid_n * sizeof(int16_t));
}

/* Drain queued outbound Opus -> µ-law voice frames to the call peer. Carries a
 * residual of <20ms 8k samples across calls (no sample loss / phase slip), and
 * timestamps from a per-call counter that steps +20ms per frame (monotonic, no
 * mini-frame collisions) seeded at each over's start (#7/#8/#13/#14). */
static void call_tx_audio(allstar_t *as, int sock, call_t *c, opus_chan_t *oc, resample_t *rs)
{
    uint8_t opus[AS_OPUS_MAX];
    ssize_t ol;
    while ((ol = frame_ring_pop(as->tx_ring, opus, sizeof opus)) > 0) {
        int16_t p16[1920], p8[960];
        int n16 = opus_chan_decode(oc, opus, (int)ol, p16, 1920);
        if (n16 <= 0) continue;
        int n8 = resample_down_16k_8k(rs, p16, n16, p8);

        int16_t buf[AS_PCM8_20MS + 960];
        int bn = c->tx_resid_n;
        if (bn) memcpy(buf, c->tx_resid, (size_t)bn * sizeof(int16_t));
        memcpy(buf + bn, p8, (size_t)n8 * sizeof(int16_t));
        bn += n8;

        int off = 0;
        for (; off + AS_PCM8_20MS <= bn; off += AS_PCM8_20MS) {
            bool full;
            if (!c->tx_active) {
                c->tx_ts     = (uint32_t)(mono_ms() - c->ts0);  /* over start: align to wall clock */
                c->tx_ts_hi  = c->tx_ts >> 16;
                c->tx_active = true;
                full = true;                                    /* establish format + ts base */
            } else {
                uint32_t hi = c->tx_ts >> 16;
                full = (hi != c->tx_ts_hi);                     /* ts wrapped -> resync */
                c->tx_ts_hi = hi;
            }
            uint8_t enc[2 * AS_PCM8_20MS];   /* SLIN = 2 bytes/sample; ulaw/alaw = 1 */
            int enc_n = enc_fmt(&c->g726_enc, c->fmt, buf + off, AS_PCM8_20MS, enc);
            if (full) {
                uint8_t fr[12 + 2 * AS_PCM8_20MS];
                int n = iax_full_hdr(fr, c->scall, c->dcall, c->tx_ts, c->oseq, c->iseq,
                                     IAX_FT_VOICE, c->fmt ? c->fmt : IAX_FMT_ULAW, 0);
                memcpy(fr + n, enc, (size_t)enc_n);
                call_sendto(sock, c, fr, n + enc_n);
                c->oseq++;
            } else {
                uint8_t mf[4 + 2 * AS_PCM8_20MS];
                int n = iax_mini_hdr(mf, c->scall, (uint16_t)(c->tx_ts & 0xFFFF));
                memcpy(mf + n, enc, (size_t)enc_n);
                call_sendto(sock, c, mf, n + enc_n);
            }
            c->tx_ts += 20;
        }
        c->tx_resid_n = bn - off;
        if (c->tx_resid_n) memmove(c->tx_resid, buf + off, (size_t)c->tx_resid_n * sizeof(int16_t));
    }
    if (atomic_load(&as->tx_stop_req)) {   /* over ended: next over re-sends a full frame */
        c->tx_active  = false;
        c->tx_resid_n = 0;
        atomic_store(&as->tx_stop_req, false);
    }
}

/* Handle one full/mini frame received from the active call peer. */
static void call_on_frame(allstar_t *as, int sock, call_t *c, opus_chan_t *oc, resample_t *rs,
                          const iax_frame_t *f)
{
    if (!f->is_full) {                 /* mini frame = audio */
        if (c->state == CALL_UP && f->scall == c->dcall)
            call_rx_audio(as, c, oc, rs, f->body, f->body_len);
        return;
    }
    /* Full frame: must be addressed to OUR current call (dcall == our scall).
     * The peer may still have stale calls from earlier attempts it hasn't torn
     * down; with a unique per-call scall those frames carry a different dcall,
     * so ignore them — they can't tear down or alias the live call. */
    if (f->dcall != c->scall)
        return;
    c->dcall = f->scall;
    c->iseq  = (uint8_t)(f->oseq + 1);
    iax_ies_t ies; iax_parse_ies(f->body, f->body_len, &ies);
    /* Reliably ACK every full frame except transport acks/naks, so the peer's
     * reliable frames (PONG, TEXT, LAGRQ, control, ...) aren't retransmitted.
     * Without this, unacked frames pile up and the peer drops the call (~46 s);
     * we previously only ACKed VOICE/CONTROL/ACCEPT. */
    if (!(f->ftype == IAX_FT_IAX &&
          (f->sub == IAX_ACK || f->sub == IAX_INVAL || f->sub == IAX_VNAK)))
        call_ack(sock, c, f->ts);

    if (f->ftype == IAX_FT_VOICE) {
        call_ack(sock, c, f->ts);
        if (c->state == CALL_UP) call_rx_audio(as, c, oc, rs, f->body, f->body_len);
        return;
    }
    if (f->ftype == IAX_FT_CONTROL) {
        call_ack(sock, c, f->ts);
        if (f->sub == IAX_CTL_ANSWER) {
            if (c->state != CALL_UP) {
                c->state = CALL_UP;
                atomic_store(&as->call_up, true);
                log_info("allstar: call up to node %u", c->node);
            }
        } else if (f->sub == IAX_CTL_HANGUP) {
            log_info("allstar: node %u hung up", c->node);
            call_hangup(as, sock, c, false);
        }
        return;
    }
    if (f->ftype != IAX_FT_IAX) return;

    switch (f->sub) {
    case IAX_CALLTOKEN: {
        if (ies.calltoken_len > 0 && ies.calltoken_len <= (int)sizeof c->token) {
            memcpy(c->token, ies.calltoken, (size_t)ies.calltoken_len);
            c->token_len = ies.calltoken_len;   /* kept for retransmits */
        }
        uint8_t pkt[512];
        int n = build_new(pkt, sizeof pkt, c, as->node_str, as->node_callsign,
                          c->token, c->token_len);
        call_sendto(sock, c, pkt, n);
        c->last_tx_ms = mono_ms();
        break; }
    case IAX_AUTHREQ: {
        char md5[33]; iax_md5_response(ies.challenge, as->cfg.password, md5);
        uint8_t pkt[128];
        int n = iax_full_hdr(pkt, c->scall, c->dcall, mono_ms() - c->ts0, c->oseq, c->iseq,
                             IAX_FT_IAX, IAX_AUTHREP, 0);
        n = iax_ie_str(pkt, n, sizeof pkt, IE_MD5RESULT, md5);
        call_sendto(sock, c, pkt, n);
        c->oseq++;
        break; }
    case IAX_ACCEPT:
        call_ack(sock, c, f->ts);
        c->fmt = (ies.format == IAX_FMT_ULAW || ies.format == IAX_FMT_ALAW ||
                  ies.format == IAX_FMT_SLIN || ies.format == IAX_FMT_G726_AAL2)
                 ? ies.format : IAX_FMT_ULAW;
        if (c->fmt == IAX_FMT_G726_AAL2) { g726_init(&c->g726_enc); g726_init(&c->g726_dec); }
        log_info("allstar: node %u accepted (format 0x%x -> using 0x%x)",
                 c->node, ies.format, c->fmt);
        /* some peers go straight to audio without a CONTROL/ANSWER */
        if (c->state != CALL_UP) { c->state = CALL_UP; atomic_store(&as->call_up, true); }
        break;
    case IAX_PING:
    case IAX_POKE: {
        uint8_t pk[12];
        int n = iax_full_hdr(pk, c->scall, c->dcall, f->ts, c->oseq, c->iseq, IAX_FT_IAX, IAX_PONG, 0);
        call_sendto(sock, c, pk, n);
        break; }
    case IAX_LAGRQ: {                  /* peer measures round-trip lag; echo it back */
        uint8_t pk[12];
        int n = iax_full_hdr(pk, c->scall, c->dcall, f->ts, c->oseq, c->iseq, IAX_FT_IAX, IAX_LAGRP, 0);
        call_sendto(sock, c, pk, n);
        break; }
    case IAX_ACK:
    case IAX_PONG:
        break;
    case IAX_REJECT:
    case IAX_HANGUP:
    case IAX_INVAL:
        log_warn("allstar: node %u rejected the call: %s (cause %u)", c->node,
                 ies.have_cause ? ies.cause : "no reason given", ies.causecode);
        /* Announce only a GENUINE call-setup refusal: never came up, AND a real
         * cause. Q.850 cause 0 (unspecified/no cause IE) and 16 (normal
         * clearing) are NOT rejections — they show up when the far end hangs up
         * after a normal QSO, or when we immediately re-dial a node that just
         * cleared (transient reject). Don't speak those. Real refusals carry a
         * cause (e.g. 21 rejected, 50 no authority). */
        if (c->state != CALL_UP && ies.causecode != 0 && ies.causecode != 16)
            push_reject(as, c->node, ies.causecode);
        call_hangup(as, sock, c, false);
        break;
    default:
        call_ack(sock, c, f->ts);
        break;
    }
}

/* One unconnected UDP socket bound to a FIXED local port, so the external
 * (NAT) mapping is stable and forwardable — required for inbound reachability
 * (the network's reachability probe + others connecting in). bind failure is
 * non-fatal: outbound calls still work from an ephemeral port. */
static int udp_socket(int bind_port)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return -1;
    int one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (bind_port > 0) {
        struct sockaddr_in la = { .sin_family = AF_INET,
                                  .sin_addr.s_addr = htonl(INADDR_ANY),
                                  .sin_port = htons((uint16_t)bind_port) };
        if (bind(s, (struct sockaddr *)&la, sizeof la) < 0)
            log_warn("allstar: bind to local UDP %d failed (%s) — outbound only",
                     bind_port, strerror(errno));
        else
            log_info("allstar: bound local UDP port %d (forward it for inbound)", bind_port);
    }
    return s;
}

static int resolve_host(const char *host, int port, struct sockaddr_in *out)
{
    char portstr[16]; snprintf(portstr, sizeof portstr, "%d", port);
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_DGRAM }, *res = NULL;
    if (getaddrinfo(host, portstr, &hints, &res) != 0 || !res) return -1;
    memcpy(out, res->ai_addr, sizeof *out);
    freeaddrinfo(res);
    return 0;
}

static void *as_thread(void *arg)
{
    allstar_t *as = arg;
    opus_chan_t *oc = opus_chan_new(as->acfg.sample_rate, as->acfg.opus_bitrate,
                                    as->acfg.opus_complexity, (int)as->acfg.opus_application);
    resample_t  *rs = resample_new();
    if (!oc || !rs) {
        log_error("allstar: codec/resampler init failed");
        atomic_store(&as->running, false);
    }
    uint16_t reg_scall = 1;

    while (atomic_load(&as->running)) {
        struct sockaddr_in reg;
        if (resolve_host(as->cfg.register_host, as->cfg.register_port, &reg) != 0) {
            log_warn("allstar: cannot resolve %s", as->cfg.register_host);
            backoff_sleep(as, 5000); continue;
        }
        int sock = udp_socket(as->cfg.bind_port);
        if (sock < 0) { backoff_sleep(as, 5000); continue; }

        if (reg_scall == 0 || reg_scall > AS_SCALL_MAX) reg_scall = 1;
        uint16_t refresh = 60;
        if (do_register(as, sock, &reg, reg_scall++, &refresh) != 0) {
            close(sock); backoff_sleep(as, 10000); continue;
        }
        log_info("allstar: registered as node %s on %s (refresh %us)",
                 as->node_str, as->cfg.register_host, refresh);
        atomic_store(&as->registered, true);
        push_event(as, AS_CONNECTED, as->cfg.node, NULL);

        call_t call; memset(&call, 0, sizeof call);
        uint32_t target     = 0;   /* node we want connected (the selection) */
        uint64_t attempt_at = 0;   /* earliest time to (re)try a call to target */
        uint64_t last_reg   = mono_ms();
        uint64_t reg_period = (uint64_t)(refresh > 20 ? refresh : 20) * 800;

        while (atomic_load(&as->running)) {
            struct pollfd pf = { .fd = sock, .events = POLLIN };
            int pr = poll(&pf, 1, 20);
            if (pr > 0 && (pf.revents & POLLIN)) {
                uint8_t rx[1500];
                struct sockaddr_in from; socklen_t fl = sizeof from;
                ssize_t r = recvfrom(sock, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
                if (r > 0) {
                    iax_frame_t f;
                    if (iax_parse(rx, (int)r, &f) == 0) {
                        bool from_reg = from.sin_addr.s_addr == reg.sin_addr.s_addr &&
                                        from.sin_port == reg.sin_port;
                        if (from_reg) {
                            if (f.is_full && f.ftype == IAX_FT_IAX &&
                                (f.sub == IAX_PING || f.sub == IAX_POKE)) {
                                uint8_t pk[12];
                                int pn = iax_full_hdr(pk, f.dcall, f.scall, f.ts, 0,
                                                      (uint8_t)(f.oseq + 1), IAX_FT_IAX, IAX_PONG, 0);
                                sendto(sock, pk, pn, 0, (struct sockaddr *)&from, fl);
                            }
                        } else if (call.state != CALL_NONE &&
                                   from.sin_addr.s_addr == call.peer.sin_addr.s_addr &&
                                   from.sin_port == call.peer.sin_port) {
                            call_on_frame(as, sock, &call, oc, rs, &f);
                        } else if (f.is_full && f.ftype == IAX_FT_IAX &&
                                   (f.sub == IAX_PING || f.sub == IAX_POKE)) {
                            /* reachability probe (network qualify / another node) -> PONG,
                             * so the node shows as reachable once its port is forwarded. */
                            uint8_t pk[12];
                            int pn = iax_full_hdr(pk, 1, f.scall, f.ts, 0,
                                                  (uint8_t)(f.oseq + 1), IAX_FT_IAX, IAX_PONG, 0);
                            sendto(sock, pk, pn, 0, (struct sockaddr *)&from, fl);
                        } else if (f.is_full && f.ftype == IAX_FT_IAX && f.sub == IAX_NEW) {
                            /* A hotspot is OUTBOUND-only (like the SharkRF M1KE): it
                             * does not accept inbound node connections. REJECT so the
                             * caller stops retransmitting its NEW. */
                            uint8_t rj[64];
                            int rn = iax_full_hdr(rj, 0, f.scall, f.ts, 0,
                                                  (uint8_t)(f.oseq + 1), IAX_FT_IAX, IAX_REJECT, 0);
                            rn = iax_ie_str(rj, rn, sizeof rj, IE_CAUSE, "no inbound calls");
                            sendto(sock, rj, rn, 0, (struct sockaddr *)&from, fl);
                        }
                    }
                }
            }

            uint64_t now = mono_ms();

            /* RX-level diagnostic: bursts received, peak level, how many passed
             * the VAD gate. peak ~0 with bursts>0 = the far end is streaming
             * silence (app_rpt does this when idle); delivered=0 = gate shut. */
            if (call.state == CALL_UP && now - call.dbg_ms >= 1000) {
                log_debug("allstar: [rx] node %u: %d bursts, peak %d, %d fwd (gate %s)",
                          call.node, call.dbg_rx_cnt, call.dbg_rx_peak, call.dbg_rx_del,
                          now < call.voice_until ? "OPEN" : "shut");
                call.dbg_rx_cnt = call.dbg_rx_peak = call.dbg_rx_del = 0;
                call.dbg_ms = now;
            }

            /* selection -> call management. A new selection is tried at once; a
             * failed/rejected call is retried on a backoff (NOT every loop), so a
             * node that says "No authority found" isn't hammered. */
            uint32_t want = atomic_load(&as->sel_node);
            if (want != target) {
                target = want;
                if (call.state != CALL_NONE) call_hangup(as, sock, &call, true);
                attempt_at = now;                      /* try the new target now */
            }
            if (target != 0 && call.state == CALL_NONE && now >= attempt_at) {
                call_start(as, sock, &call, target);
                attempt_at = now + 30000;              /* if it fails, retry in 30 s */
            }

            /* call-setup retransmit. NB: compare as now >= last+600, not
             * now-last > 600 — call_start/the CALLTOKEN reply set last_tx_ms via
             * a fresh mono_ms() AFTER `now` was sampled this iteration, so the
             * unsigned subtraction would underflow and fire a spurious duplicate
             * NEW (which opened a second call on the peer and later tore ours down). */
            if (call.state == CALL_TRYING && now >= call.last_tx_ms + 600) {
                uint8_t pkt[512];
                int n = build_new(pkt, sizeof pkt, &call, as->node_str, as->node_callsign,
                                  call.token_len ? call.token : NULL, call.token_len);
                iax_set_retransmit(pkt);
                call_sendto(sock, &call, pkt, n);
                call.last_tx_ms = now;
            }

            /* outbound audio + inbound talker-stop + call keepalive */
            if (call.state == CALL_UP) {
                call_tx_audio(as, sock, &call, oc, rs);
                if (call.rx_active && now - call.last_rx_ms > AS_RX_IDLE_MS) {
                    call.rx_active = false;
                    push_event(as, AS_TALKER_STOP, call.node, NULL);
                }
                if (now - call.last_ping_ms > AS_CALL_PING_MS) {
                    uint8_t pk[12];
                    int n = iax_full_hdr(pk, call.scall, call.dcall, now - call.ts0,
                                         call.oseq, call.iseq, IAX_FT_IAX, IAX_PING, 0);
                    call_sendto(sock, &call, pk, n); call.oseq++;
                    call.last_ping_ms = now;
                }
            } else {
                /* no usable call: don't let outbound audio pile up */
                uint8_t scratch[AS_OPUS_MAX];
                while (frame_ring_pop(as->tx_ring, scratch, sizeof scratch) > 0) ;
                atomic_store(&as->tx_stop_req, false);
            }

            /* Registration keepalive — only between calls: do_register() blocks
             * on the shared socket and would drop the active call's frames. The
             * call is a direct peer link and survives a lapsed registration; we
             * re-register as soon as the call ends. */
            if (call.state == CALL_NONE && now - last_reg >= reg_period) {
                if (reg_scall == 0 || reg_scall > AS_SCALL_MAX) reg_scall = 1;
                if (do_register(as, sock, &reg, reg_scall++, &refresh) != 0) {
                    log_warn("allstar: re-registration failed — reconnecting"); break;
                }
                last_reg = mono_ms();
                reg_period = (uint64_t)(refresh > 20 ? refresh : 20) * 800;
                log_info("allstar: re-registered node %s (refresh %us)", as->node_str, refresh);
            }
        }

        if (call.state != CALL_NONE) call_hangup(as, sock, &call, true);
        atomic_store(&as->registered, false);
        atomic_store(&as->call_up, false);
        push_event(as, AS_DISCONNECTED, as->cfg.node, NULL);
        close(sock);
        if (atomic_load(&as->running)) backoff_sleep(as, 2000);
    }

    opus_chan_free(oc);
    resample_free(rs);
    return NULL;
}

/* ---- public API ---- */

allstar_t *allstar_new(const allstar_config_t *cfg, const audio_config_t *acfg,
                       const char *node_callsign)
{
    if (!cfg || !acfg) return NULL;
    allstar_t *as = calloc(1, sizeof *as);
    if (!as) return NULL;
    as->cfg  = *cfg;
    as->acfg = *acfg;
    snprintf(as->node_str, sizeof as->node_str, "%u", cfg->node);
    snprintf(as->node_callsign, sizeof as->node_callsign, "%s", node_callsign ? node_callsign : "");
    atomic_init(&as->running, false);
    atomic_init(&as->registered, false);
    atomic_init(&as->call_up, false);
    atomic_init(&as->sel_node, cfg->default_node);
    atomic_init(&as->tx_stop_req, false);
    as->rx_fd  = eventfd(0, EFD_NONBLOCK);
    as->evt_fd = eventfd(0, EFD_NONBLOCK);
    as->tx_ring  = frame_ring_new(AS_RING_SLOTS, AS_OPUS_MAX);
    as->rx_ring  = frame_ring_new(AS_RING_SLOTS, AS_OPUS_MAX);
    as->evt_ring = frame_ring_new(16, sizeof(allstar_event_t));
    if (as->rx_fd < 0 || as->evt_fd < 0 || !as->tx_ring || !as->rx_ring || !as->evt_ring) {
        allstar_free(as);
        return NULL;
    }
    return as;
}

int allstar_start(allstar_t *as)
{
    if (!as) return -1;
    atomic_store(&as->running, true);
    if (pthread_create(&as->thread, NULL, as_thread, as) != 0) {
        atomic_store(&as->running, false);
        return -1;
    }
    return 0;
}

void allstar_stop(allstar_t *as)
{
    if (!as || !atomic_load(&as->running)) return;
    atomic_store(&as->running, false);
    pthread_join(as->thread, NULL);
}

void allstar_free(allstar_t *as)
{
    if (!as) return;
    allstar_stop(as);
    if (as->tx_ring)  frame_ring_free(as->tx_ring);
    if (as->rx_ring)  frame_ring_free(as->rx_ring);
    if (as->evt_ring) frame_ring_free(as->evt_ring);
    if (as->rx_fd  >= 0) close(as->rx_fd);
    if (as->evt_fd >= 0) close(as->evt_fd);
    free(as);
}

bool allstar_connected(const allstar_t *as)
{
    return as && atomic_load((_Atomic bool *)&as->call_up);
}

int allstar_send_audio(allstar_t *as, const uint8_t *opus, int len)
{
    if (!as || len <= 0) return -1;
    return frame_ring_push(as->tx_ring, opus, (size_t)len) == 0 ? 0 : -1;
}

void allstar_tx_stop(allstar_t *as)
{
    if (as) atomic_store(&as->tx_stop_req, true);
}

void allstar_select(allstar_t *as, uint32_t node)
{
    if (as) atomic_store(&as->sel_node, node);
}

int allstar_event_fd(const allstar_t *as) { return as ? as->evt_fd : -1; }

int allstar_get_event(allstar_t *as, allstar_event_t *out)
{
    if (!as) return -1;
    return frame_ring_pop(as->evt_ring, out, sizeof *out) > 0 ? 0 : -1;
}

int allstar_rx_audio_fd(const allstar_t *as) { return as ? as->rx_fd : -1; }

int allstar_rx_audio_pop(allstar_t *as, uint8_t *out, int cap)
{
    if (!as) return -1;
    ssize_t n = frame_ring_pop(as->rx_ring, out, (size_t)cap);
    return n > 0 ? (int)n : -1;
}
