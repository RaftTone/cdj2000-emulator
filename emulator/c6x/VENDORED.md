# Vendored: the C66x DSP core of cdj-nxs2-qemu

The files in this directory are copied from
[Stijn-Jacobs/cdj-nxs2-qemu](https://github.com/Stijn-Jacobs/cdj-nxs2-qemu), `hw/cdj/c6x/`,
at commit `c24a89d523240641274dc2a06598fbb7f9ae71df` (10.10.2026, the last change to that directory in
`main` at `eea1e0f`). Author: Stijn Jacobs. Copied on 12.10.2026.

What it is: an interpreter for the TI C66x instruction set (a superset of the C674x and the C67x+ of
the CDJ-2000's C6727) with a profile-guided JIT that loads native modules (`C66X_JIT=<m.so>`). The
CDJ-2000 4.33 DSP program is pure C67x+ (no compact packets, no SPLOOP), so the core runs it as is;
the C6727 sets the core to C67x+ only (local change below).

Taken: `c66x.h`, `c66x_core_int.h`, `c66x_priv.h`, `c66x_decode.[ch]`, `c66x_ext_table.h`,
`c66x_core.c`, `c66x_mem.c`, `c66x_exec.c`, `c66x_step.c`, `c66x_jit.c`, `c66x_core.md` (its notes)
and `binutils/`. Not taken: the C6655 SoC models (`soc_*`, the CDJ-2000NXS2's chip), the offline
runner and replay tools, the tests and the JIT generator (`tools/c14_jitgen.py`); modules are built
with the generator in the cdj-nxs2-qemu checkout.

Do not edit these files here: changes go upstream first, then the directory is copied again. Our
own code around the core (the C6727 chip, its host port, dMAX, audio out) lives in `emulator/qemu/`.
The exceptions are the local changes below, each marked in the file; a new copy has to keep them
until upstream has its own fix.

## Local changes

14.10.2026, `c66x_exec.c` (merge of PR #47, after a first run on Windows/x86-64):

- `f_to_i32` (SPINT, SPTRUNC, DPINT, DPTRUNC, DSPINT): NaN, infinities and values out of range
  saturate by sign to 0x7FFFFFFF or 0x80000000, as the C67x does (and `cdj_c674x_sp_to_integer`
  in `emulator/qemu/`). They all gave 0x80000000, so a positive sample clipped through SPINT came
  out at negative full scale.
- `sp_out`/`dp_out`: a NaN result of the float operations is the C67x's NaN_out, 0x7FFFFFFF (DP:
  0x7FFFFFFF_FFFFFFFF), with the sign of the product for the multiplies. The host's default NaN
  was stored before, and x86 (0xFFC00000) and arm64 (0x7FC00000) disagree on it, so the same run
  gave different register contents on a Mac and on a PC.

24.11.2026, `c66x.h`, `c66x_core.c`, `c66x_core_int.h`, `c66x_decode.[ch]`, `c66x_mem.c` (the C6727 is
strict C67x+):

- `c66x_set_isa(core, C66X_ISA_C67XP)` limits the core to an instruction set (binutils `TIC6X_INSN_*` bits,
  as `gas -march` sets them). `fetch_insn` marks any other word undefined, so `c66x_step` stops with
  `C66X_STOP_UNDEF` at its packet. `c66x_insn_in_isa` is the rule: the first binutils table match must
  name an ISA in the set, the word must not come from a header-based (compact) fetch packet or the C66x
  extension table, and an MVC must name a control register the set has. The default (0) is the old
  behaviour. Cause: NEW FIRMWARE 1.2-test15 carried two C64x `mvk .L1` words (gas without `-march`
  for `zero .L1`) that the C66x core ran and that hung a real deck's DSP.

11.12.2026, `c66x_decode.h`, `c66x_exec.c`, `c66x_mem.c` (aligned access):

- `classify` gives each load and store `amask`, the address bits the C67x+ drops (size - 1; 0 for bytes and
  the `ldn` / `stn` forms). `do_load`, `do_store` and `fop_run`'s fast forms align the address down
  (`EA_ALIGN`), count it, and log the first 32 (`c6x: misaligned N-byte access at A by the packet at P`).
  Every interpreted path takes them, the packet cache included. Compiled modules (`C66X_JIT`) do not:
  they run only where their bytes match the image they were built from.
12.12.2026, `c66x.h`, `c66x_mem.c` (a program-cache watch for the C6727):

- `c66x_watch_fetches(core, lo, hi, prefetch, fn, opaque)` reports the first fetch of each 32-byte line in
  [lo, hi] (from `fetch_insn`, when a slot is decoded) and every host store (`c66x_invalidate`) that changes
  the bytes of a line the core fetched, with the cycle and the packet of that fetch. The core has no L1P, so
  it runs what the host wrote at once; on the chip a cached line keeps its old words. The state is a file
  static (one core per process), not a field of the core: the JIT modules are built against its layout.

12.12.2026, `c66x.h`, `c66x_priv.h`, `c66x_exec.c`, `c66x_mem.c`, `c66x_step.c` (memory wait states):

- `c66x_set_mem_stall(core, lo, hi, rd, wr)` charges rd cycles per load and wr per store into [lo, hi]
  (`MSTALL` in the load / store paths), applied at the next cycle boundary of `fast_cycles` as a pipeline
  freeze (`wq_base` back by as many cycles as `cycle` moves on), so only time moves. Compiled code is not
  charged. File state, as for the fetch watch.

12.12.2026, `c66x.h`, `c66x_priv.h`, `c66x_exec.c`, `c66x_mem.c` (write-port conflicts):

- `c66x_check_write_ports(core, on)`: `fop_run` and `exec_insn` note the instruction they run, and `sched`
  (and the fast forms' immediate result) note each register write's landing cycle; two instructions landing
  through one unit's port, or into one register, in one cycle are counted and logged. Load data and compiled
  code are not checked.

12.12.2026, `c66x.h`, `c66x_priv.h`, `c66x_mem.c`, `c66x_step.c` (probes):

- `c66x_probe_pc(core, pc, fn, opaque)` calls fn before the execute packet at pc, which then runs as usual
  (a hook replaces its packet). `fast_cycles` hands that packet to the general loop, which calls the probes.

12.12.2026, `c66x.h`, `c66x_priv.h`, `c66x_step.c` (interrupts after a branch):

- `c66x_irq_after_branch(core, on)`: on, the general loop takes a pending interrupt as soon as no branch is in
  flight, ignoring `branch_block` (the five packets after a branch). Off by default.

22.12.2026, `c66x.h`, `c66x_priv.h`, `c66x_mem.c`, `c66x_step.c` (the C672x's program cache):

- `c66x_set_l1p(core, ahead, stale, fill, opaque)`: 1024 direct-mapped lines of 32 bytes with tags and the words
  they were filled with. `L1P_FETCH` in `fast_cycles` and in the general loop looks a line up when the PC enters
  another one, before the decoded packet is; a fill freezes the pipeline (`wq_base` back, `cycle` on) for the
  cycles the callback returns. With `stale`, `invalidate_code` leaves a resident line's decode alone,
  `fp_reader` decodes from the cached words, and `l1p_drop` drops the decode when the line leaves with other
  words in memory. `c66x_l1p_invalidate` is the chip's software invalidation. Off, the cost is one test per
  packet. Compiled code is not looked up. File state, as for the fetch watch.
- `c66x_set_mem_wait(core, lo, hi, fn, opaque)`: `MSTALL` asks fn for each access's cycles in place of the two
  constants; `c66x_add_stall(core, n)` freezes the pipeline for another bus master.

JIT modules built by the upstream generator compile the upstream semantics; with these changes a
module and the interpreter can differ on NaN and out-of-range conversions.

## Licences

- The core files: GPL-2.0-or-later (SPDX headers in each file), the same as this repository.
- `binutils/`: verbatim tables from GNU binutils 2.42 (`include/opcode/tic6x*.h`),
  **GPL-3.0-or-later** (see `binutils/README`). The decoder (`c66x_decode.c`) includes them.
  A binary built with them combines GPL-3.0-or-later code with GPL-2.0-only QEMU and must not be
  distributed (`THIRD_PARTY.md`). Our own decoder (`emulator/qemu/cdj_c674x.c`) decodes all 79 824
  instructions of the 4.33 DSP program the same way and could replace the tables if needed.

The core is compiled as its own static library with `-ffp-contract=off -frounding-math`: its float
results must be exact per operation (the JIT modules are checked against it).
