# SPDX-License-Identifier: GPL-2.0-or-later
"""cue_fixture: the synthetic card carries the grid, key and coloured cues the spec says, and is reproducible."""

import hashlib
import shutil
import struct
import wave

import pytest

pytest.importorskip("rekordbox_pdb")
np = pytest.importorskip("numpy")

from rekordbox_pdb import Database  # noqa: E402

from tools.cdj_main import anlz_cues, card_put, cue_fixture as cf  # noqa: E402
from tools.cdj_main.anlz_path import anlz_dir  # noqa: E402

SPEC = {"playlist": "Fixture", "tracks": [
    {"title": "Short 120 Am", "bpm": 120, "first_downbeat": 0.25, "bars": 12, "key": "Am",
     "hot_cues": [{"bar": 2, "rgb": "FF0017"}, {"bar": 3, "beat": 2.5, "rgb": "FF7500", "code": 37, "comment": "x"},
                  {"bar": 4, "loop_beats": 4, "rgb": "0000FF"}, 5, {"bar": 6, "rgb": "1AFF00"}],
     "memory_cues": [{"bar": 2 + i, "colour": i} for i in range(9)]
                    + [{"bar": 11, "loop_beats": 0.5, "colour": "Blue", "comment": "Loop"}]},
    {"title": "No cues", "bpm": 90, "first_downbeat": 0, "bars": 4, "key": "C"}]}


def tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).encode() + path.read_bytes())
    return digest.hexdigest()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    spec = cf.check_spec(SPEC)
    out = tmp_path_factory.mktemp("fixture")
    cf.build(spec, out / "a")
    return spec, out / "a"


def anlz_of(out, track_number):
    spec = cf.check_spec(SPEC)
    card_path = "/Contents/%s/%s/%02d %s.wav" % (cf.ARTIST, cf.ALBUM, track_number, spec["tracks"][track_number - 1]["title"])
    folder = out / "stick" / anlz_dir(card_path).lstrip("/")
    return folder / "ANLZ0000.DAT", folder / "ANLZ0000.EXT", card_path


def test_the_grid_is_exact(built):
    spec, out = built
    dat = anlz_of(out, 1)[0].read_bytes()
    track = spec["tracks"][0]
    pqtz = next(t for f, _, t in anlz_cues.tags_of(dat) if f == b"PQTZ")
    count, = struct.unpack_from(">I", pqtz, 0x14)
    assert count == 12 * 4
    for n in range(count):
        beat, tempo, time = struct.unpack_from(">HHI", pqtz, 0x18 + 8 * n)
        assert (beat, tempo, time) == (n % 4 + 1, 12000, cf.ms(0.25 + n * 0.5))


def test_the_cues_read_back_as_written(built):
    spec, out = built
    track = spec["tracks"][0]
    dat_file, ext_file, _ = anlz_of(out, 1)
    dat, ext = dat_file.read_bytes(), ext_file.read_bytes()
    hot, memory = cf.cues_of(track)
    # bar b, beat n is 0.25 s + ((b - 1) * 4 + n - 1) beats of 0.5 s
    assert [c.time_ms for c in hot] == [2250, 5000, 6250, 8250, 10250]
    from_ext = anlz_cues.read_cues(ext)
    assert from_ext[("PCO2", "hot")] == hot
    assert from_ext[("PCO2", "memory")] == memory
    assert [c.colour_id for c in memory][:9] == list(range(9))
    assert (memory[-1].colour_id, memory[-1].loop_beats, memory[-1].comment) == (7, (1, 2), "Loop")
    assert memory[-1].loop_ms == memory[-1].time_ms + 250
    assert hot[1].colour == (37, 255, 117, 0) and hot[2].loop_beats == (4, 1) and hot[2].loop_ms - hot[2].time_ms == 2000
    # the .DAT: the CDJ-2000's lists, A..C and all memory cues, no colour
    from_dat = anlz_cues.read_cues(dat)
    assert [c.hot for c in from_dat[("PCOB", "hot")]] == [1, 2, 3]
    assert [(c.time_ms, c.loop_ms) for c in from_dat[("PCOB", "memory")]] == [(c.time_ms, c.loop_ms) for c in memory]
    assert [c.hot for c in from_ext[("PCOB", "hot")]] == [4, 5]


def test_pyrekordbox_reads_the_same_cues(built):
    pytest.importorskip("pyrekordbox")
    from pyrekordbox.anlz import AnlzFile
    spec, out = built
    ext = AnlzFile.parse_file(anlz_of(out, 1)[1])
    hot, memory = cf.cues_of(spec["tracks"][0])
    lists = {t.content.type: t.content.entries for t in ext.getall_tags("PCO2")}
    assert [(e.time, e.color_id) for e in lists["memory"]] == [(c.time_ms, c.colour_id) for c in memory]
    assert [(e.hot_cue, e.time, e.color_code, e.color_red, e.color_green, e.color_blue) for e in lists["hotcue"]] \
        == [(c.hot, c.time_ms, *c.colour) for c in hot]


