/* rig.h — the receive/transmit path of smartspotd without a radio: the real
 * audio.c, engine.c, radio.c, command.c (and for the Radio page serial_worker.c,
 * sa818.c, levels.c, radioctl.c) on stand-ins for the sound card, the GPIO lines,
 * the radio module and the links. Time is a counter; nothing is played, keyed or
 * sent anywhere. */
#ifndef SMARTSPOT_TEST_RIG_H
#define SMARTSPOT_TEST_RIG_H

#include <stdbool.h>
#include <stdint.h>

/* From the tree under test (-I$(SRC)): the baseline run uses the old one. */
#include "config.h"
#include "engine.h"
#include "serial_worker.h"

#define RATE   16000
#define PERIOD 320

typedef struct {
	config_t         cfg;
	radio_mgr_t     *mgr;
	engine_t        *eng;
	audio_t         *audio;
	serial_worker_t *sw;
	bool             gate;
	bool             norm;       /* [audio] normalize counts, as main.c has it with links */
} rig_t;

/* What came out, since rig_clear(). */
typedef struct {
	int     coded;           /* opus frames from the audio thread */
	int     sent;            /* opus frames handed to a link      */
	int     stops;           /* "the talker stopped" to the link  */
	int     links;           /* ... to which kinds, as bits       */
	char    digits[64];      /* decoded by the audio thread       */
	int     n_digits;
	char    said[2048];      /* texts for the announcer, each with a | behind it */
	char    told[512];       /* what the links were told to go to, the same way  */
	int16_t net[RATE * 60];  /* the audio a link got, decoded     */
	int     n_net;
	int16_t mic[RATE * 60];  /* what the audio thread gave its encoder, block after block */
	int     n_mic;
	uint8_t gen[RATE * 60 / PERIOD]; /* ... and the over each block was stamped with */
	uint32_t pkts;           /* a checksum over those opus frames, with lengths and overs */
	bool    keyed;           /* the PTT line, now                 */
	int     keyings;         /* how often it went down            */
	int     keyed_ms;        /* altogether                        */
	int     tx_peak;         /* loudest sample to the transmitter */
	int     tx_samples;      /* ... how many were not zero        */
} out_t;
extern out_t out;
extern uint64_t rig_now;     /* ms */
extern bool rig_cos_level;   /* the squelch line */
extern int  rig_cos_edges;   /* edges since the last look */
extern int  rig_buffered;    /* samples waiting in the sound card */

extern const char *rig_audio_conf;   /* more lines for [audio] in the file rig_defaults() loads */
extern bool rig_all_links;   /* one link of each kind on the slots 1 to 6, in the order of out.links; else the first two */
extern uint32_t rig_home[2]; /* the home TG of the SvxLink link and of BrandMeister, for the next rig_start() */
extern int rig_prio[2];      /* ... and their priority, the '+' in [slots] */
extern bool rig_away, rig_refuses;   /* the links are not connected; they are, and take no sound */
/* What the SvxLink link has selected at its reflector, which sends the audio of that TG and of no other; since when (reflector.c
 * drops what comes in the first 250 ms); and how often it was told to. */
extern uint32_t rig_svx_tg;
extern uint64_t rig_svx_at;
extern int      rig_svx_selects;
extern const engine_link_t *rig_links;   /* or these, rig_n_links of them, on the slots 1 to 9 and 0 */
extern int  rig_n_links;
extern char rig_who[ENGINE_MAX_LINKS];   /* a link that is &rig_who[n], n > 0, says so in out.told: "svxlink 8 @2|", and
                                          * such a reflector has a selected TG of its own: reflector_selected_tg() */
void rig_defaults(config_t *c);
void rig_load(config_t *c, const char *extra_sections);
void rig_start(rig_t *r, serial_worker_t *sw, sa818_t *dev);
void rig_stop(rig_t *r);
void rig_clear(void);

/* One period straight into the receive path of `a` (another length, a second radio on the right). */
void rig_feed(audio_t *a, const int16_t *left, const int16_t *right, int frames);
/* What the last period gave the sound card (the left channel), at most `room` samples of it. */
int rig_dac(rig_t *r, int16_t *to, int room);
#ifdef CFG_CTCSS_TONES
/* What the finder of sub-audible tones has measured in what came in on the left: ctcss_det_look(). */
void rig_tone_look(rig_t *r, int *tone, float *level_db, float *snr_db);
/* The sub-audible tone that goes under what is transmitted, as it was set last: 0 is none. */
int  rig_tx_tone(rig_t *r);
#endif
/* Every period that goes to the sound card, as it goes there (left and right by turns); NULL: nobody listens. */
extern void (*rig_heard)(const int16_t *lr, int frames);
/* Every frame of Opus the receiver gave, right after the engine had it, as main.c gives it to the control port; NULL: nobody
 * hears the channel from there. */
