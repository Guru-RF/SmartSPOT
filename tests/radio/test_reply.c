/* test_reply.c — one over after another with a talker on a SvxLink TG who answers each of them, as a parrot there does.
 * Every answer is the same hundred frames, and each of its first ten and of its last ten is a tone of its own, so
 * that what the sound card gets for the transmitter says which frame it was, period by period.
 *
 * What a link gives is queued for the transmitter (audio.c, tx_ring: 16 frames) and taken off one frame a period.
 * While the carrier is brought up (tx_delay) nothing is taken off, so that much stays queued behind the rest for as
 * long as the over lasts, and so does what came in a bunch. Before, the over was ended 140 ms after SvxLink said
 * that its talker had stopped (the output delay and 40 ms), whatever was still queued: the end of what was said was
 * not sent, and what the sound card had not taken by then stayed in the queue, where nobody dropped it. It was the
 * first thing sent in the next over, in front of that one's first word, and one or more frames were added to it with
 * every over; once the queue was full with it, the first frames of the new over found no room and were lost.
 *
 * Now the over ends when the sound card has taken what was queued for it (engine.c: one period a frame, then the
 * output delay; never longer than the network may be silent anyway), the end that is trimmed is the end, nothing the
 * decoder makes up comes after it, and whatever is queued when the PTT line goes down or up is dropped (radio.c): the
 * frames that were queued then and no others (audio_tx_discard()), so that an over that begins in the same moment
 * loses nothing. Every answer is sent as the first one is: its first frame first, nothing of the answer before.
 *
 * The real audio.c, engine.c, radio.c and Opus on rig.c, with the times a unit has (tx_delay 150 ms, tx_tail 100 ms,
 * the level's look-ahead 100 ms, output delay 100 ms, 50 ms trimmed). The overs of the local station are a recorded voice (speech/). Time is the
 * rig's. On the earlier source (make reply-red) the checks fail, not the compiler. */
#include "t.h"
#include "rig.h"
#include "audio.h"
#include "radio.h"
#include "opus_codec.h"
#include "reflector.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define SEC     RATE
#define REPLY   100                     /* frames of an answer: 2 s */
#define MARKS   10                      /* its first frames, and its last: each a tone of its own */
#define LOOK    5                       /* periods the level of what is transmitted looks ahead ([tx] normalize, on by default: 100 ms) */
#define LEAD    (13 + LOOK)             /* periods from the PTT line to the first sound: tx_delay (150 ms: 8), the look-ahead and the
                                         * output delay (100 ms: 5) */
#define TRIM    2                       /* whole periods of the end that are silenced: 50 ms are two and a half */
#define WORD_S  (SEC * 5 / 2)
#define MAXP    1000

enum { QUIET = -1, BODY = 50, TAIL = 100 };     /* 0..9: that frame of the beginning; TAIL + k: frame k of the end */

static rig_t   R;
static uint8_t pkt[REPLY][AH_MAX_OPUS];
static int     pkt_len[REPLY];
static int16_t word[WORD_S];

static double hz_of(int i)
{
	if (i < MARKS) return 500.0 + 150.0 * i;                                /* 500 .. 1850 */
	if (i >= REPLY - MARKS) return 2150.0 + 150.0 * (i - (REPLY - MARKS));   /* 2150 .. 3500 */
	return 4000.0;
}

static double power_at(const int16_t *p, int n, double hz)
{
	double w = 2.0 * M_PI * hz / RATE, c = 2.0 * cos(w), s1 = 0, s2 = 0;
	for (int i = 0; i < n; i++) {
		double s0 = p[i] * (0.5 - 0.5 * cos(2.0 * M_PI * (i + 0.5) / n)) + c * s1 - s2;
		s2 = s1; s1 = s0;
	}
	return s1 * s1 + s2 * s2 - c * s1 * s2;
}

/* which frame a period is */
static int what(const int16_t *p, int n)
{
	double e = 0, top = power_at(p, n, 4000.0);
	int best = BODY;
	for (int i = 0; i < n; i++) e += (double)p[i] * p[i];
	if (e / n < 30.0 * 30.0) return QUIET;                                  /* quieter than -60 dBFS */
	for (int i = 0; i < MARKS; i++) {
		double v = power_at(p, n, hz_of(i));
		if (v > top) { top = v; best = i; }
		v = power_at(p, n, hz_of(REPLY - MARKS + i));
		if (v > top) { top = v; best = TAIL + i; }
	}
	return best;
}

