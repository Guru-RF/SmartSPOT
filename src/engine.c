#include "engine.h"
#include "command.h"
#include "announce.h"
#include "tg.h"
#include "txlevel.h"     /* how far the level of what is transmitted looks ahead */
#include "ctcss.h"
#include "sa818.h"
#include "util.h"
#include "log.h"

#include <ctype.h>
#include <math.h>
#include <pthread.h>     /* engine_api_reconnect bounces a backend off a detached thread */
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CAP_RING_FRAMES    96   /* ~2 s of 20 ms frames buffered during DTMF entry */
#define PARROT_RING_FRAMES 512  /* ~10 s of recorded local-parrot audio          */
#define PARROT_HIWATER     12   /* keep the TX ring filled to here during replay  */
#define ANN_Q              8    /* queued announce clips (boot ID + each network) */
#define RING_PERIOD_MS     4000 /* inbound-call ring cadence: tone + RX gap        */
#define RING_TIMEOUT_MS    30000/* stop ringing (give up) after this with no answer*/
#define PWR_CONFIRM_MS     30000 /* RF keyup must confirm a power action within this;
                                  * inbound network audio is muted for the whole window
                                  * so the channel is clear for the operator to key up */
#define PWR_EXEC_DELAY_MS   6000 /* after confirm, wait so the "confirmed" announce plays */
#define STATUS_ANN_QUIET_MS 30000 /* on a LOCKED channel, hold net status announces
                                   * until this much silence before speaking them    */

enum { LS_NONE = 0, LS_CONN, LS_DISC };   /* per-link deferred connect/disconnect state */

#define BUSY_QUIET_MS     30000 /* engine_busy: the channel counts as in use for this long
                                * after the last over, call or command */
#define ENGINE_MUTE_MAX 16   /* max muted (link,tg) pairs (#1#) */

/* Hold the beginning of the over until the receiver has had time to identify the tone.
 * The detector confirms it in capture time, independently of the main loop's polling interval. */
#define CTCSS_HOLD_MS     700

struct engine {
    radio_mgr_t   *mgr;
    engine_link_t  links[ENGINE_MAX_LINKS]; /* configured backends, by link index */
    int            n_links;
    char           dest[ENGINE_MAX_LINKS][CFG_DEST_LEN]; /* where each goes: as at the start, whatever is saved since */
    int            slot_link[10]; /* DTMF digit -> link index (-1 = unmapped)       */
    int            cur_link;      /* which link LOCAL audio routes to (TX target)   */
    int            rx_link;       /* which link is currently driving inbound TX
                                   * (-1 = none; the monitor arbitration owner)     */
    uint64_t       over_in_start; /* ms: start of the current inbound (net->radio) over */
    uint32_t       in_tg;         /* what the over that plays is for: a TG, node, module or DG-ID; 0 = not known */
    char           in_who[32];    /* ... who talks, as it was told last ("" = not known) */
    uint32_t       in_dmr;        /* ... its DMR id, as told (BrandMeister; 0 = none)  */
    char           in_alias[ENGINE_ALIAS_LEN]; /* ... and what it said it is, as told */
    uint64_t       in_since;      /* ... and since when it is this one: in_tg can change while over_in_start stays */
    uint64_t       over_out_start;/* ms: start of the current outbound (radio->net) over */

    /* Inbound call (ring -> answer -> private QSO -> idle -> monitor). */
    bool           ringing;       /* an inbound call is alerting on the RF */
    bool           in_call;       /* an answered private call is up        */
    int            ring_link;     /* link the inbound call is on           */
    uint64_t       ring_deadline; /* give up ringing at this time          */
    uint64_t       ring_next;     /* play the next ring tone at this time  */
    char           ring_from[24]; /* caller display id                     */
    int16_t       *ring_pcm;      /* generated ring tone                   */
    int            ring_n;
    int16_t       *roger_pcm;     /* generated end-of-over roger beep       */
    int            roger_n;
    /* RF-confirmed power actions: request -> announce -> keyup confirms -> exec. */
    power_action_t pwr_pending;       /* awaiting an RF keyup to confirm        */
    uint64_t       pwr_confirm_until; /* request auto-cancels at this time      */
    power_action_t pwr_exec;          /* confirmed; runs once pwr_exec_at passes */
    uint64_t       pwr_exec_at;       /* delay so the "confirmed" announce plays */
    power_action_t pwr_ready;         /* main.c takes + executes this           */
    /* Defer an EchoLink connect until its "ECHOLINK <call>" announce has played
     * out, so the operator hears it fully before the node's audio arrives. */
    int            el_defer_link;     /* -1 = none                              */
    uint32_t       el_defer_key;      /* numeric select (0 => call-based)       */
    char           el_defer_call[24]; /* callsign select ("" => key-based)      */
    bool           el_defer_playing;  /* its announce has started               */
    uint64_t       el_defer_until;    /* safety deadline: connect anyway        */
    char           el_call[24];       /* the station chosen by callsign (cur_tg is 0 then) */
    bool           sel_locked;    /* TG selection locked (no inactivity revert) */
    uint64_t       sel_linger_until; /* unlocked non-default TG reverts at this
                                      * deadline (0 = no pending revert)        */
    const config_t *cfg;
    ann_worker_t  *aw;            /* async voice renderer (NULL => CW only) */
    int            radio;
    int            idle_unkey_ms;

    engine_state_t state;
    bool           cos_open;
    bool           local_fwd;     /* sent >=1 audio frame to the net this over */
    uint64_t       fwd_first;     /* ms: when the first one of this over was sent (0 = none yet). local_fwd
                                   * is about the talker session, which a fast re-key goes on with         */
    bool           fwd_refused;   /* before that there was one that the link did not take, or was not there for */
    uint64_t       net_last_ms;   /* last network audio frame timestamp        */
    uint64_t       used_ms;       /* last over, call or command (engine_busy)  */
    uint64_t       tx_stop_at;    /* deferred talker-stop deadline (0 = none):
                                   * on unkey we wait the guard window so the
                                   * reflector plays out the guard-delayed tail
                                   * before the flush (else the end is cut).    */
    uint64_t       in_stop_at;    /* deferred inbound over-end (0 = none): on a
                                   * prompt svxlink end-of-TX, wait until the
                                   * sound card has taken what is still queued
                                   * for it, and for the delay line to drain
                                   * (after the tail-trim), before beep + unkey. */
    int            in_lost;       /* frames of the inbound over that found the
                                   * transmitter's queue full, and were dropped  */

    /* DTMF command capture */
    const dtmf_config_t *dcfg;
    command_t      cmd;
    bool           capturing;        /* a command sequence is being entered     */
    bool           over_had_command; /* a command completed this over -> suppress
                                      * the rest of it (don't relay to the OLD or
                                      * the just-switched-to NEW talkgroup)      */
    uint8_t        cur_gen;          /* generation of the frames in the current over */
    uint8_t        prev_gen;         /* gen to drop: the just-ended over's, set at
                                      * re-key so its draining tail can't bleed in   */
    uint64_t       last_digit_ms;
    frame_ring_t  *capbuf;        /* radio RX frames buffered while capturing    */

    /* Forward guard: at key-up, hold the start of the over instead of relaying
     * it. If a DTMF command shows up within command_guard_ms it is dropped
     * (the talkgroup never opens); otherwise the held audio is flushed and
     * forwarding continues normally. */
    bool           holding;
    uint64_t       hold_until;

    /* Local parrot (#2# toggle): when on, each over is recorded (not relayed)
     * and replayed locally over RF on key-down. */
    bool           parrot_on;
    bool           parrot_next;   /* ... armed while an over was on: that one goes on as it was; from the next one */
    frame_ring_t  *parrot_buf;

    /* Announce clip FIFO — clips render asynchronously and can arrive faster
     * than they play (the boot ID + each network's connect at startup); queue
     * them so none are dropped and they play in submission order. */
    struct { int16_t *pcm; int n; } ann_q[ANN_Q];
    int            ann_q_head, ann_q_count;
    uint32_t       cur_tg;        /* mirror of the selected TG, for announcements */
    int            cur_prio;      /* priority of the current selection (TG '+' level);
                                   * a strictly-higher-priority talker preempts it    */

    /* Auto-follow TG-ID gating (announce_min_sec / announce_mix_pct):
     * follow_pending = a monitored TG awaits a >=announce_min_ms over before its ID
     * is spoken (then mixed UNDER the live feed). sel_announced = the current
     * selection was actually spoken (gates the matching idle-revert announce, so
     * a brief kerchunk stays silent on both ends). follow_link/_tg name it. */
    bool           follow_pending;
    bool           sel_announced;
    int            follow_link;
    uint32_t       follow_tg;
    char           link_call[ENGINE_MAX_LINKS][32];  /* per-link talker/node callsign: announces
                                                       * (EchoLink: speak ON0WV-R, not 357361) +
                                                       * the EV_TALKER/snapshot callsign. 32 =
                                                       * fits the reflector's callsign[32]. */
    char           link_name[ENGINE_MAX_LINKS][24];  /* per-link talker first name (BM radioid);
                                                       * "" for modes that carry no name. */
    uint32_t       link_dmr[ENGINE_MAX_LINKS];       /* BrandMeister: the talker's DMR id (0: none) */
    char           link_alias[ENGINE_MAX_LINKS][ENGINE_ALIAS_LEN];  /* ... and its Talker Alias */
    atomic_bool    link_bouncing[ENGINE_MAX_LINKS];  /* a reconnect (stop+start) is in flight */

    /* #5# hard lock (exclusive: ignore all other traffic) + #1# mute (per-TG: the
     * auto-follow won't switch to it). Both persist across restart (mutelock state
     * file). last_active_* track the most recent talker so #5#/#1# can target the
     * "current or last active" TG even when it isn't the standing selection. */
    bool           hard_locked;       /* #5# exclusive lock active            */
    struct { int link; uint32_t tg; } muted[ENGINE_MUTE_MAX];
    int            n_muted;
    uint32_t       link_tg[ENGINE_MAX_LINKS]; /* latest talker TG per link     */
    uint32_t       talk_tg[ENGINE_MAX_LINKS]; /* the same, and 0 when the latest did not say */
    uint32_t       link_call_tg[ENGINE_MAX_LINKS]; /* SvxLink: the TG where link_call talks (0 = it stopped) */
    bool           link_news[ENGINE_MAX_LINKS];    /* link_call was set since it was told */
    bool           link_fresh[ENGINE_MAX_LINKS];   /* a new stream or talker begins on it: the level of what the
                                                    * links give the transmitter starts afresh (audio.c) */
    bool           parrot_level_off;               /* the parrot's echo plays: that level stands aside for it */
    int            last_active_link;   /* last HEARD link/tg (-1 = none)       */
    uint32_t       last_active_tg;
    uint64_t       last_active_ms;

    /* Deferred + coalesced network connect/disconnect announces, per link:
     * link_ann_pending = latest unspoken state, link_ann_done = last state we
     * actually spoke. engine_tick speaks pending != done only when the channel
     * is idle; a flap that nets back to the spoken state is dropped silently. */
    int8_t         link_ann_pending[ENGINE_MAX_LINKS];
    int8_t         link_ann_done[ENGINE_MAX_LINKS];

    /* #09# input auto-tune (prompt -> wait-for-keyup -> measure -> apply). */
    int            tune;          /* tune_state_t */
    uint64_t       tune_deadline;
    bool           tune_prompt_played;  /* the TUNE prompt actually played (async voice) */
    int            cur_capture_pct;

    /* control/telemetry API (src/control.c) — all inert unless evcb is set. */
    engine_event_cb evcb;
    void           *evud;
    const char     *cmd_source;                 /* tags EV_SELECT source; "dtmf" default  */
    bool            link_up[ENGINE_MAX_LINKS];   /* raw connect state, for the snapshot     */
    engine_state_t  ev_last_state;               /* last EV_TX state emitted (change-only)  */
    bool            ev_last_cos;                 /* last EV_TX cos emitted                  */

    /* output test */
    bool            retune;                      /* the module is given another channel */
    bool            cal;                         /* the receive level is calibrated     */
    bool            cal_over;                    /* ... and this over began in one of the two, or was on when
                                                  * one began: it is nobody's, to its end */
    tone_t          test_tone;
    uint64_t        test_until, test_lease, test_rest;
    char            test_why[32];

    /* CTCSS in software: what the radio was told last, and what the over that is on has of it */
    bool            ct_synced;
    uint64_t        ct_mask;                     /* the tones the receiver looks for */
    bool            ct_filter;                   /* ... and the voice's emphasis and filters are this program's */
    bool            ct_module;                   /* ... as the module was told last (its own three bypassed) */
    int             ct_tx;                       /* the tone that goes out with what is transmitted */
    bool            ct_tx_announce;              /* standalone announcement level, even on the same frequency */
    bool            ct_tx_keep;                  /* what plays is the end of a talkgroup's transmission (its roger beep,
                                                  * an ID that began under it): that talkgroup's tone stays to the end */
    bool            ct_spoke;                    /* announcements were on when last looked */
    int             ct_done;                     /* the one this over was acted on for */
    uint64_t        ct_hold_until;               /* the start of this over waits for its tone until then; 0 = not */
    int             ct_over;                     /* the tone of this over, or of the last one: the parrot's echo has it */
    bool            ct_ok;                       /* this over has a tone that lets it through */

    /* The data frame under the voice ([subaudio], subaudio.h): what the next one says, as it was told last. */
    bool            sa_told, sa_said;            /* something was told; and it was a frame, not "none" */
    subaudio_info_t sa_info;
    int             sa_rssi;                     /* strongest reading of the current or last local over, -1 if none */
};

typedef enum {
    TUNE_OFF = 0,
    TUNE_PROMPT,      /* the "key up and talk" prompt is being announced       */
    TUNE_WAIT,        /* metering armed, waiting for the operator to key up    */
    TUNE_MEASURE,     /* squelch open, measuring the RX peak                   */
    TUNE_MEASURE_DONE,/* hit the measurement cap; peak latched, awaiting unkey */
} tune_state_t;

#define TUNE_TARGET_PEAK   16000   /* aim peak |sample| ~ -6 dBFS (headroom)  */
#define TUNE_MIN_PEAK        500   /* below this: no real signal -> don't set */
#define TUNE_WAIT_MS       20000   /* give up if no transmission arrives      */
#define TUNE_MEASURE_MAX_MS 30000  /* cap a stuck-keyed measurement           */
#define TUNE_PCT_MIN           5
#define TUNE_PCT_MAX          95

static void announce_text(engine_t *e, const char *text);
static void announce_text_tagged(engine_t *e, const char *text, int tag);
static const char *node_call(engine_t *e);
static void mutelock_load(engine_t *e);
static bool tune_persist(engine_t *e, int pct);
/* The Radio page has the channel to itself: nothing is transmitted. */
static bool apart(const engine_t *e) { return e->retune || e->cal; }
static void link_token(const engine_link_t *L, char *out, size_t cap);
static void ct_sync(engine_t *e);
static void ct_tx_sync(engine_t *e);
static bool ct_shut(const engine_t *e);
static void ct_heard(engine_t *e);
static bool spoken(const engine_t *e) { return !e->cfg || e->cfg->ctcss.announce; }

/* ---- control/telemetry event emission (src/control.c via engine_set_event_cb) ---- */
static void emit_ev(engine_t *e, engine_event_kind_t k, int link, uint32_t target,
                    int i0, bool b0, double d0, const char *text)
{
    if (!e->evcb) return;
    engine_event_t ev = { .kind = k, .link = link, .target = target,
                          .i0 = i0, .b0 = b0, .d0 = d0, .text = {0} };
    if (text) snprintf(ev.text, sizeof ev.text, "%s", text);
    e->evcb(e->evud, &ev);
}

/* Emit EV_TX only when the state machine or COS actually changed (dedup). Safe to
 * call freely (every tick + on prompt edges) — a no-op when nothing changed. */
static void push_tx_event(engine_t *e)
{
    if (!e->evcb) return;
    if (e->state == e->ev_last_state && e->cos_open == e->ev_last_cos) return;
    e->ev_last_state = e->state;
    e->ev_last_cos   = e->cos_open;
    emit_ev(e, EV_TX, e->rx_link, 0, (int)e->state, e->cos_open, 0.0, NULL);
}

/* Generate ~1.2 s of a 440+480 Hz ringback tone (mono S16 @ sample_rate). */
static int gen_ring_tone(int16_t *buf, int cap, int sr)
{
    int n = sr * 6 / 5;                 /* 1.2 s */
    if (n > cap) n = cap;
    for (int i = 0; i < n; i++) {
        double t = (double)i / sr;
        double s = sin(2.0 * M_PI * 440.0 * t) + sin(2.0 * M_PI * 480.0 * t);
        buf[i] = (int16_t)(s * 5000.0);  /* two tones -> ~+-10000, ample headroom */
    }
    return n;
}

/* A link as [slots] has one. */
static slot_def_t link_def(const engine_link_t *L)
{
    slot_def_t s = { .type = L->type };
    if      (L->type == SLOT_SVXLINK) s.refl_index  = L->index;
    else if (L->type == SLOT_DSTAR)   s.dstar_index = L->index;
    else if (L->type == SLOT_FUSION)  s.ysf_index   = L->index;
    return s;
}

engine_t *engine_new(radio_mgr_t *mgr,
                     const engine_link_t *links, int n_links, const int slot_link[10],
                     int radio_idx, int net_idle_unkey_ms,
                     const config_t *cfg, ann_worker_t *aw, bool quiet)
{
    engine_t *e = calloc(1, sizeof *e);
    if (!e) return NULL;
    e->mgr   = mgr;
    /* link table (built by main.c from [slots] + the created backends). link 0 is
     * the home link (the primary svxlink reflector) that monitoring reverts to. */
    e->n_links = (n_links > ENGINE_MAX_LINKS) ? ENGINE_MAX_LINKS : (n_links < 0 ? 0 : n_links);
    for (int i = 0; i < e->n_links; i++) {
        slot_def_t s = link_def(&links[i]);
        e->links[i] = links[i];
        if (cfg) config_link_dest(cfg, &s, e->dest[i]);
    }
    for (int d = 0; d < 10; d++) e->slot_link[d] = slot_link ? slot_link[d] : -1;
    e->cur_link  = 0;
    e->rx_link   = -1;
    e->ring_link = -1;
    e->last_active_link = -1;
    e->cfg   = cfg;
    e->cal   = cfg && cfg->audio.gain_lost;     /* before a word is said: radioctl.c ends it */
    e->aw    = aw;
    e->radio = radio_idx;
    e->idle_unkey_ms = net_idle_unkey_ms > 0 ? net_idle_unkey_ms : 700;
    e->state = ENG_IDLE;
    e->dcfg  = cfg ? &cfg->dtmf : NULL;
    e->cur_tg = (e->n_links > 0) ? e->links[0].default_tg : 0;
    /* cur_prio stays 0 (calloc): the home/default TG is not a priority TG. */
    e->cmd_source = "dtmf";   /* the control API overrides this transiently per command */
    e->el_defer_link = -1;    /* no deferred EchoLink connect pending */
    /* pre-arm each link's home TG/node so a monitored TG/node is answerable */
    for (int i = 0; i < e->n_links; i++) {
        engine_link_t *L = &e->links[i];
        if (L->type == SLOT_BRANDMEISTER && L->bm)
            brandmeister_select(L->bm, L->default_tg, 0);
        else if (L->type == SLOT_ALLSTAR && L->allstar && L->default_tg)
            allstar_select(L->allstar, L->default_tg);
        else if (L->type == SLOT_DSTAR && L->dstar && L->default_tg)
            dstar_select(L->dstar, L->default_tg);
        else if (L->type == SLOT_ECHOLINK && L->echolink && L->default_tg)
            echolink_select(L->echolink, L->default_tg);
        else if (L->type == SLOT_FUSION && L->ysf && L->default_tg)
            ysf_select(L->ysf, L->default_tg);
    }
    e->cur_capture_pct = cfg ? cfg->audio.capture_pct : 19;
    {   /* inbound-call ring tone */
        int sr = cfg ? cfg->audio.sample_rate : 16000;
        int cap = sr * 6 / 5 + 1;
        e->ring_pcm = malloc(sizeof(int16_t) * (size_t)cap);
        if (e->ring_pcm) e->ring_n = gen_ring_tone(e->ring_pcm, cap, sr);
    }
    if (cfg && cfg->audio.roger_beep) {   /* end-of-over courtesy beep: 800 Hz / 120 ms */
        int cap = 16 * 130;               /* 130 ms @ 16 kHz */
        e->roger_pcm = malloc(sizeof(int16_t) * (size_t)cap);
        if (e->roger_pcm)
            e->roger_n = announce_render_tone(800, 120, ANNOUNCE_AMP, e->roger_pcm, cap);
    }
    mutelock_load(e);   /* restore #5# lock / #1# mutes from the last session */
    command_init(&e->cmd);
    /* the start of an over is held for a command that may come (the forward guard), and for the tone that says
     * where it goes ([ctcss]): the second without DTMF as well */
    e->capbuf = frame_ring_new(CAP_RING_FRAMES, AH_MAX_OPUS);
    if (e->dcfg && e->dcfg->enabled)
        e->parrot_buf = frame_ring_new(PARROT_RING_FRAMES, AH_MAX_OPUS);
    if (!e->capbuf || (e->dcfg && e->dcfg->enabled && !e->parrot_buf)) {
        if (e->capbuf) frame_ring_free(e->capbuf);
        if (e->parrot_buf) frame_ring_free(e->parrot_buf);
        free(e->ring_pcm);
        free(e->roger_pcm);
        free(e);
        return NULL;
    }
    e->ct_spoke  = spoken(e);
    e->sa_rssi = -1;
    e->ct_module = cfg && config_ctcss_in_use(cfg, radio_idx);     /* as main.c told the module at the start */
    ct_sync(e);
    /* Boot/station ID first, before any network-connect announce queues up. A quiet
     * start has none, and the links count as spoken for: what is heard of them is
     * the first time one is lost. */
    if (quiet) {
        for (int i = 0; i < ENGINE_MAX_LINKS; i++) e->link_ann_done[i] = LS_CONN;
    } else {
        char t[48];
        snprintf(t, sizeof t, "%s RUNNING", node_call(e));
        announce_text(e, t);
    }
    return e;
}

