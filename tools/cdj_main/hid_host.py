"""A HID host for the CDJ-2000's USB-B socket: descriptor, handshake, reports, bridge.

    CDJ_USBB_HOST=5990 qemu-system-sh4 -M cdj2000-main ...         # the deck
    python -m tools.cdj_main.hid_host --port 5990 --seconds 60     # the computer

It builds on tools/cdj_main/usbb_host.py (the enumeration and the UDP host
interface of the M66291GP model) and does what a DJ program does once the deck
is in CONTROL MODE:

* fetches the HID report descriptor and decodes it (report sizes, usages);
* with the CDJ-2000NXS2 identity (2B73:0005, the mod's `-hid` profiles) runs the
  Pioneer handshake: deck 0x11 announce, host 0x12 challenge, deck 0x13 reply,
  host 0x14 reply, deck 0x15 ack, then an all-zero keep-alive report every
  0.4 s.  With the stock identity (08E4:014A) there is no handshake: the deck
  sends its 20-byte input report as soon as it is in CONTROL MODE;
* reads the HID input reports (buttons, jog, pitch) and prints what changed
  between two reports, byte and bit; reads the USB-MIDI endpoint (SysEx replies);
* sends HID output reports: `--out HEX` once, `--play FILE --rate 125` a recorded
  stream of 64-byte reports at a steady rate (read as data);
* `--press NAME@SECONDS` presses a panel key through the emulator's input
  channel (CDJ_INPUT_PORT, `--panel-port`), so a run shows which key makes
  which report change;
* `--bridge uhid` (Linux, /dev/uhid) makes the deck a HID device of this computer.

`--jsonl FILE` logs every report with its time.  The pieces (`HidDeck`,
`Handshake`, `describe_report_descriptor`, `Uhid`) can be imported by a script.

The handshake frames and the three things a host must do for the NXS2 model
(repeat the host's own product string in 0x14, a one-packet 0x14 carries fragment
header 1 of 1, a report every ~0.4 s from the 0x12 on) come from P2GR's HID mode
for Stijn Jacobs' CDJ-2000NXS2 emulator (cdj-nxs2-qemu PR #15,
scripts/net/hid_handshake_host.py and usb_hid_port.py), with RaftTone's two fixes
there (the report descriptor is asked for with bmRequestType 0x81, handshake
reports are named by byte 6).  The frame layout and the hash recipe are
Nikolaus Einhauser's (swiftb0y, CDJHidProtocol).  The UHID bridge is P2GR's, with
the size field of an output event read instead of stripping trailing zeros.
Written by RaftTone.

What works where: everything but `--bridge` is plain sockets and runs on Linux,
macOS and Windows.  A virtual HID device needs a kernel driver: Linux has
/dev/uhid built in; macOS (a DriverKit extension or an entitlement Apple hands out
by application) and Windows (a Virtual HID Framework driver, or USB/IP as in
P2GR's usbip_server.py in cdj-nxs2-qemu) are not done here.

Copyright (C) 2026 RaftTone
SPDX-License-Identifier: GPL-2.0-or-later
"""
from __future__ import annotations

import argparse
import json
import os
import select
import struct
import sys
import time

from tools.cdj_main import usbb_host as ub

STOCK_VID, STOCK_PID = 0x08E4, 0x014A
NXS2_VID, NXS2_PID = 0x2B73, 0x0005
REPORT_LEN = 64                 # the NXS2 reports and every HID OUT report
MANUFACTURER = b"PioneerDJ"
PRODUCT = b"rekordbox"
DEVICE_ID = bytes.fromhex("02F2F4510ED30A2C1042")    # public table: PioneerDJ x CDJ2000NXS2
SECRET_PIONEERDJ = 0x680131FB                        # public table of manufacturer values
STAGES = {0x11: "announce", 0x12: "host challenge", 0x13: "deck reply",
          0x14: "host reply", 0x15: "ack"}


# ------------------------------------------------------------ report descriptor

