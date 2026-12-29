#include "config.h"
#include "log.h"
#include "sa818.h"   /* CTCSS index parsing */

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

reflector_config_t *config_reflector(config_t *cfg, int idx)
{
    return (idx >= 0 && idx < CFG_MAX_REFLECTORS) ? &cfg->reflector[idx] : NULL;
}
dstar_config_t *config_dstar(config_t *cfg, int idx)
{
    return (idx >= 0 && idx < CFG_MAX_DSTAR) ? &cfg->dstar[idx] : NULL;
}
ysf_config_t *config_ysf(config_t *cfg, int idx)
{
    return (idx >= 0 && idx < CFG_MAX_YSF) ? &cfg->ysf[idx] : NULL;
}

/* base -> 0, base1 -> 0, base2 -> 1, .. base10 -> 9; -1 if `section` isn't `base`
 * optionally followed by an integer >= 1. */
int config_section_index(const char *section, const char *base)
{
    size_t bl = strlen(base);
    if (strncmp(section, base, bl) != 0) return -1;
    const char *n = section + bl;
    if (*n == '\0') return 0;
    for (const char *p = n; *p; p++) if (!isdigit((unsigned char)*p)) return -1;
    int v = atoi(n);
    return (v >= 1) ? v - 1 : -1;
}

/* Common reflector defaults (no domain/host => the block is "unconfigured").
 * The primary [reflector] additionally gets be.svx.link + the PKI state_dir. */
static void reflector_defaults(reflector_config_t *r)
{
    memset(r, 0, sizeof *r);
    r->port             = 5300;
    r->auth_mode        = AUTH_CERT;
    r->proto_major      = 3;
    r->proto_minor      = 0;
    r->tcp_heartbeat_ms = 5000;
    r->udp_heartbeat_ms = 10000;
    r->reconnect_max_ms = 30000;
}

void config_defaults(config_t *cfg)
{
    memset(cfg, 0, sizeof *cfg);

    /* [reflector] (primary) + [reflector2..10] (extras: disabled until configured) */
    for (int i = 0; i < CFG_MAX_REFLECTORS; i++) reflector_defaults(&cfg->reflector[i]);
    snprintf(cfg->reflector[0].domain, sizeof cfg->reflector[0].domain, "be.svx.link");
    snprintf(cfg->reflector[0].state_dir, sizeof cfg->reflector[0].state_dir,
             "/var/lib/smartspotd/pki");

    /* default DTMF slots: 1=svxlink 2=brandmeister 3=allstar 4=svxlink2.
     * D-STAR is opt-in: set "[slots] 4 = dstar" (or any digit) in the conf. */
    cfg->slots[1] = (slot_def_t){ .type = SLOT_SVXLINK };
    cfg->slots[2] = (slot_def_t){ .type = SLOT_BRANDMEISTER };
    cfg->slots[3] = (slot_def_t){ .type = SLOT_ALLSTAR };
    cfg->slots[4] = (slot_def_t){ .type = SLOT_SVXLINK, .refl_index = 1 };

    /* [node] */
    snprintf(cfg->node.callsign, sizeof cfg->node.callsign, "N0CALL");
    cfg->node.sysop[0]    = '\0';
    cfg->node.location[0] = '\0';
    cfg->node.latitude[0] = '\0';
    cfg->node.longitude[0]= '\0';
    cfg->node.locator[0]  = '\0';
    cfg->node.cert_email[0] = '\0';
    cfg->node.announce_remote_call = false;
    cfg->node.default_slot         = -1;     /* default_call unset -> boot on link 0 */
    cfg->node.linger_sec           = 10;     /* hold a followed/selected TG 10 s before revert */

    /* [audio] — retuned to the SvxReflector 16 kHz codec. */
    snprintf(cfg->audio.alsa_device, sizeof cfg->audio.alsa_device, "plughw:0");
    cfg->audio.sample_rate     = 16000;
    cfg->audio.period_frames   = 320;     /* 20 ms @ 16k */
    cfg->audio.buffer_periods  = 4;
    cfg->audio.opus_bitrate    = 20000;
    cfg->audio.opus_application = OPUS_APP_AUDIO;
    cfg->audio.opus_complexity = 5;
    cfg->audio.headphone_pct   = -1;      /* -1 = auto: 77% narrow / 81% wide */
    cfg->audio.capture_pct     = 19;
    cfg->audio.emphasis_domain = EMPH_CHIP;    /* a word only: config_module_filter() decides */
    cfg->audio.announce_mode   = ANNOUNCE_VOICE; /* spoken announcements by default */
    cfg->audio.tts_cmd[0]      = '\0';           /* empty => built-in pico2wave */
    cfg->audio.announce_lead_ms = 600;           /* lead silence before announce speech */
    cfg->audio.roger_beep        = true;         /* courtesy beep after a real (>=3 s) over */
    cfg->audio.roger_beep_min_ms = 3000;
    cfg->audio.auto_duck         = true;         /* hold non-speech network audio quiet     */
    cfg->audio.auto_duck_pct     = 5;            /* ...at 5 % (suppresses dead openings)     */
    cfg->audio.output_delay_ms   = 100;          /* look-ahead buffer for the end-trim       */
    cfg->audio.trim_end_ms       = 50;           /* squelch-tail trim (analog links only)    */
    cfg->audio.announce_min_ms   = 3000;         /* ID a followed TG only after a >=3 s over */
    cfg->audio.announce_mix_pct  = 50;           /* ...mixed at 50 % under the live feed     */
    cfg->audio.tx_filter_chain = false;        /* software LADSPA chain off by default */
    cfg->audio.loopback        = false;
    cfg->audio.voice_gate      = true;
    cfg->audio.normalize       = true;         /* these three as in TailChaser */
    cfg->audio.normalize_target_db   = -20.0f;
    cfg->audio.normalize_max_gain_db = 30.0f;
    cfg->audio.tx_normalize    = true;         /* [tx]: these three as in TailChaser too */
    cfg->audio.tx_normalize_max_gain_db = 15.0f;
    cfg->audio.tx_limit_db     = 0.0f;         /* no ceiling */
    cfg->audio.ti_input        = -1;           /* leave what the codec's own set-up gave it */
    cfg->audio.ti_lo_gain      = TI_LO_GAIN_0DB;   /* the transmit level: 0 dB               */
    cfg->audio.ti_output       = TI_OUTPUT_STEP;   /* -1.0 dB, and there it stays            */
    cfg->audio.ti_output_max   = 104;          /* read, and used by nothing                 */
    cfg->audio.output_test     = true;         /* left out: on, and the pages keep it to the unit's own network */
    cfg->audio.output_test_set = false;

    /* [gpio] */
    snprintf(cfg->gpio.chip, sizeof cfg->gpio.chip, "auto");
    cfg->gpio.detect_uhf     = 5;
    cfg->gpio.detect_vhf     = 22;
    cfg->gpio.detect_vhf_old = 7;
    cfg->gpio.detect_board_a = 13;
    cfg->gpio.detect_board_b = 6;
    cfg->gpio.detect_hipower = 27;

    cfg->n_radios = 0;

    /* [ctcss]: in software, with a map that has nothing in it yet */
    cfg->ctcss.software        = true;
    cfg->ctcss.map             = true;
    cfg->ctcss.announce        = true;
    cfg->ctcss.announce_follow = false;
    cfg->ctcss.announce_tone   = CTCSS_TONE_RADIO;
    cfg->ctcss.level_db        = -16.0f;
    cfg->ctcss.announce_level_db = -24.0f;
    /* [subaudio]: send a data frame under the voice by default */
    cfg->subaudio.enable       = true;
    cfg->subaudio.level_db     = -30.0f;
    cfg->subaudio.input        = true;      /* and listen for a station's own */

    /* [dtmf] */
    cfg->dtmf.enabled        = true;
    cfg->dtmf.tone_length_ms = 200;
    cfg->dtmf.inter_digit_ms = 1500;
    cfg->dtmf.flush_on_noncmd= false;
    cfg->dtmf.command_guard_ms = 500;
    cfg->dtmf.n_codes        = 0;

    /* [control] */
    snprintf(cfg->control.socket_path, sizeof cfg->control.socket_path,
             "/run/smartspotd/ctl.sock");
    snprintf(cfg->control.tcp_compat, sizeof cfg->control.tcp_compat,
             "127.0.0.1:10000");
    snprintf(cfg->control.state_file, sizeof cfg->control.state_file,
             "/run/smartspotd-state.json");
    snprintf(cfg->control.helper_path, sizeof cfg->control.helper_path,
             "/usr/local/sbin/smartspot-actl");
    cfg->control.enabled = false;
    snprintf(cfg->control.bind, sizeof cfg->control.bind, "127.0.0.1:9999");
    cfg->control.token[0] = '\0';
    cfg->control.web_root[0] = '\0';
    snprintf(cfg->control.username, sizeof cfg->control.username, "hotspot");
    snprintf(cfg->control.password, sizeof cfg->control.password, "hotspot");

    /* [brandmeister] — off until configured + an AMBE stick is present */
    cfg->brandmeister.enabled        = false;
    cfg->brandmeister.master_port    = 62031;
    cfg->brandmeister.power          = 1;
    cfg->brandmeister.color_code     = 1;
    cfg->brandmeister.height         = 0;
    cfg->brandmeister.slots          = 4;       /* simplex */
    cfg->brandmeister.slot           = 2;       /* TS2 toward BM */
    cfg->brandmeister.priv           = false;
    cfg->brandmeister.ambe_baud      = 460800;  /* DVstick 30 */
    snprintf(cfg->brandmeister.ambe_device, sizeof cfg->brandmeister.ambe_device, "auto");
    cfg->brandmeister.tx_level       = 100;     /* TX gain %, 100 = unity */
    cfg->brandmeister.denoise        = true;
    cfg->brandmeister.denoise_db     = -12;
    /* user_db stays "" by default (opt-in: no surprise 16 MB fetch for installs that
     * never set it). url + refresh are sensible defaults applied ONCE user_db is set. */
    snprintf(cfg->brandmeister.user_db_url, sizeof cfg->brandmeister.user_db_url,
             "%s", "https://radioid.net/static/user.csv");
    cfg->brandmeister.user_db_refresh_days = 7;
    snprintf(cfg->brandmeister.software_id, sizeof cfg->brandmeister.software_id, "20210101");
    snprintf(cfg->brandmeister.package_id, sizeof cfg->brandmeister.package_id, "MMDVM_MMDVM_HS_Hat");

    /* [allstar] — off until configured; public ASL registration by default */
    cfg->allstar.enabled       = false;
    cfg->allstar.register_port = 4569;
    cfg->allstar.bind_port     = 4569;
    snprintf(cfg->allstar.register_host, sizeof cfg->allstar.register_host,
             "register.allstarlink.org");

    /* [dstar] (DCS/XLX) — disabled by default; shares the BrandMeister AMBE stick.
     * [dstar2..10] inherit the same defaults, off + no host until configured. */
    cfg->dstar[0].enabled      = false;
    cfg->dstar[0].port         = 30051;
    cfg->dstar[0].module       = 'B';
    cfg->dstar[0].local_module = 'B';
    cfg->dstar[0].default_tg   = 2;             /* module B */
    cfg->dstar[0].ambe_baud    = 460800;
    cfg->dstar[0].tx_level     = 100;           /* % of unity: what the Links page gives a new link */
    snprintf(cfg->dstar[0].host, sizeof cfg->dstar[0].host, "dcs011.xreflector.net");
    snprintf(cfg->dstar[0].reflector, sizeof cfg->dstar[0].reflector, "DCS011");
    snprintf(cfg->dstar[0].my_suffix, sizeof cfg->dstar[0].my_suffix, "RFGU");
    snprintf(cfg->dstar[0].ambe_device, sizeof cfg->dstar[0].ambe_device, "auto");
    for (int i = 1; i < CFG_MAX_DSTAR; i++) {
        cfg->dstar[i] = cfg->dstar[0];
        cfg->dstar[i].enabled = false;
        cfg->dstar[i].host[0] = '\0';
    }

    /* [echolink] — off until configured; public EchoLink directory by default */
    cfg->echolink.enabled        = false;
    cfg->echolink.directory_port = 5200;
    cfg->echolink.bind_port      = 5198;     /* audio; control = bind_port+1 (5199) */
    cfg->echolink.allow_inbound  = true;
    snprintf(cfg->echolink.directory_host, sizeof cfg->echolink.directory_host,
             "servers.echolink.org");
    snprintf(cfg->echolink.name, sizeof cfg->echolink.name, "SmartSPOT");

    /* [fusion] (YSF) — off until configured; shares the AMBE stick.
     * [fusion2..10] inherit the same defaults, off + no host until configured. */
    cfg->ysf[0].enabled    = false;
    cfg->ysf[0].port       = 42000;
    cfg->ysf[0].default_tg = YSF_ROOM_NONE;   /* parked: monitor nothing until a room is selected */
    cfg->ysf[0].ambe_baud  = 460800;
    cfg->ysf[0].tx_level   = 100;             /* % of unity: what the Links page gives a new link */
    snprintf(cfg->ysf[0].host, sizeof cfg->ysf[0].host, "europelink.pa7lim.nl");
    snprintf(cfg->ysf[0].ambe_device, sizeof cfg->ysf[0].ambe_device, "auto");
    for (int i = 1; i < CFG_MAX_YSF; i++) {
        cfg->ysf[i] = cfg->ysf[0];
        cfg->ysf[i].host[0] = '\0';
    }

    /* [vocoder] — the software vocoder plugin installed with the daemon; no DV
     * stick. The hardware stick is used only when the file asks for it. A file
     * with no [vocoder] section (every config written before the section
     * existed) gets exactly this. */
    cfg->vocoder.prefer[0] = VOC_SOFTWARE;
    cfg->vocoder.prefer[1] = VOC_NONE;
    snprintf(cfg->vocoder.plugin, sizeof cfg->vocoder.plugin, "%s",
             SMARTSPOT_VOCODER_DEFAULT_PLUGIN);

    /* [log] */
    snprintf(cfg->log_level, sizeof cfg->log_level, "info");
}

