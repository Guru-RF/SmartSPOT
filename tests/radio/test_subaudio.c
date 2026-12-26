/* test_subaudio.c — the data frame under the voice ([subaudio] in config.h, subaudio.h, docs/SUBAUDIO.md): what a
 * frame says comes back out of what the modulator made, alone, under a voice and a CTCSS tone, and after a receiver
 * that cuts off below 300 Hz; a finder of CTCSS tones that looks for every tone of the table finds none in it, and
 * still finds a tone that is there; and the hotspot sends its frames from what it is doing at that moment.
 *
 * The receiver here is not the program's, which takes only what a station sends about itself (test_station.c). It is
 * written from docs/SUBAUDIO.md, and the frames it is first shown are those of that document, which another
 * implementation of the same text made (the vectors below). Real subaudio.c, ctcss.c, emphasis.c, txlevel.c, audio.c,
 * engine.c and radio.c on the stand-ins of rig.c. */
#include "page.h"
#include "audio.h"
#include "ctcss.h"
#include "emphasis.h"
#include "subaudio.h"
#include "txlevel.h"

#include <complex.h>
#include <math.h>

enum { SVX, BM };                               /* the links of rig.c: slots 1 and 2 */
enum { T885 = 8, T2503 = 38 };                  /* their numbers in the table of sa818.c */
#define ALL_TONES (((uint64_t)1 << CTCSS_TONES) - 2)

/* ================= a receiver, from the document ================= */

#define SPS    512                              /* samples in a symbol at 16 kHz */
#define LOOKS  16                               /* places in a symbol where one may be */
#define HOP    (SPS / LOOKS)
#define SPAN   12
#define TAPS   (SPAN * SPS + 1)
#define SYNC   0x7C5BC622u

typedef struct {
	long     at;                    /* the sample where the first symbol of the sync word is */
	int      mode;
	uint8_t  flags;
	char     call[10], remote[10];
	bool     has_tg, has_report, has_remote;
	uint32_t tg;
	int      report;
	int      mended;                /* bits the code put right */
} heard_t;

static double rx_pulse(double t)
{
	const double a = 0.25;
	if (fabs(t) < 1e-9) return 1 - a + 4 * a / M_PI;
	if (fabs(fabs(t) - 1 / (4 * a)) < 1e-9)
		return a / sqrt(2) * ((1 + 2 / M_PI) * sin(M_PI / (4 * a)) + (1 - 2 / M_PI) * cos(M_PI / (4 * a)));
	return (sin(M_PI * t * (1 - a)) + 4 * a * t * cos(M_PI * t * (1 + a))) / (M_PI * t * (1 - 16 * a * a * t * t));
}

/* The 24 bits of a word: its 11 check bits by a shift register that divides, and the parity. */
static uint32_t rx_golay(unsigned w)
{
	unsigned reg = 0;
	for (int b = 11; b >= 0; b--) {
		unsigned in = (w >> b & 1) ^ (reg >> 10 & 1);
		reg = (reg << 1) & 0x7FF;
		if (in) reg ^= 0x475;                   /* the polynomial without its x^11 */
	}
	uint32_t c = (uint32_t)w << 11 | reg;
	return c << 1 | (uint32_t)(__builtin_popcount(c) & 1);
}
static uint32_t rx_code[4096];
/* The word whose 24 bits are nearest; -1: more than three are wrong. */
static int rx_mend(uint32_t got, int *mended)
{
	for (int w = 0; w < 4096; w++) {
		int d = __builtin_popcount(rx_code[w] ^ got);
		if (d <= 3) { *mended += d; return w; }
	}
	return -1;
}
static uint16_t rx_crc(const uint8_t *p, int n)
{
	uint16_t c = 0xFFFF;
	for (int i = 0; i < n; i++)
		for (int b = 7; b >= 0; b--) {
			int top = (c >> 15) ^ (p[i] >> b & 1);
			c = (uint16_t)(c << 1);
			if (top) c ^= 0x1021;
		}
	return c;
}
static void rx_call(const uint8_t *p, char to[10])
{
	static const char A[] = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-?";
	uint64_t v = 0;
	for (int i = 0; i < 6; i++) v = v << 8 | p[i];
	for (int i = 8; i >= 0; i--) { to[i] = A[v % 40]; v /= 40; }
	to[9] = '\0';
	for (int i = 8; i >= 0 && to[i] == ' '; i--) to[i] = '\0';
}

static float           rx_h[TAPS];
static float complex  *rx_y;            /* the signal at 280 Hz, through the pulse, LOOKS times a symbol */
static long            rx_n;
static uint8_t         rx_pn[24 * 13];

static void rx_init(void)
{
	for (int i = 0; i < TAPS; i++) rx_h[i] = (float)rx_pulse((double)i / SPS - SPAN / 2.0);
	for (int w = 0; w < 4096; w++) rx_code[w] = rx_golay((unsigned)w);
	unsigned reg = 0x1FF;
	for (int i = 0; i < (int)sizeof rx_pn; i++) {
		rx_pn[i] = reg & 1;
		reg = reg >> 1 | ((reg ^ reg >> 5) & 1) << 8;
	}
}

static void rx_filter(const int16_t *x, long n)
{
	float complex *z = malloc((size_t)n * sizeof *z);
	for (long i = 0; i < n; i++) z[i] = x[i] * cexpf(-I * (float)(2 * M_PI * 280.0 * (double)(i % 400) / RATE));    /* 280 Hz: 7 turns in 400 samples */
	free(rx_y);
	rx_n = n > TAPS ? (n - TAPS) / HOP : 0;
	rx_y = malloc((size_t)(rx_n + 1) * sizeof *rx_y);
	for (long m = 0; m < rx_n; m++) {
		float complex s = 0;
		const float complex *p = z + m * HOP;
		for (int j = 0; j < TAPS; j++) s += p[j] * rx_h[j];
		rx_y[m] = s;
	}
	free(z);
}

