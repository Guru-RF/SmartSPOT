/* test_station.c — a station's own data frame on the receiver ([subaudio] input in config.h, subaudio.h, audio_station()
 * in audio.h, docs/SUBAUDIO.md): what a station's radio sends under its voice is read, and nothing else is taken for it;
 * it counts while the squelch is open and lasts for that one opening; the status on the control port says it; and it is
 * not in the sound that goes on. All of that is so unless the configuration says input = false: then nothing of it is
 * there. What the hotspot itself sends is the same either way.
 *
 * The program does not send such a frame. The transmitter here was written from the documents, docs/SUBAUDIO.md for the
 * signal and TailChaser's docs/SUBAUDIO-INPUT.md for the frame, and is first held to the seven frames of that second one,
 * which another implementation of the same text made. Real subaudio.c, audio.c, engine.c, radio.c and control.c on the
 * stand-ins of rig.c: files and arithmetic, nothing that came in over the air. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "control.h"
#include "subaudio.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <sys/socket.h>
#include <unistd.h>

#define PORT 18955

/* ================= a station's radio, from the documents ================= */

typedef struct {
	int     head, words;            /* the header's twelve bits, and how many words of twelve the body has */
	uint8_t body[18];               /* with the CRC */
	uint8_t bit[24 * 13];           /* all of it after the sync word, in the order it goes out, not scrambled yet */
} frame_t;

static uint32_t tx_golay(unsigned w)    /* the check bits by a shift register that divides, then the parity */
{
	unsigned reg = 0;
	for (int b = 11; b >= 0; b--) {
		unsigned in = (w >> b & 1) ^ (reg >> 10 & 1);
		reg = reg << 1 & 0x7FF;
		if (in) reg ^= 0x475;
	}
	uint32_t c = w << 11 | reg;
	return c << 1 | (uint32_t)(__builtin_popcount(c) & 1);
}
static unsigned tx_crc(const uint8_t *p, int n)
{
	unsigned c = 0xFFFF;
	for (int i = 0; i < 8 * n; i++) {
		unsigned top = (c >> 15) ^ (p[i / 8] >> (7 - i % 8) & 1u);
		c = (c << 1 & 0xFFFF) ^ (top ? 0x1021 : 0);
	}
	return c;
}
static void tx_call(const char *call, uint8_t to[6])
{
	uint64_t v = 0;
	for (int i = 0, end = 0; i < 9; i++) {
		char c = end ? '\0' : call[i];
		if (!c) end = 1;
		v = v * 40 + (uint64_t)(!c ? 0 : c >= 'A' && c <= 'Z' ? c - 'A' + 1 : c >= '0' && c <= '9' ? c - '0' + 27 : c == '/' ? 37 : c == '-' ? 38 : 39);
	}
	for (int i = 0; i < 6; i++) to[i] = (uint8_t)(v >> (40 - 8 * i));
}
/* The words of the header and the body, and their bits: the first of every word of the body, the second of every word, ... */
static void tx_code(frame_t *f)
{
	uint32_t c = tx_golay((unsigned)f->head);
	for (int b = 0; b < 24; b++) f->bit[b] = c >> (23 - b) & 1;
	for (int k = 0; k < f->words; k++) {
		unsigned w = 0;
		for (int b = 12 * k; b < 12 * k + 12; b++) w = w << 1 | (f->body[b / 8] >> (7 - b % 8) & 1u);
		c = tx_golay(w);
		for (int b = 0; b < 24; b++) f->bit[24 + b * f->words + k] = c >> (23 - b) & 1;
	}
}
/* A frame of this header that says these n bytes; what they do not fill is 0. */
static frame_t tx_frame(int head, const uint8_t *say, int n)
{
	frame_t f = { .head = head, .words = 6 + 2 * (head >> 5 & 3) };
	uint8_t all[2 + 18] = { (uint8_t)(head >> 8), (uint8_t)head };
	int     len = f.words * 3 / 2;
	memcpy(all + 2, say, (size_t)(n < len - 2 ? n : len - 2));
	unsigned crc = tx_crc(all, len);
	all[len] = (uint8_t)(crc >> 8);
	all[len + 1] = (uint8_t)crc;
	memcpy(f.body, all + 2, (size_t)len);
	tx_code(&f);
	return f;
}
static frame_t about(const char *call, int power, int type, int firmware)       /* the frame a radio sends: eight words */
{
	uint8_t say[10] = { [6] = (uint8_t)power, (uint8_t)type, (uint8_t)(firmware >> 8), (uint8_t)firmware };
	tx_call(call, say);
	return tx_frame(0x420, say, 10);
}
static frame_t where(const char *call, long lat, long lon, int ambiguity)
{
	uint8_t say[13] = { [6] = (uint8_t)(lat >> 16), (uint8_t)(lat >> 8), (uint8_t)lat,
	                    (uint8_t)(lon >> 16), (uint8_t)(lon >> 8), (uint8_t)lon, (uint8_t)ambiguity };
	tx_call(call, say);
	return tx_frame(0x4C0, say, 13);
}
/* As turns, one a symbol: the run-in, the sync word, and the bits with the fixed sequence on them. */
#define SYMS (20 + 12 * 13)
static int tx_symbols(const frame_t *f, char d[SYMS + 1])
{
	int      n = sprintf(d, "03031330112330120202");
	unsigned reg = 0x1FF;
	for (int i = 0; i < 24 * (1 + f->words); i += 2) {
		int two = 0;
		for (int b = 0; b < 2; b++) {
			two = two << 1 | (f->bit[i + b] ^ (int)(reg & 1));
			reg = reg >> 1 | ((reg ^ reg >> 5) & 1) << 8;
		}
		d[n++] = (char)('0' + two);
	}
	d[n] = '\0';
	return n;
}
static double tx_pulse(double t)
{
	const double a = 0.25;
	if (fabs(t) < 1e-9) return 1 - a + 4 * a / M_PI;
	if (fabs(fabs(t) - 1 / (4 * a)) < 1e-9)
		return a / sqrt(2) * ((1 + 2 / M_PI) * sin(M_PI / (4 * a)) + (1 - 2 / M_PI) * cos(M_PI / (4 * a)));
	return (sin(M_PI * t * (1 - a)) + 4 * a * t * cos(M_PI * t * (1 + a))) / (M_PI * t * (1 - 16 * a * a * t * t));
}
/* As sound, `db` dBFS RMS, added to what is there. Returns how many samples it takes. */
static long tx_sound(const frame_t *f, double db, int rate, int16_t *to)
{
	static const int TURN[4] = { 1, 3, -1, -3 };    /* 00, 01, 10, 11, in eighths of a turn */
	static double    h[12 * 1536 + 1];
	const int        sps = rate * 4 / 125;
	char             d[SYMS + 1];
	double           phase[SYMS], a = 32768 * pow(10, db / 20) * sqrt(2);
	int              n = tx_symbols(f, d), at = 0;
	for (int k = 0; k < n; k++) { at += TURN[d[k] - '0']; phase[k] = at * M_PI / 4; }
	for (int i = 0; i <= 12 * sps; i++) h[i] = tx_pulse((double)i / sps - 6);
	long len = (long)(n - 1 + 12) * sps + 1;
	for (long i = 0; i < len; i++) {
		double re = 0, im = 0, w = 2 * M_PI * 280 * (double)i / rate;
		for (long k = i / sps < n ? i / sps : n - 1; k >= 0 && i - k * sps <= 12 * sps; k--) {
			re += h[i - k * sps] * cos(phase[k]);
			im += h[i - k * sps] * sin(phase[k]);
		}
		to[i] = (int16_t)lrint(to[i] + a * (re * cos(w) - im * sin(w)));
	}
	return len;
}

