/* vocoder.c — routing between the hardware AMBE stick and an optional software
 * vocoder (see vocoder.h, docs/VOCODER.md). */
#include "vocoder.h"
#include "vocoder_soft.h"
#include "ambe_fec.h"

#include "../bm/ambe_shared.h"
#include "../log.h"
#include "../util.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define REFUSE_LOG_MS 10000 /* how often a turned-away direction is reported */
#define N_BACKENDS    3     /* VOC_NONE, VOC_HARDWARE, VOC_SOFTWARE */

struct vocoder {
	vocoder_config_t cfg;

	pthread_mutex_t          lock;      /* attaching backends, changing routes   */
	_Atomic(ambe_shared_t *) hw;        /* the stick; set once, cleared at free  */
	char                     hw_label[240];
	vocoder_soft_t          *sw;        /* set once (under lock), freed at free  */
	pthread_mutex_t          sw_call;   /* one call at a time into a plugin that
					     * does not declare itself thread-safe  */

	_Atomic int route[VOCODER_CODECS][VOCODER_DIRS]; /* vocoder_backend_t        */
	_Atomic int fails[VOCODER_CODECS][VOCODER_DIRS]; /* consecutive failures     */
	bool        dead[N_BACKENDS][VOCODER_CODECS][VOCODER_DIRS]; /* given up on (lock) */
	_Atomic int n_streams;
	_Atomic int hinted;                 /* the "where the plugin belongs" hint was logged */
};

struct vocoder_stream {
	vocoder_t       *v;
	vocoder_codec_t  codec;
	char             user[24];
	void            *sw_ctx;                    /* plugin context, opened on first use */
	_Atomic uint64_t refused_at[VOCODER_DIRS];  /* last "turned away" log (mono ms)    */
};

static ambe_mode_t mode_of(vocoder_codec_t c)
{
	return c == VOCODER_DSTAR ? AMBE_MODE_DSTAR : AMBE_MODE_DMR;
}

static bool valid_codec(int c) { return c >= 0 && c < VOCODER_CODECS; }
static bool valid_dir(int d)   { return d == VOCODER_DECODE || d == VOCODER_ENCODE; }

const char *vocoder_codec_name(vocoder_codec_t c)
{
	switch (c) {
	case VOCODER_AMBE2: return "AMBE+2 3600x2450";
	case VOCODER_DSTAR: return "AMBE 3600x2400";
	}
	return "?";
}

static const char *codec_users(vocoder_codec_t c)
{
	return c == VOCODER_DSTAR ? "D-STAR" : "DMR, Fusion";
}

/* Can backend `b` do codec c in direction d at all (whether or not we have
 * given up on it)? */
static bool capable(const vocoder_t *v, vocoder_backend_t b, int c, int d)
{
	if (b == VOC_HARDWARE)
		return atomic_load(&((vocoder_t *)v)->hw) != NULL;
	if (b == VOC_SOFTWARE)
		return v->sw && (v->sw->caps[c] &
				 (d == VOCODER_ENCODE ? SSV_CAP_ENCODE : SSV_CAP_DECODE));
	return false;
}

/* Lock held. Point every route at the first willing backend in preference order. */
static void recompute(vocoder_t *v)
{
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++) {
			vocoder_backend_t r = VOC_NONE;
			for (int i = 0; i < VOC_PREF_MAX; i++) {
				vocoder_backend_t b = v->cfg.prefer[i];
				if (b != VOC_NONE && capable(v, b, c, d) && !v->dead[b][c][d]) {
					r = b;
					break;
				}
			}
			atomic_store(&v->route[c][d], (int)r);
		}
}

static bool prefers(const vocoder_t *v, vocoder_backend_t b)
{
	for (int i = 0; i < VOC_PREF_MAX; i++)
		if (v->cfg.prefer[i] == b)
			return true;
	return false;
}

