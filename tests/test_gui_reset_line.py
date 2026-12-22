# SPDX-License-Identifier: GPL-2.0-or-later
"""MAIN's reset line to the GUI board (CDJ_GUI_RESET=1) and the open link (CDJ_LINK_CUT), without firmware.

The two ends are tested apart, each against a few lines of Python on the co-simulation socket: QEMU under qtest sends the
line's edges, the Blackfin simulator holds the board and starts it anew in the same guest time, with its flash kept.
"""
from __future__ import annotations

import os
import mmap
from pathlib import Path
import shutil
import socket
import struct
import subprocess

import pytest

from tests.qtest_pipe import read_reply
from tools.cdj_main.qmp import Qmp

ROOT = Path(__file__).resolve().parents[1]
QEMU = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
SIM = Path(os.environ.get("CDJ_BFIN_SIM", ROOT / "bin/cdj-run"))
PORT_C, SDRAM = 0xFFF10048, 0x04000000
DMAC3_CHCR, DMAOR = 0xFF60803C, 0xFF608060
TIME, RECORD, REQUEST, HELLO, RESET = 1, 2, 3, 4, 5
MS = 1_000_000

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the co-simulation is POSIX only")


def message(kind: int, t: int, payload: bytes = b"") -> bytes:
    return b"CDJC" + bytes([kind, 0, 0, 0]) + struct.pack("<QI", t, len(payload)) + payload


def receive(sock: socket.socket) -> tuple[int, int, bytes] | None:
    def exactly(n):
        data = b""
        while len(data) < n:
            part = sock.recv(n - len(data))
            if not part:
                return None
            data += part
        return data

    head = exactly(20)
    if head is None:
        return None
    assert head[:4] == b"CDJC"
    t, length = struct.unpack_from("<QI", head, 8)
    return head[4], t, exactly(length) if length else b""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def clean_env(**extra: str) -> dict[str, str]:
    return {**{k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}, **extra}


@pytest.fixture
def main_board(tmp_path):
    if not QEMU.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    running = []

    def start(**extra):
        port = free_port()
        bios = tmp_path / "dummy.bin"
        bios.write_bytes(b"\x11\x22" * 8)
        qmp = f"127.0.0.1:{free_port()}"
        proc = subprocess.Popen(
            [str(QEMU), "-M", "cdj2000-main", "-bios", str(bios), "-display", "none", "-serial", "null",
             "-monitor", "none", "-qmp", f"tcp:{qmp},server,nowait", "-accel", "qtest", "-qtest", "stdio",
             "-qtest-log", os.devnull],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=(tmp_path / "qemu.log").open("w"),
            env=clean_env(CDJ_COSIM=str(port), **extra), bufsize=0)
        running.append(proc)

        def qtest(line):
            proc.stdin.write((line + "\n").encode())
            reply = read_reply(proc.stdout, 20)
            assert reply.startswith("OK"), reply
            return reply[2:].strip()

        qtest("readw 0x0")
        gui = socket.create_connection(("127.0.0.1", port), timeout=20)
        running.append(gui)
        gui.sendall(message(HELLO, 0) + message(TIME, 0, struct.pack("<Q", 1000 * MS)))      # nothing from it for 1 s
        return qtest, gui, qmp

    yield start
    for thing in running:
        if isinstance(thing, socket.socket):
            thing.close()
        else:
            thing.kill()
            thing.communicate()


def edges(gui: socket.socket) -> list[int]:
    """The levels sent so far; a record-free board under qtest sends nothing but TIME besides."""
    gui.settimeout(1)
    levels = []
    try:
        while (got := receive(gui)) is not None:
            if got[0] == RESET:
                levels.append(got[2][0])
    except TimeoutError:
        pass
    return levels


