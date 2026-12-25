/* ysf-link-test — verify the YSFReflector protocol (ysf_proto.c) end-to-end:
 * link to a reflector, keepalive-poll every 5 s, and report received YSFD data
 * frames. Build: cc -Isrc -o /tmp/ysf-link-test tools/ysf-link-test.c \
 *                   src/ysf/ysf_proto.c src/log.c
 * Run:   /tmp/ysf-link-test <your callsign> [host] [seconds]                  */
#include "ysf/ysf_proto.h"
#include "ysf/ysf_frame.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

int main(int argc, char **argv)
{
    ysf_proto_config_t cfg = { .port = 42000 };
    if (argc < 2 || !argv[1][0]) {   /* it links to a real reflector: under your own callsign only */
        fprintf(stderr, "usage: %s <your callsign> [host] [seconds]\n", argv[0]);
        return 2;
    }
    snprintf(cfg.callsign, sizeof cfg.callsign, "%s", argv[1]);
    snprintf(cfg.host, sizeof cfg.host, "%s", argc > 2 ? argv[2] : "europelink.pa7lim.nl");
    int secs = argc > 3 ? atoi(argv[3]) : 30;

    ysf_proto_t *h = ysf_proto_open(&cfg);
    if (!h) { printf("open failed\n"); return 1; }
    if (ysf_proto_link(h) != 0) { printf("LINK FAILED\n"); ysf_proto_close(h); return 1; }
    printf("LINKED to %s as '%s' — listening %ds\n", cfg.host, cfg.callsign, secs);

    time_t t0 = time(NULL), last_poll = 0;
    int polls = 0, data = 0;
    while (time(NULL) - t0 < secs) {
        uint8_t f[256]; size_t flen = 0;
        ysf_proto_event_t ev = ysf_proto_recv(h, 1000, f, sizeof f, &flen);
        if (time(NULL) - last_poll >= 5) { ysf_proto_poll(h); last_poll = time(NULL); polls++; }
        if (ev == YSF_DATA) {
            const uint8_t *c = ysf_frame_c4fm(f);
            char src[11]; ysf_frame_src(f, src);
            ysf_fich_t fich;
            int fok = ysf_fich_decode(c, &fich);   /* decode FICH on the REAL frame */
            uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES];
            int nf = (fok == 0 && fich.dt == YSF_DT_VD2) ? ysf_extract_dmr_ambe(c, ambe) : -1;
            printf("YSFD #%-3d src='%-10s' last=%d  FICH:%s FI=%d DT=%d FN=%d/%d DGID=%d  AMBE=%s\n",
                   ++data, src, ysf_frame_is_last(f),
                   fok == 0 ? "OK " : "BAD", fich.fi, fich.dt, fich.fn, fich.ft, fich.dgid,
                   nf > 0 ? "extracted-5" : "-");
        } else if (ev == YSF_ERR) { printf("socket error\n"); break; }
    }
    ysf_proto_unlink(h);
    ysf_proto_close(h);
    printf("done: %d polls, %d YSFD data frames received\n", polls, data);
    return 0;
}
