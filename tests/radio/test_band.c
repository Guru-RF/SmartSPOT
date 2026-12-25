/* test_band.c — which band the radio is for and what says so, how the Radio page changes it, and what the module says
 * of itself: the name of its firmware, and nothing about what it is. The real config.c, detect.c, sa818.c and
 * radioctl.c on the stand-ins of rig.c: no GPIO line and no radio module is touched. */
#include "detect.c"     /* needs gpio.c for one thing only, and gets gpio_read_grounded() below */
#include "page.h"
#include "control.h"

#include <arpa/inet.h>
#include <fcntl.h>

/* A line reads low (1), high (0) or not at all (-1). */
static int line_reads[64], looked;
static uint64_t looked_at;
int gpio_read_grounded(gpio_t *g, unsigned int line) { (void)g; looked++; looked_at |= 1ull << (line & 63); return line < 64 ? line_reads[line] : -1; }

static const radio_config_t *const r = &R.cfg.radios[0];
static const char *group(void) { static char g[64]; module_group(&M, g, sizeof g); return g; }
static const char *heard(void) { static char h[2048]; module_heard(&M, h, sizeof h); return h; }
/* what "get" says of the radio */
#define SAYS(part) do { OK("get"); T_CHECK_MSG(strstr(reply, part), "%s", reply); } while (0)

/* The board with this codec (true: the TI TLV320AIC3204). Before revision 6 was told apart nobody was asked. */
#ifdef T_NO_REV6
#define STRAPS(gc, ti, s) ((void)(ti), detect_straps(NULL, gc, s))
#else
#define STRAPS(gc, ti, s) detect_straps(NULL, gc, ti, s)
#endif

/* ---- a start ---- */

