"""The HID host (tools/cdj_main/hid_host.py) against stand-in decks.

No QEMU and no firmware.  A stand-in plays the deck's side of the datagram
protocol (the FakeDeck of test_usbb_host.py) and, for the NXS2 identity, the
deck's side of the Pioneer handshake with the public recipe, so the host's
descriptor decoding, handshake, report diffing, OUT playback and the UHID
framing are all exercised on their own.
"""
from __future__ import annotations

import json
import socket
import struct

import pytest

import tests.test_usbb_host as base
from tests.test_usbb_host import FakeDeck
from tools.cdj_main import hid_host as h

# A vendor-page descriptor with the stock deck's shape: 20 bytes in, 64 out.
DESC = bytes([0x06, 0x00, 0xFF, 0x09, 0x01, 0xA1, 0x01,
              0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08,
              0x95, 0x14, 0x09, 0x02, 0x81, 0x02,
              0x95, 0x40, 0x09, 0x03, 0x91, 0x02, 0xC0])


def test_descriptor_sizes():
    lines, sizes = h.describe_report_descriptor(DESC)
    assert sizes == {("Input", 0): 160, ("Output", 0): 512}
    assert any(l.startswith("Usage Page Vendor") for l in lines)
    assert any("Input" in l and "20 x 8" in l for l in lines)


def test_descriptor_report_ids_and_truncation():
    desc = bytes([0x85, 0x07, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02])
    assert h.describe_report_descriptor(desc)[1] == {("Input", 7): 8}
    h.describe_report_descriptor(desc[:-1])           # a cut item must not raise


def deck_side(seed_e=b"\x01\x02\x03\x04", good=True):
    """What the NXS2 sends: a 0x11 and a 0x13 for the host's seed, by the public recipe."""
    def reply(seed_a):
        secret = struct.pack(">I", int.from_bytes(seed_e, "big") ^ h.SECRET_PIONEERDJ)
        hash_a = h.fnv1a(seed_a + secret) ^ (0 if good else 1)
        return h.frame(0x13, [h.tlv(1, b"PioneerDJ"), h.tlv(2, b"CDJ2000NXS2"),
                              h.tlv(3, h.spread(seed_e)),
                              h.tlv(4, h.spread(struct.pack(">I", hash_a)))])
    return reply


def test_handshake_round():
    hs = h.Handshake(urandom=lambda n: b"\xaa" * n)
    out = hs.on_report(h.frame(0x11, [h.tlv(1, bytes([1, 87]))]))
    assert hs.deck_fw == "1.87" and len(out) == 1
    stage, args = h.parse(out[0][0])
    assert stage == 0x12 and args[2] == b"rekordbox"
    assert h.unspread(args[3]) == hs.seed_a == b"\0\0\xaa\xaa\0\0\xaa\xaa"
    out = hs.on_report(deck_side()(hs.seed_a))
    assert hs.hash_ok is True
    reply = out[0][0]
    stage, args = h.parse(reply)
    assert stage == 0x14 and args[2] == b"rekordbox"           # not the deck's string
    assert reply[2:6] == struct.pack("<HH", 1, 1)               # one packet: index 1 of 1
    secret = struct.pack(">I", 0x01020304 ^ h.SECRET_PIONEERDJ)
    assert h.unspread(args[4]) == struct.pack(">I", h.fnv1a(b"\1\2\3\4" + secret))
    assert h.unspread(args[5]) == h.DEVICE_ID
    assert not hs.accepted
    hs.on_report(h.frame(0x15, []))
    assert hs.accepted
    hs.on_report(bytes(64))                                      # the deck resets it
    assert not hs.accepted and hs.resets == 1


def test_handshake_rejects_a_wrong_hash():
    hs = h.Handshake()
    hs.on_report(h.frame(0x11, []))
    hs.on_report(deck_side(good=False)(hs.seed_a))
    assert hs.hash_ok is False


def test_keepalive_only_after_the_challenge():
    hs = h.Handshake()
    assert hs.keepalive(10.0) == []
    hs.on_report(h.frame(0x11, []))
    assert hs.keepalive(10.0) == [(bytes(64), "keep-alive")]
    assert hs.keepalive(10.2) == []
    assert hs.keepalive(10.5)


def test_diff_reports():
    assert h.diff_reports(bytes(3), bytes(3)) == ""
    assert h.diff_reports(b"\x00\x81", b"\x40\x01") == \
        "byte 0: 00 -> 40 +0x40; byte 1: 81 -> 01 -0x80"
    assert "length" in h.diff_reports(b"\0", b"\0\0")


class Stock(FakeDeck):
    """The stock identity: a 20-byte report that changes, no handshake."""

    def __init__(self):
        super().__init__()
        self.outs = []
        self.script = [bytes(20), bytes([0x40]) + bytes(19), bytes(20)]

    def in_report(self):
        return self.script.pop(0) if self.script else None

    def out_report(self, data):
        self.outs.append(data)


class Nxs2(Stock):
    """The NXS2 identity: announces, checks the host's reply, acks, then reports."""

    def __init__(self, good=True):
        super().__init__()
        self.script = []
        self.queue = [h.frame(0x11, [h.tlv(1, bytes([1, 87]))])]
        self.good = good
        self.seen = []

    def in_report(self):
        return self.queue.pop(0) if self.queue else None

    def out_report(self, data):
        super().out_report(data)
        info = h.parse(data)
        if not info:
            return
        self.seen.append(info[0])
        if info[0] == 0x12:
            self.queue.append(deck_side(good=self.good)(h.unspread(info[1][3])))
        elif info[0] == 0x14:
            self.queue += [h.frame(0x15, []), b"\0\x20" + b"\x05" * 62]


