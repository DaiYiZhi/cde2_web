#!/usr/bin/env python3
"""端到端集成测试：启动平台原生 JoltConsumer 并通过 TCP 发送二进制流。"""

import json
import os
import socket
import subprocess
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from cde2.runtime.paths import runtime_paths
from cde2.streams.binary import build_snapshot_frame

PATHS = runtime_paths()
TEMP = PATHS.state_root / "tests" / "native"
PLATFORM_KEY = "windows" if os.name == "nt" else "linux"
CONSUMER_NAME = "JoltConsumer.exe" if os.name == "nt" else "JoltConsumer"
DEFAULT_CONSUMER = PATHS.artifact_root / "bin" / CONSUMER_NAME
FALLBACK_CONSUMERS = (
    DEFAULT_CONSUMER,
    PATHS.artifact_root / "bin" / PLATFORM_KEY / "Release" / CONSUMER_NAME,
)
PYTHON = sys.executable

MAGIC_CREATE_BODIES = 0x4A4F4C42
MAGIC_SNAPSHOT      = 0x4A4F4C53
MAGIC_END           = 0x4A4F4C45


def consumer_path() -> Path:
    env_path = os.environ.get("CDE2_JOLT_CONSUMER")
    if env_path:
        return Path(env_path)
    for candidate in FALLBACK_CONSUMERS:
        if candidate.exists():
            return candidate
    return DEFAULT_CONSUMER


def unused_loopback_port() -> int:
    """Ask the OS for an unused IPv4 loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def connect_loopback(proc: subprocess.Popen, port: int, timeout_s: float = 5.0) -> socket.socket:
    """Connect without consuming JoltConsumer's single accepted-client slot."""
    deadline = time.monotonic() + timeout_s
    last_error = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"JoltConsumer exited before listening (code {proc.returncode})")
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=0.5)
        except OSError as exc:
            last_error = exc
            time.sleep(0.05)
    raise TimeoutError(f"JoltConsumer did not listen on 127.0.0.1:{port}: {last_error}")


def collision_begin_events(stdout: str) -> list[dict]:
    """Extract only the versioned machine-readable events emitted by Jolt."""
    events = []
    for line in stdout.splitlines():
        try:
            packet = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if (
            isinstance(packet, dict)
            and packet.get("schema") == "cde2.jolt.collision_begin.v1"
            and packet.get("type") == "collision_begin"
        ):
            events.append(packet)
    return events


