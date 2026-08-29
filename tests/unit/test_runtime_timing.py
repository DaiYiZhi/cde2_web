#!/usr/bin/env python3
"""Focused runtime timing/control tests."""

from __future__ import annotations

import socket
import time
import json

from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet
from cde2.dashboard.server import DashboardServer
from cde2.runtime.timing import (
    RealtimePacer,
    RuntimeControlServer,
    RuntimeTimingState,
    apply_runtime_timing_command,
    resolve_runtime_seek_command,
    runtime_seek_packet,
    send_control_command,
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def command(**fields):
    return {"type": "command", "command": "runtime_timing", **fields}


def seek_command(**fields):
    return {"type": "command", "target": "runtime", "command": "runtime_seek", **fields}


def test_positive_scale_preserves_fps() -> None:
    print("\n-- test_positive_scale_preserves_fps --")
    timing = RuntimeTimingState(time_scale=1.0, dt_out=0.1)
    response = timing.apply_command(command(time_scale=10.0))
    check(response["ok"] is True, "positive scale command is accepted")
    check(abs(response["output_fps"] - 10.0) < 1.0e-9, "output FPS is preserved")
    check(abs(response["dt_out"] - 1.0) < 1.0e-9, "dt_out follows time_scale / FPS")
    check(response["paused"] is False, "positive scale resumes when pause is not requested")


def test_zero_maps_to_pause() -> None:
    print("\n-- test_zero_maps_to_pause --")
    timing = RuntimeTimingState(time_scale=5.0, output_fps=25.0)
    response = timing.apply_command(command(time_scale=0.0))
    check(response["paused"] is True, "0x maps to paused")
    check(abs(response["time_scale"] - 5.0) < 1.0e-9, "last positive scale is retained")
    response = timing.apply_command(command(paused=False))
    check(response["paused"] is False, "paused=false resumes")
    check(abs(response["dt_out"] - 0.2) < 1.0e-9, "resume uses retained scale and FPS")


def test_invalid_values_are_rejected() -> None:
    print("\n-- test_invalid_values_are_rejected --")
    timing = RuntimeTimingState(time_scale=1.0, output_fps=30.0)
    response = apply_runtime_timing_command(timing, command(output_fps=0.0))
    check(response is not None and response["ok"] is False, "non-positive FPS is rejected")
    response = apply_runtime_timing_command(timing, command(time_scale="nan"))
    check(response is not None and response["ok"] is False, "non-finite scale is rejected")


def test_pacer_reanchors_on_timing_change() -> None:
    print("\n-- test_pacer_reanchors_on_timing_change --")
    timing = RuntimeTimingState(time_scale=1.0, output_fps=10.0)
    pacer = RealtimePacer(max_sleep=0.001)
    check(pacer.wait(0.0, timing) == 0.0, "first wait anchors without sleeping")
    before = time.perf_counter()
    timing.apply_command(command(time_scale=10.0))
    lag = pacer.wait(100.0, timing)
    elapsed = time.perf_counter() - before
    check(lag == 0.0, "timing change resets pacer anchor")
    check(elapsed < 0.05, "pacer does not sleep against stale anchor")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_control_server_round_trip() -> None:
    print("\n-- test_control_server_round_trip --")
    timing = RuntimeTimingState(time_scale=2.0, output_fps=20.0)
    port = free_port()
    server = RuntimeControlServer("127.0.0.1", port, timing, name="test_runtime_timing")
    server.start()
    try:
        deadline = time.perf_counter() + 2.0
        while True:
            try:
                response = send_control_command("127.0.0.1", port, command(time_scale=4.0, output_fps=40.0), timeout=0.25)
                break
            except OSError:
                if time.perf_counter() > deadline:
                    raise
                time.sleep(0.02)
        check(response["ok"] is True, "control server accepts runtime_timing command")
        check(abs(response["dt_out"] - 0.1) < 1.0e-9, "control server returns computed dt_out")
        statuses = server.pop_statuses()
        check(len(statuses) == 1 and statuses[0]["ok"] is True, "control server queues status for stream emission")
    finally:
        server.close()


def test_runtime_seek_validation() -> None:
    print("\n-- test_runtime_seek_validation --")
    seek = resolve_runtime_seek_command(seek_command(delta_seconds=3600), current_time=120.0, t_end=4000.0)
    check(seek is not None and seek.target_time == 3720.0, "delta seek moves forward from current time")
    check(seek.pause_after is True, "seek pauses by default")
    seek = resolve_runtime_seek_command(seek_command(target_time=3600, pause_after=False), current_time=120.0, t_end=4000.0)
    check(seek is not None and seek.delta_seconds == 3480.0, "target seek computes delta")
    check(seek.pause_after is False, "seek accepts explicit pause_after=false")
    try:
        resolve_runtime_seek_command(seek_command(target_time=60), current_time=120.0, t_end=4000.0)
    except ValueError:
        check(True, "backward seek is rejected")
    else:
        raise AssertionError("backward seek should fail")
    try:
        resolve_runtime_seek_command(seek_command(target_time=5000), current_time=120.0, t_end=4000.0)
    except ValueError:
        check(True, "seek past t_end is rejected")
    else:
        raise AssertionError("seek past t_end should fail")


def test_stream_command_channel_accepts_runtime_target() -> None:
    print("\n-- test_stream_command_channel_accepts_runtime_target --")
    left, right = socket.socketpair()
    try:
        channel = StreamCommandChannel()
        channel.attach(left)
        ok = channel.send(command(target="runtime", time_scale=8.0, output_fps=16.0, paused=False))
        check(ok is True, "stream command channel accepts runtime target")
        payload = right.recv(4096).decode("utf-8")
        packet = json.loads(payload)
        check(packet["command"] == "runtime_timing", "runtime_timing command is forwarded")
        check(packet["time_scale"] == 8.0 and packet["output_fps"] == 16.0, "timing fields are preserved")
        check(packet["paused"] is False, "paused field is preserved")
    finally:
        left.close()
        right.close()


def test_stream_command_channel_accepts_runtime_seek() -> None:
    print("\n-- test_stream_command_channel_accepts_runtime_seek --")
    left, right = socket.socketpair()
    try:
        channel = StreamCommandChannel()
        channel.attach(left)
        ok = channel.send(seek_command(delta_seconds=60.0, pause_after=True))
        check(ok is True, "stream command channel accepts runtime_seek")
        payload = right.recv(4096).decode("utf-8")
        packet = json.loads(payload)
        check(packet["command"] == "runtime_seek", "runtime_seek command is forwarded")
        check(packet["delta_seconds"] == 60.0, "seek delta is preserved")
        check(packet["pause_after"] is True, "seek pause flag is preserved")
    finally:
        left.close()
        right.close()


def test_dispatch_packet_broadcasts_runtime_timing() -> None:
    print("\n-- test_dispatch_packet_broadcasts_runtime_timing --")
    seen: list[dict] = []
    packet = {
        "type": "runtime_timing",
        "ok": True,
        "time_scale": 4.0,
        "output_fps": 20.0,
        "dt_out": 0.2,
        "paused": False,
    }
    complete = dispatch_packet(packet, seen.append)
    check(complete is False, "runtime_timing status does not end the feed")
    check(seen == [packet], "runtime_timing status is broadcast unchanged")


def test_dispatch_packet_broadcasts_runtime_seek() -> None:
    print("\n-- test_dispatch_packet_broadcasts_runtime_seek --")
    seen: list[dict] = []
    packet = runtime_seek_packet(
        ok=True,
        previous_time=120.0,
        target_time=180.0,
        delta_seconds=60.0,
        paused=True,
    )
    complete = dispatch_packet(packet, seen.append)
    check(complete is False, "runtime_seek status does not end the feed")
    check(seen == [packet], "runtime_seek status is broadcast unchanged")


def test_dashboard_server_caches_runtime_timing() -> None:
    print("\n-- test_dashboard_server_caches_runtime_timing --")
    server = DashboardServer(port=0)
    packet = {
        "type": "runtime_timing",
        "ok": True,
        "time_scale": 3600.0,
        "output_fps": 30.0,
        "dt_out": 120.0,
        "paused": False,
    }
    server.broadcast(packet)
    check(server._last_runtime_timing is not None, "dashboard caches runtime_timing for later clients")
    check('"time_scale": 3600.0' in server._last_runtime_timing, "cached runtime_timing keeps launcher scale")


def main() -> None:
    print("=" * 60)
    print("Runtime timing tests")
    print("=" * 60)
    test_positive_scale_preserves_fps()
    test_zero_maps_to_pause()
    test_invalid_values_are_rejected()
    test_pacer_reanchors_on_timing_change()
    test_control_server_round_trip()
    test_runtime_seek_validation()
    test_stream_command_channel_accepts_runtime_target()
    test_stream_command_channel_accepts_runtime_seek()
    test_dispatch_packet_broadcasts_runtime_timing()
    test_dispatch_packet_broadcasts_runtime_seek()
    test_dashboard_server_caches_runtime_timing()
    print("\nAll runtime timing tests passed.")


if __name__ == "__main__":
    main()
