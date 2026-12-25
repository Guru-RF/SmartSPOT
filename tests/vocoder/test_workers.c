/* test_workers.c — the three digital-voice backends (BrandMeister DMR, D-STAR,
 * YSF/Fusion) end to end, against fake network peers on 127.0.0.1 and a
 * vocoder that is either the fake stick (hardware path) or the toy fixture
 * codec attached as the software backend ("no stick" path).
 *
 * What travels is real protocol framing built and parsed by the daemon's own
 * code (the fake peers and the rig are in netrig.c); the "voice" is the toy
 * fixture's pitch-only coding, so a tone can be followed from one end to the
 * other. No real network, reflector, stick or radio is involved, and nothing
 * here says how any real vocoder sounds.
 *
 * The same file builds against the pinned baseline tree (-DT_BASELINE, see the
 * Makefile's `baseline-red` target). There only the hardware-path regression
 * checks are compiled, and the ones marked RED fail — which is the point: they
 * pin behaviour this change set altered.
 */
#include "t.h"
#include "fake_stick.h"
#include "netrig.h"
#include "toy_codec.h"

#include "vocoder/ambe_fec.h"   /* test utility in both builds */

#include "bm/ambe_shared.h"
#include "bm/brandmeister.h"
#include "bm/dmr.h"
#include "config.h"
#include "dstar/dstar.h"
#include "dstar/dstar_frame.h"
#include "opus_codec.h"
#include "ysf/ysf.h"
#include "ysf/ysf_frame.h"

#ifndef T_BASELINE
#include "bm/talker.h"
#include "ta_sender.h"
#include "toy_plugin.h"
#include "vocoder/vocoder.h"
#endif

#include <pthread.h>
#include <unistd.h>

#ifndef AMBE_SHARED_BUSY
#define AMBE_SHARED_BUSY (-16)  /* the baseline has no such code: that is the test */
#endif

/* ==== the vocoder handed to a backend ====================================== */

#ifdef T_BASELINE
typedef ambe_shared_t *voc_t;
static voc_t voc_hardware(fake_stick_t *fs) { return ambe_shared_open(fake_stick_path(fs), 460800, 0); }
static void  voc_close(voc_t v) { if (v) ambe_shared_close(v); }
#else
typedef vocoder_t *voc_t;
static voc_t voc_make(vocoder_backend_t a, vocoder_backend_t b)
{
	vocoder_config_t c;
	memset(&c, 0, sizeof c);
	c.prefer[0] = a;
	c.prefer[1] = b;
	return vocoder_new(&c);
}
static voc_t voc_hardware(fake_stick_t *fs)
{
	voc_t v = voc_make(VOC_HARDWARE, VOC_NONE);
	if (vocoder_attach_hardware(v, fake_stick_path(fs), 460800, 0, "FAKE3000") != 0) {
		vocoder_free(v);
		return NULL;
	}
	return v;
}
static voc_t voc_software(toy_variant_t variant)
{
	voc_t v = voc_make(VOC_SOFTWARE, VOC_NONE);   /* no stick anywhere in this setup */
	if (vocoder_attach_software(v, toy_plugin_get(variant)) != 0) {
		vocoder_free(v);
		return NULL;
	}
	return v;
}
static void voc_close(voc_t v) { vocoder_free(v); }
#endif

/* ==== scenarios ============================================================ */

/* Both directions work: a tone from the network reaches the radio side with
 * its pitch, a tone from the radio side reaches the network with its pitch. */
