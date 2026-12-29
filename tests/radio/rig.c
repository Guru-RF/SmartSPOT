/* The audio thread's functions are static, so its source is part of this file. */
#include "audio.c"

#include "t.h"
#include "rig.h"
#include "command.h"
#include "dtmf.h"
#include "sa818.h"
#include "util.h"

#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <termios.h>
#include <unistd.h>

out_t    out;
uint64_t rig_now = 1000000;
bool     rig_cos_level;
int      rig_cos_edges, rig_buffered;
const char *rig_audio_conf = "";
bool     rig_all_links;
bool     rig_away, rig_refuses;
uint32_t rig_home[2] = { 8, 91 };
int      rig_prio[2];
uint32_t rig_svx_tg;
uint64_t rig_svx_at;
int      rig_svx_selects;
void   (*rig_heard)(const int16_t *lr, int frames);
void   (*rig_on_ptt)(bool on);
void   (*rig_on_rx)(const uint8_t *opus, int len);
bool   (*rig_remote)(void);
static _Atomic bool ptt_line;   /* the same, for the radio module's thread */
const engine_link_t *rig_links;
int      rig_n_links;
char     rig_who[ENGINE_MAX_LINKS];

/* ---- the receive path's encoder (-Wl,--wrap=opus_chan_encode): what goes into it ---- */
static audio_t *rig_audio;
int __real_opus_chan_encode(opus_chan_t *c, const int16_t *pcm, int frames, uint8_t *o, int cap);
int __wrap_opus_chan_encode(opus_chan_t *c, const int16_t *pcm, int frames, uint8_t *o, int cap);
int __wrap_opus_chan_encode(opus_chan_t *c, const int16_t *pcm, int frames, uint8_t *o, int cap)
{
	if (rig_audio && c == rig_audio->opus[0] && out.n_mic + frames <= (int)(sizeof out.mic / sizeof out.mic[0])) {
		memcpy(out.mic + out.n_mic, pcm, (size_t)frames * sizeof *pcm);
		out.n_mic += frames;
	}
	return __real_opus_chan_encode(c, pcm, frames, o, cap);
}

/* ---- time (-Wl,--wrap=mono_ms) ---- */
uint64_t __wrap_mono_ms(void);
uint64_t __wrap_mono_ms(void) { return rig_now; }

/* ---- the sound card: only what process_capture() asks it ---- */
snd_pcm_sframes_t snd_pcm_avail_update(snd_pcm_t *pcm) { (void)pcm; return rig_buffered; }

/* ---- GPIO ---- */
bool gpio_cos_read(gpio_t *g, int r) { (void)g; (void)r; return rig_cos_level; }
int  gpio_cos_drain(gpio_t *g, int r)
{
	int e = rig_cos_edges;
	(void)g; (void)r;
	rig_cos_edges = 0;
#ifdef T_BASELINE
	(void)e;
	return rig_cos_level ? 1 : 0;
#else
	return rig_cos_level ? (e > 1 ? 2 : 1) : 0;      /* as gpio.c */
#endif
}
int gpio_ptt_set(gpio_t *g, int r, bool on)
{
	(void)g; (void)r;
	bool was = out.keyed;
	if (on && !out.keyed) out.keyings++;
	out.keyed = on;
	atomic_store(&ptt_line, on);
	if (rig_on_ptt && on != was) rig_on_ptt(on);
	return 0;
}

/* ---- links: every one is connected and takes what it gets ---- */
static opus_chan_t *net_dec;
static int net_audio(int kind, const uint8_t *opus, int len)
{
	int16_t pcm[PERIOD];
	out.sent++;
	out.links |= 1 << kind;
	int n = opus_chan_decode(net_dec, opus, len, pcm, PERIOD);
	if (n > 0 && out.n_net + n <= (int)(sizeof out.net / sizeof out.net[0])) {
		memcpy(out.net + out.n_net, pcm, (size_t)n * sizeof *pcm);
		out.n_net += n;
	}
	return 0;
}
static void net_stop(void) { out.stops++; }
/* ... and what they are told to go to */
static int who_is(const void *who)
{
	for (int i = 1; i < ENGINE_MAX_LINKS; i++)
		if (who == &rig_who[i]) return i;
	return 0;
}
static void net_told(const void *who, const char *kind, const char *to)
{
	size_t l = strlen(out.told);
	char at[8] = "";
	if (who_is(who)) snprintf(at, sizeof at, " @%d", who_is(who) + 1);
	snprintf(out.told + l, sizeof out.told - l, "%s %s%s|", kind, to, at);
}
static void net_to(const void *who, const char *kind, uint32_t to) { char n[12]; snprintf(n, sizeof n, "%u", to); net_told(who, kind, n); }

