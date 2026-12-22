/*
 * Pioneer CDJ-2000 -- stress mode: presets, parsing and the random draws.
 * See cdj_stress.h.
 *
 * Copyright (C) 2026 RaftTone
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "cdj_stress.h"

#include <string.h>

uint64_t cdj_stress_seed = 1;

/*
 * No media read rate in the presets: nobody has measured one on a deck yet
 * (RUNNING.md, "Media read speed"), and a preset must not pass a guess off
 * as a deck's figure.  The latencies are a stick's or a card's usual
 * per-command access time; the stalls the pauses a worn medium makes.
 * CDJ_LINK_TX_US 180 is a 64-byte record's time on the SPORT wire.
 */
static const struct {
    const char *knob, *light, *heavy;
} presets[] = {
    { "CDJ_SD_LATENCY_US",  "1000",       "3000" },
    { "CDJ_USB_LATENCY_US", "1000",       "3000" },
    { "CDJ_SD_STALL",       "200:20",     "50:150" },
    { "CDJ_USB_STALL",      "200:20",     "50:150" },
    { "CDJ_MAIN_STALL",     "10000:200",  "2000:1000" },
    { "CDJ_C6727_LAG_US",   "2000",       "25000" },
    { "CDJ_C6727_SLACK_US", "10000",      "40000" },
    { "CDJ_LINK_TX_US",     NULL,         "180" },
};

#define N_PRESETS (sizeof(presets) / sizeof(presets[0]))

const char *cdj_stress_knob(unsigned i)
{
    return i < N_PRESETS ? presets[i].knob : NULL;
}

int cdj_stress_level(const char *spec)
{
    if (spec == NULL || *spec == '\0' || !strcmp(spec, "off")
        || !strcmp(spec, "0")) {
        return 0;
    }
    if (!strcmp(spec, "light")) {
        return 1;
    }
    if (!strcmp(spec, "heavy")) {
        return 2;
    }
    return -1;
}

const char *cdj_stress_preset(int level, const char *knob)
{
    unsigned i;

    for (i = 0; i < N_PRESETS; i++) {
        if (!strcmp(presets[i].knob, knob)) {
            return level == 1 ? presets[i].light
                 : level == 2 ? presets[i].heavy : NULL;
        }
    }
    return NULL;
}

static bool parse_u64(const char *spec, const char *end, uint64_t *value)
{
    uint64_t v = 0;

    if (spec == end) {
        return false;
    }
    for (; spec < end; spec++) {
        if (*spec < '0' || *spec > '9' || v > (UINT64_MAX - 9) / 10) {
            return false;
        }
        v = v * 10 + (uint64_t)(*spec - '0');
    }
    *value = v;
    return true;
}

bool cdj_stress_u64(const char *spec, uint64_t *value)
{
    return spec && parse_u64(spec, spec + strlen(spec), value);
}

bool cdj_stress_pair(const char *spec, uint64_t *a, uint64_t *b)
{
    const char *colon = spec ? strchr(spec, ':') : NULL;

    return colon && parse_u64(spec, colon, a)
        && parse_u64(colon + 1, colon + 1 + strlen(colon + 1), b);
}

/* splitmix64: any seed is a good one, and a stream is one 64-bit word. */
uint64_t cdj_stress_next(CdjStressRng *r)
{
    uint64_t z = (r->s += 0x9e3779b97f4a7c15ull);

    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ull;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebull;
    return z ^ (z >> 31);
}

void cdj_stress_rng_init(CdjStressRng *r, uint64_t seed, const char *stream)
{
    uint64_t h = 0xcbf29ce484222325ull;     /* FNV-1a of the stream's name */

    for (; *stream; stream++) {
        h = (h ^ (unsigned char)*stream) * 0x100000001b3ull;
    }
    r->s = seed ^ h;
    cdj_stress_next(r);
}

uint64_t cdj_stress_range(CdjStressRng *r, uint64_t lo, uint64_t hi)
{
    /* shortcut: modulo bias is below 2^-40 for the spans used here */
    if (hi <= lo) {
        return lo;
    }
    if (hi - lo == UINT64_MAX) {
        return cdj_stress_next(r);
    }
    return lo + cdj_stress_next(r) % (hi - lo + 1);
}

uint64_t cdj_stress_read_ns(CdjStressRng *r, uint64_t latency_ns,
                            uint64_t every, uint64_t stall_ns,
                            uint64_t *stall)
{
    uint64_t ns = latency_ns ? cdj_stress_range(r, 0, latency_ns) : 0;

    *stall = 0;
    if (every && stall_ns && cdj_stress_range(r, 1, every) == 1) {
        *stall = cdj_stress_range(r, 1, stall_ns);
    }
    return ns + *stall;
}
