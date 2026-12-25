/* standby.c — see standby.h. The two small files are read and written as apply.c does with its own. */
#include "standby.h"
#include "log.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define LOOK_MS 100     /* how often the request is looked at */

struct standby {
    char     request[300], answer[300];
    char     word[STANDBY_WORD];        /* the last one that was judged                             */
    uint64_t until;                     /* the channel is closed until then; 0: it is open          */
    char     asked[STANDBY_WORD];       /* the one to be judged in this turn, "" when there is none */
    uint64_t asked_until;
    uint64_t looked;
    bool     mute;                      /* the answer could not be written, and that was said       */
};

/* "WORD UNTIL\n", a plain file with that and nothing else in it. Never waits for anybody. */
static bool read_request(const char *path, char word[STANDBY_WORD], uint64_t *until)
{
    char b[STANDBY_WORD + 24];
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat st;
    ssize_t n = -1;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode))
        n = read(fd, b, sizeof b - 1);
    close(fd);
    if (n <= 0) return false;
    b[n] = '\0';
    size_t w = strspn(b, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-");
    if (w < 8 || w >= STANDBY_WORD || b[w] != ' ') return false;
    const char *t = b + w + 1;
    size_t d = strspn(t, "0123456789");
    if (d < 1 || t[d] != '\n' || w + 1 + d + 1 != (size_t)n) return false;
    memcpy(word, b, w);
    word[w] = '\0';
    *until = strtoull(t, NULL, 10);     /* one that does not fit is the longest there is: too long (counts) */
    return true;
}

static bool counts(uint64_t until, uint64_t now) { return until > now && until - now <= STANDBY_MAX_MS; }

static bool say(standby_t *s, const char *state, const char *why)
{
    char t[STANDBY_WORD + 160], tmp[sizeof s->answer + 4];
    int n = snprintf(t, sizeof t, "pid=%ld\nword=%s\nstate=%s\nwhy=%s\n", (long)getpid(), s->word, state, why);
    if (n <= 0 || n >= (int)sizeof t) return false;
    snprintf(tmp, sizeof tmp, "%s.new", s->answer);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    bool ok = fd >= 0 && write(fd, t, (size_t)n) == n;
    if (fd >= 0 && close(fd) != 0) ok = false;
    if (!ok || rename(tmp, s->answer) != 0) {
        if (!s->mute) log_warn("standby: cannot write %s: %s", s->answer, strerror(errno));
        s->mute = true;
        if (fd >= 0) unlink(tmp);
        return false;
    }
    s->mute = false;
    return true;
}

static void hold(standby_t *s, uint64_t until)
{
    if (!s->until) log_info("standby: the unit is about to go down: the channel is closed");
    s->until = until;
}

static void release(standby_t *s, const char *why)
{
    s->until = 0;
    log_info("standby: the channel is open again (%s)", why);
    say(s, "open", "");
}

standby_t *standby_new(const char *request, const char *run_dir, uint64_t now)
{
    if (!request || !run_dir || run_dir[0] != '/' || strchr(run_dir, ':')) return NULL;
    standby_t *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    if (strlen(request) >= sizeof s->request || strlen(run_dir) >= sizeof s->answer - 16) {
        free(s);
        return NULL;
    }
    snprintf(s->request, sizeof s->request, "%s", request);
    snprintf(s->answer, sizeof s->answer, "%s/standby", run_dir);
    s->looked = now;
    uint64_t until;
    char word[STANDBY_WORD];
    if (read_request(s->request, word, &until) && counts(until, now)) {     /* nothing is going on yet: nobody is cut off */
        memcpy(s->word, word, sizeof word);
        hold(s, until);
    }
    say(s, s->until ? "held" : "open", "");
    return s;
}

void standby_free(standby_t *s) { free(s); }

bool standby_held(const standby_t *s) { return s && s->until; }

bool standby_asks(standby_t *s, uint64_t now)
{
    if (!s) return false;
    s->asked[0] = '\0';
    if (s->until && now >= s->until) release(s, "the unit did not go down");
    if (now - s->looked < LOOK_MS) return false;
    s->looked = now;
    char word[STANDBY_WORD];
    uint64_t until;
    if (!read_request(s->request, word, &until)) return false;
    if (!strcmp(word, s->word)) {
        if (s->until && until <= now) release(s, "it was called off");
        return false;
    }
    if (!counts(until, now)) return false;
    memcpy(s->asked, word, sizeof word);
    s->asked_until = until;
    return true;
}

void standby_judge(standby_t *s, const char *busy, uint64_t now)
{
    if (!s || !s->asked[0]) return;
    memcpy(s->word, s->asked, sizeof s->word);
    s->asked[0] = '\0';
    if (!s->until && busy && strcmp(busy, "selection") != 0 && strcmp(busy, "quiet") != 0) {    /* those two: it was in use a moment ago */
        log_info("standby: the unit is not to go down now: %s", busy);
        say(s, "busy", busy);
        return;
    }
    if (say(s, "held", "")) hold(s, s->asked_until);
    else if (s->until) release(s, "there is no answer");
}
