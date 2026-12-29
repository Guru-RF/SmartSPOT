/* SmartSPOT — configuration model + INI-style parser.
 *
 * Sections: [reflector] [node] [audio] [gpio] [radio.NAME] [dtmf] [ctcss] [control]
 * [log]. See config/smartspotd.conf.example and ARCHITECTURE.md §11 for the
 * authoritative key list.
 */
#ifndef SMARTSPOT_CONFIG_H
#define SMARTSPOT_CONFIG_H

#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>

#define CFG_MAX_RADIOS     4
#define CFG_MAX_DTMF_CODES 16
#define CFG_MAX_REFLECTORS 10   /* [reflector] .. [reflector10] */
#define CFG_MAX_DSTAR      10   /* [dstar]     .. [dstar10]     */
#define CFG_MAX_YSF        10   /* [fusion]    .. [fusion10]    */

typedef enum { AUDIO_CH_LEFT = 0, AUDIO_CH_RIGHT = 1, AUDIO_CH_MONO = 2 } audio_channel_t;
typedef enum { RX_GATE_COS = 0, RX_GATE_CONTINUOUS = 1 } rx_gate_t;
typedef enum { AUTH_CERT = 0, AUTH_KEY = 1 } auth_mode_t;
typedef enum { OPUS_APP_VOIP = 0, OPUS_APP_AUDIO = 1 } opus_app_t;
typedef enum { EMPH_SOFTWARE = 0, EMPH_CHIP = 1 } emphasis_domain_t;
typedef enum { ANNOUNCE_VOICE = 0, ANNOUNCE_CW = 1 } announce_mode_t;
/* Radio band. As a setting (band = ...): AUTO = nobody has said it, and
 * config_radio_band() finds it. As what a board says of itself: AUTO = nothing. */
typedef enum { BAND_AUTO = 0, BAND_VHF = 1, BAND_UHF = 2 } radio_band_t;
/* ... and what says the one that is in use */
typedef enum { BAND_BY_DEFAULT = 0, BAND_BY_CHANNEL, BAND_BY_BOARD, BAND_BY_SETTING } band_source_t;
/* DTMF slot -> backend kind (see [slots] / [[multilink-dtmf-slots]]) */
typedef enum { SLOT_EMPTY = 0, SLOT_SVXLINK, SLOT_BRANDMEISTER, SLOT_ALLSTAR, SLOT_DSTAR, SLOT_ECHOLINK, SLOT_FUSION } slot_type_t;

typedef struct {
    char            name[32];
    char            serial_port[96];
    audio_channel_t audio_channel;

    int  ptt_line;          /* GPIO line offset for PTT output            */
    bool ptt_active_low;    /* true: drive LOW to transmit (matches !16)  */
    int  cos_line;          /* GPIO line offset for COS/squelch input     */
    bool cos_active_low;    /* true: LOW means receiver open              */

    int  tx_delay_ms;       /* PTT-assert -> start TX audio               */
    int  tx_tail_ms;        /* stop TX audio -> PTT-deassert              */
    rx_gate_t rx_gate;      /* COS-gated or continuous ("raw") streaming  */

    /* Fixed channel programmed into the SA818 at startup (no runtime change). */
    radio_band_t band;      /* the owner's setting; the one in use: config_radio_band() */
    radio_band_t board_band; /* not in the file: what the board says (detect.h) */
    bool     freq_tx_explicit; /* this one is in the config: never seeded by the band */
    bool     freq_rx_explicit;
    uint32_t freq_tx_hz;
    uint32_t freq_rx_hz;
    uint32_t freq_min_hz;   /* what the Radio page may set it to, when the owner */
    uint32_t freq_max_hz;   /*   gave limits (0 = none: config_radio_bounds)     */
    int  bandwidth;         /* 0 = narrow (12.5k), 1 = wide (25k)         */
    int  ctcss_tx;          /* CTCSS table index 0..38 (0 = none)         */
    int  ctcss_rx;
    int  squelch;           /* 0..8                                       */
    int  volume;            /* 1..8                                       */
    int  filter_emphasis;   /* SETFILTER: 0 = enable, 1 = disable         */
    int  filter_highpass;   /* (config_module_filter(): what is sent)     */
    int  filter_lowpass;

    /* What the RX S-meter is read for (dashboard display only; the SA818 RSSI is a
     * raw, uncalibrated 0..255 magnitude). Dummy load (NoTenna2, low power): real
     * signals sit in a narrow high RSSI band, so [lo..hi] spans the useful
     * 100mW..5W range with `hi` = S9+40 (top). External antenna: web/app.js has
     * the scale of a TailChaser simplex station (79 = S1, 100 = S9+60), and lo and
     * hi are kept for the dummy load. Set at run time by radioctl.c and control.c. */
    bool smeter_notenna2;   /* true (default): dummy load; false: external antenna */
    int  smeter_rssi_lo;    /* RSSI at the bottom of the scale (100mW => 79)      */
    int  smeter_rssi_hi;    /* RSSI mapped to S9+40 (5W => 100)                    */
} radio_config_t;

