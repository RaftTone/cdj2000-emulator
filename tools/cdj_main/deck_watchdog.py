"""Is this deck healthy, is its GUI blocked, has MAIN stopped, or has the whole machine?

    python -m tools.cdj_main.deck_watchdog --out runs/x/a --port 7200 --hub runs/x/hub \\
        --mac 02:00:00:00:00:02 [--window 20] [--probe-key 19.4] [--json]

A real deck that "freezes" can be four different things, and a tester only sees "the screen is dead":

* running         the deck does what a deck does;
* gui_blocked     MAIN still works (link packets leave, the DSP is fed) but the screen is static and the
                  keys change nothing.  `where` says which side: MAIN's feed to the GUI board stopped
                  (the GUI records stand still: a MAIN task that serves the GUI is blocked) or the GUI board
                  itself stopped drawing while it is still fed;
* main_stopped    the machine runs but MAIN produces nothing: no link frames, no DSP traffic, no GUI records;
* machine_stopped QEMU is paused (a gdb client that left without `c`), does not answer, or nothing at all
                  moves, guest time included; `waiting_on_hub` marks the case where the deck only waits for
                  another deck's promise in a --sync hub (a stalled peer, not this deck);
* dead            the QEMU process is gone.

Only signals the emulator already has are used, so it works on stock 4.33 and on a mod build alike:
the co-simulation census in qemu.err (MAIN's guest time, the GUI's, the GUI records), the DSP event counter
in qemu.err, the GUI frame file, the frames of this deck in the hub's link.pcap, the HMP monitor (PORT+1) for
"running" or "paused" (boot_vm holds the one monitor connection while it runs, so a silent monitor
counts as stuck only when the gdb stub is silent too), and MAIN's pc over the gdb stub (PORT+3; each sample halts the guest for a few
milliseconds and detaches).  An optional key probe (`--probe-key`) presses one panel key and watches whether
the frame changes.

The verdict is one JSON object (`--json`, or `OUT/watchdog.json` always) and one summary line.  The exit status
is the verdict's number: 0 running, 1 gui_blocked, 2 main_stopped, 3 machine_stopped, 4 dead.
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
EXIT = {"running": 0, "gui_blocked": 1, "main_stopped": 2, "machine_stopped": 3, "dead": 4}
CENSUS = re.compile(r"cdj2000-cosim: t=([\d.]+) steps \d+ waits \d+ \([\d.]+ s of wall clock\) "
                    r"records (\d+) requests \d+ gui at t=([\d.]+)")
DSP = re.compile(r"cdj2000-dsp: .*#(\d+) t=([\d.]+)")
HUB_WAIT = re.compile(r"cdj2000-netsim: waited (\d+) s")
REG_PC = 16


# ---------------------------------------------------------------- parsers --
def parse_census(text: str) -> dict | None:
    """The last co-simulation census line: MAIN's and the GUI's guest time, the GUI records so far."""
    found = CENSUS.findall(text)
    if not found:
        return None
    main_t, records, gui_t = found[-1]
    return {"main_t": float(main_t), "records": int(records), "gui_t": float(gui_t)}


def parse_dsp(text: str) -> int | None:
    """The DSP model's running event number (control words and stream opens) at the end of TEXT."""
    found = DSP.findall(text)
    return int(found[-1][0]) if found else None


def pcap_frames_from(data: bytes, mac: bytes) -> int:
    """How many whole records in DATA (pcap records, no file header) were sent by MAC."""
    count, at = 0, 0
    while at + 16 <= len(data):
        size = struct.unpack_from("<I", data, at + 8)[0]
        if at + 16 + size > len(data):
            break
        count += data[at + 16 + 6:at + 16 + 12] == mac
        at += 16 + size
    return count