/* What a symbol turned the carrier by, against the one before: m is where it is. */
static float complex rx_turn(long m) { return rx_y[m] * conjf(rx_y[m - LOOKS]); }
static int rx_dibit(float complex d)
{
	static const int OF[4] = { 0, 1, 3, 2 };        /* +45, +135, -135, -45 degrees: 00, 01, 11, 10 */
	double a = carg(d);
	if (a < 0) a += 2 * M_PI;
	return OF[(int)(a / (M_PI / 2)) & 3];
}

/* How well the 16 symbols from m on are the sync word: 1 is all of it. */
static double rx_sync(long m, float complex *sum)
{
	static const double DEG[4] = { 45, 135, -45, -135 };
	float complex s = 0;
	double all = 1e-9;
	for (int i = 0; i < 16; i++) {
		float complex d = rx_turn(m + (long)i * LOOKS);
		s += d * cexpf(-I * (float)(DEG[SYNC >> (30 - 2 * i) & 3] * M_PI / 180));
		all += cabsf(d);
	}
	if (sum) *sum = s;
	return cabsf(s) / all;
}

/* The frame whose sync word begins at m, if there is one. */
static bool rx_frame(long m, heard_t *h)
{
	float complex ref;
	uint8_t bit[24 * 13];
	if (m + (16 + 12) * LOOKS >= rx_n) return false;
	rx_sync(m, &ref);
	ref = conjf(ref) / cabsf(ref);
	memset(h, 0, sizeof *h);
	long at = m + 16 * LOOKS;
	for (int s = 0; s < 12; s++) {
		int d = rx_dibit(rx_turn(at + (long)s * LOOKS) * ref);
		bit[2 * s] = (uint8_t)(d >> 1) ^ rx_pn[2 * s];
		bit[2 * s + 1] = (uint8_t)(d & 1) ^ rx_pn[2 * s + 1];
	}
	uint32_t got = 0;
	for (int b = 0; b < 24; b++) got = got << 1 | bit[b];
	int head = rx_mend(got, &h->mended);
	if (head < 0 || head >> 10 != 0) return false;          /* not a version this knows */
	h->mode = head >> 7 & 7;
	h->flags = head & 0xF;
	h->has_tg = head >> 6 & 1; h->has_report = head >> 5 & 1; h->has_remote = head >> 4 & 1;
	int bytes = 6 + 3 * h->has_tg + h->has_report + 6 * h->has_remote + 2, words = (bytes * 8 + 11) / 12;
	if (at + (long)(12 + 12 * words) * LOOKS >= rx_n) return false;
	for (int s = 12; s < 12 + 12 * words; s++) {
		int d = rx_dibit(rx_turn(at + (long)s * LOOKS) * ref);
		bit[2 * s] = (uint8_t)(d >> 1) ^ rx_pn[2 * s];
		bit[2 * s + 1] = (uint8_t)(d & 1) ^ rx_pn[2 * s + 1];
	}
	uint8_t body[2 + 20] = { (uint8_t)(head >> 8), (uint8_t)head };
	for (int k = 0; k < words; k++) {
		got = 0;
		for (int b = 0; b < 24; b++) got = got << 1 | bit[24 + b * words + k];
		int w = rx_mend(got, &h->mended);
		if (w < 0) return false;
		for (int b = 0; b < 12; b++) {
			int to = 16 + 12 * k + b;
			if (to < (2 + bytes) * 8 && (w >> (11 - b) & 1)) body[to / 8] |= (uint8_t)(0x80 >> to % 8);
		}
	}
	if (rx_crc(body, bytes) != (body[bytes] << 8 | body[bytes + 1])) return false;
	const uint8_t *p = body + 2;
	rx_call(p, h->call); p += 6;
	if (h->has_tg) { h->tg = (uint32_t)p[0] << 16 | (uint32_t)p[1] << 8 | p[2]; p += 3; }
	if (h->has_report) h->report = *p++;
	if (h->has_remote) rx_call(p, h->remote);
	h->at = m * HOP + TAPS / 2;
	return true;
}

/* Every frame in n samples, at most `room` of them. */
static int receive(const int16_t *x, long n, heard_t *to, int room)
{
	int got = 0;
	rx_filter(x, n);
	for (long m = LOOKS; m + 17 * LOOKS < rx_n && got < room; m++) {
		if (rx_sync(m, NULL) < 0.75) continue;
		long best = m;
		for (long k = m + 1; k < m + LOOKS && k + 17 * LOOKS < rx_n; k++)
			if (rx_sync(k, NULL) > rx_sync(best, NULL)) best = k;
		if (rx_frame(best, &to[got])) { got++; m = best + 28 * LOOKS; }
		else m = best + LOOKS / 2;
	}
	return got;
}

/* ================= what is measured ================= */

/* How much of p lies from lo to hi Hz, in dBFS (RMS): a look every Hz. */
static double band_db(const int16_t *p, long n, double lo, double hi)
{
	double sum = 0;
	for (double hz = lo; hz <= hi; hz += 1.0) {
		double re = 0, im = 0, c = 1, s = 0, dc = cos(2 * M_PI * hz / RATE), ds = sin(2 * M_PI * hz / RATE);
		for (long i = 0; i < n; i++) {
			double w = 0.5 - 0.5 * cos(2 * M_PI * (i + 0.5) / n), t = c * dc - s * ds;
			re += p[i] * w * c;
			im -= p[i] * w * s;
			s = s * dc + c * ds;
			c = t;
		}
		sum += 2 * (re * re + im * im) / (0.375 * n * RATE);       /* the power in one Hz there; 0.375: the window's own */
	}
	return 10 * log10(sum / (32768.0 * 32768.0) + 1e-12);
}
static int loudest(const int16_t *p, long n)
{
	int most = 0;
	for (long i = 0; i < n; i++) if (abs(p[i]) > most) most = abs(p[i]);
	return most;
}