/* What the links had of their own and have no more. Aliases (alias = <number> [label], on EchoLink <code> <callsign>
 * [label]): a button on the dashboard's Buttons tab goes to a talkgroup, module, room or station instead. And, but for
 * SvxLink and AllStar, a linger_sec: how long a selection stays is linger_sec in [node], for every link, and nothing read
 * theirs any more. Such a line that is still in a file is read by nothing (config.c), and the setup service takes it out
 * (image/setup/smartspot_setup/retire.py). */

typedef struct {
    char        domain[128];        /* SRV _svxreflector._tcp.<domain>      */
    char        host[256];          /* static fallback "host:port,host:port"*/
    int         port;               /* TCP control + UDP audio              */
    auth_mode_t auth_mode;          /* cert | authkey                       */
    char        auth_key[128];      /* used only when auth_mode = authkey   */
    char        username[32];       /* login callsign ("" = [node] callsign);
                                     * authkey username (e.g. N0CALL-T)       */
    char        name[24];           /* spoken indicative name (e.g. "Belgium",
                                     * "UK") for announces; "" => generic "SVX" */
    uint32_t    default_tg;         /* selected TG at boot (0 = park)       */
    char        monitor_tgs[256];   /* raw "8++,23+,50"; parsed by tg.c     */
    int         proto_major;
    int         proto_minor;
    char        state_dir[256];     /* PKI / cert storage                   */
    int         tcp_heartbeat_ms;
    int         udp_heartbeat_ms;
    int         reconnect_max_ms;
} reflector_config_t;

/* A DTMF slot (digit 0-9): which backend `*<digit><tg/node>#` selects. For
 * SLOT_SVXLINK, refl_index picks the reflector (0 = [reflector], 1 = [reflector2]
 * ...). priority = number of '+' in config (higher interrupts a lower link
 * mid-over unless the channel is locked). type == SLOT_EMPTY => unused digit. */
typedef struct {
    slot_type_t type;
    int         refl_index;    /* which svxlink reflector (svxlink2.. => 1..)   */
    int         ysf_index;     /* which Fusion backend (fusion2 => 1, else 0)   */
    int         dstar_index;   /* which D-STAR backend (dstar2 => 1, else 0)    */
    int         priority;
} slot_def_t;

typedef struct {
    char callsign[32];              /* cert CN + MsgAuthResponse            */
    char sysop[32];
    char location[64];
    char latitude[24];              /* POSIX decimal string; empty = unset  */
    char longitude[24];
    char locator[16];               /* maidenhead grid                      */
    char cert_email[96];            /* CSR email SAN                        */
    bool announce_remote_call;
    int      default_slot;          /* boot home: DTMF slot 0-9 (default_call); -1 = link 0 */
    uint32_t default_select;        /* boot home TG/node for default_slot                   */
    int      linger_sec;            /* TG/link switching: hold a followed/selected TG this
                                     * long (line-wide) before reverting to home + resuming
                                     * monitoring; 0 = no hold (pure follow). Default 10.
                                     * On the dashboard: Links -> Settings, 0 to LINGER_MAX_SEC */
} node_config_t;
#define LINGER_MAX_SEC 3600

/* The transmit level of the TLV320AIC3204 is made by two controls, each in its own steps, and always on both channels:
 * "PCM Playback Volume", half a dB a step: the converter's digital volume. It stays at TI_OUTPUT_STEP. Above 0 dB what comes
 * at full scale is clipped in the converter: that distorts, and makes it hardly any wider on the air.
 * "LO Driver Gain Volume", 1 dB a step from -6 dB: the analog driver of the line-out behind it. This is the level that is
 * set (ti_lo_gain), up to TI_LO_GAIN_MAX of the codec's 35: an end, and no advice. Past it the radio module compresses and
 * the deviation goes up no further, and voice is overdriven at that end already (docs/ARCHITECTURE.md). 0 dB is the default. */
