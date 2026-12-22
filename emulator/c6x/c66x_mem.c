/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * C66x core: memory, the idle-loop checks, instruction fetch.
 */
#include "c66x_priv.h"

/* ------------------------------------------------------------------------ */
/* memory                                                                    */


/* Local change (cdj2000-emulator, 22.12.2026): c66x_set_l1p. File state, not
 * in the core: the JIT modules are built against its layout. */
int c66x_l1p_on;
uint32_t c66x_l1p_line;
static struct {
    unsigned ahead;
    int stale;
    c66x_l1p_fill_fn fill;
    void *opaque;
    uint32_t tag[C66X_L1P_LINES];       /* the line's address | 1 */
    uint8_t data[C66X_L1P_LINES][32];   /* as filled */
    c66x_l1p_stats st;
} l1p;

#define L1P_SET(a) ((a) >> 5 & (C66X_L1P_LINES - 1))

/* The words the core runs from line a, NULL: what memory holds. */
static const uint8_t *l1p_words(uint32_t a)
{
    return l1p.stale && l1p.tag[L1P_SET(a)] == (a | 1) ? l1p.data[L1P_SET(a)] : NULL;
}

void invalidate_code(c66x_core *c, uint32_t a, uint32_t n)
{
    /* Every mapping of the same host bytes: L2 is mapped at two addresses. */
    for (unsigned i = 0; i < c->nram; i++) {
        ramreg *r = &c->ram[i];
        if (!r->fpp)
            continue;
        for (unsigned j = 0; j < c->nram; j++) {
            ramreg *w = &c->ram[j];
            if (a - w->base >= w->size || w->host != r->host || w->size != r->size)
                continue;
            uint32_t lo = (a - w->base) >> 5;
            uint32_t hi = (uint32_t)(((uint64_t)(a - w->base) + n - 1) >> 5);
            for (uint32_t f = lo; f <= hi && ((uint64_t)f << 5) < r->size; f++) {
                fpblk **pg = r->fpp[f >> (FP_PAGE_SHIFT - 5)];
                if (!pg) {
                    f |= (1u << (FP_PAGE_SHIFT - 5)) - 1;
                    continue;
                }
                fpblk *b = pg[f & ((1u << (FP_PAGE_SHIFT - 5)) - 1)];
                if (b && b->valid && !l1p_words(r->base + (f << 5))) {
                    b->valid = 0;
                    for (int k = 0; k < 16; k++)
                        b->insn[k].pk_n = 0;
                    memset(c->pkc, 0, sizeof c->pkc);
                    c->nxpk = 0;
                    c->code_gen++;
                }
            }
        }
    }
}

/* Line of set s leaves the cache. What was decoded from it goes too if memory
 * has other words by now (a store to a resident line kept the decode). */
static void l1p_drop(c66x_core *c, unsigned s)
{
    uint32_t a = l1p.tag[s] & ~31u;
    const uint8_t *p = l1p.tag[s] && l1p.stale ? ram_ptr(c, a, 32) : NULL;

    l1p.tag[s] = 0;
    if (p && memcmp(p, l1p.data[s], 32))
        invalidate_code(c, a, 32);
}

void l1p_enter(c66x_core *c, uint32_t pc)
{
    uint32_t line = pc & ~31u;
    unsigned n = 0;

    c66x_l1p_line = line;
    l1p.st.fetches++;
    for (unsigned k = 0; k <= l1p.ahead; k++) {
        uint32_t a = line + 32 * k, victim;
        unsigned s = L1P_SET(a);
        const uint8_t *p;

        if (l1p.tag[s] == (a | 1)) {
            if (!k && l1p.stale && (p = ram_ptr(c, a, 32)) && memcmp(p, l1p.data[s], 32)
                && l1p.st.stale++ < 32)
                fprintf(stderr, "c6x: stale program-cache line 0x%08x runs, cycle %llu\n",
                        a, (unsigned long long)c->cycle);
            continue;
        }
        if (!ram_ptr(c, a, 32))
            continue;
        victim = l1p.tag[s] & ~31u;
        l1p_drop(c, s);
        memcpy(l1p.data[s], ram_ptr(c, a, 32), 32);
        l1p.tag[s] = a | 1;
        l1p.st.fills++;
        n += l1p.fill(l1p.opaque, a, victim);
    }
    /* A freeze, as for a cross-path stall: writes in flight land later too. */
    l1p.st.cycles += n;
    c->wq_base -= n;
    c->cycle += n;
}

void c66x_set_l1p(c66x_core *c, unsigned ahead, int stale,
                  c66x_l1p_fill_fn fill, void *opaque)
{
    (void)c;
    memset(&l1p, 0, sizeof l1p);
    l1p.ahead = ahead < 1 ? 1 : ahead > 4 ? 4 : ahead;
    l1p.stale = stale;
    l1p.fill = fill;
    l1p.opaque = opaque;
    c66x_l1p_line = 1;                  /* no line */
    c66x_l1p_on = fill != NULL;
}

