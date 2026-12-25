/* test_default.c — what a node does with NO [vocoder] section: the software
 * vocoder plugin installed next to the daemon, and no DV stick — not needed,
 * not looked for, not opened, and never used in place of a plugin that is
 * missing or was turned away.
 *
 * The "installed" plugin is a file at the compiled-in default path, which this
 * build points into the test scratch directory (the Makefile sets
 * SMARTSPOT_VOCODER_DEFAULT_PLUGIN). The fixtures put there are the toy
 * plugins (a pitch-only test codec, not a vocoder); the real codec is the
 * business of test_mbeneo.c. The stick is the simulated one on a pty.
 *
 * Built against the tree as it was before the software default (make
 * default-red PRECHANGE_SRC=...), the checks of the first cases fail: that
 * tree chose the stick.
 */
#include "t.h"
#include "fake_stick.h"
#include "toy_codec.h"

#include "../../src/config.h"
#include "../../src/vocoder/vocoder.h"

#include <sys/stat.h>
#include <unistd.h>

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE

static config_t cfg; /* large: keep it off the stack */
static const char *plugdir;

static int routes(const vocoder_t *v, vocoder_backend_t want)
{
	int n = 0;
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			n += vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d) == want;
	return n;
}

/* Put fixture `variant` (or nothing, for NULL) at the default plugin path. */
static int install(const char *variant)
{
	char from[700], buf[65536];
	const char *to = SMARTSPOT_VOCODER_DEFAULT_PLUGIN;
	size_t n;
	unlink(to);
	if (!variant)
		return 0;
	snprintf(from, sizeof from, "%s/%s.so", plugdir, variant);
	FILE *in = fopen(from, "rb"), *out = fopen(to, "wb");
	if (!in || !out) { if (in) fclose(in); if (out) fclose(out); return -1; }
	while ((n = fread(buf, 1, sizeof buf, in)) > 0)
		fwrite(buf, 1, n, out);
	fclose(in);
	fclose(out);
	return chmod(to, 0644);
}

static int load_text(const char *text)
{
	char path[512];
	const char *dir = getenv("T_TMPDIR");
	snprintf(path, sizeof path, "%s/t_default_%d.conf", dir ? dir : ".", (int)getpid());
	FILE *f = fopen(path, "w");
	if (!f) return -99;
	fputs(text, f);
	fclose(f);
	config_defaults(&cfg);
	int rc = config_load(&cfg, path);
	unlink(path);
	return rc;
}

/* A stick finder that counts how often anybody asked for a stick, and hands
 * out the simulated one when it has been told where that is. */
static int g_find_calls;
static const char *g_find_answer;
static int counting_find(const char *hint, int baud, char *found, size_t found_cap,
			 char *id_out, size_t id_cap)
{
	(void)hint; (void)baud;
	g_find_calls++;
	if (!g_find_answer)
		return -1;
	snprintf(found, found_cap, "%s", g_find_answer);
	snprintf(id_out, id_cap, "FAKE3000");
	return 0;
}

/* What main() does for each enabled digital backend: look for a stick if the
 * config wants one, then ask whether the mode can run. */
static bool startup(vocoder_t *v, vocoder_codec_t c, const char *tag, const char *what,
		    const char *ambe_device)
{
	char dev[160];
	snprintf(dev, sizeof dev, "%s", ambe_device);
	vocoder_autoattach(v, tag, counting_find, dev, sizeof dev, 460800, 0, NULL);
	return vocoder_backend_ready(v, c, tag, what);
}

static int stick_touched(fake_stick_t *fs)
{
	fake_stick_stats_t st;
	if (!fs) return 0;
	fake_stick_stats(fs, &st);
	return st.resets + st.prodid + st.verstring + st.ratet + st.ratep + st.ecmode +
	       st.enc[0] + st.enc[1] + st.dec[0] + st.dec[1] + st.proto_err;
}