#define TI_OUTPUT_0DB  127
#define TI_OUTPUT_STEP 125      /* -1.0 dB */
#define TI_OUTPUT_MAX  145      /* the highest that a file from before ti_lo_gain may say: it still starts */
#define TI_LO_GAIN_0DB 6
#define TI_LO_GAIN_MAX 18       /* +12 dB */

typedef struct {
    char       alsa_device[64];
    int        sample_rate;
    int        period_frames;
    int        buffer_periods;
    int        opus_bitrate;
    opus_app_t opus_application;    /* audio | voip (match reflector codec) */
    int        opus_complexity;
    int        headphone_pct;       /* WM8960 DAC -> radio                  */
    int        capture_pct;         /* WM8960 radio -> ADC                  */
    emphasis_domain_t emphasis_domain;  /* software | chip: read, and used by nothing.
                                     * Whose the emphasis is: config_module_filter() */
    bool       tx_filter_chain;     /* hpf300/lpf3000/deesser/.../comp      */
    bool       loopback;            /* Phase-0 bench aid: echo RX -> TX     */
    bool       voice_gate;          /* RF -> network only from where a voice is
                                     * heard in an over (voicegate.h); default on */
    bool       normalize;           /* RF -> network: every over at the same speech level (rxnorm.h); default on */
    float      normalize_target_db; /* ... this one, dBFS RMS                            */
    float      normalize_max_gain_db;   /* ... and a weak station turned up by this at most  */
    int        ti_input;            /* TLV320AIC3204: PGA Level Volume, steps of 0.5 dB; -1 = leave as it is */
    int        ti_lo_gain;          /* TLV320AIC3204: LO Driver Gain Volume, steps of 1 dB: the transmit level */
    int        ti_output;           /* TLV320AIC3204: PCM Playback Volume, steps of 0.5 dB: TI_OUTPUT_STEP. A file that
                                     * says another one is started with, and not followed (levels_start()) */
    int        ti_output_max;       /* read, and used by nothing: how far ti_output went before there was ti_lo_gain */
    bool       gain_lost;           /* no key: the codec has kept the gain of a calibration (radioctl_recover()) */
    bool       output_test;         /* the Radio page may key the transmitter for a test tone; default on    */
    bool       output_test_set;     /* not a setting: the file says output_test (on or off). Left out, the   */
                                    /* pages offer the test only on the unit's own network (image/README.md) */
    announce_mode_t announce_mode;  /* voice | cw (Morse)                   */
    char       tts_cmd[256];        /* voice TTS command template ("" => pico2wave);
                                     * {wav}=output, {text}=text (else stdin)   */
    int        announce_lead_ms;    /* silence prepended to an announcement so the
                                     * RF/squelch is up before speech (don't clip
                                     * the first word) — in addition to tx_delay  */
    /* --- audio polish (mirror SVXConnect-OSX): tame dead repeater openings --- */
    bool       roger_beep;          /* 800 Hz courtesy beep after a network over     */
    int        roger_beep_min_ms;   /* ...only if the over lasted at least this long  */
    bool       auto_duck;           /* VAD-gate non-speech network audio down to      */
    int        auto_duck_pct;       /*    auto_duck_pct % so dead openings stay quiet  */
    int        output_delay_ms;     /* delay decoded audio: look-ahead for duck/trim   */
    int        trim_end_ms;         /* trim tail on over-end (analog links only)       */
    int        announce_min_ms;     /* only ID an auto-followed TG once its over lasts  */
                                    /*   this long (0 = announce immediately, no gate)  */
    int        announce_mix_pct;    /* play the follow-ID at this % UNDER the live feed */
    /* [tx]: what goes to the transmitter (txlevel.h). The names and the defaults are TailChaser's. */
    bool       tx_normalize;        /* link -> RF: every stream at normalize_target_db; default on        */
    float      tx_normalize_max_gain_db;   /* ... turned up by this at most (0..40); default 15           */
    float      tx_limit_db;         /* the ceiling of everything transmitted, dBFS (-30..0); 0 = none      */
} audio_config_t;

typedef struct {
    char chip[64];          /* gpiochip path, or "auto" to detect by label */
    /* the lines by which a board says what it is (detect.h); -1 = not read */
    int  detect_uhf;        /* UHF, on all boards                          */
    int  detect_vhf;        /* VHF, on a 4th generation board (not rev. 6) */
    int  detect_vhf_old;    /*   ... and on one of the 1st to the 3rd      */
    int  detect_board_a;    /* both low = 4th generation, one = 1st to 3rd */
    int  detect_board_b;
    int  detect_hipower;    /* 4th generation: low = high power (1-2 W)    */
} gpio_config_t;

