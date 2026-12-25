/* netrig.c — fake network peers and a test rig for the three digital-voice
 * backends (see netrig.h). Loopback UDP only. */
#include "netrig.h"

#include "t.h"
#include "toy_codec.h"

#include "vocoder/ambe_fec.h"

#include "bm/brandmeister.h"
#include "bm/dmr.h"
#include "dstar/dstar.h"
#include "dstar/dstar_frame.h"
#include "ysf/ysf.h"
#include "ysf/ysf_frame.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

config_t netrig_cfg;

void netrig_init(void)
{
	config_defaults(&netrig_cfg);
}

static void toy_peer_frame(int codec, int period, uint8_t frame[9])
{
	toy_make_frame(codec, period, 16, TOY_TAG_PEER, frame);
}

void (*netrig_frame)(int codec, int period, uint8_t frame[9]) = toy_peer_frame;

/* ==== a fake network peer ================================================== */

#define MAX_FRAMES 4096
struct peer {
	int fd, port;
	pthread_t th;
	_Atomic int stop;
	pthread_mutex_t lock;
	struct sockaddr_in client;
	int have_client;
	void (*on)(struct peer *, const uint8_t *, int);
	/* what the backend under test sent us */
	int n_login, n_ready, n_hdr, n_term, n_voice_pkts, n_undecodable;
	uint8_t frames[MAX_FRAMES][9];
	int n_frames;
};

static void peer_send(peer_t *p, const void *buf, size_t n)
{
	pthread_mutex_lock(&p->lock);
	if (p->have_client &&
	    sendto(p->fd, buf, n, 0, (struct sockaddr *)&p->client, sizeof p->client) < 0) {
		/* the client is gone; the test will notice */
	}
	pthread_mutex_unlock(&p->lock);
}

static void peer_add_frame(peer_t *p, const uint8_t f[9])
{
	if (p->n_frames < MAX_FRAMES)
		memcpy(p->frames[p->n_frames++], f, 9);
}

static void *peer_run(void *arg)
{
	peer_t *p = arg;
	while (!atomic_load(&p->stop)) {
		struct pollfd pf = { .fd = p->fd, .events = POLLIN };
		if (poll(&pf, 1, 10) <= 0)
			continue;
		uint8_t buf[1024];
		struct sockaddr_in from;
		socklen_t fl = sizeof from;
		ssize_t n = recvfrom(p->fd, buf, sizeof buf, 0, (struct sockaddr *)&from, &fl);
		if (n <= 0)
			continue;
		pthread_mutex_lock(&p->lock);
		p->client = from;
		p->have_client = 1;
		pthread_mutex_unlock(&p->lock);
		p->on(p, buf, (int)n);
	}
	return NULL;
}

static peer_t *peer_new(void (*on)(peer_t *, const uint8_t *, int))
{
	peer_t *p = calloc(1, sizeof *p);
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	socklen_t al = sizeof a;
	p->on = on;
	pthread_mutex_init(&p->lock, NULL);
	p->fd = socket(AF_INET, SOCK_DGRAM, 0);
	if (p->fd < 0 || bind(p->fd, (struct sockaddr *)&a, sizeof a) != 0 ||
	    getsockname(p->fd, (struct sockaddr *)&a, &al) != 0) {
		fprintf(stderr, "test_workers: cannot open a loopback UDP socket\n");
		exit(2);
	}
	p->port = ntohs(a.sin_port);
	pthread_create(&p->th, NULL, peer_run, p);
	return p;
}

static void peer_free(peer_t *p)
{
	atomic_store(&p->stop, 1);
	pthread_join(p->th, NULL);
	close(p->fd);
	pthread_mutex_destroy(&p->lock);
	free(p);
}

/* Snapshot of the counters (the peer thread keeps running). */
seen_t peer_seen(peer_t *p)
{
	seen_t s;
	pthread_mutex_lock(&p->lock);
	s = (seen_t){ p->n_hdr, p->n_term, p->n_voice_pkts, p->n_frames, p->n_undecodable, p->n_ready };
	pthread_mutex_unlock(&p->lock);
	return s;
}

int peer_frames(peer_t *p, uint8_t (*out)[9], int cap)
{
	pthread_mutex_lock(&p->lock);
	int n = p->n_frames;
	for (int i = 0; i < n && i < cap; i++)
		memcpy(out[i], p->frames[i], 9);
	pthread_mutex_unlock(&p->lock);
	return n;
}

/* ---- BrandMeister master (Homebrew protocol) ------------------------------ */