def test_only_bit_5_moves_the_line_and_only_when_asked(main_board):
    q, gui, _ = main_board(CDJ_GUI_RESET="1")
    for value in (0x04, 0x24, 0x20, 0x00, 0x08, 0x28):
        q(f"writew {PORT_C:#x} {value:#x}")
    assert edges(gui) == [1, 0, 1]
    q, gui, _ = main_board()
    for value in (0x20, 0x00, 0x20):
        q(f"writew {PORT_C:#x} {value:#x}")
    assert edges(gui) == []


def test_a_reset_of_main_pulls_the_line_and_keeps_sdram_and_flash(main_board):
    q, gui, qmp = main_board(CDJ_GUI_RESET="1")
    assert int(q("readw 0x0"), 0) == 0x2211 and int(q("readw 0x3e0000"), 0) == 0xFFFF
    for address, value in ((0xAAA, 0xAA), (0x554, 0x55), (0xAAA, 0xA0), (0x3E0000, 0x1234)):
        q(f"writew {address:#x} {value:#x}")
    q("clock_step 1000000")
    q(f"writel {SDRAM + 0x1000:#x} 0xdeadbeef")
    q(f"writew {PORT_C:#x} 0x20")
    q(f"writel {DMAC3_CHCR:#x} 0x4000")
    q(f"writew {DMAOR:#x} 1")
    with Qmp(qmp) as control:
        control.command("system_reset")
        control.command("query-status")
    assert int(q(f"readw {PORT_C:#x}"), 0) == 0
    assert int(q(f"readl {DMAC3_CHCR:#x}"), 0) == 0 and int(q(f"readw {DMAOR:#x}"), 0) == 0
    assert int(q(f"readl {SDRAM + 0x1000:#x}"), 0) == 0xDEADBEEF
    assert int(q("readw 0x3e0000"), 0) == 0x1234 and int(q("readw 0x0"), 0) == 0x2211
    assert edges(gui) == [1, 0]


@pytest.mark.parametrize("value", ["5", "5:4", "-1:4", "1:2:both", "1:2x"])
def test_a_wrong_cut_stops_the_board(tmp_path, value):
    if not QEMU.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "dummy.bin"
    bios.write_bytes(bytes(16))
    done = subprocess.run([str(QEMU), "-M", "cdj2000-main", "-bios", str(bios), "-display", "none", "-serial", "null",
                           "-monitor", "none", "-S", "-qtest", "null"],
                          env=clean_env(CDJ_COSIM=str(free_port()), CDJ_LINK_CUT=value),
                          capture_output=True, text=True, timeout=20)
    assert done.returncode != 0 and "CDJ_LINK_CUT: not FROM:TO" in done.stderr


# 'n' and a flash word written on the first start, 'o' when the word is there already; then a loop for ever.
PROGRAM = """
.global _start
.text
_start:
    P0.H = 0xffc0; P0.L = 0x0a00;
    R0 = 0xff (Z); W[P0] = R0; SSYNC;
    P0.H = 0x2000; P0.L = 0x0aaa;
    P1.H = 0x2000; P1.L = 0x0554;
    P2.H = 0x2000; P2.L = 0x0100;
    R1 = W[P2] (Z);
    R2 = 0x1234 (Z);
    CC = R1 == R2;
    IF CC JUMP old;
    R0 = 0xaa (Z); W[P0] = R0;
    R0 = 0x55 (Z); W[P1] = R0;
    R0 = 0xa0 (Z); W[P0] = R0;
    W[P2] = R2;
    OUTC 'n';
    JUMP forever;
old:
    OUTC 'o';
forever:
    NOP;
    JUMP forever;
"""


def tool(name: str) -> str | None:
    local = ROOT / "build/toolchains/bfin-elf/bin" / name
    return shutil.which(name) or (str(local) if local.is_file() else None)