int config_vocoder_backends(const char *val, vocoder_backend_t out[VOC_PREF_MAX])
{
    vocoder_backend_t got[VOC_PREF_MAX] = { VOC_NONE, VOC_NONE };
    int n = 0;
    char buf[64];
    if (!val || strlen(val) >= sizeof buf) return -1;
    snprintf(buf, sizeof buf, "%s", val);
    char *save = NULL;
    for (char *t = strtok_r(buf, ", \t", &save); t; t = strtok_r(NULL, ", \t", &save)) {
        vocoder_backend_t b;
        if      (!strcasecmp(t, "hardware")) b = VOC_HARDWARE;
        else if (!strcasecmp(t, "software")) b = VOC_SOFTWARE;
        else return -1;
        if (n >= VOC_PREF_MAX || (n == 1 && got[0] == b)) return -1;   /* too many / repeated */
        got[n++] = b;
    }
    if (n == 0) return -1;
    for (int i = 0; i < VOC_PREF_MAX; i++) out[i] = got[i];
    return 0;
}

static void radio_defaults(radio_config_t *r, const char *name)
{
    memset(r, 0, sizeof *r);
    snprintf(r->name, sizeof r->name, "%s", name);
    /* Primary header UART symlink (GPIO14/15). serial0 rather than a fixed
     * ttyAMAx tracks the Pi's UART routing whatever it maps to. */
    snprintf(r->serial_port, sizeof r->serial_port, "/dev/serial0");
    r->audio_channel  = AUDIO_CH_MONO;
    r->ptt_line       = 16;
    r->ptt_active_low = true;
    r->cos_line       = 12;
    r->cos_active_low = true;   /* SA818 SQ is open-drain active-low (svxlink "!12") */
    r->tx_delay_ms    = 150;   /* NOTE: legacy svxlink TX_DELAY=900 — tune on bring-up */
    r->tx_tail_ms     = 100;
    r->rx_gate        = RX_GATE_COS;
    r->band           = BAND_AUTO;
    r->freq_tx_explicit = r->freq_rx_explicit = false;   /* set true when that one is pinned in the config */
    r->freq_tx_hz     = 434925000u;  /* config_seed_channel() has another one for VHF where not explicit */
    r->freq_rx_hz     = 434925000u;
    r->bandwidth      = 1;     /* wide (25 kHz) — current default */
    r->ctcss_tx       = 0;     /* no CTCSS encode */
    r->ctcss_rx       = 0;     /* no CTCSS decode (carrier squelch) */
    r->squelch        = 8;     /* the module's highest level: only a clear signal opens it (the Radio page sets 1..8) */
    r->volume         = 1;
    r->filter_emphasis = 0;    /* 0 = ENABLE: the SA818 does emphasis/HPF/LPF */
    r->filter_highpass = 0;
    r->filter_lowpass  = 0;
    r->smeter_notenna2 = true; /* default on: NoTenna2 low-power dummy-load calibration */
    r->smeter_rssi_lo  = 79;   /* 100mW */
    r->smeter_rssi_hi  = 100;  /* 5W => S9+40 */
}

radio_config_t *config_add_default_radio(config_t *cfg, const char *name,
                                         audio_channel_t channel)
{
    if (cfg->n_radios >= CFG_MAX_RADIOS)
        return NULL;
    radio_config_t *r = &cfg->radios[cfg->n_radios++];
    radio_defaults(r, name);
    r->audio_channel = channel;
    return r;
}

radio_band_t config_radio_band(const radio_config_t *r, band_source_t *from)
{
    band_source_t f = BAND_BY_DEFAULT;
    radio_band_t  b = BAND_UHF;
    if (r->band != BAND_AUTO)                          { b = r->band;       f = BAND_BY_SETTING; }
    else if (r->board_band != BAND_AUTO)               { b = r->board_band; f = BAND_BY_BOARD; }
    else if (config_in_band(BAND_VHF, r->freq_rx_hz))  { b = BAND_VHF;      f = BAND_BY_CHANNEL; }
    if (from) *from = f;
    return b;
}

const char *config_band_name(radio_band_t b) { return b == BAND_VHF ? "VHF" : "UHF"; }

void config_seed_channel(radio_config_t *r)
{
    const uint32_t hz = config_radio_band(r, NULL) == BAND_VHF ? 145925000u : 434925000u;   /* before either is set: a channel can say the band */
    if (!r->freq_tx_explicit) r->freq_tx_hz = hz;
    if (!r->freq_rx_explicit) r->freq_rx_hz = hz;
}

bool config_in_band(radio_band_t band, uint32_t hz)
{
    return band == BAND_VHF ? hz >= 134000000u && hz <= 174000000u : hz >= 400000000u && hz <= 480000000u;
}

