"""Versioned C++ numeric adapter for the REBOUND library already in this process.

Installed payloads load the adjacent library. Managed diagnostics/tests may set
CDE2_FLIGHT_CORE to the exact build artifact. There is no search for an arbitrary
old installation and no second dynamically linked REBOUND implementation.
"""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache
import os
from pathlib import Path
import weakref

import rebound


class ThrustKey(ct.Structure):
    _fields_ = [("t", ct.c_double), ("value", ct.c_double)]


class DirectionKey(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("t", "x", "y", "z")]


class SegmentInput(ct.Structure):
    _fields_ = ([(name, ct.c_double) for name in ("start", "duration", "isp", "dv")]
        + [(name, ct.c_uint32) for name in ("kind", "mode", "frame")]
        + [("reference", ct.c_int32), ("vector", ct.c_double*3), ("point", ct.c_double*3)]
        + [(name, ct.c_uint32) for name in ("thrust_offset", "thrust_count", "direction_offset", "direction_count")])


class BurnInput(ct.Structure):
    _fields_ = [("plan", ct.c_void_p), ("particle", ct.c_int32), ("segment", ct.c_int32),
                ("start", ct.c_double), ("meters", ct.c_double)]


class DisplayBody(ct.Structure):
    _fields_ = [("sorted_row", ct.c_size_t), ("gravity_row", ct.c_size_t),
                ("id_group", ct.c_int32), ("mass", ct.c_double), ("prefix", ct.c_char_p)]


class DisplayThrust(ct.Structure):
    _fields_ = [("acceleration", ct.c_double * 3), ("json_fields", ct.c_char_p)]


class DisplayJson(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("size", ct.c_size_t), ("owner", ct.c_void_p)]


def error_message(code):
    return {5: "Non-finite Rail state or thrust acceleration", 6: "Direction or orbital reference axes are undefined",
            7: "Opposite direction keys require an intermediate key", 8: "Reference body is unavailable",
            9: "Non-finite state during thrust integration", 10: "REBOUND checkpoint could not be restored",
            12: "Accepted-step trajectory exceeds its bounded workspace",
            13: "Requested time is outside sealed trajectory coverage"}.get(
                code, f"Native propagation failed (code {code})")


def enabled():
    backend = os.environ.get("CDE2_FLIGHT_BACKEND", "native")
    if backend not in {"native", "python"}:
        raise ValueError("CDE2_FLIGHT_BACKEND must be native or python")
    return backend == "native"


