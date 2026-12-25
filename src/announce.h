/* SmartSPOT — voice/CW announcements over RF (ARCHITECTURE.md §10).
 *
 * Renders short status messages to 16 kHz mono S16_LE PCM that the engine
 * plays into the radio TX path (ST_ANNOUNCE). The hotspot "speaks" in CW
 * (Morse) — no TTS dependency, decodable by any operator, and cheap to
 * generate. Rendering runs on the MAIN thread (not the realtime audio thread);
 * the audio thread only copies the finished clip.
 *
 * Typical use:
 *   int n = announce_cw_samples(text, wpm);
 *   int16_t *pcm = malloc(n * sizeof *pcm);
 *   announce_render_cw(text, wpm, tone_hz, amp, pcm, n);
 *   // hand pcm/n to the audio layer, then free(pcm)
 */
#ifndef SMARTSPOT_ANNOUNCE_H
#define SMARTSPOT_ANNOUNCE_H

#include <stdint.h>

/* Defaults tuned for an FM hotspot: ~20 WPM, 700 Hz sidetone, modest level. */
#define ANNOUNCE_WPM      20
#define ANNOUNCE_TONE_HZ  700
#define ANNOUNCE_AMP      9900   /* peak S16 amplitude (~ -10 dBFS); +10% louder */

/* Exact number of S16 samples announce_render_cw() will produce for `text`
 * at `wpm` (0 for empty/NULL). Lets the caller size the buffer precisely. */
int announce_cw_samples(const char *text, int wpm);

/* Render `text` as CW into `out` (mono S16 @ 16 kHz), up to `max` samples.
 * Letters/digits and a few symbols (/ . , ? -) are supported; any other byte
 * is treated as a word gap. Returns the number of samples that WOULD be
 * produced (== announce_cw_samples); if it exceeds `max` the buffer is filled
 * to `max` and the rest is dropped. */
int announce_render_cw(const char *text, int wpm, int tone_hz, int amp,
                       int16_t *out, int max);

/* Render a single sidetone burst of `ms` milliseconds (e.g. a roger beep).
 * Returns samples written (capped at `max`). */
int announce_render_tone(int tone_hz, int ms, int amp, int16_t *out, int max);

/* Configure the voice renderer (call once at startup, before the worker
 * thread). tts_cmd is a command template ("" => built-in pico2wave default):
 * "{wav}" = output WAV path, "{text}" = spoken text (no "{text}" => text on
 * stdin, e.g. piper). state_dir selects the on-disk render cache location
 * ("" => no caching). */
void announce_voice_config(const char *tts_cmd, const char *state_dir);

/* Render `text` as SPEECH into a freshly malloc'd mono S16 @16 kHz buffer
 * @16 kHz buffer: *out = buffer (caller frees), *n = sample count. Returns 0,
 * or -1 if synthesis failed (caller falls back to CW). BLOCKING — it spawns
 * pico2wave, so call it off the realtime audio/main loop (see announce_worker).
 * The CW-style text is "spoken-ified" first (callsigns/TGs spelled out). */
int announce_render_voice(const char *text, int16_t **out, int *n);

#endif /* SMARTSPOT_ANNOUNCE_H */