/* ================= the frames, and the receiver by itself ================= */

/* TailChaser's docs/SUBAUDIO-INPUT.md, "Frames to check an implementation against", in its order: the header, what the body
 * says without the CRC, the symbols; and what a receiver has to make of it. */
static const struct {
	int         head, n;
	uint8_t     say[13];
	const char *symbols;
	int         kind;
	const char *call, *radio, *firmware;
	int         type;
	double      watts, lat, lon;
	int         ambiguity;
} DOC[] = {
	{ 0x420, 10, { 0x5B, 0x9C, 0x64, 0x58, 0xF0, 0x00, 0x72, 0x01, 0x08, 0x83 },
	  "03031330112330120202233120131032012211322221120120100113211130200323123330221021013100211323331233200101233033202323221101122003",
	  SUBAUDIO_ABOUT, "ON4XXX", "PortaRF", "1.2.3", 1, 5, 0, 0, 0 },
	{ 0x400, 7, { 0x5B, 0x9E, 0x39, 0x55, 0x6B, 0xC0, 0x32 },
	  "03031330112330120202233320012003003202020032113032203232213232210231031311002320222233331111203000023212",
	  SUBAUDIO_ABOUT, "ON6URE/P", "", "", 0, 0.5, 0, 0, 0 },
	{ 0x420, 10, { 0x5C, 0x37, 0x6B, 0x96, 0x88, 0x00, 0x99, 0x02, 0xC2, 0xC3 },
	  "03031330112330120202233120131032120213113210021022202302033010013331003302300221223121200310313211232032322032011323332023201111",
	  SUBAUDIO_ABOUT, "OR7F-9", "SmartSPOT", "24.11.3", 2, 25, 0, 0, 0 },
	{ 0x440, 13, { 0x19, 0xBC, 0x01, 0xDB, 0x8E, 0x00, 0x00, 0xF0, 0x02, 0x40, 0xA5, 0x5A, 0x01 },
	  "03031330112330120202232320300122022122231200302222003313113201212132202010021220102031012130030131112120002200232322323202332231111311200303122213310000",
	  SUBAUDIO_ABOUT, "DL1ABC", "", "0.9.0", 240, 0, 0, 0, 0 },
	{ 0x4C0, 13, { 0x5B, 0x9C, 0x64, 0x58, 0xF0, 0x00, 0x48, 0xD8, 0x6E, 0x02, 0x0F, 0x6C, 0x00 },
	  "03031330112330120202230320333000013020313201312222013333103300133222003310102301000212200131332121031322001110310102003102223221320123033331202330012202",
	  SUBAUDIO_WHERE, "ON4XXX", "", "", 0, 0, 51.21944, 2.89721, 0 },
	{ 0x4C0, 13, { 0x5B, 0x9E, 0x39, 0x55, 0x6B, 0xC0, 0xCF, 0xC0, 0x52, 0x0D, 0x1A, 0x01, 0x02 },
	  "03031330112330120202230320333000000020312310312232113031010131130113231302013200120212212303201120000133120110000032202113331311320230333232202222110011",
	  SUBAUDIO_WHERE, "ON6URE/P", "", "", 0, 0, -33.92490, 18.42409, 2 },
	{ 0x4C0, 13, { 0x5C, 0x37, 0x6B, 0x96, 0x88, 0x00, 0x39, 0xE7, 0x14, 0xCB, 0x5F, 0x9E, 0x00 },
	  "03031330112330120202230320333000122220121211012321013130021211312330030320003221223023312313101333101232113130312301022211333211211213111223130133123132",
	  SUBAUDIO_WHERE, "OR7F-9", "", "", 0, 0, 40.71280, -74.00601, 0 },
};
enum { DOCS = sizeof DOC / sizeof DOC[0] };

static int16_t air[48000 * 60];
static frame_t doc(int i) { return tx_frame(DOC[i].head, DOC[i].say, DOC[i].n); }

/* Is this what the document's frame i says? */
static bool says(const subaudio_heard_t *h, int i)
{
	char fw[SUBAUDIO_FIRMWARE], lat[2][16], lon[2][16];
	subaudio_firmware(h->firmware, fw);
	snprintf(lat[0], sizeof lat[0], "%.5f", subaudio_degrees(h->lat, 90));
	snprintf(lat[1], sizeof lat[1], "%.5f", DOC[i].lat);
	snprintf(lon[0], sizeof lon[0], "%.5f", subaudio_degrees(h->lon, 180));
	snprintf(lon[1], sizeof lon[1], "%.5f", DOC[i].lon);
	return h->kind == DOC[i].kind && !strcmp(h->call, DOC[i].call) && !strcmp(fw, DOC[i].firmware) && h->type == DOC[i].type &&
	       !strcmp(subaudio_type_name(h->type), DOC[i].radio) && fabs(subaudio_power_w(h->power) - DOC[i].watts) < 1e-9 &&
	       !strcmp(lat[0], lat[1]) && !strcmp(lon[0], lon[1]) && h->ambiguity == DOC[i].ambiguity;
}
/* Everything the program's receiver finds in n samples, given to it in pieces of any size. */
static int find(const int16_t *pcm, long n, int rate, subaudio_heard_t *to, int room)
{
	static const int PIECE[] = { 320, 1, 37, 960, 160, 7 };
	subaudio_dec_t  *d = subaudio_dec_new(rate);
	subaudio_heard_t h;
	int              got = 0;
	T_CHECK(d != NULL);
	for (long i = 0, k = 0; d && i < n; k++) {
		int m = PIECE[k % 6] < n - i ? PIECE[k % 6] : (int)(n - i);
		if (subaudio_dec_run(d, pcm + i, m, 1, &h) && got++ < room) to[got - 1] = h;
		i += m;
	}
	subaudio_dec_free(d);
	return got;
}
/* One frame, half a second of nothing before and after it: is it taken? */
static bool taken(const frame_t *f, subaudio_heard_t *h)
{
	memset(air, 0, sizeof(int16_t) * 7 * RATE);
	long n = tx_sound(f, -30, RATE, air + RATE / 2);
	memset(h, 0, sizeof *h);
	return find(air, n + RATE, RATE, h, 1) == 1;
}