void c66x_l1p_invalidate(c66x_core *c, uint32_t addr, uint32_t len)
{
    for (unsigned s = 0; s < C66X_L1P_LINES; s++) {
        uint32_t a = l1p.tag[s] & ~31u;
        if (l1p.tag[s] && (!len || (a + 32 > addr && a < (uint64_t)addr + len)))
            l1p_drop(c, s);
    }
    c66x_l1p_line = 1;
}

void c66x_get_l1p(const c66x_core *c, c66x_l1p_stats *out)
{
    (void)c;
    *out = l1p.st;
}

static void idle_dma_store(c66x_core *c, uint32_t addr, uint32_t len);
static void idle_rs_follow(c66x_core *c, uint32_t a, uint32_t n);

/* Local change (cdj2000-emulator, 12.12.2026): c66x_watch_fetches. File
 * state, not in the core: the JIT modules are built against its layout. */
static struct {
    c66x_core *core;
    uint32_t lo, nlines;
    unsigned prefetch;
    c66x_fetch_fn fn;
    void *opaque;
    struct fw_line {
        uint64_t cycle;
        uint32_t pc;
        uint8_t state;          /* 0 not fetched, 1 fetched, 2 prefetched */
        uint8_t bytes[32];      /* as fetched */
    } *line;
} fw;

void c66x_watch_fetches(c66x_core *c, uint32_t lo, uint32_t hi,
                        unsigned prefetch, c66x_fetch_fn fn, void *opaque)
{
    free(fw.line);
    memset(&fw, 0, sizeof fw);
    if (!fn || hi < lo)
        return;
    lo &= ~31u;
    fw.nlines = (hi - lo) / 32 + 1;
    fw.line = calloc(fw.nlines, sizeof fw.line[0]);
    fw.core = c;
    fw.lo = lo;
    fw.prefetch = prefetch;
    fw.fn = fn;
    fw.opaque = opaque;
}

struct c66x_mstall c66x_mstall;

void c66x_set_mem_stall(c66x_core *c, uint32_t lo, uint32_t hi,
                        unsigned rd, unsigned wr)
{
    (void)c;
    memset(&c66x_mstall, 0, sizeof c66x_mstall);
    if ((rd || wr) && hi >= lo) {
        c66x_mstall.lo = lo;
        c66x_mstall.span = hi - lo + 1 ? hi - lo + 1 : UINT32_MAX;
        c66x_mstall.rd = rd;
        c66x_mstall.wr = wr;
    }
}

void c66x_set_mem_wait(c66x_core *c, uint32_t lo, uint32_t hi,
                       c66x_mem_wait_fn fn, void *opaque)
{
    c66x_set_mem_stall(c, lo, hi, fn != NULL, 0);
    c66x_mstall.wait = fn;
    c66x_mstall.opaque = opaque;
}

void c66x_add_stall(c66x_core *c, uint64_t n)
{
    (void)c;
    c66x_mstall.pending += n;
}

void c66x_get_mem_stall(const c66x_core *c, c66x_mem_stall_stats *out)
{
    (void)c;
    out->reads = c66x_mstall.reads;
    out->writes = c66x_mstall.writes;
    out->cycles = c66x_mstall.cycles;
}

struct c66x_wport c66x_wport;
static struct {
    uint32_t tag[WQ_SLOTS];             /* the landing cycle a slot holds */
    const c66x_insn *port[WQ_SLOTS][8]; /* by unit: L1 L2 S1 S2 D1 D2 M1 M2 */
    const c66x_insn *reg[WQ_SLOTS][64];
    uint64_t conflicts;
    unsigned logged;
    uint32_t seen[32][2];
} wp;

void c66x_check_write_ports(c66x_core *c, int on)
{
    (void)c;
    memset(&wp, 0, sizeof wp);
    wp.tag[0] = 1;                      /* no slot matches cycle 0 by chance */
    c66x_wport.on = on;
    c66x_wport.in = NULL;
}

uint64_t c66x_write_port_conflicts(const c66x_core *c)
{
    (void)c;
    return wp.conflicts;
}

static const char *const unit_names[8] = { "L1", "L2", "S1", "S2", "D1", "D2", "M1", "M2" };

static void wport_conflict(c66x_core *c, const c66x_insn *a, const c66x_insn *b,
                           const char *what, unsigned delay)
{
    wp.conflicts++;
    for (unsigned i = 0; i < wp.logged; i++)
        if (wp.seen[i][0] == a->addr && wp.seen[i][1] == b->addr)
            return;
    if (wp.logged == 32)
        return;
    wp.seen[wp.logged][0] = a->addr;
    wp.seen[wp.logged][1] = b->addr;
    wp.logged++;
    fprintf(stderr, "c6x: write conflict, %s: the instructions at 0x%08x and 0x%08x land in the same "
            "cycle (%u after the packet at 0x%08x)\n", what, a->addr, b->addr, delay + 1, c->exec_pc);
}

