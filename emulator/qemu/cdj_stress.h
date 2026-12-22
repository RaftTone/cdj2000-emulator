/*
 * Pioneer CDJ-2000 -- stress mode: the parts of a real deck's timing the
 * emulator is too kind about, injected on purpose and reproducibly.
 *
 * The emulator's media answer with no latency, MAIN runs a fixed number of
 * nanoseconds per instruction (under -icount) with nothing else on its bus,
 * and the DSP keeps whatever pace the host gives it.  A race the firmware
 * loses on a deck can then never be lost here.  Stress mode adds:
 *
 *   CDJ_SD_LATENCY_US=N, CDJ_USB_LATENCY_US=N
 *       each read command waits a further 0..N us (uniform) before its first
 *       data reaches the driver, on top of CDJ_*_READ_BPS;
 *   CDJ_SD_STALL=EVERY:MS, CDJ_USB_STALL=EVERY:MS
 *       one read command in EVERY (on average) waits a further 1..MS ms,
 *       the pause a worn card or a stick's garbage collection takes;
 *   CDJ_MAIN_STALL=EVERY_US:MAX_US
 *       every 1..2*EVERY_US of guest time MAIN executes nothing for
 *       1..MAX_US while guest time runs on (needs -icount, see
 *       cdj2000_main.c);
 *   CDJ_C6727_LAG_US=N
 *       the DSP core runs at least N us behind MAIN's clock, so every answer
 *       of its comes that much later (cdj_dsp_host.c);
 *   CDJ_USB_NAK, CDJ_USB_HALT, CDJ_USB_SHORT, CDJ_USB_READ_ERROR=EVERY
 *       faults on the stick's bulk-only transport (cdj2000_usbh.c), in no
 *       preset;
 *
 * and CDJ_STRESS=light|heavy, which sets those and the older pace knobs
 * (CDJ_C6727_SLACK_US) to a preset unless they are set already: an explicit
 * knob always wins, and "off" or unset changes nothing.  CDJ_STRESS_SEED
 * (decimal, default 1) seeds every random draw; each user draws from its own
 * stream, so the SD's draws do not move when the stick reads more, and the
 * same seed gives the same injection for the same guest behaviour.
 *
 * This file is plain C with no QEMU dependency, so the parsing and the draws
 * are tested on the host (tests/test_stress.py).
 *
 * Copyright (C) 2026 RaftTone
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef CDJ_STRESS_H
#define CDJ_STRESS_H

#include <stdbool.h>
#include <stdint.h>

typedef struct CdjStressRng {
    uint64_t s;
} CdjStressRng;

/* Set once by the board (cdj_stress_setup()); 1 until then. */
extern uint64_t cdj_stress_seed;

/* The i-th knob CDJ_STRESS presets, NULL past the last. */
const char *cdj_stress_knob(unsigned i);

/* "off"/""/NULL 0, "light" 1, "heavy" 2, anything else -1. */
int cdj_stress_level(const char *spec);
/* The preset value of a knob at a level, or NULL when it has none. */
const char *cdj_stress_preset(int level, const char *knob);

/* A plain decimal number; false on anything else (and on overflow). */
bool cdj_stress_u64(const char *spec, uint64_t *value);
/* "A:B", both plain decimal numbers. */
bool cdj_stress_pair(const char *spec, uint64_t *a, uint64_t *b);

void cdj_stress_rng_init(CdjStressRng *r, uint64_t seed, const char *stream);
uint64_t cdj_stress_next(CdjStressRng *r);
/* Uniform in lo..hi, both included. */
uint64_t cdj_stress_range(CdjStressRng *r, uint64_t lo, uint64_t hi);

/*
 * The extra time a read command takes: 0..latency_ns, plus, with a chance of
 * 1 in `every` (0: never), a stall of 1 ns..stall_ns, whose length goes to
 * *stall (0 when there is none).
 */
uint64_t cdj_stress_read_ns(CdjStressRng *r, uint64_t latency_ns,
                            uint64_t every, uint64_t stall_ns,
                            uint64_t *stall);

#endif /* CDJ_STRESS_H */
