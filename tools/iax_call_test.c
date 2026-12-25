/*
 * iax_call_test.c — standalone IAX2 outbound-call probe (AllStarLink Phase C).
 *
 * Validates the IAX2 call-setup handshake against a real node (default: the
 * AllStarLink Parrot, node 2002) before the call path is built into the module:
 *   NEW -> [AUTHREQ -> AUTHREP] -> ACCEPT -> (ANSWER) -> ... -> HANGUP
 * Resolves the target node's ip:port from the stats API, then drives the call
 * with the module's own iax2.c primitives.
 *
 *   cc -O2 -Isrc/allstar -o iax_call_test tools/iax_call_test.c src/allstar/iax2.c -lcrypto
 *   ./iax_call_test <target-node> <my-node> <my-secret>
 */
#include "iax2.h"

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
#include <poll.h>

static uint64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* node -> ip:port via the ASL stats API (curl + crude JSON scan). */
static int resolve_node(uint32_t node, struct sockaddr_in *out)
{
    char cmd[256];
    snprintf(cmd, sizeof cmd,
             "curl -m 8 -s https://stats.allstarlink.org/api/stats/%u", node);
    FILE *f = popen(cmd, "r");
    if (!f) return -1;
    char buf[8192];
    size_t n = fread(buf, 1, sizeof buf - 1, f);
    buf[n] = '\0';
    pclose(f);

    char *ip = strstr(buf, "\"ipaddr\":\"");
    char *pt = strstr(buf, "\"port\":");
    if (!ip || !pt) return -1;
    ip += strlen("\"ipaddr\":\"");
    char ipstr[64];
    int i = 0;
    while (*ip && *ip != '"' && i < 63) ipstr[i++] = *ip++;
    ipstr[i] = '\0';
    int port = atoi(pt + strlen("\"port\":"));
    if (port <= 0) return -1;

    memset(out, 0, sizeof *out);
    out->sin_family = AF_INET;
    out->sin_port   = htons((uint16_t)port);
    if (inet_pton(AF_INET, ipstr, &out->sin_addr) != 1) return -1;
    printf("resolved node %u -> %s:%d\n", node, ipstr, port);
    return 0;
}

/* Build a NEW frame (optionally echoing a calltoken). */
static int build_new(uint8_t *pkt, int cap, uint16_t scall, uint8_t oseq, uint8_t iseq,
                     const char *target, const char *mynode,
                     const uint8_t *token, int token_len)
{
    int n = iax_full_hdr(pkt, scall, 0, 0, oseq, iseq, IAX_FT_IAX, IAX_NEW, 0);
    n = iax_ie_u16(pkt, n, cap, IE_VERSION, IAX_PROTO_VERSION);
    n = iax_ie_str(pkt, n, cap, IE_CALLED_NUMBER, target);
    n = iax_ie_str(pkt, n, cap, IE_CALLING_NUMBER, mynode);
    n = iax_ie_str(pkt, n, cap, IE_CALLING_NAME, "SmartSPOT");
    n = iax_ie_str(pkt, n, cap, IE_USERNAME, "radio");   /* match ASL [radio] user (node-to-node) */
    n = iax_ie_u32(pkt, n, cap, IE_CAPABILITY, IAX_FMT_ULAW);
    n = iax_ie_u32(pkt, n, cap, IE_FORMAT, IAX_FMT_ULAW);
    /* empty CallToken IE on the first NEW -> Asterisk Case 1 (challenge), not
     * Case 3 (bare reject for calltoken-required [radio]); echo the token on resend */
    if (token && token_len > 0)
        n = iax_ie_raw(pkt, n, cap, IE_CALLTOKEN_IE, token, (uint8_t)token_len);
    else
        n = iax_ie_raw(pkt, n, cap, IE_CALLTOKEN_IE, NULL, 0);
    return n;
}

static const char *ftname(uint8_t ft)
{
    switch (ft) {
    case IAX_FT_IAX: return "IAX"; case IAX_FT_CONTROL: return "CONTROL";
    case IAX_FT_VOICE: return "VOICE"; case IAX_FT_DTMF: return "DTMF";
    default: return "?";
    }
}

