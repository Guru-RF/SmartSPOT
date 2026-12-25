/*
 * allstar.h — AllStarLink network client (IAX2), a sibling of the BrandMeister
 * module. One worker thread keeps this hotspot registered as a node on the
 * public AllStarLink network (register.allstarlink.org) and — once connected to
 * a node via *3<node># — bridges audio between the engine's Opus@16k frames and
 * IAX2 G.711 µ-law @8k (no vocoder).
 *
 * The public surface mirrors brandmeister.h 1:1 so the engine + main loop wire
 * it the same way (poll the event/audio fds, feed engine_on_net_audio /
 * engine_on_net_status with NET_ALLSTAR).
 *
 * Threading: lock-free. Three SPSC frame_ring_t queues (tx/rx/evt) + two
 * non-blocking eventfds; selection/stop/connected are C11 atomics.
 */
#ifndef AH_ALLSTAR_ALLSTAR_H
#define AH_ALLSTAR_ALLSTAR_H

#include <stdbool.h>
#include <stdint.h>

#include "../config.h"   /* allstar_config_t, audio_config_t */

typedef enum {
    AS_CONNECTED,        /* registered on the ASL network        */
    AS_DISCONNECTED,     /* registration lost                    */
    AS_TALKER_START,     /* inbound call audio began             */
    AS_TALKER_STOP,      /* inbound call audio ended             */
    AS_CALL_REJECT,      /* an outbound call was refused (node + cause code) */
} allstar_event_type_t;

typedef struct {
    allstar_event_type_t type;
    uint32_t             node;     /* peer node number (talker), if known   */
    char                 call[16]; /* peer callsign if resolvable (else "")  */
    int                  code;     /* cause code (AS_CALL_REJECT)            */
} allstar_event_t;

typedef struct allstar allstar_t;

/* node_callsign = the callsign used for outbound calls (CALLING_NAME). */
allstar_t *allstar_new(const allstar_config_t *cfg, const audio_config_t *acfg,
                       const char *node_callsign);
int   allstar_start(allstar_t *as);   /* spawn the worker thread */
void  allstar_stop(allstar_t *as);    /* join the worker thread  */
void  allstar_free(allstar_t *as);

bool  allstar_connected(const allstar_t *as);   /* registered on the network */

/* TX: hand one captured Opus frame (engine local-RX audio) to the active call. */
int   allstar_send_audio(allstar_t *as, const uint8_t *opus, int len);   /* 0/-1 */
/* End the current outbound over. */
void  allstar_tx_stop(allstar_t *as);
/* Connect to node (set up an IAX2 call); 0 = disconnect/idle. The engine reverts
 * this to the default node on the unlocked inactivity timer. */
void  allstar_select(allstar_t *as, uint32_t node);

int   allstar_event_fd(const allstar_t *as);
int   allstar_get_event(allstar_t *as, allstar_event_t *out);   /* 0/-1 */

int   allstar_rx_audio_fd(const allstar_t *as);
int   allstar_rx_audio_pop(allstar_t *as, uint8_t *out, int cap); /* len/-1 */

#endif /* AH_ALLSTAR_ALLSTAR_H */
