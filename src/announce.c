#include "announce.h"
#include "txlevel.h"
#include "util.h"
#include "log.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdbool.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

/* Set from main() before the worker thread starts (so no race on these). */
static char g_tts_cmd[256];     /* command template; empty => pico2wave default */
static char g_cache_dir[300];   /* on-disk render cache dir (empty => no cache) */

void announce_voice_config(const char *tts_cmd, const char *state_dir)
{
    snprintf(g_tts_cmd, sizeof g_tts_cmd, "%s", tts_cmd ? tts_cmd : "");
    if (state_dir && state_dir[0]) {
        util_state_path(state_dir, "anncache", g_cache_dir, sizeof g_cache_dir);
        mkdir(g_cache_dir, 0700);   /* best-effort; created under StateDirectory */
    } else {
        g_cache_dir[0] = '\0';
    }
}

#define SR 16000              /* announcements run at the engine sample rate */
#define RAMP_SAMPLES 64       /* 4 ms raised-cosine on/off ramp to de-click  */

/* Morse for letters, digits, and the handful of symbols an announcement can
 * contain. NULL = unknown (rendered as a word gap). */
static const char *morse_of(char c)
{
    switch (toupper((unsigned char)c)) {
    case 'A': return ".-";    case 'B': return "-...";  case 'C': return "-.-.";
    case 'D': return "-..";   case 'E': return ".";     case 'F': return "..-.";
    case 'G': return "--.";   case 'H': return "....";  case 'I': return "..";
    case 'J': return ".---";  case 'K': return "-.-";   case 'L': return ".-..";
    case 'M': return "--";    case 'N': return "-.";    case 'O': return "---";
    case 'P': return ".--.";  case 'Q': return "--.-";  case 'R': return ".-.";
    case 'S': return "...";   case 'T': return "-";     case 'U': return "..-";
    case 'V': return "...-";  case 'W': return ".--";   case 'X': return "-..-";
    case 'Y': return "-.--";  case 'Z': return "--..";
    case '0': return "-----"; case '1': return ".----"; case '2': return "..---";
    case '3': return "...--"; case '4': return "....-"; case '5': return ".....";
    case '6': return "-...."; case '7': return "--..."; case '8': return "---..";
    case '9': return "----.";
    case '/': return "-..-.";  case '.': return ".-.-.-"; case ',': return "--..--";
    case '?': return "..--.."; case '-': return "-....-";
    default:  return NULL;
    }
}

/* Append `dur` samples of sidetone at `pos`; writes only while pos < max but
 * always advances *pos (so the return value of the renderer is the true
 * length regardless of truncation). */
static void emit_tone(int16_t *out, int max, int *pos, int dur, int tone, int amp)
{
    int ramp = RAMP_SAMPLES < dur / 2 ? RAMP_SAMPLES : dur / 2;
    for (int i = 0; i < dur; i++, (*pos)++) {
        if (!out || *pos >= max)
            continue;
        double env = 1.0;
        if (ramp > 0) {
            if (i < ramp)               env = 0.5 * (1.0 - cos(M_PI * i / ramp));
            else if (i >= dur - ramp)   env = 0.5 * (1.0 - cos(M_PI * (dur - 1 - i) / ramp));
        }
        double s = sin(2.0 * M_PI * tone * i / SR) * amp * env;
        out[*pos] = (int16_t)lrint(s);
    }
}

static void emit_silence(int16_t *out, int max, int *pos, int dur)
{
    for (int i = 0; i < dur; i++, (*pos)++)
        if (out && *pos < max)
            out[*pos] = 0;
}

static int render(const char *text, int wpm, int tone, int amp, int16_t *out, int max)
{
    if (!text)
        return 0;
    if (wpm <= 0)  wpm = ANNOUNCE_WPM;
    if (tone <= 0) tone = ANNOUNCE_TONE_HZ;
    int dot = (1200 / wpm) * SR / 1000;     /* samples per dot unit */
    if (dot < 1) dot = 1;

    int pos = 0;
    int had_char = 0;     /* a renderable char preceded the current gap */
    for (const char *p = text; *p; p++) {
        const char *m = (*p == ' ') ? NULL : morse_of(*p);
        if (!m) {
            /* word gap = 7 dots. After a real char its 3-dot inter-char gap
             * already counts (add 4); a leading/consecutive gap emits all 7. */
            emit_silence(out, max, &pos, (had_char ? 4 : 7) * dot);
            had_char = 0;
            continue;
        }
        for (const char *e = m; *e; e++) {
            emit_tone(out, max, &pos, (*e == '-') ? 3 * dot : dot, tone, amp);
            if (*(e + 1))
                emit_silence(out, max, &pos, dot);     /* intra-char gap */
        }
        emit_silence(out, max, &pos, 3 * dot);         /* inter-char gap */
        had_char = 1;
    }
    return pos;
}

