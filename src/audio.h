/* SmartSPOT — ALSA full-duplex audio engine.
 *
 * Runs a dedicated real-time thread that opens the WM8960 as stereo S16_LE
 * @16kHz, de-interleaves L/R into per-radio mono channels, Opus-encodes RX
 * audio, and Opus-decodes network TX audio back into the DAC. Mono uses Left.
 *
 * Threading contract (SPSC, no locks on the hot path):
 *   - audio thread PRODUCES encoded RX frames  -> main CONSUMES (audio_rx_pop)
 *   - main PRODUCES encoded TX frames           -> audio thread CONSUMES
 *   - main sets ptt/cos/gate flags (atomic); audio thread reads them.
 *
 * Phase 0: the engine is the AetherLink engine retuned to 16 kHz. The DTMF
 * Goertzel tap, the announce mixer, the dtmf_mute gate and the TX dynamics
 * chain (ARCHITECTURE.md §6/§8) are NOT here yet — they land in Phases 3–4.
 *
 * Forked from AetherLink270-Base (retuned; proto.h dependency removed).
 */
#ifndef SMARTSPOT_AUDIO_H
#define SMARTSPOT_AUDIO_H

#include <stdbool.h>
#include <stdint.h>

#include "calibrate.h"
#include "config.h"

/* Largest Opus packet we will ever emit/accept. A 20 ms / 20 kbps frame is
 * ~50 bytes; 512 leaves ample headroom for VBR peaks and FEC. */
#define AH_MAX_OPUS 512

typedef struct audio audio_t;

/* Per-radio audio channel assignment (left/right/mono). */
typedef struct {
    int             n_radios;
    audio_channel_t channel[CFG_MAX_RADIOS];
    rx_gate_t       gate[CFG_MAX_RADIOS];
    bool            dtmf_enabled;   /* run the Goertzel DTMF decoder on RX */
    bool            voice_gate;     /* RX goes out only from where a voice is heard
                                     * in an over (voicegate.h); digits are decoded
                                     * all the same */
    bool            normalize;      /* ... and goes out equally loud whoever speaks
                                     * (rxnorm.h), as audio_config_t says */
    float           ctcss_level_db;          /* traffic tone peak in dBFS, default -16 */
    float           ctcss_announce_level_db; /* standalone announcement tone peak in dBFS, default -24 */
    bool            subaudio;       /* the first radio sends a data frame under what it transmits ([subaudio] enable) */
    float           subaudio_level_db;  /* ... this loud ([subaudio] level_db); not below 0: -30 */
    bool            subaudio_input; /* a station's own data frame is read on what the first radio receives, and goes
                                     * no further ([subaudio] input) */
} audio_layout_t;

audio_t *audio_new(const audio_config_t *acfg, const audio_layout_t *layout);
void     audio_free(audio_t *a);

int  audio_start(audio_t *a);   /* opens PCMs, spawns the thread */
void audio_stop(audio_t *a);

/* Control flags (called from the main/radio layer).
 *   ptt: carrier keyed -> suppress RX capture/send for this radio.
 *   tx : feed decoded network audio to the DAC (set only after the TX delay).
 * They are distinct so the TX-delay/TX-tail windows key the carrier without
 * (delay) or after (tail) streaming audio. */
void audio_set_ptt(audio_t *a, int radio_idx, bool on);
void audio_set_tx(audio_t *a, int radio_idx, bool on);
void audio_set_cos(audio_t *a, int radio_idx, bool open);
/* The receiver is given another channel (radio.c, when it is asked and when it is done): what the audio thread
 * kept from before the squelch opened (voicegate.h, VG_BEFORE) is not of that channel, and goes. */
void audio_rx_moved(audio_t *a, int radio_idx);
void audio_set_rx_gate(audio_t *a, int radio_idx, rx_gate_t gate);
/* Off while what is received goes back on the air instead of to a link: the level that
 * comes in is the deviation that goes out, and stays what it was. On again at the start. */
void audio_set_normalize(audio_t *a, int radio_idx, bool on);
/* How loud the speech of the present over (or the last one) came in and by how much it was
 * turned up, in dB, on average. False: nothing was, or there was no speech. */
bool audio_rx_norm(audio_t *a, int radio_idx, float *in_db, float *gain_db);

/* Live tweaks of the audio-thread-owned config knobs (from the control API). The
 * audio thread reads these from its private copy; each writes a single aligned
 * word, so a concurrent read in the audio thread is torn-safe (no lock needed). */
void audio_set_auto_duck(audio_t *a, bool on);
void audio_set_auto_duck_pct(audio_t *a, int pct);

