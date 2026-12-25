/* fakehw.c — a hotspot board that is not there.
 *
 * One shared object with the functions of libgpiod and libasound that
 * smartspotd uses, and an SA818 radio module on a pseudo-terminal. Linked (or
 * preloaded) in place of those libraries it lets the WHOLE daemon run, every
 * source file of it as it is, on a machine without a radio. It opens no GPIO
 * chip, no sound card and no serial port, whatever there is.
 *
 * All of it is under one directory, $FAKEHW_DIR or /run/fakehw:
 *
 *   cos       read: "1" = somebody is transmitting to the hotspot (squelch open)
 *   codec     read: "ti" or "wm", the sound chip whose controls the card has
 *   gain      read and written, when it is there: the input gain, which the chip keeps when the daemon is killed
 *   jam       there: the chip takes no other input gain
 *   rssi_ms   read: how many ms the radio module takes to say how strong a signal is (not there: none)
 *   low       read: the GPIO lines that the board pulls to ground, such as "22 5" (none when it is not there);
 *             any other line reads high with a pull-up, and low without one
 *   busy      read: the lines that somebody else has, so that they cannot be had; dead: the ones that give no value
 *   firmware  read: what the radio module answers to AT+VERSION (SA868S_V1.3 when it is not there)
 *   only      read: "U" or "V": the radio module is made for that band and refuses a channel of the other one
 *   ear       there: what is written for the transmitter is listened to (heard, in the log)
 *   serial    made here: the radio module's port, for serial_port in the config
 *   log       written here, a line each time, with the time in ms (CLOCK_MONOTONIC):
 *               start PID          a daemon came up with this board
 *               ptt 1 | ptt 0      the hotspot's transmitter was keyed, let go
 *               sa818 AT+...       what the radio module was told to be set to
 *               level NAME VALUE   a control of the sound chip was set
 *               heard N P A B C    something sounded for N samples until now (the last one that was not zero), P at the most, with
 *                                  A of 700 Hz, B of 1000 Hz and C of 1900 Hz in it (peaks); written when it has been silent for 100 ms
 */
#define _GNU_SOURCE
#include <alsa/asoundlib.h>
#include <gpiod.h>

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static const char *path_of(const char *name, char *buf, size_t cap)
{
    const char *d = getenv("FAKEHW_DIR");
    snprintf(buf, cap, "%s/%s", d && d[0] == '/' ? d : "/run/fakehw", name);
    return buf;
}

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000 + (uint64_t)ts.tv_nsec / 1000000;
}

