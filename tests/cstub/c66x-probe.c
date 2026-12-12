/* SPDX-License-Identifier: GPL-2.0-or-later
 * A probe (c66x_probe_pc) runs before the packet at its pc, sees the
 * registers as they were, and the packet still runs (a hook would replace
 * it); a probe at a pc the core never reaches never fires.
 */
#include <stdio.h>
#include <string.h>
#include "c66x.h"

#define BASE 0x10000000u
static uint8_t ram[4096];
static unsigned hits, misses;
static uint32_t seen;

static uint32_t bus_read(void *o, uint32_t a, unsigned s) { (void)o; (void)a; (void)s; return 0; }
static void bus_write(void *o, uint32_t a, uint32_t v, unsigned s) { (void)o; (void)a; (void)v; (void)s; }
static void on_hit(c66x_core *c, void *o) { (void)o; hits++; seen = c66x_get_reg(c, 6); }
static void on_miss(c66x_core *c, void *o) { (void)c; (void)o; misses++; }

int main(void)
{
    const uint32_t sub = 0x030000F8;        /* sub .L1 a0,a0,a6 */
    memset(ram, 0, sizeof ram);
    memcpy(ram + 0x20, &sub, 4);
    c66x_bus bus = { NULL, bus_read, bus_write };
    c66x_core *c = c66x_new(&bus);
    c66x_set_isa(c, C66X_ISA_C67XP);
    c66x_map_ram(c, BASE, sizeof ram, ram);
    c66x_probe_pc(c, BASE + 0x20, on_hit, NULL);
    c66x_probe_pc(c, BASE + 0x800, on_miss, NULL);
    c66x_reset(c, BASE + 0x20);
    c66x_set_reg(c, 6, 0x1234);
    uint64_t done = 0;
    c66x_step(c, 8, &done);
    int ok = hits == 1 && seen == 0x1234 && c66x_get_reg(c, 6) == 0 && !misses;
    printf(ok ? "ok\n" : "FAIL: %u hits, saw 0x%x, A6 0x%x, %u misses\n", hits, seen, c66x_get_reg(c, 6), misses);
    c66x_free(c);
    return !ok;
}
