/* toy_codec.h — a TEST FIXTURE, not a vocoder.
 *
 * The tests need something that behaves like a codec behind the vocoder seam
 * without being one of the codecs the seam exists for. This is it: a "pitch
 * and loudness only" coder. Encoding measures the pitch period and level of a
 * 20 ms frame; decoding plays a sawtooth of that period and level. Speech does
 * not survive it. It is never built into the daemon or installed.
 *
 * What makes it useful:
 *   - its frames are real channel frames as far as the FEC goes (they are made
 *     with src/vocoder/ambe_fec.c), so the seam's frame checks accept them;
 *   - the pitch, voicing and gain sit in the fields the real codecs use (and
 *     follow their pitch laws), so the plugin known-answer tests — which name a
 *     pitch — pass;
 *   - a round trip keeps the pitch, so a test can follow a tone from one end
 *     of a voice path to the other;
 *   - every frame carries a 2-bit tag saying who made it, so a test can tell
 *     the software fixture's output from the fake stick's.
 */
#ifndef SMARTSPOT_TEST_TOY_CODEC_H
#define SMARTSPOT_TEST_TOY_CODEC_H

#include <stdint.h>

#define TOY_TAG_NONE   0
#define TOY_TAG_PLUGIN 1   /* made by the software fixture plugin */
#define TOY_TAG_STICK  2   /* made by the fake hardware stick      */
#define TOY_TAG_PEER   3   /* made by a test's fake network peer    */

#define TOY_LAG_MIN 20     /* shortest pitch period it codes (400 Hz) */
#define TOY_LAG_MAX 122    /* longest (65.6 Hz)                       */

typedef struct {
	int     codec;          /* SSV_CODEC_*                          */
	int     tag;
	int     phase;          /* decoder: position inside the period  */
	int16_t hist[160];      /* encoder: the previous frame          */
	int     have_hist;
} toy_t;

void toy_init(toy_t *t, int codec, int tag);
int  toy_encode(toy_t *t, const int16_t pcm[160], uint8_t frame[9]); /* 9   */
int  toy_decode(toy_t *t, const uint8_t frame[9], int16_t pcm[160]); /* 160 */

/* Build a frame by hand. lag 0 = the codec's silence frame. gain 1..31. */
void toy_make_frame(int codec, int lag, int gain, int tag, uint8_t frame[9]);

/* Read a frame: the pitch period it names (0 = silence / no voice), or -1 if
 * it is not a valid frame of that codec. *tag gets the maker tag if non-NULL. */
int toy_frame_lag(int codec, const uint8_t frame[9], int *tag);

/* Signal helpers for assertions. */
double toy_rms(const int16_t *pcm, int n);
/* Normalised autocorrelation at `lag` (1 = repeats exactly every lag samples). */
double toy_nacf(const int16_t *pcm, int n, int lag);
/* The pitch period (lo..hi) the signal repeats at best. */
int    toy_pcm_lag(const int16_t *pcm, int n, int lo, int hi);
/* A steady test tone: sawtooth-like harmonic complex with `period` samples at
 * `rate` Hz sampling... given as a period in samples. Continues across calls. */
void   toy_tone(int16_t *pcm, int n, int period, int amplitude, unsigned *phase);

#endif