/* A write of the instruction now executing lands delay cycles after E1. */
void wport_note(c66x_core *c, unsigned delay, uint8_t kind, uint8_t idx, uint8_t load)
{
    const c66x_insn *in = c66x_wport.in;
    if (!in || kind != WK_REG || idx >= 64)
        return;
    uint32_t tag = (uint32_t)(c->cycle + c->wq_base + delay);
    unsigned s = tag & (WQ_SLOTS - 1);
    if (wp.tag[s] != tag) {
        wp.tag[s] = tag;
        memset(wp.port[s], 0, sizeof wp.port[s]);
        memset(wp.reg[s], 0, sizeof wp.reg[s]);
    }
    const c66x_insn *other = wp.reg[s][idx];
    if (other && other != in) {
        char what[32];
        snprintf(what, sizeof what, "two writes to %c%u", idx < 32 ? 'A' : 'B', idx & 31);
        wport_conflict(c, other, in, what, delay);
    }
    wp.reg[s][idx] = in;
    if (load || in->unit < 0 || in->unit > 7)
        return;
    other = wp.port[s][in->unit];
    if (other && other != in) {
        char what[32];
        snprintf(what, sizeof what, "one .%s write port", unit_names[in->unit]);
        wport_conflict(c, other, in, what, delay);
    }
    wp.port[s][in->unit] = in;
}

unsigned c66x_nprobes;
static struct {
    uint32_t pc;
    void (*fn)(c66x_core *c, void *opaque);
    void *opaque;
} probes[8];

void c66x_probe_pc(c66x_core *c, uint32_t pc,
                   void (*fn)(c66x_core *c, void *opaque), void *opaque)
{
    (void)c;
    if (c66x_nprobes < 8)
        probes[c66x_nprobes++] = (typeof(probes[0])){ pc, fn, opaque };
}

/* c NULL: only say whether a probe sits at pc. */
int probe_run(c66x_core *c, uint32_t pc)
{
    int hit = 0;
    for (unsigned i = 0; i < c66x_nprobes; i++)
        if (probes[i].pc == pc) {
            hit = 1;
            if (c)
                probes[i].fn(c, probes[i].opaque);
        }
    return hit;
}

static void fw_take(c66x_core *c, uint32_t i, uint32_t pc, uint8_t state)
{
    struct fw_line *l = &fw.line[i];
    uint8_t *p = ram_ptr(c, fw.lo + i * 32, 32);

    l->cycle = c->cycle;
    l->pc = pc;
    l->state = state;
    if (p)
        memcpy(l->bytes, p, 32);
}

static void fw_fetch(c66x_core *c, uint32_t a)
{
    uint32_t i = (a - fw.lo) >> 5;

    if (fw.line[i].state != 1) {
        fw_take(c, i, a, 1);
        fw.fn(c, fw.opaque, C66X_FETCH_FIRST, a, fw.lo + i * 32, c->cycle, a, 0);
    }
    for (uint32_t k = 1; k <= fw.prefetch && i + k < fw.nlines; k++)
        if (!fw.line[i + k].state)
            fw_take(c, i + k, a, 2);
}

static void fw_store(c66x_core *c, uint32_t addr, uint32_t len)
{
    uint64_t base = fw.lo, top = base + fw.nlines * 32ull, a1 = (uint64_t)addr + len;

    if (a1 <= base || addr >= top)
        return;
    uint32_t i = addr > base ? (uint32_t)(addr - base) >> 5 : 0;
    uint32_t j = (uint32_t)((a1 < top ? a1 : top) - 1 - base) >> 5;
    for (; i <= j; i++) {
        struct fw_line *l = &fw.line[i];
        uint8_t *p = ram_ptr(c, fw.lo + i * 32, 32);
        if (!l->state || !p || !memcmp(p, l->bytes, 32))
            continue;
        uint32_t at = addr > fw.lo + i * 32 ? addr : fw.lo + i * 32;
        fw.fn(c, fw.opaque, C66X_FETCH_STALE, at, fw.lo + i * 32, l->cycle, l->pc, l->state == 2);
        l->state = 0;
    }
}

