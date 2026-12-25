/* vocoder_kat.c — known-answer tests for a software vocoder (see vocoder_kat.h). */
#include "vocoder_kat.h"
#include "ambe_fec.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define N SSV_PCM_SAMPLES

/* Levels are int16 RMS. Silence from a real decoder is comfort noise a few
 * units high; a voiced frame at mid gain is thousands. The limits sit far from
 * both so that a decoder's own output gain does not matter. */
#define QUIET_RMS_AMBE2 200.0
#define QUIET_RMS_DSTAR 500.0
#define LOUD_RMS        300.0
#define MIN_NACF        0.5

#define TONE_HZ      200.0
#define TONE_FRAMES  40
#define TONE_SETTLE  15   /* frames an encoder may take to lock on */

double vocoder_kat_ambe2_f0(int b0)
{
	/* The half-rate vocoder's pitch quantiser (TIA-102.BABA-1). */
	return 8000.0 * pow(2.0, -((double)b0 + 195.626) / 45.368);
}

void vocoder_kat_ambe2_voiced(int b0, uint8_t frame[SSV_FRAME_BYTES])
{
	/* Vocoder bit numbers of the fields used: b0 (pitch) = 0,1,2,3,37,38,39;
	 * b1 (voicing) = 4,5,6,7,35 -> 0 = every band voiced; b2 (gain) =
	 * 8,9,10,11,36 -> 16 = mid scale. Everything else 0. */
	static const int P0[7] = { 0, 1, 2, 3, 37, 38, 39 };
	uint8_t bits[AMBE2_INFO_BITS];
	ambe_fec_t f;

	memset(bits, 0, sizeof bits);
	for (int i = 0; i < 7; i++)
		bits[P0[i]] = (uint8_t)((b0 >> (6 - i)) & 1);
	bits[8] = 1; /* b2 = 10000b */
	ambe2_from_bits(bits, &f);
	ambe_fec_pack(SSV_CODEC_AMBE2_3600X2450, &f, frame);
}

double vocoder_kat_dstar_period(int b0)
{
	return pow(2.0, 4.311767578125 + 2.1336e-2 * ((double)b0 + 0.5));
}

void vocoder_kat_dstar_voiced(int b0, uint8_t frame[SSV_FRAME_BYTES])
{
	/* Vocoder bit numbers of the fields used: b0 (pitch) = 0..5 and 48;
	 * b1 (voicing) = 38..41 -> 15 = every band voiced; b2 (gain) = 6..9, 42,
	 * 43 -> 16 = moderate. Everything else 0. */
	uint8_t bits[AMBE_DSTAR_INFO_BITS];
	ambe_fec_t f;

	memset(bits, 0, sizeof bits);
	for (int i = 0; i < 6; i++)
		bits[i] = (uint8_t)((b0 >> (6 - i)) & 1);
	bits[48] = (uint8_t)(b0 & 1);
	bits[38] = bits[39] = bits[40] = bits[41] = 1;
	bits[7] = 1; /* b2 = 010000b */
	ambe_dstar_from_bits(bits, &f);
	ambe_fec_pack(SSV_CODEC_AMBE_3600X2400, &f, frame);
}

void vocoder_kat_tone(int16_t pcm[SSV_PCM_SAMPLES], unsigned *phase)
{
	const double w = 2.0 * M_PI * TONE_HZ / 8000.0;
	for (int i = 0; i < N; i++) {
		double t = (double)(*phase)++, s = 0.0;
		for (int k = 1; k <= 8; k++)
			s += sin(w * k * t) / k;
		pcm[i] = (int16_t)lrint(6000.0 * s);
	}
}

static double rms_of(const int16_t *x, int n)
{
	double e = 0.0;
	for (int i = 0; i < n; i++)
		e += (double)x[i] * x[i];
	return sqrt(e / n);
}

/* Normalised autocorrelation at `lag`: ~1 for a signal that repeats every
 * `lag` samples. */
static double nacf_of(const int16_t *x, int n, int lag)
{
	double num = 0.0, d0 = 0.0, d1 = 0.0;
	for (int i = 0; i + lag < n; i++) {
		num += (double)x[i] * x[i + lag];
		d0  += (double)x[i] * x[i];
		d1  += (double)x[i + lag] * x[i + lag];
	}
	return (d0 > 0.0 && d1 > 0.0) ? num / sqrt(d0 * d1) : 0.0;
}

/* How well the signal repeats at some period between lo and hi samples
 * (best normalised autocorrelation). An 8-sample running sum comes first: what
 * is asked is whether the frame repeats at the pitch, not whether its top
 * octave lines up sample for sample — which it does not when the true period
 * is not a whole number of samples. */