#define LINK(T, t, k) \
	int  t##_start(T *l) { (void)l; return 0; } \
	void t##_stop(T *l) { (void)l; } \
	bool t##_connected(const T *l) { (void)l; return !rig_away; } \
	int  t##_send_audio(T *l, const uint8_t *o, int n) { (void)l; return rig_refuses ? -1 : net_audio(k, o, n); } \
	void t##_tx_stop(T *l) { (void)l; net_stop(); }
LINK(reflector_t, reflector, 0)
LINK(brandmeister_t, brandmeister, 1)
LINK(allstar_t, allstar, 2)
LINK(dstar_t, dstar, 3)
LINK(echolink_t, echolink, 4)
LINK(ysf_t, ysf, 5)
bool reflector_uses_cert(const reflector_t *r) { (void)r; return false; }
int  reflector_reset_cert_files(reflector_t *r) { (void)r; return 0; }
static uint32_t who_tg[ENGINE_MAX_LINKS];       /* what each of several reflectors has selected */
void reflector_select_tg(reflector_t *r, uint32_t tg)
{
	who_tg[who_is(r)] = rig_svx_tg = tg; rig_svx_at = rig_now; rig_svx_selects++;
	net_to(r, "svxlink", tg);
}
uint32_t reflector_selected_tg(const reflector_t *r);
uint32_t reflector_selected_tg(const reflector_t *r) { return who_tg[who_is(r)]; }
int  reflector_add_monitor(reflector_t *r, uint32_t tg) { net_to(r, "svxlink+", tg); return 0; }
void reflector_monitor_hold(reflector_t *r, uint32_t tg) { net_to(r, "svxlink=", tg); }
void reflector_monitor_restore(reflector_t *r) { net_told(r, "svxlink=", "all"); }
void brandmeister_select(brandmeister_t *b, uint32_t d, int p) { net_to(b, p ? "brandmeister private" : "brandmeister", d); }
void allstar_select(allstar_t *a, uint32_t n) { net_to(a, "allstar", n); }
void dstar_select(dstar_t *d, uint32_t m) { net_to(d, "dstar", m); }
char dstar_module_letter(uint32_t tg) { return tg >= 1 && tg <= 26 ? (char)('A' + tg - 1) : 'B'; }      /* as dstar.c */
const dstar_module_t dstar_modules[DSTAR_MODULE_COUNT] = {
	{'A',1},{'B',2},{'C',3},{'D',4},{'E',5},{'F',6},{'G',7},{'H',8},{'I',9},{'J',10},{'K',11},{'L',12},{'M',13},
	{'N',14},{'O',15},{'P',16},{'Q',17},{'R',18},{'S',19},{'T',20},{'U',21},{'V',22},{'W',23},{'X',24},{'Y',25},{'Z',26},
};
void echolink_select(echolink_t *e, uint32_t n) { net_to(e, "echolink", n); }
void echolink_select_call(echolink_t *e, const char *c) { net_told(e, "echolink call", c); }
void ysf_select(ysf_t *y, uint32_t t) { net_to(y, "fusion", t); }

bool ann_worker_busy(ann_worker_t *w) { return false; }
int ann_worker_submit(ann_worker_t *w, int radio, const char *text, int tag)
{
	(void)w; (void)radio; (void)tag;
	size_t l = strlen(out.said);
	snprintf(out.said + l, sizeof out.said - l, "%s|", text);
	return 0;
}

/* ---- the sound card's controls ---- */
#ifndef T_BASELINE
rig_ctl_t *rig_ctls;
int        rig_n_ctls;
bool       rig_no_card;
void     (*rig_ctl_wrote)(rig_ctl_t *k);
static rig_ctl_t *ctl_seen;

