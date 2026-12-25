/* test_apply.c — src/apply.c: what a saved change of the links takes, and when.
 *
 * Real configuration files through the real parser (src/config.c), the two small files in a
 * directory of its own, and a clock that the test turns. No radio, no network, no waiting. */
#include "../vocoder/t.h"
#include "../../src/apply.h"
#include "../../src/log.h"

#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <utime.h>

#define SECRET "not-a-real-key-1"

/* With an alias line in each link that had them, and a linger_sec in each that had that: a unit set up before those were
 * retired has them until the setup service takes them out (retire.py), and they are read by nothing. */
static const char BASE[] =
	"[node]\ncallsign = Q0XYZ\nsysop = Rig\nlocation = Nowhere\nlatitude = 1.5\nlongitude = 2.5\n"
	"locator = JJ00AA\ncert_email = rig@example.org\ndefault_call = 7 91\nlinger_sec = 30\n"
	"[reflector]\ndomain = one.example\nauth_mode = authkey\nauth_key = " SECRET "\nusername = Q0AAA\n"
	"default_tg = 91\nmonitor_tgs = 92,93\nstate_dir = /tmp/pki\nalias = 91 Ninety-one\n"
	"[reflector2]\nhost = two.example\nauth_mode = authkey\nauth_key = not-a-real-key-2\nalias = 5 Five\n"
	"[brandmeister]\nenabled = true\nradio_id = 1234567\npassphrase = not-a-real-key-3\ndefault_tg = 91\nalias = 91 World\nlinger_sec = 30\n"
	"[allstar]\nenabled = true\nnode = 2000\n"
	"[dstar]\nenabled = true\nhost = dcs.example\nalias = 2 Bee\nlinger_sec = 0\n"
	"[echolink]\nenabled = true\ncallsign = Q0XYZ-L\npassword = not-a-real-key-4\nalias = 61 Q0REP-R Rep\nlinger_sec = 30\n"
	"[fusion]\nenabled = true\nhost = ysf.example\nalias = 10 Ten\nlinger_sec = 45\n"
	"[slots]\n1 = svxlink\n2 = brandmeister\n3 = allstar\n4 = svxlink2\n5 = dstar\n6 = echolink\n7 = svxlink\n8 = fusion\n9 = none\n"
	"[radio.main]\nserial_port = /dev/null\nfreq_tx = 430.1000\nfreq_rx = 430.1000\nsmeter_rssi_lo = 70\n"
	"[audio]\nalsa_device = hw:0\nauto_duck_pct = 20\nroger_beep = false\ntrim_end_ms = 100\n"
	"[dtmf]\nenabled = true\ncode.2 = parrot\n"
	"[control]\nenabled = true\nbind = 127.0.0.1:9999\nusername = hotspot\npassword = not-a-real-key-5\n"
	"[vocoder]\nbackend = software\n"
	"[log]\nlevel = info\n";

static char dir[200], conf[300], marker[300], status_[300];
static uint64_t now_ = 1000;

/* ---- files -------------------------------------------------------------------------------- */

static void put(const char *path, const char *text)
{
	char tmp[320];
	snprintf(tmp, sizeof tmp, "%s.put", path);
	FILE *f = fopen(tmp, "w");
	if (!f || fputs(text, f) < 0 || fclose(f) != 0 || rename(tmp, path) != 0) {
		fprintf(stderr, "cannot write %s: %s\n", path, strerror(errno));
		exit(2);
	}
}

static const char *get(const char *path)
{
	static char b[4096];
	FILE *f = fopen(path, "r");
	size_t n = f ? fread(b, 1, sizeof b - 1, f) : 0;
	if (f) fclose(f);
	b[n] = '\0';
	return b;
}

static bool says(const char *line)           /* the status file has this line */
{
	char want[300];
	snprintf(want, sizeof want, "\n%s\n", line);
	char all[4200];
	snprintf(all, sizeof all, "\n%s", get(status_));
	return strstr(all, want) != NULL;
}
#define SAYS(l) T_CHECK_MSG(says(l), "the status is:\n%s", get(status_))

static char *with(const char *more)          /* the configuration, and lines behind it: the last one counts */
{
	static char b[8192];
	snprintf(b, sizeof b, "%s%s", BASE, more ? more : "");
	return b;
}

/* What config_load says of a file with this in it. */
static int loads(const char *text)
{
	config_t *c = calloc(1, sizeof *c);
	char p[300];
	snprintf(p, sizeof p, "%s/one", dir);
	put(p, text);
	config_defaults(c);
	int rc = config_load(c, p);
	free(c);
	return rc;
}

/* The text without the alias lines of the links, and without their linger_sec (the one of [node] is another thing). */
static const char *without_the_retired(const char *text)
{
	static char b[8192];
	size_t o = 0;
	bool node = false;
	for (const char *p = text; *p;) {
		const char *e = strchr(p, '\n');
		size_t n = e ? (size_t)(e - p) + 1 : strlen(p);
		if (*p == '[') node = strncmp(p, "[node]", 6) == 0;
		bool gone = strncmp(p, "alias = ", 8) == 0 || (!node && strncmp(p, "linger_sec = ", 13) == 0);
		if (!gone && o + n < sizeof b) { memcpy(b + o, p, n); o += n; }
		p += n;
	}
	b[o] = '\0';
	return b;
}

static config_t *load(const char *text)
{
	config_t *c = malloc(sizeof *c);
	char p[300];
	snprintf(p, sizeof p, "%s/one", dir);
	put(p, text);
	config_defaults(c);
	if (config_load(c, p) != 0) { fprintf(stderr, "the test's own configuration is wrong\n"); t_log_dump(); exit(2); }
	return c;
}

/* ---- what a change takes ------------------------------------------------------------------- */

static apply_diff_t takes(const char *more)
{
	config_t *a = load(with(NULL)), *b = load(with(more));
	apply_diff_t d = apply_diff(a, a, b);
	free(a); free(b);
	return d;
}

static const char *name(apply_diff_t d)
{
	static const char *const n[] = { "same", "live", "restart", "other" };
	return n[d];
}
#define TAKES(more, want) do { apply_diff_t d_ = takes(more); \
	T_CHECK_MSG(d_ == (want), "'%s' takes %s, not %s", (more), name(d_), name(want)); } while (0)

/* Every key that the Links tab can write, with a value that BASE does not have: the same list as KINDS and
 * NODE in image/setup/smartspot_setup/links.py (image/tests/test_apply.py compares the two). */
