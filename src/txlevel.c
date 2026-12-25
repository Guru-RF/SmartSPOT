#include "txlevel.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

/* The leveller has the measures of the one for the links (rxnorm.c). */
#define NOBODY_DB   (-65.0f)    /* softer than this nobody speaks                  */
#define PAUSE_DB    18.0f       /* this far below the level it is a pause          */
#define LOUDER      0.35f       /* the level goes this share of the way to a louder
                                 * piece: there in about 50 ms ...                 */
#define SOFTER      0.02f       /* ... and this share to a softer one: in a second */
#define FALL_DB     3.0f        /* the gain goes down by this in 20 ms at most ... */
#define RISE_DB     0.25f       /* ... and up by this: 12 dB in a second           */
#define LEAST_DB    (-20.0f)    /* the gain is this at least                       */
#define HUM_HZ      200.0f      /* hum and CTCSS are below: not measured           */
#define BEND        0.70f       /* of full scale: above it the wave is bent        */

#define CEIL_KNEE   0.8f        /* the ceiling bends from this share of itself     */
#define TONE_SHARE  0.4         /* keep at least 60% of a configured ceiling for speech */

#define SPEECH_HEARD 1e-5       /* an announcement's 20 ms that count: -50 dBFS    */
#define SPEECH_TOP  (0.9f * 32767.0f)   /* its peaks stay under this               */
#define SPEECH_BLK  250         /* ... in blocks of 1/250 s, 4 ms                  */
#define SPEECH_SEE  2           /* ... each as low as the lowest this far around   */

#define SCALE       (1.0f / 32768.0f)
#define MOST_LOOK   64          /* blocks: periods of 1.6 ms still look 100 ms ahead */

enum { AS_IT_CAME, LIVE, HELD };    /* how a block that is held goes out */

typedef struct {
    int      n;
    bool     real;
    uint8_t  how;
    float    db;                /* HELD: at this gain */
    uint32_t seq;
} slot_t;

struct txlevel {
    float    target_db, most_db;    /* where speech is brought to; the gain is this at most   */
    int      piece;                 /* samples in 20 ms: measured in one go                   */
    float    keep, in, above;       /* the measurement's high-pass, and where it is           */
    bool     heard;                 /* this stream has a level                                */
    float    level_db;              /* ... of the loud parts of its speech                    */
    float    gain_db;               /* where the gain is going                                */
    float    gain;                  /* where it is (a factor, at the end of the last block)   */

    int      block, look;           /* samples a block has at most; blocks looked ahead       */
    int      now;                   /* ... in this transmission: look, or 0                   */
    int      at, held;              /* the oldest block held, and how many are                */
    int16_t *buf;                   /* look + 1 blocks: one comes in before one goes out      */
    slot_t   slot[MOST_LOOK + 1];
};

txlevel_t *txlevel_new(int rate, int block, float target_db, float most_db)
{
    if (rate <= 0 || block <= 0)
        return NULL;
    txlevel_t *q = calloc(1, sizeof *q);
    if (!q)
        return NULL;
    q->target_db = target_db;
    q->most_db   = most_db;
    q->piece     = rate >= 50 ? rate / 50 : 1;
    q->keep      = expf(-2.0f * 3.14159265f * HUM_HZ / (float)(rate >= 50 ? rate : 50));
    q->gain      = 1.0f;
    long over = 1000L * block;
    long look = ((long)TXLEVEL_LOOK_MS * rate + over - 1) / over;
    q->look  = look < 1 ? 1 : look > MOST_LOOK ? MOST_LOOK : (int)look;
    q->now   = q->look;
    q->block = block;
    q->buf   = calloc((size_t)(q->look + 1) * (size_t)block, sizeof *q->buf);
    if (!q->buf) {
        free(q);
        return NULL;
    }
    return q;
}

void txlevel_free(txlevel_t *q)
{
    if (!q)
        return;
    free(q->buf);
    free(q);
}

int txlevel_look(const txlevel_t *q) { return q->look; }

void txlevel_start(txlevel_t *q, bool look)
{
    q->now   = look ? q->look : 0;
    q->at    = 0;
    q->held  = 0;
    q->heard = false;
}

void txlevel_stream(txlevel_t *q)
{
    for (int k = 0; k < q->held; k++) {
        slot_t *s = &q->slot[(q->at + k) % (q->look + 1)];
        if (s->how == LIVE) {
            s->how = HELD;
            s->db  = q->gain_db;
        }
    }
    q->heard = false;
}

