#include "meter.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define LOG2N 9
#define HOP   (METER_WINDOW / 2)
#define BINS  (METER_WINDOW / 2 / METER_BANDS)      /* in one band */

_Static_assert(1 << LOG2N == METER_WINDOW, "the transform is for another window");

/* One half of a high-pass of the 4th order (Butterworth): 24 dB more for every octave down. */
typedef struct { double b, a1, a2, s1, s2; } half_t;

struct meter {
    int      rate;
    half_t   high[2];
    double   from_hz;                   /* 0: none */
    int      settle;                    /* samples that are still for getting used to it; < 0: the next one is the first */
    int      clip_low, clip_high;       /* clipped: at these, and beyond */
    /* the reading that is begun */
    int      samples, clipped, windows;
    double   peak, sum;                 /* the highest, and all the squares together */
    double   band[METER_BANDS];         /* mean squares, of all its windows */
    /* the window that is being filled */
    int      n;
    float    in[METER_WINDOW];
    /* tables and room for the transform */
    float    hann[METER_WINDOW], cosine[HOP], sine[HOP];
    float    re[METER_WINDOW], im[METER_WINDOW];
    uint16_t back[METER_WINDOW];
    double   scale;                     /* from the square of a line to the mean square it stands for */
};

meter_t *meter_new(int sample_rate, double from_hz)
{
    meter_t *m = sample_rate > 0 ? calloc(1, sizeof *m) : NULL;
    if (!m)
        return NULL;
    double squares = 0;
    m->rate    = sample_rate;
    m->from_hz = from_hz > 0 && from_hz < sample_rate / 2.0 ? from_hz : 0.0;
    for (int k = 0; k < 2 && m->from_hz > 0; k++) {
        double w = 2.0 * M_PI * m->from_hz / sample_rate, al = sin(w) * cos(M_PI / 8 * (k ? 3 : 1)), a0 = 1.0 + al;     /* 1 / 2Q */
        m->high[k] = (half_t){ .b = (1.0 + cos(w)) / 2.0 / a0, .a1 = -2.0 * cos(w) / a0, .a2 = (1.0 - al) / a0 };
    }
    m->settle = -1;
    meter_clip_at(m, -METER_CLIP, METER_CLIP);
    for (int i = 0; i < METER_WINDOW; i++) {
        double w = 0.5 - 0.5 * cos(2.0 * M_PI * i / METER_WINDOW);
        m->hann[i] = (float)w;
        squares += w * w;
        for (int b = 0; b < LOG2N; b++)
            if (i & 1 << b) m->back[i] |= (uint16_t)(1 << (LOG2N - 1 - b));
    }
    for (int i = 0; i < HOP; i++) {
        m->cosine[i] = (float)cos(2.0 * M_PI * i / METER_WINDOW);
        m->sine[i]   = (float)-sin(2.0 * M_PI * i / METER_WINDOW);
    }
    m->scale = 1.0 / (METER_WINDOW * squares);
    return m;
}

void meter_free(meter_t *m) { free(m); }

double meter_band_hz(const meter_t *m) { return (double)m->rate / (2 * METER_BANDS); }

void meter_clip_at(meter_t *m, int low, int high)
{
    m->clip_low  = low;
    m->clip_high = high;
}

static void begin(meter_t *m)
{
    m->samples = m->clipped = m->windows = 0;
    m->peak = m->sum = 0;
    memset(m->band, 0, sizeof m->band);
}

void meter_cut(meter_t *m)
{
    m->n = 0;
    m->settle = -1;
}

void meter_reset(meter_t *m)
{
    begin(m);
    meter_cut(m);
}

/* The window is full: its spectrum (a radix-2 transform) goes into the bands, and its second half begins the next one. */
static void window(meter_t *m)
{
    for (int i = 0; i < METER_WINDOW; i++) {
        m->re[m->back[i]] = m->in[i] * m->hann[i];
        m->im[i] = 0.0f;
    }
    for (int half = 1; half < METER_WINDOW; half *= 2) {
        int step = HOP / half;
        for (int at = 0; at < METER_WINDOW; at += 2 * half)
            for (int k = 0; k < half; k++) {
                float c = m->cosine[k * step], s = m->sine[k * step];
                int   a = at + k, b = a + half;
                float re = m->re[b] * c - m->im[b] * s, im = m->re[b] * s + m->im[b] * c;
                m->re[b] = m->re[a] - re;
                m->im[b] = m->im[a] - im;
                m->re[a] += re;
                m->im[a] += im;
            }
    }
    for (int k = 0; k <= HOP; k++) {    /* a line stands for its mirror image too, but for the first and the last one */
        double p = ((double)m->re[k] * m->re[k] + (double)m->im[k] * m->im[k]) * m->scale;
        int    b = k / BINS;
        m->band[b < METER_BANDS ? b : METER_BANDS - 1] += k == 0 || k == HOP ? p : 2.0 * p;
    }
    m->windows++;
    memcpy(m->in, m->in + HOP, HOP * sizeof *m->in);
    m->n = HOP;
}

static double above(half_t *h, double x)
{
    double y = h->b * x + h->s1;
    h->s1 = -2.0 * h->b * x - h->a1 * y + h->s2;
    h->s2 = h->b * x - h->a2 * y;
    return y;
}

/* What is left of x above from_hz. The first one after a cut is taken for where this converter stands. */
static double high(meter_t *m, double x)
{
    half_t *h = m->high;
    if (m->settle < 0) {
        h[0].s1 = -h[0].b * x;
        h[0].s2 = h[0].b * x;
        h[1].s1 = h[1].s2 = 0.0;
        m->settle = m->rate / 100;
    }
    return above(&h[1], above(&h[0], x));
}

void meter_push(meter_t *m, const int16_t *pcm, int n)
{
    for (int i = 0; i < n; i++) {
        double x = pcm[i];
        if (m->from_hz > 0) {
            x = high(m, x);
            if (m->settle > 0) { m->settle--; continue; }
        }
        double v = fabs(x);
        if (v > m->peak) m->peak = v;
        if (pcm[i] <= m->clip_low || pcm[i] >= m->clip_high) m->clipped++;
        m->sum += x * x;
        m->samples++;
        m->in[m->n++] = (float)(x / 32768.0);
        if (m->n == METER_WINDOW) window(m);
    }
}

static double db_of(double square)      /* never above full scale: a high-pass can make a little more of what clips */
{
    double db = square > 0.0 ? 10.0 * log10(square) : METER_FLOOR_DB;
    return db < METER_FLOOR_DB ? METER_FLOOR_DB : db > 0.0 ? 0.0 : db;
}

void meter_take(meter_t *m, meter_read_t *out)
{
    memset(out, 0, sizeof *out);
    out->samples  = m->samples;
    out->clipped  = m->clipped;
    out->spectrum = m->windows > 0;
    out->peak_db  = db_of(m->peak / 32768.0 * (m->peak / 32768.0));
    out->rms_db   = db_of(m->samples ? m->sum / m->samples / (32768.0 * 32768.0) : 0.0);
    for (int b = 0; b < METER_BANDS; b++)
        out->band_db[b] = db_of(m->windows ? m->band[b] / m->windows : 0.0);
    begin(m);
}
