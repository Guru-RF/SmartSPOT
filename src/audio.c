#include "audio.h"
#include "ctcss.h"
#include "emphasis.h"
#include "opus_codec.h"
#include "dtmf.h"
#include "txfilter.h"
#include "voicegate.h"
#include "rxnorm.h"
#include "txlevel.h"
#include "util.h"
#include "log.h"

#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/eventfd.h>

#include <alsa/asoundlib.h>

/* Voice gate: how much from before the verdict goes out with it (a voice is
 * recognised 200..450 ms after it starts, up to a second in noise), and how many
 * of the kept blocks are coded per period until the gate has caught up. */
#define GATE_PREROLL_MS 1000
#define GATE_CATCH_UP   4
#define PRE_MAX         ((VOICEGATE_BEFORE_MS + 4) / 5)     /* blocks from before the squelch opened, at 5 ms the block */
#define PRE_SOUND       (32768.0 * 32768.0 * 3.1622777e-7)  /* -65 dBFS, as power: softer is nobody (rxnorm.c's NOBODY_DB) */

#define TAP_PERIODS     32      /* kept for a main thread that is busy elsewhere (0.6 s) */

/* One period of the two taps, as it lies in the ring. */
typedef struct {
    unsigned seq;
    int      frames;
    bool     tx;
    int      cut;               /* samples of out that did not fit the scale where they were mixed */
    int16_t  pcm[];             /* in, then (tx) out */
} tap_t;

/* Network -> RF: one level for every link (see "One level for what the links give the
 * transmitter" below). */
#define TX_RING   16            /* the frames the TX ring holds ...                          */
#define LEV_MARKS (2 * TX_RING) /* ... and where a stream begins is kept for twice as many   */

/* What is known of the station that talks, and in which opening of the squelch it said so (cos_opens). */
typedef struct {
    audio_station_t is;
    unsigned        opens;
} station_t;
#define STATION_WORDS ((sizeof(station_t) + 7) / 8)

/* Publish the tone and its level together, even when both use the same frequency. */
typedef struct {
    uint8_t tone;
    bool    announce;
} ct_tx_t;

typedef struct {
    ctcss_enc_t enc;
    txceil_t    ceil, sa_ceil;  /* room for this tone alone or with a data frame */
    double      sa_amp;
} ct_mix_t;

struct audio {
    audio_config_t  cfg;
    int             n_radios;
    int             period;             /* frames per period            */
    audio_channel_t channel[CFG_MAX_RADIOS];
    int             radio_for_ch[2];    /* ch0=L, ch1=R -> radio idx/-1 */

    opus_chan_t    *opus[CFG_MAX_RADIOS];
    frame_ring_t   *rx_ring[CFG_MAX_RADIOS];  /* encoded RX: audio -> main */
    frame_ring_t   *tx_ring[CFG_MAX_RADIOS];  /* encoded TX: main -> audio */

    bool            filter_on;                /* svxlink TX dynamics chain enabled */
    txfilter_t     *cap_filter[CFG_MAX_RADIOS];  /* RF -> network only (mic processing) */

    /* Every station equally loud on RF -> network (rxnorm.h). Audio thread only, but for
     * the switch and what it was like, for the log (in 1/100 dB; 0 in = no speech). */
    bool            norm_on;
    rxnorm_t        norm[CFG_MAX_RADIOS];
    bool            norm_over[CFG_MAX_RADIOS];   /* a new over, nothing of it was coded yet */
    _Atomic bool    norm_off[CFG_MAX_RADIOS];
    _Atomic int     norm_in[CFG_MAX_RADIOS];
    _Atomic int     norm_gain[CFG_MAX_RADIOS];

    /* RX tail: after squelch closes, keep encoding a few periods so the audio
     * already latent in the ALSA capture buffer (real speech) still reaches the
     * network instead of being cut. Audio-thread-only state. */
    int             rx_tail_n;                /* periods to flush after COS close */
    bool            cap_prev_cos[CFG_MAX_RADIOS];
    int             cap_rx_tail[CFG_MAX_RADIOS];
    /* Per-over generation, stamped on each RX frame (frame byte 0). Bumped on
     * each squelch-open; the latency-delayed content still in the ALSA buffer at
     * that instant is stamped with the PREVIOUS over's gen (cap_head periods, =
     * snd_pcm_avail), so the engine can drop a prior over's tail that drains in
     * after a fast re-key instead of relaying it. Audio-thread-only state. */
    uint8_t         cap_gen[CFG_MAX_RADIOS];  /* current (fresh-content) gen */
    int             cap_head[CFG_MAX_RADIOS]; /* periods still carrying prev gen */

    /* With the voice gate: the last blocks captured while the squelch was closed, and nothing else went on
     * (VOICEGATE_BEFORE_MS of them). The squelch line, or the main thread that passes it on, can be a little later
     * than the receiver's audio: then the beginning of the first word came in before the over did. These blocks go
     * into the gate once, ahead of the next over's first block (VG_BEFORE), and out only if a voice is heard in that
     * over. Only the sound that ran up to the squelch line, without a pause: what is quieter than -65 dBFS ends it,
     * and the receiver's usual silence before an over is not sent. Not kept across a transmission, a measurement,
     * another channel or a capture overrun, nor for a while after one, or after an over (pre_settle). Audio thread
     * only, but for rx_moved. */
    int16_t        *pre[CFG_MAX_RADIOS];      /* pre_cap blocks of `period` samples; NULL: no gate */
    int             pre_len[CFG_MAX_RADIOS][PRE_MAX];
    bool            pre_loud[CFG_MAX_RADIOS][PRE_MAX];
    int             pre_cap, pre_head[CFG_MAX_RADIOS], pre_n[CFG_MAX_RADIOS];
    int             pre_settle[CFG_MAX_RADIOS]; /* blocks still to come before one is kept */
    bool            pre_due[CFG_MAX_RADIOS];  /* a new over: they go into the gate before its first block */
    unsigned        pre_moved[CFG_MAX_RADIOS];  /* rx_moved as last seen */
    _Atomic unsigned rx_moved[CFG_MAX_RADIOS];  /* main thread: the receiver is given another channel (audio_rx_moved) */

    _Atomic bool    ptt[CFG_MAX_RADIOS];      /* carrier keyed -> suppress RX */
    _Atomic bool    tx_on[CFG_MAX_RADIOS];    /* feed decoded audio to DAC    */
    _Atomic bool    cos[CFG_MAX_RADIOS];
    _Atomic unsigned cos_opens[CFG_MAX_RADIOS]; /* squelch openings counted: a close + open
                                                 * between two periods is a new over, too */
    _Atomic unsigned tx_drop[CFG_MAX_RADIOS]; /* drop the queued TX frames up to this one (abort), counted
                                               * as tx_in counts them: what is handed over later plays */
    _Atomic int     gate[CFG_MAX_RADIOS];     /* rx_gate_t */

    /* Announce clip: main renders PCM, the audio thread plays it into the TX
     * path (gated by tx_on so the tx_delay is honoured). ann_buf is resized
     * only by audio_announce_play(), which refuses while a clip is active. */
    int16_t        *ann_buf[CFG_MAX_RADIOS];
    int             ann_cap[CFG_MAX_RADIOS];  /* allocated samples           */
    _Atomic int     ann_len[CFG_MAX_RADIOS];  /* clip length in samples      */
    _Atomic int     ann_pos[CFG_MAX_RADIOS];  /* audio-thread play cursor    */
    _Atomic bool    ann_active[CFG_MAX_RADIOS];

    /* The test tone. tone_run: the one the main thread wants, its number and, in the two lowest bits, its tone_t
     * (0 = none); tone_over: the last one whose time was up. Where it is in it, only the audio thread knows. */
    unsigned        tone_no[CFG_MAX_RADIOS];    /* main thread */
    _Atomic unsigned tone_run[CFG_MAX_RADIOS];
    _Atomic unsigned tone_over[CFG_MAX_RADIOS];
    _Atomic int     tone_most[CFG_MAX_RADIOS];  /* samples */
    unsigned        tone_is[CFG_MAX_RADIOS];    /* audio thread: the one that tone_pos is of */
    int             tone_pos[CFG_MAX_RADIOS];   /* audio thread */

    /* Mixed announce clip (TG follow-ID): SUMMED under the network feed at
     * ann_mix_gain instead of replacing it. ann_mix_pct is the engine's target
     * gain (50 while a feed frame plays; 100 once the feed ends); ann_mix_gain
     * is the audio thread's ramped current value. */
    int16_t        *ann_mix_buf[CFG_MAX_RADIOS];
    int             ann_mix_cap[CFG_MAX_RADIOS];
    _Atomic int     ann_mix_len[CFG_MAX_RADIOS];
    _Atomic int     ann_mix_pos[CFG_MAX_RADIOS];
    _Atomic bool    ann_mix_active[CFG_MAX_RADIOS];
    _Atomic int     ann_mix_pct[CFG_MAX_RADIOS];   /* target gain %, engine-set */
    float           ann_mix_gain[CFG_MAX_RADIOS];  /* audio-thread ramped current (seeded at pos 0) */

    /* RX level metering for the input auto-tune (#09#): peak |sample| since
     * the last audio_meter_enable(). Updated only while metering is on. */
    _Atomic bool    meter_on[CFG_MAX_RADIOS];
    _Atomic int     meter_peak[CFG_MAX_RADIOS];

    /* RX level for the Radio page: while somebody looks (level_on), the peak,
     * the sum of squares and the clipped samples since the last reading. */
    _Atomic bool     level_on[CFG_MAX_RADIOS];
    _Atomic int      level_peak[CFG_MAX_RADIOS];
    _Atomic int      level_clip[CFG_MAX_RADIOS];
    _Atomic uint64_t level_sum[CFG_MAX_RADIOS];
    _Atomic unsigned level_n[CFG_MAX_RADIOS];

    /* RX calibration: the main thread asks for a measurement by its number (0 = none), the
     * audio thread begins it and says so; the meter is made before it is first asked for. */
    calmeter_t     *cal[CFG_MAX_RADIOS];
    unsigned        cal_no[CFG_MAX_RADIOS];     /* main thread: the last one asked for */
    _Atomic unsigned cal_want[CFG_MAX_RADIOS];
    _Atomic unsigned cal_have[CFG_MAX_RADIOS];
    _Atomic unsigned cal_beats;
    bool            cal_over[CFG_MAX_RADIOS];   /* audio thread: this over was measured: it stays here */
    bool            cal_old[CFG_MAX_RADIOS];    /* audio thread: so was the one before, whose end is still to come */
    bool            cal_fresh[CFG_MAX_RADIOS];  /* audio thread: nothing of this over was measured yet */

    /* The taps: ring and scratch are made before they are first asked for, and stay. */
    frame_ring_t   *tap_ring[CFG_MAX_RADIOS];
    tap_t          *tap_put[CFG_MAX_RADIOS];    /* audio thread */
    tap_t          *tap_got[CFG_MAX_RADIOS];    /* main thread  */
    unsigned        tap_seq[CFG_MAX_RADIOS];    /* audio thread */
    atomic_bool     tap_on[CFG_MAX_RADIOS];

    /* Voice gate on RF -> network (voicegate.h); NULL = off. Audio thread only. */
    voicegate_t    *vgate[CFG_MAX_RADIOS];
    unsigned        cap_opens[CFG_MAX_RADIOS]; /* cos_opens as last seen            */
    bool            cap_digit[CFG_MAX_RADIOS]; /* inside a DTMF digit               */
    bool            cap_sent[CFG_MAX_RADIOS];  /* a frame with cap_gen went out     */
    struct {                                   /* what it made of this over: for the main thread */
        atomic_bool voice;
        _Atomic int blocks, lost, loud, noise, tones, best, need;
    } gate_says[CFG_MAX_RADIOS];

