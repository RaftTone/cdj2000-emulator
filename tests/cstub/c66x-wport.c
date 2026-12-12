/* SPDX-License-Identifier: GPL-2.0-or-later
 * Write-port conflicts (c66x_check_write_ports), the KEY SHIFT case of NEW
 * FIRMWARE 1.2-test19: a 4-cycle intsp on .L1 and a "zero .L1" (sub .L1)
 * three packets later land through the .L1 port in one cycle, which the
 * core let pass; through .S1 they do not meet; two units writing one
 * register in one cycle are a conflict too.
 */
#include <stdio.h>
#include <string.h>
#include "c66x.h"

#define BASE 0x10000000u
static uint8_t ram[4096];

static uint32_t bus_read(void *o, uint32_t a, unsigned s) { (void)o; (void)a; (void)s; return 0; }
static void bus_write(void *o, uint32_t a, uint32_t v, unsigned s) { (void)o; (void)a; (void)v; (void)s; }

static int failed;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL: " __VA_ARGS__); printf("\n"); failed = 1; } } while (0)

/* intsp .L1 a1,a3 at packet 0, word w at packet `at`, NOPs around; A1 = 5. */
static uint64_t run(uint32_t w, unsigned at, uint32_t *a3)
{
    const uint32_t intsp = 0x01840958;
    memset(ram, 0, sizeof ram);
    memcpy(ram, &intsp, 4);
    memcpy(ram + 4 * at, &w, 4);
    c66x_bus bus = { NULL, bus_read, bus_write };
    c66x_core *c = c66x_new(&bus);
    c66x_set_isa(c, C66X_ISA_C67XP);
    c66x_map_ram(c, BASE, sizeof ram, ram);
    c66x_check_write_ports(c, 1);
    c66x_reset(c, BASE);
    c66x_set_reg(c, 1, 5);
    uint64_t done = 0;
    c66x_step(c, 10, &done);
    uint64_t n = c66x_write_port_conflicts(c);
    *a3 = c66x_get_reg(c, 3);
    c66x_check_write_ports(c, 0);
    c66x_free(c);
    return n;
}

int main(void)
{
    const uint32_t sub_l1_a26 = 0x0D0000F8, sub_s1_a26 = 0x0D000028, sub_s1_a3 = 0x01800028;
    uint32_t a3;
    uint64_t n;

    n = run(0, 3, &a3);
    CHECK(n == 0 && a3 == 0x40A00000, "intsp alone: %llu conflicts, A3 0x%08x", (unsigned long long)n, a3);
    n = run(sub_l1_a26, 3, &a3);
    CHECK(n == 1, "sub .L1 landing with intsp: %llu conflicts, want 1", (unsigned long long)n);
    n = run(sub_l1_a26, 2, &a3);
    CHECK(n == 0, "sub .L1 a cycle earlier: %llu conflicts, want 0", (unsigned long long)n);
    n = run(sub_s1_a26, 3, &a3);
    CHECK(n == 0, "sub .S1 (the fix): %llu conflicts, want 0", (unsigned long long)n);
    n = run(sub_s1_a3, 3, &a3);
    CHECK(n == 1, "sub .S1 into intsp's A3: %llu conflicts, want 1", (unsigned long long)n);
    if (!failed)
        printf("ok\n");
    return failed;
}
