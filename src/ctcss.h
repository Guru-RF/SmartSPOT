/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — sub-audible tones (CTCSS) in software.
 *
 * The radio module is left without a tone of its own ([ctcss] software, config.h): this is what finds one in what the
 * receiver gives, and makes the one that goes out with what the transmitter gets. Both work on the audio as it is at
 * the module, which passes it flat meanwhile. What the voice needs then is emphasis.h's: the high-pass that keeps
 * everything else out of the band of the tones, below 300 Hz, and the emphasis. Two parts, each with its own state,
 * neither of them with a lock or an allocation after it was made: they are the audio thread's.
 *
 *   ctcss_det_t   which of the wanted tones is in the received audio, if any. It looks for several at once (the map
 *                 of [ctcss] has a tone for each talkgroup) and tells one at most.
 *   ctcss_enc_t   a tone added to what goes to the transmitter.
 *
 * The tones are the ones of the module's table (sa818.c), by their index in it: 1 to CTCSS_TONES - 1; 0 is none.
 *
 * How a tone is found is what TailChaser's [ctcss] detect does, for one tone there and for each wanted one here: the
 * audio of the last 300 ms is measured at the tone's frequency and at the ten around it that lie whole steps of that
 * window away, where a steady tone in the middle leaves nothing. A tone is there when it stands 15 dB above the mean
 * of the eight that are two to five steps away (noise, a voice), 6 dB above the two next to it (it is this tone and
 * not its neighbour in the table, 2.5 Hz away at the least) and reaches -60 dBFS. Once found, 8 and 3 dB keep
 * it. It is told after 60 ms of being there, and it is gone after 160 ms of not being there. So a tone takes about a
 * quarter of a second to be told, and one block of audio, or a few, never is one. Where several pass at once, the
 * strongest is the one. */
#ifndef SMARTSPOT_CTCSS_H
#define SMARTSPOT_CTCSS_H

#include <stdbool.h>
#include <stdint.h>

#define CTCSS_TONES      39         /* SA818_CTCSS_COUNT */
#define CTCSS_WINDOW_MS  300
#define CTCSS_FOUND_MS   60
#define CTCSS_GONE_MS    160

/* Bit t: tone t of the table. */
#define CTCSS_BIT(t)     ((t) > 0 && (t) < CTCSS_TONES ? (uint64_t)1 << (t) : (uint64_t)0)

typedef struct ctcss_det ctcss_det_t;

/* For audio at `rate` Hz that comes in blocks of `frame` samples. NULL: no memory, or numbers it cannot work with. */
ctcss_det_t *ctcss_det_new(int rate, int frame);
void         ctcss_det_free(ctcss_det_t *d);
/* Which tones are looked for (CTCSS_BIT). Another set than before: everything heard so far is forgotten. */
void         ctcss_det_want(ctcss_det_t *d, uint64_t tones);
/* A new over, or a stretch that was not heard: nothing is known. */
void         ctcss_det_reset(ctcss_det_t *d);
/* Any number of contiguous samples. Analysis advances every 20 ms, even across short reads.
 * The tone that is there, 0 = none. */
int          ctcss_det_push(ctcss_det_t *d, const int16_t *pcm, int n);
/* Of the tone that was told last, or of the strongest one when none is: how loud it is (dBFS of its peak) and how far
 * above what lies around it (dB). For the log, and for who sets up a unit. */
void         ctcss_det_look(const ctcss_det_t *d, int *tone, float *level_db, float *snr_db);

typedef struct {
    int    rate;
    double amp;             /* the peak, in samples */
    int    tone;            /* the one that sounds, 0 = none */
    double phase, step;     /* radians */
    double gain;            /* 0..1: it comes and goes in 10 ms, never with a click */
} ctcss_enc_t;

void ctcss_enc_init(ctcss_enc_t *e, int rate, float level_db);
/* Nothing is transmitted: the next tone starts from nothing. */
void ctcss_enc_off(ctcss_enc_t *e);
/* Add `tone` (0 = none) to n samples, every `stride`-th of pcm. Another tone than the one that sounds: that one goes
 * first, then this one comes. What does not fit in 16 bits is cut; returns how many samples were. */
int  ctcss_enc_add(ctcss_enc_t *e, int16_t *pcm, int n, int stride, int tone);

#endif /* SMARTSPOT_CTCSS_H */
