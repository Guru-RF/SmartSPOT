#include "brandmeister.h"
#include "ambe.h"
#include "homebrew.h"
#include "dmr.h"
#include "resample.h"
#include "talker.h"

#include "../vocoder/ambe_fec.h"   /* AMBE2_SILENCE */
#include "../opus_codec.h"
#include "../util.h"
#include "../log.h"

#include <dirent.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/eventfd.h>

#define BM_OPUS_MAX 512          /* matches AH_MAX_OPUS */
#define BM_RING_SLOTS 32

/* (dst, priv) packed into one 64-bit atomic so the pair is never read torn:
 * bits 0..31 = dst, bit 32 = priv. */
#define BM_PACK(dst, priv) ((uint64_t)(uint32_t)(dst) | ((priv) ? (1ull << 32) : 0))
#define BM_DST(v)  ((uint32_t)(v))
#define BM_PRIV(v) ((int)(((v) >> 32) & 1u))

/* ---- AMBE-stick detection (Phase A) ---------------------------------- */

int brandmeister_ambe_probe(const char *device, int baud, char *id_out, size_t id_cap)
{
    if (id_out && id_cap) id_out[0] = '\0';
    if (!device || !device[0])
        return -1;
    ambe_t *a = ambe_open(device, baud > 0 ? baud : 460800, false);
    if (!a)
        return -1;
    char prod[64] = "", ver[64] = "";
    int rc = -1;
    if (ambe_product_id(a, prod, sizeof prod) == 0 &&
        ambe_version(a, ver, sizeof ver) == 0 &&
        ambe_configure_dmr(a) == 0) {
        rc = 0;
        if (id_out && id_cap)
            snprintf(id_out, id_cap, "%s%s%s",
                     prod, (prod[0] && ver[0]) ? " " : "", ver);
    }
    ambe_close(a);
    return rc;
}

int brandmeister_ambe_find(const char *hint, int baud,
                           char *found, size_t found_cap,
                           char *id_out, size_t id_cap)
{
    if (found && found_cap) found[0] = '\0';
    if (hint && hint[0] && brandmeister_ambe_probe(hint, baud, id_out, id_cap) == 0) {
        snprintf(found, found_cap, "%s", hint);
        return 0;
    }
    DIR *d = opendir("/dev/serial/by-id");
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (e->d_name[0] == '.') continue;
            char path[300];
            snprintf(path, sizeof path, "/dev/serial/by-id/%s", e->d_name);
            if (hint && hint[0] && !strcmp(path, hint)) continue;
            if (brandmeister_ambe_probe(path, baud, id_out, id_cap) == 0) {
                snprintf(found, found_cap, "%s", path);
                closedir(d);
                return 0;
            }
        }
        closedir(d);
    }
    for (int i = 0; i < 8; i++) {
        char path[24];
        snprintf(path, sizeof path, "/dev/ttyUSB%d", i);
        if (hint && hint[0] && !strcmp(path, hint)) continue;
        if (brandmeister_ambe_probe(path, baud, id_out, id_cap) == 0) {
            snprintf(found, found_cap, "%s", path);
            return 0;
        }
    }
    return -1;
}

/* ---- the client ------------------------------------------------------ */

struct brandmeister {
    brandmeister_config_t cfg;
    audio_config_t        acfg;
    uint32_t              freq_hz;
    vocoder_t            *voc;     /* the node's vocoder service; not owned here */
    vocoder_stream_t     *vs;      /* our AMBE+2 voice stream on it             */

    pthread_t       thread;
    _Atomic bool    running;
    _Atomic bool    connected;

    _Atomic uint64_t sel;          /* engine selection, BM_PACK(dst,priv)  */

    frame_ring_t   *tx_ring;       /* Opus in  (engine local-RX -> BM)  */
    _Atomic bool    tx_stop_req;   /* engine asked to end the over      */

    frame_ring_t   *rx_ring;       /* Opus out (BM -> radio)            */
    int             rx_fd;         /* eventfd: rx audio ready           */

    frame_ring_t   *evt_ring;      /* bm_event_t                        */
    int             evt_fd;        /* eventfd: event ready              */

    uint32_t        mon_tgs[64];   /* parsed monitor_tgs (group RX in default mode) */
    int             n_mon;
};

