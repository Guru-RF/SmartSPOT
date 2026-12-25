/*
 * iax_reg_test.c — standalone IAX2 registration probe (AllStarLink Phase B).
 *
 * Validates the IAX2 full-frame format + the MD5 registration handshake against
 * the public AllStarLink registration server, before the real client is built.
 *
 *   REGREQ(username,refresh) -> REGAUTH(authmethods,challenge)
 *     -> REGREQ(username,md5result,refresh) -> REGACK | REGREJ
 *
 *   cc -O2 -o iax_reg_test iax_reg_test.c -lcrypto
 *   ./iax_reg_test <host> <port> <node> <secret>
 *
 * Self-contained: BSD sockets + OpenSSL MD5 only.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <time.h>
#include <errno.h>
#include <netdb.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <openssl/md5.h>

/* IAX2 frame types / subclasses (RFC 5456) */
#define IAX_PROTO_VERSION 2
#define FT_IAX            0x06
#define SC_NEW    1
#define SC_PING   2
#define SC_PONG   3
#define SC_ACK    4
#define SC_HANGUP 5
#define SC_REJECT 6
#define SC_AUTHREQ 8
#define SC_AUTHREP 9
#define SC_INVAL  10
#define SC_REGREQ  13
#define SC_REGAUTH 14
#define SC_REGACK  15
#define SC_REGREJ  16

/* Information Elements */
#define IE_USERNAME   6
#define IE_PASSWORD   7
#define IE_AUTHMETHODS 14
#define IE_CHALLENGE  15
#define IE_MD5RESULT  16
#define IE_APPARENT_ADDR 18
#define IE_REFRESH    19
#define IE_CAUSE      22
#define IE_CALLED_NUMBER 1
#define IE_VERSION    11

#define AUTH_PLAINTEXT 1
#define AUTH_MD5       2
#define AUTH_RSA       4

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* Append a TLV IE.  Returns new length. */
static int ie_add(uint8_t *buf, int len, uint8_t type, const void *val, uint8_t vlen)
{
    buf[len++] = type;
    buf[len++] = vlen;
    if (vlen) { memcpy(buf + len, val, vlen); len += vlen; }
    return len;
}

/* Build a full-frame header (12 bytes) into buf.  Returns 12. */
static int frame_hdr(uint8_t *buf, uint16_t scall, uint16_t dcall, uint32_t ts,
                     uint8_t oseq, uint8_t iseq, uint8_t ftype, uint8_t sub)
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
    buf[11] = sub & 0x7F;        /* C bit clear for control subclasses */
    return 12;
}

static const char *sub_name(uint8_t s)
{
    switch (s) {
    case SC_ACK: return "ACK"; case SC_PING: return "PING"; case SC_PONG: return "PONG";
    case SC_REGREQ: return "REGREQ"; case SC_REGAUTH: return "REGAUTH";
    case SC_REGACK: return "REGACK"; case SC_REGREJ: return "REGREJ";
    case SC_REJECT: return "REJECT"; case SC_INVAL: return "INVAL";
    case SC_HANGUP: return "HANGUP"; case SC_AUTHREQ: return "AUTHREQ";
    default: return "?";
    }
}