vocoder_t *vocoder_new(const vocoder_config_t *cfg)
{
	vocoder_t *v = calloc(1, sizeof *v);
	if (!v)
		return NULL;
	if (cfg)
		v->cfg = *cfg;
	if (!prefers(v, VOC_HARDWARE) && !prefers(v, VOC_SOFTWARE)) {
		/* Nothing sensible configured: the default, which is software.
		 * Hardware is never chosen on the operator's behalf. */
		v->cfg.prefer[0] = VOC_SOFTWARE;
		v->cfg.prefer[1] = VOC_NONE;
		if (!v->cfg.plugin[0])
			snprintf(v->cfg.plugin, sizeof v->cfg.plugin, "%s",
				 SMARTSPOT_VOCODER_DEFAULT_PLUGIN);
	}
	pthread_mutex_init(&v->lock, NULL);
	pthread_mutex_init(&v->sw_call, NULL);
	atomic_init(&v->hw, NULL);
	atomic_init(&v->n_streams, 0);
	atomic_init(&v->hinted, 0);

	if (prefers(v, VOC_SOFTWARE)) {
		if (!v->cfg.plugin[0]) {
			log_warn("vocoder: backend 'software' is configured but [vocoder] plugin "
				 "is empty — no software vocoder");
		} else {
			char err[320];
			v->sw = vocoder_soft_load(v->cfg.plugin, err, sizeof err);
			if (!v->sw)
				log_warn("vocoder: software plugin %s not usable: %s",
					 v->cfg.plugin, err);
		}
		if (!prefers(v, VOC_HARDWARE))
			log_info("vocoder: software only — no DV stick is looked for or opened%s",
				 v->sw ? "" : " (and none will be used in its place)");
	}

	pthread_mutex_lock(&v->lock);
	recompute(v);
	pthread_mutex_unlock(&v->lock);
	return v;
}

void vocoder_free(vocoder_t *v)
{
	if (!v)
		return;
	int open = atomic_load(&v->n_streams);
	if (open != 0)
		log_warn("vocoder: closing with %d stream(s) still open", open);
	ambe_shared_t *hw = atomic_exchange(&v->hw, NULL);
	if (hw)
		ambe_shared_close(hw);
	vocoder_soft_free(v->sw);
	pthread_mutex_destroy(&v->lock);
	pthread_mutex_destroy(&v->sw_call);
	free(v);
}

/* ---- hardware ------------------------------------------------------------ */

bool vocoder_wants_hardware(const vocoder_t *v)
{
	return v && prefers(v, VOC_HARDWARE);
}

bool vocoder_has_hardware(const vocoder_t *v)
{
	return v && atomic_load(&((vocoder_t *)v)->hw) != NULL;
}

int vocoder_attach_hardware(vocoder_t *v, const char *device, int baud,
			    int dstar_ns, const char *ident)
{
	if (!v || !device || !device[0])
		return -1;
	pthread_mutex_lock(&v->lock);
	if (atomic_load(&v->hw)) {              /* one stick; it is already ours */
		pthread_mutex_unlock(&v->lock);
		return 0;
	}
	ambe_shared_t *h = ambe_shared_open(device, baud > 0 ? baud : 460800, dstar_ns);
	if (!h) {
		pthread_mutex_unlock(&v->lock);
		return -1;
	}
	snprintf(v->hw_label, sizeof v->hw_label, "hardware:DVSI %s on %s",
		 (ident && ident[0]) ? ident : "AMBE-3000", device);
	atomic_store(&v->hw, h);
	recompute(v);
	pthread_mutex_unlock(&v->lock);
	log_info("vocoder: %s attached", v->hw_label);
	return 0;
}

int vocoder_autoattach(vocoder_t *v, const char *who, vocoder_find_fn find,
		       char *device, size_t device_cap, int baud, int dstar_ns,
		       const char *state_path)
{
	if (!v || !device || device_cap == 0)
		return -1;
	if (!vocoder_wants_hardware(v)) {       /* software only: probe nothing */
		/* A config from the stick days may still pin a device. Say that
		 * it is not used rather than leave the operator guessing. */
		if (device[0] && strcasecmp(device, "auto"))
			log_info("%s: ambe_device = %s is not used — the vocoder is software; "
				 "it is read only with [vocoder] backend = hardware",
				 who ? who : "vocoder", device);
		return 1;
	}
	if (vocoder_has_hardware(v))
		return 0;
	if (!find)
		return -1;
	if (!who)
		who = "vocoder";

	/* "" or "auto" => scan, starting from the path remembered from the last
	 * boot if there is one; an explicit path is the first thing tried. */
	char hint[200] = "";
	bool is_auto = (device[0] == '\0' || !strcasecmp(device, "auto"));
	if (!is_auto) {
		snprintf(hint, sizeof hint, "%s", device);
	} else if (state_path && state_path[0]) {
		FILE *sf = fopen(state_path, "r");
		if (sf) {
			if (fgets(hint, sizeof hint, sf))
				hint[strcspn(hint, "\r\n")] = '\0';
			else
				hint[0] = '\0';
			fclose(sf);
		}
	}

	char found[200] = "", id[96] = "";
	if (find(hint, baud, found, sizeof found, id, sizeof id) != 0 || !found[0])
		return -1;
	log_info("%s: AMBE vocoder present (%s) on %s", who, id[0] ? id : "ok", found);
	snprintf(device, device_cap, "%s", found);
	if (state_path && state_path[0] && strcmp(found, hint) != 0) {
		FILE *sf = fopen(state_path, "w");      /* remember for next boot */
		if (sf) {
			fprintf(sf, "%s\n", found);
			fclose(sf);
		}
	}
	if (vocoder_attach_hardware(v, found, baud, dstar_ns, id) != 0) {
		log_warn("%s: AMBE open failed on %s", who, found);
		return -1;
	}
	return 0;
}

