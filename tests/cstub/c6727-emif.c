/* SPDX-License-Identifier: GPL-2.0-or-later
 * cdj_c6727_emif.h with the registers the 4.33 program writes, against
 * SPRU711C's sequence and SPRU795D's measured reads.
 */
#include <stdio.h>
#include "cdj_c6727_emif.h"

static int failed;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL: " __VA_ARGS__); printf("\n"); failed = 1; } } while (0)

int main(void)
{
    CdjEmif e = { EMIF_SDCR_CDJ, EMIF_SDTIMR_CDJ, { 0 } };
    unsigned n;

    /* A cache line: RP 2 + RCD 2 + CL 3 + 16 beats, then the row is open. */
    n = cdj_emif_clocks(&e, 0x80001000, 32, false);
    CHECK(n == 23, "row miss %u", n);
    n = cdj_emif_clocks(&e, 0x80001020, 32, false);
    CHECK(n == 19, "row hit %u", n);
    /* Another bank leaves it open; 4 KB on is the same bank's next row. */
    cdj_emif_clocks(&e, 0x80001400, 32, false);
    n = cdj_emif_clocks(&e, 0x80001040, 32, false);
    CHECK(n == 19, "row hit after another bank %u", n);
    n = cdj_emif_clocks(&e, 0x80002000, 4, true);
    CHECK(n == 6, "write, row miss %u", n);
    /* SPRU795D Tables 4-16 and 4-20: a 32-byte burst read takes 102 dMAX
     * clocks against 72 from internal memory, 60 CPU cycles more. */
    CHECK(19 * EMIF_CPU_CYCLES <= 60 && 60 <= 23 * EMIF_CPU_CYCLES, "TI's 60 cycles");
    /* The bus is held for less than the transfer takes. */
    n = cdj_dmax_quantum_hold(&e, true, false) * EMIF_CPU_CYCLES;
    CHECK(n == 117 && n < cdj_dmax_quantum_cycles(true, false, false), "hold %u", n);
    if (!failed)
        printf("ok\n");
    return failed;
}
