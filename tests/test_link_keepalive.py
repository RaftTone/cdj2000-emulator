# SPDX-License-Identifier: GPL-2.0-or-later
import pytest
from tools.cdj_main.link_keepalive import interfaces, keepalive, main, parse, pick

MAC = bytes.fromhex('00e04c272698')
IP = bytes([169,254,250,8])
# Player 1's keep-alive as captured on 26.10.2026.
CDJ = bytes.fromhex('5173707431576d4a4f4c0600' '43444a2d32303030' + '00'*12
                    + '01020036' '0102' '00e036d1bef9' 'a9febef9' '020000000100')

IFCONFIG = '''lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether de:55:7e:28:92:c8
\tinet 10.0.0.60 netmask 0xffffff00 broadcast 10.0.0.255
en24: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 00:e0:4c:27:26:98
\tinet6 fe80::48:4b12:f80e:1149%en24 prefixlen 64 secured scopeid 0x1c
\tinet 169.254.250.8 netmask 0xffff0000 broadcast 169.254.255.255
'''

LINUX = '''eth0: flags=4163<UP,BROADCAST,RUNNING,MULTICAST>  mtu 1500
        inet 169.254.250.8  netmask 255.255.0.0  broadcast 169.254.255.255
        ether 00:e0:4c:27:26:98  txqueuelen 1000  (Ethernet)
'''


def test_keepalive_layout():
    p = keepalive(5, MAC, IP, b'KEEPALIVE', 3)
    assert len(p) == 0x36 and p[:10] == b'Qspt1WmJOL' and p[10] == 6
    assert p[0x0C:0x20] == b'KEEPALIVE'.ljust(20, b'\0')
    assert p[0x22:0x24] == b'\x00\x36' and p[0x24] == 5
    assert p[0x26:0x2C] == MAC and p[0x2C:0x30] == IP and p[0x30] == 3
    assert parse(p) == (5, 'KEEPALIVE', '169.254.250.8', 3)

def test_parse_real_cdj():
    assert parse(CDJ) == (1, 'CDJ-2000', '169.254.190.249', 2)
    assert parse(CDJ[:-1]) is None and parse(b'x'*54) is None

@pytest.mark.parametrize('args', [(0, MAC, IP), (256, MAC, IP), (5, MAC[:5], IP), (5, MAC, IP, b'x'*21)])
def test_keepalive_rejects(args):
    with pytest.raises(ValueError):
        keepalive(*args)

def test_interfaces_and_pick():
    found = interfaces(IFCONFIG)
    assert found['en24'] == ('169.254.250.8', MAC, '169.254.255.255')
    assert found['lo0'] == ('127.0.0.1', bytes(6), '127.255.255.255')
    assert pick(found, None) == 'en24' and pick(found, 'en0') == 'en0'
    with pytest.raises(SystemExit):
        pick(found, 'en9')
    with pytest.raises(SystemExit):
        pick({k: v for k, v in found.items() if k != 'en24'}, None)


def test_interfaces_linux_dotted_netmask():
    assert interfaces(LINUX) == {'eth0': ('169.254.250.8', MAC, '169.254.255.255')}


@pytest.mark.parametrize('argv, message', [
    (['--ip', '169.254.250.8'], '--ip needs --mac'),
    (['--ip', '10.0.0.5', '--mac', '00:e0:4c:27:26:98'], '--broadcast is needed'),
    (['--ip', '169.254.250.8', '--mac', '00:e0:4c:27:26:98', '--device', '0'], 'device 1..255'),
])
def test_explicit_address_is_checked_before_any_socket(argv, message):
    with pytest.raises((SystemExit, ValueError), match=message):
        main(argv)
