/* test_hardware.c — the hardware backend of the vocoder seam, against a fake
 * DVSI stick on a pseudo-terminal (fake_stick.c). The real driver code runs
 * (src/bm/ambe.c, ambe_shared.c); only the chip on the far end of the serial
 * line is a model. No real serial device is opened.
 *
 * What this can show: the driver/seam side of the wire protocol, the
 * one-mode-at-a-time arbitration, error handling and failover.
 * What it cannot show: that a real AMBE-3000 behaves like the model.
 */
#include "t.h"
#include "fake_stick.h"
#include "toy_codec.h"
#include "toy_plugin.h"

#include "../../src/bm/ambe_shared.h"
#include "../../src/util.h"
#include "../../src/vocoder/ambe_fec.h"
#include "../../src/vocoder/vocoder.h"

#include <pthread.h>

#define A2 VOCODER_AMBE2
#define DS VOCODER_DSTAR
#define DEC VOCODER_DECODE
#define ENC VOCODER_ENCODE

static vocoder_t *mk(vocoder_backend_t a, vocoder_backend_t b)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = a;
	c.prefer[1] = b;
	return vocoder_new(&c);
}

static void tone(int16_t pcm[160], int period, unsigned *ph, int16_t mark)
{
	toy_tone(pcm, 160, period, 6000, ph);
	if (mark)
		pcm[159] = mark;
}

static void basic(void)
{
	fake_stick_t *fs = fake_stick_new();
	fake_stick_stats_t st;
	T_CASE("attach, encode and decode in both modes");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	t_log_reset();
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000 test-fixture"), 0);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "again"), 0);  /* idempotent */
	fake_stick_stats(fs, &st);
	T_EQ(st.resets, 1);
	T_EQ(st.ratet + st.ratep, 0);                         /* configured on first use, not before */
	for (int c = 0; c < VOCODER_CODECS; c++)
		for (int d = 0; d < VOCODER_DIRS; d++)
			T_EQ(vocoder_route(v, (vocoder_codec_t)c, (vocoder_dir_t)d), VOC_HARDWARE);
	T_CHECK(vocoder_backend_ready(v, A2, "brandmeister", "BrandMeister"));
	T_EQ(t_log_count("brandmeister: vocoder decode=hardware:DVSI FAKE3000 test-fixture on /dev/pts/"), 1);
	vocoder_log_routes(v);
	T_EQ(t_log_count("vocoder: AMBE+2 3600x2450 (DMR, Fusion): decode=hardware:DVSI"), 1);
	T_EQ(t_log_count("vocoder: AMBE 3600x2400 (D-STAR): decode=hardware:DVSI"), 1);

	vocoder_stream_t *a = vocoder_stream_open(v, A2, "dmr");
	vocoder_stream_t *d = vocoder_stream_open(v, DS, "dstar");
	int16_t pcm[160], out[8 * 160];
	uint8_t fr[9], toyfr[9];
	unsigned ph = 0;
	int tag = -1, lag = 0;

	/* AMBE+2: rate table entry 33, frames from the stick */
	for (int i = 0; i < 6; i++) {
		tone(pcm, 50, &ph, FS_MARK_AMBE2);
		T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);
	}
	lag = toy_frame_lag(A2, fr, &tag);
	T_CHECK_MSG(lag >= 49 && lag <= 51, "period %d", lag);
	T_EQ(tag, TOY_TAG_STICK);
	toy_make_frame(A2, 64, 16, TOY_TAG_PEER, toyfr);
	for (int i = 0; i < 8; i++)
		T_EQ(vocoder_decode(a, toyfr, 9, out + i * 160), 160);
	T_EQ(toy_pcm_lag(out, 8 * 160, TOY_LAG_MIN, TOY_LAG_MAX), 64);
	fake_stick_stats(fs, &st);
	T_EQ(st.ratet, 1);
	T_EQ(st.ratep, 0);
	T_EQ(st.enc[A2], 6);
	T_EQ(st.dec[A2], 8);

	/* D-STAR: custom rate words + encoder mode, after the DMR stream went quiet */
	t_msleep(260);
	ph = 0;
	for (int i = 0; i < 6; i++) {
		tone(pcm, 44, &ph, FS_MARK_DSTAR);
		T_EQ(vocoder_encode(d, pcm, fr, sizeof fr), 9);
	}
	lag = toy_frame_lag(DS, fr, &tag);
	T_CHECK_MSG(lag >= 43 && lag <= 45, "period %d", lag);
	T_EQ(tag, TOY_TAG_STICK);
	T_EQ(ambe_fec_errors(DS, fr), 0);
	T_CHECK(ambe_fec_errors(A2, fr) > 0);
	T_EQ(vocoder_decode(d, AMBE_DSTAR_NULL, 9, out), 160);
	T_CHECK(toy_rms(out, 160) < 1.0);
	fake_stick_stats(fs, &st);
	T_EQ(st.ratep, 1);
	T_EQ(st.ecmode, 1);
	T_EQ(st.last_ecmode, 0x1000);                         /* no noise suppression asked for */
	T_EQ(st.mode_switches, 1);
	T_EQ(st.enc[DS], 6);
	T_EQ(st.bad_rate + st.proto_err + st.unconfigured + st.enc_mode_mismatch + st.dec_mode_mismatch, 0);

	vocoder_stream_close(a);
	vocoder_stream_close(d);
	vocoder_free(v);
	fake_stick_free(fs);

	/* the D-STAR noise-suppression setting reaches the chip */
	fs = fake_stick_new();
	v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 1, ""), 0);
	T_CHECK(strstr(vocoder_backend_label(v, VOC_HARDWARE), "hardware:DVSI AMBE-3000 on /dev/pts/"));
	d = vocoder_stream_open(v, DS, "dstar");
	T_EQ(vocoder_decode(d, AMBE_DSTAR_NULL, 9, out), 160);
	fake_stick_stats(fs, &st);
	T_EQ(st.last_ecmode, 0x1040);
	vocoder_stream_close(d);
	vocoder_free(v);
	fake_stick_free(fs);
}

