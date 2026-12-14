# SPDX-License-Identifier: GPL-2.0-or-later
"""link_impair: the switch-fault rules on synthetic frames, and two decks on a real (unix) socket. No emulator."""

import json
import os
import shutil
import socket
import struct
import tempfile
import time
from pathlib import Path

import pytest

from tools.cdj_main import link_hub as LH
from tools.cdj_main import link_impair as LI

MAC_A, MAC_B = bytes.fromhex("020000000002"), bytes.fromhex("020000000003")


def frame(src_mac, sport, dport, payload, proto=17, dst_mac=b"\xff" * 6):
    """An IPv4 UDP (or, proto 6, a bare TCP header) frame from SRC_MAC."""
    l4 = (struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) if proto == 17
          else struct.pack("!HHIIBBHHH", sport, dport, 0, 0, 0x50, 0x10, 0xFFFF, 0, 0)) + payload
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(l4), 0, 0, 64, proto, 0,
                     bytes([169, 254, 0, src_mac[-1]]), bytes([169, 254, 255, 255]))
    return dst_mac + src_mac + b"\x08\x00" + ip + l4


def prodj(src_mac, port, kind):
    return frame(src_mac, port, port, LH.PRODJ_MAGIC + bytes([kind]) + b"\0" * 30)


@pytest.fixture
def workdir():
    path = Path(tempfile.mkdtemp(prefix="imp", dir="/tmp"))      # a unix socket path must stay short
    yield path
    shutil.rmtree(path, ignore_errors=True)


def hub_with(workdir, rules):
    path = workdir / "rules.json"
    path.write_text(json.dumps({"rules": rules}))
    return LI.ImpairHub(workdir, f"unix:{workdir}/h.sock", 2, path, 1)


def test_drop_delay_and_dup(workdir):
    hub = hub_with(workdir, [
        {"from": 1, "to": 2, "src": "A", "port": 50002, "drop": 1.0},
        {"src": "A", "port": 50001, "delay_ms": 10, "dup": 1.0, "extra_ms": 3}])
    try:
        st, bt = prodj(MAC_A, 50002, 0x0A), prodj(MAC_A, 50001, 0x28)
        assert hub.plan("A", "B", 1_500_000_000, st) == []
        assert hub.plan("A", "B", 2_000_000_000, st) == [2_000_000_000]        # "to" is exclusive
        assert hub.plan("A", "B", 0, bt) == [10_000_000, 13_000_000]
        assert hub.plan("B", "A", 0, bt) == [0]
        assert hub.counts == {"r0:drop": 1, "r1:delay": 1, "r1:dup": 1}
    finally:
        hub.close()


def test_a_late_port_and_jitter(workdir):
    hub = hub_with(workdir, [{"dst": "B", "to": 12, "drop": 1.0},
                             {"port": 50001, "delay_ms": [20, 120]}])
    try:
        bt = prodj(MAC_A, 50001, 0x28)
        assert hub.plan("A", "B", 11_999_000_000, bt) == [] and hub.plan("C", "B", 0, bt) == []
        late = [hub.plan("A", "C", 0, bt)[0] for _ in range(50)]
        assert all(20_000_000 <= s <= 120_000_000 for s in late) and len(set(late)) > 40
    finally:
        hub.close()


def test_type_proto_ports_and_min_len(workdir):
    hub = hub_with(workdir, [{"type": 0x28, "drop": 1.0},
                             {"proto": "tcp", "sport": 1051, "min_len": 60, "drop": 1.0},
                             {"proto": "udp", "sport": 2049, "delay_ms": 5}])
    try:
        assert hub.plan("A", "B", 0, prodj(MAC_A, 50001, 0x28)) == []
        assert hub.plan("A", "B", 0, prodj(MAC_A, 50002, 0x0A)) == [0]
        ack, data = frame(MAC_A, 1051, 40000, b"", proto=6), frame(MAC_A, 1051, 40000, b"x" * 20, proto=6)
        assert hub.plan("A", "B", 0, ack) == [0] and hub.plan("A", "B", 0, data) == []      # empty ACK left alone
        assert hub.plan("A", "B", 0, frame(MAC_A, 1051, 40000, b"x" * 20)) == [0]          # udp, not tcp
        assert hub.plan("A", "B", 0, frame(MAC_A, 2049, 700, b"nfs")) == [5_000_000]
        arp = MAC_A + b"\xff" * 6 + b"\x08\x06" + b"\0" * 28
        assert hub.plan("A", "B", 0, arp) == [0]
    finally:
        hub.close()


