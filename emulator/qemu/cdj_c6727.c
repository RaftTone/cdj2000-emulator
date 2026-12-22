/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Ported from cdj-nxs2-qemu (Stijn Jacobs), hw/cdj/boards/cdj2000/dsp_c6727.c at eea1e0f, to QEMU 11
 * and this machine; see cdj_c6727.h.
 */
#include "qemu/osdep.h"
#include "cdj_dsp_host.h"
#include "cdj_c6727_dmax.h"
#include "cdj_c6727_audio.h"
#include "cdj_c6727_emif.h"
#include "cdj_dsp_pace.h"
#include "qemu/error-report.h"
#include "qemu/log.h"
#include "qemu/bswap.h"
#include "qemu/units.h"
#include "target/sh4/cpu.h"
#include "hw/core/cpu.h"
#include "accel/tcg/cpu-loop.h"
#include "system/system.h"
/*
 * The CDJ-2000's DSP: a C6727 (C67x+) that MAIN boots and feeds through its
 * host port (UHPI) in full-address mode. The C67x+ instruction set is a
 * subset of the C66x's, so the project's C66x core runs it; this file is the
 * chip around that core as far as the boot needs it.
 *
 * MAIN's side, its area 3:
 *   +0x00000         HPIC
 *   +0xC0000..CFFFF  a 64 KiB window onto DSP memory. Its base is the HPI
 *                    page the DSP sets in CFGHPIAMSB/CFGHPIAUMB (0x4000000C,
 *                    0x40000010: address bits 31:24 and 23:16).
 * MAIN never writes an address register: its DMA goes to the window address
 * directly (0x041C747A).
 *
 * The boot, as the firmware does it (0x041C77DC): MAIN copies the first image
 * (0xD3B0 bytes) to window +0x1DA0, writes its entry to +0x714 and 1 to
 * +0x718, and clears HINT; the ROM loader, whose words those are, starts it.
 * That image is a resident loader: it moves the page to 0x10030000 on its
 * first command, then takes the second image in 32 KiB chunks through window
 * +0x7800 (0x10037800) and copies each to SDRAM at 0x80000000. MAIN polls
 * the mailbox at +0xFFF0. The loader takes its orders on two SPI0 pins used
 * as GPIO (SPIPC2 0x4700001C bits 11 and 9; 0x800 = copy a chunk, 0x200 =
 * next page, 0xA00 = last chunk) and answers each by raising HINT; the
 * handshake itself is in dsp_host.c. The ROM loader is not modelled: a
 * write of the start word is taken as its signal.
 *
 * MAIN's DSPINT is the core's INT6: the application enables INT6 in IER, and
 * the INT6 handler (vector at 0x100000C0, ISTP 0x10000000) is the one that
 * takes MAIN's command block and then writes 1 to HPIC.DSPINT to clear it.
 *
 * Image B's 0x8004CDA0 moves A4 into control register 9 (mvc at 0x8004CDB0),
 * which the core does not decode; a hook stands in for that function and
 * counts the values.
 *
 * The core decodes the C67x+ instruction set only (C62x, C67x, C67x+): a
 * C64x/C64x+/C674x/C66x word, a compact (header-based) fetch packet or an
 * MVC to a control register the chip lacks is an undefined instruction, and
 * the core stops at its packet with the PC and the word in the log.
 *
 * Unmodelled DSP bus addresses read 0; the busiest are listed at exit.
 *
 *   CDJ_C6727_MHZ=<n>       DSP clock (default 300)
 *   CDJ_C6727=0             no core: the window is plain memory
 *   CDJ_C6X_RECORD=<path>   record what the core receives, for c6xreplay
 *   CDJ_C6727_IDLE=<head>:<stack_lo>:<stack_hi>[:<reads>]  the busy-wait
 *                           loop the core skips (c66x_set_idle_loop) in
 *                           place of the board's; 0 turns the skip off
 *   CDJ_HPI_DUMP=<dir>      at exit, save internal RAM and the first MiB of
 *                           SDRAM as <dir>/iram.bin and <dir>/sdram.bin
 *                           (CDJ_HPI_DUMP_SDRAM=<MiB> for more)
 *   CDJ_HPI_DUMP_AT=<pc>|<seconds>[,...]  the same while the run goes on,
 *                           the first time the core reaches an execute
 *                           packet at pc (hex) or the DSP clock reaches the
 *                           guest second: <dir>/iram-<n>.bin, sdram-<n>.bin
 *   CDJ_C6727_BREAK=<pc>[,<pc>...]  log the registers each time the core
 *                           reaches an execute packet at pc (up to 8 pcs,
 *                           the first 64 hits logged), and go on
 *   CDJ_C6727_L1P_WATCH=1|<lo>:<hi>[:<prefetch>]  the program-cache watch
 *                           (c66x_watch_fetches) on the HPI window page
 *                           0x10030000..0x1003FFFF or on [lo, hi]: logs the
 *                           first fetch of each 32-byte line and every HPI or
 *                           dMAX store that changes a line the core fetched
 *                           and still holds decoded. The core has no L1P: on
 *                           the chip such a line runs its old words until it
 *                           is evicted or invalidated. prefetch (default 4):
 *                           lines after a fetched one taken as fetched too
 *   CDJ_C6727_WPORT=1       log write-port conflicts (c66x_check_write_ports):
 *                           two results through one unit's port, or into one
 *                           register, in one cycle; counted at exit
 *
 * Timing closer to the chip, each off by default:
 *   CDJ_C6727_SDRAM_STALL=<read>:<write>  wait states per SDRAM access
 *                           (c66x_set_mem_stall): the C6727 has no data
 *                           cache, and each EMIF access holds the CPU
 *   CDJ_C6727_MCASP_STRICT=1  the McASP transmitters keep their own clock:
 *                           a half goes out at its deadline refilled or not
 *                           (late halves counted at exit), COUNT2 of the
 *                           transfer's count word counts down per frame, and
 *                           the core runs in slices of 2000 cycles with the
 *                           dMAX served after each
 *   CDJ_C6727_IRQ_AFTER_BRANCH=1  take an interrupt as soon as no branch is
 *                           in flight, not five packets after the last one
 *                           (c66x_irq_after_branch); on by default with
 *                           CDJ_C6727_DMAX_MBPS, =0 keeps it off
 *   CDJ_C6727_DMAX_MBPS=<n>   a software dMAX transfer (the sector copies)
 *                           completes after its bytes at n MB/s
 *   CDJ_C6727_L1P=1|stale[:<ahead>[:<bridge>]]  the 32 KB program cache
 *                           (c66x_set_l1p): each line filled costs its EMIF
 *                           time (cdj_c6727_emif.h) and <bridge> cycles
 *                           (default 6, a guess: TI gives no number for the
 *                           crossing), 2 from internal RAM (SPRS268E Table
 *                           2-5). ahead (default 2): lines the fetch stages
 *                           have looked up past the one that runs. stale: a
 *                           cached line runs its old words until replaced or
 *                           invalidated through L1PISAR/L1PICR
 *   CDJ_C6727_BUS=1         the memory is shared: software dMAX transfers
 *                           take SPRU795D's measured times and hold the
 *                           SDRAM for their bursts (SPRS268E 2.6: the dMAX
 *                           goes before the CPU), the core's own SDRAM
 *                           accesses take their EMIF time (or the constants
 *                           of CDJ_C6727_SDRAM_STALL) and wait for those
 *                           bursts, and each word the dMAX or MAIN moves
 *                           from or to internal RAM costs the core a cycle,
 *                           the most a bank conflict can (2.4)
 *   CDJ_C6727_LOAD=1        one line per second of audio: the core's busy
 *                           cycles per McASP half (16 frames), and how many
 *                           frames into a half the core had filled the next
 */