/* Should inbound (in_dst,in_priv) traffic be relayed to the radio?
 * Private calls addressed to us always pass. For group calls: while `hold` is
 * active (a selected private/temp TG has priority) only the selected group TG
 * passes and the static set is muted; otherwise the static monitor set, the
 * default TG, and the current group selection all pass. */
static bool bm_rx_match(brandmeister_t *bm, uint32_t eff_dst, int eff_priv,
                        bool hold, uint32_t in_dst, int in_priv)
{
    if (in_priv)
        return in_dst == bm->cfg.radio_id;          /* a private call to us */
    if (hold)
        return !eff_priv && in_dst == eff_dst;      /* priority: only our group TG */
    if (in_dst == bm->cfg.default_tg) return true;
    if (!eff_priv && in_dst == eff_dst) return true;  /* the current group selection */
    for (int i = 0; i < bm->n_mon; i++)
        if (bm->mon_tgs[i] == in_dst) return true;
    return false;
}

static void push(brandmeister_t *bm, const bm_event_t *e)
{
    if (frame_ring_push(bm->evt_ring, e, sizeof *e) == 0) {
        uint64_t one = 1;
        if (write(bm->evt_fd, &one, sizeof one) < 0) { /* non-fatal */ }
    }
}

static void push_event(brandmeister_t *bm, bm_event_type_t t, uint32_t src, uint32_t dst)
{
    bm_event_t e = { .type = t, .src = src, .dst = dst, .call = "", .name = "", .alias = "" };
    if (t == BM_TALKER_START)
        talker_db_lookup_id(src, e.call, sizeof e.call,     /* DMR id -> callsign */
                            e.name, sizeof e.name);         /*         + first name */
    push(bm, &e);
}

/* The embedded signalling of one burst of the stream that plays (src: the source id of its packets): a Talker Alias that
 * is whole and checked (dmr.c) is told, as the alias of src; not when the stream's own LC names another station than its
 * packets do, and when it turns out to do that after an alias was told, the alias is taken back. *told: one is told. */
static void bm_rx_alias(brandmeister_t *bm, dmr_emb_rx_t *r, const uint8_t *fr, uint32_t src, uint32_t dst, bool *told)
{
    bm_event_t e = { .type = BM_TALKER_ALIAS, .src = src, .dst = dst, .call = "", .name = "", .alias = "" };
    int got = dmr_emb_rx_burst(r, fr + 20, fr[15] & 0x0F, hb_dmrd_frame_type(fr), e.alias);
    bool other = r->lc_valid && r->lc.src != src;
    if ((got & DMR_EMB_TA) && !other) {
        push(bm, &e);
        *told = true;
    } else if (other && *told) {
        e.alias[0] = '\0';
        push(bm, &e);
        *told = false;
    }
}

static void build_hb_config(hb_config_t *hc, const brandmeister_t *bm)
{
    const brandmeister_config_t *c = &bm->cfg;
    memset(hc, 0, sizeof *hc);
    snprintf(hc->callsign, sizeof hc->callsign, "%.*s", (int)sizeof hc->callsign - 1, c->callsign);
    hc->id = c->node_id;                      /* repeater/login id */
    snprintf(hc->passphrase, sizeof hc->passphrase, "%s", c->passphrase);
    snprintf(hc->master_host, sizeof hc->master_host, "%s", c->master_host);
    hc->master_port = c->master_port;
    snprintf(hc->rx_freq, sizeof hc->rx_freq, "%u", bm->freq_hz);
    snprintf(hc->tx_freq, sizeof hc->tx_freq, "%u", bm->freq_hz);
    hc->power      = c->power;
    hc->color_code = c->color_code;
    hc->height     = c->height;
    snprintf(hc->description, sizeof hc->description, "%.*s", (int)sizeof hc->description - 1, c->description);
    snprintf(hc->url, sizeof hc->url, "%.*s", (int)sizeof hc->url - 1, c->url);
    hc->slots = c->slots;
    snprintf(hc->software_id, sizeof hc->software_id, "%s",
             c->software_id[0] ? c->software_id : "20210101");
    snprintf(hc->package_id, sizeof hc->package_id, "%s",
             c->package_id[0] ? c->package_id : "MMDVM_MMDVM_HS_Hat");
}

