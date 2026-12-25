#include "levels.h"
#include "log.h"

#include <math.h>
#include <string.h>

#include <alsa/asoundlib.h>

/* Names as the kernel's codec drivers (wm8960.c, tlv320aic32x4.c) make them. */
static const char *const CONTROL[3][2] = {
    [CODEC_WM8960] = { "Capture Volume",   "Headphone Playback Volume" },
    [CODEC_TI3204] = { "PGA Level Volume", "LO Driver Gain Volume" },
};
/* The TI's converter has a digital volume of its own, before that driver. It is no level to choose: it stays at
 * TI_OUTPUT_STEP (config.h). */
#define TI_DIGITAL "PCM Playback Volume"
/* Only that codec has this one as well. */
static const char *const ALSO[3] = {
    [CODEC_WM8960] = "ALC Function", [CODEC_TI3204] = TI_DIGITAL,
};
#define TI_INPUT_MAX 80             /* 40 dB of 47.5: more only amplifies the noise */
#define WM_CAL_MIN   5              /* percent; where the auto-tune of #09# stops, too */
#define WM_CAL_MAX   95

/* The input gain as the data sheets have it: WM8960 LINVOL 0..63, -17.25 dB and 0.75 dB a step;
 * TLV320AIC3204 MICPGA 0..95, 0 dB and 0.5 dB a step. */
static const struct { long max; double step; } INPUT[3] = {
    [CODEC_WM8960] = { 63, 0.75 }, [CODEC_TI3204] = { 95, 0.5 },
};
/* What has to be so while the level is measured. */
static const struct { codec_t codec; const char *name; long value; const char *why; } MUST[] = {
    { CODEC_WM8960, "ALC Function",     0,  "The codec regulates the receive level by itself (ALC): there is nothing to calibrate" },
    { CODEC_TI3204, "AGC Left Switch",  0,  "The codec regulates the receive level by itself (AGC): there is nothing to calibrate" },
    { CODEC_TI3204, "AGC Right Switch", 0,  "The codec regulates the receive level by itself (AGC): there is nothing to calibrate" },
    { CODEC_TI3204, "ADC Level Volume", 24, "The converter's own level is not at 0 dB, as this unit's set-up has it: it cannot be calibrated like this" },
};

const char *levels_codec_name(codec_t c)
{
    return c == CODEC_WM8960 ? "wm8960" : c == CODEC_TI3204 ? "tlv320aic3204" : "unknown";
}

int levels_wm_auto(int bandwidth) { return bandwidth ? 81 : 77; }

/* One control: its range and its value on each channel. 0 or -1. */
static int ctl_read(snd_ctl_t *ctl, const char *name, long *min, long *max, long v[2], unsigned *count)
{
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_info_t *info;
    snd_ctl_elem_value_t *val;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_value_alloca(&val);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, name);
    snd_ctl_elem_info_set_id(info, id);
    if (snd_ctl_elem_info(ctl, info) < 0 || snd_ctl_elem_info_get_type(info) != SND_CTL_ELEM_TYPE_INTEGER)
        return -1;
    *count = snd_ctl_elem_info_get_count(info);
    *min = snd_ctl_elem_info_get_min(info);
    *max = snd_ctl_elem_info_get_max(info);
    if (*count < 1 || *count > 2 || *max <= *min)
        return -1;
    snd_ctl_elem_value_set_id(val, id);
    if (snd_ctl_elem_read(ctl, val) < 0)
        return -1;
    v[0] = snd_ctl_elem_value_get_integer(val, 0);
    v[1] = *count > 1 ? snd_ctl_elem_value_get_integer(val, 1) : v[0];
    return 0;
}

static int ctl_write(snd_ctl_t *ctl, const char *name, const long v[2], unsigned count)
{
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_value_t *val;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_value_alloca(&val);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, name);
    snd_ctl_elem_value_set_id(val, id);
    for (unsigned i = 0; i < count; i++)
        snd_ctl_elem_value_set_integer(val, i, v[i]);
    return snd_ctl_elem_write(ctl, val) < 0 ? -1 : 0;
}

static bool ctl_there(snd_ctl_t *ctl, const char *name)
{
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_info_t *info;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, name);
    snd_ctl_elem_info_set_id(info, id);
    return snd_ctl_elem_info(ctl, info) >= 0;
}

