/* t_log.c — stands in for src/log.c in the tests: same functions, but every
 * message is kept so that a test can assert on what the operator is told. */
#include "t.h"
#include "../../src/log.h"

#include <pthread.h>
#include <stdarg.h>

_Atomic int t_checks, t_fails, t_skips;
const char *t_case = "-";

#define T_LOG_MAX 8192
static struct { int level; char text[400]; } g_log[T_LOG_MAX];
static int g_n;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static log_level_t g_level = LOG_DEBUG;

void log_set_level(log_level_t level) { g_level = level; }
log_level_t log_get_level(void) { return g_level; }

int log_level_from_name(const char *name)
{
	static const char *const n[] = { "error", "warn", "info", "debug" };
	for (int i = 0; name && i < 4; i++)
		if (!strcmp(name, n[i]))
			return i;
	return -1;
}

void log_msg(log_level_t level, const char *fmt, ...)
{
	char buf[400];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(buf, sizeof buf, fmt, ap);
	va_end(ap);
	pthread_mutex_lock(&g_lock);
	if (g_n < T_LOG_MAX) {
		g_log[g_n].level = (int)level;
		snprintf(g_log[g_n].text, sizeof g_log[g_n].text, "%s", buf);
		g_n++;
	}
	pthread_mutex_unlock(&g_lock);
	if (getenv("T_VERBOSE"))
		fprintf(stderr, "   log[%d] %s\n", (int)level, buf);
}

void t_log_reset(void)
{
	pthread_mutex_lock(&g_lock);
	g_n = 0;
	pthread_mutex_unlock(&g_lock);
}

int t_log_count_level(int level, const char *needle)
{
	int c = 0;
	pthread_mutex_lock(&g_lock);
	for (int i = 0; i < g_n; i++)
		if ((level < 0 || g_log[i].level == level) && strstr(g_log[i].text, needle))
			c++;
	pthread_mutex_unlock(&g_lock);
	return c;
}

int t_log_count(const char *needle) { return t_log_count_level(-1, needle); }

void t_log_dump(void)
{
	pthread_mutex_lock(&g_lock);
	for (int i = 0; i < g_n; i++)
		fprintf(stderr, "   log[%d] %s\n", g_log[i].level, g_log[i].text);
	pthread_mutex_unlock(&g_lock);
}

int t_done(const char *suite)
{
	int f = atomic_load(&t_fails), s = atomic_load(&t_skips);
	printf("%s: %d checks, %d failed", suite, atomic_load(&t_checks), f);
	if (s)
		printf(", %d skipped", s);
	printf(" — %s\n", f ? "FAIL" : "ok");
	return f ? 1 : 0;
}