/* TX: hand a received Opus packet to be played into the radio. 0 ok, -1 full. */
int  audio_tx_push(audio_t *a, int radio_idx, const uint8_t *opus, int len);

/* One level for what the links give the transmitter (network -> RF, audio.c: "One level for what the
 * links give the transmitter"; txlevel.h): [tx] normalize, on by default. Every decoded network frame
 * is measured as it came, and its speech brought to [audio] normalize_target_db (-20 dBFS) by
 * [tx] normalize_max_gain_db (+15 dB) at most, as TailChaser does with talkgroup audio; the gain is
 * set on the frame from 100 ms before (the look-ahead: 100 ms more on the way to the transmitter).
 * Announcements, the roger beep, the output test and the mixed clip are not touched by it.
 *   set_net_level  on (the default) or off. Off: the decoded frames go on exactly as they came,
 *                  from the next frame on; on again: a new stream, with its own level. For what is
 *                  not a link's (the parrot's echo, the loopback): their level is the deviation that
 *                  came in. A transmission that begins with it off has no look-ahead.
 *   reset          a new stream begins with the next frame handed to audio_tx_push(): from that
 *                  frame on it is measured from its own level, whether the transmitter stays on or
 *                  not; frames already queued, and those the look-ahead holds, play on at the gain of
 *                  the stream they belong to. Call it before the first frame of a talker or link
 *                  that takes over.
 * Both are for the thread that calls audio_tx_push(); the audio thread learns of them without a
 * lock (the switch: an atomic; the reset: a mark beside the frame in the ring). With [tx] normalize
 * off there is no such stage, and both do nothing. */
void audio_set_net_level(audio_t *a, int radio_idx, bool on);
void audio_net_level_reset(audio_t *a, int radio_idx);
/* Drop the TX frames still queued for the DAC (abort a preempted over/replay; what an over that
 * has ended left behind). Those handed over before this call, and no other: a frame that
 * audio_tx_push() takes after it plays, whenever the audio thread comes round to dropping.
 * For the thread that calls audio_tx_push(). */
void audio_tx_discard(audio_t *a, int radio_idx);
/* Drop any encoded RX frames still queued from a just-ended over (call at COS
 * open so a re-key can't pull the previous over's tail into the new over). */
void audio_rx_discard(audio_t *a, int radio_idx);

/* Announce: play a locally-rendered PCM clip (mono S16 @ sample_rate) into the
 * radio TX path. The clip is copied; it begins only once TX audio is enabled
 * (the caller keys PTT first, honouring tx_delay). Returns 0, or -1 if a clip
 * is already playing / bad args. audio_announce_busy() is true until it
 * drains; audio_announce_stop() aborts it. */
int  audio_announce_play(audio_t *a, int radio_idx, const int16_t *pcm, int n);
bool audio_announce_busy(audio_t *a, int radio_idx);
void audio_announce_stop(audio_t *a, int radio_idx);

/* Test tones into the radio, for the output test: one of 1 kHz, or 700 and 1900 Hz at once, the pair that
 * TailChaser's transmit test has. The two are 6 dB lower each, so that both kinds have the same peak,
 * -12 dBFS. The audio thread makes them sample by sample, so nothing is kept for their whole length, and gives
 * nothing more after max_ms, whatever becomes of the main thread. They begin once TX audio is enabled, as a clip
 * does. start: 0, or -1 (one is on already, or bad args). on: until it is stopped or its time is up. */
typedef enum { TONE_NONE = 0, TONE_ONE, TONE_TWO } tone_t;
int  audio_tone_start(audio_t *a, int radio_idx, tone_t what, int max_ms);
bool audio_tone_on(audio_t *a, int radio_idx);
void audio_tone_stop(audio_t *a, int radio_idx);

/* Sub-audible tones made and found here, and not by the radio module (ctcss.h; [ctcss] in config.h). All four are
 * for the main thread, and the audio thread learns of them without a lock.
 *   rx      the tones to look for in what this radio receives (CTCSS_BIT of each; 0 = none). Looked for while the
 *           squelch is open, from the start of every over anew.
 *   heard   the one that is there now, 0 = none: never one that is not looked for, and none while the squelch is
 *           closed or the radio transmits. When it becomes another one, audio_rx_fd() says so.
 *   tx      the tone that goes out with whatever the transmitter gets, 0 = none. It begins with the transmitter's
 *           audio and ends with it, comes and goes without a click, and another one takes over the same way. The
 *           output test's tones are sent as they are, without it. It is added last, after the leveller, the
 *           pre-emphasis and the speech limiter, with its peak reserved under the ceiling ([tx] limit_db).
 *   filter  on: the voice gets its high-pass and its emphasis here (emphasis.h), for while the module passes the audio
 *           flat (config_module_filter()). What is received: after the tone was looked for, and before anybody else
 *           here listens to it (the gate, the digits, the meters of the Radio page, the links). What goes to the
 *           transmitter: before the tone is added; the output test's tones do without. The taps of the Control page are
 *           what the sound card gave and gets all the same, so flat, and pre-emphasised. */
