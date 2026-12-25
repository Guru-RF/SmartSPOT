/* SmartSPOT — ITU-T G.726 32 kbit/s ADPCM (G.721), AAL2 packing.
 *
 * Self-contained C11 port of the Sun Microsystems (unrestricted-use notice)
 * `g72x` reference. The per-sample encoder/decoder and the common ADPCM
 * routines (quan/fmult/predictors/step_size/quantize/reconstruct/update) are
 * ported verbatim in their semantics from g72x.c + g721.c; only the linear
 * I/O path is kept (no A-law/u-law, no tandem adjust), and AAL2 frame packing
 * is layered on top.
 *
 * Ported from the copy of the Sun reference that GNU Radio carries
 * (https://github.com/gnuradio/gnuradio, gr-vocoder/lib/g7xx/g72x.c, g721.c
 * and g72x.h as read at commit 651667e0ebfcf005ee8ef33903ac7eb6781ee573).
 * Modified for SmartSPOT (C11, linear path only, AAL2 packing); the pinned
 * revision was named here on 2026-12-20 (docs/PROVENANCE.md).
 *
 * Each of those files carries this notice, in full:
 *
 *   This source code is a product of Sun Microsystems, Inc. and is provided
 *   for unrestricted use.  Users may copy or modify this source code without
 *   charge.
 *
 *   SUN SOURCE CODE IS PROVIDED AS IS WITH NO WARRANTIES OF ANY KIND INCLUDING
 *   THE WARRANTIES OF DESIGN, MERCHANTIBILITY AND FITNESS FOR A PARTICULAR
 *   PURPOSE, OR ARISING FROM A COURSE OF DEALING, USAGE OR TRADE PRACTICE.
 *
 *   Sun source code is provided with no support and without any obligation on
 *   the part of Sun Microsystems, Inc. to assist in its use, correction,
 *   modification or enhancement.
 *
 *   SUN MICROSYSTEMS, INC. SHALL HAVE NO LIABILITY WITH RESPECT TO THE
 *   INFRINGEMENT OF COPYRIGHTS, TRADE SECRETS OR ANY PATENTS BY THIS SOFTWARE
 *   OR ANY PART THEREOF.
 *
 *   In no event will Sun Microsystems, Inc. be liable for any lost revenue
 *   or profits or other special, indirect and consequential damages, even if
 *   Sun has been advised of the possibility of such damages.
 *
 *   Sun Microsystems, Inc.
 *   2550 Garcia Avenue
 *   Mountain View, California  94043
 *
 * The licence tag and copyright line for SmartSPOT's own part of this file
 * are the project owner's to set (no SPDX tag is written here on their
 * behalf).
 */
#include "g726.h"

#include <stdlib.h>

/* ---- common G.721/G.723 ADPCM routines (Sun g72x.c) ------------------- */

static const int16_t power2[15] = {
    1, 2, 4, 8, 0x10, 0x20, 0x40, 0x80,
    0x100, 0x200, 0x400, 0x800, 0x1000, 0x2000, 0x4000
};

/*
 * quan()
 *
 * Quantizes the input val against the table of size short integers.
 * Returns i if table[i - 1] <= val < table[i]. Linear search.
 */
static int quan(int val, const int16_t *table, int size)
{
    int i;

    for (i = 0; i < size; i++)
        if (val < *table++)
            break;
    return i;
}

/*
 * fmult()
 *
 * Returns the integer product of the 14-bit integer "an" and the "floating
 * point" representation (4-bit exponent, 6-bit mantissa) "srn".
 */
static int fmult(int an, int srn)
{
    int16_t anmag, anexp, anmant;
    int16_t wanexp, wanmant;
    int16_t retval;

    anmag = (an > 0) ? an : ((-an) & 0x1FFF);
    anexp = quan(anmag, power2, 15) - 6;
    anmant = (anmag == 0) ? 32 : (anexp >= 0) ? anmag >> anexp : anmag << -anexp;
    wanexp = anexp + ((srn >> 6) & 0xF) - 13;

    wanmant = (anmant * (srn & 077) + 0x30) >> 4;
    retval = (wanexp >= 0) ? ((wanmant << wanexp) & 0x7FFF) : (wanmant >> -wanexp);

    return ((an ^ srn) < 0) ? -retval : retval;
}

