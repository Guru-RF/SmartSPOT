/* talker.c — caller-ID helpers (see talker.h, SEND_TALKERS.md). */
#include "talker.h"
#include "../log.h"

#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

void talker_strip_callsign(const char *in, char *out, size_t cap)
{
	size_t o = 0;
	for (size_t i = 0; in && in[i] && o + 1 < cap; i++) {
		char c = in[i];
		if (c == '-' || c == '/' || c == ' ')
			break; /* drop the suffix and anything after */
		if (c >= 'a' && c <= 'z')
			c = (char)(c - 'a' + 'A');
		if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))
			out[o++] = c;
	}
	out[o] = '\0';
}

/* ---- callsign <-> DMR id database (radioid user.csv) ----------------- */

typedef struct { char call[12]; uint32_t id; char name[24]; } tdb_entry;
static tdb_entry      *g_db;
static size_t          g_db_n;
/* The DB is hot-swapped by the background refresh thread (talker_db_refresh_async)
 * while the BrandMeister worker does lookups, so guard every access. Lookups are
 * once per over, so this coarse mutex is effectively free. */
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static int tdb_cmp(const void *a, const void *b) /* sort by (call, id) */
{
	const tdb_entry *x = a, *y = b;
	int c = strcmp(x->call, y->call);
	if (c)
		return c;
	return (x->id > y->id) - (x->id < y->id); /* prefer lowest (base) id */
}

static int tdb_cmp_call(const void *a, const void *b) /* search by callsign */
{
	return strcmp(((const tdb_entry *)a)->call, ((const tdb_entry *)b)->call);
}

void talker_db_free(void)
{
	pthread_mutex_lock(&g_lock);
	free(g_db);
	g_db = NULL;
	g_db_n = 0;
	pthread_mutex_unlock(&g_lock);
}

int talker_db_load(const char *path)
{
	FILE *f = fopen(path, "r");
	if (!f)
		return -1;
	/* Parse into a private buffer, then swap it in under the lock so an in-flight
	 * lookup never sees a half-built or freed table. */
	tdb_entry *db = NULL;
	size_t n = 0, cap = 0;
	char line[256];
	while (fgets(line, sizeof line, f)) {
		char *comma = strchr(line, ',');
		if (!comma)
			continue;
		*comma = '\0';
		uint32_t id = (uint32_t)strtoul(line, NULL, 10);
		if (id == 0)
			continue; /* skips the header row too */
		char *call = comma + 1;
		char *end = strchr(call, ',');
		char *name = NULL;
		if (end) {
			*end = '\0';
			name = end + 1;                    /* FIRST_NAME (col 3) */
			char *nend = strchr(name, ',');    /* stop at LAST_NAME  */
			if (nend)
				*nend = '\0';
		}

		if (n == cap) {
			size_t ncap = cap ? cap * 2 : 8192;
			tdb_entry *nb = realloc(db, ncap * sizeof *db);
			if (!nb) { free(db); fclose(f); return -1; }
			db = nb;
			cap = ncap;
		}
		size_t o = 0;
		for (size_t i = 0; call[i] && o + 1 < sizeof db[n].call; i++) {
			char c = call[i];
			if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
			if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))
				db[n].call[o++] = c;
		}
		db[n].call[o] = '\0';
		if (o == 0)
			continue;
		/* operator first name: keep printable bytes verbatim (may contain spaces /
		 * UTF-8), drop the trailing CR/LF and any trailing spaces. */
		size_t no = 0;
		for (size_t i = 0; name && name[i] && no + 1 < sizeof db[n].name; i++) {
			unsigned char c = (unsigned char)name[i];
			if (c == '\r' || c == '\n') break;
			db[n].name[no++] = (char)c;
		}
		while (no && db[n].name[no - 1] == ' ') no--;
		db[n].name[no] = '\0';
		db[n].id = id;
		n++;
	}
	fclose(f);
	if (n)
		qsort(db, n, sizeof *db, tdb_cmp);

	pthread_mutex_lock(&g_lock);
	free(g_db);
	g_db = db;
	g_db_n = n;
	pthread_mutex_unlock(&g_lock);
	return (int)n;
}

uint32_t talker_db_lookup(const char *callsign)
{
	uint32_t id = 0;
	pthread_mutex_lock(&g_lock);
	if (g_db && callsign && callsign[0]) {
		tdb_entry key;
		key.id = 0;
		snprintf(key.call, sizeof key.call, "%s", callsign);
		/* find any match, then walk back to the lowest id for that callsign */
		tdb_entry *r = bsearch(&key, g_db, g_db_n, sizeof *g_db, tdb_cmp_call);
		if (r) {
			while (r > g_db && strcmp((r - 1)->call, r->call) == 0)
				r--;
			id = r->id;
		}
	}
	pthread_mutex_unlock(&g_lock);
	return id;
}

