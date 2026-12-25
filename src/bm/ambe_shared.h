/*
 * ambe_shared.h — share ONE DVSI AMBE-3000 stick between backends (BrandMeister
 * DMR + D-STAR, and any future vocoder user).
 *
 * The chip is a single synchronous serial channel and DMR vs D-STAR need
 * different rate config, so the two backends cannot each hold their own ambe_t.
 * This wrapper owns the one stick behind a mutex and reconfigures it to the
 * caller's mode only on a HANDOVER (not per frame). Because the hotspot is
 * half-duplex, only one network is on-air at a time, so a mode keeps the stick
 * across its over and switches when the active network changes.
 *
 * Priority: a local-TX encode always wins the stick immediately (the operator
 * has priority); an inbound decode yields while the *other* mode is mid-stream
 * (its frame is dropped) so the active over is never interrupted mid-word.
 */
#ifndef SMARTSPOT_AMBE_SHARED_H
#define SMARTSPOT_AMBE_SHARED_H

#include <stddef.h>
#include <stdint.h>

typedef enum { AMBE_MODE_DMR = 0, AMBE_MODE_DSTAR = 1 } ambe_mode_t;

/* Returned by encode/decode when the call YIELDED: the other mode holds the
 * stick mid-stream and this frame should simply be dropped. Not a fault. Every
 * other negative return is a real failure (I/O, timeout, reconfigure). Distinct
 * from ambe.c's own -1/-2/-3 so callers can tell the two apart. */
#define AMBE_SHARED_BUSY (-16)

typedef struct ambe_shared ambe_shared_t;

/* Open + reset the stick and wrap it. `dstar_ns` = AMBE noise-suppress flag used
 * when configuring D-STAR mode. NULL on failure. */
ambe_shared_t *ambe_shared_open(const char *device, int baud, int dstar_ns);
void           ambe_shared_close(ambe_shared_t *s);

/* Encode one 8 kHz PCM frame in `mode`. Returns AMBE byte count, or <0 on error.
 * Encode preempts, so it never yields. */
int ambe_shared_encode(ambe_shared_t *s, ambe_mode_t mode,
                       const int16_t *pcm, uint8_t *out, size_t out_cap);

/* Decode one AMBE frame in `mode`. Returns PCM sample count; AMBE_SHARED_BUSY
 * if the other mode is mid-stream (caller drops the frame); another <0 on error. */
int ambe_shared_decode(ambe_shared_t *s, ambe_mode_t mode,
                       const uint8_t *in, size_t in_len, int16_t *pcm);

#endif /* SMARTSPOT_AMBE_SHARED_H */
