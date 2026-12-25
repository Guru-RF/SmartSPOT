/* SmartSPOT — svxlink-style TX audio chain (software).
 *
 * Faithful reimplementation of the legacy box's LADSPA dynamics chain. The
 * band-pass (hpf:300, lpf:3000) is omitted on purpose — the SA818 SETFILTER
 * already band-limits the audio, so it would be redundant. (While software CTCSS
 * is in use the SA818 does not: what is received then has the high-pass and the
 * de-emphasis of emphasis.h before it comes here.) Three tap_dynamics_m stages
 * remain —
 *   DeEsser    (Function 4  = 2.5:1 @ -12 dB, attack 1, release 60),
 *   Presence   (Function 13 = soft-knee -24 dB, attack 3, release 90, offset +2),
 *   Compressor (Function 13, attack 2, release 120, offset +5, makeup +5).
 * The tap_dynamics_m envelope (256-sample RMS + attack/release), transfer-curve
 * interpolation and offset/makeup gain are reproduced from the TAP-plugins
 * source (https://git.hq.sig7.se/tap-plugins.git; txfilter.c names the files
 * and carries their notice), with a gain-reduction floor + output make-up
 * added so it works at our (lower than svxlink line-level) audio. Applied to the
 * RF->network (mic) path only; each instance holds its own filter state.
 */
#ifndef SMARTSPOT_TXFILTER_H
#define SMARTSPOT_TXFILTER_H

#include <stdint.h>

typedef struct txfilter txfilter_t;

txfilter_t *txfilter_new(int sample_rate);   /* builds the svxlink chain; NULL on OOM */
void        txfilter_free(txfilter_t *f);
void        txfilter_reset(txfilter_t *f);

/* Process a block of mono S16 samples in place. */
void        txfilter_process_s16(txfilter_t *f, int16_t *buf, int n);

#endif /* SMARTSPOT_TXFILTER_H */