void engine_free(engine_t *e)
{
    if (!e) return;
    if (e->capbuf) frame_ring_free(e->capbuf);
    if (e->parrot_buf) frame_ring_free(e->parrot_buf);
    for (int i = 0; i < e->ann_q_count; i++)
        free(e->ann_q[(e->ann_q_head + i) % ANN_Q].pcm);
    free(e->ring_pcm);
    free(e->roger_pcm);
    free(e);
}

engine_state_t engine_state(const engine_t *e) { return e->state; }

/* ---- control/telemetry getters + the event-cb registration (src/control.c) ---- */
void engine_set_event_cb(engine_t *e, engine_event_cb cb, void *ud) { e->evcb = cb; e->evud = ud; }

bool        engine_cos_open(const engine_t *e)    { return e->cos_open; }
int         engine_cur_link(const engine_t *e)    { return e->cur_link; }
uint32_t    engine_cur_tg(const engine_t *e)      { return e->cur_tg; }
int         engine_cur_prio(const engine_t *e)    { return e->cur_prio; }
int         engine_rx_link(const engine_t *e)     { return e->rx_link; }
bool        engine_sel_locked(const engine_t *e)  { return e->sel_locked; }
bool        engine_hard_locked(const engine_t *e) { return e->hard_locked; }
bool        engine_ringing(const engine_t *e)     { return e->ringing; }
bool        engine_in_call(const engine_t *e)     { return e->in_call; }
const char *engine_ring_from(const engine_t *e)   { return e->ring_from; }
int         engine_n_links(const engine_t *e)     { return e->n_links; }
/* "following": on a temporary, auto-reverting selection (followed or manually
 * selected with linger armed) rather than the home TG or a hard lock. */
bool        engine_follow_active(const engine_t *e) { return e->sel_linger_until != 0 && !e->hard_locked; }
/* The TG a link is currently on: the selection for the active link, else its last
 * talker TG. Lets the dashboard mute the TG a link is actually talking on. */
uint32_t    engine_link_active_tg(const engine_t *e, int idx) {
    if (idx < 0 || idx >= e->n_links) return 0;
    return (idx == e->cur_link) ? e->cur_tg : e->link_tg[idx];
}
/* The live inbound talker (only while playing network audio, ENG_TX): its link,
 * the TG it is for (0 = not known; the selected one may be another), and the
 * resolved callsign ("" if none). Lets a client that
 * connects mid-over learn who is talking from the state snapshot, not just the
 * live talker event. Returns false when not playing inbound. NULL-safe outs. */
bool engine_talker(const engine_t *e, int *link, uint32_t *tg,
                   const char **call, const char **name) {
    if (!e || e->state != ENG_TX) return false;
    int l = e->rx_link;
    bool ok = (l >= 0 && l < ENGINE_MAX_LINKS);
    if (link) *link = l;
    if (tg)   *tg   = e->in_tg;
    if (call) *call = e->in_who;
    if (name) *name = ok ? e->link_name[l] : "";
    return true;
}

void engine_talker_dmr(const engine_t *e, uint32_t *id, const char **alias)
{
    if (id)    *id    = e ? e->in_dmr : 0;
    if (alias) *alias = e ? e->in_alias : "";
}

bool engine_link_info(const engine_t *e, int idx, slot_type_t *type, const char **name,
                      const char **label, uint32_t *default_tg, int *priority)
{
    if (idx < 0 || idx >= e->n_links) return false;
    const engine_link_t *L = &e->links[idx];
    if (type)       *type       = L->type;
    if (name)       *name       = L->name;
    if (label)      *label      = L->label;
    if (default_tg) *default_tg = L->default_tg;
    if (priority)   *priority   = L->priority;
    return true;
}
bool engine_link_connected(const engine_t *e, int idx)
{
    return idx >= 0 && idx < e->n_links && e->link_up[idx];
}
bool engine_link_uses_cert(const engine_t *e, int idx)
{
    if (idx < 0 || idx >= e->n_links) return false;
    const engine_link_t *L = &e->links[idx];
    return L->type == SLOT_SVXLINK && L->refl && reflector_uses_cert(L->refl);
}
int engine_slot_for_link(const engine_t *e, int link)
{
    for (int d = 0; d < 10; d++) if (e->slot_link[d] == link) return d;
    return -1;
}
int engine_muted_list(const engine_t *e, int *links, uint32_t *tgs, int max)
{
    int n = e->n_muted < max ? e->n_muted : max;
    for (int i = 0; i < n; i++) {
        if (links) links[i] = e->muted[i].link;
        if (tgs)   tgs[i]   = e->muted[i].tg;
    }
    return n;
}

static engine_link_t *link_at(engine_t *e, int idx)
{
    return (idx >= 0 && idx < e->n_links) ? &e->links[idx] : NULL;
}

/* Human name of a link for logs/announce: the svxlink reflector's domain/host,
 * or "brandmeister"/"allstar" — set by main.c when the link table is built. */
static const char *net_name_of(engine_t *e, int link)
{
    engine_link_t *L = link_at(e, link);
    return (L && L->name && L->name[0]) ? L->name : "net";
}

/* What the audio is for that a link gives now: a TG, node, module or DG-ID; 0 = nobody said. Not what is selected here:
 * a link that is only listened to has its own. A reflector sends the audio of one TG, the one the link has selected there.
 * The others say it before every over; where a link is connected to one thing at a time, it is that when they do not. */
static uint32_t audio_tg(const engine_t *e, int link)
{
    if (link < 0 || link >= e->n_links) return 0;
    const engine_link_t *L = &e->links[link];
    if (L->type == SLOT_SVXLINK) return L->refl ? reflector_selected_tg(L->refl) : 0;
    if (!e->talk_tg[link] && link == e->cur_link && (L->type == SLOT_ALLSTAR || L->type == SLOT_DSTAR)) return e->cur_tg;
    return e->talk_tg[link];
}

/* ---- CTCSS in software ([ctcss], config.h) ----
 * The module has no tone of its own. What is transmitted gets one here, and what is received is asked for one:
 *   - an over from a talkgroup that has a tone in the map goes out with that tone, anything else from a link with
 *     the radio's own ([radio.*] ctcss_tx, or ctcss_rx when that is none);
 *   - a standalone announcement uses the configured tone or follows the current selection.
 *     An ID mixed under an over and the beep at its end keep the tone of that over.
 *   - a tone of the map that is heard for sure selects its talkgroup (ct_heard());
 *   - with a tone on the radio, an over without that tone, or one of the map, goes to no link.
 * With the map off all talkgroups use the radio's tone, both ways. */
static bool ct_soft(const engine_t *e) { return e->cfg && config_ctcss_soft(e->cfg, e->radio); }
static bool ct_mapped(const engine_t *e) { return ct_soft(e) && e->cfg->ctcss.map; }
static int  ct_own(const engine_t *e) { return ct_soft(e) ? config_ctcss_tone(e->cfg, e->radio) : 0; }

/* The link an entry of the map is for, -1 when it is not one of this unit's. */
static int ct_link(const engine_t *e, const ctcss_entry_t *m)
{
    char tok[CFG_CTCSS_LINK + 16];
    for (int i = 0; m->set && i < e->n_links; i++) {
        link_token(&e->links[i], tok, sizeof tok);
        if (!strcmp(tok, m->link)) return i;
    }
    return -1;
}

/* The tone that goes out with what comes from this talkgroup of this link. */
static int ct_tone_for(const engine_t *e, int link, uint32_t tg)
{
    if (ct_mapped(e) && link >= 0 && link < e->n_links && tg) {
        char tok[CFG_CTCSS_LINK + 16];
        link_token(&e->links[link], tok, sizeof tok);
        int t = config_ctcss_for(&e->cfg->ctcss, tok, tg);
        if (t) return t;
    }
    return ct_own(e);
}

/* The tone for what is transmitted now. */
static void ct_tx_sync(engine_t *e)
{
    int t = 0;
    if (!ct_soft(e)) {
        t = 0;
    } else if (e->state == ENG_TX) {
        uint32_t tg = e->in_tg ? e->in_tg : audio_tg(e, e->rx_link);
        if (!tg && e->rx_link == e->cur_link) tg = e->cur_tg;
        t = ct_tone_for(e, e->rx_link, tg);
    } else if (e->state == ENG_ANNOUNCE) {
        if (e->ct_tx_keep)
            t = e->ct_tx;                   /* the end of a talkgroup's transmission: as that was */
        else if (e->cfg->ctcss.announce_follow)
            t = ct_tone_for(e, e->cur_link, e->cur_tg);
        else if (e->cfg->ctcss.announce_tone == CTCSS_TONE_RADIO)
            t = ct_own(e);
        else
            t = e->cfg->ctcss.announce_tone;
    } else if (e->state == ENG_PARROT) {
        t = e->ct_over ? e->ct_over : ct_own(e);    /* back to who spoke: on the tone they came in with */
    }                                       /* the output test: none, its tones are sent as they are */
    bool announce = e->state == ENG_ANNOUNCE && !e->ct_tx_keep;
    if (t == e->ct_tx && announce == e->ct_tx_announce && e->ct_synced) return;
    e->ct_tx = t;
    e->ct_tx_announce = announce;
    radio_ctcss_tx(e->mgr, e->radio, t, announce);
}

/* ---- the data frame under the voice ([subaudio], config.h; subaudio.h; docs/SUBAUDIO.md) ----
 * The audio thread gets the hotspot's callsign, mode and talkgroup whenever the frame changes. While a link's over
 * plays, the frame also names its talker if known. Every frame reports the strongest reading of the last local over
 * once the receiver has one. The output test goes out without a frame, as does a hotspot with no callsign. */
static uint8_t sa_mode(const engine_t *e, int link)
{
    if (link < 0 || link >= e->n_links) return SUBAUDIO_IDLE;
    switch (e->links[link].type) {
    case SLOT_SVXLINK:      return SUBAUDIO_SVXLINK;
    case SLOT_DSTAR:        return SUBAUDIO_DSTAR;
    case SLOT_BRANDMEISTER: return SUBAUDIO_DMR;
    case SLOT_FUSION:       return SUBAUDIO_YSF;
    case SLOT_ECHOLINK:     return SUBAUDIO_ECHOLINK;
    case SLOT_ALLSTAR:      return SUBAUDIO_ALLSTAR;
    default:                return SUBAUDIO_OTHER;
    }
}

/* A reading of the module as a step of the S-meter, as the dashboard draws it (web/app.js): smeter_rssi_lo is S1,
 * smeter_rssi_hi is S9+40. */
static int sa_strength(const engine_t *e, int rssi)
{
    const radio_config_t *r = &e->cfg->radios[e->radio];
    if (r->smeter_rssi_hi <= r->smeter_rssi_lo) return 0;
    long s = lrint(1.0 + 12.0 * (rssi - r->smeter_rssi_lo) / (double)(r->smeter_rssi_hi - r->smeter_rssi_lo));
    return s < 0 ? 0 : s > 15 ? 15 : (int)s;
}

static void sa_copy(char to[SUBAUDIO_CALL + 1], const char *from)
{
    size_t n = strnlen(from, SUBAUDIO_CALL);
    memcpy(to, from, n);
    to[n] = '\0';
}

static void sa_sync(engine_t *e)
{
    if (!e->cfg || !e->cfg->subaudio.enable)
        return;
    const radio_state_t *st = radio_mgr_state(e->mgr, e->radio);
    if (st && e->state == ENG_RX && e->cos_open && st->last_rssi > e->sa_rssi)
        e->sa_rssi = st->last_rssi;

    subaudio_info_t in;
    memset(&in, 0, sizeof in);
    bool say = e->cfg->node.callsign[0] && e->state != ENG_TEST;
    if (say) {
        bool     playing = e->state == ENG_TX;
        int      link = playing ? e->rx_link : e->cur_link;
        uint32_t tg = 0;
        if (playing) {
            tg = e->in_tg ? e->in_tg : audio_tg(e, e->rx_link);
            if (!tg && e->rx_link == e->cur_link) tg = e->cur_tg;
            sa_copy(in.remote, e->in_who);
        } else if (link >= 0 && link < e->n_links) {
            tg = e->cur_tg;
        }
        sa_copy(in.call, e->cfg->node.callsign);
        in.mode = sa_mode(e, link);
        in.has_tg = tg != 0;
        in.tg = tg;
        if (e->sa_rssi >= 0) {
            in.has_report = true;
            in.report = subaudio_report(sa_strength(e, e->sa_rssi), 0);
        }
    }
    if (e->sa_told && say == e->sa_said && !memcmp(&in, &e->sa_info, sizeof in))
        return;
    e->sa_told = true;
    e->sa_said = say;
    memcpy(&e->sa_info, &in, sizeof in);        /* every byte of it: it is compared whole */
    radio_subaudio(e->mgr, e->radio, say ? &in : NULL);
}

/* What the receiver looks for, and whose the emphasis and the filters of the voice are, the module's or this program's:
 * told again whenever the configuration has made it something else (the CTCSS and Radio pages set it while the program
 * runs). */
static void ct_sync(engine_t *e)
{
    uint64_t mask = CTCSS_BIT(ct_own(e));
    for (int t = 1; ct_mapped(e) && t < CFG_CTCSS_TONES; t++)
        if (ct_link(e, &e->cfg->ctcss.tone[t]) >= 0)
            mask |= CTCSS_BIT(t);
    bool filter = e->cfg && config_ctcss_in_use(e->cfg, e->radio);
    if (!e->ct_synced || mask != e->ct_mask) {
        e->ct_mask = mask;
        radio_ctcss_rx(e->mgr, e->radio, mask);
    }
    if (!e->ct_synced || filter != e->ct_filter) {
        e->ct_filter = filter;
        radio_ctcss_filter(e->mgr, e->radio, filter);
    }
    if (filter != e->ct_module) {           /* the module passes the audio flat, or filters it itself again */
        e->ct_module = filter;
        radio_sync_filter(e->mgr, e->radio);
        log_info("ctcss: the module's own emphasis, high-pass and low-pass are %s",
                 filter ? "bypassed: the tones, and the emphasis of the voice, are made here" : "as the radio has them again");
    }
    ct_tx_sync(e);
    e->ct_synced = true;
}

/* A tone is asked for, and this over has not shown one that lets it through: none of it goes to a link. */
static bool ct_shut(const engine_t *e)
{
    return ct_own(e) != 0 && !e->ct_ok;
}

/* The over that was told of last has ended: its length for the log and for who looks. */
static void in_over_done(engine_t *e)
{
    double secs = (mono_ms() - e->in_since) / 1000.0;
    log_info("engine: %s in  %.1f s", net_name_of(e, e->rx_link), secs);
    if (e->in_lost > 0)           /* they came faster than the sound card takes them, more than the queue holds */
        log_warn("engine: %s in: %d frame(s) found the transmitter's queue full and were dropped",
                 net_name_of(e, e->rx_link), e->in_lost);
    e->in_lost = 0;
    emit_ev(e, EV_OVER,   e->rx_link, e->in_tg, 0, false, secs, "in");
    emit_ev(e, EV_TALKER, e->rx_link, e->in_tg, 0, false, 0.0, NULL);   /* stop */
}

/* Tell whose over plays: when it begins, and again when it turns out to be somebody else's than was told. One for another
 * TG is another over, even though the transmitter goes on (and the roger beep and the follow ID count from its start). */
static void in_over_tell(engine_t *e, bool begins)
{
    int l = e->rx_link;
    uint32_t tg = audio_tg(e, l);
    if (!begins && tg == e->in_tg && !e->link_news[l]) return;
    e->link_news[l] = false;
    /* SvxLink names the talkers of all TGs the link monitors: only the one of this TG is who is heard */
    bool known = e->links[l].type != SLOT_SVXLINK || e->link_call_tg[l] == tg;
    const char *call = known ? e->link_call[l] : "";
    const char *alias = known ? e->link_alias[l] : "";
    uint32_t dmr = known ? e->link_dmr[l] : 0;
    if (!begins && tg != e->in_tg) { in_over_done(e); begins = true; }
    bool same = !strcmp(call, e->in_who) && dmr == e->in_dmr;      /* the same talker */
    if (!begins && same && !strcmp(alias, e->in_alias)) return;
    /* another over, or another talker than was told (not the first word of who it is, as SvxLink's that comes after its
     * first audio): the level of what goes on the air starts afresh */
    if (begins || (!same && (e->in_who[0] || e->in_dmr))) e->link_fresh[l] = true;
    if (begins) e->in_since = mono_ms();
    e->in_tg = tg;
    ct_tx_sync(e);                    /* with the tone of this talkgroup */
    e->in_dmr = dmr;
    snprintf(e->in_who, sizeof e->in_who, "%s", call);
    snprintf(e->in_alias, sizeof e->in_alias, "%s", alias);
    /* b0: the same over and talker, and more of who it is (a Talker Alias that came after its first audio): the
     * client puts it where it told this over, and makes no new one of it */
    emit_ev(e, EV_TALKER, l, tg, 1, !begins && same, 0.0, call);
}

/* End the inbound (network -> radio) over: tell its duration, clear the start
 * marker, and return the duration in ms (0 = no over was in progress). */
static uint64_t end_in_over(engine_t *e)
{
    if (!e->over_in_start)
        return 0;
    uint64_t dur = mono_ms() - e->over_in_start;
    in_over_done(e);
    e->over_in_start = 0;
    return dur;
}

/* How long the sound card needs for what is still queued for the transmitter: it takes one frame a period. Frames
 * that came while the carrier was brought up (tx_delay) stay queued behind the others for as long as the over lasts,
 * and so does what came in a bunch: when a talker stops, that much of the over has not been played yet. */
static int tx_period_ms(const engine_t *e)
{
    int ms = 20;
    if (e->cfg && e->cfg->audio.sample_rate > 0 && e->cfg->audio.period_frames > 0)
        ms = e->cfg->audio.period_frames * 1000 / e->cfg->audio.sample_rate;
    return ms > 0 ? ms : 20;
}
static uint64_t tx_queued_ms(const engine_t *e)
{
    int n = radio_tx_pending(e->mgr, e->radio);
    return n > 0 ? (uint64_t)n * (uint64_t)tx_period_ms(e) : 0;
}

/* What the audio thread holds of what it took off the queue: the look-ahead of the level of what is transmitted
 * ([tx] normalize, whole periods of it: txlevel.h), then the output delay. */
static uint64_t tx_held_ms(const engine_t *e)
{
    if (!e->cfg)
        return 0;
    int p = tx_period_ms(e), dly = e->cfg->audio.output_delay_ms;
    uint64_t look = e->cfg->audio.tx_normalize ? (uint64_t)((TXLEVEL_LOOK_MS + p - 1) / p * p) : 0;
    return look + (dly > 0 ? (uint64_t)dly : 0);
}

