#include "voicegate.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define FS          8000            /* the analysis runs at 8 kHz               */
#define WIN         320             /* 40 ms: three periods of the lowest voice (75 Hz) */
#define LAG_MIN     (FS / 400)
#define LAG_MAX     (FS / 75 + 1)
#define ORDER       4               /* two sines are foretold by four samples   */

#define LEVEL_DB    (-52.0f)        /* quieter than this is no voice            */
#define WATCH_DB    (-64.0f)        /* ... while the input gain may be far too low */
#define PERIODIC    0.55f           /* from here a block repeats itself         */
#define RESIDUAL    0.0060f         /* below this it is one or two sines        */
#define RUN_MIN     3               /* blocks in a row before a run counts      */
#define LINE        0.70f           /* this share in one spectral line, and the  */
#define LINE_STAYS  0.015f          /* line stays where it was: a tone in noise */
#define LINE_ONLY   0.93f           /* this share: a tone, moving or not        */
#define LINE_STEP   25              /* Hz between two looked at                 */
#define NEED_MS     100             /* voiced sound needed ...                  */
#define WITHIN_MS   1000            /* ... within this time                     */
#define GLIDE       0.030f          /* pitch moves by this share inside a run   */
#define TIMBRE      0.08f           /* or the weight of the spectrum by this    */
#define STEP        0.16f           /* a larger pitch jump ends the run         */

#define BACK_MS     40              /* newest audio that waits for a digit      */
#define RING_MAX    64              /* blocks                                   */
#define BEFORE_MAX  ((VOICEGATE_BEFORE_MS + 4) / 5)     /* ... and VG_BEFORE's, at the shortest block (5 ms) */

typedef struct { double b0, b1, b2, a1, a2, z1, z2; } biquad_t;

struct voicegate {
    int       rate, block, dec;
    biquad_t  anti[2];              /* before the decimation                    */
    biquad_t  hp[2], lp;            /* 300 .. 2700 Hz                           */
    int       phase;
    float     win[WIN];
    int       fill;                 /* valid samples at the end of win          */

    uint8_t   counted[RING_MAX];    /* per block of the last WITHIN_MS: voiced, in a moving run */
    int       hpos, hlen;
    int       run;                  /* blocks of the present run                */
    float     lag_lo, lag_hi, tim_lo, tim_hi;
    float     last_lag;
    float     last_line;            /* Hz of the strongest line, the block before */
    float     hann[WIN];
    bool      moved;

    bool      open;
    bool      watch;                /* looks on after the verdict               */
    bool      digit;                /* the block before was one                 */
    voicegate_frame_t f;
    voicegate_tally_t t;

    int16_t  *buf;                  /* kept blocks, cap * block samples         */
    int       len[RING_MAX + BEFORE_MAX];
    int       cap, head, count, back;
    int       room, before;         /* VG_BEFORE: how many may be kept, how many of the kept are */
};

static void low_high(biquad_t *q, double fs, double fc, double Q, bool high)
{
    double w = 2.0 * M_PI * fc / fs, c = cos(w), al = sin(w) / (2.0 * Q), a0 = 1.0 + al;
    double k = high ? (1.0 + c) / 2.0 : (1.0 - c) / 2.0;
    memset(q, 0, sizeof *q);
    q->b0 = k / a0;
    q->b1 = (high ? -2.0 : 2.0) * k / a0;
    q->b2 = k / a0;
    q->a1 = -2.0 * c / a0;
    q->a2 = (1.0 - al) / a0;
}

static double run_biquad(biquad_t *q, double x)
{
    double y = q->b0 * x + q->z1;
    q->z1 = q->b1 * x - q->a1 * y + q->z2;
    q->z2 = q->b2 * x - q->a2 * y;
    return y;
}

