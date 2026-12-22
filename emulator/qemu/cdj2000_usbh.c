/*
 * Pioneer CDJ-2000 -- the SH7764 USB module in host mode.
 *
 * See cdj2000_usbh.h for what this is and why.  The register map and the bit
 * names are the SH7764 hardware manual's (section 21, tables 21.2 onward);
 * the behaviour is the subset the Cente USBH driver in the MAIN loader and
 * application exercises, each rule below citing the driver code that needs
 * it.  Where the manual describes timing (tokens every frame, double
 * buffering) the model is simpler: a transaction is issued as soon as a pipe
 * is ready, one packet at a time, from a timer so that the register write
 * that arms it has returned before its interrupt arrives.
 *
 * Copyright (C) 2026 LycheeAPPF
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/timer.h"
#include "qemu/cutils.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "hw/core/sysbus.h"
#include "hw/sh4/sh.h"
#include "hw/usb/usb.h"
#include "qemu/aio.h"
#include "qemu/main-loop.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "system/system.h"

#include "cdj2000_input.h"
#include "cdj2000_media_rate.h"
#include "cdj2000_usbh.h"
#include "cdj_c6727.h"              /* cdj_add_exit_report() */

/* Register offsets, manual table 21.2. */
#define R_SYSCFG        0x00
#define R_BUSWAIT       0x02
#define R_SYSSTS        0x04
#define R_DVSTCTR       0x08
#define R_TESTMODE      0x0c
#define R_D0FBCFG       0x10
#define R_D1FBCFG       0x12
#define R_CFIFO         0x14
#define R_D0FIFO        0x18
#define R_D1FIFO        0x1c
#define R_CFIFOSEL      0x20
#define R_CFIFOCTR      0x22
#define R_D0FIFOSEL     0x28
#define R_D0FIFOCTR     0x2a
#define R_D1FIFOSEL     0x2c
#define R_D1FIFOCTR     0x2e
#define R_INTENB0       0x30
#define R_INTENB1       0x32
#define R_BRDYENB       0x36
#define R_NRDYENB       0x38
#define R_BEMPENB       0x3a
#define R_SOFCFG        0x3c
#define R_INTSTS0       0x40
#define R_INTSTS1       0x42
#define R_BRDYSTS       0x46
#define R_NRDYSTS       0x48
#define R_BEMPSTS       0x4a
#define R_FRMNUM        0x4c
#define R_UFRMNUM       0x4e
#define R_USBADDR       0x50
#define R_USBREQ        0x54
#define R_USBVAL        0x56
#define R_USBINDX       0x58
#define R_USBLENG       0x5a
#define R_DCPCFG        0x5c
#define R_DCPMAXP       0x5e
#define R_DCPCTR        0x60
#define R_PIPESEL       0x64
#define R_PIPECFG       0x68
#define R_PIPEBUF       0x6a
#define R_PIPEMAXP      0x6c
#define R_PIPEPERI      0x6e
#define R_PIPE1CTR      0x70        /* ..0x80 = PIPE9CTR */
#define R_PIPE1TRE      0x90        /* TRE/TRN pairs to 0xa2, pipes 1..5 */
#define R_DEVADD0       0xd0        /* ..0xe4 = DEVADDA */

#define SYSCFG_USBE     0x0001
#define SYSCFG_DPRPU    0x0010
#define SYSCFG_DRPD     0x0020
#define SYSCFG_DCFM     0x0040
#define SYSCFG_HSE      0x0080
#define SYSCFG_SCKE     0x0400

#define DVSTCTR_UACT    0x0010
#define DVSTCTR_RESUME  0x0020
#define DVSTCTR_USBRST  0x0040
#define DVSTCTR_RWUPE   0x0080
#define DVSTCTR_WKUP    0x0100
#define DVSTCTR_RHST    0x0007
#define RHST_LOW        1
#define RHST_FULL       2
#define RHST_HIGH       3
#define RHST_RESETTING  4

#define FIFOSEL_CURPIPE 0x000f
#define FIFOSEL_ISEL    0x0020
#define FIFOSEL_DREQE   0x1000

#define FIFOCTR_DTLN    0x0fff
#define FIFOCTR_FRDY    0x2000
#define FIFOCTR_BCLR    0x4000
#define FIFOCTR_BVAL    0x8000

#define INTSTS0_BRDY    0x0100
#define INTSTS0_NRDY    0x0200
#define INTSTS0_BEMP    0x0400
#define INTSTS0_STICKY  0xf800      /* VBINT RESM SOFR DVST CTRT: never set here */

#define INTSTS1_SACK    0x0010
#define INTSTS1_SIGN    0x0020
#define INTSTS1_EOFERR  0x0040
#define INTSTS1_ATTCH   0x0800
#define INTSTS1_DTCH    0x1000
#define INTSTS1_BCHG    0x4000
#define INTSTS1_ALL     (INTSTS1_SACK | INTSTS1_SIGN | INTSTS1_EOFERR | \
                         INTSTS1_ATTCH | INTSTS1_DTCH | INTSTS1_BCHG)

#define DCPCTR_SUREQ    0x4000
#define DCPCTR_SUREQCLR 0x0800
#define DCPCFG_DIR      0x0010
#define DCPMAXP_MXPS    0x007f

#define PIPECTR_BSTS    0x8000
#define PIPECTR_INBUFM  0x4000
#define PIPECTR_ACLRM   0x0200
#define PIPECTR_SQCLR   0x0100
#define PIPECTR_SQSET   0x0080
#define PIPECTR_SQMON   0x0040
#define PIPECTR_PBUSY   0x0020
#define PIPECTR_PID     0x0003
#define PID_NAK         0
#define PID_BUF         1
#define PID_STALL       3

#define PIPECFG_TYPE    0xc000
#define PIPECFG_TYPE_BULK 0x4000
#define PIPECFG_SHTNAK  0x0080
#define PIPECFG_DIR     0x0010
#define PIPECFG_EPNUM   0x000f
#define PIPEMAXP_MXPS   0x07ff
#define MAXP_DEVSEL     0xf000

#define TRE_TRENB       0x0200
#define TRE_TRCLR       0x0100

/* DEVADDn, manual 21.3.39; one per address 0 to 10 (DEVSEL). */
#define NR_DEVADD       11
#define DEVADD_UPPHUB   0x7800
#define DEVADD_HUBPORT  0x0700
#define DEVADD_USBSPD   0x00c0
#define DEVADD_WRITABLE (DEVADD_UPPHUB | DEVADD_HUBPORT | DEVADD_USBSPD)
#define USBSPD_FULL     2
#define USBSPD_HIGH     3

#define NR_PIPES        10
#define NR_FIFOS        3           /* CFIFO, D0FIFO, D1FIFO */
#define PKT_BUF_SIZE    1024        /* a high-speed bulk packet is 512 */
#define NAK_RETRY_NS    1000000     /* a frame */
#define KICK_NS         20000       /* long enough for the arming ISR to return */
#define MICROFRAME_NS   125000      /* a high-speed microframe */

typedef struct CdjUsbhPipe {
    unsigned nr;
    uint16_t cfg, buf, maxp, peri;  /* the PIPESEL window (pipes 1..9) */
    uint16_t ctr;                   /* PIPEnCTR / DCPCTR's writable bits */
    uint16_t tre, trn;
    unsigned trn_count;             /* packets received since TRCLR */
    GByteArray *rx;                 /* received, not yet read out */
    unsigned rx_pos;
    bool rx_zlp;                    /* a zero-length packet awaits its BRDY read */
    GByteArray *tx;                 /* written by the CPU or the DMAC */
    unsigned tx_pos;
    bool tx_valid;                  /* BVAL: the buffer may go on the wire */
    bool tx_dma;                    /* DMA-filled, not whole packets: full ones go */
    int64_t tx_hold_until;          /* a DMA-filled buffer waits for the schedule */
    bool stopped;                   /* no more IN tokens until PID is rewritten */
    uint32_t in_total;              /* DCP: data-stage bytes since the SETUP */
    unsigned retries;
    USBPacket packet;
    bool inflight;
    /*
     * A bulk IN packet the device has answered, held back by
     * CDJ_USB_READ_BPS until held_until: the pipe stays busy (inflight) and
     * nothing reaches the buffer before then.  held_ns is the delay, for the
     * read log.
     */
    bool held;
    int64_t held_until;
    int64_t held_ns;
    /* CDJ_USB_HALT: the CSW the device sent while the pipe answered STALL. */
    bool halt_csw;
    uint8_t halt_buf[13];
    uint8_t pkt_buf[PKT_BUF_SIZE];
} CdjUsbhPipe;

typedef struct CdjUsbhDma {
    bool active;
    bool to_fifo;
    hwaddr memory;
    uint32_t remaining;
    uint32_t moved;
    unsigned channel;
} CdjUsbhDma;

/*
 * Stress mode's faults on the stick's bulk-only transport, each one in EVERY
 * (on average) of what it applies to, drawn from a stream of its own:
 *
 *   CDJ_USB_NAK=EVERY         a bulk IN token is NAKed; the module retries it
 *                             a frame later, as the hardware does;
 *   CDJ_USB_HALT=EVERY        a CSW is answered with a STALL; the device's CSW
 *                             goes to the first IN on that pipe after the
 *                             driver has cleared the halt (BOT 5.3.3), or is
 *                             dropped when a new CBW goes out first;
 *   CDJ_USB_SHORT=EVERY       a READ(10) of two blocks or more goes to the
 *                             device one block shorter: the device pads the
 *                             last block and its CSW has a residue of 512 (BOT
 *                             case 4, Hi > Di);
 *   CDJ_USB_READ_ERROR=EVERY  a READ(10) goes to the device with an LBA past
 *                             any stick's end: it fails it (padding, CSW
 *                             status 1), and the REQUEST SENSE that follows
 *                             answers MEDIUM ERROR, UNRECOVERED READ ERROR
 *                             (03/11/00) instead of the device's 05/21/00.
 *
 * The SCSI side stays QEMU's usb-storage: only a CBW on its way out and a
 * sense on its way in are changed.  All off by default, and off changes
 * nothing.  CDJ_REPORT=1 counts each at exit.
 */
enum { FAULT_NAK, FAULT_HALT, FAULT_SHORT, FAULT_READ_ERROR, NR_FAULTS };