int announce_cw_samples(const char *text, int wpm)
{
    return render(text, wpm, ANNOUNCE_TONE_HZ, 0, NULL, 0);
}

int announce_render_cw(const char *text, int wpm, int tone_hz, int amp,
                       int16_t *out, int max)
{
    return render(text, wpm, tone_hz, amp, out, max);
}

int announce_render_tone(int tone_hz, int ms, int amp, int16_t *out, int max)
{
    if (tone_hz <= 0) tone_hz = ANNOUNCE_TONE_HZ;
    int dur = ms * SR / 1000;
    int pos = 0;
    emit_tone(out, max, &pos, dur, tone_hz, amp);
    return pos < max ? pos : max;
}

/* ---- voice (pico2wave TTS) ------------------------------------------------ */

/* Expand an (uppercase) announcement token for natural speech, or NULL to
 * spell it out letter/digit-by-digit (callsigns, TG numbers, IP octets). */
static const char *speak_word(const char *t)
{
    static const struct { const char *k, *v; } map[] = {
        { "DE", "this is" }, { "TG", "talk group" }, { "IP", "I P address" },
        { "VER", "firmware version" }, { "MON", "monitoring" }, { "LOCK", "locked" },
        { "UP", "up" }, { "ECHO", "echo" }, { "ON", "on" }, { "OFF", "off" },
        { "TUNE", "tune" }, { "TALK", "talk" }, { "RX", "receive" },
        { "GAIN", "gain" }, { "NO", "no" }, { "PARK", "parked" }, { "LOW", "low" },
        { "C", "connected" }, { "NC", "not connected" },
        { "SVX", "svxlink" }, { "BM", "brandmeister" }, { "PC", "private call" },
        { "ASL", "allstar" }, { "DSTAR", "D star" }, { "ECHOLINK", "echo link" },
        { "FUSION", "fusion" },
        { "UNLOCK", "unlocked" }, { "MUTE", "muted" }, { "UNMUTE", "unmuted" },
        { "STOPPED", "stopped" },
        { "RUNNING", "running" }, { "NONE", "none" }, { "WORLD", "world" },
        { "CONNECTED", "connected" }, { "DISCONNECTED", "disconnected" },
    };
    for (size_t i = 0; i < sizeof map / sizeof map[0]; i++)
        if (!strcmp(t, map[i].k)) return map[i].v;
    return NULL;
}

/* NATO/ICAO phonetic word for a letter or digit (NULL = skip, e.g. '-'). */
static const char *phonetic(char c)
{
    switch (toupper((unsigned char)c)) {
    case 'A': return "Alpha";   case 'B': return "Bravo";   case 'C': return "Charlie";
    case 'D': return "Delta";   case 'E': return "Echo";    case 'F': return "Foxtrot";
    case 'G': return "Golf";    case 'H': return "Hotel";   case 'I': return "India";
    case 'J': return "Juliet";  case 'K': return "Kilo";    case 'L': return "Lima";
    case 'M': return "Mike";    case 'N': return "November";case 'O': return "Oscar";
    case 'P': return "Papa";    case 'Q': return "Quebec";  case 'R': return "Romeo";
    case 'S': return "Sierra";  case 'T': return "Tango";   case 'U': return "Uniform";
    case 'V': return "Victor";  case 'W': return "Whiskey"; case 'X': return "X ray";
    case 'Y': return "Yankee";  case 'Z': return "Zulu";
    case '0': return "Zero";    case '1': return "One";     case '2': return "Two";
    case '3': return "Three";   case '4': return "Four";    case '5': return "Five";
    case '6': return "Six";     case '7': return "Seven";   case '8': return "Eight";
    case '9': return "Niner";
    case '-': return "dash";    case '/': return "slash";
    default:  return NULL;
    }
}

