/* test_select.c — a selection that says for which link it is meant (the buttons of the dashboard): it goes to that link and
 * that talkgroup, or nothing happens; and what the dashboard is told of each link to say so. Real control.c, engine.c and
 * config.c on rig.c. T_NO_DEST (`make select-red`): a source that cannot say where a link goes.
 *
 * The file the rig reads still has two aliases of before in it (ALIASES): the aliases of the links are retired, and what is
 * left of them is read by nothing. An EchoLink number is a node number, also one that was the code of an alias. */
#include "t.h"
#include "rig.h"
#include "control.h"
#include "pki.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 18945

static rig_t      R;
static control_t *ctl;
static int        fd = -1;
static char       heard[1 << 18];

/* ---- the links: two reflectors, two D-STAR links and two Fusion links among them; LATE has no digit ---- */
#define IT ((void *)&out)
enum { BE, UK, BM, ASL, DS, DS2, EL, YSF, YSF2, LATE, N };
static engine_link_t L[N];
static const int slot[N] = { 1, 2, 3, 4, 5, 6, 7, 8, 9, 0 };       /* as rig.c puts them: the last one on 0 */

#define DMR "2061.Master.BrandMeister.network"
static const char *dmr_master = DMR;
/* As a unit that was set up before the aliases were retired may still have them, until the setup service takes them out. */
#define ALIASES "[reflector]\nalias = 8 Eight\n[echolink]\nalias = 61 ON0TST-R Station\nlinger_sec = 25\n"