int main(int argc, char **argv)
{
    uint32_t    target = argc > 1 ? (uint32_t)strtoul(argv[1], NULL, 10) : 2002;
    const char *mynode = argc > 2 ? argv[2] : "68375";
    const char *secret = argc > 3 ? argv[3] : "";
    char        targetstr[16];
    snprintf(targetstr, sizeof targetstr, "%u", target);

    struct sockaddr_in addr;
    if (resolve_node(target, &addr) < 0) { fprintf(stderr, "resolve failed\n"); return 1; }

    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) { perror("socket"); return 1; }

    const uint16_t scall = 1;
    uint16_t dcall = 0;
    uint8_t  oseq = 0, iseq = 0;
    uint64_t t0 = now_ms();
    uint8_t  pkt[1024];

    int n = build_new(pkt, sizeof pkt, scall, oseq, iseq, targetstr, mynode, NULL, 0);
    sendto(s, pkt, n, 0, (struct sockaddr *)&addr, sizeof addr);
    oseq++;
    int last_n = n;
    printf("-> NEW (%d bytes) called=%s calling=%s\n", n, targetstr, mynode);

    int accepted = 0, answered = 0, voice = 0;
    uint64_t answer_ms = 0;
    for (int it = 0; it < 60; it++) {
        struct pollfd pf = { .fd = s, .events = POLLIN };
        int pr = poll(&pf, 1, 500);
        if (pr == 0) {
            if (!accepted) {   /* retransmit NEW with R bit */
                uint8_t rt[1024];
                memcpy(rt, pkt, (size_t)last_n);
                iax_set_retransmit(rt);
                sendto(s, rt, last_n, 0, (struct sockaddr *)&addr, sizeof addr);
            }
            if (answered && now_ms() - answer_ms > 4000) break;   /* heard enough */
            continue;
        }
        if (pr < 0) { if (errno == EINTR) continue; break; }

        uint8_t rx[1500];
        struct sockaddr_in from; socklen_t fl = sizeof from;
        ssize_t r = recvfrom(s, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl);
        if (r < 4) continue;

        iax_frame_t f;
        if (iax_parse(rx, (int)r, &f) < 0) continue;
        if (!f.is_full) {            /* mini = audio */
            voice++;
            continue;
        }
        dcall = f.scall;
        iseq  = (uint8_t)(f.oseq + 1);
        iax_ies_t ies;
        iax_parse_ies(f.body, f.body_len, &ies);
        printf("<- %s sub=%u oseq=%u iseq=%u (%zd bytes)\n", ftname(f.ftype), f.sub, f.oseq, f.iseq, r);

        /* ACK every full frame we accept (control plane). */
        uint8_t ack[12];
        int an = iax_full_hdr(ack, scall, dcall, f.ts, oseq, iseq, IAX_FT_IAX, IAX_ACK, 0);

        if (f.ftype == IAX_FT_IAX) {
            if (f.sub == IAX_CALLTOKEN) {
                printf("   CALLTOKEN (%d bytes) — re-sending NEW with token\n", ies.calltoken_len);
                n = build_new(pkt, sizeof pkt, scall, 0, 0, targetstr, mynode,
                              ies.calltoken, ies.calltoken_len);
                sendto(s, pkt, n, 0, (struct sockaddr *)&addr, sizeof addr);
                last_n = n;   /* the token'd NEW is the real oseq 0; next frame uses oseq=1 */
            } else if (f.sub == IAX_AUTHREQ) {
                char md5[33];
                iax_md5_response(ies.challenge, secret, md5);
                printf("   AUTHREQ methods=0x%x challenge=\"%s\"\n", ies.authmethods, ies.challenge);
                n = iax_full_hdr(pkt, scall, dcall, now_ms() - t0, oseq, iseq, IAX_FT_IAX, IAX_AUTHREP, 0);
                n = iax_ie_str(pkt, n, sizeof pkt, IE_MD5RESULT, md5);
                sendto(s, pkt, n, 0, (struct sockaddr *)&addr, sizeof addr);
                oseq++; last_n = n;
                printf("-> AUTHREP md5=%s\n", md5);
            } else if (f.sub == IAX_ACCEPT) {
                accepted = 1;
                printf("   *** ACCEPT (format=0x%x) ***\n", ies.format);
                sendto(s, ack, an, 0, (struct sockaddr *)&addr, sizeof addr);
            } else if (f.sub == IAX_REJECT || f.sub == IAX_HANGUP || f.sub == IAX_INVAL) {
                printf("   *** %s rejected (cause: %s / code %u) ***\n",
                       ftname(f.ftype), ies.have_cause ? ies.cause : "?", ies.causecode);
                break;
            } else {
                sendto(s, ack, an, 0, (struct sockaddr *)&addr, sizeof addr);
            }
        } else if (f.ftype == IAX_FT_CONTROL) {
            sendto(s, ack, an, 0, (struct sockaddr *)&addr, sizeof addr);
            if (f.sub == IAX_CTL_ANSWER) {
                answered = 1; answer_ms = now_ms();
                printf("   *** ANSWER — call is up! ***\n");
            } else if (f.sub == IAX_CTL_HANGUP) {
                printf("   peer HANGUP\n");
                break;
            } else {
                printf("   control sub=%u\n", f.sub);
            }
        } else if (f.ftype == IAX_FT_VOICE) {
            voice++;
            sendto(s, ack, an, 0, (struct sockaddr *)&addr, sizeof addr);
            printf("   VOICE full frame fmt=0x%x (%d bytes)\n", f.sub, f.body_len);
        }
    }

    uint8_t hb[64];
    int hn = iax_full_hdr(hb, scall, dcall, now_ms() - t0, oseq, iseq, IAX_FT_IAX, IAX_HANGUP, 0);
    hn = iax_ie_str(hb, hn, sizeof hb, IE_CAUSE, "normal clearing");
    sendto(s, hb, hn, 0, (struct sockaddr *)&addr, sizeof addr);
    printf("-> HANGUP. accepted=%d answered=%d voice_frames=%d\n", accepted, answered, voice);
    close(s);
    return (accepted || answered) ? 0 : 2;
}
