"""Cue lists of an ANLZ file (PCOB / PCO2): write them the way rekordbox 6 and 7 export them, and read them back.

    python -m tools.cdj_main.anlz_cues STICK_OR_ANLZ_FILE ...     # list every cue of every .DAT / .EXT found

What a rekordbox export carries for a track's cues (sizes in bytes, all fields big endian):

* `ANLZ0000.DAT`, read by the CDJ-2000: two `PCOB` tags, the hot cue list (type 1) first, then the memory list
  (type 0).  Header 0x18: type u32, u16 0, entry count u16, u32 0xFFFFFFFF.  Entries are `PCPT`, 0x38 long: hot cue
  number u32 (0 = memory cue, 1 = A ...), status u32, 0x00010000, order_first u16, order_last u16, type u8 (1 cue,
  2 loop), 0x0003E8, time ms u32, loop end ms u32 (0xFFFFFFFF for a cue), 16 zero bytes.  No colour at all: this is
  why a stock deck shows every memory cue in one colour.
* `ANLZ0000.EXT`, read by the CDJ-2000NXS2 and newer: the same two `PCOB` tags (rekordbox puts hot cues D to H
  here, the `.DAT` holds A to C), then two `PCO2` tags in the same order.  `PCO2` header 0x14: type u32, entry count
  u16, u16 0.  Entries are `PCP2`, variable: 0x10 header, len_entry u32, hot cue number u32, type u8, 0x0003E8, time ms
  u32, loop end ms u32, **colour id u8 (memory cues and loops: 0 none, 1 to 8 = the row of export.pdb's colour table:
  Pink, Red, Orange, Yellow, Green, Aqua, Blue, Purple)**, 0x01, 6 zero bytes, loop numerator u16, loop denominator u16
  (a quantised loop's length in beats, else 0), len_comment u32, comment UTF-16BE with its NUL, **hot cue colour code
  u8, red, green, blue**, 40 zero bytes.  A plain entry is 88 bytes; a comment makes it 88 + len_comment.  Hot cue
  colours are the code and the three RGB bytes, not the colour id (code 0 with RGB 1AFF00 is what rekordbox writes for
  the default green).

Sources: Deep Symmetry's rekordbox export analysis (https://djl-analysis.deepsymmetry.org/rekordbox-export-analysis/anlz.html,
"Cue List Tag" and "Extended (nxs2) Cue List Tag"), crate-digger's `rekordbox_anlz.ksy` (the same field names and the
colour_id / colour table), beat-link's `CueList`.  Checked byte for byte against the real rekordbox exports in this
project's fixture cards for the hot cue lists, the empty memory lists and every `PCP2` field.  NOT checked against a
rekordbox export: a non-empty rekordbox memory list.  Its header words (here u16 0 and 0xFFFFFFFF, as in every
rekordbox-written header seen) and its order_first / order_last (here the scheme of the CDJ's own lists and of the
documentation: 0xFFFF and 1 for the first, n-2 and 0xFFFF for the last) are the open points; the reader does not use them.
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

# colour id -> name; ids 1..8 are the rows of export.pdb's colour table
MEMORY_COLOURS = ("none", "Pink", "Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple")
NO_LOOP = 0xFFFFFFFF
DAT_HOT_CUES = 3  # rekordbox writes hot cues A..C to the .DAT, D..H only to the .EXT


@dataclass
class Cue:
    """One cue as the ANLZ file states it.  hot: 0 memory cue, 1 = A.  loop_ms is None for a point cue."""
    hot: int
    time_ms: int
    loop_ms: int | None = None
    comment: str = ""
    colour_id: int = 0                    # memory cues and loops, PCO2 only
    colour: tuple[int, int, int, int] = (0, 0, 0, 0)   # hot cues, PCO2 only: code, red, green, blue
    loop_beats: tuple[int, int] = (0, 0)  # PCO2 only: numerator, denominator of a quantised loop


def tag(fourcc: bytes, header_rest: bytes, body: bytes) -> bytes:
    """A tag: fourcc, header length, tag length, the rest of the header, the body."""
    header = 12 + len(header_rest)
    return fourcc + struct.pack(">II", header, header + len(body)) + header_rest + body


def anlz_file(tags: list[bytes]) -> bytes:
    body = b"".join(tags)
    return b"PMAI" + struct.pack(">IIIIII", 28, 28 + len(body), 1, 0x10000, 0x10000, 0) + body


def _order(i: int, n: int) -> tuple[int, int]:
    return (0xFFFF if i == 0 else i - 1), (0xFFFF if i == n - 1 else i + 1)


def pcpt(cue: Cue, order: tuple[int, int] = (0xFFFF, 0xFFFF)) -> bytes:
    loop = cue.loop_ms is not None
    return (b"PCPT" + struct.pack(">IIIIIHH", 0x1C, 0x38, cue.hot, 0, 0x10000, *order)
            + struct.pack(">B", 2 if loop else 1) + b"\x00\x03\xe8"
            + struct.pack(">II", cue.time_ms, cue.loop_ms if loop else NO_LOOP) + bytes(16))


def pcp2(cue: Cue) -> bytes:
    loop = cue.loop_ms is not None
    comment = (cue.comment + "\0").encode("utf-16-be") if cue.comment else b""
    return (b"PCP2" + struct.pack(">III", 0x10, 88 + len(comment), cue.hot)
            + struct.pack(">B", 2 if loop else 1) + b"\x00\x03\xe8"
            + struct.pack(">II", cue.time_ms, cue.loop_ms if loop else NO_LOOP)
            + struct.pack(">BB", cue.colour_id, 1) + bytes(6)
            + struct.pack(">HHI", *cue.loop_beats, len(comment)) + comment
            + bytes(cue.colour) + bytes(40))


def pcob(list_type: int, cues: list[Cue]) -> bytes:
    """A PCOB tag; memory lists carry the order links, hot lists do not (as rekordbox writes them)."""
    n = len(cues)
    entries = [pcpt(c, _order(i, n) if list_type == 0 else (0xFFFF, 0xFFFF)) for i, c in enumerate(cues)]
    return tag(b"PCOB", struct.pack(">IHHI", list_type, 0, n, 0xFFFFFFFF), b"".join(entries))


def pco2(list_type: int, cues: list[Cue]) -> bytes:
    return tag(b"PCO2", struct.pack(">IHH", list_type, len(cues), 0), b"".join(pcp2(c) for c in cues))


def cue_tags(hot: list[Cue], memory: list[Cue]) -> tuple[list[bytes], list[bytes]]:
    """(the tags a .DAT carries for these cues, the tags a .EXT carries), in the order rekordbox writes them."""
    hot = sorted(hot, key=lambda c: c.hot)
    memory = sorted(memory, key=lambda c: c.time_ms)
    dat = [pcob(1, [c for c in hot if c.hot <= DAT_HOT_CUES]), pcob(0, memory)]
    ext = [pcob(1, [c for c in hot if c.hot > DAT_HOT_CUES]), pcob(0, []), pco2(1, hot), pco2(0, memory)]
    return dat, ext


def tags_of(data: bytes):
    """(fourcc, header length, whole tag) for every tag of an ANLZ file; ValueError on a file that does not add up."""
    if data[:4] != b"PMAI":
        raise ValueError("not an ANLZ file")
    at, end = struct.unpack_from(">II", data, 4)
    if end != len(data):
        raise ValueError("file length %d, header says %d" % (len(data), end))
    while at < end:
        fourcc, header, length = struct.unpack_from(">4sII", data, at)
        if not 12 <= header <= length or at + length > end:
            raise ValueError("tag %r at %#x runs past the file" % (fourcc, at))
        yield fourcc, header, data[at:at + length]
        at += length


def _pcob(body: bytes, header: int) -> list[Cue]:
    cues, at = [], header
    for _ in range(struct.unpack_from(">H", body, 0x12)[0]):
        entry = body[at:at + 0x38]
        if entry[:4] != b"PCPT" or len(entry) != 0x38:
            raise ValueError("bad PCPT at %#x" % at)
        hot, = struct.unpack_from(">I", entry, 0x0C)
        loop = entry[0x1C] == 2
        time_ms, loop_ms = struct.unpack_from(">II", entry, 0x20)
        cues.append(Cue(hot, time_ms, loop_ms if loop else None))
        at += struct.unpack_from(">I", entry, 8)[0]
    return cues


def _pco2(body: bytes, header: int) -> list[Cue]:
    cues, at = [], header
    for _ in range(struct.unpack_from(">H", body, 0x10)[0]):
        if body[at:at + 4] != b"PCP2":
            raise ValueError("bad PCP2 at %#x" % at)
        length, hot = struct.unpack_from(">II", body, at + 8)
        entry = body[at:at + length]
        loop = entry[0x10] == 2
        time_ms, loop_ms = struct.unpack_from(">II", entry, 0x14)
        clen, = struct.unpack_from(">I", entry, 0x28)
        comment = entry[0x2C:0x2C + clen].decode("utf-16-be").rstrip("\0")
        rest = entry[0x2C + clen:0x2C + clen + 4].ljust(4, b"\0")  # partial entries carry no colour
        cues.append(Cue(hot, time_ms, loop_ms if loop else None, comment, entry[0x1C], tuple(rest),
                        struct.unpack_from(">HH", entry, 0x24)))
        at += length
    return cues


def read_cues(data: bytes) -> dict[tuple[str, str], list[Cue]]:
    """{(tag, 'hot' or 'memory'): cues} for every PCOB and PCO2 of an ANLZ file."""
    out = {}
    for fourcc, header, body in tags_of(data):
        if fourcc in (b"PCOB", b"PCO2"):
            kind = "hot" if struct.unpack_from(">I", body, 0x0C)[0] == 1 else "memory"
            out[(fourcc.decode(), kind)] = (_pcob if fourcc == b"PCOB" else _pco2)(body, header)
    return out


def describe(cue: Cue) -> str:
    what = "loop %d ms" % (cue.loop_ms - cue.time_ms) if cue.loop_ms is not None else "cue"
    if cue.hot:
        colour = "code %#04x rgb %02X%02X%02X" % (cue.colour[0], *cue.colour[1:])
        name = "hot " + chr(ord("A") + cue.hot - 1)
    else:
        colour = "colour %d %s" % (cue.colour_id, MEMORY_COLOURS[cue.colour_id] if cue.colour_id < 9 else "?")
        name = "memory"
    return "%-8s %9.3f s  %-14s %s  %r" % (name, cue.time_ms / 1000, what, colour, cue.comment)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="+", type=Path, help="ANLZ .DAT / .EXT files or folders holding them")
    args = parser.parse_args(argv)
    found = 0
    for path in args.paths:
        files = [path] if path.is_file() else sorted(p for p in path.rglob("ANLZ*") if p.suffix in (".DAT", ".EXT"))
        for file in files:
            try:
                lists = read_cues(file.read_bytes())
            except (ValueError, struct.error, IndexError) as error:     # the last two: an entry cut short
                print("%s: %s" % (file, error))
                continue
            if any(lists.values()):
                found += 1
                print(file)
                for (name, kind), cues in lists.items():
                    for cue in cues:
                        print("  %s %-6s %s" % (name, kind, describe(cue)))
    print("%d file(s) with cues" % found)
    return 0


if __name__ == "__main__":
    sys.exit(main())