#define IRAM_BASE       0x10000000u
#define IRAM_SIZE       (256 * KiB)
#define SDRAM_BASE      0x80000000u
#define SDRAM_SIZE      (64 * MiB)

#define ROM_ENTRY       (IRAM_BASE + 0x714)
#define ROM_START       (IRAM_BASE + 0x718)

#define CFG_BASE        0x40000000u
#define CFG_SIZE        0x40
#define CFG_HPIAMSB     0x0C
#define CFG_HPIAUMB     0x10
#define UHPI_HPIC       0x43000030u
#define SPI0_PC2        0x4700001Cu     /* pin data in */
#define SPI1_SPIBUF     0x48000040u
#define MCASP_BASE      0x44000000u
#define MCASP_STRIDE    0x01000000
#define SPI_CMD_BIT0    (1u << 9)       /* MAIN's command bit 0 */
#define SPI_CMD_BIT1    (1u << 11)      /* MAIN's command bit 1 */

/* Program cache invalidation (SPRS268E 2.5: address, then count). TI's
 * documents do not give the count register's bits; an E2E answer does: words
 * in 15:0, bit 31 all of the cache. */
#define L1PISAR         0x20000000u
#define L1PICR          0x20000004u

#define DSPINT_IRQ      6

/* MAIN's window accesses never wait for a slice, so slices can be long. */
#define C6727_SLICE_CYCLES 8000

#define WIN_OFF         0xC0000
#define WIN_SIZE        0x10000

#define MCASP_TX_UP     0x1F00u         /* XCLKRST..XFRST all released */
#define CREG9_FUNC      0x8004CDA0u
#define REG_A4          4
#define REG_B3          (32 + 3)

typedef struct CdjC6727 {
    MemoryRegion iomem;
    MemoryRegion iram_ram, sdram_ram;   /* QEMU RAM, so a snapshot carries them */
    uint8_t *iram, *sdram;
    CdjDspHost host;

    uint32_t cfg[CFG_SIZE / 4];
    uint32_t spi_in;
    CdjDmax dmax;
    DspMcasps mcasps;
    uint64_t win_writes, win_reads, dropped;
    uint64_t outside;           /* MAIN accesses beyond HPIC and the window */
    hwaddr outside_last;
    uint64_t creg9_writes;
    uint64_t dspint_writes;     /* MAIN raising HPIC.DSPINT */
    uint32_t creg9_last;
    DspAddrTable polls;
    uint32_t idle_head, idle_lo, idle_hi;

    /* CDJ_C6727_L1P and CDJ_C6727_BUS */
    CdjEmif emif;
    uint64_t emif_free;         /* the cycle the core's last access is done */
    uint64_t emif_wait;         /* cycles the dMAX kept the core off the SDRAM */
    unsigned bridge, stall_rd, stall_wr;
    bool bus;
    uint32_t l1pisar;
    uint32_t *l1p_fills, *l1p_victim;   /* per line of IRAM, then SDRAM */
    uint64_t hpi_words;         /* MAIN's, by its thread */
    uint64_t hpi_charged, dmax_charged;

    /* CDJ_C6727_LOAD, on the core's thread */
    uint32_t half_sending[2], half_next[2];
    int64_t half_start_ns, half_fill_ns;
    struct {
        unsigned halves, unfilled, late_stores;
        uint64_t busy, busy_max, cycle, skipped, fills, fill_cycles, emif_wait;
        double fill, fill_max;
    } win;

    Notifier exit;

    const char *l1p_writer;     /* who is storing: the HPI unless the dMAX */
    int64_t anchor_ns;          /* the DSP clock at the last chunk's end ... */
    uint64_t anchor_cycle;      /* ... and the core's cycle then */
    bool anchored;
    uint64_t l1p_first, l1p_stale, l1p_stale_pre;
    uint64_t breaks;
    unsigned dumps;
    double dump_at_s[8];        /* CDJ_HPI_DUMP_AT by time, < 0 when done */
    unsigned ndump_at_s;

    /* The lines the behavioural model prints (cdj2000_dsp_model.c), so the
     * runners (cosim_scenario) read a run of the real DSP the same way: MAIN's
     * control commands, and the position the DSP reports to MAIN. Ours, not
     * cdj-nxs2-qemu's. */
    QEMUTimer *watch;
    uint32_t watch_frames;
    int64_t pos_print_ns, report_ns, report_every_ns;
} CdjC6727;

/* Window offsets MAIN reads the DSP's position from (see the model). */
#define WIN_CONTROL     0x7ba0
#define WIN_POS_SUB     0x7bf4
#define WIN_POS_FRAMES  0x7c10
#define WIN_POS_RECORD  0x7c14
#define WATCH_NS        (100 * 1000 * 1000)

static CdjC6727 c6727;

static uint8_t *dsp_ram(CdjC6727 *s, uint32_t addr)
{
    if (addr - IRAM_BASE < IRAM_SIZE) {
        return s->iram + (addr - IRAM_BASE);
    }
    if (addr - SDRAM_BASE < SDRAM_SIZE) {
        return s->sdram + (addr - SDRAM_BASE);
    }
    return NULL;
}

static uint32_t hpi_page(CdjC6727 *s)
{
    return (s->cfg[CFG_HPIAMSB / 4] & 0xFF) << 24
         | (s->cfg[CFG_HPIAUMB / 4] & 0xFF) << 16;
}

static uint8_t *host_ram(void *opaque, uint32_t addr)
{
    return dsp_ram(opaque, addr);
}

static void set_command_pins(void *opaque, unsigned bits)
{
    CdjC6727 *s = opaque;

    s->spi_in = (bits & 1 ? SPI_CMD_BIT0 : 0) | (bits & 2 ? SPI_CMD_BIT1 : 0);
}