static rig_ctl_t *ctl_by(const char *name)
{
	for (int i = 0; i < rig_n_ctls; i++)
		if (!strcmp(rig_ctls[i].name, name)) return &rig_ctls[i];
	return NULL;
}
int snd_ctl_open(snd_ctl_t **c, const char *name, int mode)
{
	(void)name; (void)mode;
	if (rig_no_card) return -ENOENT;
	*c = (snd_ctl_t *)&rig_ctls;
	return 0;
}
int snd_ctl_close(snd_ctl_t *c) { (void)c; return 0; }
int snd_ctl_elem_info(snd_ctl_t *c, snd_ctl_elem_info_t *i)
{
	(void)c;
	ctl_seen = ctl_by(snd_ctl_elem_info_get_name(i));
	return ctl_seen ? 0 : -ENOENT;
}
snd_ctl_elem_type_t snd_ctl_elem_info_get_type(const snd_ctl_elem_info_t *i) { (void)i; return SND_CTL_ELEM_TYPE_INTEGER; }
unsigned int snd_ctl_elem_info_get_count(const snd_ctl_elem_info_t *i) { (void)i; return (unsigned)ctl_seen->count; }
long snd_ctl_elem_info_get_min(const snd_ctl_elem_info_t *i) { (void)i; return ctl_seen->min; }
long snd_ctl_elem_info_get_max(const snd_ctl_elem_info_t *i) { (void)i; return ctl_seen->max; }
int snd_ctl_elem_read(snd_ctl_t *c, snd_ctl_elem_value_t *v)
{
	(void)c;
	rig_ctl_t *k = ctl_by(snd_ctl_elem_value_get_name(v));
	if (!k) return -ENOENT;
	for (int i = 0; i < k->count; i++) snd_ctl_elem_value_set_integer(v, (unsigned)i, k->v[i]);
	return 0;
}
int snd_ctl_elem_write(snd_ctl_t *c, snd_ctl_elem_value_t *v)
{
	(void)c;
	rig_ctl_t *k = ctl_by(snd_ctl_elem_value_get_name(v));
	if (!k) return -ENOENT;
	k->writes++;
	if (k->stuck == 2) return -EIO;
	if (k->stuck != 1)
		for (int i = 0; i < k->count; i++) k->v[i] = snd_ctl_elem_value_get_integer(v, (unsigned)i) + (k->stuck == 3);
	if (rig_ctl_wrote) rig_ctl_wrote(k);
	return 0;
}
/* The bytes the kernel gives for a DECLARE_TLV_DB_SCALE(); what they mean is for the real alsa-lib to say. */
int snd_ctl_elem_tlv_read(snd_ctl_t *c, const snd_ctl_elem_id_t *id, unsigned int *tlv, unsigned int size)
{
	(void)c;
	rig_ctl_t *k = ctl_by(snd_ctl_elem_id_get_name(id));
	if (!k || !k->db_step || size < 4 * sizeof *tlv) return -ENXIO;
	tlv[0] = SND_CTL_TLVT_DB_SCALE;
	tlv[1] = 2 * sizeof *tlv;
	tlv[2] = (unsigned)k->db_min;
	tlv[3] = (unsigned)k->db_step;
	return 0;
}
#endif

/* ---- rig ---- */
void rig_defaults(config_t *c)
{
	/* Both are on as the program comes. Only the sub-audio tests need a data frame, sent or read, and the high-pass that
	 * the voice gets with each of the two. */
#if defined CFG_SUBAUDIO_INPUT
	rig_load(c, "[subaudio]\nenable = false\ninput = false\n");
#elif defined CFG_SUBAUDIO
	rig_load(c, "[subaudio]\nenable = false\n");
#else
	rig_load(c, "");
#endif
}

void rig_load(config_t *c, const char *extra_sections)
{
	static int files;
	char path[300];
	const char *dir = getenv("T_TMPDIR") ? getenv("T_TMPDIR") : ".";
	snprintf(path, sizeof path, "%s/rig%d.conf", dir, files++);
	FILE *f = fopen(path, "w");
	fprintf(f, "[node]\ncallsign = N0TEST\n[reflector]\nhost = reflector.example\nauth_mode = authkey\nauth_key = x\nstate_dir = %s/state/pki\n"
		   "[audio]\nannounce_mode = voice\nroger_beep = off\n%s[radio.main]\naudio_channel = left\nserial_port = /dev/null\n"
		   "freq_rx = 434.9250\nfreq_tx = 434.9250\nbandwidth = 0\ntx_delay_ms = 100\ntx_tail_ms = 100\n", dir, rig_audio_conf);
	fputs(extra_sections, f);
	fclose(f);
	memset(c, 0, sizeof *c);
	config_defaults(c);
	if (config_load(c, path) != 0) { t_log_dump(); fprintf(stderr, "rig: no configuration\n"); exit(2); }
	c->audio.tx_filter_chain = false;
}