static void the_frames(void)
{
	subaudio_heard_t h[4];
	T_CASE("the seven frames of the document, symbol by symbol, from the transmitter of this test");
	for (int i = 0; i < DOCS; i++) {
		char    d[SYMS + 1];
		frame_t f = doc(i);
		tx_symbols(&f, d);
		T_CHECK_MSG(!strcmp(d, DOC[i].symbols), "frame %d: %s", i, d);
	}
	static const int RATES[] = { 16000, 8000, 32000, 48000 };
	T_CASE("... and each of them back from the program's receiver, no bit wrong, as loud as it was, at every rate");
	for (int r = 0; r < 4; r++)
		for (int i = 0; i < DOCS; i++) {
			double  db = i % 2 ? -45 : -20;
			frame_t f = doc(i);
			memset(air, 0, sizeof(int16_t) * 7 * (size_t)RATES[r]);
			long len = tx_sound(&f, db, RATES[r], air + 1234), n = find(air, 1234 + len + RATES[r] / 40, RATES[r], h, 4);
			/* it is there within 25 ms of the end of its last pulse */
			T_CHECK_MSG(n == 1 && says(&h[0], i) && !h[0].mended && fabs(h[0].level_db - db) < 0.5,
			            "%d Hz, frame %d: %ld taken, %s type %d, %d bits put right, %.1f dBFS for %.0f", RATES[r], i, n, h[0].call, h[0].type, h[0].mended, h[0].level_db, db);
		}
	T_CASE("no receiver for a rate that has no whole number of samples in a symbol, or that nobody runs at");
	T_CHECK(!subaudio_dec_new(44100) && !subaudio_dec_new(11025) && !subaudio_dec_new(0) && !subaudio_dec_new(96000));

	T_CASE("what the numbers stand for");
	T_CHECK(subaudio_power_w(0x72) == 5 && subaudio_power_w(0x32) == 0.5 && subaudio_power_w(0x99) == 25 && subaudio_power_w(0xCA) == 100);
	T_CHECK(subaudio_power_w(0x01) == 0.01 && subaudio_power_w(0xFF) == 630 && subaudio_power_w(0x00) == 0 && subaudio_power_w(0xC0) == 0);
	T_CHECK(!strcmp(subaudio_type_name(3), "RT-950 Pro (Ferrite)") && !subaudio_type_name(0)[0] && !subaudio_type_name(4)[0] && !subaudio_type_name(255)[0]);
	char fw[SUBAUDIO_FIRMWARE];
	subaudio_firmware(0xFFFF, fw); T_CHECK_MSG(!strcmp(fw, "31.31.63"), "%s", fw);
	subaudio_firmware(0, fw); T_CHECK_MSG(!fw[0], "%s", fw);
	T_CHECK(subaudio_degrees(-8388608, 90) == -90 && subaudio_degrees(-8388608, 180) == -180 && fabs(subaudio_degrees(8388607, 90) - 89.99999) < 1e-5);
}

