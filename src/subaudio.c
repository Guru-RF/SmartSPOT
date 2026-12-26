/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SmartSPOT — a short data frame under the voice: subaudio.h, docs/SUBAUDIO.md. */
#include "subaudio.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define TWO_PI 6.283185307179586476925

/* ---- what a frame says, as bits ---- */

/* 0 is no character (the end of a short callsign), 39 is one that the alphabet does not have. */
static const char ALPHABET[] = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-?";

uint64_t subaudio_call_pack(const char *call)
{
    uint64_t v = 0;
    size_t   len = call ? strlen(call) : 0;
    for (size_t i = 0; i < SUBAUDIO_CALL; i++) {
        char c = i < len ? call[i] : ' ';
        if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
        const char *at = c ? strchr(ALPHABET, c) : NULL;
        v = v * 40 + (uint64_t)(at ? at - ALPHABET : 39);
    }
    return v;
}

void subaudio_call_unpack(uint64_t v, char out[SUBAUDIO_CALL + 1])
{
    for (int i = SUBAUDIO_CALL - 1; i >= 0; i--) {
        out[i] = ALPHABET[v % 40];
        v /= 40;
    }
    int n = SUBAUDIO_CALL;
    while (n > 0 && out[n - 1] == ' ') n--;
    out[n] = '\0';
}

uint8_t subaudio_report(int s, int r)
{
    if (s < 0) s = 0;
    if (s > 15) s = 15;
    if (r < 0 || r > 5) r = 0;
    return (uint8_t)(r << 4 | s);
}

void subaudio_wire(const subaudio_info_t *in, subaudio_wire_t *out)
{
    memset(out, 0, sizeof *out);
    out->call = subaudio_call_pack(in->call);
    out->mode = in->mode & 7;
    out->flags = in->flags & 0xF;
    out->has_tg = in->has_tg && in->tg < ((uint32_t)1 << 24);
    out->tg = out->has_tg ? in->tg : 0;
    out->has_report = in->has_report;
    out->report = in->has_report ? in->report : 0;
    out->has_remote = in->remote[0] != '\0';
    out->remote = out->has_remote ? subaudio_call_pack(in->remote) : 0;
}

/* The check bits are what is left of the word, moved up by 11, when it is divided by x^11 + x^10 + x^6 + x^5 + x^4 +
 * x^2 + 1; the last bit makes the number of ones even. */
uint32_t subaudio_golay(unsigned word)
{
    uint32_t rest = (uint32_t)(word & 0xFFF) << 11;
    for (int i = 22; i >= 11; i--)
        if (rest >> i & 1)
            rest ^= (uint32_t)0xC75 << (i - 11);
    uint32_t code = (uint32_t)(word & 0xFFF) << 11 | rest, ones = 0;
    for (int i = 0; i < 23; i++) ones += code >> i & 1;
    return code << 1 | (ones & 1);
}

/* CRC-16/CCITT-FALSE: x^16 + x^12 + x^5 + 1, begun at 0xFFFF, the first bit of each byte first. */
static uint16_t crc16(const uint8_t *p, int n)
{
    uint16_t c = 0xFFFF;
    for (int i = 0; i < n; i++) {
        c ^= (uint16_t)(p[i] << 8);
        for (int b = 0; b < 8; b++)
            c = (uint16_t)(c & 0x8000 ? c << 1 ^ 0x1021 : c << 1);
    }
    return c;
}

static int put48(uint8_t *p, uint64_t v)
{
    for (int i = 0; i < 6; i++) p[i] = (uint8_t)(v >> (40 - 8 * i));
    return 6;
}