/* One stick, one mode at a time: an inbound stream of the other mode yields
 * while a stream is active; local transmit audio takes the stick over. */
static void arbitration(void)
{
	fake_stick_t *fs = fake_stick_new();
	fake_stick_stats_t st;
	int16_t pcm[160], out[160];
	uint8_t fr[9], a2fr[9], dsfr[9];
	unsigned ph = 0;
	T_CASE("mode arbitration: busy is not a failure");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	toy_plugin_reset();
	t_log_reset();
	/* software is available as a fallback: a busy stick must NOT trigger it */
	vocoder_t *v = mk(VOC_HARDWARE, VOC_SOFTWARE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	toy_plugin_reset();
	vocoder_stream_t *a = vocoder_stream_open(v, A2, "dmr");
	vocoder_stream_t *d = vocoder_stream_open(v, DS, "dstar");
	toy_make_frame(A2, 40, 16, TOY_TAG_PEER, a2fr);
	toy_make_frame(DS, 60, 16, TOY_TAG_PEER, dsfr);

	int busy = 0, other = 0;
	for (int i = 0; i < 3 * VOCODER_FAIL_LIMIT; i++) {
		T_EQ(vocoder_decode(a, a2fr, 9, out), 160);          /* DMR stream is active */
		int r = vocoder_decode(d, dsfr, 9, out);             /* D-STAR wants in */
		if (r == VOCODER_E_BUSY) busy++; else other++;
	}
	T_EQ(busy, 3 * VOCODER_FAIL_LIMIT);
	T_EQ(other, 0);
	T_EQ(vocoder_route(v, DS, DEC), VOC_HARDWARE);            /* no failover on "busy" */
	T_EQ(t_log_count("now using"), 0);
	T_EQ(atomic_load(&toy_stats.decodes), 0);
	fake_stick_stats(fs, &st);
	T_EQ(st.mode_switches, 0);
	T_EQ(st.dec[DS], 0);

	/* local transmit audio preempts: the encoder never yields */
	tone(pcm, 44, &ph, FS_MARK_DSTAR);
	T_EQ(vocoder_encode(d, pcm, fr, sizeof fr), 9);
	T_EQ(ambe_fec_errors(DS, fr), 0);
	/* ...and now the DMR receive stream is the one that has to wait */
	T_EQ(vocoder_decode(a, a2fr, 9, out), VOCODER_E_BUSY);
	t_msleep(260);                                           /* the lease runs out */
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);
	fake_stick_stats(fs, &st);
	T_EQ(st.mode_switches, 2);
	T_EQ(st.enc_mode_mismatch + st.dec_mode_mismatch + st.proto_err + st.unconfigured, 0);

	/* two streams of the same codec share the stick without waiting */
	vocoder_stream_t *a2 = vocoder_stream_open(v, A2, "fusion");
	for (int i = 0; i < 10; i++) {
		T_EQ(vocoder_decode(a, a2fr, 9, out), 160);
		T_EQ(vocoder_decode(a2, a2fr, 9, out), 160);
	}
	vocoder_stream_close(a2);
	vocoder_stream_close(a);
	vocoder_stream_close(d);
	vocoder_free(v);
	fake_stick_free(fs);

	/* the layer below: yielding has its own return code, unlike an I/O error */
	T_CASE("ambe_shared tells 'yield' from 'failed'");
	fs = fake_stick_new();
	ambe_shared_t *sh = ambe_shared_open(fake_stick_path(fs), 460800, 0);
	T_CHECK(sh != NULL);
	T_EQ(ambe_shared_decode(sh, AMBE_MODE_DMR, a2fr, 9, out), 160);
	T_EQ(ambe_shared_decode(sh, AMBE_MODE_DSTAR, dsfr, 9, out), AMBE_SHARED_BUSY);
	T_CHECK(AMBE_SHARED_BUSY != -1 && AMBE_SHARED_BUSY != -2 && AMBE_SHARED_BUSY != -3);
	fake_stick_unplug(fs);
	int r = ambe_shared_decode(sh, AMBE_MODE_DMR, a2fr, 9, out);
	T_CHECK_MSG(r < 0 && r != AMBE_SHARED_BUSY, "got %d", r);
	T_EQ(ambe_shared_decode(NULL, AMBE_MODE_DMR, a2fr, 9, out), -1);
	T_EQ(ambe_shared_encode(NULL, AMBE_MODE_DMR, pcm, fr, 9), -1);
	ambe_shared_close(sh);
	fake_stick_free(fs);
}

