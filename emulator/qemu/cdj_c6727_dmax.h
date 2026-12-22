/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef CDJ2000_DSP_DMAX_H
#define CDJ2000_DSP_DMAX_H
#include "qemu/osdep.h"

#define DMAX_BASE       0x60000000u
#define DMAX_SIZE       0x03000000u     /* control, then MAX0 and MAX1 */

typedef struct CdjDmax {
    uint32_t ctl[0x40];
    uint32_t max[2][0x4000];            /* microcode, then parameter RAM at +0x2000 words */
    uint32_t enabled;                   /* set through DEER, cleared through DEDR */
    uint32_t high_priority;             /* set through DEHPR, cleared through DELPR */
    uint32_t detr;
    int64_t audio_deadline_ns;          /* DSP clock; 0 = not started */
    bool audio_tx_up;                   /* McASP1 and McASP2 transmit sections released */
    uint64_t audio_halves, audio_overruns;
    /* Called for each frame the McASPs send; NULL discards the audio. */
    void (*audio_frame)(void *chip, unsigned mcasp, uint32_t left,
                        uint32_t right);
    /* The chip's side: DSP memory by address, and the CPU interrupt lines. */
    uint8_t *(*ram)(void *chip, uint32_t addr);
    void (*set_irq)(void *chip, int line, int level);
    /* A transfer has written DSP memory [addr, addr + len). */
    void (*stored)(void *chip, uint32_t addr, uint32_t len);
    void *chip;

    /* The DSP clock now, between chunks (the strict McASP and timed
     * transfers need it). */
    int64_t (*now_ns)(void *chip);
    /* CDJ_C6727_MCASP_STRICT: the transmitters run on their own clock. A
     * half goes out at its deadline whether the core refilled it or not
     * (audio_late counts those), and COUNT2 of the active count word counts
     * the frames down between deadlines. */
    bool strict;
    uint64_t audio_late;
    /* CDJ_C6727_DMAX_MBPS: a software transfer's TCC comes after its bytes
     * at this rate (MB/s = bytes per us), one transfer at a time per MAX;
     * 0 = at once. The data is copied when the event comes. */
    uint32_t bytes_per_us;
    /* CDJ_C6727_BUS, in place of that rate: the chip's times for 64 bytes from
     * src to dst, and for how much of it they hold the SDRAM (0: they do not). */
    void (*quantum)(void *chip, uint32_t src, uint32_t dst, bool scattered,
                    int64_t *ns, int64_t *hold_ns);
    uint64_t iram_words;                /* moved from or to internal RAM */
    /* CDJ_C6727_LOAD: a McASP half has just started at @start_ns; the core
     * now has until the next one to fill @next. NULL: off. */
    void (*audio_half)(void *chip, unsigned mcasp, uint32_t sending,
                       uint32_t next, int64_t start_ns);
    uint64_t moved;                     /* bytes of the last dmax_sync */
    uint64_t sw_transfers, sw_wait_ns;
    int64_t busy_until_ns[2];
    struct {
        int64_t due_ns, start_ns, quantum_ns, hold_ns;
        unsigned reg;                   /* CTL_DTCR0 or CTL_DTCR1 */
        uint32_t bits;
    } pending[8];
    unsigned npending;
} CdjDmax;

uint32_t cdj_dmax_read(CdjDmax *d, uint32_t addr);
void cdj_dmax_write(CdjDmax *d, uint32_t addr, uint32_t val);
/* The CPU's write to the event trigger register (DETR, control register 9). */
void cdj_dmax_detr(CdjDmax *d, uint32_t val);

/* The McASPs' transmitters are running or not; the audio events need both it
 * and the event enable bits. */
void cdj_dmax_audio_tx(CdjDmax *d, bool up);
/* The DSP clock has reached @dsp_ns: send the McASP halves that are due. */
void cdj_dmax_audio_run(CdjDmax *d, int64_t dsp_ns);
/* The DSP clock has reached @dsp_ns: complete the timed transfers due. */
void cdj_dmax_tick(CdjDmax *d, int64_t dsp_ns);
/* How long the transfer running at @now_ns still holds the SDRAM in its
 * present 64 bytes; -1 when none uses the SDRAM. */
int64_t cdj_dmax_hold_left(const CdjDmax *d, int64_t now_ns);
void cdj_dmax_report(CdjDmax *d);
#endif
