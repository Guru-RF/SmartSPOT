/* SmartSPOT — smartspotd
 *
 * Phase 0 brought up the HAL (config, SA818, GPIO, 16 kHz full-duplex ALSA +
 * Opus). Phase 1 added the native SvxReflector v3 client. Phase 2 promotes the
 * RX<->network bridge into a proper engine FSM (engine.c) and adds RX replay
 * filtering + a post-TG-switch gate (jitter.c, inside the reflector).
 *
 * Modes:
 *   - default     : reflector bridge driven by the engine FSM (IDLE/RX/TX,
 *                   half-duplex, local user wins while the squelch is open).
 *   - --loopback  : Phase-0 "parrot" bench (no network).
 *   - --selftest  : refcrypto AES-128-GCM round-trip test, then exit.
 *
 * Radio index 0 is the hotspot radio.
 */
#include "config.h"
#include "log.h"
#include "util.h"
#include "radio.h"
#include "gpio.h"
#include "detect.h"
#include "audio.h"
#include "mixer.h"
#include "levels.h"
#include "radioctl.h"
#include "sa818.h"
#include "serial_worker.h"
#include "reflector.h"
#include "refcrypto.h"
#include "engine.h"
#include "control.h"
#include "announce.h"
#include "tg.h"
#include "bm/brandmeister.h"
#include "bm/talker.h"
#include "allstar/allstar.h"
#include "echolink/echolink.h"
#include "ysf/ysf.h"
#include "vocoder/vocoder.h"
#include "apply.h"
#include "standby.h"

#include <errno.h>
#include <getopt.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>
#include <assert.h>

#define DEFAULT_CONFIG     "/etc/smartspotd/smartspotd.conf"
#define RSSI_POLL_MS       300   /* while squelch is open: fast enough for a smooth RX S-meter */
#define LB_MAX_FRAMES      1000     /* ~20 s of 20 ms parrot buffer */
#define NET_IDLE_UNKEY_MS  700      /* engine: unkey TX if network goes quiet */
#define HOTSPOT_RADIO      0
#define LEAVE_MAX_SEC      20       /* ending to be started again takes no longer than this */

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int sig) { (void)sig; g_stop = 1; }

/* Execute an RF-confirmed power action. fork()+exec sudo systemctl (needs the
 * /etc/sudoers.d/smartspotd NOPASSWD grant). For restart, systemctl SIGTERMs
 * us and starts a fresh instance; reboot/poweroff take the host down. */
static void run_power_action(power_action_t a)
{
    const char *arg = a == PWR_REBOOT ? "reboot" : a == PWR_POWEROFF ? "poweroff" : "restart";
    log_info("main: executing power action -> systemctl %s", arg);
    pid_t pid = fork();
    if (pid == 0) {                 /* child: exec sudo systemctl <action> */
        if (a == PWR_RESTART)
            execl("/usr/bin/sudo", "sudo", "-n", "/usr/bin/systemctl",
                  "restart", "smartspotd", (char *)NULL);
        else
            execl("/usr/bin/sudo", "sudo", "-n", "/usr/bin/systemctl", arg, (char *)NULL);
        _exit(127);                 /* exec failed */
    }
    /* parent: don't wait — reboot/poweroff takes us down; restart SIGTERMs us */
}

/* --loopback parrot buffer (one per radio; heap-allocated only when enabled). */
typedef struct {
    uint8_t buf[LB_MAX_FRAMES][AH_MAX_OPUS];
    int     len[LB_MAX_FRAMES];
    int     count;
    int     play_idx;
    bool    playing;
    bool    warned_full;
} loopback_t;

static void derive_card(const char *dev, char *out, size_t cap)
{
    const char *colon = strchr(dev, ':');
    if (colon)
        snprintf(out, cap, "hw:%s", colon + 1);
    else
        snprintf(out, cap, "hw:0");
}

/* The band of each radio, and for one without a frequency of its own the channel
 * that goes with it. A frequency that is in the configuration stays, whatever the
 * band: when the two do not agree the log says so, and the Radio page. */
static void settle_bands(config_t *cfg, radio_band_t says)
{
    static const char *const WHY[] = {
        [BAND_BY_DEFAULT] = "nothing says another one", [BAND_BY_CHANNEL] = "its channel is",
        [BAND_BY_BOARD] = "the board says so", [BAND_BY_SETTING] = "the configuration says so"
    };
    for (int i = 0; i < cfg->n_radios; i++) {
        radio_config_t *r = &cfg->radios[i];
        band_source_t from;
        r->board_band = says;
        config_seed_channel(r);
        radio_band_t b = config_radio_band(r, &from);
        log_info("radio %d (%s): %s, %s; rx=%.4f tx=%.4f MHz", i, r->name, config_band_name(b), WHY[from],
                 r->freq_rx_hz / 1e6, r->freq_tx_hz / 1e6);
        if (!config_in_band(b, r->freq_rx_hz) || !config_in_band(b, r->freq_tx_hz))
            log_warn("radio %d (%s): that channel is not in %s. It stays as it is in the configuration: "
                     "correct the band or the channel on the Radio page", i, r->name, config_band_name(b));
        if (says != BAND_AUTO && says != b)
            log_warn("radio %d (%s): the board says %s", i, r->name, config_band_name(says));
    }
}

/* Build the runtime reflector_cfg_t from a [reflector*] block `r` (node-wide
 * identity/location come from cfg->node). */
static void build_reflector_cfg(const reflector_config_t *r, const config_t *cfg,
                                reflector_cfg_t *rc)
{
    memset(rc, 0, sizeof *rc);
    snprintf(rc->domain, sizeof rc->domain, "%s", r->domain);
    snprintf(rc->host, sizeof rc->host, "%s", r->host);
    rc->port = r->port;
    snprintf(rc->callsign, sizeof rc->callsign, "%s",
             r->username[0] ? r->username : cfg->node.callsign);
    snprintf(rc->auth_key, sizeof rc->auth_key, "%s", r->auth_key);
    rc->use_authkey = (r->auth_mode == AUTH_KEY);
    snprintf(rc->email, sizeof rc->email, "%s", cfg->node.cert_email);
    snprintf(rc->state_dir, sizeof rc->state_dir, "%s", r->state_dir);
    snprintf(rc->location, sizeof rc->location, "%s", cfg->node.location);
    snprintf(rc->sysop, sizeof rc->sysop, "%s",
             cfg->node.sysop[0] ? cfg->node.sysop : cfg->node.callsign);
    snprintf(rc->latitude, sizeof rc->latitude, "%s", cfg->node.latitude);
    snprintf(rc->longitude, sizeof rc->longitude, "%s", cfg->node.longitude);
    snprintf(rc->locator, sizeof rc->locator, "%s", cfg->node.locator);
    rc->default_tg = r->default_tg;
    rc->n_monitor = tg_parse_list(r->monitor_tgs,
                                  rc->monitor_tgs, REFLECTOR_MAX_MONITOR);
    rc->tcp_heartbeat_ms = r->tcp_heartbeat_ms;
    rc->udp_heartbeat_ms = r->udp_heartbeat_ms;
    rc->reconnect_max_ms = r->reconnect_max_ms;
}

/* Map the DTMF slots to links by [slots]: at the start, and again when saved slots
 * are taken over while the daemon runs (apply.h). */
static void map_slots(const config_t *cfg, engine_link_t *links, int n_links, int slot_link[10])
{
    for (int i = 0; i < n_links; i++) links[i].priority = 0;
    for (int d = 0; d < 10; d++) {
        const slot_def_t *s = &cfg->slots[d];
        int nth = s->type == SLOT_SVXLINK ? s->refl_index
                : s->type == SLOT_DSTAR   ? s->dstar_index
                : s->type == SLOT_FUSION  ? s->ysf_index : 0;
        slot_link[d] = -1;
        for (int i = 0; i < n_links && s->type != SLOT_EMPTY; i++)
            if (links[i].type == s->type && links[i].index == nth) slot_link[d] = i;
        if (slot_link[d] >= 0) links[slot_link[d]].priority = s->priority;
    }
}

