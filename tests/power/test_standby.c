/* test_standby.c — src/standby.c: who may close the channel, when, and for how long.
 *
 * Real files in a directory of its own and a clock that the test turns. No radio, no network, no waiting;
 * nothing here knows what the unit is going to do. */
#include "../vocoder/t.h"
#include "../../src/standby.h"
#include "../../src/log.h"

#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#define W1 "aaaaaaaa-0001"
#define W2 "aaaaaaaa-0002"
#define W3 "aaaaaaaa-0003"

static char dir[200], run[260], request[300], answer[300];
static uint64_t now_;

static void put_bytes(const char *path, const char *data, size_t n)
{
    char tmp[320];
    snprintf(tmp, sizeof tmp, "%s.put", path);
    FILE *f = fopen(tmp, "w");
    if (!f || fwrite(data, 1, n, f) != n || fclose(f) != 0 || rename(tmp, path) != 0) {
        fprintf(stderr, "cannot write %s: %s\n", path, strerror(errno));
        exit(2);
    }
}
static void put(const char *text) { put_bytes(request, text, strlen(text)); }

static void ask(const char *word, uint64_t until)
{
    char b[200];
    snprintf(b, sizeof b, "%s %llu\n", word, (unsigned long long)until);
    put(b);
}

static const char *said(void)
{
    static char b[600];
    FILE *f = fopen(answer, "r");
    size_t n = f ? fread(b, 1, sizeof b - 1, f) : 0;
    if (f) fclose(f);
    b[n] = '\0';
    return b;
}

static bool says(const char *word, const char *state, const char *why)
{
    char want[300];
    snprintf(want, sizeof want, "pid=%ld\nword=%s\nstate=%s\nwhy=%s\n", (long)getpid(), word, state, why);
    return !strcmp(said(), want);
}
#define SAYS(w, s, y) T_CHECK_MSG(says((w), (s), (y)), "it says:\n%s", said())

static standby_t *fresh(void)               /* a program that was just started, and no request */
{
    unlink(request);
    rmdir(request);
    unlink(answer);
    t_log_reset();
    now_ = 1000000;
    return standby_new(request, run, now_);
}

/* One turn of the main loop, 200 ms after the one before: was there something to judge? */
static bool turn(standby_t *s, const char *busy)
{
    now_ += 200;
    if (!standby_asks(s, now_)) return false;
    standby_judge(s, busy, now_);
    return true;
}

/* ---------------------------------------------------------------------------------------------- */

static void test_start(void)
{
    T_CASE("at every start it says that it can do this, and the channel is open");
    standby_t *s = fresh();
    T_CHECK(s != NULL);
    SAYS("", "open", "");
    T_CHECK(!standby_held(s));
    T_CHECK(!turn(s, NULL));
    SAYS("", "open", "");
    char tmp[310];
    snprintf(tmp, sizeof tmp, "%s.new", answer);
    T_CHECK(access(tmp, F_OK) != 0);
    standby_free(s);

    T_CASE("without a directory for the answer there is nothing, and nothing is nobody's trouble");
    T_CHECK(standby_new(request, NULL, now_) == NULL);
    T_CHECK(standby_new(request, "", now_) == NULL);
    T_CHECK(standby_new(request, "run", now_) == NULL);
    T_CHECK(standby_new(request, "/run/one:/run/two", now_) == NULL);
    char longer[400];
    memset(longer, 'x', sizeof longer);
    longer[0] = '/';
    longer[sizeof longer - 1] = '\0';
    T_CHECK(standby_new(request, longer, now_) == NULL);
    T_CHECK(standby_new(longer, run, now_) == NULL);
    T_CHECK(!standby_held(NULL) && !standby_asks(NULL, now_));
    standby_judge(NULL, NULL, now_);
    standby_free(NULL);
}

static void test_idle(void)
{
    T_CASE("nobody is cut off: the channel is closed, and that is said");
    static const char *const idle[] = { NULL, "selection", "quiet" };   /* these two: it was in use a moment ago */
    for (size_t i = 0; i < sizeof idle / sizeof idle[0]; i++) {
        standby_t *s = fresh();
        ask(W1, now_ + 60000);
        T_CHECK(turn(s, idle[i]));
        T_CHECK_MSG(standby_held(s), "with '%s'", idle[i] ? idle[i] : "");
        SAYS(W1, "held", "");
        T_CHECK(t_log_count("closed") == 1);
        standby_free(s);
    }
}

