#!/usr/bin/env python3
"""CDE2 Dashboard — real-time orbital physics viewer.

Usage:
  # Replay a JSONL file
  python -m cde2.dashboard --replay path/to/file.jsonl

  # Replay at 2x speed
  python -m cde2.dashboard --replay path/to/file.jsonl --speed 2.0

  # Connect to a TCP JSONL stream
  python -m cde2.dashboard --connect 127.0.0.1:7777

  # Listen for python -m cde2.streams.rebound --mode tcp
  python -m cde2.dashboard --listen 127.0.0.1:7777

  # Custom web server port
  python -m cde2.dashboard --replay file.jsonl --port 9000
"""

from __future__ import annotations

import argparse
import math
import time

from cde2.dashboard.feed import StreamCommandChannel, replay_jsonl, tcp_client, tcp_server
from cde2.dashboard.grouping import classify_body
from cde2.dashboard.server import DashboardServer
from cde2.runtime.state_frame import KinematicFrame
from cde2.runtime.timing import parse_control_targets, send_control_command


def _as_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _compute_gravity_acceleration(
    bodies: list[dict],
    gravity_constant: float,
    softening: float = 0.0,
) -> dict[int, tuple[float, float, float]]:
    """Compute Newtonian gravity acceleration from positive-mass source bodies."""
    from cde2.maneuvers.native import enabled
    if enabled():
        from .native import compute_frame
        return compute_frame(bodies, gravity_constant, softening, flags=2)[1]
    sources = [b for b in bodies if _as_float(b.get("m")) > 0.0]
    eps2 = max(0.0, softening) ** 2
    out: dict[int, tuple[float, float, float]] = {}

    for body in bodies:
        idx = int(body.get("idx", 0))
        x1 = _as_float(body.get("x"))
        y1 = _as_float(body.get("y"))
        z1 = _as_float(body.get("z"))
        gx = gy = gz = 0.0

        for source in sources:
            if int(source.get("idx", 0)) == idx:
                continue
            dx = _as_float(source.get("x")) - x1
            dy = _as_float(source.get("y")) - y1
            dz = _as_float(source.get("z")) - z1
            r2 = dx * dx + dy * dy + dz * dz + eps2
            if r2 <= 0.0:
                continue
            inv_r3 = 1.0 / (r2 * math.sqrt(r2))
            scale = gravity_constant * _as_float(source.get("m")) * inv_r3
            gx += scale * dx
            gy += scale * dy
            gz += scale * dz

        out[idx] = (gx, gy, gz)

    return out


def _broadcast_with_grouping(server: DashboardServer, gravity_constant: float):
    """Return a broadcast callback that enriches frames with group info."""
    body_meta = {}
    prev_velocities: dict[int, tuple[float, float, float]] = {}
    prev_t: float | None = None
    current_gravity = gravity_constant

    def _handle(data: dict | bytes):
        nonlocal prev_t, prev_velocities, current_gravity

        if isinstance(data, (bytes, KinematicFrame)):
            server.broadcast(data)
            return

        if data["type"] == "init":
            current_gravity = _as_float(data.get("G"), gravity_constant)
            data["G"] = current_gravity
            prev_t = None
            prev_velocities = {}
            body_meta.clear()
            for b in data.get("bodies", []):
                g = classify_body(b.get("m", 0.0), b.get("id", ""), b.get("tags"))
                b["group"] = g
                body_meta[b["idx"]] = b
            server.broadcast(data)

        elif data["type"] == "state":
            bodies_list = sorted(data["bodies"], key=lambda b: b["idx"])
            cur_t = _as_float(data.get("t"))
            dt = cur_t - prev_t if prev_t is not None else 0.0

            for b in bodies_list:
                meta = body_meta.get(b["idx"])
                if meta is None:
                    group = classify_body(b.get("m", 0.0), b.get("id", ""))
                    tags = b.get("tags", {})
                    if isinstance(tags, dict) and tags.get("group"):
                        group = tags["group"]
                    meta = {
                        "id": b.get("display_name") or b.get("id", f"body {b['idx']}"),
                        "idx": b["idx"],
                        "m": b.get("m", 0.0),
                        "r": b.get("r", 0.0),
                        "tags": tags if isinstance(tags, dict) else {},
                        "group": group,
                    }
                    body_meta[b["idx"]] = meta
                if meta and "m" not in b:
                    b["m"] = meta.get("m", 0.0)
                if meta and "r" not in b:
                    b["r"] = meta.get("r", 0.0)
                if meta and "tags" not in b:
                    b["tags"] = meta.get("tags", {})
                if meta and "display_name" not in b:
                    b["display_name"] = meta.get("id", f"body {b['idx']}")

                idx = int(b["idx"])
                velocity = (
                    _as_float(b.get("vx")),
                    _as_float(b.get("vy")),
                    _as_float(b.get("vz")),
                )
                if not all(axis in b for axis in ("ax", "ay", "az")):
                    previous = prev_velocities.get(idx)
                    if previous is not None and dt > 0.0:
                        b["ax"] = (velocity[0] - previous[0]) / dt
                        b["ay"] = (velocity[1] - previous[1]) / dt
                        b["az"] = (velocity[2] - previous[2]) / dt
                    else:
                        b["ax"] = b["ay"] = b["az"] = 0.0

            from cde2.maneuvers.native import enabled
            orbits = None
            if enabled():
                from cde2.dashboard.native import compute_frame
                orbits, gravity = compute_frame(bodies_list, current_gravity)
            else:
                gravity = _compute_gravity_acceleration(bodies_list, current_gravity)
            for b in bodies_list:
                gx, gy, gz = gravity.get(int(b["idx"]), (0.0, 0.0, 0.0))
                b["gax"] = gx
                b["gay"] = gy
                b["gaz"] = gz
                thrust = data.get("thrust_acceleration")
                if thrust is not None:
                    nx, ny, nz = thrust.get(b.get("body_id", b.get("id")), (0., 0., 0.))
                    b["ax"], b["ay"], b["az"] = gx + nx, gy + ny, gz + nz
                else:
                    nx = ny = nz = None
                b["ngax"], b["ngay"], b["ngaz"] = nx, ny, nz

            # try to compute orbital elements
            try:
                from cde2.dashboard.orbital import compute_orbital_elements
                if orbits is None:
                    orbits = compute_orbital_elements(current_gravity, bodies_list, primary_index=0)
                for b, orb in zip(bodies_list, orbits):
                    b["orbit"] = orb
            except Exception:
                pass

            # attach group from metadata
            for b in data["bodies"]:
                meta = body_meta.get(b["idx"])
                if meta:
                    b["group"] = meta.get("group", "unknown")
            server.broadcast(data)
            prev_t = cur_t
            prev_velocities = {
                int(b["idx"]): (
                    _as_float(b.get("vx")),
                    _as_float(b.get("vy")),
                    _as_float(b.get("vz")),
                )
                for b in bodies_list
            }

        else:
            server.broadcast(data)

    return _handle