static void usage(const char *argv0)
{
    fprintf(stderr,
        "Usage: %s [-c config] [-v] [-L] [-T] [-C] [-V] [-h]\n"
        "  -c <path>   config file (default %s)\n"
        "  -v          verbose (repeat for debug)\n"
        "  -L          loopback/parrot bench mode (no network)\n"
        "  -T          run the refcrypto self-test and exit\n"
        "  -C          read the config, say whether this program starts with it, and exit\n"
        "              (nothing else is touched; exit 0 = it does)\n"
        "  -V          check the digital-voice vocoder the config selects and exit\n"
        "              (loads + tests the software plugin; no radio, audio, serial\n"
        "              port or network is touched; exit 0 = receive and transmit ok)\n"
        "  -N          reflector-only mode: connect + enroll cert, no radio/audio\n"
        "  -h          this help\n", argv0, DEFAULT_CONFIG);
}

/* Would anybody be cut off now (standby.h)? What engine_busy() says, but for a message
 * that only waits: that a link was lost is said when the talkgroup is not in use any
 * more, and until then that is "announcing" there, however long it takes. A message that
 * is on the air, in the queue or being made (aw) does not wait. */
static const char *cut_off(engine_t *eng, radio_mgr_t *mgr, ann_worker_t *aw, uint64_t now_ms)
{
    const char *busy = engine_busy(eng, now_ms);
    const radio_state_t *r = radio_mgr_state(mgr, HOTSPOT_RADIO);
    bool on_air = radio_tx_pending(mgr, HOTSPOT_RADIO) > 0 || (r && (r->ptt || r->carrier || r->tx_audio));
    bool waits  = busy && !strcmp(busy, "announcing") && engine_quiet(eng) && !ann_worker_busy(aw) && !on_air;
    return waits ? NULL : busy;
}