/* ================= the frame ================= */

static const subaudio_info_t FULL = { .call = "OR7F", .mode = SUBAUDIO_SVXLINK, .has_tg = true, .tg = 26,
                                      .has_report = true, .report = 0x09, .remote = "ON6URE" };
static const subaudio_info_t BARE = { .call = "OR7F", .mode = SUBAUDIO_IDLE };
static const subaudio_info_t DMR  = { .call = "ON6URE/P", .mode = SUBAUDIO_DMR, .has_tg = true, .tg = 2062 };
static const subaudio_info_t CLIPPED = { .call = "ON0TST", .mode = SUBAUDIO_SVXLINK, .has_tg = true, .tg = 8670,
                                         .flags = SUBAUDIO_F_CLIP | SUBAUDIO_F_REPEATER };

static const char *symbols(const subaudio_info_t *in)
{
	static char s[SUBAUDIO_SYMS_MAX + 1];
	uint8_t d[SUBAUDIO_SYMS_MAX];
	subaudio_wire_t w;
	subaudio_wire(in, &w);
	int n = subaudio_frame(&w, d);
	for (int i = 0; i < n; i++) s[i] = (char)('0' + d[i]);
	s[n] = '\0';
	return s;
}

static void the_frame(void)
{
	char back[10];
	T_CASE("a callsign is nine characters to the base of 40");
	T_CHECK(subaudio_call_pack("OR7F") == 0x5C3765A70000ull);
	T_CHECK(subaudio_call_pack("ON6URE") == 0x5B9E39548200ull);
	T_CHECK(subaudio_call_pack("on6ure/p") == 0x5B9E39556BC0ull);
	T_CHECK(subaudio_call_pack("ON6URE/P-LONGER") == subaudio_call_pack("ON6URE/P-"));
	T_CHECK(subaudio_call_pack("") == 0 && subaudio_call_pack(NULL) == 0);
	T_CHECK(subaudio_call_pack("---------") < (uint64_t)1 << 48 && subaudio_call_pack("?????????") < (uint64_t)1 << 48);
	subaudio_call_unpack(subaudio_call_pack("on6ure/p"), back); T_CHECK_MSG(!strcmp(back, "ON6URE/P"), "%s", back);
	subaudio_call_unpack(subaudio_call_pack("DL1ABC-10"), back); T_CHECK_MSG(!strcmp(back, "DL1ABC-10"), "%s", back);
	subaudio_call_unpack(subaudio_call_pack("A_B"), back); T_CHECK_MSG(!strcmp(back, "A?B"), "%s", back);

	T_CASE("a signal report is a strength and, when it is said, a readability");
	T_EQ(subaudio_report(9, 0), 0x09); T_EQ(subaudio_report(13, 5), 0x5D); T_EQ(subaudio_report(40, 9), 0x0F); T_EQ(subaudio_report(-1, 0), 0);

	T_CASE("the code: 24 bits to 12, and any two words differ in eight of them at the least");
	T_CHECK(subaudio_golay(0x001) == 0x0018EB && subaudio_golay(0x800) == 0x800C75 && subaudio_golay(0xABC) == 0xABC23C);
	int least = 24, differ = 0;
	for (unsigned w = 0; w < 4096; w++) {
		uint32_t c = subaudio_golay(w);
		if (c != rx_code[w]) differ++;
		if (w && __builtin_popcount(c) < least) least = __builtin_popcount(c);      /* the code is linear */
	}
	T_EQ(least, 8); T_EQ(differ, 0);

	T_CASE("the frames of the document, symbol by symbol");
	T_CHECK_MSG(!strcmp(symbols(&FULL), "03031330112330120202330020301101132023232210223122201032313121112131123232232103111100322011030112132132010122012312000102302202000323210122130203001100023302332311023010232123"), "%s", symbols(&FULL));
	T_CHECK_MSG(!strcmp(symbols(&BARE), "03031330112330120202333320132320131221010103101320021133111312030230222133131302012103201131113122310013"), "%s", symbols(&BARE));
	T_CHECK_MSG(!strcmp(symbols(&DMR), "03031330112330120202320320321033003311123303133023101213213022211122022030330222120210230223331032210010320133223012321200332202"), "%s", symbols(&DMR));
	T_CHECK(subaudio_golay(0x0C9) == 0x0C9B6E);
	T_CHECK_MSG(!strcmp(symbols(&CLIPPED), "03031330112330120202330301303112022303112203122322000303233022311322002020131022122201330133213333320000303120022331232111103111"), "%s", symbols(&CLIPPED));

	T_CASE("a talkgroup that does not fit in 24 bits is not said, and a frame is never longer than the longest");
	subaudio_info_t big = FULL;
	big.tg = 1u << 24;
	subaudio_wire_t w;
	subaudio_wire(&big, &w);
	T_CHECK(!w.has_tg && w.has_report && w.has_remote);
	T_EQ((int)strlen(symbols(&FULL)), SUBAUDIO_SYMS_MAX);
}

/* ================= the modulator ================= */

static int16_t air[RATE * 40], dry[RATE * 40];

/* `secs` of a transmission with nothing in it but the frames. Returns how many were begun. */
static int frames_of(const subaudio_info_t *in, float level_db, int secs, int16_t *to, int rate)
{
	subaudio_enc_t e;
	subaudio_wire_t w;
	subaudio_wire(in, &w);
	if (!subaudio_enc_init(&e, rate, level_db)) return -1;
	memset(to, 0, (size_t)secs * (size_t)rate * sizeof *to);
	for (long i = 0; i < (long)secs * rate; i += rate / 50) subaudio_enc_add(&e, to + i, rate / 50, 1, &w);
	int n = (int)e.frames;
	subaudio_enc_free(&e);
	return n;
}

