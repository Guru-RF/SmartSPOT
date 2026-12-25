/* SmartSPOT — D-STAR (DCS/XLX) backend worker (see dstar.h).
 *
 * Structurally mirrors src/bm/brandmeister.c: one worker thread runs an outer
 * link/relink loop and an inner session loop doing the bidirectional transcode
 * Opus<->PCM16k<->8k<->AMBE<->DCS DV. The DCS protocol links ONE module per
 * connection, so a module change (dstar_select) ends the session and relinks.
 * Voice goes through the node's vocoder (src/vocoder) as AMBE 3600x2400: by
 * default the AMBE-3000 stick shared with BrandMeister and Fusion.
 */
#include "dstar.h"
#include "dcs.h"
#include "dstar_frame.h"
#include "../bm/ambe.h"          /* AMBE_PCM_SAMPLES frame geometry */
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
#include <time.h>
#include <unistd.h>
#include <sys/eventfd.h>

#define DS_OPUS_MAX   512        /* matches AH_MAX_OPUS */
#define DS_RING_SLOTS 32
#define DSTAR_TAIL_MS 1000       /* inbound over considered ended after this gap  */
#define DCS_POLL_MS   5000       /* keepalive poll interval                        */
#define DCS_DEAD_MS   60000      /* no inbound datagram this long -> relink         */

struct dstar {
    dstar_config_t  cfg;
    audio_config_t  acfg;

    char            local_call[16]; /* stripped node callsign (MY1 / DCS local)   */
    char            local_module;   /* our module letter (RPT1), fixed            */
    vocoder_t        *voc;          /* the node's vocoder service; not owned here */
    vocoder_stream_t *vs;           /* our D-STAR AMBE voice stream on it          */

    pthread_t       thread;
    _Atomic bool    running;
    _Atomic bool    connected;

    _Atomic int     sel_module;     /* target reflector module letter (engine-set) */

    frame_ring_t   *tx_ring;        /* Opus in  (engine local-RX -> D-STAR)       */
    _Atomic bool    tx_stop_req;    /* engine asked to end the over               */

    frame_ring_t   *rx_ring;        /* Opus out (D-STAR -> radio)                  */
    int             rx_fd;          /* eventfd: rx audio ready                     */

    frame_ring_t   *evt_ring;       /* dstar_event_t                              */
    int             evt_fd;         /* eventfd: event ready                        */
};

/* The DTMF-selectable modules: 1=A .. 26=Z (all DCS/XLX rooms). Single source of
 * truth for the letter<->code map — dstar_module_letter(), dstar_module_code(),
 * the control snapshot, and the dashboard dropdown all derive from it. */
const dstar_module_t dstar_modules[DSTAR_MODULE_COUNT] = {
    {'A',1},{'B',2},{'C',3},{'D',4},{'E',5},{'F',6},{'G',7},{'H',8},{'I',9},{'J',10},
    {'K',11},{'L',12},{'M',13},{'N',14},{'O',15},{'P',16},{'Q',17},{'R',18},{'S',19},
    {'T',20},{'U',21},{'V',22},{'W',23},{'X',24},{'Y',25},{'Z',26},
};

/* DTMF tg number -> module letter (else 'B', the default module). */
char dstar_module_letter(uint32_t tg)
{
    for (int i = 0; i < DSTAR_MODULE_COUNT; i++)
        if (dstar_modules[i].code == tg) return dstar_modules[i].letter;
    return 'B';
}

/* module letter -> its numeric DTMF code (else 2 = B). */
uint32_t dstar_module_code(char letter)
{
    for (int i = 0; i < DSTAR_MODULE_COUNT; i++)
        if (dstar_modules[i].letter == letter) return dstar_modules[i].code;
    return 2;
}

/* base callsign: keep [A-Z0-9] up to the first '-', '/' or space, upper-cased. */
static void strip_call(const char *in, char *out, size_t cap)
{
    size_t o = 0;
    for (size_t i = 0; in && in[i] && o + 1 < cap; i++) {
        char c = in[i];
        if (c == '-' || c == '/' || c == ' ')
            break;
        if (c >= 'a' && c <= 'z')
            c = (char)(c - 'a' + 'A');
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))
            out[o++] = c;
    }
    out[o] = '\0';
}