    /* auto-duck (VAD gate): audio-thread-only. 1.0 = full, auto_duck_pct/100 = ducked. */
    float           duck_gain[CFG_MAX_RADIOS];
    bool            duck_speech[CFG_MAX_RADIOS];

    /* output-delay line + end-trim. delay_buf/delay_pos are audio-thread-only;
     * tx_trim is the engine's request to silence the most-recent N samples
     * (the squelch tail) just before they leave the delay line for the DAC. */
    int16_t        *delay_buf[CFG_MAX_RADIOS];
    int             delay_n;                   /* delay length in samples (0 = disabled) */
    int             delay_pos[CFG_MAX_RADIOS];
    _Atomic int     tx_trim[CFG_MAX_RADIOS];
    bool            tx_was_on[CFG_MAX_RADIOS]; /* audio-thread: flush delay line on a fresh over */
    bool            tx_ended[CFG_MAX_RADIOS];  /* audio-thread: the end was trimmed, and no frame came since */
    int             play_cut[CFG_MAX_RADIOS];  /* audio-thread: samples of this period that the mix below had to
                                                * cut at the end of the scale (for the tap, and for nothing else) */

    /* One level for every link, network -> RF, with its look-ahead (txlevel.h); NULL: [tx] normalize
     * is off. The switch is the main thread's. So is where a new stream begins: a mark beside the
     * first frame of it, frame k's in lev_mark[k % LEV_MARKS], written before the frame is pushed
     * and read after it is popped (the ring's release and acquire order the two; LEV_MARKS is twice
     * the ring, so a mark is read long before its place is written again). Frames are counted from
     * 1 on both sides. */
    txlevel_t      *lev[CFG_MAX_RADIOS];       /* audio thread */
    bool            lev_was[CFG_MAX_RADIOS];   /* audio thread: it was on for the last block */
    uint64_t        tx_out[CFG_MAX_RADIOS];    /* audio thread: frames taken off the ring   */
    uint64_t        tx_in[CFG_MAX_RADIOS];     /* main thread: frames handed over           */
    bool            lev_next[CFG_MAX_RADIOS];  /* main thread: the next one begins a stream */
    bool            lev_mark[CFG_MAX_RADIOS][LEV_MARKS];
    _Atomic bool    lev_off[CFG_MAX_RADIOS];
    txceil_t        ceil;                      /* [tx] limit_db, on everything transmitted  */

    /* Sub-audible tones in software (ctcss.h), and the voice while the module passes the audio flat for them
     * (emphasis.h). What is wanted is the main thread's, the rest the audio thread's. */
    ctcss_det_t    *ct_det[CFG_MAX_RADIOS];
    ct_mix_t        ct_mix[CFG_MAX_RADIOS][2];  /* traffic, standalone announcements */
    bool            ct_announce[CFG_MAX_RADIOS];
    emph_rx_t       voice_rx[CFG_MAX_RADIOS], voice_pre[CFG_MAX_RADIOS];  /* what is received, and what is kept from before an over */
    emph_tx_t       voice_tx[CFG_MAX_RADIOS];
    bool            voice_rx_is[CFG_MAX_RADIOS], voice_tx_is[CFG_MAX_RADIOS];  /* it ran on the last block */
    bool            ct_fresh[CFG_MAX_RADIOS];   /* a new over: nothing of it was heard yet */
    int             ct_told[CFG_MAX_RADIOS];    /* ct_heard as it was stored last */
    _Atomic uint64_t ct_want[CFG_MAX_RADIOS];

    /* A data frame under the voice (subaudio.h). What it says is the main thread's: three words, and a count that is
     * odd while they are written. The rest is the audio thread's. */
    bool            sa_on[CFG_MAX_RADIOS];      /* [subaudio] enable, and a rate it can be made in */
    subaudio_enc_t  sa_enc[CFG_MAX_RADIOS];
    subaudio_clear_t sa_clear[CFG_MAX_RADIOS];
    bool            sa_clear_is[CFG_MAX_RADIOS];    /* it ran on the last block */
    txceil_t        sa_ceil[CFG_MAX_RADIOS];  /* speech ceiling with room for data alone */
    _Atomic unsigned sa_seq[CFG_MAX_RADIOS];
    _Atomic uint64_t sa_word[CFG_MAX_RADIOS][3];
    _Atomic bool    sa_have[CFG_MAX_RADIOS];

    /* A station's own data frame, on what is received ([subaudio] input). NULL: it is not looked for, and nothing below
     * is used. What is known goes to the main thread as words, with a count that is odd while they are written; the
     * rest is the audio thread's. */
    subaudio_dec_t *st_dec[CFG_MAX_RADIOS];
    station_t       st[CFG_MAX_RADIOS];
    subaudio_clear_t st_clear[CFG_MAX_RADIOS];  /* what takes the frame off the sound that goes on, */
    uint8_t         st_gen[CFG_MAX_RADIOS];     /* and the over it ran on last */
    _Atomic unsigned st_seq[CFG_MAX_RADIOS];
    _Atomic uint64_t st_word[CFG_MAX_RADIOS][STATION_WORDS];
    _Atomic uint64_t ct_heard[CFG_MAX_RADIOS]; /* COS opening in the high word, confirmed tone in the low */
    _Atomic ct_tx_t ct_tx[CFG_MAX_RADIOS];
    _Atomic bool    ct_flat[CFG_MAX_RADIOS];   /* the module passes the audio flat */

    int             rx_eventfd;

    /* DTMF (audio thread decodes; main consumes digits) */
    bool            dtmf_enabled;
    dtmf_t          dtmf[CFG_MAX_RADIOS];
    frame_ring_t   *digit_ring;     /* [radio_idx, digit] 2-byte frames */
    int             digit_eventfd;

    snd_pcm_t      *cap;
    snd_pcm_t      *play;

    pthread_t       thread;
    bool            running;
    _Atomic bool    stop;

    /* scratch (audio thread only) */
    int16_t        *capbuf;     /* period*2 interleaved */
    int16_t        *playbuf;    /* period*2 interleaved */
    int16_t        *silence;    /* ... the same, and nothing in it: the cushion of the playback */
    unsigned        play_xruns; /* times the playback ran dry, not in the log yet */
    uint64_t        play_xrun_ms;   /* when the log was last told */
    int16_t        *mono;       /* period mono scratch  */
    uint8_t         pkt[AH_MAX_OPUS];
};

audio_t *audio_new(const audio_config_t *acfg, const audio_layout_t *layout)
{
    audio_t *a = calloc(1, sizeof *a);
    if (!a)
        return NULL;
    a->cfg      = *acfg;
    for (int i = 0; i < CFG_MAX_RADIOS; i++) a->duck_gain[i] = 1.0f;  /* start un-ducked */
    a->delay_n  = acfg->output_delay_ms > 0 ? acfg->output_delay_ms * (acfg->sample_rate / 1000) : 0;
    a->n_radios = layout->n_radios;
    a->period   = acfg->period_frames;
    if (a->period > 0 && acfg->sample_rate > 0) {   /* as the gate counts its room for them (voicegate.c) */
        int ms10 = (int)((long)a->period * 10000 / acfg->sample_rate);
        a->pre_cap = ms10 > 0 ? (VOICEGATE_BEFORE_MS * 10 + ms10 - 1) / ms10 : 0;
        if (a->pre_cap > PRE_MAX) a->pre_cap = PRE_MAX;
    }
    a->rx_tail_n = acfg->buffer_periods + 1;   /* flush the ALSA-buffered tail past COS close */
    if (a->rx_tail_n < 2) a->rx_tail_n = 2;
    a->rx_eventfd = eventfd(0, EFD_NONBLOCK);
    a->radio_for_ch[0] = a->radio_for_ch[1] = -1;
    a->dtmf_enabled = layout->dtmf_enabled;
    a->digit_eventfd = -1;   /* stays -1 when DTMF is disabled */
    a->norm_on  = layout->normalize;
    txceil_init(&a->ceil, acfg->tx_limit_db);

    for (int r = 0; r < a->n_radios; r++) {
        a->channel[r] = layout->channel[r];
        atomic_init(&a->gate[r], layout->gate[r]);
        atomic_init(&a->ptt[r], false);
        atomic_init(&a->tx_on[r], false);
        atomic_init(&a->cos[r], false);
        atomic_init(&a->cos_opens[r], 0);
        atomic_init(&a->level_on[r], false);
        atomic_init(&a->tx_drop[r], 0);
        atomic_init(&a->ann_len[r], 0);
        atomic_init(&a->ann_pos[r], 0);
        atomic_init(&a->ann_active[r], false);
        atomic_init(&a->tone_run[r], 0);
        atomic_init(&a->tone_over[r], 0);
        atomic_init(&a->tone_most[r], 0);
        atomic_init(&a->meter_on[r], false);
        atomic_init(&a->meter_peak[r], 0);
        atomic_init(&a->tx_trim[r], 0);
        atomic_init(&a->norm_off[r], false);
        atomic_init(&a->norm_in[r], 0);
        atomic_init(&a->norm_gain[r], 0);
        rxnorm_init(&a->norm[r], acfg->sample_rate, acfg->normalize_target_db, acfg->normalize_max_gain_db);
        atomic_init(&a->ct_want[r], 0);
        atomic_init(&a->ct_heard[r], 0);
        atomic_init(&a->ct_tx[r], (ct_tx_t){0});
        atomic_init(&a->ct_flat[r], false);
        emph_rx_init(&a->voice_rx[r], acfg->sample_rate);
        emph_rx_init(&a->voice_pre[r], acfg->sample_rate);
        emph_tx_init(&a->voice_tx[r], acfg->sample_rate);
        atomic_init(&a->sa_seq[r], 0);
        atomic_init(&a->sa_have[r], false);
        for (int w = 0; w < 3; w++)
            atomic_init(&a->sa_word[r][w], 0);
        if (r == 0 && layout->subaudio) {
            a->sa_on[r] = subaudio_enc_init(&a->sa_enc[r], acfg->sample_rate,
                                            layout->subaudio_level_db < 0.0f ? layout->subaudio_level_db : -30.0f);
            if (!a->sa_on[r]) {
                log_warn("audio: no data frame can be made under the voice at %d Hz", acfg->sample_rate);
            } else {
                double alone = a->sa_enc[r].peak;
                a->sa_ceil[r] = txceil_reserve(&a->ceil, &alone);
                subaudio_clear_init(&a->sa_clear[r], acfg->sample_rate);
            }
        }
        const float levels[] = {
            layout->ctcss_level_db < 0.0f ? layout->ctcss_level_db : -16.0f,
            layout->ctcss_announce_level_db < 0.0f ? layout->ctcss_announce_level_db : -24.0f,
        };
        for (int i = 0; i < 2; i++) {
            ct_mix_t *mix = &a->ct_mix[r][i];
            ctcss_enc_init(&mix->enc, acfg->sample_rate, levels[i]);
            mix->ceil = txceil_reserve(&a->ceil, &mix->enc.amp);
            if (a->sa_on[r]) {
                /* Budget each mix independently so an announcement cannot reduce the data level on traffic. */
                subaudio_enc_t data = a->sa_enc[r];
                double both = mix->enc.amp + data.peak;
                mix->sa_ceil = txceil_reserve(&a->ceil, &both);
                subaudio_enc_peak(&data, both - mix->enc.amp);
                mix->sa_amp = data.amp;
            }
        }
        atomic_init(&a->st_seq[r], 0);
        for (size_t w = 0; w < STATION_WORDS; w++)
            atomic_init(&a->st_word[r][w], 0);
        if (r == 0 && layout->subaudio_input) {
            a->st_dec[r] = subaudio_dec_new(acfg->sample_rate);
            subaudio_clear_init(&a->st_clear[r], acfg->sample_rate);
            if (a->st_dec[r])
                log_info("audio: listening for a station's own data frame under its voice; it is not sent on (docs/SUBAUDIO.md)");
            else
                log_warn("audio: no station's data frame can be read at %d Hz: [subaudio] input does nothing", acfg->sample_rate);
        }
        a->ct_det[r] = ctcss_det_new(acfg->sample_rate, a->period);    /* NULL: no tone is ever heard */
        if (!a->ct_det[r])
            log_warn("audio: no CTCSS tone can be found in %d Hz in periods of %d", acfg->sample_rate, a->period);
        atomic_init(&a->lev_off[r], false);         /* on unless somebody switches it off */
        if (acfg->tx_normalize) {
            a->lev[r] = txlevel_new(acfg->sample_rate, a->period, acfg->normalize_target_db,
                                    acfg->tx_normalize_max_gain_db);
            if (!a->lev[r]) {
                log_error("audio: no memory for the level of what is transmitted, radio %d", r);
                audio_free(a);
                return NULL;
            }
        }
        if (a->delay_n > 0) {
            a->delay_buf[r] = calloc((size_t)a->delay_n, sizeof(int16_t));
            if (!a->delay_buf[r]) {
                log_error("audio: delay buffer alloc failed for radio %d", r);
                audio_free(a);
                return NULL;
            }
        }
        int ch = (layout->channel[r] == AUDIO_CH_RIGHT) ? 1 : 0;
        a->radio_for_ch[ch] = r;

        a->opus[r] = opus_chan_new(acfg->sample_rate, acfg->opus_bitrate,
                                   acfg->opus_complexity, (int)acfg->opus_application);
        /* +1 = per-frame gen byte; the gate hands over what it kept all at once */
        a->rx_ring[r] = frame_ring_new(layout->voice_gate ? 64 : 16, AH_MAX_OPUS + 1);
        a->cap_sent[r] = true;              /* the engine begins with "heard 0": the first over is 1 */
        if (layout->voice_gate) {
            a->vgate[r] = voicegate_new(acfg->sample_rate, a->period, GATE_PREROLL_MS);
            if (a->vgate[r] && a->pre_cap > 0) {
                a->pre[r] = calloc((size_t)a->pre_cap * (size_t)a->period, sizeof *a->pre[r]);
                a->pre_settle[r] = a->pre_cap;      /* not the first moments of the sound card */
            }
            if (!a->vgate[r] || (a->pre_cap > 0 && !a->pre[r])) {  /* never run on without the guard that was asked for */
                log_error("audio: the voice gate cannot work with %d Hz in periods of %d",
                          acfg->sample_rate, a->period);
                audio_free(a);
                return NULL;
            }
        }
        a->tx_ring[r] = frame_ring_new(TX_RING, AH_MAX_OPUS);
        if (acfg->tx_filter_chain) {        /* svxlink dynamics chain on RF -> network */
            a->filter_on = true;
            a->cap_filter[r] = txfilter_new(acfg->sample_rate);
        }
        if (!a->opus[r] || !a->rx_ring[r] || !a->tx_ring[r]) {
            log_error("audio: alloc failed for radio %d", r);
            audio_free(a);
            return NULL;
        }
    }

    if (a->dtmf_enabled) {
        a->digit_ring = frame_ring_new(32, 2);
        a->digit_eventfd = eventfd(0, EFD_NONBLOCK);
        if (!a->digit_ring || a->digit_eventfd < 0) {
            audio_free(a);
            return NULL;
        }
        for (int r = 0; r < a->n_radios; r++)
            dtmf_init(&a->dtmf[r], acfg->sample_rate);
    }

    a->capbuf  = malloc(sizeof(int16_t) * (size_t)a->period * 2);
    a->playbuf = malloc(sizeof(int16_t) * (size_t)a->period * 2);
    a->silence = calloc((size_t)a->period * 2, sizeof(int16_t));
    a->mono    = malloc(sizeof(int16_t) * (size_t)a->period);
    if (!a->capbuf || !a->playbuf || !a->silence || !a->mono || a->rx_eventfd < 0) {
        audio_free(a);
        return NULL;
    }
    return a;
}