codec_t levels_codec(const char *card)
{
    snd_ctl_t *ctl = NULL;
    codec_t found = CODEC_UNKNOWN;
    if (snd_ctl_open(&ctl, card, 0) < 0)
        return CODEC_UNKNOWN;
    for (int c = CODEC_WM8960; c <= CODEC_TI3204; c++)
        if (ctl_there(ctl, CONTROL[c][0]) && ctl_there(ctl, CONTROL[c][1]) && ctl_there(ctl, ALSO[c]))
            found = found == CODEC_UNKNOWN ? (codec_t)c : CODEC_UNKNOWN;
    snd_ctl_close(ctl);
    return found;
}

static long raw_of(codec_t c, int value, long min, long max)
{
    return c == CODEC_WM8960 ? min + (max - min) * value / 100 : value;     /* as mixer.c does */
}

/* How far the TI's line-out driver may go: to +12 dB, but above 0 dB only when the card itself says that its steps are the
 * data sheet's, 1 dB each from -6 dB. A card that says nothing, or something else, has another control behind this name, or
 * another driver: then what is known of it ends at 0 dB. */
static long lo_gain_top(snd_ctl_t *ctl, const char *name, long min, long max)
{
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_info_t *info;
    unsigned tlv[64], *db = NULL;
    long is;
    if (max <= TI_LO_GAIN_0DB)
        return max;
    if (max > TI_LO_GAIN_MAX)
        max = TI_LO_GAIN_MAX;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, name);
    snd_ctl_elem_info_set_id(info, id);
    if (snd_ctl_elem_info(ctl, info) < 0)
        return TI_LO_GAIN_0DB;
    long top = snd_ctl_elem_info_get_max(info);
    snd_ctl_elem_info_get_id(info, id);             /* with its number: that is what it is asked by */
    if (snd_ctl_elem_tlv_read(ctl, id, tlv, sizeof tlv) < 0 || snd_tlv_parse_dB_info(tlv, sizeof tlv, &db) < 0 || !db)
        return TI_LO_GAIN_0DB;
    for (long raw = min; raw <= max; raw++)
        if (snd_tlv_convert_to_dB(db, min, top, raw, &is) < 0 || is != 100 * (raw - TI_LO_GAIN_0DB))    /* in 1/100 dB */
            return TI_LO_GAIN_0DB;
    return max;
}

static void describe(codec_t c, level_which_t w, const config_t *cfg, long min, long max, long raw, level_t *out)
{
    memset(out, 0, sizeof *out);
    if (c == CODEC_WM8960) {
        out->unit  = "percent";
        out->key   = w == LEVEL_INPUT ? "capture_pct" : "headphone_pct";
        out->max   = 100;
        if (w == LEVEL_OUTPUT) {        /* not above what this board runs with, or its owner configured */
            out->max = levels_wm_auto(cfg->n_radios > 0 ? cfg->radios[0].bandwidth : 0);
            if (cfg->audio.headphone_pct > out->max) out->max = cfg->audio.headphone_pct;
            if (out->max > 100) out->max = 100;
        }
        /* several percentages are one step of the codec: the one that was asked for, when it
         * is this step, else the lowest that is */
        int want = w == LEVEL_INPUT ? cfg->audio.capture_pct : cfg->audio.headphone_pct >= 0 ? cfg->audio.headphone_pct
                 : levels_wm_auto(cfg->n_radios > 0 ? cfg->radios[0].bandwidth : 0);
        out->value = want >= 0 && want <= 100 && raw_of(c, want, min, max) == raw ? want
                   : (int)(((raw - min) * 100 + (max - min) - 1) / (max - min));
        return;
    }
    out->unit    = "steps";
    out->key     = w == LEVEL_INPUT ? "ti_input" : "ti_lo_gain";
    out->min     = (int)min;
    out->max     = w == LEVEL_INPUT ? TI_INPUT_MAX : TI_LO_GAIN_MAX;
    if (out->max > max) out->max = (int)max;
    out->value   = (int)raw;
    out->db_known = true;
    out->db_step = w == LEVEL_INPUT ? 0.5 : 1.0;
    out->db      = w == LEVEL_INPUT ? 0.5 * (double)raw : (double)(raw - TI_LO_GAIN_0DB);
}

