/*
 * ysf_proto.h — YSF (Yaesu System Fusion / C4FM) reflector protocol client
 * (UDP, port 42000). The gateway side of the YSFReflector protocol used by
 * pa7lim/g4klx reflectors. Structurally a sibling of dcs.c (D-STAR):
 *
 *   link/keep: C->R 14-byte "YSFP" + 10-char node callsign (every 5 s);
 *              R->C 14-byte "YSFP" echo confirms the link / keepalive.
 *   voice:     155-byte "YSFD" datagram = tag + SRC + DEST + control + 120-byte
 *              C4FM frame (the FICH carries the DG-ID / talkgroup).
 *   close:     C->R 14-byte "YSFU" + callsign.
 *
 * Callsign fields on the wire are EXACTLY 10 bytes, ASCII upper, SPACE-padded.
 * The C4FM frame parse/build (FICH + AMBE+2 VCH FEC) lives in ysf_frame.c.
 */
#ifndef SMARTSPOT_YSF_PROTO_H
#define SMARTSPOT_YSF_PROTO_H

#include <stddef.h>
#include <stdint.h>

#define YSF_PORT       42000
#define YSF_FRAME_LEN  155   /* a YSFD datagram                         */
#define YSF_C4FM_LEN   120   /* the C4FM frame inside YSFD ([35..154])  */
#define YSF_CALL_LEN   10    /* on-wire callsign field width            */

typedef struct {
    char callsign[16];   /* node callsign (<=10 chars used, space-padded on wire) */
    char host[128];      /* reflector host or IP                                  */
    int  port;           /* UDP port (default 42000)                              */
} ysf_proto_config_t;

typedef enum {
    YSF_NONE = 0,   /* nothing within the timeout                  */
    YSF_POLL,       /* reflector YSFP echo (link confirm/keepalive) */
    YSF_DATA,       /* 155-byte YSFD copied to caller              */
    YSF_OTHER,
    YSF_ERR,
} ysf_proto_event_t;

typedef struct ysf_proto ysf_proto_t;

/* Create a client + UDP socket and resolve the reflector. NULL on failure. */
ysf_proto_t *ysf_proto_open(const ysf_proto_config_t *cfg);
void         ysf_proto_close(ysf_proto_t *h);

int ysf_proto_link(ysf_proto_t *h);    /* send YSFP, wait (~6 s) for the echo; 0/-1 */
int ysf_proto_poll(ysf_proto_t *h);    /* send a YSFP keepalive (~every 5 s)        */
int ysf_proto_unlink(ysf_proto_t *h);  /* send YSFU x3 (no reply expected)          */

/* Send a YSFO options packet ("YSFO" + 10-byte callsign + 36-byte option string,
 * space-padded). On pa7lim/pYSFReflector reflectors the option string is the
 * DG-ID number as text ("21") that selects which ROOM the reflector relays to
 * us; (re)sending it switches rooms live (this is what OpenSpot/BlueDV do and
 * Pi-Star/MMDVMHost don't). The reflector defaults to WORLD until this is sent. */
int ysf_proto_set_options(ysf_proto_t *h, const char *opts);

/* Wait up to timeout_ms for one datagram and classify it. For YSF_DATA the raw
 * 155-byte frame is copied into `frame` (cap bytes) and *flen set. */
ysf_proto_event_t ysf_proto_recv(ysf_proto_t *h, int timeout_ms,
                                 uint8_t *frame, size_t cap, size_t *flen);

/* Build + send one 155-byte YSFD carrying a 120-byte C4FM frame (TX, stage 3).
 * src/dst are base callsigns (space-padded to 10); `last` sets the end bit and
 * bumps the running 7-bit frame counter. The DG-ID lives in the C4FM FICH. */
int ysf_proto_send_dv(ysf_proto_t *h, const uint8_t c4fm[YSF_C4FM_LEN],
                      const char *src_call, const char *dst_call, int last);

/* Accessors for a received 155-byte YSFD frame. */
const uint8_t *ysf_frame_tag(const uint8_t *f);    /* &f[4], 10-byte stream tag   */
int            ysf_frame_is_last(const uint8_t *f);/* f[34] & 0x01                */
int            ysf_frame_count(const uint8_t *f);  /* (f[34]>>1) & 0x7F           */
const uint8_t *ysf_frame_c4fm(const uint8_t *f);   /* &f[35], 120 bytes           */
void           ysf_frame_src(const uint8_t *f, char out[11]);  /* SRC, trimmed    */

#endif /* SMARTSPOT_YSF_PROTO_H */
