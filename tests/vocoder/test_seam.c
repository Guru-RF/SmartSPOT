/* test_seam.c — routing, opt-in, honesty and failure handling of the vocoder
 * seam (src/vocoder/vocoder.c), with software backends attached in-process.
 *
 * The software backend here is the toy fixture codec (toy_codec.h): it stands
 * in for "some software vocoder" so that the seam's own behaviour can be
 * tested. It says nothing about any real codec.
 */
#include "t.h"
#include "fake_stick.h"
#include "toy_codec.h"
#include "toy_plugin.h"

#include "../../src/vocoder/ambe_fec.h"
#include "../../src/vocoder/vocoder.h"

#include <pthread.h>
#include <unistd.h>

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE

static vocoder_t *mk(vocoder_backend_t a, vocoder_backend_t b)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = a;
	c.prefer[1] = b;
	return vocoder_new(&c);
}

/* Encode `frames` frames of a tone with the given period; returns the period
 * the last frame names (0 silence, -1 not a frame, -2 the call failed). */
static int enc_tone(vocoder_stream_t *s, vocoder_codec_t c, int period, int frames, int *tag)
{
	unsigned ph = 0;
	uint8_t fr[9];
	int r = 0;
	for (int i = 0; i < frames; i++) {
		int16_t pcm[160];
		toy_tone(pcm, 160, period, 6000, &ph);
		r = vocoder_encode(s, pcm, fr, sizeof fr);
		if (r != 9)
			return -2;
	}
	return toy_frame_lag(c, fr, tag);
}

/* Decode `frames` toy frames of the given period; returns the period of the
 * audio that came out (0 = silence, -2 = a call failed). */
static int dec_tone(vocoder_stream_t *s, vocoder_codec_t c, int period, int frames)
{
	int16_t out[8 * 160];
	uint8_t fr[9];
	toy_make_frame(c, period, 16, TOY_TAG_PEER, fr);
	for (int i = 0; i < frames; i++) {
		int n = vocoder_decode(s, fr, 9, out + (i % 8) * 160);
		if (n != 160)
			return -2;
	}
	if (toy_rms(out, 8 * 160) < 100.0)
		return 0;
	return toy_pcm_lag(out, 8 * 160, TOY_LAG_MIN, TOY_LAG_MAX);
}

/* ---- a stick finder that touches nothing real ----------------------------- */
static struct { int calls; char hint[200]; const char *answer; } finder;
static int fake_find(const char *hint, int baud, char *found, size_t found_cap,
		     char *id_out, size_t id_cap)
{
	(void)baud;
	finder.calls++;
	snprintf(finder.hint, sizeof finder.hint, "%s", hint ? hint : "(null)");
	if (!finder.answer)
		return -1;
	snprintf(found, found_cap, "%s", finder.answer);
	snprintf(id_out, id_cap, "FAKE3000 test-fixture");
	return 0;
}

/* -------------------------------------------------------------------------- */

static void no_backend(void)
{
	T_CASE("no backend: every route says so, nothing is coded");
	t_log_reset();
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	T_CHECK(v != NULL);
	T_CHECK(vocoder_wants_hardware(v));
	T_CHECK(!vocoder_has_hardware(v));
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++) {
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d), VOC_NONE);
			T_CHECK(!vocoder_can(v, (vocoder_codec_t)c, (vocoder_dir_t)d));
		}
	T_CHECK(!vocoder_usable(v, A2));
	T_CHECK(!vocoder_usable(v, DS));

	char d[300];
	vocoder_describe(v, A2, d, sizeof d);
	T_CHECK_MSG(!strcmp(d, "decode=none encode=none"), "got '%s'", d);

	/* the startup gate keeps the legacy wording for a hardware-only setup */
	T_CHECK(!vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count("brandmeister: no AMBE stick detected — BrandMeister disabled"), 1);
	T_CHECK(!vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	T_EQ(t_log_count("dstar: no AMBE stick detected — D-STAR disabled"), 1);

	vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
	T_CHECK(s != NULL);
	int16_t pcm[160] = { 0 };
	uint8_t fr[9];
	memset(fr, 0xEE, sizeof fr);
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
	for (int i = 0; i < 9; i++) T_EQ(fr[i], 0xEE);       /* no pretend frame */
	int16_t out[160];
	memset(out, 0x55, sizeof out);
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 9, out), VOCODER_E_UNSUPPORTED);
	T_EQ(out[0], 0x5555);                                 /* no pretend audio */
	T_CHECK(!vocoder_stream_can(s, ENC));
	T_CHECK(!vocoder_stream_can(s, DEC));

	/* being turned away is reported (the two calls above already did), but
	 * not once per frame */
	for (int i = 0; i < 200; i++) {
		vocoder_stream_refused(s, ENC);
		vocoder_stream_refused(s, DEC);
		vocoder_encode(s, pcm, fr, sizeof fr);
		vocoder_decode(s, AMBE2_SILENCE, 9, out);
	}
	T_EQ(t_log_count("t: transmit audio refused — no AMBE+2 3600x2450 encoder"), 1);
	T_EQ(t_log_count("t: received audio dropped — no AMBE+2 3600x2450 decoder"), 1);
	vocoder_stream_close(s);
	vocoder_free(v);
}

