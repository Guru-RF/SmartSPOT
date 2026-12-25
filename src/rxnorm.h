/* SmartSPOT — every station goes to the links equally loud.
 *
 * Stations arrive at very different levels: their deviation, their microphone, the
 * input gain of this unit. Before what is received is coded for the links, each over
 * is brought to one speech level. What is followed is how loud the loud parts of the
 * speech are: quickly when it gets louder, slowly when it gets softer, and what is
 * 18 dB below it is a pause and says nothing. The gain goes after that, down fast and
 * up slowly, so a pause is not pumped up; and a new over begins with its own level as
 * soon as there is one. What would go beyond full scale is bent, not cut off.
 *
 * It does what the receive normaliser of TailChaser does (src/audioproc.c at d18734d,
 * GPL-3.0-or-later), with the same measures, limits and defaults: stations sound the
 * same on a talkgroup whichever of the two they come in on. At 16 kHz, in blocks of
 * 20 ms, it is the same to the last bit (make -C tests/radio norm-parity). The code is
 * an implementation of its own, written to that behaviour by somebody who had read the
 * other one; no code of it is in here.
 *
 * For what goes to the links, and for that alone: the squelch, the voice gate, the
 * DTMF decoder, the meters and the calibration of the input gain want to know how it
 * came in, and what is transmitted has its own level, which makes the deviation.
 *
 * Runs on the audio thread: takes no memory, waits for nothing, delays nothing. */
#ifndef SMARTSPOT_RXNORM_H
#define SMARTSPOT_RXNORM_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    float  target_db, most_db;  /* where speech is brought to; the gain is this at most    */
    int    piece;               /* samples in 20 ms: what is measured and set in one go    */
    float  keep, in, above;     /* the measurement's high-pass, and where it is            */

    bool   heard;               /* this over has a level                                   */
    float  level_db;            /* ... of the loud parts of its speech                     */
    float  gain_db;             /* where the gain is going                                 */
    float  gain;                /* where it is (a factor, at the end of the last piece)    */

    double sum_level, sum_gain; /* of this over, for the log                               */
    int    n_sum;
} rxnorm_t;

void rxnorm_init(rxnorm_t *q, int rate, float target_db, float most_db);

/* A new over: what was measured says nothing of it. The gain stays where it is
 * until there is something to measure. */
void rxnorm_over(rxnorm_t *q);

/* One block, in place; of any length. */
void rxnorm_block(rxnorm_t *q, int16_t *pcm, int n);

/* How loud the speech of this over came in and what was done to it, on average.
 * False: there was none. */
bool rxnorm_told(const rxnorm_t *q, float *in_db, float *gain_db);

#endif
