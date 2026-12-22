"""CDJ_COSIM_DROP_REQUESTS_FROM_S: the GUI to MAIN direction of the link is cut, against a GUI made of a socket."""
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


@pytest.mark.parametrize("drop,arrived", [(None, 3), ("0.5", 1), ("0", 0)])
def test_requests_from_that_second_on_never_arrive(tmp_path, drop, arrived):
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    (tmp_path / "bios").write_bytes(b"\xfe\xaf\x09\x00")            # BRA .; NOP
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CDJ_")}
    env |= {"CDJ_COSIM": str(port), "CDJ_COSIM_CENSUS": "1"}
    if drop is not None:
        env["CDJ_COSIM_DROP_REQUESTS_FROM_S"] = drop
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
    dropped = re.search(r"(\d+) requests dropped", text)
    assert (dropped and int(dropped[1])) == (None if drop is None else 3 - arrived)


def test_a_typo_stops_the_board(tmp_path):
    binary = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    if not binary.is_file():
        pytest.skip("build the CDJ QEMU board or set CDJ_QEMU")
    (tmp_path / "bios").write_bytes(bytes(16))
    done = subprocess.run([str(binary), "-M", "cdj2000-main", "-bios", str(tmp_path / "bios"), "-display", "none", "-S",
                           "-icount", "shift=2"], capture_output=True, text=True, timeout=20,
                          env=os.environ | {"CDJ_COSIM": "19999", "CDJ_COSIM_DROP_REQUESTS_FROM_S": "2s"})
    assert done.returncode == 1 and "CDJ_COSIM_DROP_REQUESTS_FROM_S" in done.stderr
