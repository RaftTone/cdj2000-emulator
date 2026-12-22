"""An IDLE of the GUI board lasts to its event, wherever MAIN's lock-step cuts the wait (patch 35).

Firmware-free: the guest relocks its PLL, which takes 5 ms, IDLEs and halts; the test is MAIN on the wire.
"""
import os
from pathlib import Path
import socket
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIMULATOR = Path(os.environ.get('CDJ_BFIN_SIM', ROOT / 'bin/cdj-run'))
QUANTUM = 100_000               # ns

GUEST = struct.pack('<14H',
                    0x0037,             # CLI R7
                    0xe148, 0xffc0,     # P0.H = 0xffc0
                    0xe108, 0x0000,     # P0.L = 0: PLL_CTL
                    0xe180, 5000,       # R0 = 5000 (Z)
                    0xb600,             # W[P0 + 16] = R0: PLL_LOCKCNT
                    0xe180, 0x0001,     # R0 = 1 (Z)
                    0x9700,             # W[P0] = R0: relock
                    0x0020,             # IDLE
                    0x0000,             # NOP
                    0xf8c4)             # HLT


def elf(path):
    """GUEST at 0x1000 in the smallest ELF the simulator loads."""
    names = b'\0.text\0.shstrtab\0'
    body = GUEST + names
    table = struct.pack('<30I', *[0] * 10,
                        1, 1, 6, 0x1000, 52, len(GUEST), 0, 0, 4, 0,
                        7, 3, 0, 0, 52 + len(GUEST), len(names), 0, 0, 1, 0)
    head = struct.pack('<16sHHIIIIIHHHHHH', b'\x7fELF\x01\x01\x01', 2, 106, 1, 0x1000, 0, 52 + len(body), 0,
                       52, 0, 0, 40, 3, 2)
    path.write_bytes(head + body + table)
    return path


def guest_end(tmp_path, step_ns):
    """The last guest time the board reports to a MAIN that comes on by STEP_NS at a time."""
    server = socket.create_server(('127.0.0.1', 0))
    server.settimeout(20)
    env = {k: v for k, v in os.environ.items() if not k.startswith('BFIN_')}
    env.update(BFIN_TIME_BASE='virtual', BFIN_CCLK_HZ='1000000', BFIN_COSIM=f'127.0.0.1:{server.getsockname()[1]}')
    board = subprocess.Popen([str(SIMULATOR), '--model', 'bf531', '--environment', 'operating', '--memory-region',
                              '0,64M', str(elf(tmp_path / 'idle.elf'))], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    main, _ = server.accept()
    main.settimeout(20)
    now = seen = 0
    try:
        with main, main.makefile('rb') as wire:
            while True:
                now += step_ns
                main.sendall(struct.pack('<4sIqIq', b'CDJC', 1, now, 8, now))
                while seen < now + QUANTUM - step_ns:
                    head = wire.read(20)
                    if len(head) < 20:
                        return seen
                    _, _, seen, length = struct.unpack('<4sIqI', head)
                    wire.read(length)
    except (BrokenPipeError, ConnectionResetError):
        return seen
    finally:
        board.kill()
        assert 'cannot' not in board.communicate(timeout=20)[1]


@pytest.mark.skipif(not SIMULATOR.is_file(), reason='requires the Blackfin simulator')
def test_an_idle_ends_with_its_event_not_with_a_step(tmp_path):
    ends = [guest_end(tmp_path, step) for step in (37_000, 100_000)]
    assert min(ends) > 5_000_000 - QUANTUM, ends