static bool is(const heard_t *h, const subaudio_info_t *in)
{
	char own[10], far[10];
	subaudio_call_unpack(subaudio_call_pack(in->call), own);
	subaudio_call_unpack(subaudio_call_pack(in->remote), far);
	return !strcmp(h->call, own) && h->mode == in->mode && h->has_tg == in->has_tg && (!in->has_tg || h->tg == in->tg) &&
	       h->has_report == in->has_report && (!in->has_report || h->report == in->report) &&
	       h->has_remote == (in->remote[0] != 0) && !strcmp(h->remote, far) && h->flags == in->flags;
}

static void the_signal(void)
{
	heard_t h[16];
	T_CASE("a frame through the modulator, and back");
	T_EQ(frames_of(&FULL, -30, 14, air, RATE), 2);
	int n = receive(air, 14 * RATE, h, 16);
	T_EQ(n, 2);
	T_CHECK_MSG(n == 2 && is(&h[0], &FULL) && is(&h[1], &FULL) && h[0].mended + h[1].mended == 0,
	            "%s %d tg %u report %02X %s, %d bits mended", h[0].call, h[0].mode, h[0].tg, h[0].report, h[0].remote, h[0].mended);

	T_CASE("when: 300 ms into the transmission, and again a second after a frame has ended");
	long first = 0, len = (long)(SUBAUDIO_SYMS_MAX - 1 + SUBAUDIO_SPAN) * SPS + 1;
	while (first < 14 * RATE && !air[first]) first++;
	T_CHECK_MSG(labs(first - RATE * 3 / 10) < 200, "the first sample at %ld", first);
	/* the sync word is 4 symbols into the frame, and a symbol's own moment is in the middle of its pulse */
	long sync = RATE * 3 / 10 + (SUBAUDIO_SPAN / 2 + SUBAUDIO_RUNIN) * SPS;
	T_CHECK_MSG(n == 2 && labs(h[0].at - sync) <= HOP && labs(h[1].at - h[0].at - len - RATE) <= HOP,
	            "sync words at %ld and %ld, for %ld and %ld more", h[0].at, h[1].at, sync, len + RATE);
	T_CHECK_MSG(fabs((double)len / RATE - 5.984) < 0.001, "%.3f s", (double)len / RATE);

	T_CASE("how loud: -30 dBFS, never over the peak that is reserved for it, 8 dB above");
	subaudio_enc_t e;
	T_CHECK(subaudio_enc_init(&e, RATE, -30));
	T_EQ(e.sps, SPS);
	long from = first + 12 * SPS, till = first + len - 12 * SPS;
	double rms = sig_rms_db(air + from, (int)(till - from));
	T_CHECK_MSG(fabs(rms + 30) < 0.3, "%.2f dBFS", rms);
	T_CHECK_MSG(loudest(air, 14 * RATE) <= e.peak && fabs(20 * log10(e.peak / 32768) + 22) < 0.2,
	            "the loudest sample %d, the peak %.0f (%.2f dBFS)", loudest(air, 14 * RATE), e.peak, 20 * log10(e.peak / 32768));
	subaudio_enc_free(&e);

	T_CASE("where: from 260.5 to 299.5 Hz, and next to nothing on any CTCSS tone or in the voice");
	double in = band_db(air + from, till - from, 260, 300), low = band_db(air + from, till - from, 60, 257),
	       high = band_db(air + from, till - from, 303, 3000);
	T_CHECK_MSG(fabs(in - rms) < 1.5 && low < rms - 40 && high < rms - 40, "in it %.1f, below %.1f, above %.1f dBFS", in, low, high);

	T_CASE("a repeater reports clipping on its own input");
	T_EQ(frames_of(&CLIPPED, -30, 5, air, RATE), 1);
	T_CHECK(receive(air, 5 * RATE, h, 16) == 1 && is(&h[0], &CLIPPED));

	T_CASE("every kind of frame, at every level, and at the other rates");
	static const subaudio_info_t KIND[] = {
		{ .call = "OR7F", .mode = SUBAUDIO_IDLE },
		{ .call = "ON6URE/P", .mode = SUBAUDIO_DMR, .has_tg = true, .tg = 2062 },
		{ .call = "N0TEST", .mode = SUBAUDIO_DSTAR, .has_report = true, .report = 0x5F },
		{ .call = "DL1ABC-10", .mode = SUBAUDIO_ECHOLINK, .remote = "W1AW" },
		{ .call = "A", .mode = SUBAUDIO_YSF, .has_tg = true, .tg = 0xFFFFFF, .has_report = true, .report = 0x01 },
		{ .call = "OR7F", .mode = SUBAUDIO_ALLSTAR, .has_tg = true, .tg = 27225, .remote = "WB6NIL" },
		{ .call = "OR7F", .mode = SUBAUDIO_OTHER, .has_report = true, .report = 0x00, .remote = "9A/ON6URE" },
		{ .call = "OR7F", .mode = SUBAUDIO_SVXLINK, .has_tg = true, .tg = 1, .has_report = true, .report = 0x3A, .remote = "OR7F" },
	};
	for (int k = 0; k < 8; k++) {
		float level = k % 2 ? -45 : -20;
		T_CHECK(frames_of(&KIND[k], level, 8, air, RATE) >= 1);
		n = receive(air, 8 * RATE, h, 16);
		T_CHECK_MSG(n >= 1 && is(&h[0], &KIND[k]) && !h[0].mended, "kind %d at %.0f dBFS: %d frames, %s", k, level, n, n ? h[0].call : "");
	}
	static int16_t other[48000 * 8];
	T_EQ(frames_of(&FULL, -30, 8, other, 48000), 2);
	for (long i = 0; i < 8 * RATE; i++) air[i] = other[3 * i];              /* nothing of it is anywhere near 8 kHz */
	n = receive(air, 8 * RATE, h, 16);
	T_CHECK_MSG(n == 1 && is(&h[0], &FULL), "48 kHz: %d frames", n);
	T_EQ(frames_of(&FULL, -30, 8, other, 8000), 2);
	for (long i = 0; i < 8 * RATE; i++) air[i] = other[i / 2];
	n = receive(air, 8 * RATE, h, 16);
	T_CHECK_MSG(n == 1 && is(&h[0], &FULL), "8 kHz: %d frames", n);
	T_EQ(frames_of(&FULL, -30, 1, other, 44100), -1);                      /* 1411.2 samples to a symbol: not made */
	T_EQ(frames_of(&FULL, -30, 1, other, 11025), -1);

	T_CASE("a transmission that ends takes its frame with it, and the next one begins anew");
	subaudio_wire_t w;
	subaudio_wire(&BARE, &w);
	T_CHECK(subaudio_enc_init(&e, RATE, -30));
	memset(air, 0, sizeof air);
	subaudio_enc_add(&e, air, RATE, 1, &w);
	T_CHECK(e.nsym > 0 && loudest(air, RATE) > 100);
	subaudio_enc_off(&e);
	subaudio_enc_add(&e, air + RATE, RATE / 5, 1, &w);
	T_CHECK(!e.nsym && !loudest(air + RATE, RATE / 5));
	subaudio_enc_add(&e, air + RATE, 6 * RATE, 1, NULL);                    /* nobody says what to send: nothing is begun */
	T_CHECK(!loudest(air + RATE, 6 * RATE));
	T_EQ((int)e.frames, 1);
	subaudio_enc_free(&e);
}