int levels_get(const char *card, codec_t c, level_which_t w, const config_t *cfg, level_t *out)
{
    snd_ctl_t *ctl = NULL;
    long min, max, v[2];
    unsigned count;
    if (c == CODEC_UNKNOWN || snd_ctl_open(&ctl, card, 0) < 0)
        return -1;
    int rc = ctl_read(ctl, CONTROL[c][w], &min, &max, v, &count);
    if (rc == 0 && c == CODEC_TI3204 && w == LEVEL_OUTPUT)
        max = lo_gain_top(ctl, CONTROL[c][w], min, max);
    snd_ctl_close(ctl);
    if (rc == 0)
        describe(c, w, cfg, min, max, v[0], out);
    return rc;
}

/* Any control with a number in it, a switch or a choice as well: is it `want` on every channel?
 * 1 yes, 0 no, -1 there is none. */
static int ctl_is(snd_ctl_t *ctl, const char *name, long want)
{
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_info_t *info;
    snd_ctl_elem_value_t *val;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_value_alloca(&val);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, name);
    snd_ctl_elem_info_set_id(info, id);
    snd_ctl_elem_value_set_id(val, id);
    if (snd_ctl_elem_info(ctl, info) < 0 || snd_ctl_elem_read(ctl, val) < 0)
        return -1;
    unsigned n = snd_ctl_elem_info_get_count(info);
    snd_ctl_elem_type_t t = snd_ctl_elem_info_get_type(info);
    for (unsigned i = 0; i < n; i++) {
        long v;
        switch (t) {
        case SND_CTL_ELEM_TYPE_INTEGER:    v = snd_ctl_elem_value_get_integer(val, i); break;
        case SND_CTL_ELEM_TYPE_BOOLEAN:    v = snd_ctl_elem_value_get_boolean(val, i); break;
        case SND_CTL_ELEM_TYPE_ENUMERATED: v = (long)snd_ctl_elem_value_get_enumerated(val, i); break;
        default: return -1;
        }
        if (v != want)
            return 0;
    }
    return n ? 1 : -1;
}

const char *levels_cal_refused(const char *card, codec_t c)
{
    snd_ctl_t *ctl = NULL;
    const char *why = NULL;
    long min, max, v[2];
    unsigned count;
    if (c == CODEC_UNKNOWN || levels_codec(card) != c)
        return "This sound card is none whose levels are known here";
    if (snd_ctl_open(&ctl, card, 0) < 0)
        return "The codec does not answer";
    if (ctl_read(ctl, CONTROL[c][LEVEL_INPUT], &min, &max, v, &count) != 0)
        why = "The codec does not answer";
    else if (min != 0 || max != INPUT[c].max)
        why = "The input gain of this codec has other steps than are known here";
    else if (v[0] != v[1])
        why = "The input gain is not the same on both channels: set it once by hand first";
    for (size_t i = 0; i < sizeof MUST / sizeof MUST[0] && !why; i++) {
        int is = MUST[i].codec == c ? ctl_is(ctl, MUST[i].name, MUST[i].value) : 1;
        if (is == 0) why = MUST[i].why;
        if (is < 0)  why = "The codec does not have all the controls that a calibration looks at";
    }
    snd_ctl_close(ctl);
    return why;
}

bool levels_input_by(const char *card, codec_t c, const config_t *cfg, double *db, int *value, double *beyond)
{
    level_t l;
    if (c == CODEC_UNKNOWN || levels_get(card, c, LEVEL_INPUT, cfg, &l) != 0)
        return false;
    long max = INPUT[c].max, raw = raw_of(c, l.value, 0, max);
    int lo = c == CODEC_WM8960 ? WM_CAL_MIN : l.min, hi = c == CODEC_WM8960 ? WM_CAL_MAX : l.max;
    long least = raw_of(c, lo, 0, max), most = raw_of(c, hi, 0, max);
    long to = raw + (long)floor(*db / INPUT[c].step + 1e-6);
    if (to < least) to = least;
    if (to > most)  to = most;
    double got = (double)(to - raw) * INPUT[c].step;
    *beyond = fabs(*db - got) < INPUT[c].step ? 0.0 : *db - got;
    *db = got;
    *value = l.value;
    for (int v = lo; to != raw && v <= hi; v++)     /* the lowest percentage that is this step */
        if (raw_of(c, v, 0, max) == to) { *value = v; break; }
    return true;
}

bool levels_input_range(codec_t c, long *least, long *most, double *step_db)
{
    if (c != CODEC_WM8960 && c != CODEC_TI3204)
        return false;
    *least   = c == CODEC_WM8960 ? raw_of(c, WM_CAL_MIN, 0, INPUT[c].max) : 0;
    *most    = c == CODEC_WM8960 ? raw_of(c, WM_CAL_MAX, 0, INPUT[c].max) : TI_INPUT_MAX;
    *step_db = INPUT[c].step;
    return true;
}