static void what_is_taken(void)
{
	subaudio_heard_t h;
	frame_t f;

	T_CASE("three wrong bits in every word are put right, four in one are the end of the frame");
	f = about("ON4XXX", 0x72, 1, 0x0883);
	for (int b = 0; b < 24; b += 8) f.bit[b] ^= 1;
	for (int k = 0; k < f.words; k++)
		for (int j = 0; j < 3; j++) f.bit[24 + ((5 * k + 7 * j) % 24) * f.words + k] ^= 1;
	T_CHECK_MSG(taken(&f, &h) && says(&h, 0) && h.mended == 27, "%s, %d bits put right", h.call, h.mended);
	for (int k = -1; k < 8; k++) {
		f = about("ON4XXX", 0x72, 1, 0x0883);
		for (int j = 0; j < 4; j++) f.bit[k < 0 ? 1 + 6 * j : 24 + (2 + 6 * j) * f.words + k] ^= 1;
		T_CHECK_MSG(!taken(&f, &h), "word %d: %s", k, h.call);
	}
	T_CASE("a burst of 24 wrong bits in a row, on the body of eight words");
	f = about("ON4XXX", 0x72, 1, 0x0883);
	for (int b = 60; b < 84; b++) f.bit[b] ^= 1;
	T_CHECK_MSG(taken(&f, &h) && says(&h, 0) && h.mended == 24, "%s, %d bits put right", h.call, h.mended);

	T_CASE("whole words and a CRC that is wrong: dropped, whichever of its bytes it is, the header's too");
	for (int i = 0; i < 12; i++) {
		f = about("ON4XXX", 0x72, 1, 0x0883);
		f.body[i] ^= 0x10;
		tx_code(&f);
		T_CHECK_MSG(!taken(&f, &h), "byte %d: %s", i, h.call);
	}
	f = about("ON4XXX", 0x72, 1, 0x0883);
	f.head ^= 0x01;                                 /* a bit that means nothing, but the CRC has it */
	tx_code(&f);
	T_CHECK(!taken(&f, &h));

	T_CASE("a node's frame (version 0) and versions to come are dropped, and so are the kinds that nobody has given out");
	uint8_t say[16] = { 0 };
	tx_call("ON0TST", say);
	for (int k = 0; k < 8; k++)
		for (int v = 0; v < 4; v++) {
			f = tx_frame(v << 10 | k << 7 | 1 << 5, say, 10);
			T_CHECK_MSG(taken(&f, &h) == (v == 1 && k == 0), "version %d kind %d: %s", v, k, h.call);
		}

	T_CASE("a position is taken with ten words only, and never for 0 north 0 east");
	for (int nn = 0; nn < 4; nn++) {
		say[6] = 0x48; say[9] = 0x02;
		f = tx_frame(0x480 | nn << 5, say, 13);
		T_CHECK_MSG(taken(&f, &h) == (nn == 2), "%d words: %s", f.words, h.call);
	}
	f = where("ON4XXX", 0, 0, 0);
	T_CHECK(!taken(&f, &h));
	f = where("ON4XXX", 0, 1, 0);
	T_CHECK(taken(&f, &h) && h.lat == 0 && h.lon == 1);
	f = where("ON4XXX", -1, 0, 0);
	T_CHECK(taken(&f, &h) && h.lat == -1 && h.lon == 0);
	f = where("ON4XXX", -8388608, 8388607, 0);
	T_CHECK(taken(&f, &h) && h.lat == -8388608 && h.lon == 8388607);
	T_CASE("how much was taken off a position: three bits, of which 5, 6 and 7 are 4; the other five are not looked at");
	for (int amb = 0; amb < 8; amb++) {
		f = where("ON4XXX", 4774000, 135000, amb | (amb & 1 ? 0xF8 : 0));
		T_CHECK_MSG(taken(&f, &h) && h.ambiguity == (amb > 4 ? 4 : amb), "%d: %d", amb, h.ambiguity);
	}

	T_CASE("the five bits of the header that have no meaning are not looked at, nor are the bytes to come; a power of nothing is none");
	for (int nn = 0; nn < 4; nn++) {
		uint8_t all[16] = { [6] = 0xC0, 3, 0x08, 0x83, 0xA5, 0x5A, 0x01, 0xFF, 0x77, 0x11 };
		tx_call("DL1ABC", all);
		f = tx_frame(0x400 | nn << 5 | 0x15, all, 16);
		T_CHECK_MSG(taken(&f, &h) && !strcmp(h.call, "DL1ABC") && h.power == 0 && h.type == (nn ? 3 : 0) && h.firmware == (nn ? 0x0883 : 0),
		            "%d words: %s type %d power %d", f.words, h.call, h.type, h.power);
	}
	T_CASE("a frame that names nobody is none");
	f = about("", 0x72, 1, 0x0883);
	T_CHECK(!taken(&f, &h));

	T_CASE("a frame that is cut off is lost, and the receiver begins anew after a gap");
	f = doc(0);
	memset(air, 0, sizeof(int16_t) * 12 * RATE);
	long n = tx_sound(&f, -30, RATE, air);
	T_EQ(find(air, n - 600, RATE, &h, 1), 0);       /* 37 ms before the end of the last pulse */
	subaudio_dec_t *d = subaudio_dec_new(RATE);
	T_CHECK(!subaudio_dec_run(d, air, RATE * 3, 1, &h));
	subaudio_dec_reset(d);
	T_CHECK(!subaudio_dec_run(d, air + RATE * 3, (int)n - RATE * 3 + RATE, 1, &h));
	T_CHECK(subaudio_dec_run(d, air, (int)n + 400, 1, &h) && says(&h, 0));
	subaudio_dec_free(d);
}

/* ================= under a voice, beside a tone, in noise ================= */

static int16_t *voice;          /* the four speakers of speech/, one after the other, as a station's radio sends them: */
static long     n_voice;        /* with nothing where the data is */
static void speakers(void)
{
	static const char *const WHO[] = { "cmu_us_bdl_arctic_a0005.wav", "cmu_us_clb_arctic_a0003.wav",
	                                   "cmu_us_rms_arctic_a0009.wav", "cmu_us_slt_arctic_a0002.wav" };
	for (int k = 0; k < 4; k++) {
		int16_t *p;
		int      n = sig_wav(WHO[k], &p) / PERIOD * PERIOD;
		sig_gain(p, n, -16 - sig_rms_db(p, n));
		voice = realloc(voice, (size_t)(n_voice + n) * sizeof *voice);
		memcpy(voice + n_voice, p, (size_t)n * sizeof *p);
		n_voice += n;
		free(p);
	}
	subaudio_clear_t c;
	subaudio_clear_init(&c, RATE);
	subaudio_clear_run(&c, voice, (int)n_voice, 1);
}
static void talk(int16_t *to, long n) { for (long i = 0; i < n; i++) to[i] = voice[i % n_voice]; }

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
		sum += 2 * (re * re + im * im) / (0.375 * n * RATE);
	}
	return 10 * log10(sum / (32768.0 * 32768.0) + 1e-12);
}

static void on_a_channel(void)
{
	enum { SECS = 60, EVERY = 6 };                  /* a frame and then some, ten times */
	subaudio_heard_t h[16];
	T_CASE("under a voice, beside a CTCSS tone 12 dB over it, with noise 10 dB under it, at two levels");
	for (int k = 0; k < 2; k++) {
		static const double TONE[] = { 254.1, 88.5 };
		double db = k ? -36 : -24;
		talk(air, (long)SECS * RATE);
		sig_gain(air, SECS * RATE, db + 30);
		for (int i = 0; i < SECS / EVERY; i++) {
			frame_t f = doc(i % DOCS);
			tx_sound(&f, db, RATE, air + (long)i * EVERY * RATE);
		}
		sig_tone(air, SECS * RATE, TONE[k], db + 12 + 3);              /* its peak */
		sig_noise(air, SECS * RATE, db - 10 + 23.1);                   /* 23 dB of 8 kHz more than in the data's own 39 Hz */
		int n = find(air, (long)SECS * RATE, RATE, h, 16), right = 0;
		for (int j = 0, i = 0; j < n && j < 16; j++)
			while (i < SECS / EVERY)
				if (says(&h[j], i++ % DOCS)) { right++; break; }
		T_CHECK_MSG(n >= 9 && right == n, "%d of 10 frames, %d of them right", n, right);
		printf("  under a voice, with a tone of %.1f Hz 12 dB over it and noise 10 dB under it: %d of 10 frames at %.0f dBFS\n", TONE[k], right, db);
	}
	T_CASE("nothing where there is nothing: a voice with a tone, one that goes into the band, noise, silence, full scale");
	talk(air, (long)SECS * RATE);
	sig_tone(air, SECS * RATE, 254.1, -15);
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
	int16_t *raw;
	int      n_raw = sig_wav("cmu_us_slt_arctic_a0002.wav", &raw);
	for (long i = 0; i < (long)SECS * RATE; i++) air[i] = raw[i % n_raw];
	free(raw);
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
	memset(air, 0, (size_t)SECS * RATE * sizeof *air);
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
	sig_noise(air, SECS * RATE, -20);
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
	for (long i = 0; i < (long)SECS * RATE; i++) air[i] = i / 40 % 2 ? 32767 : -32768;
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
	T_CASE("... and what a hotspot sends of itself, for as long as it goes on");
	subaudio_info_t me = { .call = "ON0TST", .mode = SUBAUDIO_SVXLINK, .has_tg = true, .tg = 8670, .remote = "ON4XXX" };
	subaudio_wire_t w;
	subaudio_enc_t  e;
	subaudio_wire(&me, &w);
	T_CHECK(subaudio_enc_init(&e, RATE, -30));
	memset(air, 0, (size_t)SECS * RATE * sizeof *air);
	subaudio_enc_add(&e, air, SECS * RATE, 1, &w);
	T_CHECK(e.frames >= 8);
	subaudio_enc_free(&e);
	T_EQ(find(air, (long)SECS * RATE, RATE, h, 16), 0);
}