/* ================= under a voice, and under a tone ================= */

static int16_t *voice;          /* the four speakers of speech/, one after the other, again and again */
static long     n_voice;
static void speakers(void)
{
	static const char *const WHO[] = { "cmu_us_bdl_arctic_a0005.wav", "cmu_us_clb_arctic_a0003.wav",
	                                   "cmu_us_rms_arctic_a0009.wav", "cmu_us_slt_arctic_a0002.wav" };
	for (int k = 0; k < 4; k++) {
		int16_t *p;
		int n = sig_wav(WHO[k], &p);
		sig_gain(p, n, -16 - sig_rms_db(p, n));         /* a loud talker: the limiter has work */
		voice = realloc(voice, (size_t)(n_voice + n) * sizeof *voice);
		memcpy(voice + n_voice, p, (size_t)n * sizeof *p);
		n_voice += n;
		free(p);
	}
}

/* What audio.c does to a transmission, in its order: the voice kept out of where the data is, the emphasis with its
 * limiter under the ceiling that leaves room for what is added, the tone, the data. data NULL: a hotspot that sends
 * none, as it was before. Returns the frames begun. */
static int transmit(int16_t *pcm, long n, int tone, const subaudio_info_t *data, float level_db)
{
	txceil_t all, top;
	ctcss_enc_t ct;
	subaudio_enc_t sa;
	subaudio_clear_t clear;
	subaudio_wire_t w;
	emph_tx_t v;
	txceil_init(&all, 0);
	ctcss_enc_init(&ct, RATE, -16);
	top = txceil_reserve(&all, &ct.amp);
	if (data) {
		T_CHECK(subaudio_enc_init(&sa, RATE, level_db));
		double both = (tone ? ct.amp : 0) + sa.peak;
		top = txceil_reserve(&all, &both);
		subaudio_clear_init(&clear, RATE);
		subaudio_wire(data, &w);
	}
	emph_tx_init(&v, RATE);
	int cut = 0;
	for (long i = 0; i + PERIOD <= n; i += PERIOD) {
		if (data) subaudio_clear_run(&clear, pcm + i, PERIOD, 1);
		emph_tx_run(&v, &top, pcm + i, PERIOD, 1);
		cut += ctcss_enc_add(&ct, pcm + i, PERIOD, 1, tone);
		if (data) cut += subaudio_enc_add(&sa, pcm + i, PERIOD, 1, &w);
	}
	T_EQ(cut, 0);
	int frames = data ? (int)sa.frames : 0;
	if (data) subaudio_enc_free(&sa);
	return frames;
}
static void talk(int16_t *to, long n) { for (long i = 0; i < n; i++) to[i] = voice[i % n_voice]; }

/* Which tone a finder that looks for all of them tells in n samples: 0 none, -1 more than one; *since: from which
 * sample on; *most: the most any tone stood above what is around it while none was told, dB. */
static int finds(const int16_t *pcm, long n, long *since, float *most)
{
	ctcss_det_t *d = ctcss_det_new(RATE, PERIOD);
	int told = 0;
	ctcss_det_want(d, ALL_TONES);
	if (most) *most = 0;
	for (long i = 0; i + PERIOD <= n; i += PERIOD) {
		int t = ctcss_det_push(d, pcm + i, PERIOD);
		float snr;
		ctcss_det_look(d, NULL, NULL, &snr);
		if (most && !t && i > RATE && snr > *most) *most = snr;
		if (t && !told) { told = t; if (since) *since = i; }
		else if (t && t != told) told = -1;
	}
	ctcss_det_free(d);
	return told;
}

