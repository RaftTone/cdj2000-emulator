/*
 * Pioneer CDJ-2000 MAIN board -- hardware that fails at power-on.
 *
 * The board model is a player in good order: the USB STOP key is up, the DSP
 * answers at once and its host port never holds the bus.  These switches take
 * that away, one fault each:
 *
 *   CDJ_USB_STOP_HELD_S=<s>
 *       the key's line (port I bit 1, active low) is held from power-on for
 *       <s> guest seconds, while the panel keeps sending.
 *   CDJ_DSP_HINT_BUSY_S=[<from>:]<to>
 *       the DSP's HINT line reads high, "no answer", from guest second <from>
 *       (0) to <to>; <to> < 0 is for good.
 *   CDJ_DSP_HPI_STALL=<first>:<count>:<release>
 *       DMA number <first> into the HPI (1 = the first of the DSP's boot) and
 *       the <count> - 1 after it (< 0: all) stop on a bus cycle whose ready
 *       never comes, and take the CPU with them (below).
 *       <first> 0: the DSP is dead from power-on, HINT never comes and any
 *       access to the HPI hangs.
 *       <release> 1: the DSP's RESET pin, low with the channel stopped, ends
 *       the cycle, and the pin high again with the HPI boot pins boots the
 *       DSP; 2: it ends the cycle, the DSP never comes back; 0: it does
 *       nothing.
 *   CDJ_DSP_HPI_HANG=1
 *       the DMA half alone: no DMA into the HPI ever ends, the CPU runs on
 *       and polls.  CDJ_DSP_HPI_STALL, if set too, wins.
 *   CDJ_DSP_RDY_ALWAYS=1
 *       a wait register of area 3 with IW = 0 changes nothing (below).
 *   CDJ_DSP_BOOT_LOG=1
 *       logs the writes of the DSP's boot pins and RESET.
 *
 * What a stuck cycle does.  The HPI is on the SH7764's external bus, which has
 * a ready input and no time limit (manual, section 11); the SDRAM shares that
 * bus and its arbiter.  So while a cycle is stuck every access to either hangs
 * the CPU for good, instruction fetches included, and only what the cache
 * already holds still runs: the model takes the lines around the store that
 * started the DMA, two before its line and two after.  That the SDRAM hangs
 * with it is an inference from the manual, not a measurement.
 *
 * CS3WCR with IW = 0: "external wait by the RDY pin is not possible" (manual
 * 11.4.14), so an access to the HPI ends by itself: reads give junk, writes are
 * lost.  This too is the manual's word, not a measurement.
 *
 * With CDJ_DSP_CORE=c6727 the RESET pin does not restart the core, so a
 * <release> of 1 is only of use with the behavioural DSP.
 *
 * Copyright (C) 2026 RaftTone
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/timer.h"
#include "cpu.h"
#include "exec/cpu-common.h"
#include "accel/tcg/cpu-loop.h"
#include "hw/core/cpu.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "cdj2000_faults.h"

#define HPI_BASE        0x0c000000
#define HPI_SIZE        0x00100000
#define RAM_BASE        0x04000000
#define RAM_END         0x08000000
#define CACHE_LINE      32
#define CACHED_LINES    (5 * CACHE_LINE)
#define CACHED_SIZE     0x2000          /* two pages: the lines may cross */
/* A page of area 6 nothing is on: "bra . ; nop", where a hung CPU stands. */
#define HANG_BASE       0x1b000000

#define PORT_H_CTRL     0xfff1001c
#define PORT_F          0xfff10054      /* bit 6: the DSP's RESET, active low */
#define PORT_F_RESET    0x0040
#define PORT_H          0xfff1005c      /* the DSP's boot pins */
#define PORT_H_BOOT     0x0087          /* bit 7 low, bits 2:0 = 5: HPI boot */
#define PORT_H_HPI      0x0005

static struct {
    int64_t usb_stop_until;             /* ns; 0 = not held */
    bool usb_stop_logged;

    int64_t hint_from, hint_to;         /* ns; to < 0 = for good */
    bool hint_on, hint_logged_on, hint_logged_off;

    bool boot_log;