voicegate_t *voicegate_new(int rate, int block, int preroll_ms)
{
    if (rate < FS || rate % FS || rate > 6 * FS || block < rate / 200 || block > rate / 10 || preroll_ms < 0)
        return NULL;
    voicegate_t *g = calloc(1, sizeof *g);
    if (!g)
        return NULL;
    g->rate = rate;
    g->block = block;
    g->dec = rate / FS;
    int ms10 = block * 10000 / rate;            /* 0.1 ms */
    g->back = (BACK_MS * 10 + ms10 - 1) / ms10;
    g->cap  = (preroll_ms * 10 + ms10 - 1) / ms10 + g->back;
    g->hlen = WITHIN_MS * 10 / ms10;
    if (g->cap > RING_MAX) g->cap = RING_MAX;
    if (g->hlen > RING_MAX) g->hlen = RING_MAX;
    g->room = (VOICEGATE_BEFORE_MS * 10 + ms10 - 1) / ms10;    /* on top: the over keeps all it kept without them */
    g->cap += g->room;
    g->buf = calloc((size_t)g->cap * (size_t)block, sizeof *g->buf);
    if (!g->buf) {
        free(g);
        return NULL;
    }
    low_high(&g->anti[0], rate, 3300.0, 0.541, false);
    low_high(&g->anti[1], rate, 3300.0, 1.307, false);
    low_high(&g->hp[0], FS, 300.0, 0.541, true);
    low_high(&g->hp[1], FS, 300.0, 1.307, true);
    for (int i = 0; i < WIN; i++)
        g->hann[i] = (float)(0.5 - 0.5 * cos(2.0 * M_PI * (i + 0.5) / WIN));
    low_high(&g->lp, FS, 2700.0, 0.707, false);
    voicegate_reset(g);
    return g;
}

void voicegate_free(voicegate_t *g)
{
    if (!g)
        return;
    free(g->buf);
    free(g);
}

static void run_end(voicegate_t *g)
{
    g->run = 0;
    g->moved = false;
}

void voicegate_reset(voicegate_t *g)
{
    /* the filters go on: the card's offset is the same in the next over */
    memset(g->counted, 0, sizeof g->counted);
    g->hpos = 0;
    g->fill = 0;
    g->open = g->digit = false;
    g->head = g->count = g->before = 0;
    memset(&g->f, 0, sizeof g->f);
    memset(&g->t, 0, sizeof g->t);
    g->t.need = (NEED_MS * (g->rate / 1000) + g->block - 1) / g->block;
    g->last_line = 0.0f;
    run_end(g);
}

/* What an ORDER-long linear predictor cannot foretell, as a share of the energy
 * (least squares over the window: exact for steady sines, whatever their phase). */
static float residual_of(const float *x, int n)
{
    double R[ORDER + 1][ORDER + 1], A[ORDER][ORDER + 1];
    for (int i = 0; i <= ORDER; i++)
        for (int j = i; j <= ORDER; j++) {
            double s = 0.0;
            for (int t = ORDER; t < n; t++) s += (double)x[t - i] * (double)x[t - j];
            R[i][j] = R[j][i] = s;
        }
    double e0 = R[0][0];
    if (e0 <= 0.0)
        return 0.0f;
    for (int i = 0; i < ORDER; i++) {
        for (int j = 0; j < ORDER; j++) A[i][j] = R[i + 1][j + 1];
        A[i][i] += 1e-7 * e0;                   /* one sine leaves it singular */
        A[i][ORDER] = R[i + 1][0];
    }
    for (int i = 0; i < ORDER; i++) {
        int p = i;
        for (int k = i + 1; k < ORDER; k++) if (fabs(A[k][i]) > fabs(A[p][i])) p = k;
        for (int j = 0; j <= ORDER; j++) { double t = A[i][j]; A[i][j] = A[p][j]; A[p][j] = t; }
        for (int k = i + 1; k < ORDER; k++) {
            double m = A[k][i] / A[i][i];
            for (int j = i; j <= ORDER; j++) A[k][j] -= m * A[i][j];
        }
    }
    double w[ORDER], left = e0;
    for (int i = ORDER - 1; i >= 0; i--) {
        double s = A[i][ORDER];
        for (int j = i + 1; j < ORDER; j++) s -= A[i][j] * w[j];
        w[i] = s / A[i][i];
        left -= w[i] * R[i + 1][0];
    }
    double r = left / e0;
    return (float)(r < 0.0 ? 0.0 : r > 1.0 ? 1.0 : r);
}