static const struct { const char *kind, *key, *value; } KEYS[] = {
	{ "svxlink", "name", "Other" },           { "svxlink", "domain", "other.example" },
	{ "svxlink", "host", "other.example" },   { "svxlink", "port", "5301" },
	{ "svxlink", "username", "Q0BBB" },       { "svxlink", "auth_mode", "cert" },
	{ "svxlink", "auth_key", "not-a-real-key-9" }, { "svxlink", "default_tg", "77" },
	{ "svxlink", "monitor_tgs", "78+" },      { "svxlink", "state_dir", "/var/lib/smartspotd/other" },
	{ "brandmeister", "enabled", "" },        { "brandmeister", "callsign", "Q0BBB" },
	{ "brandmeister", "radio_id", "7654321" }, { "brandmeister", "node", "765432101" },
	{ "brandmeister", "passphrase", "not-a-real-key-9" }, { "brandmeister", "master_host", "other.example" },
	{ "brandmeister", "master_port", "62032" }, { "brandmeister", "color_code", "3" },
	{ "brandmeister", "slot", "1" },          { "brandmeister", "power", "2" },
	{ "brandmeister", "description", "Other" }, { "brandmeister", "url", "https://other.example" },
	{ "brandmeister", "default_tg", "77" },   { "brandmeister", "monitor_tgs", "78" },
	{ "brandmeister", "tx_level", "90" },
	{ "allstar", "enabled", "" },             { "allstar", "node", "2001" },
	{ "allstar", "callsign", "Q0BBB" },       { "allstar", "password", "not-a-real-key-9" },
	{ "allstar", "register_host", "other.example" }, { "allstar", "register_port", "4570" },
	{ "allstar", "bind_port", "4571" },       { "allstar", "default_node", "2002" },
	{ "dstar", "enabled", "" },               { "dstar", "host", "other.example" },
	{ "dstar", "port", "30052" },             { "dstar", "reflector", "DCS012" },
	{ "dstar", "module", "C" },               { "dstar", "local_module", "C" },
	{ "dstar", "callsign", "Q0BBB" },         { "dstar", "my_suffix", "OTHR" },
	{ "dstar", "default_tg", "3" },           { "dstar", "tx_level", "90" },
	{ "echolink", "enabled", "" },            { "echolink", "callsign", "Q0BBB-L" },
	{ "echolink", "password", "not-a-real-key-9" }, { "echolink", "name", "Other" },
	{ "echolink", "description", "Other" },   { "echolink", "directory_host", "other.example" },
	{ "echolink", "directory_port", "5201" }, { "echolink", "bind_port", "5298" },
	{ "echolink", "allow_inbound", "false" }, { "echolink", "default_call", "Q0REP-R" },
	{ "fusion", "enabled", "" },              { "fusion", "host", "other.example" },
	{ "fusion", "port", "42001" },            { "fusion", "callsign", "Q0BBB" },
	{ "fusion", "name", "Other" },            { "fusion", "default_tg", "0" },
	{ "fusion", "monitor_tgs", "78" },        { "fusion", "tx_level", "90" },
	{ "node", "cert_email", "other@example.org" }, { "node", "sysop", "Other" },
	{ "node", "location", "Elsewhere" },      { "node", "latitude", "-1.5" },
	{ "node", "longitude", "-2.5" },          { "node", "locator", "II99XX" },
	{ "node", "linger_sec", "31" },
};

static void test_every_setting_of_the_links(void)
{
	T_CASE("every setting of the links: a new start when the network is on, the tables when it is off");
	for (size_t i = 0; i < sizeof KEYS / sizeof KEYS[0]; i++) {
		const char *kind = KEYS[i].kind, *key = KEYS[i].key;
		char on[40], off[160], line[300];
		bool switches = !strcmp(key, "enabled") ||
		                (!strcmp(kind, "svxlink") && (!strcmp(key, "domain") || !strcmp(key, "host")));
		snprintf(on, sizeof on, "%s", !strcmp(kind, "svxlink") ? "reflector" : kind);
		snprintf(line, sizeof line, "[%s]\n%s = %s\n", on, key, !strcmp(key, "enabled") ? "false" : KEYS[i].value);
		TAKES(line, !strcmp(kind, "node") && !strcmp(key, "linger_sec") ? APPLY_LIVE : APPLY_RESTART);   /* (read as the engine goes) */
		if (!strcmp(kind, "node"))
			continue;
		/* the same key of a network that is off, before and after */
		config_t *a, *b;
		if (!strcmp(kind, "svxlink") || !strcmp(kind, "dstar") || !strcmp(kind, "fusion")) {
			snprintf(off, sizeof off, "[%s10]\n", !strcmp(kind, "svxlink") ? "reflector" : kind);
		} else {
			snprintf(off, sizeof off, "[%s]\nenabled = false\n", kind);
		}
		a = load(with(off));
		snprintf(line, sizeof line, "%s%s = %s\n", off, key, !strcmp(key, "enabled") ? "true" :
		         !strcmp(key, "auth_mode") ? "authkey" : KEYS[i].value);
		b = load(with(line));
		apply_diff_t d = apply_diff(a, a, b);
		T_CHECK_MSG(d == (switches ? APPLY_RESTART : APPLY_LIVE), "%s.%s of a network that is off takes %s", kind, key, name(d));
		free(a); free(b);
	}
}

