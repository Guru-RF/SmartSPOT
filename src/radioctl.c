#include "radioctl.h"
#include "log.h"
#include "util.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#define LINE_MAX_  1536        /* the longest: a ctcss-set with every tone of the table in it */
#define CLIENT_MS  3000         /* to say what it wants                       */
#define RETUNE_MS  20000        /* the module answers long before, or never   */
#define RADIO      0

typedef struct {
    int      fd;                /* -1 = free */
    char     buf[LINE_MAX_];
    size_t   len;
    uint64_t since;
} client_t;

struct radioctl {
    config_t    *cfg;
    radio_mgr_t *mgr;
    engine_t    *eng;
    char         card[72];
    codec_t      codec;
    char         path[108];
    control_t   *ctl;           /* where somebody may listen; NULL = nowhere */
    int          lfd;
    client_t     cl[RADIOCTL_MAX_CLIENTS];
    int          waits;         /* the client whose channel the module is given, -1 = none */
    bool         retuning;
    bool         lost;          /* the module may have another channel than the one set: nothing is transmitted */
    bool         unanswered;    /* ... or it has not answered for RETUNE_MS: nor then                           */
    uint64_t     retune_since;
    radio_channel_t want;
    radio_band_t want_band;     /* the setting that goes with it */
    char         test_id[33];

    /* LEAVE: it is over, but for what was recorded at another gain. STUCK: the codec does not take its gain back */
    enum { CAL_OFF, CAL_WAIT, CAL_MEASURE, CAL_READY, CAL_SET, CAL_LEAVE, CAL_STUCK } cal;
    char         cal_id[33];            /* of the last one, after its end as well */
    uint64_t     cal_since, cal_lease;  /* since: of the phase                    */
    unsigned     cal_beats;
    uint64_t     cal_beat_ms;
    char         cal_why[200];          /* how the last one ended; "" = it did not yet */
    bool         cal_good;              /* ... with the gain as it should be      */
    int          cal_from, cal_to;
    cal_result_t cal_res;
    level_t      cal_was;               /* the input gain before it */
    long         cal_orig, cal_gain;    /* ... in the codec's steps; and what it measures with */
    bool         cal_held;              /* the codec has another one now, that has to go */
    bool         cal_deaf;              /* the gain was changed: until cal_settled nothing counts */
    unsigned     cal_settled;           /* ... in beats */
    uint64_t     cal_begun;
    int          cal_downs;             /* how often it was too loud */
    bool         cal_heard;             /* a voice, at some gain */
};

static void cal_leave(radioctl_t *c);
static bool cal_back(radioctl_t *c);
static bool gain_wanted(const config_t *cfg, codec_t codec, long *raw);
static void cal_stuck(radioctl_t *c);

radioctl_t *radioctl_new(const char *path, config_t *cfg, radio_mgr_t *mgr, engine_t *eng,
                         const char *card, codec_t codec)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    if (!cfg || cfg->n_radios < 1 || !mgr || !eng || strlen(path) >= sizeof a.sun_path)
        return NULL;
    radioctl_t *c = calloc(1, sizeof *c);
    if (!c)
        return NULL;
    c->cfg = cfg;
    c->mgr = mgr;
    c->eng = eng;
    c->codec = codec;
    c->waits = -1;
    snprintf(c->card, sizeof c->card, "%s", card);
    snprintf(c->path, sizeof c->path, "%s", path);
    memcpy(a.sun_path, path, strlen(path) + 1);
    for (int i = 0; i < RADIOCTL_MAX_CLIENTS; i++) c->cl[i].fd = -1;
    c->lfd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    unlink(path);
    mode_t old = umask(0177);
    int rc = c->lfd < 0 ? -1 : bind(c->lfd, (struct sockaddr *)&a, sizeof a);
    umask(old);
    if (rc != 0 || listen(c->lfd, RADIOCTL_MAX_CLIENTS) != 0) {
        log_warn("radioctl: no socket at %s (%s): the setup pages cannot set the radio", path, strerror(errno));
        if (c->lfd >= 0) close(c->lfd);
        free(c);
        return NULL;
    }
    if (cfg->audio.gain_lost && gain_wanted(cfg, codec, &c->cal_orig)) {
        c->cal_held = true;
        radio_cal_start(mgr, RADIO, CAL_WAIT_MS + CAL_MEASURE_MS + 1000);
        engine_set_cal(eng, true);
        cal_stuck(c);
    }
    return c;
}

static void cal_end(radioctl_t *c, const char *why);

static void drop(radioctl_t *c, int i)
{
    if (c->cl[i].fd >= 0) close(c->cl[i].fd);
    c->cl[i].fd = -1;
    if (c->waits == i) c->waits = -1;       /* the module is done with all the same */
}

void radioctl_free(radioctl_t *c)
{
    if (!c)
        return;
    engine_test_stop(c->eng, "the program ends");
    cal_end(c, "the program ends");
    if (c->cal == CAL_STUCK && !cal_back(c))
        log_error("radioctl: the codec still has the gain of a calibration: the next start tries again");
    cal_leave(c);
    for (int i = 0; i < RADIOCTL_MAX_CLIENTS; i++) drop(c, i);
    close(c->lfd);
    unlink(c->path);
    free(c);
}

int radioctl_fds(const radioctl_t *c, struct pollfd fds[RADIOCTL_MAX_FDS])
{
    int n = 0;
    fds[n++] = (struct pollfd){ .fd = c->lfd, .events = POLLIN };
    for (int i = 0; i < RADIOCTL_MAX_CLIENTS; i++)
        if (c->cl[i].fd >= 0 && c->waits != i)
            fds[n++] = (struct pollfd){ .fd = c->cl[i].fd, .events = POLLIN };
    return n;
}

__attribute__((format(printf, 3, 4)))
static void answer(radioctl_t *c, int i, const char *fmt, ...)
{
    char out[4096];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(out, sizeof out - 1, fmt, ap);
    va_end(ap);
    if (n < 0 || n >= (int)sizeof out - 1)
        n = snprintf(out, sizeof out - 1, "{\"ok\":false,\"error\":\"too long\"}");
    out[n++] = '\n';
    /* a fresh socket takes this at once; who does not read it has had their turn */
    if (send(c->cl[i].fd, out, (size_t)n, MSG_NOSIGNAL) < 0)
        log_debug("radioctl: answer: %s", strerror(errno));
    drop(c, i);
}

static void refuse(radioctl_t *c, int i, const char *why) { answer(c, i, "{\"ok\":false,\"error\":\"%s\"}", why); }

static const char *BUSY = "The channel is in use: try again when it is quiet";
static const char *CALIBRATING = "The receive level is being calibrated: wait until that is done, or cancel it";
static const char *STUCK = "The codec did not take back the input gain it had: nothing is received or transmitted until it does. Restart the hotspot program";
static const char *RETUNING = "The radio module is being set to another channel: try again in a moment";
static const char *NO_ANSWER = "The radio module does not answer: restart the hotspot program";
static const char *LOST = "The radio module is on no channel that is known: nothing is transmitted until it has one again. Set the channel again, or restart the hotspot program";
static const char *TRANSMITTING = "The hotspot is transmitting: try again when it has stopped";
static const char *TESTING = "The output test is on: stop it first";
static const char *WANTED = "Something waits to be transmitted: try again when it has been";
static const char *TUNING = "The input level is being tuned (#09#): try again when that is done";
static const char *CALL = "A call is on: try again when it has ended";
static const char *POWER = "A power action waits for its confirmation, or is carried out: try again when that is over";
static const char *HELD = "The hotspot holds the channel closed: nothing is set until it opens it again";
static const char *const CAL_PHASE[] = { "over", "wait", "measure", "ready", "set", "over", "over" };
static const char *busy(const radioctl_t *c) { return c->cal == CAL_STUCK ? STUCK : c->cal ? CALIBRATING : BUSY; }

/* What the page asks for, as far as what goes on stands in its way (radioctl.h: the table). */
typedef enum { ASK_INPUT, ASK_OUTPUT, ASK_CHANNEL, ASK_CAL, ASK_PARROT, ASK_TEST } ask_t;

