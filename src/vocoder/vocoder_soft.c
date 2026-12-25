/* vocoder_soft.c — validate and (when built in) load an external software
 * vocoder plugin. See vocoder_plugin.h for the contract and docs/VOCODER.md
 * for the policy: nothing is loaded unless the operator names a plugin, and a
 * plugin is only used for what it proves it can do. */
#include "vocoder_soft.h"
#include "vocoder_kat.h"
#include "vocoder.h"

#include "../log.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef SMARTSPOT_VOCODER_PLUGIN
#define SMARTSPOT_VOCODER_PLUGIN 0
#endif

#if SMARTSPOT_VOCODER_PLUGIN
#include <dlfcn.h>
#include <limits.h>
#endif

bool vocoder_soft_loader_built(void)
{
	return SMARTSPOT_VOCODER_PLUGIN != 0;
}

/* A label we are willing to print: 1..max printable ASCII characters. */
static bool text_ok(const char *s, size_t max)
{
	if (!s || !s[0])
		return false;
	size_t n = 0;
	for (; s[n]; n++)
		if (n >= max || s[n] < 0x20 || s[n] > 0x7e)
			return false;
	return true;
}

/* Software must not carry the hardware's name in its own. */
static bool claims_hardware(const char *name)
{
	static const char *const bad[] = { "dvsi", "ambe-3000", "ambe3000", "hardware", NULL };
	for (int i = 0; bad[i]; i++)
		if (strcasestr(name, bad[i]))
			return true;
	return false;
}

vocoder_soft_t *vocoder_soft_adopt(const smartspot_vocoder_plugin_t *p, void *dl,
				   char *err, size_t err_cap)
{
	char scratch[8];
	if (!err || err_cap == 0) {
		err = scratch;
		err_cap = sizeof scratch;
	}
	err[0] = '\0';

	if (!p) {
		snprintf(err, err_cap, "the plugin returned no descriptor");
		return NULL;
	}
	if (p->abi != SMARTSPOT_VOCODER_ABI) {
		snprintf(err, err_cap, "plugin ABI is %u, this build speaks %u",
			 (unsigned)p->abi, (unsigned)SMARTSPOT_VOCODER_ABI);
		return NULL;
	}
	if (p->struct_size != sizeof *p) {
		snprintf(err, err_cap, "plugin descriptor is %u bytes, expected %zu",
			 (unsigned)p->struct_size, sizeof *p);
		return NULL;
	}
	if (!text_ok(p->name, 32) || !text_ok(p->version, 32) ||
	    !text_ok(p->license, 48) || !text_ok(p->origin, 160)) {
		snprintf(err, err_cap, "plugin name/version/license/origin missing or not plain text");
		return NULL;
	}
	if (claims_hardware(p->name)) {
		snprintf(err, err_cap, "a software plugin may not be named '%s'", p->name);
		return NULL;
	}
	if (!p->open || !p->close) {
		snprintf(err, err_cap, "plugin '%s' has no open()/close()", p->name);
		return NULL;
	}
	uint32_t any = 0;
	for (int c = 0; c < SSV_CODEC_COUNT; c++) {
		uint32_t caps = p->caps[c];
		if (caps & ~(SSV_CAP_DECODE | SSV_CAP_ENCODE)) {
			snprintf(err, err_cap, "plugin '%s' advertises unknown capability bits 0x%x",
				 p->name, (unsigned)caps);
			return NULL;
		}
		if (((caps & SSV_CAP_DECODE) && !p->decode) ||
		    ((caps & SSV_CAP_ENCODE) && !p->encode)) {
			snprintf(err, err_cap, "plugin '%s' advertises a direction it has no function for",
				 p->name);
			return NULL;
		}
		any |= caps;
	}
	if (!any) {
		snprintf(err, err_cap, "plugin '%s' advertises no codec", p->name);
		return NULL;
	}

	vocoder_soft_t *s = calloc(1, sizeof *s);
	if (!s) {
		snprintf(err, err_cap, "out of memory");
		return NULL;
	}
	s->dl = dl;
	s->p = p;
	s->threadsafe = (p->flags & SSV_FLAG_THREADSAFE) != 0;
	snprintf(s->label, sizeof s->label, "software:%s %s (%s)", p->name, p->version, p->license);

	log_info("vocoder: software plugin '%s' %s — license %s, origin %s",
		 p->name, p->version, p->license, p->origin);

	/* Use only what passes its known-answer test. */
	any = 0;
	for (int c = 0; c < SSV_CODEC_COUNT; c++) {
		static const uint32_t dirs[2] = { SSV_CAP_DECODE, SSV_CAP_ENCODE };
		for (int d = 0; d < 2; d++) {
			if (!(p->caps[c] & dirs[d]))
				continue;
			char why[160];
			const char *dn = dirs[d] == SSV_CAP_DECODE ? "decode" : "encode";
			if (vocoder_kat(p, c, dirs[d], why, sizeof why) == 0) {
				s->caps[c] |= dirs[d];
				log_info("vocoder: %s: %s %s passed its known-answer test",
					 s->label, vocoder_codec_name((vocoder_codec_t)c), dn);
			} else {
				log_warn("vocoder: %s: %s %s FAILED its known-answer test (%s) — not used",
					 s->label, vocoder_codec_name((vocoder_codec_t)c), dn, why);
			}
		}
		any |= s->caps[c];
	}
	if (!any) {
		snprintf(err, err_cap, "nothing plugin '%s' advertises passed its known-answer test",
			 p->name);
		free(s);
		return NULL;
	}
	return s;
}

