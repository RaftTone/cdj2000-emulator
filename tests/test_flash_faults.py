"""CDJ_FLASH_*: MAIN's flash chip with times, failures, weak bits and a power cut.

The chip is driven over qtest with the JEDEC sequences the firmware uses; no
proprietary firmware is needed.  Build QEMU with scripts/build-qemu-sh4.sh
first, or set CDJ_QEMU to the binary to test.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess

import pytest

from tests.qtest_pipe import read_reply

ROOT = Path(__file__).resolve().parents[1]
MS = 1_000_000
SECTOR = 0x3E0000           # 64 KiB
SMALL = 0x3F6000            # 8 KiB
WORD_NS, ERASE_NS = 11_000, 700 * MS


class Chip:
    def __init__(self, proc):
        self.proc = proc

    def ask(self, line):
        self.proc.stdin.write((line + "\n").encode())
        reply = read_reply(self.proc.stdout, 10)
        assert reply.startswith("OK"), reply
        return reply[2:].strip()

    def write(self, address, value):
        self.ask(f"writew {address:#x} {value:#x}")

    def read(self, address):
        return int(self.ask(f"readw {address:#x}"), 0)

    def bytes(self, address, size):
        return bytes.fromhex(self.ask(f"read {address:#x} {size:#x}")[2:])

    def step(self, ns):
        self.ask(f"clock_step {ns}")

    def unlock(self, command):
        for address, value in ((0xAAA, 0xAA), (0x554, 0x55), (0xAAA, command)):
            self.write(address, value)

    def erase(self, sector):
        self.unlock(0x80)
        self.write(0xAAA, 0xAA)
        self.write(0x554, 0x55)
        self.write(sector, 0x30)

    def program(self, address, value):
        self.unlock(0xA0)
        self.write(address, value)


@contextmanager
def power_on(tmp_path, image=None, **env):
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "image.bin"
    bios.write_bytes(image if image is not None else bytes([0x5A]) * 0x400000)
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    with (tmp_path / "qemu.log").open("w") as log:
        proc = subprocess.Popen(
            [str(binary), "-M", "cdj2000-main", "-accel", "qtest", "-bios", str(bios),
             "-display", "none", "-serial", "null", "-monitor", "none",
             "-qtest", "stdio", "-qtest-log", os.devnull],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=base | env, bufsize=0)
        try:
            yield Chip(proc)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def log_of(tmp_path):
    return (tmp_path / "qemu.log").read_text()


def test_off_is_qemus_own_chip(tmp_path):
    with power_on(tmp_path) as chip:
        chip.erase(SECTOR)
        chip.step(50_000 + 512_000)
        assert chip.read(SECTOR) == 0xFFFF
        chip.program(SECTOR, 0x1234)
        assert chip.read(SECTOR) == 0x1234      # at once
    assert "cdj-flash" not in log_of(tmp_path)


def test_data_sheet_times_and_status_bits(tmp_path):
    with power_on(tmp_path, CDJ_FLASH_TIMING="typ") as chip:
        chip.erase(SECTOR)
        chip.step(50_000)
        chip.step(ERASE_NS + 0x8000 * WORD_NS - 1000)
        first, second = chip.read(SECTOR), chip.read(SECTOR)
        assert not first & 0x80 and not first & 0x20    # DQ7 busy, DQ5 clear
        assert (first ^ second) & 0x40                  # DQ6 toggles
        assert first & 0x08                             # DQ3: the window is over
        assert chip.read(0x40000) & 0x80 == 0           # the whole chip gives status
        chip.step(1000)
        assert chip.read(SECTOR) == 0xFFFF
        assert chip.read(0x40000) == 0x5A5A

        chip.program(SECTOR + 2, 0x1280)
        assert chip.read(SECTOR + 2) & 0x80 == 0        # DQ7 = the data's, inverted
        chip.write(SECTOR + 4, 0x0000)                  # a command to a busy chip
        chip.step(WORD_NS)
        assert chip.read(SECTOR + 2) == 0x1280
        assert chip.read(SECTOR + 4) == 0xFFFF


def test_commands_to_a_busy_chip_are_ignored(tmp_path):
    with power_on(tmp_path, CDJ_FLASH_ERASE_MS="100") as chip:
        chip.erase(SECTOR)
        chip.step(60_000)
        chip.write(0, 0xF0)
        chip.program(0x40000, 0)
        chip.erase(SMALL)
        assert not chip.read(SECTOR) & 0x80
        chip.step(100 * MS)
        assert chip.read(SECTOR) == 0xFFFF
        assert chip.read(0x40000) == chip.read(SMALL) == 0x5A5A


def test_a_command_in_the_window_calls_the_erase_off(tmp_path):
    with power_on(tmp_path, CDJ_FLASH_TIMING="typ") as chip:
        chip.erase(SECTOR)
        chip.write(0, 0xAA)
        assert chip.read(SECTOR) == 0x5A5A
        chip.step(2000 * MS)
        assert chip.read(SECTOR) == 0x5A5A


@pytest.mark.parametrize("fail", ["hang", "dq5", "noop"])
def test_erase_failures(tmp_path, fail):
    with power_on(tmp_path, CDJ_FLASH_ERASE_FAIL=fail, CDJ_FLASH_ERASE_MS="10",
                  CDJ_FLASH_SLOW_FROM="0x3e0000:0x3f0000", CDJ_FLASH_LOG="1") as chip:
        chip.erase(SMALL)                       # outside the worn area: good
        chip.step(50_000)
        chip.step(512_000)
        assert chip.read(SMALL) == 0xFFFF
        chip.erase(SECTOR)
        chip.step(50_000)
        chip.step(10 * MS)
        if fail == "hang":
            chip.step(100_000 * MS)
            assert not chip.read(SECTOR) & 0xA0
            chip.write(0, 0xF0)
            assert not chip.read(SECTOR) & 0xA0
            return
        if fail == "dq5":
            assert chip.read(SECTOR) & 0xA0 == 0x20
            chip.program(0x40000, 0)            # only a reset command counts
            assert chip.read(SECTOR) & 0xA0 == 0x20
            chip.write(0, 0xF0)
        # what failed is the erase, after the chip had programmed the sector to 0
        assert chip.read(SECTOR) == (0 if fail == "dq5" else 0x5A5A)
        assert chip.read(0x3D0000) == 0x5A5A
        assert chip.read(0x40000) == 0x5A5A
        chip.program(0x40000, 0)                # and the chip works again
        assert chip.read(0x40000) == 0


@pytest.mark.parametrize("fail", ["hang", "dq5", "noop"])
def test_program_failures(tmp_path, fail):
    with power_on(tmp_path, CDJ_FLASH_PROGRAM_FAIL=fail, CDJ_FLASH_PROGRAM_US="20") as chip:
        chip.program(SECTOR, 0)
        chip.step(20_000)
        if fail == "hang":
            chip.step(100_000 * MS)
            assert chip.read(SECTOR) & 0xA0 == 0x80
            return
        if fail == "dq5":
            assert chip.read(SECTOR) & 0xA0 == 0xA0
            chip.write(0, 0xF0)
        assert chip.read(SECTOR) == 0x5A5A


def test_a_zero_does_not_go_back_to_one(tmp_path):
    with power_on(tmp_path, CDJ_FLASH_TIMING="typ") as chip:
        chip.program(SECTOR, 0xFFFF)
        chip.step(360_000)
        assert chip.read(SECTOR) & 0x20
        chip.write(0, 0xF0)
        assert chip.read(SECTOR) == 0x5A5A


def test_weak_bits_change_until_the_sector_is_erased(tmp_path):
    image = bytes([0x5A]) * 0x400000
    with power_on(tmp_path, image, CDJ_FLASH_WEAK="0x3e0000:0x3f0000:20:7") as chip:
        reads = [chip.bytes(SECTOR, 0x4000) for _ in range(6)]
        assert len(set(reads)) == 6
        flipped = bytearray(0x4000)
        for data in reads:
            for i, byte in enumerate(data):
                flipped[i] |= byte ^ 0x5A
        share = sum(bin(b).count("1") for b in flipped) / (8 * 0x4000)
        assert 0.017 < share < 0.022            # the same 2 % of the bits every time
        assert chip.bytes(0x3D0000, 0x1000) == image[:0x1000]
        assert chip.bytes(0x3F0000, 0x1000) == image[:0x1000]
        chip.erase(SECTOR)
        chip.step(50_000)
        chip.step(512_000)
        assert chip.bytes(SECTOR, 0x10000) == b"\xff" * 0x10000


def cut(tmp_path, spec, drive, **env):
    saved = tmp_path / "after.bin"
    with power_on(tmp_path, CDJ_FLASH_CUT=spec, CDJ_FLASH_SAVE=str(saved), **env) as chip:
        with pytest.raises((AssertionError, BrokenPipeError)):
            drive(chip)
            chip.ask("clock_step 1000000000")
            chip.read(0)
        assert chip.proc.wait(timeout=5) == 0
    data = saved.read_bytes()
    assert len(data) == 0x400000
    return data


def test_cut_early_in_an_erase_leaves_zeros_then_the_old_data(tmp_path):
    def drive(chip):
        chip.erase(SECTOR)
        chip.step(50_000)

    data = cut(tmp_path, "erase:0x3e8000:10", drive, CDJ_FLASH_TIMING="typ")
    sector = data[SECTOR:SECTOR + 0x10000]
    zeros = len(sector) - len(sector.lstrip(b"\0"))
    # 10 % of 0.7 s + 32768 x 11 us, at 11 us a word
    assert zeros == pytest.approx(0.1 * (ERASE_NS / WORD_NS + 0x8000) * 2, abs=8)
    assert set(sector[zeros:]) == {0x5A}
    assert data[:SECTOR] == b"\x5a" * SECTOR
    assert "CDJ_FLASH_WEAK=0x3e0000:0x3f0000" in log_of(tmp_path)


def test_cut_late_in_an_erase_leaves_a_mix_and_the_image_boots_the_next_run(tmp_path):
    def drive(chip):
        chip.erase(SECTOR)
        chip.step(50_000)

    data = cut(tmp_path, "erase:0x3e0000:80", drive, CDJ_FLASH_TIMING="typ")
    ones = sum(bin(b).count("1") for b in data[SECTOR:SECTOR + 0x10000]) / 0x80000
    assert 0.6 < ones < 0.8
    with power_on(tmp_path, data) as chip:
        assert chip.bytes(SECTOR, 0x100) == data[SECTOR:SECTOR + 0x100]


def test_cut_in_a_program(tmp_path):
    def drive(chip):
        chip.program(0x3E0000, 0)               # before the offset: goes through
        chip.step(20_000)
        chip.program(0x3E0010, 0)
        chip.step(20_000)

    data = cut(tmp_path, "program:0x3e0008:0", drive, CDJ_FLASH_PROGRAM_US="11")
    assert data[0x3E0000:0x3E0002] == b"\0\0"
    assert data[0x3E0010:0x3E0012] == b"\x5a\x5a"


def test_cut_at_a_time_and_a_plain_exit_save_the_chip(tmp_path):
    def drive(chip):
        chip.program(0x3E0000, 0)
        chip.step(20 * MS)

    data = cut(tmp_path, "time:0.02", drive)
    assert data[0x3E0000:0x3E0002] == b"\0\0"
    saved = tmp_path / "exit.bin"
    with power_on(tmp_path, CDJ_FLASH_SAVE=str(saved)) as chip:
        chip.program(0x3E0000, 0)
    assert saved.read_bytes()[0x3E0000:0x3E0004] == b"\0\0\x5a\x5a"


@pytest.mark.parametrize("name,value", [
    ("CDJ_FLASH_TIMING", "slow"), ("CDJ_FLASH_ERASE_MS", "x"), ("CDJ_FLASH_ERASE_FAIL", "yes"),
    ("CDJ_FLASH_SLOW_FROM", "2:1"), ("CDJ_FLASH_WEAK", "0:0x500000"), ("CDJ_FLASH_CUT", "erase"),
    ("CDJ_FLASH_CUT", "erase:0x400000"), ("CDJ_FLASH_CUT", "time:x"),
])
def test_a_typo_stops_the_board(tmp_path, name, value):
    with power_on(tmp_path, **{name: value}) as chip:
        assert chip.proc.wait(timeout=10) == 1
    assert name in log_of(tmp_path)