static void push_event(dstar_t *ds, dstar_event_type_t t, uint32_t dst, const char *call)
{
    dstar_event_t e = { .type = t, .src = 0, .dst = dst, .call = "" };
    if (call)
        snprintf(e.call, sizeof e.call, "%s", call);
    if (frame_ring_push(ds->evt_ring, &e, sizeof e) == 0) {
        uint64_t one = 1;
        if (write(ds->evt_fd, &one, sizeof one) < 0) { /* non-fatal */ }
    }
}

static void backoff_sleep(dstar_t *ds, int ms)
{
    while (ms > 0 && atomic_load(&ds->running)) {
        struct timespec ts = { .tv_sec = 0, .tv_nsec = 100 * 1000000L };  /* 100 ms */
        nanosleep(&ts, NULL);
        ms -= 100;
    }
}

/* One linked session on module `mod`. Returns when the link drops, we are told
 * to stop, or the engine selects a different module. */
static void ds_session(dstar_t *ds, dcs_t *dcs, char mod,
                       vocoder_stream_t *vs, opus_chan_t *oc, resample_t *rs)
{
    const int tx_gain = ds->cfg.tx_level > 0 ? ds->cfg.tx_level : 100;
    const uint32_t mod_num = dstar_module_code(mod);

    /* Fixed TX identity for this session (our node -> reflector module `mod`). */
    char rpt1[DSTAR_CALL_BYTES], rpt2[DSTAR_CALL_BYTES], ur[DSTAR_CALL_BYTES];
    char my1[DSTAR_CALL_BYTES], my2[DSTAR_SUFFIX_BYTES];
    dstar_callsign(rpt1, ds->local_call, ds->local_module);
    dstar_callsign(rpt2, ds->cfg.reflector, mod);
    dstar_callsign(ur,   "CQCQCQ", 0);
    dstar_callsign(my1,  ds->local_call, 0);
    memset(my2, ' ', sizeof my2);
    for (size_t i = 0; i < sizeof my2 && ds->cfg.my_suffix[i]; i++)
        my2[i] = ds->cfg.my_suffix[i];
    uint8_t hdr[DSTAR_HEADER_BYTES];
    dstar_build_header(hdr, 0, 0, 0, rpt2, rpt1, ur, my1, my2);

    /* outbound (local RX -> D-STAR) over state */
    bool         tx_active = false;
    int          sl_seq = 0;
    uint16_t     sl_sid = 0;
    dstar_slow_t slow;
    dstar_slow_init(&slow, ds->local_call);

    /* inbound (D-STAR -> radio) over state */
    bool     rx_active = false;
    uint16_t rx_sid = 0;
    uint64_t rx_last = 0;

    uint64_t now = mono_ms();
    uint64_t last_poll = now, last_dgram = now;

    while (atomic_load(&ds->running) && (char)atomic_load(&ds->sel_module) == mod) {
        uint8_t fr[256]; size_t fl = 0;
        dcs_event_t ev = dcs_recv(dcs, 10, fr, sizeof fr, &fl);   /* 10 ms pacer */
        now = mono_ms();

        if (ev == DCS_ERR || ev == DCS_NAK) {
            log_warn("dstar: link to %s %c lost", ds->cfg.reflector, mod);
            break;
        }
        if (ev == DCS_POLL)
            last_dgram = now;

        /* ---- inbound: DCS DV -> AMBE -> Opus -> radio ---- */
        const bool rx_ok = vocoder_stream_can(vs, VOCODER_DECODE);
        if (ev == DCS_DATA && fl >= DCS_FRAME_LEN && !tx_active && !rx_ok) {
            /* Nothing can decode D-STAR AMBE: do not announce a talker (which
             * would key the radio with nothing to say) — say why instead. */
            last_dgram = now;
            vocoder_stream_refused(vs, VOCODER_DECODE);
        }
        if (ev == DCS_DATA && fl >= DCS_FRAME_LEN && !tx_active && rx_ok) {
            last_dgram = now;
            uint16_t sid = dcs_frame_streamid(fr);
            int      last = dcs_frame_is_last(fr);
            if (!rx_active || sid != rx_sid) {
                rx_active = true; rx_sid = sid;
                char mycall[9]; dcs_frame_mycall(fr, mycall);
                push_event(ds, DS_TALKER_START, mod_num, mycall[0] ? mycall : "");
                log_info("dstar: talker %s on %s %c", mycall[0] ? mycall : "?",
                         ds->cfg.reflector, mod);
            }
            rx_last = now;
            int16_t p8[AMBE_PCM_SAMPLES];
            int ns = vocoder_decode(vs, dcs_frame_ambe(fr), DSTAR_AMBE_BYTES, p8);
            if (ns > 0) {
                int16_t p16[2 * AMBE_PCM_SAMPLES];
                int n16 = resample_up_8k_16k(rs, p8, ns, p16);
                uint8_t op[DS_OPUS_MAX];
                int nb = opus_chan_encode(oc, p16, n16, op, sizeof op);
                if (nb > 0 && frame_ring_push(ds->rx_ring, op, (size_t)nb) == 0) {
                    uint64_t one = 1;
                    if (write(ds->rx_fd, &one, sizeof one) < 0) { /* non-fatal */ }
                }
            }
            if (last) {
                rx_active = false;
                push_event(ds, DS_TALKER_STOP, mod_num, NULL);
            }
        }

        if (rx_active && now - rx_last > DSTAR_TAIL_MS) {
            rx_active = false;
            push_event(ds, DS_TALKER_STOP, mod_num, NULL);
        }

        /* ---- outbound: engine Opus -> AMBE -> DCS DV ---- */
        if (!rx_active) {
            uint8_t op[DS_OPUS_MAX];
            ssize_t ol;
            while ((ol = frame_ring_pop(ds->tx_ring, op, sizeof op)) > 0) {
                int16_t p16[1920];
                int n16 = opus_chan_decode(oc, op, (int)ol, p16, 1920);
                if (n16 <= 0) continue;
                int16_t p8[960];
                int n8 = resample_down_16k_8k(rs, p16, n16, p8);
                if (tx_gain != 100 && tx_gain > 0) {       /* TX modulation level */
                    for (int i = 0; i < n8; i++) {
                        int v = (int)((long)p8[i] * tx_gain / 100);
                        p8[i] = v > 32767 ? 32767 : (v < -32768 ? -32768 : (int16_t)v);
                    }
                }
                for (int off = 0; off + AMBE_PCM_SAMPLES <= n8; off += AMBE_PCM_SAMPLES) {
                    if (!tx_active && !vocoder_stream_can(vs, VOCODER_ENCODE)) {
                        vocoder_stream_refused(vs, VOCODER_ENCODE);
                        break;                              /* no encoder: start no over */
                    }
                    /* Encode before opening the over, so that the reflector never
                     * sees a transmission that carries no voice. */
                    uint8_t ambe[DSTAR_AMBE_BYTES];
                    if (vocoder_encode(vs, p8 + off, ambe, DSTAR_AMBE_BYTES) < 0)
                        continue;
                    if (!tx_active) {
                        tx_active = true; sl_seq = 0;
                        sl_sid = (uint16_t)(mono_ms() & 0xFFFF) | 1u;  /* non-zero per over */
                        dstar_slow_init(&slow, ds->local_call);
                        log_info("dstar: TX -> %s %c", ds->cfg.reflector, mod);
                    }
                    uint8_t slow3[DSTAR_DVDATA_BYTES];
                    dstar_slow_frame(&slow, sl_seq, slow3);
                    dcs_send_dv(dcs, hdr, sl_sid, sl_seq, 0, ambe, slow3);
                    sl_seq++;
                }
            }
        }

        /* ---- end of an outbound over (engine unkeyed) ---- */
        if (tx_active && atomic_load(&ds->tx_stop_req) &&
            frame_ring_count(ds->tx_ring) == 0) {
            dcs_send_dv(dcs, hdr, sl_sid, sl_seq, 1, DSTAR_NULL_AMBE, DSTAR_END_SLOWDATA);
            log_info("dstar: TX over ended");
            tx_active = false;
        }
        if (!tx_active)
            atomic_store(&ds->tx_stop_req, false);

        /* ---- keepalive + dead-link watchdog ---- */
        if (now - last_poll >= DCS_POLL_MS) {
            dcs_poll(dcs);
            last_poll = now;
        }
        if (now - last_dgram > DCS_DEAD_MS) {
            log_warn("dstar: no keepalive from %s %c — relinking", ds->cfg.reflector, mod);
            break;
        }
    }
}

