#!/usr/bin/env python3
"""
验证 ``python -m cde2.streams.binary`` 输出的二进制协议完整性。

模拟 C++ JoltConsumer 端：读取二进制文件，逐帧解析并验证协议。

用法:
  python -m pytest tests/native/test_binary_protocol.py
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()
TEMP = PATHS.state_root / "tests" / "binary-protocol"
PYTHON = sys.executable

# ─── 二进制协议常量 ──────────────────────────────────────────
MAGIC_CREATE_BODIES = 0x4A4F4C42
MAGIC_SNAPSHOT      = 0x4A4F4C44
MAGIC_DISCONTINUITY = 0x4A4F4C52
MAGIC_END           = 0x4A4F4C45

FMT_CREATE_HDR   = "<II"
FMT_SNAPSHOT_HDR = "<IdI"
FMT_PARTICLE     = "<I6d"
FMT_END          = "<Id"

# 帧结构大小（不包含可变部分）
CREATE_HDR_SIZE   = 8   # magic(u32)+n_bodies(u32)
SNAPSHOT_HDR_SIZE = 16  # magic(u32)+time(f64)+n_bodies(u32)
PARTICLE_SIZE     = 52  # index(u32)+xyz(3d)+vxyz(3d)
END_SIZE          = 12  # magic(u32)+time(f64)

passed = 0
failed = 0


def log(msg: str) -> None:
    print(f"  {msg}")


def ok(msg: str) -> None:
    global passed
    print(f"  [PASS] {msg}")
    passed += 1


def fail(msg: str) -> None:
    global failed
    print(f"  [FAIL] {msg}")
    failed += 1
    raise AssertionError(msg)


def check(condition: bool, msg: str) -> None:
    if condition:
        ok(msg)
    else:
        fail(msg)


def run_streamer(args: list[str], timeout: int = 60) -> tuple[int, str, str]:
    """运行 binary streamer 并返回 (returncode, stdout, stderr)。"""
    cmd = [PYTHON, "-m", "cde2.streams.binary", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def temp_bin_path(name: str) -> Path:
    ensure_temp_dir()
    path = TEMP / name
    path.unlink(missing_ok=True)
    return path


def ensure_temp_dir() -> None:
    if TEMP.exists() and not TEMP.is_dir():
        TEMP.unlink()
    TEMP.mkdir(parents=True, exist_ok=True)


def read_binary_frames(path: Path) -> list[dict[str, Any]]:
    """将二进制文件解析为帧列表。每帧是一个包含类型和字段的 dict。"""
    frames: list[dict[str, Any]] = []
    data = path.read_bytes()
    offset = 0

    while offset < len(data):
        if offset + 4 > len(data):
            break
        magic = struct.unpack_from("<I", data, offset)[0]
        start = offset

        if magic == MAGIC_CREATE_BODIES:
            n_bodies = struct.unpack_from("<I", data, offset + 4)[0]
            frame: dict[str, Any] = {
                "type": "create_bodies",
                "offset": start,
                "n_bodies": n_bodies,
                "bodies": [],
            }
            offset += CREATE_HDR_SIZE
            for i in range(n_bodies):
                if offset + 2 > len(data):
                    break
                name_len = struct.unpack_from("<H", data, offset)[0]
                radius = struct.unpack_from("<f", data, offset + 2)[0]
                mass = struct.unpack_from("<f", data, offset + 6)[0]
                name_bytes = data[offset + 10 : offset + 10 + name_len]
                name = name_bytes.decode("utf-8")
                body_entry = {
                    "name_len": name_len,
                    "name": name,
                    "radius": radius,
                    "mass": mass,
                }
                frame["bodies"].append(body_entry)
                offset += 10 + name_len
            frame["size"] = offset - start
            frames.append(frame)

        elif magic == MAGIC_DISCONTINUITY:
            if data[offset + 4:offset + 8] != struct.pack("<I", MAGIC_SNAPSHOT):
                fail("A discontinuity must precede a complete snapshot")
                break
            frames.append({"type": "discontinuity", "offset": offset, "size": 4})
            offset += 4

        elif magic == MAGIC_SNAPSHOT:
            time_val = struct.unpack_from("<d", data, offset + 4)[0]
            n_bodies = struct.unpack_from("<I", data, offset + 12)[0]
            frame = {
                "type": "snapshot",
                "offset": start,
                "time": time_val,
                "n_bodies": n_bodies,
                "particles": [],
            }
            offset += SNAPSHOT_HDR_SIZE
            for i in range(n_bodies):
                if offset + PARTICLE_SIZE > len(data):
                    break
                fields = struct.unpack_from(FMT_PARTICLE, data, offset)
                particle = {
                    "body_index": fields[0],
                    "x": fields[1], "y": fields[2], "z": fields[3],
                    "vx": fields[4], "vy": fields[5], "vz": fields[6],
                }
                frame["particles"].append(particle)
                offset += PARTICLE_SIZE
            frame["size"] = offset - start
            frames.append(frame)

        elif magic == MAGIC_END:
            time_val = struct.unpack_from("<d", data, offset + 4)[0]
            frame = {
                "type": "end",
                "offset": start,
                "time": time_val,
                "size": END_SIZE,
            }
            offset += END_SIZE
            frames.append(frame)

        else:
            fail(f"Unknown magic 0x{magic:08X} at offset {offset}")
            break

    return frames


def test_default_simulation() -> None:
    print("\n-- test_default_simulation --")
    outpath = temp_bin_path("default_simulation.bin")
    try:
        rc, _, stderr = run_streamer([
            "--mode", "file",
            "--output", str(outpath),
            "--t-end", "3.0",
            "--dt-out", "0.5",
        ])
        check(rc == 0, f"streamer exit code 0 (got {rc})")
        if rc != 0:
            print(f"    stderr: {stderr}")
            return

        frames = read_binary_frames(outpath)

        # 1. 帧类型序列
        types = [f["type"] for f in frames]
        check(types[0] == "create_bodies", f"first frame is create_bodies (got {types[0]})")
        check(types[-1] == "end", f"last frame is end (got {types[-1]})")
        snapshots = [f for f in frames if f["type"] == "snapshot"]
        check(len(snapshots) > 1, f"multiple snapshots ({len(snapshots)})")

        # 2. create_bodies 验证
        cb = frames[0]
        check(cb["n_bodies"] == 4,
              f"default sim has 4 particles (got {cb['n_bodies']})")
        check(all(b["radius"] > 0 for b in cb["bodies"]),
              "all bodies have positive radius")
        check(all(b["mass"] >= 0 for b in cb["bodies"]),
              "all bodies have non-negative mass")
        check(all("rebound_" in b["name"] for b in cb["bodies"]),
              "all body names follow rebound_* pattern")
        check(len(cb["bodies"]) == cb["n_bodies"],
              f"body count matches header ({len(cb['bodies'])} == {cb['n_bodies']})")

        # 3. snapshot 验证
        expected_frames = int(3.0 / 0.5) + 1  # t=0 initial + 6 steps (t_end=3, dt_out=0.5 → 6 steps)
        # Actually: n_steps = int((3.0 - 0) / 0.5) = 6, snapshots = 1(initial) + 6 = 7
        check(len(snapshots) == expected_frames,
              f"snapshot count matches expected ({len(snapshots)} == {expected_frames})")

        for s in snapshots:
            check(s["n_bodies"] == 4,
                  f"snapshot at t={s['time']:.1f} has 4 particles")
            check(len(s["particles"]) == s["n_bodies"],
                  f"snapshot at t={s['time']:.1f} particle count matches header")
            check(all(p["body_index"] < 4 for p in s["particles"]),
                  f"snapshot at t={s['time']:.1f} all indices in range")
            check(all(abs(p["x"]) < 100 and abs(p["y"]) < 100 and abs(p["z"]) < 100
                      for p in s["particles"]),
                  f"snapshot at t={s['time']:.1f} positions reasonable")

        # 4. 时间单调递增
        times = [s["time"] for s in snapshots]
        check(times == sorted(times), "snapshot times monotonically increase")
        check(times[0] == 0.0, f"first snapshot at t=0 (got {times[0]})")
        check(abs(times[-1] - 3.0) < 0.01,
              f"last snapshot near t_end ({times[-1]:.3f} ≈ 3.0)")

        # 5. end 帧验证
        eb = frames[-1]
        check(eb["type"] == "end", f"end frame type is 'end'")
        check(abs(eb["time"] - 3.0) < 0.01,
              f"end time near t_end ({eb['time']:.3f} ≈ 3.0)")

        # 6. 帧大小一致性
        for frm in frames:
            if frm["type"] == "create_bodies":
                expected = CREATE_HDR_SIZE + sum(10 + b["name_len"] for b in cb["bodies"])
            elif frm["type"] == "snapshot":
                expected = SNAPSHOT_HDR_SIZE + frm["n_bodies"] * PARTICLE_SIZE
            elif frm["type"] == "end":
                expected = END_SIZE
            else:
                expected = -1
            check(frm["size"] == expected,
                  f"frame size check ({frm['type']}): {frm['size']} == {expected}")

        # 7. 总文件大小
        total = sum(f["size"] for f in frames)
        actual = outpath.stat().st_size
        check(total == actual,
              f"total frame sizes match file size ({total} == {actual})")

        # 8. 二进制格式字节序验证
        data = outpath.read_bytes()
        check(struct.unpack_from("<I", data, 0)[0] == MAGIC_CREATE_BODIES,
              "first 4 bytes = CREATE magic (little-endian OK)")

    finally:
        outpath.unlink(missing_ok=True)


def test_position_scale() -> None:
    print("\n-- test_position_scale --")
    outpath = temp_bin_path("position_scale.bin")
    try:
        rc, _, stderr = run_streamer([
            "--mode", "file",
            "--output", str(outpath),
            "--t-end", "0.5",
            "--dt-out", "0.5",
            "--position-scale", "10.0",
        ])

        frames = read_binary_frames(outpath)
        snapshots = [f for f in frames if f["type"] == "snapshot"]

        # 无缩放参考运行
        refpath = temp_bin_path("position_scale_ref.bin")
        try:
            run_streamer([
                "--mode", "file",
                "--output", str(refpath),
                "--t-end", "0.5",
                "--dt-out", "0.5",
                "--position-scale", "1.0",
            ])
            ref_frames = read_binary_frames(refpath)
            ref_snapshots = [f for f in ref_frames if f["type"] == "snapshot"]

            if len(snapshots) > 1 and len(ref_snapshots) > 1:
                scale_p = snapshots[-1]["particles"][1]
                ref_p = ref_snapshots[-1]["particles"][1]
                check(abs(scale_p["x"] - ref_p["x"] * 10.0) < 0.01,
                      f"position scale x10 applies: {scale_p['x']:.3f} ≈ {ref_p['x'] * 10:.3f}")
                check(abs(scale_p["vx"] - ref_p["vx"] * 10.0) < 0.01,
                      f"velocity scale x10 applies: {scale_p['vx']:.3f} ≈ {ref_p['vx'] * 10:.3f}")
        finally:
            refpath.unlink(missing_ok=True)
    finally:
        outpath.unlink(missing_ok=True)


def test_no_input_file() -> None:
    """测试无效输入文件时的错误处理。"""
    print("\n-- test_no_input_file --")
    ensure_temp_dir()
    rc, _, stderr = run_streamer([
        "--mode", "file",
        "--output", str(TEMP),
    ], timeout=10)
    check(rc != 0, f"rejects directory output path (rc={rc})")


def test_struct_sizes() -> None:
    """验证 Python struct 格式与预期大小一致。"""
    print("\n-- test_struct_sizes --")
    check(struct.calcsize(FMT_CREATE_HDR) == 8, "create header = 8 bytes")
    check(struct.calcsize(FMT_SNAPSHOT_HDR) == 16, "snapshot header = 16 bytes")
    check(struct.calcsize(FMT_PARTICLE) == 52, "particle = 52 bytes")
    check(struct.calcsize(FMT_END) == 12, "end frame = 12 bytes")
    check(struct.calcsize("<H") == 2, "u16 = 2 bytes")
    check(struct.calcsize("<f") == 4, "f32 = 4 bytes")
    check(struct.calcsize("<d") == 8, "f64 = 8 bytes")
    check(struct.calcsize("<I") == 4, "u32 = 4 bytes")


def test_magic_values() -> None:
    """验证 magic 值与 C++ 端一致。"""
    print("\n-- test_magic_values --")
    check(MAGIC_CREATE_BODIES == 0x4A4F4C42,
          f"CREATE magic = 0x{MAGIC_CREATE_BODIES:08X}")
    check(MAGIC_SNAPSHOT == 0x4A4F4C44,
          f"SNAPSHOT magic = 0x{MAGIC_SNAPSHOT:08X}")
    check(MAGIC_END == 0x4A4F4C45,
          f"END magic = 0x{MAGIC_END:08X}")
    # 确保 magic 值互不相同
    magics = {MAGIC_CREATE_BODIES, MAGIC_SNAPSHOT, MAGIC_DISCONTINUITY, MAGIC_END}
    check(len(magics) == 4, "all magic values are distinct")


def test_stream_consistency() -> None:
    """长时间运行测试，验证流一致性。"""
    print("\n-- test_stream_consistency (long run) --")
    outpath = temp_bin_path("stream_consistency.bin")
    try:
        rc, _, stderr = run_streamer([
            "--mode", "file",
            "--output", str(outpath),
            "--t-end", "5.0",
            "--dt-out", str(1.0 / 60.0),
        ], timeout=120)
        check(rc == 0, f"long simulation runs (rc={rc})")
        if rc != 0:
            print(f"    stderr: {stderr}")
            return

        frames = read_binary_frames(outpath)
        snapshots = [f for f in frames if f["type"] == "snapshot"]
        expected = int(5.0 / (1.0 / 60.0)) + 1  # 300 + 1 initial = 301
        check(len(snapshots) == expected,
              f"correct snapshot count ({len(snapshots)} == {expected})")

        # 验证所有帧的粒子索引连续
        for s in snapshots:
            indices = [p["body_index"] for p in s["particles"]]
            check(indices == list(range(len(indices))),
                  f"t={s['time']:.2f}: indices sequential 0..{len(indices)-1}")

        # 验证质量恒定（粒子0应该始终是 m=1）
        for s in snapshots:
            # 直接从二进制读质量不方便，但可以验证位置一致性
            # 粒子的轨道应该是连续且约束在类太阳系尺度
            p0 = s["particles"][0]
            check(abs(p0["x"]) < 5 and abs(p0["y"]) < 5 and abs(p0["z"]) < 5,
                  f"t={s['time']:.2f}: particle 0 near origin (star)")
    finally:
        outpath.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate binary protocol output.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    args = parser.parse_args()

    print("=" * 60)
    print("Binary Protocol Validation Tests")
    print("Streamer: python -m cde2.streams.binary")
    print(f"Python:   {PYTHON}")
    print("=" * 60)

    test_struct_sizes()
    test_magic_values()
    test_no_input_file()
    test_default_simulation()
    test_position_scale()
    test_stream_consistency()

    print("\n" + "=" * 60)
    print(f"Results: {passed} passed, {failed} failed, {passed + failed} total")
    print("=" * 60)

    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