void config_band_limits(const radio_config_t *r, radio_band_t band, uint32_t *lo_hz, uint32_t *hi_hz)
{
    bool vhf = band == BAND_VHF;
    uint32_t mlo = vhf ? 134000000u : 400000000u, mhi = vhf ? 174000000u : 480000000u;
    uint32_t lo = r->freq_min_hz ? r->freq_min_hz : vhf ? 144000000u : 430000000u;
    uint32_t hi = r->freq_max_hz ? r->freq_max_hz : vhf ? 146000000u : 440000000u;
    *lo_hz = lo < mlo ? mlo : lo;
    *hi_hz = hi > mhi ? mhi : hi;       /* limits of the other band leave nothing: lo > hi */
}

void config_radio_bounds(const radio_config_t *r, uint32_t *lo_hz, uint32_t *hi_hz)
{
    config_band_limits(r, config_radio_band(r, NULL), lo_hz, hi_hz);
}

/* ---- parser helpers ---- */

static char *trim(char *s)
{
    while (*s && isspace((unsigned char)*s)) s++;
    char *end = s + strlen(s);
    while (end > s && isspace((unsigned char)end[-1])) *--end = '\0';
    return s;
}

/* Strip an inline "# ..." / "; ..." comment from a value, then trailing space.
 * A '#'/';' only starts a comment at the value start or after whitespace, so
 * values that legitimately contain those characters (no preceding space) are
 * preserved. */
static void strip_inline_comment(char *v)
{
    for (char *p = v; *p; p++) {
        if ((*p == '#' || *p == ';') && (p == v || isspace((unsigned char)p[-1]))) {
            *p = '\0';
            break;
        }
    }
    size_t n = strlen(v);
    while (n > 0 && isspace((unsigned char)v[n - 1])) v[--n] = '\0';
}

static int parse_bool(const char *v, bool *out)
{
    if (!strcasecmp(v, "true") || !strcasecmp(v, "yes") || !strcasecmp(v, "on")  || !strcmp(v, "1")) { *out = true;  return 0; }
    if (!strcasecmp(v, "false")|| !strcasecmp(v, "no")  || !strcasecmp(v, "off") || !strcmp(v, "0")) { *out = false; return 0; }
    return -1;
}

/* All of it must be a number: "-20 dB" or "" is none. */
static int parse_float(const char *v, float *out)
{
    char *end;
    errno = 0;
    double d = strtod(v, &end);
    if (errno || end == v || *end) return -1;
    *out = (float)d;
    return 0;
}

/* For what must not become another number: "145x" and 4294967441 are none. */
static int parse_int(const char *v, int *out)
{
    char *end;
    errno = 0;
    long n = strtol(v, &end, 10);
    if (errno || end == v || *end || n < INT_MIN || n > INT_MAX) return -1;
    *out = (int)n;
    return 0;
}

static uint32_t mhz_to_hz(const char *v)
{
    double mhz = strtod(v, NULL);
    return (uint32_t)(mhz * 1e6 + 0.5);
}

/* Find or create a radio by section name "radio.NAME". */
static radio_config_t *radio_for_section(config_t *cfg, const char *section)
{
    const char *name = section + 6; /* skip "radio." */
    for (int i = 0; i < cfg->n_radios; i++)
        if (!strcmp(cfg->radios[i].name, name))
            return &cfg->radios[i];
    if (cfg->n_radios >= CFG_MAX_RADIOS) {
        log_error("config: too many radios (max %d)", CFG_MAX_RADIOS);
        return NULL;
    }
    radio_config_t *r = &cfg->radios[cfg->n_radios++];
    radio_defaults(r, name);
    return r;
}

/* The aliases of the links are retired, and so is a linger_sec of a link's own (config.h): such a line is a key of before,
 * read by nothing, whatever it says. config_load passes over it; config_apply_kv (set_config) does not take it. */
#define RETIRED 2

/* Apply one key to a reflector block. Returns 0 (handled), -1 (error, logged),
 * 1 (unknown key — caller reports it for the right section name), RETIRED. */
static int apply_reflector_kv(reflector_config_t *r, const char *key, char *val, int lineno)
{
    if      (!strcmp(key, "domain"))           snprintf(r->domain, sizeof r->domain, "%s", val);
    else if (!strcmp(key, "host"))             snprintf(r->host, sizeof r->host, "%s", val);
    else if (!strcmp(key, "port"))             r->port = atoi(val);
    else if (!strcmp(key, "auth_mode")) {
        if      (!strcasecmp(val, "cert"))     r->auth_mode = AUTH_CERT;
        else if (!strcasecmp(val, "authkey"))  r->auth_mode = AUTH_KEY;
        else { log_error("config:%d: bad auth_mode '%s' (cert|authkey)", lineno, val); return -1; }
    }
    else if (!strcmp(key, "auth_key"))         snprintf(r->auth_key, sizeof r->auth_key, "%s", val);
    else if (!strcmp(key, "username"))         snprintf(r->username, sizeof r->username, "%s", val);
    else if (!strcmp(key, "name"))             snprintf(r->name, sizeof r->name, "%s", val);
    else if (!strcmp(key, "default_tg"))       r->default_tg = (uint32_t)strtoul(val, NULL, 10);
    else if (!strcmp(key, "monitor_tgs"))      snprintf(r->monitor_tgs, sizeof r->monitor_tgs, "%s", val);
    else if (!strcmp(key, "alias"))            return RETIRED;
    else if (!strcmp(key, "proto_major"))      r->proto_major = atoi(val);
    else if (!strcmp(key, "proto_minor"))      r->proto_minor = atoi(val);
    else if (!strcmp(key, "state_dir"))        snprintf(r->state_dir, sizeof r->state_dir, "%s", val);
    else if (!strcmp(key, "tcp_heartbeat_ms")) r->tcp_heartbeat_ms = atoi(val);
    else if (!strcmp(key, "udp_heartbeat_ms")) r->udp_heartbeat_ms = atoi(val);
    else if (!strcmp(key, "reconnect_max_ms")) r->reconnect_max_ms = atoi(val);
    else return 1;
    return 0;
}

/* ---- [ctcss] ---- */
_Static_assert(CFG_CTCSS_TONES == SA818_CTCSS_COUNT, "the map has a place for every tone of the module's table");

bool config_ctcss_soft(const config_t *cfg, int radio)
{
    return cfg->ctcss.software && radio == 0;
}

int config_ctcss_tone(const config_t *cfg, int radio)
{
    if (radio < 0 || radio >= cfg->n_radios) return 0;
    const radio_config_t *r = &cfg->radios[radio];
    int t = r->ctcss_tx ? r->ctcss_tx : r->ctcss_rx;
    return t > 0 && t < CFG_CTCSS_TONES ? t : 0;
}

int config_ctcss_entry(const char *val, ctcss_entry_t *out)
{
    char link[32];
    unsigned long tg;
    int used = 0;
    slot_def_t s;
    if (sscanf(val, "%31s %lu %n", link, &tg, &used) != 2 || val[used] != '\0' || tg > 0xFFFFFFFFul)
        return -1;
    if (strchr(link, '+') || config_slot_parse(link, &s) != 0 || s.type == SLOT_EMPTY)
        return -1;
    memset(out, 0, sizeof *out);
    out->set = true;
    out->tg  = (uint32_t)tg;
    config_slot_token(&s, out->link, sizeof out->link);
    return 0;
}

int config_ctcss_for(const ctcss_config_t *c, const char *link, uint32_t tg)
{
    for (int t = 1; t < CFG_CTCSS_TONES; t++)
        if (c->tone[t].set && c->tone[t].tg == tg && !strcmp(c->tone[t].link, link))
            return t;
    return 0;
}

void config_ctcss_put(ctcss_config_t *c, int tone, const ctcss_entry_t *e)
{
    if (tone < 1 || tone >= CFG_CTCSS_TONES) return;
    if (!e || !e->set) { memset(&c->tone[tone], 0, sizeof c->tone[tone]); return; }
    int was = config_ctcss_for(c, e->link, e->tg);
    if (was) memset(&c->tone[was], 0, sizeof c->tone[was]);
    c->tone[tone] = *e;
}

bool config_ctcss_in_use(const config_t *cfg, int radio)
{
    const ctcss_config_t *c = &cfg->ctcss;
    if (!config_ctcss_soft(cfg, radio)) return false;
    if (config_ctcss_tone(cfg, radio) || (!c->announce_follow && c->announce_tone > 0)) return true;
    for (int t = 1; c->map && t < CFG_CTCSS_TONES; t++)
        if (c->tone[t].set) return true;
    return false;
}

module_filter_t config_module_filter(const config_t *cfg, int radio)
{
    if (radio < 0 || radio >= cfg->n_radios) return (module_filter_t){ 0, 0, 0 };
    if (config_ctcss_in_use(cfg, radio)) return (module_filter_t){ 1, 1, 1 };
    const radio_config_t *r = &cfg->radios[radio];
    return (module_filter_t){ r->filter_emphasis, r->filter_highpass, r->filter_lowpass };
}

/* Parse a [slots] target token (+ '+' priority markers) into a slot_def_t. Shared
 * by the config parser and the control API's set_config. Returns 0, -1 on a bad token. */