int main(int argc, char **argv)
{
    const char *host   = argc > 1 ? argv[1] : "register.allstarlink.org";
    const char *port   = argc > 2 ? argv[2] : "4569";
    const char *node   = argc > 3 ? argv[3] : "68375";
    const char *secret = argc > 4 ? argv[4] : "";

    printf("IAX2 reg probe: node=%s -> %s:%s\n", node, host, port);

    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_DGRAM }, *res;
    int gerr = getaddrinfo(host, port, &hints, &res);
    if (gerr) { fprintf(stderr, "resolve %s: %s\n", host, gai_strerror(gerr)); return 1; }
    char ipstr[64];
    inet_ntop(AF_INET, &((struct sockaddr_in *)res->ai_addr)->sin_addr, ipstr, sizeof ipstr);
    printf("resolved %s -> %s\n", host, ipstr);

    int s = socket(res->ai_family, res->ai_socktype, 0);
    if (s < 0 || connect(s, res->ai_addr, res->ai_addrlen) < 0) {
        perror("socket/connect"); return 1;
    }

    const uint16_t scall = 1;       /* our source call number */
    uint16_t dcall = 0;             /* server assigns it in REGAUTH */
    uint8_t  oseq = 0, iseq = 0;
    uint64_t t0 = now_ms();

    /* ---- 1) REGREQ (username, refresh) ---- */
    uint8_t pkt[512];
    int n = frame_hdr(pkt, scall, dcall, 0, oseq, iseq, FT_IAX, SC_REGREQ);
    n = ie_add(pkt, n, IE_USERNAME, node, (uint8_t)strlen(node));
    uint16_t refresh = htons(60);
    n = ie_add(pkt, n, IE_REFRESH, &refresh, 2);
    if (send(s, pkt, n, 0) < 0) { perror("send REGREQ"); return 1; }
    oseq++;
    printf("-> REGREQ (%d bytes), oseq now %u\n", n, oseq);

    /* ---- receive loop ---- */
    char challenge[256] = "";
    int registered = 0, sent_md5 = 0;
    for (int iter = 0; iter < 12 && !registered; iter++) {
        struct timeval tv = { .tv_sec = 3, .tv_usec = 0 };
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        uint8_t rx[1500];
        ssize_t r = recv(s, rx, sizeof rx, 0);
        if (r < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                printf("   (timeout, retransmitting last full frame)\n");
                /* retransmit REGREQ/MD5 with R bit by resending */
                send(s, pkt, n, 0);
                continue;
            }
            perror("recv"); break;
        }
        if (r < 12) { printf("<- short frame %zd\n", r); continue; }
        if (!(rx[0] & 0x80)) { printf("<- mini frame (ignored)\n"); continue; }

        uint16_t rscall = (ntohs(*(uint16_t *)(rx + 0))) & 0x7FFF;
        uint8_t  roseq = rx[8], riseq = rx[9], rft = rx[10], rsub = rx[11] & 0x7F;
        printf("<- %s (ft=%u) scall=%u oseq=%u iseq=%u, %zd bytes\n",
               rft == FT_IAX ? sub_name(rsub) : "media", rft, rscall, roseq, riseq, r);

        if (rft != FT_IAX) continue;
        dcall = rscall;                 /* server's call number for this dialogue */
        iseq  = (uint8_t)(roseq + 1);   /* next expected from peer */

        /* parse IEs */
        uint8_t authmethods = 0;
        for (int i = 12; i + 2 <= r; ) {
            uint8_t ty = rx[i], ln = rx[i + 1];
            if (i + 2 + ln > r) break;
            const uint8_t *v = rx + i + 2;
            if (ty == IE_CHALLENGE && ln < sizeof challenge) { memcpy(challenge, v, ln); challenge[ln] = 0; }
            else if (ty == IE_AUTHMETHODS && ln == 2) authmethods = v[1];
            else if (ty == IE_CAUSE) printf("   cause: %.*s\n", ln, v);
            i += 2 + ln;
        }

        if (rsub == SC_REGAUTH && !sent_md5) {
            printf("   authmethods=0x%02x challenge=\"%s\"\n", authmethods, challenge);
            if (!(authmethods & AUTH_MD5)) { printf("   server wants non-MD5 auth (0x%02x)\n", authmethods); break; }
            /* md5 = MD5(challenge + secret) as 32 hex chars */
            unsigned char dig[MD5_DIGEST_LENGTH];
            MD5_CTX c; MD5_Init(&c);
            MD5_Update(&c, challenge, strlen(challenge));
            MD5_Update(&c, secret, strlen(secret));
            MD5_Final(dig, &c);
            char md5hex[33];
            for (int k = 0; k < 16; k++) sprintf(md5hex + k * 2, "%2.2x", dig[k]);
            md5hex[32] = 0;

            n = frame_hdr(pkt, scall, dcall, (uint32_t)(now_ms() - t0), oseq, iseq, FT_IAX, SC_REGREQ);
            n = ie_add(pkt, n, IE_USERNAME, node, (uint8_t)strlen(node));
            n = ie_add(pkt, n, IE_MD5RESULT, md5hex, 32);
            n = ie_add(pkt, n, IE_REFRESH, &refresh, 2);
            send(s, pkt, n, 0);
            oseq++; sent_md5 = 1;
            printf("-> REGREQ+MD5 (%d bytes), md5=%s\n", n, md5hex);
        } else if (rsub == SC_REGACK) {
            printf("   *** REGISTERED ***\n");
            /* ACK the REGACK */
            uint8_t ack[12];
            int an = frame_hdr(ack, scall, dcall, (uint32_t)(now_ms() - t0), oseq, iseq, FT_IAX, SC_ACK);
            send(s, ack, an, 0);
            registered = 1;
        } else if (rsub == SC_REGREJ || rsub == SC_REJECT || rsub == SC_INVAL) {
            printf("   *** REJECTED (%s) ***\n", sub_name(rsub));
            break;
        } else if (rsub == SC_ACK) {
            /* server ack of our frame; keep waiting */
        }
    }

    close(s);
    freeaddrinfo(res);
    return registered ? 0 : 2;
}
