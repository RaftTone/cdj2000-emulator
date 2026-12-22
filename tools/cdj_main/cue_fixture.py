"""A rekordbox-style test card of synthetic tracks with a known grid, key and coloured cues.

    python -m tools.cdj_main.cue_fixture --out runs/cards/cuefix [--spec tracks.json]
    python -m tools.cdj_main.cue_fixture --print-spec > tracks.json

Nothing here needs rekordbox, a stick or (without `mp3`) ffmpeg, and nothing is third-party music.  For each track of the spec it writes
what a rekordbox 6 / 7 export of such a track holds:

* the audio, a 16-bit stereo WAV (or an MP3) whose beats are exact: a 55 Hz kick on every beat, a 1.5 kHz click on every downbeat,
  an 880 Hz tone on the first beat of every 8-bar phrase, silence before the first downbeat;
* `PIONEER/rekordbox/export.pdb` (rb_card's way: rekordbox-pdb's one-song export with its song deleted and ours added),
  with title, key, BPM and the playlist;
* `PIONEER/USBANLZ/Pnnn/NNNNNNNN/ANLZ0000.DAT` and `.EXT` in the folder the player computes from the file path
  (anlz_path.py): PPTH, PVBR, PQTZ (the grid, one entry per beat), PWAV, PWV2 and the cue lists in the `.DAT`; PPTH, PWV3
  and the cue lists in the `.EXT`.  The cue lists are anlz_cues.py's: hot cues A..H with their colour (code and RGB),
  memory cues with their colour id 0..8, loops (memory and hot) with their length in beats, comments.  Left out: the
  colour waveform (PWV5, PWV4), PQT2 and the `.2EX`; a deck that wants them falls back to the blue waveform.

and an SD card image of the tree (`OUT/card.img`, `OUT/stick/` is the tree), and `OUT/summary.txt` with every bar and
cue in seconds, so a frame can be held against it.  The same spec gives the same files, byte for byte.

A spec is JSON, `--print-spec` shows the built-in one:

    {"playlist": "Cue colours", "tracks": [{"title": "Cues 128 Am", "bpm": 128.0, "first_downbeat": 0.5, "bars": 48,
      "key": "Am",
      "hot_cues":    [9, {"bar": 13, "rgb": "FF0017", "comment": "red"}, {"bar": 17, "loop_beats": 4, "rgb": "FFE800"}],
      "memory_cues": [7, {"bar": 9, "beat": 2.5, "colour": "Pink"}, {"bar": 21, "colour": 3, "loop_beats": 2}]}]}

A cue is a bar (its first beat), `[bar, beat]` or an object with `bar`, `beat` (1 up to 5, fractional allowed; bars
and beats count from 1), `comment`, and `loop_beats` (a power of two: 4, 1, 0.5 ...) for a loop.  A memory cue's `colour` is a
name (none, Pink, Red, Orange, Yellow, Green, Aqua, Blue, Purple) or its id 0..8.  A hot cue's colour is `rgb`
("RRGGBB", default none) and `code` (0..62, default 0); the hot cues are A, B ... in list order, at most 8.
A track may have `noise` (0 up to 1, default 0): white noise of that amplitude, different left and right and the same
at every build, so that any few samples of the output say where in the track they are; and `mp3` (kbit/s, default a WAV),
which needs ffmpeg with libmp3lame and is only as reproducible as that encoder.

Credit: the spec, the grid arithmetic and the audio recipe are FilHouston's test stick builder
(scripts/media/make_test_stick.py in Stijn Jacobs' cdj-nxs2-qemu, GPL-2.0-or-later), which builds the stick through
baken and ffmpeg; this one writes the export itself so that the colours are exactly what we choose.  The ANLZ format is
Deep Symmetry's (see anlz_cues.py); the PDB editing is rekordbox-pdb's, as in rb_card.py.
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import copy
import json
import shutil
import struct
import subprocess
import sys
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
from rekordbox_pdb import Database
from rekordbox_pdb.edit import PdbEditor

from tools.cdj_main import anlz_cues
from tools.cdj_main.anlz_cues import MEMORY_COLOURS, Cue, anlz_file, tag
from tools.cdj_main.anlz_path import anlz_dir, free_stem
from tools.cdj_main.rb_card import BASE_PDB, CLEARED, REPO, delete_all_rows, image_size, safe

RATE = 44100
BEATS_PER_BAR = 4
PHRASE_BARS = 8
HOT_CUES = "ABCDEFGH"
ARTIST = "cue_fixture"
ALBUM = "Cue fixture"
ADDED = "2026-01-01"  # a fixed date: the PDB editor would write today's

DEFAULT_SPEC = {
    "playlist": "Cue colours",
    "tracks": [
        {"title": "Cues 128 Am", "bpm": 128.0, "first_downbeat": 0.5, "bars": 48, "key": "Am",
         # RGB values are ones real rekordbox exports carry with code 0; C is a synthetic code and RGB pair
         "hot_cues": [{"bar": 5, "rgb": "1AFF00"}, {"bar": 9, "rgb": "FF0017", "comment": "Red"},
                      {"bar": 13, "rgb": "FF7500", "code": 37},
                      {"bar": 17, "loop_beats": 4, "rgb": "FFE800"}, {"bar": 21, "rgb": "00C4FF"},
                      {"bar": 25, "loop_beats": 8, "rgb": "0000FF", "comment": "8-beat loop"},
                      29, {"bar": 33, "rgb": "4D00FF"}],
         "memory_cues": [{"bar": 7 + 2 * i, "colour": i, "comment": "Drop" if i == 8 else ""} for i in range(9)]
                        + [{"bar": 37, "loop_beats": 4, "colour": "Orange", "comment": "Loop"}]},
        {"title": "Cues 174 Fm", "bpm": 174.0, "first_downbeat": 0.0, "bars": 40, "key": "Fm",
         "hot_cues": [1, {"bar": 17, "beat": 2.5, "rgb": "00C4FF"}],
         "memory_cues": [{"bar": 9, "colour": "Pink"}, {"bar": 17, "colour": "Blue"},
                         {"bar": 25, "loop_beats": 0.5, "colour": "Aqua"}]},
        {"title": "No cues 100 C", "bpm": 100.0, "first_downbeat": 1.234, "bars": 24, "key": "C"},
    ],
}


class SpecError(ValueError):
    pass


def beat_time(track: dict, bar: float, beat: float = 1) -> float:
    """Seconds into the track of a bar and beat, both counted from 1 (FilHouston's make_test_stick.py)."""
    return track["first_downbeat"] + ((bar - 1) * BEATS_PER_BAR + (beat - 1)) * 60.0 / track["bpm"]


def track_length(track: dict) -> float:
    """Up to the end of the last bar, then one second more."""
    return beat_time(track, track["bars"] + 1) + 1.0


def ms(seconds: float) -> int:
    return int(round(seconds * 1000))


def _cue(track: dict, entry, kind: str) -> dict:
    cue = dict(entry) if isinstance(entry, dict) else {"bar": entry} if not isinstance(entry, (list, tuple)) \
        else dict(zip(("bar", "beat"), entry))
    where = "%s: %s %r" % (track["title"], kind, entry)
    bar, beat = cue.get("bar"), cue.get("beat", 1)
    if isinstance(bar, bool) or not isinstance(bar, int) or not 1 <= bar <= track["bars"]:
        raise SpecError("%s: bar must be a whole number from 1 to %d" % (where, track["bars"]))
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or not 1 <= beat < BEATS_PER_BAR + 1:
        raise SpecError("%s: beat must be from 1 up to %d" % (where, BEATS_PER_BAR + 1))
    out = {"bar": bar, "beat": beat, "comment": str(cue.get("comment", "")), "loop_beats": None}
    if cue.get("loop_beats") is not None:
        length = Fraction(cue["loop_beats"]).limit_denominator(64)
        num, den = length.numerator, length.denominator
        if length <= 0 or (num > 1 and den > 1) or (num & num - 1) or (den & den - 1):
            raise SpecError("%s: loop_beats must be a power of two (4, 1, 0.5 ...)" % where)
        out["loop_beats"] = (num, den)
    if kind == "memory":
        colour = cue.get("colour", 0)
        if isinstance(colour, str):
            names = [n.lower() for n in MEMORY_COLOURS]
            if colour.lower() not in names:
                raise SpecError("%s: colour %r is not one of %s" % (where, colour, ", ".join(MEMORY_COLOURS)))
            colour = names.index(colour.lower())
        if isinstance(colour, bool) or not isinstance(colour, int) or not 0 <= colour <= 8:
            raise SpecError("%s: colour must be a name or 0..8" % where)
        out["colour"] = colour
    else:
        rgb, code = str(cue.get("rgb", "000000")), cue.get("code", 0)
        try:
            rgb = bytes.fromhex(rgb)
        except ValueError:
            rgb = b""
        if len(rgb) != 3 or isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= 62:
            raise SpecError("%s: rgb must be RRGGBB and code 0..62" % where)
        out["colour"] = (code, *rgb)
    return out


def check_spec(spec: dict) -> dict:
    """A copy of SPEC with every value checked and defaults filled in; SpecError says what is wrong."""
    if not isinstance(spec, dict) or not isinstance(spec.get("tracks"), list) or not spec["tracks"]:
        raise SpecError("a spec is an object with a non-empty list of tracks")
    out = {"playlist": str(spec.get("playlist", DEFAULT_SPEC["playlist"])), "tracks": []}
    for i, raw in enumerate(spec["tracks"], start=1):
        if not isinstance(raw, dict) or not isinstance(raw.get("title"), str) or not raw["title"].strip():
            raise SpecError("track %d has no title" % i)
        track = {"title": raw["title"], "key": str(raw.get("key", ""))}
        for name, low, high in (("bpm", 40, 300), ("first_downbeat", 0, 60)):
            value = raw.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise SpecError("%s: %s must be a number from %g to %g" % (track["title"], name, low, high))
            track[name] = float(value)
        noise, mp3 = raw.get("noise", 0), raw.get("mp3")
        if isinstance(noise, bool) or not isinstance(noise, (int, float)) or not 0 <= noise <= 1:
            raise SpecError("%s: noise must be a number from 0 to 1" % track["title"])
        if mp3 not in (None, 128, 192, 256, 320):
            raise SpecError("%s: mp3 must be 128, 192, 256 or 320" % track["title"])
        track.update(noise=noise, mp3=mp3)
        bars = raw.get("bars")
        if isinstance(bars, bool) or not isinstance(bars, int) or bars < 1:
            raise SpecError("%s: bars must be a whole number from 1 up" % track["title"])
        track["bars"] = bars
        if len(raw.get("hot_cues", [])) > len(HOT_CUES):
            raise SpecError("%s: at most %d hot cues" % (track["title"], len(HOT_CUES)))
        for kind, key in (("hot", "hot_cues"), ("memory", "memory_cues")):
            if not isinstance(raw.get(key, []), list):
                raise SpecError("%s: %s must be a list" % (track["title"], key))
            track[key] = [_cue(track, entry, kind) for entry in raw.get(key, [])]
        out["tracks"].append(track)
    return out


def cues_of(track: dict) -> tuple[list[Cue], list[Cue]]:
    """(hot cues, memory cues) of a checked track as ANLZ cues, in milliseconds."""
    def one(spec: dict, hot: int) -> Cue:
        start = beat_time(track, spec["bar"], spec["beat"])
        cue = Cue(hot, ms(start), comment=spec["comment"])
        if spec["loop_beats"]:
            num, den = spec["loop_beats"]
            cue.loop_ms = ms(start + float(Fraction(num, den)) * 60.0 / track["bpm"])
            cue.loop_beats = (num, den)
        if hot:
            cue.colour = spec["colour"]
        else:
            cue.colour_id = spec["colour"]
        return cue
    return ([one(c, n) for n, c in enumerate(track["hot_cues"], start=1)],
            [one(c, 0) for c in track["memory_cues"]])


def render_audio(track: dict) -> np.ndarray:
    """The track as a mono float array: kick on every beat, click on downbeats, tone on phrase starts."""
    period = 60.0 / track["bpm"]
    samples = np.zeros(int(round(track_length(track) * RATE)))
    for n in range(track["bars"] * BEATS_PER_BAR):
        start = int(round((track["first_downbeat"] + n * period) * RATE))
        tau = np.arange(min(int(period * RATE) + 1, len(samples) - start)) / RATE
        voice = 0.6 * np.sin(2 * np.pi * 55 * tau) * np.exp(-25 * tau)
        if n % BEATS_PER_BAR == 0:
            voice += 0.35 * np.sin(2 * np.pi * 1500 * tau) * np.exp(-60 * tau)
        if n % (BEATS_PER_BAR * PHRASE_BARS) == 0:
            voice += 0.3 * np.sin(2 * np.pi * 880 * tau) * np.exp(-6 * tau)
        samples[start:start + len(tau)] += voice
    return np.clip(samples, -1, 1)


def add_noise(samples: np.ndarray, level: float, seed: int) -> np.ndarray:
    """Stereo: SAMPLES on both sides plus each side's own noise (RandomState: a stream numpy promises to keep)."""
    noise = np.random.RandomState(seed).uniform(-level, level, (len(samples), 2))
    return np.clip(samples[:, None] + noise, -1, 1)


def write_wav(path: Path, samples: np.ndarray) -> None:
    pcm = (samples * 32767).astype("<i2")
    if pcm.ndim == 1:
        pcm = np.repeat(pcm, 2)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(pcm.tobytes())


def envelope(samples: np.ndarray, columns: int) -> np.ndarray:
    """The peak of each of COLUMNS equal windows, 0..1."""
    edges = np.linspace(0, len(samples), columns + 1).astype(int)
    return np.array([np.abs(samples[a:max(b, a + 1)]).max() for a, b in zip(edges[:-1], edges[1:])])


def analysis_files(track: dict, samples: np.ndarray, card_path: str) -> tuple[bytes, bytes]:
    """(the .DAT, the .EXT) of a checked track."""
    path = (card_path + "\0").encode("utf-16-be")
    ppth = tag(b"PPTH", struct.pack(">I", len(path)), path)
    period = 60.0 / track["bpm"]
    beats = b"".join(struct.pack(">HHI", n % BEATS_PER_BAR + 1, int(round(track["bpm"] * 100)),
                                 ms(track["first_downbeat"] + n * period))
                     for n in range(track["bars"] * BEATS_PER_BAR))
    heights = lambda columns, top: (envelope(samples, columns) * top).astype(np.uint8)  # noqa: E731
    pwav = bytes(heights(400, 31) | 0xA0)  # height in the low 5 bits, whiteness 5 above
    detail = heights(int(len(samples) / RATE * 150), 31) | 0xA0
    hot, memory = cues_of(track)
    dat_cues, ext_cues = anlz_cues.cue_tags(hot, memory)
    dat = anlz_file([
        ppth,
        tag(b"PVBR", struct.pack(">I", 0), bytes(1604)),
        tag(b"PQTZ", struct.pack(">III", 0, 0x80000, len(beats) // 8), beats),
        tag(b"PWAV", struct.pack(">II", 400, 0x10000), pwav),
        tag(b"PWV2", struct.pack(">II", 100, 0x10000), bytes(heights(100, 15))),
        *dat_cues])
    ext = anlz_file([
        ppth,
        tag(b"PWV3", struct.pack(">III", 1, len(detail), 0x960000), bytes(detail)),
        *ext_cues])
    return dat, ext


def summary(spec: dict) -> str:
    lines = []
    for i, track in enumerate(spec["tracks"], start=1):
        lines.append("%d %s: %.2f BPM, key %s, first downbeat %.3f s, %d bars, %.1f s"
                     % (i, track["title"], track["bpm"], track["key"] or "-", track["first_downbeat"],
                        track["bars"], track_length(track)))
        lines.append("    phrases at bar %s" % ", ".join(str(b) for b in range(1, track["bars"] + 1, PHRASE_BARS)))
        hot, memory = cues_of(track)
        for cue in hot + memory:
            lines.append("    " + anlz_cues.describe(cue))
    return "\n".join(lines) + "\n"


def build(spec: dict, out: Path) -> Path:
    """Write the tree OUT/stick, the summary and OUT/card.img for a checked SPEC; return the image."""
    stick = out / "stick"
    if stick.exists():
        shutil.rmtree(stick)
    (stick / "PIONEER/rekordbox").mkdir(parents=True)
    editor = PdbEditor.from_file(BASE_PDB)
    for table in CLEARED:
        delete_all_rows(editor, table)
    ids = []
    for number, track in enumerate(spec["tracks"], start=1):
        kind = "mp3" if track["mp3"] else "wav"
        filename = safe("%02d %s.%s" % (number, track["title"], kind), "track." + kind)
        card_path = "/Contents/%s/%s/%s" % (ARTIST, ALBUM, filename)
        samples = render_audio(track)
        if track["noise"]:
            samples = add_noise(samples, track["noise"], number)
        destination = stick / card_path.lstrip("/")
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_wav(destination.with_suffix(".wav"), samples)
        if track["mp3"]:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(destination.with_suffix(".wav")), "-c:a", "libmp3lame",
                            "-b:a", "%dk" % track["mp3"], "-map_metadata", "-1", str(destination)], check=True)
            destination.with_suffix(".wav").unlink()
        folder = anlz_dir(card_path)
        (stick / folder.lstrip("/")).mkdir(parents=True, exist_ok=True)
        stem = free_stem(stick / folder.lstrip("/"))
        for suffix, data in zip((".DAT", ".EXT"), analysis_files(track, samples, card_path)):
            (stick / folder.lstrip("/") / (stem + suffix)).write_bytes(data)
        ids.append(editor.add_track(
            title=track["title"], file_path=card_path, filename=filename, artist=ARTIST, album=ALBUM,
            genre="Test", key=track["key"] or None, analyze_path="%s/%s.DAT" % (folder, stem),
            date_added=ADDED, tempo=int(round(track["bpm"] * 100)), duration=int(track_length(track)),
            bitrate=track["mp3"] or 1411, sample_rate=RATE, sample_depth=16, file_size=destination.stat().st_size,
            track_number=number))
    playlist = editor.create_playlist(spec["playlist"])
    for track_id in ids:
        editor.add_to_playlist(playlist, track_id)
    editor.save(stick / "PIONEER/rekordbox/export.pdb")
    Database.from_file(stick / "PIONEER/rekordbox/export.pdb")  # must read back
    (out / "summary.txt").write_text(summary(spec), encoding="utf-8")
    image = out / "card.img"
    subprocess.run([sys.executable, "-m", "tools.cdj_main.make_sd_image", str(stick), str(image),
                    "--size", "%dM" % (image_size(stick) >> 20)], check=True, cwd=REPO)
    return image


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="directory for stick/, summary.txt and card.img")
    parser.add_argument("--spec", type=Path, help="the tracks as JSON (default: the built-in three)")
    parser.add_argument("--print-spec", action="store_true", help="print the built-in spec and stop")
    args = parser.parse_args(argv)
    if args.print_spec:
        print(json.dumps(DEFAULT_SPEC, indent=2))
        return 0
    if not args.out:
        parser.error("--out is required")
    try:
        spec = check_spec(json.loads(args.spec.read_text(encoding="utf-8")) if args.spec
                          else copy.deepcopy(DEFAULT_SPEC))
    except (OSError, ValueError) as error:
        sys.stderr.write("spec: %s\n" % error)
        return 2
    image = build(spec, args.out)
    sys.stdout.write((args.out / "summary.txt").read_text(encoding="utf-8"))
    print("boot it:  python -m tools.cdj_main.view_vm --sd %s" % image)
    return 0


if __name__ == "__main__":
    sys.exit(main())