int config_slot_parse(const char *val, slot_def_t *out)
{
    slot_def_t s; memset(&s, 0, sizeof s);
    char tok[32]; size_t tl = 0;
    for (const char *p = val; p && *p; p++) {
        if (*p == '+') s.priority++;
        else if (!isspace((unsigned char)*p) && tl < sizeof tok - 1)
            tok[tl++] = (char)tolower((unsigned char)*p);
    }
    tok[tl] = '\0';
    int idx;
    if      ((idx = config_section_index(tok, "svxlink")) >= 0 && idx < CFG_MAX_REFLECTORS) { s.type = SLOT_SVXLINK; s.refl_index = idx; }
    else if (!strcmp(tok, "brandmeister") || !strcmp(tok, "bm"))  s.type = SLOT_BRANDMEISTER;
    else if (!strcmp(tok, "allstar")      || !strcmp(tok, "asl")) s.type = SLOT_ALLSTAR;
    else if (((idx = config_section_index(tok, "dstar")) >= 0 || (idx = config_section_index(tok, "ds")) >= 0)
             && idx < CFG_MAX_DSTAR) { s.type = SLOT_DSTAR; s.dstar_index = idx; }
    else if (((idx = config_section_index(tok, "fusion")) >= 0 || (idx = config_section_index(tok, "ysf")) >= 0)
             && idx < CFG_MAX_YSF)   { s.type = SLOT_FUSION; s.ysf_index = idx; }
    else if (!strcmp(tok, "echolink")     || !strcmp(tok, "el"))  s.type = SLOT_ECHOLINK;
    else if (tok[0] == '\0' || !strcmp(tok, "none"))             s.type = SLOT_EMPTY;
    else return -1;
    *out = s;
    return 0;
}

/* Canonical token for a slot's backend (inverse of config_slot_parse; no priority). */
void config_slot_token(const slot_def_t *s, char *out, size_t cap)
{
    switch (s->type) {
    case SLOT_SVXLINK:
        if (s->refl_index <= 0) snprintf(out, cap, "svxlink");
        else snprintf(out, cap, "svxlink%d", s->refl_index + 1);
        return;
    case SLOT_BRANDMEISTER: snprintf(out, cap, "brandmeister"); return;
    case SLOT_ALLSTAR:      snprintf(out, cap, "allstar"); return;
    case SLOT_DSTAR:
        if (s->dstar_index <= 0) snprintf(out, cap, "dstar");
        else snprintf(out, cap, "dstar%d", s->dstar_index + 1);
        return;
    case SLOT_ECHOLINK:     snprintf(out, cap, "echolink"); return;
    case SLOT_FUSION:
        if (s->ysf_index <= 0) snprintf(out, cap, "fusion");
        else snprintf(out, cap, "fusion%d", s->ysf_index + 1);
        return;
    case SLOT_EMPTY:        break;
    }
    snprintf(out, cap, "none");
}

void config_link_dest(const config_t *cfg, const slot_def_t *s, char out[CFG_DEST_LEN])
{
    config_t *c = (config_t *)cfg;              /* the config_*() below look only */
    const char *host = "", *what = "";
    int port = 0;
    out[0] = '\0';
    switch (s->type) {
    case SLOT_SVXLINK: {
        const reflector_config_t *r = config_reflector(c, s->refl_index);
        if (!r) return;
        if (r->domain[0]) { snprintf(out, CFG_DEST_LEN, "%s", r->domain); return; }     /* asked first, whatever host says */
        host = r->host; port = r->port;
        break;
    }
    case SLOT_BRANDMEISTER: {                   /* its masters are one network; the host of another network is not */
        static const char own[] = "brandmeister.network";
        host = cfg->brandmeister.master_host; port = cfg->brandmeister.master_port;
        size_t n = strlen(host), k = sizeof own - 1;
        if (n == 0 || (n >= k && !strcasecmp(host + n - k, own) && (n == k || host[n - k - 1] == '.'))) {
            snprintf(out, CFG_DEST_LEN, "BrandMeister");
            return;
        }
        break;
    }
    case SLOT_ALLSTAR:  snprintf(out, CFG_DEST_LEN, "AllStar");  return;
    case SLOT_ECHOLINK: snprintf(out, CFG_DEST_LEN, "EchoLink"); return;
    case SLOT_DSTAR: {
        const dstar_config_t *d = config_dstar(c, s->dstar_index);
        if (!d) return;
        what = d->reflector; host = d->host; port = d->port;
        break;
    }
    case SLOT_FUSION: {
        const ysf_config_t *y = config_ysf(c, s->ysf_index);
        if (!y) return;
        host = y->host; port = y->port;
        break;
    }
    case SLOT_EMPTY: return;
    }
    if (host[0]) snprintf(out, CFG_DEST_LEN, "%s%s%s port %d", what, what[0] ? " " : "", host, port);
}