/* ================= the hotspot ================= */

static rig_t      R;
static control_t *ctl;
static int        fd, states;           /* who looks: a client of the control port, and the snapshots it got */
static char       snap[60000];          /* the last one */
static int16_t    dac[RATE * 60];
static long       n_dac;

static void listen_in(const int16_t *lr, int frames)
{
	for (int i = 0; i < frames && n_dac < (long)(sizeof dac / sizeof dac[0]); i++) dac[n_dac++] = lr[2 * i];
}
static void hear(void)
{
	static char   raw[200000];
	static size_t n;
	ssize_t g;
	while ((g = read(fd, raw + n, sizeof raw - 1 - n)) > 0) {
		n += (size_t)g;
		raw[n] = '\0';
		char *from = raw, *end;
		while ((end = strchr(from, '\n'))) {
			*end = '\0';
			if (strstr(from, "\"type\":\"state\"")) { snprintf(snap, sizeof snap, "%.50000s", from); states++; }
			from = end + 1;
		}
		n -= (size_t)(from - raw);
		memmove(raw, from, n + 1);
	}
}
static void turn(const int16_t *pcm)
{
	int  fds[CONTROL_MAX_CLIENTS];
	bool want[CONTROL_MAX_CLIENTS];
	rig_period(&R, pcm);
	control_tick(ctl, rig_now);
	control_on_accept(ctl);
	int k = control_client_fds(ctl, fds, want);
	for (int j = 0; j < k; j++) {
		control_on_client_readable(ctl, fds[j]);
		if (want[j]) control_on_client_writable(ctl, fds[j]);
	}
	hear();
}
static void quiet(int ms) { for (int t = 0; t < ms; t += 20) turn(NULL); }
static void play(const int16_t *pcm, long n) { for (long i = 0; i + PERIOD <= n; i += PERIOD) turn(pcm + i); }

static void start(const char *conf, bool gate)
{
	rig_load(&R.cfg, conf);
	R.gate = gate;
	R.cfg.control.enabled = true;
	snprintf(R.cfg.control.bind, sizeof R.cfg.control.bind, "127.0.0.1:%d", PORT);
	rig_start(&R, NULL, NULL);
	ctl = control_new(&R.cfg, R.eng, R.audio);
	if (!ctl) { t_log_dump(); exit(2); }
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(PORT), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&a, sizeof a) != 0) { perror("connect"); exit(2); }
	fcntl(fd, F_SETFL, O_NONBLOCK);
	if (write(fd, "{\"cmd\":\"nothing\"}\n", 18) != 18) exit(2);
	snap[0] = '\0';
	for (int i = 0; i < 100 || (i < 2000 && !snap[0]); i++) turn(NULL);
	T_CHECK(snap[0] != '\0');
	rig_heard = listen_in;
	rig_clear();
	n_dac = 0;
	states = 0;
}
static void stop(void)
{
	rig_heard = NULL;
	control_free(ctl);
	close(fd);
	rig_stop(&R);
}
/* What the last snapshot says of the station: the object, whole. */
static const char *told(void)
{
	static char t[500];
	const char *p = strstr(snap, "\"station\":");
	int deep = 0, n = 0;
	for (p = p ? p + 10 : ""; *p && n < (int)sizeof t - 1; ) {
		deep += (*p == '{') - (*p == '}');
		t[n++] = *p++;
		if (!deep) break;
	}
	t[n] = '\0';
	return t;
}
static const char *asked(void) { control_push_state(ctl); turn(NULL); return told(); }     /* now, whether it changed or not */
static audio_station_t now(void)
{
	audio_station_t s = { .call = "?" };
	T_CHECK(audio_station(R.audio, 0, &s));
	return s;
}
#define SAYS(text, want) do { const char *t_ = (text); T_CHECK_MSG(!strcmp(t_, want), "%s, not %s", t_, want); } while (0)
#define INPUT  "[subaudio]\nenable = false\ninput = true\n"
#define OFF    "[subaudio]\nenable = false\ninput = false\n"
#define NOBODY "{\"decode\":true,\"call\":\"\",\"radio\":\"\",\"type\":0,\"firmware\":\"\",\"power_w\":0,\"frames\":0,\"level_db\":0.0,\"total_frames\":"

/* An over of a station: a voice, and these frames under it from 300 ms on, a second between them. */
static int16_t over[RATE * 40];
static long    n_over;
static void station(const frame_t *f, int n, double db)
{
	long at = RATE * 3 / 10;
	talk(over, (long)(sizeof over / sizeof over[0]));
	for (int i = 0; i < n; i++) at += tx_sound(&f[i], db, RATE, over + at) + (i + 1 < n ? RATE : 0);
	n_over = (at + 200 + PERIOD) / PERIOD * PERIOD;                 /* and the operator lets go: the receiver's 25 ms are not over */
}

