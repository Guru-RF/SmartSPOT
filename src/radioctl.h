/* SmartSPOT — the Radio page's way in: a Unix socket for this unit's setup
 * controller.
 *
 * The control port (control.c) has no sign-in of its own for everyday commands,
 * so what may change the radio or key it is not there. It is here: on a socket
 * under /run/smartspotd that only root (and this program's own user) can talk to.
 * The setup controller is root; it has looked at who is signed in.
 *
 * One line in, one line of JSON out, and the connection ends:
 *   get                                   what is set, and what may be set
 *   channel <rx Hz> <tx Hz> <0|1> <tone> [auto|uhf|vhf]
 *                                         1 = wide; tone = index into the CTCSS table, 0 = off; the owner's word about
 *                                         the band (config_radio_band()), without it as it is. Another band is taken
 *                                         only with a channel that is in it; when nothing but this word is another one,
 *                                         the radio is not touched
 *   squelch <0..8>                        the module's squelch level, on the channel it has: set as a channel is (the
 *                                         same checks, read back, and the channel it had again when it is not taken).
 *                                         The page offers 1 to 8; 0, always open, is for the controller to give back
 *                                         a level that a configuration had by hand
 *   level input|output <value>            in the codec's own unit (levels.h). The output of the TI codec is the gain of its
 *                                         line-out driver; nothing here sets its converter's digital volume to a number
 *   levels <input> <output> <codec>       both at once, or neither: the radio defaults of the Radio page. codec is the
 *                                         name `get` gives for this unit's (levels_codec_name()); another one is refused.
 *                                         Each is checked before anything is written, and when one is not taken both are
 *                                         what they were (levels_set_both()); on the TI codec its converter's volume goes
 *                                         with them, to where it stays. The answer has what the codec reads back:
 *                                         "input" and "output", each {"key", "value"}; when that cannot be read once
 *                                         more it is left out. `get` says "both": true in "audio" for a program that
 *                                         knows this word; the controller asks for it only then
 *   smeter dummy|external                 what the dashboard's S-meter is read for; nothing of the radio changes
 *   ctcss                                 the CTCSS page's: whether the tones are made in software, the map of tones
 *                                         to talkgroups and whether it is on, whether anything is announced and with
 *                                         which tone, the radio's own tone, and the links a tone can be for
 *   ctcss-set <0|1> <0|1> <radio|n> [follow] [<n>:<link>:<tg> ...]
 *                                         the map on or off, the announcements on or off, their tone (the radio's, or
 *                                         a number of the CTCSS table, 0 = none), optionally follow the selected
 *                                         talkgroup instead, and the whole map: for each tone that
 *                                         stands for something its number, the link by its token in [slots] and the
 *                                         talkgroup. All or nothing; a tone or a talkgroup twice is refused. It waits
 *                                         for nothing: the module has no part in it ([ctcss] software)
 *   listen <32 hex digits>                who comes to the control port with this number within ten seconds may listen,
 *                                         once (control.c: "listen"): nothing is sent or set, and nothing is played here
 *   remote <32 hex digits>                the same for a remote session (control.c: "remote"): who comes with this number may
 *                                         talk from there in place of the radio (remote.h). Nothing is keyed here
 *   test-start <id> one|two               the output test of engine.h, with one tone or with two at once, for
 *                                         ENGINE_TEST_MS at most. Without the word (a setup service from before there
 *                                         were two of them): the one, for ENGINE_TEST_OLD_MS. Who asks has to be there
 *                                         still when it is their turn: for somebody who has gone nothing is keyed
 *   test-keep <id>                        only who started it keeps it; that does not move its end
 *   test-stop                             whoever says so, whoever started it
 *   cal-start <id>                        calibrate the input gain: 20 s of speech into the receiver, see below
 *   cal-keep <id>                         how it goes; the one who started it has to ask every few seconds
 *   cal-apply <id> | cal-done <id>        set the gain that came of it | and it was written down, too
 *   cal-stop <id>                         no more of it; a gain that was set and not written down goes back
 *   parrot on|off                         the internal parrot, the same as #2# (engine_parrot_arm()): armed, the next
 *                                         over is played back when it ends, and an over that is on goes on as it was.
 *                                         Arming keys nothing; disarming is always taken. The answer says whether it
 *                                         changed
 * Nothing is written to the configuration here: the controller does that, once the
 * answer says that the radio has it. Nor is the parrot: it is off at every start, as it is with #2#.
 *
 * What is received is no reason to wait: a carrier, noise that keeps the squelch open, a station that talks and talks.
 * Each of these waits only for what it has to, and the answer says which in its own words:
 *
 *                     receiving  waiting   keyed     output  #09#    call    power   calibration  channel   codec    module's
 *                     (squelch)  announce. (a link,  test                            (the page's) being set stuck    channel
 *                                          announce.,                                                                not known
 *                                          a remote
 *                                          operator)
 *   level input       yes        yes       yes       yes     no      yes     yes     no           no        no       yes
 *   level output      yes        yes       no        no      yes     yes     yes     no           no        no       yes
 *   levels (both)     yes        yes       no        no      no      yes     yes     no           no        no       yes
 *   channel, tone,    yes (1)    yes (2)   no (3)    no      no      no      no      no           no        no       yes (4)
 *   squelch
 *   cal-start         yes (1)    yes (2)   no        no      no      no      no      no           no        no       no
 *   parrot on         yes (5)    yes       no        no      no      no      no      no           no        no       no
 *   test-start        no         no        no        no      no      no      no      no           no        no       no
 *   get, smeter, listen, remote, test-keep, test-stop, cal-keep/apply/done/stop, parrot off: always
 *   while the channel is held closed for a unit that goes down (standby.h): nothing but what is always
 *
 *   (1) the over that is on ends there for the links, as when the squelch closes, and the rest of it goes to nobody,
 *       up to where the squelch does close (engine_end_over): a change of channel or tone, a measurement with the
 *       gain at its highest, are no part of what anybody said. The next over is everybody's again.
 *   (2) it is transmitted after it, on the channel that is set then.
 *   (3) the transmitter's delay and tail too: the module is never told a channel while the PTT line is down. Sound
 *       that is left of an over that has ended is dropped then, so that none of it goes out on the new channel.
 *   (4) to give it one again; nothing else is transmitted until then. A module that does not take a new one but takes
 *       back the one it had (serial_worker.c: -1) has a channel that is known as well.
 *   (5) that over goes on as it was, to whom it went; the parrot begins with the next one.
 * Why each "no": the output test transmits on purpose, and nobody is transmitted over; what transmits is not cut short
 * or retuned under; #09# and a calibration set the input gain themselves; a call is answered and a power action is
 * confirmed by a key-up on this receiver, on this channel; one change of channel at a time; a codec that did not take
 * its gain back, or a module whose channel is not known, keeps the hotspot silent both ways until it is right again.
 *
 * A calibration measures once and is over; it is no automatic gain control. The input gain is at the highest one that
 * may be set while it listens, so that a soft voice is heard too; whatever is too loud for that turns it down by
 * CAL_DOWN_DB at a time, and what was heard until then is dropped. Its clock is this program's:
 *   wait     for a voice, CAL_WAIT_MS at most;
 *   measure  from the moment a voice was recognised, CAL_MEASURE_MS, whether the squelch is open all that time
 *            or not. What comes in is measured and goes to no link; nothing is transmitted. Is it clipped, then
 *            the gain goes down and it is `wait` again: all of it within CAL_TOTAL_MS;
 *   ready    the gain it should be is known, and not set yet: the codec has the one from before;
 *   set      it is set, and goes back unless cal-done says within CAL_SET_MS that it is in the configuration.
 * In each of them the engine says that it is busy, a level, a channel and an output test are refused, and
 * nothing was changed when it ends early: cancelled, not asked about for CAL_LEASE_MS, the sound card stopped.
 * It may begin in an over that is on (see the table above): that one is then the first that is measured.
 *
 * However it ends, the codec gets back exactly the gain it had (or has the one that was written down), and only when
 * that was read back, and what was recorded before is through, is the receiver the links' again. A codec that does not
 * take it keeps the hotspot silent both ways, and is tried again every second. While the gain is another one, a file
 * beside the program's other state has the one to go back to: a program that was killed sets it at its next start. */
