/* test_plugin_load.c — loading a software vocoder plugin from a file
 * (src/vocoder/vocoder_soft.c, built with VOCODER_PLUGIN=1), with the fixture
 * shared objects from toy_so.c. The plugins are the toy fixture codec: this
 * tests the loader and its checks, not any real vocoder.
 */
#include "t.h"
#include "fake_stick.h"
#include "toy_codec.h"

#include "../../src/vocoder/ambe_fec.h"
#include "../../src/vocoder/vocoder.h"
#include "../../src/vocoder/vocoder_soft.h"

#include <pthread.h>
#include <sys/stat.h>
#include <unistd.h>

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE

static const char *plugdir, *tmpdir;

static vocoder_t *mkp(vocoder_backend_t a, vocoder_backend_t b, const char *plugin)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = a;
	c.prefer[1] = b;
	snprintf(c.plugin, sizeof c.plugin, "%s", plugin ? plugin : "");
	return vocoder_new(&c);
}

static const char *so(const char *variant)
{
	static char buf[4][600];
	static int i;
	char *p = buf[i++ & 3];
	snprintf(p, sizeof buf[0], "%s/%s.so", plugdir, variant);
	return p;
}

static int routes(const vocoder_t *v, vocoder_backend_t want)
{
	int n = 0;
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			n += vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d) == want;
	return n;
}

static int copy_file(const char *from, const char *to, mode_t mode)
{
	FILE *in = fopen(from, "rb"), *out = fopen(to, "wb");
	char buf[65536];
	size_t n;
	if (!in || !out) { if (in) fclose(in); if (out) fclose(out); return -1; }
	while ((n = fread(buf, 1, sizeof buf, in)) > 0)
		fwrite(buf, 1, n, out);
	fclose(in);
	fclose(out);
	return chmod(to, mode);
}

static void good_plugin(void)
{
	T_CASE("a plugin is loaded only when the config asks for software");
	t_log_reset();
	T_CHECK(vocoder_soft_loader_built());

	/* named, but the backend list says hardware: not loaded, not used */
	vocoder_t *v = mkp(VOC_HARDWARE, VOC_NONE, so("toy_FULL"));
	T_EQ(routes(v, VOC_NONE), 4);
	T_EQ(t_log_count("software plugin 'toy-pitch'"), 0);
	T_EQ(t_log_count("software only"), 0);
	T_EQ(t_log_count("known-answer"), 0);
	vocoder_free(v);

	/* asked for: loaded, checked, announced with licence and origin */
	t_log_reset();
	v = mkp(VOC_SOFTWARE, VOC_NONE, so("toy_FULL"));
	T_EQ(routes(v, VOC_SOFTWARE), 4);
	T_EQ(t_log_count("vocoder: software plugin 'toy-pitch' 0-test — license test-fixture, origin "
			 "tests/vocoder/toy_codec.c (test fixture, not a vocoder)"), 1);
	T_EQ(t_log_count("passed its known-answer test"), 4);
	T_CHECK(!strcmp(vocoder_backend_label(v, VOC_SOFTWARE), "software:toy-pitch 0-test (test-fixture)"));
	vocoder_log_routes(v);
	T_EQ(t_log_count("vocoder: AMBE+2 3600x2450 (DMR, Fusion): decode=software:toy-pitch 0-test "
			 "(test-fixture) encode=software:toy-pitch 0-test (test-fixture)"), 1);

	/* and it codes: a tone keeps its pitch through encode and decode */
	for (int c = 0; c < VOCODER_CODECS; c++) {
		vocoder_stream_t *s = vocoder_stream_open(v, (vocoder_codec_t)c, "t");
		unsigned ph = 0;
		int16_t pcm[160], out[8 * 160];
		uint8_t fr[9];
		int tag = -1, bad = 0;
		for (int i = 0; i < 12; i++) {
			toy_tone(pcm, 160, 48, 6000, &ph);
			if (vocoder_encode(s, pcm, fr, sizeof fr) != 9) bad++;
			if (ambe_fec_errors(c, fr) != 0) bad++;
			if (vocoder_decode(s, fr, 9, out + (i % 8) * 160) != 160) bad++;
		}
		T_EQ(bad, 0);
		int lag = toy_frame_lag(c, fr, &tag);
		T_CHECK_MSG(lag >= 47 && lag <= 49, "codec %d encoded period %d", c, lag);
		T_EQ(tag, TOY_TAG_PLUGIN);
		lag = toy_pcm_lag(out, 8 * 160, TOY_LAG_MIN, TOY_LAG_MAX);
		T_CHECK_MSG(lag >= 47 && lag <= 49, "codec %d decoded period %d", c, lag);
		vocoder_stream_close(s);
	}
	vocoder_free(v);
}