void rig_start(rig_t *r, serial_worker_t *sw, sa818_t *dev)
{
	audio_layout_t l;
	memset(&l, 0, sizeof l);
	l.n_radios = 1;
	l.channel[0] = r->cfg.radios[0].audio_channel;
	l.gate[0] = r->cfg.radios[0].rx_gate;
	l.dtmf_enabled = r->cfg.dtmf.enabled;
#ifdef CFG_CTCSS_TONES
	l.ctcss_level_db = r->cfg.ctcss.level_db;
	l.ctcss_announce_level_db = r->cfg.ctcss.announce_level_db;
#endif
#ifdef CFG_SUBAUDIO
	l.subaudio = r->cfg.subaudio.enable;
	l.subaudio_level_db = r->cfg.subaudio.level_db;
#endif
#ifdef CFG_SUBAUDIO_INPUT
	l.subaudio_input = r->cfg.subaudio.input;
#endif
#ifndef T_BASELINE
	l.voice_gate = r->gate;
#endif
#if !defined T_BASELINE && !defined T_NO_NORM
	l.normalize = (r->norm || getenv("T_NORM")) && r->cfg.audio.normalize;
#endif
	rig_cos_level = false;
	rig_cos_edges = 0;
	r->audio = audio_new(&r->cfg.audio, &l);
	r->sw = sw;
	sa818_t *devs[CFG_MAX_RADIOS] = { dev };
	if (!r->audio) { t_log_dump(); fprintf(stderr, "rig: no audio\n"); exit(2); }
	rig_audio = r->audio;
	r->mgr = radio_mgr_new(&r->cfg, NULL, r->audio, sw, devs);
	engine_link_t link[6] = {
		{ .type = SLOT_SVXLINK, .refl = (reflector_t *)&out, .default_tg = rig_home[0], .priority = rig_prio[0], .name = "reflector.example", .label = "" },
		{ .type = SLOT_BRANDMEISTER, .bm = (brandmeister_t *)&out, .default_tg = rig_home[1], .priority = rig_prio[1], .name = "brandmeister", .label = "" },
		{ .type = SLOT_ALLSTAR, .allstar = (allstar_t *)&out, .name = "allstar", .label = "" },
		{ .type = SLOT_DSTAR, .dstar = (dstar_t *)&out, .default_tg = 2, .name = "dstar", .label = "" },
		{ .type = SLOT_ECHOLINK, .echolink = (echolink_t *)&out, .name = "echolink", .label = "" },
		{ .type = SLOT_FUSION, .ysf = (ysf_t *)&out, .default_tg = 18, .name = "fusion", .label = "" },
	};
	who_tg[0] = rig_svx_tg = rig_home[0];         /* as reflector_new() */
	for (int k = 0; rig_links && k < rig_n_links; k++)
		if (rig_links[k].type == SLOT_SVXLINK) who_tg[who_is(rig_links[k].refl)] = rig_links[k].default_tg;
	rig_svx_at = 0;
	rig_svx_selects = 0;
	int slots[10] = { -1, 0, 1, -1, -1, -1, -1, -1, -1, -1 };
	for (int k = 2; rig_all_links && k < 6; k++) slots[k + 1] = k;
	for (int k = 0; rig_links && k < 10; k++) slots[(k + 1) % 10] = k < rig_n_links ? k : -1;
	r->eng = engine_new(r->mgr, rig_links ? rig_links : link, rig_links ? rig_n_links : rig_all_links ? 6 : 2, slots, 0, 700, &r->cfg, (ann_worker_t *)&out, false);
	if (!net_dec) net_dec = opus_chan_new(RATE, 20000, 5, OPUS_APP_AUDIO);
	rig_clear();
	out.keyed = false;
}

