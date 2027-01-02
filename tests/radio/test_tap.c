/* test_tap.c — the taps of the audio meter with the real audio thread: audio_start() and its loop on a sound card of this
 * file's own, many times as fast as a real one. The thread of this program switches the taps on and off meanwhile, looks,
 * stays away, transmits and stops. What it takes must be what the card gave and got in that very period, whole, in order,
 * and nothing from before it asked. With TSAN=1: nothing the two threads share without saying so.
 *
 * Every period the card gives says which one it is (its first two samples); the rest follows from that. */
#include "t.h"
#include "rig.h"
#include "ctcss.h"

#include <alsa/asoundlib.h>
#include <math.h>
#include <time.h>

#define PERIODS 4000

static _Atomic int card_n;                       /* periods given so far                        */
static _Atomic int card_wait_us = 100;           /* ... and how long the card takes for one     */
static _Atomic int card_has[PERIODS];            /* what went out in this one is in card_out    */
static int16_t     card_out[PERIODS][PERIOD];
static int16_t     given(int k, int i) { return (int16_t)(i == 0 ? k : i == 1 ? ~k : ((k * 31 + i * 7) & 0x3fff) - 0x2000); }
static bool split;
static int16_t input[2 * RATE], output[RATE];
static int captured, played;

/* ---- the sound card: as much of ALSA as audio.c uses ---- */
static int cap, play;
int snd_pcm_open(snd_pcm_t **p, const char *name, snd_pcm_stream_t s, int mode)
{
	(void)name; (void)mode;
	*p = (snd_pcm_t *)(void *)(s == SND_PCM_STREAM_CAPTURE ? &cap : &play);
	return 0;
}
int snd_pcm_close(snd_pcm_t *p) { (void)p; return 0; }
/* ... and, for dry(), how much it has to play: every period it gives takes one of them away, and when nothing is left it says
 * -EPIPE until it is prepared. It plays from the first period that is written, as audio.c sets it. */
static bool counts;
static _Atomic int has, xruns, stall_at;
static _Atomic bool is_dry;
int snd_pcm_prepare(snd_pcm_t *p)
{
	if ((void *)p == (void *)&play) { atomic_store(&is_dry, false); atomic_store(&has, 0); }
	return 0;
}
static void play_on(int frames)
{
	if (atomic_load(&has) <= 0 || atomic_load(&is_dry)) return;          /* it does not run */
	if (atomic_fetch_sub(&has, frames) <= frames) {
		atomic_store(&has, 0);
		atomic_store(&is_dry, true);
		atomic_fetch_add(&xruns, 1);
	}
}
int snd_pcm_start(snd_pcm_t *p) { (void)p; return 0; }
int snd_pcm_drop(snd_pcm_t *p) { (void)p; return 0; }
int snd_pcm_hw_params_any(snd_pcm_t *p, snd_pcm_hw_params_t *h) { (void)p; (void)h; return 0; }
int snd_pcm_hw_params_set_access(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_access_t a) { (void)p; (void)h; (void)a; return 0; }
int snd_pcm_hw_params_set_format(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_format_t f) { (void)p; (void)h; (void)f; return 0; }
int snd_pcm_hw_params_set_channels(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned int n) { (void)p; (void)h; (void)n; return 0; }
int snd_pcm_hw_params_set_rate_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned int *r, int *d) { (void)p; (void)h; (void)r; (void)d; return 0; }
int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t *v, int *d) { (void)p; (void)h; (void)v; (void)d; return 0; }
int snd_pcm_hw_params_set_buffer_size_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t *v) { (void)p; (void)h; (void)v; return 0; }
int snd_pcm_hw_params(snd_pcm_t *p, snd_pcm_hw_params_t *h) { (void)p; (void)h; return 0; }
int snd_pcm_sw_params_current(snd_pcm_t *p, snd_pcm_sw_params_t *s) { (void)p; (void)s; return 0; }
int snd_pcm_sw_params_set_avail_min(snd_pcm_t *p, snd_pcm_sw_params_t *s, snd_pcm_uframes_t v) { (void)p; (void)s; (void)v; return 0; }
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *p, snd_pcm_sw_params_t *s, snd_pcm_uframes_t v) { (void)p; (void)s; (void)v; return 0; }
int snd_pcm_sw_params(snd_pcm_t *p, snd_pcm_sw_params_t *s) { (void)p; (void)s; return 0; }

static void nap_us(int us) { struct timespec t = { us / 1000000, us % 1000000 * 1000L }; nanosleep(&t, NULL); }

snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *p, void *buf, snd_pcm_uframes_t n)
{
	int16_t *b = buf;
	int k = atomic_load(&card_n);
	(void)p;
	nap_us(k < PERIODS ? atomic_load(&card_wait_us) : 2000);
	if (counts) play_on(k == atomic_load(&stall_at) ? 10 * PERIOD : (int)n);      /* once this program came much too late */
	if (split) {
		if (n > PERIOD / 2) n = PERIOD / 2;
		for (int i = 0; i < (int)n; i++) {
			b[2 * i] = input[captured++ % (2 * RATE)];
			b[2 * i + 1] = 0;
		}
		atomic_fetch_add(&card_n, 1);
		return (snd_pcm_sframes_t)n;
	}
	for (int i = 0; i < (int)n; i++) {
		b[2 * i]     = k < PERIODS ? given(k, i) : 0;
		b[2 * i + 1] = 0x5555;                           /* nobody's: there is one radio, on the left */
	}
	if (k < PERIODS) atomic_store(&card_n, k + 1);
	return (snd_pcm_sframes_t)n;
}
snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *p, const void *buf, snd_pcm_uframes_t n)
{
	const int16_t *b = buf;
	int k = atomic_load(&card_n) - 1;
	(void)p;
	if (counts) {
		if (atomic_load(&is_dry)) return -EPIPE;
		atomic_fetch_add(&has, (int)n);
	}
	if (split && k >= 0) {                 /* accept at most 73 stereo frames per call */
		if (n > 73) n = 73;
		for (int i = 0; i < (int)n && played < RATE; i++) output[played++] = b[2 * i];
		return (snd_pcm_sframes_t)n;
	}
	if (k < 0 || atomic_load(&card_has[k])) return (snd_pcm_sframes_t)n;      /* the silence before the first, or after the last */
	for (int i = 0; i < (int)n; i++) card_out[k][i] = b[2 * i];
	atomic_store(&card_has[k], 1);
	return (snd_pcm_sframes_t)n;
}

/* ---- */
static audio_t *a;
static int taken, with_out, wrong, old, gaps, unlike;

static void split_transfers(const audio_config_t *cfg, const audio_layout_t *layout)
{
	T_CASE("short ALSA reads and writes preserve a window of input and a continuous output tone");
	split = true;
	sig_tone(input, 2 * RATE, 79.7, -28);
	a = audio_new(cfg, layout);
	if (!a) exit(2);
	/* Exercise both halves of the loop together. No PTT, so that capture stays live. */
	audio_set_cos(a, 0, true);
	audio_ctcss_filter(a, 0, true);
	audio_ctcss_rx(a, 0, CTCSS_BIT(5) | CTCSS_BIT(4));
	audio_ctcss_tx(a, 0, 5, false);
	audio_set_tx(a, 0, true);
	if (audio_start(a) != 0) { t_log_dump(); exit(2); }
	T_WAIT(atomic_load(&card_n) >= 104, 5000);  /* the first second has been written */
	audio_stop(a);
	T_EQ(audio_ctcss_heard(a, 0), 5);       /* 79.7, not its neighbour 77.0 */
	T_EQ(played, RATE);
	double re = 0, im = 0;
	for (int i = PERIOD; i < RATE; i++) {
		double w = 2 * M_PI * 79.7 * i / RATE;
		re += output[i] * cos(w);
		im -= output[i] * sin(w);
	}
	double peak = 2 * hypot(re, im) / (RATE - PERIOD);
	T_CHECK_MSG(fabs(peak - 32768 * pow(10, -16 / 20.0)) < 60, "79.7 Hz at %.0f", peak);
	audio_free(a);
	split = false;
	atomic_store(&card_n, 0);
}

/* The playback runs dry once. It went on doing so every period or two, for hours, which is heard as fast clicks (issue #12). */
static void dry(const audio_config_t *cfg, const audio_layout_t *layout)
{
	T_CASE("the playback runs dry once: it has its cushion back, and does not run dry again");
	counts = true;
	atomic_store(&stall_at, 50);
	a = audio_new(cfg, layout);
	if (!a || audio_start(a) != 0) { t_log_dump(); exit(2); }
	T_WAIT(atomic_load(&card_n) >= 500, 5000);
	audio_stop(a);
	T_EQ(atomic_load(&xruns), 1);
	T_CHECK_MSG(atomic_load(&has) >= (cfg->buffer_periods - 2) * PERIOD && atomic_load(&has) <= cfg->buffer_periods * PERIOD,
	            "%d frames in the playback", atomic_load(&has));
	audio_free(a);
	counts = false;
	atomic_store(&card_n, 0);
	memset(card_out, 0, sizeof card_out);
	for (int k = 0; k < PERIODS; k++) atomic_store(&card_has[k], 0);
}