static uint32_t dsp_bus_read(void *opaque, uint32_t addr, unsigned size)
{
    CdjC6727 *s = opaque;
    uint32_t val = 0;

    if (addr == UHPI_HPIC) {
        val = cdj_dsp_host_hpic(&s->host);
    } else if (addr == SPI0_PC2) {
        val = s->spi_in;
        s->host.pin_reads++;
    } else if (addr == SPI1_SPIBUF) {
        val = SPIBUF_RXEMPTY;
    } else if (addr - CFG_BASE < CFG_SIZE) {
        val = s->cfg[(addr - CFG_BASE) / 4];
    } else if (addr - DMAX_BASE < DMAX_SIZE) {
        val = cdj_dmax_read(&s->dmax, addr);
    } else {
        val = cdj_dsp_mcasp_read(&s->mcasps, addr);
    }
    cdj_dsp_count(&s->host.busr, addr, val);
    return val;
}

static void dsp_bus_write(void *opaque, uint32_t addr, uint32_t val,
                          unsigned size)
{
    CdjC6727 *s = opaque;

    if (addr == UHPI_HPIC) {
        cdj_dsp_host_dsp_hpic(&s->host, val);
    } else if (addr - CFG_BASE < CFG_SIZE) {
        s->cfg[(addr - CFG_BASE) / 4] = val;
    } else if (addr - DMAX_BASE < DMAX_SIZE) {
        cdj_dmax_write(&s->dmax, addr, val);
    } else if (addr == EMIF_SDCR) {
        s->emif.sdcr = val;
    } else if (addr == EMIF_SDTIMR) {
        s->emif.sdtimr = val;
    } else if (addr == L1PISAR) {
        s->l1pisar = val;
    } else if (addr == L1PICR) {
        c66x_l1p_invalidate(s->host.core, s->l1pisar,
                            val >> 31 ? 0 : (val & 0xFFFF) * 4);
    } else {
        cdj_dsp_mcasp_write(&s->mcasps, addr, val);
        cdj_dmax_audio_tx(&s->dmax,
                          (s->mcasps.gblctl[1] & s->mcasps.gblctl[2] &
                           MCASP_TX_UP) == MCASP_TX_UP);
    }
    cdj_dsp_count(&s->host.busw, addr, val);
}

static int creg9_hook(c66x_core *core, void *opaque)
{
    CdjC6727 *s = opaque;

    s->creg9_last = c66x_get_reg(core, REG_A4);
    if (!s->creg9_writes++) {
        info_report("c6727: control register 9 <- 0x%08x", s->creg9_last);
    }
    cdj_dmax_detr(&s->dmax, s->creg9_last);
    c66x_set_pc(core, c66x_get_reg(core, REG_B3));
    return 0;
}

static uint8_t *dmax_ram(void *opaque, uint32_t addr)
{
    return dsp_ram(opaque, addr);
}

/* Through the core, so its decoded code, its idle tracking and a recording
 * see the store. */
static void dmax_stored(void *opaque, uint32_t addr, uint32_t len)
{
    CdjC6727 *s = opaque;

    s->l1p_writer = "dMAX";
    c66x_invalidate(s->host.core, addr, len);
    s->l1p_writer = NULL;
}

#define L1P_LOG_FIRST   4096
#define L1P_LOG_STALE   1024

static double dsp_seconds(CdjC6727 *s, uint64_t cycle)
{
    return (double)cycle * CDJ_DSP_CHUNK_NS / s->host.cycles_per_chunk / 1e9;
}

static void l1p_event(c66x_core *core, void *opaque, int event, uint32_t addr,
                      uint32_t line, uint64_t cycle, uint32_t pc,
                      int prefetched)
{
    CdjC6727 *s = opaque;

    if (event == C66X_FETCH_FIRST) {
        if (s->l1p_first++ < L1P_LOG_FIRST) {
            fprintf(stderr, "c6727.l1p: first fetch of line 0x%08x at 0x%08x"
                    ", cycle %" PRIu64 " t=%.6f\n", line, pc, cycle,
                    dsp_seconds(s, cycle));
        }
        return;
    }
    s->l1p_stale_pre += prefetched;
    if (s->l1p_stale++ < L1P_LOG_STALE) {
        fprintf(stderr, "c6727.l1p: %s write into cached code at 0x%08x "
                "(line 0x%08x fetched at cycle %" PRIu64 " t=%.6f by PC "
                "0x%08x%s), now cycle %" PRIu64 " t=%.6f\n",
                s->l1p_writer ? s->l1p_writer : "HPI", addr, line, cycle,
                dsp_seconds(s, cycle), pc,
                prefetched ? ", prefetched past it" : "",
                c66x_get_cycle(core), dsp_seconds(s, c66x_get_cycle(core)));
    }
}

static void l1p_watch(CdjC6727 *s, c66x_core *core)
{
    const char *w = getenv("CDJ_C6727_L1P_WATCH");
    unsigned long lo = 0x10030000, hi = 0x1003FFFF, pre = 4;

    if (!w || !*w || !strcmp(w, "0")) {
        return;
    }
    if (strcmp(w, "1") && sscanf(w, "%lx:%lx:%lu", &lo, &hi, &pre) < 2) {
        warn_report("c6727: CDJ_C6727_L1P_WATCH=%s: want 1 or lo:hi[:prefetch]",
                    w);
        return;
    }
    c66x_watch_fetches(core, lo, hi, pre, l1p_event, s);
    info_report("c6727: program-cache watch on 0x%08lx..0x%08lx, prefetch %lu"
                " lines", lo, hi, pre);
}

static void dmax_set_irq(void *opaque, int line, int level)
{
    CdjC6727 *s = opaque;

    c66x_set_irq(s->host.core, line, level);
}

static void dmax_audio_frame(void *opaque, unsigned mcasp, uint32_t left,
                             uint32_t right)
{
    /* The dMAX counts its audio events from 0: McASP1, then McASP2. */
    cdj_dsp_audio_frame(mcasp + 1, left, right);
}

static void dump_at_time(CdjC6727 *s, int64_t dsp_ns);

static void dmax_after_chunk(void *opaque, int64_t dsp_ns)
{
    CdjC6727 *s = opaque;

    if (s->ndump_at_s) {
        dump_at_time(s, dsp_ns);
    }
    s->anchor_ns = dsp_ns;
    s->anchor_cycle = c66x_get_cycle(s->host.core);
    s->anchored = true;
    cdj_dmax_tick(&s->dmax, dsp_ns);
    cdj_dmax_audio_run(&s->dmax, dsp_ns);
}

/* The DSP clock at the core's cycle now, on the core thread. */
static int64_t dmax_now_ns(void *opaque)
{
    CdjC6727 *s = opaque;

    if (!s->anchored) {
        return s->host.dsp_ns;
    }
    return s->anchor_ns + (int64_t)((c66x_get_cycle(s->host.core) -
                                     s->anchor_cycle) * CDJ_DSP_CHUNK_NS /
                                    s->host.cycles_per_chunk);
}