def main():
    parser = argparse.ArgumentParser(description="CDE2 Dashboard")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=str, help="Path to JSONL file to replay")
    mode.add_argument("--connect", type=str, help="host:port of TCP JSONL stream")
    mode.add_argument("--listen", type=str, help="host:port to receive CDE2 TCP JSONL streams")

    parser.add_argument("--port", type=int, default=8765, help="Dashboard web server port (default: 8765)")
    parser.add_argument("--speed", type=float, default=1.0, help="Replay speed multiplier (default: 1.0)")
    parser.add_argument(
        "--control-target",
        action="append",
        default=[],
        help="Runtime control target host:port. May be repeated.",
    )
    parser.add_argument(
        "--gravity-constant",
        type=float,
        default=1.0,
        help="G used for orbit and gravity-only acceleration estimates (default: 1.0)",
    )

    args = parser.parse_args()

    command_channel = StreamCommandChannel()
    control_targets = parse_control_targets(args.control_target)
    server = DashboardServer(port=args.port)

    def handle_command(packet: dict) -> bool:
        command_name = packet.get("command")
        if command_name == "runtime_timing":
            packet = {**packet, "output_scope": "display"}
        endpoint = command_channel.sim_core_control
        if endpoint is not None and endpoint in control_targets:
            # Only dial an operator-configured peer. A timed-out mutation may
            # already have executed: recovery uses the same command ID.
            response = send_control_command(*endpoint, packet, timeout=2.)
            server.broadcast(response)
            return bool(response.get("ok"))
        if command_name in {"runtime_timing", "runtime_seek"} and control_targets:
            accepted = False
            last_error = None
            for host, port in control_targets:
                try:
                    response = send_control_command(host, port, packet)
                except Exception as exc:
                    last_error = str(exc)
                    continue
                if response.get("output_role") != "physical":
                    server.broadcast(response)
                accepted = bool(response.get("ok")) or accepted
                if response.get("ok"):
                    last_error = None
            if accepted:
                return True
            if last_error:
                print(f"[dashboard] {command_name} control target failed: {last_error}")
        return command_channel.send(packet)

    server.set_command_handler(handle_command)
    server.start()
    broadcast = _broadcast_with_grouping(server, args.gravity_constant)

    if args.replay:
        replay_jsonl(args.replay, broadcast, speed=args.speed)
    elif args.connect:
        host, _, port = args.connect.partition(":")
        tcp_client(host, int(port), broadcast, command_channel)
    elif args.listen:
        host, _, port = args.listen.partition(":")
        tcp_server(host, int(port), broadcast, command_channel)
        return  # A listening feed returns only when the operator interrupts it.

    # Keep server alive after replay/TCP ends
    print("[dashboard] server running (Ctrl+C to quit)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