void c66x_invalidate(c66x_core *c, uint32_t addr, uint32_t len)
{
    if (c->rec && len) {
        uint8_t *p = ram_ptr(c, addr, len);
        if (p) {
            rec_head(c, REC_STORE);
            fwrite(&addr, 4, 1, c->rec);
            fwrite(&len, 4, 1, c->rec);
            fwrite(p, 1, len, c->rec);
        }
    }
    if (len && fw.core == c)
        fw_store(c, addr, len);
    if (len)
        invalidate_code(c, addr, len);
    if (len && (c->idle_armed || c->idle_isr_disarmed)) {
        idle_dma_store(c, addr, len);
        idle_rs_follow(c, addr, len);
    }
}



static inline unsigned idle_rs_slot(uint32_t key)
{
    return (key * 2654435761u) >> (32 - 11) & (IDLE_RS_SLOTS - 1);
}

static uint32_t ram_word(c66x_core *c, uint32_t w)
{
    const uint8_t *p = ram_ptr(c, w, 4);
    return p ? p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24) : 0;
}

/* A RAM word joins the read set: keep the value the loop read and mark its
 * page, so a handler store there reaches idle_page_stored. */
static void idle_rs_keep(c66x_core *c, unsigned h, uint32_t w)
{
    if (!ram_ptr(c, w, 4)) {
        c->idle_rs_pgover = 1;
        return;
    }
    ramreg *r = &c->ram[c->last_ram];
    uint32_t page = (w - r->base) >> FP_PAGE_SHIFT, bit = ((w - r->base) >> 2) & (IDLE_RS_BLOOM - 1);
    c->idle_rs_val[h] = ram_word(c, w);
    c->idle_rs_ram[h] = 1;
    c->idle_rs_bloom[bit / 32] |= 1u << (bit % 32);
    if (r->codepage[page] & CP_IDLE)
        return;
    if (c->idle_rs_npg == IDLE_RS_PAGES) {
        c->idle_rs_pgover = 1;
        return;
    }
    c->idle_rs_pg[c->idle_rs_npg].cp = r->codepage;
    c->idle_rs_pg[c->idle_rs_npg++].page = page;
    r->codepage[page] |= CP_IDLE;
}

static void idle_rs_add_word(c66x_core *c, uint32_t w, int ram)
{
    uint32_t key = w | 1;
    if (c->idle_rs_full)
        return;
    for (unsigned h = idle_rs_slot(key);; h = (h + 1) & (IDLE_RS_SLOTS - 1)) {
        if (c->idle_rs[h] == key)
            return;
        if (!c->idle_rs[h]) {
            if (c->idle_rs_n >= IDLE_RS_SLOTS * 3 / 4) {
                c->idle_rs_full = 1;
                return;
            }
            c->idle_rs[h] = key;
            c->idle_rs_n++;
            c->idle_rs_ram[h] = 0;
            if (ram && c->idle_isr_fast)
                idle_rs_keep(c, h, w);
            return;
        }
    }
}

static int idle_rs_find(const c66x_core *c, uint32_t w)
{
    uint32_t key = w | 1;
    for (unsigned h = idle_rs_slot(key);; h = (h + 1) & (IDLE_RS_SLOTS - 1)) {
        if (c->idle_rs[h] == key)
            return (int)h;
        if (!c->idle_rs[h])
            return -1;
    }
}

/* Whether [a, a + n) can hold a kept word of any mapping; leaves last_ram on
 * a's mapping. */
static int idle_rs_maybe(c66x_core *c, uint32_t a, uint32_t n)
{
    if (!c->idle_rs_n || c->idle_rs_full || !ram_ptr(c, a, 1))
        return 0;
    uint32_t off = a - c->ram[c->last_ram].base;
    for (uint32_t w = off >> 2; w <= (off + n - 1) >> 2; w++) {
        uint32_t bit = w & (IDLE_RS_BLOOM - 1);
        if (c->idle_rs_bloom[bit / 32] & (1u << (bit % 32)))
            return 1;
    }
    return 0;
}

/* [a, a + n) changed. idle_isr_store matches a store by its address and
 * compares it with the bytes it overwrites; the kept values stand in for those
 * bytes, so they follow every change that check does not count: the same bytes
 * through the other L2 mapping, DMA stores, stores while nothing is armed. */
static void idle_rs_follow(c66x_core *c, uint32_t a, uint32_t n)
{
    if (!idle_rs_maybe(c, a, n))
        return;
    const ramreg *r = &c->ram[c->last_ram];
    for (unsigned j = 0; j < c->nram; j++) {
        const ramreg *m = &c->ram[j];
        if (m->host != r->host || m->size != r->size)
            continue;
        uint32_t b = a - r->base + m->base;
        for (uint32_t w = b & ~3u; w - (b & ~3u) < (b & 3) + n; w += 4) {
            int h = idle_rs_find(c, w);
            if (h >= 0 && c->idle_rs_ram[h])
                c->idle_rs_val[h] = ram_word(c, w);
        }
    }
}