/* How loud a piece is, what hums left out. */
static float loudness(txlevel_t *q, const int16_t *pcm, int n)
{
    float in = q->in, above = q->above;
    double power = 0.0;
    for (int i = 0; i < n; i++) {
        float x = (float)pcm[i] * SCALE;
        above = q->keep * (above + x - in);
        in    = x;
        power += (double)above * above;
    }
    q->in    = in;
    q->above = above;
    return 10.0f * log10f((float)(power / n) + 1e-12f);
}

/* What a piece says about the level, and where the gain goes then. `part`: how much of 20 ms it is. */
static void follow(txlevel_t *q, float db, float part)
{
    if (db <= NOBODY_DB || (q->heard && db <= q->level_db - PAUSE_DB))
        return;
    if (q->heard) {
        float share = db > q->level_db ? LOUDER : SOFTER;
        if (part < 1.0f)
            share = 1.0f - powf(1.0f - share, part);
        q->level_db += (db - q->level_db) * share;
    } else {
        q->level_db = db;
    }
    float want = fmaxf(fminf(q->target_db - q->level_db, q->most_db), LEAST_DB);
    if (q->heard)           /* otherwise it is another stream: no way from the last one's gain */
        want = fminf(fmaxf(want, q->gain_db - FALL_DB * part), q->gain_db + RISE_DB * part);
    q->gain_db = want;
    q->heard   = true;
}

void txlevel_hear(txlevel_t *q, const int16_t *pcm, int n)
{
    for (int k; n > 0; pcm += k, n -= k) {
        k = n < q->piece ? n : q->piece;
        follow(q, loudness(q, pcm, k), k == q->piece ? 1.0f : (float)k / (float)q->piece);
    }
}

/* The gain, from where it was to where it goes: no step, no click. */
static void set(txlevel_t *q, int16_t *pcm, int n, float db)
{
    if (n <= 0)
        return;
    float from = q->gain, to = powf(10.0f, db / 20.0f);
    for (int i = 0; i < n; i++) {
        float y = (float)pcm[i] * SCALE * (from + (to - from) * (float)(i + 1) / (float)n);
        float over = fabsf(y) - BEND;
        if (over > 0.0f)
            y = copysignf(BEND + (1.0f - BEND) * tanhf(over / (1.0f - BEND)), y);
        pcm[i] = (int16_t)lrintf(y * 32767.0f);
    }
    q->gain = to;
}

int txlevel_pass(txlevel_t *q, int16_t *pcm, int n, bool level, bool real, uint32_t seq, bool *real_out)
{
    int ring = q->look + 1;
    if (n < 0) n = 0;
    if (n > q->block) n = q->block;
    int put = (q->at + q->held) % ring;
    memcpy(q->buf + (size_t)put * (size_t)q->block, pcm, (size_t)n * sizeof *pcm);
    q->slot[put] = (slot_t){ .n = n, .real = real, .how = level ? LIVE : AS_IT_CAME, .seq = seq };
    q->held++;
    if (q->held <= q->now) {        /* the look-ahead fills: nothing goes out yet */
        memset(pcm, 0, (size_t)n * sizeof *pcm);
        if (real_out) *real_out = false;
        return n;
    }
    const slot_t *s = &q->slot[q->at];
    int m = s->n;
    memcpy(pcm, q->buf + (size_t)q->at * (size_t)q->block, (size_t)m * sizeof *pcm);
    if (s->how != AS_IT_CAME)
        set(q, pcm, m, s->how == HELD ? s->db : q->gain_db);
    if (real_out) *real_out = s->real;
    q->at = (q->at + 1) % ring;
    q->held--;
    return m;
}

bool txlevel_holds(const txlevel_t *q)
{
    for (int k = 0; k < q->held; k++)
        if (q->slot[(q->at + k) % (q->look + 1)].real)
            return true;
    return false;
}

void txlevel_drop(txlevel_t *q, uint32_t upto)
{
    for (int k = 0; k < q->held; k++) {
        int w = (q->at + k) % (q->look + 1);
        slot_t *s = &q->slot[w];
        if ((int32_t)(upto - s->seq) >= 0) {        /* also what the decoder made up behind it */
            memset(q->buf + (size_t)w * (size_t)q->block, 0, (size_t)s->n * sizeof *q->buf);
            s->real = false;
        }
    }
}

/* ---- the ceiling ---- */

void txceil_init(txceil_t *c, float limit_db)
{
    float top = powf(10.0f, limit_db / 20.0f);
    if (top > 1.0f)
        top = 1.0f;
    c->on   = top < 1.0f;
    c->top  = top;
    c->knee = CEIL_KNEE * top;
}