typedef struct {
    char code[8];           /* the part after "code." (e.g. "0", "911")   */
    char action[24];        /* action name (e.g. "parrot", "speak_ip")    */
} dtmf_code_t;

typedef struct {
    bool        enabled;
    int         tone_length_ms;
    int         inter_digit_ms;
    int         command_guard_ms;   /* hold start-of-over this long before
                                      * relaying; if a DTMF command is detected
                                      * within it, drop the over (no TG open).
                                      * 0 = forward immediately (no guard). */
    bool        flush_on_noncmd;
    dtmf_code_t codes[CFG_MAX_DTMF_CODES];
    int         n_codes;
} dtmf_config_t;

typedef struct {
    char socket_path[128];
    char tcp_compat[64];    /* "127.0.0.1:10000" or "" to disable         */
    char state_file[128];
    char helper_path[128];
    bool enabled;           /* [control] JSON API server on/off (default off) */
    char bind[64];          /* "host:port" for the API server (TCP)           */
    char token[64];         /* optional bearer token ("" = LAN/tailnet trust) */
    char web_root[256];     /* serve the dashboard's static files from here    */
                            /* ("" = API only, no HTTP file serving)           */
    char username[64];      /* dashboard/API login user (default "hotspot")     */
    char password[64];      /* dashboard/API login password (default "hotspot") */
} control_config_t;

/* BrandMeister DMR (Homebrew/MMDVM via an AMBE-3000 vocoder stick). Activated
 * only when `enabled` AND an AMBE stick is detected at startup. TX/RX use the
 * radio's freq_*; selected over the air with the *2<tg># DTMF prefix. */
typedef struct {
    bool        enabled;            /* config intent; gated on AMBE presence  */
    char        callsign[32];       /* BM login callsign; "" => derive from
                                     * [node] callsign with the -suffix stripped.
                                     * MUST match radio_id's RadioID registration */
    uint32_t    radio_id;           /* voice SOURCE id shown on BM (registered) */
    uint32_t    node_id;            /* repeater/login id (RPTL/RPTC), e.g. ...01 */
    char        passphrase[64];     /* BrandMeister SelfCare hotspot passphrase */
    char        master_host[128];
    int         master_port;
    int         power;              /* W, 0..99 (RPTC)                         */
    int         color_code;         /* 0..15                                   */
    int         height;             /* metres                                  */
    char        description[40];    /* RPTC description (truncated to 19 on wire) */
    char        url[128];
    int         slots;              /* RPTC: 1=TS1 2=TS2 3=both 4=simplex      */
    int         slot;               /* DMR timeslot toward BM (1 or 2)         */
    bool        priv;              /* private/unit call instead of group      */
    char        software_id[16];    /* default "20210101"                      */
    char        package_id[40];     /* default "MMDVM_MMDVM_HS_Hat"            */
    uint32_t    default_tg;         /* selected BM TG at boot                  */
    char        monitor_tgs[256];   /* "206,2061" (informational/UI)           */
    char        ambe_device[160];   /* serial path (prefer /dev/serial/by-id)  */
    int         ambe_baud;          /* DVstick 30 = 460800                     */
    int         tx_level;           /* TX audio level target % (overmod guard) */
    bool        denoise;            /* speex denoise before the vocoder        */
    int         denoise_db;         /* max attenuation, negative dB            */
    char        user_db[160];       /* radioid.net user.csv path for DMR-id ->
                                     * callsign in the logs ("" = id only)       */
    char        user_db_url[200];   /* auto-download user_db from here at boot
                                     * ("" = manual only, e.g. fetch-users.sh)   */
    int         user_db_refresh_days;/* re-download user_db when older than this
                                     * (0 = never auto-download, keep existing)  */
} brandmeister_config_t;

/* AllStarLink: this hotspot as a node on the public ASL network over IAX2
 * (analog, PCM/u-law — no vocoder). Connect to a node with *3<node>#. The IAX2
 * client itself is built in later phases; this is the config it will use. */
typedef struct {
    bool        enabled;
    uint32_t    node;               /* this hotspot's ASL node number          */
    char        callsign[32];       /* "" => [node] callsign (must match the
                                     * node's AllStarLink registration)         */
    char        password[64];       /* node IAX secret from the ASL portal      */
    char        register_host[128]; /* public ASL registration server          */
    int         register_port;      /* IAX2 (default 4569)                      */
    int         bind_port;          /* fixed local UDP port to bind (default 4569);
                                     * forward this from the router for inbound
                                     * reachability (else only outbound works)   */
    uint32_t    default_node;       /* node to auto-connect/monitor at boot (0 =
                                     * none): the worker holds this link open and
                                     * its traffic is answerable via the follow    */
} allstar_config_t;

