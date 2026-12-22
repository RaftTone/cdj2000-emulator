"""The co-simulation's link in shared memory (CDJ_COSIM_FAST=1)."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / 'emulator/qemu/cdj_cosim_shm.h'


def test_two_boards_in_lock_step(tmp_path):
    cc = shutil.which('cc')
    if not cc:
        pytest.skip('requires C compiler')
    binary = tmp_path / 'cosim-shm'
    subprocess.run([cc, '-std=gnu11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-I', str(HEADER.parent), str(ROOT / 'tests/cstub/cosim-shm.c'),
                    '-o', str(binary)], check=True)
    subprocess.run([str(binary), str(tmp_path / 'shm')], check=True, timeout=120)


def test_the_simulators_copy_of_the_header_is_the_same():
    patch, = (ROOT / 'patches').glob('*-cosim-shared-memory.patch')
    lines = patch.read_text().split('+++ b/sim/bfin/cdj_cosim_shm.h', 1)[1].splitlines()[2:]
    copy = ''.join(line[1:] + '\n' for line in lines if line.startswith('+'))
    assert copy == HEADER.read_text()