static void sleep_ms(int ms)
{
    struct timespec ts = { ms / 1000, (long)(ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static void note(const char *fmt, ...)
{
    char text[256], line[320], p[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    int n = snprintf(line, sizeof line, "%llu %s\n", (unsigned long long)now_ms(), text);
    int fd = open(path_of("log", p, sizeof p), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
    if (fd < 0) return;
    if (write(fd, line, (size_t)n) < 0) { /* the test will miss it and say so */ }
    close(fd);
}

static int cos_now(void)
{
    char p[256], c = '0';
    int fd = open(path_of("cos", p, sizeof p), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    if (read(fd, &c, 1) != 1) c = '0';
    close(fd);
    return c == '1';
}

/* What is in one of those files, without the end of its line; `without` when it is not there. */
static const char *word(const char *name, const char *without, char *buf, size_t cap)
{
    char p[256];
    int fd = open(path_of(name, p, sizeof p), O_RDONLY | O_CLOEXEC);
    ssize_t n = fd < 0 ? -1 : read(fd, buf, cap - 1);
    if (fd >= 0) close(fd);
    if (n < 0) { snprintf(buf, cap, "%s", without); return buf; }
    buf[n] = '\0';
    buf[strcspn(buf, "\r\n")] = '\0';
    return buf;
}

/* ---- the radio module: answers on a pseudo-terminal what an SA868S would ---- */

/* A module for one band only, and a channel ("0,434.9250,434.9250,...") of the other one. */
static bool other_band(const char *channel)
{
    char b[8];
    const char *mhz = strchr(channel, ',');
    word("only", "", b, sizeof b);
    return b[0] && mhz && (atof(mhz + 1) < 300) != (b[0] == 'V');
}

static void gain_kept(bool write_it);

static const char *rssi_says(void)
{
    char p[256], t[16] = "";
    int fd = open(path_of("rssi_ms", p, sizeof p), O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (read(fd, t, sizeof t - 1) > 0 && atoi(t) > 0) sleep_ms(atoi(t));
        close(fd);
    }
    return "RSSI:90";
}

static void *module_main(void *arg)
{
    int fd = (int)(intptr_t)arg;
    char line[200], group[160] = "", reply[220], name[64];
    size_t len = 0;
    for (;;) {
        char c;
        ssize_t n = read(fd, &c, 1);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { sleep_ms(20); continue; }
        if (c != '\n') {
            if (c != '\r' && len < sizeof line - 1) line[len++] = c;
            continue;
        }
        line[len] = '\0';
        len = 0;
        const char *say = NULL;
        if      (!strcmp(line, "AT+DMOCONNECT"))              say = "+DMOCONNECT:0";
        else if (!strcmp(line, "AT+VERSION")) {
            snprintf(reply, sizeof reply, "+VERSION:%s", word("firmware", "SA868S_V1.3", name, sizeof name));
            say = reply;
        } else if (!strncmp(line, "AT+DMOSETGROUP", 14) && line[14] && other_band(line + 15)) {
            say = "+DMOSETGROUP:1";
        } else if (!strncmp(line, "AT+DMOSETGROUP", 14) && line[14]) {
            snprintf(group, sizeof group, "%.150s", line + 15);
            say = "+DMOSETGROUP:0";
        } else if (!strcmp(line, "AT+DMOREADGROUP")) {
            snprintf(reply, sizeof reply, "+DMOREADGROUP:%s", group);
            say = reply;
        }
        else if (!strncmp(line, "AT+SETFILTER", 12))          say = "+DMOSETFILTER:0";
        else if (!strncmp(line, "AT+DMOSETVOLUME", 15))       say = "+DMOSETVOLUME:0";
        else if (!strncmp(line, "AT+SETTAIL", 10))            say = "+DMOSETTAIL:0";
        else if (!strcmp(line, "RSSI?") || !strcmp(line, "AT+RSSI?")) say = rssi_says();
        if (!strncmp(line, "AT+DMOSET", 9) || !strncmp(line, "AT+SET", 6)) note("sa818 %s", line);
        if (say) dprintf(fd, "%s\r\n", say);
    }
    return NULL;
}

__attribute__((constructor)) static void board_up(void)
{
    char link[256], name[128];
    const char *self = program_invocation_short_name;
    if (strcmp(self, "smartspotd") != 0)      /* preloaded: only the daemon has a board */
        return;
    int m = posix_openpt(O_RDWR | O_NOCTTY | O_CLOEXEC);
    if (m < 0 || grantpt(m) != 0 || unlockpt(m) != 0 || ptsname_r(m, name, sizeof name) != 0) return;
    int s = open(name, O_RDWR | O_NOCTTY | O_CLOEXEC);      /* kept open: the master then never sees a hang-up */
    if (s < 0) return;
    struct termios t;
    if (tcgetattr(s, &t) == 0) { cfmakeraw(&t); tcsetattr(s, TCSANOW, &t); }
    path_of("serial", link, sizeof link);
    unlink(link);
    if (symlink(name, link) != 0) return;
    gain_kept(false);
    note("start %d", (int)getpid());
    pthread_t th;
    if (pthread_create(&th, NULL, module_main, (void *)(intptr_t)m) == 0) pthread_detach(th);
}

/* ---- libgpiod ------------------------------------------------------------- */

struct gpiod_chip { int x; };
struct gpiod_chip_info { int x; };
struct gpiod_line_settings { enum gpiod_line_direction dir; enum gpiod_line_edge edge; enum gpiod_line_value out; enum gpiod_line_bias bias; };
struct gpiod_line_config { unsigned int offset; struct gpiod_line_settings s; };
struct gpiod_request_config { int x; };
struct gpiod_edge_event_buffer { int x; };
struct gpiod_line_request {
    struct gpiod_line_settings s;
    int fd[2];
    pthread_t thread;
    atomic_bool stop;
    atomic_int open;
};

struct gpiod_chip *gpiod_chip_open(const char *path)
{
    if (strcmp(path, "/dev/gpiochip0") != 0) { errno = ENOENT; return NULL; }
    return calloc(1, sizeof(struct gpiod_chip));
}
void gpiod_chip_close(struct gpiod_chip *c) { free(c); }
struct gpiod_chip_info *gpiod_chip_get_info(struct gpiod_chip *c) { (void)c; return calloc(1, sizeof(struct gpiod_chip_info)); }
void gpiod_chip_info_free(struct gpiod_chip_info *i) { free(i); }
const char *gpiod_chip_info_get_label(struct gpiod_chip_info *i) { (void)i; return "pinctrl-rp1"; }
size_t gpiod_chip_info_get_num_lines(struct gpiod_chip_info *i) { (void)i; return 54; }

struct gpiod_line_settings *gpiod_line_settings_new(void) { return calloc(1, sizeof(struct gpiod_line_settings)); }
void gpiod_line_settings_free(struct gpiod_line_settings *s) { free(s); }
int gpiod_line_settings_set_direction(struct gpiod_line_settings *s, enum gpiod_line_direction d) { s->dir = d; return 0; }
int gpiod_line_settings_set_edge_detection(struct gpiod_line_settings *s, enum gpiod_line_edge e) { s->edge = e; return 0; }
int gpiod_line_settings_set_bias(struct gpiod_line_settings *s, enum gpiod_line_bias b) { s->bias = b; return 0; }
void gpiod_line_settings_set_active_low(struct gpiod_line_settings *s, bool low) { (void)s; (void)low; }
int gpiod_line_settings_set_output_value(struct gpiod_line_settings *s, enum gpiod_line_value v) { s->out = v; return 0; }

struct gpiod_line_config *gpiod_line_config_new(void) { return calloc(1, sizeof(struct gpiod_line_config)); }
void gpiod_line_config_free(struct gpiod_line_config *c) { free(c); }
int gpiod_line_config_add_line_settings(struct gpiod_line_config *c, const unsigned int *offsets, size_t n,
                                        struct gpiod_line_settings *s)
{
    if (n != 1) return -1;
    c->offset = offsets[0];
    c->s = *s;
    return 0;
}
struct gpiod_request_config *gpiod_request_config_new(void) { return calloc(1, sizeof(struct gpiod_request_config)); }
void gpiod_request_config_free(struct gpiod_request_config *c) { free(c); }
void gpiod_request_config_set_consumer(struct gpiod_request_config *c, const char *who) { (void)c; (void)who; }

static void *squelch_main(void *arg)            /* the one input with edges: the receiver's squelch */
{
    struct gpiod_line_request *r = arg;
    while (!atomic_load(&r->stop)) {
        int v = cos_now();
        if (v != atomic_load(&r->open)) {
            atomic_store(&r->open, v);
            if (write(r->fd[1], "e", 1) < 0) { /* full: the reader has enough to wake up for */ }
        }
        sleep_ms(5);
    }
    return NULL;
}

/* Is this line in that file? */
static bool listed(const char *file, unsigned int line)
{
    char lines[128];
    const char *p = word(file, "", lines, sizeof lines);
    for (char *end; *p; p = end) {
        unsigned long n = strtoul(p, &end, 10);
        if (end == p) break;
        if (n == line) return true;
    }
    return false;
}

struct gpiod_line_request *gpiod_chip_request_lines(struct gpiod_chip *c, struct gpiod_request_config *rc,
                                                    struct gpiod_line_config *lc)
{
    (void)c; (void)rc;
    if (listed("busy", lc->offset)) { errno = EBUSY; return NULL; }
    struct gpiod_line_request *r = calloc(1, sizeof *r);
    if (!r) return NULL;
    r->s = lc->s;
    r->fd[0] = r->fd[1] = -1;
    if (r->s.edge == GPIOD_LINE_EDGE_BOTH) {
        if (pipe2(r->fd, O_NONBLOCK | O_CLOEXEC) != 0) { free(r); return NULL; }
        atomic_store(&r->open, cos_now());
        if (pthread_create(&r->thread, NULL, squelch_main, r) != 0) { close(r->fd[0]); close(r->fd[1]); free(r); return NULL; }
    } else if (r->s.dir == GPIOD_LINE_DIRECTION_OUTPUT) {
        note("ptt %d", r->s.out == GPIOD_LINE_VALUE_ACTIVE);
    }
    return r;
}
void gpiod_line_request_release(struct gpiod_line_request *r)
{
    if (r->s.edge == GPIOD_LINE_EDGE_BOTH) {
        atomic_store(&r->stop, true);
        pthread_join(r->thread, NULL);
        close(r->fd[0]);
        close(r->fd[1]);
    }
    free(r);
}
int gpiod_line_request_get_fd(struct gpiod_line_request *r) { return r->fd[0]; }
enum gpiod_line_value gpiod_line_request_get_value(struct gpiod_line_request *r, unsigned int off)
{
    if (r->s.edge != GPIOD_LINE_EDGE_BOTH) {    /* a line that is only read */
        if (listed("dead", off)) { errno = EIO; return GPIOD_LINE_VALUE_ERROR; }
        return listed("low", off) || r->s.bias != GPIOD_LINE_BIAS_PULL_UP ? GPIOD_LINE_VALUE_INACTIVE : GPIOD_LINE_VALUE_ACTIVE;
    }
    return atomic_load(&r->open) ? GPIOD_LINE_VALUE_ACTIVE : GPIOD_LINE_VALUE_INACTIVE;
}
int gpiod_line_request_set_value(struct gpiod_line_request *r, unsigned int off, enum gpiod_line_value v)
{
    (void)r; (void)off;
    note("ptt %d", v == GPIOD_LINE_VALUE_ACTIVE);
    return 0;
}
int gpiod_line_request_wait_edge_events(struct gpiod_line_request *r, int64_t ns)
{
    struct pollfd p = { r->fd[0], POLLIN, 0 };
    return poll(&p, 1, ns < 0 ? -1 : (int)(ns / 1000000)) > 0 ? 1 : 0;
}
struct gpiod_edge_event_buffer *gpiod_edge_event_buffer_new(size_t n) { (void)n; return calloc(1, sizeof(struct gpiod_edge_event_buffer)); }
void gpiod_edge_event_buffer_free(struct gpiod_edge_event_buffer *b) { free(b); }
int gpiod_line_request_read_edge_events(struct gpiod_line_request *r, struct gpiod_edge_event_buffer *b, size_t n)
{
    char c[16];
    (void)b;
    ssize_t got = read(r->fd[0], c, n < sizeof c ? n : sizeof c);
    return got < 0 ? -1 : (int)got;
}

/* ---- libasound: a card that is always in time ------------------------------- */

struct _snd_pcm { bool capture; unsigned int rate; uint64_t due_us; };

static uint64_t now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000 + (uint64_t)ts.tv_nsec / 1000;
}

const char *snd_strerror(int e) { return strerror(e < 0 ? -e : e); }
int snd_pcm_open(snd_pcm_t **p, const char *name, snd_pcm_stream_t s, int mode)
{
    (void)name; (void)mode;
    *p = calloc(1, sizeof **p);
    if (!*p) return -ENOMEM;
    (*p)->capture = s == SND_PCM_STREAM_CAPTURE;
    (*p)->rate = 16000;
    return 0;
}
int snd_pcm_close(snd_pcm_t *p) { free(p); return 0; }
int snd_pcm_prepare(snd_pcm_t *p) { (void)p; return 0; }
int snd_pcm_start(snd_pcm_t *p) { p->due_us = now_us(); return 0; }
int snd_pcm_drop(snd_pcm_t *p) { (void)p; return 0; }
int snd_pcm_resume(snd_pcm_t *p) { (void)p; return 0; }
snd_pcm_sframes_t snd_pcm_avail_update(snd_pcm_t *p) { (void)p; return 0; }
static bool voice_in(int16_t *s, size_t n);
snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *p, void *buf, snd_pcm_uframes_t n)
{
    uint64_t now = now_us();
    if (!p->due_us || p->due_us + 1000000 < now) p->due_us = now;
    p->due_us += (uint64_t)n * 1000000 / p->rate;
    if (p->due_us > now) {
        struct timespec ts = { (time_t)((p->due_us - now) / 1000000), (long)((p->due_us - now) % 1000000) * 1000 };
        nanosleep(&ts, NULL);
    }
    int16_t *s = buf;                           /* what the receiver hears: a plain tone, two channels */
    if (voice_in(s, (size_t)n)) return (snd_pcm_sframes_t)n;
    for (snd_pcm_uframes_t i = 0; i < n; i++)
        s[2 * i] = s[2 * i + 1] = (int16_t)(((i / 20) & 1) ? 3000 : -3000);
    return (snd_pcm_sframes_t)n;
}
/* What the sound card gets for the transmitter, when "ear" is there: the daemon's own samples, whatever its log says. */
static void ear(const int16_t *s, size_t n, unsigned rate)
{
    static const double HZ[3] = { 700, 1000, 1900 };
    static double re[3], im[3];                 /* of what sounds now */
    static uint64_t len, last;
    static int peak;
    char p[256];
    if (!len && access(path_of("ear", p, sizeof p), F_OK) != 0) return;
    for (size_t i = 0; i < n; i++) {
        int l = s[2 * i], r = s[2 * i + 1], a = abs(l) > abs(r) ? abs(l) : abs(r);
        if (!len && !a) continue;
        for (int k = 0; k < 3; k++) {
            double w = 2 * 3.14159265358979323846 * HZ[k] * (double)(len % rate) / rate;
            re[k] += l * cos(w); im[k] += l * sin(w);
        }
        len++;
        if (a) last = len;
        if (a > peak) peak = a;
        if (len - last < rate / 10) continue;
        double of[3];
        for (int k = 0; k < 3; k++) { of[k] = 2 * sqrt(re[k] * re[k] + im[k] * im[k]) / (double)last; re[k] = im[k] = 0; }
        note("heard %llu %d %.0f %.0f %.0f", (unsigned long long)last, peak, of[0], of[1], of[2]);
        len = last = 0; peak = 0;
    }
}
snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *p, const void *buf, snd_pcm_uframes_t n) { ear(buf, (size_t)n, p->rate); return (snd_pcm_sframes_t)n; }

size_t snd_pcm_hw_params_sizeof(void) { return 64; }
size_t snd_pcm_sw_params_sizeof(void) { return 64; }
int snd_pcm_hw_params_any(snd_pcm_t *p, snd_pcm_hw_params_t *h) { (void)p; (void)h; return 0; }
int snd_pcm_hw_params_set_access(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_access_t a) { (void)p; (void)h; (void)a; return 0; }
int snd_pcm_hw_params_set_format(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_format_t f) { (void)p; (void)h; (void)f; return 0; }
int snd_pcm_hw_params_set_channels(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned int n) { (void)p; (void)h; (void)n; return 0; }
int snd_pcm_hw_params_set_rate_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned int *r, int *d) { (void)h; (void)d; p->rate = *r; return 0; }
int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t *v, int *d) { (void)p; (void)h; (void)v; (void)d; return 0; }
int snd_pcm_hw_params_set_buffer_size_near(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t *v) { (void)p; (void)h; (void)v; return 0; }
int snd_pcm_hw_params(snd_pcm_t *p, snd_pcm_hw_params_t *h) { (void)p; (void)h; return 0; }
int snd_pcm_sw_params_current(snd_pcm_t *p, snd_pcm_sw_params_t *s) { (void)p; (void)s; return 0; }
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *p, snd_pcm_sw_params_t *s, snd_pcm_uframes_t v) { (void)p; (void)s; (void)v; return 0; }
int snd_pcm_sw_params_set_avail_min(snd_pcm_t *p, snd_pcm_sw_params_t *s, snd_pcm_uframes_t v) { (void)p; (void)s; (void)v; return 0; }
int snd_pcm_sw_params(snd_pcm_t *p, snd_pcm_sw_params_t *s) { (void)p; (void)s; return 0; }