/* The talker of the over that plays has stopped: how long from now until all of it has been sent. What is queued
 * first (one period a frame), then what the audio thread holds, with the trimmed tail in it. 0: it has been, there is
 * nothing to wait for. While the carrier is still being brought up nothing is taken off the queue: then it says when
 * to look again. No longer than the network may be silent anyway: engine_tick() ends the over then, whatever is left. */
static uint64_t in_stop_wait(const engine_t *e)
{
    const radio_state_t *r = radio_mgr_state(e->mgr, e->radio);
    uint64_t queued = tx_queued_ms(e), held = tx_held_ms(e);
    if (queued && r && r->ptt && !r->tx_audio)
        return (uint64_t)tx_period_ms(e);
    return queued + (held ? held + 40 : 0);
}

static void stop_tx(engine_t *e)
{
    uint64_t dur = end_in_over(e);
    /* A follow-ID is still playing mixed under this over. If the local user is
     * keying up (cos_open) they preempt it — drop it. Otherwise keep the carrier
     * up and let it finish at full volume (the feed is gone now); the
     * ENG_ANNOUNCE drain unkeys once it ends. The ID covers the courtesy tail,
     * so skip the roger beep in this case. */
    if (radio_announce_mix_busy(e->mgr, e->radio)) {
        if (e->cos_open) {
            radio_announce_mix_stop(e->mgr, e->radio);
        } else {
            radio_announce_mix_full(e->mgr, e->radio);   /* feed gone -> ramp to 100% */
            e->state = ENG_ANNOUNCE;
            e->ct_tx_keep = true;                        /* it began under that talkgroup: with its tone to the end */
            return;
        }
    }
    /* Seamless end-of-over roger beep: the carrier is still up from the over, so
     * play it straight into the TX path and let the ENG_ANNOUNCE drain path
     * unkey it. Skipped when the local user is keying up (cos_open) — that path
     * preempts the over, it doesn't end it. */
    if (dur && !e->cos_open &&
        e->cfg && e->cfg->audio.roger_beep && e->roger_pcm && e->roger_n > 0 &&
        dur >= (uint64_t)e->cfg->audio.roger_beep_min_ms &&
        radio_announce_play(e->mgr, e->radio, e->roger_pcm, e->roger_n) == 0) {
        e->state = ENG_ANNOUNCE;           /* engine_tick drains it, then unkeys */
        e->ct_tx_keep = true;              /* the beep is the end of that talkgroup's over: with its tone */
        return;
    }
    radio_ptt(e->mgr, e->radio, false);   /* radio.c no-ops if not keyed */
    e->state = e->cos_open ? ENG_RX : ENG_IDLE;
}

/* Discard everything buffered during a DTMF command entry. */
static void capture_drop(engine_t *e)
{
    if (!e->capbuf) return;
    uint8_t scratch[AH_MAX_OPUS];
    while (frame_ring_pop(e->capbuf, scratch, sizeof scratch) >= 0) { /* drop */ }
}

/* Route to the currently-selected link (svxlink reflector, BrandMeister or AllStar). */
static int net_send_audio(engine_t *e, const uint8_t *opus, int len)
{
    engine_link_t *L = link_at(e, e->cur_link);
    if (!L) return -1;
    if (L->type == SLOT_BRANDMEISTER) return brandmeister_send_audio(L->bm, opus, len);
    if (L->type == SLOT_ALLSTAR)      return allstar_send_audio(L->allstar, opus, len);
    if (L->type == SLOT_DSTAR)        return dstar_send_audio(L->dstar, opus, len);
    if (L->type == SLOT_ECHOLINK)     return echolink_send_audio(L->echolink, opus, len);
    if (L->type == SLOT_FUSION)       return ysf_send_audio(L->ysf, opus, len);
    return reflector_send_audio(L->refl, opus, len);
}
static void net_tx_stop(engine_t *e)
{
    engine_link_t *L = link_at(e, e->cur_link);
    if (!L) return;
    if (L->type == SLOT_BRANDMEISTER) brandmeister_tx_stop(L->bm);
    else if (L->type == SLOT_ALLSTAR) allstar_tx_stop(L->allstar);
    else if (L->type == SLOT_DSTAR)   dstar_tx_stop(L->dstar);
    else if (L->type == SLOT_ECHOLINK) echolink_tx_stop(L->echolink);
    else if (L->type == SLOT_FUSION)   ysf_tx_stop(L->ysf);
    else                              reflector_tx_stop(L->refl);
}
static bool net_connected(engine_t *e)
{
    engine_link_t *L = link_at(e, e->cur_link);
    if (!L) return false;
    if (L->type == SLOT_BRANDMEISTER) return brandmeister_connected(L->bm);
    if (L->type == SLOT_ALLSTAR)      return allstar_connected(L->allstar);
    if (L->type == SLOT_DSTAR)        return dstar_connected(L->dstar);
    if (L->type == SLOT_ECHOLINK)     return echolink_connected(L->echolink);
    if (L->type == SLOT_FUSION)       return ysf_connected(L->ysf);
    return reflector_connected(L->refl);
}

/* The "home" TG of the current link — what an unlocked selection reverts to. */
static uint32_t net_default_tg(engine_t *e)
{
    engine_link_t *L = link_at(e, e->cur_link);
    return L ? L->default_tg : 0;
}

/* Arm the inactivity revert for the current selection: a followed/selected,
 * unlocked TG HOLDS the line (other links suppressed) for node.linger_sec, then
 * reverts to the home TG and resumes monitoring. Locked / parked = no revert.
 * NB: this fires for a followed talker even when its TG is the link's default —
 * so an active QSO is held rather than the radio hopping to the next link that
 * starts a QSO (the "does not hold" bug). Only when NOTHING was followed/selected
 * (idle on home) is the line un-focused, so passive monitoring stays free. */
static void linger_arm(engine_t *e)
{
    int sec = e->cfg ? e->cfg->node.linger_sec : 0;
    if (!e->sel_locked && sec > 0 && e->cur_tg != 0)
        e->sel_linger_until = mono_ms() + (uint64_t)sec * 1000;
    else
        e->sel_linger_until = 0;
}

/* Inactivity timeout for an answered private call (no audio -> monitoring). */
static uint64_t call_linger_ms(const engine_t *e)
{
    int sec = e->cfg ? e->cfg->node.linger_sec : 0;
    return (uint64_t)(sec > 0 ? sec : 10) * 1000;
}

/* Activity on the current selection — push the revert deadline out. */
static void linger_bump(engine_t *e)
{
    if (!e->sel_linger_until) return;
    if (e->in_call) { e->sel_linger_until = mono_ms() + call_linger_ms(e); return; }
    int sec = e->cfg ? e->cfg->node.linger_sec : 0;
    if (sec > 0) e->sel_linger_until = mono_ms() + (uint64_t)sec * 1000;
}

/* Speak a TG/group/node selection label (used by the auto-follow and the idle
 * revert), mirroring the manual *N<tg># select announce — so a svxlink follow /
 * revert is announced just like a BrandMeister group switch. */
static void selection_text(engine_t *e, const engine_link_t *L, uint32_t tg, char *buf, size_t sz)
{
    if      (L->type == SLOT_BRANDMEISTER) snprintf(buf, sz, "BM TG %u", tg);
    else if (L->type == SLOT_ALLSTAR)      snprintf(buf, sz, "ASL %u", tg);
    else if (L->type == SLOT_DSTAR)        snprintf(buf, sz, "DSTAR %c", dstar_module_letter(tg));
    else if (L->type == SLOT_FUSION) {
        const char *nm = (L->label && L->label[0]) ? L->label : "FUSION";
        if      (tg == YSF_ROOM_NONE) snprintf(buf, sz, "%s OFF", nm);
        else if (tg == 0)             snprintf(buf, sz, "%s WORLD", nm);
        else                          snprintf(buf, sz, "%s %u", nm, tg);
    }
    else if (L->type == SLOT_ECHOLINK) {   /* prefer the node callsign over the number */
        int li = (int)(L - e->links);
        const char *call = (li >= 0 && li < ENGINE_MAX_LINKS) ? e->link_call[li] : "";
        if (call[0]) snprintf(buf, sz, "ECHOLINK %s", call);
        else         snprintf(buf, sz, "ECHOLINK %u", tg);
    }
    else if (L->label && L->label[0])      snprintf(buf, sz, "SVX %s TG %u", L->label, tg);
    else                                   snprintf(buf, sz, "SVX TG %u", tg);
}

static void announce_selection(engine_t *e, const engine_link_t *L, uint32_t tg)
{
    if (!L) return;
    char text[64];
    selection_text(e, L, tg, text, sizeof text);
    /* A TG/room ID should DUCK UNDER a live over (mix), not wait for it to end —
     * ANN_TAG_MIX mixes when an over is playing and falls through to a normal
     * full-volume announce when idle. Same for every network. */
    announce_text_tagged(e, text, ANN_TAG_MIX);
}

/* main.c publishes the active node's callsign (from the backend talker/connect
 * event) so announces can speak it instead of the bare node number. */
void engine_set_link_call(engine_t *e, int link, const char *call)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS) return;
    snprintf(e->link_call[link], sizeof e->link_call[link], "%s", call ? call : "");
    e->link_news[link] = true;        /* when an over of this link plays already: see in_over_tell() */
}

/* The talker's first name (radioid, BrandMeister only) for the EV_TALKER/snapshot
 * "name" field. Set (possibly "") on each per-talker over so it never goes stale. */
void engine_set_link_name(engine_t *e, int link, const char *name)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS) return;
    snprintf(e->link_name[link], sizeof e->link_name[link], "%s", name ? name : "");
}
const char *engine_link_name(const engine_t *e, int link)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS) return "";
    return e->link_name[link];
}

void engine_set_link_dmr(engine_t *e, int link, uint32_t id)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS) return;
    e->link_dmr[link] = id;
    e->link_alias[link][0] = '\0';
    e->link_news[link] = true;
}

bool engine_set_link_alias(engine_t *e, int link, uint32_t id, const char *alias)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS || id == 0 || id != e->link_dmr[link]) return false;
    snprintf(e->link_alias[link], sizeof e->link_alias[link], "%s", alias ? alias : "");
    e->link_news[link] = true;        /* when its over plays already: told again, in_over_tell() */
    return true;
}

/* Drop any pending/active auto-follow TG-ID gating. Call wherever the selection
 * is forced home or away (revert, park, private-call end, link drop) so the gate
 * in engine_on_net_audio can't later fire the ID against a stale follow_link. */
static void reset_follow_state(engine_t *e)
{
    e->follow_pending = false;
    e->sel_announced  = false;
}

/* ---- #5# hard lock (exclusive) / #1# mute (per-TG no-follow) ----------------
 * Hard lock pins the selection and suppresses every other link's talker + audio
 * (engine_on_net_audio / engine_on_net_talker check selection_focused). Mute keeps
 * a (link,tg) from being auto-followed. Both persist (mutelock state file). */

static bool is_muted(const engine_t *e, int link, uint32_t tg)
{
    for (int i = 0; i < e->n_muted; i++)
        if (e->muted[i].link == link && e->muted[i].tg == tg) return true;
    return false;
}

/* "Focused" = committed to the current selection, so other links are suppressed:
 * a non-home selection within its linger window, a *0# soft (link) lock, or a #5#
 * hard lock. Both locks freeze the LINK, so other links stay suppressed while
 * either is engaged. The home (default) selection with no lock is never focused,
 * so monitoring of other links resumes. */
static bool selection_focused(const engine_t *e)
{
    return e->hard_locked || e->sel_locked || e->sel_linger_until != 0;
}

/* Per-TG priority (number of '+' markers in monitor_tgs); 0 = no priority. */
static int tg_priority(const engine_link_t *L, uint32_t tg)
{
    if (!L) return 0;
    for (int i = 0; i < L->n_tg_prio; i++)
        if (L->tg_prio[i].tg == tg) return L->tg_prio[i].prio;
    return 0;
}

/* Effective priority of a talker on (link, tg): the TG's own '+' priority if it has
 * one, else the link's per-[slots] '+' priority. This is what BOTH the selection
 * follow AND the mid-over audio preempt compare, so priority works CROSS-PROTOCOL
 * (a high-priority svxlink TG cuts into an AllStar/BM/D-STAR/EchoLink over, etc.). */
static int effective_priority(const engine_link_t *L, uint32_t tg)
{
    if (!L) return 0;
    int p = tg_priority(L, tg);
    return p > 0 ? p : L->priority;
}

/* Apply a selection to the backend + mirror it into cur_link/cur_tg (no announce). */
static void select_link_tg(engine_t *e, int link, uint32_t tg)
{
    engine_link_t *L = link_at(e, link);
    if (!L) return;
    if      (L->type == SLOT_BRANDMEISTER && L->bm)   brandmeister_select(L->bm, tg, 0);
    else if (L->type == SLOT_ALLSTAR && L->allstar)   allstar_select(L->allstar, tg);
    else if (L->type == SLOT_DSTAR && L->dstar)       dstar_select(L->dstar, tg);
    else if (L->type == SLOT_ECHOLINK && L->echolink) echolink_select(L->echolink, tg);
    else if (L->type == SLOT_FUSION && L->ysf)        ysf_select(L->ysf, tg);
    else if (L->refl)                                 reflector_select_tg(L->refl, tg);
    e->cur_link = link;
    e->cur_tg   = tg;
    e->cur_prio = effective_priority(L, tg);
}

/* The (link, tg) that #5#/#1# act on: the standing selection, unless a different
 * TG talked in the last 30 s (you lock/mute "what I'm hearing now"). */
static void active_target(engine_t *e, int *link, uint32_t *tg)
{
    /* A deliberately selected / held (lingering) selection wins: the operator chose
     * it, so #5#/#1# operate on THAT, not on stale last-heard traffic on another
     * link (else e.g. selecting TG60 then pressing #5# would lock a just-heard
     * AllStar QSO instead). Only when nothing is held (parked / passive monitoring)
     * do we fall back to the last-active talker so "lock what you're hearing" works. */
    if (e->cur_tg != 0 && (e->sel_locked || e->sel_linger_until != 0)) {
        *link = e->cur_link; *tg = e->cur_tg;
    } else if (e->last_active_link >= 0 && e->last_active_tg != 0 &&
               mono_ms() - e->last_active_ms < 30000) {
        *link = e->last_active_link; *tg = e->last_active_tg;
    } else {
        *link = e->cur_link; *tg = e->cur_tg;
    }
}

static int link_by_name(engine_t *e, const char *name)
{
    for (int i = 0; i < e->n_links; i++)
        if (e->links[i].name && !strcmp(e->links[i].name, name)) return i;
    return -1;
}

/* Persist #5#/#1# state to <state_dir>/mutelock (keyed by link NAME, one directive
 * per line) so it survives a restart. Atomic replace. */
static void mutelock_persist(engine_t *e)
{
    if (!e->cfg || !e->cfg->reflector[0].state_dir[0]) return;
    char path[300], tmp[320];
    util_state_path(e->cfg->reflector[0].state_dir, "mutelock", path, sizeof path);
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "w");
    if (!f) { log_warn("mutelock: cannot write %s", tmp); return; }
    if (e->hard_locked) {
        engine_link_t *L = link_at(e, e->cur_link);
        if (L && L->name) fprintf(f, "lock %s %u\n", L->name, e->cur_tg);
    }
    for (int i = 0; i < e->n_muted; i++) {
        engine_link_t *L = link_at(e, e->muted[i].link);
        if (L && L->name) fprintf(f, "mute %s %u\n", L->name, e->muted[i].tg);
    }
    int ok = (fclose(f) == 0);
    if (ok && rename(tmp, path) == 0) log_debug("mutelock: persisted %s", path);
    else { log_warn("mutelock: persist failed"); remove(tmp); }
}

static void mutelock_load(engine_t *e)
{
    if (!e->cfg || !e->cfg->reflector[0].state_dir[0]) return;
    char path[300];
    util_state_path(e->cfg->reflector[0].state_dir, "mutelock", path, sizeof path);
    FILE *f = fopen(path, "r");
    if (!f) return;
    char line[200], kind[16], name[96]; unsigned tg;
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, "%15s %95s %u", kind, name, &tg) != 3) continue;
        int li = link_by_name(e, name);
        if (li < 0) continue;
        if (!strcmp(kind, "mute")) {
            if (e->n_muted < ENGINE_MUTE_MAX && !is_muted(e, li, tg)) {
                e->muted[e->n_muted].link = li; e->muted[e->n_muted].tg = tg; e->n_muted++;
            }
        } else if (!strcmp(kind, "lock")) {
            select_link_tg(e, li, tg);
            e->hard_locked = true;
            e->sel_locked  = true;
            e->sel_linger_until = 0;
            engine_link_t *L = link_at(e, li);
            if (L && L->type == SLOT_SVXLINK && L->refl) reflector_add_monitor(L->refl, tg);
        }
    }
    fclose(f);
    if (e->hard_locked || e->n_muted)
        log_info("mutelock: restored %s%d muted TG(s)",
                 e->hard_locked ? "hard lock + " : "", e->n_muted);
}

/* #5#: toggle the exclusive hard lock on the current/last-active TG. */
static void lock_hard_toggle(engine_t *e)
{
    char text[64];
    if (e->hard_locked) {
        e->hard_locked = false;
        e->sel_locked  = false;
        /* restore the configured monitor set narrowed at lock time */
        { engine_link_t *L = link_at(e, e->cur_link);
          if (L && L->type == SLOT_SVXLINK && L->refl) reflector_monitor_restore(L->refl); }
        linger_arm(e);                          /* dynamic again (reverts on idle) */
        log_info("dtmf: hard-unlock TG %u", e->cur_tg);
        snprintf(text, sizeof text, "exclusive unlock %u", e->cur_tg);
        announce_text(e, text);
        mutelock_persist(e);
        emit_ev(e, EV_LOCK, e->cur_link, e->cur_tg, 0, false, 0.0, "hard");
        return;
    }
    int link; uint32_t tg; active_target(e, &link, &tg);
    if (tg == 0) { announce_text(e, "?"); return; }   /* nothing to lock (park/idle) */
    select_link_tg(e, link, tg);
    e->hard_locked = true;
    e->sel_locked  = true;
    e->sel_linger_until = 0;
    reset_follow_state(e);
    /* Exclusive: monitor ONLY the locked TG so no other TG on this link streams
     * (add_monitor alone left every configured TG live -> other TGs still played,
     * which read on-air as "it switched TG"). Restored on hard-unlock. */
    { engine_link_t *L = link_at(e, link);
      if (L && L->type == SLOT_SVXLINK && L->refl) reflector_monitor_hold(L->refl, tg); }
    log_info("dtmf: hard-lock %s %u (exclusive)", net_name_of(e, link), tg);
    snprintf(text, sizeof text, "exclusive lock %u", tg);
    announce_text(e, text);
    mutelock_persist(e);
    emit_ev(e, EV_LOCK, link, tg, 0, true, 0.0, "hard");
}

/* #1#: toggle mute (no auto-follow, no audio) on the current/last-active TG. */
static void mute_toggle(engine_t *e)
{
    char text[64];
    int link; uint32_t tg; active_target(e, &link, &tg);
    if (tg == 0) { announce_text(e, "?"); return; }
    bool on = !is_muted(e, link, tg);
    if (!on) {
        for (int i = 0; i < e->n_muted; i++)
            if (e->muted[i].link == link && e->muted[i].tg == tg) {
                e->muted[i] = e->muted[--e->n_muted]; break;
            }
        log_info("dtmf: unmute %s %u", net_name_of(e, link), tg);
        snprintf(text, sizeof text, "UNMUTE %u", tg);
    } else if (e->n_muted < ENGINE_MUTE_MAX) {
        e->muted[e->n_muted].link = link; e->muted[e->n_muted].tg = tg; e->n_muted++;
        log_info("dtmf: mute %s %u", net_name_of(e, link), tg);
        snprintf(text, sizeof text, "MUTE %u", tg);
    } else {
        announce_text(e, "?");                  /* mute table full */
        return;
    }
    announce_text(e, text);
    mutelock_persist(e);
    emit_ev(e, EV_LOCK, link, tg, 0, on, 0.0, "mute");      /* for the dashboard, as from its own button */
}

