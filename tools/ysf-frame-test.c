/* ysf-frame-test — run the YSF C4FM FEC self-test (FICH round-trip + Golay/CRC). */
#include "ysf/ysf_frame.h"
#include <stdio.h>
int main(void) {
    int rc = ysf_frame_selftest();
    printf("ysf_frame_selftest: %s (rc=%d)\n", rc == 0 ? "PASS" : "FAIL", rc);
    return rc;
}