typedef struct {
    bool        enabled;
    char        host[128];          /* DCS/XLX reflector host, e.g. dcs011.xreflector.net */
    int         port;               /* UDP (default 30051)                       */
    char        reflector[16];      /* reflector callsign on the wire, e.g. DCS011 */
    char        module;             /* default reflector module letter (e.g. 'B') */
    char        local_module;       /* our local node module (RPT1); 0 => module  */
    char        callsign[32];       /* D-STAR node callsign (RPT1/MY); "" => [node] */
    char        my_suffix[8];       /* optional 4-char MY2 suffix (e.g. RFGU)      */
    uint32_t    default_tg;         /* boot/revert module as a number (1=A 2=B 3=Q) */
    char        monitor_tgs[256];   /* informational; DCS links one module at a time */
    char        ambe_device[160];   /* "auto" or a path; shares the BrandMeister stick */
    int         ambe_baud;          /* DVstick = 460800                           */
    int         tx_level;           /* TX modulation level, % of unity (0/100 = unity; 100 for a new link) */
    bool        noise_suppress;     /* AMBE-3000 built-in NS for D-STAR encode     */
} dstar_config_t;

/* EchoLink: this hotspot as an EchoLink node (VoIP, GSM 06.10 over RTP). Connect
 * to a node with *6<node>#. Directory on TCP 5200; audio on UDP bind_port (5198),
 * control on bind_port+1 (5199). Outbound works through NAT unaided; forward UDP
 * 5198+5199 for inbound. See docs/REQUIREMENTS.md + docs/echolink-protocol.md. */
typedef struct {
    bool        enabled;
    uint32_t    node;               /* this hotspot's EchoLink node number        */
    char        callsign[32];       /* EchoLink callsign incl. suffix, e.g.
                                     * "N0CALL-L"; "" => [node] callsign          */
    char        password[64];       /* EchoLink account password                  */
    char        name[32];           /* operator name, sent in the SDES NAME item  */
    char        description[32];    /* directory/status text (<=27 chars)         */
    char        directory_host[128];/* directory server (servers.echolink.org)    */
    int         directory_port;     /* TCP (default 5200)                         */
    int         bind_port;          /* local UDP audio port (default 5198); control
                                     * = bind_port+1; forward both for inbound
                                     * (else only outbound works)                 */
    bool        allow_inbound;      /* accept inbound connections (ring RF)       */
    uint32_t    default_node;       /* node to auto-connect at boot (0 = none)    */
    char        default_call[32];   /* callsign to auto-connect, resolved via the
                                     * directory (e.g. "ON0WV-R2"); overrides
                                     * default_node when set                      */
} echolink_config_t;

/* YSF / Fusion (C4FM): this hotspot as a node on a YSFReflector (UDP 42000),
 * transcoded through the SAME AMBE stick as [brandmeister]/[dstar] (YSF DN voice
 * is AMBE+2, same as DMR). Connect to a DG-ID/TG with *7<n>#. See docs/ysf-protocol.md. */
/* YSF room sentinel: "parked / not monitoring". DG-ID 0 is a REAL room (WORLD) on
 * pa7lim reflectors, so park can't be 0 — it's an out-of-band value (>127). When
 * parked the backend plays nothing and never auto-follows; the operator must
 * explicitly select a room (including 0 = WORLD) to start monitoring. */
#define YSF_ROOM_NONE  0xFFFFFFFFu

typedef struct {
    bool        enabled;
    char        host[128];          /* reflector host, e.g. europelink.pa7lim.nl  */
    int         port;               /* UDP (default 42000)                        */
    char        callsign[32];       /* node callsign (RPT/MY); "" => [node]        */
    char        name[32];           /* spoken alias for announces; "" => host's leading
                                     * label, e.g. europelink.pa7lim.nl -> "europelink" */
    uint32_t    default_tg;         /* boot/revert DG-ID; YSF_ROOM_NONE = parked   */
    char        monitor_tgs[256];   /* informational                              */
    char        ambe_device[160];   /* "auto" or a path; shares the BM/D-STAR stick */
    int         ambe_baud;          /* DVstick = 460800                            */
    int         tx_level;           /* TX modulation level, % of unity (0/100=unity; 100 for a new link) */
} ysf_config_t;

