/* test_config.c — the [vocoder] section of the config file (src/config.c). */
#include "t.h"

#include "../../src/config.h"

#include <unistd.h>

static config_t cfg; /* large: keep it off the stack */

/* Write `text` to a temp file under the test scratch directory, load it. */
static int load(const char *text)
{
	char path[512];
	const char *dir = getenv("T_TMPDIR");
	snprintf(path, sizeof path, "%s/t_config_%d.conf", dir ? dir : ".", (int)getpid());
	FILE *f = fopen(path, "w");
	if (!f) return -99;
	fputs(text, f);
	fclose(f);
	config_defaults(&cfg);
	int rc = config_load(&cfg, path);
	unlink(path);
	return rc;
}

int main(void)
{
	vocoder_backend_t p[VOC_PREF_MAX];

	T_CASE("defaults: software only, the plugin installed with the daemon");
	config_defaults(&cfg);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK_MSG(!strcmp(cfg.vocoder.plugin, SMARTSPOT_VOCODER_DEFAULT_PLUGIN), "'%s'", cfg.vocoder.plugin);
	T_CHECK(cfg.vocoder.plugin[0] == '/');

	T_CASE("a file without [vocoder] keeps the defaults");
	T_EQ(load("[node]\ncallsign = T3ST\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, SMARTSPOT_VOCODER_DEFAULT_PLUGIN));

	T_CASE("backend list parsing");
	T_EQ(config_vocoder_backends("hardware", p), 0);
	T_CHECK(p[0] == VOC_HARDWARE && p[1] == VOC_NONE);
	T_EQ(config_vocoder_backends("software", p), 0);
	T_CHECK(p[0] == VOC_SOFTWARE && p[1] == VOC_NONE);
	T_EQ(config_vocoder_backends("hardware, software", p), 0);
	T_CHECK(p[0] == VOC_HARDWARE && p[1] == VOC_SOFTWARE);
	T_EQ(config_vocoder_backends("software,hardware", p), 0);
	T_CHECK(p[0] == VOC_SOFTWARE && p[1] == VOC_HARDWARE);
	T_EQ(config_vocoder_backends("  Software   HARDWARE ", p), 0);
	T_CHECK(p[0] == VOC_SOFTWARE && p[1] == VOC_HARDWARE);

	T_CASE("bad backend lists are refused and change nothing");
	p[0] = VOC_HARDWARE; p[1] = VOC_SOFTWARE;
	T_EQ(config_vocoder_backends("", p), -1);
	T_EQ(config_vocoder_backends(" , ", p), -1);
	T_EQ(config_vocoder_backends("none", p), -1);
	T_EQ(config_vocoder_backends("auto", p), -1);
	T_EQ(config_vocoder_backends("mbelib", p), -1);
	T_EQ(config_vocoder_backends("hardware,hardware", p), -1);
	T_EQ(config_vocoder_backends("software software", p), -1);
	T_EQ(config_vocoder_backends("hardware,software,hardware", p), -1);
	T_EQ(config_vocoder_backends("hardware,softwarex", p), -1);
	T_EQ(config_vocoder_backends(NULL, p), -1);
	T_EQ(config_vocoder_backends("hardware,                                                                        software", p), -1);
	T_CHECK(p[0] == VOC_HARDWARE && p[1] == VOC_SOFTWARE);

	T_CASE("[vocoder] in the file");
	T_EQ(load("[vocoder]\nbackend = software, hardware\nplugin = /opt/smartspot/voc.so\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_HARDWARE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, "/opt/smartspot/voc.so"));

	T_EQ(load("[vocoder]\nbackend = software   # the default, spelled out\nplugin = /p.so ; note\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, "/p.so"));

	/* naming a plugin changes the plugin, not the backend order */
	T_EQ(load("[vocoder]\nplugin = /p.so\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, "/p.so"));

	/* an empty value is the installed plugin, not "no vocoder" */
	T_EQ(load("[vocoder]\nplugin =\n"), 0);
	T_CHECK(!strcmp(cfg.vocoder.plugin, SMARTSPOT_VOCODER_DEFAULT_PLUGIN));

	/* the stick is an explicit choice, and stays one */
	T_EQ(load("[vocoder]\nbackend = hardware\n"), 0);
	T_EQ(cfg.vocoder.prefer[0], VOC_HARDWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);

	T_CASE("bad [vocoder] values stop the load");
	t_log_reset();
	T_EQ(load("[vocoder]\nbackend = both\n"), -2);
	T_EQ(t_log_count("[vocoder] backend must be"), 1);
	T_EQ(load("[vocoder]\nbackend =\n"), -2);
	T_EQ(load("[vocoder]\nplugin = voc.so\n"), -2);            /* relative */
	T_EQ(load("[vocoder]\nplugin = ./voc.so\n"), -2);
	T_EQ(load("[vocoder]\nplugin = ~/voc.so\n"), -2);
	T_EQ(t_log_count("[vocoder] plugin must be an absolute path"), 3);
	{
		char big[700] = "[vocoder]\nplugin = /";
		size_t n = strlen(big);
		memset(big + n, 'a', 300);
		strcpy(big + n + 300, "\n");
		T_EQ(load(big), -2);                                   /* too long to store */
	}

	T_CASE("an unknown [vocoder] key is ignored with a warning");
	t_log_reset();
	T_EQ(load("[vocoder]\nmagic = 1\nbackend = software\n"), 0);
	T_EQ(t_log_count("ignoring unknown key 'magic' in [vocoder]"), 1);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);

	T_CASE("[vocoder] cannot be changed at runtime (control API path)");
	config_defaults(&cfg);
	T_EQ(config_apply_kv(&cfg, "vocoder", "plugin", "/tmp/evil.so"), 1);
	T_EQ(config_apply_kv(&cfg, "vocoder", "backend", "hardware"), 1);
	T_EQ(cfg.vocoder.prefer[0], VOC_SOFTWARE);
	T_EQ(cfg.vocoder.prefer[1], VOC_NONE);
	T_CHECK(!strcmp(cfg.vocoder.plugin, SMARTSPOT_VOCODER_DEFAULT_PLUGIN));
	/* ...while other sections still apply that way */
	T_EQ(config_apply_kv(&cfg, "node", "callsign", "T3ST"), 0);

	return t_done("test_config");
}
