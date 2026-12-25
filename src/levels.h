/* SmartSPOT — the two audio levels an owner sets: receiver -> converter (input)
 * and converter -> transmitter (output), on the codecs the boards have.
 *
 * Every codec has its own controls, with its own steps; which one is fitted is
 * told by the controls the card has, and only these are ever written. What was
 * written is read back, and a value that did not take is put back as it was.
 * Neither level is a deviation: that takes a measurement at the antenna socket.
 *
 * The TI's output level is the gain of its analog line-out driver, 1 dB a step,
 * from -6 dB to +12 dB (TI_LO_GAIN_MAX); above 0 dB only where the card's own dB
 * steps are the data sheet's. The digital volume of its converter comes before
 * that and is no level of an owner's: it is at -1.0 dB (TI_OUTPUT_STEP), set at
 * every start. Above 0 dB it clips, and the transmitter gets hardly any louder. */
#ifndef SMARTSPOT_LEVELS_H
#define SMARTSPOT_LEVELS_H

#include <stdbool.h>

#include "config.h"

typedef enum { CODEC_UNKNOWN = 0, CODEC_WM8960, CODEC_TI3204 } codec_t;
typedef enum { LEVEL_INPUT = 0, LEVEL_OUTPUT } level_which_t;

typedef struct {
    int         value;      /* WM8960: percent of the control's range; TI: its steps */
    int         min, max;   /* what may be set                                       */
    const char *unit;       /* "percent" or "steps"                                  */
    const char *key;        /* where [audio] keeps it                                */
    bool        db_known;   /* TI: the data sheet gives the steps in dB              */
    double      db;
    double      db_step;
} level_t;

codec_t     levels_codec(const char *card);
const char *levels_codec_name(codec_t c);

/* At a start, on the TI codec: what the configuration says of it, on every channel, over what the codec's own set-up gave
 * it. The input gain if there is one, the converter's digital volume (always TI_OUTPUT_STEP: another ti_output is said and
 * not followed), the line-out driver (ti_lo_gain). One that does not take is said, and is no reason not to start.
 * On any other codec: nothing (main.c, mixer.h). */
void levels_start(const char *card, codec_t c, config_t *cfg);

/* What the codec has now. -1: not such a codec, or it did not answer. */
int levels_get(const char *card, codec_t c, level_which_t w, const config_t *cfg, level_t *out);

/* 0: set and read back (*changed says whether it was not so already); -1: outside
 * min..max; -2: the codec did not take it, and has what it had; -3: nor that. */
int levels_set(const char *card, codec_t c, level_which_t w, const config_t *cfg, int value, bool *changed);

/* Both levels at once, or neither: the radio defaults of the Radio page (radioctl.c, "levels"). Each is checked against
 * what may be set before anything is written; then the input gain and the output level are written, each read back on
 * every channel. On the TI the converter's digital volume goes with them, to TI_OUTPUT_STEP, wherever it was. When one
 * does not take, whatever was written gets back exactly what it had, read back as well.
 * 0: they are so now (*changed: one was not so already); -1: one of the two is outside min..max, and nothing was
 * written; -2: the codec did not take one of them, and all are what they were; -3: nor that. */
int levels_set_both(const char *card, codec_t c, const config_t *cfg, int input, int output, bool *changed);

/* May the input gain be calibrated on this card, as it is now? NULL: yes. Else why not, for who asked:
 * it is not the codec it was taken for, a control is missing or has another range than the data sheet's,
 * the codec regulates the level by itself, the two channels differ, or (TI) the converter's own level is
 * not 0 dB, so that full scale would not be where it clips. */
const char *levels_cal_refused(const char *card, codec_t c);

/* The value of the input gain that is `db` dB above the one it has now, or the next one below that; by the
 * codec's own steps: 0.5 dB on the TI's PGA, 0.75 dB on the WM8960's input PGA, of which a percentage is only
 * a share of the range. *db becomes what it really is. No further than the codec, or sense, allows: *beyond
 * is how many dB are then missing (or too many). false: not such a codec, or it did not answer. */
bool levels_input_by(const char *card, codec_t c, const config_t *cfg, double *db, int *value, double *beyond);

/* The input gain in the codec's own steps, for a calibration (radioctl.c), which has to give back exactly what
 * was there: a percentage, or the most that may be set by hand, would not always be that.
 * range: the lowest and the highest one a calibration uses (the most that may be set; on a WM8960 5 and 95 %), and
 * the dB of a step. false: not such a codec. */
bool levels_input_range(codec_t c, long *least, long *most, double *step_db);
long levels_input_steps(codec_t c, int value);          /* what `value` of level_t is */
int  levels_input_raw(const char *card, codec_t c, long *raw);      /* 0, or -1: no answer, or the channels differ */
bool levels_input_put(const char *card, codec_t c, long raw);       /* true: it has it now, read back on every channel */

/* The output level (percent) the WM8960 gets for this bandwidth when nothing is configured. */
int levels_wm_auto(int bandwidth);

#endif /* SMARTSPOT_LEVELS_H */
