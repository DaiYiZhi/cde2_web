"""Small stream adapters keep propulsion independent of rendering and transport."""

from __future__ import annotations

from typing import Any

from cde2.maneuvers.dynamics import CraftInput, FlightDynamics
from cde2.maneuvers.model import ManeuverError, Units
from cde2.maneuvers.service import ManeuverService


def craft_input(body_id: str, index: int, tags: dict) -> CraftInput:
    """Whitelist outer metadata once, outside all force/trial callbacks."""
    return CraftInput(body_id, index, float(tags.get("maneuver_dry_mass_kg", 850)),
                      float(tags.get("maneuver_fuel_mass_kg", 100)))


def refresh_rebound(args: Any, sim: Any) -> None:
    flight = getattr(args, "_maneuver_flight", None)
    if flight is None:
        return
    from cde2.streams.rebound import body_metadata, particle_name
    for index, particle in enumerate(sim.particles):
        body_id = particle_name(index, particle, args)
        flight.body_indices[body_id] = index
        metadata = body_metadata(args, index)
        tags = metadata.get("tags", {})
        if tags.get("dynamic") and tags.get("group") in {"ship", "probe", "debris"} and particle.m == 0:
            flight.register_input(craft_input(body_id, index, tags))


def attach_rebound(args: Any, sim: Any) -> ManeuverService:
    args._maneuver_flight = None
    reason = "units_required"
    try:
        units = Units.from_metadata(args._input_metadata_packet, getattr(args, "input_units", "auto"))
        if sim.integrator == "ias15":
            args._maneuver_flight = FlightDynamics(sim, units, {})
            refresh_rebound(args, sim)
        else:
            reason = "integrator_required"
    except ManeuverError as exc:
        reason = exc.code
    service = ManeuverService(lambda: args._maneuver_flight, end_time=float(args.t_end), unavailable=reason)
    args._maneuver_service = service
    return service


def attach_rail_flight(runtime: Any, bodies: list[dict]) -> None:
    args = runtime.args
    if not hasattr(args, "_maneuver_service"):
        return
    try:
        units = Units.from_metadata(runtime.table.header, getattr(args, "input_units", "auto"))
    except ManeuverError as exc:
        args._maneuver_service.unavailable = exc.code
        return
    table_indices = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(runtime.table.bodies)}

    def external(body_id: str, t: float) -> Any:
        return runtime.table.sample_selected(t, [table_indices[body_id]])[0] if body_id in table_indices else None

    old = getattr(args, "_maneuver_flight", None)
    native = runtime.native
    flight = FlightDynamics(runtime.sim, units, {}, external_state=native.external_state if native else external,
                            gravity=None if native else runtime._additional_forces, native=native)
    if old is not None:
        flight.crafts = old.crafts
        flight.executions = old.executions
        flight.replacements = old.replacements
        flight.history = old.history
        flight.events = old.events
    for index, body in enumerate(bodies):
        tags = body.get("tags", {})
        flight.register_input(craft_input(str(body["body_id"]), index, tags))
    # A new/deleted craft rebuilds only at this accepted runtime boundary.
    # Keep the outer fuel/history ledger; deleted IDs cannot remain eligible.
    ids = {str(body["body_id"]) for body in bodies}
    flight.crafts = {body: craft for body, craft in flight.crafts.items() if body in ids}
    flight.executions = {body: execution for body, execution in flight.executions.items() if body in ids}
    flight.replacements = {body: plan for body, plan in flight.replacements.items() if body in ids}
    from cde2.maneuvers.groups import enable
    enable(flight, getattr(args, "rail_grouping", None), workers=getattr(args, "rail_group_workers", None))
    if (old is not None and old.native is not None and old.native.groups is not None
            and flight.native is not None and flight.native.groups is not None):
        if old.sim.t != runtime.sim.t:
            raise ManeuverError("group_boundary", "Rail topology changes require a common accepted boundary")
        flight.native.groups.inherit(old.native.groups.snapshot())
    args._maneuver_flight = flight
    runtime.flight = flight


def rail_snapshot(args: Any, table: Any, bodies: list[dict]) -> dict:
    snapshot = args._maneuver_flight.snapshot()
    snapshot["rail"] = {"path": str(table.path), "softening": float(getattr(args, "dynamic_softening", 0)),
                        "descriptor": table.descriptor.to_dict()}
    snapshot["render_indices"] = {str(body.get("body_id", f"rail_{i}")): i for i, body in enumerate(table.bodies)}
    snapshot["render_indices"].update({str(body["body_id"]): int(body["source_index"]) for body in bodies})
    return snapshot
