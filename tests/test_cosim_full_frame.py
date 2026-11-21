# SPDX-License-Identifier: GPL-2.0-or-later
"""cosim_scenario screenshots: the glass's 234 rows by default, all 255 capture rows with --full-frame."""
import pytest

from tools.cdj_main import cosim_scenario as cs

Image = pytest.importorskip("PIL.Image")


def saved_size(tmp_path, monkeypatch, full):
    frame = tmp_path / "frame.ppm"
    Image.new("RGB", (cs.PANEL_WIDTH, cs.CAPTURE_HEIGHT)).save(frame)
    if full:
        monkeypatch.setenv("CDJ_FULL_FRAME", "1")
    else:
        monkeypatch.delenv("CDJ_FULL_FRAME", raising=False)
    cs.save_panel(frame, tmp_path / "out.png")
    return Image.open(tmp_path / "out.png").size


def test_screenshot_is_cropped_to_the_glass_by_default(tmp_path, monkeypatch):
    assert saved_size(tmp_path, monkeypatch, False) == (480, 234)


def test_full_frame_keeps_all_capture_rows(tmp_path, monkeypatch):
    assert saved_size(tmp_path, monkeypatch, True) == (480, 255)