def test_consumer_binary_protocol() -> None:
    """直接发送二进制帧到 consumer，验证其解析能力。"""
    print("=" * 50)
    print("test_consumer_binary_protocol")
    print("=" * 50)

    port = unused_loopback_port()

    # 1. 启动 consumer
    proc = subprocess.Popen(
        [str(consumer_path()), "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    # 2. 等待 consumer 准备好监听
    time.sleep(1.5)

    # 3. 连接到 consumer
    sock = socket.create_connection(("127.0.0.1", port))
    print(f"  Connected to consumer on port {port}")

    # 4. 发送 create_bodies 帧 (2 个粒子)
    name0 = b"particle_a"
    name1 = b"particle_b"
    create_frame = struct.pack("<II", MAGIC_CREATE_BODIES, 2)
    create_frame += struct.pack("<Hff", len(name0), 1.0, 5.0) + name0
    create_frame += struct.pack("<Hff", len(name1), 0.5, 2.0) + name1
    sock.sendall(create_frame)

    # 5. 发送 snapshot 帧 (2 个粒子)
    snap_frame = struct.pack("<IdI", MAGIC_SNAPSHOT, 0.5, 2)
    snap_frame += struct.pack("<Iffffff", 0, 1.0, 2.0, 3.0, 0.1, 0.2, 0.3)
    snap_frame += struct.pack("<Iffffff", 1, 4.0, 5.0, 6.0, 0.4, 0.5, 0.6)
    sock.sendall(snap_frame)

    # 6. 发送 end 帧
    end_frame = struct.pack("<Id", MAGIC_END, 1.0)
    sock.sendall(end_frame)

    # 7. 关闭连接
    sock.close()

    # 8. 等待 consumer 退出 (给了 5s timeout)
    try:
        stdout, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, _ = proc.communicate()

    print(f"  Consumer output ({len(stdout)} chars):")
    for line in stdout.splitlines():
        print(f"    | {line}")

    # 9. 验证
    assert proc.returncode == 0, f"Consumer exited with code {proc.returncode}:\n{stdout}"
    assert "Client connected" in stdout, "Consumer did not accept the TCP connection"
    assert "Creating 2 streamed kinematic bodies" in stdout, (
        "Consumer did not parse the two-body create frame"
    )
    assert "End frame" in stdout or "End frame received" in stdout, (
        "Consumer did not receive the end frame"
    )
    assert "Stream mode done." in stdout, "Consumer did not shut down cleanly"


def test_jolt_contact_listener_collision_begin() -> None:
    check_jolt_contact(0.0, "f32")


def test_jolt_metre_offsets_at_one_au() -> None:
    check_jolt_contact(149_597_870_700.0, "f64")


def live_catalog(names, radius=5.5):
    frame = bytearray(struct.pack("<II", 0x4A4F4C54, len(names)))
    for name in names:
        encoded = name.encode("utf-8")
        frame.extend(struct.pack("<Hf", len(encoded), radius) + encoded)
    return frame


def position_frame(t, positions):
    frame = bytearray(struct.pack("<IdI", 0x4A4F4C44, t, len(positions)))
    for index, xyz in enumerate(positions):
        frame.extend(struct.pack("<I6d", index, *xyz, 0, 0, 0))
    return frame


def stream_contacts(frames, end, *, valid=True):
    port = unused_loopback_port()
    proc = subprocess.Popen([str(consumer_path()), "--port", str(port), "--threads", "1"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        with connect_loopback(proc, port) as sock:
            for frame in frames:
                sock.sendall(frame)
            sock.sendall(struct.pack("<Id", MAGIC_END, end))
        output, _ = proc.communicate(timeout=5)
        if valid:
            assert proc.returncode == 0, output
        else:
            assert proc.returncode != 0 and "Incomplete or invalid stream" in output, output
        return collision_begin_events(output)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_fast_stream_crossing_between_separated_samples():
    origin = 149_597_870_700.0

    def positions(x):
        return [(origin + x, 0, 0), (origin - x, 0, 0),
                (origin - x, 11.01, 0)]

    events = stream_contacts([
        live_catalog(["left", "right", "near-miss"]),
        position_frame(0, positions(-250)), position_frame(0.1, positions(250)),
    ], 0.1)
    assert [(e["body_a"]["body_id"], e["body_b"]["body_id"]) for e in events] == [("left", "right")], events
    assert events[0]["step"] == 2 and events[0]["simulation_time_s"] == 0.1
    assert abs(events[0]["contact_time_s"] - 0.0489) < 1e-7, events


def test_sweep_respects_seek_same_time_and_live_catalog():
    origin = 384_400_000.0

    def xs(t, *offsets):
        return position_frame(t, [(origin + x, 0, 0) for x in offsets])

    events = stream_contacts([
        live_catalog(["moving", "target"]), xs(0, -30, 0),
        struct.pack("<I", 0x4A4F4C52), xs(10, 30, 0), xs(10, -30, 0),
        live_catalog(["target", "moving", "new"]), xs(11, 0, 30, 70),
        xs(12, 0, 4, 70), xs(13, 0, 5, 70), xs(14, 0, 30, 70),
        xs(15, 0, -30, 70),
    ], 15)
    assert [(e["body_a"]["body_id"], e["body_b"]["body_id"], e["simulation_time_s"])
            for e in events] == [("target", "moving", t) for t in (11, 12, 15)], events
    for e, expected in zip(events, (10 + 19/60, 11 + 19/26, 14 + 19/60), strict=True):
        assert abs(e["contact_time_s"] - expected) < 1e-6, e


def test_long_sweep_reports_contacts_in_time_order():
    origin = 149_597_870_700.0

    def positions(x):
        return [(origin + x, 0, 0), (origin + 100, 6.6, 0),
                (origin - 100, 6.6, 0), (origin, 11.125, 0)]

    events = stream_contacts([
        live_catalog(["ship", "later", "earlier", "near-miss"]),
        position_frame(0, positions(-50_000_000)), position_frame(100, positions(50_000_000)),
    ], 100)
    assert [e["body_b"]["body_id"] for e in events] == ["earlier", "later"], events
    for e, target_x in zip(events, (-100, 100), strict=True):
        expected = (50_000_000 + target_x - 8.8) / 1_000_000
        assert abs(e["contact_time_s"] - expected) < 1e-8, e


def test_replaced_or_resized_body_starts_at_its_new_pose():
    def frame(t, x):
        return position_frame(t, [(0, 0, 0), (x, 0, 0)])

    events = stream_contacts([
        live_catalog(["target", "old"]), frame(0, -40),
        live_catalog(["target", "new"]), frame(1, 40),
        live_catalog(["target", "new"], radius=7.5), frame(2, -40),
        frame(3, 40),
    ], 3)
    assert len(events) == 1 and events[0]["body_b"]["body_id"] == "new", events
    assert abs(events[0]["contact_time_s"] - 2.3125) < 1e-6, events


def test_seek_marker_requires_a_complete_snapshot():
    assert stream_contacts([
        live_catalog(["a", "b"]), position_frame(0, [(-40, 0, 0), (40, 0, 0)]),
        struct.pack("<I", 0x4A4F4C52),
    ], 1, valid=False) == []


def test_incomplete_double_snapshot_emits_no_contact() -> None:
    port = unused_loopback_port()
    proc = subprocess.Popen([str(consumer_path()), "--port", str(port)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        with connect_loopback(proc, port) as sock:
            create = struct.pack("<II", MAGIC_CREATE_BODIES, 2)
            for name in (b"a", b"b"):
                create += struct.pack("<Hff", len(name), 1.0, 1.0) + name
            sock.sendall(create)
            sock.sendall(position_frame(0, [(-250, 0, 0), (0, 0, 0)]))
            sock.sendall(struct.pack("<IdI", 0x4A4F4C44, 0.1, 2) + struct.pack("<I6d", 0, 250, 0, 0, 0, 0, 0))
        output, _ = proc.communicate(timeout=5)
        assert proc.returncode != 0 and "Incomplete or invalid stream" in output
        assert not collision_begin_events(output)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_live_catalog_preserves_contacts_across_reorder_and_removal() -> None:
    port = unused_loopback_port()
    proc = subprocess.Popen([str(consumer_path()), "--port", str(port)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    a, b, c = 'ship"A', "ship-B", "目标"
    try:
        with connect_loopback(proc, port) as sock:
            def catalog(names):
                packet = bytearray(struct.pack("<II", 0x4A4F4C54, len(names)))
                for name in names:
                    encoded = name.encode("utf-8")
                    packet.extend(struct.pack("<Hf", len(encoded), 1.0) + encoded)
                sock.sendall(packet)

            def snapshot(t, xs):
                packet = bytearray(struct.pack("<IdI", 0x4A4F4C44, t, len(xs)))
                for index, x in enumerate(xs):
                    packet.extend(struct.pack("<I6d", index, x, 0, 0, 0, 0, 0))
                sock.sendall(packet)

            catalog([a, b])
            snapshot(0, [-3, 3])
            snapshot(1, [-.5, .5])
            catalog([b, c, a])
            snapshot(1, [.5, 15, -.5])
            catalog([b, c])
            snapshot(2, [.5, 1.5])
            catalog([c])
            snapshot(3, [1.5])
            catalog([c, a])
            snapshot(4, [1.5, .5])
            sock.sendall(struct.pack("<Id", MAGIC_END, 4))
        output, _ = proc.communicate(timeout=5)
        assert proc.returncode == 0, output
        actual = [(e["body_a"]["body_id"], e["body_b"]["body_id"], e["simulation_time_s"])
                  for e in collision_begin_events(output)]
        assert actual == [(a, b, 1), (b, c, 2), (c, a, 4)], output
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def check_jolt_contact(origin: float, snapshot_format: str) -> None:
    """Only the second snapshot overlaps, in either coordinate system."""
    print(f"Jolt contact at x={origin} using {snapshot_format}")

    port = unused_loopback_port()
    proc = subprocess.Popen(
        [str(consumer_path()), "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    sock = None
    try:
        sock = connect_loopback(proc, port)

        name0 = b"contact_a"
        name1 = b"contact_b"
        create_frame = struct.pack("<II", MAGIC_CREATE_BODIES, 2)
        create_frame += struct.pack("<Hff", len(name0), 1.0, 1.0) + name0
        create_frame += struct.pack("<Hff", len(name1), 1.0, 1.0) + name1
        sock.sendall(create_frame)

        args = SimpleNamespace(position_scale=1.0, snapshot_format=snapshot_format)
        for t, offset in ((0.0, 3.0), (0.1, 0.5), (0.2, 0.5)):
            particles = [SimpleNamespace(x=origin + dx, y=0, z=0, vx=0, vy=0, vz=0)
                         for dx in (-offset, offset)]
            sock.sendall(build_snapshot_frame(SimpleNamespace(t=t, particles=particles), args))
        sock.sendall(struct.pack("<Id", MAGIC_END, 0.2))
    except Exception:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)
        raise
    finally:
        if sock is not None:
            sock.close()

    try:
        stdout, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, _ = proc.communicate()

    print(f"  Consumer output ({len(stdout)} chars):")
    for line in stdout.splitlines():
        print(f"    | {line}")

    assert proc.returncode == 0, f"Consumer exited with code {proc.returncode}:\n{stdout}"

    events = collision_begin_events(stdout)
    pair_events = [
        event
        for event in events
        if {
            event.get("body_a", {}).get("source_index"),
            event.get("body_b", {}).get("source_index"),
        }
        == {0, 1}
    ]
    assert len(pair_events) == 1, (
        "Expected one Jolt collision-begin for source indices 0/1, "
        f"got {pair_events!r}"
    )

    event = pair_events[0]
    assert abs(event["contact_time_s"] - 0.08) < 1e-6, event
    assert event.get("step") == 2 and event.get("simulation_time_s") == 0.1, (
        f"Collision-begin was not attributed to intersecting snapshot 2: {event!r}"
    )
    assert event.get("body_a", {}).get("user_data") == 0, (
        f"Collision event did not preserve body A userData: {event!r}"
    )
    assert event.get("body_b", {}).get("user_data") == 1, (
        f"Collision event did not preserve body B userData: {event!r}"
    )

    print("  [PASS] Jolt ContactListener emitted one authoritative collision-begin at step 2")


def test_streamer_to_consumer() -> None:
    """运行 ``cde2.streams.binary`` 将数据发送到 JoltConsumer。"""
    print()
    print("=" * 50)
    print("test_streamer_to_consumer")
    print("=" * 50)

    port = unused_loopback_port()

    # 1. 启动 consumer
    proc = subprocess.Popen(
        [str(consumer_path()), "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    time.sleep(1.5)

    # 2. 运行 streamer (TCP 模式)
    streamer_proc = subprocess.run(
        [PYTHON, "-m", "cde2.streams.binary", "--mode", "tcp", "--host", "127.0.0.1",
         "--port", str(port), "--t-end", "1.0", "--dt-out", "0.5"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if streamer_proc.returncode != 0:
        proc.kill()
        proc.wait()
        raise AssertionError(f"Streamer failed with code {streamer_proc.returncode}: {streamer_proc.stderr}")
    print("  [PASS] Streamer completed successfully")

    # 3. 等待 consumer 处理完
    time.sleep(1)

    # 4. 获取 consumer 输出
    try:
        stdout, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, _ = proc.communicate()

    print(f"  Consumer output ({len(stdout)} chars):")
    for line in stdout.splitlines():
        print(f"    | {line}")

    assert proc.returncode == 0, f"Consumer exited with code {proc.returncode}:\n{stdout}"
    assert "Client connected" in stdout, "Consumer did not accept the streamer connection"
    assert "Creating 4 streamed kinematic bodies" in stdout, (
        "Consumer did not create the four default simulation bodies"
    )
    assert "End frame" in stdout, "Consumer did not receive the stream end frame"


def main():
    ok = 0
    fail = 0

    for test in [
        test_consumer_binary_protocol,
        test_jolt_contact_listener_collision_begin,
        test_jolt_metre_offsets_at_one_au,
        test_fast_stream_crossing_between_separated_samples,
        test_sweep_respects_seek_same_time_and_live_catalog,
        test_long_sweep_reports_contacts_in_time_order,
        test_replaced_or_resized_body_starts_at_its_new_pose,
        test_seek_marker_requires_a_complete_snapshot,
        test_incomplete_double_snapshot_emits_no_contact,
        test_live_catalog_preserves_contacts_across_reorder_and_removal,
        test_streamer_to_consumer,
    ]:
        try:
            test()
            ok += 1
        except Exception as e:
            print(f"  [FAIL] Exception: {e}")
            fail += 1

    print()
    print("=" * 50)
    print(f"Results: {ok} passed, {fail} failed")
    print("=" * 50)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
