#include "radio.h"
#include "mixer.h"
#include "util.h"
#include "log.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct radio_mgr {
    radio_channel_t  trying[CFG_MAX_RADIOS];    /* SW_TRY_CHANNEL under way */
    const config_t  *cfg;
    gpio_t          *gpio;
    audio_t         *audio;
    serial_worker_t *sw;
    int              n;

    radio_state_t    st[CFG_MAX_RADIOS];
    unsigned         carrier[CFG_MAX_RADIOS];   /* another number whenever the squelch moves */
    bool             rssi_asked[CFG_MAX_RADIOS]; /* ... and whether the module was asked about this one */
    uint64_t         tx_delay_deadline[CFG_MAX_RADIOS];  /* 0 = none */
    uint64_t         tx_tail_deadline[CFG_MAX_RADIOS];
};

radio_mgr_t *radio_mgr_new(const config_t *cfg, gpio_t *g, audio_t *a,
                           serial_worker_t *sw, sa818_t *const devs[])
{
    radio_mgr_t *m = calloc(1, sizeof *m);
    if (!m)
        return NULL;
    m->cfg = cfg;
    m->gpio = g;
    m->audio = a;
    m->sw = sw;
    m->n = cfg->n_radios;

    for (int i = 0; i < m->n; i++) {
        const radio_config_t *rc = &cfg->radios[i];
        radio_state_t *s = &m->st[i];
        s->channel.freq_tx_hz = rc->freq_tx_hz;
        s->channel.freq_rx_hz = rc->freq_rx_hz;
        s->channel.bandwidth  = (uint8_t)rc->bandwidth;
        s->channel.ctcss_tx   = (uint8_t)rc->ctcss_tx;
        s->channel.ctcss_rx   = (uint8_t)rc->ctcss_rx;
        s->channel.squelch    = (uint8_t)rc->squelch;
        s->volume          = rc->volume;
        module_filter_t f = config_module_filter(cfg, i);       /* as main.c told the module at the start */
        s->filter_emphasis = f.emphasis;
        s->filter_highpass = f.highpass;
        s->filter_lowpass  = f.lowpass;
        s->rx_gate         = rc->rx_gate;
        s->last_rssi       = -1;
        if (devs && devs[i])
            snprintf(s->firmware, sizeof s->firmware, "%s", sa818_firmware(devs[i]));
        /* sync the initial COS level into the audio engine */
        s->cos_open = gpio_cos_read(g, i);
        audio_set_cos(a, i, s->cos_open);
        audio_set_rx_gate(a, i, s->rx_gate);
    }
    return m;
}

void radio_mgr_free(radio_mgr_t *m) { free(m); }

int                   radio_mgr_count(const radio_mgr_t *m) { return m->n; }
const radio_state_t  *radio_mgr_state(const radio_mgr_t *m, int idx)
{
    return (idx >= 0 && idx < m->n) ? &m->st[idx] : NULL;
}
const radio_config_t *radio_mgr_config(const radio_mgr_t *m, int idx)
{
    return (idx >= 0 && idx < m->n) ? &m->cfg->radios[idx] : NULL;
}

/* The tone the module itself is given: none while this program makes and finds them ([ctcss] software). */
static int module_tone(const radio_mgr_t *m, int idx, int tone) { return config_ctcss_soft(m->cfg, idx) ? 0 : tone; }

int radio_set_channel(radio_mgr_t *m, int idx, const radio_channel_t *ch)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    m->st[idx].channel = *ch;
    sw_cmd_t c = {
        .type = SW_SET_CHANNEL, .radio_idx = (uint8_t)idx,
        .bw = ch->bandwidth, .tx_hz = ch->freq_tx_hz, .rx_hz = ch->freq_rx_hz,
        .ctcss_tx = module_tone(m, idx, ch->ctcss_tx), .ctcss_rx = module_tone(m, idx, ch->ctcss_rx), .squelch = ch->squelch,
    };
    return serial_worker_submit(m->sw, &c);
}

