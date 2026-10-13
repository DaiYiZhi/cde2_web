"""Conservative Rail dependencies and independently owned IAS15 workspaces.

The parent simulation is the accepted-state mirror used by the existing event
and fuel owner. It is never integrated while grouped workspaces are active.
Only immutable Rail pages are shared; force caches and native plans are local.
"""
from __future__ import annotations

import ctypes as ct
import copy
import multiprocessing as mp
import os
from types import SimpleNamespace
import warnings
import weakref

from .model import ManeuverError

POLICY = "rail-dependencies-v1"
SINGLE = "single-v1"
MAX_GROUPS = 256
MAX_PARTICLES = 4096


def dependencies(body_ids, plans, rail_ids=(), *, independent=True):
    """Stable connected components; an unknown dependency conservatively joins all."""
    ids = tuple(sorted(body_ids))
    if not ids:
        return ()
    if not independent:
        return (ids,)
    parent = {body: body for body in ids}

    def find(body):
        while body != parent[body]:
            parent[body] = parent[parent[body]]
            body = parent[body]
        return body

    for plan in plans:
        if plan.body_id not in parent:
            return (ids,)
        for segment in plan.segments:
            reference = segment.direction.reference_body_id
            if not reference:
                continue
            if reference not in parent:
                if reference in rail_ids:
                    continue
                return (ids,)
            left, right = find(plan.body_id), find(reference)
            parent[max(left, right)] = min(left, right)
    result = {}
    for body in ids:
        result.setdefault(find(body), []).append(body)
    groups = tuple(tuple(result[key]) for key in sorted(result))
    return groups if len(groups) <= MAX_GROUPS else (ids,)


def enable(flight, policy=None, *, workers=None, saved=None):
    policy = policy if policy is not None else os.environ.get("CDE2_RAIL_GROUPING", SINGLE)
    if policy not in {SINGLE, POLICY}:
        raise ValueError(f"CDE2_RAIL_GROUPING must be {SINGLE} or {POLICY}")
    if saved and policy != POLICY:
        raise ValueError("Grouped integrator state requires its grouping policy")
    if policy == SINGLE:
        if flight.native is not None and flight.native.groups is not None:
            flight.native.groups.prepare()
            flight.native.groups._synchronize()
            flight.sim.reset_integrator()
            flight.native.groups = None
            flight.native.bind()
        flight.grouping_policy = policy
        return
    core = flight.native
    if core is None or core._rail_settings is None:
        raise ManeuverError("grouping_unavailable", "Independent steps require native Rail IAS15")
    requested = int(os.environ.get("CDE2_RAIL_GROUP_WORKERS", "1")) if workers is None else workers
    if type(requested) is not int or not 1 <= requested <= 4:
        raise ValueError("CDE2_RAIL_GROUP_WORKERS must be between 1 and 4")
    flight.grouping_policy = policy
    # Live reserves at most four lanes. The existing preview/future processes
    # each reserve one lane and never recursively create a numerical pool.
    if mp.current_process().name != "MainProcess":
        requested = 1
    if flight.sim.N <= 1 and not saved:
        return  # Exact compatibility fast path for the frozen light workload.
    core.groups = GroupSession(flight, requested, saved)


