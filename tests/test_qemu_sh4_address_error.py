"""qemu-sh4-odd-fetch-address-error.patch: a jump to an odd address."""

import struct
import time

import pytest

from tests.test_qemu_sh4_irq_timer import machine

TARGET = 0xA0000021     # odd, in the ROM: its misaligned halfword is 0x0900
OUT = 0x04002000        # the handler stores EXPEVT, TEA and SPC here


def _jumping_rom():
    # VBR = 0x04000000, SR = MD with BL clear and IMASK 15, then JMP @R1 to
    # TARGET. The rest of the ROM is NOPs.
    code = [0xd003, 0x402e,      # MOV.L @(0x10),R0; LDC R0,VBR
            0xd003, 0x400e,      # MOV.L @(0x14),R0; LDC R0,SR
            0xd103, 0x412b,      # MOV.L @(0x18),R1; JMP @R1
            0x0009, 0x0009]      # NOP (delay slot); NOP
    rom = struct.pack('<8H3I', *code, 0x04000000, 0x400000f0, TARGET)
    return rom + struct.pack('<16H', *([0x0009] * 16))


def _recording_handler():
    # VBR + 0x100: OUT[0] = EXPEVT, OUT[1] = TEA, OUT[2] = SPC, then spin.
    code = [1, 0x6012,           # R1 = EXPEVT; MOV.L @R1,R0
            2, 0x2202,           # R2 = OUT;    MOV.L R0,@R2
            3, 0x6032, 0x1201,   # R3 = TEA;    MOV.L @R3,R0; MOV.L R0,@(4,R2)
            0x0042, 0x1202,      # STC SPC,R0;  MOV.L R0,@(8,R2)
            0xaffe, 0x0009,      # BRA .; NOP
            0x0009]
    pool = 2 * len(code)
    for index, word in enumerate(code):
        if word < 4:  # MOV.L @(disp,PC),R<n> of literal n
            pc = 2 * index
            code[index] = 0xd000 | (word << 8) | ((pool + 4 * (word - 1) - ((pc & ~3) + 4)) // 4)
    return struct.pack(f'<{len(code)}H3I', *code, 0xff000024, OUT, 0xff00000c)


def test_jump_to_odd_address_is_a_read_address_error():
    """EXPEVT 0x0e0 (read), with the address in TEA and SPC.  Unpatched QEMU
    fetched the misaligned halfword and ran it: here 0x0900, an illegal
    instruction (0x180); in the firmware's case a store (0x100)."""
    with machine(_jumping_rom()) as (request, execute):
        handler = _recording_handler()
        request(f'write 0x04000100 {len(handler)} 0x{handler.hex()}')
        execute('cont')
        deadline = time.monotonic() + 5
        while not request(f'readl {OUT:#x}'):
            if time.monotonic() > deadline:
                pytest.fail('the guest took no exception')
            time.sleep(.01)
        assert request(f'readl {OUT:#x}') == 0x0e0
        assert request(f'readl {OUT + 4:#x}') == TARGET
        assert request(f'readl {OUT + 8:#x}') == TARGET
