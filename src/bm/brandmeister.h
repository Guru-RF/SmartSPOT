/* SmartSPOT — BrandMeister DMR network.
 *
 * A reflector-shaped client (mirrors reflector.h) that talks the Homebrew/MMDVM
 * protocol to a BrandMeister master and transcodes between the hotspot's Opus
 * 16 kHz audio and DMR AMBE+2 through the node's vocoder (src/vocoder: the DVSI
 * AMBE-3000 stick by default). Selected over the air
 * with the *2<tg># / **2<id># DTMF prefixes; the engine routes audio to it vs
 * the reflector via its current-network selector.
 *
 * Runs one worker thread: login -> keepalive, plus the bidirectional transcode
 * (Opus<->PCM<->8k<->AMBE<->DMR burst<->DMRD/UDP). The main loop drives it
 * through the thread-safe API below (same shape as reflector_*).
 */
#ifndef SMARTSPOT_BRANDMEISTER_H
#define SMARTSPOT_BRANDMEISTER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "../config.h"   /* brandmeister_config_t, audio_config_t */
#include "dmr.h"         /* DMR_TA_TEXT_MAX */
#include "../vocoder/vocoder.h" /* vocoder_t: hardware stick and/or software plugin */

typedef enum {
    BM_CONNECTED,
    BM_DISCONNECTED,
    BM_TALKER_START,   /* inbound BM call began  */
    BM_TALKER_STOP,    /* inbound BM call ended  */
    BM_TALKER_ALIAS,   /* the talker of the call that plays said who it is: alias (DMR Talker Alias) */
} bm_event_type_t;

typedef struct {
    bm_event_type_t type;
    uint32_t        src;   /* DMR source id (talker)            */
    uint32_t        dst;   /* TG / private dest                 */
    char            call[16]; /* talker callsign if resolvable (else "") */
    char            name[24]; /* talker first name (radioid), else ""    */
    char            alias[DMR_TA_TEXT_MAX]; /* BM_TALKER_ALIAS, of the stream from src: checked UTF-8
                                             * without control signs (dmr.c); "" takes it back */
} bm_event_t;

typedef struct brandmeister brandmeister_t;

/* Create the client. `freq_hz` is the radio's frequency (RPTC rx/tx freq).
 * `voc` is the node's vocoder (AMBE+2 codec; not owned/freed here, and it must
 * outlive the client). Does not connect; call brandmeister_start. NULL on failure. */
brandmeister_t *brandmeister_new(const brandmeister_config_t *bcfg,
                                 const audio_config_t *acfg, uint32_t freq_hz,
                                 vocoder_t *voc);
int   brandmeister_start(brandmeister_t *bm);   /* spawn the worker thread */
void  brandmeister_stop(brandmeister_t *bm);    /* join the worker thread  */
void  brandmeister_free(brandmeister_t *bm);

bool  brandmeister_connected(const brandmeister_t *bm);

/* TX: hand one captured Opus frame (the engine's local-RX audio) to BM. 0/-1.
 * -1 also when no vocoder backend can encode AMBE+2 (logged, rate-limited). */
int   brandmeister_send_audio(brandmeister_t *bm, const uint8_t *opus, int len);
/* End the current outbound over (send the DMR terminator). */
void  brandmeister_tx_stop(brandmeister_t *bm);
/* Set the destination: group TG (priv=0) or private/unit call (priv=1).
 * The engine reverts this to the default TG on the unlocked-TG inactivity timer. */
void  brandmeister_select(brandmeister_t *bm, uint32_t dst, int priv);

/* Events (worker -> main): add the fd to poll(), drain with get_event. */
int   brandmeister_event_fd(const brandmeister_t *bm);
int   brandmeister_get_event(brandmeister_t *bm, bm_event_t *out);   /* 0/-1 */

/* Decoded inbound audio as Opus (worker -> main); feed to engine_on_net_audio. */
int   brandmeister_rx_audio_fd(const brandmeister_t *bm);
int   brandmeister_rx_audio_pop(brandmeister_t *bm, uint8_t *out, int cap); /* len/-1 */

/* ---- AMBE-stick detection (Phase A) ---------------------------------- */
int brandmeister_ambe_probe(const char *device, int baud, char *id_out, size_t id_cap);
int brandmeister_ambe_find(const char *hint, int baud,
                           char *found, size_t found_cap,
                           char *id_out, size_t id_cap);

#endif /* SMARTSPOT_BRANDMEISTER_H */
