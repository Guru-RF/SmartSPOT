/* SPDX-License-Identifier: GPL-3.0-or-later */
/* See remote.h. */
#include "remote.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <opus/opus.h>

#include "emphasis.h"
#include "log.h"
#include "opus_codec.h"
#include "subaudio.h"
#include "txlevel.h"
#include "util.h"

#define RADIO        0          /* the hotspot's radio, the first one                                          */
#define WIRE_RATE    16000      /* what an operator sends: mono, one frame of 20 ms a message                  */
#define WIRE_SAMPLES 320
#define FRAME_MS     20
#define FRAME_MOST   960        /* samples of one, at 48 kHz                                                   */
#define ROOM_MS      1000       /* so much more than the time since the key went down may come: after a stall  */
#define RF_TAIL_MS   500        /* the end of a local over still comes for so long after the squelch closed    */
#define AHEAD        3          /* periods that the audio thread can have done before it hears of a key-up     */

/* Who has the channel, numbered as docs/REMOTEPTT.md does. */
typedef enum { OWNER_NONE = 0, OWNER_RF, OWNER_NET, OWNER_REMOTE, OWNER_UNIT } owner_t;
static const char *const OWNER[] = { "none", "rf", "net", "remote", "unit" };

typedef struct {
    uint16_t id;                /* 0: none                                                                     */
    bool     hear;
    uint16_t sent, heard;       /* the number of the last frame that went, and of the last one that arrived    */
    bool     told, granted;     /* what it was told last                                                       */
    owner_t  owner;
    bool     deaf;              /* what the transmitter got up to this period can be what it said itself       */
    unsigned deaf_to;
} session_t;

struct remote {
    const config_t *cfg;        /* borrowed */
    engine_t       *eng;        /* borrowed */
    radio_mgr_t    *mgr;        /* borrowed */
    remote_out_t    out;
    session_t       s[REMOTE_MAX];
    uint16_t        last_id;

    /* the key */
    session_t *holder;          /* who has it; NULL: nobody                                                    */
    bool       ending;          /* it is up, and the end of what was said is still on its way out              */
    bool       busy;            /* the engine is being told: nobody is told of what is half done               */
    bool       over;            /* the engine took it as an over (remote_over())                               */
    uint8_t    gen;             /* ... and its audio has this generation                                       */
    uint64_t   since, last;     /* it went down; the last sign of life                                         */
    uint64_t   up_at, up_by;    /* the end is out then, as far as it is known; it is over by then              */
    uint64_t   room_at;
    int        room;            /* ms that may come at once                                                    */
    int        frames, bad, extra, lost;

    /* what the operators hear of what is transmitted */
    opus_chan_t     *enc;
    bool             coded;     /* it had something already                                                    */
    bool             no_enc;    /* there is none at the rate of this sound card                                */
    bool             playing;   /* the transmitter had audio in the last period                                */
    uint8_t          whose;     /* whose it was (REMOTE_NET ...): whose_now()                                  */
    unsigned         tap_seq;
    subaudio_clear_t clear;
    emph_rx_t        voice;
    int16_t          pcm[FRAME_MOST];
    int              n;

    uint64_t rf_until;
};

/* The one that is telling the engine of its over just now (remote_over()). */
static remote_t *keying;

remote_t *remote_new(const config_t *cfg, engine_t *eng, radio_mgr_t *mgr, const remote_out_t *out)
{
    if (!cfg || !eng || !mgr || !out) return NULL;
    remote_t *r = calloc(1, sizeof *r);
    if (!r) return NULL;
    r->cfg = cfg;
    r->eng = eng;
    r->mgr = mgr;
    r->out = *out;
    return r;
}

static session_t *find(remote_t *r, uint16_t id)
{
    for (int i = 0; r && id && i < REMOTE_MAX; i++)
        if (r->s[i].id == id) return &r->s[i];
    return NULL;
}

static bool squelch(const remote_t *r)
{
    const radio_state_t *st = radio_mgr_state(r->mgr, RADIO);
    return st && st->cos_open;
}

/* ---- who has the channel ---- */

static owner_t owner_now(const remote_t *r)
{
    if (r->holder)                                  return OWNER_REMOTE;
    if (squelch(r) || engine_cos_open(r->eng))      return OWNER_RF;
    if (engine_state(r->eng) == ENG_TX)             return OWNER_NET;
    if (engine_uses(r->eng) & ENGINE_TRANSMITTING)  return OWNER_UNIT;
    return OWNER_NONE;
}

