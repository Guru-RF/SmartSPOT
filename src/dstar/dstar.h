/* SmartSPOT — D-STAR (DCS/XLX reflector) network backend.
 *
 * A reflector-shaped client (mirrors brandmeister.h) that talks the DCS protocol
 * to a DCS/XLX D-STAR reflector and transcodes between the hotspot's Opus 16 kHz
 * audio and D-STAR AMBE through the node's vocoder (src/vocoder: by default the
 * same DVSI AMBE-3000 stick BrandMeister uses).
 * Selected over the air with the *4<module># DTMF prefix; the engine routes
 * audio to it vs. the reflector via its current-network selector.
 *
 * DCS links to ONE module per connection: selecting a different module relinks.
 * The numeric DTMF "talkgroup" maps to a module letter: 1=A 2=B 3=Q (dstar_module_letter).
 *
 * Runs one worker thread: link -> keepalive (5 s poll, 60 s relink), plus the
 * bidirectional transcode (Opus<->PCM<->8k<->AMBE<->DCS DV<->UDP). The main loop
 * drives it through the thread-safe API below (same shape as brandmeister_*).
 */
#ifndef SMARTSPOT_DSTAR_BACKEND_H
#define SMARTSPOT_DSTAR_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "../config.h"       /* dstar_config_t, audio_config_t */
#include "../vocoder/vocoder.h" /* vocoder_t: hardware stick and/or software plugin */

typedef enum {
    DS_CONNECTED,
    DS_DISCONNECTED,
    DS_TALKER_START,   /* inbound D-STAR over began */
    DS_TALKER_STOP,    /* inbound D-STAR over ended */
} dstar_event_type_t;

typedef struct {
    dstar_event_type_t type;
    uint32_t           src;    /* unused for D-STAR (no numeric source id) */
    uint32_t           dst;    /* the module number we are linked to (1/2/3) */
    char               call[16]; /* talker callsign (MY1) if present, else "" */
} dstar_event_t;

typedef struct dstar dstar_t;

/* The DTMF-selectable D-STAR modules, in order — the single source of truth for
 * the letter<->code map. The control API snapshot ("modules" per D-STAR link),
 * the dashboard dropdown, and the module command all read it from here. */
typedef struct { char letter; uint32_t code; } dstar_module_t;
#define DSTAR_MODULE_COUNT 26
extern const dstar_module_t dstar_modules[DSTAR_MODULE_COUNT];

/* Map a numeric DTMF talkgroup to a D-STAR module letter (1=A..26=Z; else 'B'). */
char dstar_module_letter(uint32_t tg);
/* Map a module letter to its numeric DTMF code (A=1..Z=26; else 2 = B). */
uint32_t dstar_module_code(char letter);

/* Create the client. `voc` is the node's vocoder (D-STAR AMBE codec; not owned/
 * freed here, and it must outlive the client). Does not connect; call
 * dstar_start. NULL on failure. */
dstar_t *dstar_new(const dstar_config_t *dcfg, const audio_config_t *acfg,
                   vocoder_t *voc);
int   dstar_start(dstar_t *ds);   /* spawn the worker thread */
void  dstar_stop(dstar_t *ds);    /* join the worker thread  */
void  dstar_free(dstar_t *ds);

bool  dstar_connected(const dstar_t *ds);

/* TX: hand one captured Opus frame (the engine's local-RX audio) to D-STAR. 0/-1.
 * -1 also when no vocoder backend can encode D-STAR AMBE (logged, rate-limited). */
int   dstar_send_audio(dstar_t *ds, const uint8_t *opus, int len);
/* End the current outbound over (send the D-STAR terminator frame). */
void  dstar_tx_stop(dstar_t *ds);
/* Select a module by numeric DTMF tg (1=A 2=B 3=Q). Relinks if it changed. */
void  dstar_select(dstar_t *ds, uint32_t module_tg);

/* Events (worker -> main): add the fd to poll(), drain with get_event. */
int   dstar_event_fd(const dstar_t *ds);
int   dstar_get_event(dstar_t *ds, dstar_event_t *out);   /* 0/-1 */

/* Decoded inbound audio as Opus (worker -> main); feed to engine_on_net_audio. */
int   dstar_rx_audio_fd(const dstar_t *ds);
int   dstar_rx_audio_pop(dstar_t *ds, uint8_t *out, int cap); /* len/-1 */

#endif /* SMARTSPOT_DSTAR_BACKEND_H */