static void *ds_thread(void *arg)
{
    dstar_t *ds = arg;

    vocoder_stream_t *vs = ds->vs;    /* D-STAR AMBE through the node's vocoder */
    opus_chan_t *oc = opus_chan_new(ds->acfg.sample_rate, ds->acfg.opus_bitrate,
                                    ds->acfg.opus_complexity, (int)ds->acfg.opus_application);
    resample_t *rs = resample_new();
    if (!vs || !oc || !rs) {
        log_error("dstar: worker init failed (vocoder=%p opus=%p rs=%p)",
                  (void *)vs, (void *)oc, (void *)rs);
        atomic_store(&ds->running, false);
    }

    while (atomic_load(&ds->running)) {
        char mod = (char)atomic_load(&ds->sel_module);

        dcs_config_t dc;
        memset(&dc, 0, sizeof dc);
        snprintf(dc.host, sizeof dc.host, "%s", ds->cfg.host);
        dc.port = ds->cfg.port ? ds->cfg.port : DCS_PORT;
        snprintf(dc.refl_call, sizeof dc.refl_call, "%s", ds->cfg.reflector);
        dc.refl_module  = mod;
        dc.local_module = ds->local_module;
        snprintf(dc.local_call, sizeof dc.local_call, "%s", ds->local_call);

        dcs_t *dcs = dcs_open(&dc);
        if (!dcs) { backoff_sleep(ds, 5000); continue; }
        if (dcs_link(dcs) != 0) {
            dcs_close(dcs);
            backoff_sleep(ds, 5000);
            continue;
        }
        log_info("dstar: linked %s %c (%s:%d)", ds->cfg.reflector, mod,
                 ds->cfg.host, dc.port);
        atomic_store(&ds->connected, true);
        push_event(ds, DS_CONNECTED, dstar_module_code(mod), NULL);

        ds_session(ds, dcs, mod, vs, oc, rs);

        atomic_store(&ds->connected, false);
        push_event(ds, DS_DISCONNECTED, dstar_module_code(mod), NULL);
        dcs_unlink(dcs);
        dcs_close(dcs);
        /* If the module changed, relink immediately; otherwise back off. */
        if (atomic_load(&ds->running) && (char)atomic_load(&ds->sel_module) == mod)
            backoff_sleep(ds, 3000);
    }

    if (oc) opus_chan_free(oc);          /* the vocoder is freed by main */
    if (rs) resample_free(rs);
    return NULL;
}