/* Turn a CW-style announcement ("DE N0CALL-HS TG 9990") into speech-friendly
 * text: known words are expanded; everything else (callsigns, TGs, IP octets)
 * is read out in NATO phonetics ("this is, November Zero Charlie Alpha Lima
 * Lima Hotel Sierra, talk group, Niner Niner Niner Zero"). */
static void speakify(const char *src, char *dst, size_t cap)
{
    /* A leading '~' marks a natural-language prompt: copy the remainder
     * verbatim (the caller has punctuated it) instead of expanding tokens and
     * comma-separating every field the way structured IDs/callsigns want. */
    if (src[0] == '~') {
        snprintf(dst, cap, "%s", src + 1);
        return;
    }
    size_t j = 0;
    int first = 1, modules = 0;     /* modules: behind DSTAR a letter by itself is a module, "C" too */
    for (const char *p = src; *p; ) {
        while (*p == ' ') p++;
        if (!*p) break;
        char tok[64];
        size_t tl = 0;
        while (*p && *p != ' ' && tl < sizeof tok - 1) tok[tl++] = *p++;
        tok[tl] = '\0';
        if (!first && j + 2 < cap) { dst[j++] = ','; dst[j++] = ' '; }
        first = 0;
        const char *exp = modules && tl == 1 && isalpha((unsigned char)tok[0]) ? NULL : speak_word(tok);
        if (exp) modules = !strcmp(tok, "DSTAR");
        int alldig = tl > 0, has_lower = 0;
        for (size_t i = 0; i < tl; i++) {
            unsigned char ch = (unsigned char)tok[i];
            if (!isdigit(ch)) alldig = 0;
            if (islower(ch))  has_lower = 1;
        }
        if (exp) {
            for (const char *e = exp; *e && j + 1 < cap; e++) dst[j++] = *e;
        } else if (alldig) {
            /* a standalone number -> let the TTS read it naturally
             * ("9990" -> "nine thousand nine hundred ninety") */
            for (size_t i = 0; i < tl && j + 1 < cap; i++) dst[j++] = tok[i];
        } else if (has_lower) {
            /* a normal (lowercase) word like "invalid"/"command" -> speak it as
             * a word, not phonetically (only callsigns/UPPER tokens spell out). */
            for (size_t i = 0; i < tl && j + 1 < cap; i++) dst[j++] = tok[i];
        } else {
            int fc = 1;                               /* spell it out phonetically */
            for (size_t i = 0; i < tl; i++) {
                const char *ph = phonetic(tok[i]);
                if (!ph) continue;
                if (!fc && j + 1 < cap) dst[j++] = ' ';
                fc = 0;
                for (const char *q = ph; *q && j + 1 < cap; q++) dst[j++] = *q;
            }
        }
    }
    dst[j < cap ? j : (cap ? cap - 1 : 0)] = '\0';
}

/* Read a mono S16 WAV into a malloc'd buffer; also returns the sample rate. */
static int read_wav(const char *path, int16_t **out, int *n, int *rate)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    unsigned char riff[12];
    if (fread(riff, 1, 12, f) != 12 ||
        memcmp(riff, "RIFF", 4) || memcmp(riff + 8, "WAVE", 4)) {
        fclose(f);
        return -1;
    }
    long data_off = -1;
    uint32_t data_len = 0;
    int wav_rate = 0;
    unsigned char ch[8];
    while (fread(ch, 1, 8, f) == 8) {
        uint32_t sz = (uint32_t)ch[4] | ((uint32_t)ch[5] << 8) |
                      ((uint32_t)ch[6] << 16) | ((uint32_t)ch[7] << 24);
        if (!memcmp(ch, "fmt ", 4)) {
            unsigned char fmt[16];
            size_t want = sz < sizeof fmt ? sz : sizeof fmt;
            if (fread(fmt, 1, want, f) != want) break;
            if (want >= 8)
                wav_rate = (int)((uint32_t)fmt[4] | ((uint32_t)fmt[5] << 8) |
                                 ((uint32_t)fmt[6] << 16) | ((uint32_t)fmt[7] << 24));
            if (sz > want) fseek(f, (long)((sz - want + 1u) & ~1u), SEEK_CUR);
            else if (sz & 1u) fseek(f, 1, SEEK_CUR);
            continue;
        }
        if (!memcmp(ch, "data", 4)) { data_off = ftell(f); data_len = sz; break; }
        if (fseek(f, (long)((sz + 1u) & ~1u), SEEK_CUR) != 0) break;  /* word-aligned */
    }
    if (data_off < 0 || data_len < 2 || data_len > 16u * 1024 * 1024) {
        fclose(f);
        return -1;
    }
    int nsamp = (int)(data_len / 2);
    int16_t *pcm = malloc((size_t)nsamp * sizeof *pcm);
    if (!pcm) { fclose(f); return -1; }
    fseek(f, data_off, SEEK_SET);
    size_t got = fread(pcm, sizeof *pcm, (size_t)nsamp, f);
    fclose(f);
    if ((int)got != nsamp) { free(pcm); return -1; }
    *out = pcm;
    *n = nsamp;
    *rate = wav_rate > 0 ? wav_rate : SR;
    return 0;
}

