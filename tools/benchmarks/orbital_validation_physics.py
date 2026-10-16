"""Bounded native trajectory validation; run through the managed WSL runner.

Numerical horizons, wall-clock deadlines and output samples are independent.
Each completed native window is journalled before more work is attempted.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import struct
import time

from orbital_validation_oracles import (
    ReferenceUnavailable, TaylorRailReference, accuracy_verdict, ballistic_state,
    conservation_errors, kepler_state, precision_context, propulsion_state, state_errors,
)

GRAVITY = 6.6743e-11
EARTH_MASS = 5.972168e24
MU = GRAVITY*EARTH_MASS
KINDS = {"kepler", "ballistic", "thrust", "impulse", "moving_rail", "capacity", "equivalence"}


def validate_spec(spec):
    value = dict(spec)
    if value.get("kind") not in KINDS:
        raise ValueError("Unknown orbital validation kind")
    for key, default, minimum in (("crafts", 1, 1), ("sources", 1, 0), ("samples", 64, 2)):
        item = value.setdefault(key, default)
        if type(item) is not int or item < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
    e = float(value.setdefault("eccentricity", 0.))
    if not math.isfinite(e) or e < 0 or e == 1:
        raise ValueError("eccentricity must be >= 0 and not exactly parabolic")
    if "periods" in value:
        if e >= 1 or not math.isfinite(float(value["periods"])) or value["periods"] <= 0:
            raise ValueError("periods needs a positive elliptic orbit count")
        value["horizon_s"] = float(value["periods"])*2*math.pi*math.sqrt((7e6/(1-e))**3/MU)
    for key, default in (("horizon_s", 3600.), ("window_s", 3600.), ("rail_dt_s", 600.)):
        item = float(value.setdefault(key, default))
        if not math.isfinite(item) or item <= 0:
            raise ValueError(key+" must be finite and positive")
        value[key] = item
    if value["kind"] in {"kepler", "equivalence"} and value["sources"] != 1:
        raise ValueError("Kepler/equivalence requires exactly one gravitating source")
    if value["kind"] in {"ballistic", "thrust", "impulse"} and value["sources"] != 0:
        raise ValueError("Analytic propulsion/ballistic cases require sources=0")
    if value["kind"] in {"moving_rail", "capacity"} and value["sources"] < 1:
        raise ValueError("Moving Rail requires at least one source")
    if value.get("near_encounter"):
        if value["kind"] not in {"moving_rail", "capacity"} or value["sources"] < 2:
            raise ValueError("near_encounter requires a moving Rail with at least two sources")
        for key, default in (("encounter_distance_m", 2e6), ("encounter_speed_m_s", 2000.)):
            number = float(value.setdefault(key, default))
            if not math.isfinite(number) or number <= 0:
                raise ValueError(key+" must be finite and positive")
    value.setdefault("seed", 17)
    value.setdefault("id", value["kind"])
    value.setdefault("reference_crafts", min(value["crafts"], 4))
    if type(value["reference_crafts"]) is not int or not 1 <= value["reference_crafts"] <= value["crafts"]:
        raise ValueError("reference_crafts must select between one and all crafts")
    # Validate budget spelling before expensive numerical work.
    accuracy_verdict({}, value.get("accuracy_budget"), oracle="configuration")
    return value


def query_grid(spec):
    """Requested display grid plus independent irrationally-offset probes."""
    horizon, count = spec["horizon_s"], spec["samples"]
    display = [horizon*i/(count-1) for i in range(count)]
    probes = [horizon*(i+math.sqrt(2)-1)/(min(count-1, 64)+1)
              for i in range(min(count-1, 64))]
    times = set(display+probes)
    window_count = math.floor(horizon/spec["window_s"])
    window_indices = {max(1, window_count*i//32) for i in range(1, 33)} if window_count else set()
    # Bound the added probe count even over ten thousand orbits. These are
    # nominal window coordinates; actual event-bounded coverage is journalled.
    boundaries = [i*spec["window_s"] for i in sorted(window_indices) if 0 < i*spec["window_s"] < horizon]
    if spec["kind"] in {"thrust", "impulse"}:
        boundaries += event_configuration(spec)["boundaries"]
    elif spec["kind"] in {"moving_rail", "capacity"}:
        dt = spec["rail_dt_s"]
        total = math.floor(horizon/dt)
        # Knot probes are stratified for year-long scenes, not silently omitted.
        boundaries += [dt*i for i in sorted({1, total//2, total}) if 0 < dt*i < horizon]
    if spec.get("near_encounter"):
        centre = horizon*.5
        crossing = spec["encounter_distance_m"]/spec["encounter_speed_m_s"]
        boundaries.append(centre)
        boundaries.extend(centre+sign*crossing/(2**i) for i in range(9) for sign in (-1, 1))
    for boundary in boundaries:
        times.update(t for t in (math.nextafter(boundary, -math.inf), boundary,
                                  math.nextafter(boundary, math.inf)) if 0 <= t <= horizon)
    return sorted(times)


def event_configuration(spec):
    horizon = spec["horizon_s"]
    start = float(spec.get("burn_start_s", horizon*.2))
    duration = float(spec.get("burn_duration_s", min(120., horizon*.5)))
    thrust = float(spec.get("thrust_n", 100.))
    dry, fuel = float(spec.get("dry_kg", 850.)), float(spec.get("fuel_kg", 100.))
    isp = float(spec.get("isp_s", 300.))
    if not all(math.isfinite(v) for v in (start, duration, thrust, dry, fuel, isp)) or min(duration, thrust, dry, isp) <= 0 or fuel < 0 or start < 0:
        raise ValueError("Invalid analytic propulsion configuration")
    impulses = spec.get("impulses", [(horizon*.25, 5., [1., 0., 0.]),
                                      (horizon*.6, 3., [0., 1., 0.])])
    if spec["kind"] == "impulse":
        boundaries = [float(row[0]) for row in impulses]
        if boundaries != sorted(boundaries) or any(t < 0 or t > horizon for t in boundaries):
            raise ValueError("Impulse times must be ordered within the horizon")
    else:
        depletion = fuel*isp*9.80665/thrust
        boundaries = [start, start+min(duration, depletion), start+duration]
    return dict(start_s=start, duration_s=duration, thrust_n=thrust, dry_kg=dry,
                fuel_kg=fuel, isp_s=isp, impulses=impulses, boundaries=boundaries)


def transform_state(state, time_s, transform, *, inverse=False):
    """An explicitly reversible inertial-frame mapping, in SI coordinates."""
    p, v = list(state[:3]), list(state[3:])
    rotate = transform in {"rotation", "combined"}
    shift = (1e9, -2e9, 3e9) if transform in {"translation", "combined"} else (0., 0., 0.)
    boost = (20000., -13000., 7000.) if transform in {"boost", "combined"} else (0., 0., 0.)
    if inverse:
        p = [x-o-u*time_s for x, o, u in zip(p, shift, boost)]
        v = [x-u for x, u in zip(v, boost)]
        if rotate:
            p, v = [p[2], p[0], p[1]], [v[2], v[0], v[1]]
    else:
        if rotate:
            p, v = [p[1], p[2], p[0]], [v[1], v[2], v[0]]
        p = [x+o+u*time_s for x, o, u in zip(p, shift, boost)]
        v = [x+u for x, u in zip(v, boost)]
    return tuple(p+v)


def craft_initial(index, spec):
    # Distinct planes, radii, eccentricities and phases; not cloned circular tracks.
    angle = index*2.399963229728653+int(spec["seed"])*.013 if index else 0.
    inclination = (index % 13)*.031
    radius = 7e6*(1+.003*index)
    eccentricity = spec["eccentricity"] if spec["kind"] in {"kepler", "equivalence"} else (index % 7)*.015
    speed = math.sqrt(MU*(1+eccentricity)/radius)
    p = (radius*math.cos(angle), radius*math.sin(angle)*math.cos(inclination),
         radius*math.sin(angle)*math.sin(inclination))
    v = (-speed*math.sin(angle), speed*math.cos(angle)*math.cos(inclination),
         speed*math.cos(angle)*math.sin(inclination))
    if spec["kind"] in {"ballistic", "thrust", "impulse"}:
        return (100.+index, 200., 300., 2., 3.+index*.001, -1.)
    return (*p, *v)


def rail_fixture(spec, path, deadline):
    """Generate moving source knots and an independent raw-knot provider."""
    count, dt, horizon = spec["sources"], spec["rail_dt_s"], spec["horizon_s"]
    masses = [EARTH_MASS]+[7.342e22/(i*i) for i in range(1, count)]
    frames_count = max(2, math.ceil(horizon/dt)+1)
    annual = 2*math.pi/(365.25*86400)

    @lru_cache(maxsize=8)
    def frames(index):
        t = index*dt
        phase = annual*t
        central = (3e8*(math.cos(phase)-1), 3e8*math.sin(phase), 0.,
                   -3e8*annual*math.sin(phase), 3e8*annual*math.cos(phase), 0.)
        rows = [central]
        for source in range(1, count):
            radius = 3.844e8*(1+.11*(source-1))
            omega = 2*math.pi/(27.321661*86400*(1+.1*source))
            theta = omega*t+source*.7
            p = [radius*math.cos(theta), radius*math.sin(theta), radius*.15*math.sin(theta*.8)]
            v = [-radius*omega*math.sin(theta), radius*omega*math.cos(theta), radius*.12*omega*math.cos(theta*.8)]
            if spec.get("near_encounter") and source == 1:
                p = [7e6+float(spec.get("encounter_distance_m", 2e6)),
                     (t-horizon*.5)*float(spec.get("encounter_speed_m_s", 2000.)), 0.]
                v = [0., float(spec.get("encounter_speed_m_s", 2000.)), 0.]
            rows.append(tuple(a+b for a, b in zip(central, p+v)))
        return tuple(rows)

    header = {"frame_count": frames_count, "body_count": count,
              "sample_dt_seconds": dt, "duration_seconds": (frames_count-1)*dt,
              "interpolation": "linear-v1", "frame": "simulation_inertial",
              "bodies": [{"body_id": "earth" if i == 0 else f"source_{i}", "mass_kg": mass}
                         for i, mass in enumerate(masses)],
              "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"}}
    encoded = json.dumps(header, sort_keys=True).encode()
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        block = b"CDE2TRK1"+struct.pack("<I", len(encoded))+encoded
        stream.write(block)
        digest.update(block)
        for index in range(frames_count):
            if time.monotonic() >= deadline:
                raise TimeoutError("Rail fixture generation deadline reached")
            block = struct.pack(f"<{6*count}d", *(x for row in frames(index) for x in row))
            stream.write(block)
            digest.update(block)
    return frames, masses, {"frame_count": frames_count, "body_count": count, "sha256": digest.hexdigest(),
                            "interpolation": "linear-v1", "sample_dt_s": dt,
                            "coverage_end_s": (frames_count-1)*dt}


def make_runtime(spec, folder, deadline, transform="none"):
    import rebound
    from cde2.maneuvers.dynamics import FlightDynamics
    from cde2.maneuvers.model import Units, parse_plan
    from cde2.maneuvers.native import NativeContext
    from cde2.streams.rail_table import RailTable
    sim = rebound.Simulation()
    sim.integrator = "ias15"
    sim.rand_seed = int(spec["seed"])
    sim.ri_ias15.epsilon = float(spec.get("epsilon", 1e-9))
    units = 1000. if transform in {"units", "combined"} else 1.
    epoch = 1e8 if transform in {"epoch", "combined"} else 0.
    sim.t = epoch
    sim.G = GRAVITY/units**3 if spec["kind"] in {"kepler", "equivalence"} else 0.
    frames = masses = metadata = table = None
    offset = (0.,)*6
    if spec["kind"] in {"moving_rail", "capacity"}:
        frames, masses, metadata = rail_fixture(spec, folder/"moving.trk", deadline)
        table = RailTable(folder/"moving.trk")
        offset = frames(0)[0]
    if spec["kind"] in {"kepler", "equivalence"}:
        central = transform_state((0.,)*6, 0, transform)
        sim.add(m=EARTH_MASS, **dict(zip(("x", "y", "z", "vx", "vy", "vz"), (x/units for x in central))))
    mapping, initial = {}, {}
    for index in range(spec["crafts"]):
        body = f"ship_{index}"
        state = tuple(a+b for a, b in zip(craft_initial(index, spec), offset))
        initial[body] = state
        transformed = transform_state(state, 0., transform)
        mapping[body] = sim.N
        sim.add(m=0., **dict(zip(("x", "y", "z", "vx", "vy", "vz"), (x/units for x in transformed))))
    native = NativeContext(sim)
    if table is not None:
        native.configure_rail(table, GRAVITY, list(enumerate(masses)), 0.)
    flight = FlightDynamics(sim, Units(units), mapping, native=native,
                            external_state=native.external_state if table else None)
    event = event_configuration(spec) if spec["kind"] in {"thrust", "impulse"} else None
    for body, index in mapping.items():
        flight.register(body, index, (event or {}).get("dry_kg", 850.), (event or {}).get("fuel_kg", 100.))
    if event:
        if spec["kind"] == "thrust":
            segments = [{"id": "burn", "kind": "burn", "start_s": event["start_s"],
                         "duration_s": event["duration_s"], "isp_s": event["isp_s"],
                         "thrust_curve": [{"t_s": t, "thrust_n": event["thrust_n"]} for t in (0., event["duration_s"])],
                         "direction": {"mode": "vector", "vector": [1., 0., 0.]}}]
        else:
            segments = [{"id": f"kick_{i}", "kind": "impulse", "start_s": t, "duration_s": 0.,
                         "isp_s": event["isp_s"], "delta_v_m_s": dv,
                         "direction": {"mode": "vector", "vector": vector}}
                        for i, (t, dv, vector) in enumerate(event["impulses"])]
        flight.schedule(parse_plan({"schema": "cde2.maneuver-plan.v1", "id": "validation",
            "name": "Validation", "revision": 1, "body_id": "ship_0", "segments": segments}), 0.)
    native.diagnostics()
    return flight, table, initial, frames, masses, metadata, epoch


class ReferenceBank:
    """Content-addressed completed references; partial/untrusted data never cached."""
    def __init__(self, spec, initial, frames, masses, output_dir, deadline, *, rail_sha256=None):
        self.spec, self.initial = spec, initial
        self.frames, self.masses, self.deadline = frames, masses, deadline
        self.records, self.solvers, self.cached = {}, {}, False
        self.kind = spec["kind"]
        self.name = "heyoka Taylor 128/192-bit, identical piecewise-linear force model" if frames else "mpmath universal Kepler / analytic mechanics, 65/90 decimal digits"
        identity = {"schema": 1, "rail_sha256": rail_sha256,
                    "spec": {k: v for k, v in spec.items() if k not in {"id", "reference_cache_dir", "installation"}},
                    "initial": initial, "files": {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                        for name in ("orbital_validation_physics.py", "orbital_validation_oracles.py")}}
        for package in ("mpmath", "heyoka"):
            try:
                identity[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                identity[package] = "unavailable"
        # Canonicalise tuples as well as dictionaries before comparing with a
        # JSON-loaded cache identity on a later execution.
        identity = json.loads(json.dumps(identity, sort_keys=True, allow_nan=False))
        key = hashlib.sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode()).hexdigest()
        cache_dir = Path(spec.get("reference_cache_dir", output_dir.parent/"reference-cache"))
        self.cache_path = cache_dir/(key+".json")
        try:
            saved = json.loads(self.cache_path.read_text())
            checksum = hashlib.sha256(json.dumps(saved["records"], sort_keys=True, allow_nan=False).encode()).hexdigest()
            if saved["identity"] == identity and saved["complete"] is True and saved.get("records_sha256") == checksum:
                self.records, self.cached = saved["records"], True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.identity = identity

    def at(self, body, target):
        key = body+":"+float(target).hex()
        if key in self.records:
            c = precision_context()
            return [tuple(c.mpf(x) for x in row) for row in self.records[key]]
        if self.cached:
            raise ReferenceUnavailable("Completed reference cache is missing a requested sample")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Reference deadline reached")
        state = self.initial[body]
        results = []
        for precision in ((128, 192) if self.frames else (65, 90)):
            if self.frames:
                solver_key = body, precision
                if solver_key not in self.solvers:
                    self.solvers[solver_key] = TaylorRailReference(state, self.frames, self.masses,
                        self.spec["rail_dt_s"], GRAVITY, precision, self.deadline)
                result = self.solvers[solver_key].at(target)
            elif self.kind in {"kepler", "equivalence"}:
                result = kepler_state(target, state, MU, dps=precision)
            elif self.kind in {"thrust", "impulse"} and body == "ship_0":
                config = event_configuration(self.spec)
                config.pop("boundaries")
                if self.kind == "thrust":
                    config["impulses"] = ()
                result = propulsion_state(target, state, **config, dps=precision)[0]
            else:
                result = ballistic_state(target, state, dps=precision)
            results.append(result)
        self.records[key] = [[str(x) for x in row] for row in results]
        return results

    def save(self):
        if self.cached:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_suffix(".pending.json")
        checksum = hashlib.sha256(json.dumps(self.records, sort_keys=True, allow_nan=False).encode()).hexdigest()
        temporary.write_text(json.dumps({"identity": self.identity, "complete": True,
            "records": self.records, "records_sha256": checksum}, sort_keys=True, allow_nan=False))
        temporary.replace(self.cache_path)


def _journal(stream, value):
    stream.write(json.dumps(value, sort_keys=True, allow_nan=False)+"\n")
    stream.flush()


def sample_query_chunks(sampler, times, *, epoch, current):
    """Consume all queries while respecting the native per-call row bound.

    Chunking reads the same sealed trajectory and never changes its integration
    boundaries. A row here means one body at one requested time (six doubles).
    """
    body_count = len(sampler.body_ids)
    if not 0 < body_count <= 262144:
        raise ValueError("Native trajectory query body count is outside its ABI limit")
    chunk_size = 262144//body_count
    for begin in range(0, len(times), chunk_size):
        chunk = times[begin:begin+chunk_size]
        rows = sampler.sample_trajectory([epoch+t for t in chunk])
        # The public exact endpoint includes any impulse committed after sealing.
        if chunk[-1] == current:
            rows[-1] = sampler.sample()
        yield from zip(chunk, rows)


def _execute(spec, folder, deadline, *, transform="none", comparison=None):
    from cde2.maneuvers.native import NativeSampler
    start = time.monotonic()
    folder.mkdir(parents=True, exist_ok=True)
    result = {"id": spec["id"], "category": "capacity" if spec["kind"] == "capacity" else "accuracy",
              "execution_status": "completed", "checks": {}, "metrics": {}, "actual": {}, "artifacts": []}
    flight = table = bank = None
    peak, gap_peak, body_errors, plotting, saved_states = {}, {}, {}, [], {}
    target_index = 0
    reference_rows = 0
    reference_error = None
    progress_path, error_path, states_path = folder/"progress.jsonl", folder/"errors.jsonl", folder/"states.jsonl"
    requested_times = query_grid(spec)
    # Capacity runs retain their full native/output workload, while an explicit
    # reference_samples budget checks a small deterministic sentinel set. This
    # keeps large-scale precision evidence useful without turning the oracle
    # into the measured capacity cost.
    reference_times = requested_times
    if spec.get("reference_samples") is not None:
        budget = int(spec["reference_samples"])
        if budget < 2:
            raise ValueError("reference_samples must be at least 2")
        stride = max(1, math.ceil(len(requested_times) / budget))
        reference_times = requested_times[::stride]
        if requested_times:
            reference_times = sorted(set(reference_times + [requested_times[0], requested_times[-1]]))
    reference_time_keys = {float(value).hex() for value in reference_times}
    evaluate = spec["kind"] != "capacity" or spec.get("oracle") == "heyoka"
    try:
        flight, table, initial, frames, masses, metadata, epoch = make_runtime(spec, folder, deadline, transform)
        bodies = list(initial)
        sampler = NativeSampler(flight, bodies)
        checked = bodies[:spec["reference_crafts"]] if frames else bodies
        result["actual"].update(crafts=len(bodies), sources=spec["sources"],
            requested_display_samples=spec["samples"], requested_query_times=len(requested_times),
            reference_crafts_requested=len(checked) if evaluate else 0, checked_crafts=0,
            checked_state_rows=0, epoch_s=epoch, rail=metadata,
            horizon_s=spec["horizon_s"], sample_policy="native accepted trajectory + independent off-grid probes",
            probe_policy="display grid, up to 64 off-grid points, up to 32 nominal window boundaries, selected Rail knots, all maneuver boundaries and focused encounter probes; each boundary includes nextafter neighbours",
            accuracy_coverage="sampled states, not a continuous-time error bound",
            phase_error_definition="wrapped atan2 along/radial displacement; not accumulated phase",
            error_frame="Earth-relative RTN" if frames else "inertial-origin RTN",
            ias15_epsilon=flight.sim.ri_ias15.epsilon, adaptive_mode=flight.sim.ri_ias15.adaptive_mode)
        if evaluate and comparison is None:
            bank = ReferenceBank(spec, initial, frames, masses, folder, deadline,
                                 rail_sha256=(metadata or {}).get("sha256"))
        with progress_path.open("w") as progress, error_path.open("w") as errors, states_path.open("w") as states:
            current = 0.
            while target_index < len(requested_times):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native window deadline reached")
                begin = current
                if current < spec["horizon_s"]:
                    end = min(spec["horizon_s"], current+spec["window_s"])
                    flight.advance_to_boundary(epoch+end)
                    current = float(flight.sim.t)-epoch
                    if current <= begin:
                        raise RuntimeError("Native propagation made no forward progress")
                # Persist already-completed native work before a potentially
                # expensive independent reference JIT/propagation can time out.
                _journal(progress, {"phase": "native_window_ready", "begin_s": begin,
                    "coverage_end_s": current, "wall_elapsed_s": time.monotonic()-start,
                    "query_times_completed": result["actual"].get("query_times_completed", 0),
                    "native": flight.native.metrics()})
                times = []
                while target_index < len(requested_times) and requested_times[target_index] <= current:
                    times.append(requested_times[target_index])
                    target_index += 1
                if times:
                    for target, rows_at_time in sample_query_chunks(sampler, times, epoch=epoch, current=current):
                        references_before = reference_rows
                        aggregate = {"time_s": target, "position_error_m": 0., "velocity_error_m_s": 0.,
                                     "reference_gap_position_m": 0., "reference_gap_velocity_m_s": 0.,
                                     "wrapped_phase_error_rad_abs": 0.}
                        by_body = {}
                        for body, actual in zip(bodies, rows_at_time):
                            mapped = transform_state(actual, target, transform, inverse=True)
                            if not all(math.isfinite(x) for x in mapped):
                                raise RuntimeError("Nonfinite native trajectory state")
                            by_body[body] = mapped
                            if (not evaluate or body not in checked or reference_error or
                                    float(target).hex() not in reference_time_keys):
                                continue
                            try:
                                if comparison is not None:
                                    reference = comparison[float(target).hex()][body]
                                    gap = {"position_error_m": 0., "velocity_error_m_s": 0.}
                                else:
                                    low, reference = bank.at(body, target)
                                    gap = state_errors(low, reference)
                                origin = None
                                if frames:
                                    c = precision_context()
                                    coordinate = c.mpf(target)/c.mpf(spec["rail_dt_s"])
                                    index = int(c.floor(coordinate))
                                    alpha = coordinate-index
                                    origin = [c.mpf(a)+(c.mpf(b)-c.mpf(a))*alpha
                                              for a, b in zip(frames(index)[0], frames(index+1)[0])]
                                error = state_errors(mapped, reference, origin=origin)
                                if spec["kind"] in {"kepler", "equivalence"}:
                                    error.update(conservation_errors(mapped, initial[body], MU))
                            except ReferenceUnavailable as exc:
                                reference_error = str(exc)
                                continue
                            error.update(time_s=target, body_id=body,
                                reference_gap_position_m=gap["position_error_m"],
                                reference_gap_velocity_m_s=gap["velocity_error_m_s"])
                            _journal(errors, error)
                            reference_rows += 1
                            summary = body_errors.setdefault(body, {})
                            for metric in ("energy_relative_error_abs", "angular_momentum_relative_error_abs"):
                                if metric in error:
                                    peak[metric] = max(peak.get(metric, 0.), error[metric])
                                    aggregate[metric] = max(aggregate.get(metric, 0.), error[metric])
                                    if metric not in summary or error[metric] > summary[metric]:
                                        summary[metric], summary[metric+"_time_s"] = error[metric], target
                            if error["phase_error_rad"] is not None:
                                aggregate["wrapped_phase_error_rad_abs"] = max(aggregate["wrapped_phase_error_rad_abs"], abs(error["phase_error_rad"]))
                            for metric in ("position_error_m", "velocity_error_m_s"):
                                value = error[metric]
                                if metric not in summary or value > summary[metric]:
                                    summary[metric], summary[metric+"_time_s"] = value, target
                                peak[metric] = max(peak.get(metric, 0.), value)
                                aggregate[metric] = max(aggregate[metric], value)
                                gap_peak[metric] = max(gap_peak.get(metric, 0.), gap[metric])
                            aggregate["reference_gap_position_m"] = max(aggregate["reference_gap_position_m"], gap["position_error_m"])
                            aggregate["reference_gap_velocity_m_s"] = max(aggregate["reference_gap_velocity_m_s"], gap["velocity_error_m_s"])
                        _journal(states, {"time_s": target, "bodies": by_body})
                        if spec["kind"] == "equivalence":
                            saved_states[float(target).hex()] = by_body
                        # Unchecked capacity times are missing accuracy evidence,
                        # never zero-error observations in the plot.
                        if reference_rows > references_before and not reference_error:
                            plotting.append(aggregate)
                result["actual"].update(coverage_end_s=current, query_times_completed=target_index,
                                         output_points=target_index*len(bodies))
                _journal(progress, {"phase": "native_window", "begin_s": begin, "coverage_end_s": current,
                    "wall_elapsed_s": time.monotonic()-start, "query_times_completed": target_index,
                    "native": flight.native.metrics()})
                if current >= spec["horizon_s"] and target_index < len(requested_times):
                    raise RuntimeError("Native endpoint did not cover requested queries")
        if spec["kind"] in {"thrust", "impulse"}:
            config = event_configuration(spec)
            config.pop("boundaries")
            if spec["kind"] == "thrust":
                config["impulses"] = ()
            _, fuel = propulsion_state(spec["horizon_s"], initial["ship_0"], **config)
            peak["fuel_error_kg"] = float(abs(precision_context().mpf(flight.crafts["ship_0"].fuel_mass_kg)-fuel))
            result["metrics"].update(fuel_remaining_kg=flight.crafts["ship_0"].fuel_mass_kg,
                                      expected_fuel_remaining_kg=float(fuel),
                                      committed_events=len(flight.events), event_boundaries=event_configuration(spec)["boundaries"])
        oracle = "paired inertial frame transformation (metamorphic, not independent truth)" if comparison is not None else (bank.name if bank else None)
        accuracy = accuracy_verdict(peak, spec.get("accuracy_budget"), oracle=oracle,
                                    reference_gap=gap_peak, evaluated=evaluate)
        if reference_error:
            accuracy = {"status": "inconclusive", "oracle": oracle, "reason": reference_error}
        result["checks"] = {"accuracy": accuracy, "correctness": {"status": "passed", "coverage_complete": True}}
        if bank and accuracy["status"] in {"passed", "failed", "measured"}:
            bank.save()
    except TimeoutError as exc:
        result["execution_status"] = "timeout"
        result["checks"] = {"accuracy": {"status": "inconclusive", "reason": str(exc)},
                            "correctness": {"status": "inconclusive", "coverage_complete": False}}
    except Exception as exc:
        result["execution_status"] = "failed"
        result["checks"] = {"accuracy": {"status": "inconclusive", "reason": str(exc)},
                            "correctness": {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}}
    finally:
        if flight is not None:
            result["metrics"]["native"] = flight.native.metrics()
            result["actual"]["coverage_end_s"] = float(flight.sim.t)-result["actual"].get("epoch_s", 0.)
        if table is not None:
            table.close()
    result["metrics"].update(wall_elapsed_s=time.monotonic()-start, error_peak=peak,
        reference_gap_peak=gap_peak, body_errors=body_errors,
        error_samples=plotting[::max(1, math.ceil(len(plotting)/2048))],
        reference_cache_hit=bool(bank and bank.cached))
    result["actual"].update(checked_crafts=len(body_errors), checked_state_rows=reference_rows,
                             reference_query_times=len(reference_time_keys) if evaluate else 0)
    result["metrics"]["elapsed_s"] = result["metrics"]["wall_elapsed_s"]
    result["artifacts"] = [{"kind": kind, "path": str(path.resolve())} for kind, path in
        (("progress", progress_path), ("error_time_series", error_path), ("sampled_states", states_path)) if path.exists()]
    return result, saved_states


def run_case(spec: dict, output_dir: Path, deadline: float) -> dict:
    spec = validate_spec(spec)
    folder = Path(output_dir)
    if spec["kind"] != "equivalence":
        return _execute(spec, folder, deadline)[0]
    baseline, states = _execute(spec, folder/"baseline", deadline)
    if baseline["execution_status"] != "completed":
        return baseline
    transform = spec.get("transform", "combined")
    if transform not in {"translation", "rotation", "boost", "epoch", "units", "combined"}:
        raise ValueError("Unknown physical equivalence transform")
    result, _ = _execute(spec, folder/"transformed", deadline, transform=transform, comparison=states)
    # A useful metamorphic comparison cannot erase an unavailable or failed
    # independent baseline check. The profile classifier inspects every check.
    result["checks"]["baseline_accuracy"] = baseline["checks"]["accuracy"]
    result["checks"]["baseline_correctness"] = baseline["checks"]["correctness"]
    result["metrics"]["baseline_accuracy"] = baseline["checks"]["accuracy"]
    result["metrics"]["baseline_wall_elapsed_s"] = baseline["metrics"]["wall_elapsed_s"]
    result["metrics"]["wall_elapsed_s"] += baseline["metrics"]["wall_elapsed_s"]
    result["metrics"]["elapsed_s"] = result["metrics"]["wall_elapsed_s"]
    result["actual"]["transform"] = transform
    result["artifacts"] = baseline["artifacts"]+result["artifacts"]
    return result
