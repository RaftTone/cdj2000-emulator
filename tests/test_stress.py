"""Stress mode (emulator/qemu/cdj_stress.c): parsing and draws on the host,
then the SD side and the presets on the real QEMU board under qtest.

The MAIN stall needs -icount, which qtest does not run; the board test only
checks that it is refused without it.  Build QEMU with
scripts/build-qemu-sh4.sh first, or set CDJ_QEMU, for the board tests.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from tests.test_media_read_rate import (  # noqa: F401  (board is a fixture)
    R1, READ_DATA, XFER_NS, arrival_ns, binary, board, command, drain, pattern,
    select_card)

ROOT = Path(__file__).resolve().parents[1]


def test_stress_core_on_the_host(tmp_path):
    cc = shutil.which("cc")
    if not cc:
        pytest.skip("requires C compiler")
    exe = tmp_path / "stress"
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-I", str(ROOT / "emulator/qemu"),
                    str(ROOT / "tests/cstub/stress.c"),
                    str(ROOT / "emulator/qemu/cdj_stress.c"), "-o", str(exe)],
                   check=True)
    done = subprocess.run([str(exe)], check=True, timeout=10,
                          capture_output=True, text=True)
    assert done.stdout.strip() == "stress ok"


def single_reads(q, n: int) -> list[int]:
    """Guest ns from each of n CMD17s to its block; the data checked."""
    times = []
    for i in range(n):
        command(q, 17, i * 512, R1 | READ_DATA)
        times.append(arrival_ns(q, 50_000_000, 1000))
        assert drain(q) == pattern(i * 512, 512)
    return times


def test_sd_latency_is_bounded_and_repeats_with_the_seed(board):
    runs = []
    for seed in ("1", "1", "2"):
        q, stderr = board({"CDJ_SD_LATENCY_US": "500", "CDJ_STRESS_SEED": seed})
        select_card(q)
        runs.append(single_reads(q, 12))
        assert "cdj2000-sd: stress: each read command 0..500 us later" in \
            stderr.read_text()
    for times in runs:
        assert all(XFER_NS <= t <= XFER_NS + 500_000 + 1000 for t in times)
        assert len(set(times)) > 3          # it does vary
    assert runs[0] == runs[1]
    assert runs[0] != runs[2]


def test_sd_stall_is_logged(board):
    # Every command stalls (one in 1), 1..3 ms.
    q, stderr = board({"CDJ_SD_STALL": "1:3", "CDJ_READ_LOG": "1"})
    select_card(q)
    times = single_reads(q, 4)
    assert all(XFER_NS < t <= XFER_NS + 3_000_000 + 1000 for t in times)
    q("clock_step 60000000")            # end the log's burst
    text = stderr.read_text()
    stalls = re.findall(r"cdj2000-sd: stress: read CMD17 block \S+ x1 "
                        r"stalled (\d+\.\d+) ms", text)
    assert len(stalls) == 4, text
    burst = [ln for ln in text.splitlines() if "cdj2000-sd: reads t=" in ln]
    assert len(burst) == 1 and burst[0].endswith("and stress, 4 stalls"), text


def test_off_is_the_old_timing(board):
    q, stderr = board({"CDJ_STRESS": "off", "CDJ_STRESS_SEED": "9"})
    select_card(q)
    assert single_reads(q, 3) == [XFER_NS] * 3
    assert "stress" not in stderr.read_text()


def test_preset_fills_unset_knobs_and_leaves_set_ones(board):
    q, stderr = board({"CDJ_STRESS": "heavy", "CDJ_SD_LATENCY_US": "0",
                       "CDJ_SD_STALL": "0:0", "CDJ_STRESS_SEED": "5"})
    select_card(q)
    # The explicit zeros win over the preset: the old timing on the card.
    assert single_reads(q, 3) == [XFER_NS] * 3
    text = stderr.read_text()
    line = [ln for ln in text.splitlines() if ln.startswith("cdj2000-stress: heavy")]
    assert len(line) == 1, text
    assert line[0].startswith("cdj2000-stress: heavy, seed 5:")
    assert " CDJ_SD_LATENCY_US=0 " in line[0]
    assert " CDJ_USB_LATENCY_US=3000 (preset)" in line[0]
    assert " CDJ_MAIN_STALL=2000:1000 (preset)" in line[0]
    assert " CDJ_C6727_SLACK_US=40000 (preset)" in line[0]
    # qtest has no -icount: the MAIN stall is refused, not run.
    assert "CDJ_MAIN_STALL needs -icount" in text
    assert "cdj2000-usb: stress: each read command 0..3000 us later" in text


def board_exit(tmp_path, env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    if not binary().is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "dummy.bin"
    bios.write_bytes(bytes(16))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    env.update(env_extra)
    return subprocess.run(
        [str(binary()), "-M", "cdj2000-main", "-bios", str(bios), "-display", "none",
         "-serial", "null", "-monitor", "none", "-S", "-qtest", "null"],
        env=env, capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize("variable,value,message", [
    ("CDJ_STRESS", "medium", "CDJ_STRESS: not off, light or heavy"),
    ("CDJ_STRESS_SEED", "0x10", "CDJ_STRESS_SEED: not a decimal number"),
    ("CDJ_SD_LATENCY_US", "1ms", "CDJ_SD_LATENCY_US: not a number of microseconds"),
    ("CDJ_USB_STALL", "50", "CDJ_USB_STALL: not EVERY:MS"),
    ("CDJ_MAIN_STALL", "2000", "CDJ_MAIN_STALL: not EVERY_US:MAX_US"),
    ("CDJ_MAIN_STALL", "2000:100:all", "CDJ_MAIN_STALL: not EVERY_US:MAX_US"),
])
def test_a_typo_stops_the_board(tmp_path, variable, value, message):
    done = board_exit(tmp_path, {variable: value})
    assert done.returncode != 0
    assert message in done.stderr


def test_a_typo_in_the_dsp_lag_stops_the_board(tmp_path):
    done = board_exit(tmp_path, {"CDJ_DSP_CORE": "c6727", "CDJ_C6727_LAG_US": "2ms"})
    assert done.returncode != 0
    assert "CDJ_C6727_LAG_US: not a number of microseconds" in done.stderr