def tail(path: Path, size: int = 1 << 18) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- verdict --
def verdict(m: dict) -> dict:
    """The classification, from measurements only (no I/O).  M's keys, all over one window:

    alive, monitor ('running' / 'paused' / None = no answer), main_t0/1, gui_t0/1, records0/1, dsp0/1 (None when
    never seen), link_frames (None without a hub), pcs (sampled pc values), frame_changes (None without a frame
    file), probe (None, or {'key', 'reacted'}), hub_wait (the deck's stderr said it waits for the hub)."""
    def moved(a, b):
        return a is not None and b is not None and b > a

    why = []
    main_runs = moved(m.get("main_t0"), m.get("main_t1"))
    records = moved(m.get("records0"), m.get("records1"))
    dsp = moved(m.get("dsp0"), m.get("dsp1"))
    link = bool(m.get("link_frames"))
    pcs = m.get("pcs") or []
    pc_still = len(pcs) >= 3 and len(set(pcs)) == 1
    ticks = m.get("ticks") or []
    tick_flat = len(ticks) >= 3 and len(set(ticks)) == 1       # the RTOS tick does not count: interrupts are off
    main_output = link or dsp or records
    out = {"waiting_on_hub": bool(m.get("hub_wait"))}
    if not m.get("alive"):
        name = "dead"
        why.append("the QEMU process is gone")
    elif m.get("monitor") == "paused":
        name = "machine_stopped"
        why.append("the monitor says the VM is paused (a gdb client that left without c / D? "
                   "python -m tools.cdj_main.vm_resume PORT)")
    elif m.get("monitor") is None and not pcs:
        # a held monitor looks the same (boot_vm --frames keeps the one HMP connection): the gdb stub decides
        name = "machine_stopped"
        why.append("neither QEMU's monitor nor its gdb stub answers: its main loop is stuck")
    elif not main_runs and not moved(m.get("gui_t0"), m.get("gui_t1")) and not main_output \
            and (not pcs or pc_still):
        name = "machine_stopped"
        why.append("guest time, link frames, DSP events and GUI records all stand still")
        if m.get("hub_wait"):
            why.append("the deck waits for another deck's promise in the --sync hub: look at the other deck")
    elif not main_output and (pc_still or tick_flat or not pcs):
        name = "main_stopped"
        why.append("guest time runs but MAIN sends no link frame, no DSP traffic and no GUI record")
        if pc_still:
            why.append(f"MAIN's pc is {pcs[0]:#x} in all {len(pcs)} samples")
        if tick_flat:
            why.append(f"the RTOS tick stays {ticks[0]:#x} in all {len(ticks)} samples")
    else:
        static = m.get("frame_changes") == 0
        probe = m.get("probe")
        out["where"] = None
        if static and probe is not None and not probe["reacted"]:
            name = "gui_blocked"
            why.append(f"the frame is static and key {probe['key']} changed nothing")
        elif static and probe is None and not records:
            name = "gui_blocked"
            why.append("the frame is static and MAIN sends the GUI no records (not confirmed by a key probe)")
        else:
            name = "running"
            if static:
                why.append("the frame is static but records flow" + (" and the probe key worked" if probe else
                                                                       " (a paused deck looks like this; use --probe-key)"))
        if name == "gui_blocked":
            out["where"] = ("main_feed: the GUI records stand still, MAIN's link / DSP output goes on" if not records
                            else "gui_board: records still reach the GUI, it does not draw")
    out.update(verdict=name, exit=EXIT[name], why=why)
    return out


def summary_line(port, m: dict, v: dict) -> str:
    def delta(a, b):
        return "n/a" if a is None or b is None else f"{b - a:+g}"
    probe = m.get("probe")
    return (f"deck:{port} {v['verdict'].upper()}"
            + (f" ({v['where'].split(':')[0]})" if v.get("where") else "")
            + f" | guest t {delta(m.get('main_t0'), m.get('main_t1'))} s, gui t {delta(m.get('gui_t0'), m.get('gui_t1'))} s"
            + f", records {delta(m.get('records0'), m.get('records1'))}, dsp {delta(m.get('dsp0'), m.get('dsp1'))}"
            + f", link frames {m.get('link_frames', 'n/a')}, frame changes {m.get('frame_changes', 'n/a')}"
            + (f", probe {probe['key']} {'reacted' if probe['reacted'] else 'NO reaction'}" if probe else "")
            + f", monitor {m.get('monitor')}, pcs {len(set(m.get('pcs') or []))} distinct of {len(m.get('pcs') or [])}")


# ------------------------------------------------------------- collectors --
def monitor_status(port: int, timeout: float = 4.0) -> str | None:
    """'running' / 'paused' from HMP `info status` on PORT+1, None when it does not answer."""
    try:
        with socket.create_connection(("127.0.0.1", port + 1), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"info status\n")
            text, end = "", time.time() + timeout
            while time.time() < end and "VM status" not in text:
                text += s.recv(4096).decode("ascii", "replace")
    except (OSError, socket.timeout):
        return None
    found = re.search(r"VM status: (\w+)", text)
    return found.group(1) if found else None


def sample_pc(port: int, tick_word: int | None = None) -> tuple[int | None, int | None]:
    """(MAIN's pc, the word at TICK_WORD): the guest halted for one `g` and one `m` packet, then detached."""
    from tools.cdj_main.gdbprobe import Rsp
    try:
        with Rsp(port + 3, timeout=3.0) as stub:      # connecting halts the guest; the exit detaches it
            regs = stub.regs()
            return (regs[REG_PC] if len(regs) > REG_PC else None,
                    stub.word(tick_word) if tick_word is not None else None)
    except (OSError, socket.timeout):
        return None, None