int vocoder_soft_check_file(const struct stat *st, unsigned euid, const char *path,
			    char *err, size_t err_cap)
{
	char scratch[8];
	if (!err || err_cap == 0) {
		err = scratch;
		err_cap = sizeof scratch;
	}
	err[0] = '\0';
	if (!path)
		path = "the plugin";
	if (!st) {
		snprintf(err, err_cap, "%s: no file information", path);
		return -1;
	}
	if (!S_ISREG(st->st_mode)) {
		snprintf(err, err_cap, "%s is not a regular file", path);
		return -1;
	}
	if (st->st_mode & (S_IWGRP | S_IWOTH)) {
		snprintf(err, err_cap, "%s is writable by group or others", path);
		return -1;
	}
	if (st->st_uid != 0 && (unsigned)st->st_uid != euid) {
		snprintf(err, err_cap, "%s is owned by uid %u, not by root or the daemon user",
			 path, (unsigned)st->st_uid);
		return -1;
	}
	return 0;
}

int vocoder_soft_check_dir(const struct stat *st, unsigned euid, const char *path,
			   char *err, size_t err_cap)
{
	char scratch[8];
	if (!err || err_cap == 0) {
		err = scratch;
		err_cap = sizeof scratch;
	}
	err[0] = '\0';
	if (!path)
		path = "a parent directory";
	if (!st || !S_ISDIR(st->st_mode)) {
		snprintf(err, err_cap, "%s is not a directory", path);
		return -1;
	}
	if (st->st_uid != 0 && (unsigned)st->st_uid != euid) {
		snprintf(err, err_cap, "directory %s is owned by uid %u, not by root or the daemon user",
			 path, (unsigned)st->st_uid);
		return -1;
	}
	/* Others may write here only if the sticky bit keeps them from replacing
	 * entries that are not theirs (as in /tmp). */
	if ((st->st_mode & (S_IWGRP | S_IWOTH)) && !(st->st_mode & S_ISVTX)) {
		snprintf(err, err_cap, "directory %s is writable by group or others", path);
		return -1;
	}
	return 0;
}

#if SMARTSPOT_VOCODER_PLUGIN
/* Every directory from the file's own up to "/" must pass the directory rule,
 * so that nobody but root or the daemon's user can put another file in its
 * place. `real` is a resolved absolute path (no symlinks, no ".."). */
static int check_ancestors(const char *real, unsigned euid, char *err, size_t err_cap)
{
	char dir[PATH_MAX];
	snprintf(dir, sizeof dir, "%s", real);
	for (;;) {
		char *slash = strrchr(dir, '/');
		if (!slash)
			return 0;
		if (slash == dir)
			dir[1] = '\0';          /* the root directory itself */
		else
			*slash = '\0';
		struct stat st;
		if (stat(dir, &st) != 0) {
			snprintf(err, err_cap, "cannot stat %s: %s", dir, strerror(errno));
			return -1;
		}
		if (vocoder_soft_check_dir(&st, euid, dir, err, err_cap) != 0)
			return -1;
		if (dir[1] == '\0')
			return 0;
	}
}
#endif

vocoder_soft_t *vocoder_soft_load(const char *path, char *err, size_t err_cap)
{
	char scratch[8];
	if (!err || err_cap == 0) {
		err = scratch;
		err_cap = sizeof scratch;
	}
	err[0] = '\0';
#if SMARTSPOT_VOCODER_PLUGIN
	if (!path || path[0] != '/') {
		snprintf(err, err_cap, "the plugin path must be absolute");
		return NULL;
	}
	/* The file is code we are about to run. Resolve the name to the real
	 * file, then require that only root or the daemon's own user can change
	 * that file or put another in its place (the file, and every directory
	 * above it). What is loaded is the resolved path. */
	char real[PATH_MAX];
	if (!realpath(path, real)) {
		snprintf(err, err_cap, "cannot resolve %s: %s", path, strerror(errno));
		return NULL;
	}
	struct stat st;
	if (stat(real, &st) != 0) {
		snprintf(err, err_cap, "cannot stat %s: %s", real, strerror(errno));
		return NULL;
	}
	const unsigned euid = (unsigned)geteuid();
	if (vocoder_soft_check_file(&st, euid, real, err, err_cap) != 0 ||
	    check_ancestors(real, euid, err, err_cap) != 0)
		return NULL;

	void *dl = dlopen(real, RTLD_NOW | RTLD_LOCAL);
	if (!dl) {
		const char *e = dlerror();
		snprintf(err, err_cap, "%s did not load (%s)", real, e ? e : "dlopen failed");
		return NULL;
	}
	smartspot_vocoder_plugin_fn fn = NULL;
	*(void **)(&fn) = dlsym(dl, SMARTSPOT_VOCODER_SYMBOL);
	if (!fn) {
		snprintf(err, err_cap, "%s does not export %s (not a SmartSPOT vocoder plugin)",
			 real, SMARTSPOT_VOCODER_SYMBOL);
		dlclose(dl);
		return NULL;
	}
	vocoder_soft_t *s = vocoder_soft_adopt(fn(), dl, err, err_cap);
	if (!s)
		dlclose(dl);
	return s;
#else
	(void)path;
	snprintf(err, err_cap, "software vocoder plugins are not compiled into this build "
		 "(rebuild with VOCODER_PLUGIN=1)");
	return NULL;
#endif
}

void vocoder_soft_free(vocoder_soft_t *s)
{
	if (!s)
		return;
#if SMARTSPOT_VOCODER_PLUGIN
	if (s->dl)
		dlclose(s->dl);
#endif
	free(s);
}