/* ---- software ------------------------------------------------------------ */

int vocoder_attach_software(vocoder_t *v, const smartspot_vocoder_plugin_t *p)
{
	if (!v)
		return -1;
	char err[320];
	vocoder_soft_t *s = vocoder_soft_adopt(p, NULL, err, sizeof err);
	if (!s) {
		log_warn("vocoder: software vocoder rejected: %s", err);
		return -1;
	}
	pthread_mutex_lock(&v->lock);
	if (v->sw) {                            /* one software backend at a time */
		pthread_mutex_unlock(&v->lock);
		vocoder_soft_free(s);
		return -1;
	}
	v->sw = s;
	recompute(v);
	pthread_mutex_unlock(&v->lock);
	return 0;
}

/* ---- what is available --------------------------------------------------- */

vocoder_backend_t vocoder_route(const vocoder_t *v, vocoder_codec_t c, vocoder_dir_t d)
{
	if (!v || !valid_codec(c) || !valid_dir(d))
		return VOC_NONE;
	return (vocoder_backend_t)atomic_load(&((vocoder_t *)v)->route[c][d]);
}

bool vocoder_can(const vocoder_t *v, vocoder_codec_t c, vocoder_dir_t d)
{
	return vocoder_route(v, c, d) != VOC_NONE;
}

bool vocoder_usable(const vocoder_t *v, vocoder_codec_t c)
{
	return vocoder_can(v, c, VOCODER_DECODE) || vocoder_can(v, c, VOCODER_ENCODE);
}

const char *vocoder_backend_label(const vocoder_t *v, vocoder_backend_t b)
{
	if (v && b == VOC_HARDWARE)
		return vocoder_has_hardware(v) ? v->hw_label : "hardware:(no stick)";
	if (v && b == VOC_SOFTWARE)
		return v->sw ? v->sw->label : "software:(none loaded)";
	return "none";
}

void vocoder_describe(const vocoder_t *v, vocoder_codec_t c, char *out, size_t cap)
{
	if (!out || cap == 0)
		return;
	snprintf(out, cap, "decode=%s encode=%s",
		 vocoder_backend_label(v, vocoder_route(v, c, VOCODER_DECODE)),
		 vocoder_backend_label(v, vocoder_route(v, c, VOCODER_ENCODE)));
}

void vocoder_log_routes(const vocoder_t *v)
{
	if (!v)
		return;
	for (int c = 0; c < VOCODER_CODECS; c++) {
		char d[600];
		vocoder_describe(v, (vocoder_codec_t)c, d, sizeof d);
		log_info("vocoder: %s (%s): %s", vocoder_codec_name((vocoder_codec_t)c),
			 codec_users((vocoder_codec_t)c), d);
	}
}