void audio_ctcss_rx(audio_t *a, int radio_idx, uint64_t tones);
int  audio_ctcss_heard(audio_t *a, int radio_idx);
void audio_ctcss_tx(audio_t *a, int radio_idx, int tone, bool announce);
void audio_ctcss_filter(audio_t *a, int radio_idx, bool on);

/* A data frame under the voice of what this radio transmits (subaudio.h, docs/SUBAUDIO.md; [subaudio] in config.h).
 * For the main thread: what the next frame says, taken by the audio thread without a lock when it begins one; NULL:
 * no frame is begun. Frames go out only where the layout has it on, 300 ms after the transmitter's audio begins and
 * again a second after each one ends; the output test's tones are sent without. Meanwhile the voice passes a high-pass
 * that keeps it out of where the data is (before its limiter), and the data is added last, beside the CTCSS tone,
 * with its peak reserved under the ceiling as well. */
#include "subaudio.h"
void audio_subaudio(audio_t *a, int radio_idx, const subaudio_info_t *info);

/* What a station says of itself with a data frame under its own voice, where the layout has it read. The audio thread
 * looks for it in what the sound card gives, squelch open or not, but not while the radio transmits. A frame counts
 * when it ends while the squelch is open or the end of that over is still coming in, and what is known lasts for that
 * one opening of the squelch. For the main thread, without a lock; audio_rx_fd() says when something of it changed. */
typedef struct {
    bool     decode;                    /* it is read here: [subaudio] input, and a rate it can be read at */
    char     call[SUBAUDIO_CALL + 1];   /* "": nobody has said who it is in this opening. All below but total is 0 then */
    uint8_t  power, type;               /* as sent, 0: not said; subaudio_power_w(), subaudio_type_name() */
    uint16_t firmware;                  /* ... subaudio_firmware() */
    float    level_db;                  /* of the last frame's data as it came in: RMS, dBFS */
    unsigned frames, total;             /* taken in this opening; since the start */
    bool     placed;                    /* it has said where it is: */
    int32_t  lat, lon;                  /* as sent: subaudio_degrees() */
    uint8_t  ambiguity;                 /* 0 to 4 */
    int64_t  heard;                     /* when that came in last, in seconds since 1970 */
} audio_station_t;
/* False, and *out is left alone: it is being written just now. Ask again. */
bool audio_station(audio_t *a, int radio_idx, audio_station_t *out);

/* Mixed announce: like audio_announce_play, but the clip is SUMMED on top of the
 * live network feed (it does not replace it) at `pct`% — for a TG follow-ID that
 * rides under the traffic. Plays only while the feed's carrier is keyed (no PTT
 * of its own). audio_announce_mix_full() ramps it to 100% (call when the feed
 * ends so the tail finishes at full volume); audio_announce_mix_stop() aborts it.
 * audio_announce_busy() reports true while either clip type is draining. */
int  audio_announce_mix(audio_t *a, int radio_idx, const int16_t *pcm, int n, int pct);
bool audio_announce_mix_busy(audio_t *a, int radio_idx);
void audio_announce_mix_full(audio_t *a, int radio_idx);
void audio_announce_mix_stop(audio_t *a, int radio_idx);

/* Engine -> audio thread: silence the most-recent `samples` of buffered network
 * audio (the squelch tail) once, at the first output-delay pass that finds no
 * frame queued any more: what is asked while frames of the over still wait is
 * done when the last of them has gone into the line. 0 takes a request back. */
void audio_request_tx_trim(audio_t *a, int radio_idx, int samples);

/* RX level metering for the input auto-tune. enable(.,true) resets and arms
 * the peak tracker; peak() returns the largest |sample| seen since arming. */
void audio_meter_enable(audio_t *a, int radio_idx, bool on);
int  audio_meter_peak(audio_t *a, int radio_idx);

/* RX level for the Radio page. take() gives what came since the last take():
 * false when no carrier was there (or the metering is off). Full scale is 32768;
 * this says how far the converter is driven, not what the deviation is. */
