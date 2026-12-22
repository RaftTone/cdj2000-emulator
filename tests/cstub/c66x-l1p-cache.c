/* SPDX-License-Identifier: GPL-2.0-or-later
 * The program cache (c66x_set_l1p): two pieces of code 32 KB apart evict each
 * other on every pass and two that are not stay cached; a fill costs its
 * cycles and nothing else; in stale mode a stored-over line runs its old
 * words until it is replaced or invalidated, without it the new ones at once.
 */
#include <stdio.h>
#include <string.h>
#include "c66x.h"

#define BASE 0x80000000u
static uint8_t ram[0x9000];
static unsigned fills_at_base;

static uint32_t bus_read(void *o, uint32_t a, unsigned s) { (void)o; (void)a; (void)s; return 0; }
static void bus_write(void *o, uint32_t a, uint32_t v, unsigned s) { (void)o; (void)a; (void)v; (void)s; }

static int failed;
#define CHECK(cond, ...) do { if (!(cond)) { printf("FAIL: " __VA_ARGS__); printf("\n"); failed = 1; } } while (0)

static unsigned fill(void *o, uint32_t line, uint32_t victim)
{
    (void)o; (void)victim;
    fills_at_base += line == BASE;
    return 10;
}

static void put(uint32_t off, uint32_t w) { memcpy(ram + off, &w, 4); }
static uint32_t mvk_a4(unsigned v) { return 4u << 23 | v << 7 | 0x28; }
static uint32_t branch(uint32_t from, uint32_t to)
{
    return ((to - (from & ~31u)) / 4 & 0x1FFFFF) << 7 | 0x12;     /* b .S2 */
}

/* mvk; b far; nops -- far: b back; nops */
static c66x_core *start(uint32_t far, int on, int stale)
{
    c66x_bus bus = { NULL, bus_read, bus_write };
    c66x_core *c = c66x_new(&bus);

    memset(ram, 0, sizeof ram);
    put(0, mvk_a4(1));
    put(4, branch(4, far));
    put(far, branch(far, 0));
    c66x_set_isa(c, C66X_ISA_C67XP);
    c66x_map_ram(c, BASE, sizeof ram, ram);
    c66x_set_l1p(c, 1, stale, on ? fill : NULL, NULL);
    c66x_reset(c, BASE);
    fills_at_base = 0;
    return c;
}

static void run(c66x_core *c, uint64_t n) { uint64_t done; c66x_step(c, n, &done); }

int main(void)
{
    c66x_l1p_stats l;
    c66x_stats st;
    c66x_core *c;

    c = start(0x8000, 0, 0);
    run(c, 1000);
    c66x_get_stats(c, &st);
    CHECK(st.packets == 1000, "off: %llu packets", (unsigned long long)st.packets);
    c66x_free(c);

    c = start(0x8000, 1, 0);                /* the same sets */
    run(c, 1000);
    c66x_get_l1p(c, &l);
    c66x_get_stats(c, &st);
    CHECK(l.fills > 40 && l.fills >= 2 * l.fetches - 2 && fills_at_base > 10,
          "same set: %llu fills over %llu fetch packets", (unsigned long long)l.fills,
          (unsigned long long)l.fetches);
    CHECK(l.cycles == 10 * l.fills && st.packets + l.cycles == st.cycles,
          "%llu packets, %llu fill cycles, %llu cycles", (unsigned long long)st.packets,
          (unsigned long long)l.cycles, (unsigned long long)st.cycles);
    c66x_free(c);

    c = start(0x8040, 1, 0);                /* sets 0, 1 and 2, 3 */
    run(c, 1000);
    c66x_get_l1p(c, &l);
    CHECK(l.fills == 4, "other sets: %llu fills", (unsigned long long)l.fills);
    put(0, mvk_a4(2));
    c66x_invalidate(c, BASE, 4);
    run(c, 100);
    CHECK(c66x_get_reg(c, 4) == 2, "not stale: A4 = %u", c66x_get_reg(c, 4));
    c66x_free(c);

    c = start(0x8040, 1, 1);
    run(c, 100);
    put(0, mvk_a4(2));
    c66x_invalidate(c, BASE, 4);
    run(c, 100);
    c66x_get_l1p(c, &l);
    CHECK(c66x_get_reg(c, 4) == 1 && l.stale, "stale: A4 = %u, %llu stale fetches",
          c66x_get_reg(c, 4), (unsigned long long)l.stale);
    c66x_l1p_invalidate(c, BASE, 4);
    run(c, 100);
    CHECK(c66x_get_reg(c, 4) == 2, "stale, invalidated: A4 = %u", c66x_get_reg(c, 4));
    c66x_free(c);

    c = start(0x8000, 1, 1);
    run(c, 200);
    put(0, mvk_a4(2));
    c66x_invalidate(c, BASE, 4);
    run(c, 200);
    CHECK(c66x_get_reg(c, 4) == 2, "stale, evicted: A4 = %u", c66x_get_reg(c, 4));
    c66x_free(c);

    if (!failed)
        printf("ok\n");
    return failed;
}