/* The configuration with these lines under [radio.main], as main.c has it at a start. false: it does not start. */
static bool started(config_t *c, const char *lines, radio_band_t board)
{
	char p[300];
	snprintf(p, sizeof p, "%s/band.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	FILE *f = fopen(p, "w");
	fprintf(f, "[node]\ncallsign = N0TEST\n[reflector]\nhost = reflector.example\nauth_mode = authkey\nauth_key = x\n[radio.main]\nvolume = 1\n%s", lines);
	fclose(f);
	memset(c, 0, sizeof *c);
	config_defaults(c);
	if (config_load(c, p) != 0) return false;
#ifdef T_NO_BAND
	config_resolve_band(&c->radios[0], board == BAND_VHF);
#else
	c->radios[0].board_band = board;
	config_seed_channel(&c->radios[0]);
#endif
	return config_validate(c, 1) == 0;
}

static void starts(void)
{
#define V_CH "freq_rx = 145.5000\nfreq_tx = 145.5000\n"
#define U_CH "freq_rx = 433.4500\nfreq_tx = 433.4500\n"
	enum { DEFAULT, CHANNEL, BOARD, SETTING };
	static const struct { const char *lines; radio_band_t board, band; int from; uint32_t hz; } T[] = {
		/* nobody says anything: UHF */
		{ "",                     BAND_AUTO, BAND_UHF, DEFAULT, 434925000 },
		{ "band = auto\n",        BAND_AUTO, BAND_UHF, DEFAULT, 434925000 },
		{ "band = auto\n" U_CH,   BAND_AUTO, BAND_UHF, DEFAULT, 433450000 },
		{ U_CH,                   BAND_AUTO, BAND_UHF, DEFAULT, 433450000 },
		/* a VHF channel that somebody put there stays, with or without a word about the band */
		{ V_CH,                   BAND_AUTO, BAND_VHF, CHANNEL, 145500000 },
		{ "band = auto\n" V_CH,   BAND_AUTO, BAND_VHF, CHANNEL, 145500000 },
		/* the owner says it */
		{ "band = vhf\n",         BAND_AUTO, BAND_VHF, SETTING, 145925000 },
		{ "band = VHF\n" V_CH,    BAND_AUTO, BAND_VHF, SETTING, 145500000 },
		{ "band = uhf\n",         BAND_AUTO, BAND_UHF, SETTING, 434925000 },
		{ "band = uhf\n" U_CH,    BAND_AUTO, BAND_UHF, SETTING, 433450000 },
		/* a board that says it, once there is one */
		{ "",                     BAND_VHF,  BAND_VHF, BOARD,   145925000 },
		{ "band = auto\n",        BAND_UHF,  BAND_UHF, BOARD,   434925000 },
		{ "band = vhf\n",         BAND_UHF,  BAND_VHF, SETTING, 145925000 },
		{ "band = uhf\n",         BAND_VHF,  BAND_UHF, SETTING, 434925000 },
		/* they do not agree: no frequency in the file is another one for it */
		{ U_CH,                   BAND_VHF,  BAND_VHF, BOARD,   433450000 },
		{ V_CH,                   BAND_UHF,  BAND_UHF, BOARD,   145500000 },
		{ "band = vhf\n" U_CH,    BAND_AUTO, BAND_VHF, SETTING, 433450000 },
		{ "band = uhf\n" V_CH,    BAND_AUTO, BAND_UHF, SETTING, 145500000 },
	};
	config_t c;
	for (size_t i = 0; i < sizeof T / sizeof T[0]; i++) {
		T_CASE("who says the band, and the channel it starts with");
		T_CHECK_MSG(started(&c, T[i].lines, T[i].board), "row %zu", i);
		T_CHECK_MSG(c.radios[0].freq_rx_hz == T[i].hz && c.radios[0].freq_tx_hz == T[i].hz, "row %zu: %u", i, c.radios[0].freq_rx_hz);
#ifndef T_NO_BAND
		band_source_t from;
		radio_band_t b = config_radio_band(&c.radios[0], &from);
		static const band_source_t FROM[] = { BAND_BY_DEFAULT, BAND_BY_CHANNEL, BAND_BY_BOARD, BAND_BY_SETTING };
		T_CHECK_MSG(b == T[i].band && from == FROM[T[i].from], "row %zu: band %d from %d", i, b, from);
		T_EQ(config_radio_band(&c.radios[0], NULL), b);
#endif
	}
	T_CASE("a word that is no band is no start");
	T_CHECK(!started(&c, "band = 2m\n", BAND_AUTO));
	T_CHECK(!started(&c, "band =\n", BAND_AUTO));
}

/* ---- the board's lines ---- */

enum { A = 13, B = 6, UHF = 5, OLD = 7, NEW = 22, POWER = 27 };
static const int LINE[6] = { A, B, UHF, OLD, NEW, POWER };
typedef struct { int gen; radio_band_t band; bool power; } board_t;     /* gen: 0 = without straps, 1 = 1st to 3rd, 4 */
static board_t known[64];               /* what the program before this one says of it: straps.txt; bit i: LINE[i] is low */

static void the_program_before(void)
{
	char l[200];
	int rows = 0;
	FILE *f = fopen("straps.txt", "r");
	if (!f) { perror("straps.txt"); exit(2); }
	while (fgets(l, sizeof l, f)) {
		char gen[8], band[16], power[16], *is = strstr(l, " = ");
		if (l[0] == '#') continue;
		if (!is || sscanf(is, " = %7s %15s %15s", gen, band, power) != 3) { fprintf(stderr, "straps.txt: %s", l); exit(2); }
		int at = 0;
		for (const char *p = l; p < is; p += strcspn(p, " ") + 1)
			for (int i = 0; i < 6; i++) if (atoi(p) == LINE[i]) at |= 1 << i;
		known[at] = (board_t){ !strcmp(gen, "4") ? 4 : !strcmp(gen, "1-3"), !strcmp(band, "UHF") ? BAND_UHF : !strcmp(band, "VHF") ? BAND_VHF : BAND_AUTO,
		                       !strcmp(power, "2W") };
		rows++;
	}
	fclose(f);
	T_EQ(rows, 64);
}

/* The lines as reads[] has them (1 low, 0 high, -1 not read), and what is made of them. */
static board_t the_board(const int reads[6])
{
	static config_t c;
	board_straps_t s;
	config_defaults(&c);
	for (int i = 0; i < 6; i++) line_reads[LINE[i]] = reads[i];
	looked = 0; looked_at = 0;
	STRAPS(&c.gpio, false, &s);
	for (int i = 0; i < 6; i++) line_reads[LINE[i]] = 0;
#ifdef T_NO_BAND
	radio_config_t x = { .band = BAND_AUTO };       /* that one knew two generations, and always said a band */
	return (board_t){ s.fourth_gen ? 4 : 1, config_resolve_band(&x, s.vhf) ? BAND_VHF : BAND_UHF, s.high_power == 1 };
#else
	return (board_t){ s.gen == BOARD_GEN_4 ? 4 : s.gen == BOARD_GEN_1_3 ? 1 : s.gen == BOARD_NO_STRAPS ? 0 : -1, s.band, s.high_power == 1 };
#endif
}
static const char *reading(const int reads[6])
{
	static char t[100];
	size_t o = 0;
	for (int i = 0; i < 6; i++) o += (size_t)snprintf(t + o, sizeof t - o, "%d %s, ", LINE[i], reads[i] < 0 ? "not read" : reads[i] ? "low" : "high");
	return t;
}

static void board(void)
{
	T_CASE("every reading of the lines says what it says in the program before this one, which knows all the boards");
	the_program_before();
	for (int at = 0; at < 64; at++) {
		int reads[6];
		for (int i = 0; i < 6; i++) reads[i] = at >> i & 1;
		board_t is = the_board(reads), *was = &known[at];
#ifdef T_NO_BAND
		T_CHECK_MSG((is.band == BAND_VHF) == (was->band == BAND_VHF), "%s: %d", reading(reads), is.band);
#else
		T_CHECK_MSG(is.gen == was->gen && is.band == was->band && is.power == was->power, "%s: %d %d %d, and that one %d %d %d", reading(reads),
		            is.gen, is.band, is.power, was->gen, was->band, was->power);
		T_CASE("only the lines of that board are looked at");
		uint64_t may = 1ull << A | 1ull << B;
		if (is.gen > 0) may |= 1ull << UHF | 1ull << (is.gen == 4 ? NEW : OLD);
		if (is.gen == 4) may |= 1ull << POWER;
		T_CHECK_MSG(looked_at == may, "%s: looked at %llx", reading(reads), (unsigned long long)looked_at);
#endif
	}

	T_CASE("by hand: each generation has its own VHF line, and its own band when both are low");
	static const struct { int low[4]; radio_band_t band; } T[] = {
		{ { A, B, UHF },      BAND_UHF  }, { { A, B, NEW },      BAND_VHF  }, { { A, B, UHF, NEW }, BAND_UHF  }, { { A, B },           BAND_AUTO },
		{ { A, B, OLD },      BAND_AUTO }, { { A, B, UHF, OLD }, BAND_UHF  }, { { A, UHF },         BAND_UHF  }, { { A, OLD },         BAND_VHF  },
		{ { A, UHF, OLD },    BAND_VHF  }, { { B, UHF },         BAND_UHF  }, { { B, OLD },         BAND_VHF  }, { { B, UHF, OLD },    BAND_VHF  },
		{ { B, NEW },         BAND_AUTO }, { { A, NEW },         BAND_AUTO }, { { B, UHF, NEW },    BAND_UHF  }, { { B },              BAND_AUTO },
		{ { UHF },            BAND_AUTO }, { { OLD },            BAND_AUTO }, { { UHF, OLD, NEW },  BAND_AUTO }, { { 0 },              BAND_AUTO },
	};
	for (size_t t = 0; t < sizeof T / sizeof T[0]; t++) {
		int reads[6] = { 0 };
		for (int k = 0; k < 4; k++) for (int i = 0; i < 6; i++) if (T[t].low[k] == LINE[i]) reads[i] = 1;
		board_t is = the_board(reads);
#ifdef T_NO_BAND
		T_CHECK_MSG((is.band == BAND_VHF) == (T[t].band == BAND_VHF), "%s: %d", reading(reads), is.band);
#else
		T_CHECK_MSG(is.band == T[t].band, "%s: %d", reading(reads), is.band);
#endif
	}
#ifndef T_NO_BAND
	T_CASE("a line that cannot be read is no answer: a band is said only when it is the same whatever that line is");
	int said = 0, silent = 0;
	for (int n = 0; n < 729; n++) {
		int reads[6], unread = 0;
		for (int i = 0, k = n; i < 6; i++, k /= 3) { reads[i] = k % 3 - 1; unread += reads[i] < 0; }
		if (!unread) continue;
		board_t is = the_board(reads);
		bool same = true;
		for (int at = 0; at < 64; at++) {           /* everything it can be */
			bool can = true;
			for (int i = 0; i < 6; i++) can = can && (reads[i] < 0 || reads[i] == (at >> i & 1));
			same = same && (!can || known[at].band == is.band);
		}
		T_CHECK_MSG(is.band == BAND_AUTO || same, "%s: says %d", reading(reads), is.band);
		bool whole = reads[0] >= 0 && reads[1] >= 0;
		T_CHECK_MSG(whole ? is.gen == (reads[0] + reads[1] == 2 ? 4 : reads[0] + reads[1]) : is.gen == -1 && is.band == BAND_AUTO && looked == 2, "%s: board %d", reading(reads), is.gen);
		/* and it is said when the line that wins is there */
		if (whole && reads[0] + reads[1] == 2) T_CHECK_MSG(reads[2] != 1 || is.band == BAND_UHF, "%s: says %d", reading(reads), is.band);
		if (whole && reads[0] + reads[1] == 1) T_CHECK_MSG(reads[3] != 1 || is.band == BAND_VHF, "%s: says %d", reading(reads), is.band);
		is.band == BAND_AUTO ? silent++ : said++;
	}
	T_CHECK_MSG(said > 0 && silent > said, "%d said, %d silent", said, silent);

	T_CASE("a line that the configuration has as -1 is not read, and other numbers are those lines");
	config_t c;
	board_straps_t s;
	config_defaults(&c);
	T_CHECK(c.gpio.detect_board_a == A && c.gpio.detect_board_b == B && c.gpio.detect_uhf == UHF && c.gpio.detect_vhf == NEW && c.gpio.detect_vhf_old == OLD);
	line_reads[A] = line_reads[OLD] = 1;
	c.gpio.detect_vhf_old = -1;
	looked_at = 0;
	STRAPS(&c.gpio, false, &s);
	T_CHECK(s.gen == BOARD_GEN_1_3 && s.band == BAND_AUTO && s.vhf == -1 && looked_at == (1ull << A | 1ull << B | 1ull << UHF));
	c.gpio.detect_board_a = -1;
	STRAPS(&c.gpio, false, &s);
	T_CHECK(s.gen == BOARD_UNKNOWN && s.band == BAND_AUTO);
	line_reads[A] = line_reads[OLD] = 0;
	T_CHECK(started(&c, "band = auto\n[gpio]\ndetect_board_a = 2\ndetect_board_b = 3\ndetect_vhf_old = 4\n", BAND_AUTO));
	line_reads[2] = line_reads[4] = 1;
	STRAPS(&c.gpio, false, &s);
	T_CHECK(s.gen == BOARD_GEN_1_3 && s.band == BAND_VHF);
	line_reads[2] = line_reads[4] = 0;

	T_CASE("what the log says of it");
	static const struct { int reads[6]; const char *says; } L[] = {
		{ {  1, 1, 0, 0,  1, 1 }, "4th generation board (GPIO 13 low, GPIO 6 low), high power (1-2 W); GPIO 5 high, GPIO 22 low: VHF" },
		{ {  1, 1, 1, 0,  1, 0 }, "4th generation board (GPIO 13 low, GPIO 6 low), low power (0.5 W); GPIO 5 low, GPIO 22 low: UHF" },
		{ {  1, 1, 0, 0,  1, -1 }, "4th generation board (GPIO 13 low, GPIO 6 low), power not read; GPIO 5 high, GPIO 22 low: VHF" },
		{ {  0, 1, 1, 1,  0, 0 }, "1st to 3rd generation board (GPIO 13 high, GPIO 6 low); GPIO 5 low, GPIO 7 low: VHF" },
		{ {  1, 0, 1, -1, 0, 0 }, "1st to 3rd generation board (GPIO 13 low, GPIO 6 high); GPIO 5 low, GPIO 7 not read: no band" },
		{ {  0, 0, 1, 1,  1, 1 }, "a board from before the straps (GPIO 13 high, GPIO 6 high): it says no band" },
		{ { -1, 1, 1, 1,  1, 1 }, "GPIO 13 not read, GPIO 6 low: which board it is cannot be told, nor its band" },
	};
	config_defaults(&c);
	for (size_t t = 0; t < sizeof L / sizeof L[0]; t++) {
		char text[200];
		for (int i = 0; i < 6; i++) line_reads[LINE[i]] = L[t].reads[i];
		STRAPS(&c.gpio, false, &s);
		T_CHECK_MSG(!strcmp(detect_straps_text(&s, &c.gpio, text, sizeof text), L[t].says), "%s", text);
	}
	for (int i = 0; i < 6; i++) line_reads[LINE[i]] = 0;
#endif
}

/* ---- revision 6: the TI codec, and other straps ---- */

#ifndef T_NO_BAND
/* GPIO 13 and 6 are low on it as on the 4th generation; GPIO 5 is low on the UHF board and open on the VHF one, and
 * GPIO 22 is the external PTT: an input of the owner's, which says nothing about the board. */
static void revision_6(void)
{
	config_t c;
	board_straps_t s;
	char text[200];
	config_defaults(&c);
	for (int n = 0; n < 729; n++) {
		int reads[6];
		for (int i = 0, k = n; i < 6; i++, k /= 3) reads[i] = k % 3 - 1;
		for (int i = 0; i < 6; i++) line_reads[LINE[i]] = reads[i];
		looked_at = 0;
		STRAPS(&c.gpio, true, &s);
		if (reads[0] == 1 && reads[1] == 1) {
			T_CASE("revision 6: GPIO 5 alone says the band; one that cannot be read says none");
			T_CHECK_MSG(s.band == (reads[2] == 1 ? BAND_UHF : reads[2] == 0 ? BAND_VHF : BAND_AUTO), "%s: says %d", reading(reads), s.band);
			T_CASE("revision 6: the external PTT is not looked at, nor the line of the first boards");
			T_CHECK_MSG(looked_at == (1ull << A | 1ull << B | 1ull << UHF | 1ull << POWER), "%s: looked at %llx", reading(reads), (unsigned long long)looked_at);
		} else {
			T_CASE("the codec alone is not enough: other straps than those of revision 6 say what they always said");
			board_straps_t was;
			STRAPS(&c.gpio, false, &was);
			T_CHECK_MSG(s.gen == was.gen && s.band == was.band, "%s: %d %d", reading(reads), s.gen, s.band);
		}
	}
	T_CASE("revision 6: a line that the configuration does not have is not a high one");
	for (int i = 0; i < 6; i++) line_reads[LINE[i]] = i < 2;
	c.gpio.detect_uhf = -1;
	STRAPS(&c.gpio, true, &s);
	T_EQ(s.band, BAND_AUTO);
	c.gpio.detect_uhf = UHF;

	T_CASE("what the log says of revision 6");
	static const struct { int five; const char *says; } L[] = {
		{  0, "revision 6 board (TI codec; GPIO 13 low, GPIO 6 low), low power (0.5 W); GPIO 5 high: VHF" },
		{  1, "revision 6 board (TI codec; GPIO 13 low, GPIO 6 low), low power (0.5 W); GPIO 5 low: UHF" },
		{ -1, "revision 6 board (TI codec; GPIO 13 low, GPIO 6 low), low power (0.5 W); GPIO 5 not read: no band" },
	};
	for (size_t i = 0; i < sizeof L / sizeof L[0]; i++) {
		line_reads[UHF] = L[i].five;
		line_reads[NEW] = 1;
		STRAPS(&c.gpio, true, &s);
		T_CHECK_MSG(!strcmp(detect_straps_text(&s, &c.gpio, text, sizeof text), L[i].says), "%s", text);
	}
	for (int i = 0; i < 6; i++) line_reads[LINE[i]] = 0;

	T_CASE("one frequency alone in the file: the other one is that of the band, and the one that is there stays");
	T_CHECK(started(&c, "freq_rx = 145.5000\n", BAND_VHF) && c.radios[0].freq_rx_hz == 145500000 && c.radios[0].freq_tx_hz == 145925000);
	T_CHECK(started(&c, "freq_tx = 145.5000\n", BAND_VHF) && c.radios[0].freq_tx_hz == 145500000 && c.radios[0].freq_rx_hz == 145925000);
	T_CHECK(started(&c, "freq_rx = 433.4500\n", BAND_UHF) && c.radios[0].freq_rx_hz == 433450000 && c.radios[0].freq_tx_hz == 434925000);
	T_CASE("434.9250 MHz in the file is a channel somebody chose, also on a VHF board");
	T_CHECK(started(&c, "freq_rx = 434.9250\nfreq_tx = 434.9250\n", BAND_VHF) && c.radios[0].freq_rx_hz == 434925000 && c.radios[0].freq_tx_hz == 434925000);
}
#endif

/* ---- what the module says of itself ---- */

static void identity(const char *firmware, bool equals_only)
{
	char said[80];
	T_CASE("what it answers to AT+VERSION is its firmware");
	t_log_reset();
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); exit(2); }
	module_set_firmware(&M, firmware);
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); exit(2); }
	T_CHECK_MSG(!strcmp(heard(), "AT+DMOCONNECT|AT+VERSION|"), "and it is asked nothing else");
	T_CHECK(!strcmp(sa818_firmware(dev), firmware));
	snprintf(said, sizeof said, "firmware '%s'", firmware);
	T_EQ(t_log_count(said), 1);
	T_EQ(t_log_count("(SA818Pro)") + t_log_count("(SA818)"), 0);       /* a name of a firmware makes no hardware */
	T_EQ(t_log_count("hardware model is not known"), 1);
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	up(CODEC_WM8960, false);
	OK("get");
	snprintf(said, sizeof said, "\"firmware\":\"%s\",\"firmware_whole\":true,", firmware);
	T_CHECK_MSG(strstr(reply, said), "%s", reply);
	T_CHECK_MSG(!strstr(reply, "\"module\"") && !strstr(reply, "\"model\""), "%s", reply);
	T_CASE("the way commands are written goes by that name, as before");
	heard();
	OK("channel 433450000 433450000 0 12");
	M.refuse = 1;
	NO("channel 434000000 434000000 0 12", "it is on the channel it was on");
	const char *h = heard();
	T_CHECK_MSG(!strstr(h, equals_only ? "SETGROUP:" : "SETGROUP=") && strstr(h, equals_only ? "SETGROUP=0,433.4500," : "SETGROUP:0,433.4500,"), "%s", h);
	for (const char *p = h; *p; p = strchr(p, '|') + 1)
		T_CHECK_MSG(!strncmp(p, "AT+DMOSETGROUP", 14) || !strncmp(p, "AT+DMOREADGROUP|", 16), "%s", p);
	OK("channel 434925000 434925000 0 12");
	down();
}