/* Linear resample to 16 kHz (speech-grade; fine for announcements). */
static int resample_16k(const int16_t *in, int n_in, int rate, int16_t **out, int *n_out)
{
    if (rate == SR || rate <= 0) {
        int16_t *c = malloc((size_t)n_in * sizeof *c);
        if (!c) return -1;
        memcpy(c, in, (size_t)n_in * sizeof *c);
        *out = c; *n_out = n_in;
        return 0;
    }
    long n = (long)n_in * SR / rate;
    if (n < 1) n = 1;
    int16_t *o = malloc((size_t)n * sizeof *o);
    if (!o) return -1;
    for (long i = 0; i < n; i++) {
        double sp = (double)i * rate / SR;
        long s0 = (long)sp;
        double fr = sp - (double)s0;
        long s1 = (s0 + 1 < n_in) ? s0 + 1 : s0;
        if (s0 >= n_in) s0 = n_in - 1;
        o[i] = (int16_t)lrint(in[s0] * (1.0 - fr) + in[s1] * fr);
    }
    *out = o; *n_out = (int)n;
    return 0;
}

/* ---- on-disk render cache (keyed by tts_cmd + spoken text) ---------------- */

/* What is done to a render before it is kept: a render that was kept after something else was done to it is not
 * taken (the cache of before held speech whose peaks were pulled down to -4 dBFS). */
#define RENDER_DONE "speech -16 dBFS RMS, peaks under 0.9|"

static void cache_key(const char *say, char *out, size_t cap)
{
    uint64_t h = 1469598103934665603ull;            /* FNV-1a over what is done + cmd + text */
    for (const char *p = RENDER_DONE; *p; p++) { h ^= (unsigned char)*p; h *= 1099511628211ull; }
    for (const char *p = g_tts_cmd; *p; p++) { h ^= (unsigned char)*p; h *= 1099511628211ull; }
    h ^= '|'; h *= 1099511628211ull;
    for (const char *p = say; *p; p++)       { h ^= (unsigned char)*p; h *= 1099511628211ull; }
    snprintf(out, cap, "%s/%016llx.s16", g_cache_dir, (unsigned long long)h);
}

static int cache_load(const char *path, int16_t **out, int *n)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    if (sz < 2 || sz > 16L * 1024 * 1024) { fclose(f); return -1; }
    int16_t *pcm = malloc((size_t)sz);
    if (!pcm) { fclose(f); return -1; }
    fseek(f, 0, SEEK_SET);
    size_t got = fread(pcm, 1, (size_t)sz, f);
    fclose(f);
    if (got != (size_t)sz) { free(pcm); return -1; }
    *out = pcm; *n = (int)(sz / 2);
    return 0;
}

static void cache_store(const char *path, const int16_t *pcm, int n)
{
    char tmp[320];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "wb");
    if (!f) return;
    int ok = fwrite(pcm, sizeof *pcm, (size_t)n, f) == (size_t)n;
    if (fclose(f) != 0) ok = 0;
    if (!ok || rename(tmp, path) != 0) remove(tmp);
}