static void full_path(const net_t *net, voc_t v, int want_tag, const char *label)
{
	char name[160];
	rig_t r;
	snprintf(name, sizeof name, "%s, %s: receive and transmit end to end", net->name, label);
	T_CASE(name);
	if (!v) { T_CHECK_MSG(v != NULL, "no vocoder for this scenario"); return; }
	if (rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "%s did not connect to the fake peer", net->name); rig_down(&r); return; }
	T_EQ(peer_seen(r.peer).frames, 0);

	/* --- network -> radio --- */
	int starts = 0, stops = 0;
	net->inject(r.peer, 50, 60, rig_listen, &r);
	t_msleep(150);
	rig_listen(&r);
	net->events(r.w, &starts, &stops);
	T_EQ(starts, 1);
	T_CHECK_MSG(r.n_heard >= 40 * 320, "heard only %d samples", r.n_heard);
	if (r.n_heard >= 40 * 320) {
		/* skip the codec's first frames, then look at one second of it */
		const int16_t *x = r.heard + 10 * 320;
		int n = r.n_heard - 10 * 320;
		if (n > 16000) n = 16000;
		T_CHECK_MSG(toy_rms(x, n) > 1000.0, "RMS %.0f", toy_rms(x, n));
		int lag = toy_pcm_lag(x, n, 40, 250);           /* 50 samples at 8 kHz = 100 at 16 kHz */
		T_CHECK_MSG(lag >= 97 && lag <= 103, "period %d", lag);
	}
	T_WAIT((net->events(r.w, &starts, &stops), stops >= 1), 2500);
	T_EQ(stops, 1);
	T_EQ(starts, 1);

	/* --- radio -> network --- */
	const int n_talk = 40;
	T_EQ(rig_talk(&r, n_talk, 1), n_talk);
	net->tx_stop(r.w);
	T_WAIT(peer_seen(r.peer).term >= 1, 2000);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.term, 1);
	T_EQ(s.hdr, net->has_header ? 1 : 0);
	T_EQ(s.undecodable, 0);
	/* every 20 ms of audio became one frame (BrandMeister fills its last burst) */
	const int whole = n_talk - n_talk % net->per_pkt;
	const int sent = net == &NET_BM ? n_talk : whole;
	T_EQ(s.frames, net == &NET_BM ? whole + net->per_pkt : whole);
	tally_t t = tally(&r, 0, sent);
	T_EQ(t.invalid, 0);
	T_EQ(t.valid, sent);
	T_CHECK_MSG(t.pitched >= sent - 8, "only %d of %d frames carry the tone's pitch", t.pitched, sent);
	if (want_tag == TOY_TAG_PLUGIN) { T_CHECK(t.tag_plugin >= sent - 8); T_EQ(t.tag_stick, 0); }
	if (want_tag == TOY_TAG_STICK)  { T_CHECK(t.tag_stick >= sent - 8);  T_EQ(t.tag_plugin, 0); }
	rig_down(&r);
}

/* RED on the baseline. BrandMeister fills the last, incomplete burst of an
 * over. What it fills it with must be AMBE+2 frames (the silence frame), not
 * bytes that are no frame at all. */
static void reg_padding(voc_t v)
{
	rig_t r;
	T_CASE("brandmeister: the last burst of an over is filled with valid silence frames");
	if (!v || rig_up(&r, &NET_BM, v) != 0) { T_CHECK_MSG(0, "setup failed"); return; }
	T_EQ(rig_talk(&r, 40, 1), 40);                          /* 13 bursts and one frame over */
	brandmeister_tx_stop(r.w);
	T_WAIT(peer_seen(r.peer).term >= 1, 2000);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.frames, 42);
	tally_t pad = tally(&r, 40, 42);
	T_EQ(pad.invalid, 0);
	T_EQ(pad.silence_const, 2);
	tally_t all = tally(&r, 0, 42);
	T_EQ(all.invalid, 0);
	rig_down(&r);
}

/* RED on the baseline. A chip answer of the wrong length (49 bits instead of
 * 72) must not go out as a voice frame padded with whatever was in memory. */
static void reg_short_frames(const net_t *net)
{
	char name[160];
	rig_t r;
	fake_stick_t *fs = fake_stick_new();
	snprintf(name, sizeof name, "%s: a short answer from the chip is never sent as a voice frame", net->name);
	T_CASE(name);
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	fake_stick_set(fs, FS_SHORT_ENCODE, 1);
	voc_t v = voc_hardware(fs);
	if (!v || rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "setup failed"); voc_close(v); fake_stick_free(fs); return; }
	rig_talk(&r, 30, 1);
	net->tx_stop(r.w);
	t_msleep(400);
	seen_t s = peer_seen(r.peer);
	tally_t t = tally(&r, 0, s.frames);
	T_EQ(t.invalid, 0);
	T_EQ(s.undecodable, 0);
	/* Every answer was short, so there is no voice to send at all. (Fusion
	 * re-codes the frame's error protection on the way out, so there the
	 * damage would not even show as an invalid frame — only as noise.) */
	T_EQ(s.voice_pkts, 0);
	T_EQ(s.hdr, 0);
	fake_stick_stats_t st;
	fake_stick_stats(fs, &st);
	T_CHECK_MSG(st.enc[net->codec] >= 20, "the chip was asked only %d times", st.enc[net->codec]);
	rig_down(&r);
	voc_close(v);
	fake_stick_free(fs);
}

