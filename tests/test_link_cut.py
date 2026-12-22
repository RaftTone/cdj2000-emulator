"""CDJ_LINK_CUT: what the GUI sends while the link is open is lost, against a GUI made of a socket."""
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECOND = 1_000_000_000


def message(kind, seconds, payload=b""):
    return b"CDJC" + struct.pack("<B3xQI", kind, int(seconds * SECOND), len(payload)) + payload


@pytest.mark.parametrize("cut,arrived", [(None, 3), ("0.5:0:requests", 1), ("0:0", 0), ("0.5:0.65", 2), ("0:0:records", 3)])
def test_requests_sent_into_a_cut_never_arrive(tmp_path, cut, arrived):
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    (tmp_path / "bios").write_bytes(b"\xfe\xaf\x09\x00")            # BRA .; NOP
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CDJ_")}
    env |= {"CDJ_COSIM": str(port), "CDJ_COSIM_CENSUS": "1"}
    if cut is not None:
        env["CDJ_LINK_CUT"] = cut
    log = tmp_path / "err"
    with log.open("w") as err:
        proc = subprocess.Popen([str(binary), "-M", "cdj2000-main", "-bios", str(tmp_path / "bios"), "-display",
                                 "none", "-serial", "null", "-monitor", "none", "-icount", "shift=2,sleep=off", "-S"],
                                stderr=err, env=env)
    try:
        for _ in range(100):
            if "listening" in log.read_text():
                break
            time.sleep(0.05)
        with socket.create_connection(("127.0.0.1", port), timeout=20) as gui:
            gui.sendall(message(4, 0) + b"".join(message(3, t, b"\0" * 64) for t in (0.1, 0.6, 0.7)) + message(1, 1.5))
            for _ in range(200):
                if "requests" in log.read_text():
                    break
                time.sleep(0.05)
    finally:
        proc.kill()
        proc.wait()
    text = log.read_text()
    assert int(re.search(r"requests (\d+)", text)[1]) == arrived
    lost = re.search(r"messages lost to CDJ_LINK_CUT (\d+)", text)
    assert (lost and int(lost[1])) == (None if cut is None else 3 - arrived)