#ifndef SMARTSPOT_RADIOCTL_H
#define SMARTSPOT_RADIOCTL_H

#include <poll.h>
#include <stdint.h>

#include "config.h"
#include "control.h"
#include "engine.h"
#include "levels.h"
#include "radio.h"

#define RADIOCTL_PATH        "/run/smartspotd/radio.sock"
#define RADIOCTL_MAX_CLIENTS 4
#define RADIOCTL_MAX_FDS     (RADIOCTL_MAX_CLIENTS + 1)

#define CAL_WAIT_MS          30000
#define CAL_MEASURE_MS       20000
#define CAL_VOICE_MS         100        /* this much of it, and it is a voice (voicegate.c: NEED_MS) */
#define CAL_LOOK_MS          500        /* heard at one gain before it is measured with: by then too loud is known */
#define CAL_LEASE_MS         6000
#define CAL_SET_MS           10000
#define CAL_TOTAL_MS         80000      /* from the start to the end of the measurement, however often the gain goes down */
#define CAL_DOWN_DB          6.0
#define CAL_SETTLE_MS        100        /* for the codec, after what the sound card had recorded before is through */
#define CAL_HEAD_MS          2000       /* so far into it the gain goes down already when there is no headroom */
#define CAL_AGAIN_MS         1000       /* between two tries to give the codec its gain back */
#define CAL_STILL_MS         2000       /* no block from the sound card for so long: it stands still */
#define CAL_SAME_DB          1.0        /* nearer than this it is right as it is                     */
#define CAL_BEYOND_DB        3.0        /* further than this out of the codec's range is a refusal   */

typedef struct radioctl radioctl_t;

/* cfg is changed along with the radio. NULL (logged) when the socket cannot be made. */
radioctl_t *radioctl_new(const char *path, config_t *cfg, radio_mgr_t *mgr, engine_t *eng,
                         const char *card, codec_t codec);
void radioctl_free(radioctl_t *c);
/* The control port, for "listen"; NULL (as it is at first) when there is none. It has to stay until the last tick of c. */
void radioctl_set_control(radioctl_t *c, control_t *ctl);

/* At a start, once the levels of the configuration are set: did a calibration end with the program? Then the codec
 * gets what it should have: what is configured, else what it had before that calibration. false: it does not take
 * it; with that in cfg->audio.gain_lost engine_new() and radioctl_new() keep the hotspot silent until it does. */
bool radioctl_recover(const config_t *cfg, const char *card, codec_t codec);

int  radioctl_fds(const radioctl_t *c, struct pollfd fds[RADIOCTL_MAX_FDS]);
void radioctl_on_ready(radioctl_t *c, int fd);
void radioctl_on_serial_result(radioctl_t *c, const sw_result_t *res);
void radioctl_tick(radioctl_t *c, uint64_t now_ms);

#endif /* SMARTSPOT_RADIOCTL_H */
