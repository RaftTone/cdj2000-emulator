/* SPDX-License-Identifier: GPL-2.0-or-later
 * Memory wait states (c66x_set_mem_stall): a load from the stalled range
 * costs its cycles and nothing else (the same result, the same packets, just
 * later); a load elsewhere costs nothing; a store costs the write figure.
 */
#include <stdio.h>
#include <string.h>
#include "c66x.h"

#define BASE 0x10000000u
#define SDRAM 0x80000000u
static uint8_t ram[4096], sdram[256];

static uint32_t bus_read(void *o, uint32_t a, unsigned s) { (void)o; (void)a; (void)s; return 0; }
static void bus_write(void *o, uint32_t a, uint32_t v, unsigned s) { (void)o; (void)a; (void)v; (void)s; }

static int failed;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL: " __VA_ARGS__); printf("\n"); failed = 1; } } while (0)

/* word at BASE, then NOPs; A4 = addr; run 20 cycles. */
static void run(uint32_t word, uint32_t addr, unsigned rd, unsigned wr,
                c66x_stats *st, c66x_mem_stall_stats *ms, uint32_t *a5)
{
    memset(ram, 0, sizeof ram);
    memcpy(ram, &word, 4);
    memset(sdram, 0, sizeof sdram);
    sdram[0x10] = 0x78; sdram[0x11] = 0x56; sdram[0x12] = 0x34; sdram[0x13] = 0x12;
    c66x_bus bus = { NULL, bus_read, bus_write };
    c66x_core *c = c66x_new(&bus);
    c66x_set_isa(c, C66X_ISA_C67XP);
    c66x_map_ram(c, BASE, sizeof ram, ram);
    c66x_map_ram(c, SDRAM, sizeof sdram, sdram);
    c66x_set_mem_stall(c, SDRAM, SDRAM + sizeof sdram - 1, rd, wr);
    c66x_reset(c, BASE);
    c66x_set_reg(c, 4, addr);
    c66x_set_reg(c, 5, 0xAAAA5555);
    uint64_t done = 0;
    c66x_step(c, 20, &done);
    c66x_get_stats(c, st);
    c66x_get_mem_stall(c, ms);
    *a5 = c66x_get_reg(c, 5);
    c66x_free(c);
}

int main(void)
{
    const uint32_t ldw = 0x02900264, stw = 0x02900274;   /* ldw / stw .D1T1 a5, *a4 */
    c66x_stats st0, st1;
    c66x_mem_stall_stats ms0, ms1;
    uint32_t v0, v1;

    run(ldw, SDRAM + 0x10, 0, 0, &st0, &ms0, &v0);
    run(ldw, SDRAM + 0x10, 10, 3, &st1, &ms1, &v1);
    CHECK(v0 == 0x12345678 && v1 == v0, "loaded 0x%08x / 0x%08x", v0, v1);
    CHECK(ms0.reads == 0 && ms0.cycles == 0, "off: %llu reads", (unsigned long long)ms0.reads);
    CHECK(ms1.reads == 1 && ms1.writes == 0 && ms1.cycles == 10, "on: %llu reads %llu cycles",
          (unsigned long long)ms1.reads, (unsigned long long)ms1.cycles);
    CHECK(st1.packets + 10 == st0.packets, "packets %llu with the stall, %llu without",
          (unsigned long long)st1.packets, (unsigned long long)st0.packets);

    run(ldw, BASE + 0x100, 10, 3, &st1, &ms1, &v1);
    CHECK(ms1.reads == 0 && st1.packets == st0.packets, "internal RAM was charged");

    run(stw, SDRAM + 0x20, 10, 3, &st1, &ms1, &v1);
    CHECK(ms1.writes == 1 && ms1.cycles == 3 && sdram[0x20] == 0x55, "store: %llu writes %llu cycles, byte 0x%02x",
          (unsigned long long)ms1.writes, (unsigned long long)ms1.cycles, sdram[0x20]);
    if (!failed)
        printf("ok\n");
    return failed;
}
