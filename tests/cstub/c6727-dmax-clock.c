/* SPDX-License-Identifier: GPL-2.0-or-later */
/* emulator/qemu/cdj_c6727_dmax.c: the McASP halves keep the DSP clock's
 * time when the core is late for one. tests/test_c6727_pace.py. */
#include <assert.h>
#include "cdj_c6727_dmax.h"

void info_report(const char *format, ...) { (void)format; }
void warn_report(const char *format, ...) { (void)format; }
static void no_irq(void *chip, int line, int level)
{
    (void)chip; (void)line; (void)level;
}
static uint8_t *no_ram(void *chip, uint32_t addr)
{
    (void)chip; (void)addr;
    return NULL;
}

/* Halves sent over @ms of DSP time, run in the core's 100 us chunks, with
 * the core late (the transmit TCC left set) for @late_ms from 500 ms on. */
static uint64_t halves(int ms, int late_ms, uint64_t *late)
{
    static CdjDmax d;
    int64_t t;

    memset(&d, 0, sizeof(d));
    d.set_irq = no_irq;
    d.ram = no_ram;
    d.enabled = 1u << 6 | 1u << 8;      /* event entries 0: TCC 0, DTCR0 bit 0 */
    cdj_dmax_audio_tx(&d, true);
    for (t = 100000; t <= (int64_t)ms * 1000000; t += 100000) {
        d.ctl[0x80 / 4] = t >= 500000000 && t < 500000000 + late_ms * 1000000LL;
        cdj_dmax_audio_run(&d, t);
    }
    *late = d.audio_overruns;
    return d.audio_halves;
}

static uint8_t sdram[64];
static uint8_t *one_ram(void *chip, uint32_t addr)
{
    (void)chip;
    return addr - 0x80000000u < sizeof(sdram) ? sdram + (addr - 0x80000000u) : NULL;
}
static int64_t at_1000(void *chip) { (void)chip; return 1000; }
static void stored(void *chip, uint32_t addr, uint32_t len)
{
    (void)chip; (void)addr; (void)len;
}
static void quantum(void *chip, uint32_t src, uint32_t dst, bool scattered,
                    int64_t *ns, int64_t *hold_ns)
{
    (void)chip; (void)src; (void)dst;
    assert(!scattered);
    *ns = 100;
    *hold_ns = 40;
}

/* A software transfer in quanta: it holds the SDRAM for the first part of
 * each 64 bytes, and completes after the last. */
static void shared_bus(void)
{
    static CdjDmax d;
    uint32_t *te = &d.max[1][0x2000 + 0x40];

    d.set_irq = no_irq;
    d.ram = one_ram;
    d.stored = stored;
    d.now_ns = at_1000;
    d.quantum = quantum;
    d.enabled = 1;
    d.ctl[0x08 / 4] = 1;                                /* DEPR: rising */
    d.max[1][0x2000] = 1u << 29 | 1u << 22 | 2u << 16 | 0x40 << 8 | 3;
    te[0] = 0x80000000;
    te[1] = 0x80000020;
    te[2] = 1u << 16 | 1u << 8 | 8;                     /* 8 words */
    te[3] = 0x00010001;
    cdj_dmax_detr(&d, 1);
    assert(d.npending == 1 && !d.ctl[0x80 / 4]);
    assert(cdj_dmax_hold_left(&d, 1010) == 30);
    assert(cdj_dmax_hold_left(&d, 1045) == 0);
    assert(cdj_dmax_hold_left(&d, 1050) == -1);         /* 32 bytes: half a quantum */
    cdj_dmax_tick(&d, 1050);
    assert(d.ctl[0x80 / 4] == 1);
}

int main(void)
{
    shared_bus();
    const int64_t half = 16 * 1000000000LL / 44100;
    uint64_t on_time, late, n;

    on_time = halves(1000, 0, &late);
    assert(late == 0);
    /* One half every 16 frames of 44.1 kHz from the first, due one half in. */
    assert(on_time == (uint64_t)((1000000000 - 100000) / half));
    /* A core 2 ms late delays halves; the McASP's clock does not move. */
    n = halves(1000, 2, &late);
    assert(late > 0);
    assert(n == on_time);
    /* A core 100 ms late: the missed halves are not replayed faster than
     * 44.1 kHz; the clock restarts where the core is, about 100 ms short. */
    n = halves(1000, 100, &late);
    assert(n < on_time - (uint64_t)(90000000 / half));
    assert(n > on_time - (uint64_t)(110000000 / half));
    return 0;
}