/* [vocoder] — who turns AMBE frames into audio and back for the digital voice
 * backends (BrandMeister DMR, D-STAR, Fusion). The default — also for a config
 * file written before this section existed — is the software vocoder plugin
 * installed next to the daemon (SMARTSPOT_VOCODER_DEFAULT_PLUGIN); no DV stick
 * is needed, looked for or opened. The DVSI hardware stick is used only when
 * `backend` lists "hardware" (manual rollback / compatibility).
 * See docs/VOCODER.md and src/vocoder/vocoder.h. */
#ifndef SMARTSPOT_VOCODER_DEFAULT_PLUGIN
#define SMARTSPOT_VOCODER_DEFAULT_PLUGIN \
    "/usr/local/lib/smartspotd/smartspot-vocoder-mbelib-neo.so"
#endif
typedef enum {
    VOC_NONE     = 0,
    VOC_HARDWARE = 1,               /* the DVSI AMBE-3000 stick (opt-in)         */
    VOC_SOFTWARE = 2,               /* the external plugin named by `plugin`     */
} vocoder_backend_t;
#define VOC_PREF_MAX 2

typedef struct {
    vocoder_backend_t prefer[VOC_PREF_MAX]; /* preference order; unused = VOC_NONE.
                                     * Each codec+direction goes to the first
                                     * entry that can do it.                     */
    char        plugin[256];        /* absolute path of the software vocoder
                                     * plugin; default (and an empty value in
                                     * the file) = SMARTSPOT_VOCODER_DEFAULT_PLUGIN */
} vocoder_config_t;

/* [subaudio] — a short data frame under the voice of what the hotspot transmits (subaudio.h, docs/SUBAUDIO.md):
 * its callsign ([node] callsign), the mode and the talkgroup that are on, and the station that is heard, when that is
 * known. The hotspot's own radio (the first one) sends it. And the other way: a station's radio may send a frame of its
 * own under its voice, which this can read on the receiver. The two are apart: neither needs the other.
 *
 * enable     On by default. A frame goes out a little after each transmission begins and repeats after each
 *            one-second pause. The voice loses what it has below 340 Hz then. With enable = false no frame is sent.
 * level_db   how loud the data is made, dBFS of its RMS (-45..-20; -30 as it comes): 11 dB under a CTCSS tone at
 *            its own default. Its peak, 8 dB above that, is taken off the speech ceiling like the tone's.
 * input      On by default. What a station says of itself under its voice (callsign, radio, firmware, power, and
 *            where it is when it says so) is read on the first radio's receiver, shown on the dashboard for as long as
 *            the squelch stays open, and taken off what goes on from there. That voice loses what it has below 340 Hz.
 *            With input = false nothing listens for it, and what goes on is not touched. */
#define CFG_SUBAUDIO        1
#define CFG_SUBAUDIO_INPUT  1
typedef struct {
    bool  enable;
    float level_db;
    bool  input;
} subaudio_config_t;

/* [ctcss] — the sub-audible tones, made and found by this program (ctcss.h) and not by the radio module.
 *
 * software   on (the default): the module is programmed without a tone both ways, whatever [radio.*] says, and its
 *            ctcss_tx (when that is none: its ctcss_rx) is the one tone this program adds to what it transmits and
 *            asks for in what it receives. off: the module encodes and decodes them itself, as before there was
 *            this; then there is no map.
 * map        on (the default; empty, it does nothing): a tone that is heard selects the talkgroup it stands for, and
 *            what comes from a talkgroup is transmitted with its tone. One tone, one talkgroup of one link, both
 *            ways. What has no tone in the map has the radio's. off: nothing is selected by a tone, and the radio's
 *            tone is used for all talkgroups.
 * tone.<Hz>  = <link> <talkgroup>: the map, a line for each tone that stands for something. The link by its token in
 *            [slots] (svxlink, svxlink2, brandmeister, ...), the talkgroup by its number (a node, a module as a
 *            number, a DG-ID). The tones are those of the module's table (sa818.c), by their frequency.
 * announce   on (the default). off: nothing is spoken or sent in Morse at all.
 * announce_tone  the tone of what is announced while no talkgroup's over is on the air: radio (the default: the
 *            radio's own), none, or one of the table. Under an over of a talkgroup it is never sent.
 * announce_follow  use the selected talkgroup's tone instead, falling back to the radio's own (default off).
 * level_db   traffic tone level, dBFS of its peak (-40..-6, default -16).
 * announce_level_db  standalone announcement tone level, dBFS of its peak (-40..-6, default -24). */