/* The strongest spectral line: its share of the energy, and where it is. */
static float strongest_line(const voicegate_t *g, float *hz)
{
    enum { LO = 250 / LINE_STEP, HI = 2800 / LINE_STEP };
    double p[HI + 1], all = 1e-9;
    int top = LO + 2;
    for (int k = LO; k <= HI; k++) {
        double c = 2.0 * cos(2.0 * M_PI * k * LINE_STEP / FS), s1 = 0.0, s2 = 0.0;
        for (int i = 0; i < WIN; i++) {
            double s0 = (double)(g->win[i] * g->hann[i]) + c * s1 - s2;
            s2 = s1;
            s1 = s0;
        }
        p[k] = s1 * s1 + s2 * s2 - c * s1 * s2;
        all += p[k];
        if (k >= LO + 2 && k <= HI - 2 && p[k] > p[top]) top = k;
    }
    double d = p[top - 1] - 2.0 * p[top] + p[top + 1];
    double off = fabs(d) > 1e-9 ? 0.5 * (p[top - 1] - p[top + 1]) / d : 0.0;
    if (off > 1.0 || off < -1.0) off = 0.0;
    *hz = (float)((top + off) * LINE_STEP);
    return (float)((p[top - 2] + p[top - 1] + p[top] + p[top + 1] + p[top + 2]) / all);
}

static void analyse(voicegate_t *g)
{
    voicegate_frame_t *f = &g->f;
    const float *x = g->win;
    double e = 0.0, c1 = 0.0;
    for (int i = 0; i < WIN; i++) e += (double)x[i] * x[i];
    for (int i = 1; i < WIN; i++) c1 += (double)x[i] * x[i - 1];
    memset(f, 0, sizeof *f);
    f->level_db = (float)(10.0 * log10(e / WIN / (32768.0 * 32768.0) + 1e-12));
    if (f->level_db < (g->watch ? WATCH_DB : LEVEL_DB))
        return;
    f->timbre = (float)(c1 / e);

    double r[LAG_MAX + 2];
    double best = 0.0;
    for (int l = LAG_MIN - 1; l <= LAG_MAX + 1; l++) {
        double s = 0.0, ea = 0.0, eb = 0.0;
        for (int i = l; i < WIN; i++) {
            s  += (double)x[i] * x[i - l];
            ea += (double)x[i] * x[i];
            eb += (double)x[i - l] * x[i - l];
        }
        r[l] = s / sqrt(ea * eb + 1.0);
        if (l >= LAG_MIN && l <= LAG_MAX && r[l] > best) best = r[l];
    }
    /* the shortest period that is nearly as good as the best: not its double */
    for (int l = LAG_MIN; l <= LAG_MAX; l++)
        if (r[l] >= 0.90 * best && r[l] >= r[l - 1] && r[l] >= r[l + 1]) {
            double d = r[l - 1] - 2.0 * r[l] + r[l + 1];
            f->lag = l;
            f->periodicity = (float)r[l];
            /* the period between two samples, for the glide */
            float fine = (float)l + (float)(d < -1e-9 ? 0.5 * (r[l - 1] - r[l + 1]) / d : 0.0);
            f->residual = residual_of(x, WIN);
            f->voiced = f->periodicity >= PERIODIC && f->residual >= RESIDUAL;
            if (f->voiced) {
                float hz;
                f->line = strongest_line(g, &hz);
                bool stays = fabsf(hz - g->last_line) <= LINE_STAYS * hz;
                g->last_line = hz;
                if (f->line >= LINE_ONLY || (f->line >= LINE && stays))
                    f->voiced = false;
            }
            if (f->voiced) {
                if (g->run && fabsf(fine - g->last_lag) > STEP * g->last_lag)
                    run_end(g);
                if (!g->run) { g->lag_lo = g->lag_hi = fine; g->tim_lo = g->tim_hi = f->timbre; }
                g->last_lag = fine;
                if (fine < g->lag_lo) g->lag_lo = fine;
                if (fine > g->lag_hi) g->lag_hi = fine;
                if (f->timbre < g->tim_lo) g->tim_lo = f->timbre;
                if (f->timbre > g->tim_hi) g->tim_hi = f->timbre;
            }
            return;
        }
}

static void tally(voicegate_t *g)
{
    const voicegate_frame_t *f = &g->f;
    if (f->level_db < LEVEL_DB)
        return;
    g->t.loud++;
    if (f->voiced)                       g->t.voiced++;
    else if (f->periodicity < PERIODIC)  g->t.noise++;
    else                                 g->t.tones++;
}