static void test_tables(void)
{
	T_CASE("the aliases of the links are retired: an alias line is read by nothing, and a change of one is no change");
	TAKES("", APPLY_SAME);
	TAKES("[reflector]\nalias = 92 Ninety-two\n", APPLY_SAME);
	TAKES("[reflector2]\nalias = 6 Six\n", APPLY_SAME);
	TAKES("[reflector9]\nalias = 6 Six\n", APPLY_SAME);
	TAKES("[brandmeister]\nalias = 92 Ninety-two\n", APPLY_SAME);
	TAKES("[dstar]\nalias = 3 See\n", APPLY_SAME);
	TAKES("[fusion]\nalias = 11 Eleven\n", APPLY_SAME);
	TAKES("[echolink]\nalias = 62 Q0REP-L Other\n", APPLY_SAME);
	TAKES("[echolink]\nenabled = false\n", APPLY_RESTART);
	{
		config_t *a = load(with("[echolink]\nenabled = false\n"));
		config_t *b = load(with("[echolink]\nenabled = false\nalias = 62 Q0REP-L Other\n"));
		T_EQ(apply_diff(a, a, b), APPLY_SAME);
		free(a); free(b);
	}
	{
		config_t *a = load(with(NULL)), *b = load(without_the_retired(with(NULL)));
		T_CHECK_MSG(memcmp(a, b, sizeof *a) == 0, "a file with its aliases and lingers is read as another one than without them");
		T_EQ(b->node.linger_sec, 30);
		free(a); free(b);
	}
	T_CASE("also one that could not be read before, or more of them than there could be");
	static const char *const odd[] = {
		"[echolink]\nalias = not a code\n", "[reflector]\nalias = \n", "[dstar]\nalias = Bee\n", "[fusion3]\nalias = x 11\n",
	};
	for (size_t i = 0; i < sizeof odd / sizeof odd[0]; i++) {
		T_CHECK_MSG(loads(with(odd[i])) == 0, "%s", odd[i]);
		if (loads(with(odd[i])) == 0) TAKES(odd[i], APPLY_SAME);
	}
	{
		static char many[4096];
		int o = snprintf(many, sizeof many, "[brandmeister]\n");
		for (int k = 0; k < 40; k++) o += snprintf(many + o, sizeof many - (size_t)o, "alias = %d Talkgroup %d\n", 100 + k, 100 + k);
		T_CHECK(loads(with(many)) == 0);
		if (loads(with(many)) == 0) TAKES(many, APPLY_SAME);
	}
	T_CASE("an alias in a section that never had one is a key nobody knows, as before; and set_config does not take one");
	TAKES("[allstar]\nalias = 5 Never\n", APPLY_SAME);
	{
		config_t *c = load(with(NULL));
		static const char *const at[] = { "reflector", "reflector2", "brandmeister", "dstar", "dstar4", "echolink", "fusion", "fusion10" };
		for (size_t i = 0; i < sizeof at / sizeof at[0]; i++)
			T_CHECK_MSG(config_apply_kv(c, at[i], "alias", "61 Q0REP-R Rep") == 1, "[%s] alias is taken", at[i]);
		free(c);
	}

	T_CASE("so is a link's own linger_sec: read by nothing, whatever it says, and no change; set_config does not take one");
	static const char *const had[] = { "brandmeister", "dstar", "dstar4", "echolink", "fusion", "fusion10", "ysf3" };
	static const char *const said[] = { "31", "0", "-1", "", "abc", "99999999999" };
	for (size_t i = 0; i < sizeof had / sizeof had[0]; i++) {
		char line[80];
		for (size_t k = 0; k < sizeof said / sizeof said[0]; k++) {
			snprintf(line, sizeof line, "[%s]\nlinger_sec = %s\n", had[i], said[k]);
			TAKES(line, APPLY_SAME);
		}
		config_t *c = load(with(NULL));
		T_CHECK_MSG(config_apply_kv(c, had[i], "linger_sec", "31") == 1, "[%s] linger_sec is taken", had[i]);
		T_EQ(c->node.linger_sec, 30);
		T_EQ(config_apply_kv(c, "node", "linger_sec", "31"), 0);        /* the one that counts, as ever */
		T_EQ(c->node.linger_sec, 31);
		free(c);
	}
	{	/* BrandMeister's below 1 kept the program of before from starting (config_validate) */
		config_t *a = load(with("[brandmeister]\nlinger_sec = 0\n")), *b = load(with(NULL));
		T_EQ(config_validate(b, 0), 0);
		T_EQ(config_validate(a, 0), 0);
		free(a); free(b);
	}

	T_CASE("the slot map is taken over as it is");
	TAKES("[slots]\n1 = svxlink\n", APPLY_SAME);
	TAKES("[slots]\n1 = svxlink +\n", APPLY_LIVE);
	TAKES("[slots]\n9 = svxlink2\n", APPLY_LIVE);
	TAKES("[slots]\n0 = fusion\n2 = none\n", APPLY_LIVE);
	TAKES("[slots]\n7 = svxlink2\n", APPLY_RESTART);            /* default_call = 7 91: the home of this program */
	TAKES("[slots]\n1 = svxlink +\n[node]\nsysop = Other\n", APPLY_RESTART);    /* the most that any part takes */
}

static void test_other_settings(void)
{
	T_CASE("settings that are not links are never taken over by a change of the links");
	static const char *const other[] = {
		"[radio.main]\nfreq_tx = 431.0000\n", "[radio.main]\nfreq_rx = 431.0000\n", "[radio.main]\nctcss_tx = 88.5\n",
		"[radio.main]\nsquelch = 2\n", "[radio.main]\ntx_delay_ms = 10\n", "[radio.main]\nserial_port = /dev/zero\n",
		"[radio.main]\nsmeter_rssi_lo = 71\n", "[radio.second]\nserial_port = /dev/zero\n",
		"[audio]\nalsa_device = hw:1\n", "[audio]\ncapture_pct = 55\n", "[audio]\nheadphone_pct = 55\n", "[audio]\nannounce_mode = cw\n",
		"[audio]\nauto_duck_pct = 21\n", "[audio]\nauto_duck = false\n", "[audio]\nroger_beep = true\n",
		"[audio]\nroger_beep_min_sec = 9\n", "[audio]\ntrim_end_ms = 101\n", "[audio]\noutput_delay_ms = 321\n",
		"[node]\ncallsign = Q0ZZZ\n", "[node]\ndefault_call = 1 91\n", "[node]\ndefault_call = 7 92\n",
		"[node]\nannounce_remote_call = true\n", "[dtmf]\nenabled = false\n", "[dtmf]\ncode.3 = speak_ip\n", "[gpio]\nchip = /dev/gpiochip9\n",
		"[control]\nbind = 0.0.0.0:9999\n", "[control]\nenabled = false\n", "[control]\nusername = other\n", "[control]\npassword = other\n",
		"[control]\nweb_root = /tmp\n", "[vocoder]\nbackend = hardware\n", "[vocoder]\nplugin = /tmp/x.so\n", "[log]\nlevel = debug\n",
	};
	for (size_t i = 0; i < sizeof other / sizeof other[0]; i++) {
		char both[400];
		TAKES(other[i], APPLY_OTHER);
		snprintf(both, sizeof both, "[reflector]\nusername = Q0BBB\n%s", other[i]);      /* nor together with one */
		TAKES(both, APPLY_OTHER);
	}
}

/* A link that is new has the TX level of 100 the Links page gives it (KINDS in links.py), also where the file says nothing of
 * it; a link that says otherwise keeps what it says, 0 too (the backends take a TX level of 0 for 100). How long a selection
 * stays is no link's: it is [node] linger_sec, 10 seconds when nobody said otherwise. */
