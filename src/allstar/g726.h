/* SmartSPOT — ITU-T G.726 32 kbit/s ADPCM (historically G.721), AAL2 packing.
 *
 * Self-contained C11 port of the Sun Microsystems (unrestricted-use notice)
 * `g72x` reference (g72x.c + g721.c + g72x.h), restricted to the 32 kbit/s
 * G.721/G.726 codec on its 14-bit linear PCM path. Bit-exact to the CCITT/ITU-T
 * specification. I/O here is signed 16-bit linear PCM @ 8 kHz; the codec works
 * in a 14-bit linear domain, so we shift by 2 between int16 and the codec.
 *
 * Used for IAX2/AllStarLink interop with nodes that only accept
 * AST_FORMAT_G726_AAL2 (IAX format bit 0x10). The AAL2 variant differs from the
 * RFC3551 "g726" variant purely in nibble order: the first sample of a pair
 * goes in the HIGH nibble (matching Asterisk's codecs/codec_g726.c).
 *
 * Ported from the copy of the Sun reference that GNU Radio carries
 * (https://github.com/gnuradio/gnuradio, gr-vocoder/lib/g7xx/g72x.c, g721.c
 * and g72x.h as read at commit 651667e0ebfcf005ee8ef33903ac7eb6781ee573).
 * g726.c quotes the Sun notice those files carry, in full.
 */
#ifndef SMARTSPOT_G726_H
#define SMARTSPOT_G726_H

#include <stdint.h>

/* Shared ADPCM adaptation state. Field names match the CCITT G.721 bit-level
 * description (and the Sun reference's `struct g72x_state`). One instance per
 * direction (encode/decode) carries adaptation across calls. */
typedef struct {
    int32_t yl;     /* Locked / steady-state step-size multiplier.        */
    int16_t yu;     /* Unlocked / non-steady-state step-size multiplier.  */
    int16_t dms;    /* Short-term energy estimate.                        */
    int16_t dml;    /* Long-term energy estimate.                         */
    int16_t ap;     /* Linear weighting coefficient of 'yl' and 'yu'.     */
    int16_t a[2];   /* Pole-predictor coefficients.                       */
    int16_t b[6];   /* Zero-predictor coefficients.                       */
    int16_t pk[2];  /* Signs of previous two reconstructed-signal samples.*/
    int16_t dq[6];  /* Previous 6 quantized diff samples (float format).  */
    int16_t sr[2];  /* Previous 2 reconstructed-signal samples (float).   */
    int8_t  td;     /* Delayed tone detect (1988 version).                */
} g726_state;

/* Reset state to the standard CCITT G.721 initial values. */
void g726_init(g726_state *st);

/* Encode `nsamp` (assumed even) signed-16-bit linear @ 8 kHz samples to
 * G.726-32 with AAL2 bit-packing. 4 bits/sample, 2 samples/byte, first sample
 * of each pair in the high nibble. Returns bytes written (= nsamp / 2). */
int g726_aal2_encode(g726_state *st, const int16_t *pcm, int nsamp, uint8_t *out);

/* Decode `nbytes` of AAL2-packed G.726-32 to up to `maxs` PCM16 samples.
 * Returns the number of samples written (= nbytes * 2, capped at `maxs`). */
int g726_aal2_decode(g726_state *st, const uint8_t *in, int nbytes, int16_t *pcm, int maxs);

#endif /* SMARTSPOT_G726_H */
