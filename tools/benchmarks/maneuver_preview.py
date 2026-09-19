"""Measure cold/warm prediction and process setup separately through the service.

Run with the documented Windows managed WSL exec path. Fixtures are synthetic
SI scenes; no live runtime, adopted rail or plan is modified by this diagnostic.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import hashlib
import os
import platform
import statistics
import struct
import tempfile
import time
from pathlib import Path

import rebound

from cde2.maneuvers.dynamics import FlightDynamics
from cde2.maneuvers.model import Units
from cde2.maneuvers.preview import PredictionJob, restore
from cde2.maneuvers.service import ManeuverService


def distribution(values):
    ordered = sorted(values)
    return {"n": len(values), "median_ms": statistics.median(values),
            "p95_ms": ordered[max(0, math.ceil(len(values)*.95)-1)], "max_ms": max(values)}


def scene(scratch, rail_bodies=0):
    sim = rebound.Simulation()
    sim.G = 0 if rail_bodies else 6.6743e-11
    sim.integrator = "ias15"
    if not rail_bodies:
        sim.add(m=5.972168e24)
    sim.add(m=0, x=7000000, vy=7546.053)
    flight = FlightDynamics(sim, Units(1), {"ship": 0 if rail_bodies else 1})
    flight.register("ship", 0 if rail_bodies else 1, 850, 100)
    if not rail_bodies:
        flight.body_indices["earth"] = 0
        return flight, flight.snapshot, None
    bodies = [{"body_id": "earth", "mass_kg": 5.972168e24}]
    states = [0.0]*6
    for i in range(1, rail_bodies):
        bodies.append({"body_id": f"source_{i}", "mass_kg": 1e22})
        states.extend([1e9*i, 2e8*i, 0, 0, 0, 0])
    header = {"frame_count": 2, "body_count": rail_bodies, "sample_dt_seconds": 20000,
              "duration_seconds": 20000, "frame": "simulation_inertial", "bodies": bodies,
              "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"}}
    encoded = json.dumps(header).encode()
    path = scratch / f"synthetic-{rail_bodies}.trk"
    path.write_bytes(b"CDE2TRK1"+struct.pack("<I", len(encoded))+encoded+struct.pack(f"<{len(states)*2}d", *(states*2)))
    original = flight.snapshot()
    original["rail"] = {"path": str(path), "softening": 0}
    original["render_indices"] = {body["body_id"]: i for i, body in enumerate(bodies)}
    original["render_indices"]["ship"] = rail_bodies
    flight, table = restore(original)
    def snapshot():
        value = flight.snapshot()
        value.update(rail=original["rail"], render_indices=original["render_indices"])
        return value
    return flight, snapshot, table


def plan(long):
    nodes = [600, 5000, 10000] if long else [60]
    return {"schema": "cde2.maneuver-plan.v1", "id": "benchmark", "name": "Benchmark",
            "revision": 1, "body_id": "ship", "scene_frame": "simulation_inertial",
            "segments": [{"id": f"node-{i}", "kind": "impulse", "start_s": start, "duration_s": 0,
                          "isp_s": 300, "delta_v_m_s": 5,
                          "direction": {"mode": "frame", "frame": "RTN", "reference_body_id": "earth", "vector": [0, 1, 0]}}
                         for i, start in enumerate(nodes)]}


def measure_service(service, command):
    begin = time.perf_counter()
    ack = service.handle(command, 0)
    if not ack.get("queued"):
        raise RuntimeError(ack)
    first = None
    while time.perf_counter()-begin < 35:
        for packet in service.poll():
            if packet.get("request_id") != command["request_id"]:
                continue
            elapsed = (time.perf_counter()-begin)*1000
            if packet.get("preview") and first is None:
                first = elapsed
            if not packet.get("progress"):
                if not packet["ok"]:
                    raise RuntimeError(packet)
                return {"first_result_ms": first, "complete_ms": elapsed,
                        "timings_ms": packet.get("timings_ms", packet["preview"].get("timings_ms")),
                        "coverage_end_s": packet["preview"].get("coverage_end_s"),
                        "coverage_complete": packet["preview"].get("complete"),
                        "prefix_cache_hit": packet["preview"].get("prefix_cache_hit"),
                        "output_points": sum(len(points) for points in packet["preview"]["tracks_m"].values())}
        time.sleep(.001)
    raise TimeoutError("prediction benchmark exceeded 35 seconds")


def run_case(scratch, name, repeats, *, rail_bodies=0, long=False):
    flight, snapshot, table = scene(scratch, rail_bodies)
    service = ManeuverService(lambda: flight, end_time=20000, snapshot=snapshot)
    raw = plan(long)
    base = {"command": "maneuver.preview", "stream_instance_id": service.instance_id,
            "body_id": "ship", "effective_time_s": 0, "horizon_s": 12000 if long else 3600,
            "samples": 256, "reference_body_id": "earth", "view_reference_body_id": "earth",
            "selected_node_id": raw["segments"][-1]["id"]}
    result = {"case": name, "repeats": repeats, "rail_bodies": rail_bodies, "horizon_s": base["horizon_s"]}
    try:
        for purpose in ("interactive", "confirm"):
            records = []
            for i in range(repeats+1):
                candidate = copy.deepcopy(raw)
                candidate["segments"][-1]["delta_v_m_s"] += i*.1
                records.append(measure_service(service, {**base, "purpose": purpose, "plan": candidate,
                                                        "request_id": f"{purpose}-{i}", "edit_revision": i}))
            result[purpose] = {"first": records[0],
                               "warm_first_result": distribution([row["first_result_ms"] for row in records[1:]]),
                               "warm_completion": distribution([row["complete_ms"] for row in records[1:]]), "runs": records[1:]}
        # Disposable processes provide a reuse-related comparison, including
        # spawn, Rail caching and progress/IPC differences. This neither isolates
        # process startup alone nor measures an old-release end-to-end speedup.
        disposable = []
        for _ in range(min(3, repeats)):
            begin = time.perf_counter()
            job = PredictionJob(snapshot(), {**base, "plan": raw, "required_body_ids": ["ship", "earth"]})
            try:
                while True:
                    packet = job.poll()
                    if packet is not None and not packet.get("progress"):
                        if not packet["ok"]:
                            raise RuntimeError(packet)
                        disposable.append((time.perf_counter()-begin)*1000)
                        break
                    if time.perf_counter()-begin > 35:
                        raise TimeoutError("disposable benchmark exceeded 35 seconds")
                    time.sleep(.001)
            finally:
                job.close()
        result["disposable_confirm"] = distribution(disposable)
        assert flight.sim.t == 0 and flight.crafts["ship"].fuel_mass_kg == 100 and not flight.executions
        return result
    finally:
        service.close()
        if table is not None:
            table.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--backend", choices=("python", "native"), default="native")
    parser.add_argument("--flight-core", type=Path, help="Exact managed shared-library artifact for native diagnostics")
    parser.add_argument("--summary", action="store_true", help="Print distributions only; retain all runs in the report")
    parser.add_argument("--output", type=Path, help="Optional report path under managed temp/ or an explicit external location")
    args = parser.parse_args()
    os.environ["CDE2_FLIGHT_BACKEND"] = args.backend
    if args.flight_core:
        os.environ["CDE2_FLIGHT_CORE"] = str(args.flight_core.resolve(strict=True))
    if args.repeats < 2:
        parser.error("--repeats must be at least 2")
    with tempfile.TemporaryDirectory(prefix="cde2-preview-benchmark-") as path:
        cases = [run_case(Path(path), "earth", args.repeats),
                 run_case(Path(path), "earth-long-three-nodes", args.repeats, long=True),
                 run_case(Path(path), "rail-32-sources", args.repeats, rail_bodies=32)]
    root = Path(__file__).resolve().parents[2]
    inputs = [*sorted((root / "src/cde2/maneuvers").glob("*.py")), root / "src/cde2/streams/rails.py",
              *sorted((root / "src/native/jolt_consumer/flight_core").glob("*"))]
    report = {"schema": "cde2.maneuver-benchmark.v1", "rebound_version": rebound.__version__, "cases": cases,
              "backend": args.backend, "python": platform.python_version(), "platform": platform.platform(),
              "cpu": Path("/proc/cpuinfo").read_text().split("model name", 1)[-1].splitlines()[0].strip().lstrip(":").strip(),
              "threads": {key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")},
              "code_sha256": {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                              for path in inputs if path.is_file()},
              "scope": "Isolated prediction service; excludes Dashboard transport, browser input and render. Synthetic Rail fixture."}
    encoded = json.dumps(report, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded+"\n", encoding="utf-8")
    if args.summary:
        print(json.dumps({"backend": args.backend, "cases": [{"case": c["case"],
            "interactive": c["interactive"]["warm_completion"], "confirm": c["confirm"]["warm_completion"]}
            for c in cases]}, indent=2))
    else:
        print(encoded)


if __name__ == "__main__":
    main()