int vocoder_selfcheck(const vocoder_config_t *cfg)
{
	vocoder_t *v = vocoder_new(cfg);
	if (!v) {
		log_error("vocoder check: out of memory");
		return 1;
	}
	const bool hw = prefers(v, VOC_HARDWARE), sw = prefers(v, VOC_SOFTWARE);
	log_info("vocoder check: backend order = %s%s%s; plugin = %s",
		 v->cfg.prefer[0] == VOC_SOFTWARE ? "software" : "hardware",
		 v->cfg.prefer[1] != VOC_NONE ? ", " : "",
		 v->cfg.prefer[1] == VOC_SOFTWARE ? "software" :
		 v->cfg.prefer[1] == VOC_HARDWARE ? "hardware" : "",
		 sw ? (v->cfg.plugin[0] ? v->cfg.plugin : "(none)") : "(not used)");
	if (hw)
		log_info("vocoder check: hardware is configured; this check does not probe "
			 "or open a DV stick");
	int missing = 0;
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++) {
			bool ok = vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d) == VOC_SOFTWARE;
			if (!ok)
				missing++;
			log_info("vocoder check: %-16s %-6s (%s): %s",
				 vocoder_codec_name((vocoder_codec_t)c),
				 d == VOCODER_ENCODE ? "encode" : "decode",
				 codec_users((vocoder_codec_t)c),
				 ok ? vocoder_backend_label(v, VOC_SOFTWARE)
				    : (hw ? "not served by software (hardware not probed)"
					  : "NOT AVAILABLE"));
		}
	int rc;
	if (!sw) {
		log_warn("vocoder check: hardware only — nothing was tested");
		rc = 3;
	} else if (missing == 0) {
		log_info("vocoder check: OK — DMR, Fusion and D-STAR can receive and transmit "
			 "with no DV stick");
		rc = 0;
	} else {
		log_error("vocoder check: FAILED — %d of 4 routes have no software vocoder; "
			  "the digital modes that need them stay disabled (analog is not affected)",
			  missing);
		rc = 1;
	}
	vocoder_free(v);
	return rc;
}

bool vocoder_backend_ready(const vocoder_t *v, vocoder_codec_t c,
			   const char *tag, const char *what)
{
	if (!tag)  tag = "vocoder";
	if (!what) what = "this network";
	if (!v || !valid_codec(c)) {
		log_warn("%s: no vocoder — %s disabled", tag, what);
		return false;
	}
	char d[600];
	vocoder_describe(v, c, d, sizeof d);
	if (!vocoder_usable(v, c)) {
		if (v->cfg.prefer[0] == VOC_HARDWARE && v->cfg.prefer[1] == VOC_NONE)
			log_warn("%s: no AMBE stick detected — %s disabled", tag, what);
		else if (!prefers(v, VOC_HARDWARE)) {
			log_warn("%s: no usable %s vocoder (%s) — %s disabled; analog modes are "
				 "not affected", tag, vocoder_codec_name(c), d, what);
			/* what to do about it, once per start */
			if (!atomic_exchange(&((vocoder_t *)v)->hinted, 1)) {
				log_warn("vocoder: the software vocoder plugin is expected at %s — "
					 "run `smartspotd -V` to see why it was not accepted",
					 v->cfg.plugin[0] ? v->cfg.plugin : "the path in [vocoder] plugin");
				log_warn("vocoder: no DV stick was looked for; one is used only "
					 "with [vocoder] backend = hardware");
			}
		} else
			log_warn("%s: no usable %s vocoder (%s) — %s disabled",
				 tag, vocoder_codec_name(c), d, what);
		return false;
	}
	if (!vocoder_can(v, c, VOCODER_ENCODE))
		log_warn("%s: vocoder is RECEIVE-ONLY (%s) — transmitting to %s will be refused",
			 tag, d, what);
	else if (!vocoder_can(v, c, VOCODER_DECODE))
		log_warn("%s: vocoder is TRANSMIT-ONLY (%s) — audio received from %s will be dropped",
			 tag, d, what);
	else
		log_info("%s: vocoder %s", tag, d);
	return true;
}

/* ---- failover ------------------------------------------------------------ */

/* Record how a call on route (c,d), served by backend b, went. After
 * VOCODER_FAIL_LIMIT failures in a row the route moves to the next backend in
 * the preference order that can do the job. With nothing to move to, a failing
 * software vocoder is switched off (so callers refuse instead of pretending);
 * failing hardware is left in place, as it always was, in case it recovers. */