static double periodicity(const int16_t *x, int n, int lo, int hi)
{
	int16_t y[8 * N];
	double best = -1.0;

	if (n > 8 * N)
		n = 8 * N;
	for (int i = 0; i < n; i++) {
		int acc = 0;
		for (int k = 0; k < 8 && i - k >= 0; k++)
			acc += x[i - k];
		y[i] = (int16_t)(acc / 8);
	}
	for (int l = lo; l <= hi; l++) {
		double c = nacf_of(y, n, l);
		if (c > best)
			best = c;
	}
	return best;
}

#define FAIL(...) do { snprintf(why, why_cap, __VA_ARGS__); goto fail; } while (0)

/* Decode `frame` `count` times on a fresh context; the audio of the last
 * `keep` frames lands in out. Returns 0, or -1 with `why` set. */
static int decode_run(const smartspot_vocoder_plugin_t *p, int codec,
		      const uint8_t *frame, int count, int keep, int16_t *out,
		      char *why, size_t why_cap)
{
	void *ctx = p->open(codec);
	if (!ctx) {
		snprintf(why, why_cap, "open() failed");
		return -1;
	}
	for (int i = 0; i < count; i++) {
		int16_t pcm[N];
		memset(pcm, 0, sizeof pcm);
		int r = p->decode(ctx, frame, pcm);
		if (r != N) {
			snprintf(why, why_cap, "decode() returned %d, want %d", r, N);
			p->close(ctx);
			return -1;
		}
		if (i >= count - keep)
			memcpy(out + (size_t)(i - (count - keep)) * N, pcm, sizeof pcm);
	}
	p->close(ctx);
	return 0;
}

static int kat_decode(const smartspot_vocoder_plugin_t *p, int codec,
		      char *why, size_t why_cap)
{
	int16_t buf[8 * N];
	const int is2 = (codec == SSV_CODEC_AMBE2_3600X2450);
	const double quiet = is2 ? QUIET_RMS_AMBE2 : QUIET_RMS_DSTAR;
	const uint8_t *qv[2];
	const char *qn[2];

	qv[0] = is2 ? AMBE2_SILENCE : AMBE_DSTAR_NULL;
	qn[0] = is2 ? "silence" : "null";
	qv[1] = is2 ? AMBE2_NULL : AMBE_DSTAR_SILENCE;
	qn[1] = is2 ? "erasure" : "silence";

	/* 1. frames that mean "nothing to say" must come out quiet */
	for (int v = 0; v < 2; v++) {
		if (decode_run(p, codec, qv[v], 8, 4, buf, why, why_cap) != 0)
			return -1;
		double r = rms_of(buf, 4 * N);
		if (r > quiet)
			FAIL("the %s frame decodes to audio at RMS %.0f (limit %.0f)",
			     qn[v], r, quiet);
	}

	/* 2. voiced frames must come out at the pitch their bits name. AMBE+2:
	 * the standard's pitch table, to the sample. D-STAR: two low pitches,
	 * where the published law and the chip agree within 1.5 %, and a window
	 * that takes in both. */
	{
		static const int pitch[2][2] = { { 40, 90 }, { 100, 115 } };
		for (int v = 0; v < 2; v++) {
			const int b0 = pitch[is2 ? 0 : 1][v];
			uint8_t fr[SSV_FRAME_BYTES];
			int lag, lo, hi;
			if (is2) {
				vocoder_kat_ambe2_voiced(b0, fr);
				lag = (int)lrint(8000.0 / vocoder_kat_ambe2_f0(b0));
				lo = lag - 1;
				hi = lag + 1;
			} else {
				vocoder_kat_dstar_voiced(b0, fr);
				double per = vocoder_kat_dstar_period(b0);
				lag = (int)lrint(per);
				lo = (int)ceil(per * 0.95);
				hi = (int)floor(per * 1.03);
			}
			if (decode_run(p, codec, fr, 16, 8, buf, why, why_cap) != 0)
				return -1;
			double r = rms_of(buf, 8 * N);
			if (r < LOUD_RMS)
				FAIL("a voiced frame (b0=%d) decodes to RMS %.0f, "
				     "want at least %.0f", b0, r, LOUD_RMS);
			double best = periodicity(buf, 8 * N, lo, hi);
			if (best < MIN_NACF)
				FAIL("a voiced frame (b0=%d) is not periodic at %d samples "
				     "(correlation %.2f, want %.2f)", b0, lag, best, MIN_NACF);
		}
	}

	/* 3. any nine bytes must still give a frame of audio back */
	{
		void *ctx = p->open(codec);
		if (!ctx)
			FAIL("open() failed");
		uint32_t x = 0x2545F491u;
		for (int i = 0; i < 6; i++) {
			uint8_t fr[SSV_FRAME_BYTES];
			int16_t pcm[N];
			for (int k = 0; k < SSV_FRAME_BYTES; k++) {
				x = x * 1664525u + 1013904223u;
				fr[k] = i == 0 ? 0x00 : i == 1 ? 0xFF : (uint8_t)(x >> 24);
			}
			int r = p->decode(ctx, fr, pcm);
			if (r != N) {
				p->close(ctx);
				FAIL("decode() of a damaged frame returned %d, want %d", r, N);
			}
		}
		p->close(ctx);
	}
	return 0;
fail:
	return -1;
}

