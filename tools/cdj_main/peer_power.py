"""Switch an emulated deck off the way a power cut does, and on again.

    python -m tools.cdj_main.peer_power off   runs/x/b
    python -m tools.cdj_main.peer_power on    runs/x/b
    python -m tools.cdj_main.peer_power cycle runs/x/b --gap 20

A deck started by `cosim_scenario` (scripts/two-decks.sh does) leaves `boot_vm.pid` and `argv.json` in its output
directory.  `off` sends SIGKILL to that deck's whole process group (QEMU for MAIN, the GUI simulator, the
launcher): nothing runs any more, so no goodbye packet is sent, no TCP connection is closed by the guest (no FIN,
no RST), the frames just stop and a request the peer has half sent to its NFS or dbserver goes unanswered.  That is
what pulling the plug or the rear power switch does to the segment.  The hub sees a closed socket and the other
decks run on (with `--sync` they are not waited for).

`on` starts the same deck again: the same card image, the same `--link-mac`, the same ports and flags, from
a cold boot (the guest's RAM is gone, as it is on a real deck), in a new output directory `OUT-on1`, `OUT-on2`,
... and waits until the deck has announced itself on the hub again.  It reports the player number the deck
had before and the one it takes now (the others' tables still hold the old entry for a while, as on the wire).
The environment of the original start (CDJ_QEMU, CDJ_WATCH ...) is the caller's to repeat.

Not modelled: the PHY link going down on the others' side (the hub keeps the other decks' links up), and the
real boot time of a deck (the emulator boots at the speed it runs, about 0.6x on a loaded host).
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from tools.cdj_main import link_hub

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
# what a manual restart drops: the scenario's own steps
DROP = {"--stop-after", "--then", "--before", "--load2-row", "--track-row", "--root-row", "--playlist-row",
        "--library-settle", "--load-timeout", "--play-seconds", "--out", "--wall"}
DROP_FLAGS = {"--no-play", "--keep", "--manual"}


# ------------------------------------------------------------ pure parts --
def restart_argv(argv: list[str], out: str) -> list[str]:
    """The cosim_scenario arguments that start the same deck again, empty-handed: ARGV without the scenario's
    steps, with a new OUT, and `--manual --keep`."""
    kept, skip = [], False
    for item in argv:
        if skip:
            skip = False
            continue
        name = item.split("=", 1)[0]
        if name in DROP:
            skip = "=" not in item
            continue
        if item in DROP_FLAGS:
            continue
        kept.append(item)
    return kept + ["--out", out, "--manual", "--keep"]


def hub_and_mac(argv: list[str]) -> tuple[Path | None, str | None]:
    """The hub's directory and the deck's MAC, as the deck was told them in its --boot-arg flags."""
    text = " ".join(argv)
    sock = re.search(r"--link-hub=(?:sync:)?unix:(\S+?)/hub\.sock", text)
    mac = re.search(r"--link-mac=([0-9a-fA-F:]{17})", text)
    return (Path(sock.group(1)) if sock else None), (mac.group(1).lower() if mac else None)


def announcements(frames: list[tuple[float, bytes]], mac: str) -> list[tuple[float, int]]:
    """(stamp, player number) of every Pro DJ Link keep-alive MAC sent, in FRAMES (link_hub.read_pcap)."""
    want = bytes.fromhex(mac.replace(":", ""))
    found = []
    for stamp, frame in frames:
        if frame[6:12] == want:
            kind = link_hub.describe(frame)
            if kind.get("port") == 50000 and kind.get("type") == 0x06 and "player" in kind:
                found.append((stamp, kind["player"]))
    return found


def next_out(out: Path) -> Path:
    n = 1
    while Path(f"{out}-on{n}").exists():
        n += 1
    return Path(f"{out}-on{n}")


# ----------------------------------------------------------------- effects --
def ports_free(port: int) -> bool:
    for p in range(port, port + 6):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", p)) == 0:
                return False
    return True


def power_off(out: Path, pid: int | None = None, wait: float = 30) -> dict:
    if pid is None:
        pid = int((out / "boot_vm.pid").read_text())
        # the file outlives the deck, and pids are used again: never kill a group that is not a deck's
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        if command.strip() and "boot_vm" not in command:
            raise SystemExit(f"peer_power: {out} was off already; pid {pid} is now: {command.strip()[:80]}")
    argv = json.loads((out / "argv.json").read_text())["argv"] if (out / "argv.json").exists() else []
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else None
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)      # boot_vm leads its own session: its group is the deck
    except ProcessLookupError:
        pass
    end = time.time() + wait
    while time.time() < end:
        try:
            os.waitpid(pid, os.WNOHANG)                 # a child of ours stays a zombie until reaped
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except OSError:
            if port is None or ports_free(port):
                break
        time.sleep(0.2)
    else:
        raise SystemExit(f"peer_power: {pid} or its ports are still there after {wait} s")
    err = out / "qemu.err"
    census = re.findall(r"cdj2000-cosim: t=([\d.]+)", err.read_text(errors="replace")[-1 << 18:]) if err.exists() else []
    record = {"event": "power-off", "pid": pid, "wall": time.time(), "guest_t": float(census[-1]) if census else None}
    (out / "power-off.json").write_text(json.dumps(record) + "\n")
    return record


def power_on(out: Path, wait: float = 600) -> dict:
    spec = json.loads((out / "argv.json").read_text())
    new = next_out(out)
    hub, mac = hub_and_mac(spec["argv"])
    before = link_hub.read_pcap(hub / "link.pcap") if hub and (hub / "link.pcap").exists() else []
    seen_before = announcements(before, mac) if mac else []
    cmd = [PY, "-m", "tools.cdj_main.cosim_scenario", *restart_argv(spec["argv"], str(new))]
    log = open(f"{new}.log", "w")
    proc = subprocess.Popen(cmd, cwd=spec["cwd"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    record = {"event": "power-on", "out": str(new), "launcher_pid": proc.pid, "wall": time.time(),
              "player_before": seen_before[-1][1] if seen_before else None, "announced": None}
    end = time.time() + wait
    while time.time() < end and proc.poll() is None and hub and mac:
        time.sleep(2)
        try:
            now = announcements(link_hub.read_pcap(hub / "link.pcap"), mac)
        except (OSError, SystemExit):
            continue
        if len(now) > len(seen_before):
            record["announced"] = {"guest_s": now[len(seen_before)][0], "player": now[-1][1]}
            break
    record["same_player"] = (record["announced"] and record["player_before"] is not None
                             and record["announced"]["player"] == record["player_before"])
    (new.parent / f"{new.name}-power-on.json").write_text(json.dumps(record) + "\n")
    return record


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=("off", "on", "cycle"))
    p.add_argument("out", type=Path, help="the deck's cosim_scenario output directory")
    p.add_argument("--pid", type=int, help="off: the launcher's pid when the directory has no boot_vm.pid")
    p.add_argument("--gap", type=float, default=20, help="cycle: wall seconds the deck stays off")
    p.add_argument("--wait", type=float, default=600, help="on: wall seconds to wait for the announcement")
    args = p.parse_args(argv)
    if args.command in ("off", "cycle"):
        print(json.dumps(power_off(args.out, args.pid)), flush=True)
    if args.command == "cycle":
        time.sleep(args.gap)
    if args.command in ("on", "cycle"):
        print(json.dumps(power_on(args.out, args.wait)), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
