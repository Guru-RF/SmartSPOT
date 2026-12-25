#include "apply.h"
#include "log.h"

#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define LOOK_MS       1000  /* how often the marker is looked at                           */
#define SETTLE_MS     5000  /* saves that follow each other are taken over together        */
#define STILL_MS      2000  /* nothing is going on, and has not been for this long         */
#define PROVEN_MS    20000  /* up for this long: the program runs on what it was started on */
#define NOTE_MAX_SEC   120  /* an older note is not for this start                         */

struct apply {
    char          marker[300], status[300];
    char          active[APPLY_WORD];       /* the marker this program was started on             */
    char          wanted[APPLY_WORD];       /* the last one seen                                  */
    uint64_t      started, looked, changed; /* ms; changed: since when wanted is what it is       */
    uint64_t      still;                    /* since when nothing is going on (0: something is)   */
    bool          proven;                   /* up for PROVEN_MS                                   */
    bool          checked;                  /* wanted was compared with what runs                 */
    bool          mute;                     /* the status could not be written, and that was said */
    const char   *state, *why;
    bool          resumed;
    apply_note_t  note;
    config_t     *loaded, *next;
    char          written[900];             /* the status file as it is                           */
};

/* ---- comparing ------------------------------------------------------------------------------ */

/* Both came out of config_defaults() and config_load(): no byte of them is left to chance. */
static bool same(const void *a, const void *b, size_t n) { return memcmp(a, b, n) == 0; }
#define SAME(x, y)      same(&(x), &(y), sizeof(x))

static apply_diff_t most(apply_diff_t a, apply_diff_t b) { return a > b ? a : b; }

/* One network: on: before or after the change; alike: nothing of it is different. (An alias line is read by nothing:
 * the aliases of the links are retired, config.h.) */
static apply_diff_t network(bool on, bool alike)
{
    if (alike) return APPLY_SAME;
    return on ? APPLY_RESTART : APPLY_LIVE;
}

static bool refl_on(const reflector_config_t *r) { return r->domain[0] || r->host[0]; }

/* The settings outside the links that are changed while the program runs, in memory and in the file: by its
 * own dashboard login (apply_set_config in control.c, the ones it calls live; tests/apply checks this list
 * against that; node.linger_sec is one of the links', apply_diff() has it), and on the Radio page (radioctl.c). In the file they may be as they were at the start, or
 * as they are now. A value that the radio does not have is neither, and waits for a start by hand. */
static void take_tuned(config_t *want, const config_t *live, const config_t *now)
{
#define TUNED(f) do { if (now->f == live->f) want->f = now->f; } while (0)
    TUNED(audio.auto_duck);
    TUNED(audio.auto_duck_pct);
    TUNED(audio.roger_beep);
    TUNED(audio.roger_beep_min_ms);
    TUNED(audio.trim_end_ms);
    TUNED(radios[0].smeter_notenna2);
    TUNED(radios[0].smeter_rssi_lo);
    TUNED(radios[0].smeter_rssi_hi);
    TUNED(radios[0].band);
    TUNED(radios[0].freq_rx_hz);
    TUNED(radios[0].freq_tx_hz);
    TUNED(radios[0].freq_tx_explicit);
    TUNED(radios[0].freq_rx_explicit);
    TUNED(radios[0].bandwidth);
    TUNED(radios[0].ctcss_tx);
    TUNED(audio.capture_pct);
    TUNED(audio.headphone_pct);
    TUNED(audio.ti_input);
    TUNED(audio.ti_lo_gain);
    TUNED(audio.ti_output);
#undef TUNED
    if (SAME(now->ctcss, live->ctcss))          /* the CTCSS page (radioctl.c: ctcss-set), all of it at once */
        want->ctcss = now->ctcss;
    if (!strcmp(now->control.username, live->control.username))
        memcpy(want->control.username, now->control.username, sizeof want->control.username);
    if (!strcmp(now->control.password, live->control.password))
        memcpy(want->control.password, now->control.password, sizeof want->control.password);
}

/* [node] is of two kinds: who and where the station is goes to the networks, the rest does not. */
static void node_identity(node_config_t *to, const node_config_t *from)
{
    memcpy(to->sysop,      from->sysop,      sizeof to->sysop);
    memcpy(to->location,   from->location,   sizeof to->location);
    memcpy(to->latitude,   from->latitude,   sizeof to->latitude);
    memcpy(to->longitude,  from->longitude,  sizeof to->longitude);
    memcpy(to->locator,    from->locator,    sizeof to->locator);
    memcpy(to->cert_email, from->cert_email, sizeof to->cert_email);
}

