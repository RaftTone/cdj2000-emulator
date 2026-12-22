"""Accept or refuse an emulator build: stock firmware through a few scenarios, one line each.

    python -m tools.cdj_main.regress --out runs/regress/NAME                  # one deck: sd, usb, update
    python -m tools.cdj_main.regress --out runs/regress/NAME-link --only link # two decks at once, twice the load

CDJ_QEMU and CDJ_BFIN_SIM pick the build (defaults: build/qemu, bin/cdj-run).  Exit code 0: every line says PASS;
1: a line says FAIL; 2: something a run needs is missing or
its ports are taken, nothing was started.

The card is cue_fixture's: synthetic tracks with noise in them, different at every sample, so a stretch of the DAC
tap (CDJ_DSP_PCM_TAP, the real DSP program on CDJ_DSP_CORE=c6727) names the place in the track it was played from.

  sd      boot-sd   the SD card's library comes up
          wav       PLAY: the DAC gets the file's samples bit for bit, in one piece
          cue       pause and go on where it stopped; CUE and PLAY from sample 0; HOT CUE B called from the card and
                    pressed twice, from B's sample
          loop      4-BEAT LOOP at 120 BPM: every turn the same samples and the same length to the sample
  usb     boot-usb  the same library from a USB stick
          mp3       a 320 kbit/s MP3 against ffmpeg's decode
  update  update    RELOOP and USB held at power-on, a newer C2KMAIN.UPD on the stick: the updater erases the
                    application area and nothing below it.  Stopped there; programming takes minutes and has its own
                    recipe in RUNNING.md
  link    link      deck A plays its WAV, deck B loads A's track over LINK and plays it bit for bit

OUT/results.json has the numbers behind the lines, to hold one build against another.  A run that passes leaves only
that; one that fails, or --keep, leaves everything.
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

from tools.cdj_main import cue_fixture, make_upd, peer_power
from tools.paths import BFIN_SIM, FIRMWARE, PACKETS, REPO_ROOT as ROOT

PY = sys.executable
RATE = 44100
HOT_B = 16 * RATE                       # bar 9 at 120 BPM
LOOP = 2 * RATE                         # four beats at 120 BPM
MP3_SNR_DB = 90                         # measured on stock 4.33: 95.0 to 95.8; a wrong place in the track is about 2
SPEC = {"playlist": "Regress", "tracks": [
    {"title": "WAV 120", "bpm": 120.0, "first_downbeat": 0.0, "bars": 24, "key": "Am", "noise": 0.1,
     "hot_cues": [5, 9]},
    {"title": "MP3 120", "bpm": 120.0, "first_downbeat": 0.0, "bars": 24, "key": "Am", "noise": 0.1, "mp3": 320}]}
FRAME = 588                             # a CD frame, the deck's time unit; a paused deck repeats 13 of them
# after 8 s of play: pause, play, CUE, play, CUE, REC/CALL held + B (calls it from the card), B, B, 4-BEAT LOOP, RELOOP/EXIT
KEYS = "16.0:2,16.0:3,16.1:2,16.0:3,16.1:2,dn18.0:0.4,16.6:0.6,up18.0:3,16.6:4,16.6:4,17.1:9,16.2:3"


# ------------------------------------------------------------ pure parts --
def frames(path: Path) -> np.ndarray:
    """A 16-bit stereo WAV as one 32-bit word a frame."""
    with wave.open(str(path)) as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (2, 2, RATE):
            raise ValueError(f"{path}: not 44.1 kHz 16-bit stereo")
        return np.frombuffer(w.readframes(w.getnframes()), "<u4")


def exact_runs(tap: np.ndarray, ref: np.ndarray, shortest: int = 441) -> list[tuple[int, int, int]]:
    """(tap frame, track frame, frames) of every stretch of TAP that is REF bit for bit, SHORTEST frames or more."""
    if len(tap) < 2:
        return []

    def pairs(x):                       # two frames of the noise name a place in the track
        return x[:-1].astype(np.uint64) << np.uint64(32) | x[1:]
    keys, wanted = pairs(ref), pairs(tap)
    order = np.argsort(keys, kind="stable")
    where = order[np.minimum(np.searchsorted(keys[order], wanted), len(order) - 1)]
    hit = (keys[where] == wanted) & (wanted != 0)
    shift = np.where(hit, where - np.arange(len(where)), np.iinfo(np.int64).min)
    edges = np.flatnonzero(np.diff(shift)) + 1
    starts, ends = np.concatenate(([0], edges)), np.concatenate((edges, [len(shift)]))
    return [(int(a), int(a + shift[a]), int(b - a + 1)) for a, b in zip(starts, ends)
            if hit[a] and b - a + 1 >= shortest]


def loop_turns(runs: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """The turns of a loop: the longest row of runs that start at one track frame, the next within 4 ms (the DSP
    blends OUT into IN, 85 samples on stock 4.33, and those are neither's)."""
    best, row = [], []
    for run in runs:
        if row and run[1] == row[-1][1] and run[0] - row[-1][0] - row[-1][2] <= 176 and run[2] >= RATE:
            row.append(run)
        else:
            row = [run]
        best = max(best, row, key=len)
    return best


def snr_db(tap: np.ndarray, ref: np.ndarray, at: int, seconds: int = 2) -> tuple[int, float]:
    """(how many frames later REF is, signal to difference in dB) of SECONDS of TAP from frame AT."""
    left = lambda x: x.view("<i2").reshape(-1, 2)[:, 0].astype(float)        # noqa: E731
    piece, whole = left(tap[at:at + seconds * RATE]), left(ref)
    size = 1 << int(np.ceil(np.log2(len(piece) + len(whole))))
    match = np.fft.irfft(np.fft.rfft(whole, size) * np.conj(np.fft.rfft(piece, size)), size)
    lag = int(np.argmax(match[:len(whole) - len(piece) + 1]))
    rest = np.mean((piece - whole[lag:lag + len(piece)]) ** 2)
    return lag - at, float(10 * np.log10(np.mean(piece ** 2) / max(rest, 1e-9)))


# ------------------------------------------------------------------ runs --
class Report:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def line(self, name: str, ok: bool, note: str, **numbers) -> bool:
        self.rows[name] = {"pass": bool(ok), "note": note, **numbers}
        print(f"{'PASS' if ok else 'FAIL'}  {name:9s} {note}", flush=True)
        return bool(ok)


def tap_env(path: Path) -> list[str]:
    return ["--env", "CDJ_DSP_CORE=c6727", "--env", f"CDJ_DSP_PCM_TAP={path.resolve()}"]


def cosim(out: Path, card: Path, port: int, *args: str) -> dict[str, tuple[bool, float, str]]:
    """One cosim_scenario; {step: (passed, guest seconds, note)}."""
    with open(f"{out}.out", "w") as log:
        subprocess.run([PY, "-m", "tools.cdj_main.cosim_scenario", "--card", str(card), "--out", str(out),
                        "--port", str(port), *tap_env(out / "dac.wav"), *args], cwd=ROOT, stdout=log, stderr=log)
    text = (out / "REPORT.md").read_text() if (out / "REPORT.md").exists() else ""
    return {m[1]: (m[2] == "ok", float(m[3]), m[4]) for m in re.finditer(
        r"^\| (\w+) \| (ok|FAIL) \| ([\d.]+) \| (.*) \|$", text, re.M)}


def library(report: Report, name: str, steps: dict) -> bool:
    ok, at, note = steps.get("library", (False, 0.0, "the run ended before the library"))
    return report.line(name, ok, f"library at {at:.1f} s of guest time" if ok else note, guest_s=at)


def played(out: Path, steps: dict) -> tuple[np.ndarray | None, str]:
    """The DAC tap, or None and why there is none to judge."""
    bad = [f"{n}: {s[2]}" for n, s in steps.items() if not s[0]]
    if bad or "time" not in steps:
        return None, "not reached (" + (bad[0] if bad else "the run ended early") + ")"
    return frames(out / "dac.wav"), ""


def sd(report: Report, out: Path, card: Path, port: int) -> None:
    ref = frames(next((card.parent / "stick").rglob("*.wav")))
    steps = cosim(out, card, port, "--root-row", "4", "--play-seconds", "8", "--then", KEYS)
    library(report, "boot-sd", steps)
    tap, why = played(out, steps)
    if tap is None:
        for name in ("wav", "cue", "loop"):
            report.line(name, False, why)
        return
    runs = exact_runs(tap, ref)
    first = runs[0] if runs else (0, 0, 0)
    stop = first[1] + first[2]
    long = [r for r in runs if r[2] >= RATE]                # not a pause's stutter
    # the first stretch must end in the pause (back into the track), not in a lost or wrong sample (further on)
    report.line("wav", first[1] < RATE // 10 and first[2] >= 7 * RATE and len(runs) > 1 and runs[1][1] < stop,
                f"{first[2]} samples bit for bit from sample {first[1]} on", runs=long)
    turns = loop_turns(runs)
    starts = [r[1] for r in long if not turns or r[0] < turns[0][0]]
    report.line("cue", len(starts) >= 5 and 0 <= stop - starts[1] <= 13 * FRAME and starts[2] == 0
                and all(abs(at - HOT_B) <= FRAME for at in starts[3:5]),
                f"played from {starts}, wanted {stop} or up to 13 CD frames before, 0, {HOT_B}, {HOT_B}")
    lengths = [b[0] - a[0] for a, b in zip(turns, turns[1:])]
    report.line("loop", len(lengths) >= 2 and len(set(lengths)) == 1 and abs(lengths[0] - LOOP) <= FRAME,
                f"{len(turns)} turns, lengths {lengths}, wanted {LOOP} within a CD frame", turns=turns)


def usb(report: Report, out: Path, card: Path, port: int) -> None:
    decoded = out.parent / "mp3.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(next((card.parent / "stick").rglob("*.mp3"))),
                    "-c:a", "pcm_s16le", str(decoded)], check=True)
    steps = cosim(out, card, port, "--usb", "--root-row", "4", "--track-row", "1", "--play-seconds", "10")
    library(report, "boot-usb", steps)
    tap, why = played(out, steps)
    if tap is None:
        report.line("mp3", False, why)
        return
    ref = frames(decoded)
    sound = np.flatnonzero(tap)
    begin = int(sound[0]) if len(sound) else 0
    places = [snr_db(tap, ref, begin + s * RATE) for s in (1, 4, 7)] if len(tap) > begin + 9 * RATE else []
    report.line("mp3", bool(places) and len({lag for lag, _ in places}) == 1 and min(p[1] for p in places) >= MP3_SNR_DB,
                "against ffmpeg: " + (", ".join(f"{db:.1f} dB" for _, db in places) or "too short")
                + (" at one offset" if len({lag for lag, _ in places}) == 1 else f", offsets {[p[0] for p in places]}"),
                places=places)