static void up(void)
{
	config_t *c = &R.cfg;
	rig_audio_conf = ALIASES;
	rig_defaults(c);
	rig_audio_conf = "";
	c->control.enabled = true;
	snprintf(c->control.bind, sizeof c->control.bind, "127.0.0.1:%d", PORT);
	snprintf(c->control.username, sizeof c->control.username, "owner");
	snprintf(c->control.password, sizeof c->control.password, "made-up-word");
	snprintf(c->reflector[0].domain, sizeof c->reflector[0].domain, "be.svx.example");
	snprintf(c->reflector[0].host, sizeof c->reflector[0].host, "198.51.100.1");       /* what it falls back to */
	c->reflector[1].domain[0] = '\0';
	snprintf(c->reflector[1].host, sizeof c->reflector[1].host, "uk.example");
	c->reflector[1].port = 5301;
	c->reflector[2].domain[0] = '\0';
	snprintf(c->reflector[2].host, sizeof c->reflector[2].host, "late.example:5310, other.example");
	c->reflector[2].port = 5300;
	snprintf(c->brandmeister.master_host, sizeof c->brandmeister.master_host, "%s", dmr_master);
	c->brandmeister.master_port = 62031;
	for (int i = 0; i < 2; i++) {
		snprintf(c->dstar[i].host, sizeof c->dstar[i].host, "dcs%03d.example", 11 + i);
		snprintf(c->dstar[i].reflector, sizeof c->dstar[i].reflector, "DCS%03d", 11 + i);
		c->dstar[i].port = 30051;
		snprintf(c->ysf[i].host, sizeof c->ysf[i].host, "ysf%d.example", i + 1);
		c->ysf[i].port = 42000 + i;
	}
	memset(L, 0, sizeof L);
	L[BE]   = (engine_link_t){ .type = SLOT_SVXLINK, .refl = IT, .default_tg = 9, .name = c->reflector[0].domain, .label = "Belgium" };
	L[UK]   = (engine_link_t){ .type = SLOT_SVXLINK, .refl = (void *)&c->reflector[1], .default_tg = 235, .name = c->reflector[1].host, .label = "UK", .index = 1 };
	L[BM]   = (engine_link_t){ .type = SLOT_BRANDMEISTER, .bm = IT, .default_tg = 91, .name = "brandmeister" };
	L[ASL]  = (engine_link_t){ .type = SLOT_ALLSTAR, .allstar = IT, .default_tg = 41522, .name = "allstar" };
	L[DS]   = (engine_link_t){ .type = SLOT_DSTAR, .dstar = IT, .default_tg = 2, .name = "dstar", .label = "DCS011" };
	L[DS2]  = (engine_link_t){ .type = SLOT_DSTAR, .dstar = IT, .default_tg = 2, .name = "dstar2", .label = "DCS012", .index = 1 };
	L[EL]   = (engine_link_t){ .type = SLOT_ECHOLINK, .echolink = IT, .name = "echolink" };
	L[YSF]  = (engine_link_t){ .type = SLOT_FUSION, .ysf = IT, .default_tg = 10, .name = "fusion", .label = "" };
	L[YSF2] = (engine_link_t){ .type = SLOT_FUSION, .ysf = IT, .default_tg = 10, .name = "fusion2", .label = "", .index = 1 };
	L[LATE] = (engine_link_t){ .type = SLOT_SVXLINK, .refl = IT, .default_tg = 1, .name = c->reflector[2].host, .label = "", .index = 2 };
	rig_links = L;
	rig_n_links = N;
	rig_start(&R, NULL, NULL);
	ctl = control_new(c, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	rig_idle(&R, 400);
	rig_clear();
}
static void down(void)
{
	close(fd);
	control_free(ctl);
	rig_stop(&R);
	rig_links = NULL;
}
static void run(int periods)
{
	size_t l = strlen(heard);
	for (int i = 0; i < periods; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(ctl);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(ctl, fds[j]);
		rig_period(&R, NULL);
		control_tick(ctl, rig_now);
		ssize_t g;
		while (l < sizeof heard - 1 && (g = read(fd, heard + l, sizeof heard - 1 - l)) > 0) l += (size_t)g;
		heard[l] = '\0';
	}
}
static const char *ask(const char *line)
{
	heard[0] = '\0';
	if (write(fd, line, strlen(line)) != (ssize_t)strlen(line)) T_CHECK(false);
	run(3);
	return heard;
}

/* ---- what a press of a button sends ---- */
static bool pick(int digit, const char *to, const char *guard)
{
	char l[600];
	snprintf(l, sizeof l, "{\"id\":\"b\",\"cmd\":\"select\",\"slot\":%d,%s%s}\n", digit, to, guard);
	return strstr(ask(l), "\"id\":\"b\",\"ok\":true") != NULL;
}
#define TG(n) "\"target\":" #n
#define FOR(link, dest) ",\"link\":\"" link "\",\"dest\":\"" dest "\""
#define ON(link, tg) T_CHECK_MSG(engine_cur_link(R.eng) == (link) && engine_cur_tg(R.eng) == (tg), "on link %d, talkgroup %u", \
	engine_cur_link(R.eng), engine_cur_tg(R.eng))
/* Refused, with these words, and not a thing about it happened. */
#define NOTHING(digit, to, guard, why) do { \
	int link_ = engine_cur_link(R.eng); uint32_t tg_ = engine_cur_tg(R.eng); \
	bool hard_ = engine_hard_locked(R.eng), held_ = engine_follow_active(R.eng); \
	rig_clear(); \
	T_CHECK_MSG(!pick(digit, to, guard) && strstr(heard, "\"id\":\"b\",\"ok\":false") && strstr(heard, why), "%s", heard); \
	ON(link_, tg_); \
	T_CHECK(engine_hard_locked(R.eng) == hard_ && engine_follow_active(R.eng) == held_); \
	T_CHECK_MSG(!out.told[0] && !out.said[0] && !strstr(heard, "\"type\":\"select\""), "told \"%s\", said \"%s\": %s", out.told, out.said, heard); \
} while (0)
#define OTHER "there is another link than the one this button is for"