static int configure_pcm(snd_pcm_t *pcm, const audio_config_t *cfg, const char *tag)
{
    snd_pcm_hw_params_t *hw;
    snd_pcm_hw_params_alloca(&hw);
    snd_pcm_hw_params_any(pcm, hw);

    int err;
    if ((err = snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0 ||
        (err = snd_pcm_hw_params_set_format(pcm, hw, SND_PCM_FORMAT_S16_LE)) < 0 ||
        (err = snd_pcm_hw_params_set_channels(pcm, hw, 2)) < 0) {
        log_error("audio: %s hw params (access/format/channels): %s", tag, snd_strerror(err));
        return -1;
    }
    unsigned int rate = (unsigned int)cfg->sample_rate;
    if ((err = snd_pcm_hw_params_set_rate_near(pcm, hw, &rate, 0)) < 0) {
        log_error("audio: %s set_rate: %s", tag, snd_strerror(err));
        return -1;
    }
    if (rate != (unsigned int)cfg->sample_rate)
        log_warn("audio: %s rate %u differs from requested %d (plug should resample)",
                 tag, rate, cfg->sample_rate);
    snd_pcm_uframes_t period = (snd_pcm_uframes_t)cfg->period_frames;
    if ((err = snd_pcm_hw_params_set_period_size_near(pcm, hw, &period, 0)) < 0) {
        log_error("audio: %s set_period: %s", tag, snd_strerror(err));
        return -1;
    }
    snd_pcm_uframes_t buffer = period * (snd_pcm_uframes_t)cfg->buffer_periods;
    if ((err = snd_pcm_hw_params_set_buffer_size_near(pcm, hw, &buffer)) < 0) {
        log_error("audio: %s set_buffer: %s", tag, snd_strerror(err));
        return -1;
    }
    if ((err = snd_pcm_hw_params(pcm, hw)) < 0) {
        log_error("audio: %s hw_params apply: %s", tag, snd_strerror(err));
        return -1;
    }

    snd_pcm_sw_params_t *sw;
    snd_pcm_sw_params_alloca(&sw);
    snd_pcm_sw_params_current(pcm, sw);
    snd_pcm_sw_params_set_avail_min(pcm, sw, period);
    snd_pcm_sw_params_set_start_threshold(pcm, sw, period);
    if ((err = snd_pcm_sw_params(pcm, sw)) < 0) {
        log_error("audio: %s sw_params: %s", tag, snd_strerror(err));
        return -1;
    }
    log_info("audio: %s opened (rate=%u period=%lu buffer=%lu)", tag, rate,
             (unsigned long)period, (unsigned long)buffer);
    return 0;
}

/* Recover a stream after an xrun/suspend. Returns 0 if usable. */
static int xrun_recover(snd_pcm_t *pcm, int err)
{
    if (err == -EPIPE) {
        snd_pcm_prepare(pcm);
        return 0;
    }
    if (err == -ESTRPIPE) {
        int e;
        while ((e = snd_pcm_resume(pcm)) == -EAGAIN) {
            struct timespec ts = { 0, 10 * 1000000 };
            nanosleep(&ts, NULL);
        }
        if (e < 0)
            snd_pcm_prepare(pcm);
        return 0;
    }
    return err;
}

/* Code one block and hand it to the main thread. */
static void send_block(audio_t *a, int r, int16_t *pcm, int frames, uint8_t gen)
{
    /* SUBAUDIO-INPUT */
    if (a->st_dec[r]) {                     /* a station's own frame stops here: nobody this goes to gets it */
        if (gen != a->st_gen[r]) {          /* another over */
            a->st_gen[r] = gen;
            subaudio_clear_init(&a->st_clear[r], a->cfg.sample_rate);
        }
        subaudio_clear_run(&a->st_clear[r], pcm, frames, 1);
    }
    /* SUBAUDIO-INPUT */

    if (a->filter_on && a->cap_filter[r])   /* svxlink TX chain (RF -> network) */
        txfilter_process_s16(a->cap_filter[r], pcm, frames);

    /* The last thing before the codec, so every link gets the same; who listens to the
     * receiver here (the gate, the digits, the meters) has had the block before. */
    if (a->norm_on && !atomic_load(&a->norm_off[r])) {
        if (a->norm_over[r] && gen == a->cap_gen[r]) {  /* not for the end of the over before */
            a->norm_over[r] = false;
            rxnorm_over(&a->norm[r]);
        }
        rxnorm_block(&a->norm[r], pcm, frames);
        float in = 0.0f, gain = 0.0f;
        rxnorm_told(&a->norm[r], &in, &gain);
        atomic_store(&a->norm_in[r], (int)lrintf(in * 100.0f));
        atomic_store(&a->norm_gain[r], (int)lrintf(gain * 100.0f));
    }

    int n = opus_chan_encode(a->opus[r], pcm, frames, a->pkt, (int)sizeof a->pkt);
    if (n > 0) {
        uint8_t frame[AH_MAX_OPUS + 1];
        frame[0] = gen;                       /* per-over generation */
        memcpy(frame + 1, a->pkt, (size_t)n);
        if (frame_ring_push(a->rx_ring[r], frame, (size_t)n + 1) == 0) {
            uint64_t one = 1;
            a->cap_sent[r] = true;
            if (write(a->rx_eventfd, &one, sizeof one) < 0) { /* non-fatal */ }
        }
        /* ring full -> drop oldest by skipping (consumer is main; it keeps up) */
    }
}

/* The level of one block, for who looks at the Radio page. */
static void level_block(audio_t *a, int r, const int16_t *pcm, int frames)
{
    int pk = 0, clip = 0;
    uint64_t sum = 0;
    for (int i = 0; i < frames; i++) {
        int v = pcm[i] < 0 ? -(int)pcm[i] : pcm[i];
        if (v > pk) pk = v;
        if (v >= 32700) clip++;
        sum += (uint64_t)((int64_t)v * v);
    }
    int old = atomic_load(&a->level_peak[r]);
    while (pk > old && !atomic_compare_exchange_weak(&a->level_peak[r], &old, pk)) { }
    atomic_fetch_add(&a->level_clip[r], clip);
    atomic_fetch_add(&a->level_sum[r], sum);
    atomic_fetch_add(&a->level_n[r], (unsigned)frames);
}

/* Which measurement runs on this radio, begun when it is a new one. */
static bool cal_now(audio_t *a, int r)
{
    unsigned want = atomic_load(&a->cal_want[r]);
    if (want && want != atomic_load(&a->cal_have[r])) {
        calmeter_begin(a->cal[r]);
        a->cal_fresh[r] = true;
        atomic_store(&a->cal_have[r], want);
    }
    return want != 0;
}

static void gate_tell(audio_t *a, int r)
{
    const voicegate_tally_t *t = voicegate_tally(a->vgate[r]);
    atomic_store(&a->gate_says[r].voice,  voicegate_open(a->vgate[r]));
    atomic_store(&a->gate_says[r].blocks, t->blocks);
    atomic_store(&a->gate_says[r].lost,   t->lost);
    atomic_store(&a->gate_says[r].loud,   t->loud);
    atomic_store(&a->gate_says[r].noise,  t->noise);
    atomic_store(&a->gate_says[r].tones,  t->tones);
    atomic_store(&a->gate_says[r].best,   t->best);
    atomic_store(&a->gate_says[r].need,   t->need);
}

/* What was kept from before the squelch opened is not for the next over, nor what comes in the next moments. */
static void before_forget(audio_t *a, int r)
{
    a->pre_n[r] = 0;
    a->pre_due[r] = false;
    a->pre_settle[r] = a->pre_cap;
}

/* A block of channel `ch` while the squelch is closed: the newest pre_cap of them are kept. */
static void before_keep(audio_t *a, int r, int ch, int frames, bool cal)
{
    unsigned moved = atomic_load(&a->rx_moved[r]);
    if (cal || moved != a->pre_moved[r]) {          /* measured, or of another channel */
        a->pre_moved[r] = moved;
        before_forget(a, r);
        return;
    }
    if (a->pre_settle[r] > 0) {
        a->pre_settle[r]--;
        return;
    }
    if (frames > a->period) frames = a->period;
    if (a->pre_n[r] == a->pre_cap) {                /* the oldest goes */
        a->pre_head[r] = (a->pre_head[r] + 1) % a->pre_cap;
        a->pre_n[r]--;
    }
    int s = (a->pre_head[r] + a->pre_n[r]) % a->pre_cap;
    int16_t *to = a->pre[r] + (size_t)s * (size_t)a->period;
    double sum = 0.0, sq = 0.0;
    for (int i = 0; i < frames; i++)
        to[i] = a->capbuf[2 * i + ch];
    if (atomic_load(&a->ct_flat[r]))        /* as the over it may become the beginning of (voice_block()) */
        emph_rx_run(&a->voice_pre[r], to, frames);
    for (int i = 0; i < frames; i++) {
        sum += to[i];
        sq  += (double)to[i] * to[i];
    }
    a->pre_len[r][s] = frames;
    a->pre_loud[r][s] = frames > 0 && sq / frames - (sum / frames) * (sum / frames) > PRE_SOUND;   /* without the card's offset */
    a->pre_n[r]++;
}

/* The over's first block is on its way into the gate: the sound that ran up to it goes in first, once. Not when a
 * DTMF pair is in it: the decoder, which has never heard these blocks, could not withhold that digit's beginning. */
static void before_replay(audio_t *a, int r)
{
    int from = a->pre_n[r];
    while (from > 0 && a->pre_loud[r][(a->pre_head[r] + from - 1) % a->pre_cap])
        from--;
    if (a->dtmf_enabled && from < a->pre_n[r]) {
        dtmf_t d;                           /* one of its own: the digits told and the receiver's decoder stay as they are */
        dtmf_init(&d, a->cfg.sample_rate);
        for (int k = from; k < a->pre_n[r]; k++) {
            int s = (a->pre_head[r] + k) % a->pre_cap;
            bool tone = false;
            dtmf_process(&d, a->pre[r] + (size_t)s * (size_t)a->period, a->pre_len[r][s], &tone);
            if (tone)
                from = a->pre_n[r];
        }
    }
    for (int k = from; k < a->pre_n[r]; k++) {
        int s = (a->pre_head[r] + k) % a->pre_cap;
        voicegate_push(a->vgate[r], a->pre[r] + (size_t)s * (size_t)a->period, a->pre_len[r][s], VG_BEFORE);
    }
    a->pre_n[r] = 0;
    a->pre_due[r] = false;
}

/* No tone is there: the squelch is closed, or the radio transmits. The next over begins with nothing heard. */
static void ct_none(audio_t *a, int r)
{
    a->ct_fresh[r] = true;
    if (a->ct_told[r]) {
        a->ct_told[r] = 0;
        atomic_store(&a->ct_heard[r], 0);
    }
}

/* A block of an over, in a->mono, as the sound card gave it: which of the wanted tones is in it. */
static void ct_block(audio_t *a, int r, int frames, bool old)
{
    ctcss_det_t *d = a->ct_det[r];
    if (d) {
        ctcss_det_want(d, atomic_load(&a->ct_want[r]));
        if (a->ct_fresh[r]) {
            a->ct_fresh[r] = false;
            ctcss_det_reset(d);
            if (a->ct_told[r]) {
                a->ct_told[r] = 0;
                atomic_store(&a->ct_heard[r], 0);
            }
        }
        if (!old) {                         /* not what was still on its way from the over before */
            int heard = ctcss_det_push(d, a->mono, frames);
            if (heard != a->ct_told[r]) {
                uint64_t one = 1;
                a->ct_told[r] = heard;
                atomic_store(&a->ct_heard[r], ((uint64_t)a->cap_opens[r] << 32) | (unsigned)heard);
                if (write(a->rx_eventfd, &one, sizeof one) < 0) { /* non-fatal */ }
            }
        }
    }
}

/* The same block, after that: while the module passes the audio flat, the voice without the band of the tones and with
 * its de-emphasis. */
static void voice_block(audio_t *a, int r, int frames)
{
    bool flat = atomic_load(&a->ct_flat[r]);
    if (flat) {
        if (!a->voice_rx_is[r])
            emph_rx_init(&a->voice_rx[r], a->cfg.sample_rate);
        emph_rx_run(&a->voice_rx[r], a->mono, frames);
    }
    a->voice_rx_is[r] = flat;
}

/* ---- a station's own data frame ([subaudio] input, docs/SUBAUDIO.md) ---- */

/* What is known now, for the main thread (audio_station()). */
static void station_tell(audio_t *a, int r)
{
    uint64_t w[STATION_WORDS] = { 0 }, one = 1;
    memcpy(w, &a->st[r], sizeof a->st[r]);
    atomic_fetch_add(&a->st_seq[r], 1);
    for (size_t i = 0; i < STATION_WORDS; i++)
        atomic_store(&a->st_word[r][i], w[i]);
    atomic_fetch_add(&a->st_seq[r], 1);
    if (write(a->rx_eventfd, &one, sizeof one) < 0) { /* non-fatal */ }
}

/* That opening of the squelch is over: who talks in the next one is somebody else until it says who it is. */
static void station_forget(audio_t *a, int r)
{
    if (!a->st[r].is.frames)
        return;
    a->st[r].is = (audio_station_t){ .total = a->st[r].is.total };
    station_tell(a, r);
}

/* The radio transmits: it hears nobody, and what it hears after that does not follow on from what it heard before. */
static void station_off(audio_t *a, int r)
{
    if (!a->st_dec[r])
        return;
    subaudio_dec_reset(a->st_dec[r]);
    station_forget(a, r);
}

/* A block of channel `ch` as the sound card gave it, also while the squelch is closed, so that a frame is whole when the
 * squelch opened late. After process_capture() has looked at the squelch, and before it takes one block off the tail. */
static void station_listen(audio_t *a, int r, int ch, int frames)
{
    subaudio_heard_t h;
    station_t       *st = &a->st[r];
    if (!a->st_dec[r])
        return;
    bool got  = subaudio_dec_run(a->st_dec[r], a->capbuf + ch, frames, 2, &h);
    bool over = a->cap_prev_cos[r] || a->cap_rx_tail[r] > 0;
    if (!over || st->opens != a->cap_opens[r])
        station_forget(a, r);
    st->opens = a->cap_opens[r];
    if (!got || !over || a->cap_head[r] > 0)    /* noise, or whom the squelch keeps out; or the end of the over before */
        return;
    if (strcmp(st->is.call, h.call)) {          /* the first one, or another station: what the one before said is not of it */
        st->is = (audio_station_t){ .frames = st->is.frames, .total = st->is.total };
        memcpy(st->is.call, h.call, sizeof st->is.call);
    }
    if (h.kind == SUBAUDIO_WHERE) {
        st->is.placed    = true;
        st->is.lat       = h.lat;
        st->is.lon       = h.lon;
        st->is.ambiguity = h.ambiguity;
        st->is.heard     = (int64_t)time(NULL);
    } else {
        st->is.power    = h.power;
        st->is.type     = h.type;
        st->is.firmware = h.firmware;
    }
    st->is.level_db = h.level_db;
    st->is.frames++;
    st->is.total++;
    station_tell(a, r);
}

static void process_capture(audio_t *a, int frames)
{
    atomic_fetch_add(&a->cal_beats, 1);
    for (int ch = 0; ch < 2; ch++) {
        int r = a->radio_for_ch[ch];
        if (r < 0)
            continue;
        if (atomic_load(&a->ptt[r])) {  /* transmitting: receiver muted, nothing to send */
            ct_none(a, r);
            a->voice_rx_is[r] = false;
            /* SUBAUDIO-INPUT */
            station_off(a, r);
            /* SUBAUDIO-INPUT */
            if (a->vgate[r]) {          /* and the over before it is done: what opens the
                                         * squelch from here on has to bring its own voice */
                a->cap_prev_cos[r] = false;
                a->cap_rx_tail[r]  = 0;
                voicegate_reset(a->vgate[r]);
                before_forget(a, r);    /* and nothing of what the receiver had before, or has right after */
            }
            continue;
        }
        bool cal  = cal_now(a, r);
        bool cont = atomic_load(&a->gate[r]) == RX_GATE_CONTINUOUS;
        unsigned opens = atomic_load(&a->cos_opens[r]);   /* before cos: see audio_set_cos() */
        bool cos  = atomic_load(&a->cos[r]);
        bool again = cos && a->vgate[r] && a->cap_prev_cos[r] && opens != a->cap_opens[r];
        if (cos && opens != a->cap_opens[r]) {
            a->ct_fresh[r] = true;              /* also a fast re-key without the voice gate */
            a->cap_opens[r] = opens;
        }
        if (!cos && a->cap_prev_cos[r])         /* squelch just closed: start the tail */
            a->cap_rx_tail[r] = a->rx_tail_n;
        if (cos && (!a->cap_prev_cos[r] || again)) {    /* squelch just opened: a new over */
            snd_pcm_sframes_t av = snd_pcm_avail_update(a->cap);
            int buffered = av > 0 ? (int)(av / a->period) : 0;
            /* Only the prior over's UNFLUSHED tail (cap_rx_tail) is genuinely old.
             * The audio thread sees COS-open a period late, so by now the buffer
             * also holds the muted gap and the new over's onset; clamping to the
             * tail budget means we never stamp that fresh onset with the old gen
             * (which would clip it) while still covering all real prior-over tail
             * (cap_rx_tail >= buffered prior content since avail <= buffer_periods
             * < rx_tail_n). */
            int prior_tail = a->cap_rx_tail[r];
            a->cap_head[r]    = buffered < prior_tail ? buffered : prior_tail;
            a->cap_rx_tail[r] = 0;
            a->cal_old[r]   = a->cal_over[r];
            a->cal_over[r]  = false;
            a->cal_fresh[r] = true;
            /* Fresh content gets a new generation. With the gate, only after one that
             * sent something: the engine tells overs apart by a byte, and hundreds of
             * silent openings must not bring it round to the last one it has heard. */
            if (!a->vgate[r] || a->cap_sent[r])
                a->cap_gen[r]++;
            a->cap_sent[r] = false;
            a->norm_over[r] = true;
            a->ct_fresh[r] = true;
            if (a->vgate[r]) {
                voicegate_reset(a->vgate[r]);
                if (a->pre[r] && atomic_load(&a->rx_moved[r]) != a->pre_moved[r]) {
                    a->pre_moved[r] = atomic_load(&a->rx_moved[r]);
                    before_forget(a, r);            /* kept on the channel the receiver had before */
                }
                a->pre_due[r] = a->pre_n[r] > 0;    /* what came in just before it: ahead of its first block */
            }
        }
        a->cap_prev_cos[r] = cos;
        /* SUBAUDIO-INPUT */
        station_listen(a, r, ch, frames);
        /* SUBAUDIO-INPUT */
        /* with the gate the carrier comes first, also for a continuous stream */
        bool send = (cont && !a->vgate[r]) || cos || a->cap_rx_tail[r] > 0;
        if (!send) {
            ct_none(a, r);
            a->voice_rx_is[r] = false;
            a->cal_over[r] = false;
            if (a->pre[r])
                before_keep(a, r, ch, frames, cal);
            continue;
        }
        if (a->pre[r] && !a->pre_due[r]) {      /* in an over or its tail: nothing of it is for the next one, */
            a->pre_n[r] = 0;
            a->pre_settle[r] = a->pre_cap;      /* nor what the receiver still gives right after */
        }
        if (!cos && a->cap_rx_tail[r] > 0)      /* consuming one tail period */
            a->cap_rx_tail[r]--;
        /* Stamp the frame: the latency-delayed content still draining from the
         * ALSA buffer at squelch-open carries the PREVIOUS over's gen (cap_head
         * periods) so a fast re-key can't relay it as new-over audio. */
        uint8_t fgen;
        bool old = a->cap_head[r] > 0;
        if (a->cap_head[r] > 0) { fgen = (uint8_t)(a->cap_gen[r] - 1); a->cap_head[r]--; }
        else                      fgen = a->cap_gen[r];

        for (int i = 0; i < frames; i++)
            a->mono[i] = a->capbuf[2 * i + ch];

        /* The sub-audible tone first, in what the sound card gave. Then nobody here hears that band any more: the
         * gate, the digits, the meters and the links get the voice (voice_block()), the end of an over as the rest of
         * it. After the squelch has closed there is no tone to find. */
        if (cos)
            ct_block(a, r, frames, old);
        else
            ct_none(a, r);
        voice_block(a, r, frames);

        /* RX level metering for the input auto-tune (track peak |sample|).
         * Gated on COS so a continuous-gate radio never meters the noise floor
         * while the auto-tune is waiting for the operator to key up. */
        if (atomic_load(&a->meter_on[r]) && atomic_load(&a->cos[r])) {
            int pk = atomic_load(&a->meter_peak[r]);
            for (int i = 0; i < frames; i++) {
                int v = a->mono[i] < 0 ? -a->mono[i] : a->mono[i];
                if (v > pk) pk = v;
            }
            atomic_store(&a->meter_peak[r], pk);
        }

        if (atomic_load(&a->level_on[r]) && atomic_load(&a->cos[r]))
            level_block(a, r, a->mono, frames);

        /* DTMF: decode digits locally and WITHHOLD any tone block from the
         * network so tones never leak onto the reflector (req #6). */
        bool tone = false, digit = false;
        if (a->dtmf_enabled) {
            char dg = dtmf_process(&a->dtmf[r], a->mono, frames, &tone);
            digit = dg != 0;
            if (dg && !cal && !a->cal_over[r]) {
                uint8_t ev[2] = { (uint8_t)r, (uint8_t)dg };
                if (frame_ring_push(a->digit_ring, ev, 2) == 0) {
                    uint64_t one = 1;
                    if (write(a->digit_eventfd, &one, sizeof one) < 0) { /* non-fatal */ }
                }
            }
        }
        if (cal || a->cal_over[r] || (old && a->cal_old[r])) {     /* measured, or the rest of what was: not for the network */
            if (a->pre[r])
                before_forget(a, r);
            a->cap_digit[r] = tone && (digit || a->cap_digit[r]);
            if (cal && cos && !old) {
                a->cal_over[r] = true;
                calmeter_push(a->cal[r], a->mono, frames, a->cal_fresh[r],
                              a->cap_digit[r] ? VG_DIGIT : tone ? VG_MAYBE : VG_SOUND);
                a->cal_fresh[r] = false;
            }
            continue;
        }
        if (tone && !a->vgate[r])
            continue;       /* drop this block: it carries a DTMF tone */

        if (!a->vgate[r]) {
            send_block(a, r, a->mono, frames, fgen);
            continue;
        }
        if (old)
            continue;           /* still the over before: the engine would not take it */
        /* the decoder is sure of a digit two blocks into it, and holds on to it until
         * it is over; tones it was never sure of are what voices have in them */
        a->cap_digit[r] = tone && (digit || a->cap_digit[r]);
        if (a->pre_due[r])
            before_replay(a, r);
        voicegate_push(a->vgate[r], a->mono, frames,
                       a->cap_digit[r] ? VG_DIGIT : tone ? VG_MAYBE : VG_SOUND);
        gate_tell(a, r);
        bool done = !cos;       /* the squelch closed: nothing is left to wait for */
        int  n, left = done ? GATE_PREROLL_MS : GATE_CATCH_UP;
        while (left-- > 0 && (n = voicegate_pop(a->vgate[r], a->mono, a->period, done)) > 0)
            send_block(a, r, a->mono, n, a->cap_gen[r]);
    }
}

/* Auto-duck: a VAD gate on decoded network audio. A frame whose RMS is above the
 * engage threshold counts as speech and plays at full gain; non-speech (squelch
 * noise, a dead carrier, deep inter-syllable gaps below the release threshold) is
 * held down to auto_duck_pct %, so dead repeater openings stay quiet while real
 * overs are full volume. Mirrors SVXConnect-OSX: -40 dBFS engage / -60 dBFS
 * release hysteresis, fast attack / slow release, gain interpolated across the
 * frame to avoid zipper noise. Audio-thread-only state. */
static void duck_apply(audio_t *a, int r, int16_t *pcm, int n)
{
    if (n <= 0) return;
    double sum = 0.0;
    for (int i = 0; i < n; i++) { double s = pcm[i] / 32768.0; sum += s * s; }
    float rms = (float)sqrt(sum / (double)n);
    bool speech = a->duck_speech[r] ? (rms > 0.001f)   /* -60 dBFS: stay engaged */
                                    : (rms > 0.01f);   /* -40 dBFS: engage       */
    a->duck_speech[r] = speech;
    float target = speech ? 1.0f : (float)a->cfg.auto_duck_pct / 100.0f;
    float start  = a->duck_gain[r];
    float end    = start + (target - start) * (target > start ? 0.6f : 0.08f);
    a->duck_gain[r] = end;
    for (int i = 0; i < n; i++) {
        float g = start + (end - start) * ((float)i / (float)n);
        int v = (int)lrintf((float)pcm[i] * g);
        pcm[i] = (int16_t)(v > 32767 ? 32767 : (v < -32768 ? -32768 : v));
    }
}

/* Output-delay line: emit each network sample delay_n samples late, giving the
 * end-trim a look-ahead window. On a pending trim request (set by the engine at
 * a svxlink end-of-TX), silence the most-recent N samples — the squelch tail —
 * before they leave the line for the DAC. Not while frames of that over are
 * still to come (`end` false: a frame was taken off the ring for this block, or
 * the leveller still holds one): the request waits until the last of them is in
 * the line, and the tail is the tail. `real`: a frame came for this block, it is
 * not one the decoder made up. Audio-thread-only bar the atomic. */
static void delay_apply(audio_t *a, int r, int16_t *pcm, int n, bool end, bool real)
{
    int D = a->delay_n, pos = a->delay_pos[r];
    int16_t *buf = a->delay_buf[r];
    if (!buf || D <= 0) return;
    int trim = end ? atomic_exchange(&a->tx_trim[r], 0) : 0;
    if (trim > 0) {
        if (trim > D) trim = D;
        for (int i = 1; i <= trim; i++)
            buf[(pos - i + D) % D] = 0;            /* silence the just-written tail */
        a->tx_ended[r] = true;
    }
    /* After that end, what the decoder makes up for a frame that is not missing
     * (it goes on with the sound of the tail that was just silenced) is not sent
     * behind it: silence, until a frame comes again. */
    if (real)
        a->tx_ended[r] = false;
    if (a->tx_ended[r])
        memset(pcm, 0, (size_t)n * sizeof *pcm);
    for (int i = 0; i < n; i++) {
        int16_t out = buf[pos];
        buf[pos] = pcm[i];
        pos = (pos + 1) % D;
        pcm[i] = out;                              /* delayed sample to the DAC */
    }
    a->delay_pos[r] = pos;
}

/* ---- One level for what the links give the transmitter ----------------------------------------
 *
 * SvxLink, D-STAR and BrandMeister hand over their speech at levels 10 dB and more apart: the
 * station that sends it, a normaliser there or none, the vocoder that made it. Before it goes to
 * the transmitter every stream is brought to the level the links are given ([audio]
 * normalize_target_db), as TailChaser does with talkgroup audio (txlevel.h): measured on every
 * frame as the decoder gave it, before the duck, and set on the block from 100 ms before, after
 * the duck, so the gain is down before a loud word goes out. That is 100 ms more on the way to the
 * transmitter. What the decoder makes up for a frame that did not come is not measured; it goes
 * out at the gain of its stream, in its place.
 *
 * A new stream begins with its own level: with every over (TX audio switched on), with the first
 * frame of a stream that is marked (audio_net_level_reset()), and when the stage is switched on
 * again. Off, the frames go on as they came (the parrot's echo, the loopback); a transmission that
 * begins with it off has no look-ahead, and one that it is switched off in keeps it to the end. */

/* A frame was taken off the ring: was it the first of a new stream? */
static void lev_popped(audio_t *a, int r)
{
    if (a->lev_mark[r][++a->tx_out[r] % LEV_MARKS])
        a->lev_was[r] = false;                  /* it begins with the next frame decoded */
}

/* Whether the stage levels the block just decoded: on unless switched off, and with a new stream
 * where one begins, or where it was switched on. */
static bool lev_now(audio_t *a, int r)
{
    bool on = !atomic_load(&a->lev_off[r]);
    if (on && !a->lev_was[r])
        txlevel_stream(a->lev[r]);
    a->lev_was[r] = on;
    return on;
}

static size_t tap_size(int samples) { return sizeof(tap_t) + (size_t)samples * sizeof(int16_t); }

/* A copy of this period for who looks: capbuf and playbuf are as the sound card gave the one and gets the other. */
static void tap_period(audio_t *a, int ch, int frames)
{
    int r = a->radio_for_ch[ch];
    if (r < 0 || !atomic_load(&a->tap_on[r]))
        return;
    tap_t *t = a->tap_put[r];
    *t = (tap_t){ .seq = ++a->tap_seq[r], .frames = frames, .tx = a->tx_was_on[r], .cut = a->play_cut[r] };
    for (int i = 0; i < frames; i++)
        t->pcm[i] = a->capbuf[2 * i + ch];
    for (int i = 0; t->tx && i < frames; i++)
        t->pcm[frames + i] = a->playbuf[2 * i + ch];
    frame_ring_push(a->tap_ring[r], t, tap_size(t->tx ? 2 * frames : frames));     /* full: dropped */
}

/* The next period of test tone `run`. By the number of the sample and in whole numbers, so that it is as exact
 * after five minutes as at its first. It is always the sum of two at half the peak: one tone is twice the same. */
/* What the next data frame says (audio_subaudio()), if anything, and if it is not being written just now: then the
 * frame waits for the next period. */
static bool sa_now(audio_t *a, int r, subaudio_wire_t *w)
{
    if (!atomic_load(&a->sa_have[r]))
        return false;
    unsigned seq = atomic_load(&a->sa_seq[r]);
    uint64_t w0 = atomic_load(&a->sa_word[r][0]), w1 = atomic_load(&a->sa_word[r][1]), w2 = atomic_load(&a->sa_word[r][2]);
    if ((seq & 1) || seq != atomic_load(&a->sa_seq[r]))
        return false;
    const uint64_t low = ((uint64_t)1 << 48) - 1;
    *w = (subaudio_wire_t){
        .call = w0 & low, .mode = (uint8_t)(w0 >> 48 & 7),
        .has_tg = w0 >> 56 & 1, .has_report = w0 >> 57 & 1, .has_remote = w0 >> 58 & 1,
        .remote = w1 & low, .report = (uint8_t)(w1 >> 48), .tg = (uint32_t)w2,
    };
    return true;
}

static void tone_make(audio_t *a, int r, int ch, unsigned run, int frames)
{
    static const int HZ[][2] = { [TONE_ONE] = { 1000, 1000 }, [TONE_TWO] = { 700, 1900 } };
    const int *hz = HZ[run & 3];
    int rate = a->cfg.sample_rate, soft = rate / 100;       /* it comes up in 10 ms: no click */
    if (a->tone_is[r] != run) {
        a->tone_is[r]  = run;
        a->tone_pos[r] = 0;
    }
    int n = a->tone_pos[r], most = atomic_load(&a->tone_most[r]);
    for (int i = 0; i < frames && n < most; i++, n++) {
        double v = 0.0;
        for (int k = 0; k < 2; k++)
            v += sin(2.0 * M_PI * (double)((int64_t)n * hz[k] % rate) / rate);
        a->playbuf[2 * i + ch] = (int16_t)lrint(4096.0 * v * (n < soft ? (double)n / soft : 1.0));     /* 8192 at most */
    }
    a->tone_pos[r] = n;
    if (n >= most)
        atomic_store(&a->tone_over[r], run);
}

static void build_playback(audio_t *a, int frames)
{
    memset(a->playbuf, 0, sizeof(int16_t) * (size_t)frames * 2);
    for (int ch = 0; ch < 2; ch++) {
        int r = a->radio_for_ch[ch];
        if (r < 0)
            continue;
        a->play_cut[r] = 0;
        /* Abort: drop the queued TX frames (e.g. a parrot replay or network
         * over preempted by the local user keying up, or what an over that has
         * ended left behind) so they don't play later.
         * Done here because the audio thread owns the tx_ring consumer side.
         * Only the frames that were queued when it was asked: one that is handed
         * over after that is of what comes next, also when that begins before this
         * thread's next period, and it plays. The leveller lets those it still holds go
         * as silence. */
        unsigned drop = atomic_load(&a->tx_drop[r]);
        if ((int)(drop - (unsigned)a->tx_out[r]) > 0) {
            uint8_t scratch[AH_MAX_OPUS];
            while ((int)(drop - (unsigned)a->tx_out[r]) > 0 &&
                   frame_ring_pop(a->tx_ring[r], scratch, sizeof scratch) >= 0)
                lev_popped(a, r);           /* dropped, and counted */
        }
        if (a->lev[r])
            txlevel_drop(a->lev[r], drop);
        bool tx_now = atomic_load(&a->tx_on[r]);
        if (tx_now && !a->tx_was_on[r] && a->delay_buf[r]) {
            memset(a->delay_buf[r], 0, (size_t)a->delay_n * sizeof(int16_t));
            a->delay_pos[r] = 0;          /* fresh over: no stale tail from the last one */
        }
        if (tx_now && !a->tx_was_on[r]) {
            a->lev_was[r] = false;        /* ... its level starts afresh at its first frame ... */
            a->tx_ended[r] = false;
            if (a->lev[r])                /* ... and nothing of the last one is held: the look-ahead, unless it is off */
                txlevel_start(a->lev[r], !atomic_load(&a->lev_off[r]));
        }
        a->tx_was_on[r] = tx_now;
        if (!tx_now) {
            ctcss_enc_off(&a->ct_mix[r][a->ct_announce[r]].enc);
            if (a->sa_on[r])
                subaudio_enc_off(&a->sa_enc[r]);
            a->sa_clear_is[r] = false;
            a->voice_tx_is[r] = false;
            continue;   /* only drive the DAC once TX audio is enabled */
        }
        bool plain = false;     /* the output test: its tones go out as they are */
        bool flat;              /* the module passes the audio flat: the voice gets its emphasis here */

        /* Announce clip preempts network audio on this channel. It advances
         * only here (under tx_on), so the tx_delay never eats the clip start. */
        if (atomic_load(&a->ann_active[r])) {
            int pos = atomic_load(&a->ann_pos[r]);
            int len = atomic_load(&a->ann_len[r]);
            int n   = len - pos;
            if (n > frames) n = frames;
            for (int i = 0; i < n; i++)
                a->playbuf[2 * i + ch] = a->ann_buf[r][pos + i];
            atomic_store(&a->ann_pos[r], pos + (n > 0 ? n : 0));
            if (pos + n >= len)
                atomic_store(&a->ann_active[r], false);   /* clip drained */
            goto subtone;
        }
        unsigned run = atomic_load(&a->tone_run[r]);
        if (run) {
            if (run != atomic_load(&a->tone_over[r]))
                tone_make(a, r, ch, run, frames);
            plain = true;
            goto subtone;   /* also when it is over: until it is stopped, nothing else comes in its place */
        }

        ssize_t len = frame_ring_pop(a->tx_ring[r], a->pkt, sizeof a->pkt);
        if (len >= 0)
            lev_popped(a, r);
        int got;
        if (len > 0)
            got = opus_chan_decode(a->opus[r], a->pkt, (int)len, a->mono, frames);
        else
            got = opus_chan_decode(a->opus[r], NULL, 0, a->mono, frames);  /* PLC / silence-fill */

        if (got > 0) {
            int  n = got < frames ? got : frames;  /* network -> RF */
            bool real = len >= 0, end = !real;
            txlevel_t *lev = a->lev[r];
            if (lev) {
                bool on = lev_now(a, r);
                if (on && len > 0)                 /* one level for every link: measured as it came ... */
                    txlevel_hear(lev, a->mono, n);
                if (a->cfg.auto_duck)
                    duck_apply(a, r, a->mono, n);
                /* ... and set on what goes on: the block from 100 ms before */
                n = txlevel_pass(lev, a->mono, n, on, real, (uint32_t)a->tx_out[r], &real);
                end = !real && !txlevel_holds(lev);
            } else if (a->cfg.auto_duck) {
                duck_apply(a, r, a->mono, n);
            }
            if (a->delay_n > 0)
                delay_apply(a, r, a->mono, n, end, real);  /* output delay + squelch-tail trim */
            for (int i = 0; i < n; i++)
                a->playbuf[2 * i + ch] = a->mono[i];
        }

        /* Mixed announce (TG follow-ID): SUM the clip on top of whatever the feed
         * just wrote (network audio, or PLC silence once the over ends), at a
         * gain ramped toward ann_mix_pct% — 50% under live audio, 100% after the
         * engine signals feed-end. Ramped per-period to avoid zipper noise. */
        if (atomic_load(&a->ann_mix_active[r])) {
            int   pos    = atomic_load(&a->ann_mix_pos[r]);
            int   mlen   = atomic_load(&a->ann_mix_len[r]);
            float target = (float)atomic_load(&a->ann_mix_pct[r]) / 100.0f;
            if (pos == 0)
                a->ann_mix_gain[r] = target;       /* seed ramp at clip start (no pop) */
            float start = a->ann_mix_gain[r];
            float end   = start + (target - start) * 0.2f;
            a->ann_mix_gain[r] = end;
            int mn = mlen - pos;
            if (mn > frames) mn = frames;
            for (int i = 0; i < mn; i++) {
                float g = start + (end - start) * ((float)i / (float)mn);
                int v = a->playbuf[2 * i + ch] +
                        (int)lrintf((float)a->ann_mix_buf[r][pos + i] * g);
                /* One of the two places on the way to the transmitter where a sample can come out larger
                 * than the scale (the sub-audible tone below is the other): it is cut here, and counted for
                 * the meter as what it is (audio_tap_t.cut). Everything before this passes on what a link's
                 * decoder gave, or levels it and bends what would go beyond full scale (txlevel.c). */
                if (v > 32767 || v < -32768)
                    a->play_cut[r]++;
                a->playbuf[2 * i + ch] = (int16_t)(v > 32767 ? 32767 : (v < -32768 ? -32768 : v));
            }
            atomic_store(&a->ann_mix_pos[r], pos + (mn > 0 ? mn : 0));
            if (pos + mn >= mlen)
                atomic_store(&a->ann_mix_active[r], false);   /* clip drained */
        }

    subtone:
        flat = !plain && atomic_load(&a->ct_flat[r]);
        /* Limiting the sum would turn the tone down on every loud syllable. Reserve
         * its peak (also during fade-out), limit speech alone, then mix it last. */
        ct_tx_t tx = plain ? (ct_tx_t){0} : atomic_load(&a->ct_tx[r]);
        if (tx.tone && tx.announce != a->ct_announce[r]) {
            ctcss_enc_off(&a->ct_mix[r][a->ct_announce[r]].enc);
            a->ct_announce[r] = tx.announce;
        }
        ct_mix_t *mix = &a->ct_mix[r][a->ct_announce[r]];
        bool has_tone = tx.tone || mix->enc.tone;
        const txceil_t *top = has_tone ? &mix->ceil : &a->ceil;
        /* The data frames: room for them all through the transmission, so that the voice is as loud between two
         * frames as under one, and nothing of the voice where they are, before the limiter. */
        bool data = !plain && a->sa_on[r];
        if (data) {
            top = has_tone ? &mix->sa_ceil : &a->sa_ceil[r];
            a->sa_enc[r].amp = has_tone ? mix->sa_amp : a->ct_mix[r][0].sa_amp;
            if (!a->sa_clear_is[r])
                subaudio_clear_init(&a->sa_clear[r], a->cfg.sample_rate);
            subaudio_clear_run(&a->sa_clear[r], a->playbuf + ch, frames, 2);
        } else if (a->sa_on[r]) {
            subaudio_enc_off(&a->sa_enc[r]);
        }
        a->sa_clear_is[r] = data;
        if (flat) {     /* after the leveller, delay, tail trim and announcements. It loses any tone it came with, and
                         * the limiter is in there, behind the pre-emphasis (emphasis.h) */
            if (!a->voice_tx_is[r])
                emph_tx_init(&a->voice_tx[r], a->cfg.sample_rate);
            emph_tx_run(&a->voice_tx[r], top, a->playbuf + ch, frames, 2);
        } else {
            txceil_block(top, a->playbuf + ch, frames, 2);
        }
        a->voice_tx_is[r] = flat;
        a->play_cut[r] += ctcss_enc_add(&mix->enc, a->playbuf + ch, frames, 2, tx.tone);
        if (data) {
            subaudio_wire_t now;
            a->play_cut[r] += subaudio_enc_add(&a->sa_enc[r], a->playbuf + ch, frames, 2, sa_now(a, r, &now) ? &now : NULL);
        }
    }
    for (int ch = 0; ch < 2; ch++)
        tap_period(a, ch, frames);
}

/* ALSA counts stereo frames. A short write has consumed only the prefix. Dropping
 * the rest would splice the next period onto it at a different CTCSS phase.
 * Returns 0, or what ALSA said: then the stream has to be made usable again. */
static int write_frames(audio_t *a, const int16_t *pcm)
{
    int sent = 0;
    while (sent < a->period && !atomic_load(&a->stop)) {
        snd_pcm_sframes_t w = snd_pcm_writei(a->play, pcm + 2 * sent, (snd_pcm_uframes_t)(a->period - sent));
        if (w == -EINTR)
            continue;
        if (w <= 0)
            return w ? (int)w : -EIO;
        sent += (int)w;
    }
    return 0;
}

/* The playback ran dry and was prepared again: it is empty. One period goes in for every one that is captured, so
 * it would stay a period from empty and run dry every period from then on. Put the silence back that it had at the
 * start, less what the capture has waiting: those periods follow at once. */
static void refill_playback(audio_t *a)
{
    snd_pcm_sframes_t waiting = snd_pcm_avail_update(a->cap);
    int n = a->cfg.buffer_periods - 2 - (waiting > 0 ? (int)(waiting / a->period) : 0);
    while (n-- > 0 && write_frames(a, a->silence) == 0) { }
}

/* At most one line in ten seconds: this is the audio thread. */
static void tell_underruns(audio_t *a)
{
    uint64_t now = mono_ms();
    if (!a->play_xruns || (a->play_xrun_ms && now - a->play_xrun_ms < 10000))
        return;
    log_warn("audio: playback ran dry (%u times since the last message)", a->play_xruns);
    a->play_xruns = 0;
    a->play_xrun_ms = now;
}

static void write_period(audio_t *a)
{
    int err = write_frames(a, a->playbuf);
    if (err == -EPIPE || err == -ESTRPIPE) {
        a->play_xruns++;
        xrun_recover(a->play, err);
        refill_playback(a);
        err = write_frames(a, a->playbuf);
    }
    if (err)
        log_warn("audio: playback write: %s", snd_strerror(err));
    tell_underruns(a);
}

static void *audio_main(void *arg)
{
    audio_t *a = arg;
    snd_pcm_prepare(a->cap);
    snd_pcm_prepare(a->play);

    /* Prime the playback buffer with silence so it starts cleanly. */
    for (int i = 0; i < a->cfg.buffer_periods - 1; i++)
        write_frames(a, a->silence);

    snd_pcm_start(a->cap);

    int received = 0;
    while (!atomic_load(&a->stop)) {
        /* Keep the voice path and the Opus decoder on whole periods too. */
        snd_pcm_sframes_t r = snd_pcm_readi(a->cap, a->capbuf + 2 * received, (snd_pcm_uframes_t)(a->period - received));
        if (r == -EINTR)
            continue;
        if (r < 0) {
            if (xrun_recover(a->cap, (int)r) == 0) {
                received = 0;
                snd_pcm_start(a->cap);
                for (int k = 0; k < a->n_radios; k++) { /* what comes next does not follow on from what was kept */
                    ct_none(a, k);
                    a->voice_rx_is[k] = false;
                    if (a->pre[k])
                        before_forget(a, k);
                }
                continue;
            }
            log_error("audio: capture read: %s", snd_strerror((int)r));
            break;
        }
        received += (int)r;
        if (received < a->period)
            continue;
        process_capture(a, a->period);
        build_playback(a, a->period);
        write_period(a);
        received = 0;
    }

    snd_pcm_drop(a->cap);
    snd_pcm_drop(a->play);
    return NULL;
}

int audio_start(audio_t *a)
{
    int err;
    if ((err = snd_pcm_open(&a->cap, a->cfg.alsa_device, SND_PCM_STREAM_CAPTURE, 0)) < 0) {
        log_error("audio: open capture %s: %s", a->cfg.alsa_device, snd_strerror(err));
        return -1;
    }
    if ((err = snd_pcm_open(&a->play, a->cfg.alsa_device, SND_PCM_STREAM_PLAYBACK, 0)) < 0) {
        log_error("audio: open playback %s: %s", a->cfg.alsa_device, snd_strerror(err));
        return -1;
    }
    if (configure_pcm(a->cap, &a->cfg, "capture") != 0 ||
        configure_pcm(a->play, &a->cfg, "playback") != 0)
        return -1;

    if (pthread_create(&a->thread, NULL, audio_main, a) != 0) {
        log_error("audio: pthread_create failed");
        return -1;
    }

    /* Best-effort real-time priority; ignored if we lack CAP_SYS_NICE. */
    struct sched_param sp = { .sched_priority = 10 };
    if (pthread_setschedparam(a->thread, SCHED_FIFO, &sp) != 0)
        log_warn("audio: could not set SCHED_FIFO (need CAP_SYS_NICE/LimitRTPRIO)");

    a->running = true;
    log_info("audio: engine started (%d radio channel(s))", a->n_radios);
    return 0;
}

void audio_stop(audio_t *a)
{
    if (!a->running)
        return;
    atomic_store(&a->stop, true);
    pthread_join(a->thread, NULL);
    a->running = false;
}

void audio_set_ptt(audio_t *a, int radio_idx, bool on)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ptt[radio_idx], on);
}
void audio_set_tx(audio_t *a, int radio_idx, bool on)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->tx_on[radio_idx], on);
}
void audio_set_cos(audio_t *a, int radio_idx, bool open)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return;
    if (open && !atomic_load(&a->cos[radio_idx]))
        atomic_fetch_add(&a->cos_opens[radio_idx], 1);  /* before cos itself */
    atomic_store(&a->cos[radio_idx], open);
}
void audio_rx_moved(audio_t *a, int radio_idx)
{
    if (a && radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_fetch_add(&a->rx_moved[radio_idx], 1);
}
void audio_set_rx_gate(audio_t *a, int radio_idx, rx_gate_t gate)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->gate[radio_idx], (int)gate);
}
void audio_set_normalize(audio_t *a, int radio_idx, bool on)
{
    if (!a->norm_on || radio_idx < 0 || radio_idx >= a->n_radios)
        return;
    atomic_store(&a->norm_off[radio_idx], !on);
    audio_rx_discard(a, radio_idx);         /* what still waits was coded the other way */
}
bool audio_rx_norm(audio_t *a, int radio_idx, float *in_db, float *gain_db)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    int in   = atomic_load(&a->norm_in[radio_idx]);
    *in_db   = (float)in / 100.0f;
    *gain_db = (float)atomic_load(&a->norm_gain[radio_idx]) / 100.0f;
    return in != 0;
}
bool audio_gate_look(audio_t *a, int radio_idx, audio_gate_t *out)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios || !a->vgate[radio_idx])
        return false;
    int ms = a->period * 1000 / a->cfg.sample_rate;
    out->voice    = atomic_load(&a->gate_says[radio_idx].voice);
    out->after_ms = atomic_load(&a->gate_says[radio_idx].blocks) * ms;
    out->lost_ms  = atomic_load(&a->gate_says[radio_idx].lost) * ms;
    out->loud_ms  = atomic_load(&a->gate_says[radio_idx].loud) * ms;
    out->noise_ms = atomic_load(&a->gate_says[radio_idx].noise) * ms;
    out->tones_ms = atomic_load(&a->gate_says[radio_idx].tones) * ms;
    out->best_ms  = atomic_load(&a->gate_says[radio_idx].best) * ms;
    out->need_ms  = atomic_load(&a->gate_says[radio_idx].need) * ms;
    return true;
}
/* Live config tweaks (control API). Single-word writes; the audio thread re-reads
 * a->cfg.* each frame, so a torn read is impossible for these scalar fields. */