/* What one answer was on the air. */
typedef struct {
	int seen[MAXP], n;      /* every period while the PTT line was down */
	int queued;             /* frames waiting when the talker stopped */
	int left;               /* ... and when the carrier had gone */
	int down_ms;            /* from "the talker stopped" to the PTT line going up */
	int lost;               /* frames the queue did not take */
} heard_t;
static heard_t *cur;
static void heard(const int16_t *lr, int frames)
{
	int16_t m[PERIOD] = { 0 };
	if (!out.keyed || !cur || cur->n >= MAXP) return;
	for (int i = 0; i < frames && i < PERIOD; i++) m[i] = lr[2 * i];
	cur->seen[cur->n++] = what(m, PERIOD);
}

static const char *name_of(int v)
{
	static char b[4][16];
	static int k;
	char *s = b[k++ & 3];
	if (v == QUIET) return "-";
	if (v == BODY) return "body";
	snprintf(s, sizeof b[0], "%c%d", v >= TAIL ? 'T' : 'H', (v >= TAIL ? v - TAIL : v) % 100);
	return s;
}

static void say(reflector_event_type_t type)
{
	reflector_event_t e = { .type = type, .tg = rig_home[0] };
	snprintf(e.callsign, sizeof e.callsign, "PARROT");
	engine_on_reflector_event(R.eng, &e, 0);
}

static void up(const char *conf)
{
	rig_audio_conf = conf;
	rig_defaults(&R.cfg);
	R.cfg.radios[0].tx_delay_ms = 150;      /* a unit's, not the rig's 100 */
	R.gate = true;
	R.norm = true;
	rig_start(&R, NULL, NULL);
	rig_heard = heard;
	cur = NULL;
	rig_idle(&R, 400);
}
static void down(void) { rig_heard = NULL; cur = NULL; rig_stop(&R); rig_audio_conf = ""; }

/* The local station's over; what of it went to the link. */
static void over(int *sent)
{
	rig_clear();
	rig_squelch(&R, true);
	for (int i = 0; i + PERIOD <= WORD_S; i += PERIOD) rig_period(&R, word + i);
	rig_squelch(&R, false);
	for (int w = 0; !out.stops && w < 3000; w += 20) rig_period(&R, NULL);
	*sent = out.sent;
}

/* The answer: frames first..last, the first `bunch` of them at once; "the talker stopped" comes `after` periods behind
 * the last frame (0: with it), or, with `early` frames still to come, before those. */
static void answer(heard_t *h, int first, int last, int bunch, int after, int early)
{
	memset(h, 0, sizeof *h);
	cur = h;
	say(RE_TALKER_START);
	for (int i = first; i <= last; i++) {
		if (early && i == last + 1 - early) { h->queued = radio_tx_pending(R.mgr, 0); say(RE_TALKER_STOP); }
		int was = radio_tx_pending(R.mgr, 0);
		engine_on_net_audio(R.eng, pkt[i], pkt_len[i], 0);
		if (radio_tx_pending(R.mgr, 0) == was) h->lost++;
		if (i - first < bunch - 1) continue;
		rig_period(&R, NULL);
	}
	for (int k = 0; k < after; k++) rig_period(&R, NULL);
	if (!early) { h->queued = radio_tx_pending(R.mgr, 0); say(RE_TALKER_STOP); }
	while (out.keyed && h->down_ms < 3000) { rig_period(&R, NULL); h->down_ms += 20; }
	h->left = radio_tx_pending(R.mgr, 0);
	cur = NULL;
}

/* The periods of one answer that is sent whole: silence while the carrier comes up and the delay runs, every frame
 * first..last in its turn, but for the end that is trimmed. The last period before that is half of it. */
static int whole(int *want, int first, int last, int trimmed)
{
	int n = 0;
	for (int i = 0; i < LEAD; i++) want[n++] = QUIET;
	for (int i = first; i <= last - trimmed; i++) want[n++] = i < MARKS ? i : i >= REPLY - MARKS ? TAIL + i - (REPLY - MARKS) : BODY;
	return n;
}

/* The first period that is not what it should be; -1: none. After the last one that is wanted: silence (after 0), or
 * whatever there is (1: a roger beep), or silence and the decoder going on with the last sound for a moment, as it does
 * when nobody said that this was the end (2). */
