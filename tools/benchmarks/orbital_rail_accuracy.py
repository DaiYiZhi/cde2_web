"""Current-installation Rail accuracy repair and separated loading/prediction costs.

Run with the managed WSL diagnostic entry. Only new temp paths are written.
The production generator creates the candidate; direct CSPICE validates its
stored knots/interpolated states. This tool never promotes a Rail or edits config.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

import orbital_p1 as p1
import orbital_validation_ephemeris as ephemeris
from orbital_rail_matrix import distribution
from orbital_validation import write_json

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_suffix(".json")


def stored_states(table, times, body_index):
    """Vectorized diagnostic equivalent, checked against real consumers below."""
    import numpy as np
    from orbital_p4_spice import vector_hermite
    times = np.asarray(times)
    table.require_coverage(float(times.min()), float(times.max()))
    frames = np.memmap(table._file, mode="r", offset=table.data_offset, dtype="<f8",
                       shape=(table.frame_count, table.body_count, 6))
    if not table.hermite:
        position = np.clip(times/table.sample_dt, 0, table.frame_count-1)
        left = position.astype(int)
        a, b = frames[left, body_index], frames[np.minimum(left+1, table.frame_count-1), body_index]
        return a+(b-a)*(position-left)[:, None]
    left = np.minimum(((times-table.start)/table.sample_dt).astype(int), table.frame_count-2)
    t0 = table.start+left*table.sample_dt
    left = np.where(times < t0, left-1, left)
    t0 = table.start+left*table.sample_dt
    t1 = np.minimum(table.start+(left+1)*table.sample_dt, table.end)
    h = t1-t0
    u = (times-t0)/h
    a, b = frames[left, body_index], frames[left+1, body_index]
    return vector_hermite(a, b, u, h)


def quality(table, reference, profile, output, baseline):
    """Every interval midpoint and P4 stratified/knot-side windows, actual file."""
    import numpy as np
    from orbital_p4_spice import queries, summary
    output.mkdir()
    _, _, _, times = queries(table.end, table.sample_dt, profile["spice"])
    knots = np.linspace(0, table.frame_count-1, 4096).astype(int)*table.sample_dt
    knots = np.minimum(knots, table.end)
    times = np.unique(np.concatenate((times, knots, [table.start, table.end],
                                     np.nextafter(knots[1:], -np.inf),
                                     np.nextafter(knots[:-1], np.inf))))
    days = np.unique(np.append(np.arange(0., table.end, 86400.), table.end))
    mercury = next(b for b in table.bodies if b["body_id"] == "mercury")
    sun = next(b for b in table.bodies if b["body_id"] == "sun")
    radius = np.linalg.norm(reference.body(mercury, days)[:, :3]-reference.body(sun, days)[:, :3], axis=1)
    perihelion = float(days[np.argmin(radius)])
    windows = {"year": np.ones(len(times), bool), "mercury-perihelion": abs(times-perihelion) <= 86400,
               "first": times <= table.sample_dt, "last": times >= table.end-table.sample_dt}
    windows.update({f"fast-satellites-day-{day}": abs(times-day*86400) <= 86400 for day in (0, 90, 180, 270)})
    windows["fast-satellites"] = np.logical_or.reduce([windows[f"fast-satellites-day-{day}"] for day in (0, 90, 180, 270)])
    np.savez_compressed(output/"times.npz", times_s=times)
    result = {"query_count_per_body": len(times), "times_sha256": p1.digest(output/"times.npz"),
              "mercury_perihelion_daily_grid_s": perihelion, "bodies": [], "passed": True}
    for i, body in enumerate(table.bodies):
        measured = stored_states(table, times, i)/100
        truth = reference.body(body, times)
        if not np.isfinite(measured).all() or not np.isfinite(truth).all():
            raise ValueError("non-finite candidate/reference")
        p = np.linalg.norm(measured[:, :3]-truth[:, :3], axis=1)
        v = np.linalg.norm(measured[:, 3:]-truth[:, 3:], axis=1)
        old = stored_states(baseline, times, i)/100-truth
        old_p = np.linalg.norm(old[:, :3], axis=1)
        old_v = np.linalg.norm(old[:, 3:], axis=1)
        raw = output/(body["body_id"]+".npz")
        np.savez_compressed(raw, position_error_m=p, velocity_error_m_s=v,
                            baseline_position_error_m=old_p, baseline_velocity_error_m_s=old_v)
        budget = profile["budgets"].get(body["body_id"], profile["budgets"]["other_each"])
        rows = []
        for name, mask in windows.items():
            if not mask.any():
                raise AssertionError("empty required accuracy window: "+name)
            ps, vs = summary(p[mask]), summary(v[mask])
            passed = (ps["max"] <= budget["position_max_m"] and ps["p95"] <= budget["position_p95_m"]
                      and vs["max"] <= budget["velocity_max_m_s"] and vs["p95"] <= budget["velocity_p95_m_s"])
            rows.append({"window": name, "count": int(mask.sum()), "position_m": ps,
                         "velocity_m_s": vs, "passed": passed})
        row = {"body_id": body["body_id"], "budget": budget, "windows": rows,
               "baseline_same_times": {"position_m": summary(old_p), "velocity_m_s": summary(old_v)},
               "raw_sha256": p1.digest(raw), "passed": all(w["passed"] for w in rows)}
        result["bodies"].append(row)
        result["passed"] &= row["passed"]
        print(json.dumps({"quality_body": body["body_id"], **rows[0], "all_windows_passed": row["passed"]}), flush=True)
    return result


def generate_production(reference, path, root, *, duration, interval):
    from tools.ephemeris import create_solar_system_from_spice as converter
    header = reference.header
    args = converter.parse_args([])
    args.duration_days = duration/86400
    args.sample_dt_hours = interval/3600
    args.rail_interpolation = "hermite-v1"
    args.frame, args.observer, args.abcorr = (header[k] for k in ("frame", "observer", "abcorr"))
    args.epoch = header["epoch"]
    args.tls = root/"kernels"/Path(header["source"]["tls"]).name
    args.bsp_paths = [root/"kernels"/Path(p).name for p in header["source"]["bsp_load_order"]]
    args.bsp_load_paths = args.bsp_paths
    args.body_config = ROOT/"resources/ephemeris/body_constants.json"
    args.progress = 20000
    definitions = {b.body_id: b for b in converter.load_body_defs(args.body_config, None)}
    bodies = [definitions[b["body_id"]] for b in header["bodies"]]
    for body, saved in zip(bodies, header["bodies"]):
        if body.mass_kg != saved["mass_kg"] or body.radius_km*100000 != saved["radius"]:
            raise ValueError("body constants differ from the frozen baseline")
    part = path.with_suffix(".part")
    if path.exists() or part.exists():
        raise ValueError("candidate output already exists")
    began = time.perf_counter()
    converter.write_rails(part, args, reference.spice, bodies, reference.et)
    os.replace(part, path)
    return (time.perf_counter()-began)*1000


def memory():
    result = {}
    for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
        if line.startswith(("Rss:", "Pss:", "Private_Dirty:", "Shared_Clean:", "Private_Clean:")):
            key, value, _ = line.split()
            result[key.rstrip(":")+"_kib"] = int(value)
    return result


def measure(config):
    import numpy as np
    from orbital_h3 import physical_hashes, setup
    setup({"installation": config["installation"], "mode": "default"})
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units
    from cde2.maneuvers.native import NativeContext
    from cde2.maneuvers.preview import PredictionCache, calculate
    from cde2.streams.rail_table import RailTable
    from cde2.streams.rails import gravity_sources, source_gravity_constant
    spec = config["performance"]
    before = memory()
    loads = []
    for _ in range(spec["loads_per_block"]):
        began = time.perf_counter()
        table = RailTable(Path(config["rail"]))
        loads.append((time.perf_counter()-began)*1000)
        table.close()
    table = RailTable(Path(config["rail"]))
    units = Units.from_metadata(table.header)
    center = next(i for i, b in enumerate(table.bodies) if b["body_id"] == "earth")
    state = list(config["initial_si"])
    state[0] += 7e6
    state[4] += math.sqrt(6.67430e-11*table.bodies[center]["mass_kg"]/7e6)
    sim = rebound.Simulation()
    sim.G = 0
    sim.integrator = "ias15"
    sim.rand_seed = spec["seed"]
    sim.add(**dict(zip(("x", "y", "z", "vx", "vy", "vz"), [v/units.meters_per_unit for v in state])))
    core = NativeContext(sim)
    began = time.perf_counter()
    core.configure_rail(table, source_gravity_constant(table), gravity_sources(table), 0.)
    attach_ms = (time.perf_counter()-began)*1000
    flight = FlightDynamics(sim, units, {"ship": 0}, native=core, external_state=core.external_state)
    flight.register("ship", 0, 850., 100.)
    snapshot = {**flight.snapshot(), "rail": {"path": str(table.path), "softening": 0,
                "descriptor": table.descriptor.to_dict()},
                "render_indices": {**{b["body_id"]: i for i, b in enumerate(table.bodies)}, "ship": table.body_count}}
    request = {"command": "maneuver.preview", "horizon_s": spec["horizon_s"], "samples": spec["samples"],
               "required_body_ids": ["ship", "earth"]}
    modes = {}
    fingerprint = None
    for mode in ("uncached", "rail_reuse", "trajectory_hit"):
        cache = None if mode == "uncached" else PredictionCache(reuse_trajectories=mode == "trajectory_hit")
        records = []
        try:
            for index in range(spec["repeats"]+1):
                began = time.perf_counter()
                value = calculate(snapshot, request, cache=cache, array_output=True)
                elapsed = (time.perf_counter()-began)*1000
                if not value["complete"] or value["prefix_cache_hit"]:
                    raise AssertionError("incomplete or prefix-shortened prediction")
                expected_hit = mode == "trajectory_hit" and index > 0
                if bool(value["trajectory_cache_hit"]) != expected_hit:
                    raise AssertionError("unexpected trajectory reuse")
                physical = physical_hashes(value)
                if fingerprint is not None and physical != fingerprint:
                    raise AssertionError("cache mode changed physical result")
                fingerprint = physical
                records.append({"kind": "first" if index == 0 else "warm", "calculate_ms": elapsed,
                                "timings_ms": value["timings_ms"], "trajectory_cache_hit": expected_hit})
            diagnostic = calculate(snapshot, {**request, "_diagnostics": True}, cache=cache, array_output=True)
            if physical_hashes(diagnostic) != fingerprint:
                raise AssertionError("diagnostic changed physical output")
            if mode != "trajectory_hit" and diagnostic["diagnostics"]["native"]["accepted_steps"] <= 0:
                raise AssertionError("missing actual integration")
            modes[mode] = {"records": records, "diagnostics": diagnostic.get("diagnostics"), "memory": memory()}
        finally:
            if cache is not None:
                cache.close()
    times = np.asarray(config["query_times_s"])
    times = times[np.random.default_rng(spec["seed"]).permutation(len(times))]
    expected = np.asarray([table.sample(float(t)) for t in times])
    native = np.asarray([list(core.rail_sample(float(t))) for t in times]).reshape(expected.shape)
    vector = np.stack([stored_states(table, times, i) for i in range(table.body_count)], axis=1)
    if not np.array_equal(expected, native) or not np.array_equal(expected, vector):
        raise AssertionError("Python/native/vector file evaluation differs")
    queries = []
    for _ in range(spec["repeats"]):
        began = time.perf_counter()
        for t in times:
            core.rail_sample(float(t))
        queries.append((time.perf_counter()-began)*1e6/len(times))
    jolt_times = [0., table.end, 120., 123.45, 119.99999, 120.00001, 1.25, 123.45]
    began = time.perf_counter()
    jolt = subprocess.run([str(Path(config["installation"])/"bin/JoltConsumer"), "--rail-query", str(table.path),
                           *map(str, jolt_times)], check=True, capture_output=True, text=True, timeout=60)
    jolt_ms = (time.perf_counter()-began)*1000
    jolt_states = np.asarray([json.loads(line) for line in jolt.stdout.splitlines()])
    expected_jolt = np.asarray([table.sample(t) for t in jolt_times])
    # Jolt's historical linear expression retains its original compiler flags.
    jolt_delta = float(np.max(np.abs(jolt_states-expected_jolt)))
    if table.hermite and jolt_delta != 0:
        raise AssertionError("Jolt Hermite differs")
    if sim.t != 0 or flight.crafts["ship"].fuel_mass_kg != 100 or flight.executions:
        raise AssertionError("preview mutated source")
    table.close()
    return {"load_ms": loads, "native_attach_ms": attach_ms, "modes": modes,
            "physical_sha256": fingerprint, "rail_query_batch_mean_us": queries,
            "jolt_process_load_and_8_queries_ms": jolt_ms, "jolt_max_delta_raw": jolt_delta,
            "python_native_vector_bitwise_equal": True, "query_count": len(times),
            "memory_before": before, "memory_after": memory(), "affinity": sorted(os.sched_getaffinity(0))}


def summarize(candidate_id, runs):
    rows = [r for r in runs if r["candidate"] == candidate_id]
    result = {"candidate": candidate_id, "load_ms": distribution([v for r in rows for v in r["load_ms"]]),
              "native_attach_ms": distribution([r["native_attach_ms"] for r in rows]),
              "query_batch_mean_us": distribution([v for r in rows for v in r["rail_query_batch_mean_us"]]),
              "jolt_process_load_and_8_queries_ms": distribution([r["jolt_process_load_and_8_queries_ms"] for r in rows]),
              "modes": {}}
    for mode in ("uncached", "rail_reuse", "trajectory_hit"):
        records = [v for r in rows for v in r["modes"][mode]["records"]]
        result["modes"][mode] = {kind+"_ms": distribution([v["calculate_ms"] for v in records if v["kind"] == kind])
                                 for kind in ("first", "warm")}
        result["modes"][mode]["warm_layers_ms"] = {
            key: distribution([v["timings_ms"][key] for v in records if v["kind"] == "warm"])
            for key in ("restoration", "integration", "sampling")}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", type=Path, required=True)
    parser.add_argument("--rail", type=Path, required=True)
    parser.add_argument("--ephemeris-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists() or not args.output_dir.resolve().is_relative_to(ROOT/"temp/reports"):
        parser.error("use a new managed temp/reports directory")
    directory = ROOT/"temp/ephemeris/tests"/args.output_dir.name
    if directory.exists():
        parser.error("candidate directory already exists")
    profile = json.loads(PROFILE.read_text())
    accuracy_path = PROFILE.with_name(profile["accuracy_profile"])
    if p1.digest(accuracy_path) != profile["accuracy_profile_sha256"]:
        raise ValueError("frozen P4 accuracy profile changed")
    accuracy_profile = json.loads(accuracy_path.read_text())
    installation = p1.verify_installation(args.installation)
    from orbital_h3 import setup
    setup({"installation": str(args.installation), "mode": "default"})
    import numpy as np
    import spiceypy as spice
    from cde2.streams.rail_table import RailTable
    from orbital_p4 import equivalent_knots
    from orbital_p4_spice import Reference, spacecraft, summary
    args.output_dir.mkdir(parents=True)
    directory.mkdir(parents=True)
    report_path = args.output_dir/"report.json"
    report = {"schema": "cde2.rail-accuracy-repair.v1", "status": "running", "profile": profile,
              "profile_sha256": p1.digest(PROFILE), "installation": installation, "runs": [],
              "scripts": {p.name: p1.digest(p) for p in (Path(__file__), ROOT/"tools/ephemeris/create_solar_system_from_spice.py",
                  PROFILE.with_name("orbital_p4_spice.py"), PROFILE.with_name("orbital_validation_ephemeris.py"))},
              "source_manifest_sha256": p1.digest(ROOT.parent/"source-manifest.json"),
              "machine": platform.platform(), "adopted": False, "accuracy_certified": False,
              "timing_contract": "Same installation, alternating candidate order, fresh process per block/candidate; no page-cache flush. Load includes SHA256/validation. Uncached restores rescan; rail_reuse reintegrates; trajectory_hit replays. Diagnostics excluded. Native/query/Jolt costs are separate, not additive. No browser or IPC claim."}
    baseline = candidate = tail = None
    try:
        baseline = RailTable(args.rail, verify_all=True)
        if (baseline.interpolation != "linear-v1" or baseline.sample_dt != 3600 or baseline.body_count != 28
                or baseline.end != profile["duration_s"] or baseline.header["epoch"] != accuracy_profile["spice"]["epoch"]):
            raise ValueError("baseline differs from the frozen current Rail")
        if ephemeris.validate_metadata(baseline.header, {}, legacy=True) != .01:
            raise ValueError("expected cm input")
        report["baseline"] = {"path": str(args.rail), **baseline.descriptor.to_dict()}
        spice.kclear()
        report["kernels"] = ephemeris.verify_kernels(baseline.header, args.ephemeris_root, spice, time.monotonic()+300)
        report["kernel_manifest_sha256"] = p1.digest(ephemeris.MANIFEST)
        report["spice_version"] = spice.tkvrsn("TOOLKIT")
        reference = Reference(spice, baseline.header)
        if abs(spice.str2et(baseline.header["epoch"])-reference.et) > 2*math.ulp(reference.et):
            raise ValueError("inconsistent UTC/TDB epoch")
        path = directory/"hermite-120.trk"
        write_json(report_path, report)
        report["generation_ms"] = generate_production(reference, path, args.ephemeris_root,
                                                    duration=profile["duration_s"], interval=120)
        candidate = RailTable(path, verify_all=True)
        report["candidate"] = {"path": str(path), "bytes": path.stat().st_size, **candidate.descriptor.to_dict()}
        report["quality"] = quality(candidate, reference, accuracy_profile, args.output_dir/"quality", baseline)
        write_json(report_path, report)
        # Short final interval uses the production generator and actual file.
        tail_path = directory/"short-final.trk"
        generate_production(reference, tail_path, args.ephemeris_root, duration=164.4, interval=120)
        tail = RailTable(tail_path)
        times = np.asarray([0., 120., 120+(tail.end-120)*.21132486540518713,
                            120+(tail.end-120)*.5, 120+(tail.end-120)*.7886751345948129, tail.end])
        tail_rows = []
        for i, body in enumerate(tail.bodies):
            error = stored_states(tail, times, i)/100-reference.body(body, times)
            p, v = summary(np.linalg.norm(error[:, :3], axis=1)), summary(np.linalg.norm(error[:, 3:], axis=1))
            budget = accuracy_profile["budgets"].get(body["body_id"], accuracy_profile["budgets"]["other_each"])
            passed = all(error[q] <= budget[f"{name}_{q}_{unit}"] for name, error, unit in
                         (("position", p, "m"), ("velocity", v, "m_s")) for q in ("max", "p95"))
            tail_rows.append({"body_id": body["body_id"], "position_m": p, "velocity_m_s": v, "passed": passed})
        report["short_final"] = {"times_s": times.tolist(), "bodies": tail_rows, "descriptor": tail.descriptor.to_dict()}
        report["spacecraft"] = spacecraft(reference, 120, directory, accuracy_profile, args.output_dir/"spacecraft")
        report["sampled_accuracy_passed"] = (report["quality"]["passed"] and all(r["passed"] for r in tail_rows)
                                                and all(r["passed"] for r in report["spacecraft"]))
        write_json(report_path, report)
        if not report["sampled_accuracy_passed"]:
            raise AssertionError("frozen accuracy budget failed")
        old = directory/"linear-3600.trk"
        shutil.copyfile(args.rail, old)
        equal = directory/"hermite-3600.trk"
        equivalent_knots(old, equal)
        report["cost_candidates"] = [{"id": name, "path": str(p), "bytes": p.stat().st_size, "sha256": p1.digest(p)}
                                     for name, p in (("linear-3600", old), ("hermite-3600", equal), ("hermite-120", path))]
        query_times, _ = ephemeris.held_out_times(candidate, {"max_probes": 4096})
        earth = next(b for b in baseline.bodies if b["body_id"] == "earth")
        for block in range(profile["performance"]["blocks"]):
            order = report["cost_candidates"] if block % 2 == 0 else list(reversed(report["cost_candidates"]))
            for item in order:
                config = {"installation": str(args.installation), "rail": item["path"],
                          "performance": profile["performance"], "query_times_s": query_times,
                          "initial_si": reference.body(earth, 0.).tolist()}
                stem = f"block-{block}-{item['id']}"
                write_json(args.output_dir/(stem+"-input.json"), config)
                with (args.output_dir/(stem+".json")).open("w") as out, (args.output_dir/(stem+".stderr")).open("w") as err:
                    result = subprocess.run([sys.executable, __file__, "--measure"], input=json.dumps(config),
                        text=True, stdout=out, stderr=err, timeout=profile["performance"]["timeout_s"])
                if result.returncode:
                    raise RuntimeError(stem+" failed; see retained stderr")
                report["runs"].append({"block": block, "candidate": item["id"],
                                       **json.loads((args.output_dir/(stem+".json")).read_text())})
                write_json(report_path, report)
                print(json.dumps({"cost_completed": stem}), flush=True)
        report["summaries"] = [summarize(item["id"], report["runs"]) for item in report["cost_candidates"]]
        if p1.digest(args.rail) != report["baseline"]["sha256"]:
            raise AssertionError("adopted baseline changed")
        report["status"] = "completed"
        report["interpretation"] = "Passed sampled P4 budgets for these bodies, epoch, windows and three one-hour spacecraft cases; not a continuous-domain or general accuracy certificate. Historical P4/H3 performance gates are unchanged."
    except BaseException as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        for table in (baseline, candidate, tail):
            if table is not None:
                table.close()
        spice.kclear()
        write_json(report_path, report)


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure"]:
        print(json.dumps(measure(json.load(sys.stdin)), allow_nan=False))
    else:
        main()
