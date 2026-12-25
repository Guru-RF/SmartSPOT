/* test_noloader.c — the seam built the legacy way, WITHOUT the plugin loader
 * (make VOCODER_PLUGIN=0: no -DSMARTSPOT_VOCODER_PLUGIN=1; no longer the
 * default). A config that asks for a software plugin
 * must then get a clear "not built in" and, if hardware is listed, hardware.
 */
#include "t.h"
#include "fake_stick.h"
#include "toy_codec.h"

#include "../../src/vocoder/vocoder.h"
#include "../../src/vocoder/vocoder_soft.h"

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR

static int routes(const vocoder_t *v, vocoder_backend_t want)
{
	int n = 0;
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			n += vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d) == want;
	return n;
}

int main(void)
{
	const char *plugdir = getenv("T_PLUGIN_DIR");
	char good[250], err[320];
	if (!plugdir) {
		fprintf(stderr, "test_noloader: set T_PLUGIN_DIR (run it with `make test`)\n");
		return 2;
	}
	snprintf(good, sizeof good, "%s/toy_FULL.so", plugdir);   /* a plugin that would pass */

	T_CASE("a legacy build (VOCODER_PLUGIN=0) has no plugin loader");
	T_CHECK(!vocoder_soft_loader_built());
	T_CHECK(vocoder_soft_load(good, err, sizeof err) == NULL);
	T_CHECK_MSG(!strcmp(err, "software vocoder plugins are not compiled into this build "
				 "(rebuild with VOCODER_PLUGIN=1)"), "got '%s'", err);

	T_CASE("software asked for, loader absent: nothing pretends to work");
	t_log_reset();
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = VOC_SOFTWARE;
	snprintf(c.plugin, sizeof c.plugin, "%s", good);
	vocoder_t *v = vocoder_new(&c);
	T_CHECK(v != NULL);
	T_EQ(routes(v, VOC_NONE), 4);
	T_EQ(t_log_count_level(1, "not usable: software vocoder plugins are not compiled into this build"), 1);
	T_CHECK(!vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_CHECK(!vocoder_backend_ready(v, DS, "dstar", "D-STAR"));
	T_EQ(t_log_count("no usable AMBE"), 2);
	vocoder_stream_t *s = vocoder_stream_open(v, A2, "t");
	int16_t pcm[160] = { 0 };
	uint8_t fr[9];
	T_EQ(vocoder_encode(s, pcm, fr, sizeof fr), VOCODER_E_UNSUPPORTED);
	vocoder_stream_close(s);
	vocoder_free(v);

	T_CASE("software then hardware, loader absent: the stick does everything");
	fake_stick_t *fs = fake_stick_new();
	if (!fs) {
		T_SKIP("no pseudo-terminal available");
	} else {
		c.prefer[1] = VOC_HARDWARE;
		v = vocoder_new(&c);
		T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
		T_EQ(routes(v, VOC_HARDWARE), 4);
		s = vocoder_stream_open(v, A2, "t");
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
	}
	return t_done("test_noloader");
}