_MAIN = {8: "Input", 9: "Output", 11: "Feature"}
_USAGE_PAGES = {1: "Generic Desktop", 6: "Generic Device", 7: "Keyboard", 8: "LED",
                9: "Button", 0xC: "Consumer", 0xFF00: "Vendor 0xff00"}


def describe_report_descriptor(desc: bytes):
    """Decode a HID report descriptor.

    Returns (lines, sizes): readable lines, and {(kind, report id): bits} for
    Input, Output and Feature (a report id of 0 means the descriptor has none).
    """
    lines, sizes = [], {}
    g = {"page": 0, "size": 0, "count": 0, "id": 0, "lmin": 0, "lmax": 0}
    usages, depth, i = [], 0, 0
    while i < len(desc):
        b = desc[i]
        if b == 0xFE:                               # long item: skip
            i += 3 + (desc[i + 1] if i + 1 < len(desc) else 0)
            continue
        n = (0, 1, 2, 4)[b & 3]
        kind, tag = (b >> 2) & 3, b >> 4
        raw = desc[i + 1:i + 1 + n]
        val = int.from_bytes(raw, "little")
        sval = int.from_bytes(raw, "little", signed=True) if n else 0
        i += 1 + n
        pad = "  " * depth
        if kind == 1:                               # global
            if tag == 0:
                g["page"] = val
                lines.append(f"{pad}Usage Page {_USAGE_PAGES.get(val, hex(val))}")
            elif tag == 1:
                g["lmin"] = sval
            elif tag == 2:
                g["lmax"] = sval if sval >= 0 or n == 4 else val
            elif tag == 7:
                g["size"] = val
            elif tag == 8:
                g["id"] = val
                lines.append(f"{pad}Report ID {val}")
            elif tag == 9:
                g["count"] = val
        elif kind == 2 and tag == 0:                # local: usage
            usages.append(val)
        elif kind == 0:                             # main
            if tag == 10:
                lines.append(f"{pad}Collection {val:#x} usage {usages[-1:] or '-'}")
                depth += 1
            elif tag == 12:
                depth = max(0, depth - 1)
            elif tag in _MAIN:
                bits = g["size"] * g["count"]
                key = (_MAIN[tag], g["id"])
                sizes[key] = sizes.get(key, 0) + bits
                flag = "Const" if val & 1 else "Data"
                lines.append(f"{pad}{_MAIN[tag]} ({flag}) {g['count']} x {g['size']} bits, "
                             f"range {g['lmin']}..{g['lmax']}, usages "
                             f"{[hex(u) for u in usages[:4]]}{'...' if len(usages) > 4 else ''}")
            usages = []
    return lines, sizes


# ------------------------------------------------------------------- handshake

def fnv1a(buf: bytes) -> int:
    h = 0x811C9DC5
    for b in buf:
        h = ((h ^ b) * 0x1000193) & 0xFFFFFFFF
    return h


def spread(buf: bytes) -> bytes:
    """Each byte as two nibbles (the NXS2 sends buffers of arguments 3, 4, 5 so)."""
    return bytes(n for b in buf for n in (b >> 4, b & 15))


def unspread(buf: bytes) -> bytes:
    return bytes((buf[i] << 4) | buf[i + 1] for i in range(0, len(buf) - 1, 2))


def tlv(t: int, payload: bytes) -> bytes:
    return bytes([t, len(payload) + 2]) + payload


def frame(stage: int, args: list, index: int = 1, total: int = 1) -> bytes:
    """Report id 0, 0xF0, a 2 + 2 byte fragment header, then [stage][length][arguments]."""
    body = tlv(stage, b"".join(args))
    return (bytes([0, 0xF0]) + struct.pack("<HH", index, total) + body).ljust(REPORT_LEN, b"\0")


def parse(report: bytes):
    """(stage, {argument type: payload}) of a handshake frame, or None."""
    if len(report) < 8 or report[0] != 0 or report[1] != 0xF0:
        return None
    stage, length = report[6], report[7]
    end = min(6 + length, len(report))
    args, p = {}, 8
    while p + 2 <= end:
        t, ln = report[p], report[p + 1]
        if ln < 2:
            break
        args[t] = bytes(report[p + 2:p + ln])
        p += ln
    return stage, args


