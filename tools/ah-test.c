/* SmartSPOT — hardware self-test (ah-test)
 *
 * A standalone, interactive bring-up tool to confirm the board, the SA818
 * chip(s) and the WM8960 audio path work — independent of the daemon. It:
 *
 *   1. programs UHF -> 434.925 MHz (and VHF -> 145.925 MHz if present), FM
 *      NARROW, no CTCSS, squelch 8 (simplex);
 *   2. records UHF (Left), then transmits (plays) it back on UHF;
 *   3. records VHF (Right), then transmits it back on VHF;
 *   4. transmits both at once (UHF=Left, VHF=Right).
 *
 * A mono hotspot only needs the UHF/Left steps; the VHF/Right steps simply
 * warn if no second chip is present.
 *
 * Audio is plain stereo S16_LE @48 kHz on the WM8960; UHF is the Left channel,
 * VHF is the Right channel. PTT is keyed via GPIO while playing.
 *
 * Reuses src/sa818.c, src/gpio.c, src/mixer.c, src/log.c.
 *
 * Build:  make ah-test
 * Run:    sudo ./ah-test            (defaults below; --help for options)
 *
 * Ported from AetherLink270-Base tools/aether-test.c.
 */
#include "sa818.h"
#include "gpio.h"
#include "mixer.h"
#include "log.h"

#include <getopt.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <alsa/asoundlib.h>

/* Channel mapping: index into the interleaved stereo frame. */
#define CH_UHF 0   /* Left  */
#define CH_VHF 1   /* Right */

#define RIDX_UHF 0 /* gpio/PTT slot for UHF */
#define RIDX_VHF 1 /* gpio/PTT slot for VHF */

#define UHF_WAV "/tmp/ah-uhf.wav"
#define VHF_WAV "/tmp/ah-vhf.wav"

#define RATE       48000
#define PERIOD     960          /* 20 ms */
#define TX_DELAY_US 200000      /* carrier settle before audio */
#define TX_TAIL_US  150000      /* hold carrier after audio    */

/* ---- options ---- */
static struct {
    const char *audio_dev;   /* NULL = auto-detect the WM8960 card */
    const char *chip;
    const char *uhf_serial;
    const char *vhf_serial;
    int  uhf_ptt;
    int  vhf_ptt;
    int  ptt_active_low;
    double seconds;
} opt = {
    .audio_dev = NULL,         /* auto-detect WM8960 unless --audio is given */
    .chip      = "/dev/gpiochip0",
    .uhf_serial = "/dev/serial0",
    .vhf_serial = "/dev/ttyAMA2",
    .uhf_ptt = 16,
    .vhf_ptt = 7,      /* dual-band transceiver HAT: VHF PTT on GPIO7 */
    .ptt_active_low = 1,
    .seconds = 5.0,
};

/* ---- small helpers ---- */

static void wait_enter(const char *msg)
{
    printf("\n>>> %s\n    [Enter to continue] ", msg);
    fflush(stdout);
    int c;
    while ((c = getchar()) != '\n' && c != EOF) { }
}

static void derive_card(const char *dev, char *out, size_t cap)
{
    const char *colon = strchr(dev, ':');
    snprintf(out, cap, "hw:%s", colon ? colon + 1 : "0");
}

/* Find the ALSA card index whose id/name contains "wm8960", regardless of
 * probe order — so the onboard Headphones/HDMI/USB cards can stay enabled and
 * be used for other things. Returns the card index, or -1 if not found. */
static int find_wm8960_card(void)
{
    int card = -1;
    while (snd_card_next(&card) == 0 && card >= 0) {
        char hw[16];
        snprintf(hw, sizeof hw, "hw:%d", card);
        snd_ctl_t *ctl;
        if (snd_ctl_open(&ctl, hw, 0) < 0)
            continue;
        snd_ctl_card_info_t *info;
        snd_ctl_card_info_alloca(&info);
        if (snd_ctl_card_info(ctl, info) == 0) {
            const char *id   = snd_ctl_card_info_get_id(info);
            const char *name = snd_ctl_card_info_get_name(info);
            if ((id && strcasestr(id, "wm8960")) || (name && strcasestr(name, "wm8960"))) {
                snd_ctl_close(ctl);
                return card;
            }
        }
        snd_ctl_close(ctl);
    }
    return -1;
}

/* ---- WAV (mono 16-bit) ---- */

