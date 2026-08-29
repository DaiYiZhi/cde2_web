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

from cde2.runtime.paths import runtime_paths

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
    """Require a real Jolt ContactListener begin event for intersecting spheres."""
    print()
    print("=" * 50)
    print("test_jolt_contact_listener_collision_begin")
    print("=" * 50)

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

        # Establish a non-contacting first state.  The assertion below never
        # derives collision from these coordinates; it accepts only the native
        # Jolt ContactListener event emitted after the next physics update.
        separated = struct.pack("<IdI", MAGIC_SNAPSHOT, 0.0, 2)
        separated += struct.pack("<Iffffff", 0, -3.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        separated += struct.pack("<Iffffff", 1, 3.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        sock.sendall(separated)

        intersecting = struct.pack("<IdI", MAGIC_SNAPSHOT, 0.1, 2)
        intersecting += struct.pack("<Iffffff", 0, -0.5, 0.0, 0.0, 0.0, 0.0, 0.0)
        intersecting += struct.pack("<Iffffff", 1, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0)
        sock.sendall(intersecting)

        # A persisted third frame must not produce another collision-begin.
        persisted = struct.pack("<IdI", MAGIC_SNAPSHOT, 0.2, 2)
        persisted += struct.pack("<Iffffff", 0, -0.5, 0.0, 0.0, 0.0, 0.0, 0.0)
        persisted += struct.pack("<Iffffff", 1, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0)
        sock.sendall(persisted)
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
