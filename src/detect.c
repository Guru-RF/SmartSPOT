#include "detect.h"

#include <stdio.h>
#include <string.h>

const char *detect_pi_model(char *buf, size_t cap)
{
    if (cap == 0) return buf;
    buf[0] = '\0';
    FILE *f = fopen("/proc/device-tree/model", "rb");
    if (f) {
        size_t n = fread(buf, 1, cap - 1, f);
        fclose(f);
        buf[n] = '\0';   /* DT strings are NUL-terminated; printf stops there */
    }
    if (buf[0] == '\0')
        snprintf(buf, cap, "unknown");
    return buf;
}

static int low(gpio_t *g, int line) { return line >= 0 ? gpio_read_grounded(g, (unsigned)line) : -1; }

void detect_straps(gpio_t *g, const gpio_config_t *gc, bool ti_codec, board_straps_t *out)
{
    *out = (board_straps_t){ .gen = BOARD_UNKNOWN, .band = BAND_AUTO, .uhf = -1, .vhf = -1, .vhf_line = -1, .high_power = -1 };
    out->id_a = low(g, gc->detect_board_a);
    out->id_b = low(g, gc->detect_board_b);
    if (out->id_a < 0 || out->id_b < 0)
        return;
    out->gen = out->id_a && out->id_b ? BOARD_GEN_4 : out->id_a || out->id_b ? BOARD_GEN_1_3 : BOARD_NO_STRAPS;
    if (out->gen == BOARD_NO_STRAPS)
        return;
    const bool gen4 = out->gen == BOARD_GEN_4;
    out->rev6 = gen4 && ti_codec;
    if (out->rev6) {            /* one line, read or not: high is VHF, and no answer is no band */
        out->uhf = low(g, gc->detect_uhf);
        out->high_power = low(g, gc->detect_hipower);
        out->band = out->uhf == 1 ? BAND_UHF : out->uhf == 0 ? BAND_VHF : BAND_AUTO;
        return;
    }
    out->vhf_line = gen4 ? gc->detect_vhf : gc->detect_vhf_old;
    out->uhf = low(g, gc->detect_uhf);
    out->vhf = low(g, out->vhf_line);
    if (gen4)
        out->high_power = low(g, gc->detect_hipower);
    /* Both low: UHF on the 4th generation; VHF on the older ones, of which some VHF boards have both. So that line
     * comes first, and the other one counts only when the first is known to be high. */
    const int first = gen4 ? out->uhf : out->vhf, other = gen4 ? out->vhf : out->uhf;
    if (first == 1)                    out->band = gen4 ? BAND_UHF : BAND_VHF;
    else if (first == 0 && other == 1) out->band = gen4 ? BAND_VHF : BAND_UHF;
}

static const char *level(int v) { return v < 0 ? "not read" : v ? "low" : "high"; }

const char *detect_straps_text(const board_straps_t *s, const gpio_config_t *gc, char *buf, size_t cap)
{
    char id[64];
    const bool gen4 = s->gen == BOARD_GEN_4;
    const char *power = s->high_power < 0 ? "power not read" : s->high_power ? "high power (1-2 W)" : "low power (0.5 W)";
    const char *band = s->band == BAND_UHF ? "UHF" : s->band == BAND_VHF ? "VHF" : "no band";
    snprintf(id, sizeof id, "GPIO %d %s, GPIO %d %s", gc->detect_board_a, level(s->id_a), gc->detect_board_b, level(s->id_b));
    if (s->gen == BOARD_UNKNOWN)
        snprintf(buf, cap, "%s: which board it is cannot be told, nor its band", id);
    else if (s->gen == BOARD_NO_STRAPS)
        snprintf(buf, cap, "a board from before the straps (%s): it says no band", id);
    else if (s->rev6)
        snprintf(buf, cap, "revision 6 board (TI codec; %s), %s; GPIO %d %s: %s", id, power, gc->detect_uhf, level(s->uhf), band);
    else
        snprintf(buf, cap, "%s generation board (%s)%s%s; GPIO %d %s, GPIO %d %s: %s", gen4 ? "4th" : "1st to 3rd", id,
                 gen4 ? ", " : "", gen4 ? power : "", gc->detect_uhf, level(s->uhf), s->vhf_line, level(s->vhf), band);
    return buf;
}