int subaudio_frame(const subaudio_wire_t *w, uint8_t dibit[SUBAUDIO_SYMS_MAX])
{
    static const uint8_t RUNIN[SUBAUDIO_RUNIN] = { 0, 3, 0, 3 };
    /* the header: version, mode, what follows the callsign, and the flags X F W P */
    unsigned head = (unsigned)SUBAUDIO_VERSION << 10 | (unsigned)(w->mode & 7) << 7 |
                    (unsigned)w->has_tg << 6 | (unsigned)w->has_report << 5 | (unsigned)w->has_remote << 4 |
                    (w->flags & 0xF);
    uint8_t  body[2 + 6 + 3 + 1 + 6 + 2 + 2] = { (uint8_t)(head >> 8), (uint8_t)head };
    int      n = 2;
    n += put48(body + n, w->call);
    if (w->has_tg) {
        body[n++] = (uint8_t)(w->tg >> 16);
        body[n++] = (uint8_t)(w->tg >> 8);
        body[n++] = (uint8_t)w->tg;
    }
    if (w->has_report) body[n++] = w->report;
    if (w->has_remote) n += put48(body + n, w->remote);
    uint16_t crc = crc16(body, n);
    body[n++] = (uint8_t)(crc >> 8);
    body[n++] = (uint8_t)crc;
    body[n] = body[n + 1] = 0;                  /* what fills the last word */

    /* the body without the two bytes of the header, which has a word of its own: twelve bits to a word */
    int      bits = (n - 2) * 8, words = (bits + 11) / 12;
    uint32_t code[SUBAUDIO_WORDS_MAX];
    for (int k = 0; k < words; k++) {
        unsigned v = 0;
        for (int b = 0; b < 12; b++) {
            int at = 16 + 12 * k + b;
            v = v << 1 | (body[at / 8] >> (7 - at % 8) & 1);
        }
        code[k] = subaudio_golay(v);
    }

    /* on the air: the header's word, then the first bit of every word of the body, the second of every word, ... */
    uint8_t  chan[24 * (1 + SUBAUDIO_WORDS_MAX)];
    int      m = 0;
    uint32_t h = subaudio_golay(head);
    for (int b = 23; b >= 0; b--) chan[m++] = h >> b & 1;
    for (int b = 23; b >= 0; b--)
        for (int k = 0; k < words; k++) chan[m++] = code[k] >> b & 1;

    /* ... each of them turned over, or not, by the next bit of a fixed sequence (x^9 + x^5 + 1, begun at all ones) */
    unsigned reg = 0x1FF;
    for (int i = 0; i < m; i++) {
        chan[i] ^= reg & 1;
        reg = reg >> 1 | ((reg ^ reg >> 5) & 1) << 8;
    }

    int s = 0;
    for (int i = 0; i < SUBAUDIO_RUNIN; i++) dibit[s++] = RUNIN[i];
    for (int i = SUBAUDIO_SYNC_SYMS - 1; i >= 0; i--) dibit[s++] = SUBAUDIO_SYNC >> (2 * i) & 3;
    for (int i = 0; i < m; i += 2) dibit[s++] = (uint8_t)(chan[i] << 1 | chan[i + 1]);
    return s;
}

/* ---- the frame as audio ---- */

/* The root raised cosine pulse, t in symbols. */
static double rrc(double t)
{
    const double a = SUBAUDIO_ROLLOFF, pi = TWO_PI / 2.0;
    if (fabs(t) < 1e-9)
        return 1.0 - a + 4.0 * a / pi;
    if (fabs(fabs(t) - 1.0 / (4.0 * a)) < 1e-9)
        return a / sqrt(2.0) * ((1.0 + 2.0 / pi) * sin(pi / (4.0 * a)) + (1.0 - 2.0 / pi) * cos(pi / (4.0 * a)));
    return (sin(pi * t * (1.0 - a)) + 4.0 * a * t * cos(pi * t * (1.0 + a))) / (pi * t * (1.0 - 16.0 * a * a * t * t));
}

bool subaudio_enc_init(subaudio_enc_t *e, int rate, float level_db)
{
    memset(e, 0, sizeof *e);
    /* 31.25 symbols a second: 4 * rate / 125 samples each, and that has to come out whole */
    if (rate < 8000 || rate > 48000 || (4L * rate) % 125)
        return false;
    e->rate = rate;
    e->sps = (int)(4L * rate / 125);
    int taps = SUBAUDIO_SPAN * e->sps + 1;
    e->pulse = malloc((size_t)taps * sizeof *e->pulse);
    if (!e->pulse)
        return false;
    for (int i = 0; i < taps; i++)
        e->pulse[i] = (float)rrc((double)i / e->sps - SUBAUDIO_SPAN / 2.0);
    /* the most the pulses of all symbols can add up to, whatever the symbols are */
    double most = 0.0;
    for (int p = 0; p < e->sps; p++) {
        double sum = 0.0;
        for (int i = p; i < taps; i += e->sps) sum += fabs(e->pulse[i]);
        if (sum > most) most = sum;
    }
    e->amp = 32768.0 * pow(10.0, (double)level_db / 20.0) * sqrt(2.0);
    e->peak = e->amp * most;
    e->step = TWO_PI * SUBAUDIO_CARRIER_HZ / rate;
    subaudio_enc_off(e);
    return true;
}