/* A RAM store landed on a read-set page. While a handler runs with idle_armed
 * down this is idle_isr_store's check, after the fact: the kept value is what
 * the bytes held before the store, since every earlier change to them was a
 * hit already or followed by idle_rs_follow. */
static void idle_page_stored(c66x_core *c, uint32_t a, uint32_t n)
{
    if (!idle_rs_maybe(c, a, n))
        return;
    if (c->idle_isr_disarmed && !c->idle_fx) {
        for (uint32_t w = a & ~3u; w - (a & ~3u) < (a & 3) + n; w += 4) {
            int h = idle_rs_find(c, w);
            if (h >= 0 && c->idle_rs_ram[h] && ram_word(c, w) != c->idle_rs_val[h]) {
                c->idle_isr_hit = 1;
                c->idle_fp = 0;
                break;
            }
        }
    }
    idle_rs_follow(c, a, n);
}

void page_stored(c66x_core *c, uint8_t cp, uint32_t a, uint32_t n)
{
    if (cp & CP_CODE)
        invalidate_code(c, a, n);
    if (cp & CP_IDLE)
        idle_page_stored(c, a, n);
}

static int idle_rs_has_word(const c66x_core *c, uint32_t w)
{
    uint32_t key = w | 1;
    if (c->idle_rs_full)
        return 1;
    for (unsigned h = idle_rs_slot(key);; h = (h + 1) & (IDLE_RS_SLOTS - 1)) {
        if (c->idle_rs[h] == key)
            return 1;
        if (!c->idle_rs[h])
            return 0;
    }
}

void idle_rs_clear(c66x_core *c)
{
    if (c->idle_rs_n || c->idle_rs_full)
        memset(c->idle_rs, 0, sizeof c->idle_rs);
    c->idle_rs_n = 0;
    c->idle_rs_full = 0;
    for (unsigned i = 0; i < c->idle_rs_npg; i++)
        c->idle_rs_pg[i].cp[c->idle_rs_pg[i].page] &= ~CP_IDLE;
    if (c->idle_rs_npg)
        memset(c->idle_rs_bloom, 0, sizeof c->idle_rs_bloom);
    c->idle_rs_npg = 0;
    c->idle_rs_pgover = 0;
}

static void idle_loop_read(c66x_core *c, uint32_t a, unsigned n, int ram)
{
    if (c->isr_depth || c->idle_fx || (ram && a >= c->idle_slo && a < c->idle_shi))
        return;
    idle_rs_add_word(c, a & ~3u, ram);
    if ((a & 3) + n > 4)
        idle_rs_add_word(c, (a & ~3u) + 4, ram);
}

static void idle_isr_store(c66x_core *c, uint32_t a, unsigned n)
{
    if (idle_rs_has_word(c, a & ~3u) || ((a & 3) + n > 4 && idle_rs_has_word(c, (a & ~3u) + 4))) {
        c->idle_isr_hit = 1;
        c->idle_fp = 0;
    }
}

/* A host DMA master stored guest RAM (reported through c66x_invalidate): the
 * loop may be waiting for exactly these bytes, as for a handler's store. */
static void idle_dma_store(c66x_core *c, uint32_t addr, uint32_t len)
{
    if (c->idle_rs_full || len > 64 * 1024) {
        c->idle_isr_hit = 1;
        c->idle_fp = 0;
        return;
    }
    for (uint32_t w = addr & ~3u; w < addr + len; w += 4) {
        if (idle_rs_has_word(c, w)) {
            c->idle_isr_hit = 1;
            c->idle_fp = 0;
            return;
        }
    }
}

static int idle_idempotent(const c66x_core *c, uint32_t a)
{
    for (unsigned i = 0; i < c->idle_nidem; i++)
        if (c->idle_idem[i] == a)
            return 1;
    return 0;
}

uint32_t mem_read(c66x_core *c, uint32_t a, unsigned n)
{
    uint8_t *p = ram_ptr(c, a, n);
    if (p) {
        if (__builtin_expect(c->idle_armed, 0))
            idle_loop_read(c, a, n, 1);
        switch (n) {
        case 1: return p[0];
        case 2: return p[0] | (p[1] << 8);
        default: return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
        }
    }
    if (!c->idle_allow_reads)
        idle_note(c, 3, a);
    else if (c->idle_armed)
        idle_loop_read(c, a, n, 0);
    uint32_t v = c->bus.read ? c->bus.read(c->bus.opaque, a, n) : 0;
    if (c->rec)
        rec_rw(c, REC_READ, a, n, v);
    return v;
}

/* A store landing at the end of its cycle; in_isr and pc are as they were when
 * the instruction executed. */
