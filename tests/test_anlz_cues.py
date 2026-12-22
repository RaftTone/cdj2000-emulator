# SPDX-License-Identifier: GPL-2.0-or-later
"""anlz_cues writes PCOB / PCO2 cue lists byte for byte as rekordbox does, and reads them back."""

import pytest

from tools.cdj_main import anlz_cues
from tools.cdj_main.anlz_cues import Cue

# Taken from real rekordbox 6 exports (this project's fixture cards): hot cue A of a track, in the .DAT and in the .EXT.
REAL_PCPT = bytes.fromhex("504350540000001c00000038" "00000001" "00000000" "00010000" "ffffffff" "010003e8"
                          "00000006" "ffffffff" + "00" * 16)
REAL_PCP2 = bytes.fromhex("50435032" "00000010" "00000058" "00000001" "010003e8" "00000006" "ffffffff"
                          "00010000000000000000000000000000" "001aff00" + "00" * 40)
# The empty lists of a real .EXT: hot (type 1) and memory (type 0) PCOB, then both PCO2.
REAL_EMPTY = {1: "50434f42000000180000001800000001" "00000000ffffffff",
              0: "50434f42000000180000001800000000" "00000000ffffffff"}


def test_a_hot_cue_is_what_rekordbox_wrote():
    cue = Cue(1, 6, colour=(0, 0x1A, 0xFF, 0))
    assert anlz_cues.pcpt(cue) == REAL_PCPT
    assert anlz_cues.pcp2(cue) == REAL_PCP2


@pytest.mark.parametrize("list_type", (0, 1))
def test_an_empty_list_is_what_rekordbox_wrote(list_type):
    assert anlz_cues.pcob(list_type, []).hex() == REAL_EMPTY[list_type]


def test_entry_sizes():
    assert len(anlz_cues.pcp2(Cue(0, 1000))) == 88
    assert len(anlz_cues.pcp2(Cue(0, 1000, comment="Hot cue A"))) == 88 + 20  # UTF-16BE with the NUL
    assert len(anlz_cues.pcpt(Cue(0, 1000, loop_ms=2000))) == 0x38


COLOURS = [Cue(0, 1000 * i, colour_id=i) for i in range(9)]
HOT = [Cue(1, 500, colour=(0, 0x1A, 0xFF, 0)), Cue(2, 900, loop_ms=1800, comment="Loop é", colour=(0x25, 255, 117, 0),
                                                  loop_beats=(4, 1)),
       Cue(4, 2000), Cue(8, 3000, colour=(0, 0x4D, 0, 0xFF))]


def test_round_trip_and_where_the_lists_live():
    dat, ext = anlz_cues.cue_tags(HOT, COLOURS + [Cue(0, 10500, loop_ms=11000, colour_id=3, loop_beats=(1, 2))])
    from_dat = anlz_cues.read_cues(anlz_cues.anlz_file(dat))
    from_ext = anlz_cues.read_cues(anlz_cues.anlz_file(ext))
    # .DAT: hot cues A..C only and no colours; the memory list in time order
    assert [c.hot for c in from_dat[("PCOB", "hot")]] == [1, 2]
    assert [c.time_ms for c in from_dat[("PCOB", "memory")]] == [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 10500]
    assert all(c.colour_id == 0 and c.colour == (0, 0, 0, 0) for c in from_dat[("PCOB", "memory")])
    assert from_dat[("PCOB", "hot")][1].loop_ms == 1800
    # .EXT: hot cues D..H in PCOB, everything with colours in PCO2
    assert [c.hot for c in from_ext[("PCOB", "hot")]] == [4, 8]
    assert from_ext[("PCOB", "memory")] == []
    assert from_ext[("PCO2", "hot")] == sorted(HOT, key=lambda c: c.hot)
    memory = from_ext[("PCO2", "memory")]
    assert [c.colour_id for c in memory[:9]] == list(range(9))
    assert memory[9] == Cue(0, 10500, 11000, "", 3, (0, 0, 0, 0), (1, 2))


def test_order_links_of_a_memory_list():
    tag = anlz_cues.pcob(0, [Cue(0, 1), Cue(0, 2), Cue(0, 3)])
    links = [tag[0x18 + 0x38 * i + 0x18:0x18 + 0x38 * i + 0x1C].hex() for i in range(3)]
    assert links == ["ffff0001", "00000002", "0001ffff"]
    assert anlz_cues.pcob(0, [Cue(0, 1)])[0x30:0x34].hex() == "ffffffff"


def test_a_file_that_does_not_add_up_is_refused():
    good = anlz_cues.anlz_file(anlz_cues.cue_tags(HOT, [])[1])
    with pytest.raises(ValueError):
        anlz_cues.read_cues(good[:-5])
    with pytest.raises(ValueError):
        anlz_cues.read_cues(b"XXXX" + good[4:])


def test_a_damaged_file_is_named_and_the_others_are_still_listed(tmp_path, capsys):
    good = anlz_cues.anlz_file(anlz_cues.cue_tags(HOT, COLOURS)[1])
    (tmp_path / "ANLZ0000.DAT").write_bytes(anlz_cues.anlz_file([b"PCOB" + bytes(8)]))     # used to loop for ever
    (tmp_path / "ANLZ0001.EXT").write_bytes(
        anlz_cues.anlz_file([anlz_cues.tag(b"PCO2", b"\0\0\0\1\0\1\0\0", b"PCP2" + bytes(8))]))     # a cut entry
    (tmp_path / "ANLZ0002.EXT").write_bytes(good)
    assert anlz_cues.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "ANLZ0000.DAT: tag" in out and "ANLZ0001.EXT: " in out and "1 file(s) with cues" in out


def test_the_dump_lists_the_cues(tmp_path, capsys):
    (tmp_path / "ANLZ0000.EXT").write_bytes(anlz_cues.anlz_file(anlz_cues.cue_tags(HOT, COLOURS)[1]))
    assert anlz_cues.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "memory" in out and "Purple" in out and "hot D" in out and "1 file(s) with cues" in out