static void test_a_new_link(void)
{
	T_CASE("a new link: TX level 100, as the Links page has it; what a file says stays");
	config_t *c = load("[node]\ncallsign = Q0XYZ\n[dstar3]\nhost = dcs.example\n[fusion2]\nhost = ysf.example\n[echolink]\nenabled = true\n");
	for (int i = 0; i < CFG_MAX_DSTAR; i++) {
		T_CHECK_MSG(c->dstar[i].tx_level == 100, "dstar %d: %d", i, c->dstar[i].tx_level);
	}
	for (int i = 0; i < CFG_MAX_YSF; i++) {
		T_CHECK_MSG(c->ysf[i].tx_level == 100, "fusion %d: %d", i, c->ysf[i].tx_level);
	}
	T_EQ(c->brandmeister.tx_level, 100);
	T_EQ(c->node.linger_sec, 10);
	free(c);
	c = load("[node]\ncallsign = Q0XYZ\n[dstar]\ntx_level = 80\nlinger_sec = 5\n[dstar2]\ntx_level = 0\nlinger_sec = 0\n"
	         "[fusion]\ntx_level = 0\nlinger_sec = 0\n[fusion2]\ntx_level = 120\nlinger_sec = 45\n[echolink]\nlinger_sec = 0\n"
	         "[brandmeister]\ntx_level = 70\nlinger_sec = 0\n");
	T_EQ(c->dstar[0].tx_level, 80);
	T_EQ(c->dstar[1].tx_level, 0);
	T_EQ(c->dstar[2].tx_level, 100);
	T_EQ(c->ysf[0].tx_level, 0);
	T_EQ(c->ysf[1].tx_level, 120);
	T_EQ(c->brandmeister.tx_level, 70);
	T_EQ(c->node.linger_sec, 10);           /* and no link's linger_sec is taken for it */
	free(c);
}

/* [node] linger_sec: on the Links page (the file alone), or by the daemon's own dashboard login (memory and file). */
static void test_the_time_in_focus(void)
{
	T_CASE("how long a selection stays in focus is taken over as it runs; what counts is the file");
	TAKES("[node]\nlinger_sec = 30\n", APPLY_SAME);             /* as BASE has it */
	TAKES("[node]\nlinger_sec = 10\n", APPLY_LIVE);
	TAKES("[node]\nlinger_sec = 0\n", APPLY_LIVE);
	TAKES("[node]\nlinger_sec = 10\n[reflector]\nalias = 92 Ninety-two\n", APPLY_LIVE);
	TAKES("[node]\nlinger_sec = 10\n[reflector]\nusername = Q0BBB\n", APPLY_RESTART);      /* with one that needs it */
	TAKES("[node]\nlinger_sec = 10\n[audio]\nti_lo_gain = 9\n", APPLY_OTHER);              /* and not past one nobody saved here */
	static const struct { const char *mine, *file; apply_diff_t takes; } at[] = {
		{ "12", "12", APPLY_SAME }, { "12", "30", APPLY_LIVE }, { "12", "13", APPLY_LIVE }, { "30", "12", APPLY_LIVE },
	};
	for (size_t i = 0; i < sizeof at / sizeof at[0]; i++) {
		char m[60], f[60];
		snprintf(m, sizeof m, "[node]\nlinger_sec = %s\n", at[i].mine);
		snprintf(f, sizeof f, "[node]\nlinger_sec = %s\n", at[i].file);
		config_t *a = load(with(NULL)), *mem = load(with(m)), *b = load(with(f));
		apply_diff_t d = apply_diff(a, mem, b);
		T_CHECK_MSG(d == at[i].takes, "%s in memory and %s in the file takes %s", at[i].mine, at[i].file, name(d));
		free(a); free(mem); free(b);
	}

	T_CASE("a file without it has the ten seconds of the program");
	char none[8192];
	snprintf(none, sizeof none, "%s", with(NULL));
	char *p = strstr(none, "linger_sec = 30\n");
	T_CHECK(p != NULL);
	if (p) memmove(p, p + 16, strlen(p + 16) + 1);
	config_t *c = load(none);
	T_EQ(c->node.linger_sec, 10);
	free(c);
}

