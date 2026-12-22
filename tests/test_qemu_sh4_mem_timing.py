"""qemu-sh4-mem-timing.patch: what a load or store costs with CDJ_MAIN_MEM=1.

A loop in cached SDRAM makes 1000 accesses and times itself with TMU0; no
firmware.  The expected waits are counted by hand from the bus cycles in
target/sh4/cdj-mem.c, 108 MHz: request 4, answer 2, SDRAM read 3 + 2 to the
quadword asked for and 8 beats a burst, another row 6 more.
"""
from pathlib import Path
import struct
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_qemu_sh4_irq_timer import machine  # noqa: E402

TURNS = 1000
TICK_NS = 1e3 / 13.5
BCK = 1e3 / 108
TURN = 4 * 1e3 / 324 / BCK      # four instructions, in bus cycles
LOAD, STORE = 0x6342, 0x2432    # mov.l @r4,r3 / mov.l r3,@r4
NOP, OCBP, PREF = 0x0009, 0x04a3, 0x0483

# mov.l entry,r0; jmp @r0; nop
ROM = struct.pack('<4HI', 0xd001, 0x402b, NOP, NOP, 0x04001000)


def _loop(op):
    """r4 = address, r5 = step, r6 = turns from 0x04003000; the TMU0 ticks the
    turns took go behind them."""
    return struct.pack(
        '<16H2I', 0xd007, 0x6406, 0x6506, 0x6606, 0xd106, 0x6212,
        op, 0x4610, 0x8ffc, 0x345c,             # op; dt r6; bf/s; add r5,r4
        0x6312, 0x3238, 0x2022, 0xaffe, NOP, NOP, 0x04003000, 0xffd8000c)


def run(op, address, step, env, turns=TURNS, done=None):
    env = {'CDJ_ICOUNT_MIPS': '324', **env}
    with machine(ROM, icount='shift=2,sleep=off', env=env) as (request, execute):
        code = _loop(op)
        request(f'write 0x04001000 {len(code)} 0x{code.hex()}')
        for offset, value in enumerate((address, step, turns, 0)):
            request(f'writel {0x04003000 + 4 * offset:#x} {value:#x}')
        request('writel 0xffd8000c 0xffffffff')
        request('writew 0xffd80010 0')
        request('writeb 0xffd80004 1')
        execute('cont')
        if done:
            return done()
        for _ in range(500):
            ticks = request('readl 0x0400300c')
            if ticks:
                return ticks
        pytest.fail('the loop did not end')


ON = {'CDJ_MAIN_MEM': '1'}


@pytest.mark.parametrize('op, address, step, cycles', [
    (LOAD, 0x04100000, 0, 0),                       # one line: hits
    (STORE, 0x04100000, 4, (1 / 8) * 6 / 64),       # misses do not wait
    (LOAD, 0x04100000, 32, 4 + 5 + 2 + 6 / 64),     # a miss each, 64 a row
    (LOAD, 0x04100000, 4, (4 + 5 + 2 + 6 / 64) / 8),
    (LOAD, 0xa4100000, 0, 4 + 5 + 2),               # uncached: a burst each
    (LOAD, 0xa4100000, 2048 * 4, 4 + 6 + 5 + 2),    # another row of the bank
    (STORE, 0xa4100000, 0, 8 - TURN),               # posted: the bus is full
    (LOAD, 0xffd80008, 0, 4 + 8 + 2),               # an on-chip register
    (PREF, 0x04100000, 32, 3 + 8 - TURN),
], ids=['hit', 'store', 'miss', 'walk', 'p2', 'p2-row', 'p2-store', 'register',
        'pref'])
def test_an_access_waits_for_its_bus_cycles(op, address, step, cycles):
    ticks = run(op, address, step, ON)
    # Entry and exit: two register reads, a line fill or two.
    expected = (TURN + cycles) * TURNS * BCK / TICK_NS
    assert ticks == pytest.approx(expected, rel=.02, abs=8)


def test_two_runs_take_the_same_time():
    assert run(LOAD, 0x04100000, 32, ON) == run(LOAD, 0x04100000, 32, ON)


@pytest.mark.parametrize('env', [{}, {'CDJ_MAIN_MEM': '0'}, 'log'])
def test_off_or_only_counting_an_access_costs_an_instruction(env, tmp_path):
    if env == 'log':
        env = {'CDJ_MAIN_MEM_LOG': str(tmp_path / 'mem.txt')}
    ticks = run(LOAD, 0xa4100000, 32, env)
    assert ticks == pytest.approx(TURN * TURNS * BCK / TICK_NS, abs=2)


@pytest.mark.parametrize('env', [{}, ON], ids=['counting', 'charged'])
def test_the_log_gives_a_guest_second_and_the_waits_of_its_stack(env, tmp_path):
    log = tmp_path / 'mem.txt'

    def first_second():
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            text = log.read_text() if log.exists() else ''
            if '\nS ' in text and text.endswith('\n'):
                return text.splitlines()
            time.sleep(.05)
        pytest.fail('no line in the log')

    lines = run(LOAD, 0xa4100000, 0, {'CDJ_MAIN_MEM_LOG': str(log), **env},
                turns=0x7fffffff, done=first_second)
    head = lines[0].split()
    assert float(head[1]) == pytest.approx(1, abs=1e-3)
    loads, waits = (int(x) for x in head[head.index('p2-load') + 1:][:2])
    assert waits / loads == pytest.approx(11 * BCK, rel=.001)
    stack, spent, waited = lines[1].split()[1:]
    assert stack == '0'             # r15 was never set
    assert int(waited) == pytest.approx(waits, rel=.001)
    assert int(spent) - (0 if env else int(waited)) == pytest.approx(1e9, rel=.001)