/* The mixer of the card: there, and everything it is asked for goes well. */
static char thing;
int snd_mixer_open(snd_mixer_t **m, int mode) { (void)mode; *m = (snd_mixer_t *)(void *)&thing; return 0; }
int snd_mixer_close(snd_mixer_t *m) { (void)m; return 0; }
int snd_mixer_attach(snd_mixer_t *m, const char *n) { (void)m; (void)n; return 0; }
int snd_mixer_selem_register(snd_mixer_t *m, struct snd_mixer_selem_regopt *o, snd_mixer_class_t **c) { (void)m; (void)o; (void)c; return 0; }
int snd_mixer_load(snd_mixer_t *m) { (void)m; return 0; }
size_t snd_mixer_selem_id_sizeof(void) { return 64; }
void snd_mixer_selem_id_set_index(snd_mixer_selem_id_t *i, unsigned int v) { (void)i; (void)v; }
void snd_mixer_selem_id_set_name(snd_mixer_selem_id_t *i, const char *v) { (void)i; (void)v; }
snd_mixer_elem_t *snd_mixer_find_selem(snd_mixer_t *m, const snd_mixer_selem_id_t *i) { (void)m; (void)i; return (snd_mixer_elem_t *)(void *)&thing; }
int snd_mixer_selem_get_playback_volume_range(snd_mixer_elem_t *e, long *lo, long *hi) { (void)e; *lo = 0; *hi = 127; return 0; }
int snd_mixer_selem_get_capture_volume_range(snd_mixer_elem_t *e, long *lo, long *hi) { (void)e; *lo = 0; *hi = 63; return 0; }
int snd_mixer_selem_set_playback_volume_all(snd_mixer_elem_t *e, long v) { (void)e; note("drive %ld", v); return 0; }
int snd_mixer_selem_set_capture_volume_all(snd_mixer_elem_t *e, long v) { (void)e; (void)v; return 0; }
/* The controls of the card by name. "codec" in the board's directory says which chip is on it: "ti" or "wm".
 * Without that file every control is there (as both chips at once: no known one) and has no value of its own. */
