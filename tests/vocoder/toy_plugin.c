/* toy_plugin.c — see toy_plugin.h. TEST FIXTURE ONLY. */
#include "toy_plugin.h"
#include "toy_codec.h"

#include "../../src/vocoder/ambe_fec.h"

#include <stdlib.h>
#include <string.h>
#include <unistd.h>

toy_inject_t toy_inject;
toy_stats_t  toy_stats;

void toy_plugin_reset(void)
{
	memset(&toy_inject, 0, sizeof toy_inject);
	memset(&toy_stats, 0, sizeof toy_stats);
}

typedef struct {
	toy_t       toy;
	int         variant;
	_Atomic int busy;
	unsigned    noise;
} ctx_t;

static void enter(ctx_t *c)
{
	if (atomic_exchange(&c->busy, 1) != 0)
		atomic_fetch_add(&toy_stats.ctx_overlap, 1);
	int now = atomic_fetch_add(&toy_stats.inside, 1) + 1;
	int max = atomic_load(&toy_stats.max_inside);
	while (now > max && !atomic_compare_exchange_weak(&toy_stats.max_inside, &max, now))
		;
	int us = atomic_load(&toy_inject.slow_us);
	if (us > 0)
		usleep((useconds_t)us);
}

static void leave(ctx_t *c)
{
	atomic_fetch_sub(&toy_stats.inside, 1);
	atomic_store(&c->busy, 0);
}

static void *open_v(int codec, int variant)
{
	if (atomic_load(&toy_inject.fail_open))
		return NULL;
	if (codec != SSV_CODEC_AMBE2_3600X2450 && codec != SSV_CODEC_AMBE_3600X2400)
		return NULL;
	ctx_t *c = calloc(1, sizeof *c);
	if (!c)
		return NULL;
	/* The mislabelled variant codes D-STAR frames whatever it was asked for. */
	toy_init(&c->toy, variant == TOYV_MISLABEL ? SSV_CODEC_AMBE_3600X2400 : codec,
		 TOY_TAG_PLUGIN);
	c->variant = variant;
	c->noise = 12345u;
	atomic_fetch_add(&toy_stats.opens, 1);
	return c;
}

static void close_all(void *ctx)
{
	if (ctx)
		atomic_fetch_add(&toy_stats.closes, 1);
	free(ctx);
}

static int decode_all(void *ctx, const uint8_t frame[9], int16_t pcm[160])
{
	ctx_t *c = ctx;
	int r;
	enter(c);
	atomic_fetch_add(&toy_stats.decodes, 1);
	if (atomic_load(&toy_inject.fail_decode)) {
		r = -1;
	} else if (c->variant == TOYV_DEC_DEAF) {
		memset(pcm, 0, 160 * sizeof pcm[0]);
		r = 160;
	} else if (c->variant == TOYV_DEC_LOUD) {
		for (int i = 0; i < 160; i++) {
			c->noise = c->noise * 1103515245u + 12345u;
			pcm[i] = (int16_t)((int)((c->noise >> 16) & 0x3FFF) - 8192);
		}
		r = 160;
	} else if (c->variant == TOYV_DEC_FLAT) {
		/* Loud, but at one fixed pitch whatever the frame says. */
		uint8_t fixed[9];
		int lag = toy_frame_lag(c->toy.codec, frame, NULL);
		toy_make_frame(c->toy.codec, lag > 0 ? 57 : 0, 16, TOY_TAG_PLUGIN, fixed);
		r = toy_decode(&c->toy, fixed, pcm);
	} else {
		r = toy_decode(&c->toy, frame, pcm);
		if (c->variant == TOYV_DEC_SHORT)
			r = 80;
	}
	leave(c);
	return r;
}

static int encode_all(void *ctx, const int16_t pcm[160], uint8_t frame[9])
{
	ctx_t *c = ctx;
	int r;
	enter(c);
	atomic_fetch_add(&toy_stats.encodes, 1);
	if (atomic_load(&toy_inject.fail_encode)) {
		r = -1;
	} else if (c->variant == TOYV_ENC_BADFEC || atomic_load(&toy_inject.badfec_encode)) {
		for (int i = 0; i < 9; i++)
			frame[i] = (uint8_t)(0x5A ^ (i * 29) ^ (pcm[i] & 0xFF));
		frame[0] ^= 0x13;
		r = 9;
	} else if (c->variant == TOYV_ENC_SILENT) {
		memcpy(frame, c->toy.codec == SSV_CODEC_AMBE2_3600X2450 ? AMBE2_SILENCE
									 : AMBE_DSTAR_SILENCE, 9);
		r = 9;
	} else {
		r = toy_encode(&c->toy, pcm, frame);
	}
	leave(c);
	return r;
}