@lru_cache(maxsize=1)
def library():
    path = Path(os.environ.get("CDE2_FLIGHT_CORE") or Path(__file__).with_name("libcde2_flight_core.so"))
    lib = ct.CDLL(str(path.resolve(strict=True)))
    signatures = {
        "abi": (ct.c_uint32, []),
        "rebound_version": (ct.c_char_p, []),
        "rebound_header": (ct.c_char_p, []),
        "layout": (ct.c_size_t, [ct.POINTER(ct.c_size_t), ct.c_size_t]),
        "attach": (ct.c_int, [ct.POINTER(rebound.Simulation)]),
        "detach": (ct.c_int, [ct.POINTER(rebound.Simulation)]),
        "states": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_int32), ct.c_size_t,
                              ct.POINTER(ct.c_double), ct.c_size_t]),
        "contexts": (ct.c_uint64, []),
        "calls": (ct.c_uint64, [ct.POINTER(rebound.Simulation)]),
        "diagnostics_api": (ct.c_int, [ct.POINTER(ct.c_void_p), ct.c_size_t]),
        "trajectory_api": (ct.c_int, [ct.POINTER(ct.c_void_p), ct.c_size_t]),
        "trajectory_advance": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_double]),
        "trajectory_info": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_uint64), ct.c_size_t]),
        "trajectory_retain": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_size_t)]),
        "trajectory_free": (None, [ct.c_void_p]),
        "trajectory_handles": (ct.c_uint64, []),
        "trajectory_read": (ct.c_int, [ct.c_void_p, ct.POINTER(ct.c_double), ct.c_size_t,
                             ct.POINTER(ct.c_int32), ct.c_size_t, ct.c_double, ct.POINTER(ct.c_double),
                             ct.c_size_t, ct.POINTER(ct.c_uint8)]),
        "trajectory_intervals": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_double), ct.c_size_t]),
        "trajectory_kinds": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_double), ct.c_size_t,
                             ct.POINTER(ct.c_uint8), ct.c_size_t]),
        "trajectory_sample": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_double), ct.c_size_t,
                             ct.POINTER(ct.c_int32), ct.c_size_t, ct.c_double, ct.POINTER(ct.c_double), ct.c_size_t]),
        "diagnostics": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_int]),
        "force_specialization": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_int]),
        "force_metrics": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_uint64), ct.c_size_t]),
        "metrics": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_uint64), ct.c_size_t]),
        "rail": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_int, ct.c_size_t, ct.c_size_t,
                            ct.c_size_t, ct.c_double, ct.c_double, ct.c_double,
                            ct.POINTER(ct.c_int32), ct.POINTER(ct.c_double), ct.c_size_t]),
        "rail_sample": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_double,
                                   ct.POINTER(ct.c_double), ct.c_size_t]),
        "rail_v2": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_int, ct.c_size_t, ct.c_size_t,
                               ct.c_size_t, ct.c_double, ct.c_double, ct.c_double,
                               ct.POINTER(ct.c_int32), ct.POINTER(ct.c_double), ct.c_size_t,
                               ct.c_double, ct.c_double]),
        "rail_selected": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_double, ct.c_size_t,
                                    ct.POINTER(ct.c_double), ct.c_size_t]),
        "bind": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_void_p]),
        "error": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_int]),
        "rebound_api": (ct.c_int, [ct.POINTER(ct.c_void_p), ct.c_size_t]),
        "plan_create": (ct.c_int, [ct.POINTER(SegmentInput), ct.c_size_t, ct.POINTER(ThrustKey), ct.c_size_t,
                                   ct.POINTER(DirectionKey), ct.c_size_t, ct.c_double, ct.c_double, ct.POINTER(ct.c_void_p)]),
        "plan_free": (None, [ct.c_void_p]),
        "plan_fuel": (ct.c_double, [ct.c_void_p, ct.c_double]),
        "plan_next": (ct.c_double, [ct.c_void_p, ct.c_double, ct.c_double, ct.c_double]),
        "plan_active": (ct.c_int, [ct.c_void_p, ct.c_double]),
        "plan_fuel_at": (ct.c_double, [ct.c_void_p, ct.c_double, ct.c_double, ct.c_int]),
        "plan_active_at": (ct.c_int, [ct.c_void_p, ct.c_double, ct.c_double]),
        "plan_due": (ct.c_int, [ct.c_void_p, ct.c_double, ct.c_double, ct.POINTER(ct.c_int32), ct.c_size_t]),
        "burns": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(BurnInput), ct.c_size_t]),
        "kick": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_void_p, ct.c_int32, ct.c_int32, ct.c_double]),
        "advance": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.c_double]),
        "group_api": (ct.c_int, [ct.c_void_p]),
        "group_advance": (ct.c_int, [ct.POINTER(ct.POINTER(rebound.Simulation)), ct.c_size_t,
                                   ct.c_double, ct.c_int, ct.c_size_t, ct.POINTER(ct.c_int32)]),
        "error_particle": (ct.c_int32, [ct.POINTER(rebound.Simulation)]),
        "sample": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_int32), ct.c_size_t,
                              ct.c_double, ct.POINTER(ct.c_double), ct.c_size_t]),
        "batch": (ct.c_int, [ct.POINTER(rebound.Simulation), ct.POINTER(ct.c_double), ct.c_size_t,
                             ct.POINTER(ct.c_int32), ct.c_size_t, ct.c_double,
                             ct.POINTER(ct.c_double), ct.c_size_t, ct.POINTER(ct.c_size_t)]),
        "display": (ct.c_int, [ct.POINTER(ct.c_double), ct.POINTER(ct.c_int32), ct.c_size_t,
                               ct.c_double, ct.c_double, ct.c_int32, ct.c_uint,
                               ct.POINTER(ct.c_double), ct.c_size_t]),
        "display_json": (ct.c_int, [ct.POINTER(DisplayBody), ct.POINTER(ct.c_double), ct.c_size_t,
                                    ct.c_double, ct.POINTER(DisplayThrust), ct.c_char_p,
                                    ct.POINTER(DisplayJson)]),
        "display_json_free": (None, [ct.c_void_p]),
        "send_godot_positions": (ct.c_int, [ct.c_int, ct.POINTER(ct.c_double), ct.c_size_t,
                                            ct.c_char_p, ct.c_size_t, ct.c_int64]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, "cde2_fc_"+name)
        function.restype, function.argtypes = result, arguments
    version = ct.c_char_p.in_dll(rebound.clibrebound, "reb_version_str").value
    if lib.cde2_fc_abi() != 1 or lib.cde2_fc_rebound_version() != version:
        raise RuntimeError("Flight core / loaded REBOUND version mismatch; rebuild the runtime")
    expected = [ct.sizeof(rebound.Simulation), ct.sizeof(rebound.Particle)]
    expected.extend(getattr(rebound.Simulation, field).offset for field in (
        "t", "G", "N", "_particles", "_gravity", "_additional_forces", "_extras_cleanup", "extras",
        "force_is_velocity_dependent"))
    expected.extend(getattr(rebound.Particle, field).offset for field in ("x", "vx", "ax", "m"))
    actual = (ct.c_size_t*len(expected))()
    count = lib.cde2_fc_layout(actual, len(actual))
    if count != len(expected) or list(actual) != expected:
        raise RuntimeError("Flight core / loaded REBOUND structure ABI mismatch; rebuild the runtime")
    if (ct.sizeof(SegmentInput), ct.sizeof(ThrustKey), ct.sizeof(DirectionKey), ct.sizeof(BurnInput)) != (112, 16, 32, 32):
        raise RuntimeError("Flight core plan buffer ABI mismatch")
    required = ("reb_simulation_create", "reb_simulation_copy_with_messages", "reb_simulation_free",
                "reb_simulation_integrate", "reb_orbit_from_particle_err")
    checkpoint = ("reb_simulation_save_to_stream", "reb_simulation_output_free_stream",
                  "reb_simulation_free_pointers", "reb_simulation_init", "reb_input_fields")
    names = required + checkpoint if all(hasattr(rebound.clibrebound, n) for n in checkpoint) else required
    symbols = (ct.c_void_p*len(names))(*(ct.cast(getattr(rebound.clibrebound, n), ct.c_void_p).value for n in names))
    registration = lib.cde2_fc_rebound_api(symbols, len(names))
    if registration == 1 and len(names) > len(required):
        registration = lib.cde2_fc_rebound_api(symbols, len(required))
    if registration:
        raise RuntimeError("Flight core refused a second REBOUND library")
    try:
        diagnostic_symbols = (ct.c_void_p*2)(*(ct.cast(getattr(rebound.clibrebound, name), ct.c_void_p).value
            for name in ("reb_simulation_diagnostics_begin", "reb_simulation_diagnostics_end")))
    except AttributeError as exc:
        raise RuntimeError("Vendored REBOUND diagnostics missing; rebuild/install the matching vendored package") from exc
    if lib.cde2_fc_diagnostics_api(diagnostic_symbols, len(diagnostic_symbols)):
        raise RuntimeError("Flight core refused mismatched REBOUND diagnostics")
    trajectory_symbols = (ct.c_void_p*2)(*(ct.cast(getattr(rebound.clibrebound, name), ct.c_void_p).value
        for name in ("reb_simulation_trajectory_begin", "reb_simulation_trajectory_end")))
    if lib.cde2_fc_trajectory_api(trajectory_symbols, len(trajectory_symbols)):
        raise RuntimeError("Flight core refused mismatched REBOUND trajectory adapter")
    if lib.cde2_fc_group_api(ct.cast(rebound.clibrebound.reb_simulation_integrate_independent, ct.c_void_p)):
        raise RuntimeError("Flight core refused mismatched REBOUND group adapter")
    return lib