#define CFG_CTCSS_TONES     39      /* SA818_CTCSS_COUNT: index 0 is no tone */
#define CFG_CTCSS_LINK      16
#define CTCSS_TONE_RADIO    (-1)    /* announce_tone: the radio's own */
typedef struct {
    bool     set;
    char     link[CFG_CTCSS_LINK];  /* its token in [slots], as config_slot_token() writes it */
    uint32_t tg;
} ctcss_entry_t;

typedef struct {
    bool          software;
    bool          map;
    ctcss_entry_t tone[CFG_CTCSS_TONES];    /* by the tone's index in the table; [0] is never set */
    bool          announce;
    bool          announce_follow;
    int           announce_tone;            /* an index, 0 = none, or CTCSS_TONE_RADIO */
    float         level_db;
    float         announce_level_db;
} ctcss_config_t;

typedef struct {
    reflector_config_t reflector[CFG_MAX_REFLECTORS]; /* [reflector] .. [reflector10] */
    slot_def_t         slots[10];     /* DTMF digit 0-9 -> backend               */
    node_config_t      node;
    audio_config_t     audio;
    gpio_config_t      gpio;
    radio_config_t     radios[CFG_MAX_RADIOS];
    int                n_radios;
    dtmf_config_t      dtmf;
    control_config_t   control;
    brandmeister_config_t brandmeister;
    allstar_config_t   allstar;
    dstar_config_t     dstar[CFG_MAX_DSTAR];  /* [dstar] .. [dstar10]   */
    echolink_config_t  echolink;
    ysf_config_t       ysf[CFG_MAX_YSF];      /* [fusion] .. [fusion10] */
    vocoder_config_t   vocoder;               /* [vocoder]              */
    ctcss_config_t     ctcss;                 /* [ctcss]                */
    subaudio_config_t  subaudio;              /* [subaudio]             */
    char               log_level[16];
    char               path[256];  /* the file this was loaded from (for set_config persist) */
} config_t;

/* Fill cfg with built-in defaults. */
void config_defaults(config_t *cfg);

/* Parse path into cfg (after config_defaults). Returns 0 on success,
 * -1 on I/O error, -2 on a fatal parse/validation error (logged). */
int config_load(config_t *cfg, const char *path);

/* Persist one `key = value` under [section] in the config file at `path`,
 * preserving every other line (comments + formatting). Updates the key in place
 * if present, inserts it into an existing section, or appends a new section.
 * Atomic (writes a temp file + rename). Returns true on success. */
bool config_persist_key(const char *path, const char *section,
                        const char *key, const char *value);

/* [slots] target token <-> slot_def_t (shared by the parser + control set_config).
 * config_slot_parse: token(+'+' priority) -> slot_def_t (0 ok, -1 bad token).
 * config_slot_token: slot_def_t -> canonical token (no priority markers). */
int  config_slot_parse(const char *val, slot_def_t *out);
void config_slot_token(const slot_def_t *s, char *out, size_t cap);

/* Where that link goes, in words: "be.svx.link", "DCS011 dcs011.xreflector.net port 30051", "BrandMeister". Its token is only
 * the place it has in the configuration, where an owner can put another one; the two together say which link is meant. The
 * setup pages make the same words of the same file (goes() in image/setup/smartspot_setup/buttons.py). "" = no such link. */
#define CFG_DEST_LEN 320
void config_link_dest(const config_t *cfg, const slot_def_t *s, char out[CFG_DEST_LEN]);

/* Apply one <section,key,value> to the live config, reusing the file parser.
 * Used by the control API's set_config for the network/node sections.
 * Returns 0 = applied, 1 = unknown key, -1 = bad value.
 * [vocoder] is never applied this way (returns 1): its `plugin` key names code
 * the daemon loads, so it can only come from the config file on disk. */
int  config_apply_kv(config_t *cfg, const char *section, const char *key, const char *value);

/* Parse a [vocoder] backend list ("hardware", "software", "hardware,software",
 * "software,hardware") into a preference order. 0 ok, -1 if not one of those. */
int  config_vocoder_backends(const char *val, vocoder_backend_t out[VOC_PREF_MAX]);

/* Append a radio pre-populated with sensible defaults, for a file that declares
 * none; its band and channel: config_seed_channel(). Returns a pointer to the new
 * radio, or NULL if the table is full. */