static void software_only(void)
{
	T_CASE("software only: all four routes, and no stick is looked for");
	t_log_reset();
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
	T_CHECK(!vocoder_wants_hardware(v));
	T_EQ(t_log_count("backend 'software' is configured but [vocoder] plugin is empty"), 1);
	T_CHECK(!vocoder_usable(v, A2));                      /* nothing loaded yet */
	T_CHECK(!vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count("brandmeister: no usable AMBE+2 3600x2450 vocoder (decode=none encode=none)"
			 " — BrandMeister disabled"), 1);

	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	T_EQ(t_log_count("passed its known-answer test"), 4);
	T_EQ(t_log_count("FAILED"), 0);
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d), VOC_SOFTWARE);

	/* the label names the software for what it is */
	char d[300];
	vocoder_describe(v, DS, d, sizeof d);
	T_CHECK_MSG(!strcmp(d, "decode=software:toy-pitch 0-test (test-fixture) "
			       "encode=software:toy-pitch 0-test (test-fixture)"), "got '%s'", d);
	T_CHECK(strstr(vocoder_backend_label(v, VOC_SOFTWARE), "hardware") == NULL);
	T_CHECK(strstr(vocoder_backend_label(v, VOC_SOFTWARE), "DVSI") == NULL);
	T_CHECK(vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_CHECK(vocoder_backend_ready(v, DS, "dstar", "D-STAR"));

	/* the stick finder is never run: nothing on the host is probed */
	char dev[64] = "auto";
	finder.calls = 0;
	finder.answer = "/dev/null";
	T_EQ(vocoder_autoattach(v, "brandmeister", fake_find, dev, sizeof dev, 460800, 0, NULL), 1);
	T_EQ(finder.calls, 0);
	T_CHECK(!strcmp(dev, "auto"));
	T_CHECK(!vocoder_has_hardware(v));

	/* audio goes through, in both directions, for both codecs */
	for (int c = 0; c < VOCODER_CODECS; c++) {
		vocoder_stream_t *s = vocoder_stream_open(v, (vocoder_codec_t)c, "t");
		int tag = -1;
		int lag = enc_tone(s, (vocoder_codec_t)c, 50, 6, &tag);
		T_CHECK_MSG(lag >= 49 && lag <= 51, "codec %d encoded period %d", c, lag);
		T_EQ(tag, TOY_TAG_PLUGIN);
		lag = dec_tone(s, (vocoder_codec_t)c, 64, 8);
		T_CHECK_MSG(lag >= 63 && lag <= 65, "codec %d decoded period %d", c, lag);
		/* silence in, the codec's silence out — a valid frame, not zeros */
		int16_t z[160] = { 0 };
		uint8_t fr[9];
		T_EQ(vocoder_encode(s, z, fr, sizeof fr), 9);
		T_EQ(ambe_fec_errors(c, fr), 0);
		T_EQ(toy_frame_lag(c, fr, NULL), 0);
		vocoder_stream_close(s);
	}
	T_EQ(atomic_load(&toy_stats.opens), atomic_load(&toy_stats.closes));
	vocoder_free(v);
}