void rig_stop(rig_t *r)
{
	engine_free(r->eng);
	radio_mgr_free(r->mgr);
	audio_free(r->audio);
	rig_audio = NULL;
}

void rig_clear(void)
{
	bool k = out.keyed;
	memset(&out, 0, sizeof out);
	out.keyed = k;
}

static void main_loop(rig_t *r)
{
	uint8_t pkt[AH_MAX_OPUS], gen = 0;
	int n, idx;
	char d;
	if (radio_on_cos_event(r->mgr, 0))
		engine_on_cos(r->eng, radio_mgr_state(r->mgr, 0)->cos_open);
	while ((n = radio_pop_rx_audio(r->mgr, 0, pkt, sizeof pkt, &gen)) >= 0) {
		if (out.coded < (int)sizeof out.gen) out.gen[out.coded] = gen;
		out.pkts = (out.pkts ^ ((uint32_t)n << 8 | gen)) * 16777619u;
		for (int i = 0; i < n; i++) out.pkts = (out.pkts ^ pkt[i]) * 16777619u;
		out.coded++;
		if (!rig_remote || !rig_remote()) engine_on_radio_rx(r->eng, pkt, n, gen);
		if (rig_on_rx) rig_on_rx(pkt, n);
	}
	while (audio_digit_pop(r->audio, &idx, &d) == 0) {
		if (out.n_digits < (int)sizeof out.digits - 1) out.digits[out.n_digits++] = d;
		if (!rig_remote || !rig_remote()) engine_on_digit(r->eng, d);
	}
	engine_tick(r->eng, rig_now);
	radio_tick(r->mgr, rig_now);
}

void rig_play_only(rig_t *r)
{
	audio_t *a = r->audio;
	build_playback(a, PERIOD);
	for (int i = 0; i < PERIOD * 2; i++) {
		int v = a->playbuf[i] < 0 ? -a->playbuf[i] : a->playbuf[i];
		if (v > out.tx_peak) out.tx_peak = v;
		if (v) out.tx_samples++;
	}
	if (rig_heard) rig_heard(a->playbuf, PERIOD);
}

void rig_period(rig_t *r, const int16_t *pcm)
{
	audio_t *a = r->audio;
	for (int i = 0; i < PERIOD; i++)
		a->capbuf[2 * i] = a->capbuf[2 * i + 1] = pcm ? pcm[i] : 0;
	process_capture(a, PERIOD);
	rig_play_only(r);
	if (out.keyed) out.keyed_ms += 20;
	rig_now += 20;
	main_loop(r);
}

void rig_play(rig_t *r, const int16_t *pcm, int n)
{
	for (int i = 0; i + PERIOD <= n; i += PERIOD) rig_period(r, pcm + i);
}

void rig_idle(rig_t *r, int ms) { for (int t = 0; t < ms; t += 20) rig_period(r, NULL); }

void rig_squelch(rig_t *r, bool open)
{
	rig_cos_level = open;
	rig_cos_edges = 1;
	main_loop(r);
}

void rig_squelch_blink(rig_t *r)
{
	rig_cos_edges = 2;
	main_loop(r);
}

void rig_over(rig_t *r, const int16_t *pcm, int n)
{
	rig_squelch(r, true);
	rig_play(r, pcm, n);
	rig_squelch(r, false);
	rig_idle(r, 1000);
}

