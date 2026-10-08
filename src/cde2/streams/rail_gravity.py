"""Shared Rail force reference for explicit Python diagnostics and legacy RK4.

Production IAS15 uses the native callback. This adapter owns only a read-only
ephemeris view and a last-time sample, never spacecraft, fuel or execution state.
"""
from __future__ import annotations

import time

G_BY_DISTANCE_UNIT = {"cm": 6.67430e-5, "m": 6.67430e-11, "km": 6.67430e-20}


def source_gravity_constant(table):
    units = table.header.get("units", {})
    unit = str(units.get("position", "")).lower() if isinstance(units, dict) else ""
    return G_BY_DISTANCE_UNIT.get(unit)


def gravity_sources(table):
    sources = []
    for i, body in enumerate(table.bodies):
        try:
            mass = float(body.get("mass_kg", 0.0))
        except (TypeError, ValueError):
            mass = 0.0
        if mass > 0.0:
            sources.append((i, mass))
    return sources


def dynamic_acceleration(position, rail_states, sources, G, softening):
    x, y, z = position
    ax = ay = az = 0.0
    eps2 = max(0.0, softening) ** 2
    for source_index, mass in sources:
        sx, sy, sz = rail_states[source_index][:3]
        dx, dy, dz = sx-x, sy-y, sz-z
        r2 = dx*dx+dy*dy+dz*dz+eps2
        if r2 <= 0.0:
            continue
        inv_r = r2 ** -0.5
        factor = G*mass*inv_r*inv_r*inv_r
        ax += dx*factor
        ay += dy*factor
        az += dz*factor
    return ax, ay, az


class RailForces:
    def __init__(self, table, G, sources, softening, timings=None):
        self.table, self.G = table, float(G or 0.0)
        self.sources, self.softening, self.timings = tuple(sources), softening, timings
        self.ids = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(table.bodies)}
        self._time, self._states = None, None

    def external_state(self, body_id, t):
        return self.table.sample_selected(t, [self.ids[body_id]])[0] if body_id in self.ids else None

    def __call__(self, ptr):
        began = time.perf_counter() if self.timings is not None else 0.0
        sim = ptr.contents if hasattr(ptr, "contents") else ptr
        at = float(sim.t)
        # IAS15 trial times can move backwards. Only identical-time Rail
        # samples are reused; accelerations always use current particle state.
        if at != self._time:
            self._states = self.table.sample(at)
            self._time = at
            if self.timings is not None:
                self.timings["rail_sampling"] += (time.perf_counter()-began)*1000
        for particle in sim.particles:
            ax, ay, az = dynamic_acceleration((particle.x, particle.y, particle.z),
                self._states, self.sources, self.G, self.softening)
            particle.ax += ax
            particle.ay += ay
            particle.az += az
        if self.timings is not None:
            self.timings["gravity_callback"] += (time.perf_counter()-began)*1000