/* Inactivity revert fired: go back to the current link's home TG. */
static void net_revert(engine_t *e)
{
    if (e->hard_locked) return;        /* #5# hard lock never reverts */
    uint32_t home = net_default_tg(e);
    engine_link_t *L = link_at(e, e->cur_link);
    if (L) {
        if (L->type == SLOT_BRANDMEISTER) brandmeister_select(L->bm, home, 0);
        else if (L->type == SLOT_ALLSTAR) allstar_select(L->allstar, home);
        else if (L->type == SLOT_DSTAR)   dstar_select(L->dstar, home);
        else if (L->type == SLOT_ECHOLINK) echolink_select(L->echolink, home);
        else if (L->type == SLOT_FUSION)   ysf_select(L->ysf, home);
        else                              reflector_select_tg(L->refl, home);
    }
    e->cur_tg = home;
    e->cur_prio = effective_priority(L, home);   /* home is usually un-prioritised (0) */
    e->sel_linger_until = 0;
    /* Announce the revert only if the departing selection was itself spoken — so
     * a kerchunk we never ID'd (under announce_min_sec) stays silent both ways.
     * Skip "none" (home 0, e.g. allstar node 0) either way. */
    if (home != 0 && e->sel_announced)
        announce_selection(e, L, home);
    reset_follow_state(e);
    emit_ev(e, EV_REVERT, e->cur_link, home, 0, false, 0.0, NULL);
    log_info("engine: TG selection idle — reverted to home TG %u", home);
}

/* Override the boot home selection from config (default_call = <slot> <tg>):
 * make `link` the home (the idle-revert target) at TG/node `tg` and select it
 * now, so the hotspot boots onto the operator's chosen network + talkgroup. */
void engine_set_home(engine_t *e, int link, uint32_t tg)
{
    engine_link_t *L = link_at(e, link);
    if (!L) return;
    L->default_tg = tg;               /* revert target for this link */
    e->cur_link   = link;
    e->cur_tg     = tg;
    e->cur_prio   = effective_priority(L, tg);
    if      (L->type == SLOT_BRANDMEISTER && L->bm)    brandmeister_select(L->bm, tg, 0);
    else if (L->type == SLOT_ALLSTAR && L->allstar)    allstar_select(L->allstar, tg);
    else if (L->type == SLOT_DSTAR && L->dstar)        dstar_select(L->dstar, tg);
    else if (L->type == SLOT_ECHOLINK && L->echolink)  echolink_select(L->echolink, tg);
    else if (L->type == SLOT_FUSION && L->ysf)         ysf_select(L->ysf, tg);
    else if (L->refl)                                  reflector_select_tg(L->refl, tg);
    emit_ev(e, EV_SELECT, link, tg, 0, false, 0.0, "boot");
    log_info("engine: boot home = %s tg/node %u (default_call)", L->name, tg);
}

/* Inbound private-call control (BrandMeister): a DMR private call arrives over
 * the existing BM connection (no inbound IAX2 — an AllStar hotspot is
 * outbound-only). There is no explicit "answer"; the operator just transmits.
 * Hang up returns to the default group TG. */
static void net_incoming_answer(engine_t *e, int link)
{
    (void)e; (void)link;   /* BrandMeister private: transmitting back is the answer */
}
static void net_incoming_hangup(engine_t *e, int link)
{
    engine_link_t *L = link_at(e, link);
    if (L && L->type == SLOT_BRANDMEISTER && L->bm)
        brandmeister_select(L->bm, L->default_tg, 0);
}

/* One frame of the local over to the network. */
static void forward(engine_t *e, const uint8_t *opus, int len)
{
    if (net_send_audio(e, opus, len) != 0) {
        e->fwd_refused |= !e->fwd_first;
        return;
    }
    e->local_fwd = true;
    if (!e->fwd_first) e->fwd_first = mono_ms();
}

/* Forward everything buffered during entry to the network (lenient policy). */
static void capture_flush(engine_t *e)
{
    if (!e->capbuf) return;
    uint8_t f[AH_MAX_OPUS];
    ssize_t n;
    while ((n = frame_ring_pop(e->capbuf, f, sizeof f)) >= 0)
        forward(e, f, (int)n);
}

/* End an in-progress capture that did NOT resolve to a command. */
static void capture_end_noncmd(engine_t *e, bool flush)
{
    if (flush) capture_flush(e);
    else       capture_drop(e);
    e->capturing = false;
    command_reset(&e->cmd);
}

/* ---- local parrot (#2# toggle echo) --------------------------------------- */

static void parrot_clear(engine_t *e)
{
    if (!e->parrot_buf) return;
    uint8_t scratch[AH_MAX_OPUS];
    while (frame_ring_pop(e->parrot_buf, scratch, sizeof scratch) >= 0) { /* drain */ }
}

/* The internal parrot armed or disarmed: #2# (and any other code for it) and the Radio page (engine_parrot_arm)
 * alike, and nothing else. Whoever has the dashboard open is told. */
static void parrot_set(engine_t *e, bool on)
{
    bool switched = e->parrot_on && !e->parrot_next;    /* the receiver was set for the parrot */
    e->parrot_on = on;
    e->parrot_next = false;
    parrot_clear(e);              /* start fresh whichever way we toggled */
    if (on || switched)
        radio_set_normalize(e->mgr, e->radio, !e->parrot_on);   /* the echo goes on the air: as it came in */
    log_info("parrot: echo %s", e->parrot_on ? "ON" : "OFF");
    emit_ev(e, EV_PARROT, -1, 0, 0, on, 0.0, NULL);
}

/* Start replaying the recorded over locally (PTT keyed, nothing to the net). */
static void parrot_start(engine_t *e)
{
    if (e->state != ENG_IDLE || apart(e) || !e->parrot_buf || frame_ring_count(e->parrot_buf) == 0)
        return;
    radio_ptt(e->mgr, e->radio, true);     /* carrier up; tx_delay via radio.c */
    e->state = ENG_PARROT;
    ct_tx_sync(e);                         /* with the tone the over came in with */
    radio_set_net_level(e->mgr, e->radio, false);   /* the echo goes on the air as it came in */
    e->parrot_level_off = true;
    log_info("parrot: replaying %zu frames", frame_ring_count(e->parrot_buf));
}

/* The echo has played (or was cut short): the links have their one level again, from a fresh start. */
static void parrot_level_back(engine_t *e)
{
    if (!e->parrot_level_off) return;
    radio_set_net_level(e->mgr, e->radio, true);
    e->parrot_level_off = false;
}

/* Pace recorded frames into the TX ring; unkey once everything has drained. */
static void parrot_pace(engine_t *e)
{
    uint8_t f[AH_MAX_OPUS];
    while (radio_tx_pending(e->mgr, e->radio) < PARROT_HIWATER) {
        ssize_t n = frame_ring_pop(e->parrot_buf, f, sizeof f);
        if (n < 0) break;                  /* nothing left to queue */
        radio_push_tx_audio(e->mgr, e->radio, f, (int)n);
    }
    if (frame_ring_count(e->parrot_buf) == 0 && radio_tx_pending(e->mgr, e->radio) == 0) {
        radio_ptt(e->mgr, e->radio, false);   /* drained -> unkey (tx_tail) */
        e->state = e->cos_open ? ENG_RX : ENG_IDLE;
        parrot_level_back(e);
        log_debug("parrot: done");
    }
}

/* ---- announcements (CW over RF, ST_ANNOUNCE) ------------------------------ */

/* Start the queued clip if the channel is free (idle, not already keyed). */
/* Push a rendered clip onto the announce FIFO (takes ownership of pcm). */
static void ann_enqueue(engine_t *e, int16_t *pcm, int n)
{
    if (!pcm || n <= 0) { free(pcm); return; }
    if (e->ann_q_count >= ANN_Q) {        /* full: drop the oldest to make room */
        free(e->ann_q[e->ann_q_head].pcm);
        e->ann_q_head = (e->ann_q_head + 1) % ANN_Q;
        e->ann_q_count--;
        log_warn("announce: queue full — dropped oldest clip");
    }
    int t = (e->ann_q_head + e->ann_q_count) % ANN_Q;
    e->ann_q[t].pcm = pcm;
    e->ann_q[t].n   = n;
    e->ann_q_count++;
}

/* Discard any queued announce clips (e.g. pending ring tones on answer). */
static void ann_clear(engine_t *e)
{
    while (e->ann_q_count > 0) {
        free(e->ann_q[e->ann_q_head].pcm);
        e->ann_q[e->ann_q_head].pcm = NULL;
        e->ann_q_head = (e->ann_q_head + 1) % ANN_Q;
        e->ann_q_count--;
    }
}

/* Queue one ring tone (a copy; the announce queue frees it after playing). */
static void enqueue_ring(engine_t *e)
{
    if (!e->ring_pcm || e->ring_n <= 0) return;
    int16_t *copy = malloc(sizeof(int16_t) * (size_t)e->ring_n);
    if (!copy) return;
    memcpy(copy, e->ring_pcm, sizeof(int16_t) * (size_t)e->ring_n);
    ann_enqueue(e, copy, e->ring_n);
}

static void announce_start_pending(engine_t *e)
{
    if (e->state != ENG_IDLE || e->ann_q_count == 0 || apart(e))
        return;

    /* Dequeue the head clip (take ownership). */
    int16_t *clip   = e->ann_q[e->ann_q_head].pcm;
    int      clip_n = e->ann_q[e->ann_q_head].n;
    e->ann_q[e->ann_q_head].pcm = NULL;
    e->ann_q_head = (e->ann_q_head + 1) % ANN_Q;
    e->ann_q_count--;

    /* Prepend lead silence so the RF + the listener's squelch are fully up
     * before the speech (otherwise the first word is clipped). This is on top
     * of the carrier-up tx_delay. Applied here (not cached) so it's tunable. */
    int lead = (e->cfg ? e->cfg->audio.announce_lead_ms : 0) * 16;   /* samples @16 kHz */
    if (lead < 0) lead = 0;
    int16_t *play   = clip;
    int      play_n = clip_n;
    int16_t *leaded = NULL;
    if (lead > 0) {
        leaded = malloc((size_t)(lead + clip_n) * sizeof *leaded);
        if (leaded) {
            memset(leaded, 0, (size_t)lead * sizeof *leaded);
            memcpy(leaded + lead, clip, (size_t)clip_n * sizeof *leaded);
            play = leaded;
            play_n = lead + clip_n;
        }
    }

    radio_ptt(e->mgr, e->radio, true);     /* carrier up; tx_delay via radio.c */
    if (radio_announce_play(e->mgr, e->radio, play, play_n) == 0) {
        e->state = ENG_ANNOUNCE;
        e->ct_tx_keep = false;             /* no talkgroup is on the air: the announcements' own tone */
        ct_tx_sync(e);
        log_debug("engine: -> ANNOUNCE (%d samples, %d ms lead, %d queued)",
                  play_n, lead / 16, e->ann_q_count);
    } else {
        radio_ptt(e->mgr, e->radio, false);
    }
    free(leaded);
    free(clip);
}

/* Queue an announcement of `text`. In voice mode it is rendered asynchronously
 * by the worker (the clip arrives later via engine_on_announce_clip); in CW
 * mode it is rendered inline (fast) and queued. Plays now if idle, else when
 * the channel frees. */
static void announce_text(engine_t *e, const char *text)
{
    /* Default ALL announcements to mix-under-a-live-over: when an over is playing
     * the ID/status ducks under it (announce_mix_pct) instead of waiting for
     * silence (so it's never delayed/missed); when idle it plays full volume.
     * Keeps every network's announces aligned. */
    announce_text_tagged(e, text, ANN_TAG_MIX);
}

/* As announce_text, but `tag` (ANN_TAG_*) routes the finished voice clip in
 * engine_on_announce_clip (e.g. ANN_TAG_MIX mixes it under a live feed). The tag
 * only applies to voice mode; CW falls back to the normal full-volume path. */
static void announce_text_tagged(engine_t *e, const char *text, int tag)
{
    /* "?" is the CW "say again"/error prosign; spoken it is meaningless, so
     * voice the error in words instead. */
    const char *say = strcmp(text, "?") == 0 ? "invalid command" : text;
    /* A leading '~' marks a verbatim natural-language prompt (see speakify):
     * keep it for the voice worker, strip it for the log and the CW renderer. */
    const char *shown = say[0] == '~' ? say + 1 : say;
    if (!spoken(e)) {                 /* [ctcss] announce = off: none, in a voice or in Morse */
        log_debug("announce: \"%s\" is not spoken: announcements are off", shown);
        return;
    }
    emit_ev(e, EV_ANNOUNCE, e->cur_link, e->cur_tg, 0, false, 0.0, shown);

    if (e->aw && e->cfg && e->cfg->audio.announce_mode == ANNOUNCE_VOICE) {
        log_info("announce: \"%s\" (voice)", shown);
        ann_worker_submit(e->aw, e->radio, say, tag);   /* async -> engine_on_announce_clip */
        return;
    }
    int n = announce_cw_samples(shown, ANNOUNCE_WPM);
    if (n <= 0)
        return;
    int16_t *pcm = malloc((size_t)n * sizeof *pcm);
    if (!pcm)
        return;
    announce_render_cw(shown, ANNOUNCE_WPM, ANNOUNCE_TONE_HZ, ANNOUNCE_AMP, pcm, n);
    log_info("announce: \"%s\" (cw, ~%d ms)", shown, n / 16);
    ann_enqueue(e, pcm, n);
    announce_start_pending(e);
}

void engine_on_announce_clip(engine_t *e, int16_t *pcm, int n, int tag)
{
    if (!e || !pcm || n <= 0 || !spoken(e)) { free(pcm); return; }      /* switched off while it was rendered */
    log_info("announce: voice clip ready (~%d ms)", n / 16);
    /* TG follow-ID: mix it UNDER the live feed (radio_announce_mix copies it).
     * Only while an over is actually playing on the radio — if the feed already
     * ended (e.g. a slow first-time synth), fall through to the normal full-
     * volume idle path so the ID isn't lost. */
    if (tag == ANN_TAG_MIX && e->state == ENG_TX && e->cfg &&
        radio_announce_mix(e->mgr, e->radio, pcm, n, e->cfg->audio.announce_mix_pct) == 0) {
        free(pcm);
        return;
    }
    ann_enqueue(e, pcm, n);        /* takes ownership of the worker's buffer */
    announce_start_pending(e);
}

/* Copy keeping [A-Z0-9 / -]; map everything else to a space so CW renders
 * cleanly (e.g. "SA868S_V1.3" -> "SA868S V1 3"). */
static void cw_sanitize(char *dst, size_t cap, const char *src)
{
    size_t j = 0;
    for (size_t i = 0; src && src[i] && j + 1 < cap; i++) {
        char c = (char)toupper((unsigned char)src[i]);
        dst[j++] = (isalnum((unsigned char)c) || c == '/' || c == '-') ? c : ' ';
    }
    dst[j] = '\0';
}

static const char *node_call(engine_t *e)
{
    return (e->cfg && e->cfg->node.callsign[0]) ? e->cfg->node.callsign : "HOTSPOT";
}

/* ---- #09# input auto-tune --------------------------------------------------
 * Prompt the operator to key up and speak; measure the RX peak; pick the
 * WM8960 capture gain that puts that peak near TUNE_TARGET_PEAK; apply it,
 * persist it, and announce the result. Re-running refines (the new gain is
 * the next run's starting point), which absorbs the dB-vs-percent nonlinearity.
 */
static bool tune_persist(engine_t *e, int pct)
{
    if (!e->cfg || !e->cfg->reflector[0].state_dir[0])
        return true;                 /* nor is there anything to be read at a start */
    char path[300], tmp[320];
    util_state_path(e->cfg->reflector[0].state_dir, "capture_pct", path, sizeof path);
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "w");
    if (!f) {
        log_warn("tune: could not open %s for write", tmp);
        return false;
    }
    int ok = fprintf(f, "%d\n", pct) > 0;
    if (fclose(f) != 0)
        ok = 0;
    if (ok && rename(tmp, path) == 0) {       /* atomic replace */
        log_info("tune: persisted capture_pct=%d to %s", pct, path);
    } else {
        log_warn("tune: failed to persist capture_pct to %s", path);
        remove(tmp);
        ok = 0;
    }
    return ok;
}

static void tune_finish(engine_t *e)
{
    radio_meter_enable(e->mgr, e->radio, false);
    int peak = radio_meter_peak(e->mgr, e->radio);
    e->tune = TUNE_OFF;

    if (peak < TUNE_MIN_PEAK) {
        log_info("tune: input too low (peak=%d) — capture gain unchanged", peak);
        announce_text(e, "TUNE LOW");
        return;
    }
    int cur = e->cur_capture_pct > 0 ? e->cur_capture_pct : 19;
    long want = (long)cur * TUNE_TARGET_PEAK / (peak > 0 ? peak : 1);
    int neu = (int)want;
    if (neu < TUNE_PCT_MIN) neu = TUNE_PCT_MIN;
    if (neu > TUNE_PCT_MAX) neu = TUNE_PCT_MAX;

    char text[48];
    if (radio_set_capture_gain(e->mgr, neu) == 0) {
        e->cur_capture_pct = neu;
        tune_persist(e, neu);
        int pkpct = peak * 100 / 32767;
        log_info("tune: peak=%d (%d%%FS) capture %d%% -> %d%%", peak, pkpct, cur, neu);
        snprintf(text, sizeof text, "RX %d GAIN %d", pkpct, neu);
        announce_text(e, text);
    } else {
        log_warn("tune: could not set capture gain");
        announce_text(e, "?");
    }
}

static void tune_begin(engine_t *e)
{
    if (e->tune != TUNE_OFF || e->cal)
        return;                      /* already tuning, or the Radio page is */
    e->tune = TUNE_PROMPT;
    e->tune_prompt_played = !spoken(e);     /* with announcements off there is no prompt to wait for */
    e->tune_deadline = mono_ms() + 15000;   /* safety: don't get stuck if the prompt never plays */
    log_info("tune: started — prompting operator");
    announce_text(e, "~tune armed, key up and speak normally");   /* plays when the channel is free */
}

static const char *feature_action(engine_t *e, const char *code)
{
    if (!e->dcfg) return NULL;
    for (int i = 0; i < e->dcfg->n_codes; i++)
        if (strcmp(e->dcfg->codes[i].code, code) == 0)
            return e->dcfg->codes[i].action;
    return NULL;
}

/* ---- the monitor list (#00#, and the button on the dashboard) ------------------------------
 * What every link is set to monitor, whichever is selected: the links this program has (set up,
 * switched on and started), each with the list of its own section of the configuration. A number
 * means something on one network only, so none is said without it. Nothing is selected, asked of
 * a network or made up: no alias, no home, and no talkgroup for a mode that has none. */
#define MON_LIST   64     /* of one link: as many as the backends take from a list              */
#define MON_TEXTS   4     /* announcements for one request: half of what the queue holds (ANN_Q) */
#define MON_TEXT  180     /* one of them, with its end                                          */
#define MON_NAME   23     /* of a link's own name: then every link fits with one of its numbers */

static int monitored(const config_t *c, const engine_link_t *L, uint32_t out[MON_LIST])
{
    const char *list;
    switch (L->type) {
    case SLOT_SVXLINK:      list = c->reflector[L->index].monitor_tgs; break;
    case SLOT_BRANDMEISTER: list = c->brandmeister.monitor_tgs;        break;
    case SLOT_DSTAR:        list = c->dstar[L->index].monitor_tgs;     break;
    case SLOT_FUSION:       list = c->ysf[L->index].monitor_tgs;       break;
    case SLOT_ALLSTAR:      out[0] = c->allstar.default_node; return out[0] != 0;   /* the node it keeps to */
    default:                return 0;
    }
    uint32_t ids[MON_LIST];
    int k = tg_parse_list(list, ids, MON_LIST), n = 0;
    for (int i = 0; i < k; i++) {
        bool skip = (ids[i] == 0 && L->type != SLOT_FUSION) ||          /* 0: none; a room of Fusion */
                    (L->type == SLOT_DSTAR && ids[i] > DSTAR_MODULE_COUNT);
        for (int j = 0; j < n && !skip; j++) skip = out[j] == ids[i];
        if (!skip) out[n++] = ids[i];
    }
    return n;
}

static const char *monitor_name(const engine_link_t *L)
{
    return (L->type == SLOT_SVXLINK || L->type == SLOT_FUSION) && L->label ? L->label : "";
}

/* "SVX Belgium TG", "BM TG", "ASL", "DSTAR": as the other announcements call the link. With the number
 * that it has in the configuration and on the pages when another link here would be called the same. */