/* The daemon's own dashboard login changes a few settings in the file and in memory at once. */
static void test_tuned(void)
{
	T_CASE("a setting that the daemon itself changed while it runs does not stand in the way");
	static const char *const tuned[][2] = {
		{ "[audio]\nauto_duck = true\n", "[audio]\nauto_duck = false\n" },
		{ "[audio]\nauto_duck_pct = 33\n", "[audio]\nauto_duck_pct = 34\n" },
		{ "[audio]\nroger_beep = true\n", NULL },
		{ "[audio]\nroger_beep_min_sec = 8\n", "[audio]\nroger_beep_min_sec = 9\n" },
		{ "[audio]\ntrim_end_ms = 140\n", "[audio]\ntrim_end_ms = 141\n" },
		{ "[control]\nusername = someone\n", "[control]\nusername = another\n" },
		{ "[control]\npassword = something\n", "[control]\npassword = anything\n" },
		{ "[radio.main]\nsmeter_notenna2 = false\n", NULL },
		{ "[radio.main]\nsmeter_rssi_lo = 60\n", "[radio.main]\nsmeter_rssi_lo = 61\n" },
		{ "[radio.main]\nsmeter_rssi_hi = 110\n", "[radio.main]\nsmeter_rssi_hi = 111\n" },
		/* the Radio page of the setup pages: all that image/setup/smartspot_setup/radio.py ever writes */
		{ "[radio.main]\nfreq_rx = 433.5000\n", "[radio.main]\nfreq_rx = 433.5125\n" },
		{ "[radio.main]\nfreq_tx = 438.0000\n", "[radio.main]\nfreq_tx = 438.0125\n" },
		{ "[radio.main]\nbandwidth = 0\n", NULL },
		{ "[radio.main]\nctcss_tx = 77.0\n", "[radio.main]\nctcss_tx = 88.5\n" },
		{ "[radio.main]\nband = uhf\n", "[radio.main]\nband = vhf\n" },
		{ "[radio.main]\nband = vhf\nfreq_rx = 145.5000\nfreq_tx = 145.5000\n", "[radio.main]\nband = uhf\nfreq_rx = 145.5000\nfreq_tx = 145.5000\n" },
		{ "[radio.main]\nfreq_rx = 433.456250\nfreq_tx = 438.006250\nbandwidth = 0\nctcss_tx = 67.0\n", "[radio.main]\nfreq_rx = 433.456250\nctcss_tx = 71.9\n" },
		{ "[audio]\ncapture_pct = 41\n", "[audio]\ncapture_pct = 42\n" },
		{ "[audio]\nheadphone_pct = 60\n", "[audio]\nheadphone_pct = 61\n" },
		{ "[audio]\nti_input = 40\n", "[audio]\nti_input = 41\n" },
		{ "[audio]\nti_lo_gain = 9\n", "[audio]\nti_lo_gain = 10\n" },
		/* the CTCSS page: all that radio.py writes for it */
		{ "[ctcss]\nmap = off\n", NULL },
		{ "[ctcss]\nannounce = off\n", NULL },
		{ "[ctcss]\nannounce_follow = on\n", NULL },
		{ "[ctcss]\nannounce_tone = 77.0\n", "[ctcss]\nannounce_tone = none\n" },
		{ "[ctcss]\ntone.88.5 = svxlink 8\n", "[ctcss]\ntone.88.5 = svxlink 9\n" },
		{ "[ctcss]\nmap = on\nannounce = on\nannounce_tone = radio\ntone.88.5 = svxlink 8\ntone.100.0 = brandmeister 206\n", "[ctcss]\ntone.100.0 = brandmeister 206\n" },
	};
	for (size_t i = 0; i < sizeof tuned / sizeof tuned[0]; i++) {
		char more[300];
		config_t *a = load(with(NULL)), *live = load(with(tuned[i][0])), *b = load(with(tuned[i][0]));
		T_CHECK_MSG(apply_diff(a, live, b) == APPLY_SAME, "%s", tuned[i][0]);
		free(b);
		snprintf(more, sizeof more, "%s[reflector]\nusername = Q0BBB\n", tuned[i][0]);
		b = load(with(more));
		T_CHECK_MSG(apply_diff(a, live, b) == APPLY_RESTART, "%s", tuned[i][0]);
		free(b);
		b = load(with(NULL));                      /* as it was at the start: that is what it was started with */
		T_CHECK_MSG(apply_diff(a, live, b) == APPLY_SAME, "%s", tuned[i][0]);
		free(b);
		if (tuned[i][1]) {                         /* somebody else wrote a third value */
			b = load(with(tuned[i][1]));
			T_CHECK_MSG(apply_diff(a, live, b) == APPLY_OTHER, "%s", tuned[i][1]);
			free(b);
		}
		free(a); free(live);
	}

	T_CASE("nor does the converter's volume of a file from before: it runs on 125 whatever that says, and a restore writes that");
	{
		static const char old[] = "[audio]\nti_output_max = 139\nti_output = 139\n", put[] = "[audio]\nti_output_max = 139\nti_output = 125\nti_lo_gain = 6\n";
		config_t *a = load(with(old)), *live = load(with(old));
		T_EQ(a->audio.ti_output, 139);
		live->audio.ti_output = 125;                    /* levels_start(), after the file was read (main.c) */
		static const struct { const char *file; apply_diff_t takes; } at[] = {
			{ old, APPLY_SAME }, { put, APPLY_SAME }, { "[audio]\nti_output_max = 139\nti_output = 104\n", APPLY_OTHER },
			{ "[audio]\nti_output_max = 139\nti_output = 125\n[reflector]\nusername = Q0BBB\n", APPLY_RESTART },
		};
		for (size_t i = 0; i < sizeof at / sizeof at[0]; i++) {
			config_t *b = load(with(at[i].file));
			T_CHECK_MSG(apply_diff(a, live, b) == at[i].takes, "%s", at[i].file);
			free(b);
		}
		free(a); free(live);
	}

	T_CASE("nor does the first frequency of a radio that had none in the file");
	{
		char none[8192], set[8400];
		snprintf(none, sizeof none, "%s", with(NULL));
		char *p = strstr(none, "freq_tx = "), *q = p ? strstr(p, "smeter_rssi_lo") : NULL;
		T_CHECK(p && q);
		if (p && q) memmove(p, q, strlen(q) + 1);
		config_t *a = load(none);
		T_CHECK(!a->radios[0].freq_tx_explicit && !a->radios[0].freq_rx_explicit);
		snprintf(set, sizeof set, "%s[radio.main]\nfreq_rx = 433.5000\nfreq_tx = 433.5000\n", none);
		config_t *live = load(set), *b = load(set);
		T_CHECK(apply_diff(a, live, b) == APPLY_SAME);
		free(a); free(live); free(b);
	}

	T_CASE("what the Radio page cannot set waits for a start by hand, also right behind what it can");
	static const char *const by_hand[] = {
		"[audio]\noutput_test = on\n", "[audio]\nvoice_gate = off\n", "[audio]\nti_output_max = 120\n", "[audio]\nti_output_max = 145\n",
		"[radio.main]\nsquelch = 3\n", "[radio.main]\nctcss_rx = 77.0\n", "[radio.main]\nfreq_max = 439.0\n",
		"[ctcss]\nsoftware = off\n", "[ctcss]\nlevel_db = -20\n",
	};
	for (size_t i = 0; i < sizeof by_hand / sizeof by_hand[0]; i++) {
		static const char set[] = "[radio.main]\nfreq_rx = 433.5000\n[audio]\nti_lo_gain = 9\n";
		char more[300];
		snprintf(more, sizeof more, "%s[reflector]\nusername = Q0BBB\n%s", set, by_hand[i]);
		config_t *a = load(with(NULL)), *live = load(with(set)), *b = load(with(more));
		T_CHECK_MSG(apply_diff(a, live, b) == APPLY_OTHER, "%s", by_hand[i]);
		free(a); free(live); free(b);
	}

	T_CASE("the list of those settings is the one of src/control.c");
	const char *path = getenv("T_CONTROL_C");
	FILE *f = path ? fopen(path, "r") : NULL;
	T_CHECK_MSG(f != NULL, "T_CONTROL_C names src/control.c");
	if (f) {
		char line[1024];
		int live = 0;
		while (fgets(line, sizeof line, f))
			for (const char *p = line; (p = strstr(p, "*live = true")) != NULL; p++)
				live++;
		fclose(f);
		T_EQ(live, 9);     /* another one? then take_tuned() in src/apply.c needs it too, and the table above */
	}
}

/* ---- the program's side -------------------------------------------------------------------------- */

static config_t *live;