static int write_wav(const char *path, const int16_t *pcm, uint32_t n, uint32_t rate)
{
    FILE *f = fopen(path, "wb");
    if (!f) { log_error("cannot write %s", path); return -1; }
    uint32_t data_bytes = n * 2u;
    uint32_t byte_rate  = rate * 2u;
    uint32_t riff       = 36u + data_bytes;
    uint32_t fmt_size   = 16u;
    uint16_t fmt = 1, ch = 1, block_align = 2, bits = 16;
    fwrite("RIFF", 1, 4, f); fwrite(&riff, 4, 1, f);
    fwrite("WAVE", 1, 4, f);
    fwrite("fmt ", 1, 4, f); fwrite(&fmt_size, 4, 1, f);
    fwrite(&fmt, 2, 1, f);   fwrite(&ch, 2, 1, f);
    fwrite(&rate, 4, 1, f);  fwrite(&byte_rate, 4, 1, f);
    fwrite(&block_align, 2, 1, f); fwrite(&bits, 2, 1, f);
    fwrite("data", 1, 4, f); fwrite(&data_bytes, 4, 1, f);
    fwrite(pcm, 2, n, f);
    fclose(f);
    return 0;
}

/* Reads our own 44-byte-header WAV. Returns malloc'd samples, count in *n_out. */
static int16_t *read_wav(const char *path, uint32_t *n_out)
{
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    if (sz <= 44) { fclose(f); return NULL; }
    fseek(f, 44, SEEK_SET);
    uint32_t n = (uint32_t)((sz - 44) / 2);
    int16_t *buf = malloc((size_t)n * 2);
    if (buf && fread(buf, 2, n, f) != n) { free(buf); buf = NULL; }
    fclose(f);
    if (buf) *n_out = n;
    return buf;
}

static int16_t *make_tone(double secs, double freq, uint32_t *n_out)
{
    uint32_t n = (uint32_t)(RATE * secs);
    int16_t *b = malloc((size_t)n * 2);
    for (uint32_t i = 0; i < n; i++)
        b[i] = (int16_t)(8000.0 * sin(2.0 * M_PI * freq * (double)i / RATE));
    *n_out = n;
    return b;
}

/* ---- ALSA ---- */

static snd_pcm_t *open_pcm(snd_pcm_stream_t dir)
{
    snd_pcm_t *pcm;
    int err = snd_pcm_open(&pcm, opt.audio_dev, dir, 0);
    if (err < 0) { log_error("snd_pcm_open(%s): %s", opt.audio_dev, snd_strerror(err)); return NULL; }

    snd_pcm_hw_params_t *hw;
    snd_pcm_hw_params_alloca(&hw);
    snd_pcm_hw_params_any(pcm, hw);
    snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED);
    snd_pcm_hw_params_set_format(pcm, hw, SND_PCM_FORMAT_S16_LE);
    snd_pcm_hw_params_set_channels(pcm, hw, 2);
    unsigned int rate = RATE;
    snd_pcm_hw_params_set_rate_near(pcm, hw, &rate, 0);
    snd_pcm_uframes_t period = PERIOD;
    snd_pcm_hw_params_set_period_size_near(pcm, hw, &period, 0);
    snd_pcm_uframes_t buffer = PERIOD * 4;
    snd_pcm_hw_params_set_buffer_size_near(pcm, hw, &buffer);
    if ((err = snd_pcm_hw_params(pcm, hw)) < 0) {
        log_error("hw_params: %s", snd_strerror(err));
        snd_pcm_close(pcm);
        return NULL;
    }
    snd_pcm_prepare(pcm);
    return pcm;
}

/* Capture `secs` of audio from one channel; the other channel is dropped
 * (muted) so the recording is single-band. Writes a mono WAV. */
static int record_channel(int ch, double secs, const char *path)
{
    snd_pcm_t *pcm = open_pcm(SND_PCM_STREAM_CAPTURE);
    if (!pcm) return -1;

    uint32_t total = (uint32_t)(RATE * secs);
    int16_t *mono = malloc((size_t)total * 2);
    int16_t stereo[PERIOD * 2];
    uint32_t got = 0;

    snd_pcm_start(pcm);
    while (got < total) {
        snd_pcm_sframes_t r = snd_pcm_readi(pcm, stereo, PERIOD);
        if (r < 0) {
            snd_pcm_prepare(pcm);
            snd_pcm_start(pcm);
            continue;
        }
        for (snd_pcm_sframes_t i = 0; i < r && got < total; i++)
            mono[got++] = stereo[2 * i + ch];   /* keep target channel only */
    }
    snd_pcm_drop(pcm);
    snd_pcm_close(pcm);

    int rc = write_wav(path, mono, total, RATE);
    free(mono);
    log_info("recorded %.1f s to %s (%s only)", secs, path, ch == CH_UHF ? "UHF/Left" : "VHF/Right");
    return rc;
}