static void monitor_head(const engine_t *e, const engine_link_t *L, char *out, size_t cap)
{
    const char *kind = L->type == SLOT_SVXLINK ? "SVX" : L->type == SLOT_BRANDMEISTER ? "BM" :
                       L->type == SLOT_ALLSTAR ? "ASL" : L->type == SLOT_DSTAR ? "DSTAR" : "FUSION";
    const char *name = monitor_name(L);
    bool twin = false;
    for (int i = 0; i < e->n_links; i++)
        if (&e->links[i] != L && e->links[i].type == L->type && !strcasecmp(monitor_name(&e->links[i]), name)) twin = true;
    size_t len = strlen(name);
    while (len > MON_NAME || (len && ((unsigned char)name[len] & 0xC0) == 0x80)) len--;     /* never half a character */
    size_t o = (size_t)snprintf(out, cap, "%s%s%.*s", kind, len ? " " : "", (int)len, name);
    if (twin) o += (size_t)snprintf(out + o, cap - o, " %d", L->index + 1);
    if (L->type == SLOT_SVXLINK || L->type == SLOT_BRANDMEISTER) snprintf(out + o, cap - o, " TG");
}

/* All of it in texts, with `most` entries of a link at most and the others counted: how many texts that takes;
 * MON_TEXTS + 1 when it does not fit. A list that goes on in the next text says there again whose it is. */
static int monitor_texts(const engine_t *e, int most, char text[MON_TEXTS][MON_TEXT])
{
    int t = -1;
    size_t o = 0;
    for (int i = 0; e->cfg && i < e->n_links; i++) {
        const engine_link_t *L = &e->links[i];
        uint32_t list[MON_LIST];
        char head[64], item[40];
        int n = monitored(e->cfg, L, list), shown = n < most ? n : most;
        bool named = false;
        if (n) monitor_head(e, L, head, sizeof head);
        for (int k = 0; k < shown; k++) {
            size_t w = L->type == SLOT_DSTAR                  ? (size_t)snprintf(item, sizeof item, " %c", dstar_module_letter(list[k])) :
                       L->type == SLOT_FUSION && list[k] == 0 ? (size_t)snprintf(item, sizeof item, " WORLD") :
                                                                (size_t)snprintf(item, sizeof item, " %u", list[k]);
            if (k == shown - 1 && n > shown) w += (size_t)snprintf(item + w, sizeof item - w, " and %d more", n - shown);
            if (t < 0 || o + (named ? 0 : 1 + strlen(head)) + w >= MON_TEXT) {
                if (++t == MON_TEXTS) return t + 1;
                o = (size_t)snprintf(text[t], MON_TEXT, "MON");
                named = false;
            }
            o += (size_t)snprintf(text[t] + o, MON_TEXT - o, "%s%s%s", named ? "" : " ", named ? "" : head, item);
            named = true;
        }
    }
    return t + 1;
}

static void announce_monitor_list(engine_t *e)
{
    char text[MON_TEXTS][MON_TEXT];
    const bool voice = e->aw && e->cfg && e->cfg->audio.announce_mode == ANNOUNCE_VOICE;
    const int room = voice ? MON_TEXTS : MON_TEXTS / 2;     /* in Morse a text is minutes on the air; more only when the links need them */
    int most = MON_LIST, n;
    while ((n = monitor_texts(e, most, text)) > room && most > 1) most--;           /* the long ones give way */
    if (n == 0) announce_text(e, "MON NONE");
    for (int i = 0; i < n && i < MON_TEXTS; i++) announce_text(e, text[i]);
}

static void announce_feature(engine_t *e, const char *act)
{
    char text[180];
    if (!strcmp(act, "manual_id")) {
        snprintf(text, sizeof text, "DE %s TG %u", node_call(e), e->cur_tg);
        announce_text(e, text);
    } else if (!strcmp(act, "speak_ip")) {
        char ip[48];
        if (util_primary_ipv4(ip, sizeof ip) == 0) {
            for (char *p = ip; *p; p++) if (*p == '.') *p = ' ';   /* octets -> words */
            snprintf(text, sizeof text, "IP %s", ip);
        } else {
            snprintf(text, sizeof text, "NO IP");
        }
        announce_text(e, text);
    } else if (!strcmp(act, "announce_version")) {
        const radio_state_t *st = radio_mgr_state(e->mgr, e->radio);
        char fw[80];
        cw_sanitize(fw, sizeof fw, (st && st->firmware[0]) ? st->firmware : "UNKNOWN");
        snprintf(text, sizeof text, "VER %s", fw);
        announce_text(e, text);
    } else if (!strcmp(act, "announce_monitor_list")) {
        announce_monitor_list(e);
    } else if (!strcmp(act, "tune_input")) {
        tune_begin(e);
    } else if (!strcmp(act, "lock_hard")) {
        lock_hard_toggle(e);          /* #5# exclusive lock on current/last-active TG */
    } else if (!strcmp(act, "mute")) {
        mute_toggle(e);               /* #1# mute (no auto-follow, no audio) current/last-active TG */
    } else if (!strcmp(act, "parrot")) {
        parrot_set(e, !e->parrot_on);
        announce_text(e, e->parrot_on ? "~parrot on, your over plays back when you unkey"
                                      : "~parrot off");
    } else {
        log_info("dtmf: feature '%s' not yet implemented", act);
        announce_text(e, "?");
    }
}

static void dispatch(engine_t *e, const command_action_t *a)
{
    char text[64];   /* fits a 31-char callsign + " TG " + 32-bit TG + state */
    e->el_defer_link = -1;   /* any new command cancels a pending deferred EchoLink connect */
    e->used_ms = mono_ms();
    switch (a->type) {
    case CMD_SELECT_TG: {
        /* Resolve the DTMF slot to a configured link ([slots] map). */
        int li = (a->slot >= 0 && a->slot <= 9) ? e->slot_link[a->slot] : -1;
        engine_link_t *L = link_at(e, li);
        if (!L) {                     /* unmapped slot or backend not available */
            log_info("dtmf: slot %d unconfigured (tg %u)", a->slot, a->tg);
            announce_text(e, "?");
            break;
        }
        if (L->type == SLOT_BRANDMEISTER) {
            log_info("dtmf: BrandMeister %s %u", a->priv ? "private" : "TG", a->tg);
            brandmeister_select(L->bm, a->tg, a->priv);
            /* "BM PC <id>" -> "brandmeister private call ..."; "BM TG <n>" -> "..." */
            snprintf(text, sizeof text, "%s %u", a->priv ? "BM PC" : "BM TG", a->tg);
        } else if (L->type == SLOT_ALLSTAR) {
            log_info("dtmf: AllStar node %u", a->tg);
            allstar_select(L->allstar, a->tg);
            snprintf(text, sizeof text, "ASL %u", a->tg);   /* "allstar <node>" */
        } else if (L->type == SLOT_DSTAR) {
            char mod = dstar_module_letter(a->tg);
            log_info("dtmf: D-STAR module %c (tg %u)", mod, a->tg);
            dstar_select(L->dstar, a->tg);                  /* relinks if changed */
            snprintf(text, sizeof text, "DSTAR %c", mod);
        } else if (L->type == SLOT_ECHOLINK) {
            /* a node number, said as one (the aliases of the links, a code for a callsign, are retired) */
            log_info("dtmf: EchoLink %u", a->tg);
            /* defer the connect until the announce plays fully (engine_tick) */
            e->el_defer_link = li; e->el_defer_key = a->tg; e->el_defer_call[0] = '\0';
            e->el_defer_playing = false; e->el_defer_until = mono_ms() + 8000;
            snprintf(text, sizeof text, "ECHOLINK %u", a->tg);
        } else if (L->type == SLOT_FUSION) {
            log_info("dtmf: Fusion DG-ID %u", a->tg);
            ysf_select(L->ysf, a->tg);
            snprintf(text, sizeof text, "FUSION %u", a->tg);
        } else {   /* SLOT_SVXLINK */
            log_info("dtmf: select TG %u on %s", a->tg, L->name);
            reflector_select_tg(L->refl, a->tg);
            if (L->label && L->label[0])   /* "svxlink uk talk group <tg>" */
                snprintf(text, sizeof text, "SVX %s TG %u", L->label, a->tg);
            else
                snprintf(text, sizeof text, "SVX TG %u", a->tg);
        }
        if (e->hard_locked) { e->hard_locked = false; mutelock_persist(e); }  /* deliberate select escapes the lock */
        e->el_call[0] = '\0';
        e->cur_link = li;
        e->cur_tg = a->tg;
        e->cur_prio = effective_priority(L, a->tg);
        e->sel_locked = false;        /* a fresh selection starts unlocked (dynamic) */
        linger_arm(e);
        announce_text_tagged(e, text, ANN_TAG_MIX);   /* duck under a live over, not wait */
        e->follow_pending = false;    /* a manual select cancels any pending auto-follow ID */
        e->sel_announced  = true;     /* spoken now -> its idle-revert is announced too      */
        emit_ev(e, EV_SELECT, e->cur_link, e->cur_tg, 0, e->sel_locked, 0.0, e->cmd_source);
        break;
    }
    case CMD_PARK: {
        log_info("dtmf: park (TG 0)");
        engine_link_t *L0 = link_at(e, 0);    /* park on the home svxlink link */
        if (L0 && L0->type == SLOT_SVXLINK) reflector_select_tg(L0->refl, 0);
        if (e->hard_locked) { e->hard_locked = false; mutelock_persist(e); }
        e->el_call[0] = '\0';
        e->cur_link = 0;
        e->cur_tg = 0;
        e->cur_prio = 0;
        e->sel_locked = false;
        e->sel_linger_until = 0;      /* parked = home, no revert */
        reset_follow_state(e);        /* cancel any pending follow-ID for the parked-away link */
        announce_text(e, "PARK");
        emit_ev(e, EV_SELECT, 0, 0, 0, false, 0.0, e->cmd_source);
        break;
    }
    case CMD_STATUS:
        log_info("dtmf: status request");
        snprintf(text, sizeof text, "%s TG %u %s", node_call(e), e->cur_tg,
                 net_connected(e) ? "C" : "NC");
        announce_text(e, text);
        break;
    case CMD_LOCK:
        if (e->cur_tg == 0) {
            log_info("dtmf: lock ignored (parked)");
            announce_text(e, "?");
        } else {
            e->sel_locked = !e->sel_locked;   /* toggle lock <-> unlock */
            if (e->sel_locked) {
                e->sel_linger_until = 0;      /* locked: no inactivity revert */
                {   /* svxlink: permanently monitor the locked TG */
                    engine_link_t *L = link_at(e, e->cur_link);
                    if (L && L->type == SLOT_SVXLINK)
                        reflector_add_monitor(L->refl, e->cur_tg);
                }
                log_info("dtmf: lock TG %u", e->cur_tg);
                snprintf(text, sizeof text, "LOCK %u", e->cur_tg);
            } else {
                if (e->hard_locked) {         /* soft-unlock also drops a #5# hard lock */
                    e->hard_locked = false;
                    { engine_link_t *L = link_at(e, e->cur_link);
                      if (L && L->type == SLOT_SVXLINK && L->refl) reflector_monitor_restore(L->refl); }
                    mutelock_persist(e);
                }
                linger_arm(e);                /* unlocked: dynamic again (reverts on idle) */
                log_info("dtmf: unlock TG %u", e->cur_tg);
                snprintf(text, sizeof text, "UNLOCK %u", e->cur_tg);
            }
            announce_text(e, text);
            emit_ev(e, EV_LOCK, e->cur_link, e->cur_tg, 0, e->sel_locked, 0.0, "soft");
        }
        break;
    case CMD_FEATURE: {
        const char *act = feature_action(e, a->code);
        if (act) {
            log_info("dtmf: feature #%s# -> %s", a->code, act);
            announce_feature(e, act);
        } else {
            log_info("dtmf: feature #%s# (unmapped)", a->code);
            announce_text(e, "?");
        }
        break;
    }
    case CMD_INVALID:
        log_info("dtmf: invalid command");
        announce_text(e, "?");
        break;
    case CMD_NONE:
        break;
    }
}

void engine_set_retune(engine_t *e, bool on) { e->retune = on; e->used_ms = mono_ms(); }

void engine_set_cal(engine_t *e, bool on) { e->cal = on; e->used_ms = mono_ms(); }

void engine_radio_set(engine_t *e) { e->used_ms = mono_ms(); }

bool engine_quiet(const engine_t *e) { return engine_uses(e) == 0; }

unsigned engine_uses(const engine_t *e)
{
    unsigned u = 0;
    if (e->retune)
        u |= ENGINE_RETUNE;
    if (e->cal)
        u |= ENGINE_CLOSED;
    if (e->state == ENG_RX || e->cos_open || e->capturing || e->holding || e->tx_stop_at)
        u |= ENGINE_RECEIVING;
    if ((e->state != ENG_IDLE && e->state != ENG_RX) || e->in_stop_at || radio_announce_busy(e->mgr, e->radio))
        u |= ENGINE_TRANSMITTING;
    if (e->ann_q_count > 0)
        u |= ENGINE_WAITING;
    if (e->tune != TUNE_OFF)
        u |= ENGINE_TUNING;
    if (e->ringing || e->in_call)
        u |= ENGINE_CALL;
    if (e->pwr_pending != PWR_NONE || e->pwr_exec != PWR_NONE)
        u |= ENGINE_POWER;
    return u;
}

engine_test_result_t engine_test_start(engine_t *e, tone_t tone, int max_ms, uint64_t now_ms)
{
    if (!e->cfg || !e->cfg->audio.output_test)
        return TEST_OFF;
    if (!engine_quiet(e))
        return TEST_BUSY;
    if (now_ms < e->test_rest)
        return TEST_REST;
    if (max_ms > ENGINE_TEST_MS)
        max_ms = ENGINE_TEST_MS;
    /* that is for the transmitter: of the tone, its tail and the time until the main loop sees the end go off */
    int tail = e->cfg->radios[e->radio].tx_tail_ms, tone_ms = max_ms - ENGINE_TEST_LOOK_MS - (tail > 0 ? tail : 0);
    /* the tone first: without it there is nothing to key for */
    if (radio_tone_start(e->mgr, e->radio, tone, tone_ms) != 0)
        return TEST_FAILED;
    e->test_tone  = tone;
    e->test_until = now_ms + (uint64_t)tone_ms;
    e->test_lease = now_ms + ENGINE_TEST_LEASE_MS;
    e->test_why[0] = '\0';
    e->state = ENG_TEST;
    radio_ptt(e->mgr, e->radio, true);
    log_info("engine: output test: %s on the transmitter, %d s at most", tone == TONE_TWO ? "700 and 1900 Hz" : "1 kHz", max_ms / 1000);
    push_tx_event(e);
    return TEST_OK;
}

bool engine_test_keep(engine_t *e, uint64_t now_ms)
{
    if (e->state != ENG_TEST)
        return false;
    e->test_lease = now_ms + ENGINE_TEST_LEASE_MS;      /* test_until stays what it was */
    return true;
}

void engine_test_stop(engine_t *e, const char *why)
{
    if (e->state != ENG_TEST)
        return;
    radio_tone_stop(e->mgr, e->radio);
    radio_ptt(e->mgr, e->radio, false);
    e->state = e->cos_open ? ENG_RX : ENG_IDLE;
    e->test_rest = mono_ms() + ENGINE_TEST_REST_MS;
    snprintf(e->test_why, sizeof e->test_why, "%s", why);
    log_info("engine: output test ended (%s)", why);
    push_tx_event(e);
}

tone_t engine_test_tone(const engine_t *e) { return e->state == ENG_TEST ? e->test_tone : TONE_NONE; }

int engine_test_left_ms(const engine_t *e, uint64_t now_ms)
{
    return e->state == ENG_TEST && e->test_until > now_ms ? (int)(e->test_until - now_ms) : 0;
}

const char *engine_test_why(const engine_t *e) { return e->test_why; }

bool engine_set_capture_pct(engine_t *e, int pct)
{
    e->cur_capture_pct = pct;
    return tune_persist(e, pct);
}

#define LATE_VOICE_MS 600         /* a voice that was heard later than this: what was there until then? */

/* What became of the local over that just ended, for the log. The seconds that are told of an over are how long the
 * squelch was open: not whether anything of it was sent, nor since when. A short press with next to nothing in it
 * is not worth a line, except for who looks closely. entry: a command was begun in it, and not finished. */
static void over_out_report(engine_t *e, bool entry)
{
    audio_gate_t g;
    uint64_t ms = mono_ms() - e->over_out_start;
    bool gate = radio_gate_look(e->mgr, e->radio, &g);
    char heard[96] = "", voice[160] = "", lost[48] = "", late[96] = "";
    if (gate)
        snprintf(heard, sizeof heard, "loud %.2f s, of that %.2f s like a tone or two and %.2f s noise",
                 g.loud_ms / 1000.0, g.tones_ms / 1000.0, g.noise_ms / 1000.0);
    if (e->fwd_first) {
        if (gate && g.voice)
            snprintf(voice, sizeof voice, " (a voice after %.2f s%s%s)", g.after_ms / 1000.0,
                     g.after_ms < LATE_VOICE_MS ? "" : "; until then ", g.after_ms < LATE_VOICE_MS ? "" : heard);
        if (gate && g.voice && g.lost_ms)
            snprintf(lost, sizeof lost, ", without its first %.2f s", g.lost_ms / 1000.0);
        if (e->fwd_refused)
            snprintf(late, sizeof late, ", %s did not take it before", net_name_of(e, e->cur_link));
        log_info("rx: sent from %.2f s after the squelch opened%s%s%s", (e->fwd_first - e->over_out_start) / 1000.0, voice, lost, late);
        return;
    }
    if (e->over_had_command || (e->parrot_on && !e->parrot_next) || e->tune != TUNE_OFF || ms < 200)
        return;                                         /* it was not meant for the network, or it is nothing */
    if (entry)
        log_info("rx: nothing of these %.1f s was sent: a command was begun in it", ms / 1000.0);
    else if (!net_connected(e) || e->fwd_refused)
        log_info("rx: nothing of these %.1f s was sent: %s %s", ms / 1000.0, net_name_of(e, e->cur_link),
                 net_connected(e) ? "did not take it" : "is not connected");
    else if (gate && !g.voice)
        log_msg(ms >= 1000 || g.loud_ms >= 200 ? LOG_INFO : LOG_DEBUG,
                "rx: nothing of these %.1f s was sent: no voice heard (%s; a voice for %.2f s, and it takes %.2f)",
                ms / 1000.0, heard, g.best_ms / 1000.0, g.need_ms / 1000.0);
    else
        log_info("rx: nothing of these %.1f s was sent%s", ms / 1000.0, gate ? ": a voice too late in it" : "");
}

/* The local over ends for the links: as the squelch closes, or as the Radio page takes the receiver (engine_end_over). */
static void over_out_end(engine_t *e)
{
    /* If a command entry was in progress, abandon it
     * (discard the buffered audio — releasing mid-entry == cancel). If we
     * were still in the guard window with no command, the over was just
     * short normal audio — flush it so nothing is lost. */
    bool entry = e->capturing;
    if (e->capturing)
        capture_end_noncmd(e, false);
    else if (e->holding && ct_shut(e))
        capture_drop(e);            /* a short over without the tone that is asked for */
    else if (e->holding)
        capture_flush(e);
    e->holding = false;
    /* Keep over_had_command set through the tail-flush window below: if this
     * over ran a command (e.g. a TG switch) its suppressed tail must stay
     * suppressed in engine_on_radio_rx so it never leaks. Reset on key-up. */
    if (e->over_out_start)
        over_out_report(e, entry);
    if (e->local_fwd) {
        if (e->over_out_start && e->fwd_first) {
            double secs = (mono_ms() - e->over_out_start) / 1000.0;
            log_info("engine: %s out  %.1f s", net_name_of(e, e->cur_link), secs);
            float in_db, gain_db;
            if (radio_rx_norm(e->mgr, e->radio, &in_db, &gain_db))
                log_info("rx: speech at %.0f dBFS, normalised by %+.0f dB", (double)in_db, (double)gain_db);
            emit_ev(e, EV_OVER, e->cur_link, e->cur_tg, 0, false, secs, "out");
        }
        /* Defer the talker-stop by the guard window: the reflector is
         * ~guard_ms behind (guard-delayed start), so flushing immediately
         * would cut the buffered tail. With no guard, stop right away. */
        int guard = e->dcfg ? e->dcfg->command_guard_ms : 0;
        if (guard > 0) {
            e->tx_stop_at = mono_ms() + (uint64_t)guard;
        } else {
            net_tx_stop(e);
            e->local_fwd = false;
        }
    }
    e->over_out_start = 0;
}