static void two_at_once(void)
{
	/* Two different plugins loaded at the same time must stay two different
	 * plugins (the loader is handed a name per open file; see vocoder_soft.c). */
	T_CASE("two plugins loaded side by side stay distinct");
	vocoder_t *a = mkp(VOC_SOFTWARE, VOC_NONE, so("toy_FULL"));
	vocoder_t *b = mkp(VOC_SOFTWARE, VOC_NONE, so("toy_DECODE_ONLY"));
	vocoder_t *c = mkp(VOC_SOFTWARE, VOC_NONE, so("toy_SERIAL"));
	T_CHECK(!strcmp(vocoder_backend_label(a, VOC_SOFTWARE), "software:toy-pitch 0-test (test-fixture)"));
	T_CHECK(!strcmp(vocoder_backend_label(b, VOC_SOFTWARE), "software:toy-decode-only 0-test (test-fixture)"));
	T_CHECK(!strcmp(vocoder_backend_label(c, VOC_SOFTWARE), "software:toy-serial 0-test (test-fixture)"));
	T_EQ(routes(a, VOC_SOFTWARE), 4);
	T_EQ(routes(b, VOC_SOFTWARE), 1);
	T_EQ(routes(c, VOC_SOFTWARE), 4);
	vocoder_free(a);
	/* the same file again while another copy of it is still in use */
	vocoder_t *d = mkp(VOC_SOFTWARE, VOC_NONE, so("toy_SERIAL"));
	T_EQ(routes(d, VOC_SOFTWARE), 4);
	vocoder_free(b);
	vocoder_free(c);
	vocoder_stream_t *s = vocoder_stream_open(d, A2, "t");
	int16_t out[160];
	T_EQ(vocoder_decode(s, AMBE2_SILENCE, 9, out), 160);
	vocoder_stream_close(s);
	vocoder_free(d);
}

