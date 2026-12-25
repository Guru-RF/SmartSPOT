/* SmartSPOT — what goes to the transmitter: one level for every link, a ceiling for all of it,
 * and the level of the announcements.
 *
 * The links give their speech at levels far apart: the station that sends it, a normaliser there
 * or none, the vocoder that made it. Before it is transmitted, every stream is brought to one
 * speech level, the one the links are given ([audio] normalize_target_db): how loud the loud parts
 * of the speech are is followed, quickly when it gets louder and slowly when it gets softer, and
 * what is 18 dB below it is a pause and says nothing. The gain goes after that, down fast and up
 * slowly, by [tx] normalize_max_gain_db at most. It looks ahead: the level is measured on the
 * newest block, and the gain goes on the block from 100 ms before, so that a loud word after a
 * quiet one is turned down before it is sent, not a moment after. A new stream begins with its own
 * level; the measuring filter goes on from the stream before (TailChaser's does), so a stream cut
 * off in the middle of a word leaves a step in the next one's first block. What would go beyond
 * full scale is bent, not cut off.
 *
 * The ceiling ([tx] limit_db, full scale at 0 dBFS) covers the entire transmission. With
 * software CTCSS, space for the tone is reserved before limiting speech. The limiter
 * bends the wave above 0.8 of the remaining budget. With no tone and no configured
 * ceiling, the samples are untouched; a voice that is pre-emphasised here (emphasis.h) is
 * bent under full scale all the same.
 *
 * An announcement is brought to -16 dBFS RMS of the speech that is heard of it, and its peaks are
 * held under 0.9 of full scale by a limiter that sees them coming: per 4 ms the gain is the lowest
 * of that block and its two neighbours on either side, with a straight line between the middles of
 * the blocks, so that it does not click.
 *
 * It does what TailChaser does to talkgroup audio, to what it transmits and to its announcements
 * (src/audioproc.c and src/engine.c at d18734d, GPL-3.0-or-later), with the same measures, limits
 * and defaults; it has no pre-emphasis (emphasis.h has, for while software CTCSS is in use). At
 * 16 kHz, in blocks of 20 ms, it is the same to the last bit (make -C tests/radio tx-parity). The
 * code is an implementation of its own, written to that behaviour by somebody who had read the
 * other one; no code of it is in here.
 *
 * The leveller and the ceiling run on the audio thread: after txlevel_new() they take no memory,
 * wait for nothing and make no system call. txlevel_speech() is for the thread that renders the
 * announcements. */
#ifndef SMARTSPOT_TXLEVEL_H
#define SMARTSPOT_TXLEVEL_H

#include <stdbool.h>
#include <stdint.h>

#define TXLEVEL_LOOK_MS   100       /* how far the leveller looks ahead                     */
#define TXLEVEL_SPEECH_DB (-16.0f)  /* the level of an announcement's speech, dBFS RMS      */

/* ---- one level for every link -------------------------------------------------------------- */

typedef struct txlevel txlevel_t;

/* rate: samples a second; block: the samples a block has at most (a period of the sound card);
 * target_db: where speech is brought to; most_db: the gain is this at most. NULL: no memory. */
txlevel_t *txlevel_new(int rate, int block, float target_db, float most_db);
void       txlevel_free(txlevel_t *q);

/* How many blocks the look-ahead holds. */
int txlevel_look(const txlevel_t *q);

/* A new transmission: nothing is held. look: with the look-ahead, or without it (what is put in
 * comes out at once). What was measured says nothing of what comes now (txlevel_stream()). */
void txlevel_start(txlevel_t *q, bool look);

/* A new stream begins with the next block heard: it is measured for itself, and the gain stays
 * where it is until there is something to measure. What is still held of the stream before goes
 * out at the gain that one ended with. */
void txlevel_stream(txlevel_t *q);

/* The newest block, as it came: what it says of the level, and where the gain goes then. Only a
 * block of the stream itself, not one that a decoder made up for one that did not come. */
void txlevel_hear(txlevel_t *q, const int16_t *pcm, int n);

/* The newest block goes in (n samples, at most `block`), and in its place comes out the one that
 * goes to the transmitter now: its samples are returned. Until the look-ahead is full that is
 * silence, as long as the block that went in.
 *   level  the block goes out at the gain of its stream; else as it came
 *   real   a frame came for it (not one the decoder made up) ...
 *   seq    ... and this is its number (txlevel_drop())
 *   *real_out  whether the block that comes out is real (NULL: not asked). */
int txlevel_pass(txlevel_t *q, int16_t *pcm, int n, bool level, bool real, uint32_t seq, bool *real_out);

/* Whether a real block is held. */
bool txlevel_holds(const txlevel_t *q);

/* What was handed over up to the frame of number `upto`, and is still held, goes out as silence. */
void txlevel_drop(txlevel_t *q, uint32_t upto);

/* ---- the ceiling ----------------------------------------------------------------------------- */

typedef struct {
    bool  on;
    float top, knee;            /* of full scale: never over the one, bent from the other   */
} txceil_t;

/* limit_db: dBFS; at or above 0 there is no ceiling. */
void txceil_init(txceil_t *c, float limit_db);

/* Leave room for a final sine of *peak PCM counts. Returns the speech ceiling, and
 * reduces *peak if necessary to leave at least 60% of a configured ceiling for speech. */
txceil_t txceil_reserve(const txceil_t *c, double *peak);

/* n samples, every `stride`th one, in place. Off: not touched. */
void txceil_block(const txceil_t *c, int16_t *pcm, int n, int stride);

/* One sample of a wave that may go beyond full scale (1.0), as a voice can after its pre-emphasis (emphasis.h):
 * what comes back is under the ceiling. Off, that is full scale. */
float txceil_one(const txceil_t *c, float v);

/* ---- the announcements --------------------------------------------------------------------- */

/* The speech brought to level_db (dBFS RMS of its 20 ms blocks above -50 dBFS), its peaks held
 * under 0.9 of full scale; in place. rate: samples a second. */
void txlevel_speech(int16_t *pcm, int n, int rate, float level_db);

#endif