/* Run the (template) TTS command: tokens are split on spaces; "{wav}" is the
 * output path and "{text}" the spoken text. If there is no "{text}" token the
 * text is fed on stdin (e.g. piper). Returns 0 on success. */
static int run_tts(const char *tmpl, const char *say, const char *wav)
{
    char buf[256];
    snprintf(buf, sizeof buf, "%s", tmpl);
    char *argv[24];
    int argc = 0;
    bool has_text = false;
    for (char *tok = strtok(buf, " "); tok && argc < 22; tok = strtok(NULL, " ")) {
        if      (!strcmp(tok, "{wav}"))  argv[argc++] = (char *)wav;
        else if (!strcmp(tok, "{text}")) { argv[argc++] = (char *)say; has_text = true; }
        else                             argv[argc++] = tok;
    }
    argv[argc] = NULL;
    if (argc == 0) return -1;

    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    char txt[300] = "";
    if (!has_text) {                       /* feed the text on stdin */
        snprintf(txt, sizeof txt, "%s.txt", wav);
        FILE *tf = fopen(txt, "w");
        if (tf) { fputs(say, tf); fputc('\n', tf); fclose(tf); }
        posix_spawn_file_actions_addopen(&fa, 0, txt, O_RDONLY, 0);
    }
    pid_t pid;
    int sr = posix_spawnp(&pid, argv[0], &fa, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    if (sr != 0) { if (txt[0]) unlink(txt); return -1; }

    int status, rc;
    pid_t w;
    do { w = waitpid(pid, &status, 0); } while (w < 0 && errno == EINTR);
    if (txt[0]) unlink(txt);
    rc = (w >= 0 && WIFEXITED(status) && WEXITSTATUS(status) == 0) ? 0 : -1;
    return rc;
}

int announce_render_voice(const char *text, int16_t **out, int *n)
{
    if (!text || !*text) return -1;
    char say[2048];                 /* the longest text (AW_TEXT), every letter of it spelled */
    speakify(text, say, sizeof say);
    if (!say[0]) return -1;

    /* 1) cache hit? (synthesised once ever, then reused across reboots) */
    char ckey[340] = "";
    if (g_cache_dir[0]) {
        cache_key(say, ckey, sizeof ckey);
        if (cache_load(ckey, out, n) == 0) {
            log_info("announce: speak \"%s\" (cached)", say);
            return 0;
        }
    }
    log_info("announce: synthesize \"%s\"", say);

    /* 2) render into a private temp dir (mkdtemp: 0700, no symlink window) */
    const char *rd = getenv("RUNTIME_DIRECTORY");
    char dir[160];
    snprintf(dir, sizeof dir, "%s/ttsXXXXXX",
             (rd && rd[0]) ? rd : "/tmp/smartspotd");
    if (!mkdtemp(dir)) {
        if (rd && rd[0]) return -1;          /* RuntimeDirectory should exist */
        snprintf(dir, sizeof dir, "/tmp/smartspotd-ttsXXXXXX");  /* fallback */
        if (!mkdtemp(dir)) return -1;
    }
    char wav[200];
    snprintf(wav, sizeof wav, "%s/o.wav", dir);

    const char *cmd = g_tts_cmd[0] ? g_tts_cmd : "pico2wave -l en-US -w {wav} {text}";
    int16_t *pcm = NULL, *rs = NULL;
    int n0 = 0, rate = 0, nn = 0, rc;
    rc = run_tts(cmd, say, wav);
    if (rc == 0) rc = read_wav(wav, &pcm, &n0, &rate);

    unlink(wav);
    rmdir(dir);
    if (rc != 0) { free(pcm); return -1; }

    if (resample_16k(pcm, n0, rate, &rs, &nn) != 0) { free(pcm); return -1; }
    free(pcm);

    /* One speech level whatever the voice, and the peaks of a synthetic voice (20 dB above it) held under 0.9 of
     * full scale by a limiter that sees them coming, as TailChaser's announcements (txlevel.h) */
    txlevel_speech(rs, nn, SR, TXLEVEL_SPEECH_DB);

    if (ckey[0]) cache_store(ckey, rs, nn);   /* 3) cache for next time */
    *out = rs;
    *n = nn;
    return 0;
}
