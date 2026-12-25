/* t.h — the few lines of test harness the vocoder tests share.
 *
 * Every suite is one program: it prints one line per failed check, then
 * "<suite>: N checks, F failed" and exits 0 only when F is 0. Log output of the
 * code under test is captured (t_log.c replaces src/log.c) so tests can assert
 * on what the operator would be told; set T_VERBOSE=1 to also see it. */
#ifndef SMARTSPOT_TEST_T_H
#define SMARTSPOT_TEST_T_H

#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

extern _Atomic int t_checks, t_fails, t_skips;
extern const char *t_case;

#define T_CASE(name) do { t_case = (name); \
	if (getenv("T_VERBOSE")) fprintf(stderr, "== %s\n", t_case); } while (0)

#define T_CHECK(cond) do { atomic_fetch_add(&t_checks, 1); \
	if (!(cond)) { atomic_fetch_add(&t_fails, 1); \
		fprintf(stderr, "FAIL %s:%d [%s] %s\n", __FILE__, __LINE__, t_case, #cond); } \
	} while (0)

#define T_CHECK_MSG(cond, ...) do { atomic_fetch_add(&t_checks, 1); \
	if (!(cond)) { atomic_fetch_add(&t_fails, 1); \
		fprintf(stderr, "FAIL %s:%d [%s] %s — ", __FILE__, __LINE__, t_case, #cond); \
		fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } \
	} while (0)

#define T_EQ(a, b) do { long long t_a_ = (long long)(a), t_b_ = (long long)(b); \
	atomic_fetch_add(&t_checks, 1); \
	if (t_a_ != t_b_) { atomic_fetch_add(&t_fails, 1); \
		fprintf(stderr, "FAIL %s:%d [%s] %s == %s (got %lld, want %lld)\n", \
			__FILE__, __LINE__, t_case, #a, #b, t_a_, t_b_); } \
	} while (0)

/* A check that could not be made here (say why). Counted and reported. */
#define T_SKIP(...) do { atomic_fetch_add(&t_skips, 1); \
	fprintf(stderr, "SKIP [%s] ", t_case); fprintf(stderr, __VA_ARGS__); \
	fputc('\n', stderr); } while (0)

int t_done(const char *suite); /* prints the summary line; returns the exit code */

static inline void t_msleep(int ms)
{
	struct timespec ts = { .tv_sec = ms / 1000, .tv_nsec = (long)(ms % 1000) * 1000000L };
	nanosleep(&ts, NULL);
}

/* Poll `expr` every millisecond until it is true or `ms` have passed. */
#define T_WAIT(expr, ms) do { for (int t_w_ = 0; t_w_ < (ms) && !(expr); t_w_++) t_msleep(1); } while (0)

/* ---- captured log (t_log.c) ---------------------------------------------- */
void t_log_reset(void);
int  t_log_count(const char *needle);            /* messages containing needle     */
int  t_log_count_level(int level, const char *needle);
void t_log_dump(void);                           /* print what was captured        */

#endif