static int apply_kv(config_t *cfg, const char *section, char *key, char *val, int lineno)
{
    {
        int ri = config_section_index(section, "reflector");   /* reflector=0 .. reflector10=9 */
        if (ri >= 0 && ri < CFG_MAX_REFLECTORS) {
            reflector_config_t *r = config_reflector(cfg, ri);
            int rc = r ? apply_reflector_kv(r, key, val, lineno) : 1;
            if (rc == 1) goto unknown;
            return rc;   /* 0, -1 or RETIRED */
        }
    }
    if (!strcmp(section, "slots")) {
        /* key = one digit 0-9; val = target [+...]  e.g. "svxlink2 +"          */
        if (strlen(key) != 1 || !isdigit((unsigned char)key[0])) {
            log_error("config:%d: [slots] key must be one digit 0-9 (got '%s')", lineno, key);
            return -1;
        }
        slot_def_t s;
        if (config_slot_parse(val, &s) != 0) {
            log_error("config:%d: [slots] unknown target '%s'", lineno, val); return -1;
        }
        cfg->slots[key[0] - '0'] = s;
        return 0;
    }
    if (!strcmp(section, "node")) {
        if      (!strcmp(key, "callsign"))     snprintf(cfg->node.callsign, sizeof cfg->node.callsign, "%s", val);
        else if (!strcmp(key, "sysop"))        snprintf(cfg->node.sysop, sizeof cfg->node.sysop, "%s", val);
        else if (!strcmp(key, "location"))     snprintf(cfg->node.location, sizeof cfg->node.location, "%s", val);
        else if (!strcmp(key, "latitude"))     snprintf(cfg->node.latitude, sizeof cfg->node.latitude, "%s", val);
        else if (!strcmp(key, "longitude"))    snprintf(cfg->node.longitude, sizeof cfg->node.longitude, "%s", val);
        else if (!strcmp(key, "locator"))      snprintf(cfg->node.locator, sizeof cfg->node.locator, "%s", val);
        else if (!strcmp(key, "cert_email"))   snprintf(cfg->node.cert_email, sizeof cfg->node.cert_email, "%s", val);
        else if (!strcmp(key, "announce_remote_call")) { if (parse_bool(val, &cfg->node.announce_remote_call)) goto badbool; }
        else if (!strcmp(key, "linger_sec"))   { cfg->node.linger_sec = atoi(val); if (cfg->node.linger_sec < 0) cfg->node.linger_sec = 0; }
        else if (!strcmp(key, "default_call")) {
            int s = -1; unsigned long t = 0;
            if (sscanf(val, "%d %lu", &s, &t) == 2 && s >= 0 && s <= 9) {
                cfg->node.default_slot = s; cfg->node.default_select = (uint32_t)t;
            } else { log_error("config:%d: default_call must be '<slot 0-9> <tg>' (got '%s')", lineno, val); return -1; }
        }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "audio")) {
        if      (!strcmp(key, "alsa_device"))     snprintf(cfg->audio.alsa_device, sizeof cfg->audio.alsa_device, "%s", val);
        else if (!strcmp(key, "sample_rate"))     cfg->audio.sample_rate = atoi(val);
        else if (!strcmp(key, "period_frames"))   cfg->audio.period_frames = atoi(val);
        else if (!strcmp(key, "buffer_periods"))  cfg->audio.buffer_periods = atoi(val);
        else if (!strcmp(key, "opus_bitrate"))    cfg->audio.opus_bitrate = atoi(val);
        else if (!strcmp(key, "opus_application")) {
            if      (!strcasecmp(val, "audio"))   cfg->audio.opus_application = OPUS_APP_AUDIO;
            else if (!strcasecmp(val, "voip"))    cfg->audio.opus_application = OPUS_APP_VOIP;
            else { log_error("config:%d: bad opus_application '%s' (audio|voip)", lineno, val); return -1; }
        }
        else if (!strcmp(key, "opus_complexity")) cfg->audio.opus_complexity = atoi(val);
        else if (!strcmp(key, "headphone_pct"))   cfg->audio.headphone_pct = strcasecmp(val, "auto") ? atoi(val) : -1;
        else if (!strcmp(key, "capture_pct"))     cfg->audio.capture_pct = atoi(val);
        else if (!strcmp(key, "emphasis_domain")) {
            if      (!strcasecmp(val, "software")) cfg->audio.emphasis_domain = EMPH_SOFTWARE;
            else if (!strcasecmp(val, "chip"))     cfg->audio.emphasis_domain = EMPH_CHIP;
            else { log_error("config:%d: bad emphasis_domain '%s' (software|chip)", lineno, val); return -1; }
        }
        else if (!strcmp(key, "tx_filter_chain")) { if (parse_bool(val, &cfg->audio.tx_filter_chain)) goto badbool; }
        else if (!strcmp(key, "loopback"))        { if (parse_bool(val, &cfg->audio.loopback)) goto badbool; }
        else if (!strcmp(key, "voice_gate"))      { if (parse_bool(val, &cfg->audio.voice_gate)) goto badbool; }
        else if (!strcmp(key, "normalize"))       { if (parse_bool(val, &cfg->audio.normalize)) goto badbool; }
        else if (!strcmp(key, "normalize_target_db"))   { if (parse_float(val, &cfg->audio.normalize_target_db)) goto badnumber; }
        else if (!strcmp(key, "normalize_max_gain_db")) { if (parse_float(val, &cfg->audio.normalize_max_gain_db)) goto badnumber; }
        else if (!strcmp(key, "ti_input"))        { if (parse_int(val, &cfg->audio.ti_input)) goto badnumber; }
        else if (!strcmp(key, "ti_lo_gain"))      { if (parse_int(val, &cfg->audio.ti_lo_gain)) goto badnumber; }
        else if (!strcmp(key, "ti_output"))       { if (parse_int(val, &cfg->audio.ti_output)) goto badnumber; }
        else if (!strcmp(key, "ti_output_max"))   { if (parse_int(val, &cfg->audio.ti_output_max)) goto badnumber; }
        else if (!strcmp(key, "output_test"))     { if (parse_bool(val, &cfg->audio.output_test)) goto badbool; cfg->audio.output_test_set = true; }
        else if (!strcmp(key, "announce_mode")) {
            if      (!strcasecmp(val, "voice")) cfg->audio.announce_mode = ANNOUNCE_VOICE;
            else if (!strcasecmp(val, "cw"))    cfg->audio.announce_mode = ANNOUNCE_CW;
            else { log_error("config:%d: bad announce_mode '%s' (voice|cw)", lineno, val); return -1; }
        }
        else if (!strcmp(key, "tts_cmd")) snprintf(cfg->audio.tts_cmd, sizeof cfg->audio.tts_cmd, "%s", val);
        else if (!strcmp(key, "announce_lead_ms")) cfg->audio.announce_lead_ms = atoi(val);
        else if (!strcmp(key, "roger_beep"))       { if (parse_bool(val, &cfg->audio.roger_beep)) goto badbool; }
        else if (!strcmp(key, "roger_beep_min_sec")) cfg->audio.roger_beep_min_ms = atoi(val) * 1000;
        else if (!strcmp(key, "auto_duck"))        { if (parse_bool(val, &cfg->audio.auto_duck)) goto badbool; }
        else if (!strcmp(key, "auto_duck_pct"))    cfg->audio.auto_duck_pct = atoi(val);
        else if (!strcmp(key, "output_delay_ms"))  cfg->audio.output_delay_ms = atoi(val);
        else if (!strcmp(key, "trim_end_ms"))      cfg->audio.trim_end_ms = atoi(val);
        else if (!strcmp(key, "announce_min_sec")) cfg->audio.announce_min_ms = atoi(val) * 1000;
        else if (!strcmp(key, "announce_mix_pct")) cfg->audio.announce_mix_pct = atoi(val);
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "tx")) {
        if      (!strcmp(key, "normalize"))             { if (parse_bool(val, &cfg->audio.tx_normalize)) goto badbool; }
        else if (!strcmp(key, "normalize_max_gain_db")) { if (parse_float(val, &cfg->audio.tx_normalize_max_gain_db)) goto badnumber; }
        else if (!strcmp(key, "limit_db"))              { if (parse_float(val, &cfg->audio.tx_limit_db)) goto badnumber; }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "gpio")) {
        if      (!strcmp(key, "chip"))           snprintf(cfg->gpio.chip, sizeof cfg->gpio.chip, "%s", val);
        else if (!strcmp(key, "detect_uhf"))     cfg->gpio.detect_uhf = atoi(val);
        else if (!strcmp(key, "detect_vhf"))     cfg->gpio.detect_vhf = atoi(val);
        else if (!strcmp(key, "detect_vhf_old")) cfg->gpio.detect_vhf_old = atoi(val);
        else if (!strcmp(key, "detect_board_a")) cfg->gpio.detect_board_a = atoi(val);
        else if (!strcmp(key, "detect_board_b")) cfg->gpio.detect_board_b = atoi(val);
        else if (!strcmp(key, "detect_hipower")) cfg->gpio.detect_hipower = atoi(val);
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "dtmf")) {
        if      (!strcmp(key, "enabled"))         { if (parse_bool(val, &cfg->dtmf.enabled)) goto badbool; }
        else if (!strcmp(key, "tone_length_ms"))  cfg->dtmf.tone_length_ms = atoi(val);
        else if (!strcmp(key, "inter_digit_ms"))  cfg->dtmf.inter_digit_ms = atoi(val);
        else if (!strcmp(key, "command_guard_ms")) cfg->dtmf.command_guard_ms = atoi(val);
        else if (!strcmp(key, "flush_on_noncmd")) { if (parse_bool(val, &cfg->dtmf.flush_on_noncmd)) goto badbool; }
        else if (!strncmp(key, "code.", 5)) {
            const char *code = key + 5;
            if (code[0] == '\0') { log_error("config:%d: empty DTMF code key", lineno); return -1; }
            /* Two lines of the template were otherwise, and a unit that was set up with it has them in its own file: #1# was
             * the input level's, which the Radio page sets now, and #6# the mute. #1# mutes the current TG and #6# is not
             * used, whichever of the two templates a file came from. Anything else that somebody wrote for them stays. */
            if (!strcmp(code, "1") && !strcmp(val, "tune_input")) {
                static bool told;
                if (!told) log_info("config:%d: code.1 = tune_input is of an older template: #1# mutes the current TG", lineno);
                told = true;
                val = "mute";
            } else if (!strcmp(code, "6") && !strcmp(val, "mute")) {
                static bool told;
                if (!told) log_info("config:%d: code.6 = mute is of an older template: #6# is not used, #1# mutes", lineno);
                told = true;
                return 0;
            }
            if (cfg->dtmf.n_codes >= CFG_MAX_DTMF_CODES) {
                log_warn("config:%d: too many DTMF codes (max %d), ignoring '%s'",
                         lineno, CFG_MAX_DTMF_CODES, code);
                return 0;
            }
            dtmf_code_t *dc = &cfg->dtmf.codes[cfg->dtmf.n_codes++];
            snprintf(dc->code, sizeof dc->code, "%s", code);
            snprintf(dc->action, sizeof dc->action, "%s", val);
        }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "subaudio")) {
        if (!strcmp(key, "enable")) { if (parse_bool(val, &cfg->subaudio.enable)) goto badbool; }
        else if (!strcmp(key, "input")) { if (parse_bool(val, &cfg->subaudio.input)) goto badbool; }
        else if (!strcmp(key, "level_db")) {
            float db;
            if (parse_float(val, &db) || !(db >= -45.0f && db <= -20.0f)) {
                log_error("config:%d: [subaudio] level_db is a number from -45 to -20", lineno); return -1;
            }
            cfg->subaudio.level_db = db;
        }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "ctcss")) {
        if      (!strcmp(key, "software")) { if (parse_bool(val, &cfg->ctcss.software)) goto badbool; }
        else if (!strcmp(key, "map"))      { if (parse_bool(val, &cfg->ctcss.map)) goto badbool; }
        else if (!strcmp(key, "announce")) { if (parse_bool(val, &cfg->ctcss.announce)) goto badbool; }
        else if (!strcmp(key, "announce_follow")) { if (parse_bool(val, &cfg->ctcss.announce_follow)) goto badbool; }
        else if (!strcmp(key, "announce_tone")) {
            bool own = !strcasecmp(val, "radio");
            int t = own ? CTCSS_TONE_RADIO : sa818_ctcss_parse(val);
            if (!own && t < 0) goto badtone;
            cfg->ctcss.announce_tone = t;
        }
        else if (!strcmp(key, "level_db") || !strcmp(key, "announce_level_db")) {
            float db;
            if (parse_float(val, &db) || !(db >= -40.0f && db <= -6.0f)) {
                log_error("config:%d: [ctcss] %s is a number from -40 to -6", lineno, key); return -1;
            }
            if (!strcmp(key, "level_db")) cfg->ctcss.level_db = db;
            else cfg->ctcss.announce_level_db = db;
        }
        else if (!strncmp(key, "tone.", 5)) {
            /* by its frequency, never by a number of the table: "tone.12" is no tone */
            int t = strchr(key + 5, '.') ? sa818_ctcss_parse(key + 5) : -1;
            ctcss_entry_t e;
            if (t < 1) { log_error("config:%d: [ctcss] '%s' is not a tone of the table, such as tone.88.5", lineno, key); return -1; }
            if (val[0] == '\0' || !strcasecmp(val, "none")) { config_ctcss_put(&cfg->ctcss, t, NULL); return 0; }
            if (config_ctcss_entry(val, &e) != 0) {
                log_error("config:%d: [ctcss] %s = '%s': a link and a talkgroup, such as svxlink 8", lineno, key, val); return -1;
            }
            int was = config_ctcss_for(&cfg->ctcss, e.link, e.tg);
            if (was && was != t)
                log_warn("config:%d: [ctcss] %s %u had tone %s: it has %s now, one tone each", lineno, e.link, e.tg,
                         sa818_ctcss_str(was), sa818_ctcss_str(t));
            config_ctcss_put(&cfg->ctcss, t, &e);
        }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "control")) {
        if      (!strcmp(key, "socket_path"))  snprintf(cfg->control.socket_path, sizeof cfg->control.socket_path, "%s", val);
        else if (!strcmp(key, "tcp_compat"))   snprintf(cfg->control.tcp_compat, sizeof cfg->control.tcp_compat, "%s", val);
        else if (!strcmp(key, "state_file"))   snprintf(cfg->control.state_file, sizeof cfg->control.state_file, "%s", val);
        else if (!strcmp(key, "helper_path"))  snprintf(cfg->control.helper_path, sizeof cfg->control.helper_path, "%s", val);
        else if (!strcmp(key, "enabled"))      { if (parse_bool(val, &cfg->control.enabled)) goto badbool; }
        else if (!strcmp(key, "bind"))         snprintf(cfg->control.bind, sizeof cfg->control.bind, "%s", val);
        else if (!strcmp(key, "token"))        snprintf(cfg->control.token, sizeof cfg->control.token, "%s", val);
        else if (!strcmp(key, "web_root"))     snprintf(cfg->control.web_root, sizeof cfg->control.web_root, "%s", val);
        else if (!strcmp(key, "username"))     snprintf(cfg->control.username, sizeof cfg->control.username, "%s", val);
        else if (!strcmp(key, "password"))     snprintf(cfg->control.password, sizeof cfg->control.password, "%s", val);
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "brandmeister")) {
        if      (!strcmp(key, "enabled"))      { if (parse_bool(val, &cfg->brandmeister.enabled)) goto badbool; }
        else if (!strcmp(key, "callsign"))     snprintf(cfg->brandmeister.callsign, sizeof cfg->brandmeister.callsign, "%s", val);
        else if (!strcmp(key, "radio_id"))     cfg->brandmeister.radio_id = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "node"))         cfg->brandmeister.node_id = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "node_id"))      cfg->brandmeister.node_id = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "passphrase"))   snprintf(cfg->brandmeister.passphrase, sizeof cfg->brandmeister.passphrase, "%s", val);
        else if (!strcmp(key, "master_host"))  snprintf(cfg->brandmeister.master_host, sizeof cfg->brandmeister.master_host, "%s", val);
        else if (!strcmp(key, "master_port"))  cfg->brandmeister.master_port = atoi(val);
        else if (!strcmp(key, "power"))        cfg->brandmeister.power = atoi(val);
        else if (!strcmp(key, "color_code"))   cfg->brandmeister.color_code = atoi(val);
        else if (!strcmp(key, "height"))       cfg->brandmeister.height = atoi(val);
        else if (!strcmp(key, "description"))  snprintf(cfg->brandmeister.description, sizeof cfg->brandmeister.description, "%s", val);
        else if (!strcmp(key, "url"))          snprintf(cfg->brandmeister.url, sizeof cfg->brandmeister.url, "%s", val);
        else if (!strcmp(key, "slots"))        cfg->brandmeister.slots = atoi(val);
        else if (!strcmp(key, "slot"))         cfg->brandmeister.slot = atoi(val);
        else if (!strcmp(key, "private"))      { if (parse_bool(val, &cfg->brandmeister.priv)) goto badbool; }
        else if (!strcmp(key, "software_id"))  snprintf(cfg->brandmeister.software_id, sizeof cfg->brandmeister.software_id, "%s", val);
        else if (!strcmp(key, "package_id"))   snprintf(cfg->brandmeister.package_id, sizeof cfg->brandmeister.package_id, "%s", val);
        else if (!strcmp(key, "default_tg"))   cfg->brandmeister.default_tg = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "monitor_tgs"))  snprintf(cfg->brandmeister.monitor_tgs, sizeof cfg->brandmeister.monitor_tgs, "%s", val);
        else if (!strcmp(key, "alias"))        return RETIRED;
        else if (!strcmp(key, "ambe_device"))  snprintf(cfg->brandmeister.ambe_device, sizeof cfg->brandmeister.ambe_device, "%s", val);
        else if (!strcmp(key, "ambe_baud"))    cfg->brandmeister.ambe_baud = atoi(val);
        else if (!strcmp(key, "tx_level"))     cfg->brandmeister.tx_level = atoi(val);
        else if (!strcmp(key, "denoise"))      { if (parse_bool(val, &cfg->brandmeister.denoise)) goto badbool; }
        else if (!strcmp(key, "denoise_db"))   cfg->brandmeister.denoise_db = atoi(val);
        else if (!strcmp(key, "linger_sec"))   return RETIRED;
        else if (!strcmp(key, "user_db"))      snprintf(cfg->brandmeister.user_db, sizeof cfg->brandmeister.user_db, "%s", val);
        else if (!strcmp(key, "user_db_url"))  snprintf(cfg->brandmeister.user_db_url, sizeof cfg->brandmeister.user_db_url, "%s", val);
        else if (!strcmp(key, "user_db_refresh_days")) cfg->brandmeister.user_db_refresh_days = atoi(val);
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "allstar")) {
        if      (!strcmp(key, "enabled"))       { if (parse_bool(val, &cfg->allstar.enabled)) goto badbool; }
        else if (!strcmp(key, "node"))          cfg->allstar.node = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "callsign"))      snprintf(cfg->allstar.callsign, sizeof cfg->allstar.callsign, "%s", val);
        else if (!strcmp(key, "password"))      snprintf(cfg->allstar.password, sizeof cfg->allstar.password, "%s", val);
        else if (!strcmp(key, "register_host")) snprintf(cfg->allstar.register_host, sizeof cfg->allstar.register_host, "%s", val);
        else if (!strcmp(key, "register_port")) cfg->allstar.register_port = atoi(val);
        else if (!strcmp(key, "bind_port"))     cfg->allstar.bind_port = atoi(val);
        else if (!strcmp(key, "default_node"))  cfg->allstar.default_node = (uint32_t)strtoul(val, NULL, 10);
        else goto unknown;
        return 0;
    }
    {
      int di = config_section_index(section, "dstar");   /* dstar=0 .. dstar10=9 */
      if (di >= 0 && di < CFG_MAX_DSTAR) {
        dstar_config_t *dc = &cfg->dstar[di];
        if      (!strcmp(key, "enabled"))            { if (parse_bool(val, &dc->enabled)) goto badbool; }
        else if (!strcmp(key, "dstar_host") || !strcmp(key, "host"))
                                                     snprintf(dc->host, sizeof dc->host, "%s", val);
        else if (!strcmp(key, "dstar_port") || !strcmp(key, "port"))     dc->port = atoi(val);
        else if (!strcmp(key, "dstar_reflector") || !strcmp(key, "reflector"))
                                                     snprintf(dc->reflector, sizeof dc->reflector, "%s", val);
        else if (!strcmp(key, "dstar_module") || !strcmp(key, "module"))
                                                     dc->module = (val[0] >= 'a' && val[0] <= 'z') ? (char)(val[0] - 32) : val[0];
        else if (!strcmp(key, "dstar_local_module") || !strcmp(key, "local_module"))
                                                     dc->local_module = (val[0] >= 'a' && val[0] <= 'z') ? (char)(val[0] - 32) : val[0];
        else if (!strcmp(key, "dstar_callsign") || !strcmp(key, "callsign"))
                                                     snprintf(dc->callsign, sizeof dc->callsign, "%s", val);
        else if (!strcmp(key, "dstar_my_suffix") || !strcmp(key, "my_suffix"))
                                                     snprintf(dc->my_suffix, sizeof dc->my_suffix, "%s", val);
        else if (!strcmp(key, "default_tg"))         dc->default_tg = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "monitor_tgs"))        snprintf(dc->monitor_tgs, sizeof dc->monitor_tgs, "%s", val);
        else if (!strcmp(key, "alias"))              return RETIRED;
        else if (!strcmp(key, "ambe_device"))        snprintf(dc->ambe_device, sizeof dc->ambe_device, "%s", val);
        else if (!strcmp(key, "ambe_baud"))          dc->ambe_baud = atoi(val);
        else if (!strcmp(key, "tx_level"))           dc->tx_level = atoi(val);
        else if (!strcmp(key, "noise_suppress"))     { if (parse_bool(val, &dc->noise_suppress)) goto badbool; }
        else if (!strcmp(key, "linger_sec"))         return RETIRED;
        else goto unknown;
        return 0;
      }
    }
    if (!strcmp(section, "echolink")) {
        if      (!strcmp(key, "enabled"))       { if (parse_bool(val, &cfg->echolink.enabled)) goto badbool; }
        else if (!strcmp(key, "node"))          cfg->echolink.node = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "callsign"))      snprintf(cfg->echolink.callsign, sizeof cfg->echolink.callsign, "%s", val);
        else if (!strcmp(key, "password"))      snprintf(cfg->echolink.password, sizeof cfg->echolink.password, "%s", val);
        else if (!strcmp(key, "name"))          snprintf(cfg->echolink.name, sizeof cfg->echolink.name, "%s", val);
        else if (!strcmp(key, "description") || !strcmp(key, "location"))
                                                snprintf(cfg->echolink.description, sizeof cfg->echolink.description, "%s", val);
        else if (!strcmp(key, "directory_host") || !strcmp(key, "host"))
                                                snprintf(cfg->echolink.directory_host, sizeof cfg->echolink.directory_host, "%s", val);
        else if (!strcmp(key, "directory_port") || !strcmp(key, "port")) cfg->echolink.directory_port = atoi(val);
        else if (!strcmp(key, "bind_port"))     cfg->echolink.bind_port = atoi(val);
        else if (!strcmp(key, "allow_inbound")) { if (parse_bool(val, &cfg->echolink.allow_inbound)) goto badbool; }
        else if (!strcmp(key, "default_node"))  cfg->echolink.default_node = (uint32_t)strtoul(val, NULL, 10);
        else if (!strcmp(key, "default_call"))  snprintf(cfg->echolink.default_call, sizeof cfg->echolink.default_call, "%s", val);
        else if (!strcmp(key, "alias"))         return RETIRED;
        else if (!strcmp(key, "linger_sec"))    return RETIRED;
        else goto unknown;
        return 0;
    }
    {
      int fi = config_section_index(section, "fusion");   /* fusion=0 .. fusion10=9 */
      if (fi < 0) fi = config_section_index(section, "ysf");
      if (fi >= 0 && fi < CFG_MAX_YSF) {
        ysf_config_t *yc = &cfg->ysf[fi];
        if      (!strcmp(key, "enabled"))       { if (parse_bool(val, &yc->enabled)) goto badbool; }
        else if (!strcmp(key, "host"))          snprintf(yc->host, sizeof yc->host, "%s", val);
        else if (!strcmp(key, "port"))          yc->port = atoi(val);
        else if (!strcmp(key, "callsign"))      snprintf(yc->callsign, sizeof yc->callsign, "%s", val);
        else if (!strcmp(key, "name"))          snprintf(yc->name, sizeof yc->name, "%s", val);
        else if (!strcmp(key, "default_tg")) {
            if (!strcmp(val, "none") || !strcmp(val, "off") || !strcmp(val, "park"))
                yc->default_tg = YSF_ROOM_NONE;   /* parked: monitor nothing until selected */
            else
                yc->default_tg = (uint32_t)strtoul(val, NULL, 10);  /* 0 = WORLD */
        }
        else if (!strcmp(key, "monitor_tgs"))   snprintf(yc->monitor_tgs, sizeof yc->monitor_tgs, "%s", val);
        else if (!strcmp(key, "alias"))         return RETIRED;
        else if (!strcmp(key, "ambe_device"))   snprintf(yc->ambe_device, sizeof yc->ambe_device, "%s", val);
        else if (!strcmp(key, "ambe_baud"))     yc->ambe_baud = atoi(val);
        else if (!strcmp(key, "tx_level"))      yc->tx_level = atoi(val);
        else if (!strcmp(key, "linger_sec"))    return RETIRED;
        else goto unknown;
        return 0;
      }
    }
    if (!strcmp(section, "vocoder")) {
        if (!strcmp(key, "backend")) {
            if (config_vocoder_backends(val, cfg->vocoder.prefer) != 0) {
                log_error("config:%d: [vocoder] backend must be 'hardware', 'software', "
                          "'hardware, software' or 'software, hardware' (got '%s')", lineno, val);
                return -1;
            }
        }
        else if (!strcmp(key, "plugin")) {
            /* Names code the daemon will load: an absolute path or nothing. */
            if ((val[0] && val[0] != '/') || strlen(val) >= sizeof cfg->vocoder.plugin) {
                log_error("config:%d: [vocoder] plugin must be an absolute path shorter than %zu "
                          "characters (got '%s')", lineno, sizeof cfg->vocoder.plugin, val);
                return -1;
            }
            /* An empty value is "the plugin installed with the daemon", so a
             * blank line cannot switch the digital modes off by accident. */
            snprintf(cfg->vocoder.plugin, sizeof cfg->vocoder.plugin, "%s",
                     val[0] ? val : SMARTSPOT_VOCODER_DEFAULT_PLUGIN);
        }
        else goto unknown;
        return 0;
    }
    if (!strcmp(section, "log")) {
        if (!strcmp(key, "level")) {
            if (log_level_from_name(val) < 0) { log_error("config:%d: bad log level '%s'", lineno, val); return -1; }
            snprintf(cfg->log_level, sizeof cfg->log_level, "%s", val);
        }
        else goto unknown;
        return 0;
    }
    if (!strncmp(section, "radio.", 6)) {
        radio_config_t *r = radio_for_section(cfg, section);
        if (!r) return -1;
        if      (!strcmp(key, "serial_port"))   snprintf(r->serial_port, sizeof r->serial_port, "%s", val);
        else if (!strcmp(key, "audio_channel")) {
            if      (!strcasecmp(val, "left"))  r->audio_channel = AUDIO_CH_LEFT;
            else if (!strcasecmp(val, "right")) r->audio_channel = AUDIO_CH_RIGHT;
            else if (!strcasecmp(val, "mono"))  r->audio_channel = AUDIO_CH_MONO;
            else { log_error("config:%d: bad audio_channel '%s'", lineno, val); return -1; }
        }
        else if (!strcmp(key, "ptt_line"))       r->ptt_line = atoi(val);
        else if (!strcmp(key, "ptt_active_low"))  { if (parse_bool(val, &r->ptt_active_low)) goto badbool; }
        else if (!strcmp(key, "cos_line"))       r->cos_line = atoi(val);
        else if (!strcmp(key, "cos_active_low"))  { if (parse_bool(val, &r->cos_active_low)) goto badbool; }
        else if (!strcmp(key, "tx_delay_ms"))    r->tx_delay_ms = atoi(val);
        else if (!strcmp(key, "tx_tail_ms"))     r->tx_tail_ms = atoi(val);
        else if (!strcmp(key, "rx_gate")) {
            if      (!strcasecmp(val, "cos"))        r->rx_gate = RX_GATE_COS;
            else if (!strcasecmp(val, "continuous")) r->rx_gate = RX_GATE_CONTINUOUS;
            else { log_error("config:%d: bad rx_gate '%s'", lineno, val); return -1; }
        }
        else if (!strcmp(key, "band")) {
            if      (!strcasecmp(val, "auto")) r->band = BAND_AUTO;
            else if (!strcasecmp(val, "vhf"))  r->band = BAND_VHF;
            else if (!strcasecmp(val, "uhf"))  r->band = BAND_UHF;
            else { log_error("config:%d: band must be auto/vhf/uhf (got '%s')", lineno, val); return -1; }
        }
        else if (!strcmp(key, "freq_tx"))        { r->freq_tx_hz = mhz_to_hz(val); r->freq_tx_explicit = true; }
        else if (!strcmp(key, "freq_rx"))        { r->freq_rx_hz = mhz_to_hz(val); r->freq_rx_explicit = true; }
        else if (!strcmp(key, "freq_min"))       r->freq_min_hz = mhz_to_hz(val);
        else if (!strcmp(key, "freq_max"))       r->freq_max_hz = mhz_to_hz(val);
        else if (!strcmp(key, "bandwidth"))      r->bandwidth = !strcasecmp(val, "wide") ? 1
                                                              : !strcasecmp(val, "narrow") ? 0
                                                              : (atoi(val) > 0 ? 1 : 0);   /* clamp to {0,1} */
        else if (!strcmp(key, "ctcss_tx"))       { int t = sa818_ctcss_parse(val); if (t < 0) goto badtone; r->ctcss_tx = t; }
        else if (!strcmp(key, "ctcss_rx"))       { int t = sa818_ctcss_parse(val); if (t < 0) goto badtone; r->ctcss_rx = t; }
        else if (!strcmp(key, "squelch"))        r->squelch = atoi(val);
        else if (!strcmp(key, "volume"))         r->volume = atoi(val);
        else if (!strcmp(key, "filter_emphasis")) r->filter_emphasis = atoi(val);
        else if (!strcmp(key, "filter_highpass")) r->filter_highpass = atoi(val);
        else if (!strcmp(key, "filter_lowpass"))  r->filter_lowpass = atoi(val);
        else if (!strcmp(key, "smeter_notenna2")) { if (parse_bool(val, &r->smeter_notenna2)) goto badbool; }
        else if (!strcmp(key, "smeter_rssi_lo"))  r->smeter_rssi_lo = atoi(val);
        else if (!strcmp(key, "smeter_rssi_hi"))  r->smeter_rssi_hi = atoi(val);
        else goto unknown;
        return 0;
    }