def test_export_pdb_has_the_tracks_key_tempo_and_colour_rows(built):
    _, out = built
    db = Database.from_file(out / "stick/PIONEER/rekordbox/export.pdb")
    tracks = {t.title: t for t in db.tracks}
    assert set(tracks) == {"Short 120 Am", "No cues"}
    assert tracks["Short 120 Am"].tempo == 12000
    assert {k.id: k.name for k in db.keys}[tracks["Short 120 Am"].key_id] == "Am"
    assert [c.name for c in db.colors] == list(anlz_cues.MEMORY_COLOURS[1:])  # the ids a memory cue's byte 0x1c names
    assert [n.name for n in db.playlist_tree] == ["Fixture"]
    assert len(db.playlist_entries) == 2
    for number, title in ((1, "Short 120 Am"), (2, "No cues")):
        dat, _, card_path = anlz_of(out, number)
        assert tracks[title].file_path == card_path
        assert tracks[title].analyze_path == anlz_dir(card_path) + "/ANLZ0000.DAT" and dat.is_file()


def test_the_audio_has_its_beats_where_the_grid_says(built):
    _, out = built
    wav = out / "stick/Contents/cue_fixture/Cue fixture/01 Short 120 Am.wav"
    with wave.open(str(wav)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, 44100)
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2")[::2].astype(float)
    start = int(round(0.25 * 44100))
    assert np.abs(pcm[:start]).max() == 0                 # silence up to the first downbeat
    assert np.abs(pcm[start:start + 400]).max() > 5000    # the kick starts on that sample
    second = int(round(0.75 * 44100))
    assert np.abs(pcm[second - 200:second]).max() < np.abs(pcm[second:second + 400]).max()


def test_the_image_holds_the_files_and_a_rebuild_is_identical(built, tmp_path):
    spec, out = built
    dat, ext, _ = anlz_of(out, 1)
    got = tmp_path / "ext"
    folder = anlz_dir(anlz_of(out, 1)[2]).lstrip("/")
    assert card_put.main([str(out / "card.img"), folder + "/ANLZ0000.EXT", "--get", str(got)]) == 0
    assert got.read_bytes() == ext.read_bytes()
    cf.build(spec, tmp_path / "b")
    assert tree_hash(tmp_path / "b/stick") == tree_hash(out / "stick")


def test_noise_marks_every_sample_and_mp3_is_what_the_export_says(tmp_path):
    base = {"bpm": 120, "first_downbeat": 0, "bars": 2, "noise": 0.1}
    tracks = [dict(base, title="Marked")] + ([dict(base, title="Lossy", mp3=320)] if shutil.which("ffmpeg") else [])
    cf.build(cf.check_spec({"tracks": tracks}), tmp_path)
    with wave.open(str(next(tmp_path.rglob("01 Marked.wav")))) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
    assert (pcm[:, 0] != pcm[:, 1]).mean() > 0.99
    pairs = pcm.view("<u4").ravel()[:-1].astype(np.uint64) << np.uint64(32) | pcm.view("<u4").ravel()[1:]
    assert len(np.unique(pairs)) == len(pairs)            # two samples name the place
    if len(tracks) == 2:
        db = Database.from_file(tmp_path / "stick/PIONEER/rekordbox/export.pdb")
        track = {t.title: t for t in db.tracks}["Lossy"]
        assert track.bitrate == 320 and track.file_path.endswith("/02 Lossy.mp3")
        assert next(tmp_path.rglob("02 Lossy.mp3")).stat().st_size and not list(tmp_path.rglob("02 Lossy.wav"))


def test_the_built_in_spec_is_valid_and_every_cue_is_inside_its_track():
    spec = cf.check_spec(cf.DEFAULT_SPEC)
    for track in spec["tracks"]:
        hot, memory = cf.cues_of(track)
        assert all(0 <= c.time_ms <= 1000 * cf.track_length(track) for c in hot + memory)
    first = cf.cues_of(spec["tracks"][0])
    assert len(first[0]) == 8 and [c.colour_id for c in first[1]][:9] == list(range(9))
    assert any(c.loop_ms for c in first[1]) and any(c.loop_ms for c in first[0])


@pytest.mark.parametrize("change", [
    {"bars": 0}, {"bpm": 10}, {"hot_cues": [1] * 9}, {"memory_cues": [{"bar": 99}]},
    {"memory_cues": [{"bar": 1, "colour": "Mauve"}]}, {"memory_cues": [{"bar": 1, "colour": 9}]},
    {"hot_cues": [{"bar": 1, "rgb": "12"}]}, {"memory_cues": [{"bar": 1, "loop_beats": 3}]},
    {"memory_cues": [{"bar": 1, "beat": 5}]}, {"noise": 2}, {"mp3": 100}])
def test_a_bad_spec_says_so(change):
    track = dict(SPEC["tracks"][1], **change)
    with pytest.raises(cf.SpecError):
        cf.check_spec({"tracks": [track]})
