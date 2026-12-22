"""The board's power-on faults (emulator/qemu/cdj2000_faults.c), driven by a small SH-4 program.

No proprietary firmware is needed.  Build QEMU with scripts/build-qemu-sh4.sh
first, or set CDJ_QEMU to the binary to test.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import subprocess
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
RESULT = 0xA4100000                     # SDRAM, uncached
CHANNEL = 0xFF608080                    # the DMA channel of the DSP's boot
DMAOR = 0xFF608060
HPI = 0xAC0C1DA0
PORT_A, PORT_F, PORT_H, PORT_I = 0xFFF10040, 0xFFF10054, 0xFFF1005C, 0xFFF10060
CS3WCR = 0xFF80203C
HUNG_PC = "bb00000"


def program(*steps):
    """("l"|"w", address, value) stores; ("copy", from, to) moves a long.  Then it spins."""
    code, pool = [], []

    def literal(register, value):
        code.append((register, len(pool)))
        pool.append(value)

    for step in steps:
        if step[0] == "jump":                                   # with R0, R1, R3 set
            for register, value in zip((2, 0, 1, 3), step[1:]):
                literal(register, value)
            code.extend((0x422B, 0x0009))                       # JMP @R2; NOP
            continue
        literal(1, step[1])
        if step[0] == "copy":
            code.append(0x6012)                                 # MOV.L @R1,R0
            literal(1, step[2])
            code.append(0x2102)                                 # MOV.L R0,@R1
        else:
            literal(0, step[2])
            code.append({"l": 0x2102, "w": 0x2101}[step[0]])    # MOV.x R0,@R1
    code += [0xAFFE, 0x0009]                                    # BRA .; NOP
    code += [0x0009] * (len(code) % 2)
    for i, word in enumerate(code):
        if isinstance(word, tuple):
            disp = (2 * len(code) + 4 * word[1] - ((2 * i & ~3) + 4)) // 4
            assert disp < 256
            code[i] = 0xD000 | word[0] << 8 | disp
    return struct.pack(f"<{len(code)}H{len(pool)}I", *code, *pool)


def dma(count=4):
    return [("l", CHANNEL, 0x04200000), ("l", CHANNEL + 4, HPI & 0x1FFFFFFF),
            ("l", CHANNEL + 8, count), ("w", DMAOR, 1), ("l", CHANNEL + 12, 0x5439)]


def run(tmp_path, steps, machine="cdj2000-main", args=(), wait=0.5, **env):
    """(stderr, PC, the first eight longs at RESULT, exit status)"""
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "boot.bin"
    bios.write_bytes(program(*steps))
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    with (tmp_path / "err").open("w") as err:
        proc = subprocess.Popen([str(binary), "-M", machine, "-bios", str(bios), "-display", "none",
                                 "-serial", "null", "-monitor", "stdio", *args],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                text=True, env=base | env)
        time.sleep(wait)
        try:
            out, _ = proc.communicate(f"info registers\nxp /8wx {RESULT & 0x1FFFFFFF:#x}\nquit\n",
                                      timeout=20)
        finally:
            proc.kill()
    pc = re.search(r"pc=0x([0-9a-f]+)", out)
    words = [int(w, 16) for line in re.findall(r"^[0-9a-f]+: (.*)$", out, re.M) for w in line.split()]
    if wait < 4 and pc and 0xA0000000 <= int(pc[1], 16) < 0xA0000000 + program(*steps).index(b"\xfe\xaf"):
        return run(tmp_path, steps, machine, args, 4 * wait, **env)     # a busy host: not at its end yet
    return (tmp_path / "err").read_text(), pc and pc[1], words, proc.returncode


def test_off_the_dma_ends_and_nothing_is_logged(tmp_path):
    err, pc, words, _ = run(tmp_path, dma() + [
        ("copy", CHANNEL + 12, RESULT), ("copy", PORT_A, RESULT + 4), ("copy", PORT_I, RESULT + 8)])
    assert words[0] & 3 == 2                    # TE set, DE clear
    assert not words[1] & 0x10                  # HINT low: the DSP answers
    assert words[2] & 2                         # USB STOP up
    assert not pc.startswith(HUNG_PC)
    assert not re.search("HPI|HANGS|HINT|CS3|RESET", err)


def test_hpi_hang_is_the_dma_alone(tmp_path):
    err, _, words, _ = run(tmp_path, dma() + [("copy", CHANNEL + 12, RESULT), ("l", RESULT + 4, 7)],
                           CDJ_DSP_HPI_HANG="1")
    assert words[0] & 3 == 1 and words[1] == 7
    assert "DMA 1 into the HPI stuck" in err and "HANGS" not in err


def test_a_stuck_cycle_takes_the_sdram_along(tmp_path):
    err, pc, _, _ = run(tmp_path, dma() + [("copy", RESULT, RESULT + 4)], CDJ_DSP_HPI_STALL="1:1:1")
    assert "DMA 1 into the HPI stuck" in err
    assert "CPU HANGS: read of 0x04100000" in err and "the bus is stuck" in err
    assert pc.startswith(HUNG_PC)


def test_a_device_on_the_stuck_bus_is_not_the_cpu(tmp_path):
    # Under -icount device timers run on the CPU's thread: their writes are lost, the CPU goes on.
    err, pc, _, _ = run(tmp_path, dma(), args=("-icount", "shift=2,sleep=off"), CDJ_DSP_HPI_STALL="1:1:1",
                        CDJ_MAIN_POKE="0x04100000=1", CDJ_MAIN_POKE_AT="1")
    assert "DMA 1 into the HPI stuck" in err and "HANGS" not in err
    assert not pc.startswith(HUNG_PC)


def test_an_endless_poll_in_the_cache_lets_guest_time_run(tmp_path):
    # From SDRAM: start the DMA, then read a port for good.  The key's release is the clock.
    loop = 0x04200060
    code = struct.unpack("<2I", struct.pack("<4H", 0x2102, 0x6431, 0xAFFD, 0x0009))
    err, pc, _, _ = run(
        tmp_path, dma()[:-1] + [("l", 0xA0000000 | loop + 4 * i, word) for i, word in enumerate(code)]
        + [("jump", 0xA0000000 | loop, 0x5439, CHANNEL + 12, PORT_I)],
        args=("-icount", "shift=2,sleep=off"), wait=2, CDJ_DSP_HPI_STALL="1:1:1",
        CDJ_USB_STOP_HELD_S="0.02")
    assert "DMA 1 into the HPI stuck" in err and "HANGS" not in err
    assert "USB STOP released at t=0.02" in err
    assert pc.startswith("a420006")


def test_leaving_the_cached_lines_hangs(tmp_path):
    loop = 0x04200060                                           # BRA to 0x04200262, not cached
    code = struct.unpack("<2I", struct.pack("<4H", 0x2102, 0xA0FE, 0x0009, 0x0009))
    err, pc, _, _ = run(
        tmp_path, dma()[:-1] + [("l", 0xA0000000 | loop + 4 * i, word) for i, word in enumerate(code)]
        + [("jump", 0xA0000000 | loop, 0x5439, CHANNEL + 12, PORT_I)], CDJ_DSP_HPI_STALL="1:1:1")
    assert err.count("into the HPI stuck") == 1
    assert pc.startswith("a420026")


def reset_and_boot():
    return [("l", CHANNEL + 12, 0), ("w", PORT_F, 0), ("copy", PORT_A, RESULT),
            ("w", PORT_H, 5), ("w", PORT_F, 0x40), ("copy", PORT_A, RESULT + 4)]


def test_the_reset_pin_frees_the_bus_and_boots_the_dsp(tmp_path):
    err, pc, words, _ = run(
        tmp_path, [("w", PORT_F, 0x40)] + dma() + reset_and_boot() + dma()
        + [("copy", CHANNEL + 12, RESULT + 8)], CDJ_DSP_HPI_STALL="1:1:1")
    assert "the bus is free" in err and "the DSP boots from the HPI" in err
    assert words[0] & 0x10 and not words[1] & 0x10      # HINT: down, then up
    assert words[2] & 3 == 2                            # the second DMA ends
    assert not pc.startswith(HUNG_PC)


def test_a_running_channel_sticks_again(tmp_path):
    err, pc, _, _ = run(tmp_path, [("w", PORT_F, 0x40)] + dma() + reset_and_boot()[1:],
                        CDJ_DSP_HPI_STALL="1:1:1")
    assert "the channel still runs" in err and pc.startswith(HUNG_PC)


@pytest.mark.parametrize("release,free", [(0, False), (2, True)])
def test_a_dsp_that_does_not_come_back(tmp_path, release, free):
    err, pc, words, _ = run(
        tmp_path, [("w", PORT_F, 0x40)] + dma() + reset_and_boot() + [("copy", HPI, RESULT + 8)],
        CDJ_DSP_HPI_STALL=f"1:1:{release}")
    assert ("the bus is free" in err) == free
    assert pc.startswith(HUNG_PC)
    assert ("CPU HANGS: read of 0x0c0c1da0" in err) == free
    if free:
        assert words[1] & 0x10


def test_dead_from_power_on(tmp_path):
    err, pc, words, _ = run(tmp_path, [("copy", PORT_A, RESULT), ("l", HPI, 1)],
                            CDJ_DSP_HPI_STALL="0:0:2")
    assert words[0] & 0x10
    assert "CPU HANGS: write to 0x0c0c1da0" in err and "the DSP does not answer" in err
    assert pc.startswith(HUNG_PC)


@pytest.mark.parametrize("always", [False, True])
def test_no_ready_wait_in_the_bus_controller(tmp_path, always):
    env = {"CDJ_DSP_RDY_ALWAYS": "1"} if always else {}
    err, pc, words, _ = run(
        tmp_path, [("l", CS3WCR, 0x02404000), ("l", HPI, 1), ("copy", HPI, RESULT)] + dma()
        + [("copy", CHANNEL + 12, RESULT + 4)], CDJ_DSP_HPI_STALL="0:0:2", **env)
    assert pc.startswith(HUNG_PC) == always
    if not always:
        assert words[0] == 0xFFFFFFFF and words[1] & 3 == 2


@pytest.mark.parametrize("spec,high", [("-1", True), ("0:-1", True), ("1000", True), ("1000:2000", False)])
def test_hint(tmp_path, spec, high):
    _, _, words, _ = run(tmp_path, [("copy", PORT_A, RESULT)], CDJ_DSP_HINT_BUSY_S=spec)
    assert bool(words[0] & 0x10) == high


@pytest.mark.parametrize("held", [0, 1000])
def test_usb_stop(tmp_path, held):
    _, _, words, _ = run(tmp_path, [("copy", PORT_I, RESULT)], CDJ_USB_STOP_HELD_S=str(held))
    assert bool(words[0] & 2) == (not held)


@pytest.mark.parametrize("name,value", [
    ("CDJ_USB_STOP_HELD_S", "x"), ("CDJ_DSP_HINT_BUSY_S", "1:"), ("CDJ_DSP_HPI_STALL", "1:1"),
    ("CDJ_DSP_HPI_STALL", "1:1:3"),
])
def test_a_typo_stops_the_board(tmp_path, name, value):
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    (tmp_path / "bios").write_bytes(bytes(16))
    done = subprocess.run([str(binary), "-M", "cdj2000-main", "-bios", str(tmp_path / "bios"),
                           "-display", "none", "-S"], capture_output=True, text=True, timeout=20,
                          env=os.environ | {name: value})
    assert done.returncode == 1 and name in done.stderr


def test_not_on_the_nxs_profile(tmp_path):
    err, _, _, _ = run(tmp_path, [("copy", PORT_A, RESULT)], machine="cdj2000nxs-main",
                       CDJ_DSP_HPI_STALL="0:0:2")
    assert "ignored on the NXS profile" in err and "HANGS" not in err