/* ---- the radio module ---- */
static pthread_t module_thread;
static pthread_mutex_t module_lock = PTHREAD_MUTEX_INITIALIZER;
void module_group(module_t *m, char *buf, int cap)
{
	pthread_mutex_lock(&module_lock);
	snprintf(buf, (size_t)cap, "%s", m->group);
	pthread_mutex_unlock(&module_lock);
}
void module_set_group(module_t *m, const char *group)
{
	pthread_mutex_lock(&module_lock);
	snprintf(m->group, sizeof m->group, "%.60s", group);
	pthread_mutex_unlock(&module_lock);
}
void module_set_firmware(module_t *m, const char *firmware)
{
	pthread_mutex_lock(&module_lock);
	snprintf(m->firmware, sizeof m->firmware, "%s", firmware);
	pthread_mutex_unlock(&module_lock);
}
void module_heard(module_t *m, char *buf, int cap)
{
	pthread_mutex_lock(&module_lock);
	snprintf(buf, (size_t)cap, "%s", m->heard);
	m->heard[0] = '\0';
	pthread_mutex_unlock(&module_lock);
}
/* Is this channel ("0,434.9250,434.9250,...") of the band it is made for? */
static bool module_takes(int only, const char *group)
{
	double tx = 0, rx = 0;
	if (!only || sscanf(group, "%*d,%lf,%lf", &tx, &rx) != 2) return true;
	return only == 'V' ? tx < 300 && rx < 300 : tx > 300 && rx > 300;
}
static void *module_main(void *arg)
{
	module_t *m = arg;
	char line[200], ans[120];
	size_t n = 0;
	while (!m->stop) {
		struct pollfd p = { .fd = m->master, .events = POLLIN };
		char ch;
		if (poll(&p, 1, 20) <= 0) continue;
		if (read(m->master, &ch, 1) != 1) { t_msleep(5); continue; }
		if (ch != '\n' && ch != '\r') { if (n + 1 < sizeof line) line[n++] = ch; continue; }
		if (!n) continue;
		line[n] = '\0';
		n = 0;
		ans[0] = '\0';
		pthread_mutex_lock(&module_lock);
		size_t h = strlen(m->heard);
		if (h + strlen(line) + 2 < sizeof m->heard) sprintf(m->heard + h, "%s|", line);
		pthread_mutex_unlock(&module_lock);
		if (!strcmp(line, "AT+DMOCONNECT")) strcpy(ans, "+DMOCONNECT:0");
		else if (!strcmp(line, "AT+VERSION")) {
			pthread_mutex_lock(&module_lock);
			snprintf(ans, sizeof ans, "+VERSION:%s", m->firmware);
			pthread_mutex_unlock(&module_lock);
		}
		else if (!strcmp(line, "RSSI?")) {
			int v = m->rssi;                 /* as it is when it is asked */
			m->asked++;
			if (m->rssi_ms) t_msleep(m->rssi_ms);
			if (v >= 0) snprintf(ans, sizeof ans, "RSSI:%d", v);
		}
		else if (!strncmp(line, "AT+SETFILTER", 12)) strcpy(ans, "+DMOSETFILTER:0");
		else if (!strcmp(line, "AT+DMOREADGROUP")) { char g[64]; module_group(m, g, sizeof g); if (!m->deaf) snprintf(ans, sizeof ans, "+DMOREADGROUP:%s", g); }
		else if (!strncmp(line, "AT+DMOSETGROUP", 14)) {
			m->sets++;
			if (atomic_load(&ptt_line)) m->keyed_sets++;
			if (m->slow_ms) t_msleep(m->slow_ms);
			if (m->refuse > 0) { m->refuse--; strcpy(ans, "+DMOSETGROUP:1"); }
			else if (!module_takes(m->only, line + 15)) strcpy(ans, "+DMOSETGROUP:1");
			else {
				if (m->lie > 0) m->lie--; else module_set_group(m, line + 15);
				strcpy(ans, "+DMOSETGROUP:0");
			}
		}
		if (ans[0]) {
			strcat(ans, "\r\n");
			if (write(m->master, ans, strlen(ans)) < 0) return NULL;
		}
	}
	return NULL;
}

int module_start(module_t *m, const char *group)
{
	memset(m, 0, sizeof *m);
	snprintf(m->group, sizeof m->group, "%s", group);
	strcpy(m->firmware, "SA818_V5.0");
	m->master = posix_openpt(O_RDWR | O_NOCTTY);
	if (m->master < 0 || grantpt(m->master) || unlockpt(m->master) || ptsname_r(m->master, m->port, sizeof m->port)) return -1;
	struct termios t;
	tcgetattr(m->master, &t);
	cfmakeraw(&t);
	tcsetattr(m->master, TCSANOW, &t);
	return pthread_create(&module_thread, NULL, module_main, m);
}
void module_stop(module_t *m) { m->stop = 1; pthread_join(module_thread, NULL); close(m->master); }

