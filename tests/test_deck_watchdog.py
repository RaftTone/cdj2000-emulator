# SPDX-License-Identifier: GPL-2.0-or-later
"""The deck watchdog's classification and parsers, on measurements made up for each case (no QEMU)."""
import socket
import struct
import threading

import pytest

from tools.cdj_main import deck_watchdog as wd

HEALTHY = dict(alive=True, monitor="running", main_t0=10.0, main_t1=30.0, gui_t0=10.0, gui_t1=30.0,
               records0=100, records1=160, dsp0=1000, dsp1=3000, link_frames=40, pcs=[1, 2, 3, 4, 5],
               frame_changes=12, probe=None, hub_wait=False)


def verdict(**change):
    return wd.verdict({**HEALTHY, **change})


def test_a_healthy_deck_runs():
    v = verdict()
    assert (v["verdict"], v["exit"]) == ("running", 0)


def test_gui_blocked_when_the_frame_is_static_and_the_key_does_nothing():
    v = verdict(frame_changes=0, probe={"key": "19.4", "reacted": False})
    assert v["verdict"] == "gui_blocked" and v["exit"] == 1
    assert v["where"].startswith("gui_board")           # records still flow: the board does not draw


def test_gui_blocked_in_main_when_the_gui_records_stand_still_and_the_other_output_goes_on():
    v = verdict(frame_changes=0, records1=100, probe=None)
    assert v["verdict"] == "gui_blocked" and v["where"].startswith("main_feed")


def test_a_static_frame_with_a_key_that_works_is_a_paused_deck_not_a_blocked_one():
    assert verdict(frame_changes=0, probe={"key": "19.4", "reacted": True})["verdict"] == "running"


def test_a_static_frame_and_flowing_records_without_a_probe_is_not_called_blocked():
    v = verdict(frame_changes=0)
    assert v["verdict"] == "running" and "probe" in " ".join(v["why"])


def test_main_stopped_when_the_machine_runs_but_nothing_leaves_MAIN():
    v = verdict(records1=100, dsp1=1000, link_frames=0, frame_changes=0, pcs=[0x42000, 0x42000, 0x42000])
    assert (v["verdict"], v["exit"]) == ("main_stopped", 2)
    assert "0x42000" in " ".join(v["why"])


def test_a_flat_rtos_tick_with_nothing_leaving_MAIN_is_a_stopped_MAIN_even_if_the_pc_moves():
    v = verdict(records1=100, dsp1=1000, link_frames=0, ticks=[5, 5, 5, 5])
    assert v["verdict"] == "main_stopped" and "tick" in " ".join(v["why"])
    assert verdict(ticks=[5, 6, 7, 8])["verdict"] == "running"


def test_machine_stopped_when_everything_stands_still_and_names_a_hub_wait():
    v = verdict(main_t1=10.0, gui_t1=10.0, records1=100, dsp1=1000, link_frames=0, frame_changes=0,
                pcs=[7, 7, 7], hub_wait=True)
    assert (v["verdict"], v["exit"], v["waiting_on_hub"]) == ("machine_stopped", 3, True)


def test_machine_stopped_when_qemu_is_paused():
    assert verdict(monitor="paused")["verdict"] == "machine_stopped"


def test_machine_stopped_when_the_monitor_and_the_gdb_stub_are_both_silent():
    assert verdict(monitor=None, pcs=[])["verdict"] == "machine_stopped"


def test_a_silent_monitor_is_not_a_stuck_machine_while_the_gdb_stub_answers():
    # boot_vm holds the one HMP connection for the whole run
    assert verdict(monitor=None, pcs=[1, 2, 3, 4, 5])["verdict"] == "running"


def test_dead_when_the_process_is_gone():
    assert (verdict(alive=False, monitor=None)["verdict"], verdict(alive=False)["exit"]) == ("dead", 4)


def test_a_deck_without_a_hub_is_judged_on_the_dsp_and_the_gui_records():
    assert verdict(link_frames=None)["verdict"] == "running"
    assert verdict(link_frames=None, records1=100, dsp1=1000, pcs=[])["verdict"] == "main_stopped"


def test_census_and_dsp_lines_are_read_from_the_end_of_stderr():
    text = ("cdj2000-cosim: t=1.000 steps 20776 waits 3140 (0.6 s of wall clock) records 206 requests 206 gui at "
            "t=1.000004\ncdj2000-dsp: control +0x81c4 command 0x00000001 (+4.. 00000000) acknowledged, #13765 t=96.130\n"
            "cdj2000-cosim: t=2.000 steps 1 waits 1 (0.9 s of wall clock) records 230 requests 230 gui at t=2.000304\n"
            "cdj2000-dsp: stream open +0x8140 = 0x01020100 (+0x8144 00000028) #13766 t=96.140\nnoise\n")
    assert wd.parse_census(text) == {"main_t": 2.0, "records": 230, "gui_t": 2.000304}
    assert wd.parse_dsp(text) == 13766
    assert wd.parse_census("nothing") is None and wd.parse_dsp("") is None


def test_frames_of_one_sender_are_counted_in_a_pcap_tail():
    def record(src):
        frame = b"\xff" * 6 + bytes.fromhex(src.replace(":", "")) + b"\x08\x00" + b"\0" * 46
        return struct.pack("<IIII", 1, 0, len(frame), len(frame)) + frame
    data = record("02:00:00:00:00:02") * 3 + record("02:00:00:00:00:03") * 2
    mac = bytes.fromhex("020000000002")
    assert wd.pcap_frames_from(data, mac) == 3
    assert wd.pcap_frames_from(data[:-10], mac) == 3        # a record cut short is not counted


def test_the_monitor_status_is_read_over_the_hmp_port():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1] - 1                      # the monitor is PORT+1

    def serve():
        conn, _ = server.accept()
        conn.recv(100)
        conn.sendall(b"QEMU 9 monitor\r\n(qemu) info status\r\nVM status: paused\r\n")
        conn.close()
    thread = threading.Thread(target=serve)
    thread.start()
    assert wd.monitor_status(port) == "paused"
    thread.join()
    server.close()
    assert wd.monitor_status(port) is None                  # nobody listens any more


def test_the_summary_line_names_the_verdict_and_the_numbers():
    m = {**HEALTHY, "frame_changes": 0, "probe": {"key": "19.4", "reacted": False}}
    line = wd.summary_line(7200, m, wd.verdict(m))
    assert line.startswith("deck:7200 GUI_BLOCKED (gui_board)") and "NO reaction" in line and "records +60" in line
