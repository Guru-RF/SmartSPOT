/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — sub-audible tones (CTCSS) in software: ctcss.h. */
#include "ctcss.h"
#include "sa818.h"      /* the table of tones */

#include <math.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(CTCSS_TONES == SA818_CTCSS_COUNT, "one place for every tone of the module's table");

#define TWO_PI      6.283185307179586476925
#define DECIM       8           /* the tones are below 255 Hz: an eighth of the samples is plenty */
#define STAGES      3           /* ... once what lies above was taken out: three means of 8 in a row */
#define PROBES      11          /* the tone, and five steps of the window on each side */
#define NEAR        2           /* [1], [2]: one step away */
#define BLOCK_MS    20          /* analysis time, independent of how ALSA splits the capture */
#define WINDOW      (CTCSS_WINDOW_MS / BLOCK_MS)
#define RATE_MAX    48000
#define LOW_MAX     (RATE_MAX * BLOCK_MS / 1000 / DECIM)

#define OPEN_SNR_DB   15.0f
#define KEEP_SNR_DB   8.0f
#define OPEN_SEL_DB   6.0f
#define KEEP_SEL_DB   3.0f
#define MIN_LEVEL_DB  (-60.0f)  /* quiet carriers still have to pass both relative tests */
#define TOP_SNR_DB    60.0f

/* A probe measures one frequency: what each block of the window had of it, as a sum of the block's samples turned
 * back by that frequency's phase. The phase runs on from block to block, so the sums of a window add up. */
typedef struct {
    double step;                /* radians per sample, after the decimation */
    double phase;
    float  re[WINDOW], im[WINDOW];
} probe_t;

struct ctcss_det {
    int      block, filled;     /* decimated samples in 20 ms, and how many we have */
    double   full;              /* samples in a full window, after the decimation */
    uint64_t want;

    double   dc, track;         /* slow estimate of the converter offset, detector only */
    bool     first;

    /* the decimation: each stage is the sum of its last DECIM inputs */
    int32_t  hist[STAGES][DECIM], sum[STAGES];
    int      at, skip;
    float    low[LOW_MAX];

    probe_t  probe[CTCSS_TONES][PROBES];
    int      pos;               /* the block that is written next */

    int      found;             /* the tone that is told */
    int      cand, good, bad;   /* the one that may be next, and for how many blocks; blocks without the found one */
    int      best;              /* the strongest, for ctcss_det_look() */
    float    level_db[CTCSS_TONES], snr_db[CTCSS_TONES], sel_db[CTCSS_TONES];
};

ctcss_det_t *ctcss_det_new(int rate, int frame)
{
    static const double OFF[PROBES] = { 0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5 };
    if (rate < 8000 || rate > RATE_MAX || frame <= 0)
        return NULL;
    ctcss_det_t *d = calloc(1, sizeof *d);
    if (!d)
        return NULL;
    double low_rate = (double)rate / DECIM;
    d->track = 1.0 - exp(-TWO_PI * 10.0 / rate);
    d->block = (int)lrint(low_rate * BLOCK_MS / 1000);
    d->full = WINDOW * d->block;
    double bin = low_rate / d->full;                    /* one step of the window, Hz */
    for (int t = 1; t < CTCSS_TONES; t++)
        for (int k = 0; k < PROBES; k++)
            d->probe[t][k].step = TWO_PI * ((double)sa818_ctcss_hz(t) + OFF[k] * bin) / low_rate;
    ctcss_det_reset(d);
    return d;
}

void ctcss_det_free(ctcss_det_t *d) { free(d); }

void ctcss_det_reset(ctcss_det_t *d)
{
    for (int t = 1; t < CTCSS_TONES; t++) {
        for (int k = 0; k < PROBES; k++) {
            probe_t *p = &d->probe[t][k];
            p->phase = 0.0;
            memset(p->re, 0, sizeof p->re);
            memset(p->im, 0, sizeof p->im);
        }
        d->level_db[t] = -120.0f;
        d->snr_db[t] = d->sel_db[t] = 0.0f;
    }
    memset(d->hist, 0, sizeof d->hist);
    memset(d->sum, 0, sizeof d->sum);
    d->at = d->skip = d->filled = d->pos = 0;
    d->first = true;
    d->found = d->cand = d->good = d->bad = d->best = 0;
}

void ctcss_det_want(ctcss_det_t *d, uint64_t tones)
{
    tones &= (((uint64_t)1 << CTCSS_TONES) - 1) & ~(uint64_t)1;
    if (tones == d->want)
        return;
    d->want = tones;
    ctcss_det_reset(d);
}

/* What this block has of one frequency, into the place of the oldest block. */
static void measure(probe_t *p, const float *x, int m, int pos)
{
    double c = cos(p->phase), s = sin(p->phase);
    const double dc = cos(p->step), ds = sin(p->step);
    double re = 0.0, im = 0.0;
    for (int i = 0; i < m; i++) {
        re += x[i] * c;
        im -= x[i] * s;
        double n = c * dc - s * ds;
        s = s * dc + c * ds;
        c = n;
    }
    p->re[pos] = (float)re;
    p->im[pos] = (float)im;
    p->phase = fmod(p->phase + p->step * m, TWO_PI);
}

static double window_power(const probe_t *p)
{
    double re = 0.0, im = 0.0;
    for (int w = 0; w < WINDOW; w++) {
        re += p->re[w];
        im += p->im[w];
    }
    return re * re + im * im;
}

static float db10(double ratio) { return (float)(10.0 * log10(ratio)); }