static void under_a_voice(void)
{
	enum { SECS = 36 };
	const long N = (long)SECS * RATE;
	heard_t h[16];
	int n, sent;

	T_CASE("under a loud voice and a CTCSS tone: every frame comes back");
	talk(air, N);
	sent = transmit(air, N, T885, &FULL, -30);
	n = receive(air, N, h, 16);
	int mended = 0, right = 0;
	for (int k = 0; k < n; k++) { mended += h[k].mended; right += is(&h[k], &FULL); }
	T_CHECK_MSG(sent == 6 && n == 5 && right == 5, "%d begun, %d of %d back as they went (the last one is cut off)", sent, right, n);
	printf("  under a voice at -16 dBFS and 88.5 Hz at -16: %d of %d frames, %d bits mended in all\n", right, n, mended);

	T_CASE("the voice is not where the data is: what is left of it there is 15 dB under the data at the least");
	talk(dry, N);
	transmit(dry, N, 0, &FULL, -120);               /* the same hotspot, its data too quiet to be anything */
	double left = -200;
	for (long i = 0; i + RATE <= N; i += RATE / 2) {
		double b = band_db(dry + i, RATE, 262, 298);
		if (b > left) left = b;
	}
	T_CHECK_MSG(left < -45, "the most of the voice in 262 to 298 Hz, in any second: %.1f dBFS", left);
	printf("  the voice in 262 to 298 Hz, the worst second: %.1f dBFS, under data at -30\n", left);

	T_CASE("the voice stays what it was: as loud from 400 Hz up, and its peaks under the ceiling by what is added");
	static int16_t was[RATE * 12];
	talk(was, 12 * RATE);
	talk(dry, 12 * RATE);
	transmit(was, 12 * RATE, T885, NULL, 0);
	transmit(dry, 12 * RATE, T885, &FULL, -30);
	double a = band_db(was + RATE, 8 * RATE, 400, 3000), b = band_db(dry + RATE, 8 * RATE, 400, 3000),
	       lost = band_db(was + RATE, 8 * RATE, 300, 340) - band_db(dry + RATE, 8 * RATE, 300, 340);
	T_CHECK_MSG(fabs(a - b) < 1.0, "400 to 3000 Hz: %.2f dBFS without, %.2f with", a, b);
	T_CHECK_MSG(loudest(dry, 12 * RATE) <= 32767 && loudest(was, 12 * RATE) <= 32767, "%d", loudest(dry, 12 * RATE));
	printf("  the voice from 400 Hz up: %.2f dBFS without the data, %.2f with; from 300 to 340 Hz it is %.1f dB less\n", a, b, lost);

	T_CASE("after a receiver that cuts off below 300 Hz, with its de-emphasis, and noise: every frame comes back");
	talk(air, N);
	sent = transmit(air, N, T885, &FULL, -30);
	static int16_t hiss[RATE * 36];
	emph_rx_t rx;
	emph_rx_init(&rx, RATE);
	memset(hiss, 0, sizeof hiss);
	sig_fm_noise(hiss, (int)N, -30);
	for (long i = 0; i < N; i++) air[i] = (int16_t)(air[i] / 2 + hiss[i]);
	emph_rx_run(&rx, air, (int)N);
	n = receive(air, N, h, 16);
	mended = right = 0;
	for (int k = 0; k < n; k++) { mended += h[k].mended; right += is(&h[k], &FULL); }
	T_CHECK_MSG(n == 5 && right == 5, "%d of %d", right, n);
	printf("  after a 300 Hz high-pass of the fourth order, de-emphasis and noise at -30 dBFS: %d of %d frames, %d bits mended\n", right, n, mended);

	T_CASE("in noise as strong as the data in its own band is 9 dB above: bits are wrong, the code mends them, and no frame comes back wrong");
	T_CHECK(frames_of(&FULL, -30, SECS, air, RATE) == 6);
	memset(hiss, 0, sizeof hiss);
	sig_noise(hiss, (int)N, -15);                   /* white up to 8 kHz: -54 dBFS in a Hz, -39 in 31.25 Hz */
	for (long i = 0; i < N; i++) air[i] = (int16_t)(air[i] + hiss[i]);
	n = receive(air, N, h, 16);
	mended = right = 0;
	for (int k = 0; k < n; k++) { mended += h[k].mended; right += is(&h[k], &FULL); }
	T_CHECK_MSG(n >= 4 && right == n && mended > 0, "%d of %d, %d bits mended", right, n, mended);
	printf("  the data alone at -30 dBFS in white noise at -15: %d of 5 frames, %d bits mended\n", right, mended);
}

static void no_tone(void)
{
	enum { SECS = 36 };
	const long N = (long)SECS * RATE;
	long since = 0;
	float most;

	T_CASE("a finder that looks for every CTCSS tone finds none in the data");
	T_CHECK(frames_of(&FULL, -30, SECS, air, RATE) >= 5);
	T_EQ(finds(air, N, NULL, &most), 0);
	printf("  the data alone at -30 dBFS: no tone; the most any stood out was %.1f dB (15 are asked, and 6 over its neighbours)\n", most);
	T_CHECK(frames_of(&BARE, -20, SECS, air, RATE) >= 5);              /* as loud as it can be set */
	T_EQ(finds(air, N, NULL, &most), 0);
	printf("  the data alone at -20 dBFS: no tone; the most any stood out was %.1f dB\n", most);

	T_CASE("... nor in the data under a voice, nor after a receiver's high-pass and de-emphasis");
	talk(air, N);
	transmit(air, N, 0, &FULL, -30);
	T_EQ(finds(air, N, NULL, NULL), 0);
	emph_rx_t rx;
	emph_rx_init(&rx, RATE);
	emph_rx_run(&rx, air, (int)N);
	T_EQ(finds(air, N, NULL, NULL), 0);
	talk(air, N);
	transmit(air, N, 0, &FULL, -20);
	T_EQ(finds(air, N, NULL, NULL), 0);

	T_CASE("a tone that is there is still found, and no other: the highest of the table, next to the data, and 88.5 Hz");
	static const int TONE[] = { T2503, T885 };
	for (int k = 0; k < 2; k++) {
		talk(air, N);
		transmit(air, N, TONE[k], &FULL, -30);
		int t = finds(air, N, &since, NULL);
		T_CHECK_MSG(t == TONE[k] && since < RATE / 2, "tone %d told, from %ld ms", t, since * 1000 / RATE);
		/* ... and at a level a far receiver may have it: 20 dB down, the data with it */
		sig_gain(air, (int)N, -20);
		T_EQ(finds(air, N, NULL, NULL), TONE[k]);
	}
	/* and it is told for as long as it is there: never lost under a frame */
	ctcss_det_t *d = ctcss_det_new(RATE, PERIOD);
	int lost = 0;
	ctcss_det_want(d, ALL_TONES);
	talk(air, N);
	transmit(air, N, T2503, &FULL, -20);
	for (long i = 0; i + PERIOD <= N; i += PERIOD)
		if (ctcss_det_push(d, air + i, PERIOD) != T2503 && i > RATE / 2) lost++;
	ctcss_det_free(d);
	T_EQ(lost, 0);
}