void engine_end_over(engine_t *e)
{
    if (!e->cos_open || e->cal_over)
        return;
    over_out_end(e);                /* for the links it ends here, as when the squelch closes */
    e->over_had_command = true;     /* and nothing more of it goes out: not in the end's guard window either, which
                                     * the squelch may close in (engine_on_radio_rx's tail), up to the next over */
    parrot_clear(e);                /* nothing of it is played back */
    e->cal_over = true;             /* the rest of it is nobody's, up to where the squelch closes */
    radio_rx_discard(e->mgr, e->radio);
    log_info("engine: the over that was on ends here for the links: the Radio page takes the receiver");
    push_tx_event(e);
}

void engine_on_cos(engine_t *e, bool open)
{
    if (open == e->cos_open)
        return;
    e->cos_open = open;
    if (open)
        engine_test_stop(e, "the squelch opened");

    if (open ? apart(e) : e->cal_over) {            /* not an over for anybody else */
        e->cal_over = open;
        e->state = open ? ENG_RX : ENG_IDLE;        /* it was idle: nothing was sent meanwhile */
        if (open) {
            e->prev_gen = e->cur_gen;
            radio_rx_discard(e->mgr, e->radio);
        } else {
            announce_start_pending(e);
        }
        push_tx_event(e);
        return;
    }

    if (open) {
        if (e->pwr_pending != PWR_NONE) {           /* RF keyup confirms a power action */
            e->pwr_exec    = e->pwr_pending;
            e->pwr_pending = PWR_NONE;
            e->pwr_exec_at = mono_ms() + PWR_EXEC_DELAY_MS;
            const char *w = e->pwr_exec == PWR_RESTART ? "restarting"
                          : e->pwr_exec == PWR_REBOOT  ? "rebooting" : "powering off";
            char t[48]; snprintf(t, sizeof t, "~confirmed. %s now.", w);
            announce_text(e, t);
            log_info("engine: power action confirmed by RF keyup — %s", w);
        }
        if (e->ringing) {                           /* operator keys up to answer */
            e->ringing = false;
            ann_clear(e);                           /* drop any queued ring tones  */
            net_incoming_answer(e, e->ring_link);
            e->cur_link         = e->ring_link;
            e->in_call          = true;
            e->sel_linger_until = mono_ms() + call_linger_ms(e);
            log_info("engine: %s call answered — private QSO", net_name_of(e, e->ring_link));
            emit_ev(e, EV_CALL, e->cur_link, 0, 0, true, 0.0, "answered");
        }
        e->over_out_start = mono_ms();              /* local over begins (keyup) */
        e->fwd_first = 0;
        e->fwd_refused = false;
        if (e->state == ENG_TX) {
            end_in_over(e);                         /* the inbound over it preempts */
            radio_ptt(e->mgr, e->radio, false);     /* local user preempts network */
            radio_tx_discard(e->mgr, e->radio);     /* drop queued network frames */
        } else if (e->state == ENG_ANNOUNCE) {
            radio_announce_stop(e->mgr, e->radio);  /* local user preempts announce */
            radio_ptt(e->mgr, e->radio, false);
        } else if (e->state == ENG_PARROT) {
            radio_ptt(e->mgr, e->radio, false);     /* local user preempts replay */
            radio_tx_discard(e->mgr, e->radio);     /* drop queued replay frames */
            parrot_clear(e);
            parrot_level_back(e);
        }
        e->state = ENG_RX;
        ct_tx_sync(e);
        e->ct_done = e->ct_over = 0;         /* no tone of this over is known yet */
        e->sa_rssi = -1;                     /* ... and no reading of it */
        e->ct_ok = false;
        e->ct_hold_until = 0;
        e->over_had_command = false;                /* new over */
        e->tx_stop_at = 0;                          /* re-keyed: continue the talker session */
        e->prev_gen = e->cur_gen;                   /* the prior over's draining tail is now stale */
        /* Drop any frames still queued from the previous over's tail so a re-key
         * inside the tail window can't pull them (e.g. a suppressed command tail)
         * into this over. COS-open is dispatched before the audio drain in the
         * same wakeup, and the new over's audio isn't captured yet, so this only
         * discards stranded prior-over frames. */
        radio_rx_discard(e->mgr, e->radio);
        log_debug("engine: -> RX (squelch open)");
        if (e->parrot_on) {
            if (e->parrot_next) {     /* armed in the over before: the receiver as the echo has it, from this one on */
                e->parrot_next = false;
                radio_set_normalize(e->mgr, e->radio, false);
            }
            parrot_clear(e);          /* record this over fresh (no forward guard) */
        } else if (e->dcfg && e->dcfg->enabled && e->dcfg->command_guard_ms > 0) {
            /* Forward guard: buffer the start of the over so a DTMF command can
             * be recognised and dropped before anything reaches the reflector. */
            e->holding = true;
            e->hold_until = mono_ms() + (uint64_t)e->dcfg->command_guard_ms;
        }
        if (!e->parrot_on && e->ct_mask) {
            /* ... and so that a tone can say where it goes, or that it goes nowhere, before any of it went */
            if (!e->holding) e->hold_until = 0;
            e->holding = true;
            e->ct_hold_until = mono_ms() + CTCSS_HOLD_MS;
        }
        /* REMOTE-PTT */
        remote_over(e->prev_gen, &e->ct_ok, &e->holding);
        /* auto-tune: a key-up during WAIT — or one that interrupts the prompt —
         * starts the measurement. Re-arm metering so the peak counts only this
         * over (resets any noise sampled earlier). */
        if (e->tune == TUNE_WAIT || e->tune == TUNE_PROMPT) {
            radio_meter_enable(e->mgr, e->radio, true);
            e->tune = TUNE_MEASURE;
            e->tune_deadline = mono_ms() + TUNE_MEASURE_MAX_MS;
            log_info("tune: measuring RX level...");
        }
    } else {
        over_out_end(e);
        e->state = ENG_IDLE;
        log_debug("engine: -> IDLE (squelch closed)");
        if (e->tune == TUNE_MEASURE || e->tune == TUNE_MEASURE_DONE)
            tune_finish(e);          /* compute + apply + announce the result */
        else if (e->parrot_on && !e->parrot_next && e->parrot_buf && frame_ring_count(e->parrot_buf) > 0)
            parrot_start(e);         /* local echo: replay the recorded over */
        announce_start_pending(e);   /* play a clip queued during the over */
    }
    push_tx_event(e);   /* prompt RX/IDLE state to the control API */
}

void engine_on_radio_rx(engine_t *e, const uint8_t *opus, int len, uint8_t gen)
{
    /* Normal RX, or the post-unkey tail: keep relaying the frames still draining
     * out of the capture pipeline (ALSA buffer + rx_ring) after COS closed, so
     * the end of the over isn't cut. Bounded by the deferred talker-stop window
     * (tx_stop_at), and gated on local_fwd — which a command/TG-switch over never
     * sets (its audio goes to capbuf, never relayed), so a suppressed tail can't
     * leak onto the new talkgroup. Cleared the instant inbound network audio
     * arrives (engine_on_net_audio zeroes tx_stop_at). */
    bool tail = e->state == ENG_IDLE && e->tx_stop_at != 0 && e->local_fwd;
    if (e->state != ENG_RX && !tail)
        return;
    /* Generation guard: a frame stamped with the previous over's gen is its tail
     * still draining out of the capture pipeline after a (fast) re-key. Drop it —
     * otherwise a prior over's audio (e.g. a suppressed command/TG-switch tail)
     * would be relayed as part of THIS over. The audio thread stamps the latency-
     * delayed content at squelch-open with the prior gen for exactly this. */
    if (gen == e->prev_gen)
        return;
    e->cur_gen = gen;
    if (e->cal || e->cal_over)
        return;                       /* measured here (audio.c lets none of it out) */
    if (e->tune == TUNE_MEASURE || e->tune == TUNE_MEASURE_DONE)
        return;                       /* auto-tune over: measure locally, don't relay */
    if (e->capturing) {               /* DTMF command entry: hold (drop on complete) */
        if (e->capbuf)
            frame_ring_push(e->capbuf, opus, (size_t)len);
        return;
    }
    if (e->over_had_command)
        return;                       /* a command ran this over: drop the rest */
    if (e->parrot_on && !e->parrot_next) {   /* local echo: record this over, never relay */
        if (e->parrot_buf)
            frame_ring_push(e->parrot_buf, opus, (size_t)len);  /* drops when full (~10 s) */
        return;
    }
    if (!net_connected(e)) {
        e->fwd_refused |= !e->fwd_first;
        return;                       /* nothing to relay to */
    }
    if (e->holding) {
        /* forward guard: hold the start of the over until we know it isn't a
         * DTMF command (don't relay yet). */
        if (e->capbuf)
            frame_ring_push(e->capbuf, opus, (size_t)len);
        return;
    }
    if (ct_shut(e))
        return;                       /* a tone is asked for, and this over has not shown it (yet) */
    forward(e, opus, len);
    linger_bump(e);            /* local TX keeps the selection alive */
}

void engine_on_net_audio(engine_t *e, const uint8_t *opus, int len, int link)
{
    if (e->pwr_pending != PWR_NONE)
        return;                       /* power action awaiting RF keyup: keep the channel
                                       * clear (radio stays in RX) so the operator can press
                                       * PTT to confirm — drop all inbound network audio */
    if (e->cos_open || e->state == ENG_ANNOUNCE || e->state == ENG_PARROT || e->ringing || apart(e))
        return;                       /* half-duplex: local user / announce / parrot / ringing owns TX */

    if (e->in_call && link != e->cur_link)
        return;                       /* private call: only the connected peer is heard */

    /* Focused selection (a non-home TG within its linger window, or a #5# hard
     * lock): other links are suppressed so the operator stays on their selection
     * — the linger is respected across the WHOLE line, not just one network. The
     * selected link itself always plays; on the home TG nothing is focused, so
     * monitoring of other links resumes as before. */
    if (link != e->cur_link && selection_focused(e))
        return;

    /* a muted TG (#1#) stays quiet: mute = no auto-follow AND no audio at all, whether
     * it's a monitored link OR the currently-selected/talking one — so muting the
     * active link silences it immediately and keeps it ignored until unmuted. It is
     * the TG the audio is for that counts: BrandMeister at its home TG gives that of
     * every static one. On EchoLink it is what is selected: a node number, or a callsign. */
    {
        const engine_link_t *L = link_at(e, link);
        uint32_t mtg = (L && L->type != SLOT_ECHOLINK) ? audio_tg(e, link) : 0;
        if (!mtg) mtg = (link == e->cur_link) ? e->cur_tg : e->link_tg[link];
        if (is_muted(e, link, mtg))
            return;
    }

    /* Monitor model: inbound audio from ANY connected link is played, so the
     * operator hears traffic on the links they monitor (e.g. a BrandMeister
     * static TG, a second reflector) without selecting it first. The first link
     * to talk owns the radio until it goes idle (engine_tick unkeys on the
     * net_last_ms timeout); a second link is held off until then so the two
     * don't interleave mid-over. Local TX still routes to the SELECTED link. */
    engine_test_stop(e, "a link wants the channel");
    uint64_t now = mono_ms();
    if (e->state == ENG_TX && e->rx_link != link &&
        now - e->net_last_ms < (uint64_t)e->idle_unkey_ms) {
        /* Another link is mid-over: hold off so the two don't interleave — UNLESS
         * the incoming talker has strictly higher EFFECTIVE priority (per-TG '+'
         * from monitor_tgs, else the link's [slots] '+') and we're not locked or in
         * a private call. Then it cuts in and takes the radio mid-over, CROSS-
         * PROTOCOL. No '+' anywhere => all 0 => pure first-come (unchanged). */
        engine_link_t *Lin = link_at(e, link);
        engine_link_t *Lrx = link_at(e, e->rx_link);
        uint32_t in_tg = (link >= 0 && link < ENGINE_MAX_LINKS) ? e->link_tg[link] : 0;
        uint32_t rx_tg = (e->rx_link >= 0 && e->rx_link < ENGINE_MAX_LINKS) ? e->link_tg[e->rx_link] : 0;
        int pin = effective_priority(Lin, in_tg);
        int prx = effective_priority(Lrx, rx_tg);
        bool preempt = Lin && Lrx && !e->sel_locked && !e->in_call && pin > prx;
        if (!preempt)
            return;
        log_info("engine: %s TG %u (pri %d) preempts %s TG %u (pri %d) mid-over",
                 Lin->name, in_tg, pin, Lrx->name, rx_tg, prx);
    }

    if (e->tx_stop_at) {              /* close our just-ended uplink before playing inbound */
        net_tx_stop(e);
        e->local_fwd = false;
        e->tx_stop_at = 0;
    }
    bool fresh = e->in_stop_at != 0;  /* SvxLink said its talker stopped, and audio comes again: the next one */
    if (e->state != ENG_TX || e->rx_link != link) {
        fresh = true;                 /* a new over, or a link that takes over */
        if (e->state == ENG_TX) end_in_over(e);      /* the other link's, which this one takes over from */
        radio_ptt(e->mgr, e->radio, true);
        e->state  = ENG_TX;
        e->rx_link = link;
        e->in_tg = 0;                 /* in_over_tell() below says what it is for */
        ct_tx_sync(e);
        e->over_in_start = now;
        log_debug("engine: -> TX (network audio, link %d)", link);
        /* talker callsign from link_call[link], resolved by the backend's
         * TALKER_START event. BM = DMR-id via the radioid DB, D-STAR = MY1, YSF =
         * YSFD SRC, EchoLink/SVX = in-band. For BM/D-STAR/YSF it is latched before
         * the audio; for SvxLink the callsign arrives on a SEPARATE TCP channel and
         * may land AFTER this UDP audio: then it is not known yet, and the
         * RE_TALKER_START handler tells it when it lands. */
        in_over_tell(e, true);
        push_tx_event(e);
    } else {
        in_over_tell(e, false);
    }
    if (link >= 0 && link < ENGINE_MAX_LINKS) {
        fresh = fresh || e->link_fresh[link];      /* a new stream (engine_on_net_stream) or talker (in_over_tell) */
        e->link_fresh[link] = false;
    }
    if (fresh)                        /* the level of what goes on the air starts afresh with this frame (audio.c) */
        radio_net_level_reset(e->mgr, e->radio);
    if (e->in_stop_at)                /* ... and the end that was to be trimmed is no end: nothing is cut out of it */
        radio_request_tx_trim(e->mgr, e->radio, 0);
    if (radio_push_tx_audio(e->mgr, e->radio, opus, len) != 0)
        e->in_lost++;                 /* the queue is full: said once, when the over ends (in_over_done) */
    e->net_last_ms = now;
    /* what we're actually HEARING now (for #5#/#1# "current or last active") */
    e->last_active_link = link;
    e->last_active_tg   = (link == e->cur_link) ? e->cur_tg : e->link_tg[link];
    e->last_active_ms   = now;
    e->in_stop_at  = 0;            /* talker still going -> cancel any deferred over-end */
    if (link == e->cur_link)
        linger_bump(e);            /* only the selected link's traffic keeps its selection alive */

    /* Deferred follow-ID: once this followed TG's over passes the gate, speak the
     * TG mixed UNDER the live feed (announce_mix_pct%). Fires once per follow. */
    if (e->follow_pending && link == e->follow_link && e->cfg && e->over_in_start &&
        now - e->over_in_start >= (uint64_t)e->cfg->audio.announce_min_ms) {
        engine_link_t *L = link_at(e, e->follow_link);
        if (L) {
            char text[64];
            selection_text(e, L, e->follow_tg, text, sizeof text);
            announce_text_tagged(e, text, ANN_TAG_MIX);
        }
        e->follow_pending = false;
        e->sel_announced  = true;
    }
}

void engine_on_digit(engine_t *e, char digit)
{
    if (!e->dcfg || !e->dcfg->enabled || apart(e) || e->cal_over)
        return;

    command_action_t act;
    int r = command_feed(&e->cmd, digit, &act);
    if (r < 0)
        return;                       /* leading non-start digit: ignored */

    e->capturing = true;              /* a '*'/'#' sequence is now in progress */
    e->holding   = false;             /* the guard resolved: this over is a command */
    e->last_digit_ms = mono_ms();

    if (r == 1) {
        /* Complete command: act, discard the buffered audio (never relayed),
         * and suppress the remainder of this over so the tail (e.g. after a
         * TG switch) doesn't leak onto the new talkgroup. */
        e->capturing = false;
        e->over_had_command = true;
        capture_drop(e);
        dispatch(e, &act);
    }
}

/* Build + queue a link's connect/disconnect announce: "SVX <name>", "BM" or
 * "ASL" + CONNECTED/DISCONNECTED. Called from engine_tick once the channel is
 * idle (the events themselves only set link_ann_pending). */
static void announce_link_status(engine_t *e, int link, bool connected)
{
    engine_link_t *L = link_at(e, link);
    if (!L) return;
    const char *s = connected ? "CONNECTED" : "DISCONNECTED";
    char t[64];
    if (L->type == SLOT_BRANDMEISTER) snprintf(t, sizeof t, "BM %s", s);
    else if (L->type == SLOT_ALLSTAR) snprintf(t, sizeof t, "ASL %s", s);
    else if (L->type == SLOT_DSTAR)   snprintf(t, sizeof t, "DSTAR %s", s);
    else if (L->type == SLOT_FUSION)  snprintf(t, sizeof t, "%s %s",
                                                (L->label && L->label[0]) ? L->label : "FUSION", s);
    else if (L->type == SLOT_ECHOLINK) {   /* speak the node callsign if we have it */
        if (e->link_call[link][0]) snprintf(t, sizeof t, "ECHOLINK %s %s", e->link_call[link], s);
        else                       snprintf(t, sizeof t, "ECHOLINK %s", s);
    }
    else if (L->label && L->label[0]) snprintf(t, sizeof t, "SVX %s %s", L->label, s);
    else                              snprintf(t, sizeof t, "SVX %s", s);
    announce_text(e, t);
}