class Handshake:
    """What a DJ program answers to the deck's handshake frames; no I/O.

    on_report(report) returns the reports to send back, as (bytes, label).
    """

    def __init__(self, urandom=os.urandom):
        self.urandom = urandom
        self.seed_a = b""
        self.stages = []            # the deck's stages in the order they came
        self.hash_ok = None         # did the deck's HashA match the public recipe
        self.accepted = False
        self.resets = 0             # all-zero reports from the deck after the ack
        self.deck_fw = None
        self.deck_names = (None, None)
        self.talking = False        # from the 0x12 on the deck wants a report every 0.4 s
        self.last_keepalive = 0.0

    def on_report(self, report: bytes):
        info = parse(report)
        if info is None:
            if self.talking and not any(report):
                self.resets += self.accepted
                self.accepted = False
            return []
        stage, args = info
        self.stages.append(stage)
        if stage == 0x11:
            version = args.get(1, b"")
            if len(version) == 2:
                self.deck_fw = f"{version[0]}.{version[1]}"
            self.seed_a = b"\0\0" + self.urandom(2) + b"\0\0" + self.urandom(2)
            self.talking, self.accepted = True, False
            return [(frame(0x12, [tlv(1, MANUFACTURER), tlv(2, PRODUCT),
                                  tlv(3, spread(self.seed_a))]),
                     f"0x12 challenge, SeedA={self.seed_a.hex()}")]
        if stage == 0x13:
            hash_a, seed_e = unspread(args.get(4, b"")), unspread(args.get(3, b""))
            self.deck_names = (args.get(1), args.get(2))
            if len(hash_a) != 4 or len(seed_e) != 4:
                self.hash_ok = False
                return []
            secret = struct.pack(">I", int.from_bytes(seed_e, "big") ^ SECRET_PIONEERDJ)
            self.hash_ok = fnv1a(self.seed_a + secret) == int.from_bytes(hash_a, "big")
            hash_e = fnv1a(seed_e + secret)
            # the product string repeats the host's own 0x12 string, not the deck's
            return [(frame(0x14, [tlv(1, MANUFACTURER), tlv(2, PRODUCT),
                                  tlv(4, spread(struct.pack(">I", hash_e))),
                                  tlv(5, spread(DEVICE_ID))]),
                     f"0x14 reply, HashE={hash_e:08x}")]
        if stage == 0x15:
            self.accepted = True
        return []

    def keepalive(self, now: float, every: float = 0.4):
        if self.talking and now - self.last_keepalive >= every:
            self.last_keepalive = now
            return [(bytes(REPORT_LEN), "keep-alive")]
        return []


def diff_reports(old: bytes, new: bytes) -> str:
    """'byte 5: 00 -> 40 (+0x40)' for every byte that changed."""
    if len(old) != len(new):
        return f"length {len(old)} -> {len(new)}"
    out = []
    for i, (a, b) in enumerate(zip(old, new)):
        if a != b:
            set_, clr = b & ~a, a & ~b
            bits = (f" +{set_:#04x}" if set_ else "") + (f" -{clr:#04x}" if clr else "")
            out.append(f"byte {i}: {a:02x} -> {b:02x}{bits}")
    return "; ".join(out)


# --------------------------------------------------------------------- the deck

