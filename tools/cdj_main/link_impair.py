"""A --sync Pro DJ Link hub with a switch's faults: delay and jitter, loss, reordering, duplicates, a late port.

    python -m tools.cdj_main.link_impair DIR --listen unix:DIR/hub.sock --impair RULES.json [--decks 2]

It is the hub of `link_hub --sync` (the decks connect with boot_vm --link-hub sync:...) with one change,
set by the rules file, which is read again whenever it changes (edit it while the stand runs): a frame
deck X sent at guest time t reaches each other deck at t + delay instead of t, possibly twice or not at
all. The decks' netsim keeps its receive queue sorted by delivery time, so a delay longer than the next
frame's reorders the two; a delay is never negative, so nothing arrives in a deck's past.

    {"rules": [
       {"from": 40, "to": 46, "src": "A", "port": 50002, "drop": 1.0},
       {"src": "any", "port": 50001, "delay_ms": [20, 120]},
       {"dst": "B", "from": 0, "to": 12, "drop": 1.0},
       {"src": "B", "port": 50002, "dup": 0.5}
     ]}

Rule fields (all optional): from / to (guest seconds of the sender's frame; default always), src / dst
("A", "B", "C", "any": by the MAC's last byte, 02 / 03 / 04), port (the Pro DJ Link port 50000..50002),
type (the packet type byte at 0x0a), proto ("tcp" / "udp"), sport / dport (any IPv4 TCP or UDP frame's
own ports), min_len (frame length from), drop (probability), dup (probability of one extra copy,
extra_ms later, default 7), delay_ms ([min, max] uniform, or one number). Every matching rule applies in
order; a drop ends it. DIR gets what link_hub writes and the rule counters in impair.json.
"""
# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import struct
import sys
import time
from pathlib import Path

from tools.cdj_main import link_hub as LH

STATIONS = {2: "A", 3: "B", 4: "C"}


def l4(frame: bytes):
    """(proto "tcp" / "udp", source port, destination port) of an IPv4 TCP or UDP frame, else None."""
    if len(frame) < 38 or frame[12:14] != b"\x08\x00" or frame[23] not in (6, 17):
        return None
    sp, dp = struct.unpack_from("!HH", frame, 14 + (frame[14] & 15) * 4)
    return ("tcp" if frame[23] == 6 else "udp"), sp, dp