void engine_on_reflector_event(engine_t *e, const reflector_event_t *ev, int link)
{
    const char *host = net_name_of(e, link);
    switch (ev->type) {
    case RE_CONNECTED:
        log_info("engine: reflector %s connected", host);
        if (link == e->cur_link) e->local_fwd = false;
        /* A #5# hard lock restored from the mutelock at boot must re-narrow this
         * link's monitor set once it connects, else the exclusive lock would leak
         * every configured TG until re-toggled. */
        if (e->hard_locked && link == e->cur_link) {
            engine_link_t *L = link_at(e, link);
            if (L && L->type == SLOT_SVXLINK && L->refl)
                reflector_monitor_hold(L->refl, e->cur_tg);
        }
        if (link >= 0 && link < e->n_links) {
            e->link_up[link] = true;
            e->link_ann_pending[link] = LS_CONN;  /* deferred */
            emit_ev(e, EV_LINK, link, 0, 1, false, 0.0, NULL);
        }
        break;
    case RE_DISCONNECTED:
        log_info("engine: reflector %s disconnected", host);
        if (link == e->cur_link) { e->local_fwd = false; e->tx_stop_at = 0; }
        if (e->state == ENG_TX && e->rx_link == link)   /* only if this link was playing */
            stop_tx(e);
        if (link >= 0 && link < e->n_links) {
            e->link_up[link] = false;
            e->link_ann_pending[link] = LS_DISC;  /* deferred */
            emit_ev(e, EV_LINK, link, 0, 0, false, 0.0, NULL);
        }
        break;
    case RE_REQUEST_QSY: {
        engine_link_t *L = link_at(e, link);
        if (!L || L->type != SLOT_SVXLINK || !L->refl || !ev->tg) break;
        if (link == e->cur_link && ev->tg == e->cur_tg) break;
        if (e->hard_locked || is_muted(e, link, ev->tg) || e->cos_open || e->tx_stop_at) break;
        if (link != e->cur_link && selection_focused(e)) break;
        if (e->state == ENG_TX && e->rx_link != link) break;

        /* Auto-QSY can arrive while the last over drains. The destination
         * may stay silent, so announce the move without waiting for a talker. */
        log_info("engine: reflector %s requested QSY to TG %u", host, ev->tg);
        select_link_tg(e, link, ev->tg);
        linger_arm(e);
        e->follow_pending = false;
        e->sel_announced = true;
        announce_selection(e, L, ev->tg);
        emit_ev(e, EV_FOLLOW, link, ev->tg, 0, false, 0.0, NULL);
        break;
    }
    case RE_TALKER_START:
        log_info("engine: talker %s on %s TG %u", ev->callsign, host, ev->tg);
        engine_on_net_talker(e, link, ev->tg);
        /* The name is for this TG. One of a TG that is only monitored does not push out who talks on the selected one. */
        if (link >= 0 && link < e->n_links) {
            uint32_t sel = audio_tg(e, link);
            if (ev->tg == sel || e->link_call_tg[link] != sel) {
                engine_set_link_call(e, link, ev->callsign);
                e->link_call_tg[link] = ev->tg;
            }
        }
        /* SvxLink delivers the callsign on the TCP control channel, which often
         * arrives AFTER the UDP audio has already started this over: then the
         * client gets it now, within the same over. */
        if (e->state == ENG_TX && e->rx_link == link)
            in_over_tell(e, false);
        break;
    case RE_TALKER_STOP:
        log_debug("engine: talker %s stopped", ev->callsign);
        if (link >= 0 && link < e->n_links && ev->tg == e->link_call_tg[link])
            e->link_call_tg[link] = 0;           /* the next one there is somebody else */
        /* Who stopped on a TG that is only monitored does not end what plays. */
        if (e->state == ENG_TX && e->rx_link == link && ev->tg == e->in_tg) {
            int dly = e->cfg ? e->cfg->audio.output_delay_ms : 0;
            /* What is still queued for the transmitter is the end of what this talker said: the over ends when the
             * sound card has taken it, not before. Ended sooner, the end is not sent, and what is left in the queue
             * is the first thing sent in the next over, where it also takes the room of that one's first frames. */
            uint64_t wait = in_stop_wait(e);
            if (dly > 0) {
                /* svxlink end-of-TX: silence the squelch tail in the delay line
                 * (audio.c does it when the last queued frame is in the line),
                 * then defer beep+unkey until the line has drained. */
                int sr = e->cfg->audio.sample_rate;
                radio_request_tx_trim(e->mgr, e->radio,
                                      e->cfg->audio.trim_end_ms * (sr / 1000));
            }
            if (wait)
                e->in_stop_at = mono_ms() + wait;
            else
                stop_tx(e);
        }
        break;
    }
}

/* Announce a network's connect/disconnect ("brandmeister connected", etc.). */
void engine_on_net_status(engine_t *e, int link, bool connected)
{
    if (!connected) {                 /* drop PTT promptly if the playing link dropped */
        if (link == e->cur_link) { e->local_fwd = false; e->tx_stop_at = 0; }
        if (e->state == ENG_TX && e->rx_link == link)
            stop_tx(e);
    }
    /* Defer + coalesce: engine_tick speaks it once the channel is idle. */
    if (link >= 0 && link < e->n_links) {
        e->link_up[link] = connected;
        e->link_ann_pending[link] = connected ? LS_CONN : LS_DISC;
        emit_ev(e, EV_LINK, link, 0, connected ? 1 : 0, false, 0.0, NULL);
    }
}

void engine_on_net_stream(engine_t *e, int link)
{
    if (!e || link < 0 || link >= ENGINE_MAX_LINKS) return;
    e->link_fresh[link] = true;      /* its first frame starts the level afresh: engine_on_net_audio() */
}

void engine_on_net_talker(engine_t *e, int link, uint32_t tg)
{
    /* Follow an active monitored TG / AllStar node so the operator can answer
     * it: point the selection (TX target) at it and arm the inactivity revert.
     * Respect a locked selection, don't hijack the operator's own over, and
     * don't steal a different network's in-progress over. For BrandMeister this
     * is a monitored/static TG; for AllStar it's the node we're connected to
     * (so a monitored node — e.g. default_node — becomes answerable). */
    engine_link_t *L = link_at(e, link);
    if (!L) return;
    e->talk_tg[link] = tg;                                /* 0: it did not say what for */
    if (tg == 0) return;
    e->link_tg[link] = tg;                                /* per-link talker TG */
    if (link == e->cur_link && tg == e->cur_tg) return;   /* already following */
    /* EchoLink: the current link IS the connected node, so a talker on it (its node
     * number) is the SAME selection as the chosen node/callsign — not a new TG to
     * QSY-follow. Keep cur_tg on what was selected so its button stays lit
     * (and don't re-announce). link_tg above still records the node for the talker
     * display. */
    if (link == e->cur_link && L->type == SLOT_ECHOLINK) return;
    if (e->cos_open) return;                              /* our own over — don't hijack */
    if (e->hard_locked) return;                           /* #5# exclusive: TG+link frozen, no follow */
    if (e->sel_locked && link != e->cur_link) return;     /* *0# soft: link frozen, block cross-link only
                                                             (same-link TG follow still allowed) */
    if (is_muted(e, link, tg)) return;                    /* #1# muted: never auto-follow */

    /* PRIORITY: a strictly-higher-priority TG (more '+' in monitor_tgs) cuts in
     * IMMEDIATELY — even mid-over and past a lingering selection — and holds it
     * until linger. Equal/lower priority follows the normal rules. A #5# hard lock
     * is never preempted. */
    int  new_prio = effective_priority(L, tg);
    bool preempt  = !e->hard_locked && new_prio > e->cur_prio;
    /* An over plays. Is it the one this is about? Word of it can come after its first audio (SvxLink: TCP and UDP), and who
     * talks is to be followed all the same: the answer goes to who is heard, not to where the selection happened to be. */
    bool playing  = e->state == ENG_TX && mono_ms() - e->net_last_ms < (uint64_t)e->idle_unkey_ms;
    bool this_one = playing && link == e->rx_link && tg == e->in_tg;
    if (!preempt) {
        /* Focused on another link (lingering selection / #5# hard lock): don't
         * switch away until the linger expires (revert to home). */
        if (link != e->cur_link && selection_focused(e)) return;
        /* Holding a priority TG: a lower/equal-priority talker (even on the same
         * link) does NOT steal it until its linger ends (then revert to home). */
        if (e->cur_prio > 0 && e->sel_linger_until != 0) return;
        if (playing && !this_one)
            return;                        /* another over is playing — don't switch mid-over */
    } else {
        log_info("engine: TG %u (prio +%d) preempts %s %u (prio +%d)", tg, new_prio,
                 net_name_of(e, e->cur_link), e->cur_tg, e->cur_prio);
    }
    if (L->type == SLOT_BRANDMEISTER) {
        brandmeister_select(L->bm, tg, 0);      /* group call */
    } else if (L->type == SLOT_ALLSTAR) {
        /* the talker node IS the connected node; no re-select needed */
    } else if (L->type == SLOT_DSTAR) {
        /* DCS links one module per connection; we are already on it — no re-select */
    } else if (L->type == SLOT_ECHOLINK) {
        /* the talker IS the connected node; no re-select needed */
    } else if (L->type == SLOT_FUSION) {
        ysf_select(L->ysf, tg);                 /* follow the active DG-ID */
    } else {
        /* svxlink: a monitored TG sends a talker event but its audio only when
         * SELECTED, so QSY (temporarily select) it to hear it. net_revert()
         * returns to the home TG after linger_sec idle; linger_bump holds the
         * selection while the TG stays active. */
        if (!L->refl) return;
        if (!this_one)                          /* its audio comes in: it is selected there, and selecting */
            reflector_select_tg(L->refl, tg);   /* it once more would drop 250 ms of it                    */
    }
    e->cur_link    = link;
    e->cur_tg      = tg;
    e->cur_prio    = new_prio;
    /* A *0# soft lock survives a same-link TG follow (the link stays frozen and
     * does not auto-revert); an unlocked dynamic follow reverts on idle. */
    if (!e->sel_locked)
        linger_arm(e);
    /* Defer the follow ID: speak it only once this TG carries a real (>=
     * announce_min_ms) over, and then mix it UNDER the live feed (engine_on_net_
     * audio fires it). A brief kerchunk is never announced. With the gate
     * disabled (announce_min_sec=0) keep the old behavior: ID immediately. */
    e->follow_link = link;
    e->follow_tg   = tg;
    if (L->type == SLOT_ECHOLINK) {
        /* EchoLink's first "follow" is just the connection resolving the selected
         * callsign to the node number — the select already announced it, so
         * don't announce again (avoids the double "ECHOLINK <call>"). */
        e->follow_pending = false;
        e->sel_announced  = true;
    } else if (e->cfg && e->cfg->audio.announce_min_ms > 0) {
        e->follow_pending = true;
        e->sel_announced  = false;
    } else {
        e->follow_pending = false;
        e->sel_announced  = true;
        announce_selection(e, L, tg);
    }
    emit_ev(e, EV_FOLLOW, link, tg, 0, false, 0.0, NULL);
    log_info("engine: following active %s %u (answerable)", L->name, tg);
}

void engine_on_incoming_call(engine_t *e, int link, const char *caller)
{
    /* Only ring when the channel is genuinely free; otherwise the caller is
     * told we're busy (the net module hangs up). */
    if (e->ringing || e->in_call || e->cos_open || e->state != ENG_IDLE) {
        log_info("engine: incoming %s call but busy — declined", net_name_of(e, link));
        net_incoming_hangup(e, link);
        return;
    }
    e->ringing       = true;
    e->ring_link     = link;
    snprintf(e->ring_from, sizeof e->ring_from, "%s", caller ? caller : "");
    uint64_t now     = mono_ms();
    e->ring_deadline = now + RING_TIMEOUT_MS;
    e->ring_next     = now + RING_PERIOD_MS;
    enqueue_ring(e);                  /* first ring; announce_start_pending plays it */
    log_info("engine: incoming %s call%s%s — ringing (key up to answer)",
             net_name_of(e, link), caller && caller[0] ? " from " : "",
             caller && caller[0] ? caller : "");
    emit_ev(e, EV_CALL, link, 0, 0, true, 0.0, "ringing");
}

void engine_on_incoming_end(engine_t *e, int link)
{
    if (e->ringing && e->ring_link == link) {
        e->ringing = false;
        ann_clear(e);
        log_info("engine: %s caller hung up — stopped ringing", net_name_of(e, link));
        emit_ev(e, EV_CALL, link, 0, 0, false, 0.0, "ended");
    }
    if (e->in_call && e->cur_link == link) {
        e->in_call          = false;
        e->sel_linger_until = 0;
        e->cur_link         = 0;     /* back to the home link */
        e->cur_tg           = (e->n_links > 0) ? e->links[0].default_tg : 0;
        reset_follow_state(e);
        log_info("engine: %s call ended — back to monitoring", net_name_of(e, link));
        emit_ev(e, EV_CALL, link, 0, 0, false, 0.0, "ended");
    }
}

void engine_on_call_reject(engine_t *e, int link, uint32_t node, int cause)
{
    engine_link_t *L = link_at(e, link);
    const char *label = (L && L->type == SLOT_ALLSTAR) ? "ASL"
                      : (L && L->type == SLOT_ECHOLINK) ? "ECHOLINK"
                      : (L && L->type == SLOT_FUSION) ? "FUSION"
                      : (L && L->type == SLOT_BRANDMEISTER) ? "BM" : "SVX";
    char t[64];
    snprintf(t, sizeof t, "%s %u rejected cause %d", label, node, cause);
    log_info("engine: %s call to %u rejected (cause %d) — announcing", label, node, cause);
    announce_text(e, t);
    emit_ev(e, EV_CALL, link, node, cause, false, 0.0, "rejected");
}

void engine_on_unmonitorable(engine_t *e, int link, uint32_t node, const char *call)
{
    if (!e) return;
    if (call && call[0]) engine_set_link_call(e, link, call);
    /* mark the link down, but suppress the normal DISCONNECTED announce (mark it
     * already-spoken) — we replace it with a clearer "monitoring stopped". */
    if (link == e->cur_link) { e->local_fwd = false; e->tx_stop_at = 0; }
    if (e->state == ENG_TX && e->rx_link == link) stop_tx(e);
    if (link >= 0 && link < e->n_links)
        e->link_ann_pending[link] = e->link_ann_done[link] = LS_DISC;
    char t[80];
    if (call && call[0]) snprintf(t, sizeof t, "ECHOLINK %s MON STOPPED", call);
    else                 snprintf(t, sizeof t, "ECHOLINK %u MON STOPPED", node);
    log_info("engine: echolink %u (%s) unmonitorable — monitoring stopped",
             node, (call && call[0]) ? call : "?");
    announce_text(e, t);
}

/* Act on the detector's confirmed tone on the first wakeup. A second timer here could outlast
 * the carrier, especially when there is no voice to wake the main loop. */
static void ct_heard(engine_t *e)
{
    int heard = (ct_soft(e) && e->cos_open && e->state == ENG_RX) ? radio_ctcss_heard(e->mgr, e->radio) : 0;
    if (!heard || heard == e->ct_done)
        return;
    e->ct_done = heard;
    e->ct_over = heard;
    if (apart(e) || e->cal_over)
        return;
    const ctcss_entry_t *m = &e->cfg->ctcss.tone[heard];
    int li = ct_mapped(e) ? ct_link(e, m) : -1;
    if (heard == ct_own(e) || li >= 0)
        e->ct_ok = true;
    if (li < 0 || (li == e->cur_link && m->tg == e->cur_tg && !e->in_call)) {
        log_info("ctcss: tone %s heard: %s", sa818_ctcss_str(heard), li < 0 ? "radio tone" : "already selected");
        return;
    }
    if (e->in_call || e->ringing || e->pwr_pending != PWR_NONE || e->pwr_exec != PWR_NONE || e->tune != TUNE_OFF ||
        e->parrot_on || e->capturing || e->over_had_command) {
        log_info("ctcss: tone %s heard, and %s %u is not selected: something else is going on",
                 sa818_ctcss_str(heard), m->link, m->tg);
        return;
    }
    engine_link_t *L = link_at(e, li);
    log_info("ctcss: tone %s heard: %s %u (was %s %u)", sa818_ctcss_str(heard), L->name ? L->name : m->link, m->tg,
             net_name_of(e, e->cur_link), e->cur_tg);
    if (e->local_fwd || e->tx_stop_at) {    /* what went to the one that was on ends there */
        net_tx_stop(e);
        e->local_fwd = false;
        e->tx_stop_at = 0;
    }
    if (e->hard_locked) { e->hard_locked = false; mutelock_persist(e); }    /* as a select by hand: out of the lock */
    e->el_call[0] = '\0';
    e->el_defer_link = -1;
    select_link_tg(e, li, m->tg);
    e->sel_locked = false;
    linger_arm(e);
    e->follow_pending = false;
    e->sel_announced  = false;              /* nothing was said of it, and nothing is when it lapses */
    emit_ev(e, EV_SELECT, e->cur_link, e->cur_tg, 0, false, 0.0, "ctcss");
}

void engine_tick(engine_t *e, uint64_t now_ms)
{
    if (e->cos_open || e->ringing || e->in_call || e->state == ENG_TX || e->state == ENG_TEST || apart(e))
        e->used_ms = now_ms;

    /* The end of an output test does not wait for the sound card to say that the
     * tone is through: a card that stopped would never say it. */
    if (e->state == ENG_TEST) {
        if (now_ms >= e->test_until || !radio_tone_on(e->mgr, e->radio))
            engine_test_stop(e, "time is up");
        else if (now_ms >= e->test_lease)
            engine_test_stop(e, "nobody watches it");
        else if (e->ann_q_count > 0 || e->ringing || e->pwr_pending != PWR_NONE)
            engine_test_stop(e, "the channel is wanted");
    }

    /* power action: auto-cancel an unconfirmed request, or arm a confirmed one for
     * main.c to execute (after the "confirmed" announce has had time to play). */
    if (e->pwr_pending != PWR_NONE && now_ms >= e->pwr_confirm_until) {
        log_info("engine: power request expired with no RF confirm — cancelled");
        announce_text(e, "~power request cancelled.");
        e->pwr_pending = PWR_NONE;
    }
    if (e->pwr_exec != PWR_NONE && now_ms >= e->pwr_exec_at) {
        e->pwr_ready = e->pwr_exec;
        e->pwr_exec  = PWR_NONE;
    }

    /* Inactivity revert: an unlocked, non-default TG selection goes back to the
     * network's home TG after linger_sec idle (the dynamic-TG behavior). Not while
     * the squelch is open: who has keyed up talks to what is selected, also when the
     * voice gate has not let anything of it through yet. Nor during an output test: it
     * is spoken, and that would end the test; it comes right after it. */
    if (e->sel_linger_until && now_ms > e->sel_linger_until && !e->cos_open && e->state != ENG_TEST) {
        if (e->in_call) {         /* answered private call went idle -> monitoring */
            log_info("engine: %s call idle — back to monitoring", net_name_of(e, e->cur_link));
            net_incoming_hangup(e, e->cur_link);
            e->in_call          = false;
            e->sel_linger_until = 0;
            e->cur_link         = 0;
            e->cur_tg           = (e->n_links > 0) ? e->links[0].default_tg : 0;
            reset_follow_state(e);
        } else {
            net_revert(e);   /* re-selects the home TG and speaks it once (announce_selection) */
        }
    }

    /* Deferred network status announces: connect/disconnect are held until the
     * channel is genuinely idle — 30 s of silence if the TG is locked, else only
     * once we're out of linger (no ongoing communication). A later event for the
     * same link supersedes an unspoken one, so a disconnect quickly followed by a
     * reconnect (or vice-versa) that nets back to the last-spoken state is dropped
     * silently. */
    {
        bool idle = e->state == ENG_IDLE && !e->in_call && !e->ringing && !e->cos_open;
        bool quiet = e->sel_locked ? (now_ms - e->net_last_ms >= STATUS_ANN_QUIET_MS)
                                   : (e->sel_linger_until == 0);
        if (idle && quiet) {
            for (int i = 0; i < e->n_links; i++) {
                if (e->link_ann_pending[i] == LS_NONE) continue;
                if (e->link_ann_pending[i] != e->link_ann_done[i]) {
                    announce_link_status(e, i, e->link_ann_pending[i] == LS_CONN);
                    e->link_ann_done[i] = e->link_ann_pending[i];
                }
                e->link_ann_pending[i] = LS_NONE;   /* resolved (spoken or dropped) */
            }
        }
    }

    /* Inbound-call ring cadence: re-ring after each RX gap; give up at the
     * deadline. The ring tone plays via the announce path (PTT + tone), and the
     * channel falls back to RX between tones so a keyup can answer. */
    if (e->ringing) {
        if (now_ms > e->ring_deadline) {
            log_info("engine: %s call unanswered — gave up", net_name_of(e, e->ring_link));
            net_incoming_hangup(e, e->ring_link);
            e->ringing = false;
            ann_clear(e);
            emit_ev(e, EV_CALL, e->ring_link, 0, 0, false, 0.0, "ended");
        } else if (now_ms >= e->ring_next && e->state == ENG_IDLE &&
                   e->ann_q_count == 0 && !radio_announce_busy(e->mgr, e->radio)) {
            enqueue_ring(e);
            e->ring_next = now_ms + RING_PERIOD_MS;
        }
    }

    /* DTMF inter-digit timeout: the sequence never terminated with '#'. */
    if (e->capturing && e->dcfg &&
        now_ms - e->last_digit_ms > (uint64_t)e->dcfg->inter_digit_ms) {
        log_debug("engine: DTMF inter-digit timeout (no command)");
        capture_end_noncmd(e, e->dcfg->flush_on_noncmd);
    }

    /* Forward guard expired with no DTMF command -> release the held start of
     * the over to the network and forward the rest normally. */
    ct_sync(e);
    sa_sync(e);
    ct_heard(e);
    if (e->holding && !e->capturing && now_ms > e->hold_until &&
        (!e->ct_hold_until || e->ct_ok || now_ms > e->ct_hold_until)) {
        if (ct_shut(e)) capture_drop(e);    /* no tone that lets it through: what was held goes nowhere */
        else            capture_flush(e);
        e->holding = false;
    }
    if (spoken(e) != e->ct_spoke) {         /* announcements were switched */
        e->ct_spoke = spoken(e);
        if (!e->ct_spoke && !e->ringing) ann_clear(e);      /* what waited to be spoken is not */
        log_info("engine: announcements are %s", e->ct_spoke ? "on" : "off: nothing is spoken");
    }

    /* Deferred talker-stop: the guard window has elapsed since unkey, so the
     * reflector has played out the delayed tail — now flush. */
    if (e->tx_stop_at && now_ms > e->tx_stop_at) {
        net_tx_stop(e);
        e->local_fwd = false;
        e->tx_stop_at = 0;
    }

    /* Unkey if the network went quiet (covers missing MsgTalkerStop). */
    if (e->in_stop_at && now_ms >= e->in_stop_at) {  /* deferred svxlink over-end: delay drained */
        if (e->state == ENG_TX && tx_queued_ms(e)) {
            /* ... but for what the sound card has not taken after all: the talker had stopped before the
             * transmitter's audio was on (tx_delay). Wait for that too; the time-out below is the limit. */
            e->in_stop_at = now_ms + in_stop_wait(e);
        } else {
            e->in_stop_at = 0;
            if (e->state == ENG_TX)
                stop_tx(e);
        }
    }
    if (e->state == ENG_TX && now_ms - e->net_last_ms > (uint64_t)e->idle_unkey_ms)
        stop_tx(e);

    /* Announce clip finished -> drop PTT (tx_tail) and free the channel. */
    if (e->state == ENG_ANNOUNCE && !radio_announce_busy(e->mgr, e->radio)) {
        radio_ptt(e->mgr, e->radio, false);
        e->state = e->cos_open ? ENG_RX : ENG_IDLE;
        log_debug("engine: announce done");
    }

    /* Deferred EchoLink connect: fire once its "ECHOLINK <call>" announce has
     * played out (or the safety deadline passes), so the operator hears the full
     * announcement before the node's audio arrives. */
    if (e->el_defer_link >= 0) {
        if (e->state == ENG_ANNOUNCE) e->el_defer_playing = true;
        bool ann_done = e->el_defer_playing && e->state != ENG_ANNOUNCE &&
                        e->ann_q_count == 0 && !radio_announce_busy(e->mgr, e->radio);
        if (ann_done || now_ms >= e->el_defer_until || !spoken(e)) {
            engine_link_t *L = link_at(e, e->el_defer_link);
            if (L && L->type == SLOT_ECHOLINK && L->echolink) {
                if (e->el_defer_call[0]) echolink_select_call(L->echolink, e->el_defer_call);
                else                     echolink_select(L->echolink, e->el_defer_key);
                log_info("echolink: connecting now (announce played)");
            }
            e->el_defer_link = -1;
        }
    }

    /* Local parrot: pace recorded frames into the TX ring; unkey when drained. */
    if (e->state == ENG_PARROT)
        parrot_pace(e);
    else
        parrot_level_back(e);         /* however the echo ended */

    announce_start_pending(e);   /* start the next queued clip once idle */

    /* #09# auto-tune sequencing. */
    if (e->tune == TUNE_PROMPT) {
        if (e->state == ENG_ANNOUNCE) {
            e->tune_prompt_played = true;      /* the prompt is (now) playing */
        } else if (e->tune_prompt_played && e->state == ENG_IDLE &&
                   e->ann_q_count == 0 && !radio_announce_busy(e->mgr, e->radio)) {
            /* prompt finished -> arm metering, await keyup */
            radio_meter_enable(e->mgr, e->radio, true);
            e->tune = TUNE_WAIT;
            e->tune_prompt_played = false;
            e->tune_deadline = now_ms + TUNE_WAIT_MS;
            log_info("tune: armed — key up and speak normally");
        } else if (now_ms > e->tune_deadline) {
            e->tune = TUNE_OFF;                /* safety: prompt never played */
            e->tune_prompt_played = false;
            log_info("tune: aborted (prompt did not play)");
        }
    } else if (e->tune == TUNE_WAIT && now_ms > e->tune_deadline) {
        radio_meter_enable(e->mgr, e->radio, false);
        e->tune = TUNE_OFF;
        log_info("tune: timed out (no transmission)");
        announce_text(e, "?");
    } else if (e->tune == TUNE_MEASURE && now_ms > e->tune_deadline) {
        /* Hit the cap while still keyed: latch the peak (stop metering) but
         * keep suppressing relay until the operator unkeys, then finish. */
        radio_meter_enable(e->mgr, e->radio, false);
        e->tune = TUNE_MEASURE_DONE;
        log_info("tune: measurement cap reached — waiting for unkey");
    }
    push_tx_event(e);   /* surface any state-machine / cos change to the control API */
}

