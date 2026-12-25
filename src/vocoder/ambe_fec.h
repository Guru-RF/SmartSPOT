/*
 * ambe_fec.h — the forward error correction and interleaving that wrap an AMBE
 * voice frame on the air, for the two frame types SmartSPOT handles. No speech
 * coding happens here: this is only the Golay / scrambler / interleave layer
 * that turns the vocoder's information bits into the 72-bit channel frame and
 * back.
 *
 *   SSV_CODEC_AMBE2_3600X2450 (DMR, YSF DN): 49 information bits.
 *       C0 = extended Golay(24,12) over u0
 *       C1 = Golay(23,12) over u1, XORed with 23 scrambler bits seeded by u0
 *       25 unprotected bits
 *   SSV_CODEC_AMBE_3600X2400 (D-STAR): 48 information bits.
 *       C0 = extended Golay(24,12) over u0
 *       C1 = extended Golay(24,12) over u1, XORed with 24 scrambler bits
 *       24 unprotected bits
 *
 * The scrambler is the 16-bit linear congruential sequence
 * pr[0] = 16*u0, pr[n] = (173*pr[n-1] + 13849) mod 65536, bit n = pr[n] >> 15.
 *
 * Uses: checking that a frame a software vocoder produced is a real frame
 * (vocoder.c, vocoder_kat.c), building known-answer frames, and giving an
 * out-of-tree vocoder adapter the information bits without its own FEC code.
 */
#ifndef SMARTSPOT_AMBE_FEC_H
#define SMARTSPOT_AMBE_FEC_H

#include <stdint.h>

#include "vocoder_plugin.h" /* SSV_CODEC_*, SSV_FRAME_BYTES */

#define AMBE_FRAME_BYTES SSV_FRAME_BYTES

typedef struct {
	uint16_t u0;      /* 12 information bits protected by C0                 */
	uint16_t u1;      /* 12 information bits protected by C1                 */
	uint32_t c;       /* unprotected bits, first on-air bit in the MSB:
	                   * 25 for AMBE+2, 24 for D-STAR                        */
	uint8_t  errs_c0; /* bit errors found in C0: 0..3 corrected, 4 = more
	                   * than the code can correct (u0 is then unreliable)   */
	uint8_t  errs_c1; /* same for C1 (0..3 for the AMBE+2 (23,12) word)      */
} ambe_fec_t;

/* Split a channel frame into its information bits, correcting what the code
 * can. Returns the number of bit errors found (0 = both code words are valid),
 * or -1 for an unknown codec. */
int ambe_fec_unpack(int codec, const uint8_t in[AMBE_FRAME_BYTES], ambe_fec_t *out);

/* Build the channel frame for the given information bits (errs_* ignored).
 * Returns 0, or -1 for an unknown codec. */
int ambe_fec_pack(int codec, const ambe_fec_t *f, uint8_t out[AMBE_FRAME_BYTES]);

/* Bit errors in the frame's two code words: 0 = a valid frame. -1 = unknown codec. */
int ambe_fec_errors(int codec, const uint8_t in[AMBE_FRAME_BYTES]);

/* ---- AMBE+2 information bits in vocoder order --------------------------- *
 * The 49 bits in the order the half-rate vocoder numbers them (u0 MSB first,
 * u1 MSB first, then the 25 unprotected bits) — the `ambe_d[49]` array of
 * mbelib. One bit per byte. AMBE+2 only. */
#define AMBE2_INFO_BITS 49
void ambe2_to_bits(const ambe_fec_t *f, uint8_t bits[AMBE2_INFO_BITS]);
void ambe2_from_bits(const uint8_t bits[AMBE2_INFO_BITS], ambe_fec_t *f);

/* The 7-bit pitch field b0 of an AMBE+2 frame. 0..119 = a voice frame with
 * that pitch index, 120..123 = erasure, 124..125 = silence, 126..127 = tone. */
int ambe2_b0(const ambe_fec_t *f);

/* ---- D-STAR information bits in vocoder order ---------------------------- *
 * The same idea for the D-STAR codec, in the numbering mbelib's `ambe_d` array
 * uses for it: u0 MSB first (0..11), u1 MSB first (12..23), position 24 unused
 * (always 0 here), then the 24 unprotected bits — on the air they travel two
 * per group of six; first the first bit of every pair (25..36), then the
 * second bit of every pair (37..48). One bit per byte. D-STAR only.
 * (Layout cross-checked against two independent sources; docs/VOCODER.md.) */
#define AMBE_DSTAR_INFO_BITS 49
void ambe_dstar_to_bits(const ambe_fec_t *f, uint8_t bits[AMBE_DSTAR_INFO_BITS]);
void ambe_dstar_from_bits(const uint8_t bits[AMBE_DSTAR_INFO_BITS], ambe_fec_t *f);

/* The 7-bit pitch field b0 of a D-STAR frame (positions 0..5 and 48).
 * 0..123 = a voice frame with that pitch index, 124 = the "null" voice frame
 * gateways send when there is nothing to say, 126..127 = a tone frame. */
int ambe_dstar_b0(const ambe_fec_t *f);

/* ---- frames with a known meaning ---------------------------------------- *
 * Nine-byte constants that amateur digital-voice software has carried for
 * years as the vocoder chip's output for "nothing to say". Each one is a valid
 * frame under the FEC above (checked by tests/vocoder/test_ambe_fec.c). */
extern const uint8_t AMBE2_SILENCE[AMBE_FRAME_BYTES];      /* AMBE+2 silence, b0 = 124  */
extern const uint8_t AMBE2_NULL[AMBE_FRAME_BYTES];         /* AMBE+2 erasure, b0 = 120  */
extern const uint8_t AMBE_DSTAR_NULL[AMBE_FRAME_BYTES];    /* D-STAR null frame, b0 = 124 */
extern const uint8_t AMBE_DSTAR_SILENCE[AMBE_FRAME_BYTES]; /* D-STAR silence, b0 = 120,
                                                            * no band voiced, lowest gain */

#endif /* SMARTSPOT_AMBE_FEC_H */
