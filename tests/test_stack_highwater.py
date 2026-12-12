"""The exit report's task stacks (CDJ_REPORT=1, cdj2000_main.c) on a synthetic SDRAM.

qtest writes three task records and their stacks into the board's SDRAM the
way the application lays them out, and the report at exit must give each
task's size, high-water and StackCheckArea.  No firmware is needed.  Build
QEMU with scripts/build-qemu-sh4.sh first, or set CDJ_QEMU.
"""

from __future__ import annotations

import os
import struct
import subprocess

import pytest

from tests.qtest_pipe import read_reply
from tests.test_media_read_rate import binary


def record(entry: int, prio: int, size: int, base: int, name_ptr: int) -> bytes:
    return struct.pack("<7I", 0, 0, entry, prio, size, base, name_ptr)


def stack(size: int, fill: int, used: int, check: bool = False) -> bytes:
    """A stack whose top `used` bytes lost the fill; the stock's check area below."""
    low = b"StackCheckArea\0\0" + bytes(256) if check else b""
    body = low + bytes([fill]) * (size - used - len(low))
    return body + bytes((i * 37 + 1) & 0xFF or 1 for i in range(used))


def report(tmp_path, writes: list[tuple[int, bytes]], extra: dict[str, str]) -> str:
    if not binary().is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "dummy.bin"
    bios.write_bytes(bytes(16))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    env.update(extra)
    log = tmp_path / "qemu.log"
    proc = subprocess.Popen(
        [str(binary()), "-M", "cdj2000-main", "-bios", str(bios), "-display", "none",
         "-serial", "null", "-monitor", "none", "-accel", "qtest", "-qtest", "stdio",
         "-qtest-log", os.devnull],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log.open("w"),
        env=env, bufsize=0)
    try:
        lines = [f"write {a:#x} {len(d):#x} 0x{d.hex()}" for a, d in writes]
        for line in lines + ["clock_step 1000"]:     # the step: the board is up before the kill
            proc.stdin.write((line + "\n").encode())
            assert read_reply(proc.stdout, 10).startswith("OK")
        proc.terminate()
        proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdin.close()
    return log.read_text()


SYNTH = [
    (0x04100000, record(0x04001000, 5, 0x800, 0x04800000, 0xA4100100)
     + record(0x04001200, 9, 0x400, 0x04800800, 0x84100120)
     + record(0x04001400, 3, 0x400, 0x04800C00, 0xA4100140)
     + record(0x04001000, 5, 0x800, 0x04800000, 0xA4100100)),   # a copy: once only
    (0x04100100, b"tsk_DJcontInBufFile\0"),
    (0x04100120, b"tsk_DJcontTxDspDEC\0"),
    (0x04100140, b"NeverStarted\0"),
    (0x04800000, stack(0x800, 0x70, 1228, check=True)),
    (0x04800800, stack(0x400, 0x6D, 100)),
]


def test_each_task_stack_and_its_high_water(tmp_path):
    text = report(tmp_path, SYNTH, {"CDJ_REPORT": "1"})
    lines = [ln.split("stack ", 1)[1] for ln in text.splitlines()
             if "cdj2000-main: stack " in ln]
    assert lines == [
        "tsk_DJcontInBufFile      base 0x04800000 size  2048 used  1228 left   820"
        " fill 70  StackCheckArea ok",
        "tsk_DJcontTxDspDEC       base 0x04800800 size  1024 used   100 left   924"
        " fill 6d",
        "NeverStarted             base 0x04800c00 size  1024 used     - (no fill)",
    ], text


def test_no_report_without_cdj_report(tmp_path):
    assert "cdj2000-main: stack" not in report(tmp_path, SYNTH, {})


def test_an_empty_sdram_says_so(tmp_path):
    assert "cdj2000-main: stack: no task records in SDRAM" in \
        report(tmp_path, [], {"CDJ_REPORT": "1"})