class SharedMemory:
    """MAIN's half of emulator/qemu/cdj_cosim_shm.h, which gives the offsets."""

    RING, SIDE = 1 << 20, 1049088

    def __init__(self, path: Path):
        path.write_bytes(bytes(128 + 2 * self.SIDE))
        with path.open("r+b") as file:
            self.memory = mmap.mmap(file.fileno(), 0)
        for side in (0, 1):
            self.put(side, 128, 2**63 - 1)              # wake_at: awake
        self.memory[:8] = struct.pack("<Q", 0x3153434A44434D)

    def put(self, side: int, offset: int, value: int) -> None:
        at = 128 + side * self.SIDE + offset
        self.memory[at:at + 8] = struct.pack("<Q", value)

    def send(self, data: bytes, promise: int) -> None:
        head = struct.unpack_from("<Q", self.memory, 128 + 256)[0]
        self.memory[128 + 392 + head:128 + 392 + head + len(data)] = data
        self.put(0, 256, head + len(data))
        self.put(0, 8, promise)
        self.put(0, 0, promise)

    def time_of_the_gui(self) -> int:
        return struct.unpack_from("<Q", self.memory, 128 + self.SIDE + 8)[0]


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("pulses, output, starts", [([], "n", 0), ([(2, 5)], "no", 1), ([(2, 2), (6, 9)], "noo", 2)])
def test_the_gui_board_is_held_and_starts_anew_in_the_same_guest_time(tmp_path, pulses, output, starts, shared):
    assembler, linker = os.environ.get("BFIN_AS") or tool("bfin-elf-as"), os.environ.get("BFIN_LD") or tool("bfin-elf-ld")
    if not (SIM.is_file() and assembler and linker):
        pytest.skip("requires the Blackfin assembler, linker and simulator")
    (tmp_path / "p.s").write_text(PROGRAM)
    subprocess.run([assembler, "p.s", "-o", "p.o"], cwd=tmp_path, check=True)
    subprocess.run([linker, "-Ttext=0x1000", "-e", "_start", "p.o", "-o", "p.elf"], cwd=tmp_path, check=True)
    cfi = "/core/bfin_ebiu_amc/cfi@0/"
    (tmp_path / "board.hw").write_text("".join(cfi + line + "\n" for line in (
        "reg 0 2", "cmdset 2", "size 0x200000", "width 16", "erase_regions 32 0x10000")))
    extra, memory = {}, None
    if shared:
        memory = SharedMemory(tmp_path / "shm")
        extra["BFIN_COSIM_SHM"] = "shm"
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(30)
        sim = subprocess.Popen(
            [str(SIM.resolve()), "--model", "bf531", "--environment", "operating", "--memory-region", "0,64M",
             "--hw-board-file", "board.hw", "p.elf"],
            cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=clean_env(BFIN_COSIM=f"127.0.0.1:{server.getsockname()[1]}", BFIN_CFI_DUMP="flash.bin",
                          BFIN_EXIT_AFTER_TICKS=str(12 * 400_000), **extra))
        gui, _ = server.accept()
        with gui:
            gui.settimeout(30)
            assert receive(gui)[0] == HELLO
            # MAIN's side: its whole 20 ms at once, so the pulses are in the socket long before they are due
            if shared:
                (tmp_path / "shm").unlink()             # as MAIN does; the restart needs it all the same
            for t in range(0, 20 * MS + 1, MS // 10):
                data = b""
                for low, high in pulses:
                    if t == low * MS:
                        data += message(RESET, t, b"\0")
                    if t == high * MS:
                        data += message(RESET, t, b"\1")
                if shared:
                    memory.send(data, t)
                else:
                    gui.sendall(data + message(TIME, t))
            times = []
            while (got := receive(gui) if not shared else gui.recv(64) or None) is not None:
                times.append(got[1] if not shared else memory.time_of_the_gui())
            if shared:
                times.append(memory.time_of_the_gui())
        out, err = sim.communicate(timeout=30)
    assert out == output, err
    assert err.count("the board starts anew at guest t=") == starts
    for _, high in pulses:
        assert f"starts anew at guest t={(high + 0.1) / 1000:.6f}" in err
    assert times == sorted(times)
    assert 11.8 * MS < times[-1] < 12.8 * MS       # counted from the first power-on; looked at every so many instructions
    assert (tmp_path / "flash.bin").read_bytes()[0x100:0x102] == b"\x34\x12"