extern void (*rig_on_rx)(const uint8_t *opus, int len);
/* Has somebody the key from the control port? Then the engine gets nothing of the receiver, as main.c has it; NULL: nobody. */
extern bool (*rig_remote)(void);
/* Every time the PTT line goes down (true) or up again, as it does; NULL: nobody asks. */
extern void (*rig_on_ptt)(bool on);
/* One period to the sound card and nothing else: what the audio thread does while the main thread hangs. */
void rig_play_only(rig_t *r);

/* One period (20 ms): pcm (NULL = silence) comes in, everything runs once. */
void rig_period(rig_t *r, const int16_t *pcm);
void rig_play(rig_t *r, const int16_t *pcm, int n);
void rig_idle(rig_t *r, int ms);
void rig_squelch(rig_t *r, bool open);
void rig_squelch_blink(rig_t *r);    /* closed and open again before anybody looked */
/* A whole over: squelch open, pcm, squelch closed, the tail, a second of nothing. */
void rig_over(rig_t *r, const int16_t *pcm, int n);

#ifndef T_BASELINE
/* The sound card's controls (snd_ctl_*). */
typedef struct {
	const char *name;
	long        min, max, v[2];
	int         count;
	int         stuck;       /* 1: a write does nothing; 2: it fails; 3: it ends up elsewhere */
	int         writes;
	int         db_min, db_step;     /* what the card says of its steps (TLV), in 1/100 dB; a step of 0: nothing */
} rig_ctl_t;
extern rig_ctl_t *rig_ctls;
extern int        rig_n_ctls;
extern bool       rig_no_card;
/* Called after every write that did not fail with an error (one that a stuck control ignores too): a test may change how it
 * behaves from then on. NULL: nobody asks. */
extern void     (*rig_ctl_wrote)(rig_ctl_t *k);
#endif

/* The radio module: a thread on a pseudo-terminal. */
typedef struct {
	int   master;
	char  port[64];
	char  group[64];         /* what +DMOREADGROUP tells; module_group() from outside */
	_Atomic int sets;        /* AT+DMOSETGROUP seen                    */
	_Atomic int keyed_sets;  /* ... while the PTT line was down        */
	_Atomic int refuse;      /* this many next ones are answered :1    */
	_Atomic int lie;         /* ... are answered :0 and not done       */
	_Atomic int deaf;        /* no read-back at all                    */
	_Atomic int slow_ms;     /* how long it thinks about a set         */
	_Atomic int rssi;        /* what RSSI? tells; below 0: nothing     */
	_Atomic int rssi_ms;     /* ... how long it thinks about it        */
	_Atomic int asked;       /* RSSI? seen                             */
	_Atomic int only;        /* made for 'U' or 'V': a channel of the other band is answered :1; 0: takes both */
	_Atomic int stop;
	char  firmware[40];      /* what +VERSION tells                    */
	char  heard[2048];       /* every line it was sent, each with a | behind it, as long as there is room */
} module_t;
int  module_start(module_t *m, const char *group);
void module_stop(module_t *m);
void module_group(module_t *m, char *buf, int cap);
void module_set_group(module_t *m, const char *group);
void module_set_firmware(module_t *m, const char *firmware);
void module_heard(module_t *m, char *buf, int cap);      /* and forgets it */

/* ---- signals (s16, 16 kHz); each adds to what is there ---- */
void sig_noise(int16_t *p, int n, double dbfs);              /* white            */
void sig_fm_noise(int16_t *p, int n, double dbfs);           /* louder with f    */
void sig_tone(int16_t *p, int n, double hz, double dbfs);
void sig_dtmf(int16_t *p, int n, char digit, double dbfs);
void sig_ramp(int16_t *p, int n, double from_db, double to_db); /* multiplies    */
int  sig_wav(const char *name, int16_t **out);               /* speech/NAME      */
void sig_gain(int16_t *p, int n, double db);
double sig_rms_db(const int16_t *p, int n);

#endif