/* RED on the baseline. With the stick gone, no frame can be encoded. Then no
 * over may be opened on the network: no call header, no terminator, nothing
 * that makes other stations' radios open up for a transmission without voice. */
static void reg_dead_stick(const net_t *net)
{
	char name[160];
	rig_t r;
	fake_stick_t *fs = fake_stick_new();
	snprintf(name, sizeof name, "%s: no over is opened on the network when nothing can be encoded", net->name);
	T_CASE(name);
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	voc_t v = voc_hardware(fs);
	if (!v || rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "setup failed"); voc_close(v); fake_stick_free(fs); return; }
	fake_stick_unplug(fs);
	rig_talk(&r, 30, 1);
	net->tx_stop(r.w);
	t_msleep(400);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.voice_pkts, 0);
	T_EQ(s.hdr, 0);
	T_EQ(s.term, 0);
	rig_down(&r);
	voc_close(v);
	fake_stick_free(fs);
}

/* RED on the baseline. "The other mode has the stick, drop this frame" and
 * "the stick failed" must not look the same to the caller. */
static void reg_busy_code(void)
{
	fake_stick_t *fs = fake_stick_new();
	uint8_t a2[9], ds[9];
	int16_t out[160];
	T_CASE("ambe_shared: yielding to the other mode is not reported as a failure");
	if (!fs) { T_SKIP("no pseudo-terminal available"); return; }
	ambe_shared_t *sh = ambe_shared_open(fake_stick_path(fs), 460800, 0);
	T_CHECK(sh != NULL);
	toy_make_frame(C_A2, 40, 16, TOY_TAG_PEER, a2);
	toy_make_frame(C_DS, 60, 16, TOY_TAG_PEER, ds);
	T_EQ(ambe_shared_decode(sh, AMBE_MODE_DMR, a2, 9, out), 160);
	int yielded = ambe_shared_decode(sh, AMBE_MODE_DSTAR, ds, 9, out);
	fake_stick_unplug(fs);
	int failed = ambe_shared_decode(sh, AMBE_MODE_DMR, a2, 9, out);
	T_CHECK(yielded < 0 && failed < 0);
	T_CHECK_MSG(yielded != failed, "both are %d", yielded);
	T_EQ(yielded, AMBE_SHARED_BUSY);
	ambe_shared_close(sh);
	fake_stick_free(fs);
}

static void hardware_paths(void)
{
	static const net_t *const nets[3] = { &NET_BM, &NET_DS, &NET_YS };
	for (int i = 0; i < 3; i++) {
		fake_stick_t *fs = fake_stick_new();
		if (!fs) { T_CASE("hardware path"); T_SKIP("no pseudo-terminal available"); return; }
		voc_t v = voc_hardware(fs);
		full_path(nets[i], v, TOY_TAG_STICK, "fake stick");
		fake_stick_stats_t st;
		fake_stick_stats(fs, &st);
		T_EQ(st.proto_err + st.unconfigured + st.bad_rate + st.dec_mode_mismatch, 0);
		T_CHECK(st.enc[nets[i]->codec] >= 40 && st.dec[nets[i]->codec] >= 60);
		voc_close(v);
		fake_stick_free(fs);
	}
	{
		fake_stick_t *fs = fake_stick_new();
		if (fs) {
			voc_t v = voc_hardware(fs);
			reg_padding(v);
			voc_close(v);
			fake_stick_free(fs);
		}
	}
	for (int i = 0; i < 3; i++) reg_short_frames(nets[i]);
	for (int i = 0; i < 3; i++) reg_dead_stick(nets[i]);
	reg_busy_code();
}