void mem_write(c66x_core *c, uint32_t a, uint32_t v, unsigned n, int in_isr, uint32_t pc)
{
    if (c->watch_fn && a <= c->watch_hi && a + n - 1 >= c->watch_lo)
        c->watch_fn(c, c->watch_opaque, a, v, n);
    uint8_t *p = ram_ptr(c, a, n);
    /* The app republishes its status block (0x008C8950..) on every pass, so
     * storing the value already there is not a side effect. */
    if ((c->idle_armed || c->idle_isr_disarmed) && !c->idle_fx
        && !(p && a >= c->idle_slo && a < c->idle_shi)) {
        uint32_t old = p ? (p[0] | (n > 1 ? p[1] << 8 : 0)
                            | (n > 2 ? (p[2] << 16) | ((uint32_t)p[3] << 24) : 0)) : ~v;
        uint32_t m = n == 4 ? 0xffffffffu : (1u << (8 * n)) - 1;
        if (!p || ((old ^ v) & m)) {
            if (in_isr) {
                idle_isr_store(c, a, n);
            } else if (p || !idle_idempotent(c, a)) {
                c->idle_fx = p ? 1 : 2;
                c->idle_fx_addr = a;
                c->idle_fx_pc = pc;
                c->idle_fp = 0;
            }
        }
    }
    if (p) {
        p[0] = v;
        if (n > 1) p[1] = v >> 8;
        if (n > 2) { p[2] = v >> 16; p[3] = v >> 24; }
        ramreg *r = &c->ram[c->last_ram];
        uint8_t cp = r->codepage[(a - r->base) >> FP_PAGE_SHIFT];
        if (cp)
            page_stored(c, cp, a, n);
        return;
    }
    /* Before the call: a store the write causes synchronously follows it. */
    if (c->rec)
        rec_rw(c, REC_WRITE, a, n, v);
    if (c->bus.write)
        c->bus.write(c->bus.opaque, a, v, n);
}

/* Loads and stores both touch memory at E3 (SPRU732J 4.2.3): a load in the
 * same cycle as a store to its address reads the old value, whichever comes
 * first in the packet or loop buffer. Stores are therefore held until every
 * instruction of the cycle has executed. */







/* exec_insn reads sources through rmask, so a register counts only if it is there. */
static int src_reg32(const c66x_insn *in, unsigned i)
{
    return in->op[i].kind == C66X_OPK_REG && in->op[i].size == 4 && ((in->regmask >> i) & 1);
}

static int src_val32(const c66x_insn *in, unsigned i)
{
    return src_reg32(in, i) || (in->op[i].kind == C66X_OPK_CONST && ((in->constmask >> i) & 1)
                                && in->op[i].size != 5 && in->op[i].size != 8);
}

static int dst_reg32(const c66x_insn *in, unsigned i)
{
    return in->op[i].kind == C66X_OPK_REG && in->op[i].size == 4 && in->op[i].low_first == 1;
}

static uint8_t fop_class(const c66x_insn *in)
{
    int k0 = in->op[0].kind == C66X_OPK_CONST;
    switch (in->handler) {
    case H_NOP:
        return F_NOP;
    case H_LOAD:
        return F_LOAD;
    case H_STORE:
        return F_STORE;
    case H_BNOP:
        return F_BRANCH;
    case H_B:
        return in->op[0].kind == C66X_OPK_IRP || in->op[0].kind == C66X_OPK_NRP ? F_NONE : F_BRANCH;
    case H_CALLP:
        return F_CALLP;
    case H_MVC:
        return F_MVC;
    case H_MVK:
        return in->nops == 2 && k0 && dst_reg32(in, 1) ? F_MVK : F_NONE;
    case H_MVKH:
        return in->nops == 2 && k0 && dst_reg32(in, 1) ? F_MVKH : F_NONE;
    case H_ADDK:
        return in->nops == 2 && k0 && dst_reg32(in, 1) ? F_ADDK : F_NONE;
    case H_MV:
        return in->nops == 2 && src_reg32(in, 0) && dst_reg32(in, 1) ? F_MV : F_NONE;
    case H_ADDKPC:
        return in->nops == 3 && in->op[0].kind == C66X_OPK_ADDR && dst_reg32(in, 1) ? F_ADDKPC : F_NONE;
    case H_EXT: case H_EXTU:
        if (in->nops == 4 && src_reg32(in, 0) && in->op[1].kind == C66X_OPK_CONST
            && in->op[2].kind == C66X_OPK_CONST && dst_reg32(in, 3))
            return in->handler == H_EXT ? F_EXT : F_EXTU;
        return F_NONE;
    default:
        break;
    }
    if ((in->handler == H_ADDSP || in->handler == H_SUBSP || in->handler == H_MPYSP)
        && in->nops == 3 && src_reg32(in, 0) && src_reg32(in, 1)
        && in->op[2].kind == C66X_OPK_REG && in->op[2].size == 4 && in->op[2].low_first >= 1)
        return in->handler == H_ADDSP ? F_ADDSP : in->handler == H_SUBSP ? F_SUBSP : F_MPYSP;
    if (in->nops != 3 || !src_val32(in, 0) || !src_val32(in, 1) || !dst_reg32(in, 2))
        return F_NONE;
    switch (in->handler) {
    case H_ADD:    return F_ADD;
    case H_SUB:    return F_SUB;
    case H_AND:    return F_AND;
    case H_OR:     return F_OR;
    case H_XOR:    return F_XOR;
    case H_CMPEQ:  return F_CMPEQ;
    case H_CMPGT:  return F_CMPGT;
    case H_CMPLT:  return F_CMPLT;
    case H_CMPGTU: return F_CMPGTU;
    case H_CMPLTU: return F_CMPLTU;
    case H_SHL:    return src_reg32(in, 0) ? F_SHL : F_NONE;
    case H_SHR:    return src_reg32(in, 0) ? F_SHR : F_NONE;
    case H_SHRU:   return src_reg32(in, 0) ? F_SHRU : F_NONE;
    default:       return F_NONE;
    }
}