static void partial_software(void)
{
	char d[300];
	int16_t pcm[160] = { 0 }, out[160];
	uint8_t fr[9];

	T_CASE("a decode-only vocoder receives and refuses to transmit");
	t_log_reset();
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_DECODE_ONLY)), 0);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_EQ(vocoder_route(v, DS, DEC), VOC_NONE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_NONE);
	vocoder_describe(v, A2, d, sizeof d);
	T_CHECK_MSG(!strcmp(d, "decode=software:toy-decode-only 0-test (test-fixture) encode=none"),
		    "got '%s'", d);
	T_CHECK(vocoder_backend_ready(v, A2, "fusion", "Fusion"));
	T_EQ(t_log_count_level(1, "fusion: vocoder is RECEIVE-ONLY"), 1);
	T_CHECK(!vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	T_EQ(t_log_count("dstar: no usable AMBE 3600x2400 vocoder"), 1);

	vocoder_stream_t *s = vocoder_stream_open(v, A2, "fusion");
	T_CHECK(vocoder_stream_can(s, DEC));
	T_CHECK(!vocoder_stream_can(s, ENC));
	T_EQ(dec_tone(s, A2, 40, 8), 40);
	memset(fr, 0xEE, sizeof fr);
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
	for (int i = 0; i < 9; i++) T_EQ(fr[i], 0xEE);
	T_EQ(atomic_load(&toy_stats.encodes), 0);             /* decode-only was never asked */
	vocoder_stream_close(s);
	vocoder_free(v);

	T_CASE("an encode-only vocoder transmits and drops what it cannot decode");
	t_log_reset();
	v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_ENCODE_ONLY)), 0);
	T_EQ(vocoder_route(v, A2, ENC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, DEC), VOC_NONE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_SOFTWARE);
	T_CHECK(vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	T_EQ(t_log_count_level(1, "dstar: vocoder is TRANSMIT-ONLY"), 1);
	s = vocoder_stream_open(v, DS, "dstar");
	memset(out, 0x55, sizeof out);
	T_EQ(vocoder_decode(s, AMBE_DSTAR_NULL, 9, out), VOCODER_E_UNSUPPORTED);
	T_EQ(out[0], 0x5555);
	T_CHECK(enc_tone(s, DS, 44, 5, NULL) > 0);
	vocoder_stream_close(s);
	vocoder_free(v);

	T_CASE("one codec only");
	v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_AMBE2_ONLY)), 0);
	T_CHECK(vocoder_usable(v, A2));
	T_CHECK(!vocoder_usable(v, DS));
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), -1);  /* one at a time */
	T_CHECK(!vocoder_usable(v, DS));
	vocoder_free(v);
}

static void preference_order(void)
{
	fake_stick_t *fs = fake_stick_new();
	T_CASE("preference order decides, route by route");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }

	/* hardware first: the stick does everything, software is the reserve */
	vocoder_t *v = mk(VOC_HARDWARE, VOC_SOFTWARE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	T_EQ(vocoder_route(v, A2, ENC), VOC_SOFTWARE);        /* no stick yet */
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d), VOC_HARDWARE);
	vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
	int tag = -1;
	T_CHECK(enc_tone(s, A2, 50, 5, &tag) > 0);
	T_EQ(tag, TOY_TAG_STICK);
	vocoder_stream_close(s);
	vocoder_free(v);
	fake_stick_free(fs);

	/* software first, but it only decodes AMBE+2: hardware fills every gap */
	fs = fake_stick_new();
	v = mk(VOC_SOFTWARE, VOC_HARDWARE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_DECODE_ONLY)), 0);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, ENC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, DS, DEC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_HARDWARE);
	char d[400];
	vocoder_describe(v, A2, d, sizeof d);
	T_CHECK_MSG(strstr(d, "decode=software:toy-decode-only") &&
		    strstr(d, "encode=hardware:DVSI FAKE3000 on /dev/pts/"), "got '%s'", d);
	s = vocoder_stream_open(v, A2, "t");
	tag = -1;
	T_CHECK(enc_tone(s, A2, 50, 5, &tag) > 0);
	T_EQ(tag, TOY_TAG_STICK);
	T_EQ(dec_tone(s, A2, 40, 8), 40);
	fake_stick_stats_t st;
	fake_stick_stats(fs, &st);
	T_EQ(st.dec[A2], 0);                                   /* decoding never reached the stick */
	T_EQ(st.enc[A2], 5);
	vocoder_stream_close(s);
	vocoder_free(v);
	fake_stick_free(fs);

	/* a software vocoder that the config does not list is never used */
	T_CASE("software that is not in the preference list is not used");
	v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int dd = 0; dd < VOCODER_DIRS; dd++)
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)dd), VOC_NONE);
	vocoder_free(v);
}