int radio_try_channel(radio_mgr_t *m, int idx, const radio_channel_t *ch)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    const radio_channel_t *is = &m->st[idx].channel;
    sw_cmd_t c = {
        .type = SW_TRY_CHANNEL, .radio_idx = (uint8_t)idx,
        .bw = ch->bandwidth, .tx_hz = ch->freq_tx_hz, .rx_hz = ch->freq_rx_hz,
        .ctcss_tx = module_tone(m, idx, ch->ctcss_tx), .ctcss_rx = module_tone(m, idx, ch->ctcss_rx), .squelch = ch->squelch,
        .was = { .bw = is->bandwidth, .tx_freq_hz = is->freq_tx_hz, .rx_freq_hz = is->freq_rx_hz,
                 .tx_ctcss = module_tone(m, idx, is->ctcss_tx), .squelch = is->squelch, .rx_ctcss = module_tone(m, idx, is->ctcss_rx) },
    };
    if (serial_worker_submit(m->sw, &c) != 0)
        return -1;
    m->trying[idx] = *ch;
    if (m->audio) audio_rx_moved(m->audio, idx);
    return 0;
}

int radio_set_volume(radio_mgr_t *m, int idx, int level)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    m->st[idx].volume = level;
    sw_cmd_t c = { .type = SW_SET_VOLUME, .radio_idx = (uint8_t)idx, .level = level };
    return serial_worker_submit(m->sw, &c);
}

void radio_ctcss_rx(radio_mgr_t *m, int idx, uint64_t tones) { if (m->audio) audio_ctcss_rx(m->audio, idx, tones); }
int  radio_ctcss_heard(radio_mgr_t *m, int idx) { return m->audio ? audio_ctcss_heard(m->audio, idx) : 0; }
void radio_ctcss_tx(radio_mgr_t *m, int idx, int tone, bool announce) { if (m->audio) audio_ctcss_tx(m->audio, idx, tone, announce); }
void radio_ctcss_filter(radio_mgr_t *m, int idx, bool on) { if (m->audio) audio_ctcss_filter(m->audio, idx, on); }
void radio_subaudio(radio_mgr_t *m, int idx, const subaudio_info_t *info) { if (m->audio) audio_subaudio(m->audio, idx, info); }

int radio_sync_filter(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n || !m->sw)
        return -1;
    module_filter_t f = config_module_filter(m->cfg, idx);
    return radio_set_filter(m, idx, f.emphasis, f.highpass, f.lowpass);
}

int radio_set_filter(radio_mgr_t *m, int idx, int emphasis, int highpass, int lowpass)
{
    if (idx < 0 || idx >= m->n || !m->sw)
        return -1;
    m->st[idx].filter_emphasis = emphasis;
    m->st[idx].filter_highpass = highpass;
    m->st[idx].filter_lowpass  = lowpass;
    sw_cmd_t c = { .type = SW_SET_FILTER, .radio_idx = (uint8_t)idx,
                   .emphasis = emphasis, .highpass = highpass, .lowpass = lowpass };
    return serial_worker_submit(m->sw, &c);
}

int radio_set_rx_gate(radio_mgr_t *m, int idx, rx_gate_t gate)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    m->st[idx].rx_gate = gate;
    audio_set_rx_gate(m->audio, idx, gate);
    return 0;
}

void radio_request_rssi(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n)
        return;
    sw_cmd_t c = { .type = SW_RSSI, .radio_idx = (uint8_t)idx, .carrier = m->carrier[idx] };
    serial_worker_submit(m->sw, &c);
}

void radio_rssi_once(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n || !m->st[idx].cos_open || m->rssi_asked[idx])
        return;
    m->rssi_asked[idx] = true;
    radio_request_rssi(m, idx);
}

int radio_push_tx_audio(radio_mgr_t *m, int idx, const uint8_t *opus, int len)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_tx_push(m->audio, idx, opus, len);
}

int radio_pop_rx_audio(radio_mgr_t *m, int idx, uint8_t *out, int cap, uint8_t *gen_out)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_rx_pop(m->audio, idx, out, cap, gen_out);
}

int radio_tx_pending(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_tx_pending(m->audio, idx);
}

void radio_tx_discard(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_tx_discard(m->audio, idx);
}

void radio_rx_discard(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_rx_discard(m->audio, idx);
}

void radio_set_normalize(radio_mgr_t *m, int idx, bool on) { audio_set_normalize(m->audio, idx, on); }
void radio_set_net_level(radio_mgr_t *m, int idx, bool on)  { if (idx >= 0 && idx < m->n) audio_set_net_level(m->audio, idx, on); }
void radio_net_level_reset(radio_mgr_t *m, int idx)         { if (idx >= 0 && idx < m->n) audio_net_level_reset(m->audio, idx); }
bool radio_gate_look(radio_mgr_t *m, int idx, audio_gate_t *out) { return audio_gate_look(m->audio, idx, out); }
bool radio_rx_norm(radio_mgr_t *m, int idx, float *in_db, float *gain_db) { return audio_rx_norm(m->audio, idx, in_db, gain_db); }

