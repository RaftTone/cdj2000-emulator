#!/bin/sh
# The owner's two-deck scenario: deck A loads and plays from its stick, deck B loads A's first track over LINK and
# plays it, B is switched off like a power cut, switched on again, and deck A is watched throughout.
#
#   scripts/peer-power.sh OUT PORT_A PORT_B [CARD]
#
# OUT must be a short path relative to the repo root (see two-decks.sh).  CDJ_QEMU, CDJ_WATCH and the firmware
# flags are as for two-decks.sh.  Prints the watchdog's summary line for deck A before the cut, after it, and twice
# after the peer has been switched on again; the verdicts are in OUT/wd-*.json.  GAP is the wall time B stays off (default 20 s), KEY the watchdog's probe key (default
# 19.4, TIME / AUTO CUE).  Both decks are left running; stop them by their CDJ_LINK_PORT (never pkill).
set -e
OUT=${1:?out dir (relative to the repo root)}; A=${2:?port A}; B=${3:?port B}; CARD=${4:-runs/cards/aconcert/card.img}
GAP=${GAP:-20}; KEY=${KEY:-19.4}
cd "$(dirname "$0")/.."
export CDJ_NO_PARENT_WATCH=1      # the decks outlive the scenario processes (two-decks.sh sets it too; peer_power on inherits it)
STOP_B=library THEN_B="link:8,17.0:8,17.0:8,17.0:8,16.0:5" scripts/two-decks.sh "$OUT" "$A" "$B" "$CARD"
PY=.venv/bin/python
MAC_A=02:00:00:00:00:02
wd() { # NAME
    "$PY" -m tools.cdj_main.deck_watchdog --out "$OUT/a" --port "$A" --hub "$OUT/hub" --mac "$MAC_A" --window 20 \
        --probe-key "$KEY" || true
    cp "$OUT/a/watchdog.json" "$OUT/wd-$1.json"
}
wd before
"$PY" -m tools.cdj_main.peer_power off "$OUT/b"
wd off-1
sleep "$GAP"
"$PY" -m tools.cdj_main.peer_power on "$OUT/b"
wd after-on
wd after-on-2