radio_config_t *config_add_default_radio(config_t *cfg, const char *name,
                                         audio_channel_t channel);

/* The band this radio is used in, never AUTO, and (from may be NULL) what says so.
 * The first of these that says anything counts:
 *   1. the owner: band = vhf | uhf
 *   2. the board, when its straps say it (detect.h)
 *   3. the channel: a VHF frequency that is set stays what it is
 *   4. UHF
 * It is a rule for what may be set, and never changes a frequency that is there:
 * where the board or the channel says another band than the one that counts, the
 * log and the Radio page say so. */
radio_band_t config_radio_band(const radio_config_t *r, band_source_t *from);
const char  *config_band_name(radio_band_t b);          /* "UHF", "VHF" */

/* A radio without a frequency in the configuration gets the one its band starts
 * with (434.925, 145.925 MHz), the same for both ways; when only one of the two is
 * there, the other one gets it. One that is there is left alone. */
void config_seed_channel(radio_config_t *r);

/* Is this a frequency a module for that band has (134-174, 400-480 MHz)? */
bool config_in_band(radio_band_t band, uint32_t hz);

/* The frequencies the Radio page may set this radio to in a band, both ends
 * included: the owner's freq_min/freq_max when given, else the amateur band (IARU
 * region 1: 144-146, 430-440 MHz). Never wider than the module. Limits that are
 * for the other band leave nothing: lo > hi. */
void config_band_limits(const radio_config_t *r, radio_band_t band, uint32_t *lo_hz, uint32_t *hi_hz);
/* ... in the band it is used in */
void config_radio_bounds(const radio_config_t *r, uint32_t *lo_hz, uint32_t *hi_hz);

/* ---- [ctcss] ----
 * Are this radio's tones made and found in software? [ctcss] software, for the hotspot's own radio (the first one):
 * a second radio has nobody who would, and its module keeps the tones it is given. */
bool config_ctcss_soft(const config_t *cfg, int radio);
/* The one tone of a radio, as an index into the table (0 = none): its ctcss_tx, and its ctcss_rx when that is none. */
int  config_ctcss_tone(const config_t *cfg, int radio);
/* "<link> <talkgroup>" into an entry, the link as config_slot_token() writes it. 0, or -1 when it is not that. */
int  config_ctcss_entry(const char *val, ctcss_entry_t *out);
/* The tone that stands for this talkgroup of this link in the map (0 = none), whether the map is on or not. */
int  config_ctcss_for(const ctcss_config_t *c, const char *link, uint32_t tg);
/* Put it in the map (tone 1..38), or take that tone out (e NULL or not set). What stood for the same talkgroup
 * before goes: one tone each. */
void config_ctcss_put(ctcss_config_t *c, int tone, const ctcss_entry_t *e);
/* Is a tone of this program's wanted anywhere: the radio's, one in the map that is on, the announcements'? Then the
 * module must pass the audio flat both ways, and the emphasis and the filters of the voice are this program's
 * (emphasis.h), whatever [audio] emphasis_domain says. */
bool config_ctcss_in_use(const config_t *cfg, int radio);
/* What the module is told with SETFILTER, 0 = enabled and 1 = bypassed as in the file: the radio's own three settings,
 * or 1,1,1 while a tone of this program's is in use. Those settings stay what they are, here and in the file. */
typedef struct { int emphasis, highpass, lowpass; } module_filter_t;
module_filter_t config_module_filter(const config_t *cfg, int radio);

/* Validate ranges; returns 0 ok, -1 if something is out of range (logged).
 * require_radio: when 0 (e.g. reflector-only -N mode) the "no radios" check is
 * skipped — only the reflector/node/audio fields are validated. */
int config_validate(const config_t *cfg, int require_radio);

/* Return the idx-th svxlink reflector block (0 = [reflector], 1 = [reflector2],
 * ...), or NULL if idx is out of range. A reflector is "configured" when its
 * domain or host is non-empty. */
reflector_config_t *config_reflector(config_t *cfg, int idx);
dstar_config_t     *config_dstar(config_t *cfg, int idx);
ysf_config_t       *config_ysf(config_t *cfg, int idx);

/* Parse a numbered section/token: base -> 0, base2 -> 1, .. base10 -> 9; -1 if it
 * doesn't match `base` optionally followed by an integer >= 2. Shared by the parser
 * + the control API (e.g. config_section_index("reflector7","reflector") == 6). */
int config_section_index(const char *section, const char *base);

#endif /* SMARTSPOT_CONFIG_H */
