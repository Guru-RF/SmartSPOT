/*
 * iax_inbound_test.c — probe the daemon's INBOUND call handling.
 *
 * Sends an IAX2 NEW to a running smartspotd (default 127.0.0.1:4569) as if a
 * remote node were calling this hotspot, prints the ACCEPT + RINGING the daemon
 * returns, then HANGUPs immediately so the RF only rings briefly. Validates
 * accept_incoming() + the engine ring trigger without a real ASL peer.
 *
 *   cc -O2 -Isrc/allstar -o iax_inbound_test tools/iax_inbound_test.c src/allstar/iax2.c -lcrypto
 *   ./iax_inbound_test [ip] [port] [calling-node]
 */
#include "iax2.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <time.h>
#include <errno.h>
#include <arpa/inet.h>
#include <sys/socket.h>
#include <poll.h>

static uint64_t now_ms(void)
{
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static const char *ftname(uint8_t ft)
{
    switch (ft) {
    case IAX_FT_IAX: return "IAX"; case IAX_FT_CONTROL: return "CONTROL";
    case IAX_FT_VOICE: return "VOICE"; default: return "?";
    }
}

int main(int argc, char **argv)
{
    const char *ip   = argc > 1 ? argv[1] : "127.0.0.1";
    int         port = argc > 2 ? atoi(argv[2]) : 4569;
    const char *node = argc > 3 ? argv[3] : "99999";

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port   = htons((uint16_t)port);
    if (inet_pton(AF_INET, ip, &addr.sin_addr) != 1) { fprintf(stderr, "bad ip\n"); return 1; }

    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) { perror("socket"); return 1; }

    const uint16_t scall = 1;
    uint16_t dcall = 0;
    uint8_t  oseq = 0, iseq = 0;
    uint64_t t0 = now_ms();
    uint8_t  pkt[512];

    int n = iax_full_hdr(pkt, scall, 0, 0, oseq, iseq, IAX_FT_IAX, IAX_NEW, 0);
    n = iax_ie_u16(pkt, n, sizeof pkt, IE_VERSION, IAX_PROTO_VERSION);
    n = iax_ie_str(pkt, n, sizeof pkt, IE_CALLED_NUMBER, "68375");
    n = iax_ie_str(pkt, n, sizeof pkt, IE_CALLING_NUMBER, node);
    n = iax_ie_str(pkt, n, sizeof pkt, IE_CALLING_NAME, "PROBE");
    n = iax_ie_str(pkt, n, sizeof pkt, IE_USERNAME, "radio");
    n = iax_ie_u32(pkt, n, sizeof pkt, IE_CAPABILITY, IAX_FMT_ULAW);
    n = iax_ie_u32(pkt, n, sizeof pkt, IE_FORMAT, IAX_FMT_ULAW);
    sendto(s, pkt, n, 0, (struct sockaddr *)&addr, sizeof addr);
    oseq++;
    printf("-> NEW to %s:%d (calling node %s)\n", ip, port, node);

    int accepted = 0, ringing = 0;
    uint64_t deadline = now_ms() + 2500;
    while (now_ms() < deadline) {
        struct pollfd pf = { .fd = s, .events = POLLIN };
        if (poll(&pf, 1, 300) <= 0) continue;

        uint8_t rx[1500];
        struct sockaddr_in from; socklen_t fl = sizeof from;
        ssize_t r = recvfrom(s, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
        if (r < 4) continue;
        iax_frame_t f;
        if (iax_parse(rx, (int)r, &f) < 0 || !f.is_full) continue;

        dcall = f.scall;
        iseq  = (uint8_t)(f.oseq + 1);
        iax_ies_t ies; iax_parse_ies(f.body, f.body_len, &ies);
        printf("<- %s sub=%u oseq=%u iseq=%u\n", ftname(f.ftype), f.sub, f.oseq, f.iseq);

        uint8_t ack[12];
        int an = iax_full_hdr(ack, scall, dcall, f.ts, oseq, iseq, IAX_FT_IAX, IAX_ACK, 0);
        sendto(s, ack, an, 0, (struct sockaddr *)&addr, sizeof addr);

        if (f.ftype == IAX_FT_IAX && f.sub == IAX_ACCEPT) {
            accepted = 1;
            printf("   *** ACCEPT (format=0x%x) ***\n", ies.format);
        } else if (f.ftype == IAX_FT_CONTROL && f.sub == IAX_CTL_RINGING) {
            ringing = 1;
            printf("   *** RINGING — daemon is alerting on the RF ***\n");
        } else if (f.ftype == IAX_FT_IAX && (f.sub == IAX_REJECT || f.sub == IAX_HANGUP)) {
            printf("   *** %s (cause: %s) ***\n", f.sub == IAX_REJECT ? "REJECT" : "HANGUP",
                   ies.have_cause ? ies.cause : "?");
            break;
        }
        if (accepted && ringing) break;   /* seen the handshake — hang up now */
    }

    uint8_t hb[64];
    int hn = iax_full_hdr(hb, scall, dcall, now_ms() - t0, oseq, iseq, IAX_FT_IAX, IAX_HANGUP, 0);
    hn = iax_ie_str(hb, hn, sizeof hb, IE_CAUSE, "probe done");
    sendto(s, hb, hn, 0, (struct sockaddr *)&addr, sizeof addr);
    printf("-> HANGUP. accepted=%d ringing=%d\n", accepted, ringing);
    close(s);
    return (accepted && ringing) ? 0 : 2;
}