static void tone_roundtrip(vocoder_t *v, vocoder_codec_t c)
{
	vocoder_stream_t *s = vocoder_stream_open(v, c, "t");
	int16_t pcm[160], out[160];
	uint8_t fr[9];
	unsigned ph = 0;
	int ok = 0, tag = -1;
	for (int i = 0; i < 6; i++) {
		toy_tone(pcm, 160, 50, 6000, &ph);
		if (vocoder_encode(s, pcm, fr, sizeof fr) == 9 &&
		    vocoder_decode(s, fr, 9, out) == 160)
			ok++;
	}
	T_EQ(ok, 6);
	T_CHECK(toy_frame_lag((int)c, fr, &tag) > 0);
	T_EQ(tag, TOY_TAG_PLUGIN);                      /* the plugin coded it, not a stick */
	vocoder_stream_close(s);
}

int main(void)
{
	plugdir = getenv("T_PLUGIN_DIR");
	if (!plugdir) {
		fprintf(stderr, "test_default: set T_PLUGIN_DIR (run it with `make test`)\n");
		return 2;
	}
	fake_stick_t *fs = fake_stick_new();            /* a stick IS plugged in, throughout */
	const char *stick = fs ? fake_stick_path(fs) : "/dev/ttyUSB0";
	if (!fs) T_SKIP("no pseudo-terminal: the 'stick untouched' checks use a path that does not exist");

	/* ---- the default, with the plugin installed --------------------------- */
	T_CASE("no [vocoder] section, plugin installed: software does everything, no stick attempt");
	T_EQ(install("toy_FULL"), 0);
	T_EQ(load_text("[node]\ncallsign = T3ST\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	t_log_reset();
	g_find_calls = 0;
	g_find_answer = stick;                          /* a finder that WOULD find one */
	vocoder_t *v = vocoder_new(&cfg.vocoder);
	T_CHECK(v != NULL);
	T_CHECK(!vocoder_wants_hardware(v));
	T_EQ(routes(v, VOC_SOFTWARE), 4);
	T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", "auto"));
	T_CHECK(startup(v, DS, "dstar", "D-STAR", "auto"));
	T_CHECK(startup(v, A2, "ysf", "Fusion", ""));
	T_EQ(g_find_calls, 0);
	T_CHECK(!vocoder_has_hardware(v));
	T_EQ(routes(v, VOC_HARDWARE), 0);
	T_EQ(t_log_count("software only — no DV stick is looked for or opened"), 1);
	T_EQ(t_log_count("AMBE vocoder present"), 0);
	T_EQ(t_log_count("RECEIVE-ONLY"), 0);
	tone_roundtrip(v, A2);
	tone_roundtrip(v, DS);
	T_EQ(stick_touched(fs), 0);
	vocoder_free(v);

	T_CASE("a config from the stick days (ambe_device pinned): still software, the device is not opened");
	{
		char text[600];
		snprintf(text, sizeof text,
			 "[node]\ncallsign = T3ST\n[brandmeister]\nenabled = on\nambe_device = %s\n"
			 "ambe_baud = 460800\n[dstar]\nenabled = on\nambe_device = %s\n", stick, stick);
		T_EQ(load_text(text), 0);
	}
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, SMARTSPOT_VOCODER_DEFAULT_PLUGIN));
	t_log_reset();
	g_find_calls = 0;
	v = vocoder_new(&cfg.vocoder);
	T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", cfg.brandmeister.ambe_device));
	T_CHECK(startup(v, DS, "dstar", "D-STAR", cfg.dstar[0].ambe_device));
	T_EQ(g_find_calls, 0);
	T_EQ(routes(v, VOC_SOFTWARE), 4);
	T_EQ(stick_touched(fs), 0);
	T_EQ(t_log_count("is not used — the vocoder is software"), 2);
	vocoder_free(v);

	/* ---- the default, with the plugin missing or turned away ---------------- */
	static const struct { const char *variant, *why, *log; } BAD[] = {
		{ NULL,             "absent",                            "not usable: cannot resolve" },
		{ "toy_BAD_ABI",    "of another ABI",                    "plugin ABI is 99" },
		{ "toy_BAD_SIZE",   "with a descriptor of another size", "plugin descriptor is" },
		{ "nosym",          "not a vocoder plugin",              "does not export smartspot_vocoder_plugin_v1" },
		{ "toy_HWNAME",    "claiming to be the hardware",       "may not be named" },
		{ "toy_NULL",       "returning no descriptor",           "returned no descriptor" },
	};
	for (size_t i = 0; i < sizeof BAD / sizeof BAD[0]; i++) {
		char name[200];
		snprintf(name, sizeof name, "default plugin %s: digital modes off with a reason, no stick, nothing pretends",
			 BAD[i].why);
		T_CASE(name);
		T_EQ(install(BAD[i].variant), 0);
		T_EQ(load_text("[node]\ncallsign = T3ST\n"), 0);
		t_log_reset();
		g_find_calls = 0;
		g_find_answer = stick;
		v = vocoder_new(&cfg.vocoder);
		T_CHECK(v != NULL);
		T_CHECK_MSG(t_log_count(BAD[i].log) >= 1, "no log line with '%s'", BAD[i].log);
		T_CHECK(!startup(v, A2, "brandmeister", "BrandMeister", stick));
		T_CHECK(!startup(v, DS, "dstar", "D-STAR", "auto"));
		T_CHECK(!startup(v, A2, "ysf", "Fusion", "auto"));
		T_EQ(g_find_calls, 0);
		T_CHECK(!vocoder_has_hardware(v));
		T_EQ(routes(v, VOC_NONE), 4);
		T_EQ(stick_touched(fs), 0);
		/* the operator is told what, where, and that analog is fine */
		T_EQ(t_log_count_level(1, "brandmeister: no usable AMBE+2 3600x2450 vocoder (decode=none encode=none)"
				       " — BrandMeister disabled; analog modes are not affected"), 1);
		T_EQ(t_log_count("dstar: no usable AMBE 3600x2400 vocoder"), 1);
		T_EQ(t_log_count("ysf: no usable AMBE+2 3600x2450 vocoder"), 1);
		T_EQ(t_log_count_level(1, "vocoder: the software vocoder plugin is expected at "
				       SMARTSPOT_VOCODER_DEFAULT_PLUGIN " — run `smartspotd -V`"), 1);
		T_EQ(t_log_count_level(1, "vocoder: no DV stick was looked for; one is used only with "
				       "[vocoder] backend = hardware"), 1);
		/* and nothing is coded: no silence, no stand-in */
		vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
		int16_t pcm[160] = { 0 };
		uint8_t fr[9];
		memset(fr, 0x5A, sizeof fr);
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
		T_EQ(fr[0], 0x5A);
		T_EQ(vocoder_decode(s, fr, 9, pcm), VOCODER_E_UNSUPPORTED);
		vocoder_stream_close(s);
#ifndef T_PRECHANGE
		T_EQ(vocoder_selfcheck(&cfg.vocoder), 1);
#endif
		vocoder_free(v);
	}

	T_CASE("default plugin that only decodes: receive-only, transmit refused, the stick does not fill in");
	T_EQ(install("toy_DECODE_ONLY"), 0);
	T_EQ(load_text("[node]\ncallsign = T3ST\n"), 0);
	t_log_reset();
	g_find_calls = 0;
	v = vocoder_new(&cfg.vocoder);
	T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", stick));
	T_CHECK(!startup(v, DS, "dstar", "D-STAR", stick));
	T_EQ(g_find_calls, 0);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_EQ(routes(v, VOC_HARDWARE), 0);
	T_EQ(t_log_count_level(1, "brandmeister: vocoder is RECEIVE-ONLY"), 1);
	{
		vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
		int16_t pcm[160] = { 0 };
		uint8_t fr[9];
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
		vocoder_stream_close(s);
	}
	T_EQ(stick_touched(fs), 0);
#ifndef T_PRECHANGE
	T_EQ(vocoder_selfcheck(&cfg.vocoder), 1);
#endif
	vocoder_free(v);

	T_CASE("default plugin whose encoder fails its known-answer test: that direction stays off, no stick");
	T_EQ(install("toy_ENC_BADFEC"), 0);
	T_EQ(load_text("[node]\ncallsign = T3ST\n"), 0);
	t_log_reset();
	g_find_calls = 0;
	v = vocoder_new(&cfg.vocoder);
	T_CHECK(t_log_count("FAILED its known-answer test") >= 1);
	T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", "auto"));
	T_EQ(g_find_calls, 0);
	T_EQ(vocoder_route(v, A2, ENC), VOC_NONE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_NONE);
	T_EQ(routes(v, VOC_HARDWARE), 0);
	T_EQ(t_log_count_level(1, "brandmeister: vocoder is RECEIVE-ONLY"), 1);
	T_EQ(stick_touched(fs), 0);
	vocoder_free(v);

	/* ---- nothing configured at all ------------------------------------------ */
	T_CASE("an empty or missing vocoder config is software too, never the stick");
	T_EQ(install("toy_FULL"), 0);
	{
		vocoder_config_t z;
		memset(&z, 0, sizeof z);
		g_find_calls = 0;
		v = vocoder_new(&z);
		T_CHECK(!vocoder_wants_hardware(v));
		T_EQ(routes(v, VOC_SOFTWARE), 4);
		T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", "auto"));
		T_EQ(g_find_calls, 0);
		vocoder_free(v);
		v = vocoder_new(NULL);
		T_CHECK(v != NULL && !vocoder_wants_hardware(v));
		T_EQ(routes(v, VOC_SOFTWARE), 4);
		vocoder_free(v);
	}
	T_EQ(stick_touched(fs), 0);

	/* ---- choosing a codec is not permission to connect or transmit --------- */
	T_CASE("the digital modes stay off unless the config turns them on");
	config_defaults(&cfg);
	{
		int on = cfg.brandmeister.enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_DSTAR; i++) on += cfg.dstar[i].enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_YSF; i++)   on += cfg.ysf[i].enabled ? 1 : 0;
		T_EQ(on, 0);
		T_EQ(load_text("[node]\ncallsign = T3ST\n[vocoder]\nbackend = software\n"), 0);
		on = cfg.brandmeister.enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_DSTAR; i++) on += cfg.dstar[i].enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_YSF; i++)   on += cfg.ysf[i].enabled ? 1 : 0;
		T_EQ(on, 0);
		T_EQ(load_text("[node]\ncallsign = T3ST\n[brandmeister]\nenabled = off\n[dstar]\nenabled = off\n"
			       "[fusion]\nenabled = off\n"), 0);
		on = cfg.brandmeister.enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_DSTAR; i++) on += cfg.dstar[i].enabled ? 1 : 0;
		for (int i = 0; i < CFG_MAX_YSF; i++)   on += cfg.ysf[i].enabled ? 1 : 0;
		T_EQ(on, 0);
	}