int talker_db_lookup_id(uint32_t id, char *call_out, size_t call_cap,
                        char *name_out, size_t name_cap)
{
	if (call_out && call_cap) call_out[0] = '\0';
	if (name_out && name_cap) name_out[0] = '\0';
	if (id == 0)
		return -1;
	int rc = -1;
	pthread_mutex_lock(&g_lock);
	/* Try the id as sent, then with a trailing 2-digit hotspot/extension suffix
	 * stripped: radioid.net registers the 7-digit base id, but talkers keying up
	 * through a hotspot often send base*100 + suffix (a 9-digit id). */
	for (int pass = 0; g_db && pass < 2; pass++) {
		uint32_t want = (pass == 0) ? id
		              : (id >= 100000000u ? id / 100u : 0u);
		if (want == 0)
			break;
		for (size_t i = 0; i < g_db_n; i++) {   /* once per over; linear scan is fine */
			if (g_db[i].id == want) {
				if (call_out && call_cap) snprintf(call_out, call_cap, "%s", g_db[i].call);
				if (name_out && name_cap) snprintf(name_out, name_cap, "%s", g_db[i].name);
				rc = 0;
				goto done;
			}
		}
	}
done:
	pthread_mutex_unlock(&g_lock);
	return rc;
}

/* ---- background download of the radioid.net user.csv ----------------- */

static bool dir_writable(const char *path)
{
	char dir[256];
	snprintf(dir, sizeof dir, "%s", path);
	char *slash = strrchr(dir, '/');
	if (slash)
		*slash = '\0';
	else
		dir[0] = '\0';
	return access(dir[0] ? dir : ".", W_OK) == 0;
}

int talker_db_fetch(const char *url, const char *path, int max_age_days)
{
	if (!url || !url[0] || !path || !path[0])
		return 0;

	struct stat st;
	bool exists = (stat(path, &st) == 0 && st.st_size > 0);
	bool need;
	if (!exists)                need = true;            /* no DB yet — must fetch */
	else if (max_age_days <= 0) need = false;           /* auto-refresh disabled  */
	else {
		time_t age = time(NULL) - st.st_mtime;          /* negative (clock skew): */
		need = (age >= (time_t)max_age_days * 86400);   /*   keep the existing copy */
	}
	if (!need)
		return 0;

	if (!dir_writable(path)) {
		log_warn("brandmeister: RadioID database dir for %s is not writable — skipping", path);
		return exists ? 0 : -1;
	}

	log_info("brandmeister: %s RadioID database from %s ...",
	         exists ? "refreshing" : "downloading", url);

	char tmp[320];
	snprintf(tmp, sizeof tmp, "%s.tmp", path);

	pid_t pid = fork();
	if (pid < 0) {
		log_warn("brandmeister: RadioID fetch fork failed: %s", strerror(errno));
		return exists ? 0 : -1;
	}
	if (pid == 0) {
		for (int fd = 3; fd < 256; fd++)   /* don't hand the daemon's FDs to curl */
			close(fd);
		execlp("curl", "curl", "-fsSL", "--max-time", "180",
		       "-A", "SmartSPOT/1.0", "-o", tmp, url, (char *)NULL);
		_exit(127);
	}
	int status = 0;
	while (waitpid(pid, &status, 0) < 0 && errno == EINTR)
		;

	bool ok = WIFEXITED(status) && WEXITSTATUS(status) == 0 &&
	          stat(tmp, &st) == 0 && st.st_size > 8000000;   /* real file ~16 MB */
	if (ok) {   /* must be the radioid.net CSV — never clobber a good DB with junk */
		FILE *tf = fopen(tmp, "r");
		char hdr[64] = "";
		if (tf) {
			if (!fgets(hdr, sizeof hdr, tf)) hdr[0] = '\0';
			fclose(tf);
		}
		if (strncmp(hdr, "RADIO_ID,CALLSIGN", 16) != 0)
			ok = false;
	}
	if (ok && rename(tmp, path) == 0) {
		log_info("brandmeister: RadioID database updated (%s)", path);
		return 1;
	}
	unlink(tmp);
	log_warn("brandmeister: RadioID download failed%s",
	         exists ? " — keeping the existing copy" : " — logs show DMR id only");
	return exists ? 0 : -1;
}

struct refresh_arg { char url[256]; char path[208]; int days; };

static void *refresh_thread(void *p)
{
	struct refresh_arg *a = p;
	/* A few tries cover a fresh boot where NTP/the network isn't ready yet (the
	 * first HTTPS fetch can fail on a clock-less Pi before time is synced). */
	for (int attempt = 0; attempt < 3; attempt++) {
		int r = talker_db_fetch(a->url, a->path, a->days);
		if (r == 1) {              /* fetched a fresh copy — swap it in */
			talker_db_load(a->path);
			break;
		}
		if (r >= 0)                /* up to date / disabled — nothing to do */
			break;
		sleep(30);                 /* needed but failed — back off and retry */
	}
	free(a);
	return NULL;
}

int talker_db_refresh_async(const char *url, const char *path, int max_age_days)
{
	if (!url || !url[0] || !path || !path[0])
		return 0;
	struct refresh_arg *a = calloc(1, sizeof *a);
	if (!a)
		return -1;
	snprintf(a->url, sizeof a->url, "%s", url);
	snprintf(a->path, sizeof a->path, "%s", path);
	a->days = max_age_days;
	pthread_t t;
	if (pthread_create(&t, NULL, refresh_thread, a) != 0) {
		free(a);
		return -1;
	}
	pthread_detach(t);
	return 1;
}