static void judge(voicegate_t *g)
{
    g->hpos = (g->hpos + 1) % g->hlen;
    g->counted[g->hpos] = 0;
    if (!g->f.voiced) {
        run_end(g);
        return;
    }
    g->run++;
    if (g->run < RUN_MIN)
        return;
    bool was = g->moved;
    g->moved = g->moved || g->lag_hi - g->lag_lo >= GLIDE * g->lag_lo || g->tim_hi - g->tim_lo >= TIMBRE;
    if (!g->moved)
        return;
    g->counted[g->hpos] = 1;
    if (!was)                                   /* it moves: its beginning counts too */
        for (int k = 1; k < g->run && k < g->hlen; k++)
            g->counted[(g->hpos - k + g->hlen) % g->hlen] = 1;
    int sum = 0;
    for (int k = 0; k < g->hlen; k++) sum += g->counted[k];
    if (sum > g->t.best && !g->open) g->t.best = sum;
    if (sum * g->block >= NEED_MS * (g->rate / 1000))
        g->open = true;
}

bool voicegate_push(voicegate_t *g, const int16_t *pcm, int n, voicegate_sound_t sound)
{
    if (n <= 0 || n > g->block)
        return g->open;
    if (sound == VG_BEFORE) {           /* only kept, ahead of the over: first thing after a reset, and no more of it than room */
        if (g->open || g->t.blocks || g->before >= g->room || g->count >= g->cap)
            return g->open;
        int slot = (g->head + g->count) % g->cap;
        memcpy(g->buf + (size_t)slot * (size_t)g->block, pcm, (size_t)n * sizeof *pcm);
        g->len[slot] = n;
        g->count++;
        g->before++;
        return g->open;
    }
    if (!g->open) g->t.blocks++;

    /* the filters and the window follow every block, whatever it holds */
    for (int i = 0; i < n; i++) {
        double s = run_biquad(&g->anti[1], run_biquad(&g->anti[0], pcm[i]));
        if (++g->phase < g->dec)
            continue;
        g->phase = 0;
        s = run_biquad(&g->lp, run_biquad(&g->hp[1], run_biquad(&g->hp[0], s)));
        memmove(g->win, g->win + 1, (WIN - 1) * sizeof g->win[0]);
        g->win[WIN - 1] = (float)s;
        if (g->fill < WIN) g->fill++;
    }

    if (sound != VG_SOUND) {
        if (sound == VG_DIGIT && !g->digit) {                   /* the digit's beginning */
            g->count -= g->back < g->count ? g->back : g->count;
            if (g->count <= g->before)                          /* it began with the over: then what came before */
                g->count = g->before = 0;                       /* it is the same digit's beginning, too */
            for (int k = 0; k < g->back; k++)
                g->counted[(g->hpos - k + g->hlen) % g->hlen] = 0;
        }
        g->hpos = (g->hpos + 1) % g->hlen;
        g->counted[g->hpos] = 0;
        g->fill = 0;                                            /* and its end is not looked at */
        run_end(g);
    }
    g->digit = sound == VG_DIGIT;
    if (g->digit)
        return g->open;

    if (g->count == g->cap) {                                   /* no voice yet: the oldest goes */
        g->head = (g->head + 1) % g->cap;
        g->count--;
        if (g->before) g->before--;                             /* from before the squelch opened: not the over's */
        else if (!g->open) g->t.lost++;
    }
    int slot = (g->head + g->count) % g->cap;
    memcpy(g->buf + (size_t)slot * (size_t)g->block, pcm, (size_t)n * sizeof *pcm);
    g->len[slot] = n;
    g->count++;

    if ((!g->open || g->watch) && sound == VG_SOUND && g->fill == WIN) {
        analyse(g);
        if (!g->open) tally(g);
        judge(g);
    }
    return g->open;
}

int voicegate_pop(voicegate_t *g, int16_t *pcm, int cap, bool last)
{
    if (!g->open || g->count <= (last ? 0 : g->back))
        return 0;
    int n = g->len[g->head];
    if (n > cap) n = cap;
    memcpy(pcm, g->buf + (size_t)g->head * (size_t)g->block, (size_t)n * sizeof *pcm);
    g->head = (g->head + 1) % g->cap;
    g->count--;
    if (g->before) g->before--;
    return n;
}

bool voicegate_open(const voicegate_t *g) { return g->open; }
void voicegate_watch(voicegate_t *g, bool on) { g->watch = on; }
bool voicegate_voice(const voicegate_t *g) { return g->counted[g->hpos] != 0; }
const voicegate_frame_t *voicegate_frame(const voicegate_t *g) { return &g->f; }
const voicegate_tally_t *voicegate_tally(const voicegate_t *g) { return &g->t; }