void audio_set_auto_duck(audio_t *a, bool on)
{
    if (a) a->cfg.auto_duck = on;
}
void audio_set_auto_duck_pct(audio_t *a, int pct)
{
    if (a) a->cfg.auto_duck_pct = pct < 0 ? 0 : pct > 100 ? 100 : pct;
}
/* Main thread, as audio_tx_push() is: every frame handed over so far and not
 * played yet is dropped; the audio thread does it, before it plays any more. */
void audio_tx_discard(audio_t *a, int radio_idx)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->tx_drop[radio_idx], (unsigned)a->tx_in[radio_idx]);
}

/* Drop any encoded RX frames still queued from a just-ended over. The main
 * thread owns the rx_ring consumer side, so it can drain directly. Called at
 * COS-open so a re-key during the tail window can't pull the previous over's
 * stranded frames (e.g. a suppressed command tail) into the new over. */
void audio_rx_discard(audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios || !a->rx_ring[radio_idx])
        return;
    uint8_t scratch[AH_MAX_OPUS + 1];   /* rx_ring frames carry a leading gen byte */
    while (frame_ring_pop(a->rx_ring[radio_idx], scratch, sizeof scratch) >= 0) { /* drop */ }
}

int audio_tx_push(audio_t *a, int radio_idx, const uint8_t *opus, int len)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return -1;
    /* does a new stream begin with it? Said before the ring has it (see lev_mark) */
    a->lev_mark[radio_idx][(a->tx_in[radio_idx] + 1) % LEV_MARKS] = a->lev_next[radio_idx];
    int rc = frame_ring_push(a->tx_ring[radio_idx], opus, (size_t)len);
    if (rc == 0) {
        a->tx_in[radio_idx]++;
        a->lev_next[radio_idx] = false;
    }
    return rc;
}