METRIC_NAMES = (
    "accepted_steps", "rejected_steps", "checkpoints", "checkpoint_bytes", "force_calls",
    "rail_queries", "rail_evaluations", "advances", "samples", "sampled_rows", "batches",
    "rollbacks", "checkpoint_wall_ns", "integrate_wall_ns", "integrate_cpu_ns", "sample_wall_ns",
)


class NativePlan:
    """Immutable compiled data; all mutable execution history stays in Execution."""
    def __init__(self, plan, fuel, dry, references):
        self.plan, self.fuel, self.dry = plan, fuel, dry
        self.references = references
        self.lib = library()
        thrust, directions, segments = [], [], []
        self.segment_indices = {s.id: i for i, s in enumerate(plan.segments)}
        for s in plan.segments:
            d = s.direction
            segments.append(SegmentInput(s.start_s, s.duration_s, s.isp_s, s.delta_v_m_s,
                int(s.kind == "burn"), {"vector": 0, "frame": 0, "target": 1, "curve": 2}[d.mode],
                {"inertial": 0, "RTN": 1, "VNB": 2}[d.frame], references.get(d.reference_body_id, -1),
                (ct.c_double*3)(*d.vector), (ct.c_double*3)(*d.point_m), len(thrust), len(s.thrust_curve),
                len(directions), len(d.keys)))
            thrust.extend(ThrustKey(t, value) for t, value in s.thrust_curve)
            directions.extend(DirectionKey(t, *vector) for t, vector in d.keys)
        self.handle = ct.c_void_p()
        NativeContext.check(self.lib.cde2_fc_plan_create((SegmentInput*len(segments))(*segments), len(segments),
            (ThrustKey*len(thrust))(*thrust), len(thrust), (DirectionKey*len(directions))(*directions), len(directions),
            fuel, dry, ct.byref(self.handle)))
        self._finalizer = weakref.finalize(self, self.lib.cde2_fc_plan_free, self.handle)
        self._due_buffer = (ct.c_int32*len(segments))()

    def remaining(self, now, epoch=0.0, *, left=False):
        return self.lib.cde2_fc_plan_fuel_at(self.handle, now, epoch, left)

    def active(self, now, epoch=0.0):
        index = self.lib.cde2_fc_plan_active_at(self.handle, now, epoch)
        return self.plan.segments[index] if index >= 0 else None

    def next_boundary(self, now, start, target):
        return self.lib.cde2_fc_plan_next(self.handle, now, start, target)

    def due(self, now, start):
        count = self.lib.cde2_fc_plan_due(self.handle, now, start, self._due_buffer, len(self._due_buffer))
        if count < 0:
            raise RuntimeError("Flight core rejected event buffer")
        return (self.plan.segments[i] for i in self._due_buffer[:count])


