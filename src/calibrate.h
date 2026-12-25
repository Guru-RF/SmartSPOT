/* SmartSPOT — how loud somebody speaks into the receiver, measured once, to set
 * the input gain by (radioctl.c: "Calibrate" on the Radio page of the setup pages).
 *
 * What the old auto-tune did (#09#, engine.c: the peak of one over brought to about
 * -6 dBFS), with a measurement that holds for 20 seconds of speech on a channel that
 * has more on it than speech. The audio thread puts in what comes in while the
 * squelch is open; of every block only four numbers are kept here, never the sound:
 * its peak, its rms, how much of it was clipped, and what it was (a voice by
 * voicegate.h; a DTMF digit; anything else).
 *
 *   loud   the peak that one in twenty blocks of voiced speech exceeds
 *   top    the peak of the loudest blocks of all, but for a click or two
 *
 * The gain goes where `loud` is at -9 dBFS, and no further than `top` at -3 dBFS.
 * Nothing is answered when there was no voice, too little of one, when it was
 * clipped (then nobody knows how loud it was), or hardly louder than the noise.
 *
 * While it goes on it also tells how many blocks were clipped, or had hardly any headroom left (`hot`), whoever or
 * whatever made them: so that the gain can be turned down at once, before anybody knows whether that is a voice.
 *
 * One thread puts in, another one looks; a new measurement begins on the thread that
 * puts in. Allocates only in calmeter_new(). */
#ifndef SMARTSPOT_CALIBRATE_H
#define SMARTSPOT_CALIBRATE_H

#include <stdbool.h>
#include <stdint.h>

#include "voicegate.h"

#define CAL_LOUD_DB     (-9.0)
#define CAL_TOP_DB      (-3.0)
#define CAL_NEED_MS     1500        /* voiced speech needed: 20 s of talking have 3000 to 6000 */
#define CAL_SNR_DB      10.0        /* speech above the quiet moments of the same overs  */
#define CAL_HOT_DB      (-6.0)      /* a peak from here on leaves no room for a louder syllable */
#define CAL_CLICKS      3           /* this many blocks may be loud, or clipped, without a reason */

typedef struct calmeter calmeter_t;

typedef enum {
    CAL_OK = 0,
    CAL_NO_CARRIER,     /* the squelch did not open                    */
    CAL_NO_VOICE,       /* it did, but nobody spoke                    */
    CAL_LITTLE,         /* less than CAL_NEED_MS of voice              */
    CAL_CLIPPED,
    CAL_NOISY,
} cal_verdict_t;

typedef struct {
    cal_verdict_t verdict;
    double change_db;   /* what the gain should go up (CAL_OK only)    */
    double loud_db, top_db, noise_db, speech_db;    /* dBFS            */
    int    voice_ms;
    int    clipped;     /* blocks                                      */
} cal_result_t;

/* rate, block: as voicegate_new(). max_ms: the longest there is room for. */
calmeter_t *calmeter_new(int rate, int block, int max_ms);
void        calmeter_free(calmeter_t *m);

/* The thread that puts in. opened: the first block of an over. */
void calmeter_begin(calmeter_t *m);
void calmeter_push(calmeter_t *m, const int16_t *pcm, int n, bool opened, voicegate_sound_t sound);

/* Any thread, since calmeter_begin(): blocks of carrier, and of voice, so far. */
int  calmeter_carrier_ms(const calmeter_t *m);
int  calmeter_voice_ms(const calmeter_t *m);
int  calmeter_clipped(const calmeter_t *m);     /* blocks; those at the edges of an over do not count, so it is */
int  calmeter_hot(const calmeter_t *m);         /* 100 ms late                                                  */
void calmeter_judge(const calmeter_t *m, cal_result_t *out);

#endif /* SMARTSPOT_CALIBRATE_H */