#ifndef T_BASELINE
/* ---- only possible with the seam: software backends, one-way vocoders ----- */

static const char *codec_label(const net_t *net)
{
	return net->codec == C_DS ? "AMBE 3600x2400" : "AMBE+2 3600x2450";
}

/* A vocoder that cannot encode this codec: transmit audio is refused at the
 * door and nothing at all goes to the network; receiving still works. */
static void no_encoder(const net_t *net, voc_t v, int can_receive)
{
	char name[160], msg[200];
	rig_t r;
	snprintf(name, sizeof name, "%s: without an encoder, transmit is refused and nothing is sent", net->name);
	T_CASE(name);
	if (!v || rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "setup failed"); return; }
	t_log_reset();
	T_EQ(rig_talk(&r, 60, 0), 0);                           /* every frame turned away */
	net->tx_stop(r.w);
	t_msleep(300);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.voice_pkts + s.hdr + s.term + s.frames, 0);
	snprintf(msg, sizeof msg, "%s: transmit audio refused — no %s encoder", net->name, codec_label(net));
	T_EQ(t_log_count_level(1, msg), 1);                     /* said once, not sixty times */
	if (can_receive) {
		int starts = 0, stops = 0;
		net->inject(r.peer, 50, 30, rig_listen, &r);
		t_msleep(150);
		rig_listen(&r);
		net->events(r.w, &starts, &stops);
		T_EQ(starts, 1);
		T_CHECK(r.n_heard >= 20 * 320 && toy_rms(r.heard + 5 * 320, r.n_heard - 5 * 320) > 1000.0);
	}
	rig_down(&r);
}

/* A vocoder that cannot decode this codec: an incoming over raises no talker
 * (the radio is not keyed for it) and plays nothing; transmitting still works. */
static void no_decoder(const net_t *net, voc_t v)
{
	char name[160], msg[200];
	rig_t r;
	snprintf(name, sizeof name, "%s: without a decoder, incoming voice keys nothing", net->name);
	T_CASE(name);
	if (!v || rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "setup failed"); return; }
	t_log_reset();
	int starts = 0, stops = 0;
	net->inject(r.peer, 50, 60, rig_listen, &r);
	t_msleep(1300);                                         /* past any talker time-out */
	rig_listen(&r);
	net->events(r.w, &starts, &stops);
	T_EQ(starts, 0);
	T_EQ(stops, 0);
	T_EQ(r.n_heard, 0);
	snprintf(msg, sizeof msg, "%s: received audio dropped — no %s decoder", net->name, codec_label(net));
	T_EQ(t_log_count_level(1, msg), 1);
	T_CHECK(net->connected(r.w));                           /* and the link is not torn down for it */

	T_EQ(rig_talk(&r, 40, 1), 40);
	net->tx_stop(r.w);
	T_WAIT(peer_seen(r.peer).term >= 1, 2000);
	seen_t s = peer_seen(r.peer);
	T_EQ(s.term, 1);
	tally_t t = tally(&r, 0, s.frames);
	T_EQ(t.invalid, 0);
	T_CHECK(t.pitched >= 30);
	rig_down(&r);
}

/* The software vocoder dies in the middle of an over: the frames stop, the
 * over is closed properly, and the next attempt is refused. */
static void encoder_dies_mid_over(const net_t *net)
{
	char name[160];
	rig_t r;
	snprintf(name, sizeof name, "%s: a vocoder failing mid-over ends in refusal, not in garbage", net->name);
	T_CASE(name);
	toy_plugin_reset();
	voc_t v = voc_software(TOYV_FULL);
	if (!v || rig_up(&r, net, v) != 0) { T_CHECK_MSG(0, "setup failed"); if (v) voc_close(v); return; }
	T_EQ(rig_talk(&r, 20, 1), 20);
	T_WAIT(peer_seen(r.peer).frames >= 15, 1000);
	atomic_store(&toy_inject.badfec_encode, 1);             /* from now on: not frames */
	rig_talk(&r, 40, 0);
	net->tx_stop(r.w);
	T_WAIT(peer_seen(r.peer).term >= 1, 2000);
	seen_t s = peer_seen(r.peer);
	tally_t t = tally(&r, 0, s.frames);
	T_EQ(t.invalid, 0);                                     /* none of the garbage got out */
	T_EQ(s.term, 1);                                        /* the over that had begun was closed */
	T_EQ(vocoder_route(v, (vocoder_codec_t)net->codec, VOCODER_ENCODE), VOC_NONE);
	atomic_store(&toy_inject.badfec_encode, 0);
	T_EQ(rig_talk(&r, 10, 0), 0);                           /* refused until restart */
	rig_down(&r);
	voc_close(v);
	toy_plugin_reset();
}