/* Announcements (CW/tone clips played into the TX path). The caller keys PTT
 * first so the tx_delay is honoured; the clip starts when TX audio enables. */
int radio_announce_play(radio_mgr_t *m, int idx, const int16_t *pcm, int n)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_announce_play(m->audio, idx, pcm, n);
}
bool radio_announce_busy(radio_mgr_t *m, int idx)
{
    return (idx >= 0 && idx < m->n) && audio_announce_busy(m->audio, idx);
}
void radio_announce_stop(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_announce_stop(m->audio, idx);
}
int radio_tone_start(radio_mgr_t *m, int idx, tone_t what, int max_ms)
{
    return idx >= 0 && idx < m->n ? audio_tone_start(m->audio, idx, what, max_ms) : -1;
}
bool radio_tone_on(radio_mgr_t *m, int idx)
{
    return (idx >= 0 && idx < m->n) && audio_tone_on(m->audio, idx);
}
void radio_tone_stop(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_tone_stop(m->audio, idx);
}
int radio_announce_mix(radio_mgr_t *m, int idx, const int16_t *pcm, int n, int pct)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_announce_mix(m->audio, idx, pcm, n, pct);
}
bool radio_announce_mix_busy(radio_mgr_t *m, int idx)
{
    return (idx >= 0 && idx < m->n) && audio_announce_mix_busy(m->audio, idx);
}
void radio_announce_mix_full(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_announce_mix_full(m->audio, idx);
}
void radio_announce_mix_stop(radio_mgr_t *m, int idx)
{
    if (idx >= 0 && idx < m->n)
        audio_announce_mix_stop(m->audio, idx);
}
void radio_request_tx_trim(radio_mgr_t *m, int idx, int samples)
{
    if (idx >= 0 && idx < m->n)
        audio_request_tx_trim(m->audio, idx, samples);
}

/* RX level metering for the input auto-tune (#09#). */
void radio_meter_enable(radio_mgr_t *m, int idx, bool on)
{
    if (idx >= 0 && idx < m->n)
        audio_meter_enable(m->audio, idx, on);
}
int radio_meter_peak(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n)
        return -1;
    return audio_meter_peak(m->audio, idx);
}

bool radio_cal_start(radio_mgr_t *m, int idx, int max_ms) { return audio_cal_start(m->audio, idx, max_ms); }
void radio_cal_again(radio_mgr_t *m, int idx)             { audio_cal_again(m->audio, idx); }
void radio_cal_stop(radio_mgr_t *m, int idx)              { audio_cal_stop(m->audio, idx); }
bool radio_cal_look(radio_mgr_t *m, int idx, audio_cal_t *out)   { return audio_cal_look(m->audio, idx, out); }
bool radio_cal_judge(radio_mgr_t *m, int idx, cal_result_t *out) { return audio_cal_judge(m->audio, idx, out); }

/* Set the WM8960 capture gain at runtime (input auto-tune). Derives the
 * control card from the configured ALSA device. Returns 0 on success. */
int radio_set_capture_gain(radio_mgr_t *m, int pct)
{
    char card[72];   /* "hw:" + up to a 64-char device suffix */
    mixer_card_from_device(m->cfg->audio.alsa_device, card, sizeof card);
    return mixer_set_capture(card, pct);
}

/* Nothing that is queued for the transmitter goes from one transmission into the next. What an over left behind
 * when its audio was switched off (it was cut short, or it was ended before the sound card had taken all of it)
 * would be the first thing sent with the next carrier, in front of what that one is for, and it would take the room
 * in the queue that the first frames of the new one need: a little more of it every time. It is dropped at both
 * ends, when the PTT line goes down and when it goes up, and said when there was any. A trim of the end that was
 * asked for and not done goes with it. Only what is queued at that moment: audio_tx_discard(). */
static void tx_queue_clear(radio_mgr_t *m, int idx, const char *ptt)
{
    int left = audio_tx_pending(m->audio, idx);
    if (left > 0)
        log_info("radio %d: %d frame(s) were still queued for the transmitter when the PTT line went %s: dropped",
                 idx, left, ptt);
    audio_tx_discard(m->audio, idx);
    audio_request_tx_trim(m->audio, idx, 0);
}