static void test_busy(void)
{
    T_CASE("somebody would be cut off: no, and it is not kept for later");
    static const char *const busy[] = { "receiving", "call", "sending", "power", "tuning", "echo", "radio", "announcing",
                                        "connecting", "something new" };
    for (size_t i = 0; i < sizeof busy / sizeof busy[0]; i++) {
        standby_t *s = fresh();
        ask(W1, now_ + 60000);
        T_CHECK(turn(s, busy[i]));
        T_CHECK_MSG(!standby_held(s), "with '%s'", busy[i]);
        SAYS(W1, "busy", busy[i]);
        for (int k = 0; k < 400; k++) T_CHECK(!turn(s, NULL));          /* it is free now: that was a no all the same */
        T_CHECK(!standby_held(s));
        SAYS(W1, "busy", busy[i]);
        ask(W2, now_ + 60000);
        T_CHECK(turn(s, NULL));
        T_CHECK(standby_held(s));
        SAYS(W2, "held", "");
        standby_free(s);
    }
}

static void test_end(void)
{
    T_CASE("it opens again by itself, to the millisecond");
    standby_t *s = fresh();
    uint64_t until = now_ + 60100;
    ask(W1, until);
    T_CHECK(turn(s, NULL));
    while (now_ + 200 < until) { T_CHECK(!turn(s, "radio")); T_CHECK(standby_held(s)); }
    T_CHECK(!standby_asks(s, until - 1) && standby_held(s));
    T_CHECK(!standby_asks(s, until));
    T_CHECK(!standby_held(s));
    SAYS(W1, "open", "");
    T_CHECK(t_log_count("open") == 1);
    now_ = until;
    for (int k = 0; k < 20; k++) T_CHECK(!turn(s, NULL));               /* the same request is still there */
    T_CHECK(!standby_held(s));
    standby_free(s);

    T_CASE("or when the one who asked takes it back");
    s = fresh();
    until = now_ + 60000;
    ask(W1, until);
    T_CHECK(turn(s, NULL) && standby_held(s));
    ask(W2, 0);
    T_CHECK(!turn(s, "radio"));
    T_CHECK_MSG(standby_held(s), "somebody else's release counts");
    ask(W1, 0);
    T_CHECK(!turn(s, "radio"));
    T_CHECK(!standby_held(s));
    SAYS(W1, "open", "");
    ask(W1, until);                                                     /* the same word again: it was judged */
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    ask(W3, until);
    T_CHECK(turn(s, NULL) && standby_held(s));
    standby_free(s);

    T_CASE("a request that is gone is no release: its directory goes away when the unit goes down");
    s = fresh();
    until = now_ + 60000;
    ask(W1, until);
    T_CHECK(turn(s, NULL) && standby_held(s));
    unlink(request);
    while (now_ + 200 < until) { turn(s, "radio"); T_CHECK(standby_held(s)); }
    turn(s, "radio");
    T_CHECK(!standby_held(s));
    SAYS(W1, "open", "");
    standby_free(s);
}

static void test_again(void)
{
    T_CASE("asked once more while it is closed: it is closed, whatever the engine calls that");
    standby_t *s = fresh();
    ask(W1, now_ + 5000);
    T_CHECK(turn(s, NULL) && standby_held(s));
    uint64_t until = now_ + 60000;
    ask(W2, until);
    T_CHECK(turn(s, "radio"));
    T_CHECK(standby_held(s));
    SAYS(W2, "held", "");
    ask(W1, 0);                                                         /* the one before has nothing to say any more */
    while (now_ + 200 < until) { turn(s, "radio"); T_CHECK(standby_held(s)); }
    turn(s, "radio");
    T_CHECK(!standby_held(s));
    standby_free(s);
}