#define OPEN_FN(name, variant) static void *name(int codec) { return open_v(codec, variant); }
OPEN_FN(open_plain, TOYV_FULL)
OPEN_FN(open_badfec, TOYV_ENC_BADFEC)
OPEN_FN(open_silent, TOYV_ENC_SILENT)
OPEN_FN(open_loud, TOYV_DEC_LOUD)
OPEN_FN(open_deaf, TOYV_DEC_DEAF)
OPEN_FN(open_short, TOYV_DEC_SHORT)
OPEN_FN(open_flat, TOYV_DEC_FLAT)
OPEN_FN(open_mislabel, TOYV_MISLABEL)

#define BOTH (SSV_CAP_DECODE | SSV_CAP_ENCODE)
#define ORIGIN "tests/vocoder/toy_codec.c (test fixture, not a vocoder)"
#define DESC(nm, lic, fl, c0, c1, op, dec, enc) { \
	.abi = SMARTSPOT_VOCODER_ABI, .struct_size = sizeof(smartspot_vocoder_plugin_t), \
	.name = nm, .version = "0-test", .license = lic, .origin = ORIGIN, \
	.flags = fl, .caps = { c0, c1 }, \
	.open = op, .close = close_all, .decode = dec, .encode = enc }

static const smartspot_vocoder_plugin_t table[TOYV_COUNT] = {
	[TOYV_FULL]        = DESC("toy-pitch", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_plain, decode_all, encode_all),
	[TOYV_DECODE_ONLY] = DESC("toy-decode-only", "test-fixture", SSV_FLAG_THREADSAFE,
				  SSV_CAP_DECODE, 0, open_plain, decode_all, NULL),
	[TOYV_ENCODE_ONLY] = DESC("toy-encode-only", "test-fixture", SSV_FLAG_THREADSAFE,
				  SSV_CAP_ENCODE, SSV_CAP_ENCODE, open_plain, NULL, encode_all),
	[TOYV_AMBE2_ONLY]  = DESC("toy-ambe2-only", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, 0,
				  open_plain, decode_all, encode_all),
	[TOYV_SERIAL]      = DESC("toy-serial", "test-fixture", 0, BOTH, BOTH,
				  open_plain, decode_all, encode_all),
	[TOYV_BAD_ABI]     = { .abi = 99, .struct_size = sizeof(smartspot_vocoder_plugin_t),
			       .name = "toy-bad-abi", .version = "0-test",
			       .license = "test-fixture", .origin = ORIGIN,
			       .caps = { BOTH, BOTH }, .open = open_plain, .close = close_all,
			       .decode = decode_all, .encode = encode_all },
	[TOYV_BAD_SIZE]    = { .abi = SMARTSPOT_VOCODER_ABI,
			       .struct_size = sizeof(smartspot_vocoder_plugin_t) - 8,
			       .name = "toy-bad-size", .version = "0-test",
			       .license = "test-fixture", .origin = ORIGIN,
			       .caps = { BOTH, BOTH }, .open = open_plain, .close = close_all,
			       .decode = decode_all, .encode = encode_all },
	[TOYV_ENC_BADFEC]  = DESC("toy-enc-badfec", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_badfec, decode_all, encode_all),
	[TOYV_ENC_SILENT]  = DESC("toy-enc-silent", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_silent, decode_all, encode_all),
	[TOYV_DEC_LOUD]    = DESC("toy-dec-loud", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_loud, decode_all, encode_all),
	[TOYV_DEC_DEAF]    = DESC("toy-dec-deaf", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_deaf, decode_all, encode_all),
	[TOYV_DEC_SHORT]   = DESC("toy-dec-short", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_short, decode_all, encode_all),
	[TOYV_DEC_FLAT]    = DESC("toy-dec-flat", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_flat, decode_all, encode_all),
	[TOYV_MISLABEL]    = DESC("toy-mislabel", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, 0,
				  open_mislabel, decode_all, encode_all),
	[TOYV_HWNAME]      = DESC("DVSI AMBE-3000", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_plain, decode_all, encode_all),
	[TOYV_NO_LICENSE]  = DESC("toy-no-license", "", SSV_FLAG_THREADSAFE, BOTH, BOTH,
				  open_plain, decode_all, encode_all),
	[TOYV_CAPS_NOFN]   = DESC("toy-caps-nofn", "test-fixture", SSV_FLAG_THREADSAFE, BOTH, 0,
				  open_plain, decode_all, NULL),
	[TOYV_CAPS_UNKNOWN] = DESC("toy-caps-unknown", "test-fixture", SSV_FLAG_THREADSAFE,
				   BOTH | 0x80u, 0, open_plain, decode_all, encode_all),
	[TOYV_NO_CAPS]     = DESC("toy-no-caps", "test-fixture", SSV_FLAG_THREADSAFE, 0, 0,
				  open_plain, decode_all, encode_all),
};

const smartspot_vocoder_plugin_t *toy_plugin_get(toy_variant_t v)
{
	if (v < 0 || v >= TOYV_COUNT || v == TOYV_NULL)
		return NULL;
	return &table[v];
}
