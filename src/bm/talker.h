/*
 * talker.h — caller-ID helpers (see SEND_TALKERS.md).
 *   - strip a SvxLink callsign postfix for DMR (N0CALL-IPHO -> N0CALL)
 *   - (later) build the DMR Talker Alias and the HTTPS talker push
 */
#ifndef SVXBRIDGE_TALKER_H
#define SVXBRIDGE_TALKER_H

#include <stddef.h>
#include <stdint.h>

/*
 * Normalise a reflector callsign into a bare DMR callsign: take everything up
 * to the first '-', '/' or space, keep only [A-Z0-9], upper-case.
 * Writes a NUL-terminated string into out (cap bytes).
 */
void talker_strip_callsign(const char *in, char *out, size_t cap);

/*
 * Callsign -> DMR id lookup, loaded from a radioid.net user.csv
 * (RADIO_ID,CALLSIGN,...). Lets the bridge transmit with the operator's own
 * DMR id so BrandMeister shows the real caller.
 */
int      talker_db_load(const char *path);     /* #entries, <0 on error    */
uint32_t talker_db_lookup(const char *callsign); /* 0 if not found          */
/* DMR id -> callsign + operator first name (radioid FIRST_NAME). Each is written
 * to its out buffer ("" if not found / no name on file); either out pair may be
 * NULL. 0 = found, <0 = not. */
int      talker_db_lookup_id(uint32_t id, char *call_out, size_t call_cap,
                             char *name_out, size_t name_cap);
void     talker_db_free(void);

/*
 * Make sure the user_db at `path` exists and is reasonably fresh: if it is
 * missing, or older than max_age_days (0 = never auto-fetch — keep whatever is
 * there), download it from `url` (a radioid.net user.csv) via curl into a temp
 * file and atomically rename it into place. An existing copy is preserved if the
 * download fails. Returns 1 = fetched fresh, 0 = kept existing / nothing to do,
 * <0 = a needed fetch failed (no usable copy).
 * BLOCKING (forks curl and waits up to ~3 min) — for startup use the async wrapper.
 */
int      talker_db_fetch(const char *url, const char *path, int max_age_days);

/*
 * Fire-and-forget the fetch on a detached thread, then talker_db_load() the
 * result (atomically swapped under the DB lock) so a refresh never stalls the
 * radio bring-up. Load any cached copy synchronously first; this only swaps in a
 * fresher one when it lands. Retries a few times so a clock-less first boot
 * (TLS-before-NTP) still succeeds once time syncs. Returns 1 if the thread
 * started, 0 if disabled (empty url/path), <0 on error.
 */
int      talker_db_refresh_async(const char *url, const char *path, int max_age_days);

#endif /* SVXBRIDGE_TALKER_H */
