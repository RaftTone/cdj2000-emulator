# SPDX-License-Identifier: GPL-2.0-or-later
"""A peer power cycle: the restart arguments, the announcement reading, and the power cut itself on a stand-in."""
import json
import os
import subprocess
import sys
import time

import pytest

from tools.cdj_main import link_hub, peer_power

ARGV = ["--card", "runs/x/hub/cardB.img", "--root-row", "0", "--playlist-row", "4", "--track-row", "1",
        "--out", "runs/x/b", "--port", "7300", "--boot-arg=--link-hub=sync:unix:/r/runs/x/hub/hub.sock",
        "--boot-arg=--link-mac=02:00:00:00:00:03", "--stop-after", "library", "--then", "link:8", "--keep",
        "--env", "A=B"]


def test_a_restart_keeps_the_deck_and_drops_the_scenario():
    got = peer_power.restart_argv(ARGV, "runs/x/b-on1")
    assert got == ["--card", "runs/x/hub/cardB.img", "--port", "7300",
                   "--boot-arg=--link-hub=sync:unix:/r/runs/x/hub/hub.sock",
                   "--boot-arg=--link-mac=02:00:00:00:00:03", "--env", "A=B",
                   "--out", "runs/x/b-on1", "--manual", "--keep"]
    assert peer_power.restart_argv(["--out=old", "--card", "c"], "n")[:2] == ["--card", "c"]


def test_the_hub_and_the_mac_come_from_the_boot_args():
    assert peer_power.hub_and_mac(ARGV) == (peer_power.Path("/r/runs/x/hub"), "02:00:00:00:00:03")
    assert peer_power.hub_and_mac(["--card", "c"]) == (None, None)


def keepalive(mac, player):
    payload = bytearray(link_hub.PRODJ_MAGIC + b"\x06\x00" + b"CDJ-2000".ljust(20, b"\0") + b"\0" * 20)
    payload[0x24] = player
    ip = bytearray(20)
    ip[0], ip[9] = 0x45, 17
    udp = (50000).to_bytes(2, "big") * 2 + (8 + len(payload)).to_bytes(2, "big") + b"\0\0"
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) + b"\x08\x00" + bytes(ip) + udp + bytes(payload)


def test_announcements_list_the_players_a_mac_claimed_in_order():
    mine, other = "02:00:00:00:00:03", "02:00:00:00:00:02"
    frames = [(1.0, keepalive(mine, 1)), (1.5, keepalive(other, 2)), (30.0, keepalive(mine, 3))]
    assert peer_power.announcements(frames, mine) == [(1.0, 1), (30.0, 3)]


def test_next_out_does_not_overwrite(tmp_path):
    out = tmp_path / "b"
    assert peer_power.next_out(out) == tmp_path / "b-on1"
    (tmp_path / "b-on1").mkdir()
    assert peer_power.next_out(out) == tmp_path / "b-on2"


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX process groups")
def test_off_kills_the_whole_group_without_a_word(tmp_path):
    # a launcher with a child, as boot_vm has QEMU: both must go, at once
    launcher = subprocess.Popen([sys.executable, "-c",
                                 "import subprocess,sys,time;"
                                 "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                                 "time.sleep(60)", "boot_vm"], start_new_session=True)
    child = None
    try:
        (tmp_path / "boot_vm.pid").write_text(f"{launcher.pid}\n")
        deadline = time.monotonic() + 30        # a busy CI machine is slow to start the child
        while child is None or (len(child) < 2 and time.monotonic() < deadline):
            time.sleep(0.05)
            child = subprocess.run(["pgrep", "-g", str(launcher.pid)], capture_output=True, text=True).stdout.split()
        assert len(child) >= 2
        record = peer_power.power_off(tmp_path, wait=10)
        assert json.loads((tmp_path / "power-off.json").read_text())["pid"] == record["pid"] == launcher.pid
        assert subprocess.run(["pgrep", "-g", str(launcher.pid)], capture_output=True).returncode == 1
    finally:
        if launcher.poll() is None:
            launcher.kill()


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX process groups")
def test_off_leaves_a_process_that_only_has_the_old_pid_alone(tmp_path):
    other = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True)
    try:
        (tmp_path / "boot_vm.pid").write_text(f"{other.pid}\n")
        with pytest.raises(SystemExit, match="off already"):
            peer_power.power_off(tmp_path, wait=1)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@pytest.mark.parametrize("script", ["two-decks.sh", "peer-power.sh"])
def test_the_scripts_keep_the_decks_alive_after_their_launchers_exit(script):
    # cosim_scenario --keep ends; without this boot_vm sees its parent go and shuts the deck down
    text = (peer_power.ROOT / "scripts" / script).read_text()
    assert "export CDJ_NO_PARENT_WATCH=1" in text