static void test_no_request(void)
{
    T_CASE("what is no request is none");
    standby_t *s = fresh();
    char b[400], lng[200];
    memset(lng, 'a', sizeof lng);
    lng[65] = '\0';
    uint64_t t = now_ + 60000;
#define NONE(...) do { int n_ = snprintf(b, sizeof b, __VA_ARGS__); put_bytes(request, b, (size_t)n_); \
        T_CHECK_MSG(!turn(s, NULL) && !standby_held(s), "'%s'", b); } while (0)
    unsigned long long T = (unsigned long long)t;
    NONE("%s", "\n");
    NONE("%s", W1);
    NONE("%s\n", W1);
    NONE("%s \n", W1);
    NONE("%s %llu", W1, T);                 /* half written */
    NONE("%s %llu\r\n", W1, T);
    NONE("%s %llu \n", W1, T);
    NONE("%s  %llu\n", W1, T);
    NONE(" %s %llu\n", W1, T);
    NONE("%s\t%llu\n", W1, T);
    NONE("%s %llu\n%s %llu\n", W1, T, W2, T);
    NONE("%s %llu\nmore", W1, T);
    NONE("%s %llu 1\n", W1, T);
    NONE("%s +%llu\n", W1, T);
    NONE("%s -%llu\n", W1, T);
    NONE("%s 0x%llx\n", W1, T);
    NONE("%s %llu.0\n", W1, T);
    NONE("%s soon\n", W1);
    NONE("short %llu\n", T);
    NONE("%s %llu\n", "aaaaaaaa/0001", T);
    NONE("%s %llu\n", "../../../etc/x", T);
    NONE("%s %llu\n", lng, T);
    NONE("%s 99999999999999999999\n", W1);  /* more than fits */
    NONE("%s 18446744073709551615\n", W1);
    NONE("%s %llu\n", W1, (unsigned long long)now_);                        /* over already */
    NONE("%s 1\n", W1);
    NONE("%s 0\n", W1);
    NONE("%s %llu\n", W1, (unsigned long long)now_ + 200 + STANDBY_MAX_MS + 1); /* for longer than anybody may */
    int n = snprintf(b, sizeof b, "%s %llu\n", W1, T);
    b[n] = '\0';
    put_bytes(request, b, (size_t)n + 1);   /* with a NUL behind it */
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    memset(b, '\n', sizeof b);
    memcpy(b, W1 " 1060000\n", strlen(W1) + 9);
    put_bytes(request, b, sizeof b);
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    SAYS("", "open", "");
    ask(W1, now_ + 200 + STANDBY_MAX_MS);   /* as long as it may be */
    T_CHECK(turn(s, NULL) && standby_held(s));
    standby_free(s);

    T_CASE("nor is what is no plain file; and nothing is waited for");
    s = fresh();
    char other[310];
    snprintf(other, sizeof other, "%s/other", dir);
    unlink(other);
    ask(W1, now_ + 60000);
    T_CHECK(rename(request, other) == 0 && symlink(other, request) == 0);
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    unlink(request);
    T_CHECK(mkfifo(request, 0644) == 0);
    alarm(20);
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    int fd = open(request, O_RDWR | O_NONBLOCK);                        /* ... with something in it that looks like one */
    T_CHECK(fd >= 0 && fcntl(fd, F_SETPIPE_SZ, 4096) > 0 && dprintf(fd, "%s %llu\n", W1, (unsigned long long)now_ + 60000) > 0);
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    close(fd);
    alarm(0);
    unlink(request);
    T_CHECK(mkdir(request, 0755) == 0);
    T_CHECK(!turn(s, NULL) && !standby_held(s));
    rmdir(request);
    T_CHECK(t_log_count("") == 0);
    standby_free(s);
}

static void test_born(void)
{
    T_CASE("started while the unit goes down: closed from its first moment, and judged with that");
    standby_t *s = fresh();
    standby_free(s);
    uint64_t until = now_ + 60000;
    ask(W1, until);
    s = standby_new(request, run, now_ + 2000);
    T_CHECK(standby_held(s));
    SAYS(W1, "held", "");
    now_ += 2000;
    for (int k = 0; k < 50; k++) { T_CHECK(!turn(s, "receiving")); T_CHECK(standby_held(s)); }  /* not judged once more */
    while (now_ + 200 < until) turn(s, "radio");
    T_CHECK(standby_held(s));
    turn(s, "radio");
    T_CHECK(!standby_held(s));
    SAYS(W1, "open", "");
    standby_free(s);

    T_CASE("but not by a request that is over, or was taken back");
    s = standby_new(request, run, until);
    T_CHECK(!standby_held(s));
    SAYS("", "open", "");
    standby_free(s);
    ask(W1, 0);
    s = standby_new(request, run, 1000000);
    T_CHECK(!standby_held(s));
    SAYS("", "open", "");
    standby_free(s);
}