static apply_t *begin(const char *text, const char *word)
{
	put(conf, text);
	if (word) { char w[80]; snprintf(w, sizeof w, "%s\n", word); put(marker, w); }
	apply_t *a = apply_new(marker, dir);
	if (!a) { fprintf(stderr, "apply_new\n"); exit(2); }
	free(live);
	live = malloc(sizeof *live);
	config_defaults(live);
	if (config_load(live, conf) != 0) { t_log_dump(); exit(2); }
	apply_loaded(a, live);
	return a;
}

/* Turn the clock, a tenth of a second a turn, until there is something to do or the time is over. */
static int took;
static apply_todo_t run(apply_t *a, const char *busy, int ms)
{
	for (took = 0; took < ms; took += 100) {
		now_ += 100;
		apply_todo_t t = apply_tick(a, live, busy, now_);
		if (t != APPLY_NOTHING) return t;
	}
	return APPLY_NOTHING;
}

static void fresh(void)
{
	unlink(marker);
	unlink(status_);
	t_log_reset();
}

static void save(const char *text, const char *word)         /* as the controller does: the file, then the word */
{
	char w[80];
	put(conf, text);
	snprintf(w, sizeof w, "%s\n", word);
	put(marker, w);
}

static void test_nothing_to_do(void)
{
	T_CASE("without the variable there is nothing here");
	T_CHECK(apply_new(NULL, dir) == NULL);
	T_CHECK(apply_new("", dir) == NULL);
	T_EQ(t_log_count("links:"), 0);
	T_CHECK(apply_new("links.saved", dir) == NULL);
	T_CHECK(apply_new(marker, NULL) == NULL);
	T_CHECK(apply_new(marker, "run") == NULL);
	T_CHECK(apply_new(marker, "/run/a:/run/b") == NULL);
	T_EQ(t_log_count_level(LOG_WARN, "a saved change waits for the next start"), 4);
	T_EQ(apply_tick(NULL, NULL, NULL, 5), APPLY_NOTHING);
	T_CHECK(apply_resumed(NULL) == NULL);
	apply_loaded(NULL, NULL);
	apply_free(NULL);

	T_CASE("nothing saved: nothing to do, whatever happens to the file");
	fresh();
	apply_t *a = begin(with(NULL), NULL);
	SAYS("state=starting");
	SAYS("active=");
	T_EQ(run(a, NULL, 19000), APPLY_NOTHING);
	SAYS("state=starting");
	T_EQ(run(a, NULL, 3000), APPLY_NOTHING);
	SAYS("state=running");
	put(conf, with("[reflector]\nusername = Q0BBB\n"));      /* edited by hand */
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	SAYS("state=running");
	SAYS("why=");
	char pid[40];
	snprintf(pid, sizeof pid, "pid=%ld", (long)getpid());
	SAYS(pid);
	struct stat st;
	T_CHECK(stat(status_, &st) == 0 && (st.st_mode & 07777) == 0644);
	apply_free(a);
}

static void test_a_delay_that_is_saved(void)
{
	T_CASE("a saved time in focus: in use after the few seconds in which more may follow, whoever is talking, and nothing is started for it");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	T_EQ(run(a, NULL, 25000), APPLY_NOTHING);
	T_EQ(live->node.linger_sec, 30);
	save(with("[node]\nlinger_sec = 10\n"), "two");
	T_EQ(run(a, "receiving", 4000), APPLY_NOTHING);
	SAYS("state=waiting"); SAYS("why=settling");
	T_EQ(live->node.linger_sec, 30);
	T_EQ(run(a, "receiving", 10000), APPLY_TABLES);
	T_EQ(live->node.linger_sec, 10);
	SAYS("state=running"); SAYS("active=two"); SAYS("wanted=two");
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	put(conf, with("[node]\nlinger_sec = 11\n"));             /* by hand, and nobody said so */
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	T_EQ(live->node.linger_sec, 10);
	save(with("[node]\nlinger_sec = 12\n[reflector]\nalias = 92 Ninety-two\n"), "three");
	T_EQ(run(a, NULL, 10000), APPLY_TABLES);                  /* with the next one that is */
	T_EQ(live->node.linger_sec, 12);
	apply_free(a);
}

static void test_restart(void)
{
	T_CASE("a saved login: once, when nothing has been going on for a while");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	SAYS("active=one");
	T_EQ(run(a, NULL, 25000), APPLY_NOTHING);
	SAYS("state=running");
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, NULL, 4000), APPLY_NOTHING);                  /* more may follow */
	SAYS("wanted=two"); SAYS("active=one"); SAYS("state=waiting"); SAYS("why=settling");
	T_EQ(run(a, "receiving", 60000), APPLY_NOTHING);
	SAYS("state=waiting"); SAYS("why=receiving"); SAYS("active=one");
	T_EQ(run(a, "quiet", 60000), APPLY_NOTHING);
	SAYS("why=quiet");
	T_EQ(run(a, NULL, 1900), APPLY_NOTHING);                  /* not at the first quiet moment */
	T_EQ(run(a, "receiving", 100), APPLY_NOTHING);
	T_EQ(run(a, NULL, 1900), APPLY_NOTHING);
	T_EQ(run(a, NULL, 1000), APPLY_LEAVE);
	T_CHECK(took <= 300);
	apply_note_t n = { .link = "svxlink2", .name = "two.example", .tg = 5, .locked = true };
	T_CHECK(apply_leave(a, &n));
	SAYS("state=leaving"); SAYS("quiet=1"); SAYS("link=svxlink2"); SAYS("name=two.example"); SAYS("tg=5"); SAYS("call="); SAYS("locked=1");
	apply_free(a);

	T_CASE("the start after that knows it, and only that one");
	a = begin(get(conf), NULL);
	const apply_note_t *r = apply_resumed(a);
	T_CHECK(r != NULL);
	if (r) {
		T_CHECK(!strcmp(r->link, "svxlink2") && !strcmp(r->name, "two.example") && r->tg == 5 && !r->call[0] && !r->home && r->locked);
		T_CHECK(!strcmp(live->reflector[0].username, "Q0BBB"));
	}
	SAYS("active=two"); SAYS("wanted=two"); SAYS("state=starting"); SAYS("quiet=1");
	T_EQ(run(a, NULL, 19000), APPLY_NOTHING);
	SAYS("state=starting");
	apply_free(a);
	a = begin(get(conf), NULL);                               /* it did not last: the one after it is as quiet */
	T_CHECK(apply_resumed(a) != NULL);
	T_EQ(run(a, NULL, 22000), APPLY_NOTHING);
	SAYS("state=running"); SAYS("active=two");
	T_CHECK(!says("quiet=1"));
	T_CHECK(apply_resumed(a) == NULL);
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);                /* once */
	apply_free(a);
	a = begin(get(conf), NULL);
	T_CHECK(apply_resumed(a) == NULL);                        /* an ordinary start */
	apply_free(a);
}

