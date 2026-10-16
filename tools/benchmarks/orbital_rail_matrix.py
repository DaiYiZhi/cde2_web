"""Bounded Rail quality/cost diagnostic through managed WSL exec.

Generate candidates only in managed temp/ephemeris. All candidates share the
adopted Rail's bodies, kernels, epoch and held-out CSPICE query grid. Separate
uninstrumented uncached predictions from native diagnostic attribution. This
tool neither adopts candidates nor changes historical P4 acceptance results.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import orbital_p1 as p1
import orbital_validation_ephemeris as ephemeris
from orbital_validation import write_json

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_suffix(".json")


def validate_profile(profile):
    if profile.get("schema") != "cde2.rail-quality-cost-profile.v1":
        raise ValueError("unsupported Rail matrix profile")
    intervals = profile["intervals_s"]
    if not intervals or len(set(intervals)) != len(intervals):
        raise ValueError("intervals must be nonempty and unique")
    duration = profile["duration_s"]
    if not isinstance(duration, (float, int)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be finite and positive")
    for dt in intervals:
        if type(dt) is not int or dt <= 0 or duration % dt:
            raise ValueError("intervals must be positive integers that divide the duration exactly")
    if profile["policies"] != ["linear-v1", "hermite-v1"]:
        raise ValueError("the matrix requires both explicit policies in frozen order")
    for key, minimum in (("blocks", 2), ("repeats", 2), ("samples", 2), ("seed", 0)):
        if type(profile["performance"][key]) is not int or profile["performance"][key] < minimum:
            raise ValueError("invalid performance "+key)
    if profile["performance"]["blocks"] % 2:
        raise ValueError("use an even number of blocks to balance reversed order")
    for key in ("horizon_s", "timeout_s"):
        value = profile["performance"][key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("invalid performance "+key)
    if profile["performance"]["horizon_s"]+2*max(intervals) > duration:
        raise ValueError("Rail coverage must allow force trial stages past the prediction endpoint")
    return profile


def common_times(table, profile):
    # Build once from the adopted table, never separately from each candidate.
    times, interval = ephemeris.held_out_times(table, {
        "start_s": 0., "duration_s": profile["duration_s"], "max_probes": profile["max_probes"]})
    return times, interval


def quality(table, times, truth):
    import numpy as np
    scale = ephemeris.validate_metadata(table.header, {}, legacy=not table.hermite)
    states = np.asarray([table.sample(t) for t in times])*scale
    if states.shape != truth.shape or not np.isfinite(states).all() or not np.isfinite(truth).all():
        raise ValueError("candidate/reference state coverage or finiteness mismatch")
    position = np.linalg.norm(states[:, :, :3]-truth[:, :, :3], axis=2)
    velocity = np.linalg.norm(states[:, :, 3:]-truth[:, :, 3:], axis=2)
    bodies = [{"body_id": body["body_id"], "position_m": ephemeris._summary(position[:, i]),
               "velocity_m_s": ephemeris._summary(velocity[:, i]),
               "max_position_time_s": times[int(np.argmax(position[:, i]))],
               "max_velocity_time_s": times[int(np.argmax(velocity[:, i]))],
               "accuracy_status": "measured"} for i, body in enumerate(table.bodies)]
    return bodies, states, position, velocity


def distribution(values):
    values = sorted(float(value) for value in values)
    if not values:
        return {"count": 0, "p50": None, "p95": None, "max": None}

    def rank(fraction):
        return values[max(0, min(len(values)-1, math.ceil(fraction*len(values))-1))]

    return {"count": len(values), "p50": rank(.50), "p95": rank(.95), "max": values[-1]}


def _candidate_summary(candidate_id, candidates, runs):
    candidate = next(row for row in candidates if row["id"] == candidate_id)
    selected = [row for row in runs if row["candidate"] == candidate_id]
    warm = [record["calculate_ms"] for row in selected for record in row["records"] if record["kind"] == "warm"]
    diagnostic = [record["diagnostics"]["native"] for row in selected
                  for record in row["records"] if record["kind"] == "diagnostic"]
    loads = [row["load_ms"] for row in selected]
    queries = [value for row in selected for value in row["query_mean_us_per_batch"]]
    def metric(name, scale=1.):
        return distribution([float(value[name])*scale for value in diagnostic])

    def metric_any(names, scale=1.):
        return distribution([float(next(value[name] for name in names if name in value))*scale
                              for value in diagnostic])
    worst_position = max(body["position_m"]["max"] for body in candidate["bodies"])
    worst_velocity = max(body["velocity_m_s"]["max"] for body in candidate["bodies"])
    return {"candidate": candidate_id, "bytes": candidate["bytes"],
            "quality": {"worst_position_max_m": worst_position,
                        "worst_velocity_max_m_s": worst_velocity,
                        "worst_position_body": max(candidate["bodies"], key=lambda row: row["position_m"]["max"])["body_id"],
                        "worst_velocity_body": max(candidate["bodies"], key=lambda row: row["velocity_m_s"]["max"])["body_id"]},
            "warm_calculate_ms": distribution(warm), "load_ms": distribution(loads),
            "rail_query_us_per_batch": distribution(queries),
            "diagnostics": {"accepted_steps": metric("accepted_steps"),
                            "rejected_steps": metric("rejected_steps"),
                            "force_calls": metric("force_calls"),
                            "rail_queries": metric("rail_queries"),
                            "rail_evaluations": metric("rail_evaluations"),
                            "integrate_ms": metric("integrate_wall_ns", 1e-6),
                            "force_ms": metric_any(("force_wall_ns", "h3_force_wall_ns"), 1e-6),
                            "rail_ms": metric_any(("rail_wall_ns", "h3_rail_wall_ns"), 1e-6),
                            "sample_ms": metric("sample_wall_ns", 1e-6)}}


def measure(config):
    """Fresh process per candidate/block, actual IAS15 work on every request."""
    import numpy as np
    from orbital_h3 import physical_hashes, setup
    setup({"installation": config["installation"], "mode": "default"})
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeContext
    from cde2.maneuvers.preview import calculate
    from cde2.streams.rail_table import RailTable
    from cde2.streams.rails import gravity_sources, source_gravity_constant

    spec = config["performance"]
    began = time.perf_counter()
    table = RailTable(Path(config["rail"]), verify_all=True)
    load_ms = (time.perf_counter()-began)*1000
    try:
        units = Units.from_metadata(table.header)
        center = next(i for i, body in enumerate(table.bodies) if body["body_id"] == "earth")
        radius = 7e6
        speed = math.sqrt(6.67430e-11*table.bodies[center]["mass_kg"]/radius)
        state = list(config["initial_earth_si"])
        state[0] += radius
        state[4] += speed
        sim = rebound.Simulation()
        sim.G = 0
        sim.integrator = "ias15"
        sim.rand_seed = spec["seed"]
        sim.add(**dict(zip(("x", "y", "z", "vx", "vy", "vz"),
                           [v/units.meters_per_unit for v in state])))
        core = NativeContext(sim)
        core.configure_rail(table, source_gravity_constant(table), gravity_sources(table), 0.)
        flight = FlightDynamics(sim, units, {"ship": 0}, native=core, external_state=core.external_state)
        flight.register("ship", 0, 850., 100.)
        snapshot = {**flight.snapshot(), "rail": {"path": str(table.path), "softening": 0,
                     "descriptor": table.descriptor.to_dict()},
                    "render_indices": {**{b["body_id"]: i for i, b in enumerate(table.bodies)},
                                       "ship": table.body_count}}
        request = {"horizon_s": spec["horizon_s"], "samples": spec["samples"],
                   "required_body_ids": ["ship", "earth"]}
        records = []
        fingerprint = None
        for index in range(spec["repeats"]+2):
            diagnostic = index == spec["repeats"]+1
            began = time.perf_counter()
            value = calculate(snapshot, {**request, "_diagnostics": diagnostic}, cache=None, array_output=True)
            elapsed_ms = (time.perf_counter()-began)*1000
            if not value["complete"] or value["prefix_cache_hit"] or value["trajectory_cache_hit"]:
                raise AssertionError("matrix cost requires complete uncached integration")
            physical = physical_hashes(value)
            if fingerprint is not None and physical != fingerprint:
                raise AssertionError("repeat/diagnostics changed physical output")
            fingerprint = physical
            record = {"kind": "diagnostic" if diagnostic else "cold" if index == 0 else "warm",
                      "calculate_ms": elapsed_ms, "timings_ms": value["timings_ms"], "physical_sha256": physical,
                      "output_points": len(value["times_s"])*len(value["_trajectory"][0])}
            if diagnostic:
                record["diagnostics"] = value["diagnostics"]
                if value["diagnostics"]["native"]["accepted_steps"] <= 0:
                    raise AssertionError("no actual native integration observed")
            records.append(record)
        if sim.t != 0 or flight.crafts["ship"].fuel_mass_kg != 100 or flight.executions:
            raise AssertionError("preview changed source state")
        times = np.asarray(config["query_times_s"])
        times = times[np.random.default_rng(spec["seed"]).permutation(len(times))]
        # Compare native and Python states before timing; each consumer reads
        # exactly the same file and query times, including reverse queries.
        max_delta = 0.
        for t in times:
            actual = np.asarray(core.rail_sample(float(t))).reshape(table.body_count, 6)
            expected = np.asarray(table.sample(float(t)))
            max_delta = max(max_delta, float(np.max(np.abs(actual-expected))))
        if max_delta != 0:
            raise AssertionError(f"native/Python Rail mismatch: {max_delta}")
        query_us = []
        for _ in range(spec["repeats"]):
            began = time.perf_counter()
            for t in times:
                core.rail_sample(float(t))
            query_us.append((time.perf_counter()-began)*1e6/len(times))
        return {"load_ms": load_ms, "records": records, "query_mean_us_per_batch": query_us,
                "query_count_per_batch": len(times), "native_python_max_delta": max_delta,
                "affinity": sorted(os.sched_getaffinity(0)), "rand_seed": spec["seed"]}
    finally:
        table.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--ephemeris-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--profile", type=Path, default=PROFILE)
    args = parser.parse_args()
    profile = validate_profile(json.loads(args.profile.read_text(encoding="utf-8")))
    if args.output_dir.exists():
        parser.error("use a new report directory; existing evidence is never overwritten")
    candidates_dir = ROOT/"temp/ephemeris/tests"/args.output_dir.name
    if candidates_dir.exists():
        parser.error("candidate directory already exists; choose a new report name")
    installation = p1.verify_installation(args.installation)
    sys.path.insert(0, str(args.installation/"python"))
    import numpy as np
    import spiceypy as spice
    from cde2.streams.rail_table import RailTable
    from orbital_p4_spice import Reference, generate
    args.output_dir.mkdir(parents=True)
    candidates_dir.mkdir(parents=True)
    report_path = args.output_dir/"report.json"
    report = {"schema": "cde2.rail-quality-cost.v1", "status": "running", "profile": profile,
              "profile_sha256": p1.digest(args.profile), "installation": installation,
              "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
              "scripts": {name: p1.digest(Path(__file__).with_name(name)) for name in (
                  "orbital_rail_matrix.py", "orbital_validation_ephemeris.py", "orbital_p4_spice.py", "orbital_h3.py")},
              "machine": platform.platform(), "candidates": [], "runs": [], "accuracy_certified": False,
              "adopted": False,
              "timing_contract": "Fresh process per block/candidate, natural GC, cache=None, no page-cache flush. Calculate includes restore, integrate and array output; query includes ctypes. Diagnostics excluded from timed distributions. Nested times are not additive."}
    write_json(report_path, report)
    table = None
    try:
        table = RailTable(args.rail, verify_all=True)
        if ephemeris.validate_metadata(table.header, {}, legacy=not table.hermite) != .01 or table.start != 0:
            raise ValueError("this P4-derived matrix requires the adopted cm Rail starting at relative zero")
        if table.interpolation != "linear-v1" or table.sample_dt not in profile["intervals_s"]:
            raise ValueError("profile must include the selected linear baseline interval")
        times, interval = common_times(table, profile)
        report["adopted_rail"] = table.descriptor.to_dict()
        report["adopted_rail_path"] = str(args.rail)
        spice.kclear()
        report["kernels"] = ephemeris.verify_kernels(table.header, args.ephemeris_root, spice, time.monotonic()+300)
        report["kernel_manifest_sha256"] = p1.digest(ephemeris.MANIFEST)
        if spice.namfrm(table.header["frame"]) == 0 or abs(spice.str2et(table.header["epoch"])-table.header["et_start_seconds_tdb"]) > max(2*math.ulp(table.header["et_start_seconds_tdb"]), 1e-9):
            raise ValueError("invalid frame or inconsistent UTC/TDB epoch")
        reference = Reference(spice, table.header)
        truth = np.stack([reference.body(body, times) for body in table.bodies], axis=1)
        np.savez_compressed(args.output_dir/"reference.npz", times_s=times, states_si=truth)
        report["queries"] = {**interval, "count": len(times), "reference_sha256": p1.digest(args.output_dir/"reference.npz"),
                             "shared_across_all_candidates": True, "spice_version": spice.tkvrsn("TOOLKIT")}
        center = next(i for i, b in enumerate(table.bodies) if b["body_id"] == "earth")
        initial = truth[0, center].tolist()
        for dt in profile["intervals_s"]:
            for policy in profile["policies"]:
                identifier = f"{policy}-{dt}"
                path = candidates_dir/(identifier+".trk")
                generate(reference, path, dt, profile["duration_s"], linear=policy == "linear-v1")
                candidate = RailTable(path, verify_all=True)
                try:
                    if policy == table.interpolation and dt == table.sample_dt:
                        with table.path.open("rb") as old, path.open("rb") as new:
                            old.seek(table.data_offset); new.seek(candidate.data_offset)
                            if old.read() != new.read():
                                raise AssertionError("regenerated baseline knots differ from the adopted file")
                        report["baseline_knots_bitwise_equal"] = True
                    bodies, states, p, v = quality(candidate, times, truth)
                    raw = args.output_dir/(identifier+".npz")
                    np.savez_compressed(raw, candidate_si=states, position_error_m=p, velocity_error_m_s=v)
                    report["candidates"].append({"id": identifier, "rail_path": str(path), "rail_sha256": p1.digest(path),
                        "bytes": path.stat().st_size, "descriptor": candidate.descriptor.to_dict(), "bodies": bodies,
                        "raw_sha256": p1.digest(raw)})
                finally:
                    candidate.close()
                write_json(report_path, report)
                print(json.dumps({"quality_completed": identifier}), flush=True)
        for block in range(profile["performance"]["blocks"]):
            ordered = report["candidates"] if block % 2 == 0 else list(reversed(report["candidates"]))
            for candidate in ordered:
                config = {"installation": str(args.installation), "rail": candidate["rail_path"],
                          "performance": profile["performance"], "initial_earth_si": initial, "query_times_s": times}
                stem = f"block-{block}-{candidate['id']}"
                write_json(args.output_dir/(stem+"-input.json"), config)
                with (args.output_dir/(stem+".json")).open("w") as output, (args.output_dir/(stem+".stderr")).open("w") as error:
                    result = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config), text=True,
                                            stdout=output, stderr=error, timeout=profile["performance"]["timeout_s"])
                if result.returncode:
                    raise RuntimeError(f"{stem} exited {result.returncode}; raw stdout/stderr retained")
                row = json.loads((args.output_dir/(stem+".json")).read_text())
                report["runs"].append({"block": block, "candidate": candidate["id"], **row})
                write_json(report_path, report)
                print(json.dumps({"cost_completed": stem}), flush=True)
        if p1.digest(args.rail) != report["adopted_rail"]["sha256"]:
            raise AssertionError("adopted Rail changed during diagnostic")
        report["summaries"] = [_candidate_summary(candidate["id"], report["candidates"], report["runs"])
                                for candidate in report["candidates"]]
        report["paired_cost_ratios"] = []
        for dt in profile["intervals_s"]:
            linear = next(row for row in report["summaries"] if row["candidate"] == f"linear-v1-{dt}")
            hermite = next(row for row in report["summaries"] if row["candidate"] == f"hermite-v1-{dt}")
            report["paired_cost_ratios"].append({"dt_s": dt,
                "hermite_over_linear_warm_p50": hermite["warm_calculate_ms"]["p50"] / linear["warm_calculate_ms"]["p50"],
                "hermite_over_linear_warm_p95": hermite["warm_calculate_ms"]["p95"] / linear["warm_calculate_ms"]["p95"],
                "hermite_over_linear_query_p50": hermite["rail_query_us_per_batch"]["p50"] / linear["rail_query_us_per_batch"]["p50"],
                "hermite_over_linear_sample_p50": hermite["diagnostics"]["sample_ms"]["p50"] / linear["diagnostics"]["sample_ms"]["p50"]})
        report["interpretation"] = {
            "quality": "finite shared held-out CSPICE samples; no continuous bound and no accuracy certification",
            "cost": "warm calculate includes restore/integration/array output; query and diagnostics are separate; nested timings are not additive",
            "decision": "diagnostic only; no Rail or interpolation policy is adopted",
        }
        report["status"] = "completed"
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if table is not None:
            table.close()
        spice.kclear()
        write_json(report_path, report)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        print(json.dumps(measure(json.load(sys.stdin)), allow_nan=False))
    else:
        main()