#ifndef T_PRECHANGE
	/* ---- smartspotd -V ------------------------------------------------------- */
	T_CASE("the vocoder check (smartspotd -V) reports what a start would get");
	T_EQ(load_text("[node]\ncallsign = T3ST\n"), 0);
	t_log_reset();
	T_EQ(vocoder_selfcheck(&cfg.vocoder), 0);
	T_EQ(t_log_count("vocoder check: OK — DMR, Fusion and D-STAR can receive and transmit with no DV stick"), 1);
	T_EQ(t_log_count("vocoder check: backend order = software; plugin = " SMARTSPOT_VOCODER_DEFAULT_PLUGIN), 1);
	T_EQ(load_text("[vocoder]\nbackend = hardware\n"), 0);
	t_log_reset();
	T_EQ(vocoder_selfcheck(&cfg.vocoder), 3);
	T_EQ(t_log_count("does not probe or open a DV stick"), 1);
	T_EQ(stick_touched(fs), 0);
#endif

	/* ---- the manual way back -------------------------------------------------- */
	T_CASE("[vocoder] backend = hardware still uses the stick (manual rollback)");
	if (!fs) {
		T_SKIP("no pseudo-terminal available");
	} else {
		T_EQ(load_text("[vocoder]\nbackend = hardware\n"), 0);
		t_log_reset();
		g_find_calls = 0;
		g_find_answer = stick;
		v = vocoder_new(&cfg.vocoder);
		T_CHECK(vocoder_wants_hardware(v));
		T_CHECK(startup(v, A2, "brandmeister", "BrandMeister", "auto"));
		T_EQ(g_find_calls, 1);
		T_CHECK(vocoder_has_hardware(v));
		T_EQ(routes(v, VOC_HARDWARE), 4);
		T_EQ(t_log_count("software plugin"), 0);        /* and the plugin is not loaded */
		T_CHECK(stick_touched(fs) > 0);
		vocoder_free(v);
	}

	install(NULL);
	if (fs) fake_stick_free(fs);
	return t_done("test_default");
}