static int differs(const heard_t *h, const int *want, int n_want, int after)
{
	for (int i = 0; i < h->n; i++) {
		if (i < n_want ? h->seen[i] == want[i] : after == 1 || h->seen[i] == QUIET) continue;
		if (i >= n_want && after == 2 && i < n_want + 3 && h->seen[i] == want[n_want - 1]) continue;
		return i;
	}
	return h->n < n_want ? h->n : -1;
}
#define SAME(h, want, n_want, after, ...) do { \
	int at_ = differs(h, want, n_want, after); \
	T_CHECK_MSG(at_ < 0, __VA_ARGS__); \
	if (at_ >= 0) fprintf(stderr, "     period %d of %d is %s, not %s\n", at_, (h)->n, at_ < (h)->n ? name_of((h)->seen[at_]) : "there", \
	                      at_ < n_want ? name_of(want[at_]) : "-"); \
	} while (0)

/* Six overs, each answered; the answers must all be the one that is sent whole. */
static void exchanges(const char *conf, bool beep, int bunch, int after, const char *how)
{
	static heard_t h[6];
	static char name[240];
	int want[MAXP], n_want = whole(want, 0, REPLY - 1, TRIM), sent[6];
	up(conf);
	for (int x = 0; x < 6; x++) {
		over(&sent[x]);
		rig_idle(&R, 300);
		answer(&h[x], 0, REPLY - 1, bunch, after, 0);
		rig_idle(&R, 300);
	}
	snprintf(name, sizeof name, "%s: the first answer is sent from its first frame to its end", how);
	T_CASE(name);
	SAME(&h[0], want, n_want, beep, "the first answer");
	T_CHECK_MSG(h[0].lost == 0, "%d frames found no room", h[0].lost);
	snprintf(name, sizeof name, "%s: ... and nothing of it is queued any more when its carrier has gone", how);
	T_CASE(name);
	T_CHECK_MSG(h[0].left == 0, "%d frames (%d when the talker stopped)", h[0].left, h[0].queued);
	snprintf(name, sizeof name, "%s: the carrier stays for what was queued, the look-ahead, the output delay and the tail, and no longer", how);
	T_CASE(name);
	for (int x = 0; x < 6 && !beep; x++) {
		int most = h[x].queued * 20 + LOOK * 20 + R.cfg.audio.output_delay_ms + 40 + R.cfg.radios[0].tx_tail_ms + 40;
		T_CHECK_MSG(h[x].down_ms <= most && h[x].down_ms < 700, "answer %d: %d ms with %d frames queued (%d at most)", x + 1, h[x].down_ms, h[x].queued, most);
	}
	snprintf(name, sizeof name, "%s: every later answer is as the first: its own first frame first, nothing lost, nothing left", how);
	T_CASE(name);
	for (int x = 1; x < 6; x++) {
		SAME(&h[x], want, n_want, beep, "answer %d", x + 1);
		T_CHECK_MSG(h[x].left == 0 && h[x].lost == 0, "answer %d: %d frames left, %d found no room", x + 1, h[x].left, h[x].lost);
		T_CHECK_MSG(h[x].n == h[0].n && !memcmp(h[x].seen, h[0].seen, (size_t)h[0].n * sizeof h[0].seen[0]),
		            "answer %d: the PTT line was down for %d periods, %d the first time, or not with the same in them", x + 1, h[x].n, h[0].n);
	}
	snprintf(name, sizeof name, "%s: the local station's overs go to the link as the first one did", how);
	T_CASE(name);
	for (int x = 1; x < 6; x++)
		T_CHECK_MSG(sent[x] == sent[0] && sent[x] > WORD_S / PERIOD - 10, "over %d: %d frames, %d the first time", x + 1, sent[x], sent[0]);
	if (beep) {
		snprintf(name, sizeof name, "%s: and there was one", how);
		T_CASE(name);
		int more = 0;
		for (int i = n_want; i < h[0].n; i++) more += h[0].seen[i] != QUIET;
		T_CHECK_MSG(more >= 3, "%d periods with a sound behind the answer", more);
	}
	down();
}