class GroupSession:
    def __init__(self, flight, workers, saved=None):
        self.owner = weakref.ref(flight)
        self._core = weakref.ref(flight.native)
        self.workers = workers
        self.sessions = []
        self.topology = ()
        self.failed_particle = -1
        self.generation = 0
        self._saved = saved
        self._inherited = {}
        self._samplers = {}
        self.retired_metrics = {}

    @property
    def core(self):
        return self._core()

    def inherit(self, saved):
        self._inherited = {tuple(row["ids"]): row for row in saved}
        self.prepare()

    def _plans(self):
        flight = self.owner()
        return [execution.plan for execution in flight.executions.values()
                if execution.status in {"scheduled", "running"}] + [plan for _, plan in flight.replacements.values()]

    def prepare(self):
        """Rebuild only at an accepted common boundary, retaining unchanged groups."""
        import rebound
        from .native import NativeContext
        flight = self.owner()
        parent = flight.sim
        if (parent.G != 0 or parent.integrator != "ias15" or parent.N > MAX_PARTICLES
                or any(p.m != 0 for p in parent.particles)
                or set(flight.body_indices.values()) != set(range(parent.N))
                or len(flight.body_indices) != parent.N or self.core._callback_owner is not None):
            raise ManeuverError("grouping_unavailable", "Rail independence cannot be established for this state")
        # REBOUND copies intentionally omit function pointers. Reject unknown
        # hooks on the parent BEFORE copying, rather than losing a dependency.
        if (parent.collision != "none" or parent.N_var or parent._N_odes or
                any(bool(getattr(parent, name)) for name in (
                    "_heartbeat", "_pre_timestep_modifications", "_post_timestep_modifications",
                    "_simulationarchive_filename", "_display_data", "_server_data"))):
            raise ManeuverError("grouping_unavailable", "Independent Rail groups cannot copy unaudited simulation hooks")
        self.core.bind()  # Also reject a directly replaced additional_forces callback.
        if any(group.sim.t != parent.t for group in self.sessions):
            raise ManeuverError("group_boundary", "Dependencies may only change at a common accepted boundary")
        topology = dependencies(flight.body_indices, self._plans(), self.core.rail_indices,
                                independent=parent.exit_min_distance == 0)
        if topology == self.topology and self._saved is None:
            return
        old = {group.ids: group for group in self.sessions}
        saved = self._saved
        if saved is not None:
            stored_ids = tuple(tuple(row["ids"]) for row in saved)
            # A new request may introduce a dynamic reference. Restore complete
            # old groups first; prepare then re-partitions from their boundary.
            if sorted(body for ids in stored_ids for body in ids) != sorted(flight.body_indices):
                raise ValueError("Grouped snapshot has missing or duplicated stable IDs")
            topology = stored_ids
        staged = []
        template = None
        for number, ids in enumerate(topology):
            if ids in old and saved is None:
                staged.append(old[ids])
                continue
            stored = saved[number] if saved is not None else self._inherited.get(ids)
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message=".*function pointers.*")
                warnings.filterwarnings("ignore", message="Last particle removed\\.")
                if stored is not None:
                    sim = rebound.Simulation(stored["simulation"])
                else:
                    # One empty numeric template avoids N copies/removals of
                    # the entire N-body parent when admitting N independent IDs.
                    if template is None:
                        template = parent.copy()
                        for index in reversed(range(template.N)):
                            template.remove(index=index)
                        template.reset_integrator()
                    sim = template.copy()
                    for body in sorted(ids, key=flight.body_indices.__getitem__):
                        sim.add(particle=parent.particles[flight.body_indices[body]])
            # New groups are physically sorted by the old particle order, not
            # by stable ID; persist that map alongside complete integrator bytes.
            indices = (dict(stored["body_indices"]) if stored is not None else
                       {body: i for i, body in enumerate(sorted(ids, key=flight.body_indices.__getitem__))})
            if sim.t != parent.t or sim.N != len(ids) or set(indices) != set(ids) or set(indices.values()) != set(range(sim.N)):
                raise ValueError("Grouped snapshot has inconsistent epoch or particle mapping")
            native = NativeContext(sim)
            if self.core._force_specialization_enabled:
                native.force_specialization()
            native.configure_rail(*self.core._rail_settings)
            native.bind()
            if self.core._diagnostics_enabled:
                native.diagnostics()
            group = SimpleNamespace(ids=ids, sim=sim, native=native, body_indices=indices, units=flight.units)
            if stored is not None:
                group.saved_burns = stored.get("burn_signature", ())
                for body, index in indices.items():
                    a, b = sim.particles[index], parent.particles[flight.body_indices[body]]
                    if any(getattr(a, key) != getattr(b, key) for key in ("x", "y", "z", "vx", "vy", "vz", "m")):
                        raise ValueError("Grouped snapshot differs from its accepted parent state")
            staged.append(group)
        retained = {id(group) for group in staged}
        for group in self.sessions:
            if id(group) not in retained:
                for key, value in group.native.metrics().items():
                    self.retired_metrics[key] = self.retired_metrics.get(key, 0)+value
        self.sessions, self.topology = staged, topology
        self._samplers.clear()
        self.generation += 1
        self._saved = None
        self._inherited.clear()
        if saved is not None:
            self.prepare()

    def _synchronize(self):
        """Apply already accepted impulses/burn changes to the owning workspace."""
        from .native import NativePlan
        flight = self.owner()
        for group in self.sessions:
            changed = False
            for body, index in group.body_indices.items():
                source = flight.sim.particles[flight.body_indices[body]]
                target = group.sim.particles[index]
                for key in ("x", "y", "z", "vx", "vy", "vz"):
                    value = getattr(source, key)
                    if getattr(target, key) != value:
                        setattr(target, key, value)
                        changed = True
            burns = []
            if self.core._burn_key is None and hasattr(group, "saved_burns"):
                # A read-only snapshot immediately after restore precedes _due.
                # Keep the saved force identity/workspace until event admission.
                if changed:
                    group.sim.reset_integrator()
                    group.native.bind()
                continue
            for plan, index, segment, start, meters in self.core._burn_key or ():
                body = next(body for body, i in flight.body_indices.items() if i == index)
                if body not in group.body_indices:
                    continue
                references = {reference: (group.body_indices[reference] if reference in group.body_indices else value)
                              for reference, value in plan.references.items()}
                if any(value >= 0 and reference not in group.body_indices for reference, value in references.items()):
                    raise ManeuverError("group_dependency", "Dynamic reference escaped its dependency group")
                key = (plan.plan, plan.fuel, plan.dry, references)
                existing = getattr(group, "plans", {})
                compiled = existing.get(body)
                if compiled is None or compiled[0] != key:
                    compiled = (key, NativePlan(plan.plan, plan.fuel, plan.dry, references))
                existing[body] = compiled
                group.plans = existing
                burns.append((compiled[1], group.body_indices[body], segment, start))
            previous = group.native._burn_key
            group.native.set_burns(burns, flight.units.meters_per_unit)
            restored_same = (hasattr(group, "saved_burns") and
                             group.saved_burns == self._burn_signature(group))
            if hasattr(group, "saved_burns"):
                del group.saved_burns
            if changed or (previous != group.native._burn_key and not restored_same):
                group.sim.reset_integrator()
                if previous != group.native._burn_key:
                    group.sim.dt = min(abs(group.sim.dt), 1.)
            group.native.bind()

    def advance(self, target, *, record):
        self.prepare()
        if not self.sessions:
            self.core.sim.t = target
            return 0
        self._synchronize()
        handles = (ct.POINTER(type(self.core.sim))*len(self.sessions))(*(ct.pointer(group.sim) for group in self.sessions))
        failed = ct.c_int32(-1)
        code = self.core.lib.cde2_fc_group_advance(handles, len(handles), target, int(record), self.workers, ct.byref(failed))
        self.failed_particle = -1
        if code:
            if failed.value >= 0:
                group = self.sessions[failed.value]
                local = group.native.failed_particle
                self.failed_particle = next((self.owner().body_indices[body] for body, index in group.body_indices.items()
                                             if index == local), -1)
            return code
        # Native success certifies a complete common-time transaction. The
        # outer ledger/event owner commits fuel only after this mirror update.
        flight = self.owner()
        for group in self.sessions:
            for body, index in group.body_indices.items():
                source = group.sim.particles[index]
                target_particle = flight.sim.particles[flight.body_indices[body]]
                for key in ("x", "y", "z", "vx", "vy", "vz", "ax", "ay", "az"):
                    setattr(target_particle, key, getattr(source, key))
        flight.sim.t = target
        return 0

    def snapshot(self):
        self.prepare()
        self._synchronize()
        return [{"ids": group.ids, "body_indices": dict(group.body_indices),
                 "simulation": group.sim.__reduce__()[1][0],
                 "burn_signature": copy.deepcopy(getattr(group, "saved_burns", self._burn_signature(group)))}
                for group in self.sessions]

    @staticmethod
    def _burn_signature(group):
        return tuple((plan.plan, plan.fuel, plan.dry, plan.references, index, segment, start, meters)
                     for plan, index, segment, start, meters in group.native._burn_key or ())

    def trajectory_info(self):
        rows = [group.native.trajectory_info() for group in self.sessions]
        digest = 1469598103934665603
        for row in rows:
            digest = ((digest ^ row["step_hash"])*1099511628211) & ((1 << 64)-1)
        return {"accepted_steps": sum(row["accepted_steps"] for row in rows), "step_hash": digest,
                "cache_bytes": sum(row["cache_bytes"] for row in rows),
                "cache_steps": sum(row["cache_steps"] for row in rows)}

    def sample(self, body_ids, times, *, meters, with_kinds=False):
        import numpy as np
        from .native import NativeSampler
        times = np.ascontiguousarray(times, dtype=np.float64)
        if len(times)*max(1, len(body_ids)) > 262144 or not np.all(np.isfinite(times)):
            raise ValueError("Invalid or oversized grouped trajectory query")
        output = np.empty((len(times), len(body_ids), 6))
        kinds = np.zeros(len(times), dtype=np.uint8)
        key = (tuple(body_ids), meters)
        if key not in self._samplers:
            columns = {body: i for i, body in enumerate(body_ids)}
            readers = []
            for number, group in enumerate(self.sessions):
                selected = [body for body in body_ids if body in group.body_indices or
                            (number == 0 and body in self.core.rail_indices and body not in self.owner().body_indices)]
                sampler = NativeSampler(group, selected)
                sampler.meters = meters
                readers.append((sampler, [columns[body] for body in selected]))
            covered = {column for _, indices in readers for column in indices}
            if covered != set(range(len(body_ids))):
                raise ManeuverError("reference_missing", "Unknown grouped trajectory body")
            # A session holds only the current view; camera/entity changes
            # cannot create an unbounded dictionary of cached samplers.
            self._samplers = {key: readers}
        # Check ALL groups' coverage, even when only a Rail/reference is shown.
        # Never label different-time state as a common display frame.
        for sampler, columns in self._samplers[key]:
            values, group_kinds = sampler.sample_trajectory(times, with_kinds=True)
            kinds = np.maximum(kinds, group_kinds)
            output[:, columns] = values
        current = times == self.owner().sim.t
        if np.any(current):
            # Impulses commit on the parent after the group's accepted left
            # endpoint. Reading their right side must not mutate child solvers.
            sampler = NativeSampler(self.owner(), body_ids)
            sampler.meters = meters
            output[current] = sampler.sample()
            kinds[current] = 0
        return (output, kinds) if with_kinds else output