txceil_t txceil_reserve(const txceil_t *c, double *peak)
{
    /* A fixed allocation keeps the tone steady through loud words and pauses. With
     * no configured ceiling only the 16-bit range limits the sum. Round the two
     * peaks separately, as txceil_block and the final mixer do. */
    long budget = lrintf(c->top * 32767.0f);
    if (c->on && *peak > TONE_SHARE * budget)
        *peak = TONE_SHARE * budget;
    float top = (float)(budget - lrint(*peak)) / 32767.0f;
    return (txceil_t){ .on = true, .top = top, .knee = CEIL_KNEE * top };
}

float txceil_one(const txceil_t *c, float v)
{
    float top = c->top, knee = c->knee, m = fabsf(v);
    return m > knee ? copysignf(knee + (top - knee) * tanhf((m - knee) / (top - knee)), v) : v;
}

void txceil_block(const txceil_t *c, int16_t *pcm, int n, int stride)
{
    if (!c->on)
        return;                         /* at full scale: the samples are not touched */
    for (int i = 0; i < n; i++, pcm += stride)
        *pcm = (int16_t)lrintf(txceil_one(c, (float)*pcm * SCALE) * 32767.0f);
}

/* ---- the announcements ---- */

static int16_t to16(float v)
{
    return v > 32767.0f ? 32767 : v < -32768.0f ? -32768 : (int16_t)lrintf(v);
}

void txlevel_speech(int16_t *pcm, int n, int rate, float level_db)
{
    if (!pcm || n <= 0 || rate <= 0)
        return;
    /* how loud the speech is: the mean power of the 20 ms that are heard (and the peak of all those 20 ms) */
    int piece = rate / 50 > 0 ? rate / 50 : 1, pieces = 0, peak = 0;
    double sum = 0.0;
    for (int at = 0; at + piece <= n; at += piece) {
        double power = 0.0;
        for (int i = at; i < at + piece; i++) {
            int v = pcm[i] < 0 ? -pcm[i] : pcm[i];
            if (v > peak) peak = v;
            power += (double)pcm[i] * pcm[i];
        }
        power /= (double)piece * 32768.0 * 32768.0;
        if (power > SPEECH_HEARD) {
            sum += power;
            pieces++;
        }
    }
    float level = pieces > 0 ? 10.0f * log10f((float)(sum / pieces)) : -120.0f;
    float gain  = powf(10.0f, (level_db - level) / 20.0f);

    /* the peaks: what each block needs to stay under the top, then the least of it and its neighbours */
    int blk = rate / SPEECH_BLK > 0 ? rate / SPEECH_BLK : 1;
    int nb  = (n + blk - 1) / blk;
    float *need = malloc(sizeof *need * (size_t)nb * 2);
    if (!need) {                        /* without the room for it: the gain of the whole is held under the top */
        float top = SPEECH_TOP / (float)(peak > 0 ? peak : 1);
        if (gain > top) gain = top;
        for (int i = 0; i < n; i++)
            pcm[i] = to16((float)pcm[i] * gain);
        return;
    }
    float *least = need + nb;
    for (int b = 0; b < nb; b++) {
        int top = 0;
        for (int i = b * blk; i < n && i < (b + 1) * blk; i++) {
            int v = pcm[i] < 0 ? -pcm[i] : pcm[i];
            if (v > top) top = v;
        }
        float out = (float)top * gain;
        need[b] = out > SPEECH_TOP ? SPEECH_TOP / out : 1.0f;
    }
    for (int b = 0; b < nb; b++) {
        float m = need[b];
        for (int k = b - SPEECH_SEE; k <= b + SPEECH_SEE; k++)
            if (k >= 0 && k < nb && need[k] < m)
                m = need[k];
        least[b] = m;
    }
    /* from the middle of one block to the middle of the next in a straight line */
    for (int i = 0; i < n; i++) {
        float pos = ((float)i - (float)blk * 0.5f) / (float)blk;
        int b0 = pos < 0 ? 0 : (int)pos;
        if (b0 > nb - 1) b0 = nb - 1;
        int b1 = b0 + 1 < nb ? b0 + 1 : b0;
        float f = pos - (float)b0;
        if (f < 0) f = 0;
        if (f > 1) f = 1;
        pcm[i] = to16((float)pcm[i] * gain * (least[b0] + (least[b1] - least[b0]) * f));
    }
    free(need);
}
