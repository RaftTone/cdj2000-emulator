"""Stress mode (emulator/qemu/cdj_stress.c): parsing and draws on the host,
then the SD side, the presets and the USB faults on the real QEMU board under
qtest.

The MAIN stall needs -icount, which qtest does not run; the board test only
checks that it is refused without it.  Build QEMU with
scripts/build-qemu-sh4.sh first, or set CDJ_QEMU, for the board tests.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import struct
import subprocess

import pytest

from tests.test_media_read_rate import (  # noqa: F401  (board is a fixture)
    R1, READ_DATA, XFER_NS, arrival_ns, binary, board, command, drain, pattern,
    select_card)
from tests.test_usbh_hub import HIGH, Host, devadd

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
    ("CDJ_USB_HALT", "1/50", "CDJ_USB_HALT: not EVERY"),
    ("CDJ_USB_READ_ERROR", "-1", "CDJ_USB_READ_ERROR: not EVERY"),
])
def test_a_typo_stops_the_board(tmp_path, variable, value, message):
    done = board_exit(tmp_path, {variable: value})
    assert done.returncode != 0
    assert message in done.stderr


<<<<<<< HEAD
# ---- USB faults on the stick's bulk-only transport (cdj2000_usbh.c) --------
#
# The test is the host driver, as in test_usbh_hub.py: QEMU's usb-storage on
# the root port, bulk pipes 1 (OUT, EP2) and 2 (IN, EP1, SHTNAK), CBWs and the
# data read through the CFIFO port.

USBH = 0x1E400000
PIPESEL, PIPECFG, PIPEMAXP, PIPE1CTR = 0x64, 0x68, 0x6C, 0x70
CFIFO, CFIFOSEL, CFIFOCTR = 0x14, 0x20, 0x22
BRDYSTS, NRDYSTS, BEMPSTS = 0x46, 0x48, 0x4A
OUT_PIPE, IN_PIPE = 1, 2
STICK_BYTES = 1 << 20
REQUEST_SENSE = bytes([0x03, 0, 0, 0, 18, 0])


def read10(lba: int, blocks: int) -> bytes:
    return struct.pack(">BBIBHB", 0x28, 0, lba, 0, blocks, 0)


class Stick(Host):
    tag = 0

    def up(self):
        assert self.power_up() == 3
        assert self.control(0, devadd(HIGH), 0x00, 5, 1) == b""     # SET_ADDRESS 1
        assert self.control(1, devadd(HIGH), 0x00, 9, 1) == b""     # SET_CONFIGURATION
        for pipe, cfg in ((OUT_PIPE, 0x4000 | 0x10 | 2), (IN_PIPE, 0x4000 | 0x80 | 1)):
            self.w(PIPESEL, pipe)
            self.w(PIPECFG, cfg)
            self.w(PIPEMAXP, 1 << 12 | 512)
        # TEST UNIT READY takes the device's UNIT ATTENTION after power-on.
        self.read(bytes(6), 0)
        return self

    def ctr(self, pipe: int, value: int) -> None:
        self.w(PIPE1CTR + 2 * (pipe - 1), value)

    def cbw(self, length: int, cb: bytes) -> int:
        Stick.tag += 1
        packet = struct.pack("<IIIBBB", 0x43425355, Stick.tag, length, 0x80, 0,
                             len(cb)) + cb.ljust(16, b"\0")
        self.w(CFIFOSEL, OUT_PIPE)
        for byte in packet:
            self.command(f"writeb {USBH + CFIFO:#x} {byte:#x}")
        self.w(BEMPSTS, 0)
        self.w(CFIFOCTR, 0x8000)                            # BVAL
        self.ctr(OUT_PIPE, 1)                               # PID BUF
        self.step()
        assert self.r(BEMPSTS) & 1 << OUT_PIPE
        self.w(CFIFOSEL, IN_PIPE)
        self.ctr(IN_PIPE, 1)
        return Stick.tag

    def packet(self):
        """The next packet on the IN pipe; None if the pipe stalled."""
        for _ in range(200):
            if self.r(BRDYSTS) & 1 << IN_PIPE:
                break
            if self.r(NRDYSTS) & 1 << IN_PIPE:
                self.w(NRDYSTS, 0)
                return None
            self.command("clock_step 1000000")
        else:
            raise AssertionError("no packet on the IN pipe")
        self.w(BRDYSTS, 0)
        count = self.r(CFIFOCTR) & 0xFFF
        out = bytearray()
        for _ in range((count + 3) // 4):
            out += int(self.command(f"readl {USBH + CFIFO:#x}"), 16).to_bytes(4, "little")
        return bytes(out[:count])

    def read(self, cb: bytes, length: int):
        """(data, residue, status) of one data-in command."""
        tag = self.cbw(length, cb)
        data = b""
        while len(data) < length:
            data += self.packet()
        self.ctr(IN_PIPE, 1)            # a short packet put the pipe to NAK
        csw = self.packet()
        if csw is None:                                     # the halt: clear it
            assert self.r(PIPE1CTR + 2 * (IN_PIPE - 1)) & 3 == 3   # PID STALL
            assert self.control(1, devadd(HIGH), 0x02, 1, 0, 0x81) == b""
            self.w(CFIFOSEL, IN_PIPE)                       # the DCP had it
            self.ctr(IN_PIPE, 0x0100 | 1)                   # SQCLR, PID BUF
            csw = self.packet()
        sig, got, residue, status = struct.unpack("<IIIB", csw)
        assert (sig, got) == (0x53425355, tag)
        return data, residue, status


@pytest.fixture
def stick(tmp_path):
    """Start the board with a stick; yields (Stick, finish), finish() -> log."""
    if not binary().is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "dummy.bin"
    bios.write_bytes(bytes(16))
    image = tmp_path / "stick.img"
    image.write_bytes(pattern(0, STICK_BYTES))
    procs = []

    def start(extra: dict[str, str]):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
        env.update(extra)
        log = tmp_path / f"qemu{len(procs)}.log"
        proc = subprocess.Popen(
            [str(binary()), "-M", "cdj2000-main", "-bios", str(bios), "-nodefaults",
             "-display", "none", "-accel", "qtest", "-qtest", "stdio",
             "-qtest-log", os.devnull,
             "-drive", f"if=none,id=stick,format=raw,file={image}",
             "-device", "usb-storage,drive=stick,removable=on,bus=usb-bus.0,port=1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log.open("w"),
            env=env, bufsize=0)
        procs.append(proc)

        def finish() -> str:
            proc.terminate()                # the exit report is written on the way out
            proc.wait(timeout=20)
            return log.read_text()

        return Stick(proc).up(), finish

    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def test_usb_faults_off_read_as_before(stick):
    host, finish = stick({"CDJ_REPORT": "1", "CDJ_STRESS_SEED": "3"})
    assert host.read(read10(3, 2), 1024) == (pattern(3 * 512, 1024), 0, 0)
    sense, residue, status = host.read(REQUEST_SENSE, 18)
    assert (sense[2] & 15, residue, status) == (0, 0, 0)
    assert "stress" not in finish()


def test_usb_naks_delay_the_data_and_repeat_with_the_seed(stick):
    counts = []
    for _ in range(2):
        host, finish = stick({"CDJ_USB_NAK": "2", "CDJ_REPORT": "1"})
        for lba in (0, 7, 100):
            assert host.read(read10(lba, 4), 2048) == (pattern(lba * 512, 2048), 0, 0)
        text = finish()
        assert "cdj2000-usb: stress: faults, one in EVERY (0 off): CDJ_USB_NAK=2 " in text
        counts.append(int(re.search(r"injected (\d+) NAKs on bulk IN", text).group(1)))
    assert counts[0] > 0 and counts[0] == counts[1]


def test_usb_halt_on_a_csw_gives_it_after_the_clear(stick):
    host, finish = stick({"CDJ_USB_HALT": "1", "CDJ_REPORT": "1"})
    assert host.read(read10(5, 2), 1024) == (pattern(5 * 512, 1024), 0, 0)
    assert host.read(read10(9, 1), 512) == (pattern(9 * 512, 512), 0, 0)
    # A driver that goes on to the next CBW without the CSW: it is dropped,
    # and the next command's data and CSW are its own.
    host.cbw(0, bytes(6))
    host.ctr(IN_PIPE, 1)
    assert host.packet() is None
    host.w(NRDYSTS, 0)
    host.ctr(IN_PIPE, 0x0100 | 1)
    tag = host.cbw(512, read10(4, 1))
    assert host.packet() == pattern(4 * 512, 512)
    host.ctr(IN_PIPE, 1)
    assert host.packet() is None                    # this CSW halts too
    text = finish()
    # The TEST UNIT READY that brought the stick up halted as well.
    assert len(re.findall(r"cdj2000-usb: stress: CSW tag \w+ on pipe2 answered STALL",
                          text)) == 5, text
    assert f"CSW tag {tag:08x} on pipe2 answered STALL" in text
    assert "5 halts on a CSW (3 CSWs read after the clear, 1 dropped)" in text


def test_usb_short_read_pads_the_last_block_with_a_residue(stick):
    host, finish = stick({"CDJ_USB_SHORT": "1", "CDJ_REPORT": "1"})
    data, residue, status = host.read(read10(11, 3), 1536)
    assert (residue, status) == (512, 0)
    assert data[:1024] == pattern(11 * 512, 1024)
    # A single block is never cut.
    assert host.read(read10(20, 1), 512) == (pattern(20 * 512, 512), 0, 0)
    text = finish()
    assert "cdj2000-usb: stress: READ(10) block 0xb x3 one block short" in text
    assert ", 1 short reads," in text


def test_usb_read_error_then_a_medium_error_sense(stick):
    host, finish = stick({"CDJ_USB_READ_ERROR": "1", "CDJ_REPORT": "1"})
    _, residue, status = host.read(read10(2, 2), 1024)
    assert (residue, status) == (1024, 1)
    sense, residue, status = host.read(REQUEST_SENSE, 18)
    assert (residue, status) == (0, 0)
    assert (sense[0] & 0x7F, sense[2] & 15, sense[12], sense[13]) == (0x70, 3, 0x11, 0)
    # A REQUEST SENSE that follows no injected error is the device's own.
    sense, _, _ = host.read(REQUEST_SENSE, 18)
    assert sense[2] & 15 == 0
    text = finish()
    assert "cdj2000-usb: stress: READ(10) block 0x2 x2 fails, sense 03/11/00" in text
    assert "1 read errors (1 senses made 03/11/00)" in text
=======
def test_a_typo_in_the_dsp_lag_stops_the_board(tmp_path):
    done = board_exit(tmp_path, {"CDJ_DSP_CORE": "c6727", "CDJ_C6727_LAG_US": "2ms"})
    assert done.returncode != 0
    assert "CDJ_C6727_LAG_US: not a number of microseconds" in done.stderr
>>>>>>> pr/stress
