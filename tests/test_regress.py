# SPDX-License-Identifier: GPL-2.0-or-later
"""regress: the arithmetic behind its PASS lines, on made-up taps.  No emulator."""

import socket

import numpy as np
import pytest

pytest.importorskip("rekordbox_pdb")

from tools.cdj_main import regress as rg  # noqa: E402

REF = np.random.RandomState(1).randint(1, 1 << 32, 300_000, dtype=np.uint32)
QUIET = np.zeros(1000, np.uint32)


def test_exact_runs_name_every_place_the_track_was_played_from():
    tap = np.concatenate((QUIET, REF[5000:90_000], QUIET, REF[200_000:210_000], REF[70:400]))
    assert rg.exact_runs(tap, REF) == [(1000, 5000, 85_000), (87_000, 200_000, 10_000)]     # the last is too short
    assert rg.exact_runs(QUIET, REF) == [] and rg.exact_runs(QUIET[:1], REF) == []


def test_one_wrong_bit_ends_a_run():
    tap = REF[:20_000].copy()
    tap[10_000] ^= 1
    assert rg.exact_runs(tap, REF) == [(0, 0, 10_000), (10_001, 10_001, 9_999)]


def test_a_loop_is_the_turns_that_follow_each_other():
    turn, blend = REF[100_000:150_000], np.full(85, 7, np.uint32)
    tap = np.concatenate((REF[90_000:150_000], blend, turn, blend, turn, blend, REF[100_000:200_000]))
    turns = rg.loop_turns(rg.exact_runs(tap, REF))
    assert [t[1] for t in turns] == [100_000] * 3 and [t[0] for t in turns] == [60_085, 110_170, 160_255]
    gap = np.concatenate((turn, np.zeros(500, np.uint32), turn, blend, turn))
    assert len(rg.loop_turns(rg.exact_runs(gap, REF))) == 2         # 11 ms of nothing is not a seam


def test_snr_finds_the_offset_and_the_difference():
    ref = np.random.RandomState(2).randint(-8000, 8000, (6 * rg.RATE, 2)).astype("<i2")
    tap = np.roll(ref, 1105, axis=0).copy()
    tap += np.random.RandomState(3).randint(-1, 2, tap.shape).astype("<i2")
    lag, db = rg.snr_db(tap.view("<u4").ravel(), ref.view("<u4").ravel(), rg.RATE)
    assert lag == -1105 and 74 < db < 76                    # 8000/sqrt(3) against sqrt(2/3)


def test_nothing_starts_when_something_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CDJ_QEMU", str(tmp_path / "none"))
    assert rg.main(["--out", str(tmp_path / "out")]) == 2
    assert "none" in capsys.readouterr().err and not (tmp_path / "out").exists()


def test_a_port_in_use_stops_it_before_the_start(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rg, "missing", lambda only: [])
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        assert rg.main(["--out", str(tmp_path / "out"), "--port", str(port - 3)]) == 2
    assert str(port) in capsys.readouterr().err and not (tmp_path / "out").exists()