/* Where the JSON value at p ends; NULL: it is none, or it is cut off. */
static const char *json(const char *p)
{
	if (*p == '{' || *p == '[') {
		char end = *p == '{' ? '}' : ']';
		if (*++p == end) return p + 1;
		for (;; p++) {
			if (end == '}' && (*p != '"' || !(p = json(p)) || *p++ != ':')) return NULL;
			if (!(p = json(p))) return NULL;
			if (*p == end) return p + 1;
			if (*p != ',') return NULL;
		}
	}
	if (*p == '"') {
		for (p++; *p != '"'; p++) {
			if (*p == '\\') p++;
			if ((unsigned char)*p < 0x20) return NULL;
		}
		return p + 1;
	}
	if (!strncmp(p, "true", 4) || !strncmp(p, "null", 4)) return p + 4;
	if (!strncmp(p, "false", 5)) return p + 5;
	size_t n = strspn(p, "-0123456789.");
	return n ? p + n : NULL;
}
/* The state as it is asked for, when the whole of it can be read; else "" and why. */
static const char *state(const char *who)
{
	const char *a = strstr(ask("{\"id\":\"g\",\"cmd\":\"get_state\"}\n"), "{\"id\":\"g\",\"ok\":true,"), *e = a ? json(a) : NULL;
	T_CHECK_MSG(e && *e == '\n', "%s: the state cannot be read: %.200s ... %s", who, a ? a : heard, a && strlen(a) > 200 ? a + strlen(a) - 200 : "");
	return e ? a : "";
}

/* As much as a configuration can hold: ten links of a kind that has modules as well, each with a long host, a reflector name
 * of signs that take two places, the longest monitor list, and everything else that is told. */
