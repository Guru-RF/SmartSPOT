/*
 * vocoder_plugin.h — SmartSPOT external software-vocoder plugin ABI, version 1.
 *
 * This is the ONLY contract between smartspotd and an out-of-tree software
 * vocoder. smartspotd ships no AMBE codec: a software vocoder is a separate
 * shared object that the operator builds from source, installs, and names in
 * the [vocoder] config section. Nothing here is enabled by default (see
 * docs/VOCODER.md).
 *
 * The boundary is "chip-equivalent": a plugin takes and returns exactly the
 * 9-byte channel frames a DVSI AMBE-3000 takes and returns in that mode, so
 * the forward error correction and interleaving belong to the plugin (helpers
 * for both live in ambe_fec.h and may be reused).
 *
 *   SSV_CODEC_AMBE2_3600X2450  AMBE+2 half rate, 2450 bit/s voice + 1150 bit/s
 *       FEC. Used by DMR (BrandMeister) and by YSF/Fusion DN (V/D mode 2).
 *       Frame = the 72 bits of one DMR voice frame in air order, first
 *       transmitted bit in the MSB of byte 0 (the layout of a DMRD burst and of
 *       an AMBE-3000 channel packet at rate-table index 33).
 *   SSV_CODEC_AMBE_3600X2400   AMBE, 2400 bit/s voice + 1200 bit/s FEC. Used by
 *       D-STAR. Frame = the 9 voice bytes of a D-STAR DV frame as they travel
 *       in DCS/DSVT packets (first transmitted bit in the LSB of byte 0; the
 *       layout of an AMBE-3000 channel packet with the D-STAR RATEP).
 *
 * Audio is 8 kHz, signed 16-bit, host-endian, mono, 160 samples (20 ms).
 *
 * Rules a plugin must follow:
 *   - Honest labels. `name`, `license` and `origin` describe the codec that is
 *     really inside. smartspotd logs them, always prefixed "software:"; a
 *     plugin must never present itself as DVSI hardware.
 *   - Advertise only what works. Each advertised codec/direction is checked
 *     with known-answer tests when the plugin is loaded, and a direction that
 *     fails is not used.
 *   - encode() returns SSV_FRAME_BYTES and writes a frame whose FEC is valid;
 *     decode() returns SSV_PCM_SAMPLES for ANY 9-byte input (conceal or mute a
 *     damaged frame, as the chip does). A negative return is an internal
 *     failure, never "this frame was bad".
 *   - One context serves one voice stream (its own encoder and decoder state).
 *     smartspotd never calls one context from two threads at once. Unless
 *     SSV_FLAG_THREADSAFE is set it also never runs two calls into the plugin
 *     at the same time, whatever the context.
 *   - No hidden side effects: no network, no files, no process control.
 *
 * This ABI is deliberately not compatible with any other program's plugin
 * format; a binary built for something else will not load.
 */
#ifndef SMARTSPOT_VOCODER_PLUGIN_H
#define SMARTSPOT_VOCODER_PLUGIN_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SMARTSPOT_VOCODER_ABI    1u
#define SMARTSPOT_VOCODER_SYMBOL "smartspot_vocoder_plugin_v1"

#define SSV_PCM_SAMPLES 160 /* one 20 ms frame at 8 kHz           */
#define SSV_FRAME_BYTES 9   /* one 72-bit channel frame (with FEC) */

enum {
	SSV_CODEC_AMBE2_3600X2450 = 0, /* DMR + YSF/Fusion DN */
	SSV_CODEC_AMBE_3600X2400  = 1, /* D-STAR              */
	SSV_CODEC_COUNT           = 2
};

#define SSV_CAP_DECODE 0x1u /* channel frame -> PCM */
#define SSV_CAP_ENCODE 0x2u /* PCM -> channel frame */

/* Distinct contexts may be used from different threads at the same time. */
#define SSV_FLAG_THREADSAFE 0x1u

typedef struct smartspot_vocoder_plugin {
	uint32_t    abi;         /* SMARTSPOT_VOCODER_ABI                          */
	uint32_t    struct_size; /* sizeof(smartspot_vocoder_plugin_t)             */
	const char *name;        /* short id shown in logs, e.g. "mbelib"          */
	const char *version;     /* version of the codec implementation            */
	const char *license;     /* SPDX id of the codec implementation            */
	const char *origin;      /* where it comes from: upstream + pinned revision */
	uint32_t    flags;       /* SSV_FLAG_*                                     */
	uint32_t    caps[SSV_CODEC_COUNT]; /* SSV_CAP_* per SSV_CODEC_*            */

	/* New per-stream context for `codec`; NULL on failure. */
	void *(*open)(int codec);
	void  (*close)(void *ctx);
	/* Returns SSV_PCM_SAMPLES, or <0 on an internal failure. */
	int   (*decode)(void *ctx, const uint8_t frame[SSV_FRAME_BYTES],
			int16_t pcm[SSV_PCM_SAMPLES]);
	/* Returns SSV_FRAME_BYTES, or <0 on an internal failure. */
	int   (*encode)(void *ctx, const int16_t pcm[SSV_PCM_SAMPLES],
			uint8_t frame[SSV_FRAME_BYTES]);
} smartspot_vocoder_plugin_t;

/* The one symbol a plugin exports. It returns a descriptor that stays valid
 * for as long as the object is loaded. Declared with default visibility, so a
 * plugin can (and should) be built with -fvisibility=hidden and export nothing
 * else. */
#if defined(__GNUC__) || defined(__clang__)
#define SMARTSPOT_VOCODER_EXPORT __attribute__((visibility("default")))
#else
#define SMARTSPOT_VOCODER_EXPORT
#endif
typedef const smartspot_vocoder_plugin_t *(*smartspot_vocoder_plugin_fn)(void);
SMARTSPOT_VOCODER_EXPORT const smartspot_vocoder_plugin_t *smartspot_vocoder_plugin_v1(void);

#ifdef __cplusplus
}
#endif

#endif /* SMARTSPOT_VOCODER_PLUGIN_H */