void subaudio_enc_free(subaudio_enc_t *e)
{
    free(e->pulse);
    e->pulse = NULL;
}

void subaudio_enc_peak(subaudio_enc_t *e, double peak)
{
    if (peak < 0.0) peak = 0.0;
    if (e->peak > 0.0 && peak < e->peak) {
        e->amp *= peak / e->peak;
        e->peak = peak;
    }
}

void subaudio_enc_off(subaudio_enc_t *e)
{
    e->nsym = 0;
    e->pos = 0;
    e->wait = (long)e->rate * SUBAUDIO_LEAD_MS / 1000;
}

static void begin(subaudio_enc_t *e, const subaudio_wire_t *now)
{
    uint8_t dibit[SUBAUDIO_SYMS_MAX];
    /* what a bit pair turns the carrier by, in eighths of a turn: 00 +1, 01 +3, 11 -3, 10 -1 */
    static const uint8_t TURN[4] = { 1, 3, 7, 5 };
    unsigned at = 0;
    e->nsym = subaudio_frame(now, dibit);
    for (int k = 0; k < e->nsym; k++) {
        at = (at + TURN[dibit[k]]) & 7;
        e->phase[k] = (uint8_t)at;
    }
    e->pos = 0;
    e->turn = 0.0;
    e->frames++;
}