class HidDeck:
    """The enumerated deck: its HID IN and OUT endpoints and its MIDI IN endpoint."""

    def __init__(self, port: int, say=print, attach_timeout: float = 180.0):
        self.bus = ub.Bus(port)
        self.host, self.rep = ub.enumerate_deck(self.bus, say, attach_timeout=attach_timeout)
        self.ep_in = self.ep_out = self.ep_midi = None
        self.mx_in, self.mx_out = 20, REPORT_LEN
        for _, cls, eps in self.rep.interfaces:
            for addr, kind, mxps, _ in eps:
                if cls == 3 and addr & 0x80 and self.ep_in is None:
                    self.ep_in, self.mx_in = addr & 15, mxps
                elif cls == 3 and not addr & 0x80 and self.ep_out is None:
                    self.ep_out, self.mx_out = addr & 15, mxps
                elif cls == 1 and addr & 0x80 and kind == 2 and self.ep_midi is None:
                    self.ep_midi = addr & 15
        self.desc = next(iter(self.rep.hid_report.values()), b"")

    @property
    def stock(self) -> bool:
        return (self.rep.vid, self.rep.pid) == (STOCK_VID, STOCK_PID)

    def read_in(self, timeout: float = 0.0):
        result, data = self.host._retry(ub.OP_IN, self.ep_in, length=self.mx_in, timeout=timeout)
        return bytes(data) if result == ub.ACK else None

    def read_midi(self, timeout: float = 0.0):
        if self.ep_midi is None:
            return None
        result, data = self.host._retry(ub.OP_IN, self.ep_midi, length=64, timeout=timeout)
        return bytes(data) if result == ub.ACK and data else None

    def write_out(self, report: bytes, timeout: float = 2.0) -> bool:
        if self.ep_out is None:
            raise ub.UsbError("the deck has no HID OUT endpoint")
        return self.host._retry(ub.OP_OUT, self.ep_out, report, timeout=timeout)[0] == ub.ACK

    def close(self) -> None:
        self.bus.close()


# ----------------------------------------------------------------- UHID (Linux)

# linux/uhid.h event numbers
# (P2GR's table in cdj-nxs2-qemu numbers them from an older header: CREATE2 there
# is 13, which the kernel reads as SET_REPORT.)
UHID_OUTPUT, UHID_GET_REPORT, UHID_GET_REPORT_REPLY = 6, 9, 10
UHID_CREATE2, UHID_INPUT2, UHID_SET_REPORT, UHID_SET_REPORT_REPLY = 11, 12, 13, 14
UHID_DATA_SIZE = 4096
UHID_EVENT_SIZE = 4376                  # sizeof(struct uhid_event): 4 + uhid_create2_req
BUS_USB = 3


def uhid_event(kind: int, body: bytes) -> bytes:
    return struct.pack("<I", kind) + body.ljust(UHID_EVENT_SIZE - 4, b"\0")


def uhid_create2(desc: bytes, vid: int, pid: int, name: str) -> bytes:
    body = struct.pack("<128s64s64sHHIIII", name.encode(), b"", b"",
                       len(desc), BUS_USB, vid, pid, 0, 0)
    return uhid_event(UHID_CREATE2, body + desc.ljust(UHID_DATA_SIZE, b"\0"))


def uhid_input2(report: bytes) -> bytes:
    return uhid_event(UHID_INPUT2, struct.pack("<H", len(report)) + report)


class Uhid:
    """A HID device of this computer made from the deck's own descriptor and identity."""

    def __init__(self, deck: HidDeck, name: str, fd: int | None = None):
        # shortcut: a fd can be passed so the tests need no /dev/uhid
        self.fd = os.open("/dev/uhid", os.O_RDWR) if fd is None else fd
        os.write(self.fd, uhid_create2(deck.desc, deck.rep.vid, deck.rep.pid, name))

    def report(self, report: bytes) -> None:
        os.write(self.fd, uhid_input2(report))

    def pump(self, timeout: float = 0.0):
        """What the kernel side wrote: the output reports, for the deck's OUT endpoint.

        shortcut: GET_REPORT and SET_REPORT are answered with an error, the
        Pioneer protocol rides the interrupt endpoints only; upgrade if a deck
        turns out to use feature reports.
        """
        out = []
        while select.select([self.fd], [], [], timeout)[0]:
            data = os.read(self.fd, UHID_EVENT_SIZE)
            kind = struct.unpack_from("<I", data)[0]
            if kind == UHID_OUTPUT:
                size = struct.unpack_from("<H", data, 4 + UHID_DATA_SIZE)[0]
                out.append(data[4:4 + min(size, UHID_DATA_SIZE)])
            elif kind in (UHID_GET_REPORT, UHID_SET_REPORT):
                rid = struct.unpack_from("<I", data, 4)[0]
                reply = (UHID_GET_REPORT_REPLY, "<IHH") if kind == UHID_GET_REPORT \
                    else (UHID_SET_REPORT_REPLY, "<IH")
                os.write(self.fd, uhid_event(
                    reply[0], struct.pack(reply[1], rid, 5, *(0,) * (reply[1].count("H") - 1))))
            timeout = 0.0
        return out