/* The PTT line is down: in the transmitter's delay and tail as well, where the engine has nothing on the air. Both are
 * the main thread's (radio_ptt, radio_tick), as this is. */
static bool keyed(const radioctl_t *c)
{
    const radio_state_t *s = radio_mgr_state(c->mgr, RADIO);
    return !s || s->ptt || s->carrier;
}

/* Why not now, in the words for it; NULL: now. What is received stands in the way of the output test only. */
static const char *in_the_way(const radioctl_t *c, ask_t ask)
{
    if (c->cal)
        return busy(c);
    unsigned u = engine_uses(c->eng);
    if (c->retuning || ((u & ENGINE_RETUNE) && !c->lost))
        return c->unanswered ? NO_ANSWER : RETUNING;
    if (u & ENGINE_CLOSED)                  /* not for a calibration of this page's: the unit goes down (standby.h) */
        return HELD;
    if (c->lost && ask != ASK_INPUT && ask != ASK_OUTPUT && ask != ASK_CHANNEL)
        return LOST;
    if (ask == ASK_INPUT)
        return u & ENGINE_TUNING ? TUNING : NULL;
    if (engine_test_tone(c->eng) != TONE_NONE)
        return TESTING;
    if ((u & ENGINE_TRANSMITTING) || control_remote_keyed(c->ctl) || (ask == ASK_CHANNEL && keyed(c)))
        return TRANSMITTING;                /* (for the engine an over of somebody over the network is a local one: remote.h) */
    if (ask == ASK_OUTPUT)
        return NULL;
    if (u & ENGINE_TUNING)
        return TUNING;
    if (u & ENGINE_CALL)
        return CALL;
    if (u & ENGINE_POWER)
        return POWER;
    if (ask == ASK_TEST)
        return u & ENGINE_RECEIVING ? BUSY : u & ENGINE_WAITING ? WANTED : u ? BUSY : NULL;
    return NULL;
}
static const char *const TONE_WORD[] = { [TONE_NONE] = "", [TONE_ONE] = "one", [TONE_TWO] = "two" };

/* ---- get ---- */

static void level_json(const radioctl_t *c, level_which_t w, char *out, size_t cap)
{
    level_t l;
    if (w == LEVEL_INPUT && c->cal_held && c->cal != CAL_SET && c->cal_was.key)
        l = c->cal_was;                 /* what a calibration listens with is nobody's setting */
    else if (levels_get(c->card, c->codec, w, c->cfg, &l) != 0) {
        snprintf(out, cap, "null");
        return;
    }
    int n = snprintf(out, cap, "{\"value\":%d,\"min\":%d,\"max\":%d,\"unit\":\"%s\",\"key\":\"%s\"",
                     l.value, l.min, l.max, l.unit, l.key);
    if (l.db_known)
        n += snprintf(out + n, cap - (size_t)n, ",\"db\":%.1f,\"db_step\":%.1f", l.db, l.db_step);
    snprintf(out + n, cap - (size_t)n, "}");
}

static const char *const BAND_WORD[] = { [BAND_AUTO] = "auto", [BAND_VHF] = "vhf", [BAND_UHF] = "uhf" };

/* "[lowest,highest]" that may be set in that band, "null" when there is none */
static void limits_json(const radio_config_t *r, radio_band_t b, char out[32])
{
    uint32_t lo, hi;
    config_band_limits(r, b, &lo, &hi);
    if (lo > hi) snprintf(out, 32, "null");
    else         snprintf(out, 32, "[%u,%u]", lo, hi);
}