apply_diff_t apply_diff(const config_t *loaded, const config_t *live, const config_t *now)
{
    config_t *want = malloc(sizeof *want);
    if (!want) return APPLY_OTHER;
    *want = *loaded;
    take_tuned(want, live, now);
    node_identity(&want->node, &now->node);
    want->node.linger_sec = now->node.linger_sec;       /* Links -> Settings: the engine reads it as it goes */
    bool others = SAME(want->node, now->node) && SAME(want->audio, now->audio) && SAME(want->gpio, now->gpio) &&
                  SAME(want->radios, now->radios) && want->n_radios == now->n_radios && SAME(want->dtmf, now->dtmf) &&
                  SAME(want->control, now->control) && SAME(want->vocoder, now->vocoder) &&
                  SAME(want->ctcss, now->ctcss) && SAME(want->subaudio, now->subaudio) &&
                  !strcmp(want->log_level, now->log_level);
    free(want);
    if (!others) return APPLY_OTHER;

    apply_diff_t d = now->node.linger_sec == live->node.linger_sec ? APPLY_SAME : APPLY_LIVE;
    if (!SAME(loaded->node.sysop, now->node.sysop) || !SAME(loaded->node.location, now->node.location) ||
        !SAME(loaded->node.latitude, now->node.latitude) || !SAME(loaded->node.longitude, now->node.longitude) ||
        !SAME(loaded->node.locator, now->node.locator) || !SAME(loaded->node.cert_email, now->node.cert_email))
        d = APPLY_RESTART;
    for (int i = 0; i < CFG_MAX_REFLECTORS; i++) {
        const reflector_config_t *a = &loaded->reflector[i], *b = &now->reflector[i];
        d = most(d, network(refl_on(a) || refl_on(b), SAME(*a, *b)));
    }
    for (int i = 0; i < CFG_MAX_DSTAR; i++) {
        const dstar_config_t *a = &loaded->dstar[i], *b = &now->dstar[i];
        d = most(d, network(a->enabled || b->enabled, SAME(*a, *b)));
    }
    for (int i = 0; i < CFG_MAX_YSF; i++) {
        const ysf_config_t *a = &loaded->ysf[i], *b = &now->ysf[i];
        d = most(d, network(a->enabled || b->enabled, SAME(*a, *b)));
    }
    {
        const brandmeister_config_t *a = &loaded->brandmeister, *b = &now->brandmeister;
        d = most(d, network(a->enabled || b->enabled, SAME(*a, *b)));
    }
    {
        const echolink_config_t *a = &loaded->echolink, *b = &now->echolink;
        d = most(d, network(a->enabled || b->enabled, SAME(*a, *b)));
    }
    d = most(d, network(loaded->allstar.enabled || now->allstar.enabled, SAME(loaded->allstar, now->allstar)));
    for (int s = 0; s < 10; s++)
        if (!SAME(loaded->slots[s], now->slots[s]))         /* default_call chose the home of this program by its slot */
            d = most(d, s == loaded->node.default_slot ? APPLY_RESTART : APPLY_LIVE);
    return d;
}

/* After APPLY_LIVE: what is different goes into the configuration the program works with. A network that
 * is on is kept as it is in memory (it IS the same in the file, but for what the start filled in: a
 * callsign, a name). */
static void take_tables(config_t *live, const config_t *now)
{
    for (int i = 0; i < CFG_MAX_REFLECTORS; i++) if (!refl_on(&now->reflector[i])) live->reflector[i] = now->reflector[i];
    for (int i = 0; i < CFG_MAX_DSTAR; i++)      if (!now->dstar[i].enabled) live->dstar[i] = now->dstar[i];
    for (int i = 0; i < CFG_MAX_YSF; i++)        if (!now->ysf[i].enabled) live->ysf[i] = now->ysf[i];
    if (!now->brandmeister.enabled) live->brandmeister = now->brandmeister;
    if (!now->echolink.enabled) live->echolink = now->echolink;
    if (!now->allstar.enabled) live->allstar = now->allstar;
    memcpy(live->slots, now->slots, sizeof live->slots);
    live->node.linger_sec = now->node.linger_sec;
}

/* ---- the two files --------------------------------------------------------------------------- */

static bool small_file(const char *path, char *out, size_t cap, time_t *mtime)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat st;
    ssize_t n = -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size > 0 && st.st_size < (off_t)cap)
        n = read(fd, out, cap - 1);
    close(fd);
    if (n <= 0) return false;
    out[n] = '\0';
    if (mtime) *mtime = st.st_mtime;
    return true;
}

