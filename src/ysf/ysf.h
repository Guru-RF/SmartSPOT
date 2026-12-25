/*
 * ysf.h — YSF / Fusion (C4FM) backend, a sibling of the D-STAR module. One worker
 * thread keeps this hotspot linked to a YSFReflector (UDP 42000) and bridges audio
 * between the engine's Opus@16k frames and YSF DN-mode AMBE+2 voice — transcoded
 * through the node's vocoder (src/vocoder) as AMBE+2 3600x2450, by default on the
 * shared AMBE-3000 stick in DMR mode (YSF DN voice == DMR AMBE+2).
 *
 * Public surface mirrors dstar.h / echolink.h so the engine + main loop wire it
 * the same way. Selects by bare numeric TG (the DG-ID), echolink-style.
 */
#ifndef SMARTSPOT_YSF_YSF_H
#define SMARTSPOT_YSF_YSF_H

#include <stdbool.h>
#include <stdint.h>

#include "../config.h"          /* ysf_config_t, audio_config_t */
#include "../vocoder/vocoder.h" /* vocoder_t: hardware stick and/or software plugin */

typedef enum {
    YSF_CONNECTED,       /* linked to the reflector  */
    YSF_DISCONNECTED,    /* link dropped             */
    YSF_TALKER_START,    /* inbound DG-ID audio began */
    YSF_TALKER_STOP,     /* inbound DG-ID audio ended  */
} ysf_event_type_t;

typedef struct {
    ysf_event_type_t type;
    uint32_t         src;
    uint32_t         dst;      /* the DG-ID / talkgroup (e.g. 18) */
    char             call[16]; /* talker callsign (from the YSFD/DCH) */
} ysf_event_t;

typedef struct ysf ysf_t;

ysf_t *ysf_new(const ysf_config_t *cfg, const audio_config_t *acfg, vocoder_t *voc);
int    ysf_start(ysf_t *y);
void   ysf_stop(ysf_t *y);
void   ysf_free(ysf_t *y);

bool   ysf_connected(const ysf_t *y);

int    ysf_send_audio(ysf_t *y, const uint8_t *opus, int len);   /* 0/-1 (-1 also: no encoder) */
void   ysf_tx_stop(ysf_t *y);
void   ysf_select(ysf_t *y, uint32_t tg);   /* DG-ID; 0 = none */

int    ysf_event_fd(const ysf_t *y);
int    ysf_get_event(ysf_t *y, ysf_event_t *out);   /* 0/-1 */

int    ysf_rx_audio_fd(const ysf_t *y);
int    ysf_rx_audio_pop(ysf_t *y, uint8_t *out, int cap);   /* len/-1 */

#endif /* SMARTSPOT_YSF_YSF_H */
