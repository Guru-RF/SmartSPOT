/* SmartSPOT — saved links, taken over by the program that is running.
 *
 * The setup pages (image/setup) change the links in the configuration file
 * while the daemon runs. The daemon reads that file once, at its start, and
 * builds its backends, the link table and the home selection from it. This is
 * how a saved change becomes the running one without somebody on SSH:
 *
 *   - whoever saved writes the file, and then a word it has not used before
 *     into the MARKER. Nothing else is watched: a file edited by hand, or by
 *     the daemon's own set_config, starts nothing here. Taking the marker away
 *     takes back a save that still waits (not what is in the file).
 *   - the daemon looks at the marker once a second, lets saves that follow each
 *     other settle, reads the file and compares it with what it runs on
 *     (apply_diff). The slot map and networks that are off are taken over on
 *     the spot. Everything else of the links needs a new start.
 *   - for that the daemon ends ITSELF (exit status APPLY_EXIT), from its own
 *     main loop, in a turn in which nothing is going on (engine_busy): nobody
 *     outside can know that without a race. systemd starts it again, with every
 *     start condition of the unit; a unit that was stopped stays stopped.
 *   - anything outside the links that is different in the file (the radio, the
 *     sound card, ...) is not brought on the air by a change of a link: then
 *     nothing is restarted, and the status says so.
 *
 * What is running is said in the STATUS file in the runtime directory: which
 * marker the program was started on, and what it is waiting for. It also holds
 * the note for the next start: not to speak, and what was selected.
 *
 * Only when the unit asks for it (SMARTSPOT_LINKS_SAVED names the marker; in
 * the image smartspotd.service.d/15-links.conf does). Without it nothing here
 * runs and the daemon never ends by itself.
 */
#ifndef SMARTSPOT_APPLY_H
#define SMARTSPOT_APPLY_H

#include <stdbool.h>
#include <stdint.h>

#include "config.h"

#define APPLY_ENV   "SMARTSPOT_LINKS_SAVED"
#define APPLY_EXIT  75      /* "start me again": RestartForceExitStatus= of the unit */
#define APPLY_WORD  65      /* the longest marker, with its end */

/* What it takes to run on another configuration, the most that any part of it needs. */
typedef enum {
    APPLY_SAME = 0,         /* nothing                                                */
    APPLY_LIVE,             /* tables only: slots, networks that are off              */
    APPLY_RESTART,          /* a new start                                            */
    APPLY_OTHER,            /* settings that are not links are different too          */
} apply_diff_t;

/* loaded: what the program was started on. live: the same as it is in memory now (the daemon's own
 * set_config changes a few settings while it runs). now: what is in the file. */
apply_diff_t apply_diff(const config_t *loaded, const config_t *live, const config_t *now);

/* For the start after this one: what was selected. */
typedef struct {
    char     link[16];      /* the link, as [slots] calls it ("svxlink2"); "": none        */
    char     name[256];     /* and where it goes: a TG means something on that network only */
    bool     home;          /* on the link's own default                                   */
    uint32_t tg;
    char     call[24];      /* EchoLink: the station, when it was chosen by its callsign    */
    bool     locked;        /* *0#: stay there                                             */
} apply_note_t;

typedef struct apply apply_t;

/* NULL when there is nothing to do here: no marker named, or no directory for the status.
 * To be called BEFORE the configuration is read: what is read after the marker is at least as new. */
apply_t *apply_new(const char *marker, const char *run_dir);
void     apply_free(apply_t *a);

/* What the program before this one left behind, when it ended to be started again; else NULL. */
const apply_note_t *apply_resumed(const apply_t *a);

/* The configuration this program runs on, as it was read. */
void apply_loaded(apply_t *a, const config_t *cfg);

typedef enum {
    APPLY_NOTHING = 0,
    APPLY_TABLES,           /* live now has other tables: map the slots anew, tell the dashboards */
    APPLY_LEAVE,            /* this is the moment: apply_leave(), then end with APPLY_EXIT        */
} apply_todo_t;

/* Once per turn of the main loop, after everything in it was dealt with. busy: what is going on
 * (one word), NULL when nothing is. */
apply_todo_t apply_tick(apply_t *a, config_t *live, const char *busy, uint64_t now_ms);

/* Leave the note for the next start; false when that did not work (then do not end). */
bool apply_leave(apply_t *a, const apply_note_t *note);

#endif /* SMARTSPOT_APPLY_H */
