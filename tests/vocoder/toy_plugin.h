/* toy_plugin.h — the toy fixture codec (toy_codec.h) wearing the plugin ABI, in
 * every shape the tests need: honest, partial, broken and dishonest. TEST
 * FIXTURE ONLY. The same code is linked into a test (attach in-process) and
 * built into small shared objects (toy_so.c) for the loader tests. */
#ifndef SMARTSPOT_TEST_TOY_PLUGIN_H
#define SMARTSPOT_TEST_TOY_PLUGIN_H

#include <stdatomic.h>

#include "../../src/vocoder/vocoder_plugin.h"

typedef enum {
	TOYV_FULL = 0,     /* all four routes, thread-safe                           */
	TOYV_DECODE_ONLY,  /* AMBE+2 decode only — the shape of a decode-only library */
	TOYV_ENCODE_ONLY,  /* both codecs, encode only                               */
	TOYV_AMBE2_ONLY,   /* AMBE+2 both ways, no D-STAR                            */
	TOYV_SERIAL,       /* all four routes, NOT thread-safe (host must serialise) */
	TOYV_BAD_ABI,      /* claims ABI 99                                          */
	TOYV_BAD_SIZE,     /* descriptor of the wrong size                           */
	TOYV_ENC_BADFEC,   /* encoder output is not a frame                          */
	TOYV_ENC_SILENT,   /* encoder answers everything with the silence frame      */
	TOYV_DEC_LOUD,     /* decoder turns silence frames into noise                */
	TOYV_DEC_DEAF,     /* decoder turns every frame into silence                 */
	TOYV_DEC_SHORT,    /* decoder returns 80 samples                             */
	TOYV_DEC_FLAT,     /* decoder ignores the pitch a frame names                */
	TOYV_MISLABEL,     /* says AMBE+2, makes D-STAR frames                       */
	TOYV_HWNAME,       /* calls itself "DVSI AMBE-3000"                          */
	TOYV_NO_LICENSE,   /* no license text                                        */
	TOYV_CAPS_NOFN,    /* advertises encode, has no encode()                     */
	TOYV_CAPS_UNKNOWN, /* advertises capability bits nobody defined              */
	TOYV_NO_CAPS,      /* advertises nothing                                     */
	TOYV_NULL,         /* returns no descriptor                                  */
	TOYV_COUNT
} toy_variant_t;

const smartspot_vocoder_plugin_t *toy_plugin_get(toy_variant_t v);

/* Fault injection and counters, for in-process use by a test. */
typedef struct {
	_Atomic int fail_encode;   /* encode() returns -1                       */
	_Atomic int fail_decode;   /* decode() returns -1                       */
	_Atomic int badfec_encode; /* encode() returns nine bytes that are no frame */
	_Atomic int fail_open;     /* open() returns NULL                       */
	_Atomic int slow_us;       /* each call takes this long                 */
} toy_inject_t;

typedef struct {
	_Atomic int opens, closes, encodes, decodes;
	_Atomic int inside;        /* calls in progress right now                */
	_Atomic int max_inside;    /* the most that ever overlapped              */
	_Atomic int ctx_overlap;   /* times one context was entered twice at once */
} toy_stats_t;

extern toy_inject_t toy_inject;
extern toy_stats_t  toy_stats;
void toy_plugin_reset(void); /* clear injection and counters */

#endif
