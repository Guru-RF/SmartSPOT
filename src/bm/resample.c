#include "resample.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define NTAPS 48
#define MAXIN 1024   /* max input samples per call */

struct resample {
    float taps[NTAPS];
    float dn_hist[NTAPS];   /* last 16k input samples (downsampler)     */
    float up_hist[NTAPS];   /* last 16k zero-stuffed samples (upsampler) */
};

static int16_t clamp16(float v)
{
    if (v > 32767.0f) return 32767;
    if (v < -32768.0f) return -32768;
    return (int16_t)lrintf(v);
}

static void design_taps(float *taps)
{
    const double fc = 3400.0 / 16000.0;   /* ~3.4 kHz, the AMBE voice band */
    double sum = 0.0;
    for (int i = 0; i < NTAPS; i++) {
        double m = i - (NTAPS - 1) / 2.0;
        double s = (fabs(m) < 1e-9) ? 2.0 * fc
                                    : sin(2.0 * M_PI * fc * m) / (M_PI * m);
        double w = 0.54 - 0.46 * cos(2.0 * M_PI * i / (NTAPS - 1));   /* Hamming */
        taps[i] = (float)(s * w);
        sum += taps[i];
    }
    for (int i = 0; i < NTAPS; i++)
        taps[i] /= (float)sum;   /* unity DC gain */
}

resample_t *resample_new(void)
{
    resample_t *r = calloc(1, sizeof *r);
    if (r) design_taps(r->taps);
    return r;
}

void resample_free(resample_t *r) { free(r); }

int resample_down_16k_8k(resample_t *r, const int16_t *in16k, int n16, int16_t *out8k)
{
    if (n16 > MAXIN) n16 = MAXIN;
    float work[NTAPS - 1 + MAXIN];
    memcpy(work, r->dn_hist, sizeof(float) * (NTAPS - 1));
    for (int i = 0; i < n16; i++)
        work[NTAPS - 1 + i] = (float)in16k[i];

    int nout = n16 / 2;
    for (int k = 0; k < nout; k++) {
        float acc = 0.0f;
        for (int i = 0; i < NTAPS; i++)
            acc += r->taps[i] * work[2 * k + i];
        out8k[k] = clamp16(acc);
    }
    memcpy(r->dn_hist, work + n16, sizeof(float) * (NTAPS - 1));
    return nout;
}

int resample_up_8k_16k(resample_t *r, const int16_t *in8k, int n8, int16_t *out16k)
{
    if (n8 * 2 > MAXIN) n8 = MAXIN / 2;
    float work[NTAPS - 1 + MAXIN];
    memcpy(work, r->up_hist, sizeof(float) * (NTAPS - 1));
    for (int i = 0; i < n8; i++) {
        work[NTAPS - 1 + 2 * i]     = (float)in8k[i];
        work[NTAPS - 1 + 2 * i + 1] = 0.0f;
    }
    int nout = n8 * 2;
    for (int k = 0; k < nout; k++) {
        float acc = 0.0f;
        for (int i = 0; i < NTAPS; i++)
            acc += r->taps[i] * work[k + i];
        out16k[k] = clamp16(2.0f * acc);
    }
    memcpy(r->up_hist, work + nout, sizeof(float) * (NTAPS - 1));
    return nout;
}
