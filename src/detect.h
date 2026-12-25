/* SmartSPOT — board / Pi detection.
 *
 * A hotspot defaults to a Pi Zero 2 W but the board also runs on a Pi 4 / Pi 5;
 * the only thing that differs for us is the 40-pin GPIO controller (the right
 * /dev/gpiochip is chosen by controller label in gpio_detect_header_chip()).
 *
 * Which board it is, and for which band, the board says by lines that it pulls to
 * ground. They are read once, at the start, as inputs with the Pi's pull-up: a line
 * that the board leaves alone reads high. The map is the one of the program before
 * this one, which works with every board there is (hotspot-detect in
 * Analog-HotSPOT-SVXLink, at 3db45fa). BCM numbers, and [gpio] has them all:
 *
 *   GPIO 13 and 6      which board      5 low   22 low   7 low   both low
 *   both low           4th generation   UHF     VHF      -       UHF
 *   one of them low    1st to 3rd       UHF     -        VHF     VHF
 *   none low           before straps    (its lines say nothing)
 *
 *   -: never looked at on that board, where the line is for something else.
 *   GPIO 27 low on a 4th generation board: high power (1-2 W), else low (0.5 W).
 *
 * Revision 6 (2026-K-941) came after that program. It has 13 and 6 low like the 4th
 * generation, but GPIO 5 alone says its band: low on the UHF board, left open on the
 * VHF one. Its GPIO 22 is the external PTT, an input that says nothing about the board,
 * and is not looked at. What tells it apart is the codec: a TI TLV320AIC3204, where every
 * board before it has a WM8960 (levels.c finds out which, main.c asks before this).
 *
 * The band is what config_radio_band() makes of it; the rest is for the log, and
 * nothing is switched by it. Which board it is does not say which radio module is on
 * it, nor which codec.
 */
#ifndef SMARTSPOT_DETECT_H
#define SMARTSPOT_DETECT_H

#include <stdbool.h>
#include <stddef.h>

#include "config.h"   /* gpio_config_t */
#include "gpio.h"     /* gpio_t */

/* Raspberry Pi model from the device tree (e.g. "Raspberry Pi Zero 2 W").
 * Copies into buf (NUL-terminated) and returns buf; "unknown" if unavailable. */
const char *detect_pi_model(char *buf, size_t cap);

typedef enum { BOARD_UNKNOWN = 0, BOARD_NO_STRAPS, BOARD_GEN_1_3, BOARD_GEN_4 } board_gen_t;

typedef struct {
    board_gen_t  gen;          /* UNKNOWN: one of the two lines that say it cannot be read */
    bool         rev6;         /* GEN_4 straps on a board with the TI codec: revision 6 */
    radio_band_t band;         /* what the board says it is for; AUTO: nothing   */
    int  id_a, id_b, uhf, vhf; /* the lines as they read: 1 low, 0 high, -1 not read */
    int  vhf_line;             /* the one that says VHF on this board; -1: none  */
    int  high_power;           /* the power strap of a 4th generation board, as those lines; nothing is done with it */
} board_straps_t;

/* Read the board's lines via an already-open gpio handle; ti_codec: the sound card was found to
 * be the TI TLV320AIC3204. A line that cannot be read,
 * or that is -1 in the configuration, is no answer: then a band is said only when that
 * line could not have made it another one. */
void detect_straps(gpio_t *g, const gpio_config_t *gc, bool ti_codec, board_straps_t *out);

/* ... in words, for the log. Returns buf. */
const char *detect_straps_text(const board_straps_t *s, const gpio_config_t *gc, char *buf, size_t cap);

#endif /* SMARTSPOT_DETECT_H */