/* ================= the hotspot ================= */

static int16_t dac[RATE * 40];
static uint8_t was_state[RATE * 40 / PERIOD];
static long    n_dac;
static void listen_in(const int16_t *lr, int frames)
{
	if (n_dac + frames > (long)(sizeof dac / sizeof dac[0])) return;
	was_state[n_dac / PERIOD] = (uint8_t)engine_state(R.eng);
	for (int i = 0; i < frames; i++) dac[n_dac + i] = lr[2 * i];
	n_dac += frames;
}
static void fresh(void) { rig_clear(); n_dac = 0; }
static int periods(engine_state_t state)
{
	int n = 0;
	for (long p = 0; p < n_dac / PERIOD; p++) n += was_state[p] == state;
	return n;
}
/* page.h has more than this file asks of it */
static void unused(void) __attribute__((unused));
static void unused(void) { (void)WM; (void)writes; (void)up; (void)ask; (void)unused; }
static void quiet(int ms) { for (int t = 0; t < ms; t += 20) turn(NULL); }
static void talks(int link, uint32_t tg, const char *who, int ms)
{
	uint8_t frame[8] = { 0 };
	if (who) engine_set_link_call(R.eng, link, who);
	engine_on_net_talker(R.eng, link, tg);
	for (int t = 0; t < ms; t += 20) { engine_on_net_audio(R.eng, frame, 3, link); turn(NULL); }
}
static void local_over(int rssi)
{
	M.rssi = rssi;
	static int16_t over[RATE * 6];
	memset(over, 0, sizeof over);
	sig_tone(over, 6 * RATE, 1000, -20);
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= 6 * RATE; i += PERIOD) {
		if (i % (RATE / 2) == 0) radio_request_rssi(R.mgr, 0);
		turn(over + i);
		if (i % (RATE / 2) == 0) t_msleep(10);
	}
	rig_squelch(&R, false);
	for (int k = 0; k < 600 && (k < 50 || engine_state(R.eng) != ENG_IDLE); k++) turn(NULL);
}
static void start(const char *conf)
{
	rig_load(&R.cfg, conf);
	R.gate = false;
	snprintf(R.cfg.reflector[0].state_dir, sizeof R.cfg.reflector[0].state_dir, "%.100s/pki", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	card(TI, 6);
	rig_start(&R, sw, dev);
	rig_heard = listen_in;
	snprintf(path, sizeof path, "%s/radio.sock", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	C = radioctl_new(path, &R.cfg, R.mgr, R.eng, "hw:0", CODEC_TI3204);
	if (!C) { t_log_dump(); exit(2); }
	quiet(400);
	fresh();
}
static void stop(void) { rig_heard = NULL; down(); }
static bool refused(const char *conf)
{
	char file[300];
	config_t *c = malloc(sizeof *c);
	snprintf(file, sizeof file, "%s/subaudio.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	FILE *f = fopen(file, "w");
	fprintf(f, "[node]\ncallsign = N0TEST\n%s", conf);
	fclose(f);
	config_defaults(c);
	bool no = config_load(c, file) != 0;
	free(c);
	t_log_reset();
	return no;
}

#define ON "[subaudio]\nenable = true\n"

static void the_hotspot(void)
{
	heard_t h[16];
	int n;

	T_CASE("enable = false leaves the transmitted audio alone and sends no frame");
	start("[subaudio]\nenable = false\n");
	T_CHECK(!R.cfg.subaudio.enable && R.cfg.subaudio.level_db == -30.0f);
	talks(SVX, 26, NULL, 8000);
	quiet(1500);
	T_CHECK_MSG(periods(ENG_TX) > 350 && loudest(dac, n_dac) < 100, "%d periods of it, the loudest sample %d", periods(ENG_TX), loudest(dac, n_dac));
	T_EQ(receive(dac, n_dac, h, 16), 0);
	stop();

	T_CASE("what the file says");
	T_CHECK(refused("[subaudio]\nlevel_db = -10\n") && refused("[subaudio]\nlevel_db = -50\n") && refused("[subaudio]\nenable = perhaps\n"));
	T_CHECK(!refused("[subaudio]\nenable = on\nlevel_db = -36\n"));
	start(ON "level_db = -36\n");
	T_CHECK(R.cfg.subaudio.enable && R.cfg.subaudio.level_db == -36.0f);
	stop();

	T_CASE("by default a frame gives the hotspot's callsign, the link, the talkgroup and the talker");
	start("");
	T_CHECK(R.cfg.subaudio.enable && R.cfg.subaudio.level_db == -30.0f);
	talks(BM, 206, "ON6URE", 16000);
	quiet(1500);
	n = receive(dac, n_dac, h, 16);
	T_CHECK_MSG(n == 2, "%d frames in %ld s", n, n_dac / RATE);
	for (int k = 0; k < n; k++)
		T_CHECK_MSG(!strcmp(h[k].call, "N0TEST") && h[k].flags == 0 && h[k].mode == SUBAUDIO_DMR && h[k].has_tg && h[k].tg == 206 &&
		            !h[k].has_report && h[k].has_remote && !strcmp(h[k].remote, "ON6URE") && !h[k].mended,
		            "frame %d: %s mode %d tg %u %s", k, h[k].call, h[k].mode, h[k].tg, h[k].remote);
	/* 300 ms after the transmitter's audio began: that is tx_delay_ms, 100 here, after the over did */
	long first = 0, sync = RATE * 3 / 10 + (SUBAUDIO_SPAN / 2 + SUBAUDIO_RUNIN) * SPS;
	while (first < n_dac / PERIOD && was_state[first] != ENG_TX) first++;
	first *= PERIOD;
	T_CHECK_MSG(n && h[0].at - first > sync && h[0].at - first < sync + RATE * 3 / 10, "the over from %ld, the sync word at %ld", first, n ? h[0].at : 0);
	double rms = n ? sig_rms_db(dac + h[0].at, 3 * RATE) : 0;
	T_CHECK_MSG(fabs(rms + 30) < 0.5 && loudest(dac, n_dac) < 32768 * pow(10, -21.9 / 20), "%.2f dBFS, the loudest sample %d", rms, loudest(dac, n_dac));
	T_EQ(finds(dac, n_dac, NULL, NULL), 0);

	stop();

	T_CASE("each frame is of its own moment: another link, another talkgroup, and nobody who is known to talk");
	start(ON);
	talks(SVX, 26, NULL, 9000);
	quiet(1500);
	n = receive(dac, n_dac, h, 16);
	T_CHECK_MSG(n >= 1, "%d frames", n);
	for (int k = 0; k < n; k++)
		T_CHECK_MSG(!strcmp(h[k].call, "N0TEST") && h[k].mode == SUBAUDIO_SVXLINK && h[k].has_tg && h[k].tg == 26 && !h[k].has_report && !h[k].has_remote,
		            "frame %d: %s mode %d tg %u %s", k, h[k].call, h[k].mode, h[k].tg, h[k].remote);
	stop();

	T_CASE("with a CTCSS tone of its own: both go out, the tone is found, the frame comes back, and nothing is cut");
	start("[ctcss]\ntone.88.5 = brandmeister 206\n" ON);
	talks(BM, 206, "OR7F", 9000);
	quiet(1500);
	n = receive(dac, n_dac, h, 16);
	T_CHECK_MSG(n == 1 && h[0].mode == SUBAUDIO_DMR && h[0].tg == 206 && !strcmp(h[0].remote, "OR7F"), "%d frames", n);
	T_EQ(finds(dac, n_dac, NULL, NULL), T885);
	T_CHECK_MSG(loudest(dac, n_dac) < 32768 * (pow(10, -16 / 20.0) + pow(10, -21.9 / 20)), "the loudest sample %d", loudest(dac, n_dac));
	stop();

	T_CASE("every frame from a link reports the last local over, even when the next one is weaker");
	start(ON);
	static const struct { int rssi, report; } local[] = { { 100, 0x0D }, { 79, 0x01 } };  /* S9+40, then S1 */
	for (int i = 0; i < 2; i++) {
		local_over(local[i].rssi);
		fresh();
		talks(BM, 206, "ON6URE", 16000);
		quiet(1500);
		n = receive(dac, n_dac, h, 16);
		T_EQ(n, 2);
		for (int k = 0; k < n; k++) {
			T_EQ(h[k].flags, 0);
			T_CHECK_MSG(h[k].has_report && h[k].report == local[i].report,
			            "RSSI %d, frame %d: has_report %d, report %02X", local[i].rssi, k, h[k].has_report, (unsigned)h[k].report);
		}
	}
	stop();

	T_CASE("the parrot's echo says how strong the receiver had the one who spoke, and names nobody");
	start(ON);
	engine_parrot_arm(R.eng, true);
	quiet(200);
	fresh();
	local_over(100);                                /* [radio.*] smeter_rssi_hi as it comes: S9+40 */
	long from = 0;
	while (from < n_dac / PERIOD && was_state[from] != ENG_PARROT) from++;
	T_CHECK_MSG(from < n_dac / PERIOD, "no echo in %ld s", n_dac / RATE);
	n = receive(dac, n_dac, h, 16);
	T_CHECK_MSG(n == 1 && !strcmp(h[0].call, "N0TEST") && h[0].has_report && h[0].report == 0x0D && !h[0].has_remote,
	            "%d frames: %s report %02X %s", n, n ? h[0].call : "", n ? (unsigned)h[0].report : 0u, n ? h[0].remote : "");
	stop();
}

int main(void)
{
	if (module_start(&M, "0,434.9250,434.9250,0000,1,0000") != 0) { perror("module"); return 2; }
	dev = sa818_open(M.port, 9600);
	if (!dev) { t_log_dump(); return 2; }
	sw = serial_worker_new();
	serial_worker_attach(sw, 0, dev);
	serial_worker_run(sw);
	rx_init();
	speakers();
	the_frame();
	the_signal();
	under_a_voice();
	no_tone();
	the_hotspot();
	serial_worker_stop(sw);
	serial_worker_free(sw);
	module_stop(&M);
	free(voice);
	free(rx_y);
	return t_done("subaudio");
}