/* Is tone t there in the window as it is now? held: it was found, and less keeps it. */
static bool there(ctcss_det_t *d, int t, bool held)
{
    double pw[PROBES], around = 0.0;
    for (int k = 0; k < PROBES; k++)
        pw[k] = window_power(&d->probe[t][k]);
    for (int k = NEAR + 1; k < PROBES; k++)
        around += pw[k];
    around /= PROBES - NEAR - 1;
    double next = pw[1] > pw[2] ? pw[1] : pw[2];
    double peak = 2.0 * sqrt(pw[0]) / d->full / 32768.0;
    d->level_db[t] = (float)(20.0 * log10(peak + 1e-9));
    d->snr_db[t] = db10((pw[0] + 1.0) / (around + 1.0));
    d->sel_db[t] = db10((pw[0] + 1.0) / (next + 1.0));
    if (d->snr_db[t] > TOP_SNR_DB) d->snr_db[t] = TOP_SNR_DB;
    return d->level_db[t] >= MIN_LEVEL_DB &&
           d->snr_db[t] >= (held ? KEEP_SNR_DB : OPEN_SNR_DB) &&
           d->sel_db[t] >= (held ? KEEP_SEL_DB : OPEN_SEL_DB);
}

static void analyse(ctcss_det_t *d)
{
    for (int t = 1; t < CTCSS_TONES; t++)
        if (d->want & CTCSS_BIT(t))
            for (int k = 0; k < PROBES; k++)
                measure(&d->probe[t][k], d->low, d->block, d->pos);
    d->pos = (d->pos + 1) % WINDOW;

    int strongest = 0;
    bool kept = false;
    for (int t = 1; t < CTCSS_TONES; t++) {
        if (!(d->want & CTCSS_BIT(t)))
            continue;
        bool is = there(d, t, t == d->found);
        if (t == d->found)
            kept = is;
        else if (is && (!strongest || d->level_db[t] > d->level_db[strongest]))
            strongest = t;
        if (!d->best || d->level_db[t] > d->level_db[d->best])
            d->best = t;
    }
    if (d->found) {
        d->bad = kept ? 0 : d->bad + 1;
        if (d->bad * BLOCK_MS >= CTCSS_GONE_MS)
            d->found = d->cand = d->good = d->bad = 0;
        return;
    }
    if (strongest && strongest == d->cand) {
        d->good++;
    } else {
        d->cand = strongest;
        d->good = strongest ? 1 : 0;
    }
    if (d->cand && d->good * BLOCK_MS >= CTCSS_FOUND_MS) {
        d->found = d->cand;
        d->cand = d->good = d->bad = 0;
    }
}

/* Advance the window by samples, never by reads. Replacing a whole block with a short read shrinks
 * the window and puts even a pure tone into its neighbours' bins. Keep partial blocks across calls. */
int ctcss_det_push(ctcss_det_t *d, const int16_t *pcm, int n)
{
    if (!d->want || n <= 0)
        return d->found;
    if (d->first) {
        d->dc = pcm[0];
        d->first = false;
    }
    for (int i = 0; i < n; i++) {
        /* DC leaks into the side bins when the window spans a non-integral
         * number of cycles. Track only the offset, well below the lowest tone. */
        double x = pcm[i] - d->dc;
        d->dc += d->track * x;
        int32_t v = (int32_t)lrint(x);
        for (int s = 0; s < STAGES; s++) {
            d->sum[s] += v - d->hist[s][d->at];
            d->hist[s][d->at] = v;
            v = d->sum[s];
        }
        d->at = (d->at + 1) % DECIM;
        if (++d->skip == DECIM) {
            d->skip = 0;
            d->low[d->filled++] = (float)v * (1.0f / (DECIM * DECIM * DECIM));
            if (d->filled == d->block) {
                analyse(d);
                d->filled = 0;
            }
        }
    }
    return d->found;
}

void ctcss_det_look(const ctcss_det_t *d, int *tone, float *level_db, float *snr_db)
{
    int t = d->found ? d->found : d->best;
    if (tone) *tone = d->found;
    if (level_db) *level_db = t ? d->level_db[t] : -120.0f;
    if (snr_db) *snr_db = t ? d->snr_db[t] : 0.0f;
}

/* ---- the tone that goes out ---- */

#define RAMP_MS 10

void ctcss_enc_init(ctcss_enc_t *e, int rate, float level_db)
{
    memset(e, 0, sizeof *e);
    e->rate = rate > 0 ? rate : 16000;
    e->amp = 32768.0 * pow(10.0, (double)level_db / 20.0);
}

void ctcss_enc_off(ctcss_enc_t *e)
{
    e->tone = 0;
    e->gain = e->phase = 0.0;
}

int ctcss_enc_add(ctcss_enc_t *e, int16_t *pcm, int n, int stride, int tone)
{
    const double slope = 1000.0 / ((double)RAMP_MS * e->rate);
    int cut = 0;
    if (tone < 0 || tone >= CTCSS_TONES) tone = 0;
    if (!e->tone && !tone)
        return 0;
    for (int i = 0; i < n; i++) {
        if (e->tone != tone) {                  /* the one that sounds goes first */
            e->gain -= slope;
            if (e->gain <= 0.0) {
                e->gain = 0.0;
                e->tone = tone;
                e->phase = 0.0;
                e->step = TWO_PI * (double)sa818_ctcss_hz(tone) / e->rate;
            }
        } else if (e->gain < 1.0) {
            e->gain += slope;
            if (e->gain > 1.0) e->gain = 1.0;
        }
        if (!e->tone)
            continue;
        long v = pcm[(size_t)i * (size_t)stride] + lrint(e->amp * e->gain * sin(e->phase));
        e->phase += e->step;
        if (e->phase >= TWO_PI) e->phase -= TWO_PI;
        if (v > 32767 || v < -32768) cut++;
        pcm[(size_t)i * (size_t)stride] = (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
    }
    return cut;
}