struct control { const char *chip, *name; long max, v[2]; int db_min, db_step; };     /* what the card says of its steps: 1/100 dB */
static struct control CONTROLS[] = {
    { "ti", "PGA Level Volume", 95, { 33, 33 }, 0, 0 },     { "ti", "PCM Playback Volume", 175, { 104, 104 }, -6350, 50 },      /* tlv320aic32x4.c: tlv_pcm */
    { "ti", "ADC Level Volume", 64, { 24, 24 }, 0, 0 },    { "ti", "AGC Left Switch", 1, { 0, 0 }, 0, 0 }, { "ti", "AGC Right Switch", 1, { 0, 0 }, 0, 0 },
    { "ti", "LO Driver Gain Volume", 35, { 6, 6 }, -600, 100 },      /* tlv_driver_gain */
    { "wm", "Capture Volume", 63, { 12, 12 }, 0, 0 },
    { "wm", "Headphone Playback Volume", 127, { 97, 97 }, 0, 0 }, { "wm", "ALC Function", 3, { 0, 0 }, 0, 0 },
};
struct ctl_any { long v[2]; char name[44]; };           /* an id, an info and a value are all this: 64 bytes at most */
_Static_assert(sizeof(struct ctl_any) <= 64, "the sizes below");
static const char *chip_now(void)
{
    static char chip[4];
    char p[256];
    int fd = open(path_of("codec", p, sizeof p), O_RDONLY | O_CLOEXEC);
    ssize_t n = fd < 0 ? 0 : read(fd, chip, 2);
    if (fd >= 0) close(fd);
    chip[n > 0 ? n : 0] = '\0';
    return chip;
}
static struct control *control_of(const char *name)
{
    for (size_t i = 0; i < sizeof CONTROLS / sizeof CONTROLS[0]; i++)
        if (!strcmp(CONTROLS[i].name, name)) return &CONTROLS[i];
    return NULL;
}
/* "voice" in the board's directory (16 bit, 16 kHz, one channel): what is said into the radio, over and over, through
 * the input gain as it is set; the file is as at the gain the chip has at first. */