int subaudio_enc_add(subaudio_enc_t *e, int16_t *pcm, int n, int stride, const subaudio_wire_t *now)
{
    static const double C8[8] = { 1, 0.70710678118654752, 0, -0.70710678118654752, -1, -0.70710678118654752, 0, 0.70710678118654752 };
    static const double S8[8] = { 0, 0.70710678118654752, 1, 0.70710678118654752, 0, -0.70710678118654752, -1, -0.70710678118654752 };
    int cut = 0;
    if (!e->pulse)
        return 0;
    const long span = (long)SUBAUDIO_SPAN * e->sps;
    for (int i = 0; i < n; i++) {
        if (!e->nsym) {
            if (e->wait > 0) { e->wait--; continue; }
            if (!now) continue;
            begin(e, now);
        }
        /* the symbols whose pulse reaches this sample: symbol k has its own from k * sps on, for `span` samples */
        long first = e->pos > span ? (e->pos - span + e->sps - 1) / e->sps : 0, last = e->pos / e->sps;
        if (last > e->nsym - 1) last = e->nsym - 1;
        double re = 0.0, im = 0.0;
        for (long k = first; k <= last; k++) {
            double h = e->pulse[e->pos - k * e->sps];
            re += h * C8[e->phase[k]];
            im += h * S8[e->phase[k]];
        }
        long v = pcm[(size_t)i * (size_t)stride] + lrint(e->amp * (re * cos(e->turn) - im * sin(e->turn)));
        e->turn += e->step;
        if (e->turn >= TWO_PI) e->turn -= TWO_PI;
        if (v > 32767 || v < -32768) cut++;
        pcm[(size_t)i * (size_t)stride] = (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
        if (++e->pos > (long)(e->nsym - 1) * e->sps + span) {  /* the last symbol's pulse is over */
            e->nsym = 0;
            e->wait = (long)e->rate * SUBAUDIO_GAP_MS / 1000;
        }
    }
    return cut;
}

/* ---- the voice, kept out of where the data is ----
 * The inverse Chebyshev high-pass in the s plane, for a stop band that ends at 1: zeros at j cos(theta), poles at
 * -sinh(a) sin(theta) + j cosh(a) cos(theta), theta = (2k - 1) pi / 2n, a = asinh(sqrt(10^(dB/10) - 1)) / n. Each
 * pair, moved to where the stop band ends here (the tangent, as emphasis.c has it), goes through the bilinear
 * transform. */
#define CLEAR_EDGE_HZ 300.0
#define CLEAR_DB      40.0

void subaudio_clear_init(subaudio_clear_t *c, int rate)
{
    const int    n = 2 * SUBAUDIO_CLEAR_SECTIONS;
    const double a = asinh(sqrt(pow(10.0, CLEAR_DB / 10.0) - 1.0)) / n;
    const double edge = tan(TWO_PI / 2.0 * CLEAR_EDGE_HZ / rate);
    for (int k = 0; k < SUBAUDIO_CLEAR_SECTIONS; k++) {
        double th = (2 * k + 1) * TWO_PI / (4.0 * n);
        double sg = edge * sinh(a) * sin(th), om = edge * cosh(a) * cos(th);
        double p = sg * sg + om * om, z = edge * cos(th) * edge * cos(th), norm = 1.0 / (1.0 + 2.0 * sg + p);
        c->sec[k] = (subaudio_sec_t){
            .b0 = (1.0 + z) * norm, .b1 = 2.0 * (z - 1.0) * norm,
            .a1 = 2.0 * (p - 1.0) * norm, .a2 = (1.0 - 2.0 * sg + p) * norm,
        };
    }
}

void subaudio_clear_run(subaudio_clear_t *c, int16_t *pcm, int n, int stride)
{
    for (int i = 0; i < n; i++, pcm += stride) {
        double x = *pcm;
        for (int k = 0; k < SUBAUDIO_CLEAR_SECTIONS; k++) {
            subaudio_sec_t *q = &c->sec[k];
            double y = q->b0 * x + q->z1;
            q->z1 = q->b1 * x - q->a1 * y + q->z2;
            q->z2 = q->b0 * x - q->a2 * y;
            x = y;
        }
        *pcm = (int16_t)(x > 32767.0 ? 32767 : x < -32768.0 ? -32768 : lrint(x));
    }
}

/* ---- a station's own frame ---- */

double subaudio_power_w(uint8_t power)
{
    static const double STEP[4] = { 0.01, 0.1, 1.0, 10.0 };
    return (power & 0x3F) * STEP[power >> 6];
}

const char *subaudio_type_name(uint8_t type)
{
    switch (type) {
    case 1:  return "PortaRF";
    case 2:  return "SmartSPOT";
    case 3:  return "RT-950 Pro (Ferrite)";
    default: return "";
    }
}

void subaudio_firmware(uint16_t firmware, char out[SUBAUDIO_FIRMWARE])
{
    out[0] = '\0';
    if (firmware)
        snprintf(out, SUBAUDIO_FIRMWARE, "%u.%u.%u", firmware >> 11 & 31u, firmware >> 6 & 31u, firmware & 63u);
}

double subaudio_degrees(int32_t v, int of)
{
    return (double)v * of / 8388608.0;          /* 2^23 */
}

/* The receiver of docs/SUBAUDIO.md, "Receiving it", for audio as it comes. 280 Hz goes down to 0, three running sums
 * keep 500 values a second of it, the transmitter's pulse goes over those, and each value is held against the one of
 * a symbol before. Where the last 16 of these turns are the sync word a frame may begin, and is read from there. A
 * voice looks like a sync word now and then, so several such places are followed at once. */
#define DEC_VALUES 500                                  /* a second */
#define DEC_SYM    16                                   /* of them in a symbol */
#define DEC_TAPS   (SUBAUDIO_SPAN * DEC_SYM + 1)
#define DEC_SYNC   (SUBAUDIO_SYNC_SYMS * DEC_SYM)
#define DEC_PLACES 8
#define DEC_FIT    0.70f                                /* how well the sync word has to fit: 1 is all of it, noise is near 0.25 */
#define DEC_MIX    1200                                 /* samples in seven turns of the carrier, at 48 kHz */

typedef struct { float re, im; } dec_iq_t;

typedef struct {                        /* a place where a frame may have begun */
    bool     on;
    unsigned at;                        /* the value that the sync word ends with */
    float    fit;
    dec_iq_t off;                       /* what every turn is off by */
    int      syms, words;               /* read since then; in the body */
    unsigned reg, head;                 /* the fixed sequence; the header's twelve bits */
    uint32_t code[1 + SUBAUDIO_WORDS_MAX];  /* the header and the body, 24 bits each */
    float    along;                     /* how far the turns went the way they were taken for, all together */
    int      mended;
} dec_place_t;

struct subaudio_dec {
    int      hop, mix_n;                /* samples to a value, and in the table of the carrier */
    int16_t  mix[DEC_MIX][2];
    float    scale, pulse[SUBAUDIO_SPAN * DEC_SYM / 2 + 1];     /* half of it, it is the same both ways */
    uint16_t mend[2048];                /* what is wrong with a word, by what is wrong with its check bits */
    bool     fed;
    struct {                            /* what came in: subaudio_dec_reset() */
        int         mix_at, wait, z_at;
        uint64_t    sum[2][3], was[2][3];
        dec_iq_t    z[2 * DEC_TAPS];    /* each value twice, so that the last DEC_TAPS of them always lie in a row */
        dec_iq_t    y[DEC_SYM], turn[DEC_SYNC];
        float       size[DEC_SYNC];     /* of the turns */
        unsigned    now;                /* values so far */
        dec_place_t next, place[DEC_PLACES];
    } in;
};

subaudio_dec_t *subaudio_dec_new(int rate)
{
    if (rate != 8000 && rate != 16000 && rate != 32000 && rate != 48000)
        return NULL;
    subaudio_dec_t *d = calloc(1, sizeof *d);
    if (!d)
        return NULL;
    d->hop = rate / DEC_VALUES;
    d->mix_n = rate / 40;
    for (int i = 0; i < d->mix_n; i++) {
        double turn = TWO_PI * SUBAUDIO_CARRIER_HZ * i / rate;
        d->mix[i][0] = (int16_t)lrint(16384.0 * cos(turn));
        d->mix[i][1] = (int16_t)lrint(-16384.0 * sin(turn));
    }
    d->scale = (float)(1.0 / (16384.0 * d->hop * d->hop * d->hop * DEC_SYM));
    for (int i = 0; i <= SUBAUDIO_SPAN * DEC_SYM / 2; i++)
        d->pulse[i] = (float)rrc((double)i / DEC_SYM - SUBAUDIO_SPAN / 2.0);
    /* Up to three wrong bits of the first 23 leave check bits that no other three or fewer do, and there are no more
     * than these 2048 (it is a perfect code). one[]: what one wrong bit leaves, and what it changes in the word. */
    uint16_t one[23][2];
    for (int b = 0; b < 23; b++) {
        one[b][0] = (uint16_t)(b < 11 ? 1u << b : subaudio_golay(1u << (b - 11)) >> 1 & 0x7FF);
        one[b][1] = (uint16_t)(b < 11 ? 0 : 1u << (b - 11));
    }
    for (int i = 0; i < 23; i++) {
        d->mend[one[i][0]] = one[i][1];
        for (int j = 0; j < i; j++) {
            d->mend[one[i][0] ^ one[j][0]] = one[i][1] ^ one[j][1];
            for (int k = 0; k < j; k++)
                d->mend[one[i][0] ^ one[j][0] ^ one[k][0]] = one[i][1] ^ one[j][1] ^ one[k][1];
        }
    }
    d->fed = true;
    subaudio_dec_reset(d);
    return d;
}

void subaudio_dec_free(subaudio_dec_t *d)
{
    free(d);
}

void subaudio_dec_reset(subaudio_dec_t *d)
{
    if (!d->fed)
        return;
    memset(&d->in, 0, sizeof d->in);
    d->in.wait = d->hop;
    d->fed = false;
}

/* The word whose 24 bits are nearest to these; -1: more than three of them are wrong. */
static int dec_word(const subaudio_dec_t *d, uint32_t got, int *mended)
{
    unsigned w = got >> 12 & 0xFFF;
    w ^= d->mend[(subaudio_golay(w) ^ got) >> 1 & 0x7FF];
    int wrong = 0;
    for (uint32_t x = subaudio_golay(w) ^ got; x; x &= x - 1) wrong++;
    if (wrong > 3)
        return -1;
    *mended += wrong;
    return (int)w;
}

/* All of a frame is there. */
static bool dec_frame(const subaudio_dec_t *d, dec_place_t *p, subaudio_heard_t *out)
{
    /* the header as two bytes, as the CRC has it; then the body, whose last two are the CRC */
    uint8_t body[2 + SUBAUDIO_WORDS_MAX * 3 / 2] = { (uint8_t)(p->head >> 8), (uint8_t)p->head };
    int     len = p->words * 3 / 2;
    for (int k = 0; k < p->words; k++) {
        int      w = dec_word(d, p->code[1 + k], &p->mended);
        uint8_t *to = body + 2 + k * 3 / 2;
        if (w < 0)
            return false;
        if (k & 1) { to[0] |= (uint8_t)(w >> 8); to[1] = (uint8_t)w; }
        else       { to[0] = (uint8_t)(w >> 4); to[1] = (uint8_t)(w << 4); }
    }
    if (crc16(body, len) != (body[len] << 8 | body[len + 1]))
        return false;

    const uint8_t   *b = body + 2;
    subaudio_heard_t h = { .kind = (uint8_t)(p->head >> 7 & 7), .mended = p->mended };
    uint64_t         call = 0;
    for (int i = 0; i < 6; i++) call = call << 8 | b[i];
    subaudio_call_unpack(call, h.call);
    if (!h.call[0])
        return false;                           /* it names nobody */
    if (h.kind == SUBAUDIO_ABOUT) {             /* a longer one than eight words has more: nobody has said yet what */
        h.power = b[6] & 0x3F ? b[6] : 0;
        if (p->words >= 8) {
            h.type = b[7];
            h.firmware = (uint16_t)(b[8] << 8 | b[9]);
        }
    } else if (h.kind == SUBAUDIO_WHERE && p->words == 10) {
        h.lat = (int32_t)(b[6] << 16 | b[7] << 8 | b[8]);
        h.lon = (int32_t)(b[9] << 16 | b[10] << 8 | b[11]);
        if (h.lat & 0x800000) h.lat -= 0x1000000;
        if (h.lon & 0x800000) h.lon -= 0x1000000;
        if (!h.lat && !h.lon)
            return false;                       /* what a GPS receiver says that does not know */
        h.ambiguity = (uint8_t)((b[12] & 7) > 4 ? 4 : b[12] & 7);
    } else {
        return false;                           /* a good frame of a format to come */
    }
    /* a turn is as long as the square of the signal's RMS, by two */
    h.level_db = (float)(10.0 * log10(sqrt(2.0) * p->along / p->syms / (32768.0 * 32768.0) + 1e-12));
    *out = h;
    return true;
}

/* The next symbol of the frame at p. True when it was the last one, and the frame is good. */
static bool dec_symbol(const subaudio_dec_t *d, dec_place_t *p, dec_iq_t t, subaudio_heard_t *out)
{
    float re = t.re * p->off.re + t.im * p->off.im, im = t.im * p->off.re - t.re * p->off.im;
    /* 00 is a turn by +45 degrees, 01 +135, 11 -135, 10 -45: the first bit is above or below, the second right or left */
    for (int b = 0; b < 2; b++) {
        int bit = 2 * p->syms + b, w = bit < 24 ? 0 : 1 + (bit - 24) % p->words;
        p->code[w] = p->code[w] << 1 | ((b ? re < 0.0f : im < 0.0f) ^ (p->reg & 1));
        p->reg = p->reg >> 1 | ((p->reg ^ p->reg >> 5) & 1) << 8;
    }
    p->along += fabsf(re) + fabsf(im);
    p->syms++;
    if (p->syms == 12) {
        int head = dec_word(d, p->code[0], &p->mended);
        if (head < 0 || head >> 10 != SUBAUDIO_V_STATION) {
            p->on = false;                      /* no frame at all, or that of a node: it names the node, and no station */
            return false;
        }
        p->head = (unsigned)head;
        p->words = 6 + 2 * (head >> 5 & 3);
    }
    if (p->syms < 12 * (1 + p->words))
        return false;
    p->on = false;
    return dec_frame(d, p, out);
}

/* The next of the 500 values a second. */
static bool dec_value(subaudio_dec_t *d, dec_iq_t v, subaudio_heard_t *out)
{
    enum { HALF = DEC_TAPS / 2 };
    unsigned now = d->in.now++;

    /* the pulse, over the last twelve symbols */
    d->in.z[d->in.z_at] = d->in.z[d->in.z_at + DEC_TAPS] = v;
    d->in.z_at = (d->in.z_at + 1) % DEC_TAPS;
    const dec_iq_t *z = d->in.z + d->in.z_at;
    dec_iq_t        y = { z[HALF].re * d->pulse[HALF], z[HALF].im * d->pulse[HALF] };
    for (int i = 0; i < HALF; i++) {
        y.re += (z[i].re + z[DEC_TAPS - 1 - i].re) * d->pulse[i];
        y.im += (z[i].im + z[DEC_TAPS - 1 - i].im) * d->pulse[i];
    }

    /* what a symbol has turned the carrier by */
    dec_iq_t was = d->in.y[now % DEC_SYM], t = { y.re * was.re + y.im * was.im, y.im * was.re - y.re * was.im };
    d->in.y[now % DEC_SYM] = y;
    d->in.turn[now % DEC_SYNC] = t;
    d->in.size[now % DEC_SYNC] = hypotf(t.re, t.im);

    for (int i = 0; i < DEC_PLACES; i++) {
        dec_place_t *p = &d->in.place[i];
        if (p->on && now != p->at && (now - p->at) % DEC_SYM == 0 && dec_symbol(d, p, t, out)) {
            for (int k = 0; k < DEC_PLACES; k++) d->in.place[k].on = false;     /* nothing else began under it */
            d->in.next.on = false;
            return true;
        }
    }

    /* the sync word, if this is the end of it */
    dec_iq_t s = { 0.0f, 0.0f };
    float    all = 0.0f;
    for (int i = 0; i < SUBAUDIO_SYNC_SYMS; i++) {
        unsigned at = (now - (unsigned)(DEC_SYM * (SUBAUDIO_SYNC_SYMS - 1 - i))) % DEC_SYNC;
        unsigned dibit = SUBAUDIO_SYNC >> (2 * (SUBAUDIO_SYNC_SYMS - 1 - i)) & 3;
        float    re = dibit & 1 ? -1.0f : 1.0f, im = dibit & 2 ? -1.0f : 1.0f;
        s.re += d->in.turn[at].re * re + d->in.turn[at].im * im;
        s.im += d->in.turn[at].im * re - d->in.turn[at].re * im;
        all  += d->in.size[at];
    }
    float len = hypotf(s.re, s.im), fit = all > 0.0f ? len / (all * 1.41421356f) : 0.0f;
    if (fit > DEC_FIT && (!d->in.next.on || fit > d->in.next.fit)) {
        d->in.next = (dec_place_t){ .on = true, .at = now, .fit = fit, .off = { s.re / len, s.im / len }, .reg = 0x1FF };
    } else if (d->in.next.on && now - d->in.next.at >= DEC_SYM / 2) {
        /* it fits nowhere better near there: followed from now on, before the first symbol after it is due */
        dec_place_t *to = &d->in.place[0];
        for (int i = 1; i < DEC_PLACES && to->on; i++)
            if (!d->in.place[i].on || d->in.place[i].fit < to->fit) to = &d->in.place[i];
        if (!to->on || to->fit < d->in.next.fit)
            *to = d->in.next;
        d->in.next.on = false;
    }
    return false;
}

bool subaudio_dec_run(subaudio_dec_t *d, const int16_t *pcm, int n, int stride, subaudio_heard_t *out)
{
    bool got = false;
    if (n > 0)
        d->fed = true;
    for (int i = 0; i < n; i++, pcm += stride) {
        /* whole numbers that may go round: what is taken off below comes out exact, however long this has run */
        for (int k = 0; k < 2; k++) {
            uint64_t *sum = d->in.sum[k];
            sum[0] += (uint64_t)((int64_t)*pcm * d->mix[d->in.mix_at][k]);
            sum[1] += sum[0];
            sum[2] += sum[1];
        }
        if (++d->in.mix_at == d->mix_n) d->in.mix_at = 0;
        if (--d->in.wait)
            continue;
        d->in.wait = d->hop;
        float v[2];
        for (int k = 0; k < 2; k++) {
            uint64_t x = d->in.sum[k][2];
            for (int j = 0; j < 3; j++) {
                uint64_t was = d->in.was[k][j];
                d->in.was[k][j] = x;
                x -= was;
            }
            v[k] = (float)(int64_t)x * d->scale;
        }
        if (dec_value(d, (dec_iq_t){ v[0], v[1] }, out))
            got = true;
    }
    return got;
}
