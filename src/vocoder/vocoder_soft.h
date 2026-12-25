/*
 * vocoder_soft.h — internal to src/vocoder: checking and (optionally) loading
 * an external software vocoder. Callers use vocoder.h.
 */
#ifndef SMARTSPOT_VOCODER_SOFT_H
#define SMARTSPOT_VOCODER_SOFT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/stat.h>

#include "vocoder_plugin.h"

typedef struct {
	void                             *dl;    /* dlopen handle; NULL if not ours to close */
	const smartspot_vocoder_plugin_t *p;
	uint32_t caps[SSV_CODEC_COUNT];  /* advertised AND passed its known-answer test */
	bool     threadsafe;
	char     label[160];             /* "software:<name> <version> (<license>)"     */
} vocoder_soft_t;

/* Was the plugin loader compiled into this binary (make VOCODER_PLUGIN=1)? */
bool vocoder_soft_loader_built(void);

/* The rule for a file the daemon will load as code: a regular file, owned by
 * root or by the daemon's own user (`euid`), and writable by nobody else.
 * 0 = acceptable; -1 with the reason in `err`. `path` is only for the message. */
int vocoder_soft_check_file(const struct stat *st, unsigned euid, const char *path,
			    char *err, size_t err_cap);
/* The rule for every directory above that file, up to "/": owned by root or the
 * daemon's user, and not writable by anybody else unless it is sticky. Together
 * the two rules mean nobody else can change the file or swap it for another. */
int vocoder_soft_check_dir(const struct stat *st, unsigned euid, const char *path,
			   char *err, size_t err_cap);

/* Load the plugin at `path`, validate it and run the known-answer tests.
 * NULL on any failure, with the reason in `err`. Always NULL when the loader
 * is not compiled in. */
vocoder_soft_t *vocoder_soft_load(const char *path, char *err, size_t err_cap);

/* Validate an already-resolved descriptor and run the known-answer tests on
 * it. `dl` (may be NULL) is dlclose()d by vocoder_soft_free. */
vocoder_soft_t *vocoder_soft_adopt(const smartspot_vocoder_plugin_t *p, void *dl,
				   char *err, size_t err_cap);

void vocoder_soft_free(vocoder_soft_t *s);

#endif /* SMARTSPOT_VOCODER_SOFT_H */
