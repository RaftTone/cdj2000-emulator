# SPDX-License-Identifier: GPL-2.0-or-later
"""link_hub's packet helpers and boot_vm's flash MAC record, on synthetic frames."""

import socket
import struct

from tools.cdj_main import link_hub
from tools.cdj_main.boot_vm import FLASH_SIZE, MAC_SECTOR, flash_with_mac

SRC_MAC = bytes.fromhex("00e036d1bef9")
DECK_MAC = bytes.fromhex("020000000002")


def udp_frame(port, payload, dst_mac=b"\xff" * 6, dst_ip="169.254.255.255"):
    udp = struct.pack("!HHHH", port, port, 8 + len(payload), 0x1234) + payload
    ip = bytearray(struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0,
                               socket.inet_aton("169.254.190.249"), socket.inet_aton(dst_ip)))
    ip[10:12] = struct.pack("!H", link_hub.ip_checksum(bytes(ip)))
    return dst_mac + SRC_MAC + b"\x08\x00" + bytes(ip) + udp


def prodj(kind, size, fields):
    payload = bytearray(link_hub.PRODJ_MAGIC + bytes([kind]) + b"\0" + b"CDJ-2000".ljust(20, b"\0"))
    payload += b"\0" * (size - len(payload))
    for offset, value in fields.items():
        payload[offset] = value
    return bytes(payload)


def test_describe_names_and_players():
    keepalive = udp_frame(50000, prodj(0x06, 0x36, {0x24: 1}))
    kind = link_hub.describe(keepalive)
    assert kind["port"] == 50000 and kind["type"] == 6
    assert kind["name"] == "CDJ-2000" and kind["player"] == 1
    status = udp_frame(50002, link_hub.PRODJ_MAGIC + b"\x0a" + b"CDJ-2000".ljust(20, b"\0")
                       + b"\0" * 0x20)
    assert link_hub.describe(status)["name"] == "CDJ-2000"


def test_renumber_only_player_fields():
    status = udp_frame(50002, prodj(0x0A, 0xD0, {0x21: 1, 0x24: 1, 0x28: 1, 0x2A: 1}))
    moved = link_hub.udp(link_hub.renumber(status, 1, 2))[2]
    assert (moved[0x21], moved[0x24], moved[0x28], moved[0x2A]) == (2, 2, 2, 1)
    beat = udp_frame(50001, prodj(0x28, 0x60, {0x21: 1, 0x5F: 1, 0x26: 1}))
    moved = link_hub.udp(link_hub.renumber(beat, 1, 2))[2]
    assert (moved[0x21], moved[0x5F], moved[0x26]) == (2, 2, 1)
    other = udp_frame(50000, prodj(0x06, 0x36, {0x24: 7}))
    assert link_hub.renumber(other, 1, 2) == other


def test_readdress_keeps_a_valid_ip_header():
    unicast = udp_frame(50002, prodj(0x0A, 0xD0, {}), dst_mac=bytes(6), dst_ip="169.254.17.231")
    out = link_hub.readdress(unicast, DECK_MAC, socket.inet_aton("169.254.0.2"))
    assert out[0:6] == DECK_MAC and out[30:34] == socket.inet_aton("169.254.0.2")
    assert link_hub.ip_checksum(out[14:34]) == 0
    broadcast = udp_frame(50001, prodj(0x28, 0x60, {}))
    assert link_hub.readdress(broadcast, DECK_MAC, b"\0" * 4) == broadcast


def test_proxy_arp_answers_for_replayed_senders(tmp_path):
    hub = link_hub.Hub(tmp_path, "127.0.0.1:0")
    try:
        hub.record(udp_frame(50000, prodj(0x06, 0x36, {0x24: 2})), "replay")
        request = (b"\xff" * 6 + DECK_MAC + b"\x08\x06" + bytes.fromhex("0001080006040001")
                   + DECK_MAC + socket.inet_aton("169.254.0.2") + bytes(6)
                   + socket.inet_aton("169.254.190.249"))
        reply = hub.proxy_arp(request)
        assert reply[0:6] == DECK_MAC and reply[20:22] == b"\x00\x02"
        assert reply[22:28] == SRC_MAC and reply[28:32] == socket.inet_aton("169.254.190.249")
        request = request[:38] + socket.inet_aton("169.254.9.9")
        assert hub.proxy_arp(request) is None
    finally:
        hub.close()


def test_pcap_round_trip(tmp_path):
    frame = udp_frame(50001, prodj(0x28, 0x60, {0x21: 1}))
    path = tmp_path / "x.pcap"
    path.write_bytes(link_hub.pcap_header() + link_hub.pcap_record(1.5, frame))
    assert link_hub.read_pcap(path) == [(1.5, frame)]


def test_flash_with_mac(tmp_path):
    image = tmp_path / "main.bin"
    image.write_bytes(b"\x11" * 1000)
    assert flash_with_mac(image, None, tmp_path / "out.bin") == image
    out = flash_with_mac(image, "02:00:00:00:00:03", tmp_path / "out.bin")
    data = out.read_bytes()
    assert len(data) == FLASH_SIZE and data[:1000] == b"\x11" * 1000
    assert data[MAC_SECTOR:MAC_SECTOR + 6] == struct.pack("<3H", 0x0200, 0x0000, 0x0003)
    assert set(data[MAC_SECTOR + 6:MAC_SECTOR + 0x2000]) == {0xFF}


def test_set_peer_count_only_touches_keepalives():
    keepalive = udp_frame(50000, prodj(0x06, 0x36, {0x24: 2, 0x30: 2}))
    out = link_hub.set_peer_count(keepalive, 3)
    assert link_hub.udp(out)[2][0x30] == 3
    status = udp_frame(50002, prodj(0x0A, 0xD0, {0x30: 2}))
    assert link_hub.set_peer_count(status, 3) == status