/*
 * The core needs @bytes of SDRAM now: the cycles until it has them. It waits
 * for its own access before (two in one packet), then for the dMAX's burst;
 * with a transfer running its rows are taken to be closed each time.
 */
static unsigned emif_access(CdjC6727 *s, uint32_t addr, unsigned bytes,
                            int write, unsigned constant)
{
    uint64_t now = c66x_get_cycle(s->host.core);
    uint64_t from = MAX(now, s->emif_free), end = from;

    if (s->bus && s->dmax.npending) {
        int64_t ns = dmax_now_ns(s)
                     + (from - now) * CDJ_DSP_CHUNK_NS / s->host.cycles_per_chunk;
        int64_t left = cdj_dmax_hold_left(&s->dmax, ns);

        if (left >= 0) {
            unsigned n = left * s->host.cycles_per_chunk / CDJ_DSP_CHUNK_NS;

            end += n;
            s->emif_wait += n;
            memset(s->emif.row, 0, sizeof(s->emif.row));
        }
    }
    end += constant ? constant
         : cdj_emif_clocks(&s->emif, addr, bytes, write) * EMIF_CPU_CYCLES
           + s->bridge;
    s->emif_free = end;
    return end - from;
}

static unsigned data_wait(void *opaque, uint32_t addr, int write)
{
    CdjC6727 *s = opaque;

    /* shortcut: the core does not say the size, so an LDDW counts as a word
     * (2 of its 4 beats missing, 6 cycles); pass the size if doubleword SDRAM
     * loops matter. */
    return emif_access(s, addr, 4, write, write ? s->stall_wr : s->stall_rd);
}

#define L1P_IRAM_LINES  (IRAM_SIZE / 32)
#define L1P_STAT_LINES  (L1P_IRAM_LINES + 1 * MiB / 32) /* code is in the first MiB */

static uint32_t l1p_stat_addr(unsigned i)
{
    return i < L1P_IRAM_LINES ? IRAM_BASE + i * 32
                              : SDRAM_BASE + (i - L1P_IRAM_LINES) * 32;
}

static unsigned l1p_fill(void *opaque, uint32_t line, uint32_t victim)
{
    CdjC6727 *s = opaque;
    bool iram = line - IRAM_BASE < IRAM_SIZE;
    uint32_t i = iram ? (line - IRAM_BASE) / 32
                      : L1P_IRAM_LINES + (line - SDRAM_BASE) / 32;

    if (i < L1P_STAT_LINES) {
        s->l1p_fills[i]++;
        s->l1p_victim[i] = victim;
    }
    return iram ? 2 : emif_access(s, line, 32, 0, 0);
}

static int l1p_by_fills(const void *a, const void *b)
{
    uint32_t x = c6727.l1p_fills[*(const unsigned *)a];
    uint32_t y = c6727.l1p_fills[*(const unsigned *)b];

    return (x < y) - (x > y);
}

static void l1p_report(CdjC6727 *s)
{
    g_autofree unsigned *order = g_new(unsigned, L1P_STAT_LINES);
    c66x_l1p_stats l;
    unsigned i;

    c66x_get_l1p(s->host.core, &l);
    info_report("c6727.l1p: %" PRIu64 " fetch packets entered, %" PRIu64
                " fills, %" PRIu64 " cycles, %" PRIu64 " stale lines run",
                l.fetches, l.fills, l.cycles, l.stale);
    for (i = 0; i < L1P_STAT_LINES; i++) {
        order[i] = i;
    }
    qsort(order, L1P_STAT_LINES, sizeof(*order), l1p_by_fills);
    for (i = 0; i < 256 && s->l1p_fills[order[i]] > 1; i++) {
        info_report("c6727.l1p: line 0x%08x filled %u times, last over 0x%08x",
                    l1p_stat_addr(order[i]), s->l1p_fills[order[i]],
                    s->l1p_victim[order[i]]);
    }
}

static void dmax_quantum(void *opaque, uint32_t src, uint32_t dst,
                         bool scattered, int64_t *ns, int64_t *hold_ns)
{
    CdjC6727 *s = opaque;
    bool from = src - SDRAM_BASE < SDRAM_SIZE, to = dst - SDRAM_BASE < SDRAM_SIZE;

    *ns = (int64_t)cdj_dmax_quantum_cycles(from, to, scattered)
          * CDJ_DSP_CHUNK_NS / s->host.cycles_per_chunk;
    *hold_ns = from || to
        ? (int64_t)cdj_dmax_quantum_hold(&s->emif, from, scattered)
          * EMIF_CPU_CYCLES * CDJ_DSP_CHUNK_NS / s->host.cycles_per_chunk : 0;
}

static bool in_half(const uint32_t *half, uint32_t addr)
{
    /* 16 frames, two channels, a word each (cdj_c6727_dmax.c). */
    return addr - half[0] < 128 || addr - half[1] < 128;
}

static void load_store(c66x_core *core, void *opaque, uint32_t addr,
                       uint32_t val, unsigned size)
{
    CdjC6727 *s = opaque;

    if (in_half(s->half_next, addr)) {
        s->half_fill_ns = dmax_now_ns(s);
    } else if (in_half(s->half_sending, addr)) {
        s->win.late_stores++;
    }
}

static void load_line(CdjC6727 *s)
{
    c66x_l1p_stats l;

    c66x_get_l1p(s->host.core, &l);
    fprintf(stderr, "c6727.load: t=%.3f busy %.1f %% of a half, at most %.1f %%;"
            " filled %.1f frames in, at most %.1f; %u not filled, %u stores into"
            " the half going out, %" PRIu64 " McASP halves late; per half %.1f"
            " line fills, %.0f cycles, %.0f waiting for the dMAX\n",
            s->half_start_ns / 1e9,
            100.0 * s->win.busy / s->win.halves / s->win.cycle,
            100.0 * s->win.busy_max / s->win.cycle,
            s->win.fill / s->win.halves, s->win.fill_max, s->win.unfilled,
            s->win.late_stores, s->dmax.audio_late,
            (double)(l.fills - s->win.fills) / s->win.halves,
            (double)(l.cycles - s->win.fill_cycles) / s->win.halves,
            (double)(s->emif_wait - s->win.emif_wait) / s->win.halves);
    s->win.fills = l.fills;
    s->win.fill_cycles = l.cycles;
    s->win.emif_wait = s->emif_wait;
}

