#include "command.h"

#include <ctype.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void command_init(command_t *c)  { c->len = 0; c->buf[0] = '\0'; c->overflow = false; }
void command_reset(command_t *c) { c->len = 0; c->buf[0] = '\0'; c->overflow = false; }

int command_active(const command_t *c) { return c->len > 0; }

static int all_digits(const char *s, int n)
{
    if (n <= 0) return 0;
    for (int i = 0; i < n; i++)
        if (!isdigit((unsigned char)s[i])) return 0;
    return 1;
}

/* Parse the accumulated buffer (without the terminating '#') into an action. */
static void parse(const command_t *c, command_action_t *out)
{
    memset(out, 0, sizeof *out);
    const char *b = c->buf;
    int n = c->len;

    if (b[0] == '*') {
        if (n == 1) { out->type = CMD_PARK; return; }                  /* "*#"  */
        if (n == 2 && b[1] == '*') { out->type = CMD_STATUS; return; } /* "**#" */
        if (n == 2 && b[1] == '0') { out->type = CMD_LOCK; return; }   /* "*0#" */
        /* "**<slot><id>#" -> private/unit call on the slot's link (BM private). */
        if (n >= 4 && b[1] == '*' && isdigit((unsigned char)b[2]) && all_digits(b + 3, n - 3)) {
            errno = 0;
            char *end = NULL;
            unsigned long v = strtoul(b + 3, &end, 10);
            if (errno == 0 && end && *end == '\0' && v <= 0xFFFFFFFFUL) {
                out->type = CMD_SELECT_TG;
                out->slot = b[2] - '0';
                out->priv = true;
                out->tg = (uint32_t)v;
            } else {
                out->type = CMD_INVALID;
            }
            return;
        }
        /* "*<slot><tg>#" -> select TG/node on the link mapped to <slot> (0-9). */
        if (isdigit((unsigned char)b[1]) && n >= 3 && all_digits(b + 2, n - 2)) {
            errno = 0;
            char *end = NULL;
            unsigned long v = strtoul(b + 2, &end, 10);
            if (errno == 0 && end && *end == '\0' && v <= 0xFFFFFFFFUL) {
                out->type = CMD_SELECT_TG;
                out->slot = b[1] - '0';
                out->priv = false;
                out->tg = (uint32_t)v;
            } else {
                out->type = CMD_INVALID;       /* out-of-range TG/node */
            }
            return;
        }
        out->type = CMD_INVALID;
        return;
    }
    if (b[0] == '#') {
        if (n < 2) { out->type = CMD_INVALID; return; }            /* "##"      */
        out->type = CMD_FEATURE;                                   /* "#<code>#" */
        snprintf(out->code, sizeof out->code, "%.*s", n - 1, b + 1);
        return;
    }
    out->type = CMD_INVALID;
}

int command_feed(command_t *c, char digit, command_action_t *out)
{
    if (c->len == 0) {
        /* A command must start with '*' or '#'. Plain digits before a start
         * char are not a command (e.g. mid-word DTMF artefact). */
        if (digit == '*' || digit == '#') {
            c->buf[0] = digit;
            c->len = 1;
            c->buf[1] = '\0';
            return 0;
        }
        return -1;
    }

    if (digit == '#') {
        /* Terminator (a '#' that is not the first character). */
        if (c->overflow) { memset(out, 0, sizeof *out); out->type = CMD_INVALID; }
        else parse(c, out);
        command_reset(c);
        return 1;
    }

    if (c->len < (int)sizeof c->buf - 1) {
        c->buf[c->len++] = digit;
        c->buf[c->len] = '\0';
    } else {
        c->overflow = true;   /* too long -> will be rejected on terminator */
    }
    return 0;
}