static void misbehaving_chip(void)
{
	fake_stick_t *fs = fake_stick_new();
	fake_stick_stats_t st;
	int16_t pcm[160], out[160];
	uint8_t fr[9], a2fr[9];
	unsigned ph = 0;
	T_CASE("a chip that answers wrongly");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	vocoder_stream_t *a = vocoder_stream_open(v, A2, "dmr");
	vocoder_stream_t *d = vocoder_stream_open(v, DS, "dstar");
	toy_make_frame(A2, 40, 16, TOY_TAG_PEER, a2fr);
	tone(pcm, 50, &ph, 0);
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);

	/* a 49-bit answer is not a 72-bit frame: it must not be passed on padded
	 * with whatever was in the buffer */
	fake_stick_set(fs, FS_SHORT_ENCODE, 1);
	memset(fr, 0xEE, sizeof fr);
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), VOCODER_E_INVALID);
	for (int i = 0; i < 9; i++) T_EQ(fr[i], 0xEE);
	fake_stick_set(fs, FS_SHORT_ENCODE, 0);
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);

	/* fewer samples than a frame: passed on as that many */
	fake_stick_set(fs, FS_SHORT_DECODE, 1);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 80);
	fake_stick_set(fs, FS_SHORT_DECODE, 0);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);

	/* the wrong kind of packet */
	fake_stick_set(fs, FS_WRONG_TYPE, 1);
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), VOCODER_E_IO);
	fake_stick_set(fs, FS_WRONG_TYPE, 0);

	/* line noise in front of an answer is skipped */
	fake_stick_set(fs, FS_GARBAGE, 1);
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);
	T_EQ(ambe_fec_errors(A2, fr), 0);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);
	fake_stick_set(fs, FS_GARBAGE, 0);

	/* the chip refuses the D-STAR rate: D-STAR fails, DMR carries on */
	t_msleep(260);
	t_log_reset();
	fake_stick_set(fs, FS_FAIL_RATEP, 1);
	T_EQ(vocoder_decode(d, AMBE_DSTAR_NULL, 9, out), VOCODER_E_IO);
	T_EQ(t_log_count("ambe: reconfigure to D-STAR failed"), 1);
	fake_stick_set(fs, FS_FAIL_RATEP, 0);
	t_msleep(260);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);

	/* no answer at all: the driver's 2 s timeout, reported as a failure (not
	 * as "busy", whose number it used to share one layer down) */
	fake_stick_set(fs, FS_MUTE, 1);
	uint64_t t0 = mono_ms();
	T_EQ(vocoder_decode(a, a2fr, 9, out), VOCODER_E_IO);
	uint64_t dt = mono_ms() - t0;
	T_CHECK_MSG(dt >= 1900 && dt < 4000, "took %llu ms", (unsigned long long)dt);
	fake_stick_set(fs, FS_MUTE, 0);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);

	fake_stick_stats(fs, &st);
	T_EQ(st.unconfigured + st.bad_rate, 0);
	vocoder_stream_close(a);
	vocoder_stream_close(d);
	vocoder_free(v);
	fake_stick_free(fs);
}

