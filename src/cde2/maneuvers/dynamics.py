"""Event-bounded REBOUND propulsion; callbacks are pure with respect to fuel."""

from __future__ import annotations

import copy
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Callable

from .model import G0, Direction, ManeuverError, Plan, Segment, Units, add, orbital_basis, scale


@dataclass
class Craft:
    body_id: str
    index: int
    dry_mass_kg: float
    fuel_mass_kg: float


@dataclass(frozen=True)
class CraftInput:
    """Numeric admission from the outer model, never a second fuel ledger.

    Position, velocity and gravitational mass already belong to the simulation.
    These physical masses are used only for propulsion. No component tree,
    rendering tags or mutable business object may cross this boundary.
    """

    body_id: str
    index: int
    dry_mass_kg: float = 850
    fuel_mass_kg: float = 100

    def __post_init__(self) -> None:
        if not isinstance(self.body_id, str) or not self.body_id or type(self.index) is not int or self.index < 0:
            raise ManeuverError("invalid_body", "A stable body ID and non-negative particle index are required")
        if (not math.isfinite(self.dry_mass_kg) or not math.isfinite(self.fuel_mass_kg)
                or self.dry_mass_kg <= 0 or self.fuel_mass_kg < 0):
            raise ManeuverError("invalid_mass", "Spacecraft dry mass must be positive and propellant non-negative")


@dataclass
class Execution:
    plan: Plan
    start_time_s: float
    initial_fuel_kg: float
    status: str = "scheduled"
    applied: set[str] = field(default_factory=set)
    observed: set[str] = field(default_factory=set)
    error: str = ""
    _compiled: Any = field(default=None, repr=False, compare=False)

    def __getstate__(self):
        # Native handles are process-local, immutable numeric caches. Never
        # pickle/deepcopy their pointers into a prediction or rollback snapshot.
        return {key: value for key, value in self.__dict__.items() if key != "_compiled"}

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._compiled = None

    def fuel_at(self, t: float, dry: float, *, left: bool = False) -> float:
        if (self._compiled is not None and self._compiled.plan is self.plan and self._compiled.dry == dry
                and self._compiled.fuel == self.initial_fuel_kg):
            return self._compiled.remaining(t, self.start_time_s, left=left)
        return self.initial_fuel_kg - self.plan.fuel_used_at(self.initial_fuel_kg, dry, t, self.start_time_s, left=left)

    def committed_fuel_at(self, t: float, dry: float) -> float:
        """An impulse exactly at t counts only after its velocity kick succeeded."""
        fired = any(segment.id in self.applied and self.start_time_s + segment.start_s == t
                    for segment in self.plan.segments)
        return self.fuel_at(t, dry, left=not fired)

    def active(self, t: float) -> Segment | None:
        if self.status not in {"scheduled", "running"}:
            return None
        if self._compiled is not None and self._compiled.plan is self.plan:
            return self._compiled.active(t, self.start_time_s)
        return next((s for s in self.plan.segments if s.kind == "burn"
                     and self.start_time_s + s.start_s <= t < self.start_time_s + s.end_s), None)