static void bm_on(peer_t *p, const uint8_t *b, int n)
{
	if (n >= 8 && !memcmp(b, "RPTL", 4)) {
		static const uint8_t r[10] = { 'R','P','T','A','C','K', 0x12, 0x34, 0x56, 0x78 };
		peer_send(p, r, sizeof r);
		pthread_mutex_lock(&p->lock); p->n_login++; pthread_mutex_unlock(&p->lock);
	} else if (n >= 4 && (!memcmp(b, "RPTK", 4) || !memcmp(b, "RPTC", 4))) {
		peer_send(p, "RPTACK", 6);
		if (b[3] == 'C') { pthread_mutex_lock(&p->lock); p->n_ready++; pthread_mutex_unlock(&p->lock); }
	} else if (n >= 11 && !memcmp(b, "RPTPING", 7)) {
		uint8_t r[11] = { 'M','S','T','P','O','N','G' };
		memcpy(r + 7, b + 7, 4);
		peer_send(p, r, sizeof r);
	} else if (n >= 53 && !memcmp(b, "DMRD", 4)) {
		pthread_mutex_lock(&p->lock);
		if (b[15] & 0x20) {                             /* data sync: header / terminator */
			if ((b[15] & 0x0F) == 1) p->n_hdr++;
			else if ((b[15] & 0x0F) == 2) p->n_term++;
		} else {
			uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
			dmr_extract_ambe(b + 20, am);
			for (int k = 0; k < DMR_AMBE_PER_BURST; k++) peer_add_frame(p, am[k]);
			p->n_voice_pkts++;
		}
		pthread_mutex_unlock(&p->lock);
	}
}

void netrig_bm_dmrd(peer_t *p, uint8_t seq, uint8_t flags, uint32_t src, uint32_t sid, const uint8_t burst[33])
{
	const uint32_t dst = BM_TG;
	uint8_t pkt[55];
	memset(pkt, 0, sizeof pkt);
	memcpy(pkt, "DMRD", 4);
	pkt[4] = seq;
	pkt[5] = (uint8_t)(src >> 16); pkt[6] = (uint8_t)(src >> 8); pkt[7] = (uint8_t)src;
	pkt[8] = (uint8_t)(dst >> 16); pkt[9] = (uint8_t)(dst >> 8); pkt[10] = (uint8_t)dst;
	pkt[15] = flags;
	pkt[16] = (uint8_t)(sid >> 24); pkt[17] = (uint8_t)(sid >> 16);
	pkt[18] = (uint8_t)(sid >> 8);  pkt[19] = (uint8_t)sid;
	memcpy(pkt + 20, burst, 33);
	peer_send(p, pkt, sizeof pkt);
}
static void bm_dmrd(peer_t *p, uint8_t seq, uint8_t flags, uint32_t sid, const uint8_t burst[33])
{
	netrig_bm_dmrd(p, seq, flags, 2060001u, sid, burst);
}

/* ---- D-STAR reflector (DCS) ----------------------------------------------- */

static void dcs_on(peer_t *p, const uint8_t *b, int n)
{
	if (n == 519) {                                         /* link request */
		uint8_t r[14];
		memcpy(r, b, 10);
		memcpy(r + 10, "ACK", 3);
		r[13] = 0;
		peer_send(p, r, sizeof r);
		pthread_mutex_lock(&p->lock); p->n_login++; p->n_ready++; pthread_mutex_unlock(&p->lock);
	} else if (n == 17) {                                   /* keepalive: answer in kind */
		peer_send(p, b, 17);
	} else if (n >= 100 && !memcmp(b, "0001", 4)) {
		pthread_mutex_lock(&p->lock);
		if (b[45] & 0x40) {
			p->n_term++;
		} else {
			peer_add_frame(p, b + 46);
			p->n_voice_pkts++;
		}
		pthread_mutex_unlock(&p->lock);
	}
}

static void dcs_dv(peer_t *p, uint16_t sid, int seq, int last, const uint8_t ambe[9])
{
	uint8_t pkt[100];
	memset(pkt, 0, sizeof pkt);
	memcpy(pkt, "0001", 4);
	memcpy(pkt + 7,  "DCS999 B", 8);
	memcpy(pkt + 15, "DCS999 G", 8);
	memcpy(pkt + 23, "CQCQCQ  ", 8);
	memcpy(pkt + 31, "PE3R    ", 8);
	memcpy(pkt + 39, "TEST", 4);
	pkt[43] = (uint8_t)(sid & 0xFF);
	pkt[44] = (uint8_t)(sid >> 8);
	pkt[45] = (uint8_t)((seq % 21) | (last ? 0x40 : 0));
	memcpy(pkt + 46, ambe, 9);
	pkt[55] = 0x55; pkt[56] = 0x55; pkt[57] = 0x55;
	pkt[61] = 0x01; pkt[63] = 0x21;
	peer_send(p, pkt, sizeof pkt);
}

