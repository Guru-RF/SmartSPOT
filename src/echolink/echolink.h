/*
 * echolink.h — EchoLink network client (VoIP, GSM 06.10 over RTP), a sibling of
 * the AllStar module. One worker thread keeps this hotspot logged into the
 * EchoLink directory (servers.echolink.org, TCP 5200) and — once connected to a
 * node via *6<node># — bridges audio between the engine's Opus@16k frames and
 * EchoLink's GSM voice (UDP 5198 audio / 5199 control). See docs/echolink-protocol.md.
 *
 * The public surface mirrors allstar.h 1:1 so the engine + main loop wire it the
 * same way (poll the event/audio fds, feed engine_on_net_audio / _talker / _status).
 *
 * Threading: lock-free. Three SPSC frame_ring_t queues (tx/rx/evt) + two
 * non-blocking eventfds; selection/stop/connected are C11 atomics.
 */
#ifndef AH_ECHOLINK_ECHOLINK_H
#define AH_ECHOLINK_ECHOLINK_H

#include <stdbool.h>
#include <stdint.h>

#include "../config.h"   /* echolink_config_t, audio_config_t */

typedef enum {
    EL_CONNECTED,        /* a QSO is established (node connected)     */
    EL_DISCONNECTED,     /* the QSO ended                            */
    EL_TALKER_START,     /* inbound QSO audio began                  */
    EL_TALKER_STOP,      /* inbound QSO audio ended                  */
    EL_CALL_REJECT,      /* an outbound connect failed (node + cause) */
    EL_UNMONITORABLE,    /* node dropped the link too fast — gave up auto-reconnect */
} echolink_event_type_t;

typedef struct {
    echolink_event_type_t type;
    uint32_t              node;     /* peer node number, if known            */
    char                  call[16]; /* peer callsign if known (else "")       */
    int                   code;     /* cause code (EL_CALL_REJECT)            */
} echolink_event_t;

typedef struct echolink echolink_t;

/* node_callsign = the EchoLink callsign used for SDES when cfg->callsign is "". */
echolink_t *echolink_new(const echolink_config_t *cfg, const audio_config_t *acfg,
                         const char *node_callsign);
int   echolink_start(echolink_t *el);   /* spawn the worker thread */
void  echolink_stop(echolink_t *el);    /* join the worker thread  */
void  echolink_free(echolink_t *el);

bool  echolink_connected(const echolink_t *el);   /* a QSO is established */

/* TX: hand one captured Opus frame (engine local-RX audio) to the active QSO. */
int   echolink_send_audio(echolink_t *el, const uint8_t *opus, int len);   /* 0/-1 */
/* End the current outbound over. */
void  echolink_tx_stop(echolink_t *el);
/* Connect to node (set up a QSO); 0 = disconnect/idle. The engine reverts this to
 * the default node on the unlocked inactivity timer. */
void  echolink_select(echolink_t *el, uint32_t node);
/* Select by callsign (worker resolves it against the directory). */
void  echolink_select_call(echolink_t *el, const char *call);

int   echolink_event_fd(const echolink_t *el);
int   echolink_get_event(echolink_t *el, echolink_event_t *out);   /* 0/-1 */

int   echolink_rx_audio_fd(const echolink_t *el);
int   echolink_rx_audio_pop(echolink_t *el, uint8_t *out, int cap); /* len/-1 */

#endif /* AH_ECHOLINK_ECHOLINK_H */
