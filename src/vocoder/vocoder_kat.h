/*
 * vocoder_kat.h — known-answer tests a software vocoder must pass before
 * smartspotd will route audio through it. They are run for each codec and
 * direction a plugin advertises, when it is loaded.
 *
 * The answers do not come from the plugin under test:
 *   - decode, both codecs: the frames known to mean "nothing to say" must
 *     come out quiet; voiced frames built from the codec's bit allocation
 *     (pitch, voicing and gain fields set, everything else zero) must come out
 *     loud and periodic at the pitch their b0 field names — two pitches, so a
 *     decoder that ignores the bits cannot pass.
 *   - encode, both codecs: every frame produced must carry valid FEC for that
 *     codec (wrong codec, wrong bit order and wrong scrambler all fail this),
 *     and a 200 Hz harmonic tone must be encoded with a pitch field that says
 *     200 Hz, give or take an octave.
 *   - decode of arbitrary bytes must still return a frame of audio.
 *
 * The pitch windows are wide on purpose (see vocoder_kat_dstar_period()).
 * Passing proves the framing, bit order and FEC are right and that the codec
 * reacts to its input. It does not measure voice quality, and it is not proof
 * of interoperability with the chip.
 */
#ifndef SMARTSPOT_VOCODER_KAT_H
#define SMARTSPOT_VOCODER_KAT_H

#include <stddef.h>
#include <stdint.h>

#include "vocoder_plugin.h"

/* Run the known-answer test for one codec and ONE direction (cap is
 * SSV_CAP_DECODE or SSV_CAP_ENCODE). Returns 0 on pass; -1 on failure with a
 * short reason in `why`. */
int vocoder_kat(const smartspot_vocoder_plugin_t *p, int codec, uint32_t cap,
		char *why, size_t why_cap);

/* The pitch an AMBE+2 b0 index stands for, in Hz at 8 kHz sampling. */
double vocoder_kat_ambe2_f0(int b0);

/* Build the AMBE+2 voiced test frame for pitch index b0 (all bands voiced,
 * mid gain, flat spectrum). */
void vocoder_kat_ambe2_voiced(int b0, uint8_t frame[SSV_FRAME_BYTES]);

/* The pitch period, in samples at 8 kHz, a D-STAR b0 index stands for —
 * nominally. This is the law free decoders have used for years; the chip's own
 * table is not public and sits up to about 3.5 % below it at high pitches and
 * within 1.5 % at the low pitches the tests use. Tests allow for both. */
double vocoder_kat_dstar_period(int b0);

/* Build the D-STAR voiced test frame for pitch index b0 (every band voiced,
 * moderate gain, all spectral fields 0). */
void vocoder_kat_dstar_voiced(int b0, uint8_t frame[SSV_FRAME_BYTES]);

/* Fill `pcm` with the next 20 ms of the encoder test tone (a 200 Hz harmonic
 * complex); *phase carries the position between calls (start at 0). */
void vocoder_kat_tone(int16_t pcm[SSV_PCM_SAMPLES], unsigned *phase);

#endif /* SMARTSPOT_VOCODER_KAT_H */
