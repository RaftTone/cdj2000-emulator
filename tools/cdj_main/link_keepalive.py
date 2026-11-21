"""Announce one more Pro DJ Link device from this machine, so real CDJ-2000s send it their status.

A CDJ-2000 on 4.34 (4.33 with the mod; stock 4.33 not tried) unicasts its status (UDP 50002)
only to the peers it took from keep-alives (UDP 50000), and it does not take ShowKontrol, which
announces itself as device 177 or 190: the decks' keep-alive peer count (byte 0x30) stays at the
number of players.  A keep-alive with a low device number from the same IP is taken (5, 3 and
0x11 tried on 26.10.2026), and the status then reaches every program bound to 50002 on this IP,
ShowKontrol included.

Run it on the machine that runs ShowKontrol, on the interface that faces the decks:

    python -m tools.cdj_main.link_keepalive              # the one 169.254.x.x interface
    python -m tools.cdj_main.link_keepalive --iface en24 --device 5
    python -m tools.cdj_main.link_keepalive --ip 169.254.250.8 --mac 00:e0:4c:27:26:98   # no ifconfig (Windows)

It sends one broadcast keep-alive every 1.5 s, listens to the others' keep-alives next to
ShowKontrol (shared port 50000) and prints each device as it comes and goes.  Ctrl-C stops it;
the decks forget it after a few seconds.  ShowKontrol's own number (177 or 190 so far) shows up
as a seen device.
"""
import argparse
import ipaddress
import re
import select
import signal
import socket
import subprocess
import sys
import time

MAGIC = b'Qspt1WmJOL'
PORT = 50000
INTERVAL = 1.5
GONE = 6.0


def keepalive(device, mac, ip, name=b'KEEPALIVE', peers=1):
    if not 1 <= device <= 255 or len(mac) != 6 or len(ip) != 4 or len(name) > 20:
        raise ValueError('device 1..255, 6-byte MAC, 4-byte IP, name of 20 bytes at most')
    return (MAGIC + bytes([0x06, 0x00]) + name.ljust(20, b'\0')
            + bytes([1, 2, 0, 0x36, device, 1]) + mac + ip + bytes([peers, 0, 0, 0, 1, 0]))


def parse(packet):
    """(device, name, ip, peers) of a 54-byte keep-alive, else None."""
    if len(packet) != 0x36 or packet[:10] != MAGIC or packet[10] != 0x06:
        return None
    return (packet[0x24], packet[0x0C:0x20].split(b'\0')[0].decode('ascii', 'replace'),
            str(ipaddress.IPv4Address(packet[0x2C:0x30])), packet[0x30])


def interfaces(text):
    """{name: (ip, mac, broadcast)} for the IPv4 interfaces in macOS ifconfig output."""
    found, name, mac, inet = {}, None, bytes(6), None
    for line in text.splitlines() + ['x: ']:   # the sentinel closes the last interface
        head = re.match(r'^(\S+?):\s', line)
        if head:
            if name and inet:   # ether comes before inet on macOS and after it on Linux
                found[name] = (inet[0], mac, inet[1])
            name, mac, inet = head.group(1), bytes(6), None
            continue
        ether = re.search(r'\bether ([0-9a-f:]{17})', line)
        if ether:
            mac = bytes.fromhex(ether.group(1).replace(':', ''))
        m = re.search(r'\binet (\d+\.\d+\.\d+\.\d+)\s+netmask (0x[0-9a-f]+|\d+\.\d+\.\d+\.\d+)(?:\s+broadcast (\S+))?', line)
        if m and name:
            ip, mask = ipaddress.IPv4Address(m.group(1)), m.group(2)
            mask = int(mask, 16) if mask.startswith('0x') else int(ipaddress.IPv4Address(mask))
            net = ipaddress.IPv4Network(f'{ip}/{bin(mask).count("1")}', strict=False)
            inet = (str(ip), m.group(3) or str(net.broadcast_address))
    return found


