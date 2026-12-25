/*
 * txfilter.c — the TX audio chain (see txfilter.h).
 *
 * The transfer curves curve4 and curve13 are presets 4 and 13 of TAP-plugins'
 * tap_dynamics_presets.h, copied value for value with their descriptions; the
 * envelope (64-entry running RMS, attack/release coefficients and their
 * limits), the curve interpolation and the offset/makeup gain follow
 * tap_dynamics_m.c and the helpers of tap_utils.h; all three files as read at
 * commit 85640223047d49a305e90ba1b92303eb066ba474 of the TAP-plugins
 * repository (https://git.hq.sig7.se/tap-plugins.git). Modified for SmartSPOT
 * (C, mono, a gain-reduction floor and an output make-up); named here on
 * 2026-12-20 (docs/PROVENANCE.md).
 *
 * Each of those files carries this copyright line and notice:
 *
 *   Copyright (C) 2004 Tom Szilagyi
 *
 *   This program is free software; you can redistribute it and/or modify
 *   it under the terms of the GNU General Public License as published by
 *   the Free Software Foundation; either version 2 of the License, or
 *   (at your option) any later version.
 *
 *   This program is distributed in the hope that it will be useful,
 *   but WITHOUT ANY WARRANTY; without even the implied warranty of
 *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *   GNU General Public License for more details.
 *
 *   You should have received a copy of the GNU General Public License
 *   along with this program; if not, write to the Free Software
 *   Foundation, Inc., 675 Mass Ave, Cambridge, MA 02139, USA.
 *
 * This file is therefore under GPL-2.0-or-later at least as far as that
 * material goes.
 * The licence tag and copyright line for SmartSPOT's own part of this file
 * are the project owner's to set (no SPDX tag is written here on their
 * behalf).
 */
#include "txfilter.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define RMSSIZE 64

/* Tuning for our (lower than svxlink line-level) audio. The tap curves gate
 * hard below their knee, which on quiet audio pumps to near-silence; clamp how
 * far any one stage may pull down, then restore the level the chain removes.
 * Edit + redeploy to taste. */
#define TXF_FLOOR_DB   (-9.0f)    /* max gain reduction per stage (kills the gate) */
#define TXF_MAKEUP_DB  ( 6.0f)    /* output make-up after the chain */

/* ---- tap_dynamics_m transfer curves (input dB -> output dB) ---------------- */
typedef struct { float x, y; } pt_t;

/* Function 4: "2.5:1 compression starting at -12 dB" (DeEsser). */
static const pt_t curve4[] = {
    { -80.0f, -80.0f }, { -12.0f, -12.0f }, { 0.0f, -7.5f }, { 20.0f, 0.0f },
};
/* Function 13: "Soft knee comp/gate (-24 dB threshold)" (Presence/Compressor). */
static const pt_t curve13[] = {
    { -80.0f, -113.7f }, { -46.3f, -80.0f }, { -42.0f, -56.8f }, { -33.6f, -36.3f },
    { -24.0f, -24.0f }, { -11.1f, -15.4f }, { 0.0f, -12.0f }, { 20.0f, -5.8f },
};

static const pt_t *curve_for(int mode, int *np)
{
    if (mode == 4) { *np = (int)(sizeof curve4 / sizeof curve4[0]); return curve4; }
    *np = (int)(sizeof curve13 / sizeof curve13[0]); return curve13;   /* 13 default */
}

/* Interpolated gain (dB) at `level`: vertical distance output - input. */
static float table_gain(const pt_t *c, int np, float level)
{
    if (level <= -80.0f) level = -79.9f;
    float x1 = -80.0f, y1 = -80.0f, x2 = 0.0f, y2 = 0.0f;
    int i = 0;
    while (i < np && c[i].x < level) { x1 = c[i].x; y1 = c[i].y; i++; }
    if (i < np) { x2 = c[i].x; y2 = c[i].y; }
    else return 0.0f;
    return y1 + (level - x1) * (y2 - y1) / (x2 - x1) - level;
}

/* ---- one tap_dynamics_m stage --------------------------------------------- */
typedef struct {
    const pt_t *curve;
    int    np;
    float  ga, gr, ef_a, ef_ai;   /* attack/release + gain-smoothing coeffs */
    float  offset, makeup;        /* offset dB (curve shift) + makeup (linear) */
    float  floor_db;              /* clamp gain reduction here (no deep gate) */
    float  rms_buf[RMSSIZE];
    int    rms_pos;
    float  rms_sum;
    float  env, amp, gain, gain_out, sum;
    unsigned count;
} dyn_t;

static float limitf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