/* ---- YSF reflector -------------------------------------------------------- */

static void ysf_on(peer_t *p, const uint8_t *b, int n)
{
	if (n >= 14 && !memcmp(b, "YSFP", 4)) {
		peer_send(p, "YSFPREFLECTOR ", 14);
		pthread_mutex_lock(&p->lock); p->n_login++; pthread_mutex_unlock(&p->lock);
	} else if (n >= 4 && !memcmp(b, "YSFO", 4)) {
		/* The backend announces its room right after linking, and that
		 * announcement restarts its receive state — so only from here on is
		 * it "settled" (a talker arriving earlier is reported twice; that is
		 * how the backend has always behaved and not what is tested here). */
		pthread_mutex_lock(&p->lock); p->n_ready++; pthread_mutex_unlock(&p->lock);
	} else if (n >= 155 && !memcmp(b, "YSFD", 4)) {
		ysf_fich_t f;
		pthread_mutex_lock(&p->lock);
		if (ysf_fich_decode(b + 35, &f) != 0) {
			p->n_undecodable++;
		} else if (f.fi == YSF_FI_HEADER) {
			p->n_hdr++;
		} else if (f.fi == YSF_FI_TERMINATOR) {
			p->n_term++;
		} else {
			uint8_t am[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
			if (ysf_extract_dmr_ambe(b + 35, am) == YSF_VD2_AMBE_FRAMES) {
				for (int k = 0; k < YSF_VD2_AMBE_FRAMES; k++) peer_add_frame(p, am[k]);
				p->n_voice_pkts++;
			} else {
				p->n_undecodable++;
			}
		}
		pthread_mutex_unlock(&p->lock);
	}
}

static void ysf_ysfd(peer_t *p, const uint8_t c4fm[120], int count, int last)
{
	uint8_t pkt[155];
	memset(pkt, 0, sizeof pkt);
	memcpy(pkt, "YSFD", 4);
	memcpy(pkt + 4,  "REFLECTOR ", 10);
	memcpy(pkt + 14, "PE3R      ", 10);
	memcpy(pkt + 24, "ALL       ", 10);
	pkt[34] = (uint8_t)((last ? 1 : 0) | ((count & 0x7F) << 1));
	memcpy(pkt + 35, c4fm, 120);
	peer_send(p, pkt, sizeof pkt);
}

/* ==== the three backends behind one face =================================== */


/* -- BrandMeister -- */
static void *bm_start(voc_t v, int port)
{
	brandmeister_config_t c = netrig_cfg.brandmeister;
	c.enabled = true;
	snprintf(c.callsign, sizeof c.callsign, "T3ST");
	snprintf(c.master_host, sizeof c.master_host, "127.0.0.1");
	snprintf(c.passphrase, sizeof c.passphrase, "not-a-real-passphrase");
	c.master_port = port;
	c.radio_id = 2069999u;
	c.node_id = 206999901u;
	c.default_tg = BM_TG;
	c.slot = 2;
	c.color_code = 1;
	c.user_db[0] = '\0';
	brandmeister_t *bm = brandmeister_new(&c, &netrig_cfg.audio, 433000000u, v);
	if (!bm || brandmeister_start(bm) != 0) return NULL;
	return bm;
}
static void bm_stop(void *w) { brandmeister_stop(w); brandmeister_free(w); }
static bool bm_conn(void *w) { return brandmeister_connected(w); }
static int  bm_send(void *w, const uint8_t *o, int n) { return brandmeister_send_audio(w, o, n); }
static void bm_txstop(void *w) { brandmeister_tx_stop(w); }
static int  bm_pop(void *w, uint8_t *o, int cap) { return brandmeister_rx_audio_pop(w, o, cap); }
static void bm_events(void *w, int *starts, int *stops)
{
	bm_event_t e;
	while (brandmeister_get_event(w, &e) == 0) {
		if (e.type == BM_TALKER_START) (*starts)++;
		if (e.type == BM_TALKER_STOP) (*stops)++;
	}
}
static void bm_inject(peer_t *p, int period, int n_frames, void (*between)(void *), void *arg)
{
	uint8_t burst[33], seq = 0;
	const uint32_t sid = 0xA1B2C3D4u;
	dmr_build_lc_header(2060001u, BM_TG, 0, burst);
	bm_dmrd(p, seq++, 0x80 | 0x20 | 1, sid, burst);
	for (int i = 0; i * 3 < n_frames; i++) {
		uint8_t am[DMR_AMBE_PER_BURST][DMR_AMBE_BYTES];
		for (int k = 0; k < 3; k++) netrig_frame(C_A2, period, am[k]);
		dmr_build_voice((const uint8_t (*)[DMR_AMBE_BYTES])am, i % 6 == 0, burst);
		bm_dmrd(p, seq++, (uint8_t)(0x80 | (i % 6 == 0 ? 0x10 : 0) | (i % 6)), sid, burst);
		t_msleep(2);
		if (between) between(arg);
	}
	dmr_build_terminator(2060001u, BM_TG, 0, burst);
	bm_dmrd(p, seq++, 0x80 | 0x20 | 2, sid, burst);
}

/* -- D-STAR -- */
static void *ds_start(voc_t v, int port)
{
	dstar_config_t c = netrig_cfg.dstar[0];
	c.enabled = true;
	snprintf(c.host, sizeof c.host, "127.0.0.1");
	c.port = port;
	snprintf(c.reflector, sizeof c.reflector, "DCS999");
	c.module = 'B';
	c.default_tg = 2;
	snprintf(c.callsign, sizeof c.callsign, "T3ST");
	dstar_t *ds = dstar_new(&c, &netrig_cfg.audio, v);
	if (!ds || dstar_start(ds) != 0) return NULL;
	return ds;
}
static void ds_stop(void *w) { dstar_stop(w); dstar_free(w); }
static bool ds_conn(void *w) { return dstar_connected(w); }
static int  ds_send(void *w, const uint8_t *o, int n) { return dstar_send_audio(w, o, n); }
static void ds_txstop(void *w) { dstar_tx_stop(w); }
static int  ds_pop(void *w, uint8_t *o, int cap) { return dstar_rx_audio_pop(w, o, cap); }
static void ds_events(void *w, int *starts, int *stops)
{
	dstar_event_t e;
	while (dstar_get_event(w, &e) == 0) {
		if (e.type == DS_TALKER_START) (*starts)++;
		if (e.type == DS_TALKER_STOP) (*stops)++;
	}
}
static void ds_inject(peer_t *p, int period, int n_frames, void (*between)(void *), void *arg)
{
	uint8_t fr[9];
	netrig_frame(C_DS, period, fr);
	for (int i = 0; i < n_frames; i++) {
		dcs_dv(p, 0x4321, i, 0, fr);
		t_msleep(2);
		if (between) between(arg);
	}
	dcs_dv(p, 0x4321, n_frames, 1, DSTAR_NULL_AMBE);
}

/* -- YSF / Fusion -- */
static void *ys_start(voc_t v, int port)
{
	ysf_config_t c = netrig_cfg.ysf[0];
	c.enabled = true;
	snprintf(c.host, sizeof c.host, "127.0.0.1");
	c.port = port;
	snprintf(c.callsign, sizeof c.callsign, "T3ST");
	c.default_tg = 18;
	ysf_t *y = ysf_new(&c, &netrig_cfg.audio, v);
	if (!y || ysf_start(y) != 0) return NULL;
	return y;
}
static void ys_stop(void *w) { ysf_stop(w); ysf_free(w); }
static bool ys_conn(void *w) { return ysf_connected(w); }
static int  ys_send(void *w, const uint8_t *o, int n) { return ysf_send_audio(w, o, n); }
static void ys_txstop(void *w) { ysf_tx_stop(w); }
static int  ys_pop(void *w, uint8_t *o, int cap) { return ysf_rx_audio_pop(w, o, cap); }
static void ys_events(void *w, int *starts, int *stops)
{
	ysf_event_t e;
	while (ysf_get_event(w, &e) == 0) {
		if (e.type == YSF_TALKER_START) (*starts)++;
		if (e.type == YSF_TALKER_STOP) (*stops)++;
	}
}
static void ys_inject(peer_t *p, int period, int n_frames, void (*between)(void *), void *arg)
{
	uint8_t c4fm[120];
	int count = 0, fn = 0;
	ysf_build_header(c4fm, 18, "PE3R", "ALL");
	ysf_ysfd(p, c4fm, count++, 0);
	for (int i = 0; i * YSF_VD2_AMBE_FRAMES < n_frames; i++) {
		uint8_t am[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
		for (int k = 0; k < YSF_VD2_AMBE_FRAMES; k++)
			netrig_frame(C_A2, period, am[k]);
		ysf_build_vd2(c4fm, fn, YSF_VD2_FT, 18, am, "PE3R", "ALL");
		ysf_ysfd(p, c4fm, count++, 0);
		fn = fn + 1 > YSF_VD2_FT ? 0 : fn + 1;
		t_msleep(2);
		if (between) between(arg);
	}
	ysf_build_terminator(c4fm, fn, YSF_VD2_FT, 18, "PE3R", "ALL");
	ysf_ysfd(p, c4fm, count++, 1);
}

const net_t NET_BM = { "brandmeister", C_A2, 3, 1, bm_on, bm_start, bm_stop, bm_conn,
			      bm_send, bm_txstop, bm_pop, bm_events, bm_inject };
const net_t NET_DS = { "dstar", C_DS, 1, 0, dcs_on, ds_start, ds_stop, ds_conn,
			      ds_send, ds_txstop, ds_pop, ds_events, ds_inject };
const net_t NET_YS = { "ysf", C_A2, 5, 1, ysf_on, ys_start, ys_stop, ys_conn,
			      ys_send, ys_txstop, ys_pop, ys_events, ys_inject };

/* ==== a backend under test, with its peer and audio ends =================== */


static opus_chan_t *opus_new(void)
{
	return opus_chan_new(netrig_cfg.audio.sample_rate, netrig_cfg.audio.opus_bitrate,
			     netrig_cfg.audio.opus_complexity, (int)netrig_cfg.audio.opus_application);
}

int rig_up(rig_t *r, const net_t *net, voc_t v)
{
	memset(r, 0, sizeof *r);
	r->net = net;
	r->peer = peer_new(net->peer_on);
	r->mic = opus_new();
	r->spk = opus_new();
	r->w = net->start(v, r->peer->port);
	if (!r->w)
		return -1;
	T_WAIT(net->connected(r->w) && peer_seen(r->peer).ready > 0, 4000);
	return net->connected(r->w) && peer_seen(r->peer).ready > 0 ? 0 : -1;
}

void rig_down(rig_t *r)
{
	if (r->w) r->net->stop(r->w);
	if (r->peer) peer_free(r->peer);
	if (r->mic) opus_chan_free(r->mic);
	if (r->spk) opus_chan_free(r->spk);
}

/* Collect whatever audio the backend has decoded for the radio. */
void rig_listen(void *arg)
{
	rig_t *r = arg;
	uint8_t op[600];
	int n;
	while ((n = r->net->rx_pop(r->w, op, sizeof op)) > 0) {
		int16_t pcm[1920];
		int ns = opus_chan_decode(r->spk, op, n, pcm, 1920);
		if (ns > 0 && r->n_heard + ns <= (int)(sizeof r->heard / sizeof r->heard[0])) {
			memcpy(r->heard + r->n_heard, pcm, (size_t)ns * sizeof pcm[0]);
			r->n_heard += ns;
		}
	}
}

/* Hand the backend `n` 20 ms frames of a 200 Hz tone, as the engine would.
 * Returns how many it accepted. With `insist`, a full queue is retried. */
int rig_talk(rig_t *r, int n, int insist)
{
	int accepted = 0;
	for (int i = 0; i < n; i++) {
		int16_t pcm[320];
		uint8_t op[600];
		toy_tone(pcm, 320, 80, 8000, &r->ph);      /* 80 samples at 16 kHz = 40 at 8 kHz */
		int len = opus_chan_encode(r->mic, pcm, 320, op, sizeof op);
		if (len <= 0)
			continue;
		int rc = r->net->send(r->w, op, len);
		for (int t = 0; insist && rc != 0 && t < 300; t++) {
			t_msleep(1);
			rc = r->net->send(r->w, op, len);
		}
		if (rc == 0)
			accepted++;
		t_msleep(2);
	}
	return accepted;
}

/* Count what the peer received: frames that are valid for the codec, frames
 * that are not, voiced frames at the talked pitch, and the makers' tags. */
tally_t tally(rig_t *r, int from, int to)
{
	tally_t t = { 0 };
	pthread_mutex_lock(&r->peer->lock);
	for (int i = from; i < to && i < r->peer->n_frames; i++) {
		const uint8_t *f = r->peer->frames[i];
		int tag = 0;
		if (ambe_fec_errors(r->net->codec, f) != 0) { t.invalid++; continue; }
		t.valid++;
		int lag = toy_frame_lag(r->net->codec, f, &tag);
		if (lag >= 38 && lag <= 42) t.pitched++;
		if (tag == TOY_TAG_PLUGIN) t.tag_plugin++;
		if (tag == TOY_TAG_STICK) t.tag_stick++;
		if (!memcmp(f, AMBE2_SILENCE, 9)) t.silence_const++;
	}
	pthread_mutex_unlock(&r->peer->lock);
	return t;
}