dstar_t *dstar_new(const dstar_config_t *dcfg, const audio_config_t *acfg,
                   vocoder_t *voc)
{
    dstar_t *ds = calloc(1, sizeof *ds);
    if (!ds) return NULL;
    ds->cfg  = *dcfg;
    ds->acfg = *acfg;
    ds->voc  = voc;
    ds->rx_fd = ds->evt_fd = -1;                 /* so an early free closes nothing */
    ds->vs   = vocoder_stream_open(voc, VOCODER_DSTAR, "dstar");
    if (!ds->vs) { free(ds); return NULL; }
    strip_call(dcfg->callsign, ds->local_call, sizeof ds->local_call);
    ds->local_module = dcfg->local_module ? dcfg->local_module
                     : (dcfg->module ? dcfg->module : 'B');

    char boot_mod = dcfg->default_tg ? dstar_module_letter(dcfg->default_tg)
                  : (dcfg->module ? dcfg->module : 'B');

    atomic_init(&ds->running, false);
    atomic_init(&ds->connected, false);
    atomic_init(&ds->sel_module, (int)boot_mod);
    atomic_init(&ds->tx_stop_req, false);
    ds->tx_ring  = frame_ring_new(DS_RING_SLOTS, DS_OPUS_MAX);
    ds->rx_ring  = frame_ring_new(DS_RING_SLOTS, DS_OPUS_MAX);
    ds->evt_ring = frame_ring_new(16, sizeof(dstar_event_t));
    ds->rx_fd    = eventfd(0, EFD_NONBLOCK);
    ds->evt_fd   = eventfd(0, EFD_NONBLOCK);
    if (!ds->tx_ring || !ds->rx_ring || !ds->evt_ring || ds->rx_fd < 0 || ds->evt_fd < 0) {
        dstar_free(ds);
        return NULL;
    }
    return ds;
}

