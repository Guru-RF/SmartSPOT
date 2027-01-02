/* SmartSPOT — per-radio policy / keying coordinator.
 *
 * Owns the runtime state of each radio and ties together gpio (PTT/COS),
 * audio (RX gate / TX feed), and the serial worker (SA818 programming).
 * Implements PTT keying discipline: assert carrier -> wait tx_delay -> stream
 * TX audio; on release -> stop audio -> hold tx_tail -> drop carrier.
 *
 * It does NOT touch the network. In later phases engine.c sits above this layer
 * and converts RF events <-> reflector actions; in Phase 0 main.c drives it
 * directly (COS logging, RSSI, optional local loopback).
 *
 * Forked from AetherLink270-Base (proto_channel_t -> local radio_channel_t).
 */
#ifndef SMARTSPOT_RADIO_H
#define SMARTSPOT_RADIO_H

#include <stdbool.h>
#include <stdint.h>

#include "config.h"
#include "gpio.h"
#include "audio.h"
#include "serial_worker.h"
#include "sa818.h"

/* The fixed channel a radio is programmed with. Frequencies in Hz, CTCSS as
 * table index 0..38 (0 = none), bandwidth 0=narrow/1=wide, squelch 0..8. */
typedef struct {
    uint32_t freq_tx_hz;
    uint32_t freq_rx_hz;
    uint8_t  bandwidth;
    uint8_t  ctcss_tx;
    uint8_t  ctcss_rx;
    uint8_t  squelch;
} radio_channel_t;

typedef struct {
    radio_channel_t channel;        /* freq/bw/ctcss/squelch       */
    int             volume;
    int             filter_emphasis, filter_highpass, filter_lowpass;   /* as the module was told last */
    rx_gate_t       rx_gate;
    bool            cos_open;
    bool            ptt;            /* transmit requested           */
    bool            carrier;        /* PTT GPIO currently asserted  */
    bool            tx_audio;       /* feeding DAC                  */
    int             last_rssi;      /* of the carrier that is there; -1 = none, or not known yet */
    char            firmware[48];   /* as the module reports it: sa818_firmware() */
} radio_state_t;

typedef struct radio_mgr radio_mgr_t;

radio_mgr_t *radio_mgr_new(const config_t *cfg, gpio_t *g, audio_t *a,
                           serial_worker_t *sw, sa818_t *const devs[]);
void         radio_mgr_free(radio_mgr_t *m);

int                  radio_mgr_count(const radio_mgr_t *m);
const radio_state_t *radio_mgr_state(const radio_mgr_t *m, int idx);
const radio_config_t*radio_mgr_config(const radio_mgr_t *m, int idx);

/* Actions. Channel/volume/filter are async (queued to the serial worker);
 * they update state optimistically and return 0 if queued. */
int  radio_set_channel(radio_mgr_t *m, int idx, const radio_channel_t *ch);
/* The same, read back, and the old channel again when the module does not take it.
 * The state changes with the result (SW_TRY_CHANNEL), not before. */
int  radio_try_channel(radio_mgr_t *m, int idx, const radio_channel_t *ch);
int  radio_set_volume(radio_mgr_t *m, int idx, int level);
int  radio_set_filter(radio_mgr_t *m, int idx, int emphasis, int highpass, int lowpass);
int  radio_set_rx_gate(radio_mgr_t *m, int idx, rx_gate_t gate);
void radio_ptt(radio_mgr_t *m, int idx, bool on);
void radio_request_rssi(radio_mgr_t *m, int idx);
/* Ask how strong the signal is, once for every opening of the squelch; to be called from the event loop. Not again and
 * again: on an SA868S every answer puts a loud tick in the audio that is being received (issue #12). */
void radio_rssi_once(radio_mgr_t *m, int idx);

/* Hand a received Opus packet (from the network) to the radio's TX path. */
int  radio_push_tx_audio(radio_mgr_t *m, int idx, const uint8_t *opus, int len);
/* Pop an encoded Opus packet captured from a radio (for sending to network). */
int  radio_pop_rx_audio(radio_mgr_t *m, int idx, uint8_t *out, int cap, uint8_t *gen_out);
/* Number of TX frames still queued for the DAC (lets the parrot pace itself). */
int  radio_tx_pending(radio_mgr_t *m, int idx);
/* Drop any queued TX frames (abort a preempted network over / parrot replay). */
void radio_tx_discard(radio_mgr_t *m, int idx);
/* Drop any queued RX frames from the just-ended over (call at COS open). */
void radio_rx_discard(radio_mgr_t *m, int idx);
/* What is received, brought to one level for the links: audio.h. */
void radio_set_normalize(radio_mgr_t *m, int idx, bool on);
bool radio_rx_norm(radio_mgr_t *m, int idx, float *in_db, float *gain_db);
/* What the links give the transmitter, brought to one level ([tx] normalize): audio.h. */
void radio_set_net_level(radio_mgr_t *m, int idx, bool on);
void radio_net_level_reset(radio_mgr_t *m, int idx);

