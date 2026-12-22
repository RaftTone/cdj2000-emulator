/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * What an access to the C6727's SDRAM costs, from the timing the DSP program
 * itself writes into the EMIF (TI SPRU711C). Pure, so
 * tests/cstub/c6727-emif.c checks it on the host.
 */
#ifndef CDJ_C6727_EMIF_H
#define CDJ_C6727_EMIF_H
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define EMIF_SDCR       0xF0000008u
#define EMIF_SDTIMR     0xF0000020u

/* What the 4.33 program writes (0x10002B20): a 16-bit bus, CL 3, four banks
 * of 512 columns, RP, RCD 2 clocks. Until it does, and after a snapshot. */
#define EMIF_SDCR_CDJ   0x00004721u
#define EMIF_SDTIMR_CDJ 0x29114510u

/* CPU cycles per EMIF clock: the program sets PLLM 16 (0x10002580) and leaves
 * the SYSCLK1 and SYSCLK3 dividers at their reset /1 and /3. */
#define EMIF_CPU_CYCLES 3

typedef struct CdjEmif {
    uint32_t sdcr, sdtimr;
    uint32_t row[8];            /* open row + 1 per bank, 0 closed */
} CdjEmif;

static inline unsigned cdj_emif_row_open(const CdjEmif *e)
{
    /* T_RP and T_RCD, each one less than the clocks (SPRU711C 4.8). */
    return (e->sdtimr >> 24 & 7) + 1 + (e->sdtimr >> 20 & 7) + 1;
}

/*
 * EMIF clocks for @bytes in one row at @addr: ACTV and T_RCD after a
 * precharge unless the bank has the row open (2.4.10: rows stay open), the
 * CAS latency of a read, then one beat per bus width (2.4.8).
 * shortcut: refresh, which closes the rows every 7.8 us for 6 clocks (0.9 %),
 * is left out; add it if a result hangs on 1 %.
 */
static inline unsigned cdj_emif_clocks(CdjEmif *e, uint32_t addr,
                                       unsigned bytes, bool write)
{
    unsigned width = e->sdcr >> 14 & 1 ? 1 : 2;         /* NM; log2 bytes */
    unsigned page = 8 + (e->sdcr & 7) + width;
    unsigned ibank = e->sdcr >> 4 & 3;
    unsigned bank = addr >> page & ((1u << ibank) - 1);
    uint32_t row = (addr >> (page + ibank)) + 1;
    unsigned n = ((bytes - 1) >> width) + 1;

    if (!write) {
        n += e->sdcr >> 9 & 7;
    }
    if (e->row[bank] != row) {
        n += cdj_emif_row_open(e);
        e->row[bank] = row;
    }
    return n;
}

/*
 * The dMAX's time for 64 bytes, its quantum here, in CPU cycles (two per dMAX
 * clock): SPRU795D measures 1024 32-bit elements, 64 quanta, at QTSL 16 with
 * a 16-bit EMIF at this board's clock ratio. @scattered: an index other than
 * 1, element by element.
 *   Table 4-1   internal to internal      7465 dMAX clocks
 *   Table 4-10  internal to SDRAM         7466, Table 4-14 scattered 14248
 *   Table 4-11  SDRAM to internal        10604, Table 4-15 scattered 13483
 */
static inline unsigned cdj_dmax_quantum_cycles(bool from_sdram, bool to_sdram,
                                               bool scattered)
{
    unsigned clocks = from_sdram ? (scattered ? 13483 : 10604)
                    : to_sdram ? (scattered ? 14248 : 7466) : 7465;

    return clocks * 2 / 64;
}

/* EMIF clocks of those 64 bytes that hold the SDRAM bus. A sequential quantum
 * is one row and its beats. Of scattered writes no document says; taken as
 * one write command and an idle clock per element (a guess). */
static inline unsigned cdj_dmax_quantum_hold(const CdjEmif *e, bool from_sdram,
                                             bool scattered)
{
    unsigned beats = e->sdcr >> 14 & 1 ? 32 : 16;

    return cdj_emif_row_open(e) + beats
         + (from_sdram ? e->sdcr >> 9 & 7 : scattered ? 16 : 0);
}

#endif