typedef struct {
    int    peak;        /* largest |sample|                  */
    double rms;
    int    clipped;     /* samples at (or a hair below) full scale */
} audio_level_t;
void audio_level_enable(audio_t *a, int radio_idx, bool on);
bool audio_level_take(audio_t *a, int radio_idx, audio_level_t *out);

/* What the voice gate made of the over that is on, or of the last one, in ms (voicegate_tally_t): why nothing of it went to the
 * network, or why not from its beginning. False when there is no gate. */
typedef struct {
    bool voice;         /* one was heard ...                                                   */
    int  after_ms;      /* ... that long after the squelch opened; else how long it has looked */
    int  lost_ms;       /* the beginning that is not kept any more                             */
    int  loud_ms, noise_ms, tones_ms;
    int  best_ms, need_ms;
} audio_gate_t;
bool audio_gate_look(audio_t *a, int radio_idx, audio_gate_t *out);

/* RX calibration (calibrate.h, radioctl.c). From start() to stop() what comes in is measured and
 * goes nowhere: it is not coded, no digit in it is told, and an over that was measured, if only its
 * beginning, stays here to its end. start(): false when there is no memory or no such radio.
 * The sound card is at work as long as the beats go up, one for every period it gave; look() is
 * false until the measurement that was started last has begun. again(): what was measured so far is dropped, and
 * a new measurement begins, without a moment in between in which something could go out. */
typedef struct {
    unsigned beats;
    int      carrier_ms, voice_ms;
    int      clipped, hot;      /* blocks: calibrate.h */
} audio_cal_t;
bool audio_cal_start(audio_t *a, int radio_idx, int max_ms);
void audio_cal_again(audio_t *a, int radio_idx);
void audio_cal_stop(audio_t *a, int radio_idx);
bool audio_cal_look(audio_t *a, int radio_idx, audio_cal_t *out);
bool audio_cal_judge(audio_t *a, int radio_idx, cal_result_t *out);

/* The two taps for the Control page's meter, and for listening to it (control.c): period by period
 *   in   what the sound card's converter gave for this radio, as it came: before the voice gate, the filter and the
 *        normaliser, whether the squelch is open or not, and while the radio transmits as well;
 *   out  what was given to the other converter for its transmitter, with all that is mixed into it and ducked. The
 *        codec's own output level comes behind this. Only while TX audio is on (tx).
 *   cut  how many samples of out this program had to cut at the end of the scale in that period, because what it
 *        mixed did not fit: counted where it is done (an announcement added to what a link gives), not read off the
 *        samples. One that is at the end of the scale because a link's decoder gave it so, and that is passed on as
 *        it came or turned down, was not cut here and is not in it.
 * Switched off, the audio thread looks at one number per period. Switched on, it copies the period into a ring that was
 * made before, and waits for nothing: when nobody takes them, new periods are dropped, and seq shows it. What was left
 * in the ring from before it was switched off is never given out. One thread switches and takes. */
typedef struct {
    unsigned       seq;         /* one up with every period, dropped or not */
    int            frames;
    bool           tx;          /* the transmitter gets audio */
    int            cut;         /* samples of out that were cut where they were mixed */
    const int16_t *in, *out;    /* until the next take(); out is NULL without tx */
} audio_tap_t;
bool audio_tap_enable(audio_t *a, int radio_idx, bool on);          /* false: no memory, or no such radio */
bool audio_tap_take(audio_t *a, int radio_idx, audio_tap_t *t);     /* false: there is none (any more) */

/* RX: pop an encoded Opus packet captured from the radio. Returns length or -1. */
/* Pop one encoded RX frame (Opus) into `out`; returns its length or <0 if empty.
 * The per-over generation stamped on the frame is returned via gen_out (or pass
 * NULL to ignore it). */
int  audio_rx_pop(audio_t *a, int radio_idx, uint8_t *out, int cap, uint8_t *gen_out);

/* Number of TX frames still queued for the DAC (lets a producer pace itself
 * against the audio thread's 20 ms drain). Returns -1 for a bad index. */
int  audio_tx_pending(const audio_t *a, int radio_idx);

/* eventfd that becomes readable when RX frames are queued (add to main poll). */
int  audio_rx_fd(const audio_t *a);

/* DTMF (when dtmf_enabled): eventfd that signals decoded digits, and a pop.
 * audio_digit_pop returns 0 and fills *radio_idx + *digit, or -1 if empty.
 * audio_digit_fd returns -1 when DTMF is disabled. */
int  audio_digit_fd(const audio_t *a);
int  audio_digit_pop(audio_t *a, int *radio_idx, char *digit);

#endif /* SMARTSPOT_AUDIO_H */
