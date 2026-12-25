/* SmartSPOT — async announcement renderer.
 *
 * Voice synthesis (pico2wave) blocks for a few hundred ms, which must not stall
 * the realtime main loop. This worker runs the render on its own thread: submit
 * a text string, and when the clip is ready an eventfd becomes readable; the
 * main loop drains it with ann_worker_take() and hands the PCM to the engine.
 * Voice failures fall back to CW so a clip is always produced.
 */
#ifndef SMARTSPOT_ANNOUNCE_WORKER_H
#define SMARTSPOT_ANNOUNCE_WORKER_H

#include <stdbool.h>
#include <stdint.h>

typedef struct ann_worker ann_worker_t;

ann_worker_t *ann_worker_new(void);     /* spawns the render thread; NULL on err */
void          ann_worker_free(ann_worker_t *w);

/* eventfd that becomes readable when >=1 clip is ready (add to the main poll). */
int  ann_worker_fd(const ann_worker_t *w);

/* Queue an async render of `text` for radio `radio`. `tag` is an opaque value
 * carried through to ann_worker_take() so the caller can route the finished clip
 * (e.g. play normally vs. mix under a live feed). Returns 0/-1. */
int  ann_worker_submit(ann_worker_t *w, int radio, const char *text, int tag);

/* Dequeue a finished clip: *pcm is malloc'd (caller owns + frees), *n samples,
 * *radio the originating radio, *tag the value passed to submit. Returns 0 if
 * one was taken, -1 if none ready. */
int  ann_worker_take(ann_worker_t *w, int *radio, int16_t **pcm, int *n, int *tag);

/* Is a clip still to come: asked for, being rendered, or ready and not taken yet? */
bool ann_worker_busy(ann_worker_t *w);

#endif /* SMARTSPOT_ANNOUNCE_WORKER_H */