static void software_paths(void)
{
	static const net_t *const nets[3] = { &NET_BM, &NET_DS, &NET_YS };
	/* no stick: a software backend alone carries all three networks */
	for (int i = 0; i < 3; i++) {
		voc_t v = voc_software(TOYV_FULL);
		full_path(nets[i], v, TOY_TAG_PLUGIN, "software backend, no stick");
		if (v) voc_close(v);
	}
	/* a decode-only AMBE+2 vocoder (the shape of a decode-only library) */
	for (int i = 0; i < 3; i += 2) {
		voc_t v = voc_software(TOYV_DECODE_ONLY);
		no_encoder(nets[i], v, 1);
		if (v) voc_close(v);
	}
	/* an encode-only vocoder */
	for (int i = 0; i < 3; i++) {
		voc_t v = voc_software(TOYV_ENCODE_ONLY);
		no_decoder(nets[i], v);
		if (v) voc_close(v);
	}
	/* D-STAR with a vocoder that only does AMBE+2: nothing in either direction.
	 * (The daemon would not start the backend at all — vocoder_backend_ready —
	 * this checks the backend's own guard.) */
	{
		voc_t v = voc_software(TOYV_AMBE2_ONLY);
		T_CASE("dstar: a vocoder for the other codec is not used for this one");
		T_CHECK(!vocoder_backend_ready(v, VOCODER_DSTAR, "dstar", "D-STAR"));
		no_encoder(&NET_DS, v, 0);
		if (v) voc_close(v);
	}
	for (int i = 0; i < 3; i++) encoder_dies_mid_over(nets[i]);

	/* the stick is still found by the same probe the daemon uses */
	fake_stick_t *fs = fake_stick_new();
	T_CASE("the daemon's stick probe sees the fake stick");
	if (fs) {
		char id[96] = "";
		T_EQ(brandmeister_ambe_probe(fake_stick_path(fs), 460800, id, sizeof id), 0);
		T_CHECK_MSG(!strcmp(id, "FAKE3000 test-fixture"), "got '%s'", id);
		fake_stick_free(fs);
	} else {
		T_SKIP("no pseudo-terminal available");
	}
}

/* ==== who talks on BrandMeister ============================================ */

/* What the worker tells of the streams the master relays: of each its source id with the callsign and first name the RadioID
 * file has for it, and what the station says it is in the stream's own DMR Talker Alias, as its source's. */
typedef struct {
	int      starts, stops, aliases;
	uint32_t src;
	char     call[16], name[24], alias[DMR_TA_TEXT_MAX];
	char     all[600];          /* every alias told, "src:alias|" */
} told_t;

static void told(void *w, told_t *t)
{
	bm_event_t e;
	while (brandmeister_get_event(w, &e) == 0) {
		if (e.type == BM_TALKER_START) {
			t->starts++;
			t->src = e.src;
			snprintf(t->call, sizeof t->call, "%s", e.call);
			snprintf(t->name, sizeof t->name, "%s", e.name);
		} else if (e.type == BM_TALKER_STOP) {
			t->stops++;
		} else if (e.type == BM_TALKER_ALIAS) {
			t->aliases++;
			snprintf(t->alias, sizeof t->alias, "%s", e.alias);
			size_t n = strlen(t->all);
			snprintf(t->all + n, sizeof t->all - n, "%u:%s|", e.src, e.alias);
		}
	}
}

