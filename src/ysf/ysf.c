/* SmartSPOT — YSF / Fusion (C4FM) backend worker (see ysf.h).
 *
 * Structurally mirrors src/dstar/dstar.c: a worker thread with an outer
 * link/relink loop + an inner session loop doing the bidirectional transcode
 * Opus <-> PCM16k <-> 8k <-> AMBE+2 <-> YSF C4FM. Voice goes through the node's
 * vocoder (src/vocoder) as AMBE+2 3600x2450 — YSF DN voice is the DMR codec — by
 * default on the AMBE-3000 stick shared with BrandMeister + D-STAR.
 *
 * One YSFD packet carries a 120-byte C4FM frame = 5 AMBE frames (100 ms), so the
 * inbound loop emits 5 decode+resample+opus cycles per packet and TX buffers 5
 * encodes per C4FM frame. The C4FM FICH/VCH FEC lives in ysf_frame.c (stage 2/3).
 */
#include "ysf.h"
#include "ysf_proto.h"
#include "ysf_frame.h"
#include "../bm/ambe.h"          /* AMBE_PCM_SAMPLES / AMBE_DMR_BYTES */
#include "../bm/resample.h"
#include "../opus_codec.h"
#include "../util.h"
#include "../log.h"

#include <ctype.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/eventfd.h>

#define YSF_OPUS_MAX   512        /* matches AH_MAX_OPUS */
#define YSF_RING_SLOTS 32
#define YSF_RX_RING_SLOTS 1024    /* RX jitter buffer. A pYSFReflector parrot replays an
                                   * over ~1.75x faster than real-time (a 9 s over arrives
                                   * in ~5 s), so the burst must be buffered and drained at
                                   * real-time — a 32-slot ring overflows and the echo chops. */
#define YSF_TAIL_MS    1000       /* inbound over considered ended after this gap */
#define YSF_POLL_MS    5000       /* keepalive poll interval                       */
#define YSF_DEAD_MS    60000      /* no inbound datagram this long -> relink        */

struct ysf {
    ysf_config_t   cfg;
    audio_config_t acfg;
    char           local_call[16];  /* stripped node callsign */
    vocoder_t        *voc;          /* the node's vocoder service; not owned here */
    vocoder_stream_t *vs;           /* our AMBE+2 voice stream on it               */

    pthread_t      thread;
    _Atomic bool   running;
    _Atomic bool   connected;
    _Atomic uint32_t sel_tg;        /* selected DG-ID/TG (engine-set) */
    _Atomic bool   tx_stop_req;

    frame_ring_t  *tx_ring;         /* Opus in  (engine local-RX -> YSF) */
    frame_ring_t  *rx_ring;         /* Opus out (YSF -> radio)           */
    int            rx_fd;
    frame_ring_t  *evt_ring;
    int            evt_fd;
};

/* base callsign: keep [A-Z0-9] up to the first '-', '/' or space, upper-cased. */
static void strip_call(const char *in, char *out, size_t cap)
{
    size_t o = 0;
    for (size_t i = 0; in && in[i] && o + 1 < cap; i++) {
        char c = in[i];
        if (c == '-' || c == '/' || c == ' ') break;
        if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) out[o++] = c;
    }
    out[o] = '\0';
}

