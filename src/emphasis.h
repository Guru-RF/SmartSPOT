/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — the voice, while the radio module passes the audio flat.
 *
 * The module has three filters of its own (AT+SETFILTER): pre- and de-emphasis, a high-pass and a low-pass. While
 * sub-audible tones are made and found in software (ctcss.h) it is told to bypass all three, both ways
 * (config_module_filter()): they work on the band that the tones are in. The voice gets its emphasis here then. The
 * tones do not: a received one is looked for before any of this, and the one that is sent is added after all of it.
 *
 *   received      high-pass, de-emphasis
 *   transmitted   high-pass, low-pass, pre-emphasis, the ceiling (txlevel.h), low-pass, the ceiling
 *
 * The emphasis is the one of two-way FM: 6 dB an octave from a time constant of 750 us, a corner at 212 Hz (the 50 and
 * 75 us of broadcasting are other curves). The module's data sheets give no time constant; what was looked at is in
 * docs/ARCHITECTURE.md, "Audio shaping". There is one curve, an RC section, and its exact inverse; both are 0 dB at
 * 1 kHz.
 *
 * The high-pass is at 300 Hz: it keeps a tone from the links, and the band of the tones free of what the links send.
 * The low-pass is the transmitter's only. It is 3 dB down at 3 kHz and comes in two halves, one on each side of the
 * ceiling: before it, so that nothing above the voice drives it, and after it, because a wave that is bent has new,
 * higher ones in it. The module's low-pass came after all of this and kept those off the neighbour's channel. What the
 * second half swings over the ceiling is bent again: nothing gets over it.
 *
 * No lock, no allocation: it is the audio thread's. */
#ifndef SMARTSPOT_EMPHASIS_H
#define SMARTSPOT_EMPHASIS_H

#include <stdint.h>

#include "txlevel.h"

#define EMPH_TAU_US     750.0
#define EMPH_UNITY_HZ   1000.0
#define EMPH_LOW_HZ     300.0
#define EMPH_HIGH_HZ    3000.0

/* The curve alone. One emph_t goes one way: every sample through emph_de(), or every sample through emph_pre(). */
typedef struct { double a, g, last; } emph_t;

void   emph_init(emph_t *e, int rate);
double emph_de(emph_t *e, double x);
double emph_pre(emph_t *e, double x);

typedef struct { double b0, b1, b2, a1, a2, z1, z2; } emph_sec_t;

/* What one radio receives. init: nothing was heard yet. run: n samples as the module gave them, in place; what does
 * not fit in 16 bits is cut. */
typedef struct { emph_sec_t high_pass[2]; emph_t curve; } emph_rx_t;

void emph_rx_init(emph_rx_t *v, int rate);
void emph_rx_run(emph_rx_t *v, int16_t *pcm, int n);

/* What it transmits. run: n samples, every `stride`th of pcm, in place: never over the ceiling, and never over full
 * scale when there is none (pre-emphasis can take a loud voice far beyond it). */
typedef struct { emph_sec_t high_pass[2], low_pass[2][2]; emph_t curve; } emph_tx_t;

void emph_tx_init(emph_tx_t *v, int rate);
void emph_tx_run(emph_tx_t *v, const txceil_t *c, int16_t *pcm, int n, int stride);

#endif /* SMARTSPOT_EMPHASIS_H */