def frame_hash(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return None


def pid_alive(out: Path) -> bool | None:
    try:
        os.kill(int((out / "boot_vm.pid").read_text()), 0)
        return True
    except (OSError, ValueError):
        return None if not (out / "boot_vm.pid").exists() else False


def press(port: int, key: str) -> None:
    subprocess.run([PY, "-m", "tools.cdj_main.panel_control", "--port", str(port + 4), "press", key,
                    "--hold-ms", "100"], cwd=ROOT, capture_output=True, timeout=20)


def collect(args) -> dict:
    out, port = Path(args.out), args.port
    frame = Path(args.frame) if args.frame else ROOT / f"runs/tmp-{port}/vm-frame-{port}.ppm"
    err = out / "qemu.err"
    mac = bytes.fromhex(args.mac.replace(":", "")) if args.mac else None
    pcap = Path(args.hub) / "link.pcap" if args.hub else None
    size0 = pcap.stat().st_size if pcap and pcap.exists() else None
    size_err = err.stat().st_size if err.exists() else 0
    first_text = tail(err)
    c0, d0 = parse_census(first_text), parse_dsp(first_text)
    hashes, pcs, ticks = [frame_hash(frame)], [], []
    start = time.time()
    steps = max(args.pc_samples, 1)
    next_pc = 0
    while time.time() - start < args.window:
        time.sleep(1.0)
        hashes.append(frame_hash(frame))
        if args.pc_samples and time.time() - start >= next_pc * args.window / steps:
            next_pc += 1
            pc, tick = sample_pc(port, args.tick_word)
            if pc is not None:
                pcs.append(pc)
            if tick is not None:
                ticks.append(tick)
    text = tail(err)
    c1, d1 = parse_census(text), parse_dsp(text)
    try:
        with open(err, "rb") as f:               # only what the window added: an old wait is not news
            f.seek(size_err)
            waits = HUB_WAIT.findall(f.read().decode("utf-8", "replace"))
    except OSError:
        waits = []
    link = None
    if pcap and mac and size0 is not None:
        with open(pcap, "rb") as f:
            f.seek(size0)
            link = pcap_frames_from(f.read(), mac)
    known = [h for h in hashes if h]
    mon = monitor_status(port)
    alive = pid_alive(out)
    m = {"alive": mon is not None if alive is None else alive, "monitor": mon,
         "main_t0": c0 and c0["main_t"], "main_t1": c1 and c1["main_t"],
         "gui_t0": c0 and c0["gui_t"], "gui_t1": c1 and c1["gui_t"],
         "records0": c0 and c0["records"], "records1": c1 and c1["records"], "dsp0": d0, "dsp1": d1,
         "link_frames": link, "pcs": pcs, "ticks": ticks, "hub_wait": bool(waits), "window_s": round(time.time() - start, 1),
         "frame_changes": (sum(a != b for a, b in zip(known, known[1:])) if len(known) > 1 else None),
         "probe": None}
    if args.probe_key and (m["monitor"] == "running" or (m["monitor"] is None and pcs)):
        before = frame_hash(frame)
        press(port, args.probe_key)
        reacted, end = False, time.time() + args.probe_wait
        while time.time() < end and not reacted:
            time.sleep(0.5)
            reacted = frame_hash(frame) not in (None, before)
        m["probe"] = {"key": args.probe_key, "reacted": reacted}
        if reacted:
            press(port, args.probe_key)       # a toggle key: put it back
    return m


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, required=True, help="the deck's cosim_scenario output (qemu.err, boot_vm.pid)")
    p.add_argument("--port", type=int, required=True, help="the deck's CDJ_LINK_PORT (monitor PORT+1, gdb PORT+3)")
    p.add_argument("--hub", type=Path, help="the link_hub output directory (link.pcap)")
    p.add_argument("--mac", help="the deck's --link-mac, to count its frames in the hub's pcap")
    p.add_argument("--frame", type=Path, help="the GUI frame file (default runs/tmp-PORT/vm-frame-PORT.ppm)")
    p.add_argument("--window", type=float, default=20, help="wall seconds to watch (default 20)")
    p.add_argument("--pc-samples", type=int, default=5, help="MAIN pc samples over gdb (0 = none)")
    p.add_argument("--tick-word", type=lambda x: int(x, 0), metavar="ADDR",
                   help="the RTOS tick counter's address, read with each pc sample (4.33 and the mod: 0x04FC45EC); "
                        "a tick that stands still while the machine runs means MAIN has stopped")
    p.add_argument("--probe-key", metavar="KEY", help="press this panel key once the window is over and watch the "
                   "frame (a harmless toggle such as 19.4, TIME / AUTO CUE; pressed again to put it back)")
    p.add_argument("--probe-wait", type=float, default=8, help="wall seconds the frame gets to react")
    p.add_argument("--json", action="store_true", help="print the JSON object instead of the summary line")
    args = p.parse_args(argv)
    m = collect(args)
    v = verdict(m)
    record = {**v, "port": args.port, "metrics": m, "summary": summary_line(args.port, m, v)}
    (args.out / "watchdog.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record) if args.json else record["summary"])
    return v["exit"]


if __name__ == "__main__":
    raise SystemExit(main())