/*
 * predictor_zero() — estimated signal from the 6-zero predictor.
 */
static int predictor_zero(const g726_state *st)
{
    int i;
    int sezi;

    sezi = fmult(st->b[0] >> 2, st->dq[0]);
    for (i = 1; i < 6; i++) /* ACCUM */
        sezi += fmult(st->b[i] >> 2, st->dq[i]);
    return sezi;
}

/*
 * predictor_pole() — estimated signal from the 2-pole predictor.
 */
static int predictor_pole(const g726_state *st)
{
    return fmult(st->a[1] >> 2, st->sr[1]) + fmult(st->a[0] >> 2, st->sr[0]);
}

/*
 * step_size() — quantization step size of the adaptive quantizer.
 */
static int step_size(const g726_state *st)
{
    int y;
    int dif;
    int al;

    if (st->ap >= 256) {
        return st->yu;
    } else {
        y = st->yl >> 6;
        dif = st->yu - y;
        al = st->ap >> 2;
        if (dif > 0)
            y += (dif * al) >> 6;
        else if (dif < 0)
            y += (dif * al + 0x3F) >> 6;
        return y;
    }
}

/*
 * quantize()
 *
 * Given a raw difference-signal sample 'd' and a quantization step-size scale
 * factor 'y', returns the ADPCM codeword 'd' quantizes to. The step-size
 * division is done in the log base 2 domain as a subtraction.
 */
static int quantize(int d, int y, const int16_t *table, int size)
{
    int16_t dqm;  /* Magnitude of 'd' */
    int16_t exp;  /* Integer part of base 2 log of 'd' */
    int16_t mant; /* Fractional part of base 2 log */
    int16_t dl;   /* Log of magnitude of 'd' */
    int16_t dln;  /* Step size scale factor normalized log */
    int i;

    /* LOG: compute base 2 log of 'd', store in 'dl'. */
    dqm = abs(d);
    exp = quan(dqm >> 1, power2, 15);
    mant = ((dqm << 7) >> exp) & 0x7F; /* Fractional portion. */
    dl = (exp << 7) + mant;

    /* SUBTB: "divide" by step size multiplier. */
    dln = dl - (y >> 2);

    /* QUAN: obtain codeword i for 'd'. */
    i = quan(dln, table, size);
    if (d < 0)                       /* take 1's complement of i */
        return (size << 1) + 1 - i;
    else if (i == 0)                 /* take 1's complement of 0 */
        return (size << 1) + 1;      /* new in 1988 */
    else
        return i;
}

/*
 * reconstruct()
 *
 * Returns the reconstructed difference signal 'dq' from codeword 'i' and
 * quantization step-size scale factor 'y'. Multiplication is performed in the
 * log base 2 domain as addition.
 */
static int reconstruct(int sign, int dqln, int y)
{
    int16_t dql; /* Log of 'dq' magnitude */
    int16_t dex; /* Integer part of log */
    int16_t dqt;
    int16_t dq;  /* Reconstructed difference signal sample */

    dql = dqln + (y >> 2); /* ADDA */

    if (dql < 0) {
        return sign ? -0x8000 : 0;
    } else { /* ANTILOG */
        dex = (dql >> 7) & 15;
        dqt = 128 + (dql & 127);
        dq = (dqt << 7) >> (14 - dex);
        return sign ? (dq - 0x8000) : dq;
    }
}

/*
 * update() — updates the state variables for each output code.
 */
