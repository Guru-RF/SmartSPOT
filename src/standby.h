/* SmartSPOT — the channel, while the whole unit is about to go down.
 *
 * The System page (image/setup) can reboot, halt and shut down the unit. Nobody
 * outside this program can know that nobody is talking at the moment it
 * happens: between looking and doing there is always a gap in which an over can
 * begin, to be cut off in the middle. So the setup service asks here first:
 *
 *   - it writes the REQUEST, one line: a word it has not used before, and until
 *     when (ms of CLOCK_MONOTONIC). Only root can: the directory is its own.
 *   - the main loop looks at it ten times a second and judges each word once, at
 *     the end of a turn, where what engine_busy() says is how things are now.
 *     When somebody would be cut off the answer is "busy", and that was it.
 *     Otherwise the channel is closed (engine_set_cal: nothing is transmitted,
 *     nothing that comes in is passed on) and the answer is "held".
 *   - it opens again when the same word comes with 0 for a time, or when the time
 *     is there, whichever is first: with a setup service that died, or a unit that
 *     stays up after all, the hotspot is not silent for longer than STANDBY_MAX_MS.
 *     A request that is gone is NO release: its directory goes away while the unit
 *     goes down, which is just when the channel has to stay closed.
 *   - started while a request counts, the program begins with the channel closed:
 *     no over begins in a unit that goes down.
 *
 * The ANSWER is written at every start, request or not. That is how the setup
 * service knows that the program that runs can do this, and is not one from
 * before: such a one is never taken for a quiet one.
 *
 * This program does not know what the unit is going to do, and does nothing to
 * make it happen: no command, no new way in, nothing for the dashboard or the
 * control API. The restart, reboot and poweroff that are asked for with DTMF and
 * confirmed over the radio are something else (engine.c), and are as they were.
 */
#ifndef SMARTSPOT_STANDBY_H
#define SMARTSPOT_STANDBY_H

#include <stdbool.h>
#include <stdint.h>

#define STANDBY_REQUEST "/run/smartspot-setup/standby"  /* written by image/setup/smartspot_setup/power.py */
#define STANDBY_MAX_MS  120000                          /* what asks for longer is no request              */
#define STANDBY_WORD    65                              /* the longest word, with its end                  */

typedef struct standby standby_t;

/* To be called first thing: also a program that ends while it starts has said that it can do this.
 * run_dir: where the answer goes ("standby" in it). NULL without one: then there is nothing here. */
standby_t *standby_new(const char *request, const char *run_dir, uint64_t now_ms);
void       standby_free(standby_t *s);

/* Once per turn of the main loop: true when there is a request to be judged now. */
bool standby_asks(standby_t *s, uint64_t now_ms);

/* ... by what is going on in this turn (the word of engine_busy()), NULL when nothing is. */
void standby_judge(standby_t *s, const char *busy, uint64_t now_ms);

/* The channel is to be closed. */
bool standby_held(const standby_t *s);

#endif /* SMARTSPOT_STANDBY_H */