/* Handler variants resolved once per decode, so execution never looks at names. */
static void classify(c66x_insn *in)
{
    const char *nm = c66x_opcode_name(in->opc);
    in->sub = 0;
    in->xread = 0;
    in->rmask = 0;
    in->regmask = 0;
    in->constmask = 0;
    for (unsigned i = 0; i < in->nops; i++) {
        const c66x_operand *o = &in->op[i];
        if (o->xpath && o->rw != tic6x_rw_write)
            in->xread = 1;
        if (o->kind == C66X_OPK_CONST || o->kind == C66X_OPK_ADDR
            || ((o->rw == tic6x_rw_read || o->rw == tic6x_rw_read_write) && o->kind != C66X_OPK_MEM)) {
            in->rmask |= 1u << i;
            if (o->kind == C66X_OPK_REG)
                in->regmask |= 1u << i;
            else if (o->kind == C66X_OPK_CONST)
                in->constmask |= 1u << i;
        }
    }
    /* Multi-cycle NOPs are inserted whatever the predicate says. */
    in->xnops = 0;
    in->isbranch = 0;
    switch (in->handler) {
    case H_NOP:
        if (in->nops && in->op[0].val > 1)
            in->xnops = in->op[0].val - 1;
        break;
    case H_BNOP:   in->xnops = in->op[1].val; in->isbranch = 1; break;
    case H_ADDKPC: in->xnops = in->op[2].val; break;
    case H_CALLP:  in->xnops = 5; in->isbranch = 1; break;
    case H_B: case H_BDEC: case H_BPOS: in->isbranch = 1; break;
    case H_LOAD:   in->xnops = in->prot ? 4 : 0; break;
    }
    in->amask = 0;
    switch (in->handler) {
    case H_LOAD: case H_STORE:
        if (!strcmp(nm, "ldb") || !strcmp(nm, "stb")) in->sub = LD_B;
        else if (!strcmp(nm, "ldbu")) in->sub = LD_BU;
        else if (!strcmp(nm, "ldh") || !strcmp(nm, "sth")) in->sub = LD_H;
        else if (!strcmp(nm, "ldhu")) in->sub = LD_HU;
        /* exact names: "ldw" contains "dw" and must stay a 4-byte access */
        else if (!strcmp(nm, "lddw") || !strcmp(nm, "ldndw")
                 || !strcmp(nm, "stdw") || !strcmp(nm, "stndw")) in->sub = LD_DW;
        /* SPRU732 3.8.3: a load or store ignores the low address bits of its size; only the ldn / stn forms take any byte address */
        in->amask = !strncmp(nm, "ldn", 3) || !strncmp(nm, "stn", 3) ? 0
                  : in->sub == LD_B || in->sub == LD_BU ? 0 : in->sub == LD_H || in->sub == LD_HU ? 1 : in->sub == LD_DW ? 7 : 3;
        break;
    case H_ADDA: case H_SUBA:
        in->sub = nm[4] == 'b' ? 0 : nm[4] == 'h' ? 1 : nm[4] == 'w' ? 2 : 3;
        break;
    case H_MPY16: case H_SMPY16: {
        /* after "mpy": h/l field per operand, s/u signedness per operand */
        static const struct { const char *s; uint8_t v; } t[] = {
            { "", 0 }, { "u", 12 }, { "us", 4 }, { "su", 8 }, { "h", 3 }, { "hu", 15 },
            { "hus", 7 }, { "hsu", 11 }, { "hl", 1 }, { "hlu", 13 }, { "hslu", 9 },
            { "huls", 5 }, { "lh", 2 }, { "lhu", 14 }, { "lshu", 10 }, { "luhs", 6 },
        };
        const char *p = nm + (in->handler == H_SMPY16) + 3;
        for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++)
            if (!strcmp(p, t[i].s))
                in->sub = t[i].v;
        break;
    }
    case H_MPY32:
        in->sub = !strcmp(nm + 5, "u") ? 1 : !strcmp(nm + 5, "su") ? 2 : !strcmp(nm + 5, "us") ? 3 : 0;
        break;
    case H_MPYHI: case H_MPYHIR: case H_MPYLI: case H_MPYLIR:
        in->sub = nm[3] == 'i';
        break;
    case H_DOTPRSU2: case H_DOTPNRSU2:
        in->sub = strstr(nm, "us2") != NULL;
        break;
    case H_DOTPSU4: case H_DOTPU4:
        in->sub = !strcmp(nm, "dotpus4");
        break;
    }
    in->fop = fop_class(in);
    /* Load/store at base register +/- constant with no write-back, 32-bit
     * register value/destination: the fast form reads and writes RAM inline. */
    in->mfast = 0;
    in->ea_delta = 0;
    /* Also the constant write-back modes (mem_ea 8-11: *++R, *--R, *R++, *R--)
     * and doubleword stores from a 64-bit pair (stdw). */
    if ((in->fop == F_LOAD || in->fop == F_STORE) && in->nops == 2) {
        const c66x_operand *m = &in->op[in->fop == F_LOAD ? 0 : 1];
        const c66x_operand *r = &in->op[in->fop == F_LOAD ? 1 : 0];
        unsigned mode = m->mem_mode;
        int dw = in->sub == LD_DW;
        int reg_ok = dw ? in->fop == F_STORE && r->kind == C66X_OPK_PAIR && r->size == 8
                        : r->kind == C66X_OPK_REG && r->size == 4
                          && (in->fop == F_STORE || r->low_first >= 1);
        if (m->kind == C66X_OPK_MEM && mode <= 11 && (mode <= 1 || mode >= 8) && reg_ok) {
            uint32_t off = (uint32_t)m->val * m->mem_scale;
            in->ea_delta = (int32_t)(mode & 1 ? off : 0u - off);
            unsigned sz = in->sub == LD_B || in->sub == LD_BU ? 1 : in->sub == LD_H || in->sub == LD_HU ? 2 : 4;
            unsigned sx = in->fop == F_LOAD && (in->sub == LD_B || in->sub == LD_H);
            unsigned wb = mode == 8 || mode == 9 ? 1 : mode == 10 || mode == 11 ? 2 : 0;
            in->mfast = (uint8_t)(sz | (sx << 3) | (wb << 4) | (dw << 6));
        }
    }
}

