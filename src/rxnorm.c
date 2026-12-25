#include "rxnorm.h"

#include <math.h>
#include <string.h>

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

#define SCALE       (1.0f / 32768.0f)

void rxnorm_init(rxnorm_t *q, int rate, float target_db, float most_db)
{
    memset(q, 0, sizeof *q);
    q->target_db = target_db;
    q->most_db   = most_db;
    q->piece     = rate >= 50 ? rate / 50 : 1;
    q->keep      = expf(-2.0f * 3.14159265f * HUM_HZ / (float)(rate >= 50 ? rate : 50));
    q->gain      = 1.0f;
}

void rxnorm_over(rxnorm_t *q)
{
    q->heard     = false;
    q->sum_level = q->sum_gain = 0.0;
    q->n_sum     = 0;
}

/* How loud a piece is, what hums left out. */
static float loudness(rxnorm_t *q, const int16_t *pcm, int n)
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

/* What a piece says about the level, and where the gain goes then. `part`: how much of
 * 20 ms it is. */
static void follow(rxnorm_t *q, float db, float part)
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
    if (q->heard)           /* otherwise it is somebody else: no way from the last one's gain */
        want = fminf(fmaxf(want, q->gain_db - FALL_DB * part), q->gain_db + RISE_DB * part);
    q->gain_db    = want;
    q->heard      = true;
    q->sum_level += db;
    q->sum_gain  += want;
    q->n_sum++;
}

/* The gain, from where it was to where it goes: no step, no click. */
static void set(rxnorm_t *q, int16_t *pcm, int n)
{
    float from = q->gain, to = powf(10.0f, q->gain_db / 20.0f);
    for (int i = 0; i < n; i++) {
        float y = (float)pcm[i] * SCALE * (from + (to - from) * (float)(i + 1) / (float)n);
        float over = fabsf(y) - BEND;
        if (over > 0.0f)
            y = copysignf(BEND + (1.0f - BEND) * tanhf(over / (1.0f - BEND)), y);
        pcm[i] = (int16_t)lrintf(y * 32767.0f);
    }
    q->gain = to;
}

void rxnorm_block(rxnorm_t *q, int16_t *pcm, int n)
{
    for (int k; n > 0; pcm += k, n -= k) {
        k = n < q->piece ? n : q->piece;
        follow(q, loudness(q, pcm, k), k == q->piece ? 1.0f : (float)k / (float)q->piece);
        set(q, pcm, k);
    }
}

bool rxnorm_told(const rxnorm_t *q, float *in_db, float *gain_db)
{
    if (!q->n_sum)
        return false;
    *in_db   = (float)(q->sum_level / q->n_sum);
    *gain_db = (float)(q->sum_gain / q->n_sum);
    return true;
}