static void unplugged(void)
{
	int16_t pcm[160], out[160];
	uint8_t fr[9], a2fr[9];
	unsigned ph = 0;
	toy_make_frame(A2, 40, 16, TOY_TAG_PEER, a2fr);
	tone(pcm, 50, &ph, 0);

	fake_stick_t *fs = fake_stick_new();
	T_CASE("stick pulled out, hardware only: keeps trying, as before");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	t_log_reset();
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	vocoder_stream_t *a = vocoder_stream_open(v, A2, "dmr");
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);
	fake_stick_unplug(fs);
	uint64_t t0 = mono_ms();
	for (int i = 0; i < 2 * VOCODER_FAIL_LIMIT; i++) {
		memset(fr, 0xEE, sizeof fr);
		T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), VOCODER_E_IO);
		T_EQ(fr[0], 0xEE);
		T_EQ(vocoder_decode(a, a2fr, 9, out), VOCODER_E_IO);
	}
	T_CHECK_MSG(mono_ms() - t0 < 1500, "failures were slow: %llu ms",
		    (unsigned long long)(mono_ms() - t0));
	T_EQ(vocoder_route(v, A2, ENC), VOC_HARDWARE);
	T_EQ(vocoder_route(v, A2, DEC), VOC_HARDWARE);
	T_EQ(t_log_count_level(1, "AMBE+2 3600x2450 encode: hardware:DVSI FAKE3000 on"), 2);
	T_EQ(t_log_count("(no other backend configured; still trying)"), 4);
	T_EQ(t_log_count("disabled until restart"), 0);
	vocoder_stream_close(a);
	vocoder_free(v);
	fake_stick_free(fs);

	fs = fake_stick_new();
	T_CASE("stick pulled out, software configured as fallback: hands over");
	t_log_reset();
	toy_plugin_reset();
	v = mk(VOC_HARDWARE, VOC_SOFTWARE);
	T_EQ(vocoder_attach_software(v, toy_plugin_get(TOYV_FULL)), 0);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	a = vocoder_stream_open(v, A2, "dmr");
	int tag = -1;
	T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);
	fake_stick_unplug(fs);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, ENC), VOC_SOFTWARE);
	T_EQ(vocoder_route(v, A2, DEC), VOC_HARDWARE);            /* each route on its own evidence */
	T_EQ(t_log_count("AMBE+2 3600x2450 encode: hardware:DVSI FAKE3000 on"), 1);
	T_EQ(t_log_count("now using software:toy-pitch 0-test (test-fixture)"), 1);
	for (int i = 0; i < 5; i++) {
		tone(pcm, 50, &ph, 0);
		T_EQ(vocoder_encode(a, pcm, fr, sizeof fr), 9);
	}
	T_CHECK(toy_frame_lag(A2, fr, &tag) > 0);
	T_EQ(tag, TOY_TAG_PLUGIN);
	for (int i = 0; i < VOCODER_FAIL_LIMIT; i++)
		T_EQ(vocoder_decode(a, a2fr, 9, out), VOCODER_E_IO);
	T_EQ(vocoder_route(v, A2, DEC), VOC_SOFTWARE);
	T_EQ(vocoder_decode(a, a2fr, 9, out), 160);
	T_CHECK(toy_rms(out, 160) > 1000.0);
	vocoder_stream_close(a);
	vocoder_free(v);
	fake_stick_free(fs);
}