unknown:
    log_warn("config:%d: ignoring unknown key '%s' in [%s]", lineno, key, section);
    return 1;   /* unknown key: non-fatal for config_load, rejected by set_config */
badbool:
    log_error("config:%d: bad boolean '%s' for '%s'", lineno, val, key);
    return -1;
badnumber:
    log_error("config:%d: bad number '%s' for '%s'", lineno, val, key);
    return -1;
badtone:
    log_error("config:%d: bad CTCSS tone/index '%s' for '%s'", lineno, val, key);
    return -1;
}

/* Apply one <section,key,value> to the live config in memory, reusing the file
 * parser (single source of truth for every key). The control API's set_config
 * calls this for the network/node sections so it doesn't re-list ~90 keys.
 * Returns 0 = applied, 1 = unknown key (also one that is retired), -1 = bad value. */
int config_apply_kv(config_t *cfg, const char *section, const char *key, const char *value)
{
    /* [vocoder] plugin names a shared object the daemon loads and runs. It is
     * read from the config file on disk only — never applied at runtime, so no
     * control-API client can point the daemon at code of its choosing. */
    if (section && !strcmp(section, "vocoder"))
        return 1;
    char k[64], v[512];   /* apply_kv takes mutable buffers; give it copies */
    snprintf(k, sizeof k, "%s", key);
    snprintf(v, sizeof v, "%s", value);
    int rc = apply_kv(cfg, section, k, v, 0);
    return rc == RETIRED ? 1 : rc;
}