    bool hpi_on;                        /* one of the two HPI switches is set */
    bool bus;                           /* a stuck DMA takes the bus along */
    bool rdy_always;
    int first, count, release, seen;
    bool stuck;                         /* a cycle is on the bus and stays */
    bool dsp_down;                      /* in reset, or dead */
    bool no_rdy;                        /* CS3WCR.IW = 0 */
    bool hang_logged;
    const uint32_t *chcr;               /* of the stuck channel */
    uint16_t port_h;
    MemoryRegion hpi, sdram, cached, hang;
    bool bus_mapped;
} f;

static double cdj_fault_now(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9;
}

/*
 * The CPU's bus cycle never ends.  It stands in a loop of its own with every
 * interrupt blocked rather than halted: guest time then runs on, and the GUI,
 * which shares it, shows what a player with a hung MAIN shows.
 */
static void cdj_fault_hang_cpu(const char *what, hwaddr address)
{
    CPUState *cs = current_cpu;
    CPUSH4State *env;

    if (!cs || !cs->running) {
        /* The monitor or a device; under -icount its timers run on the CPU's
           own thread, so current_cpu alone does not tell. */
        return;
    }
    if (cs->mem_io_pc) {
        cpu_restore_state(cs, cs->mem_io_pc);
    }
    env = cpu_env(cs);
    if (!f.hang_logged) {
        f.hang_logged = true;
        fprintf(stderr, "cdj2000: CPU HANGS: %s %#010x, pc=%#x pr=%#x, %s, "
                "t=%.6f s\n", what, (unsigned)address, env->pc, env->pr,
                f.stuck ? "the bus is stuck" : "the DSP does not answer",
                cdj_fault_now());
    }
    env->pc = HANG_BASE | 0xa0000000;
    env->flags = 0;                     /* no delay slot pending */
    cpu_write_sr(env, env->sr | (1u << SR_MD) | (1u << SR_BL) | 0xf0);
    cs->exception_index = -1;
    cpu_loop_exit(cs);
}

static uint64_t cdj_fault_bus_read(void *opaque, hwaddr offset, unsigned size)
{
    MemoryRegion *region = opaque;

    if (f.no_rdy && region == &f.hpi && !f.stuck) {
        return ~0ull;                   /* junk */
    }
    cdj_fault_hang_cpu("read of", region->addr + offset);
    return 0;
}

static void cdj_fault_bus_write(void *opaque, hwaddr offset, uint64_t value,
                                unsigned size)
{
    MemoryRegion *region = opaque;

    if (f.no_rdy && region == &f.hpi && !f.stuck) {
        return;                         /* lost */
    }
    cdj_fault_hang_cpu("write to", region->addr + offset);
}

static const MemoryRegionOps cdj_fault_bus_ops = {
    .read = cdj_fault_bus_read,
    .write = cdj_fault_bus_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8 },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

static void cdj_fault_bad(const char *name, const char *value,
                          const char *want)
{
    error_report("cdj2000: %s=%s: want %s", name, value, want);
    exit(1);
}

/* A whole decimal number; false on anything else. */
static bool cdj_fault_seconds(const char *text, int64_t *ns)
{
    char *end;
    double s = strtod(text, &end);

    *ns = s < 0 ? -1 : (int64_t)(s * 1e9);
    return end != text && !*end;
}