def update(report: Report, out: Path, port: int, timeout: float = 600) -> None:
    if taken := busy(port):             # somebody came since the start: nobody shares a run's directory and ports
        report.line("update", False, f"ports in use: {taken}")
        return
    stick = out / "stick"
    stick.mkdir(parents=True)
    make_upd.main([str(FIRMWARE / "main-firmware.bin"), str(stick / "C2KMAIN.UPD"), "--version", "4.35"])
    subprocess.run([PY, "-m", "tools.cdj_main.make_sd_image", str(stick), str(out / "card.img"), "--size", "64M"],
                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    temp = ROOT / f"runs/tmp-{port}"
    temp.mkdir(parents=True, exist_ok=True)
    log = temp / f"vm-main-{port}.log"
    log.unlink(missing_ok=True)
    env = dict(os.environ, CDJ_LINK_PORT=str(port), CDJ_INPUT_PORT=str(port + 4), CDJ_DEBUG_CONSOLE="1",
               CDJ_COSIM_CENSUS="1", TEMP=str(temp), TMPDIR=str(temp))
    with open(out / "boot_vm.out", "w") as sink:
        proc = subprocess.Popen(
            [PY, "-m", "tools.cdj_main.boot_vm", "--cosim", "--no-peer", "--usb-stick", str(out / "card.img"),
             "--hold-key", "reloop", "--hold-key", "usb", "--seconds", str(int(timeout)),
             "--frames", str(out / "frames"), "--frame-every", "5", "--stderr", str(out / "qemu.err"),
             "--qemu-arg=-trace", "--qemu-arg=pflash_sector_erase_start"],
            cwd=ROOT, env=env, stdout=sink, stderr=sink, start_new_session=True)
    erased: list[int] = []
    end = time.time() + timeout
    try:
        while time.time() < end and proc.poll() is None and len(erased) < 3:
            time.sleep(2)
            text = "".join(p.read_text(errors="replace") for p in (log, out / "qemu.err") if p.exists())
            # above 0x3e0000 are the deck's settings, which any start may erase
            erased = [at for at in (int(x, 16) for x in re.findall(r"sector erase at: 0x([0-9a-fA-F]+)", text))
                      if at < 0x3e0000]
    finally:
        os.killpg(proc.pid, signal.SIGINT)
        try:
            proc.wait(timeout=40)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
    report.line("update", erased[:3] == [0x40000, 0x50000, 0x60000],
                f"{len(erased)} sectors erased from {erased[0]:#x} on" if erased else "the updater never erased the application",
                erased=erased)


def link(report: Report, card: Path, port: int) -> Path:
    out = Path("runs/rl")               # short: a unix socket under it (two-decks.sh)
    ref = frames(next((card.parent / "stick").rglob("*.wav")))
    # B: LINK, then ENTER on the first row four times: ARTIST, the artist, the album, the WAV
    env = dict(os.environ, ROOT_ROW="4", PLAYLIST_ROW="0", STOP_B="library", HUB_SECONDS="3600",
               THEN_B="link:12,17.0:8,17.0:8,17.0:8,17.0:12,16.0:6",
               ARGS_A=" ".join(tap_env(ROOT / out / "a.wav")), ARGS_B=" ".join(tap_env(ROOT / out / "b.wav")))
    (ROOT / out).mkdir(parents=True, exist_ok=True)
    for deck in ("a", "b"):
        (ROOT / out / f"{deck}.wav").unlink(missing_ok=True)        # an old run's tap must not pass for this one's
    with open(ROOT / out / "two-decks.out", "w") as sink:
        subprocess.run(["sh", "scripts/two-decks.sh", str(out), str(port), str(port + 50), str(card)], cwd=ROOT,
                       env=env, stdout=sink, stderr=sink)
    for deck in ("a", "b"):
        if (ROOT / out / deck / "boot_vm.pid").exists():
            try:
                peer_power.power_off(ROOT / out / deck)
            except SystemExit as error:                             # off already: the other deck still has to go
                print(error, file=sys.stderr)
    if (ROOT / out / "hub/hub.pid").exists():
        try:
            os.kill(int((ROOT / out / "hub/hub.pid").read_text()), signal.SIGTERM)
        except ProcessLookupError:
            pass
    best = {}
    for deck in ("a", "b"):
        tap = ROOT / out / f"{deck}.wav"
        runs = exact_runs(frames(tap), ref) if tap.exists() else []
        best[deck] = max(runs, key=lambda r: r[2], default=(0, 0, 0))
    report.line("link", best["a"][2] >= 7 * RATE and best["b"][2] >= 3 * RATE,
                f"bit for bit: deck A {best['a'][2]} samples from its card, deck B {best['b'][2]} over LINK", runs=best)
    return ROOT / out


def missing(only: list[str]) -> list[str]:
    qemu = Path(os.environ.get("CDJ_QEMU", ROOT / "build/qemu/build/qemu-system-sh4"))
    need = [qemu, BFIN_SIM, FIRMWARE / "main-firmware.bin", FIRMWARE / "gui-boot-memory.elf",
            FIRMWARE / "gui-flash-image.bin", PACKETS / "status-standalone.bin"]
    return [str(p) for p in need if not p.exists()] + ([] if shutil.which("ffmpeg") else ["ffmpeg"])


def busy(port: int) -> list[int]:
    """The ports of one deck, PORT..PORT+5, that something listens on: another run, whose runs/tmp-PORT is also ours."""
    taken = []
    for at in range(port, port + 6):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", at)) == 0:
                taken.append(at)
    return taken


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--only", default="sd,usb,update", help="which of sd, usb, update, link (default: the first three)")
    p.add_argument("--out", type=Path, required=True, help="a new directory")
    p.add_argument("--port", type=int, default=6480 + int(os.environ.get("CDJ_PORT_OFFSET", "0")),
                   help="takes PORT..PORT+5, link also PORT+50..PORT+55")
    p.add_argument("--keep", action="store_true", help="keep the card, the taps and the logs of a run that passed")
    args = p.parse_args(argv)
    only = args.only.split(",")
    if set(only) - {"sd", "usb", "update", "link"}:
        p.error("--only takes sd, usb, update, link")
    if lacking := missing(only):
        print("regress: missing " + ", ".join(lacking), file=sys.stderr)
        return 2
    if taken := busy(args.port) + (busy(args.port + 50) if "link" in only else []):
        print(f"regress: ports in use: {taken}; take others with --port", file=sys.stderr)
        return 2
    if args.out.exists():
        p.error(f"{args.out} exists; runs are never overwritten")
    out = args.out.resolve()
    out.mkdir(parents=True)
    os.environ.setdefault("CDJ_QEMU", str(ROOT / "build/qemu/build/qemu-system-sh4"))
    report, began = Report(), time.time()
    card = cue_fixture.build(cue_fixture.check_spec(SPEC), out / "card")
    linked = None
    if "sd" in only:
        sd(report, out / "sd", card, args.port)
    if "usb" in only:
        usb(report, out / "usb", card, args.port)
    if "update" in only:
        update(report, out / "update", args.port)
    if "link" in only:
        linked = link(report, card, args.port)
    ok = all(row["pass"] for row in report.rows.values())
    qemu, sha = Path(os.environ["CDJ_QEMU"]), lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    (out / "results.json").write_text(json.dumps(
        {"pass": ok, "wall_s": round(time.time() - began), "qemu": str(qemu), "qemu_sha256": sha(qemu),
         "simulator": str(BFIN_SIM), "simulator_sha256": sha(BFIN_SIM),
         "switches": {k: v for k, v in sorted(os.environ.items()) if k.startswith(("CDJ_", "BFIN_", "C66X_"))},
         "scenarios": report.rows}, indent=1) + "\n")
    print(f"{'PASS' if ok else 'FAIL'}  {sum(r['pass'] for r in report.rows.values())} of {len(report.rows)}, "
          f"{(time.time() - began) / 60:.0f} min, {out / 'results.json'}")
    if ok and not args.keep:
        for path in [p for p in out.iterdir() if p.name != "results.json"] + ([linked] if linked else []):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
