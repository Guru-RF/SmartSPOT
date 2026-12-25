#include "dtmf.h"

#include <math.h>

/* Standard DTMF frequency grid. Index 0..3 = low group, 4..7 = high group. */
static const double DTMF_FREQ[8] = {
    697.0, 770.0, 852.0, 941.0,        /* low  */
    1209.0, 1336.0, 1477.0, 1633.0,    /* high */
};

/* digit = MATRIX[low_idx][high_idx] */
static const char DTMF_MATRIX[4][4] = {
    { '1', '2', '3', 'A' },
    { '4', '5', '6', 'B' },
    { '7', '8', '9', 'C' },
    { '*', '0', '#', 'D' },
};

/* Detection tuning [NEEDS ON-DEVICE TUNING]:
 *   - DTMF_MAG_MIN: minimum normalized band magnitude for a tone to count.
 *   - DTMF_DOMINANCE: the winning tone in each group must be this many times
 *     stronger than the runner-up (rejects voice / broadband noise).
 *   - DTMF_CONFIRM_BLOCKS: consecutive 20 ms blocks before emitting a digit. */
#define DTMF_MAG_MIN        8.0
#define DTMF_DOMINANCE      4.0
#define DTMF_CONFIRM_BLOCKS 2
#define DTMF_HANG_BLOCKS    2   /* keep withholding this many blocks after a tone */
#define DTMF_REARM_BLOCKS   2   /* consecutive silent blocks before a new digit emits */

void dtmf_init(dtmf_t *d, int sample_rate)
{
    d->sample_rate = sample_rate;
    for (int i = 0; i < 8; i++)
        d->coeff[i] = 2.0 * cos(2.0 * M_PI * DTMF_FREQ[i] / (double)sample_rate);
    d->last_emitted = 0;
    d->cand = 0;
    d->cand_count = 0;
    d->hang = 0;
    d->silence = 0;
}

/* Goertzel power for one coefficient over the block. */
static double goertzel(double coeff, const int16_t *x, int n)
{
    double s0 = 0.0, s1 = 0.0, s2 = 0.0;
    for (int i = 0; i < n; i++) {
        s0 = (double)x[i] + coeff * s1 - s2;
        s2 = s1;
        s1 = s0;
    }
    return s1 * s1 + s2 * s2 - coeff * s1 * s2;
}

char dtmf_process(dtmf_t *d, const int16_t *pcm, int n, bool *tone_present)
{
    *tone_present = false;
    if (n <= 0)
        return 0;

    double energy = 1.0;   /* +1 avoids divide-by-zero on silence */
    for (int i = 0; i < n; i++)
        energy += (double)pcm[i] * (double)pcm[i];

    /* Normalized band magnitudes (dimensionless, comparable across blocks). */
    double m[8];
    for (int i = 0; i < 8; i++)
        m[i] = goertzel(d->coeff[i], pcm, n) / energy;

    /* Strongest + runner-up in each group. */
    int lo = 0, hi = 4;
    double lo2 = 0.0, hi2 = 0.0;
    for (int i = 1; i < 4; i++) {
        if (m[i] > m[lo]) { lo2 = m[lo]; lo = i; }
        else if (m[i] > lo2) lo2 = m[i];
    }
    for (int i = 5; i < 8; i++) {
        if (m[i] > m[hi]) { hi2 = m[hi]; hi = i; }
        else if (m[i] > hi2) hi2 = m[i];
    }

    bool present =
        m[lo] > DTMF_MAG_MIN && m[hi] > DTMF_MAG_MIN &&
        m[lo] > DTMF_DOMINANCE * lo2 && m[hi] > DTMF_DOMINANCE * hi2;

    if (!present) {
        /* Not a clean tone this block. Keep WITHHOLDING for a few trailing
         * blocks (release edge) and only re-arm after enough quiet so a brief
         * mid-burst detector dropout neither leaks audio nor double-emits. */
        d->silence++;
        if (d->hang > 0) d->hang--;
        *tone_present = (d->hang > 0);
        if (d->silence >= DTMF_REARM_BLOCKS) {
            d->cand = 0;
            d->cand_count = 0;
            d->last_emitted = 0;
        }
        return 0;
    }

    d->silence = 0;
    d->hang = DTMF_HANG_BLOCKS;
    *tone_present = true;

    char digit = DTMF_MATRIX[lo][hi - 4];
    if (digit == d->cand) {
        d->cand_count++;
    } else {
        d->cand = digit;
        d->cand_count = 1;
    }

    if (d->cand_count == DTMF_CONFIRM_BLOCKS && digit != d->last_emitted) {
        d->last_emitted = digit;   /* one emission per held tone burst */
        return digit;
    }
    return 0;
}