static void update(int code_size, int y, int wi, int fi, int dq, int sr,
                   int dqsez, g726_state *st)
{
    int cnt;
    int16_t mag, exp; /* Adaptive predictor, FLOAT A */
    int16_t a2p = 0;  /* LIMC */
    int16_t a1ul;     /* UPA1 */
    int16_t pks1;     /* UPA2 */
    int16_t fa1;
    char tr; /* tone/transition detector */
    int16_t ylint, thr2, dqthr;
    int16_t ylfrac, thr1;
    int16_t pk0;

    pk0 = (dqsez < 0) ? 1 : 0; /* needed in updating predictor poles */

    mag = dq & 0x7FFF; /* prediction difference magnitude */
    /* TRANS */
    ylint = st->yl >> 15;           /* exponent part of yl */
    ylfrac = (st->yl >> 10) & 0x1F; /* fractional part of yl */
    thr1 = (32 + ylfrac) << ylint;  /* threshold */
    thr2 = (ylint > 9) ? 31 << 10 : thr1; /* limit thr2 to 31 << 10 */
    dqthr = (thr2 + (thr2 >> 1)) >> 1;     /* dqthr = 0.75 * thr2 */
    if (st->td == 0)       /* signal supposed voice */
        tr = 0;
    else if (mag <= dqthr) /* supposed data, but small mag */
        tr = 0;            /* treated as voice */
    else                   /* signal is data (modem) */
        tr = 1;

    /*
     * Quantizer scale factor adaptation.
     */

    /* FUNCTW & FILTD & DELAY: update non-steady-state step-size multiplier */
    st->yu = y + ((wi - y) >> 5);

    /* LIMB */
    if (st->yu < 544) /* 544 <= yu <= 5120 */
        st->yu = 544;
    else if (st->yu > 5120)
        st->yu = 5120;

    /* FILTE & DELAY: update steady-state step-size multiplier */
    st->yl += st->yu + ((-st->yl) >> 6);

    /*
     * Adaptive predictor coefficients.
     */
    if (tr == 1) { /* reset a's and b's for modem signal */
        st->a[0] = 0;
        st->a[1] = 0;
        st->b[0] = 0;
        st->b[1] = 0;
        st->b[2] = 0;
        st->b[3] = 0;
        st->b[4] = 0;
        st->b[5] = 0;
    } else {                  /* update a's and b's */
        pks1 = pk0 ^ st->pk[0]; /* UPA2 */

        /* update predictor pole a[1] */
        a2p = st->a[1] - (st->a[1] >> 7);
        if (dqsez != 0) {
            fa1 = (pks1) ? st->a[0] : -st->a[0];
            if (fa1 < -8191) /* a2p = function of fa1 */
                a2p -= 0x100;
            else if (fa1 > 8191)
                a2p += 0xFF;
            else
                a2p += fa1 >> 5;

            if (pk0 ^ st->pk[1]) {
                /* LIMC */
                if (a2p <= -12160)
                    a2p = -12288;
                else if (a2p >= 12416)
                    a2p = 12288;
                else
                    a2p -= 0x80;
            } else if (a2p <= -12416) {
                a2p = -12288;
            } else if (a2p >= 12160) {
                a2p = 12288;
            } else {
                a2p += 0x80;
            }
        }

        /* TRIGB & DELAY */
        st->a[1] = a2p;

        /* UPA1: update predictor pole a[0] */
        st->a[0] -= st->a[0] >> 8;
        if (dqsez != 0) {
            if (pks1 == 0)
                st->a[0] += 192;
            else
                st->a[0] -= 192;
        }

        /* LIMD */
        a1ul = 15360 - a2p;
        if (st->a[0] < -a1ul)
            st->a[0] = -a1ul;
        else if (st->a[0] > a1ul)
            st->a[0] = a1ul;

        /* UPB: update predictor zeros b[6] */
        for (cnt = 0; cnt < 6; cnt++) {
            if (code_size == 5) /* for 40Kbps G.723 */
                st->b[cnt] -= st->b[cnt] >> 9;
            else /* for G.721 and 24Kbps G.723 */
                st->b[cnt] -= st->b[cnt] >> 8;
            if (dq & 0x7FFF) { /* XOR */
                if ((dq ^ st->dq[cnt]) >= 0)
                    st->b[cnt] += 128;
                else
                    st->b[cnt] -= 128;
            }
        }
    }

    for (cnt = 5; cnt > 0; cnt--)
        st->dq[cnt] = st->dq[cnt - 1];
    /* FLOAT A: convert dq[0] to 4-bit exp, 6-bit mantissa f.p. */
    if (mag == 0) {
        st->dq[0] = (dq >= 0) ? 0x20 : (int16_t)0xFC20;
    } else {
        exp = quan(mag, power2, 15);
        st->dq[0] = (dq >= 0) ? (exp << 6) + ((mag << 6) >> exp)
                              : (exp << 6) + ((mag << 6) >> exp) - 0x400;
    }

    st->sr[1] = st->sr[0];
    /* FLOAT B: convert sr to 4-bit exp, 6-bit mantissa f.p. */
    if (sr == 0) {
        st->sr[0] = 0x20;
    } else if (sr > 0) {
        exp = quan(sr, power2, 15);
        st->sr[0] = (exp << 6) + ((sr << 6) >> exp);
    } else if (sr > -32768) {
        mag = -sr;
        exp = quan(mag, power2, 15);
        st->sr[0] = (exp << 6) + ((mag << 6) >> exp) - 0x400;
    } else {
        st->sr[0] = (int16_t)0xFC20;
    }

    /* DELAY A */
    st->pk[1] = st->pk[0];
    st->pk[0] = pk0;

    /* TONE */
    if (tr == 1)           /* this sample has been treated as data */
        st->td = 0;        /* next one will be treated as voice */
    else if (a2p < -11776) /* small sample-to-sample correlation */
        st->td = 1;        /* signal may be data */
    else                   /* signal is voice */
        st->td = 0;

    /*
     * Adaptation speed control.
     */
    st->dms += (fi - st->dms) >> 5;          /* FILTA */
    st->dml += (((fi << 2) - st->dml) >> 7); /* FILTB */

    if (tr == 1)
        st->ap = 256;
    else if (y < 1536) /* SUBTC */
        st->ap += (0x200 - st->ap) >> 4;
    else if (st->td == 1)
        st->ap += (0x200 - st->ap) >> 4;
    else if (abs((st->dms << 2) - st->dml) >= (st->dml >> 3))
        st->ap += (0x200 - st->ap) >> 4;
    else
        st->ap += (-st->ap) >> 4;
}

