/*
 * mbelib_plugin.c — a SmartSPOT software-vocoder plugin around mbelib.
 *
 *                      RECEIVE (DECODE) ONLY.
 *
 * mbelib is a decoder. It has no encoder, so this plugin can turn received
 * digital voice into audio and can NOT make digital voice from audio: a node
 * that has only this plugin can listen to a talkgroup, module or room and
 * cannot transmit into it. smartspotd reports that at start-up ("vocoder is
 * RECEIVE-ONLY") and refuses to transmit; it never sends silence instead.
 *
 * Nothing of mbelib is in this repository, and the top-level Makefile never
 * builds this file. Whoever wants the plugin fetches mbelib themselves,
 * reviews it, and runs the Makefile next to this file (see README.md there —
 * including the notes on patents, which are yours to check).
 *
 * Division of work:
 *   - error correction and interleaving: SmartSPOT's own ambe_fec.c, compiled
 *     into the plugin. mbelib's own ECC is not called.
 *   - the corrected information bits are handed to mbelib in the order its
 *     `ambe_d` arrays use;
 *   - mbelib decodes the speech-model parameters and synthesises the audio.
 *
 * Written against szechyjs/mbelib 1.3.0 (commit 9a04ed5c). Its API is used
 * as it is there; no file of it is changed.
 */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "vocoder/ambe_fec.h"
#include "vocoder/vocoder_plugin.h"

#include "mbelib.h"

#ifndef MBEPLUG_ORIGIN
#define MBEPLUG_ORIGIN "mbelib (revision not recorded at build time), decode only"
#endif

/* mbelib's "unvoiced quality" knob: how many random-phase sinusoids make up an
 * unvoiced band. 3 is what the programs it was written for use. */
#define UVQUALITY 3

typedef struct {
	int       codec;
	mbe_parms cur, prev, enh; /* this stream's decoder state */
} ctx_t;

static void *mp_open(int codec)
{
	ctx_t *c;

	if (codec != SSV_CODEC_AMBE2_3600X2450
#ifdef MBEPLUG_DSTAR
	    && codec != SSV_CODEC_AMBE_3600X2400
#endif
	   )
		return NULL;
	c = calloc(1, sizeof *c);
	if (!c)
		return NULL;
	c->codec = codec;
	mbe_initMbeParms(&c->cur, &c->prev, &c->enh);
	return c;
}

static void mp_close(void *vctx)
{
	free(vctx);
}

/* mbelib's float output to 16-bit samples: its own mbe_floattoshort() scaling
 * (gain 7, limit +-32760, truncation), with one difference — a sample that is
 * not a number becomes 0 instead of being converted (which C leaves
 * undefined). */
static void to_pcm(const float *in, int16_t *out)
{
	for (int i = 0; i < SSV_PCM_SAMPLES; i++) {
		float a = 7.0f * in[i];
		if (isnan(a))
			a = 0.0f;
		else if (a > 32760.0f)
			a = 32760.0f;
		else if (a < -32760.0f)
			a = -32760.0f;
		out[i] = (int16_t)a;
	}
}

static int mp_decode(void *vctx, const uint8_t frame[SSV_FRAME_BYTES],
		     int16_t pcm[SSV_PCM_SAMPLES])
{
	ctx_t *c = vctx;
	ambe_fec_t f;
	char d[49], err_str[64];
	float out[SSV_PCM_SAMPLES];
	int errs, errs2;

	if (!c || !frame || !pcm)
		return -1;
	if (ambe_fec_unpack(c->codec, frame, &f) < 0)
		return -1;
	/* mbelib takes the error counts to decide between playing a frame,
	 * repeating the last one (more than 3 errors) and muting (after 3
	 * repeats). errs2 is at most 8 here; err_str gets one mark per error. */
	errs = f.errs_c0;
	errs2 = f.errs_c0 + f.errs_c1;
	memset(d, 0, sizeof d);

	if (c->codec == SSV_CODEC_AMBE2_3600X2450) {
		uint8_t bits[AMBE2_INFO_BITS];
		ambe2_to_bits(&f, bits);
		for (int i = 0; i < AMBE2_INFO_BITS; i++)
			d[i] = (char)bits[i];
		mbe_processAmbe2450Dataf(out, &errs, &errs2, err_str, d,
					 &c->cur, &c->prev, &c->enh, UVQUALITY);
	}
#ifdef MBEPLUG_DSTAR
	else {
		uint8_t bits[AMBE_DSTAR_INFO_BITS];
		ambe_dstar_to_bits(&f, bits);
		for (int i = 0; i < AMBE_DSTAR_INFO_BITS; i++)
			d[i] = (char)bits[i];

		if (ambe_dstar_b0(&f) >= 126) {
			/* Pitch field 126/127: a tone frame (DTMF and the like).
			 * mbelib 1.3.0 does not synthesise D-STAR tones — it plays
			 * silence and restarts its state — but first prints two
			 * lines to stderr for every such frame. Same result here,
			 * without the printing. */
			memset(out, 0, sizeof out);
			mbe_initMbeParms(&c->cur, &c->prev, &c->enh);
		} else {
			mbe_processAmbe2400Dataf(out, &errs, &errs2, err_str, d,
						 &c->cur, &c->prev, &c->enh, UVQUALITY);
		}
	}
#endif
	to_pcm(out, pcm);
	return SSV_PCM_SAMPLES;
}

static const smartspot_vocoder_plugin_t PLUGIN = {
	.abi         = SMARTSPOT_VOCODER_ABI,
	.struct_size = sizeof(smartspot_vocoder_plugin_t),
	.name        = "mbelib",
	.version     = MBELIB_VERSION,
	.license     = "ISC",
	.origin      = MBEPLUG_ORIGIN,
	.flags       = 0, /* one call at a time: mbelib draws from rand() */
	.caps        = {
		[SSV_CODEC_AMBE2_3600X2450] = SSV_CAP_DECODE,
#ifdef MBEPLUG_DSTAR
		[SSV_CODEC_AMBE_3600X2400]  = SSV_CAP_DECODE,
#endif
	},
	.open   = mp_open,
	.close  = mp_close,
	.decode = mp_decode,
	.encode = NULL,
};

const smartspot_vocoder_plugin_t *smartspot_vocoder_plugin_v1(void)
{
	return &PLUGIN;
}