long levels_input_steps(codec_t c, int value) { return raw_of(c, value, 0, INPUT[c].max); }

int levels_input_raw(const char *card, codec_t c, long *raw)
{
    snd_ctl_t *ctl = NULL;
    long min, max, v[2];
    unsigned count;
    if (c == CODEC_UNKNOWN || snd_ctl_open(&ctl, card, 0) < 0)
        return -1;
    int rc = ctl_read(ctl, CONTROL[c][LEVEL_INPUT], &min, &max, v, &count);
    snd_ctl_close(ctl);
    if (rc != 0 || min != 0 || max != INPUT[c].max || v[0] != v[1])
        return -1;
    *raw = v[0];
    return 0;
}

bool levels_input_put(const char *card, codec_t c, long raw)
{
    snd_ctl_t *ctl = NULL;
    long min, max, old[2], got[2] = { -1, -1 }, want[2] = { raw, raw };
    unsigned count;
    if (c == CODEC_UNKNOWN || raw < 0 || raw > INPUT[c].max || snd_ctl_open(&ctl, card, 0) < 0)
        return false;
    const char *name = CONTROL[c][LEVEL_INPUT];
    bool ok = ctl_read(ctl, name, &min, &max, old, &count) == 0 && min == 0 && max == INPUT[c].max;
    if (ok && (old[0] != raw || old[1] != raw)) {
        ok = ctl_write(ctl, name, want, count) == 0 && ctl_read(ctl, name, &min, &max, got, &count) == 0 &&
             got[0] == raw && got[1] == raw;
        if (ok) log_info("levels: %s: %s %ld -> %ld", levels_codec_name(c), name, old[0], raw);
        else    log_error("levels: %s did not take %ld for '%s'", levels_codec_name(c), raw, name);
    }
    snd_ctl_close(ctl);
    return ok;
}

/* Does the control read back as `want`, on every channel? */
static bool ctl_has(snd_ctl_t *ctl, const char *name, const long want[2])
{
    long lo, hi, got[2];
    unsigned n;
    return ctl_read(ctl, name, &lo, &hi, got, &n) == 0 && got[0] == want[0] && got[1] == want[1];
}

/* A control that has `old` gets `want` on every channel, read back. 0: it has it (*changed: it did not already);
 * -2: it did not take it, and has `old` again; -3: nor that. */
static int ctl_put(snd_ctl_t *ctl, codec_t c, const char *name, const long old[2], const long want[2], unsigned count, bool *changed)
{
    if (old[0] == want[0] && old[1] == want[1])
        return 0;
    if (ctl_write(ctl, name, want, count) == 0 && ctl_has(ctl, name, want)) {
        *changed = true;
        log_info("levels: %s: %s %ld -> %ld", levels_codec_name(c), name, old[0], want[0]);
        return 0;
    }
    log_error("levels: %s did not take %ld for '%s'", levels_codec_name(c), want[0], name);
    ctl_write(ctl, name, old, count);           /* what counts is what it has after that */
    if (ctl_has(ctl, name, old))
        return -2;
    log_error("levels: '%s' could not be put back to %ld either", name, old[0]);
    return -3;
}

int levels_set(const char *card, codec_t c, level_which_t w, const config_t *cfg, int value, bool *changed)
{
    snd_ctl_t *ctl = NULL;
    long min, max, old[2];
    unsigned count;
    level_t l;
    *changed = false;
    if (c == CODEC_UNKNOWN || snd_ctl_open(&ctl, card, 0) < 0)
        return -2;
    const char *name = CONTROL[c][w];
    int rc = -2;
    if (ctl_read(ctl, name, &min, &max, old, &count) != 0)
        goto out;
    if (c == CODEC_TI3204 && w == LEVEL_OUTPUT)
        max = lo_gain_top(ctl, name, min, max);
    describe(c, w, cfg, min, max, old[0], &l);
    if (value < l.min || value > l.max) {
        rc = -1;
        goto out;
    }
    const long want[2] = { raw_of(c, value, min, max), raw_of(c, value, min, max) };
    rc = ctl_put(ctl, c, name, old, want, count, changed);
out:
    snd_ctl_close(ctl);
    return rc;
}

