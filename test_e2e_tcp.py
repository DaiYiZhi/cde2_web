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

ROOT = Path(__file__).resolve().parent
TEMP = ROOT / "temp"
PLATFORM_KEY = "windows" if os.name == "nt" else "linux"
CONSUMER_NAME = "JoltConsumer.exe" if os.name == "nt" else "JoltConsumer"
DEFAULT_CONSUMER = TEMP / "bin" / PLATFORM_KEY / "Debug" / CONSUMER_NAME
FALLBACK_CONSUMERS = (
    DEFAULT_CONSUMER,
    TEMP / "bin" / PLATFORM_KEY / "Release" / CONSUMER_NAME,
)
STREAMER = ROOT / "rebound_binary_stream.py"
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


def test_consumer_binary_protocol():
    """直接发送二进制帧到 consumer，验证其解析能力。"""
    print("=" * 50)
    print("test_consumer_binary_protocol")
    print("=" * 50)

    port = 19999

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
    if "Client connected" in stdout:
        print("  [PASS] Consumer accepted connection")
    else:
        print("  [FAIL] Consumer did not accept connection")
        return False

    passed = True
    if "Creating 2 streamed kinematic bodies" in stdout:
        print("  [PASS] Consumer parsed create_bodies (2 bodies)")
    else:
        print("  [FAIL] Consumer did not create 2 bodies")
        passed = False

    if "End frame" in stdout or "End frame received" in stdout:
        print("  [PASS] Consumer received end frame")
    else:
        print("  [FAIL] Consumer did not receive end frame")
        passed = False

    if "Stream mode done." in stdout:
        print("  [PASS] Consumer shut down cleanly")
    else:
        print("  [FAIL] Consumer may not have shut down cleanly")
        passed = False

    return passed


def test_jolt_contact_listener_collision_begin():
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

    if proc.returncode != 0:
        print(f"  [FAIL] Consumer exited with code {proc.returncode}")
        return False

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
    if len(pair_events) != 1:
        print(f"  [FAIL] Expected one Jolt collision-begin for source indices 0/1, got {pair_events!r}")
        return False

    event = pair_events[0]
    if event.get("step") != 2 or event.get("simulation_time_s") != 0.1:
        print(f"  [FAIL] Collision-begin was not attributed to intersecting snapshot 2: {event!r}")
        return False
    if event.get("body_a", {}).get("user_data") != 0 or event.get("body_b", {}).get("user_data") != 1:
        print(f"  [FAIL] Collision event did not preserve normalized Jolt body userData: {event!r}")
        return False

    print("  [PASS] Jolt ContactListener emitted one authoritative collision-begin at step 2")
    return True


def test_streamer_to_consumer():
    """运行 rebound_binary_stream.py 将数据发送到 JoltConsumer。"""
    print()
    print("=" * 50)
    print("test_streamer_to_consumer")
    print("=" * 50)

    port = 19998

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
        [PYTHON, str(STREAMER), "--mode", "tcp", "--host", "127.0.0.1",
         "--port", str(port), "--t-end", "1.0", "--dt-out", "0.5"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if streamer_proc.returncode != 0:
        print(f"  [FAIL] Streamer failed: {streamer_proc.stderr}")
        proc.kill()
        proc.wait()
        return False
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

    passed = True
    if "Client connected" in stdout:
        print("  [PASS] Consumer accepted TCP connection")
    else:
        print("  [FAIL] Consumer did not accept connection")
        passed = False

    if "Creating 4 streamed kinematic bodies" in stdout:
        print("  [PASS] Consumer created 4 bodies (default simulation)")
    else:
        print("  [FAIL] Consumer didn't create correct number of bodies")
        passed = False

    if "End frame" in stdout:
        print("  [PASS] Consumer received end frame")
    else:
        print("  [FAIL] Consumer did not receive end frame")
        passed = False

    return passed


def main():
    ok = 0
    fail = 0

    for test in [
        test_consumer_binary_protocol,
        test_jolt_contact_listener_collision_begin,
        test_streamer_to_consumer,
    ]:
        try:
            if test():
                ok += 1
            else:
                fail += 1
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
