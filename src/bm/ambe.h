/*
 * ambe.h — driver for a DVSI AMBE-3000R USB vocoder stick (e.g. DVstick 30).
 *
 * Speaks the DVSI AMBE-3000 serial packet protocol over a USB-serial port and
 * exposes simple DMR-mode encode (PCM -> AMBE) and decode (AMBE -> PCM) calls.
 *
 * DMR mode: AMBE+2 @ 2450x1150 -> 72-bit (9-byte) channel frames,
 *           160 int16 PCM samples per 20 ms frame at 8 kHz.
 */
#ifndef SVXBRIDGE_AMBE_H
#define SVXBRIDGE_AMBE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* DMR frame geometry (20 ms @ 8 kHz). */
#define AMBE_PCM_SAMPLES 160 /* int16 samples in one speech frame   */
#define AMBE_DMR_BITS    72  /* bits in one DMR AMBE+2 channel frame */
#define AMBE_DMR_BYTES   9   /* (AMBE_DMR_BITS + 7) / 8             */

typedef struct ambe ambe_t;

/*
 * Open the vocoder on `device` at `baud` (DVstick 30 = 460800).
 * `rtscts` enables RS-232 hardware flow control (leave false for DVstick 30).
 * Returns NULL and logs to stderr on failure.
 */
ambe_t *ambe_open(const char *device, int baud, bool rtscts);
void    ambe_close(ambe_t *a);

/* Soft-reset the chip and wait for its READY packet. */
int ambe_reset(ambe_t *a);

/* Raw fd + modem-line control, for diagnostics. dtr/rts: 1 set, 0 clear, -1 leave. */
int ambe_fd(const ambe_t *a);
int ambe_set_lines(ambe_t *a, int dtr, int rts);

/* Query the chip's product id / version string into `out` (NUL-terminated). */
int ambe_product_id(ambe_t *a, char *out, size_t cap);
int ambe_version(ambe_t *a, char *out, size_t cap);

/* Configure the chip for DMR (RATEP 2450x1150) and init encoder+decoder. */
int ambe_configure_dmr(ambe_t *a);

/* Configure the chip for D-STAR (AMBE 2400x1200 with FEC, custom RATEP). The
 * same 9-byte channel frames + 160-sample PCM as DMR; only the chip rate/mode
 * differs. `noise_suppress` enables the AMBE-3000 built-in NS (bit 6). One stick
 * is one mode at a time — do not hold both DMR and D-STAR configs concurrently. */
int ambe_configure_dstar(ambe_t *a, int noise_suppress);

/*
 * Encode one 20 ms PCM frame (AMBE_PCM_SAMPLES host-endian int16, 8 kHz) into
 * AMBE channel bytes. Writes up to AMBE_DMR_BYTES into `out`; returns the byte
 * count on success or <0 on error.
 */
int ambe_encode(ambe_t *a, const int16_t *pcm, uint8_t *out, size_t out_cap);

/*
 * Decode one AMBE channel frame (`in_len` bytes, normally AMBE_DMR_BYTES) into
 * AMBE_PCM_SAMPLES host-endian int16 samples. Returns sample count or <0.
 */
int ambe_decode(ambe_t *a, const uint8_t *in, size_t in_len, int16_t *pcm);

#endif /* SVXBRIDGE_AMBE_H */