static void note(vocoder_t *v, int c, int d, vocoder_backend_t b, bool ok)
{
	if (ok) {
		if (atomic_load(&v->fails[c][d]) != 0)
			atomic_store(&v->fails[c][d], 0);
		return;
	}
	if (atomic_fetch_add(&v->fails[c][d], 1) + 1 < VOCODER_FAIL_LIMIT)
		return;

	pthread_mutex_lock(&v->lock);
	if (atomic_load(&v->route[c][d]) == (int)b &&
	    atomic_load(&v->fails[c][d]) >= VOCODER_FAIL_LIMIT) {
		const char *dn = d == VOCODER_ENCODE ? "encode" : "decode";
		const char *cn = vocoder_codec_name((vocoder_codec_t)c);
		vocoder_backend_t alt = VOC_NONE;
		for (int i = 0; i < VOC_PREF_MAX; i++) {
			vocoder_backend_t x = v->cfg.prefer[i];
			if (x != VOC_NONE && x != b && capable(v, x, c, d) && !v->dead[x][c][d]) {
				alt = x;
				break;
			}
		}
		if (alt != VOC_NONE) {
			v->dead[b][c][d] = true;
			recompute(v);
			log_warn("vocoder: %s %s: %s failed %d frames in a row — now using %s",
				 cn, dn, vocoder_backend_label(v, b), VOCODER_FAIL_LIMIT,
				 vocoder_backend_label(v, alt));
		} else if (b == VOC_SOFTWARE) {
			v->dead[b][c][d] = true;
			recompute(v);
			log_error("vocoder: %s %s: %s failed %d frames in a row and nothing else "
				  "can do it — disabled until restart", cn, dn,
				  vocoder_backend_label(v, b), VOCODER_FAIL_LIMIT);
		} else {
			log_warn("vocoder: %s %s: %s failed %d frames in a row (no other backend "
				 "configured; still trying)", cn, dn,
				 vocoder_backend_label(v, b), VOCODER_FAIL_LIMIT);
		}
		atomic_store(&v->fails[c][d], 0);
	}
	pthread_mutex_unlock(&v->lock);
}

/* ---- streams ------------------------------------------------------------- */

vocoder_stream_t *vocoder_stream_open(vocoder_t *v, vocoder_codec_t c, const char *user)
{
	if (!v || !valid_codec(c))
		return NULL;
	vocoder_stream_t *s = calloc(1, sizeof *s);
	if (!s)
		return NULL;
	s->v = v;
	s->codec = c;
	snprintf(s->user, sizeof s->user, "%s", (user && user[0]) ? user : "stream");
	atomic_init(&s->refused_at[0], 0);
	atomic_init(&s->refused_at[1], 0);
	atomic_fetch_add(&v->n_streams, 1);
	return s;
}

void vocoder_stream_close(vocoder_stream_t *s)
{
	if (!s)
		return;
	vocoder_t *v = s->v;
	if (s->sw_ctx && v->sw) {
		bool ser = !v->sw->threadsafe;
		if (ser) pthread_mutex_lock(&v->sw_call);
		v->sw->p->close(s->sw_ctx);
		if (ser) pthread_mutex_unlock(&v->sw_call);
	}
	atomic_fetch_sub(&v->n_streams, 1);
	free(s);
}

bool vocoder_stream_can(const vocoder_stream_t *s, vocoder_dir_t d)
{
	return s && vocoder_can(s->v, s->codec, d);
}

void vocoder_stream_refused(vocoder_stream_t *s, vocoder_dir_t d)
{
	if (!s || !valid_dir(d))
		return;
	uint64_t now = mono_ms();
	if (now == 0)
		now = 1;
	uint64_t last = atomic_load(&s->refused_at[d]);
	if (last != 0 && now - last < REFUSE_LOG_MS)
		return;
	if (!atomic_compare_exchange_strong(&s->refused_at[d], &last, now))
		return;                         /* another thread just reported it */
	char desc[600];
	vocoder_describe(s->v, s->codec, desc, sizeof desc);
	if (d == VOCODER_ENCODE)
		log_warn("%s: transmit audio refused — no %s encoder (%s)",
			 s->user, vocoder_codec_name(s->codec), desc);
	else
		log_warn("%s: received audio dropped — no %s decoder (%s)",
			 s->user, vocoder_codec_name(s->codec), desc);
}

/* Run one call into the software plugin for this stream. dir selects encode
 * (pcm -> frame) or decode (frame -> pcm). Returns the plugin's result, or -1
 * if no context could be opened. */
