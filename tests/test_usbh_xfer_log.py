"""CDJ_USB_XFER_LOG: one line per mass-storage command on the USB host (cdj2000_usbh.c).

qtest plays the Cente driver: it enumerates QEMU's usb-storage on the root
port, sets up a bulk OUT and a bulk IN pipe and runs a READ(10) and a TEST
UNIT READY and a READ(10) through the bulk-only transport (CBW, data, CSW);
the first command after the reset fails with a unit attention, as on a deck.  Each command
must give one line with its op, LBA range, bytes, status and the time the
read rate added, and the exit a line per task.  qtest has no CPU, so the task
is "-" and the PCs are 0; the guest side is shown by an emulator run
(RUNNING.md).  Build QEMU with scripts/build-qemu-sh4.sh first, or set CDJ_QEMU.
"""

from __future__ import annotations

import os
import re
import struct
import subprocess

import pytest

from tests.test_media_read_rate import binary
from tests.test_usbh_hub import CFIFO, CFIFOCTR, CFIFOSEL, HIGH, USBH, Host, devadd

PIPESEL, PIPECFG, PIPEMAXP, PIPE1CTR, PIPE2CTR = 0x64, 0x68, 0x6C, 0x70, 0x72
BULK, SHTNAK, OUT = 0x4000, 0x0080, 0x0010


def pattern(length: int) -> bytes:
    return bytes((i * 13 + (i >> 9)) & 0xFF for i in range(length))


def run(tmp_path, extra: dict[str, str]) -> tuple[list[bytes], str]:
    """TEST UNIT READY, then READ(10) of 2 blocks at LBA 3; (replies, stderr)."""
    if not binary().is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    bios = tmp_path / "dummy.bin"
    bios.write_bytes(bytes(16))
    stick = tmp_path / "stick.img"
    stick.write_bytes(pattern(1 << 20))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CDJ_", "BFIN_"))}
    env.update(extra)
    log = tmp_path / "qemu.log"
    proc = subprocess.Popen(
        [str(binary()), "-M", "cdj2000-main", "-bios", str(bios), "-nodefaults",
         "-display", "none", "-accel", "qtest", "-qtest", "stdio", "-qtest-log", os.devnull,
         "-drive", f"if=none,id=stick,format=raw,file={stick}",
         "-device", "usb-storage,drive=stick,removable=on,bus=usb-bus.0,port=1"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log.open("w"), env=env,
        bufsize=0)
    host = Host(proc)
    replies = []
    try:
        assert host.power_up() == 3
        route = devadd(HIGH)
        assert host.control(0, route, 0x00, 5, 1) == b""        # SET_ADDRESS 1
        assert host.control(1, route, 0x00, 9, 1) == b""        # SET_CONFIGURATION
        for pipe, cfg in ((1, BULK | SHTNAK | 1), (2, BULK | OUT | 2)):
            host.w(PIPESEL, pipe)
            host.w(PIPECFG, cfg)
            host.w(PIPEMAXP, 1 << 12 | 512)
        for tag, length, cb in ((1, 0, bytes(10)),
                                (2, 1024, bytes([0x28, 0, 0, 0, 0, 3, 0, 0, 2, 0]))):
            cbw = struct.pack("<4sIIBBB16s", b"USBC", tag, length, 0x80, 0, 10, cb)
            host.w(CFIFOSEL, 2)
            for byte in cbw:
                host.command(f"writeb {USBH + CFIFO:#x} {byte:#x}")
            host.w(CFIFOCTR, 0x8000)                            # BVAL
            host.w(PIPE2CTR, 1)                                 # PID BUF
            host.step()
            host.w(CFIFOSEL, 1)
            host.w(PIPE1CTR, 1)
            data = b""
            while len(data) < length + 13:
                host.step()
                count = host.r(CFIFOCTR) & 0xFFF
                assert count, "no IN data after %d bytes" % len(data)
                data += bytes(int(host.command(f"readb {USBH + CFIFO:#x}"), 16)
                              for _ in range(count))
            replies.append(data)
        proc.terminate()
        proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()
    return replies, log.read_text()


def test_each_command_and_the_task_table(tmp_path):
    replies, text = run(tmp_path, {"CDJ_USB_XFER_LOG": "1", "CDJ_USB_READ_BPS": "512000"})
    assert replies[1][:1024] == pattern(1 << 20)[3 * 512:5 * 512]
    for reply, tag in zip(replies, (1, 2)):
        assert reply[-13:-9] == b"USBS" and reply[-9:-5] == struct.pack("<I", tag)
    lines = [ln for ln in text.splitlines() if ln.startswith("cdj2000-usb: xfer ")]
    assert len(lines) == 3, text
    # The unit attention: the CSW (13 bytes at 512000 B/s) and status 1.
    assert re.fullmatch(
        r"cdj2000-usb: xfer t=\d+\.\d{6}\.\.\d+\.\d{6} +[\d.]+ ms rate +0\.025 ms "
        r"TEST-UNIT-READY 0 B status 1 task - sp 00000000 pc 00000000 pr 00000000 calls -",
        lines[0]), lines[0]
    # Two 512-byte packets and the CSW: 2.025 ms.
    assert re.fullmatch(
        r"cdj2000-usb: xfer t=\d+\.\d{6}\.\.\d+\.\d{6} +[\d.]+ ms rate +2\.025 ms "
        r"READ\(10\) lba 0x3 x2 1024 B status 0 task - sp 00000000 pc 00000000 pr 00000000 calls -",
        lines[1]), lines[1]
    assert re.fullmatch(r"cdj2000-usb: xfer task - +2 commands +1024 B busy +[\d.]+ s "
                        r"rate +0\.002 s", lines[2]), lines[2]


def test_off_by_default(tmp_path):
    replies, text = run(tmp_path, {})
    assert replies[1][:1024] == pattern(1 << 20)[3 * 512:5 * 512]
    assert "cdj2000-usb: xfer" not in text