static void backoff_sleep(brandmeister_t *bm, int ms)
{
    while (ms > 0 && atomic_load(&bm->running)) {
        struct timespec ts = { .tv_sec = 0, .tv_nsec = 100 * 1000000L };  /* 100 ms */
        nanosleep(&ts, NULL);
        ms -= 100;
    }
}

/* One connected session: returns when the link drops or we are told to stop. */
static void bm_session(brandmeister_t *bm, hb_t *hb, vocoder_stream_t *vs,
                       opus_chan_t *oc, resample_t *rs)
{
    const uint32_t src  = bm->cfg.radio_id;
    const int      slot = bm->cfg.slot > 0 ? bm->cfg.slot : 2;
    const uint8_t  cc   = (uint8_t)bm->cfg.color_code;
    const int      tx_gain = bm->cfg.tx_level > 0 ? bm->cfg.tx_level : 100;

    /* outbound (local RX -> BM) over state */
    bool     tx_active = false;
    uint8_t  seq = 0;
    int      vseq = 0;
    uint32_t sid = 0;
    uint32_t tx_dst = 0; int tx_priv = 0;
    uint8_t  pend[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
    int      pend_n = 0;
    dmr_emb_t emb;

    /* inbound (BM -> radio) over state */
    bool     rx_active = false;
    uint32_t rx_sid = 0;
    uint32_t rx_src = 0;                   /* the source id of the stream that plays            */
    bool     rx_told = false;              /* a Talker Alias of it was told                      */
    dmr_emb_rx_t rx_emb;                   /* its embedded signalling: the LC and a Talker Alias */
    dmr_emb_rx_reset(&rx_emb);
    uint64_t rx_last = 0;

    uint64_t last_ping = mono_ms();

    while (atomic_load(&bm->running) && atomic_load(&bm->connected)) {
        uint8_t fr[HB_DMRD_LEN]; size_t fl = 0;
        hb_event_t ev = hb_recv(hb, 10, fr, sizeof fr, &fl);   /* 10 ms pacer */
        if (ev == HB_NAK || ev == HB_CLOSE) {
            log_warn("brandmeister: master NAK/close — link lost "
                     "(duplicate DMR id? check radio_id/node)");
            atomic_store(&bm->connected, false);
            break;
        }

        /* Effective destination = the engine's current selection. While it's a
         * non-default group TG or a private call, `hold` mutes the static TGs
         * (priority). The engine reverts the selection to the default TG after
         * the unlocked-TG inactivity linger, which clears the hold here. */
        uint64_t sv = atomic_load(&bm->sel);
        uint32_t eff_dst  = BM_DST(sv);
        int      eff_priv = BM_PRIV(sv);
        bool     hold = eff_priv || eff_dst != bm->cfg.default_tg;

        /* ---- inbound: BM DMRD voice -> Opus -> radio ---- */
        do {
            if (ev != HB_DMRD || fl < 53) break;
            if (tx_active) break;                       /* half-duplex */
            uint32_t in_dst = hb_dmrd_dst(fr);
            int      in_priv = (fr[15] & 0x40) != 0;    /* call-type bit */
            if (!bm_rx_match(bm, eff_dst, eff_priv, hold, in_dst, in_priv))
                break;                                  /* priority hold: mute other TGs */
            if (!vocoder_stream_can(vs, VOCODER_DECODE)) {
                /* Nothing can decode AMBE+2: do not announce a talker (which
                 * would key the radio with nothing to say) — say why instead. */
                vocoder_stream_refused(vs, VOCODER_DECODE);
                break;
            }
            uint32_t s = ((uint32_t)fr[16] << 24) | ((uint32_t)fr[17] << 16) |
                         ((uint32_t)fr[18] << 8) | fr[19];
            if (!rx_active || s != rx_sid) {
                rx_active = true; rx_sid = s; rx_src = hb_dmrd_src(fr);
                rx_told = false;
                dmr_emb_rx_reset(&rx_emb);              /* nothing of another stream counts for this one */
                push_event(bm, BM_TALKER_START, rx_src, in_dst);
            }
            rx_last = mono_ms();
            bm_rx_alias(bm, &rx_emb, fr, rx_src, in_dst, &rx_told);   /* every burst, headers and data too */
            int ft = hb_dmrd_frame_type(fr);
            if (ft != 0 && ft != 1) break;              /* voice only */
            uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
            dmr_extract_ambe(fr + 20, am);
            for (int k = 0; k < DMR_AMBE_PER_BURST; k++) {
                int16_t p8[AMBE_PCM_SAMPLES];
                int ns = vocoder_decode(vs, am[k], DMR_AMBE_BYTES, p8);
                if (ns <= 0) continue;
                int16_t p16[2 * AMBE_PCM_SAMPLES];
                int n16 = resample_up_8k_16k(rs, p8, ns, p16);
                uint8_t op[BM_OPUS_MAX];
                int nb = opus_chan_encode(oc, p16, n16, op, sizeof op);
                if (nb > 0 && frame_ring_push(bm->rx_ring, op, (size_t)nb) == 0) {
                    uint64_t one = 1;
                    if (write(bm->rx_fd, &one, sizeof one) < 0) { /* non-fatal */ }
                }
            }
        } while (0);

        if (rx_active && mono_ms() - rx_last > 1000) {
            rx_active = false;
            push_event(bm, BM_TALKER_STOP, 0, rx_sid);
        }

        /* ---- outbound: engine Opus -> AMBE -> DMR -> BM ---- */
        if (!rx_active) {
            uint8_t op[BM_OPUS_MAX];
            ssize_t ol;
            while ((ol = frame_ring_pop(bm->tx_ring, op, sizeof op)) > 0) {
                int16_t p16[1920];
                int n16 = opus_chan_decode(oc, op, (int)ol, p16, 1920);
                if (n16 <= 0) continue;
                int16_t p8[960];
                int n8 = resample_down_16k_8k(rs, p16, n16, p8);
                if (tx_gain != 100 && tx_gain > 0) {        /* TX modulation level (% of unity) */
                    for (int i = 0; i < n8; i++) {
                        int v = (int)((long)p8[i] * tx_gain / 100);
                        p8[i] = v > 32767 ? 32767 : (v < -32768 ? -32768 : (int16_t)v);
                    }
                }
                for (int off = 0; off + AMBE_PCM_SAMPLES <= n8; off += AMBE_PCM_SAMPLES) {
                    if (!tx_active) {
                        if (eff_dst == 0) break;               /* no dest yet */
                        if (!vocoder_stream_can(vs, VOCODER_ENCODE)) {
                            vocoder_stream_refused(vs, VOCODER_ENCODE);
                            break;                             /* no encoder: start no over */
                        }
                    }
                    /* Encode before opening the over, so that the network never
                     * sees a call header that no voice follows. */
                    uint8_t ambe[DMR_AMBE_BYTES];
                    if (vocoder_encode(vs, p8 + off, ambe, DMR_AMBE_BYTES) < 0)
                        continue;
                    if (!tx_active) {
                        tx_active = true; seq = 0; vseq = 0; pend_n = 0;
                        sid = (uint32_t)mono_ms() | 1u;
                        tx_dst = eff_dst;                      /* the effective (lingered) dest */
                        tx_priv = eff_priv;
                        dmr_emb_init(&emb, src, tx_dst, tx_priv, bm->cfg.callsign);
                        uint8_t b[DMR_FRAME_BYTES];
                        dmr_build_lc_header(src, tx_dst, tx_priv, b);
                        hb_send_voice(hb, seq++, src, tx_dst, slot, tx_priv, 2, 1, sid, b);
                        log_info("brandmeister: TX %u -> %s%u",
                                 src, tx_priv ? "private " : "TG", tx_dst);
                    }
                    memcpy(pend[pend_n], ambe, DMR_AMBE_BYTES);
                    if (++pend_n == DMR_AMBE_PER_BURST) {
                        uint8_t b[DMR_FRAME_BYTES];
                        dmr_emb_build_voice(&emb, vseq, cc, (const uint8_t (*)[DMR_AMBE_BYTES])pend, b);
                        hb_send_voice(hb, seq++, src, tx_dst, slot, tx_priv,
                                      vseq == 0 ? 1 : 0, vseq, sid, b);
                        vseq = (vseq + 1) % 6;
                        pend_n = 0;
                    }
                }
            }
        }

        /* ---- end of an outbound over (engine unkeyed) ---- */
        if (tx_active && atomic_load(&bm->tx_stop_req) &&
            frame_ring_count(bm->tx_ring) == 0) {
            if (pend_n > 0) {
                /* Fill the last burst with real AMBE+2 silence frames (all-zero
                 * bytes are not a frame: their FEC is wrong). */
                while (pend_n < DMR_AMBE_PER_BURST)
                    memcpy(pend[pend_n++], AMBE2_SILENCE, DMR_AMBE_BYTES);
                uint8_t b[DMR_FRAME_BYTES];
                dmr_emb_build_voice(&emb, vseq, cc, (const uint8_t (*)[DMR_AMBE_BYTES])pend, b);
                hb_send_voice(hb, seq++, src, tx_dst, slot, tx_priv,
                              vseq == 0 ? 1 : 0, vseq, sid, b);
                pend_n = 0;
            }
            uint8_t b[DMR_FRAME_BYTES];
            dmr_build_terminator(src, tx_dst, tx_priv, b);
            hb_send_voice(hb, seq++, src, tx_dst, slot, tx_priv, 2, 2, sid, b);
            log_info("brandmeister: TX over ended");
            tx_active = false;
        }
        if (!tx_active)
            atomic_store(&bm->tx_stop_req, false);

        /* ---- keepalive ---- */
        if (mono_ms() - last_ping >= 5000) {
            if (hb_ping(hb) < 0) { atomic_store(&bm->connected, false); break; }
            last_ping = mono_ms();
        }
    }
}

static void *bm_thread(void *arg)
{
    brandmeister_t *bm = arg;

    vocoder_stream_t *vs = bm->vs;    /* AMBE+2 through the node's vocoder */
    opus_chan_t *oc = opus_chan_new(bm->acfg.sample_rate, bm->acfg.opus_bitrate,
                                    bm->acfg.opus_complexity, (int)bm->acfg.opus_application);
    resample_t *rs = resample_new();
    if (!vs || !oc || !rs) {
        log_error("brandmeister: worker init failed (vocoder=%p opus=%p rs=%p)",
                  (void *)vs, (void *)oc, (void *)rs);
        atomic_store(&bm->running, false);
    }

    while (atomic_load(&bm->running)) {
        hb_config_t hc;
        build_hb_config(&hc, bm);
        hb_t *hb = hb_open(&hc);
        if (!hb) { backoff_sleep(bm, 5000); continue; }
        if (hb_login(hb) != 0) {
            log_warn("brandmeister: login failed (callsign '%s' id %u) — retry in 10 s",
                     bm->cfg.callsign, bm->cfg.node_id);
            hb_close(hb);
            backoff_sleep(bm, 10000);
            continue;
        }
        log_info("brandmeister: connected to %s:%d as %s (id %u)",
                 bm->cfg.master_host, bm->cfg.master_port, bm->cfg.callsign, bm->cfg.node_id);
        atomic_store(&bm->connected, true);
        push_event(bm, BM_CONNECTED, 0, 0);

        bm_session(bm, hb, vs, oc, rs);

        atomic_store(&bm->connected, false);
        push_event(bm, BM_DISCONNECTED, 0, 0);
        hb_disconnect(hb);
        hb_close(hb);
        if (atomic_load(&bm->running)) backoff_sleep(bm, 5000);
    }

    if (oc) opus_chan_free(oc);          /* the vocoder is freed by main */
    if (rs) resample_free(rs);
    return NULL;
}

brandmeister_t *brandmeister_new(const brandmeister_config_t *bcfg,
                                 const audio_config_t *acfg, uint32_t freq_hz,
                                 vocoder_t *voc)
{
    brandmeister_t *bm = calloc(1, sizeof *bm);
    if (!bm) return NULL;
    bm->cfg  = *bcfg;
    bm->acfg = *acfg;
    bm->freq_hz = freq_hz;
    bm->voc  = voc;
    bm->rx_fd = bm->evt_fd = -1;                 /* so an early free closes nothing */
    bm->vs   = vocoder_stream_open(voc, VOCODER_AMBE2, "brandmeister");
    if (!bm->vs) { free(bm); return NULL; }
    /* parse monitor_tgs "206, 2061" into a numeric list */
    for (const char *p = bcfg->monitor_tgs;
         *p && bm->n_mon < (int)(sizeof bm->mon_tgs / sizeof bm->mon_tgs[0]); ) {
        while (*p && (*p < '0' || *p > '9')) p++;
        if (!*p) break;
        char *end = NULL;
        bm->mon_tgs[bm->n_mon++] = (uint32_t)strtoul(p, &end, 10);
        p = end;
    }
    atomic_init(&bm->running, false);
    atomic_init(&bm->connected, false);
    atomic_init(&bm->sel, BM_PACK(bcfg->default_tg, 0));
    atomic_init(&bm->tx_stop_req, false);
    bm->tx_ring  = frame_ring_new(BM_RING_SLOTS, BM_OPUS_MAX);
    bm->rx_ring  = frame_ring_new(BM_RING_SLOTS, BM_OPUS_MAX);
    bm->evt_ring = frame_ring_new(16, sizeof(bm_event_t));
    bm->rx_fd    = eventfd(0, EFD_NONBLOCK);
    bm->evt_fd   = eventfd(0, EFD_NONBLOCK);
    if (!bm->tx_ring || !bm->rx_ring || !bm->evt_ring || bm->rx_fd < 0 || bm->evt_fd < 0) {
        brandmeister_free(bm);
        return NULL;
    }
    return bm;
}

int brandmeister_start(brandmeister_t *bm)
{
    if (!bm) return -1;
    atomic_store(&bm->running, true);
    if (pthread_create(&bm->thread, NULL, bm_thread, bm) != 0) {
        atomic_store(&bm->running, false);
        return -1;
    }
    return 0;
}

void brandmeister_stop(brandmeister_t *bm)
{
    if (!bm || !atomic_load(&bm->running)) return;
    atomic_store(&bm->running, false);
    pthread_join(bm->thread, NULL);
}

void brandmeister_free(brandmeister_t *bm)
{
    if (!bm) return;
    brandmeister_stop(bm);
    if (bm->tx_ring) frame_ring_free(bm->tx_ring);
    if (bm->rx_ring) frame_ring_free(bm->rx_ring);
    if (bm->evt_ring) frame_ring_free(bm->evt_ring);
    if (bm->rx_fd >= 0) close(bm->rx_fd);
    if (bm->evt_fd >= 0) close(bm->evt_fd);
    vocoder_stream_close(bm->vs);
    free(bm);
}

bool brandmeister_connected(const brandmeister_t *bm)
{
    return bm && atomic_load(&((brandmeister_t *)bm)->connected);
}

int brandmeister_send_audio(brandmeister_t *bm, const uint8_t *opus, int len)
{
    if (!bm || len <= 0) return -1;
    /* No AMBE+2 encoder: refuse here, so the engine does not count the over as
     * forwarded, rather than accept audio that can never reach the network. */
    if (!vocoder_stream_can(bm->vs, VOCODER_ENCODE)) {
        vocoder_stream_refused(bm->vs, VOCODER_ENCODE);
        return -1;
    }
    return frame_ring_push(bm->tx_ring, opus, (size_t)len) == 0 ? 0 : -1;
}

void brandmeister_tx_stop(brandmeister_t *bm)
{
    if (bm) atomic_store(&bm->tx_stop_req, true);
}

void brandmeister_select(brandmeister_t *bm, uint32_t dst, int priv)
{
    if (!bm) return;
    atomic_store(&bm->sel, BM_PACK(dst, priv));   /* single atomic publish */
}

int brandmeister_event_fd(const brandmeister_t *bm) { return bm ? bm->evt_fd : -1; }

int brandmeister_get_event(brandmeister_t *bm, bm_event_t *out)
{
    if (!bm) return -1;
    return frame_ring_pop(bm->evt_ring, out, sizeof *out) > 0 ? 0 : -1;
}

int brandmeister_rx_audio_fd(const brandmeister_t *bm) { return bm ? bm->rx_fd : -1; }

int brandmeister_rx_audio_pop(brandmeister_t *bm, uint8_t *out, int cap)
{
    if (!bm) return -1;
    ssize_t n = frame_ring_pop(bm->rx_ring, out, (size_t)cap);
    return n > 0 ? (int)n : -1;
}