/* why: the key was taken away, and this is what took it. */
static void tell(remote_t *r, session_t *s, const char *why)
{
    owner_t owner = owner_now(r);
    bool granted = r->holder == s;
    if (!why && s->told && s->granted == granted && s->owner == owner) return;
    s->told    = true;
    s->granted = granted;
    s->owner   = owner;
    char msg[200];
    snprintf(msg, sizeof msg, "{\"type\":\"ptt\",\"ts\":%llu,\"session\":%u,\"granted\":%s,\"owner\":\"%s\"%s%s%s}",
             (unsigned long long)time(NULL) * 1000u, s->id, granted ? "true" : "false", OWNER[owner],
             why ? ",\"why\":\"" : "", why ? why : "", why ? "\"" : "");
    r->out.text(r->out.to, s->id, msg);
}

void remote_look(remote_t *r)
{
    if (!r || r->busy) return;
    for (int i = 0; i < REMOTE_MAX; i++)
        if (r->s[i].id) tell(r, &r->s[i], NULL);
}

/* Why the key cannot be taken now; NULL: it can. After a local over it can be taken at once, as the next local one can. */
static const char *not_now(const remote_t *r)
{
    unsigned u = engine_uses(r->eng);
    if (squelch(r))                                  return "busy: rf";
    if (r->holder)                                   return "busy: remote";
    if (engine_cos_open(r->eng))                     return "busy: rf";
    if (u & (ENGINE_CLOSED | ENGINE_RETUNE))         return "busy: radio";
    if (engine_state(r->eng) == ENG_TX)              return "busy: net";
    if (engine_parrot_armed(r->eng))                 return "busy: parrot";
    if (u & (ENGINE_TRANSMITTING | ENGINE_WAITING))  return "busy: unit";
    if (u & ENGINE_TUNING)                           return "busy: tuning";
    if (u & ENGINE_POWER)                            return "busy: power";
    return NULL;
}

/* ---- the key ---- */

/* The tone that goes out with it, as with what comes from the talkgroup that is selected (engine.c: ct_tone_for()). */
static int tone_now(const remote_t *r)
{
    const ctcss_config_t *c = &r->cfg->ctcss;
    char token[CFG_CTCSS_LINK + 16];
    const char *dest;
    uint32_t tg = engine_cur_tg(r->eng);
    if (!config_ctcss_soft(r->cfg, RADIO)) return 0;            /* the module's own, if it has one */
    if (c->map && tg && engine_link_id(r->eng, engine_cur_link(r->eng), token, sizeof token, &dest)) {
        int t = config_ctcss_for(c, token, tg);
        if (t) return t;
    }
    return config_ctcss_tone(r->cfg, RADIO);
}

/* engine.c, as a local over begins. One that is not from here stays as it is. */
void remote_over(uint8_t prev_gen, bool *ct_ok, bool *holding)
{
    if (!keying) return;
    keying->over = true;
    keying->gen  = (uint8_t)(prev_gen + 128);   /* neither that of the over before nor the receiver's next one */
    *ct_ok       = true;                        /* there is no carrier that a tone could be in */
    *holding     = false;                       /* ... nor a DTMF digit: it need not be held back */
}

static void squelch_to(remote_t *r, bool open)
{
    r->busy = true;
    r->over = false;
    keying = open ? r : NULL;
    engine_on_cos(r->eng, open);
    keying = NULL;
    r->busy = false;
}

static const char *take(remote_t *r, session_t *s, uint64_t now)
{
    squelch_to(r, true);
    if (!r->over) {                             /* it would have none of it */
        squelch_to(r, false);
        return "busy: radio";
    }
    r->holder = s;
    r->ending = false;
    r->since = r->last = r->room_at = now;
    r->room = ROOM_MS;
    r->frames = r->bad = r->extra = r->lost = 0;
    radio_net_level_reset(r->mgr, RADIO);       /* a voice of its own: it begins with its own level */
    radio_ptt(r->mgr, RADIO, true);
    radio_ctcss_tx(r->mgr, RADIO, tone_now(r));
    log_info("remote: session %u has the key", s->id);
    return NULL;
}

/* The key is nobody's again. why: what took it away (NULL: the operator let go); rf: the squelch is open, and the
 * engine is told of that over now. */
