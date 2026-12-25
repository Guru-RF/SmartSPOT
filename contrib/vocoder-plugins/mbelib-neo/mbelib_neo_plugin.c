/* mbelib_neo_plugin.c — mbelib-neo behind the SmartSPOT vocoder plugin ABI v1:
 * encode and decode for AMBE+2 3600x2450 (DMR, Fusion DN) and AMBE 3600x2400
 * (D-STAR). This file is the adapter only. No line of mbelib-neo is in this
 * repository; the plugin is built against a pinned checkout that the builder
 * supplies (see Makefile and README.md), and the result contains
 * GPL-2.0-or-later code. What has to go with a binary of it (licence files,
 * corresponding source) and mbelib-neo's patent notice: README.md and
 * docs/VOCODER.md §5.
 *
 * Framing: the library produces and consumes the 49 information bits (48 for
 * D-STAR, carried in the same 49-entry array); the 72-bit channel frame
 * (Golay words, scrambler, bit order) is built and checked by SmartSPOT's own
 * src/vocoder/ambe_fec.c, the same code the daemon checks every outgoing frame
 * with. Each context owns its encoder and its decoder state, so streams share
 * nothing and calls on different contexts may run concurrently.
 */
#include <stdlib.h>
#include <string.h>

#include "mbelib-neo/mbelib.h"

#include "vocoder/ambe_fec.h"
#include "vocoder/vocoder_plugin.h"

#ifndef NEOPLUG_ORIGIN
#define NEOPLUG_ORIGIN "arancormonk/mbelib-neo, UNVERIFIED source"
#endif
#ifndef NEOPLUG_VERSION
#define NEOPLUG_VERSION "unknown"
#endif

typedef struct {
	int codec;
	mbe_ambe2450_encoder *e2450;
	mbe_ambe2400_encoder *e2400;
	mbe_parms enc_cur, enc_prev, enc_enh;
	mbe_parms dec_cur, dec_prev, dec_enh;
	uint32_t dec_n;                     /* frames decoded on this stream */
} ctx_t;

static void np_close(void *p)
{
	ctx_t *c = p;
	if (!c)
		return;
	if (c->e2450)
		mbe_ambe2450EncoderFree(c->e2450);
	if (c->e2400)
		mbe_ambe2400EncoderFree(c->e2400);
	free(c);
}

static void *np_open(int codec)
{
	ctx_t *c;
	if (codec != SSV_CODEC_AMBE2_3600X2450 && codec != SSV_CODEC_AMBE_3600X2400)
		return NULL;
	c = calloc(1, sizeof *c);
	if (!c)
		return NULL;
	c->codec = codec;
	if (codec == SSV_CODEC_AMBE2_3600X2450)
		c->e2450 = mbe_ambe2450EncoderAlloc();
	else
		c->e2400 = mbe_ambe2400EncoderAlloc();
	if (!c->e2450 && !c->e2400) {
		free(c);
		return NULL;
	}
	mbe_initMbeParms(&c->enc_cur, &c->enc_prev, &c->enc_enh);
	mbe_initMbeParms(&c->dec_cur, &c->dec_prev, &c->dec_enh);
	return c;
}

static int np_encode(void *p, const int16_t pcm[SSV_PCM_SAMPLES], uint8_t frame[SSV_FRAME_BYTES])
{
	ctx_t *c = p;
	char d[49];
	uint8_t bits[49];
	ambe_fec_t f;
	int r;

	if (!c || !pcm || !frame)
		return -1;
	memset(d, 0, sizeof d);
	if (c->codec == SSV_CODEC_AMBE2_3600X2450)
		r = mbe_encodeAmbe2450ParmsShort(c->e2450, pcm, d, &c->enc_cur, &c->enc_prev);
	else
		r = mbe_encodeAmbe2400ParmsShort(c->e2400, pcm, d, &c->enc_cur, &c->enc_prev);
	if (r < 0)
		return -1;
	mbe_moveMbeParms(&c->enc_cur, &c->enc_prev);
	for (int i = 0; i < 49; i++)
		bits[i] = (uint8_t)(d[i] & 1);
	if (c->codec == SSV_CODEC_AMBE2_3600X2450)
		ambe2_from_bits(bits, &f);
	else
		ambe_dstar_from_bits(bits, &f);
	if (ambe_fec_pack(c->codec, &f, frame) != 0)
		return -1;
	return SSV_FRAME_BYTES;
}

static int np_decode(void *p, const uint8_t frame[SSV_FRAME_BYTES], int16_t pcm[SSV_PCM_SAMPLES])
{
	ctx_t *c = p;
	ambe_fec_t f;
	uint8_t bits[49];
	char d[49];
	short out[SSV_PCM_SAMPLES];
	mbe_process_result res;
	int r;

	if (!c || !frame || !pcm)
		return -1;
	if (ambe_fec_unpack(c->codec, frame, &f) < 0)
		return -1;
	if (c->codec == SSV_CODEC_AMBE2_3600X2450)
		ambe2_to_bits(&f, bits);
	else
		ambe_dstar_to_bits(&f, bits);
	for (int i = 0; i < 49; i++)
		d[i] = (char)bits[i];

	/* Tell the library what the channel decoder saw, so that it repeats and
	 * mutes damaged frames by its own rules instead of playing them. */
	mbe_initProcessResult(&res);
	res.c0_errors = f.errs_c0 > 3 ? 3 : f.errs_c0;
	res.protected_errors = f.errs_c1;
	res.total_errors = res.c0_errors + res.protected_errors;
	res.flags = MBE_PROCESS_FLAG_C0_VALID;
	if (f.errs_c0 > 3)
		res.flags |= MBE_PROCESS_FLAG_C0_UNCORRECTABLE;

	/* The library draws the noise of muted frames from a generator that
	 * belongs to the calling thread, not to the stream. Seed it from this
	 * stream's own frame count, so that what a stream plays never depends on
	 * the other streams decoded on the same thread. */
	mbe_setThreadRngSeed((c->dec_n++ + 1u) * 2654435761u ^ (uint32_t)c->codec);

	memset(out, 0, sizeof out);
	if (c->codec == SSV_CODEC_AMBE2_3600X2450)
		r = mbe_processAmbe2450Data(out, &res, d, &c->dec_cur, &c->dec_prev, &c->dec_enh);
	else
		r = mbe_processAmbe2400Data(out, &res, d, &c->dec_cur, &c->dec_prev, &c->dec_enh);
	if (r < 0)
		return -1;
	for (int i = 0; i < SSV_PCM_SAMPLES; i++)
		pcm[i] = out[i];
	return SSV_PCM_SAMPLES;
}

static const smartspot_vocoder_plugin_t DESC = {
	.abi = SMARTSPOT_VOCODER_ABI,
	.struct_size = sizeof(smartspot_vocoder_plugin_t),
	.name = "mbelib-neo",
	.version = NEOPLUG_VERSION,
	.license = "GPL-2.0-or-later",
	.origin = NEOPLUG_ORIGIN,
	.flags = SSV_FLAG_THREADSAFE,
	.caps = { SSV_CAP_DECODE | SSV_CAP_ENCODE, SSV_CAP_DECODE | SSV_CAP_ENCODE },
	.open = np_open,
	.close = np_close,
	.decode = np_decode,
	.encode = np_encode,
};

SMARTSPOT_VOCODER_EXPORT const smartspot_vocoder_plugin_t *smartspot_vocoder_plugin_v1(void)
{
	return &DESC;
}