static void load_half(void *opaque, unsigned mcasp, uint32_t sending,
                      uint32_t next, int64_t start_ns)
{
    CdjC6727 *s = opaque;
    static uint64_t last_cycle, last_skipped;
    uint64_t cycle, busy;

    s->half_sending[mcasp] = sending;
    s->half_next[mcasp] = next;
    if (mcasp == 0) {
        return;                 /* both go together, McASP1 first */
    }
    cycle = c66x_get_cycle(s->host.core);
    busy = cycle - last_cycle - (s->host.idle_skipped - last_skipped);
    if (s->half_start_ns && last_cycle && cycle > last_cycle) {
        double fill = (s->half_fill_ns - s->half_start_ns) * 44100 / 1e9;

        s->win.cycle = s->host.cycles_per_chunk * 16.0 / 44100 * 1e9 / CDJ_DSP_CHUNK_NS;
        s->win.halves++;
        s->win.busy += busy;
        s->win.busy_max = MAX(s->win.busy_max, busy);
        if (s->half_fill_ns) {
            s->win.fill += fill;
            s->win.fill_max = MAX(s->win.fill_max, fill);
        } else {
            s->win.unfilled++;
        }
        if (s->win.halves == 2756) {
            load_line(s);
            s->win.halves = s->win.unfilled = s->win.late_stores = 0;
            s->win.busy = s->win.busy_max = 0;
            s->win.fill = s->win.fill_max = 0;
        }
    }
    last_cycle = cycle;
    last_skipped = s->host.idle_skipped;
    s->half_start_ns = start_ns;
    s->half_fill_ns = 0;
    c66x_watch_writes(s->host.core, MIN(MIN(sending, next), MIN(s->half_sending[0], s->half_next[0])),
                      MAX(MAX(sending, next), MAX(s->half_sending[0], s->half_next[0])) + 127,
                      load_store, s);
}

/* CDJ_C6727_BUS: the words moved in internal RAM since the last slice. */
static void bus_charge(CdjC6727 *s)
{
    uint64_t hpi = qatomic_read(&s->hpi_words);

    c66x_add_stall(s->host.core, hpi - s->hpi_charged
                                 + s->dmax.iram_words - s->dmax_charged);
    s->hpi_charged = hpi;
    s->dmax_charged = s->dmax.iram_words;
}

static bool env_on(const char *name)
{
    const char *v = getenv(name);

    return v && *v && strcmp(v, "0");
}

static void l1p_attach(CdjC6727 *s, c66x_core *core)
{
    const char *v = getenv("CDJ_C6727_L1P");
    unsigned ahead = 2, bridge = 6;
    g_auto(GStrv) f = NULL;

    s->emif = (CdjEmif){ EMIF_SDCR_CDJ, EMIF_SDTIMR_CDJ, { 0 } };
    s->bridge = bridge;
    if (!env_on("CDJ_C6727_L1P")) {
        return;
    }
    f = g_strsplit(v, ":", 0);
    if ((strcmp(f[0], "1") && strcmp(f[0], "stale"))
        || (f[1] && (sscanf(f[1], "%u", &ahead) != 1
                     || (f[2] && sscanf(f[2], "%u", &bridge) != 1)))) {
        warn_report("c6727: CDJ_C6727_L1P=%s: want 1 or stale[:ahead[:bridge]]", v);
        return;
    }
    s->bridge = bridge;
    g_free(s->l1p_fills);
    g_free(s->l1p_victim);
    s->l1p_fills = g_new0(uint32_t, L1P_STAT_LINES);
    s->l1p_victim = g_new0(uint32_t, L1P_STAT_LINES);
    c66x_set_l1p(core, ahead, !strcmp(f[0], "stale"), l1p_fill, s);
    info_report("c6727: program cache on, %s lines, %u looked up ahead, "
                "%u cycles of bridge", f[0][0] == 's' ? "stale" : "coherent",
                ahead, bridge);
}

static unsigned dump_sdram_bytes(void)
{
    const char *mb = getenv("CDJ_HPI_DUMP_SDRAM");
    unsigned n = mb ? atoi(mb) : 1;

    return MIN(MAX(n, 1), SDRAM_SIZE / MiB) * MiB;
}

static void dump_now(CdjC6727 *s, const char *why)
{
    const char *dir = getenv("CDJ_HPI_DUMP");
    g_autofree char *iram = NULL, *sdram = NULL;

    if (!dir || !*dir) {
        warn_report("c6727: CDJ_HPI_DUMP_AT needs CDJ_HPI_DUMP=<dir>");
        return;
    }
    s->dumps++;
    iram = g_strdup_printf("iram-%u.bin", s->dumps);
    sdram = g_strdup_printf("sdram-%u.bin", s->dumps);
    cdj_dsp_dump_mem(dir, iram, s->iram, IRAM_SIZE);
    cdj_dsp_dump_mem(dir, sdram, s->sdram, dump_sdram_bytes());
    fprintf(stderr, "c6727: dump %u (%s) at cycle %" PRIu64 " t=%.6f, pc 0x%08x\n",
            s->dumps, why, s->host.core ? c66x_get_cycle(s->host.core) : 0,
            s->host.core ? dsp_seconds(s, c66x_get_cycle(s->host.core)) : 0,
            s->host.core ? c66x_get_exec_pc(s->host.core) : 0);
}

/* CDJ_C6727_BREAK: the registers as the packet at pc is about to run. */
static void break_probe(c66x_core *core, void *opaque)
{
    CdjC6727 *s = opaque;
    uint32_t pc = c66x_get_pc(core);
    unsigned i;

    if (s->breaks++ >= 64) {
        return;
    }
    fprintf(stderr, "c6727: break at 0x%08x, cycle %" PRIu64 " t=%.6f\n", pc,
            c66x_get_cycle(core), dsp_seconds(s, c66x_get_cycle(core)));
    for (i = 0; i < 64; i += 8) {
        fprintf(stderr, "c6727:   %c%-2u %08x %08x %08x %08x %08x %08x %08x %08x\n",
                i < 32 ? 'A' : 'B', i & 31,
                c66x_get_reg(core, i), c66x_get_reg(core, i + 1),
                c66x_get_reg(core, i + 2), c66x_get_reg(core, i + 3),
                c66x_get_reg(core, i + 4), c66x_get_reg(core, i + 5),
                c66x_get_reg(core, i + 6), c66x_get_reg(core, i + 7));
    }
}

/* CDJ_HPI_DUMP_AT=<pc>: once. */
static void dump_probe(c66x_core *core, void *opaque)
{
    CdjC6727 *s = opaque;
    uint32_t pc = c66x_get_pc(core);
    g_autofree char *why = g_strdup_printf("pc 0x%08x", pc);
    static uint32_t done[8];
    static unsigned ndone;
    unsigned i;

    for (i = 0; i < ndone; i++) {
        if (done[i] == pc) {
            return;
        }
    }
    if (ndone < ARRAY_SIZE(done)) {
        done[ndone++] = pc;
    }
    dump_now(s, why);
}

static void dump_at_time(CdjC6727 *s, int64_t dsp_ns)
{
    unsigned i;

    for (i = 0; i < s->ndump_at_s; i++) {
        if (s->dump_at_s[i] >= 0 && dsp_ns >= s->dump_at_s[i] * 1e9) {
            g_autofree char *why = g_strdup_printf("t %.3f s", s->dump_at_s[i]);

            s->dump_at_s[i] = -1;
            dump_now(s, why);
        }
    }
}