static void let_go(remote_t *r, const char *why, bool rf, uint64_t now)
{
    session_t *s = r->holder;
    char more[96] = "";
    if (r->bad || r->extra || r->lost)
        snprintf(more, sizeof more, ", %d not taken (no Opus of 20 ms), %d too many, %d not for the transmitter", r->bad, r->extra, r->lost);
    log_info("remote: session %u let go after %.1f s%s%s%s (%d frames%s)", s->id, (double)(now - r->since) / 1000.0,
             why ? ": " : "", why ? why : "", rf ? ", the squelch is open" : "", r->frames, more);
    r->holder  = NULL;
    r->ending  = false;
    s->deaf    = true;                          /* a period or two of it can be on their way still */
    s->deaf_to = r->tap_seq + AHEAD;
    if (engine_cos_open(r->eng) || engine_state(r->eng) == ENG_IDLE) {
        radio_ptt(r->mgr, RADIO, false);        /* what is still queued goes with it */
        radio_ctcss_tx(r->mgr, RADIO, 0);
    }                                           /* else the engine has begun something: the transmitter is its */
    squelch_to(r, false);
    if (rf) {
        r->busy = true;
        engine_on_cos(r->eng, true);
        r->busy = false;
    }
    if (why) tell(r, s, why);
    remote_look(r);
}

/* What the audio thread holds of what it took off the queue (engine.c: tx_held_ms(), in_stop_wait()): ms. What the sound
 * card has after that has the transmitter's tail. */
static uint64_t held_ms(const remote_t *r)
{
    const audio_config_t *a = &r->cfg->audio;
    int ms = (a->tx_normalize ? TXLEVEL_LOOK_MS + FRAME_MS : 0) + (a->output_delay_ms > 0 ? a->output_delay_ms : 0);
    return ms ? (uint64_t)ms + 40 : 0;
}

/* Is the end of what was said out? What is queued goes first, one frame a period, and none before the carrier is up. */
static bool through(remote_t *r, uint64_t now)
{
    if (radio_tx_pending(r->mgr, RADIO) > 0) r->up_at = now + held_ms(r);
    return now >= r->up_at || now >= r->up_by;
}

static void key_up(remote_t *r, uint64_t now)
{
    if (r->ending) return;
    r->ending = true;
    r->up_at  = r->frames ? now + held_ms(r) : now;
    r->up_by  = now + 1000 + held_ms(r) + (uint64_t)r->cfg->radios[RADIO].tx_delay_ms;
}

const char *remote_ptt(remote_t *r, uint16_t session, bool down)
{
    session_t *s = find(r, session);
    uint64_t now = mono_ms();
    if (!s) return "no session";
    if (!down) {
        if (r->holder == s) key_up(r, now);
        return NULL;
    }
    if (r->holder == s && !squelch(r)) {        /* down again before the end was out: the same over goes on */
        r->ending = false;
        r->last = now;
        return NULL;
    }
    const char *why = not_now(r);
    return why ? why : take(r, s, now);
}

bool remote_keyed(const remote_t *r) { return r && r->holder; }

/* One frame of Opus, as everybody behind it expects it? It is passed on as it is, to other people's programs too. */
static bool good(const uint8_t *p, int n)
{
    opus_int16 size[48];
    return opus_packet_parse(p, n, NULL, NULL, size, NULL) > 0 && opus_packet_get_nb_channels(p) == 1 &&
           opus_packet_get_nb_samples(p, n, WIRE_RATE) == WIRE_SAMPLES;
}

void remote_frame(remote_t *r, uint16_t session, const uint8_t *p, size_t len)
{
    session_t *s = find(r, session);
    if (!s || len < REMOTE_HEAD || p[0] != REMOTE_MAGIC || p[2] != RADIO || (p[6] | p[7] << 8) != s->id) return;
    if (r->holder != s || r->ending || squelch(r) || !engine_cos_open(r->eng)) return;     /* (remote_tick() is about to see it) */
    uint64_t now = mono_ms();
    if (p[1] == REMOTE_KEEPALIVE) r->last = now;
    if (p[1] != REMOTE_TX_AUDIO || len < REMOTE_HEAD + 2) return;
    const uint8_t *opus = p + REMOTE_HEAD + 2;
    int n = p[REMOTE_HEAD] | p[REMOTE_HEAD + 1] << 8;
    if (n < 1 || n > AH_MAX_OPUS || len != (size_t)(REMOTE_HEAD + 2 + n) || !good(opus, n)) { r->bad++; return; }
    r->room   += (int)(now - r->room_at);
    r->room_at = now;
    if (r->room > ROOM_MS) r->room = ROOM_MS;
    if (r->room < FRAME_MS) { r->extra++; return; }             /* faster than anybody speaks */
    r->room -= FRAME_MS;
    r->last  = now;
    r->frames++;
    engine_on_radio_rx(r->eng, opus, n, r->gen);
    if (radio_push_tx_audio(r->mgr, RADIO, opus, n) != 0) r->lost++;
}