int dstar_start(dstar_t *ds)
{
    if (!ds) return -1;
    atomic_store(&ds->running, true);
    if (pthread_create(&ds->thread, NULL, ds_thread, ds) != 0) {
        atomic_store(&ds->running, false);
        return -1;
    }
    return 0;
}

void dstar_stop(dstar_t *ds)
{
    if (!ds || !atomic_load(&ds->running)) return;
    atomic_store(&ds->running, false);
    pthread_join(ds->thread, NULL);
}

void dstar_free(dstar_t *ds)
{
    if (!ds) return;
    dstar_stop(ds);
    if (ds->tx_ring) frame_ring_free(ds->tx_ring);
    if (ds->rx_ring) frame_ring_free(ds->rx_ring);
    if (ds->evt_ring) frame_ring_free(ds->evt_ring);
    if (ds->rx_fd >= 0) close(ds->rx_fd);
    if (ds->evt_fd >= 0) close(ds->evt_fd);
    vocoder_stream_close(ds->vs);
    free(ds);
}

bool dstar_connected(const dstar_t *ds)
{
    return ds && atomic_load(&((dstar_t *)ds)->connected);
}

int dstar_send_audio(dstar_t *ds, const uint8_t *opus, int len)
{
    if (!ds || len <= 0) return -1;
    /* No D-STAR AMBE encoder: refuse here, so the engine does not count the
     * over as forwarded, rather than accept audio that can never be sent. */
    if (!vocoder_stream_can(ds->vs, VOCODER_ENCODE)) {
        vocoder_stream_refused(ds->vs, VOCODER_ENCODE);
        return -1;
    }
    return frame_ring_push(ds->tx_ring, opus, (size_t)len) == 0 ? 0 : -1;
}

void dstar_tx_stop(dstar_t *ds)
{
    if (ds) atomic_store(&ds->tx_stop_req, true);
}

void dstar_select(dstar_t *ds, uint32_t module_tg)
{
    if (!ds) return;
    atomic_store(&ds->sel_module, (int)dstar_module_letter(module_tg));
}

int dstar_event_fd(const dstar_t *ds) { return ds ? ds->evt_fd : -1; }

int dstar_get_event(dstar_t *ds, dstar_event_t *out)
{
    if (!ds) return -1;
    return frame_ring_pop(ds->evt_ring, out, sizeof *out) > 0 ? 0 : -1;
}

int dstar_rx_audio_fd(const dstar_t *ds) { return ds ? ds->rx_fd : -1; }

int dstar_rx_audio_pop(dstar_t *ds, uint8_t *out, int cap)
{
    if (!ds) return -1;
    ssize_t n = frame_ring_pop(ds->rx_ring, out, (size_t)cap);
    return n > 0 ? (int)n : -1;
}
