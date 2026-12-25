/* SmartSPOT — DTMF command grammar (ARCHITECTURE.md §8).
 *
 * A sequence starts with '*' or '#' and ends with a terminating '#':
 *   *<slot><TG>#   select <TG>/node on the link mapped to DTMF <slot> (0-9)
 *   **<slot><id>#  private/unit call on <slot>'s link (e.g. BrandMeister)
 *   *#         park -> TG 0 (idle / monitor-only)
 *   **#        talkgroup / reflector status announce
 *   *0#        lock the current channel (permanently monitor the selected TG)
 *   #<code>#   feature command (config-driven code.* map)
 *
 * The slot -> backend map is config-driven ([slots] in the config); the parser
 * only extracts the slot digit + argument, and the engine resolves the slot to
 * a link (svxlink / additional svxlink / brandmeister / allstar).
 *
 * The accumulator is fed one digit at a time; it ignores leading digits that
 * are not a '*' or '#' start, and resets on an inter-digit timeout.
 */
#ifndef SMARTSPOT_COMMAND_H
#define SMARTSPOT_COMMAND_H

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    CMD_NONE = 0,
    CMD_SELECT_TG,     /* tg valid               */
    CMD_PARK,          /* select TG 0            */
    CMD_STATUS,        /* announce status        */
    CMD_LOCK,          /* lock/permanently-monitor the current TG */
    CMD_FEATURE,       /* code[] valid           */
    CMD_INVALID,       /* recognized start, bad body */
} command_type_t;

typedef enum {
    NET_SVXLINK = 0,    /* SvxReflector (*1<tg>#)                 */
    NET_BRANDMEISTER,   /* BrandMeister DMR (*2<tg># / **2<id>#)  */
    NET_ALLSTAR,        /* AllStarLink (*3<node>#)                */
} net_kind_t;

typedef struct {
    command_type_t type;
    int            slot;       /* CMD_SELECT_TG: DTMF slot digit 0-9    */
    bool           priv;       /* CMD_SELECT_TG: private/unit call (**) */
    uint32_t       tg;
    char           code[16];
} command_action_t;

typedef struct {
    char buf[20];
    int  len;
    bool overflow;   /* sequence exceeded the buffer -> reject as invalid */
} command_t;

void command_init(command_t *c);
void command_reset(command_t *c);

/* Feed one DTMF digit. Returns:
 *   1  a complete command terminated this digit (out is filled),
 *   0  still accumulating,
 *  -1  the digit was ignored (no command in progress / not a start char). */
int command_feed(command_t *c, char digit, command_action_t *out);

/* True while a command is being accumulated (a start char was seen). */
int command_active(const command_t *c);

#endif /* SMARTSPOT_COMMAND_H */