class ImpairHub(LH.SyncHub):
    def __init__(self, out: Path, listen: str, decks: int, rules_path: Path | None, seed: int):
        super().__init__(out, listen, decks, None, 0.0)
        self.rules_path = rules_path
        self.rules_mtime = None
        self.rules: list[dict] = []
        self.rng = random.Random(seed)
        self.counts: dict[str, int] = {}
        self.load_rules()

    def load_rules(self) -> None:
        if not self.rules_path:
            return
        try:
            m = self.rules_path.stat().st_mtime
        except OSError:
            return
        if m == self.rules_mtime:
            return
        try:
            rules = list(json.loads(self.rules_path.read_text()).get("rules", []))
        except (ValueError, OSError, AttributeError) as e:
            self.event("rules-error", error=str(e))
            return
        self.rules, self.rules_mtime = rules, m
        for i, r in enumerate(self.rules):
            r.setdefault("name", f"r{i}")
        self.event("rules", n=len(self.rules), names=[r["name"] for r in self.rules])

    def count(self, rule: dict, what: str) -> None:
        k = f"{rule['name']}:{what}"
        self.counts[k] = self.counts.get(k, 0) + 1

    def plan(self, src: str, dst: str, t: int, frame: bytes) -> list[int]:
        """Delivery stamps (ns) of FRAME, sent by SRC at guest time T, for deck DST; [] = lost."""
        u = LH.udp(frame)
        port = u[1] if u else None
        ptype = u[2][10] if u and len(u[2]) > 10 and u[2][:10] == LH.PRODJ_MAGIC else None
        p4 = l4(frame)
        sec = t / 1e9
        stamps = [t]
        for r in self.rules:
            if ("from" in r and sec < r["from"]) or ("to" in r and sec >= r["to"]):
                continue
            if r.get("src", "any") not in ("any", src) or r.get("dst", "any") not in ("any", dst):
                continue
            if ("port" in r and r["port"] != port) or ("type" in r and r["type"] != ptype):
                continue
            if any(k in r and (p4 is None or p4[i] != r[k]) for i, k in enumerate(("proto", "sport", "dport"))):
                continue
            if "min_len" in r and len(frame) < r["min_len"]:
                continue
            if r.get("drop") and self.rng.random() < r["drop"]:
                self.count(r, "drop")
                return []
            d = r.get("delay_ms", 0)
            if isinstance(d, list):
                d = self.rng.uniform(d[0], d[1])
            if d:
                stamps = [s + int(d * 1e6) for s in stamps]
                self.count(r, "delay")
            if r.get("dup") and self.rng.random() < r["dup"]:
                stamps.append(stamps[0] + int(r.get("extra_ms", 7) * 1e6))
                self.count(r, "dup")
        return stamps

    def message(self, conn, client, kind: int, t: int, payload: bytes) -> None:
        if kind != LH.SYNC_FRAME:
            return super().message(conn, client, kind, t, payload)
        client["t"] = max(client["t"], t)
        client["promise"] = max(client["promise"], t)
        client["rx"] += 1
        self.record(payload, f"deck{client['id']}", guest_ns=t)
        src = STATIONS.get(payload[11], "?")
        for other in list(self.clients):
            if other is not conn:
                for stamp in self.plan(src, self.deck_of(other), t, payload):
                    self.send_frame(other, stamp, payload)
        reply = self.proxy_arp(payload)
        if reply is not None:
            stamp = max(t, client["granted"])
            self.record(reply, "replay", guest_ns=stamp)
            self.send_frame(conn, stamp, reply)

    def deck_of(self, conn) -> str:
        """A, B or C by the MAC the deck has been seen to send from ("?" before its first frame)."""
        client = self.clients.get(conn)
        for mac, sender in self.senders.items():
            if client and sender["origin"] == f"deck{client['id']}":
                return STATIONS.get(int(mac.split(":")[-1], 16), "?")
        return "?"

    def summary(self) -> dict:
        s = super().summary()
        s["impair"] = self.counts
        return s


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--listen", required=True,
                        help="PORT, HOST:PORT or unix:PATH for the decks to connect to")
    parser.add_argument("--impair", type=Path, help="the rules file (JSON)")
    parser.add_argument("--decks", type=int, default=1,
                        help="hold every deck at the start until this many have joined")
    parser.add_argument("--seed", type=int, default=1, help="seed of the drop / delay / dup draws")
    parser.add_argument("--seconds", type=float, default=3600,
                        help="host seconds the hub lives (default 3600; 0 = until it is killed)")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    listen = args.listen if ":" in args.listen else f"127.0.0.1:{args.listen}"
    hub = ImpairHub(args.out, listen, args.decks, args.impair, args.seed)
    (args.out / "endpoint.json").write_text(json.dumps({"listen": listen, "pid": os.getpid()}) + "\n")
    hub.event("listening", listen=listen, impair=str(args.impair))
    deadline = time.time() + args.seconds if args.seconds > 0 else float("inf")
    reason = {"why": "deadline"}

    def stop(signum, _frame):
        reason["why"] = f"signal {signal.Signals(signum).name}"
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    last_check = 0.0
    try:
        while time.time() < deadline:
            hub.poll(0.2)
            hub.update_grants()
            if time.time() - last_check > 0.5:
                last_check = time.time()
                hub.load_rules()
    except KeyboardInterrupt:
        if reason["why"] == "deadline":
            reason["why"] = "interrupt (Ctrl-C)"
    finally:
        hub.event("stopped", reason=reason["why"])
        summary = hub.summary()
        summary["stopped"] = reason["why"]
        hub.close()
        (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        (args.out / "impair.json").write_text(json.dumps(hub.counts, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