static const char *const fault_knob[NR_FAULTS] = {
    "CDJ_USB_NAK", "CDJ_USB_HALT", "CDJ_USB_SHORT", "CDJ_USB_READ_ERROR",
};

typedef struct CdjUsbhFaults {
    bool on;
    uint64_t every[NR_FAULTS];
    CdjStressRng rng[NR_FAULTS];
    uint64_t count[NR_FAULTS];
    uint64_t csw_after_halt, halt_dropped, sense;
    bool sense_due;                 /* the next CBW may be the REQUEST SENSE */
    bool sense_patch;               /* its data is the sense to change */
    Notifier exit;
} CdjUsbhFaults;

#define TYPE_CDJ_USBH "cdj2000-usbh"
OBJECT_DECLARE_SIMPLE_TYPE(CdjUsbhState, CDJ_USBH)

struct CdjUsbhState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    MemoryRegion iomem_p4;
    USBBus bus;
    /*
     * Two ports, though the SoC has one: QEMU slips a full-speed hub in
     * front of a device plugged into a bus with a single free port
     * (bus.c usb_claim_port), and the driver then enumerates the hub.  The
     * second port stays empty; whichever holds the device is `active`.
     */
    USBPort ports[2];
    USBPort *active;
    qemu_irq irq;
    bool irq_level;

    uint16_t reg[CDJ_USBH_SIZE / 2];
    CdjUsbhPipe pipe[NR_PIPES];
    CdjUsbhDma dma[NR_FIFOS];       /* index 1 = D0FIFO, 2 = D1FIFO */

    QEMUTimer *timer;
    int64_t timer_at;
    bool attached;
    bool reset_done;                /* USBRST has been through 1 and back */
    bool setup_pending;
    uint64_t packet_id;
    bool sync;                          /* CDJ_USB_SYNC */
    bool trace;
    bool trace_scsi;                    /* CDJ_USBH_TRACE=scsi */
    bool trace_on_write;                /* =scsi+write: full trace after a WRITE */
    unsigned trace_left;                /* lines of that full trace still to go */
    CdjMediaRate rate;                  /* CDJ_USB_READ_BPS, CDJ_READ_LOG */
    CdjUsbhFaults fault;
    /*
     * CDJ_USB_XFER_LOG=1: one line per mass-storage command, from its CBW
     * on the wire to its CSW in the buffer, with the guest code that wrote
     * the CBW (`armed`, taken at the CPU's FIFO write); a table per task at
     * exit.  Bulk-only runs one command at a time, so one record is open.
     */
    bool xfer_log;
    CdjCaller armed;
    struct {
        bool open;
        CdjCaller who;
        uint8_t op;
        uint32_t lba, blocks, len;
        int64_t start, held;
    } xfer;
    struct {
        char task[41];
        uint64_t commands, bytes;
        int64_t busy, held;
    } xfer_task[32];
    Notifier xfer_exit;

    CdjUsbhDmaDone dma_done;
    void *dma_opaque;
};

static CdjUsbhState *cdj_usbh_singleton;

static inline uint16_t rd(CdjUsbhState *s, unsigned off)
{
    return s->reg[off / 2];
}

static inline void wr(CdjUsbhState *s, unsigned off, uint16_t value)
{
    s->reg[off / 2] = value;
}

static void cdj_usbh_trace(CdjUsbhState *s, const char *fmt, ...)
    G_GNUC_PRINTF(2, 3);