/* ---- what they hear ---- */

/* Whether this one is given sound now. Who is behind gets no more until they say what they have: what does not go now
 * never goes. */
static bool gets(const remote_t *r, const session_t *s)
{
    return s->id && s->hear && s != r->holder && (uint16_t)(s->sent - s->heard) < REMOTE_AHEAD;
}

static void give(remote_t *r, session_t *s, uint8_t flags, const uint8_t *opus, int n)
{
    uint8_t f[REMOTE_HEAD + 2 + AH_MAX_OPUS];
    s->sent++;
    f[0] = REMOTE_MAGIC;
    f[1] = REMOTE_RX_AUDIO;
    f[2] = RADIO;
    f[3] = flags;
    f[4] = (uint8_t)s->sent; f[5] = (uint8_t)(s->sent >> 8);
    f[6] = (uint8_t)s->id;   f[7] = (uint8_t)(s->id >> 8);
    f[8] = (uint8_t)n;       f[9] = (uint8_t)(n >> 8);
    memcpy(f + REMOTE_HEAD + 2, opus, (size_t)n);
    r->out.binary(r->out.to, s->id, f, (size_t)(REMOTE_HEAD + 2 + n));
}

void remote_rx(remote_t *r, const uint8_t *opus, int len)
{
    if (!r || len < 1 || len > AH_MAX_OPUS) return;
    uint64_t now = mono_ms();
    if (squelch(r)) r->rf_until = now + RF_TAIL_MS;
    if (now >= r->rf_until) return;             /* a receiver that is always coded ([radio] rx_gate): nobody is there */
    for (int i = 0; i < REMOTE_MAX; i++)
        if (gets(r, &r->s[i])) give(r, &r->s[i], REMOTE_RF, opus, len);
}

bool remote_taps(const remote_t *r)
{
    for (int i = 0; r && i < REMOTE_MAX; i++)
        if (r->s[i].id && r->s[i].hear) return true;
    return false;
}

/* A coder that has nothing in it. One that is used on gives the last few ms of what it had with what it gets next: the
 * end of an over with the start of the one after it, and who spoke would hear themselves. */
static bool anew(remote_t *r, int rate)
{
    if (r->enc && !r->coded) return true;
    if (r->no_enc) return false;
    opus_chan_free(r->enc);
    r->enc    = rate / 50 <= FRAME_MOST ? opus_chan_new(rate, 20000, 5, 0) : NULL;
    r->coded  = false;
    r->no_enc = !r->enc;
    return r->enc != NULL;
}

/* Whose it is that goes out. When nobody has the channel any more, or the radio has it, there is the end of an over still on
 * its way: that is of who had it last. */
static uint8_t whose_now(remote_t *r)
{
    engine_state_t st = engine_state(r->eng);
    if (r->holder)                           r->whose = REMOTE_REMOTE;
    else if (st == ENG_TX)                   r->whose = REMOTE_NET;
    else if (st != ENG_IDLE && st != ENG_RX) r->whose = 0;
    return r->whose;
}

/* 20 ms of what is transmitted, once for everybody. */
static void tap_frame(remote_t *r, unsigned seq, int n)
{
    uint8_t opus[AH_MAX_OPUS];
    int len = 0;
    uint8_t whose = whose_now(r);
    for (int i = 0; i < REMOTE_MAX; i++) {
        session_t *s = &r->s[i];
        if (!s->deaf || (int)(seq - s->deaf_to) <= 0) continue;
        s->deaf = false;
        if (!anew(r, n * 50)) return;
    }
    for (int i = 0; i < REMOTE_MAX; i++) {
        session_t *s = &r->s[i];
        if (s->deaf || !gets(r, s)) continue;
        if (!len) len = opus_chan_encode(r->enc, r->pcm, n, opus, sizeof opus);
        r->coded = true;
        if (len < 1) return;
        give(r, s, whose, opus, len);
    }
}