static bool voice_in(int16_t *s, size_t n)
{
    static int16_t said[16000 * 10];
    static size_t len, at;
    char p[256];
    int fd = open(path_of("voice", p, sizeof p), O_RDONLY | O_CLOEXEC);
    if (fd < 0) { len = 0; return false; }
    if (!len) {
        ssize_t got = read(fd, said, sizeof said);
        len = got > 0 ? (size_t)got / 2 : 0;
        at = 0;                                 /* what is put there begins at its beginning */
    }
    close(fd);
    if (!len) return false;
    bool ti = !strcmp(chip_now(), "ti");
    double db = ti ? 0.5 * (double)(control_of("PGA Level Volume")->v[0] - 33) : 0.75 * (double)(control_of("Capture Volume")->v[0] - 12);
    double by = exp(db * 0.11512925464970229);
    for (size_t i = 0; i < n; i++, at++) {
        double x = said[at % len] * by;
        s[2 * i] = s[2 * i + 1] = (int16_t)(x > 32767 ? 32767 : x < -32768 ? -32768 : x);
    }
    return true;
}
static bool input_gain(const struct control *k) { return !strcmp(k->name, "PGA Level Volume") || !strcmp(k->name, "Capture Volume"); }
static void gain_kept(bool write_it)
{
    char p[256], t[16] = "";
    int fd = open(path_of("gain", p, sizeof p), (write_it ? O_WRONLY | O_TRUNC : O_RDONLY) | O_CLOEXEC);
    if (fd < 0) return;
    struct control *k = control_of(!strcmp(chip_now(), "ti") ? "PGA Level Volume" : "Capture Volume");
    if (write_it) {
        int n = snprintf(t, sizeof t, "%ld\n", k->v[0]);
        if (write(fd, t, (size_t)n) < 0) { /* the test will miss it and say so */ }
    } else if (read(fd, t, sizeof t - 1) > 0)
        k->v[0] = k->v[1] = atol(t);
    close(fd);
}