def test_rules_file_is_read_again_and_a_bad_one_keeps_the_last(workdir):
    hub = hub_with(workdir, [{"drop": 1.0}])
    try:
        bt = prodj(MAC_A, 50001, 0x28)
        assert hub.plan("A", "B", 0, bt) == []
        path = workdir / "rules.json"
        path.write_text(json.dumps({"rules": [{"name": "late", "delay_ms": 1}]}))
        os.utime(path, (time.time() + 5, time.time() + 5))
        hub.load_rules()
        assert hub.plan("A", "B", 0, bt) == [1_000_000] and hub.counts["late:delay"] == 1
        path.write_text("{not json")
        os.utime(path, (time.time() + 10, time.time() + 10))
        hub.load_rules()
        assert hub.plan("A", "B", 0, bt) == [1_000_000]
        assert "rules-error" in (workdir / "events.jsonl").read_text()
    finally:
        hub.close()


def read_msgs(hub, sock, until):
    """Turn the hub's loop and collect its CDJC messages (kind, guest ns, payload) until UNTIL(msgs) or 5 s."""
    buf, msgs, end = bytearray(), [], time.time() + 5
    sock.settimeout(0.05)
    while time.time() < end and not until(msgs):
        hub.poll(0.01)
        hub.update_grants()
        try:
            buf += sock.recv(65536)
        except socket.timeout:
            continue
        while len(buf) >= LH.SYNC_HEADER:
            kind, (t, size) = buf[4], struct.unpack_from("<QI", buf, 8)
            if len(buf) < LH.SYNC_HEADER + size:
                break
            msgs.append((kind, t, bytes(buf[LH.SYNC_HEADER:LH.SYNC_HEADER + size])))
            del buf[:LH.SYNC_HEADER + size]
    return msgs


def connect(workdir):
    deck = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    deck.connect(f"{workdir}/h.sock")
    return deck


def send(deck, kind, t, payload=b""):
    deck.sendall(b"CDJC" + bytes([kind, 0, 0, 0]) + struct.pack("<QI", t, len(payload)) + payload)


def test_two_decks_on_the_segment(workdir):
    hub = hub_with(workdir, [{"name": "beats", "src": "A", "port": 50001, "delay_ms": 30}])
    a, b = connect(workdir), None
    try:
        hub.poll(0.05)
        b = connect(workdir)
        hub.poll(0.05)
        for deck in (a, b):
            send(deck, LH.SYNC_HELLO, 0)
        send(b, LH.SYNC_FRAME, 1_000, prodj(MAC_B, 50000, 0x06))       # B's first frame names it
        read_msgs(hub, a, lambda ms: any(k == LH.SYNC_FRAME for k, _, _ in ms))
        send(a, LH.SYNC_FRAME, 2_000_000, prodj(MAC_A, 50001, 0x28))
        got = read_msgs(hub, b, lambda ms: any(k == LH.SYNC_FRAME and p[6:12] == MAC_A for k, _, p in ms))
    finally:
        for deck in (a, b):
            if deck:
                deck.close()
        summary = hub.summary()
        hub.close()
    (t, _), = [(t, p) for k, t, p in got if k == LH.SYNC_FRAME and p[6:12] == MAC_A]
    assert t == 32_000_000 and summary["impair"] == {"beats:delay": 1}