int main(void)
{
	static heard_t h, h2;
	int want[MAXP], n_want;
	int16_t *pcm;
	int n = sig_wav("cmu_us_rms_arctic_a0009.wav", &pcm);
	if (n < WORD_S) { fprintf(stderr, "the recording is too short\n"); return 2; }
	memcpy(word, pcm, sizeof word);
	free(pcm);
	opus_chan_t *enc = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	double ph = 0;
	for (int i = 0; i < REPLY; i++) {
		int16_t f[PERIOD];
		for (int k = 0; k < PERIOD; k++) { f[k] = (int16_t)lrint(3277.0 * sin(ph)); ph += 2.0 * M_PI * hz_of(i) / RATE; }     /* -20 dBFS */
		pkt_len[i] = opus_chan_encode(enc, f, PERIOD, pkt[i], AH_MAX_OPUS);
		if (pkt_len[i] <= 0) return 2;
	}
	opus_chan_free(enc);

	exchanges("", false, 0, 0, "the talker stops with its last frame");
	exchanges("", false, 0, 1, "... a period after it");
	exchanges("", false, 6, 1, "its first six frames come at once");
	exchanges("roger_beep = on\nroger_beep_min_sec = 1\n", true, 0, 0, "with the roger beep behind every answer");

	up("");
	T_CASE("a talker who has stopped before the transmitter's audio is on: what was said is sent, and nothing is left");
	answer(&h, 0, 5, 0, 0, 0);                              /* 120 ms, and the carrier takes 150 */
	n_want = whole(want, 0, 5, TRIM);
	SAME(&h, want, n_want, 0, "six frames");
	T_CHECK_MSG(h.left == 0 && h.lost == 0, "%d left, %d lost", h.left, h.lost);
	rig_idle(&R, 300);
	answer(&h2, 0, REPLY - 1, 0, 0, 0);
	n_want = whole(want, 0, REPLY - 1, TRIM);
	SAME(&h2, want, n_want, 0, "the answer after it");

	T_CASE("\"the talker stopped\" comes before the last two frames: nothing is cut out of them, and all of it is sent");
	rig_idle(&R, 300);
	answer(&h, 0, REPLY - 1, 0, 0, 2);
	n_want = whole(want, 0, REPLY - 1, 0);                  /* its end is the network going silent: nothing says where the tail is */
	SAME(&h, want, n_want, 2, "the answer");
	T_CHECK_MSG(h.left == 0 && h.lost == 0, "%d left, %d lost", h.left, h.lost);

	T_CASE("an answer the local station cuts short leaves nothing for the next one");
	rig_idle(&R, 300);
	cur = &h; memset(&h, 0, sizeof h);
	say(RE_TALKER_START);
	for (int i = 0; i < 40; i++) { engine_on_net_audio(R.eng, pkt[i], pkt_len[i], 0); rig_period(&R, NULL); }
	int queued = radio_tx_pending(R.mgr, 0);
	rig_squelch(&R, true);                                  /* it keys up over it */
	rig_period(&R, NULL);
	T_CHECK_MSG(queued > 0 && radio_tx_pending(R.mgr, 0) == 0, "%d queued, %d after", queued, radio_tx_pending(R.mgr, 0));
	cur = NULL;
	rig_idle(&R, 200);
	rig_squelch(&R, false);
	rig_idle(&R, 1200);
	answer(&h2, 0, REPLY - 1, 0, 0, 0);
	n_want = whole(want, 0, REPLY - 1, TRIM);
	SAME(&h2, want, n_want, 0, "the answer after it");
	down();

	up("");
	T_CASE("dropping what is queued takes what was queued then, and not what is handed over a moment later");
	for (int i = 0; i < 5; i++) audio_tx_push(R.audio, 0, pkt[50], pkt_len[50]);
	audio_tx_discard(R.audio, 0);
	for (int i = 0; i < 3; i++) audio_tx_push(R.audio, 0, pkt[i], pkt_len[i]);       /* before the audio thread's next period */
	rig_period(&R, NULL);
	T_CHECK_MSG(radio_tx_pending(R.mgr, 0) == 3, "%d of the 3 new frames are there", radio_tx_pending(R.mgr, 0));
	T_CASE("... what a carrier finds queued that is not its own is not sent with it, and its own first frame is the first");
	for (int i = 0; i < 9; i++) audio_tx_push(R.audio, 0, pkt[50], pkt_len[50]);     /* twelve wait, and nothing is keyed */
	rig_idle(&R, 100);
	T_CHECK_MSG(radio_tx_pending(R.mgr, 0) == 12 && !out.keyed, "%d, PTT %d", radio_tx_pending(R.mgr, 0), out.keyed);
	answer(&h, 0, REPLY - 1, 0, 0, 0);
	n_want = whole(want, 0, REPLY - 1, TRIM);
	SAME(&h, want, n_want, 0, "the answer");
	T_CHECK_MSG(h.left == 0 && h.lost == 0, "%d left, %d lost", h.left, h.lost);
	down();
	return t_done("reply");
}
