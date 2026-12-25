/*
 * ysf_frame.h — YSF C4FM frame (120 bytes) parse/build: FICH (frame info, with
 * Golay/Viterbi/CRC FEC) + the V/D-mode-2 (DN) AMBE+2 voice channels and the
 * DCH callsign data.
 *
 * The AMBE voice is recovered into the 9-byte DMR/AMBE+2 layout that the shared
 * AMBE-3000 stick decodes with AMBE_MODE_DMR (YSF DN voice == DMR AMBE+2).
 *
 * The FICH coding in ysf_frame.c is ported from MMDVMHost (YSFFICH.cpp,
 * YSFConvolution.cpp, CRC.cpp); the Golay arithmetic and the payload channels
 * are this project's own implementation. See the header of ysf_frame.c.
 *
 * A complete V/D-mode-2 over on the wire is:
 *   HEADER frame (FI=HEADER, FN=0, the CSD callsign blocks);
 *   N COMMS frames (FI=COMMUNICATIONS, FN cycling 0..FT, FT=6) each carrying
 *     one DCH callsign field (per FN) AND 5 VCH AMBE+2 voice frames;
 *   TERMINATOR frame (FI=TERMINATOR).
 */
#ifndef SMARTSPOT_YSF_FRAME_H
#define SMARTSPOT_YSF_FRAME_H

#include <stdint.h>
#include "../bm/ambe.h"   /* AMBE_DMR_BYTES */

#define YSF_VD2_AMBE_FRAMES 5    /* AMBE frames per V/D-mode-2 C4FM frame (100 ms) */
#define YSF_VD2_FT          6    /* FT for V/D mode 2: FN cycles 0..6 (7 frames)   */
#define YSF_CALLSIGN_LEN    10   /* YSF callsign field width (space-padded)        */

/* FICH (Frame Information Channel) decoded fields. */
#define YSF_FI_HEADER      0
#define YSF_FI_COMMS       1
#define YSF_FI_TERMINATOR  2
#define YSF_DT_VD2         2     /* DT = V/D mode 2 = DN (the AMBE voice mode) */

typedef struct {
    int valid;   /* CRC ok */
    int fi;      /* frame type: HEADER / COMMS / TERMINATOR */
    int dt;      /* data type (YSF_DT_VD2 = voice)          */
    int fn;      /* frame number                            */
    int ft;      /* frame total                             */
    int dgid;    /* DG-ID / talkgroup (0..127)              */
} ysf_fich_t;

/* Decode the FICH from a 120-byte C4FM frame. Returns 0 + fills `out` on CRC-ok,
 * -1 on FEC/CRC failure. */
int ysf_fich_decode(const uint8_t c4fm[120], ysf_fich_t *out);

/* Extract the V/D-mode-2 AMBE voice into up to 5 DMR-layout 9-byte frames (the
 * format a VOCODER_AMBE2 stream decodes — vocoder.h). Returns the frame count
 * (YSF_VD2_AMBE_FRAMES) or <0 on a non-voice/invalid frame. */
int ysf_extract_dmr_ambe(const uint8_t c4fm[120],
                         uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES]);

/* Decode the DCH callsign field carried by a single V/D-mode-2 COMMS frame for
 * its FN (FN0=DEST, FN1=SRC, FN2=downlink, FN3=uplink). Writes the 10-byte,
 * space-padded callsign into `call10` and returns 0 on CRC-ok, -1 otherwise.
 * (RX/diagnostic helper; the live RX path uses the reflector's wire callsigns.) */
int ysf_vd2_dch_decode(const uint8_t c4fm[120], int fn, uint8_t call10[YSF_CALLSIGN_LEN]);

/* (TX) Build the V/D-mode-2 HEADER frame: sync + FICH(FI=HEADER,FN=0,DT=VD2,dgid)
 * + the CSD callsign block (dest/src in CSD1, downlink/uplink spaces in CSD2),
 * src/dst are base callsigns (NUL-terminated,
 * truncated/space-padded to 10). */
void ysf_build_header(uint8_t c4fm[120], int dgid, const char *src, const char *dst);

/* (TX) Build a V/D-mode-2 COMMS C4FM frame: sync + FICH(FI=COMMS/fn/ft/dgid) +
 * the DCH callsign field for this FN + 5 AMBE frames (DMR layout) as VCH voice.
 * fn must cycle 0..ft (ft = YSF_VD2_FT). */
void ysf_build_vd2(uint8_t c4fm[120], int fn, int ft, int dgid,
                   uint8_t ambe[YSF_VD2_AMBE_FRAMES][AMBE_DMR_BYTES],
                   const char *src, const char *dst);

/* (TX) Build the V/D-mode-2 TERMINATOR frame: sync + FICH(FI=TERMINATOR,FN,DT,
 * dgid) + the CSD callsign block (so receivers keep the callsign on the closing
 * frame). fn is the frame number reached at end of over. */
void ysf_build_terminator(uint8_t c4fm[120], int fn, int ft, int dgid,
                          const char *src, const char *dst);

/* FICH/VCH/DCH self-test (round-trip + known vectors). 0 = pass. */
int ysf_frame_selftest(void);

#endif /* SMARTSPOT_YSF_FRAME_H */