static void unplug(void)
{
	serial_worker_stop(sw);
	serial_worker_free(sw);         /* closes the module, too */
	module_stop(&M);
	sw = NULL;
}

/* What the Radio page is told of that name: its letters, digits and _ . -, and whether that was all of it. The pages name
 * the hardware only by a name that came whole (image/setup/smartspot_setup/radio.py), and the board and the codec as well. */
static void whole(const char *firmware, const char *shown, bool is_whole)
{
	char said[120];
	T_CASE("the name of the firmware as it is told, and whether it came whole");
	if (module_start(&M, "0,434.9250,434.9250,0012,3,0012") != 0) { perror("module"); exit(2); }
	module_set_firmware(&M, firmware);
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); exit(2); }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	up(CODEC_WM8960, false);
	snprintf(said, sizeof said, "\"firmware\":\"%s\",\"firmware_whole\":%s,", shown, is_whole ? "true" : "false");
	SAYS(said);
	T_CHECK_MSG(!strstr(reply, "\"model\"") && !strstr(reply, "5th") && !strstr(reply, "RF.Guru"), "nothing here names hardware: %s", reply);
	down();
	unplug();
}

/* ---- the Radio page ---- */

static void choosing(void)
{
	up(CODEC_WM8960, false);
	module_set_group(&M, "0,434.9250,434.9250,0012,3,0012");
	M.only = 'U';
	int sets = M.sets;
	T_CASE("nobody said anything: UHF, and it says why");
	SAYS("\"band\":\"uhf\",\"band_set\":\"auto\",\"band_from\":\"default\",\"board_band\":\"none\"");
	T_CHECK_MSG(strstr(reply, "\"limits\":{\"uhf\":[430000000,440000000],\"vhf\":[144000000,146000000]}"), "%s", reply);
	T_CASE("the choice alone does nothing to the radio");
	OK("channel 434925000 434925000 0 12 uhf"); T_CHECK_MSG(strstr(reply, "\"changed\":true"), "%s", reply);
	T_EQ(r->band, BAND_UHF); T_EQ(M.sets, sets);
	SAYS("\"band\":\"uhf\",\"band_set\":\"uhf\",\"band_from\":\"manual\",\"board_band\":\"none\"");
	OK("channel 434925000 434925000 0 12 uhf"); T_CHECK_MSG(strstr(reply, "\"changed\":false"), "%s", reply);
	rig_squelch(&R, true);                          /* so it needs no quiet channel */
	OK("channel 434925000 434925000 0 12 auto"); T_EQ(r->band, BAND_AUTO);
	rig_squelch(&R, false); rig_idle(&R, 3000);
	T_EQ(M.sets, sets); T_EQ(r->freq_rx_hz, 434925000);

	T_CASE("another band needs a channel in it, both ways");
	NO("channel 434925000 434925000 0 12 vhf", "VHF needs a receive and a transmit frequency from 144.0000 to 146.0000 MHz");
	NO("channel 145500000 434925000 0 12 vhf", "from 144.0000 to 146.0000 MHz");
	NO("channel 434925000 145500000 0 12 vhf", "from 144.0000 to 146.0000 MHz");
	NO("channel 150000000 150000000 0 12 vhf", "from 144.0000 to 146.0000 MHz");
	NO("channel 143993750 145500000 0 12 vhf", "from 144.0000 to 146.0000 MHz");
	NO("channel 145500000 146006250 0 12 vhf", "from 144.0000 to 146.0000 MHz");
	NO("channel 145501000 145500000 0 12 vhf", "6.25 kHz");
	NO("channel 145500000 145500000 0 12", "from 430.0000 to 440.0000");
	NO("channel 145500000 145500000 0 12 auto", "from 430.0000 to 440.0000");    /* Auto does not go there by itself */
	NO("channel 145500000 145500000 0 12 uhf", "from 430.0000 to 440.0000");
	T_EQ(M.sets, sets); T_EQ(r->band, BAND_AUTO); T_EQ(r->freq_rx_hz, 434925000); T_EQ(r->freq_tx_hz, 434925000);
	T_CASE("words that are no band");
	static const char *const bad[] = { "UHF", "2m", "uhf x", "1", "both", "uhfvhfuh", "auto auto", "-" };
	for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
		char l[80];
		snprintf(l, sizeof l, "channel 434925000 434925000 0 12 %s", bad[i]);
		NO(l, "Bad request");
	}

	T_CASE("a module that is made for UHF keeps its channel and its band");
	NO("channel 145500000 145500000 0 12 vhf", "it is on the channel it was on");
	T_CHECK_MSG(!strcmp(group(), "0,434.9250,434.9250,0012,3,0012"), "%s", group());
	T_EQ(r->band, BAND_AUTO); T_EQ(r->freq_rx_hz, 434925000); T_EQ(radio_mgr_state(R.mgr, 0)->channel.freq_rx_hz, 434925000);
	SAYS("\"band\":\"uhf\",\"band_set\":\"auto\",\"band_from\":\"default\"");
	T_CASE("not while the hotspot transmits: that one is a change of channel");
	T_EQ(out.keyings, 0);                           /* (nothing so far keyed anything: see the end) */
	sets = M.sets;
	{
		uint8_t frame[8] = { 0 };
		for (int k = 0; k < 10; k++) { engine_on_net_audio(R.eng, frame, 3, 0); turn(NULL); }
	}
	NO("channel 145500000 145500000 0 12 vhf", "transmitting"); T_EQ(M.sets, sets); T_EQ(r->band, BAND_AUTO);
	rig_idle(&R, 3000);
	T_CHECK(!out.keyed);
	rig_clear();                                    /* that link's over was keyed on purpose */

	T_CASE("a module for VHF takes it, and keeps tone and squelch");
	M.only = 0;
	OK("channel 145500000 145600000 0 12 vhf");
	T_CHECK_MSG(strstr(reply, "\"changed\":true,\"read_back\":true"), "%s", reply);
	T_CHECK_MSG(!strcmp(group(), "0,145.6000,145.5000,0012,3,0012"), "%s", group());
	T_EQ(r->band, BAND_VHF); T_EQ(r->freq_rx_hz, 145500000); T_EQ(r->freq_tx_hz, 145600000);
	SAYS("\"band\":\"vhf\",\"band_set\":\"vhf\",\"band_from\":\"manual\",\"board_band\":\"none\"");
	T_CHECK_MSG(strstr(reply, "\"min_hz\":144000000,\"max_hz\":146000000"), "%s", reply);
	T_CASE("a request without a word about the band leaves it");
	OK("channel 145525000 145600000 0 12"); T_EQ(r->band, BAND_VHF); T_EQ(r->freq_rx_hz, 145525000);
	NO("channel 433450000 433450000 0 12", "from 144.0000 to 146.0000");

	T_CASE("Auto: the VHF channel that is there stays, and it says so");
	sets = M.sets;
	OK("channel 145525000 145600000 0 12 auto"); T_EQ(M.sets, sets); T_EQ(r->freq_rx_hz, 145525000);
	SAYS("\"band\":\"vhf\",\"band_set\":\"auto\",\"band_from\":\"channel\",\"board_band\":\"none\"");
	OK("channel 145550000 145600000 0 12"); T_EQ(r->band, BAND_AUTO);      /* and another one of that band */
	NO("channel 145550000 145600000 0 12 uhf", "UHF needs a receive and a transmit frequency from 430.0000 to 440.0000 MHz");
	NO("channel 434925000 145600000 0 12 auto", "from 430.0000 to 440.0000");
	T_CASE("and from there to what Auto is without one");
	OK("channel 434925000 434925000 0 12 auto");
	SAYS("\"band\":\"uhf\",\"band_set\":\"auto\",\"band_from\":\"default\"");

	T_CASE("the owner's limits count in either band, and stay");
	R.cfg.radios[0].freq_min_hz = 433000000; R.cfg.radios[0].freq_max_hz = 435000000;
	NO("channel 145500000 145500000 0 12 vhf", "limits in the configuration (freq_min, freq_max) leave no frequency in VHF");
	NO("channel 436000000 436000000 0 12 uhf", "from 433.0000 to 435.0000");
	SAYS("\"own_limits\":true,\"limits\":{\"uhf\":[433000000,435000000],\"vhf\":null}");
	OK("channel 433000000 435000000 0 12 uhf");
	T_EQ(r->freq_min_hz, 433000000); T_EQ(r->freq_max_hz, 435000000);
	R.cfg.radios[0].freq_min_hz = R.cfg.radios[0].freq_max_hz = 0;
	T_CASE("a frequency of the band that is there already needs no leave");
	R.cfg.radios[0].freq_rx_hz = R.cfg.radios[0].freq_tx_hz = 451000000;
	OK("channel 451000000 451000000 0 12 auto"); OK("channel 451000000 451000000 0 12 uhf");
	NO("channel 452000000 451000000 0 12 uhf", "from 430.0000 to 440.0000");
	OK("channel 434925000 434925000 0 12 auto");

	T_CASE("gain, squelch, tone and filters are nobody's business here, and nothing was keyed");
	T_EQ(r->squelch, 3); T_EQ(r->ctcss_rx, 12); T_EQ(r->ctcss_tx, 12); T_EQ(r->volume, 1); T_EQ(r->bandwidth, 0);
	T_EQ(r->filter_emphasis + r->filter_highpass + r->filter_lowpass, 0);
	T_EQ(writes(), 0); T_EQ(out.keyings, 0);
	down();
}