/* Sub-audible tones in software: audio.h. With [ctcss] software the hotspot's module (config_ctcss_soft()) is never
 * given a tone of its own: every channel it is told has none both ways (radio_set_channel, radio_try_channel), whatever the state says. */
void radio_ctcss_rx(radio_mgr_t *m, int idx, uint64_t tones);
int  radio_ctcss_heard(radio_mgr_t *m, int idx);
void radio_ctcss_tx(radio_mgr_t *m, int idx, int tone, bool announce);
void radio_ctcss_filter(radio_mgr_t *m, int idx, bool on);
/* What the next data frame under the voice says (audio_subaudio()); NULL: none is begun. */
void radio_subaudio(radio_mgr_t *m, int idx, const subaudio_info_t *info);
/* The module's three filters, as the configuration has them now: config_module_filter(). -1: nobody to tell (no
 * module). */
int  radio_sync_filter(radio_mgr_t *m, int idx);

/* Announcements: play a locally-rendered PCM clip into the TX path (key PTT
 * first), poll busy, or abort. RX metering drives the input auto-tune. */
int  radio_announce_play(radio_mgr_t *m, int idx, const int16_t *pcm, int n);
bool radio_announce_busy(radio_mgr_t *m, int idx);
void radio_announce_stop(radio_mgr_t *m, int idx);
/* The output test's tones: audio.h. Key PTT as for a clip. */
int  radio_tone_start(radio_mgr_t *m, int idx, tone_t what, int max_ms);
bool radio_tone_on(radio_mgr_t *m, int idx);
void radio_tone_stop(radio_mgr_t *m, int idx);
/* Mixed announce (TG follow-ID summed under the live feed at pct%). No PTT of
 * its own — rides the feed's carrier. _full ramps it to 100% (feed ended). */
int  radio_announce_mix(radio_mgr_t *m, int idx, const int16_t *pcm, int n, int pct);
bool radio_announce_mix_busy(radio_mgr_t *m, int idx);
void radio_announce_mix_full(radio_mgr_t *m, int idx);
void radio_announce_mix_stop(radio_mgr_t *m, int idx);
void radio_request_tx_trim(radio_mgr_t *m, int idx, int samples);
void radio_meter_enable(radio_mgr_t *m, int idx, bool on);
int  radio_meter_peak(radio_mgr_t *m, int idx);
/* What the voice gate made of the over: audio.h. */
bool radio_gate_look(radio_mgr_t *m, int idx, audio_gate_t *out);
/* RX calibration: audio.h. */
bool radio_cal_start(radio_mgr_t *m, int idx, int max_ms);
void radio_cal_again(radio_mgr_t *m, int idx);
void radio_cal_stop(radio_mgr_t *m, int idx);
bool radio_cal_look(radio_mgr_t *m, int idx, audio_cal_t *out);
bool radio_cal_judge(radio_mgr_t *m, int idx, cal_result_t *out);
int  radio_set_capture_gain(radio_mgr_t *m, int pct);   /* runtime WM8960 capture % */

/* Event-loop hooks. */
/* Handle a COS edge for radio idx; returns true if cos_open changed. */
bool radio_on_cos_event(radio_mgr_t *m, int idx);
/* Apply a serial worker result (updates rssi etc). */
void radio_on_serial_result(radio_mgr_t *m, const sw_result_t *res);
/* Is this an answer to radio_request_rssi() about the carrier that is there now? The module takes its time, and the squelch can
 * have closed, and opened for somebody else, since it was asked. (status: whether it said anything.) */
bool radio_rssi_now(const radio_mgr_t *m, const sw_result_t *res);
/* Advance PTT delay/tail timers. Returns ms until the next deadline, or -1. */
int  radio_tick(radio_mgr_t *m, uint64_t now_ms);

#endif /* SMARTSPOT_RADIO_H */