/* ---- many threads on the one stick ---------------------------------------- */

struct hw_worker {
	vocoder_t *v;
	vocoder_codec_t codec;
	int encode;                    /* 1 = transmit side, 0 = receive side */
	int iters;
	int ok, busy, bad;
};

static void *hw_worker(void *arg)
{
	struct hw_worker *w = arg;
	vocoder_stream_t *s = vocoder_stream_open(w->v, w->codec, "thr");
	unsigned ph = 0;
	uint8_t toyfr[9], fr[9];
	int16_t pcm[160], out[160];
	const int period = w->codec == A2 ? 40 : 60;
	toy_make_frame(w->codec, period, 16, TOY_TAG_PEER, toyfr);
	for (int i = 0; i < w->iters; i++) {
		if (w->encode) {
			tone(pcm, period, &ph, w->codec == A2 ? FS_MARK_AMBE2 : FS_MARK_DSTAR);
			int r = vocoder_encode(s, pcm, fr, sizeof fr);
			/* a frame of the right codec, or nothing */
			if (r == 9 && ambe_fec_errors(w->codec, fr) == 0) w->ok++;
			else w->bad++;
		} else {
			int r = vocoder_decode(s, toyfr, 9, out);
			if (r == 160) {
				/* decoded in this stream's own mode: its pitch, not garbage */
				if (toy_rms(out, 160) > 1000.0) w->ok++; else w->bad++;
			} else if (r == VOCODER_E_BUSY) {
				w->busy++;
			} else {
				w->bad++;
			}
		}
	}
	vocoder_stream_close(s);
	return NULL;
}

static void concurrency(void)
{
	enum { NT = 6 };
	pthread_t th[NT];
	struct hw_worker w[NT];
	fake_stick_stats_t st;
	fake_stick_t *fs = fake_stick_new();
	T_CASE("six threads, two modes, one stick");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	vocoder_t *v = mk(VOC_HARDWARE, VOC_NONE);
	T_EQ(vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000"), 0);
	for (int i = 0; i < NT; i++) {
		w[i] = (struct hw_worker){ .v = v, .codec = (i & 1) ? DS : A2,
					   .encode = i < 2, .iters = 300 };
		pthread_create(&th[i], NULL, hw_worker, &w[i]);
	}
	int ok = 0, busy = 0, bad = 0, enc_ok = 0;
	for (int i = 0; i < NT; i++) {
		pthread_join(th[i], NULL);
		ok += w[i].ok; busy += w[i].busy; bad += w[i].bad;
		if (w[i].encode) enc_ok += w[i].ok;
	}
	fake_stick_stats(fs, &st);
	T_EQ(bad, 0);
	T_EQ(enc_ok, 2 * 300);                                    /* transmit audio never yields */
	T_EQ(ok + busy, NT * 300);
	T_EQ(st.enc[A2], 300);
	T_EQ(st.enc[DS], 300);
	T_EQ(st.enc[A2] + st.enc[DS] + st.dec[A2] + st.dec[DS], ok);
	T_EQ(st.proto_err, 0);                                    /* packets never interleaved */
	T_EQ(st.unconfigured, 0);
	T_EQ(st.bad_rate, 0);
	T_EQ(st.enc_mode_mismatch, 0);                            /* nothing coded in the wrong mode */
	T_EQ(st.dec_mode_mismatch, 0);
	T_CHECK(st.mode_switches >= 2);                           /* the modes really did alternate */
	T_EQ(vocoder_route(v, A2, DEC), VOC_HARDWARE);
	vocoder_free(v);
	fake_stick_free(fs);
}

int main(void)
{
	basic();
	arbitration();
	misbehaving_chip();
	unplugged();
	concurrency();
	return t_done("test_hardware");
}
