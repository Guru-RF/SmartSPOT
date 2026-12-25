/* SmartSPOT — software DTMF decoder (Goertzel).
 *
 * The SA818 does not decode DTMF (only CTCSS squelch), so we decode it in
 * software from the captured RX PCM in the audio thread, on int16 mono blocks
 * (ARCHITECTURE.md §8). This is NOT software CTCSS (req #3 forbids that —
 * sub-audible squelch tones stay in the chip); DTMF is an in-band signalling
 * decode that runs only on audio the chip squelch already gated open, and the
 * digits are consumed locally and never forwarded to the network.
 *
 * dtmf_process() also reports whether the current block contains a DTMF tone so
 * the audio thread can WITHHOLD that block from the network — tones never leak
 * onto the reflector (req #6), independent of how fast the engine reacts.
 *
 * Detection thresholds are conservative defaults; they may need tuning on the
 * target audio chain — flagged [NEEDS ON-DEVICE TUNING].
 */
#ifndef SMARTSPOT_DTMF_H
#define SMARTSPOT_DTMF_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    int    sample_rate;
    double coeff[8];     /* Goertzel coefficients, 4 low + 4 high */
    char   last_emitted; /* digit currently held down (0 = none) */
    char   cand;         /* candidate digit being confirmed       */
    int    cand_count;   /* consecutive blocks of `cand`          */
    int    hang;         /* trailing blocks still reported as tone (release edge) */
    int    silence;      /* consecutive non-tone blocks (re-arm gate)             */
} dtmf_t;

void dtmf_init(dtmf_t *d, int sample_rate);

/* Process one mono int16 block of `n` samples. Sets *tone_present to true if a
 * valid DTMF pair is present in THIS block. Returns the digit character
 * ('0'-'9','A'-'D','*','#') when a NEW digit is confirmed, otherwise 0. */
char dtmf_process(dtmf_t *d, const int16_t *pcm, int n, bool *tone_present);

#endif /* SMARTSPOT_DTMF_H */