class NativeContext:
    """Keep the Simulation alive; REBOUND frees the C++ context with its particles."""
    def __init__(self, sim):
        self.sim = sim
        self.lib = library()
        self.check(self.lib.cde2_fc_attach(ct.byref(sim)))
        self._callback = None
        self._callback_owner = None
        self._rail_buffer = None
        self.rail_indices = {}
        self.has_gravity = False
        self._burn_key = None
        self.groups = None
        self._rail_settings = None
        self._diagnostics_enabled = False
        self._force_specialization_enabled = False

    @staticmethod
    def check(code):
        if code:
            raise RuntimeError(f"Flight core rejected operation (code {code})")

    def states(self, indices):
        indices = (ct.c_int32*len(indices))(*indices)
        result = (ct.c_double*(6*len(indices)))()
        self.check(self.lib.cde2_fc_states(ct.byref(self.sim), indices, len(indices), result, len(result)))
        return result

    def configure_rail(self, table, g, sources, softening):
        if table._stat_key(os.fstat(table._file.fileno())) != table.file_stat:
            raise ValueError("Rail changed after validation")
        indices = (ct.c_int32*len(sources))(*(i for i, _ in sources))
        masses = (ct.c_double*len(sources))(*(mass for _, mass in sources))
        configure = self.lib.cde2_fc_rail_v2 if table.hermite else self.lib.cde2_fc_rail
        self.check(configure(ct.byref(self.sim), table._file.fileno(), table.data_offset,
            table.frame_count, table.body_count, table.sample_dt, float(g or 0), max(0., softening),
            indices, masses, len(sources), *((table.start, table.end) if table.hermite else ())))
        self._rail_buffer = (ct.c_double*(table.body_count*6))()
        self.rail_indices = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(table.bodies)}
        self.has_gravity = bool(g and g > 0 and sources)
        self._rail_settings = (table, g, sources, softening)

    def rail_sample(self, t):
        output = self._rail_buffer
        if output is None:
            raise RuntimeError("Flight core has no Rail table")
        self.check(self.lib.cde2_fc_rail_sample(ct.byref(self.sim), t, output, len(output)))
        return output

    def external_state(self, body_id, t):
        index = self.rail_indices.get(body_id)
        if index is None:
            return None
        output = (ct.c_double*6)()
        self.check(self.lib.cde2_fc_rail_selected(ct.byref(self.sim), t, index, output, 6))
        return tuple(output)

    def bind(self, callback=None):
        if callback != self._callback_owner:
            self._callback_owner = callback
            self._callback = ct.CFUNCTYPE(None, ct.POINTER(rebound.Simulation))(callback) if callback else None
        self.check(self.lib.cde2_fc_bind(ct.byref(self.sim), ct.cast(self._callback, ct.c_void_p) if self._callback else None))

    def error(self, clear=False):
        return self.lib.cde2_fc_error(ct.byref(self.sim), clear)

    def set_burns(self, burns, meters):
        # Plan objects remain alive in Execution; C++ additionally shares their
        # immutable ownership, so changing revisions cannot leave a raw pointer.
        key = tuple((plan, index, segment_id, start, meters) for plan, index, segment_id, start in burns)
        if key == self._burn_key:
            return
        inputs = (BurnInput*len(burns))(*(BurnInput(plan.handle, index, plan.segment_indices[segment_id], start, meters)
                                         for plan, index, segment_id, start in burns))
        self.check(self.lib.cde2_fc_burns(ct.byref(self.sim), inputs, len(inputs)))
        self._burn_key = key

    def kick(self, plan, segment_id, index, meters):
        code = self.lib.cde2_fc_kick(ct.byref(self.sim), plan.handle, plan.segment_indices[segment_id], index, meters)
        if code:
            from .model import ManeuverError
            raise ManeuverError("undefined_direction", error_message(code))

    def advance(self, target):
        if self.groups is not None:
            return self.groups.advance(target, record=False)
        code = self.lib.cde2_fc_advance(ct.byref(self.sim), target)
        self.sim.process_messages()
        return code

    def diagnostics(self, enabled=True):
        """Opt-in counters for this context; enabling resets, disabling retains."""
        self.check(self.lib.cde2_fc_diagnostics(ct.byref(self.sim), int(enabled)))
        self._diagnostics_enabled = enabled
        if self.groups is not None:
            if enabled:
                self.groups.retired_metrics.clear()
            for group in self.groups.sessions:
                group.native.diagnostics(enabled)

    def force_specialization(self, enabled=True):
        """Select the experimental force kernel for this context only."""
        self.check(self.lib.cde2_fc_force_specialization(ct.byref(self.sim), int(enabled)))
        self._force_specialization_enabled = bool(enabled)
        if self.groups is not None:
            for group in self.groups.sessions:
                group.native.force_specialization(enabled)

    def force_metrics(self):
        """H3 exclusive sections; force wall time contains Rail and burn time."""
        output = (ct.c_uint64*6)()
        self.check(self.lib.cde2_fc_force_metrics(ct.byref(self.sim), output, len(output)))
        return dict(zip(("prepare_calls", "prepare_wall_ns", "force_calls", "force_wall_ns",
                         "rail_wall_ns", "burn_wall_ns"), output))

    def advance_to_boundary(self, target):
        if self.groups is not None:
            return self.groups.advance(target, record=True)
        code = self.lib.cde2_fc_trajectory_advance(ct.byref(self.sim), target)
        self.sim.process_messages()
        return code

    def trajectory_info(self):
        if self.groups is not None and self.groups.sessions:
            return self.groups.trajectory_info()
        values = (ct.c_uint64*4)()
        self.check(self.lib.cde2_fc_trajectory_info(ct.byref(self.sim), values, len(values)))
        return dict(zip(("accepted_steps", "step_hash", "cache_bytes", "cache_steps"), values))

    def trajectory_intervals(self):
        import numpy as np
        if self.groups is not None and self.groups.sessions:
            return np.concatenate([group.native.trajectory_intervals() for group in self.groups.sessions])
        out = np.empty((self.trajectory_info()["cache_steps"], 2), dtype=np.float64)
        self.check(self.lib.cde2_fc_trajectory_intervals(ct.byref(self.sim),
            out.ctypes.data_as(ct.POINTER(ct.c_double)), out.size))
        return out

    def metrics(self):
        output = (ct.c_uint64*len(METRIC_NAMES))()
        self.check(self.lib.cde2_fc_metrics(ct.byref(self.sim), output, len(output)))
        result = dict(zip(METRIC_NAMES, output))
        result["particle_force_evaluations"] = result["force_calls"]*self.sim.N
        if self.groups is not None:
            for key, value in self.groups.retired_metrics.items():
                result[key] += value
            for group in self.groups.sessions:
                for key, value in group.native.metrics().items():
                    result[key] += value
        return result

    @property
    def failed_particle(self):
        if self.groups is not None:
            return self.groups.failed_particle
        return self.lib.cde2_fc_error_particle(ct.byref(self.sim))

    @property
    def calls(self):
        if self.groups is not None:
            return sum(group.native.calls for group in self.groups.sessions)
        return self.lib.cde2_fc_calls(ct.byref(self.sim))


