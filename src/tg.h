/* SmartSPOT — talkgroup helpers.
 *
 * Phase 1 needs only the monitor-list parse: the config `monitor_tgs` string
 * uses svxlink notation like "8++, 23+, 50" where trailing '+' marks priority
 * (a portal concept). The MsgTgMonitor wire message carries only the numeric
 * IDs, so we strip the markers and return the IDs. The fuller TG model
 * (selected/muted/lock) arrives with the engine FSM in Phase 2.
 */
#ifndef SMARTSPOT_TG_H
#define SMARTSPOT_TG_H

#include <stdint.h>

/* Parse "8++,23+,50" into out[] (up to max ids). Returns the count. */
int tg_parse_list(const char *s, uint32_t *out, int max);

/* Like tg_parse_list but also returns each TG's priority = the number of trailing
 * '+' markers (0 = none). Fills ids[] + prios[] in parallel; returns the count. */
int tg_parse_list_prio(const char *s, uint32_t *ids, int8_t *prios, int max);

/* Copy `src` (n ids) into out, dropping any equal to `exclude` (the selected
 * TG, which MsgTgMonitor must not include). Returns the resulting count. */
int tg_exclude(const uint32_t *src, int n, uint32_t exclude, uint32_t *out, int max);

#endif /* SMARTSPOT_TG_H */
