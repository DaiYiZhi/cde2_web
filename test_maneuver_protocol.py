#!/usr/bin/env python3
"""Protocol checks for maneuver planning command/result packets."""

from __future__ import annotations

import json
import socket

from data_feed import StreamCommandChannel, dispatch_packet


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


def test_stream_command_channel_forwards_finite_burn_fields() -> None:
    print("\n-- test_stream_command_channel_forwards_finite_burn_fields --")
    left, right = socket.socketpair()
    try:
        channel = StreamCommandChannel()
        channel.attach(left)
        ok = channel.send(
            {
                "type": "command",
                "target": "streamer",
                "command": "plan_finite_burn",
                "body_id": "probe_1",
                "duration_s": 120.0,
                "thrust_n": 500.0,
                "isp_s": 300.0,
                "dry_mass_kg": 850.0,
                "fuel_mass_kg": 42.0,
                "direction": [1.0, 0.0, 0.0],
                "axes": "VNB",
                "central_body": "Earth",
                "coordinate_system": "EarthMJ2000Eq",
                "samples": 8,
            }
        )
        payload = right.recv(4096).decode("utf-8")
        packet = json.loads(payload)
        check(ok, "command channel accepts finite-burn planning command")
        check(packet["command"] == "plan_finite_burn", "command name is forwarded")
        check(packet["duration_s"] == 120.0, "duration is forwarded")
        check(packet["thrust_n"] == 500.0, "thrust is forwarded")
        check(packet["direction"] == [1.0, 0.0, 0.0], "direction vector is forwarded")
        check(packet["samples"] == 8, "sample count is forwarded")
    finally:
        left.close()
        right.close()


def test_dispatch_forwards_maneuver_plan_packet() -> None:
    print("\n-- test_dispatch_forwards_maneuver_plan_packet --")
    seen = []
    packet = {
        "type": "maneuver_plan",
        "schema": "cde2.maneuver_plan.v1",
        "ok": True,
        "body_id": "probe_1",
        "source_index": 3,
    }
    ended = dispatch_packet(packet, seen.append)
    check(not ended, "maneuver plan does not end stream")
    check(seen == [packet], "maneuver plan packet is forwarded unchanged")


def main() -> None:
    print("=" * 60)
    print("Maneuver protocol tests")
    print("=" * 60)
    test_stream_command_channel_forwards_finite_burn_fields()
    test_dispatch_forwards_maneuver_plan_packet()
    print("\nAll maneuver protocol tests passed.")


if __name__ == "__main__":
    main()
