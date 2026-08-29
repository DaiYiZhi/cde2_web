#!/usr/bin/env python3
"""
REBOUND 多线程/并行计算测试。

测试内容:
  1. 检测 REBOUND 是否编译了 OpenMP 支持（C 层多线程）
  2. 单仿真大 N 性能基准：不同粒子数下引力计算的吞吐量
  3. Python multiprocessing 并行：多个独立仿真同时运行，测量进程级加速比
  4. OpenMP 启用验证：尝试通过 ctypes 调用 reb_omp_set_num_threads

用法:
  python tools/benchmarks/rebound_threads.py
  python tools/benchmarks/rebound_threads.py --max-n 2000 --n-workers 8
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import platform
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from cde2.runtime.paths import runtime_paths

PATHS = runtime_paths()
ROOT = PATHS.app_root
LOCAL_REBOUND = ROOT / "third_party" / "rebound"
rebound = None


def load_rebound_module() -> Any:
    global rebound
    if rebound is not None:
        return rebound
    try:
        import rebound as rebound_module
    except Exception:
        if LOCAL_REBOUND.exists():
            sys.path.insert(0, str(LOCAL_REBOUND))
            import rebound as rebound_module
        else:
            raise SystemExit("REBOUND not installed and local tree not found.")
    rebound = rebound_module
    return rebound_module


# ─── OpenMP 检测 ──────────────────────────────────────────────────

def check_openmp_support() -> dict[str, Any]:
    """
    检测 REBOUND 是否编译了 OpenMP 支持。
    
    方法:
      1. 尝试通过 ctypes 加载 librebound 并查找 reb_omp_set_num_threads 符号
      2. 检查 setup.py 编译标志中是否包含 -DOPENMP
    """
    result = {
        "openmp_compiled": False,
        "omp_function_found": False,
        "omp_thread_count": 0,
        "method": "N/A",
    }

    rb = load_rebound_module()

    try:
        lib_path = Path(getattr(rb, "__libpath__", ""))
        if not lib_path.exists():
            search_roots = [
                Path(rb.__file__).parent,
                Path(rb.__file__).parent.parent,
                LOCAL_REBOUND,
            ]
            candidates = []
            for root in search_roots:
                for ext in [".pyd", ".so", ".dll"]:
                    candidates.extend(root.glob(f"librebound*{ext}"))
            if candidates:
                lib_path = candidates[0]
            else:
                raise FileNotFoundError("Could not locate librebound shared library")

        lib = ctypes.CDLL(str(lib_path))
        try:
            omp_func = lib.reb_omp_set_num_threads
            omp_func.restype = None
            omp_func.argtypes = [ctypes.c_int]
            result["omp_function_found"] = True
            result["openmp_compiled"] = True
            result["method"] = "ctypes symbol lookup"
        except AttributeError:
            result["method"] = "reb_omp_set_num_threads symbol not found (OpenMP not compiled)"

    except Exception as e:
        result["method"] = f"ctypes load failed: {e}"

    try:
        import omp
        result["omp_thread_count"] = omp.get_num_procs()
    except ImportError:
        try:
            result["omp_thread_count"] = os.cpu_count() or 0
        except Exception:
            result["omp_thread_count"] = 0

    return result


# ─── 单仿真基准 ──────────────────────────────────────────────────

def build_nbody_sim(rb: Any, n_particles: int, seed: int = 42) -> Any:
    """
    构建一个 N 体仿真：1 个中心恒星 + N-1 个随机行星。
    使用 basic 引力（O(N^2) 直接求和），这是 OpenMP 加速的目标。
    """
    import random
    rng = random.Random(seed)

    sim = rb.Simulation()
    sim.G = 1.0
    sim.integrator = "leapfrog"
    sim.dt = 0.01
    sim.gravity = "basic"

    sim.add(m=1.0, x=0.0, y=0.0, z=0.0, vx=0.0, vy=0.0, vz=0.0, r=0.01)

    for i in range(n_particles - 1):
        a = rng.uniform(0.5, 3.0)
        e = rng.uniform(0.0, 0.3)
        f = rng.uniform(0, 2 * math.pi)
        m = rng.uniform(1e-6, 1e-4)
        sim.add(m=m, a=a, e=e, f=f, primary=sim.particles[0])

    sim.move_to_com()
    return sim


def benchmark_single_sim(rb: Any, n_particles: int, t_end: float, dt: float) -> dict[str, Any]:
    """
    对单个仿真进行基准测试，返回耗时和吞吐量。
    """
    sim = build_nbody_sim(rb, n_particles)
    t_start = time.perf_counter()
    sim.integrate(t_end)
    elapsed = time.perf_counter() - t_start

    n_steps = int(t_end / dt)
    n_particles_actual = len(sim.particles)
    interactions_per_step = n_particles_actual * (n_particles_actual - 1) / 2

    return {
        "n_particles": n_particles_actual,
        "t_end": t_end,
        "elapsed_s": elapsed,
        "steps_per_sec": n_steps / elapsed if elapsed > 0 else 0,
        "interactions_per_sec": interactions_per_step * n_steps / elapsed if elapsed > 0 else 0,
    }


# ─── Multiprocessing 并行测试 ────────────────────────────────────

def _worker_simulate(args: tuple[int, float, float, int]) -> dict[str, Any]:
    """
    Worker 函数：在子进程中运行一个 REBOUND 仿真。
    返回 (worker_id, elapsed_s, n_particles)。
    """
    worker_id, n_particles, t_end, seed = args
    import rebound as rb_mod
    sim = build_nbody_sim(rb_mod, n_particles, seed=seed)
    t0 = time.perf_counter()
    sim.integrate(t_end)
    elapsed = time.perf_counter() - t0
    return {
        "worker_id": worker_id,
        "n_particles": len(sim.particles),
        "elapsed_s": elapsed,
    }


def benchmark_parallel(n_workers: int, n_particles: int, t_end: float) -> dict[str, Any]:
    """
    测试 multiprocessing 并行：同时运行 n_workers 个独立仿真。

    返回:
      - 顺序总时间（理论）
      - 实际并行总时间（墙钟）
      - 加速比
    """
    tasks = [(i, n_particles, t_end, 42 + i) for i in range(n_workers)]

    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=n_workers) as executor:
        futures = [executor.submit(_worker_simulate, task) for task in tasks]
        results = [f.result() for f in as_completed(futures)]
    wall_time = time.perf_counter() - t0

    sequential_time = sum(r["elapsed_s"] for r in results)
    speedup = sequential_time / wall_time if wall_time > 0 else 0

    return {
        "n_workers": n_workers,
        "n_particles": n_particles,
        "t_end": t_end,
        "wall_time_s": wall_time,
        "sequential_time_s": sequential_time,
        "speedup": speedup,
        "worker_results": sorted(results, key=lambda r: r["worker_id"]),
    }


# ─── 引力计算器对比 ──────────────────────────────────────────────

def benchmark_gravity_methods(rb: Any, n_particles: int, t_end: float) -> list[dict[str, Any]]:
    """对比不同引力计算方法（basic vs compensated vs tree）的性能。"""
    results = []
    for gravity_name in ["basic", "compensated", "tree"]:
        try:
            sim = build_nbody_sim(rb, n_particles)
            sim.gravity = gravity_name
            t0 = time.perf_counter()
            sim.integrate(t_end)
            elapsed = time.perf_counter() - t0
            results.append({
                "gravity": gravity_name,
                "elapsed_s": elapsed,
                "status": "OK",
            })
        except Exception as e:
            results.append({
                "gravity": gravity_name,
                "elapsed_s": 0,
                "status": f"ERROR: {e}",
            })
    return results


# ─── 主测试流程 ──────────────────────────────────────────────────

def run(args: argparse.Namespace) -> None:
    rb = load_rebound_module()

    print("=" * 72)
    print("  REBOUND Multi-Threading / Parallel Computation Test")
    print("=" * 72)
    print(f"  Python:          {sys.version}")
    print(f"  Platform:        {platform.platform()}")
    print(f"  CPU count:       {os.cpu_count()}")
    print(f"  REBOUND version: {rb.__version__}")
    print(f"  REBOUND file:    {rb.__file__}")
    print()

    # ── 测试 1: OpenMP 支持 ──
    print("-" * 72)
    print("  TEST 1: OpenMP Support Detection")
    print("-" * 72)

    omp_info = check_openmp_support()
    print(f"  OpenMP compiled:   {omp_info['openmp_compiled']}")
    print(f"  OMP function:      {omp_info['omp_function_found']}")
    print(f"  CPU threads:       {omp_info['omp_thread_count']}")
    print(f"  Detection method:  {omp_info['method']}")

    if omp_info["openmp_compiled"]:
        print("  >>> REBOUND is compiled with OpenMP. Gravity loops use multi-threading.")
    else:
        print("  >>> REBOUND is NOT compiled with OpenMP. Gravity loops run single-threaded.")
        print("  >>> To enable: set OPENMP=1 env var, then rebuild.")
        print("  >>> Note: MSVC OpenMP 2.0 has C99 incompatibilities (GCC/Clang recommended).")
    print()

    # ── 测试 2: 单仿真 N 体基准 ──
    print("-" * 72)
    print("  TEST 2: Single-Simulation N-body Benchmark")
    print("-" * 72)
    print(f"  {'N particles':>12s}  {'Time (s)':>10s}  {'Steps/s':>10s}  {'Interactions/s':>18s}")
    print(f"  {'-'*12}  {'-'*10}  {'-'*10}  {'-'*18}")

    n_values = [10, 50, 100, 200, 500]
    if args.max_n >= 1000:
        n_values.append(1000)
    if args.max_n >= 2000:
        n_values.append(2000)

    bench_results = []
    for n in n_values:
        if n > args.max_n:
            continue
        t_end = max(0.5, 5.0 / (n / 100.0))
        result = benchmark_single_sim(rb, n, t_end, 0.01)
        bench_results.append(result)
        print(f"  {result['n_particles']:12d}  {result['elapsed_s']:10.3f}  "
              f"{result['steps_per_sec']:10.1f}  {result['interactions_per_sec']:18.0f}")

    print()

    # ── 测试 3: 引力方法对比 ──
    print("-" * 72)
    print(f"  TEST 3: Gravity Method Comparison (N={args.gravity_n})")
    print("-" * 72)

    grav_results = benchmark_gravity_methods(rb, args.gravity_n, 2.0)
    for r in grav_results:
        if r["status"] == "OK":
            print(f"  {r['gravity']:16s}  {r['elapsed_s']:8.3f}s")
        else:
            print(f"  {r['gravity']:16s}  {r['status']}")

    if len([r for r in grav_results if r["status"] == "OK"]) >= 2:
        ok_results = [r for r in grav_results if r["status"] == "OK"]
        baseline = ok_results[0]["elapsed_s"]
        print(f"\n  Relative to {ok_results[0]['gravity']}:")
        for r in ok_results[1:]:
            ratio = r["elapsed_s"] / baseline
            print(f"    {r['gravity']:16s}  {ratio:.2f}x")
    print()

    # ── 测试 4: Multiprocessing 并行 ──
    print("-" * 72)
    print(f"  TEST 4: Python multiprocessing Parallel Scaling")
    print("-" * 72)
    print(f"  Sim per worker: N={args.worker_n}, t_end={args.worker_t_end}")
    print()

    cpu_count = os.cpu_count() or 2
    worker_counts = [1, 2]
    if cpu_count >= 4:
        worker_counts.append(4)
    if cpu_count >= 8 and args.n_workers >= 8:
        worker_counts.append(8)
    worker_counts = [w for w in worker_counts if w <= args.n_workers]

    print(f"  {'Workers':>8s}  {'Wall (s)':>10s}  {'Sequential (s)':>14s}  {'Speedup':>8s}  {'Efficiency':>11s}")
    print(f"  {'-'*8}  {'-'*10}  {'-'*14}  {'-'*8}  {'-'*11}")

    par_results = []
    for n_w in worker_counts:
        result = benchmark_parallel(n_w, args.worker_n, args.worker_t_end)
        par_results.append(result)
        efficiency = result["speedup"] / n_w * 100 if n_w > 0 else 0
        print(f"  {result['n_workers']:8d}  {result['wall_time_s']:10.3f}  "
              f"{result['sequential_time_s']:14.3f}  {result['speedup']:8.2f}x  {efficiency:10.1f}%")

    print()

    # ── 总结 ──
    print("=" * 72)
    print("  SUMMARY")
    print("=" * 72)
    print(f"  OpenMP (C-level threading):  {'ENABLED' if omp_info['openmp_compiled'] else 'NOT ENABLED'}")
    if omp_info["openmp_compiled"]:
        print(f"    Available CPU threads:     {omp_info['omp_thread_count']}")
        print(f"    Gravity loops parallelized: Yes (basic, compensated, tree, mercurius, trace)")

    print(f"  Python multiprocessing:      Available ({cpu_count} CPUs)")
    if par_results:
        best = max(par_results, key=lambda r: r["speedup"])
        print(f"    Best speedup:              {best['speedup']:.2f}x with {best['n_workers']} workers")
        print(f"    Best efficiency:           {best['speedup']/best['n_workers']*100:.1f}%")

    print()
    if not omp_info["openmp_compiled"]:
        print("  NOTE: To enable OpenMP multi-threading for gravity computation:")
        print("    1. Install GCC/MinGW (recommended) or use Linux/macOS")
        print("    2. Set environment variable: OPENMP=1")
        print("    3. Rebuild: pip install -e .")
        print("    MSVC OpenMP 2.0 has C99 incompatibilities and is NOT recommended.")


# ─── 命令行参数 ──────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test REBOUND multi-threading and parallel computation capabilities."
    )
    parser.add_argument("--max-n", type=int, default=1000,
                        help="Max particle count for single-sim benchmark (default 1000)")
    parser.add_argument("--gravity-n", type=int, default=200,
                        help="Particle count for gravity method comparison (default 200)")
    parser.add_argument("--n-workers", type=int, default=8,
                        help="Max worker count for multiprocessing test (default 8)")
    parser.add_argument("--worker-n", type=int, default=100,
                        help="Particles per worker in multiprocessing test (default 100)")
    parser.add_argument("--worker-t-end", type=float, default=2.0,
                        help="t_end per worker in multiprocessing test (default 2.0)")
    return parser.parse_args()


if __name__ == "__main__":
    run(parse_args())
