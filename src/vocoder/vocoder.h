/*
 * vocoder.h — the one place the digital-voice backends (BrandMeister DMR,
 * D-STAR, YSF/Fusion) get AMBE frames turned into audio and back.
 *
 * Two kinds of backend can sit behind it:
 *
 *   software  an external plugin (vocoder_plugin.h), built from pinned source
 *             outside this repository and installed next to the daemon. The
 *             default: with no
 *             [vocoder] section the daemon loads
 *             SMARTSPOT_VOCODER_DEFAULT_PLUGIN and needs no DV stick.
 *   hardware  the DVSI AMBE-3000 stick (src/bm/ambe.c + ambe_shared.c). Used
 *             only when [vocoder] backend lists it; never probed otherwise.
 *
 * Routing is per codec and per direction: each of the four routes
 * (AMBE+2 decode/encode, D-STAR decode/encode) goes to the first backend in
 * the configured preference order that can actually do it. A route nobody can
 * serve is reported as such — callers get VOCODER_E_UNSUPPORTED and the
 * backends refuse to start a transmission or to announce a talker instead of
 * passing silence along. Analog backends do not come through here at all.
 *
 * See docs/VOCODER.md.
 */
#ifndef SMARTSPOT_VOCODER_H
#define SMARTSPOT_VOCODER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "../config.h"      /* vocoder_config_t, vocoder_backend_t */
#include "vocoder_plugin.h" /* SSV_* geometry and codec ids */

#define VOCODER_PCM_SAMPLES SSV_PCM_SAMPLES /* 160 samples, 20 ms @ 8 kHz */
#define VOCODER_FRAME_BYTES SSV_FRAME_BYTES /* 9 bytes, 72 bits           */

typedef enum {
	VOCODER_AMBE2 = SSV_CODEC_AMBE2_3600X2450, /* DMR + YSF/Fusion DN */
	VOCODER_DSTAR = SSV_CODEC_AMBE_3600X2400   /* D-STAR              */
} vocoder_codec_t;
#define VOCODER_CODECS SSV_CODEC_COUNT

typedef enum { VOCODER_DECODE = 0, VOCODER_ENCODE = 1 } vocoder_dir_t;
#define VOCODER_DIRS 2

/* Results of vocoder_encode / vocoder_decode. All failures are negative. */
#define VOCODER_E_IO          (-1) /* the backend failed                          */
#define VOCODER_E_BUSY        (-2) /* the shared stick is mid-stream in the other
				    * mode; drop this frame (not a fault)         */
#define VOCODER_E_UNSUPPORTED (-3) /* no backend does this codec in this direction */
#define VOCODER_E_INVALID     (-4) /* bad arguments or a frame that is not one    */

/* Consecutive failures on a route before the vocoder gives up on the backend
 * serving it (see "Failover" in docs/VOCODER.md). 25 frames = half a second. */
#define VOCODER_FAIL_LIMIT 25

typedef struct vocoder        vocoder_t;
typedef struct vocoder_stream vocoder_stream_t;

/* Create the vocoder service for this node. Loads and checks the software
 * plugin if the config asks for one; never touches hardware (see
 * vocoder_autoattach). NULL only when out of memory. */
vocoder_t *vocoder_new(const vocoder_config_t *cfg);
/* Close everything. All streams must be closed first. */
void       vocoder_free(vocoder_t *v);

/* ---- the hardware backend ------------------------------------------------ */

/* Does the configured preference list name the hardware stick at all? */
bool vocoder_wants_hardware(const vocoder_t *v);
bool vocoder_has_hardware(const vocoder_t *v);

/* Open the DVSI stick on `device` and make it the hardware backend. `ident`
 * is its product/version string for the logs (may be ""). 0 / -1. */
int vocoder_attach_hardware(vocoder_t *v, const char *device, int baud,
			    int dstar_ns, const char *ident);

/* Finds a stick: probe `hint` (may be "") and, failing that, scan. Fills
 * `found` and `id_out`. 0 = found. (brandmeister_ambe_find has this shape.) */
typedef int (*vocoder_find_fn)(const char *hint, int baud,
			       char *found, size_t found_cap,
			       char *id_out, size_t id_cap);