def test_a_deck_that_leaves_does_not_freeze_the_one_that_stays(tmp_path):
    hub = link_hub.SyncHub(tmp_path, "127.0.0.1:0", decks=2, replay=None, replay_delay=0)
    try:
        a, b = object(), object()
        hub.clients[a] = dict(id=1, t=5, promise=7_000, granted=-1, joined=True, rx=0, tx=0)
        hub.clients[b] = dict(id=2, t=3, promise=4_000, granted=-1, joined=True, rx=0, tx=0)
        assert hub.grant(a) == 4_000
        hub.clients[a]["granted"] = 4_000
        hub.drop = lambda conn: hub.clients.pop(conn)       # no socket in this test
        hub.drop(b)
        assert hub.grant(a) == link_hub.NEVER > hub.clients[a]["granted"]
    finally:
        hub.clients.clear()
        hub.close()


def test_sync_grants_the_least_promise_of_the_others(tmp_path):
    hub = link_hub.SyncHub(tmp_path, "127.0.0.1:0", decks=2, replay=None, replay_delay=0)
    try:
        a, b = object(), object()
        hub.clients[a] = dict(id=1, t=5, promise=7_000, granted=-1, joined=True, rx=0, tx=0)
        assert hub.grant(a) == 0            # held until both have joined
        hub.clients[b] = dict(id=2, t=3, promise=4_000, granted=-1, joined=True, rx=0, tx=0)
        assert hub.grant(a) == 4_000 and hub.grant(b) == 7_000
        del hub.clients[b]                      # deck B's machine is closed
        assert hub.grant(a) == link_hub.NEVER   # alone: nothing can reach it, and it is not held again
    finally:
        hub.clients.clear()
        hub.close()


def sync_hub(tmp_path):
    return link_hub.SyncHub(tmp_path, "127.0.0.1:0", decks=2, replay=None, replay_delay=0)


def deck(hub, ident):
    """A connected deck: the hub's end is registered, the other end is returned to read what the hub sends."""
    here, there = socket.socketpair()
    hub.clients[here] = dict(id=ident, buffer=bytearray(), out=bytearray(), events=1, rx=0, tx=0, t=0, promise=0, granted=-1, joined=False)
    hub.sel.register(here, 1, "deck")
    return here, there


def sent(sock):
    """[(kind, t, payload)] the hub wrote to a deck."""
    sock.setblocking(False)
    try:
        data = sock.recv(1 << 20)
    except BlockingIOError:
        data = b""
    out = []
    while data:
        t, size = struct.unpack_from("<QI", data, 8)
        out.append((data[4], t, data[20:20 + size]))
        data = data[20 + size:]
    return out


def send_time(hub, conn, t, promise):
    hub.message(conn, hub.clients[conn], link_hub.SYNC_TIME, t, struct.pack("<Q", promise))


def test_a_deck_that_stays_is_granted_a_little_past_its_own_time_not_never_after_a_peer_left(tmp_path):
    hub = sync_hub(tmp_path)
    try:
        a, a_end = deck(hub, 1)
        b, b_end = deck(hub, 2)
        for conn in (a, b):
            hub.message(conn, hub.clients[conn], link_hub.SYNC_HELLO, 0, b"")
        send_time(hub, a, 50, 60)
        send_time(hub, b, 40, 55)
        hub.update_grants()
        hub.drop(b)                                    # a real drop: the deck's socket closes
        send_time(hub, a, 5_000_000_000, 5_000_000_100)
        assert hub.grant(a) == 5_000_000_000 + link_hub.GHOST_NS < link_hub.NEVER
    finally:
        hub.close()


def test_a_deck_that_boots_again_runs_on_its_own_clock_from_zero(tmp_path):
    hub = sync_hub(tmp_path)
    try:
        a, a_end = deck(hub, 1)
        b, b_end = deck(hub, 2)
        for conn in (a, b):
            hub.message(conn, hub.clients[conn], link_hub.SYNC_HELLO, 0, b"")
        hub.update_grants()
        hub.drop(b)
        send_time(hub, a, 90_000_000_000, 90_000_000_500)

        c, c_end = deck(hub, 3)                          # the peer, switched on again: its clock starts at 0
        hub.update_grants()
        assert sent(c_end) == []                         # no grant in the others' time before its hello
        hub.message(c, hub.clients[c], link_hub.SYNC_HELLO, 0, b"")
        assert hub.clients[c]["offset"] == 90_000_000_500
        hub.update_grants()
        assert [m for m in sent(c_end) if m[0] == link_hub.SYNC_TIME] == [(link_hub.SYNC_TIME, 0, struct.pack("<Q", 0))]
        send_time(hub, a, 91_000_000_000, 91_000_000_000)        # A moves on: C may follow, in C's own time
        hub.update_grants()
        assert sent(c_end) == [(link_hub.SYNC_TIME, 999_999_500, struct.pack("<Q", 999_999_500))]
        # a frame C sends is stamped in the hub's time, and one A sends reaches C in C's
        frame = udp_frame(50000, prodj(0x06, 0x36, {0x24: 1}))
        hub.message(c, hub.clients[c], link_hub.SYNC_FRAME, 1_000_000, frame)
        assert hub.clients[c]["promise"] == 90_000_000_500 + 1_000_000
        hub.message(a, hub.clients[a], link_hub.SYNC_FRAME, 91_000_000_000, frame)
        assert sent(c_end)[-1][:2] == (link_hub.SYNC_FRAME, 999_999_500)
    finally:
        hub.close()