def pick(found, iface):
    if iface:
        if iface not in found:
            raise SystemExit(f'{iface}: no IPv4 address (have: {", ".join(found) or "none"})')
        return iface
    local = [n for n, (ip, _, _) in found.items() if ip.startswith('169.254.')]
    if len(local) != 1:
        raise SystemExit(f'pass --iface: {len(local)} link-local interfaces ({", ".join(local) or "none"})')
    return local[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--iface', help='interface facing the decks (default: the one 169.254.x.x interface)')
    ap.add_argument('--ip', help='announce from this IPv4 address instead of looking an interface up (needs --mac)')
    ap.add_argument('--mac', help='MAC address for --ip, aa:bb:cc:dd:ee:ff')
    ap.add_argument('--broadcast', help='broadcast address for --ip (default: the /16 of a 169.254.x.x address)')
    ap.add_argument('--device', type=lambda s: int(s, 0), default=5,
                    help='device number to announce (default 5; not 1..4 if those are players)')
    ap.add_argument('--name', default='KEEPALIVE', help='name in the keep-alive, 20 ASCII characters at most')
    args = ap.parse_args(argv)

    if args.ip:
        if not args.mac:
            raise SystemExit('--ip needs --mac')
        mac = bytes.fromhex(args.mac.replace(':', '').replace('-', ''))
        ip = str(ipaddress.IPv4Address(args.ip))
        broadcast = args.broadcast or ('169.254.255.255' if ip.startswith('169.254.') else None)
        if not broadcast:
            raise SystemExit('--broadcast is needed for an address outside 169.254.0.0/16')
        iface = args.iface or ip
    else:
        try:
            found = interfaces(subprocess.run(['ifconfig'], capture_output=True, text=True).stdout)
        except FileNotFoundError:
            raise SystemExit('no ifconfig here; pass --ip and --mac')
        iface = pick(found, args.iface)
        ip, mac, broadcast = found[iface]
    keepalive(args.device, mac, bytes(4), args.name.encode('ascii'))   # checks the arguments before any socket

    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    tx.bind((ip, 0))
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, 'SO_REUSEPORT'):   # Windows has none; SO_REUSEADDR shares the port there
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    try:
        rx.bind(('', PORT))
    except OSError as e:
        raise SystemExit(f'port {PORT}: {e} (another program holds it without sharing)')
    print(f'{iface} {ip} -> {broadcast}:{PORT}: device {args.device} "{args.name}", every {INTERVAL} s; Ctrl-C stops',
          flush=True)

    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)   # a background job has SIGINT ignored; kill sends TERM

    seen, due = {}, 0.0   # (device, ip) -> [name, peers, last]
    try:
        while True:
            now = time.monotonic()
            if now >= due:
                tx.sendto(keepalive(args.device, mac, ipaddress.IPv4Address(ip).packed, args.name.encode('ascii'),
                                    min(255, 1 + len(seen))), (broadcast, PORT))
                due = now + INTERVAL
            for key in [k for k, v in seen.items() if now - v[2] > GONE]:
                print(f'gone: device {key[0]} "{seen.pop(key)[0]}" {key[1]}', flush=True)
            if not select.select([rx], [], [], max(0.0, min(due, now + 0.5) - now))[0]:
                continue
            got = parse(rx.recvfrom(2048)[0])
            if not got:
                continue
            device, name, peer_ip, peers = got
            if (device, peer_ip) == (args.device, ip):
                continue
            if device == args.device:
                print(f'warning: {peer_ip} "{name}" also announces device {device}; pass another --device', flush=True)
            old = seen.get((device, peer_ip))
            if old is None or old[1] != peers:
                print(f'{"seen" if old is None else "now"}: device {device} "{name}" {peer_ip}, counts {peers} devices',
                      flush=True)
            seen[(device, peer_ip)] = [name, peers, time.monotonic()]
    except KeyboardInterrupt:
        print('stopped; the decks drop this device in a few seconds', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