/* The marker is one word. Anything else in it is no news. */
static bool read_marker(const char *path, char out[APPLY_WORD])
{
    char b[APPLY_WORD + 8];
    if (!small_file(path, b, sizeof b, NULL)) return false;
    size_t n = strspn(b, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-");
    if (n == 0 || n >= APPLY_WORD || (b[n] != '\0' && strcmp(b + n, "\n") != 0)) return false;
    memcpy(out, b, n);
    out[n] = '\0';
    return true;
}

/* One line of the status file. */
static const char *field(const char *text, const char *key, char *out, size_t cap)
{
    size_t k = strlen(key);
    out[0] = '\0';
    for (const char *p = text; p && *p; p = strchr(p, '\n'), p = p ? p + 1 : NULL)
        if (!strncmp(p, key, k) && p[k] == '=') {
            size_t n = strcspn(p + k + 1, "\n");
            snprintf(out, cap, "%.*s", (int)(n < cap ? n : cap - 1), p + k + 1);
            break;
        }
    return out;
}

/* A program that ended to be started again left "leaving". One that was started like that and did not
 * last (PROVEN_MS) left "starting": the start after it is still the same one, and as quiet. */
static bool read_note(const char *path, apply_note_t *n)
{
    char t[900], v[32];
    time_t at;
    if (!small_file(path, t, sizeof t, &at) || llabs((long long)time(NULL) - (long long)at) > NOTE_MAX_SEC) return false;
    field(t, "state", v, sizeof v);
    if (strcmp(v, "leaving") != 0 && strcmp(v, "starting") != 0) return false;
    if (strcmp(field(t, "quiet", v, sizeof v), "1") != 0) return false;
    memset(n, 0, sizeof *n);
    field(t, "link", n->link, sizeof n->link);
    field(t, "name", n->name, sizeof n->name);
    field(t, "call", n->call, sizeof n->call);
    field(t, "tg", v, sizeof v);
    n->home   = !strcmp(v, "home");
    n->tg     = n->home ? 0 : (uint32_t)strtoul(v, NULL, 10);
    n->locked = !strcmp(field(t, "locked", v, sizeof v), "1");
    return true;
}

static bool write_status(apply_t *a, const apply_note_t *note)
{
    char t[sizeof a->written], tmp[sizeof a->status + 4];
    int n = snprintf(t, sizeof t, "pid=%ld\nactive=%s\nwanted=%s\nstate=%s\nwhy=%s\n",
                     (long)getpid(), a->active, a->wanted, a->state, a->why ? a->why : "");
    if (note && n > 0 && n < (int)sizeof t) {
        char tg[16];
        snprintf(tg, sizeof tg, "%u", note->tg);
        n += snprintf(t + n, sizeof t - (size_t)n, "quiet=1\nlink=%s\nname=%s\ntg=%s\ncall=%s\nlocked=%d\n",
                      note->link, note->name, note->home ? "home" : tg, note->call, note->locked ? 1 : 0);
    }
    if (n <= 0 || n >= (int)sizeof t) return false;
    if (!strcmp(t, a->written)) return true;
    snprintf(tmp, sizeof tmp, "%s.new", a->status);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    bool ok = fd >= 0 && fchmod(fd, 0644) == 0 && write(fd, t, (size_t)n) == n;
    if (fd >= 0 && close(fd) != 0) ok = false;
    if (!ok || rename(tmp, a->status) != 0) {
        if (!a->mute) log_warn("links: cannot write %s: %s", a->status, strerror(errno));
        a->mute = true;
        if (fd >= 0) unlink(tmp);
        return false;
    }
    a->mute = false;
    memcpy(a->written, t, (size_t)n + 1);
    return true;
}

/* ---- the program's side ---------------------------------------------------------------------- */

apply_t *apply_new(const char *marker, const char *run_dir)
{
    if (!marker || !marker[0]) return NULL;
    apply_t *a = calloc(1, sizeof *a);
    if (!a) return NULL;
    if (marker[0] != '/' || strlen(marker) >= sizeof a->marker || !run_dir || run_dir[0] != '/' ||
        strlen(run_dir) >= sizeof a->status - 16 || strchr(run_dir, ':')) {
        log_warn("links: " APPLY_ENV " without a path, or no runtime directory: a saved change waits for the next start");
        free(a);
        return NULL;
    }
    snprintf(a->marker, sizeof a->marker, "%s", marker);
    snprintf(a->status, sizeof a->status, "%s/links", run_dir);
    if (!read_marker(a->marker, a->active)) a->active[0] = '\0';
    memcpy(a->wanted, a->active, sizeof a->wanted);
    a->resumed = read_note(a->status, &a->note);
    a->state = "starting";
    return a;
}

void apply_free(apply_t *a)
{
    if (!a) return;
    free(a->loaded);
    free(a->next);
    free(a);
}

const apply_note_t *apply_resumed(const apply_t *a) { return a && a->resumed ? &a->note : NULL; }

void apply_loaded(apply_t *a, const config_t *cfg)
{
    if (!a) return;
    a->loaded = malloc(sizeof *a->loaded);
    a->next   = malloc(sizeof *a->next);
    if (a->loaded) *a->loaded = *cfg;
    write_status(a, apply_resumed(a));
}

static void say(apply_t *a, const char *state, const char *why) { a->state = state; a->why = why; }

/* Read the file and see what it takes. */
static apply_diff_t look(apply_t *a, const config_t *live)
{
    config_defaults(a->next);
    if (config_load(a->next, a->loaded->path) != 0 || config_validate(a->next, 0) != 0) {
        log_warn("links: the saved configuration is not one this program starts with; it goes on with the one it has");
        say(a, "refused", "config");
        return APPLY_OTHER;
    }
    apply_diff_t d = apply_diff(a->loaded, live, a->next);
    if (d == APPLY_OTHER) {
        log_warn("links: other settings than links are different in the configuration too; "
                 "not started again for that: a restart by hand takes over all of it");
        say(a, "manual", "other");
    }
    return d;
}

apply_todo_t apply_tick(apply_t *a, config_t *live, const char *busy, uint64_t now)
{
    if (!a || !a->loaded || !a->next) return APPLY_NOTHING;
    if (!a->started) a->started = now;
    bool second = !a->looked || now - a->looked >= LOOK_MS;
    if (second) {
        char w[APPLY_WORD];
        a->looked = now;
        bool news = read_marker(a->marker, w);
        if (!news && access(a->marker, F_OK) != 0 && errno == ENOENT) {     /* taken away: so is the save */
            memcpy(w, a->active, sizeof w);
            news = true;
        }
        if (news && strcmp(w, a->wanted) != 0) {
            memcpy(a->wanted, w, sizeof w);
            a->changed = now;
            a->checked = false;
            if (a->proven && strcmp(w, a->active) != 0) say(a, "waiting", "settling");
            else if (a->proven)                         say(a, "running", NULL);
        }
    }
    if (!a->proven && now - a->started >= PROVEN_MS) {
        a->proven = true;
        a->resumed = false;
        if (strcmp(a->wanted, a->active) != 0) say(a, "waiting", "settling");
        else                                   say(a, "running", NULL);
    }
    apply_todo_t todo = APPLY_NOTHING;
    if (!busy && !a->still) a->still = now;
    if (busy) a->still = 0;

    if (a->proven && strcmp(a->wanted, a->active) != 0 && now - a->changed >= SETTLE_MS) {
        bool waits = a->checked && !strcmp(a->state, "waiting");
        if (!a->checked || (waits && !busy && now - a->still >= STILL_MS)) {
            /* The first look, and the last one: a lot can happen to a file while a channel is in use. */
            apply_diff_t d = look(a, live);
            bool first = !a->checked;
            a->checked = true;
            if (d == APPLY_SAME || d == APPLY_LIVE) {
                if (d == APPLY_LIVE) { take_tables(live, a->next); todo = APPLY_TABLES; }
                *a->loaded = *a->next;
                memcpy(a->active, a->wanted, sizeof a->active);
                say(a, "running", NULL);
                log_info("links: the saved change is in use%s", d == APPLY_LIVE ? "" : " already");
            } else if (d == APPLY_RESTART) {
                say(a, "waiting", busy ? busy : "still");
                if (first) log_info("links: a saved change needs a new start of this program; it waits until the channel is free");
                else       todo = APPLY_LEAVE;
            }
        } else if (waits) {
            say(a, "waiting", busy ? busy : "still");
        }
    }
    if (second || todo == APPLY_TABLES) write_status(a, apply_resumed(a));
    return todo;
}

bool apply_leave(apply_t *a, const apply_note_t *note)
{
    say(a, "leaving", NULL);
    if (write_status(a, note)) return true;
    say(a, "waiting", "still");
    a->still = 0;           /* and again after a while, not in every turn */
    return false;
}
