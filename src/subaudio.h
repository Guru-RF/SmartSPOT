/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — a short data frame under the voice: docs/SUBAUDIO.md.
 *
 * While the hotspot transmits, it can say who it is and what it is doing in a narrow data signal that sits in the gap
 * between the highest CTCSS tone (254.1 Hz) and the voice (from 300 Hz): 31.25 symbols a second of pi/4-DQPSK on
 * 280 Hz, shaped so that it stays within 260.5 to 299.5 Hz. It is no tone: the bits are scrambled, the carrier is
 * suppressed, and nothing of it lies on a CTCSS frequency. The format is this project's own and is written down in
 * docs/SUBAUDIO.md so that anybody can receive it; nothing here was taken from another program.
 *
 * And the other way: a station's radio can say who it is with the same signal under its own voice. That frame is
 * TailChaser's, and is read here as its docs/SUBAUDIO-INPUT.md describes it.
 *
 * Four parts, none of them with a lock, and none with an allocation after its init:
 *
 *   subaudio_frame()    what is known, as the symbols of one frame
 *   subaudio_enc_t      those symbols as audio, added to what goes to the transmitter: one frame a little after the
 *                       transmission began, and one more after every pause, for as long as it lasts
 *   subaudio_clear_t    a high-pass for the voice, so that nothing of it is where the data is
 *   subaudio_dec_t      a station's own frame, found in what the receiver gives
 *
 * Like the CTCSS tone, the data is added after the pre-emphasis and after the limiter (audio.c), with its peak taken
 * off the speech ceiling first. */
#ifndef SMARTSPOT_SUBAUDIO_H
#define SMARTSPOT_SUBAUDIO_H

#include <stdbool.h>
#include <stdint.h>

/* ---- the signal ---- */
#define SUBAUDIO_CARRIER_HZ 280.0
#define SUBAUDIO_BAUD       31.25       /* 125 / 4: a whole number of samples at 8, 16, 32 and 48 kHz */
#define SUBAUDIO_ROLLOFF    0.25        /* root raised cosine */
#define SUBAUDIO_SPAN       12          /* symbols of the pulse that are made */
#define SUBAUDIO_BITRATE    62.5        /* two bits a symbol, on the air */

/* ---- the frame ---- */
#define SUBAUDIO_RUNIN      4           /* symbols before the sync word */
#define SUBAUDIO_SYNC_SYMS  16
#define SUBAUDIO_SYNC       0x7C5BC622u /* its 32 bits, the first one on the air at the top */
#define SUBAUDIO_CALL       9           /* characters of a callsign */
#define SUBAUDIO_WORDS_MAX  12          /* Golay words of the body: everything there is */
#define SUBAUDIO_SYMS_MAX   (SUBAUDIO_RUNIN + SUBAUDIO_SYNC_SYMS + 12 * (1 + SUBAUDIO_WORDS_MAX))
#define SUBAUDIO_VERSION    0

/* Low four header bits (X F W P). A hotspot leaves them all clear. */
#define SUBAUDIO_F_CLIP     0x8
#define SUBAUDIO_F_OFFFREQ  0x4
#define SUBAUDIO_F_WIDE     0x2
#define SUBAUDIO_F_REPEATER 0x1

/* When, within a transmission. Not part of the format: a receiver takes a frame whenever one comes. */
#define SUBAUDIO_LEAD_MS    300         /* from the first audio to the first frame */
#define SUBAUDIO_GAP_MS     1000        /* from the end of a frame to the next one */

typedef enum {
    SUBAUDIO_IDLE = 0, SUBAUDIO_SVXLINK, SUBAUDIO_DSTAR, SUBAUDIO_DMR, SUBAUDIO_YSF, SUBAUDIO_ECHOLINK,
    SUBAUDIO_ALLSTAR, SUBAUDIO_OTHER
} subaudio_mode_t;

/* What a frame says. */
typedef struct {
    char     call[SUBAUDIO_CALL + 1];   /* the hotspot's own callsign */
    uint8_t  mode;                      /* subaudio_mode_t */
    bool     has_tg;
    uint32_t tg;                        /* below 2^24 */
    bool     has_report;
    uint8_t  report;                    /* subaudio_report() */
    char     remote[SUBAUDIO_CALL + 1]; /* the station that is heard; "": not known */
    uint8_t  flags;                     /* SUBAUDIO_F_* */
} subaudio_info_t;

/* A callsign as 48 bits: nine characters to the base of 40, the first one counts most. Small letters are taken for
 * capitals, what is not in the alphabet for '?', what is longer is cut. And back: at most nine characters and a 0. */
uint64_t subaudio_call_pack(const char *call);
void     subaudio_call_unpack(uint64_t v, char out[SUBAUDIO_CALL + 1]);

/* A signal report: s is the strength, 0 to 9 for S0 to S9 and 10 to 15 for S9+10 to S9+60 dB; r the readability,
 * 1 to 5, or 0 when nothing is said of it. */
uint8_t  subaudio_report(int s, int r);

/* A word of 12 bits as its 24 of the extended Golay code: the word, 11 check bits, one parity bit. */
uint32_t subaudio_golay(unsigned word);

/* The same things as the numbers that go into a frame: this is what crosses from one thread to another. */
typedef struct {
    uint64_t call, remote;              /* 48 bits each */
    uint32_t tg;
    uint8_t  mode, report, flags;
    bool     has_tg, has_report, has_remote;
} subaudio_wire_t;

void subaudio_wire(const subaudio_info_t *in, subaudio_wire_t *out);