static void known_answer_gate(void)
{
	static const struct { toy_variant_t v; const char *why; } reject[] = {
		{ TOYV_NULL,         "returned no descriptor" },
		{ TOYV_BAD_ABI,      "plugin ABI is 99, this build speaks 1" },
		{ TOYV_BAD_SIZE,     "plugin descriptor is" },
		{ TOYV_HWNAME,       "a software plugin may not be named 'DVSI AMBE-3000'" },
		{ TOYV_NO_LICENSE,   "name/version/license/origin missing" },
		{ TOYV_CAPS_NOFN,    "advertises a direction it has no function for" },
		{ TOYV_CAPS_UNKNOWN, "advertises unknown capability bits" },
		{ TOYV_NO_CAPS,      "advertises no codec" },
		{ TOYV_MISLABEL,     "nothing plugin 'toy-mislabel' advertises passed" },
	};
	T_CASE("a vocoder that is not what it says is turned away");
	for (size_t i = 0; i < sizeof reject / sizeof reject[0]; i++) {
		t_log_reset();
		vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
		T_EQ(vocoder_attach_software(v, toy_plugin_get(reject[i].v)), -1);
		T_CHECK_MSG(t_log_count(reject[i].why) == 1, "variant %d: no '%s'", (int)reject[i].v,
			    reject[i].why);
		T_CHECK(!vocoder_usable(v, A2) && !vocoder_usable(v, DS));
		vocoder_free(v);
	}

	/* [codec][dir] routes that must survive, and the reason logged for the rest */
	static const struct {
		toy_variant_t v; int keep[2][2]; const char *why; int why_n;
	} part[] = {
		{ TOYV_ENC_BADFEC, { { 1, 0 }, { 1, 0 } }, "FEC bit errors (not a frame of this codec)", 2 },
		{ TOYV_ENC_SILENT, { { 1, 0 }, { 1, 0 } }, "a 200 Hz tone was encoded", 2 },
		{ TOYV_DEC_LOUD,   { { 0, 1 }, { 0, 1 } }, "frame decodes to audio at RMS", 2 },
		{ TOYV_DEC_SHORT,  { { 0, 1 }, { 0, 1 } }, "decode() returned 80, want 160", 2 },
		/* A decoder that plays one pitch whatever the frame says, and one that
		 * only ever makes silence, are caught for both codecs: each has a
		 * voiced test frame with a known pitch (AMBE+2 b0=40 -> 37 samples,
		 * D-STAR b0=100 -> 88 samples). */
		{ TOYV_DEC_FLAT,   { { 0, 1 }, { 0, 1 } }, "is not periodic at", 2 },
		{ TOYV_DEC_DEAF,   { { 0, 1 }, { 0, 1 } }, "decodes to RMS 0", 2 },
	};
	T_CASE("only what passes its known-answer test is used");
	for (size_t i = 0; i < sizeof part / sizeof part[0]; i++) {
		t_log_reset();
		vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
		T_EQ(vocoder_attach_software(v, toy_plugin_get(part[i].v)), 0);
		for (int c = 0; c < 2; c++)
			for (int d = 0; d < 2; d++)
				T_CHECK_MSG((vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d) == VOC_SOFTWARE)
					    == (part[i].keep[c][d] != 0),
					    "variant %d codec %d dir %d", (int)part[i].v, c, d);
		T_CHECK_MSG(t_log_count(part[i].why) == part[i].why_n, "variant %d: '%s' logged %d times",
			    (int)part[i].v, part[i].why, t_log_count(part[i].why));
		T_EQ(t_log_count("FAILED its known-answer test"), part[i].why_n);
		vocoder_free(v);
	}
}

