/*
 * iax2.h — IAX2 (RFC 5456) frame + IE primitives for the AllStarLink client.
 *
 * Pure, stateless helpers: build/parse full frames, append/parse IEs, compute
 * the MD5 challenge response, and build mini (audio) frames. The reliable-frame
 * state machine, call setup and the audio bridge live in allstar.c.
 *
 * Validated against the live ASL registration server (see tools/iax_reg_test.c).
 */
#ifndef AH_ALLSTAR_IAX2_H
#define AH_ALLSTAR_IAX2_H

#include <stdint.h>
#include <stddef.h>

#define IAX_PROTO_VERSION 2

/* Frame types (byte 10 of a full frame). */
enum {
    IAX_FT_DTMF    = 1,
    IAX_FT_VOICE   = 2,
    IAX_FT_VIDEO   = 3,
    IAX_FT_CONTROL = 4,
    IAX_FT_NULL    = 5,
    IAX_FT_IAX     = 6,
    IAX_FT_TEXT    = 7,
    IAX_FT_CNG     = 10,
};

/* IAX control subclasses (frame type IAX_FT_IAX). */
enum {
    IAX_NEW      = 1,
    IAX_PING     = 2,
    IAX_PONG     = 3,
    IAX_ACK      = 4,
    IAX_HANGUP   = 5,
    IAX_REJECT   = 6,
    IAX_ACCEPT   = 7,
    IAX_AUTHREQ  = 8,
    IAX_AUTHREP  = 9,
    IAX_INVAL    = 10,
    IAX_LAGRQ    = 11,
    IAX_LAGRP    = 12,
    IAX_REGREQ   = 13,
    IAX_REGAUTH  = 14,
    IAX_REGACK   = 15,
    IAX_REGREJ   = 16,
    IAX_REGREL   = 17,
    IAX_VNAK     = 18,
    IAX_TXCNT    = 22,
    IAX_TXACC    = 23,
    IAX_POKE     = 30,
    IAX_CALLTOKEN = 40,
};

/* Call-control subclasses (frame type IAX_FT_CONTROL). */
enum {
    IAX_CTL_HANGUP     = 1,
    IAX_CTL_RINGING    = 3,
    IAX_CTL_ANSWER     = 4,
    IAX_CTL_BUSY       = 5,
    IAX_CTL_CONGESTION = 8,
    IAX_CTL_STOPSOUNDS = 255,
};

/* Information Element types. */
enum {
    IE_CALLED_NUMBER  = 1,
    IE_CALLING_NUMBER = 2,
    IE_CALLING_ANI    = 3,
    IE_CALLING_NAME   = 4,
    IE_CALLED_CONTEXT = 5,
    IE_USERNAME       = 6,
    IE_PASSWORD       = 7,
    IE_CAPABILITY     = 8,
    IE_FORMAT         = 9,
    IE_LANGUAGE       = 10,
    IE_VERSION        = 11,
    IE_ADSICPE        = 12,
    IE_DNID           = 13,
    IE_AUTHMETHODS    = 14,
    IE_CHALLENGE      = 15,
    IE_MD5RESULT      = 16,
    IE_RSARESULT      = 17,
    IE_APPARENT_ADDR  = 18,
    IE_REFRESH        = 19,
    IE_DPSTATUS       = 20,
    IE_CALLNO         = 21,
    IE_CAUSE          = 22,
    IE_DATETIME       = 31,
    IE_CAUSECODE      = 42,
    IE_CALLTOKEN_IE   = 54,
};

/* Auth-method bits (AUTHMETHODS / authmethods IE). */
enum { IAX_AUTH_PLAINTEXT = 1, IAX_AUTH_MD5 = 2, IAX_AUTH_RSA = 4 };

/* Media format bits (CAPABILITY / FORMAT / voice subclass). */
enum {
    IAX_FMT_GSM       = 0x00000002,
    IAX_FMT_ULAW      = 0x00000004,
    IAX_FMT_ALAW      = 0x00000008,
    IAX_FMT_G726_AAL2 = 0x00000010,   /* G.726-32 ADPCM, AAL2 packing */
    IAX_FMT_SLIN      = 0x00000040,
};

/* ---- frame build ---- */

/* Build a 12-byte full-frame header into buf. cbit!=0 sets the subclass
 * "compressed" bit (subclass = 2^value); for our subclasses cbit is 0. Ret 12. */
int iax_full_hdr(uint8_t *buf, uint16_t scall, uint16_t dcall, uint32_t ts,
                 uint8_t oseq, uint8_t iseq, uint8_t ftype, uint8_t sub, int cbit);

/* Build a 4-byte mini-frame header (audio): scall (F=0) + low-16 timestamp. */
int iax_mini_hdr(uint8_t *buf, uint16_t scall, uint16_t ts16);

/* Set the R (retransmit) bit on an already-built full frame (RFC 5456). */
void iax_set_retransmit(uint8_t *buf);

/* Append a TLV IE to buf[len..cap). Return the new length, or -1 on overflow. */
int iax_ie_raw(uint8_t *buf, int len, int cap, uint8_t type, const void *v, uint8_t vlen);
int iax_ie_str(uint8_t *buf, int len, int cap, uint8_t type, const char *s);
int iax_ie_u16(uint8_t *buf, int len, int cap, uint8_t type, uint16_t v);
int iax_ie_u32(uint8_t *buf, int len, int cap, uint8_t type, uint32_t v);

/* ---- frame parse ---- */

typedef struct {
    int       is_full;     /* F bit set => full frame; else mini (audio) */
    int       retransmit;  /* R bit on the dcall word (full frames)      */
    int       cbit;        /* subclass compressed bit                    */
    uint16_t  scall;       /* source call number (15-bit)                */
    uint16_t  dcall;       /* dest call number   (15-bit, full frames)   */
    uint32_t  ts;          /* timestamp (full) or 16-bit ts (mini)       */
    uint8_t   oseq, iseq;  /* full frames only                           */
    uint8_t   ftype;       /* full frames only                           */
    uint8_t   sub;         /* subclass (full) — masked to 7 bits         */
    const uint8_t *body;   /* IEs (full) or audio payload (mini)         */
    int       body_len;
} iax_frame_t;

/* Parse a received datagram. Returns 0 on success, -1 if too short. */
int iax_parse(const uint8_t *pkt, int len, iax_frame_t *f);

/* Information elements pulled from a full frame body. Strings are NUL-terminated. */
typedef struct {
    int      have_authmethods; uint16_t authmethods;
    int      have_challenge;   char     challenge[256];
    int      have_username;    char     username[80];
    int      have_format;      uint32_t format;
    int      have_capability;  uint32_t capability;
    int      have_refresh;     uint16_t refresh;
    int      have_cause;       char     cause[160];
    int      have_causecode;   uint8_t  causecode;
    int      have_calltoken;   uint8_t  calltoken[256]; int calltoken_len; /* opaque, echo verbatim */
    int      have_apparent;    uint8_t  apparent_ip[4]; uint16_t apparent_port; /* server's view of us */
} iax_ies_t;

void iax_parse_ies(const uint8_t *body, int body_len, iax_ies_t *out);

/* MD5(challenge || secret) as 33-byte lowercase hex (32 chars + NUL). */
void iax_md5_response(const char *challenge, const char *secret, char out[33]);

#endif /* AH_ALLSTAR_IAX2_H */
