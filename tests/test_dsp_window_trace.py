# SPDX-License-Identifier: GPL-2.0-or-later
"""CDJ_DSP_WINDOW_TRACE: a write to the DSP's window is logged with the instruction that made it."""

import os
import struct
import subprocess

import pytest

from tests.test_media_read_rate import binary

BASE = 0xA0000000               # the ROM, uncached
WINDOW = 0xAC0C8100             # +0x8100 in the DSP's window, uncached

# The second store is in a branch's delay slot, the last instruction of its translation block: QEMU does
# not split the block there, so the CPU's own pc field still points at the block's start.
CODE = [0xD003, 0xE107,         # MOV.L @(0x10),R0; MOV #7,R1
        0x2012, 0xA001,         # MOV.L R1,@R0;     BRA +2
        0x1011, 0x0009,         # MOV.L R1,@(4,R0); NOP
        0xAFFE, 0x0009]         # BRA .; NOP
STORES = (BASE + 4, BASE + 8)


def run(tmp_path, value):
    if not binary().is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "rom.bin"
    bios.write_bytes(struct.pack("<8HI", *CODE, WINDOW) + bytes(64))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    env["CDJ_DSP_CORE"] = "c6727"
    if value is not None:
        env["CDJ_DSP_WINDOW_TRACE"] = value
    process = subprocess.Popen([str(binary()), "-M", "cdj2000-main", "-bios", str(bios), "-display", "none",
                                "-serial", "null", "-monitor", "none"],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.terminate()
    return [line for line in process.communicate(timeout=10)[1].splitlines() if line.startswith("cdj2000-win:")]


def test_a_write_names_the_storing_instruction(tmp_path):
    lines = run(tmp_path, "1")
    assert [line.split()[1] for line in lines] == ["+0x8100", "+0x8104"]
    assert all("size 4 = 0x00000007" in line for line in lines)
    assert [line.split("pc=")[1].split()[0] for line in lines] == ["%08x" % pc for pc in STORES]


@pytest.mark.parametrize("value", [None, "", "0"])
def test_off_is_off(tmp_path, value):
    assert run(tmp_path, value) == []
