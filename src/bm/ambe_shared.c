/* ambe_shared.c — mutex-arbitrated shared AMBE-3000 owner (see ambe_shared.h). */
#include "ambe_shared.h"
#include "ambe.h"

#include "../util.h"
#include "../log.h"

#include <pthread.h>
#include <stdlib.h>

/* A mode keeps the stick this long after its last frame. Frames arrive every
 * 20 ms during an over, so the lease is continuously renewed mid-over and only
 * lapses once the active network has been quiet — then the other mode can take
 * over. Long enough to bridge a dropped frame, short enough to hand over fast. */
#define AMBE_HOLD_MS 200

struct ambe_shared {
    ambe_t         *a;
    pthread_mutex_t lock;
    ambe_mode_t     mode;        /* mode the chip is currently configured for */
    int             configured;  /* 0 until the first configure                */
    ambe_mode_t     holder;      /* mode that currently holds the active stream */
    uint64_t        hold_until;  /* holder lease expiry (mono ms)              */
    int             dstar_ns;
};

ambe_shared_t *ambe_shared_open(const char *device, int baud, int dstar_ns)
{
    ambe_t *a = ambe_open(device, baud, false);
    if (!a)
        return NULL;
    ambe_reset(a);
    ambe_shared_t *s = calloc(1, sizeof *s);
    if (!s) { ambe_close(a); return NULL; }
    s->a = a;
    s->dstar_ns = dstar_ns;
    pthread_mutex_init(&s->lock, NULL);
    return s;
}

void ambe_shared_close(ambe_shared_t *s)
{
    if (!s)
        return;
    if (s->a)
        ambe_close(s->a);
    pthread_mutex_destroy(&s->lock);
    free(s);
}

/* Lock held. Decide whether `mode` may use the stick now and (re)configure the
 * chip on a handover. is_encode (local TX) preempts; an inbound decode yields
 * while the other mode is mid-stream. Returns 0 = granted, AMBE_SHARED_BUSY =
 * yield, -1 = the chip would not take the new mode. */
static int acquire(ambe_shared_t *s, ambe_mode_t mode, int is_encode)
{
    uint64_t now = mono_ms();
    if (!is_encode && s->configured && s->holder != mode && now < s->hold_until)
        return AMBE_SHARED_BUSY;         /* the other mode owns the active stream */
    s->holder = mode;
    s->hold_until = now + AMBE_HOLD_MS;
    if (!s->configured || s->mode != mode) {
        int r = (mode == AMBE_MODE_DSTAR) ? ambe_configure_dstar(s->a, s->dstar_ns)
                                          : ambe_configure_dmr(s->a);
        if (r != 0) {
            log_warn("ambe: reconfigure to %s failed",
                     mode == AMBE_MODE_DSTAR ? "D-STAR" : "DMR");
            return -1;
        }
        s->mode = mode;
        s->configured = 1;
    }
    return 0;
}

int ambe_shared_encode(ambe_shared_t *s, ambe_mode_t mode,
                       const int16_t *pcm, uint8_t *out, size_t out_cap)
{
    if (!s)
        return -1;
    pthread_mutex_lock(&s->lock);
    int r = acquire(s, mode, 1);
    if (r == 0)
        r = ambe_encode(s->a, pcm, out, out_cap);
    pthread_mutex_unlock(&s->lock);
    return r;
}

int ambe_shared_decode(ambe_shared_t *s, ambe_mode_t mode,
                       const uint8_t *in, size_t in_len, int16_t *pcm)
{
    if (!s)
        return -1;
    pthread_mutex_lock(&s->lock);
    int r = acquire(s, mode, 0);
    if (r == 0)
        r = ambe_decode(s->a, in, in_len, pcm);
    pthread_mutex_unlock(&s->lock);
    return r;
}