void cdj_faults_init(MemoryRegion *system, bool nxs)
{
    static const uint8_t spin[4] = { 0xfe, 0xaf, 0x09, 0x00 };
    const char *stop = getenv("CDJ_USB_STOP_HELD_S");
    const char *hint = getenv("CDJ_DSP_HINT_BUSY_S");
    const char *stall = getenv("CDJ_DSP_HPI_STALL");
    const char *hang = getenv("CDJ_DSP_HPI_HANG");
    char tail;

    if (nxs) {
        if (stop || hint || stall || hang) {
            warn_report("cdj2000: the power-on fault switches are the original "
                        "CDJ-2000's; ignored on the NXS profile");
        }
        return;
    }
    if (stop && *stop && (!cdj_fault_seconds(stop, &f.usb_stop_until)
                          || f.usb_stop_until < 0)) {
        cdj_fault_bad("CDJ_USB_STOP_HELD_S", stop, "seconds");
    }
    if (hint && *hint) {
        g_auto(GStrv) part = g_strsplit(hint, ":", 2);
        const char *to = part[1] ? part[1] : part[0];

        if ((part[1] && (!cdj_fault_seconds(part[0], &f.hint_from)
                         || f.hint_from < 0))
            || !cdj_fault_seconds(to, &f.hint_to)) {
            cdj_fault_bad("CDJ_DSP_HINT_BUSY_S", hint, "[<from>:]<to> seconds");
        }
        f.hint_on = true;
    }
    f.boot_log = getenv("CDJ_DSP_BOOT_LOG") != NULL;
    f.rdy_always = getenv("CDJ_DSP_RDY_ALWAYS") != NULL;
    if (stall && *stall) {
        if (sscanf(stall, "%d:%d:%d%c", &f.first, &f.count, &f.release,
                   &tail) != 3
            || f.first < 0 || f.release < 0 || f.release > 2) {
            cdj_fault_bad("CDJ_DSP_HPI_STALL", stall,
                          "<first>:<count>:<release 0|1|2>");
        }
        f.hpi_on = f.bus = true;
        if (f.first == 0) {
            f.dsp_down = true;
            f.release = 2;
        }
        memory_region_init_io(&f.hpi, NULL, &cdj_fault_bus_ops, &f.hpi,
                              "cdj2000.hpi-hang", HPI_SIZE);
        memory_region_set_enabled(&f.hpi, f.dsp_down);
        memory_region_add_subregion_overlap(system, HPI_BASE, &f.hpi, 100);
        memory_region_init_ram(&f.hang, NULL, "cdj2000.cpu-hang", 0x1000,
                               &error_fatal);
        memcpy(memory_region_get_ram_ptr(&f.hang), spin, sizeof(spin));
        memory_region_add_subregion(system, HANG_BASE, &f.hang);
    } else if (hang && *hang && strcmp(hang, "0")) {
        f.hpi_on = true;
        f.first = 1;
        f.count = -1;
    }
}

bool cdj_fault_usb_stop_held(void)
{
    if (!f.usb_stop_until) {
        return false;
    }
    if (qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) < f.usb_stop_until) {
        return true;
    }
    if (!f.usb_stop_logged) {
        f.usb_stop_logged = true;
        fprintf(stderr, "cdj2000: USB STOP released at t=%.3f s\n",
                cdj_fault_now());
    }
    return false;
}

bool cdj_fault_hint_high(void)
{
    int64_t now;

    if (f.dsp_down) {
        return true;
    }
    if (!f.hint_on) {
        return false;
    }
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (now >= f.hint_from && (f.hint_to < 0 || now < f.hint_to)) {
        if (!f.hint_logged_on) {
            f.hint_logged_on = true;
            fprintf(stderr, "cdj2000: DSP HINT held high from t=%.3f s\n",
                    now / 1e9);
        }
        return true;
    }
    if (f.hint_logged_on && !f.hint_logged_off) {
        f.hint_logged_off = true;
        fprintf(stderr, "cdj2000: DSP HINT released at t=%.3f s\n", now / 1e9);
    }
    return false;
}

/*
 * From here on only the cache lines around <pc> run; see the top.  They run
 * from a copy in whole pages of RAM: in a window smaller than a page QEMU
 * translates every instruction anew, and under -icount an endless poll there
 * takes minutes for a tenth of a guest second.  The rest of the copy is
 * "bra . ; nop": a CPU that leaves the lines stands there, without a line in
 * the log until an interrupt's vector is fetched from the stuck SDRAM.
 * shortcut: data read from the rest of these two pages is that filler instead
 * of a hang; map the lines on their own if a cached loop ever does that.
 */
static void cdj_fault_bus_stick(uint32_t pc)
{
    MemoryRegion *system = get_system_memory();
    hwaddr line = pc & 0x1fffffff & ~(hwaddr)(CACHE_LINE - 1);
    hwaddr low = line - 2 * CACHE_LINE;
    hwaddr page = MIN(low & ~(hwaddr)0xfff, RAM_END - CACHED_SIZE);
    bool cached = line >= RAM_BASE + 2 * CACHE_LINE
                  && low + CACHED_LINES <= RAM_END;     /* else not in SDRAM */
    uint8_t lines[CACHED_LINES];

    if (cached) {
        address_space_read(&address_space_memory, low, MEMTXATTRS_UNSPECIFIED,
                           lines, sizeof(lines));
    }
    memory_region_transaction_begin();
    if (!f.bus_mapped) {
        f.bus_mapped = true;
        memory_region_init_io(&f.sdram, NULL, &cdj_fault_bus_ops, &f.sdram,
                              "cdj2000.bus-stuck", RAM_END - RAM_BASE);
        memory_region_add_subregion_overlap(system, RAM_BASE, &f.sdram, 100);
        memory_region_init_ram(&f.cached, NULL, "cdj2000.bus-stuck-cached",
                               CACHED_SIZE, &error_fatal);
        memory_region_add_subregion_overlap(system, RAM_BASE, &f.cached, 101);
    }
    if (cached) {
        uint16_t *copy = memory_region_get_ram_ptr(&f.cached);
        unsigned i;

        for (i = 0; i < CACHED_SIZE / 2; i++) {
            copy[i] = cpu_to_le16(i & 1 ? 0x0009 : 0xaffe);
        }
        memcpy((uint8_t *)copy + (low - page), lines, sizeof(lines));
        memory_region_set_address(&f.cached, page);
    }
    memory_region_set_enabled(&f.cached, cached);
    memory_region_set_enabled(&f.sdram, true);
    memory_region_set_enabled(&f.hpi, true);
    memory_region_transaction_commit();
}

