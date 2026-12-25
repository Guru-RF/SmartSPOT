/* 16 kHz <-> 8 kHz 2:1 resampler for the BrandMeister/DMR (AMBE @ 8 kHz) path.
 * 48-tap FIR low-pass (~3.4 kHz, the AMBE usable band) + decimate/interpolate.
 * Extracted from the audio.c of SVXBridge's brandmeister-mmdvm reference (docs/PROVENANCE.md). */
#ifndef SMARTSPOT_BM_RESAMPLE_H
#define SMARTSPOT_BM_RESAMPLE_H

#include <stdint.h>

typedef struct resample resample_t;

resample_t *resample_new(void);
void        resample_free(resample_t *r);

/* Downsample 16k -> 8k (FIR low-pass + decimate by 2). Returns n16/2 samples. */
int resample_down_16k_8k(resample_t *r, const int16_t *in16k, int n16, int16_t *out8k);
/* Upsample 8k -> 16k (zero-stuff by 2, FIR low-pass, x2 gain). Returns n8*2. */
int resample_up_8k_16k(resample_t *r, const int16_t *in8k, int n8, int16_t *out16k);

#endif /* SMARTSPOT_BM_RESAMPLE_H */