static int fp_reader(void *opaque, uint32_t fp_addr, uint8_t fp[32])
{
    c66x_core *c = opaque;
    const uint8_t *p = l1p_words(fp_addr);
    if (!p)
        p = ram_ptr(c, fp_addr, 32);
    if (!p)
        return -1;
    memcpy(fp, p, 32);
    return 0;
}

c66x_insn *fetch_insn(c66x_core *c, uint32_t a)
{
    uint8_t *p = ram_ptr(c, a & ~31u, 32);
    if (!p)
        return NULL;
    ramreg *r = &c->ram[c->last_ram];
    if (!r->fpp)
        r->fpp = calloc((r->size >> FP_PAGE_SHIFT) + 1, sizeof(fpblk **));
    uint32_t off = a - r->base;
    fpblk **pg = r->fpp[off >> FP_PAGE_SHIFT];
    if (!pg) {
        pg = r->fpp[off >> FP_PAGE_SHIFT] = calloc(1u << (FP_PAGE_SHIFT - 5), sizeof(fpblk *));
        r->codepage[off >> FP_PAGE_SHIFT] |= CP_CODE;
    }
    fpblk **bp = &pg[(off >> 5) & ((1u << (FP_PAGE_SHIFT - 5)) - 1)];
    if (!*bp)
        *bp = calloc(1, sizeof(fpblk));
    fpblk *b = *bp;
    unsigned slot = (a & 31) >> 1;
    if (!(b->valid & (1u << slot))) {
        c66x_insn *in = &b->insn[slot];
        c66x_decode(fp_reader, c, a, in, NULL, 0);
        /* Local change (cdj2000-emulator, 24.11.2026): c66x_set_isa. */
        if (c->isa && in->opc >= 0 && !c66x_insn_in_isa(in, c->isa))
            in->opc = -1;
        in->handler = (in->opc >= 0 && in->opc < 2256) ? c->htab[in->opc] : H_UNIMP;
        classify(in);
        b->valid |= 1u << slot;
        c->st.decodes++;
        if (fw.core == c && a - fw.lo < fw.nlines * 32u)
            fw_fetch(c, a);
    }
    return &b->insn[slot];
}