/* Play uhf and/or vhf clips simultaneously (NULL = silent on that channel),
 * keying the matching PTT(s) around the transmission. */
static void play_channels(gpio_t *g, const int16_t *uhf, uint32_t un,
                          const int16_t *vhf, uint32_t vn)
{
    if (uhf) gpio_ptt_set(g, RIDX_UHF, true);
    if (vhf) gpio_ptt_set(g, RIDX_VHF, true);
    usleep(TX_DELAY_US);

    snd_pcm_t *pcm = open_pcm(SND_PCM_STREAM_PLAYBACK);
    if (pcm) {
        uint32_t maxn = un > vn ? un : vn;
        int16_t stereo[PERIOD * 2];
        for (uint32_t pos = 0; pos < maxn; pos += PERIOD) {
            uint32_t frames = (maxn - pos) < PERIOD ? (maxn - pos) : PERIOD;
            for (uint32_t i = 0; i < frames; i++) {
                stereo[2 * i + CH_UHF] = (uhf && pos + i < un) ? uhf[pos + i] : 0;
                stereo[2 * i + CH_VHF] = (vhf && pos + i < vn) ? vhf[pos + i] : 0;
            }
            snd_pcm_sframes_t w = snd_pcm_writei(pcm, stereo, frames);
            if (w < 0) snd_pcm_prepare(pcm);
        }
        snd_pcm_drain(pcm);
        snd_pcm_close(pcm);
    }

    usleep(TX_TAIL_US);
    if (uhf) gpio_ptt_set(g, RIDX_UHF, false);
    if (vhf) gpio_ptt_set(g, RIDX_VHF, false);
}

/* Load a clip, or synthesize a tone if the recording is missing. */
static int16_t *load_or_tone(const char *path, double tone_hz, uint32_t *n)
{
    int16_t *s = read_wav(path, n);
    if (!s) {
        log_warn("%s missing; using a %.0f Hz test tone instead", path, tone_hz);
        s = make_tone(3.0, tone_hz, n);
    }
    return s;
}

/* ---- radio programming ---- */

static int program_radio(const char *port, uint32_t freq_hz, const char *label)
{
    sa818_t *dev = sa818_open(port, SA818_DEFAULT_BAUD);
    if (!dev) { log_error("%s: cannot open %s", label, port); return -1; }
    /* bw=0 (NARROW/12.5k), ctcss none, squelch 8, simplex */
    int ok = sa818_set_group(dev, 0, freq_hz, freq_hz, 0, 0, 8);
    sa818_set_filter(dev, 0, 0, 0);   /* enable all filters (emphasis/HPF/LPF) */
    sa818_set_volume(dev, 6);
    log_info("%s: %.4f MHz FM NARROW, no CTCSS, squelch 8, filters ON (module firmware: %s)",
             label, freq_hz / 1e6, sa818_firmware(dev)[0] ? sa818_firmware(dev) : "not told");
    sa818_close(dev);
    return ok;
}

static void usage(const char *a0)
{
    printf("SmartSPOT hardware self-test\n"
           "Usage: %s [options]\n"
           "  --audio DEV     ALSA device          (default: auto-detect WM8960)\n"
           "  --chip PATH     gpiochip             (default %s)\n"
           "  --uhf-serial P  UHF SA818 serial     (default %s)\n"
           "  --vhf-serial P  VHF SA818 serial     (default %s)\n"
           "  --uhf-ptt N     UHF PTT gpio line    (default %d)\n"
           "  --vhf-ptt N     VHF PTT gpio line    (default %d)\n"
           "  --ptt-active-high  PTT is active-high (default active-low)\n"
           "  --seconds N     record duration secs (default %.0f)\n"
           "  -h, --help\n",
           a0, opt.chip, opt.uhf_serial, opt.vhf_serial,
           opt.uhf_ptt, opt.vhf_ptt, opt.seconds);
}