static void bad_files(void)
{
	char path[700], err[320];
	T_CASE("files that must not be loaded");

	/* missing */
	t_log_reset();
	snprintf(path, sizeof path, "%s/does_not_exist.so", plugdir);
	vocoder_t *v = mkp(VOC_SOFTWARE, VOC_NONE, path);
	T_CHECK(v != NULL);
	T_EQ(routes(v, VOC_NONE), 4);
	T_EQ(t_log_count_level(1, "not usable: cannot resolve"), 1);
	T_CHECK(!vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count("brandmeister: no usable AMBE+2 3600x2450 vocoder (decode=none encode=none) — "
			 "BrandMeister disabled"), 1);
	vocoder_free(v);

	/* a relative path never reaches the loader */
	T_CHECK(vocoder_soft_load("toy_FULL.so", err, sizeof err) == NULL);
	T_CHECK(strstr(err, "must be absolute") != NULL);
	T_CHECK(vocoder_soft_load("", err, sizeof err) == NULL);
	T_CHECK(vocoder_soft_load(NULL, err, sizeof err) == NULL);
	T_CHECK(vocoder_soft_load(NULL, NULL, 0) == NULL);

	/* a directory */
	T_CHECK(vocoder_soft_load(plugdir, err, sizeof err) == NULL);
	T_CHECK_MSG(strstr(err, "is not a regular file") != NULL, "got '%s'", err);

	/* not a shared object */
	snprintf(path, sizeof path, "%s/t_not_elf_%d.so", tmpdir, (int)getpid());
	FILE *f = fopen(path, "w");
	if (f) { fputs("this is not a shared object\n", f); fclose(f); chmod(path, 0644); }
	T_CHECK(vocoder_soft_load(path, err, sizeof err) == NULL);
	T_CHECK_MSG(strstr(err, "did not load") != NULL && strstr(err, path) != NULL, "got '%s'", err);
	unlink(path);

	/* a good plugin that group or others could overwrite */
	snprintf(path, sizeof path, "%s/t_writable_%d.so", tmpdir, (int)getpid());
	T_EQ(copy_file(so("toy_FULL"), path, 0664), 0);
	T_CHECK(vocoder_soft_load(path, err, sizeof err) == NULL);
	T_CHECK_MSG(strstr(err, "is writable by group or others") != NULL, "got '%s'", err);
	chmod(path, 0646);
	T_CHECK(vocoder_soft_load(path, err, sizeof err) == NULL);
	T_CHECK(strstr(err, "is writable by group or others") != NULL);
	chmod(path, 0600);                                    /* and the same file once it is not */
	vocoder_soft_t *ok = vocoder_soft_load(path, err, sizeof err);
	T_CHECK_MSG(ok != NULL, "got '%s'", err);
	vocoder_soft_free(ok);
	unlink(path);

	/* a good plugin in a directory where others could swap it for another */
	char dir[600], link[700];
	snprintf(dir, sizeof dir, "%s/t_plugdir_%d", tmpdir, (int)getpid());
	snprintf(path, sizeof path, "%s/voc.so", dir);
	snprintf(link, sizeof link, "%s/link.so", dir);
	T_EQ(mkdir(dir, 0755), 0);
	T_EQ(copy_file(so("toy_FULL"), path, 0644), 0);
	T_EQ(chmod(dir, 0775), 0);
	T_CHECK(vocoder_soft_load(path, err, sizeof err) == NULL);
	T_CHECK_MSG(strstr(err, "directory ") && strstr(err, "is writable by group or others"), "got '%s'", err);
	T_EQ(chmod(dir, 0757), 0);
	T_CHECK(vocoder_soft_load(path, err, sizeof err) == NULL);
	T_CHECK(strstr(err, "is writable by group or others") != NULL);
	T_EQ(chmod(dir, 01777), 0);                           /* sticky, like /tmp: entries are safe */
	ok = vocoder_soft_load(path, err, sizeof err);
	T_CHECK_MSG(ok != NULL, "got '%s'", err);
	vocoder_soft_free(ok);
	/* a symlink is followed, and it is the real file's location that counts */
	T_EQ(chmod(dir, 0775), 0);
	T_EQ(symlink(so("toy_FULL"), link), 0);
	ok = vocoder_soft_load(link, err, sizeof err);
	T_CHECK_MSG(ok != NULL, "got '%s'", err);
	vocoder_soft_free(ok);
	T_EQ(chmod(dir, 0755), 0);
	ok = vocoder_soft_load(path, err, sizeof err);
	T_CHECK_MSG(ok != NULL, "got '%s'", err);
	vocoder_soft_free(ok);
	unlink(link);
	unlink(path);
	rmdir(dir);

	/* a shared object that is not a vocoder plugin */
	T_CHECK(vocoder_soft_load(so("nosym"), err, sizeof err) == NULL);
	T_CHECK_MSG(strstr(err, "does not export smartspot_vocoder_plugin_v1 (not a SmartSPOT vocoder plugin)")
		    != NULL, "got '%s'", err);

	/* a root-owned system library passes the ownership rule and is then
	 * turned away for not being a plugin */
	struct stat st;
	if (stat("/usr/lib/libm.so.6", &st) == 0 && st.st_uid == 0 && S_ISREG(st.st_mode) &&
	    !(st.st_mode & (S_IWGRP | S_IWOTH))) {
		T_CHECK(vocoder_soft_load("/usr/lib/libm.so.6", err, sizeof err) == NULL);
		T_CHECK_MSG(strstr(err, "does not export") != NULL, "got '%s'", err);
	} else {
		T_SKIP("no root-owned /usr/lib/libm.so.6 on this host to try");
	}

	T_CASE("the file rule itself (owner and mode), for cases a test cannot stage");
	memset(&st, 0, sizeof st);
	st.st_mode = S_IFREG | 0755; st.st_uid = 0;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), 0);   /* root's */
	st.st_uid = 1000;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), 0);   /* the daemon's own */
	st.st_uid = 1001;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);  /* somebody else's */
	T_CHECK_MSG(!strcmp(err, "/p.so is owned by uid 1001, not by root or the daemon user"), "'%s'", err);
	st.st_uid = 1001;
	T_EQ(vocoder_soft_check_file(&st, 0, "/p.so", err, sizeof err), -1);     /* even when we are root */
	st.st_uid = 0; st.st_mode = S_IFREG | 0775;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);
	st.st_mode = S_IFREG | 0757;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);
	st.st_mode = S_IFREG | 0400;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), 0);
	st.st_mode = S_IFDIR | 0755;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);
	st.st_mode = S_IFIFO | 0600;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);
	st.st_mode = S_IFCHR | 0600;
	T_EQ(vocoder_soft_check_file(&st, 1000, "/p.so", err, sizeof err), -1);
	T_EQ(vocoder_soft_check_file(NULL, 1000, "/p.so", err, sizeof err), -1);
	st.st_mode = S_IFREG | 0755; st.st_uid = 0;
	T_EQ(vocoder_soft_check_file(&st, 1000, NULL, NULL, 0), 0);

	/* the directories above it */
	st.st_mode = S_IFDIR | 0755; st.st_uid = 0;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), 0);
	st.st_uid = 1000;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), 0);
	st.st_uid = 1001;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), -1);
	T_CHECK_MSG(!strcmp(err, "directory /d is owned by uid 1001, not by root or the daemon user"), "'%s'", err);
	st.st_uid = 0; st.st_mode = S_IFDIR | 0775;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), -1);
	st.st_mode = S_IFDIR | 0757;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), -1);
	st.st_mode = S_IFDIR | 01777;                         /* /tmp */
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), 0);
	st.st_mode = S_IFDIR | 01777; st.st_uid = 1001;       /* somebody else's sticky directory */
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), -1);
	st.st_mode = S_IFREG | 0755; st.st_uid = 0;
	T_EQ(vocoder_soft_check_dir(&st, 1000, "/d", err, sizeof err), -1);
	T_EQ(vocoder_soft_check_dir(NULL, 1000, "/d", err, sizeof err), -1);
}