/* Nobody wrote `input` in the configuration: the hotspot listens, and says who it hears. */
static void as_it_comes(void)
{
	static const struct { const char *what, *conf; } AS[] = {
		{ "a configuration without [subaudio]: a station is read, and the status has it", "" },
		{ "... with a [subaudio] that does not say input: the same", "[subaudio]\nenable = true\nlevel_db = -30\n" },
		{ "... and when the hotspot sends nothing of itself", "[subaudio]\nenable = false\n" },
	};
	frame_t f = doc(0);
	station(&f, 1, -30);
	for (int k = 0; k < (int)(sizeof AS / sizeof AS[0]); k++) {
		T_CASE(AS[k].what);
		t_log_reset();
		start(AS[k].conf, true);
		T_EQ(t_log_count("listening for a station"), 1);
		SAYS(asked(), NOBODY "0}");
		rig_squelch(&R, true);
		play(over, n_over);
		SAYS(told(), "{\"decode\":true,\"call\":\"ON4XXX\",\"radio\":\"PortaRF\",\"type\":1,\"firmware\":\"1.2.3\",\"power_w\":5,"
		             "\"frames\":1,\"level_db\":-30.0,\"total_frames\":1}");
		rig_squelch(&R, false);
		quiet(300);
		stop();
	}
}

static void it_is_known(void)
{
	frame_t f[3] = { doc(0), doc(4), doc(0) };
	T_CASE("a station says who it is: the status has it as soon as its frame is over, in an over that goes on");
	for (int gate = 0; gate < 2; gate++) {          /* the voice gate, as a hotspot with links has it, and without */
		start(INPUT, gate);
		SAYS(asked(), NOBODY "0}");
		station(f, 3, -30);
		rig_squelch(&R, true);
		long first = RATE * 3 / 10 + (128 - 1 + 12) * 512, at = 0;
		states = 0;
		for (; at < n_over && !states; at += PERIOD) turn(over + at);
		T_CHECK_MSG(at > first && at < first + RATE * 45 / 1000, "after %ld samples, the frame ends at %ld", at, first);
		SAYS(told(), "{\"decode\":true,\"call\":\"ON4XXX\",\"radio\":\"PortaRF\",\"type\":1,\"firmware\":\"1.2.3\",\"power_w\":5,"
		             "\"frames\":1,\"level_db\":-30.0,\"total_frames\":1}");
		T_CASE("... then where it is, and when it said so; what it said of itself stays");
		int64_t from = (int64_t)time(NULL);
		for (states = 0; at < n_over && !states; at += PERIOD) turn(over + at);
		audio_station_t s = now();
		char want[400];
		snprintf(want, sizeof want, "{\"decode\":true,\"call\":\"ON4XXX\",\"radio\":\"PortaRF\",\"type\":1,\"firmware\":\"1.2.3\",\"power_w\":5,"
		         "\"frames\":2,\"level_db\":%.1f,\"total_frames\":2,\"position\":{\"lat\":51.21944,\"lon\":2.89721,\"ambiguity\":0,\"heard\":%lld}}",
		         (double)s.level_db, (long long)s.heard);
		SAYS(told(), want);
		T_CHECK_MSG(s.heard >= from && s.heard <= (int64_t)time(NULL) && fabs(s.level_db + 30) < 0.5, "heard at %lld, now %lld, %.2f dBFS",
		            (long long)s.heard, (long long)time(NULL), s.level_db);
		for (; at < n_over; at += PERIOD) turn(over + at);
		s = now();
		T_CHECK_MSG(s.frames == 3 && s.total == 3 && s.placed && !strcmp(s.call, "ON4XXX"), "%u frames, %u since the start", s.frames, s.total);
		T_CASE("the squelch closes: it is forgotten, and who looks is told; the count since the start stays");
		states = 0;
		rig_squelch(&R, false);
		quiet(300);
		T_EQ(states, 1);
		SAYS(told(), NOBODY "3}");
		T_CASE("nobody is told anything while nothing changes, and the next over is nobody's until it says whose it is");
		states = 0;
		talk(over, 6 * RATE);
		rig_squelch(&R, true);
		play(over, 6 * RATE);
		T_EQ(states, 0);
		SAYS(asked(), NOBODY "3}");
		rig_squelch(&R, false);
		quiet(300);
		stop();
	}
}