static int kat_encode(const smartspot_vocoder_plugin_t *p, int codec,
		      char *why, size_t why_cap)
{
	const int is2 = (codec == SSV_CODEC_AMBE2_3600X2450);
	void *ctx = p->open(codec);
	int good = 0;
	unsigned phase = 0;

	if (!ctx) {
		snprintf(why, why_cap, "open() failed");
		return -1;
	}

	/* 1. digital silence in: valid frames out */
	for (int i = 0; i < 10; i++) {
		int16_t pcm[N];
		uint8_t fr[SSV_FRAME_BYTES];
		memset(pcm, 0, sizeof pcm);
		memset(fr, 0, sizeof fr);
		int r = p->encode(ctx, pcm, fr);
		if (r != SSV_FRAME_BYTES)
			FAIL("encode() returned %d, want %d", r, SSV_FRAME_BYTES);
		int e = ambe_fec_errors(codec, fr);
		if (e != 0)
			FAIL("encode() of silence produced a frame with %d FEC bit errors "
			     "(not a frame of this codec)", e);
	}

	/* 2. a 200 Hz tone in: valid frames that are not silence */
	for (int i = 0; i < TONE_FRAMES; i++) {
		int16_t pcm[N];
		uint8_t fr[SSV_FRAME_BYTES];
		ambe_fec_t f;
		vocoder_kat_tone(pcm, &phase);
		memset(fr, 0, sizeof fr);
		int r = p->encode(ctx, pcm, fr);
		if (r != SSV_FRAME_BYTES)
			FAIL("encode() returned %d, want %d", r, SSV_FRAME_BYTES);
		int e = ambe_fec_unpack(codec, fr, &f);
		if (e != 0)
			FAIL("encode() of a tone produced a frame with %d FEC bit errors "
			     "(not a frame of this codec)", e);
		if (i < TONE_SETTLE)
			continue;
		double hz;
		if (is2) {
			int b0 = ambe2_b0(&f);
			if (b0 >= 120)
				continue;               /* silence / erasure / tone frame */
			hz = vocoder_kat_ambe2_f0(b0);
		} else {
			int b0 = ambe_dstar_b0(&f);
			if (b0 >= 124)
				continue;               /* null / tone frame */
			hz = 8000.0 / vocoder_kat_dstar_period(b0);
		}
		for (double c = TONE_HZ / 2.0; c <= TONE_HZ * 2.0; c *= 2.0)
			if (hz >= c * 0.88 && hz <= c * 1.12) { good++; break; }
	}
	if (good * 2 < TONE_FRAMES - TONE_SETTLE)
		FAIL("a 200 Hz tone was encoded with the right pitch in only %d of %d frames",
		     good, TONE_FRAMES - TONE_SETTLE);
	p->close(ctx);
	return 0;
fail:
	p->close(ctx);
	return -1;
}

int vocoder_kat(const smartspot_vocoder_plugin_t *p, int codec, uint32_t cap,
		char *why, size_t why_cap)
{
	char scratch[8];
	if (!why || why_cap == 0) {
		why = scratch;
		why_cap = sizeof scratch;
	}
	why[0] = '\0';
	if (!p || !p->open || !p->close ||
	    (codec != SSV_CODEC_AMBE2_3600X2450 && codec != SSV_CODEC_AMBE_3600X2400)) {
		snprintf(why, why_cap, "bad arguments");
		return -1;
	}
	if (cap == SSV_CAP_DECODE) {
		if (!p->decode) { snprintf(why, why_cap, "no decode()"); return -1; }
		return kat_decode(p, codec, why, why_cap);
	}
	if (cap == SSV_CAP_ENCODE) {
		if (!p->encode) { snprintf(why, why_cap, "no encode()"); return -1; }
		return kat_encode(p, codec, why, why_cap);
	}
	snprintf(why, why_cap, "bad direction");
	return -1;
}