static void bad_plugins(void)
{
	static const struct { const char *file; const char *why; } reject[] = {
		{ "toy_NULL",         "returned no descriptor" },
		{ "toy_BAD_ABI",      "plugin ABI is 99, this build speaks 1" },
		{ "toy_BAD_SIZE",     "plugin descriptor is" },
		{ "toy_HWNAME",       "a software plugin may not be named 'DVSI AMBE-3000'" },
		{ "toy_NO_LICENSE",   "name/version/license/origin missing" },
		{ "toy_CAPS_NOFN",    "advertises a direction it has no function for" },
		{ "toy_CAPS_UNKNOWN", "advertises unknown capability bits" },
		{ "toy_NO_CAPS",      "advertises no codec" },
		{ "toy_MISLABEL",     "nothing plugin 'toy-mislabel' advertises passed" },
	};
	T_CASE("plugins that are not what they say are not used");
	for (size_t i = 0; i < sizeof reject / sizeof reject[0]; i++) {
		t_log_reset();
		vocoder_t *v = mkp(VOC_SOFTWARE, VOC_NONE, so(reject[i].file));
		T_CHECK_MSG(routes(v, VOC_NONE) == 4, "%s got a route", reject[i].file);
		T_CHECK_MSG(t_log_count(reject[i].why) == 1, "%s: no '%s'", reject[i].file, reject[i].why);
		T_EQ(t_log_count_level(1, "not usable"), 1);
		vocoder_free(v);
	}

	static const struct { const char *file; int n_soft; const char *why; } part[] = {
		{ "toy_DECODE_ONLY", 1, NULL },
		{ "toy_ENC_BADFEC",  2, "FEC bit errors (not a frame of this codec)" },
		{ "toy_ENC_SILENT",  2, "a 200 Hz tone was encoded" },
		{ "toy_DEC_LOUD",    2, "frame decodes to audio at RMS" },
		{ "toy_DEC_SHORT",   2, "decode() returned 80, want 160" },
		{ "toy_DEC_FLAT",    2, "is not periodic at 37 samples" },
		{ "toy_DEC_DEAF",    2, "a voiced frame (b0=100) decodes to RMS 0" },
	};
	T_CASE("plugins are used only for what passes the known-answer tests");
	for (size_t i = 0; i < sizeof part / sizeof part[0]; i++) {
		t_log_reset();
		vocoder_t *v = mkp(VOC_SOFTWARE, VOC_NONE, so(part[i].file));
		T_CHECK_MSG(routes(v, VOC_SOFTWARE) == part[i].n_soft, "%s has %d software routes",
			    part[i].file, routes(v, VOC_SOFTWARE));
		if (part[i].why)
			T_CHECK_MSG(t_log_count(part[i].why) >= 1, "%s: no '%s'", part[i].file, part[i].why);
		T_EQ(t_log_count("FAILED its known-answer test"), 4 - part[i].n_soft - (i == 0 ? 3 : 0));
		vocoder_free(v);
	}
}