static void cdj_usbh_trace(CdjUsbhState *s, const char *fmt, ...)
{
    va_list ap;

    if (!s->trace && !s->trace_scsi) {
        return;
    }
    if (s->trace_left && !--s->trace_left) {
        s->trace = false;           /* the window after a WRITE is over */
    }
    fprintf(stderr, "cdj2000-usbh %.3f: ",
            qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

/* ---- interrupts ------------------------------------------------------- */

static uint16_t cdj_usbh_intsts0(CdjUsbhState *s)
{
    uint16_t value = rd(s, R_INTSTS0) & INTSTS0_STICKY;

    /*
     * BRDY/NRDY/BEMP in INTSTS0 are summaries of the per-pipe status ANDed
     * with the per-pipe enable (manual 21.3.16), which is why the driver's
     * ISR (0x0400bc44) can clear INTSTS0 by writing its complement and still
     * find the pipe bits in BRDYSTS afterwards.
     */
    if (rd(s, R_BRDYSTS) & rd(s, R_BRDYENB)) {
        value |= INTSTS0_BRDY;
    }
    if (rd(s, R_NRDYSTS) & rd(s, R_NRDYENB)) {
        value |= INTSTS0_NRDY;
    }
    if (rd(s, R_BEMPSTS) & rd(s, R_BEMPENB)) {
        value |= INTSTS0_BEMP;
    }
    return value;
}

static void cdj_usbh_update_irq(CdjUsbhState *s)
{
    bool level = (cdj_usbh_intsts0(s) & rd(s, R_INTENB0) & 0xff00) != 0
        || (rd(s, R_INTSTS1) & rd(s, R_INTENB1) & INTSTS1_ALL) != 0;

    if (level != s->irq_level) {
        s->irq_level = level;
        if (s->trace) {
            cdj_usbh_trace(s, "irq %d (INTSTS0 %#06x INTENB0 %#06x INTSTS1 %#06x "
                       "INTENB1 %#06x BRDY %#05x NRDY %#05x BEMP %#05x)",
                       level, cdj_usbh_intsts0(s), rd(s, R_INTENB0),
                       rd(s, R_INTSTS1), rd(s, R_INTENB1), rd(s, R_BRDYSTS),
                       rd(s, R_NRDYSTS), rd(s, R_BEMPSTS));
        }
        qemu_set_irq(s->irq, level);
    }
}

static void cdj_usbh_raise1(CdjUsbhState *s, uint16_t bits)
{
    wr(s, R_INTSTS1, rd(s, R_INTSTS1) | bits);
    cdj_usbh_update_irq(s);
}

static void cdj_usbh_pipe_status(CdjUsbhState *s, unsigned reg, unsigned pipe)
{
    wr(s, reg, rd(s, reg) | (1u << pipe));
    cdj_usbh_update_irq(s);
}

/* ---- the timer that issues transactions -------------------------------- */

static void cdj_usbh_kick(CdjUsbhState *s, int64_t delay_ns)
{
    int64_t at = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + delay_ns;

    if (!timer_pending(s->timer) || at < s->timer_at) {
        s->timer_at = at;
        timer_mod(s->timer, at);
    }
}

/* ---- pipe geometry ----------------------------------------------------- */

static inline bool pipe_is_dcp(const CdjUsbhPipe *p)
{
    return p->nr == 0;
}

/* Transmitting (host to device) or receiving, as the driver configured it. */
static bool pipe_transmits(CdjUsbhState *s, const CdjUsbhPipe *p)
{
    if (pipe_is_dcp(p)) {
        return (rd(s, R_DCPCFG) & DCPCFG_DIR) != 0;
    }
    return (p->cfg & PIPECFG_DIR) != 0;
}

static unsigned pipe_maxp(CdjUsbhState *s, const CdjUsbhPipe *p)
{
    unsigned maxp = pipe_is_dcp(p) ? rd(s, R_DCPMAXP) & DCPMAXP_MXPS
                                   : p->maxp & PIPEMAXP_MXPS;

    return maxp ? maxp : 64;
}

static unsigned pipe_devsel(CdjUsbhState *s, const CdjUsbhPipe *p)
{
    uint16_t maxp = pipe_is_dcp(p) ? rd(s, R_DCPMAXP) : p->maxp;

    return (maxp & MAXP_DEVSEL) >> 12;
}

static bool pipe_is_bulk(const CdjUsbhPipe *p)
{
    return !pipe_is_dcp(p) && (p->cfg & PIPECFG_TYPE) == PIPECFG_TYPE_BULK;
}

static unsigned pipe_epnum(const CdjUsbhPipe *p)
{
    return pipe_is_dcp(p) ? 0 : p->cfg & PIPECFG_EPNUM;
}

static unsigned pipe_rx_avail(const CdjUsbhPipe *p)
{
    return p->rx->len - p->rx_pos;
}

static void pipe_rx_clear(CdjUsbhPipe *p)
{
    g_byte_array_set_size(p->rx, 0);
    p->rx_pos = 0;
    p->rx_zlp = false;
}

static void pipe_tx_clear(CdjUsbhPipe *p)
{
    g_byte_array_set_size(p->tx, 0);
    p->tx_pos = 0;
    p->tx_valid = false;
    p->tx_dma = false;
}

static void pipe_set_pid(CdjUsbhPipe *p, unsigned pid)
{
    p->ctr = (p->ctr & ~PIPECTR_PID) | (pid & PIPECTR_PID);
}

/* Whether fault `f` hits now; counts it. */
static bool cdj_usbh_fault(CdjUsbhState *s, unsigned f)
{
    if (!s->fault.every[f]
        || cdj_stress_range(&s->fault.rng[f], 1, s->fault.every[f]) != 1) {
        return false;
    }
    s->fault.count[f]++;
    return true;
}

/* The FIFO port's pipe: CURPIPE of that port's select register. */
static CdjUsbhPipe *fifo_pipe(CdjUsbhState *s, unsigned fifo)
{
    static const unsigned sel[NR_FIFOS] = { R_CFIFOSEL, R_D0FIFOSEL,
                                            R_D1FIFOSEL };
    unsigned nr = rd(s, sel[fifo]) & FIFOSEL_CURPIPE;

    /*
     * The DCP is reached through the CFIFO port only; on D0FIFO/D1FIFO
     * CURPIPE = 0 selects no pipe (the Renesas USB modules' convention; the
     * SH7764 section was not re-read for this).  The driver
     * sets DREQE with CURPIPE still 0 (D0FIFOSEL = 0x1800) and picks the
     * pipe only after the DMAC is running (0x1802); a transfer served in
     * between went into the DCP's buffer and left the bulk pipe empty.
     */
    if (fifo != 0 && nr == 0) {
        return NULL;
    }
    return nr < NR_PIPES ? &s->pipe[nr] : NULL;
}

/*
 * Whether an access through this port reaches the pipe's transmit buffer.
 * For the DCP on the CFIFO that is ISEL (manual 21.3.8), which the driver
 * flips per stage (0x0400b79a: ISEL for the OUT data, cleared for the IN
 * status); everywhere else it is the pipe's direction.
 */
static bool fifo_writes(CdjUsbhState *s, unsigned fifo, const CdjUsbhPipe *p)
{
    if (fifo == 0 && pipe_is_dcp(p)) {
        return (rd(s, R_CFIFOSEL) & FIFOSEL_ISEL) != 0;
    }
    return pipe_transmits(s, p);
}

/* ---- DMA (the DMAC's burst port reads and writes) ---------------------- */

static void cdj_usbh_dma_finish(CdjUsbhState *s, unsigned fifo)
{
    CdjUsbhDma *dma = &s->dma[fifo];

    dma->active = false;
    cdj_usbh_trace(s, "dma fifo%u channel %u done, %u bytes", fifo,
                   dma->channel, dma->moved);
    if (s->dma_done) {
        s->dma_done(s->dma_opaque, dma->channel, dma->moved);
    }
}

/*
 * Move what can be moved between the FIFO's pipe and memory.  Only while
 * DREQE is set on that port's select register: the driver programs the DMAC
 * first (0x0400b3a0) and only then points D0FIFOSEL at the pipe with DREQE
 * (0x0400c81a), so a transfer that ran on CHCR.DE would read the wrong pipe.
 */
static void cdj_usbh_dma_service(CdjUsbhState *s, unsigned fifo)
{
    static const unsigned sel[NR_FIFOS] = { R_CFIFOSEL, R_D0FIFOSEL,
                                            R_D1FIFOSEL };
    CdjUsbhDma *dma = &s->dma[fifo];
    CdjUsbhPipe *p;

    if (!dma->active || !(rd(s, sel[fifo]) & FIFOSEL_DREQE)) {
        return;
    }
    p = fifo_pipe(s, fifo);
    if (!p) {
        return;
    }
    if (dma->to_fifo) {
        /*
         * Memory to the transmit buffer, all of it at once: the DMAC's part
         * is over when the last byte has left memory, and the pipe sends the
         * buffer out in maximum-packet pieces from there.
         */
        if (!p->tx_valid && dma->remaining) {
            uint32_t n = dma->remaining;
            unsigned old = p->tx->len;

            g_byte_array_set_size(p->tx, old + n);
            address_space_read(&address_space_memory, dma->memory,
                               MEMTXATTRS_UNSPECIFIED, p->tx->data + old, n);
            dma->memory += n;
            dma->remaining -= n;
            dma->moved += n;
            /*
             * A buffer goes on the wire when it holds a whole packet, or on
             * BVAL. A transfer that is not whole packets gets its tail by PIO
             * (WRITE(10) of 2048 bytes: 2016 by DMA, 32 by PIO; the driver
             * writes no BVAL, the tail fills the last packet), so until then
             * only the whole packets go. Sending all of it after the hold
             * put the 480-byte part on the wire alone whenever the driver
             * wrote the tail later than a microframe: the command got no
             * CSW, and the driver's 5 s timeout stalled all file I/O.
             */
            if (p->tx->len % pipe_maxp(s, p)) {
                p->tx_dma = true;
            } else {
                p->tx_valid = true;
            }
            /*
             * The DMAC is done the moment the last byte has left memory; the
             * host puts the packet on the bus only in its schedule, and the
             * driver's DMA-end path runs in between: it NAKs the pipe, writes
             * BVAL (0x8000 to D0FIFOCTR) and lets it go again.  On the board
             * that BVAL meets the full buffer and adds nothing; sent at once,
             * the buffer was already empty, the BVAL went out as a
             * zero-length packet, the stick STALLed it, and every WRITE(10)
             * was retried every 50 ms for good -- a USB LOAD never started
             * its stream (E-8302 3611).  So the buffer waits a microframe.
             */
            p->tx_hold_until = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + MICROFRAME_NS;
            cdj_usbh_kick(s, MICROFRAME_NS);
        }
    } else {
        unsigned avail = pipe_rx_avail(p);
        uint32_t n = MIN(avail, dma->remaining);

        if (n) {
            address_space_write(&address_space_memory, dma->memory,
                                MEMTXATTRS_UNSPECIFIED,
                                p->rx->data + p->rx_pos, n);
            p->rx_pos += n;
            dma->memory += n;
            dma->remaining -= n;
            dma->moved += n;
            if (pipe_rx_avail(p) == 0) {
                pipe_rx_clear(p);
                /* The buffer has room again; the next IN may go out. */
                cdj_usbh_kick(s, KICK_NS);
            }
        }
    }
    if (dma->remaining == 0) {
        cdj_usbh_dma_finish(s, fifo);
    }
}

bool cdj_usbh_dma_start(hwaddr offset, bool to_fifo, hwaddr memory,
                        uint32_t nr_bytes, unsigned channel)
{
    CdjUsbhState *s = cdj_usbh_singleton;
    unsigned fifo;
    CdjUsbhDma *dma;

    if (!s) {
        return false;
    }
    fifo = offset == CDJ_USBH_D1FIFO_BURST ? 2 : 1;
    dma = &s->dma[fifo];
    if (dma->active) {
        warn_report("cdj2000-usbh: DMA on fifo%u restarted with %u bytes "
                    "still outstanding", fifo, dma->remaining);
    }
    dma->active = true;
    dma->to_fifo = to_fifo;
    dma->memory = memory;
    dma->remaining = nr_bytes;
    dma->moved = 0;
    dma->channel = channel;
    cdj_usbh_trace(s, "dma fifo%u channel %u %s memory %#010" HWADDR_PRIx
                   " %u bytes", fifo, channel, to_fifo ? "from" : "to",
                   memory, nr_bytes);
    cdj_usbh_dma_service(s, fifo);
    cdj_usbh_kick(s, KICK_NS);
    return true;
}

static void cdj_usbh_dma_service_all(CdjUsbhState *s)
{
    unsigned fifo;

    for (fifo = 1; fifo < NR_FIFOS; fifo++) {
        cdj_usbh_dma_service(s, fifo);
    }
}

/* ---- transactions ------------------------------------------------------ */

static unsigned cdj_usbh_rhst(CdjUsbhState *s);

/* The hub whose downstream port `dev` is plugged into; NULL on the root port. */
static USBDevice *cdj_usbh_upstream_hub(USBDevice *dev)
{
    Object *owner = dev->port ? dev->port->opaque : NULL;

    return owner && object_dynamic_cast(owner, "usb-hub") ? USB_DEVICE(owner)
                                                          : NULL;
}

/*
 * Whether the packets the module puts on the wire for DEVADDn reach `dev`.
 * QEMU finds a device by address through any hubs (only through enabled
 * ports, as a real hub forwards); what the module adds is in DEVADDn
 * (manual 21.3.39): USBSPD, the target's speed, with which it "generates
 * packets", and UPPHUB/HUBPORT, the hub and port the target is behind, with
 * which it "generates packets for split transactions".
 *  - USBSPD 00 ("DEVADDn is not used") or 01 (prohibited): nothing reaches.
 *  - The target's speed on the bus must be USBSPD's.  The module has no low
 *    speed at all (no USBSPD or RHST code for it), and on a full-speed root
 *    link everything runs at full speed.
 *  - A full-speed target on a high-speed root link is reached only by split
 *    transactions to the transaction translator of the nearest high-speed
 *    hub above it (USB 2.0 section 11.14), so UPPHUB and HUBPORT must be that
 *    hub's address and the port the target's branch hangs off.  A high-speed
 *    target, or anything on a full-speed root link, needs no split and the
 *    two fields are not looked at.
 * A transaction that does not reach its target gets no answer (a timeout).
 */
static bool cdj_usbh_reachable(CdjUsbhState *s, USBDevice *dev,
                               uint16_t devadd)
{
    unsigned usbspd = (devadd & DEVADD_USBSPD) >> 6;
    bool hs_link = cdj_usbh_rhst(s) == RHST_HIGH;
    int speed = dev->speed == USB_SPEED_HIGH && !hs_link ? USB_SPEED_FULL
                                                         : dev->speed;
    USBDevice *below = dev, *hub;

    if (usbspd != USBSPD_FULL && usbspd != USBSPD_HIGH) {
        return false;
    }
    if (speed != (usbspd == USBSPD_HIGH ? USB_SPEED_HIGH : USB_SPEED_FULL)) {
        return false;
    }
    if (speed == USB_SPEED_HIGH || !hs_link) {
        return true;
    }
    for (hub = cdj_usbh_upstream_hub(dev); hub;
         below = hub, hub = cdj_usbh_upstream_hub(hub)) {
        if (hub->speed == USB_SPEED_HIGH) {
            return (devadd & DEVADD_UPPHUB) >> 11 == hub->addr
                && (devadd & DEVADD_HUBPORT) >> 8 == below->port->index + 1;
        }
    }
    return false;       /* full speed on a high-speed link with no TT above */
}

static USBDevice *cdj_usbh_device(CdjUsbhState *s, const CdjUsbhPipe *p)
{
    unsigned devsel = pipe_devsel(s, p);
    uint16_t devadd;
    USBDevice *dev;

    if (!s->attached || !s->active || !s->active->dev
        || devsel >= NR_DEVADD) {
        return NULL;
    }
    dev = usb_find_device(s->active, devsel);
    devadd = rd(s, R_DEVADD0 + 2 * devsel);
    if (dev && !cdj_usbh_reachable(s, dev, devadd)) {
        cdj_usbh_trace(s, "pipe%u: address %u (speed %d, behind hub %d) not "
                       "reached with DEVADD%X %#06x", p->nr, devsel,
                       dev->speed, cdj_usbh_upstream_hub(dev)
                       ? cdj_usbh_upstream_hub(dev)->addr : 0, devsel, devadd);
        return NULL;
    }
    return dev;
}

static void cdj_usbh_packet_done(CdjUsbhState *s, CdjUsbhPipe *p);
static void cdj_usbh_packet_finish(CdjUsbhState *s, CdjUsbhPipe *p);

static void cdj_usbh_issue(CdjUsbhState *s, CdjUsbhPipe *p, int pid,
                           unsigned len)
{
    USBDevice *dev = cdj_usbh_device(s, p);
    USBEndpoint *ep;

    if (!dev) {
        cdj_usbh_trace(s, "pipe%u: no device at address %u", p->nr,
                       pipe_devsel(s, p));
        p->inflight = false;
        p->packet.pid = pid;        /* a SETUP that went nowhere is a SIGN */
        p->packet.status = USB_RET_NODEV;
        cdj_usbh_packet_done(s, p);
        return;
    }
    ep = usb_ep_get(dev, pid, pipe_epnum(p));
    usb_packet_setup(&p->packet, pid, ep, 0, ++s->packet_id, false, false);
    usb_packet_addbuf(&p->packet, p->pkt_buf, len);
    p->inflight = true;
    if (pid == USB_TOKEN_IN && p->halt_csw) {
        /* Past the cleared halt: the CSW the device sent at the STALL. */
        p->halt_csw = false;
        s->fault.csw_after_halt++;
        memcpy(p->pkt_buf, p->halt_buf, sizeof(p->halt_buf));
        p->packet.status = USB_RET_SUCCESS;
        p->packet.actual_length = sizeof(p->halt_buf);
        p->held_ns = 0;
        cdj_usbh_packet_finish(s, p);
        return;
    }
    if (pid == USB_TOKEN_IN && pipe_is_bulk(p)
        && cdj_usbh_fault(s, FAULT_NAK)) {
        p->packet.status = USB_RET_NAK;
        cdj_usbh_packet_done(s, p);
        return;
    }
    if (s->trace) {
        cdj_usbh_trace(s, "pipe%u: %s addr %u ep %u len %u", p->nr,
                       pid == USB_TOKEN_SETUP ? "SETUP"
                       : pid == USB_TOKEN_IN ? "IN" : "OUT",
                       pipe_devsel(s, p), pipe_epnum(p), len);
    }
    /*
     * Firmware may write BVAL again after the DMA-filled bulk OUT packet
     * has completed.  The microframe hold handles BVAL during DMA; when
     * BVAL arrives after an exact-size packet, it must not put a second,
     * empty packet into an already completed usb-storage BOT data stage.
     * Control-pipe zero-length packets are real status stages, and
     * interrupt/isochronous pipes are left alone: only bulk is covered.
     */
    if (pid == USB_TOKEN_OUT && len == 0 && pipe_is_bulk(p)) {
        cdj_usbh_trace(s, "pipe%u: empty bulk OUT acknowledged, not sent",
                       p->nr);
        p->packet.status = USB_RET_SUCCESS;
        p->packet.actual_length = 0;
        cdj_usbh_packet_done(s, p);
        return;
    }
    usb_handle_packet(dev, &p->packet);
    if (p->packet.status == USB_RET_ASYNC) {
        /*
         * CDJ_USB_SYNC=1: wait for the image file here, as the SD card's
         * model does.  Otherwise the data lands at whatever guest time the
         * host's disk is done, and two runs of one input part there.  Only
         * for the image: a passed-through device is served elsewhere.
         */
        while (s->sync && p->packet.status == USB_RET_ASYNC
               && object_dynamic_cast(OBJECT(dev), "usb-storage-dev")) {
            aio_poll(qemu_get_aio_context(), true);
        }
        return;
    }
    cdj_usbh_packet_done(s, p);
}

static void cdj_usbh_setup(CdjUsbhState *s)
{
    CdjUsbhPipe *p = &s->pipe[0];
    uint16_t req = rd(s, R_USBREQ), val = rd(s, R_USBVAL);
    uint16_t indx = rd(s, R_USBINDX), leng = rd(s, R_USBLENG);

    s->setup_pending = false;
    if (p->inflight) {
        return;
    }
    /*
     * The eight bytes are the four request registers in little-endian
     * order; the driver fills them straight from its request block
     * (0x0400b99e), so USBREQ's low byte is bmRequestType.
     */
    p->pkt_buf[0] = req;
    p->pkt_buf[1] = req >> 8;
    p->pkt_buf[2] = val;
    p->pkt_buf[3] = val >> 8;
    p->pkt_buf[4] = indx;
    p->pkt_buf[5] = indx >> 8;
    p->pkt_buf[6] = leng;
    p->pkt_buf[7] = leng >> 8;
    p->in_total = 0;
    p->stopped = false;
    pipe_rx_clear(p);
    cdj_usbh_issue(s, p, USB_TOKEN_SETUP, 8);
}

/* Failure of a data transaction; the driver's NRDY handler is 0x0400c25e. */
static void cdj_usbh_fail(CdjUsbhState *s, CdjUsbhPipe *p, int status)
{
    switch (status) {
    case USB_RET_NAK:
        /* Retried silently every frame, as the hardware does. */
        cdj_usbh_kick(s, NAK_RETRY_NS);
        return;
    case USB_RET_STALL:
        cdj_usbh_trace(s, "pipe%u: STALL", p->nr);
        pipe_set_pid(p, PID_STALL);
        cdj_usbh_pipe_status(s, R_NRDYSTS, p->nr);
        return;
    default:
        /*
         * No response or a bad packet: three in a row set NRDY and put the
         * pipe to NAK (manual 21.4.2 (2)(a)).
         */
        if (++p->retries < 3) {
            cdj_usbh_kick(s, NAK_RETRY_NS);
            return;
        }
        cdj_usbh_trace(s, "pipe%u: error %d, giving up", p->nr, status);
        pipe_set_pid(p, PID_NAK);
        cdj_usbh_pipe_status(s, R_NRDYSTS, p->nr);
        return;
    }
}

/* The CSW of the bulk-only transport: status, not data read off the medium. */
static bool packet_is_csw(const CdjUsbhPipe *p, unsigned actual)
{
    return actual == 13 && !memcmp(p->pkt_buf, "USBS", 4);
}

static void cdj_usbh_packet_finish(CdjUsbhState *s, CdjUsbhPipe *p);

static const char *scsi_op_name(uint8_t op)
{
    switch (op) {
    case 0x00: return "TEST-UNIT-READY";
    case 0x03: return "REQUEST-SENSE";
    case 0x12: return "INQUIRY";
    case 0x1a: return "MODE-SENSE(6)";
    case 0x1e: return "PREVENT-ALLOW";
    case 0x23: return "READ-FORMAT-CAP";
    case 0x25: return "READ-CAPACITY(10)";
    case 0x28: return "READ(10)";
    case 0x2a: return "WRITE(10)";
    case 0x35: return "SYNC-CACHE(10)";
    default:   return NULL;
    }
}

/* A CBW goes on the wire: the transfer the log follows starts. */
static void cdj_usbh_xfer_open(CdjUsbhState *s, const uint8_t *cbw)
{
    if (s->xfer.open) {
        fprintf(stderr, "cdj2000-usb: xfer t=%.6f op %02x: no CSW\n",
                s->xfer.start / 1e9, s->xfer.op);
    }
    s->xfer.open = true;
    s->xfer.who = s->armed;
    s->xfer.op = cbw[15];
    s->xfer.len = ldl_le_p(cbw + 8);
    s->xfer.lba = ldl_be_p(cbw + 17);
    s->xfer.blocks = lduw_be_p(cbw + 22);
    s->xfer.start = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    s->xfer.held = 0;
}

/* Its CSW reached the buffer: one line, and the task's totals. */
static void cdj_usbh_xfer_close(CdjUsbhState *s, const uint8_t *csw)
{
    const CdjCaller *w = &s->xfer.who;
    int64_t end = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t moved = s->xfer.len - MIN(ldl_le_p(csw + 8), s->xfer.len);
    const char *name = scsi_op_name(s->xfer.op);
    char op[64], calls[ARRAY_SIZE(w->calls) * 9 + 3] = "";
    unsigned i;

    if (!s->xfer.open) {
        return;
    }
    s->xfer.open = false;
    if (s->xfer.op == 0x28 || s->xfer.op == 0x2a) {
        snprintf(op, sizeof(op), "%s lba %#x x%u", name, s->xfer.lba,
                 s->xfer.blocks);
    } else if (name) {
        snprintf(op, sizeof(op), "%s", name);
    } else {
        snprintf(op, sizeof(op), "op %02x", s->xfer.op);
    }
    for (i = 0; i < w->ncalls; i++) {
        snprintf(calls + strlen(calls), sizeof(calls) - strlen(calls),
                 "%s%08x", i == 0 ? "" : i == 3 && w->skipped ? ",.." : ",",
                 w->calls[i]);
    }
    fprintf(stderr, "cdj2000-usb: xfer t=%.6f..%.6f %7.3f ms rate %7.3f ms "
            "%s %u B status %u task %s sp %08x pc %08x pr %08x calls %s\n",
            s->xfer.start / 1e9, end / 1e9, (end - s->xfer.start) / 1e6,
            s->xfer.held / 1e6, op, moved, csw[12], w->task, w->sp, w->pc,
            w->pr, calls[0] ? calls : "-");
    for (i = 0; i < ARRAY_SIZE(s->xfer_task) && s->xfer_task[i].task[0] &&
                strcmp(s->xfer_task[i].task, w->task); i++) {
    }
    if (i == ARRAY_SIZE(s->xfer_task)) {
        i--;                            /* more tasks than rows: pooled */
        pstrcpy(s->xfer_task[i].task, sizeof(s->xfer_task[i].task), "(others)");
    } else if (!s->xfer_task[i].task[0]) {
        pstrcpy(s->xfer_task[i].task, sizeof(s->xfer_task[i].task), w->task);
    }
    s->xfer_task[i].commands++;
    s->xfer_task[i].bytes += moved;
    s->xfer_task[i].busy += end - s->xfer.start;
    s->xfer_task[i].held += s->xfer.held;
}

static void cdj_usbh_xfer_report(Notifier *n, void *data)
{
    CdjUsbhState *s = container_of(n, CdjUsbhState, xfer_exit);
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(s->xfer_task) && s->xfer_task[i].task[0]; i++) {
        fprintf(stderr, "cdj2000-usb: xfer task %-24s %6" PRIu64 " commands "
                "%10" PRIu64 " B busy %8.3f s rate %8.3f s\n",
                s->xfer_task[i].task, s->xfer_task[i].commands,
                s->xfer_task[i].bytes, s->xfer_task[i].busy / 1e9,
                s->xfer_task[i].held / 1e9);
    }
}

/*
 * A transaction is over on the device's side.  With CDJ_USB_READ_BPS a bulk
 * IN packet's data reaches the pipe's buffer only size / rate of guest time
 * later; the CSW is moved at the same rate, as it is on the wire.  Stress
 * mode holds the first data packet of a READ(10) for the latency and stall
 * drawn at its CBW as well.  Without either this is cdj_usbh_packet_finish()
 * at once, exactly as before.
 */
static void cdj_usbh_packet_done(CdjUsbhState *s, CdjUsbhPipe *p)
{
    USBPacket *pkt = &p->packet;

    if (s->fault.every[FAULT_HALT] && pkt->pid == USB_TOKEN_IN
        && pipe_is_bulk(p) && pkt->status == USB_RET_SUCCESS
        && packet_is_csw(p, pkt->actual_length)
        && cdj_usbh_fault(s, FAULT_HALT)) {
        memcpy(p->halt_buf, p->pkt_buf, sizeof(p->halt_buf));
        p->halt_csw = true;
        pkt->status = USB_RET_STALL;
        fprintf(stderr, "cdj2000-usb: stress: CSW tag %08x on pipe%u answered "
                "STALL t=%.6f\n", ldl_le_p(p->halt_buf + 4), p->nr,
                qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9);
    }
    if ((s->rate.bps || s->rate.stress) && pkt->pid == USB_TOKEN_IN
        && !pipe_is_dcp(p) && pkt->status == USB_RET_SUCCESS
        && pkt->actual_length) {
        int64_t hold = cdj_media_rate_ns(&s->rate, pkt->actual_length)
                       + (s->rate.stress ? cdj_media_stress_ns(&s->rate) : 0);

        if (hold > 0) {
            p->held = true;
            p->held_ns = hold;
            p->held_until = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + hold;
            cdj_usbh_kick(s, hold);
            return;
        }
    }
    p->held_ns = 0;
    cdj_usbh_packet_finish(s, p);
}

/* Held packets whose time has come; the rest re-arm the timer. */
static void cdj_usbh_release_held(CdjUsbhState *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    unsigned nr;

    for (nr = 0; nr < NR_PIPES; nr++) {
        CdjUsbhPipe *p = &s->pipe[nr];

        if (!p->held) {
            continue;
        }
        if (now < p->held_until) {
            cdj_usbh_kick(s, p->held_until - now);
            continue;
        }
        p->held = false;
        cdj_usbh_packet_finish(s, p);
    }
}

/* A held packet that will never be delivered: the device or the module went. */
static void pipe_drop_held(CdjUsbhPipe *p)
{
    if (p->held) {
        p->held = false;
        p->inflight = false;
    }
}

static void cdj_usbh_packet_finish(CdjUsbhState *s, CdjUsbhPipe *p)
{
    USBPacket *pkt = &p->packet;
    int pid = pkt->pid;
    unsigned actual = pkt->actual_length;

    p->inflight = false;
    if (pid == USB_TOKEN_SETUP) {
        p->ctr &= ~DCPCTR_SUREQ;
        cdj_usbh_trace(s, "pipe0: SETUP -> %d", pkt->status);
        cdj_usbh_raise1(s, pkt->status == USB_RET_SUCCESS ? INTSTS1_SACK
                                                          : INTSTS1_SIGN);
        return;
    }
    if (pkt->status != USB_RET_SUCCESS) {
        cdj_usbh_fail(s, p, pkt->status);
        return;
    }
    p->retries = 0;
    if (pid == USB_TOKEN_IN) {
        unsigned maxp = pipe_maxp(s, p);

        if (s->fault.sense_patch && !pipe_is_dcp(p) && actual >= 14
            && !packet_is_csw(p, actual) && (p->pkt_buf[0] & 0x7e) == 0x70) {
            s->fault.sense_patch = false;
            s->fault.sense++;
            p->pkt_buf[2] = (p->pkt_buf[2] & 0xf0) | 0x03;  /* MEDIUM ERROR */
            p->pkt_buf[12] = 0x11;      /* UNRECOVERED READ ERROR */
            p->pkt_buf[13] = 0x00;
        }

        if (!pipe_is_dcp(p) && actual && !packet_is_csw(p, actual)) {
            cdj_media_rate_data(&s->rate, actual, p->held_ns);
        }
        if (!pipe_is_dcp(p)) {
            s->xfer.held += p->held_ns;
            if (s->xfer_log && packet_is_csw(p, actual)) {
                cdj_usbh_xfer_close(s, p->pkt_buf);
            }
        }
        if (s->trace_scsi && packet_is_csw(p, actual)) {
            cdj_usbh_trace(s, "pipe%u: CSW tag %08x residue %u status %u",
                           p->nr, ldl_le_p(p->pkt_buf + 4),
                           ldl_le_p(p->pkt_buf + 8), p->pkt_buf[12]);
        }
        if (s->trace) {
            char hex[3 * 32 + 1];
            unsigned i, n = MIN(actual, 32);

            for (i = 0; i < n; i++) {
                snprintf(hex + 3 * i, 4, "%02x ", p->pkt_buf[i]);
            }
            hex[3 * n] = 0;
            cdj_usbh_trace(s, "pipe%u: IN -> %u bytes: %s%s", p->nr, actual,
                           hex, actual > n ? "..." : "");
        }
        g_byte_array_append(p->rx, p->pkt_buf, actual);
        if (actual == 0) {
            p->rx_zlp = true;
        }
        p->trn_count++;
        p->in_total += actual;
        /*
         * A short packet ends the transfer: with SHTNAK the pipe goes to
         * NAK by itself (the driver sets it on every receiving bulk pipe,
         * 0x0400c32c), and the DCP stops when the request's wLength is in.
         */
        if (actual < maxp) {
            p->stopped = true;
            if (!pipe_is_dcp(p) && (p->cfg & PIPECFG_SHTNAK)) {
                pipe_set_pid(p, PID_NAK);
            }
        }
        /*
         * The transaction counter: on the counted packet the pipe goes to
         * NAK by itself while SHTNAK is set (manual 21.3.37), which is what
         * lets the driver clear and reload the counter for the CSW read
         * (0x0400d1aa) before it writes BUF again.  Without the NAK the
         * next IN went out on TRCLR and the CSW arrived before the driver
         * was waiting for it (update-15).
         */
        if (!pipe_is_dcp(p) && (p->tre & TRE_TRENB)
            && p->trn_count >= p->trn) {
            p->stopped = true;
            if (p->cfg & PIPECFG_SHTNAK) {
                pipe_set_pid(p, PID_NAK);
            }
        }
        if (pipe_is_dcp(p) && p->in_total >= rd(s, R_USBLENG)) {
            p->stopped = true;
        }
        cdj_usbh_pipe_status(s, R_BRDYSTS, p->nr);
        cdj_usbh_dma_service_all(s);
    } else {
        if (s->trace) {
            cdj_usbh_trace(s, "pipe%u: OUT %u bytes done", p->nr, actual);
        }
        p->tx_pos += actual;
        if (p->tx_pos >= p->tx->len) {
            pipe_tx_clear(p);
            /*
             * BEMP: the buffer emptied on completion (manual 21.4.2 (3));
             * the driver's write paths wait for it (0x0400cd98 via the BEMP
             * handler 0x0400c1b4).  BRDY too for every pipe but the DCP,
             * because the buffer is writable again (21.4.2 (1)(a)(i)).
             */
            cdj_usbh_pipe_status(s, R_BEMPSTS, p->nr);
            if (!pipe_is_dcp(p)) {
                cdj_usbh_pipe_status(s, R_BRDYSTS, p->nr);
            }
            cdj_usbh_dma_service_all(s);
        }
    }
    cdj_usbh_kick(s, KICK_NS);
}

/* A CBW on its way to the device: CDJ_USB_SHORT and CDJ_USB_READ_ERROR. */
static void cdj_usbh_fault_cbw(CdjUsbhState *s, uint8_t *cbw)
{
    uint8_t *cb = cbw + 15;
    uint32_t lba = ldl_be_p(cb + 2);
    unsigned blocks = lduw_be_p(cb + 7), nr;
    double t = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9;

    for (nr = 0; nr < NR_PIPES; nr++) {
        if (s->pipe[nr].halt_csw) {
            /* The driver went on without the CSW; the device did too. */
            s->pipe[nr].halt_csw = false;
            s->fault.halt_dropped++;
        }
    }
    s->fault.sense_patch = s->fault.sense_due && cb[0] == 0x03;
    s->fault.sense_due = false;
    if (cb[0] != 0x28) {
        return;
    }
    if (cdj_usbh_fault(s, FAULT_READ_ERROR)) {
        stl_be_p(cb + 2, 0xffffff00);
        s->fault.sense_due = true;
        fprintf(stderr, "cdj2000-usb: stress: READ(10) block %#x x%u fails, "
                "sense 03/11/00 t=%.6f\n", lba, blocks, t);
    } else if (blocks >= 2 && cdj_usbh_fault(s, FAULT_SHORT)) {
        stw_be_p(cb + 7, blocks - 1);
        fprintf(stderr, "cdj2000-usb: stress: READ(10) block %#x x%u one "
                "block short t=%.6f\n", lba, blocks, t);
    }
}

static bool cdj_usbh_running(CdjUsbhState *s)
{
    uint16_t syscfg = rd(s, R_SYSCFG);

    return s->attached && (syscfg & SYSCFG_USBE) && (syscfg & SYSCFG_DCFM)
        && (syscfg & SYSCFG_SCKE) && !(rd(s, R_DVSTCTR) & DVSTCTR_USBRST);
}

static void cdj_usbh_run_pipe(CdjUsbhState *s, CdjUsbhPipe *p)
{
    if (p->inflight || (p->ctr & PIPECTR_PID) != PID_BUF) {
        return;
    }
    if (pipe_transmits(s, p)) {
        unsigned len;
        int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

        if (!p->tx_valid
            && !(p->tx_dma && p->tx->len - p->tx_pos >= pipe_maxp(s, p))) {
            return;
        }
        if (now < p->tx_hold_until) {
            if (s->trace) {
                cdj_usbh_trace(s, "pipe%u: %u bytes held %" PRId64 " ns for the schedule",
                               p->nr, p->tx->len - p->tx_pos, p->tx_hold_until - now);
            }
            cdj_usbh_kick(s, p->tx_hold_until - now);
            return;
        }
        len = MIN(p->tx->len - p->tx_pos, pipe_maxp(s, p));
        len = MIN(len, PKT_BUF_SIZE);
        memcpy(p->pkt_buf, p->tx->data + p->tx_pos, len);
        if (s->xfer_log && len == 31 && !memcmp(p->pkt_buf, "USBC", 4)) {
            cdj_usbh_xfer_open(s, p->pkt_buf);
        }
        if ((s->rate.log || s->rate.stress) && len == 31
            && !memcmp(p->pkt_buf, "USBC", 4)
            && p->pkt_buf[15] == 0x28) {
            const uint8_t *cb = p->pkt_buf + 15;

            cdj_media_rate_command(&s->rate, "READ(10)", ldl_be_p(cb + 2),
                                   lduw_be_p(cb + 7));
        }
        if (s->fault.on && len == 31 && !memcmp(p->pkt_buf, "USBC", 4)) {
            cdj_usbh_fault_cbw(s, p->pkt_buf);
        }
        if (s->trace_scsi && len == 31 && !memcmp(p->pkt_buf, "USBC", 4)) {
            const uint8_t *cb = p->pkt_buf + 15;

            /* READ/WRITE(10): LBA and blocks; anything else by opcode. */
            cdj_usbh_trace(s, "pipe%u: CBW tag %08x %u bytes %s op %02x lba %u "
                           "blocks %u", p->nr, ldl_le_p(p->pkt_buf + 4),
                           ldl_le_p(p->pkt_buf + 8),
                           p->pkt_buf[12] & 0x80 ? "in" : "out", cb[0],
                           ldl_be_p(cb + 2), lduw_be_p(cb + 7));
            if (s->trace_on_write && cb[0] == 0x2a && !s->trace_left) {
                s->trace = true;
                s->trace_left = 1500;
                s->trace_on_write = false;      /* the first WRITE only */
            }
        }
        if (s->trace && len) {
            char hex[3 * 32 + 1];
            unsigned i, n = MIN(len, 32);

            for (i = 0; i < n; i++) {
                snprintf(hex + 3 * i, 4, "%02x ", p->pkt_buf[i]);
            }
            hex[3 * n] = 0;
            cdj_usbh_trace(s, "pipe%u: OUT %u bytes: %s%s", p->nr, len, hex,
                           len > n ? "..." : "");
        }
        cdj_usbh_issue(s, p, USB_TOKEN_OUT, len);
    } else {
        if (p->stopped || pipe_rx_avail(p) || p->rx_zlp) {
            return;
        }
        cdj_usbh_issue(s, p, USB_TOKEN_IN, MIN(pipe_maxp(s, p), PKT_BUF_SIZE));
    }
}

static void cdj_usbh_timer(void *opaque)
{
    CdjUsbhState *s = opaque;
    unsigned nr;

    if (!cdj_usbh_running(s)) {
        return;
    }
    cdj_usbh_release_held(s);
    if (s->setup_pending) {
        cdj_usbh_setup(s);
    }
    cdj_usbh_dma_service_all(s);
    for (nr = 0; nr < NR_PIPES; nr++) {
        cdj_usbh_run_pipe(s, &s->pipe[nr]);
    }
}

/* ---- the port ---------------------------------------------------------- */

static void cdj_usbh_attach(USBPort *port)
{
    CdjUsbhState *s = port->opaque;

    s->attached = true;
    s->active = port;
    s->reset_done = false;
    cdj_usbh_trace(s, "device attached on port %d (speed %d)", port->index,
                   port->dev->speed);
    if (rd(s, R_SYSCFG) & SYSCFG_DRPD) {
        cdj_usbh_raise1(s, INTSTS1_ATTCH | INTSTS1_BCHG);
    }
}

static void cdj_usbh_child_detach(USBPort *port, USBDevice *dev)
{
    CdjUsbhState *s = port->opaque;
    unsigned nr;

    for (nr = 0; nr < NR_PIPES; nr++) {
        CdjUsbhPipe *p = &s->pipe[nr];

        if (p->inflight && usb_packet_is_inflight(&p->packet)
            && p->packet.ep->dev == dev) {
            usb_cancel_packet(&p->packet);
            p->inflight = false;
        }
        if (p->held && p->packet.ep && p->packet.ep->dev == dev) {
            pipe_drop_held(p);
        }
        p->halt_csw = false;
    }
}

static void cdj_usbh_detach(USBPort *port)
{
    CdjUsbhState *s = port->opaque;

    cdj_usbh_child_detach(port, port->dev);
    s->attached = false;
    s->active = NULL;
    s->reset_done = false;
    wr(s, R_DVSTCTR, rd(s, R_DVSTCTR) & ~DVSTCTR_UACT);
    cdj_usbh_trace(s, "device detached");
    cdj_usbh_raise1(s, INTSTS1_DTCH | INTSTS1_BCHG);
}

static void cdj_usbh_wakeup(USBPort *port)
{
    CdjUsbhState *s = port->opaque;

    /*
     * In host mode RWUPE controls whether a downstream device's resume
     * signal is observed.  The SH7764 reports an accepted bus-state change
     * through BCHG; the firmware then finishes the resume sequence by
     * clearing/rewriting DVSTCTR.  QEMU calls this hook only after the USB
     * device has requested remote wakeup, so no synthetic packet is needed.
     */
    if (!s->attached || !(rd(s, R_DVSTCTR) & DVSTCTR_RWUPE)) {
        cdj_usbh_trace(s, "remote wakeup ignored (attached=%d RWUPE=%d)",
                       s->attached, !!(rd(s, R_DVSTCTR) & DVSTCTR_RWUPE));
        return;
    }

    cdj_usbh_trace(s, "remote wakeup accepted");
    cdj_usbh_raise1(s, INTSTS1_BCHG);
    cdj_usbh_kick(s, KICK_NS);
}

static void cdj_usbh_async_complete(USBPort *port, USBPacket *packet)
{
    CdjUsbhState *s = port->opaque;
    CdjUsbhPipe *p = container_of(packet, CdjUsbhPipe, packet);

    cdj_usbh_packet_done(s, p);
}

static USBPortOps cdj_usbh_port_ops = {
    .attach = cdj_usbh_attach,
    .detach = cdj_usbh_detach,
    .child_detach = cdj_usbh_child_detach,
    .wakeup = cdj_usbh_wakeup,
    .complete = cdj_usbh_async_complete,
};

static USBBusOps cdj_usbh_bus_ops = {
};

/* ---- registers --------------------------------------------------------- */

static unsigned cdj_usbh_rhst(CdjUsbhState *s)
{
    if (rd(s, R_DVSTCTR) & DVSTCTR_USBRST) {
        return RHST_RESETTING;
    }
    if (!s->attached || !s->reset_done || !s->active || !s->active->dev) {
        return 0;
    }
    switch (s->active->dev->speed) {
    case USB_SPEED_LOW:
        return RHST_LOW;
    case USB_SPEED_HIGH:
        return (rd(s, R_SYSCFG) & SYSCFG_HSE) ? RHST_HIGH : RHST_FULL;
    default:
        return RHST_FULL;
    }
}

static uint16_t cdj_usbh_pipectr_read(CdjUsbhState *s, CdjUsbhPipe *p)
{
    uint16_t value = p->ctr & (PIPECTR_PID | PIPECTR_SQMON | PIPECTR_INBUFM);

    if (pipe_is_dcp(p)) {
        value = p->ctr & (PIPECTR_PID | PIPECTR_SQMON | DCPCTR_SUREQ);
    }
    if (pipe_transmits(s, p) ? !p->tx_valid : (pipe_rx_avail(p) || p->rx_zlp)) {
        value |= PIPECTR_BSTS;
    }
    if (p->inflight) {
        value |= PIPECTR_PBUSY;
    }
    return value;
}

static void cdj_usbh_pipectr_write(CdjUsbhState *s, CdjUsbhPipe *p,
                                   uint16_t value)
{
    unsigned old_pid = p->ctr & PIPECTR_PID;
    unsigned new_pid = value & PIPECTR_PID;

    if (pipe_is_dcp(p)) {
        if (value & DCPCTR_SUREQ) {
            p->ctr |= DCPCTR_SUREQ;
            s->setup_pending = true;
        }
        if (value & DCPCTR_SUREQCLR) {
            p->ctr &= ~DCPCTR_SUREQ;
            s->setup_pending = false;
        }
    } else if (value & PIPECTR_ACLRM) {
        pipe_rx_clear(p);
        pipe_tx_clear(p);
    }
    /*
     * Writing BUF re-arms the pipe even if it already read BUF: after the
     * transaction counter has run out the driver clears the counter, loads
     * it again and writes BUF again (0x0400d1aa, the CSW after a DMA read)
     * without ever having written NAK in between.
     */
    if (new_pid == PID_BUF) {
        p->stopped = false;
        p->retries = 0;
    }
    (void)old_pid;
    p->ctr = (p->ctr & ~(PIPECTR_PID | PIPECTR_SQMON))
        | new_pid | (value & PIPECTR_SQMON);
    cdj_usbh_kick(s, KICK_NS);
}

static uint64_t cdj_usbh_fifo_read(CdjUsbhState *s, unsigned fifo,
                                   unsigned size)
{
    CdjUsbhPipe *p = fifo_pipe(s, fifo);
    uint64_t value = 0;
    unsigned i;

    if (!p || fifo_writes(s, fifo, p)) {
        return 0;
    }
    for (i = 0; i < size && pipe_rx_avail(p); i++) {
        value |= (uint64_t)p->rx->data[p->rx_pos++] << (8 * i);
    }
    if (pipe_rx_avail(p) == 0) {
        g_byte_array_set_size(p->rx, 0);
        p->rx_pos = 0;
        cdj_usbh_kick(s, KICK_NS);
    }
    return value;
}

static void cdj_usbh_fifo_write(CdjUsbhState *s, unsigned fifo,
                                uint64_t value, unsigned size)
{
    CdjUsbhPipe *p = fifo_pipe(s, fifo);
    uint8_t bytes[8];
    unsigned i;

    if (!p || !fifo_writes(s, fifo, p)) {
        return;
    }
    for (i = 0; i < size; i++) {
        bytes[i] = value >> (8 * i);
    }
    g_byte_array_append(p->tx, bytes, size);
    if (p->tx_dma) {
        cdj_usbh_kick(s, KICK_NS);      /* the tail may have filled a packet */
    }
    /* The write that completes a CBW's signature: whose command it is. */
    if (s->xfer_log && p->tx->len >= 4 && p->tx->len - size < 4
        && !memcmp(p->tx->data, "USBC", 4)) {
        cdj_main_caller(&s->armed);
    }
}

static uint16_t cdj_usbh_fifoctr_read(CdjUsbhState *s, unsigned fifo)
{
    CdjUsbhPipe *p = fifo_pipe(s, fifo);
    uint16_t value = FIFOCTR_FRDY;

    if (p && !fifo_writes(s, fifo, p)) {
        value |= MIN(pipe_rx_avail(p), FIFOCTR_DTLN);
    }
    return value;
}

static void cdj_usbh_fifoctr_write(CdjUsbhState *s, unsigned fifo,
                                   uint16_t value)
{
    CdjUsbhPipe *p = fifo_pipe(s, fifo);

    if (!p) {
        return;
    }
    if (fifo_writes(s, fifo, p)) {
        if (value & FIFOCTR_BCLR) {
            pipe_tx_clear(p);
        }
        if (value & FIFOCTR_BVAL) {
            /* Including a zero-length buffer: that is the status stage. */
            p->tx_valid = true;
            cdj_usbh_kick(s, KICK_NS);
        }
    } else if (value & FIFOCTR_BCLR) {
        pipe_rx_clear(p);
        cdj_usbh_kick(s, KICK_NS);
    }
}

static CdjUsbhPipe *cdj_usbh_window_pipe(CdjUsbhState *s)
{
    unsigned nr = rd(s, R_PIPESEL) & FIFOSEL_CURPIPE;

    return nr >= 1 && nr < NR_PIPES ? &s->pipe[nr] : NULL;
}

static uint64_t cdj_usbh_read(void *opaque, hwaddr offset, unsigned size)
{
    CdjUsbhState *s = opaque;
    uint64_t value = 0;
    CdjUsbhPipe *p;

    if (offset >= R_CFIFO && offset < R_CFIFO + 4) {
        return cdj_usbh_fifo_read(s, 0, size);
    }
    if (offset >= R_D0FIFO && offset < R_D0FIFO + 4) {
        return cdj_usbh_fifo_read(s, 1, size);
    }
    if (offset >= R_D1FIFO && offset < R_D1FIFO + 4) {
        return cdj_usbh_fifo_read(s, 2, size);
    }
    if (offset >= CDJ_USBH_D0FIFO_BURST && offset < CDJ_USBH_D0FIFO_BURST + 4) {
        return cdj_usbh_fifo_read(s, 1, size);
    }
    if (offset >= CDJ_USBH_D1FIFO_BURST && offset < CDJ_USBH_D1FIFO_BURST + 4) {
        return cdj_usbh_fifo_read(s, 2, size);
    }

    switch (offset & ~1) {
    case R_SYSSTS:
        /* Bit 10 reads 1; LNST is J (D+ high) with a device pulled down. */
        value = 0x0400;
        if (s->attached && (rd(s, R_SYSCFG) & SYSCFG_DRPD)) {
            value |= s->active && s->active->dev
                && s->active->dev->speed == USB_SPEED_LOW ? 2 : 1;
        }
        break;
    case R_DVSTCTR:
        value = (rd(s, R_DVSTCTR) & ~DVSTCTR_RHST) | cdj_usbh_rhst(s);
        break;
    case R_CFIFOCTR:
        value = cdj_usbh_fifoctr_read(s, 0);
        break;
    case R_D0FIFOCTR:
        value = cdj_usbh_fifoctr_read(s, 1);
        break;
    case R_D1FIFOCTR:
        value = cdj_usbh_fifoctr_read(s, 2);
        break;
    case R_INTSTS0:
        value = cdj_usbh_intsts0(s);
        break;
    case R_FRMNUM:
        value = (qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1000000) & 0x7ff;
        break;
    case R_UFRMNUM:
        value = (qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 125000) & 7;
        break;
    case R_USBADDR:
        value = 0;
        break;
    case R_DCPCTR:
        value = cdj_usbh_pipectr_read(s, &s->pipe[0]);
        break;
    case R_PIPECFG:
        p = cdj_usbh_window_pipe(s);
        value = p ? p->cfg : 0;
        break;
    case R_PIPEBUF:
        p = cdj_usbh_window_pipe(s);
        value = p ? p->buf : 0;
        break;
    case R_PIPEMAXP:
        p = cdj_usbh_window_pipe(s);
        value = p ? p->maxp : 0;
        break;
    case R_PIPEPERI:
        p = cdj_usbh_window_pipe(s);
        value = p ? p->peri : 0;
        break;
    default:
        if (offset >= R_PIPE1CTR && offset < R_PIPE1CTR + 2 * (NR_PIPES - 1)) {
            value = cdj_usbh_pipectr_read(s, &s->pipe[1 + (offset - R_PIPE1CTR) / 2]);
        } else if (offset >= R_PIPE1TRE && offset < R_PIPE1TRE + 4 * 5) {
            p = &s->pipe[1 + (offset - R_PIPE1TRE) / 4];
            value = (offset & 2) ? p->trn : p->tre;
        } else {
            value = rd(s, offset & ~1);
        }
        break;
    }
    if (size == 1 && (offset & 1)) {
        value >>= 8;
    }
    value &= size == 1 ? 0xff : 0xffff;
    if (s->trace && (offset & ~1) != R_INTSTS0 && (offset & ~1) != R_INTSTS1
        && (offset & ~1) != R_BRDYSTS && (offset & ~1) != R_NRDYSTS
        && (offset & ~1) != R_BEMPSTS && (offset & ~1) != R_SYSSTS
        && (offset & ~1) != R_DVSTCTR) {
        cdj_usbh_trace(s, "read  %#05" HWADDR_PRIx " (%u) = %#06" PRIx64,
                       offset, size, value);
    }
    return value;
}

static void cdj_usbh_write(void *opaque, hwaddr offset, uint64_t value,
                           unsigned size)
{
    CdjUsbhState *s = opaque;
    uint16_t old, v = value;
    CdjUsbhPipe *p;

    if (offset >= R_CFIFO && offset < R_CFIFO + 4) {
        cdj_usbh_fifo_write(s, 0, value, size);
        return;
    }
    if (offset >= R_D0FIFO && offset < R_D0FIFO + 4) {
        cdj_usbh_fifo_write(s, 1, value, size);
        return;
    }
    if (offset >= R_D1FIFO && offset < R_D1FIFO + 4) {
        cdj_usbh_fifo_write(s, 2, value, size);
        return;
    }
    if (offset >= CDJ_USBH_D0FIFO_BURST && offset < CDJ_USBH_D0FIFO_BURST + 4) {
        cdj_usbh_fifo_write(s, 1, value, size);
        return;
    }
    if (offset >= CDJ_USBH_D1FIFO_BURST && offset < CDJ_USBH_D1FIFO_BURST + 4) {
        cdj_usbh_fifo_write(s, 2, value, size);
        return;
    }
    if (size == 1) {
        old = rd(s, offset & ~1);
        v = (offset & 1) ? (old & 0x00ff) | (v << 8) : (old & 0xff00) | (v & 0xff);
    }
    offset &= ~1;
    if (s->trace) {
        cdj_usbh_trace(s, "write %#05" HWADDR_PRIx " (%u) = %#06x", offset, size, v);
    }

    switch (offset) {
    case R_SYSCFG:
        old = rd(s, R_SYSCFG);
        wr(s, R_SYSCFG, v);
        /*
         * Pulling the lines down with a device on them is how the module
         * first sees it: ATTCH and BCHG (manual 21.3.17).  The driver's
         * ISR (0x0400bc44) reports BCHG and DTCH to its task, which then
         * reads LNST.
         */
        if ((v & SYSCFG_DRPD) && !(old & SYSCFG_DRPD) && s->attached) {
            cdj_usbh_raise1(s, INTSTS1_ATTCH | INTSTS1_BCHG);
        }
        cdj_usbh_kick(s, KICK_NS);
        break;
    case R_DVSTCTR:
        old = rd(s, R_DVSTCTR);
        wr(s, R_DVSTCTR, v & (DVSTCTR_UACT | DVSTCTR_RESUME | DVSTCTR_USBRST
                              | DVSTCTR_RWUPE | DVSTCTR_WKUP));
        if ((v & DVSTCTR_USBRST) && !(old & DVSTCTR_USBRST)) {
            cdj_usbh_trace(s, "bus reset");
            if (s->attached && s->active && s->active->dev) {
                usb_device_reset(s->active->dev);
            }
        }
        if (!(v & DVSTCTR_USBRST) && (old & DVSTCTR_USBRST)) {
            s->reset_done = true;
            cdj_usbh_trace(s, "bus reset over, RHST %u", cdj_usbh_rhst(s));
        }
        cdj_usbh_kick(s, KICK_NS);
        break;
    case R_CFIFOSEL:
    case R_D0FIFOSEL:
    case R_D1FIFOSEL:
        wr(s, offset, v);
        cdj_usbh_kick(s, KICK_NS);
        break;
    case R_CFIFOCTR:
        cdj_usbh_fifoctr_write(s, 0, v);
        break;
    case R_D0FIFOCTR:
        cdj_usbh_fifoctr_write(s, 1, v);
        break;
    case R_D1FIFOCTR:
        cdj_usbh_fifoctr_write(s, 2, v);
        break;
    case R_INTENB0:
    case R_INTENB1:
    case R_BRDYENB:
    case R_NRDYENB:
    case R_BEMPENB:
        wr(s, offset, v);
        cdj_usbh_update_irq(s);
        break;
    case R_INTSTS0:
        /* Writing 0 clears; the summary bits are computed and unaffected. */
        wr(s, R_INTSTS0, rd(s, R_INTSTS0) & v & INTSTS0_STICKY);
        cdj_usbh_update_irq(s);
        break;
    case R_INTSTS1:
        wr(s, R_INTSTS1, rd(s, R_INTSTS1) & v & INTSTS1_ALL);
        cdj_usbh_update_irq(s);
        break;
    case R_BRDYSTS:
    case R_NRDYSTS:
    case R_BEMPSTS:
        wr(s, offset, rd(s, offset) & v);
        cdj_usbh_update_irq(s);
        break;
    case R_DCPCTR:
        cdj_usbh_pipectr_write(s, &s->pipe[0], v);
        break;
    case R_PIPECFG:
        p = cdj_usbh_window_pipe(s);
        if (p) {
            p->cfg = v;
        }
        break;
    case R_PIPEBUF:
        p = cdj_usbh_window_pipe(s);
        if (p) {
            p->buf = v;
        }
        break;
    case R_PIPEMAXP:
        p = cdj_usbh_window_pipe(s);
        if (p) {
            p->maxp = v;
        }
        break;
    case R_PIPEPERI:
        p = cdj_usbh_window_pipe(s);
        if (p) {
            p->peri = v;
        }
        break;
    case R_SYSSTS:
        break;
    default:
        if (offset >= R_PIPE1CTR && offset < R_PIPE1CTR + 2 * (NR_PIPES - 1)) {
            cdj_usbh_pipectr_write(s, &s->pipe[1 + (offset - R_PIPE1CTR) / 2], v);
        } else if (offset >= R_PIPE1TRE && offset < R_PIPE1TRE + 4 * 5) {
            p = &s->pipe[1 + (offset - R_PIPE1TRE) / 4];
            if (offset & 2) {
                p->trn = v;
            } else {
                if (v & TRE_TRCLR) {
                    p->trn_count = 0;
                }
                p->tre = v & TRE_TRENB;
            }
        } else if (offset >= R_DEVADD0 && offset < R_DEVADD0 + 2 * NR_DEVADD) {
            wr(s, offset, v & DEVADD_WRITABLE);
        } else {
            wr(s, offset, v);
        }
        break;
    }
}

static const MemoryRegionOps cdj_usbh_ops = {
    .read = cdj_usbh_read,
    .write = cdj_usbh_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

/* ---- the device -------------------------------------------------------- */

static void cdj_usbh_reset(DeviceState *dev)
{
    CdjUsbhState *s = CDJ_USBH(dev);
    unsigned nr;

    memset(s->reg, 0, sizeof(s->reg));
    for (nr = 0; nr < NR_PIPES; nr++) {
        CdjUsbhPipe *p = &s->pipe[nr];

        p->cfg = p->buf = p->maxp = p->peri = 0;
        p->ctr = PIPECTR_SQMON;
        p->tre = p->trn = 0;
        p->trn_count = 0;
        p->stopped = false;
        p->in_total = 0;
        p->retries = 0;
        pipe_drop_held(p);
        p->halt_csw = false;
        pipe_rx_clear(p);
        pipe_tx_clear(p);
    }
    memset(s->dma, 0, sizeof(s->dma));
    s->fault.sense_due = s->fault.sense_patch = false;
    s->reset_done = false;
    s->setup_pending = false;
    s->irq_level = false;
    qemu_set_irq(s->irq, 0);
}

static void cdj_usbh_faults_report(Notifier *n, void *data)
{
    CdjUsbhFaults *f = container_of(n, CdjUsbhFaults, exit);

    fprintf(stderr, "cdj2000-usb: stress: injected %" PRIu64 " NAKs on bulk "
            "IN, %" PRIu64 " halts on a CSW (%" PRIu64 " CSWs read after the "
            "clear, %" PRIu64 " dropped), %" PRIu64 " short reads, %" PRIu64
            " read errors (%" PRIu64 " senses made 03/11/00)\n",
            f->count[FAULT_NAK], f->count[FAULT_HALT], f->csw_after_halt,
            f->halt_dropped, f->count[FAULT_SHORT], f->count[FAULT_READ_ERROR],
            f->sense);
}

/* The four knobs; a typo stops the board, as the other stress knobs do. */
static void cdj_usbh_faults_init(CdjUsbhState *s)
{
    unsigned f;

    for (f = 0; f < NR_FAULTS; f++) {
        const char *value = getenv(fault_knob[f]);

        if (value && *value && !cdj_stress_u64(value, &s->fault.every[f])) {
            error_report("cdj2000: %s: not EVERY (one in EVERY, 0 off): %s",
                         fault_knob[f], value);
            exit(1);
        }
        if (s->fault.every[f]) {
            cdj_stress_rng_init(&s->fault.rng[f], cdj_stress_seed,
                                fault_knob[f]);
            s->fault.on = true;
        }
    }
    if (!s->fault.on) {
        return;
    }
    fprintf(stderr, "cdj2000-usb: stress: faults, one in EVERY (0 off): "
            "CDJ_USB_NAK=%" PRIu64 " CDJ_USB_HALT=%" PRIu64 " CDJ_USB_SHORT=%"
            PRIu64 " CDJ_USB_READ_ERROR=%" PRIu64 " (seed %" PRIu64 ")\n",
            s->fault.every[FAULT_NAK], s->fault.every[FAULT_HALT],
            s->fault.every[FAULT_SHORT], s->fault.every[FAULT_READ_ERROR],
            cdj_stress_seed);
    s->fault.exit.notify = cdj_usbh_faults_report;
    cdj_add_exit_report(&s->fault.exit);
}

static void cdj_usbh_realize(DeviceState *dev, Error **errp)
{
    CdjUsbhState *s = CDJ_USBH(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);
    unsigned nr;

    /* CDJ_USBH_TRACE=scsi: only the mass-storage commands and their
       statuses, failures and DMA -- the full trace prints every register
       read, hundreds of megabytes over a stick's library. */
    s->sync = getenv("CDJ_USB_SYNC") && atoi(getenv("CDJ_USB_SYNC"));
    s->trace_scsi = !g_strcmp0(getenv("CDJ_USBH_TRACE"), "scsi")
        || !g_strcmp0(getenv("CDJ_USBH_TRACE"), "scsi+write");
    s->trace_on_write = !g_strcmp0(getenv("CDJ_USBH_TRACE"), "scsi+write");
    s->trace = getenv("CDJ_USBH_TRACE") != NULL && !s->trace_scsi;
    for (nr = 0; nr < NR_PIPES; nr++) {
        CdjUsbhPipe *p = &s->pipe[nr];

        p->nr = nr;
        p->rx = g_byte_array_new();
        p->tx = g_byte_array_new();
        usb_packet_init(&p->packet);
    }
    usb_bus_new(&s->bus, sizeof(s->bus), &cdj_usbh_bus_ops, dev);
    for (nr = 0; nr < ARRAY_SIZE(s->ports); nr++) {
        usb_register_port(&s->bus, &s->ports[nr], s, nr, &cdj_usbh_port_ops,
                          USB_SPEED_MASK_LOW | USB_SPEED_MASK_FULL
                          | USB_SPEED_MASK_HIGH);
        usb_port_location(&s->ports[nr], NULL, nr + 1);
    }
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cdj_usbh_timer, s);
    cdj_media_rate_init(&s->rate, "usb", "CDJ_USB_READ_BPS");
    cdj_usbh_faults_init(s);
    s->xfer_log = getenv("CDJ_USB_XFER_LOG") && atoi(getenv("CDJ_USB_XFER_LOG"));
    if (s->xfer_log) {
        s->xfer_exit.notify = cdj_usbh_xfer_report;
        qemu_add_exit_notifier(&s->xfer_exit);
    }
    memory_region_init_io(&s->iomem, OBJECT(dev), &cdj_usbh_ops, s,
                          "cdj2000.usbh", CDJ_USBH_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
}

static void cdj_usbh_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = cdj_usbh_realize;
    dc->desc = "SH7764 USB 2.0 host/function module (host)";
    set_bit(DEVICE_CATEGORY_USB, dc->categories);
    device_class_set_legacy_reset(dc, cdj_usbh_reset);
}

static const TypeInfo cdj_usbh_info = {
    .name = TYPE_CDJ_USBH,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(CdjUsbhState),
    .class_init = cdj_usbh_class_init,
};

static void cdj_usbh_register_types(void)
{
    type_register_static(&cdj_usbh_info);
}

type_init(cdj_usbh_register_types)

/*
 * `usb detach` / `usb attach` on the input channel (cdj2000_input.c): the
 * stick's cable, pulled and put back.  QEMU keeps the device; the port sees
 * DTCH/BCHG and later ATTCH/BCHG, as for a stick taken out and plugged in.
 */
static bool cdj_usbh_medium(void *opaque, int present, bool *now_in,
                            char *note, size_t note_len)
{
    CdjUsbhState *s = opaque;
    USBPort *port = NULL;
    unsigned nr;

    for (nr = 0; nr < ARRAY_SIZE(s->ports); nr++) {
        if (s->ports[nr].dev) {
            port = &s->ports[nr];
            break;
        }
    }
    if (!port) {
        snprintf(note, note_len, "no USB device on the ports (--usb-stick)");
        return false;
    }
    if (present == 0 && port->dev->state != USB_STATE_NOTATTACHED) {
        usb_detach(port);
    } else if (present == 1 && port->dev->state == USB_STATE_NOTATTACHED
               && port->dev->attached) {
        usb_attach(port);
    }
    *now_in = port->dev->state != USB_STATE_NOTATTACHED;
    snprintf(note, note_len, "port=%u", nr);
    return true;
}

void cdj_usbh_init(MemoryRegion *system, qemu_irq irq,
                   CdjUsbhDmaDone dma_done, void *dma_opaque)
{
    DeviceState *dev = qdev_new(TYPE_CDJ_USBH);
    CdjUsbhState *s = CDJ_USBH(dev);

    s->irq = irq;
    s->dma_done = dma_done;
    s->dma_opaque = dma_opaque;
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    cdj_usbh_singleton = s;
    cdj_input_register_medium("usb", cdj_usbh_medium, s);

    /* Both the P4 window the firmware uses and the area-7 physical one. */
    memory_region_add_subregion_overlap(system, CDJ_USBH_BASE, &s->iomem, 1);
    memory_region_init_alias(&s->iomem_p4, OBJECT(dev), "cdj2000.usbh-p4",
                             &s->iomem, 0, CDJ_USBH_SIZE);
    memory_region_add_subregion_overlap(system, P4ADDR(CDJ_USBH_BASE),
                                        &s->iomem_p4, 1);
}