static void when_it_counts(void)
{
	frame_t f = doc(0), g = about("OR7F-9", 0x99, 2, 0xC2C3), p = doc(4);
	audio_station_t s;

	T_CASE("a frame under a closed squelch is dropped; the same one a moment later under an open one is taken");
	start(INPUT, false);
	station(&f, 1, -30);
	states = 0;
	play(over, n_over);
	quiet(500);
	SAYS(asked(), NOBODY "0}");
	rig_squelch(&R, true);
	play(over, n_over);
	s = now();
	T_CHECK_MSG(s.frames == 1 && s.total == 1 && !strcmp(s.call, "ON4XXX"), "%s, %u frames", s.call, s.frames);

	T_CASE("closed and open again before anybody looked: another opening, and nobody has said anything in it");
	rig_squelch_blink(&R);
	s = now();
	T_CHECK_MSG(!s.call[0] && !s.frames && s.total == 1, "%s, %u frames", s.call, s.frames);
	quiet(100);
	SAYS(told(), NOBODY "1}");
	rig_squelch(&R, false);
	quiet(500);

	T_CASE("the squelch opened late, after the frame began: it is whole all the same");
	play(over, 2 * RATE);
	rig_squelch(&R, true);
	play(over + 2 * RATE, n_over - 2 * RATE);
	s = now();
	T_CHECK_MSG(s.frames == 1 && !strcmp(s.call, "ON4XXX"), "%s, %u frames", s.call, s.frames);
	rig_squelch(&R, false);
	quiet(500);

	T_CASE("the squelch closed just before the end, which was still in the sound card: it counts, and then it is forgotten");
	rig_squelch(&R, true);
	play(over, n_over - 2 * PERIOD);
	T_EQ(now().total, 2);
	rig_squelch(&R, false);
	play(over + n_over - 2 * PERIOD, 2 * PERIOD);
	T_EQ(now().total, 3);
	quiet(500);
	SAYS(asked(), NOBODY "3}");
	T_CASE("... and a frame that ends long after it is dropped");
	rig_squelch(&R, true);
	play(over, n_over - 25 * PERIOD);
	rig_squelch(&R, false);
	play(over + n_over - 25 * PERIOD, 25 * PERIOD);
	quiet(500);
	SAYS(asked(), NOBODY "3}");

	T_CASE("a quick re-key: what the sound card still had of the over before is not said of the new one");
	rig_squelch(&R, true);
	play(over, n_over - 4 * PERIOD);
	rig_squelch(&R, false);
	play(over + n_over - 4 * PERIOD, PERIOD);
	rig_buffered = 3 * PERIOD;
	rig_squelch(&R, true);
	play(over + n_over - 3 * PERIOD, 3 * PERIOD);
	rig_buffered = 0;
	s = now();
	T_CHECK_MSG(!s.call[0] && s.total == 3, "%s, %u since the start", s.call, s.total);
	play(over, n_over);                             /* ... and the new one is heard as any other */
	s = now();
	T_CHECK_MSG(!strcmp(s.call, "ON4XXX") && s.frames == 1 && s.total == 4, "%s, %u frames, %u since the start", s.call, s.frames, s.total);
	rig_squelch(&R, false);
	quiet(500);

	T_CASE("another station in the same opening: nothing that the first one said is said of it");
	frame_t both[3] = { f, p, g };
	station(both, 3, -30);
	rig_squelch(&R, true);
	play(over, n_over);
	s = now();
	T_CHECK_MSG(!strcmp(s.call, "OR7F-9") && s.type == 2 && s.power == 0x99 && !s.placed && s.frames == 3 && s.total == 7,
	            "%s type %d placed %d, %u frames", s.call, s.type, s.placed, s.frames);
	rig_squelch(&R, false);
	quiet(500);
	both[0] = g; both[1] = p;
	station(both, 2, -30);
	rig_squelch(&R, true);
	play(over, n_over);
	s = now();
	T_CHECK_MSG(!strcmp(s.call, "ON4XXX") && s.placed && !s.type && !s.power && !s.firmware && s.frames == 2, "%s type %d", s.call, s.type);
	rig_squelch(&R, false);
	quiet(500);
	stop();

	T_CASE("a node's frame (version 0) under an open squelch is dropped: no name, no count; a station's right after it is taken");
	start(INPUT, false);
	/* one with all there can be in it is as long as a station's of twelve words, and its CRC is in the same place:
	 * nothing but the version tells the two apart */
	subaudio_info_t me = { .call = "ON0TST", .mode = SUBAUDIO_IDLE, .has_tg = true, .tg = 8670, .has_report = true, .report = 0x59, .remote = "ON4XXX" };
	subaudio_wire_t w;
	subaudio_enc_t  e;
	subaudio_wire(&me, &w);
	T_CHECK(subaudio_enc_init(&e, RATE, -30));
	talk(over, 8 * RATE);
	n_over = 0;
	do subaudio_enc_add(&e, over + n_over, PERIOD, 1, &w); while ((n_over += PERIOD) < 7 * RATE && (!e.frames || e.nsym));
	T_CHECK(e.frames == 1 && !e.nsym);              /* one whole frame */
	subaudio_enc_free(&e);
	rig_squelch(&R, true);
	states = 0;
	play(over, n_over + RATE / 2);
	T_EQ(states, 0);
	SAYS(asked(), NOBODY "0}");
	station(&f, 1, -30);
	play(over, n_over);
	s = now();
	T_CHECK_MSG(s.frames == 1 && !strcmp(s.call, "ON4XXX"), "%s, %u frames", s.call, s.frames);

	T_CASE("while it transmits the hotspot hears nobody, and what it had heard is over");
	audio_set_ptt(R.audio, 0, true);
	play(over, n_over);
	SAYS(asked(), NOBODY "1}");
	audio_set_ptt(R.audio, 0, false);
	play(over, n_over);
	T_EQ(now().total, 2);
	rig_squelch(&R, false);
	quiet(300);
	stop();
}

static bool refused(const char *conf)
{
	char      file[300];
	config_t *c = malloc(sizeof *c);
	snprintf(file, sizeof file, "%s/station.conf", getenv("T_TMPDIR") ? getenv("T_TMPDIR") : "/tmp");
	FILE *f = fopen(file, "w");
	fprintf(f, "[node]\ncallsign = N0TEST\n%s", conf);
	fclose(f);
	config_defaults(c);
	bool no = config_load(c, file) != 0;
	free(c);
	return no;
}
static double loud(const int16_t *p, long n) { return band_db(p, n, 400, 3000); }
#define NO_DIGITS "[dtmf]\nenabled = false\n"       /* a block of a voice that looks like a digit is held back: not in here */