/* A comma list of hex pcs (and, with @secs, decimal guest seconds). */
static void parse_points(CdjC6727 *s, c66x_core *core, const char *env,
                         void (*fn)(c66x_core *, void *), bool secs)
{
    const char *v = getenv(env);
    g_auto(GStrv) parts = NULL;
    unsigned i;

    if (!v || !*v) {
        return;
    }
    parts = g_strsplit(v, ",", 0);
    for (i = 0; parts[i]; i++) {
        char *end;

        if (!g_ascii_strncasecmp(parts[i], "0x", 2)) {
            c66x_probe_pc(core, strtoul(parts[i], &end, 16), fn, s);
        } else if (secs && s->ndump_at_s < ARRAY_SIZE(s->dump_at_s)) {
            s->dump_at_s[s->ndump_at_s++] = g_ascii_strtod(parts[i], &end);
        } else {
            warn_report("c6727: %s: %s is not a hex pc", env, parts[i]);
        }
    }
}

static void dmax_after_slice(void *opaque)
{
    CdjC6727 *s = opaque;
    int64_t now = dmax_now_ns(s);

    cdj_dmax_tick(&s->dmax, now);
    cdj_dmax_audio_run(&s->dmax, now);
    if (s->bus) {
        bus_charge(s);
    }
}

/* A core on the chip's RAM, as the boot leaves it before the first cycle. */
static void dsp_attach(CdjC6727 *s)
{
    c66x_bus bus = { s, dsp_bus_read, dsp_bus_write };
    const char *st = getenv("CDJ_C6727_SDRAM_STALL");
    unsigned rd = 0, wr = 0;
    bool stall = st && *st && sscanf(st, "%u:%u", &rd, &wr) == 2 && (rd || wr);

    /* Compiled code is not charged wait states or line fills: the
     * interpreter runs all. */
    if ((stall || s->bus || env_on("CDJ_C6727_L1P"))
        && (getenv("C66X_JIT") || getenv("C66X_JIT_AUTO"))) {
        warn_report("c6727: CDJ_C6727_SDRAM_STALL, CDJ_C6727_L1P and "
                    "CDJ_C6727_BUS turn compiled code (C66X_JIT, "
                    "C66X_JIT_AUTO) off");
        g_unsetenv("C66X_JIT");
        g_unsetenv("C66X_JIT_AUTO");
    }

    c66x_core *core = cdj_dsp_host_core(&s->host, &bus);

    if (c66x_record_open(core, getenv("CDJ_C6X_RECORD"))) {
        warn_report("c6727: cannot open CDJ_C6X_RECORD %s",
                    getenv("CDJ_C6X_RECORD"));
    }

    /* The chip has no C64x/C64x+/C674x/C66x instruction: such a word stops
     * the core where it would run (1.2-test15 hung a real deck on a C64x
     * "mvk .L" that the C66x core executed). */
    c66x_set_isa(core, C66X_ISA_C67XP);
    c66x_map_ram(core, IRAM_BASE, IRAM_SIZE, s->iram);
    c66x_map_ram(core, SDRAM_BASE, SDRAM_SIZE, s->sdram);
    c66x_hook_pc(core, CREG9_FUNC, creg9_hook, s);
    l1p_watch(s, core);
    parse_points(s, core, "CDJ_C6727_BREAK", break_probe, false);
    parse_points(s, core, "CDJ_HPI_DUMP_AT", dump_probe, true);

    const char *wport = getenv("CDJ_C6727_WPORT");

    if (wport && *wport && strcmp(wport, "0")) {
        c66x_check_write_ports(core, 1);
    }

    l1p_attach(s, core);
    if (s->bus) {
        s->stall_rd = stall ? rd : 0;
        s->stall_wr = stall ? wr : 0;
        c66x_set_mem_wait(core, SDRAM_BASE, SDRAM_BASE + SDRAM_SIZE - 1, data_wait, s);
        info_report("c6727: the core shares its memory with the dMAX and the HPI");
    } else if (stall) {
        c66x_set_mem_stall(core, SDRAM_BASE, SDRAM_BASE + SDRAM_SIZE - 1, rd, wr);
        info_report("c6727: SDRAM wait states %u per read, %u per write", rd, wr);
    } else if (st && *st && strcmp(st, "0")) {
        warn_report("c6727: CDJ_C6727_SDRAM_STALL=%s: want read:write", st);
    }

    const char *idle = getenv("CDJ_C6727_IDLE");
    unsigned long h = s->idle_head, lo = s->idle_lo, hi = s->idle_hi;
    int reads = 0;

    if (idle && !strcmp(idle, "0")) {
        h = 0;
    } else if (idle) {
        sscanf(idle, "%lx:%lx:%lx:%d", &h, &lo, &hi, &reads);
    }
    if (h) {
        c66x_set_idle_loop(core, h, lo, hi, reads);
    }
}

static void dsp_start(CdjC6727 *s)
{
    dsp_attach(s);
    cdj_dsp_host_run(&s->host, ldl_le_p(s->iram + (ROM_ENTRY - IRAM_BASE)));
}

/* MAIN has code that reaches mailbox +16 and +24 through a pointer, past the
 * window. The boot does not get there; counted, not modelled. */
static void note_outside(CdjC6727 *s, hwaddr off, const char *what)
{
    s->outside++;
    s->outside_last = off;
    qemu_log_mask(LOG_UNIMP, "c6727.hpi: %s at +0x%05" HWADDR_PRIx "\n",
                  what, off);
}

/* The window reaches the core's RAM through MAIN's posted accesses, so the
 * core keeps running; narrower accesses are done on the word they sit in. */
static uint64_t hpi_read(void *opaque, hwaddr off, unsigned size)
{
    CdjC6727 *s = opaque;
    uint32_t addr, val;

    if (off == 0) {
        return cdj_dsp_host_hpic(&s->host);
    }
    if (off - WIN_OFF >= WIN_SIZE) {
        note_outside(s, off, "read");
        return 0;
    }
    addr = hpi_page(s) + (off - WIN_OFF);
    val = cdj_dsp_host_read_word(&s->host, addr) >> (addr & 3) * 8;
    if (size < 4) {
        val &= (1u << size * 8) - 1;
    }
    s->win_reads++;
    qatomic_set(&s->hpi_words, s->hpi_words + 1);
    cdj_dsp_count(&s->polls, addr, val);
    return val;
}

/*
 * CDJ_DSP_WINDOW_TRACE=1 (research, off by default): one line per write MAIN
 * makes to the control words, +0x7b00..+0x7d3f and +0x8100..+0x813f, with the
 * value, the guest time and MAIN's pc and pr, to find who writes a word or to
 * compare the command streams of two runs.  The window is RAM, so gdb
 * watchpoints on it stop the guest at every hit; this does not.  The words
 * MAIN rewrites all the time (the rate words +0x7bc0, +0x7bc4, +0x7bd4 and the
 * ~333 Hz ones +0x7bc8, +0x7bcc, +0x7bd0, +0x7bdc, +0x7c00, +0x7c50..+0x7c60:
 * 98 % of the lines of a stock run) are left out unless the value is "all".
 * The counterpart of CDJ_DSP_READ_TRACE.
 */
