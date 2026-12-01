"""Gravity-source selection for the full REBOUND stream producers."""

from __future__ import annotations

from typing import Any


def use_massless_test_particles(sim: Any) -> None:
    """Infer a source prefix only for an ordinary IAS15 scene with a massless tail."""
    if sim.N_active != -1 or sim.N_var or sim.testparticle_type != 0:
        return
    if (sim.integrator, sim.gravity, sim.collision, sim.boundary) != ("ias15", "basic", "none", "none"):
        return

    # N_active is an index boundary. A massive body after the first zero
    # must keep exerting gravity, and stream indices cannot be reordered.
    particles = iter(sim.particles)
    for index, particle in enumerate(particles):
        if particle.m > 0.0:
            continue
        if index > 0 and particle.m == 0.0 and all(tail.m == 0.0 for tail in particles):
            sim.N_active = index
        return


def configure_stream_simulation(sim: Any, integrator: str | None) -> Any:
    if integrator:
        sim.integrator = integrator
    use_massless_test_particles(sim)
    return sim