static void failover(void)
{
	int16_t pcm[160];
	uint8_t fr[9];
	unsigned ph = 0;
	fake_stick_t *fs = fake_stick_new();
	T_CASE("a software vocoder that starts failing hands over to hardware");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	t_log_reset();
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_HARDWARE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
	int tag = -1;
	T_CHECK(enc_tone(s, A2, 50, 5, &tag) > 0);
	T_EQ(tag, TOY_TAG_PLUGIN);

	/* a run of failures shorter than the limit changes nothing */
	toy_tone(pcm, 160, 50, 6000, &ph);
	atomic_store(&toy_inject.fail_encode, 1);
	for (int i = 0; i < VOCODER_FAIL_LIMIT - 1; i++)
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, ENC), VOC_SOFTWARE);
	atomic_store(&toy_inject.fail_encode, 0);
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), 9);       /* one good frame resets the count */
	atomic_store(&toy_inject.fail_encode, 1);
	for (int i = 0; i < VOCODER_FAIL_LIMIT - 1; i++)
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, ENC), VOC_SOFTWARE);
	T_EQ(t_log_count("now using"), 0);

	/* the limit-th failure in a row moves this one route */
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, ENC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_SOFTWARE);
	T_EQ(t_log_count("AMBE+2 3600x2450 encode: software:toy-pitch 0-test (test-fixture) failed 25 "
			 "frames in a row — now using hardware:DVSI FAKE3000"), 1);
	tag = -1;
	T_CHECK(enc_tone(s, A2, 50, 5, &tag) > 0);
	T_EQ(tag, TOY_TAG_STICK);
	/* it does not flap back when the software recovers */
	atomic_store(&toy_inject.fail_encode, 0);
	T_CHECK(enc_tone(s, A2, 50, 5, &tag) > 0);
	T_EQ(tag, TOY_TAG_STICK);
	T_EQ(vocoder_route(v, A2, ENC), VOC_HARDWARE);

	/* the same for a vocoder that starts returning things that are not frames */
	vocoder_stream_t *sd = vocoder_stream_open(v, DS, "t2");
	atomic_store(&toy_inject.badfec_encode, 1);
	memset(fr, 0xEE, sizeof fr);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_encode(sd, pcm, fr, sizeof fr), VOCODER_E_INVALID);
	for (int i = 0; i < 9; i++) T_EQ(fr[i], 0xEE);       /* nothing of it reached the caller */
	T_EQ(vocoder_route(v, DS, ENC), VOC_HARDWARE);
	atomic_store(&toy_inject.badfec_encode, 0);

	/* and for decoding */
	atomic_store(&toy_inject.fail_decode, 1);
	int16_t out[160];
	uint8_t toyfr[9];
	toy_make_frame(A2, 40, 16, TOY_TAG_PEER, toyfr);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_decode(s, toyfr, 9, out), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, DEC), VOC_HARDWARE);
	T_EQ(vocoder_decode(s, toyfr, 9, out), 160);
	atomic_store(&toy_inject.fail_decode, 0);
	vocoder_stream_close(sd);
	vocoder_stream_close(s);
	vocoder_free(v);
	fake_stick_free(fs);

	T_CASE("with nothing to hand over to, a failing software vocoder is switched off");
	t_log_reset();
	toy_plugin_reset();
	v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	s = vocoder_stream_open(v, A2, "t");
	atomic_store(&toy_inject.fail_encode, 1);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_CHECK(!vocoder_stream_can(s, ENC));
	T_EQ(t_log_count_level(0, "failed 25 frames in a row and nothing else can do it — "
				  "disabled until restart"), 1);
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
	atomic_store(&toy_inject.fail_encode, 0);
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);  /* stays off */
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);        /* the other direction is untouched */
	T_EQ(dec_tone(s, A2, 40, 8), 40);
	vocoder_stream_close(s);

	/* a plugin that cannot open a context fails the same way */
	s = vocoder_stream_open(v, DS, "t");
	atomic_store(&toy_inject.fail_open, 1);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_decode(s, AMBE_DSTAR_NULL, 9, out), VOCODER_E_IO);
	T_EQ(vocoder_route(v, DS, DEC), VOC_NONE);
	atomic_store(&toy_inject.fail_open, 0);
	vocoder_stream_close(s);
	vocoder_free(v);
}