static bool window_trace_periodic(uint32_t wo)
{
    return wo == 0x7bc0 || wo == 0x7bc4 || wo == 0x7bc8 || wo == 0x7bcc || wo == 0x7bd0 || wo == 0x7bd4 ||
           wo == 0x7bdc || wo == 0x7c00 || (wo >= 0x7c50 && wo <= 0x7c60);
}

static void window_write_trace(uint32_t wo, uint64_t val, unsigned size)
{
    static int trace = -1;                 /* 0 off, 1 without the periodic words, 2 all */
    CPUState *cs = current_cpu;            /* NULL: not a CPU access (qtest, a DMA) */
    uint64_t data[8] = { 0 };

    if (trace < 0) {
        const char *v = getenv("CDJ_DSP_WINDOW_TRACE");
        trace = !v || !*v || !strcmp(v, "0") ? 0 : !strcmp(v, "all") ? 2 : 1;
    }
    if (!trace || !((wo >= 0x7b00 && wo < 0x7d40) || (wo >= 0x8100 && wo < 0x8140)) ||
        (trace == 1 && window_trace_periodic(wo))) {
        return;
    }
    /* env->pc is not written back for a store: the unwinder has the storing instruction's. */
    if (cs) {
        cpu_unwind_state_data(cs, cs->mem_io_pc, data);
    }
    fprintf(stderr, "cdj2000-win: +0x%04x size %u = 0x%08x t=%.4f pc=%08x pr=%08x\n", wo, size, (uint32_t)val,
            qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9, (uint32_t)data[0], cs ? SUPERH_CPU(cs)->env.pr : 0);
}

static void hpi_write(void *opaque, hwaddr off, uint64_t val, unsigned size)
{
    CdjC6727 *s = opaque;
    uint32_t addr, word, shift;

    if (off == 0) {
        CDJ_DSP_HOST_GUARD(&s->host);

        s->dspint_writes += cdj_dsp_host_main_hpic(&s->host, val);
        return;
    }
    if (off - WIN_OFF >= WIN_SIZE) {
        note_outside(s, off, "write");
        return;
    }
    addr = hpi_page(s) + (off - WIN_OFF);
    s->win_writes++;
    qatomic_set(&s->hpi_words, s->hpi_words + 1);
    window_write_trace(off - WIN_OFF, val, size);
    if (size < 4) {
        shift = (addr & 3) * 8;
        word = cdj_dsp_host_read_word(&s->host, addr);
        val = (word & ~(((1u << size * 8) - 1) << shift)) | val << shift;
    }
    if (!cdj_dsp_host_write_word(&s->host, addr, val)) {
        s->dropped++;
        return;
    }
    if ((off - WIN_OFF) == WIN_CONTROL && size == 4) {
        fprintf(stderr, "cdj2000-dsp: control +0x%04x command 0x%08x (c6727) "
                "t=%.3f\n", WIN_CONTROL, (uint32_t)val,
                qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9);
    }
    if (!s->host.core && addr == ROM_START && val && s->host.enabled) {
        dsp_start(s);
    }
}

