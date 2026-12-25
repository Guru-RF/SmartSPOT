/* fake_stick.h — a stand-in for the DVSI AMBE-3000 USB stick, for tests.
 *
 * It lives on a pseudo-terminal: the daemon's driver (src/bm/ambe.c) opens the
 * slave side exactly as it opens /dev/ttyUSB0 and speaks the same serial
 * packet protocol to a thread here. No real serial device is touched.
 *
 * It answers the packets the driver uses (soft reset, product id, version,
 * rate select, encoder mode, speech in / channel out, channel in / speech out)
 * and codes "audio" with the toy fixture codec (toy_codec.h) — it is a model of
 * the wire protocol and of the one-mode-at-a-time chip, not of AMBE itself.
 */
#ifndef SMARTSPOT_TEST_FAKE_STICK_H
#define SMARTSPOT_TEST_FAKE_STICK_H

#include <stdint.h>

typedef struct fake_stick fake_stick_t;

typedef enum {
	FS_MUTE = 0,      /* answer nothing (the driver times out after 2 s)     */
	FS_SHORT_ENCODE,  /* answer speech with a 49-bit (7-byte) channel packet  */
	FS_SHORT_DECODE,  /* answer channel packets with 80 samples               */
	FS_FAIL_RATEP,    /* refuse the D-STAR rate (status 1)                    */
	FS_GARBAGE,       /* put line noise in front of every answer              */
	FS_WRONG_TYPE,    /* answer speech with a control packet                  */
	FS_DELAY_MS,      /* take this long over every answer                     */
	FS_KNOBS
} fake_stick_knob_t;

typedef struct {
	int resets, prodid, verstring;
	int ratet, ratep, ecmode;      /* configuration packets seen              */
	int last_ecmode;               /* the last encoder mode word              */
	int bad_rate;                  /* a rate request that is not DMR / D-STAR */
	int mode_switches;             /* times the configured rate changed       */
	int enc[2], dec[2];            /* frames coded, per SSV_CODEC_*           */
	int proto_err;                 /* bytes that were not part of a packet    */
	int unconfigured;              /* voice packets before any rate was set   */
	int enc_mode_mismatch;         /* speech marked for one mode, coded in the other */
	int dec_mode_mismatch;         /* a frame of one mode decoded in the other */
} fake_stick_stats_t;

/* A tester marks which mode a PCM frame is meant for by putting one of these
 * in its last sample; the stick then counts frames coded in the wrong mode. */
#define FS_MARK_AMBE2 ((int16_t)11111)
#define FS_MARK_DSTAR ((int16_t)-11111)

fake_stick_t *fake_stick_new(void);                 /* NULL if no pty could be made */
const char   *fake_stick_path(const fake_stick_t *s); /* give this to the driver      */
void          fake_stick_set(fake_stick_t *s, fake_stick_knob_t k, int value);
void          fake_stick_stats(fake_stick_t *s, fake_stick_stats_t *out);
/* Pull the stick out: both ends of the line go away, every call then fails fast. */
void          fake_stick_unplug(fake_stick_t *s);
void          fake_stick_free(fake_stick_t *s);

#endif