void radio_ptt(radio_mgr_t *m, int idx, bool on)
{
    if (idx < 0 || idx >= m->n)
        return;
    radio_state_t *s = &m->st[idx];
    const radio_config_t *rc = &m->cfg->radios[idx];
    uint64_t now = mono_ms();

    if (on) {
        if (s->ptt)
            return;
        s->ptt = true;
        s->carrier = true;
        gpio_ptt_set(m->gpio, idx, true);
        audio_set_ptt(m->audio, idx, true);    /* suppress RX immediately */
        tx_queue_clear(m, idx, "down");        /* this transmission begins with what is handed over for it */
        m->tx_delay_deadline[idx] = now + (uint64_t)rc->tx_delay_ms;
        m->tx_tail_deadline[idx]  = 0;
        log_debug("radio %d: PTT on (carrier up, %d ms delay)", idx, rc->tx_delay_ms);
    } else {
        if (!s->ptt)
            return;
        s->ptt = false;
        s->tx_audio = false;
        audio_set_tx(m->audio, idx, false);    /* stop feeding the DAC */
        tx_queue_clear(m, idx, "up");          /* ... and what it did not take is not for the next transmission */
        m->tx_delay_deadline[idx] = 0;         /* cancel if still pending */
        m->tx_tail_deadline[idx]  = now + (uint64_t)rc->tx_tail_ms;
        log_debug("radio %d: PTT off (%d ms tail)", idx, rc->tx_tail_ms);
    }
}

bool radio_on_cos_event(radio_mgr_t *m, int idx)
{
    if (idx < 0 || idx >= m->n)
        return false;
    int v = gpio_cos_drain(m->gpio, idx);
    if (v < 0)
        return false;
    bool open = (v != 0);
    if (open == m->st[idx].cos_open) {
        if (v == 2) {       /* closed and open again before anybody looked: the same over for
                             * the engine, but the voice gate asks for a voice again */
            audio_set_cos(m->audio, idx, false);
            audio_set_cos(m->audio, idx, true);
            m->carrier[idx]++;
            m->rssi_asked[idx] = false;
        }
        return false;
    }
    m->st[idx].cos_open = open;
    m->st[idx].last_rssi = -1;
    m->carrier[idx]++;
    m->rssi_asked[idx] = false;
    audio_set_cos(m->audio, idx, open);
    log_debug("radio %d: COS %s", idx, open ? "open" : "closed");
    return true;
}

void radio_on_serial_result(radio_mgr_t *m, const sw_result_t *res)
{
    if (res->radio_idx >= (uint8_t)m->n)
        return;
    if (res->type == SW_TRY_CHANNEL && m->audio)
        audio_rx_moved(m->audio, res->radio_idx);     /* done, or back where it was: either way it was moved */
    if (res->type == SW_TRY_CHANNEL && res->status >= 0)
        m->st[res->radio_idx].channel = m->trying[res->radio_idx];
    if (radio_rssi_now(m, res))
        m->st[res->radio_idx].last_rssi = res->status == 0 ? res->rssi : -1;
}

bool radio_rssi_now(const radio_mgr_t *m, const sw_result_t *res)
{
    return res->type == SW_RSSI && res->radio_idx < (uint8_t)m->n &&
           m->st[res->radio_idx].cos_open && res->carrier == m->carrier[res->radio_idx];
}

int radio_tick(radio_mgr_t *m, uint64_t now_ms)
{
    int64_t next = -1;
    for (int i = 0; i < m->n; i++) {
        if (m->tx_delay_deadline[i]) {
            if (now_ms >= m->tx_delay_deadline[i]) {
                m->st[i].tx_audio = true;
                audio_set_tx(m->audio, i, true);
                m->tx_delay_deadline[i] = 0;
                log_debug("radio %d: TX audio enabled", i);
            } else {
                int64_t d = (int64_t)(m->tx_delay_deadline[i] - now_ms);
                if (next < 0 || d < next) next = d;
            }
        }
        if (m->tx_tail_deadline[i]) {
            if (now_ms >= m->tx_tail_deadline[i]) {
                gpio_ptt_set(m->gpio, i, false);
                audio_set_ptt(m->audio, i, false);
                m->st[i].carrier = false;
                m->tx_tail_deadline[i] = 0;
                log_debug("radio %d: carrier down", i);
            } else {
                int64_t d = (int64_t)(m->tx_tail_deadline[i] - now_ms);
                if (next < 0 || d < next) next = d;
            }
        }
    }
    return (int)next;
}
