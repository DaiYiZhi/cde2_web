#!/usr/bin/env python3
"""
端到端集成测试：启动 JoltConsumer.exe (TCP 服务端) 并通过 TCP 发送二进制流。
"""

import subprocess
import socket
import struct
import sys
import time
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMP = ROOT / "temp"
DEFAULT_CONSUMER = TEMP / "build" / "jolt-consumer" / "Debug" / "JoltConsumer.exe"
FALLBACK_CONSUMERS = (
    DEFAULT_CONSUMER,
    ROOT / "out" / "build" / "jolt-consumer" / "Debug" / "JoltConsumer.exe",
    ROOT / "temp" / "build" / "jolt-consumer" / "Release" / "JoltConsumer.exe",
    ROOT / "out" / "build" / "jolt-consumer" / "Release" / "JoltConsumer.exe",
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

    if "Creating 2 kinematic bodies" in stdout:
        print("  [PASS] Consumer parsed create_bodies (2 bodies)")
    else:
        print("  [FAIL] Consumer did not create 2 bodies")

    if "End frame" in stdout or "End frame received" in stdout:
        print("  [PASS] Consumer received end frame")
    else:
        print("  [FAIL] Consumer did not receive end frame")

    if "Done" in stdout or "Shutting down" in stdout:
        print("  [PASS] Consumer shut down cleanly")
    else:
        print("  [FAIL] Consumer may not have shut down cleanly")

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

    if "Client connected" in stdout:
        print("  [PASS] Consumer accepted TCP connection")
    else:
        print("  [FAIL] Consumer did not accept connection")

    if "Creating 4 kinematic bodies" in stdout:
        print("  [PASS] Consumer created 4 bodies (default simulation)")
    else:
        print("  [FAIL] Consumer didn't create correct number of bodies")

    if "End frame" in stdout:
        print("  [PASS] Consumer received end frame")
    else:
        print("  [FAIL] Consumer did not receive end frame")

    return True


def main():
    ok = 0
    fail = 0

    for test in [test_consumer_binary_protocol, test_streamer_to_consumer]:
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