static void test_not_said(void)
{
    T_CASE("an answer that cannot be written is no yes: the channel stays open");
    standby_t *s = fresh();
    char tmp[310];
    snprintf(tmp, sizeof tmp, "%s.new", answer);
    T_CHECK(mkdir(tmp, 0755) == 0);
    ask(W1, now_ + 60000);
    turn(s, NULL);
    T_CHECK(!standby_held(s));
    SAYS("", "open", "");
    T_CHECK(t_log_count("cannot write") == 1);
    ask(W2, now_ + 60000);
    turn(s, NULL);
    T_CHECK(!standby_held(s));
    T_CHECK_MSG(t_log_count("cannot write") == 1, "said more than once");
    T_CHECK(rmdir(tmp) == 0);
    ask(W3, now_ + 60000);
    T_CHECK(turn(s, NULL) && standby_held(s));
    SAYS(W3, "held", "");

    T_CASE("nor is it one when it was closed for the request before: who asked last does not know, and nobody else waits");
    T_CHECK(mkdir(tmp, 0755) == 0);
    ask(W1, now_ + 60000);
    turn(s, "radio");
    T_CHECK(!standby_held(s));
    T_CHECK(rmdir(tmp) == 0);
    standby_free(s);

    T_CASE("it is written in no other file");
    s = fresh();
    char other[310];
    snprintf(other, sizeof other, "%s/other", dir);
    put_bytes(other, "as it was", 9);
    T_CHECK(symlink(other, tmp) == 0);
    ask(W1, now_ + 60000);
    turn(s, NULL);
    T_CHECK(!standby_held(s));
    struct stat st;
    T_CHECK(stat(other, &st) == 0 && st.st_size == 9);
    unlink(tmp);
    unlink(other);
    standby_free(s);

    T_CASE("the same at a start");
    standby_free(fresh());
    T_CHECK(mkdir(tmp, 0755) == 0);
    unlink(answer);
    ask(W1, now_ + 60000);
    s = standby_new(request, run, now_);
    T_CHECK(s != NULL);
    T_CHECK_MSG(standby_held(s), "a start in a unit that goes down: closed, whether it can say so or not");
    T_CHECK(access(answer, F_OK) != 0);
    T_CHECK(rmdir(tmp) == 0);
    standby_free(s);
}

static void test_how_often(void)
{
    T_CASE("it looks ten times a second, however fast the loop turns");
    standby_t *s = fresh();
    ask(W1, now_ + 60000);
    T_CHECK(standby_asks(s, now_ + 1) || standby_asks(s, now_ + 100));
    standby_judge(s, "receiving", now_ + 100);
    ask(W2, now_ + 60000);
    int seen = 0;
    for (int ms = 101; ms < 200; ms++) seen += standby_asks(s, now_ + (uint64_t)ms);
    T_EQ(seen, 0);
    T_CHECK(standby_asks(s, now_ + 200));
    T_CASE("who asks and does not judge is asked again");
    T_CHECK(standby_asks(s, now_ + 300));
    standby_judge(s, NULL, now_ + 300);
    T_CHECK(standby_held(s));
    SAYS(W2, "held", "");
    standby_judge(s, "receiving", now_ + 301);                          /* nothing was asked */
    T_CHECK(standby_held(s));
    SAYS(W2, "held", "");
    standby_free(s);
}

int main(void)
{
    const char *t = getenv("T_TMPDIR");
    snprintf(dir, sizeof dir, "%s/standby-XXXXXX", t && t[0] == '/' ? t : "/tmp");
    if (!mkdtemp(dir)) { perror(dir); return 2; }
    snprintf(run, sizeof run, "%s/run", dir);
    if (mkdir(run, 0755) != 0) { perror(run); return 2; }
    snprintf(request, sizeof request, "%s/request", dir);
    snprintf(answer, sizeof answer, "%s/standby", run);
    log_set_level(LOG_DEBUG);

    test_start();
    test_idle();
    test_busy();
    test_end();
    test_again();
    test_no_request();
    test_born();
    test_not_said();
    test_how_often();
    return t_done("test_standby");
}