class SealedTrajectory:
    """Own a native read-only window without retaining FlightDynamics/Simulation."""
    def __init__(self, sampler):
        self.lib = sampler.core.lib
        self.ids = sampler.ids
        self.meters = sampler.meters
        self.handle = ct.c_void_p()
        size = ct.c_size_t()
        NativeContext.check(self.lib.cde2_fc_trajectory_retain(
            ct.byref(sampler.core.sim), ct.byref(self.handle), ct.byref(size)))
        self.nbytes = size.value
        self.end = float(sampler.core.sim.t)

    def close(self):
        if self.handle:
            self.lib.cde2_fc_trajectory_free(self.handle)
            self.handle = ct.c_void_p()

    def __del__(self):
        self.close()

    def sample(self, times):
        import numpy as np
        targets = np.ascontiguousarray(times, dtype=np.float64)
        output = np.empty((len(targets), len(self.ids), 6), dtype=np.float64)
        kinds = np.empty(len(targets), dtype=np.uint8)
        NativeContext.check(self.lib.cde2_fc_trajectory_read(self.handle,
            targets.ctypes.data_as(ct.POINTER(ct.c_double)), len(targets), self.ids, len(self.ids), self.meters,
            output.ctypes.data_as(ct.POINTER(ct.c_double)), output.size,
            kinds.ctypes.data_as(ct.POINTER(ct.c_uint8))))
        return output, kinds