/* ---- saved links taken over while the daemon runs (apply.h) ---- */

const char *engine_busy(engine_t *e, uint64_t now_ms)
{
    const radio_state_t *r = radio_mgr_state(e->mgr, e->radio);
    if (e->cos_open || e->capturing || e->holding || e->local_fwd || e->tx_stop_at) return "receiving";
    if (e->ringing || e->in_call)                                                   return "call";
    if (e->state == ENG_TX || e->in_stop_at)                                        return "sending";
    if (e->pwr_pending != PWR_NONE || e->pwr_exec != PWR_NONE || e->pwr_ready != PWR_NONE) return "power";
    if (e->tune != TUNE_OFF)                                                        return "tuning";
    if (e->parrot_on || e->state == ENG_PARROT)                                     return "echo";
    if (e->state == ENG_TEST || apart(e))                                           return "radio";
    if (e->state != ENG_IDLE || e->ann_q_count > 0 || ann_worker_busy(e->aw) ||
        radio_announce_busy(e->mgr, e->radio) || radio_announce_mix_busy(e->mgr, e->radio)) return "announcing";
    for (int i = 0; i < e->n_links; i++)          /* something about a link is still to be spoken */
        if (e->link_ann_pending[i] != LS_NONE && e->link_ann_pending[i] != e->link_ann_done[i]) return "announcing";
    if ((r && (r->ptt || r->carrier || r->tx_audio)) || radio_tx_pending(e->mgr, e->radio) > 0) return "sending";
    if (e->el_defer_link >= 0)                                                      return "connecting";
    for (int i = 0; i < e->n_links; i++)
        if (atomic_load(&e->link_bouncing[i]))                                      return "connecting";
    if (e->sel_linger_until)                                                        return "selection";
    uint64_t last = e->used_ms > e->net_last_ms ? e->used_ms : e->net_last_ms;
    if (last && now_ms - last < BUSY_QUIET_MS)                                      return "quiet";
    return NULL;
}

/* A link as [slots] calls it ("svxlink2", "dstar", ...). */
static void link_token(const engine_link_t *L, char *out, size_t cap)
{
    slot_def_t s = link_def(L);
    config_slot_token(&s, out, cap);
}

bool engine_link_id(const engine_t *e, int idx, char *token, size_t cap, const char **dest)
{
    if (idx < 0 || idx >= e->n_links) return false;
    link_token(&e->links[idx], token, cap);
    *dest = e->dest[idx];
    return true;
}

void engine_selection(const engine_t *e, apply_note_t *out)
{
    memset(out, 0, sizeof *out);
    if (e->cur_link < 0 || e->cur_link >= e->n_links) return;
    const engine_link_t *L = &e->links[e->cur_link];
    link_token(L, out->link, sizeof out->link);
    snprintf(out->name, sizeof out->name, "%s", L->name ? L->name : "");
    out->tg     = e->cur_tg;
    out->locked = e->sel_locked;
    out->home   = e->cur_tg == L->default_tg && !e->sel_locked;    /* a default that was changed counts */
    if (L->type == SLOT_ECHOLINK && e->cur_tg == 0)
        snprintf(out->call, sizeof out->call, "%s", e->el_call);
}

void engine_resume(engine_t *e, const apply_note_t *was)
{
    char token[sizeof was->link];
    int link = -1;
    for (int i = 0; i < e->n_links && link < 0 && was->link[0]; i++) {     /* two links may go to one host */
        link_token(&e->links[i], token, sizeof token);
        if (!strcmp(token, was->link) && e->links[i].name && !strcmp(e->links[i].name, was->name)) link = i;
    }
    if (link < 0) return;                                          /* not there any more: the home of this start */
    engine_link_t *L = &e->links[link];
    if (was->call[0] && L->type == SLOT_ECHOLINK && L->echolink) {
        echolink_select_call(L->echolink, was->call);
        snprintf(e->el_call, sizeof e->el_call, "%s", was->call);
        e->cur_link = link;
        e->cur_tg   = 0;
        e->cur_prio = effective_priority(L, 0);
    } else if (was->home) {                                        /* engine_new() has it ready on every link */
        e->cur_link = link;
        e->cur_tg   = L->default_tg;
        e->cur_prio = effective_priority(L, L->default_tg);
    } else {
        select_link_tg(e, link, was->tg);
    }
    if (was->locked && e->cur_tg != 0) {
        e->sel_locked = true;
        if (L->type == SLOT_SVXLINK && L->refl) reflector_add_monitor(L->refl, e->cur_tg);
    }
    log_info("engine: back on %s, TG %u%s", L->name, e->cur_tg, e->sel_locked ? " (locked)" : "");
}

void engine_set_slots(engine_t *e, const engine_link_t *links, const int slot_link[10])
{
    for (int d = 0; d < 10; d++) e->slot_link[d] = slot_link[d];
    for (int i = 0; i < e->n_links; i++) e->links[i].priority = links[i].priority;
}

/* ---- control API command entries (run on the main thread, same path as DTMF) ---- */
bool engine_api_command(engine_t *e, const command_action_t *a, const char *src)
{
    if (!a) return false;
    e->cmd_source = src ? src : "api";
    dispatch(e, a);
    e->cmd_source = "dtmf";
    return true;
}

/* Select an EchoLink node by CALLSIGN (the worker resolves it against the
 * directory and connects). Only valid on an EchoLink slot. The connected node
 * number isn't known until the worker resolves it, so the selection reflects the
 * link; the resolved node + callsign show up via the link's talker/connect. */
bool engine_api_select_call(engine_t *e, int slot, const char *call)
{
    int li = (slot >= 0 && slot <= 9) ? e->slot_link[slot] : -1;
    engine_link_t *L = link_at(e, li);
    if (!L || L->type != SLOT_ECHOLINK || !L->echolink || !call || !call[0])
        return false;
    e->cmd_source = "api";
    log_info("api: EchoLink callsign %s (slot %d)", call, slot);
    /* defer the connect until the "ECHOLINK <call>" announce plays fully */
    e->el_defer_link = li; e->el_defer_key = 0;
    snprintf(e->el_defer_call, sizeof e->el_defer_call, "%s", call);
    snprintf(e->el_call, sizeof e->el_call, "%s", call);
    e->used_ms = mono_ms();
    e->el_defer_playing = false; e->el_defer_until = mono_ms() + 8000;
    if (e->hard_locked) { e->hard_locked = false; mutelock_persist(e); }
    e->cur_link         = li;
    e->cur_tg           = 0;      /* resolved to a node by the worker on connect */
    e->cur_prio         = effective_priority(L, 0);
    e->sel_locked       = false;
    e->sel_linger_until = 0;
    char text[64]; snprintf(text, sizeof text, "ECHOLINK %s", call);
    announce_text_tagged(e, text, ANN_TAG_MIX);
    e->follow_pending = false;
    e->sel_announced  = true;
    emit_ev(e, EV_SELECT, e->cur_link, 0, 0, false, 0.0, e->cmd_source);
    e->cmd_source = "dtmf";
    return true;
}

bool engine_api_feature(engine_t *e, const char *action)
{
    if (!action) return false;
    const char *act = !strcmp(action, "tune") ? "tune_input" : action;
    if (strcmp(act, "manual_id") && strcmp(act, "speak_ip") &&
        strcmp(act, "announce_version") && strcmp(act, "announce_monitor_list") &&
        strcmp(act, "tune_input") && strcmp(act, "lock_hard") &&
        strcmp(act, "mute"))
        return false;                 /* "parrot" too: engine_parrot_arm() */
    e->used_ms = mono_ms();
    announce_feature(e, act);
    return true;
}

engine_parrot_result_t engine_parrot_arm(engine_t *e, bool on)
{
    if (on == e->parrot_on)
        return PARROT_ALREADY;
    unsigned uses = engine_uses(e);
    if (on && (uses & ~(unsigned)(ENGINE_RECEIVING | ENGINE_WAITING)))
        return PARROT_BUSY;           /* something else has the radio */
    e->used_ms = mono_ms();
    if (on && (uses & ENGINE_RECEIVING)) {
        /* an over is on, or its end still goes out: that goes on as it was, to whom it went, and the receiver is not
         * switched over in the middle of it; only an over that begins after this is recorded */
        e->parrot_on = true;
        e->parrot_next = true;
        parrot_clear(e);
        log_info("parrot: echo ON, from the next over");
        emit_ev(e, EV_PARROT, -1, 0, 0, true, 0.0, NULL);
    } else {
        if (!on && e->cos_open && !e->parrot_next)
            e->over_had_command = true;   /* the over that is being recorded: the rest of it goes nowhere */
        parrot_set(e, on);
    }
    log_info("parrot: %s on the Radio page", on ? "armed" : "disarmed");
    return PARROT_SET;
}

bool engine_parrot_armed(const engine_t *e) { return e->parrot_on; }
bool engine_parrot_playing(const engine_t *e) { return e->state == ENG_PARROT; }

bool engine_api_mute(engine_t *e, int link, uint32_t tg, bool on)
{
    if (tg == 0 || link < 0 || link >= e->n_links) return false;
    if (on == is_muted(e, link, tg)) return true;      /* already in the requested state */
    e->used_ms = mono_ms();
    if (on) {
        if (e->n_muted >= ENGINE_MUTE_MAX) return false;
        e->muted[e->n_muted].link = link;
        e->muted[e->n_muted].tg   = tg;
        e->n_muted++;
    } else {
        for (int i = 0; i < e->n_muted; i++)
            if (e->muted[i].link == link && e->muted[i].tg == tg) {
                e->muted[i] = e->muted[--e->n_muted];
                break;
            }
    }
    mutelock_persist(e);
    /* muting the link that's talking right now: drop its buffered TX audio so the
     * carrier goes silent immediately (the idle-unkey then drops PTT). */
    if (on && e->state == ENG_TX && e->rx_link == link) {
        uint32_t playing = (link == e->cur_link) ? e->cur_tg : e->link_tg[link];
        if (playing == tg)
            radio_tx_discard(e->mgr, e->radio);
    }
    emit_ev(e, EV_LOCK, link, tg, 0, on, 0.0, "mute");
    /* Muting the TG you're currently ON (svxlink/BrandMeister) drops you back to
     * that link's home TG — don't leave the operator sitting silent on a muted
     * channel. Runs after the mute event so the tag shows muted, then home. */
    if (on && link == e->cur_link && tg == e->cur_tg) {
        engine_link_t *L = link_at(e, link);
        int sl = engine_slot_for_link(e, link);
        if (L && sl >= 0 && (L->type == SLOT_SVXLINK || L->type == SLOT_BRANDMEISTER) &&
            L->default_tg != 0 && L->default_tg != tg) {
            command_action_t sa = { .type = CMD_SELECT_TG, .slot = sl, .tg = L->default_tg };
            dispatch(e, &sa);   /* full select to home (announce + event + backend) */
        }
    }
    return true;
}

/* ---- reconnect {slot}: bounce ONE link's backend -------------------------
 * Runs the backend's stop()+start() (full worker teardown + fresh connect) on a
 * DETACHED thread so the join never stalls the main poll loop. Every backend's
 * stop() only clears its run flag + joins the worker — none free their rings /
 * eventfds — so start-after-stop re-establishes on the SAME structures (which
 * stay registered in main's poll set), and the main loop's ring/atomic access
 * during the ~1-2 s bounce is benign. A per-link guard blocks overlapping bounces. */
struct reconnect_arg {
    engine_t   *e;
    int         link;
    slot_type_t type;
    bool        reset_cert;   /* svxlink: delete the cert files during the bounce */
    reflector_t    *refl;   brandmeister_t *bm;   allstar_t *allstar;
    dstar_t        *dstar;  echolink_t *echolink; ysf_t     *ysf;
};

static void *reconnect_thread(void *p)
{
    struct reconnect_arg *a = p;
    switch (a->type) {
    case SLOT_BRANDMEISTER: brandmeister_stop(a->bm);   brandmeister_start(a->bm);   break;
    case SLOT_ALLSTAR:      allstar_stop(a->allstar);   allstar_start(a->allstar);   break;
    case SLOT_DSTAR:        dstar_stop(a->dstar);       dstar_start(a->dstar);       break;
    case SLOT_ECHOLINK:     echolink_stop(a->echolink); echolink_start(a->echolink); break;
    case SLOT_FUSION:       ysf_stop(a->ysf);           ysf_start(a->ysf);           break;
    default:                reflector_stop(a->refl);
                            if (a->reset_cert) reflector_reset_cert_files(a->refl);  /* thread down: safe */
                            reflector_start(a->refl);   break;
    }
    atomic_store(&a->e->link_bouncing[a->link], false);
    free(a);
    return NULL;
}

bool engine_api_reconnect(engine_t *e, int slot)
{
    if (!e || slot < 0 || slot >= 10) return false;
    int link = e->slot_link[slot];
    engine_link_t *L = link_at(e, link);
    if (!L) return false;

    bool expected = false;
    if (!atomic_compare_exchange_strong(&e->link_bouncing[link], &expected, true))
        return false;   /* a bounce is already in flight for this link */

    struct reconnect_arg *a = calloc(1, sizeof *a);
    if (!a) { atomic_store(&e->link_bouncing[link], false); return false; }
    a->e = e; a->link = link; a->type = L->type;
    a->refl = L->refl; a->bm = L->bm; a->allstar = L->allstar;
    a->dstar = L->dstar; a->echolink = L->echolink; a->ysf = L->ysf;

    pthread_t t;
    if (pthread_create(&t, NULL, reconnect_thread, a) != 0) {
        free(a); atomic_store(&e->link_bouncing[link], false); return false;
    }
    pthread_detach(t);
    e->used_ms = mono_ms();
    log_info("engine: reconnect %s (slot %d) — bouncing the backend", net_name_of(e, link), slot);
    return true;
}

/* Re-enroll a cert-auth svxlink link: bounce it, deleting .key/.csr/.crt while the
 * net thread is down so it re-CSRs on reconnect. Returns false for a non-svxlink /
 * authkey / unmapped slot, or if a bounce is already in flight for that link. */
bool engine_api_reset_cert(engine_t *e, int slot)
{
    if (!e || slot < 0 || slot >= 10) return false;
    int link = e->slot_link[slot];
    if (!engine_link_uses_cert(e, link)) return false;
    engine_link_t *L = &e->links[link];

    bool expected = false;
    if (!atomic_compare_exchange_strong(&e->link_bouncing[link], &expected, true))
        return false;

    struct reconnect_arg *a = calloc(1, sizeof *a);
    if (!a) { atomic_store(&e->link_bouncing[link], false); return false; }
    a->e = e; a->link = link; a->type = L->type; a->reset_cert = true; a->refl = L->refl;

    pthread_t t;
    if (pthread_create(&t, NULL, reconnect_thread, a) != 0) {
        free(a); atomic_store(&e->link_bouncing[link], false); return false;
    }
    pthread_detach(t);
    e->used_ms = mono_ms();
    log_info("engine: reset_cert %s (slot %d) — deleting cert + re-enrolling", net_name_of(e, link), slot);
    return true;
}

bool engine_api_service(engine_t *e, const char *action)
{
    power_action_t a; const char *word;
    if      (!strcmp(action, "restart"))  { a = PWR_RESTART;  word = "restart"; }
    else if (!strcmp(action, "reboot"))   { a = PWR_REBOOT;   word = "reboot"; }
    else if (!strcmp(action, "poweroff")) { a = PWR_POWEROFF; word = "power off"; }
    else return false;

    e->pwr_pending       = a;
    e->pwr_confirm_until = mono_ms() + PWR_CONFIRM_MS;
    /* Clear the channel so the operator can key up to confirm: end any inbound
     * QSO now (drop to RX). engine_on_net_audio then mutes further inbound audio
     * for the whole confirm window. */
    if (e->state == ENG_TX)
        stop_tx(e);
    char t[64];
    snprintf(t, sizeof t, "~%s requested. press P T T to confirm.", word);
    announce_text(e, t);   /* also broadcasts EV_ANNOUNCE to the dashboard */
    log_info("engine: power %s requested — awaiting RF keyup to confirm", word);
    return true;
}

power_action_t engine_take_power_action(engine_t *e)
{
    power_action_t a = e->pwr_ready;
    e->pwr_ready = PWR_NONE;
    return a;
}