static int soft_call(vocoder_stream_t *s, vocoder_dir_t dir,
		     const int16_t *pcm_in, uint8_t *frame_out,
		     const uint8_t *frame_in, int16_t *pcm_out)
{
	vocoder_t *v = s->v;
	const smartspot_vocoder_plugin_t *p = v->sw->p;
	bool ser = !v->sw->threadsafe;
	int r;

	if (ser) pthread_mutex_lock(&v->sw_call);
	if (!s->sw_ctx)
		s->sw_ctx = p->open((int)s->codec);
	if (!s->sw_ctx)
		r = -1;
	else if (dir == VOCODER_ENCODE)
		r = p->encode(s->sw_ctx, pcm_in, frame_out);
	else
		r = p->decode(s->sw_ctx, frame_in, pcm_out);
	if (ser) pthread_mutex_unlock(&v->sw_call);
	return r;
}

int vocoder_encode(vocoder_stream_t *s, const int16_t *pcm, uint8_t *out, size_t out_cap)
{
	if (!s || !pcm || !out || out_cap < VOCODER_FRAME_BYTES)
		return VOCODER_E_INVALID;
	vocoder_t *v = s->v;
	const int c = (int)s->codec;
	vocoder_backend_t b = (vocoder_backend_t)atomic_load(&v->route[c][VOCODER_ENCODE]);
	uint8_t fr[VOCODER_FRAME_BYTES];

	if (b == VOC_HARDWARE) {
		int r = ambe_shared_encode(atomic_load(&v->hw), mode_of(s->codec),
					   pcm, fr, sizeof fr);
		if (r == AMBE_SHARED_BUSY)
			return VOCODER_E_BUSY;
		if (r != VOCODER_FRAME_BYTES) {         /* an error, or a short frame */
			note(v, c, VOCODER_ENCODE, b, false);
			return r < 0 ? VOCODER_E_IO : VOCODER_E_INVALID;
		}
	} else if (b == VOC_SOFTWARE) {
		memset(fr, 0, sizeof fr);
		int r = soft_call(s, VOCODER_ENCODE, pcm, fr, NULL, NULL);
		if (r != VOCODER_FRAME_BYTES) {
			note(v, c, VOCODER_ENCODE, b, false);
			return VOCODER_E_IO;
		}
		/* Never put on the air what is not a frame of this codec. */
		if (ambe_fec_errors(c, fr) != 0) {
			note(v, c, VOCODER_ENCODE, b, false);
			return VOCODER_E_INVALID;
		}
	} else {
		vocoder_stream_refused(s, VOCODER_ENCODE);
		return VOCODER_E_UNSUPPORTED;
	}
	note(v, c, VOCODER_ENCODE, b, true);
	memcpy(out, fr, VOCODER_FRAME_BYTES);
	return VOCODER_FRAME_BYTES;
}

int vocoder_decode(vocoder_stream_t *s, const uint8_t *in, size_t in_len, int16_t *pcm)
{
	if (!s || !in || !pcm || in_len != VOCODER_FRAME_BYTES)
		return VOCODER_E_INVALID;
	vocoder_t *v = s->v;
	const int c = (int)s->codec;
	vocoder_backend_t b = (vocoder_backend_t)atomic_load(&v->route[c][VOCODER_DECODE]);
	int16_t tmp[VOCODER_PCM_SAMPLES];
	int n;

	if (b == VOC_HARDWARE) {
		n = ambe_shared_decode(atomic_load(&v->hw), mode_of(s->codec), in, in_len, tmp);
		if (n == AMBE_SHARED_BUSY)
			return VOCODER_E_BUSY;
		if (n <= 0 || n > VOCODER_PCM_SAMPLES) {
			note(v, c, VOCODER_DECODE, b, false);
			return VOCODER_E_IO;
		}
	} else if (b == VOC_SOFTWARE) {
		n = soft_call(s, VOCODER_DECODE, NULL, NULL, in, tmp);
		if (n != VOCODER_PCM_SAMPLES) {
			note(v, c, VOCODER_DECODE, b, false);
			return VOCODER_E_IO;
		}
	} else {
		vocoder_stream_refused(s, VOCODER_DECODE);
		return VOCODER_E_UNSUPPORTED;
	}
	note(v, c, VOCODER_DECODE, b, true);
	memcpy(pcm, tmp, (size_t)n * sizeof tmp[0]);
	return n;
}