class NativeSampler:
    """Stable body mapping and owned contiguous results, never shared scratch."""
    def __init__(self, flight, body_ids):
        self.flight = flight
        self.core = flight.native
        self.meters = flight.units.meters_per_unit
        self.body_ids = tuple(body_ids)
        ids = []
        for body_id in self.body_ids:
            if body_id in flight.body_indices:
                ids.append(flight.body_indices[body_id])
            elif body_id in self.core.rail_indices:
                ids.append(-2-self.core.rail_indices[body_id])
            else:
                from .model import ManeuverError
                raise ManeuverError("reference_missing", f"Body {body_id!r} is not present in this runtime")
        self.ids = (ct.c_int32*len(ids))(*ids)

    def sample(self):
        import numpy as np
        output = np.empty((len(self.ids), 6), dtype=np.float64)
        self.core.check(self.core.lib.cde2_fc_sample(ct.byref(self.core.sim), self.ids, len(self.ids),
            self.meters, output.ctypes.data_as(ct.POINTER(ct.c_double)), output.size))
        return output

    def batch(self, times):
        """At most eight event-free stops; failure returns no committed rows."""
        import numpy as np
        if self.core.groups is not None:
            # The compatibility caller falls back to event-bounded advance.
            # Never integrate the parent mirror with a stale single workspace.
            return np.empty((0, len(self.ids), 6)), 14
        if len(times) > 8:
            raise ValueError("A native trajectory transaction supports at most 8 samples")
        targets = (ct.c_double*len(times))(*times)
        output = np.empty((len(times), len(self.ids), 6), dtype=np.float64)
        completed = ct.c_size_t()
        code = self.core.lib.cde2_fc_batch(ct.byref(self.core.sim), targets, len(times), self.ids, len(self.ids),
            self.meters, output.ctypes.data_as(ct.POINTER(ct.c_double)), output.size, ct.byref(completed))
        self.core.sim.process_messages()
        return output[:completed.value], code

    def sample_trajectory(self, times, *, with_kinds=False):
        """Read sealed accepted steps; arbitrary order, no extrapolation."""
        import numpy as np
        if self.core.groups is not None and self.core.groups.sessions:
            return self.core.groups.sample(self.body_ids, times, meters=self.meters, with_kinds=with_kinds)
        targets = np.ascontiguousarray(times, dtype=np.float64)
        output = np.empty((len(targets), len(self.ids), 6), dtype=np.float64)
        self.core.check(self.core.lib.cde2_fc_trajectory_sample(ct.byref(self.core.sim),
            targets.ctypes.data_as(ct.POINTER(ct.c_double)), len(targets), self.ids, len(self.ids), self.meters,
            output.ctypes.data_as(ct.POINTER(ct.c_double)), output.size))
        if not with_kinds:
            return output
        kinds = np.empty(len(targets), dtype=np.uint8)
        self.core.check(self.core.lib.cde2_fc_trajectory_kinds(ct.byref(self.core.sim),
            targets.ctypes.data_as(ct.POINTER(ct.c_double)), len(targets),
            kinds.ctypes.data_as(ct.POINTER(ct.c_uint8)), len(kinds)))
        return output, kinds
