/* toy_codec.c — the pitch-and-loudness test fixture (see toy_codec.h). */
#include "toy_codec.h"

#include "../../src/vocoder/ambe_fec.h"

#include <math.h>
#include <string.h>

#define N 160

/* AMBE+2 field positions in vocoder bit order (the same ones the real codec
 * uses, so that the pitch a frame names is the pitch the host's tests expect). */
static const int A2_B0[7] = { 0, 1, 2, 3, 37, 38, 39 };  /* pitch */
static const int A2_B2[5] = { 8, 9, 10, 11, 36 };        /* gain  */
static const int A2_TAG[2] = { 47, 48 };                 /* spare low bits */

/* D-STAR field positions, in the numbering of ambe_dstar_to_bits(). */
static const int DS_B0[7] = { 0, 1, 2, 3, 4, 5, 48 };    /* pitch   */
static const int DS_B1[4] = { 38, 39, 40, 41 };          /* voicing */
static const int DS_B2[6] = { 6, 7, 8, 9, 42, 43 };      /* gain    */
static const int DS_TAG[2] = { 35, 36 };                 /* in the last spectral field */

void toy_init(toy_t *t, int codec, int tag)
{
	memset(t, 0, sizeof *t);
	t->codec = codec;
	t->tag = tag;
}

double toy_rms(const int16_t *pcm, int n)
{
	double e = 0.0;
	for (int i = 0; i < n; i++)
		e += (double)pcm[i] * pcm[i];
	return n > 0 ? sqrt(e / n) : 0.0;
}

double toy_nacf(const int16_t *pcm, int n, int lag)
{
	double num = 0.0, d0 = 0.0, d1 = 0.0;
	for (int i = 0; i + lag < n; i++) {
		num += (double)pcm[i] * pcm[i + lag];
		d0  += (double)pcm[i] * pcm[i];
		d1  += (double)pcm[i + lag] * pcm[i + lag];
	}
	return (d0 > 0.0 && d1 > 0.0) ? num / sqrt(d0 * d1) : 0.0;
}

int toy_pcm_lag(const int16_t *pcm, int n, int lo, int hi)
{
	int best_lag = 0;
	double best = -2.0;
	for (int lag = lo; lag <= hi && lag < n; lag++) {
		double c = toy_nacf(pcm, n, lag);
		if (c > best + 0.02) {     /* a longer period must be clearly better */
			best = c;
			best_lag = lag;
		}
	}
	return best > 0.3 ? best_lag : 0;
}

void toy_tone(int16_t *pcm, int n, int period, int amplitude, unsigned *phase)
{
	for (int i = 0; i < n; i++) {
		double t = (double)((*phase)++ % (unsigned)period) / period, s = 0.0;
		for (int k = 1; k <= 6 && k * 2 < period; k++)
			s += sin(2.0 * M_PI * k * t) / k;
		pcm[i] = (int16_t)lrint(amplitude * s);
	}
}

/* ---- AMBE+2 flavour ------------------------------------------------------ */

static int a2_b0_of_lag(int lag)
{
	int b0 = (int)lrint(45.368 * log2((double)lag) - 195.626);
	return b0 < 0 ? 0 : b0 > 119 ? 119 : b0;
}

static int a2_lag_of_b0(int b0)
{
	return (int)lrint(pow(2.0, ((double)b0 + 195.626) / 45.368));
}

/* ---- D-STAR flavour ------------------------------------------------------ */

static int ds_b0_of_lag(int lag)
{
	int b0 = (int)lrint((log2((double)lag) - 4.311767578125) / 2.1336e-2 - 0.5);
	return b0 < 0 ? 0 : b0 > 123 ? 123 : b0;
}

static int ds_lag_of_b0(int b0)
{
	return (int)lrint(pow(2.0, 4.311767578125 + 2.1336e-2 * ((double)b0 + 0.5)));
}

