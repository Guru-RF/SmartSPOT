#include "calibrate.h"

#include <math.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#define CLIP        32700       /* |sample| from here is full scale (audio.c)                 */
#define OPEN_MS     200         /* after the squelch opened: its click, the end of the noise  */
#define CLOSE_MS    100         /* before it closed: the noise it closed on                   */

#define IN_BAND_DB  25.0        /* a voice has not this much less at 300..2700 Hz than in all (hum, CTCSS) */

enum { B_OPEN = 1, B_VOICE = 2, B_DIGIT = 4 };

typedef struct {
    float   rms;
    int16_t peak, clipped;
    uint8_t what;
} block_t;

struct calmeter {
    voicegate_t *vg;
    int          block_ms10;    /* 0.1 ms */
    int          cap;
    _Atomic int  n, voice, clipped, hot;
    int          from;          /* the first block of this over; the thread that puts in */
    block_t      b[];
};

calmeter_t *calmeter_new(int rate, int block, int max_ms)
{
    voicegate_t *vg = voicegate_new(rate, block, 0);
    if (!vg)
        return NULL;
    int ms10 = block * 10000 / rate, cap = max_ms * 10 / ms10 + 2;
    calmeter_t *m = calloc(1, sizeof *m + (size_t)cap * sizeof m->b[0]);
    if (!m) {
        voicegate_free(vg);
        return NULL;
    }
    voicegate_watch(vg, true);
    m->vg = vg;
    m->block_ms10 = ms10;
    m->cap = cap;
    return m;
}

void calmeter_free(calmeter_t *m)
{
    if (!m)
        return;
    voicegate_free(m->vg);
    free(m);
}

static double db(double v) { return v >= 1.0 ? 20.0 * log10(v / 32768.0) : -90.3; }

void calmeter_begin(calmeter_t *m)
{
    voicegate_reset(m->vg);
    atomic_store(&m->voice, 0);
    atomic_store(&m->clipped, 0);
    atomic_store(&m->hot, 0);
    m->from = 0;
    atomic_store(&m->n, 0);
}

void calmeter_push(calmeter_t *m, const int16_t *pcm, int n, bool opened, voicegate_sound_t sound)
{
    int at = atomic_load(&m->n), peak = 0, clipped = 0;
    double sum = 0.0;
    if (opened)
        voicegate_reset(m->vg);
    voicegate_push(m->vg, pcm, n, sound);
    if (at >= m->cap || n <= 0)
        return;
    for (int i = 0; i < n; i++) {
        int v = pcm[i] < 0 ? -(int)pcm[i] : pcm[i];
        if (v > peak) peak = v;
        if (v >= CLIP) clipped++;
        sum += (double)v * v;
    }
    bool voice = sound == VG_SOUND && voicegate_voice(m->vg) &&
                 voicegate_frame(m->vg)->level_db > db(sqrt(sum / n)) - IN_BAND_DB;
    m->b[at] = (block_t){
        .rms = (float)sqrt(sum / n), .peak = (int16_t)(peak > 32767 ? 32767 : peak),
        .clipped = (int16_t)(clipped > 32767 ? 32767 : clipped),
        .what = (uint8_t)((opened ? B_OPEN : 0) | (voice ? B_VOICE : 0) | (sound != VG_SOUND ? B_DIGIT : 0)),
    };
    atomic_store(&m->n, at + 1);            /* published last */
    if (voice)
        atomic_fetch_add(&m->voice, 1);
    if (opened)
        m->from = at;
    int late = at - CLOSE_MS * 10 / m->block_ms10;      /* by now it was not the noise that the squelch closes on */
    if (late < m->from + OPEN_MS * 10 / m->block_ms10)
        return;
    if (m->b[late].clipped)
        atomic_fetch_add(&m->clipped, 1);
    if (db(m->b[late].peak) >= CAL_HOT_DB)
        atomic_fetch_add(&m->hot, 1);
}

int calmeter_carrier_ms(const calmeter_t *m) { return atomic_load(&m->n) * m->block_ms10 / 10; }
int calmeter_voice_ms(const calmeter_t *m)   { return atomic_load(&m->voice) * m->block_ms10 / 10; }

int calmeter_clipped(const calmeter_t *m)    { return atomic_load(&m->clipped); }
int calmeter_hot(const calmeter_t *m)        { return atomic_load(&m->hot); }

static int by_size(const void *a, const void *b)
{
    float x = *(const float *)a, y = *(const float *)b;
    return x < y ? -1 : x > y;
}

void calmeter_judge(const calmeter_t *m, cal_result_t *out)
{
    int n = atomic_load(&m->n), nv = 0, na = 0;
    int open = OPEN_MS * 10 / m->block_ms10, close = CLOSE_MS * 10 / m->block_ms10;
    memset(out, 0, sizeof *out);
    out->loud_db = out->top_db = out->noise_db = out->speech_db = -90.3;
    out->verdict = n ? CAL_NO_VOICE : CAL_NO_CARRIER;
    if (!n)
        return;
    float *buf = malloc(4 * (size_t)n * sizeof *buf);
    if (!buf)
        return;
    float *vpeak = buf, *vrms = buf + n, *apeak = buf + 2 * n, *arms = buf + 3 * n;

    for (int from = 0, to; from < n; from = to) {       /* one over after another */
        for (to = from + 1; to < n && !(m->b[to].what & B_OPEN); to++) { }
        for (int i = from + open; i < to - close; i++) {
            const block_t *b = &m->b[i];
            if (b->what & B_DIGIT)
                continue;
            if (b->clipped)
                out->clipped++;
            apeak[na] = b->peak;
            arms[na++] = b->rms;
            if (b->what & B_VOICE) {
                vpeak[nv] = b->peak;
                vrms[nv++] = b->rms;
            }
        }
    }
    out->voice_ms = nv * m->block_ms10 / 10;
    if (nv) {
        qsort(vpeak, (size_t)nv, sizeof *buf, by_size);
        qsort(vrms,  (size_t)nv, sizeof *buf, by_size);
        qsort(apeak, (size_t)na, sizeof *buf, by_size);
        qsort(arms,  (size_t)na, sizeof *buf, by_size);
        out->loud_db   = db(vpeak[nv * 95 / 100]);
        out->speech_db = db(vrms[nv / 2]);
        out->top_db    = db(apeak[na > CAL_CLICKS ? na - 1 - CAL_CLICKS : 0]);
        out->noise_db  = db(arms[na / 10]);
        double up = CAL_LOUD_DB - out->loud_db, most = CAL_TOP_DB - out->top_db;
        out->verdict   = out->clipped > CAL_CLICKS ? CAL_CLIPPED : out->voice_ms < CAL_NEED_MS ? CAL_LITTLE
                       : out->speech_db - out->noise_db < CAL_SNR_DB ? CAL_NOISY : CAL_OK;
        if (out->verdict == CAL_OK)
            out->change_db = up < most ? up : most;
    }
    free(buf);
}