int config_load(config_t *cfg, const char *path)
{
    snprintf(cfg->path, sizeof cfg->path, "%s", path);   /* remembered for set_config persist */
    FILE *f = fopen(path, "r");
    if (!f) {
        log_error("config: cannot open %s", path);
        return -1;
    }

    char section[64] = "";
    char line[512];
    int lineno = 0;
    int rc = 0;
    int retired[2] = { 0, 0 };      /* alias lines, and linger_sec lines of links */

    while (fgets(line, sizeof line, f)) {
        lineno++;
        char *s = trim(line);
        if (*s == '\0' || *s == '#' || *s == ';')
            continue;

        if (*s == '[') {
            char *end = strchr(s, ']');
            if (!end) { log_error("config:%d: malformed section", lineno); rc = -2; break; }
            *end = '\0';
            snprintf(section, sizeof section, "%s", trim(s + 1));
            continue;
        }

        char *eq = strchr(s, '=');
        if (!eq) { log_error("config:%d: expected key=value", lineno); rc = -2; break; }
        *eq = '\0';
        char *key = trim(s);
        char *val = trim(eq + 1);
        strip_inline_comment(val);
        if (section[0] == '\0') { log_error("config:%d: key outside any section", lineno); rc = -2; break; }
        int kv = apply_kv(cfg, section, key, val, lineno);
        if (kv < 0) { rc = -2; break; }       /* 1 = unknown key: warned, continue */
        if (kv == RETIRED) retired[!strcmp(key, "alias") ? 0 : 1]++;
    }
    if (retired[0] || retired[1])
        log_info("config: passed over what the links have no more: %d alias line(s), %d linger_sec line(s)", retired[0], retired[1]);

    /* BrandMeister repeater/login id defaults to the radio_id with the standard
     * "01" hotspot SSID appended (e.g. 1234567 -> 123456701) unless pinned. */
    if (cfg->brandmeister.node_id == 0 && cfg->brandmeister.radio_id != 0)
        cfg->brandmeister.node_id = cfg->brandmeister.radio_id * 100u + 1u;

    fclose(f);
    return rc;
}