static void do_get(radioctl_t *c, int i)
{
    static const char *const FROM[] = { [BAND_BY_DEFAULT] = "default", [BAND_BY_CHANNEL] = "channel",
                                        [BAND_BY_BOARD] = "board", [BAND_BY_SETTING] = "manual" };
    const radio_config_t *r = &c->cfg->radios[RADIO];
    const radio_state_t  *s = radio_mgr_state(c->mgr, RADIO);
    uint32_t lo, hi;
    char in[200], outp[200], tones[400], fw[48], uhf[32], vhf[32];
    band_source_t from;
    radio_band_t band = config_radio_band(r, &from);
    size_t o = 0;
    config_radio_bounds(r, &lo, &hi);
    limits_json(r, BAND_UHF, uhf);
    limits_json(r, BAND_VHF, vhf);
    level_json(c, LEVEL_INPUT, in, sizeof in);
    level_json(c, LEVEL_OUTPUT, outp, sizeof outp);
    for (int t = 1; t < SA818_CTCSS_COUNT; t++)
        o += (size_t)snprintf(tones + o, sizeof tones - o, "%s\"%s\"", t > 1 ? "," : "", sa818_ctcss_str(t));
    size_t k = 0;                           /* the firmware in the module's own words: letters, digits, _ . - */
    bool whole = true;                      /* ...and whether that is all it said: nothing left out, nothing cut off */
    for (const char *p = s ? s->firmware : ""; *p; p++)
        if (((*p >= '0' && *p <= '9') || (*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z') || strchr("_.-", *p)) && k + 1 < sizeof fw)
            fw[k++] = *p;
        else
            whole = false;
    fw[k] = '\0';
    /* The output test: switched off by the owner, switched on by the owner, or on because the file says nothing about it.
     * The pages offer the last one only on the unit's own network (image/setup/smartspot_setup/portal.py). */
    const char *policy = !c->cfg->audio.output_test ? "off" : c->cfg->audio.output_test_set ? "on" : "default";
    uint64_t now = mono_ms();
    answer(c, i,
        "{\"ok\":true,\"radio\":{\"firmware\":\"%s\",\"firmware_whole\":%s,\"band\":\"%s\",\"band_set\":\"%s\",\"band_from\":\"%s\",\"board_band\":\"%s\","
        "\"rx_hz\":%u,\"tx_hz\":%u,\"wide\":%s,"
        "\"tx_tone\":\"%s\",\"rx_tone_set\":%s,\"squelch\":%d,\"min_hz\":%u,\"max_hz\":%u,\"own_limits\":%s,"
        "\"limits\":{\"uhf\":%s,\"vhf\":%s},\"tones\":[%s]},"
        "\"audio\":{\"codec\":\"%s\",\"input\":%s,\"output\":%s,\"voice_gate\":%s,\"both\":true},"
        "\"smeter\":{\"profile\":\"%s\",\"lo\":%d,\"hi\":%d},"
        "\"test\":{\"allowed\":%s,\"policy\":\"%s\",\"max_ms\":%d,\"most_ms\":%d,\"mode\":\"%s\",\"left_ms\":%d,\"ended\":\"%s\"},\"cal\":{\"on\":%s,\"stuck\":%s},\"quiet\":%s,"
        "\"parrot\":{\"armed\":%s,\"playing\":%s}}",
        fw, *fw && whole ? "true" : "false", BAND_WORD[band], BAND_WORD[r->band], FROM[from], r->board_band == BAND_AUTO ? "none" : BAND_WORD[r->board_band],
        r->freq_rx_hz, r->freq_tx_hz, r->bandwidth ? "true" : "false",
        r->ctcss_tx ? sa818_ctcss_str(r->ctcss_tx) : "off", r->ctcss_rx ? "true" : "false", r->squelch,
        lo, hi, r->freq_min_hz || r->freq_max_hz ? "true" : "false", uhf, vhf, tones,
        levels_codec_name(c->codec), in, outp, c->cfg->audio.voice_gate ? "true" : "false",
        r->smeter_notenna2 ? "dummy" : "external", r->smeter_rssi_lo, r->smeter_rssi_hi,
        c->cfg->audio.output_test ? "true" : "false", policy, ENGINE_TEST_OLD_MS, ENGINE_TEST_MS, TONE_WORD[engine_test_tone(c->eng)], engine_test_left_ms(c->eng, now),
        engine_test_why(c->eng), c->cal && c->cal != CAL_LEAVE ? "true" : "false", c->cal == CAL_STUCK ? "true" : "false", engine_quiet(c->eng) && !c->retuning && !c->lost ? "true" : "false",
        engine_parrot_armed(c->eng) ? "true" : "false", engine_parrot_playing(c->eng) ? "true" : "false");
}

/* ---- parrot ----
 * The internal parrot: the same as #2# on the radio, armed or disarmed (engine_parrot_arm). Armed only while nothing
 * else has the radio (radioctl.h): what is received is no reason, the over that is on goes on as it was. Disarmed always:
 * that only takes away. It says whether it changed anything, and what is so now: a page that was open before #2# was
 * dialled asks for what it shows, and gets that. */

static void do_parrot(radioctl_t *c, int i, bool on)
{
    const char *why = on && !engine_parrot_armed(c->eng) ? in_the_way(c, ASK_PARROT) : NULL;
    if (why) {
        refuse(c, i, why);
        return;
    }
    engine_parrot_result_t r = engine_parrot_arm(c->eng, on);
    if (r == PARROT_BUSY)
        refuse(c, i, TRANSMITTING);         /* nothing else of engine_parrot_arm()'s is left: see in_the_way() */
    else
        answer(c, i, "{\"ok\":true,\"changed\":%s,\"armed\":%s}", r == PARROT_SET ? "true" : "false",
               engine_parrot_armed(c->eng) ? "true" : "false");
}

/* ---- ctcss ----
 * The CTCSS page: the map of tones to talkgroups, the announcements and their tone ([ctcss], config.h). Nothing of it
 * is the module's while the tones are made in software, so nothing waits for the channel to be quiet: the next over
 * that begins is looked at with the new map, and what is transmitted has the new tone at once. The radio's own tone
 * is the Radio page's (channel), and is only shown here. */

static const char *tone_word_of(int t) { return t > 0 && t < SA818_CTCSS_COUNT ? sa818_ctcss_str(t) : "off"; }

/* A name as JSON has it: what is not a plain character of it is left out. */
static void plain(const char *in, char *out, size_t cap)
{
    size_t k = 0;
    for (const unsigned char *p = (const unsigned char *)(in ? in : ""); *p && k + 1 < cap; p++)
        if (*p >= 0x20 && *p < 0x7f && *p != '"' && *p != '\\')
            out[k++] = (char)*p;
    out[k] = '\0';
}

static void do_ctcss_get(radioctl_t *c, int i)
{
    const ctcss_config_t *x = &c->cfg->ctcss;
    char links[900], entries[2200], name[40], tok[32];
    size_t l = 0, o = 0;
    links[0] = entries[0] = '\0';
    for (int k = 0; k < engine_n_links(c->eng) && l < sizeof links - 100; k++) {
        const char *dest, *called = "";
        if (!engine_link_id(c->eng, k, tok, sizeof tok, &dest))
            continue;
        engine_link_info(c->eng, k, NULL, &called, NULL, NULL, NULL);
        plain(called, name, sizeof name);
        l += (size_t)snprintf(links + l, sizeof links - l, "%s{\"link\":\"%s\",\"name\":\"%s\"}", l ? "," : "", tok, name);
    }
    for (int t = 1; t < CFG_CTCSS_TONES && o < sizeof entries - 80; t++)
        if (x->tone[t].set)
            o += (size_t)snprintf(entries + o, sizeof entries - o, "%s{\"tone\":\"%s\",\"link\":\"%s\",\"tg\":%u}",
                                  o ? "," : "", sa818_ctcss_str(t), x->tone[t].link, x->tone[t].tg);
    answer(c, i,
        "{\"ok\":true,\"ctcss\":{\"software\":%s,\"map\":%s,\"announce\":%s,\"announce_tone\":\"%s\","
        "\"radio_tone\":\"%s\",\"announce_follow\":%s,\"level_db\":%.1f,\"announce_level_db\":%.1f,\"links\":[%s],\"entries\":[%s]}}",
        x->software ? "true" : "false", x->map ? "true" : "false", x->announce ? "true" : "false",
        x->announce_tone == CTCSS_TONE_RADIO ? "radio" : tone_word_of(x->announce_tone),
        tone_word_of(config_ctcss_tone(c->cfg, RADIO)), x->announce_follow ? "true" : "false",
        (double)x->level_db, (double)x->announce_level_db, links, entries);
}

/* "ctcss-set <map 0|1> <announce 0|1> <radio | a tone's number, 0 = none> [follow]" and then, for each tone that stands for
 * something, " <its number>:<link>:<talkgroup>". All of it or none: one that is wrong, a tone twice or a talkgroup
 * twice, and nothing is set. */
static void do_ctcss_set(radioctl_t *c, int i, const char *args)
{
    ctcss_config_t x = c->cfg->ctcss;
    char word[8], link[CFG_CTCSS_LINK + 16], val[64];
    int map, ann, used = -1, tone;
    unsigned long tg;
    if (sscanf(args, "%1d %1d %7[a-z0-9]%n", &map, &ann, word, &used) != 3 || map < 0 || map > 1 || ann < 0 || ann > 1) {
        refuse(c, i, "Bad request");
        return;
    }
    char *end;
    long at = strtol(word, &end, 10);
    if (!strcmp(word, "radio"))
        x.announce_tone = CTCSS_TONE_RADIO;
    else if (*end == '\0' && at >= 0 && at < CFG_CTCSS_TONES)
        x.announce_tone = (int)at;
    else {
        refuse(c, i, "That is no tone of the list");
        return;
    }
    x.map = map;
    x.announce = ann;
    const char *entries = args + used;
    x.announce_follow = !strncmp(entries, " follow", 7) && (!entries[7] || entries[7] == ' ');
    if (x.announce_follow)
        entries += 7;
    memset(x.tone, 0, sizeof x.tone);
    for (const char *p = entries; *p; p += used) {
        ctcss_entry_t e;
        used = -1;
        if (sscanf(p, " %2d:%31[a-z0-9]:%10lu%n", &tone, link, &tg, &used) != 3 || used < 0 || (p[used] && p[used] != ' ')) {
            refuse(c, i, "Bad request");
            return;
        }
        snprintf(val, sizeof val, "%s %lu", link, tg);
        if (tone < 1 || tone >= CFG_CTCSS_TONES) {
            refuse(c, i, "That is no tone of the list");
            return;
        }
        if (config_ctcss_entry(val, &e) != 0 || e.tg == 0) {
            refuse(c, i, "A tone stands for a talkgroup of a link: that is not one");
            return;
        }
        if (x.tone[tone].set) {
            refuse(c, i, "A tone stands for one talkgroup: that tone is there twice");
            return;
        }
        if (config_ctcss_for(&x, e.link, e.tg)) {
            refuse(c, i, "A talkgroup has one tone: that talkgroup is there twice");
            return;
        }
        x.tone[tone] = e;
    }
    bool changed = memcmp(&x, &c->cfg->ctcss, sizeof x) != 0;
    c->cfg->ctcss = x;                      /* the engine looks at it on its next turn (engine_tick) */
    if (changed)
        log_info("radioctl: ctcss: the map is %s, announcements are %s", x.map ? "on" : "off", x.announce ? "on" : "off");
    answer(c, i, "{\"ok\":true,\"changed\":%s}", changed ? "true" : "false");
}

/* ---- smeter ----
 * What the S-meter is read for: the dummy load (its two ends are in the configuration, and stay there) or an external
 * antenna. It says how the dashboard shows a number and no more: the radio is not touched and not in use for it, so it
 * waits for nothing. control.c sends everybody who looks the new state. */

static void do_smeter(radioctl_t *c, int i, bool dummy)
{
    radio_config_t *r = &c->cfg->radios[RADIO];
    bool changed = r->smeter_notenna2 != dummy;
    r->smeter_notenna2 = dummy;
    answer(c, i, "{\"ok\":true,\"changed\":%s,\"key\":\"smeter_notenna2\",\"value\":\"%s\"}", changed ? "true" : "false", dummy ? "true" : "false");
}

/* ---- listen ----
 * The setup controller says that somebody who is signed in wants to listen: the control port takes this number once. */

static void do_listen(radioctl_t *c, int i, const char *id)
{
    if (!control_ticket(c->ctl, id))
        refuse(c, i, "There is nothing to listen to: the control port of this unit is switched off");
    else
        answer(c, i, "{\"ok\":true}");
}

static void do_remote(radioctl_t *c, int i, const char *id)
{
    if (!control_remote_ticket(c->ctl, id))
        refuse(c, i, "There is no way in for a remote operator: the control port of this unit is switched off");
    else
        answer(c, i, "{\"ok\":true}");
}

void radioctl_set_control(radioctl_t *c, control_t *ctl) { if (c) c->ctl = ctl; }

/* ---- channel ---- */

/* Is this channel one for the band that goes with it? Says why not. */
static bool channel_ok(radioctl_t *c, int i, uint32_t rx, uint32_t tx, radio_band_t set)
{
    const radio_config_t *r = &c->cfg->radios[RADIO];
    const radio_band_t now = config_radio_band(r, NULL);
    radio_config_t then = *r;
    band_source_t from;
    uint32_t lo, hi;
    then.band = set;
    then.freq_rx_hz = rx;
    radio_band_t b = config_radio_band(&then, &from);
    bool over = from == BAND_BY_CHANNEL && b != now;    /* Auto does not go to the other band with a frequency alone */
    if (over) b = now;
    config_band_limits(r, b, &lo, &hi);
    /* a frequency of that band that stays as it is needs no leave: only what is new is looked at */
    if (config_in_band(b, rx) && (rx == r->freq_rx_hz || (rx >= lo && rx <= hi)) &&
        config_in_band(b, tx) && (tx == r->freq_tx_hz || (tx >= lo && tx <= hi)))
        return true;
    const char *name = config_band_name(b);
    if (lo > hi)
        answer(c, i, "{\"ok\":false,\"error\":\"The limits in the configuration (freq_min, freq_max) leave no frequency in %s\"}", name);
    else if (b != now)
        answer(c, i, "{\"ok\":false,\"error\":\"%s needs a receive and a transmit frequency from %.4f to %.4f MHz\"}", name, lo / 1e6, hi / 1e6);
    else
        answer(c, i, "{\"ok\":false,\"error\":\"This radio may be set from %.4f to %.4f MHz%s\"}", lo / 1e6, hi / 1e6,
               over ? ". For VHF, choose that band as well" :
               from != BAND_BY_BOARD || !config_in_band(b == BAND_VHF ? BAND_UHF : BAND_VHF, rx) ? "" :
               b == BAND_VHF ? ". The board says VHF: for UHF, choose that band as well" : ". The board says UHF: for VHF, choose that band as well");
    return false;
}

/* The module is given `want` (radio_try_channel: set, read back, the one it had again when it is not taken). The answer
 * comes with radioctl_on_serial_result(). */
static void retune(radioctl_t *c, int i, radio_channel_t want, radio_band_t set)
{
    const char *why = in_the_way(c, ASK_CHANNEL);
    if (why) {
        refuse(c, i, why);
        return;
    }
    c->want_band = set;
    c->want = want;
    if (radio_try_channel(c->mgr, RADIO, &c->want) != 0) {
        refuse(c, i, "The radio module is busy: try again");
        return;
    }
    c->retuning = true;
    c->retune_since = mono_ms();
    c->waits = i;
    engine_set_retune(c->eng, true);                /* nothing is keyed until the module has said what it has */
    engine_end_over(c->eng);                        /* and what is received is of another channel from here on */
    radio_tx_discard(c->mgr, RADIO);                /* sound of an over that has ended, which the sound card did not
                                                     * take before the PTT line went up: not on the new channel */
}

static void do_channel(radioctl_t *c, int i, uint32_t rx, uint32_t tx, int wide, int tone, radio_band_t set)
{
    radio_config_t *r = &c->cfg->radios[RADIO];
    if (wide < 0 || wide > 1 || tone < 0 || tone >= SA818_CTCSS_COUNT) {
        refuse(c, i, "Bad request");
        return;
    }
    bool moves = rx != r->freq_rx_hz || tx != r->freq_tx_hz, other = moves || wide != r->bandwidth || tone != r->ctcss_tx;
    if (c->lost && !c->retuning)
        other = true;                               /* the same channel once more: the module has to have it again */
    if (!other && set == r->band) {
        answer(c, i, "{\"ok\":true,\"changed\":false}");
        return;
    }
    if ((moves || set != r->band) && !channel_ok(c, i, rx, tx, set))
        return;
    /* the module takes 4 decimals of a MHz, and works in steps of 12.5 kHz halves */
    if ((rx != r->freq_rx_hz && rx % 6250) || (tx != r->freq_tx_hz && tx % 6250)) {
        refuse(c, i, "The frequency has to be a multiple of 6.25 kHz");
        return;
    }
    if (!other && !c->retuning) {                   /* the owner's word alone: the radio has this channel already */
        r->band = set;
        log_info("radioctl: band = %s; the channel stays", BAND_WORD[set]);
        answer(c, i, "{\"ok\":true,\"changed\":true,\"retuned\":false}");
        return;
    }
    retune(c, i, (radio_channel_t){
        .freq_tx_hz = tx, .freq_rx_hz = rx, .bandwidth = (uint8_t)wide, .ctcss_tx = (uint8_t)tone,
        .ctcss_rx = (uint8_t)r->ctcss_rx, .squelch = (uint8_t)r->squelch,       /* not this one's */
    }, set);
}

/* The module's squelch level on the channel it has: given to it as a channel is, by the same way, checked the same. */
static void do_squelch(radioctl_t *c, int i, int level)
{
    radio_config_t *r = &c->cfg->radios[RADIO];
    if (level < 0 || level > 8) {
        refuse(c, i, "The squelch is a whole number from 1 to 8");
        return;
    }
    if (level == r->squelch && !(c->lost && !c->retuning)) {
        answer(c, i, "{\"ok\":true,\"changed\":false,\"squelch\":%d}", r->squelch);
        return;
    }
    retune(c, i, (radio_channel_t){
        .freq_tx_hz = r->freq_tx_hz, .freq_rx_hz = r->freq_rx_hz, .bandwidth = (uint8_t)r->bandwidth,
        .ctcss_tx = (uint8_t)r->ctcss_tx, .ctcss_rx = (uint8_t)r->ctcss_rx, .squelch = (uint8_t)level,
    }, r->band);
}

void radioctl_on_serial_result(radioctl_t *c, const sw_result_t *res)
{
    if (!c || res->type != SW_TRY_CHANNEL || res->radio_idx != RADIO || !c->retuning)
        return;
    int i = c->waits;
    c->retuning = c->unanswered = false;
    if (res->status == -2) {                        /* neither the new channel nor the old one for certain */
        c->lost = true;                             /* so nothing is transmitted (engine_set_retune stays) */
        log_error("radioctl: the module did not take rx=%.4f tx=%.4f, nor certainly the one it had: nothing is "
                  "transmitted until it has a channel again", c->want.freq_rx_hz / 1e6, c->want.freq_tx_hz / 1e6);
        if (i >= 0)
            refuse(c, i, "The radio module does not answer as it should, and nothing is transmitted until it is on a "
                         "channel that is known: set the channel again, or restart the hotspot program");
        return;
    }
    c->lost = false;                                /* -1 too: the module took the one it had again (serial_worker.c) */
    engine_set_retune(c->eng, false);
    if (res->status < 0) {
        log_error("radioctl: the module did not take rx=%.4f tx=%.4f; it has the channel it had", c->want.freq_rx_hz / 1e6,
                  c->want.freq_tx_hz / 1e6);
        if (i >= 0)
            refuse(c, i, "The radio module did not take that; it is on the channel it was on");
        return;
    }
    radio_config_t *r = &c->cfg->radios[RADIO];
    bool bw = r->bandwidth != c->want.bandwidth, sq = r->squelch != c->want.squelch;
    r->squelch = c->want.squelch;
    r->freq_rx_hz = c->want.freq_rx_hz;
    r->freq_tx_hz = c->want.freq_tx_hz;
    r->freq_tx_explicit = r->freq_rx_explicit = true;
    r->band = c->want_band;
    r->bandwidth = c->want.bandwidth;
    r->ctcss_tx = c->want.ctcss_tx;
    bool level = true, changed;
    if (bw && c->codec == CODEC_WM8960 && c->cfg->audio.headphone_pct < 0)      /* as at a start (main.c) */
        level = levels_set(c->card, c->codec, LEVEL_OUTPUT, c->cfg, levels_wm_auto(r->bandwidth), &changed) == 0;
    log_info("radioctl: channel rx=%.4f tx=%.4f %s tone=%s band=%s squelch=%d%s", r->freq_rx_hz / 1e6, r->freq_tx_hz / 1e6,
             r->bandwidth ? "wide" : "narrow", sa818_ctcss_str(r->ctcss_tx), BAND_WORD[r->band], r->squelch,
             res->status ? " (not read back)" : sq ? " (the squelch level)" : "");
    if (i >= 0)
        answer(c, i, "{\"ok\":true,\"changed\":true,\"read_back\":%s,\"output_followed\":%s,\"squelch\":%d}",
               res->status == 0 ? "true" : "false", level ? "true" : "false", r->squelch);
}

/* ---- level ---- */

/* The input gain is this now, also for a start. false: for that it could not be written down. */
static bool input_is(radioctl_t *c, int value)
{
    if (c->codec == CODEC_TI3204) {
        c->cfg->audio.ti_input = value;
        return true;
    }
    c->cfg->audio.capture_pct = value;
    return engine_set_capture_pct(c->eng, value);   /* #09# keeps its own, and that one counts at a start */
}

static void do_level(radioctl_t *c, int i, level_which_t w, int value)
{
    bool changed = false;
    if (c->codec == CODEC_UNKNOWN) {
        refuse(c, i, "This sound card is none whose levels are known here");
        return;
    }
    const char *why = in_the_way(c, w == LEVEL_INPUT ? ASK_INPUT : ASK_OUTPUT);
    if (why) {
        refuse(c, i, why);
        return;
    }
    switch (levels_set(c->card, c->codec, w, c->cfg, value, &changed)) {
    case 0:  break;
    case -1: refuse(c, i, "That level is outside what may be set"); return;
    case -2: refuse(c, i, "The codec did not take that level; it has the one it had"); return;
    default: refuse(c, i, "The codec did not take that level, nor the old one: restart the hotspot program"); return;
    }
    engine_radio_set(c->eng);
    level_t l;
    if (levels_get(c->card, c->codec, w, c->cfg, &l) != 0) {
        refuse(c, i, "The codec does not answer");
        return;
    }
    if (w == LEVEL_INPUT)
        input_is(c, value);
    else if (c->codec == CODEC_TI3204)
        c->cfg->audio.ti_lo_gain = value;
    else
        c->cfg->audio.headphone_pct = value;
    answer(c, i, "{\"ok\":true,\"changed\":%s,\"key\":\"%s\",\"value\":%d}", changed ? "true" : "false", l.key, value);
}

/* ---- levels: both at once, or neither ----
 * The radio defaults of the Radio page (image/setup/smartspot_setup/radio.py): the input gain and the output level
 * together, in the codec's own unit, on the codec the page was told of. Not while either of the two alone would be
 * refused (radioctl.h: the rows of both); both are looked at before anything is written, and when one is not taken,
 * both are what they were (levels_set_both). The answer says what the codec reads back; when it cannot be read back
 * once more, the answer leaves that out, and the controller takes them back. */
static void do_levels(radioctl_t *c, int i, int in, int out, const char *codec)
{
    bool changed = false;
    if (c->codec == CODEC_UNKNOWN) {
        refuse(c, i, "This sound card is none whose levels are known here");
        return;
    }
    if (strcmp(codec, levels_codec_name(c->codec)) != 0) {
        refuse(c, i, "The codec of this unit is another one");
        return;
    }
    const char *why = in_the_way(c, ASK_INPUT);
    if (!why)
        why = in_the_way(c, ASK_OUTPUT);
    if (why) {
        refuse(c, i, why);
        return;
    }
    switch (levels_set_both(c->card, c->codec, c->cfg, in, out, &changed)) {
    case 0:  break;
    case -1: refuse(c, i, "That level is outside what may be set"); return;
    case -2: refuse(c, i, "The codec did not take one of the two levels; both are what they were"); return;
    default: refuse(c, i, "The codec did not take one of the two levels, nor what it had: restart the hotspot program"); return;
    }
    engine_radio_set(c->eng);
    input_is(c, in);
    if (c->codec == CODEC_TI3204) {
        c->cfg->audio.ti_lo_gain = out;
        c->cfg->audio.ti_output  = TI_OUTPUT_STEP;      /* the converter's, which goes with them: levels_set_both() */
    } else {
        c->cfg->audio.headphone_pct = out;
    }
    level_t li, lo;
    if (levels_get(c->card, c->codec, LEVEL_INPUT, c->cfg, &li) != 0 || levels_get(c->card, c->codec, LEVEL_OUTPUT, c->cfg, &lo) != 0) {
        answer(c, i, "{\"ok\":true,\"changed\":%s}", changed ? "true" : "false");
        return;
    }
    answer(c, i, "{\"ok\":true,\"changed\":%s,\"input\":{\"key\":\"%s\",\"value\":%d},\"output\":{\"key\":\"%s\",\"value\":%d}}",
           changed ? "true" : "false", li.key, li.value, lo.key, lo.value);
}

/* ---- test ---- */

/* What is behind the number of a test: which tone, and how long that may be at most. Nothing is how a setup service from
 * before there were two of them asks: for the one there was, as short as it was. */
static bool tone_word(const char *s, tone_t *tone, int *max_ms)
{
    *tone   = !strcmp(s, " two") ? TONE_TWO : TONE_ONE;
    *max_ms = *s ? ENGINE_TEST_MS : ENGINE_TEST_OLD_MS;
    return !*s || !strcmp(s, " one") || !strcmp(s, " two");
}

static void do_test(radioctl_t *c, int i, const char *id, tone_t tone, int max_ms)
{
    uint64_t now = mono_ms();
    struct pollfd who = { .fd = c->cl[i].fd };
    if (poll(&who, 1, 0) > 0 && (who.revents & (POLLHUP | POLLERR))) {
        log_info("radioctl: output test: who asked for it has gone meanwhile: nothing is transmitted");
        drop(c, i);
        return;
    }
    const char *why = in_the_way(c, ASK_TEST);
    if (why) {
        refuse(c, i, why);
        return;
    }
    switch (engine_test_start(c->eng, tone, max_ms, now)) {
    case TEST_OK:
        snprintf(c->test_id, sizeof c->test_id, "%s", id);
        answer(c, i, "{\"ok\":true,\"mode\":\"%s\",\"left_ms\":%d}", TONE_WORD[tone], engine_test_left_ms(c->eng, now));
        return;
    case TEST_OFF:
        refuse(c, i, "The output test is switched off on this unit ([audio] output_test)");
        return;
    case TEST_BUSY: refuse(c, i, busy(c)); return;
    case TEST_REST: refuse(c, i, "Wait a few seconds between two tests"); return;
    case TEST_FAILED: break;
    }
    refuse(c, i, "The test could not be started");
}

/* ---- calibration ---- */

static void cal_phase(radioctl_t *c, int phase, uint64_t now)
{
    c->cal = phase;
    c->cal_since = now;
}

/* The note of the gain to go back to: "<codec> <its steps>". */
static void note_path(const config_t *cfg, char *out, size_t cap) { util_state_path(cfg->reflector[0].state_dir, "cal_input", out, cap); }

static bool note_write(const config_t *cfg, codec_t codec, long raw)
{
    char path[300], tmp[310], dir[300], text[64];
    note_path(cfg, path, sizeof path);
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    int n = snprintf(text, sizeof text, "%s %ld\n", levels_codec_name(codec), raw);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
    bool ok = fd >= 0 && write(fd, text, (size_t)n) == n && fsync(fd) == 0;
    if (fd >= 0 && close(fd) != 0) ok = false;
    ok = ok && rename(tmp, path) == 0;
    if (ok) {                                   /* it is there before the gain changes, also after a power cut */
        snprintf(dir, sizeof dir, "%s", path);
        *strrchr(dir, '/') = '\0';
        fd = open(dir[0] ? dir : "/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        ok = fd >= 0 && fsync(fd) == 0;
        if (fd >= 0) close(fd);
        if (!ok) unlink(path);
    }
    if (!ok)
        log_warn("radioctl: the note %s could not be written: %s", path, strerror(errno));
    return ok;
}

static void note_gone(const config_t *cfg)
{
    char path[300];
    note_path(cfg, path, sizeof path);
    if (unlink(path) != 0 && errno != ENOENT)
        log_warn("radioctl: the note %s cannot be removed: %s", path, strerror(errno));
}

static bool note_there(const config_t *cfg)
{
    char path[300];
    note_path(cfg, path, sizeof path);
    return access(path, F_OK) == 0;
}

/* What the codec should have, when a note says that it may have something else: what is configured counts. */
static bool gain_wanted(const config_t *cfg, codec_t codec, long *raw)
{
    char path[300], name[32];
    long v, least, most;
    double step;
    if (!levels_input_range(codec, &least, &most, &step))
        return false;
    int set = codec == CODEC_TI3204 ? cfg->audio.ti_input : cfg->audio.capture_pct;
    if (set >= 0 && set <= (codec == CODEC_TI3204 ? most : 100)) {
        *raw = levels_input_steps(codec, set);
        return true;
    }
    note_path(cfg, path, sizeof path);
    FILE *f = fopen(path, "r");
    bool ok = f && fscanf(f, "%31s %ld", name, &v) == 2 && !strcmp(name, levels_codec_name(codec)) && v >= 0 && v <= 255;
    if (f) fclose(f);
    if (ok) *raw = v;
    return ok;
}

bool radioctl_recover(const config_t *cfg, const char *card, codec_t codec)
{
    long raw;
    if (codec == CODEC_UNKNOWN || !note_there(cfg))
        return true;
    if (!gain_wanted(cfg, codec, &raw)) {
        log_warn("radioctl: a note of a calibration that is not of this codec, or cannot be read: dropped");
        note_gone(cfg);
        return true;
    }
    if (!levels_input_put(card, codec, raw)) {
        log_error("radioctl: the program ended in a calibration, and the codec does not take its input gain back");
        return false;
    }
    log_warn("radioctl: the program ended in a calibration: the codec has its input gain again (%ld)", raw);
    note_gone(cfg);
    return true;
}

/* Until when what comes in is from before a change of the gain: what the sound card had recorded, and a moment more. */
static void cal_settling(radioctl_t *c)
{
    audio_cal_t a;
    int period = c->cfg->audio.period_frames * 1000 / c->cfg->audio.sample_rate;
    radio_cal_look(c->mgr, RADIO, &a);
    c->cal_settled = a.beats + (unsigned)(c->cfg->audio.buffer_periods + 1 + CAL_SETTLE_MS / (period > 0 ? period : 1));
    c->cal_deaf = true;
}

static bool cal_gain(radioctl_t *c, long raw)
{
    c->cal_held = true;
    c->cal_gain = raw;
    bool ok = levels_input_put(c->card, c->codec, raw);
    cal_settling(c);
    return ok;
}

/* The codec has the gain again that it had. false: it has not, as far as can be told. */
static bool cal_back(radioctl_t *c)
{
    if (!c->cal_held)
        return true;
    if (!levels_input_put(c->card, c->codec, c->cal_orig))
        return false;
    c->cal_held = c->cfg->audio.gain_lost = false;
    cal_settling(c);
    return true;
}

static void cal_stuck(radioctl_t *c)
{
    c->cal_good = false;
    snprintf(c->cal_why, sizeof c->cal_why, "%s", STUCK);
    cal_phase(c, CAL_STUCK, mono_ms());
    log_error("radioctl: %s", STUCK);
}

/* The engine is its own again. */
static void cal_leave(radioctl_t *c)
{
    if (!c->cal)
        return;
    radio_cal_stop(c->mgr, RADIO);
    engine_set_cal(c->eng, false);
    c->cal = CAL_OFF;
}

/* The end of it, for whatever reason: the codec gets back the gain it had, unless the new one was written down; when
 * that is certain, and what was recorded before is through, the engine is its own again (cal_tick). why: for who
 * started it, "" when the gain is as it should be. */
static void cal_end(radioctl_t *c, const char *why)
{
    if (!c->cal || c->cal >= CAL_LEAVE)
        return;
    if (c->cal == CAL_SET && !why[0])
        c->cal_held = false;
    snprintf(c->cal_why, sizeof c->cal_why, "%s", why);
    c->cal_good = !why[0];
    log_info("radioctl: calibration over: %s", why[0] ? c->cal_why : "done");
    if (!cal_back(c)) {
        cal_stuck(c);
        return;
    }
    note_gone(c->cfg);
    cal_phase(c, CAL_LEAVE, mono_ms());
}

static void do_cal_start(radioctl_t *c, int i, const char *id)
{
    const char *why = levels_cal_refused(c->card, c->codec);
    audio_cal_t a;
    long least, most;
    double step;
    const char *now_not = in_the_way(c, ASK_CAL);
    if (now_not)
        why = now_not;
    else if (!why && (levels_get(c->card, c->codec, LEVEL_INPUT, c->cfg, &c->cal_was) != 0 ||
                      levels_input_raw(c->card, c->codec, &c->cal_orig) != 0 ||
                      !levels_input_range(c->codec, &least, &most, &step)))
        why = "The codec does not answer";
    if (why) {
        refuse(c, i, why);
        return;
    }
    if (!note_write(c->cfg, c->codec, c->cal_orig)) {
        refuse(c, i, "The input gain there is could not be noted down, and without that it is not changed");
        return;
    }
    if (!radio_cal_start(c->mgr, RADIO, CAL_WAIT_MS + CAL_MEASURE_MS + 1000)) {
        note_gone(c->cfg);
        refuse(c, i, "The calibration could not be started");
        return;
    }
    uint64_t now = mono_ms();
    radio_cal_look(c->mgr, RADIO, &a);
    engine_set_cal(c->eng, true);               /* from here on nothing goes out, nor in: only now the gain */
    engine_end_over(c->eng);                    /* an over that is on is the first one measured, and nobody else's */
    snprintf(c->cal_id, sizeof c->cal_id, "%s", id);
    c->cal_why[0] = '\0';
    c->cal_good = c->cal_heard = false;
    c->cal_downs = 0;
    c->cal_beats = a.beats;
    c->cal_beat_ms = c->cal_begun = now;
    c->cal_lease = now + CAL_LEASE_MS;
    cal_phase(c, CAL_WAIT, now);
    if (!cal_gain(c, most)) {
        cal_end(c, "The codec did not take the highest input gain");
        refuse(c, i, c->cal_why);
        return;
    }
    log_info("radioctl: calibration: waiting for a voice, input gain %ld instead of %ld", most, c->cal_orig);
    answer(c, i, "{\"ok\":true,\"phase\":\"wait\",\"left_ms\":%d,\"measure_ms\":%d}", CAL_WAIT_MS, CAL_MEASURE_MS);
}

/* When the waiting is over: there has to be time left for a whole measurement. */
static uint64_t wait_end(const radioctl_t *c)
{
    uint64_t own = c->cal_since + CAL_WAIT_MS, all = c->cal_begun + CAL_TOTAL_MS - CAL_MEASURE_MS;
    return own < all ? own : all;
}

/* Too loud for the gain it listens with: that goes down, and all begins again. */
static void cal_down(radioctl_t *c, bool clipped, uint64_t now)
{
    long least, most;
    double step;
    if (!levels_input_range(c->codec, &least, &most, &step))
        return;
    if (c->cal_gain <= least) {
        if (clipped)
            cal_end(c, "It is too loud, and clipped even at the lowest input gain");
        return;
    }
    if (now + CAL_MEASURE_MS >= c->cal_begun + CAL_TOTAL_MS) {
        if (clipped) cal_end(c, "It became too loud again and again: speak evenly, then calibrate again");
        return;
    }
    long to = c->cal_gain - (long)ceil(CAL_DOWN_DB / step);
    if (!cal_gain(c, to < least ? least : to)) {
        cal_end(c, "The codec did not take a lower input gain");
        return;
    }
    c->cal_downs++;
    if (c->cal == CAL_MEASURE)
        cal_phase(c, CAL_WAIT, now);
    log_info("radioctl: calibration: too loud: input gain %ld", c->cal_gain);
}

/* The time is up, or nobody spoke: what came of it. The level is one at the gain it was measured with; what is to be
 * set, and whether that is another one at all, is told from the gain there was before. */
static void cal_judge(radioctl_t *c, uint64_t now)
{
    cal_result_t *r = &c->cal_res;
    char why[200] = "";
    double db, beyond, step;
    long is, least, most;
    if (!radio_cal_judge(c->mgr, RADIO, r)) {
        cal_end(c, "The sound card gives nothing");
        return;
    }
    log_info("radioctl: calibration: at input gain %ld: %d ms of voice, loud %.1f top %.1f speech %.1f noise %.1f dBFS, %d blocks clipped -> %d, %+.1f dB",
             c->cal_gain, r->voice_ms, r->loud_db, r->top_db, r->speech_db, r->noise_db, r->clipped, r->verdict, r->change_db);
    if (c->cal_heard && (r->verdict == CAL_NO_CARRIER || r->verdict == CAL_NO_VOICE))
        r->verdict = CAL_LITTLE;                    /* there was one, before the gain went down */
    switch (r->verdict) {
    case CAL_OK: break;
    case CAL_NO_CARRIER: cal_end(c, "Nothing was received: the squelch did not open"); return;
    case CAL_NO_VOICE:   cal_end(c, "Something was received, but no voice was heard in it"); return;
    case CAL_LITTLE:     cal_end(c, "Too little speech was heard: keep talking until the 20 seconds are over"); return;
    case CAL_CLIPPED:    cal_end(c, "It was too loud and clipped, so its level cannot be told: speak evenly, then calibrate again"); return;
    case CAL_NOISY:      cal_end(c, "There was too much noise behind the speech: try it with a stronger signal"); return;
    }
    if (levels_input_raw(c->card, c->codec, &is) != 0 || is != c->cal_gain) {
        cal_end(c, "The input gain was changed meanwhile");
        return;
    }
    db = r->change_db;
    if (!levels_input_by(c->card, c->codec, c->cfg, &db, &c->cal_to, &beyond) ||
        !levels_input_range(c->codec, &least, &most, &step)) {
        cal_end(c, "The codec does not answer");
        return;
    }
    c->cal_from = c->cal_was.value;
    if (beyond > CAL_BEYOND_DB || beyond < -CAL_BEYOND_DB) {
        snprintf(why, sizeof why, "The speech is too %s for the input gain of this codec to make up for it", beyond > 0 ? "weak" : "loud");
        cal_end(c, why);
        return;
    }
    double all = (double)(c->cal_gain - c->cal_orig) * step + r->change_db;
    if ((all > -CAL_SAME_DB && all < CAL_SAME_DB) || levels_input_steps(c->codec, c->cal_to) == c->cal_orig) {
        c->cal_to = c->cal_from;                        /* nothing to set, nor to write down */
        cal_end(c, "");
        return;
    }
    if (!cal_back(c)) {
        cal_stuck(c);
        return;
    }
    cal_phase(c, CAL_READY, now);
}

static void do_cal_keep(radioctl_t *c, int i)
{
    uint64_t now = mono_ms();
    audio_cal_t a;
    bool over = !c->cal || c->cal >= CAL_LEAVE;
    if (over && !c->cal_good) {
        answer(c, i, "{\"ok\":true,\"phase\":\"over\",\"why\":\"%s\",\"stuck\":%s}", c->cal_why, c->cal == CAL_STUCK ? "true" : "false");
        return;
    }
    if (!over)
        c->cal_lease = now + CAL_LEASE_MS;
    if (c->cal == CAL_WAIT || c->cal == CAL_MEASURE) {
        uint64_t end = c->cal == CAL_WAIT ? wait_end(c) : c->cal_since + CAL_MEASURE_MS;
        bool on = radio_cal_look(c->mgr, RADIO, &a) && !c->cal_deaf;
        answer(c, i, "{\"ok\":true,\"phase\":\"%s\",\"left_ms\":%d,\"voice_ms\":%d,\"need_ms\":%d,\"downs\":%d,\"gain\":%ld}", CAL_PHASE[c->cal],
               end > now ? (int)(end - now) : 0, on ? a.voice_ms : 0, CAL_NEED_MS, c->cal_downs, c->cal_gain);
        return;
    }
    answer(c, i, "{\"ok\":true,\"phase\":\"%s\",\"why\":\"\",\"from\":%d,\"to\":%d,\"loud_db\":%.1f}", CAL_PHASE[c->cal],
           c->cal_from, c->cal_to, c->cal_res.loud_db);
}

static void do_cal_apply(radioctl_t *c, int i)
{
    bool changed;
    level_t l;
    const char *why = c->cal == CAL_READY ? levels_cal_refused(c->card, c->codec) : "There is nothing to be set";
    long is;
    if (!why && (levels_get(c->card, c->codec, LEVEL_INPUT, c->cfg, &l) != 0 ||
                 levels_input_raw(c->card, c->codec, &is) != 0 || is != c->cal_orig))
        why = "The input gain was changed meanwhile";
    if (!why) {
        c->cal_held = true;
        switch (levels_set(c->card, c->codec, LEVEL_INPUT, c->cfg, c->cal_to, &changed)) {
        case 0:  break;
        default: why = "The codec did not take that level; it has the one it had"; break;
        }
        cal_settling(c);
    }
    if (why) {
        if (c->cal == CAL_READY) {
            cal_end(c, why);
            why = c->cal_why;
        }
        refuse(c, i, why);
        return;
    }
    cal_phase(c, CAL_SET, mono_ms());
    answer(c, i, "{\"ok\":true,\"key\":\"%s\",\"value\":%d}", l.key, c->cal_to);
}

static void do_cal_done(radioctl_t *c, int i)
{
    if (c->cal != CAL_SET) {
        refuse(c, i, "It took too long: the input gain is what it was");
        return;
    }
    if (!input_is(c, c->cal_to)) {
        input_is(c, c->cal_from);
        cal_end(c, "The input gain could not be written down; it is what it was");
        refuse(c, i, c->cal_why);
        return;
    }
    cal_end(c, "");
    answer(c, i, "{\"ok\":true}");
}

static void cal_tick(radioctl_t *c, uint64_t now)
{
    audio_cal_t a;
    if (!c->cal)
        return;
    bool on = radio_cal_look(c->mgr, RADIO, &a);
    bool settled = (int)(a.beats - c->cal_settled) >= 0;
    if (a.beats != c->cal_beats) {
        c->cal_beats = a.beats;
        c->cal_beat_ms = now;
    }
    if (c->cal == CAL_STUCK) {
        if (now - c->cal_since < CAL_AGAIN_MS)
            return;
        c->cal_since = now;
        if (!cal_back(c))
            return;
        log_info("radioctl: the codec has its input gain again");
        note_gone(c->cfg);
        cal_phase(c, CAL_LEAVE, now);
        return;
    }
    if (c->cal == CAL_LEAVE) {                          /* a card that stands still has nothing to wait for */
        if (settled || now - c->cal_since >= CAL_STILL_MS)
            cal_leave(c);
        return;
    }
    if (now >= c->cal_lease) {
        cal_end(c, "Nobody asked about it any more");
        return;
    }
    if (c->cal >= CAL_READY) {
        if (now - c->cal_since >= CAL_SET_MS)
            cal_end(c, "The input gain was not written down; it is what it was");
        return;
    }
    if (now - c->cal_beat_ms >= CAL_STILL_MS) {
        cal_end(c, "The sound card gives nothing");
        return;
    }
    if (c->cal_deaf) {
        if (settled) {
            c->cal_deaf = false;
            radio_cal_again(c->mgr, RADIO);             /* of what was heard until now nothing counts */
        }
        return;
    }
    if (!on)
        return;
    bool clipped = a.clipped > CAL_CLICKS, early = c->cal == CAL_WAIT || now - c->cal_since < CAL_HEAD_MS;
    if (clipped || (early && a.hot > CAL_CLICKS)) {
        cal_down(c, clipped, now);
        if (c->cal_deaf || c->cal >= CAL_READY)
            return;
    }
    if (c->cal == CAL_WAIT && a.voice_ms >= CAL_VOICE_MS && a.carrier_ms >= CAL_LOOK_MS) {
        c->cal_heard = true;
        cal_phase(c, CAL_MEASURE, now);
    } else if ((c->cal == CAL_WAIT && now >= wait_end(c)) ||
               (c->cal == CAL_MEASURE && now - c->cal_since >= CAL_MEASURE_MS))
        cal_judge(c, now);
}

/* cal-*: only with the number it was started with. */
static void do_cal(radioctl_t *c, int i, const char *what, const char *id)
{
    if (!strcmp(what, "start") && strlen(id) >= 16)
        do_cal_start(c, i, id);
    else if (!strcmp(what, "start"))
        refuse(c, i, "Bad request");
    else if (strcmp(id, c->cal_id) != 0)
        answer(c, i, "{\"ok\":false,\"error\":\"There is no such calibration (any more)\"}");
    else if (!strcmp(what, "keep"))
        do_cal_keep(c, i);
    else if (!strcmp(what, "apply"))
        do_cal_apply(c, i);
    else if (!strcmp(what, "done"))
        do_cal_done(c, i);
    else if (!strcmp(what, "stop")) {
        cal_end(c, "Cancelled");
        answer(c, i, "{\"ok\":true}");
    } else
        refuse(c, i, "Bad request");
}

/* What is behind the tone of a channel: a word about the band, or nothing, and it stays as it is. */
static bool band_word(const radioctl_t *c, const char *s, radio_band_t *b)
{
    *b = c->cfg->radios[RADIO].band;
    for (int k = BAND_AUTO; *s && k <= BAND_UHF; k++)
        if (*s == ' ' && !strcmp(s + 1, BAND_WORD[k])) { *b = (radio_band_t)k; return true; }
    return !*s;
}

static void handle(radioctl_t *c, int i, const char *line)
{
    unsigned rx, tx;
    radio_band_t band;
    int wide, tone, value, max_ms, end = -1;
    tone_t tone_is;
    char word[8], id[33], in[4], out[4], codec[16], again[LINE_MAX_];
    if (!strcmp(line, "get")) {
        do_get(c, i);
    } else if (!strcmp(line, "smeter dummy") || !strcmp(line, "smeter external")) {
        do_smeter(c, i, line[7] == 'd');
    } else if (sscanf(line, "channel %9u %9u %1d %2d%n", &rx, &tx, &wide, &tone, &end) == 4 && band_word(c, line + end, &band)) {
        do_channel(c, i, rx, tx, wide, tone, band);
    } else if (strlen(line) == 9 && !strncmp(line, "squelch ", 8) && line[8] >= '0' && line[8] <= '8') {
        do_squelch(c, i, line[8] - '0');
    } else if (end = -1, sscanf(line, "level %7[a-z] %3d%n", word, &value, &end) == 2 && end == (int)strlen(line) &&
               (!strcmp(word, "input") || !strcmp(word, "output"))) {
        do_level(c, i, word[0] == 'i' ? LEVEL_INPUT : LEVEL_OUTPUT, value);
    } else if (end = -1, sscanf(line, "levels %3[0-9] %3[0-9] %15[a-z0-9]%n", in, out, codec, &end) == 3 && end == (int)strlen(line) &&
               snprintf(again, sizeof again, "levels %d %d %s", atoi(in), atoi(out), codec) > 0 && !strcmp(again, line)) {
        do_levels(c, i, atoi(in), atoi(out), codec);    /* written as the controller writes it, and in no other way */
    } else if (end = -1, sscanf(line, "test-start %32[0-9a-f]%n", id, &end) == 1 && end > 0 && strlen(id) >= 16 && tone_word(line + end, &tone_is, &max_ms)) {
        do_test(c, i, id, tone_is, max_ms);
    } else if (end = -1, sscanf(line, "test-keep %32[0-9a-f]%n", id, &end) == 1 && end == (int)strlen(line)) {
        uint64_t now = mono_ms();
        if (strcmp(id, c->test_id) != 0 || !engine_test_keep(c->eng, now))
            answer(c, i, "{\"ok\":true,\"left_ms\":0,\"ended\":\"%s\"}", engine_test_why(c->eng));
        else
            answer(c, i, "{\"ok\":true,\"mode\":\"%s\",\"left_ms\":%d}", TONE_WORD[engine_test_tone(c->eng)], engine_test_left_ms(c->eng, now));
    } else if (end = -1, sscanf(line, "cal-%7[a-z] %32[0-9a-f]%n", word, id, &end) == 2 && end == (int)strlen(line)) {
        do_cal(c, i, word, id);
    } else if (end = -1, sscanf(line, "listen %32[0-9a-f]%n", id, &end) == 1 && end == (int)strlen(line) && strlen(id) == 32) {
        do_listen(c, i, id);
    } else if (end = -1, sscanf(line, "remote %32[0-9a-f]%n", id, &end) == 1 && end == (int)strlen(line) && strlen(id) == 32) {
        do_remote(c, i, id);
    } else if (!strcmp(line, "ctcss")) {
        do_ctcss_get(c, i);
    } else if (!strncmp(line, "ctcss-set ", 10)) {
        do_ctcss_set(c, i, line + 10);
    } else if (!strcmp(line, "parrot on") || !strcmp(line, "parrot off")) {
        do_parrot(c, i, line[8] == 'n');
    } else if (!strcmp(line, "test-stop")) {
        engine_test_stop(c->eng, "stopped");
        answer(c, i, "{\"ok\":true,\"left_ms\":0}");
    } else {
        refuse(c, i, "Bad request");
    }
}

static void on_accept(radioctl_t *c)
{
    for (;;) {
        int fd = accept4(c->lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0)
            return;
        struct ucred u;
        socklen_t n = sizeof u;
        if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &u, &n) != 0 || (u.uid != 0 && u.uid != getuid())) {
            log_warn("radioctl: somebody who may not was turned away");
            close(fd);
            continue;
        }
        int i = 0;
        while (i < RADIOCTL_MAX_CLIENTS && c->cl[i].fd >= 0) i++;
        if (i == RADIOCTL_MAX_CLIENTS) {
            close(fd);
            continue;
        }
        c->cl[i] = (client_t){ .fd = fd, .since = mono_ms() };
    }
}

void radioctl_on_ready(radioctl_t *c, int fd)
{
    if (fd == c->lfd) {
        on_accept(c);
        return;
    }
    for (int i = 0; i < RADIOCTL_MAX_CLIENTS; i++) {
        client_t *cl = &c->cl[i];
        if (cl->fd != fd || c->waits == i)
            continue;
        ssize_t n = recv(fd, cl->buf + cl->len, sizeof cl->buf - 1 - cl->len, 0);
        if (n < 0 && (errno == EAGAIN || errno == EINTR))
            return;
        if (n <= 0) {
            drop(c, i);
            return;
        }
        cl->len += (size_t)n;
        cl->buf[cl->len] = '\0';
        char *nl = strchr(cl->buf, '\n');
        if (nl && nl[1] == '\0' && strlen(cl->buf) == cl->len) {
            *nl = '\0';
            handle(c, i, cl->buf);
        } else if (nl || cl->len == sizeof cl->buf - 1) {
            refuse(c, i, "Bad request");
        }
        return;
    }
}

void radioctl_tick(radioctl_t *c, uint64_t now_ms)
{
    for (int i = 0; i < RADIOCTL_MAX_CLIENTS; i++)
        if (c->cl[i].fd >= 0 && c->waits != i && now_ms - c->cl[i].since > CLIENT_MS)
            drop(c, i);
    cal_tick(c, now_ms);
    if (c->retuning && now_ms - c->retune_since > RETUNE_MS) {  /* keep the channel closed, say so once */
        c->retune_since = now_ms;
        c->unanswered = true;
        log_error("radioctl: the radio module has not answered; nothing is sent until it does");
        if (c->waits >= 0)
            refuse(c, c->waits, NO_ANSWER);
    }
}