/* The TI converter's digital volume, to where it stays. As levels_set(). */
static int digital_set(const char *card)
{
    snd_ctl_t *ctl = NULL;
    const long want[2] = { TI_OUTPUT_STEP, TI_OUTPUT_STEP };
    long min, max, old[2];
    unsigned count;
    bool changed = false;
    if (snd_ctl_open(&ctl, card, 0) < 0)
        return -2;
    int rc = ctl_read(ctl, TI_DIGITAL, &min, &max, old, &count) == 0
           ? ctl_put(ctl, CODEC_TI3204, TI_DIGITAL, old, want, count, &changed) : -2;
    snd_ctl_close(ctl);
    return rc;
}

void levels_start(const char *card, codec_t c, config_t *cfg)
{
    audio_config_t *a = &cfg->audio;
    bool changed;
    if (c != CODEC_TI3204)
        return;
    if (a->ti_input >= 0 && levels_set(card, c, LEVEL_INPUT, cfg, a->ti_input, &changed) != 0)
        log_warn("audio: ti_input = %d did not take; the input level is as the codec's set-up left it", a->ti_input);
    if (a->ti_output != TI_OUTPUT_STEP)
        log_warn("audio: ti_output = %d is not followed: the converter's digital volume stays at %d (%.1f dB); the transmit "
                 "level is ti_lo_gain", a->ti_output, TI_OUTPUT_STEP, 0.5 * (TI_OUTPUT_STEP - TI_OUTPUT_0DB));
    if (digital_set(card) == 0)
        a->ti_output = TI_OUTPUT_STEP;          /* what it runs on now, and what a restored file may say (apply.c) */
    else
        log_warn("audio: the converter's digital volume did not take %d; it is as the codec's set-up left it", TI_OUTPUT_STEP);
    if (levels_set(card, c, LEVEL_OUTPUT, cfg, a->ti_lo_gain, &changed) != 0)
        log_warn("audio: ti_lo_gain = %d did not take; the line-out driver is as the codec's set-up left it", a->ti_lo_gain);
}

int levels_set_both(const char *card, codec_t c, const config_t *cfg, int input, int output, bool *changed)
{
    snd_ctl_t *ctl = NULL;
    const char *const name[3] = { CONTROL[c][LEVEL_INPUT], CONTROL[c][LEVEL_OUTPUT], TI_DIGITAL };
    const int value[2] = { input, output }, n = c == CODEC_TI3204 ? 3 : 2;
    long min, max, old[3][2], want[3][2];
    unsigned count[3];
    bool wrote[3] = { false, false, false };
    level_t l;
    int w, rc = -2;
    *changed = false;
    if (c == CODEC_UNKNOWN || snd_ctl_open(&ctl, card, 0) < 0)
        return -2;
    for (w = 0; w < n; w++) {                   /* all are looked at before any is written */
        if (ctl_read(ctl, name[w], &min, &max, old[w], &count[w]) != 0)
            goto out;
        if (w > LEVEL_OUTPUT) {
            want[w][0] = want[w][1] = TI_OUTPUT_STEP;
            continue;
        }
        if (c == CODEC_TI3204 && w == LEVEL_OUTPUT)
            max = lo_gain_top(ctl, name[w], min, max);
        describe(c, (level_which_t)w, cfg, min, max, old[w][0], &l);
        if (value[w] < l.min || value[w] > l.max) {
            rc = -1;
            goto out;
        }
        want[w][0] = want[w][1] = raw_of(c, value[w], min, max);
    }
    for (w = 0; w < n; w++) {
        if (old[w][0] == want[w][0] && old[w][1] == want[w][1])
            continue;
        wrote[w] = true;
        if (ctl_write(ctl, name[w], want[w], count[w]) != 0 || !ctl_has(ctl, name[w], want[w])) {
            log_error("levels: %s did not take %ld for '%s'", levels_codec_name(c), want[w][0], name[w]);
            break;
        }
        log_info("levels: %s: %s %ld -> %ld", levels_codec_name(c), name[w], old[w][0], want[w][0]);
    }
    if (w == n) {
        *changed = wrote[0] || wrote[1] || wrote[2];
        rc = 0;
        goto out;
    }
    for (; w >= 0; w--) {                       /* the one that did not take, and those before it: what they had */
        if (!wrote[w])
            continue;
        ctl_write(ctl, name[w], old[w], count[w]);             /* what counts is what it has after that */
        if (!ctl_has(ctl, name[w], old[w])) {
            log_error("levels: '%s' could not be put back to %ld either", name[w], old[w][0]);
            rc = -3;
        }
    }
out:
    snd_ctl_close(ctl);
    return rc;
}