int main(int argc, char **argv)
{
    static struct option lo[] = {
        {"audio",          required_argument, 0, 'a'},
        {"chip",           required_argument, 0, 'c'},
        {"uhf-serial",     required_argument, 0, 'u'},
        {"vhf-serial",     required_argument, 0, 'v'},
        {"uhf-ptt",        required_argument, 0, 'U'},
        {"vhf-ptt",        required_argument, 0, 'V'},
        {"ptt-active-high",no_argument,       0, 'A'},
        {"seconds",        required_argument, 0, 's'},
        {"help",           no_argument,       0, 'h'},
        {0,0,0,0}
    };
    int c;
    while ((c = getopt_long(argc, argv, "a:c:u:v:U:V:As:h", lo, NULL)) != -1) {
        switch (c) {
        case 'a': opt.audio_dev = optarg; break;
        case 'c': opt.chip = optarg; break;
        case 'u': opt.uhf_serial = optarg; break;
        case 'v': opt.vhf_serial = optarg; break;
        case 'U': opt.uhf_ptt = atoi(optarg); break;
        case 'V': opt.vhf_ptt = atoi(optarg); break;
        case 'A': opt.ptt_active_low = 0; break;
        case 's': opt.seconds = atof(optarg); break;
        case 'h': usage(argv[0]); return 0;
        default:  usage(argv[0]); return 2;
        }
    }
    log_set_level(LOG_INFO);

    /* Resolve the audio device: auto-detect the WM8960 by name unless the user
     * forced one with --audio. Card numbering is not stable. */
    char dev_auto[24];
    if (!opt.audio_dev) {
        int card = find_wm8960_card();
        if (card < 0) {
            log_warn("WM8960 sound card not found by name; falling back to card 0");
            card = 0;
        } else {
            log_info("WM8960 detected on ALSA card %d", card);
        }
        snprintf(dev_auto, sizeof dev_auto, "plughw:%d", card);
        opt.audio_dev = dev_auto;
    }

    printf("===========================================================\n");
    printf(" SmartSPOT hardware self-test\n");
    printf("   UHF: %s  PTT gpio %d   (Left  / 434.925 MHz)\n", opt.uhf_serial, opt.uhf_ptt);
    printf("   VHF: %s  PTT gpio %d   (Right / 145.925 MHz)\n", opt.vhf_serial, opt.vhf_ptt);
    printf("   audio %s   gpiochip %s   PTT active-%s\n", opt.audio_dev, opt.chip,
           opt.ptt_active_low ? "low" : "high");
    printf("===========================================================\n");

    /* WM8960 levels: output (DAC -> radio) 77%, receive (radio -> ADC) 65%,
     * both channels. WM8960 stays flat (ALC/deemphasis/HPF off). */
    char card[32];
    derive_card(opt.audio_dev, card, sizeof card);
    mixer_apply_raw_audio(card, 77, 65);

    /* GPIO PTT for both radios */
    gpio_t *g = gpio_open(opt.chip);
    if (!g) return 1;
    gpio_ptt_init(g, RIDX_UHF, (unsigned)opt.uhf_ptt, opt.ptt_active_low);
    gpio_ptt_init(g, RIDX_VHF, (unsigned)opt.vhf_ptt, opt.ptt_active_low);

    /* program the chip(s) */
    if (program_radio(opt.uhf_serial, 434925000u, "UHF") != 0)
        log_warn("UHF programming reported an error (continuing)");
    if (program_radio(opt.vhf_serial, 145925000u, "VHF") != 0)
        log_warn("VHF programming reported an error (continuing — fine on a mono unit)");

    /* ---- UHF record / play ---- */
    wait_enter("RECORD UHF: send a signal on 434.925 MHz now (the VHF input is muted)");
    record_channel(CH_UHF, opt.seconds, UHF_WAV);

    wait_enter("PLAY UHF: transmit the UHF recording (listen on 434.925 MHz)");
    {
        uint32_t n; int16_t *s = load_or_tone(UHF_WAV, 1000.0, &n);
        play_channels(g, s, n, NULL, 0);
        free(s);
    }

    /* ---- VHF record / play ---- */
    wait_enter("RECORD VHF: send a signal on 145.925 MHz now (the UHF input is muted)");
    record_channel(CH_VHF, opt.seconds, VHF_WAV);

    wait_enter("PLAY VHF: transmit the VHF recording (listen on 145.925 MHz)");
    {
        uint32_t n; int16_t *s = load_or_tone(VHF_WAV, 1200.0, &n);
        play_channels(g, NULL, 0, s, n);
        free(s);
    }

    /* ---- both at once ---- */
    wait_enter("PLAY BOTH: transmit UHF and VHF simultaneously");
    {
        uint32_t un, vn;
        int16_t *u = load_or_tone(UHF_WAV, 1000.0, &un);
        int16_t *v = load_or_tone(VHF_WAV, 1200.0, &vn);
        play_channels(g, u, un, v, vn);
        free(u); free(v);
    }

    printf("\nSelf-test complete. If you heard each transmission and the\n"
           "recordings played back, the chip(s), GPIO PTT and audio path work.\n");
    gpio_close(g);
    return 0;
}