static void test_together(void)
{
	T_CASE("saves that follow each other are one");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, NULL, 4000), APPLY_NOTHING);
	save(with("[reflector]\nusername = Q0CCC\n"), "three");
	T_EQ(run(a, NULL, 4500), APPLY_NOTHING);
	SAYS("wanted=three"); SAYS("why=settling");
	T_EQ(run(a, NULL, 5000), APPLY_LEAVE);
	apply_free(a);

	T_CASE("one that comes while another one waits for the channel is the one that counts");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, "sending", 20000), APPLY_NOTHING);
	save(with(NULL), "three");                                /* back as it was */
	T_EQ(run(a, "sending", 20000), APPLY_NOTHING);
	SAYS("active=three"); SAYS("state=running");
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);                 /* then there is nothing to start again for */
	apply_free(a);

	T_CASE("one that comes while the program starts waits until it runs");
	fresh();
	a = begin(with(NULL), "one");
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, NULL, 19500), APPLY_NOTHING);
	SAYS("state=starting"); SAYS("wanted=two"); SAYS("active=one");
	T_EQ(run(a, NULL, 10000), APPLY_LEAVE);
	apply_free(a);
}

static void test_taken_away(void)
{
	T_CASE("a word that is taken away takes its save back: nothing is started for it");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, "receiving", 20000), APPLY_NOTHING);
	SAYS("wanted=two"); SAYS("state=waiting");
	unlink(marker);
	T_EQ(run(a, "receiving", 1200), APPLY_NOTHING);
	SAYS("wanted=one"); SAYS("active=one"); SAYS("state=running"); SAYS("why=");
	T_EQ(run(a, NULL, 120000), APPLY_NOTHING);
	put(marker, "two\n");                                     /* said again, it counts again */
	T_EQ(run(a, NULL, 4500), APPLY_NOTHING);
	SAYS("wanted=two"); SAYS("state=waiting"); SAYS("why=settling");
	T_EQ(run(a, NULL, 5000), APPLY_LEAVE);
	apply_free(a);

	T_CASE("so does the first one there ever was, and one that came while the program started");
	fresh();
	a = begin(with(NULL), NULL);
	run(a, NULL, 5000);
	save(with("[reflector]\nusername = Q0BBB\n"), "one");
	T_EQ(run(a, NULL, 10000), APPLY_NOTHING);
	SAYS("wanted=one"); SAYS("active="); SAYS("state=starting");
	unlink(marker);
	T_EQ(run(a, NULL, 1200), APPLY_NOTHING);
	SAYS("wanted="); SAYS("state=starting");
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	SAYS("wanted="); SAYS("state=running");
	apply_free(a);

	T_CASE("a word that cannot be read is not one that was taken away");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, "receiving", 20000), APPLY_NOTHING);
	put(marker, "two words\n");
	T_EQ(run(a, "receiving", 20000), APPLY_NOTHING);
	SAYS("wanted=two"); SAYS("state=waiting");
	T_EQ(run(a, NULL, 5000), APPLY_LEAVE);
	apply_free(a);
}

static void test_live(void)
{
	T_CASE("slots and networks that are off: at once, also in the middle of an over; the alias lines with them are read by nothing");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	snprintf(live->reflector[0].username, sizeof live->reflector[0].username, "filled in");   /* as a start may do */
	live->brandmeister.enabled = false;                                                       /* its stick is gone */
	save(with("[reflector]\nalias = 92 Ninety-two\n[slots]\n9 = svxlink2 ++\n[reflector5]\nname = Five\n"
	          "[brandmeister]\nalias = 92 Two\n[fusion3]\ndefault_tg = 5\n"), "two");
	T_EQ(run(a, "receiving", 20000), APPLY_TABLES);
	T_CHECK(took >= 4900 && took <= 6500);
	SAYS("active=two"); SAYS("state=running"); SAYS("why=");
	T_CHECK(!strcmp(live->reflector[0].username, "filled in"));
	T_EQ(live->slots[9].type, SLOT_SVXLINK); T_EQ(live->slots[9].refl_index, 1); T_EQ(live->slots[9].priority, 2);
	T_CHECK(!strcmp(live->reflector[4].name, "Five"));
	T_EQ(live->ysf[2].default_tg, 5);
	T_CHECK(!live->brandmeister.enabled);
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);
	T_EQ(t_log_count("the saved change is in use"), 1);

	T_CASE("and what comes after that is compared with it");
	save(get(conf), "three");
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);
	SAYS("active=three");
	save(with("[reflector]\nusername = Q0BBB\n"), "four");
	T_EQ(run(a, NULL, 60000), APPLY_LEAVE);
	apply_free(a);
}

