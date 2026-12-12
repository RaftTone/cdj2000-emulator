/* SPDX-License-Identifier: GPL-2.0-or-later
 * The program-cache watch (c66x_watch_fetches): the first fetch of a line is
 * reported, a host store that changes a fetched or prefetched line is
 * reported once, a store of the same bytes or into a line never fetched is
 * not, and the line is reported again when the core fetches it anew.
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

static struct { int event; uint32_t addr, line, pc; int pre; } ev[16];
static unsigned nev;

static void on_fetch(c66x_core *c, void *o, int event, uint32_t addr, uint32_t line,
                     uint64_t cycle, uint32_t pc, int pre)
{
    (void)c; (void)o; (void)cycle;
    if (nev < 16)
        ev[nev++] = (typeof(ev[0])){ event, addr, line, pc, pre };
}

static void store(c66x_core *c, uint32_t addr, uint8_t v)
{
    ram[addr - BASE] = v;
    c66x_invalidate(c, addr, 1);
}

int main(void)
{
    c66x_bus bus = { NULL, bus_read, bus_write };
    c66x_core *c = c66x_new(&bus);
    uint64_t done = 0;

    memset(ram, 0, sizeof ram);             /* 0 = nop, one packet each */
    c66x_set_isa(c, C66X_ISA_C67XP);
    c66x_map_ram(c, BASE, sizeof ram, ram);
    c66x_watch_fetches(c, BASE, BASE + 0x7FF, 2, on_fetch, NULL);
    c66x_reset(c, BASE);
    c66x_step(c, 4, &done);
    CHECK(nev == 1 && ev[0].event == C66X_FETCH_FIRST && ev[0].line == BASE && ev[0].pc == BASE,
          "%u events, first %d line 0x%08x", nev, ev[0].event, ev[0].line);

    nev = 0;
    store(c, BASE + 0x64, 0);               /* line 3: never fetched */
    store(c, BASE + 0x04, 0);               /* line 0: the same byte */
    CHECK(nev == 0, "%u events for stores that change no fetched line", nev);

    store(c, BASE + 0x45, 0x12);            /* line 2: prefetched */
    store(c, BASE + 0x1d, 0x12);            /* line 0: fetched */
    store(c, BASE + 0x1e, 0x12);            /* line 0 again: already reported */
    CHECK(nev == 2 && ev[0].event == C66X_FETCH_STALE && ev[0].addr == BASE + 0x45
          && ev[0].line == BASE + 0x40 && ev[0].pre && ev[0].pc == BASE
          && ev[1].addr == BASE + 0x1d && ev[1].line == BASE && !ev[1].pre,
          "%u events: 0x%08x pre %d, 0x%08x pre %d", nev, ev[0].addr, ev[0].pre,
          ev[1].addr, ev[1].pre);

    nev = 0;
    memset(ram, 0, 0x20);
    c66x_invalidate(c, BASE, 0x20);
    c66x_reset(c, BASE);
    c66x_step(c, 2, &done);
    CHECK(nev == 1 && ev[0].event == C66X_FETCH_FIRST && ev[0].line == BASE,
          "refetch: %u events", nev);

    c66x_free(c);
    if (!failed)
        printf("ok\n");
    return failed;
}