#ifndef T_NO_BAND
static void a_board_that_says_it(void)
{
	up(CODEC_WM8960, false);
	module_set_group(&M, "0,434.9250,434.9250,0012,3,0012");
	T_CASE("Auto goes by the board, and the channel stays until somebody gives another one");
	R.cfg.radios[0].board_band = BAND_VHF;
	int sets = M.sets;
	SAYS("\"band\":\"vhf\",\"band_set\":\"auto\",\"band_from\":\"board\",\"board_band\":\"vhf\",\"rx_hz\":434925000");
	NO("channel 433450000 433450000 0 12", "from 144.0000 to 146.0000 MHz. The board says VHF: for UHF, choose that band as well");
	NO("channel 147500000 147500000 0 12", "from 144.0000 to 146.0000 MHz\"");
	T_EQ(M.sets, sets);
	OK("channel 145500000 145500000 0 12");
	T_CASE("the owner may say otherwise, and the board is still heard");
	OK("channel 434925000 434925000 0 12 uhf");
	SAYS("\"band\":\"uhf\",\"band_set\":\"uhf\",\"band_from\":\"manual\",\"board_band\":\"vhf\"");
	T_CASE("back to Auto is back to the board's band");
	NO("channel 434925000 434925000 0 12 auto", "VHF needs a receive and a transmit frequency");
	OK("channel 145500000 145500000 0 12 auto");
	SAYS("\"band_from\":\"board\"");
	R.cfg.radios[0].board_band = BAND_UHF;
	SAYS("\"band\":\"uhf\",\"band_set\":\"auto\",\"band_from\":\"board\",\"board_band\":\"uhf\",\"rx_hz\":145500000");
	OK("channel 434925000 434925000 0 12 auto");
	down();
}
#endif

