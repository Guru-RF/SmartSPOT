#include "tg.h"

#include <ctype.h>
#include <stdlib.h>

int tg_parse_list(const char *s, uint32_t *out, int max)
{
    int n = 0;
    if (!s) return 0;
    while (*s && n < max) {
        while (*s && !isdigit((unsigned char)*s)) s++;   /* skip separators / '+' */
        if (!*s) break;
        char *end = NULL;
        unsigned long v = strtoul(s, &end, 10);
        if (end == s) break;
        out[n++] = (uint32_t)v;
        s = end;
        while (*s && (*s == '+' || isspace((unsigned char)*s) || *s == ',')) s++;
    }
    return n;
}

int tg_parse_list_prio(const char *s, uint32_t *ids, int8_t *prios, int max)
{
    int n = 0;
    if (!s) return 0;
    while (*s && n < max) {
        while (*s && !isdigit((unsigned char)*s)) s++;
        if (!*s) break;
        char *end = NULL;
        unsigned long v = strtoul(s, &end, 10);
        if (end == s) break;
        s = end;
        int p = 0;
        while (*s == '+') { p++; s++; }                  /* trailing '+'s = priority */
        ids[n]   = (uint32_t)v;
        prios[n] = (int8_t)(p > 127 ? 127 : p);
        n++;
        while (*s && (isspace((unsigned char)*s) || *s == ',')) s++;
    }
    return n;
}

int tg_exclude(const uint32_t *src, int n, uint32_t exclude, uint32_t *out, int max)
{
    int c = 0;
    for (int i = 0; i < n && c < max; i++)
        if (src[i] != exclude)
            out[c++] = src[i];
    return c;
}