static void test_not_like_that(void)
{
	T_CASE("a file this program would not start with: it goes on as it is");
	fresh();
	apply_t *a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n[reflector3]\nhost = three.example\n"), "two");   /* no state_dir */
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	SAYS("state=refused"); SAYS("why=config"); SAYS("wanted=two"); SAYS("active=one");
	T_EQ(t_log_count("not one this program starts with"), 1);
	save("[reflector\n", "three");
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);
	SAYS("state=refused"); SAYS("wanted=three");
	unlink(conf);
	put(marker, "four\n");
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);
	SAYS("state=refused"); SAYS("wanted=four");
	save(with("[reflector]\nusername = Q0BBB\n"), "five");
	T_EQ(run(a, NULL, 60000), APPLY_LEAVE);
	apply_free(a);

	T_CASE("other settings are different too: not started again for that");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n[radio.main]\nfreq_tx = 431.0000\n"), "two");
	T_EQ(run(a, NULL, 600000), APPLY_NOTHING);
	SAYS("state=manual"); SAYS("why=other"); SAYS("wanted=two"); SAYS("active=one");
	T_EQ(t_log_count("a restart by hand takes over all of it"), 1);
	T_CHECK(!strcmp(live->reflector[0].username, "Q0AAA"));
	apply_free(a);

	T_CASE("nor when that happens while it waits for the channel");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, "sending", 30000), APPLY_NOTHING);
	put(conf, with("[reflector]\nusername = Q0BBB\n[radio.main]\nfreq_tx = 431.0000\n"));
	T_EQ(run(a, NULL, 60000), APPLY_NOTHING);
	SAYS("state=manual");
	apply_free(a);

	T_CASE("the note cannot be written: not now");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nusername = Q0BBB\n"), "two");
	T_EQ(run(a, NULL, 60000), APPLY_LEAVE);
	char away[320];
	snprintf(away, sizeof away, "%s.new", status_);
	T_CHECK(mkdir(away, 0700) == 0);
	apply_note_t n = { .link = "echolink", .name = "echolink", .call = "Q0ZZZ-L" };
	T_CHECK(!apply_leave(a, &n));
	T_EQ(run(a, NULL, 1800), APPLY_NOTHING);
	T_EQ(run(a, NULL, 1000), APPLY_LEAVE);
	T_CHECK(!apply_leave(a, &n));
	T_EQ(t_log_count("cannot write"), 1);                     /* said once */
	T_CHECK(rmdir(away) == 0);
	T_EQ(run(a, NULL, 3000), APPLY_LEAVE);
	T_CHECK(apply_leave(a, &n));
	SAYS("state=leaving"); SAYS("tg=0"); SAYS("link=echolink"); SAYS("call=Q0ZZZ-L"); SAYS("locked=0");
	apply_free(a);
	a = begin(get(conf), NULL);                               /* a station that was chosen by its callsign has no TG */
	T_CHECK(apply_resumed(a) && !strcmp(apply_resumed(a)->call, "Q0ZZZ-L") && apply_resumed(a)->tg == 0 && !apply_resumed(a)->home);
	apply_free(a);
}

static void test_files(void)
{
	T_CASE("a marker is one word, in a file; anything else is no news");
	static const char *const bad[] = { "", "\n", " two\n", "two words\n", "two\nthree\n", "two\r\n", "tw\xc3\xb6\n", "../two\n", "two=x\n",
		"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n" };
	fresh();
	apply_t *a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	put(conf, with("[reflector]\nusername = Q0BBB\n"));
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
		put(marker, bad[i]);
		T_EQ(run(a, NULL, 20000), APPLY_NOTHING);
		SAYS("wanted=one"); SAYS("state=running");
	}
	unlink(marker);
	T_EQ(run(a, NULL, 20000), APPLY_NOTHING);
	SAYS("state=running");
	char there[320];
	snprintf(there, sizeof there, "%s.there", marker);
	put(there, "two\n");
	T_CHECK(symlink(there, marker) == 0);
	T_EQ(run(a, NULL, 20000), APPLY_NOTHING);
	unlink(marker);
	T_CHECK(mkdir(marker, 0700) == 0);
	T_EQ(run(a, NULL, 20000), APPLY_NOTHING);
	rmdir(marker);
	T_CHECK(mkfifo(marker, 0600) == 0);                      /* does not wait for somebody to write */
	T_EQ(run(a, NULL, 20000), APPLY_NOTHING);
	SAYS("wanted=one");
	unlink(marker);
	put(marker, "Az09_-\n");
	T_EQ(run(a, NULL, 20000), APPLY_LEAVE);
	unlink(there);
	apply_free(a);

	T_CASE("only what a program left that ended for a saved change is a note");
	static const char *const none[] = {
		"pid=1\nactive=one\nwanted=two\nstate=running\nwhy=\nquiet=1\nlink=svxlink\nname=x\ntg=5\nlocked=0\n",
		"pid=1\nactive=one\nwanted=two\nstate=leaving\nwhy=\n", "state=leaving\nquiet=0\n", "quiet=1\n", "", "\x01\x02\x03",
		"state=leavingquiet=1\n",
	};
	for (size_t i = 0; i < sizeof none / sizeof none[0]; i++) {
		fresh();
		put(status_, none[i]);
		a = begin(with(NULL), "one");
		T_CHECK_MSG(apply_resumed(a) == NULL, "%s", none[i]);
		apply_free(a);
	}
	fresh();
	put(status_, "state=leaving\nquiet=1\nlink=svxlink2\nname=two.example\ntg=home\nlocked=0\n");
	a = begin(with(NULL), "one");
	T_CHECK(apply_resumed(a) && apply_resumed(a)->home && !apply_resumed(a)->locked && !strcmp(apply_resumed(a)->link, "svxlink2"));
	apply_free(a);
	fresh();
	put(status_, "state=leaving\nquiet=1\nlink=svxlink2\nname=two.example\ntg=5\nlocked=0\n");
	struct utimbuf old = { time(NULL) - 300, time(NULL) - 300 };
	T_CHECK(utime(status_, &old) == 0);
	a = begin(with(NULL), "one");
	T_CHECK(apply_resumed(a) == NULL);                        /* that was for another start */
	apply_free(a);

	T_CASE("no secret of the configuration is in the status or in the log");
	fresh();
	a = begin(with(NULL), "one");
	run(a, NULL, 25000);
	save(with("[reflector]\nauth_key = not-a-real-key-8\n"), "two");
	T_EQ(run(a, NULL, 60000), APPLY_LEAVE);
	T_CHECK(strstr(get(status_), "not-a-real") == NULL);
	T_EQ(t_log_count("not-a-real"), 0);
	apply_free(a);
}

int main(void)
{
	const char *base = getenv("T_TMPDIR");
	snprintf(dir, sizeof dir, "%s/apply.XXXXXX", base ? base : "/tmp");
	if (!mkdtemp(dir)) { perror(dir); return 2; }
	snprintf(conf, sizeof conf, "%s/conf", dir);
	snprintf(marker, sizeof marker, "%s/saved", dir);
	snprintf(status_, sizeof status_, "%s/links", dir);

	test_every_setting_of_the_links();
	test_tables();
	test_other_settings();
	test_a_new_link();
	test_the_time_in_focus();
	test_tuned();
	test_nothing_to_do();
	test_a_delay_that_is_saved();
	test_restart();
	test_together();
	test_taken_away();
	test_live();
	test_not_like_that();
	test_files();

	free(live);
	char cmd[320];
	const char *const left[] = { "conf", "saved", "links", "one" };
	for (size_t i = 0; i < sizeof left / sizeof left[0]; i++) {
		snprintf(cmd, sizeof cmd, "%s/%s", dir, left[i]);
		unlink(cmd);
	}
	T_CASE("nothing is left behind");
	T_CHECK(rmdir(dir) == 0);
	return t_done("test_apply");
}
