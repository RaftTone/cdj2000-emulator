"""The GUI flash's faults (BFIN_CFI_*), driven by a small guest in the BF531 simulator."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECTOR = 0x30000

# Unlock, then the command in the last line; P0 = 0xAAA, P1 = 0x554, P2 = the sector.
UNLOCK = 'R0 = 0xAA (Z); W[P0] = R0; R0 = 0x55 (Z); W[P1] = R0;'
ERASE = f'{UNLOCK} R0 = 0x80 (Z); W[P0] = R0; {UNLOCK} R0 = 0x30 (Z); W[P2] = R0;'
PROGRAM = f'{UNLOCK} R0 = 0xA0 (Z); W[P0] = R0; R0 = 0x1200 (Z); W[P2] = R0;'
READ = ' R{0} = W[P2] (Z);'


def run(tmp_path, body, **env):
    """The guest's exit status, stderr and the flash after the run (0x5a5a before it)."""
    assembler = os.environ.get('BFIN_AS') or shutil.which('bfin-elf-as') or str(ROOT / 'build/bfin-binutils/gas/as-new')
    linker = os.environ.get('BFIN_LD') or shutil.which('bfin-elf-ld') or str(ROOT / 'build/bfin-binutils/ld/ld-new')
    sim = ROOT / 'bin' / ('cdj-run.exe' if os.name == 'nt' else 'cdj-run')
    if not all(Path(p).is_file() for p in (assembler, linker, sim)):
        pytest.skip('run sh scripts/build-bfin-tools.sh and build the simulator')
    asm, obj, elf, flash, board, dump = (
        tmp_path / name for name in ('f.s', 'f.o', 'f.elf', 'flash.bin', 'f.hw', 'dump.bin'))
    asm.write_text('.global _start\n.text\n_start:\n'
                   ' P0.H = 0x2000; P0.L = 0x0aaa; P1.H = 0x2000; P1.L = 0x0554;'
                   f' P2.H = {0x2000 + (SECTOR >> 16)}; P2.L = 0;\n{body}\n HLT;\n')
    subprocess.run([assembler, str(asm), '-o', str(obj)], check=True, capture_output=True)
    subprocess.run([linker, '-Ttext=0x1000', '-e', '_start', str(obj), '-o', str(elf)],
                   check=True, capture_output=True)
    flash.write_bytes(b'\x5a' * 0x200000)
    board.write_text(''.join(
        line + '\n' for line in (ROOT / 'emulator/cdj2000-gui.hw').read_text().splitlines()
        if '/cfi@0/' in line and '/file' not in line)
        + f'/core/bfin_ebiu_amc/cfi@0/file "{flash.as_posix()}" "ro"\n')
    base = {k: v for k, v in os.environ.items() if not k.startswith('BFIN_')}
    done = subprocess.run(
        [str(sim), '--model', 'bf531', '--environment', 'operating', '--memory-region', '0,64M',
         '--hw-board-file', str(board), str(elf)], capture_output=True, text=True, timeout=30,
        env=base | {'BFIN_TIME_BASE': 'insn', 'BFIN_CFI_DUMP': str(dump)} | env)
    return done.returncode, done.stderr, dump.read_bytes() if dump.is_file() else b''


def test_off_an_operation_is_instant(tmp_path):
    status, err, flash = run(tmp_path, ERASE + READ.format(1) + ' DBGAL(R1, 0xffff);'
                             + PROGRAM + READ.format(1) + ' DBGAL(R1, 0x1200);')
    assert status == 0, err
    assert flash[SECTOR:SECTOR + 0x10000] == b'\x00\x12' + b'\xff' * 0xFFFE
    assert flash[:SECTOR] == b'\x5a' * SECTOR


def test_a_timed_erase_answers_with_its_status(tmp_path):
    # DQ7 low, DQ6 toggling, DQ3 high; a command meanwhile is lost; then 0xffff.
    status, err, flash = run(
        tmp_path, ERASE + READ.format(1) + ' DBGAL(R1, 0x48);' + READ.format(1)
        + ' DBGAL(R1, 0x08);' + PROGRAM + '''
wait:''' + READ.format(1) + ''' CC = BITTST(R1, 7); IF !CC JUMP wait;
 DBGAL(R1, 0xffff);''', BFIN_CFI_ERASE_MS='1')
    assert status == 0, err
    assert flash[SECTOR:SECTOR + 0x10000] == b'\xff' * 0x10000


def test_a_failed_erase_sets_dq5_until_a_reset(tmp_path):
    status, err, flash = run(
        tmp_path, ERASE + READ.format(1) + ' DBGAL(R1, 0x68);'
        + ' R0 = 0xF0 (Z); W[P2] = R0;' + READ.format(1) + ' DBGAL(R1, 0);',
        BFIN_CFI_ERASE_FAIL='dq5')
    assert status == 0, err
    assert flash[SECTOR:SECTOR + 0x10000] == bytes(0x10000)


def test_a_hung_program_ignores_the_reset(tmp_path):
    status, err, flash = run(
        tmp_path, PROGRAM + READ.format(1) + ' DBGAL(R1, 0xc0);'
        + ' R0 = 0xF0 (Z); W[P2] = R0;' + READ.format(1) + ' DBGAL(R1, 0x80);',
        BFIN_CFI_PROGRAM_FAIL='hang')
    assert status == 0, err
    assert flash == b'\x5a' * 0x200000


@pytest.mark.parametrize('body,cut,left', [
    (ERASE, f'erase:{SECTOR + 0x8000}', bytes(0x10000)),
    (PROGRAM, f'program:{SECTOR}', b'\x50\x52' + b'\x5a' * 0xFFFE),
])
def test_a_power_cut_ends_the_run_and_keeps_the_flash(tmp_path, body, cut, left):
    status, err, flash = run(tmp_path, body + ' R0 = 0; DBGAL(R0, 1);', BFIN_CFI_CUT=cut)
    assert status == 0 and 'POWER CUT' in err
    assert flash == b'\x5a' * SECTOR + left + b'\x5a' * (0x200000 - SECTOR - 0x10000)


@pytest.mark.parametrize('name,value', [
    ('BFIN_CFI_ERASE_MS', '5s'), ('BFIN_CFI_ERASE_FAIL', 'yes'), ('BFIN_CFI_CUT', 'erase')])
def test_a_typo_stops_the_run(tmp_path, name, value):
    status, err, _ = run(tmp_path, '', **{name: value})
    assert status == 1 and name in err