void audio_set_net_level(audio_t *a, int radio_idx, bool on)
{
    if (a && radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->lev_off[radio_idx], !on);
}

void audio_net_level_reset(audio_t *a, int radio_idx)
{
    if (a && radio_idx >= 0 && radio_idx < a->n_radios)
        a->lev_next[radio_idx] = true;          /* for the next frame audio_tx_push() takes */
}

int audio_announce_play(audio_t *a, int radio_idx, const int16_t *pcm, int n)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios || !pcm || n <= 0)
        return -1;
    if (atomic_load(&a->ann_active[radio_idx]))
        return -1;                              /* a clip is already playing */
    if (n > a->ann_cap[radio_idx]) {            /* safe: not active here      */
        int16_t *nb = realloc(a->ann_buf[radio_idx], (size_t)n * sizeof *nb);
        if (!nb) return -1;
        a->ann_buf[radio_idx] = nb;
        a->ann_cap[radio_idx] = n;
    }
    memcpy(a->ann_buf[radio_idx], pcm, (size_t)n * sizeof *pcm);
    atomic_store(&a->ann_pos[radio_idx], 0);
    atomic_store(&a->ann_len[radio_idx], n);
    atomic_store(&a->ann_active[radio_idx], true);   /* publish last */
    return 0;
}