static int wrong_cs(const uint8_t lc[9])
{
	unsigned sum = 0;
	for (int i = 0; i < 9; i++)
		sum += lc[i];
	return (int)((sum % 31 + 1) % 31);
}

/* A stream as the master relays it: the voice LC header, n_sf superframes of the toy codec's voice whose bursts B-E carry the
 * LCs of lcs[], one a superframe and in turn (n_lcs 0: a null EMB, as when there is nothing to say; lcs[bad] with a wrong
 * checksum), and the terminator. src: the source id of every packet; sid: the stream id. */
static void stream(rig_t *r, uint32_t src, uint32_t sid, const uint8_t (*lcs)[9], int n_lcs, int bad, int n_sf)
{
	uint8_t b[DMR_FRAME_BYTES], seq = 0;
	memset(b, 0, sizeof b);
	dmr_build_lc_header(src, BM_TG, 0, b);
	netrig_bm_dmrd(r->peer, seq++, 0x80 | 0x20 | 1, src, sid, b);
	for (int f = 0; f < n_sf; f++) {
		for (int v = 0; v < 6; v++) {
			uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
			for (int k = 0; k < DMR_AMBE_PER_BURST; k++)
				netrig_frame(C_A2, 50, am[k]);
			memset(b, 0, sizeof b);
			dmr_build_voice((const uint8_t (*)[DMR_AMBE_BYTES])am, v == 0, b);
			if (v >= 1 && v <= 4 && n_lcs > 0) {
				const uint8_t *lc = lcs[f % n_lcs];
				ta_emb_fragment_cs(b, lc, v - 1, 1, f % n_lcs == bad ? wrong_cs(lc) : -1);
			} else if (v >= 1) {
				ta_emb_null(b, 1);
			}
			netrig_bm_dmrd(r->peer, seq++, (uint8_t)(0x80 | (v == 0 ? 0x10 : 0) | v), src, sid, b);
			t_msleep(2);
			rig_listen(r);
		}
	}
	dmr_build_terminator(src, BM_TG, 0, b);
	netrig_bm_dmrd(r->peer, seq++, 0x80 | 0x20 | 2, src, sid, b);
}