bool cdj_fault_hpi_dma(const uint32_t *chcr, hwaddr destination)
{
    CPUState *cs = current_cpu;
    uint32_t pc = 0;

    if (!f.hpi_on || destination - HPI_BASE >= HPI_SIZE) {
        return false;
    }
    f.seen++;
    if (f.no_rdy) {
        return false;
    }
    if (!(f.dsp_down && f.bus)
        && (f.seen < f.first
            || (f.count >= 0 && f.seen - f.first >= f.count))) {
        return false;
    }
    if (cs) {
        if (cs->mem_io_pc) {
            cpu_restore_state(cs, cs->mem_io_pc);
        }
        pc = cpu_env(cs)->pc;
    }
    if (f.bus || f.seen == f.first) {
        fprintf(stderr, "cdj2000: DMA %d into the HPI stuck, pc=%#x, "
                "t=%.6f s\n", f.seen, pc, cdj_fault_now());
    }
    if (f.bus) {
        f.chcr = chcr;
        f.stuck = f.dsp_down = true;
        cdj_fault_bus_stick(pc);
    }
    return true;
}

/* The DSP's RESET pin moved. */
static void cdj_fault_dsp_reset(bool high)
{
    const char *what = "";

    if (f.bus && !high) {
        /* From power-on the pin is low and the DSP is in reset anyway. */
        f.dsp_down = f.dsp_down || f.seen >= f.first;
        if (f.stuck && (*f.chcr & 1)) {
            what = ", the channel still runs: the next word sticks";
        } else if (f.stuck && f.release) {
            f.stuck = false;
            memory_region_set_enabled(&f.sdram, false);
            memory_region_set_enabled(&f.cached, false);
            what = ", the bus is free";
        }
        memory_region_set_enabled(&f.hpi, f.dsp_down);
    } else if (f.bus && f.dsp_down && !f.stuck && f.release == 1) {
        if ((f.port_h & PORT_H_BOOT) == PORT_H_HPI) {
            f.dsp_down = false;
            memory_region_set_enabled(&f.hpi, false);
            what = ", the DSP boots from the HPI";
        } else {
            what = ", wrong boot pins";
        }
    }
    if (f.boot_log || *what) {
        fprintf(stderr, "cdj2000: DSP RESET %s, port H %#06x%s, t=%.6f s\n",
                high ? "high" : "low", f.port_h, what, cdj_fault_now());
    }
}

void cdj_fault_port_write(hwaddr address, uint16_t old, uint16_t value)
{
    if (!f.boot_log && !f.hpi_on) {
        return;
    }
    if (f.boot_log && old != value
        && (address == PORT_H || address == PORT_H_CTRL)) {
        fprintf(stderr, "cdj2000: DSP %s 0x%04x -> 0x%04x at t=%.6f s\n",
                address == PORT_H ? "port H" : "port H control", old, value,
                cdj_fault_now());
    }
    if (address == PORT_H) {
        f.port_h = value;
    } else if (address == PORT_F && ((old ^ value) & PORT_F_RESET)) {
        cdj_fault_dsp_reset(value & PORT_F_RESET);
    }
}

void cdj_fault_cs3wcr(uint32_t value)
{
    if (f.boot_log || f.hpi_on) {
        fprintf(stderr, "cdj2000: CS3WCR = %#010x, t=%.6f s\n", value,
                cdj_fault_now());
    }
    f.no_rdy = !(value & 0xf) && !f.rdy_always;
}