@pytest.fixture
def stock():
    return start(Stock())


@pytest.fixture
def nxs2():
    return start(Nxs2())


def start(fake):
    fake.attached_after = 0
    fake.start()
    return fake


def stop(fake):
    fake.stop = True
    fake.join(2)


def run_main(fake, *extra):
    return h.main(["--port", str(fake.port), "--seconds", "1.5", "--attach-timeout", "10", *extra])


def test_stock_deck_reports_and_out(stock, capsys, tmp_path):
    log = tmp_path / "reports.jsonl"
    assert run_main(stock, "--out", "15" + "00" * 63, "--jsonl", str(log), "--json") == 0
    stop(stock)
    err = capsys.readouterr()
    assert "identity 08e4:014a (stock CDJ-2000)" in err.err
    assert "byte 0: 00 -> 40 +0x40" in err.err
    assert stock.outs == [bytes([0x15]) + bytes(63)]            # no keep-alive: no handshake
    summary = json.loads(err.out)
    assert summary["in"] == 3 and summary["changed"] == 3 and "handshake_stages" not in summary
    kinds = [json.loads(line)["kind"] for line in log.read_text().splitlines()]
    assert kinds.count("in") == 3 and "descriptor" in kinds and "out" in kinds


def test_nxs2_handshake_end_to_end(nxs2, capsys):
    # the NXS2 identity: the stand-in's device descriptor says 2B73:0005
    base_device = base.DEVICE
    try:
        base.DEVICE = base_device[:8] + struct.pack("<HH", 0x2B73, 5) + base_device[12:]
        assert run_main(nxs2, "--out", "21" + "00" * 63, "--json") == 0
    finally:
        base.DEVICE = base_device
    stop(nxs2)
    out = capsys.readouterr()
    summary = json.loads(out.out)
    assert summary["accepted"] and summary["hash_a_ok"] is True
    assert summary["handshake_stages"] == ["0x11", "0x13", "0x15"]
    assert nxs2.seen == [0x12, 0x14]
    assert bytes([0x21]) + bytes(63) in nxs2.outs                # --out went after the ack
    assert bytes(64) in nxs2.outs                                # the keep-alive
    assert nxs2.outs.index(bytes([0x21]) + bytes(63)) > nxs2.outs.index(
        next(o for o in nxs2.outs if h.parse(o) and h.parse(o)[0] == 0x14))


def test_play_a_recorded_stream_at_a_rate(stock, tmp_path):
    records = [bytes([i]) * 64 for i in range(1, 9)]
    path = tmp_path / "packets.bin"
    path.write_bytes(b"".join(records) + b"\x01\x02")           # a ragged tail is dropped
    assert run_main(stock, "--play", str(path), "--rate", "100") == 0
    stop(stock)
    assert stock.outs == records


def test_uhid_framing_and_pump():
    a, b = socket.socketpair()                                  # stand-in for /dev/uhid

    class D:
        desc = DESC

        class rep:
            vid, pid = 0x08E4, 0x014A

    def read_event():
        data = b""
        while len(data) < h.UHID_EVENT_SIZE:
            data += b.recv(h.UHID_EVENT_SIZE - len(data))
        return data

    u = h.Uhid(D, "PIONEER CDJ-2000", fd=a.fileno())
    event = read_event()
    assert struct.unpack_from("<I", event)[0] == h.UHID_CREATE2 == 11
    name, _, _, rd_size, bus, vid, pid, _, _ = struct.unpack_from("<128s64s64sHHIIII", event, 4)
    assert name.rstrip(b"\0") == b"PIONEER CDJ-2000" and (vid, pid, bus) == (0x08E4, 0x014A, 3)
    assert rd_size == len(DESC) and event[4 + 276:4 + 276 + rd_size] == DESC

    u.report(b"\x01\x02\x03")
    event = read_event()
    assert struct.unpack_from("<I", event)[0] == h.UHID_INPUT2 == 12
    assert struct.unpack_from("<H", event, 4)[0] == 3 and event[6:9] == b"\x01\x02\x03"

    # an output report whose last bytes are zero keeps them (the size field decides)
    body = (b"\x15\x00\x00").ljust(h.UHID_DATA_SIZE, b"\0") + struct.pack("<HB", 3, 1)
    b.sendall(h.uhid_event(h.UHID_OUTPUT, body))
    assert u.pump() == [b"\x15\x00\x00"]
    assert u.pump() == []

    b.sendall(h.uhid_event(h.UHID_GET_REPORT, struct.pack("<IBB", 77, 0, 0)))
    assert u.pump() == []
    reply = read_event()
    assert struct.unpack_from("<IIHH", reply) == (h.UHID_GET_REPORT_REPLY, 77, 5, 0)
    a.close()
    b.close()


def test_parse_press():
    assert h.parse_press("16.1@20") == (20.0, "16.1", 300)
    assert h.parse_press("link@5:150") == (5.0, "link", 150)
    with pytest.raises(ValueError):
        h.parse_press("link")