static void talker_alias(void)
{
	T_CASE("brandmeister: what a station says it is in its stream (DMR Talker Alias) is told, as its source's");
	voc_t v = voc_software(TOYV_FULL);
	if (!v) { T_CHECK_MSG(v != NULL, "no vocoder for this scenario"); return; }
	rig_t r;
	if (rig_up(&r, &NET_BM, v) != 0) {
		T_CHECK_MSG(0, "brandmeister did not connect to the fake master");
		rig_down(&r);
		voc_close(v);
		return;
	}
	told_t t;
	memset(&t, 0, sizeof t);
	uint8_t a[28], lcs[3][9];
	ta_7bit(a, 9, "N0BBB Bob");                  /* a header and one block */
	T_CHECK(!strcmp(parts_for(TA_7BIT, 9), "01"));
	ta_lc(lcs[0], a, 0, 0);
	ta_lc(lcs[1], a, 1, 0);
	lc_bytes(lcs[2], 0, 0, 0, BM_TG, 2060001u);  /* its own group voice LC, late entry */
	stream(&r, 2060001u, 0x1001u, (const uint8_t (*)[9])lcs, 3, -1, 4);
	T_WAIT((told(r.w, &t), t.aliases >= 1), 2000);
	T_EQ(t.starts, 1);
	T_EQ(t.src, 2060001u);
	T_EQ(t.aliases, 1);
	T_CHECK_MSG(!strcmp(t.all, "2060001:N0BBB Bob|"), "told: %s", t.all);

	T_CASE("brandmeister: the next stream at once, of another station that says nothing: nothing of the one before");
	stream(&r, 2060002u, 0x1002u, NULL, 0, -1, 3);
	T_WAIT((told(r.w, &t), t.stops >= 1), 3000);
	T_EQ(t.starts, 2);
	T_EQ(t.src, 2060002u);
	T_EQ(t.stops, 1);
	T_EQ(t.aliases, 1);

	T_CASE("brandmeister: a stream whose own LC names another station than its packets do: its alias is not told");
	ta_lc(lcs[1], a, 0, 0);
	ta_lc(lcs[2], a, 1, 0);
	lc_bytes(lcs[0], 0, 0, 0, BM_TG, 2069998u);
	stream(&r, 2060003u, 0x1003u, (const uint8_t (*)[9])lcs, 3, -1, 3);
	T_WAIT((told(r.w, &t), t.stops >= 2), 3000);
	T_EQ(t.starts, 3);
	T_EQ(t.aliases, 1);

	T_CASE("brandmeister: told, and then the stream's LC names another station: taken back");
	ta_lc(lcs[0], a, 0, 0);
	ta_lc(lcs[1], a, 1, 0);
	lc_bytes(lcs[2], 0, 0, 0, BM_TG, 2069997u);
	stream(&r, 2060004u, 0x1004u, (const uint8_t (*)[9])lcs, 3, -1, 3);
	T_WAIT((told(r.w, &t), t.stops >= 3), 3000);
	T_EQ(t.starts, 4);
	T_EQ(t.aliases, 3);
	T_CHECK_MSG(!strcmp(t.all, "2060001:N0BBB Bob|2060004:N0BBB Bob|2060004:|"), "told: %s", t.all);

	T_CASE("brandmeister: a part of the alias that does not check out: no alias");
	stream(&r, 2060005u, 0x1005u, (const uint8_t (*)[9])lcs, 2, 0, 4);
	T_WAIT((told(r.w, &t), t.stops >= 4), 3000);
	T_EQ(t.starts, 5);
	T_EQ(t.aliases, 3);

	T_CASE("brandmeister: the callsign and first name the RadioID file has for each stream's source, as the file is now");
	const char *dir = getenv("T_TMPDIR");
	char p1[512], p2[512];
	snprintf(p1, sizeof p1, "%s/users-1.csv", dir ? dir : ".");
	snprintf(p2, sizeof p2, "%s/users-2.csv", dir ? dir : ".");
	FILE *f = fopen(p1, "w");
	if (f) { fputs("RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY\n2060001,N0BBB,Bob,Smith,Gent,,Belgium\n", f); fclose(f); }
	f = fopen(p2, "w");
	if (f) { fputs("RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME,CITY,STATE,COUNTRY\n2060001,N0CCC,Carl,Jones,Gent,,Belgium\n"
	               "2060002,N0DDD,Dirk,,,,\n", f); fclose(f); }
	T_EQ(talker_db_load(p1), 1);
	stream(&r, 2060001u, 0x1006u, NULL, 0, -1, 1);
	T_WAIT((told(r.w, &t), t.starts >= 6), 2000);
	T_CHECK_MSG(t.starts == 6 && t.src == 2060001u && !strcmp(t.call, "N0BBB") && !strcmp(t.name, "Bob"), "%u '%s' '%s'", t.src, t.call, t.name);
	T_EQ(talker_db_load(p2), 2);                  /* loaded again while the worker runs, as the refresh does */
	stream(&r, 2060001u, 0x1007u, NULL, 0, -1, 1);
	T_WAIT((told(r.w, &t), t.starts >= 7), 2000);
	T_CHECK_MSG(t.starts == 7 && !strcmp(t.call, "N0CCC") && !strcmp(t.name, "Carl"), "'%s' '%s'", t.call, t.name);
	talker_db_free();                             /* none: the DMR id alone (the page says "DMR ID 2060001") */
	stream(&r, 2060001u, 0x1008u, NULL, 0, -1, 1);
	T_WAIT((told(r.w, &t), t.starts >= 8), 2000);
	T_CHECK_MSG(t.starts == 8 && t.src == 2060001u && !t.call[0] && !t.name[0], "%u '%s' '%s'", t.src, t.call, t.name);
	T_EQ(t.aliases, 3);
	rig_down(&r);
	voc_close(v);
}
#endif /* !T_BASELINE */

int main(void)
{
	netrig_init();
	hardware_paths();
#ifndef T_BASELINE
	software_paths();
	talker_alias();
	return t_done("test_workers");
#else
	return t_done("test_workers (BASELINE tree)");
#endif
}