bool audio_announce_busy(audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    return atomic_load(&a->ann_active[radio_idx]) ||
           atomic_load(&a->ann_mix_active[radio_idx]);   /* mix tail counts as busy */
}

void audio_announce_stop(audio_t *a, int radio_idx)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ann_active[radio_idx], false);
}

int audio_tone_start(audio_t *a, int radio_idx, tone_t what, int max_ms)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios || (what != TONE_ONE && what != TONE_TWO) || max_ms <= 0)
        return -1;
    int64_t most = (int64_t)max_ms * a->cfg.sample_rate / 1000;
    if (most < 1 || most > INT32_MAX || atomic_load(&a->tone_run[radio_idx]))
        return -1;
    a->tone_no[radio_idx] = (a->tone_no[radio_idx] + 1) & 0xffffff;
    atomic_store(&a->tone_most[radio_idx], (int)most);
    atomic_store(&a->tone_run[radio_idx], a->tone_no[radio_idx] << 2 | (unsigned)what);     /* publish last */
    return 0;
}

bool audio_tone_on(audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    unsigned run = atomic_load(&a->tone_run[radio_idx]);
    return run && run != atomic_load(&a->tone_over[radio_idx]);
}

void audio_tone_stop(audio_t *a, int radio_idx)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->tone_run[radio_idx], 0);
}