static void invalid_input(void)
{
	int16_t pcm[160] = { 0 }, out[160];
	uint8_t fr[16];
	T_CASE("bad arguments and damaged frames");
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	vocoder_stream_t *s = vocoder_stream_open(v, A2, NULL);
	toy_plugin_reset();

	T_EQ(vocoder_encode(NULL, pcm, fr, 9), VOCODER_E_INVALID);
	T_EQ(vocoder_encode(s, NULL, fr, 9), VOCODER_E_INVALID);
	T_EQ(vocoder_encode(s, pcm, NULL, 9), VOCODER_E_INVALID);
	T_EQ(vocoder_encode(s, pcm, fr, 8), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(NULL, AMBE2_SILENCE, 9, out), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, NULL, 9, out), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 9, NULL), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 0, out), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 8, out), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 7, out), VOCODER_E_INVALID);
	memset(fr, 0, sizeof fr);
	T_EQ(vocoder_decode(s, fr, 10, out), VOCODER_E_INVALID);
	T_EQ(vocoder_decode(s, fr, 16, out), VOCODER_E_INVALID);
	T_EQ(atomic_load(&toy_stats.encodes) + atomic_load(&toy_stats.decodes), 0); /* never reached it */
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);        /* and none of it counted as a fault */

	T_CHECK(vocoder_stream_open(v, (vocoder_codec_t)2, "x") == NULL);
	T_CHECK(vocoder_stream_open(v, (vocoder_codec_t)-1, "x") == NULL);
	T_CHECK(vocoder_stream_open(NULL, A2, "x") == NULL);
	T_EQ(vocoder_route(v, (vocoder_codec_t)5, DEC), VOC_NONE);
	T_EQ(vocoder_route(v, A2, (vocoder_dir_t)3), VOC_NONE);
	T_EQ(vocoder_route(NULL, A2, DEC), VOC_NONE);
	T_CHECK(!vocoder_can(NULL, A2, DEC));
	T_CHECK(!vocoder_stream_can(NULL, DEC));
	T_CHECK(!vocoder_wants_hardware(NULL) && !vocoder_has_hardware(NULL));
	T_EQ(vocoder_attach_hardware(NULL, "/dev/null", 460800, 0, ""), -1);
	T_EQ(vocoder_attach_hardware(v, "", 460800, 0, ""), -1);
	T_EQ(vocoder_attach_software(NULL, toy_plugin_get(TOYV_FULL)), -1);
	T_CHECK(!vocoder_backend_ready(NULL, A2, "x", "X"));
	vocoder_stream_refused(NULL, ENC);
	vocoder_stream_close(NULL);
	vocoder_free(NULL);
	vocoder_log_routes(NULL);

	/* frames that are damaged or belong to the other codec: still one frame
	 * of audio per call, quiet, and no fault recorded against the vocoder */
	uint32_t x = 99u;
	int loud = 0;
	for (int i = 0; i < 400; i++) {
		uint8_t g[9];
		for (int k = 0; k < 9; k++) { x = x * 1664525u + 1013904223u; g[k] = (uint8_t)(x >> 24); }
		if (i == 0) memset(g, 0x00, 9);
		if (i == 1) memset(g, 0xFF, 9);
		if (i == 2) memcpy(g, AMBE_DSTAR_NULL, 9);
		if (vocoder_decode(s, g, 9, out) != 160) loud = -1000;
		else if (toy_rms(out, 160) > 50.0) loud++;
	}
	T_EQ(loud, 0);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	vocoder_stream_close(s);
	vocoder_free(v);

	/* the default when the config names nothing sensible is software — the
	 * stick is never chosen on the operator's behalf (test_default.c) */
	vocoder_t *w = mk(VOC_NONE, VOC_NONE);
	T_CHECK(!vocoder_wants_hardware(w));
	vocoder_free(w);
	w = vocoder_new(NULL);
	T_CHECK(w != NULL && !vocoder_wants_hardware(w));
	vocoder_free(w);
}

/* ---- concurrency ---------------------------------------------------------- */

struct worker {
	vocoder_t *v;
	vocoder_codec_t codec;
	int period, iters;
	int bad_enc, bad_dec, calls;
};

static void *soft_worker(void *arg)
{
	struct worker *w = arg;
	vocoder_stream_t *s = vocoder_stream_open(w->v, w->codec, "thr");
	unsigned ph = 0;
	int16_t ring[4 * 160];
	uint8_t toyfr[9];
	toy_make_frame(w->codec, w->period, 16, TOY_TAG_PEER, toyfr);
	for (int i = 0; i < w->iters; i++) {
		int16_t pcm[160];
		uint8_t fr[9];
		toy_tone(pcm, 160, w->period, 6000, &ph);
		int r = vocoder_encode(s, pcm, fr, sizeof fr);
		int lag = r == 9 ? toy_frame_lag(w->codec, fr, NULL) : -9;
		if (i >= 2 && (lag < w->period - 1 || lag > w->period + 1))
			w->bad_enc++;
		/* this stream's decoder must run on from where it left off: four
		 * frames in a row repeat exactly at this stream's own period */
		if (vocoder_decode(s, toyfr, 9, ring + (i % 4) * 160) != 160)
			w->bad_dec++;
		else if (i % 4 == 3 && toy_nacf(ring, 4 * 160, w->period) < 0.98)
			w->bad_dec++;
		w->calls += 2;
	}
	vocoder_stream_close(s);
	return NULL;
}