/* ---- the daemon's own control port, where each setting is saved by itself and counts from the next start ---- */

static control_t *ctl;
static int        port = -1;
static char       told[1 << 16];

static const char *tell(const char *line)
{
	size_t l = 0;
	told[0] = '\0';
	if (write(port, line, strlen(line)) != (ssize_t)strlen(line)) T_CHECK(false);
	for (int i = 0; i < 4; i++) {
		int fds[CONTROL_MAX_CLIENTS];
		bool want[CONTROL_MAX_CLIENTS];
		control_on_accept(ctl);
		int k = control_client_fds(ctl, fds, want);
		for (int j = 0; j < k; j++) control_on_client_readable(ctl, fds[j]);
		rig_period(&R, NULL);
		control_tick(ctl, rig_now);
		ssize_t g;
		while (l < sizeof told - 1 && (g = read(port, told + l, sizeof told - 1 - l)) > 0) l += (size_t)g;
		told[l] = '\0';
	}
	return told;
}
static bool set(const char *key, const char *value)
{
	char l[200];
	snprintf(l, sizeof l, "{\"id\":\"c\",\"cmd\":\"set_config\",\"section\":\"radio\",\"key\":\"%s\",\"value\":\"%s\"}\n", key, value);
	return strstr(tell(l), "\"id\":\"c\",\"ok\":true") != NULL;
}
/* what another start would make of the file */
static const radio_config_t *after_a_start(void)
{
	static config_t c;
	memset(&c, 0, sizeof c);
	config_defaults(&c);
	T_EQ(config_load(&c, R.cfg.path), 0);
	return &c.radios[0];
}
#define FILE_HAS(b, rx, tx) do { const radio_config_t *f_ = after_a_start(); \
	T_CHECK_MSG(f_->band == (b) && f_->freq_rx_hz == (rx) && f_->freq_tx_hz == (tx), "band %d, %u / %u", f_->band, f_->freq_rx_hz, f_->freq_tx_hz); } while (0)