int audio_announce_mix(audio_t *a, int radio_idx, const int16_t *pcm, int n, int pct)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios || !pcm || n <= 0)
        return -1;
    if (atomic_load(&a->ann_mix_active[radio_idx]))
        return -1;                              /* a mix clip is already playing */
    if (n > a->ann_mix_cap[radio_idx]) {        /* safe: not active here          */
        int16_t *nb = realloc(a->ann_mix_buf[radio_idx], (size_t)n * sizeof *nb);
        if (!nb) return -1;
        a->ann_mix_buf[radio_idx] = nb;
        a->ann_mix_cap[radio_idx] = n;
    }
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    memcpy(a->ann_mix_buf[radio_idx], pcm, (size_t)n * sizeof *pcm);
    atomic_store(&a->ann_mix_pos[radio_idx], 0);
    atomic_store(&a->ann_mix_len[radio_idx], n);
    atomic_store(&a->ann_mix_pct[radio_idx], pct);
    atomic_store(&a->ann_mix_active[radio_idx], true);   /* publish last (pos=0 seeds ramp) */
    return 0;
}

bool audio_announce_mix_busy(audio_t *a, int radio_idx)
{
    return radio_idx >= 0 && radio_idx < a->n_radios &&
           atomic_load(&a->ann_mix_active[radio_idx]);
}