class FlightDynamics:
    def __init__(self, sim: Any, units: Units, body_indices: dict[str, int], *,
                 external_state: Callable[[str, float], Any] | None = None,
                 gravity: Callable[[Any], None] | None = None, native: Any = None) -> None:
        self.sim = sim
        self.units = units
        self.body_indices = dict(body_indices)
        self.external_state = external_state
        self.gravity = gravity
        if native is None and gravity is None and external_state is None and sim.integrator == "ias15":
            from .native import NativeContext, enabled
            if enabled():
                native = NativeContext(sim)
        self.native = native
        self.grouping_policy = "single-v1"
        self.crafts: dict[str, Craft] = {}
        self.executions: dict[str, Execution] = {}
        self.replacements: dict[str, tuple[float, Plan]] = {}
        self.events: list[dict[str, Any]] = []
        self.nodes: list[dict[str, Any]] = []
        self.node_reference_ids: list[str] = []  # Optional prediction-only event samples.
        self.history: list[dict[str, Any]] = []
        self._forces: dict[str, Segment] = {}
        self._force_errors: dict[str, str] = {}
        if sim.integrator == "ias15" and sim.G == 0 and gravity is None and (native is None or not native.has_gravity):
            # IAS15's global convergence ratio is 0/0 in a force-free coast.
            # Its individual estimator handles zero acceleration components.
            sim.ri_ias15.adaptive_mode = "individual"
        self.bind()

    def bind(self) -> None:
        if self.native is not None:
            self.native.bind()
        else:
            self.sim.additional_forces = self._additional_forces
        self.sim.force_is_velocity_dependent = 1

    def _reference_index(self, body_id):
        if body_id in self.body_indices:
            return self.body_indices[body_id]
        return -2-self.native.rail_indices[body_id] if body_id in self.native.rail_indices else -1

    def _native_plan(self, execution):
        if self.native is None:
            return None
        from .native import NativePlan
        craft = self.crafts[execution.plan.body_id]
        current = execution._compiled
        if (current is not None and current.plan is execution.plan and current.fuel == execution.initial_fuel_kg
                and current.dry == craft.dry_mass_kg and
                all(self._reference_index(body) == index for body, index in current.references.items())):
            return current
        refs = {s.direction.reference_body_id for s in execution.plan.segments if s.direction.reference_body_id}
        execution._compiled = NativePlan(execution.plan, execution.initial_fuel_kg, craft.dry_mass_kg,
                                         {body: self._reference_index(body) for body in sorted(refs)})
        return execution._compiled

    def register(self, body_id: str, index: int, dry: float = 850, fuel: float = 100) -> None:
        self.register_input(CraftInput(body_id, index, dry, fuel))

    def register_input(self, value: CraftInput) -> None:
        """Admit/rebind a craft; refreshing metadata must not replenish fuel."""
        body_id, index = value.body_id, value.index
        if index >= self.sim.N:
            raise ManeuverError("invalid_body", "Spacecraft particle is missing from the numerical state")
        self.body_indices[body_id] = index
        if body_id in self.crafts:
            self.crafts[body_id].index = index
        else:
            self.crafts[body_id] = Craft(body_id, index, value.dry_mass_kg, value.fuel_mass_kg)

    def state(self, body_id: str, t: float, sim: Any | None = None) -> tuple:
        current = self.sim if sim is None else sim
        if body_id in self.body_indices:
            p = current.particles[self.body_indices[body_id]]
            k = self.units.meters_per_unit
            return (p.x*k, p.y*k, p.z*k), (p.vx*k, p.vy*k, p.vz*k)
        if self.external_state is not None:
            result = self.external_state(body_id, t)
            if result is not None:
                k = self.units.meters_per_unit
                return tuple(x*k for x in result[:3]), tuple(x*k for x in result[3:6])
        raise ManeuverError("reference_missing", f"Body {body_id!r} is not present in this runtime")

    def direction(self, direction: Direction, body_id: str, t: float, elapsed: float, sim: Any | None = None) -> tuple:
        position, velocity = self.state(body_id, t, sim)
        reference = self.state(direction.reference_body_id, t, sim) if direction.reference_body_id else None
        return direction.at(elapsed, position, velocity, reference)

    def validate(self, plan: Plan, t: float, *, epoch: float | None = None, fuel: float | None = None) -> None:
        craft = self.crafts.get(plan.body_id)
        if craft is None:
            raise ManeuverError("ineligible_target", "Only runtime-owned dynamic spacecraft accept maneuvers")
        if self.sim.integrator != "ias15":
            raise ManeuverError("integrator_required", "Select IAS15 to enable native maneuvers")
        if plan.scene_frame != self.units.frame:
            raise ManeuverError("frame_mismatch", "The plan must be explicitly bound to this scene's inertial frame")
        plan.validate_times(t if epoch is None else epoch)
        plan.fuel_used(craft.fuel_mass_kg if fuel is None else fuel, craft.dry_mass_kg)
        for segment in plan.segments:
            if segment.direction.reference_body_id:
                self.state(segment.direction.reference_body_id, t)

    def schedule(self, plan: Plan, start: float, *, replace: bool = False) -> None:
        now = float(self.sim.t)
        if start < now:
            raise ManeuverError("preview_expired", "The maneuver's effective time has already passed; preview again")
        craft = self.crafts.get(plan.body_id)
        if craft is None:
            raise ManeuverError("ineligible_target", "Only runtime-owned dynamic spacecraft accept maneuvers")
        old = self.executions.get(plan.body_id)
        active = old is not None and old.status in {"scheduled", "running"}
        if replace:
            if not active or old is None or old.plan.id != plan.id or plan.revision != old.plan.revision+1:
                raise ManeuverError("revision_conflict", "The active plan revision changed")
            if plan.body_id in self.replacements:
                raise ManeuverError("revision_pending", "A confirmed revision is already scheduled")
            self.validate(plan, now, epoch=start, fuel=old.committed_fuel_at(start, craft.dry_mass_kg))
            self.replacements[plan.body_id] = (start, plan)
        else:
            if active or plan.body_id in self.replacements:
                raise ManeuverError("plan_active", "This spacecraft already has an active plan")
            if old is not None and old.plan.id == plan.id and plan.revision <= old.plan.revision:
                raise ManeuverError("revision_conflict", "A previously executed revision cannot be submitted again")
            self.validate(plan, now, epoch=start)
            self.executions[plan.body_id] = Execution(plan, start, craft.fuel_mass_kg)

    def abort(self, body_id: str, reason: str = "user_abort") -> None:
        execution = self.executions.get(body_id)
        self.replacements.pop(body_id, None)
        if execution and execution.status in {"scheduled", "running"}:
            execution.status = "aborted" if reason == "user_abort" else "failed"
            execution.error = reason
            self.events.append({"body_id": body_id, "plan_id": execution.plan.id, "revision": execution.plan.revision,
                                "status": execution.status, "time_s": float(self.sim.t), "error": reason})

    def _node(self, execution: Execution, segment: Segment) -> None:
        if segment.id in execution.observed:
            return
        t = float(self.sim.t)
        position, velocity = self.state(execution.plan.body_id, t)
        ref = segment.direction.reference_body_id
        rtn = None
        if ref:
            rp, rv = self.state(ref, t)
            rtn = orbital_basis(add(position, scale(rp, -1)), add(velocity, scale(rv, -1)), "RTN")
        direction = self.direction(segment.direction, execution.plan.body_id, t, 0)
        self.nodes.append({"node_id": segment.id, "segment_id": segment.id, "plan_id": execution.plan.id,
                           "revision": execution.plan.revision, "body_id": execution.plan.body_id, "time_s": t,
                           "kind": segment.kind, "position_m": position, "velocity_m_s": velocity,
                           "direction_inertial": direction, "basis_rtn": rtn, "reference_body_id": ref,
                           "reference_states": {body_id: {"position_m": state[0], "velocity_m_s": state[1]}
                                                for body_id in self.node_reference_ids
                                                for state in [self.state(body_id, t)]},
                           "delta_v_m_s": segment.delta_v_m_s, "duration_s": segment.duration_s,
                           "editable": {"time": True, "delta_v": segment.kind == "impulse", "direction": True}})
        execution.observed.add(segment.id)

    def _due(self) -> None:
        if self.native is not None and self.native.groups is not None:
            self.native.groups.prepare()
            # Event order is independent of insertion order and worker count.
            self.executions = dict(sorted(self.executions.items()))
            self.replacements = dict(sorted(self.replacements.items()))
        now = float(self.sim.t)
        previous_forces = {key: segment.id for key, segment in self._forces.items()}
        for body_id, (start, plan) in list(self.replacements.items()):
            if start <= now:
                old = self.executions[body_id]
                craft = self.crafts[body_id]
                craft.fuel_mass_kg = old.committed_fuel_at(start, craft.dry_mass_kg)
                self.history.append({"plan": old.plan.to_dict(), "start_time_s": old.start_time_s, "replaced_at_s": start})
                self.executions[body_id] = Execution(plan, start, craft.fuel_mass_kg)
                del self.replacements[body_id]
        self._forces = {}
        for body_id, execution in self.executions.items():
            if execution.status not in {"scheduled", "running"} or now < execution.start_time_s:
                continue
            craft = self.crafts[body_id]
            execution.status = "running"
            try:
                compiled = self._native_plan(execution)
                for segment in compiled.due(now, execution.start_time_s) if compiled else execution.plan.segments:
                    start = execution.start_time_s + segment.start_s
                    if now == start:
                        self._node(execution, segment)
                    if segment.kind == "impulse" and start <= now and segment.id not in execution.applied:
                        if compiled is not None:
                            self.native.kick(compiled, segment.id, craft.index, self.units.meters_per_unit)
                        else:
                            direction = self.direction(segment.direction, body_id, now, 0)
                            delta = scale(direction, segment.delta_v_m_s / self.units.meters_per_unit)
                            p = self.sim.particles[craft.index]
                            p.vx += delta[0]
                            p.vy += delta[1]
                            p.vz += delta[2]
                        execution.applied.add(segment.id)
                        self.sim.reset_integrator()
                craft.fuel_mass_kg = execution.fuel_at(now, craft.dry_mass_kg)
                if now >= execution.start_time_s + execution.plan.duration_s:
                    execution.status = "completed"
                    self.events.append({"body_id": body_id, "plan_id": execution.plan.id, "revision": execution.plan.revision,
                                        "status": "completed", "time_s": now})
                else:
                    active = execution.active(now)
                    if active is not None:
                        self._forces[body_id] = active
            except ManeuverError as exc:
                craft.fuel_mass_kg = execution.committed_fuel_at(now, craft.dry_mass_kg)
                self.abort(body_id, f"{exc.code}: {exc}")
        self.history = self.history[-256:]
        self.nodes = self.nodes[-2048:]
        if previous_forces != {key: segment.id for key, segment in self._forces.items()}:
            gravity = self.sim.gravity
            self.sim.reset_integrator()
            self.sim.gravity = gravity
            self.sim.dt = min(abs(self.sim.dt), 1.0)
        if self.native is not None:
            self.native.set_burns([(self._native_plan(self.executions[body_id]), self.crafts[body_id].index,
                segment.id, self.executions[body_id].start_time_s) for body_id, segment in self._forces.items()],
                self.units.meters_per_unit)
            self.bind()  # reset_integrator restores BASIC gravity; Rail must restore NONE.

    def _additional_forces(self, ptr: Any) -> None:
        sim = ptr.contents if hasattr(ptr, "contents") else ptr
        if self.gravity is not None:
            self.gravity(ptr)
        for body_id, segment in self._forces.items():
            try:
                execution = self.executions[body_id]
                craft = self.crafts[body_id]
                elapsed = segment.elapsed_at(float(sim.t), execution.start_time_s)
                thrust = segment.thrust(elapsed)
                if thrust <= 0:
                    continue
                # The closing endpoint belongs to this burn until _due applies
                # any impulse at the same instant. Do not spend that impulse early.
                end = execution.start_time_s + segment.end_s
                mass_time = min(float(sim.t), end)
                mass = craft.dry_mass_kg + execution.fuel_at(mass_time, craft.dry_mass_kg, left=mass_time == end)
                direction = self.direction(segment.direction, body_id, float(sim.t), elapsed, sim)
                acceleration = scale(direction, thrust/mass/self.units.meters_per_unit)
                if not all(math.isfinite(value) for value in acceleration):
                    raise ManeuverError("invalid_acceleration", "Thrust acceleration exceeded the numerical range")
                p = sim.particles[craft.index]
                p.ax += acceleration[0]
                p.ay += acceleration[1]
                p.az += acceleration[2]
            except (ManeuverError, ArithmeticError) as exc:
                # ctypes callbacks must not leak exceptions into native code. No
                # accepted state is published until advance() checks this flag.
                self._force_errors[body_id] = str(exc)

    def thrust_accelerations(self, t, state_at, factor):
        """Sparse applied thrust in display units, using the sampled reference state."""
        if t == self.sim.t:
            burns = ((k, self.executions[k], s) for k, s in self._forces.items())
        else:
            burns = self._window_burns
        result = {}
        for body, execution, segment in burns:
            elapsed = segment.elapsed_at(t, execution.start_time_s)
            craft = self.crafts[body]
            mass = craft.dry_mass_kg + execution.fuel_at(t, craft.dry_mass_kg)
            reference = segment.direction.reference_body_id
            direction = segment.direction.at(elapsed, *state_at(body), state_at(reference) if reference else None)
            result[body] = scale(direction, segment.thrust(elapsed) * factor / mass)
        return result

    def _next_boundary(self, target: float) -> float:
        now = float(self.sim.t)
        result = target
        for execution in self.executions.values():
            if execution.status not in {"scheduled", "running"}:
                continue
            compiled = self._native_plan(execution)
            if compiled is not None:
                result = compiled.next_boundary(now, execution.start_time_s, result)
                continue
            for segment in execution.plan.segments:
                times = [segment.start_s, segment.end_s]
                times.extend(segment.start_s+t for t, _ in segment.thrust_curve)
                times.extend(segment.start_s+t for t, _ in segment.direction.keys)
                for relative in times:
                    absolute = execution.start_time_s + relative
                    if now < absolute < result:
                        result = absolute
        for start, _ in self.replacements.values():
            if now < start < result:
                result = start
        return result

    def advance(self, target: float) -> None:
        if target < self.sim.t:
            raise ManeuverError("backward_seek", "Backward propagation of maneuver history is unsupported")
        self._due()
        while self.sim.t < target:
            boundary = self._next_boundary(target)
            before = float(self.sim.t)
            checkpoint = [(p.x, p.y, p.z, p.vx, p.vy, p.vz) for p in self.sim.particles] if self._forces and self.native is None else None
            self._force_errors = {}
            if self.native is not None:
                code = self.native.advance(boundary)
                if code:
                    from .native import error_message
                    if not self._forces or code >= 10 or (self.native.failed_particle < 0 and code != 9):
                        raise ManeuverError("propagation_failed", error_message(code))
                    for body_id in self._forces:
                        if self.crafts[body_id].index == self.native.failed_particle or code == 9:
                            self.abort(body_id, error_message(code))
                    self._due()
                    continue
            elif self.sim.N:
                self.sim.integrate(boundary, exact_finish_time=1)
            else:
                self.sim.t = boundary
            if checkpoint is not None and not all(
                math.isfinite(value) for p in self.sim.particles for value in (p.x, p.y, p.z, p.vx, p.vy, p.vz)
            ):
                for body_id in self._forces:
                    self._force_errors[body_id] = "Non-finite state during thrust integration"
            if self._force_errors and checkpoint is not None:
                for p, values in zip(self.sim.particles, checkpoint):
                    p.x, p.y, p.z, p.vx, p.vy, p.vz = values
                self.sim.t = before
                self.sim.reset_integrator()
                for body_id, error in self._force_errors.items():
                    self.abort(body_id, error)
                self._due()
                continue
            self._due()

    def snapshot(self) -> dict[str, Any]:
        """Owned boundary copy: immutable integrator bytes/Units, detached ledgers.

        The caller owns the returned envelope. Seal it before worker submission;
        later live changes and prediction writes must not alias it. Display
        metadata is added by stream adapters, never read by force callbacks.
        """
        # REBOUND's pickling protocol preserves integrator state but cannot
        # preserve function pointers. Workers always reconstruct/bind them.
        result = {"simulation": self.sim.__reduce__()[1][0], "time_s": float(self.sim.t), "units": self.units,
                "numerical_policy": "ias15-accepted-trajectory-v1" if self.native is not None else "exact-output-stops",
                "body_indices": dict(self.body_indices), "crafts": copy.deepcopy(self.crafts),
                "executions": copy.deepcopy(self.executions), "replacements": copy.deepcopy(self.replacements)}
        result["rail_grouping"] = self.grouping_policy
        if self.native is not None and self.native.groups is not None:
            result["group_states"] = self.native.groups.snapshot()
        return result

    def advance_to_boundary(self, target: float, *, event_body_ids=()) -> dict | None:
        """One sealed native transaction, ending no later than the next event.

        Callers consume the sealed coverage before continuing. Display requests
        never select a target. Fuel/events are committed only after native success.
        """
        if self.native is None:
            raise ManeuverError("sampling_unavailable", "Accepted trajectories require native IAS15")
        if not math.isfinite(target) or target < self.sim.t:
            raise ManeuverError("backward_seek", "Invalid trajectory boundary")
        self._due()
        if target == self.sim.t:
            return None
        event_time = self._next_boundary(math.inf)
        boundary = min(target, event_time)
        self._window_burns = tuple((k, self.executions[k], s) for k, s in self._forces.items())
        code = self.native.advance_to_boundary(boundary)
        if code:
            from .native import error_message
            if not self._forces or code >= 10 or (self.native.failed_particle < 0 and code != 9):
                raise ManeuverError("propagation_failed", error_message(code))
            for body_id in tuple(self._forces):
                if self.crafts[body_id].index == self.native.failed_particle or code == 9:
                    self.abort(body_id, error_message(code))
            self._due()
            return self.advance_to_boundary(target, event_body_ids=event_body_ids)
        now = float(self.sim.t)
        event = None
        if now == event_time:
            ids = tuple(dict.fromkeys((*self.crafts, *event_body_ids)))
            event = {"time_s": now, "kind": "exact-event", "left": {body: self.state(body, now) for body in ids}}
        self._due()
        if event is not None:
            event["right"] = {body: self.state(body, now) for body in event["left"]}
            event["continuous"] = event["left"] == event["right"]
        return event

    def status(self, body_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        result = []
        for body_id in self.crafts if body_ids is None else body_ids:
            craft = self.crafts[body_id]
            execution = self.executions.get(body_id)
            segment = execution.active(float(self.sim.t)) if execution else None
            result.append({"body_id": body_id, "dry_mass_kg": craft.dry_mass_kg, "fuel_mass_kg": craft.fuel_mass_kg,
                           "status": execution.status if execution else "idle", "plan": execution.plan.to_dict() if execution else None,
                           "start_time_s": execution.start_time_s if execution else None,
                           "segment_id": segment.id if segment else None,
                           "thrust_n": segment.thrust(segment.elapsed_at(float(self.sim.t), execution.start_time_s)) if segment and execution else 0,
                           "pending_revision": self.replacements[body_id][1].revision if body_id in self.replacements else None,
                           "error": execution.error if execution else ""})
        return result