/* ---- signals ---- */
static double rnd(void)      /* the same every time */
{
	static uint64_t s = 88172645463325252ull;
	s ^= s << 13; s ^= s >> 7; s ^= s << 17;
	return (double)(s >> 11) / 4503599627370496.0 - 1.0;
}
static double amp(double db) { return 32768.0 * pow(10.0, db / 20.0); }
static void add(int16_t *p, double v)
{
	v += *p;
	*p = (int16_t)lrint(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
}
void sig_noise(int16_t *p, int n, double db)
{
	double a = amp(db) * sqrt(3.0);
	for (int i = 0; i < n; i++) add(p + i, a * rnd());
}
void sig_fm_noise(int16_t *p, int n, double db)
{
	double a = amp(db) * sqrt(1.5), last = 0;
	for (int i = 0; i < n; i++) { double x = rnd(); add(p + i, a * (x - last)); last = x; }
}
void sig_tone(int16_t *p, int n, double hz, double db)
{
	double a = amp(db);
	for (int i = 0; i < n; i++) add(p + i, a * sin(2 * M_PI * hz * i / RATE));
}
void sig_dtmf(int16_t *p, int n, char digit, double db)
{
	static const char *const keys = "123A456B789C*0#D";
	static const double lo[4] = { 697, 770, 852, 941 }, hi[4] = { 1209, 1336, 1477, 1633 };
	int k = (int)(strchr(keys, digit) - keys);
	sig_tone(p, n, lo[k / 4], db);
	sig_tone(p, n, hi[k % 4], db);
}
void sig_ramp(int16_t *p, int n, double from, double to)
{
	for (int i = 0; i < n; i++) p[i] = (int16_t)lrint(p[i] * pow(10.0, (from + (to - from) * i / n) / 20.0));
}
void sig_gain(int16_t *p, int n, double db) { sig_ramp(p, n, db, db); }
double sig_rms_db(const int16_t *p, int n)
{
	double s = 1e-9;
	for (int i = 0; i < n; i++) s += (double)p[i] * p[i];
	return 10.0 * log10(s / (n > 0 ? n : 1) / (32768.0 * 32768.0));
}
int sig_wav(const char *name, int16_t **pcm)
{
	char path[400];
	snprintf(path, sizeof path, "%s/%s", getenv("T_SPEECH") ? getenv("T_SPEECH") : "speech", name);
	FILE *f = fopen(path, "rb");
	if (!f) { perror(path); exit(2); }
	fseek(f, 0, SEEK_END);
	long len = ftell(f);
	uint8_t *b = malloc((size_t)len);
	rewind(f);
	if (fread(b, 1, (size_t)len, f) != (size_t)len) exit(2);
	fclose(f);
	long i = 12;
	while (i + 8 <= len && memcmp(b + i, "data", 4)) i += 8 + (long)(b[i + 4] | b[i + 5] << 8 | b[i + 6] << 16);
	int n = (int)((b[i + 4] | b[i + 5] << 8 | b[i + 6] << 16) / 2);
	if (n > (len - i - 8) / 2) n = (int)((len - i - 8) / 2);
	*pcm = malloc((size_t)n * 2);
	memcpy(*pcm, b + i + 8, (size_t)n * 2);
	free(b);
	return n;
}

void rig_feed(audio_t *a, const int16_t *left, const int16_t *right, int frames)
{
	for (int i = 0; i < frames; i++) {
		a->capbuf[2 * i]     = left ? left[i] : 0;
		a->capbuf[2 * i + 1] = right ? right[i] : 0;
	}
	process_capture(a, frames);
}

int rig_dac(rig_t *r, int16_t *to, int room)
{
	int n = room < PERIOD ? room : PERIOD;
	for (int i = 0; i < n; i++) to[i] = r->audio->playbuf[2 * i];
	return n;
}

#ifdef CFG_CTCSS_TONES
void rig_tone_look(rig_t *r, int *tone, float *level_db, float *snr_db) { ctcss_det_look(r->audio->ct_det[0], tone, level_db, snr_db); }
int  rig_tx_tone(rig_t *r) { return atomic_load(&r->audio->ct_tx[0]).tone; }
#endif

void rig_capture_only(rig_t *r, const int16_t *pcm);
void rig_capture_only(rig_t *r, const int16_t *pcm)
{
	for (int i = 0; i < PERIOD; i++) r->audio->capbuf[2 * i] = r->audio->capbuf[2 * i + 1] = pcm[i];
	process_capture(r->audio, PERIOD);
}