static void concurrency(toy_variant_t variant, const char *what, int expect_serial)
{
	enum { NT = 8 };
	pthread_t th[NT];
	struct worker w[NT];
	T_CASE(what);
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(variant)), 0);
	toy_plugin_reset();
	atomic_store(&toy_inject.slow_us, 20);                /* make calls overlap */
	for (int i = 0; i < NT; i++) {
		w[i] = (struct worker){ .v = v, .codec = (i & 1) ? DS : A2,
					.period = 30 + 9 * i, .iters = 400 };
		pthread_create(&th[i], NULL, soft_worker, &w[i]);
	}
	int bad_enc = 0, bad_dec = 0, calls = 0;
	for (int i = 0; i < NT; i++) {
		pthread_join(th[i], NULL);
		bad_enc += w[i].bad_enc;
		bad_dec += w[i].bad_dec;
		calls += w[i].calls;
	}
	T_EQ(bad_enc, 0);
	T_EQ(bad_dec, 0);
	T_EQ(calls, NT * 400 * 2);
	T_EQ(atomic_load(&toy_stats.encodes) + atomic_load(&toy_stats.decodes), calls);
	T_EQ(atomic_load(&toy_stats.ctx_overlap), 0);         /* no context shared by two streams */
	T_EQ(atomic_load(&toy_stats.opens), NT);              /* one context per stream */
	T_EQ(atomic_load(&toy_stats.closes), NT);
	if (expect_serial)
		T_EQ(atomic_load(&toy_stats.max_inside), 1);  /* the host kept it to one call */
	else
		T_CHECK(atomic_load(&toy_stats.max_inside) >= 2); /* thread-safe: calls ran side by side */
	vocoder_free(v);
}

struct flipper { vocoder_stream_t *s; _Atomic int stop; int weird; };
static void *flip_worker(void *arg)
{
	struct flipper *f = arg;
	int16_t pcm[160], out[160];
	uint8_t fr[9], toyfr[9];
	unsigned ph = 0;
	toy_make_frame(A2, 40, 16, TOY_TAG_PEER, toyfr);
	while (!atomic_load(&f->stop)) {
		toy_tone(pcm, 160, 50, 6000, &ph);
		int r = vocoder_encode(f->s, pcm, fr, sizeof fr);
		if (r != 9 && r != VOCODER_E_IO && r != VOCODER_E_UNSUPPORTED) f->weird++;
		r = vocoder_decode(f->s, toyfr, 9, out);
		if (r != 160 && r != VOCODER_E_IO && r != VOCODER_E_UNSUPPORTED) f->weird++;
	}
	return NULL;
}