bool config_persist_key(const char *path, const char *section,
                        const char *key, const char *value)
{
    FILE *in = fopen(path, "r");
    if (!in) { log_error("config: persist: cannot read %s: %s", path, strerror(errno)); return false; }

    char tmp[300];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *out = fopen(tmp, "w");
    if (!out) { log_error("config: persist: cannot write %s: %s", tmp, strerror(errno)); fclose(in); return false; }

    char line[512], cur[64] = "";
    bool in_target = false, replaced = false, seen = false;
    size_t keylen = strlen(key);
    (void)cur;

    while (fgets(line, sizeof line, in)) {
        const char *t = line;
        while (*t == ' ' || *t == '\t') t++;            /* leading whitespace */
        if (*t == '[') {                                /* a section header */
            if (in_target && !replaced) { fprintf(out, "%s = %s\n", key, value); replaced = true; }
            char name[64] = ""; const char *e = strchr(t, ']');
            if (e && (size_t)(e - t - 1) < sizeof name) {
                size_t n = (size_t)(e - t - 1);
                memcpy(name, t + 1, n); name[n] = '\0';
            }
            in_target = (strcmp(name, section) == 0);
            if (in_target) seen = true;
            fputs(line, out);
            continue;
        }
        if (in_target && !replaced && *t != '#' && *t != ';' && strncmp(t, key, keylen) == 0) {
            const char *a = t + keylen;                 /* the key must be followed by '=' */
            while (*a == ' ' || *a == '\t') a++;
            if (*a == '=') { fprintf(out, "%s = %s\n", key, value); replaced = true; continue; }
        }
        fputs(line, out);
    }
    if (in_target && !replaced) { fprintf(out, "%s = %s\n", key, value); replaced = true; }
    if (!seen)                  { fprintf(out, "\n[%s]\n%s = %s\n", section, key, value); }

    fclose(in);
    if (fflush(out) != 0 || fsync(fileno(out)) != 0) {
        log_error("config: persist: flush %s: %s", tmp, strerror(errno));
        fclose(out); unlink(tmp); return false;
    }
    fclose(out);
    if (rename(tmp, path) != 0) {
        log_error("config: persist: rename -> %s: %s", path, strerror(errno));
        unlink(tmp); return false;
    }
    log_info("config: persisted [%s] %s = %s", section, key, value);
    return true;
}

int config_validate(const config_t *cfg, int require_radio)
{
    int ok = 0;

    if (cfg->node.callsign[0] == '\0' || !strcasecmp(cfg->node.callsign, "N0CALL")) {
        log_error("config: node.callsign must be set to your callsign"); ok = -1;
    }
    if (cfg->reflector[0].domain[0] == '\0' && cfg->reflector[0].host[0] == '\0') {
        log_error("config: reflector.domain or reflector.host must be set"); ok = -1;
    }
    if (cfg->reflector[0].port <= 0 || cfg->reflector[0].port > 65535) {
        log_error("config: invalid reflector.port %d", cfg->reflector[0].port); ok = -1;
    }
    if (cfg->reflector[0].auth_mode == AUTH_KEY && cfg->reflector[0].auth_key[0] == '\0') {
        log_error("config: auth_mode=authkey requires reflector.auth_key"); ok = -1;
    }
    /* Additional reflectors [reflector2..10] (optional): validate any configured.
     * A cert-auth extra needs its OWN state_dir (the primary's PKI dir is
     * per-node), else enrollment fails silently at runtime. */
    for (int i = 1; i < CFG_MAX_REFLECTORS; i++) {
        const reflector_config_t *r = config_reflector((config_t *)cfg, i);  /* read-only */
        if (!r || (!r->domain[0] && !r->host[0])) continue;   /* unconfigured */
        if (r->port <= 0 || r->port > 65535) {
            log_error("config: invalid reflector%d.port %d", i + 1, r->port); ok = -1;
        }
        if (r->auth_mode == AUTH_KEY && r->auth_key[0] == '\0') {
            log_error("config: reflector%d auth_mode=authkey requires auth_key", i + 1); ok = -1;
        }
        if (r->auth_mode == AUTH_CERT && r->state_dir[0] == '\0') {
            log_error("config: reflector%d auth_mode=cert requires its own state_dir", i + 1); ok = -1;
        }
        if (r->state_dir[0] && !strcmp(r->state_dir, cfg->reflector[0].state_dir)) {
            log_warn("config: reflector%d shares state_dir with [reflector] — cert PKI may collide", i + 1);
        }
    }
    if (cfg->audio.period_frames <= 0 || cfg->audio.buffer_periods < 2) {
        log_error("config: invalid audio period/buffer"); ok = -1;
    }
    if (cfg->audio.ti_input < -1 || cfg->audio.ti_input > 95) {
        log_error("config: ti_input is 0..95"); ok = -1;
    }
    if (cfg->audio.ti_lo_gain < 0 || cfg->audio.ti_lo_gain > TI_LO_GAIN_MAX) {
        log_error("config: ti_lo_gain is 0..%d (1 dB a step, %d is 0 dB)", TI_LO_GAIN_MAX, TI_LO_GAIN_0DB); ok = -1;
    }
    /* Neither is followed any more (levels_start()): whatever a file could say before, the program still starts with. */
    if (cfg->audio.ti_output < -1 || cfg->audio.ti_output > TI_OUTPUT_MAX ||
        cfg->audio.ti_output_max < 0 || cfg->audio.ti_output_max > TI_OUTPUT_MAX) {
        log_error("config: ti_output and ti_output_max are 0..%d", TI_OUTPUT_MAX); ok = -1;
    }
    /* written so that a value that is no number does not pass */
    if (!(cfg->audio.normalize_target_db >= -40.0f && cfg->audio.normalize_target_db <= -3.0f)) {
        log_error("config: normalize_target_db is -40..-3 (dBFS)"); ok = -1;
    }
    if (!(cfg->audio.normalize_max_gain_db >= 0.0f && cfg->audio.normalize_max_gain_db <= 40.0f)) {
        log_error("config: normalize_max_gain_db is 0..40"); ok = -1;
    }
    if (!(cfg->audio.tx_normalize_max_gain_db >= 0.0f && cfg->audio.tx_normalize_max_gain_db <= 40.0f)) {
        log_error("config: [tx] normalize_max_gain_db is 0..40"); ok = -1;
    }
    if (!(cfg->audio.tx_limit_db >= -30.0f && cfg->audio.tx_limit_db <= 0.0f)) {
        log_error("config: [tx] limit_db is -30..0 (dBFS; 0 is no ceiling)"); ok = -1;
    }
    if (require_radio && cfg->n_radios == 0) {
        log_error("config: no radios defined (and autodetect found none)"); ok = -1;
    }
    for (int i = 0; i < cfg->n_radios; i++) {
        const radio_config_t *r = &cfg->radios[i];
        if (r->bandwidth != 0 && r->bandwidth != 1) {
            log_error("config: radio '%s' bandwidth must be 0 or 1", r->name); ok = -1;
        }
        if (r->squelch < 0 || r->squelch > 8) {
            log_error("config: radio '%s' squelch must be 0..8", r->name); ok = -1;
        }
        if (r->volume < 1 || r->volume > 8) {
            log_error("config: radio '%s' volume must be 1..8", r->name); ok = -1;
        }
        if (r->ctcss_tx < 0 || r->ctcss_tx > 38 || r->ctcss_rx < 0 || r->ctcss_rx > 38) {
            log_error("config: radio '%s' CTCSS index must be 0..38", r->name); ok = -1;
        }
        /* SA818 bands: VHF 134-174 MHz or UHF 400-480 MHz (matches the range the
         * control API enforces on set_config). Guards a bad freq before it reaches
         * sa818_set_group() and silently kills RF. */
        #define SA818_BAND_OK(hz) (config_in_band(BAND_VHF, hz) || config_in_band(BAND_UHF, hz))
        if (!SA818_BAND_OK(r->freq_tx_hz) || !SA818_BAND_OK(r->freq_rx_hz)) {
            log_error("config: radio '%s' freq out of SA818 bands (tx=%.4f rx=%.4f MHz; valid 134-174 or 400-480)",
                      r->name, r->freq_tx_hz / 1e6, r->freq_rx_hz / 1e6); ok = -1;
        }
        #undef SA818_BAND_OK
    }
    if (cfg->brandmeister.enabled) {
        if (cfg->brandmeister.radio_id == 0) {
            log_error("config: brandmeister.radio_id must be set (your DMR id)"); ok = -1;
        }
        if (cfg->brandmeister.default_tg == 0) {
            log_error("config: brandmeister.default_tg must be a non-zero talkgroup"); ok = -1;
        }
    }
    return ok;
}