int main(int argc, char **argv)
{
    const char *cfgpath = DEFAULT_CONFIG;
    int verbosity = 0;
    bool loopback_flag = false;
    bool selftest_flag = false;
    bool no_radio_flag = false;
    bool voccheck_flag = false;
    bool confcheck_flag = false;
    int opt;
    while ((opt = getopt(argc, argv, "c:vLTNVCh")) != -1) {
        switch (opt) {
        case 'C': confcheck_flag = true; break;
        case 'V': voccheck_flag = true; break;
        case 'c': cfgpath = optarg; break;
        case 'v': verbosity++; break;
        case 'L': loopback_flag = true; break;
        case 'T': selftest_flag = true; break;
        case 'N': no_radio_flag = true; break;
        case 'h': usage(argv[0]); return 0;
        default:  usage(argv[0]); return 2;
        }
    }
    log_set_level(verbosity >= 2 ? LOG_DEBUG : LOG_INFO);

    if (selftest_flag)
        return refcrypto_selftest() == 0 ? 0 : 1;

    signal(SIGINT,  on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);

    gpio_t          *gpio = NULL;
    audio_t         *audio = NULL;
    serial_worker_t *sw = NULL;
    radio_mgr_t     *mgr = NULL;
    reflector_t     *refls[CFG_MAX_REFLECTORS] = {0};
    brandmeister_t  *bm  = NULL;
    allstar_t       *as  = NULL;
    dstar_t         *ds[CFG_MAX_DSTAR]  = {0};   /* [dstar], [dstar2]..[dstar10] */
    echolink_t      *el  = NULL;
    ysf_t           *y[CFG_MAX_YSF]     = {0};   /* [fusion], [fusion2]..[fusion10] */
    char             ds_name[CFG_MAX_DSTAR][12]; /* persistent link .name ("dstar"/"dstarN") */
    char             y_name[CFG_MAX_YSF][12];
    vocoder_t       *voc = NULL;   /* AMBE vocoder shared by BrandMeister, D-STAR, Fusion */
    engine_t        *eng = NULL;
    ann_worker_t    *aw = NULL;
    control_t       *ctrl = NULL;
    radioctl_t      *rctl = NULL;
    engine_link_t    links[ENGINE_MAX_LINKS] = {0};   /* link table (normal mode) */
    int              n_links = 0;
    int              slot_link[10];
    int              link_evt_fd[ENGINE_MAX_LINKS], link_aud_fd[ENGINE_MAX_LINKS];
    sa818_t         *devs[CFG_MAX_RADIOS] = { 0 };
    bool             devs_owned_by_sw = false;
    loopback_t      *lb[CFG_MAX_RADIOS] = { 0 };
    apply_t         *app = NULL;
    standby_t       *sb = NULL;
    bool             again = false;                  /* end, to be started with the saved links */
    int              rc = 1;

    /* ---- config ---- */
    if (!loopback_flag && !voccheck_flag && !confcheck_flag && !no_radio_flag) {
        app = apply_new(getenv(APPLY_ENV), getenv("RUNTIME_DIRECTORY"));   /* before the file is read */
        sb  = standby_new(STANDBY_REQUEST, getenv("RUNTIME_DIRECTORY"), mono_ms());
    }
    config_t cfg;
    config_defaults(&cfg);
    if (config_load(&cfg, cfgpath) != 0) {
        log_error("failed to load config %s", cfgpath);
        return 1;
    }
    int lvl = log_level_from_name(cfg.log_level);
    log_set_level(lvl >= 0 ? (log_level_t)lvl : LOG_INFO);
    if (verbosity >= 2)      log_set_level(LOG_DEBUG);
    else if (verbosity == 1) log_set_level(LOG_INFO);

    bool loopback      = loopback_flag || cfg.audio.loopback;
    bool use_reflector = !loopback;
    if (loopback) { apply_free(app); app = NULL; }   /* no links to take over */
    apply_loaded(app, &cfg);                         /* as it was read: what follows fills things in */

    /* Config check (-C): what is asked before somebody restarts a hotspot that
     * runs. The same as a saved change of the links has to pass (apply.c). */
    if (confcheck_flag) {
        bool ok = config_validate(&cfg, 0 /* the radios are looked for at a start */) == 0;
        printf("smartspotd %s: this program %s with %s\n", AH_VERSION, ok ? "starts" : "does NOT start", cfgpath);
        return ok ? 0 : 1;
    }

    /* Vocoder check (-V): what a normal start would do with [vocoder], and
     * nothing else — no GPIO, radio, sound card, serial port or socket. */
    if (voccheck_flag) {
        log_info("smartspotd %s: vocoder check, config %s", AH_VERSION, cfgpath);
        return vocoder_selfcheck(&cfg.vocoder);
    }

    /* Reflector-only mode: validate the SvxReflector protocol against the live
     * server (SRV -> TCP -> TLS -> cert enrollment -> auth -> UDP) with no
     * radio/audio hardware. Useful for connectivity + cert-enrollment checks. */
    if (no_radio_flag) {
        if (config_validate(&cfg, 0 /* no radio required */) != 0)
            return 1;
        reflector_cfg_t rcfg;
        build_reflector_cfg(config_reflector(&cfg, 0), &cfg, &rcfg);
        reflector_t *r = reflector_new(&rcfg);
        if (!r || reflector_start(r) != 0) {
            log_error("reflector failed to start");
            return 1;
        }
        log_info("reflector-only mode: %s -> %s (no radio/audio)", cfg.node.callsign,
                 cfg.reflector[0].domain[0] ? cfg.reflector[0].domain : cfg.reflector[0].host);
        int evt = reflector_event_fd(r), aud = reflector_rx_audio_fd(r);
        while (!g_stop) {
            struct pollfd p[2] = {
                { evt, POLLIN, 0 },
                { aud, POLLIN, 0 },
            };
            if (poll(p, 2, 500) < 0 && errno != EINTR) break;
            reflector_event_t ev;
            while (reflector_get_event(r, &ev) == 0) {
                const char *t = ev.type == RE_CONNECTED    ? "CONNECTED"
                              : ev.type == RE_DISCONNECTED  ? "DISCONNECTED"
                              : ev.type == RE_TALKER_START  ? "TALKER_START"
                              : ev.type == RE_REQUEST_QSY   ? "REQUEST_QSY"
                                                            : "TALKER_STOP";
                log_info("reflector event: %s tg=%u cs=%s", t, ev.tg, ev.callsign);
            }
            uint8_t pkt[AH_MAX_OPUS];
            int cnt = 0;
            while (reflector_rx_audio_pop(r, pkt, sizeof pkt) > 0) cnt++;
            if (cnt) log_debug("reflector: %d net audio frame(s) received (discarded)", cnt);
        }
        reflector_stop(r);
        reflector_free(r);
        log_info("reflector-only mode exiting");
        return 0;
    }

    /* ---- GPIO + radios ---- */
    /* Detect the Pi and resolve the 40-pin header GPIO chip (Pi 5 = a
     * different gpiochip than Zero 2W / Pi 4) unless the config names one. */
    char model[96];
    log_info("board: %s", detect_pi_model(model, sizeof model));
    const char *chip = cfg.gpio.chip;
    char chipbuf[64];
    if (chip[0] == '\0' || !strcmp(chip, "auto")) {
        if (gpio_detect_header_chip(chipbuf, sizeof chipbuf) == 0) {
            chip = chipbuf;
            log_info("gpio: auto-detected header chip %s", chip);
        } else {
            chip = "/dev/gpiochip0";
            log_warn("gpio: header auto-detect failed; falling back to %s", chip);
        }
    }
    gpio = gpio_open(chip);
    if (!gpio)
        return 1;

    /* What the board says of itself; of that the band is used, the rest is for the log (detect.h). Which
     * codec is on it comes first: a board of revision 6 has other straps than one with the WM8960. */
    char card[72];   /* "hw:" + up to a 64-char device suffix */
    derive_card(cfg.audio.alsa_device, card, sizeof card);
    const codec_t codec = levels_codec(card);
    board_straps_t straps;
    char straps_text[200];
    detect_straps(gpio, &cfg.gpio, codec == CODEC_TI3204, &straps);
    log_info("straps: %s", detect_straps_text(&straps, &cfg.gpio, straps_text, sizeof straps_text));

    /* No [radio.*] in the configuration: one mono radio. The chip shapes the audio
     * on all boards (SETFILTER all enabled, the default in radio_defaults), but
     * while software CTCSS is in use (config_module_filter). */
    if (cfg.n_radios == 0) {
        config_add_default_radio(&cfg, "main", AUDIO_CH_MONO);
        log_info("autodetect: no [radio.*] in the configuration: one mono radio");
    }
    settle_bands(&cfg, straps.band);    /* before config_validate(): it looks at the channel */
    if (config_validate(&cfg, 1 /* radio required */) != 0)
        goto done;

    /* ---- WM8960 raw-audio mixer ---- */
    /* A previous #09# input auto-tune may have persisted a capture gain. */
    {
        char tpath[300];
        util_state_path(cfg.reflector[0].state_dir, "capture_pct", tpath, sizeof tpath);
        FILE *tf = fopen(tpath, "r");
        if (tf) {
            int v;
            if (fscanf(tf, "%d", &v) == 1 && v >= 0 && v <= 100) {
                cfg.audio.capture_pct = v;
                log_info("audio: capture gain %d%% (from auto-tune state)", v);
            }
            fclose(tf);
        }
    }
    log_info("audio: codec %s on %s", levels_codec_name(codec), card);
    /* TX drive (WM8960 Headphone -> SA818): wide needs more deviation than
     * narrow. headphone_pct = -1 ("auto") picks 81% wide / 77% narrow from the
     * primary radio's bandwidth; an explicit 0..100 overrides. */
    int headphone = cfg.audio.headphone_pct;
    if (headphone < 0) {
        int bw = (cfg.n_radios > 0) ? cfg.radios[0].bandwidth : 0;
        headphone = levels_wm_auto(bw);
        if (codec != CODEC_TI3204) log_info("audio: TX drive (headphone) auto = %d%% (%s)", headphone,
                 bw ? "wide" : "narrow");
    }
    if (codec == CODEC_TI3204) {
        /* None of the WM8960's controls is there. The codec's own set-up has given it
         * its route; its levels are what this configuration says. */
        levels_start(card, codec, &cfg);
    } else {
        mixer_apply_raw_audio(card, headphone, cfg.audio.capture_pct);
    }
    cfg.audio.gain_lost = !radioctl_recover(&cfg, card, codec); /* a calibration that this program did not live to end */

    /* ---- SA818 devices: open + fixed programming ---- */
    for (int i = 0; i < cfg.n_radios; i++) {
        radio_config_t *r = &cfg.radios[i];
        devs[i] = sa818_open(r->serial_port, SA818_DEFAULT_BAUD);
        if (!devs[i]) {
            log_error("radio %d (%s): cannot open %s", i, r->name, r->serial_port);
            goto done;
        }
        /* With [ctcss] software (the default) the module gets no tone of its own, either way: this program adds
         * the tone to what it transmits and finds it in what it receives (ctcss.h). While there is a tone to make or
         * to find, the module passes the audio flat (config_module_filter()) and emphasis.h does what its filters did. */
        bool soft = config_ctcss_soft(&cfg, i);
        if (soft && (r->ctcss_tx || r->ctcss_rx))
            log_info("radio %d (%s): CTCSS in software: the module is programmed without a tone, and %s Hz is made and looked for here",
                     i, r->name, sa818_ctcss_str(config_ctcss_tone(&cfg, i)));
        if (sa818_set_group(devs[i], r->bandwidth, r->freq_tx_hz, r->freq_rx_hz,
                            soft ? 0 : r->ctcss_tx, soft ? 0 : r->ctcss_rx, r->squelch) != 0) {
            /* A rejected/out-of-band channel leaves RF dead — fail loudly rather
             * than run on with a silent DMOSETGROUP error. (Out-of-band freqs are
             * caught earlier by config_validate; this catches module/comms faults.) */
            log_error("radio %d (%s): SA818 programming failed (tx=%.4f rx=%.4f MHz) — RF would be dead",
                      i, r->name, r->freq_tx_hz / 1e6, r->freq_rx_hz / 1e6);
            goto done;
        }
        module_filter_t f = config_module_filter(&cfg, i);
        if (config_ctcss_in_use(&cfg, i))
            log_info("radio %d (%s): software CTCSS is in use: the module's emphasis, high-pass and low-pass are bypassed%s",
                     i, r->name, loopback ? "" : ", and the voice gets its emphasis here");   /* the loopback: as it came in */
        sa818_set_filter(devs[i], f.emphasis, f.highpass, f.lowpass);
        sa818_set_volume(devs[i], r->volume);
    }

    /* ---- GPIO PTT/COS per radio ---- */
    for (int i = 0; i < cfg.n_radios; i++) {
        radio_config_t *r = &cfg.radios[i];
        gpio_ptt_init(gpio, i, (unsigned)r->ptt_line, r->ptt_active_low);
        if (r->cos_line >= 0)
            gpio_cos_init(gpio, i, (unsigned)r->cos_line, r->cos_active_low);
    }

    /* ---- audio engine ---- */
    audio_layout_t layout = { .n_radios = cfg.n_radios };
    for (int i = 0; i < cfg.n_radios; i++) {
        layout.channel[i] = cfg.radios[i].audio_channel;
        layout.gate[i]    = cfg.radios[i].rx_gate;
    }
    layout.dtmf_enabled = use_reflector && cfg.dtmf.enabled;
    layout.voice_gate   = use_reflector && cfg.audio.voice_gate;
    layout.normalize    = use_reflector && cfg.audio.normalize;   /* the loopback goes on the air: as it came in */
    layout.ctcss_level_db = cfg.ctcss.level_db;
    layout.ctcss_announce_level_db = cfg.ctcss.announce_level_db;
    layout.subaudio = cfg.subaudio.enable;
    layout.subaudio_level_db = cfg.subaudio.level_db;
    layout.subaudio_input = cfg.subaudio.input;
    audio = audio_new(&cfg.audio, &layout);
    if (!audio || audio_start(audio) != 0) {
        log_error("audio engine failed to start");
        goto done;
    }

    /* ---- serial worker ---- */
    sw = serial_worker_new();
    if (!sw)
        goto done;
    for (int i = 0; i < cfg.n_radios; i++)
        serial_worker_attach(sw, (uint8_t)i, devs[i]);
    devs_owned_by_sw = true;
    if (serial_worker_run(sw) != 0)
        goto done;

    /* ---- radio manager ---- */
    mgr = radio_mgr_new(&cfg, gpio, audio, sw, devs);
    if (!mgr)
        goto done;

    if (loopback) {
        for (int i = 0; i < cfg.n_radios; i++) {
            lb[i] = calloc(1, sizeof *lb[i]);
            if (!lb[i]) { log_error("loopback: out of memory"); goto done; }
            radio_set_net_level(mgr, i, false);     /* the loopback goes on the air: as it came in */
        }
    }

    /* ---- vocoder: who codes AMBE for the digital backends. Created only when a
     * digital backend is enabled. The DVSI stick is attached below by the first
     * backend that needs it; a software plugin is loaded only if [vocoder] asks
     * for one (see docs/VOCODER.md). The analog backends never touch it. ---- */
    {
        bool any_dv = cfg.brandmeister.enabled;
        for (int i = 0; i < CFG_MAX_DSTAR && !any_dv; i++) any_dv = cfg.dstar[i].enabled;
        for (int i = 0; i < CFG_MAX_YSF && !any_dv; i++)   any_dv = cfg.ysf[i].enabled;
        if (any_dv) {
            voc = vocoder_new(&cfg.vocoder);
            if (!voc) { log_error("vocoder: out of memory"); goto done; }
        }
    }

    /* ---- BrandMeister (DMR): gate activation on a usable AMBE+2 vocoder ---- */
    if (cfg.brandmeister.enabled) {
        /* Hardware: ambe_device "" or "auto" => auto-detect (and remember the
         * serial across boots in a state file); an explicit path is used as the
         * first hint but we still fall back to scanning if it has moved. Nothing
         * is probed when [vocoder] does not list hardware. The ONE stick is a
         * shared owner (D-STAR and Fusion reuse it below). */
        char statepath[256] = "";
        util_state_path(cfg.reflector[0].state_dir, "ambe_device", statepath, sizeof statepath);
        vocoder_autoattach(voc, "brandmeister", brandmeister_ambe_find,
                           cfg.brandmeister.ambe_device, sizeof cfg.brandmeister.ambe_device,
                           cfg.brandmeister.ambe_baud,
                           cfg.dstar[0].noise_suppress ? 1 : 0, statepath);

        if (vocoder_backend_ready(voc, VOCODER_AMBE2, "brandmeister", "BrandMeister")) {
            log_info("brandmeister: radio_id %u, node %u, callsign '%s', default TG %u",
                     cfg.brandmeister.radio_id, cfg.brandmeister.node_id,
                     cfg.brandmeister.callsign, cfg.brandmeister.default_tg);
            /* BM login callsign: explicit, else [node] callsign, -suffix stripped. */
            if (cfg.brandmeister.callsign[0] == '\0') {
                snprintf(cfg.brandmeister.callsign, sizeof cfg.brandmeister.callsign,
                         "%s", cfg.node.callsign);
                char *dash = strchr(cfg.brandmeister.callsign, '-');
                if (dash) *dash = '\0';
            }
            if (cfg.brandmeister.user_db[0]) {   /* DMR id -> callsign for the logs */
                int nu = talker_db_load(cfg.brandmeister.user_db);   /* any cached copy, now */
                if (nu > 0)
                    log_info("brandmeister: loaded %d DMR users from %s", nu, cfg.brandmeister.user_db);
                else
                    log_info("brandmeister: no cached user_db at %s — fetching in the background; "
                             "logs show DMR id until it lands", cfg.brandmeister.user_db);
                /* refresh / first-fetch off the init path so the radio never waits on curl */
                talker_db_refresh_async(cfg.brandmeister.user_db_url, cfg.brandmeister.user_db,
                                        cfg.brandmeister.user_db_refresh_days);
            }
            bm = brandmeister_new(&cfg.brandmeister, &cfg.audio,
                                  cfg.radios[HOTSPOT_RADIO].freq_tx_hz, voc);
            if (!bm || brandmeister_start(bm) != 0) {
                log_warn("brandmeister: client init failed — BrandMeister disabled");
                if (bm) { brandmeister_free(bm); bm = NULL; }
                cfg.brandmeister.enabled = false;
            }
        } else {
            cfg.brandmeister.enabled = false;
        }
    }

    if (cfg.allstar.enabled) {
        if (cfg.allstar.node == 0) {
            log_warn("allstar: enabled but node = 0 — AllStarLink disabled");
            cfg.allstar.enabled = false;
        } else {
            const char *ascall = cfg.allstar.callsign[0] ? cfg.allstar.callsign
                                                         : cfg.node.callsign;
            log_info("allstar: registering node %u as %s on %s:%d",
                     cfg.allstar.node, ascall,
                     cfg.allstar.register_host, cfg.allstar.register_port);
            as = allstar_new(&cfg.allstar, &cfg.audio, ascall);
            if (!as || allstar_start(as) != 0) {
                log_warn("allstar: client init failed — AllStarLink disabled");
                if (as) { allstar_free(as); as = NULL; }
                cfg.allstar.enabled = false;
            }
        }
    }

    /* ---- D-STAR backends [dstar], [dstar2]..[dstar10] — all use the node's
     * vocoder. On hardware that is the one DVstick shared with BrandMeister (the
     * shared owner mode-switches DMR<->D-STAR per active over): the first
     * enabled instance detects + opens the stick if BrandMeister has not
     * already; the rest reuse the open owner. */
    for (int i = 0; i < CFG_MAX_DSTAR; i++) {
        dstar_config_t *dc = config_dstar(&cfg, i);
        if (!dc || !dc->enabled) continue;
        char tag[12];
        if (i == 0) snprintf(tag, sizeof tag, "dstar");
        else        snprintf(tag, sizeof tag, "dstar%d", i + 1);
        if (dc->callsign[0] == '\0') {   /* default to [node] callsign */
            snprintf(dc->callsign, sizeof dc->callsign, "%s", cfg.node.callsign);
            char *dash = strchr(dc->callsign, '-');
            if (dash) *dash = '\0';
        }
        vocoder_autoattach(voc, tag, brandmeister_ambe_find,
                           dc->ambe_device, sizeof dc->ambe_device, dc->ambe_baud,
                           dc->noise_suppress ? 1 : 0, NULL);
        if (!vocoder_backend_ready(voc, VOCODER_DSTAR, tag, "D-STAR")) {
            dc->enabled = false;
        } else if (dc->host[0] == '\0') {
            log_warn("%s: enabled but no host set — disabled", tag);
            dc->enabled = false;
        } else {
            log_info("%s: %s module %c as %s",
                     tag, dc->reflector, dc->module, dc->callsign);
            ds[i] = dstar_new(dc, &cfg.audio, voc);
            if (!ds[i] || dstar_start(ds[i]) != 0) {
                log_warn("%s: client init failed — D-STAR disabled", tag);
                if (ds[i]) { dstar_free(ds[i]); ds[i] = NULL; }
                dc->enabled = false;
            }
        }
    }

    if (cfg.echolink.enabled) {
        const char *elcall = cfg.echolink.callsign[0] ? cfg.echolink.callsign
                                                       : cfg.node.callsign;
        if (!elcall || !elcall[0]) {
            log_warn("echolink: no callsign — EchoLink disabled");
            cfg.echolink.enabled = false;
        } else {
            log_info("echolink: %s on %s (audio UDP %d / control %d)", elcall,
                     cfg.echolink.directory_host, cfg.echolink.bind_port, cfg.echolink.bind_port + 1);
            el = echolink_new(&cfg.echolink, &cfg.audio, elcall);
            if (!el || echolink_start(el) != 0) {
                log_warn("echolink: client init failed — EchoLink disabled");
                if (el) { echolink_free(el); el = NULL; }
                cfg.echolink.enabled = false;
            }
        }
    }

    /* ---- Fusion/YSF backends [fusion], [fusion2]..[fusion10] — use the node's
     * vocoder (YSF DN voice is AMBE+2, same as DMR). On hardware that is the one
     * DVstick shared with BrandMeister + D-STAR, mode-switched per over; reuse
     * the open owner if any. */
    for (int i = 0; i < CFG_MAX_YSF; i++) {
        ysf_config_t *yc = config_ysf(&cfg, i);
        if (!yc || !yc->enabled) continue;
        char tag[12];
        if (i == 0) snprintf(tag, sizeof tag, "ysf");
        else        snprintf(tag, sizeof tag, "ysf%d", i + 1);
        if (yc->callsign[0] == '\0') {     /* default to [node] callsign */
            snprintf(yc->callsign, sizeof yc->callsign, "%s", cfg.node.callsign);
            char *dash = strchr(yc->callsign, '-');
            if (dash) *dash = '\0';
        }
        if (yc->name[0] == '\0') {         /* announce alias = host's leading label */
            snprintf(yc->name, sizeof yc->name, "%.31s", yc->host);
            char *dot = strchr(yc->name, '.'); if (dot) *dot = '\0';
        }
        {
            char ydev[sizeof yc->ambe_device];     /* the found path is not kept for Fusion */
            snprintf(ydev, sizeof ydev, "%s", yc->ambe_device);
            vocoder_autoattach(voc, tag, brandmeister_ambe_find,
                               ydev, sizeof ydev, yc->ambe_baud, 0, NULL);
        }
        if (!vocoder_backend_ready(voc, VOCODER_AMBE2, tag, "Fusion")) {
            yc->enabled = false;
        } else if (yc->host[0] == '\0') {
            log_warn("%s: enabled but no host set — disabled", tag);
            yc->enabled = false;
        } else {
            log_info("%s: %s DG-ID %u as %s",
                     tag, yc->host, yc->default_tg, yc->callsign);
            y[i] = ysf_new(yc, &cfg.audio, voc);
            if (!y[i] || ysf_start(y[i]) != 0) {
                log_warn("%s: client init failed — Fusion disabled", tag);
                if (y[i]) { ysf_free(y[i]); y[i] = NULL; }
                yc->enabled = false;
            }
        }
    }

    if (voc)
        vocoder_log_routes(voc);   /* who codes what, now that every backend has had its say */

    /* ---- reflector clients + link table + engine FSM ---- */
    if (use_reflector) {
        /* Create every configured svxlink reflector ([reflector], [reflector2]..).
         * link 0 is the primary reflector — the engine's "home" link. */
        for (int i = 0; i < CFG_MAX_REFLECTORS && n_links < ENGINE_MAX_LINKS; i++) {
            reflector_config_t *rc_in = config_reflector(&cfg, i);
            if (!rc_in || (!rc_in->domain[0] && !rc_in->host[0])) continue;  /* unconfigured */
            reflector_cfg_t rcfg;
            build_reflector_cfg(rc_in, &cfg, &rcfg);
            refls[i] = reflector_new(&rcfg);
            if (!refls[i] || reflector_start(refls[i]) != 0) {
                log_error("reflector %d (%s) failed to start", i,
                          rc_in->domain[0] ? rc_in->domain : rc_in->host);
                if (refls[i]) { reflector_free(refls[i]); refls[i] = NULL; }
                if (i == 0) goto done;          /* the primary reflector is required */
                continue;
            }
            links[n_links] = (engine_link_t){
                .type = SLOT_SVXLINK, .index = i, .refl = refls[i],
                .default_tg = rc_in->default_tg,
                .name = rc_in->domain[0] ? rc_in->domain : rc_in->host,
                .label = rc_in->name,    /* spoken indicative name ("Belgium"/"UK") */
            };
            /* per-TG priority from the reflector's monitor_tgs '+' markers */
            {
                uint32_t ids[64]; int8_t pr[64];
                int np = tg_parse_list_prio(rc_in->monitor_tgs, ids, pr, 64);
                engine_link_t *Lk = &links[n_links];
                for (int k = 0; k < np && Lk->n_tg_prio < ENGINE_MAX_PRIO_TGS; k++)
                    if (pr[k] > 0) {
                        Lk->tg_prio[Lk->n_tg_prio].tg   = ids[k];
                        Lk->tg_prio[Lk->n_tg_prio].prio = pr[k];
                        Lk->n_tg_prio++;
                        log_info("svxlink: TG %u priority +%d on %s", ids[k], pr[k], Lk->name);
                    }
            }
            n_links++;
        }
        if (bm && n_links < ENGINE_MAX_LINKS) {
            links[n_links] = (engine_link_t){
                .type = SLOT_BRANDMEISTER, .bm = bm,
                .default_tg = cfg.brandmeister.default_tg, .name = "brandmeister",
            };
            /* per-TG priority from BrandMeister monitor_tgs '+' markers (cross-protocol) */
            {
                uint32_t ids[64]; int8_t pr[64];
                int np = tg_parse_list_prio(cfg.brandmeister.monitor_tgs, ids, pr, 64);
                engine_link_t *Lk = &links[n_links];
                for (int k = 0; k < np && Lk->n_tg_prio < ENGINE_MAX_PRIO_TGS; k++)
                    if (pr[k] > 0) {
                        Lk->tg_prio[Lk->n_tg_prio].tg   = ids[k];
                        Lk->tg_prio[Lk->n_tg_prio].prio = pr[k];
                        Lk->n_tg_prio++;
                        log_info("brandmeister: TG %u priority +%d", ids[k], pr[k]);
                    }
            }
            n_links++;
        }
        if (as && n_links < ENGINE_MAX_LINKS) {
            links[n_links] = (engine_link_t){
                .type = SLOT_ALLSTAR, .allstar = as,
                .default_tg = cfg.allstar.default_node, .name = "allstar",
            };
            n_links++;
        }
        for (int i = 0; i < CFG_MAX_DSTAR && n_links < ENGINE_MAX_LINKS; i++) {
            if (!ds[i]) continue;
            dstar_config_t *dc = config_dstar(&cfg, i);
            if (i == 0) snprintf(ds_name[i], sizeof ds_name[i], "dstar");
            else        snprintf(ds_name[i], sizeof ds_name[i], "dstar%d", i + 1);
            links[n_links] = (engine_link_t){
                .type = SLOT_DSTAR, .index = i, .dstar = ds[i],
                .default_tg = dc->default_tg, .name = ds_name[i], .label = dc->reflector,
            };
            n_links++;
        }
        if (el && n_links < ENGINE_MAX_LINKS) {
            links[n_links] = (engine_link_t){
                .type = SLOT_ECHOLINK, .echolink = el,
                .default_tg = cfg.echolink.default_node, .name = "echolink",
            };
            n_links++;
        }
        for (int i = 0; i < CFG_MAX_YSF && n_links < ENGINE_MAX_LINKS; i++) {
            if (!y[i]) continue;
            ysf_config_t *yc = config_ysf(&cfg, i);
            if (i == 0) snprintf(y_name[i], sizeof y_name[i], "fusion");
            else        snprintf(y_name[i], sizeof y_name[i], "fusion%d", i + 1);
            links[n_links] = (engine_link_t){
                .type = SLOT_FUSION, .index = i, .ysf = y[i],
                .default_tg = yc->default_tg, .name = y_name[i], .label = yc->name,
            };
            n_links++;
        }

        map_slots(&cfg, links, n_links, slot_link);

        if (cfg.audio.announce_mode == ANNOUNCE_VOICE) {
            announce_voice_config(cfg.audio.tts_cmd, cfg.reflector[0].state_dir);
            aw = ann_worker_new();   /* NULL falls back to CW announcements */
        }
        const apply_note_t *was = apply_resumed(app);   /* started again for saved links */
        eng = engine_new(mgr, links, n_links, slot_link, HOTSPOT_RADIO,
                         NET_IDLE_UNKEY_MS, &cfg, aw, was != NULL || standby_held(sb));
        if (!eng)
            goto done;
        if (standby_held(sb)) engine_set_cal(eng, true);    /* started while the unit goes down (standby.h): not a word, and nothing begins */
        if (cfg.node.default_slot >= 0 && cfg.node.default_slot <= 9) {
            int hl = slot_link[cfg.node.default_slot];
            if (hl >= 0) engine_set_home(eng, hl, cfg.node.default_select);
            else log_warn("config: default_call slot %d is not mapped in [slots]",
                          cfg.node.default_slot);
        }
        if (was) engine_resume(eng, was);
        ctrl = control_new(&cfg, eng, audio);   /* [control] JSON API; NULL if disabled/bind-fail */
        if (cfg.control.enabled && !ctrl)
            log_warn("control: API server disabled (bind '%s' failed)", cfg.control.bind);
        control_set_radio(ctrl, mgr);           /* for who talks from there in place of the radio (remote.h) */
        rctl = radioctl_new(RADIOCTL_PATH, &cfg, mgr, eng, card, codec);
        radioctl_set_control(rctl, ctrl);       /* where somebody who is signed in may listen */
        if (cfg.audio.gain_lost && !rctl) {         /* nobody would hold back what comes in at that gain */
            log_error("the input gain of a calibration could not be taken back, and there is no radio socket");
            goto done;
        }
        /* seed the engine with the current squelch level */
        const radio_state_t *st0 = radio_mgr_state(mgr, HOTSPOT_RADIO);
        if (st0 && st0->cos_open)
            engine_on_cos(eng, true);
    }

    log_info("smartspotd ready: %d radio(s), %d Hz, mode=%s",
             cfg.n_radios, cfg.audio.sample_rate,
             loopback ? "loopback" : "reflector");

    uint64_t last_rssi_ms = 0;
    int audio_fd  = audio_rx_fd(audio);
    int serial_fd = serial_worker_result_fd(sw);
    for (int i = 0; i < n_links; i++) {
        engine_link_t *L = &links[i];
        if (L->type == SLOT_SVXLINK) {
            link_evt_fd[i] = reflector_event_fd(L->refl);
            link_aud_fd[i] = reflector_rx_audio_fd(L->refl);
        } else if (L->type == SLOT_BRANDMEISTER) {
            link_evt_fd[i] = brandmeister_event_fd(L->bm);
            link_aud_fd[i] = brandmeister_rx_audio_fd(L->bm);
        } else if (L->type == SLOT_DSTAR) {
            link_evt_fd[i] = dstar_event_fd(L->dstar);
            link_aud_fd[i] = dstar_rx_audio_fd(L->dstar);
        } else if (L->type == SLOT_ECHOLINK) {
            link_evt_fd[i] = echolink_event_fd(L->echolink);
            link_aud_fd[i] = echolink_rx_audio_fd(L->echolink);
        } else if (L->type == SLOT_FUSION) {
            link_evt_fd[i] = ysf_event_fd(L->ysf);
            link_aud_fd[i] = ysf_rx_audio_fd(L->ysf);
        } else {
            link_evt_fd[i] = allstar_event_fd(L->allstar);
            link_aud_fd[i] = allstar_rx_audio_fd(L->allstar);
        }
    }
    int digit_fd    = eng ? audio_digit_fd(audio) : -1;   /* -1 if DTMF disabled */
    int ann_fd      = aw ? ann_worker_fd(aw) : -1;        /* -1 if no voice worker */

    /* ================= main event loop ================= */
    while (!g_stop) {
        struct pollfd pfd[2 * ENGINE_MAX_LINKS + CFG_MAX_RADIOS + 6 + CONTROL_MAX_CLIENTS + RADIOCTL_MAX_FDS];
        int   pmap[2 * ENGINE_MAX_LINKS + CFG_MAX_RADIOS + 6 + CONTROL_MAX_CLIENTS + RADIOCTL_MAX_FDS];
        int   nfd = 0;
        enum { K_SERIAL = -2, K_AUDIO = -3, K_DIGIT = -6, K_ANN = -7, K_CTRL = -8, K_RCTL = -9,
               K_COS_BASE = 1000, K_LINK_EVT_BASE = 2000, K_LINK_AUD_BASE = 3000,
               K_CTRL_CLIENT_BASE = 4000 };

        /* Order matters: COS edges are polled BEFORE audio/network so that
         * within one wakeup a squelch edge is applied first — the engine
         * enters RX before radio frames are forwarded, and network audio is
         * dropped the instant the local user keys up. */
        pfd[nfd].fd = serial_fd; pfd[nfd].events = POLLIN; pmap[nfd] = K_SERIAL; nfd++;
        for (int i = 0; i < cfg.n_radios; i++) {
            int cfd = gpio_cos_fd(gpio, i);
            if (cfd >= 0) {
                pfd[nfd].fd = cfd; pfd[nfd].events = POLLIN | POLLPRI;
                pmap[nfd] = K_COS_BASE + i; nfd++;
            }
        }
        if (digit_fd >= 0) {
            pfd[nfd].fd = digit_fd; pfd[nfd].events = POLLIN; pmap[nfd] = K_DIGIT; nfd++;
        }
        if (ann_fd >= 0) {
            pfd[nfd].fd = ann_fd; pfd[nfd].events = POLLIN; pmap[nfd] = K_ANN; nfd++;
        }
        pfd[nfd].fd = audio_fd;  pfd[nfd].events = POLLIN; pmap[nfd] = K_AUDIO;  nfd++;
        for (int i = 0; i < n_links; i++) {
            pfd[nfd].fd = link_evt_fd[i]; pfd[nfd].events = POLLIN; pmap[nfd] = K_LINK_EVT_BASE + i; nfd++;
            pfd[nfd].fd = link_aud_fd[i]; pfd[nfd].events = POLLIN; pmap[nfd] = K_LINK_AUD_BASE + i; nfd++;
        }

        /* control API: the listen fd + current client fds (rebuilt each iteration). */
        int cfds[CONTROL_MAX_CLIENTS]; bool cww[CONTROL_MAX_CLIENTS]; int ncc = 0;
        if (ctrl) {
            int lfd = control_listen_fd(ctrl);
            if (lfd >= 0) { pfd[nfd].fd = lfd; pfd[nfd].events = POLLIN; pmap[nfd] = K_CTRL; nfd++; }
            ncc = control_client_fds(ctrl, cfds, cww);
            for (int c = 0; c < ncc; c++) {
                pfd[nfd].fd = cfds[c];
                pfd[nfd].events = (short)(POLLIN | (cww[c] ? POLLOUT : 0));
                pmap[nfd] = K_CTRL_CLIENT_BASE + c; nfd++;
            }
        }

        if (rctl) {
            struct pollfd rf[RADIOCTL_MAX_FDS];
            int nr = radioctl_fds(rctl, rf);
            for (int i = 0; i < nr; i++) { pfd[nfd] = rf[i]; pmap[nfd] = K_RCTL; nfd++; }
        }

        int next_tick = radio_tick(mgr, mono_ms());
        int timeout = (next_tick >= 0 && next_tick < 200) ? (next_tick < 5 ? 5 : next_tick) : 200;
        if (eng && engine_state(eng) == ENG_TX) timeout = timeout < 100 ? timeout : 100;
        /* While announcing, poll often so the clip-done check drops PTT promptly. */
        if (eng && (engine_state(eng) == ENG_ANNOUNCE || engine_state(eng) == ENG_TEST)) timeout = timeout < 30 ? timeout : 30;
        /* While the parrot replays, poll often so the TX ring is refilled in time. */
        if (eng && engine_state(eng) == ENG_PARROT) timeout = timeout < 40 ? timeout : 40;
        if (loopback) {
            for (int i = 0; i < cfg.n_radios; i++)
                if (lb[i] && lb[i]->playing) { timeout = timeout < 15 ? timeout : 15; break; }
        }
        /* A control client with pending output: poll soon so we flush its backlog. */
        for (int c = 0; c < ncc; c++) if (cww[c]) { timeout = timeout < 50 ? timeout : 50; break; }
        /* Somebody looks at the audio meter, listens, or talks from there: not longer than its next reading or block of
         * sound takes. */
        int meter_ms = control_wait_ms(ctrl, mono_ms());
        if (meter_ms >= 0 && meter_ms < timeout) timeout = meter_ms;

        assert(nfd <= (int)(sizeof pfd / sizeof pfd[0]));   /* tripwire: bump the array size if this fires */
        int pr = poll(pfd, (nfds_t)nfd, timeout);
        if (pr < 0) {
            if (errno == EINTR) continue;
            log_error("poll: %s", strerror(errno));
            break;
        }

        uint64_t now = mono_ms();
        radio_tick(mgr, now);
        if (eng) engine_tick(eng, now);
        if (ctrl) control_tick(ctrl, now);
        if (rctl) radioctl_tick(rctl, now);
        if (eng) {                      /* RF-confirmed power action came due */
            power_action_t pa = engine_take_power_action(eng);
            if (pa != PWR_NONE) run_power_action(pa);
        }

        if (now - last_rssi_ms > RSSI_POLL_MS) {
            last_rssi_ms = now;
            for (int i = 0; i < cfg.n_radios; i++) {
                /* RSSI only means something while a signal is being received;
                 * polling it with the squelch closed just reads the noise floor
                 * and spams the log + the serial link. */
                const radio_state_t *rst = radio_mgr_state(mgr, i);
                if (rst && rst->cos_open)
                    radio_request_rssi(mgr, i);
            }
        }

        for (int k = 0; k < nfd; k++) {
            if (!pfd[k].revents)
                continue;
            int kind = pmap[k];

            if (kind == K_SERIAL) {
                sw_result_t res;
                while (serial_worker_get_result(sw, &res) == 0) {
                    radio_on_serial_result(mgr, &res);
                    if (rctl) radioctl_on_serial_result(rctl, &res);
                    if (res.type == SW_RSSI && res.status == 0)
                        log_debug("radio %u: RSSI %d", res.radio_idx, res.rssi);
                    /* Not an answer that was still under way when the squelch closed: nothing would take it back.
                     * When the module does not answer, there is no reading: not the last one for ever. */
                    if (ctrl && (int)res.radio_idx == HOTSPOT_RADIO && radio_rssi_now(mgr, &res))
                        control_push_rssi(ctrl, res.radio_idx, res.status == 0 ? res.rssi : -1, true);
                }
            } else if (kind == K_AUDIO) {
                uint64_t drain;
                while (read(audio_fd, &drain, sizeof drain) > 0) { /* clear */ }
                for (int i = 0; i < cfg.n_radios; i++) {
                    uint8_t pkt[AH_MAX_OPUS];
                    uint8_t gen = 0;
                    int n;
                    while ((n = radio_pop_rx_audio(mgr, i, pkt, sizeof pkt, &gen)) > 0) {
                        if (lb[i] && !lb[i]->playing) {
                            if (lb[i]->count < LB_MAX_FRAMES) {
                                memcpy(lb[i]->buf[lb[i]->count], pkt, (size_t)n);
                                lb[i]->len[lb[i]->count] = n;
                                lb[i]->count++;
                            } else if (!lb[i]->warned_full) {
                                log_warn("radio %d: loopback buffer full", i);
                                lb[i]->warned_full = true;
                            }
                        } else if (eng && i == HOTSPOT_RADIO) {
                            /* An operator's over (remote.h) keys no transmitter, so the receiver is not muted for it: what
                             * it gives meanwhile, noise or the end of a local over, is no part of theirs. */
                            if (!control_remote_keyed(ctrl))
                                engine_on_radio_rx(eng, pkt, n, gen);
                            control_on_radio_rx(ctrl, pkt, n);
                        }
                    }
                }
            } else if (kind == K_DIGIT) {
                uint64_t drain;
                while (read(digit_fd, &drain, sizeof drain) > 0) { /* clear */ }
                int ridx; char dg;
                while (audio_digit_pop(audio, &ridx, &dg) == 0)
                    if (ridx == HOTSPOT_RADIO && !control_remote_keyed(ctrl)) engine_on_digit(eng, dg);     /* nor is a digit */
            } else if (kind == K_ANN) {
                uint64_t drain;
                while (read(ann_fd, &drain, sizeof drain) > 0) { /* clear */ }
                int ridx, n, tag; int16_t *pcm;
                while (ann_worker_take(aw, &ridx, &pcm, &n, &tag) == 0) {
                    if (eng && ridx == HOTSPOT_RADIO) engine_on_announce_clip(eng, pcm, n, tag);
                    else free(pcm);
                }
            } else if (kind >= K_LINK_AUD_BASE && kind < K_LINK_AUD_BASE + n_links) {
                int li = kind - K_LINK_AUD_BASE;
                engine_link_t *L = &links[li];
                uint8_t pkt[AH_MAX_OPUS];
                int n;
                if (L->type == SLOT_SVXLINK) {
                    while ((n = reflector_rx_audio_pop(L->refl, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                } else if (L->type == SLOT_BRANDMEISTER) {
                    uint64_t ed; while (read(link_aud_fd[li], &ed, sizeof ed) > 0) {}
                    while ((n = brandmeister_rx_audio_pop(L->bm, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                } else if (L->type == SLOT_DSTAR) {
                    uint64_t ed; while (read(link_aud_fd[li], &ed, sizeof ed) > 0) {}
                    while ((n = dstar_rx_audio_pop(L->dstar, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                } else if (L->type == SLOT_ECHOLINK) {
                    uint64_t ed; while (read(link_aud_fd[li], &ed, sizeof ed) > 0) {}
                    while ((n = echolink_rx_audio_pop(L->echolink, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                } else if (L->type == SLOT_FUSION) {
                    uint64_t ed; while (read(link_aud_fd[li], &ed, sizeof ed) > 0) {}
                    while ((n = ysf_rx_audio_pop(L->ysf, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                } else {
                    uint64_t ed; while (read(link_aud_fd[li], &ed, sizeof ed) > 0) {}
                    while ((n = allstar_rx_audio_pop(L->allstar, pkt, sizeof pkt)) > 0)
                        engine_on_net_audio(eng, pkt, n, li);
                }
            } else if (kind >= K_LINK_EVT_BASE && kind < K_LINK_EVT_BASE + n_links) {
                int li = kind - K_LINK_EVT_BASE;
                engine_link_t *L = &links[li];
                if (L->type == SLOT_SVXLINK) {
                    reflector_event_t ev;
                    while (reflector_get_event(L->refl, &ev) == 0)
                        engine_on_reflector_event(eng, &ev, li);
                } else if (L->type == SLOT_BRANDMEISTER) {
                    uint64_t ed; while (read(link_evt_fd[li], &ed, sizeof ed) > 0) {}  /* clear eventfd */
                    bm_event_t bev;
                    while (brandmeister_get_event(L->bm, &bev) == 0) {
                        if (bev.type == BM_TALKER_START) {
                            log_info("brandmeister: talker %s%s%u -> TG %u",
                                     bev.call[0] ? bev.call : "", bev.call[0] ? " " : "",
                                     bev.src, bev.dst);
                            if (eng) {   /* radioid callsign + name -> EV_TALKER; set even when
                                          * empty so an unknown DMR id clears the last talker */
                                engine_set_link_call(eng, li, bev.call);
                                engine_set_link_name(eng, li, bev.name);
                                engine_set_link_dmr(eng, li, bev.src);   /* and its DMR id: no alias yet */
                                engine_on_net_stream(eng, li);           /* a new stream: its level starts afresh */
                            }
                            if (eng) engine_on_net_talker(eng, li, bev.dst);
                        } else if (bev.type == BM_TALKER_ALIAS) {
                            /* the engine takes it only for the talker it was told of last on this link */
                            if (eng && engine_set_link_alias(eng, li, bev.src, bev.alias))
                                log_info("brandmeister: talker %u says it is \"%s\"", bev.src, bev.alias);
                        } else if (bev.type == BM_CONNECTED) {
                            log_info("brandmeister: link up");
                            if (eng) engine_on_net_status(eng, li, true);
                        } else if (bev.type == BM_DISCONNECTED) {
                            log_info("brandmeister: link down");
                            if (eng) engine_on_net_status(eng, li, false);
                        }
                    }
                } else if (L->type == SLOT_DSTAR) {
                    uint64_t ed; while (read(link_evt_fd[li], &ed, sizeof ed) > 0) {}  /* clear eventfd */
                    dstar_event_t dev;
                    while (dstar_get_event(L->dstar, &dev) == 0) {
                        if (dev.type == DS_TALKER_START) {
                            log_info("dstar: talker %s%smodule %c",
                                     dev.call[0] ? dev.call : "", dev.call[0] ? " " : "",
                                     dstar_module_letter(dev.dst));
                            if (eng) engine_set_link_call(eng, li, dev.call);  /* MY1 -> EV_TALKER callsign (clears if empty) */
                            if (eng) engine_on_net_stream(eng, li);            /* a new stream: its level starts afresh */
                            if (eng) engine_on_net_talker(eng, li, dev.dst);
                        } else if (dev.type == DS_CONNECTED) {
                            log_info("dstar: link up");
                            if (eng) engine_on_net_status(eng, li, true);
                        } else if (dev.type == DS_DISCONNECTED) {
                            log_info("dstar: link down");
                            if (eng) engine_on_net_status(eng, li, false);
                        }
                    }
                } else if (L->type == SLOT_ECHOLINK) {
                    uint64_t ed; while (read(link_evt_fd[li], &ed, sizeof ed) > 0) {}  /* clear eventfd */
                    echolink_event_t eev;
                    while (echolink_get_event(L->echolink, &eev) == 0) {
                        if (eng && eev.call[0]) engine_set_link_call(eng, li, eev.call);
                        if (eev.type == EL_TALKER_START) {
                            log_info("echolink: talker %s%snode %u",
                                     eev.call[0] ? eev.call : "", eev.call[0] ? " " : "",
                                     eev.node);
                            if (eng) engine_on_net_talker(eng, li, eev.node);
                        } else if (eev.type == EL_CONNECTED) {
                            log_info("echolink: QSO up (%s)", eev.call[0] ? eev.call : "?");
                            if (eng) engine_on_net_status(eng, li, true);
                        } else if (eev.type == EL_DISCONNECTED) {
                            log_info("echolink: QSO down");
                            if (eng) engine_on_net_status(eng, li, false);
                        } else if (eev.type == EL_CALL_REJECT) {
                            if (eng) engine_on_call_reject(eng, li, eev.node, eev.code);
                        } else if (eev.type == EL_UNMONITORABLE) {
                            log_info("echolink: %s unmonitorable (drops too fast) — stopping",
                                     eev.call[0] ? eev.call : "node");
                            if (eng) engine_on_unmonitorable(eng, li, eev.node, eev.call);
                        }
                    }
                } else if (L->type == SLOT_FUSION) {
                    uint64_t ed; while (read(link_evt_fd[li], &ed, sizeof ed) > 0) {}  /* clear eventfd */
                    ysf_event_t yev;
                    while (ysf_get_event(L->ysf, &yev) == 0) {
                        if (yev.type == YSF_TALKER_START) {
                            log_info("ysf: talker %s%sTG %u",
                                     yev.call[0] ? yev.call : "", yev.call[0] ? " " : "", yev.dst);
                            if (eng) engine_set_link_call(eng, li, yev.call);  /* YSFD SRC -> EV_TALKER callsign (clears if empty) */
                            if (eng) engine_on_net_stream(eng, li);            /* a new stream: its level starts afresh */
                            if (eng) engine_on_net_talker(eng, li, yev.dst);
                        } else if (yev.type == YSF_CONNECTED) {
                            log_info("ysf: link up");
                            if (eng) engine_on_net_status(eng, li, true);
                        } else if (yev.type == YSF_DISCONNECTED) {
                            log_info("ysf: link down");
                            if (eng) engine_on_net_status(eng, li, false);
                        }
                    }
                } else {   /* SLOT_ALLSTAR */
                    uint64_t ed; while (read(link_evt_fd[li], &ed, sizeof ed) > 0) {}  /* clear eventfd */
                    allstar_event_t aev;
                    while (allstar_get_event(L->allstar, &aev) == 0) {
                        if (aev.type == AS_TALKER_START) {
                            log_info("allstar: talker %s%snode %u",
                                     aev.call[0] ? aev.call : "", aev.call[0] ? " " : "",
                                     aev.node);
                            if (eng && aev.call[0]) engine_set_link_call(eng, li, aev.call);  /* empty until an ASL-DB lookup lands */
                            if (eng) engine_on_net_talker(eng, li, aev.node);
                        } else if (aev.type == AS_CONNECTED) {
                            log_info("allstar: link up");
                            if (eng) engine_on_net_status(eng, li, true);
                        } else if (aev.type == AS_DISCONNECTED) {
                            log_info("allstar: link down");
                            if (eng) engine_on_net_status(eng, li, false);
                        } else if (aev.type == AS_CALL_REJECT) {
                            if (eng) engine_on_call_reject(eng, li, aev.node, aev.code);
                        }
                    }
                }
            } else if (kind >= K_COS_BASE && kind < K_LINK_EVT_BASE) {
                int i = kind - K_COS_BASE;
                if (radio_on_cos_event(mgr, i)) {
                    const radio_state_t *st = radio_mgr_state(mgr, i);
                    bool open = st && st->cos_open;
                    log_info("radio %d: squelch %s", i, open ? "OPEN" : "closed");

                    if (eng && i == HOTSPOT_RADIO)
                        engine_on_cos(eng, open);

                    /* Drive the RX S-meter to empty the instant the squelch
                     * closes — no more RSSI samples arrive until it reopens. */
                    if (ctrl && i == HOTSPOT_RADIO && !open)
                        control_push_rssi(ctrl, i, -1, false);

                    if (lb[i] && !open && !lb[i]->playing && lb[i]->count > 0) {
                        log_info("radio %d: parrot — replaying %d frames", i, lb[i]->count);
                        lb[i]->playing  = true;
                        lb[i]->play_idx = 0;
                        lb[i]->warned_full = false;
                        radio_ptt(mgr, i, true);
                    }
                }
            } else if (kind == K_RCTL) {
                radioctl_on_ready(rctl, pfd[k].fd);
            } else if (kind == K_CTRL) {
                control_on_accept(ctrl);
            } else if (kind >= K_CTRL_CLIENT_BASE && kind < K_CTRL_CLIENT_BASE + CONTROL_MAX_CLIENTS) {
                int cfd = pfd[k].fd;   /* by value: robust to a client removed earlier this sweep */
                if (pfd[k].revents & (POLLIN | POLLHUP | POLLERR)) control_on_client_readable(ctrl, cfd);
                if (pfd[k].revents & POLLOUT)                       control_on_client_writable(ctrl, cfd);
            }
        }

        /* loopback playback pacing */
        if (loopback) {
            for (int i = 0; i < cfg.n_radios; i++) {
                loopback_t *p = lb[i];
                if (!p || !p->playing)
                    continue;
                while (p->play_idx < p->count &&
                       radio_push_tx_audio(mgr, i, p->buf[p->play_idx], p->len[p->play_idx]) == 0)
                    p->play_idx++;
                if (p->play_idx >= p->count && audio_tx_pending(audio, i) <= 0) {
                    radio_ptt(mgr, i, false);
                    p->playing = false;
                    p->count = 0;
                    p->play_idx = 0;
                    log_info("radio %d: parrot — playback done", i);
                }
            }
        }

        /* Saved links (apply.h), when everything of this turn has been dealt with: what
         * engine_busy() says is how things are now, and the squelch is read once more. */
        if (app && eng) {
            now = mono_ms();
            apply_todo_t todo = apply_tick(app, &cfg, engine_busy(eng, now), now);
            if (todo == APPLY_TABLES) {
                map_slots(&cfg, links, n_links, slot_link);
                engine_set_slots(eng, links, slot_link);
                control_push_state(ctrl);
            } else if (todo == APPLY_LEAVE && !gpio_cos_read(gpio, HOTSPOT_RADIO)) {
                apply_note_t sel;
                engine_selection(eng, &sel);
                if (apply_leave(app, &sel)) { again = true; break; }
            }
        }

        /* The unit is about to go down (standby.h): judged here for the same reason. */
        if (sb && eng) {
            now = mono_ms();
            bool held = standby_held(sb);
            if (standby_asks(sb, now))
                standby_judge(sb, gpio_cos_read(gpio, HOTSPOT_RADIO) ? "receiving" : cut_off(eng, mgr, aw, now), now);
            if (standby_held(sb)) engine_set_cal(eng, true);        /* every turn: nothing else opens it meanwhile */
            else if (held)        engine_set_cal(eng, cfg.audio.gain_lost);     /* (radioctl.c keeps it closed for that) */
        }
    }

    rc = again ? APPLY_EXIT : 0;
    log_info("smartspotd shutting down%s", again ? ": it starts again with the saved links" : "");
    if (again) alarm(LEAVE_MAX_SEC);      /* a thread that hangs does not keep the hotspot off the air */

done:
    gpio_ptt_all_off(gpio);         /* first: nobody counts a tail any more, and the links take their time to close */
    if (rctl) radioctl_free(rctl);  /* ends an output test, if one runs */
    if (ctrl) control_free(ctrl);   /* detaches the engine event cb; closes API sockets */
    for (int i = 0; i < CFG_MAX_REFLECTORS; i++)
        if (refls[i]) reflector_stop(refls[i]);
    if (bm)
        brandmeister_stop(bm);
    if (as)
        allstar_stop(as);
    for (int i = 0; i < CFG_MAX_DSTAR; i++)
        if (ds[i]) dstar_stop(ds[i]);
    for (int i = 0; i < CFG_MAX_YSF; i++)
        if (y[i]) ysf_stop(y[i]);
    if (el)
        echolink_stop(el);
    if (eng)
        engine_free(eng);
    if (aw)
        ann_worker_free(aw);
    for (int i = 0; i < CFG_MAX_RADIOS; i++)
        free(lb[i]);
    for (int i = 0; i < CFG_MAX_REFLECTORS; i++)
        if (refls[i]) reflector_free(refls[i]);
    if (bm)
        brandmeister_free(bm);
    if (as)
        allstar_free(as);
    for (int i = 0; i < CFG_MAX_DSTAR; i++)
        if (ds[i]) dstar_free(ds[i]);
    for (int i = 0; i < CFG_MAX_YSF; i++)
        if (y[i]) ysf_free(y[i]);
    if (el)
        echolink_free(el);
    if (voc)                          /* after all AMBE users are stopped + freed */
        vocoder_free(voc);
    if (mgr)
        radio_mgr_free(mgr);
    if (sw)
        serial_worker_free(sw);
    if (!devs_owned_by_sw)
        for (int i = 0; i < CFG_MAX_RADIOS; i++)
            if (devs[i]) sa818_close(devs[i]);
    if (audio)
        audio_free(audio);
    if (gpio)
        gpio_close(gpio);
    apply_free(app);
    standby_free(sb);
    return rc;
}