static const MemoryRegionOps hpi_ops = {
    .read = hpi_read,
    .write = hpi_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

static void c6727_exit_report(Notifier *n, void *data)
{
    CdjC6727 *s = container_of(n, CdjC6727, exit);
    const char *dir = getenv("CDJ_HPI_DUMP");
    unsigned i;

    info_report("c6727.hpi: %" PRIu64 " window writes (%" PRIu64
                " outside RAM), %" PRIu64 " window reads, page 0x%08x",
                s->win_writes, s->dropped, s->win_reads, hpi_page(s));
    info_report("c6727.hpi: %" PRIu64 " accesses outside HPIC and the window"
                ", last at +0x%05" HWADDR_PRIx, s->outside, s->outside_last);
    info_report("c6727: control register 9 written %" PRIu64 " times, last "
                "0x%08x", s->creg9_writes, s->creg9_last);
    info_report("c6727: MAIN raised DSPINT %" PRIu64 " times",
                s->dspint_writes);
    for (i = 0; i < s->polls.n; i++) {
        info_report("c6727.hpi: host read 0x%08x x%" PRIu64 ", last 0x%08x",
                    s->polls.e[i].addr, s->polls.e[i].count,
                    s->polls.e[i].last);
    }
    if (dir && *dir) {
        cdj_dsp_dump_mem(dir, "iram.bin", s->iram, IRAM_SIZE);
        cdj_dsp_dump_mem(dir, "sdram.bin", s->sdram, dump_sdram_bytes());
    }
    if (s->host.core) {
        c66x_mem_stall_stats ms;

        c66x_get_mem_stall(s->host.core, &ms);
        if (ms.reads || ms.writes) {
            info_report("c6727: %" PRIu64 " SDRAM reads, %" PRIu64 " writes, "
                        "%" PRIu64 " wait cycles", ms.reads, ms.writes,
                        ms.cycles);
        }
    }
    if (s->host.core && s->l1p_fills) {
        l1p_report(s);
    }
    if (s->host.core && s->bus) {
        info_report("c6727: %" PRIu64 " cycles waiting for the dMAX's SDRAM "
                    "bursts, %" PRIu64 " for %" PRIu64 " HPI and %" PRIu64
                    " dMAX words in internal RAM", s->emif_wait,
                    s->hpi_charged + s->dmax_charged, s->hpi_charged,
                    s->dmax_charged);
    }
    if (s->host.core && getenv("CDJ_C6727_WPORT")) {
        info_report("c6727: %" PRIu64 " write-port conflicts",
                    c66x_write_port_conflicts(s->host.core));
    }
    if (getenv("CDJ_C6727_L1P_WATCH")) {
        info_report("c6727.l1p: %" PRIu64 " first fetches, %" PRIu64 " stores "
                    "into fetched code (%" PRIu64 " into prefetched lines)",
                    s->l1p_first, s->l1p_stale, s->l1p_stale_pre);
    }
    cdj_dmax_report(&s->dmax);
    cdj_dsp_host_report(&s->host);
    if (s->host.core) {
        c66x_record_close(s->host.core);
    }
}

static void c6727_watch(void *opaque)
{
    CdjC6727 *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t page = hpi_page(s);

    if (s->host.core) {
        uint32_t frames = cdj_dsp_host_read_word(&s->host, page + WIN_POS_FRAMES);
        uint32_t sub = cdj_dsp_host_read_word(&s->host, page + WIN_POS_SUB);
        uint32_t record = cdj_dsp_host_read_word(&s->host, page + WIN_POS_RECORD);

        if (frames != s->watch_frames && now - s->pos_print_ns >= 5 * NANOSECONDS_PER_SECOND) {
            int64_t ms = (int64_t)frames * 1000 / 75 + (int64_t)sub * 1000 / 44100;

            s->pos_print_ns = now;
            fprintf(stderr, "cdj2000-dsp: position %" PRId64 " ms = frame %u + %u "
                    "samples, record %u (c6727) t=%.3f\n", ms, frames, sub,
                    record, now / 1e9);
        }
        s->watch_frames = frames;
    }
    if (s->report_every_ns && now - s->report_ns >= s->report_every_ns) {
        /* The core's place against the virtual clock since the last line,
         * + behind; the thread samples it at every turn of its loop. */
        int64_t lag = qatomic_xchg(&s->host.win_lag_ns, INT64_MIN);
        int64_t lead = qatomic_xchg(&s->host.win_lead_ns, INT64_MAX);

        s->report_ns = now;
        fprintf(stderr, "c6727: t=%.3f pc 0x%08x %s, %" PRIu64 " commands, %"
                PRIu64 " HINT edges, %" PRIu64 " DSPINT, window %" PRIu64
                " writes / %" PRIu64 " reads, page 0x%08x, %" PRId64 " ms behind"
                ", %+" PRId64 "..%+" PRId64 " us since the last line, %" PRIu64
                " McASP ticks late\n",
                now / 1e9, s->host.core ? c66x_get_pc(s->host.core) : 0,
                s->host.running ? "running" : "stopped", s->host.commands,
                s->host.hint_edges, s->dspint_writes, s->win_writes,
                s->win_reads, page,
                (now - qatomic_read(&s->host.dsp_ns)) / SCALE_MS,
                lead == INT64_MAX ? 0 : lead / SCALE_US,
                lag == INT64_MIN ? 0 : lag / SCALE_US, s->dmax.audio_overruns);
    }
    timer_mod(s->watch, now + WATCH_NS);
}

static int c6727_post_load(void *opaque, int version_id)
{
    CdjC6727 *s = opaque;

    if (s->host.snap->len) {
        dsp_attach(s);
        cdj_dsp_host_resume(&s->host);
    }
    return 0;
}

static const VMStateDescription vmstate_c6727 = {
    .name = "cdj-c6727",
    .version_id = 1,
    .minimum_version_id = 1,
    .post_load = c6727_post_load,
    .fields = (const VMStateField[]) {
        VMSTATE_STRUCT(host, CdjC6727, 1, vmstate_cdj_dsp_host, CdjDspHost),
        VMSTATE_UINT32_ARRAY(cfg, CdjC6727, CFG_SIZE / 4),
        VMSTATE_UINT32(spi_in, CdjC6727),
        CDJ_VMSTATE_SPAN(CdjC6727, dmax.ctl, dmax.audio_overruns),
        VMSTATE_UINT32_ARRAY(mcasps.gblctl, CdjC6727, 3),
        VMSTATE_END_OF_LIST()
    }
};

void cdj_c6727_set_idle_loop(uint32_t head, uint32_t stack_lo,
                             uint32_t stack_hi)
{
    c6727.idle_head = head;
    c6727.idle_lo = stack_lo;
    c6727.idle_hi = stack_hi;
}

const CdjDspWires *cdj_c6727_init(MemoryRegion *sysmem, hwaddr hpi_base)
{
    CdjC6727 *s = &c6727;

    s->iram = cdj_dsp_ram(&s->iram_ram, "c6727.iram", IRAM_SIZE);
    s->sdram = cdj_dsp_ram(&s->sdram_ram, "c6727.sdram", SDRAM_SIZE);
    /* The ROM loader leaves the page on internal RAM, where MAIN writes the
     * first image before the DSP has run anything of it. */
    s->cfg[CFG_HPIAMSB / 4] = IRAM_BASE >> 24;
    cdj_dsp_host_init(&s->host, "c6727", "C6727", 300, set_command_pins, s);
    s->host.dspint_line = DSPINT_IRQ;
    cdj_dsp_audio_arm();
    s->mcasps = (DspMcasps){ MCASP_BASE, MCASP_STRIDE };
    s->dmax.ram = dmax_ram;
    s->dmax.set_irq = dmax_set_irq;
    s->dmax.stored = dmax_stored;
    s->dmax.audio_frame = dmax_audio_frame;
    s->dmax.chip = s;
    s->host.after_chunk = dmax_after_chunk;
    s->dmax.now_ns = dmax_now_ns;
    {
        const char *strict = getenv("CDJ_C6727_MCASP_STRICT");
        const char *mbps = getenv("CDJ_C6727_DMAX_MBPS");

        s->dmax.strict = strict && *strict && strcmp(strict, "0");
        s->dmax.bytes_per_us = mbps ? atoi(mbps) : 0;
        s->bus = env_on("CDJ_C6727_BUS");
        if (s->bus) {
            s->dmax.quantum = dmax_quantum;
        }
        if (s->dmax.strict || s->dmax.bytes_per_us || s->bus) {
            s->host.after_slice = dmax_after_slice;
        }
        if (env_on("CDJ_C6727_LOAD")) {
            s->dmax.audio_half = load_half;
        }
    }
    {
        /* The copy-wait loop at 0x80037FC8 must take the completion
         * interrupt once the copy takes time (c66x_irq_after_branch). */
        const char *iab = getenv("CDJ_C6727_IRQ_AFTER_BRANCH");
        bool on = iab && *iab ? strcmp(iab, "0") != 0
                                : s->dmax.bytes_per_us != 0 || s->bus;

        c66x_irq_after_branch(NULL, on);
        if (on) {
            info_report("c6727: interrupts taken as soon as no branch is in flight");
        }
    }
    s->host.ram = host_ram;
    s->host.slice_cycles = s->dmax.strict ? 2000 : C6727_SLICE_CYCLES;

    memory_region_init_io(&s->iomem, NULL, &hpi_ops, s, "c6727.hpi", 0x100000);
    memory_region_add_subregion(sysmem, hpi_base, &s->iomem);
    s->exit.notify = c6727_exit_report;
    if (getenv("CDJ_HPI_DUMP") && *getenv("CDJ_HPI_DUMP") && !cdj_report_enabled()) {
        qemu_add_exit_notifier(&s->exit);       /* the dump needs no report */
    } else {
        cdj_add_exit_report(&s->exit);
    }
    vmstate_register_any(NULL, &vmstate_c6727, s);
    {
        const char *every = getenv("CDJ_C6727_REPORT_S");

        s->report_every_ns = every ? (int64_t)(atof(every) * NANOSECONDS_PER_SECOND) : 0;
    }
    s->watch = timer_new_ns(QEMU_CLOCK_VIRTUAL, c6727_watch, s);
    timer_mod(s->watch, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + WATCH_NS);
    return &s->host.wires;
}