/* ---- G.721 / G.726-32 per-sample codec (Sun g721.c), linear path ------ */

static const int16_t qtab_721[7] = { -124, 80, 178, 246, 300, 349, 400 };

/* Maps a G.721 code word to a reconstructed scale-factor normalized log
 * magnitude value. */
static const int16_t dqlntab[16] = {
    -2048, 4, 135, 213, 273, 323, 373, 425,
    425, 373, 323, 273, 213, 135, 4, -2048
};

/* Maps a G.721 code word to the log of the scale-factor multiplier. */
static const int16_t witab[16] = {
    -12, 18, 41, 64, 112, 198, 355, 1122,
    1122, 355, 198, 112, 64, 41, 18, -12
};

/* Maps G.721 code words to values whose long/short term averages indicate
 * how stationary the signal is. */
static const int16_t fitab[16] = {
    0, 0, 0, 0x200, 0x200, 0x200, 0x600, 0xE00,
    0xE00, 0x600, 0x200, 0x200, 0x200, 0, 0, 0
};

/*
 * g721_encode_sample()
 *
 * Encodes one 14-bit-domain linear PCM sample 'sl' and returns the 4-bit code.
 * (Mirrors g721_encoder()'s AUDIO_ENCODING_LINEAR path; the input here has
 * already been shifted from int16 to the codec's 14-bit dynamic range.)
 */