void remote_tap(remote_t *r, const audio_tap_t *t, bool late)
{
    if (!r) return;
    int rate = r->cfg->audio.sample_rate, most = rate / 50;
    r->tap_seq = t->seq;
    if (!t->out || late || !remote_taps(r)) {
        r->playing = false;
        return;
    }
    if (!r->playing) {
        if (!anew(r, rate)) return;
        r->playing = true;
        r->n = 0;
        subaudio_clear_init(&r->clear, rate);
        emph_rx_init(&r->voice, rate);
    }
    /* What goes out has the voice as the module wants it, a tone and a data frame under it (audio.c). None of that is
     * for ears: the band they are in goes, and the voice is as it was before its emphasis, as a receiver has it. */
    bool flat = config_ctcss_in_use(r->cfg, RADIO), under = flat || r->cfg->subaudio.enable;
    for (int i = 0; i < t->frames;) {
        int k = most - r->n < t->frames - i ? most - r->n : t->frames - i;
        int16_t *to = r->pcm + r->n;
        memcpy(to, t->out + i, (size_t)k * sizeof *to);
        if (under) subaudio_clear_run(&r->clear, to, k, 1);
        if (flat)  emph_rx_run(&r->voice, to, k);
        i += k;
        r->n += k;
        if (r->n == most) {
            tap_frame(r, t->seq, most);
            r->n = 0;
        }
    }
}

void remote_heard(remote_t *r, uint16_t session, uint16_t number)
{
    session_t *s = find(r, session);
    if (s && (uint16_t)(number - s->heard) <= (uint16_t)(s->sent - s->heard))       /* none that was not sent */
        s->heard = number;
}

/* ---- sessions, and the clock ---- */

uint16_t remote_open(remote_t *r, bool hear)
{
    for (int i = 0; r && i < REMOTE_MAX; i++) {
        if (r->s[i].id) continue;
        do r->last_id = (uint16_t)(r->last_id % 0xFFFF + 1); while (find(r, r->last_id));
        /* (it can be the next one of who has just talked) */
        r->s[i] = (session_t){ .id = r->last_id, .hear = hear, .deaf = true, .deaf_to = r->tap_seq + AHEAD };
        log_info("remote: session %u is open%s", r->last_id, hear ? "" : ", without sound");
        return r->last_id;
    }
    return 0;
}

void remote_close(remote_t *r, uint16_t session)
{
    session_t *s = find(r, session);
    if (!s) return;
    if (r->holder == s) let_go(r, "the session is over", false, mono_ms());
    log_info("remote: session %u is over", s->id);
    memset(s, 0, sizeof *s);
}

void remote_tick(remote_t *r, uint64_t now)
{
    if (!r) return;
    if (squelch(r)) r->rf_until = now + RF_TAIL_MS;
    if (r->holder) {
        if (squelch(r))                                                        let_go(r, "rf", true, now);
        else if (!engine_cos_open(r->eng))                                     let_go(r, "rf", false, now);     /* open and closed again */
        else if (engine_uses(r->eng) & (ENGINE_CLOSED | ENGINE_RETUNE))        let_go(r, "radio", false, now);
        else if (r->ending) { if (through(r, now))                             let_go(r, NULL, false, now); }
        else if (now - r->last > REMOTE_QUIET_MS)                              let_go(r, "quiet", false, now);
        else if (now - r->since > REMOTE_TALK_MS)                              let_go(r, "time", false, now);
        if (r->holder) radio_ctcss_tx(r->mgr, RADIO, tone_now(r));             /* the selection can become another one */
    }
    remote_look(r);
}

int remote_wait_ms(const remote_t *r)
{
    if (!r) return -1;
    if (r->holder) return FRAME_MS;
    const radio_state_t *st = radio_mgr_state(r->mgr, RADIO);
    return !remote_taps(r) ? -1 : st && st->ptt ? FRAME_MS : 5 * FRAME_MS;      /* nothing begins without this loop */
}

void remote_free(remote_t *r)
{
    if (!r) return;
    if (r->holder) let_go(r, "the control port closes", false, mono_ms());
    opus_chan_free(r->enc);
    free(r);
}