void toy_make_frame(int codec, int lag, int gain, int tag, uint8_t frame[9])
{
	ambe_fec_t f;
	memset(&f, 0, sizeof f);
	if (gain < 1) gain = 1;
	if (gain > 31) gain = 31;
	if (codec == SSV_CODEC_AMBE2_3600X2450) {
		if (lag <= 0) {
			memcpy(frame, AMBE2_SILENCE, 9);
			return;
		}
		uint8_t bits[AMBE2_INFO_BITS];
		int b0 = a2_b0_of_lag(lag);
		memset(bits, 0, sizeof bits);
		for (int i = 0; i < 7; i++) bits[A2_B0[i]] = (uint8_t)((b0 >> (6 - i)) & 1);
		for (int i = 0; i < 5; i++) bits[A2_B2[i]] = (uint8_t)((gain >> (4 - i)) & 1);
		for (int i = 0; i < 2; i++) bits[A2_TAG[i]] = (uint8_t)((tag >> (1 - i)) & 1);
		ambe2_from_bits(bits, &f);
	} else {
		if (lag <= 0) {
			memcpy(frame, AMBE_DSTAR_SILENCE, 9);
			return;
		}
		uint8_t bits[AMBE_DSTAR_INFO_BITS];
		int b0 = ds_b0_of_lag(lag);
		memset(bits, 0, sizeof bits);
		for (int i = 0; i < 7; i++) bits[DS_B0[i]] = (uint8_t)((b0 >> (6 - i)) & 1);
		for (int i = 0; i < 4; i++) bits[DS_B1[i]] = 1;            /* every band voiced */
		for (int i = 0; i < 6; i++) bits[DS_B2[i]] = (uint8_t)((gain >> (5 - i)) & 1);
		for (int i = 0; i < 2; i++) bits[DS_TAG[i]] = (uint8_t)((tag >> (1 - i)) & 1);
		ambe_dstar_from_bits(bits, &f);
	}
	ambe_fec_pack(codec, &f, frame);
}

/* Returns the period, 0 for no voice, -1 for a frame that is not one. */
static int parse(int codec, const uint8_t frame[9], int *gain, int *tag)
{
	ambe_fec_t f;
	int g = 0, tg = 0, lag = 0;
	if (ambe_fec_unpack(codec, frame, &f) != 0)
		return -1;
	if (codec == SSV_CODEC_AMBE2_3600X2450) {
		uint8_t bits[AMBE2_INFO_BITS];
		int b0 = ambe2_b0(&f);
		ambe2_to_bits(&f, bits);
		for (int i = 0; i < 5; i++) g = (g << 1) | bits[A2_B2[i]];
		for (int i = 0; i < 2; i++) tg = (tg << 1) | bits[A2_TAG[i]];
		lag = b0 < 120 ? a2_lag_of_b0(b0) : 0;  /* 120.. = erasure/silence/tone */
	} else {
		uint8_t bits[AMBE_DSTAR_INFO_BITS];
		int b0 = ambe_dstar_b0(&f), b1 = 0;
		ambe_dstar_to_bits(&f, bits);
		for (int i = 0; i < 4; i++) b1 = (b1 << 1) | bits[DS_B1[i]];
		for (int i = 0; i < 6; i++) g = (g << 1) | bits[DS_B2[i]];
		for (int i = 0; i < 2; i++) tg = (tg << 1) | bits[DS_TAG[i]];
		if (g > 31) g = 31;
		/* 124.. = null / tone frame; no voiced band = nothing this toy plays
		 * (that covers the real null and silence frames) */
		lag = (b0 < 124 && b1 != 0) ? ds_lag_of_b0(b0) : 0;
	}
	if (gain) *gain = g;
	if (tag)  *tag = lag > 0 ? tg : TOY_TAG_NONE;
	return lag;
}

int toy_frame_lag(int codec, const uint8_t frame[9], int *tag)
{
	return parse(codec, frame, NULL, tag);
}

int toy_encode(toy_t *t, const int16_t pcm[160], uint8_t frame[9])
{
	int16_t win[2 * N];
	int n = 0;
	if (t->have_hist) {
		memcpy(win, t->hist, sizeof t->hist);
		n = N;
	}
	memcpy(win + n, pcm, N * sizeof pcm[0]);
	n += N;
	memcpy(t->hist, pcm, sizeof t->hist);
	t->have_hist = 1;

	double rms = toy_rms(pcm, N);
	int lag = rms < 60.0 ? 0 : toy_pcm_lag(win, n, TOY_LAG_MIN, TOY_LAG_MAX);
	int gain = (int)lrint(rms / 400.0);
	toy_make_frame(t->codec, lag, gain, t->tag, frame);
	return 9;
}

int toy_decode(toy_t *t, const uint8_t frame[9], int16_t pcm[160])
{
	int gain = 0;
	int lag = parse(t->codec, frame, &gain, NULL);
	if (lag <= 0) {                 /* silence, or a frame too damaged to use */
		memset(pcm, 0, N * sizeof pcm[0]);
		return N;
	}
	if (gain < 1) gain = 1;
	double amp = gain * 400.0 * 1.7320508;  /* sawtooth: RMS = peak / sqrt(3) */
	if (amp > 30000.0) amp = 30000.0;
	for (int i = 0; i < N; i++) {
		t->phase %= lag;
		pcm[i] = (int16_t)lrint(amp * (2.0 * t->phase / lag - 1.0));
		t->phase++;
	}
	return N;
}
