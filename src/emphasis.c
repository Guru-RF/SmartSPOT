/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — the voice, while the radio module passes the audio flat: emphasis.h. */
#include "emphasis.h"

#include <math.h>
#include <stdbool.h>

#define TWO_PI  6.283185307179586476925

/* ---- the curve ----
 * The RC section is y[n] = g x[n] + a y[n-1], with a = exp(-1 / (rate * RC)): the de-emphasis. Solved for x it is the
 * pre-emphasis, so the one undoes the other whatever the rate. g makes it 0 dB at 1 kHz. At 16 kHz it stays within half
 * a dB of the circuit up to 3 kHz. */

void emph_init(emph_t *e, int rate)
{
    e->a = exp(-1e6 / (EMPH_TAU_US * rate));
    e->g = sqrt(1.0 - 2.0 * e->a * cos(TWO_PI * EMPH_UNITY_HZ / rate) + e->a * e->a);
    e->last = 0.0;
}

double emph_de(emph_t *e, double x)
{
    e->last = e->g * x + e->a * e->last;
    return e->last;
}

double emph_pre(emph_t *e, double x)
{
    double y = (x - e->a * e->last) / e->g;
    e->last = x;
    return y;
}

/* ---- the ends of the band ----
 * Butterworth, fourth order, as two sections of the second (their Q: 1 / (2 cos(pi/8)) and 1 / (2 cos(3 pi/8))), each
 * the bilinear transform of 1 / (s^2 + s/Q + 1), or of s^2 over that. k is where the corner is: tan(pi * hz / rate). */

static double corner(double hz, int rate) { return tan(TWO_PI / 2.0 * hz / rate); }

static void edge(emph_sec_t q[2], double k, bool high_pass)
{
    for (int s = 0; s < 2; s++) {
        double Q = 1.0 / (2.0 * cos((2 * s + 1) * TWO_PI / 16.0));
        double norm = 1.0 / (1.0 + k / Q + k * k), b = high_pass ? norm : k * k * norm;
        q[s] = (emph_sec_t){
            .b0 = b, .b1 = high_pass ? -2.0 * b : 2.0 * b, .b2 = b,
            .a1 = 2.0 * (k * k - 1.0) * norm, .a2 = (1.0 - k / Q + k * k) * norm,
        };
    }
}

static double pass(emph_sec_t q[2], double x)
{
    for (int s = 0; s < 2; s++) {
        double y = q[s].b0 * x + q[s].z1;
        q[s].z1 = q[s].b1 * x - q[s].a1 * y + q[s].z2;
        q[s].z2 = q[s].b2 * x - q[s].a2 * y;
        x = y;
    }
    return x;
}

/* ---- received ---- */

void emph_rx_init(emph_rx_t *v, int rate)
{
    edge(v->high_pass, corner(EMPH_LOW_HZ, rate), true);
    emph_init(&v->curve, rate);
}

void emph_rx_run(emph_rx_t *v, int16_t *pcm, int n)
{
    for (int i = 0; i < n; i++) {
        double x = emph_de(&v->curve, pass(v->high_pass, pcm[i]));
        pcm[i] = (int16_t)(x > 32767.0 ? 32767 : x < -32768.0 ? -32768 : lrint(x));
    }
}

/* ---- transmitted ---- */

void emph_tx_init(emph_tx_t *v, int rate)
{
    edge(v->high_pass, corner(EMPH_LOW_HZ, rate), true);
    /* Two halves that are each 1.5 dB down at 3 kHz: |H|^2 = 1 / (1 + (k3 / k)^8) = 1 / sqrt(2) puts their own corner k
     * a little higher. */
    double k = corner(EMPH_HIGH_HZ, rate) / pow(sqrt(2.0) - 1.0, 1.0 / 8.0);
    edge(v->low_pass[0], k, false);
    edge(v->low_pass[1], k, false);
    emph_init(&v->curve, rate);
}

void emph_tx_run(emph_tx_t *v, const txceil_t *c, int16_t *pcm, int n, int stride)
{
    for (int i = 0; i < n; i++, pcm += stride) {
        double x = pass(v->low_pass[0], pass(v->high_pass, *pcm / 32768.0));
        x = txceil_one(c, (float)emph_pre(&v->curve, x));       /* it may be far over full scale here */
        x = pass(v->low_pass[1], x);
        *pcm = (int16_t)lrintf(txceil_one(c, (float)x) * 32767.0f);
    }
}