static void the_biggest(void)
{
	T_CASE("ten links with all there can be: the whole state is told, and can be read");
	up();
	down();
	config_t *c = &R.cfg;
	static char name[CFG_MAX_DSTAR][16];
	int n = CFG_MAX_DSTAR < ENGINE_MAX_LINKS ? CFG_MAX_DSTAR : ENGINE_MAX_LINKS;
	memset(L, 0, sizeof L);
	for (int i = 0; i < n; i++) {
		dstar_config_t *d = &c->dstar[i];
		memset(d->host, 'h', sizeof d->host - 1);
		memset(d->reflector, '"', sizeof d->reflector - 1);
		d->port = 30051;
		for (size_t k = 0; k + 12 < sizeof d->monitor_tgs; k += 11) memcpy(d->monitor_tgs + k, "4294967295,", 12);
		snprintf(name[i], sizeof name[i], i ? "dstar%d" : "dstar", i + 1);
		L[i] = (engine_link_t){ .type = SLOT_DSTAR, .index = i, .dstar = IT, .default_tg = 4294967295u, .name = name[i], .label = d->reflector };
		c->slots[(i + 1) % 10] = (slot_def_t){ .type = SLOT_DSTAR, .dstar_index = i };
	}
	memset(c->node.callsign, 'C', sizeof c->node.callsign - 1);
	memset(c->node.sysop, '"', sizeof c->node.sysop - 1);
	rig_links = L;
	rig_n_links = n;
	rig_start(&R, NULL, NULL);
	ctl = control_new(c, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	rig_idle(&R, 400);
	for (int i = 0; i < n; i++)                         /* and mutes */
		for (int k = 0; k < 4; k++) {
			char l[120];
			snprintf(l, sizeof l, "{\"id\":\"m\",\"cmd\":\"mute\",\"slot\":%d,\"target\":%u,\"on\":true}\n", (i + 1) % 10, 4294967295u - (unsigned)k);
			ask(l);
		}
	const char *s = state("ten links");
	int links = 0;
	for (const char *p = s; (p = strstr(p, "\"link\":\"dstar")); p++) links++;
	T_CHECK_MSG(links == n && !strstr(s, "\"aliases\"") && strstr(s, "\"trim_end_ms\":"), "%d links in %zu bytes", links, strlen(s));
	printf("       ten links: %zu bytes\n", strlen(s));
	down();
}

static void what_is_told(void)
{
	static const char *const is[N] = {
		"\"link\":\"svxlink\",\"dest\":\"be.svx.example\"", "\"link\":\"svxlink2\",\"dest\":\"uk.example port 5301\"",
		"\"link\":\"brandmeister\",\"dest\":\"BrandMeister\"", "\"link\":\"allstar\",\"dest\":\"AllStar\"",
		"\"link\":\"dstar\",\"dest\":\"DCS011 dcs011.example port 30051\"", "\"link\":\"dstar2\",\"dest\":\"DCS012 dcs012.example port 30051\"",
		"\"link\":\"echolink\",\"dest\":\"EchoLink\"", "\"link\":\"fusion\",\"dest\":\"ysf1.example port 42000\"",
		"\"link\":\"fusion2\",\"dest\":\"ysf2.example port 42001\"", "\"link\":\"svxlink3\",\"dest\":\"late.example:5310, other.example port 5300\"",
	};
	T_CASE("each link says which one it is and where it goes, also the second of a kind");
	up();
	const char *p = strstr(state("one of each"), "\"links\":[");
	for (int i = 0; i < N; i++) {
		char want[300];
		snprintf(want, sizeof want, "{\"slot\":%d,%s,", slot[i], is[i]);
		T_CHECK_MSG(p && strstr(p, want), "no %s in %.3000s", want, p ? p : heard);
	}
	T_CHECK_MSG(p && !strstr(p, "\"aliases\"") && !strstr(p, "Eight") && !strstr(p, "ON0TST-R"), "an alias is told: %.3000s", p ? p : heard);
	T_CASE("a reflector that is on no digit says so, and has its name all the same");
	static const int without[10] = { -1, BE, UK, BM, ASL, DS, DS2, EL, YSF, YSF2 };
	engine_set_slots(R.eng, L, without);
	T_CHECK_MSG(strstr(ask("{\"id\":\"g\",\"cmd\":\"get_state\"}\n"), "{\"slot\":-1,\"link\":\"svxlink3\","), "%.4000s", heard);
	down();

	T_CASE("the masters of BrandMeister are one network, and another one is another place");
	static const char *const master[][2] = {
		{ "", "BrandMeister" }, { "2062.master.brandmeister.network", "BrandMeister" }, { "brandmeister.network", "BrandMeister" },
		{ "notbrandmeister.network", "notbrandmeister.network port 62031" }, { "brandmeister.network.example", "brandmeister.network.example port 62031" },
		{ "198.51.100.7", "198.51.100.7 port 62031" },
	};
	for (size_t i = 0; i < sizeof master / sizeof master[0]; i++) {
		char want[200];
		dmr_master = master[i][0];
		up();
		snprintf(want, sizeof want, "\"link\":\"brandmeister\",\"dest\":\"%s\"", master[i][1]);
		T_CHECK_MSG(strstr(ask("{\"id\":\"g\",\"cmd\":\"get_state\"}\n"), want), "no %s in %.3000s", want, heard);
		down();
	}
	dmr_master = DMR;

	T_CASE("it is where the link went when the program started, not what somebody saved since");
	up();
	T_CHECK(strstr(ask("{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}\n"), "\"authed\":true"));
	T_CHECK(strstr(ask("{\"id\":\"c\",\"cmd\":\"set_config\",\"section\":\"reflector2\",\"key\":\"host\",\"value\":\"elsewhere.example\"}\n"), "\"ok\":true"));
	T_CHECK_MSG(strstr(ask("{\"id\":\"g\",\"cmd\":\"get_state\"}\n"), "\"link\":\"svxlink2\",\"dest\":\"uk.example port 5301\""), "%.2000s", heard);
	down();
}

#ifndef T_NO_DEST
/* Only the second reflector uses a certificate. Stand in for its network thread,
 * but let the engine do the bounce and pki.c delete real temporary files. */
static char cert_dir[320];
static int step;
bool __wrap_reflector_uses_cert(const reflector_t *r) { return r == L[UK].refl; }
void __wrap_reflector_stop(reflector_t *r) { T_CHECK(r == L[UK].refl); T_EQ(step++, 0); }
int __wrap_reflector_reset_cert_files(reflector_t *r)
{
	T_CHECK(r == L[UK].refl);
	T_EQ(step++, 1);
	return pki_reset_cert(cert_dir, "N0TEST");
}
int __wrap_reflector_start(reflector_t *r) { T_CHECK(r == L[UK].refl); T_EQ(step++, 2); return 0; }

static void reset_cert(void)
{
	T_CASE("the snapshot distinguishes certificate and key authentication on live reflectors");
	up();
	const char *s = state("certificate mode");
	for (int i = BE; i <= UK; i++) {
		const char *row = strstr(s, i == BE ? "{\"slot\":1,\"link\":\"svxlink\"" : "{\"slot\":2,\"link\":\"svxlink2\"");
		const char *end = row ? json(row) : NULL;
		const char *flag = row ? strstr(row, i == BE ? "\"uses_cert\":false" : "\"uses_cert\":true") : NULL;
		T_CHECK(end && flag && flag < end);
	}

	T_CASE("one signed-in reset stops the selected reflector, deletes its files and restarts it once");
	snprintf(cert_dir, sizeof cert_dir, "%s/cert-XXXXXX", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	if (!mkdtemp(cert_dir)) { perror("mkdtemp"); exit(2); }
	const char *files[] = { "N0TEST.key", "N0TEST.csr", "N0TEST.crt", "ca-bundle.crt" };
	char paths[4][360];
	for (int i = 0; i < 4; i++) {
		snprintf(paths[i], sizeof paths[i], "%s/%s", cert_dir, files[i]);
		int f = open(paths[i], O_CREAT | O_EXCL | O_WRONLY, 0600);
		T_CHECK(f >= 0);
		if (f >= 0) close(f);
	}
	const char *reset = "{\"id\":\"r\",\"cmd\":\"reset_cert\",\"slot\":2}\n";
	T_CHECK(strstr(ask(reset), "\"error\":\"auth required\""));
	T_CHECK(strstr(ask("{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}\n"), "\"authed\":true"));
	T_CHECK(strstr(ask("{\"id\":\"k\",\"cmd\":\"reset_cert\",\"slot\":1}\n"), "\"ok\":false"));
	T_CHECK(strstr(ask(reset), "\"cert_reset\":true,\"reconnecting\":true"));
	T_WAIT(!engine_busy(R.eng, rig_now + 60000), 1000);
	if (engine_busy(R.eng, rig_now + 60000)) { T_CHECK(false); exit(1); }
	T_EQ(step, 3);
	for (int i = 0; i < 4; i++) {
		T_EQ(access(paths[i], F_OK) == 0, i == 3);
		unlink(paths[i]);
	}
	T_EQ(rmdir(cert_dir), 0);
	down();
}
#endif

static void to_that_link(void)
{
	T_CASE("to that link and that talkgroup");
	up();
	static const struct { int link; const char *to, *guard; uint32_t tg; } T[] = {
		{ UK,   TG(8),       FOR("svxlink2", "uk.example port 5301"), 8 },
		{ BE,   TG(8),       FOR("svxlink", "be.svx.example"), 8 },                  /* the same number elsewhere */
		{ LATE, TG(777),     FOR("svxlink3", "late.example:5310, other.example port 5300"), 777 },
		{ BM,   TG(8),       FOR("brandmeister", "BrandMeister"), 8 },
		{ ASL,  TG(29999),   FOR("allstar", "AllStar"), 29999 },
		{ DS2,  TG(17),      FOR("dstar2", "DCS012 dcs012.example port 30051"), 17 },
		{ DS,   TG(17),      FOR("dstar", "DCS011 dcs011.example port 30051"), 17 },
		{ YSF2, TG(0),       FOR("fusion2", "ysf2.example port 42001"), 0 },
		{ YSF,  TG(21),      FOR("fusion", "ysf1.example port 42000"), 21 },
		{ EL,   TG(61),      FOR("echolink", "EchoLink"), 61 },                      /* node 61: the code of an alias before */
		{ EL,   TG(9999),    FOR("echolink", "EchoLink"), 9999 },
	};
	for (size_t i = 0; i < sizeof T / sizeof T[0]; i++) {
		char ev[80];
		T_CHECK_MSG(pick(slot[T[i].link], T[i].to, T[i].guard), "row %zu: %s", i, heard);
		ON(T[i].link, T[i].tg);
		snprintf(ev, sizeof ev, "\"type\":\"select\",");
		T_CHECK_MSG(strstr(heard, ev), "row %zu: %s", i, heard);
	}
	T_CHECK_MSG(strstr(out.told, "svxlink 8|svxlink 8|svxlink 777|brandmeister 8|allstar 29999|dstar 17|dstar 17|fusion 0|fusion 21|"), "%s", out.told);
	T_CASE("a station by its callsign");
	T_CHECK_MSG(pick(slot[EL], "\"call\":\"ON0XYZ-L\"", FOR("echolink", "EchoLink")), "%s", heard);
	ON(EL, 0);

	T_CASE("who says nothing about the link gets what the digit has, as before");
	T_CHECK(pick(slot[UK], TG(23), ""));
	ON(UK, 23);
	T_CHECK(pick(slot[EL], TG(61), ""));
	ON(EL, 61);
	down();
}

static void or_nothing(void)
{
	up();
	T_CHECK(pick(slot[UK], TG(23), ""));
	ask("{\"id\":\"l\",\"cmd\":\"lock\",\"kind\":\"hard\",\"on\":true}\n");
	T_CHECK(engine_hard_locked(R.eng));
	run(200);
	T_CASE("another link on that digit: nothing, and the lock stays");
	NOTHING(slot[BE], TG(8), FOR("svxlink2", "uk.example port 5301"), OTHER);
	NOTHING(slot[UK], TG(8), FOR("svxlink", "be.svx.example"), OTHER);
	NOTHING(slot[DS], TG(3), FOR("dstar2", "DCS012 dcs012.example port 30051"), OTHER);
	T_CASE("the same name, and it goes elsewhere now");
	NOTHING(slot[UK], TG(8), FOR("svxlink2", "uk.example port 5300"), OTHER);
	NOTHING(slot[UK], TG(8), FOR("svxlink2", "UK"), OTHER);
	NOTHING(slot[UK], TG(8), FOR("svxlink2", ""), OTHER);
	NOTHING(slot[UK], TG(8), ",\"link\":\"svxlink2\"", OTHER);                 /* half a word is none */
	NOTHING(slot[UK], TG(8), ",\"link\":\"\",\"dest\":\"uk.example port 5301\"", OTHER);
	T_CASE("no such digit");
	NOTHING(11, TG(8), FOR("svxlink2", "uk.example port 5301"), OTHER);
	NOTHING(-1, TG(8), FOR("svxlink2", "uk.example port 5301"), OTHER);
	{
		static const int without[10] = { -1, BE, UK, BM, ASL, DS, DS2, EL, YSF, YSF2 };
		engine_set_slots(R.eng, L, without);
		NOTHING(-1, TG(8), FOR("svxlink3", "late.example:5310, other.example port 5300"), OTHER);      /* it has none */
		NOTHING(0, TG(8), FOR("svxlink3", "late.example:5310, other.example port 5300"), OTHER);
	}
	T_CASE("a button of EchoLink made from an alias of before: its code is a node number now, another station");
	NOTHING(slot[EL], TG(61), FOR("echolink", "EchoLink") ",\"alias\":\"ON0TST-R\"", "another station");
	NOTHING(slot[EL], TG(61), FOR("echolink", "EchoLink") ",\"alias\":\"ON0OLD-R\"", "another station");
	NOTHING(slot[EL], TG(62), FOR("echolink", "EchoLink") ",\"alias\":\"ON0TST-R\"", "another station");
	NOTHING(slot[UK], "\"call\":\"ON0TST-R\"", FOR("echolink", "EchoLink"), OTHER);
	T_CASE("a digit that was given to another link while it runs");
	static const int moved[10] = { LATE, UK, BE, BM, ASL, DS, DS2, EL, YSF, YSF2 };
	engine_set_slots(R.eng, L, moved);
	NOTHING(slot[UK], TG(8), FOR("svxlink2", "uk.example port 5301"), OTHER);
	T_CHECK(pick(1, TG(8), FOR("svxlink2", "uk.example port 5301")));
	ON(UK, 8);
	T_CHECK(!engine_hard_locked(R.eng));       /* a selection that does happen ends it, as any */
	down();
}

/* What is in a file. */
static const char *file(const char *path)
{
	static char b[8192];
	FILE *f = fopen(path, "r");
	size_t n = f ? fread(b, 1, sizeof b - 1, f) : 0;
	if (f) fclose(f);
	b[n] = '\0';
	return b;
}
/* What get_config says of a section: its object, from its name to the end of it. */
static const char *section_of(const char *all, const char *name, char *buf, size_t cap)
{
	char key[40];
	snprintf(key, sizeof key, "\"%s\":{", name);
	const char *p = strstr(all, key), *e = p ? json(p + strlen(key) - 1) : NULL;
	snprintf(buf, cap, "%.*s", p && e ? (int)(e - p) : 0, p ? p : "");
	return buf;
}

/* The aliases of the links are retired (image/setup/smartspot_setup/retire.py takes them out of the file at the start of
 * the setup service, and keeps the file as it was): what is left of them is read by nothing, told to nobody, and nobody
 * puts one back. So is a link's own linger_sec. And a link that is new has the TX level of 100 that the Links page shows. */
static void retired(void)
{
	T_CASE("an alias in the file is read by nothing and told to nobody");
	up();
	T_CHECK(strstr(ask("{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}\n"), "\"authed\":true"));
	static char all[1 << 16];
	snprintf(all, sizeof all, "%s", ask("{\"id\":\"c\",\"cmd\":\"get_config\"}\n"));
	T_CHECK_MSG(strstr(all, "\"id\":\"c\",\"ok\":true") && strstr(all, "\"echolink\":{"), "%.2000s", all);
	T_CHECK_MSG(!strstr(all, "\"aliases\"") && !strstr(all, "Eight") && !strstr(all, "ON0TST-R"), "%.4000s", all);
	const char *s = state("with aliases in the file");
	T_CHECK_MSG(!strstr(s, "\"aliases\"") && !strstr(s, "ON0TST-R"), "%.3000s", s);

	T_CASE("a new link: TX level 100, as the Links page has it, and no linger of its own; the time that counts is the 10 of Settings");
	char one[2000];
	static const char *const nets[] = { "dstar2", "fusion3", "brandmeister", "echolink" };
	for (size_t i = 0; i < sizeof nets / sizeof nets[0]; i++) {
		section_of(all, nets[i], one, sizeof one);
		T_CHECK_MSG(strstr(one, "\"enabled\":") && !strstr(one, "linger"), "%s: %s", nets[i], one);
		T_CHECK_MSG(i == 3 || strstr(one, "\"tx_level\":100}"), "%s: %s", nets[i], one);
	}
	const char *said = strstr(all, "\"linger_sec\":");         /* there is one, and it is [node]'s */
	T_CHECK_MSG(said && !strncmp(said, "\"linger_sec\":10}", 16) && !strstr(said + 16, "linger"), "%.4000s", all);
	T_EQ(R.cfg.node.linger_sec, 10);

	T_CASE("and nobody puts an alias or a linger of a link back: not with set_aliases, not with set_config");
	static char before[8192];
	snprintf(before, sizeof before, "%s", file(R.cfg.path));
	T_CHECK_MSG(strstr(before, "alias = 61 ON0TST-R Station"), "%s", before);
	static const char *const put[] = {
		"{\"id\":\"s\",\"cmd\":\"set_aliases\",\"section\":\"reflector\",\"aliases\":\"92 Ninety-two\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_aliases\",\"section\":\"echolink\",\"aliases\":\"62 ON0NEW-R New\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_echolink_aliases\",\"aliases\":\"62 ON0NEW-R New\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"echolink\",\"key\":\"alias\",\"value\":\"62 ON0NEW-R New\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"reflector2\",\"key\":\"alias\",\"value\":\"92 Ninety-two\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"fusion\",\"key\":\"alias\",\"value\":\"18 Room\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"echolink\",\"key\":\"linger_sec\",\"value\":\"31\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"brandmeister\",\"key\":\"linger_sec\",\"value\":\"31\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"dstar3\",\"key\":\"linger_sec\",\"value\":\"31\"}\n",
		"{\"id\":\"s\",\"cmd\":\"set_config\",\"section\":\"fusion\",\"key\":\"linger_sec\",\"value\":\"31\"}\n",
	};
	for (size_t i = 0; i < sizeof put / sizeof put[0]; i++) {
		const char *r = ask(put[i]);
		T_CHECK_MSG(strstr(r, "\"id\":\"s\",\"ok\":false"), "%s -> %s", put[i], r);
	}
	T_CHECK_MSG(!strcmp(file(R.cfg.path), before), "the file is another one now:\n%s", file(R.cfg.path));
	snprintf(all, sizeof all, "%s", ask("{\"id\":\"c\",\"cmd\":\"get_config\"}\n"));
	T_CHECK_MSG(strstr(all, "\"ok\":true") && !strstr(all, "\"aliases\"") && !strstr(all, "ON0NEW-R") && !strstr(all, "Ninety-two"), "%.4000s", all);

	T_CASE("node 61 is node 61, said as a number");
	rig_clear();
	T_CHECK_MSG(pick(slot[EL], TG(61), FOR("echolink", "EchoLink")), "%s", heard);
	ON(EL, 61);
	run(50);
	T_CHECK_MSG(!strcmp(out.said, "ECHOLINK 61|"), "said \"%s\"", out.said);
	down();
}

/* goes.txt: the words, of a configuration as it is read from a file. */
#ifndef T_NO_DEST
static int goes_of(const char *path, char want[][400], int n, int at)
{
	config_t *c = calloc(1, sizeof *c);
	config_defaults(c);
	T_EQ(config_load(c, path), 0);
	for (int i = 0; i < n; i++) {
		char is[CFG_DEST_LEN] = "?", *eq = strchr(want[i], '='), token[32] = "";
		slot_def_t s;
		if (!eq || sscanf(want[i], "%31s", token) != 1 || config_slot_parse(token, &s) != 0) { T_CHECK_MSG(false, "goes.txt: \"%s\"", want[i]); continue; }
		config_link_dest(c, &s, is);
		T_CHECK_MSG(!strcmp(is, eq[1] == ' ' ? eq + 2 : eq + 1), "the configuration before line %d: \"%s\", and it says \"%s\"", at, want[i], is);
	}
	free(c);
	return n;
}
static void the_same_words(void)
{
	T_CASE("where a link goes, as the setup pages say it too");
	char line[512], want[24][400], path[300];
	int n = 0, at = 0, all = 0;
	snprintf(path, sizeof path, "%s/goes.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".");
	FILE *f = fopen("goes.txt", "r"), *to = NULL;
	T_CHECK(f != NULL);
	while (f && fgets(line, sizeof line, f)) {
		at++;
		line[strcspn(line, "\n")] = '\0';
		if (line[0] == '#' && !to) continue;
		if (line[0] == '>') {
			if (to) { fclose(to); to = NULL; all += goes_of(path, want, n, at); n = 0; }
			T_CHECK(n < 24);
			if (n < 24) snprintf(want[n++], sizeof want[0], "%.399s", line + 2);
		} else if (n) {
			if (!to) to = fopen(path, "w");
			fprintf(to, "%s\n", line);
		}
	}
	if (to) { fclose(to); all += goes_of(path, want, n, at); }
	if (f) fclose(f);
	T_CHECK_MSG(all >= 24, "%d of them", all);
}
#endif

int main(void)
{
#ifndef T_NO_DEST
	the_same_words();
	reset_cert();
#endif
	what_is_told();
	the_biggest();
	to_that_link();
	or_nothing();
	retired();
	return t_done("select");
}
