"""Frozen P0 numerical/prediction baseline; execute only through managed WSL.

Cold setup, uninstrumented latency and an opt-in attribution pass are separate.
Reports/fixtures live under managed temp/reports. No runtime or adopted Rail is
modified. This diagnostic does not measure browser geometry or socket waiting.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import platform
import resource
import statistics
import tempfile
import time

import rebound

from maneuver_preview import distribution, scene
from cde2.maneuvers.model import G0, parse_plan
from cde2.maneuvers.preview import calculate, restore, snapshot_identity

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(__file__).with_suffix(".json")
MU = 6.6743e-11 * 5.972168e24


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""):
            value.update(block)
    return value.hexdigest()


def elapsed_ms(function):
    start = time.perf_counter()
    result = function()
    return result, (time.perf_counter()-start)*1000


def error_summary(values):
    return {"max": max(values), "p95": sorted(values)[math.ceil(.95*len(values))-1]}


def kepler(t, eccentricity=0.0):
    """Independent elliptic two-body solution, Earth fixed, periapsis at t=0."""
    a = 7e6/(1-eccentricity)
    n = math.sqrt(MU/a**3)
    mean = n*t
    anomaly = mean
    for _ in range(32):
        delta = (anomaly-eccentricity*math.sin(anomaly)-mean)/(1-eccentricity*math.cos(anomaly))
        anomaly -= delta
        if abs(delta) < 2e-16:
            break
    c, s = math.cos(anomaly), math.sin(anomaly)
    q = math.sqrt(1-eccentricity**2)
    rate = n/(1-eccentricity*c)
    return (a*(c-eccentricity), a*q*s, 0), (-a*s*rate, a*q*c*rate, 0)


def make_plan(kind):
    direction = {"mode": "frame", "frame": "RTN", "reference_body_id": "earth", "vector": [0, 1, 0]}
    segment = {"id": "node", "kind": "impulse", "start_s": 60, "duration_s": 0,
               "isp_s": 300, "delta_v_m_s": 5, "direction": direction}
    if kind in {"burn", "curve", "depletion", "revision"}:
        segment.update(kind="burn", duration_s=120)
        thrust = 100*300*G0/120 if kind == "depletion" else 10
        segment["thrust_curve"] = [{"t_s": 0, "thrust_n": thrust}, {"t_s": 120, "thrust_n": thrust}]
        if kind == "curve":
            segment["thrust_curve"] = [{"t_s": t, "thrust_n": v} for t, v in ((0, 0), (30, 10), (90, 5), (120, 0))]
            segment["direction"] = {"mode": "curve", "frame": "RTN", "reference_body_id": "earth",
                "keys": [{"t_s": 0, "vector": [0, 1, 0]}, {"t_s": 120, "vector": [1, 0, 0]}]}
    return {"schema": "cde2.maneuver-plan.v1", "id": "p0", "name": "P0",
            "revision": 1, "body_id": "ship", "segments": [segment]}


def fixture(folder, spec, rail_path=None):
    initial, snapshot_fn, table = scene(folder, spec.get("sources", 0))
    if table is not None:
        # The older scene helper first admits a force-free craft and selects
        # 'individual'. Production RailDrivenReboundRuntime configures gravity
        # before admission and retains REBOUND's PRS23 default. Match that path.
        initial.sim.ri_ias15.adaptive_mode = rebound.Simulation().ri_ias15.adaptive_mode
    index = initial.crafts["ship"].index
    initial.sim.particles[index].vy = math.sqrt(MU*(1+spec.get("eccentricity", 0))/7e6)
    for i in range(1, spec.get("crafts", 1)):
        radius = 7e6+i*1000
        initial.sim.add(m=0, x=radius, vy=math.sqrt(MU/radius))
        initial.register(f"ship_{i}", initial.sim.N-1)
    snapshot = snapshot_fn()
    # Rendering selection is explicit: every dynamic craft plus every source.
    snapshot.setdefault("render_indices", dict(initial.body_indices))
    snapshot["render_indices"].update(initial.body_indices)
    epoch = spec.get("epoch_s", 0)
    if epoch:
        # Constant-source synthetic Rail remains the same relative problem.
        initial.sim.t = epoch
        snapshot = {**snapshot, **initial.snapshot()}
    if rail_path:
        if table:
            table.close()
        from cde2.streams.rails import RailTable
        table = RailTable(Path(rail_path))
        earth = next((i for i, b in enumerate(table.bodies) if b["body_id"].lower() == "earth"), None)
        if earth is None:
            raise ValueError("adopted Rail has no Earth body; choose a separately frozen workload")
        if table.header["duration_seconds"] < epoch+spec["horizon_s"]:
            raise ValueError("adopted Rail does not cover the frozen interval")
        from cde2.maneuvers.model import Units
        units = Units.from_metadata(table.header)
        state = table.sample(epoch)[earth]
        p = initial.sim.particles[index]
        p.x, p.y, p.z = (state[j]+(7e6/units.meters_per_unit if j == 0 else 0) for j in range(3))
        p.vx, p.vy, p.vz = (state[3+j]+(math.sqrt(MU/7e6)/units.meters_per_unit if j == 1 else 0) for j in range(3))
        snapshot = {**snapshot, **initial.snapshot(), "units": units,
                    "rail": {"path": str(rail_path), "softening": 0},
                    "render_indices": {str(b["body_id"]): i for i, b in enumerate(table.bodies)}}
        snapshot["render_indices"]["ship"] = table.body_count
    if snapshot.get("rail") and not rail_path and epoch:
        # Two identical frames: explicit fixture coverage includes translated epoch.
        import struct
        path = Path(snapshot["rail"]["path"])
        raw = path.read_bytes()
        size = struct.unpack("<I", raw[8:12])[0]
        header = json.loads(raw[12:12+size])
        header["sample_dt_seconds"] = header["duration_seconds"] = epoch+20000
        encoded = json.dumps(header).encode()
        path = folder/"epoch.trk"
        path.write_bytes(b"CDE2TRK1"+struct.pack("<I", len(encoded))+encoded+raw[12+size:])
        snapshot["rail"] = {**snapshot["rail"], "path": str(path)}
    kind = spec.get("plan")
    if kind:
        runtime, reader = restore(snapshot)
        try:
            raw = make_plan(kind)
            runtime.schedule(parse_plan(raw), epoch)
            if kind == "revision":
                replacement = copy.deepcopy(raw)
                replacement["revision"] = 2
                replacement["segments"][0].update(start_s=0, duration_s=60)
                replacement["segments"][0]["thrust_curve"] = [{"t_s": 0, "thrust_n": 5}, {"t_s": 60, "thrust_n": 5}]
                runtime.schedule(parse_plan(replacement), epoch+120, replace=True)
            snapshot = {**snapshot, **runtime.snapshot()}
        finally:
            if reader:
                reader.close()
    if table:
        table.close()
    return initial, snapshot


def run_prediction(snapshot, spec, diagnostics):
    progress = []
    progress_encode_ms = 0.0
    progress_bytes = 0
    first_ms = None
    start = time.perf_counter()

    def receive(value):
        nonlocal progress_encode_ms, progress_bytes, first_ms
        if first_ms is None:
            first_ms = (time.perf_counter()-start)*1000
        # Deliberately no IPC claim: this measures protocol-5 payload encoding.
        encoded, cost = elapsed_ms(lambda: pickle.dumps(value, protocol=5))
        progress_encode_ms += cost
        progress_bytes += len(encoded)
        progress.append(value["diagnostics"]["packet_copy_ms"] if diagnostics else 0)

    request = {"command": "maneuver.preview", "purpose": "confirm", "horizon_s": spec["horizon_s"],
               "samples": spec["samples"], "required_body_ids": ["ship", "earth"],
               "_diagnostics": diagnostics, "_progress_enabled": diagnostics}
    result = calculate(snapshot, request, on_progress=receive if diagnostics else None)
    complete = (time.perf_counter()-start)*1000
    encoded, encode_ms = elapsed_ms(lambda: pickle.dumps(result, protocol=5))
    actual = len(result["times_s"])
    if not result["complete"] or actual != spec["samples"]:
        raise AssertionError(f"partial/mislabelled workload: requested {spec['samples']}, actual {actual}")
    native = result.get("diagnostics", {}).get("native")
    record = {"complete_ms": complete, "first_result_ms": first_ms or complete,
              "simulation_s_per_wall_s": spec["horizon_s"]/(complete/1000),
              "output_times": actual, "output_points": sum(map(len, result["tracks_m"].values())),
              "timings_ms": result["timings_ms"], "native": native, "final_pickle_bytes": len(encoded),
              "final_pickle_ms": encode_ms, "progress_pickle_bytes": progress_bytes,
              "progress_pickle_ms": progress_encode_ms, "progress_packets": len(progress),
              "progress_packet_copy_ms": sum(progress)}
    if diagnostics:
        record["final_packet_copy_ms"] = result["diagnostics"]["packet_copy_ms"]
    return result, record


def case(connection, spec, repeats, rail_path):
    try:
        with tempfile.TemporaryDirectory(prefix="orbital-p0-") as folder:
            initial, snapshot = fixture(Path(folder), spec, rail_path)
            # Snapshot export, digest and IPC input encoding remain separate.
            exporter, export_table = restore(snapshot)
            _, export_ms = elapsed_ms(exporter.snapshot)
            identity, identity_ms = elapsed_ms(lambda: snapshot_identity(snapshot))
            serialized, input_ms = elapsed_ms(lambda: pickle.dumps(snapshot, protocol=5))
            cold_result, cold = run_prediction(snapshot, spec, False)
            connection.send({"phase": "cold", "record": cold})
            runs = []
            for i in range(repeats):
                runs.append(run_prediction(snapshot, spec, False)[1])
                connection.send({"phase": "warm", "index": i, "record": runs[-1]})
            measured, attribution = run_prediction(snapshot, spec, True)
            for key in ("times_s", "tracks_m", "velocities_m_s", "nodes", "final_states", "crafts"):
                if measured[key] != cold_result[key]:
                    raise AssertionError(f"instrumentation changed {key}")
            rail = snapshot.get("rail")
            errors = None
            if not spec.get("plan") and spec.get("sources", 0) <= 1 and not rail_path:
                positions, velocities = [], []
                for t, p, v in zip(measured["times_s"], measured["tracks_m"]["ship"], measured["velocities_m_s"]["ship"]):
                    expected_p, expected_v = kepler(t-spec.get("epoch_s", 0), spec.get("eccentricity", 0))
                    positions.append(math.dist(p, expected_p))
                    velocities.append(math.dist(v, expected_v))
                errors = {"reference": "analytic Kepler, fixed Earth, massless craft",
                          "position_m": error_summary(positions), "velocity_m_s": error_summary(velocities)}
            accuracy = accuracy_check(errors, json.loads(PROFILE.read_text())["error_budgets"]["orbit_integration"])
            phase_runs = []
            for _ in range(repeats):
                _, export_cost = elapsed_ms(exporter.snapshot)
                _, identity_cost = elapsed_ms(lambda: snapshot_identity(snapshot))
                _, encoding_cost = elapsed_ms(lambda: pickle.dumps(snapshot, protocol=5))
                phase_runs.append((export_cost, identity_cost, encoding_cost))
            rail_metadata = None
            if export_table:
                rail_metadata = {"sha256": digest(rail["path"]), "interpolation": "CDE2TRK1/linear-v1",
                                 "body_count": export_table.body_count, "header": export_table.header}
                export_table.close()
            warm = distribution([r["complete_ms"] for r in runs])
            result = {"status": "ok", "spec": spec, "cold": cold, "warm": warm,
                      "frozen_p95_ceiling_ms": max(1.25*warm["p95_ms"], warm["p95_ms"]+5),
                      "snapshot_phase_ms": {name: distribution([r[i] for r in phase_runs]) for i, name in
                                            enumerate(("export", "identity", "pickle"))},
                      "runs": runs, "attribution": attribution, "instrumentation_bitwise_equal": True,
                      "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, "exception_rate": 0,
                      "snapshot": {"sha256": identity, "simulation_sha256": hashlib.sha256(snapshot["simulation"]).hexdigest(),
                          "export_ms": export_ms, "identity_ms": identity_ms, "input_pickle_ms": input_ms,
                          "input_pickle_bytes": len(serialized), "simulation_bytes": len(snapshot["simulation"]),
                          "physical_masses_kg": [[c.body_id, c.dry_mass_kg, c.fuel_mass_kg] for c in snapshot["crafts"].values()],
                          "units": vars(snapshot["units"]), "integrator": str(initial.sim.integrator),
                          "epsilon": initial.sim.ri_ias15.epsilon, "adaptive_mode": initial.sim.ri_ias15.adaptive_mode,
                          "initial_dt_s": initial.sim.dt},
                      "rail": rail_metadata,
                      "errors": errors, "accuracy": accuracy,
                      "budget_passed": {"passed": True, "failed": False}.get(accuracy["status"]),
                      "budget_error": accuracy.get("error")}
            connection.send(result)
    except Exception as exc:
        connection.send({"status": "failed", "spec": spec, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        connection.close()


def check_state_budget(errors, budget):
    for label, unit in (("position", "m"), ("velocity", "m_s")):
        for quantile in ("max", "p95"):
            actual = errors[f"{label}_{unit}"][quantile]
            limit = budget[f"{label}_{quantile}_{unit}"]
            if not math.isfinite(actual) or actual < 0 or not math.isfinite(limit) or limit < 0:
                raise AssertionError(f"{label} {quantile} error/budget must be finite and nonnegative")
            if actual > limit:
                raise AssertionError(f"{label} {quantile} error {actual} exceeds frozen budget")


def accuracy_check(errors, budget):
    """Absence of an independent reference is never accuracy acceptance."""
    if errors is None:
        return {"status": "not_evaluated", "oracle": None,
                "reason": "This frozen workload has no independent accuracy reference."}
    try:
        check_state_budget(errors, budget)
    except (AssertionError, KeyError, TypeError, ValueError) as exc:
        return {"status": "failed", "oracle": errors.get("reference"), "error": str(exc)}
    return {"status": "passed", "oracle": errors.get("reference"), "budget": budget}


def sampling_errors():
    # Four distinct budgets: integration is checked per case above; exact
    # reference queries and display chords use independent Kepler states here.
    with tempfile.TemporaryDirectory(prefix="p0-reference-") as folder:
        _, snapshot = fixture(Path(folder), {"sources": 0})
        times = [3600*(i+.5)/64 for i in range(64)]
        errors_p, errors_v = [], []
        for t in times:
            value = calculate(snapshot, {"command": "maneuver.reference", "horizon_s": t, "samples": 2,
                                        "required_body_ids": ["ship", "earth"]})
            p, v = kepler(t)
            errors_p.append(math.dist(p, value["tracks_m"]["ship"][-1]))
            errors_v.append(math.dist(v, value["velocities_m_s"]["ship"][-1]))
        references = {"position_m": error_summary(errors_p), "velocity_m_s": error_summary(errors_v)}
    display = {}
    for count in (64, 256, 1024, 8192):
        dt = 3600/(count-1)
        errors = []
        for i in range(count-1):
            left, _ = kepler(i*dt)
            right, _ = kepler((i+1)*dt)
            exact, _ = kepler((i+.5)*dt)
            errors.append(math.dist([(a+b)/2 for a, b in zip(left, right)], exact))
        display[str(count)] = error_summary(errors)
    # Analytic circular lunar fixture; middle timestamps were not used as knots.
    omega, radius, dt = 2*math.pi/(27.321661*86400), 384400000., 60.
    def lunar(t):
        return (radius*math.cos(omega*t), radius*math.sin(omega*t), 0,
                -radius*omega*math.sin(omega*t), radius*omega*math.cos(omega*t), 0)
    import struct
    from cde2.streams.rails import RailTable
    with tempfile.TemporaryDirectory(prefix="p0-rail-error-") as folder:
        header = {"frame_count": 61, "body_count": 1, "sample_dt_seconds": dt,
                  "bodies": [{"body_id": "moon"}]}
        encoded = json.dumps(header).encode()
        path = Path(folder)/"lunar.trk"
        states = [v for i in range(61) for v in lunar(i*dt)]
        path.write_bytes(b"CDE2TRK1"+struct.pack("<I", len(encoded))+encoded+struct.pack(f"<{len(states)}d", *states))
        table = RailTable(path)
        try:
            pe, ve = [], []
            for t in [*(i*dt+fraction for i in range(60) for fraction in (1e-6, 15., 30., 45., dt-1e-6)), 3600., 0., 31.]:
                actual, expected = table.sample(t)[0], lunar(t)
                pe.append(math.dist(actual[:3], expected[:3]))
                ve.append(math.dist(actual[3:], expected[3:]))
            rail = {"position_m": error_summary(pe), "velocity_m_s": error_summary(ve),
                    "reference": "analytic circular Moon fixture; not CSPICE or an adopted Rail accuracy claim"}
        finally:
            table.close()
    budgets = json.loads(PROFILE.read_text())["error_budgets"]
    check_state_budget(references, budgets["physical_reference"])
    check_state_budget(rail, budgets["rail_interpolation"])
    for count, row in display.items():
        for quantile in ("max", "p95"):
            if row[quantile] > budgets["display_curve"][f"position_{quantile}_m"][count]:
                raise AssertionError("display chord exceeds frozen budget")
    return {"physical_reference": references, "display_chord_position_m": display, "rail_interpolation": rail,
            "frozen_budgets_passed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flight-core", type=Path, required=True)
    parser.add_argument("--build-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rail", type=Path, help="Read-only adopted Rail; adds its own identified workload")
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--case", action="append", help="Select named cases; report is explicitly a subset")
    args = parser.parse_args()
    profile = json.loads(PROFILE.read_text())
    if args.repeats < 20:
        parser.error("P0 requires at least 20 warm repetitions")
    if not args.output.resolve().is_relative_to((ROOT/"temp/reports").resolve()):
        parser.error("reports must stay under the managed workspace temp/reports")
    if args.output.exists():
        parser.error("use a new report path; historical evidence must not be overwritten")
    os.environ["CDE2_FLIGHT_BACKEND"] = "native"
    os.environ["CDE2_FLIGHT_CORE"] = str(args.flight_core.resolve(strict=True))
    manifest = json.loads(args.build_manifest.read_text())
    # The library must come from the exact selected manifest's artifact directory.
    expected = args.build_manifest.parent/"flight/libcde2_flight_core.so"
    if args.flight_core.resolve() != expected.resolve() or manifest.get("config") != "Release":
        parser.error("select the Release flight artifact adjacent to the build manifest")
    if digest(args.flight_core) != manifest["artifacts"]["flight"]["sha256"]:
        parser.error("flight artifact hash does not match the selected build")
    source_manifest_path = ROOT.parent/"source-manifest.json"
    source_manifest = json.loads(source_manifest_path.read_text())
    source_manifest.pop("files", None)
    context = mp.get_context("spawn")
    specs = list(profile["cases"])
    if args.rail:
        specs.append({**profile["adopted_rail_case"], "rail_path": str(args.rail.resolve(strict=True))})
    if args.case:
        unknown = set(args.case)-{s["id"] for s in specs}
        if unknown:
            parser.error(f"unknown cases: {sorted(unknown)}")
        specs = [s for s in specs if s["id"] in args.case]
    report = {"schema": "cde2.orbital-p0.v2", "profile_sha256": digest(PROFILE), "profile": profile,
              "accuracy_semantics": "budget_passed is null when not evaluated; execution success is not accuracy certification",
              "build": manifest, "library_sha256": digest(args.flight_core),
              "rebound_library_sha256": digest(rebound.clibrebound._name),
              "source_manifest": source_manifest,
              "source_manifest_sha256": digest(source_manifest_path),
              "benchmark_code_sha256": {p.name: digest(p) for p in
                                        (Path(__file__), Path(__file__).with_name("maneuver_preview.py"))},
              "machine": {"platform": platform.platform(), "python": platform.python_version(),
                          "cpu": Path("/proc/cpuinfo").read_text().split("model name", 1)[-1].splitlines()[0].strip(),
                          "cpu_count": os.cpu_count(), "affinity": sorted(os.sched_getaffinity(0)),
                          "threads": {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}},
              "subset": bool(args.case), "adopted_rail_measured": bool(args.rail), "cases": [],
              "scope": "Isolated prediction, exact-output-stop baseline. No worker IPC/socket/browser time claims."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for spec in specs:
        receive, send = context.Pipe(duplex=False)
        process = context.Process(target=case, args=(send, spec, args.repeats, spec.get("rail_path")))
        process.start()
        send.close()
        start = time.perf_counter()
        partial = []
        try:
            deadline = start+profile["case_deadline_s"]
            while True:
                remaining = deadline-time.perf_counter()
                if remaining <= 0 or not receive.poll(remaining):
                    row = {"status": "timeout", "spec": spec, "lower_bound_s": profile["case_deadline_s"],
                           "partial_measurements": partial,
                           "distribution_valid": False}
                    break
                message = receive.recv()
                if "phase" not in message:
                    row = message
                    break
                partial.append(message)
        except EOFError:
            row = {"status": "failed", "spec": spec, "error": "worker exited without result"}
        finally:
            process.join(timeout=.2)
            if process.is_alive():
                process.terminate()
                process.join(timeout=3)
            receive.close()
        row["process_total_ms"] = (time.perf_counter()-start)*1000
        report["cases"].append(row)
        args.output.write_text(json.dumps(report, indent=2)+"\n")
        print(json.dumps({k: v for k, v in row.items() if k in ("spec", "status", "warm", "error", "lower_bound_s", "budget_passed", "budget_error")}), flush=True)
    report["sampling_errors"] = sampling_errors()
    report["accuracy_summary"] = {
        "all_cases_certified": all(row.get("budget_passed") is True for row in report["cases"]),
        "passed": sum(row.get("budget_passed") is True for row in report["cases"]),
        "failed": sum(row.get("budget_passed") is False for row in report["cases"]),
        "not_evaluated": sum(row.get("budget_passed") is None for row in report["cases"])}
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    if any(row["status"] != "ok" or row.get("budget_passed", False) is False for row in report["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
