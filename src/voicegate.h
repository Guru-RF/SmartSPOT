/* SmartSPOT — voice gate for the analog radio input.
 *
 * The squelch says that there is a carrier. It does not say that somebody talks:
 * a brief press of the PTT, a carrier without modulation, squelch noise, a tone
 * and a row of DTMF digits open it as well. This gate sits between the squelch
 * and the network: the audio of one squelch opening ("over") is kept here until
 * a voice was heard in it, and only then it goes out, from a little before the
 * first syllable. Without a voice nothing of the over goes out, at all.
 *
 * What counts as a voice is voiced speech, and it has to do four things:
 *   - be louder than a floor (a quiet carrier is not);
 *   - repeat itself at a pitch of 75..400 Hz (noise does not);
 *   - not be explained by one or two sine waves (a tone, a whistle, a DTMF
 *     digit and mains hum are: a short linear predictor foretells them);
 *   - MOVE while it lasts: pitch or timbre glides inside one run of sound. A
 *     row of digits jumps from one steady sound to the next, and hum stays.
 * The verdict holds until the squelch closes; every opening starts anew.
 *
 * The idea (a carrier is the precondition, voiced speech is the key, a verdict
 * latched per opening, frames with a DTMF digit in them do not count) is that of
 * TailChaser's detector. This is an independent implementation with measures and
 * limits of its own; no code of it is in here.
 *
 * Not for the digital modes and not for audio from the network. Runs on the
 * audio thread; allocates only in voicegate_new(). */
#ifndef SMARTSPOT_VOICEGATE_H
#define SMARTSPOT_VOICEGATE_H

#include <stdbool.h>
#include <stdint.h>

typedef struct voicegate voicegate_t;

/* What one block looked like (tests, debug log). */
typedef struct {
    float level_db;     /* 300..2700 Hz, dBFS                                  */
    float periodicity;  /* 0..1: how much the sound repeats itself at a pitch  */
    float residual;     /* 0..1: what a predictor for two sines leaves over    */
    float line;         /* 0..1: share of the energy in the strongest line     */
    float timbre;       /* where the weight of the spectrum is, -1..1          */
    int   lag;          /* the pitch period found, samples at 8 kHz            */
    bool  voiced;
} voicegate_frame_t;

/* rate: 8000, 16000, 32000 or 48000. block: samples of one capture period.
 * preroll_ms: how much from before the verdict goes out with it.
 * NULL when a value does not fit or there is no memory. */
voicegate_t *voicegate_new(int rate, int block, int preroll_ms);
void         voicegate_free(voicegate_t *g);

/* The squelch opened (or must be taken as newly opened): forget everything. */
void voicegate_reset(voicegate_t *g);

/* What the DTMF decoder says about a block. */
typedef enum {
    VG_SOUND = 0,   /* no digit                                                       */
    VG_MAYBE,       /* two tones, but no digit yet: voices do that, too. The block is
                     * kept, and does not count as a voice                            */
    VG_DIGIT,       /* a digit: not kept. The first block of one takes with it what
                     * was kept just before, the beginning of the same digit          */
    VG_BEFORE,      /* captured while the squelch was still closed, just before it
                     * opened (audio.c keeps the last VOICEGATE_BEFORE_MS of it). Put
                     * in right after a reset, ahead of the over's first block: kept,
                     * to go out first should a voice be heard in the over, but never
                     * looked at and never counted. It decides nothing, and an over
                     * without a voice still sends nothing of it                      */
} voicegate_sound_t;

/* The most a gate keeps of VG_BEFORE: the beginning of a word that came a little before the
 * squelch line said so (the line or the thread that reads it is late), never more. */
#define VOICEGATE_BEFORE_MS 60

/* One captured block. Returns true when a voice was heard in this over. */
bool voicegate_push(voicegate_t *g, const int16_t *pcm, int n, voicegate_sound_t sound);

/* The next block that may go out: its length, or 0 when there is none (no voice
 * yet, or only the newest blocks are left, which wait in case a digit follows).
 * `last`: the over is done, give out those as well. */
int  voicegate_pop(voicegate_t *g, int16_t *pcm, int cap, bool last);

bool voicegate_open(const voicegate_t *g);

/* Look on after the verdict, too (calibrate.c, which wants to know for every block; the gate
 * itself has no need to), and: was the last block put in part of a voice? */
void voicegate_watch(voicegate_t *g, bool on);
bool voicegate_voice(const voicegate_t *g);

const voicegate_frame_t *voicegate_frame(const voicegate_t *g);

/* What became of this over until a voice was heard in it, in blocks: for who asks why it was kept, or
 * began late. It only counts what was decided, and decides nothing. VG_BEFORE is in none of it. */
typedef struct {
    int blocks;         /* since the squelch opened                                           */
    int lost;           /* the oldest of them, not kept any more: they will not go out        */
    int loud;           /* louder than the floor; of these ...                                */
    int noise;          /* ... do not repeat themselves at a pitch                            */
    int tones;          /* ... are one or two sines, or one line                              */
    int voiced;         /* ... are like voiced speech                                         */
    int best;           /* the most that counted within the time that is looked at            */
    int need;           /* ... and how many there have to be                                  */
} voicegate_tally_t;
const voicegate_tally_t *voicegate_tally(const voicegate_t *g);

#endif /* SMARTSPOT_VOICEGATE_H */