static int g721_encode_sample(int sl, g726_state *st)
{
    int16_t sezi, se, sez; /* ACCUM */
    int16_t d;             /* SUBTA */
    int16_t sr;            /* ADDB */
    int16_t y;             /* MIX */
    int16_t dqsez;         /* ADDC */
    int16_t dq, i;

    sezi = predictor_zero(st);
    sez = sezi >> 1;
    se = (sezi + predictor_pole(st)) >> 1; /* estimated signal */

    d = sl - se; /* estimation difference */

    /* quantize the prediction difference */
    y = step_size(st);                  /* quantizer step size */
    i = quantize(d, y, qtab_721, 7);    /* i = ADPCM code */

    dq = reconstruct(i & 8, dqlntab[i], y); /* quantized est diff */

    sr = (dq < 0) ? se - (dq & 0x3FFF) : se + dq; /* reconst. signal */

    dqsez = sr + sez - se; /* pole prediction diff. */

    update(4, y, witab[i] << 5, fitab[i], dq, sr, dqsez, st);

    return i;
}

/*
 * g721_decode_sample()
 *
 * Decodes one 4-bit G.721 code and returns the reconstructed 14-bit-domain
 * linear PCM sample. (Mirrors g721_decoder()'s AUDIO_ENCODING_LINEAR path;
 * the caller shifts the result back up to int16.)
 */
static int g721_decode_sample(int i, g726_state *st)
{
    int16_t sezi, sei, sez, se; /* ACCUM */
    int16_t y;                  /* MIX */
    int16_t sr;                 /* ADDB */
    int16_t dq;
    int16_t dqsez;

    i &= 0x0F; /* mask to get proper bits */
    sezi = predictor_zero(st);
    sez = sezi >> 1;
    sei = sezi + predictor_pole(st);
    se = sei >> 1; /* se = estimated signal */

    y = step_size(st); /* dynamic quantizer step size */

    dq = reconstruct(i & 0x08, dqlntab[i], y); /* quantized diff. */

    sr = (dq < 0) ? (se - (dq & 0x3FFF)) : se + dq; /* reconst. signal */

    dqsez = sr - se + sez; /* pole prediction diff. */

    update(4, y, witab[i] << 5, fitab[i], dq, sr, dqsez, st);

    return sr; /* 14-bit dynamic range */
}

/* ---- public API ------------------------------------------------------- */

void g726_init(g726_state *st)
{
    int i;

    st->yl = 34816;
    st->yu = 544;
    st->dms = 0;
    st->dml = 0;
    st->ap = 0;
    for (i = 0; i < 2; i++) {
        st->a[i] = 0;
        st->pk[i] = 0;
        st->sr[i] = 32;
    }
    for (i = 0; i < 6; i++) {
        st->b[i] = 0;
        st->dq[i] = 32;
    }
    st->td = 0;
}

int g726_aal2_encode(g726_state *st, const int16_t *pcm, int nsamp, uint8_t *out)
{
    int n = nsamp & ~1; /* process whole pairs only */
    int bytes = 0;
    int i;

    for (i = 0; i < n; i += 2) {
        /* int16 -> codec 14-bit dynamic range (the LINEAR path's `sl >>= 2`). */
        int hi = g721_encode_sample(pcm[i] >> 2, st);
        int lo = g721_encode_sample(pcm[i + 1] >> 2, st);
        /* AAL2: first sample of the pair occupies the HIGH nibble. */
        out[bytes++] = (uint8_t)(((hi & 0x0F) << 4) | (lo & 0x0F));
    }
    return bytes;
}

int g726_aal2_decode(g726_state *st, const uint8_t *in, int nbytes, int16_t *pcm, int maxs)
{
    int out = 0;
    int i;

    for (i = 0; i < nbytes; i++) {
        if (out >= maxs)
            break;
        /* AAL2: high nibble is the first sample. */
        pcm[out++] = (int16_t)(g721_decode_sample((in[i] >> 4) & 0x0F, st) << 2);
        if (out >= maxs)
            break;
        pcm[out++] = (int16_t)(g721_decode_sample(in[i] & 0x0F, st) << 2);
    }
    return out;
}