/* Startup helper shared by the three digital backends: if the config wants
 * hardware and none is attached yet, find the stick and attach it.
 *   device      in: the backend's ambe_device setting ("", "auto" or a path);
 *               out: the path that was found
 *   state_path  optional file remembering the last found path across boots
 *               (used as the hint when device is auto); NULL = none
 * Returns 0 = hardware is attached, 1 = the config does not want hardware
 * (nothing was probed), -1 = wanted but not found or not usable. */
int vocoder_autoattach(vocoder_t *v, const char *who, vocoder_find_fn find,
		       char *device, size_t device_cap, int baud, int dstar_ns,
		       const char *state_path);

/* ---- the software backend ------------------------------------------------ */

/* Make an in-process vocoder the software backend (same checks and
 * known-answer tests as a loaded plugin). For tests and for a codec that is
 * one day linked in; the config file cannot reach this. 0 / -1. */
int vocoder_attach_software(vocoder_t *v, const smartspot_vocoder_plugin_t *p);

/* ---- what is available --------------------------------------------------- */

bool vocoder_can(const vocoder_t *v, vocoder_codec_t c, vocoder_dir_t d);
/* True if the codec can be used in at least one direction. */
bool vocoder_usable(const vocoder_t *v, vocoder_codec_t c);
/* VOC_NONE, VOC_HARDWARE or VOC_SOFTWARE: who serves this route right now. */
vocoder_backend_t vocoder_route(const vocoder_t *v, vocoder_codec_t c, vocoder_dir_t d);

const char *vocoder_codec_name(vocoder_codec_t c); /* "AMBE+2 3600x2450" ...     */
/* "hardware:DVSI ...", "software:<name> <version> (<license>)" or "none". */
const char *vocoder_backend_label(const vocoder_t *v, vocoder_backend_t b);
/* "decode=<label> encode=<label>" for one codec. */
void vocoder_describe(const vocoder_t *v, vocoder_codec_t c, char *out, size_t cap);
/* Log every route at info level. */
void vocoder_log_routes(const vocoder_t *v);

/* `smartspotd -V`: report what the configured vocoder can do and return the
 * process exit code. Loads and tests the software plugin exactly as a normal
 * start does; opens no serial device, radio, sound card or socket (hardware,
 * when configured, is reported as "not probed by this check").
 *   0  every route the configuration can serve without hardware works
 *      (software: both codecs, both directions)
 *   1  at least one route has no backend
 *   3  hardware is the only configured backend, so nothing was tested */
int vocoder_selfcheck(const vocoder_config_t *cfg);

/* Startup gate for a digital backend: can `tag` ("brandmeister", "dstar2", ...)
 * run on network `what` ("BrandMeister", "D-STAR", "Fusion")? True when the
 * codec works in at least one direction. Logs the reason when it cannot, and
 * says plainly when only one direction works — the backend then refuses the
 * other one instead of passing silence. */
bool vocoder_backend_ready(const vocoder_t *v, vocoder_codec_t c,
			   const char *tag, const char *what);

/* ---- streams ------------------------------------------------------------- *
 * One stream per voice path (one per backend worker). A stream owns its own
 * software codec state; hardware is shared between streams with the stick's
 * existing arbitration (ambe_shared.h). A stream is used by one thread at a
 * time; vocoder_stream_can / vocoder_stream_refused may be called from any. */

vocoder_stream_t *vocoder_stream_open(vocoder_t *v, vocoder_codec_t c, const char *user);
void              vocoder_stream_close(vocoder_stream_t *s);

bool vocoder_stream_can(const vocoder_stream_t *s, vocoder_dir_t d);
/* Say (at most once every few seconds) that audio in this direction is being
 * turned away because nothing can code it. */
void vocoder_stream_refused(vocoder_stream_t *s, vocoder_dir_t d);

/* Encode 160 samples of 8 kHz PCM. Returns VOCODER_FRAME_BYTES with the frame
 * in `out`, or a VOCODER_E_* code (out_cap must be >= VOCODER_FRAME_BYTES). */
int vocoder_encode(vocoder_stream_t *s, const int16_t *pcm, uint8_t *out, size_t out_cap);

/* Decode one channel frame (in_len must be VOCODER_FRAME_BYTES) into `pcm`
 * (room for VOCODER_PCM_SAMPLES). Returns the sample count, or a VOCODER_E_*
 * code. */
int vocoder_decode(vocoder_stream_t *s, const uint8_t *in, size_t in_len, int16_t *pcm);

#endif /* SMARTSPOT_VOCODER_H */