static void fallback_to_hardware(void)
{
	fake_stick_t *fs = fake_stick_new();
	T_CASE("missing or unusable plugin with hardware listed: hardware does the work");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	char path[700];
	snprintf(path, sizeof path, "%s/does_not_exist.so", plugdir);
	t_log_reset();
	vocoder_t *v = mkp(VOC_SOFTWARE, VOC_HARDWARE, path);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	T_EQ(routes(v, VOC_HARDWARE), 4);
	T_EQ(t_log_count_level(1, "not usable"), 1);
	vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
	int16_t pcm[160];
	uint8_t fr[9];
	unsigned ph = 0;
	int tag = -1;
	for (int i = 0; i < 5; i++) {
		toy_tone(pcm, 160, 50, 6000, &ph);
		T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), 9);
	}
	T_CHECK(toy_frame_lag(A2, fr, &tag) > 0);
	T_EQ(tag, TOY_TAG_STICK);
	vocoder_stream_close(s);
	vocoder_free(v);
	fake_stick_free(fs);

	/* a decode-only plugin first, hardware second: each route to who can do it */
	fs = fake_stick_new();
	v = mkp(VOC_SOFTWARE, VOC_HARDWARE, so("toy_DECODE_ONLY"));
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, ENC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, DS, DEC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, DS, ENC), VOC_HARDWARE);
	vocoder_free(v);
	fake_stick_free(fs);
}

struct thr { vocoder_t *v; vocoder_codec_t codec; int period; int bad; };
static void *thr_main(void *arg)
{
	struct thr *t = arg;
	vocoder_stream_t *s = vocoder_stream_open(t->v, t->codec, "thr");
	unsigned ph = 0;
	int16_t ring[4 * 160];
	for (int i = 0; i < 300; i++) {
		int16_t pcm[160];
		uint8_t fr[9];
		toy_tone(pcm, 160, t->period, 6000, &ph);
		if (vocoder_encode(s, pcm, fr, sizeof fr) != 9) { t->bad++; continue; }
		int lag = toy_frame_lag(t->codec, fr, NULL);
		if (i >= 2 && (lag < t->period - 1 || lag > t->period + 1)) t->bad++;
		if (vocoder_decode(s, fr, 9, ring + (i % 4) * 160) != 160) t->bad++;
		/* the decoder runs on without a break across frames of this stream */
		else if (i >= 8 && i % 4 == 3 && toy_nacf(ring, 4 * 160, lag) < 0.9) t->bad++;
	}
	vocoder_stream_close(s);
	return NULL;
}

static void concurrency(const char *file)
{
	enum { NT = 6 };
	pthread_t th[NT];
	struct thr t[NT];
	T_CASE("six threads through a loaded plugin");
	vocoder_t *v = mkp(VOC_SOFTWARE, VOC_NONE, so(file));
	T_EQ(routes(v, VOC_SOFTWARE), 4);
	for (int i = 0; i < NT; i++) {
		t[i] = (struct thr){ .v = v, .codec = (i & 1) ? DS : A2, .period = 32 + 11 * i };
		pthread_create(&th[i], NULL, thr_main, &t[i]);
	}
	int bad = 0;
	for (int i = 0; i < NT; i++) { pthread_join(th[i], NULL); bad += t[i].bad; }
	T_EQ(bad, 0);
	vocoder_free(v);
}

int main(void)
{
	plugdir = getenv("T_PLUGIN_DIR");
	tmpdir = getenv("T_TMPDIR");
	if (!plugdir || !tmpdir) {
		fprintf(stderr, "test_plugin_load: set T_PLUGIN_DIR and T_TMPDIR (run it with `make test`)\n");
		return 2;
	}
	good_plugin();
	two_at_once();
	bad_files();
	bad_plugins();
	fallback_to_hardware();
	concurrency("toy_FULL");
	concurrency("toy_SERIAL");
	return t_done("test_plugin_load");
}