static void dyn_init(dyn_t *d, int mode, float attack, float release,
                     float offset, float makeup, int sr)
{
    memset(d, 0, sizeof *d);
    d->curve = curve_for(mode, &d->np);
    attack  = limitf(attack, 4.0f, 500.0f);     /* tap_dynamics_m LIMIT()s these */
    release = limitf(release, 4.0f, 1000.0f);
    /* as[i] = exp(-1/(sr * i/TABSIZE)); index i = ms * 0.001 * (TABSIZE-1), TABSIZE=256 */
    float ia = attack  * 0.001f * 255.0f;
    float ir = release * 0.001f * 255.0f;
    d->ga = ia < 1.0f ? 1.0f : expf(-1.0f / ((float)sr * ia / 256.0f));
    d->gr = ir < 1.0f ? 1.0f : expf(-1.0f / ((float)sr * ir / 256.0f));
    d->ef_a  = d->ga * 0.25f;
    d->ef_ai = 1.0f - d->ef_a;
    d->offset = offset;
    d->makeup = powf(10.0f, limitf(makeup, -20.0f, 20.0f) / 20.0f);
    d->floor_db = TXF_FLOOR_DB;
    d->gain = 1.0f;
    d->gain_out = 1.0f;
}

static void dyn_process(dyn_t *d, float *buf, int n)
{
    for (int i = 0; i < n; i++) {
        float x = buf[i];
        d->sum += x * x;
        if (d->amp > d->env) d->env = d->env * d->ga + d->amp * (1.0f - d->ga);
        else                 d->env = d->env * d->gr + d->amp * (1.0f - d->gr);

        if (d->count++ % 4 == 3) {
            float in = d->sum * 0.25f;                 /* mean square of 4 samples */
            d->rms_sum += in - d->rms_buf[d->rms_pos]; /* 64-deep running mean -> 256-sample RMS */
            d->rms_buf[d->rms_pos] = in;
            d->rms_pos = (d->rms_pos + 1) & (RMSSIZE - 1);
            d->amp = sqrtf(d->rms_sum < 0 ? 0 : d->rms_sum / RMSSIZE);
            if (d->amp != d->amp) d->amp = 0.0f;       /* NaN guard */
            d->sum = 0.0f;
            float level  = 20.0f * log10f(2.0f * d->env + 1e-9f);
            float adjust = table_gain(d->curve, d->np, level + d->offset);
            if (adjust < d->floor_db) adjust = d->floor_db;   /* no deep gate */
            d->gain_out  = powf(10.0f, adjust / 20.0f);
        }
        d->gain = d->gain * d->ef_a + d->gain_out * d->ef_ai;
        buf[i] = x * d->gain * d->makeup;
    }
}

/* ---- the chain (dynamics only; band-pass: see txfilter.h) ------------------ */
struct txfilter {
    dyn_t deess, presence, comp;
    float out_gain;            /* output make-up (linear) */
    int   sr;
};

txfilter_t *txfilter_new(int sample_rate)
{
    if (sample_rate <= 0) sample_rate = 16000;
    txfilter_t *f = calloc(1, sizeof *f);
    if (!f) return NULL;
    f->sr = sample_rate;
    f->out_gain = powf(10.0f, TXF_MAKEUP_DB / 20.0f);
    dyn_init(&f->deess,    4,  1.0f, 60.0f,  0.0f, 0.0f, sample_rate);
    dyn_init(&f->presence, 13, 3.0f, 90.0f,  2.0f, 0.0f, sample_rate);
    dyn_init(&f->comp,     13, 2.0f, 120.0f, 5.0f, 5.0f, sample_rate);
    return f;
}

void txfilter_free(txfilter_t *f) { free(f); }

void txfilter_reset(txfilter_t *f)
{
    if (!f) return;
    int sr = f->sr;
    dyn_init(&f->deess,    4,  1.0f, 60.0f,  0.0f, 0.0f, sr);
    dyn_init(&f->presence, 13, 3.0f, 90.0f,  2.0f, 0.0f, sr);
    dyn_init(&f->comp,     13, 2.0f, 120.0f, 5.0f, 5.0f, sr);
}

void txfilter_process_s16(txfilter_t *f, int16_t *buf, int n)
{
    if (!f || n <= 0) return;
    float t[256];
    for (int off = 0; off < n; ) {
        int c = n - off < 256 ? n - off : 256;
        for (int i = 0; i < c; i++)
            t[i] = (float)buf[off + i] * (1.0f / 32768.0f);

        dyn_process(&f->deess, t, c);
        dyn_process(&f->presence, t, c);
        dyn_process(&f->comp, t, c);

        for (int i = 0; i < c; i++) {
            float v = t[i] * f->out_gain * 32768.0f;
            if (v > 32767.0f) v = 32767.0f; else if (v < -32768.0f) v = -32768.0f;
            buf[off + i] = (int16_t)lrintf(v);
        }
        off += c;
    }
}
