"""Bounded synthetic flight-core scaling diagnostic; run via managed WSL exec.

Each case runs in its own process with a wall deadline. Timeout rows are lower
bounds, never fabricated latency distributions. All fixtures and reports remain
in managed temporary storage; no adopted Rail or live maneuver is touched.
"""
from __future__ import annotations

import argparse
import ctypes.util
import hashlib
import importlib.util
import json
import multiprocessing as mp
import os
from pathlib import Path
import platform
import tempfile
import time

import rebound

from maneuver_preview import distribution, scene
from cde2.maneuvers.model import parse_plan
from cde2.maneuvers.preview import restore


CASES = [(1, 1, 0, 2), (10, 32, 0, 2), (100, 32, 0, 2), (1000, 128, 0, 2),
         (1, 1, 1, 2), (1, 1, 32, 32), (1, 1, 128, 256)]


def measure(connection, spec, backend, repeats):
    os.environ["CDE2_FLIGHT_BACKEND"] = backend
    dynamic, sources, segments, keys = spec
    try:
        with tempfile.TemporaryDirectory(prefix="cde2-flight-scale-") as folder:
            initial, snapshot_fn, table = scene(Path(folder), sources)
            try:
                for index in range(1, dynamic):
                    initial.sim.add(m=0, x=7e6+100*index, vy=7546.053)
                    initial.register(f"ship_{index}", index)
                snapshot = snapshot_fn()
                raw = {"schema": "cde2.maneuver-plan.v1", "id": "scale", "name": "Scale", "revision": 1,
                       "body_id": "ship", "segments": [
                           {"id": f"burn_{i}", "kind": "burn", "start_s": 2*i, "duration_s": 1,
                            "isp_s": 300, "direction": {"mode": "vector", "vector": [1, 0, 0]},
                            "thrust_curve": [{"t_s": j/(keys-1), "thrust_n": .1+(j%2)*.1} for j in range(keys)]}
                           for i in range(segments)]}
                plan = parse_plan(raw) if segments else None
                records, calls = [], []
                for _ in range(repeats+1):
                    flight, reader = restore(snapshot)
                    try:
                        if plan:
                            flight.schedule(plan, 0)
                        began = time.perf_counter()
                        flight.advance(max(10, 2*segments))
                        records.append((time.perf_counter()-began)*1000)
                        calls.append(flight.native.calls if flight.native else None)
                    finally:
                        reader.close()
                connection.send({"status": "ok", "cold_ms": records[0], "warm": distribution(records[1:]),
                    "force_calls": calls, "fixture_sha256": hashlib.sha256(json.dumps((spec, raw), sort_keys=True).encode()).hexdigest()})
            finally:
                if table:
                    table.close()
    except Exception as exc:
        connection.send({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flight-core", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 20 or args.timeout <= 0:
        parser.error("at least 20 warm repetitions and a positive deadline are required")
    os.environ["CDE2_FLIGHT_CORE"] = str(args.flight_core.resolve(strict=True))
    context = mp.get_context("spawn")
    rows = []
    for spec in CASES:
        for backend in ("python", "native"):
            receive, send = context.Pipe(duplex=False)
            process = context.Process(target=measure, args=(send, spec, backend, args.repeats))
            process.start()
            send.close()
            if receive.poll(args.timeout):
                try:
                    result = receive.recv()
                except EOFError:
                    result = {"status": "failed", "error": "child exited without a result"}
            else:
                result = {"status": "timeout", "case_total_lower_bound_s": args.timeout}
            process.join(timeout=1)
            if process.is_alive():
                process.terminate()
                process.join(timeout=3)
            receive.close()
            row = {"dynamic": spec[0], "sources": spec[1], "segments": spec[2], "keys": spec[3],
                   "backend": backend, **result}
            rows.append(row)
            print(json.dumps(row), flush=True)
    report = {"schema": "cde2.flight-scale.v1", "scope": "flight.advance only; setup/IPC/JSON/browser excluded",
        "rebound_version": rebound.__version__, "python": platform.python_version(), "platform": platform.platform(),
        "library_sha256": hashlib.sha256(args.flight_core.read_bytes()).hexdigest(),
        "available_libraries": {"gsl": ctypes.util.find_library("gsl"),
            **{name: importlib.util.find_spec(name) is not None for name in ("tudatpy", "orjson", "spiceypy")}},
        "cases": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