static void failover_under_load(void)
{
	enum { NT = 4 };
	pthread_t th[NT];
	struct flipper f[NT];
	T_CASE("routes change under load without anything odd coming back");
	toy_plugin_reset();
	vocoder_t *v = mk(VOC_SOFTWARE, VOC_NONE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	for (int i = 0; i < NT; i++) {
		f[i].s = vocoder_stream_open(v, A2, "flip");
		atomic_init(&f[i].stop, 0);
		f[i].weird = 0;
		pthread_create(&th[i], NULL, flip_worker, &f[i]);
	}
	t_msleep(30);
	atomic_store(&toy_inject.fail_encode, 1);
	T_WAIT(vocoder_route(v, A2, ENC) == VOC_NONE, 3000);
	atomic_store(&toy_inject.fail_decode, 1);
	T_WAIT(vocoder_route(v, A2, DEC) == VOC_NONE, 3000);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_EQ(vocoder_route(v, A2, DEC), VOC_NONE);
	int weird = 0;
	for (int i = 0; i < NT; i++) {
		atomic_store(&f[i].stop, 1);
		pthread_join(th[i], NULL);
		weird += f[i].weird;
		vocoder_stream_close(f[i].s);
	}
	T_EQ(weird, 0);
	T_EQ(atomic_load(&toy_stats.ctx_overlap), 0);
	vocoder_free(v);
}

/* ---- finding the stick at startup (no real device is ever opened) --------- */

static void autoattach(void)
{
	char state[512], dev[200];
	const char *tmp = getenv("T_TMPDIR");
	snprintf(state, sizeof state, "%s/t_seam_ambe_device_%d", tmp ? tmp : ".", (int)getpid());
	unlink(state);

	fake_stick_t *fs = fake_stick_new();
	T_CASE("startup: find the stick, remember where it was");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	const char *path = fake_stick_path(fs);

	/* auto, nothing remembered: scan with an empty hint, then remember */
	t_log_reset();
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	snprintf(dev, sizeof dev, "auto");
	finder.calls = 0; finder.answer = path;
	T_EQ(vocoder_autoattach(v, "brandmeister", fake_find, dev, sizeof dev, 460800, 0, state), 0);
	T_EQ(finder.calls, 1);
	T_CHECK(!strcmp(finder.hint, ""));
	T_CHECK(!strcmp(dev, path));
	T_CHECK(vocoder_has_hardware(v));
	T_EQ(t_log_count("brandmeister: AMBE vocoder present (FAKE3000 test-fixture) on /dev/pts/"), 1);
	T_CHECK(strstr(vocoder_backend_label(v, VOC_HARDWARE), "hardware:DVSI FAKE3000 test-fixture on "));
	{
		char line[300] = "";
		FILE *f = fopen(state, "r");
		T_CHECK(f != NULL);
		if (f) { if (!fgets(line, sizeof line, f)) line[0] = 0; fclose(f); }
		line[strcspn(line, "\n")] = 0;
		T_CHECK(!strcmp(line, path));
	}
	/* a second backend asking finds it attached and probes nothing */
	snprintf(dev, sizeof dev, "auto");
	T_EQ(vocoder_autoattach(v, "dstar", fake_find, dev, sizeof dev, 460800, 0, NULL), 0);
	T_EQ(finder.calls, 1);
	T_CHECK(vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	vocoder_free(v);
	fake_stick_free(fs);

	/* auto, with a remembered path: that path is the first thing tried */
	fs = fake_stick_new();
	path = fake_stick_path(fs);
	{
		FILE *f = fopen(state, "w");
		if (f) { fprintf(f, "/dev/remembered-from-last-boot\n"); fclose(f); }
	}
	v = mk(VOC_HARDWARE, VOC_SOFTWARE);
	dev[0] = '\0';
	finder.calls = 0; finder.answer = path;
	T_EQ(vocoder_autoattach(v, "brandmeister", fake_find, dev, sizeof dev, 460800, 0, state), 0);
	T_CHECK(!strcmp(finder.hint, "/dev/remembered-from-last-boot"));
	T_CHECK(!strcmp(dev, path));
	vocoder_free(v);
	fake_stick_free(fs);

	/* an explicit device is the hint, and no state file is involved */
	fs = fake_stick_new();
	path = fake_stick_path(fs);
	unlink(state);
	v = mk(VOC_HARDWARE, VOC_NONE);
	snprintf(dev, sizeof dev, "%s", path);
	finder.calls = 0; finder.answer = path;
	T_EQ(vocoder_autoattach(v, "fusion", fake_find, dev, sizeof dev, 460800, 0, state), 0);
	T_CHECK(!strcmp(finder.hint, path));
	T_CHECK(access(state, F_OK) != 0);                    /* found == hint: nothing to remember */
	vocoder_free(v);
	fake_stick_free(fs);

	T_CASE("startup: no stick");
	t_log_reset();
	v = mk(VOC_HARDWARE, VOC_NONE);
	snprintf(dev, sizeof dev, "auto");
	finder.calls = 0; finder.answer = NULL;
	T_EQ(vocoder_autoattach(v, "brandmeister", fake_find, dev, sizeof dev, 460800, 0, state), -1);
	T_EQ(finder.calls, 1);
	T_CHECK(!vocoder_has_hardware(v));
	T_CHECK(!strcmp(dev, "auto"));
	T_CHECK(!vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count("brandmeister: no AMBE stick detected — BrandMeister disabled"), 1);
	/* found something that then will not open */
	finder.answer = "/nonexistent/ttyUSB9";
	T_EQ(vocoder_autoattach(v, "brandmeister", fake_find, dev, sizeof dev, 460800, 0, NULL), -1);
	T_EQ(t_log_count("brandmeister: AMBE open failed on /nonexistent/ttyUSB9"), 1);
	T_CHECK(!vocoder_has_hardware(v));
	T_EQ(vocoder_autoattach(v, "x", NULL, dev, sizeof dev, 460800, 0, NULL), -1);
	T_EQ(vocoder_autoattach(NULL, "x", fake_find, dev, sizeof dev, 460800, 0, NULL), -1);
	vocoder_free(v);
	unlink(state);
}

int main(void)
{
	no_backend();
	software_only();
	partial_software();
	preference_order();
	known_answer_gate();
	failover();
	invalid_input();
	concurrency(TOYV_FULL, "8 threads, 8 streams, a thread-safe vocoder", 0);
	concurrency(TOYV_SERIAL, "8 threads, 8 streams, a vocoder that is not thread-safe", 1);
	failover_under_load();
	autoattach();
	return t_done("test_seam");
}
