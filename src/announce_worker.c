#include "announce_worker.h"
#include "announce.h"
#include "engine.h"      /* ENGINE_MAX_LINKS — sizes the ring to the boot burst */
#include "log.h"

#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <sys/eventfd.h>

#define AW_Q     (ENGINE_MAX_LINKS + 2)
                        /* request / result ring slots. Sized to the BOOT BURST: the
                         * startup "RUNNING" ID + one "connected" announce per link
                         * (ENGINE_MAX_LINKS) fire almost at once — a 4-slot ring
                         * dropped the oldest, so BrandMeister + a 2nd reflector never
                         * got spoken. +1 for the ring's empty/full sentinel (holds 11). */
#define AW_TEXT  200

struct ann_worker {
    pthread_t       thread;
    pthread_mutex_t lock;
    pthread_cond_t  cond;
    bool            stop;
    bool            running;
    bool            rendering;                 /* one is out of the request ring and not in the other yet */

    char            req_text[AW_Q][AW_TEXT];   /* request ring */
    int             req_radio[AW_Q];
    int             req_tag[AW_Q];
    int             req_head, req_tail;

    int16_t        *res_pcm[AW_Q];             /* result ring (malloc'd PCM) */
    int             res_n[AW_Q];
    int             res_radio[AW_Q];
    int             res_tag[AW_Q];
    int             res_head, res_tail;

    int             eventfd;
};

static void *aw_thread(void *arg)
{
    ann_worker_t *w = arg;
    for (;;) {
        pthread_mutex_lock(&w->lock);
        while (!w->stop && w->req_head == w->req_tail)
            pthread_cond_wait(&w->cond, &w->lock);
        if (w->stop) { pthread_mutex_unlock(&w->lock); break; }
        int  radio = w->req_radio[w->req_head];
        int  tag   = w->req_tag[w->req_head];
        char text[AW_TEXT];
        memcpy(text, w->req_text[w->req_head], AW_TEXT);
        w->req_head = (w->req_head + 1) % AW_Q;
        w->rendering = true;
        pthread_mutex_unlock(&w->lock);

        /* Render off the lock: voice first, CW as fallback so a clip always
         * results (e.g. if pico2wave is not installed). */
        int16_t *pcm = NULL;
        int      n   = 0;
        if (announce_render_voice(text, &pcm, &n) != 0 || n <= 0) {
            pcm = NULL;
            n = announce_cw_samples(text, ANNOUNCE_WPM);
            if (n > 0) {
                pcm = malloc((size_t)n * sizeof *pcm);
                if (pcm)
                    announce_render_cw(text, ANNOUNCE_WPM, ANNOUNCE_TONE_HZ,
                                       ANNOUNCE_AMP, pcm, n);
                else
                    n = 0;
            }
        }
        pthread_mutex_lock(&w->lock);
        w->rendering = false;
        if (!pcm || n <= 0) {
            pthread_mutex_unlock(&w->lock);
            continue;
        }
        int next = (w->res_tail + 1) % AW_Q;
        if (next == w->res_head) {                 /* full: drop the oldest clip */
            free(w->res_pcm[w->res_head]);
            w->res_head = (w->res_head + 1) % AW_Q;
        }
        w->res_pcm[w->res_tail]   = pcm;
        w->res_n[w->res_tail]     = n;
        w->res_radio[w->res_tail] = radio;
        w->res_tag[w->res_tail]   = tag;
        w->res_tail = (w->res_tail + 1) % AW_Q;
        pthread_mutex_unlock(&w->lock);

        uint64_t one = 1;
        if (write(w->eventfd, &one, sizeof one) < 0) { /* non-fatal */ }
    }
    return NULL;
}

ann_worker_t *ann_worker_new(void)
{
    ann_worker_t *w = calloc(1, sizeof *w);
    if (!w)
        return NULL;
    pthread_mutex_init(&w->lock, NULL);
    pthread_cond_init(&w->cond, NULL);
    w->eventfd = eventfd(0, EFD_NONBLOCK);
    if (w->eventfd < 0) {
        pthread_mutex_destroy(&w->lock);
        pthread_cond_destroy(&w->cond);
        free(w);
        return NULL;
    }
    if (pthread_create(&w->thread, NULL, aw_thread, w) != 0) {
        close(w->eventfd);
        pthread_mutex_destroy(&w->lock);
        pthread_cond_destroy(&w->cond);
        free(w);
        return NULL;
    }
    w->running = true;
    log_info("announce: voice render worker started");
    return w;
}

void ann_worker_free(ann_worker_t *w)
{
    if (!w)
        return;
    if (w->running) {
        pthread_mutex_lock(&w->lock);
        w->stop = true;
        pthread_cond_signal(&w->cond);
        pthread_mutex_unlock(&w->lock);
        pthread_join(w->thread, NULL);
    }
    for (int i = w->res_head; i != w->res_tail; i = (i + 1) % AW_Q)
        free(w->res_pcm[i]);
    pthread_mutex_destroy(&w->lock);
    pthread_cond_destroy(&w->cond);
    if (w->eventfd >= 0)
        close(w->eventfd);
    free(w);
}

int ann_worker_fd(const ann_worker_t *w) { return w ? w->eventfd : -1; }

int ann_worker_submit(ann_worker_t *w, int radio, const char *text, int tag)
{
    if (!w || !text)
        return -1;
    pthread_mutex_lock(&w->lock);
    if ((w->req_tail + 1) % AW_Q == w->req_head)   /* full: drop the oldest request */
        w->req_head = (w->req_head + 1) % AW_Q;
    snprintf(w->req_text[w->req_tail], AW_TEXT, "%s", text);
    w->req_radio[w->req_tail] = radio;
    w->req_tag[w->req_tail]   = tag;
    w->req_tail = (w->req_tail + 1) % AW_Q;
    pthread_cond_signal(&w->cond);
    pthread_mutex_unlock(&w->lock);
    return 0;
}

int ann_worker_take(ann_worker_t *w, int *radio, int16_t **pcm, int *n, int *tag)
{
    if (!w)
        return -1;
    pthread_mutex_lock(&w->lock);
    if (w->res_head == w->res_tail) {
        pthread_mutex_unlock(&w->lock);
        return -1;
    }
    *pcm   = w->res_pcm[w->res_head];
    *n     = w->res_n[w->res_head];
    *radio = w->res_radio[w->res_head];
    if (tag) *tag = w->res_tag[w->res_head];
    w->res_pcm[w->res_head] = NULL;
    w->res_head = (w->res_head + 1) % AW_Q;
    pthread_mutex_unlock(&w->lock);
    return 0;
}

bool ann_worker_busy(ann_worker_t *w)
{
    if (!w)
        return false;
    pthread_mutex_lock(&w->lock);
    bool busy = w->rendering || w->req_head != w->req_tail || w->res_head != w->res_tail;
    pthread_mutex_unlock(&w->lock);
    return busy;
}