static void where_it_stops(void)
{
	frame_t f = doc(0);
	subaudio_heard_t h[2];
	static int16_t was[RATE * 60];
	long n_was;

	T_CASE("input is on as it comes, in the example too, and apart from enable; input = false turns it off");
	config_t *c = malloc(sizeof *c);
	config_defaults(c);
	T_CHECK(c->subaudio.input && c->subaudio.enable);
	T_EQ(config_load(c, "../../config/smartspotd.conf.example"), 0);
	T_CHECK(c->subaudio.input && c->subaudio.enable && c->subaudio.level_db == -30.0f);
	rig_load(c, "[subaudio]\ninput = on\n");
	T_CHECK(c->subaudio.input && c->subaudio.enable && c->subaudio.level_db == -30.0f);
	rig_load(c, "[subaudio]\nenable = off\n");
	T_CHECK(c->subaudio.input && !c->subaudio.enable);
	rig_load(c, "[subaudio]\ninput = false\n");
	T_CHECK(!c->subaudio.input && c->subaudio.enable && c->subaudio.level_db == -30.0f);
	free(c);
	T_CHECK(refused("[subaudio]\ninput = maybe\n") && refused("[subaudio]\ninput =\n") && !refused("[subaudio]\ninput = true\n"));

	T_CASE("input = false: the receiver is idle whatever a station says, no station is told, and what goes on is bit for bit what came in");
	station(&f, 1, -30);
	t_log_reset();
	start(OFF NO_DIGITS, false);
	states = 0;
	rig_squelch(&R, true);
	play(over, n_over);
	SAYS(told()[0] ? told() : asked(), "{\"decode\":false,\"call\":\"\",\"radio\":\"\",\"type\":0,\"firmware\":\"\",\"power_w\":0,\"frames\":0,\"level_db\":0.0,\"total_frames\":0}");
	T_EQ(states, 0);
	T_CHECK(!now().decode && !now().total);
	T_CHECK_MSG(out.n_mic == n_over && !memcmp(out.mic, over, (size_t)n_over * sizeof *over), "%d samples of %ld", out.n_mic, n_over);
	T_CHECK(find(out.mic, out.n_mic, RATE, h, 2) == 1 && says(&h[0], 0));
	memcpy(was, out.mic, sizeof was);
	n_was = out.n_mic;
	T_EQ(t_log_count("listening for a station"), 0);
	rig_squelch(&R, false);
	quiet(300);
	stop();

	T_CASE("on: the frame is not in what goes on, and the voice is as loud as it was");
	start(INPUT NO_DIGITS, false);
	T_EQ(t_log_count("listening for a station"), 1);
	rig_squelch(&R, true);
	play(over, n_over);
	T_CHECK(!strcmp(now().call, "ON4XXX"));
	T_EQ(out.n_mic, n_was);
	T_EQ(find(out.mic, out.n_mic, RATE, h, 2), 0);
	long from = RATE, n = 3 * RATE;                 /* in the middle of the frame */
	double before = band_db(was + from, n, 262, 298), after = band_db(out.mic + from, n, 262, 298), v = loud(was + from, n), v2 = loud(out.mic + from, n);
	T_CHECK_MSG(fabs(before + 30) < 1 && after < before - 38 && fabs(v - v2) < 0.1, "262 to 298 Hz %.1f and then %.1f dBFS, the voice %.2f and %.2f", before, after, v, v2);
	printf("  a frame at -30 dBFS under a voice: %.1f dBFS from 262 to 298 Hz came in, %.1f went on; the voice, 400 to 3000 Hz, %.2f and %.2f\n", before, after, v, v2);
	T_CASE("... the same with the voice gate, the leveller, and in a second over right behind the first");
	rig_squelch(&R, false);
	quiet(300);
	stop();
	R.norm = true;
	start(INPUT, true);
	for (int k = 0; k < 2; k++) {
		rig_clear();
		rig_squelch(&R, true);
		play(over, n_over);
		T_CHECK(!strcmp(now().call, "ON4XXX"));
		T_CHECK_MSG(out.n_mic > n_over * 2 / 3 && find(out.mic, out.n_mic, RATE, h, 2) == 0, "%d samples of %ld went on", out.n_mic, n_over);
		double in = band_db(out.mic + from, n, 262, 298);
		T_CHECK_MSG(in < loud(out.mic + from, n) - 45, "over %d: %.1f dBFS where the data was", k, in);
		rig_squelch(&R, false);
		quiet(40);
	}
	R.norm = false;
	quiet(500);
	stop();

	T_CASE("the high-pass takes only what is below: a tone of the link's own band is what it was");
	start(INPUT, false);
	memset(over, 0, sizeof over);
	sig_tone(over, 2 * RATE, 1000, -20);
	rig_squelch(&R, true);
	play(over, 2 * RATE);
	T_CHECK_MSG(fabs(sig_rms_db(out.mic + RATE, RATE) - sig_rms_db(over + RATE, RATE)) < 0.05, "%.2f dBFS", sig_rms_db(out.mic + RATE, RATE));
	rig_squelch(&R, false);
	quiet(300);
	stop();
}

/* The most there is in the data's band in any two seconds from here on, dBFS. */
static double data_db(const int16_t *p, long n)
{
	double most = -120;
	for (long i = 0; i + 2 * RATE <= n; i += RATE) most = fmax(most, band_db(p + i, 2 * RATE, 262, 298));
	return most;
}
/* A station is heard, then a link is: what the transmitter gets, all of it. */
static void on_the_air(const char *conf)
{
	uint8_t frame[8] = { 0 };
	start(conf, false);
	rig_squelch(&R, true);
	play(over, n_over);
	rig_squelch(&R, false);
	quiet(1500);
	engine_on_net_talker(R.eng, 0, rig_svx_tg);
	for (int t = 0; t < 14000; t += 20) { engine_on_net_audio(R.eng, frame, 3, 0); turn(NULL); }
	quiet(2000);
	stop();
}
static void what_it_sends(void)
{
	static int16_t was[RATE * 60];
	frame_t f[2] = { doc(0), doc(4) };
	station(f, 2, -30);
	T_CASE("what the hotspot sends of itself is bit for bit the same with input on, after a station was heard: no name, no flag");
	on_the_air("[subaudio]\nenable = true\ninput = false\n");
	long n = n_dac;
	memcpy(was, dac, sizeof was);
	T_CHECK_MSG(fabs(data_db(dac, n) + 30) < 1, "its own frame is there at %.1f dBFS", data_db(dac, n));
	on_the_air("[subaudio]\nenable = true\ninput = true\n");
	T_CHECK_MSG(n_dac == n && n > 25 * RATE && !memcmp(was, dac, (size_t)n * sizeof *dac), "%ld samples and %ld", n, n_dac);
	T_CASE("... and input alone sends nothing");
	on_the_air(INPUT);
	T_CHECK_MSG(data_db(dac, n_dac) < -80, "%.1f dBFS where the data would be", data_db(dac, n_dac));
}

/* The audio thread writes while the main thread reads: what is read is always of one moment. */
static _Atomic bool done;
static _Atomic int  reads, torn;
static void *reader(void *arg)
{
	audio_station_t s;
	(void)arg;
	while (!done) {
		if (!audio_station(R.audio, 0, &s)) continue;
		reads++;
		bool a = !strcmp(s.call, "ON4XXX") && s.type == 1 && s.power == 0x72 && s.firmware == 0x0883,
		     b = !strcmp(s.call, "OR7F-9") && s.type == 2 && s.power == 0x99 && s.firmware == 0xC2C3,
		     none = !s.call[0] && !s.type && !s.power && !s.firmware && !s.frames;
		if (!s.decode || (!a && !b && !none) || (!none && !s.frames)) torn++;
	}
	return NULL;
}
static void two_threads(void)
{
	T_CASE("read by one thread while another writes it: never half of one and half of the other");
	frame_t f[2] = { doc(0), doc(2) };
	station(f, 2, -30);
	start(INPUT, false);
	pthread_t t;
	pthread_create(&t, NULL, reader, NULL);
	audio_set_cos(R.audio, 0, true);
	for (int k = 0; k < 12; k++)
		for (long i = 0; i + PERIOD <= n_over; i += PERIOD) rig_feed(R.audio, over + i, over + i, PERIOD);
	T_WAIT(reads > 1000, 5000);
	done = true;
	pthread_join(t, NULL);
	T_CHECK_MSG(reads > 1000 && !torn, "%d of %d", torn, reads);
	T_EQ(now().total, 24);
	stop();
}

int main(void)
{
	speakers();
	the_frames();
	what_is_taken();
	on_a_channel();
	as_it_comes();
	it_is_known();
	when_it_counts();
	where_it_stops();
	what_it_sends();
	two_threads();
	free(voice);
	return t_done("station");
}