/* One period, against what the card knows of it. `since`: what the card had given when the taps were switched on. */
static void look_at(const audio_tap_t *t, int since, int *k_was, uint32_t *seq_was)
{
	int k = (uint16_t)t->in[0] < PERIODS ? (uint16_t)t->in[0] : -1, bad = k < 0 || t->frames != PERIOD;
	for (int i = 0; i < PERIOD && !bad; i++) bad = t->in[i] != given(k, i);
	wrong += bad;
	taken++;
	if (bad) return;
	old += k < since - 1;                                    /* the one it was just at is of now */
	if (*k_was >= 0) {
		wrong += k <= *k_was || t->seq - *seq_was != (uint32_t)(k - *k_was);      /* what is missing can be counted */
		gaps  += k != *k_was + 1;
	}
	*k_was = k;
	*seq_was = t->seq;
	T_WAIT(atomic_load(&card_has[k]), 5000);
	if (t->out) { with_out++; unlike += memcmp(t->out, card_out[k], sizeof card_out[k]) != 0; }
	else for (int i = 0; i < PERIOD; i++) if (card_out[k][i]) { unlike++; break; }
	wrong += t->tx != (t->out != NULL);
}

static void on_and_off(void)
{
	static int16_t clip[RATE];
	audio_tap_t t;
	int switched = 0, since = 0, k_was = -1;
	uint32_t seq_was = 0, rnd = 1;
	bool on = false, tx = false, cos = false;
	for (int i = 0; i < RATE; i++) clip[i] = (int16_t)(i % 20011 - 10000);
	while (atomic_load(&card_n) < PERIODS * 3 / 4) {
		rnd = rnd * 1103515245u + 12345u;
		int what = (int)(rnd >> 16 & 0x7fff) % 100;
		if (what < 6) {
			on = !on;
			if (on) { since = atomic_load(&card_n); k_was = -1; switched++; }
			T_CHECK(audio_tap_enable(a, 0, on));
		} else if (what < 12) audio_set_tx(a, 0, tx = !tx);
		else if (what < 16) { if (!audio_announce_busy(a, 0)) audio_announce_play(a, 0, clip, 5000 + (int)(rnd >> 18) % 4000); }
		else if (what < 20) audio_set_cos(a, 0, cos = !cos);
		else if (what < 23) nap_us(atomic_load(&card_wait_us) * 90);      /* longer than the taps can keep */
		else {
			uint8_t pkt[2000], over;
			while (audio_tap_take(a, 0, &t)) { T_CHECK(on); look_at(&t, since, &k_was, &seq_was); }
			while (audio_rx_pop(a, 0, pkt, sizeof pkt, &over) >= 0) { }
			nap_us(50);
		}
	}
	fprintf(stderr, "tap: %d periods given, taps on %d times, %d taken (%d with output), %d gaps\n",
	        atomic_load(&card_n), switched, taken, with_out, gaps);
	T_CASE("whole, in order, and nothing is counted as there that is not");
	T_EQ(wrong, 0);
	T_CASE("nothing from before it was asked for");
	T_EQ(old, 0);
	T_CASE("what is shown as output is what went to the sound card, and no output means nothing did");
	T_EQ(unlike, 0);
	T_CASE("and all of this did happen");
	T_CHECK(switched > 10 && taken > 500 && with_out > 100 && taken - with_out > 100 && gaps > 5);
	audio_tap_enable(a, 0, false);
	audio_set_tx(a, 0, false);
}

static void nobody_takes_them(void)
{
	audio_tap_t t;
	int n = 0, at = 0, k_was = -1;
	uint32_t seq_was = 0;
	T_CASE("switched on and forgotten: the audio thread waits for nobody");
	for (int i = 0; i < 2; i++) {                            /* the second time all the first one left is still there */
		audio_tap_enable(a, 0, false);
		at = atomic_load(&card_n);
		T_CHECK(audio_tap_enable(a, 0, true));
		T_WAIT(atomic_load(&card_n) >= at + 300, 20000);
		T_CHECK_MSG(atomic_load(&card_n) >= at + 300, "%d after %d", atomic_load(&card_n), at);
	}
	T_CASE("... and what it could keep is of the last time it was switched on");
	wrong = old = 0;
	while (audio_tap_take(a, 0, &t)) { if (n++ < 32) look_at(&t, at, &k_was, &seq_was); else break; }
	T_CHECK_MSG(n >= 32, "%d", n);
	T_EQ(wrong, 0); T_EQ(old, 0);
	T_CASE("gone while it is switched on: nothing waits for it, and all it took is given back");
}

int main(void)
{
	config_t cfg;
	audio_layout_t l;
	rig_defaults(&cfg);
	memset(&l, 0, sizeof l);
	l.n_radios = 1;
	l.channel[0] = AUDIO_CH_LEFT;
	l.gate[0] = RX_GATE_COS;
	split_transfers(&cfg.audio, &l);
	dry(&cfg.audio, &l);
	a = audio_new(&cfg.audio, &l);
	if (!a || audio_start(a) != 0) { t_log_dump(); return 2; }
	on_and_off();
	nobody_takes_them();
	audio_free(a);
	T_CHECK(true);
	return t_done("tap");
}