void audio_announce_mix_full(audio_t *a, int radio_idx)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ann_mix_pct[radio_idx], 100);   /* feed gone -> ramp to full */
}

void audio_announce_mix_stop(audio_t *a, int radio_idx)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ann_mix_active[radio_idx], false);
}

void audio_ctcss_rx(audio_t *a, int radio_idx, uint64_t tones)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ct_want[radio_idx], tones);
}

int audio_ctcss_heard(audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return 0;
    /* A close and open can both arrive before the next capture. Even a result still
     * being published for the previous opening must not select anything in this one. */
    uint64_t heard = atomic_load(&a->ct_heard[radio_idx]);
    if (!atomic_load(&a->cos[radio_idx]) || (heard >> 32) != atomic_load(&a->cos_opens[radio_idx]))
        return 0;
    int t = (int)(uint32_t)heard;
    return (atomic_load(&a->ct_want[radio_idx]) & CTCSS_BIT(t)) ? t : 0;    /* never one that is not wanted any more */
}

void audio_ctcss_tx(audio_t *a, int radio_idx, int tone, bool announce)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios) {
        ct_tx_t tx = { .tone = tone > 0 && tone < CTCSS_TONES ? tone : 0, .announce = announce };
        atomic_store(&a->ct_tx[radio_idx], tx);
    }
}

void audio_ctcss_filter(audio_t *a, int radio_idx, bool on)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->ct_flat[radio_idx], on);
}

/* What the next frame says goes over as three words, with a count around them that is odd while they are written:
 * the audio thread takes them only when the count was even and the same before and after. */
void audio_subaudio(audio_t *a, int radio_idx, const subaudio_info_t *info)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return;
    if (!info) {
        atomic_store(&a->sa_have[radio_idx], false);
        return;
    }
    subaudio_wire_t w;
    subaudio_wire(info, &w);
    atomic_fetch_add(&a->sa_seq[radio_idx], 1);
    atomic_store(&a->sa_word[radio_idx][0], w.call | (uint64_t)w.mode << 48 |
                 (uint64_t)(w.has_tg | w.has_report << 1 | w.has_remote << 2) << 56);
    atomic_store(&a->sa_word[radio_idx][1], w.remote | (uint64_t)w.report << 48);
    atomic_store(&a->sa_word[radio_idx][2], w.tg);
    atomic_fetch_add(&a->sa_seq[radio_idx], 1);
    atomic_store(&a->sa_have[radio_idx], true);
}

bool audio_station(audio_t *a, int radio_idx, audio_station_t *out)
{
    station_t st;
    uint64_t  w[STATION_WORDS];
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    unsigned seq = atomic_load(&a->st_seq[radio_idx]);
    for (size_t i = 0; i < STATION_WORDS; i++)
        w[i] = atomic_load(&a->st_word[radio_idx][i]);
    if ((seq & 1) || seq != atomic_load(&a->st_seq[radio_idx]))
        return false;
    memcpy(&st, w, sizeof st);
    /* the squelch has closed and opened again, and the audio thread has not seen it yet: as audio_ctcss_heard() */
    if (st.opens != atomic_load(&a->cos_opens[radio_idx]))
        st.is = (audio_station_t){ .total = st.is.total };
    st.is.decode = a->st_dec[radio_idx] != NULL;
    *out = st.is;
    return true;
}

void audio_request_tx_trim(audio_t *a, int radio_idx, int samples)
{
    if (radio_idx >= 0 && radio_idx < a->n_radios && a->delay_n > 0)
        atomic_store(&a->tx_trim[radio_idx], samples);
}

void audio_meter_enable(audio_t *a, int radio_idx, bool on)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return;
    if (on)
        atomic_store(&a->meter_peak[radio_idx], 0);   /* reset before arming */
    atomic_store(&a->meter_on[radio_idx], on);
}

int audio_meter_peak(audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return -1;
    return atomic_load(&a->meter_peak[radio_idx]);
}

void audio_level_enable(audio_t *a, int radio_idx, bool on)
{
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios || atomic_load(&a->level_on[radio_idx]) == on)
        return;
    if (on) {
        atomic_store(&a->level_peak[radio_idx], 0);
        atomic_store(&a->level_clip[radio_idx], 0);
        atomic_store(&a->level_sum[radio_idx], 0);
        atomic_store(&a->level_n[radio_idx], 0);
    }
    atomic_store(&a->level_on[radio_idx], on);
}

bool audio_cal_start(audio_t *a, int radio_idx, int max_ms)
{
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios || atomic_load(&a->cal_want[radio_idx]))
        return false;
    if (!a->cal[radio_idx])         /* one for good: the audio thread may still look at it after a stop */
        a->cal[radio_idx] = calmeter_new(a->cfg.sample_rate, a->period, max_ms);
    if (!a->cal[radio_idx])
        return false;
    if (++a->cal_no[radio_idx] == 0)
        a->cal_no[radio_idx] = 1;
    atomic_store(&a->cal_want[radio_idx], a->cal_no[radio_idx]);
    return true;
}

void audio_cal_again(audio_t *a, int radio_idx)
{
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios || !atomic_load(&a->cal_want[radio_idx]))
        return;
    if (++a->cal_no[radio_idx] == 0)
        a->cal_no[radio_idx] = 1;
    atomic_store(&a->cal_want[radio_idx], a->cal_no[radio_idx]);
}

void audio_cal_stop(audio_t *a, int radio_idx)
{
    if (a && radio_idx >= 0 && radio_idx < a->n_radios)
        atomic_store(&a->cal_want[radio_idx], 0);
}

bool audio_cal_look(audio_t *a, int radio_idx, audio_cal_t *out)
{
    memset(out, 0, sizeof *out);
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    out->beats = atomic_load(&a->cal_beats);
    if (!a->cal_no[radio_idx] || atomic_load(&a->cal_have[radio_idx]) != a->cal_no[radio_idx])
        return false;
    out->carrier_ms = calmeter_carrier_ms(a->cal[radio_idx]);
    out->voice_ms   = calmeter_voice_ms(a->cal[radio_idx]);
    out->clipped    = calmeter_clipped(a->cal[radio_idx]);
    out->hot        = calmeter_hot(a->cal[radio_idx]);
    return true;
}

bool audio_cal_judge(audio_t *a, int radio_idx, cal_result_t *out)
{
    audio_cal_t now;
    if (!audio_cal_look(a, radio_idx, &now))
        return false;
    calmeter_judge(a->cal[radio_idx], out);
    return true;
}

bool audio_level_take(audio_t *a, int radio_idx, audio_level_t *out)
{
    memset(out, 0, sizeof *out);
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios || !atomic_load(&a->level_on[radio_idx]))
        return false;
    unsigned n   = atomic_exchange(&a->level_n[radio_idx], 0);
    uint64_t sum = atomic_exchange(&a->level_sum[radio_idx], 0);
    out->peak    = atomic_exchange(&a->level_peak[radio_idx], 0);
    out->clipped = atomic_exchange(&a->level_clip[radio_idx], 0);
    if (n == 0)
        return false;                       /* no carrier since the last reading */
    out->rms = sqrt((double)sum / (double)n);
    return true;
}

bool audio_tap_enable(audio_t *a, int radio_idx, bool on)
{
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios)
        return false;
    int r = radio_idx;
    if (!on || atomic_load(&a->tap_on[r])) {
        if (!on) atomic_store(&a->tap_on[r], false);
        return true;
    }
    size_t most = tap_size(2 * a->period);
    if (!a->tap_put[r]) a->tap_put[r] = malloc(most);
    if (!a->tap_got[r]) a->tap_got[r] = malloc(most);
    if (!a->tap_ring[r]) a->tap_ring[r] = frame_ring_new(TAP_PERIODS, most);
    if (!a->tap_put[r] || !a->tap_got[r] || !a->tap_ring[r])
        return false;
    while (frame_ring_pop(a->tap_ring[r], a->tap_got[r], most) > 0) { /* what nobody took the last time */ }
    atomic_store(&a->tap_on[r], true);          /* publish last */
    return true;
}

bool audio_tap_take(audio_t *a, int radio_idx, audio_tap_t *t)
{
    if (!a || radio_idx < 0 || radio_idx >= a->n_radios || !atomic_load(&a->tap_on[radio_idx]))
        return false;
    tap_t *p = a->tap_got[radio_idx];
    if (frame_ring_pop(a->tap_ring[radio_idx], p, tap_size(2 * a->period)) <= 0)
        return false;
    *t = (audio_tap_t){ .seq = p->seq, .frames = p->frames, .tx = p->tx, .cut = p->tx ? p->cut : 0,
                        .in = p->pcm, .out = p->tx ? p->pcm + p->frames : NULL };
    return true;
}

int audio_rx_pop(audio_t *a, int radio_idx, uint8_t *out, int cap, uint8_t *gen_out)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return -1;
    uint8_t frame[AH_MAX_OPUS + 1];
    ssize_t n = frame_ring_pop(a->rx_ring[radio_idx], frame, sizeof frame);
    if (n <= 0)
        return -1;
    if (gen_out) *gen_out = frame[0];      /* byte 0 = per-over generation */
    int olen = (int)n - 1;
    if (olen > cap) olen = cap;
    memcpy(out, frame + 1, (size_t)olen);
    return olen;
}

int audio_tx_pending(const audio_t *a, int radio_idx)
{
    if (radio_idx < 0 || radio_idx >= a->n_radios)
        return -1;
    return (int)frame_ring_count(a->tx_ring[radio_idx]);
}

int audio_rx_fd(const audio_t *a) { return a->rx_eventfd; }

int audio_digit_fd(const audio_t *a) { return a->digit_eventfd; }

int audio_digit_pop(audio_t *a, int *radio_idx, char *digit)
{
    if (!a->digit_ring)
        return -1;
    uint8_t ev[2];
    ssize_t n = frame_ring_pop(a->digit_ring, ev, sizeof ev);
    if (n != 2)
        return -1;
    *radio_idx = ev[0];
    *digit     = (char)ev[1];
    return 0;
}

void audio_free(audio_t *a)
{
    if (!a)
        return;
    audio_stop(a);
    if (a->cap)  snd_pcm_close(a->cap);
    if (a->play) snd_pcm_close(a->play);
    for (int r = 0; r < a->n_radios; r++) {
        opus_chan_free(a->opus[r]);
        frame_ring_free(a->rx_ring[r]);
        frame_ring_free(a->tx_ring[r]);
        txfilter_free(a->cap_filter[r]);
        ctcss_det_free(a->ct_det[r]);
        subaudio_enc_free(&a->sa_enc[r]);
        subaudio_dec_free(a->st_dec[r]);
        voicegate_free(a->vgate[r]);
        free(a->pre[r]);
        calmeter_free(a->cal[r]);
        frame_ring_free(a->tap_ring[r]);
        free(a->tap_put[r]);
        free(a->tap_got[r]);
        free(a->ann_buf[r]);
        free(a->ann_mix_buf[r]);
        free(a->delay_buf[r]);
        txlevel_free(a->lev[r]);
    }
    if (a->rx_eventfd >= 0) close(a->rx_eventfd);
    if (a->digit_eventfd >= 0) close(a->digit_eventfd);
    if (a->digit_ring) frame_ring_free(a->digit_ring);
    free(a->capbuf);
    free(a->playbuf);
    free(a->silence);
    free(a->mono);
    free(a);
}
