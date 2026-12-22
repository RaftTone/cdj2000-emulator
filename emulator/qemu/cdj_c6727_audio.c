/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Ported from cdj-nxs2-qemu (Stijn Jacobs), hw/cdj/boards/cdj2000/dsp_audio_out.c at eea1e0f, to QEMU 11
 * and this machine; see cdj_c6727.h.
 */
#include "qemu/osdep.h"
#include "cdj_c6727_audio.h"
#include "cdj_host_audio.h"
#include "cdj_c6727.h"
#include "qemu/error-report.h"
#include "qemu/bswap.h"
#include "system/system.h"
#include "qemu/timer.h"
/*
 * Host playback of the older decks' DSP output.
 *
 * CDJ_DSP_AUDIO=1[:<ring_ms>][:<prefill_ms>][:<maxlat_ms>]
 *   The DSP sends 44.1 kHz stereo to the DAC over McASP1 as I2S, two 32-bit
 *   slots per frame, each word a left-aligned 24-bit sample. The sink and its
 *   rate control are the NXS2's, in cdj_host_audio.c.
 *
 * CDJ_DSP_PCM_TAP=<file.wav>
 *   Every frame the DSP sends to the DAC, in the order the dMAX sends them on
 *   the DSP's own clock, as 44.1 kHz 16-bit stereo: the file's time line is
 *   the deck's, with no ring, rate control or host clock in between, so a
 *   silence in it is a silence the DSP produced. The header's sizes are
 *   written every second of frames and at exit, so a run that ends in a
 *   kill (Windows has no SIGTERM: taskkill /F skips the exit notifiers)
 *   still leaves a WAV file. (This tap is ours, not cdj-nxs2-qemu's.) Its first
 *   frame and every 10 s of frames log the virtual clock ("PCM tap frame N
 *   at t=..."), to put the file on the same time line as the panel presses.
 *
 * CDJ_DSP_SPDIF_TAP=<file.wav>
 *   The same for McASP2, the S/PDIF transmitter: every frame the DSP sends to
 *   the coaxial digital out, same file format, same clock, same log lines
 *   ("S/PDIF tap frame N ..."). With both taps set, the analog and the
 *   digital out of one run can be compared frame for frame (the stock sends
 *   the same samples to both). Off unless the variable is set.
 */
#define DAC_MCASP       1
#define SPDIF_MCASP     2

typedef struct Tap {
    Notifier exit;
    FILE *f;
    uint64_t frames;
    const char *name;           /* "PCM" or "S/PDIF", for the log lines */
} Tap;

static CdjHostAudio *sink;
static Tap dac_tap = { .name = "PCM" };
static Tap spdif_tap = { .name = "S/PDIF" };

static void tap_header(FILE *f, uint64_t frames)
{
    uint32_t data = frames * 4 > UINT32_MAX - 36 ? UINT32_MAX - 36 : frames * 4;
    uint8_t h[44] = "RIFF\0\0\0\0WAVEfmt \x10\0\0\0\x01\0\x02\0"
                    "\x44\xac\0\0\x10\xb1\x02\0\x04\0\x10\0data";

    stl_le_p(h + 4, data + 36);
    stl_le_p(h + 40, data);
    fseek(f, 0, SEEK_SET);
    fwrite(h, 1, sizeof(h), f);
}

static void tap_close(Notifier *n, void *data)
{
    Tap *t = container_of(n, Tap, exit);

    if (t->f) {
        tap_header(t->f, t->frames);
        fclose(t->f);
        t->f = NULL;
        info_report("dsp: %s tap closed, %" PRIu64 " frames (%.3f s of DSP time)",
                    t->name, t->frames, t->frames / 44100.0);
    }
}

static void tap_open(Tap *t, const char *var)
{
    const char *path = getenv(var);

    if (!path || !*path) {
        return;
    }
    t->f = fopen(path, "wb");
    if (!t->f) {
        warn_report("dsp: cannot open %s %s", var, path);
        return;
    }
    tap_header(t->f, 0);
    fflush(t->f);
    t->exit.notify = tap_close;
    qemu_add_exit_notifier(&t->exit);
    info_report("dsp: %s tap -> %s", t->name, path);
}

static void tap_frame(Tap *t, uint32_t left, uint32_t right)
{
    uint8_t f[4];

    stw_le_p(f, (int32_t)left >> 16);
    stw_le_p(f + 2, (int32_t)right >> 16);
    fwrite(f, 1, sizeof(f), t->f);
    if (t->frames % 441000 == 0) {
        info_report("dsp: %s tap frame %" PRIu64 " at t=%.6f", t->name,
                    t->frames, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9);
    }
    if (++t->frames % 44100 == 0) {
        tap_header(t->f, t->frames);
        fseek(t->f, 0, SEEK_END);
        fflush(t->f);
    }
}
static uint32_t left_word;
static bool have_left;

void cdj_dsp_audio_arm(void)
{
    static const CdjHostAudioCfg cfg = {
        .env = "CDJ_DSP_AUDIO", .card = "cdj-dsp", .voice = "cdj-dsp-mcasp1",
        .label = "dsp", .source = "McASP1",
        /* Paused, the DSP program keeps sending the McASP buffer it last
         * filled: 15288 frames (two 7644-frame halves) at deck speed 1.0, bit
         * for bit, on both chips. Right after the stop it first sends the
         * buffer from 17880 frames back. */
        .loop = { .period = 15288, .replay = 17880,
                  .lag_min = 12000, .lag_max = 24000 },
    };

    sink = cdj_host_audio_open(&cfg);
    tap_open(&dac_tap, "CDJ_DSP_PCM_TAP");
    tap_open(&spdif_tap, "CDJ_DSP_SPDIF_TAP");
}

void cdj_dsp_audio_frame(unsigned mcasp, uint32_t left, uint32_t right)
{
    if (dac_tap.f && mcasp == DAC_MCASP) {
        tap_frame(&dac_tap, left, right);
    }
    if (spdif_tap.f && mcasp == SPDIF_MCASP) {
        tap_frame(&spdif_tap, left, right);
    }
    if (sink && mcasp == DAC_MCASP) {
        cdj_host_audio_put(sink, (int32_t)left >> 16, (int32_t)right >> 16);
    }
}

void cdj_dsp_audio_word(unsigned mcasp, uint32_t word)
{
    if (!sink || mcasp != DAC_MCASP) {
        return;
    }
    if (!have_left) {
        left_word = word;
        have_left = true;
        return;
    }
    have_left = false;
    cdj_dsp_audio_frame(mcasp, left_word, word);
}