static void name_to(void *to, const void *from)
{
    memcpy(((struct ctl_any *)to)->name, ((const struct ctl_any *)from)->name, sizeof ((struct ctl_any *)to)->name);
}
int snd_ctl_open(snd_ctl_t **c, const char *n, int mode) { (void)n; (void)mode; *c = (snd_ctl_t *)(void *)&thing; return 0; }
int snd_ctl_close(snd_ctl_t *c) { (void)c; return 0; }
size_t snd_ctl_elem_id_sizeof(void) { return 64; }
size_t snd_ctl_elem_info_sizeof(void) { return 64; }
size_t snd_ctl_elem_value_sizeof(void) { return 64; }
void snd_ctl_elem_id_set_interface(snd_ctl_elem_id_t *i, snd_ctl_elem_iface_t v) { (void)i; (void)v; }
void snd_ctl_elem_id_set_name(snd_ctl_elem_id_t *i, const char *v)
{
    struct ctl_any *a = (void *)i;
    snprintf(a->name, sizeof a->name, "%s", v);
}
void snd_ctl_elem_info_set_id(snd_ctl_elem_info_t *i, const snd_ctl_elem_id_t *v) { name_to(i, v); }
int snd_ctl_elem_info(snd_ctl_t *c, snd_ctl_elem_info_t *i)
{
    (void)c;
    const char *chip = chip_now();
    const struct control *k = control_of(((struct ctl_any *)(void *)i)->name);
    return !chip[0] || (k && !strcmp(k->chip, chip)) ? 0 : -ENOENT;
}
static const struct control *control_in(const snd_ctl_elem_info_t *i) { return control_of(((const struct ctl_any *)(const void *)i)->name); }
unsigned int snd_ctl_elem_info_get_count(const snd_ctl_elem_info_t *i) { return control_in(i) ? 2 : 1; }
long snd_ctl_elem_info_get_min(const snd_ctl_elem_info_t *i) { (void)i; return 0; }
long snd_ctl_elem_info_get_max(const snd_ctl_elem_info_t *i) { const struct control *k = control_in(i); return k ? k->max : 1; }
snd_ctl_elem_type_t snd_ctl_elem_info_get_type(const snd_ctl_elem_info_t *i) { (void)i; return SND_CTL_ELEM_TYPE_INTEGER; }
void snd_ctl_elem_info_get_id(const snd_ctl_elem_info_t *i, snd_ctl_elem_id_t *v) { name_to(v, i); }
/* The dB scale of a control, as the kernel gives it and alsa-lib reads it: type, length, the lowest, the step. */
int snd_ctl_elem_tlv_read(snd_ctl_t *c, const snd_ctl_elem_id_t *i, unsigned int *tlv, unsigned int size)
{
    (void)c;
    const struct control *k = control_of(((const struct ctl_any *)(const void *)i)->name);
    if (!k || !k->db_step || size < 4 * sizeof *tlv) return -ENXIO;
    tlv[0] = SND_CTL_TLVT_DB_SCALE; tlv[1] = 2 * sizeof *tlv; tlv[2] = (unsigned)k->db_min; tlv[3] = (unsigned)k->db_step;
    return 0;
}
int snd_tlv_parse_dB_info(unsigned int *tlv, unsigned int size, unsigned int **db)
{
    if (size < 4 * sizeof *tlv || tlv[0] != SND_CTL_TLVT_DB_SCALE) return -EINVAL;
    *db = tlv;
    return (int)(4 * sizeof *tlv);
}
int snd_tlv_convert_to_dB(unsigned int *tlv, long lo, long hi, long v, long *gain)
{
    (void)hi;
    *gain = (v - lo) * (long)(tlv[3] & 0xffff) + (int)tlv[2];
    return 0;
}
void snd_ctl_elem_value_set_id(snd_ctl_elem_value_t *v, const snd_ctl_elem_id_t *i) { name_to(v, i); }
void snd_ctl_elem_value_set_integer(snd_ctl_elem_value_t *v, unsigned int n, long x) { if (n < 2) ((struct ctl_any *)(void *)v)->v[n] = x; }
void snd_ctl_elem_value_set_boolean(snd_ctl_elem_value_t *v, unsigned int n, long x) { snd_ctl_elem_value_set_integer(v, n, x); }
void snd_ctl_elem_value_set_enumerated(snd_ctl_elem_value_t *v, unsigned int n, unsigned int x) { (void)v; (void)n; (void)x; }
int snd_ctl_elem_value_get_boolean(const snd_ctl_elem_value_t *v, unsigned int n) { return n < 2 ? (int)((const struct ctl_any *)(const void *)v)->v[n] : 0; }
unsigned int snd_ctl_elem_value_get_enumerated(const snd_ctl_elem_value_t *v, unsigned int n) { return n < 2 ? (unsigned int)((const struct ctl_any *)(const void *)v)->v[n] : 0; }
long snd_ctl_elem_value_get_integer(const snd_ctl_elem_value_t *v, unsigned int n) { return n < 2 ? ((const struct ctl_any *)(const void *)v)->v[n] : 0; }
int snd_ctl_elem_read(snd_ctl_t *c, snd_ctl_elem_value_t *v)
{
    (void)c;
    struct ctl_any *a = (void *)v;
    const struct control *k = control_of(a->name);
    if (!k) return -ENOENT;
    a->v[0] = k->v[0]; a->v[1] = k->v[1];
    return 0;
}
int snd_ctl_elem_write(snd_ctl_t *c, snd_ctl_elem_value_t *v)
{
    (void)c;
    const struct ctl_any *a = (const void *)v;
    const char *chip = chip_now();
    struct control *k = control_of(a->name);
    if (!chip[0] || !k) return 0;
    if (strcmp(k->chip, chip) != 0) return -ENOENT;
    char p[256];
    if (input_gain(k) && access(path_of("jam", p, sizeof p), F_OK) == 0) return -EIO;
    k->v[0] = a->v[0]; k->v[1] = a->v[1];
    note("level %s %ld", k->name, a->v[0]);
    if (input_gain(k)) gain_kept(true);
    return 0;
}