/* One frame, as what each symbol turns the carrier by: 0, 1, 2, 3 for the bit pairs 00, 01, 10, 11. Returns how many
 * symbols, at most SUBAUDIO_SYMS_MAX; room for that many is needed. */
int subaudio_frame(const subaudio_wire_t *w, uint8_t dibit[SUBAUDIO_SYMS_MAX]);

/* ---- the frame as audio ---- */
typedef struct {
    int     rate, sps;                  /* samples in a symbol */
    float  *pulse;                      /* SUBAUDIO_SPAN * sps + 1 of them */
    double  amp;                        /* of the carrier's two halves: the signal's RMS times the root of two */
    double  peak;                       /* what it never goes beyond, in samples */
    uint8_t phase[SUBAUDIO_SYMS_MAX];   /* of each symbol, in eighths of a turn */
    int     nsym;                       /* 0: no frame is on its way */
    long    pos, wait;                  /* where in the frame; samples until the next one starts */
    double  turn, step;                 /* the carrier, radians */
    unsigned frames;                    /* begun since the init */
} subaudio_enc_t;

/* level_db: the RMS of the data, dBFS. false: no memory, or a rate in which a symbol is no whole number of samples;
 * nothing is ever added then. */
bool subaudio_enc_init(subaudio_enc_t *e, int rate, float level_db);
void subaudio_enc_free(subaudio_enc_t *e);
/* The peak was more than there is room for (txceil_reserve()): this one, then. */
void subaudio_enc_peak(subaudio_enc_t *e, double peak);
/* Nothing is transmitted: a frame that was on its way is dropped, and the next transmission begins with its lead. */
void subaudio_enc_off(subaudio_enc_t *e);
/* n samples of a transmission, every `stride`-th of pcm: the frame that is on its way is added, and when it is time
 * for the next one, that is made from `now` (NULL: none is begun). What does not fit in 16 bits is cut; returns how
 * many samples were. */
int  subaudio_enc_add(subaudio_enc_t *e, int16_t *pcm, int n, int stride, const subaudio_wire_t *now);

/* ---- the voice, kept out of where the data is ----
 * A high-pass of the tenth order (inverse Chebyshev): 40 dB down at 300 Hz and everywhere below, 3 dB down at
 * 343 Hz. It comes before the limiter, which makes a little of what was taken out again; see docs/SUBAUDIO.md. */
#define SUBAUDIO_CLEAR_SECTIONS 5
typedef struct { double b0, b1, a1, a2, z1, z2; } subaudio_sec_t;       /* b2 is b0 */
typedef struct { subaudio_sec_t sec[SUBAUDIO_CLEAR_SECTIONS]; } subaudio_clear_t;

void subaudio_clear_init(subaudio_clear_t *c, int rate);
void subaudio_clear_run(subaudio_clear_t *c, int16_t *pcm, int n, int stride);

/* ---- a station's own frame ----
 * What a station's radio sends under its own voice while it talks: the signal above, a header that says version 1, and
 * another body. It comes in kinds: the station about itself, and, when its operator wants that, where it is. What this
 * receiver takes, and what it drops, is in docs/SUBAUDIO.md, "A station's own frame". */
#define SUBAUDIO_V_STATION 1            /* the version of it; SUBAUDIO_VERSION above is a node about itself */
#define SUBAUDIO_ABOUT     0            /* its kinds */
#define SUBAUDIO_WHERE     1

typedef struct {
    uint8_t  kind;                      /* SUBAUDIO_ABOUT or SUBAUDIO_WHERE: what is not of it is 0 */
    char     call[SUBAUDIO_CALL + 1];   /* never "" */
    uint8_t  power, type;               /* as sent, 0: not said; subaudio_power_w(), subaudio_type_name() */
    uint16_t firmware;                  /* ... subaudio_firmware() */
    int32_t  lat, lon;                  /* as sent: subaudio_degrees() */
    uint8_t  ambiguity;                 /* 0 to 4: how much the operator took off the position */
    float    level_db;                  /* how loud the data came in: its RMS, dBFS */
    int      mended;                    /* bits that were put right */
} subaudio_heard_t;

/* What its numbers stand for. Watts; 0: not said. The name of a type of radio; "" for one that has none here. The
 * firmware as "1.2.3"; "": not said. Degrees, north and east positive: of a latitude `of` is 90, of a longitude 180. */
#define SUBAUDIO_FIRMWARE 9             /* "31.31.63" and a 0 */
double      subaudio_power_w(uint8_t power);
const char *subaudio_type_name(uint8_t type);
void        subaudio_firmware(uint16_t firmware, char out[SUBAUDIO_FIRMWARE]);
double      subaudio_degrees(int32_t v, int of);

typedef struct subaudio_dec subaudio_dec_t;

/* NULL: no memory, or not one of 8000, 16000, 32000 and 48000 samples a second. */
subaudio_dec_t *subaudio_dec_new(int rate);
void            subaudio_dec_free(subaudio_dec_t *d);
/* What comes next does not follow on from what was heard: a frame that was on its way is dropped. */
void            subaudio_dec_reset(subaudio_dec_t *d);
/* n samples, every `stride`-th of pcm. True when a station's frame ended in them: *out is what it said. A frame that is
 * damaged beyond repair, of a node (version 0), or of a kind that is not known here is none, and leaves *out alone. */
bool            subaudio_dec_run(subaudio_dec_t *d, const int16_t *pcm, int n, int stride, subaudio_heard_t *out);

#endif /* SMARTSPOT_SUBAUDIO_H */