static void the_control_port(void)
{
	rig_defaults(&R.cfg);
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:18944");
	snprintf(R.cfg.control.username, sizeof R.cfg.control.username, "owner");
	snprintf(R.cfg.control.password, sizeof R.cfg.control.password, "made-up-word");
	rig_start(&R, NULL, NULL);
	FILE *f = fopen(R.cfg.path, "w");
	fprintf(f, "[node]\ncallsign = N0TEST\n[radio.%s]\nfreq_rx = 434.9250\nfreq_tx = 434.9250\n", r->name);
	fclose(f);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(18944), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	port = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(port, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(port, F_SETFL, O_NONBLOCK);
	tell("{\"type\":\"ping\"}\n");

	T_CASE("without the login no band is set");
	T_CHECK(!set("band", "uhf"));
	T_EQ(r->band, BAND_AUTO);
	T_CHECK(strstr(tell("{\"id\":\"a\",\"type\":\"auth\",\"user\":\"owner\",\"pass\":\"made-up-word\"}\n"), "\"authed\":true"));

	T_CASE("a band that the frequencies are not in is not saved, and the answer says what to do");
	T_CHECK(!set("band", "vhf"));
	T_CHECK_MSG(strstr(told, "band: the radio is set to 434.9250 / 434.9250 MHz, which is not VHF: set freq_rx and freq_tx first"), "%s", told);
	T_EQ(r->band, BAND_AUTO);
	FILE_HAS(BAND_AUTO, 434925000u, 434925000u);
	T_CHECK(!set("band", "2m")); T_CHECK(!set("band", "")); T_EQ(r->band, BAND_AUTO);
	T_CASE("the one they are in is");
	T_CHECK_MSG(set("band", "uhf"), "%s", told);
	FILE_HAS(BAND_UHF, 434925000u, 434925000u);
	T_CASE("and then no frequency of the other one");
	T_CHECK(!set("freq_rx", "145.5000"));
	T_CHECK_MSG(strstr(told, "freq_rx: 145.5000 MHz is not in UHF, the band that is set: set band = auto first"), "%s", told);
	T_CHECK(!set("freq_tx", "145.5000"));
	T_CHECK_MSG(set("freq_tx", "433.4500"), "%s", told);
	FILE_HAS(BAND_UHF, 434925000u, 433450000u);
	T_CASE("in this order it goes from one to the other, and at no step is one saved that does not fit the band");
	T_CHECK(set("band", "auto")); T_CHECK(set("freq_rx", "145.5000"));
	T_CHECK(!set("band", "vhf")); T_CHECK_MSG(strstr(told, "145.5000 / 433.4500 MHz, which is not VHF"), "%s", told);
	T_CHECK(set("freq_tx", "145.6000")); T_CHECK(set("band", "vhf"));
	FILE_HAS(BAND_VHF, 145500000u, 145600000u);
	T_CHECK(set("band", "auto"));                          /* the VHF channel stays one */
	FILE_HAS(BAND_AUTO, 145500000u, 145600000u);
	T_CASE("a frequency that no module has is none, as before");
	T_CHECK(!set("freq_rx", "300")); T_CHECK(!set("freq_rx", "9999")); T_CHECK(!set("freq_rx", "x"));
	T_EQ(out.keyings, 0);

	close(port);
	control_free(ctl);
	rig_stop(&R);
}

int main(void)
{
	starts();
	board();
#ifndef T_NO_BAND
	revision_6();
#endif
	the_control_port();
	(void)TI;
	card(WM, 3);
	whole("SA818S_V1.2", "SA818S_V1.2", true);
	whole("SA818S_V1.2 ", "SA818S_V1.2", true);        /* a space at the end of a line is no part of any answer (serial_readline) */
	whole(" SA818S_V1.2", "SA818S_V1.2", false);       /* one character more than the name: not the same answer */
	whole("SA818S V1.2", "SA818SV1.2", false);
	whole("SA818S_V1.2\"", "SA818S_V1.2", false);
	whole("", "", false);                               /* it said nothing after +VERSION: */
	identity("SA818PRO_V1.1", true);
	unplug();
	identity("SA818_V5.0", false);
	choosing();
#ifndef T_NO_BAND
	a_board_that_says_it();
#endif
	unplug();
	return t_done("band");
}