static void push_event(ysf_t *y, ysf_event_type_t t, uint32_t dst, const char *call)
{
    ysf_event_t e = { .type = t, .src = 0, .dst = dst, .call = "" };
    if (call) snprintf(e.call, sizeof e.call, "%s", call);
    if (frame_ring_push(y->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1; if (write(y->evt_fd, &one, sizeof one) < 0) { /* non-fatal */ }
    }
}

static void backoff_sleep(ysf_t *y, int ms)
{
    while (ms > 0 && atomic_load(&y->running)) {
        struct timespec ts = { .tv_sec = 0, .tv_nsec = 100 * 1000000L };
        nanosleep(&ts, NULL);
        ms -= 100;
    }
}

/* One linked session. Returns when the link drops or we are told to stop. */
static void ys_session(ysf_t *y, ysf_proto_t *p, vocoder_stream_t *vs,
                       opus_chan_t *oc, resample_t *rs)
{
    const int tx_gain = y->cfg.tx_level > 0 ? y->cfg.tx_level : 100;

    /* inbound (YSF -> radio) over state */
    bool     rx_active = false;
    uint8_t  rx_tag[YSF_CALL_LEN] = {0};
    uint32_t rx_tg = 0;
    uint64_t rx_last = 0;

    /* outbound (local RX -> YSF) over state */
    bool     tx_active = false;
    int      tx_fn = 0;
    uint8_t  tx_ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
    int      tx_nambe = 0;

    uint64_t now = mono_ms(), last_poll = now, last_dgram = now;
    uint32_t last_sent_dgid = 0;   /* room we last announced via YSFO (reflector default = 0) */

    while (atomic_load(&y->running)) {
        uint8_t fr[256]; size_t fl = 0;
        ysf_proto_event_t ev = ysf_proto_recv(p, 10, fr, sizeof fr, &fl);  /* 10 ms pacer */
        now = mono_ms();

        if (ev == YSF_ERR) { log_warn("ysf: link to %s lost", y->cfg.host); break; }
        if (ev == YSF_POLL) last_dgram = now;

        /* ---- inbound: YSFD -> C4FM -> 5x AMBE -> Opus -> radio ---- */
        const bool rx_ok = vocoder_stream_can(vs, VOCODER_DECODE);
        if (ev == YSF_DATA && fl >= YSF_FRAME_LEN && !tx_active && !rx_ok) {
            /* Nothing can decode AMBE+2: do not announce a talker (which would
             * key the radio with nothing to say) — say why instead. */
            last_dgram = now;
            if (atomic_load(&y->sel_tg) != YSF_ROOM_NONE)
                vocoder_stream_refused(vs, VOCODER_DECODE);
        }
        if (ev == YSF_DATA && fl >= YSF_FRAME_LEN && !tx_active && rx_ok) {
            last_dgram = now;
            const uint8_t *tag = ysf_frame_tag(fr);
            const uint8_t *c4fm = ysf_frame_c4fm(fr);
            int last = ysf_frame_is_last(fr);

            /* The reflector room-filters server-side and relays our room at FICH
             * DG-ID 0, so the inbound DG-ID is not the room; extract the AMBE and
             * (below) play it labelled with the room we selected (sel_tg). */
            uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
            int nf = ysf_extract_dmr_ambe(c4fm, ambe);
            if (nf > 0) {
                ysf_fich_t fich;
                int fok = ysf_fich_decode(c4fm, &fich);
                /* The reflector relays OUR room's traffic at FICH DG-ID 0 (the
                 * inbound DG-ID is NOT the room), so play ALL inbound and label it
                 * with the room we selected. When PARKED (YSF_ROOM_NONE) we play
                 * nothing and raise no talker — the operator must select a room
                 * (including 0 = WORLD) to start monitoring. */
                uint32_t room = atomic_load(&y->sel_tg);
                if (room != YSF_ROOM_NONE) {
                    if (!rx_active || memcmp(tag, rx_tag, YSF_CALL_LEN) != 0) {
                        rx_active = true; memcpy(rx_tag, tag, YSF_CALL_LEN); rx_tg = room;
                        char src[11]; ysf_frame_src(fr, src);
                        push_event(y, YSF_TALKER_START, room, src[0] ? src : "");
                        log_info("ysf: talker %s in room %u", src[0] ? src : "?", room);
                    }
                    rx_last = now;
                    /* Voice lives ONLY in COMMS frames; HEADER/TERMINATOR put the
                     * CSD in the VCH slots, so decoding those as AMBE injects a
                     * noise burst at the start/end of every over (MMDVMHost only
                     * runs processVDMode2Audio on COMMS frames). Decode anyway if
                     * the FICH didn't decode, as a best-effort fallback. */
                    if (fok == 0 && fich.fi != YSF_FI_COMMS) {
                        /* skip voice for this frame */
                    } else
                    for (int k = 0; k < nf; k++) {
                        int16_t p8[AMBE_PCM_SAMPLES];
                        int ns = vocoder_decode(vs, ambe[k], AMBE_DMR_BYTES, p8);
                        if (ns > 0) {
                            int16_t p16[2 * AMBE_PCM_SAMPLES];
                            int n16 = resample_up_8k_16k(rs, p8, ns, p16);
                            uint8_t op[YSF_OPUS_MAX];
                            int nb = opus_chan_encode(oc, p16, n16, op, sizeof op);
                            if (nb > 0 && frame_ring_push(y->rx_ring, op, (size_t)nb) == 0) {
                                uint64_t one = 1; if (write(y->rx_fd, &one, sizeof one) < 0) {}
                            }
                        }
                    }
                }
            }
            if (last && rx_active) { rx_active = false; push_event(y, YSF_TALKER_STOP, rx_tg, NULL); }
        }
        if (rx_active && now - rx_last > YSF_TAIL_MS) {
            rx_active = false; push_event(y, YSF_TALKER_STOP, rx_tg, NULL);
        }

        /* ---- outbound: engine Opus -> AMBE -> YSFD (5 AMBE per C4FM frame) ---- */
        if (!rx_active) {
            uint8_t op[YSF_OPUS_MAX]; ssize_t ol;
            while ((ol = frame_ring_pop(y->tx_ring, op, sizeof op)) > 0) {
                int16_t p16[1920];
                int n16 = opus_chan_decode(oc, op, (int)ol, p16, 1920);
                if (n16 <= 0) continue;
                int16_t p8[960];
                int n8 = resample_down_16k_8k(rs, p16, n16, p8);
                if (tx_gain != 100 && tx_gain > 0)
                    for (int i = 0; i < n8; i++) {
                        int v = (int)((long)p8[i] * tx_gain / 100);
                        p8[i] = v > 32767 ? 32767 : (v < -32768 ? -32768 : (int16_t)v);
                    }
                for (int off = 0; off + AMBE_PCM_SAMPLES <= n8; off += AMBE_PCM_SAMPLES) {
                    if (!tx_active && !vocoder_stream_can(vs, VOCODER_ENCODE)) {
                        vocoder_stream_refused(vs, VOCODER_ENCODE);
                        break;                              /* no encoder: start no over */
                    }
                    /* Encode before opening the over, so that the reflector never
                     * sees a header that no voice follows. */
                    uint8_t one[AMBE_DMR_BYTES];
                    if (vocoder_encode(vs, p8 + off, one, AMBE_DMR_BYTES) < 0)
                        continue;
                    if (!tx_active) {
                        /* New over: send the HEADER frame first so receivers see
                         * the callsign + a clean start (FI=HEADER, FN=0). */
                        tx_active = true; tx_fn = 0; tx_nambe = 0;
                        uint32_t dgid = atomic_load(&y->sel_tg);
                        uint8_t hdr[YSF_C4FM_LEN];
                        ysf_build_header(hdr, (int)dgid, y->local_call, "ALL");
                        ysf_proto_send_dv(p, hdr, y->local_call, "ALL", 0);
                        last_sent_dgid = dgid;        /* this over also announces our room */
                        log_info("ysf: TX -> TG %u", dgid);
                    }
                    memcpy(tx_ambe[tx_nambe], one, AMBE_DMR_BYTES);
                    if (++tx_nambe == YSF_VD2_AMBE_FRAMES) {       /* one C4FM frame */
                        uint8_t c4fm[YSF_C4FM_LEN];
                        ysf_build_vd2(c4fm, tx_fn, YSF_VD2_FT, (int)atomic_load(&y->sel_tg),
                                      tx_ambe, y->local_call, "ALL");
                        ysf_proto_send_dv(p, c4fm, y->local_call, "ALL", 0);
                        tx_fn = (tx_fn + 1) > YSF_VD2_FT ? 0 : tx_fn + 1;  /* FN 0..FT */
                        tx_nambe = 0;
                    }
                }
            }
        }
        /* ---- end of an outbound over (engine unkeyed) ---- */
        if (tx_active && atomic_load(&y->tx_stop_req) && frame_ring_count(y->tx_ring) == 0) {
            uint8_t c4fm[YSF_C4FM_LEN];
            ysf_build_terminator(c4fm, tx_fn, YSF_VD2_FT, (int)atomic_load(&y->sel_tg),
                                 y->local_call, "ALL");
            ysf_proto_send_dv(p, c4fm, y->local_call, "ALL", 1);   /* end bit (only here) */
            log_info("ysf: TX over ended");
            tx_active = false; tx_nambe = 0;
        }
        if (!tx_active) atomic_store(&y->tx_stop_req, false);

        /* ---- room switch ----
         * On pa7lim/pYSFReflector the room the reflector RELAYS to us is chosen
         * by the YSFO "options" packet (the DG-ID as text), NOT by the FICH DG-ID
         * of our voice (that only routes where our TX lands; it's why Pi-Star
         * can't switch rooms but OpenSpot/BlueDV can). So when the operator picks
         * a new room (sel_tg changes), (re)send YSFO to move our RX room. */
        if (!tx_active) {
            uint32_t sel  = atomic_load(&y->sel_tg);
            uint32_t room = (sel == YSF_ROOM_NONE) ? 0 : sel;  /* parked => sit on WORLD but muted */
            if (room != last_sent_dgid) {
                char opts[12];
                snprintf(opts, sizeof opts, "%u", room);
                ysf_proto_set_options(p, opts);
                last_sent_dgid = room;
                if (rx_active) {            /* we left the old room */
                    rx_active = false;
                    push_event(y, YSF_TALKER_STOP, rx_tg, NULL);
                }
                log_info("ysf: room -> DG-ID %u (YSFO)%s", room,
                         sel == YSF_ROOM_NONE ? " [parked/muted]" : "");
            }
        }

        /* ---- keepalive + dead-link watchdog ---- */
        if (now - last_poll >= YSF_POLL_MS) { ysf_proto_poll(p); last_poll = now; }
        if (now - last_dgram > YSF_DEAD_MS) {
            log_warn("ysf: no keepalive from %s — relinking", y->cfg.host);
            break;
        }
    }
}

static void *ys_thread(void *arg)
{
    ysf_t *y = arg;
    vocoder_stream_t *vs = y->vs;     /* AMBE+2 through the node's vocoder */
    opus_chan_t *oc = opus_chan_new(y->acfg.sample_rate, y->acfg.opus_bitrate,
                                    y->acfg.opus_complexity, (int)y->acfg.opus_application);
    resample_t *rs = resample_new();
    if (!vs || !oc || !rs) {
        log_error("ysf: worker init failed (vocoder=%p opus=%p rs=%p)", (void *)vs, (void *)oc, (void *)rs);
        atomic_store(&y->running, false);
    }

    while (atomic_load(&y->running)) {
        ysf_proto_config_t pc;
        memset(&pc, 0, sizeof pc);
        snprintf(pc.host, sizeof pc.host, "%s", y->cfg.host);
        pc.port = y->cfg.port ? y->cfg.port : YSF_PORT;
        snprintf(pc.callsign, sizeof pc.callsign, "%s", y->local_call);

        ysf_proto_t *p = ysf_proto_open(&pc);
        if (!p) { backoff_sleep(y, 5000); continue; }
        if (ysf_proto_link(p) != 0) { ysf_proto_close(p); backoff_sleep(y, 5000); continue; }
        {
            uint32_t st = atomic_load(&y->sel_tg);
            if (st == YSF_ROOM_NONE)
                log_info("ysf: linked %s:%d as %s (parked)", pc.host, pc.port, y->local_call);
            else
                log_info("ysf: linked %s:%d as %s (room %u)", pc.host, pc.port, y->local_call, st);
        }
        atomic_store(&y->connected, true);
        push_event(y, YSF_CONNECTED, atomic_load(&y->sel_tg), NULL);

        ys_session(y, p, vs, oc, rs);

        atomic_store(&y->connected, false);
        push_event(y, YSF_DISCONNECTED, atomic_load(&y->sel_tg), NULL);
        ysf_proto_unlink(p);
        ysf_proto_close(p);
        if (atomic_load(&y->running)) backoff_sleep(y, 3000);
    }

    if (oc) opus_chan_free(oc);
    if (rs) resample_free(rs);
    return NULL;
}

/* ---- public API ---- */

ysf_t *ysf_new(const ysf_config_t *cfg, const audio_config_t *acfg, vocoder_t *voc)
{
    if (!cfg || !acfg) return NULL;
    ysf_t *y = calloc(1, sizeof *y);
    if (!y) return NULL;
    y->cfg = *cfg; y->acfg = *acfg; y->voc = voc;
    y->rx_fd = y->evt_fd = -1;                   /* so an early free closes nothing */
    y->vs = vocoder_stream_open(voc, VOCODER_AMBE2, "ysf");
    if (!y->vs) { free(y); return NULL; }
    strip_call(cfg->callsign[0] ? cfg->callsign : "", y->local_call, sizeof y->local_call);
    atomic_init(&y->running, false);
    atomic_init(&y->connected, false);
    atomic_init(&y->sel_tg, cfg->default_tg);
    atomic_init(&y->tx_stop_req, false);
    y->tx_ring  = frame_ring_new(YSF_RING_SLOTS, YSF_OPUS_MAX);
    y->rx_ring  = frame_ring_new(YSF_RX_RING_SLOTS, YSF_OPUS_MAX);
    y->evt_ring = frame_ring_new(16, sizeof(ysf_event_t));
    y->rx_fd    = eventfd(0, EFD_NONBLOCK);
    y->evt_fd   = eventfd(0, EFD_NONBLOCK);
    if (!y->tx_ring || !y->rx_ring || !y->evt_ring || y->rx_fd < 0 || y->evt_fd < 0) {
        ysf_free(y); return NULL;
    }
    return y;
}

int ysf_start(ysf_t *y)
{
    if (!y) return -1;
    atomic_store(&y->running, true);
    if (pthread_create(&y->thread, NULL, ys_thread, y) != 0) {
        atomic_store(&y->running, false);
        return -1;
    }
    return 0;
}

void ysf_stop(ysf_t *y)
{
    if (!y || !atomic_load(&y->running)) return;
    atomic_store(&y->running, false);
    pthread_join(y->thread, NULL);
}

void ysf_free(ysf_t *y)
{
    if (!y) return;
    ysf_stop(y);
    if (y->tx_ring) frame_ring_free(y->tx_ring);
    if (y->rx_ring) frame_ring_free(y->rx_ring);
    if (y->evt_ring) frame_ring_free(y->evt_ring);
    if (y->rx_fd >= 0) close(y->rx_fd);
    if (y->evt_fd >= 0) close(y->evt_fd);
    vocoder_stream_close(y->vs);
    free(y);
}

bool ysf_connected(const ysf_t *y) { return y && atomic_load(&((ysf_t *)y)->connected); }

int ysf_send_audio(ysf_t *y, const uint8_t *opus, int len)
{
    if (!y || len <= 0) return -1;
    /* No AMBE+2 encoder: refuse here, so the engine does not count the over as
     * forwarded, rather than accept audio that can never be sent. */
    if (!vocoder_stream_can(y->vs, VOCODER_ENCODE)) {
        vocoder_stream_refused(y->vs, VOCODER_ENCODE);
        return -1;
    }
    return frame_ring_push(y->tx_ring, opus, (size_t)len) == 0 ? 0 : -1;
}

void ysf_tx_stop(ysf_t *y) { if (y) atomic_store(&y->tx_stop_req, true); }

void ysf_select(ysf_t *y, uint32_t tg) { if (y) atomic_store(&y->sel_tg, tg); }

int ysf_event_fd(const ysf_t *y) { return y ? y->evt_fd : -1; }

int ysf_get_event(ysf_t *y, ysf_event_t *out)
{
    if (!y) return -1;
    return frame_ring_pop(y->evt_ring, out, sizeof *out) > 0 ? 0 : -1;
}

int ysf_rx_audio_fd(const ysf_t *y) { return y ? y->rx_fd : -1; }

int ysf_rx_audio_pop(ysf_t *y, uint8_t *out, int cap)
{
    if (!y) return -1;
    ssize_t n = frame_ring_pop(y->rx_ring, out, (size_t)cap);
    return n > 0 ? (int)n : -1;
}