# ------------------------------------------------------------------------- run

def parse_press(text: str):
    """NAME@SECONDS[:HOLD_MS], e.g. 16.1@20 or link@5:300."""
    name, _, when = text.partition("@")
    if not name or not when:
        raise ValueError(f"--press wants NAME@SECONDS, not {text!r}")
    seconds, _, hold = when.partition(":")
    return float(seconds), name, int(hold) if hold else 300


def play_records(path: str, size: int):
    data = open(path, "rb").read()
    return [data[i:i + size] for i in range(0, len(data) - size + 1, size)]


def run(args, say) -> int:
    log = open(args.jsonl, "w") if args.jsonl else None
    t0 = time.monotonic()

    def note(kind, data=b"", **more):
        if log:
            log.write(json.dumps({"t": round(time.monotonic() - t0, 4), "kind": kind,
                                  "hex": data.hex(), **more}) + "\n")
            log.flush()

    deck = HidDeck(args.port, say, attach_timeout=args.attach_timeout)
    rep = deck.rep
    say(f"identity {rep.vid:04x}:{rep.pid:04x} "
        f"({'stock CDJ-2000' if deck.stock else 'NXS2' if rep.vid == NXS2_VID else 'unknown'}), "
        f"HID IN ep{deck.ep_in} {deck.mx_in} B, OUT ep{deck.ep_out} {deck.mx_out} B, "
        f"MIDI IN ep{deck.ep_midi}")
    if deck.desc:
        lines, sizes = describe_report_descriptor(deck.desc)
        say(f"HID report descriptor, {len(deck.desc)} bytes: {deck.desc.hex()}")
        for line in lines:
            say("  " + line)
        say("  report bits: " + ", ".join(f"{k} id {i}: {b}" for (k, i), b in sizes.items()))
        note("descriptor", deck.desc)

    use_hs = args.handshake == "on" or (args.handshake == "auto" and rep.vid == NXS2_VID)
    hs = Handshake() if use_hs else None
    uhid = Uhid(deck, args.name or "PIONEER CDJ-2000") if args.bridge == "uhid" else None
    panel = None
    presses = sorted(parse_press(p) for p in args.press)
    if presses:
        from tools.cdj_main.panel_control import PanelControl
        panel = PanelControl(port=args.panel_port)
        panel.open_when_ready(60)
    once = [bytes.fromhex(h) for h in args.out]
    stream = play_records(args.play, args.record) if args.play else []
    next_out = 0.0
    sent_stream = 0
    last_in = None
    counts = {"in": 0, "midi": 0, "out": 0, "changed": 0}
    first_in = None
    started = time.monotonic()
    deadline = started + args.seconds

    def send(report, label):
        ok = deck.write_out(report)
        counts["out"] += ok
        note("out", report, label=label, ok=ok)
        shown = report.rstrip(b"\0").hex(" ") or "(zero)"
        say(f"host -> deck  {label}  {shown}" + ("" if ok else "  NOT ACCEPTED"))

    if not hs:
        for report in once:
            send(report, "--out")
        once = []
    while time.monotonic() < deadline:
        now = time.monotonic()
        elapsed = now - started
        while presses and presses[0][0] <= elapsed:
            _, name, hold = presses.pop(0)
            say(f"panel: press {name} ({hold} ms): {panel.press(name, hold)}")
            note("press", name=name)
        data = deck.read_in()
        if data is not None:
            counts["in"] += 1
            first_in = first_in or elapsed
            note("in", data)
            if hs:
                info = parse(data)
                if info:
                    say(f"deck -> host  stage {info[0]:#04x} {STAGES.get(info[0], '?')}")
                for report, label in hs.on_report(data):
                    send(report, label)
                if info and info[0] == 0x15 and once:
                    for report in once:
                        send(report, "--out")
                    once = []
            if data != last_in:
                counts["changed"] += 1
                if not (hs and parse(data)):
                    change = diff_reports(last_in, data) if last_in is not None else \
                        f"first report, {len(data)} bytes: {data.hex(' ')}"
                    say(f"[{elapsed:7.2f}s] IN {change}")
                last_in = data
            if uhid:
                uhid.report(data)
        midi = deck.read_midi()
        if midi:
            counts["midi"] += 1
            note("midi", midi)
            say(f"[{elapsed:7.2f}s] MIDI {midi.hex(' ')}")
        if hs:
            for report, label in hs.keepalive(now):
                send(report, label)
        if stream and (not hs or hs.accepted) and elapsed >= args.play_after \
                and now >= next_out:
            if sent_stream < len(stream):
                counts["out"] += deck.write_out(stream[sent_stream])
                sent_stream += 1
                next_out = (next_out or now) + 1.0 / args.rate
                if sent_stream == len(stream):
                    say(f"played {sent_stream} records")
        if uhid:
            for report in uhid.pump():
                send(report, "from the bridge")
        if data is None:
            time.sleep(0.002)
    summary = {"vid": f"{rep.vid:04x}", "pid": f"{rep.pid:04x}",
               "descriptor_bytes": len(deck.desc), "first_in_s": first_in, **counts,
               "played": sent_stream}
    if hs:
        summary.update(handshake_stages=[f"{s:#04x}" for s in hs.stages],
                       hash_a_ok=hs.hash_ok, accepted=hs.accepted, resets_after_ack=hs.resets,
                       deck_firmware=hs.deck_fw)
    say("summary " + json.dumps(summary))
    if args.json:
        print(json.dumps(summary, indent=2))
    deck.close()
    return 0 if counts["in"] else 2


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--port", type=int, required=True, help="the UDP port CDJ_USBB_HOST names")
    p.add_argument("--seconds", type=float, default=60.0, help="how long to run after enumeration")
    p.add_argument("--attach-timeout", type=float, default=180.0)
    p.add_argument("--handshake", choices=("auto", "on", "off"), default="auto",
                   help="auto: the NXS2 handshake when the deck enumerates as 2B73:0005")
    p.add_argument("--out", action="append", default=[], metavar="HEX",
                   help="a HID OUT report to send once (after the ack when there is a handshake)")
    p.add_argument("--play", metavar="FILE", help="a file of back-to-back OUT reports, sent at --rate")
    p.add_argument("--record", type=int, default=REPORT_LEN, help="bytes per record of --play (64)")
    p.add_argument("--rate", type=float, default=125.0, help="records a second for --play (125)")
    p.add_argument("--play-after", type=float, default=0.0, help="seconds after enumeration to start --play")
    p.add_argument("--press", action="append", default=[], metavar="NAME@SECONDS[:HOLD_MS]",
                   help="press a panel key at that time (needs CDJ_INPUT_PORT on the emulator)")
    p.add_argument("--panel-port", type=int, default=int(os.environ.get("CDJ_INPUT_PORT", "5984")))
    p.add_argument("--bridge", choices=("none", "uhid"), default="none",
                   help="uhid: a HID device on this Linux computer (/dev/uhid)")
    p.add_argument("--name", help="the product name of the bridged device")
    p.add_argument("--jsonl", metavar="FILE", help="log every report with its time")
    p.add_argument("--json", action="store_true", help="the summary as JSON on stdout")
    args = p.parse_args(argv)
    say = lambda text: print(text, file=sys.stderr, flush=True)      # noqa: E731
    try:
        return run(args, say)
    except (ub.UsbError, OSError, ValueError) as error:
        say(f"FAILED: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
