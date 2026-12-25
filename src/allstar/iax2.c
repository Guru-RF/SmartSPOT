/* iax2.c — IAX2 frame + IE primitives (see iax2.h). */
#include "iax2.h"

#include <string.h>
#include <stdio.h>
#include <arpa/inet.h>
#include <openssl/evp.h>

/* Unaligned-safe network-order reads (IE values sit at arbitrary offsets). */
static uint16_t rd16(const uint8_t *p) { uint16_t v; memcpy(&v, p, 2); return ntohs(v); }
static uint32_t rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return ntohl(v); }

int iax_full_hdr(uint8_t *buf, uint16_t scall, uint16_t dcall, uint32_t ts,
                 uint8_t oseq, uint8_t iseq, uint8_t ftype, uint8_t sub, int cbit)
{
    uint16_t s = htons(0x8000 | (scall & 0x7FFF));   /* F bit set */
    uint16_t d = htons(dcall & 0x7FFF);              /* R bit clear */
    uint32_t t = htonl(ts);
    memcpy(buf + 0, &s, 2);
    memcpy(buf + 2, &d, 2);
    memcpy(buf + 4, &t, 4);
    buf[8]  = oseq;
    buf[9]  = iseq;
    buf[10] = ftype;
    buf[11] = (cbit ? 0x80 : 0) | (sub & 0x7F);
    return 12;
}

int iax_mini_hdr(uint8_t *buf, uint16_t scall, uint16_t ts16)
{
    uint16_t s = htons(scall & 0x7FFF);   /* F bit clear => mini frame */
    uint16_t t = htons(ts16);
    memcpy(buf + 0, &s, 2);
    memcpy(buf + 2, &t, 2);
    return 4;
}

void iax_set_retransmit(uint8_t *buf)
{
    buf[2] |= 0x80;   /* R bit = high bit of the dcall word */
}

int iax_ie_raw(uint8_t *buf, int len, int cap, uint8_t type, const void *v, uint8_t vlen)
{
    if (len < 0 || len + 2 + (int)vlen > cap)   /* reject a propagated -1 too */
        return -1;
    buf[len++] = type;
    buf[len++] = vlen;
    if (vlen) { memcpy(buf + len, v, vlen); len += vlen; }
    return len;
}

int iax_ie_str(uint8_t *buf, int len, int cap, uint8_t type, const char *s)
{
    size_t n = strlen(s);
    if (n > 255) n = 255;
    return iax_ie_raw(buf, len, cap, type, s, (uint8_t)n);
}

int iax_ie_u16(uint8_t *buf, int len, int cap, uint8_t type, uint16_t v)
{
    uint16_t n = htons(v);
    return iax_ie_raw(buf, len, cap, type, &n, 2);
}

int iax_ie_u32(uint8_t *buf, int len, int cap, uint8_t type, uint32_t v)
{
    uint32_t n = htonl(v);
    return iax_ie_raw(buf, len, cap, type, &n, 4);
}

int iax_parse(const uint8_t *pkt, int len, iax_frame_t *f)
{
    if (len < 4) return -1;
    memset(f, 0, sizeof *f);
    uint16_t w0 = rd16(pkt + 0);
    if (w0 & 0x8000) {
        /* full frame */
        if (len < 12) return -1;
        uint16_t w1 = rd16(pkt + 2);
        f->is_full    = 1;
        f->scall      = w0 & 0x7FFF;
        f->retransmit = (w1 & 0x8000) ? 1 : 0;
        f->dcall      = w1 & 0x7FFF;
        f->ts         = rd32(pkt + 4);
        f->oseq       = pkt[8];
        f->iseq       = pkt[9];
        f->ftype      = pkt[10];
        f->cbit       = (pkt[11] & 0x80) ? 1 : 0;
        f->sub        = pkt[11] & 0x7F;
        f->body       = pkt + 12;
        f->body_len   = len - 12;
    } else {
        /* mini (audio) frame: scall + 16-bit ts + payload */
        f->is_full  = 0;
        f->scall    = w0 & 0x7FFF;
        f->ts       = rd16(pkt + 2);
        f->body     = pkt + 4;
        f->body_len = len - 4;
    }
    return 0;
}

static void copy_str(char *dst, size_t cap, const uint8_t *v, uint8_t ln)
{
    size_t n = ln < cap - 1 ? ln : cap - 1;
    memcpy(dst, v, n);
    dst[n] = '\0';
}

void iax_parse_ies(const uint8_t *body, int body_len, iax_ies_t *out)
{
    memset(out, 0, sizeof *out);
    for (int i = 0; i + 2 <= body_len; ) {
        uint8_t ty = body[i], ln = body[i + 1];
        if (i + 2 + ln > body_len) break;
        const uint8_t *v = body + i + 2;
        switch (ty) {
        case IE_AUTHMETHODS:
            if (ln >= 2) { out->have_authmethods = 1; out->authmethods = rd16(v); }
            break;
        case IE_CHALLENGE:
            out->have_challenge = 1; copy_str(out->challenge, sizeof out->challenge, v, ln); break;
        case IE_USERNAME:
            out->have_username = 1; copy_str(out->username, sizeof out->username, v, ln); break;
        case IE_FORMAT:
            if (ln >= 4) { out->have_format = 1; out->format = rd32(v); }
            break;
        case IE_CAPABILITY:
            if (ln >= 4) { out->have_capability = 1; out->capability = rd32(v); }
            break;
        case IE_REFRESH:
            if (ln >= 2) { out->have_refresh = 1; out->refresh = rd16(v); }
            break;
        case IE_CAUSE:
            out->have_cause = 1; copy_str(out->cause, sizeof out->cause, v, ln); break;
        case IE_CAUSECODE:
            if (ln >= 1) { out->have_causecode = 1; out->causecode = v[0]; }
            break;
        case IE_CALLTOKEN_IE:
            out->have_calltoken = 1;
            out->calltoken_len = ln;   /* ln is uint8 (<=255), fits calltoken[256] */
            memcpy(out->calltoken, v, (size_t)ln);
            break;
        case IE_APPARENT_ADDR:
            if (ln >= 8) {   /* sockaddr_in: family(2) port(2,net) addr(4,net) ... */
                out->have_apparent = 1;
                out->apparent_port = rd16(v + 2);
                memcpy(out->apparent_ip, v + 4, 4);
            }
            break;
        default: break;
        }
        i += 2 + ln;
    }
}

void iax_md5_response(const char *challenge, const char *secret, char out[33])
{
    unsigned char dig[16];
    unsigned int  dl = 0;
    EVP_MD_CTX *c = EVP_MD_CTX_new();
    if (c && EVP_DigestInit_ex(c, EVP_md5(), NULL) &&
        EVP_DigestUpdate(c, challenge, strlen(challenge)) &&
        EVP_DigestUpdate(c, secret, strlen(secret)) &&
        EVP_DigestFinal_ex(c, dig, &dl) && dl == 16) {
        for (int i = 0; i < 16; i++)
            sprintf(out + i * 2, "%02x", dig[i]);
        out[32] = '\0';
    } else {
        out[0] = '\0';
    }
    if (c) EVP_MD_CTX_free(c);
}
