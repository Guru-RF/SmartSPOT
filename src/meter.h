/* SmartSPOT — how loud a sound is, and where between 0 Hz and half the sample rate it is.
 *
 * For the audio meter of the Control page (control.c), one of these for each of the two taps of the audio thread
 * (audio_tap_take() in audio.h). It runs on the main thread. It measures and no more: no sample comes out of it
 * again, and nothing it says goes back into the sound.
 *
 * Every level is dBFS, 20 log10(x / 32768): how far the converter is driven. It is no deviation and no power of a
 * transmitter or of a signal on the air. A full-scale sine is 0 dBFS at its peak and -3.0 on average (RMS).
 *
 * The spectrum is METER_BANDS bands of the same width side by side (125 Hz at 16 kHz). Each has the average level of what is in it, so
 * that a sine shows in its band with its RMS level, and the powers of all bands add up to the RMS level of the whole.
 * It is made of windows of METER_WINDOW samples (32 ms at 16 kHz) that overlap by half, and what came in between two
 * readings is averaged.
 *
 * What a receiver gives can stand beside zero and have hum and a CTCSS tone under the voice: nothing that anybody says, and
 * it would be most of the level and the highest band of a silent channel. meter_new() is told from where to measure; what is
 * below that is taken out of this copy (and of nothing else) before anything is made of it. */
#ifndef SMARTSPOT_METER_H
#define SMARTSPOT_METER_H

#include <stdbool.h>
#include <stdint.h>

#define METER_WINDOW   512
#define METER_BANDS    64
#define METER_FLOOR_DB (-120.0)     /* digital silence, and whatever is below this */
#define METER_CLIP     32700        /* clipped from here, but for meter_clip_at(); as audio_level_t: at full scale, or a hair below it */
#define METER_HUM_HZ   200.0        /* hum and CTCSS are below: where rxnorm.c's own measurement begins, too */

typedef struct {
    int    samples;                 /* 0: nothing came, and nothing below counts */
    double peak_db, rms_db;
    int    clipped;                 /* samples, as they came: at the converter's end is at its end (meter_clip_at()) */
    bool   spectrum;                /* a whole window was there: band_db counts */
    double band_db[METER_BANDS];
} meter_read_t;

typedef struct meter meter_t;

meter_t *meter_new(int sample_rate, double from_hz);       /* from_hz 0: all there is. NULL: no memory, or no such rate */
void     meter_free(meter_t *m);
double   meter_band_hz(const meter_t *m);       /* how wide a band is */

/* What counts as clipped: a sample at `low` or below it, or at `high` or above. meter_new() has -METER_CLIP and METER_CLIP, for what a
 * converter gives: driven too far it can stop a hair before its end. What is calculated is cut at INT16_MIN and INT16_MAX and nowhere
 * else, and a sample next to them is whole. It says no more than that the sound was at that end here: not what is made of it behind this. */
void     meter_clip_at(meter_t *m, int low, int high);

/* What comes next does not follow on what came before: no window goes over that. What was measured of it stays in the
 * reading that is begun; after a reset() that is begun anew as well. With a from_hz the first 10 ms after either are only
 * for getting used to it: a step that nobody made would be a peak otherwise. */
void meter_cut(meter_t *m);
void meter_reset(meter_t *m);
void meter_push(meter_t *m, const int16_t *pcm, int n);
/* Of what came since the last take(). A window that is begun goes on into the next one. */
void meter_take(meter_t *m, meter_read_t *out);

#endif /* SMARTSPOT_METER_H */
